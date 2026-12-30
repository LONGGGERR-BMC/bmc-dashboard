import json
import logging
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
from pathlib import Path

import collector as c
import discovery
import core_analysis
import delivery

def now():
    return int(time.time())


class Engine:
    def __init__(self,home,db,secret,event):
        self.home,self.db,self.secret,self.event=home,db,secret,event
        self.storage=home/'archives'
        self.storage.mkdir(exist_ok=True)
        with db() as con:
            con.executescript("""
            CREATE TABLE IF NOT EXISTS monitors(
                device INTEGER PRIMARY KEY, enabled INTEGER, path TEXT, interval INTEGER,
                rate INTEGER, process TEXT, start TEXT, end TEXT, due INTEGER, fails INTEGER DEFAULT 0,
                note TEXT DEFAULT '', stats TEXT DEFAULT '{}', checked INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS jobs(
                id INTEGER PRIMARY KEY, device INTEGER, ip TEXT, kind TEXT, status TEXT,
                path TEXT, rate INTEGER, process TEXT, created INTEGER, note TEXT DEFAULT '');
            CREATE INDEX IF NOT EXISTS job_state ON jobs(status,device);
            CREATE TABLE IF NOT EXISTS captures(
                id INTEGER PRIMARY KEY, device INTEGER, ip TEXT, source TEXT, stamp INTEGER,
                fingerprint TEXT, digest TEXT, artifact TEXT, meta TEXT, bytes INTEGER);
            CREATE TABLE IF NOT EXISTS discovery_cursor(device INTEGER,path TEXT,todo TEXT,PRIMARY KEY(device,path));
            CREATE TABLE IF NOT EXISTS core_cursor(device INTEGER,path TEXT,offset INTEGER,PRIMARY KEY(device,path));
            CREATE INDEX IF NOT EXISTS seen ON captures(device,fingerprint);
            CREATE TABLE IF NOT EXISTS alerts(
                id INTEGER PRIMARY KEY, stamp INTEGER, message TEXT, acknowledged INTEGER DEFAULT 0,
                delivery TEXT DEFAULT '站内', retry INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS alert_receipts(
                alert INTEGER NOT NULL, channel TEXT NOT NULL, PRIMARY KEY(alert,channel));
            CREATE INDEX IF NOT EXISTS outstanding ON alerts(acknowledged,id DESC);
            CREATE INDEX IF NOT EXISTS deliveries ON alerts(retry);
            CREATE TABLE IF NOT EXISTS rejected(device INTEGER, fingerprint TEXT, PRIMARY KEY(device,fingerprint));
            CREATE TABLE IF NOT EXISTS readings(device INTEGER,stamp INTEGER,stats TEXT);
            CREATE INDEX IF NOT EXISTS history ON readings(device,stamp);
            UPDATE jobs SET status='queued',note='服务恢复，等待复查' WHERE status='running';
            """)
            core_analysis.schema(con)
            import materials
            materials.schema(con)
        self.last={}

    def directory(self):
        return Path(tempfile.mkdtemp(prefix=time.strftime('%Y%m%d-'),dir=self.storage))

    def state(self):
        with self.db() as db:
            def rows(sql):
                return [dict(row) for row in db.execute(sql)]
            monitors=rows('SELECT m.*,d.ip FROM monitors m JOIN devices d ON m.device=d.id')
            for item in monitors:
                item['stats']=json.loads(item['stats'])
            captures=rows('SELECT id,device,ip,source,stamp,digest,meta,bytes,(SELECT state FROM analyses WHERE capture=captures.id ORDER BY id DESC LIMIT 1) AS analysis FROM captures WHERE id NOT IN (SELECT id FROM capture_bin) ORDER BY id DESC LIMIT 100')
            for item in captures:
                item['meta']=json.loads(item['meta'])
            return dict(monitors=monitors,captures=captures,
                        jobs=rows("SELECT * FROM jobs ORDER BY status IN ('running','queued') DESC,id DESC LIMIT 100"),
                        alerts=rows('SELECT * FROM alerts ORDER BY acknowledged,id DESC LIMIT 100'),
                        total=db.execute('SELECT count(*) FROM captures WHERE id NOT IN (SELECT id FROM capture_bin)').fetchone()[0],
                        unread=db.execute('SELECT count(*) FROM alerts WHERE acknowledged=0').fetchone()[0],
                        channels=delivery.channels(self.home))

    def page(self,data):
        kind=data.get('kind')
        page=data.get('page',1)
        uid=data.get('device')
        query=data.get('q','')
        if (kind not in ('captures','jobs','alerts','events') or
                set(data)-{'kind','page','device','q','from','to'} or
                type(page)!=int or not 1<=page<=10000000 or
                not isinstance(query,str) or len(query)>128):
            raise ValueError('请检查分页和筛选条件')
        clauses=['id NOT IN (SELECT id FROM capture_bin)'] if kind=='captures' else []
        params=[]
        if uid is not None:
            if kind not in ('captures','jobs') or type(uid)!=int or not 0<=uid<2**63:
                raise ValueError('请选择有效设备')
            clauses.append('device=?')
            params.append(uid)
        fields={'jobs':['ip','path','process','status','note','kind'],
                'captures':['ip','source','meta','digest'],
                'events':['message'],'alerts':['message','delivery']}
        if query.strip():
            clauses.append('('+' OR '.join('instr(lower('+key+'),lower(?))>0' for key in fields[kind])+')')
            params.extend([query.strip()]*len(fields[kind]))
        stamp='created' if kind=='jobs' else 'stamp'
        for k,op in [('from','>='),('to','<')]:
            if k in data:
                if type(data[k])!=int or not 0<=data[k]<2**63:
                    raise ValueError('请检查时间范围')
                clauses.append(stamp+op+'?')
                params.append(data[k])
        where=' WHERE '+' AND '.join(clauses) if clauses else ''
        columns='*'
        if kind=='captures':
            columns=('id,device,ip,source,stamp,digest,meta,bytes,'
                     '(SELECT state FROM analyses WHERE capture=captures.id ORDER BY id DESC LIMIT 1) AS analysis')
        with self.db() as db:
            db.execute('BEGIN')
            total=db.execute('SELECT count(*) FROM '+kind+where,params).fetchone()[0]
            pages=max(1,(total+24)//25)
            page=min(page,pages)
            rows=[dict(row) for row in db.execute('SELECT '+columns+' FROM '+kind+where+
                  ' ORDER BY id DESC LIMIT 25 OFFSET ?',params+[(page-1)*25])]
        if kind=='captures':
            for row in rows:
                row['meta']=json.loads(row['meta'])
        return dict(rows=rows,total=total,page=page,pages=pages)

    def alert(self,db,message):
        self.event(db,message)
        external=bool(delivery.channels(self.home))
        db.execute('INSERT INTO alerts(stamp,message,delivery,retry) VALUES(?,?,?,?)',
                   (now(),message,'等待通知' if external else '站内',now() if external else 0))

    def command(self,action,data):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if action=='ack':
                db.execute('UPDATE alerts SET acknowledged=1 WHERE id=?',(int(data['id']),))
                return {'ok':True}
            if action=='cancel':
                db.execute("UPDATE jobs SET status='cancelled',note='用户停止' WHERE id=? AND status IN ('queued','running')",(int(data['id']),))
                return {'ok':True}
            if action=='history':
                return {'history':[json.loads(r[0]) for r in db.execute(
                    'SELECT stats FROM readings WHERE device=? ORDER BY stamp DESC LIMIT 60',(int(data['id']),))]}
            ids=data['ids']
            if not isinstance(ids,list) or not 1<=len(ids)<=50 or any(type(i)!=int for i in ids):
                raise ValueError('每批请选择 1 至 50 台')
            path=discovery.encode(data,c.validate) if data.get('mode') else c.validate(data.get('path',c.SITE['default_core']))
            interval=int(data.get('interval',300))
            rate=int(data.get('rate',256))
            proc=data.get('process','')
            start,end=data.get('start','00:00'),data.get('end','00:00')
            if not 60<=interval<=86400 or not 32<=rate<=512 or not re.fullmatch('[a-zA-Z0-9_.-]{0,15}',proc):
                raise ValueError('请核对周期、限速和进程名')
            if not all(re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',x) for x in (start,end)):
                raise ValueError('请核对时间')
            for i,uid in enumerate(dict.fromkeys(ids)):
                dev=db.execute('SELECT * FROM devices WHERE id=?',(uid,)).fetchone()
                if not dev:
                    raise ValueError('设备不存在')
                if action=='pause':
                    db.execute('UPDATE monitors SET enabled=0,note=? WHERE device=?',('已暂停',uid))
                    db.execute("UPDATE jobs SET status='cancelled',note='计划暂停' WHERE device=? AND kind='监控' AND status IN ('queued','running')",(uid,))
                    continue
                if not dev['password']:
                    raise ValueError('设备未保存密码 '+dev['ip'])
                if action=='monitor':
                    db.execute("UPDATE jobs SET status='cancelled',note='计划更新' WHERE kind='监控' AND device=? AND status IN ('queued','running')",(uid,))
                    db.execute("""INSERT INTO monitors(device,enabled,path,interval,rate,process,start,end,due)
                    VALUES(?,1,?,?,?,?,?,?,?) ON CONFLICT(device) DO UPDATE SET enabled=1,
                    path=excluded.path,interval=excluded.interval,rate=excluded.rate,process=excluded.process,
                    start=excluded.start,end=excluded.end,due=excluded.due,fails=0,note='等待检查',stats='{}'""",
                               (uid,path,interval,rate,proc,start,end,now()+i*5))
                elif action=='collect':
                    if self.active(db,uid):
                        raise ValueError('设备已有排队或执行中的任务 '+dev['ip'])
                    db.execute("INSERT INTO jobs(device,ip,kind,status,path,rate,process,created) VALUES(?,?,'手动','queued',?,?,?,?)",
                               (uid,dev['ip'],path,rate,proc,now()))
                else:
                    raise ValueError('不支持的操作')
            self.event(db,{'monitor':'启用监控','pause':'暂停监控','collect':'提交采集'}[action]+' · '+str(len(set(ids)))+' 台')
            return {'ok':True}

    def active(self,db,uid):
        return db.execute("SELECT 1 FROM jobs WHERE device=? AND status IN ('queued','running')",(uid,)).fetchone()

    def stopped(self,job):
        with self.db() as db:
            return not db.execute("SELECT 1 FROM jobs WHERE id=? AND status='running'",(job['id'],)).fetchone()

    def reject(self,job,key):
        with self.db() as db:
            db.execute('INSERT OR IGNORE INTO rejected VALUES(?,?)',(job['device'],key))

    def seen(self,device,key):
        with self.db() as db:
            return db.execute('SELECT 1 FROM captures WHERE device=? AND fingerprint=?',(device,key)).fetchone() or db.execute(
                'SELECT 1 FROM rejected WHERE device=? AND fingerprint=?',(device,key)).fetchone()

    def measure(self,job,stats):
        uid=job['device']
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            record=db.execute('SELECT * FROM monitors WHERE device=?',(uid,)).fetchone()
            info=json.loads(db.execute('SELECT details FROM devices WHERE id=?',(uid,)).fetchone()[0])
            if stats.get('total'):
                info.update(load=stats['load'],free=stats['free'])
                info['ram']=round(100*(1-stats['free']/stats['total']),1)
            info.pop('reason',None)
            if record and job['kind']=='监控':
                before=json.loads(record['stats'])
                if stats.get('cpu') is not None:
                    info['cpu']=round(stats['cpu'],2)
                if job['process'] and (before.get('pids')!=stats['pids'] and (before or not stats['pids'])):
                    self.alert(db,job['ip']+' · '+job['process']+' PID '+str(before.get('pids',[]))+' → '+str(stats['pids']))
                stats['time']=now()
                db.execute('UPDATE monitors SET stats=?,checked=? WHERE device=?',(json.dumps(stats),now(),uid))
                db.execute('INSERT INTO readings VALUES(?,?,?)',(uid,now(),json.dumps(stats)))
            db.execute("UPDATE devices SET status='online',checked=?,details=? WHERE id=?",(now(),json.dumps(info),uid))

    def collect_files(self,folder,remote,meta):
        budget=c.LINK_LIMIT
        meta['missing']=[]
        paths=([meta['executable']] if meta['executable'] else [])+meta['libs']
        for i,path in enumerate(dict.fromkeys(paths)):
            if i>=48 or budget<=0 or not c.LIB.fullmatch(path) or '..' in path.split('/'):
                meta['missing'].append(path)
                continue
            try:
                dest=folder/'rootfs'/path[1:]
                temp=folder/'partial'/str(i)
                budget-=remote.fetch(path,temp,budget)
                dest.parent.mkdir(parents=True,exist_ok=True)
                temp.rename(dest)
            except (ValueError,ConnectionError):
                meta['missing'].append(path)
        meta['libs']=meta['libs'][:48]
        meta['missing_count']=len(meta['missing'])
        meta['missing']=meta['missing'][:48]

    def archive(self,job,folder,core,meta,name,key):
        digest=c.checksum(core)
        meta.update(host=job['ip'],core=name,sha256=digest)
        (folder/'manifest.json').write_text(json.dumps(meta,ensure_ascii=False,indent=2))
        with (folder/'SHA256SUMS').open('w') as sums:
            for item in [core,folder/'manifest.json']+sorted((folder/'rootfs').rglob('*')):
                if item.is_file():
                    sums.write(c.checksum(item)+'  '+str(item.relative_to(folder))+'\n')
        dest=folder/'bundle.tar.gz'
        with tarfile.open(dest,'x:gz',compresslevel=2) as tar:
            for component in ('core','rootfs','manifest.json','SHA256SUMS'):
                if (folder/component).exists():
                    tar.add(folder/component,arcname='CoreDump_'+folder.name+'/'+component)
        self.record(job['device'],job['ip'],name,key,digest,dest,meta)

    def record(self,uid,ip,name,key,digest,dest,meta):
        summary={k:meta.get(k) for k in ('executable','signal','arch','threads','missing_count')}
        summary.update({k:meta[k] for k in ('sdk_choice','sdk_pin','source_sha','source_root') if k in meta})
        if meta.get('symbol_sha'):
            summary['symbol_sha']=meta['symbol_sha']
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM captures WHERE device=? AND fingerprint=?',(uid,key)).fetchone():
                return False
            db.execute('INSERT INTO captures(device,ip,source,stamp,fingerprint,digest,artifact,meta,bytes) VALUES(?,?,?,?,?,?,?,?,?)',
                       (uid,ip,name,now(),key,digest,str(dest),json.dumps(summary),dest.stat().st_size))
            core_analysis.enqueue(db,db.execute('SELECT last_insert_rowid()').fetchone()[0])
            self.alert(db,ip+' · '+('上传' if not uid else '发现')+' core · '+digest[:12])
            return True

    def store_symbols(self,source):
        with source.open('rb') as f:
            if f.read(2) not in (b'PK',b'\x1f\x8b'):
                raise ValueError('符号包格式错误')
        digest=c.checksum(source)
        path=core_analysis.symbol_path(self.home,digest)
        path.parent.mkdir(mode=0o700,exist_ok=True)
        try:
            os.link(source,path)
        except FileExistsError:
            if path.is_symlink() or c.checksum(path)!=digest:
                raise ValueError('符号包校验失败')
        return digest

    def upload(self,source,name,symbol_sha=''):
        c.space(self.home)
        core=c.unpack(source,source.parent/'core')
        meta=c.inspect_core(core)
        digest=c.checksum(core)
        key=c.checksum(source)
        if symbol_sha:
            path=core_analysis.symbol_path(self.home,symbol_sha)
            if not path.is_file() or path.is_symlink():
                raise ValueError('未找到符号包')
            meta['symbol_sha']=symbol_sha
            key+=':'+symbol_sha
        return self.record(0,'本地上传',name,key,digest,source,meta)

    def next_job(self):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            for row in db.execute("""SELECT m.*,d.ip FROM monitors m JOIN devices d ON m.device=d.id
                                     WHERE enabled=1 AND due<=? ORDER BY due LIMIT 50""",(now(),)):
                if not c.window(row['start'],row['end'],time.strftime('%H:%M')):
                    db.execute('UPDATE monitors SET due=?,note=? WHERE device=?',(now()+60,'计划时段外',row['device']))
                    continue
                if not self.active(db,row['device']):
                    db.execute("INSERT INTO jobs(device,ip,kind,status,path,rate,process,created) VALUES(?,?,'监控','queued',?,?,?,?)",
                               (row['device'],row['ip'],row['path'],row['rate'],row['process'],now()))
                    break
            for job in db.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY id"):
                if job['kind']=='监控':
                    plan=db.execute('SELECT * FROM monitors WHERE device=?',(job['device'],)).fetchone()
                    if not plan or not plan['enabled'] or not c.window(plan['start'],plan['end'],time.strftime('%H:%M')):
                        db.execute("UPDATE jobs SET status='cancelled',note='不在计划内' WHERE id=?",(job['id'],))
                        continue
                if self.last.get(job['ip'],0)+60>now():
                    continue
                dev=db.execute('SELECT * FROM devices WHERE id=?',(job['device'],)).fetchone()
                if not dev:
                    db.execute("UPDATE jobs SET status='cancelled' WHERE id=?",(job['id'],))
                    continue
                db.execute("UPDATE jobs SET status='running' WHERE id=?",(job['id'],))
                return dict(job),dict(dev)

    def tick(self):
        if not c.GATE.acquire(False):
            return
        try:
            item=self.next_job()
            if not item:
                return
            job,dev=item
            try:
                c.space(self.home)
                status,note,_=c.scan(self,job,dev)
            except c.Deferred as e:
                status,note='deferred',str(e)+(' · 已停止，需手动重新提交' if job['kind']=='手动' else ' · 按计划退避')
            except (ConnectionError,subprocess.TimeoutExpired):
                status,note='failed','SSH 读取失败或超时'
            except Exception as e:
                status,note='failed','采集失败，检查主机密钥、权限或文件格式'
                if type(e) is ValueError and str(e).startswith(('设备缺少','设备地址','core 大小')):
                    note=str(e)
            self.last[job['ip']]=now()
            with self.db() as db:
                db.execute('BEGIN IMMEDIATE')
                if not db.execute("UPDATE jobs SET status=?,note=? WHERE id=? AND status='running'",(status,note,job['id'])).rowcount:
                    return
                previous=0
                if job['kind']=='监控':
                    m=db.execute('SELECT * FROM monitors WHERE device=?',(job['device'],)).fetchone()
                    previous=m['fails']
                    fails=0 if status=='done' else previous+1
                    db.execute('UPDATE monitors SET due=?,fails=?,note=? WHERE device=?',
                               (now()+c.backoff(m['interval'],fails),fails,note,job['device']))
                if status=='failed' and note.startswith('SSH'):
                    db.execute("UPDATE devices SET status='offline',checked=? WHERE id=?",(now(),job['device']))
                if status!='done' and (not previous or (job['kind']=='监控' and m['note']!=note)):
                    self.alert(db,job['ip']+' · '+note.split('\n',1)[0])
                if status=='done' and previous:
                    self.alert(db,job['ip']+' · 监控恢复')
        finally:
            c.GATE.release()

    def start(self):
        def loop(func,interval):
            while True:
                try:
                    func()
                except Exception as e:
                    logging.warning('Worker error %s',type(e).__name__)
                time.sleep(interval)
        for fn,delay in ((lambda:core_analysis.step(self.db,self.home),3),(self.tick,3),(lambda:delivery.send_one(self),5)):
            threading.Thread(target=loop,args=(fn,delay),daemon=True).start()
