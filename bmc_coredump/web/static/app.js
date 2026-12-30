'use strict';
const $=s=>document.querySelector(s), page=$('#page'), dialog=$('dialog'), form=$('#form');
const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const icon=n=>'<i data-lucide="'+n+'"></i>';
const btn=(key,text,i='',cls='outline')=>'<button type="button" class="'+cls+'" data-act="'+key+'">'+(i?icon(i):'')+text+'</button>';
const nav={materials:["符号表管理","library"],analysis:['CoreDump 分析','file-search'],processes:['进程与线程','network'],home:['工作台','layout-dashboard'],devices:['设备管理','server'],memory:['内存泄漏','memory-stick'],allocations:['分配分析','layers'],growth:['函数趋势','activity'],survival:['存活分析','clock'],risk:['泄漏评分','chart-no-axes-combined'],archives:['历史快照','archive'],leaksettings:['监控配置','settings'],toolchains:['工具链管理','hammer'],realdebug:['进程管理与实机调试','terminal'],...phasePages,events:['事件记录','activity'],server:['BMC 资源','chart-no-axes-combined'],settings:['系统设置','settings-2']};
const names={online:'在线',offline:'离线',unknown:'待检查'};
const stamp=t=>t?new Date(t*1000).toLocaleString('zh-CN',{hour12:false}):'从未检查';
let state={devices:[],events:[],samples:[]},view='home',status='',group='',q='',modal='',current=null,timer;

function notify(text){$('#toast').textContent=text;clearTimeout(timer);timer=setTimeout(()=>$('#toast').textContent='',3500)}
function icons(){lucide.createIcons()}
function theme(mode){localStorage.setItem('theme',mode);applyPreference()}
const prefersDark=window.matchMedia('(prefers-color-scheme: dark)');
function applyPreference(){
 const mode=localStorage.getItem('theme')||'auto';
 document.body.classList.toggle('dark',mode==='dark'||(mode==='auto'&&prefersDark.matches));
 $('#theme').innerHTML=icon(document.body.classList.contains('dark')?'sun':'moon');
 document.querySelectorAll('#deskSettings [data-mode]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.mode===mode)));
 icons()
}
prefersDark.addEventListener('change',applyPreference);
applyPreference();
async function api(key,data){
 const upload=data instanceof FormData;
 const r=await fetch('/api/'+key,data?{method:'POST',headers:{'X-BMC':'1',...(upload?{}:{'Content-Type':'application/json'})},body:upload?data:JSON.stringify(data)}:{}).catch(()=>{throw Error('与诊断中心的连接中断，请核对操作结果后再试')});
 let json;
 try{json=await r.json()}catch{throw Error('服务返回异常（HTTP '+r.status+'），请检查连接和服务状态')}
 if(!r.ok)throw Error(json.error||'请求失败（HTTP '+r.status+'）');
 return json
}
async function refresh(force=false){
 const seq=++refreshSeq;
 try{const old=state.unread,next=await api('state');
 if(seq<refreshApplied)return;refreshApplied=seq;
 state=next;
 if(bmcSelected===0&&state.devices.length)chooseBmc(state.devices[0].id);
 const target=selectedBmc();
 if(target&&!selectionIP)chooseBmc(target.id);
 if(bmcSelected>0&&!target){
  wbDraft=null;stopMemory();stopProcesses();realPage=catalogPage=null;managedRequest=registrationRequest=null;
  if(dialog.open)dialog.close();
  if(deviceViews.has(view))page.replaceChildren();
  chooseBmc(null);
  notify('原设备已移除或地址已变更，请重新选择目标设备');
  force=true
 }
 if(old!=null&&state.unread>old)notify('有新告警，请查看告警通知');$('#live').className='ok';$('#live').textContent='平台已连接 · '+new Date().toLocaleTimeString('zh-CN',{hour12:false});
 if(!force&&document.activeElement?.id==='bmcPicker')return;
 if(!force&&view==='settings'&&$('#deskSettings')?.snapshot===JSON.stringify(state.platform))return;
 if(!force&&view==='home'){
  if(wbDraft||document.hidden)return;
  if($('#wb')&&!bmcError&&Date.now()-bmcData?.loaded<30000&&old===state.unread&&selectedBmc()?.id===bmcData?.id)return
 }
 if(force||!dialog.open){if(view==='devices'&&!force&&$('#table')){table()}else render()}}
 catch(e){if(seq<refreshApplied)return;refreshApplied=seq;$('#live').className='offline';$('#live').textContent='刷新失败 · 数据可能已过期';console.error(e)}
}
const empty=(i,t,sub,button='')=>'<div class="empty">'+icon(i)+'<h3>'+t+'</h3><p>'+sub+'</p>'+button+'</div>';
const header=(t,sub,actions='')=>'<div class="row head"><div><h1>'+t+'</h1><p>'+sub+'</p></div><div class="actions">'+actions+'</div></div>';
function stats(){
 return '<div class="cards">'+[['','全部设备','server'],['online','在线设备','circle-check'],['offline','离线设备','unplug'],['unknown','待检查','clock-3']].map(([id,label,i])=>'<button class="stat" data-act="filter:'+id+'"><div><span>'+label+'</span><b>'+state.devices.filter(d=>!id||d.status===id).length+'</b></div><div class="badge">'+icon(i)+'</div></button>').join('')+'</div>'
}
let selectionIP=localStorage.getItem("wbLastIP")||"",refreshSeq=0,refreshApplied=0;
let bmcPending=0,bmcSelected=Number(localStorage.getItem('wbLast'))||0,bmcData=null,bmcRequest=0,bmcBusy=false,bmcError='';
function selectedBmc(){
 return state.devices.find(d=>d.id===bmcSelected&&(!selectionIP||selectionIP===d.ip))
}
const deviceViews=new Set(['home','server','realdebug','processes','memory']);
function chooseBmc(id){
 const d=state.devices.find(x=>String(x.id)===String(id));
 if(id!=null&&!d)return false;
 const changed=bmcSelected!==d?.id||selectionIP!==d?.ip;
 bmcSelected=d?.id??-1;selectionIP=d?.ip||'';
 try{localStorage.setItem('wbLast',String(bmcSelected));localStorage.setItem('wbLastIP',selectionIP)}catch{}
 if(changed){
  bmcRequest++;bmcPending=0;bmcData=null;bmcError='';homeJump=null;
  leakSelection=leakFilter=null;allocPick=[];catalogMemoryTarget=null;
  processSelected=realSelected=d?String(d.id):'';
 }
 return true
}
function bmcRows(){
 const d=selectedBmc();
 return d&&bmcData?.id===d.id&&bmcData.ip===d.ip?bmcData.rows:[]
}
async function loadBmc(d,op='latest'){
 if(!d||bmcBusy)return;
 bmcPending=d.id;
 const request=++bmcRequest,sample=op!=='latest';
 bmcSelected=d.id;
 bmcError='';
 if(sample){bmcBusy=true;render()}
 try{
  if(sample){
   const r=await api('resources',{op,id:d.id});
   if(op==='sample'&&r.status!=='online')bmcError=r.details?.reason||'本次检查未取得资源数据'
  }
  const result=view==='home'?await api('workbench',{id:d.id}):await api('resources',{op:'latest',id:d.id});
  if(request===bmcRequest)bmcData={...result,id:d.id,checked:d.checked,loaded:Date.now()}
 }catch(e){if(request===bmcRequest)bmcError=e.message}
 finally{
  if(request===bmcRequest)bmcPending=0;
  if(sample)bmcBusy=false;
  if(request===bmcRequest&&['server','home'].includes(view)&&!wbDraft)render()
 }
}
function bmcSelector(d){
 return '<label class="bmc-picker">目标 BMC<select id="bmcPicker" '+(bmcBusy?'disabled':'')+'>'+state.devices.map(x=>'<option value="'+x.id+'" '+(x.id===d?.id?'selected':'')+'>'+esc(x.name&&x.name!==x.ip?x.name+' · '+x.ip:x.ip)+'</option>').join('')+'</select></label>'
}
function bmcSize(n){return n==null?'未采集':(n/1024).toFixed(1)+' MiB'}
function bmcPercent(v){return v==null?'未采集':Number(v).toFixed(1)+'%'}
function resources(){
 const s=bmcRows().at(-1),d=selectedBmc();
 if(!s)return empty('server',d?'暂无 BMC 资源记录':'尚未添加设备',bmcError||'请在 BMC 资源页查看采样状态');
 const bar=(name,value,color)=>'<div class="metric"><span>'+name+'</span><b>'+bmcPercent(value)+'</b></div><div class="bar"><i style="width:'+Math.max(0,Math.min(100,Number(value)||0))+'%;background:'+color+'"></i></div>';
 return '<p>'+esc(d.ip)+' · '+esc(stamp(s.time))+'</p>'+bar('CPU',s.cpu,'#3978f4')+bar('内存',s.ram,'#0cb39b')+
 '<p>总内存 '+bmcSize(s.total)+'　可用内存 '+bmcSize(s.free)+'　1 分钟负载 '+esc(s.load??'—')+'</p>'
}
let resourceHour=false;
function chart(key='cpu',hour=false){
 const rows=bmcRows(), points=[];
 rows.forEach((row,index)=>{
  if(hour&&row.time<rows.at(-1).time-3600)return;
  const value=row[key];
  if(Number.isFinite(value)&&Number.isFinite(row.time)&&value>=0&&value<=100)
   points.push({index,value,time:row.time});
 });
 if(!points.length)return empty('chart-line','暂无趋势数据','此设备尚无对应指标');
 const delta=Number((points.at(-1).value-points[0].value).toFixed(2));
 const values=points.map(p=>p.value),min=Math.min(...values),max=Math.max(...values);
 // Leave room for small changes without magnifying sub-percent noise.
 const step=[1,2,5,10,20].find(s=>Math.ceil(max/s)-Math.floor(min/s)<=5);
 const center=Math.round(((min+max)/step-5)/2)*step;
 const bottom=Math.max(0,Math.min(100-5*step,center,Math.floor(min/step)*step));
 const high=bottom+5*step;
 const segments=[],cuts=[];
 let slots=0;
 points.forEach((p,i)=>{
  const prev=points[i-1];
  // Scheduled samples are one minute apart. Reserve extra space at gaps.
  if(!prev||p.index!==prev.index+1||p.time<=prev.time||p.time-prev.time>180){
   segments.push([]);
   if(prev){cuts.push(slots+1);slots+=2}
  }
  p.slot=slots++;
  p.y=100*(high-p.value)/(high-bottom);
  segments.at(-1).push(p);
 });
 const x=slot=>slots===1?50:100*slot/(slots-1);
 let grid='',lines='',marks='',ticks='';
 for(let i=0;i<=5;i++)grid+='<div class="rt-grid" style="top:'+i*20+'%"><span>'+(high-i*step)+'%</span></div>';
 for(const slot of cuts)grid+='<i class="rt-cut" style="left:'+x(slot)+'%"></i>';
 for(const segment of segments){
  if(segment.length<2)continue;
  const coords=segment.map(p=>x(p.slot)+','+p.y).join(' ');
  lines+='<polygon fill="currentColor" opacity=".08" points="'+x(segment[0].slot)+',100 '+coords+' '+x(segment.at(-1).slot)+',100"/>'+
   '<polyline fill="none" stroke="currentColor" vector-effect="non-scaling-stroke" stroke-width="2" stroke-linejoin="round" points="'+coords+'"/>';
 }
 let lastLabel=-100;
 points.forEach((p,i)=>{
  const left=x(p.slot),date=new Date(p.time*1000),pad=n=>String(n).padStart(2,'0');
  const time=pad(date.getHours())+':'+pad(date.getMinutes());
  const text=esc(stamp(p.time))+' · '+bmcPercent(p.value);
  const align=left<30?'start':left>70?'end':'middle';
  marks+='<button type="button" data-point="'+key+'-'+p.time+'" class="rt-hit '+align+'" style="left:'+left+'%;width:'+Math.min(100,100/Math.max(1,slots-1))+'%;--y:'+p.y+'%" aria-label="'+text+'"><span>'+text+'</span></button>';
  if(i===0||i===points.length-1||(left-lastLabel>=21&&left<=79)){
   lastLabel=left;
   ticks+='<span class="rt-time '+(i===0||i===points.length-1?'edge':'')+'" style="left:'+left+'%">'+pad(date.getMonth()+1)+'/'+pad(date.getDate())+' '+time+'</span>';
  }
 });
 return '<div class="rt" style="--series:var(--'+(key==='cpu'?'blue':'green')+')">'+
  '<div class="rt-summary"><strong>'+bmcPercent(values.at(-1))+'</strong>最近值 <span>最低 '+bmcPercent(min)+'　最高 '+bmcPercent(max)+'</span></div>'+
  '<div class="rt-plot">'+grid+'<svg aria-hidden="true" viewBox="0 0 100 100" preserveAspectRatio="none">'+lines+'</svg>'+ticks+marks+'</div>'+
  '<div class="rt-delta">'+(points.length>1?'首末变化 <b>'+(delta>0?'+':'')+delta+' 个百分点</b> · 相隔 '+trendDuration(points.at(-1).time-points[0].time):'仅一个采样点，暂无变化量')+'</div>'+
  '<div class="rt-note">'+esc(selectedBmc().ip)+' · '+points.length+' 个采样点等距显示'+(cuts.length?' <b>┊ '+cuts.length+' 处断点</b>（缺值、时间异常或间隔超过 3 分钟）':'')+'</div></div>'
}
function bmcView(d){
 if(!d)return header('BMC 资源','')+empty('server','尚未添加 BMC','请先登记目标设备。',btn('nav:devices','设备管理'));
 const rows=bmcRows(),s=rows.at(-1),info=bmcData?.id===d.id?bmcData:null;
 const waiting=info?.due>Date.now()/1000,blocked=info?.protected;
 const watching=!!info?.enabled;
 const modeName=({summary:'资源与进程',target:'资源与指定线程',basic:'基础资源'})[info?.mode]||'基础资源';
 const toggle='<button class="primary" data-act="'+(watching?'bmcPause':'bmcStart')+'" '+(!info||bmcBusy||(!watching&&(blocked||!d.saved))?'disabled':'')+'>'+icon(watching?'pause':'play')+(watching?'暂停'+modeName+'监控':'开启基础监控')+'</button>';
 const actions=btn('bmcProcesses','进程监控设置','activity')+btn('bmcReload','刷新记录','refresh-cw')+'<button data-act="bmcSample" '+(!info||bmcBusy||watching||waiting||blocked||!d.saved?'disabled':'')+'>'+icon('activity')+'手动采样一次</button>'+toggle;
 const head=header('BMC 资源','手动采样和基础监控包含本地分区。定时监控每分钟一次，进程联合采样仅更新 CPU、内存等指标。',actions)+
 '<div class="panel box row bmc-top">'+bmcSelector(d)+'<strong>'+(watching?modeName+'监控中 · 每分钟一次':info?'监控已关闭':'正在读取状态')+'</strong><span>'+(s?esc(s.source)+' · '+esc(stamp(s.time))+(Date.now()/1000-s.time>300?' · 历史数据':''):'等待采样')+'</span></div>'+
 (!d.saved?'<p class="proc-note">请在设备管理中保存 SSH 连接信息后再采样。</p>':'')+
 (blocked?'<p class="proc-note">关键进程异常，监控暂停。'+btn('nav:processes','查看暂停原因','','link')+'</p>':waiting?'<p class="proc-note">'+(watching?'预计下次采样 ':'下次可采样时间 ')+esc(stamp(info.due))+'</p>':'')+
 (info?.pause?'<div class="proc-note"><strong>上次暂停记录'+(info.pause?.time?' · '+esc(stamp(info.pause.time)):' · 触发时间未记录')+'</strong><p>'+esc(info.note)+(info.pause?.cpu!=null?'；当时 CPU '+bmcPercent(info.pause.cpu):'')+(info.pause?.free!=null?'，可用内存 '+bmcSize(info.pause.free):'')+'</p><p>'+(info.pause?.legacy?'该记录由旧版规则触发。再次开启后，基础监控按连续 5 次超限判定。':'')+'下方卡片展示最近保存的数据，与暂停时刻可能不同。</p></div>':'')+
 (!info?.pause&&info?.note?'<p class="proc-note">'+esc(info.note)+'</p>':'')+
 (bmcError?'<p class="proc-error">'+esc(bmcError)+'</p>':'');
 const disk='<article id="diskPanel" class="panel box wb-purple"><h3>磁盘空间 · 本地挂载点</h3>'+wbDisk(info,true)+'</article>';
 if(!s)return head+disk+empty('chart-line',info?'暂无设备资源记录':'正在读取本地记录','页面不会自动连接设备。');
 const cards=[['CPU 使用率',bmcPercent(s.cpu),[s.arch,s.cores?s.cores+' 核':''].filter(Boolean).join(' · ')||'BMC 处理器'],
 ['内存使用率',bmcPercent(s.ram),'已用内存占比'],
 ['总内存',bmcSize(s.total),'系统可用总量 · MemTotal'],
 ['已用内存',bmcSize(s.total!=null&&s.free!=null?s.total-s.free:null),'总内存减去可用内存'],
 ['可用内存',bmcSize(s.free),'MemAvailable'],
 ['1 分钟平均负载',s.load??'—',s.loads?'5 分钟 '+s.loads[1]+' · 15 分钟 '+s.loads[2]:'5 / 15 分钟未采集']];
 const counts=s.mode?'<p class="proc-note">'+(s.processCount==null?'指定进程':'进程 '+esc(s.processCount)+' 个')+' · 异常 '+esc(s.abnormalCount)+' 个</p>':'';
 return head+counts+'<div class="cards bmc-metrics">'+cards.map(([k,v,n])=>'<article class="panel"><small>'+k+'</small><strong>'+esc(v)+'</strong><small>'+esc(n)+'</small></article>').join('')+'</div>'+
 '<div class="rt-range"><small>以最新记录为终点 · 最多 60 个采样点</small><div><button type="button" data-range="hour" aria-pressed="'+resourceHour+'">最近 1 小时</button><button type="button" data-range="all" aria-pressed="'+!resourceHour+'">最近 60 点</button></div></div>'+
 '<div class="bmc-charts">' +['cpu','ram'].map(k=>'<article class="panel"><h3>'+(k==='cpu'?'CPU':'内存')+' 使用率趋势</h3>'+chart(k,resourceHour)+'</article>').join('')+'</div>'+
 disk+'<div class="row head"><h2>最近采样</h2><small>采样时已运行 '+(s.uptime==null?'未采集':Math.floor(s.uptime/86400)+' 天 '+Math.floor(s.uptime%86400/3600)+' 小时 '+Math.floor(s.uptime%3600/60)+' 分钟')+'</small></div>'+
 listBox(['时间','来源','CPU','内存使用率','总内存','可用内存','1 分钟负载'],rows.slice(-10).reverse().map(r=>[stamp(r.time),esc(r.source),bmcPercent(r.cpu),bmcPercent(r.ram),bmcSize(r.total),bmcSize(r.free),esc(r.load??'—')]),'')
}
function events(limit=100){return state.events.length?'<div class="events">'+state.events.slice(0,limit).map(e=>'<div class="line">'+icon('circle-dot')+esc(e.message)+'<small>'+stamp(e.stamp)+'</small></div>').join('')+'</div>':empty('list-checks','暂无设备事件','添加、编辑和检查设备后，记录会显示在这里。')}
function rowActions(label,primary,other){
 return '<div class="row-actions">'+primary+'<details class="row-more"><summary aria-label="'+esc(label)+'的更多操作">更多'+icon('chevron-down')+'</summary><div>'+other+'</div></details></div>'
}
document.addEventListener('click',e=>{
 for(const item of document.querySelectorAll('.row-more[open]')){
  if(!item.contains(e.target))item.open=false
 }
});
document.addEventListener('keydown',e=>{
 if(e.key!=='Escape'||dialog.open)return;
 const item=e.target.closest('.row-more[open]');
 if(item){item.open=false;item.querySelector('summary').focus()}
});
let devicePage=1;
function deviceScope(){
 const select=$('#groups'),projects=[...new Set(state.devices.map(d=>d.project).filter(Boolean))];
 const key=JSON.stringify(projects);
 if(select.saved!==key){
  if(!projects.includes(group))group='';
  select.replaceChildren(new Option('所有项目',''),...projects.map(name=>new Option(name,name)));
  select.value=group;select.saved=key
 }
 const box=$('#deviceScope');
 const options=[['','全部'],...Object.entries(names)];
 const markup=options.map(([k,label])=>'<button type="button" data-status="'+k+'" aria-pressed="'+(status===k)+'">'+label+' <b>'+state.devices.filter(d=>!k||d.status===k).length+'</b></button>').join('');
 if(box.saved!==markup){box.innerHTML=markup;box.saved=markup}
 $('#deviceLimit').hidden=!homeJump;
}
function listing(devices){
 if(!devices.length)return empty('server',state.devices.length?'没有匹配的设备':'暂无设备',state.devices.length?'请调整关键词，或点击重置清除筛选。':'点击「添加设备」或批量导入设备。');
 const head=['设备 / IP','项目','状态','机型 / 版本','检查与采样','操作'];
 const rows=devices.map(d=>{
  const title=d.name||d.ip;
  const cells=[
   btn('detail:'+d.id,esc(title),'','link')+(title===d.ip?'':'<br><small>'+esc(d.ip)+'</small>'),
   esc(d.project||'未分组'),
   '<span class="pill '+d.status+'"><i class="dot"></i>'+names[d.status]+'</span>',
   esc(d.model||d.details.model||'—')+'<br><small>'+esc(d.version||d.details.version||'—')+'</small>',
   '检查　'+stamp(d.checked)+'<br><small>采样　'+(d.sampled?stamp(d.sampled):'暂无记录')+'</small>',
   rowActions(d.ip,btn('probe:'+d.id,'检查','','link')+btn('edit:'+d.id,'编辑','','link'),
    btn('hostkey:'+d.id,'SSH 主机密钥','key-round','link')+btn('remove:'+d.id,'移除','trash-2','link danger'))
  ];
  return '<tr>'+cells.map((html,i)=>'<td data-label="'+head[i]+'"><div>'+html+'</div></td>').join('')+'</tr>'
 });
 return '<div class="table"><table><thead><tr>'+head.map(x=>'<th scope="col">'+x+'</th>').join('')+'</tr></thead><tbody>'+rows.join('')+'</tbody></table></div>'
}
function table(){
 deviceScope();
 const rows=state.devices.filter(d=>(!homeJump||homeJump.device===d.id)&&(!status||status===d.status)&&(!group||group===d.project)&&[d.ip,d.name,d.project,d.model,d.version,d.details.model,d.details.version].join(' ').toLowerCase().includes(q.trim().toLowerCase()));
 const sort=$('#deviceSort').value;
 if(sort==='ip')rows.sort((a,b)=>a.ip.localeCompare(b.ip,'en',{numeric:true}));
 if(sort==='recent')rows.sort((a,b)=>(b.checked||0)-(a.checked||0));
 const pages=Math.max(1,Math.ceil(rows.length/25));
 devicePage=Math.min(devicePage,pages);
 const root=$('#table'),chunk=rows.slice((devicePage-1)*25,devicePage*25);
 const key=JSON.stringify([chunk,devicePage,pages,!!state.devices.length]);
 $('#total').textContent=rows.length+' / '+state.devices.length+' 台';
 if(root.renderKey===key)return;
 root.renderKey=key;root.innerHTML=listing(chunk);
 if(pages>1){
  root.insertAdjacentHTML('beforeend','<div class="device-pages"><button class="outline" id="prevDevice">上一页</button>'+devicePage+' / '+pages+'<button class="outline" id="nextDevice">下一页</button></div>');
  $('#prevDevice').disabled=devicePage===1;$('#nextDevice').disabled=devicePage===pages;
  $('#prevDevice').onclick=()=>{devicePage--;table();root.scrollIntoView({block:'start'})};
  $('#nextDevice').onclick=()=>{devicePage++;table();root.scrollIntoView({block:'start'})}
 }
 icons()
}
const navigationGroups=[
 ['资源监控',['server','processes']],
 ['CoreDump 分析',['captures','jobs','monitor','materials']],
 ['内存诊断',['memory','realdebug']],
 ['平台管理',['toolchains','alerts','events','settings']]
];
const helpFigures={
 home:'01',devices:'03',captures:'08',materials:'11',analysis:'15',
 jobs:'26',monitor:'28',alerts:'30',events:'32',server:'33',processes:'35',
 realdebug:'37',memory:'39',allocations:'42',growth:'44',survival:'45',
 risk:'46',archives:'47',leaksettings:'49',toolchains:'50',settings:'55'
};
function renderNavigation(){
 const menu=$('nav');
 if(!menu.children.length){
  const item=key=>btn('nav:'+key,key==='realdebug'?'进程管理':nav[key][0],nav[key][1],'');
  const short=innerHeight<(innerWidth<=900?790:710);
  menu.innerHTML=item('home')+item('devices')+navigationGroups.map(([title,keys])=>
   '<details'+(!short||keys.includes(view)?' open':'')+'><summary>'+title+icon('chevron-down')+'</summary>'+
   keys.map(item).join('')+'</details>').join('');
 }
 if(menu.dataset.view===view)return;
 menu.dataset.view=view;
 const figure=helpFigures[view];
 $('#helpLink').href=figure?'/help#fig'+figure:'/help';
 const previous=menu.querySelector('[aria-current]');
 if(previous){previous.removeAttribute('aria-current');previous.classList.remove('active')}
 const current=menu.querySelector('[data-act="nav:'+(view==='analysis'?'captures':Object.hasOwn(leakViews,view)?'memory':view)+'"]');
 current.classList.add('active');
 current.setAttribute('aria-current','page');
 const group=current.closest('details');
 if(group)group.open=true;
 current.scrollIntoView({block:'nearest'});
}
function renderResources(device){
 const html=bmcView(device),root=page.firstElementChild;
 if(root?.resourceMarkup===html)return;
 const active=document.activeElement;
 const same=root?.resourceDevice===device?.id&&page.contains(active);
 const key=same&&['data-range','data-volume','data-act','data-point','id'].find(k=>active.hasAttribute(k));
 const offsets=same?[...page.querySelectorAll('.table')].map(el=>[el.scrollLeft,el.scrollTop]):[];
 page.innerHTML=html;
 page.firstElementChild.resourceMarkup=html;
 page.firstElementChild.resourceDevice=device?.id;
 if(key){
  const value=active.getAttribute(key);
  const next=[...page.querySelectorAll('['+key+']')].find(el=>el.getAttribute(key)===value);
  next?.focus({preventScroll:true})
 }
 page.querySelectorAll('.table').forEach((el,i)=>{if(offsets[i])el.scroll(...offsets[i])})
}
function render(){
 if(view!=='home'){wbDraft=null;wbDrag=''}
 if(homeJump?.route!==view)homeJump=null;
 const device=selectedBmc();
 if(!['home','server'].includes(view)&&bmcData)bmcData.loaded=0;
 if(['home','server'].includes(view)&&device&&!wbDraft&&!bmcBusy&&!bmcError&&bmcPending!==device.id&&
    (bmcData?.id!==device.id||bmcData.checked!==device.checked||bmcData.ip!==device.ip||(view==='home'&&!bmcData.services)||Date.now()-bmcData.loaded>=(view==='home'?30000:10000)))loadBmc(device);
 renderNavigation();
 $('#crumb').textContent='BMC 诊断中心　/　'+nav[view][0];
 const add=btn('add','添加设备','plus','primary');
 if(view!=='memory')stopMemory();
 if(view!=='leaksettings')clearTimeout(leakTimer);
 if(view!=='processes')stopProcesses();
 if(state.total!=null&&!device&&state.devices.length&&deviceViews.has(view)){
  page.innerHTML=header(nav[view][0],'原设备已不可用，请重新选择。')+'<div class="panel box">'+bmcSelector(null)+'</div>';
  const sel=$('#bmcPicker');sel.prepend(new Option('请选择设备','',true,true));sel.value='';
  sel.onchange=()=>{if(sel.value&&chooseBmc(sel.value)){page.replaceChildren();render()}};
  icons();return
 }
 if(view==='materials'){if(!$('#materialPage'))mountMaterials()}else if(['captures','jobs','alerts','events'].includes(view)){if(state.total!=null)mountRecords()}else if(view==='analysis'){if(!$('#coreResult'))mountCore()}else if(view==='processes'){if(!$('#processRoot')&&state.total!=null)mountProcesses()}else if(view==='realdebug'){if(!$('#realRoot')&&state.total!=null)mountCatalog()}else if(view==='toolchains'){if(!$('#toolRoot'))mountTools()}else if(view==='archives'){if(!$('#archiveRoot')&&state.total!=null)mountArchives()}else if(view==='leaksettings'){if(!$('#leakSettings'))mountLeakSettings()}else if(['allocations','growth','survival','risk'].includes(view)){if($('#allocRoot')?.dataset.view!==view&&state.total!=null)mountAllocations()}else if(view==='memory'){if(!$('#memRoot')&&state.total!=null)mountMemory()}else if(Object.hasOwn(phasePages,view)){mountPlans()}else if(view==='home'){
 renderWorkbench(device,add);

 }else if(view==='devices'){
 page.innerHTML=header('设备管理','状态来自设备检查，超过 5 分钟显示待检查。资源采样单独记录，筛选不会连接设备。',btn('temp','临时连接','plug')+btn('import','批量导入','upload')+add)+'<div class="tools device-tools"><input aria-label="搜索设备" type="search" placeholder="搜索名称、IP、机型…"  id="search" value="'+esc(q)+'"><select id="groups" aria-label="项目"></select><select id="deviceSort" aria-label="设备排序"><option value="">默认排序</option><option value="ip">IP 升序</option><option value="recent">最近检查优先</option></select><button id="deviceReset" class="outline">重置</button></div><div class="desk-tabs"><div class="record-facets" id="deviceScope"></div><small id="deviceLimit" hidden>仅当前设备 · 重置可查看全部</small><small id="total" role="status"></small></div><div class="panel" id="table"></div>';
 function applyDeviceFilters(){
  homeJump=null;devicePage=1;q=$('#search').value;group=$('#groups').value;table()
 }
 $('#search').oninput=$('#groups').onchange=$('#deviceSort').onchange=applyDeviceFilters;
 $('#deviceScope').onclick=e=>{
  const b=e.target.closest('[data-status]');if(!b)return;
  if(homeJump)$('#search').value='';
  status=b.dataset.status;applyDeviceFilters();$('#deviceScope [aria-pressed=true]').focus({preventScroll:true})
 };
 $('#deviceReset').onclick=()=>{status=$('#search').value=$('#groups').value=$('#deviceSort').value='';applyDeviceFilters();$('#search').focus()};
 devicePage=1;table()
 }
 else if(view==='server')renderResources(device);
 else {
  page.innerHTML=header('系统设置','外观偏好仅保存在此浏览器，平台配置由服务器统一管理。')+
  '<div id="deskSettings"><div><section class="panel box"><h3>'+icon('palette')+' 界面主题</h3><div class="theme-options">'+
  [['auto','跟随系统','monitor'],['light','浅色','sun'],['dark','深色','moon']].map(([id,label,i])=>'<button data-mode="'+id+'"><span class="theme-swatch '+id+'"></span>'+icon(i)+label+'</button>').join('')+
  '</div></section><section class="panel box preferences"><h3>'+icon('shield-check')+' 访问与维护</h3><p>内网 HTTPS · 无登录访问 · 设备密码加密保存</p>'+
  '<p>离线分析不会开启设备监控。'+btn('nav:monitor','查看采集计划','arrow-up-right','link')+'</p>'+
  '<details><summary>升级与数据恢复</summary><p>在服务器终端使用新版离线包，替换地址和端口。升级会短暂中断网页。</p><pre>./dashboard check\n./dashboard upgrade 服务器内网IP 端口</pre>'+
  '<p>升级前自动备份并预演数据库迁移。恢复仅允许写入新目录。备份含密钥和现场文件，请勿分享。详见安装包 OPERATIONS.md。</p></details></section></div>'+platformSummary()+'</div>';
  $('#deskSettings').snapshot=JSON.stringify(state.platform);
  document.querySelectorAll('#deskSettings [data-mode]').forEach(b=>b.onclick=()=>theme(b.dataset.mode));
  applyPreference()
 }
 const diskPanel=$('#diskPanel');
 if(diskPanel)diskPanel.onclick=e=>{
  const target=e.target.closest('[data-volume]');
  if(target){diskChoices.set(device.id,target.dataset.volume);render()}
 };

 document.querySelectorAll('.rt-range button').forEach(button=>button.onclick=()=>{
  resourceHour=button.dataset.range==='hour';
  document.querySelectorAll('.rt-range button').forEach(b=>b.setAttribute('aria-pressed',String(b===button)));
  document.querySelectorAll('.bmc-charts article').forEach((panel,i)=>{
   panel.innerHTML=panel.querySelector('h3').outerHTML+chart(i?'ram':'cpu',resourceHour)
  });
  icons()
 });
 const picker=$('#bmcPicker');
 icons()
 if(picker)picker.onchange=()=>{if(chooseBmc(picker.value))render()};
}
function fields(items,d={}){
 return '<div class="fields">'+items.map(([k,label,ph])=>'<label>'+label+'<input autocomplete="off" name="'+k+'" placeholder="'+esc(ph)+'" value="'+esc(d[k]||'')+'" '+(k==='password'?'type="password" autocomplete="new-password" maxlength="256"':'maxlength="80"')+(['ip','user','confirm'].includes(k)?' required':'')+(modal==='edit'&&['ip','user'].includes(k)?' readonly':'')+'></label>').join('')+'</div>'
}
let dialogVersion=0;
function show(type,title,html,submit){
 dialogVersion++;
 dialog.dataset.kind=type;
 dialog.setAttribute('aria-labelledby','title');
 $('#form>.row button').setAttribute('aria-label','关闭弹窗');
 $('#form>.actions [data-act=close]').textContent=submit?'取消':'关闭';
 $('#submit').disabled=false;
 modal=type;$('#title').textContent=title;$('#fields').innerHTML=html;$('#error').textContent='';$('#submit').hidden=!submit;$('#submit').style.display=submit?'':'none';$('#submit').textContent=submit||'';if(!dialog.open)dialog.showModal();icons();
 $('#fields').scrollTop=0;
 if(['add','edit','temp','remove'].includes(type))$('#fields input:not([readonly])')?.focus({preventScroll:true})
}
let hostCheck;
function displayHostKey(id,r){
 const changed=r.status==='changed',fresh=r.status==='new';
 const label=changed?'密钥不匹配':fresh?'待核对':'已信任';
 const block=value=>'<p class="wrap"><code>'+esc(value)+'</code></p>';
 const content='<h3>'+esc(r.ip)+' · '+esc(r.algorithm)+'</h3>'+
  (changed?'<p class="danger">检测到指纹变化，已告警。请从设备控制台核实原因，平台未覆盖原记录。</p><p>此前指纹</p>'+r.previous.map(block).join(''):'')+
  '<p>当前指纹</p>'+block(r.fingerprint)+
  (fresh?'<p>请通过设备控制台或管理员核对上方指纹。确认有效期为 5 分钟，保存前会再次自动比对。</p>':
   changed?'':'<p>公钥与服务器信任记录一致。可返回设备列表检查连接。</p>');
 hostCheck=fresh?{id,ticket:r.ticket,fingerprint:r.fingerprint}:null;
 show(fresh?'trustkey':'detail','SSH 主机密钥 · '+label,content,fresh?'确认信任并保存':'')
}
async function inspectHost(d){
 const token={};hostCheck=token;
 show('detail','SSH 主机密钥','正在获取 '+esc(d.ip)+' 的公钥，不会发送密码…');
 try{
  const r=await api('hostkeys',{op:'inspect',id:d.id});
  if(dialog.open&&hostCheck===token)displayHostKey(d.id,r)
 }catch(err){if(dialog.open&&hostCheck===token)$('#error').textContent=err.message}
}
dialog.addEventListener('close',()=>{hostCheck=null});
function details(d){
 const x=d.details||{};
 return [['状态',names[d.status]],['地址',d.ip],['项目',d.project],['机型',d.model||x.model],['版本',d.version||x.version],['架构',x.arch],['运行时间',x.uptime!=null?Math.floor(x.uptime/60)+' 分钟':''],['CPU',x.cpu!=null?x.cpu+'%':''],['内存',x.ram!=null?x.ram+'%':''],['负载',x.load],['core_pattern',x.pattern],['SSH 会话 core 限制',x.limit],['检查结果',x.reason],['设备检查',stamp(d.checked)],['资源采样',d.sampled?stamp(d.sampled):'暂无记录']].filter(a=>a[1]!=null&&a[1]!=='').map(([k,v])=>'<div class="line"><span class="muted">'+k+'</span><div class="grow"></div>'+esc(v)+'</div>').join('')
}
function go(to){view=to;if(location.hash!=='#'+to)location.hash=to;render()}
window.onhashchange=()=>{view=Object.hasOwn(nav,location.hash.slice(1))?location.hash.slice(1):'home';render()};

document.addEventListener('click',async e=>{
 const b=e.target.closest('[data-act]');if(!b)return;
 const [a,id]=b.dataset.act.split(':');const d=state.devices.find(x=>x.id===Number(id));
 if(a==='clusters')return showClusters().catch(e=>notify(e.message));
 if(a==='binCore')return moveCore(Number(id),false).catch(err=>notify(err.message));
 if(a==='analyze')return openCore(id);
 if(a==='allCaptures'){homeJump=null;render();return}
 if(a==='bmcReload')return loadBmc(selectedBmc());
 if(a==='bmcSample')return loadBmc(selectedBmc(),'sample');
 if(a==='bmcProcesses'){processSelected=String(selectedBmc().id);location.hash='processes';return}
 if(a==='bmcStart'||a==='bmcPause')return loadBmc(selectedBmc(),a==='bmcStart'?'start':'pause');
 if(a.startsWith('alloc'))return allocationAction(a,id);
 if(a.startsWith('real'))return realAction(a,id);
 if(a.startsWith('tool'))return toolAction(a,id);
 if(a.startsWith('mem'))return memoryAction(a,id);
 if(['readiness','retryJob','selectAll','upload','collect','monitor','cancel','pause','ack','info','history','routes'].includes(a)){
 try{await phaseClick(a,id)}catch(err){notify(err.message)}return}
 if(a==='nav'||a==='filter'){q=group='';status=a==='filter'?id:'';go(a==='nav'?id:'devices');if(innerWidth<=900)document.body.classList.remove('compact');return}
 if(a==='theme')return theme(document.body.classList.contains('dark')?'light':'dark');
 if(a==='menu')return document.body.classList.toggle('compact');
 if(a==='full')return (document.fullscreenElement?document.exitFullscreen():document.documentElement.requestFullscreen()).catch(()=>notify('浏览器未允许全屏'));
 if(a==='close')return dialog.close();
 if(a==='template'){const link=document.createElement('a');link.href=URL.createObjectURL(new Blob(['\ufeffIP,名称,项目,机型,版本,账号,密码\r\n']));link.download='devices.csv';link.click();URL.revokeObjectURL(link.href);return}
 if(a==='hostkey')return inspectHost(d);
 if(a==='probe'){b.disabled=true;notify('正在检查 '+d.ip);try{const r=await api('probe',{id:d.id});await refresh(true);show('detail',d.name,details({...d,...r,checked:Date.now()/1000}))}catch(err){notify(err.message)}finally{b.disabled=false}return}
 current=d;modal=a;
 if(a==='import')show(a,'批量导入','<p>UTF-8 CSV 或 XLSX，最多 500 台，文件不超过 2 MB。重复 IP 会取消整批导入。文件中的密码为明文，请妥善保管。</p>'+btn('template','下载 CSV 模板','download','link')+'<div><input type="file" name="file" accept=".csv,.xlsx" required></div>','导入');
 if(a==='detail')show(a,d.name,details(d));
 if(a==='remove'){
  show(a,'移除设备','<div class="remove-note">'+icon('triangle-alert')+'<div><strong>'+esc(d.name||d.ip)+'</strong><p>将移除诊断中心保存的设备记录和凭据，不会操作 BMC。</p></div></div>'+fields([['confirm','输入 '+d.ip+' 确认移除','设备 IP 地址']]),'确认移除');
  const input=$('#fields input');
  input.oninput=()=>{$('#submit').disabled=input.readOnly||input.value!==d.ip};
  input.oninput()
 }
 if(['temp','add','edit'].includes(a)){
 const basic=[['ip','BMC 地址','内网 IPv4'],['user','SSH 账号','用户名'],['password','SSH 密码',d?.saved?'留空保留已加密密码':'输入密码']];
 const extra=[['name','设备名称','默认使用 IP'],['project','项目分组','可选，按工程或产品分组'],['model','机型','可选'],['version','固件版本','可选']];
 show(a,{temp:'临时连接',add:'添加设备',edit:'编辑设备'}[a],fields(a==='temp'?basic:[...extra,...basic],d||{user:state.platform.ssh_user})+'<p>'+(a==='temp'?'仅执行一次只读检查，不保存连接信息。':'保存不会连接设备。密码在服务器加密保存，页面不回显。')+'连接前请先核对 SSH 主机密钥。</p>',a==='temp'?'检查连接':'保存')
 }
});
dialog.onclose=()=>{if(dialog.open)return;$('#fields').replaceChildren()};
form.onsubmit=async e=>{
 e.preventDefault();const submittedVersion=dialogVersion;const f=new FormData(form),data=Object.fromEntries(f);$('#submit').disabled=true;
 try{
 if(modal==='registerManaged'){await registerManaged(data);return}
 if(modal==='managed'){await submitManaged(data);return}
 if(modal==='impact'||modal==='managedInfo')return;
 if(modal==='readiness'){await runReadiness(data);return}
 if(modal==='detail'){$('#tcDownload')?.click();return}
 if(modal==='trustkey'){
  const check=hostCheck;
  if(!check)throw Error('请重新获取 SSH 主机密钥');
  const r=await api('hostkeys',{op:'trust',...check});
  if(check===hostCheck&&dialog.open)displayHostKey(check.id,r);
  return
 }
 else if(modal==='toolPurge'){await submitTrash(data.confirm);return}
 else if(modal==='toolMove'){
  await api('toolchains',{op:data.op,id:data.id,confirm:'确认'});
  dialog.close();notify(data.op==='delete'?'构建版本已移入回收站':'已恢复构建版本');
  if(view==='toolchains')await mountTools();
  return
 }
 else if(modal==='catalogProfile'){await saveCatalog(data);if(dialogVersion===submittedVersion)dialog.close();return}
 else if(modal==='detachReal'){await detachReal();return}
 else if(modal==='realdebug'){
  const submitted=realTicket,formNode=$('#submit');
  try{
   await confirmReal(data.confirm);
   if(dialog.open&&modal==='realdebug'&&dialogVersion===submittedVersion&&!realTicket)dialog.close()
  }catch(err){if(realTicket===submitted&&dialogVersion===submittedVersion)$('#error').textContent=err.message}
  return
 }
 else if(modal==='upload'){const r=await uploadCore(f.get('source'),f.get('symbols'));savedFilters.captures={};homeJump=null;if(view==='captures')page.innerHTML='';notify(r.created?'已归档':'文件已存在');go('captures')}
 else if(['collect','monitor'].includes(modal)){data.ids=f.getAll('ids').map(Number);if(!data.ids.length)throw Error('请选择设备');await api(modal,data);savedFilters.jobs={};if(view==='jobs')page.innerHTML='';go(modal==='collect'?'jobs':'monitor')}
else if(modal==='temp'){const r=await api('probe',data);show('detail','临时检查结果',details({...r,ip:data.ip}));return}
 else if(modal==='import'){const r=await api('import',f);notify('已导入 '+r.count+' 台设备')}
 else if(modal==='remove'){if(form.elements.confirm.readOnly)return;if(data.confirm!==current.ip)throw Error('请输入完整的设备 IP');form.elements.confirm.readOnly=true;await api('remove',{...data,id:current.id});notify('已移除设备')}
 else {await api('save',{...data,id:current?.id});notify('设备已保存')}
 dialog.close();await refresh(true)
 }catch(err){if(dialogVersion===submittedVersion)$('#error').textContent=err.message}finally{if(dialogVersion===submittedVersion){
  if(modal==='remove'&&form.elements.confirm)form.elements.confirm.readOnly=false;
  $('#submit').disabled=modal==='remove'&&form.elements.confirm?.value!==current?.ip
 }}
};
view=Object.hasOwn(nav,location.hash.slice(1))?location.hash.slice(1):'home';render();refresh();setInterval(refresh,5000);

function platformSummary(){
 const p=state.platform;
 if(!p)return '';
 const rows=[['设备网段',p.networks.join('、')],['默认采集目录',p.default_core],
  ['允许采集的目录',p.core_roots.join('、')],['关键进程',p.critical_processes.join('、')||'未指定'],
  ['默认 mleak 端口',p.mleak_ports[0]]];
 return '<article class="panel box"><h3>'+icon('sliders-horizontal')+' 当前平台配置 <small>只读</small></h3>'+rows.map(([k,v])=>
  '<div class="line">'+k+'<div class="grow"></div><code>'+esc(v)+'</code></div>').join('')+
  '<p>服务器管理员可修改 platform.json。离线工程和符号目录在 core-analysis.json 中配置。</p></article>'
}
