'use strict';
let detachReal=null,realTicket=null,realPreparing=false,realSelected='',realPage=null;
let realService='';
let realServices=Object.create(null);
const realAPI=(ctx,data)=>api(realServices[ctx.service].route,data);
const realActions={detach:'解除调试关联',enable:'启用调试',restart:'重启调试',restore:'恢复原服务',recheck:'只读核验'};
const realPhases={detached:'已解除平台关联',normal:'正常模式',debug:'调试中',unknown:'状态待核验',running:'操作进行中'};
function realCurrent(ctx,revision=ctx.revision){
 return realPage===ctx&&view==='realdebug'&&ctx.root===$('#realRoot')&&ctx.revision===revision;
}
function realSaved(ctx){return ctx.states.find(s=>Number(s.device)===Number(ctx.device))||{}}
function realAssociated(ctx){const s=realSaved(ctx);return Boolean(s.original||s.remote||['debug','unknown','running'].includes(s.phase))}
function realText(value){return String(value??'').replace(/\/(?:home|tmp|var|Users|mnt|opt)\/[^\s，。；<>]+/g,'[已归档]')}
function realBusy(ctx){return ctx.checking||ctx.preparing||ctx.liveBusy}
function realAllowed(ctx,action){
 const c=ctx.check;
 if(realBusy(ctx))return false;
 if(action==='restore'&&ctx.error&&realSaved(ctx).original&&['unknown','debug'].includes(realSaved(ctx).phase))return true;
 if(!c)return false;
 if(action==='restore')return c.phase==='unknown'||(c.phase==='debug'&&c.managed===true);
 if(action==='restart'||action==='live')return c.phase==='debug'&&c.managed===true;
 return action==='enable'&&c.phase==='normal'&&Number.isInteger(c.pid)&&c.pid>0&&!c.stats&&c.managed!==true;
}
function realButton(key,text,i,disabled=false,kind='outline'){
 return btn(key,text,i,kind).replace('<button ','<button '+(disabled?'disabled aria-disabled="true" ':''));
}
function realBytes(n){
 if(n==null||!Number.isFinite(Number(n)))return '—';
 const v=Number(n);if(v<1024)return v.toLocaleString('zh-CN')+' B';
 if(v<1024**2)return (v/1024).toFixed(1)+' KiB';
 return (v/1024**2).toFixed(2)+' MiB';
}
function realHistory(ctx){
 const events=ctx.events.filter(e=>Number(e.device)===Number(ctx.device));
 return '<details class="real-history panel"><summary><span>'+icon('history')+'操作历史 <span class="real-count">'+events.length+'</span></span><span class="real-summary-hint">展开记录 '+icon('chevron-down')+'</span></summary><p class="real-history-note">保留每次操作当时的结果；当前状态以最近一次只读核验为准。</p>'+
  (events.length?'<ol class="real-timeline">'+events.map(e=>{
   const labels={detached:'已解除关联',normal:'正常模式',debug:'调试中',unknown:'状态待核验',not_started:'未执行',failed:'未通过',error:'未通过',ok:'已完成',success:'已完成'};
   const pids=e.before_pid!=null||e.after_pid!=null?'<span>进程 '+esc(e.before_pid??'—')+' → '+esc(e.after_pid??'—')+'</span>':'';
   return '<li><div class="real-event-heading"><strong>'+esc(realActions[e.action]||realText(e.action))+'</strong><span class="real-event-result">'+esc(labels[e.result]||realText(e.result))+'</span><time>'+esc(stamp(e.stamp))+'</time></div><p>'+esc(realText(e.note)||'此记录未附加说明。')+'</p>'+pids+'</li>';
  }).join('')+'</ol>':empty('history','暂无操作记录','这台设备的核验与操作结果会保留在这里。'))+'</details>';
}
function renderReal(ctx){
 if(!realCurrent(ctx))return;
 const device=state.devices.find(d=>Number(d.id)===Number(ctx.device)),c=ctx.check;
 const verified=Boolean(c)&&!ctx.error,managed=verified&&c.managed===true;
 const detached=realSaved(ctx).detached&&!verified&&!ctx.checking&&!ctx.error;
 const tone=detached?'warning':ctx.error?'error':ctx.checking?'checking':!verified?'idle':(c.phase==='unknown'||(c.stats&&!managed)||c.phase==='debug'&&!managed)?'warning':managed&&c.phase==='debug'?'debug':'normal';
 const label=detached?'已解除平台关联':ctx.error?'核验未完成':ctx.checking?'正在核验设备':!verified?'等待只读核验':c.phase==='debug'&&!managed?'检测到外部调试':!c.pid?'未发现目标进程':c.stats&&!managed?'检测到外部采样':c.phase==='normal'?'未启用调试':realPhases[c.phase]||'状态待核验';
 const busy=realBusy(ctx),saved=realSaved(ctx);
 const sessionBuild=Boolean(saved.original&&saved.build),versions=[...ctx.versions];
 if(sessionBuild&&!versions.some(v=>v.id===saved.build))versions.unshift({id:saved.build});
 const rows=[
  ['设备连接',ctx.checking?'检查中':ctx.error?'未确认':verified?'核验已响应':'尚未核验',verified?'ok':'muted','plug-zap'],
  ['目标进程',verified?(c.pid?'PID '+c.pid:'未发现进程'):'—',verified&&c.pid?'ok':'muted','activity'],
  ['调试会话',saved.detached?'已解除平台关联':verified?(managed?'本工具会话':'无受管会话'):realAssociated(ctx)?'已关联 · 待核验':'尚未确认',managed?'ok':'muted','shield-check'],
  ['mleak 采样',verified?(c.stats?(managed?'可读取':'外部采样 · 未接管'):'暂不可用'):'尚未确认',verified&&c.stats&&managed?'ok':'muted','chart-no-axes-combined'],
  ['业务健康','待验证','muted','clipboard-check']
 ];
 const summary=detached?'未操作 BMC，mleak 可能仍在运行。原会话已归档，设备端状态未确认。':ctx.error?ctx.error:ctx.checking?'正在读取设备与进程状态，请稍候。':verified?(c.note||'只读核验完成。'):realAssociated(ctx)?'已保存调试关联。可手动核验设备，或仅解除平台关联。':'先核验设备，再查看可用操作。核验不会重启服务。';
 const stats=verified?c.stats:null;
 let controls='';
 if(verified&&c.phase==='normal'&&Number.isInteger(c.pid)&&c.pid>0&&!c.stats&&!managed)controls+=realButton('realEnable:'+ctx.device,'预检启用调试','play',!ctx.build||busy,'primary');
 if(verified&&c.phase==='debug'&&managed){
  controls+=realButton('realLive:'+ctx.device,ctx.liveBusy?'正在读取…':'读取分配明细','layers',busy,'primary');
  controls+=realButton('realRestart:'+ctx.device,'预检重启调试','rotate-cw',busy||!ctx.build);
  controls+=realButton('realRestore:'+ctx.device,'预检恢复原服务','undo-2',busy);
 }else if((verified&&c.phase==='unknown')||(ctx.error&&saved.original&&['unknown','debug'].includes(saved.phase)))controls+=realButton('realRestore:'+ctx.device,'预检恢复原服务','undo-2',busy);
 if(saved.association&&['debug','unknown'].includes(saved.phase))
  controls+=realButton('realDetach:'+ctx.device,'解除调试关联','unlink',busy);
 let help=ctx.error&&saved.original&&['unknown','debug'].includes(saved.phase)?'核验未完成，当前状态未确认。已有原始会话记录，可预检恢复，或仅解除平台关联。':!verified?'完成只读核验后，这里会显示当前可用的操作。':c.phase==='unknown'?'当前状态不确定，可预检恢复，不会自动重启。':c.phase==='debug'&&!managed?'尚未确认会话归属，已阻止调试操作。':!c.pid?'未发现目标进程，暂不能启用调试。':c.stats&&!managed?'检测到外部采样，当前页面不会接管或覆盖。':'预检通过后，输入“确认”并点击执行。';
 ctx.root.innerHTML='<button class="link" id="backCatalog">← 返回进程管理</button>'+header('实机调试',ctx.service+' · 查看真实状态，按需执行维护操作',realButton('realReload',ctx.checking?'核验中…':'重新核验','refresh-cw',!device||busy))+
  '<div class="real-selector panel"><div class="real-device-icon">'+icon('server')+'</div><label for="realDevice"><span>选择目标设备</span><select id="realDevice">'+(state.devices.length?state.devices.map(d=>'<option value="'+Number(d.id)+'" '+(Number(d.id)===Number(ctx.device)?'selected':'')+'>'+esc(d.name&&d.name!==d.ip?d.name+' · '+d.ip:d.ip)+'</option>').join(''):'<option value="">尚未登记设备</option>')+'</select></label><label>目标进程<select id="realService" '+(busy?'disabled':'')+'>'+Object.keys(realServices).map(k=>'<option '+(k===ctx.service?'selected':'')+'>'+k+'</option>').join('')+'</select></label><div class="real-readonly">'+icon('shield-check')+'<div><strong>只读核验</strong><span>手动核验才读取设备，不轮询</span></div></div></div>'+
  (!device?'<article class="panel">'+empty('server','先登记一台设备','请在设备管理中添加 BMC 并保存 SSH 凭据。',btn('nav:devices','前往设备管理','arrow-right','primary'))+'</article>':
  '<div class="real-overview panel" data-tone="'+tone+'" aria-busy="'+Boolean(ctx.checking)+'"><div class="real-overview-top"><div><span class="real-eyebrow">'+esc(device.ip)+' / 当前核验</span><h2><span class="real-status-dot"></span>'+esc(label)+'</h2></div><span class="real-checked">'+icon('clock-3')+(verified?esc(stamp(c.checked)):'尚无有效核验结果')+'</span></div><p class="real-status-note" role="status" aria-live="polite">'+esc(realText(summary))+'</p><div class="real-status-grid">'+rows.map(([name,value,kind,i])=>'<div class="real-status-item"><span>'+icon(i)+name+'</span><strong class="real-'+kind+'">'+esc(value)+'</strong></div>').join('')+'</div></div>'+
  '<div class="real-workspace"><div class="real-metrics-area"><div class="real-section-heading"><h2>内存快照</h2><span>最近一次核验'+(stats&&!managed?' · 外部采样':'')+'</span></div><div class="real-metrics">'+[
   ['存活内存',realBytes(stats?.live_bytes),'当前仍在使用的分配','memory-stick'],
   ['存活分配',stats?.live_blocks==null?'—':Number(stats.live_blocks).toLocaleString('zh-CN'),'个内存块','layers'],
   ['进程 RSS',stats?.vm_rss_kb==null?'—':realBytes(Number(stats.vm_rss_kb)*1024),'驻留物理内存','chart-no-axes-combined']
  ].map(([name,value,note,i])=>'<article class="real-metric panel"><span>'+icon(i)+name+'</span><strong>'+esc(value)+'</strong><small>'+note+'</small></article>').join('')+'</div><div class="real-business-note">'+icon('info')+'<p>进程存在或采样可用不代表业务健康。目标服务及其依赖业务仍需单独验证。</p></div></div>'+
  '<article class="real-operation panel"><div class="real-section-heading"><h2>会话操作</h2><span>'+icon('lock-keyhole')+'人工确认</span></div><label for="realBuild">'+(sessionBuild?'会话原构建（固定）':'调试构建')+'<select id="realBuild" '+(busy||sessionBuild?'disabled':'')+'>'+(!versions.length?'<option value="">暂无可用构建</option>':versions.map(v=>'<option value="'+esc(v.id)+'" '+(v.id===ctx.build?'selected':'')+'>'+esc(v.id)+'</option>').join(''))+'</select></label>'+(!ctx.versions.length?'<p><a href="#toolchains">前往工具链管理准备构建</a></p>':'')+'<div class="real-operation-buttons">'+controls+'</div><p>'+esc(help)+'</p>'+'</article></div>'+
  '<p id="precheckError" class="real-inline-error" role="alert" '+(ctx.actionError?'':'hidden')+'>'+esc(realText(ctx.actionError))+'</p><div id="realLive">'+(ctx.live||'')+'</div>'+
  '<details class="real-impact"><summary>'+icon('triangle-alert')+'操作影响与维护提示'+icon('chevron-down')+'</summary><p>'+esc(ctx.impact)+'</p><p>存在活动 SOL 会话时禁止操作。异常后不会自动重试或恢复；每次真实操作都需要重新预检并人工确认。</p></details>')+
  (device?realHistory(ctx):'');
 $('#backCatalog').onclick=()=>mountCatalog('latest');
 const service=$('#realService');if(service)service.onchange=e=>{realService=e.target.value;mountReal()};
 const selector=$('#realDevice');if(selector)selector.onchange=e=>selectReal(ctx,e.target.value);
 const build=$('#realBuild');if(build)build.onchange=e=>{ctx.build=e.target.value;renderReal(ctx)};
 icons();
}
async function mountReal(){
 const previous=realPage;
 const ctx={root:null,revision:0,device:realSelected,service:realService,states:[],events:[],versions:[],check:null,error:'',actionError:'',live:'',checking:false,preparing:false,liveBusy:false,build:previous?.build||''};
 realPage=ctx;page.innerHTML='<div id="realRoot"><div class="real-loading panel" role="status">'+icon('loader-circle')+'正在读取调试会话…</div></div>';ctx.root=$('#realRoot');icons();
 try{
  const [r,t]=await Promise.all([realAPI(ctx,{op:'state'}),api('toolchains',{op:'list'}).catch(()=>({versions:[]}))]);
  if(!realCurrent(ctx))return;
  ctx.states=r.states||[];ctx.events=r.events||[];ctx.impact=r.impact||'';ctx.versions=(t.versions||[]).filter(v=>v.ok&&(v.manifest?.adapter===realServices[ctx.service].adapter||v.manifest?.adapters?.includes(realServices[ctx.service].adapter)));
  if(!state.devices.some(d=>String(d.id)===String(ctx.device)))ctx.device=String(state.devices[0]?.id||'');
  if(realSaved(ctx).original&&realSaved(ctx).build)ctx.build=realSaved(ctx).build;
  else if(!ctx.versions.some(v=>v.id===ctx.build))ctx.build=ctx.versions[0]?.id||'';
  realSelected=ctx.device;renderReal(ctx);

 }catch(e){if(realCurrent(ctx)){ctx.root.innerHTML='<button class="link" id="backCatalog">← 返回进程管理</button>'+header('实机调试','会话信息暂不可用',btn('realRetry','重新加载','refresh-cw'))+'<div class="panel real-inline-error" role="alert">'+esc(realText(e.message))+'</div>';icons()}}
}
function selectReal(ctx,id){
 if(!realCurrent(ctx)||String(id)===String(ctx.device))return;
 ctx.revision++;ctx.device=String(id);chooseBmc(id);realSelected=ctx.device;ctx.build=realSaved(ctx).original&&realSaved(ctx).build?realSaved(ctx).build:ctx.versions[0]?.id||'';ctx.check=null;ctx.error='';ctx.actionError='';ctx.live='';ctx.checking=false;ctx.preparing=false;ctx.liveBusy=false;
 renderReal(ctx);
}
async function recheckReal(ctx){
 if(!realCurrent(ctx)||!ctx.device||realBusy(ctx))return;
 const revision=ctx.revision,device=Number(ctx.device);
 ctx.checking=true;ctx.check=null;ctx.error='';ctx.actionError='';ctx.live='';renderReal(ctx);
 try{
  const c=await realAPI(ctx,{op:'recheck',device});
  if(!realCurrent(ctx,revision))return;
  ctx.check=c;
  try{const r=await realAPI(ctx,{op:'state'});if(realCurrent(ctx,revision)){ctx.states=r.states||[];ctx.events=r.events||[]}}catch(e){if(realCurrent(ctx,revision))ctx.actionError='本次核验完成，但操作历史暂时无法更新。'}
 }catch(e){if(realCurrent(ctx,revision)){ctx.check=null;ctx.error=e.message}}
 finally{if(realCurrent(ctx,revision)){ctx.checking=false;renderReal(ctx)}}
}
async function realAction(key,id){
 const ctx=realPage;if(key==='realRetry')return mountReal();if(!ctx||!realCurrent(ctx))return;
 if(key==='realReload')return recheckReal(ctx);
 if(Number(id)!==Number(ctx.device))return;
 const revision=ctx.revision;
 try{
  if(key==='realDetach'){
   const saved=realSaved(ctx),device=state.devices.find(d=>Number(d.id)===Number(id));
   if(!device||realBusy(ctx)||!saved.association||!['debug','unknown'].includes(saved.phase))return;
   show('detachReal','解除调试关联','<h3>'+esc(device.ip)+' · '+esc(ctx.service)+'</h3>'+
    '<p>只解除这个进程与平台的关联，保留原始配置副本和操作历史。其他进程的关联不变。</p>'+
    '<p class="real-inline-error">不会连接 BMC 或重启进程。mleak 可能仍在运行，解除后无法再从当前会话一键恢复原服务。</p>','确认解除关联');
   const version=dialogVersion;
   detachReal=async()=>{
    if(version!==dialogVersion||!realCurrent(ctx,revision)||realBusy(ctx))throw Error('页面已变化，请重新选择');
    await realAPI(ctx,{op:'detach',device:Number(id),ip:device.ip,association:saved.association,confirm:true});
    if(realCurrent(ctx,revision))await mountReal();
    if(version===dialogVersion){dialog.close();notify('已解除平台关联，未操作 BMC')}
   };
   return
  }
  if(key==='realLive'){
   if(!realAllowed(ctx,'live'))return;
   ctx.liveBusy=true;ctx.actionError='';renderReal(ctx);
   try{
    const d=await realAPI(ctx,{op:'live',device:Number(id)});if(!realCurrent(ctx,revision))return;
    const b=d.blocks;
    ctx.live='<article class="panel real-live-panel"><div class="real-section-heading"><h2>实时分配明细</h2><span>PID '+esc(d.stats.pid)+'</span></div><p>存活 '+esc(realBytes(d.stats.live_bytes))+' · 显示 '+esc(b.shown)+' / '+esc(b.total)+' 条'+(b.truncated?'（已截断）':'')+'</p><div class="real-archive-links"><a href="#allocations">打开分配分析 '+icon('arrow-up-right')+'</a><a href="#memory">查看内存历史 '+icon('arrow-up-right')+'</a></div>'+listBox(['地址','大小','函数','模块','线程'],b.blocks.map(x=>[esc(x.ptr),esc(x.size),esc(x.func),esc(x.module),esc(x.thread)]),'暂无存活分配')+'</article>';
   }catch(e){if(realCurrent(ctx,revision)){ctx.check=null;ctx.live='';ctx.error=e.message}}
   finally{if(realCurrent(ctx,revision)){ctx.liveBusy=false;renderReal(ctx)}}return;
  }
  const action={realEnable:'enable',realRestart:'restart',realRestore:'restore'}[key];
  if(!action||!realAllowed(ctx,action)||realPreparing||dialog.open)return;
  if(action!=='restore'&&!ctx.build)return;
  realPreparing=true;ctx.preparing=true;ctx.actionError='';renderReal(ctx);
  let t;
  try{t=await realAPI(ctx,{op:'prepare',adapter:realServices[ctx.service].adapter,device:Number(id),action,build:ctx.build})}
  catch(e){if(realCurrent(ctx,revision)){ctx.check=null;ctx.error=e.message}return}
  finally{realPreparing=false;if(realCurrent(ctx,revision)){ctx.preparing=false;renderReal(ctx)}}
  if(!realCurrent(ctx,revision)||dialog.open){await realAPI(ctx,{op:'cancel',ticket:t.ticket});return}
  realTicket={id:t.ticket,ctx,revision,device:Number(id)};
  show('realdebug','真实操作确认 · '+realActions[action],'<h3>'+esc(t.ip)+' · '+esc(ctx.service)+'</h3><p class="danger">'+esc(t.impact)+'</p><p>本次仅执行一次'+realActions[action]+'，90 秒有效；失败不会自动恢复或重启。业务功能需后续验证。</p><p>原进程 '+esc(t.before?.target?.[0]?.[0]||'未运行')+'；构建 '+esc(t.build)+'</p>'+fields([['confirm','请输入“'+esc(t.phrase)+'”','确认']]),'确认执行真实操作');
 }catch(e){if(realCurrent(ctx,revision)){ctx.actionError=e.message;renderReal(ctx)}}
}
async function confirmReal(confirm){
 const ticket=realTicket;
 if(!ticket||!realCurrent(ticket.ctx,ticket.revision)||Number(ticket.ctx.device)!==ticket.device)throw Error('设备或页面已变化，请重新预检。');
 const r=await realAPI(ticket.ctx,{op:'confirm',ticket:ticket.id,confirm});if(realTicket!==ticket)return;realTicket=null;
 if(realCurrent(ticket.ctx,ticket.revision)){notify((realPhases[r.state.phase]||'操作已记录')+' · '+realText(r.state.note));await mountReal()}
}
document.querySelector('dialog').addEventListener('close',()=>{
 if(realTicket){const ticket=realTicket;realTicket=null;realAPI(ticket.ctx,{op:'cancel',ticket:ticket.id}).catch(()=>{})}
});
window.addEventListener('hashchange',()=>{
 if(view!=='realdebug'&&realTicket){const ticket=realTicket;realTicket=null;realAPI(ticket.ctx,{op:'cancel',ticket:ticket.id}).catch(()=>{});if(dialog.open&&modal==='realdebug')dialog.close()}
});
