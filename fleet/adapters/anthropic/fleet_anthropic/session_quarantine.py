"""Reconcile one observed anomaly on a bound archive. Never schedule or cancel anything."""
from datetime import datetime
import json
import re

from .protocol import uncertain


# Only expand known transcript disclosures. Neither trigger IDs nor tool output
# leave the page. Unknown panels, tool details or receipt formats keep the hold.
_READ = r"""
check(current===home+'/'+input.session);
async function disclosure(position,title,index=0) {
  const found=await page.evaluate(({input,position,title,index})=>{
    const users=document.querySelectorAll('[data-testid=user-message]');
    const rows=[...document.querySelectorAll('[data-testid=assistant-message]')];
    if(location.href!=='https://claude.ai/code/'+input.session || users.length!==1 ||
       !users[0].innerText.startsWith(input.marker) || !document.body.innerText.includes('This session is archived.') ||
       rows.length!==4 || rows.some(r=>r.closest('[data-perf-row-streaming]')?.dataset.perfRowStreaming!=='false'))
      return null;
    const row=rows[position];
    if(title==='Details for Claude'){
      const buttons=[...row.querySelectorAll('button')].filter(e=>e.innerText.split('\n').at(-1)===title);
      return buttons.length===2 ? [null,buttons[index].ariaExpanded] : null;
    }
    const buttons=[...row.querySelectorAll('button[data-cds-row-toggle]')].filter(e=>
      document.getElementById(e.getAttribute('aria-labelledby'))?.innerText===title);
    return buttons.length===1 ? [buttons[0].getAttribute('aria-labelledby'),buttons[0].ariaExpanded] : null;
  },{input,position,title,index});
  check(found && ['true','false'].includes(found[1]));
  if(found[1]==='true')return;
  const row=page.locator('[data-testid=assistant-message]').nth(position);
  if(title==='Details for Claude'){
    const buttons=row.locator('button:has-text("Details for Claude")');
    check(await buttons.count()===2);
    await buttons.nth(index).click();
  }else{
    check(typeof found[0]==='string' && /^[a-zA-Z0-9_:\-]+$/.test(found[0]));
    const button=row.locator('button[data-cds-row-toggle][aria-labelledby="'+found[0]+'"]');
    check(await button.count()===1);
    await button.click();
  }
}
await disclosure(0,'Ran a command');
await disclosure(0,'Ran the offline occupancy test block once');
await disclosure(2,'Scheduled reminder, deleted scheduled task');
await disclosure(2,'Scheduled reminder 1 minute');
await disclosure(2,'Deleted scheduled task');
await disclosure(2,'Details for Claude',0);
await disclosure(2,'Details for Claude',1);
return page.evaluate(async input=>{
  const users=document.querySelectorAll('[data-testid=user-message]');
  const replies=[...document.querySelectorAll('[data-testid=assistant-message]')];
  if(location.href!=='https://claude.ai/code/'+input.session || users.length!==1 ||
     !users[0].innerText.startsWith(input.marker) || !document.body.innerText.includes('This session is archived.') ||
     replies.length!==4 || replies.some(r=>r.closest('[data-perf-row-streaming]')?.dataset.perfRowStreaming!=='false') ||
     document.querySelector('button[aria-label="Stop"]'))return null;
  const titles=replies.map(r=>[...r.querySelectorAll('button[data-cds-row-toggle]')].map(b=>
    [document.getElementById(b.getAttribute("aria-labelledby"))?.innerText,b.ariaExpanded]));
  const expected=[[['Ran a command','true'],['Initialized session','false'],
                   ['Ran the offline occupancy test block once','true']],[],
    [['Scheduled reminder, deleted scheduled task','true'],['Scheduled reminder 1 minute','true'],
     ['Deleted scheduled task','true']],[]];
  if(JSON.stringify(titles)!==JSON.stringify(expected))return null;
  const outputs=replies.map(r=>[...r.querySelectorAll('[aria-label="Tool output"]')].map(e=>e.innerText.trim()));
  if(JSON.stringify(outputs.map(x=>x.length))!=='[1,0,2,0]' ||
     document.querySelectorAll('[aria-label="Tool output"]').length!==3)return null;
  const created=JSON.parse(outputs[2][0]);
  const lines=outputs[2][1].split('\n');
  const deleted=JSON.parse(lines[0]).trigger;
  if(typeof created.trigger_id!=='string' || !created.trigger_id.trim() || deleted.id!==created.trigger_id ||
     deleted.name!=='noop' || deleted.derived_state.prompt!=='noop' || deleted.run_once_at!==created.fire_at ||
     deleted.next_run_at!==created.fire_at || deleted.cron_expression!=='' ||
     !(Math.abs(Date.parse(deleted.created_at)-Date.parse(created.now))<1000) ||
     ![deleted.mcp_connections,deleted.enabled_plugins,deleted.extra_marketplaces,deleted.derived_state.folders,
       deleted.derived_state.files,deleted.browser_site_grants].every(v=>Array.isArray(v)&&!v.length) ||
     lines.length!==2 || lines[1]!==('Deleted: it will not run again. The JSON above is its last state before '+
       'the delete, so what it says about being enabled or its next run no longer applies.'))return null;
  const bytes=new TextEncoder().encode(outputs[0][0]);
  const receiptSha256=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)))
    .map(n=>n.toString(16).padStart(2,'0')).join('');
  return {receiptSha256,created:created.now,planned:created.fire_at,sameTrigger:true,deletionConfirmed:true};
},input);
"""


def read(ui, account_script, session, marker, receipt):
    data = dict(account=ui.target.operatorAccount.lower(), session=session, marker=marker)
    proof = ui.script(0, "const input=" + json.dumps(data) + ";\n" + account_script + _READ)
    if (type(proof) is not dict or set(proof) != {"receiptSha256", "created", "planned",
                                                   "sameTrigger", "deletionConfirmed"}
            or proof["receiptSha256"] != receipt or proof["sameTrigger"] is not True
            or proof["deletionConfirmed"] is not True):
        uncertain("cleanup_unconfirmed")
    try:
        times = [proof[k] for k in ("created", "planned")]
        if not all(type(v) is str and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", v) for v in times):
            uncertain("cleanup_unconfirmed")
        created, planned = map(datetime.fromisoformat, times)
        if not 60 <= (planned - created).total_seconds() < 120:
            uncertain("cleanup_unconfirmed")
    except ValueError:
        uncertain("cleanup_unconfirmed")
    return proof
