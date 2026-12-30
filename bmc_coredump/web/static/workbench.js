'use strict';
const wbCards={
 trend:['CPU 使用率','cpu','server','blue'],
 ram:['内存使用率','memory-stick','server','green'],
 disk:['磁盘可用空间','hard-drive','server','purple'],
 process:['进程与线程','network','processes','blue'],
 abnormal:['异常进程排行','list-ordered','processes','orange'],
 leak:['mleak 未释放内存','activity','memory','green'],
 core:['CoreDump 现场','folder-archive','captures','purple'],
 debug:['实机调试状态','terminal','realdebug','blue'],
 devices:['设备健康','heart-pulse','devices','green'],
 resources:['BMC 资源','gauge','server','blue'],
 alerts:['告警通知','bell','alerts','orange'],
 events:['最近事件','history','events','purple']
};
let wbDraft=null,wbDrag='',homeJump=null;
const wbKey=d=>'workbench.v1.'+d.id+'.'+d.ip;
function wbLayout(d,reset=false){
 const cards=new Map();
 try{
  const old=reset?[]:JSON.parse(localStorage.getItem(wbKey(d))||localStorage.getItem('panels')||'[]');
  if(Array.isArray(old))for(const c of old){
   if(c&&Object.hasOwn(wbCards,c.key))cards.set(c.key,{key:c.key,show:c.show!==false,size:[1,2,3].includes(+c.size)?+c.size:1})
  }
 }catch{}
 for(const key of Object.keys(wbCards))if(!cards.has(key))cards.set(key,{key,show:true,size:1});
 const list=[...cards.values()];
 if(!list.some(c=>c.show))list[0].show=true;
 return list
}
function trendDuration(seconds){
 if(!Number.isFinite(seconds)||seconds<0)return '时间异常';
 const mins=Math.floor(seconds/60);
 return mins>=60?Math.floor(mins/60)+' 小时 '+mins%60+' 分钟':mins?mins+' 分钟':Math.round(seconds)+' 秒'
}
function trendParts(points,limit){
 const segments=[];
 let prev;
 for(let i=0;i<points.length;i++){
  const [time,v]=points[i];
  if(!Number.isFinite(v)||!Number.isFinite(time)){prev=null;continue}
  if(!prev||time<=prev.time||time-prev.time>limit)segments.push([]);
  prev={time,v,i};segments.at(-1).push(prev)
 }
 return segments
}
function wbPlot(points,format,emptyLabel,percent=false){
 const parts=trendParts(points,180),values=parts.flat();
 if(!values.length)return wbBlank(emptyLabel);
 const first=values[0],last=values.at(-1),ys=values.map(p=>p.v),diff=last.v-first.v;
 const min=Math.min(...ys),max=Math.max(...ys);
 const span=Math.max(max-min,percent?10:max*.03,1);
 const low=Math.max(0,Math.min((max+min-span)/2,percent?100-span:min));
 const x=p=>3+294*p.i/Math.max(1,points.length-1),y=p=>46-42*(p.v-low)/span;
 const delta=percent?(diff>0?'+':'')+Number(diff.toFixed(2))+' 个百分点':(diff>0?'+':diff<0?'−':'')+format(Math.abs(diff));
 const path=parts.map(group=>group.length===1?
  '<circle cx="'+x(group[0])+'" cy="'+y(group[0])+'" r="2" fill="currentColor"/>':
  '<polyline points="'+group.map(p=>x(p)+','+y(p)).join(' ')+'" fill="none" stroke="currentColor" stroke-width="2" vector-effect="non-scaling-stroke"/>').join('');
 return '<div class="wb-value">'+esc(format(last.v))+'<small>'+values.length+' 个采样点</small></div>'+
 (values.length<3?'<p class="sparse">'+(values.length===1?'仅一个读数，暂无趋势':'首末相隔 '+trendDuration(last.time-first.time)+' · '+esc(delta))+'</p>':
 '<svg class="wb-plot" viewBox="0 0 300 50" preserveAspectRatio="none" aria-hidden="true"><path d="M0 25H300" stroke="currentColor" opacity=".2" stroke-dasharray="3 4"/>'+path+
 '<circle cx="'+x(last)+'" cy="'+y(last)+'" r="3" fill="currentColor"/></svg><small>等距 · '+esc(format(min))+' 至 '+esc(format(max))+(parts.length>1?' · '+(parts.length-1)+' 处间断':'')+'</small>')+
 '<small>最近采样　'+esc(stamp(last.time))+'</small>'
}
const wbBlank=t=>'<div class="wb-blank">'+esc(t)+'</div>';
const wbRow=(a,b)=>'<div class="wb-row"><span title="'+esc(a)+'">'+esc(a)+'</span><b>'+esc(b)+'</b></div>';
const diskChoices=new Map();
const diskMemory=v=>['tmpfs','devtmpfs','ramfs'].includes(v.fs);
const diskSize=v=>v<1024?v+' KiB':v>=1048576?(v/1048576).toFixed(2)+' GiB':bmcSize(v);
const diskRate=v=>v.percent??(v.used+v.free?Math.ceil(100*v.used/(v.used+v.free)):null);
function diskDefault(volumes){
 const writable=volumes.filter(v=>!v.ro);
 return writable.find(v=>v.path==='/conf')||writable.find(v=>!diskMemory(v))||
        writable.find(v=>v.path==='/var')||writable[0]||volumes[0]
}
function diskPlot(info,target){
 const points=[];
 for(const sample of info.mounts){
  const v=sample.volumes.find(r=>r.path===target.path&&r.fs===target.fs&&r.source===target.source);
  points.push([sample.time,v?.free])
 }
 return wbPlot(points,diskSize,'暂无分区记录')
}
function wbDisk(info,detail=false){
 const last=info?.mounts?.at(-1),volumes=last?.volumes||[];
 const hint=last?.skipped?'资源压力过高或读数不完整，已跳过磁盘采样。':last?'最近一次未取得本地分区容量，请检查设备的 df 和挂载信息。':'进入 BMC 资源，点击「手动采样一次」获取分区容量。';
 const legacy=info?.disk?.length?wbPlot(info.disk.map(p=>[p.time,p.free]),diskSize,'')+'<small>/tmp 所在分区 · CoreDump 监控</small>':'';
 if(!volumes.length)return (legacy||wbBlank('暂无磁盘采样'))+'<small>'+hint+'</small>';
 const selected=volumes.find(v=>v.path===diskChoices.get(info.id))||diskDefault(volumes);
 const rate=diskRate(selected),label=selected.path+' · '+(selected.ro?'只读':diskMemory(selected)?'内存盘':'可写')+' · 已用 '+(rate==null?'—':rate+'%');
 if(!detail)return diskPlot(info,selected)+'<small>'+esc(label)+'</small>';
 const grid=volumes.map(v=>{
  const percent=diskRate(v);
  return '<tr class="'+(v===selected?'disk-current':'')+'"><td><button class="link" data-volume="'+esc(v.path)+'">'+esc(v.path)+'</button></td>'+
   '<td>'+esc(v.source)+'<br><small>'+esc(v.fs)+'</small></td><td>'+(v.ro?'只读':diskMemory(v)?'内存盘':'可写')+'</td>'+
   [v.total,v.used,v.free].map(n=>'<td>'+diskSize(n)+'</td>').join('')+
   '<td><div class="disk-meter"><div class="bar"><i style="width:'+(percent??0)+'%;background:var(--'+(v.ro?'muted':percent>=90?'red':'blue')+')"></i></div>'+(percent==null?'—':percent+'%')+'</div></td></tr>'
 }).join('');
 return '<div class="disk-layout"><div class="table"><table><thead><tr>'+['挂载点','文件系统','类型','总容量','已用','可用','使用率'].map(x=>'<th>'+x+'</th>').join('')+
 '</tr></thead><tbody>'+grid+'</tbody></table></div><div class="disk-trend"><strong>'+esc(selected.path)+' 可用空间</strong>'+diskPlot(info,selected)+'</div></div>'+
 '<p>点击挂载点切换趋势。只读镜像占满通常属正常现象。网络挂载和文件绑定挂载不参与统计。</p>'+
 (legacy?'<div class="disk-legacy">'+legacy+'</div>':'')
}
function wbBody(key,d,info){
 const rows=info?.rows||[],p=info?.process,l=info?.leak;
 switch(key){
 case 'trend':case 'ram':
  return wbPlot(rows.map(r=>[r.time,r[key==='trend'?'cpu':'ram']]),bmcPercent,'暂无资源记录',true);
 case 'disk':return wbDisk(info);
 case 'process':return (p?'<div class="wb-value">'+p.count+'<small>进程</small> '+(p.threads??'—')+'<small>线程</small></div><small>有效快照　'+esc(stamp(p.stamp))+'</small>':wbBlank('暂无有效进程快照'))+
  (info?.protected?'<strong class="wb-warn">保护已触发 · 查看原因</strong>':'');
 case 'abnormal':return info?.ranking?.length?info.ranking.map((a,i)=>'<div data-anomaly="'+i+'">'+wbRow(a.name+' · PID '+a.pid,a.reason+' · '+a.count+' 次')+'<small>'+esc(stamp(a.stamp))+'</small></div>').join('')+'<small>最近 '+info.samples+' 份有效全进程快照 · 按出现次数</small>':
  wbBlank(p?'最近 '+info.samples+' 份全进程快照未见僵尸或死亡进程':'暂无可用于排行的快照');
 case 'leak':return (l?wbPlot(l.points,memSize)+'<small>'+esc(l.name)+'</small>':wbBlank('暂无关联的 mleak 归档'))+'<small>未释放量不能单独证明泄漏</small>';
 case 'debug':return Object.keys(info?.services||{}).map(name=>wbRow(name,realPhases[info?.services[name]]||'暂无记录')).join('')+'<small>本地记录 · 未实时核验</small>';
 case 'core':{
  const files=info?.coreFiles||(state.captures||[]).filter(c=>c.device===d.id&&c.ip===d.ip);
  return (files.slice(0,2).map(c=>wbRow(c.meta.executable||'未知程序',stamp(c.stamp))).join('')||wbBlank('暂无匹配的现场文件'))+'<small>该设备共 '+(info?.coreTotal??files.length)+' 份</small>'
 }
 case 'devices':return wbRow(d.ip,(d.checked&&Date.now()/1000-d.checked<=300?names[d.status]:'待检查')||'待检查')+wbRow('机型',d.model||d.details?.model||'—')+'<small>设备检查　'+esc(stamp(d.checked))+'<br>资源采样　'+(d.sampled?esc(stamp(d.sampled)):'暂无记录')+'</small>';
 case 'resources':return rows.length?resources():wbBlank('暂无 BMC 资源记录');
 case 'alerts':case 'events':{
  const items=state[key]||[];
  return '<small>全局'+(key==='alerts'?' · '+(state.unread||0)+' 条未确认':'')+'</small>'+
   (items.slice(0,3).map(r=>wbRow(r.message,stamp(r.stamp).slice(-8))).join('')||wbBlank('暂无记录'))
 }
 }
}
function wbButton(action,title,i='',cls=''){
 return '<button type="button" data-wb="'+action+'" class="'+cls+'" title="'+esc(title)+'">'+(i?icon(i):'')+esc(title)+'</button>'
}
function wbCard(c,d,info){
 const [title,i,,color]=wbCards[c.key];
 const controls=wbDraft?'<div class="wb-controls">'+wbButton('prev','前移')+wbButton('next','后移')+
 '<select aria-label="'+title+'宽度">'+['单列','双列','整行'].map((s,n)=>'<option value="'+(n+1)+'" '+(c.size===n+1?'selected':'')+'>'+s+'</option>').join('')+'</select>'+wbButton('hide','隐藏')+'</div>':'';
 return '<article class="panel wb-card wb-'+color+' wb-size'+c.size+'" data-card="'+c.key+'" '+(wbDraft?'draggable="true"':'role="link" tabindex="0"')+'>'+
 '<div class="wb-title"><span>'+icon(i)+'</span>'+title+icon(wbDraft?'grip-vertical':'arrow-up-right')+'</div>'+
 wbBody(c.key,d,info)+controls+'</article>'
}
function fleetSummary(){
 const all=state.devices.length,offline=state.devices.filter(x=>x.status==='offline').length;
 const cards=[['filter:','全部设备',all,'server'],['filter:offline','离线设备',offline,'unplug'],['nav:monitor','已启用采集计划',(state.monitors||[]).filter(x=>x.enabled).length,'radio'],['nav:alerts','未确认告警',state.unread||0,'bell']];
 return '<div class="fleet" role="group" aria-label="全部设备概览">'+cards.map(([a,label,n,i])=>btn(a,icon(i)+label+'<b>'+n+'</b>','','fleet-item'+(n&&(i==='unplug'||i==='bell')?' attention':''))).join('')+'</div>'
}
function renderWorkbench(d,add){
 if(!d){page.innerHTML=header('工作台','添加 BMC 后可查看设备历史和诊断记录。',btn('temp','临时连接','plug')+add)+stats()+activity();return}
 if(wbDraft?.id!==wbKey(d))wbDraft=null;
 const list=wbDraft?.list||wbLayout(d);
 const info=bmcData?.id===d.id&&bmcData.ip===d.ip?bmcData:null;
 const focused=document.activeElement?.dataset.card;
 const actions=wbDraft?wbButton('reset','默认布局')+wbButton('cancel','取消')+wbButton('save','保存布局','check','primary'):
 btn('temp','临时连接','plug')+btn('add','添加设备','plus')+wbButton('edit','编辑布局','panels-top-left','primary');
 page.innerHTML='<div id="wb">'+header('工作台',wbDraft?'拖动卡片排序，或用前移、后移调整位置。布局按设备保存在本浏览器。':'仅展示本地记录 · 打开工作台不会触发设备采样',actions)+
 (wbDraft?'':fleetSummary())+
 '<div class="panel wb-bar">'+bmcSelector(d)+'<span class="wb-state '+(info?.protected?'wb-warn':'')+'">'+(info?.protected?'进程保护已触发':!info?'等待读取记录':info.enabled?'资源监控已开启':'资源监控已关闭')+'</span>'+
 '<small>'+(info?.rows?.length?'资源记录 · '+esc(stamp(info.rows[info.rows.length-1].time)):'暂无资源记录')+'</small><div class="grow"></div>'+
 (wbDraft?'':btn('nav:jobs','采集任务 · 近期待处理 '+(state.jobs||[]).filter(j=>['queued','running'].includes(j.status)).length,'list-checks','link'))+'</div>'+
 (wbDraft?'<div class="wb-tray">已隐藏 · 点击添加　'+(list.filter(c=>!c.show).map(c=>wbButton('add-'+c.key,wbCards[c.key][0],'plus')).join('')||'无')+'</div>':'')+
 (bmcError?'<div class="wb-warn">读取失败 · '+esc(bmcError)+wbButton('retry','重试')+'</div>':'')+
 '<div class="wb-grid">'+list.filter(c=>c.show).map(c=>wbCard(c,d,info)).join('')+'</div></div>';
 if(wbDraft)$('#bmcPicker').disabled=true;
 wbBind($('#wb'),d,info);
 if(focused&&Object.hasOwn(wbCards,focused))$('#wb [data-card="'+focused+'"]')?.focus({preventScroll:true})
}
function wbOpen(key,d,info){
 const route=wbCards[key][2];
 homeJump={route,device:d.id,ip:d.ip,file:info?.leak?.id};
 if(route==='processes')processSelected=String(d.id);
 if(route==='realdebug'){
  realSelected=String(d.id);
  realService=Object.keys(info?.services||{}).find(k=>info.services[k]==='debug')||''
 }
 if(route==='devices'){q=d.ip;group=status=''}
 go(route);
 if(key==='disk')requestAnimationFrame(()=>$('#diskPanel')?.scrollIntoView({block:'center'}))
}
function wbBind(root,d,info){
 const id=wbKey(d);
 const move=(key,to)=>{
  const list=wbDraft.list,from=list.findIndex(c=>c.key===key);
  if(from<0||to<0||to>=list.length||to===from)return;
  list.splice(to,0,list.splice(from,1)[0]);render()
 };
 root.onclick=e=>{
  const a=e.target.closest('[data-wb]')?.dataset.wb,key=e.target.closest('[data-card]')?.dataset.card;
  const hit=e.target.closest('[data-anomaly]');
  if(hit&&!wbDraft){
   const item=info.ranking[Number(hit.dataset.anomaly)];
   return processArchive(d,item)
  }
  if(!a){if(key&&!wbDraft)wbOpen(key,d,info);return}
  if(a==='retry')return loadBmc(d);
  if(a==='edit')wbDraft={id,list:wbLayout(d)};
  else if(a==='cancel')wbDraft=null;
  else if(a==='reset')wbDraft.list=wbLayout(d,true);
  else if(a==='save'){
   try{localStorage.setItem(id,JSON.stringify(wbDraft.list))}catch{return notify('浏览器无法保存布局')}
   wbDraft=null;notify('已保存此设备的布局')
  }else{
   const list=wbDraft.list,visible=list.filter(c=>c.show);
   if(a==='hide'&&visible.length===1)return notify('至少保留一张卡片');
   if(a==='prev'||a==='next')return move(key,list.indexOf(visible[visible.findIndex(c=>c.key===key)+(a==='prev'?-1:1)]));
   const card=list.find(c=>c.key===(a==='hide'?key:a.slice(4)));
   if(card)card.show=a!=='hide'
  }
  render()
 };
 root.onkeydown=e=>{if(!wbDraft&&e.target.dataset.card&&['Enter',' '].includes(e.key)){e.preventDefault();e.target.click()}};
 root.onchange=e=>{
  const key=e.target.closest('[data-card]')?.dataset.card;
  if(wbDraft&&key){wbDraft.list.find(c=>c.key===key).size=Number(e.target.value);render()}
 };
 root.ondragstart=e=>{if(wbDraft){wbDrag=e.target.closest('[data-card]')?.dataset.card;e.dataTransfer.setData('text/plain',wbDrag)}};
 root.ondragover=e=>{const c=e.target.closest('[data-card]');if(wbDrag&&c){e.preventDefault();c.classList.add('wb-over')}};
 root.ondragleave=e=>e.target.closest('[data-card]')?.classList.remove('wb-over');
 root.ondragend=()=>{wbDrag='';root.querySelectorAll('.wb-over').forEach(c=>c.classList.remove('wb-over'))};
 root.ondrop=e=>{
  e.preventDefault();
  const key=e.target.closest('[data-card]')?.dataset.card,from=wbDrag;
  root.ondragend();
  if(wbDraft&&from&&key)move(from,wbDraft.list.findIndex(c=>c.key===key))
 }
}
