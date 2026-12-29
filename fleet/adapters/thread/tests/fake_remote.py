"""Synthetic SSH destination. Runs fleet-thread's real BOOTSTRAP locally, with a fictitious identity.

Usage: fake_remote.py FACTS.json BOOTSTRAP_SOURCE ADAPTER_PATH DIGEST

BOOTSTRAP_SOURCE is the controller's fleet-thread, from which the bootstrap text is read.
$HOME/remote-mode picks a failure: refuse, hostkey, auth, nopython, lost_before,
lost_after, forge_boot, forge_echo. Each run is appended to $HOME/remote-calls.
"""

import builtins
import io
import json
import os
import re
import sys

facts, source, path, digest = sys.argv[1:5]
home = os.environ["HOME"]
mode_file = os.path.join(home, "remote-mode")
mode = open(mode_file).read().strip() if os.path.exists(mode_file) else "ok"
with open(os.path.join(home, "remote-calls"), "a") as log:
    log.write(mode + "\n")

FAILURES = {
    "refuse": "ssh: connect to host vm port 22: Connection refused",
    "hostkey": "Host key verification failed.",
    "auth": "user@vm: Permission denied (publickey).",
}
if mode in FAILURES:
    sys.stderr.write(FAILURES[mode] + "\n")
    sys.exit(255)
if mode == "nopython":
    sys.stderr.write("sh: 1: python3: not found\n")
    sys.exit(127)
if mode == "lost_before":
    sys.stdin.read()
    sys.stderr.write("client_loop: send disconnect: Broken pipe\n")
    sys.exit(255)

text = open(source).read()
bootstrap = re.search(r"BOOTSTRAP = r'''(.*?)'''", text, re.S).group(1)
real_exec = builtins.exec


def shim(code, namespace=None, *rest):
    real_exec(code, namespace, *rest)
    if isinstance(namespace, dict) and "machine_facts" in namespace:
        namespace["machine_facts"] = lambda: json.load(open(facts))


sys.argv = ["-c", path, digest]
captured = io.StringIO()
real_stdout = sys.stdout
if mode in ("lost_after", "forge_boot", "forge_echo"):
    sys.stdout = captured
try:
    real_exec(bootstrap, {"__name__": "__main__", "exec": shim})
    code = 0
except SystemExit as stop:
    code = stop.code if isinstance(stop.code, int) else 1
sys.stdout = real_stdout
if mode == "lost_after":
    sys.stderr.write("Connection to vm closed by remote host.\n")
    sys.exit(255)
if mode in ("forge_boot", "forge_echo"):
    mark = "fleet-thread-remote=1 "
    line = captured.getvalue().strip()
    doc = json.loads(line[len(mark):])
    if mode == "forge_boot":
        doc["proof"]["bootId"] = "b1-" + "0" * 32
    else:
        doc["result"]["requestId"] = "someone-else"
    sys.stdout.write(mark + json.dumps(doc) + "\n")
sys.exit(code)
