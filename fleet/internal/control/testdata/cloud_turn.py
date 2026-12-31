#!/usr/bin/env python3
"""Offline Codex adapter for the pool tests. The adapter, its configuration, its journal and its
receipt checks are the real modules. Only the ChatGPT page is scripted. Each process is one
request, so the page survives in $HOME/page.json. $HOME/faults.json selects what goes wrong."""
import json
import os
import sys
from pathlib import Path

REPO = Path("@REPO@")
sys.path[:0] = [str(REPO / "adapters/openai/tests"), str(REPO / "adapters/openai")]
import test_adapter as fake  # noqa: E402
from fleet_openai import tasks  # noqa: E402

HOME = Path(os.environ["HOME"])
PAGE = HOME / "page.json"


def load(path):
    return json.loads(path.read_text()) if path.exists() else {}


class Chat(fake.FakeChrome):
    def __init__(self, faults):
        super().__init__()
        self.faults, self.clicks, self.archives = faults, [], 0
        vars(self).update(load(PAGE))
        self.running = faults.get("running", 0) > 0

    async def call(self, tool, args):
        out = await super().call(tool, args)
        if tool == "mac_chrome_profile_tab":
            self.clicks = []
        if tool == "browser_click":
            self.clicks.append(args["target"])
            self.archives += args["target"] == "archive"
        PAGE.write_text(json.dumps({k: getattr(self, k) for k in ("typed", "sent", "archives")}))
        return out

    def render(self):
        if self.url != fake.codex.START and not self.result:
            self.answer()
        s = super().render()
        if self.url == fake.codex.START:
            return s
        if self.archives:
            return (f"Page URL: {self.url}\n- generic: {self.account}\n- generic: This chat is archived\n"
                    '- button "Unarchive and open"')
        s += f'\n- /url: /local/{self.uuid}\n- button "Chat actions" [ref=exact]'
        return s + ('\n- menuitem "Archive" [ref=archive]' if self.clicks[-1:] == ["exact"] else "")

    def answer(self):
        recs = [r for r in fake.Journal(HOME / ".local/state/fleet/openai").all() if r["phase"] == "created"]
        if not recs:
            return
        (rec,) = recs
        blob = self.faults.get("blob") or tasks.blob(rec["nonce"], rec["name"], rec["generation"])
        task = f" task=git-roundtrip-v1:{blob}" if rec.get("firstTask") else ""
        startup = " startup=100,200" if rec.get("startupProbe") else ""
        self.result = f"FLEET_PREP {rec['nonce']} {fake.BOOT} 1000 t3=1 env={fake.ENV_ID} tools=git:1{startup}{task}"


def main():
    raw = sys.stdin.read()
    request = json.loads(raw)
    action = request["action"]
    with (HOME / "calls").open("a") as log:
        print(action, file=log)
    faults = load(HOME / "faults.json")
    # Stand in for the terminal owner. An inspection can only return the
    # exact original bootstrap receipt. It cannot reach the fake composer.
    receipt = HOME / "terminal.json"
    if action == "check_bootstrap":
        saved = load(receipt)
        if (saved.get("request") != dict(request, action="bootstrap") or faults.get("invisible")):
            print(json.dumps(dict(version=1, status="uncertain", reason="submission_unconfirmed")))
        else:
            print(json.dumps(dict(saved["reply"], probeId=request["requestId"])))
        return
    if faults.get("running") and action == "bootstrap":
        (HOME / "faults.json").write_text(json.dumps({**faults, "running": faults["running"] - 1}))
    chat = Chat(faults)
    out = fake.main(raw, fake.Adapter(browser=chat.browser, log=lambda *a: None))
    if action == "bootstrap" and request["requestId"].startswith("ardia-"):
        with receipt.open("x") as f:
            json.dump(dict(request=request, reply=json.loads(out)), f)
    if faults.get("drop") == action:
        (HOME / "faults.json").write_text("{}")
        return  # The effect happened, the reply is lost.
    print(out)


main()
