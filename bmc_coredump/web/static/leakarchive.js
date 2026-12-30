'use strict';
async function archiveDownload(op,ids){
 const response=await fetch('/api/leakarchive',{method:'POST',headers:{'X-BMC':'1','Content-Type':'application/json'},body:JSON.stringify({op,ids})});
 if(!response.ok)throw Error((await response.json()).error||'导出失败');
 const link=document.createElement('a');
 link.href=URL.createObjectURL(await response.blob());
 link.download=response.headers.get('Content-Disposition').split('"')[1];
 link.click();
 setTimeout(()=>URL.revokeObjectURL(link.href),60000)
}
async function mountArchives(){
 page.innerHTML='<div id="archiveRoot">'+header('历史快照','仅使用服务器保存的分配明细。导出和分析不会访问设备。',btn('nav:alerts','站内告警','bell')+btn('nav:allocations','分配分析','layers'))+leakTabs()+
 '<section class="panel box"><div class="tools"><button data-list="files"></button><button data-list="trash"></button>'+
 '<input type="search" id="arcQuery" placeholder="设备、进程、PID 或文件名" aria-label="搜索快照"><input type="date" id="arcDay" aria-label="保存日期">'+
 '<button data-arc="reload">刷新</button></div><div id="arcBar" class="tools"></div><p id="arcNote" role="status">正在读取快照…</p><div id="arcTable"></div><div class="tools" id="arcPages"></div></section></div>';
 const root=$('#archiveRoot'),query=$('#arcQuery'),day=$('#arcDay'),note=$('#arcNote');
 let records,section='files',index=0,picked=new Set(),busy=false;
 const button=(op,text,id='')=>'<button type="button" data-arc="'+op+'" data-row="'+id+'">'+text+'</button>';
 function render(reset=false){
  if(!root.isConnected||!records)return;
  if(reset){index=0;picked.clear()}
  const trash=section==='trash';
  for(const b of root.querySelectorAll('[data-list]')){
   b.classList.toggle('primary',b.dataset.list===section);
   b.textContent=(b.dataset.list==='trash'?'回收站':'已保存')+' · '+records[b.dataset.list].length
  }
  const q=query.value.trim().toLowerCase();
  const rows=records[section].filter(f=>{
   const d=new Date(f.stamp*1000);
   return (!day.value||new Date(+d-d.getTimezoneOffset()*60000).toISOString().slice(0,10)===day.value)&&
     ('#'+f.id+' '+allocSource(f)+' '+f.name+' '+allocProc(f)).toLowerCase().includes(q)
  });
  const visible=rows.slice(index*20,index*20+20);
  $('#arcBar').innerHTML='<strong>已选 '+picked.size+' / '+rows.length+'</strong>'+(trash?button('restore','恢复所选'):button('zip','批量下载 ZIP')+button('trash','移入回收站'));
  for(const b of $('#arcBar').querySelectorAll('button'))b.disabled=!picked.size;
  note.textContent=trash?'回收站永久保留。恢复后可重新参与分析。':'每批最多 20 份、64 MiB。ZIP 包含原始 JSON 和 SHA-256 清单。报告可在浏览器打开后打印为 PDF。';
  $('#arcTable').innerHTML=visible.length?'<table><thead><tr><th><input type="checkbox" aria-label="全选本页" id="arcAll" '+(visible.every(f=>picked.has(f.id))?'checked':'')+'></th><th>快照 / 保存时间</th><th>来源 / 进程</th><th>'+(trash?'移入时间':'会话标识')+'</th><th>操作</th></tr></thead><tbody>'+
    visible.map(f=>'<tr><td><input type="checkbox" aria-label="选择快照 '+f.id+'" data-pick="'+f.id+'" '+(picked.has(f.id)?'checked':'')+'></td><td><b>#'+f.id+'</b><br>'+stamp(f.stamp)+'</td><td>'+esc(allocSource(f))+'<br>'+esc(f.stats.proc?allocProc(f):f.name)+'</td><td>'+esc(trash?stamp(f.removed):String(f.stats.session_ms||'未记录'))+'</td><td>'+(trash?button('restore','恢复',f.id):button('open','分析',f.id)+button('raw','JSON',f.id)+button('report','导出报告',f.id))+'</td></tr>').join('')+'</tbody></table>':'<p>没有符合条件的快照</p>';
  $('#arcPages').innerHTML=(index?button('prev','上一页'):'')+(rows.length>20?'第 '+(index+1)+' / '+Math.ceil(rows.length/20)+' 页':'')+((index+1)*20<rows.length?button('next','下一页'):'');
  for(const input of root.querySelectorAll('[data-pick],#arcAll'))input.onchange=()=>{
   const ids=input.id==='arcAll'?visible.map(f=>f.id):[+input.dataset.pick];
   const next=new Set(picked);
   for(const id of ids)input.checked?next.add(id):next.delete(id);
   if(next.size<=20)picked=next;else notify('每批最多 20 份');
   render()
  }
 }
 async function load(){
  records=await api('leakarchive',{op:'list'});render(true)
 }
 query.oninput=day.onchange=()=>render(true);
 root.onclick=async event=>{
  const b=event.target.closest('[data-list],[data-arc]');
  if(!b||busy)return;
  if(b.dataset.list){section=b.dataset.list;return render(true)}
  const op=b.dataset.arc,ids=b.dataset.row?[+b.dataset.row]:[...picked];
  if(op==='open'){leakFilter=null;allocPick=[0,ids[0]];return go('allocations')}
  if(op==='prev'||op==='next'){index+=op==='prev'?-1:1;return render()}
  busy=true;b.disabled=true;
  try{
   if(op==='reload')await load();
   else if(op==='trash'){
    const {token}=await api('leakarchive',{op:'prepare',ids});
    if(!root.isConnected)return;
    const answer=prompt('将 '+ids.length+' 份快照移入回收站？\n#'+ids.join('、#')+'\n移入后不参与增长和风险评分，可恢复。\n请在 90 秒内输入“确认”');
    if(answer!=='确认')return;
    await api('leakarchive',{op,ids,token,confirm:answer});await load();notify('已移入回收站')
   }else if(op==='restore'){
    await api('leakarchive',{op,ids});await load();notify('已恢复所选快照')
   }else await archiveDownload(op,ids)
  }catch(e){note.textContent=e.message}
  finally{busy=false;b.disabled=false}
 };
 icons();
 try{await load()}catch(e){note.textContent=e.message}
}
