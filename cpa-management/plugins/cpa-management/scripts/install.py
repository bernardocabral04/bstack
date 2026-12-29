#!/usr/bin/env python3
"""Install the CPA management CLI on this machine.

Run it once per machine, from the folder that holds the commands. It links the three
commands into ~/.local/bin and writes ~/.config/cpa-management/config.json.

  On the CPA server:   python3 install.py
  On a client:         python3 install.py --client SSH_ALIAS

It stores no key, starts and stops no service, and can run again. It leaves a file it did
not make where it is, and keeps the shortcuts of the versioned installation the repository's
own install.py makes.
"""
import argparse
import json
import os
from pathlib import Path
import re
import runpy
import site
import socket
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True

COMMANDS = ("cpa-status", "cpa-inventory", "cpa-reauth")
# The same checks the commands make when they read the configuration.
SAFE = r"[a-zA-Z0-9][a-zA-Z0-9:_.@-]*"
POOL = r"[a-z][a-z0-9-]*"
FIELDS = ("name", "config", "keeper", "unit")
USER_SITE = ("A copy installed with `pip install --user` is not enough: the commands do not load it when "
             "a client asks the server.")
MANUAL = "To write the configuration by hand, see README.md and config.server.example.json."


class Stop(Exception):
    """The installer cannot go on. The message says what to do next."""


def managed(home):
    """Where the shortcuts of the versioned installation lead (scripts/stage.py of the repository)."""
    return home / ".local/opt/cpa-management/current/plugin/scripts"


def replaceable(link):
    """Whether an earlier run of this installer made a shortcut: it leads to a folder that holds
    the commands, or to where one was before it moved."""
    target = Path(os.path.join(link.parent, os.readlink(link)))
    return target.name == link.name and ((target.parent / "cpa_monitor.py").is_file()
                                         or (target.parent.name == "scripts" and not target.parent.exists()))


def link_commands(scripts, home):
    """Point ~/.local/bin/<command> at the commands of this folder, or leave them on the versioned
    installation when they are already there."""
    folder, staged = home / ".local/bin", managed(home)
    for name in (*COMMANDS, "cpa_monitor.py", "cpa_notify.py"):
        if not (scripts / name).is_file():
            raise Stop(f"{scripts / name} is missing. Run install.py from the folder that holds the commands.")
    links = [folder / name for name in COMMANDS]
    leads = {link: os.readlink(link) if link.is_symlink() else None for link in links}
    versioned = scripts == staged.resolve() or any(leads[link] == str(staged / link.name) for link in links)
    if versioned and not all((staged / name).is_file() for name in COMMANDS):
        raise Stop(f"The shortcuts belong to a versioned installation that is incomplete: {staged} does not hold "
                   "the commands. Run the install.py of the repository, then try again.")
    source = staged if versioned else scripts
    for link in links:
        if link.exists() and not link.is_symlink():
            raise Stop(f"{link} exists and is not a shortcut. Move it away, then run install.py again.")
        if leads[link] not in (None, str(source / link.name)) and not replaceable(link):
            raise Stop(f"{link} leads to {leads[link]}, which this installer did not make. Move it away, "
                       "then run install.py again.")
    folder.mkdir(parents=True, exist_ok=True)
    for link in links:
        target = source / link.name
        if not os.access(target, os.X_OK):
            # An archive can lose the executable bit of the commands.
            target.chmod(target.stat().st_mode | 0o111)
        if leads[link] != str(target):
            if link.is_symlink():
                link.unlink()
            link.symlink_to(target)
        print(f"  {link} -> {target}")
    if versioned:
        print("  They belong to the versioned installation, and stay on its current version.")
    if str(folder) not in os.environ.get("PATH", "").split(os.pathsep):
        print(f"  {folder} is not in your PATH. Add it to run the commands by name.")


def existing(path):
    """What an earlier run wrote, to propose the same names again. Anything else is ignored."""
    try:
        data = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write(path, data):
    """Replace the configuration in one step, readable by its owner only."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fresh = path.with_name(path.name + ".new")
    # Whatever an interrupted run, or anyone else, left under that name goes, and the file is
    # made anew without following a link: nothing is written outside this folder.
    if fresh.is_symlink() or fresh.exists():
        fresh.unlink()
    handle = os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(handle, "w") as file:
        os.fchmod(file.fileno(), 0o600)
        file.write(json.dumps(data, indent=2) + "\n")
    os.replace(fresh, path)


def additive(before, data):
    """Whether the new configuration still says everything the earlier one did."""
    return bool(before) and all(
        data.get(key) == value or isinstance(value, list) and isinstance(data.get(key), list)
        and all(item in data[key] for item in value) for key, value in before.items())


def save(path, data):
    """Write the configuration when it changed. An earlier file that would lose something is kept
    beside it. Returns what was done, to say it."""
    if path.is_symlink():
        if existing(path) == data:
            return f"{path} is a link and already says this. It was left as it is."
        raise Stop(f"{path} is a link to a file of yours, so it was not changed. Make the change in that file, "
                   "or remove the link and run install.py again.")
    if path.exists():
        before = existing(path)
        if before == data:
            path.chmod(0o600)
            return f"{path} was already up to date."
        if not additive(before, data):
            count, copy = 1, path.with_name(path.name + ".bak")
            while copy.is_symlink() or copy.exists():
                count += 1
                copy = path.with_name(f"{path.name}.bak-{count}")
            handle = os.open(copy, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(handle, "wb") as file:
                file.write(path.read_bytes())
            write(path, data)
            return f"Wrote {path}, readable by you only. The earlier one is in {copy}."
    write(path, data)
    return f"Wrote {path}, readable by you only."


def ask(question, proposal, pattern, hint, yes):
    if yes:
        if not re.fullmatch(pattern, proposal):
            raise Stop(f"{question}: no usable proposal. Run install.py without --yes to type one.")
        return proposal
    while True:
        try:
            answer = input(f"{question} [{proposal}]: ").strip() or proposal
        except EOFError:
            raise Stop("Stopped before the configuration was written. Nothing changed in it.")
        if re.fullmatch(pattern, answer):
            return answer
        print(f"  {hint}")


def unit_paths(text, home):
    """The absolute paths a systemd unit names where it says what it runs and where."""
    paths = []
    for line in text.splitlines():
        key, _, value = line.partition("=")
        if key.strip() not in ("ExecStart", "WorkingDirectory", "EnvironmentFile"):
            continue
        for word in re.split(r"[\s\"'=]+", value.replace("%h", str(home))):
            word = word.lstrip("-@+!:")
            if word.startswith("~/"):
                word = str(home) + word[1:]
            if word.startswith("/"):
                paths.append(Path(word))
    return paths


def real(path):
    """Where a path leads, or None when it leads nowhere. The commands refuse a path with a
    symbolic link in it, so the installer writes where each one leads."""
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return None


def pool_address(path, yaml):
    """The address a pool's own configuration serves at, or None when the file is not one."""
    try:
        config = yaml.safe_load(path.read_bytes())
        server, folder = config["server"], config["oauth"]["auth-dir"]
        if isinstance(server["host"], str) and server["host"] and type(server["port"]) is int \
                and isinstance(folder, str) and folder:
            return f"http://{server['host']}:{server['port']}"
    except Exception:
        # A file that is not a pool's configuration, whatever it holds.
        pass
    return None


def keeper_address(folder):
    """The address of the pool a Usage Keeper folder follows, as the commands read it, or None
    when the folder is not one they would accept. Of the management key in the same file,
    only whether it is there is looked at: it is never kept or printed."""
    env, history = folder / ".env", folder / "data/app.db"
    address, keyed = None, False
    try:
        if env.resolve() != env or history.resolve() != history or not history.is_file():
            return None
        for line in env.read_text().splitlines():
            name, _, value = line.partition("=")
            if name == "CPA_BASE_URL":
                address = value.strip().strip("\"'").rstrip("/")
            elif name == "CPA_MANAGEMENT_KEY":
                keyed = bool(value.strip().strip("\"'"))
    except (OSError, RuntimeError, ValueError):
        return None
    return address if keyed else None


def folders(path):
    try:
        return sorted(folder for folder in map(real, path.iterdir()) if folder and folder.is_dir())
    except OSError:
        return []


def refused(pool, scripts):
    """Whether the commands would refuse this pool, asked of their own code: the module they
    share reads the pool's configuration as they do."""
    try:
        monitor = runpy.run_path(str(scripts / "cpa_monitor.py"))
        _, accounts, _, _, _ = monitor["pool_config"](dict(config=str(pool["config"]), keeper=str(pool["keeper"])))
        return not accounts.is_dir()
    except Exception:
        return True


def check(data, scripts):
    """Have the commands read the configuration, in a folder apart, before it is written."""
    home = os.environ.get("HOME")
    with tempfile.TemporaryDirectory() as apart:
        write(Path(apart) / ".config/cpa-management/config.json", data)
        os.environ["HOME"] = apart
        try:
            runpy.run_path(str(scripts / "cpa-inventory"))["settings"]()
        except Exception:
            raise Stop("The commands would refuse this configuration, so it was not written. " + MANUAL)
        finally:
            if home is None:
                del os.environ["HOME"]
            else:
                os.environ["HOME"] = home


def unit_folders(home):
    """What each systemd user unit names, by the unit's file name."""
    named = {}
    try:
        files = sorted(path for path in (home / ".config/systemd/user").iterdir()
                       if path.suffix == ".service" and path.is_file() and re.fullmatch(SAFE, path.name))
    except OSError:
        files = []
    for file in files:
        try:
            paths = [real(path) for path in unit_paths(file.read_text(), home)]
        except (OSError, ValueError):
            continue
        named[file.name] = [path for path in paths if path]
    return named


def find_pools(home, yaml, scripts):
    """The pools of this server, from the folders its systemd user units name. Each comes
    with the units that name it, its Usage Keeper folder (None when no folder follows it)
    and whether the commands would refuse it."""
    named = unit_folders(home)
    pools = {}
    for unit, paths in named.items():
        for path in paths:
            # A unit names the pool's configuration itself, or the folder it runs from.
            if not (path.is_file() and path.suffix in (".yaml", ".yml")):
                path = real((path if path.is_dir() else path.parent) / "config.yaml")
            if path in pools:
                pools[path]["units"].append(unit)
            elif path and path.is_file():
                address = pool_address(path, yaml)
                if address:
                    pools[path] = dict(config=path, units=[unit], address=address)
    # A Keeper is a folder a unit names, or one beside a pool's folder.
    places = [path if path.is_dir() else path.parent for paths in named.values() for path in paths]
    for config in pools:
        places.extend(folders(config.parent.parent))
    keepers = {}
    for folder in places:
        address = keeper_address(folder)
        if address:
            keepers.setdefault(address, folder)
    for pool in pools.values():
        pool["keeper"] = keepers.get(pool["address"])
        pool["refused"] = bool(pool["keeper"]) and refused(pool, scripts)
    return sorted(pools.values(), key=lambda pool: str(pool["config"]))


def detect(home, before, scripts):
    """What this machine looks like, "server" or "client", with the reason, or None when nothing says."""
    if isinstance(before.get("ssh"), str):
        return "client", "its configuration names the server's SSH alias"
    if earlier_pools(before):
        return "server", "its configuration has the pools"
    try:
        import yaml
        pools = find_pools(home, yaml, scripts)
    except ImportError:
        # A Keeper tells a server before PyYAML is there to read the pools.
        pools = [path for paths in unit_folders(home).values() for path in paths
                 if keeper_address(path if path.is_dir() else path.parent)]
    return ("server", "its systemd user units name a pool or a Usage Keeper") if pools else None


def earlier_pools(before):
    """The pools an earlier run, or a hand, wrote for this server. Only whole entries count."""
    pools = before.get("pools") if "ssh" not in before else None
    whole = {}
    for entry in pools if isinstance(pools, list) else []:
        if isinstance(entry, dict) and all(isinstance(entry.get(key), str) and entry[key] for key in FIELDS) \
                and re.fullmatch(POOL, entry["name"]) and re.fullmatch(SAFE, entry["unit"]):
            whole.setdefault(entry["name"], {key: entry[key] for key in FIELDS})
    return list(whole.values())


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-").lstrip("0123456789-") or "pool"


def name_pool(proposal, taken, yes):
    base, count = proposal, 1
    while proposal in taken:
        count += 1
        proposal = f"{base}-{count}"
    while True:
        name = ask("    Name of this pool", proposal, POOL,
                   "Use lower-case letters, digits and hyphens, starting with a letter.", yes)
        if name not in taken:
            return name
        print("  Another pool already has that name.")


def server_configuration(home, before, args, scripts):
    try:
        import yaml
    except ImportError:
        raise Stop("PyYAML is required on the CPA server. Install it for the system Python (the "
                   "`python3-yaml` package on Debian and Ubuntu), then run install.py again. " + USER_SITE)
    if str(getattr(yaml, "__file__", "")).startswith(site.getusersitepackages() + os.sep):
        print("  PyYAML is installed for your user only. " + USER_SITE)
    pools = {str(pool["config"]): pool for pool in find_pools(home, yaml, scripts)}
    earlier = earlier_pools(before)
    written = {entry["config"]: entry for entry in earlier}

    def why_not(pool):
        """Why a pool the installer finds is not one it would write, or None when it would."""
        if not pool["keeper"]:
            return (f"No Usage Keeper folder, among the ones the units name and the ones beside the pool, "
                    f"has CPA_BASE_URL={pool['address']} and a management key.")
        if pool["refused"]:
            return ("The commands would refuse it: in that file, oauth.auth-dir has to be the absolute path "
                    "of the accounts folder, with no symbolic link.")
        return None

    reasons = {path: why_not(pool) for path, pool in pools.items()}
    for path, pool in pools.items():
        if reasons[path] and path not in written:
            print(f"  Left out: {path} (unit {pool['units'][0]}). {reasons[path]}")
    found = {path: pool for path, pool in pools.items() if not reasons[path]}
    if not found and not earlier:
        raise Stop("No pool found. The installer reads the systemd user units in ~/.config/systemd/user, "
                   "takes each folder with a pool's config.yaml that a unit names, and looks for the "
                   "Usage Keeper folder that follows that pool. " + MANUAL)
    proposal = args.server
    if proposal is None:
        proposal = before.get("server") if "ssh" not in before else None
        if not isinstance(proposal, str) or not re.fullmatch(SAFE, proposal):
            proposal = socket.gethostname().split(".")[0]
    server = ask("Name of this server", proposal, SAFE,
                 "Use letters, digits and : _ . @ - , starting with a letter or a digit.", args.yes)

    def entry(path, proposal, unit, keeper):
        pool = found[path]
        # What a hand chose stays, while it still serves: a unit that names the pool, and a
        # Keeper that follows it, when there is more than one.
        unit = unit if unit in pool["units"] else pool["units"][0]
        if keeper and real(Path(keeper)) == Path(keeper) and keeper_address(Path(keeper)) == pool["address"] \
                and not refused(dict(pool, keeper=keeper), scripts):
            pool = dict(pool, keeper=keeper)
        print(f"  Pool at {path}\n    Usage Keeper  {pool['keeper']}\n    systemd unit  {unit}")
        name = name_pool(proposal, taken, args.yes)
        taken.add(name)
        return dict(name=name, config=path, keeper=str(pool["keeper"]), unit=unit)

    # A second run never drops a pool: one it does not find again, or now refuses, stays as it
    # was written, and one it finds keeps its name and its place.
    taken = {pool["name"] for pool in earlier if pool["config"] not in found}
    entries = []
    for pool in earlier:
        if pool["config"] in found:
            entries.append(entry(pool["config"], pool["name"], pool["unit"], pool["keeper"]))
        else:
            reason = reasons.get(pool["config"]) or "The installer did not find it again."
            print(f"  Kept as written: pool {pool['name']} at {pool['config']}. {reason}")
            entries.append(pool)
    for path in found:
        if path not in written:
            entries.append(entry(path, slug(Path(path).parent.name), None, None))
    return dict(server=server, pools=entries)


def client_configuration(alias):
    """Ask the server, as the commands do, for its name and the names of its pools."""
    if not re.fullmatch(SAFE, alias):
        raise Stop("The SSH alias has letters, digits and : _ . @ - , and starts with a letter or a digit.")
    command = ["ssh", "-oBatchMode=yes", "-oConnectTimeout=5", "-oStrictHostKeyChecking=yes", "-oForwardAgent=no",
               "--", alias, 'python3 -IB "$HOME/.local/bin/cpa-inventory" --local']
    failure = Stop(f"The server did not answer through `ssh {alias}`. Run install.py on the server first, and "
                   "check that the alias connects without a password and with a verified host key.")
    try:
        answer = subprocess.run(command, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        raise failure
    try:
        if answer.returncode not in (0, 2):
            raise ValueError
        report = json.loads(answer.stdout)
        server = report["machine"]
        if not isinstance(report["pools"], dict) or not isinstance(report["incomplete"], list):
            raise ValueError
        # A pool the server could not read is still one of its pools.
        pools = list(dict.fromkeys([*report["pools"], *report["incomplete"]]))
        if not isinstance(server, str) or not re.fullmatch(SAFE, server) or not pools \
                or not all(isinstance(name, str) and re.fullmatch(POOL, name) for name in pools):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise failure
    return dict(server=server, ssh=alias, pools=pools)


def install():
    if sys.version_info < (3, 9):
        raise Stop("Python 3.9 or later is required.")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--client", metavar="SSH_ALIAS",
                        help="this machine is a client: ask the server behind this SSH alias for its name and pools")
    parser.add_argument("--server", metavar="NAME", help="on the server: the name it gives itself "
                        "(default: the name of an earlier run, or the host name)")
    parser.add_argument("--yes", action="store_true", help="accept what the installer proposes, without asking")
    args = parser.parse_args()
    if args.client is not None and args.server is not None:
        parser.error("--server is for the CPA server; a client takes the name from the server")
    home = Path.home().resolve()
    path = home / ".config/cpa-management/config.json"
    scripts = Path(__file__).resolve().parent
    before = existing(path)

    print("Shortcuts")
    link_commands(scripts, home)

    print("Configuration")
    alias = args.client
    if alias is None and args.server is None and isinstance(before.get("ssh"), str):
        # A second run on a client needs no option: it follows the same server.
        alias = before["ssh"]
        print(f"  This machine is a client of `ssh {alias}`, as an earlier run wrote. "
              "To make it the CPA server instead, run install.py --server NAME.")
    if alias is not None:
        data = client_configuration(alias)
        print(f"  Server {data['server']}, through `ssh {data['ssh']}`. Pools: {', '.join(data['pools'])}.")
    else:
        data = server_configuration(home, before, args, scripts)
    check(data, scripts)
    if not args.yes:
        try:
            answer = input(f"Write {path}? [Y/n]: ").strip().lower()
        except EOFError:
            answer = "n"
        if answer not in ("", "y", "yes"):
            raise Stop("The configuration was not written. Run install.py again when ready.")
    print("  " + save(path, data))
    print("Installed. Try: cpa-status")
    return 0


def main():
    try:
        return install()
    except (Stop, OSError) as stop:
        # A folder or a file the installer could not read or write: the system's words say which.
        print("install.py: " + str(stop), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
