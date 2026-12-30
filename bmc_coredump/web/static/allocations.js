'use strict';
const allocAPI=(op,data={})=>api('allocations',{...data,op});
let allocPick=[],allocSeq=0,allocState;
let allocFilesList=[],allocSearchTimer,allocBusy=false,allocPending;
function signed(n){return (n>0?'+':'')+n.toLocaleString('en-US')}
const deltaCell=n=>'<b class="'+(n>0?'inc':n<0?'dec':'')+'">'+signed(n)+'</b>';
function allocWarning(msg){if($('#allocNote'))$('#allocNote').textContent=msg}
function allocSource(f){
 const src=f.stats?.source||'离线导入',m=src.match(/^device:(\d+)/);
 return m?(state.devices||[]).find(d=>d.id===+m[1])?.ip||'设备 '+m[1]:src
}
const allocProc=f=>f.stats?.proc?f.stats.proc+' · PID '+f.stats.pid:'离线文件';
const allocOptions=files=>files.map(f=>'<option value="'+f.id+'">#'+f.id+' · '+stamp(f.stamp)+' · '+esc(f.stats?.proc?allocSource(f)+' · '+allocProc(f):f.name)+'</option>').join('');
async function mountAllocations(){
 page.innerHTML='<div id="allocRoot" data-view="'+view+'">'+header('内存泄漏','基于服务器保存的快照分析，切换标签不会触发采集。',btn('allocImport','导入明细','upload')+btn('nav:memory','前往采集','camera','primary'))+leakTabs()+
 '<input type="file" multiple hidden id="allocFiles" accept=".json"><div id="allocBatch" role="status"></div><div id="allocFilters"></div><p id="allocNote" role="status"></p><div id="allocBody"></div></div>';
 $('#allocFiles').onchange=()=>allocationAction('allocRead');
 await allocList()
}
async function allocList(){
 const root=$('#allocRoot');
 try{
  const {files}=await allocAPI('list');
  if(!root||root!==$('#allocRoot'))return;
  allocFilesList=files;
  if(!files.length){
   allocWarning('可导入最多 30 份 blocks JSON，单份不超过 48 MiB。');
   $('#allocBody').innerHTML=empty('layers','尚无明细快照','在内存泄漏页实时查看后，手动采集明细。',btn('nav:memory','前往采集','camera'));icons();return
  }
  const filter=(id,title,fn)=>'<label>'+title+'<select id="'+id+'"><option value="">全部</option>'+[...new Set(files.map(fn))].map(v=>'<option>'+esc(v)+'</option>').join('')+'</select></label>';
  $('#allocFilters').innerHTML='<div id="allocSelect" class="tools">'+filter('allocDevice','设备 / 来源',allocSource)+filter('allocProcess','进程',allocProc)+
   '<label>保存日期<input id="allocDay" type="date"></label><div class="alloc-selection"><label>当前快照<select id="allocB"></select></label><div class="alloc-actions">'+btn('allocReset','全部快照','list')+btn('allocCompare','增长对比','git-compare')+btn('allocExport','导出报告','download')+'</div></div></div><div id="allocCompareBox"></div>';
  for(const id of ['#allocDevice','#allocProcess','#allocDay'])$(id).onchange=allocFilter;
  $('#allocB').onchange=()=>{if($('#allocA'))$('#allocCompareBox').innerHTML='';allocLoad()};
  leakSnapshotFilters();allocFilter(null)
 }catch(e){allocWarning(e.message)}
}
function allocFilter(event){
 const day=$('#allocDay').value,src=$('#allocDevice').value,proc=$('#allocProcess').value;
 const session=event?0:leakFilter?.session;
 leakFilter={device:src,proc,day,session};
 const files=allocFilesList.filter(f=>(!session||session===f.stats?.session_ms)&&(!src||src===allocSource(f))&&(!proc||proc===allocProc(f))&&(!day||new Date(f.stamp*1000).toLocaleDateString('sv-SE')===day));
 $('#allocB').innerHTML=allocOptions(files);
 if(files.some(f=>f.id===allocPick[1]))$('#allocB').value=allocPick[1];
 $('#allocCompareBox').innerHTML='';
 $('[data-act=allocCompare]').disabled=!files.length;
 $('[data-act=allocCompare]').hidden=view!=='allocations';
 allocLoad()
}
function allocLoad(){
 clearTimeout(allocSearchTimer);++allocSeq;
 $('#allocB').title=$('#allocB').selectedOptions[0]?.textContent||'';
 const B=+$('#allocB').value,A=+($('#allocA')?.value||0);
 $('#allocBody').innerHTML='';
 if(!B)return allocWarning('当前筛选范围内没有快照。请切换来源或进程，或前往实时监控采集。');
 if(view==='risk')return leakRisk(B);
 if(view==='growth'||view==='survival')return leakReport(B);
 if(A===B)return allocWarning('请选择不同的快照。');
 allocPick=[A,B];allocState={a:A,b:B,mode:'func',page:0,focus:null};
 $('#allocBody').innerHTML='<div id="allocOverview"></div><div class="tools" id="allocModes"></div><div class="tools"><input id="allocQ" type="search" placeholder="搜索函数、模块、线程、地址或 TID"><select id="allocOrigin" aria-label="归因位置"><option value="">原始分配点</option><option value="last">最近重分配点（未重分配沿用原始）</option></select><select aria-label="排序" id="allocSort"></select></div><div id="allocTable"></div>';
 $('#allocQ').oninput=()=>{clearTimeout(allocSearchTimer);allocSearchTimer=setTimeout(()=>{if($('#allocRoot')){allocState.page=0;allocRender()}},300)};
 $('#allocOrigin').onchange=()=>allocMode(allocState.mode);
 $('#allocSort').onchange=()=>{allocState.page=0;allocRender()};
 allocMode('func')
}
function allocOverview(r){
 const t=r.target,a=r.base,g=r.growth;
 const n=x=>x.toLocaleString('en-US'),pct=t.total?(100*t.shown/t.total).toFixed(2):'100';
 const warn=t.truncated?'缺少 '+n(t.total-t.shown)+' 块，归因只覆盖可见部分。旧快照无法补齐，需用新版 mleak 重新完整采集。':'当前快照已覆盖全部已记录块。';
 allocWarning(warn+(r.difference!=null?' 相对基线，进程总字节变化 '+signed(r.difference)+' B。':'')+(a?' 基线覆盖 '+n(a.shown)+' / '+n(a.total)+' 块，表格变化为当前减基线。'+(a.truncated||t.truncated?'截断差值不能证明分配或释放。':''):'')+
 (a&&[allocState.a,allocState.b].some(id=>!allocFilesList.find(f=>f.id===id)?.stats?.session_ms)?' 缺少会话标识，请核实快照来源与顺序。':''));
 const cards=[['明细覆盖率',pct+'%'],['可见块 / 总块',n(t.shown)+' / '+n(t.total)],['可见字节',n(t.size)+' B'],a?['总块变化 · 对比基线',deltaCell(t.total-a.total)]:['总块变化 · 上次采集',g?deltaCell(g.blocks):'暂无基线']];
 $('#allocOverview').innerHTML='<div class="cards">'+cards.map(([k,v])=>'<div class="stat"><div><span>'+k+'</span><b>'+v+'</b></div></div>').join('')+'</div>'+
 '<div class="panel box allocRank"><div class="row"><strong>疑似泄漏函数 · 前 5 名</strong><small>'+(g?'较上次 #'+r.previous+' · 进程总量 '+deltaCell(g.blocks)+' 块 / '+deltaCell(g.size)+' B':'暂无同源历史')+'</small></div>'+
 '<p>按原始函数在同一模块内汇总，最近三份完整快照连续增长时按净增字节排序。增长仅供排查。'+r.series.map(x=>' #'+x).join(' →')+'</p>'+
 (r.reason?'<div>'+esc(r.reason)+'</div>':listBox(['函数 / 模块','持有字节 · 由早到晚','累计增长','操作'],r.ranking.map((x,i)=>[esc(x.label[0])+'<br><small>'+esc(x.label[1])+'</small>',x.values.map(n).join(' → '),deltaCell(x.delta)+' B',btn('allocRank:'+i,'查看分配点','','link')]),''))+'</div>'
}
function allocMode(mode,focus=null){
 Object.assign(allocState,{mode,focus,page:0});
 const sorts=mode==='detail'?[['size','大小从高到低'],['small','大小从低到高'],['time','最新分配'],['addr','地址升序'],['addrDesc','地址降序'],['realloc','重分配次数']]:
 [...(allocState.a?[['delta','增长最多'],['drop','减少最多'],['change','块数增长']]:[]),['bytes','当前字节'],['count','当前块数']];
 $('#allocSort').innerHTML=sorts.map(([v,t])=>'<option value="'+v+'">'+t+'</option>').join('');
 allocRender()
}
async function allocRender(){
 const s=allocState,{a,b,mode,focus}=s,seq=++allocSeq;
 if(!$('#allocTable'))return;
 const filters={last:!!$('#allocOrigin').value,query:$('#allocQ').value,sort:$('#allocSort').value};
 $('#allocTable').textContent='正在分析…';if(!s.result)allocWarning('正在分析已保存的快照…');
 let r;
 try{
  r=await allocAPI('analysis',{id:b,baseline:a,mode,page:s.page,focus,...filters})
 }catch(e){if(seq===allocSeq&&$('#allocTable')){allocWarning(e.message);$('#allocTable').textContent=''}return}
 if(seq!==allocSeq||!$('#allocTable'))return;
 s.result=r;s.page=r.page;s.groups=r.rows;
 allocOverview(r);
 $('#allocModes').innerHTML=[['func','函数归因'],['module','模块归因'],['thread','线程归因'],['detail','分配明细']].map(([k,t])=>btn('allocMode:'+k,t,'',mode===k?'primary':'outline')).join('')+
 (focus?btn('allocMode:'+(focus.mode==='rank'?'func':focus.mode),'返回分组','arrow-left')+'<small>'+esc(focus.label.join(' · '))+'</small>':'');
 let head,display;
 if(mode==='detail'){
  head=['快照','地址 / 分配时间','大小','原始函数 / 模块','线程 / TID','重分配次数','最近重分配 / 模块','最近线程 / 时间'];
  const loc=(x,p)=>esc(x[p+'func']||'—')+'<br><small>'+esc(x[p+'module'])+' · '+esc(x[p+'caller'])+'</small>';
  display=x=>[x.side,esc(x.ptr)+'<br><small>'+(x.time?stamp(x.time):'—')+'</small>',x.size,loc(x,''),esc(x.thread||'—')+' #'+x.tid,x.realloc_count,
   x.realloc_count?loc(x,'last_realloc_'):'—',x.realloc_count?esc(x.last_realloc_thread)+' #'+x.last_realloc_tid+'<br><small>'+(x.last_realloc_time?stamp(x.last_realloc_time):'—')+'</small>':'—']
 }else{
  head=[{func:'函数 / 模块 / 调用地址',module:'模块',thread:'线程 / TID'}[mode],...(a?['基线块数','当前块数','块数变化','基线字节','当前字节','字节变化']:['块数','字节']), '操作'];
  const visible=r.target.size;
  const share=g=>!visible||!g.bytes[1]?'':'<div class="alloc-share" title="占当前快照可见字节"><i style="width:'+Math.min(100,g.bytes[1]*100/visible)+'%"></i></div><small>占可见字节 '+(g.bytes[1]*100/visible).toFixed(1)+'%</small>';
  display=(g,i)=>[esc(g.label[0])+(g.label.length>1?'<br><small>'+esc(g.label.slice(1).join(' · '))+'</small>':''),
   ...(a?[...g.count,deltaCell(g.change),g.bytes[0],g.bytes[1]+share(g),deltaCell(g.delta)]:[g.count[1],g.bytes[1]+share(g)]),btn('allocDrill:'+i,'查看明细','','link')+(mode==='func'&&!filters.last&&g.count[1]?btn('allocSource:'+i,'源码行号','','link'):'')]
 }
 const pages=Math.max(1,Math.ceil(r.count/25));s.page=Math.max(0,Math.min(pages-1,s.page));

 $('#allocTable').innerHTML='<div class="row"><small>共 '+r.count+' 项 · '+(s.page+1)+' / '+pages+'</small><div class="actions">'+(s.page?btn('allocPage:-1','上一页'):'')+(s.page+1<pages?btn('allocPage:1','下一页'):'')+'</div></div>'+
 listBox(head,r.rows.map(display),empty('search','没有匹配项','更换筛选条件或快照。'));
 icons()
}
async function allocationAction(key,id){
 try{
  if(key==='allocCapture'){
   if(allocBusy)throw Error('采集进行中');
   if(!memRequest||!memReport?.stats)throw Error('请先连接 mleak 服务');
   allocPending={request:memRequest,pid:memReport.stats.pid};
   show('detail','手动采集明细','<strong>'+esc(memReport.stats.proc)+' · PID '+memReport.stats.pid+'</strong><p>轻量快照最多 1,000 块。完整快照需新版 mleak，最多 65,536 块。完整读取会短暂占用设备内存、CPU 和网络，繁忙时停止，60 秒内不可重复采集。</p><div class="tools">'+btn('allocTake:small','轻量采集','camera','primary')+btn('allocTake:full','完整采集一次','layers')+'</div>');
   return
  }
  if(key==='allocTake'){
   if(allocBusy||!memRequest||!memReport?.stats)return;
   const req=memRequest,pid=memReport.stats.pid,full=id==='full';
   dialog.close();
   if(allocPending?.request!==req||allocPending?.pid!==pid)throw Error('进程已变化，请重新选择采集方式');
   allocPending=null;allocBusy=true;clearTimeout(memTimer);
   const button=$('#memRoot [data-act="allocCapture"]');
   button.disabled=true;button.textContent='正在采集…';
   try{
    const r=req.op==='monitor'?await api(req.service==='MCTPMain'?'realdebugmctp':'realdebug',{op:'capture',device:req.device,pid,full}):await allocAPI('capture',{...req,pid,full});
    if(memRequest===req){allocPick=[0,r.id];go('allocations')}else notify('明细已保存')
   }finally{
    allocBusy=false;button.disabled=false;button.textContent='采集明细';
    if(memRequest===req&&!document.hidden){clearTimeout(memTimer);memTimer=setTimeout(pollMemory,15000)}
   }
   return
  }
  if(key==='allocExport')return await archiveDownload('report',[+$('#allocB').value]);
  if(key==='allocReset'){leakFilter=null;allocPick=[];return allocList()}
  if(key==='allocCompare'){
   const box=$('#allocCompareBox');
   if($('#allocA')){box.innerHTML='';return allocLoad()}
   const files=allocFilesList.filter(f=>f.id!==allocState.b);
   if(!files.length)throw Error('还需另一份快照才能比较');
   box.innerHTML='<div class="tools"><label>对比基线 <select id="allocA">'+allocOptions(files)+'</select></label>'+btn('allocSwap','交换','arrow-left-right')+btn('allocCompare','退出对比')+'</div>';
   const prev=allocState.result?.previous;
   if(!prev){
    $('#allocA').insertAdjacentHTML('afterbegin','<option value="">请手动选择基线</option>');
    $('#allocA').value=''
   }else $('#allocA').value=prev;
   $('#allocA').onchange=allocLoad;icons();if(prev)return allocLoad();return
  }
  if(key==='allocRank'){
   $('#allocOrigin').value='';$('#allocQ').value='';
   return allocMode('func',{mode:'rank',label:allocState.result.ranking[+id].label})
  }
  if(key==='allocImport'){$('#allocFiles').value='';$('#allocFiles').click();return}
  if(key==='allocRead'){
   const root=$('#allocRoot'),files=[...$('#allocFiles').files].sort((a,b)=>a.name.localeCompare(b.name,'en',{numeric:true}));
   if(!files.length)return;
   if(files.length>30)throw Error('请一次选择最多 30 份快照');
   const trigger=root.querySelector('[data-act=allocImport]'),batch=$('#allocBatch');
   if(trigger.disabled)return;
   trigger.disabled=true;
   const ids=[],done=[];
   let failure='';
   try{
    for(const f of files){
     if(root!==$('#allocRoot'))return;
     batch.textContent='正在导入 '+(ids.length+1)+' / '+files.length+'　'+f.name;
     try{
      if(f.size>48*1024**2)throw Error('单份快照不得超过 48 MiB');
      const res=await fetch('/allocation-import?name='+encodeURIComponent(f.name),{method:'POST',headers:{'X-BMC':'1'},body:f});
      const r=await res.json();
      if(!res.ok)throw Error(r.error||'导入失败');
      ids.push(r.id);done.push(f.name+' → #'+r.id)
     }catch(e){failure=f.name+' · '+e.message;break}
    }
    if(root!==$('#allocRoot'))return;
    const pending=files.slice(ids.length+1).map(f=>f.name);
    batch.innerHTML='<details '+(failure?'open':'')+'><summary>已读取 '+done.length+' 份 · 失败 '+Number(!!failure)+' 份 · 未处理 '+pending.length+' 份</summary>'+
     (done.length?'<p>已读取　'+esc(done.join('、'))+'</p>':'')+
     (failure?'<p class="proc-error">失败　'+esc(failure)+'</p>':'')+
     (pending.length?'<p>未处理　'+esc(pending.join('、'))+'</p>':'')+'</details>';
    if(ids.length){
     leakFilter=null;allocPick=[ids[0]===ids.at(-1)?0:ids[0],ids.at(-1)];await allocList()
    }
   }finally{trigger.disabled=false}
   return
  }
  if(key==='allocSwap'){
   if(!$('#allocA').value)return;
   const a=$('#allocA').value,b=$('#allocB').value;
   for(const el of ['#allocDevice','#allocProcess','#allocDay'])$(el).value='';
   for(const el of ['#allocA','#allocB'])$(el).innerHTML=allocOptions(allocFilesList);
   $('#allocA').value=b;$('#allocB').value=a;return allocLoad()
  }
  if(key==='allocPage'){allocState.page+=Number(id);return allocRender()}
  if(key==='allocMode')return allocMode(id);
  if(key==='allocSource'){
   const [func,module]=allocState.groups[+id].label;
   return leakSource(allocState.b,[func.replace(/\+0x[0-9a-f]+$/i,''),module])
  }
  if(key==='allocDrill')return allocMode('detail',{...allocState.groups[Number(id)],mode:allocState.mode})
 }catch(e){notify(e.message);if(view==='allocations')allocWarning(e.message)}
}
