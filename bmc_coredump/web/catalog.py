"""Process catalog. Local labels are never used to construct remote commands."""
import json
import re
import time
from pathlib import PurePosixPath

from toolchain_profiles import arch
from toolchains import build_records

NAME=re.compile(r'[\w.+@:-][\w .+@:-]{0,95}')


def match(device,target):
    a,b=arch(device),arch(target)
    return ('same' if a==b else 'different') if a and b else 'unknown'


def configs(db,uid,ip):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='process_profiles'").fetchone():
        return []
    return [json.loads(r[0]) for r in db.execute(
        'SELECT body FROM process_profiles WHERE device=? AND ip=? ORDER BY name',(uid,ip))]


def save(db,uid,ip,item):
    if not isinstance(item,dict) or set(item)!={'name','path','start','depends','arch'}:
        raise ValueError('请核对配置字段')
    name,path,deps=item['name'],item['path'],item['depends']
    if (not isinstance(name,str) or not NAME.fullmatch(name) or name.strip()!=name
            or item['start'] not in ('auto','systemd','init.d','supervisor','manual','other')
            or not isinstance(item['arch'],str) or not re.fullmatch(r'[a-zA-Z0-9_.-]{0,64}',item['arch'])
            or not isinstance(path,str) or (path and (not re.fullmatch(r'/[\w./+@:-]{1,255}',path)
            or '..' in PurePosixPath(path).parts or str(PurePosixPath(path))!=path))
            or not isinstance(deps,list) or len(deps)>32
            or any(not isinstance(v,str) or not NAME.fullmatch(v) or v==name for v in deps)):
        raise ValueError('请核对进程名、绝对路径、架构和依赖，不能依赖自身')
    if not db.execute('SELECT 1 FROM devices WHERE id=? AND ip=?',(uid,ip)).fetchone():
        raise ValueError('设备已变更，请刷新')
    db.execute('''CREATE TABLE IF NOT EXISTS process_profiles(
        device INTEGER,ip TEXT,name TEXT,body TEXT,PRIMARY KEY(device,ip,name))''')
    if len(configs(db,uid,ip))>=256 and not db.execute(
            'SELECT 1 FROM process_profiles WHERE device=? AND ip=? AND name=?',(uid,ip,name)).fetchone():
        raise ValueError('单设备最多保存 256 项配置')
    db.execute('''INSERT INTO process_profiles VALUES(?,?,?,?) ON CONFLICT(device,ip,name)
                  DO UPDATE SET body=excluded.body''',(uid,ip,name,json.dumps(item)))


def command(monitor,adapters,data):
    op,uid=data.get('op'),data.get('device')
    keys={'op','device','ip'}
    if op=='save':
        keys.add('profile')
    if op not in ('open','refresh','latest','save') or set(data)!=keys or type(uid)!=int or not 0<uid<2**63:
        raise ValueError('请选择已登记的设备')
    manager=monitor.manager
    device=manager.device(uid)
    ip=device['ip']
    if data['ip']!=ip:
        raise ValueError('设备地址已变更，请刷新')
    with manager.database() as db:
        if op=='save':
            db.execute('BEGIN IMMEDIATE')
            save(db,uid,ip,data['profile'])
        items=configs(db,uid,ip)
    info=monitor.handle(dict(device=uid,op='latest'),catalog=True,expected_ip=ip) or {}
    warn=''
    if op=='refresh' or (op=='open' and time.time()-info.get('stamp',0)>300):
        if not (info.get('watch') or info.get('trip') or info.get('remaining')):
            try:
                info=monitor.handle(dict(device=uid,op='sample',mode='summary',epoch=info.get('epoch',0)),
                                    catalog=True,expected_ip=ip) or info
            except ValueError as exc:
                warn=str(exc)
    platform=json.loads(device['details'] or '{}').get('arch') or ''
    builds=[]
    for r in build_records(manager.home/'mleak-builds'):
        t=r.get('manifest',{}).get('target','')
        if r.get('ok') and isinstance(t,str):
            builds.append(dict(id=r['id'],target=t,match=match(platform,t)))
    for item in items:
        item['match']=match(platform,item['arch'])
    rows=[{k:p.get(k) for k in ('pid','ppid','name','state','rss','cpu','count','start','launch')}
          for p in info.get('processes',[])]
    for p in rows:
        p['children']=[]
    indexed={p['pid']:p for p in rows}
    for p in rows:
        parent=indexed.get(p['ppid'])
        if parent:
            parent['children'].append(p['pid'])
    return dict(_ports=info.get("app_ports"),_boot=info.get("app_boot"),rows=rows,profiles=items,arch=platform,builds=builds,
                adapters={m.adapter.NAME:dict(route=route,adapter=m.adapter.ID) for route,m in adapters.items()},
                warning=warn or info.get('trip') or info.get('deferred') or '',
                watching=bool(info.get('watch')),stamp=info.get('stamp'),mode=info.get('mode'),
                cached=info.get('cached',True),remaining=info.get('remaining',0),missed=info.get('missed',0))

# Accessed only by the HTTP event loop. No timer, background scan or per-PID query.
_recent={}


def bind_stats(rows,report,port,source,stamp):
    stats=report.get('stats',{})
    checked=report.get('checked',0)
    if not stamp or not 0<=time.time()-checked<=300 or checked<stamp-5:
        return False
    row=rows.get(stats.get('pid'))
    if not row or row['name']!=stats.get('proc'):
        return False
    old=row.get('leak',{})
    if old.get('checked',0)<checked:
        row['leak']=dict(state='enabled',port=port,checked=checked,source=source,
                         **{k:stats[k] for k in ('live_bytes','live_blocks','vm_rss_kb')})
    return True


async def detect(result,data,adapters,home,database):
    import memory,realdebug
    hints=result.pop('_ports',None)
    boot=result.pop('_boot',None)
    uid,ip=data['device'],data['ip']
    stamp=result['stamp']
    rows={r['pid']:r for r in result['rows'] if r['pid']>1 and r.get('launch')!='kernel'}
    for row in rows.values():
        row.pop('leak',None)
    fresh=bool(stamp and 0<=time.time()-stamp<=300)
    result['detection']='unknown'
    if not rows or not fresh:
        return result
    if hints is not None:
        result['detection']='checked'
    # A managed service can be loopback-only. Bind its session to this boot
    # and process lifetime. Never infer a listening port from an adapter alone.
    for manager in adapters.values():
        with manager.database() as db:
            state=realdebug.get_state(db,uid)
        current=state.get('current') or {}
        if state.get('phase')!='debug' or not boot or current.get('boot')!=boot:
            continue
        target=current.get('target') or []
        if len(target)!=1 or len(target[0])<2:
            continue
        pid,start=target[0][:2]
        row=rows.get(int(pid))
        if not row or row['name']!=manager.adapter.NAME or str(row['start'])!=str(start):
            continue
        row['leak']=dict(state='pending',source='管理会话')
        saved=manager.monitor_cache.get(uid,{})
        if saved.get('key')==(boot,int(pid),str(start),state.get('remote')):
            bind_stats(rows,saved.get('result',{}),manager.adapter.PORT,'板内会话',stamp)
    allowed=set(memory.SITE['mleak_ports'])
    try:
        registered=[int(a.split(':')[1]) for a in memory.sources(home).values() if a.startswith(ip+':')]
    except ValueError:
        registered=[]
        result['detection']='partial'
    # Keep a single source of truth per address. A failed or changed service
    # must supersede any previous success before a row is labelled.
    now=time.monotonic()
    known=[]
    for address,item in list(memory.cache.items()):
        if address.startswith(ip+':') and item.get('due',0)>=now-300:
            port=int(address.split(':')[1])
            if port in allowed and 'result' in item:
                known.append(port)
    candidates=list(dict.fromkeys(n for n in registered+(hints or [])+known if n in allowed))
    if not candidates:
        return result
    key=(uid,ip)
    for last in list(_recent):
        if now-_recent[last][0]>=3600:
            _recent.pop(last)
    previous,cursor=_recent.get(key,(-301,0))
    reports={}
    failed=set()
    if (data['op'] in ('open','refresh') and not result['warning'] and not result['watching']
            and not memory.busy and (key in _recent or len(_recent)<128) and now-previous>=300):
        offset=cursor%len(candidates)
        ordered=candidates[offset:]+candidates[:offset]
        for i,port in enumerate(ordered[:2]):
            _recent[key]=(now,offset+i+1)
            try:
                address=memory.endpoint(dict(device=uid,port=port),home,database)
                if address!=ip+':'+str(port):
                    raise ValueError
                reports[port]=await memory.live(address,stats_only=True)
            except ValueError:
                failed.add(port)
                break
    for port in candidates:
        entry=memory.cache.get(ip+':'+str(port),{})
        report=reports.get(port)
        cached=entry.get('result',{})
        if not report or cached.get('checked',0)>report.get('checked',0):
            report=cached
        if (port in failed or 'error' in entry or
                not bind_stats(rows,report,port,'服务核验' if port in reports else '近期统计',stamp)):
            result['detection']='partial'
    return result

def impact(monitor,data):
    """Read only the selected instance and its namesake init script."""
    import collector
    if set(data)!={'op','device','ip','pid','start','name'}:
        raise ValueError('请重新选择目标进程')
    uid,pid,start,name=(data[k] for k in ('device','pid','start','name'))
    if (type(uid)!=int or type(pid)!=int or not 1<pid<=4194304 or type(start)!=int
            or start<0 or not isinstance(name,str) or not re.fullmatch('[A-Za-z0-9_][A-Za-z0-9_.-]{0,62}',name)):
        raise ValueError('请选择有效的业务进程')
    m=monitor.manager
    device=m.device(uid)
    if device['ip']!=data['ip']:
        raise ValueError('设备地址已变更')
    with m.database() as db:
        collector.check_protection(db,device['ip'])
    if not collector.GATE.acquire(False):
        raise ValueError('采集通道忙，请稍后再试')
    try:
        remote=m.remote_factory(m.home,device,m.secret(uid))
        command=r'''
set -e
read -r comm < /proc/PID/comm
test "$comm" = 'NAME'
birth=$(awk '{print $22}' /proc/PID/stat)
test "$birth" = 'BIRTH'
for f in /etc/init.d/NAME /etc/init.d/NAME.sh; do
 [ -f "$f" ] || continue
 test "$(wc -c < "$f")" -le 32768
 echo "FILE $f"
 cat "$f"
 echo
done
echo '@@PROCESS_LIST@@'
for f in /proc/[0-9]*/comm; do
 read -r n < "$f" 2>/dev/null || continue
 p=${f%/comm}; printf '%s %s\n' "${p##*/}" "$n"
done
test "$(awk '{print $22}' /proc/PID/stat)" = 'BIRTH'
'''.replace('PID',str(pid)).replace('BIRTH',str(start)).replace('NAME',name)
        raw=remote.run(command,timeout=8,limit=131072)
    finally:
        collector.GATE.release()
    script,marker,processes=raw.rpartition('@@PROCESS_LIST@@\n')
    if not marker:
        raise ValueError('核对数据不完整')
    targets={name}
    for match in re.finditer(r'(?m)^\s*killall\s+(?:-[\w-]+\s+)*([\w.+-]+)(?:\s|$)',script):
        targets.add(match[1])
    instances=[]
    for line in processes.splitlines():
        p,_,comm=line.partition(' ')
        if p.isdecimal() and comm in targets:
            instances.append(dict(pid=int(p),name=comm))
    if not any(r['name']==name and r['pid']==pid for r in instances):
        raise ValueError('进程已变化，请刷新')
    return dict(instances=instances,scripts=re.findall(r'(?m)^FILE (/etc/init.d/[\w.-]+)$',script),
                names=sorted(targets),blocked=True,shared=len(targets)>1 or len(instances)>1)
