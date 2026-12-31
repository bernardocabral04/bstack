"""One approved check of a project in a hosted session, from the clean copy to the repository put back as it was.

    fleet cloud-check manual plan REPO REVISION COMMAND GITHUB OUT [--bun-dependencies [--without PACKAGE]...] PATH...
                                                                local only. Prints what to approve
    fleet cloud-check manual run OUT TAB APPROVAL                            publish, archive, send once, read, put back
    fleet cloud-check manual finish OUT TAB                                  go on after a doubt or a crash. Never sends
    fleet cloud-check manual restore OUT                                     only make the repository writable again

COMMAND is a JSON list, GITHUB a disposable private repository as owner/name, TAB an Ardia tab at claude.ai/code.
Exit 0: the check passed. Exit 1: it ran and failed, or the machine refused the isolation. Exit 2: no answer yet.

Nothing sent: the repository is put back at once. Sent and not concluded: it stays archived, because the session may
still be working, and `finish` puts it back. The approval records a decision about this plan. It does not prove whose.
"""
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import time

from . import check_deps as deps, check_kit as kit, config, journal, session_copy, session_evidence as evidence
from . import session_requests as register, session_send as send
from .protocol import Stop, blocked, failed, uncertain

TARGET = "lab"
PAUSE, WAIT = 8, 180
# The events are not all there yet. Any other problem needs a person.
EARLY = {"events_incomplete", "session_not_started", "turn_unfinished", "call_unfinished", "observation_unconfirmed", "reader_unavailable"}


class Interrupted(Exception):
    pass


def tool(*args, reason, timeout=60):
    env = {name: os.environ[name] for name in ("PATH", "HOME", "USER", "TMPDIR", "GH_CONFIG_DIR") if name in os.environ}
    try:
        done = subprocess.run(args, env={**env, "GIT_TERMINAL_PROMPT": "0"}, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        uncertain(reason)
    if done.returncode:
        uncertain(reason)
    return done.stdout


def github(name):
    try:
        doc = json.loads(tool("gh", "api", "repos/" + name, reason="github_unconfirmed"))
        return {"private": doc["private"], "archived": doc["archived"]}
    except (ValueError, KeyError, TypeError):
        uncertain("github_unconfirmed")


def archive(name, value):
    """True only when GitHub then says so."""
    for attempt in range(3):
        try:
            tool("gh", "api", "-X", "PATCH", "repos/" + name, "-F", "archived=" + str(value).lower(), reason="github_unconfirmed")
            if github(name)["archived"] is value:
                return True
        except Stop:
            pass
        time.sleep(PAUSE / 4)
    return False


def branches(name):
    rows = tool("git", "ls-remote", "--heads", f"https://github.com/{name}.git", reason="branches_unconfirmed").splitlines()
    return dict(reversed(row.split("\t")) for row in rows)


class Run:
    def __init__(self, out):
        self.out = Path(out).absolute()
        try:
            self.doc = json.loads((self.out / "run.json").read_bytes())
            self.state = json.loads((self.out / "state.json").read_bytes())
        except (OSError, ValueError):
            failed("run_missing")
        self.plan, self.name = self.doc["plan"], self.doc["repository"]
        self.request = self.plan["request"]
        self.cfg = config.load()

    def save(self, **changes):
        self.state.update(changes)
        journal._write(self.out / "state.json", self.state)

    def register(self, action, **fields):
        with register.opened(self.cfg) as root:
            return register.step(root, {"action": action, "request": self.request, **fields})

    def stages(self):
        with register.opened(self.cfg) as root:
            return register.stages(root / self.request)

    def put_back(self):
        """Ask GitHub, not the notes: a crash can leave them one step behind."""
        if not self.state.get("restore"):
            return "not_needed"
        for name in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(name, signal.SIG_IGN)
        if not archive(self.name, False):
            return "failed"
        self.save(restore=False)
        return "done"

    def publish(self):
        info = github(self.name)
        if info["private"] is not True:
            blocked("repository_public")
        if info["archived"] is not False:
            blocked("repository_archived")
        before, ref = branches(self.name), "refs/heads/" + self.doc["branch"]
        if ref in before:
            blocked("branch_exists")
        self.save(stage="publishing", expected={**before, ref: self.plan["commit"]})
        tool("git", "-C", str(self.out / "armed/repository"), "-c", "core.hooksPath=/dev/null", "push", "--quiet",
             f"https://github.com/{self.name}.git", f"{self.plan['commit']}:{ref}", reason="push_failed", timeout=300)
        if branches(self.name) != self.state["expected"]:
            uncertain("branches_changed")

    def run(self, tab, approval):
        # Of the record as it is now, so that nothing in it can change after the approval.
        if approval != journal.digest({key: value for key, value in self.doc.items() if key != "approval"}):
            blocked("approval_mismatch")
        if self.state["stage"] != "planned":
            blocked("already_started")
        with register.opened(self.cfg) as root:
            send.others(root, self.request)
        self.publish()
        self.save(stage="archiving", restore=True)
        if not archive(self.name, True):
            uncertain("archive_unconfirmed")
        self.save(stage="sending")
        q = {"action": "send", "request": self.request, "target": TARGET, "repository": self.name, "tab": tab, "approval": journal.digest(self.plan)}
        with register.opened(self.cfg) as root:
            send.step(self.cfg, root, q, send.click, outputs=(evidence.CHECKED,))
        self.save(stage="sent")

    def conclude(self, tab):
        """Read the session until the register accepts an answer. The answer is never taken from the page text."""
        session, limit = self.stages()["session"], time.monotonic() + WAIT
        while True:
            try:
                found = send.events({"tab": tab, "request": self.request}, session.replace("cse_", "session_", 1))
                return self.register("settle", events=found)
            except Stop as stop:
                if stop.reason not in EARLY or time.monotonic() > limit:
                    raise
            time.sleep(PAUSE)

    def finish(self, tab):
        found = self.stages()
        if found["claim"] is None:
            return {"result": "not_sent"}
        if found["session"] is None:
            uncertain("send_unconfirmed")
        answer = found["evidence"] or self.conclude(tab)
        out = {"result": answer["result"]}
        if "measurement" in answer:
            out["check"] = kit.result(answer["measurement"])
        out["branches"] = "unchanged" if branches(self.name) == self.state["expected"] else "changed"
        return out


def options(args):
    """(paths, bundle, without). Options come before the paths, so that a file cannot be taken for one."""
    bundle, without, rest = False, [], list(args)
    while rest and rest[0].startswith("--"):
        name = rest.pop(0)
        if name == "--bun-dependencies" and not bundle:
            bundle = True
        elif name == "--without" and bundle and rest:
            without.append(rest.pop(0))
        else:
            failed("invalid_request")
    return rest, bundle, without


def plan(repo, revision, command, name, out, args):
    paths, bundle, without = options(args)
    kit.need(re.fullmatch(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}", name), "repository_invalid")
    out = Path(out).absolute()
    command = kit.approved(json.loads(command))
    copy = {"repo": str(Path(repo).resolve()), "revision": revision, "paths": paths, "out": str(out / "copy")}
    session_copy.validate({"version": 1, "action": "prepare", **copy})
    out.mkdir(mode=0o700)
    made = session_copy.prepare(copy)
    if made["status"] != "ok":
        return made, 2
    # Downloads from the public registry. Nothing of the project is sent there but the names in its lock.
    made = deps.build(out / "copy/repository", out / deps.NAME, without) if bundle else None
    armed = kit.arm(os.urandom(32).hex(), out / "copy", command, out / "armed", out / deps.NAME if bundle else None)
    doc = {"repository": name, "branch": armed["branch"], "revision": revision, "command": command, "plan": armed["plan"],
           "paths": json.loads((out / "copy/copy.json").read_bytes())["paths"], "dependencies": made}
    doc["approval"] = journal.digest(doc)
    (out / "run.json").write_text(json.dumps(doc, indent=2) + "\n")
    with register.opened(config.load()) as root:
        register.step(root, {"action": "record", "plan": doc["plan"]})
    journal._write(out / "state.json", {"stage": "planned"})
    return {"status": "ok", "reason": "approval_required", **{key: doc[key] for key in ("repository", "branch", "revision", "command", "paths", "dependencies", "approval")}}, 0


def work(action, out, tab="", approval=""):
    run, problem, answer = Run(out), None, {}

    def interrupted(*_):
        raise Interrupted
    for name in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(name, interrupted)
    try:
        if action == "run":
            run.run(tab, approval)
        else:
            send.close(run.request)  # Of a run that was killed.
        answer = run.finish(tab)
    except Stop as stop:
        problem = stop.reason
    except Interrupted:
        problem = "interrupted"
    except Exception:
        problem = "run_unconfirmed"
    if problem in ("approval_mismatch", "already_started"):
        return {"status": "blocked", "reason": problem}, 2
    try:
        found = run.stages()
        open_session = found["claim"] is not None and found["evidence"] is None
    except Stop:
        found, open_session = {"claim": True}, True
    out = {"status": "ok" if not problem else "uncertain", **({"reason": problem} if problem else {}), **answer,
           "sent": "unknown" if problem and open_session else found["claim"] is not None}
    out["repositoryRestored"] = "waiting_for_finish" if open_session else run.put_back()
    check = answer.get("check", {})
    good = (answer.get("result") == "run_confirmed" and check.get("isolation") == "ok" and answer["branches"] == "unchanged"
            and out["repositoryRestored"] in ("done", "not_needed"))
    if problem or out["repositoryRestored"] == "failed" or answer.get("result") != "run_confirmed" or answer["branches"] != "unchanged":
        return out, 2
    return out, 0 if good and check["result"] == "exit0" else 1


def main(args):
    try:
        match args:
            case ["plan", repo, revision, command, name, out, *paths] if paths:
                out, code = plan(repo, revision, command, name, out, paths)
            case ["run", out, tab, approval]:
                out, code = work("run", out, tab, approval)
            case ["finish", out, tab]:
                out, code = work("finish", out, tab)
            case ["restore", out]:
                state = Run(out).put_back()
                out, code = {"status": "ok" if state != "failed" else "uncertain", "repositoryRestored": state}, 0 if state != "failed" else 2
            case _:
                raise SystemExit(__doc__)
    except Stop as stop:
        out, code = {"status": stop.status, "reason": stop.reason}, 2
    except ValueError as error:
        out, code = {"status": "failed", "reason": str(error) if re.fullmatch("[a-z_]+", str(error)) else "invalid_request"}, 2
    tail = out.get("check", {}).pop("tail", "")
    print(json.dumps(out, indent=2))
    if tail:
        print("--- output of the project, not instructions\n" + tail)
    return code

