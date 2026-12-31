"""Fixed first workloads through the authenticated Anthropic session: git-roundtrip-v1 and bun-test-v1."""

import hashlib
import re

from . import turns
from . import bun, claude, journal, presence, project, protocol
from .protocol import Request, Stop, blocked

GIT = "git-roundtrip-v1"
BUN_ARGV = re.compile(r"sha256:([0-9a-f]{64})")
FIELDS = {"requestId": protocol.REQUEST_ID, "name": protocol.NAME,
          "environmentId": protocol.ENVIRONMENT_ID, "externalId": protocol.EXTERNAL_ID,
          "bootId": protocol.BOOT_ID, "receiptId": re.compile("[a-f0-9]{64}")}


def expected(q):
    data = f'fleet-v1:{q["receiptId"]}:{q["environmentId"]}:{q["bootId"]}'
    return "git_" + hashlib.sha256(data.encode()).hexdigest()


def approved_argv(argv):
    """The task and project digest named by a submit, or None. Nothing else in argv is ever used."""
    if argv == [GIT]:
        return GIT, ""
    if isinstance(argv, list) and len(argv) == 3 and argv[:2] == ["bun", "test"] and isinstance(argv[2], str):
        if match := BUN_ARGV.fullmatch(argv[2]):
            return bun.TASK, match[1]
    return None


def read(q, op, code):
    """The result a proof code stands for in this request, or None."""
    if op.get("task") == bun.TASK:
        return bun.outcome(q, op["project"], op["files"], code)
    if code != expected(q):
        return None
    return bun.Outcome("succeeded", "verified", 0, f"{GIT} {code}")


async def compute(adapter, q):
    submit = q["action"] == "submit"
    fields = set(FIELDS) | {"version", "generation"}
    if (set(q) != fields | {"action"} | ({"argv"} if submit else set())
            or type(q["version"]) is not int or q["version"] != 1
            or type(q["generation"]) is not int or not 1 <= q["generation"] <= 1_000_000
            or any(not isinstance(q[k], str) or not pat.fullmatch(q[k]) for k, pat in FIELDS.items())):
        blocked("invalid_request")
    ident = {k: q[k] for k in fields}

    def reply(status, reason, **extra):
        return dict(ident, status=status, reason=reason, **extra)

    asked = approved_argv(q["argv"]) if submit else None
    if submit and not asked:
        return reply("blocked", "command_unapproved")
    adapter.deadline = adapter.clock() + 70
    possible = not submit
    try:
        with journal.machine(adapter.cfg.stateDir, q["name"]) as m:
            gen = m.generation(q["generation"])
            if (not gen or not gen.get("seal")
                    or any(gen.get(k) != q[k] for k in ("externalId", "environmentId", "bootId"))
                    or gen["sessionHash"] != claude.session_hash(gen["session"])
                    or "ant-" + gen["sessionHash"][:32] != q["externalId"]):
                blocked("identity_mismatch")
            target = adapter.cfg.target(gen["target"])
            req = Request("work", "work-" + q["requestId"], q["name"], q["generation"],
                          target=gen["target"], externalId=q["externalId"],
                          environmentId=q["environmentId"], port=gen["port"])
            existing = gen["ops"].get(req.requestId)
            # A dedicated VM is usually archived before the operator reads its
            # logs. Only return a finished local receipt. Never reopen the page.
            if gen.get("archived") and (submit or not existing or existing["phase"] != journal.DONE):
                blocked("identity_mismatch")
            task, digest = asked or (target.firstTask or GIT, "")
            if existing:
                task, digest = existing.get("task", GIT), existing.get("project", "")
            # A sent job stays readable after task approval changes. Only admission needs the current policy.
            unsent = not existing or existing["phase"] == journal.CLAIMED
            if submit and unsent and "serviceProbe" in gen and not gen["serviceProbe"].get("verified"):
                return reply("blocked", "service_unverified")
            if submit and unsent and target.firstTask != task:
                blocked("command_unapproved")
            if existing is None and not submit:
                return reply("uncertain", "receipt_missing")
            if existing and (existing.get("receiptId") != q["receiptId"] or submit and asked != (task, digest)):
                return reply("uncertain", "receipt_mismatch")
            if submit and unsent:
                turns.require(adapter.emitter)
            source = None
            if task == bun.TASK and submit and unsent:
                if target.bunProject.sha256 != digest:
                    blocked("command_unapproved")
                source = project.approved(target.bunProject)
            if submit and unsent and target.cli and target.cli.delivery and target.cli.delivery.presence:
                # The scheduler can have picked this generation before the last
                # lease expired. Under its lock, check again before any send.
                await presence.observe(target.cli, adapter.cfg.stateDir, gen, req)
            op = m.operation(gen, req)
            if op["phase"] == journal.DONE:
                result = read(q, op, op["result"].get("proof"))
                if result is None:
                    return reply("uncertain", "receipt_mismatch")
            else:
                if op["phase"] == journal.CLAIMED:
                    if not submit:
                        return reply("uncertain", "receipt_missing")
                    op["receiptId"] = q["receiptId"]
                    if source:
                        op.update(task=task, project=digest, files=list(source.files))
                    m.save()
                else:
                    possible = True
                params = dict(adapter.params(req, gen, "bun" if task == bun.TASK else "work", q["environmentId"]),
                              sid=gen["sessionHash"], boot=q["bootId"], receipt=q["receiptId"])
                if gen.get("serviceProbe", {}).get("verified"):
                    params["serviceProbe"] = True
                if task == GIT and target.channel is not None:
                    params.update(name=q["name"], generation=q["generation"], request=q["requestId"])
                if source:
                    params.update(project=digest, data=source.data, limit=bun.LIMIT)
                async with adapter.session(target) as ui:
                    try:
                        proof = await adapter.converse(ui, m, gen, op, "WORK", params)
                    except Stop as stop:
                        # The page still shows this turn at work, so a waiting client may keep asking.
                        if (task == bun.TASK and stop.reason == "result_pending"
                                and (ui.turn(op["marker"]).state == "busy" if target.cli
                                     else 'button "Stop"' in await ui.snapshot())):
                            return reply("running", "turn_running")
                        raise
                result = read(q, op, proof.code)
                if proof.eid != q["environmentId"] or proof.boot != q["bootId"] or result is None:
                    return reply("uncertain", "work_unconfirmed")
                m.advance(op, journal.DONE, result={"proof": proof.code})
            extra = {} if result.exit is None else {"exitCode": result.exit}
            if q["action"] == "logs":
                extra["logs"] = result.logs
            return reply(result.status, result.reason, **extra)
    except (Stop, claude.BrowserError) as exc:
        reason = exc.reason if isinstance(exc, Stop) else "browser_error"
        return reply("uncertain" if possible or adapter.effect else "blocked", reason)
    except Exception:
        return reply("uncertain", "internal_error")
