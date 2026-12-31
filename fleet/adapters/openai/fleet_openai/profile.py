"""Resolved profile checks and the fixed preparation turn.

The profile chooses names from fixed allowlists. It never contributes commands, paths or text
that reaches the shell. Everything executed in the Codex task is built here.
"""
import hashlib
import json
from pathlib import Path
import re

from . import revision as revisions, tasks
from .protocol import blocked, failed

PROFILE_KEYS = {"tools", "agents", "revision", "agentHomeSync", "server", "desktop", "scope",
                "peers", "cpa", "transport", "os"}
LEVELS = ("required", "optional")
# Profile name -> executable probed with `command -v` inside the Codex Cloud VM.
COMMANDS = {
    "git": "git", "gh": "gh", "node": "node", "bun": "bun", "docker": "docker",
    "chromium": "chromium", "python": "python3", "claude": "claude", "codex": "codex",
}
WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@/-]{0,127}")
TOOL = re.compile(r"[a-z][a-z0-9-]{0,31}")


def level(value, key):
    if value in (None, "", False):
        return ""
    if value is True:
        return "required"
    if value in LEVELS:
        return value
    raise failed("invalid_profile_" + key.lower())


def normalize(profile):
    """Validate types and return the canonical profile. Unknown keys are rejected."""
    if set(profile) - PROFILE_KEYS:
        raise failed("invalid_profile")
    out = {}
    for group in ("tools", "agents"):
        items = profile.get(group) or {}
        if not isinstance(items, dict):
            raise failed("invalid_profile_" + group)
        for name, value in items.items():
            if not isinstance(name, str) or not TOOL.fullmatch(name) or value not in LEVELS:
                raise failed("invalid_profile_" + group)
        out[group] = dict(sorted(items.items()))
    sync = profile.get("agentHomeSync", False)
    if not isinstance(sync, bool):
        raise failed("invalid_profile_agent_home_sync")
    out["agentHomeSync"] = sync
    out["server"] = level(profile.get("server"), "server")
    out["desktop"] = level(profile.get("desktop"), "desktop")
    for key in ("revision", "scope", "cpa", "transport", "os"):
        value = profile.get(key, "")
        if not isinstance(value, str) or (value and not WORD.fullmatch(value)):
            raise failed("invalid_profile_" + key)
        out[key] = value
    peers = profile.get("peers", "")
    if isinstance(peers, list):
        if not all(isinstance(p, str) and WORD.fullmatch(p) for p in peers):
            raise failed("invalid_profile_peers")
    elif not isinstance(peers, str) or (peers and not WORD.fullmatch(peers)):
        raise failed("invalid_profile_peers")
    out["peers"] = peers
    return out


def digest(profile):
    raw = json.dumps(profile, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def compatibility(profile):
    """Refuse what this adapter cannot provide before any external effect.

    `desktop`, `scope`, `peers` and `cpa` stay with the coordinator. The adapter neither
    provides nor verifies them, so they never make this adapter's answer ready on their own.
    """
    if profile["os"] not in ("", "linux"):
        raise blocked("os_unsupported")
    if profile["transport"] not in ("", "tailscale"):
        raise blocked("transport_unsupported")
    if profile["agentHomeSync"]:
        raise blocked("agent_home_sync_unsupported")
    if profile["desktop"] == "required":
        raise blocked("desktop_unsupported")
    if profile["server"] == "required":
        # Persistence across turns does not establish a continuous availability guarantee.
        raise blocked("server_turn_scoped")
    for group in ("tools", "agents"):
        for name, need in profile[group].items():
            if need == "required" and name not in COMMANDS:
                raise blocked("tool_unsupported")


def probes(profile):
    """Names checked in the VM: every declared, known tool or agent."""
    names = {**profile["tools"], **profile["agents"]}
    return sorted(n for n in names if n in COMMANDS)


def expected(profile, cli=False):
    """Names in the receipt. The pinned image CLI is reported as `fleet`."""
    return sorted(probes(profile) + (["fleet"] if cli else []))


def cli_check(cli):
    """Shell lines that set cli=1 only for the pinned executable answering with its pinned profile.

    The command and envelope are those checked by the image installer (scripts/images).
    """
    if not cli:
        return ""
    path, sha, digest = cli["path"], cli["sha256"], cli["profile"]
    assert re.fullmatch(r"/[A-Za-z0-9._/-]+", path) and ".." not in path
    assert re.fullmatch(r"[0-9a-f]{64}", sha) and re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
    envelope = ("import json,sys; v=json.load(sys.stdin); d=v.get(\"data\") or {}; "
                f"sys.exit(not (v.get(\"version\")==1 and v.get(\"status\")==\"ok\" and d.get(\"digest\")==\"{digest}\"))")
    return f"""cli=0
if test -f {path} && test -x {path} && echo '{sha}  {path}' | sha256sum --check --status - \\
    && "${{clean[@]}}" {path} profile show default --json 2>/dev/null | python3 -IB -c '{envelope}'; then
  cli=1
fi
tools="${{tools:+$tools,}}fleet:$cli"
"""


def preparation(*, nonce, name, generation, port, t3_path, t3_version, profile, fetch=False, persistent=False, cli=None):
    assert re.fullmatch(r"[0-9a-f]{32}", nonce)
    assert re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", name) and type(generation) is int
    assert type(port) is int and 1024 <= port <= 65535
    assert re.fullmatch(r"/[A-Za-z0-9._/-]+", t3_path) and ".." not in t3_path
    assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", t3_version)
    pairs = " ".join(f"{n}:{COMMANDS[n]}" for n in probes(profile))
    if fetch and t3_version != "0.1.16":
        raise blocked("version_unpinned")
    strip = "--strip-components=1 " if persistent else ""
    executable = "t3" if persistent else "t3-0.1.16-linux-x64/t3"
    download = f"""
if ! test -x "$t3"; then
  test "$(uname -sm)" = "Linux x86_64" || fail architecture
  curl -q --proto '=https' --proto-redir '=https' -fsSL --connect-timeout 12 --max-time 90 -o t3.tgz https://github.com/pingdotgg/t3code/releases/download/v0.1.16/t3-0.1.16-linux-x64.tar.gz || fail download
  echo 'f1ba7ef3a640126cfdffd328e2ddbc3d634aa251189889f10b2242a481d413ca  t3.tgz' | sha256sum --check --status - || fail checksum
  tar {strip}--no-same-owner -xzf t3.tgz || fail extract
  t3="$base/{executable}"
fi
""" if fetch else ""
    prefix = f"""set -eu
runner=()
if [ "$(id -u)" = 0 ]; then
  runner=(setpriv --reuid=nobody --regid="$(id -g nobody)" --clear-groups --no-new-privs)
fi
"${{runner[@]}}" bash --noprofile --norc -s <<'FLEET_PROBE'
set -eu
umask 077
test "$(id -u)" != 0
"""
    setup = f"""fail() {{ echo "FLEET_FAIL {nonce} $1"; exit 1; }}
cd "$base"
boot=$(sha256sum /proc/sys/kernel/random/boot_id | cut -d' ' -f1)
tools=""
for pair in {pairs}; do
  if command -v "${{pair#*:}}" >/dev/null 2>&1; then tools="$tools,${{pair%%:*}}:1"; else tools="$tools,${{pair%%:*}}:0"; fi
done
tools=${{tools#,}}
t3={t3_path}
{download}
mkdir home
clean=(env -i HOME="$base/home" T3CODE_HOME="$base/state" PATH=/usr/bin:/bin LANG=C.UTF-8 TMPDIR="$base/home" DISABLE_TELEMETRY=1)
test -x "$t3" && test "$("${{clean[@]}}" "$t3" --version 2>/dev/null)" = "t3 v{t3_version}" || fail version
{cli_check(cli)}"""
    return prefix, setup


def script(*, nonce, name, generation, port, t3_path, t3_version, profile, fetch=False, sample=False, cli=None,
           first_task=None, diagnostics=True, revision=None):
    prefix, setup = preparation(nonce=nonce, name=name, generation=generation, port=port,
                                t3_path=t3_path, t3_version=t3_version, profile=profile, fetch=fetch, cli=cli)
    if diagnostics:
        source = Path(__file__).with_name("startup.py").read_text()
        probe = f"""result=$("${{clean[@]}}" python3 -IB - "$t3" {port} {int(sample)} 2>/dev/null <<'FLEET_STARTUP'
{source}FLEET_STARTUP
) || fail startup
read -r status env_id times first last <<<"$result"
test "$status" = ready || fail "$result"
"""
    else:
        probe = legacy_probe(port, sample)
    startup = " startup=$times" if diagnostics else ""
    window = " window=$first-$last" if sample else ""
    task_sh = tasks.shell(first_task, nonce=nonce, name=name, generation=generation, revision=revision)
    line = (f'"FLEET_PREP {nonce} $boot $(id -u) t3=1 env=$env_id tools=${{tools:--}}{startup}{window}'
            f'{"${firsttask}" if task_sh else ""}"')
    answer = "echo " + line
    if revision:
        # The result shares the frame, so an oversized line is an explicit failure.
        answer = f'line={line}\ntest ${{#line}} -le {revisions.LINE} || fail output\necho "$line"'
    return prefix + f"""base=$(mktemp -d /tmp/fleet-{name}-g{generation}.XXXXXXXX)
pid=
cleanup() {{
  if [ -n "$pid" ]; then kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true; pid=; fi
  cd /tmp
  rm -rf -- "$base"
}}
trap cleanup EXIT
{setup}closed() {{ python3 -IB -c 'import socket,sys;sys.exit(socket.socket().connect_ex(("127.0.0.1",{port}))==0)'; }}
closed || fail busy
{probe}{task_sh}cleanup
trap - EXIT
closed && test ! -e "$base" || fail cleanup
{answer}
FLEET_PROBE
"""


def legacy_probe(port, sample):
    """Reconstruct the exact pre-RC120 hybrid prompt for outstanding receipts only."""
    check = (f"import sys,urllib.request;"
             f"sys.exit(urllib.request.urlopen('http://127.0.0.1:{port}/',timeout=1).status!=200)")
    monitor = f"""
first=$(date +%s%3N)
for i in {{1..10}}; do
  sleep 1
  kill -0 "$pid" 2>/dev/null || fail exited
  python3 -IB -c "{check}" 2>/dev/null || fail http
done
last=$(date +%s%3N)
""" if sample else ""
    return f"""\
"${{clean[@]}}" "$t3" serve --base-dir "$base/state" --host 127.0.0.1 --port {port} --no-browser </dev/null >/dev/null 2>&1 &
pid=$!
for i in $(seq 1 150); do
  kill -0 "$pid" 2>/dev/null || fail exited
  if python3 -IB -c "{check}" 2>/dev/null; then break; fi
  sleep 0.2
done
python3 -IB -c "{check}" 2>/dev/null || fail http
{monitor}test -s "$base/state/userdata/environment-id" || fail identity
env_id=$(head -c 128 "$base/state/userdata/environment-id" | tr -cd 'A-Za-z0-9_-')
"""


def prompt(body):
    source = ("If absent, fetch the official T3 release over HTTPS and verify its pinned SHA-256. "
              if "curl -q" in body else "Use only the preinstalled T3, no external calls. ")
    if "task=" + tasks.GIT_ROUNDTRIP in body:
        source += ("After T3 answers, run the fixed Git object round trip in a fresh temporary repository "
                   "without hooks, config or commits. ")
    if "profile show default --json" in body:
        source += "Check the preinstalled Fleet CLI by its pinned SHA-256 before running it once. "
    timeout = 210 if "FLEET_STARTUP" in body and "curl -q" in body else 160
    return ("Fleet preparation for my disposable Codex Cloud task. Run this Bash block once "
            f"in the foreground with a {timeout} second timeout. " + source +
            "Run T3 unprivileged on loopback only, then stop it and remove only its temporary data. "
            "No repository changes, commits, credentials, other network calls or retries. "
            "Return only the exact FLEET_PREP or FLEET_FAIL line in a code block or the failing step.\n"
            "```bash\n" + body + "```")


def result(text, nonce, profile, cli=False, first_task=None, diagnostics=False, sample=None):
    """Parse the preparation line for this nonce. None when absent.

    With `first_task` the receipt's task field is kept for tasks.check. Without it, it is ignored."""
    pattern = (r"FLEET_PREP " + re.escape(nonce) + r" ([0-9a-f]{64}) ([0-9]{1,10}) t3=([01]) "
               r"env=([A-Za-z0-9_-]{8,128}|-) tools=((?:[a-z][a-z0-9-]*:[01])(?:,[a-z][a-z0-9-]*:[01])*|-)"
               r"(?![A-Za-z0-9_,:-])(?: startup=([0-9]{1,5}),([0-9]{1,5}))?(?! startup)"
               r"(?: window=([0-9]{13})-([0-9]{13}))?"
               r"(?: task=([a-z0-9-]{1,32}):([0-9a-f]{40}))?(?![A-Za-z0-9_,:=-])")
    found = set(re.findall(pattern, text))
    failures = set(re.findall(r"FLEET_FAIL " + re.escape(nonce) + r" ([a-z_]{2,20})\b"
                              r"(?: startup=(-?\d{1,5},\d{1,9},\d{1,3},(?:-|[+-]?\d{1,3}))(?![\w,]))?", text))
    if len(found) + len(failures) > 1:
        raise failed("ambiguous_result")
    if failures:
        reason, details = failures.pop()
        if reason in ("early_exit", "timeout_identity", "timeout_http"):
            raise failed("probe_" + reason, startup=startup_failure(reason, details))
        raise failed("probe_" + reason)
    if not found:
        return None
    boot, uid, t3, env, tools, identity, ready, first, last, task, blob = found.pop()
    extra = {"window": [int(first), int(last)]} if first else {}
    if identity:
        if not int(uid) or not int(identity) <= int(ready) < 60000:
            raise failed("invalid_startup")
        if sample is not None and (sample != bool(first) or first and int(last) - int(first) < 10000):
            raise failed("invalid_window")
        extra["startup"] = dict(state="ready", identityMs=int(identity), elapsedMs=int(ready),
                                http=200, exitCode=None)
    elif diagnostics:
        raise failed("startup_missing")
    if first_task and task:
        extra["firstTask"] = {"id": task, "blob": blob}
        if first_task == revisions.OPERATION:
            extra["firstTask"].update(revisions.read(text, blob))
    seen = {} if tools == "-" else dict(item.split(":") for item in tools.split(","))
    if sorted(seen) != expected(profile, cli):
        raise failed("result_mismatch")
    return {**extra, "bootId": boot, "uid": int(uid), "t3": t3 == "1",
            "environmentId": "" if env == "-" else env,
            "tools": {k: v == "1" for k, v in sorted(seen.items())}}


def startup_failure(reason, details):
    if not details:
        raise failed("invalid_startup")
    identity, elapsed, status, code = details.split(",")
    first, ms, http = int(identity), int(elapsed), int(status)
    exit_code = None if code == "-" else int(code)
    expected_reason = ("early_exit" if exit_code is not None else
                       "timeout_identity" if first < 0 else "timeout_http")
    if (reason != expected_reason or not -1 <= first <= ms or first >= 60000
            or http and (first < 0 or not 100 <= http <= 599)
            or (ms < 60000 if exit_code is None else not -255 <= exit_code <= 255)):
        raise failed("invalid_startup")
    return dict(state=reason, identityMs=None if first < 0 else first, elapsedMs=ms, http=http, exitCode=exit_code)


def evaluate(prep, profile, cli=False):
    """Adapter-side readiness from a parsed preparation result."""
    if cli and not prep["tools"].get("fleet"):
        raise blocked("fleet_cli_missing")
    if not prep["t3"]:
        raise blocked("t3_unavailable")
    if not prep["environmentId"]:
        raise blocked("t3_identity_missing")
    for group in ("tools", "agents"):
        for name, need in profile[group].items():
            if need == "required" and not prep["tools"].get(name):
                raise blocked("tool_missing")
