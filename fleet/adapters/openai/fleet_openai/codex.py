"""Codex Cloud through the operator's Chrome profile on the Mac (mac-chrome MCP).

This follows the flow proven in the P02 trials: a new task from the ChatGPT start page with the
environment already selected under Location, then reading the task page by its UUID. Selectors
come from those trials. Anything that does not match stops the action instead of guessing.
"""
import asyncio
import contextlib
import os
import re
import time

from .protocol import EXTERNAL_ID, Outcome, blocked, require_emitter, uncertain

START = "https://chatgpt.com/"
TASK = re.compile(r"https://chatgpt\.com/local/(" + EXTERNAL_ID.pattern + r")")
DISCLOSURE = re.compile(r'button "(?:Worked for |Ran |Running |Command succeeded|Command failed|'
                        r'Show work|Show progress)[^"]*" \[ref=(\w+)\]')
CALL_TIMEOUT = 35


class BrowserError(Exception):
    """The relay or a tool call failed. Carries no page content."""


def task_url(external_id):
    assert EXTERNAL_ID.fullmatch(external_id)
    return "https://chatgpt.com/local/" + external_id


def origin(snapshot):
    m = re.search(r"Page URL: (\S+)", snapshot)
    if not m:
        raise blocked("page_unexpected")
    return m.group(1).split("?")[0].split("#")[0]


def ref(snapshot, pattern):
    hits = [m.group(1) for line in snapshot.splitlines() if re.search(pattern, line)
            and (m := re.search(r"\[ref=(\w+)\]", line))]
    if len(hits) != 1:
        raise blocked("page_unexpected")
    return hits[0]


def signed_in(snapshot, operator):
    return re.search(r"generic(?: \[ref=\w+\])?: " + re.escape(operator) + r"\s*$", snapshot, re.M)


def word(value):
    return r"(?<![\w-])" + re.escape(value) + r"(?![\w-])"


def location(snapshot, environment):
    return re.search(r'button "Location"[^\n]*\n[^\n]*' + word(environment), snapshot)


def task_environment(snapshot, environment, nonce=""):
    # The default cloud view has no repository label. Require the exact task's
    # challenge in the conversation as well as the Cloud summary on this URL.
    if environment == "Default environment" and nonce:
        conversation = snapshot.partition('region "Conversation"')[2]
        if (nonce in conversation and 'button "Environment" [expanded]' in conversation
                and re.search(r'button "Environment" \[expanded\][^\n]*\n[^\n]*\n[^\n]*button "Cloud"', conversation)):
            return True
    return re.search(r'button "' + re.escape(environment) + r'(?: · [^"]*)?"', snapshot)


def running(snapshot):
    return 'button "Stop"' in snapshot


def finished(snapshot):
    return not running(snapshot) and ('button "Copy"' in snapshot or
            'button "Copy message"' in snapshot.partition('heading "ChatGPT said:"')[2])


class Page:
    """One driving session. Opens only its own tabs and closes them on exit."""

    def __init__(self, call, cfg, *, sleep=asyncio.sleep, clock=time.monotonic):
        self._call = call
        self.cfg = cfg
        self.sleep = sleep
        self.clock = clock
        self.allowed = set()

    async def call(self, tool, **args):
        return await self._call(tool, {"mac": self.cfg["mac"], **args})

    async def open(self, url):
        r = await self.call("mac_chrome_profile_tab", profile=self.cfg["chromeProfile"], url=url, temporary=True)
        if "Your tab in " + self.cfg["chromeProfile"] not in r:
            raise blocked("chrome_profile_unavailable")
        self.allowed.add(url)

    async def snapshot(self, url):
        s = await self.call("browser_snapshot")
        if origin(s) != url:
            raise blocked("page_unexpected")
        return s

    async def close(self):
        try:
            s = await self.call("browser_snapshot")
            if origin(s) in self.allowed:
                await self.call("browser_tabs", action="close")
        finally:
            await self.call("browser_close")


def model_selected(s, label):
    if not label:
        return True
    pattern = r'button "' + re.escape(label) + r'" (?:\[active\] )?\[ref=\w+\]'
    return (len(re.findall(pattern, s)) == 1
            and 'Switch mode, current mode: Codex"' in s)


def unavailable(s, nonce):
    conversation = s.partition('region "Conversation"')[2]
    return (re.fullmatch("[a-f0-9]{32}", nonce) is not None and nonce in conversation and not running(s)
            and 'button "Worked for 0s"' in conversation
            and 'button "Choose another model"' in conversation
            and re.search(r"This model isn[’']t available", conversation) is not None
            and 'heading "ChatGPT said:"' not in conversation)


async def create_task(page, environment, message, before_send, *, emitter=None):
    """Send one new task. Returns its UUID. Never sends twice."""
    sender = require_emitter(emitter)
    cfg = page.cfg
    await page.open(START)
    s = ""
    stable = 0
    label = cfg.get("modelLabel")
    for _ in range(30):
        await page.sleep(0.5)
        s = await page.snapshot(START)
        if ('textbox "Do anything"' in s and location(s, environment)
                and signed_in(s, cfg["operator"]) and 'button "Send" [disabled]' in s
                and model_selected(s, label)):
            stable += 1
            if not label or stable >= 5:
                break
        else:
            stable = 0
    if not signed_in(s, cfg["operator"]):
        raise blocked("account_mismatch")
    if (not location(s, environment) or
            'Switch mode, current mode:' in s and 'Switch mode, current mode: Codex"' not in s):
        raise blocked("environment_not_selected")
    if 'button "Send" [disabled]' not in s or running(s):
        raise blocked("composer_busy")
    if label:
        if stable < 5:
            raise blocked("model_not_selected")
        await page.call("browser_click", target=ref(s, 'button "' + re.escape(label) + '"'))
        menu = await page.snapshot(START)
        model = re.sub(r" (Low|Medium|High|Extra High)$", "", label)
        checked = re.search(r'menuitemradio \[checked\] \[ref=(\w+)\][^\n]*\n[^\n]*: '
                            + re.escape(model) + r'\s*$', menu, re.M)
        if not checked:
            raise blocked("model_not_selected")
        # The checked row is not clickable. Close without changing the model.
        await page.call("browser_press_key", key="Escape")
        await page.sleep(1)
        s = await page.snapshot(START)
        if (not model_selected(s, label) or not signed_in(s, cfg["operator"]) or not location(s, environment)
                or 'button "Send" [disabled]' not in s or running(s)):
            raise blocked("page_changed")
    await page.call("browser_type", target=ref(s, r'textbox "Do anything"'), text=message)
    s = await page.snapshot(START)
    if not signed_in(s, cfg["operator"]) or not location(s, environment) or not model_selected(s, label):
        raise blocked("page_changed")
    send = ref(s, r'button "Send" \[ref=')
    await sender.click(page, send, before_send)
    for _ in range(40):
        await page.sleep(0.8)
        try:
            s = await page.call("browser_snapshot")
            m = TASK.fullmatch(origin(s))
        except (BrowserError, Exception):
            continue
        if m:
            page.allowed.add(m.group(0))
            return m.group(1)
    raise uncertain("create_unconfirmed")


async def read_task(page, environment, external_id, parse, *, wait=0, expand=False, nonce="", history=False):
    """Open the task page and return (state, parsed, snapshot).

    state is `result`, `running`, `idle` or `finished`. `finished` means the turn ended
    without a matching result. Expanding disclosures only changes the local view.
    """
    url = task_url(external_id)
    await page.open(url)
    await page.sleep(2)
    deadline = page.clock() + wait
    seen = set()
    loading = 25
    older = set()
    while True:
        s = (await page.snapshot(url)).split("### Events", 1)[0]
        # Codex virtualises longer conversations. Navigate through visible work
        # disclosures only, and require the actual receipt in the resulting view.
        if (history and signed_in(s, page.cfg["operator"]) and not running(s)
                and task_environment(s, environment, nonce)):
            proof = parse(s)
            if proof:
                return "result", proof, s
            conversation = s.partition('region "Conversation"')[2]
            links = re.findall(r'button "Worked for [^"\n]+" [^\n]*?\[ref=(\w+)\]', conversation)
            if links and links[0] not in older and len(older) < 6:
                older.add(links[0])
                await page.call("browser_click", target=links[0])
                await page.call("browser_press_key", key="PageUp")
                await page.sleep(1)
                continue
        if loading and ("Couldn't load messages" in s or not signed_in(s, page.cfg["operator"])
                        or not task_environment(s, environment, nonce)):
            loading -= 1
            await page.sleep(1)
            continue
        if "Couldn't load messages" in s:
            raise blocked("page_unavailable")
        if not signed_in(s, page.cfg["operator"]):
            raise blocked("account_mismatch")
        if not task_environment(s, environment, nonce):
            raise blocked("environment_mismatch")
        # A streamed answer can temporarily contain both the full console
        # receipt and an incomplete copy. Parse only after the turn stops.
        parsed = None if running(s) else parse(s)
        if parsed:
            return "result", parsed, s
        if unavailable(s, nonce):
            return "model_unavailable", None, s
        if finished(s) and not expand:
            return "finished", None, s
        if page.clock() >= deadline:
            return ("running" if running(s) else "idle"), None, s
        clicked = False
        if expand:
            for line in s.splitlines():
                m = DISCLOSURE.search(line)
                if m and m.group(1) not in seen and "[expanded]" not in line:
                    seen.add(m.group(1))
                    with contextlib.suppress(BrowserError):
                        await page.call("browser_click", target=m.group(1))
                    clicked = True
                    break
            if finished(s) and not clicked:
                return "finished", None, s
        await page.sleep(2)


@contextlib.asynccontextmanager
async def chrome(cfg):
    """Connect to the mac-chrome MCP relay over stdio. Page text never reaches the logs."""
    path = cfg["chromeMcp"]
    if not (os.path.isfile(path) and os.access(path, os.X_OK)):
        raise blocked("browser_unavailable")
    try:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
    except ImportError:
        raise blocked("browser_unavailable") from None
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    if os.environ.get("T3CODE_THREAD_ID"):
        env["T3CODE_THREAD_ID"] = os.environ["T3CODE_THREAD_ID"]
    params = StdioServerParameters(command=path, env=env)
    error = None
    with open(os.devnull, "w") as err:
        async with stdio_client(params, errlog=err) as (read, write):
            async with ClientSession(read, write) as client:
                await client.initialize()

                async def call(tool, args):
                    try:
                        async with asyncio.timeout(CALL_TIMEOUT):
                            r = await client.call_tool(tool, args)
                    except Exception:
                        raise BrowserError(tool) from None
                    if r.isError:
                        raise BrowserError(tool)
                    return "\n".join(b.text for b in r.content if b.type == "text")

                page = Page(call, cfg)
                try:
                    yield page
                except (Outcome, BrowserError) as exc:
                    error = exc
                finally:
                    with contextlib.suppress(Exception):
                        await page.close()
    if error is not None:
        raise error


def chat_actions(s, task):
    """Only the actions directly attached to this exact sidebar link."""
    lines = s.splitlines()
    hits = [i for i, line in enumerate(lines) if line.strip() == "- /url: /local/" + task]
    if len(hits) != 1 or hits[0] + 1 >= len(lines):
        raise blocked("task_not_listed")
    return ref(lines[hits[0]+1], r'button "Chat actions"')


def failed_guest_check(s, rec):
    """Only an explicit failed checksum in the answer to the initial preparation."""
    conversation = s.partition('region "Conversation"')[2]
    question, sep, _ = conversation.partition('heading "ChatGPT said:"')
    answer = conversation.rpartition('heading "ChatGPT said:"')[2]
    return bool(rec.get("guest") and not rec.get("prep") and not rec.get("steps")
                and sep and rec["nonce"] in question and not running(s)
                and conversation.count('heading "You said:"') == 1 and 'heading "You said:"' in question
                and re.search(r'(?m)^\s*- paragraph(?: \[ref=\w+\])?: "Failed step: guest\.py checksum verification\."\s*$', answer))


async def archive_task(page, rec, parse, mark):
    task = rec["externalId"]
    url = task_url(task)
    state, prep, s = await read_task(page, rec["environment"], task, parse,
                                     wait=20, nonce=rec["nonce"], history=bool(rec.get("guest")))
    rejected = not rec.get("prep") and state == "model_unavailable" and not prep
    checksum = state == "finished" and not prep and failed_guest_check(s, rec)
    if not rejected and not checksum and (state != "result" or prep != rec.get("prep") or running(s)):
        raise blocked("task_not_finished")
    await page.call("browser_click", target=chat_actions(s, task))
    s = await page.snapshot(url)
    if checksum and not failed_guest_check(s, rec):
        raise blocked("page_changed")
    if rejected and not unavailable(s, rec["nonce"]):
        raise blocked("page_changed")
    if not signed_in(s, page.cfg["operator"]) or running(s) or parse(s) != prep:
        raise blocked("page_changed")
    chat_actions(s, task)
    item = ref(s, r'menuitem "Archive"')
    mark()
    page.allowed.add(START)
    await page.call("browser_click", target=item)
    await page.sleep(1)
    if origin(await page.call("browser_snapshot")) not in (START, url):
        raise uncertain("archive_unconfirmed")
    await page.call("browser_navigate", url=url)
    await archived(page, url)


async def archived(page, url, *, strict=False):
    """Require two independent views on the exact task, with no remaining active row."""
    first = False
    active_row = re.compile(r"^\s*- /url: (?:https://chatgpt\.com)?" + re.escape(url[len(START)-1:]) + r"(?:[?#\s]|$)", re.M)
    for _ in range(24):
        await page.sleep(1)
        s = await page.snapshot(url)
        head, main, _ = s.partition("- main [ref=")
        if (re.findall(r"^(?:- )?Page URL: (.*)$", s, re.M) != [url]
                or (strict and not main) or not signed_in(head, page.cfg["operator"])
                or running(s) or active_row.search(head)
                or "This chat is archived" not in s or 'button "Unarchive and open"' not in s):
            first = False
            continue
        if first:
            return
        first = True
        await page.call("browser_navigate", url=url)
    raise uncertain("archive_unconfirmed")


async def follow_task(page, rec, previous, message, mark, *, emitter=None):
    """Submit at most once to an idle, identified task with its prior receipt."""
    sender = require_emitter(emitter)
    url = task_url(rec["externalId"])
    state, prep, s = await read_task(page, rec["environment"], rec["externalId"], previous,
                                     wait=20, nonce=rec["nonce"], history=bool(rec.get("guest")))
    if state != "result" or prep != rec["prep"] or 'button "Send" [disabled]' not in s:
        raise blocked("task_not_finished")
    box = ref(s, r'textbox "Ask for follow-up changes"')
    await page.call("browser_type", target=box, text=message)
    for _ in range(10):
        await page.sleep(.4)
        s = await page.snapshot(url)
        if 'button "Send" [ref=' in s or running(s):
            break
    if (not signed_in(s, page.cfg["operator"]) or running(s) or previous(s) != prep
            or not task_environment(s, rec["environment"], rec["nonce"])):
        raise blocked("page_changed")
    send = ref(s, r'button "Send" \[ref=')
    await sender.click(page, send, mark)


async def wait_follow(page, rec, parse):
    deadline = page.clock() + 235
    refresh = page.clock() + 40
    while page.clock() < deadline:
        await page.sleep(3)
        s = await page.snapshot(task_url(rec["externalId"]))
        if (signed_in(s, page.cfg["operator"]) and not running(s)
                and task_environment(s, rec["environment"], rec["nonce"])):
            result = parse(s.split("### Events", 1)[0])
            if result:
                return result
        # A tab scrolled into the past can remain there after the send.
        # Reopen the exact task in this tab, without interacting with Send.
        if page.clock() >= refresh and not running(s):
            await page.call("browser_navigate", url=task_url(rec["externalId"]))
            refresh = page.clock() + 45
    raise uncertain("followup_unconfirmed")
