"""Read the registered device's SSH public key without authenticating."""
import asyncio
import base64
import fcntl
import hashlib
import os
import secrets
import subprocess
import threading
import time
from cryptography.hazmat.primitives.serialization import load_ssh_public_key

gate = threading.Lock()
pending = {}
algorithms = ('ssh-ed25519','ecdsa-sha2-nistp256','ecdsa-sha2-nistp384','ecdsa-sha2-nistp521','ssh-rsa')


def fingerprint(key):
    load_ssh_public_key(key.encode('ascii'))
    digest = hashlib.sha256(base64.b64decode(key.split()[1],validate=True)).digest()
    return 'SHA256:'+base64.b64encode(digest).decode().rstrip('=')


def fetch_key(ip):
    result = subprocess.run(['ssh-keyscan','-4','-T','4','-t','ed25519,ecdsa,rsa',ip],
                            capture_output=True,timeout=8,check=True)
    found = {}
    for line in result.stdout.decode('ascii').splitlines():
        if not line or line.startswith('#'):
            continue
        host,kind,blob = line.split()
        if host!=ip or kind not in algorithms or kind in found:
            raise ValueError
        found[kind]=kind+' '+blob
        fingerprint(found[kind])
    if not found:
        raise ValueError
    return [found[k] for k in algorithms if k in found]


def saved_keys(path,ip):
    if path.is_symlink():
        raise ValueError
    if not path.exists():
        return []
    result=subprocess.run(['ssh-keygen','-F',ip,'-f',str(path)],capture_output=True,timeout=3)
    if result.returncode==1 and not result.stderr and not result.stdout:
        return []
    result.check_returncode()
    keys=[]
    for line in result.stdout.decode().splitlines():
        if line.startswith('#'):
            continue
        host,kind,blob,*_=line.split()
        if host.startswith('@') or kind not in algorithms:
            raise ValueError
        keys.append(kind+' '+blob)
    if not keys:
        raise ValueError
    return keys


def append(path,ip,key):
    with os.fdopen(os.open(path,os.O_RDWR|os.O_CREAT|os.O_APPEND|os.O_NOFOLLOW,0o600),'a+b') as f:
        fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if saved_keys(path,ip):
            raise ValueError
        f.seek(0,2)
        prefix=b''
        if f.tell():
            f.seek(-1,2)
            if f.read(1)!=b'\n':
                prefix=b'\n'
        f.write(prefix+(ip+' '+key+'\n').encode('ascii'))
        f.flush()
        os.fsync(f.fileno())


def warn(db,engine,ip):
    message=ip+' · SSH 主机密钥不匹配，请独立核实，原信任记录已保留'
    if not db.execute('SELECT 1 FROM alerts WHERE message=? AND acknowledged=0',(message,)).fetchone():
        engine.alert(db,message)


def inspect_device(data,home,database,endpoint,engine):
    uid=data.get('id')
    trust=data.get('op')=='trust'
    if type(uid)!=int or not ((trust and set(data)=={'op','id','ticket','fingerprint'}) or
            (data.get('op')=='inspect' and set(data)=={'op','id'})):
        raise ValueError('请选择已登记设备')
    with database() as db:
        row=db.execute('SELECT ip,user FROM devices WHERE id=?',(uid,)).fetchone()
        if not row:
            raise ValueError('设备不存在')
        ip,_=endpoint(dict(row))
    ticket=pending.pop(uid,None)
    if trust and (not ticket or ticket[:2]!=(ip,data['ticket']) or ticket[2]<time.monotonic()
                  or data['fingerprint']!=fingerprint(ticket[3])):
        raise ValueError('请重新获取并核对完整指纹，确认已过期或不匹配')
    path=home/'known_hosts'
    try:
        keys=fetch_key(ip)
    except Exception:
        raise ValueError('请检查设备 SSH 端口 22 及公钥格式，未取得有效指纹') from None
    with database() as db:
        db.execute('BEGIN IMMEDIATE')
        if not db.execute('SELECT 1 FROM devices WHERE id=? AND ip=?',(uid,ip)).fetchone():
            raise ValueError('设备记录已变化，请重新获取')
        try:
            saved=saved_keys(path,ip)
            previous=[fingerprint(k) for k in saved]
        except Exception:
            raise ValueError('请管理员检查 known_hosts 文件格式和权限') from None
        key=keys[0]
        result=dict(ip=ip,algorithm=key.split()[0],fingerprint=fingerprint(key),previous=previous)
        if (saved and not all(k in keys for k in saved)) or (trust and key!=ticket[3]):
            warn(db,engine,ip)
            if trust and not saved:
                result['previous']=[fingerprint(ticket[3])]
            return dict(result,status='changed')
        if saved:
            return dict(result,status='trusted',algorithm=saved[0].split()[0],fingerprint=previous[0])
        if trust:
            try:
                append(path,ip,key)
            except Exception:
                raise ValueError('请重新获取并检查服务器信任文件，保存未确认') from None
            engine.event(db,ip+' · 已人工确认 SSH 主机密钥 '+result['fingerprint'])
            return dict(result,status='trusted')
        token=secrets.token_hex(24)
        pending[uid]=(ip,token,time.monotonic()+300,key)
        return dict(result,status='new',ticket=token)


def guarded(*args):
    if not gate.acquire(False):
        raise ValueError('请等待当前指纹检查完成')
    try:
        return inspect_device(*args)
    finally:
        gate.release()


async def handle(*args):
    return await asyncio.get_running_loop().run_in_executor(None,guarded,*args)
