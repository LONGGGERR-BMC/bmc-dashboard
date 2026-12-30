"""Bounded passive collection. No commands are supplied by the browser."""
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import tarfile
import tempfile
import math
import threading
import time
import zipfile
from pathlib import Path, PurePosixPath

MIB = 1024**2
LIMIT = 256*MIB
LINK_LIMIT = 32*MIB
RATE = 256*1024
FLOOR = 2*1024**3
GATE = threading.Lock()
# The SSH client removes its control socket on expiration. Reuse one private directory.
MUX = None
from site_config import SITE,check_device
ROOTS=tuple(SITE['core_roots'])
CORE = re.compile(r'(?:core(?:[._-][A-Za-z0-9_.-]+)?|[A-Za-z0-9_.-]+\.core)')
LIB = re.compile(r'/(?:usr/(?:local/)?)?(?:lib(?:32|64)?|s?bin)/[a-zA-Z0-9_+./-]+')

mapped=SITE['mapped_files']
if Path(__file__).parent==Path('/kit'):
    mapped=json.loads(os.environ.get('BMC_MAPPED_FILES','[]'))
if mapped:
    LIB=re.compile('|'.join([LIB.pattern,*map(re.escape,mapped)]))

class NotELF(ValueError):
    pass


class Deferred(Exception):
    pass


def validate(path):
    if not isinstance(path,str) or len(path)>180 or not re.fullmatch(r'/[A-Za-z0-9_./-]+',path):
        raise ValueError('请使用指定目录或 core 绝对路径')
    p=PurePosixPath(path)
    if '..' in p.parts or str(p)!=path or not any(path==r or path.startswith(r+'/') for r in ROOTS):
        if not (str(p.parent)=='/' and CORE.fullmatch(p.name)):
            raise ValueError('请选择允许的 core 路径')
    return path


def inspect_core(path, loads=None):
    size=path.stat().st_size
    with path.open('rb') as f:
        h=f.read(64)
        if len(h)<52 or h[:4]!=b'\x7fELF' or h[4] not in (1,2) or h[5] not in (1,2):
            raise ValueError('Invalid ELF')
        wide=h[4]==2
        e='<' if h[5]==1 else '>'
        w='Q' if wide else 'I'
        kind,machine=struct.unpack_from(e+'HH',h,16)
        off=struct.unpack_from(e+w,h,32 if wide else 28)[0]
        stride,count=struct.unpack_from(e+'HH',h,54 if wide else 42)
        ph=struct.Struct(e+('II6Q' if wide else '8I'))
        if kind!=4 or stride!=ph.size or not 0<count<=8192 or off+count*stride>size:
            raise ValueError('Invalid core headers')
        paths={}
        entry=None
        threads=total=0
        signal=None
        pair=struct.Struct(e+w*2)
        triple=struct.Struct(e+w*3)
        for i in range(count):
            f.seek(off+i*stride)
            row=ph.unpack(f.read(stride))
            start,length=(row[2],row[5]) if wide else (row[1],row[4])
            if length and start+length>size:
                raise ValueError('Truncated core')
            if row[0]==1 and length and loads is not None:
                loads.append((row[3 if wide else 2],start,min(length,row[6 if wide else 5])))
            if row[0]!=4:
                continue
            total+=length
            if total>16*MIB:
                raise ValueError('Oversize notes')
            f.seek(start)
            data=f.read(length)
            pos=0
            while pos+12<=length:
                n,l,t=struct.unpack_from(e+'III',data,pos)
                pos+=12
                owner=data[pos:pos+n].rstrip(b'\0')
                pos+=(n+3)&~3
                desc=data[pos:pos+l]
                pos+=(l+3)&~3
                if len(desc)!=l:
                    raise ValueError('Invalid note')
                if owner!=b'CORE':
                    continue
                if t==1 and l>=16:
                    threads+=1
                    if signal is None:
                        signal=struct.unpack_from(e+'H',desc,12)[0]
                if t==6 and l%pair.size==0:
                    entry=next((v for k,v in pair.iter_unpack(desc) if k==9),None)
                if t==0x46494c45:
                    num,_=pair.unpack_from(desc)
                    end=pair.size+num*triple.size
                    if num>16384 or end>l:
                        raise ValueError('Invalid NT_FILE')
                    for j,name in enumerate(desc[end:].split(b'\0',num)[:num]):
                        lo,hi,_=triple.unpack_from(desc,pair.size+j*triple.size)
                        if 0<len(name)<=512:
                            paths.setdefault(name.decode(errors='replace'),[]).append((lo,hi))
    if not threads:
        raise ValueError('Missing PRSTATUS')
    exe=next((p for p,ranges in paths.items() if entry is not None and any(a<=entry<b for a,b in ranges)),None)
    libs=[p for p in paths if '.so' in p or '/ld-' in p]
    return dict(arch={40:'ARM',183:'AArch64',62:'x86_64',3:'x86',243:'RISC-V',8:'MIPS',20:'PowerPC',21:'PowerPC64'}.get(machine,str(machine)),
                executable=exe,libs=libs,threads=threads,signal=signal)


def checksum(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda:f.read(MIB),b''):
            h.update(chunk)
    return h.hexdigest()


def is_core_header(data):
    return (len(data)>=18 and data[:4]==b'\x7fELF' and data[4] in (1,2) and
            data[5] in (1,2) and int.from_bytes(data[16:18],'little' if data[5]==1 else 'big')==4)


def unpack(source, dest):
    # Never use extractall or follow archive links. Keep the original upload.
    with source.open('rb') as f:
        magic=f.read(4)
    if magic==b'\x7fELF':
        return source
    def copy(stream, size):
        if not 0<size<=LIMIT:
            raise ValueError('Invalid member length')
        header=stream.read(18)
        if not is_core_header(header):
            return None
        with dest.open('xb') as out:
            out.write(header)
            shutil.copyfileobj(stream,out,128*1024)
        if dest.stat().st_size!=size:
            raise ValueError('Invalid member')
        return dest
    if magic.startswith(b'PK'):
        with zipfile.ZipFile(source) as z:
            if len(z.filelist)>2000:
                raise ValueError('Too many members')
            for m in z.filelist:
                if not m.is_dir() and 18<=m.file_size<=LIMIT:
                    with z.open(m) as stream:
                        if copy(stream,m.file_size):return dest
    elif magic.startswith(b'\x1f\x8b'):
        with tarfile.open(source,'r|gz') as z:
            for i,m in enumerate(z):
                if i>2000 or m.offset_data+m.size>LIMIT*2 or m.issparse():
                    raise ValueError('Archive limit')
                if m.isfile() and 18<=m.size<=LIMIT:
                    with z.extractfile(m) as stream:
                        if copy(stream,m.size):return dest
    raise ValueError('Missing core')


def window(start,end,current):
    return start==end or (start<=current<end if start<end else current>=start or current<end)


def backoff(interval, failures):
    return max(interval,min(3600,interval*2**min(failures,6)))


CPU_LIMIT=85
MIN_FREE=32768
MIN_RATIO=.15


def pressure(cpu,free,total):
    if (not isinstance(cpu,(int,float)) or not 0<=cpu<=100 or
            not isinstance(total,int) or not isinstance(free,int) or not 0<=free<=total or total<=0):
        return '保护指标不可用，已停止采集'
    if cpu>=CPU_LIMIT:
        return 'CPU %.2f%% 达到 %d%% 保护阈值'%(cpu,CPU_LIMIT)
    minimum=max(MIN_FREE,math.ceil(total*MIN_RATIO))
    if free<minimum:
        return '可用内存 %.2f MiB 低于 %.2f MiB（32 MiB 与总量 15%% 取较大值）'%(free/1024,minimum/1024)
    return ''


def space(home):
    if shutil.disk_usage(home).free<FLOOR+LIMIT:
        raise Deferred('服务器空间不足，暂停采集')


# Optional history for scheduled Core checks and input for resource monitoring.
HEALTH="""set -e
head -1 /proc/stat
sleep 2
head -1 /proc/stat
awk '/^MemTotal:/ {t=$2} /^MemAvailable:/ {a=$2} END {print t,a}' /proc/meminfo
grep -c '^cpu[0-9]' /proc/stat
head -1 /proc/loadavg
date +%s
"""


def health(raw):
    try:
        first,last,mem,cores,load,stamp=raw.splitlines()
        a,b=first.split()[:9],last.split()[:9]
        if len(a)!=9 or len(b)!=9 or a[0]!='cpu' or b[0]!='cpu':
            raise ValueError()
        delta=[int(y)-int(x) for x,y in zip(a[1:],b[1:])]
        total,free=map(int,mem.split())
        if min(delta)<0 or not sum(delta) or int(cores)<1:
            raise ValueError()
        cpu=100*(sum(delta)-sum(delta[3:5]))/sum(delta)
        avg=float(load.split()[0])
        if not math.isfinite(avg) or avg<0:
            raise ValueError()
        return dict(cpu=cpu,load=avg,total=total,free=free,cores=int(cores),stamp=int(stamp))
    except (ValueError,IndexError,OverflowError):
        raise Deferred('保护指标不可用，已停止采集') from None


# Short-lived pressure observations are shared by collectors in this service.
# They only suppress work. A cached normal observation never authorizes a transfer.
_stops={}


def observe(ip,metrics):
    reason=pressure(metrics.get('cpu'),metrics.get('free'),metrics.get('total'))
    if reason:
        _stops[ip]=(time.monotonic()+60,reason)
    return reason


def guard(metrics,ip=None):
    reason=observe(ip,metrics) if ip else pressure(metrics['cpu'],metrics['free'],metrics['total'])
    if reason:
        raise Deferred(reason)


def check_protection(db,ip,*,core=False):
    deadline,reason=_stops.get(ip,(0,''))
    if not core and deadline>time.monotonic():
        raise Deferred(reason+' · 保护剩余 %d 秒'%math.ceil(deadline-time.monotonic()))
    row=db.execute('SELECT trip,due FROM process_guard WHERE ip=?',(ip,)).fetchone()
    if row and row[0]:
        import processes
        if core and row[0].partition('（预检 ')[0] in (processes.REASONS[k] for k in ('cpu','memory','load','metrics')):
            return
        if processes.requires_ack(row[0]) or row[1]>time.time():
            raise Deferred('进程监控保护中 · '+row[0][:120])


class Remote:
    def __init__(self, home, device, pwd, rate, stopped):
        check_device(device['ip'])
        self.ip=device["ip"]
        self.stopped=stopped
        self.rate=rate*1024
        self.metrics={}
        self.home=home
        self.budget=0
        self.expires=time.monotonic()+1800
        self.env=dict(PATH='/usr/bin:/bin',DISPLAY=':0',SSH_ASKPASS_REQUIRE='force',
                      SSH_ASKPASS=str(Path(__file__).resolve().parent/'askpass'),BMC_SSH_PASSWORD=pwd)
        known=home/'known_hosts'
        if not pwd or not known.is_file() or subprocess.run(
                ['ssh-keygen','-F',device['ip'],'-f',str(known)],stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,timeout=4).returncode:
            raise ValueError('设备缺少密码或已核验的 SSH 主机密钥')
        global MUX
        if MUX is None:
            MUX=tempfile.mkdtemp(prefix='bmc-ssh-')
        socketdir=MUX
        self.cmd=['ssh','-F','/dev/null','-T','-oStrictHostKeyChecking=yes',
                  '-oUserKnownHostsFile='+str(known),'-oConnectTimeout=5','-oCompression=no',
                  '-oNumberOfPasswordPrompts=1','-oPubkeyAuthentication=no',
                  '-oPreferredAuthentications=password,keyboard-interactive',
                  '-oControlMaster=auto','-oControlPersist=8s','-S',socketdir+'/%C',
                  device['user']+'@'+device['ip']]

    def read(self,command):
        if time.monotonic()>=self.expires:
            raise Deferred('单次采集超过 30 分钟')
        if self.stopped():
            raise Deferred('任务已停止')
        p=subprocess.run(self.cmd+[command],env=self.env,stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,start_new_session=True,timeout=20)
        if p.returncode:
            raise ConnectionError('SSH 读取失败')
        return p.stdout

    def fetch(self,path,dest,limit,expected=None):
        # No user-controlled command fragments. Only validated absolute paths.
        if expected is None:
            if not LIB.fullmatch(path) or '..' in path.split('/') or str(PurePosixPath(path))!=path:
                raise ValueError('不支持的映射路径')
        else:
            validate(path)
        stamp="test -f {0} && test ! -L {0} && stat -c '%s %Y %i' {0}".format(path)
        before=self.read(stamp).decode().strip()
        if expected and expected!=before:
            raise Deferred('文件仍在变化')
        size=int(before.split()[0])
        if expected is None:
            if self.budget+size>LINK_LIMIT:
                raise ValueError('映射文件总量超限')
            self.budget+=size
        if size<=0 or size>limit:
            raise ValueError('文件超过大小限制')
        dest.parent.mkdir(parents=True,exist_ok=True)
        block=max(32768,min(512*1024,self.rate//32768*32768))
        with dest.open('xb') as f:
            for offset in range(0,size,block):
                space(self.home)
                start=time.monotonic()
                buf=self.read('dd if='+path+' bs=32768 skip='+str(offset//32768)+' count='+str(block//32768)+' 2>/dev/null')
                if len(buf)!=min(block,size-offset):
                    raise Deferred('传输长度变化，延后复查')
                if offset==0 and buf[:4]!=b'\x7fELF':
                    if before!=self.read(stamp).decode().strip():
                        raise Deferred('文件仍在变化')
                    raise NotELF('不是 ELF 文件')
                f.write(buf)
                time.sleep(max(0,len(buf)/self.rate-(time.monotonic()-start)))
        if before!=self.read(stamp).decode().strip():
            raise Deferred('下载期间文件发生变化')
        modified=int(before.split()[1])
        os.utime(dest,(modified,modified))
        return size


def scan(engine,job,device):
    advanced=':' in job['path']
    path=job['path'] if advanced else validate(job['path'])
    proc=job['process']
    extra=''
    if proc:
        extra="""for f in /proc/[0-9]*/comm; do
read n < "$f" || continue
if [ "$n" = "%s" ]; then p=${f%%/comm}; echo "pid ${p##*/}"; fi
done
""" % proc
    with engine.db() as db:
        check_protection(db,job['ip'],core=True)
        row=db.execute('SELECT offset FROM core_cursor WHERE device=? AND path=?',
                       (job['device'],path)).fetchone()
    remote=Remote(engine.home,device,engine.secret(device['id']),job['rate'],
                  lambda:engine.stopped(job))
    offset=row[0] if row else 0
    # Monitor telemetry is optional. File age must use the device clock.
    stats=dict(cpu=None,load=None,free=None,total=None)
    if job['kind']=='监控':
        try:
            stats=health(remote.read(HEALTH).decode(errors='replace'))
        except (Deferred,ConnectionError,subprocess.TimeoutExpired):
            pass
    if 'stamp' not in stats:
        stamp=remote.read('date +%s').strip()
        if not stamp.isdigit():
            raise Deferred('设备时间不可用，无法核实文件是否写完')
        stats['stamp']=int(stamp)
    stats['pids']=[]
    details=[]
    duplicate=waiting=0
    if advanced:
        import discovery
        page=discovery.discover(remote,job,engine,ROOTS,validate,extra)
        lines=page['files']
        more=bool(page['queue'])
        stats['pids']=page['pids']
        if page['pattern']:
            details.append('内核接收管道，另查常用目录' if page['pattern'].startswith('|') else '内核规则 '+page['pattern'])
        details.extend('路径不可用 '+name for name in page['missing'])
        details.extend('跳过挂载或链接 '+name for name in page['skipped'])
    else:
        lines,more=legacy_page(remote,path,extra,offset,stats)
    engine.measure(job,stats)
    pending=0
    captured=0
    skipped=0
    for line in dict.fromkeys(lines):
        match=re.fullmatch(r'(\d+) (\d+) (\d+) (/[A-Za-z0-9_./-]+)',line)
        if not match:
            continue
        size,mtime,inode,name=match.groups()
        if not advanced and not CORE.fullmatch(PurePosixPath(name).name):
            continue
        validate(name)
        fingerprint=hashlib.sha256(line.encode()).hexdigest()
        if engine.seen(job['device'],fingerprint):
            with engine.db() as db:
                old=db.execute('SELECT 1 FROM rejected WHERE device=? AND fingerprint=?',
                               (job['device'],fingerprint)).fetchone()
            if old:
                details.append('此前已排除 '+name)
            else:
                duplicate+=1
                details.append('已存在 '+name)
            continue
        if stats['stamp']-int(mtime)<30:
            waiting+=1
            details.append('等待稳定 '+name)
            pending+=1
            continue
        if captured>=1:
            details.append('待下批 '+name)
            pending+=1
            continue
        if not 0<int(size)<=min(LIMIT,job['rate']*1024*1440):
            skipped+=1
            details.append('超出大小或限速预算 '+name)
            continue
        space(engine.home)
        folder=engine.directory()
        core=folder/'core'
        try:
            remote.fetch(name,core,LIMIT,' '.join((size,mtime,inode)))
        except NotELF:
            details.append('格式不符 '+name)
            engine.reject(job,fingerprint)
            skipped+=1
            if skipped>=3:
                break
            continue
        try:
            meta=inspect_core(core)
        except (ValueError,struct.error):
            details.append('格式不符 '+name)
            engine.reject(job,fingerprint)
            skipped+=1
            break
        engine.collect_files(folder,remote,meta)
        engine.archive(job,folder,core,meta,name,fingerprint)
        details.append('已归档 '+name)
        captured+=1
    if advanced:
        import json
        with engine.db() as db:
            db.execute('INSERT OR REPLACE INTO discovery_cursor VALUES(?,?,?)',
                       (job['device'],page['key'],json.dumps(page['queue'])))
    else:
        with engine.db() as db:
            db.execute('INSERT OR REPLACE INTO core_cursor VALUES(?,?,?)',
                       (job['device'],path,offset+32 if more else 0))
    note=f'已归档 {captured} 份 · 本批剩余 {pending} 份'
    if more:
        note+=' · 目录未扫完'
    if more or pending:
        note+=' · '+('下轮继续' if job['kind']=='监控' else '请再次采集')
    if advanced:
        note+=f" · 检查 {page['visits']} 个路径 · 候选 {len(lines)} · 已存在 {duplicate} · 等待稳定 {waiting} · 不可用 {len(page['missing'])}"
        if skipped:
            note+=f' · 跳过 {skipped} 份'
        if details:
            note+='\n'+'\n'.join(details)
        if not more and len(page['missing'])+len(page['skipped'])==page['visits']:
            return ('failed',note,stats)
        if skipped:
            return ('failed',note,stats)
    if skipped:
        return ('failed',note+f' · 跳过 {skipped} 份（格式、大小或限速预算）',stats)
    return ('done',note,stats)



def legacy_page(remote,path,extra,offset,stats):
    # Advance over names before testing the files. Bound stat calls even on
    # directories containing many symlinks. Restart from zero after the last page.
    pattern=path.rstrip('/')+'/'
    cmd="""export LC_ALL=C
df -k """+path+""" 2>/dev/null | awk 'END {if ($4 ~ /^[0-9]+$/) print "disk",$4}'
"""+extra+f"""
if [ -d {path} ]; then set -- {pattern}*
elif [ -f {path} ]; then set -- {path}
else echo UNAVAILABLE; exit 0; fi
n=0
for f in "$@";do
 case "$f" in *[!A-Za-z0-9_./-]*) continue;; esac
 case "${{f##*/}}" in core|core.?*|core-?*|core_?*|?*.core) :;; *) continue;; esac
 n=$((n+1))
 [ "$n" -gt {offset} ] || continue
 [ "$n" -le {offset+32} ] || {{ echo MORE; break; }}
 [ -f "$f" ] && [ ! -L "$f" ] || continue
 stat -c '%s %Y %i %n' "$f" || echo UNAVAILABLE
done
"""
    raw=remote.read(cmd).decode(errors='replace')
    lines=raw.splitlines()
    if 'UNAVAILABLE' in lines:
        raise Deferred('路径不可用或文件发生变化，请核对路径和读取权限')
    more='MORE' in lines
    stats['pids']=sorted(re.findall(r'^pid (\d+)$',raw,re.M))
    stats.update({k:int(v) for k,v in re.findall(r'^(disk) (\d+)$',raw,re.M)})
    return lines,more
