'use strict';
const leakViews={memory:'实时监控',allocations:'分配分析',growth:'函数趋势',survival:'存活分析',risk:'泄漏评分',archives:'历史快照',leaksettings:'监控配置'};
const leakAPI=(op,data={})=>api('leakwatch',{...data,op});
let leakSelection=null,leakFilter=null,leakTimer,leakReportSeq=0;
function leakTabs(){
 return '<div class="leakTabs" aria-label="内存泄漏">'+Object.entries(leakViews).map(([key,name])=>
  '<a href="#'+key+'" '+(key===view?'aria-current="page"':'')+'>'+name+'</a>').join('')+'</div>'
}
function leakRemember(req,stats,address){
 const source=$('#memSource').value,process=$('#memProcess').value;
 const device=address||(req.port?memDevice().ip+':'+req.port:memDevice()?.ip);
 const same=leakSelection?.source===source&&leakSelection.process===process&&leakSelection.device===device&&
  leakSelection.stats.pid===stats.pid&&leakSelection.stats.proc===stats.proc&&leakSelection.stats.session_ms===stats.session_ms;
 leakSelection={source,process,route:req,stats,device};
 if(!same){
  allocPick=[];
  leakFilter={device,proc:stats.proc+' · PID '+stats.pid,day:'',session:stats.session_ms||0}
 }
}
function leakSnapshotFilters(){
 const d=$('#allocDevice'),p=$('#allocProcess'),day=$('#allocDay');
 if(!leakFilter)return;
 for(const [el,value] of [[d,leakFilter.device],[p,leakFilter.proc]]){
  if(value&&![...el.options].some(o=>o.value===value))el.add(new Option(value,value));
  el.value=value||''
 }
 day.value=leakFilter.day||''
}
function leakDuration(s){
 if(s>=86400)return Math.floor(s/86400)+' 天 '+Math.floor(s%86400/3600)+' 小时';
 return s>=3600?Math.floor(s/3600)+' 小时 '+Math.floor(s%3600/60)+' 分钟':Math.floor(s/60)+' 分钟 '+s%60+' 秒'
}
function leakCards(items){
 return '<div class="cards">'+items.map(([k,v])=>'<div class="stat"><div><span>'+k+'</span><b>'+v+'</b></div></div>').join('')+'</div>'
}
function leakTrendChart(points){
 const values=points.map(x=>x.bytes).filter(n=>n!=null);
 if(!values.length)return '<p>没有可比较的完整记录。</p>';
 const lo=Math.min(...values),hi=Math.max(...values),x=i=>94+i*538/Math.max(1,points.length-1);
 const y=n=>hi===lo?88:154-126*(n-lo)/(hi-lo);
 let html='<svg viewBox="0 0 666 190" class="leakPlot" role="img" aria-label="各次快照的持有字节">';
 for(const n of new Set([hi,(hi+lo)/2,lo])){
  html+='<text x="2" y="'+(y(n)+4)+'">'+memSize(n)+'</text><path d="M86 '+y(n)+'H651" stroke="var(--border)" stroke-dasharray="3 4"/>'
 }
 let prev;
 points.forEach((p,i)=>{
  html+='<text x="'+x(i)+'" y="181" text-anchor="middle">#'+p.id+'</text>';
  if(p.bytes==null){prev=null;return}
  if(prev)html+='<path d="M'+prev+' L'+x(i)+' '+y(p.bytes)+'" stroke="var(--blue)" stroke-width="2.5"/>';
  prev=x(i)+' '+y(p.bytes);
  html+='<circle cx="'+x(i)+'" cy="'+y(p.bytes)+'" r="4" fill="var(--blue)"><title>'+stamp(p.stamp)+' · '+p.bytes+' B</title></circle>'
 });
 return html+'</svg>'
}
function leakReport(id){
 const body=$('#allocBody'),trend=view==='growth';
 allocPick=[0,id];
 allocWarning(trend?'同一进程会话最近 12 份快照，按原始函数和模块汇总。横轴按采集顺序排列，截断或跟踪不全的快照留空。':'从首次分配到快照保存的估算时长。设备与服务器时钟差会影响结果，长期持有不等于泄漏。');
 body.innerHTML='<div class="tools leakFilters">'+(trend?
  '<input type="search" placeholder="搜索函数或模块" id="leakQuery"><select id="leakSite" aria-label="函数与模块"></select>':
  '<label>存活时间 <select id="leakAge"><option value="0">全部已知</option><option value="600" selected>至少 10 分钟</option><option value="3600">至少 1 小时</option><option value="86400">至少 24 小时</option></select></label>')+'</div><div id="leakResult"></div>';
 const box=$('#leakResult');
 let sites=[],pageNo=0;
 async function load(site){
  const token=++leakReportSeq;
  box.textContent='正在读取服务器快照…';
  try{
   const r=await leakAPI(trend?'trend':'age',trend?{id,query:$('#leakQuery').value,site}:{id,seconds:+$('#leakAge').value,page:pageNo});
   if(token!==leakReportSeq||!box.isConnected)return;
   if(trend){
    sites=r.sites;
    const list=$('#leakSite');
    list.replaceChildren(...sites.map((s,i)=>new Option(s.join(' · '),i)));
    list.selectedIndex=sites.findIndex(s=>JSON.stringify(s)===JSON.stringify(r.site));
    if(!sites.length){box.textContent='没有匹配的函数，请检查关键词及快照是否完整。';return}
    const rows=r.points.map((p,i)=>{
     const prev=r.points[i-1]?.bytes;
     return ['#'+p.id,stamp(p.stamp),p.bytes==null?'不可用':p.bytes+' B',prev==null||p.bytes==null?'—':deltaCell(p.bytes-prev)+' B']
    });
    box.innerHTML='<div class="panel box"><div class="row"><strong>'+esc(r.site[0])+'</strong><small>匹配 '+r.count+' 个函数'+(r.count>150?' · 显示前 150 个，请搜索缩小范围':'')+'</small></div>'+leakTrendChart(r.points)+'</div>'+
     listBox(['快照','保存时间','持有字节','较上次变化'],rows.reverse(),'')
   }else{
    box.innerHTML=leakCards(['不足 10 分钟','10 分钟至 1 小时','1 至 24 小时','至少 24 小时'].map((s,i)=>[s,r.bins[i]+' 块']))+
     '<div class="row"><p>覆盖 '+r.shown+' / '+r.total+' 块'+(r.truncated?' · 已截断，仅统计可见部分':'')+' · 时间未知 '+r.unknown+' 块 · 符合条件的函数 '+r.count+' 个</p><div class="actions">'+(pageNo?'<button type="button" id="agePrev">上一页</button>':'')+((pageNo+1)*25<r.count?'<button type="button" id="ageNext">下一页</button>':'')+'</div></div>'+
     listBox(['原始函数 / 模块','块数','持有字节','最长存活'],r.rows.map(g=>[esc(g.label[0])+'<br><small>'+esc(g.label[1])+'</small>',g.count,g.bytes+' B',leakDuration(g.oldest)]),empty('clock','没有符合条件的内存块','尝试缩短存活时间。'));
    if($('#agePrev'))$('#agePrev').onclick=()=>{pageNo--;load()};
    if($('#ageNext'))$('#ageNext').onclick=()=>{pageNo++;load()}
   }
   icons()
  }catch(e){if(token===leakReportSeq)box.textContent=e.message}
 }
 if(trend){
  $('#leakSite').onchange=e=>load(sites[e.target.value]);
  $('#leakQuery').oninput=()=>{clearTimeout(allocSearchTimer);allocSearchTimer=setTimeout(()=>{if(box.isConnected)load()},350)}
 }else $('#leakAge').onchange=()=>{pageNo=0;load()};
 load()
}
async function mountLeakSettings(){
 const target=leakSelection,stats=target?.stats;
 page.innerHTML='<div id="leakSettings">'+header('内存泄漏','后台任务在编译服务器运行，关闭浏览器后继续。服务重启后默认关闭。',btn('nav:memory','选择进程','activity'))+leakTabs()+
 '<div class="panel box" id="watchState" role="status">正在读取任务…</div>'+
 '<div class="panel box"><h3>新建后台任务</h3><p id="watchTarget"></p><div class="tools leakFilters">'+
 '<label>监控模式<select id="watchMode"><option value="light">轻量 · 60 秒统计</option><option value="smart">智能 · 30 秒统计</option><option value="deep">深度 · 15 秒统计</option></select></label>'+
 '<label>完整快照最短间隔（分钟）<input type="number" min="5" max="60" value="15" id="watchMinutes"></label>'+
 '<label>增长阈值（KiB）<input type="number" min="1" max="65536" value="16" id="watchKib"></label>'+
 '<label>采集几次后停止（0 为不限）<input type="number" min="0" max="100" value="3" id="watchLimit"></label></div>'+
 '<p id="watchHelp"></p><p>所有模式均在连续 3 次增长且达到阈值、会话变化或采集失败时发送<a href="#alerts">站内告警</a>。同一来源与会话的同类告警 30 分钟内只提醒一次。</p><p>每台设备最多两个进程，服务器最多八个任务。统计请求串行执行，同设备完整采集至少间隔 60 秒。完整快照需新版 mleak，受设备端 CPU、可用内存和采集预算保护。会话变化、读取异常或空间不足时停止，保留已有快照。</p>'+
 '<button type="button" class="primary" id="watchStart" disabled>启用后台任务</button></div></div>';
 const root=$('#leakSettings'),mode=$('#watchMode'),start=$('#watchStart'),label=stats?target.device+' · '+stats.proc+' · PID '+stats.pid:'';
 $('#watchTarget').textContent=stats?label+' · '+(stats.full_limit?'支持完整快照':'仅支持轻量统计'):'请先在「实时监控」连接已有 mleak 服务。';
 function update(){
  $('#watchHelp').textContent={light:'仅更新统计，不自动读取分配明细。',smart:'连续三次净增长且累计达到阈值时，触发一份完整快照。',deep:'到达设定间隔后采集一份完整快照，首次采集也会等待该间隔。'}[mode.value];
  $('#watchMinutes').disabled=$('#watchLimit').disabled=mode.value==='light';
  $('#watchKib').disabled=false
 }
 mode.onchange=update;update();
 async function sync(op='status',args={}){
  clearTimeout(leakTimer);
  try{
   const j=await leakAPI(op,args);
   if(!root.isConnected)return;
   start.disabled=!stats||j.busy||j.jobs.some(x=>x.enabled&&x.pid===stats.pid&&x.ip===target.device.split(':')[0]);
   const panel=$('#watchState');
   const jobs=[...j.jobs].reverse().sort((a,b)=>Number(b.enabled)-Number(a.enabled));
   panel.innerHTML='<div class="row"><strong>后台任务 · '+jobs.filter(x=>x.enabled).length+' 个运行中</strong><span>按设备错峰采集</span></div>'+
    (jobs.length?jobs.map(x=>'<div class="watchJob"><div><b>'+esc(x.proc)+' · PID '+x.pid+'</b><br><small>'+esc(x.address)+' · 每 '+x.interval+' 秒 · 已保存 '+x.saved+' 份</small></div>'+
     '<div>'+esc(x.note)+(x.checked?'<br><small>'+stamp(x.checked)+' · '+memSize(x.stats.live_bytes)+' · '+x.stats.live_blocks+' 块</small>':'')+'</div><div class="actions">'+
     (x.snapshot?'<button type="button" class="link" data-openjob="'+x.snapshot+'">快照 #'+x.snapshot+'</button>':'')+
     (x.enabled?'<button type="button" class="outline" data-stopjob="'+x.key+'">停止此任务</button>':'')+'</div></div>').join(''):'<p>后台采集已关闭</p>');
   for(const b of panel.querySelectorAll('[data-stopjob]'))b.onclick=()=>sync('stop',{key:b.dataset.stopjob});
   for(const b of panel.querySelectorAll('[data-openjob]'))b.onclick=()=>{leakFilter=null;allocPick=[0,+b.dataset.openjob];go('allocations')};
  }catch(e){notify(e.message);if(op==='status'&&root.isConnected)$('#watchState').textContent=e.message}
  finally{if(root.isConnected)leakTimer=setTimeout(()=>sync(),5000)}
 }
 start.onclick=()=>{
  if(mode.value!=='light'&&!stats.full_limit)return notify('当前版本仅支持轻量统计');
  if(!confirm('确认在服务器启用后台任务？\n'+label+'\n'+$('#watchHelp').textContent))return;
  start.disabled=true;
  sync('start',{mode:mode.value,route:target.route,pid:stats.pid,proc:stats.proc,session:stats.session_ms||0,
   minutes:+$('#watchMinutes').value,kib:+$('#watchKib').value,limit:+$('#watchLimit').value})
 };
 await sync()
}

async function leakSource(id,site){
 show('detail','源码行号 · 原始分配点','<div id="leakSource">正在校验本地符号文件…</div>');
 const box=$('#leakSource');
 try{
  const r=await leakAPI('source',{id,site});
  if(!box.isConnected)return;
  box.innerHTML='<strong>'+esc(site[0])+'</strong><p>'+esc(site[1])+' · 快照 #'+id+'</p>'+
   (r.reason?'<p>'+esc(r.reason)+'。不使用同名文件推测行号。</p>':
    r.rows.map(x=>'<article class="sourcePoint"><small>'+esc(x.symbol)+'</small>'+
     (x.reason?'<p>'+esc(x.reason)+'</p>':'<h3>'+esc(x.file)+':'+x.line+'</h3><p>'+esc(x.function)+' · 调用点 '+esc(x.pc)+'</p><small>DWARF 记录路径<br>'+esc(x.location)+'</small><details><summary>运行库校验通过</summary>SHA-256 '+esc(x.digest)+'</details>')+'</article>').join('')+
    (r.count>24?'<p>显示前 24 个分配点</p>':''))
 }catch(e){box.textContent=e.message}
}
function leakRisk(id){
 allocPick=[0,id];
 allocWarning('按同一进程会话最近 12 份快照分析。至少需要三份连续完整记录。分数用于排查排序，不能证明存在泄漏。');
 $('#allocBody').innerHTML='<div class="tools"><input id="riskQ" type="search" placeholder="搜索函数或模块"><details><summary>评分依据</summary><p>增长区间占比最高 30 分，末尾连续增长每次 10 分（最多 30 分）。净增量和每小时增量各按每 4 KiB 计 1 分，各最高 20 分。净增量不为正或最近一次未增长计 0 分。观察不足 10 分钟或连续增长不足两次时上限为 49 分。</p><p>70 分以上为高风险，50 至 69 分为中风险，低于 50 分为低风险。无函数名的地址不计分。</p></details></div><div id="riskBody"></div>';
 const box=$('#riskBody');
 let pageNo=0;
 async function load(){
  const seq=++leakReportSeq;
  box.textContent='分析本地快照…';
  try{
   const r=await leakAPI('risk',{id,page:pageNo,query:$('#riskQ').value});
   if(!box.isConnected||seq!==leakReportSeq)return;
   if(!r.rows.length){
    box.innerHTML='<div class="panel box">'+empty('info',r.samples<3?'证据不足':'没有匹配项',esc(r.reason),'')+'</div>';
    icons();return
   }
   const shown=r.rows.map((x,i)=>{
    const level=x.score>=70?'高':x.score>=50?'中':'低';
    return ['<strong class="riskBadge" data-level="'+level+'">'+x.score+' · '+level+'</strong>',
     esc(x.label[0])+'<br><small>'+esc(x.label[1])+'</small>',memSize(x.bytes),deltaCell(x.delta)+' B',
     signed(x.rate)+' B/h',x.tail+' 次',
     '<details><summary>评分明细</summary><small>增长占比 / 连续次数 / 净增长 / 速度<br>'+x.parts.join(' + ')+'<br>持有字节 '+x.values.join(' → ')+'</small></details>',
     '<button type="button" class="link" data-site="'+i+'">源码行号</button>']
   });
   box.innerHTML='<div class="row"><p>快照 #'+r.ids.join(' → #')+' · 观察 '+leakDuration(r.span)+' · '+r.count+' 个具名函数</p><div class="actions">'+
    (pageNo?'<button id="riskPrev">上一页</button>':'')+((pageNo+1)*25<r.count?'<button id="riskNext">下一页</button>':'')+'</div></div>'+
    listBox(['风险分','函数 / 模块','当前持有','净增长','平均速度','连续增长','依据','定位'],shown,'');
   for(const b of box.querySelectorAll('[data-site]'))b.onclick=()=>leakSource(id,r.rows[+b.dataset.site].label);
   if($('#riskPrev'))$('#riskPrev').onclick=()=>{pageNo--;load()};
   if($('#riskNext'))$('#riskNext').onclick=()=>{pageNo++;load()}
  }catch(e){if(seq===leakReportSeq)box.textContent=e.message}
 }
 $('#riskQ').oninput=()=>{clearTimeout(allocSearchTimer);allocSearchTimer=setTimeout(()=>{if(box.isConnected){pageNo=0;load()}},300)};
 load()
}
