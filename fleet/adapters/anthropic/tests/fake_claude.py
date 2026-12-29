"""Offline stand-in for the Mac Chrome MCP showing Claude Code on the web and a cloud VM."""

import base64
from contextlib import asynccontextmanager
import hashlib
import json
import re
import secrets
import shlex
import uuid
import zlib

CLOUD = "https://claude.ai/code"
FLEET = {"fleetPath": "/usr/local/bin/fleet", "fleetSha256": "7b" * 32,
         "profileDigest": "sha256:" + "55" * 32}


class VM:
    def __init__(self, session):
        self.sid = hashlib.sha256(("cse_" + session.removeprefix("session_")).encode()).hexdigest()
        self.boot = str(uuid.uuid4())
        self.eid = "env-" + secrets.token_hex(8)
        self.binaries = {"git", "node", "python3", "claude", "t3"}
        self.fleet = dict(FLEET)  # the pre-installed CLI, None when the image lacks it
        self.serving = False
        self.state = False
        self.seal = ""
        self.runs = []
        self.bun = "bun_v1-5-0_e0_c_3p0f0s_x"  # what bun-test-v1 reports, before its seal
        self.projects = []

    def run(self, params):
        """Mirror of guest.GUEST, in the same order of checks."""
        kind, mode = params["kind"], params["mode"]
        self.runs.append(mode)

        def line(code, eid="-"):
            return f"FLEET_{kind} {params['marker']} {self.sid} {self.boot} {eid} {code}"
        if mode == "id":
            return line("ok")
        if mode == "stop":
            self.serving = self.state = False
            self.seal = ""
            return line("ok")
        for label, binary, level in params.get("checks", []):
            if level == "required" and binary not in self.binaries:
                return line("missing_" + label)
        if params.get("image"):
            path, sha, profile = params["image"]
            if not self.fleet or self.fleet["fleetPath"] != path:
                return line("fleet_missing")
            if self.fleet["fleetSha256"] != sha:
                return line("fleet_mismatch")
            if self.fleet["profileDigest"] != profile:
                return line("fleet_profile_mismatch")
        if "t3" not in self.binaries:
            return line("t3_missing")
        seal = params.get("seal", "")
        if mode == "recover" and not self.state:
            return line("state_lost")
        if seal:
            if mode == "boot" and not self.seal:
                self.seal = seal
            if not self.seal:
                return line("state_lost")
            if self.seal != seal:
                return line("state_conflict")
        if mode == "boot":
            self.serving = self.state = True
            return line("ok", self.eid)
        if mode == "recover":
            self.serving = True
            return line("ok", self.eid)
        if mode == "work":
            data = f'fleet-v1:{params["receipt"]}:{self.eid}:{self.boot}'
            return line("git_" + hashlib.sha256(data.encode()).hexdigest(), self.eid)
        if mode == "bun":
            raw = zlib.decompress(base64.b64decode(params["data"]))
            if hashlib.sha256(raw).hexdigest() != params["project"]:
                return line("project_mismatch", self.eid)
            self.projects.append([name for name, _ in json.loads(raw)["files"]])
            if self.bun.startswith("bun_v"):
                data = f'fleet-bun-v1:{params["receipt"]}:{self.eid}:{self.boot}:{params["project"]}:{self.bun}'
                return line(self.bun + "_" + hashlib.sha256(data.encode()).hexdigest(), self.eid)
            return line(self.bun, self.eid)
        if mode == "verify":
            if not self.serving:
                return line("server_unavailable")
            return line("ok", self.eid)
        return line("bad_mode")


class Session:
    def __init__(self, sid):
        self.id = sid
        self.vm = VM(sid)
        self.transcript = []
        self.hidden = {}
        self.expanded = set()
        self.permission = False
        self.pending = []
        self.archived = False
        self.busy = False


class FakeClaude:
    def __init__(self, account="Bernardo", env="Default", model="Sonnet 5.5"):
        self.account = account
        self.env = env
        self.model = model
        self.envs = ["Default", "Fleet Test"]
        self.models = ["Haiku 5.5", "Sonnet 5.5", "Opus 5.5"]
        self.url = None
        self.menu = None
        self.draft = ""
        self.sessions = {}
        self.calls = []
        self.sends = 0
        self.no_session_url = False
        self.respond = True
        self.permission_next = False
        self.busy_next = False   # with respond=False, the turn is still visibly at work
        self.wrong_sid = False
        self.notice = ""
        self.tab_closed = False
        self.detached = False
        self.archive_clicks = 0
        self.drop_send = False   # the click is lost: nothing reaches the session
        self.cross_into = None   # a stray tab: the message lands in this existing session
        self.cross_url = None    # a stray navigation: the page shows this existing session
        self.active = 0
        self.overlaps = 0

    @asynccontextmanager
    async def factory(self, cfg):
        assert cfg.mac == "mac"
        self.active += 1
        if self.active > 1:
            self.overlaps += 1
        try:
            yield self
            await self.call("browser_close")
        finally:
            self.active -= 1

    def complete(self, session):
        """Let the VM finish turns that were sent while it did not answer."""
        for text in session.pending:
            self.answer(session, text)
        session.pending = []

    # MCP surface

    async def call(self, tool, **args):
        self.calls.append((tool, args))
        if tool != "browser_close":
            assert args.get("mac", "mac") == "mac"
        return getattr(self, "_" + tool)(**{k: v for k, v in args.items() if k != "mac"})

    def _mac_chrome_profile_tab(self, profile, url, temporary=False):
        assert temporary is True
        if profile != "Main":
            return "no profile matches"
        self.url = url
        self.menu = None
        return f"Your tab in {profile} is ready"

    def _browser_navigate(self, url):
        self.url = url
        self.menu = None
        return "ok"

    def _browser_tabs(self, action, **_):
        if action == "close":
            self.tab_closed = True
        return "ok"

    def _browser_close(self):
        self.detached = True
        return "ok"

    def _browser_hover(self, target):
        return "ok"

    def _browser_type(self, target, text):
        assert target == "prompt"
        self.draft = text
        return "ok"

    def _browser_click(self, target):
        if target == "send":
            return self._send()
        if target == "envb":
            self.menu = "env"
        elif target == "envs":
            self.menu = "envlist"
        elif target.startswith("env_"):
            self.env = self.envs[int(target[4:])]
            self.menu = None
        elif target == "modb":
            self.menu = "model"
        elif target.startswith("mod_"):
            self.model = self.models[int(target[4:])]
            self.menu = None
        elif target.startswith("mo_"):
            self.menu = "more:" + target[3:]
        elif target == "arch":
            self.archive_clicks += 1
            sid = self.menu.split(":", 1)[1]
            self.sessions[sid].archived = True
            self.notice = "Archived session"
            self.menu = None
        elif target.startswith("d_"):
            session = self.current()
            session.expanded.add(target)
        else:
            raise AssertionError("unknown ref " + target)
        return "ok"

    def _browser_snapshot(self):
        return self.render()

    # Behaviour

    def current(self):
        m = re.fullmatch(CLOUD + r"/(session_\w+)", self.url or "")
        return self.sessions.get(m.group(1)) if m else None

    def _send(self):
        self.sends += 1
        text, self.draft = self.draft, ""
        if self.drop_send:
            return "ok"
        session = self.current()
        if session is None:
            if self.no_session_url:
                return "ok"
            if self.cross_into:
                session = self.sessions[self.cross_into]
            else:
                sid = "session_" + secrets.token_hex(12)
                session = self.sessions[sid] = Session(sid)
                session.env, session.model = self.env, self.model
            self.url = CLOUD + "/" + (self.cross_url or session.id)
        session.transcript.append("paragraph: " + text.splitlines()[0])
        if self.permission_next:
            session.permission = True
        if self.respond:
            self.answer(session, text)
        else:
            session.pending.append(text)
            session.busy = self.busy_next
        return "ok"

    def answer(self, session, text):
        params = json.loads(shlex.split(re.findall(r"python3 -I - ('[^']*')", text)[-1])[0])
        result = session.vm.run(params)
        if self.wrong_sid:
            result = result.replace(session.vm.sid, "0" * 64)
        ref = f"d_{len(session.hidden)}"
        session.hidden[ref] = result

    def render(self):
        lines = [f"- Page URL: {self.url}", "### Snapshot", f'- button "{self.account} Cabral" [ref=acct]']
        session = self.current()
        if self.url == CLOUD:
            lines.append('- button "Runs on: Cloud" [ref=runs]')
            for sid, s in self.sessions.items():
                if not s.archived:
                    lines += [f'- link "Fleet {sid[-4:]}" [ref=lk_{sid}]', f"  - /url: /code/{sid}",
                              f'- button "More options for Fleet {sid[-4:]}" [ref=mo_{sid}]']
            if self.menu and self.menu.startswith("more:"):
                lines.append('- menuitem "Archive" [ref=arch]')
            if self.notice:
                lines.append("- status: " + self.notice)
        elif session:
            if session.archived:
                lines += ['- generic: This session is archived.', '- button "Unarchive"']
            lines += ["- " + t for t in session.transcript]
            for ref, text in session.hidden.items():
                if session.permission:
                    break
                if ref in session.expanded:
                    lines.append(f'- button "Ran a command" [expanded] [ref={ref}]')
                    lines.append("  - code: " + text)
                else:
                    lines.append(f'- button "Ran a command" [ref={ref}]')
            if session.permission:
                lines.append("- dialog: Allow Claude to run this command?")
            if session.busy:
                lines.append('- button "Stop" [ref=stop]')
        env, model = (session.env, session.model) if session else (self.env, self.model)
        lines.append(f'- button "Environment: {env}" [ref=envb]')
        lines.append(f'- button "Model: {model} Fast responses" [ref=modb]')
        if self.menu == "env":
            lines.append('- menuitem "Environments" [ref=envs]')
        if self.menu == "envlist":
            lines += [f'- menuitemradio "{e} , environment settings" [ref=env_{i}]' for i, e in enumerate(self.envs)]
        if self.menu == "model":
            lines += [f'- menuitemradio "{m}" [ref=mod_{i}]' for i, m in enumerate(self.models)]
        lines.append('- textbox "Prompt" [ref=prompt]')
        if self.draft:
            lines.append('- button "Send" [ref=send]')
        return "\n".join(lines)
