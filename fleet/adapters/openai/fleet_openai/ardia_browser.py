"""Mac Usage 1.8. No control of the foreground, anchor, or other sessions."""
import os
import re
import socket
import subprocess
import time

from .ardia_access import KEY, require, sha, strict
from .protocol import Outcome, blocked


def unique(rows, key, value):
    found = [row for row in rows if row.get(key) == value]
    require(len(found) == 1, "tab_unconfirmed")
    return found[0]


class Browser:
    def __init__(self, approval):
        self.approval = approval
        self.end = time.monotonic() + 325
        self.cfg = approval.settings
        self.unopened = None  # The state whose open has only read so far. Never saved and never inferred.

    def run(self, *args, script=None, limit=15):
        self.approval.check()
        budget = min(limit + 3, self.end - time.monotonic())
        require(budget > 3, "browser_unavailable")
        env = dict(HOME=str(self.approval.home), MAC_BROWSER_GROUPS="0", LANG="C.UTF-8",
                   PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
                   PYTHONDONTWRITEBYTECODE="1")
        try:
            p = subprocess.run([self.approval.browser, *args], input=script or b"", timeout=budget,
                               capture_output=True, env=env, cwd=self.approval.home, check=True)
            require(0 < len(p.stdout) <= 2 * 1024 * 1024, "browser_unavailable")
            if args == ("--version",):
                require(re.fullmatch(rb"[ -~]{1,128}", p.stdout.strip()), "browser_unavailable")
                return
            return strict(p.stdout)
        except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
            raise blocked("browser_unavailable") from None

    def browse(self, state, *args, script=None, limit=15):
        command = ["--session", state["label"], "browse", *args, "--json"]
        if script is not None:
            command.extend(["--timeout", str(limit) + "s"])
        reply = self.run(*command, script=script, limit=limit)
        require(isinstance(reply, dict) and reply.get("success") is True, "browser_unavailable")
        return reply.get("data")

    def snapshot(self):
        group = unique(self.run("groups", "--json"), "id", self.cfg["groupId"])
        tabs = self.run("tabs", "--flat", "--json")
        anchor = unique(tabs, "id", self.cfg["anchorTabId"])
        require(group["name"] == self.cfg["groupTitle"] and group["pinned"] is False
                and not group.get("truncated") and not group.get("parent")
                and anchor["id"] in group["tabs"] and group["tabs"].count(anchor["id"]) == 1
                and anchor["group"] == group["id"] and anchor["pinned"] is False and not anchor.get("split")
                and group["profile"] == anchor["profile"] == self.cfg["profile"]
                and group["window"] == anchor["window"] and group["window"], "group_unconfirmed")
        return group, tabs

    def owned(self, state):
        rows = self.browse(state, "tab", "list")["tabs"]
        # The launcher has an empty thread ID in the manager's reduced environment.
        owner = "agent-" + sha((socket.gethostname() + "\0\0" + state["label"]).encode())[:24]
        ours = unique(rows, "openedBySession", True)
        tab = ours["appTabId"]
        require(ours["openedBySession"] is True and ours["openedBy"] == owner
                and KEY.fullmatch(tab) and tab != self.cfg["anchorTabId"]
                and tab == state.get("tab", tab), "tab_unconfirmed")
        return tab

    def check(self, state, *, join=False):
        tab = self.owned(state)
        group, tabs = self.snapshot()
        row = unique(tabs, "id", tab)
        require(row["window"] == state["window"] == group["window"]
                and row["profile"] == group["profile"] and row["pinned"] is False
                and not row.get("split"), "tab_unconfirmed")
        if tab not in group["tabs"]:
            require(join and not row["group"], "group_unconfirmed")
            require(self.run("tabs", "move", tab, "--group", group["id"], "--json").get("ok") is True,
                    "group_unconfirmed")
            return self.check(state)
        require(row["group"] == group["id"] and group["tabs"].count(tab) == 1, "group_unconfirmed")

    def ready(self):
        """Three reads. The preflight stops here and open starts here."""
        self.run("--version")
        try:
            return self.snapshot()[0]
        except (AttributeError, KeyError, TypeError):
            raise blocked("group_unconfirmed") from None

    def open(self, state, save):
        self.unopened = state
        group = self.ready()
        self.unopened = None  # From here on, a failure no longer proves that nothing was opened.
        state.update(window=group["window"], stage="opening")
        save(state)
        self.browse(state, "open", "https://chatgpt.com/", "--profile", self.cfg["profile"], "--no-changes",
                    limit=45)
        state.update(tab=self.owned(state), stage="joining")
        save(state)
        self.check(state, join=True)
        state["stage"] = "joined"
        save(state)

    def evaluate(self, state, program, limit=45):
        # A lost tab/group read after the exclusive claim would strand a
        # submitted turn. check(join=False) only reads. Keep the click outside
        # this loop, and stop on any actual ownership or approval mismatch.
        attempts = 3 if state.get("stage") == "attaching" else 1
        for attempt in range(attempts):
            try:
                self.check(state)
                break
            except Outcome as error:
                if (error.reason != "browser_unavailable" or attempt + 1 == attempts
                        or self.end - time.monotonic() <= limit + 3):
                    raise
        return self.browse(state, "script", script=program.encode(), limit=limit)["value"]

    def close(self, state, save):
        # A lost close reply may be reconciled by observing absence, never another close.
        if state["stage"] != "closing":
            self.check(state)
            state["stage"] = "closing"
            save(state)
            self.browse(state, "close")
        group, tabs = self.snapshot()
        require(group["window"] == state["window"] and state["tab"] not in group["tabs"]
                and not any(row["id"] == state["tab"] for row in tabs), "tab_unconfirmed")
        state["stage"] = "closed"
        save(state)
