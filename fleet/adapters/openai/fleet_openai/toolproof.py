"""Optional hybrid Codex turn. The CLI sends once, the web UI proves the tool output."""
import asyncio
import hashlib
import json
import re

from . import cloudcli, codex, profile, tasks
from .protocol import blocked, uncertain

WORK = r'button "Worked for [^"\n]+"'
RAN = 'button "Ran command"'
OUTPUT = 'button "Copy output"'


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def binding(cfg, tgt):
    if tgt.get("toolEnvironment"):
        return digest([tgt, {k: cfg[k] for k in ("codex", "operator", "chromeProfile", "chromeMcp", "mac")}])


def title(rec):
    return "Fleet Git " + rec["nonce"][:12]


def command(rec, tgt):
    return profile.script(nonce=rec["nonce"], name=rec["name"], generation=rec["generation"],
                          port=rec["args"]["port"], t3_path=tgt["t3Path"], t3_version=tgt["t3Version"],
                          profile=rec["profile"], fetch=tgt["fetchT3"], sample=tgt["sampleHTTP"],
                          cli=rec.get("cli"), first_task=rec["firstTask"], diagnostics=bool(rec.get("startupProbe")))


def prompt(rec, body):
    return title(rec) + ". Challenge " + rec["nonce"] + ". " + profile.prompt(body)


def require(ok):
    if not ok:
        # The coordinator may re-read this exact turn, never send a replacement.
        raise blocked("result_not_visible")


def canonical_line(rec, prep, sample_http):
    """Reject duplicate fields, trailing text and missing HTTP windows."""
    tools = profile.probes(rec["profile"]) + (["fleet"] if rec.get("cli") else [])
    values = ",".join(f"{key}:{int(prep['tools'][key])}" for key in tools)
    startup = ""
    if rec.get("startupProbe"):
        require("startup" in prep)
        timing = prep["startup"]
        startup = f" startup={timing['identityMs']},{timing['elapsedMs']}"
    window = ""
    require(sample_http == ("window" in prep))
    if sample_http:
        start, end = prep["window"]
        require(end - start >= 10000)
        window = f" window={start}-{end}"
    return (f"FLEET_PREP {rec['nonce']} {prep['bootId']} {prep['uid']} t3=1 "
            f"env={prep['environmentId']} tools={values or '-'}{startup}{window} "
            f"task={tasks.GIT_ROUNDTRIP}:{tasks.blob(rec['nonce'], rec['name'], rec['generation'])}")


def unique(pairs):
    require(len(pairs) == len(dict(pairs)))
    return dict(pairs)


def journal(runs, rec):
    """The terminal event can precede both client exit and the supervisor's last write."""
    token = rec["nonce"]
    events, notes = runs.events(token), runs.notes(token)
    require(not rec.get("reread") and not rec.get("steps"))
    try:
        require(all(runs.held(p) == (True, False) for p in (events, notes)))
        with events.open("rb") as stream:
            raw = stream.read(cloudcli.MAX_EVENTS + 1)
        require(len(raw) <= cloudcli.MAX_EVENTS and raw.endswith(b"\n"))
        with notes.open("rb") as stream:
            log = stream.read(cloudcli.MAX_ERROR + 1)
        require(len(log) <= cloudcli.MAX_ERROR and log.endswith(b"\n"))
        facts = [json.loads(line, object_pairs_hook=unique) for line in log.splitlines()]
        require([f["event"] for f in facts] == ["client", "exit"]
                and type(facts[-1]["code"]) is int and facts[-1]["code"] == 0)
        rows = [json.loads(line, object_pairs_hook=unique) for line in raw.splitlines()]
        require(len(rows) >= 4 and [r["type"] for r in rows[:2]] == ["thread.started", "turn.started"]
                and rows[0]["thread_id"] == rec["externalId"] and rows[-1]["type"] == "turn.completed")
        items = rows[2:-1]
        require(all(r["type"] in ("item.started", "item.updated", "item.completed")
                    and r["item"]["type"] == "agent_message" for r in items))
        messages = [r["item"]["text"].strip() for r in items if r["type"] == "item.completed"]
        require(1 <= len(messages) <= 2 and sum("FLEET_PREP" in line for line in messages) == 1)
        match = re.fullmatch(r"(?:```[a-z]*\n(FLEET_PREP [^\n]+)\n```|(FLEET_PREP [^\n]+))", messages[-1])
        require(match)
        return hashlib.sha256(raw + b"\0" + log).hexdigest(), messages[:-1], match[1] or match[2]
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise blocked("result_not_visible") from None


def one(text, pattern):
    hits = list(re.finditer(r"^ *- '?" + pattern + r"(?=[ ':]|$)", text, re.M))
    require(len(hits) == 1)
    return hits[0]


def normalized(command):
    return re.sub(r"[ \t\r\n]+", " ", command.strip(" \t\r\n"))


def exact_url(s, url):
    return re.findall(r"^- Page URL: (.*)$", s, re.M) == [url]


def operator(s, cfg):
    head, main, _ = s.partition("- main [ref=")
    return bool(main and codex.signed_in(head, cfg["operator"]))


async def check_operator(page):
    """Do not spend a turn if the selected profile cannot read the result."""
    await page.open(codex.START)
    for _ in range(12):
        await page.sleep(.5)
        s = await page.snapshot(codex.START)
        if exact_url(s, codex.START) and operator(s, page.cfg):
            return
    raise blocked("account_mismatch")


def context(s, cfg, tgt, rec):
    require(exact_url(s, codex.task_url(rec["externalId"])) and 'button "Stop' not in s
            and "This chat is archived" not in s)
    main = one(s, r"main \[ref=\w+\]")
    user = one(s, 'heading "You said:"')
    work = one(s, WORK)
    require(main.start() < user.start() < work.start())
    # Account names in the transcript or activity never identify the operator.
    require(operator(s, cfg))
    header = s[main.end():user.start()]
    heading = one(header, 'button "' + re.escape(title(rec)) + r'\.[^"\n]*" [^\n]*?\[ref=(\w+)\]')
    request = s[user.end():work.start()]
    require(request.count(title(rec) + ". Challenge " + rec["nonce"]) == 1)
    lab = one(s, 'button "' + re.escape(tgt["toolEnvironment"]) + '"')
    if not main.end() < lab.start() < user.start():
        panel = s[work.end():lab.start()]
        one(panel, 'heading "Latest response"')
        one(panel, r'button "Environment" \[expanded\]')
    return work, heading[1]


def compare(s, cfg, tgt, rec, body, progress, answer):
    work, header = context(s, cfg, tgt, rec)
    ran = one(s, RAN)
    require(work.end() < ran.start())
    before = s[work.end():ran.start()]
    require('heading "ChatGPT said:"' not in s[:work.start()])
    require(before.count('heading "ChatGPT said:"') == len(progress))
    if progress:
        require(re.findall(r"^ *- paragraph \[ref=\w+\]: (.*)$", before, re.M) == progress)
    after = s[ran.end():]
    block = after[:one(after, 'heading "ChatGPT said:"').start()]
    one(block, 'button "Copy command"')
    one(block, OUTPUT)
    one(block, r'generic \[ref=\w+\]: Success$')
    require(not re.search(r"^ *- generic \[ref=\w+\]: (Failed|Error|Cancelled|Running)\b", block, re.M))
    rows = re.findall(r"^ *- code \[ref=(\w+)\]: (.+)$", block, re.M)
    require(len(rows) == 2 and rows[0][0] != rows[1][0] and len(re.findall(r"^ *- '?code\b", block, re.M)) == 2)
    try:
        actual, output = (json.loads(row[1]) for row in rows)
    except (ValueError, RecursionError):
        raise blocked("result_not_visible") from None
    require(isinstance(actual, str) and normalized(actual) == normalized(body) and output == answer)
    return header


async def observe(page, tgt, rec, runs, prep, mark=None):
    """Expand only the matching activity. Never type a prompt or reopen an archive."""
    cfg = page.cfg
    url = codex.task_url(rec["externalId"])
    body = command(rec, tgt)
    require(digest(prompt(rec, body)) == rec.get("toolPrompt"))
    # turn.completed is streamed before the child exits. Give its supervisor
    # a bounded opportunity to fsync the exit note and release both locks.
    for _ in range(20):
        if not any(runs.held(path(rec["nonce"]))[1] for path in (runs.events, runs.notes)):
            break
        await asyncio.sleep(.1)
    initial = journal(runs, rec)
    log_sha, progress, answer = initial
    require(profile.result(answer, rec["nonce"], rec["profile"], cli=bool(rec.get("cli")),
                           first_task=rec["firstTask"]) == prep and prep["uid"] > 0)
    tasks.check(rec, prep)
    profile.evaluate(prep, rec["profile"], cli=bool(rec.get("cli")))
    require(canonical_line(rec, prep, tgt["sampleHTTP"]) == answer)
    evidence = digest([rec["toolBinding"], rec["toolPrompt"], rec["requestId"], rec["externalId"],
                       log_sha, normalized(body), answer, "Success"])
    if rec.get("prep"):
        require(rec["prep"] == prep and rec.get("turn", {}).get("toolProof") == evidence)
    await page.open(url)
    # Loading is read-only. Check account, URL, challenge and environment before each click.
    for pattern, following in ((WORK, RAN), (RAN, OUTPUT)):
        for _ in range(24):
            await page.sleep(.5)
            s = await page.snapshot(url)
            if re.search(pattern, s) and codex.task_environment(s, tgt["toolEnvironment"]):
                break
        context(s, cfg, tgt, rec)
        if not re.search(following, s):
            await page.call("browser_click", target=codex.ref(s, pattern))
    for _ in range(2):
        await page.sleep(.5)
        header = compare(await page.snapshot(url), cfg, tgt, rec, body, progress, answer)
    require(journal(runs, rec) == initial)
    if mark is not None:
        require(rec.get("toolVerified") == evidence)
        await page.call("browser_click", target=header)
        menu = await page.snapshot(url)
        compare(menu, cfg, tgt, rec, body, progress, answer)
        item = codex.ref(menu, r'menuitem "Archive"')
        require(journal(runs, rec) == initial)
        mark()
        page.allowed.add(codex.START)
        await page.call("browser_click", target=item)
        await page.sleep(1)
        if codex.origin(await page.call("browser_snapshot")) not in (codex.START, url):
            raise uncertain("archive_unconfirmed")
        await page.call("browser_navigate", url=url)
        await codex.archived(page, url, strict=True)
    return evidence
