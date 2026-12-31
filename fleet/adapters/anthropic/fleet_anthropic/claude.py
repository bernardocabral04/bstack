"""Claude Code on the web through the installed Mac Chrome MCP, in the operator's configured profile.

Opens only its own tabs, checks the operator account and the configured environment before every
send, never approves permission prompts and closes its tab at the end.
"""

import asyncio
from contextlib import asynccontextmanager
import hashlib
import os
import re
import subprocess
import time

from . import turns
from .protocol import Stop, blocked, uncertain

CLOUD = "https://claude.ai/code"
SESSION = re.compile(r"https://claude\.ai/code/(session_[A-Za-z0-9]{24})")
PERMISSION = "Allow Claude to run this command?"
DISCLOSURE = re.compile(
    r'button "(?:Ran |Checked |Generated |Verified |Printed |Returned |Prepared |Started |Created |'
    r'Waited |Showed |Read |Stopped |Confirmed )[^"]*" \[ref=(\w+)\]')
# Seconds. "queue" bounds the wait for another adapter process to release the browser. "budget"
# bounds a whole action below the coordinator's six-minute kill, so a long turn ends as a resumable
# result_pending instead of a killed process without a response.
LIMITS = {"load": 20, "session": 30, "confirm": 15, "turn": 180, "boot": 300, "step": 1.0,
          "queue": 60, "budget": 300}


# Only normalize UI labels, never account names, environment names or command output.
LABELS = {
    'button "Executado em: Nuvem"': 'button "Runs on: Cloud"',
    'button "Executado em: ': 'button "Runs on: ',
    'button "Controle remoto': 'button "Remote Control',
    'button "Modelo: ': 'button "Model: ',
    'button "Ambiente: ': 'button "Environment: ',
    'button "Pasta: Começar do zero"': 'button "Folder: Start from scratch"',
    'menuitem "Ambientes"': 'menuitem "Environments"',
    'button "Enviar"': 'button "Send"',
    'button "Parar"': 'button "Stop"',
    'button "Mais opções para ': 'button "More options for ',
    'menuitem "Arquivar"': 'menuitem "Archive"',
    'button "Desarquivar"': 'button "Unarchive"',
}
FOLDER = 'button "Folder: Start from scratch"'


def weekly_limit(snapshot):
    """Only live controls count. A past refusal may still be visible in the conversation."""
    return bool(re.search(r'''(?m)^\s*- '?button "Uso: Semanal · todos os modelos: 100% e Reinicia [^"\n]+" \[ref=\w+\]''',
                          snapshot)
                and re.search(r'(?m)^\s*- button "Obter mais uso" \[ref=\w+\]', snapshot)
                and re.search(r'(?m)^\s*- generic \[ref=\w+\]: Limite semanal atingido$', snapshot))


def labels(snapshot):
    lines = []
    for line in snapshot.splitlines():
        if "[ref=" in line:
            for source, dest in LABELS.items():
                if source in line:
                    line = line.replace(source, dest, 1)
                    break
            if 'menuitemradio "' in line:
                line = line.replace(" , configurações de ambiente,", " , environment settings,")
        if "Permitir que o Claude execute este comando?" in line:
            line = line.replace("Permitir que o Claude execute este comando?", PERMISSION)
        lines.append(line)
    return "\n".join(lines)


class BrowserError(Exception):
    """A Mac Chrome call failed. The message is the tool name only."""


def session_hash(session):
    """SHA-256 of CLAUDE_CODE_REMOTE_SESSION_ID as seen inside the VM."""
    token = SESSION.fullmatch(CLOUD + "/" + session)
    if not token:
        blocked("ui_unexpected")
    return hashlib.sha256(("cse_" + session.removeprefix("session_")).encode()).hexdigest()


def origin(snapshot):
    match = re.search(r"Page URL: (\S+)", snapshot)
    if not match:
        blocked("ui_unexpected")
    # Claude adds this flag while it shows a permission request in the same session.
    return match.group(1).removesuffix("?taking_control=1")


def ref(snapshot, pattern):
    hits = [m.group(1) for line in snapshot.splitlines()
            if re.search(pattern, line) and (m := re.search(r"\[ref=(\w+)\]", line))]
    if len(hits) != 1:
        blocked("ui_unexpected")
    return hits[0]


def chrome_ready(cfg):
    """Read-only reachability check of the relay for the configured Mac."""
    if not cfg.macChromeMcp.is_file() or not os.access(cfg.macChromeMcp, os.X_OK):
        blocked("chrome_unavailable")
    try:
        done = subprocess.run([str(cfg.macChromeMcp), "status", cfg.mac], capture_output=True,
                              timeout=20, stdin=subprocess.DEVNULL, env={"PATH": os.environ.get("PATH", "")})
    except (OSError, subprocess.TimeoutExpired):
        blocked("chrome_unavailable")
    if done.returncode != 0 or b"connected" not in done.stdout:
        blocked("chrome_unavailable")


class Chrome:
    def __init__(self, client, mac):
        self.client = client
        self.mac = mac

    async def call(self, tool, **args):
        try:
            async with asyncio.timeout(35):
                r = await self.client.call_tool(tool, {"mac": self.mac, **args})
        except Exception as e:
            raise BrowserError(tool) from e
        if r.isError:
            raise BrowserError(tool)
        return "\n".join(b.text for b in r.content if b.type == "text")


@asynccontextmanager
async def mac_chrome(cfg):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    # Page contents and authentication errors stay out of the adapter's output.
    env = {"PATH": os.environ.get("PATH", "")}
    if os.environ.get("T3CODE_THREAD_ID"):
        env["T3CODE_THREAD_ID"] = os.environ["T3CODE_THREAD_ID"]
    params = StdioServerParameters(command=str(cfg.macChromeMcp), env=env)
    error = None
    with open(os.devnull, "w") as err:
        async with stdio_client(params, errlog=err) as (read, write):
            async with ClientSession(read, write) as client:
                await client.initialize()
                chrome = Chrome(client, cfg.mac)
                try:
                    yield chrome
                except (Stop, BrowserError) as exc:
                    # Keep application errors out of the MCP task group's ExceptionGroup.
                    error = exc
                finally:
                    try:
                        await chrome.call("browser_close")
                    except BrowserError:
                        pass
    if error is not None:
        raise error


class Claude:
    def __init__(self, chrome, cfg, target, *, sleep=asyncio.sleep, clock=time.monotonic, limits=None,
                 deadline=None, emitter=None):
        self.emitter = emitter
        self.chrome = chrome
        self.cfg = cfg
        self.target = target
        self.sleep = sleep
        self.clock = clock
        self.limits = {**LIMITS, **(limits or {})}
        self.deadline = deadline
        self.url = None
        self.owned = False
        self.original = {}
        self.folder_default = False

    async def call(self, tool, **args):
        result = await self.chrome.call(tool, **args)
        return labels(result) if tool == "browser_snapshot" else result

    def until(self, seconds):
        """Monotonic end of a wait, never past the action's deadline."""
        end = self.clock() + seconds
        return end if self.deadline is None else min(end, self.deadline)

    async def snapshot(self):
        s = await self.call("browser_snapshot")
        if self.url and origin(s) != self.url:
            blocked("tab_changed")
        return s

    def operator(self, s):
        if f'button "{self.target.operatorAccount} ' not in s:
            blocked("operator_mismatch")

    async def open(self, url):
        """Open our own tab in the configured profile and wait for the prompt box."""
        if self.owned:
            await self.call("browser_navigate", url=url)
        else:
            r = await self.call("mac_chrome_profile_tab", profile=self.cfg.chromeProfile, url=url, temporary=True)
            if f"Your tab in {self.cfg.chromeProfile}" not in r:
                blocked("chrome_profile_unavailable")
            self.owned = True
        self.url = url
        end = self.until(self.limits["load"])
        while True:
            s = await self.call("browser_snapshot")
            if (origin(s) == url and 'textbox "Prompt"' in s and (
                    'button "Environment: ' in s or (url == CLOUD and FOLDER in s))
                    and 'button "Model: ' in s):
                self.operator(s)
                return s
            if self.clock() >= end:
                blocked("ui_unexpected")
            await self.sleep(self.limits["step"] / 2)

    def configured(self, s):
        return (f'button "Environment: {self.target.environment}"' in s
                and f'button "Model: {self.target.model}' in s)

    async def click(self, pattern):
        await self.call("browser_click", target=ref(await self.snapshot(), pattern))

    async def select(self, field, value, *, restoring=False):
        if field == "Environment":
            await self.click(r'button "(?:Environment: |Folder: Start from scratch")')
            await self.click(r'menuitem "Environments"')
            choice = re.escape(value) if value is not None else r"(?:Automático|Automatic|Auto)"
            item = r'menuitemradio "' + choice + r' , environment settings'
            listing = await self.snapshot()
            if FOLDER in listing and value is not None:
                checked = re.findall(r'menuitemradio "([^"]+) , environment settings[^"]*" \[checked\]', listing)
                if len(checked) != 1 or checked[0] not in ("Automático", "Automatic", "Auto", "Default"):
                    blocked("selection_unconfirmed")
                if checked[0] == "Default" and self.original.get(field) == (None, value):
                    self.original[field] = ("Default", value)
                    self.folder_default = True
            if not re.search(item, listing) and re.search(r'menuitem "Show \d+ more"', listing):
                await self.click(r'menuitem "Show \d+ more"')
            choices = await self.snapshot()
            # Only restore the scratch folder's implicit cloud runner this way.
            # An explicitly requested image called Default must still match exactly.
            restore_folder = restoring and self.folder_default and value == "Default"
            if restore_folder and not re.search(item, choices):
                item = r'menuitemradio "(?:Automático|Automatic|Auto) , environment settings'
            if not re.search(item, choices) and ' , environment settings' in choices:
                blocked("environment_not_listed")
            await self.call("browser_click", target=ref(choices, item))
            if restore_folder:
                restored = await self.snapshot()
                if FOLDER in restored and 'button "Runs on: Cloud"' in restored:
                    return
        else:
            await self.click(r'button "Model: ')
            await self.click(r'menuitemradio "' + re.escape(value) + r'"')
        if value is None:
            if FOLDER not in await self.snapshot():
                blocked("selection_unconfirmed")
            return
        if f'button "{field}: {value}' not in await self.snapshot():
            blocked("selection_unconfirmed")

    async def new_session(self, text, mark, marker=None):
        """Create one session. Returns its id. After mark() every failure is uncertain.

        The new page must show this operation's marker. A page that only has a session URL may be
        another session reached by a stray navigation, and is never bound.
        """
        sender = turns.require(self.emitter)
        s = await self.open(CLOUD)
        if weekly_limit(s):
            blocked("weekly_limit_reached")
        # Current Claude Code also presents cloud images directly in the
        # Environments submenu. Never accept a repository or a remote runner.
        if re.search(r'button "Runs on: (?!Cloud")|button "Remote Control', s):
            blocked("cloud_runner_unavailable")
        explicit_cloud = 'button "Runs on: Cloud"' in s
        current = {"Environment": re.search(r'button "Environment: ([^"]+)"', s),
                   "Model": re.search(r'button "Model: ((?:Haiku|Sonnet|Opus) [0-9.]+)', s)}
        folder = FOLDER in s and not current["Environment"]
        if not current["Model"] or not current["Environment"] and not (folder and explicit_cloud):
            blocked("ui_unexpected")
        for field, wanted in (("Environment", self.target.environment), ("Model", self.target.model)):
            old = current[field][1] if current[field] else None
            if old != wanted:
                self.original[field] = (old, wanted)
            if old != wanted or (field == "Environment" and not explicit_cloud):
                await self.select(field, wanted)
        s = await self.snapshot()
        if 'button "Stop"' in s or 'button "Send" [ref=' in s:
            blocked("draft_pending")
        if weekly_limit(s):
            blocked("weekly_limit_reached")
        await self.call("browser_type", target=ref(s, 'textbox "Prompt"'), text=text)
        s = await self.snapshot()
        self.operator(s)
        if (not self.configured(s) or re.search(r'button "Runs on: (?!Cloud")|button "Remote Control', s)
                or explicit_cloud and not folder and 'button "Runs on: Cloud"' not in s):
            blocked("selection_unconfirmed")
        if weekly_limit(s):
            blocked("weekly_limit_reached")
        send = ref(s, r'button "Send" \[ref=')
        await mark()
        try:
            await sender.click(self, send)
            end = self.until(self.limits["session"])
            while True:
                url = origin(await self.call("browser_snapshot"))
                if found := SESSION.fullmatch(url):
                    self.url = url
                    if marker is None or await self.delivered(marker):
                        return found.group(1)
                    break
                if self.clock() >= end:
                    break
                await self.sleep(self.limits["step"])
        except (BrowserError, Stop):
            pass
        uncertain("create_unconfirmed")

    async def send(self, text, marker, mark):
        """Send one message in the open session. After mark() every failure is uncertain."""
        sender = turns.require(self.emitter)
        s = await self.snapshot()
        if PERMISSION in s:
            blocked("permission_required")
        end = self.clock() + self.limits["confirm"]
        while 'button "Stop"' in s:
            if self.clock() >= end or PERMISSION in s:
                blocked("session_busy")
            await self.sleep(self.limits["step"])
            s = await self.snapshot()
        if PERMISSION in s:
            blocked("permission_required")
        if 'button "Send" [ref=' in s:
            blocked("draft_pending")
        if not self.configured(s):
            blocked("selection_unconfirmed")
        if weekly_limit(s):
            blocked("weekly_limit_reached")
        await self.call("browser_type", target=ref(s, 'textbox "Prompt"'), text=text)
        s = await self.snapshot()
        self.operator(s)
        if weekly_limit(s):
            blocked("weekly_limit_reached")
        send = ref(s, r'button "Send" \[ref=')
        await mark()
        try:
            await sender.click(self, send)
            if await self.delivered(marker):
                return
        except (BrowserError, Stop):
            pass
        uncertain("send_unconfirmed")

    async def delivered(self, marker):
        end = self.until(self.limits["confirm"])
        while True:
            s = await self.snapshot()
            if marker in s and 'button "Send" [ref=' not in s:
                return True
            if self.clock() >= end:
                return False
            await self.sleep(self.limits["step"])

    async def wait(self, parse, timeout):
        """Poll for a result. Expands finished command outputs, never answers permission prompts."""
        end = self.until(timeout)
        expanded = set()
        permission = False
        while self.clock() < end:
            s = await self.snapshot()
            found = parse(s)
            if found and 'button "Stop"' not in s:
                return found
            if 'button "Stop"' not in s and weekly_limit(s):
                # The click already happened. Only the original receipt can settle the turn.
                uncertain("weekly_limit_reached")
            if PERMISSION in s:
                permission = True
            elif 'button "Stop"' not in s:
                permission = False
                for line in reversed(s.splitlines()):
                    m = DISCLOSURE.search(line)
                    if m and m[1] not in expanded and "[expanded]" not in line:
                        expanded.add(m[1])
                        try:
                            await self.call("browser_click", target=m[1])
                        except BrowserError:
                            # Streaming can replace a disclosure between snapshot and click.
                            pass
                        break
            await self.sleep(self.limits["step"])
        if permission:
            blocked("permission_required")
        return None

    async def archived(self, session):
        """Read the exact session. Absence from Recents is not an archive receipt."""
        url = CLOUD + "/" + session
        if self.owned:
            await self.call("browser_navigate", url=url)
        else:
            r = await self.call("mac_chrome_profile_tab", profile=self.cfg.chromeProfile, url=url, temporary=True)
            if f"Your tab in {self.cfg.chromeProfile}" not in r:
                blocked("chrome_profile_unavailable")
            self.owned = True
        self.url = url
        end = self.clock() + self.limits["load"]
        while self.clock() < end:
            s = await self.call("browser_snapshot")
            if origin(s) == url and ("This session is archived." in s or "Esta sessão está arquivada." in s) and 'button "Unarchive"' in s:
                self.operator(s)
                return True
            await self.sleep(self.limits["step"])
        return False

    async def archive(self, session, mark):
        """Archive one session from the list. False if it is not listed. After mark() failures are uncertain."""
        def locate(s):
            rows = s.splitlines()
            hits = [i for i, line in enumerate(rows) if line.strip().removeprefix("- /url: ") in ("/code/" + session, CLOUD + "/" + session)]
            if len(hits) > 1:
                blocked("ui_unexpected")
            if not hits or hits[0] == 0 or 'link "' not in rows[hits[0] - 1]:
                return rows, None
            return rows, hits[0]

        # On an open session prefer its own sidebar action. The index can lag
        # behind the most recent turn and show stale menu entries.
        current = CLOUD + "/" + session
        rows, i = [], None
        if self.url == current:
            # Let the final turn settle, then reload the exact page to avoid
            # acting on stale sidebar entries from the streaming view.
            await self.sleep(2 * self.limits["step"])
            rows, i = locate(await self.open(current))
        if i is None:
            rows, i = locate(await self.open(CLOUD))
        end = self.clock() + self.limits["load"]
        while i is None:
            if self.clock() >= end:
                return False
            await self.sleep(self.limits["step"])
            rows, i = locate(await self.snapshot())
        def menu_ref(rows, i):
            # A failed session adds status and icon rows before the menu. Stay inside
            # the same list item, even if the next one has no link of its own.
            depth = len(rows[i - 1]) - len(rows[i - 1].lstrip())
            end = next((j for j in range(i + 1, len(rows))
                        if 'link "' in rows[j] or len(rows[j]) - len(rows[j].lstrip()) < depth), len(rows))
            return ref("\n".join(rows[i:min(end, i+24)]), 'button "More options for ')

        try:
            target = menu_ref(rows, i)
        except Stop:
            await self.call("browser_hover", target=ref(rows[i - 1], 'link "'))
            await self.sleep(self.limits["step"])
            rows, i = locate(await self.snapshot())
            if i is None:
                blocked("ui_unexpected")
            target = menu_ref(rows, i)
        await self.call("browser_click", target=target)
        await self.sleep(3 * self.limits["step"])
        menu = await self.snapshot()
        self.operator(menu)
        if locate(menu)[1] is None:
            blocked("ui_unexpected")
        item = ref(menu, 'menuitem "Archive"')
        await mark()
        try:
            await self.call("browser_click", target=item)
            end = self.clock() + self.limits["confirm"]
            while True:
                await self.sleep(self.limits["step"])
                s = await self.snapshot()
                if session not in s and ("Archived session" in s or "Sessão arquivada" in s):
                    return True
                if self.clock() >= end:
                    break
        except (BrowserError, Stop):
            pass
        try:
            if await self.archived(session):
                return True
        except (BrowserError, Stop):
            pass
        uncertain("archive_unconfirmed")

    async def finish(self):
        """Restore the operator's new-session selectors and close our tab. Best effort."""
        if not self.owned:
            return
        # Cleanup has its own load window after the action's deadline.
        self.deadline = None
        try:
            if self.original:
                await self.open(CLOUD)
                for field, (previous, wanted) in reversed(self.original.items()):
                    if f'button "{field}: {wanted}' in await self.snapshot():
                        await self.select(field, previous, restoring=True)
            s = await self.call("browser_snapshot")
            if origin(s).startswith(CLOUD):
                await self.call("browser_tabs", action="close")
        except (BrowserError, Stop):
            pass
        self.owned = False
