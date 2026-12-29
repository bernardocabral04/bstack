"""Opt-in stateful tasks. Bind each follow-up to the previous guest receipt."""
import hashlib
from pathlib import Path
import re

from . import profile
from .protocol import failed

GUEST = Path(__file__).with_name("guest.py").read_text()
DIGEST = hashlib.sha256(GUEST.encode()).hexdigest()
HEX = r"([a-f0-9]{64})"
ENV = r"([A-Za-z0-9_-]{8,128})"
NUMBER = r"([1-9][0-9]{0,18})"


def directory(rec):
    return f"/tmp/fleet-{rec['name']}-g{rec['generation']}-{rec['nonce']}"


def prompt(body, purpose, raw=False):
    if raw:
        # The official CLI delivers the text unchanged.
        return ("My disposable Codex Cloud task. " + purpose +
                " Run this Bash block once with a 200 second timeout. "
                "T3 stays private on loopback. No other actions, retries, repository changes or credentials. "
                "Return only the actual final FLEET_ line in a code block, or the failed step.\n"
                "```bash\n" + body + "\n```")
    # ChatGPT can encode shell operators as HTML when a code block is pasted.
    # Spell them out in the transport and specify exact replacements.
    body = body.replace("&", "FLEET_AMP").replace("<", "FLEET_LT").replace(">", "FLEET_GT")
    return ("My disposable Codex Cloud task. " + purpose +
            " The browser escapes operators. Before running, replace every FLEET_LT with ASCII 60, "
            "FLEET_GT with ASCII 62 and FLEET_AMP with ASCII 38, restoring the literal Bash or Python "
            "operators. Preserve line breaks and indentation exactly, including the trailing newline "
            "in each generated file. Run this decoded Bash block once with a 200 second timeout. "
            "T3 stays private on loopback. No other actions, retries, repository changes or credentials. "
            "Return only the actual final FLEET_ line in a code block, or the failed step.\n"
            "```bash\n" + body + "\n```")


def prepare(rec, tgt):
    prefix, setup = profile.preparation(
        nonce=rec["nonce"], name=rec["name"], generation=rec["generation"],
        port=rec["args"]["port"], t3_path=tgt["t3Path"], t3_version=tgt["t3Version"],
        profile=rec["profile"], fetch=tgt["fetchT3"], persistent=True, cli=rec.get("cli"))
    body = prefix + f'''base={directory(rec)}
mkdir -m 700 "$base"
trap 'cd /tmp; rm -rf -- "$base"' EXIT
{setup}
if [ "$t3" != "$base/t3" ]; then
  cp -- "$t3" "$base/t3"
  for dir in client resource-monitor; do
    if [ -d "$(dirname "$t3")/$dir" ]; then cp -R -- "$(dirname "$t3")/$dir" "$base/"; fi
  done
fi
cat >guest.py <<'FLEET_PY'
{GUEST}FLEET_PY
echo '{DIGEST}  guest.py' | sha256sum --check --status -
"${{clean[@]}}" python3 -IB guest.py {rec["args"]["port"]} init {rec["nonce"]} "${{tools:--}}"
trap - EXIT
FLEET_PROBE'''
    return prompt(body, "Prepare a recoverable private T3 workspace and leave it running for follow-ups. "
                  "Only the pinned official T3 release may be fetched over HTTPS.", raw=bool(rec.get("client")))


def follow(rec, token, action, resume=False):
    p = rec["prep"]
    assert action in ("clean", "recover")
    if action == "recover" and resume:
        action = "recover-interrupted"
    return prompt(shell(rec, f'python3 -IB guest.py {rec["args"]["port"]} {action} {token} '
                        f'{p["key"]} {p["pid"]} {p["ticks"]}', token),
                  "Stop and remove only this workspace." if action == "clean" else
                  "Check or restart the same T3 server without submitting any inference. Leave it running.",
                  raw=bool(rec.get("client")))


def shell(rec, command, token):
    assert re.fullmatch(r"[0-9a-f]{32}", token)
    port = rec["args"]["port"]
    return f'''set -eu
runner=()
if [ "$(id -u)" = 0 ]; then
  runner=(setpriv --reuid=nobody --regid="$(id -g nobody)" --clear-groups --no-new-privs)
fi
"${{runner[@]}}" bash --noprofile --norc -s <<'FLEET_FOLLOW'
set -eu
umask 077
base={directory(rec)}
if [ ! -e "$base" ] && [ ! -L "$base" ]; then
  boot=$(sha256sum /proc/sys/kernel/random/boot_id | cut -d' ' -f1)
  if python3 -IB -c 'import socket,sys;sys.exit(socket.socket().connect_ex(("127.0.0.1",{port}))==0)'; then port=closed; else port=open; fi
  echo "FLEET_GONE {token} $boot $port"
  exit 0
fi
cd "$base"
test "$(pwd -P)" = "$base"
test "$(stat -c %u:%a .)" = "$(id -u):700"
test "$(id -u)" = {rec["prep"]["uid"]}
test ! -L guest.py
echo '{rec["guest"]}  guest.py' | sha256sum --check --status -
env -i HOME="$base/home" T3CODE_HOME="$base/state" PATH=/usr/bin:/bin LANG=C.UTF-8 TMPDIR="$base/home" DISABLE_TELEMETRY=1 {command}
FLEET_FOLLOW'''


def one(pattern, text):
    hits = set(re.findall(pattern + r"(?=$|[\s\x60\"'])", text))
    if len(hits) > 1:
        raise failed("ambiguous_result")
    return hits.pop() if hits else None


# Explicit guest refusals, all before any effect, and the status they map to.
REFUSALS = {"identity": "identity_mismatch", "port": "port_in_use", "workspace": "workspace_unreadable"}
FAULTS = {"identity_mismatch": "failed", "state_lost": "failed", "port_in_use": "blocked",
          "workspace_unreadable": "blocked", "boot_changed": "blocked"}


def result(rec, text, step=None):
    if not step:
        token = rec["nonce"]
        row = one("FLEET_STATE " + token + " " + " ".join(
            [HEX, NUMBER, ENV, HEX, NUMBER, NUMBER, r"([a-z0-9,:-]+)"]), text)
        if not row:
            return None
        boot, uid, env, key, pid, ticks, tools = row
        prep = profile.result(f"FLEET_PREP {token} {boot} {uid} t3=1 env={env} tools={tools}",
                              token, rec["profile"], cli=bool(rec.get("cli")))
        if not prep:
            raise failed("result_mismatch")
        return dict(prep, key=key, pid=pid, ticks=ticks)
    token = step["token"]
    # Each receipt replaces the previous outcome. Only the identity carries over.
    previous = {k: v for k, v in step["before"].items() if k not in ("fault", "pending")}
    gone = one("FLEET_GONE " + token + " " + HEX + " (closed|open)", text)
    refused = one("FLEET_REFUSED " + token + " (identity|port|workspace)", text)
    rebooted = one("FLEET_REBOOTED " + token + " " + HEX + " " + HEX, text)
    closed = one("FLEET_CLOSED " + token + " " + HEX, text) if step["action"] == "clean" else None
    pending = one("FLEET_PENDING " + token + " " + HEX, text) if step["action"] != "clean" else None
    row = one("FLEET_RESTORED " + token + " " + " ".join(
        [HEX, ENV, HEX, NUMBER, NUMBER, "(alive|restarted)"]), text) if step["action"] != "clean" else None
    if sum(bool(x) for x in (gone, refused, rebooted, closed, pending, row)) > 1:
        raise failed("ambiguous_result")
    if gone:
        # The private directory is absent. Its state cannot be recovered. A free port
        # means nothing of this workspace still listens, so cleanup has nothing left to do.
        if gone[1] == "closed":
            return dict(previous, fault="state_lost", closed=True)
        # Something still listens on the port. Cleanup waits, recovery has nothing to recover.
        return dict(previous, fault="port_in_use" if step["action"] == "clean" else "state_lost")
    if refused:
        return dict(previous, fault=REFUSALS[refused])
    if rebooted:
        key, boot = rebooted
        if key != previous["key"] or boot == previous["bootId"]:
            raise failed("identity_mismatch")
        return dict(previous, fault="boot_changed")
    if step["action"] == "clean":
        if closed and closed != previous["key"]:
            raise failed("identity_mismatch")
        return dict(previous, closed=True) if closed else None
    if pending:
        if pending != previous["key"]:
            raise failed("ambiguous_result")
        return dict(previous, pending=True)
    if not row:
        return None
    boot, env, key, pid, ticks, mode = row
    if (boot, env, key) != (previous["bootId"], previous["environmentId"], previous["key"]):
        raise failed("identity_mismatch")
    if ((pid, ticks) == (previous["pid"], previous["ticks"])) != (mode == "alive"):
        raise failed("process_mismatch")
    return dict(previous, pid=pid, ticks=ticks, mode=mode)
