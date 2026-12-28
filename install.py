#!/usr/bin/env python3
"""Set up, update or remove CPA Management on this machine.

  python3 install.py               set up: asks what it needs, shows the plan, then installs
  python3 install.py update        install this checkout over an earlier version
  python3 install.py uninstall     remove what setup installed; your configuration stays

Run it from a reviewed checkout, on the CPA server first and then on each client. It finds
out which one this machine is. Add --dry-run to see the plan and change nothing. It never
reads out a key, sends an alert or changes a pool. See docs/installation.md.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent
SCRIPTS = ROOT / "plugins/cpa-management/scripts"
PLATFORM = sys.platform
NAME = "cpa-management"
PLUGIN = f"{NAME}@{NAME}"
TOOLS = {"claude": "Claude Code", "codex": "Codex"}
UNITS = ("cpa-management-alerts.service", "cpa-management-alerts.timer")
CHANNELS = ("pushover", "webhook")
WEBHOOK = "[Service]\nEnvironment=CPA_ALERT_CHANNEL=webhook\n"
APP_SCRIPT = ROOT / "scripts/install.sh"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


stage = load("cpa_management_stage", ROOT / "scripts/stage.py")
discovery = load("cpa_management_discovery", SCRIPTS / "install.py")
Stop = discovery.Stop


# Asking and running ---------------------------------------------------------------------------

def ask(question):
    try:
        return input(question).strip()
    except EOFError:
        raise Stop("No answer, so nothing was changed. Use --yes to run without questions.")


def confirm(question, default, args):
    """A yes or no. Without questions, what the options did not ask for is a no."""
    if args.yes or args.dry_run:
        return default
    while True:
        answer = ask(f"{question} [{'Y/n' if default else 'y/N'}]: ").lower()
        if answer in ("", "y", "yes", "n", "no"):
            return default if not answer else answer.startswith("y")
        print("  Answer y or n.")


def run(command, **options):
    try:
        return subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120, **options)
    except (OSError, subprocess.TimeoutExpired):
        raise Stop(f"`{shlex.join(command[:3])}` did not run or did not finish.")


def do(*command):
    command = [str(part) for part in command]
    result = run(command)
    if result.returncode:
        said = (result.stderr or result.stdout).strip().splitlines()
        raise Stop(f"`{shlex.join(command)}` failed" + (f": {said[-1]}" if said else "."))
    return result.stdout


def current(home):
    return home / ".local/opt" / NAME / "current"


def within(path, folder):
    return path == folder or folder in path.parents


# The agent plugins ----------------------------------------------------------------------------

def listing(tool, *command):
    try:
        return json.loads(do(tool, "plugin", *command, "--json"))
    except ValueError:
        raise Stop(f"{TOOLS[tool]} did not list its plugins in a form this installer reads. Update it, then try again.")


def marketplace(tool, home):
    """Where this tool's cpa-management marketplace leads: "ours", "none", or a path of someone else's."""
    found = listing(tool, "marketplace", "list")
    try:
        entries = found if tool == "claude" else found["marketplaces"]
        paths = [entry.get("path" if tool == "claude" else "root") or "another source"
                 for entry in entries if entry["name"] == NAME]
    except (KeyError, TypeError, AttributeError):
        raise Stop(f"{TOOLS[tool]} did not list its marketplaces in a form this installer reads.")
    if not paths:
        return "none"
    return "ours" if within(Path(paths[0]), current(home).parent) else paths[0]


def plugins(tool):
    """The ids of the installed plugins called cpa-management."""
    found = listing(tool, "list")
    try:
        entries = found if tool == "claude" else found["installed"]
        ids = [entry["id" if tool == "claude" else "pluginId"] for entry in entries]
    except (KeyError, TypeError):
        raise Stop(f"{TOOLS[tool]} did not list its plugins in a form this installer reads.")
    return [name for name in ids if name.split("@")[0] == NAME]


def registered(home):
    """The tools that have this installation's plugin."""
    return [tool for tool in TOOLS if shutil.which(tool) and marketplace(tool, home) == "ours"]


def compatible_plugins(tool):
    present = plugins(tool)
    others = [name for name in present if name != PLUGIN]
    if others:
        raise Stop(f"{TOOLS[tool]} already has this plugin as {others[0]}. Remove that one first.")
    return present


def add_plugin(tool, home):
    """Check again in case the registration changed after the plan."""
    state, present = marketplace(tool, home), compatible_plugins(tool)
    if state not in ("ours", "none"):
        raise Stop(f"{TOOLS[tool]} has a {NAME} marketplace at {state}. Remove it first.")
    if tool == "claude":
        if state == "none":
            do("claude", "plugin", "marketplace", "add", current(home))
        else:
            do("claude", "plugin", "marketplace", "update", NAME)
        do("claude", "plugin", "update" if PLUGIN in present else "install", PLUGIN)
    else:
        # Codex keeps the folder of one version, so an earlier registration is made again.
        if state == "ours":
            do("codex", "plugin", "marketplace", "remove", NAME)
        do("codex", "plugin", "marketplace", "add", current(home))
        do("codex", "plugin", "add", PLUGIN)
    print(f"  {TOOLS[tool]}: plugin ready. Start a new session to load it.")


def remove_plugin(tool, home):
    if marketplace(tool, home) != "ours":
        return
    if PLUGIN in plugins(tool):
        if tool == "claude":
            do("claude", "plugin", "uninstall", PLUGIN, "--keep-data")
        else:
            do("codex", "plugin", "remove", PLUGIN)
    do(tool, "plugin", "marketplace", "remove", NAME)
    print(f"  {TOOLS[tool]}: plugin removed")


# The alerts -----------------------------------------------------------------------------------

def unit_folder(home):
    return home / ".config/systemd/user"


def linked_units(home):
    """The alert units that lead to this installation."""
    paths = [unit_folder(home) / unit for unit in UNITS]
    return [path for path in paths if path.is_symlink() and within(Path(os.readlink(path)), current(home).parent)]


def alerts_state(home):
    """"none", "linked" or "enabled". Stops when something else already has the alerts' place."""
    if not PLATFORM.startswith("linux") or not shutil.which("systemctl"):
        raise Stop("Scheduled alerts need Linux with systemd user services.")
    folder, linked = unit_folder(home), linked_units(home)
    for path in (folder / unit for unit in UNITS):
        if path not in linked and (path.is_symlink() or path.exists()):
            raise Stop(f"{path} is not part of this installation. Move it away first.")
    for path in sorted(folder.glob("*.service")) if folder.is_dir() else []:
        try:
            text = path.read_text() if path.name not in UNITS else ""
        except (OSError, ValueError):
            continue
        if "--notify" in text and re.search(r"\bcpa[-_](status|notify)", text):
            raise Stop(f"{path.name} already sends CPA alerts. Disable its timer and move the unit away first, "
                       "so no alert is sent twice.")
    if len(linked) < len(UNITS):
        return "none"
    enabled = run(["systemctl", "--user", "is-enabled", UNITS[1]]).stdout.strip()
    return "enabled" if enabled == "enabled" else "linked"


def channel_file(home):
    return unit_folder(home) / (UNITS[0] + ".d") / "channel.conf"


def check_channel(home, channel):
    """Stops when the service already has another channel written in it."""
    path = channel_file(home)
    if channel and path.exists():
        written = re.findall(r"^Environment=[\"']?CPA_ALERT_CHANNEL=(\w+)", path.read_text(), re.M)
        if (written or ["pushover"])[-1] != channel:
            raise Stop(f"{path} is already there and sets another channel. Change it by hand.")


def enable_alerts(home, channel):
    """Link the units and enable the timer, once the commands accept the channel. The check
    reads the private file on this machine and sends nothing."""
    alerts_state(home)
    check_channel(home, channel)
    folder, path = unit_folder(home), channel_file(home)
    folder.mkdir(parents=True, exist_ok=True)
    if channel == "webhook" and not path.exists():
        path.parent.mkdir(exist_ok=True)
        path.write_text(WEBHOOK)
    for unit in UNITS:
        if not (folder / unit).is_symlink():
            # What `systemctl link` makes, and through `current`, so an update reaches the units.
            (folder / unit).symlink_to(current(home) / "systemd" / unit)
    do("systemctl", "--user", "daemon-reload")
    # The service's own settings, and none of this terminal's.
    shown = do("systemctl", "--user", "show", UNITS[0], "--property=Environment", "--value")
    settings = dict(word.split("=", 1) for word in shlex.split(shown) if word.startswith("CPA_") and "=" in word)
    checked = run(["/usr/bin/python3", "-IB", str(home / ".local/bin/cpa-status"), "--check-notify"],
                  env=dict(settings, HOME=str(home), PATH=os.defpath))
    if checked.returncode:
        chosen = settings.get("CPA_ALERT_CHANNEL", "pushover")
        reason = (checked.stderr.strip().splitlines() or ["no reason given"])[-1]
        raise Stop(f"the timer was not enabled, because the {chosen} channel is not ready: {reason} Write its private "
                   "file as docs/installation.md says, then run install.py --alerts again.")
    do("systemctl", "--user", "enable", "--now", UNITS[1])
    print("  Alerts: timer enabled. To keep it running while you are logged out: loginctl enable-linger")
    if "CPA_TIMEZONE" not in settings:
        print("  Alert times are in UTC. To change that, set CPA_TIMEZONE in the service.")


def disable_alerts(home):
    if any(path.name == UNITS[1] for path in linked_units(home)):
        do("systemctl", "--user", "disable", "--now", UNITS[1])
    # Disabling a linked unit removes its link too. What is left goes here.
    for path in linked_units(home):
        path.unlink()
    path = channel_file(home)
    if path.is_file() and not path.is_symlink() and path.read_text() == WEBHOOK:
        path.unlink()
        if not any(path.parent.iterdir()):
            path.parent.rmdir()
    do("systemctl", "--user", "daemon-reload")
    print("  Alerts: timer stopped and units removed")


def reload_alerts():
    do("systemctl", "--user", "daemon-reload")
    print("  Alerts: units reloaded, on or off as they were")


# The macOS app --------------------------------------------------------------------------------

def app_ready():
    """Stops unless scripts/install.sh would accept its bundle: assembled from this commit, with no changes."""
    if PLATFORM != "darwin":
        raise Stop("The menu bar app needs a Mac.")
    git = ["git", "--no-optional-locks", "-C", str(ROOT)]
    commit, changes = run([*git, "rev-parse", "HEAD"]), run([*git, "status", "--porcelain"])
    if commit.returncode or changes.returncode:
        raise Stop("The menu bar app needs a Git checkout.")
    if changes.stdout.strip():
        raise Stop("The menu bar app needs a checkout with no uncommitted changes.")
    try:
        record = (ROOT / ".build/bundle/assembled-from").read_text().splitlines()
    except OSError:
        record = []
    if record[:2] != ["commit " + commit.stdout.strip(), "tree clean"]:
        raise Stop("The menu bar app is not assembled from this commit. Run scripts/install.sh assemble first.")


def app(action):
    """Hand the terminal to the app's own installer, which asks for the pool addresses and keys."""
    sys.stdout.flush()
    if subprocess.run([str(APP_SCRIPT), action]).returncode:
        raise Stop(f"scripts/install.sh {action} did not finish. What it said is above.")


# Setup, update and uninstall ------------------------------------------------------------------

def choose_role(home, before, args):
    """This machine's role and the server's SSH alias, from the options, from what is here, or by asking."""
    if args.client is not None:
        return "client", args.client
    if args.server is not None:
        return "server", None
    role, reason = discovery.detect(home, before, SCRIPTS) or (None, None)
    if role:
        print(f"This machine is the CPA {role}: {reason}." if role == "server" else
              f"This machine is a client: {reason}.")
        return role, before.get("ssh") if role == "client" else None
    print("No CLIProxyAPI pool was found in this user's systemd units.")
    if args.yes or args.dry_run:
        raise Stop("Say what this machine is: --client SSH_ALIAS, or --server NAME on the CPA server.")
    alias = ask("SSH alias of the CPA server, or empty if this machine is the server: ")
    return ("client", alias) if alias else ("server", None)


def propose(home, args):
    """The role and the configuration to write, which is None when a preview would have to ask the server."""
    path = home / ".config/cpa-management/config.json"
    before = discovery.existing(path)
    role, alias = choose_role(home, before, args)
    if role == "client":
        if not re.fullmatch(discovery.SAFE, alias):
            raise Stop("The SSH alias has letters, digits and : _ . @ - , and starts with a letter or a digit.")
        if args.dry_run:
            return role, None, f"Ask `ssh {alias}` for the names of its pools, and write {path}"
        data = discovery.client_configuration(alias)
        said = f"client of {data['server']} through `ssh {alias}`"
    else:
        quiet = argparse.Namespace(server=args.server, yes=args.yes or args.dry_run)
        data = discovery.server_configuration(home, before, quiet, SCRIPTS)
        said = f"server {data['server']}"
    discovery.check(data, SCRIPTS)
    if data == before:
        return role, data, f"Keep {path} as it is"
    if path.is_symlink():
        raise Stop(f"{path} is a link to a file of yours and needs a change. Make it there, or remove the link.")
    names = [pool if isinstance(pool, str) else pool["name"] for pool in data["pools"]]
    keeping = path.exists() and not discovery.additive(before, data)
    return role, data, f"Write {path}: {said}, pools {', '.join(names)}" \
        + (". The earlier file is kept beside it" if keeping else "")


def choose_plugin(tool, home, args):
    """Whether to install or refresh a plugin. What an option asks for and cannot be done stops the setup."""
    wanted = getattr(args, tool)
    if wanted is False or not shutil.which(tool):
        if wanted:
            raise Stop(f"{tool} is not in your PATH. Install {TOOLS[tool]} first, or leave out --{tool}.")
        return False
    try:
        state = marketplace(tool, home)
        if state not in ("ours", "none"):
            raise Stop(f"{TOOLS[tool]} has a {NAME} marketplace at {state}. It was left as it is.")
        compatible_plugins(tool)
    except Stop as stop:
        if wanted:
            raise
        print(f"Not offered: {TOOLS[tool]} plugin. {stop}")
        return False
    return bool(wanted) or state == "ours" or confirm(f"Install the {TOOLS[tool]} plugin?", False, args)


def choose_alerts(home, role, args):
    """None to leave the alerts alone, "reload" for the ones already here, or the channel to enable
    ("" for the one the service has)."""
    if args.alerts is False:
        return None
    try:
        if role != "server":
            raise Stop("Scheduled alerts run on the CPA server only.")
        state = alerts_state(home)
        check_channel(home, args.alert_channel)
    except Stop as stop:
        if args.alerts:
            raise
        if role == "server":
            print(f"Not offered: scheduled alerts. {stop}")
        return None
    if not args.alerts:
        if state == "enabled":
            return "reload"
        if not confirm("Send quota alerts every 15 minutes? From then on real notifications can go out",
                       False, args):
            return "reload" if state == "linked" else None
    if args.alert_channel or args.yes or args.dry_run or channel_file(home).exists():
        return args.alert_channel or ""
    while True:
        channel = ask("Alert channel, pushover or webhook [pushover]: ").lower() or "pushover"
        if channel in CHANNELS:
            return channel
        print("  Answer pushover or webhook.")


def choose_app(args):
    if args.app is False or (args.app is None and (PLATFORM != "darwin" or args.yes or args.dry_run)):
        return False
    try:
        app_ready()
    except Stop as stop:
        if args.app:
            raise
        print(f"Not offered: menu bar app. {stop}")
        return False
    return bool(args.app) or confirm("Install the menu bar app? Its installer asks for the pools' management keys",
                                     False, args)


def go(plan, question, default, args):
    """Show the plan. Whether to carry it out."""
    print("\nPlan")
    for line in plan:
        print("  " + line)
    if args.dry_run:
        print("Preview only. Nothing was changed.")
        return False
    if not confirm(question, default or args.yes, args):
        raise Stop("Nothing was changed.")
    print()
    return True


def optional(steps):
    """Run each optional part. One that fails does not undo the others or the commands."""
    failed = 0
    for name, step in steps:
        try:
            step()
        except (Stop, OSError, ValueError) as stop:
            failed += 1
            print(f"  {name}: not done. {stop}", file=sys.stderr)
    return failed


def release_line(home, version):
    before = stage.installed(home)
    if before == version:
        return f"Keep version {version}, already in use"
    return f"Install version {version}" + (f" over {before}, which stays on disk" if before else "") \
        + f" in {current(home).parent / 'versions' / version}"


def not_older(home, version):
    before = stage.installed(home)
    if before and stage.number(before) > stage.number(version):
        raise Stop(f"This checkout has version {version}, older than {before} in use. To go back on purpose, "
                   "run python3 scripts/stage.py --apply.")


def alert_step(home, alerts):
    return ("Alerts", reload_alerts if alerts == "reload" else lambda: enable_alerts(home, alerts or None))


def setup(home, args):
    version = stage.stage(home, False)
    not_older(home, version)
    role, data, configuration = propose(home, args)
    chosen = [tool for tool in TOOLS if choose_plugin(tool, home, args)]
    alerts = choose_alerts(home, role, args)
    with_app = choose_app(args)

    plan = [release_line(home, version), f"Commands in {home / '.local/bin'}: {', '.join(stage.COMMANDS)}",
            configuration]
    plan += [f"Install or refresh the {TOOLS[tool]} plugin" for tool in chosen]
    if alerts is not None:
        plan.append("Reload the alert units, on or off as they are" if alerts == "reload" else
                    f"Enable alerts every 15 minutes through {alerts or 'the channel the service has'}. "
                    "Real notifications can go out from then on")
    if with_app:
        plan.append("Run scripts/install.sh install for the menu bar app")
    if not go(plan, "Continue?", True, args):
        return 0

    stage.stage(home, True)
    print(f"  Version {version} is in use")
    print("  " + discovery.save(home / ".config/cpa-management/config.json", data))
    steps = [(TOOLS[tool], lambda tool=tool: add_plugin(tool, home)) for tool in chosen]
    if alerts is not None:
        steps.append(alert_step(home, alerts))
    if with_app:
        steps.append(("Menu bar app", lambda: app("install")))
    failed = optional(steps)
    print("Installed, except for what is said above. Run install.py again to retry it." if failed else "Installed.")
    commands = str(home / ".local/bin")
    if commands not in os.environ.get("PATH", "").split(os.pathsep):
        print(f"{commands} is not in your PATH. Add it to run the commands by name.")
    print(f"Try: {commands}/cpa-status --alerts")
    return 1 if failed else 0


def update(home, args):
    version = stage.stage(home, False)
    if not stage.installed(home):
        raise Stop("There is no versioned installation to update. Run python3 install.py to set it up.")
    not_older(home, version)
    path = home / ".config/cpa-management/config.json"
    before = discovery.existing(path)
    if path.exists():
        try:
            discovery.check(before, SCRIPTS)
        except Stop:
            raise Stop(f"Version {version} would refuse {path}. Correct it, then update. Nothing was changed.")
    chosen, alerts = registered(home), linked_units(home)
    for tool in chosen:
        compatible_plugins(tool)
    if args.app:
        app_ready()
    plan = [release_line(home, version), "Keep the configuration, the alert settings and the private files"]
    plan += [f"Refresh the {TOOLS[tool]} plugin" for tool in chosen]
    if alerts:
        plan.append("Reload the alert units, on or off as they are")
    if args.app:
        plan.append("Run scripts/install.sh install for the menu bar app")
    if "ssh" in before:
        plan.append("Reminder: update the CPA server before its clients")
    if not go(plan, "Continue?", True, args):
        return 0

    stage.stage(home, True)
    print(f"  Version {version} is in use")
    steps = [(TOOLS[tool], lambda tool=tool: add_plugin(tool, home)) for tool in chosen]
    if alerts:
        steps.append(("Alerts", reload_alerts))
    if args.app:
        steps.append(("Menu bar app", lambda: app("install")))
    failed = optional(steps)
    if not path.exists():
        print("  There is no configuration yet. Run python3 install.py to write it.")
    print("Updated, except for what is said above. Run the update again to retry it." if failed else "Updated.")
    return 1 if failed else 0


def uninstall(home, args):
    gone, kept = stage.remove(home, False)
    chosen, alerts = registered(home), linked_units(home)
    if args.app and PLATFORM != "darwin":
        raise Stop("The menu bar app is only on a Mac.")
    if not (gone or chosen or alerts or args.app):
        print("Nothing of this installation is here.")
        return 0
    plan = ["Run scripts/install.sh uninstall: the menu bar app, its settings and its keys"] if args.app else []
    plan += ["Stop the alert timer and remove its units"] if alerts else []
    plan += [f"Remove the {TOOLS[tool]} plugin and its marketplace" for tool in chosen]
    plan += [f"Remove {path}" for path in gone]
    plan += [f"Keep {path}: not made by this installer, changed since, or older than 3.0" for path in kept]
    plan += [f"Keep {path}" for path in (home / ".config/cpa-management", home / ".local/state/cpa-management")
             if path.exists()]
    if not args.app and PLATFORM == "darwin":
        plan.append("Keep the menu bar app, if it is installed. --app removes it too")
    if not go(plan, "Remove?", False, args):
        return 0

    # Whatever uses the files goes before them: a failure here stops with the commands in place.
    if args.app:
        app("uninstall")
    if alerts:
        disable_alerts(home)
    for tool in chosen:
        remove_plugin(tool, home)
    stage.remove(home, True)
    print("Removed. What the plan says was kept is still there.")
    return 0


def parse(arguments):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    switch = argparse.BooleanOptionalAction
    parser.add_argument("command", nargs="?", choices=("setup", "update", "uninstall"), default="setup")
    parser.add_argument("--dry-run", action="store_true", help="show the plan and change nothing")
    parser.add_argument("--yes", action="store_true",
                        help="ask nothing: accept the proposed configuration, and only the optional parts named here")
    role = parser.add_mutually_exclusive_group()
    role.add_argument("--client", metavar="SSH_ALIAS", help="this machine is a client of the server behind this alias")
    role.add_argument("--server", metavar="NAME", help="this machine is the CPA server, and this is its name")
    parser.add_argument("--claude", action=switch, help="the Claude Code plugin")
    parser.add_argument("--codex", action=switch, help="the Codex plugin")
    parser.add_argument("--alerts", action=switch, help="scheduled quota alerts, on the CPA server")
    parser.add_argument("--alert-channel", choices=CHANNELS, help="where alerts go (default: what the service has)")
    parser.add_argument("--app", action=switch, help="the macOS menu bar app, from an assembled checkout")
    args = parser.parse_args(arguments)
    if args.command != "setup":
        for name in ("client", "server", "claude", "codex", "alerts", "alert_channel"):
            if getattr(args, name) is not None:
                parser.error(f"--{name.replace('_', '-')} is for setup; {args.command} works on what is installed")
    if args.alert_channel and not args.alerts:
        parser.error("--alert-channel needs --alerts")
    if args.app and args.yes and args.command != "uninstall":
        parser.error("the app's installer asks for keys: leave out --yes, or run scripts/install.sh install")
    return args


def main(arguments=None):
    if sys.version_info < (3, 9):
        print("install.py: Python 3.9 or later is required.", file=sys.stderr)
        return 1
    args = parse(arguments)
    try:
        home = Path.home().resolve()
        if home.stat().st_uid != os.geteuid():
            raise Stop(f"{home} belongs to another user. Run this as that user, without sudo.")
        return dict(setup=setup, update=update, uninstall=uninstall)[args.command](home, args)
    except (Stop, OSError, ValueError) as stop:
        print(f"install.py: {stop}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ninstall.py: stopped. Run it again to finish.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    # What is printed and what fails come out in order, in a pipe too.
    sys.stdout.reconfigure(line_buffering=True)
    sys.exit(main())
