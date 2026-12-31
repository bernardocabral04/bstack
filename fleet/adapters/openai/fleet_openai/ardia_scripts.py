"""Visible UI only. Each script runs on the one tab supplied by the owning Ardia session."""

LIVE = r"""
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

await check({desktop:true,control:true,focus:true});
if(!await page.evaluate(b=>{
  const buttons=[...document.querySelectorAll("button")].filter(e=>e.offsetWidth);
  const locations=buttons.filter(e=>e.ariaLabel==="Location");
  return buttons.some(e=>e.ariaLabel==="Copy") &&
    (!locations.length || (locations.length===1 && locations[0].innerText===b.environment)) &&
    buttons.some(e=>e.innerText.replace(/\s+/g," ")===b.model);
},bound)) throw Error('task changed');
"""

PROMPT = r"""
const terminal = async mode => {
  await check({desktop:true, control:true, focus:true});
  return await page.evaluate(mode => {
    const v=document.querySelector("video"), c=document.createElement("canvas");
    c.width=v.videoWidth; c.height=v.videoHeight;
    const ctx=c.getContext("2d"); ctx.drawImage(v,0,0);
    const pixels=ctx.getImageData(0,0,c.width,c.height).data;
    const red=(x,y)=>pixels[(x+y*c.width)*4];
    if (red(462,130)<190 || red(534,130)<190 || red(385,895)>35 || red(1060,895)>35)
      throw Error("terminal missing");
    const count=(column,row)=>{
      let n=0;
      for(let x=93+10*column; x<103+10*column; ++x)
        for(let y=148+19*row; y<167+19*row; ++y) n+=red(x,y)>130;
      return n;
    };
    if (mode==="empty") {
      for(let i=0;i<30;i++) if(count(i,0)<4) throw Error("missing prompt");
      for(let i=32;i<116*40;i++) if(count(i%116,Math.floor(i/116))>4) throw Error("occupied");
    } else if (mode==="python") {
      const row=[2,3,4,5].find(y => {
        for(let x=0;x<72;x++) if(count(x,y)<10 || count(x,y)>95) return false;
        for(let x=73;x<116;x++) if(count(x,y)>4) return false;
        return true;
      });
      if(!row) throw Error("missing loader");
    } else throw Error("unknown mode");
    return true;
  },mode);
};

"""
EMPTY = PROMPT + "return await terminal('empty');\n"

VIDEO = r"""
// Geometry and framing are fixed. Do not infer doubtful cells from the old receipt.
const medianFrame = () => {
  const v=document.querySelector('video');
  if(!v || v.videoWidth!==1364 || v.videoHeight!==1024 || v.readyState<2) return null;
  const c=document.createElement('canvas');
  c.width=v.videoWidth; c.height=v.videoHeight;
  const g=c.getContext('2d'); g.drawImage(v,0,0);
  const bytes=g.getImageData(93,148,1120,684).data;
  const rows=[];
  for(let i=0;i<36;i++){
    let row='';
    for(let j=0;j<112;j++){
      const values=[];
      for(let y=5;y<=13;y++)
        for(let x=2;x<=8;x++) values.push(bytes[((19*i+y)*1120+10*j+x)*4+1]);
      values.sort((a,b)=>a-b);
      if(values[31]<65) row+='0';
      else if(values[31]>95) row+='1';
      else return null;
    }
    rows.push(row);
  }
  if(rows[0]!=='1'.repeat(112)||rows[1]!=='1100'.repeat(28)||rows[34]!=='0011'.repeat(28)||
    rows[35]!==rows[0]||rows.slice(2,34).some(s=>!s.startsWith('10')||!s.endsWith('01')))return null;
  return rows.slice(2,34).map(s=>s.slice(2,-2)).join('');
};
await page.waitForFunction(medianFrame,null,{timeout:15000});
return await page.evaluate(medianFrame);
"""

_ARCHIVED = r"""
if(!await page.evaluate(b=>{
  const visible=s=>[...document.querySelectorAll(s)].filter(e=>e.offsetWidth);
  const profiles=visible('button[aria-label="Open profile menu"]');
  return location.href===b.task && profiles.length===1 && profiles[0].parentElement.innerText===b.profile &&
    document.body.innerText.includes('This chat is archived') &&
    visible('button').filter(e=>e.innerText==='Unarchive and open').length===1 &&
    !visible('video,button[aria-label=Stop]').length;
},bound)) throw Error('unconfirmed archive');
await page.goto('https://chatgpt.com/');
"""
RESET = r"""const composer = async phase => page.evaluate(({phase,bound})=>{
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
  if(box.ariaLabel!=='Do anything' || box.innerText.trim()!=='') throw Error('draft');
  return true;
},{phase,bound});
"""
SELECTORS = r"""// Laboratory selectors only. No account change, task creation or message action.
const home = 'https://chatgpt.com/';
const model = 'GPT-6 Luna', prior = 'GPT-6.3 Astra';
const models = [prior, 'GPT-6.2 Astra', 'GPT-6.2 Sol', 'GPT-6.1 Terra', 'GPT-6.1 Sol',
                'GPT-6 Astra', 'GPT-6 Sol', model, 'GPT-5.6 Luna'];
const loc = 'button[aria-label=Location]';
const chat = 'button[aria-label="Select ChatGPT model"]';
const guard = async () => {
  await page.waitForFunction(profile=>{
    const people=[...document.querySelectorAll('button[aria-label="Open profile menu"]')].filter(e=>e.offsetWidth);
    return location.href==='https://chatgpt.com/' && people.length===1 && people[0].parentElement.innerText===profile;
  },bound.profile,{timeout:10000});
};
const initial = async () => {
  await guard();
  await page.waitForSelector(chat);
  await page.waitForFunction(()=>[...document.querySelectorAll('[contenteditable=true]')]
      .filter(e=>e.offsetWidth).length===1,null,{timeout:8000});
  if(!await page.evaluate(()=>{
    const one = selector => {
      const list=[...document.querySelectorAll(selector)].filter(e=>e.offsetWidth);
      if(list.length!==1) throw Error('ambiguous');
      return list[0];
    };
    return one('button[aria-label^="Switch mode"]').innerText==='ChatGPT' &&
      one('button[aria-label="Select ChatGPT model"]').innerText==='6.2 Sol High' &&
      one('[contenteditable=true]').innerText.trim()==='' && !document.querySelector('button[aria-label=Stop]');
  })) throw Error('unexpected chat state');
};
const selectEnvironment = async restore => {
  await guard();
  await page.click(loc);
  await page.waitForSelector('[data-value="group:cloud"]');
  await page.locator('[data-value="group:cloud"]').hover();
  const lab='[role=option][aria-label="Fleet RC97 T3 Lab"]', def='[data-value="default-cloud"]';
  await page.waitForSelector(lab);
  if(!await page.evaluate(({lab,def,restore})=>{
    const target=document.querySelectorAll(lab), base=document.querySelectorAll(def);
    return target.length===1 && base.length===1 && target[0].innerText==='Fleet RC97 T3 Lab\ncodex-cloud-lifetime-lab' &&
       base[0].innerText==='Default environment' && document.querySelector('button[aria-label=Location]').innerText===(
       restore?'Fleet RC97 T3 Lab':'Default environment');
  },{lab,def,restore})) throw Error('environment');
  await page.click(restore?def:lab);
  await page.waitForFunction(env=>document.querySelector('button[aria-label=Location]')?.innerText===env,
                             restore?'Default environment':bound.environment,{timeout:5000});
};
const slider = async (target,max) => {
  const xy=await page.evaluate(({target,max})=>{
    const e=document.querySelector('[aria-label=Power]'), slider=e.querySelector('[role=slider]');
    if(slider.ariaValueMin!=='0'||slider.ariaValueMax!==String(max)) throw Error('effort range');
    if(slider.ariaValueNow===String(target)) return null;
    const r=e.getBoundingClientRect();
    const x=r.left+4+(r.width-8)*target/max, y=r.y+r.height/2;
    if(!e.contains(document.elementFromPoint(x,y))) throw Error('obstructed');
    return [x,y];
  },{target,max});
  if(xy) await page.mouse.click(...xy);
  await page.waitForFunction(n=>document.querySelector('[role=slider]')?.ariaValueNow===String(n),target,{timeout:3000});
};
const menu = async (name,effort) => {
  if(!await page.evaluate(({models,name,effort})=>{
    const rows=[...document.querySelectorAll('[role=menuitemradio]')].filter(e=>e.offsetWidth);
    const fast=document.querySelectorAll('[role=menuitemcheckbox][aria-label=Fast]');
    return rows.length===models.length && rows.every((e,i)=>e.innerText===models[i] &&
          e.ariaChecked===String(e.innerText===name)) && fast.length===1 && fast[0].ariaChecked==='false' &&
          document.querySelector('[role=menuitem][aria-label="Select model"]').innerText===name+'\n'+effort;
  },{models,name,effort})) throw Error('catalogue or effort');
};
const chooseModel = async restore => {
  const from=restore?model:prior, to=restore?prior:model;
  await guard();
  await page.click('button:has-text("'+from+'")');
  await page.waitForSelector('[role=slider]');
  await menu(from,restore?'Light':'Medium');
  await page.click('[role=menuitem][aria-label="Select model"]');
  await page.waitForFunction(name=>{
    const matches=[...document.querySelectorAll('[role=menuitemradio]')].filter(e=>e.innerText===name && e.offsetWidth);
    if(matches.length!==1 || matches[0].ariaDisabled==='true') return false;
    const r=matches[0].getBoundingClientRect();
    return matches[0].contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2));
  },to,{timeout:4000});
  await page.click('[role=menuitemradio]:has-text("'+to+'")');
  await page.waitForFunction(name=>document.querySelector('[role=menuitem][aria-label="Select model"]')
      ?.innerText.split('\n')[0]===name,to,{timeout:3000});
  await slider(restore?1:0,restore?4:3);
  await menu(to,restore?'Medium':'Light');
  await page.keyboard.press('Escape');
  await page.waitForFunction(title=>[...document.querySelectorAll('button')].some(e=>
    e.offsetWidth && e.innerText.replace(/\s+/g,' ')===title),restore?'GPT-6.3 Astra Medium':bound.model,{timeout:5000});
};
const base = async () => {
  await guard();
  if(!await page.evaluate(()=>{
    const one = sel=>{const es=[...document.querySelectorAll(sel)].filter(e=>e.offsetWidth);
      if(es.length!==1) throw Error('ambiguous');return es[0]};
    return one('button[aria-label^="Switch mode"]').innerText==='Codex' &&
      one('button[aria-label=Location]').innerText==='Default environment' &&
      one('button[aria-label="Change permissions"]').innerText==='Ask for approval' &&
      one('[contenteditable=true]').innerText.trim()==='' && !document.querySelector('button[aria-label=Stop]') &&
      [...document.querySelectorAll('button')].filter(e=>e.offsetWidth && e.innerText.replace(/\s+/g,' ')==='GPT-6.3 Astra Medium').length===1;
  })) throw Error('unexpected Codex state');
};
"""
_RESTORE = r"""// Every transition is read back independently, including a lost acknowledgement.
// A click is never repeated. Stop on any foreign lab, draft, menu or account.
const state = async () => {
  await guard();
  await page.waitForFunction(()=>![...document.querySelectorAll('[role=menu],[role=listbox]')]
      .some(e=>e.offsetWidth),null,{timeout:3500});
  return await page.evaluate(b=>{
    const visible=s=>[...document.querySelectorAll(s)].filter(e=>e.offsetWidth);
    const one=s=>{const es=visible(s);if(es.length!==1)throw Error('ambiguous');return es[0]};
    if(one('[contenteditable=true]').innerText.trim()!=='' ||
       visible('button[aria-label=Stop],[role=menu],[role=listbox]').length) throw Error('busy');
    const mode=one('button[aria-label^="Switch mode"]').innerText;
    if(mode==='ChatGPT') return 'chat';
    if(mode!=='Codex' || one('button[aria-label="Change permissions"]').innerText!=='Ask for approval')
      throw Error('mode');
    const names=visible('button').map(e=>e.innerText.replace(/\s+/g,' ')).filter(t=>t.startsWith('GPT-'));
    const env=one('button[aria-label=Location]').innerText;
    if(names.length!==1 || ![b.environment,'Default environment'].includes(env)) throw Error('location');
    if(names[0]===b.model && env===b.environment) return 'model';
    if(names[0]!=='GPT-6.3 Astra Medium') throw Error('model');
    return env===b.environment?'location':'base';
  },bound);
};
const trace=[];
const transition = async (change, expected) => {
  let acknowledged=true;
  try { await change() } catch (_) { acknowledged=false }
  if(await state()!==expected) throw Error('unconfirmed transition to '+expected);
  trace.push({expected,acknowledged});
  return expected;
};
const restore = async () => {
  await guard();
  await page.waitForSelector('[contenteditable=true]');
  const start=await state();
  let step=start;
  if(step==='model') {
    await composer('empty');
    step=await transition(()=>chooseModel(true),'location');
  }
  if(step==='location') step=await transition(()=>selectEnvironment(true),'base');
  if(step==='base') {
    await base();
    step=await transition(async()=>{
      await page.click('button[aria-label^="Switch mode"]');
      await page.locator('[role=menuitem]:has-text("Create, learn, and explore")').click();
    },'chat');
  }
  if(step!=='chat') throw Error('reset');
  await initial();
  return {start,trace:trace.splice(0)};
};

return await restore();
"""

RESET += SELECTORS + _RESTORE
RESTORE = _ARCHIVED + RESET
