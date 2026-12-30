"""Independent, fixed-recipe ARM builds. Web profiles use restricted paths and fixed flags."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tarfile
import time

from tornado import web

TARGET='arm-soft-linux-gnueabi'
SOURCES=('mleak.c','mleak_web.c','mleak.h','mleak_internal.h')
LIBS=('libmleak.so','libmleak.a','libmleak_wrap.a')
OUTPUTS=LIBS+('mleak.h','manifest.json','SHA256SUMS','mleak.tar.gz')
TOOLS=('gcc','ar','readelf','nm')
FLAGS=['-O2','-g','-Wall','-Wextra','-fPIC','-fdebug-prefix-map=.=.',
       '-fno-builtin-malloc','-fno-builtin-calloc','-fno-builtin-realloc','-fno-builtin-free']
busy=False
last_start=None


def defaults():
    from site_config import DATA,SITE
    return DATA/'legacy-project',Path(SITE['mleak_source'])


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_path(group,path,kind,hint):
    import stat
    path=Path(path)
    status='正常'
    try:
        mode=path.stat().st_mode
        if kind=='dir' and not stat.S_ISDIR(mode):
            status='需要目录'
        elif kind!='dir' and not stat.S_ISREG(mode):
            status='需要普通文件'
        elif not os.access(path,os.R_OK):
            status='缺少读取权限'
        elif kind in ('tool','dir') and not os.access(path,os.X_OK):
            status='缺少执行权限' if kind=='tool' else '缺少目录访问权限'
    except FileNotFoundError:
        status='链接目标不存在' if path.is_symlink() else '未找到'
    except PermissionError:
        status='缺少目录访问权限'
    except (OSError,ValueError):
        status='路径不可用'
    if '权限' in status:
        hint='请让服务器管理员核对运行诊断中心的账号对该路径及上级目录的访问权限。'
    return dict(group=group,path=str(path),type=kind,status=status,ok=status=='正常',hint=hint)


def common_checks(source,compiler):
    return [check_path('交叉编译工具' if compiler.endswith('-') else '编译工具',compiler+n,'tool',
                       '确认 GCC 与 binutils 已安装，检查工具目录和文件名前缀。') for n in TOOLS]+[
        check_path('mleak 源码',Path(source)/n,'file','请将完整 mleak 源码放在编译服务器上，source 应直接包含这四个源文件和头文件。') for n in SOURCES]


def checked(checks,**values):
    missing=[Path(c['path']).name for c in checks if not c['ok']]
    return dict(values,checks=checks,missing=missing,ready=not missing)


def profile(home):
    project,source=defaults()
    cfg=home/'toolchains.json'
    config=dict(project=str(project),source=str(source))
    try:
        manual=os.path.lexists(cfg)
        if manual:
            values=json.loads(cfg.read_text(encoding='utf-8'))
            if isinstance(values,dict) and values.get('kind')=='generic':
                import toolchains_generic
                return dict(toolchains_generic.profile(values),config=values,config_path=str(cfg),manual=True)
            if not isinstance(values,dict) or set(values)!={'project','source'}:
                raise ValueError('旧版 AMI 配置需要 project 和 source 两个字段。')
            if any(not isinstance(v,str) or '\0' in v or not Path(v).is_absolute() for v in values.values()):
                raise ValueError('project 和 source 必须填写 Linux 服务器上的绝对路径。')
            project,source=Path(values['project']),Path(values['source'])
            config=values
        workspace=project/'workspace'
        prefix=workspace/'tools'/TARGET/'bin'
        image=workspace/'Build/output/ImageTree'
        checks=common_checks(source,str(prefix/(TARGET+'-')))
        names=list((image/'info').glob('*.PRJ')) or list((project/'configs').glob('*.PRJ'))
        if len(names)>1:
            raise ValueError('找不到唯一的镜像 PRJ，请使用独立 GCC 配置')
        prj=names[0].name if names else 'project.PRJ'
        checks.append(check_path('工程配置',project/'configs'/prj,'file','请将 project 指向包含 configs 和 workspace 的 AMI 工程根目录。'))
        for name,kind in [('usr/local/bin/IPMIMain','file'),('etc/init.d/ipmistack','file'),('lib/arm-linux-gnueabi','dir')]:
            checks.append(check_path('目标镜像',image/name,kind,'请确认已构建对应固件并生成 ImageTree。只有独立工具链时可改用通用 GCC 配置。'))
        return checked(checks,kind='ami',prj=prj,label='旧版 AMI 配置' if manual else '未配置旧版 AMI 工程',
                       project=str(project),source=str(source),prefix=str(prefix),target=TARGET,
                       config_path=str(cfg),config=config,manual=manual)
    except (ValueError,OSError) as exc:
        if isinstance(exc,json.JSONDecodeError):
            message='JSON 格式错误，第 %d 行第 %d 列。'%(exc.lineno,exc.colno)
        elif type(exc) is ValueError:
            message=str(exc)
        else:
            message='无法读取配置，请检查文件权限和 UTF-8 编码。'
        return dict(kind='invalid',label='工具链配置异常',target='待配置',config_path=str(cfg),
                    config=config,manual=True,ready=False,error=message,checks=[],missing=['toolchains.json'])


def arm_header(text,linked):
    if (not all(k in text for k in ('ELF32','little endian','Version5 EABI'))
            or not re.search(r'Machine:\s+ARM\b',text) or 'hard-float' in text
            or (linked and 'soft-float ABI' not in text)):
        raise ValueError('工具产物与 ARM ELF32 小端 EABI5 软浮点要求不符')


def intact(folder,record):
    return all((folder/name).is_file() and not (folder/name).is_symlink()
               and digest(folder/name)==record['hashes'].get(name) for name in OUTPUTS)


def compile_libs(profile,folder):
    if profile.get('kind')=='generic':
        import toolchains_generic
        return toolchains_generic.compile_libs(profile,folder)
    source=Path(profile['source'])
    project=Path(profile['project'])
    image=project/'workspace/Build/output/ImageTree'
    prefix=Path(profile['prefix'])
    tools={n:prefix/(TARGET+'-'+n) for n in TOOLS}
    env=dict(PATH=str(prefix)+':/usr/bin:/bin',LC_ALL='C',HOME=str(folder),TMPDIR=str(folder))
    def run(tool,*args):
        with (folder/'build.log').open('a') as log:
            print(tool,*args,file=log,flush=True)
            result=subprocess.run([tools[tool],*args],env=env,cwd=folder,timeout=60,
                                  stdout=subprocess.PIPE,stderr=log,check=True)
        return result.stdout.decode('utf8','replace').strip()
    if run('gcc','-dumpmachine')!=TARGET:
        raise ValueError('工具链目标不匹配')
    version=run('gcc','-dumpfullversion')
    reference=image/'usr/local/bin/IPMIMain'
    arm_header(run('readelf','-h',reference),True)
    PRJ=profile['prj']
    prj=project/'configs'/PRJ
    if (image/'info'/PRJ).is_file() and digest(prj)!=digest(image/'info'/PRJ):
        raise ValueError('工程 PRJ 与镜像不一致')
    hashes={n:digest(source/n) for n in SOURCES}
    for n in SOURCES:
        shutil.copyfile(source/n,folder/n)
        if digest(folder/n)!=hashes[n]:
            raise ValueError('源码复制期间发生变化')
    flags=FLAGS+['-fdebug-prefix-map='+str(folder)+'=.']
    for src in SOURCES[:2]:
        run('gcc',*flags,'-c',src,'-o',src[:-2]+'.o')
    run('gcc',*flags,'-DMLEAK_COMPILE_IN=1','-c','mleak.c','-o','wrap.o')
    run('gcc','-shared','-Wl,-z,defs','-o',LIBS[0],'mleak.o','mleak_web.o','-ldl','-lpthread')
    for n,obj in [(LIBS[1],'mleak.o'),(LIBS[2],'wrap.o')]:
        run('ar','rcsD',n,obj,'mleak_web.o')
        if run('ar','t',n).splitlines()!=[obj,'mleak_web.o']:
            raise ValueError('静态库成员校验失败')
        for member in (obj,'mleak_web.o'):
            arm_header(run('readelf','-h',member),False)
    for n in LIBS:
        args=['-D'] if n==LIBS[0] else []
        symbols={line.split()[-1] for line in run('nm',*args,'-g','--defined-only',n).splitlines() if line.strip()}
        required={'malloc','calloc','free','realloc','mleak_report_live','mleak_report_stats'}
        if n==LIBS[2]:
            required.update('__wrap_'+k for k in ('malloc','calloc','realloc','free','posix_memalign'))
        if not required<=symbols:
            raise ValueError('库导出符号不完整')
    elf=run('readelf','-h',LIBS[0])
    arm_header(elf,True)
    if not re.search(r'Type:\s+DYN',elf):
        raise ValueError('动态库类型不匹配')
    deps=re.findall(r'NEEDED.*?\[(.*?)\]',run('readelf','-d',LIBS[0]))
    versions=run('readelf','-V',LIBS[0])
    for dep in deps:
        if not re.fullmatch(r'[\w.-]+',dep):
            raise ValueError('依赖库名异常')
        lib=image/'lib/arm-linux-gnueabi'/dep
        if not lib.is_file() or image.resolve() not in lib.resolve().parents:
            raise ValueError('目标镜像缺少 '+dep)
        provided=set(re.findall(r'Name: (GLIBC_[\d.]+)',run('readelf','-V',lib)))
        section=versions.split('File: '+dep+' ',1)[-1].split('File:',1)[0]
        needed=set(re.findall(r'Name: (GLIBC_[\d.]+)',section))
        if not needed<=provided:
            raise ValueError('目标镜像 GLIBC 版本不匹配 '+dep)
    runtime_paths=['/usr/local/bin/IPMIMain','/etc/init.d/ipmistack']+['/lib/arm-linux-gnueabi/'+dep for dep in deps]
    runtime_hashes={name:digest(image/name.lstrip('/')) for name in runtime_paths}
    manifest=dict(profile_kind='ami',adapter='ami-ipmimain-v1',runtime_hashes=runtime_hashes,id=folder.name,compiler=version,target=TARGET,abi='ELF32 ARM EABI5 soft-float',
                  sources=hashes,source_id=hashlib.sha256(json.dumps(hashes,sort_keys=True).encode()).hexdigest(),
                  compiler_sha256=digest(tools['gcc']),prj_sha256=digest(prj),reference_sha256=digest(reference),
                  dependencies=deps,glibc=sorted(set(re.findall(r'Name: (GLIBC_[\d.]+)',versions))),
                  flags=FLAGS,artifacts={n:digest(folder/n) for n in LIBS+('mleak.h',)})
    profiles={'ami-ipmimain-v1':runtime_hashes}
    mctp_paths=['/usr/local/bin/MCTPMain','/etc/init.d/mctpstack']+runtime_paths[2:]
    if all((image/name.lstrip('/')).is_file() for name in mctp_paths):
        arm_header(run('readelf','-h',image/'usr/local/bin/MCTPMain'),True)
        profiles['ami-mctpmain-v1']={name:digest(image/name.lstrip('/')) for name in mctp_paths}
    manifest.update(runtime_profiles=profiles,adapters=list(profiles))
    manifest.update(profile.get('platform',{}))
    (folder/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
    (folder/'SHA256SUMS').write_text(''.join(digest(folder/n)+'  '+n+'\n' for n in OUTPUTS[:-2]))
    with tarfile.open(folder/'mleak.tar.gz','w:gz') as archive:
        for n in OUTPUTS[:-1]:
            archive.add(folder/n,arcname=n)
    return dict(manifest=manifest,hashes={n:digest(folder/n) for n in OUTPUTS})


def build(home,config):
    tag=time.strftime('%Y%m%d-%H%M%S')+'-'+secrets.token_hex(3)
    folder=home/'mleak-builds'/tag
    folder.mkdir(parents=True,mode=0o700)
    record=dict(id=tag,stamp=int(time.time()),ok=False,**config.get("platform",{}))
    try:
        record.update(compile_libs(config,folder))
        record['ok']=True
    except (OSError,ValueError,subprocess.SubprocessError) as exc:
        record['error']=str(exc) if isinstance(exc,ValueError) else '构建失败，请检查服务器上的 build.log'
        with (folder/'build.log').open('a') as log:
            print(exc,file=log)
    (folder/'record.json').write_text(json.dumps(record))
    return record


def lookup(home,tag):
    if not isinstance(tag,str) or not re.fullmatch(r'\d{8}-\d{6}-[a-f0-9]{6}',tag):
        raise ValueError('请选择有效版本')
    folder=home/'mleak-builds'/tag
    if folder.is_symlink() or not (folder/'record.json').is_file():
        raise ValueError('请选择已有版本')
    record=json.loads((folder/'record.json').read_text())
    if not record['ok'] or not intact(folder,record):
        raise ValueError('文件校验未通过，已阻止下载')
    return folder,record


def build_records(parent):
    records=[]
    if parent.is_symlink():
        return records
    for path in sorted(parent.glob('*/record.json'),reverse=True):
        if path.is_symlink() or path.parent.is_symlink():
            continue
        try:
            record=json.loads(path.read_text())
            if isinstance(record,dict) and record.get('id')==path.parent.name:
                records.append(record)
        except (OSError,ValueError):
            continue
    return records


def version_blocks(manager):
    """Only expose display labels, never session details or confirmation tickets."""
    blocks={}
    if manager is None:
        return {None:['调试记录暂不可用']}
    phases={'debug':'调试记录引用','running':'调试操作进行中','unknown':'调试状态待核验'}
    with manager.database() as db:
        devices=dict(db.execute('SELECT id,ip FROM devices'))
        def label(uid):
            return devices.get(uid) or '设备 #'+str(uid)
        if manager.storage_faults:
            blocks[None]=['调试记录存储异常，请先核对设备状态']
        for uid,tag in manager.build_refs.copy().items():
            blocks.setdefault(tag,[]).append(label(uid)+' · 调试操作正在使用构建版本' if tag else
                                             label(uid)+' · 在途操作关联版本待核验')
        for table in ('realdebug','realdebug_mctp'):
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
                continue
            for uid,raw in db.execute('SELECT device,state FROM '+table):
                state=json.loads(raw)
                tag=state.get('build')
                phase=state.get('phase')
                if tag:
                    blocks.setdefault(tag,[]).append(label(uid)+' · '+phases.get(phase,'保留调试引用'))
                elif phase!='normal':
                    blocks.setdefault(None,[]).append(label(uid)+' · 关联版本待核验，暂时保护所有版本')
            for uid,raw,expiry in db.execute('SELECT device,payload,expires FROM '+table+'_tickets WHERE used=0 AND expires>=?',(int(time.time()),)):
                tag=json.loads(raw).get('build')
                if tag:
                    until=time.strftime('%H:%M:%S',time.localtime(expiry))
                    blocks.setdefault(tag,[]).append(label(uid)+' · 预检待确认，'+until+' 到期')
    return blocks


def blocked_by(blocks,tag):
    return blocks.get(None,[])+blocks.get(tag,[])


def move_version(home,data,manager):
    tag=data.get('id')
    if set(data)!={'op','id','confirm'} or data.get('confirm')!='确认':
        raise ValueError('请先确认版本操作')
    if not isinstance(tag,str) or not re.fullmatch(r'[0-9]{8}-[0-9]{6}-[a-f0-9]{6}',tag):
        raise ValueError('请选择有效版本')
    src,dst=home/'mleak-builds',home/'mleak-trash'
    if data['op']=='restore':
        src,dst=dst,src
    folder=src/tag
    record=folder/'record.json'
    if busy or manager is None:
        raise ValueError('请等待构建结束后重试')
    # Serialize the reference check and rename with admission of device operations.
    with manager.live_lock:
        if manager.storage_faults:
            raise ValueError('调试记录存储异常，请先核对设备状态')
        try:
            if (src.is_symlink() or dst.is_symlink() or folder.is_symlink() or
                    record.is_symlink() or not record.is_file() or json.loads(record.read_text()).get('id')!=tag):
                raise ValueError('请选择已有版本')
            if data['op']=='delete':
                reasons=blocked_by(version_blocks(manager),tag)
                if reasons:
                    raise ValueError('请先处理版本引用，无法删除。'+'、'.join(reasons))
            dst.mkdir(mode=0o700,exist_ok=True)
            if os.path.lexists(dst/tag):
                raise ValueError('目标版本已存在，未覆盖')
            folder.rename(dst/tag)
        except (OSError,AttributeError,json.JSONDecodeError) as exc:
            raise ValueError('请检查版本记录与目录权限，操作未完成') from exc
    return dict(ok=True,id=tag)


def trash_snapshot(folder):
    import stat
    allowed=set(SOURCES+OUTPUTS+('record.json','build.log','mleak.o','mleak_web.o','wrap.o'))
    if (not re.fullmatch(r'[0-9]{8}-[0-9]{6}-[a-f0-9]{6}',folder.name)
            or folder.parent.is_symlink() or folder.is_symlink() or not folder.is_dir()
            or os.path.ismount(folder)):
        raise ValueError('请检查回收站版本目录')
    info=folder.stat()
    entries=[(folder.name,info.st_dev,info.st_ino,info.st_ctime_ns)]
    size=info.st_blocks*512
    for path in sorted(folder.iterdir()):
        item=path.lstat()
        if (path.name not in allowed or not stat.S_ISREG(item.st_mode)
                or item.st_dev!=info.st_dev or item.st_nlink!=1):
            raise ValueError('请检查回收站中的非构建文件，已阻止永久删除')
        entries.append((path.name,item.st_ino,item.st_size,item.st_ctime_ns,item.st_mtime_ns))
        size+=item.st_blocks*512
    record=json.loads((folder/'record.json').read_text())
    if not isinstance(record,dict) or record.get('id')!=folder.name:
        raise ValueError('请核对回收站中的构建记录')
    return dict(bytes=size,revision=hashlib.sha256(json.dumps(entries).encode()).hexdigest())


def purge_versions(home,data,manager):
    versions=data.get('versions')
    if set(data)!={'op','versions','confirm'} or data.get('confirm')!='确认':
        raise ValueError('请输入“确认”后再执行永久删除')
    if (not isinstance(versions,dict) or not versions or
            (data['op']=='purge' and len(versions)!=1) or
            any(not re.fullmatch(r'[0-9]{8}-[0-9]{6}-[a-f0-9]{6}',tag) for tag in versions)):
        raise ValueError('请选择有效的回收站版本')
    parent=home/'mleak-trash'
    if busy or manager is None:
        raise ValueError('请等待构建结束后重试')
    if parent.is_symlink() or not parent.is_dir() or not shutil.rmtree.avoids_symlink_attacks:
        raise ValueError('请检查回收站目录及系统支持')
    removed=[]
    with manager.live_lock:
        if manager.storage_faults:
            raise ValueError('调试记录存储异常，请先核对设备状态')
        try:
            if data['op']=='emptyTrash' and set(versions)!={p.name for p in parent.iterdir()}:
                raise ValueError('回收站内容已变化或有异常文件，请刷新后重新确认')
            blocks=version_blocks(manager)
            # Validate the entire selection before removing the first version.
            for tag,revision in versions.items():
                if blocked_by(blocks,tag):
                    raise ValueError('设备仍引用版本 '+tag+'，已阻止永久删除')
                if trash_snapshot(parent/tag)['revision']!=revision:
                    raise ValueError('版本内容已变化，请刷新后重新确认')
            for tag in versions:
                shutil.rmtree(parent/tag)
                removed.append(tag)
        except (OSError,AttributeError,TypeError,json.JSONDecodeError) as exc:
            raise ValueError('操作未完成，已删除 %d 个版本，请刷新核对回收站'%len(removed)) from exc
    return dict(removed=removed)


async def handle(data,home,manager=None):
    global busy,last_start
    op=data.get('op')
    import toolchain_profiles as profiles
    if op=='scan' and set(data)=={'op'}:
        return await asyncio.get_running_loop().run_in_executor(None,profiles.scan,home)
    if ((op=='saveTool' and set(data) in ({'op','prefix','name'},{'op','prefix','name','id','revision'})) or
            (op=='removeTool' and set(data)=={'op','id','revision','confirm'})):
        if busy:
            raise ValueError('正在编译，请稍后编辑')
        return await asyncio.get_running_loop().run_in_executor(None,profiles.change,home,data)
    if op=='list' and set(data)<={'op','catalog'}:
        versions=build_records(home/'mleak-builds')
        try:
            if manager is None:
                blocks=version_blocks(None)
            else:
                with manager.live_lock:
                    blocks=version_blocks(manager)
        except (ValueError,TypeError,AttributeError):
            blocks={None:['调试记录异常，暂时保护所有版本']}
        for record in versions:
            record['blocked']=blocked_by(blocks,record['id'])
        trash=build_records(home/'mleak-trash')
        for record in trash:
            record['blocked']=blocked_by(blocks,record['id'])
            try:
                record.update(trash_snapshot(home/'mleak-trash'/record['id']))
            except (OSError,ValueError):
                record.update(bytes=None,revision=None)
                record['blocked'].append('目录或文件异常，请管理员核对')
        catalog=(await asyncio.get_running_loop().run_in_executor(None,profiles.inventory,home)
                 if data.get('catalog') else dict(profile=profile(home)))
        return dict(busy=busy,versions=versions,trash=trash,**catalog)
    if op in ('purge','emptyTrash'):
        return purge_versions(home,data,manager)
    if op in ('delete','restore'):
        return move_version(home,data,manager)
    if op=='verify' and set(data)=={'op','id'}:
        return lookup(home,data['id'])[1]
    if op!='build' or set(data)!={'op','id','revision'}:
        raise ValueError('请选择已登记的工具链')
    if busy or (last_start is not None and time.monotonic()-last_start<30):
        raise ValueError('请等待当前构建结束，同一服务器每 30 秒最多启动一次')
    if shutil.disk_usage(home).free<2*1024**3:
        raise ValueError('请确保磁盘剩余空间至少 2 GiB')
    busy=True
    try:
        config=await asyncio.get_running_loop().run_in_executor(None,profiles.build_config,home,data)
        if not config['ready']:
            raise ValueError('请检查编译器和 mleak 源码')
        last_start=time.monotonic()
        return await asyncio.get_running_loop().run_in_executor(None,build,home,config)
    finally:
        busy=False


def handlers(base,home):
    class Download(base):
        def get(self,tag):
            try:
                folder,record=lookup(home,tag)
                payload=(folder/'mleak.tar.gz').read_bytes()
                if hashlib.sha256(payload).hexdigest()!=record['hashes']['mleak.tar.gz']:
                    raise ValueError
            except (ValueError,OSError,KeyError):
                raise web.HTTPError(409)
            self.set_header('Content-Type','application/gzip')
            self.set_header('Content-Disposition','attachment; filename="mleak-'+tag+'.tar.gz"')
            self.finish(payload)
    import sdk_import
    return [(r'/sdk-upload',sdk_import.handler(base,home)),(r'/mleak-build/([0-9a-f-]+)',Download)]
