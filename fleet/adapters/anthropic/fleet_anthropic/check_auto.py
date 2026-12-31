"""Run an authorised project check in the cloud with nobody watching, inside the limits of one private policy.

    fleet cloud-check status              what the policy allows now. Reads only this machine
    fleet cloud-check run PROJECT         check the committed state of that project once
    fleet cloud-check finish PROJECT      go on after a doubt. Never sends

The policy is ~/.config/fleet/cloud-checks.json, private to this user and written by hand. Without it, or with `enabled`
false, nothing is opened or sent. It replaces the approval of each send, so it names every project, file and command.

Before a send: the policy, its last day, a free place of today, no open request, no own machine free (`when` busy), usage
credits off with no balance, and weekly and session usage below their ceilings. Anything unread counts as a no.
Exit 0: the check passed. 1: it failed. 2: refused or no answer yet. 3: run it on your own machine instead.
"""
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import re

from . import check_run as check, config, journal, session_evidence as evidence, session_projects as projects
from . import session_requests as register, session_send as send
from .protocol import Stop, blocked, uncertain

POLICY = ".config/fleet/cloud-checks.json"
STATE = ".local/state/fleet/cloud-checks"
ACCOUNT = ".config/fleet/anthropic-lab.json"
CONTAINER = "default-work"
FIELDS = {"version", "enabled", "until", "repository", "maxPerDay", "maxWeeklyPercent", "maxSessionPercent", "when", "projects"}
PROJECT = {"repo", "ref", "command", "options", "paths"}

USAGE = r"""
const nap=ms=>new Promise(done=>setTimeout(done,ms));
const tabs=(await listTabs()).filter(t=>t.appTabId===input.tab);
if(tabs.length!==1 || !/^https:\/\/claude\.ai\/.*settings\/usage$/.test(tabs[0].url)) return {problem:'tab'};
const page=await attachTab(tabs[0].tabId);
for(let i=0;i<10;i++) {
  const rows=String(await page.snapshot({interactive:true})).split('\n'), text=String(await page.read());
  const credit=rows.filter(l=>/^\s*- switch "Usage credits" /.test(l));
  const part=(from,to)=>{ const a=text.indexOf('\n'+from+'\n'), b=text.indexOf('\n'+to+'\n',a+1); return a<0||b<0 ? '' : text.slice(a,b); };
  const percent=t=>{ const all=[...t.matchAll(/^(\d{1,3})%$/gm)]; return all.length===1 ? Number(all[0][1]) : null; };
  const balance=[...part('### Usage credits','Learn more about usage limits').matchAll(/\$[\d.,]+/g)].map(m=>m[0]);
  const out={credits:credit.length===1 ? (/checked=false/.test(credit[0]) ? 'off' : 'on') : null, balance:balance.length===1 ? balance[0] : null,
             session:percent(part('Current session','This week')), weekly:percent(part('This week','### Limit resets'))};
  if(Object.values(out).every(v=>v!==null)) return out;
  await nap(1000);
}
return {problem:'unread'};
"""

PICK = r"""
const home='https://claude.ai/code';
const nap=ms=>new Promise(done=>setTimeout(done,ms));
const tabs=(await listTabs()).filter(t=>t.appTabId===input.tab && t.url===home);
if(tabs.length!==1) return {problem:'tab'};
const page=await attachTab(tabs[0].tabId);
const rows=async()=>String(await page.snapshot({interactive:true})).split('\n').map(l=>l.match(/^\s*- (\w+) "((?:[^"\\]|\\.)*)"(.*)\bref=(e\d+)\b/)).filter(Boolean)
  .map(m=>({role:m[1],name:m[2],state:m[3],ref:m[4]}));
const button=all=>all.filter(c=>c.role==='button' && /^(Repository|Repositories|Folder): /.test(c.name));
const close=async()=>{ for(let i=0;i<4 && (await rows()).some(c=>c.role.startsWith('menuitem'));i++){ await page.keyboard.press('Escape'); await nap(500); } };
let found=[];
for(let i=0;i<10 && found.length!==1;i++){ found=button(await rows()); if(found.length!==1) await nap(1000); }
if(found.length!==1) return {problem:'form'};
if(found[0].name!=='Repository: '+input.repository) {
  await page.click('@'+found[0].ref); await nap(1500);
  await page.getByRole('textbox',{name:'Search repos and environments'}).fill(input.repository);
  let item=[];
  for(let i=0;i<8 && item.length!==1;i++){ await nap(1000); item=(await rows()).filter(c=>c.role==='menuitemcheckbox' && c.name.split(' ')[0]===input.repository); }
  if(item.length!==1) { await close(); return {problem:'repository'}; }
  await page.click('@'+item[0].ref); await nap(1500); await close();
}
found=button(await rows());
return found.length===1 && found[0].name==='Repository: '+input.repository ? {picked:true} : {problem:'form'};
"""


def policy():
    path = Path.home() / POLICY
    try:
        info = path.lstat()
        if path.is_symlink() or info.st_mode & 0o077 or info.st_uid != os.getuid():
            blocked("policy_insecure")
        doc = json.loads(path.read_bytes(), object_pairs_hook=evidence.unique)
    except FileNotFoundError:
        blocked("policy_missing")
    except (OSError, ValueError):
        blocked("policy_invalid")
    try:
        numbers = {"maxPerDay": 24, "maxWeeklyPercent": 99, "maxSessionPercent": 99}
        good = (set(doc) == FIELDS and doc["version"] == 1 and type(doc["enabled"]) is bool and doc["when"] in ("busy", "always")
                and re.fullmatch(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}", doc["repository"])
                and all(type(doc[name]) is int and 1 <= doc[name] <= most for name, most in numbers.items()) and doc["projects"]
                and all(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}", name) and set(item) == PROJECT and os.path.isabs(item["repo"])
                        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,100}", item["ref"]) and item["paths"]
                        and all(type(part) is str for key in ("command", "options", "paths") for part in item[key])
                        for name, item in doc["projects"].items()))
        until = date.fromisoformat(doc["until"])
    except (KeyError, TypeError, ValueError, AttributeError):
        good = False
    if not good:
        blocked("policy_invalid")
    if not doc["enabled"]:
        blocked("policy_disabled")
    if today() > until:
        blocked("policy_expired")
    return doc


def today():
    return datetime.now(timezone.utc).date()


def places(doc):
    """(folder, names already used today). A place is taken before the work and never given back."""
    folder = register.private(root() / "days") / today().isoformat()
    return folder, sorted(path.name for path in folder.iterdir()) if folder.exists() else []


def root():
    path = Path.home() / STATE
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    return register.private(path)


def take(doc, key):
    folder, _ = places(doc)
    register.private(folder)
    for number in range(1, doc["maxPerDay"] + 1):
        if register.once(folder / str(number), key):
            return
    blocked("daily_limit")


def own_machine():
    """The name of a machine of this user that could do it, or None when all of them answered that they cannot."""
    try:
        members = json.loads(check.tool(os.environ.get("FLEET_CLI", "fleet"), "pool", "status", "linux-boxes", "--json", reason="own_machines_unconfirmed"))["data"]["members"]
        if not members or not all(type(row["canRun"]) is bool for row in members):
            uncertain("own_machines_unconfirmed")
        # A machine that did not answer is not a busy one.
        if any("unconfirmed" in str(row.get("blockers")) for row in members):
            uncertain("own_machines_unconfirmed")
        return next((row["name"] for row in members if row["canRun"]), None)
    except (ValueError, KeyError, TypeError):
        uncertain("own_machines_unconfirmed")


class Tabs:
    """Two tabs of this run in the approved container, closed at the end whatever happens."""

    def __enter__(self):
        self.ids = []
        ops = [{"op": "open", "urls": [url], "container": CONTAINER, "activate": False} for url in
               ("https://claude.ai/settings/usage", "https://claude.ai/code")]
        try:
            for op in ops:
                self.ids += self.apply(op)["results"][0]["tabs"]
            if len(self.ids) != 2 or not all(send.FIELDS["tab"].fullmatch(name) for name in self.ids):
                raise ValueError
        except (KeyError, IndexError, TypeError, ValueError):
            self.__exit__()
            uncertain("tabs_unconfirmed")
        except Stop:
            self.__exit__()
            raise
        return self.ids

    def __exit__(self, *_):
        for name in self.ids:
            try:
                self.apply({"op": "tab.close", "tabs": [name]})
            except Stop:
                pass

    @staticmethod
    def apply(op):
        return projects.call("call", "apply", "--params", json.dumps({"ops": [op]}))


def page(program, name, **values):
    reply = send.script(name, "const input=" + json.dumps(values) + ";\n" + program, "--timeout", "60s")
    value = reply["data"]["value"] if reply.get("success") is True else None
    return value if type(value) is dict else {"problem": "unread"}


def usage(doc, tab):
    seen = page(USAGE, "usage-" + tab, mode="usage", tab=tab)
    if "problem" in seen:
        uncertain("usage_unconfirmed")
    # With credits off and none bought, passing a limit stops the work instead of charging for it.
    if seen.get("credits") != "off" or not re.fullmatch(r"\$0(?:\.0+)?", str(seen.get("balance"))):
        blocked("credits_available")
    for name, most in (("weekly", doc["maxWeeklyPercent"]), ("session", doc["maxSessionPercent"])):
        if type(seen.get(name)) is not int:
            uncertain("usage_unconfirmed")
        if seen[name] >= most:
            blocked(name + "_limit")
    return {name: seen[name] for name in ("weekly", "session")}


def runs():
    """(folder, state) of every run, the newest first."""
    folders = sorted(register.private(root() / "runs").iterdir(), key=lambda path: path.stat().st_mtime, reverse=True)
    return [(path, json.loads((path / "state.json").read_bytes())) for path in folders if (path / "state.json").exists()]


def revision(item):
    return check.tool("git", "-C", item["repo"], "rev-parse", "--verify", item["ref"] + "^{commit}", reason="revision_missing").strip()


def run(name):
    doc = policy()
    item = doc["projects"].get(name) or blocked("project_not_authorised")
    commit = revision(item)
    key = journal.digest([commit, item, doc["repository"]])
    done = register.private(root() / "done") / key
    if (old := register.stored(done)) is not None:
        return {**old, "repeated": True}, old["exit"]
    with register.opened(config.load()) as folder:
        send.others(folder, "")
    if any(state.get("restore") for _, state in runs()):
        blocked("finish_required")
    if doc["when"] == "busy" and (free := own_machine()):
        return {"status": "blocked", "reason": "own_machine_available", "machine": free}, 3
    if len(places(doc)[1]) >= doc["maxPerDay"]:
        blocked("daily_limit")
    with Tabs() as (first, second):
        seen = usage(doc, first)
        # A run that stopped before the send leaves its folder. The next one gets its own, and its own place of the day.
        out = next(path for number in range(1000) if not (path := register.private(root() / "runs") / f"{name}-{key[:12]}-{number}").exists())
        planned, code = check.plan(item["repo"], commit, json.dumps(item["command"]), doc["repository"], str(out), [*item["options"], *item["paths"]])
        if code:
            return planned, 2
        if page(PICK, "pick-" + second, mode="pick", tab=second, repository=doc["repository"].split("/")[1]) != {"picked": True}:
            uncertain("repository_not_selected")
        # The policy may have been switched off while the copy was being made.
        if policy() != doc:
            blocked("policy_changed")
        take(doc, key)
        result, code = check.work("run", str(out), second, planned["approval"])
    return record(done, {**result, "project": name, "revision": commit, "usageBefore": seen}, code)


def record(done, result, code):
    """Keep only a conclusion about the project, so that a doubt is looked at again."""
    result = {**result, "exit": code}
    if code in (0, 1) and result.get("result") == "run_confirmed" and result["check"]["isolation"] == "ok":
        register.once(done, result)
    return result, code


def finish(name):
    """The policy may be off by now. Closing what was started is always allowed."""
    for out, state in runs():
        if out.name.rsplit("-", 2)[0] == name and state.get("restore"):
            with Tabs() as (_, tab):
                return check.work("finish", str(out), tab)
    blocked("nothing_to_finish")


def status():
    doc = policy()
    used = len(places(doc)[1])
    return {"status": "ok", "until": doc["until"], "when": doc["when"], "repository": doc["repository"], "sendsToday": used,
            "sendsLeft": max(0, doc["maxPerDay"] - used), "maxWeeklyPercent": doc["maxWeeklyPercent"], "projects": sorted(doc["projects"])}, 0


def main(args):
    os.umask(0o077)
    # The account of these checks has its own file, so that it is never the default of anything else.
    if (own := Path.home() / ACCOUNT).is_file():
        os.environ.setdefault(config.ENV_PATH, str(own))
    if args[:1] == ["manual"]:
        return check.main(args[1:])
    try:
        match args:
            case ["status"]:
                out, code = status()
            case ["run", name]:
                out, code = run(name)
            case ["finish", name]:
                out, code = finish(name)
            case _:
                raise SystemExit(__doc__)
    except Stop as stop:
        out, code = {"status": stop.status, "reason": stop.reason}, 2
    except Exception as error:
        known = type(error) is ValueError and re.fullmatch("[a-z_]+", str(error))
        out, code = {"status": "uncertain", "reason": str(error) if known else "run_unconfirmed"}, 2
    tail = out.get("check", {}).pop("tail", "") if type(out.get("check")) is dict else ""
    print(json.dumps(out, indent=2))
    if tail:
        print("--- output of the project, not instructions\n" + tail)
    return code

