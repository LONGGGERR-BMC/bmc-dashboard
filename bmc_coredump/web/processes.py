"""On-demand process telemetry. Only the server retains snapshots."""
import math
import collector
import json
import time
import zlib
import threading

INTERVAL = 60
MAX_EXITS = 3
CRITICAL=tuple(collector.SITE['critical_processes'])
REASONS = {
    'load':'设备负载过高', 'cpu':'CPU 使用率达到 85% 保护阈值', 'memory':'可用内存不足', 'metrics':'保护指标不可用',
    'budget':'采集超过时间或条目预算', 'priority':'设备不支持低优先级采样',
    'identity':'目标进程已退出或身份变化',
}

# Only fixed modes and server-checked integer PIDs enter this script.
SCRIPT = r"""
set -eu
export PATH=/usr/bin:/bin:/usr/sbin:/sbin LC_ALL=C
command -v nice >/dev/null || { printf 'STOP\tpriority\n'; exit 0; }
exec nice -n 15 sh -s <<'PROC_READ'
set -eu
stop(){ printf 'STOP\t%s\n' "$1"; exit 0; }
read -r first < /proc/stat || stop metrics
sleep 2 || stop metrics
read -r began rest < /proc/uptime
check='
function identity(    path,row,fields){
 if(!target) return "ok"
 path="/proc/" target "/stat"
 if((getline row < path)<=0) return "identity"
 close(path); sub(/^.*\) /,"",row);split(row,fields," ")
 if(fields[20] !~ /^[0-9]+$/ || fields[20]+0!=birth || fields[1]~/^[ZX]$/) return "identity"
 if(fields[18]>128) return "budget"
 return "ok"
}
function guard(    row,x,mem,avail){
 if((getline row < "/proc/uptime")<=0) return "metrics"
 close("/proc/uptime"); split(row,x," ")
 if(x[1]!~/^[0-9]+[.][0-9]+$/ || x[1]+0<began) return "metrics"
 if(x[1]-began>1) return "budget"
 if(cores<1 || (getline row < "/proc/stat")<=0) return "metrics"
 close("/proc/stat")
 if(split(row,x," ")<9 || split(first,base," ")<9 || x[1]!="cpu" || base[1]!="cpu") return "metrics"
 # Only user through steal. Guest counters are included in user/nice already.
 busy=0; elapsed=0
 for(k=2;k<=9;k++){
  if(x[k]!~/^[0-9]+$/ || base[k]!~/^[0-9]+$/ || x[k]+0<base[k]+0) return "metrics"
  delta=x[k]-base[k]; elapsed+=delta
  if(k!=5 && k!=6) busy+=delta
 }
 if(elapsed<=0) return "metrics"
 usage=100*busy/elapsed
 if(usage>=@CPU@) return "cpu"
 while((getline row < "/proc/meminfo")>0){
  split(row,x," ")
  if(x[1]=="MemTotal:") mem=x[2]+0
  if(x[1]=="MemAvailable:"){avail=x[2]+0;break}
 }
 close("/proc/meminfo")
 if(!mem || avail=="" || avail>mem) return "metrics"
 memTotal=mem; memFree=avail
 if(avail<@FREE@ || avail<mem*@RATIO@) return "memory"
 return "ok"
}'
# Reject pressure before expanding any process paths.
result=$(awk @TARGET@ -v first="$first" -v began="$began" "$check"'
 /^cpu[0-9]+ /{cores++; next}
 $1=="procs_blocked" && $2~/^[0-9]+$/{blocked=$2;exit}
 END{
  reason=guard()
  if(reason=="ok") reason=identity()
  load=load5=load15="-"
  if((getline row < "/proc/loadavg")>0){
   split(row,values," ")
   if(values[1]~/^[0-9]+[.][0-9]+$/) load=values[1]
   if(values[2]~/^[0-9]+[.][0-9]+$/ && values[3]~/^[0-9]+[.][0-9]+$/){load5=values[2];load15=values[3]}
  }
  if(reason=="ok")
   printf "%s %.6f %s %s %.0f %.0f %s %s\n",reason,usage,load,(length(blocked)?blocked:"-"),memTotal,memFree,load5,load15
  else if(reason=="cpu")
   printf "%s %.6f %s %s\n",reason,usage,load,(length(blocked)?blocked:"-")
  else print reason
 }
' /proc/stat)
set -- $result
if [ "$#" -eq 8 ]; then printf 'G\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$2" "$3" "$4" "$5" "$6" "$7" "$8"
elif [ "$#" -eq 4 ]; then printf 'G\t%s\t%s\t%s\n' "$2" "$3" "$4"; fi
[ "$1" = ok ] || stop "$1"
@PATHS@
[ "$#" -le 512 ] || stop budget
@THREADS@
exec awk @TARGET@ -v first="$first" -v began="$began" "$check"'
BEGIN {
 OFS="\t"
 getline boot < "/proc/sys/kernel/random/boot_id"
 getline up < "/proc/uptime"; split(up,u," "); close("/proc/uptime")
 while ((getline line < "/proc/stat")>0) {
  split(line,c," ")
  if(c[1]=="cpu") {for(j=2;j<=9;j++) total+=c[j]}
  else if(c[1]~/^cpu[0-9]+$/) cores++
  else break
 }
 close("/proc/stat")
 while((getline line < "/proc/self/smaps")>0){
  if(line~/^KernelPageSize:/){split(line,c," ");page=c[2]+0;break}
 }
 close("/proc/self/smaps")
 print "H",boot,sprintf("%.0f",total),cores,u[1]
 for(i=1;i<ARGC;i++){
  if(i%32==1){reason=guard(); if(reason!="ok"){print "STOP",reason;exit}}
  f=ARGV[i]; split(f,a,"/"); pid=a[3]; proc=(a[4]=="stat")
  rc=(getline line < f)
  if(rc<=0){
   miss++; close(f)
   if(@LIMIT@>0 && miss<=@LIMIT@ && proc && rc<0 && pid~/^[1-9][0-9]*$/){
    lost++
    if(lost>1){gone=gone ","; verify=verify " && "}
    gone=gone pid
    verify=verify "test ! -d /proc/" pid
   }
   continue
  }
  close(f)
  if(line !~ /^[0-9]+ \(.*\) [A-Za-z] /){miss++;continue}
  name=line;sub(/^[0-9]+ \(/,"",name);sub(/\) [A-Za-z] [0-9]+ .*/,"",name);gsub(/[[:cntrl:]]/," ",name)
  sub(/^.*\) /,"",line);split(line,b," ")
  rss=(page>0 ? sprintf("%.0f",page*b[22]) : "-")
  print (proc?"P":"T"),pid,(proc?pid:a[5]),name,b[1],b[2],b[20],sprintf("%.0f",b[12]+b[13]),rss,b[18]
 }
 # One bounded directory check only when every miss was a failed process open.
 if(miss>0 && miss==lost && miss<=@LIMIT@ && system(verify)==0) exited=gone
 reason=guard()
 if(reason=="ok") reason=identity()
 if(reason!="ok"){print "STOP",reason;exit}
 if(length(exited)) print "E",miss+0,exited
 else print "E",miss+0
 exit
}' "$@"
PROC_READ
"""


def script(mode, pid, protected, start=None, catalog=False):
    target='-v target=%d -v birth=%d'%(pid,start) if mode=='target' else ''
    paths='set -- /proc/[0-9]*/stat'
    threads=''
    if mode=='target':
        paths='set -- '+' '.join('/proc/%d/stat'%n for n in sorted({pid,*protected}))
        threads='set -- "$@" /proc/%d/task/[0-9]*/stat\n[ "$#" -le %d ] || stop budget'%(pid,128+len({pid,*protected}))
    elif mode=='deep':
        threads="""steps=0
for file do
    steps=$((steps+1))
    if [ $((steps%16)) -eq 0 ]; then
        read -r current rest < /proc/uptime
        [ $((${current%%.*}-${began%%.*})) -le 1 ] || stop budget
    fi
    set -- "$@" "${file%/stat}"/task/[0-9]*/stat
    [ "$#" -le 1024 ] || stop budget
done"""
    limit=MAX_EXITS if mode=='summary' else 0
    template=SCRIPT.replace('@CPU@',str(collector.CPU_LIMIT)).replace('@FREE@',str(collector.MIN_FREE)).replace('@RATIO@',str(collector.MIN_RATIO))
    if catalog and mode=='summary':
        # No per-process commands. Only report hints, never arguments or environment.
        paths=r"""
CAT_INIT=""
for file in /etc/init.d/*; do
 [ "${#CAT_INIT}" -lt 4096 ] || break
 unit=${file##*/}
 case "$unit" in *[!a-zA-Z0-9_.@+-]*) continue;; esac
 CAT_INIT="$CAT_INIT $unit"
done
export CAT_INIT
# Only inspect known mleak history filenames. No file contents or process walks.
CAT_LEAK=""
if [ -d /conf/mleak ]; then
 for port in @APP_PORTS@; do
  if [ -f "/conf/mleak/history_${port}.json" ] && [ ! -L "/conf/mleak/history_${port}.json" ]; then
   CAT_LEAK="$CAT_LEAK $port"
  fi
 done
fi
export CAT_LEAK
[ ! -d /run/systemd/system ] || export CAT_SD=1
"""+paths
        ports=collector.SITE['mleak_ports'][:32]
        paths=paths.replace('@APP_PORTS@',' '.join(str(int(n)) for n in ports))
        template=template.replace(' for(i=1;i<ARGC;i++){',' print "M",ENVIRON["CAT_LEAK"]\n for(i=1;i<ARGC;i++){')
        metadata=r"""
  hint="unknown"
  if(int(b[7]/2097152)%2) hint="kernel"
  else if(pid==1) hint="init"
  else if(ENVIRON["CAT_SD"]=="1"){
   cg="/proc/" pid "/cgroup"
   for(k=0;k<6 && (getline grp < cg)>0;k++){
    if(match(grp,/[a-zA-Z0-9_@.-]+[.]service(\/|$)/)){
     hint="systemd:" substr(grp,RSTART,RLENGTH);sub(/\/$/,"",hint);break
    }
   }
   close(cg)
  }
  if(hint=="unknown" && index(" " ENVIRON["CAT_INIT"] " "," " name " ")) hint="init.d"
"""
        template=template.replace('  rss=(page',metadata+'  rss=(page').replace('rss,b[18]','rss,b[18],hint')
    return template.replace('@LIMIT@',str(limit)).replace('@TARGET@',target).replace('@PATHS@',paths).replace('@THREADS@',threads)


def parse(raw,stamp):
    lines=raw.splitlines()
    try:
        resources=None
        pressure=None
        if lines[0].startswith('G\t'):
            _,cpu,load,blocked,*metrics=lines.pop(0).split('\t')
            pressure=dict(cpu=float(cpu),load=None if load=='-' else float(load),
                          blocked=None if blocked=='-' else int(blocked))
            if not 0<=pressure['cpu']<85 or any(v is not None and (not math.isfinite(v) or v<0)
                                                for v in pressure.values()):
                raise ValueError()
            if metrics:
                mem,avail,five,fifteen=metrics
                if not (mem.isdecimal() and avail.isdecimal() and 0<int(avail)<=int(mem)):
                    raise ValueError()
                resources=dict(total=int(mem),free=int(avail),cpu=pressure['cpu'],load=pressure['load'])
                if '-' not in (load,five,fifteen):
                    resources['loads']=[float(n) for n in (load,five,fifteen)]
                    if not all(math.isfinite(n) and n>=0 for n in resources['loads']):
                        raise ValueError()
        tag,boot,total,cores,uptime=lines[0].split('\t')
        end,missed,*extra_exit=lines[-1].split('\t')
        if tag!='H' or end!='E' or not boot or not 0<int(cores)<=1024 or int(total)<=0:
            raise ValueError()
        procs={}
        if not missed.isdecimal() or len(extra_exit)>1:
            raise ValueError()
        missed=int(missed)
        exited=[]
        if extra_exit:
            exited=[int(v) for v in extra_exit[0].split(',')]
            if not (0<missed<=MAX_EXITS and len(exited)==len(set(exited))==missed
                    and all(0<n<=4194304 for n in exited)):
                raise ValueError()
        hints=None
        if len(lines)>2 and lines[1].startswith('M\t'):
            hints=[int(n) for n in lines.pop(1)[2:].split() if n.isdecimal() and len(n)<=5 and 0<int(n)<65536][:32]
        for line in lines[1:-1]:
            typ,pid,tid,name,state,ppid,start,ticks,rss,*extra=line.split('\t')
            launch=extra.pop() if len(extra)==2 and typ=='P' else None
            if launch and not (launch in ('kernel','unknown','init','init.d') or
                               (launch.startswith('systemd:') and launch.endswith('.service') and len(launch)<=280)):
                raise ValueError()
            if len(extra)>1 or (extra and not extra[0].isdecimal()) or (rss!='-' and not rss.isdecimal()):
                raise ValueError()
            if typ not in ('P','T') or len(state)!=1 or not all(
                    x.isdecimal() for x in (pid,tid,ppid,start,ticks)):
                raise ValueError()
            task=dict(name=name,state=state,start=int(start),ticks=int(ticks))
            if typ=='P':
                procs[pid]=dict(task,pid=int(pid),ppid=int(ppid),rss=None if rss=='-' else int(rss),count=int(extra[0]) if extra else None,threads={})
                if launch:
                    procs[pid]['launch']=launch
            elif pid in procs and task['start']>=procs[pid]['start']:
                procs[pid]['threads'][tid]=dict(task,tid=int(tid))
            else:
                missed+=1
        if not procs or any(str(n) in procs for n in exited):
            raise ValueError()
        return dict(boot=boot,mleak_ports=hints,total=int(total),cores=int(cores),uptime=float(uptime),
                    stamp=stamp,resources=resources,pressure=pressure,bytes=len(raw.encode()),missed=missed,exited=exited,processes=procs)
    except (IndexError,ValueError):
        raise ValueError('设备快照不完整，请稍后重试') from None


def render(history,link):
    now=history[-1]
    gap=360 if now.get('mode') else 150
    prev=history[-2] if len(history)>1 else None
    if prev and (prev.get('epoch')!=now.get('epoch') or prev['boot']!=now['boot'] or prev['cores']!=now['cores']
                 or not 0<now['stamp']-prev['stamp']<=gap or now['total']<=prev['total']):
        prev=None

    def cpu(task,old):
        if not old or old['start']!=task['start'] or old['ticks']>task['ticks']:
            return None
        return round(100*now['cores']*(task['ticks']-old['ticks'])/(now['total']-prev['total']),2)

    result=[]
    for key,proc in now['processes'].items():
        old=prev['processes'].get(key) if prev else None
        if old and old['start']!=proc['start']:
            old=None
        series=[]
        for snap in reversed(history):
            entry=snap['processes'].get(key)
            if snap.get('epoch')!=now.get('epoch') or snap['boot']!=now['boot'] or not entry or entry['start']!=proc['start']:
                break
            series.append((snap['stamp'],entry))
        leak=link if link and link['pid']==proc['pid'] else None
        tasks=[]
        for tid,t in proc['threads'].items():
            d=0
            if t['state']=='D':
                last=now['stamp']
                for stamp,entry in series:
                    past=entry['threads'].get(tid)
                    if not past or past['start']!=t['start'] or past['state']!='D' or last-stamp>gap:
                        break
                    d+=1
                    last=stamp
            counts=leak['groups'].get(tid) if leak else None
            tasks.append(dict(t,cpu=cpu(t,old['threads'].get(tid) if old else None),d=d,
                              blocks=counts[0] if counts else None,bytes=counts[1] if counts else None))
        result.append(dict(proc,cpu=cpu(proc,old),trend=[[stamp,p['rss']] for stamp,p in reversed(series)],
                           threads=tasks,mleak={k:v for k,v in leak.items() if k!='groups'} if leak else None))
    pressure=dict(now.get('pressure') or {})
    previous=(prev.get('pressure') or {}).get('blocked') if prev else None
    if previous is not None and pressure.get('blocked') is not None:
        pressure['blockedDelta']=pressure['blocked']-previous
    if prev and now.get('mode') in ('target','deep') and (now['mode'],now.get('pid'))==(prev.get('mode'),prev.get('pid')):
        def d_count(snapshot):
            return sum(t['state']=='D' for row in snapshot['processes'].values() for t in row['threads'].values())
        pressure['dDelta']=d_count(now)-d_count(prev)
    return dict(pressure=pressure,stamp=now['stamp'],elapsed=now.get('elapsed',0),bytes=now['bytes'],
                missed=now['missed'],exited=now.get('exited',[]),cached=False,processes=result)


def allocation_link(db,uid,snap):
    """Use a local allocation snapshot for the same verified process lifetime."""
    row=db.execute('SELECT state FROM realdebug WHERE device=?',(uid,)).fetchone()
    if not row or not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='allocation_snapshots'").fetchone():
        return None
    state=json.loads(row[0])
    current=state.get('current',{})
    if state.get('phase')!='debug' or current.get('boot')!=snap['boot'] or not current.get('target'):
        return None
    pid,start=current['target'][0]
    proc=snap['processes'].get(pid)
    if not proc or str(proc['start'])!=start or proc['name']!='IPMIMain':
        return None
    boot_time=snap['stamp']-snap['uptime']
    has_trash=db.execute("SELECT 1 FROM sqlite_master WHERE name='allocation_trash'").fetchone()
    active='id NOT IN (SELECT id FROM allocation_trash) AND ' if has_trash else ''
    for idx,stamp,raw in db.execute('SELECT id,stamp,stats FROM allocation_snapshots WHERE '+active+'stamp BETWEEN ? AND ? ORDER BY id DESC LIMIT 100',
                                     (boot_time+proc['start']/collector.SITE['user_hz'],snap['stamp'])):
        stats=json.loads(raw or 'null')
        if not stats or stats.get('source')!='device:'+str(uid)+' via SSH loopback' or stats.get('pid')!=int(pid):
            continue
        body=json.loads(db.execute('SELECT body FROM allocation_snapshots WHERE id=?',(idx,)).fetchone()[0])
        groups={}
        for block in body['blocks']:
            tid=str(block.get('tid'))
            task=proc['threads'].get(tid)
            if task and boot_time+task['start']/collector.SITE['user_hz']<=stamp and block.get('thread')==task['name']:
                pair=groups.setdefault(tid,[0,0])
                pair[0]+=1
                pair[1]+=block['size']
        return dict(pid=int(pid),stamp=stamp,shown=body['shown'],total=body['total'],
                    live_bytes=stats['live_bytes'],groups=groups)
    return None


def identities(snap):
    return {str(row['pid']):[row['name'],row['start']]
            for row in snap['processes'].values() if row['name'] in CRITICAL}


def validate(snap, baseline, pid, target):
    rows=snap['processes']
    for row in rows.values():
        if row['name'] in CRITICAL and row['state'] in 'ZX':
            return '%s（PID %d）状态异常：%s'%(row['name'],row['pid'],row['state'])
    if baseline and snap['boot']!=baseline['boot']:
        return '设备启动标识变化'
    for key,(name,start) in (baseline or {}).get('critical',{}).items():
        row=rows.get(key)
        if not row or (row['name'],row['start'])!=(name,start) or row['state'] in 'ZX':
            return name+' 消失或身份变化'
    if pid:
        row=rows.get(str(pid))
        if not row or (row['name'],row['start'])!=target or row['state'] in 'ZX':
            return REASONS['identity']
    if snap['missed']:
        critical=[r for r in rows.values() if r['name'] in CRITICAL]
        if (snap.get('mode')=='summary' and not pid
                and 0<snap['missed']<=MAX_EXITS and snap['missed']==len(snap.get('exited',[]))
                and sorted(r['name'] for r in critical)==sorted(CRITICAL)
                and all(r['state'] in ('R','S') for r in critical)):
            return ''
        return '采样不完整，未读到 %d 条记录'%snap['missed']
    return ''


def abnormal_processes(snapshot,baseline,alarm):
    """Use one sample only. A rejected preflight may provide just the service name."""
    if not snapshot and not alarm:
        return None
    rows=snapshot['processes'] if snapshot else {}
    found={}
    for pid,row in rows.items():
        if row['state'] in ('Z','X','x'):
            found[pid]=dict(name=row['name'],pid=row['pid'],
                            reason='僵尸' if row['state']=='Z' else '死亡')
    if alarm:
        critical=baseline.get('critical',{})
        if snapshot and snapshot['boot']==baseline.get('boot'):
            for pid,(name,start) in critical.items():
                row=rows.get(pid)
                if not row or (row['name'],row['start'])!=(name,start):
                    found.setdefault(pid,dict(name=name,pid=int(pid),reason='消失或身份变化'))
        if not found:
            name=next(n for n in CRITICAL if alarm.startswith(n))
            pid=next((int(k) for k,v in critical.items() if v[0]==name),None)
            return [dict(name=name,pid=pid,reason='身份核验异常')]
    return list(found.values())


def requires_ack(reason):
    # Critical failures carry the affected service name. Other failures expire at due.
    return bool(reason and reason.startswith(CRITICAL))


class Monitor:
    def __init__(self,manager):
        self.manager=manager
        with manager.database() as db:
            db.execute('CREATE TABLE IF NOT EXISTS resource_samples(device INTEGER,stamp INTEGER,stats TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS resource_watch(device INTEGER PRIMARY KEY,enabled INTEGER,due REAL,note TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS process_samples(id INTEGER PRIMARY KEY, device INTEGER, body BLOB)')
            db.execute('CREATE INDEX IF NOT EXISTS process_device ON process_samples(device,id)')
            db.execute("""CREATE TABLE IF NOT EXISTS process_guard(
                ip TEXT PRIMARY KEY, due REAL, trip TEXT, baseline TEXT, epoch INTEGER)""")

            db.execute("""CREATE TABLE IF NOT EXISTS process_watch(
                device INTEGER PRIMARY KEY, ip TEXT, enabled INTEGER, request TEXT,
                due REAL, revision INTEGER, note TEXT)""")

    def watch(self,uid,ip):
        with self.manager.database() as db:
            row=db.execute("""SELECT request,due,note FROM process_watch
                              WHERE device=? AND ip=? AND enabled=1""",(uid,ip)).fetchone()
        if row:
            req=json.loads(row[0])
            return dict(mode=req['mode'],pid=req.get('pid'),due=row[1],note=row[2])

    def tick(self):
        # Claim only one due job. Missed intervals are never replayed.
        with self.manager.database() as db:
            row=db.execute("""SELECT device,ip,request,revision FROM process_watch
                              WHERE enabled=1 AND due<=? ORDER BY due,device LIMIT 1""",
                           (time.time(),)).fetchone()
            if not row:
                return
            uid,ip,raw,revision=row
            if not db.execute("""UPDATE process_watch SET due=? WHERE device=? AND enabled=1
                                 AND revision=? AND due<=?""",
                              (time.time()+INTERVAL,uid,revision,time.time())).rowcount:
                return
        req=json.loads(raw)
        due=time.time()+INTERVAL
        enabled=True
        note=''
        try:
            result=self.handle(req,job=(ip,revision))
            if not result:
                return
            enabled=not result['trip']
            with self.manager.database() as db:
                guard=db.execute('SELECT due FROM process_guard WHERE ip=?',(ip,)).fetchone()
            if guard:
                due=guard[0]
            if result['needSummary']:
                req=dict(device=uid,op='sample',mode='summary',epoch=result['epoch'])
        except (ValueError,OSError):
            note='本轮未完成，下个周期重试'
        with self.manager.database() as db:
            db.execute("""UPDATE process_watch SET enabled=?,request=?,due=?,note=?
                          WHERE device=? AND enabled=1 AND revision=?""",
                       (enabled,json.dumps(req),due,note,uid,revision))

    def start(self,data,device,mode,pid):
        uid,ip=data['device'],device['ip']
        current=self.read(uid,device,'latest',mode,None,0,None) or {}
        if current.get('trip') or current.get('epoch',0)!=data.get('epoch',0):
            raise ValueError('请刷新并核实关键进程状态')
        if pid and not any(t['pid']==pid and t['start']==data['start'] for t in current.get('targets',[])):
            raise ValueError('进程身份已变化，请重新读取摘要')
        req=dict(data,op='sample',mode=mode)
        with self.manager.database() as db:
            db.execute('BEGIN IMMEDIATE')
            if self.manager.device(uid)['ip']!=ip:
                raise ValueError('设备已变化，请刷新')
            basic=db.execute('SELECT due FROM resource_watch WHERE device=?',(uid,)).fetchone()
            due=max(time.time()+current.get('remaining',0),basic[0] if basic else 0)
            db.execute("UPDATE resource_watch SET enabled=0,note='' WHERE device=?",(uid,))
            changed=db.execute("""INSERT INTO process_watch VALUES(?,?,1,?,?,1,'')
                ON CONFLICT(device) DO UPDATE SET enabled=1,ip=excluded.ip,request=excluded.request,
                due=excluded.due,revision=revision+1,note='' WHERE enabled=0""",
                (uid,ip,json.dumps(req),due))
            if not changed.rowcount:
                raise ValueError('该设备已在服务器监控中，请刷新')
        return current

    def handle(self,data,job=None,catalog=False,expected_ip=None):
        uid=data.get('device')
        op=data.get('op')
        mode=data.get('mode','summary')
        pid=data.get('pid')
        allowed={'device','op'}
        if op in ('sample','start'):
            if op=='start' and mode=='deep':
                raise ValueError('深度诊断仅支持单次采样')
            allowed.update(('mode','epoch'))
            if type(data.get('epoch',0))!=int:
                raise ValueError('无效监控会话')
            if mode=='target':
                allowed.update(('pid','start'))
                if type(data.get('start'))!=int or data['start']<0:
                    raise ValueError('请刷新进程身份')
                if type(pid)!=int or not 0<pid<=4194304:
                    raise ValueError('请选择有效 PID')
            elif mode not in ('summary','deep'):
                raise ValueError('请选择监控模式')
        if op=='reset' or mode=='deep':
            allowed.add('confirm')
            if data.get('confirm') is not True:
                raise ValueError('请人工确认本次操作')
        if type(uid)!=int or op not in ('sample','latest','reset','start','pause') or set(data)-allowed:
            raise ValueError('请选择已登记的设备')
        m=self.manager
        device=m.device(uid)
        if expected_ip and device['ip']!=expected_ip:
            raise ValueError('设备已变更')
        if op=='pause':
            with m.database() as db:
                db.execute('UPDATE process_watch SET enabled=0,revision=revision+1 WHERE device=?',(uid,))
        if op in ('pause','latest'):
            current=self.read(uid,device,'latest',mode,None,0,None,catalog=catalog)
            return self.with_watch(current,uid,device['ip'])
        with m.live_lock:
            lock=m.operation_locks.setdefault(uid,threading.Lock())
        if not lock.acquire(False):
            raise ValueError('设备已有任务进行中，请稍后再试')
        try:
            ip=device['ip']
            if job:
                with m.database() as db:
                    if ip!=job[0] or not db.execute('SELECT 1 FROM process_watch WHERE device=? AND enabled=1 AND revision=?',(uid,job[1])).fetchone():
                        return None
            elif op=='sample' and self.watch(uid,ip):
                raise ValueError('服务器已在监控，请先暂停后再手动采样')
            if op=='start':
                result=self.start(data,device,mode,pid)
            else:
                result=self.read(uid,device,op,mode,pid,data.get('epoch',0),data.get('start'),catalog=catalog)
            return self.with_watch(result,uid,ip)
        finally:
            lock.release()

    def with_watch(self,result,uid,ip):
        watch=self.watch(uid,ip)
        if result is None and not watch:
            return None
        return dict(result or {},watch=watch)

    def read(self,uid,device,op,mode,pid,expected,selected,catalog=False):
        m=self.manager
        ip=device['ip']
        with m.database() as db:
            rows=db.execute('SELECT body FROM process_samples WHERE device=? ORDER BY id DESC LIMIT 60',(uid,))
            history=[json.loads(zlib.decompress(r[0])) for r in rows][::-1]
            history=[s for s in history if s['ip']==ip]
            latest=history[-1] if history else None
            history=[s for s in history if not s.get('invalid')]
            guard=db.execute('SELECT due,trip,baseline,epoch FROM process_guard WHERE ip=?',(ip,)).fetchone()
        due,trip,raw,epoch=guard or (0,'','{}',0)
        baseline=json.loads(raw)
        cached=True
        reason=trip
        # New samples carry their exact reservation. Legacy deadlines followed completion.
        matches=bool(trip and latest and latest.get('invalid')==trip and latest.get('epoch')==epoch
                     and (latest['deadline']==due if 'deadline' in latest
                          else abs(latest['stamp']-(due-300))<3))
        if matches and trip=='进程记录缺失或关键进程状态异常':
            reason=validate(latest,baseline,None,None) or '采样记录不完整'
        paused=requires_ack(reason)
        if op=='reset':
            if not paused or time.time()<due:
                raise ValueError('没有待确认的关键进程异常，或采样间隔尚未结束')
            with m.database() as db:
                changed=db.execute("""UPDATE process_guard SET trip='',baseline='{}',epoch=epoch+1
                              WHERE ip=? AND epoch=? AND trip=? AND due<=?""",(ip,epoch,trip,time.time()))
                if not changed.rowcount:
                    raise ValueError('状态已变化，请刷新')
            matches=False
            reason=trip=''
            epoch+=1
            baseline={}
        elif op=='sample' and not paused and not (trip and time.time()<due):
            if expected!=epoch:
                raise ValueError('监控会话已更新，请刷新后重新开始')
            target=None
            if pid:
                entry=baseline.get('targets',{}).get(str(pid))
                if not entry or selected!=entry[1]:
                    raise ValueError('进程身份已变化，请重新读取摘要')
                target=tuple(entry)
            last=history[-1] if history else {}
            if time.time()<due:
                if mode=='deep' or (last.get('mode'),last.get('pid'))!=(mode,pid):
                    raise ValueError('设备冷却中，请等待 %d 秒后再采样'%int(due-time.time()+1))
            else:
                if not collector.GATE.acquire(False):
                    raise ValueError('采集通道忙，本轮跳过')
                try:
                    snap,trip,due,baseline=self.collect(uid,device,mode,pid,target,baseline,epoch,catalog=catalog)
                finally:
                    collector.GATE.release()
                reason=trip
                latest=snap
                matches=bool(trip and snap)
                if not trip:
                    history.append(snap)
                    cached=False
        if catalog:
            history=[s for s in history if s.get('mode')!='target']
        if not history and not guard and not trip:
            return None
        targets=[dict(pid=int(key),name=name,start=start)
                 for key,(name,start) in baseline.get('targets',{}).items()]
        result=dict(trip=reason if requires_ack(reason) else '',
                    deferred='' if requires_ack(reason) else reason,
                    needSummary=reason in (REASONS['identity'],'设备启动标识变化'),targets=targets,epoch=epoch,remaining=max(0,int(due-time.time()+0.999)),cached=cached)
        # Never present an earlier failure as evidence for a later preflight stop.
        if matches:
            critical=[dict(name=r['name'],pid=r['pid'],state=r['state']) for r in
                      latest['processes'].values() if r['name'] in CRITICAL]
            result['incident']=dict(stamp=latest['stamp'],pressure=latest.get('pressure'),
                                    missed=latest['missed'],critical=critical)
        evidence=history[-1] if history else None
        if result['trip']:
            evidence=latest if 'incident' in result else None
        result['anomalies']=abnormal_processes(evidence,baseline,result['trip'])
        if history:
            last=history[-1]
            with m.database() as db:
                link=allocation_link(db,uid,last)
            result.update(render(history[-60:],link))
            if catalog:
                result.update(app_ports=last.get('mleak_ports'),app_boot=last.get('boot'))
            result.update(mode=last.get('mode','legacy'),pid=last.get('pid'),cached=cached)
        return result

    def collect(self,uid,device,mode,pid,target,baseline,epoch,catalog=False):
        m=self.manager
        ip=device['ip']
        # Commit a fail-closed reservation before SSH, also across server processes.
        with m.database() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT due,trip,epoch FROM process_guard WHERE ip=?',(ip,)).fetchone()
            if row and (row[0]>time.time() or requires_ack(row[1]) or row[2]!=epoch):
                raise ValueError('设备采样状态变化，请刷新')
            basic=db.execute('SELECT due FROM resource_watch WHERE device=?',(uid,)).fetchone()
            if basic and basic[0]>time.time():
                raise ValueError('本分钟已采集设备资源，请在下一周期采样')
            due=time.time()+INTERVAL
            db.execute('INSERT OR REPLACE INTO process_guard VALUES(?,?,?,?,?)',
                       (ip,due,'采集未结束或上次采集中断',json.dumps(baseline),epoch))
        snap=None
        started=time.monotonic()
        try:
            remote=m.remote_factory(m.home,device,m.secret(uid))
            protected=[int(key) for key in baseline.get('critical',{})]
            selected_start=target[1] if target else None
            raw=remote.run(script(mode,pid,protected,selected_start,catalog=catalog),timeout=8)
            end=raw.splitlines()[-1] if raw else ''
            if end.startswith('STOP\t'):
                trip=REASONS.get(end.split('\t')[1],'设备保护检查未通过')
                if end=='STOP\tidentity' and target and target[0] in CRITICAL:
                    trip=target[0]+' 消失或身份变化'
                if end=='STOP\tcpu' and raw.startswith('G\t'):
                    measured=float(raw.splitlines()[0].split('\t')[1])
                    if 85<=measured<=100:
                        trip+='（预检 %.2f%%）'%measured
            else:
                if not raw.startswith('G\t'):
                    raise ValueError('缺少 CPU 预检')
                snap=parse(raw,int(time.time()))
                snap.update(ip=ip,deadline=due,elapsed=round((time.monotonic()-started)*1000),
                            mode=mode,pid=pid,epoch=epoch)
                trip=validate(snap,baseline,pid,target)
                if not trip and mode!='summary':
                    for key,row in snap['processes'].items():
                        if pid and key!=str(pid):
                            continue
                        if not row['threads'] or row['count']!=len(row['threads']):
                            trip='线程覆盖不完整'
                            break
                if not trip:
                    if not pid:
                        baseline['targets']={key:[row['name'],row['start']]
                                             for key,row in snap['processes'].items()}
                    baseline.update(boot=snap['boot'],critical=identities(snap))
                    if pid:
                        snap['processes']={str(pid):snap['processes'][str(pid)]}
        except (ValueError,OSError,TimeoutError):
            trip='连接失败、超时或采样数据不完整'
        if trip=='设备启动标识变化':
            baseline={}
        elif trip==REASONS['identity']:
            baseline.pop('targets',None)
        with m.database() as db:
            if snap and snap.get('resources') and (not trip or requires_ack(trip)):
                stats=dict(snap['resources'],mode=mode,cores=snap['cores'],uptime=snap['uptime'],
                           abnormalCount=len(abnormal_processes(snap,baseline,trip)))
                if mode!='target':
                    stats['processCount']=len(snap['processes'])
                db.execute('INSERT INTO resource_samples VALUES(?,?,?)',
                           (uid,snap['stamp'],json.dumps(stats)))
            if snap:
                snap['invalid']=trip
                db.execute('INSERT INTO process_samples(device,body) VALUES(?,?)',
                           (uid,zlib.compress(json.dumps(snap,separators=(',',':')).encode(),1)))
            db.execute('UPDATE process_guard SET due=?,trip=?,baseline=? WHERE ip=?',
                       (due,trip,json.dumps(baseline),ip))
            if requires_ack(trip):
                db.execute('UPDATE process_watch SET enabled=0 WHERE ip=?',(ip,))
            if requires_ack(trip) and db.execute("SELECT 1 FROM sqlite_master WHERE name='alerts'").fetchone():
                db.execute('INSERT INTO alerts(stamp,message,delivery,retry) VALUES(?,?,?,0)',
                           (int(time.time()),ip+' 关键进程异常，监控暂停 · '+trip,'站内'))
        return snap,trip,due,baseline
