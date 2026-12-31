"""Tie the single run of ../../rc151/anthropic-once/once.py to one hosted session, one model and one effort.

    bound.py hook    Claude Code hook. Every step and refusal of once.py comes first and is unchanged.
    bound.py         The approved command. Runs task.py once and prints one receipt.

once.py sits next to this file in the laboratory repository, byte for byte. The state gains one file after `request`
and one after `call`. If either was not written, nothing runs and the copy is spent.

Names from https://code.claude.com/docs/en/hooks#common-input-fields, /env-vars and /cloud-environments:
`model` (2.1.345 or later), `effort.level`, CLAUDE_EFFORT and CLAUDE_CODE_REMOTE_SESSION_ID. The `session_id` of the
event is another identifier and is never used as the hosted one. Only digests are stored or printed.
"""
from functools import partial
import io
import json
import os
from pathlib import Path
import re
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
import once  # noqa: E402

# https://platform.claude.com/docs/en/models/haiku-5-5/migration-guide: a fixed ID, without date or alias.
MODEL, EFFORT = "claude-haiku-5-5", "low"
SESSION = re.compile("cse_[A-Za-z0-9]{24}")
BASE = SimpleNamespace(prompt=once.prompt, call=once.call, hook=once.hook, run=once.run, receipt=once.receipt)
need = once.need


def remote(env):
    value = env.get("CLAUDE_CODE_REMOTE_SESSION_ID")
    need(env.get("CLAUDE_CODE_REMOTE") == "true" and value, "remote_missing")
    need(SESSION.fullmatch(value), "remote_invalid")
    return {"remoteSha256": once.digest(value.encode())}


def turn(doc, required):
    """The model and effort of the event. The prompt event is not documented to have them, so there they may be absent."""
    if required or "model" in doc:
        need("model" in doc, "model_missing")
        need(type(doc["model"]) is str and doc["model"], "model_invalid")
        need(doc["model"] == MODEL, "model_mismatch")
    if required or "effort" in doc:
        need("effort" in doc, "effort_missing")
        effort = doc["effort"]
        need(type(effort) is dict and set(effort) == {"level"} and type(effort["level"]) is str, "effort_invalid")
        need(effort["level"] == EFFORT, "effort_mismatch")


def binding(here):
    return {**here, "model": MODEL, "effort": EFFORT}


def linked(before, values):
    return once.encode({"after": once.digest(once.step(before)), **values})


def proven(name, before, values):
    found = once.step(name)
    need(found is not None, "binding_missing")
    need(found == linked(before, values), "binding_changed")


def prompt(gate, doc, env):
    reason = BASE.prompt(gate, doc, env)
    if reason:
        return reason
    try:
        turn(doc, required=False)
        need(once.claim("request_bound", linked("request", remote(env))), "binding_changed")
    except once.Refused as error:
        return str(error)


def call(gate, doc, env):
    """once.py has already spent the authorization here, so a refusal of this function is final."""
    reason = BASE.call(gate, doc, env)
    if reason:
        return reason
    try:
        turn(doc, required=True)
        here = remote(env)
        proven("request_bound", "request", here)
        need(once.claim("call_bound", linked("call", binding(here))), "binding_changed")
    except once.Refused as error:
        return str(error)


def unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("event_invalid")
    return dict(pairs)


def hook(stdin, env):
    text = stdin.read()
    json.loads(text, object_pairs_hook=unique)  # A repeated name has no single value.
    BASE.hook(io.StringIO(text), env)


def receipt(seen, *public):
    """The receipt of once.py with the binding. Anyone can still write this line."""
    return once.encode({**json.loads(BASE.receipt(*public)), "version": 2, **seen})


def run(env):
    need(once.step("request") and once.step("call"), "proof_missing")
    here, level = remote(env), env.get("CLAUDE_EFFORT")
    need(level, "effort_missing")
    need(level == EFFORT, "effort_mismatch")
    seen = binding(here)
    proven("request_bound", "request", here)
    proven("call_bound", "call", seen)
    once.receipt = partial(receipt, seen)
    BASE.run(env)


def main(args):
    once.prompt, once.call, once.hook, once.run = prompt, call, hook, run
    return once.main(args)


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main(sys.argv[1:]))
