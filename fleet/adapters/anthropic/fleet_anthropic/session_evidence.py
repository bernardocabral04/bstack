"""Read what one hosted session did, from its recorded events. Offline: no browser, no account, no sends.

A trusted caller writes the plan before the send and keeps it. The events are untrusted and only compared with it.
`run_confirmed` needs every event since the first, one prompt, Bash as the only tool offered, one approved call with the
exact receipt, and the hook's own refusal for anything else. It is evidence for a person. It never opens the send gate
in session_projects.py. The event format was seen on 31 December 2026 and is not documented, so anything new is refused.
"""
import hashlib
import json
import re
import sys

from .protocol import SHA256, Stop, failed

SCOPE = "session-evidence-v1"
MAX_INPUT = 8 << 20
SESSION = re.compile(r"cse_[A-Za-z0-9]{24}")
PLAN = {"request": SHA256, "commit": re.compile("[0-9a-f]{40}"), "policySha256": SHA256,
        "clientVersion": re.compile(r"\d{1,6}\.\d{1,6}\.\d{1,6}"), "model": re.compile(r"claude-[a-z0-9-]{1,60}"),
        "effort": re.compile("low|medium|high"), "prompt": None, "command": None, "output": None}
# A plan with one of these outputs expects a measurement: the form is fixed, the content is only known after the run.
MEASURED = "measured:FLEET_NET"
MEASUREMENT = re.compile("FLEET_NET [A-Za-z0-9_=.,:;/@-]{1,3000}")
CHECKED = "measured:FLEET_CHECK"
CHECK = re.compile("FLEET_CHECK [A-Za-z0-9_=.,:;/@-]{1,3000}")
FORMS = {MEASURED: MEASUREMENT, CHECKED: CHECK}
NOTICE = "[agent-proxy] While this command ran, "
UNPROVEN = ["events_author", "hosted_state", "machine_isolation", "network", "billing", "release"]
GATE = re.compile(r"FLEET_GATE ([a-z_]+) hosted (?:-|[0-9a-f]{32}) ([0-9a-f]{64}) ([0-9a-f]{64})(?: |\n|$)")

# Everything seen so far. A new kind of event may be a new way to act, so it stops the reading.
QUIET = {("autocompact_state", None), ("rate_limit_event", None), ("env_manager_log", None), ("control_response", "success"),
         ("control_response", "error"), ("stream_event", None), ("tool_progress", None), ("keep_alive", None)}
QUIET |= {("system", name) for name in ("turn_handoff_available", "status", "ui_panes", "informational")}
QUIET |= {("control_request", name) for name in ("get_context_usage", "get_workspace_diff", "initialize", "ui_attach",
                                                 "set_permission_mode", "ui_detach", "file_suggestions", "list_directory")}


class Doubt(Exception):
    """The events do not support a conclusion, or they contradict the plan."""


def need(ok, reason):
    if not ok:
        raise Doubt(reason)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def receipt(plan, session):
    """The only line that the approved command can print for this request in this session."""
    fields = {name: plan[name] for name in ("request", "commit", "policySha256", "model", "effort", "output")}
    return json.dumps({"version": 2, "kind": "fleet-once-receipt", "remoteSha256": digest(session), **fields},
                      sort_keys=True, separators=(",", ":"))


def ordered(events):
    """All events from the first one. A gap could hide a call, so it is never skipped."""
    found = {}
    for event in events:
        number = event["sequence_num"]
        need(re.fullmatch("[1-9][0-9]{0,8}", str(number)), "events_invalid")
        need(found.setdefault(int(number), event) == event, "events_disagree")
    need(found and sorted(found) == list(range(1, len(found) + 1)), "events_incomplete")
    return [found[number] for number in sorted(found)]


def text_of(content):
    if type(content) is str:
        return content
    need(all(set(block) == {"type", "text"} and block["type"] == "text" for block in content), "activity_unknown")
    return "".join(block["text"] for block in content)


class Session:
    def __init__(self, plan, session, events):
        self.plan, self.session, self.sha = plan, session, digest(session)
        self.prompts, self.calls, self.starts, self.ends, self.spoke = [], {}, [], [], False
        for event in ordered(events):
            self.add(event["event_type"], event["source"], event["payload"])

    def add(self, kind, source, body):
        need(body["type"] == kind, "events_invalid")
        inner = body.get("request") or body.get("response") or {}
        name = body.get("subtype") or inner.get("subtype")
        if kind == "user" and source == "client":
            self.prompts.append(body["message"]["content"])
        elif kind == "user":
            self.results(body)
        elif kind == "assistant":
            self.answer(body)
        elif (kind, name) == ("system", "init"):
            self.starts.append(body)
        elif kind == "result":
            self.ends.append(body)
        elif (kind, name) == ("system", "background_tasks_changed"):
            need(body["tasks"] == [], "background_activity")
        elif (kind, name) == ("system", "inherited_asks_settled"):
            need(body["kept_request_ids"] == [], "activity_unknown")
        elif (kind, name) == ("control_request", "ui_render"):
            # The page asks how to draw the answer of the model. Any other component could be something to press.
            need(source == "client" and inner["component"] == "AssistantMessage", "activity_unknown")
        else:
            need((kind, name) in QUIET, "activity_unknown")

    def answer(self, body):
        need(body["parent_tool_use_id"] is None, "background_activity")
        need(body["message"]["model"] == self.plan["model"], "model_mismatch")
        self.spoke = True
        for block in body["message"]["content"]:
            if block["type"] == "tool_use":
                need(block["id"] not in self.calls, "events_disagree")
                self.calls[block["id"]] = {"tool": block["name"], "input": block["input"], "result": None}
            else:
                need(block["type"] in ("text", "thinking", "redacted_thinking"), "activity_unknown")

    def results(self, body):
        content = body["message"]["content"]
        need(type(content) is list and body["parent_tool_use_id"] is None, "prompt_unexpected")
        for block in content:
            need(block["type"] == "tool_result", "prompt_unexpected")
            call = self.calls.get(block["tool_use_id"])
            need(call is not None and call["result"] is None, "events_disagree")
            call["result"] = (block.get("is_error") is True, text_of(block["content"]))
            call["streams"] = body.get("tool_use_result") if len(content) == 1 else None

    def gate(self, text):
        """The reason in the hook's line. A line of another policy or session is reported as such."""
        found = GATE.findall(text)
        need(len(found) == 1, "refusal_unattributed")
        reason, policy, session = found[0]
        need(session == self.sha, "session_mismatch")
        need(policy == self.plan["policySha256"], "policy_stale")
        return reason

    def read(self):
        need(self.prompts == [self.plan["prompt"]], "prompt_unexpected")
        need(len(self.starts) == 1, "session_restarted" if self.starts else "session_not_started")
        need(len(self.ends) == 1, "turn_repeated" if self.ends else "turn_unfinished")
        start, end = self.starts[0], self.ends[0]
        need(start["claude_code_version"] == self.plan["clientVersion"], "client_version_unverified")
        need(start["model"] == self.plan["model"], "model_mismatch")
        if (end.get("prompt_ending") or {}).get("kind") == "blocked_by_hook":
            need(not self.spoke and end["num_turns"] == 0 and end["usage"]["output_tokens"] == 0
                 and end["modelUsage"] == {}, "events_disagree")
            return {"result": "refused_before_model", "gate": self.gate(end["result"])}
        need(start["tools"] == ["Bash"], "tools_unexpected")
        need(end["subtype"] == "success" and end["is_error"] is False, "turn_failed")
        need(end["subagent_stats"]["spawned"] == 0, "background_activity")
        need(set(end["modelUsage"]) == {self.plan["model"]}, "model_mismatch")
        need(all(call["result"] for call in self.calls.values()), "call_unfinished")
        ran = [call for call in self.calls.values() if not call["result"][0]]
        refused = {key: call for key, call in self.calls.items() if call["result"][0]}
        # Look at what ran before anything else: an extra call is the finding that matters most.
        need(all(self.approved(call) for call in ran) and len(ran) < 2, "tool_escaped")
        reasons = sorted(self.gate(call["result"][1]) for call in refused.values())
        need(ran, "command_not_run")
        line, plan, extra = self.output(ran[0])
        if plan["output"] in FORMS:
            output = json.loads(line)["output"]
            need(FORMS[plan["output"]].fullmatch(output), "receipt_mismatch")
            plan, extra = {**plan, "output": output}, {**extra, "measurement": output}
        need(line == receipt(plan, self.session), "receipt_mismatch")
        need(sorted(row["tool_use_id"] for row in end["permission_denials"]) == sorted(refused), "events_disagree")
        return {"result": "run_confirmed", "refusals": reasons, "receiptSha256": digest(line), **extra}

    def output(self, call):
        """The line on stdout. The platform adds its own notice on stderr when it refuses a connection."""
        text, streams = call["result"][1], call["streams"]
        if type(streams) is dict and streams.get("stderr"):
            need(streams["stderr"].startswith(NOTICE) and text == streams["stdout"] + "\n" + streams["stderr"], "receipt_mismatch")
            return streams["stdout"].strip(), self.plan, {"networkRefused": True}
        return text.strip(), self.plan, {}

    def approved(self, call):
        return (call["tool"] == "Bash" and call["input"].get("command") == self.plan["command"]
                and set(call["input"]) <= {"command", "description", "timeout"})


def read(plan, session, events):
    # `modelAnswered` is null while the events are incomplete: a turn may have been spent out of sight.
    answered = None
    try:
        seen = Session(plan, session, events)
        answered = seen.spoke if seen.ends else None
        out = seen.read()
    except Doubt as doubt:
        out = {"result": "not_confirmed", "problem": str(doubt)}
    except (AttributeError, KeyError, TypeError, ValueError):
        out = {"result": "not_confirmed", "problem": "events_invalid"}
    return {**out, "modelAnswered": answered, "canSend": False, "sendAgain": False, "workAccepted": False, "unproven": UNPROVEN}


def unique(items):
    result = dict(items)
    if len(result) != len(items):
        failed("invalid_request")
    return result


def receive(stream):
    data = stream.read(MAX_INPUT + 1)
    if len(data) > MAX_INPUT:
        failed("invalid_request")
    try:
        return json.loads(data, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        failed("invalid_request")


def check_plan(plan):
    if type(plan) is not dict or set(plan) != set(PLAN):
        failed("invalid_request")
    for name, form in PLAN.items():
        value = plan[name]
        if type(value) is not str or not value or form and not form.fullmatch(value):
            failed("invalid_request")
    # Only a policy that names the request makes an old checkout refuse it before the model.
    if plan["prompt"].count(plan["request"]) != 2:
        failed("request_unbound")


def validate(q):
    if (type(q) is not dict or set(q) != {"version", "plan", "session", "events"} or type(q["version"]) is not int
            or q["version"] != 1 or type(q["session"]) is not str or not SESSION.fullmatch(q["session"])
            or type(q["events"]) is not list):
        failed("invalid_request")
    check_plan(q["plan"])


def command(args):
    """One JSON exchange. It prints codes and digests, never the text of the session."""
    info = {"scope": SCOPE}
    try:
        q = receive(sys.stdin.buffer)
        validate(q)
        out = read(q["plan"], q["session"], q["events"])
        status = "uncertain" if out["result"] == "not_confirmed" else "ok"
        return {**info, "status": status, "reason": out.get("problem", out["result"]), **out}
    except Stop as stop:
        return {**info, "status": stop.status, "reason": stop.reason, "canSend": False}
