"""Replay the exact two fixed programs without a browser, account or network."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fleet_openai import ardia_local as local, ardia_ui as ui, protocol


PAGE = r"""
const input=JSON.parse(require('fs').readFileSync(0,'utf8'));
const program=Object.getPrototypeOf(async()=>{}).constructor;
const draft=new program('page','bound','data',input.draft);
const send=new program('page','bound','data',input.send);
const bound={profile:'Test User\nPro',message:'lab',model:'GPT-6 Luna Light',environment:'lab project',nonce:'test'};
const home='https://chatgpt.com/';
const quota='Usage source: Your Pro plan\n0 credits\nBuy credits\n62% left';
async function run(item) {
  let ms=100000;
  Date.now=()=>ms;
  const data={observedMs:ms};
  const trace=[], timeouts=[];
  const show=innerText=>({innerText,offsetWidth:100});
  const box={...show(''),ariaLabel:'Do anything'};
  const button={...show('Send'),disabled:true,getAttribute:()=>null};
  const model=show(bound.model);
  const elements={
    'button[aria-label="Open profile menu"]':{...show('user'),parentElement:show(bound.profile)},
    'button[aria-label^="Switch mode"]':{...show('mode'),ariaLabel:'Switch mode, current mode: Codex'},
    'button[aria-label=Location]':show(bound.environment),
    'button[aria-label="Change permissions"]':show('Ask for approval'),
    '[contenteditable=true]':box, 'button[aria-label=Send]':button
  };
  globalThis.location=new URL(home);
  globalThis.document={
    body:show(item.draftQuota??quota),
    querySelectorAll:s=>s==='button'?[model,elements['button[aria-label=Location]']]:elements[s]?[elements[s]]:[],
    querySelector:s=>s==='main'?show(bound.message+'\nChatGPT said:\nReady'):null
  };
  const page={
    evaluate:async(fn,params)=>fn(params),
    waitForFunction:async(fn)=>{if(!fn())throw Error('not ready');},
    click:async selector=>{
      if(selector!=='button[aria-label=Usage]'||!box.innerText)throw Error('wrong control');
      trace.push('quota');
      document.body=show(item.sendQuota??quota.replace('62%','61%'));
    },
    keyboard:{press:async key=>{
      if(key!=='Escape')throw Error('key');
      document.body=show('');
      if(box.innerText){
        ms+=item.sendCost??0;
        if(item.changedModel)model.innerText='Other model';
        if(item.changedDraft)box.innerText='other';
      } else ms+=item.draftCost??0;
    }},
    getByRole:(role,params)=>({
      fill:async(text,opts)=>{
        if(role!=='textbox'||params.name!=='Do anything'||!params.exact||text!==bound.message)
          throw Error('bad draft');
        trace.push('draft'); timeouts.push(opts.timeout);
        box.innerText=text; button.disabled=false;
      },
      click:async opts=>{
        if(role!=='button'||params.name!=='Send'||!params.exact||document.body.innerText)throw Error('wrong action');
        trace.push('send'); timeouts.push(opts.timeout);
        globalThis.location=new URL(home+'local/'+'a'.repeat(36));
      }
    })
  };
  try {
    await draft(page,bound,data);
    ms+=item.between??0;
    await send(page,bound,data);
    return {trace,timeouts,ok:true};
  } catch(e) {return {trace,timeouts,error:e.message};}
}
(async()=>{
  const results=[];
  for(const item of input.cases)results.push(await run(item));
  process.stdout.write(JSON.stringify(results));
})().catch(()=>process.exit(1));
"""


def replay(*cases):
    reply = subprocess.run(["node", "-e", PAGE], input=json.dumps(dict(draft=ui.DRAFT, send=ui.SEND, cases=cases)),
                           capture_output=True, timeout=10, check=True, text=True)
    return json.loads(reply.stdout)


@unittest.skipUnless(shutil.which("node"), "node unavailable")
class Composer(unittest.TestCase):
    def test_quota_can_fall_while_still_included(self):
        batch = replay(dict(draftCost=1200, between=800, sendCost=1100), dict(between=44999))
        self.assertEqual(batch, [dict(trace=["draft", "quota", "send"], timeouts=t, ok=True)
                                 for t in ([43800, 41900], [45000, 1])])

    def test_expiry_and_clock_steps_prevent_effects(self):
        rows = replay(dict(draftCost=45000), dict(between=45000), dict(between=-1),
                      dict(between=44000, sendCost=1000), dict(sendCost=-1))
        self.assertEqual([r["trace"] for r in rows], [[], ["draft"], ["draft"], ["draft", "quota"], ["draft", "quota"]])
        self.assertEqual({r["error"] for r in rows}, {"price stale"})

    def test_quota_must_be_unambiguous_at_draft_and_send(self):
        base = "Usage source: Your Pro plan\n0 credits\n1% left"
        bad = ["", base.replace("1%", "0%"), base.replace("1%", "101%"), base.replace("1%", "x%"),
               base.replace("1%", "01%"), base.replace("0 credits", "5 credits"), base.replace("Pro", "Other"),
               base + "\n2% left", base + "\n1 credit", base + "\n1,200 credits", base + "\n0 credits",
               base + "\nUsage source: Another plan", base + "\n2 credits remaining"]
        for phase in ("draftQuota", "sendQuota"):
            for value, row in zip(bad, replay(*[{phase: s} for s in bad]), strict=True):
                with self.subTest(phase=phase, value=value):
                    self.assertIn("error", row)
                    self.assertEqual(row["trace"], [] if phase == "draftQuota" else ["draft", "quota"])

    def test_changed_selection_or_text_never_clicks(self):
        for result in replay(dict(changedModel=True), dict(changedDraft=True)):
            self.assertEqual(result["trace"], ["draft", "quota"])
            self.assertIn("error", result)


class Decision(unittest.TestCase):
    def setUp(self):
        self.owner = object.__new__(local.LocalOwner)
        self.owner.rec = dict(requestId="request", nonce="nonce", phase="sending")
        self.owner.decision = dict(self.owner.rec, observed=100, observedMs=101000)

    def test_once_only(self):
        with patch.object(local.time, "monotonic", return_value=144.9):
            self.assertEqual(self.owner.consume("sending")["observedMs"], 101000)
            with self.assertRaises(protocol.Outcome):
                self.owner.consume("sending")

    def test_no_reuse_across_requests_or_phases(self):
        for key in ("nonce", "requestId", "phase"):
            with self.subTest(field=key):
                self.owner.decision = dict(self.owner.rec, observed=100, observedMs=101000)
                self.owner.decision[key] = "changed"
                with patch.object(local.time, "monotonic", return_value=101), self.assertRaises(protocol.Outcome):
                    self.owner.consume("sending")
                self.assertIsNone(self.owner.decision)

    def test_clock_regression_and_expiry(self):
        for clock in (99, 145):
            self.owner.decision = dict(self.owner.rec, observed=100, observedMs=101000)
            with patch.object(local.time, "monotonic", return_value=clock), self.assertRaises(protocol.Outcome) as error:
                self.owner.consume("sending")
            self.assertEqual(error.exception.reason, "price_stale")
            self.assertIsNone(self.owner.decision)
