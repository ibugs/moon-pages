const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '../site/index.html'), 'utf8');
const nav = html.match(/<nav class="strategies"[^>]*>(.*?)<\/nav>/)[1];
assert.deepEqual([...nav.matchAll(/href="([^"]+)"/g)].map(m => m[1]), ['#all-pro']);
assert.match(nav, /全天候2\.0/);

const source = html.slice(html.indexOf('function render(payload)'), html.indexOf('function showPeriod()'));
const content = {querySelector:()=>null, innerHTML:''};
const context = {
  content, location:{hash:''},
  window:{scrollY:0}, document:{querySelectorAll:()=>[]},
  escape:value=>value, date:value=>value, chart:()=>'<svg></svg>', monthly:()=>'<table></table>',
};
vm.runInNewContext(source, context);
const allPro = {view:'all-pro', title:'全天候2.0', end_date:'20261209'};
const others = ['all', 'mas', 'dzi', 'atlas', 'future-strategy'].map(view => ({view, title:view}));
context.render({strategies:[...others, allPro]});
assert.deepEqual([...content.innerHTML.matchAll(/<section class="strategy" id="([^"]+)"/g)].map(m=>m[1]), ['all-pro']);
assert.match(content.innerHTML, /全天候2\.0/);
assert.doesNotMatch(content.innerHTML, /最近成交|ATLAS|future-strategy/);

const snapshot = JSON.parse(fs.readFileSync(path.join(__dirname, '../site/data/moon.json'), 'utf8'));
for (const payload of Object.values(snapshot.periods)) {
  assert.deepEqual(payload.strategies.map(s=>s.view), ['all-pro']);
  context.render(payload);
  assert.equal((content.innerHTML.match(/<section class="strategy"/g)||[]).length, 1);
}
console.log('PASS: navigation, mixed source rendering and every public period expose only 全天候2.0');
