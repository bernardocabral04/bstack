"""Read and reconcile one or two project conversations per batch.

New work requires verified tool isolation. Recovery reads the same account twice
and commits every binding in one rename. No machine generation is involved.
"""
import asyncio
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys

from . import claude, config, journal, session_coordinator, session_quarantine
from .protocol import MAX_REQUEST, REQUEST_ID, SHA256, TOKEN, Stop, blocked, failed, uncertain

SCOPE = "session-project-v1"
MODEL = "Haiku 5.5 Low"
LIMIT = 2
HISTORY = 20
SESSION = re.compile(r"session_[a-zA-Z0-9]{24}")
OPERATIONS = {
    "group": ("anchor", "tabs"),
    "draft": ("texts",),
    "authorize": ("texts", "budgetCents", "maxTurns"),
    "reconcile": ("texts",),
    "deliver": ("texts",),
    "audit": ("text", "output", "head", "body", "tail"),
}
QUARANTINE = {"quarantine": ("sha256", "sessionHash"), "check_cleanup": ("receiptSha256",)}

# The coordinator owns these tabs. Reading never creates a tab or changes the
# account, environment or model. Only candidate links and marker matches leave it.
ACCOUNT = r"""
const home = 'https://claude.ai/code';
function check(ok) { if (!ok) throw Error('unconfirmed project'); }
async function account() {
  check(await page.evaluate(()=>location.origin==='https://claude.ai'));
  const selector='[data-testid=user-menu-button]';
  await page.waitForSelector(selector,{timeout:15000});
  await page.click(selector);
  const match=await page.evaluate(email=>{
    const menus=[...document.querySelectorAll('[role=menu], [role=dialog]')].filter(e=>e.offsetWidth);
    return document.querySelector('[data-testid=user-menu-button]').innerText.includes('Ultra')
      && menus.length===1 && menus[0].innerText.toLowerCase().split(/\s+/).includes(email);
  },input.account);
  await page.keyboard.press('Escape');
  check(match);
}
const current=await page.url();
check(current===home || /^https:\/\/claude\.ai\/code\/session_[a-zA-Z0-9]{24}$/.test(current));
await account();
"""

READER = ACCOUNT + r"""
if (input.mode==='initial' || input.mode==='history') {
  if (current!==home) {
    check(input.mode==='history');
    await page.goto(home);
    await account();
  }
  const selector='a[href^="/code/session_"]';
  await page.waitForFunction(sel=>[...document.querySelectorAll(sel)].filter(e=>e.offsetWidth).length===20,
                             selector,{timeout:10000});
  return page.evaluate(({home,selector,input})=>{
    if (location.href!==home) return null;
    if (input.mode==='initial') {
      const labels=[...document.querySelectorAll('button[aria-label]')].filter(e=>e.offsetWidth)
        .map(e=>e.ariaLabel).filter(s=>/^(Environment:|Folder:|Runs on:|Model:|Remote Control)/.test(s));
      const box=document.querySelector('[data-testid=code-prompt-input]');
      if (!box || box.innerText.trim() || labels.length!==3 || !labels.includes('Runs on: Cloud')
          || !labels.includes('Environment: '+input.environment) || !labels.includes('Model: '+input.model))
        return null;
    }
    return [...document.querySelectorAll(selector)].filter(e=>e.offsetWidth)
      .map(e=>e.getAttribute('href').slice('/code/'.length));
  },{home,selector,input});
}
const url=home+'/'+input.session;
if (input.archiveOnly) check(current===url || current===home && await page.evaluate(()=>
  !document.querySelector('[data-testid=code-prompt-input]')?.innerText.trim()));
if (input.mode==='visit') {
  check(current===home && await page.evaluate(({ids,tail})=>{
    const links=[...document.querySelectorAll('a[href^="/code/session_"]')].filter(e=>e.offsetWidth)
      .map(e=>e.getAttribute('href').slice('/code/'.length));
    return links.length===20 && ids.every(id=>links.slice(0,ids.length).includes(id))
      && tail.every((id,i)=>links[i+ids.length]===id);
  },input));
} else if (input.mode==='repeat') check(current===url);
else check(input.mode==='archive');
await page.goto(url);
await page.waitForSelector('[data-testid=user-message]',{timeout:15000});
await account();
return page.evaluate(({url,input})=>{
  const rows=[...document.querySelectorAll('[data-testid=user-message]')];
  const pos=rows[0]?.closest('[data-message-position]')?.dataset;
  const labels=[...document.querySelectorAll('button[aria-label]')].map(e=>e.ariaLabel);
  const archived=document.body.innerText.includes('This session is archived.');
  if (location.href!==url || rows.length!==1 || pos?.messagePosition!=='1' || pos?.messageCount!=='2'
      || (input.mode==='archive' ? !archived : archived || !labels.includes('Environment: '+input.environment)
          || !labels.includes('Model: '+input.model))) return null;
  return input.markers.map(marker=>rows[0].innerText.startsWith(marker));
},{url,input});
"""

COMPOSER = ACCOUNT + r"""
check(current===home);
const field=page.locator('[data-testid=code-prompt-input]');
const send=page.locator('button[data-testid=code-prompt-send]');
async function checkDraft() {
  return page.evaluate(input=>{
    const labels=[...document.querySelectorAll('button[aria-label]')].filter(e=>e.offsetWidth)
      .map(e=>e.ariaLabel).filter(s=>/^(Environment:|Folder:|Runs on:|Model:|Remote Control)/.test(s));
    const boxes=document.querySelectorAll('[data-testid=code-prompt-input]');
    if(location.href!=='https://claude.ai/code'||boxes.length!==1||labels.length!==3||
       !labels.includes('Runs on: Cloud')||!labels.includes('Environment: '+input.environment)||
       !labels.includes('Model: '+input.model)||document.querySelector('[data-testid=user-message]')||
       document.querySelector('button[aria-label="Stop"]')||
       /permission required|weekly limit reached|approve once|allow this command/i.test(document.body.innerText))
        return 'blocked';
    const box=boxes[0];
    if(!box.innerText.trim())return 'empty';
    return [...box.querySelectorAll('p')].map(e=>e.textContent).join('\n')===input.text?'exact':'changed';
  },input);
}
if(input.mode==='draft' && await checkDraft()==='empty')await field.fill(input.text);
check(await send.count()===1 && await send.isEnabled() && await checkDraft()==='exact');
if(input.mode==='deliver')await send.click();
return true;
"""


def label(request_id):
    return "fleet-project-" + journal.digest(request_id)[:20]


def call(*args, source=None):
    launcher = Path.home()/".agents/bin/mac-usage/bin/mac-browser"
    env = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR", "USER", "T3CODE_THREAD_ID") if k in os.environ}
    try:
        proc = subprocess.run([launcher, *args, "--json"], input=source or b"", capture_output=True,
                              timeout=75, env=dict(env, MAC_BROWSER_GROUPS="0"), check=True)
        return json.loads(proc.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        uncertain("reader_unavailable")


class Reader:
    @staticmethod
    def require_tool_isolation(target):
        # This web transport offers no verifiable restriction to the approved
        # command. A prompt, a VM assertion and a past authorization cannot supply it.
        blocked("tool_isolation_unconfirmed")

    def __init__(self, target, ids):
        self.target = target
        self.labels = list(map(label, ids))
        self.tabs = [self.owned(name) for name in self.labels]
        groups = [g for g in call("groups") if all(t in g["tabs"] for t in self.tabs)]
        if (len(set(self.tabs)) != len(ids) or len(groups) != 1
                or any(groups[0].get(k) for k in ("parent", "pinned", "truncated"))):
            uncertain("tab_mismatch")
        self.group = groups[0]["id"]

    @staticmethod
    def owned(name):
        reply = call("--session", name, "browse", "tab", "list")
        tabs = [t["appTabId"] for t in reply["data"]["tabs"] if t.get("openedBySession") is True
                and t.get("openedBy") and t.get("appTabId")]
        if reply["success"] is not True or len(tabs) != 1:
            uncertain("tab_mismatch")
        return tabs[0]

    def read(self, index, mode, **kwargs):
        data = dict(mode=mode, account=self.target.operatorAccount.lower(),
                    environment=self.target.environment, model=self.target.model, **kwargs)
        program = COMPOSER if mode in ("draft","inspect","deliver") else READER
        return self.script(index, "const input=" + json.dumps(data) + ";\n" + program)

    def script(self, index, source):
        name = self.labels[index]
        if self.owned(name) != self.tabs[index]:
            uncertain("tab_mismatch")
        reply = call("--session", name, "browse", "script", "--timeout", "60s", source=source.encode())
        if reply["success"] is not True or reply["data"]["value"] is None:
            uncertain("observation_unconfirmed")
        return reply["data"]["value"]


def group_reference(ui, expected, anchor):
    """Keep the original group. Only an owned working tab can replace a lost anchor."""
    if ui.tabs != expected or anchor in expected:
        uncertain("tab_mismatch")
    groups = call("groups")
    found = [g for g in groups if g["id"] == ui.group]
    if len(found) != 1:
        uncertain("tab_mismatch")
    group = found[0]
    if (group.get("name") != "Fleet" or not group.get("profile") or group.get("window") is None
            or any(group.get(k) for k in ("parent", "pinned", "truncated"))
            or len([g for g in groups if g.get("profile") == group["profile"] and
                    g.get("name") == "Fleet"]) != 1):
        uncertain("tab_mismatch")
    tabs = call("tabs", "--flat")
    present = any(t["id"] == anchor for t in tabs)
    if present != (anchor in group["tabs"]):
        uncertain("tab_mismatch")
    for tab in expected + ([anchor] if present else []):
        rows = [t for t in tabs if t["id"] == tab]
        if (len(rows) != 1 or group["tabs"].count(tab) != 1 or rows[0].get("group") != ui.group
                or rows[0].get("pinned") or rows[0].get("split")
                or any(rows[0].get(k) != group[k] for k in ("profile", "window"))):
            uncertain("tab_mismatch")
    if [ui.owned(name) for name in ui.labels] != expected:
        uncertain("tab_mismatch")
    return dict(anchorPresent=present, reader=None if present else ui.labels[0],
                groupHash=journal.digest(ui.group))


def histories(ui, n, mode):
    first = None
    for i in range(n):
        rows = ui.read(i, mode)
        if (type(rows) is not list or len(rows) != HISTORY
                or not all(type(r) is str and SESSION.fullmatch(r) for r in rows) or len(set(rows)) != HISTORY):
            uncertain("history_incomplete")
        if first is None:
            first = rows
        elif (rows[n:] != first[n:] or set(rows[:n]) != set(first[:n])
              or mode == "initial" and rows != first):
            uncertain("history_disagrees")
    return first


def fingerprints(batch, rows):
    return [journal.digest([batch["nonce"], r]) for r in rows]


def identify(ui, batch):
    n = len(batch["ids"])
    rows = histories(ui, n, "history")
    after = fingerprints(batch, rows)
    before = batch["before"]
    if not set(after[:n]).isdisjoint(before) or after[n:] != before[:-n]:
        uncertain("history_ambiguous")
    order = []
    for i, key in enumerate(rows[:n]):
        info = dict(session=key, markers=batch["markers"])
        found = ui.read(i, "visit", ids=rows[:n], tail=rows[n:], **info)
        if (type(found) is not list or len(found) != n or not all(type(v) is bool for v in found)
                or sum(found) != 1 or found.index(True) in order):
            uncertain("marker_ambiguous")
        if journal.digest(ui.read(i, "repeat", **info)) != journal.digest(found):
            uncertain("identity_changed")
        order.append(found.index(True))
    return [(rows[i], batch["ids"][i]) for i in map(order.index, range(n))]


def validate(q):
    if (type(q) is not dict or type(q.get("version")) is not int or q["version"] != 1
            or q.get("action") not in ("intent", "recover", "lookup", "check_archive", *OPERATIONS, *QUARANTINE)):
        failed("invalid_request")
    if q["action"] != "intent":
        fields = OPERATIONS.get(q["action"], QUARANTINE.get(q["action"], ()))
        if (set(q) != {"version", "action", "requestId", *fields} or type(q["requestId"]) is not str
                or not REQUEST_ID.fullmatch(q["requestId"])):
            failed("invalid_request")
        if q["action"] in QUARANTINE and any(type(q[k]) is not str or not SHA256.fullmatch(q[k]) for k in fields):
            failed("invalid_request")
        if "texts" in fields and (type(q["texts"]) is not list or not 1<=len(q["texts"])<=LIMIT
                                  or any(type(t) is not str or not t for t in q["texts"])):
            failed("invalid_request")
        if q["action"]=="authorize" and (type(q["budgetCents"]) is not int or q["budgetCents"]!=0
                or type(q["maxTurns"]) is not int or q["maxTurns"]!=len(q["texts"])):
            failed("invalid_request")
        if q["action"]=="audit" and any(type(q[k]) is not str or not q[k] for k in fields):
            failed("invalid_request")
        if q["action"]=="group":
            tabs = q["tabs"]
            if (type(tabs) is not list or not 1 <= len(tabs) <= LIMIT or
                    any(type(t) is not str or not TOKEN.fullmatch(t) for t in [q["anchor"], *tabs])
                    or len(set(tabs)) != len(tabs) or q["anchor"] in tabs):
                failed("invalid_request")
        return
    if (set(q) != {"version", "action", "projects", "target"} or type(q["target"]) is not str
            or not TOKEN.fullmatch(q["target"]) or type(q["projects"]) is not list
            or not 1 <= len(q["projects"]) <= LIMIT):
        failed("invalid_request")
    for p in q["projects"]:
        if (type(p) is not dict or set(p) != {"requestId", "sha256"}
                or type(p["requestId"]) is not str or not REQUEST_ID.fullmatch(p["requestId"])
                or type(p["sha256"]) is not str or not SHA256.fullmatch(p["sha256"])):
            failed("invalid_request")
    if len({p["requestId"] for p in q["projects"]}) != len(q["projects"]):
        failed("invalid_request")


def identity(cfg, key):
    target = cfg.target(key)
    if target.cli or not config.EMAIL.fullmatch(target.operatorAccount) or target.model != MODEL:
        blocked("session_target_required")
    return target, journal.digest([key, target.operatorAccount.lower(), target.environment, target.model])


def start(cfg, q, state, save):
    target, account = identity(cfg, q["target"])
    ids = [p["requestId"] for p in q["projects"]]
    for p in q["projects"]:
        old = state["projects"].get(p["requestId"])
        if old:
            if old["sha256"] != p["sha256"] or old["account"] != account or old["batch"] != journal.digest(q):
                failed("request_mismatch")
            uncertain("intent_recorded")
    if "active" in state:
        blocked("project_busy")
    # A new ID does not make rejected work new. Accepted content is not affected.
    rejected = {p["sha256"] for p in state["projects"].values() if "quarantine" in p}
    if any(p["sha256"] in rejected for p in q["projects"]):
        blocked("project_quarantined")
    Reader.require_tool_isolation(target)
    ui = Reader(target, ids)
    batch = dict(nonce=secrets.token_hex(16), ids=ids, target=q["target"], group=journal.digest(ui.group))
    batch["before"] = fingerprints(batch, histories(ui, len(ids), "initial"))
    batch["markers"] = ["Fleet project " + journal.digest([batch["nonce"], account, p]) + ". "
                        for p in q["projects"]]
    for p in q["projects"]:
        state["projects"][p["requestId"]] = dict(sha256=p["sha256"], account=account, batch=journal.digest(q))
    state["active"] = batch
    save()
    return dict(status="ok", reason="intent_recorded",
                projects=[dict(requestId=k, marker=m) for k, m in zip(ids, batch["markers"])])


def audit(ui, batch, project, index, q):
    if "sessions" not in batch:
        uncertain("project_unbound")
    if (batch.get("drafts", {}).get(q["requestId"]) != journal.digest(q["text"])
            or q["text"].count(q["head"] + q["body"] + q["tail"]) != 1):
        failed("request_mismatch")
    position = batch["ids"].index(project["reader"])

    async def script(source):
        account = json.dumps(dict(account=ui.target.operatorAccount.lower()))
        return ui.script(position, "const input=" + account + ";\n" + ACCOUNT
                         + "\nreturn await (async()=>{\n" + source + "\n})();")

    try:
        return asyncio.run(session_coordinator.audit(script, batch["sessions"][index], batch["markers"][index],
                           q["output"], q["head"], q["body"], q["tail"]))
    except ValueError:
        uncertain("archive_mismatch")


def reconcile(ui, batch, texts, attempted, mode):
    # Delivery is strictly in request order. Inspect only attempted conversations
    # via history, leaving every unsent draft in its original tab.
    for i in range(attempted, len(texts)):
        if ui.read(i, mode, text=texts[i]) is not True:
            uncertain("draft_unconfirmed")
    if not attempted:
        if fingerprints(batch, histories(ui, len(texts), "history")) != batch["before"]:
            uncertain("history_changed")
        return []
    prefix = dict(batch, ids=batch["ids"][:attempted], markers=batch["markers"][:attempted])
    found = [claude.session_hash(value) for value, _ in identify(ui, prefix)]
    previous = batch.get("observed", [])
    if previous != found[:len(previous)]:
        uncertain("identity_changed")
    return found


def operate(cfg, q, state, save):
    key, action = q["requestId"], q["action"]
    batch = state.get("active")
    if not batch or key not in batch["ids"]:
        blocked("batch_inactive")
    ids, projects = batch["ids"], state["projects"]
    target, account = identity(cfg, batch["target"])
    if any(projects[k]["account"] != account for k in ids):
        uncertain("target_changed")
    index = ids.index(key)
    reply = dict(status="ok", requestId=key)
    if "quarantine" in projects[key] and action != "group":
        blocked("project_quarantined")
    if action not in ("audit", "group"):
        texts = q["texts"]
        if len(texts)!=len(ids) or any(not t.startswith(m) for t,m in zip(texts,batch["markers"])):
            failed("request_mismatch")
        digests = {k:journal.digest(t) for k,t in zip(ids,texts)}
        if "sessions" in batch:
            blocked("already_bound")
        if "drafts" in batch and batch["drafts"] != digests:
            failed("request_mismatch")
        if "drafts" not in batch and action != "draft":
            blocked("draft_required")
        attempted = batch.get("attempted", 0)
        if action in ("draft","authorize") and "attempted" in batch:
            blocked("already_authorized")
        if action == "deliver":
            if "attempted" not in batch:
                blocked("authorization_required")
            if index < attempted:
                uncertain("delivery_attempted")
            if index > attempted:
                blocked("delivery_order")
        if action in ("draft", "authorize", "deliver"):
            Reader.require_tool_isolation(target)
    ui = Reader(target, ids)
    if journal.digest(ui.group) != batch["group"]:
        uncertain("tab_mismatch")
    if action == "group":
        return dict(reply, reason="group_confirmed", **group_reference(ui, q["tabs"], q["anchor"]))
    if action == "audit":
        checksum = audit(ui, batch, projects[key], index, q)
        projects[key]["audit"] = checksum
        save()
        return dict(reply, reason="archive_audited", commandSha256=checksum)
    if action == "draft" and "drafts" not in batch:
        batch["drafts"] = digests
        save()
    observed = reconcile(ui, batch, texts, attempted, "draft" if action=="draft" else "inspect")
    if set(observed) & {p.get("sessionHash") for p in projects.values()}:
        uncertain("session_crossed")
    batch["observed"] = observed
    if action == "authorize":
        batch["attempted"] = 0
    if action == "deliver":
        # A crash after this write is ambiguous even if the click never happened.
        batch["attempted"] += 1
    save()
    if action == "deliver" and ui.read(index,"deliver",text=texts[index]) is not True:
        uncertain("delivery_unconfirmed")
    return dict(reply, reason={"draft":"drafts_ready", "authorize":"batch_authorized",
                "reconcile":"reconciled", "deliver":"click_returned"}[action],
                observed=observed, attempted=batch.get("attempted",0), authorized="attempted" in batch)


def close_batch(state):
    batch = state["active"]
    for key in batch["ids"]:
        p = state["projects"][key]
        if "quarantine" in p:
            if (p["quarantine"].get("archived") is not True
                    or "cleanup" not in p["quarantine"] or "audit" in p):
                return
        elif not p.get("archived") or "drafts" in batch and "audit" not in p:
            return
    del state["active"]


def quarantine(cfg, q, state, save, project):
    key, action = q["requestId"], q["action"]
    if "sessionHash" not in project:
        uncertain("project_unbound")
    if action == "quarantine" and any(q[k] != project[k] for k in QUARANTINE[action]):
        failed("request_mismatch")
    if "audit" in project or project.get("archived"):
        blocked("already_audited")
    if action != "quarantine" and "quarantine" not in project:
        blocked("quarantine_required")
    record = project.get("quarantine", {})
    if action == "check_cleanup":
        if record.get("archived") is not True:
            blocked("archive_required")
        if "cleanup" in record and record["cleanup"]["receiptSha256"] != q["receiptSha256"]:
            failed("request_mismatch")
    mark = action == "quarantine" and "quarantine" not in project
    archive = action == "check_archive" and record.get("archived") is not True
    cleanup = action == "check_cleanup" and "cleanup" not in record
    if mark or archive or cleanup:
        batch = state.get("active")
        if not batch or key not in batch["ids"] or "sessions" not in batch:
            uncertain("project_unbound")
        ids = batch["ids"]
        target, account = identity(cfg, batch["target"])
        if any(state["projects"][k]["account"] != account for k in ids):
            uncertain("target_changed")
        i = ids.index(key)
        sid = batch["sessions"][i]
        marker = "Fleet project " + journal.digest([batch["nonce"], account,
                  dict(requestId=key, sha256=project["sha256"])]) + ". "
        if (not SESSION.fullmatch(sid) or claude.session_hash(sid) != project["sessionHash"]
                or batch["markers"][i] != marker or ids.count(key) != 1
                or batch["sessions"].count(sid) != 1):
            uncertain("identity_changed")
        if mark:
            project["quarantine"] = record
        else:
            # A dedicated reader can survive loss of the original group. It has
            # no delivery authority and never rebinds the original batch.
            if "archive-" + key in state["projects"]:
                blocked("tab_mismatch")
            ui = Reader(target, ["archive-" + key])
            group_reference(ui, ui.tabs, None)
            matches = ui.read(0, "archive", session=sid, markers=batch["markers"], archiveOnly=True)
            if journal.digest(matches) != journal.digest([k == key for k in ids]):
                uncertain("archive_unconfirmed")
            if cleanup:
                proof = session_quarantine.read(ui, ACCOUNT, sid, marker, q["receiptSha256"])
            group_reference(ui, ui.tabs, None)
            if cleanup:
                record["cleanup"] = proof
                close_batch(state)
            else:
                record["archived"] = True
        save()
    closed = "cleanup" in record
    reply = dict(status="blocked" if action in ("lookup", "recover") else "ok",
                 reason="quarantine_closed" if closed else "quarantine_pending",
                 requestId=key, sha256=project["sha256"], sessionHash=project["sessionHash"],
                 accepted=False, archiveConfirmed=record.get("archived") is True,
                 cleanupConfirmed=closed, reader=label("archive-" + key))
    if closed:
        reply["cleanupSha256"] = journal.digest(record["cleanup"])
    return reply


def transition(cfg, q, state, save):
    if q["action"] == "intent":
        return start(cfg, q, state, save)
    if q["action"] in OPERATIONS:
        return operate(cfg, q, state, save)
    key = q["requestId"]
    project = state["projects"].get(key)
    if project is None:
        failed("not_found")
    if q["action"] in QUARANTINE or "quarantine" in project:
        return quarantine(cfg, q, state, save, project)
    archive = q["action"] == "check_archive"
    if not project.get("archived") and (archive or q["action"] == "recover" and "sessionHash" not in project):
        batch = state["active"]
        ids = batch["ids"]
        target, account = identity(cfg, batch["target"])
        if key not in ids or any(state["projects"][k]["account"] != account for k in ids):
            uncertain("target_changed")
        if archive and "sessions" not in batch:
            uncertain("project_unbound")
        ui = Reader(target, ids)
        if journal.digest(ui.group) != batch["group"]:
            uncertain("tab_mismatch")
        if archive:
            if "drafts" in batch and "audit" not in project:
                blocked("audit_required")
            i = ids.index(key)
            matches = ui.read(ids.index(project["reader"]), "archive", session=batch["sessions"][i],
                              markers=batch["markers"])
            if journal.digest(matches) != journal.digest([k == key for k in ids]):
                uncertain("archive_unconfirmed")
            project["archived"] = True
            close_batch(state)
        else:
            if "drafts" in batch and batch.get("attempted") != len(ids):
                uncertain("reconcile_required")
            matches = identify(ui, batch)
            observed = batch.get("observed", [])
            if observed != [claude.session_hash(s) for s,_ in matches][:len(observed)]:
                uncertain("identity_changed")
            batch["sessions"] = [session for session, _ in matches]
            used = {p.get("sessionHash") for p in state["projects"].values()}
            for k, (value, reader) in zip(ids, matches):
                sid = claude.session_hash(value)
                if sid in used:
                    uncertain("session_crossed")
                state["projects"][k].update(sessionHash=sid, reader=reader)
        save()
    if "sessionHash" not in project:
        uncertain("project_unbound")
    return dict(status="ok", reason="archived" if project.get("archived") else "project_bound",
                requestId=key, sha256=project["sha256"], sessionHash=project["sessionHash"],
                reader=label(project["reader"]))


def unique(items):
    result = dict(items)
    if len(result) != len(items):
        failed("invalid_request")
    return result


def command(args):
    """One local JSON exchange. Never print browser content, addresses or operator names."""
    info = dict(scope=SCOPE, machineEligible=False, releaseConfirmed=False)
    try:
        data = sys.stdin.buffer.read(MAX_REQUEST + 1)
        if len(data) > MAX_REQUEST:
            failed("invalid_request")
        try:
            q = json.loads(data, object_pairs_hook=unique)
        except (ValueError, RecursionError):
            failed("invalid_request")
        validate(q)
        cfg = config.load()
        root = cfg.stateDir / "session-projects"
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if root.is_symlink() or root.stat().st_mode & 0o077 or root.stat().st_uid != os.getuid():
            blocked("config_insecure")
        path = root / "index.json"
        with journal.browser_slot(root):
            if path.is_symlink() or path.with_suffix(".tmp").is_symlink():
                blocked("config_insecure")
            state = {"projects": {}}
            if path.exists():
                stored = json.loads(path.read_bytes(), object_pairs_hook=unique)
                state = stored["state"]
                if stored["digest"] != journal.digest(state) or type(state["projects"]) is not dict:
                    uncertain("journal_corrupt")

            def save():
                journal._write(path, dict(state=state, digest=journal.digest(state)))

            return dict(info, **transition(cfg, q, state, save))
    except Stop as stop:
        return dict(info, status=stop.status, reason=stop.reason)
    except Exception:
        return dict(info, status="uncertain", reason="project_unconfirmed")
