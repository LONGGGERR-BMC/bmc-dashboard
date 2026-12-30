"""Explicitly confirmed, fixed-recipe IPMIMain debugging; no browser shell inputs."""
import asyncio
import hashlib
from site_config import check_device
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import time

import toolchains
import realdebug_ipmi as adapter
import memory
import allocations
import collector
import threading
from contextlib import contextmanager



class RemoteFailure(ValueError):
    def __init__(self,reason):
        self.reason=reason
        super().__init__(reason+'。请核对当前状态与审计记录')


def failure_reason(result):
    if result.returncode==255:
        return 'SSH 会话失败或中断'
    messages={b'SOL active':'检测到活动 SOL 会话',b'BMC_CHECK:env':'环境传递自检失败',
              b'BMC_CHECK:decode':'解码自检失败',b'BMC_CHECK:occupied':'监控端口已被占用'}
    missing=set()
    for line in result.stderr.splitlines()+result.stdout.splitlines():
        if line in messages:
            return messages[line]
        match=re.fullmatch(rb'BMC_CHECK:missing:([a-z0-9]{1,16})',line)
        if match and match[1].decode() in adapter.REQUIRED_TOOLS:
            missing.add(match[1].decode())
        if b'Permission denied' in line:
            return '设备拒绝访问'
    if missing:
        return '设备缺少命令 '+'、'.join(name for name in adapter.REQUIRED_TOOLS if name in missing)
    return '远端检查未通过（退出码 %d）'%result.returncode


def verify_stream(stream, expected):
    """Length-framed binary SSH stdout. Never decode or retain file bodies."""
    total=0
    for path,wanted in expected.items():
        header=stream.readline(32)
        match=re.fullmatch(rb'BMC1 ([1-9][0-9]{0,8})\n',header)
        if not match:
            raise ValueError('文件读取失败或长度无效：'+path)
        remaining=int(match[1])
        total+=remaining
        if remaining>16*1024**2 or total>32*1024**2:
            raise ValueError('固件文件超过校验上限')
        digest=hashlib.sha256()
        while remaining:
            chunk=stream.read(min(65536,remaining))
            if not chunk:
                raise ValueError('文件传输不完整：'+path)
            digest.update(chunk)
            remaining-=len(chunk)
        if digest.hexdigest()!=wanted:
            raise ValueError('SHA-256 与构建清单不匹配：'+path)
    if stream.read(1):
        raise ValueError('文件校验流包含多余数据')
    return total


class Remote:
    def __init__(self, home, device, password):
        ip = check_device(device['ip'])
        if not re.fullmatch(r'[a-z_][a-z0-9_-]{0,31}', device['user']) or not password:
            raise ValueError('请检查登记账号及已保存凭据')
        known = home/'known_hosts'
        if not known.is_file() or subprocess.run(['ssh-keygen', '-F', ip, '-f', str(known)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4).returncode:
            raise ValueError('请先核验并登记 SSH 主机密钥')
        self.cmd = ['ssh', '-F', '/dev/null', '-T', '-oStrictHostKeyChecking=yes',
                    '-oUserKnownHostsFile='+str(known), '-oGlobalKnownHostsFile=/dev/null',
                    '-oConnectTimeout=5', '-oServerAliveInterval=5', '-oServerAliveCountMax=2',
                    '-oControlMaster=no', '-oControlPath=none', '-oNumberOfPasswordPrompts=1',
                    '-oPubkeyAuthentication=no', '-oPreferredAuthentications=password,keyboard-interactive',
                    device['user']+'@'+ip, 'sh -s']
        self.env = dict(PATH='/usr/bin:/bin', DISPLAY=':0', SSH_ASKPASS_REQUIRE='force',
                        SSH_ASKPASS=str(Path(__file__).resolve().parent/'askpass'), BMC_SSH_PASSWORD=password)

    def verify_files(self, expected):
        script=getattr(self,'adapter',adapter).read_files(expected)
        with subprocess.Popen(self.cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL,env=self.env,start_new_session=True) as proc:
            timer=threading.Timer(60,proc.kill)
            timer.start()
            try:
                proc.stdin.write(script.encode())
                proc.stdin.close()
                total=verify_stream(proc.stdout,expected)
                if proc.wait()!=0:
                    raise ValueError('SSH 文件读取未正常结束')
                return total
            except OSError:
                raise ValueError('SSH 文件读取中断') from None
            finally:
                timer.cancel()
                if proc.poll() is None:
                    proc.kill()

    def upload_library(self, remote_dir, blob):
        """Binary-only stdin on a separate checked SSH connection; no remote decoder."""
        if not re.fullmatch(r'/tmp/bmc-mleak-[a-f0-9]{24}',remote_dir):
            raise ValueError('会话路径无效')
        if not blob or len(blob)>16*1024**2:
            raise ValueError('库文件大小无效')
        path=remote_dir+'/libmleak.so'
        command='set -eu; export PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin; umask 077; test -d '+remote_dir+'; test ! -L '+remote_dir+'; set -C; cat > '+path
        try:
            result=subprocess.run(self.cmd[:-1]+[command],input=blob,env=self.env,
                                  capture_output=True,start_new_session=True,timeout=80)
        except subprocess.TimeoutExpired:
            raise RemoteFailure('SSH 上传超时，远端结果未确认') from None
        if result.returncode:
            raise RemoteFailure(failure_reason(result))
        if result.stdout:
            raise RemoteFailure('SSH 上传返回异常')

    def run(self, script, timeout=80, limit=2*1024**2):
        try:
            result = subprocess.run(self.cmd, input=script.encode(), env=self.env,
                                    capture_output=True, start_new_session=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise RemoteFailure('SSH 超时，远端结果未确认') from None
        if result.returncode:
            raise RemoteFailure(failure_reason(result))
        if len(result.stdout)>limit:
            raise ValueError('远端返回超限')
        return result.stdout.decode('utf8', 'strict')






def schema(db):
    db.executescript('''CREATE TABLE IF NOT EXISTS realdebug(
        device INTEGER PRIMARY KEY, state TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS realdebug_tickets(
        ticket TEXT PRIMARY KEY, device INTEGER, expires INTEGER, used INTEGER, payload TEXT);
        CREATE TABLE IF NOT EXISTS realdebug_audit(
        id INTEGER PRIMARY KEY, device INTEGER, stamp INTEGER, action TEXT, result TEXT, evidence TEXT);''')


def get_state(db, device):
    row = db.execute('SELECT state FROM realdebug WHERE device=?',(device,)).fetchone()
    return json.loads(row[0]) if row else {'phase':'normal'}


def save(db, device, value):
    db.execute('INSERT INTO realdebug VALUES(?,?) ON CONFLICT(device) DO UPDATE SET state=excluded.state',
               (device,json.dumps(value)))


def evidence(home, value):
    folder=home/'real-debug'
    folder.mkdir(mode=0o700,exist_ok=True)
    path=folder/(str(time.time_ns())+'-'+secrets.token_hex(4)+'.json')
    with path.open('x') as stream:
        json.dump(value,stream,ensure_ascii=False,indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    return str(path)








def pid_of(snapshot):
    targets=(snapshot or {}).get('target',[])
    return int(targets[0][0]) if targets else None


def read_stats(remote, service=adapter):
    raw=remote.run(service.COMMON+"curl --noproxy '*' -fsS --max-time 5 --max-filesize 1048576 http://127.0.0.1:"+str(service.PORT)+"/api/stats\n")
    try:
        data=json.loads(raw)
        return dict(proc=data['proc'],**{k:memory.number(data[k]) for k in
                    ('pid','live_bytes','live_blocks','vm_rss_kb')})
    except (KeyError,TypeError,ValueError):
        raise ValueError('mleak 统计格式无效') from None


def audit_event(home,row):
    item=dict(row)
    path=Path(item.pop('evidence') or '.')
    try:
        if path.parent!=home/'real-debug' or path.is_symlink() or path.stat().st_size>1024**2:
            raise ValueError()
        d=json.loads(path.read_text())
        before=d.get('ticket',{}).get('before',d.get('before'))
        after=d.get('after')
        note=d.get('state',{}).get('note') or d.get('note','')
        if d.get('error')=='启动后映射或身份核验失败' and after and before:
            if after.get('boot')!=before.get('boot'):
                note='设备启动标识变化'
            elif len(after.get('target',[]))!=1:
                note='未找到唯一目标进程'
            else:
                note='当时记录的库路径与进程映射不一致，请查看后续只读核验结果'
        item.update(note=note,before_pid=pid_of(before),after_pid=pid_of(after))
    except (OSError,ValueError,TypeError,IndexError,KeyError,AttributeError):
        item.update(note='本地证据暂不可读',before_pid=None,after_pid=None)
    return item


class ServiceConnection:
    """Map fixed session tables; device credentials and inventory stay shared."""
    def __init__(self,connection):
        self.connection=connection
    @staticmethod
    def sql(query):
        return re.sub(r'\brealdebug(_tickets|_audit)?\b',lambda m:'realdebug_mctp'+(m[1] or ''),query)
    def execute(self,query,args=()):
        return self.connection.execute(self.sql(query),args)
    def executescript(self,query):
        return self.connection.executescript(self.sql(query))


_device_locks={}
_device_busy=set()
_device_live_due={}
_device_storage_faults={}
_device_build_refs={}
_device_lock_guard=threading.Lock()


class Manager:
    def __init__(self,home,database,secret,remote_factory=Remote,adapter_module=adapter,namespace=''):
        if namespace not in ('','mctp') or (namespace=='mctp')!=(adapter_module.ID=='ami-mctpmain-v1'):
            raise ValueError('调试服务配置不一致')
        self.adapter=adapter_module
        if namespace:
            original_database=database
            @contextmanager
            def database():
                with original_database() as db:
                    yield ServiceConnection(db)
        self.home,self.database,self.secret,self.remote_factory=home,database,secret,remote_factory
        self.busy=_device_busy
        self.live_due=_device_live_due.setdefault(str(Path(home).resolve()),{})
        self.monitor_cache={}
        self.live_lock=_device_lock_guard
        self.operation_locks=_device_locks
        self.build_refs=_device_build_refs.setdefault(str(Path(home).resolve()),{})
        self.storage_faults=_device_storage_faults.setdefault(str(Path(home).resolve()),set())
        with database() as db:
            schema(db)
            # A server crash never authorizes re-execution of an ambiguous restart.
            for row in db.execute('SELECT device,state FROM realdebug').fetchall():
                value=json.loads(row[1])
                if value['phase']=='running':
                    value['phase']='unknown'
                    save(db,row[0],value)

    def remote(self,uid,device=None):
        remote=self.remote_factory(self.home,device or self.device(uid),self.secret(uid))
        remote.adapter=self.adapter
        return remote

    def device(self,uid):
        with self.database() as db:
            row=db.execute('SELECT * FROM devices WHERE id=?',(uid,)).fetchone()
        if not row:
            raise ValueError('请选择已登记设备')
        return dict(row)

    def perform(self,data):
        op=data.get('op')
        uid=data.get('device')
        if op=='confirm' and isinstance(data.get('ticket'),str):
            with self.database() as db:
                row=db.execute('SELECT device,payload FROM realdebug_tickets WHERE ticket=?',(data['ticket'],)).fetchone()
            uid=row[0] if row else None
        if op not in ('detach','prepare','confirm','live','recheck','monitor','capture') or type(uid)!=int:
            return self._perform(data)
        with self.live_lock:
            lock=self.operation_locks.setdefault(uid,threading.Lock())
        if not lock.acquire(blocking=False):
            raise ValueError('同一设备正在预检、采集或操作，请稍后重试')
        if not collector.GATE.acquire(False):
            lock.release()
            raise ValueError('设备采集通道忙，请稍后重试')
        try:
            if op in ('monitor','live','capture'):
                with self.database() as db:
                    if db.execute("SELECT 1 FROM sqlite_master WHERE name='process_guard'").fetchone():
                        device=db.execute('SELECT ip FROM devices WHERE id=?',(uid,)).fetchone()
                        if device:
                            try:
                                collector.check_protection(db,device[0])
                            except collector.Deferred as exc:
                                raise ValueError('设备保护中 · '+str(exc)) from None
            if uid in self.storage_faults:
                raise ValueError('本地持久化异常，请修复存储并重启管理服务后核对恢复状态')
            # Pin only the selected local artifact, including the gap between
            # ticket consumption and persistence of the running state.
            if op in ('prepare','confirm'):
                if op=='confirm':
                    tag=json.loads(row[1]).get('build')
                elif data.get('action')=='enable':
                    tag=data.get('build')
                else:
                    with self.database() as db:
                        tag=get_state(db,uid).get('build')
                with self.live_lock:
                    self.build_refs[uid]=tag if isinstance(tag,str) and tag else None
            return self._perform(data)
        finally:
            if op in ('prepare','confirm'):
                with self.live_lock:
                    self.build_refs.pop(uid,None)
            collector.GATE.release()
            lock.release()

    def association(self,uid,raw):
        key=json.dumps([self.adapter.ID,uid,raw],ensure_ascii=False)
        return hashlib.sha256(key.encode()).hexdigest()

    def detach(self,data):
        """Archive only the selected local association, without opening a transport."""
        uid=data['device']
        if type(uid)!=int or not 0<uid<2**63 or data['confirm'] is not True:
            raise ValueError('请确认解除调试关联')
        with self.database() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT ip FROM devices WHERE id=?',(uid,)).fetchone()
            saved=db.execute('SELECT state FROM realdebug WHERE device=?',(uid,)).fetchone()
            if (not row or row[0]!=data['ip'] or not saved or
                    self.association(uid,saved[0])!=data['association']):
                raise ValueError('设备或调试会话已变化，请刷新后核对')
            previous=json.loads(saved[0])
            if uid in self.busy or previous['phase'] not in ('debug','unknown'):
                raise ValueError('操作进行中或已无可解除的关联')
            now=int(time.time())
            note='仅解除平台关联，设备端状态未确认。原会话已归档。'
            path=evidence(self.home,dict(device=uid,ip=row[0],adapter=self.adapter.ID,
                                         previous=previous,stamp=now,note=note))
            db.execute('UPDATE realdebug_tickets SET used=1 WHERE device=? AND used=0',(uid,))
            save(db,uid,dict(phase='normal',detached=True,note=note,last_action='detach'))
            db.execute('INSERT INTO realdebug_audit(device,stamp,action,result,evidence) VALUES(?,?,?,?,?)',
                       (uid,now,'detach','detached',path))
        self.monitor_cache.pop(uid,None)
        return dict(detached=True)

    def _perform(self,data):
        op=data.get('op')
        full=op=='capture' and data.get('full') is True
        session=None
        if full and 'session_ms' in data:
            session=memory.number(data['session_ms'])
            data={k:v for k,v in data.items() if k!='session_ms'}
        if op=='capture' and type(data.get('full')) is bool:
            data={k:v for k,v in data.items() if k!='full'}
        keys={'detach':{'op','device','ip','association','confirm'},'monitor':{'op','device'},'capture':{'op','device','pid'},'recheck':{'op','device'},'live':{'op','device'},'state':{'op'},'prepare':{'op','device','action','build','adapter'},
              'confirm':{'op','ticket','confirm'},'cancel':{'op','ticket'}}
        if op not in keys or set(data)!=keys[op]:
            raise ValueError('请检查固定操作参数')
        if op=='detach':
            return self.detach(data)
        if op in ('monitor','capture'):
            uid=data['device']
            if type(uid)!=int:
                raise ValueError('请选择设备')
            if op=='monitor':
                return self.monitor(uid)
            with self.database() as db:
                current=get_state(db,uid).get('current')
            if type(data['pid'])!=int or data['pid']!=pid_of(current):
                raise ValueError('目标进程已变化，请刷新统计')
            if session is not None:
                return {'id':self.live(uid,full=True,session=session)['allocation_id']}
            return {'id':self.live(uid,full=True)['allocation_id'] if full else self.live(uid)['allocation_id']}
        if op=='recheck':
            uid=data['device']
            if type(uid)!=int: raise ValueError('请选择设备')
            return self.recheck(uid)
        if op=='live':
            return self.live(data['device'])
        if op=='state':
            with self.database() as db:
                return dict(states=[dict(device=r[0],association=self.association(r[0],r[1]),**json.loads(r[1])) for r in db.execute('SELECT * FROM realdebug')],
                            events=[audit_event(self.home,r) for r in db.execute('SELECT * FROM realdebug_audit ORDER BY id DESC LIMIT 50')],impact=self.adapter.IMPACT)
        if op in ('confirm','cancel'):
            if not isinstance(data['ticket'],str):
                raise ValueError('确认票据无效')
            with self.database() as db:
                db.execute('BEGIN IMMEDIATE')
                row=db.execute('SELECT * FROM realdebug_tickets WHERE ticket=?',(data['ticket'],)).fetchone()
                if not row or row['used'] or int(time.time())>=row['expires']:
                    raise ValueError('确认已使用或过期，请重新预检')
                ticket=json.loads(row['payload'])
                if op=='confirm' and data['confirm']!=ticket['phrase']:
                    raise ValueError('请输入“确认”')
                db.execute('UPDATE realdebug_tickets SET used=1 WHERE ticket=?',(data['ticket'],))
            if op=='cancel':
                return {'cancelled':True}
            return self.execute(ticket)
        if data['adapter']!=self.adapter.ID:
            raise ValueError('尚未实现此设备服务适配器')
        uid,action=data['device'],data['action']
        if type(uid)!=int or action not in self.adapter.ACTIONS:
            raise ValueError('请选择已登记设备及固定操作')
        device=self.device(uid)
        with self.database() as db:
            state=get_state(db,uid)
        if state['phase']=='running' or uid in self.busy:
            raise ValueError('设备操作正在执行')
        if action=='enable' and state['phase']!='normal':
            raise ValueError('先恢复原始配置')
        if action in ('restart','restore') and not state.get('original'):
            raise ValueError('没有已保存的调试会话，请先启用')
        if state['phase']=='unknown' and action!='restore':
            raise ValueError('上次操作结果未知，仅允许预检恢复')
        build=data['build'] if action=='enable' else state['build']
        if action=='restore':
            record=dict(manifest=state['reference'],hashes=state['hashes'])
        else:
            folder,record=toolchains.lookup(self.home,build)
        remote=self.remote(uid,device)
        stage='固件兼容性'
        try:
            self.adapter.compatible(remote,record)
            stage='工具与端口'
            self.adapter.preflight(remote,action)
            stage='进程状态'
            snap=self.adapter.snapshot(remote)
            self.adapter.check_profile(snap,state,action)
        except ValueError as exc:
            reason=exc.reason if isinstance(exc,RemoteFailure) else str(exc)
            if isinstance(exc,UnicodeError):
                reason='设备响应编码异常'
            raise ValueError('预检未通过 · '+stage+' · '+reason+'。本次未执行重启') from None
        if state.get('original') and snap['boot']!=state['original']['boot']:
            raise ValueError('设备已重启，旧调试会话不可自动恢复，请人工核对')
        token=secrets.token_hex(24)
        ticket=dict(adapter=self.adapter.ID,device=uid,ip=device['ip'],user=device['user'],action=action,build=build,
                    before=snap,state=state,reference=record['manifest'],hashes=record['hashes'],expires=int(time.time())+90,
                    remote=state.get('remote','/tmp/bmc-mleak-'+secrets.token_hex(12)),
                    phrase='确认',impact=self.adapter.IMPACT)
        with self.database() as db:
            db.execute('INSERT INTO realdebug_tickets VALUES(?,?,?,0,?)',
                       (token,uid,ticket['expires'],json.dumps(ticket)))
        return dict(ticket=token,**ticket)

    def execute(self,ticket):
        uid=ticket['device']
        device=self.device(uid)
        if (device['ip'],device['user'])!=(ticket['ip'],ticket['user']):
            raise ValueError('设备登记已变更，请重新预检')
        with self.database() as db:
            db.execute('BEGIN IMMEDIATE')
            registered=db.execute('SELECT ip,user FROM devices WHERE id=?',(uid,)).fetchone()
            if not registered or (registered['ip'],registered['user'])!=(ticket['ip'],ticket['user']):
                raise ValueError('设备登记已变化，未执行操作')
            state=get_state(db,uid)
            if state!=ticket['state']:
                raise ValueError('状态已变化，请重新预检')
            work=dict(state,adapter=self.adapter.ID,phase='running',build=ticket['build'],remote=ticket['remote'],
                      original=state.get('original',ticket['before']),last_action=ticket['action'],
                      reference=ticket['reference'],hashes=ticket['hashes'])
            save(db,uid,work)
        self.busy.add(uid)
        result='not_started'
        signal_attempted=False
        detail=dict(ticket=ticket,started=int(time.time()))
        try:
            if ticket['action']=='restore':
                record=dict(manifest=state['reference'],hashes=state['hashes'])
            else:
                folder,record=toolchains.lookup(self.home,ticket['build'])
            if record['hashes']!=ticket['hashes']:
                raise ValueError('构建产物已变化')
            remote=self.remote(uid,device)
            self.adapter.compatible(remote,record)
            before=self.adapter.snapshot(remote)
            if not self.adapter.same_identity(before,ticket['before']):
                raise ValueError('进程身份或配置已变化，未执行重启')
            path=ticket['remote']
            if ticket['action']=='enable':
                blob=(folder/'libmleak.so').read_bytes()
                if hashlib.sha256(blob).hexdigest()!=record['hashes']['libmleak.so']:
                    raise ValueError('产物在传输前发生变化')
                remote.run(self.adapter.COMMON+'umask 077\nmkdir '+path+'\ncat /proc/'+before['target'][0][0]+'/environ > '+path+'/original.environ\n')
                remote.upload_library(path,blob)
            guards=self.adapter.verify_session_files(remote,work,ticket['action'],before)
            with self.database() as db:
                save(db,uid,work)
            # Durable intent precedes any process signal. No automatic rollback signal.
            detail['intent']=evidence(self.home,dict(ticket=ticket,before=before))
            if int(time.time())>=ticket['expires']:
                raise ValueError('预检或上传期间确认已过期，未执行重启')
            signal_attempted=True
            result='unknown'
            remote.run(self.adapter.transition_script(before,ticket['action'],path,guards,work['original']['cwd']))
            after=self.adapter.snapshot(remote)
            detail['after']=after
            expected='' if ticket['action']=='restore' else path+'/libmleak.so'
            if after['boot']!=before['boot'] or len(after['target'])!=1 or after['mleak']!=[expected]:
                raise ValueError('启动后映射或身份核验失败')
            if before['target']==after['target']:
                raise ValueError('目标进程身份没有改变')
            if ticket['action']=='restore' and any(after.get(k)!=work['original'].get(k) for k in ('cwd','args','preload')):
                raise ValueError('恢复后的工作目录、环境或启动参数与原始快照不一致')
            if ticket['action']=='restore':
                remote.run(self.adapter.COMMON+guards+'same_environment '+path+'/original.environ /proc/'+after['target'][0][0]+'/environ\n')
            result='normal' if ticket['action']=='restore' else 'debug'
            work=dict(phase='normal') if result=='normal' else dict(work,phase='debug',current=after)
            work['business_health']='unknown'
            work['other_process_changes']=sorted(set(before['other'])^set(after['other']))
            work['note']='进程及映射核验完成；目标服务与依赖业务功能待人工验证'
        except Exception as exc:
            work=dict(work,phase='unknown') if signal_attempted else dict(state)
            detail['error']=str(exc) if isinstance(exc,ValueError) else '操作未完成，请检查本机与设备证据'
            work['note']=detail['error']
        finally:
            detail['result']=result
            detail['state']=work
            saved=''
            try:
                try:
                    saved=evidence(self.home,detail)
                    work['evidence']=saved
                except Exception:
                    work['evidence_error']='本地证据写入失败；恢复状态仍保存到数据库，请检查磁盘'
                    work['note']=work['evidence_error']
                try:
                    with self.database() as db:
                        save(db,uid,work)
                        db.execute('INSERT INTO realdebug_audit(device,stamp,action,result,evidence) VALUES(?,?,?,?,?)',
                                   (uid,int(time.time()),ticket['action'],result,saved))
                except Exception:
                    self.storage_faults.add(uid)
                    work['persistence_error']='数据库写入失败，设备后续操作已阻止；修复存储后重启管理服务核对持久恢复状态'
                    work['note']=work['persistence_error']
            finally:
                self.busy.discard(uid)
        return dict(state=work,impact=self.adapter.IMPACT)

    def recheck(self,uid):
        device=self.device(uid)
        with self.database() as db:
            state=get_state(db,uid)
        if state['phase']=='running':
            raise ValueError('操作进行中，请稍后核验')
        remote=self.remote(uid,device)
        before=self.adapter.snapshot(remote,observe=True)
        pid=pid_of(before)
        stats=None
        managed=False
        phase=state['phase']
        note='尚未检测到 mleak' if pid else self.adapter.NAME+' 未运行'
        if pid and before['mleak']!=['']:
            stats=read_stats(remote,self.adapter)
            if stats['proc']!=self.adapter.NAME or stats['pid']!=pid:
                raise ValueError('统计接口与目标进程不一致，未更新会话')
            note='检测到运行中的 mleak，未关联本平台会话'
        if state.get('original'):
            origin=state['original']
            lib=state['remote']+'/libmleak.so'
            if (not stats or before['boot']!=origin['boot'] or before['target']==origin['target']
                    or before.get('args')!=origin.get('args') or before.get('cwd')!=origin.get('cwd')
                    or before['mleak']!=[lib] or before['preload']!=['LD_PRELOAD='+lib]):
                raise ValueError('进程或库与已保存会话不一致，未更新会话')
            self.adapter.check_profile(before,state,'restart')
            self.adapter.verify_session_files(remote,state,'restart',before)
            managed=True
            phase='debug'
            note='进程、运行库和统计接口一致，业务健康待验证'
        after=self.adapter.snapshot(remote,observe=True) if stats else before
        if not self.adapter.same_identity(before,after):
            raise ValueError('核验期间进程发生变化，请重新核验')
        now=int(time.time())
        if managed and (state['phase']!='debug' or not self.adapter.same_identity(state.get('current',{}),after)):
            updated=dict(state,phase='debug',current=after,note=note,business_health='unknown')
            with self.database() as db:
                db.execute('BEGIN IMMEDIATE')
                row=db.execute('SELECT ip,user FROM devices WHERE id=?',(uid,)).fetchone()
                if not row or tuple(row)!=(device['ip'],device['user']) or get_state(db,uid)!=state:
                    raise ValueError('核验期间设备登记或会话发生变化')
                saved=evidence(self.home,dict(device=uid,before=before,after=after,note=note,stamp=now))
                save(db,uid,updated)
                db.execute('INSERT INTO realdebug_audit(device,stamp,action,result,evidence) VALUES(?,?,?,?,?)',
                           (uid,now,'recheck',phase,saved))
        return dict(phase=phase,pid=pid,stats=stats,note=note,checked=now,managed=managed)

    def monitor(self,uid):
        """Sample an already verified session. Never collect allocations on a timer."""
        with self.database() as db:
            state=get_state(db,uid)
        if state['phase']!='debug' or not state.get('current'):
            raise ValueError('调试会话已结束或未核验，请前往实机调试重新核验')
        current=state['current']
        pid=pid_of(current)
        start=current['target'][0][1]
        boot=current['boot']
        if not re.fullmatch('[0-9]+',start) or not re.fullmatch('[a-f0-9-]{36}',boot):
            raise ValueError('进程标识无效，请重新核验')
        key=(boot,pid,start,state.get('remote'))
        old=self.monitor_cache.get(uid,{})
        if old.get('key')!=key:
            old={}
        now=time.monotonic()
        if now<old.get('due',0):
            if 'error' in old:
                raise ValueError(old['error'])
            return old['result']
        guard=('test "$(cat /proc/sys/kernel/random/boot_id)" = '+boot+'\n'
               'test "$(identity '+str(pid)+')" = '+start+'\n'
               'test "$(readlink /proc/'+str(pid)+'/exe)" = '+self.adapter.EXE+'\n')
        def fetch(route):
            raw=remote.run(self.adapter.COMMON+guard+
                ("curl --noproxy '*' -fsS --max-time 5 --max-filesize 1048576 http://127.0.0.1:{PORT}/api/".format(PORT=self.adapter.PORT))+route+'\n'+guard)
            if len(raw.encode())>1048576:
                raise ValueError()
            return json.loads(raw)
        try:
            remote=self.remote(uid)
            raw=fetch('stats')
            if not isinstance(raw,dict) or raw.get('proc')!=self.adapter.NAME or raw.get('pid')!=pid:
                raise ValueError()
            stats=dict(proc=self.adapter.NAME,session_ms=memory.number(raw.get('session_ms',0)),
                       full_limit=memory.number(raw.get('full_limit',0)),**{k:memory.number(raw[k]) for k in
                       ('pid','live_bytes','live_blocks','vm_rss_kb','vm_size_kb','untracked')})
            if now>=old.get('next_history',0):
                result=memory.history(fetch('history'))
                result['sampled']=int(time.time())
                next_history=time.monotonic()+60
            else:
                result=dict(old['result'])
                next_history=old['next_history']
        except (ValueError,KeyError,TypeError,OSError,subprocess.TimeoutExpired,IndexError,RecursionError):
            msg='SSH 读取失败或进程已变化，请到实机调试重新核验。60 秒内不重复访问设备。'
            self.monitor_cache[uid]=dict(key=key,error=msg,due=time.monotonic()+60)
            raise ValueError(msg) from None
        result.update(stats=stats,checked=int(time.time()))
        self.monitor_cache[uid]=dict(key=key,result=result,due=time.monotonic()+15,next_history=next_history)
        return result

    def live(self, uid, full=False, session=None):
        if type(uid)!=int:
            raise ValueError('请选择设备')
        with self.live_lock:
            if time.monotonic()<self.live_due.get(uid,0):
                raise ValueError('同一设备明细读取间隔至少 60 秒')
            self.live_due[uid]=time.monotonic()+60
        with self.database() as db:
            state=get_state(db,uid)
        if state['phase']!='debug':
            raise ValueError('设备不处于已核验的调试状态')
        remote=self.remote(uid)
        before=self.adapter.snapshot(remote,observe=True)
        if not self.adapter.same_identity(before,state['current']):
            raise ValueError('服务身份发生变化，请重新核验')
        # Only fixed loopback routes; the browser cannot supply an URL or command.
        data={}
        for name in ('stats','history','blocks'):
            large=full and name=='blocks'
            command=self.adapter.COMMON+('curl --noproxy \'*\' --fail --silent --show-error --max-time 5 --max-filesize 1048576 http://127.0.0.1:{PORT}/api/'.format(PORT=self.adapter.PORT))
            if large:
                allocations.check_capability(data['stats'])
                if session is not None and (session!=data['stats']['session_ms'] or data['stats'].get('untracked')!=0):
                    raise ValueError('设备会话变化或存在未跟踪分配')
                command=command.replace('--max-time 5 --max-filesize 1048576','--max-time 65 --max-filesize 50331648')
                raw=remote.run(command+'blocks-full\n',timeout=70,limit=allocations.MAX_BYTES)
            else:
                raw=remote.run(command+name+'\n')
                if len(raw.encode())>1024**2:
                    raise ValueError('mleak 响应超过 1 MiB')
            data[name]=json.loads(raw)
        after=self.adapter.snapshot(remote,observe=True)
        if (not self.adapter.same_identity(before,after) or data['stats'].get('pid')!=int(before['target'][0][0])
                or data['stats'].get('proc')!=self.adapter.NAME):
            raise ValueError('采样期间进程变化，未归档')
        history=memory.history(data['history'])
        blocks=allocations.checked(data['blocks'],full)
        stats=data['stats']
        data['stats']=dict(session_ms=memory.number(stats.get('session_ms',0)),proc=str(stats.get('proc',''))[:100],**{k:memory.number(stats[k]) for k in ('pid','live_bytes','live_blocks','vm_rss_kb','vm_size_kb','untracked')})
        data['evidence']=evidence(self.home,dict(device=uid,snapshot=before,data=data))
        # Reuse existing local archive schemas so these samples appear in the
        # history and allocation-analysis pages, with source and PID retained.
        asyncio.run(allocations.handle({'op':'list'},self.home,self.database))
        name='实机设备 '+str(uid)+' · '+self.adapter.NAME+' · PID '+str(data['stats']['pid'])
        stats=dict(data['stats'],source='device:'+str(uid)+' via SSH loopback')
        with self.database() as db:
            cursor=db.execute('INSERT INTO allocation_snapshots(digest,name,stamp,body,stats) VALUES(NULL,?,?,?,?)',
                              (name,int(time.time()),json.dumps(data['blocks']),json.dumps(stats)))
            allocation_id=cursor.lastrowid
        history_id=None
        if history['recent'] or history['long']:
            raw=dict(data['history'],device=uid,pid=data['stats']['pid'])
            history_id=asyncio.run(memory.handle(dict(op='import',name=name,text=json.dumps(raw)),self.home,self.database))['id']
        return dict(stats=data['stats'],history=history,blocks=blocks,evidence=data['evidence'],
                    allocation_id=allocation_id,history_id=history_id)

    async def handle(self,data):
        return await asyncio.get_running_loop().run_in_executor(None,self.perform,data)
