// Exercise the actual JavaScript embedded in the Web page.
const assert = require('node:assert/strict');
const source = require('node:fs').readFileSync(__dirname + '/../mleak_web.c', 'utf8');
const start = source.indexOf('"function computeRate(');
const end = source.indexOf('"function renderBlocks', start);
assert.ok(start > 0 && end > start);
const body = source.slice(start, end).split('\n').filter(line => line.trim())
  .map(line => JSON.parse(line.trim().replace(/\\$/, '').trim())).join('');
const rate = new Function('g_aLeak', 'g_aTimes', 'count', body + 'return computeRate(count);');
assert.equal(rate([900, 100], [10, 100], 1), null);
assert.equal(rate([900, 100, 115], [10, 100, 130], 2), 30);
assert.equal(rate([120, 119], [100, 160], 2), -1);
assert.equal(rate([100, 120], [100, 100], 2), null);
assert.equal(rate([100, 120, 130], [100, 99, 130], 3), null);
assert.equal(rate([100, 100], [100, 130], 2), 0);
console.log('rate cases passed');
