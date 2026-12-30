'use strict';
const coreStates={idle:'开始解析',queued:'排队中',running:'解析中',done:'查看分析',partial:'部分解析',failed:'解析失败'};
let analysisId=Number(sessionStorage.getItem('analysisId'))||0;
function openCore(id){
 analysisId=Number(id);
 sessionStorage.setItem('analysisId',String(id));
 if(view==='analysis')page.innerHTML='';
 go('analysis')
}
function mountCore(){
 const id=analysisId;
 page.innerHTML='<div id="coreResult"></div>';
 const root=$('#coreResult');
 const active=()=>view==='analysis'&&root===$('#coreResult')&&analysisId===id;
 const heading=(action='')=>header('CoreDump 分析','现场 #'+id+' · 本地离线解析',btn('nav:captures','现场文件','arrow-left')+action);
 let serial=0;
 async function load(op='get',version){
  if(!active())return;
  const request=++serial;
  root.innerHTML=heading()+'<div class="panel box">正在读取任务…</div>';icons();
  try{
   const res=await api('analysis',{id,op,version});
   if(!active()||request!==serial)return;
   if(res.state==='idle')return load('start');
   const pending=['running','queued'].includes(res.state);
   const latest=res.versions[0];
   const options=res.versions.map(v=>'<option value="'+v.id+'" '+(v.id===res.id?'selected':'')+'>#'+v.id+' · '+stamp(v.stamp)+' · '+esc(v.state==='done'?'已完成':coreStates[v.state])+(latest.id===v.id?' · 最新':'')+'</option>').join('');
   const previous=res.versions.find(v=>['done','partial'].includes(v.state)&&v.id<res.id);
   const hint=res.id!==latest.id?'正在查看历史版本，最新任务 #'+latest.id+' · '+(latest.state==='done'?'已完成':coreStates[latest.state]):'';
   const switcher='<div class="panel record-filters"><label>解析版本<select id="versions">'+options+'</select></label><span>'+esc(hint)+'</span>'+
     (previous&&res.state!=='done'?'<button class="outline" id="previousReport">查看上次可用报告</button>':'')+'</div>';
   root.innerHTML=heading(pending?'':'<button class="outline" id="coreRetry">'+icon('refresh-cw')+'重新解析</button>')+switcher+
    (pending?'<div class="panel box">'+coreStates[res.state]+' · 后台处理中，可以切换历史版本。</div>':
     res.report?coreReport(res.report):'<div class="panel box proc-error">'+esc(res.note)+'</div>');
   $('#versions').onchange=e=>load('get',Number(e.target.value));
   if($('#previousReport'))$('#previousReport').onclick=()=>load('get',previous.id);
   if($('#coreRetry'))$('#coreRetry').onclick=()=>load('start');
   if(res.report)analysisTools(root,res,id);
   if(res.report?.frames.length)coreFrames(res.report.frames,id,res.id,res.report.current_thread);
   icons();
   if(pending)setTimeout(()=>{if(active()&&request===serial&&document.activeElement!==$('#versions'))load('get',res.id);else if(active()&&request===serial)$('#versions').onblur=()=>{if(request===serial)load('get',res.id)}},2500)
  }catch(err){
   if(active()&&request===serial){root.innerHTML=heading()+'<div class="panel box proc-error">'+esc(err.message)+'</div>';icons()}
  }
 }
 if(id)load();else{root.innerHTML=header('CoreDump 分析','请先选择已归档的现场。',btn('nav:captures','现场文件','folder-archive'));icons()}
}
function coreReport(r){
 const count=r.frames.filter(f=>f.location).length;
 const rows=r.symbols.map(s=>'<tr><td>'+esc(s.target)+'<br><small>'+esc(s.build_id||'无 Build ID')+'</small></td><td>'+esc(s.symbols||'—')+'</td><td>'+esc(s.status)+'</td><td>'+esc(s.confidence||'待核实')+'<br><small>'+esc(s.match||'—')+'</small>'+'</td></tr>').join('');
 return diagnosisCard(r)+(r.synthetic?'<p class="proc-error">合成现场，仅用于符号验证</p>':'')+
 '<div class="panel box core-over"><div><small>主程序 · '+esc(r.arch)+'</small><h2>'+esc(r.executable||'未识别')+'</h2></div>'+
 [['信号',r.signal],['线程',r.threads],['带行号的帧 / 展示帧',count+' / '+r.frames.length]].map(([a,b])=>'<div><small>'+a+'</small><h2>'+esc(b)+'</h2></div>').join('')+'</div>'+
 '<p class="proc-note">'+(r.checked?'采集文件摘要已核对。':'仅核对 core 摘要。')+'符号与采集文件匹配仍不能证明崩溃时版本一致。优化掉的变量无法恢复。</p>'+
 (r.symbol_sha?'<div class="panel box"><h3>独立符号包 · '+Number(r.paired_count)+' 个映射文件</h3><p>'+
  (r.sdk?'已选工具链 '+esc(r.sdk.target)+' · GCC '+esc(r.sdk.gcc)+' · 使用配套 GDB':'使用服务器配置的调试器')+
  '</p><small class="wrap">符号包 SHA256　'+esc(r.symbol_sha)+'</small></div>':'')+
 (r.unwind?'<p class="proc-note">'+esc(r.unwind)+'。仅用于本次离线回溯，原始归档未修改。</p>':'')+
 (r.issues.length?'<details class="panel box" '+(r.frames.length?'':'open')+'><summary>部分解析 · '+r.issues.length+' 条提示'+(r.symbol_sha?' · 请核对符号版本':'')+'</summary>'+r.issues.map(x=>'<p class="wrap">'+esc(x)+'</p>').join('')+'</details>':'')+
 (r.frames.length?'<div class="core-grid"><article class="panel box"><div class="dbg-row"><h3>线程与调用栈</h3><button id="dbgToggle" class="primary">离线 GDB 调试</button></div><select id="coreThreads" aria-label="线程"></select><input id="stackFind" type="search" aria-label="筛选当前线程的栈帧" placeholder="筛选函数、地址或文件名"><div class="frame-controls"><button class="outline" id="framePrev">上一帧</button><span id="framePosition" role="status"></span><button class="outline" id="frameNext">下一帧</button></div><p id="stackEmpty" hidden>没有匹配的帧，已保留当前详情。</p><div id="coreStack"></div></article><article class="panel box" id="coreFrame"></article></div>':'')+
 '<details id="symbolFiles" class="panel box" '+(r.symbols.length<=20?'open':'')+'><summary>符号与校验 · '+r.symbols.length+' 个文件</summary><p>Core SHA256　<code>'+esc(r.digest)+'</code></p>'+
 (rows?'<div class="dbg-row"><input id="symbolFind" type="search" aria-label="搜索符号与校验结果" placeholder="文件名、Build ID 或匹配结果"><small id="symbolCount" role="status"></small></div><div class="table"><table><thead><tr><th>映射文件 / Build ID</th><th>符号</th><th>结果</th><th>依据</th></tr></thead><tbody>'+rows+'</tbody></table></div>':'')+'</details>'
}
function callsiteNote(f){
 return f.gdb_location?'<p class="proc-note">按 ARM 调用指令和 DWARF 行表定位。GDB 原始位置为 '+esc(f.gdb_location)+'。</p>':''
}
function coreFrames(frames,id,analysis,current){
 const select=$('#coreThreads'),stack=$('#coreStack'),panel=$('#coreFrame');
 const toggle=$('#dbgToggle'),find=$('#stackFind');
 const link=document.createElement('button');
 link.id='stackLink';link.className='primary';link.textContent='定位调用栈';
 $('#versions').parentElement.after(link);
 link.onclick=()=>{select.closest('.core-grid').scrollIntoView({block:'start'});find.focus({preventScroll:true})};
 let debug=false, index=0, tab=0;
 toggle.onclick=()=>{
  debug=!debug;
  toggle.textContent=debug?'返回分析报告':'离线 GDB 调试';
  toggle.setAttribute('aria-pressed',String(debug));
  stack.children[index].click()
 };
 for(const t of new Set(frames.map(f=>f.thread)))select.add(new Option((t===current?'现场线程 · ':'')+t,t,false,t===current));
 function draw(){
  const items=frames.filter(f=>f.thread===select.value);
  find.value='';
  function filter(){
   const q=find.value.trim().toLowerCase(),matches=[];
   items.forEach((f,n)=>{
    const hit=(f.frame+' '+(f.location||'')).toLowerCase().includes(q);
    stack.children[n].hidden=!hit;
    if(hit)matches.push(n)
   });
   const prev=matches.filter(n=>n<index).at(-1),next=matches.find(n=>n>index);
   for(const [key,n] of [['#framePrev',prev],['#frameNext',next]]){
    const button=$(key);
    button.disabled=n==null;button.onclick=n==null?null:()=>choose(n)
   }
   $('#stackEmpty').hidden=matches.length>0;
   $('#framePosition').textContent=q?'匹配 '+matches.length+' / '+items.length:(index+1)+' / '+items.length
  }
  find.oninput=filter;
  function choose(i){
   const f=items[i];index=i;
   [...stack.children].forEach((el,n)=>el.setAttribute('aria-pressed',String(i===n)));
   filter();
   const row=stack.children[i];
   if(!row.hidden){
    const y=row.getBoundingClientRect().top-stack.getBoundingClientRect().top;
    if(y<0||y+row.offsetHeight>stack.clientHeight)stack.scrollTop+=y-stack.clientHeight/3
   }
   const frameTag=f.frame.match(/^#\d+/)?.[0]||'第 '+(i+1)+' 帧';
   panel.dataset.context=select.value+' · '+frameTag;
   if(debug)return debugFrame(panel,f,{id,analysis,index:frames.indexOf(f)},tab,n=>{tab=n});
   panel.innerHTML='<h3>'+esc(f.location||'此帧无源码行号')+'</h3>'+callsiteNote(f)+'<pre>'+esc(f.frame)+'</pre>'+
    '<h3>源码上下文</h3><pre class="core-code">'+esc(f.source||'没有可核对的本地源码片段')+'</pre>'+
    '<h3>局部变量</h3><pre>'+esc(f.locals.trim()||'无可用变量')+'</pre>'
  }
  stack.replaceChildren();
  items.forEach((f,i)=>{
   const b=document.createElement('button');
   b.title=f.frame+' '+(f.location||'');
   b.innerHTML='<span>'+esc(f.frame.split(' (')[0].replace(/^(#\d+)\s+0x[\da-f]+\s+in\s+/i,'$1 '))+'</span><small>'+esc(f.location?.split('/').pop()||'无行号')+'</small>';
   b.onclick=()=>choose(i);stack.append(b)
  });
  const first=items.findIndex(f=>f.source||f.location);
  choose(Math.max(0,first))
 }
 select.onchange=draw;draw();
 threadTable(frames,current,select);
 const jump=$('#diagnosticFrame');
 if(jump)jump.onclick=()=>{
  if(!frames.some(f=>f.thread===current))return notify('当前版本没有现场线程的栈帧');
  select.value=current;draw();
  stack.children[Number(jump.dataset.index)]?.click();
  panel.scrollIntoView({block:'center',behavior:'smooth'})
 }
}

async function debugFrame(panel,f,target,tab,remember){
 panel.innerHTML='<div class="dbg-row"><h3>'+esc(f.location||f.thread)+'</h3><small>离线 GDB · 只读</small></div>'+
  callsiteNote(f)+'<pre>'+esc(f.frame)+'</pre><div id="dbgBody" aria-live="polite">正在读取栈帧…</div>';
 const body=panel.querySelector('#dbgBody');
 try{
  const result=await api('gdb',{...target,op:'frame'});
  if(!body.isConnected)return;
  body.innerHTML='<div class="dbg-row dbg-tabs"><button>源码与变量</button><button>寄存器</button><button>内存</button><button>反汇编</button></div><div></div>';
  const buttons=[...body.firstChild.children],out=body.lastChild,regs=result.regs;
  const sp=regs.sp||regs.rsp||regs.esp, pc=regs.pc||regs.rip||regs.eip;
  function show(n,address){
   remember(n);
   buttons.forEach((b,i)=>b.setAttribute('aria-pressed',String(n===i)));
   if(n===0){
    out.innerHTML='<h3>源码快照</h3><pre class="core-code">'+esc(f.source||'归档中没有此帧的源码片段')+'</pre>'+
     '<h3>函数参数</h3><pre>'+esc(result.args||'无参数')+'</pre><h3>局部变量</h3><pre>'+esc(result.locals||'无可用变量')+'</pre>';
    variables(out,result,addr=>show(2,addr));
   }else if(n===1){
    out.innerHTML='<p>选择寄存器值，将其作为地址查看内存。</p><div class="dbg-regs"></div>';
    if(!Object.keys(regs).length)out.textContent='当前帧没有可读取的寄存器';
    for(const [key,value] of Object.entries(regs)){
     const b=document.createElement('button');
     b.innerHTML='<b>'+esc(key)+'</b><code>'+esc(value)+'</code>';
     b.disabled=!value.startsWith('0x');
     b.onclick=()=>show(2,value);out.lastChild.append(b)
    }
   }else if(n===3)assembly(out,target,address||pc,addr=>show(2,addr));
   else debugMemory(out,target,address||sp,sp,pc)
  }
  buttons.forEach((b,i)=>b.onclick=()=>show(i));show(tab)
 }catch(e){body.className='proc-error';body.textContent=e.message}
}
function debugMemory(out,target,address,sp,pc){
 out.innerHTML='<form class="dbg-row"><input aria-label="十六进制地址" placeholder="0x…" maxlength="18" required><select aria-label="读取长度">'+
  [16,32,64,128,256].map(n=>'<option value="'+n+'" '+(n===64?'selected':'')+'>'+n+' 字节</option>').join('')+
  '</select><button class="primary">读取</button></form><div class="dbg-row"><button>栈指针 SP</button><button>程序计数器 PC</button><button>上一页</button><button>下一页</button></div>'+
  '<small>仅显示 core 中保存的内存 · 地址 / 十六进制 / ASCII</small><pre class="core-code"></pre>';
 const [form,bar,,pre]=out.children,[input,length]=form.elements;
 let serial=0;
 async function read(addr){
  const request=++serial,size=Number(length.value);
  input.value=addr;
  if(!/^0x[0-9a-f]{1,16}$/i.test(addr)||BigInt(addr)+BigInt(size)>2n**64n){
   pre.textContent='请输入有效的十六进制地址';return
  }
  pre.textContent='正在读取…';
  try{
   const {hex}=await api('gdb',{...target,op:'memory',address:addr.toLowerCase(),size});
   if(serial!==request||!pre.isConnected)return;
   const lines=[];
   for(let i=0;i<size;i+=16){
    const row=hex.slice(i*2,i*2+32).match(/../g);
    const ascii=row.map(h=>{const c=parseInt(h,16);return c>=32&&c<=126?String.fromCharCode(c):'.'}).join('');
    lines.push('0x'+(BigInt(addr)+BigInt(i)).toString(16).padStart(8,'0')+'  '+row.join(' ')+'  '+ascii)
   }
   pre.textContent=lines.join('\n')
  }catch(e){if(serial===request)pre.textContent=e.message}
 }
 form.onsubmit=e=>{e.preventDefault();read(input.value.trim())};
 input.oninput=()=>{serial++;pre.textContent='点击读取查看该地址'};
 length.onchange=()=>read(input.value);
 [sp,pc].forEach((v,i)=>{bar.children[i].disabled=!v?.startsWith('0x');bar.children[i].onclick=()=>read(v)});
 [-1n,1n].forEach((step,i)=>bar.children[i+2].onclick=()=>{
  if(!/^0x[0-9a-f]{1,16}$/i.test(input.value))return read(input.value);
  const next=BigInt(input.value)+step*BigInt(length.value);
  if(next>=0n&&next+BigInt(length.value)<=2n**64n)read('0x'+next.toString(16))
 });
 if(address?.startsWith('0x'))read(address);else pre.textContent='请填写内存地址'
}

function diagnosisCard(r){
 const d=r.diagnosis;
 if(!d)return '';
 const counts=new Map();
 for(const item of r.symbols){
  const key=item.confidence||'待核实';
  counts.set(key,(counts.get(key)||0)+1)
 }
 const proof=[...counts].map(([label,count])=>esc(label)+' '+count+' 个').join(' · ');
 const jump=d.index==null?'':'<button type="button" class="outline" id="diagnosticFrame" data-index="'+Number(d.index)+'">查看关联栈帧 #'+Number(d.index)+'</button>';
 return '<article class="panel box crash-summary"><div class="row"><h3>崩溃诊断摘要 · 规则分析</h3>'+jump+'</div>'+
  '<div class="crash-facts">'+[['终止信号',r.signal],['现场线程',d.thread||'待确认'],['信号事件线索',d.event||'暂无'],['调用位置',d.location||'缺少行号']].map(([label,value])=>'<div><small>'+label+'</small><strong>'+esc(value)+'</strong></div>').join('')+'</div>'+
  '<p><b>'+esc(d.kind)+'</b>　'+esc(d.rule)+'</p>'+
  (d.event?'<p>依据为同一线程的 abort 调用栈和信号处理函数局部变量 iSig。原始故障位置待核实。</p>':'')+
  '<small>符号依据　'+(proof||'缺少可用符号')+'</small></article>'
}

function analysisTools(root,res,id){
 const ctx=res.context,r=res.report;
 const search=root.querySelector('#symbolFind');
 if(search){
  const rows=[...root.querySelectorAll('#symbolFiles tbody tr')];
  search.oninput=()=>{
   const q=search.value.trim().toLowerCase();
   let hits=0;
   for(const row of rows){
    row.hidden=!row.textContent.toLowerCase().includes(q);
    if(!row.hidden)hits++
   }
   $('#symbolCount').textContent=hits?'显示 '+hits+' / '+rows.length+' 个文件':'未找到匹配文件'
  };
  search.oninput()
 }
 const base='/report/'+id+'/'+res.id+'.';
 const bar=document.createElement('section');
 bar.className='panel box p1-actions';
 bar.innerHTML='<b>分析报告</b>'+['HTML','PDF','TXT','JSON','ZIP'].map(fmt=>'<a download class="link" href="'+base+fmt.toLowerCase()+'">'+fmt+'</a>').join('')+
  '<span class="grow"></span>'+btn('clusters','崩溃聚类','layers')+'<button class="outline" id="incidentLink">关联现场</button>';
 root.querySelector('.crash-summary').before(bar);
 if(ctx?.meta?.source_sha){
  const note=document.createElement('small');
  note.textContent='源码版本 '+ctx.meta.source_sha+' · 映射目录 '+(ctx.meta.source_root||'/');
  bar.after(note)
 }
 $('#incidentLink').onclick=()=>incidentDialog(ctx,r)
}

function threadTable(frames,current,select){
 const threads=new Map();
 for(const frame of frames){
  if(!threads.has(frame.thread))threads.set(frame.thread,[]);
  threads.get(frame.thread).push(frame)
 }
 const rows=[...threads].map(([label,stack])=>{
  const functions=stack.map(f=>f.frame.match(/^#\d+\s+(?:0x[\da-f]+\s+in\s+)?([^ (]+)/i)?.[1]||'??');
  const top=functions[0],tid=label.match(/LWP (\d+)/)?.[1]||'—';
  const name=label.match(/"([^"]+)"/)?.[1]||functions.slice().reverse().find(n=>!/^(__|start_thread|clone|\?\?)/.test(n))||top;
  const wait=[[/futex|mutex|cond_wait|sem_wait/,'同步等待'],[/nanosleep|sleep/,'定时休眠'],[/poll|select|recv|accept|read$|epoll/,'I/O 等待']].find(([pattern])=>pattern.test(top));
  return {label,tid,name,top,status:label===current?'现场线程':wait?.[1]||'状态待定',count:stack.length}
 });
 rows.sort((a,b)=>Number(b.label===current)-Number(a.label===current));
 const section=document.createElement('details');
 section.className='panel box p1-threads';
 section.innerHTML='<summary>线程分析 · '+rows.length+' 个线程 · '+rows.filter(x=>x.status.includes('等待')).length+' 个等待线索</summary><p>按栈顶函数判断等待类型。缺少线程名时展示入口函数。单次快照无法判断等待时长或死锁。</p><input type="search" placeholder="搜索 TID、入口函数或等待类型"><div class="table"></div>';
 const grid=section.lastChild;
 function filter(q){
  grid.innerHTML='<table><thead><tr><th>TID</th><th>线程名 / 入口函数</th><th>栈顶</th><th>状态线索</th><th>帧数</th></tr></thead><tbody>'+
   rows.map((t,i)=>Object.values(t).join(' ').toLowerCase().includes(q.toLowerCase())?'<tr data-thread="'+i+'" class="'+(current===t.label?'p1-current':'')+'"><td><button class="link">'+esc(t.tid)+'</button></td><td>'+esc(t.name)+'</td><td>'+esc(t.top)+'</td><td>'+t.status+'</td><td>'+t.count+'</td></tr>':'').join('')+'</tbody></table>'
 }
 section.querySelector('input').oninput=e=>filter(e.target.value);
 grid.onclick=e=>{
  const row=e.target.closest('[data-thread]');if(!row)return;
  select.value=rows[Number(row.dataset.thread)].label;select.onchange();select.scrollIntoView({block:'center'})
 };
 filter('');select.closest('.core-grid').before(section)
}

function variables(out,result,jump){
 const args=(result.args||'').trim(),locals=(result.locals||'').trim();
 const box=document.createElement('div');
 box.className='p1-vars';
 box.innerHTML='<input type="search" placeholder="搜索参数、变量、结构体成员或值"><div></div>';
 const entries=[];
 for(const [caption,value] of [['函数参数',args],['局部变量',locals]]){
  const h=document.createElement('h3');h.textContent=caption;box.lastChild.append(h);
  const stack=[box.lastChild];
  for(const line of (value||'无可用值').split('\n')){
   if(/^\s*\}/.test(line)&&stack.length>1){stack.pop();continue}
   const group=/\{\s*$/.test(line);
   const row=document.createElement(group?'details':'div');
   const text=document.createElement(group?'summary':'span');
   for(const chunk of line.trim().split(/(0x[\da-fA-F]{1,16}\b)/)){
    if(/^0x[\da-fA-F]+$/.test(chunk)){
     const a=document.createElement('button');a.className='link';a.textContent=chunk;a.title='查看该地址内存';
     a.onclick=e=>{e.preventDefault();jump(chunk)};text.append(a)
    }else text.append(document.createTextNode(chunk))
   }
   row.append(text);stack.at(-1).append(row);entries.push(row);
   if(group)stack.push(row)
  }
 }
 box.firstChild.oninput=e=>{
  const q=e.target.value.toLowerCase();
  for(const el of entries){
   el.hidden=!el.textContent.toLowerCase().includes(q);
   if(el.tagName==='DETAILS')el.open=!!q&&!el.hidden
  }
 };
 while(out.children.length>2)out.lastChild.remove();
 out.append(box)
}

function assembly(out,target,address,jump){
 out.innerHTML='<form class="dbg-row"><input aria-label="指令地址" placeholder="0x…" maxlength="18"><button class="primary">跳转地址</button></form><pre class="core-code"></pre>';
 const [form,pre]=out.children;
 let serial=0;
 form.onsubmit=async e=>{
  e.preventDefault();const seq=++serial;
  pre.textContent='正在读取指令…';
  try{
   const r=await api('gdb',{...target,op:'asm',address:form.elements[0].value.trim()});
   if(seq!==serial||!pre.isConnected)return;
   pre.replaceChildren();
   for(const line of r.instructions.split('\n')){
    const m=line.match(/0x[\da-f]+/i);
    if(!m){pre.append(line+'\n');continue}
    const b=document.createElement('button');b.className='link';b.textContent=m[0];b.title='查看内存';b.onclick=()=>jump(m[0]);
    pre.append(b,document.createTextNode(line.slice(m.index+m[0].length)+'\n'))
   }
  }catch(err){if(seq===serial)pre.textContent=err.message}
 };
 form.elements[0].value=address||'';
 if(address)form.requestSubmit()
}

async function showClusters(){
 show('detail','崩溃聚类','<div id="clusterView">正在读取历史解析…</div>');
 const root=$('#clusterView'),data=await api('crashhistory',{op:'clusters'});
 root.innerHTML='<p>每份现场取最新可用版本，按程序、架构、信号和业务栈归组。相同 Core 摘要只计一次。相似栈仍需核实根因。</p><p>'+data.groups.length+' 组 · '+data.skipped+' 份缺少可定位的业务栈</p>'+
  data.groups.map(g=>'<article><b>'+esc(g.exe)+' · '+esc(g.arch)+'</b><strong>'+g.count+' 份独立 Core</strong><p>'+esc(g.signal)+'　'+esc(g.event)+'</p><code>'+esc(g.trace.map(([name,loc])=>name+' '+loc).join(' → '))+'</code>'+
   g.items.map(item=>'<div><button class="link" data-capture="'+item.id+'">现场 #'+item.id+'</button> '+esc(item.ip)+' · '+esc(stamp(item.stamp))+'</div>').join('')+'</article>').join('');
 root.onclick=e=>{const id=e.target.dataset.capture;if(id){dialog.close();openCore(id)}}
}

function contextRows(data){
 const pct=v=>v==null?'—':v+'%';
 const processes=data.processes.map(p=>[stamp(p.stamp),esc(p.name)+' · '+p.pid+'<br><small>实例 '+p.instance+'</small>',esc(p.state),pct(p.cpu),p.rss==null?'—':(p.rss/1024).toFixed(2)+' MiB',p.tasks.length?'<details><summary>'+p.tasks.length+' 条线程</summary>'+p.tasks.map(t=>esc(t.join(' · '))).join('<br>')+'</details>':esc(p.threads??'—')]);
 return '<h3>进程与线程</h3>'+listBox(['时间','进程 / PID','状态','CPU','RSS','线程'],processes,'此区间没有匹配的进程快照')+
 '<h3>设备资源</h3>'+listBox(['时间','CPU','内存使用率'],data.resources.map(row=>[stamp(row[0]),pct(row[1]),pct(row[2])]),'此区间无资源采样')+
 '<h3>平台事件与告警</h3>'+listBox(['时间','记录'],data.logs.map(row=>[stamp(row[0]),esc(row[1])]),'此区间无关联记录')
}
function processArchive(device,item){
 show('detail',item.name+' · PID '+item.pid,'<section id="incidentView">正在读取异常前后 15 分钟快照…</section>');
 const root=$('#incidentView');
 api('crashhistory',{op:'history',device:device.id,time:Math.floor(item.stamp),pid:item.pid,name:item.name}).then(data=>root.innerHTML=contextRows(data)).catch(err=>root.textContent=err.message)
}
function incidentDialog(ctx,r){
 const local=new Date(ctx.stamp*1000);
 const when=new Date(local.getTime()-local.getTimezoneOffset()*60000).toISOString().slice(0,19);
 show('detail','关联现场','<section id="incidentView"><p>查询所选时间前后 15 分钟的本地记录。默认时间为归档时间，请核实实际崩溃时间。</p><div class="dbg-row"><select><option value="">选择关联设备</option>'+
  state.devices.map(d=>'<option value="'+d.id+'" '+(d.id===ctx.device&&d.ip===ctx.ip?'selected':'')+'>'+esc(d.ip)+'</option>').join('')+
  '</select><input type="datetime-local" step="1" value="'+when+'"><button type="button" class="primary">查询</button></div><div></div></section>');
 const root=$('#incidentView'),out=root.lastChild;
 const load=async()=>{
  const uid=Number(root.querySelector('select').value);
  if(!uid){out.textContent='请手动选择此现场对应的设备';return}
  const time=Math.floor(new Date(root.querySelector('input').value).getTime()/1000);
  out.textContent='正在读取历史…';
  try{out.innerHTML=contextRows(await api('crashhistory',{op:'history',device:uid,time,name:r.executable||''}))}catch(e){out.textContent=e.message}
 };
 root.querySelector('button').onclick=load;load()
}
