"""Intranet-only dashboard. Passive monitoring requires opt-in."""
import asyncio
import engine as jobs
import collector
import hostkeys
import readiness
import transfers
import memory
import allocations
import leakwatch
import leakarchive
import toolchains
import realdebug
import realdebug_mctp
import processes
import core_analysis
import offline_gdb
import diskspace
import workbench
import csv
import datetime
import io
from site_config import check_device
import json
import os
import re
import sqlite3
import ssl
import subprocess
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path

import tornado.web as web
from cryptography.fernet import Fernet
from openpyxl import load_workbook

os.umask(0o077)
HOME = Path(os.environ.get('BMC_DATA', Path.home()/'.local/share/bmc-dashboard'))
HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
STATIC = Path(__file__).resolve().parent/'static'
DB = HOME/'inventory.db'
KEY = HOME/'devices.key'
if not KEY.exists():
    if DB.exists():
        raise RuntimeError('密钥缺失，停止启动')
    with KEY.open('xb') as f:
        f.write(Fernet.generate_key())
cipher = Fernet(KEY.read_bytes())
HOST = os.getenv('BMC_HOST','127.0.0.1')
PORT = int(os.getenv('BMC_PORT','8866'))


@contextmanager
def database():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


with database() as db:
    db.executescript("""
    CREATE TABLE IF NOT EXISTS allocation_trash(id INTEGER PRIMARY KEY, removed INTEGER);
    CREATE TABLE IF NOT EXISTS devices(
      id INTEGER PRIMARY KEY AUTOINCREMENT, ip TEXT UNIQUE, name TEXT, project TEXT,
      model TEXT, version TEXT, user TEXT, password BLOB, status TEXT DEFAULT 'unknown',
      checked INTEGER DEFAULT 0, details TEXT DEFAULT '{}');
    CREATE TABLE IF NOT EXISTS resource_samples(device INTEGER,stamp INTEGER,stats TEXT);
    CREATE TABLE IF NOT EXISTS resource_watch(device INTEGER PRIMARY KEY,enabled INTEGER,due REAL,note TEXT);
    CREATE TABLE IF NOT EXISTS resource_pressure(device INTEGER PRIMARY KEY,count INTEGER NOT NULL,generation INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS resource_history ON resource_samples(device,stamp);
    CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, stamp INTEGER, message TEXT);
    """)


def event(conn, message):
    conn.execute('INSERT INTO events(stamp,message) VALUES(?,?)',(int(time.time()),message))


def secret(device_id):
    with database() as conn:
        value = conn.execute('SELECT password FROM devices WHERE id=?',(device_id,)).fetchone()
    return cipher.decrypt(value[0]).decode() if value and value[0] else ''


engine=jobs.Engine(HOME,database,secret,event)
real_debug=realdebug.Manager(HOME,database,secret)
real_mctp=realdebug.Manager(HOME,database,secret,adapter_module=realdebug_mctp,namespace="mctp")
process_monitor=processes.Monitor(real_debug)
leak_watch=leakwatch.Watch(HOME,database,{'IPMIMain':real_debug,'MCTPMain':real_mctp})

def field(row, key, default='', limit=80):
    value = row.get(key, '') or ''
    if not isinstance(value, str) or len(value)>limit or (value and not value.isprintable()):
        raise ValueError('字段无效 '+key)
    return value.strip() or default


def endpoint(row):
    ip = field(row,'ip')
    user = field(row,'user',collector.SITE['ssh_user'])
    check_device(ip)
    if not re.fullmatch(r'[a-zA-Z_][a-zA-Z0-9_.-]{0,31}',user):
        raise ValueError('SSH 用户名格式错误')
    return ip,user


def save(conn, row, importing=False):
    if not isinstance(row,dict):
        raise ValueError('设备格式错误')
    ip,user = endpoint(row)
    uid = None if importing else row.get('id')
    old = conn.execute('SELECT * FROM devices WHERE id=?',(uid,)).fetchone()
    if uid and (not old or (old['ip'],old['user']) != (ip,user)):
        raise ValueError('地址和账号不可更换，请新建设备')
    pwd = row.get('password','')
    if not isinstance(pwd,str) or len(pwd)>256 or any(c in pwd for c in '\r\n\0'):
        raise ValueError('密码格式错误')
    encrypted = cipher.encrypt(pwd.encode()) if pwd else (old['password'] if old else None)
    info = (field(row,'name',ip),field(row,'project','未分组'),field(row,'model'),
            field(row,'version'),encrypted)
    if old:
        conn.execute('UPDATE devices SET name=?,project=?,model=?,version=?,password=? WHERE id=?',info+(uid,))
        event(conn,'更新设备 '+ip)
    else:
        uid = conn.execute('INSERT INTO devices(name,project,model,version,password,ip,user) VALUES(?,?,?,?,?,?,?)',
                           info+(ip,user)).lastrowid
        event(conn,'添加设备 '+ip)
    return uid


def parse_upload(upload):
    data = upload.body
    if upload.filename.lower().endswith('.xlsx'):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if len(archive.infolist())>150 or sum(e.file_size for e in archive.infolist())>8000000:
                raise ValueError('工作簿过大')
        book = load_workbook(io.BytesIO(data),read_only=True,data_only=True,keep_links=False)
        if book.active.max_row and book.active.max_row > 501:
            raise ValueError('一次最多导入 500 台')
        rows = book.active.iter_rows(values_only=True,max_col=8,max_row=502)
    else:
        rows = csv.reader(io.StringIO(data.decode('utf-8-sig')))
    names = {'名称':'name','地址':'ip','IP':'ip','项目':'project','机型':'model','版本':'version','账号':'user','密码':'password'}
    keys = [names.get(str(x).strip(),str(x).strip().lower()) if x else '' for x in next(rows,[])]
    if len(set(filter(None, keys))) != len(list(filter(None, keys))) or 'ip' not in keys or any(k and k not in names.values() for k in keys):
        raise ValueError('请按模板提供表头')
    items = []
    for line in rows:
        if any(x is not None and x!='' for x in line):
            items.append({k:str(v) for k,v in zip(keys,line) if k and v is not None})
        if len(items)>500:
            raise ValueError('一次最多导入 500 台')
    return items


def resource_history(uid):
    with database() as db:
        device=db.execute('SELECT ip,checked,details FROM devices WHERE id=?',(uid,)).fetchone()
        if not device:
            raise ValueError('设备不存在')
        guard=db.execute('SELECT due,trip FROM process_guard WHERE ip=?',(device['ip'],)).fetchone()
        rows=[]
        disk=[]
        mounts=[]
        def add(ts,info,source):
            item={key:info[key] for key in ('cpu','ram','total','free','uptime','load','loads','cores','arch','processCount','abnormalCount','mode')
                  if key in info}
            if item.get('total') and item.get('free') is not None:
                item['ram']=round(100*(1-item['free']/item['total']),1)
            if item:
                rows.append(dict(item,time=ts,source=source))
        for table,source in [('resource_samples','设备检查'),('readings','自动监控')]:
            for ts,raw in db.execute('SELECT stamp,stats FROM '+table+' WHERE device=? ORDER BY stamp DESC LIMIT 60',(uid,)):
                info=json.loads(raw)
                if table=='resource_samples' and 'volumes' in info:
                    mounts.append(dict(time=ts,volumes=info['volumes'],skipped=info.get('diskSkipped',False)))
                if table=='readings' and type(info.get('disk')) is int and info['disk']>=0:
                    disk.append(dict(time=ts,free=info['disk']))
                add(ts,info,'联合采样' if info.get('mode') else '定时采样' if info.get('scheduled') else source)
        if device['checked'] and not any(r['time']>=device['checked'] for r in rows):
            add(device['checked'],json.loads(device['details']),'设备记录')
        rows.sort(key=lambda r:r['time'])
        watch=db.execute('SELECT enabled,due,note FROM resource_watch WHERE device=?',(uid,)).fetchone()
        combined=process_monitor.watch(uid,device['ip'])
        enabled=bool(combined or (watch and watch[0]))
        note=combined['note'] if combined else watch[2] if watch else ''
        pause=None
        if note and not combined:
            event_row=db.execute('SELECT stamp FROM events WHERE message=? ORDER BY id DESC LIMIT 1',
                ('BMC 资源监控 · 设备 %d · 暂停'%uid+note,)).fetchone()
            pause=dict(time=event_row[0] if event_row else None,
                       legacy=note=='CPU 达到 85% 或可用内存低于 32 MiB 或 15%')
            if event_row:
                sample=db.execute('SELECT stats FROM resource_samples WHERE device=? AND stamp BETWEEN ? AND ? ORDER BY stamp DESC LIMIT 1',
                                  (uid,event_row[0]-5,event_row[0])).fetchone()
                if sample:
                    stats=json.loads(sample[0])
                    pause.update({k:stats[k] for k in ('cpu','free','total') if k in stats})
        due=max(watch[1] if watch else 0,guard[0] if guard else 0,
                device['checked']+processes.INTERVAL if device['checked'] else 0)
        return dict(enabled=enabled,note=note,pause=pause,ip=device['ip'],rows=rows[-60:],disk=disk[::-1],mounts=mounts[::-1],
                    mode=combined['mode'] if combined else 'basic',
                    protected=bool(guard and processes.requires_ack(guard['trip'])),
                    due=combined['due'] if combined else due)


def watch_settings(uid,enabled,note=''):
    with database() as db:
        db.execute("""INSERT INTO resource_watch VALUES(?,?,0,?)
                      ON CONFLICT(device) DO UPDATE SET enabled=excluded.enabled,note=excluded.note""",
                   (uid,int(enabled),note))
        db.execute("""INSERT INTO resource_pressure VALUES(?,0,1)
                      ON CONFLICT(device) DO UPDATE SET count=0,generation=generation+1""",(uid,))
        event(db,'BMC 资源监控 · 设备 %d · '%uid+('开启' if enabled else '暂停')+note)


async def monitor_tick():
    # A single dispatcher selects the oldest deadline across both sampling modes.
    with database() as db:
        row=db.execute("""SELECT due,1 AS combined FROM process_watch WHERE enabled=1
            UNION ALL SELECT due,0 FROM resource_watch r WHERE enabled=1 AND NOT EXISTS
            (SELECT 1 FROM process_watch p WHERE p.enabled=1 AND p.device=r.device)
            ORDER BY due LIMIT 1""").fetchone()
    if row and row[0]<=time.time():
        if row[1]:
            await process_tick()
        else:
            await resource_tick()


async def process_tick():
    await asyncio.get_running_loop().run_in_executor(None,process_monitor.tick)


def resource_current(uid,generation):
    if generation is None:
        return False
    with database() as db:
        row=db.execute("""SELECT COALESCE(p.generation,0) FROM resource_watch w
                          LEFT JOIN resource_pressure p ON p.device=w.device
                          WHERE w.device=? AND w.enabled=1 AND NOT EXISTS
                          (SELECT 1 FROM process_watch WHERE device=w.device AND enabled=1)""",(uid,)).fetchone()
    return row is not None and row[0]==generation


async def resource_tick():
    now=time.time()
    with database() as db:
        row=db.execute("""SELECT d.id,d.ip,d.user FROM resource_watch w JOIN devices d ON d.id=w.device
                          WHERE w.enabled=1 AND w.due<=? AND NOT EXISTS
                          (SELECT 1 FROM process_watch p WHERE p.device=w.device AND p.enabled=1)
                          ORDER BY w.due LIMIT 1""",(now,)).fetchone()
    if not row:
        return
    uid=row['id']
    info=resource_history(uid)
    if info['protected']:
        watch_settings(uid,False,'关键进程异常，监控暂停')
        return
    if info['due']>now or not collector.GATE.acquire(False):
        with database() as db:
            db.execute('UPDATE resource_watch SET due=? WHERE device=?',(max(now+5,info['due']),uid))
        return
    generation=None
    try:
        with database() as db:
            if not db.execute("""UPDATE resource_watch SET due=? WHERE device=? AND enabled=1 AND due<=?
                               AND NOT EXISTS (SELECT 1 FROM process_watch WHERE device=? AND enabled=1)""",
                              (now+processes.INTERVAL,uid,now,uid)).rowcount:
                return
            streak=db.execute('SELECT generation FROM resource_pressure WHERE device=?',(uid,)).fetchone()
            generation=streak[0] if streak else 0
        data=dict(row,password=secret(uid))
        status,details=await asyncio.get_running_loop().run_in_executor(None,probe,data,True)
        if not resource_current(uid,generation):
            return
        if status!='online' or not all(k in details for k in ('cpu','total','free')):
            if details.get('mismatch'):
                with database() as db:
                    hostkeys.warn(db,engine,row['ip'])
            watch_settings(uid,False,details.get('reason') or 'CPU 或内存数据不完整')
            return
        with database() as db:
            db.execute('INSERT INTO resource_samples VALUES(?,?,?)',
                       (uid,int(time.time()),json.dumps(dict(details,scheduled=True))))
        # Heavy collectors still receive every pressure observation immediately.
        reason=collector.observe(data['ip'],details)
        cpu,total,free=(details.get(k) for k in ('cpu','total','free'))
        valid=(isinstance(cpu,(int,float)) and 0<=cpu<=100 and
               isinstance(total,int) and isinstance(free,int) and 0<=free<=total and total>0)
        with database() as db:
            current=db.execute('SELECT generation FROM resource_pressure WHERE device=?',(uid,)).fetchone()
            enabled=db.execute('SELECT enabled FROM resource_watch WHERE device=?',(uid,)).fetchone()
            if not enabled or not enabled[0] or (current[0] if current else 0)!=generation:
                return
            db.execute('INSERT OR IGNORE INTO resource_pressure VALUES(?,0,?)',(uid,generation))
            db.execute('UPDATE resource_pressure SET count=CASE WHEN ? THEN count+1 ELSE 0 END WHERE device=?',
                       (bool(reason),uid))
            count=db.execute('SELECT count FROM resource_pressure WHERE device=?',(uid,)).fetchone()[0]
        if reason and (not valid or count>=5):
            note=('连续 5 次采样超限，基础监控暂停；本次 '+reason+
                  '；CPU %.2f%%，可用内存 %.2f MiB / 总内存 %.2f MiB'%(cpu,free/1024,total/1024)) if valid else reason
            watch_settings(uid,False,note)
    except Exception:
        if resource_current(uid,generation):
            watch_settings(uid,False,'资源读取异常，请检查设备连接')
    finally:
        collector.GATE.release()


def state():
    with database() as conn:
        devices = [dict(row) for row in conn.execute("""
            SELECT id,ip,name,project,model,version,user,status,checked,details,password IS NOT NULL AS saved,
                   max(coalesce((SELECT max(stamp) FROM resource_samples WHERE device=d.id),0),
                       coalesce((SELECT max(stamp) FROM readings WHERE device=d.id),0)) AS sampled
            FROM devices d ORDER BY id DESC""")]
        events = [dict(row) for row in conn.execute('SELECT stamp,message FROM events ORDER BY id DESC LIMIT 100')]
    for row in devices:
        row['details'] = json.loads(row['details'])
        row['details'].pop('volumes',None)
        if time.time()-row['checked']>300:
            row['status']='unknown'
    public={k:collector.SITE[k] for k in ('core_roots','default_core','mleak_ports','critical_processes','ssh_user','networks')}
    return dict(devices=devices,events=events,samples=[],platform=public,**engine.state())


# A fixed, read-only request. Never send an inventory password to an unverified host.
RESOURCE_QUERY = r"""printf '\nBMC:arch=%s\n' "$(uname -m)"
printf 'BMC:up=%s\n' "$(cut -d. -f1 /proc/uptime)"
mem=$(awk '/^MemTotal:/ {t=$2} /^MemAvailable:/ {a=$2} END{print t,a}' /proc/meminfo)
printf 'BMC:total=%s\nBMC:avail=%s\n' "${mem%% *}" "${mem#* }"
printf 'BMC:load=%s\n' "$(head -1 /proc/loadavg)"
grep -c '^cpu[0-9]' /proc/stat | awk '/^[0-9]+$/ {print "BMC:cores=" $1}'
first=$(head -1 /proc/stat)
printf 'BMC:first=%s\n' "$first"
sleep 1
last=$(head -1 /proc/stat)
printf 'BMC:last=%s\n' "$last"
""" + '(\n' + diskspace.GUARD + diskspace.QUERY + ')\n'


QUERY = RESOURCE_QUERY + r"""printf 'BMC:pattern=%s\n' "$(cat /proc/sys/kernel/core_pattern)"
printf 'BMC:limit=%s\n' "$(ulimit -c)"
printf 'BMC:model=%s\n' "$(tr -d '\000' 2>/dev/null < /sys/firmware/devicetree/base/model)"
printf 'BMC:version=%s\n' "$(sed -n 's/^VERSION_ID=//p' /etc/os-release 2>/dev/null | head -1)"
"""

def parse_probe(output):
    fields={}
    for line in output.decode(errors='replace').splitlines():
        if line.startswith('BMC:'):
            key,sep,value=line[4:].partition('=')
            if sep:
                fields[key]=value.strip()
    up=fields.get('up','')
    arch=fields.get('arch','')
    if not re.fullmatch(r'[A-Za-z0-9_.-]{1,40}',arch) or not re.fullmatch(r'[0-9]{1,18}',up):
        return 'unknown',{'reason':'SSH 已连接，未取得有效架构或运行时间'}
    info=dict(arch=arch,uptime=int(up),pattern=fields.get('pattern','')[:150],
              limit=fields.get('limit','')[:30],model=fields.get('model','')[:80],
              version=fields.get('version','').strip('"')[:80],
              load=fields.get('load','').partition(' ')[0][:30])
    total,avail=fields.get('total',''),fields.get('avail','')
    if all(re.fullmatch(r'[0-9]{1,20}',v) for v in (total,avail)) and 0<=int(avail)<=int(total) and int(total):
        info.update(total=int(total),free=int(avail))
        info['ram']=round(100*(1-int(avail)/int(total)),1)
    loads=fields.get('load','').split()[:3]
    if len(loads)==3 and all(re.fullmatch(r'[0-9]{1,8}(?:[.][0-9]{1,8})?',v) for v in loads):
        info['loads']=list(map(float,loads))
    if re.fullmatch(r'[1-9][0-9]{0,4}',fields.get('cores','')):
        info['cores']=int(fields['cores'])
    samples=[fields.get(k,'').split()[:9] for k in ('first','last')]
    if (len(samples[0])==len(samples[1]) and
            all(len(row)>=5 and row[0]=='cpu' and all(re.fullmatch(r'[0-9]{1,20}',n) for n in row[1:])
                for row in samples)):
        delta=[int(y)-int(x) for x,y in zip(samples[0][1:],samples[1][1:])]
        if min(delta)>=0 and sum(delta):
            info['cpu']=round(100*(1-sum(delta[3:5])/sum(delta)),1)
    if fields.get('diskSkip')=='pressure':
        info['diskSkipped']=True
    info['volumes']=diskspace.parse(output.decode(errors='replace').splitlines())
    return 'online',info


def probe(data,resources_only=False):
    ip,user = endpoint(data)
    pwd = data.get('password','')
    if not isinstance(pwd,str) or len(pwd)>256 or not pwd or any(c in pwd for c in '\r\n\0'):
        raise ValueError('请输入 SSH 密码')
    known = HOME/'known_hosts'
    if not known.is_file() or subprocess.run(['ssh-keygen','-F',ip,'-f',str(known)],
            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=4).returncode:
        return 'unknown',{'reason':'主机密钥未登记，请在设备管理中核对 SSH 指纹'}
    cmd = ['ssh','-F','/dev/null','-T','-oConnectTimeout=5','-oStrictHostKeyChecking=yes',
           '-oUserKnownHostsFile='+str(HOME/'known_hosts'),'-oNumberOfPasswordPrompts=1',
           '-oPubkeyAuthentication=no','-oPreferredAuthentications=password,keyboard-interactive',
           user+'@'+ip,RESOURCE_QUERY if resources_only else QUERY]
    try:
        env = {'PATH':'/usr/bin:/bin', 'DISPLAY':':0', 'SSH_ASKPASS_REQUIRE':'force',
               'SSH_ASKPASS':str(STATIC.parent/'askpass'), 'BMC_SSH_PASSWORD':pwd}
        run = subprocess.run(cmd,env=env,stdin=subprocess.DEVNULL,start_new_session=True,
                             capture_output=True,timeout=12)
    except subprocess.TimeoutExpired:
        return 'offline',{'reason':'连接超时'}
    if run.returncode:
        msg = run.stderr.lower()
        if b'host key' in msg or run.returncode in (6,7):
            return 'unknown',{'mismatch':True,'reason':'主机密钥未登记或不匹配，请在设备管理中核对 SSH 指纹'}
        if b'permission denied' in msg or run.returncode==5:
            return 'unknown',{'reason':'SSH 身份验证失败'}
        return 'offline',{'reason':'SSH 连接失败'}
    return parse_probe(run.stdout)


class Base(web.RequestHandler):
    def prepare(self):
        if self.request.host != f'{HOST}:{PORT}':
            raise web.HTTPError(403)
        if self.request.method=='POST':
            if self.request.headers.get('X-BMC')!='1' or self.request.headers.get('Origin',f'https://{HOST}:{PORT}')!=f'https://{HOST}:{PORT}':
                raise web.HTTPError(403)

    def set_default_headers(self):
        self.set_header('Cache-Control','no-store')
        self.set_header('X-Content-Type-Options','nosniff')
        self.set_header('Content-Security-Policy',"default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")

    def write_error(self,status_code,**kwargs):
        self.finish({'error':'请求被拒绝' if status_code==403 else '请求失败，请检查格式或服务日志'})


class Page(Base):
    def get(self, asset):
        file = STATIC/(asset or 'index.html')
        self.set_header('Content-Type',{'.js':'text/javascript','.html':'text/html','.css':'text/css'}[file.suffix]+'; charset=utf-8')
        self.finish(file.read_bytes())


class HelpPage(Base):
    """Only fixed manual resources are routed here, never device data."""
    async def get(self, asset):
        file = STATIC/'help'/(asset or 'index.html')
        if not file.is_file():
            raise web.HTTPError(404)
        mime = {'.html':'text/html; charset=utf-8', '.js':'text/javascript; charset=utf-8',
                '.png':'image/png', '.pdf':'application/pdf'}
        self.set_header('Content-Type', mime[file.suffix])
        if file.suffix == '.pdf':
            self.set_header('Content-Disposition', 'attachment; filename="BMC-Diagnostics-Guide.pdf"')
        with file.open('rb') as source:
            self.set_header('Content-Length', file.stat().st_size)
            for chunk in iter(lambda: source.read(128*1024), b''):
                self.write(chunk)
                await self.flush()


class API(Base):
    busy = False

    def get(self,action):
        if action!='state':
            raise web.HTTPError(404)
        self.finish(state())

    async def post(self,action):
        try:
            if self.request.files:
                data={'items':parse_upload(self.request.files['file'][0])}
                if action!='import':
                    raise ValueError('文件上传仅支持导入')
            else:
                data=json.loads(self.request.body)
            if not isinstance(data,dict):
                raise ValueError('请求格式错误')
            if action=='managed':
                import managed
                self.finish(await managed.dispatch(real_debug,data))
                return
            if action=='catalog':
                import catalog
                if data.get('op')=='impact':
                    self.finish(await asyncio.get_running_loop().run_in_executor(None,catalog.impact,process_monitor,data))
                    return
                adapters={'realdebug':real_debug,'realdebugmctp':real_mctp}
                result=await asyncio.get_running_loop().run_in_executor(None,catalog.command,process_monitor,adapters,data)
                self.finish(await catalog.detect(result,data,adapters,HOME,database))
                return
            if action=='crashhistory':
                import crash_history
                self.finish(await asyncio.get_running_loop().run_in_executor(None,crash_history.command,database,data))
                return
            if action=='materials':
                import materials
                self.finish(await asyncio.get_running_loop().run_in_executor(None,materials.command,engine,data))
                return
            if action=='records':
                self.finish(await asyncio.get_running_loop().run_in_executor(None,engine.page,data))
                return
            if action=='readiness':
                self.finish(await asyncio.get_running_loop().run_in_executor(None,readiness.check,engine,data))
                return
            if action=='gdb':
                self.finish(await asyncio.get_running_loop().run_in_executor(None,offline_gdb.command,database,HOME,data))
                return
            if action=='analysis':
                self.finish(await asyncio.get_running_loop().run_in_executor(None,core_analysis.command,database,data))
                return
            if action=='hostkeys':
                self.finish(await hostkeys.handle(data,HOME,database,endpoint,engine))
                return
            if action=='leakwatch':
                self.finish(await leak_watch.handle(data))
                return
            if action=='leakarchive':
                result=await allocations.background(leakarchive.handle,data,HOME,database)
                if isinstance(result,tuple):
                    filename,result=result
                    self.set_header('Content-Type','application/octet-stream')
                    self.set_header('Content-Disposition','attachment; filename="'+filename+'"')
                self.finish(result)
                return
            if action=='allocations':
                self.finish(await allocations.handle(data,HOME,database))
                return
            if action=='toolchains':
                self.finish(await toolchains.handle(data,HOME,real_debug))
                return
            if action=='processes':
                result=await asyncio.get_running_loop().run_in_executor(None,process_monitor.handle,data)
                self.set_header('Content-Type','application/json')
                self.finish(json.dumps(result))
                return
            if action=='realdebugmctp':
                self.finish(await real_mctp.handle(data))
                return
            if action=='realdebug':
                self.finish(await real_debug.handle(data))
                return
            if action=='memory':
                self.finish(await memory.handle(data,HOME,database))
                return
            if action in ('monitor','pause','collect','cancel','ack','history'):
                self.finish(engine.command(action,data))
                return
            if action=='workbench':
                uid=data.get('id')
                if type(uid)!=int or uid<=0 or set(data)!={'id'}:
                    raise ValueError('请选择已登记的设备')
                self.finish(await asyncio.get_running_loop().run_in_executor(
                    None,workbench.overview,database,resource_history,uid))
                return
            if action=='resources':
                uid=data.get('id')
                if type(uid)!=int or uid<=0 or set(data)!={'id','op'} or data['op'] not in ('latest','sample','start','pause'):
                    raise ValueError('请选择已登记的设备')
                result=resource_history(uid)
                if data['op']=='latest':
                    self.finish(result)
                    return
                if data['op']=='pause':
                    with database() as db:
                        db.execute('UPDATE process_watch SET enabled=0,revision=revision+1 WHERE device=? AND enabled=1',(uid,))
                    watch_settings(uid,False)
                    self.finish(resource_history(uid))
                    return
                if not secret(uid):
                    raise ValueError('请先保存设备连接信息')
                if data['op']=='start':
                    if result['protected']:
                        raise ValueError('设备保护中，无法开启资源监控')
                    if not result['enabled']:
                        watch_settings(uid,True)
                    self.finish(resource_history(uid))
                    return
                if result['enabled']:
                    raise ValueError('定时监控中，请勿重复采样')
                if result['protected'] or result['due']>time.time():
                    raise ValueError('设备处于保护或冷却期，请稍后再试')
                # Reserve the same per-device interval before yielding to the SSH worker.
                if collector.GATE.locked():
                    raise ValueError('设备采集进行中，请稍后再试')
                with database() as db:
                    db.execute('''INSERT INTO resource_watch VALUES(?,0,?,'')
                                  ON CONFLICT(device) DO UPDATE SET due=excluded.due''',
                               (uid,time.time()+processes.INTERVAL))
                await self.check({'id':uid})
                return
            if action=='probe':
                await self.check(data)
                return
            with database() as conn:
                if action=='save':
                    result={'id':save(conn,data)}
                elif action=='import':
                    items=data['items']
                    if not isinstance(items,list) or not 1<=len(items)<=500:
                        raise ValueError('请导入 1 至 500 台设备')
                    for item in items:
                        save(conn,item,True)
                    result={'count':len(items)}
                elif action=='remove':
                    conn.execute('BEGIN IMMEDIATE')
                    with real_mctp.database() as mdb:
                        if realdebug.get_state(mdb,data['id'])['phase']!='normal' or data['id'] in real_mctp.busy:
                            raise ValueError('请先恢复 MCTPMain 调试会话')
                    if realdebug.get_state(conn,data['id'])['phase']!='normal' or data['id'] in real_debug.busy:
                        raise ValueError('请先恢复实机调试会话，当前状态禁止移除设备')
                    row=conn.execute('SELECT ip FROM devices WHERE id=?',(data['id'],)).fetchone()
                    if not row or row[0]!=data.get('confirm'):
                        raise ValueError('请输入对应设备 IP 确认')
                    if conn.execute('SELECT 1 FROM process_watch WHERE device=? AND enabled=1',(data['id'],)).fetchone():
                        raise ValueError('请先暂停进程监控')
                    if conn.execute('SELECT 1 FROM resource_watch WHERE device=? AND enabled=1',(data['id'],)).fetchone():
                        raise ValueError('请先暂停 BMC 资源监控')
                    if engine.active(conn,data['id']) or conn.execute('SELECT 1 FROM monitors WHERE device=? AND enabled=1',(data['id'],)).fetchone():
                        raise ValueError('请先暂停监控和停止采集任务')
                    conn.execute('DELETE FROM devices WHERE id=?',(data['id'],))
                    event(conn,'移除设备 '+row[0])
                    result={'ok':True}
                else:
                    raise web.HTTPError(404)
            self.finish(result)
        except sqlite3.IntegrityError:
            self.set_status(400)
            self.finish({'error':'IP 地址重复，本次操作未保存'})
        except (ValueError,KeyError,TypeError,IndexError,zipfile.BadZipFile,ZeroDivisionError) as e:
            self.set_status(400)
            self.finish({'error':str(e) if type(e) is ValueError and (action in ('managed','catalog','materials','readiness','records','analysis','gdb','realdebug','realdebugmctp','processes','toolchains') or str(e)[:1] in '请设一字工密地') else '数据格式错误，请检查输入'})

    async def check(self,data):
        if API.busy:
            raise ValueError('设备检查进行中，请稍后重试')
        uid=data.get('id')
        if uid:
            with database() as conn:
                row=conn.execute('SELECT ip,user FROM devices WHERE id=?',(uid,)).fetchone()
            if not row:
                raise ValueError('设备不存在')
            data=dict(row,password=secret(uid))
        if not collector.GATE.acquire(False):
            raise ValueError('设备采集进行中，请稍后再试')
        API.busy=True
        try:
            status,details=await asyncio.get_running_loop().run_in_executor(None,probe,data)
        finally:
            API.busy=False
            collector.GATE.release()
        if uid:
            with database() as conn:
                ts=int(time.time())
                old=conn.execute('SELECT checked,details FROM devices WHERE id=? AND ip=?',(uid,data['ip'])).fetchone()
                if not old:
                    raise ValueError('设备已变更，请刷新列表')
                if old['checked'] and not conn.execute('SELECT 1 FROM resource_samples WHERE device=? LIMIT 1',(uid,)).fetchone():
                    prior=json.loads(old['details'])
                    if 'cpu' in prior and 'free' not in prior:
                        conn.execute('INSERT INTO resource_samples VALUES(?,?,?)',(uid,old['checked'],old['details']))
                conn.execute('UPDATE devices SET status=?,details=?,checked=? WHERE id=?',
                             (status,json.dumps(details),ts,uid))
                if status=='online':
                    if all(k in details for k in ('cpu','total','free')):
                        collector.observe(data['ip'],details)
                    conn.execute('INSERT INTO resource_samples VALUES(?,?,?)',(uid,ts,json.dumps(details)))
                if details.get('mismatch'):
                    hostkeys.warn(conn,engine,data['ip'])
                event(conn,'检查设备 '+data['ip']+' · '+{'online':'在线','offline':'离线','unknown':'未确认'}[status])
        self.finish(dict(status=status,details=details))


def application():
    return web.Application(allocations.handlers(Base,HOME,database)+transfers.handlers(Base,engine)+toolchains.handlers(Base,HOME)+[
        (r'/help(?:/(manual\.pdf|reader\.js|(?:0[1-9]|[1-4][0-9]|5[0-5])\.png))?', HelpPage),
        (r'/(catalog.js|app.js|analysis.js|leakarchive.js|leakwatch.js|workbench.js|processes.js|realdebug.js|toolchains.js|allocations.js|memory.js|phase.js|lucide.min.js|style.css)?',Page),(r'/api/([a-z]+)',API)])


if __name__=='__main__':
    from tornado.ioloop import IOLoop, PeriodicCallback
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(HOME/'server.crt',HOME/'server.key')
    engine.start()
    with database() as db:
        db.execute('''UPDATE resource_watch SET enabled=0 WHERE enabled=1 AND device IN
                      (SELECT device FROM process_watch WHERE enabled=1)''')
    PeriodicCallback(monitor_tick,1000).start()
    PeriodicCallback(leak_watch.tick,1000).start()
    application().listen(PORT,address=HOST,ssl_options=ctx,max_body_size=2*1024*1024)
    IOLoop.current().start()
