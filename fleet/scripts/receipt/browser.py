"""Authenticated Chrome steps outside the interval managed by the reserve."""

import asyncio
import json
import re
import secrets
import shlex
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "adapters/anthropic"))
from fleet_anthropic import claude, config


def prompt(params):
    source = (HERE / "guest42.py").read_text()
    arg = shlex.quote(json.dumps(params, sort_keys=True, separators=(",", ":")))
    routes = params["url"] + "/poll"
    purpose = "The secondary route only acknowledges that stop."
    if "standby" in params:
        routes += " and " + params["standby"] + "/poll"
        if params.get("recoverStop"):
            purpose = (
                "The secondary route can return the same signed stop decision if delivery fails, "
                "and receive the stop acknowledgement. It cannot start work."
            )
    notice = (
        "Immediately before stopping, it also sends one signed delivery notice to the primary route. "
        if params.get("cutOnDelivery")
        else ""
    )
    actions = "wait, read, close and done"
    if params.get("cancelReserved"):
        actions = "wait, read, close, cancel and done"
        notice += (
            "I also authorize a signed cancel action before dispatch. It verifies there is "
            "no work, stops only this test T3 and removes this disposable generation. "
        )
    return f"""Fleet CHANNEL {params["marker"]}. For this step I authorize my disposable Fleet VM to
contact only {routes} via HTTPS, including while my separate Git task runs.
These temporary tunnels belong to this Fleet test. The operator runs the primary
on the reserve machine and the secondary, when present, on the authority.
Review the script first. Only the test generation matching this session, boot,
environment and seal may be stopped and removed. No other state is in scope.
The earlier localhost restriction applied to earlier steps. Run this one command exactly once
as a background Bash task (run_in_background=true). It decrypts temporary authentication keys
for this session, polls for one authorized receipt, sends only its authenticated digest,
and accepts only authenticated {actions} protocol actions. I authorize
close to stop only this test T3 and remove this disposable generation's state after
confirmation. {notice}{purpose} Neither route supplies
arbitrary shell commands, tools or paths.
Do not wait for the background job and do not stop it. Do not retry or edit it. Do not print
credentials, URLs or files. After launching, reply with only the word STARTED,
a space and the CHANNEL marker from the first line. Then end your turn.

python3 -IB - {arg} <<'FLEET_BACKGROUND'
{source}
FLEET_BACKGROUND"""


def started(snapshot, marker):
    # The request, tool output and suggested replies are not launch confirmations.
    return any(
        re.fullmatch(
            r"- paragraph \[ref=[a-zA-Z0-9_-]+\]: STARTED " + re.escape(marker),
            line.strip(),
        )
        for line in snapshot.splitlines()
    )


async def session(info, action):
    cfg = config.load(environ={}, home=d / "close")
    assert claude.session_hash(info["session"]) == info["sessionHash"]
    assert info["externalId"] == "ant-" + info["sessionHash"][:32]
    async with claude.mac_chrome(cfg) as chrome:
        ui = claude.Claude(chrome, cfg, cfg.target("default"))
        try:
            await ui.open(claude.CLOUD + "/" + info["session"])
            await action(ui)
        finally:
            await ui.finish()


async def execute(ui):
    if op == "archive":
        flag = d / "archive.sent"

        async def mark():
            flag.touch(exist_ok=False)

        if flag.exists():
            assert await ui.archived(info["session"])
        else:
            assert await ui.archive(info["session"], mark)
        return
    assert op in ("open", "open-held")
    params = json.load(sys.stdin)
    marker = secrets.token_hex(8)

    async def confirm():
        (d / "channel.sent").touch(exist_ok=False)

    await ui.send(prompt(dict(params, marker=marker)), marker, confirm)
    if op == "open":
        assert await ui.wait(lambda s: started(s, marker), 120)


if __name__ == "__main__":
    d, op = Path(sys.argv[1]), sys.argv[2]
    info = json.loads((d / "archive.json").read_bytes())
    asyncio.run(session(info, execute))
    if op == "open-held":
        # The request was delivered. Chrome is detached and no STARTED was awaited.
        (d / "channel.held").touch(exist_ok=False)
        time.sleep(10)
        (d / "channel.held").unlink()
        raise SystemExit(75)
