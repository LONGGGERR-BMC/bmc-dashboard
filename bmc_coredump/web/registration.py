"""Register existing init scripts as bounded service profiles."""
import hashlib
import hmac
import json
import re
import shlex
import secrets
import subprocess
import time
import threading

AUTO_LOCK = threading.Lock()
from pathlib import Path
import collector
import managed


def path(value):
    if not isinstance(value,str) or not re.fullmatch(r'/[A-Za-z0-9_./+-]{1,220}',value) or '..' in value.split('/'):
        raise ValueError('请输入有效的设备绝对路径')
    return value


def debug_script(original,exe,root,ip,port):
    if any(v in original for v in ('LD_PRELOAD','MLEAK_')):
        raise ValueError('原脚本已有调试环境，请先恢复原配置')
    hits=0
    lines=[]
    previous=''
    for line in original.splitlines(True):
        command=line.strip()
        relative='./'+Path(exe).name
        if command==relative or command.startswith(relative+' ') or command.startswith(relative+'&'):
            if previous!='cd '+str(Path(exe).parent):
                raise ValueError('相对启动命令前没有可确认的工作目录')
            command=exe+command[len(relative):]
        if command==exe or command.startswith(exe+' ') or command.startswith(exe+'&'):
            tail=command[len(exe):]
            if not re.fullmatch(r'[A-Za-z0-9_ ./=:+-]*&?',tail):
                raise ValueError('启动命令含动态表达式，请提供可核验的直接启动入口')
            prefix=(f'MLEAK_WEB=1 MLEAK_WEB_ADDR={ip} MLEAK_WEB_PORT={port} '
                    f'MLEAK_QUIET=1 MLEAK_WEB_SAMPLE_INTERVAL_SEC=30 '
                    f'MLEAK_HISTORY_FILE={root}/history.json LD_PRELOAD={root}/libmleak.so ')
            line=line[:len(line)-len(line.lstrip())]+prefix+command+('\n' if line.endswith('\n') else '')
            hits+=1
        lines.append(line)
        if line.strip() and not line.lstrip().startswith('#'):
            previous=command
    if not hits:
        raise ValueError('未找到程序的直接启动命令，当前登记仅支持直接启动的 init.d 脚本')
    return ''.join(lines)


class FileScope:
    def __init__(self,paths):
        self.paths=set(paths)

    def read_files(self,expected):
        if not expected or not set(expected)<=self.paths:
            raise ValueError('校验文件超出本次登记范围')
        lines=['set -eu']
        for name in expected:
            q=shlex.quote(name)
            lines.append(f'test -f {q}; test ! -L {q}')
            lines.append(f'n=$(wc -c < {q}); printf "BMC1 %s\\n" "$n"; cat {q}')
        return '\n'.join(lines)+'\n'


def read_binary(remote,filename):
    proc=subprocess.run(remote.cmd,input=('cat '+shlex.quote(filename)+'\n').encode(),
                        env=remote.env,capture_output=True,timeout=10)
    if proc.returncode or not 52<=len(proc.stdout)<=16*1024**2:
        raise ValueError('无法读取程序或动态库')
    return proc.stdout


def register(manager,data):
    expected={'op','device','ip','pid','start','name','key','script','exe','library','port'}
    if set(data)!=expected or data['op']!='register':
        raise ValueError('登记字段不完整')
    key=managed.operator_key(manager.home)
    if not key or not isinstance(data['key'],str) or not data['key'].isascii() or not hmac.compare_digest(key,data['key']):
        raise ValueError('管理密钥不正确')
    name=data['name']
    if not isinstance(name,str) or not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,14}',name):
        raise ValueError('请选择名称完整且不超过 15 字符的进程')
    for k in ('device','pid','start'):
        if type(data[k])!=int or not 0<data[k]<2**63:raise ValueError('实例标识无效')
    script,exe,lib=(path(data[k]) for k in ('script','exe','library'))
    if not script.startswith('/etc/init.d/'):
        raise ValueError('当前支持设备 /etc/init.d 下的原始启动入口')
    port=data['port']
    from site_config import SITE
    if type(port)!=int or port not in SITE['mleak_ports']:raise ValueError('请选择允许的端口')
    root='/var/bmc-services/'+name
    pending=root+'.pending-'+secrets.token_hex(6)
    if not collector.GATE.acquire(False):raise ValueError('采集通道忙')
    try:
        dev=manager.device(data['device'])
        if dev['ip']!=data['ip']:raise ValueError('设备地址已变化')
        with manager.database() as db:collector.check_protection(db,dev['ip'])
        remote=manager.remote_factory(manager.home,dev,manager.secret(data['device']))
        guard=f"""set -eu
test "$(cat /proc/{data['pid']}/comm)" = {shlex.quote(name)}
test "$(awk '{{print $22}}' /proc/{data['pid']}/stat)" = {data['start']}
test "$(readlink /proc/{data['pid']}/exe)" = {shlex.quote(exe)}
test ! -e {root}
"""
        remote.run(guard,timeout=8,limit=1024)
        original=remote.run('cat '+shlex.quote(script),timeout=8,limit=32768)
        debug=debug_script(original,exe,root,dev['ip'],port)
        binary=read_binary(remote,exe)
        library=read_binary(remote,lib)
        # ELF class, byte order, machine and ARM floating-point ABI must match.
        if any(b[:4]!=b'\x7fELF' for b in (binary,library)) or binary[4:6]!=library[4:6] or binary[18:20]!=library[18:20]:
            raise ValueError('程序与 mleak ELF 架构不匹配')
        order='little' if binary[5]==1 else 'big'
        if int.from_bytes(binary[18:20],order)==40 and ((int.from_bytes(binary[36:40],order)^int.from_bytes(library[36:40],order))&0x600):
            raise ValueError('程序与动态库浮点 ABI 不匹配')
        remote.run(f'MLEAK_WEB=0 LD_PRELOAD={shlex.quote(lib)} /bin/sh -c '+shlex.quote('grep -q libmleak.so /proc/$$/maps'),timeout=8,limit=1024)
        control=Path(__file__).with_name('registered-control.sh').read_text()
        files={'normal.sh':original,'mleak.sh':debug,'control':control,
               'config':f'NAME={name}\nPORT={port}\n'}
        manager_script=Path(__file__).with_name('service-manager.sh').read_text().replace('/etc/bmc-services/','/var/bmc-services/')
        payload=guard+"""umask 077
if [ ! -e /var/bmc-services ]; then mkdir /var/bmc-services; fi
test -d /var/bmc-services
test ! -L /var/bmc-services
test "$(stat -c %u /var/bmc-services)" = 0
test "$(stat -c %a /var/bmc-services)" = 700
mkdir /var/bmc-services/registration.lock
trap 'rmdir /var/bmc-services/registration.lock' EXIT
"""
        payload+=f"for net in /proc/net/tcp /proc/net/tcp6; do [ -r \"$net\" ] || continue; awk '$4==\"0A\" && $2 ~ /:{port:04X}$/ {{exit 1}}' \"$net\"; done\n"
        payload+=f'mkdir {pending}\n'
        for filename,text in files.items():
            payload+='printf %s '+shlex.quote(text)+' > '+pending+'/'+filename+'\nchmod 700 '+pending+'/'+filename+'\n'
        payload+=f'cp {shlex.quote(lib)} {pending}/libmleak.so\n'
        payload+='if [ ! -e /var/bmc-services/manager ]; then printf %s '+shlex.quote(manager_script)+' > /var/bmc-services/manager; chmod 700 /var/bmc-services/manager; fi\n'
        remote.run(payload,timeout=10,limit=1024)
        remote.adapter=FileScope({pending+'/'+n for n in files}|{pending+'/libmleak.so','/var/bmc-services/manager'})
        remote.verify_files({pending+'/'+n:hashlib.sha256(v.encode()).hexdigest() for n,v in files.items()})
        remote.verify_files({pending+'/libmleak.so':hashlib.sha256(library).hexdigest(),
                             '/var/bmc-services/manager':hashlib.sha256(manager_script.encode()).hexdigest()})
        remote.run(f'set -e; test ! -e {root}; mv {pending} {root}',timeout=8,limit=1024)
        with manager.database() as db:
            db.execute('CREATE TABLE IF NOT EXISTS service_registrations(device INTEGER,name TEXT,stamp INTEGER,body TEXT)')
            db.execute('INSERT INTO service_registrations VALUES(?,?,?,?)',
                       (data['device'],name,int(time.time()),json.dumps(dict(script=script,exe=exe,port=port,root=root))))
        return dict(registered=True,path=root,message='配置已登记，尚未重启服务')
    finally:
        collector.GATE.release()


def compatible(binary, library):
    if any(len(b)<52 or b[:4]!=b'\x7fELF' for b in (binary,library)):
        return False
    if binary[4:6]!=library[4:6] or binary[18:20]!=library[18:20]:return False
    order='little' if binary[5]==1 else 'big'
    return int.from_bytes(binary[18:20],order)!=40 or not ((int.from_bytes(binary[36:40],order)^int.from_bytes(library[36:40],order))&0x600)


def automatic(manager,data):
    if not AUTO_LOCK.acquire(False):raise ValueError("已有服务操作进行中，请等待结果")
    try:return _automatic(manager,data)
    finally:AUTO_LOCK.release()


def _automatic(manager,data):
    """Discover a direct init script and use the existing backed-up service flow."""
    req=dict(data)
    action=req.pop('op')
    if action not in ('autoenable','autorestore'):raise ValueError('无效操作')
    req['op']='status'
    try:
        status=managed.handle(manager,req)
    except ValueError as exc:
        if action!='autoenable' or str(exc) not in (managed.ERRORS['absent'],managed.ERRORS['unregistered']):raise
        status=None
    key=managed.operator_key(manager.home)
    if not key:raise ValueError('服务管理密钥未配置')
    if status and action=='autoenable' and status['mode']=='mleak':return status
    if status and action=='autorestore' and status['mode']=='normal':return status
    if status is None:
        dev=manager.device(req['device'])
        remote=manager.remote_factory(manager.home,dev,manager.secret(req['device']))
        if remote.run('if [ -x /usr/sbin/bmc-service-manager ]; then echo native; fi',timeout=8,limit=64).strip():
            raise ValueError('设备已有固件服务管理器，但未登记该服务，当前无法自动补充其配置')
        exe=path(remote.run('readlink /proc/'+str(req['pid'])+'/exe',timeout=8,limit=512).strip())
        binary=read_binary(remote,exe)
        # Require an ELF interpreter, excluding static executables.
        order='little' if binary[5]==1 else 'big'
        is64=binary[4]==2
        phoff=int.from_bytes(binary[32:40] if is64 else binary[28:32],order)
        size=int.from_bytes(binary[54:56] if is64 else binary[42:44],order)
        count=int.from_bytes(binary[56:58] if is64 else binary[44:46],order)
        if not size or count>1024 or not any(int.from_bytes(binary[phoff+i*size:phoff+i*size+4],order)==3 for i in range(count)):
            raise ValueError('该程序没有可识别的动态加载器，无法使用启动预加载')
        names=remote.run('for f in /etc/init.d/*; do [ -f "$f" ] || continue; grep -F -q -e '+shlex.quote(Path(exe).name)+' "$f" && printf "%s\\n" "$f"; done; true',timeout=8,limit=16384).splitlines()
        if len(names)>128:raise ValueError('启动脚本数量超出自动识别范围')
        from site_config import SITE
        ports=SITE['mleak_ports']
        occupied=remote.run("awk '$4==\"0A\" {print $2}' /proc/net/tcp /proc/net/tcp6 2>/dev/null || true",timeout=8,limit=16384)
        used={int(x.rsplit(':',1)[1],16) for x in occupied.split() if ':' in x}
        port=next((p for p in ports if p not in used),None)
        if port is None:raise ValueError('没有可用的 mleak 端口')
        matches=[]
        for filename in names:
            path(filename)
            original=remote.run('cat '+shlex.quote(filename),timeout=8,limit=32768)
            if not re.search(r'(?m)^\s*stop\)',original):continue
            try:debug_script(original,exe,'/var/bmc-services/'+req['name'],dev['ip'],port)
            except ValueError:continue
            matches.append(filename)
        if len(matches)!=1:raise ValueError('无法唯一识别可直接启动和停止的 init.d 服务，未执行重启')
        candidates=[]
        for manifest_path in sorted((manager.home/'mleak-builds').glob('*/manifest.json'),reverse=True):
            try:
                manifest=json.loads(manifest_path.read_text())
                lib=manifest_path.parent/'libmleak.so'
                if (manifest_path.parent/'deleted.json').exists():continue
                if lib.stat().st_size>16*1024**2:continue
                blob=lib.read_bytes()
                if hashlib.sha256(blob).hexdigest()!=manifest['artifacts']['libmleak.so']:continue
                if compatible(binary,blob):candidates.append(blob)
            except (OSError,KeyError,ValueError):continue
        if not candidates:raise ValueError('没有匹配架构和 ABI 的完整 mleak 构建，请先编译或上传工具链构建')
        root='/var/mleak-upload-'+secrets.token_hex(12)
        remote.run('umask 077; mkdir '+root,timeout=8,limit=1024)
        blob=candidates[0]
        result=subprocess.run(remote.cmd[:-1]+['set -eu; umask 077; set -C; cat > '+root+'/libmleak.so'],input=blob,env=remote.env,capture_output=True,timeout=30)
        if result.returncode:raise ValueError('动态库上传失败，未执行重启')
        remote.adapter=FileScope({root+'/libmleak.so'})
        remote.verify_files({root+'/libmleak.so':hashlib.sha256(blob).hexdigest()})
        register(manager,dict(req,op='register',key=key,exe=exe,script=matches[0],library=root+'/libmleak.so',port=port))
    return managed.handle(manager,dict(req,op='enable' if action=='autoenable' else 'restore',key=key))
