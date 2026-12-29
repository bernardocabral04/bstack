"""Operator commands of the strict CLI route. They send no prompt and create no Cloud task.

    fleet-openai-cli whoami CODEX HOME    the IDs to pin, read from the login of a dedicated home
    fleet-openai-cli check [TARGET]       every condition of a real run at once, without private IDs
"""
import json

from . import cloudcli, config, identity
from .protocol import Outcome, blocked

USAGE = "usage: fleet-openai-cli [whoami CODEX HOME | check [TARGET]]"


def answer(status, **fields):
    return (0 if status == "ok" else 1), json.dumps({"version": 1, "status": status, **fields}, ensure_ascii=False)


def whoami(path, home):
    """Shows private IDs, to the person who configures the target. `check` never does."""
    codex = config.codex({"path": path, "version": cloudcli.REVIEWED[-1], "home": home})
    cloudcli.check_version(codex)
    return answer("ok", **identity.read(codex, cloudcli.environment(codex)))


def check(name=""):
    checks = {}
    try:
        cfg = config.load()
        _, tgt = config.target(cfg, name)
        if not tgt.get("client"):
            raise blocked("cli_target_required")
    except Outcome as out:
        return answer("blocked", checks={"config": out.reason})
    checks["config"] = "ok"
    client, failed = tgt["client"], False
    for key, step in (("client", cloudcli.check_version), ("login", cloudcli.check_login), ("user", cloudcli.check_user)):
        if failed:
            checks[key] = "not_checked"
            continue
        try:
            if key == "user" and not client.get("user"):
                raise blocked("user_unpinned")
            step(cfg["codex"], client)
            checks[key] = "ok"
        except Outcome as out:
            checks[key], failed = out.reason, True
    # Facts about the reviewed CLI, not failures: they stay in every answer so nobody plans around them.
    limits = {"environment": "checked_on_create", "archive": "archive_manual"}
    return answer("blocked" if failed else "ok", checks=checks, limits=limits,
                  **cloudcli.references(client, tgt["environment"]))


def main(args):
    try:
        if args[0] == "whoami" and len(args) == 3:
            return whoami(*args[1:])
        if args[0] == "check" and len(args) < 3:
            return check(*args[1:])
    except Outcome as out:
        return answer(out.status, reason=out.reason)
    return 2, USAGE
