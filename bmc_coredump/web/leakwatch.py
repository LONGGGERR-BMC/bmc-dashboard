"""Opt-in, session-bound monitoring. Only local records are used for reports."""
import collections
import secrets
import insights
import leakarchive
import json
import shutil
import time

import allocations as a
import memory


def report(data, home, database):
    key = memory.number(data['id'])
    with database() as db:
        files = a.metadata(db)
    current = next((x for x in files if x['id'] == key), None)
    if not current:
        raise ValueError('请选择已有快照')
    if data['op']=='risk':
        return insights.risk(current,files,data,home,database)
    if data['op']=='source':
        return insights.source(current,data,home,database)
    if data['op'] == 'age':
        return age(current, a.snapshot(home, database, key), data)
    identity = a.identity(current)
    if not all(identity):
        raise ValueError('请使用带会话标识的新版实时快照查看函数增长')
    series = [x for x in files[files.index(current):] if a.identity(x) == identity][:12]
    records = []
    candidates = collections.Counter()
    for item in reversed(series):
        summary, sizes = a.summary(home, database, item['id'])
        valid = not summary['truncated'] and item['stats'].get('untracked') == 0
        records.append((item, sizes if valid else None))
        if valid:
            candidates.update(sizes)
    query = str(data.get('query','')).casefold()
    choices = [site for site, _ in candidates.most_common() if query in ' '.join(site).casefold()]
    site = tuple(data.get('site') or (choices[0] if choices else ()))
    if site not in candidates:
        site = ()
    points = [dict(id=x['id'],stamp=x['stamp'],bytes=sizes.get(site,0) if sizes is not None and site else None)
              for x,sizes in records]
    return dict(sites=choices[:150],count=len(choices),site=site,points=points)


def age(meta, snap, data):
    seconds = memory.number(data.get('seconds',600))
    if seconds not in (0,600,3600,86400):
        raise ValueError('请选择存活时长')
    if not meta['stats']:
        raise ValueError('离线文件没有可靠采集时间，无法计算存活时长')
    bins = [0,0,0,0]
    groups = {}
    unknown = 0
    for row in snap['blocks']:
        elapsed = meta['stamp'] - row['time']
        if row['time'] <= 0 or elapsed < 0:
            unknown += 1
            continue
        bins[sum(elapsed >= limit for limit in (600,3600,86400))] += 1
        if elapsed < seconds:
            continue
        site = a.label(row,'rank')
        group = groups.setdefault(site,dict(label=site,count=0,bytes=0,oldest=0))
        group['count'] += 1
        group['bytes'] += row['size']
        group['oldest'] = max(group['oldest'],elapsed)
    rows = sorted(groups.values(),key=lambda g:-g['bytes'])
    page = memory.number(data.get('page',0))
    return dict(bins=bins,unknown=unknown,truncated=snap['truncated'],shown=snap['shown'],
                total=snap['total'],count=len(rows),rows=rows[page*25:page*25+25])


class Watch:
    """Independent per-process state, serial I/O and shared device budgets."""
    def __init__(self,home,database,services):
        self.home,self.database,self.services = home,database,services
        self.job = dict(enabled=False,note='后台采集已关闭')
        self.busy = False
        self.jobs = {}
        self.next_read = {}
        self.last_reader = {}
        self.next_capture = {}

    def configure(self,data):
        route = data['route']
        mode = data['mode']
        minutes,kib = memory.number(data['minutes']),memory.number(data['kib'])
        if (mode not in ('light','smart','deep') or not 5<=minutes<=60 or not 1<=kib<=65536
                or not isinstance(route,dict) or not isinstance(data['proc'],str)):
            raise ValueError('请检查模式、间隔和增长阈值')
        if route.get('op')=='monitor' and set(route) <= {'op','device','service'}:
            service = route.get('service','IPMIMain')
            if service not in self.services or service!=data['proc']:
                raise ValueError('请选择已有调试会话')
            with self.database() as db:
                row=db.execute('SELECT ip FROM devices WHERE id=?',(memory.number(route['device']),)).fetchone()
            if not row:
                raise ValueError('请选择已登记设备')
            address=row[0]
        elif route.get('op')=='live' and set(route) in ({'op','source'},{'op','device','port'}):
            address=memory.endpoint(route,self.home,self.database)
        else:
            raise ValueError('请使用已连接的监控来源')
        session = memory.number(data['session'])
        if not session and mode!='light':
            raise ValueError('请升级 mleak 后启用自动快照')
        limit=memory.number(data.get('limit',0))
        if limit>100:
            raise ValueError('请将快照次数设为 0 到 100')
        now=int(time.time())
        return dict(enabled=True,limit=limit,saved=0,mode=mode,route=route,address=address,pid=memory.number(data['pid']),
                    proc=data['proc'],session=session,minutes=minutes,kib=kib,history=[],
                    interval={'light':60,'smart':30,'deep':15}[mode],due=now,
                    next_full=now+minutes*60 if mode=='deep' else now,note='等待首次统计')

    async def handle(self,data):
        op=data['op']
        if op in ('trend','age','risk','source'):
            return await a.background(report,data,self.home,self.database)
        active=[x for x in self.jobs.values() if x['enabled']]
        if op=='start':
            job=self.configure(data)
            ip=job['address'].split(':')[0]
            same=[x for x in active if x['ip']==ip]
            if len(active)>=8 or len(same)>=2:
                raise ValueError('请先停止其他任务，每台设备最多两个进程，服务器最多八个')
            if any(x['pid']==job['pid'] or
                   (x['address'],x['proc'])==(job['address'],job['proc']) for x in same):
                raise ValueError('设备上的该进程已有后台任务')
            if self.busy:
                raise ValueError('请等待本轮采集完成')
            job.update(ip=ip,key=secrets.token_hex(8))
            self.jobs[job['key']]=job
            self.job=job
            # Only the latest completed task cards are kept in RAM. Snapshots remain on disk.
            if len(self.jobs)>32:
                oldest=next(k for k,x in self.jobs.items() if not x['enabled'])
                self.jobs.pop(oldest)
        elif op=='stop':
            key=data.get('key')
            if key is None and len(active)==1:
                key=active[0]['key']
            if key not in self.jobs:
                raise ValueError('请选择要停止的进程')
            self.jobs[key].update(enabled=False,note='已停止，不再发起新请求')
        elif op!='status':
            raise ValueError('请选择监控操作')
        state=dict(self.job,busy=self.busy,jobs=list(self.jobs.values()))
        state['enabled']=any(x['enabled'] for x in self.jobs.values())
        return state

    def guard(self,j):
        route=j['route']
        if route['op']=='live' and memory.endpoint(route,self.home,self.database)!=j['address']:
            raise ValueError('设备地址已变更')
        ip=j['address'].split(':')[0]
        with self.database() as db:
            if route['op']=='monitor' and not db.execute('SELECT 1 FROM devices WHERE id=? AND ip=?',
                                                       (route['device'],ip)).fetchone():
                raise ValueError('设备地址已变更')
            if db.execute("SELECT 1 FROM process_guard WHERE ip=? AND trip!=''",(ip,)).fetchone():
                raise ValueError('设备处于保护状态')

    async def read(self,j):
        route=j['route']
        if route['op']=='monitor':
            return await self.services[j['proc']].handle(dict(op='monitor',device=route['device']))
        return await memory.live(j['address'])

    async def capture(self,j):
        route=j['route']
        args=dict(op='capture',pid=j['pid'],full=True,session_ms=j['session'])
        if route['op']=='monitor':
            return await self.services[j['proc']].handle(dict(args,device=route['device']))
        return await a.handle(dict(route,**args),self.home,self.database)

    async def notify(self,job,kind,detail):
        try:
            await a.background(leakarchive.alert,self.database,job,kind,detail)
        except Exception:
            job['note']+=' · 站内告警写入失败'

    async def tick(self):
        now=time.time()
        if self.busy or memory.busy:
            return
        active=[x for x in self.jobs.values() if x['enabled']]
        ready=[x for x in active if x['due']<=now and
               (self.next_read.get(x['ip'],0)<=now or self.last_reader.get(x['ip'])==x['key'])]
        if not ready:
            return
        j=min(ready,key=lambda x:x['due'])
        self.busy=True
        changed=False
        try:
            self.guard(j)
            result=await self.read(j)
            if not j['enabled']:
                return
            s=result['stats']
            if (s['pid'],s['proc'],s.get('session_ms',0))!=(j['pid'],j['proc'],j['session']):
                changed=True
                raise ValueError('设备进程或会话已变化')
            if j['mode']!='light':
                a.check_capability(s)
                if s['untracked']:
                    raise ValueError('设备存在未跟踪分配')
            checked=result['checked']
            if checked<=j.get('checked',0):
                return
            j.update(checked=checked,stats=s,note='统计正常')
            history=j['history']
            if history and s['live_bytes']<=history[-1]:
                history.clear()
            history.append(s['live_bytes'])
            del history[:-4]
            rising=len(history)==4 and history[-1]-history[0]>=j['kib']*1024
            if rising:
                await self.notify(j,'持续增长','连续 3 次增长，共增加 %d B，阈值 %d KiB，需排查是否泄漏'%
                                  (history[-1]-history[0],j['kib']))
                if not j['enabled']:
                    return
            if j['mode']=='light' or (j['mode']=='smart' and not rising) or time.time()<j['next_full']:
                return
            if time.time()<self.next_capture.get(j['ip'],0):
                j['note']='同设备快照冷却中，等待下一轮'
                return
            with self.database() as db:
                pending=db.execute('''SELECT due FROM process_watch WHERE enabled=1 AND ip=?
                    UNION ALL SELECT due FROM resource_watch r JOIN devices d ON r.device=d.id
                    WHERE r.enabled=1 AND d.ip=?''',(j['ip'],j['ip'])).fetchall()
            if any(not 22 < due[0]-time.time() < 55 for due in pending):
                j['note']='正在错开设备监控采样窗口'
                return
            if shutil.disk_usage(self.home).free<512*1024**2:
                raise ValueError('服务器可用空间不足 512 MiB')
            self.guard(j)
            j.update(note='正在采集完整快照')
            self.next_capture[j['ip']]=time.time()+60
            saved=await self.capture(j)
            j.update(snapshot=saved['id'],next_full=int(time.time())+j['minutes']*60,history=[])
            j['saved']+=1
            if j['enabled'] and j['limit'] and j['saved']>=j['limit']:
                j.update(enabled=False,note='已达到快照次数，任务结束')
            elif j['enabled']:
                j['note']='完整快照已保存'
        except Exception as exc:
            if j['enabled']:
                message=str(exc) if type(exc) is ValueError and str(exc).startswith(('设备','请','服务器')) else '采集失败或超时，请检查连接和负载'
                j.update(enabled=False,note='已熔断 · '+message)
                if changed:
                    await self.notify(j,'会话变化','进程可能已重启或来源已切换，任务已停止')
                else:
                    await self.notify(j,'采集失败','任务已停止，请在监控配置核对设备连接和负载')
        finally:
            self.last_reader[j['ip']]=j['key']
            self.next_read[j['ip']]=time.time()+5
            self.busy=False
            j['due']=int(time.time())+j['interval']
