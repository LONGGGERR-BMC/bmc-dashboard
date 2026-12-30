const assert = require('node:assert/strict');
const source = require('node:fs').readFileSync(__dirname + '/static/app.js','utf8');
const workbench = require('node:fs').readFileSync(__dirname + '/static/workbench.js','utf8');
const render = new Function('rows','key','hour',`
 ${workbench.slice(workbench.indexOf('function trendDuration('),workbench.indexOf('function trendParts('))}
 const bmcRows=()=>rows,esc=String,stamp=t=>new Date(t*1000).toISOString(),empty=()=>'-',selectedBmc=()=>({ip:'test'}),bmcPercent=v=>v.toFixed(1)+'%';
 ${source.slice(source.indexOf('function chart('),source.indexOf('function bmcView('))}
 return chart(key,hour);
`);
const plot = (...pairs)=>render(pairs.map(([time,ram])=>({time,ram})),'ram');
const html=plot([1,60],[61,61],[121,60],[100000,65],[100060,66]);
assert.equal((html.match(/<polyline/g)||[]).length,2);
assert.match(html,/1 处断点/);
assert.doesNotMatch(html,/>0%<|>100%<|NaN/);
assert.equal(plot([1,null]),'-');
assert.doesNotMatch(plot([1,100]),/NaN|Infinity|<polyline/);
assert.equal((plot([1,0],[61,null],[121,0]).match(/<polyline/g)||[]).length,0);
assert.doesNotMatch(plot([1,0],[1,0]),/NaN|Infinity/);
assert.equal((render([{time:1,ram:22},{time:4000,ram:30}],'ram',true).match(/class="rt-hit/g)||[]).length,1);
