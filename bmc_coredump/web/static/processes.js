'use strict';
let processPage=null,processSelected='';
function processCurrent(ctx){return processPage===ctx&&ctx.active&&view==='processes'&&ctx.root===$('#processRoot')}
function processNumber(n,digits=1){return n==null||!Number.isFinite(Number(n))?'—':Number(n).toLocaleString('zh-CN',{maximumFractionDigits:digits})}
function processSize(kib){return kib==null?'—':Number(kib)<1024?processNumber(kib)+' KiB':processNumber(Number(kib)/1024)+' MiB'}
function processCPU(value){return value==null?'<span class="proc-wait">待下次采样</span>':esc(processNumber(value))+'%'}
function processState(value){const labels={R:'运行',S:'休眠',D:'等待 I/O 等操作（D）',Z:'僵尸',T:'停止',t:'跟踪停止',I:'空闲'};return '<span class="proc-state '+(value==='D'?'proc-d':'')+'">'+esc(labels[value]||value||'未知')+'</span>'}
function processButton(key,label,i,disabled=false,cls='outline'){return '<button type="button" class="'+cls+'" data-process="'+key+'" '+(disabled?'disabled':'')+'>'+icon(i)+label+'</button>'}
function processTrend(values,large=false){
 const points=(Array.isArray(values)?values:[]).filter(v=>Array.isArray(v)&&v.length>=2&&v[1]!=null&&Number.isFinite(Number(v[0]))&&Number.isFinite(Number(v[1]))).slice(-60);
 if(points.length<2)return '<span class="proc-wait">累积两次采样后显示趋势</span>';
 const w=large?660:136,h=large?130:34,pad=large?12:3;
 const min=Math.min(...points.map(v=>Number(v[1]))),max=Math.max(...points.map(v=>Number(v[1]))),first=Number(points[0][0]),last=Number(points.at(-1)[0]);
 const coords=points.map(v=>[pad+(w-pad*2)*(Number(v[0])-first)/Math.max(last-first,1),h-pad-(h-pad*2)*(Number(v[1])-min)/Math.max(max-min,1)]);
 const line=coords.map(v=>v.map(n=>n.toFixed(2)).join(',')).join(' ');
 return '<svg class="proc-trend '+(large?'proc-trend-large':'')+'" viewBox="0 0 '+w+' '+h+'" role="img" aria-label="RSS 趋势，最低 '+esc(processSize(min))+'，最高 '+esc(processSize(max))+'"><title>'+esc(stamp(first))+' 至 '+esc(stamp(last))+' · '+esc(processSize(min))+' — '+esc(processSize(max))+'</title><polyline points="'+line+'" fill="none" stroke="currentColor" stroke-width="'+(large?2:1.7)+'" stroke-linejoin="round"/><circle cx="'+coords.at(-1)[0].toFixed(2)+'" cy="'+coords.at(-1)[1].toFixed(2)+'" r="2.5" fill="currentColor"/></svg>';
}
function processOrdered(items,tree){
 if(!tree)return [...items].sort((a,b)=>(b.cpu??-1)-(a.cpu??-1)||a.pid-b.pid).map(p=>({p,depth:0}));
 const byPid=new Map(items.map(p=>[Number(p.pid),p])),children=new Map(),seen=new Set(),result=[];
 for(const p of items){const parent=Number(p.ppid);if(!children.has(parent))children.set(parent,[]);children.get(parent).push(p)}
 const visit=(p,depth)=>{if(seen.has(Number(p.pid)))return;seen.add(Number(p.pid));result.push({p,depth:Math.min(depth,8)});for(const child of children.get(Number(p.pid))||[])visit(child,depth+1)};
 for(const p of items)if(!byPid.has(Number(p.ppid))||Number(p.pid)===Number(p.ppid))visit(p,0);
 for(const p of items)visit(p,0);
 return result;
}
function processMatches(p,ctx){
 const threads=p.threads||[],q=ctx.query.trim().toLowerCase();
 return !q||[p.pid,p.name,p.ppid,...threads.flatMap(t=>[t.tid,t.name])].some(v=>String(v??'').toLowerCase().includes(q));
}
function processThreadRows(p){
 const threads=p.threads||[];
 return '<tr class="proc-expanded"><td colspan="7"><div class="proc-detail"><div class="proc-detail-top"><div><h3>'+esc(p.name)+' <small>PID '+esc(p.pid)+'</small></h3><p>父进程 '+esc(p.ppid)+' · '+(p.count??threads.length)+' 个线程 · RSS '+esc(processSize(p.rss))+'</p></div><div class="proc-detail-trend">'+processTrend(p.trend,true)+'</div></div>'+
  (p.mleak?'<div class="proc-mleak-note">'+icon('link')+'<span>关联 mleak 快照 · '+esc(stamp(p.mleak.stamp))+' · 展示 '+esc(p.mleak.shown)+' / '+esc(p.mleak.total)+' 条分配 · 存活 '+esc(processSize(Number(p.mleak.live_bytes)/1024))+'</span><a href="#allocations">分配分析 '+icon('arrow-up-right')+'</a><a href="#realdebug">实机调试 '+icon('arrow-up-right')+'</a></div>':'<p class="proc-no-mleak">未关联 mleak 快照；线程分配显示“—”不代表零分配。</p>')+
  '<div class="table"><table class="proc-thread-table"><thead><tr><th>TID / 线程名称</th><th>状态</th><th>CPU</th><th>关联分配数</th><th>关联分配内存</th></tr></thead><tbody>'+threads.map(t=>'<tr><td><strong>'+esc(t.tid)+'</strong><span>'+esc(t.name)+'</span></td><td>'+processState(t.state)+'</td><td>'+processCPU(t.cpu)+'</td><td>'+esc(processNumber(t.blocks,0))+'</td><td>'+esc(t.bytes==null?'—':processSize(Number(t.bytes)/1024))+'</td></tr>').join('')+'</tbody></table>'+(threads.length?'':'<p class="proc-no-mleak">摘要不采集线程。请切换到指定进程模式，选择该 PID 后手动开始。</p>')+'</div></div></td></tr>';
}
function renderProcessTable(ctx){
 if(!processCurrent(ctx))return;
 const host=ctx.root.querySelector('#processTable');if(!host)return;
 if(!ctx.data){host.innerHTML='<div class="empty proc-empty">'+icon('activity')+'<h3>'+(ctx.historyLoading?'正在读取已有历史…':'等待第一次采样')+'</h3><p>先用低开销模式采集进程摘要，再按需选择线程。</p></div>';return}
 const items=ctx.data.processes||[],shown=processOrdered(items,ctx.tree).filter(({p})=>processMatches(p,ctx));
 host.innerHTML='<div class="proc-table-caption"><span>显示 '+shown.length+' / '+items.length+' 个进程</span><span>'+(ctx.tree?'按父子关系排列':'按 CPU 使用率排列')+'</span></div><div class="table proc-table-scroll"><table class="proc-table"><thead><tr><th>进程 / PID</th><th>状态</th><th>CPU <small>单核</small></th><th>RSS</th><th>RSS 趋势</th><th>线程</th><th>mleak</th></tr></thead><tbody>'+shown.map(({p,depth})=>{
  const threads=p.threads||[],opened=ctx.expanded.has(Number(p.pid));
  return '<tr class="'+(opened?'proc-row-open':'')+'"><td><button type="button" class="proc-name" data-process="expand" data-pid="'+Number(p.pid)+'" aria-expanded="'+opened+'" style="padding-left:'+Math.min(depth*13,78)+'px">'+icon(opened?'chevron-down':'chevron-right')+'<span><strong>'+esc(p.name||'未命名进程')+'</strong><small>PID '+esc(p.pid)+(depth?' · PPID '+esc(p.ppid):'')+'</small></span></button></td><td>'+processState(p.state)+'</td><td class="proc-numeric">'+processCPU(p.cpu)+'</td><td class="proc-numeric">'+esc(processSize(p.rss))+'</td><td>'+processTrend(p.trend)+'</td><td class="proc-numeric">'+(p.count??threads.length)+'</td><td>'+(p.mleak?'<span class="proc-linked">'+icon('link')+'已关联</span>':'<span class="proc-wait">未关联</span>')+'</td></tr>'+(opened?processThreadRows(p):'');
 }).join('')+'</tbody></table></div>'+(shown.length?'':'<div class="empty"><h3>没有匹配的进程或线程</h3><p>尝试其他 PID、TID、名称。</p></div>');
 icons();
}
function processAnomalies(ctx){
 if(!ctx.anomalies?.length)return '';
 const lines=ctx.anomalies.map(a=>esc(a.name+(a.pid==null?'':' · PID '+a.pid)+' · '+a.reason));
 return '<details class="panel box"><summary>查看异常进程（'+lines.length+'）</summary><div>'+lines.join('</div><div>')+'</div></details>';
}
function processIncident(ctx){
 if(!ctx.trip){
  if(!ctx.deferred)return '';
  const next=ctx.nextAt>Date.now()?stamp(ctx.nextAt/1000):'现在';
  const retry=ctx.monitoring?'预计下次自动重试时间为 '+next:'未开启自动监控，可再次采样时间为 '+next;
  return '<p class="proc-note" role="status">'+esc(ctx.deferred+'。本轮已跳过。'+retry+'。')+'</p>';
 }
 const i=ctx.incident,p=i?.pressure;
 const lines=[(i?stamp(i.stamp)+' · ':'')+ctx.trip];
 if(p)lines.push('触发时预检 · CPU '+processNumber(p.cpu,2)+'% · 1 分钟平均负载 '+processNumber(p.load,2));
 if(i?.critical.length)lines.push('当时读到的关键进程 · '+i.critical.map(r=>r.name+' (PID '+r.pid+' · '+r.state+')').join('，'));
 if(i?.missed)lines.push('采样期间进程退出或读取失败都可能造成缺失。仅凭缺失条数无法判定发生了崩溃。');
 lines.push('服务器采样已暂停。请先核实业务状态，'+(ctx.nextAt>Date.now()?'到 '+stamp(ctx.nextAt/1000)+' 后':'再')+'确认业务正常。确认后需手动开始监控。');
 return '<div class="proc-error" role="alert"><strong>'+esc(lines.shift())+'</strong>'+lines.map(t=>'<div>'+esc(t)+'</div>').join('')+'</div>'
}
function renderProcesses(ctx){
 if(!processCurrent(ctx))return;
 const data=ctx.data,items=data?.processes||[],threads=items.flatMap(p=>p.threads||[]),totalRSS=items.reduce((n,p)=>n+(Number(p.rss)||0),0);
 const modes={summary:'低开销 · 进程摘要',target:'指定进程 · 线程明细',deep:'深度诊断 · 单次全量'};
 const deep=ctx.mode==='deep',target=ctx.mode==='target',locked=ctx.loading||ctx.historyLoading;
 const blocked=locked||!ctx.device||Boolean(ctx.trip)||(target&&!ctx.pid);
 const title=ctx.trip?'异常告警 · 监控暂停':ctx.loading?'正在采样':ctx.deferred?'暂缓采样':ctx.monitoring?'服务器监控中':ctx.error?'采样未完成':data?'监控已暂停':'等待采样';
 clearTimeout(ctx.cooldown);
 const cooling=(ctx.trip||ctx.deferred)&&ctx.nextAt>Date.now();
 if(cooling)ctx.cooldown=setTimeout(()=>{if(processCurrent(ctx))renderProcesses(ctx)},ctx.nextAt-Date.now()+100);
 const actions=ctx.trip?processButton('reset',cooling?'等待采样间隔结束':'确认业务正常','shield',locked||cooling):
  processButton('sample',ctx.loading?'正在采样…':deep?'确认单次诊断':'手动采样','refresh-cw',blocked||ctx.monitoring)+
  (deep?'':processButton(ctx.monitoring?'pause':'start',ctx.monitoring?'暂停监控':'开始监控',ctx.monitoring?'pause':'play',locked||(!ctx.monitoring&&blocked),ctx.monitoring?'outline':'primary'));
 const options=(rows,key)=>rows.map(([id,name])=>'<option value="'+esc(id)+'" '+(String(id)===key?'selected':'')+'>'+esc(name)+'</option>').join('');
 const select=(id,label,rows,key,disabled)=>'<label><span>'+label+'</span><select id="'+id+'" '+(disabled?'disabled':'')+'>'+options(rows,key)+'</select></label>';
 const count=items.reduce((n,p)=>n+(p.count??p.threads.length),0);
 const summary=data?.mode==='summary';
 ctx.root.innerHTML=header('进程与线程监控','同时采集 BMC 资源，开始后由服务器持续监控，关闭网页仍继续 · 单设备每 1 分钟最多一次 · CPU 使用率达到 85% 或内存不足时跳过本轮',actions)+
  '<div class="proc-control panel">'+
  select('processDevice','目标设备',state.devices.map(d=>[d.id,d.name&&d.name!==d.ip?d.name+' · '+d.ip:d.ip]),ctx.device,locked)+
  select('processMode','监控模式',Object.entries(modes),ctx.mode,locked||ctx.monitoring)+
  (target?select('processPid','目标进程',[['',ctx.targets.length?'请选择 PID':'请先采集摘要'],...ctx.targets.map(p=>[p.pid,p.name+' · '+p.pid])],ctx.pid,locked||ctx.monitoring):'')+
  '<div class="proc-monitor-status" data-mode="'+(ctx.trip||ctx.error?'error':ctx.monitoring&&!ctx.deferred?'active':'paused')+'"><span class="proc-monitor-dot"></span><div><strong>'+title+'</strong><small>'+(ctx.monitoring?'每 1 分钟一次 · 关闭浏览器仍继续':deep?'仅限隔离测试环境，不自动重复':target?'仅展开目标线程，核对关键进程身份':'只读进程摘要，不遍历线程')+'</small></div></div></div>'+
  processIncident(ctx)+
  ((ctx.trip||ctx.deferred)&&data?'<h3>进程、线程及 RSS 上次有效采样 · '+esc(stamp(data.stamp))+'（历史数据）</h3>':'')+

  '<div class="proc-summary">'+[
   ['进程',data?items.length:'—',ctx.trip||ctx.deferred?'历史可见进程':'本次可见进程','waypoints'],['线程',data?count:'—',summary?'进程报告数 · 未读取明细':'已读取 '+threads.length+' 条明细','git-branch'],['异常进程数',ctx.anomalies?.length??'—',ctx.trip?'本次告警 · 其余指标为历史值':ctx.deferred?'上次有效采样':data?.mode==='target'?'仅统计指定进程':'僵尸、死亡或关键进程异常','alert-triangle'],['RSS 合计',data&&items.every(p=>p.rss!=null)?processSize(totalRSS):'—','含共享页，非系统总内存','memory-stick']
  ].map(([name,value,note,i])=>'<article class="panel proc-stat"><span>'+icon(i)+name+'</span><strong>'+esc(value)+'</strong><small>'+note+'</small></article>').join('')+'</div>'+
  processAnomalies(ctx)+
  '<div class="proc-status-line" role="status" aria-live="polite"><span>'+icon('clock-3')+(data?esc(modes[data.mode]||'历史全量')+' · 最近数据 '+esc(stamp(data.stamp))+(data.cached?' · 服务器缓存':''):'尚无历史数据')+'</span>'+(data?'<span>耗时 '+esc(processNumber(data.elapsed,0))+' ms · '+esc(processSize(Number(data.bytes)/1024))+(data.exited?.length?' · 已跳过 '+esc(data.exited.length)+' 个已退出进程（PID '+esc(data.exited.join('、'))+'）':' · 未读到 '+esc(data.missed||0)+' 项')+'</span>':'')+'</div>'+
  (ctx.error?'<p class="proc-error" role="alert">'+esc(ctx.error)+(data?' · 下方保留上一次数据，不代表当前状态。':'')+'</p>':'')+
  (ctx.note?'<p class="proc-note">'+esc(ctx.note)+'</p>':'')+
  '<article class="panel proc-list-panel"><div class="proc-filters"><label class="proc-search" for="processSearch">'+icon('search')+'<input id="processSearch" type="search" placeholder="搜索进程名、线程名、PID 或 TID" value="'+esc(ctx.query)+'"></label><label class="proc-check"><input id="processTree" type="checkbox" '+(ctx.tree?'checked':'')+'>进程树</label></div><div id="processTable"></div></article>'+
  '<div class="proc-footnote">'+icon('info')+'<p>进程 CPU 需要两次有效采样，首次显示待采样，多线程进程可能超过 100%。摘要模式仅在三个关键进程均正常且身份核验通过时，允许跳过最多 3 个已退出的进程。普通漏读跳过本轮。仅关键进程消失、身份变化或进入 Z/X 状态时暂停并告警。</p></div>';
 ctx.root.querySelector('#processDevice').onchange=e=>{
  clearTimeout(ctx.timer);ctx.generation++;ctx.signature=null;ctx.note='';ctx.device=String(e.target.value);processSelected=ctx.device;chooseBmc(ctx.device);ctx.data=null;ctx.anomalies=null;ctx.error='';ctx.trip='';ctx.deferred='';ctx.mode='summary';ctx.targets=[];ctx.pid='';ctx.epoch=0;ctx.nextAt=0;ctx.expanded.clear();ctx.query='';renderProcesses(ctx);processRequest(ctx,'latest');
 };
 ctx.root.querySelector('#processMode').onchange=e=>{ctx.mode=e.target.value;ctx.error='';ctx.note='';renderProcesses(ctx)};
 if(target)ctx.root.querySelector('#processPid').onchange=e=>{ctx.pid=e.target.value;renderProcesses(ctx)};
 ctx.root.querySelector('#processSearch').oninput=e=>{ctx.query=e.target.value;renderProcessTable(ctx)};
 ctx.root.querySelector('#processTree').onchange=e=>{ctx.tree=e.target.checked;renderProcessTable(ctx)};
 renderProcessTable(ctx);icons();
}
function stopProcesses(){
 const ctx=processPage;if(!ctx)return;
 clearTimeout(ctx.cooldown);clearTimeout(ctx.timer);ctx.active=false;ctx.generation++;
}
function applySnapshot(ctx,data){
 const watch=data?.watch;
 ctx.monitoring=!!watch;
 ctx.anomalies=data?.anomalies??null;ctx.incident=data?.incident||null;ctx.data=data?.stamp?data:null;ctx.targets=data?.targets||[];
 ctx.trip=data?.trip||'';ctx.deferred=data?.deferred||watch?.note||'';
 ctx.epoch=data?.epoch||0;ctx.nextAt=Date.now()+(data?.remaining||0)*1000;
 if(watch){
  ctx.mode=watch.mode;ctx.pid=watch.pid?String(watch.pid):'';
  ctx.nextAt=watch.due*1000;
  ctx.note='服务器持续采样 · '+(ctx.nextAt>Date.now()?'预计下次采样 '+stamp(watch.due):'等待服务器调度');
 }else if(!ctx.targets.some(t=>String(t.pid)===ctx.pid))ctx.pid='';
 if(data?.needSummary){ctx.mode='summary';ctx.pid='';ctx.note='原进程身份已失效，请在新摘要中重新选择目标。'}
 if(ctx.trip)ctx.note='';
}
function pollHistory(ctx){
 clearTimeout(ctx.timer);
 if(!processCurrent(ctx)||document.hidden||!ctx.device)return;
 ctx.timer=setTimeout(()=>processRequest(ctx,'latest',true),ctx.monitoring?15000:60000);
}
async function processRequest(ctx,op,quiet=false){
 if(!processCurrent(ctx)||!ctx.device||ctx.loading)return;
 clearTimeout(ctx.timer);
 const generation=++ctx.generation,device=Number(ctx.device),request={op,device};
 if(op==='start'||op==='sample'){
  request.mode=ctx.mode;request.epoch=ctx.epoch;
  if(ctx.mode==='target'){
   request.pid=Number(ctx.pid);
   request.start=ctx.targets.find(row=>row.pid===request.pid)?.start;
  }
  if(ctx.mode==='deep')request.confirm=true;
 }
 if(op==='reset')request.confirm=true;
 if(!quiet){
  ctx.loading=op==='sample';ctx.historyLoading=!ctx.loading;ctx.error='';renderProcesses(ctx);
 }
 let paint=!quiet;
 try{
  const data=await api('processes',request);
  if(!processCurrent(ctx)||ctx.generation!==generation)return;
  const signature=JSON.stringify([data?.watch,data?.stamp,data?.trip,data?.deferred,data?.epoch,data?.incident?.stamp]);
  if(quiet&&signature===ctx.signature&&!ctx.error)return;
  paint=true;ctx.signature=signature;ctx.error='';ctx.note='';
  applySnapshot(ctx,data);
  if(op==='pause'&&!ctx.monitoring)ctx.note='服务器监控已暂停，已开始的采样可能仍会完成。';
  if(op==='reset')ctx.note='已确认业务正常，未启动监控。';
  ctx.expanded=new Set([...ctx.expanded].filter(pid=>(data?.processes||[]).some(p=>Number(p.pid)===pid)));
 }catch(e){
  paint=true;ctx.error=e.message+' · 请核实服务器上的监控状态。';
 }finally{
  if(processCurrent(ctx)&&ctx.generation===generation){
   ctx.historyLoading=false;ctx.loading=false;
   if(paint)renderProcesses(ctx);
   pollHistory(ctx);
  }
 }
}
function mountProcesses(){
 stopProcesses();page.innerHTML='<div id="processRoot"></div>';
 const ctx={root:$('#processRoot'),active:true,mode:'summary',pid:'',trip:'',targets:[],epoch:0,device:String(selectedBmc()?.id||""),generation:0,timer:null,monitoring:false,loading:false,historyLoading:false,data:null,error:'',note:'',query:'',tree:true,expanded:new Set()};processPage=ctx;
 if(!state.devices.some(d=>String(d.id)===ctx.device))ctx.device=String(state.devices[0]?.id||'');processSelected=ctx.device;
 ctx.root.addEventListener('click',e=>{
  const button=e.target.closest('[data-process]');if(!button||!processCurrent(ctx)||button.disabled)return;
  const action=button.dataset.process;
  if(action==='reset'&&confirm('已核实业务正常，确认清空进程身份基线？本次不会访问设备。')){ctx.mode='summary';return processRequest(ctx,'reset')}
  if(action==='sample'){
   if(ctx.mode==='deep'&&!confirm('仅限隔离测试环境。将读取所选设备全部进程和线程，可能短时增加负载。确认只执行一次？'))return;
   return processRequest(ctx,'sample');
  }
  if(action==='start'||action==='pause')return processRequest(ctx,action);
  if(action==='expand'){const pid=Number(button.dataset.pid);ctx.expanded.has(pid)?ctx.expanded.delete(pid):ctx.expanded.add(pid);renderProcessTable(ctx)}
 });
 renderProcesses(ctx);processRequest(ctx,'latest');
}
document.addEventListener('visibilitychange',()=>{
 const ctx=processPage;if(!ctx||!processCurrent(ctx))return;
 clearTimeout(ctx.timer);
 if(!document.hidden&&!ctx.loading&&!ctx.historyLoading)processRequest(ctx,'latest',true);
});
window.addEventListener('hashchange',()=>{if(view!=='processes')stopProcesses()});
