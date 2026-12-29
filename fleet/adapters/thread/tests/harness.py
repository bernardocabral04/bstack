"""Runs fleet-thread with a fictitious machine identity. Never reads the real one.

Usage: harness.py FACTS.json ADAPTER SSH_PREFIX.json|- [adapter args...]

With an SSH prefix file, `ssh_argv` is replaced by that prefix followed by the
pinned adapter path and digest, so no SSH client ever runs.
"""

import json
import sys
import types

facts, adapter, prefix = sys.argv[1:4]
module = types.ModuleType("fleet_thread")
module.__file__ = adapter
sys.modules["fleet_thread"] = module
with open(adapter, "rb") as handle:
    exec(compile(handle.read(), adapter, "exec"), module.__dict__)


def fake_facts():
    with open(facts) as handle:
        return json.load(handle)


module.machine_facts = fake_facts
if prefix != "-":
    with open(prefix) as handle:
        head = json.load(handle)
    module.ssh_argv = lambda ssh, known: [*head, ssh["adapterPath"], ssh["adapterDigest"]]
sys.exit(module.entry(sys.argv[4:]))
