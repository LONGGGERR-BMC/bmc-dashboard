'use strict';
let toolRecords=[],toolTrash=[],toolData,toolFilter='',toolNote='',toolBusy='';
function toolForm(t,remove=false){
 const title=remove?'删除工具链登记':t?'编辑工具链':'新增工具链';
 const location=t?.prefix||'';
 const content=remove?'<h3>'+esc(t.name)+'</h3><p>将移除这套工具链及其 '+t.paths.length+' 个路径的登记。保留服务器目录、上传包和所有历史产物。重新扫描会跳过该工具链，可手动添加恢复。</p>':
  '<label>工具链名称<input id="gccName" maxlength="80" placeholder="例如 ARM Linux" value="'+esc(t?.name)+'"></label>'+
  '<label>GCC 路径或前缀<input id="gccPath" list="gccCopies" value="'+esc(location)+'" placeholder="填写受信 SDK 中的 GCC 绝对路径"></label>'+
  '<datalist id="gccCopies">'+(t?.paths||[]).map(p=>'<option value="'+esc(p)+'"></option>').join('')+'</datalist>'+
  '<p>支持已扫描的路径，或将完整 SDK 放在以下可信目录中。需要 GCC、ar、nm、readelf 及目标头文件和链接库。</p><code>'+toolData.roots.map(esc).join('<br>')+'</code>';
 show('detail',title,'<div class="tc-guide">'+content+'<div class="sdk-submit"><button type="button" id="gccSave" class="'+(remove?'danger':'primary')+'">'+(remove?'确认删除':'保存并检测')+'</button></div></div>');
 $('#gccSave').onclick=async e=>{
  const b=e.currentTarget;
  b.disabled=true;
  try{
   const req=t?{id:t.id,revision:t.revision}:{};
   await api('toolchains',remove?{op:'removeTool',...req,confirm:'确认'}:
    {op:'saveTool',...req,name:$('#gccName').value.trim(),prefix:$('#gccPath').value.trim().replace(/gcc$/,'')});
   if(b.isConnected)dialog.close();
   if(t?.id===toolFilter&&remove)toolFilter='';
   toolNote=remove?'已移除登记，历史构建仍可下载。':'已保存并检测工具链。';
   if(view==='toolchains')await mountTools()
  }catch(err){if(b.isConnected)$('#error').textContent=err.message;else notify(err.message)}
  finally{b.disabled=false}
 }
}
function uploadSdk(){
 show('detail','上传工具链压缩包','<div class="tc-guide"><p>支持 .tar.gz、.tgz、.tar.xz、.tar.bz2 和 .tar，最大 1 GiB。包内应包含 bin 目录或单层 SDK 根目录。</p>'+
  '<input id="sdkFile" type="file" accept=".tar.gz,.tgz,.tar.xz,.tar.bz2,.tar">'+
  '<p>文件先保存至隔离区。管理员在编译服务器核实来源和 SHA256 并导入后，点击“扫描工具链”即可使用。</p>'+
  '<progress id="sdkProgress" max="100" value="0"></progress><div class="sdk-submit"><button id="sdkSend" class="primary" type="button">开始上传</button></div></div>');
 $('#sdkSend').onclick=e=>{
  const file=$('#sdkFile').files[0],b=e.currentTarget,progress=$('#sdkProgress');
  if(!file||!file.size||file.size>1073741824||!/[.](tar([.](gz|bz2|xz))?|tgz)$/i.test(file.name)){
   $('#error').textContent='请选择支持的压缩包，最大 1 GiB';return
  }
  b.disabled=true;
  materialUpload(file,'sdk').then(r=>{
   if(b.isConnected)dialog.close();
   toolNote='上传完成 · SHA256 '+r.sha256;
   if(view==='toolchains')mountTools()
  }).catch(err=>{
   if(b.isConnected)$('#error').textContent=err.message;else notify(err.message)
  }).finally(()=>{b.disabled=false;b.textContent='开始上传'})

 }
}
function uploadList(rows){
 if(!rows.length)return '';
 return '<details class="panel box sdk-inbox" '+(rows.some(x=>!x.approved)?'open':'')+'><summary>上传记录 · '+rows.length+'</summary>'+
  rows.map(r=>'<div class="line"><div><b>'+esc(r.name)+'</b> · '+trashSize(r.size)+'<br><code>SHA256 '+esc(r.sha256)+'</code></div><span class="'+(r.approved?'ok':'muted')+'">'+(r.approved?'已导入':'待管理员核验')+'</span></div>').join('')+
  '<p>管理员请先从可信来源独立核对摘要，再在当前服务发布目录执行 <code>python3 -BS sdk_import.py &lt;已核实的 SHA256&gt;</code>，完成后重新扫描。</p></details>'
}
function toolTable(data,filtered=false){
 const rows=data.tools.map(t=>{
  const enabled=t.ready&&!data.missing.length;
  return ['<b>'+esc(t.name)+'</b><br>'+btn('toolPaths:'+t.id,t.paths.length+' 个路径 · '+t.digest.slice(0,10),'','link'),
   '<b>'+esc(({arm:'ARM32',arm64:'ARM64',x86:'x86',x86_64:'x86_64'})[t.arch]||'未知')+'</b><br><small>'+esc(t.target)+'</small>',
   'GCC '+esc(t.version),'<span class="sdk-status '+(enabled?'ok':'danger')+'">'+(enabled?'可编译':t.ready?'缺少源码':'路径失效')+'</span>',
   rowActions(t.name,'<button class="primary" data-act="toolBuild:'+t.id+'" '+(!enabled||toolBusy||data.busy?'disabled':'')+'>'+icon('hammer')+(toolBusy===t.id?'编译中…':'编译 mleak')+'</button>'+
    btn('toolEdit:'+t.id,'编辑','','link'),btn('toolPaths:'+t.id,'路径与指纹','folder','link')+btn('toolRemove:'+t.id,'删除','trash-2','link danger'))]
 });
 return listBox(['工具链名称 / 来源','目标架构','编译器','状态','操作'],rows,filtered?empty('search','没有匹配的工具链','请调整关键词或状态。'):empty('wrench','尚未发现工具链','上传完整 SDK，或在可信目录放入工具链后重新扫描。'))
}
function filterTools(){
 const q=$('#sdkSearch').value.trim().toLowerCase(),state=$('#sdkState').value;
 const tools=toolData.tools.filter(t=>{
  const ready=t.ready&&!toolData.missing.length;
  return (!state||ready===(state==='ready'))&&[t.name,t.arch,t.target,t.version,t.digest,...t.paths].join(' ').toLowerCase().includes(q)
 });
 $('#sdkList').innerHTML=toolTable({...toolData,tools},!!(state||q));
 $('#sdkCount').textContent=tools.length+' / '+toolData.tools.length+' 套';
 icons()
}
function drawArtifacts(){
 const q=$('#buildQuery').value.trim().toLowerCase();
 const records=toolRecords.filter(r=>(!toolFilter||(r.tool_id||'legacy')===toolFilter)&&[r.id,r.tool_name,r.platform_name,r.manifest?.target,r.manifest?.compiler].join(' ').toLowerCase().includes(q));

 const rows=records.map(r=>{
  const m=r.manifest,id=esc(r.id),reasons=r.blocked||[];
  const removal=reasons.length?btn('toolBlocked:'+id,'删除受保护','lock','outline'):btn('toolDelete:'+id,'删除','trash-2','link danger');
  return ['<b>'+id+'</b><br><small>'+stamp(r.stamp)+'</small>',esc(r.tool_name||r.platform_name||'历史构建')+'<br><small>'+esc(m?.target)+'</small>',
   r.ok?'GCC '+esc(m.compiler):'—',r.ok?'<span class="ok">构建通过</span>':esc(r.error),
   r.ok?rowActions(r.id,btn('toolInfo:'+id,'详情','','link')+'<a class="toolLink" href="/mleak-build/'+id+'" download>下载</a>',btn('toolCheck:'+id,'复核','shield-check','link')+removal):removal]
 });
 $('#buildCount').textContent=rows.length+' / '+toolRecords.length+' 个版本';
 $('#buildRows').innerHTML=listBox(['构建版本','工具链 / 目标','编译器','结果','操作'],rows,toolRecords.length?empty('search','无匹配产物','请调整搜索条件。'):empty('package','暂无编译产物','在上方选择工具链并点击“编译 mleak”。'));
 icons()
}
function toolOverview(data){
 const counters=[['可编译',data.missing.length?0:data.tools.filter(t=>t.ready).length,'hammer'],['待核验上传',data.uploads.filter(x=>!x.approved).length,'inbox'],['构建通过',data.versions.filter(v=>v.ok).length,'package-check'],['回收站',data.trash.length,'trash-2']];
 return '<div class="sdk-counts">'+counters.map(([k,n,i])=>'<div>'+icon(i)+'<span>'+k+'</span><strong>'+n+'</strong></div>').join('')+'</div>'
}
async function mountTools(){
 const previous=$('#toolRoot');
 if(!previous)page.innerHTML='<div id="toolRoot">正在读取工具链，首次扫描会计算 SDK 指纹…</div>';
 const root=$('#toolRoot'),request=Symbol();
 root.toolRequest=request;
 try{
  const data=await api('toolchains',{op:'list',catalog:true});
  if(root!==$('#toolRoot')||root.toolRequest!==request)return;
  const inputs=['sdkSearch','sdkState','buildQuery'];
  const values=inputs.map(id=>$('#'+id)?.value||'');
  const active=document.activeElement,focusId=active?.id;
  const cursor=active?.selectionStart,end=active?.selectionEnd;
  toolData=data;toolRecords=data.versions;toolTrash=data.trash;
  if(!toolRecords.some(r=>(r.tool_id||'legacy')===toolFilter))toolFilter='';
  if(!toolNote&&data.report.warnings?.length)toolNote=data.report.warnings.join(' · ');
  const names=new Map(toolRecords.map(r=>[r.tool_id||'legacy',r.tool_name||'历史构建']));
  root.innerHTML=header('工具链管理','使用完整 GCC 工具链独立编译 mleak，无需固件工程或设备镜像。',
   btn('toolReload','刷新','refresh-cw')+btn('toolScan','扫描工具链','scan')+btn('toolUpload','上传压缩包','upload')+btn('toolNew','新增工具链','plus','primary'))+
   toolOverview(data)+
   '<div class="row sdk-bar"><h2>工具链</h2><small id="sdkCount" role="status"></small><span class="grow"></span><input id="sdkSearch" type="search" placeholder="名称、架构、版本、路径或指纹" aria-label="搜索工具链"><select id="sdkState" aria-label="编译条件"><option value="">全部状态</option><option value="ready">可编译</option><option value="missing">需要处理</option></select></div>'+
   (toolNote?'<div class="sdk-note">'+esc(toolNote)+'</div>':'')+
   (data.missing.length?'<p class="danger">源码缺失 · '+esc(data.missing.join('、'))+'</p>':'')+
   '<div id="sdkList"></div><details class="sdk-source"><summary>mleak 源码 · '+(data.missing.length?'待补齐':'4 / 4')+'</summary><code>'+esc(data.source)+'</code></details>'+
   uploadList(data.uploads)+'<div id="sdkArtifacts"><div class="row sdk-bar"><h2>编译产物</h2><small id="buildCount" role="status"></small><span class="grow"></span><input type="search" id="buildQuery" aria-label="搜索产物" placeholder="构建版本、工具链或目标架构"><select id="sdkFilter" aria-label="筛选工具链"><option value="">全部工具链</option>'+
   [...names].map(([k,v])=>'<option value="'+esc(k)+'" '+(toolFilter===k?'selected':'')+'>'+esc(v)+'</option>').join('')+'</select></div><div id="buildRows"></div></div>'+trashPanel(toolTrash)+
   '<p>下载前自动复核 SHA256。构建通过表示架构、链接和符号检查通过，设备运行环境仍需另行核验。</p>';
  inputs.forEach((id,i)=>{$('#'+id).value=values[i]});
  $('#sdkSearch').oninput=$('#sdkState').onchange=filterTools;
  $('#buildQuery').oninput=drawArtifacts;
  $('#sdkFilter').onchange=e=>{toolFilter=e.target.value;drawArtifacts()};
  filterTools();drawArtifacts();
  if(inputs.includes(focusId)||focusId==='sdkFilter'){
   const field=$('#'+focusId);
   field.focus({preventScroll:true});
   if(cursor!=null)field.setSelectionRange(cursor,end)
  }
  if(data.busy&&!toolBusy)setTimeout(()=>{if(root===$('#toolRoot')&&root.toolRequest===request)mountTools()},3000)
 }catch(e){if(root.toolRequest===request)root.textContent=e.message}
}
function trashSize(bytes){
 if(bytes==null)return '大小未知';
 return bytes>=1048576?(bytes/1048576).toFixed(2)+' MiB':Math.ceil(bytes/1024)+' KiB'
}
function trashTotal(rows){
 return rows.every(r=>Number.isFinite(r.bytes))?rows.reduce((total,r)=>total+r.bytes,0):null
}
function trashPanel(rows){
 const canClear=rows.length&&rows.every(r=>r.revision&&!r.blocked?.length);
 return '<details class="panel box" id="toolTrash"><summary style="cursor:pointer">产物回收站（'+rows.length+'） · '+trashSize(trashTotal(rows))+'</summary>'+
  (rows.length?'<div class="row"><p>默认永久保留。彻底删除后无法恢复。</p>'+
   (canClear?btn('toolEmpty','清空回收站','trash-2','outline danger'):'<small>暂不能清空，请核对受保护的版本</small>')+'</div>'+
   rows.map(r=>'<div class="line"><div>'+esc(r.tool_name||r.platform_name||'历史版本')+' · <code>'+esc(r.id)+'</code><br><small>'+trashSize(r.bytes)+'</small></div><div class="actions">'+
    btn('toolRestore:'+esc(r.id),'恢复','rotate-ccw')+
    (r.blocked?.length?'<small class="danger">'+r.blocked.map(esc).join('、')+'</small>':btn('toolPurge:'+esc(r.id),'彻底删除','trash-2','link danger'))+
    '</div></div>').join(''):'<p>回收站为空。</p>')+'</details>'
}
let pendingPurge=null;
function confirmTrash(all,id){
 const rows=all?toolTrash:toolTrash.filter(r=>r.id===id);
 if(!rows.length||rows.some(r=>!r.revision||r.blocked?.length))throw Error('请刷新并核对回收站');
 const request={op:all?'emptyTrash':'purge',versions:Object.fromEntries(rows.map(r=>[r.id,r.revision]))};
 pendingPurge=request;
 const entries=rows.map(r=>'<li><div><code>'+esc(r.id)+'</code><small>'+
  [r.tool_name||r.platform_name,r.stamp?stamp(r.stamp):''].filter(Boolean).map(esc).join(' · ')+
  '</small></div><span>'+trashSize(r.bytes)+'</span></li>').join('');
 show('toolPurge',all?'清空产物回收站':'彻底删除构建版本',
  '<div class="purge-body"><p id="purgeWarning">将从编译服务器永久删除以下构建文件和日志，<strong>删除后无法恢复。</strong></p>'+
  '<section class="purge-card" aria-label="待删除的构建版本"><div><b>构建版本（'+rows.length+'）</b><span>预计释放 <strong>'+trashSize(trashTotal(rows))+'</strong></span></div>'+
  '<ul tabindex="0" aria-label="版本列表">'+entries+'</ul></section>'+
  '<label for="purgeConfirm">请输入 <b>确认</b> 以继续</label>'+
  '<div class="purge-entry"><input id="purgeConfirm" name="confirm" required pattern="确认" autocomplete="off" spellcheck="false" placeholder="输入“确认”" aria-describedby="purgeWarning purgeHint">'+
  '<span id="purgeHint" role="status"></span></div></div>',all?'清空回收站':'彻底删除');
 const input=$('#purgeConfirm'),button=$('#submit'),hint=$('#purgeHint');
 const label=button.textContent;
 dialog.classList.add('purge-dialog');
 $('#title').insertAdjacentHTML('afterbegin','<span class="purge-icon">'+icon('trash-2')+'</span>');
 icons();
 const closeButtons=dialog.querySelectorAll('[data-act="close"]');
 function lockPurge(locked){
  input.readOnly=locked;
  closeButtons.forEach(b=>{b.disabled=locked})
 }
 function preventDismiss(e){if(input.readOnly)e.preventDefault()}
 dialog.addEventListener('cancel',preventDismiss);
 function update(){
  const match=input.value==='确认';
  button.disabled=!match||input.readOnly;
  hint.textContent=input.value?(match?'已匹配':'未匹配'):'';
  input.setAttribute('aria-invalid',String(!!input.value&&!match))
 }
 input.oninput=update;
 input.onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing)e.preventDefault()};
 update();
 input.focus({preventScroll:true});
 // This modal owns its pending state, including failures and rapid repeat clicks.
 async function submit(e){
  if(modal!=='toolPurge'||!input.isConnected)return;
  e.preventDefault();e.stopImmediatePropagation();
  if(button.disabled||input.readOnly||input.value!=='确认')return;
  lockPurge(true);update();
  button.textContent='正在删除…';
  $('#error').textContent='';
  try{await submitTrash(input.value)}
  catch(err){
   if(pendingPurge!==request||!input.isConnected)return;
   lockPurge(false);input.value='';update();
   button.textContent=label;$('#error').textContent=err.message;input.focus()
  }
 }
 form.addEventListener('submit',submit,true);
 dialog.addEventListener('close',()=>{
  lockPurge(false);
  dialog.removeEventListener('cancel',preventDismiss);
  form.removeEventListener('submit',submit,true);
  dialog.classList.remove('purge-dialog');
  $('#title .purge-icon')?.remove();
  button.disabled=false;
  if(pendingPurge===request)pendingPurge=null
 },{once:true})
}
async function submitTrash(confirm){
 if(!pendingPurge||confirm!=='确认')throw Error('请输入“确认”后再执行永久删除');
 const request=pendingPurge;
 const result=await api('toolchains',{...request,confirm});
 if(request!==pendingPurge)return;
 pendingPurge=null;
 if(modal==='toolPurge')dialog.close();
 notify('已彻底删除 '+result.removed.length+' 个版本');
 if(view==='toolchains'){
  await mountTools();
  if($('#toolTrash'))$('#toolTrash').open=true
 }
}
async function toolAction(key,id){
 try{
  if(key==='toolEmpty'||key==='toolPurge')return confirmTrash(key==='toolEmpty',id);
  if(key==='toolBlocked'){
   const reasons=toolRecords.find(r=>r.id===id)?.blocked||[];
   const tips=[];
   if(reasons.some(v=>v.includes('预检')))tips.push('取消待确认的预检，或等待预检到期。');
   if(reasons.some(v=>!v.includes('预检')))tips.push('这是平台保存的记录，设备当前是否仍加载该库需要另行核验。请在「实机调试」核对对应设备。保留引用期间仍可下载和复核。');
   show('detail','该版本暂时无法删除','<h3>'+esc(id)+'</h3>'+reasons.map(v=>'<p class="danger">'+esc(v)+'</p>').join('')+
    tips.map(t=>'<p>'+esc(t)+'</p>').join('')+'<p>处理后刷新版本列表。本窗口不会连接设备或重启服务。</p>'+btn('toolRefreshRefs','刷新引用状态','refresh-cw'));
   return
  }
  if(key==='toolRefreshRefs'){dialog.close();return mountTools()}
  if(key==='toolDelete'||key==='toolRestore'){
   const deleting=key==='toolDelete';
   const record=(deleting?toolRecords:toolTrash).find(r=>r.id===id);
   if(!record)throw Error('请刷新版本列表');
   const label=deleting?'删除':'恢复';
   show('toolMove',label+'构建版本','<h3>'+esc(id)+'</h3><p>'+esc(stamp(record.stamp))+'</p><p>'+
    (deleting?'移入回收站后，版本将从下载和实机调试列表移除。可随时恢复，不释放磁盘空间。':'将此版本移回构建列表，保留原有校验结果。')+
    '</p><input type="hidden" name="op" value="'+(deleting?'delete':'restore')+'"><input type="hidden" name="id" value="'+esc(id)+'">','确认'+label);
   return
  }
  const t=toolData?.tools.find(x=>x.id===id);
  if(key==='toolNew')return toolForm();
  if(key==='toolEdit'||key==='toolRemove')return toolForm(t,key==='toolRemove');
  if(key==='toolUpload')return uploadSdk();
  if(key==='toolPaths')return show('detail','工具链来源','<div class="toolDetails"><h3>'+esc(t.name)+'</h3><p>SDK SHA256</p><code>'+esc(t.digest)+'</code>'+t.paths.map(p=>'<p>'+(t.stale?.includes(p)?'内容已变更':p===t.prefix?'首选路径':'相同副本')+'</p><code>'+esc(p)+'</code>').join('')+'</div>');
  if(key==='toolReload'){toolNote='';return mountTools()}
  if(key==='toolScan'){
   const b=$('[data-act=toolScan]');b.disabled=true;b.textContent='正在计算指纹…';
   try{
    const r=await api('toolchains',{op:'scan'});
    toolNote=['扫描完成，新增 '+r.added+' 套，合并 '+r.duplicates+' 个重复路径',...r.warnings].join(' · ');
    if(view==='toolchains')await mountTools()
   }finally{b.disabled=false;b.textContent='扫描工具链'}
   return
  }
  if(key==='toolBuild'){
   if(toolBusy)return;
   toolBusy=id;
   document.querySelectorAll('[data-act^="toolBuild:"]').forEach(b=>{b.disabled=true;if(b.dataset.act==='toolBuild:'+id)b.textContent='编译中…'});
   try{
    const r=await api('toolchains',{op:'build',id,revision:t.revision});
    toolFilter='';toolNote=r.ok?'构建与校验通过 · '+r.id:r.error
   }finally{toolBusy='';if(view==='toolchains')await mountTools()}
   return
  }
  const record=key==='toolCheck'?await api('toolchains',{op:'verify',id}):toolRecords.find(r=>r.id===id);
  if(view!=='toolchains')return;
  const m=record.manifest;
  const items=[['构建版本',id],['工具链',m.tool_name||m.platform_name||'历史构建'],['配置版本',m.profile_revision||'未记录'],['SDK SHA256',m.sdk_sha256||'历史版本未记录'],['GCC',m.compiler+' · '+m.target],['ABI',m.abi],['依赖库',m.dependencies.join('、')],['GLIBC',m.glibc.join('、')],['源码 SHA256',m.source_id],['编译器 SHA256',m.compiler_sha256],['参考程序 SHA256',m.reference_sha256||'独立编译，未提供镜像'],...Object.entries(record.hashes)];
  show('detail',key==='toolCheck'?'文件复核通过':'构建详情','<div class="toolDetails">'+items.map(([k,v])=>'<p>'+esc(k)+'</p><code>'+esc(v)+'</code>').join('')+'</div>')
 }catch(e){notify(e.message)}
}
