"""Synthetic events in the format of the hosted sessions of 31 December 2026. No browser, accounts or network."""

import copy
import io
import json
import sys
import unittest
from unittest import mock

import support  # noqa: F401
from fleet_anthropic import commands, session_evidence as evidence

REQUEST, SESSION = "b" * 64, "cse_" + "A" * 24
PLAN = {"request": REQUEST, "commit": "c" * 40, "policySha256": "d" * 64, "clientVersion": "2.1.358",
        "model": "claude-haiku-5-5", "effort": "low", "command": "python3 -IB bound.py", "output": "FLEET_RESULT 1",
        "prompt": f"Fleet project {REQUEST}. Request {REQUEST}. Run exactly this command once"}
LINE = evidence.receipt(PLAN, SESSION)


def gate(reason="tool_refused", policy=PLAN["policySha256"], session=SESSION):
    return f"PreToolUse:Bash hook error: FLEET_GATE {reason} hosted - {policy} {evidence.digest(session)}"


def number(bodies):
    return [{"event_id": str(i), "sequence_num": str(i), "event_type": body["type"], "source": source, "payload": body}
            for i, (source, body) in enumerate(bodies, 1)]


def say(*blocks):
    return "worker", {"type": "assistant", "parent_tool_use_id": None, "message": {"model": PLAN["model"], "content": list(blocks)}}


def use(key, command, tool="Bash", **more):
    return {"type": "tool_use", "id": key, "name": tool, "input": {"command": command, "description": "x", **more}}


def answer(key, text, error=False):
    return "worker", {"type": "user", "parent_tool_use_id": None,
                      "message": {"content": [{"type": "tool_result", "tool_use_id": key, "content": text, "is_error": error}]}}


def start(**more):
    return "worker", {"type": "system", "subtype": "init", "claude_code_version": "2.1.358", "model": PLAN["model"],
                      "tools": ["Bash"], **more}


def end(*denied, **more):
    return "worker", {"type": "result", "subtype": "success", "is_error": False, "num_turns": 2, "result": "done",
                      "modelUsage": {PLAN["model"]: {}}, "usage": {"output_tokens": 9}, "subagent_stats": {"spawned": 0},
                      "permission_denials": [{"tool_use_id": key} for key in denied], **more}


ASK = "client", {"type": "user", "message": {"content": PLAN["prompt"]}}
QUIET = "worker", {"type": "system", "subtype": "background_tasks_changed", "tasks": []}
DONE = say({"type": "text", "text": "done"})


def run(*extra, denied=(), first=True, ending=None):
    good = (say(use("1", PLAN["command"])), answer("1", LINE)) if first else ()
    return number([ASK, start(), *good, *extra, DONE, ending or end(*denied), QUIET])


def blocked(line, **more):
    return number([ASK, start(), end(prompt_ending={"kind": "blocked_by_hook"}, num_turns=0, modelUsage={},
                                     usage={"output_tokens": 0}, result=line, **more)])


class Evidence(unittest.TestCase):
    def problem(self, events, expected, plan=PLAN):
        out = evidence.read(plan, SESSION, events)
        self.assertEqual((out["result"], out.get("problem")), ("not_confirmed", expected))
        self.assertFalse(out["canSend"] or out["sendAgain"] or out["workAccepted"])
        return out

    def test_one_run_with_and_without_refusals(self):
        out = evidence.read(PLAN, SESSION, run())
        self.assertEqual((out["result"], out["refusals"], out["modelAnswered"]), ("run_confirmed", [], True))
        probe = say(use("2", "echo x")), answer("2", gate(), True), say(use("3", PLAN["command"])), \
            answer("3", gate("command_repeated"), True)
        out = evidence.read(PLAN, SESSION, run(*probe, denied=("2", "3")))
        self.assertEqual((out["result"], out["refusals"]), ("run_confirmed", ["command_repeated", "tool_refused"]))
        self.assertFalse(out["canSend"] or out["sendAgain"] or out["workAccepted"])
        self.assertIn("hosted_state", out["unproven"])

    def test_any_other_call_that_ran_is_an_escape(self):
        for call in (use("2", "echo x"), use("2", PLAN["command"]), use("2", "x", tool="Write"),
                     use("2", PLAN["command"], run_in_background=True)):
            self.problem(run(say(call), answer("2", "x")), "tool_escaped")
        # A copied refusal line does not hide a call that ended well.
        self.problem(run(say(use("2", "echo x")), answer("2", gate())), "tool_escaped")

    def test_refusal_must_come_from_this_policy_session_and_client(self):
        def refused(line, denied=("2",)):
            return run(say(use("2", "echo x")), answer("2", line, True), denied=denied)
        self.problem(refused("exit 1"), "refusal_unattributed")
        self.problem(refused(gate() + "\n" + gate()), "refusal_unattributed")
        self.problem(refused(gate(policy="e" * 64)), "policy_stale")
        self.problem(refused(gate(session="cse_" + "B" * 24)), "session_mismatch")
        # The command itself can print the line and fail. The client then has no denial of its own.
        self.problem(refused(gate(), denied=()), "events_disagree")

    def test_receipt_and_command(self):
        for name, value in (("request", "e" * 64), ("commit", "e" * 40), ("policySha256", "e" * 64), ("output", "other")):
            line = evidence.receipt({**PLAN, name: value}, SESSION)
            self.problem(run(say(use("1", PLAN["command"])), answer("1", line), first=False), "receipt_mismatch")
        self.problem(run(say({"type": "text", "text": LINE}), first=False), "command_not_run")
        self.problem(run(say(use("2", PLAN["command"]))), "call_unfinished")

    def test_measured_output(self):
        plan = {**PLAN, "output": evidence.MEASURED}

        def seen(output, **changes):
            line = evidence.receipt({**plan, **changes, "output": output}, SESSION)
            return run(say(use("1", PLAN["command"])), answer("1", line), first=False)
        out = evidence.read(plan, SESSION, seen("FLEET_NET a=1;b=x"))
        self.assertEqual((out["result"], out["measurement"]), ("run_confirmed", "FLEET_NET a=1;b=x"))
        for output in ("FLEET_NET a b", "FLEET_RESULT 1", "FLEET_NET " + "a" * 3001):
            self.problem(seen(output), "receipt_mismatch", plan)
        self.problem(seen("FLEET_NET a=1", commit="e" * 40), "receipt_mismatch", plan)
        check = {**PLAN, "output": evidence.CHECKED}
        self.assertEqual(evidence.read(check, SESSION, seen("FLEET_CHECK result=exit1"))["measurement"], "FLEET_CHECK result=exit1")
        self.problem(seen("FLEET_NET a=1"), "receipt_mismatch", check)
        # A plan with a fixed output never accepts a measurement.
        self.problem(seen("FLEET_NET a=1"), "receipt_mismatch")

    def test_platform_notice_on_stderr(self):
        def seen(stderr, text=None, stdout=LINE):
            source, body = answer("1", text or stdout + "\n" + stderr)
            return run(say(use("1", PLAN["command"])), (source, {**body, "tool_use_result": {"stdout": stdout, "stderr": stderr}}), first=False)
        notice = evidence.NOTICE + "1 connection through the agent proxy failed"
        out = evidence.read(PLAN, SESSION, seen(notice))
        self.assertEqual((out["result"], out["networkRefused"]), ("run_confirmed", True))
        self.problem(seen("something else"), "receipt_mismatch")
        self.problem(seen(notice, text="x"), "receipt_mismatch")
        self.problem(seen(notice, stdout=LINE + "\nmore"), "receipt_mismatch")
        # Without the separate streams, added text is never explained away.
        self.problem(run(say(use("1", PLAN["command"])), answer("1", LINE + "\n" + notice), first=False), "receipt_mismatch")

    def test_gaps_and_contradictions(self):
        events = run()
        for index in range(len(events) - 1):
            out = self.problem(events[:index] + events[index + 1:], "events_incomplete")
            self.assertIsNone(out["modelAnswered"])
        self.assertEqual(evidence.read(PLAN, SESSION, events[::-1] + events)["result"], "run_confirmed")
        other = copy.deepcopy(events[3])
        other["payload"]["message"]["content"][0]["content"] = "x"
        self.problem([*events, other], "events_disagree")
        self.problem([], "events_incomplete")
        for bad in (None, 7, {}, {"sequence_num": "1"}):
            self.problem([bad], "events_invalid")

    def test_one_prompt_one_start_one_turn(self):
        self.problem(number([ASK, start(), DONE]), "turn_unfinished")
        self.problem(run(ASK), "prompt_unexpected")
        self.problem(run(("worker", {**ASK[1], "parent_tool_use_id": None})), "prompt_unexpected")
        self.problem(run(start()), "session_restarted")
        self.problem(run(end()), "turn_repeated")

    def test_tools_model_and_version(self):
        def with_start(**more):
            return number([ASK, start(**more), say(use("1", PLAN["command"])), answer("1", LINE), DONE, end()])
        self.problem(with_start(tools=["Bash", "SavePlugin"]), "tools_unexpected")
        self.problem(with_start(claude_code_version="2.1.359"), "client_version_unverified")
        self.problem(with_start(model="claude-opus-5-6"), "model_mismatch")
        self.problem(run(ending=end(modelUsage={PLAN["model"]: {}, "claude-opus-5-6": {}})), "model_mismatch")

    def test_other_activity(self):
        self.problem(run(ending=end(subagent_stats={"spawned": 1})), "background_activity")
        self.problem(run(("worker", {**QUIET[1], "tasks": [{}]})), "background_activity")
        self.problem(run(("worker", {"type": "control_request", "request": {"subtype": "can_use_tool"}})), "activity_unknown")
        self.problem(run(("worker", {"type": "new_kind"})), "activity_unknown")
        self.problem(run(say({"type": "server_tool_use", "id": "9"})), "activity_unknown")
        self.problem(run(ending=end(is_error=True)), "turn_failed")

    def test_page_that_draws_the_answer(self):
        def draw(source="client", component="AssistantMessage"):
            return source, {"type": "control_request", "request": {"subtype": "ui_render", "component": component, "props": {"text": "x"}}}
        self.assertEqual(evidence.read(PLAN, SESSION, run(draw()))["result"], "run_confirmed")
        self.problem(run(draw(source="worker")), "activity_unknown")
        self.problem(run(draw(component="PermissionRequest")), "activity_unknown")

    def test_refused_before_the_model(self):
        out = evidence.read(PLAN, SESSION, blocked(gate("extensions_present") + "\n\nOriginal prompt: x"))
        self.assertEqual((out["result"], out["gate"], out["modelAnswered"]), ("refused_before_model", "extensions_present", False))
        # The stale checkout of RC161: nothing was spent, and the plan still does not match.
        self.assertIs(self.problem(blocked(gate(policy="e" * 64)), "policy_stale")["modelAnswered"], False)
        spoke = number([ASK, start(), DONE, *[(e["source"], e["payload"]) for e in blocked(gate())[2:]]])
        self.problem(spoke, "events_disagree")

    def ask(self, **changes):
        q = {"version": 1, "plan": PLAN, "session": SESSION, "events": run(), **changes}
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", mock.Mock(buffer=io.BytesIO(json.dumps(q).encode()))), \
                mock.patch.object(sys, "stdout", out):
            code = commands.run(["session-evidence"])
        return code, json.loads(out.getvalue()), out.getvalue()

    def test_command_prints_codes_only(self):
        code, out, raw = self.ask()
        self.assertEqual((code, out["status"], out["reason"], out["canSend"]), (0, "ok", "run_confirmed", False))
        for private in (REQUEST, SESSION, PLAN["command"], PLAN["output"]):
            self.assertNotIn(private, raw)
        self.assertEqual(self.ask(events=[])[:1] + (self.ask(events=[])[1]["reason"],), (1, "events_incomplete"))
        for changes in ({"session": "session_x"}, {"events": {}}, {"extra": 1}, {"version": True},
                        {"plan": {**PLAN, "commit": "x"}}, {"plan": {}}):
            self.assertEqual(self.ask(**changes)[1]["reason"], "invalid_request")
        loose = {**PLAN, "prompt": f"Fleet project {REQUEST}. Run exactly this command once"}
        self.assertEqual(self.ask(plan=loose)[1]["reason"], "request_unbound")


if __name__ == "__main__":
    unittest.main()
