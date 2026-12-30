"""Persistent, serial offline analysis jobs. Only registered IDs cross the HTTP boundary."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

import collector
import site_config
import re

ROOT=Path(__file__).resolve().parent
KIT=('bmc_coredump','symbols.py','rebuild.py','spx.py')


def schema(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS analyses(
            id INTEGER PRIMARY KEY,capture INTEGER NOT NULL,state TEXT NOT NULL DEFAULT 'queued',
            stamp INTEGER NOT NULL,note TEXT DEFAULT '',report TEXT);
        CREATE INDEX IF NOT EXISTS analysis_history ON analyses(capture,id);
        CREATE UNIQUE INDEX IF NOT EXISTS analysis_active ON analyses(capture)
            WHERE state IN ('queued','running');
        CREATE TABLE IF NOT EXISTS recovered_analyses(id INTEGER PRIMARY KEY);
        UPDATE analyses SET state='failed',note='两次中断，请检查环境后重新解析'
            WHERE state='running' AND id IN (SELECT id FROM recovered_analyses);
        INSERT INTO recovered_analyses SELECT id FROM analyses WHERE state='running';
        UPDATE analyses SET state='queued',note='服务恢复，重新执行离线解析' WHERE state='running';
    """)


def enqueue(db,uid):
    db.execute('INSERT OR IGNORE INTO analyses(capture,stamp) VALUES(?,?)',(uid,int(time.time())))


def diagnose(report):
    """Derive findings from the selected thread only. Never overwrite the stored report."""
    thread=report.get('current_thread')
    stack=[f for f in report.get('frames',[]) if thread and f.get('thread')==thread]
    result=dict(thread=thread,event='',location='',kind='终止信号记录',rule='',index=None)
    signal=report.get('signal')
    if signal not in ('SIGABRT','6',6):
        result['rule']='请核对现场线程的首个有效业务栈帧及故障地址'
        return result
    abort=False
    for i,frame in enumerate(stack):
        line=frame.get('frame','')
        match=re.match(r'^#\d+\s+(?:0x[0-9a-fA-F]+\s+in\s+)?(\w+)\s*\(',line)
        function=match[1] if match else ''
        if function in ('abort','__GI_abort'):
            abort=True
            result.update(kind='调用 abort 主动终止',rule='当前栈包含 abort，起因待查')
            continue
        if not abort:
            continue
        if result['index'] is None:
            result.update(index=i,location=frame.get('location',''))
        if function!='BMC_SignalEventHandleThread':
            continue
        result.update(kind='信号处理线程调用 abort',index=i,location=frame.get('location',''),
                      rule='需从终止前的日志确认最初的故障线程、PC 和地址')
        values=re.findall(r'^\s*iSig\s*=\s*([1-9][0-9]?)\s*$',frame.get('locals',''),re.M)
        if len(values)==1:
            number=int(values[0])
            name={4:'SIGILL',6:'SIGABRT',8:'SIGFPE',11:'SIGSEGV'}.get(number,'信号')
            if number==7 and report.get('arch') in ('ARM','AArch64','x86','x86_64','RISC-V'):
                name='SIGBUS'
            result['event']='%s (%d)'%(name,number)
        break
    return result


def confidence(record):
    proof=record.get('match','')
    if 'Build ID' in proof and '无 Build ID' not in proof and record.get('build_id'):
        return 'Build ID 与机器码' if '机器码' in proof else 'Build ID'
    if '机器码' in proof or record.get('status')=='重编校验通过':
        return '机器码与布局'
    if '映射布局' in proof:
        return '仅映射布局'
    return '现场自带' if record.get('status')=='采集文件自带调试信息' else '待核实'


def command(database,data):
    uid=data.get('id')
    version=data.get('version')
    if (set(data) not in ({'id','op'},{'id','op','version'}) or type(uid)!=int or
            not 1<=uid<2**63 or data['op'] not in ('get','start') or
            ('version' in data and (type(version)!=int or not 1<=version<2**63 or data['op']!='get'))):
        raise ValueError('请选择已归档的现场')
    with database() as db:
        db.execute('BEGIN IMMEDIATE' if data['op']=='start' else 'BEGIN')
        if not db.execute('SELECT 1 FROM captures WHERE id=?',(uid,)).fetchone():
            raise ValueError('现场不存在')
        if data['op']=='start':
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='capture_bin'").fetchone() and db.execute('SELECT 1 FROM capture_bin WHERE id=?',(uid,)).fetchone():
                raise ValueError('请从回收站恢复现场后再解析')
            enqueue(db,uid)
        versions=[dict(row) for row in db.execute(
            'SELECT id,state,stamp FROM analyses WHERE capture=? ORDER BY id DESC',(uid,))]
        if not versions and not version:
            return dict(state='idle',versions=[])
        capture=db.execute('SELECT device,ip,stamp,meta,source FROM captures WHERE id=?',(uid,)).fetchone()
        row=db.execute('SELECT * FROM analyses WHERE capture=? AND id=?',
                       (uid,version or versions[0]['id'])).fetchone()
        if not row:
            raise ValueError('请选择该现场的解析版本')
    result=dict(row,versions=versions)
    if capture:
        result['context']=dict(device=capture[0],ip=capture[1],stamp=capture[2],meta=json.loads(capture[3]),name=capture[4])
    if result['report']:
        report=result['report']=json.loads(result['report'])
        report['diagnosis']=diagnose(report)
        for record in report.get('symbols',[]):
            record['confidence']=confidence(record)
    return result


def profile(home,ip=None):
    path=home/'core-analysis.json'
    cfg=json.loads(path.read_text()) if path.is_file() else {}
    if not isinstance(cfg,dict) or not isinstance(cfg.get('devices',{}),dict):
        raise ValueError('请检查离线解析配置格式')
    # Device profiles are complete: never inherit the other product's paths.
    cfg=cfg.get('devices',{}).get(ip,cfg)
    if not isinstance(cfg,dict) or set(cfg)-{'project','gdb','devices','symbols','sources','rebuild'}:
        raise ValueError('请检查离线解析配置项')
    if type(cfg.get('rebuild',True))!=bool:
        raise ValueError('请检查重编配置')
    return cfg


def directory(home,value):
    folder=site_config.absolute(value).resolve()
    if (not folder.is_dir() or folder==home.resolve() or folder in home.resolve().parents
            or home.resolve() in folder.parents and folder.parts[len(home.resolve().parts)]!='projects'):
        raise ValueError('请选择独立的本地工程或符号目录')
    return folder


def configuration(home,ip=None,settings=None):
    cfg=profile(home,ip) if settings is None else settings
    project=directory(home,cfg['project']) if cfg.get('project') else None
    debugger=cfg.get('gdb') or shutil.which('gdb-multiarch')
    if debugger:
        gdb=site_config.absolute(debugger)
        if not gdb.is_file() or not os.access(gdb,os.X_OK):
            raise ValueError('配置的 GDB 不可执行')
    return project,debugger


def cross_gdb(project,arch):
    if not project:
        return None
    workspace=project/'workspace' if (project/'workspace').is_dir() else project
    prefixes={'ARM':('arm-', 'armv'),'AArch64':('aarch64-', 'arm64-'),
              'x86_64':('x86_64-',),'x86':('i386-','i686-'),
              'RISC-V':('riscv',),'MIPS':('mips',),'PowerPC':('powerpc',)}.get(arch,())
    tools={p.resolve() for p in (workspace/'tools').glob('*/bin/*-gdb')
           if p.name.startswith(prefixes) and p.is_file() and os.access(p,os.X_OK)
           and workspace in p.resolve().parents}
    if len(tools)>1:
        raise ValueError('工程内有多个匹配的 GDB，请指定 gdb 路径')
    return str(next(iter(tools))) if tools else None


def symbol_path(home,digest):
    if not isinstance(digest,str) or not re.fullmatch('[0-9a-f]{64}',digest):
        raise ValueError('无效的符号包摘要')
    return home/'symbol-packs'/digest


def sdk_debugger(home,arch,pin=None,choice="auto"):
    """Use only server-registered, trusted SDKs. No programs from symbol uploads."""
    import toolchain_profiles as profiles
    def compatible(target):
        cpu=target.split('-')[0].lower()
        family=profiles.arch(target)
        if family:
            return family=={'ARM':'arm','AArch64':'arm64'}.get(arch,arch)
        return any(cpu.startswith(p) for p in {'MIPS':['mips'],'RISC-V':['riscv'],
                   'PowerPC':['powerpc','ppc'],'PowerPC64':['powerpc64','ppc64']}.get(arch,[]))
    tools=profiles.read(home)['tools']
    def version(t):
        return tuple(int(n) for n in re.findall(r'\d+',t['version'])[:3])
    for uid,t in sorted(tools.items(),key=lambda pair:version(pair[1]),reverse=True):
        if choice not in ('auto',uid) or not compatible(t['target']) or (pin and (uid!=pin['id'] or t['digest']!=pin['digest'])):
            continue
        for prefix in t['paths']:
            if prefix in t.get('stale',[]):
                continue
            try:
                folder=profiles.sdk_root(home,prefix)
                binary=Path(prefix+'gdb').resolve()
                if folder not in binary.parents or not binary.is_file() or not os.access(binary,os.X_OK):
                    continue
                if profiles.fingerprint(folder,prefix)!=t['digest']:
                    continue
                sha=collector.checksum(binary)
                if pin and sha!=pin['gdb_sha']:
                    continue
                args=['--ro-bind',str(binary),'/sdk/bin/gdb']
                lib=folder/'lib'
                if lib.is_dir() and lib.resolve()==lib:
                    args+=['--ro-bind',str(lib),'/sdk/lib']
                data=folder/'share/gdb'
                if data.is_dir() and data.resolve()==data:
                    args+=['--ro-bind',str(data),'/sdk/share/gdb']
                return args,dict(id=uid,digest=t['digest'],gdb_sha=sha,target=t['target'],gcc=t['version'])
            except (ValueError,OSError):
                continue
    if pin:
        raise ValueError('原解析工具链已变更或缺失，请恢复该版本或重新解析')
    return [],None


def execute(home,row,preview=False):
    artifact=Path(row['artifact']).resolve()
    if (home/'archives').resolve() not in artifact.parents or not artifact.is_file():
        raise ValueError('归档文件不存在或路径无效')
    if not shutil.which('bwrap'):
        raise ValueError('缺少 bubblewrap，禁止在未隔离环境中执行')
    collector.space(home)
    cfg=profile(home,dict(row).get('ip'))
    meta=json.loads(dict(row).get('meta') or '{}')
    digest=meta.get('symbol_sha')
    extra=[]
    sdk=None
    if digest:
        pack=symbol_path(home,digest)
        if pack.is_symlink() or not pack.is_file() or collector.checksum(pack)!=digest:
            raise ValueError('符号包缺失或 SHA256 不匹配')
        
        extra+=['--ro-bind',str(pack),'/symbol-pack']
    choice=meta.get('sdk_choice','auto')
    if (digest or 'sdk_choice' in meta) and choice!='server':
        mounts,sdk=sdk_debugger(home,meta.get('arch'),meta.get('sdk_pin'),choice)
        if choice!='auto' and not sdk:
            raise ValueError('所选工具链缺少兼容的已登记 GDB')
        extra+=mounts
    if meta.get('source_sha'):
        import materials
        src=materials.pack(home,'source',meta['source_sha'])
        if not src.is_file() or collector.checksum(src)!=meta['source_sha']:
            raise ValueError('源码包摘要不匹配')
        extra+=['--ro-bind',str(src),'/source-pack']
    if sdk:
        project=debugger=None
    else:
        project,debugger=configuration(home,settings=cfg)
        debugger=debugger or cross_gdb(project,meta.get('arch'))
    source_index=cfg.get('sources',{}) if meta.get('source_sha') else {}
    if digest:
        # An uploaded rootfs is self-contained. Never mix it with the default project.
        project=None
        cfg={'rebuild':False}
    roots=cfg.get('symbols',[])
    sources=cfg.get('sources',{})
    if not isinstance(roots,list) or len(roots)>16 or not isinstance(sources,dict):
        raise ValueError('请检查符号及源码目录配置')
    roots=[directory(home,value) for value in roots]
    for bid,entries in sources.items():
        if not re.fullmatch('[a-f0-9]{4,128}',bid) or not isinstance(entries,dict) or not project:
            raise ValueError('源码索引需要工程及有效 Build ID')
        for name,source_digest in entries.items():
            if (not name or Path(name).is_absolute() or '..' in Path(name).parts
                    or not isinstance(source_digest,str) or not re.fullmatch('[a-f0-9]{64}',source_digest)):
                raise ValueError('请核对工程相对路径和 SHA256')
    root=home/'analyses'
    root.mkdir(mode=0o700,exist_ok=True)
    work=Path(tempfile.mkdtemp(prefix=str(row['id'])+'-',dir=root))
    # No host home, inventory, SSH credentials, host sockets or network.
    cmd=['/usr/bin/bwrap','--unshare-all','--die-with-parent','--new-session',
         '--ro-bind','/usr','/usr','--symlink','usr/bin','/bin','--symlink','usr/lib','/lib',
         '--symlink','usr/lib64','/lib64','--proc','/proc','--dev','/dev','--tmpfs','/tmp',
         '--ro-bind',str(artifact),'/capture','--bind',str(work),'/work','--chdir','/work']
    for name in (*KIT,'materials.py','paired_symbols.py','core_worker.py','collector.py','site_config.py'):
        src=ROOT/name if name not in KIT else ROOT/'corekit'/name
        if name in KIT and not src.is_file():
            src=ROOT.parent/name
        if not src.is_file():
            raise ValueError('离线解析组件不完整')
        cmd+=['--ro-bind',str(src),'/kit/'+name]
    if project:
        cmd+=['--ro-bind',str(project),str(project)]
    for i,folder in enumerate(roots):
        cmd+=['--ro-bind',str(folder),'/symbols/'+str(i)]
    if debugger:
        cmd+=['--ro-bind',str(Path(debugger).resolve()),'/debugger']
    cmd+=extra
    cmd+=['/usr/bin/python3','-IB','/kit/core_worker.py',row['digest'],str(project or '')]
    with (work/'worker.log').open('xb') as log:
        run=subprocess.run(cmd,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,
                           timeout=900,env={'PATH':'/usr/bin:/bin','HOME':'/tmp','LANG':'C.UTF-8',
                           'BMC_MAPPED_FILES':json.dumps(site_config.SITE['mapped_files']),
                           'BMC_ANALYSIS':json.dumps(dict(source_index=source_index,source_root=meta.get('source_root',''),preview=preview,debugger=bool(debugger or sdk),sources=sources,rebuild=cfg.get('rebuild',True),sdk=sdk,symbol_sha=digest))})
    path=work/'result.json'
    if run.returncode or not path.is_file() or path.is_symlink() or path.stat().st_size>8*1024**2:
        raise ValueError('隔离解析失败，请检查 bubblewrap、系统 Python 和本地任务日志')
    result=json.loads(path.read_text())
    if 'error' in result:
        raise ValueError(result['error'])
    return result


def step(database,home):
    with database() as db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute("""SELECT a.id,c.artifact,c.digest,c.ip,c.meta FROM analyses a JOIN captures c ON c.id=a.capture
                          WHERE a.state='queued' ORDER BY a.id LIMIT 1""").fetchone()
        if not row:
            return
        db.execute("UPDATE analyses SET state='running' WHERE id=?",(row['id'],))
    report=None
    try:
        result=execute(home,row)
        report=json.dumps(result,ensure_ascii=False)
        located=any(f['location'] for f in result['frames'])
        state='done' if located and not result['issues'] else 'partial'
        note='已完成离线解析' if state=='done' else '部分解析，请查看缺项说明'
    except Exception as exc:
        state='failed'
        note=str(exc)[:240] if isinstance(exc,ValueError) else '解析超时或环境异常，请检查本地日志'
    with database() as db:
        db.execute('UPDATE analyses SET state=?,note=?,report=?,stamp=? WHERE id=?',
                   (state,note,report,int(time.time()),row['id']))
