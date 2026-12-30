"""Read-only inspection of one archived analysis. No user-supplied commands."""
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import threading

import collector
import core_analysis

SLOTS=threading.BoundedSemaphore(2)
ADDRESS=re.compile(r'0x[0-9a-fA-F]{1,16}')


def validate(data):
    keys={'op','id','analysis','index'}
    if data.get('op')=='asm':
        keys.add('address')
        if not isinstance(data.get('address'),str) or not ADDRESS.fullmatch(data['address']):
            raise ValueError('请输入十六进制指令地址')
    if data.get('op')=='memory':
        keys.update(('address','size'))
        addr=data.get('address')
        size=data.get('size')
        if (type(size)!=int or size not in (16,32,64,128,256) or
                not isinstance(addr,str) or not ADDRESS.fullmatch(addr) or int(addr,16)+size>2**64):
            raise ValueError('请输入有效的十六进制地址和读取长度')
    if (set(data)!=keys or data['op'] not in ('frame','memory','asm') or
            any(type(data[k])!=int or not (0 if k=='index' else 1)<=data[k]<2**63 for k in ('id','analysis','index'))):
        raise ValueError('请选择有效的现场和栈帧')


def memory(core,address,size):
    # A debugger can substitute the executable for missing pages. Only return
    # file-backed PT_LOAD bytes actually present in this dump.
    loads=[]
    collector.inspect_core(core,loads)
    buf=bytearray()
    with core.open('rb') as stream:
        for base,offset,length in sorted(loads):
            pos=address+len(buf)-base
            if 0<=pos<length:
                stream.seek(offset+pos)
                buf.extend(stream.read(min(size-len(buf),length-pos)))
                if len(buf)==size:
                    return dict(hex=buf.hex())
    raise ValueError('该范围未完整保存在 core 中，请缩短长度或更换地址')


def debugger(home,arch,ip=None):
    project,gdb=core_analysis.configuration(home,ip)
    gdb=gdb or core_analysis.cross_gdb(project,arch)
    native={'x86_64':'x86_64','aarch64':'AArch64','armv7l':'ARM','riscv64':'RISC-V'}
    if not gdb and (native.get(os.uname().machine)==arch or (os.uname().machine=='x86_64' and arch=='x86')):
        gdb=shutil.which('gdb')
    if not gdb or not os.access(gdb,os.X_OK):
        raise ValueError('请在解析配置中指定匹配架构的 GDB')
    return str(Path(gdb).resolve())


def same_frame(expected,actual):
    # Argument formatting varies with print limits and GDB versions.
    def key(line):
        match=re.match(r'#(\d+)\s+(?:(0x[0-9a-fA-F]+)\s+in\s+)?(.+)',line.strip())
        if not match:
            return None
        num,pc,rest=match.groups()
        name=rest.partition(' (')[0].strip()
        location=re.search(r' at (.+:\d+)$',rest) if not pc else None
        return num,int(pc,16) if pc else None,name,location[1] if location else None
    expected_key=key(expected)
    return expected_key is not None and expected_key==key(actual.strip().partition('\n')[0])


def inspect_frame(home,work,report,item,ip=None,address=None):
    thread=re.match(r'Thread ([1-9]\d{0,7})\b',item['thread'])
    frame=re.match(r'#(\d{1,6})\s+',item['frame'])
    exe=report['executable'] or ''
    if not thread or not frame or not collector.LIB.fullmatch(exe) or '..' in exe.split('/'):
        raise ValueError('缺少可核对的线程、栈帧或主程序')
    tid,num=thread[1],frame[1]
    if report.get('sdk'):
        mounts,_=core_analysis.sdk_debugger(home,report['arch'],report['sdk'])
        program='/sdk/bin/gdb'
    else:
        mounts=['--ro-bind',debugger(home,report['arch'],ip),'/debugger']
        program='/debugger'
    cmd=['/usr/bin/bwrap','--unshare-all','--die-with-parent','--new-session',
         '--ro-bind','/usr','/usr','--symlink','usr/bin','/bin','--symlink','usr/lib','/lib',
         '--symlink','usr/lib64','/lib64','--proc','/proc','--dev','/dev','--tmpfs','/tmp',
         '--ro-bind',str(work),'/work',*mounts,
         '--chdir','/work','/usr/bin/prlimit','--as=2147483648','--cpu=8','--fsize=2097152',
         '--',program,'-nx','-batch','-iex','set auto-load off']
    commands=['set width 0','set print elements 64','set print repeats 8',
              'set sysroot /work/rootfs','set debug-file-directory /work/symbols',
              'set solib-search-path /work/solib','file rootfs'+exe]
    if (work/'symbols/main.elf').is_file():
        commands.append('symbol-file symbols/main.elf')
    commands.append('core-file core')
    for record in report['symbols']:
        name=record.get('symbol_file','')
        bias=record.get('load_bias','')
        if re.fullmatch(r'lib[0-9]+\.elf',name) and ADDRESS.fullmatch(bias):
            commands.append('add-symbol-file symbols/%s -o %s'%(name,bias))
    marker=secrets.token_hex(16)
    commands.extend(['set print pretty on','set print max-depth 5'])
    queries=['thread '+tid,'frame '+num,'info args','info locals','info registers']
    if address:
        queries.append('x/12i 0x%x'%int(address,16))
    for query in queries:
        commands.extend([r'echo \n'+marker+r'\n',query])
    for line in commands:
        cmd.extend(['-ex',line])
    fd=os.memfd_create('offline-frame')
    with os.fdopen(fd,'w+b') as output:
        run=subprocess.run(cmd,stdin=subprocess.DEVNULL,stdout=output,stderr=subprocess.STDOUT,
                           timeout=45,env={'HOME':'/tmp','PATH':'/usr/bin:/bin','LANG':'C'})
        output.seek(0)
        parts=output.read(2097152).decode('utf8','replace').split('\n'+marker+'\n')
    if address and len(parts)!=7:
        raise ValueError('反汇编结果不完整')
    if address:
        instructions=parts.pop().strip()
        if run.returncode and not re.search(r'0x[0-9a-fA-F]+.*:',instructions):
            raise ValueError('无法读取该地址的指令，请检查映射及符号文件')
    if (run.returncode and not address) or len(parts)!=6:
        raise ValueError('离线 GDB 读取失败，请检查调试器和归档')
    _,selected,actual,args,local,registers=parts
    if item.get('location_digest'):
        import hashlib
        line=actual.strip().splitlines()[0]
        prefix,sep,location=line.rpartition(' at ')
        if not sep or hashlib.sha256(location.encode()).hexdigest()!=item['location_digest']:
            raise ValueError('栈帧源码位置与归档不符')
        actual=prefix+sep+Path(location).name
    lwp=re.search(r'LWP \d+',item['thread'])
    if (not re.search(r'Switching to thread '+tid+r'\b',selected) or
            (lwp and not re.search(lwp[0]+r'\b',selected)) or
            not same_frame(item['frame'],actual)):
        raise ValueError('线程或栈帧与归档不一致，请重新解析')
    if address:
        return dict(instructions=instructions[:16384])
    regs=dict(re.findall(r'^([a-zA-Z]\w*)\s+(0x[0-9a-fA-F]+|<unavailable>)',registers,re.M))
    return dict(args=args.strip()[:16384],locals=local.strip()[:32768],regs=regs)


def command(database,home,data):
    validate(data)
    if not SLOTS.acquire(False):
        raise ValueError('离线调试繁忙，请稍后重试')
    try:
        job=data['analysis']
        with database() as db:
            row=db.execute("""SELECT a.report,c.digest,c.ip FROM analyses a JOIN captures c ON a.capture=c.id
                WHERE a.id=? AND c.id=? AND a.state IN ('done','partial')""",(job,data['id'])).fetchone()
        jobs=list((home/'analyses').glob(str(job)+'-*'))
        if not row or len(jobs)!=1 or jobs[0].is_symlink():
            raise ValueError('找不到唯一的离线分析归档')
        work=jobs[0]
        result,core=work/'result.json',work/'core'
        report=json.loads(row[0])
        if (result.is_symlink() or core.is_symlink() or result.stat().st_size>8*1024**2 or
                json.loads(result.read_text())!=report or report['digest']!=row[1] or
                collector.checksum(core)!=row[1]):
            raise ValueError('现场或解析记录校验失败')
        if data['index']>=len(report['frames']):
            raise ValueError('请选择有效的栈帧')
        if data['op']=='memory':
            return memory(core,int(data['address'],16),data['size'])
        return inspect_frame(home,work,report,report['frames'][data['index']],row[2],data.get('address'))
    except (OSError,subprocess.TimeoutExpired,json.JSONDecodeError):
        raise ValueError('离线调试超时或归档不可用，请检查本地环境') from None
    finally:
        SLOTS.release()
