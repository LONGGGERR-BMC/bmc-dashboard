const phasePages={monitor:['自动监控','radio'],jobs:['采集任务','list-checks'],captures:['现场文件','folder-archive'],alerts:['告警通知','bell']};
const jobStatus={queued:'排队中',running:'采集中',done:'已完成',failed:'失败',deferred:'已延后',cancelled:'已停止'};
function phaseButtons(){
 return btn('clusters','崩溃聚类','layers')+btn('nav:materials','资料与回收站','archive')+btn('readiness','环境检查','clipboard-check')+btn('upload','上传现场','upload')+btn('collect','SSH 采集','download','primary')
}
function activity(){
 const watching=(state.monitors||[]).filter(m=>m.enabled).length;
 const running=(state.jobs||[]).filter(j=>['queued','running'].includes(j.status)).length;
 return '<div class="toolbar panel">'+[['monitor','监控中',watching,'radio'],['jobs','待处理任务',running,'list-checks'],['captures','现场文件',state.total||0,'folder-archive'],['alerts','未确认告警',state.unread||0,'bell']].map(([key,name,n,i])=>btn('nav:'+key,name+' <b>'+n+'</b>',i,key==='alerts'&&n?'danger':'')).join('')+'</div>'
}
function listBox(head,rows,zero){
 return '<div class="panel box">'+(rows.length?'<div class="table"><table><thead><tr>'+head.map(h=>'<th>'+h+'</th>').join('')+'</tr></thead><tbody>'+rows.map(row=>'<tr>'+row.map((x,i)=>'<td data-label="'+esc(head[i])+'"><div>'+x+'</div></td>').join('')+'</tr>').join('')+'</tbody></table></div>':zero)+'</div>'
}
function mountPlans(){
 let root=$('#planList');
 if(!root){
  page.innerHTML=header('自动监控','Core 采集计划 · 单连接串行执行，失败后按计划退避。查看此页不会发起检查。',
   btn('readiness','环境检查','clipboard-check')+btn('monitor','新建监控','plus','primary'))+
   '<div class="desk-tabs"><div class="record-facets" id="planScope"></div><input id="planQuery" aria-label="搜索监控计划" type="search" placeholder="设备、IP、路径或进程"><small id="planCount" role="status"></small></div><div id="planList"></div>';
  root=$('#planList');
  root.scope='all';
  $('#planQuery').oninput=mountPlans;
  $('#planScope').onclick=e=>{
   const b=e.target.closest('[data-plan]');if(!b)return;
   root.scope=b.dataset.plan;mountPlans();
   $('#planScope [aria-pressed=true]').focus({preventScroll:true})
  };
  root.onclick=e=>{
   const b=e.target.closest('[data-plan-detail]');if(!b)return;
   const m=state.monitors.find(x=>x.device===Number(b.dataset.planDetail));if(!m)return;
   show('detail','采集计划 · '+m.ip,'<dl class="record-info"><div><dt>扫描范围</dt><dd>'+scanLabel(m.path)+'</dd></div><div><dt>目标进程</dt><dd>'+esc(m.process||'未指定')+'</dd></div><div><dt>上次检查</dt><dd>'+stamp(m.checked)+'</dd></div></dl><h3>完整检查结果</h3><pre class="record-text">'+esc(m.note||'等待检查')+'</pre>')
  }
 }
 const all=state.monitors||[],term=$('#planQuery').value.trim().toLowerCase();
 const devices=new Map(state.devices.map(d=>[d.id,d.name]));
 const tabs=[['all','全部',()=>true],['on','已启用',m=>m.enabled],['off','已暂停',m=>!m.enabled]];
 const matches=tabs.find(t=>t[0]===root.scope)[2];
 const rows=all.filter(m=>matches(m)&&[devices.get(m.device),m.ip,m.path,m.process,scanLabel(m.path)].join(' ').toLowerCase().includes(term));
 const key=JSON.stringify([all,[...devices],term,root.scope]);if(root.saved===key)return;
 $('#planScope').innerHTML=tabs.map(([id,label,test])=>'<button data-plan="'+id+'" aria-pressed="'+(root.scope===id)+'">'+label+' <b>'+all.filter(test).length+'</b></button>').join('');
 $('#planCount').textContent=rows.length+' / '+all.length+' 项';
 root.innerHTML=listBox(['设备 / 范围','计划 / 限速','上次检查','下次检查','操作'],rows.map(m=>{
  const stats=m.stats||{},name=devices.get(m.device);
  const sample=stats.time?btn('history:'+m.device,stats.free==null?'查看历史':'负载 '+esc(stats.load)+' · 可用 '+Math.round(stats.free/1024)+' MiB','','link'):'';
  const proc=m.process?esc(m.process)+(stats.time?' · '+(stats.pids?.length?'PID '+esc(stats.pids.join(', ')):'未运行'):''):'';
  return [
   '<b>'+esc(name||m.ip)+'</b>'+(name&&name!==m.ip?'<small>'+esc(m.ip)+'</small>':'')+'<small>'+scanLabel(m.path)+'</small><small>'+proc+'</small>',
   '<span class="pill '+(m.enabled?'online':'unknown')+'"><i class="dot"></i>'+(m.enabled?'已启用':'已暂停')+'</span> 每 '+m.interval+' 秒<small>'+esc(m.start===m.end?'全天':m.start+' – '+m.end)+' · '+m.rate+' KiB/s</small>',
   '<span class="plan-note">'+esc((m.note||'等待检查').split('\n')[0])+'</span><small>'+stamp(m.checked)+'</small>'+sample,
   m.enabled?(m.due?stamp(m.due):'待调度'):'—',
   '<button class="link" data-plan-detail="'+m.device+'">详情</button>'+btn('monitor:'+m.device,m.enabled?'编辑':'恢复','','link')+(m.enabled?btn('pause:'+m.device,'暂停','','link danger'):'')
  ]
 }),all.length?empty('search','没有匹配的计划','请切换状态或调整搜索条件。'):empty('radio','还没有监控计划','只有手动启用后，服务器才会定期检查指定设备。',btn('monitor','选择设备','plus','link')));
 root.saved=key;icons()
}
let recordRows=[],recordRefresh=null;
const savedFilters={};
function jobLabel(j){
 return j.status==='deferred'?(j.kind==='手动'?'已停止 · 需重提':'已延后'):jobStatus[j.status]||'未知'
}
function deliveryBadge(a){
 const label=a.delivery||'待投递';
 return '<span class="pill '+(label.includes('失败')?'offline':label==='已发送'?'online':'')+'">'+esc(label)+'</span>'+
  (a.retry?'<small class="retry-at">计划重试 '+stamp(a.retry)+'</small>':'')
}
function recordDetail(kind,r){
 const line=(k,v)=>'<div><dt>'+k+'</dt><dd>'+esc(v||'—')+'</dd></div>';
 const job=kind==='jobs';
 const fields=job?line('设备',r.ip)+line('状态',jobLabel(r))+line('提交时间',stamp(r.created))+line('来源',r.kind)+
  line('目标进程',r.process)+line('限速',r.rate?r.rate+' KiB/s':'')+'<div><dt>扫描范围</dt><dd>'+scanLabel(r.path)+'</dd></div>':
  line('发生时间',stamp(r.stamp))+line('处理状态',r.acknowledged?'已确认':'未确认')+line('通知状态',r.delivery)+
  line('投递尝试',(r.attempts||0)+' 次')+line('下次重试',r.retry?stamp(r.retry):'无计划');
 show('detail',(job?'采集任务':'告警')+' #'+r.id,'<dl class="record-info">'+fields+'</dl><h3>'+(job?'完整结果':'告警原文')+'</h3><pre class="record-text">'+esc((job?r.note:r.message)||'暂无结果')+'</pre>')
}
function mountRecords(){
 const kind=view;
 if($('#recordList')?.dataset.kind===kind){
  if($('#alertUnread'))$('#alertUnread').textContent=state.unread;
  recordRefresh?.();return
 }
 const byDevice=['captures','jobs'].includes(kind);
 const initial=homeJump?.device&&byDevice?{device:homeJump.device}:savedFilters[kind]||{};
 const subtitle={captures:'现场保存在编译服务器，按设备和时间查询全部归档。',jobs:'按设备、日期和关键词查找历史任务。每批最多归档一份现场。',alerts:'全局未确认 <b id="alertUnread">'+state.unread+'</b> 条 · 通知渠道 · 站内 '+(state.channels||[]).map(esc).join(' '),events:'按浏览器本地时间查询设备管理操作。'};
 const controls=kind==='jobs'?btn('nav:captures','现场文件','folder-archive')+btn('nav:monitor','自动监控','radio')+btn('collect','SSH 采集','download','primary'):byDevice?phaseButtons():kind==='alerts'?btn('routes','渠道说明','settings-2'):'';
 const devices=byDevice?'<label>来源<select name="device"><option value="">全部设备</option>'+
  (kind==='captures'?'<option value="0">本地上传</option>':'')+state.devices.map(d=>'<option value="'+d.id+'">'+esc(d.ip)+'</option>').join('')+'</select></label>':'';
 page.innerHTML=header(nav[kind][0],subtitle[kind],controls)+
 '<section id="recordList" data-kind="'+kind+'"><form class="panel record-filters" id="recordFilters">'+devices+
 '<label class="record-query">关键词<input name="q" maxlength="128" placeholder="'+(kind==='captures'?'程序、架构、来源或摘要':'输入关键词')+'"></label>'+
 '<label>开始日期<input type="date" name="start"></label><label>结束日期<input type="date" name="end"></label>'+
 '<button class="primary" type="submit">查询</button><button type="reset" class="outline">重置</button></form>'+
 (['jobs','alerts'].includes(kind)?'<div id="recordFacets" class="record-facets"></div>':'')+
 '<div id="recordBody">正在读取本地历史…</div><div id="recordPager" class="record-pager"></div></section>';
 const formNode=$('#recordFilters'),body=$('#recordBody'),pager=$('#recordPager');
 let serial=0,applied={},last='',current=initial.page||1;
 for(const name of ['device','q','start','end'])if(formNode.elements[name])formNode.elements[name].value=initial[name]??'';
 const facets=$('#recordFacets');
 let local='all',pending=0;
 const filters=kind==='jobs'?[['active','进行中',r=>['queued','running'].includes(r.status)],['done','已完成',r=>r.status==='done'],['problem','失败或延后',r=>r.status==='failed'||(r.status==='deferred'&&r.kind!=='手动')],['stopped','已停止',r=>r.status==='cancelled'||(r.status==='deferred'&&r.kind==='手动')]]:
  [['new','未确认',r=>!r.acknowledged],['seen','已确认',r=>!!r.acknowledged],['delivery','投递失败',r=>r.delivery?.includes('失败')]];
 filters.unshift(['all','全部',()=>true]);
 function draw(){
  if(!facets){body.innerHTML=recordTable(recordRows);return}
  facets.innerHTML='<small>本页筛选</small>'+filters.map(([key,label,test])=>'<button type="button" data-facet="'+key+'" aria-pressed="'+(local===key)+'">'+label+' <b>'+recordRows.filter(test).length+'</b></button>').join('');
  const matches=recordRows.filter(filters.find(f=>f[0]===local)[2]);
  body.innerHTML=matches.length||local==='all'?recordTable(matches):empty('search','本页没有匹配记录','切换分页或选择「全部」查看本页其他记录。')
 }
 if(facets)facets.onclick=e=>{
  const key=e.target.closest('[data-facet]')?.dataset.facet;
  if(key){local=key;draw();icons();facets.querySelector('[aria-pressed=true]').focus({preventScroll:true})}
 };
 body.onclick=e=>{
  const id=e.target.closest('[data-record]')?.dataset.record;
  if(!id)return;
  const row=recordRows.find(r=>r.id===Number(id));if(row)recordDetail(kind,row)
 };
 async function read(n){
  const request=++serial,payload={kind,page:n,q:applied.q||''};
  if(applied.device)payload.device=Number(applied.device);
  if(applied.start)payload.from=new Date(applied.start+'T00:00:00').getTime()/1000;
  if(applied.end){const d=new Date(applied.end+'T00:00:00');d.setDate(d.getDate()+1);payload.to=d.getTime()/1000}
  pending=request;
  try{
   const r=await api('records',payload);
   if(request!==serial||!body.isConnected)return;
   current=r.page;savedFilters[kind]={...applied,page:current};
   const key=JSON.stringify(r);if(last===key)return;
   last=key;recordRows=r.rows;
   draw();
   pager.innerHTML='<span>共 '+r.total+' 条 · 每页 25 条</span><button type="button" class="outline" '+(current===1?'disabled':'')+'>上一页</button><b>'+current+' / '+r.pages+'</b><button type="button" class="outline" '+(current===r.pages?'disabled':'')+'>下一页</button>';
   pager.firstElementChild.nextElementSibling.onclick=()=>read(current-1);
   pager.lastElementChild.onclick=()=>read(current+1);icons()
  }catch(e){if(request===serial&&body.isConnected){body.textContent=e.message;pager.innerHTML='';last='';if(facets)facets.replaceChildren()}}
  finally{if(pending===request)pending=0}
 }
 function apply(n){
  const values=Object.fromEntries(new FormData(formNode));
  if(values.start&&values.end&&values.start>values.end){notify('开始日期不能晚于结束日期');return}
  applied=values;local='all';last='';read(n)
 }
 formNode.onsubmit=e=>{e.preventDefault();apply(1)};
 formNode.onreset=()=>setTimeout(()=>apply(1),0);
 recordRefresh=(force=false)=>{if(body.isConnected&&(force||(!pending&&!document.hidden&&current===1)))return read(current)};
 apply(current)
}
function openReadiness(){
 if(!state.devices.length)return notify('请先登记设备');
 const options='<option value="" disabled selected>请选择设备</option>'+state.devices.map(d=>'<option value="'+d.id+'" '+(!d.saved?'disabled':d.id===selectedBmc()?.id?'selected':'')+'>'+esc(d.ip)+(d.saved?'':' · 未保存凭据')+'</option>').join('');
 show('readiness','CoreDump 环境检查','<p>只读检查一个正在运行的进程。不会触发崩溃、修改限制或生成文件。设备检查间隔至少 60 秒。</p><div class="fields"><label>目标设备<select required name="id">'+options+'</select></label><label>目标 PID<input name="pid" required type="number" min="1" max="4194304" placeholder="从进程与线程页面获取"></label></div><div id="readinessResult"></div>','开始只读检查')
}
async function runReadiness(data){
 const out=$('#readinessResult');
 out.textContent='正在核对进程限制、转储规则和分区空间…';
 try{
  const r=await api('readiness',{id:Number(data.id),pid:Number(data.pid)});
  if(!out.isConnected)return;
  const rows=[['目标进程',(r.name||'未知')+' · PID '+r.pid],['Core 软限制 / 硬限制',[r.soft,r.hard].map(n=>n==='unlimited'?'不限':n?n+' B':'未知').join(' / ')],
    ['内核规则',r.pattern],['追加 PID',r.append==='1'?'是':r.append==='0'?'否':'未知'],['工作目录',r.cwd],['推导目录',r.directory],
    ['分区可用',r.available==null?'未知':(r.available/1024).toFixed(1)+' MiB']];
  out.innerHTML='<p class="'+(r.issues.length?'proc-error':'ok')+'">'+(r.issues.length?r.issues.map(esc).join('<br>'):'已检查项未见阻断')+'</p>'+
    rows.map(([k,v])=>'<div class="line">'+k+'<div class="grow"></div><code>'+esc(v||'—')+'</code></div>').join('')+
    '<p>结果仅反映当前环境。进程权限、命名空间、崩溃时剩余空间及文件大小仍可能影响生成。</p>'
 }catch(e){out.textContent='';throw e}
}

function recordTable(rows){
 const captures=rows,jobs=rows,alerts=rows;
 if(view==='events')return listBox(['时间','事件'],rows.map(r=>[stamp(r.stamp),esc(r.message)]),'暂无匹配事件')
 if(view==='jobs'){
 return listBox(['任务 / 来源','设备 / 范围','状态','结果摘要','提交时间','操作'],jobs.map(j=>[
 '<strong>#'+j.id+'</strong> · '+esc(j.kind),'<strong>'+esc(j.ip)+'</strong><br><small>'+esc(scanModes[scanSpec(j.path).mode])+'</small>',
 '<span class="pill '+(j.status==='done'?'online':j.status==='failed'?'offline':j.status==='deferred'?'deferred':'')+'">'+esc(jobLabel(j))+'</span>',
 '<div class="record-preview">'+esc((j.note||'暂无结果').split('\n')[0])+'</div>',stamp(j.created),
 '<button class="link" data-record="'+j.id+'">详情</button>'+(['queued','running'].includes(j.status)?btn('cancel:'+j.id,'停止','','danger'):btn('retryJob:'+j.id,'再次采集','','link'))]),
 empty('list-checks','暂无采集任务','选择一台或多台已保存凭据的设备。',btn('collect','开始采集','download','link')))
 }
 if(view==='captures'){
 return listBox(['来源','程序 / 架构','信号 / 线程','大小','收集时间','操作'],captures.map(a=>['<strong>#'+a.id+'</strong> · '+esc(a.ip)+'<br><small title="'+esc(a.source)+'">'+esc(a.source)+'</small>',
 '<strong title="'+esc(a.meta.executable)+'">'+esc(a.meta.executable?.split('/').pop()||'未识别')+'</strong><br><small>'+esc(a.meta.arch)+(a.meta.symbol_sha?' · 已关联符号包':'')+'</small>',
 esc('信号 '+(a.meta.signal||'未知'))+'<br><small>'+esc(a.meta.threads)+' 个线程</small>'+(a.meta.missing_count?'<br><small>缺 '+a.meta.missing_count+' 份映射文件</small>':''),
 (a.bytes/1048576).toFixed(2)+' MiB',stamp(a.stamp),rowActions('现场 #'+a.id,
 btn('analyze:'+a.id,coreStates[a.analysis]||'开始解析','file-search','link')+btn('info:'+a.id,'详情','','link'),
 '<a href="/download/'+a.id+'" download>'+icon('download')+'下载</a>'+btn('binCore:'+a.id,'移入回收站','trash-2','link danger'))]),
 empty('folder-archive','暂无现场文件','上传已有 core 或从 BMC 被动采集。',btn('upload','上传文件','upload','link')))
 }
 return listBox(['告警 / 时间','告警内容','投递状态','处理状态','操作'],alerts.map(a=>[
 '<strong>#'+a.id+'</strong><br><small>'+stamp(a.stamp)+'</small>',
 '<div class="record-preview">'+esc(a.message.replace('进程监控已熔断','旧版进程监控已暂停'))+'</div>',deliveryBadge(a),
 a.acknowledged?'<span class="muted">已确认</span>':'<span class="pill deferred">未确认</span>',
 '<button class="link" data-record="'+a.id+'">详情</button>'+(a.acknowledged?'':btn('ack:'+a.id,'确认','','outline'))]),
 empty('bell','暂无告警','发现 core、进程变化、连接异常或资源保护时会在这里显示。'))
}
const scanModes={smart:'智能扫描',tree:'指定目录',multi:'多目录扫描',file:'指定文件'};
function scanSpec(path){
 const match=/^(smart|tree|multi|file):([0-3]):(.*)$/.exec(path||'');
 if(match)return {mode:match[1],depth:Number(match[2]),path:match[3].replaceAll(',','\n')};
 return {mode:path?'tree':'smart',depth:path?0:3,path:path||''}
}
function scanLabel(path){
 const m=scanSpec(path);
 return esc(path.startsWith('/')?path:scanModes[m.mode]+(m.path?' · '+m.path.replaceAll('\n','、'):'')+(m.mode==='file'?'':' · 深度 '+m.depth))
}
function scanNote(note){
 const [summary,...rows]=(note||'—').split('\n');
 return '<span class="wrap">'+esc(summary)+'</span>'+(rows.length?'<details><summary>扫描明细 · '+rows.length+'</summary>'+rows.map(row=>'<div class="wrap">'+esc(row)+'</div>').join('')+'</details>':'')
}
function jobForm(type,id,prior){
 const m=prior||state.monitors?.find(x=>x.device===id)||{},auto=type==='monitor';
 if(!state.devices.length){notify('请先添加设备并保存凭据');go('devices');return}
 const spec=scanSpec(m.path);
 const options=state.devices.map(d=>'<label class="line"><input type="checkbox" name="ids" value="'+d.id+'" '+(d.id===id?'checked ':'')+(!d.saved?'disabled':'')+'>'+esc(d.name)+' · '+esc(d.ip)+' <small>'+esc(d.project)+(d.saved?'':' · 未保存密码')+'</small></label>').join('');
 const times=auto?'<label>检查间隔（秒）<input name="interval" type="number" min="60" max="86400" value="'+(m.interval||300)+'" required></label><label>开始时间<input type="time" required name="start" value="'+(m.start||'00:00')+'"></label><label>结束时间<input type="time" required name="end" value="'+(m.end||'00:00')+'"></label>':'';
 const modes=Object.entries(scanModes).map(([key,label])=>'<option value="'+key+'">'+label+'</option>').join('');
 show(type,auto?'配置自动监控':'SSH 采集 Core',
  '<div class="row"><b>选择设备 · 最多 50 台</b>'+btn('selectAll','全选 / 清空','','link')+'</div><div class="choices">'+options+'</div>'+
  '<div class="fields"><label>扫描方式<select name="mode">'+modes+'</select></label>'+
  '<label id="depthRow">子目录深度<select name="depth"><option value="0">仅当前目录</option><option value="1">1 层</option><option value="2">2 层</option><option value="3">3 层</option></select></label></div>'+
  '<div id="scanPath"></div><div class="fields"><label>限速（KiB/s）<input required name="rate" type="number" min="32" max="512" value="'+(m.rate||256)+'"></label>'+
  '<label>进程名（可选）<input name="process" maxlength="15" value="'+esc(m.process||'')+'"></label>'+times+'</div>'+
  '<p>允许范围 '+esc(state.platform.core_roots.join('、'))+' 及子目录，或 /core。每批最多下载一份已稳定 30 秒的 Core。未扫完可续扫。'+(auto?'同一设备仅保留一份计划，起止相同表示全天。':'')+'</p>',auto?'启用监控':'加入队列');
 const mode=form.elements.mode,depth=form.elements.depth;
 mode.value=spec.mode;depth.value=String(spec.depth);
 function update(){
  const key=mode.value;
  depth.disabled=key==='file';$('#depthRow').style.display=depth.disabled?'none':'';
  const value=key===spec.mode?spec.path:'';
  $('#scanPath').innerHTML=key==='smart'?'<p>根据设备转储规则与常用目录查找。填写进程名后，还会核对相对转储路径对应的工作目录。进程名不用于过滤文件。</p>':
    key==='multi'?'<label>每行一个目录，最多 8 个<textarea name="path" rows="4" required>'+esc(value)+'</textarea></label>':
    '<label>'+(key==='tree'?'扫描目录':'Core 文件绝对路径')+'<input required name="path" value="'+esc(value||(key==='tree'?state.platform.default_core:''))+'"></label>'
 }
 mode.onchange=update;update()
}
async function phaseClick(a,id){
 const n=Number(id);
 if(a==='readiness')return openReadiness();
 if(a==='retryJob'){
  const job=recordRows.find(x=>x.id===n);
  if(!job||!state.devices.some(d=>d.id===job.device&&d.ip===job.ip))return notify('该设备已变更，请重新选择');
  return jobForm('collect',job.device,job)
 }
 if(a==='selectAll'){
 const boxes=[...document.querySelectorAll('.choices input:enabled')],checked=!boxes.every(b=>b.checked);boxes.forEach(b=>b.checked=checked);return
 }
 if(['monitor','collect'].includes(a))return jobForm(a,n);
 if(a==='upload')return wizard();
 if(a==='routes')return show(a,'告警渠道','默认只记录站内告警。管理员可在服务器私有目录配置 notifications.json，支持企业微信、钉钉、飞书、HTTPS Webhook 和邮件。密钥不会显示在网页。');
 if(a==='info'){
 const row=recordRows.find(x=>x.id===n);return show(a,'现场详情','<p>来源</p>'+esc(row.source)+'<p>程序</p>'+esc(row.meta.executable||'没有可用映射')+'<p>Core SHA256</p>'+esc(row.digest)+'<p>信号 '+esc(row.meta.signal)+' · 线程 '+row.meta.threads+'</p>')
 }
 if(a==='history'){
 const r=await api(a,{id:n});return show(a,'最近 60 次采样',listBox(['时间','CPU','负载','可用内存','采集分区可用'],r.history.map(s=>[stamp(s.time),(s.cpu??'—')+'%',s.load??'—',s.free==null?'—':Math.round(s.free/1024)+' MiB',s.disk==null?'—':Math.round(s.disk/1024)+' MiB']),'暂无数据'))
 }
 if(a==='ack'){
  const root=$('#recordList'),button=root?.querySelector('[data-act="ack:'+n+'"]');
  if(!button||button.disabled)return;
  button.disabled=true;
  try{
   await api(a,{id:n});
   if(root.isConnected){await recordRefresh(true);notify('已确认告警 #'+n)}
   await refresh()
  }finally{if(button.isConnected)button.disabled=false}
  return
 }
 await api(a,a==='pause'?{ids:[n]}:{id:n});await refresh(true)
}
async function uploadCore(file,symbols){
 const paired=!!symbols?.size;
 if(!file?.size||file.size>268435456)throw Error('Core 或现场包应为 1 字节至 256 MiB');
 if(paired&&symbols.size>1073741824)throw Error('符号包不能超过 1 GiB');
 const stage=$('#uploadStage'),progress=$('#fields progress');
 const digest=paired?(await sendCapture(symbols,true,'',stage,progress)).sha256:'';
 if(paired&&!/^[a-f0-9]{64}$/.test(digest))throw Error('符号包校验失败');
 return sendCapture(file,false,digest,stage,progress)
}
function sendCapture(file,isSymbols,digest,stage,p){
 return new Promise((resolve,reject)=>{
 stage.textContent=isSymbols?'1 / 2 · 上传符号包':(digest?'2 / 2 · ':'')+'上传 Core';
 const xhr=new XMLHttpRequest();p.hidden=false;p.value=0;
 xhr.open('POST','/upload');xhr.setRequestHeader('X-BMC','1');xhr.setRequestHeader('X-Name',encodeURIComponent(file.name));
 if(isSymbols)xhr.setRequestHeader('X-Kind','symbols');
 if(digest)xhr.setRequestHeader('X-Symbols',digest);
 xhr.upload.onload=()=>{stage.textContent=isSymbols?'正在校验符号包摘要…':'正在归档 Core…'};
 xhr.upload.onprogress=e=>{if(e.lengthComputable)p.value=100*e.loaded/e.total};
 xhr.onerror=()=>reject(Error('上传连接中断'));
 xhr.onload=()=>{let r={};try{r=JSON.parse(xhr.responseText)}catch{}
 if(xhr.status!==200)reject(Error(r.error||'上传失败，请检查文件大小与格式'));else resolve(r)};
 xhr.send(file)
 })
}

async function materialUpload(file,kind){
 const note=$('#wResult')||$('#libNote')||$('#sdkSend');
 const key='resume-v1:'+JSON.stringify([kind,file.name,file.size,file.lastModified]);
 const hex=bytes=>Array.from(bytes,b=>b.toString(16).padStart(2,'0')).join('');
 const fresh=()=>hex(crypto.getRandomValues(new Uint8Array(24)));
 let uid=localStorage.getItem(key)||fresh();
 const size=1048576;
 const send=async(step,offset=0,body=null)=>{
  const headers={'X-BMC':'1','X-Step':step,'X-Kind':kind,'X-Upload':uid,'X-Name':encodeURIComponent(file.name),'X-Size':String(file.size),'X-Offset':String(offset)};
  const response=await fetch('/chunks',{method:'POST',headers,body});
  const result=await response.json();
  if(!response.ok)throw Error(result.error||'上传失败，请重新选择文件续传');
  return result
 };
 if(!file.size)throw Error('文件为空');
 if(!crypto.subtle)uid=fresh();
 localStorage.setItem(key,uid);
 try{
  let state=await send('status');
  if(state.result){uid=fresh();localStorage.setItem(key,uid);state=await send('status')}
  let offset=state.offset;
  for(let i=0;i<state.hashes.length;i++){
   const part=await file.slice(i*size,Math.min(offset,(i+1)*size)).arrayBuffer();
   const digest=hex(new Uint8Array(await crypto.subtle.digest('SHA-256',part)));
   if(digest!==state.hashes[i]){
    uid=fresh();localStorage.setItem(key,uid);offset=0;break
   }
  }
  while(offset<file.size){
   if(note)note.textContent=file.name+' · '+Math.floor(100*offset/file.size)+'%';
   if($('#sdkProgress'))$('#sdkProgress').value=100*offset/file.size;
   const r=await send('chunk',offset,file.slice(offset,offset+size));
   if(!(r.offset>offset))throw Error('上传偏移异常，请重试');
   offset=r.offset
  }
  if(note)note.textContent='传输完成，正在核验文件…';
  const result=await send('finish');
  localStorage.removeItem(key);
  return result.result
 }catch(e){
  throw Error(e.message+'。可重新选择原文件重试，续传需要浏览器支持安全上下文。')
 }
}
const materialList=()=>api('materials',{op:'list'});
const materialOptions=(data,kind)=>data.rows.filter(r=>!r.hidden&&r.kind===kind).map(r=>'<option value="'+esc(r.digest)+'">'+esc(r.name)+' · '+esc(r.digest.slice(0,12))+'</option>').join('');
async function wizard(){
 const data=await materialList();
 show('detail','CoreDump 解析向导','<div id="coreWizard"><label>Core 文件或现场包 · 最大 256 MiB<input id="wCore" type="file"></label>'+
 ['symbols','source','sdk'].map((k,i)=>'<label>'+['符号包','源码包','调试工具链'][i]+'<select id="w'+k+'">'+
 ['<option value="auto">自动匹配</option><option value="">使用现场自带符号</option>','<option value="">无源码</option>','<option value="auto">自动匹配</option><option value="server">服务器调试器</option>'][i]+
 (k==='sdk'?data.tools.map(t=>'<option value="'+esc(t.id)+'">'+esc(t.name)+'</option>').join(''):materialOptions(data,k))+
 '<option value="upload">上传新'+['符号包','源码包','工具链'][i]+'</option></select><input hidden type="file" id="f'+k+'"></label>').join('')+
 '<label>源码映射目录（可选）<input id="srcRoot" placeholder="源码包内相对目录，例如 release/src"></label><p>符号与源码支持 tgz、tar.gz、zip。工具链上传后需完成服务器可信导入。</p><div id="sdkGate"></div><button type="button" class="outline" id="syncTools">刷新工具链</button><div id="wResult" role="status"></div><button class="outline" id="wCheck" type="button">检查解析环境</button> <button class="primary" disabled id="wStart" type="button">开始解析</button></div>');
 const root=$('#coreWizard'),out=$('#wResult'),start=$('#wStart'),check=$('#wCheck');
 let previous,token,ticket;
 const gate=$('#sdkGate');
 const sdkState=items=>{gate.innerHTML=items.map(x=>'<p>'+esc(x.name)+' · '+(x.approved?'已可信导入':'待管理员核验')+'<br><code>'+esc(x.sha256)+'</code></p>').join('')};
 sdkState(data.sdks);
 $('#syncTools').onclick=async e=>{
  const b=e.currentTarget;b.disabled=true;start.disabled=true;ticket=null;
  out.textContent='正在复核已导入工具链…';
  try{
   await api('toolchains',{op:'scan'});
   const list=await materialList(),sel=root.querySelector('#wsdk');
   sdkState(list.sdks);
   sel.replaceChildren(new Option('自动匹配','auto'),new Option('服务器调试器','server'),...list.tools.map(t=>new Option(t.name,t.id)),new Option('上传新工具链','upload'));
   sel.dispatchEvent(new Event('change',{bubbles:true}));out.textContent='已刷新，请选择工具链后重新检查'
  }catch(err){out.textContent=err.message}finally{b.disabled=false}
 };
 root.onchange=()=>{start.disabled=true;ticket=null;out.textContent='';for(const k of ['symbols','source','sdk'])$('#f'+k).hidden=$('#w'+k).value!=='upload'};
 check.onclick=async()=>{
  const core=$('#wCore').files[0];if(!core){out.textContent='请选择 Core 文件';return}
  const controls=[...root.querySelectorAll('input,select,button')];controls.forEach(b=>b.disabled=true);ticket=null;
  try{
   const args={op:'check',source_root:root.querySelector('#srcRoot').value.trim()};
   for(const k of ['sdk','symbols','source']){
    const sel=root.querySelector('#w'+k);args[k]=sel.value;
    if(sel.value==='upload'){
     const file=root.querySelector('#f'+k).files[0];if(!file)throw Error('请选择要上传的文件');
     out.textContent='正在上传 '+file.name;
     const r=await materialUpload(file,k==='symbols'?'library':k);
     if(k==='sdk'){sdkState((await materialList()).sdks);out.textContent='已保存至隔离区。请管理员核对 SHA256 并运行 sdk_import.py 完成导入，再点击刷新工具链。';return}
     sel.add(new Option(file.name,r.sha256));sel.value=args[k]=r.sha256;root.querySelector('#f'+k).hidden=true
    }
   }
   if(previous!==core){out.textContent='正在读取 Core';token=(await materialUpload(core,'stage')).token;previous=core}
   out.textContent='正在核对调试器、架构和 ELF 映射…';
   const v=await api('materials',{...args,token});ticket=v.ticket;
   const r=v.report;
   const missing=r.no_debug||[];
   const environment='<p>有效 ELF '+(r.validated||0)+' 个 · 缺少 DWARF '+missing.length+' 个</p>'+
    (missing.length?'<details><summary>查看缺少调试信息的文件</summary>'+missing.map(x=>'<p>'+esc(x)+'</p>').join('')+'</details>':'');
   out.innerHTML=environment+'<strong>'+esc(r.executable||'未知进程')+'</strong><p>'+esc(r.arch)+' · '+esc(r.bits)+' 位 · '+esc(r.endian)+' endian · '+esc(r.abi)+' · '+esc(r.threads)+' 个线程 · '+(r.sdk?esc(r.sdk.target):r.debugger?'服务器 GDB':'缺少调试器')+'</p><p>符号包匹配 '+(r.paired_count||0)+' 个映射文件</p>'+Object.entries(r.proof||{}).map(([k,n])=>'<p>'+esc(k)+' · '+n+'</p>').join('')+r.issues.map(x=>'<p>'+esc(x)+'</p>').join('')
  }catch(e){out.textContent=e.message}finally{controls.forEach(b=>b.disabled=false);start.disabled=!ticket}
 };
 start.onclick=async()=>{start.disabled=true;try{const r=await api('materials',{op:'start',token,ticket});dialog.close();openCore(r.id)}catch(e){out.textContent=e.message;start.disabled=false}}
}
async function moveCore(id,restore){
 if(!confirm('确认'+(restore?'恢复':'移入回收站')+'现场 #'+id+'？归档和历史解析将保留。'))return;
 await api('materials',{op:restore?'restoreCore':'binCore',id,confirm:'确认'});
 if(view==='materials')await mountMaterials(restore?'bin':'stage');
 if(view==='captures')mountRecords();
 await refresh(true)
}
async function mountMaterials(tab='symbols'){
 page.innerHTML='<section id="materialPage"></section>';
 const root=$('#materialPage');
 try{
  const data=await materialList();
  if(!root.isConnected)return;
  const rows=[...data.captures.map(c=>({...c,name:'#'+c.id+' · '+c.source,kind:'stage',size:c.bytes,hidden:c.removed})),...data.rows];
  const tabs=[['symbols','符号包'],['source','源码包'],['stage','Core 现场'],['bin','回收站']];
  const title=kind=>tabs.find(t=>t[0]===kind)[1];
  const bytes=items=>trashSize(items.reduce((n,x)=>n+x.size,0));
  const selected=rows.filter(x=>tab==='bin'?x.hidden:!x.hidden&&x.kind===tab);
  root.innerHTML=header('符号表管理','归档文件大小合计 '+bytes(rows)+'，含回收站。移入回收站后保留文件及历史解析。',btn('upload','解析向导','upload','primary'))+
   '<div class="library-switch">'+tabs.map(([k,name])=>'<button type="button" class="'+(tab===k?'primary':'outline')+'" data-lib="'+k+'">'+name+' · '+rows.filter(x=>k==='bin'?x.hidden:!x.hidden&&x.kind===k).length+'</button>').join('')+'</div>'+
   '<div class="library-bar"><input id="libQuery" type="search" aria-label="搜索本分类资料" placeholder="文件名、架构、SHA256 或现场编号"><small id="libCount" role="status"></small>'+
   (['source','symbols'].includes(tab)?'<button type="button" class="outline" id="libPick">'+icon('upload')+'上传'+title(tab)+'</button>':'')+'</div>'+
   (['source','symbols'].includes(tab)?'<div id="libUpload" hidden><input type="file" id="libFile" aria-label="选择压缩包" accept=".tgz,.gz,.zip"> <button type="button" class="primary" disabled id="libSave">确认上传</button><p id="libNote" role="status">支持 tar.gz、tgz 和 zip，最大 1 GiB</p></div>':'')+
   '<div id="libRows"></div>';
  if($('#libPick')){
   $('#libPick').setAttribute('aria-expanded','false');
   $('#libPick').onclick=()=>{const panel=$('#libUpload');panel.hidden=!panel.hidden;$('#libPick').setAttribute('aria-expanded',String(!panel.hidden))};
   $('#libFile').onchange=()=>{$('#libSave').disabled=!$('#libFile').files.length}
  }
  function draw(){
   const q=$('#libQuery').value.trim().toLowerCase();
   const matches=[];
   selected.forEach((r,i)=>{
    const core=r.kind==='stage',uses=r.uses||[];
    if(![r.name,r.digest,...(r.arch||[]),...uses.map(x=>'#'+x)].join(' ').toLowerCase().includes(q))return;
    const link=core?'/download/'+r.id:'/material-download/'+r.kind+'/'+r.digest;
    const coverage=r.kind==='symbols'?'<small>Build ID '+r.ids+' · DWARF '+r.debug+'</small>':'';
    const refs=uses.map(id=>btn('analyze:'+id,'#'+id,'','link')).join(' ');
    matches.push(['<strong>'+esc(r.name)+'</strong><br><small>'+esc(stamp(r.stamp))+'</small>'+
     (r.digest?'<br><code title="'+esc(r.digest)+'">'+esc(r.digest.slice(0,12))+'</code>':''),
     title(r.kind)+(r.arch?'<br><small>'+esc(r.arch.join('、'))+'</small>':''),bytes([r]),
     core?btn('analyze:'+r.id,'查看解析','','link'):'<button class="link" data-index="'+i+'">查看索引 · '+r.count+' 个文件</button><br>'+coverage+
      (refs?'<div>关联现场 '+refs+'</div>':'<div class="muted">未关联现场</div>'),
     '<div class="actions"><a href="'+esc(link)+'" download>'+icon('download')+'下载</a><button class="link '+(r.hidden?'':'danger')+'" data-hide="'+i+'">'+(r.hidden?'恢复':'移入回收站')+'</button></div>'])
   });
   $('#libCount').textContent='显示 '+matches.length+' / '+selected.length+' · 分类合计 '+bytes(selected);
   $('#libRows').innerHTML=listBox(['名称 / 版本','类型 / 架构','大小','索引 / 关联','操作'],matches,empty('library',q?'没有匹配的资料':'暂无'+title(tab)+(tab==='bin'?'记录':''),q?'调整关键词或切换分类。':'此分类目前为空。'));
   icons()
  }
  $('#libQuery').oninput=draw;draw();
  root.onclick=async e=>{
   const b=e.target.closest('button');if(!b)return;
   try{
    if(b.dataset.lib)return mountMaterials(b.dataset.lib);
    if(b.id==='libSave'){
     const f=root.querySelector('#libFile').files[0];if(!f)throw Error('请选择文件');
     b.disabled=true;await materialUpload(f,tab==='symbols'?'library':'source');
     if(root.isConnected)await mountMaterials(tab);return
    }
    const r=selected[Number(b.dataset.index??b.dataset.hide)];if(!r)return;
    if(b.hasAttribute('data-hide')){
     if(r.kind==='stage')return await moveCore(r.id,!!r.hidden);
     if(!confirm('确认'+(r.hidden?'恢复':'移入回收站')+' '+r.name+'？历史解析及文件保留。'))return;
     await api('materials',{op:r.hidden?'restore':'hide',kind:r.kind,digest:r.digest,confirm:'确认'});
     await mountMaterials(tab);return
    }
    show('detail',r.name,'<div class="index-search"><input type="search" id="matSearch" aria-label="查询包内文件" placeholder="文件路径或 Build ID"><button type="button" class="primary" id="matGo">查询</button></div><p id="matSummary" role="status"></p><div id="matRows"></div>');
    const field=$('#matSearch'),box=$('#matRows'),summary=$('#matSummary');
    let serial=0;
    async function search(){
     const ticket=++serial;
     summary.textContent='正在读取索引…';box.replaceChildren();
     try{
      const v=await api('materials',{op:'detail',kind:r.kind,digest:r.digest,q:field.value});
      if(ticket!==serial||!box.isConnected)return;
      summary.textContent=v.count?'匹配 '+v.count+' 项 · 显示 '+v.items.length+' 项':'没有匹配的文件';
      box.innerHTML=v.items.map(x=>typeof x==='string'?'<div>'+esc(x)+'</div>':'<div><strong>'+esc(x[0])+'</strong><br><code>'+esc(x[4]||'无 Build ID')+'</code>'+(x[5]?'<span class="pill online">DWARF</span>':'')+'</div>').join('')
     }catch(error){if(ticket===serial&&box.isConnected)summary.textContent=error.message}
    }
    $('#matGo').onclick=search;
    field.onkeydown=ev=>{if(ev.key==='Enter'&&!ev.isComposing){ev.preventDefault();search()}};
    field.focus();await search()
   }catch(err){notify(err.message)}finally{if(b.id==='libSave'&&b.isConnected)b.disabled=false}
  }
 }catch(e){root.textContent=e.message}
}
