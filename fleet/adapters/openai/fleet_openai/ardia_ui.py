"""Fixed programs for the active, privately owned Mac Usage session."""
from . import ardia_scripts as js

COMPOSER = r"""
const composer = async phase => page.evaluate(({phase,bound})=>{
  const visible = sel => [...document.querySelectorAll(sel)].filter(e=>e.offsetWidth);
  const one = sel => {
    const rows = visible(sel);
    if(rows.length!==1) throw Error('ambiguous');
    return rows[0];
  };
  if(location.href!=='https://chatgpt.com/' ||
     one('button[aria-label="Open profile menu"]').parentElement.innerText!==bound.profile ||
     one('button[aria-label^="Switch mode"]').ariaLabel!=='Switch mode, current mode: Codex' ||
     one('button[aria-label=Location]').innerText!==bound.environment ||
     one('button[aria-label="Change permissions"]').innerText!=='Ask for approval' ||
     !visible('button').some(e=>e.innerText.replace(/\s+/g,' ')===bound.model) ||
     visible('[aria-label=Stop]').length) throw Error('wrong composer');
  const box=one('[contenteditable=true]');
  const send=one('button[aria-label=Send]');
  const filled = phase==='filled' || phase==='filled-quota';
  if(box.ariaLabel!=='Do anything' || box.innerText.trim()!==(filled?bound.message:'') ||
     (send.disabled || send.getAttribute('aria-disabled')==='true')===filled)
    throw Error('draft changed');
  if(phase!=='quota' && phase!=='filled-quota') return true;
  const lines=document.body.innerText.split('\n').map(s=>s.trim());
  const sources=lines.filter(t=>t.startsWith('Usage source:'));
  const balances=lines.filter(t=>/^[+-]?[\d,.]+\s+credits?(?:\s+remaining)?$/i.test(t));
  const left=lines.filter(t=>t.endsWith('% left'));
  if(sources.length!==1 || sources[0]!=='Usage source: Your Pro plan' ||
     balances.length!==1 || balances[0]!=='0 credits' ||
     left.length!==1 || !/^(?:[1-9]\d?|100)% left$/.test(left[0]))
    throw Error('unconfirmed allowance');
  return parseInt(left[0],10);
},{phase,bound});
"""

OBSERVE = r"""
const observe = async () => page.evaluate(bound=>{
  const main=document.querySelector('main')?.innerText || '';
  const visible=sel=>[...document.querySelectorAll(sel)].filter(e=>e.offsetWidth);
  const buttons=visible('button');
  const profile=visible('button[aria-label="Open profile menu"]');
  if(!/^https:\/\/chatgpt\.com\/local\/[a-f0-9-]{36}$/.test(location.href) ||
     (bound.task && location.href!==bound.task) ||
     profile.length!==1 || profile[0].parentElement.innerText!==bound.profile ||
     !main.includes(bound.message) || main.includes('Cloud environment setup') ||
     !buttons.some(e=>e.innerText===bound.environment) ||
     !buttons.some(e=>e.innerText.replace(/\s+/g,' ')===bound.model))
    throw Error('unconfirmed task');
  const answers=main.split("ChatGPT said:");
  const answer=main.split("ChatGPT said:").at(-1).trim().split('\n')[0];
  return {task:location.href,nonce:bound.nonce,environment:bound.environment,model:bound.model,
          finished:buttons.some(e=>e.ariaLabel==='Copy') && !buttons.some(e=>e.ariaLabel==='Stop'),
          ready:answers.length===2 && answer==='Ready' && main.split(bound.message).length===2,
          desktop:buttons.some(e=>e.innerText==='Desktop'),
          control:main.includes("You have control"),
          videos:visible("video").length};
},bound);
const check = async state => page.evaluate(({state,bound})=>{
  const main=document.querySelector('main')?.innerText || '';
  const profile=[...document.querySelectorAll('button[aria-label="Open profile menu"]')].filter(e=>e.offsetWidth);
  const v=document.querySelector("video");
  const seen={desktop:!!v && document.querySelectorAll('video').length===1 && v.readyState>=2 &&
                      v.videoWidth===1364 && v.videoHeight===1024,
              control:main.includes("You have control"),focus:document.activeElement===v,
              task:location.href,branchMissing:main.includes("Branch unavailable")};
  if(location.href!==bound.task || !main.includes(bound.message) ||
     profile.length!==1 || profile[0].parentElement.innerText!==bound.profile ||
     document.querySelector('button[aria-label=Stop]') ||
     Object.keys(state).some(k=>state[k]!==seen[k])) throw Error('unconfirmed desktop');
  return seen;
},{state,bound});
const archivePosition = async menu => page.evaluate(({bound,menu})=>{
  const links=[...document.querySelectorAll("a[href]")].filter(e=>e.href===bound.task);
  if(location.href!==bound.task || links.length!==1) throw Error("ambiguous task");
  let row=links[0];
  while(row && !row.querySelector('button[aria-label="Chat actions"]')) row=row.parentElement;
  const actions=row?.querySelectorAll('button[aria-label="Chat actions"]');
  if(!row || row.querySelectorAll("a[href]").length!==1 || actions.length!==1)
    throw Error("ambiguous action");
  const button=actions[0];
  const open=button.getAttribute('data-state')==='open';
  if(menu && open) return null;
  let target=button;
  if(!menu) {
    const popup=document.getElementById(button.getAttribute('aria-controls'));
    if(!open || popup?.role!=='menu') throw Error('unconfirmed menu');
    const items=[...popup.querySelectorAll('[role=menuitem]')].filter(e=>
      e.offsetWidth && e.innerText.split('\n')[0]==='Archive' && e.ariaDisabled!=='true');
    if(items.length!==1) throw Error('ambiguous archive');
    target=items[0];
  }
  const r=target.getBoundingClientRect(), x=r.x+r.width/2, y=r.y+r.height/2;
  if(!target.contains(document.elementFromPoint(x,y))) throw Error('obstructed');
  return [x,y];
},{bound,menu});
"""

DESKTOP = r"""
const click = async name => {
  const button = page.getByRole("button",{name,exact:true});
  const visible = [];
  for (const candidate of await button.all())
    if (await candidate.isVisible()) visible.push(candidate);
  if (visible.length !== 1) throw Error("ambiguous control");
  await visible[0].click();
};
const desktop = async (launch = true) => {
  await check({desktop:true, control:true});
  const position = await page.evaluate(() => {
    const v = document.querySelector("video"), r = v.getBoundingClientRect();
    const c = document.createElement("canvas");
    c.width = v.videoWidth; c.height = v.videoHeight;
    const ctx = c.getContext("2d"); ctx.drawImage(v, 0, 0);
    const pixels = ctx.getImageData(0,0,c.width,c.height).data;
    const red = (x,y) => pixels[4*(x+y*c.width)];
    // The >_ icon on the empty laboratory desktop. Refuse an open window.
    for (let x=96; x<1250; x+=48) for (let y=96; y<920; y+=48)
      if (red(x,y)<65) throw Error("desktop occupied");
    for (const [x,y] of [[671,974],[675,978],[677,980],[672,986],[686,984],[692,984]])
      if (red(x,y)<200) throw Error("terminal icon absent");
    if (red(668,981)>180 || red(688,973)>180 || Math.abs(r.width/r.height-1364/1024)>.002)
      throw Error("unknown geometry");
    const x=r.left+682*r.width/1364, y=r.top+980*r.height/1024;
    if(document.elementFromPoint(x,y)!==v) throw Error("video obstructed");
    return [x,y];
  });
  await check({desktop:true, control:true});
  if (launch) await page.mouse.click(...position);
};

"""

SELECTION = r"""
const billing = async () => {
  await initial();
  await page.goto(home+'settings/usage');
  await page.waitForFunction(()=>{
    const toggles=[...document.querySelectorAll('[aria-label="Set up auto-reload"][role=switch]')].filter(e=>e.offsetWidth);
    return location.origin==='https://chatgpt.com' && location.pathname==='/settings/usage' && toggles.length===1 &&
      toggles[0].ariaChecked==='false' && document.body.innerText.split('\n').includes('0 credits remaining');
  },null,{timeout:10000});
  await page.goto(home);
  await initial();
};
const prepare = async () => {
  await billing();
  await page.click('button[aria-label^="Switch mode"]');
  await page.locator('[role=menuitem]:has-text("Build, debug, and ship")').click();
  await page.waitForSelector(loc);
  await page.waitForFunction(()=>document.querySelector('button[aria-label=Location]')?.innerText==='Default environment' &&
    document.querySelector('button[aria-label="Change permissions"]')?.innerText==='Ask for approval' &&
    [...document.querySelectorAll('button')].some(e=>e.offsetWidth && e.innerText.replace(/\s+/g,' ')==='GPT-6.3 Astra Medium'),
    null,{timeout:6000});
  await base();
  await selectEnvironment(false);
  await chooseModel(false);
  await composer('empty');
  await page.click('button[aria-label=Usage]');
  await page.waitForFunction(()=>document.body.innerText.includes('Usage source: Your Pro plan'));
  return await composer('quota');
};
"""


# Only explicit IDs in visible, first-party account and environment controls
# qualify. No browser storage, cookies, internal state or guessed identifiers.
REVIEW = r"""
const home = 'https://chatgpt.com/';
await page.waitForSelector('button[aria-label="Open profile menu"]');
const profile=await page.evaluate(()=>{
  const rows=[...document.querySelectorAll('button[aria-label="Open profile menu"]')].filter(e=>e.offsetWidth);
  if(location.href!=='https://chatgpt.com/' || rows.length!==1 ||
     !/^[A-Za-z ]{3,64}\nPro$/.test(rows[0].parentElement.innerText)) throw Error('profile');
  return rows[0].parentElement.innerText;
});
await page.goto(home+'settings/usage');
const accountId=await page.evaluate(()=>{
  if(location.origin+location.pathname!=='https://chatgpt.com/settings/usage') throw Error('account');
  const ids=document.body.innerText.split('\n').filter(t=>/^Account ID: [A-Za-z0-9_-]{8,128}$/.test(t));
  if(ids.length!==1) return null;
  return ids[0].slice('Account ID: '.length);
});
if(!accountId) return null;
await page.goto(home+'settings/codex-cloud');
const operator=profile.split('\n')[0];
if((await page.url()).split(/[?#]/)[0]!=='https://chatgpt.com/settings/codex-cloud')throw Error('origin');
const only=async el=>{if(await el.count()!==1)throw Error('ambiguous');return el};
await page.waitForSelector('button[aria-label="Actions for Fleet RC97 T3 Lab"]');
await page.waitForSelector('button[aria-label="Profile for '+operator+'"]');
const form='form[aria-label="Environment configuration"]';
if(!await page.locator(form).count()){
  await (await only(page.locator('button[aria-label="Actions for Fleet RC97 T3 Lab"]'))).click();
  await (await only(page.getByRole('menuitem',{name:'Edit',exact:true}))).click();
  await page.waitForSelector(form);
}
const advanced=await only(page.getByRole('button',{name:'Advanced',exact:true}));
if(await advanced.getAttribute('aria-expanded')==='false')await advanced.click();
const projectId=await page.evaluate(form=>{
  const forms=document.querySelectorAll(form);
  if(forms.length!==1||location.origin+location.pathname!=='https://chatgpt.com/settings/codex-cloud')throw Error('form');
  const f=forms[0], lines=f.innerText.split('\n'), switches=[...f.querySelectorAll('[role=switch]')];
  const required=['Fleet RC97 T3 Lab','/codex-cloud-lifetime-lab','Only me','Advanced','OIDC','VPN',
                  'No HTTP secrets added','No environment variables added','No additional domains'];
  const settings={'Allow unrestricted internet access':'false','Limit Git access to selected repositories':'true','SSH access':'false'};
  const remove=[...f.querySelectorAll('button')].filter(e=>e.ariaLabel?.startsWith('Remove '));
  const owner=lines[lines.indexOf('/codex-cloud-lifetime-lab')-1];
  if(!required.every(v=>lines.filter(l=>l===v).length===1) ||
    !/^[A-Za-z0-9-]{1,39}$/.test(owner) || remove.length!==1 ||
    remove[0].ariaLabel!=='Remove '+owner+'/codex-cloud-lifetime-lab' ||
    !Object.entries(settings).every(([k,v])=>switches.filter(b=>b.ariaLabel===k).length===1 &&
       switches.find(b=>b.ariaLabel===k).ariaChecked===v)) throw Error('unexpected lab');
  const ids=lines.filter(t=>/^Environment ID: asenvcfg_[A-Za-z0-9_-]{8,119}$/.test(t));
  if(ids.length!==1) return null;
  return ids[0].slice('Environment ID: '.length);
},form);
if(!projectId) return null;
return {profile,accountId,projectId};
"""

# Require a visible price for every selectable model and every token class.
PRICES = r"""
await page.goto('https://learn.chatgpt.com/docs/pricing');
await page.waitForSelector('table');
const prices=await page.evaluate(()=>{
  if(location.href!=='https://learn.chatgpt.com/docs/pricing')throw Error('price source');
  const visible=e=>e.offsetWidth && e.offsetHeight;
  const rows=table=>[...table.rows].filter(row=>visible(row) && row.parentElement.tagName!=='TFOOT')
    .map(row=>[...row.cells].map(cell=>visible(cell)?cell.innerText.trim().replace(/\s+/g,' '):''));
  const header=['credits per 1m tokens','input tokens','cached input tokens','output tokens'];
  const matches=[...document.querySelectorAll('table')].filter(visible).map(rows)
    .filter(table=>table.length && table[0].length===4 && header.every((s,i)=>s===table[0][i].toLowerCase()));
  if(matches.length!==1)throw Error('price table');
  const amount=s=>{
    const token=/^((?:0|[1-9]\d{0,5}|[1-9]\d{0,2},\d{3})(?:\.\d{1,8})?) credits$/.exec(s);
    if(!token)throw Error('price units');
    return token[1].replace(',','');
  };
  return matches[0].slice(1).map(row=>{
    if(row.length!==4)throw Error('price columns');
    return [row[0],...row.slice(1).map(amount)];
  });
});
await page.goto('https://chatgpt.com/');
return prices;
"""
PREPARE = COMPOSER + js.SELECTORS + SELECTION + "\nreturn await prepare();"
ALLOWANCE = COMPOSER + "\nreturn await composer('quota');"
# At most one normal browser-program budget for both actions together.
# The desktop clock also covers time asleep between the two CLI calls.
DECISION_SECONDS = 45
DECISION = COMPOSER + r"""
const fresh = () => {
  const age = Date.now() - data.observedMs;
  const left = %d - age;
  if(!Number.isSafeInteger(data.observedMs) || age < 0 || left <= 0) throw Error('price stale');
  return left;
};
fresh();
""" % (DECISION_SECONDS * 1000)
DRAFT = DECISION + r"""
const left=await composer('quota');
if(!Number.isInteger(left) || left<1 || left>100) throw Error('quota');
await page.keyboard.press('Escape');
await composer('empty');
await page.getByRole('textbox',{name:'Do anything',exact:true}).fill(bound.message,{timeout:fresh()});
return await composer('filled');
"""
IDENTIFY = OBSERVE + r"""
await page.waitForFunction(()=>/^[/]local[/][a-f0-9-]{36}$/.test(location.pathname),null,{timeout:30000});
return await observe();
"""
SEND = DECISION + r"""
await composer('filled');
await page.click('button[aria-label=Usage]');
await page.waitForFunction(()=>document.body.innerText.includes('Usage source: Your Pro plan'),null,{timeout:6000});
await composer('filled-quota');
await page.keyboard.press('Escape');
await composer('filled');
await page.getByRole('button',{name:'Send',exact:true}).click({timeout:fresh()});
""" + IDENTIFY
WAIT = OBSERVE + r"""
// An expired pause proves nothing. The reading below checks the whole identity, even while the turn runs.
try { await page.waitForFunction(()=> {
  const buttons=[...document.querySelectorAll('button')].filter(e=>e.offsetWidth);
  return buttons.some(e=>e.ariaLabel==='Copy') && !buttons.some(e=>e.ariaLabel==='Stop')
    && buttons.some(e=>e.innerText==='Desktop');
},null,{timeout:45000}); } catch (_) {}
return await observe();
"""
ATTACH = OBSERVE + DESKTOP + r"""
const row=await observe();
if(!row.finished || !row.ready || !row.desktop || row.control || row.videos) throw Error('busy');
await click('Desktop');
await check({control:false});
await page.waitForFunction(()=>{
  const v=document.querySelector('video');
  return v && v.readyState>=2 && v.videoWidth===1364 && v.videoHeight===1024 &&
    [...document.querySelectorAll('button')].some(e=>e.offsetWidth &&
      (e.innerText==='Take over'||e.ariaLabel==='Take over'));
},null,{timeout:120000});
await check({desktop:true,control:false});
await click('Take over');
await page.getByText('You have control',{exact:true}).waitFor({timeout:10000});
await desktop();
await check({desktop:true,control:true,focus:true});
return true;
"""
KEYS = r"""
const type = async line=>{
  for(const c of line) {
    const key=/[A-Z]/.test(c) && c.toLowerCase();
    if(key) await page.keyboard.press("Shift+"+key);
    else await page.keyboard.press(c===' '?'Space':c);
  }
  await check({desktop:true,control:true,focus:true});
  await page.keyboard.press('Enter');
};
"""
LOADER = js.LIVE + js.PROMPT + KEYS + r"""
await terminal('empty');
await type(data.command);
return true;
"""
SUBMIT = js.LIVE + js.PROMPT + r"""
await terminal('python');
for(const line of data.lines) {
  for(let n=0;n<line.length;n+=720) {
    await check({desktop:true,control:true,focus:true});
    await page.keyboard.type(line.slice(n,n+720));
  }
  await check({desktop:true,control:true,focus:true});
  await page.keyboard.press('Enter');
}
return true;
"""
EXIT = js.LIVE + KEYS + "\nawait type('exit'); return true;"
CLOSE = OBSERVE + DESKTOP + r"""
await page.waitForFunction(()=>!document.querySelector('[aria-label=Stop]'),null,{timeout:3000});
await desktop(false);
await click('Return control');
await page.getByText('Codex has control',{exact:true}).waitFor({timeout:10000});
await check({desktop:true,control:false});
await click('Close panel');
return await observe();
"""
ARCHIVE = OBSERVE + r"""
const row=await observe();
if(!row.finished || !row.ready || row.control || row.videos) throw Error('busy');
const xy=await page.evaluate(task=>{
  const rows=[...document.querySelectorAll('a[href]')].filter(e=>e.href===task);
  if(location.href!==task || rows.length!==1) throw Error();
  const r=rows[0].getBoundingClientRect();
  if(!r.width || !r.height) throw Error();
  return [r.x+r.width/2,r.y+r.height/2];
},bound.task);
await page.mouse.move(...xy);
const point=await archivePosition(true);
if(!point) throw Error('already open');
await page.mouse.click(...point);
if(JSON.stringify(await observe())!==JSON.stringify(row)) throw Error('task changed');
await page.mouse.click(...await archivePosition(false));
return true;
"""
HISTORY = r"""
await page.goto(bound.task);
await page.getByRole("button",{name:"Unarchive and open",exact:true}).waitFor({timeout:15000});
return await page.evaluate(b=>{
  const visible=s=>[...document.querySelectorAll(s)].filter(e=>e.offsetWidth);
  const ts=visible('button').filter(e=>e.innerText==='Unarchive and open');
  const profile=visible('button[aria-label="Open profile menu"]');
  return location.href===b.task && ts.length===1 && profile.length===1 &&
    profile[0].parentElement.innerText===b.profile &&
    ![...document.querySelectorAll('a[href]')].some(e=>e.href===b.task) &&
    document.body.innerText.includes('This chat is archived') && !visible('video,button[aria-label=Stop]').length;
},bound);
"""


RESET_UNUSED = r"""
if(await page.evaluate(()=>location.href==='https://chatgpt.com/' &&
    document.body.innerText.includes('Usage source: Your Pro plan'))) await page.keyboard.press('Escape');
""" + js.RESET
