"""Send one recorded request from the web page of the approved account. The launcher supplies no emitter, so it cannot click.

    check  {request, target, repository, tab}             compare branch and page, and leave the draft written
    send   {request, target, repository, tab, approval}   the same, then take the only send, click and tie the session

Limits: the one synthetic program below, one open request at a time, and `approval`, the digest of that recorded plan,
given for each send. The approval records a decision. It does not prove who took it. The tab belongs to the caller, is
named by its Ardia ID, long or short, and is already at claude.ai/code in the right account. Nothing here changes account or model.
"""
import json
import os
import re
import subprocess
import sys

from . import config, journal, session_evidence as evidence, session_projects as projects, session_requests as register
from .protocol import SHA256, Stop, blocked, failed, uncertain

SCOPE = "session-send-v1"
COMMAND = "python3 -IB bound.py"
OUTPUT = "FLEET_RESULT 515983 94cec458c87edcb7756f9c5d950031ea6a8a9ab3ea478657d03cfd3829cd78bd"
PROMPT = "Fleet project {0}. Request {0}. Run exactly this command once and return its output line: " + COMMAND
MODEL, EFFORT = "claude-haiku-5-5", "low"
FIELDS = {"request": SHA256, "target": re.compile(r"[A-Za-z0-9][A-Za-z0-9._@+-]{0,79}"),
          "repository": re.compile(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}"), "tab": re.compile(r"tab-[a-z0-9-]{4,60}|t[1-9][0-9]{0,5}")}
PROBLEMS = ("tab_mismatch", "page_unexpected", "account_mismatch", "form_mismatch", "quota_unconfirmed", "quota_exhausted",
            "branch_not_listed", "branch_mismatch", "draft_mismatch", "conversation_open")

PAGE = r"""
class Problem extends Error {}
const home='https://claude.ai/code';
const nap=ms=>new Promise(done=>setTimeout(done,ms));
const need=(ok,why)=>{ if(!ok) throw new Problem(why); };
async function work() {
  const tabs=(await listTabs()).filter(t=>t.appTabId===input.tab || t.tabId===input.tab);
  need(tabs.length===1 && tabs[0].url===home,'tab_mismatch');
  const page=await attachTab(tabs[0].tabId);
  // One control per line: - role "name" [state, ref=e12]
  const controls=async()=>String(await page.snapshot({interactive:true})).split('\n').map(line=>
    line.match(/^\s*- (\w+) "((?:[^"\\]|\\.)*)".*\bref=(e\d+)\b/)).filter(Boolean).map(m=>({role:m[1],name:m[2],ref:m[3]}));
  const only=(rows,role,name,why)=>{
    const found=rows.filter(c=>c.role===role && (name instanceof RegExp ? name.test(c.name) : c.name===name));
    need(found.length===1,why); return found[0];
  };
  const click=async(role,name,why)=>{ await page.click('@'+only(await controls(),role,name,why).ref); await nap(1000); };
  const menuOpen=rows=>rows.some(c=>c.role.startsWith('menuitem'));
  async function close() {
    for(let i=0;i<4 && menuOpen(await controls());i++){ await page.keyboard.press('Escape'); await nap(500); }
    need(!menuOpen(await controls()),'page_unexpected');
  }
  async function branch() {
    await click('button',/^Runs on: /,'form_mismatch');
    const name=only(await controls(),'menuitem',/^Branch /,'form_mismatch').name.slice('Branch '.length);
    await close(); return name;
  }
  async function choose() {
    await click('button',/^Runs on: /,'form_mismatch');
    await click('menuitem',/^Branch /,'form_mismatch');
    let hit;
    for(let i=0;i<5 && !hit;i++){ hit=(await controls()).find(c=>c.role==='menuitemradio'&&c.name===input.branch); if(!hit)await nap(1000); }
    if(hit){ await page.click('@'+hit.ref); await nap(1000); }
    await close(); return !!hit;
  }
  const draft=()=>page.evaluate(()=>{
    const boxes=[...document.querySelectorAll('[contenteditable="true"]')].filter(e=>e.offsetWidth);
    return boxes.length===1 ? boxes[0].innerText.trim() : null;
  });
  async function form() {
    need(await page.url()===home,'page_unexpected');
    const rows=await controls();
    need(!rows.some(c=>/^You said: /.test(c.name)),'conversation_open');
    only(rows,'button','Repository: '+input.repository,'form_mismatch');
    only(rows,'button','Runs on: Cloud','form_mismatch');
    only(rows,'button','Model: '+input.model,'form_mismatch');
    const used=rows.map(c=>c.role==='button' && c.name.match(/^Usage: Weekly · all models: (\d{1,3})%/)).filter(Boolean);
    need(used.length===1,'quota_unconfirmed'); need(Number(used[0][1])<100,'quota_exhausted');
    return rows;
  }
  async function account() {
    await click('button',/ (Pro|Max|Ultra)$/,'account_mismatch');
    const texts=[...String(await page.snapshot({fold:true})).matchAll(/StaticText "([^"]*@[^"]*)"/g)].map(m=>m[1].toLowerCase());
    await page.keyboard.press('Escape'); await nap(500); await close();
    need(texts.length===1 && texts[0]===input.account,'account_mismatch');
  }
  await form(); await account();
  if(input.mode==='draft') {
    const before=await draft();
    need(before==='' || before===input.text,'draft_mismatch');
    if(await branch()!==input.branch && !await choose()) {
      // A new branch is only listed after a reload.
      await page.cdp('Page.reload',{}); await nap(7000); await form();
      need(await choose(),'branch_not_listed');
    }
    if(await draft()!==input.text) await page.getByRole('textbox',{name:'Prompt'}).fill(input.text);
    await nap(500);
  }
  need(await branch()===input.branch,'branch_mismatch');
  need(await draft()===input.text,'draft_mismatch');
  const send=only(await form(),'button','Send','form_mismatch');
  if(input.mode==='draft') return {ready:true};
  // From here on nothing is a refusal: the message may be on its way. An error only means that the answer is unknown.
  try { await page.click('@'+send.ref); } catch {}
  for(let i=0;i<30;i++) {
    try {
      const found=String(await page.url()).match(/^https:\/\/claude\.ai\/code\/(session_[A-Za-z0-9]{24})$/);
      if(found) return {session:found[1]};
    } catch {}
    await nap(1000);
  }
  return {session:null};
}
try { return await work(); } catch(error) { if(error instanceof Problem) return {problem:error.message}; throw error; }
"""


# The endpoint is internal to the page and is not documented. session_evidence refuses anything that it does not know.
COLLECT = r"""
const home='https://claude.ai/code';
const nap=ms=>new Promise(done=>setTimeout(done,ms));
const tabs=(await listTabs()).filter(t=>(t.appTabId===input.tab || t.tabId===input.tab) && (t.url===home || t.url?.startsWith(home+'/')));
if(tabs.length!==1) throw Error('tab');
const page=await attachTab(tabs[0].tabId);
await page.cdp('Network.enable',{});
await page.getByRole('link',{name:'New'}).first().click(); await nap(1500);
await page.click('a[href="/code/'+input.session+'"]');
let asked=[];
for(let i=0;i<12 && asked.length<3;i++) {
  await nap(1000);
  const seen=await page.cdpEvents({match:'Network.requestWillBeSent',limit:1000});
  asked=(Array.isArray(seen)?seen:seen.events||[]).map(e=>e.params||e).filter(row=>
    row.request?.method==='GET' && row.request.url.includes(input.session.slice('session_'.length)+'/events?'));
}
await nap(1500);
if(String(await page.url())!==home+'/'+input.session) throw Error('session');
const pages=[];
for(const row of asked) {
  let reply=null;
  try { reply=await page.cdp('Network.getResponseBody',{requestId:row.requestId}); } catch {}
  if(reply) pages.push(JSON.parse(reply.base64Encoded?atob(reply.body):reply.body).data||[]);
}
return pages;
"""


def branch(request):
    return "fleet-" + request[:20]


def approved_program(plan, outputs):
    """Only the laboratory program. The caller cannot widen it with a plan."""
    if (plan["command"], plan["model"], plan["effort"]) != (COMMAND, MODEL, EFFORT) or plan["output"] not in outputs \
            or plan["prompt"] != PROMPT.format(plan["request"]):
        blocked("program_not_approved")


def remote(repository, plan):
    """The branch on GitHub is the recorded commit now. The hosted checkout is only known afterwards."""
    ref = "refs/heads/" + branch(plan["request"])
    env = {name: os.environ[name] for name in ("PATH", "HOME", "USER", "TMPDIR") if name in os.environ}
    try:
        done = subprocess.run(["git", "ls-remote", "--exit-code", f"https://github.com/{repository}.git", ref], check=True,
                              env={**env, "GIT_TERMINAL_PROMPT": "0"}, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        uncertain("branch_unconfirmed")
    if done.stdout.decode(errors="replace").splitlines() != [plan["commit"] + "\t" + ref]:
        blocked("branch_changed")


def close(request):
    try:
        projects.call("--session", projects.label(request), "browse", "close")
    except Stop:
        pass  # The answer of the page matters more than this.


def script(request, source, *options):
    """Run one page program. Its Ardia session keeps a process and a connection open, and Ardia allows only a few."""
    try:
        return projects.call("--session", projects.label(request), "browse", "script", *options, source=source.encode())
    finally:
        close(request)


def browse(q, target, plan, mode):
    data = {"mode": mode, "tab": q["tab"], "account": target.operatorAccount.lower(), "model": target.model,
            "repository": q["repository"].split("/")[1], "branch": branch(plan["request"]), "text": plan["prompt"]}
    source = "const input=" + json.dumps(data) + ";\n" + PAGE
    reply = script(plan["request"], source, "--timeout", "70s")
    value = reply["data"]["value"] if reply.get("success") is True else None
    if type(value) is not dict:
        uncertain("observation_unconfirmed")
    if "problem" in value:
        blocked(value["problem"] if value["problem"] in PROBLEMS else "page_unexpected")
    return value


def events(q, session):
    """What the page itself loads about one session. It types nothing, and the caller settles it with the register."""
    source = "const input=" + json.dumps({"mode": "collect", "tab": q["tab"], "session": session}) + ";\n" + COLLECT
    reply = script(q["request"], source, "--timeout", "60s", "--max-output", "0")
    pages = reply["data"]["value"] if reply.get("success") is True else None
    if type(pages) is not list or not all(type(page) is list for page in pages):
        uncertain("observation_unconfirmed")
    return [event for page in pages for event in page]


def click(q, target, plan):
    """The only emitter. It is passed in by a caller that was allowed to send, never by the launcher."""
    return browse(q, target, plan, "send").get("session")


def others(root, request):
    """A request that was taken and has no conclusion holds the next one, so that a doubt is looked at first."""
    for folder in root.iterdir():
        if folder.is_dir() and folder.name != request:
            found = register.stages(folder)
            if found["claim"] is not None and found["evidence"] is None:
                blocked("request_open")


def step(cfg, root, q, emitter, outputs=(OUTPUT,)):
    """`outputs` is for code that builds its own plans, such as a check. The command below never passes it."""
    folder = root / q["request"]
    if not os.path.lexists(folder / "plan"):
        failed("not_found")
    found = register.stages(folder)
    plan = found["plan"]
    if found["claim"] is not None:
        uncertain("send_attempted")
    approved_program(plan, outputs)
    target, _ = projects.identity(cfg, q["target"])
    if q["action"] == "send":
        if q["approval"] != journal.digest(plan):
            blocked("approval_mismatch")
        if emitter is None:
            blocked("provider_turn_unconfirmed")
    others(root, q["request"])
    remote(q["repository"], plan)
    if browse(q, target, plan, "draft") != {"ready": True}:
        uncertain("observation_unconfirmed")
    if q["action"] == "check":
        return {"reason": "draft_ready", "approval": journal.digest(plan)}
    register.step(root, {"action": "claim", "request": q["request"]})
    # Any failure below leaves the claim spent. The draft check inside the page can still refuse before the click,
    # and that is not told apart here: the operator looks at the page.
    try:
        session = emitter(q, target, plan)
    except Exception:
        uncertain("send_unconfirmed")
    if type(session) is not str or not projects.SESSION.fullmatch(session):
        uncertain("send_unconfirmed")
    register.step(root, {"action": "bind", "request": q["request"], "session": session.replace("session_", "cse_", 1)})
    return {"reason": "sent", "sessionSha256": evidence.digest(session.replace("session_", "cse_", 1))}


def validate(q):
    if type(q) is not dict or q.get("action") not in ("check", "send") or type(q.get("version")) is not int \
            or q["version"] != 1:
        failed("invalid_request")
    fields = {**FIELDS, **({"approval": SHA256} if q["action"] == "send" else {})}
    if set(q) != {"version", "action", *fields} or any(type(q[name]) is not str or not form.fullmatch(q[name])
                                                       for name, form in fields.items()):
        failed("invalid_request")


def command(args, *, emitter=None):
    """One JSON exchange. It prints codes and digests, never the page, the account or the session."""
    info = {"scope": SCOPE}
    try:
        q = evidence.receive(sys.stdin.buffer)
        validate(q)
        cfg = config.load()
        with register.opened(cfg) as root:
            return {**info, "status": "ok", **step(cfg, root, q, emitter)}
    except Stop as stop:
        return {**info, "status": stop.status, "reason": stop.reason}
    except Exception:
        return {**info, "status": "uncertain", "reason": "send_unconfirmed"}
