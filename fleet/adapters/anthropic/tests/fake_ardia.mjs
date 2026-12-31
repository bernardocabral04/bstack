#!/usr/bin/env node
// Stands in for `mac-browser browse script`. Runs the real page program against a small model of the form of
// claude.ai/code, as its accessibility snapshot looked on 31 December 2026. No browser and no network.
import {readFileSync, writeFileSync} from 'node:fs';
const file = process.env.HOME + '/page.json';
const state = JSON.parse(readFileSync(file));
const save = () => writeFileSync(file, JSON.stringify(state));
if (process.argv.includes('apply')) {
  // `mac-browser call apply`: this run opens two tabs and closes them.
  const op = JSON.parse(process.argv[process.argv.indexOf('--params') + 1]).ops[0];
  state.applied = [...(state.applied ?? []), op];
  let tabs = op.tabs;
  if (op.op === 'open') { tabs = op.urls[0].includes('usage') ? ['tab-usage-1'] : [state.tab]; if (state.openFails === tabs[0]) { save(); process.exit(1); } }
  state.tabs = op.op === 'open' ? [...(state.tabs ?? []), ...tabs] : (state.tabs ?? []).filter(id => !tabs.includes(id));
  save(); console.log(JSON.stringify({ok: true, results: [{op: op.op, tabs}]})); process.exit(0);
}
const session = process.argv[process.argv.indexOf('--session') + 1];
if (process.argv.includes('close')) {
  state.open = (state.open ?? []).filter(name => name !== session); save();
  console.log(JSON.stringify({success: true, data: {}})); process.exit(0);
}
state.open = [...new Set([...(state.open ?? []), session])]; save();
const source = readFileSync(0, 'utf8');
const mode = JSON.parse(source.match(/^const input=(.*);$/m)[1]).mode;
state.runs.push(mode);
Object.assign(state, state.before?.[mode] ?? {});
if (state.hang === mode) { save(); await new Promise(done => setTimeout(done, 20000)); }
const home = 'https://claude.ai/code';
let menu = null, refs = {};
const rows = () => {
  const out = [['button', 'Hide sidebar'], ['link', 'New'], ['button', state.accountLabel, () => menu = 'account'],
    ['button', `Usage: Weekly · all models: ${state.used}%, Resets Fri 3:00 AM`], ['heading', 'New session'],
    ['textbox', 'Prompt'], ['button', 'Add'], ['button', 'Repository: ' + state.repository, () => menu = 'repos'],
    ['button', 'Runs on: ' + state.runsOn, () => menu = 'runs'], ['button', 'Model: ' + state.model]];
  if (state.draft) out.push(['button', 'Send', () => {
    state.sent.push({text: state.draft, branch: state.branch}); save();
    if (state.dieAfterClick) process.exit(1);
    if (!state.stuck) state.url = home + '/session_' + 'A'.repeat(24);
  }]);
  if (state.conversation) out.push(['heading', 'You said: something']);
  if (menu === 'repos') {
    out.push(['menuitemradio', 'Start from scratch']);
    (state.repos ?? []).filter(name => state.search && name.includes(state.search)).forEach(name =>
      out.push(['menuitemcheckbox', name + ' , add to this session, shift plus enter', () => { state.repository = name; menu = null; }]));
  }
  if (menu === 'account') out.push(['menuitem', 'Settings']);
  if (menu === 'runs' || menu === 'branches') out.push(['menuitemradio', 'Cloud'], ['menuitem', 'Other machines'],
    ['menuitem', 'Branch ' + state.branch, () => menu = 'branches']);
  if (menu === 'branches') state.listed.forEach(name => out.push(['menuitemradio', name, () => state.branch = name]));
  return out;
};
const page = {
  // A plain string, as in Ardia 0.2.53. A promise here hid a real failure right after the click.
  url: () => state.url,
  snapshot: async options => {
    refs = {};
    const text = rows().map(([role, name, act], i) => {
      refs['e' + i] = act ?? (() => {});
      return `- ${role} "${name}" [expanded=false, ref=e${i}]`;
    }).join('\n');
    return options.fold && menu === 'account' ? text + `\n    - StaticText "${state.email}"` : text;
  },
  click: async ref => {
    const link = ref.match(/^a\[href="\/code\/(session_\w+)"\]$/);
    if (link) { if (!state.sent.length) throw Error('no session'); state.url = home + '/' + link[1]; return; }
    if (!refs[ref.slice(1)]) throw Error('stale ref ' + ref); refs[ref.slice(1)](); refs = {};
  },
  keyboard: {press: async key => { if (key === 'Escape') menu = menu === 'branches' ? 'runs' : null; }},
  getByRole: (role, {name}) => ({first() { return this; }, click: async () => { state.url = home; }, fill: async text => { if (menu === 'repos' && name === 'Search repos and environments') { state.search = text; return; } if (role !== 'textbox' || name !== 'Prompt' || menu) throw Error('fill'); state.draft = text; }}),
  // The real function runs on these boxes. A hidden one must not count.
  evaluate: async body => {
    const boxes = [{offsetWidth: 0, innerText: 'hidden'}, ...Array(state.boxes ?? 1).fill({offsetWidth: 9, innerText: state.draft + '\n'})];
    globalThis.document = {querySelectorAll: selector => selector === '[contenteditable="true"]' ? boxes : []};
    return body();
  },
  // The page loads the events of a session when it opens. `early` readings find the turn unfinished.
  cdpEvents: async () => ['1', '2', '3'].map(requestId => ({params: {requestId, request: {method: 'GET', url: state.url + '/events?limit=' + requestId}}})),
  cdp: async (method, {requestId} = {}) => {
    if (method === 'Network.enable') return;
    if (method === 'Network.getResponseBody') {
      if (requestId === '1') state.reads = (state.reads ?? 0) + 1;
      return {body: JSON.stringify({data: state.reads <= (state.early ?? 0) ? state.events.slice(0, 3) : state.events})};
    }
    if (method !== 'Page.reload') throw Error(method); state.reloads++; menu = null; state.listed = state.remote;
  },
};
const usage = {
  snapshot: async () => state.usagePage.switch ?? '- heading "Settings" [level=2, ref=e1]\n- switch "Usage credits" [checked=false, ref=e2]',
  read: async () => state.usagePage.text ?? ['# Claude', '## Your usage', '', 'Current session', '2x', 'Resets at 5:50 PM', state.usagePage.session + '%', 'This week', '2x',
    'Resets Friday 3:00 AM', state.usagePage.weekly + '%', '', '### Limit resets', 'No resets right now', '### Usage credits', '', state.usagePage.balance,
    'Buy usage credits · Up to 30% off', 'Learn more about usage limits', ''].join('\n'),
};
const listTabs = async () => [...(state.usagePage ? [{tabId: 't3', appTabId: 'tab-usage-1', url: 'https://claude.ai/new#settings/usage'}] : []),
  {tabId: 't1', appTabId: state.tab, url: state.url}, {tabId: 't2', appTabId: 'tab-other', url: home}];
const attachTab = async id => { if (id === 't3') return usage; if (id !== 't1') throw Error('tab'); return page; };
const run = Object.getPrototypeOf(async () => {}).constructor;
try {
  const value = await new run('listTabs', 'attachTab', 'setTimeout', source)(listTabs, attachTab, done => queueMicrotask(done));
  save();
  console.log(JSON.stringify({success: true, data: {value}}));
} catch (error) {
  save(); console.error(String(error)); process.exit(1);
}
