'use strict';
let catalogPage=null;
const catalogStarts={auto:'自动识别',systemd:'systemd','init.d':'init.d',supervisor:'进程管理器',manual:'手动启动',other:'其他'};
const catalogMatches={same:'架构一致',different:'架构不同',unknown:'架构待核实'};
function catalogLive(c){return view==='realdebug'&&catalogPage===c&&c.root.isConnected}
function catalogLaunch(p){
 if(!p)return '无运行记录';
 if(p.launch?.startsWith('systemd:'))return p.launch.slice(8)+' · systemd 控制组';
 if(p.launch==='kernel')return '内核线程';
 if(p.launch==='init')return '系统首进程';
 if(p.launch==='init.d')return 'init.d 同名脚本 · 待确认';
 return '未知'
}
function catalogRow(p){return p?p.name+' · '+p.pid:'—'}
function catalogBadge(c,p){
 if(!p.pid)return '手动配置';
 if(p.launch==='kernel'||p.pid===1)return '系统进程';
 if(c.adapters.has(p.name))return '已适配 · 需核验';
 return '管理能力待核验'
}
function mountCatalog(op='latest'){
 realPage=null;
 const selected=selectedBmc();
 const device=selected||state.devices[0];
 page.innerHTML='<div id="realRoot"></div>';
 const root=$('#realRoot');
 if(!device){root.innerHTML=empty('server','请先登记设备','',btn('nav:devices','设备管理','server'));return}
 if(!selected&&state.devices.length>1){
  root.innerHTML=header('进程管理','选择设备查看进程，进入页面仅读取历史记录，点击刷新进程才会采样。')+
   '<div class="cat-bar"><strong>选择设备 · '+state.devices.length+'</strong><input type="search" id="catSearch" aria-label="搜索设备" placeholder="搜索名称或 IP"></div>'+
   '<select hidden id="catDevice"><option value=""></option>'+state.devices.map(d=>'<option>'+d.id+'</option>').join('')+'</select>'+
   '<div class="cat-devices">'+state.devices.map(d=>'<button class="panel" data-device="'+d.id+'">'+icon('server')+'<span><strong>'+esc(d.name||d.ip)+'</strong><small>'+esc(d.name&&d.name!==d.ip?d.ip:'查看进程快照')+'</small></span>'+icon('chevron-right')+'</button>').join('')+'</div><p hidden id="catNone">没有匹配的设备</p>';
  $('#catSearch').oninput=e=>{
   const q=e.target.value.trim().toLowerCase();
   root.querySelectorAll('[data-device]').forEach((b,i)=>{const d=state.devices[i];b.hidden=![d.name,d.ip].join(' ').toLowerCase().includes(q)});
   $('#catNone').hidden=!!root.querySelector('[data-device]:not([hidden])')
  };
  root.onclick=e=>{const b=e.target.closest('[data-device]');if(b){if(chooseBmc(b.dataset.device))mountCatalog()}};
  icons();
  $('#catDevice').onchange=e=>{if(e.target.value){if(chooseBmc(e.target.value))mountCatalog()}};
  return
 }
 realSelected=String(device.id);
 const c=catalogPage={root,device,loading:false,rows:[],items:new Map(),adapters:new Map()};
 root.innerHTML='<div class="cat-bar"><h1>进程管理</h1><select id="catDevice" aria-label="目标设备">'+state.devices.map(d=>'<option value="'+d.id+'" '+(device.id===d.id?'selected':'')+'>'+esc(d.name&&d.name!==d.ip?d.name+' · '+d.ip:d.ip)+'</option>').join('')+'</select>'+
 '<div class="cat-actions"><button id="catAdd" class="outline">'+icon('plus')+'新增配置</button><button id="catRefresh" class="primary">'+icon('refresh-cw')+'手动刷新进程</button></div></div>'+
 '<div class="cat-context">'+icon('clock')+'<span id="catNote" role="status"></span><div id="catServices"></div></div><div id="catError" class="proc-error" role="alert"></div>'+
 '<div class="cat-grid"><div class="panel cat-list"><div class="cat-filter"><div>'+icon('search')+'<input id="catFind" type="search" aria-label="搜索进程" placeholder="搜索名称、PID、端口或路径"></div><select id="catFilter" aria-label="管理能力"><option value="">全部能力</option><option value="enabled">mleak 已启用</option><option value="pending">mleak 待核验</option><option>已适配</option><option>手动配置</option><option>管理能力待核验</option><option>系统进程</option></select></div>'+
 '<div id="catTabs"></div><div class="table cat-table"><table><thead><tr><th>进程名称</th><th>PID</th><th>状态</th><th>CPU</th><th>内存 RSS</th><th>线程</th><th>mleak / 端口</th></tr></thead><tbody id="catRows"></tbody></table><p hidden id="catNoRows">未找到匹配项，请调整搜索或筛选条件。</p></div><div id="catCount"></div></div><div class="panel" id="catDetail"></div></div>';
 icons();
 $('#catDevice').onchange=e=>{if(chooseBmc(e.target.value))mountCatalog()};
 $('#catFind').oninput=$('#catFilter').onchange=e=>{if(e.target.id==='catFilter')c.tab=0;drawCatalog(c);$('.cat-table').scrollTop=0};
 $('#catRefresh').onclick=()=>readCatalog(c,'refresh');
 $('#catAdd').onclick=()=>catalogForm(c);
 root.onclick=e=>{
  const b=e.target.closest('[data-cat]');if(!b)return;
  const value=b.dataset.cat;
  if(value==='tab'){c.tab=Number(b.dataset.tab);$('#catFilter').value='';drawCatalog(c);$('.cat-table').scrollTop=0;return}
  if(value==='autoenable'||value==='autorestore')return autoCatalogMleak(c,value);
  if(value==='watchLeak')return watchCatalogLeak(c);
  if(value==='verifyLeak')return verifyCatalogLeak(c,b);
  if(value==='recover')return openManaged(c,true);
  if(value==='managed')return openManaged(c);
  if(value==='impact')return catalogImpact(c,b);
  if(value==='edit')return catalogForm(c,c.selected.name);
  if(value==='debug'){
   const name=b.dataset.name;if(!c.adapters.has(name))return;
   realService=name;catalogPage=null;mountReal();return
  }
  if(value==='jump'){c.tab=0;$('#catFind').value='';$('#catFilter').value=''}
  const p=c.all?.[Number(b.dataset.index)];
  if(p){c.selectionNote='';c.selected=p;drawCatalog(c);if(e.detail===0||value==='jump')$('#catRows [aria-selected=true] button')?.focus({preventScroll:true});if(value==='jump')$('#catRows [aria-selected=true]')?.scrollIntoView({block:'nearest'})}
 };
 readCatalog(c,op)
}
async function readCatalog(c,op,profile){
 if(!catalogLive(c)||c.loading)return;
 c.loading=true;$('#catRefresh').disabled=$('#catAdd').disabled=true;
 $('#catNote').textContent=op==='save'?'正在保存本地配置…':op==='latest'?'正在读取本地历史快照…':'正在请求一次采样…';
 $('#catError').textContent='';
 try{
  const data=await api('catalog',{op,device:c.device.id,ip:c.device.ip,profile});
  if(!catalogLive(c))return;
  c.data=data;c.rows=data.rows;c.items=new Map(data.profiles.map(p=>[p.name,p]));
  c.adapters=new Map(Object.entries(data.adapters));realServices=Object.assign(Object.create(null),data.adapters);
  const names=new Set(c.rows.map(p=>p.name));
  c.all=[...c.rows.sort((a,b)=>Number(isSystem(a))-Number(isSystem(b))||Number(c.adapters.has(b.name))-Number(c.adapters.has(a.name))||(b.rss||0)-(a.rss||0)||a.pid-b.pid),...data.profiles.filter(p=>!names.has(p.name)).map(p=>({name:p.name}))];
  const prior=c.selected;
  c.selected=prior&&c.all.find(p=>p.name===prior.name&&p.pid===prior.pid&&p.start===prior.start&&(!p.pid||Number.isSafeInteger(prior.start)));
  if(prior&&!c.selected)c.selectionNote='原进程已退出或实例发生变化，请重新选择。';
  if(profile){
   c.tab=0;$('#catFind').value=profile.name;$('#catFilter').value='';
   if(c.selected?.name!==profile.name)c.selected=null
  }
  const historical=op!=='refresh'||data.cached;
  $('#catNote').textContent=[data.arch||'架构未知',data.stamp?stamp(data.stamp)+' · '+(historical?'历史快照':'新快照'):'无有效快照',data.watching?'复用现有监控':data.remaining?'冷却 '+data.remaining+' 秒':'无定时轮询'].join('  ·  ');
  const warning=[data.warning,data.mode==='target'?'仅有指定进程快照，稍后刷新获取进程摘要。':'',data.missed?'有 '+data.missed+' 条记录在采样时不可读。':''].filter(Boolean).join(' ');
  $('#catError').textContent=warning&&historical?'历史快照提示'+(data.stamp?'（'+stamp(data.stamp)+'）':'')+' · '+warning+'。当前状态尚未核验。':warning;
  $('#catServices').innerHTML='专用调试入口 '+[...c.adapters.keys()].map(name=>catalogDebug(name,true)).join(' ');
  drawCatalog(c)
 }catch(err){
  if(catalogLive(c)){if(c.selected){c.selected=null;c.selectionNote='刷新失败，请核对快照时间后重新选择。';drawCatalog(c)}$('#catNote').textContent='本次未更新，已显示的数据可能已过期';$('#catError').textContent=err.message}
  if(op==='save')throw err
 }finally{
  c.loading=false;
  if(catalogLive(c))$('#catRefresh').disabled=$('#catAdd').disabled=false
 }
}
function catalogDebug(name,shortcut=false){
 return '<button class="outline" data-cat="debug" data-name="'+esc(name)+'">'+esc(name)+(shortcut?'':' · 实机调试')+'</button>'
}
function isSystem(p){return p.pid===1||p.launch==='kernel'}
function catalogState(p){
 const labels={R:'运行',S:'休眠',D:'I/O 等待',Z:'僵尸',T:'停止',t:'跟踪停止',I:'空闲'};
 return '<span class="cat-state '+(p.state==='R'?'running':['Z','D'].includes(p.state)?'warn':'')+'">'+esc(labels[p.state]||p.state||'无记录')+'</span>'
}
function drawCatalog(c){
 if(!c.all)return;
 const q=$('#catFind').value.trim().toLowerCase(),filter=$('#catFilter').value;
 const tabs=[['全部',()=>true],['用户进程',p=>p.pid&&!isSystem(p)],['系统进程',isSystem],['已配置',p=>c.items.has(p.name)]];
 c.tab=c.tab||0;
 $('#catTabs').innerHTML=tabs.map(([label,test],i)=>'<button data-cat="tab" data-tab="'+i+'" aria-pressed="'+(i===c.tab)+'">'+label+' <b>'+c.all.filter(test).length+'</b></button>').join('');
 const rows=c.all.filter(tabs[c.tab][1]).filter(p=>{
  const cfg=c.items.get(p.name);
  return (!filter||p.leak?.state===filter||(filter==='手动配置'?cfg:catalogBadge(c,p).startsWith(filter)))&&
   [p.name,p.pid,p.leak?.port,catalogLaunch(p),cfg?.path,catalogStarts[cfg?.start]].some(x=>String(x??'').toLowerCase().includes(q))
 });
 if(c.selected&&!rows.includes(c.selected)){
  c.selected=null;c.selectionNote='原选择已被筛除，请点击列表中的进程。'
 }
 $('#catCount').textContent='显示 '+rows.length+' 项 · 快照 '+c.rows.length+' 个进程 · '+c.items.size+' 项配置 · mleak 已启用 '+c.rows.filter(r=>r.leak?.state==='enabled').length+' 个';
 $('#catNoRows').hidden=!!rows.length;
 $('#catRows').innerHTML=rows.map(p=>'<tr data-cat="row" data-index="'+c.all.indexOf(p)+'" aria-selected="'+(p===c.selected)+'"><td><button class="link" title="'+esc(p.name)+'">'+esc(p.name)+'</button></td><td>'+(p.pid||'—')+'</td><td>'+catalogState(p)+'</td><td>'+(p.cpu==null?'—':esc(p.cpu)+'%')+'</td><td>'+esc(processSize(p.rss))+'</td><td>'+(p.count??'—')+'</td><td>'+catalogLeakBadge(c,p)+'</td></tr>').join('');
 const p=c.selected,out=$('#catDetail');
 if(!p){
  out.innerHTML='<div class="cat-prompt" role="status">'+icon('mouse-pointer-click')+'<h3>'+(rows.length?'选择进程查看详情':c.rows.length?'没有匹配结果':'暂无进程快照')+'</h3><p>'+esc(c.selectionNote||(rows.length?'点击进程名称，查看运行状态、内存和服务配置。':c.rows.length?'请调整搜索词或筛选条件。':'点击“手动刷新进程”获取一次快照。'))+'</p></div>';icons();return
 }
 const cfg=c.items.get(p.name);
 const link=pid=>{
  const n=c.rows.find(t=>t.pid===pid);
  return n?'<button class="link" data-cat="jump" data-index="'+c.all.indexOf(n)+'">'+esc(catalogRow(n))+'</button>':esc(pid??'—')
 };
 const field=(k,v)=>'<div class="line"><span class="muted">'+k+'</span><div class="grow"></div><div>'+v+'</div></div>';
 const deps=(cfg?.depends||[]).map(n=>{
  const peers=c.rows.filter(r=>r.name===n);
  return peers.length?peers.map(t=>link(t.pid)).join(' '):esc(n)+' · 快照未见'
 });
 const reverse=[...c.items.values()].filter(t=>t.depends.includes(p.name)).map(t=>esc(t.name));
 const children=p.children||[];
 const metric=(k,v)=>'<div><small>'+k+'</small><strong>'+v+'</strong></div>';
 out.innerHTML='<div class="cat-identity">'+icon('cpu')+'<div><h2>'+esc(p.name)+'</h2><small>'+(p.pid?'PID '+p.pid+' · ':'')+catalogBadge(c,p)+'</small></div>'+catalogState(p)+'</div>'+
  '<div class="cat-source">'+esc(c.device.ip)+' · '+(p.pid?'快照 '+esc(stamp(c.data.stamp)):'本地配置 · 无运行记录')+'</div>'+
  '<div class="cat-metrics">'+metric('CPU',p.cpu==null?'—':esc(p.cpu)+'%')+metric('内存 RSS',esc(processSize(p.rss)))+metric('线程',p.count??'—')+'</div>'+
  (p.pid&&p.cpu==null?'<small>计算 CPU 使用率需要同一进程的两次有效快照。</small>':'')+
  catalogCheckPanel(c,p)+
  (p.leak?.state==='enabled'&&p.pid&&!isSystem(p)?'<div class="cat-buttons"><button class="primary" data-cat="watchLeak">查看实时内存</button><button class="outline" data-cat="recover">恢复原始配置</button></div>':'')+
  (p.pid&&!isSystem(p)?'<div class="cat-buttons"><button class="primary" data-cat="autoenable">一键启用 mleak</button><button class="outline" data-cat="autorestore">恢复原始配置</button><button class="outline" data-cat="verifyLeak">核验 mleak</button><button class="outline" data-cat="managed">受控服务管理</button></div><div role="status" id="catVerification"></div>':'')+
  (p.pid&&!isSystem(p)&&!c.adapters.has(p.name)?'<div class="cat-buttons"><button class="outline" data-cat="impact">查看重启影响</button></div>':'')+
  '<details class="cat-profile" open><summary>启动与进程关系 <small>子进程 '+children.length+'</small></summary>'+field('启动线索',esc(catalogLaunch(p)))+field('父进程',link(p.ppid))+
  field('子进程',children.length>2?'<details><summary>'+children.length+' 个进程</summary><div>'+children.map(link).join(' ')+'</div></details>':children.map(link).join(' ')||'—')+
  '</details><details class="cat-profile"><summary>服务配置 <small>'+(cfg?'已配置':'未配置')+' · 仅保存在平台</small></summary><h3>启动和依赖<button class="link" data-cat="edit">'+icon('pencil')+(cfg?'编辑配置':'添加配置')+'</button></h3>'+
  (cfg?field('程序路径',esc(cfg.path||'未配置'))+field('启动方式',esc(catalogStarts[cfg.start]))+field('依赖',deps.join('、')||'未登记')+field('被依赖',reverse.join('、')||'未登记'):'<small>尚未配置启动方式和依赖。配置仅保存在平台。</small>'+(reverse.length?field('被依赖',reverse.join('、')):''))+
  '</details><details class="cat-profile"><summary>兼容性初筛 <small>'+esc(c.data.arch||'未知架构')+' · '+c.data.builds.length+' 个构建</small></summary>'+field('设备架构',esc(c.data.arch||'未知'))+
  (cfg?.arch?field('配置目标',esc(cfg.arch)+' · '+catalogMatches[cfg.match]):'')+
  (c.data.builds.map(b=>field(esc(b.id),esc(b.target)+' · '+catalogMatches[b.match])).join('')||'<small>暂无可比对的本地构建</small>')+
  '<small>仅比对架构，ABI 和动态库版本仍需核验。</small></details>'+
  (c.adapters.has(p.name)&&p.pid!==1&&p.launch!=='kernel'?'<div class="cat-buttons">'+catalogDebug(p.name)+'</div>':'');
 icons()
}
function catalogForm(c,name=''){
 if(c.loading)return;
 const cfg=c.items.get(name)||{};
 show('catalogProfile',cfg.name?'编辑进程配置':'手动新增进程配置',
 '<p>'+esc(c.device.ip)+' · 仅保存在平台，按进程名匹配。不会下发命令。</p>'+
 '<div class="cat-form"><label>进程名称<input required name="name" maxlength="96" '+(cfg.name?'readonly':'')+' value="'+esc(name)+'"></label>'+
 '<label>程序绝对路径（选填）<input name="path" maxlength="256" value="'+esc(cfg.path||'')+'"></label>'+
 '<label>启动方式<select name="start">'+Object.entries(catalogStarts).map(([k,v])=>'<option value="'+k+'" '+(cfg.start===k?'selected':'')+'>'+v+'</option>').join('')+'</select></label>'+
 '<label>依赖的进程名（逗号分隔）<input name="depends" value="'+esc(cfg.depends?.join(', ')||'')+'"></label>'+
 '<label>目标架构或工具链三元组（选填）<input name="arch" value="'+esc(cfg.arch||'')+'"></label></div>','保存配置');
 c.edit=cfg.name
}
async function saveCatalog(data){
 const c=catalogPage;
 if(!c||!catalogLive(c)||c.loading)throw Error('请重新选择设备');
 for(const k of ['name','path','arch'])data[k]=data[k].trim();
 if(!c.edit&&c.items.has(data.name))throw Error('已有同名配置，请选择该项后编辑');
 data.depends=[...new Set(data.depends.split(/[,，]/).map(x=>x.trim()).filter(Boolean))];
 await readCatalog(c,'save',data)
}

function catalogLeakBadge(c,p){
 if(!p.pid||isSystem(p))return '—';
 const m=p.leak;
 const label=m?.state==='enabled'?'已启用':m?.state==='pending'?'待核验':c.data.detection==='checked'?'未检测到':'未知';
 return '<span class="cat-leak '+(m?.state==='enabled'?'on':m?'pending':'')+'">'+label+(m?.port?' · '+Number(m.port):'')+'</span>'
}
function catalogCheckPanel(c,p){
 if(!p.pid||isSystem(p))return '';
 const m=p.leak;
 let text='未找到匹配此进程的 mleak 统计。未检测到不代表服务已关闭。';
 if(c.data.detection==='unknown')text='当前快照缺少识别信息或已过期。可在冷却结束后刷新进程。';
 if(c.data.detection==='partial')text='服务核验不完整，暂时无法确认此进程。请稍后刷新。';
 if(m?.state==='pending')text='已匹配本次启动的管理会话，尚无近期统计，请在实机调试中重新核验。';
 if(m?.state==='enabled')text=esc(m.source)+' · '+esc(stamp(m.checked))+' · 名称和 PID 与快照一致';
 return '<div class="cat-check"><h3>'+icon('activity')+'mleak 快照 '+catalogLeakBadge(c,p)+'</h3><small>'+text+'</small>'+
  (m?.state==='enabled'?'<div class="cat-metrics"><div><small>未释放</small><strong>'+esc(m.live_bytes<1024?m.live_bytes+' B':processSize(m.live_bytes/1024))+'</strong></div>'+
   '<div><small>存活块数</small><strong>'+esc(processNumber(m.live_blocks,0))+'</strong></div>'+
   '<div><small>RSS</small><strong>'+esc(processSize(m.vm_rss_kb))+'</strong></div></div>':'')+
  '<details><summary>识别依据</summary><small>随快照核对管理会话、已登记服务、近期统计和默认历史文件。仅在统计匹配后显示已启用。自定义路径、仅板内监听或 PID 复用可能影响判断。不会遍历网络端口。</small></details></div>'
}
async function catalogImpact(c,b){
 const p=c.selected;
 show('impact','重启影响 · 只读检查','正在核对设备上的目标实例和启动脚本…','');
 $('#submit').disabled=true;
 const version=dialogVersion;
 try{
  const d=await api('catalog',{op:'impact',device:c.device.id,ip:c.device.ip,pid:p.pid,start:p.start,name:p.name});
  if(version!==dialogVersion||!dialog.open)return;
  $('#fields').innerHTML='<h3>'+esc(p.name)+' · PID '+Number(p.pid)+'</h3><p>'+esc(c.device.ip)+' · '+(d.scripts.map(esc).join('、')||'未识别启动脚本')+'</p>'+
   '<h3>当前可识别的受影响实例</h3>'+d.instances.map(r=>'<div class="line">'+esc(r.name)+' · PID '+Number(r.pid)+'</div>').join('')+
   '<p class="danger">'+(d.shared?'停止操作可能涉及多个目标。':'未发现其他直接目标，仍需核对业务依赖。')+'</p><small>按同名进程及脚本中的 killall 目标核对。间接调用和动态命令可能影响其他服务。</small>';
 }catch(e){if(version===dialogVersion&&dialog.open)$('#fields').textContent=e.message}
}

let managedRequest=null,registrationRequest=null;
const managedLabels={enable:'启用 mleak',restart:'重启服务',restore:'恢复原始配置'};
function managedSummary(req,r){
 const state=r.mode==='normal'?'原始配置':r.verified?'mleak 已核验':'调试配置 · mleak 未核验';
 return '<h3>'+esc(req.name)+' · PID '+Number(r.pid)+'</h3><p>'+esc(req.ip)+' · '+state+
  (r.port?' · 端口 '+Number(r.port):'')+'</p>'+
  (r.port&&!r.verified?'<p class="danger">尚未收到名称和 PID 一致的统计，请核对服务及端口。</p>':'')
}
function catalogVerifiedPort(p,r){
 return r.pid===p.pid&&r.start===p.start&&r.mode==='mleak'&&r.verified===true&&validMemPort(r.port)?r.port:0
}
async function verifyCatalogLeak(c,b){
 const p=c.selected,out=$('#catVerification');
 if(!p||isSystem(p)||!out)return;
 if(c.verifying){out.textContent='上一次核验尚未完成，请稍后再试。';return}
 if(!Number.isSafeInteger(p.start)||p.start<=0){out.textContent='缺少启动时间，请刷新进程。';return}
 c.verifying=true;b.disabled=true;
 out.textContent='正在核对设备登记、进程实例和内存统计…';
 const active=()=>catalogLive(c)&&c.selected===p&&out.isConnected;
 try{
  const r=await api('managed',{device:c.device.id,ip:c.device.ip,name:p.name,pid:p.pid,start:p.start,op:'status'});
  if(!active())return;
  if(r.pid!==p.pid||r.start!==p.start){out.textContent='实例已变化，请刷新进程。';return}
  const port=catalogVerifiedPort(p,r);
  if(!port){out.textContent=r.mode==='normal'?'当前使用原始配置。':'尚未取得与该实例一致的 mleak 统计。';return}
  out.textContent='已核验 · PID '+p.pid+' · 端口 '+port+' ';
  const link=document.createElement('button');
  link.type='button';link.className='link';link.textContent='查看实时内存';
  link.onclick=()=>{if(active())openCatalogMemory(c,p,port)};
  out.appendChild(link)
 }catch(e){if(active())out.textContent=e.message}
 finally{c.verifying=false;b.disabled=false}
}
function watchCatalogLeak(c){
 const p=c.selected;
 if(!catalogLive(c)||p.leak?.state!=='enabled'||!validMemPort(p.leak.port))return notify('请刷新进程后核对 mleak 端口');
 openCatalogMemory(c,p,p.leak.port)
}
function openCatalogMemory(c,p,port){
 catalogMemoryTarget={device:c.device.id,ip:c.device.ip,name:p.name,pid:p.pid,port};
 homeJump=null;leakSelection=leakFilter=null;allocPick=[];go('memory')
}
async function openManaged(c,recover=false){
 const p=c.selected,req={device:c.device.id,ip:c.device.ip,name:p.name,pid:p.pid,start:p.start};
 managedRequest=null;
 show('managedInfo','受控服务管理','正在核对设备登记和进程实例…','');
 const version=dialogVersion;
 try{
  const r=await api('managed',{...req,op:'status'});
  if(!dialog.open||dialogVersion!==version)return;
  if(recover){
   if(r.mode!=='mleak'||!r.ready||!r.verified||r.port!==p.leak.port){
    $('#fields').innerHTML=managedSummary(req,r)+'<p>未确认可恢复的调试会话，未重启服务。请刷新状态。</p>';return
   }
   show('managed','恢复原始配置',managedSummary(req,r)+
    '<p class="danger">将重启服务并停止 mleak，关联业务可能短暂中断。</p>'+
    '<label>服务管理密钥<input type="password" required name="key" autocomplete="off" minlength="32" maxlength="128"></label>','确认恢复并重启');
   managedRequest={...req,op:'restore'};return
  }
  $('#fields').innerHTML=managedSummary(req,r)+(r.ready?
   '<p>服务由设备端登记。切换配置会重启服务，关联业务可能短暂中断。</p><div class="cat-buttons">'+
   [r.mode==='normal'?'enable':'restore','restart'].map(op=>'<button type="button" class="outline" data-managed="'+op+'">'+managedLabels[op]+'</button>').join('')+'</div>':
   '<p>诊断中心尚未配置服务管理密钥，当前仅允许查询。</p>');
  $('#fields').querySelectorAll('[data-managed]').forEach(button=>button.onclick=()=>{
   const op=button.dataset.managed;
   show('managed',managedLabels[op],managedSummary(req,r)+
    '<p class="danger">将重启已登记服务，可能影响关联实例。操作失败不会自动重试。</p>'+
    '<label>服务管理密钥<input type="password" required name="key" autocomplete="off" minlength="32" maxlength="128"></label>','确认并重启');
   managedRequest={...req,op}
  })
 }catch(e){
  if(dialog.open&&dialogVersion===version){
   $('#fields').textContent=req.name+' · '+e.message;
   if(recover)return;
   if(e.message.includes('未登记')||e.message.includes('未安装')){
    const b=document.createElement('button');b.type='button';b.className='primary';b.textContent='登记启动和恢复配置';
    b.onclick=()=>registerManagedForm(req);$('#fields').appendChild(b)
   }
  }
 }
}
async function submitManaged(data){
 if(!managedRequest)return;
 const req=managedRequest;
 managedRequest=null;
 show('managedInfo','正在执行服务操作','请等待设备响应。关闭窗口不会取消操作。','');
 const version=dialogVersion;
 try{
  const r=await api('managed',{...req,key:data.key});
  if(dialog.open&&dialogVersion===version)$('#fields').innerHTML=managedSummary(req,r)+
   '<p>设备报告 PID '+Number(req.pid)+' → '+Number(r.pid)+'。进程列表保留上次快照，请刷新后核对业务状态。</p>'
 }catch(e){if(dialog.open&&dialogVersion===version)$('#fields').textContent=e.message}
 finally{if(dialog.open&&dialogVersion===version)$('#title').textContent=managedLabels[req.op]+' · 操作结果'}
}

function registerManagedForm(req){
 registrationRequest=req;
 show('registerManaged','登记启动和恢复配置',
  '<p>'+esc(req.name)+' · '+esc(req.ip)+' · PID '+Number(req.pid)+'</p>'+
  '<p>读取设备原始启动脚本，保存正常和 mleak 配置到 /var。登记完成后再确认启用。</p>'+
  '<label>原始启动脚本<input name="script" required placeholder="/etc/init.d/service"></label>'+
  '<label>程序路径<input name="exe" required placeholder="/usr/local/bin/program"></label>'+
  '<label>设备已有 mleak 库<input name="library" required placeholder="/var/.../libmleak.so"></label>'+
  '<label>监听端口<input name="port" type="number" required value="18080"></label>'+
  '<label>管理密钥<input name="key" type="password" required autocomplete="off"></label>'+
  '<small>当前支持脚本中直接使用绝对路径启动的服务。恢复使用保存的原始脚本，重启可能联动其他业务。BMC 重启后 /var 配置会丢失。</small>',
  '登记配置')
}
async function registerManaged(data){
 if(!registrationRequest)return;
 const req=registrationRequest;registrationRequest=null;
 show('managedInfo','正在登记','正在核对设备文件和动态库…','');
 const version=dialogVersion;
 try{
  const r=await api('managed',{...req,...data,op:'register',port:Number(data.port)});
  if(dialog.open&&dialogVersion===version){
   $('#fields').textContent=r.message+' · '+r.path;
   const b=document.createElement('button');b.type='button';b.textContent='查看受控服务';b.className='primary';
   b.onclick=()=>openManaged({selected:req,device:{id:req.device,ip:req.ip}});$('#fields').appendChild(b)
  }
 }catch(e){if(dialog.open&&dialogVersion===version)$('#fields').textContent=e.message}
}

async function autoCatalogMleak(c,op){
 const p=c.selected;
 if(!p||!Number.isSafeInteger(p.start))return notify('请刷新进程');
 const req={device:c.device.id,ip:c.device.ip,name:p.name,pid:p.pid,start:p.start,op};
 show('managedInfo',op==='autoenable'?'正在启用 mleak':'正在恢复原始配置','正在自动识别和执行服务操作，可能短暂中断业务，请勿重复操作。','');
 const version=dialogVersion;
 try{
  const r=await api('managed',req);
  let status=r,note='';
  try{status=await api('managed',{...req,op:'status',pid:r.pid,start:r.start})}
  catch(e){note='<p>操作已完成，后续核验未完成。'+esc(e.message)+'。请核验状态，勿重复操作。</p>'}
  if(dialog.open&&dialogVersion===version){$('#fields').innerHTML=managedSummary(req,status)+'<p>操作完成。请刷新进程列表查看新实例。</p>'+note;$('#title').textContent=op==='autoenable'?'启用操作完成':'恢复操作完成'};
 }catch(e){if(dialog.open&&dialogVersion===version)$('#fields').textContent=e.message}
}
