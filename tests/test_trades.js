const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '../site/index.html'), 'utf8');
const helpers = html.slice(html.indexOf('const escape ='), html.indexOf('function chart(strategy)'));
const source = html.slice(html.indexOf('function trades(strategy)'), html.indexOf('function render(payload)'));
const context = {};
vm.createContext(context);
vm.runInContext(helpers + '\n' + source, context);

const trades = Array.from({length:5}, (_, index) => ({
  ts:'2026-11-26T10:00:0' + (5-index) + '+08:00',
  symbol:'DEMO.S' + index,
  direction:index ? 'SELL' : 'BUY',
  offset:index === 1 ? 'OPEN' : 'CLOSE',
  trade_price:10.5 + index,
  traded:2 + index,
  close_pnl:index === 1 ? 0 : index === 2 ? 12.34 : -3.5,
}));
const render = rows => context.trades({view:'atlas', title:'ATLAS', recent_trades:rows});
const rendered = render(trades);
const body = rendered.match(/<tbody>([\s\S]*?)<\/tbody>/)[1];
const cells = [...body.matchAll(/<tr>([\s\S]*?)<\/tr>/g)].map(row =>
  [...row[1].matchAll(/<td[^>]*>([\s\S]*?)<\/td>/g)].map(cell =>
    cell[1].replace(/<[^>]*>/g, '').trim()));
assert.equal(cells.length, 3);
assert.deepEqual(cells[0].slice(2), ['买入', '平仓', '10.5000', '2', '-3.50']);
for (const index of [1, 2]) {
  assert.equal(cells[index][0], '2026-11-26 10:00:0' + (5-index));
  assert.equal(cells[index][1], 'DEMO.S' + index);
  assert.deepEqual(cells[index].slice(2, 6), ['***', '***', '***', '***']);
}
assert.equal(cells[1][6], '—');
assert.equal(cells[2][6], '+12.34');
const sanitized = trades.slice(0, 3).map((row, index) => {
  if (!index) return {...row};
  return {...row, direction:'***', offset:'***', trade_price:'***', traded:'***',
    ...(index === 1 ? {close_pnl_display:'—'} : {})};
});
assert.equal(render(sanitized), rendered);
assert.ok(rendered.indexOf('更多记录，可以右上角联系作者') > rendered.indexOf('</table>'));
assert.equal(context.trades({view:'all-pro'}), '');
console.log('PASS: one full trade, two masked trades, full timestamps/contracts/P&L and retained author notice');
