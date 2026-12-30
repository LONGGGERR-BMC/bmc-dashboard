"""On-demand analysis of archived data. No transport or target access."""
import hashlib
import json
import re
import zlib
from pathlib import Path

import core_analysis


def signature(report):
    thread=report.get('current_thread')
    if not thread or not report.get('executable'):
        return None
    trace=[]
    for f in report.get('frames',[]):
        if f['thread']!=thread:
            continue
        match=re.match(r'^#\d+\s+(?:0x[\da-fA-F]+\s+in\s+)?([^ (]+)',f['frame'])
        if not match or match[1] in ('??','start_thread','clone','__GI_raise','__GI_abort',
                                       '__pthread_kill_implementation','raise','abort','pthread_kill'):
            continue
        trace.append((match[1],Path(f.get('location','')).name))
        if len(trace)==5:
            break
    if not trace:
        return None
    return (report['arch'],report['executable'],report['signal'],core_analysis.diagnose(report)['event'],tuple(trace))


def clusters(db):
    groups={}
    skipped=0
    rows=db.execute("""SELECT c.id,c.stamp,c.ip,c.digest,a.report FROM captures c JOIN analyses a
        ON a.id=(SELECT max(id) FROM analyses WHERE capture=c.id AND report IS NOT NULL
                 AND state IN ('done','partial'))
        WHERE c.id NOT IN (SELECT id FROM capture_bin) ORDER BY c.stamp DESC,c.id DESC""")
    for uid,stamp,ip,digest,raw in rows:
        key=signature(json.loads(raw))
        if not key:
            skipped+=1
            continue
        tag=hashlib.sha256(json.dumps(key).encode()).hexdigest()[:16]
        group=groups.setdefault(key,dict(tag=tag,arch=key[0],exe=key[1],signal=key[2],
                 event=key[3],trace=key[4],items=[],seen=set()))
        group['items'].append(dict(id=uid,stamp=stamp,ip=ip))
        group['seen'].add(digest)
    for g in groups.values():
        g['count']=len(g.pop('seen'))
    return dict(groups=sorted(groups.values(),key=lambda g:-g['count']),skipped=skipped)


def cpu(s,p,prev,old):
    if not old or not prev or 'boot' not in s or 'start' not in p or 'start' not in old or any(s.get(k)!=prev.get(k) for k in ('boot','epoch','cores')):
        return None
    if old['start']!=p['start'] or not 0<s['stamp']-prev['stamp']<=360:
        return None
    delta=s['total']-prev['total']
    if delta>0 and p['ticks']>=old['ticks']:
        return round(100*s['cores']*(p['ticks']-old['ticks'])/delta,2)


def snapshots(db,uid,ip):
    for row in db.execute('SELECT body FROM process_samples WHERE device=? ORDER BY id DESC',(uid,)):
        try:
            snap=json.loads(zlib.decompress(row[0]))
        except (ValueError,zlib.error):
            continue
        if snap.get('ip')==ip and not snap.get('invalid'):
            yield snap


def history(db,data):
    uid=data.get('device')
    if type(uid)!=int or not 0<uid<2**63:
        raise ValueError('请选择设备')
    device=db.execute('SELECT ip FROM devices WHERE id=?',(uid,)).fetchone()
    if not device:
        raise ValueError('设备已移除')
    ip=device[0]
    t=data.get('time')
    if type(t)!=int or not 0<t<2**40:
        raise ValueError('请选择关联时间')
    lo,hi=t-900,t+900
    pid=data.get('pid')
    if pid is not None and (type(pid)!=int or pid<=0):
        raise ValueError('请选择进程')
    name=str(data.get('name','')).split('/')[-1]
    samples=[]
    for snap in snapshots(db,uid,ip):
        if snap['stamp']<lo:
            break
        if snap['stamp']<=hi:
            samples.append(snap)
        if len(samples)>=120:
            break
    procs=[]
    prev=None
    for s in reversed(samples):
        for key,p in s['processes'].items():
            if pid and p['pid']!=pid:
                continue
            if name and name!=p['name'] and name[:15]!=p['name']:
                continue
            old=prev['processes'].get(key) if prev else None
            procs.append(dict(stamp=s['stamp'],name=p['name'],pid=p['pid'],state=p['state'],
                instance=hashlib.sha256(str((s.get('boot'),p['pid'],p.get('start',s['stamp']))).encode()).hexdigest()[:8],
                cpu=cpu(s,p,prev,old),rss=p.get('rss'),threads=p.get('count'),
                tasks=[[v['tid'],v['name'],v['state']] for v in p.get('threads',{}).values()][:128]))
        prev=s
    resources=[]
    for table in ('resource_samples','readings'):
        for stamp,raw in db.execute('SELECT stamp,stats FROM '+table+
                ' WHERE device=? AND stamp BETWEEN ? AND ? ORDER BY stamp LIMIT 120',(uid,lo,hi)):
            info=json.loads(raw)
            ram=info.get('ram')
            if info.get('total') and info.get('free') is not None:
                ram=round(100*(1-info['free']/info['total']),1)
            resources.append([stamp,info.get('cpu'),ram])
    logs=[]
    for table in ('events','alerts'):
        for stamp,msg in db.execute('SELECT stamp,message FROM '+table+
                ' WHERE stamp BETWEEN ? AND ? AND instr(message,?)>0 ORDER BY stamp LIMIT 100',(lo,hi,ip)):
            if re.search(r'(?<![\d.])'+re.escape(ip)+r'(?![\d.])',msg):
                logs.append([stamp,msg])
    return dict(ip=ip,time=t,resources=sorted(resources,key=lambda a:a[0]),processes=procs,logs=sorted(logs))


def command(database,data):
    with database() as db:
        db.execute('PRAGMA query_only=ON')
        if data.get('op')=='clusters':
            return clusters(db)
        if data.get('op')=='history':
            return history(db,data)
        raise ValueError('请选择历史查询')
