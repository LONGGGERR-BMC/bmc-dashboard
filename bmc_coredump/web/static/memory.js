'use strict';
let catalogMemoryTarget=null;
let memTimer, memRequest, memGeneration=0, memReport, memRange='recent';
const memAPI=data=>api('memory',data);
function memStatus(text,kind='idle'){
 const status=$('#memStatus');
 if(!status)return;
 $('#memRoot [data-act="memStop"]').disabled=!memRequest;
 status.dataset.kind=kind;status.textContent=text;
 $('#memRoot [data-act="allocCapture"]').disabled=kind!=='online'
}
function stopMemory(){
 clearTimeout(memTimer);memGeneration++;memRequest=null;
}
function memSize(n){
 if(n==null)return '—';
 const i=Math.min(4,Math.floor(Math.log2(Math.max(1,Math.abs(n)))/10));
 return +(n/1024**i).toFixed(2)+' '+['B','KiB','MiB','GiB','TiB'][i]
}
function memChart(rows,index,title,color,gap){
 const points=rows.map(r=>[r[0],r[index]*(index===2?1024:1)]);
 const parts=trendParts(points,gap),ys=points.map(p=>p[1]);
 const min=Math.min(...ys),max=Math.max(...ys),delta=ys.at(-1)-ys[0];
 const span=Math.max(max-min,max*.01,1),low=Math.max(0,(min+max-span)/2);
 const x=i=>ys.length===1?50:100*i/(ys.length-1),y=v=>95-90*(v-low)/span;
 const graph=parts.map(group=>group.length===1?
  '<circle cx="'+x(group[0].i)+'" cy="'+y(group[0].v)+'" r=".8" fill="currentColor"/>':
  '<polyline fill="none" stroke="currentColor" vector-effect="non-scaling-stroke" stroke-width="2" points="'+group.map(p=>x(p.i).toFixed(3)+','+y(p.v).toFixed(3)).join(' ')+'"/>').join('');
 return '<article class="panel mem-series" style="--series:'+color+'"><div class="row"><h3>'+title+'</h3><b>'+memSize(ys.at(-1))+'</b></div>'+
 '<p>最低 '+memSize(min)+'　最高 '+memSize(max)+'</p>'+
 '<div class="mem-graph"><svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">'+graph+'</svg><i></i></div>'+
 '<div class="row"><small>'+stamp(points[0][0])+'</small><small>'+stamp(points.at(-1)[0])+'</small></div>'+
 '<p>'+(rows.length<2?'单点记录':'首末变化 <strong>'+(delta>0?'+':'')+memSize(delta)+'</strong>')+(parts.length>1?' · '+(parts.length-1)+' 处间断':'')+'</p></article>'
}
function memoryTrends(rows){
 if(!rows.length)return '<p>此区间尚无采样</p>';
 const dt=rows.slice(1).map((r,i)=>r[0]-rows[i][0]).filter(v=>v>0).sort((a,b)=>a-b);
 const gap=dt.length>=2?3*dt[Math.floor((dt.length-1)/2)]:Infinity;
 return '<div class="memPlots">'+memChart(rows,1,'未释放内存','var(--blue)',gap)+memChart(rows,2,'常驻内存 RSS','var(--green)',gap)+'</div>'+
 '<div class="mem-scrub"><output id="memReading"></output><input type="range" id="memIndex" aria-label="选择两张图的共同采样点" min="0" max="'+(rows.length-1)+'" value="'+(rows.length-1)+'" '+(rows.length===1?'disabled':'')+'><small>拖动或按方向键对照同一采样点。时间倒退、重复或间隔超过中位间隔的 3 倍时断开。首末差值可能跨会话。</small></div>'
}
function bindMemoryTrends(rows){
 const input=$('#memIndex');if(!input)return;
 function point(i){
  const r=rows[i],text=stamp(r[0])+'　未释放 '+memSize(r[1])+'　RSS '+memSize(r[2]*1024);
  input.value=i;input.setAttribute('aria-valuetext',text);
  $('#memReading').textContent=(i+1)+' / '+rows.length+'　'+text;
  $('#memOutput').style.setProperty('--cursor',(rows.length===1?50:100*i/(rows.length-1))+'%')
 }
 input.oninput=()=>point(Number(input.value));
 for(const graph of document.querySelectorAll('#memOutput .mem-graph')){
  graph.onpointermove=graph.onclick=e=>{
   const box=graph.getBoundingClientRect();
   point(Math.round(Math.max(0,Math.min(1,(e.clientX-box.left)/box.width))*(rows.length-1)))
  }
 }
 point(rows.length-1)
}
function drawMemory(){
 const d=memReport,s=d.stats,r=d[memRange],last=r.at(-1);
 const cards=[['未释放内存',memSize(s?s.live_bytes:last?.[1])],['常驻内存 RSS',memSize(s?s.vm_rss_kb*1024:last?last[2]*1024:null)],
 ['未释放块',s?s.live_blocks:'—'],['会话净增长 / 分钟',memSize(d.rate)]];
 $('#memOutput').innerHTML='<div class="cards">'+cards.map(([k,v])=>'<div class="stat"><div><span>'+k+'</span><b>'+v+'</b></div></div>').join('')+'</div>'+
 '<div class="row head"><div><h3>'+(s?esc(s.proc)+' · PID '+s.pid+' · 未跟踪 '+s.untracked:(d.proc?esc(d.proc)+' · PID '+d.pid:'离线历史'))+'</h3><p>'+r.length+' 个样本 · 按采样顺序展示'+(s?' · 趋势更新于 '+stamp(d.sampled):'')+'</p></div><div class="actions">'+
 ['recent','long'].map((k,i)=>btn('memRange:'+k,i?'长期趋势':'近期趋势','',memRange===k?'primary':'outline')).join('')+'</div></div>'+
 memoryTrends(r)+
 '<p>未释放内存可能包含缓存和常驻对象，不能单独证明泄漏。净增长按当前进程最近最多 7 个样本计算，会话未知或样本不足时显示 —。</p>'
 bindMemoryTrends(r)
}
async function pollMemory(){
 clearTimeout(memTimer);
 if(!memRequest||document.hidden||view!=='memory')return;
 const token=++memGeneration;
 try{
  const d=await (memRequest.op==='monitor'?api(memRequest.service==='MCTPMain'?'realdebugmctp':'realdebug',Object.fromEntries(Object.entries(memRequest).filter(([k])=>k!=='service'))):memAPI(memRequest));
  if(token!==memGeneration)return;
  if(memRequest.port&&$('#memMode').value==='auto'){
   const previous=knownPorts(memDevice()).get(memRequest.port);
   if(previous&&previous!==d.stats.proc+' · PID '+d.stats.pid){
    memConnected(memRequest,d.stats);memClear();
    memStatus('此端口的进程或 PID 已变化，请确认新进程后重新点击「实时查看」。','error');return
   }
  }
  memConnected(memRequest,d.stats);leakRemember(memRequest,d.stats,d.address);memReport=d;drawMemory();memStatus('mleak 已连接 · '+d.stats.proc+' · PID '+d.stats.pid+' · 统计更新于 '+stamp(d.checked),'online')
 }catch(e){
  if(token!==memGeneration)return;
  memStatus('mleak 未连接 · '+e.message+(memReport?' 下方为上次结果。':''),'error');
  if(!memReport){
   $('#memOutput').innerHTML=empty('unplug','未获取到设备数据','请核对所选进程是否仍在运行，或在高级设置中指定已有服务端口。');
   icons()
  }
 }
 if(token===memGeneration)memTimer=setTimeout(pollMemory,15000)
}
document.addEventListener('visibilitychange',()=>{
 if(document.hidden){clearTimeout(memTimer);memGeneration++}else if(memRequest)pollMemory()
});
let memSessions=new Map(),memKnown=new Map();
function memDevice(){
 return state.devices.find(d=>String(d.id)===$('#memSource').value)
}
function memKey(d){return 'mleak:ports:'+d.id+':'+d.ip}
function validMemPort(p){return Number.isInteger(p)&&state.platform.mleak_ports.includes(p)}
function knownPorts(d){
 const key=memKey(d);
 if(!memKnown.has(key)){
  let rows=[];
  try{rows=JSON.parse(localStorage.getItem(key)||'[]')}catch{}
  memKnown.set(key,new Map(Array.isArray(rows)?rows.filter(r=>Array.isArray(r)&&validMemPort(r[0])&&typeof r[1]==='string'):[]))
 }
 return memKnown.get(key)
}
function memProcesses(selected){
 const d=memDevice(),box=$('#memProcess'),mode=$('#memMode');
 box.replaceChildren();
 mode.disabled=!d;
 if(!d){box.add(new Option('按服务识别','source'));box.disabled=true;return}
 for(const session of memSessions.get(d.id)||[])box.add(new Option(session.service,session.service==='IPMIMain'?'ssh':'sshMctp'));
 for(const [port,name] of knownPorts(d))box.add(new Option(name,String(port)));
 if(!box.length)box.add(new Option('连接后识别','auto'));
 if(selected)box.value=selected;
 if(!box.value)box.selectedIndex=0;
 box.disabled=false;
}
function memClear(){
 stopMemory();memReport=null;$('#memFiles').value='';
 $('#memOutput').textContent='';
 memStatus('待连接 · 点击「实时查看」读取当前进程')
}
function memTarget(){
 memClear();$('#memMode').value='auto';$('#memPort').value=state.platform.mleak_ports[0];
 memProcesses();$('#memPortField').hidden=true;
}
function memRoute(){
 const d=memDevice(),process=$('#memProcess').value;
 if(!d){
  const value=$('#memSource').value;
  if(!value.startsWith('s:'))throw Error('请先选择已登记设备或服务');
  return {op:'live',source:value.slice(2)}
 }
 const manual=$('#memMode').value==='direct';
 if(!manual&&process==='auto'&&$('#memSource').dataset.unavailable==='yes')throw Error('无法确认设备会话，请刷新页面或指定直连端口');
 if(!manual&&['ssh','sshMctp'].includes(process))return {op:'monitor',device:d.id,...(process==='sshMctp'?{service:'MCTPMain'}:{})};
 const port=manual?Number($('#memPort').value):process==='auto'?state.platform.mleak_ports[0]:Number(process);
 if(!validMemPort(port))throw Error('请选择已配置的 mleak 端口');
 return {op:'live',device:d.id,port}
}
function memConnected(req,stats){
 const d=memDevice();
 if(!d||req.device!==d.id||!req.port)return;
 const ports=knownPorts(d),name=stats.proc+' · PID '+stats.pid;
 const changed=ports.get(req.port)!==name;
 if(changed){
  ports.set(req.port,name);
  try{localStorage.setItem(memKey(d),JSON.stringify([...ports]))}catch{}
 }
 if(changed||$('#memProcess').disabled||$('#memProcess').value!==String(req.port))memProcesses(String(req.port));
 $('#memMode').value='auto';$('#memPortField').hidden=true;
}
async function memoryList(){
 const root=$('#memRoot');
 const [d,debug]=await Promise.all([memAPI({op:'list'}),Promise.all(['realdebug','realdebugmctp'].map((route,i)=>api(route,{op:'state'}).then(r=>r.states.map(s=>({...s,service:i?'MCTPMain':'IPMIMain'}))).catch(()=>null))).then(rows=>({partial:rows.some(r=>r===null),states:rows.filter(Boolean).flat()}))]);
 if(root!==$('#memRoot'))return;
 memSessions=new Map();
 for(const s of debug?.states||[])if(s.phase==='debug'&&s.current){if(!memSessions.has(s.device))memSessions.set(s.device,[]);memSessions.get(s.device).push(s)}
 const source=$('#memSource'),old=source.value||String(selectedBmc()?.id||leakSelection?.source||'');
 source.dataset.unavailable=debug&&!debug.partial?'no':'yes';
 source.replaceChildren();
 for(const x of state.devices)source.add(new Option(x.name&&x.name!==x.ip?x.name+' · '+x.ip:x.ip,String(x.id)));
 if(d.sources.length){
  const group=document.createElement('optgroup');group.label='预配置服务';
  for(const name of d.sources)group.append(new Option(name,'s:'+name));
  source.append(group)
 }
 if(!source.length)source.add(new Option('请先添加设备',''));
 if(old)source.value=old;
 if(source.selectedIndex<0)source.selectedIndex=0;
 memTarget();
 if(leakSelection?.source===source.value)memProcesses(leakSelection.process);
 if(!debug||debug.partial)memStatus('会话信息读取失败，请刷新页面后重试。可在高级设置中指定直连端口。','error');
 memFileOptions(d.files)
}
function memFileOptions(files){
 const list=$('#memFiles');
 list.replaceChildren(new Option('已导入记录（'+files.length+'）',''));
 for(const row of files)list.add(new Option(row.name+' · '+stamp(row.stamp),row.id))
}
async function followCatalogMemory(target,root){
 const d=state.devices.find(x=>x.id===target.device&&x.ip===target.ip);
 if(!d||!validMemPort(target.port))throw Error('设备或端口已变更，请刷新进程列表');
 $('#memSource').value=String(d.id);
 memTarget();
 const token=memGeneration;
 memStatus('正在核对 '+target.name+' · PID '+target.pid);
 const check=await memAPI({op:'check',device:d.id,ip:d.ip,proc:target.name,pid:target.pid,port:target.port});
 if(root!==$('#memRoot')||token!==memGeneration)return;
 if(!check.matched||check.pid!==target.pid||check.proc!==target.name)throw Error('进程实例已变化，已停止连接。请刷新进程列表。');
 knownPorts(d).set(target.port,target.name+' · PID '+target.pid);
 memProcesses(String(target.port));
 return memoryAction('memStart')
}
async function mountMemory(){
 const target=catalogMemoryTarget;catalogMemoryTarget=null;
 stopMemory();memReport=null;
 page.innerHTML='<div id="memRoot">'+header('内存泄漏','点击实时查看后连接已有 mleak 服务。统计每 15 秒更新，趋势每分钟更新。',btn('memImport','导入历史','upload'))+leakTabs()+
 '<div class="panel box"><div class="tools"><label>目标设备 <select id="memSource"></select></label><label>监控进程 <select id="memProcess"></select></label>'+btn('memStart','实时查看','play','primary')+btn('memStop','暂停','pause')+btn('allocCapture','采集明细','camera')+'<select id="memFiles" aria-label="离线历史"></select><input hidden type="file" accept=".json,.jsonl" id="memFile"></div><p id="memStatus" role="status">正在读取设备列表…</p>'+
 '<details><summary>高级设置</summary><p>自动模式优先使用已核验会话，未登记进程时使用 '+state.platform.mleak_ports[0]+'。添加其他进程时，指定其服务端口后点击「实时查看」。连接成功后本浏览器会记住该进程。</p><div class="tools"><label>连接方式 <select id="memMode"><option value="auto">自动选择</option><option value="direct">指定直连端口</option></select></label><label id="memPortField" hidden>端口 <input id="memPort" type="number" value="'+state.platform.mleak_ports[0]+'"> 可用端口 '+state.platform.mleak_ports.join("、")+'</label></div></details></div>'+
 '<div id="memOutput"></div></div>';
 memStatus('正在读取设备列表…');
 $('#memSource').onchange=()=>{if(memDevice())chooseBmc(memDevice().id);leakSelection=leakFilter=null;allocPick=[];memTarget()};
 $('#memProcess').onchange=()=>{
  leakSelection=leakFilter=null;allocPick=[];
  const running=!!memRequest;
  memClear();$('#memMode').value='auto';$('#memPortField').hidden=true;
  if(running)memoryAction('memStart')
 };
 $('#memMode').onchange=()=>{
  leakSelection=leakFilter=null;allocPick=[];
  memClear();
  const direct=$('#memMode').value==='direct';
  $('#memPortField').hidden=!direct;
  $('#memProcess').disabled=direct;
  if(direct)memStatus('指定端口后点击「实时查看」，连接成功后自动识别进程')
 };
 $('#memPort').oninput=memClear;
 $('#memFiles').onchange=()=>{if($('#memFiles').value)memoryAction('memOpen')};
 $('#memFile').onchange=()=>memoryAction('memRead');
 const root=$('#memRoot');
 const controls=root.querySelectorAll('button[data-act^="mem"],select,input');
 controls.forEach(el=>el.disabled=true);
 try{
  await memoryList();
  if(target&&root===$('#memRoot'))return await followCatalogMemory(target,root);
  if(root===$('#memRoot')&&homeJump?.file&&memDevice()?.id===homeJump.device){
   $('#memFiles').value=String(homeJump.file);
   if($('#memFiles').value)await memoryAction('memOpen')
  }
 }catch(e){if(root===$('#memRoot'))memStatus(e.message,'error')}
 finally{
  if(root===$('#memRoot')){
   controls.forEach(el=>el.disabled=false);
   $('#memRoot [data-act="memStop"]').disabled=!memRequest;
   $('#memMode').disabled=$('#memProcess').disabled=!memDevice()
  }
 }
}
async function memoryAction(action,id){
 if(action==='memRange'){memRange=id;drawMemory();return}
 if(action==='memImport'){$('#memFile').value='';$('#memFile').click();return}
 stopMemory();
 const token=memGeneration;
 memStatus('正在读取…');
 if(action==='memStop'){memStatus(memReport?'mleak 已暂停 · 下方保留上次读取结果':'mleak 未连接 · 请点击「实时查看」');return}
 try{
  memRange='recent';
  if(action==='memStart'){
   memRequest=memRoute();memReport=null;
   $('#memFiles').value='';$('#memOutput').textContent='';memStatus('正在连接 mleak…');return pollMemory()
  }
  let fileId=Number($('#memFiles').value);
  if(action==='memRead'){
   const f=$('#memFile').files[0];if(!f)return;
   if(f.size>1048576)throw Error('请选择 1 MiB 以内的 JSON 文件');
   fileId=(await memAPI({op:'import',name:f.name,text:await f.text()})).id;
   if(token!==memGeneration)return;
   const files=await memAPI({op:"list"});
   if(token!==memGeneration)return;
   memFileOptions(files.files)
  }
  const d=await memAPI({op:'open',id:fileId});
  if(token!==memGeneration)return;
  $('#memFiles').value=fileId;memReport=d;if(!d.recent.length)memRange='long';
  memStatus('离线查看 · '+$('#memFiles').selectedOptions[0].textContent);drawMemory()
 }catch(e){if(token===memGeneration)memStatus('读取已停止 · '+e.message,'error')}
}
