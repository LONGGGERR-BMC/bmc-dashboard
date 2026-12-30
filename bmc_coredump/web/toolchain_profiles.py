"""Local GCC inventory. SDK identities include the sysroot and all tool binaries."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import threading
from itertools import islice

import toolchains as tc
from site_config import SITE

LOCK=threading.Lock()
MAX_TOOLS=64
FILE='gcc-inventory.json'


def roots():
    return list(map(Path,SITE['project_roots'])),list(map(Path,SITE['sdk_roots']))


def arch(value):
    cpu=value.lower().split('-')[0]
    if cpu in ('arm64','aarch64'):
        return 'arm64'
    if cpu.startswith('arm'):
        return 'arm'
    if cpu in ('x86_64','amd64'):
        return 'x86_64'
    if re.fullmatch('i[3-6]86',cpu):
        return 'x86'
    return ''


def paths(home):
    code,sdks=roots()
    return code,sdks+[home/'approved-sdks']


def sdk_root(home,prefix):
    if (not isinstance(prefix,str) or len(prefix)>1024 or not prefix.startswith('/') or
            re.search(r'[:\x00-\x1f]',prefix) or '..' in Path(prefix).parts or
            not re.fullmatch(r'(?:[\w.+-]+-)?',prefix.rsplit('/',1)[1])):
        raise ValueError('请填写可信目录中的 GCC 绝对前缀，以 - 或 / 结尾')
    gcc=Path(prefix+'gcc')
    folder=gcc.parent.parent
    code,sdks=paths(home)
    if gcc.parent.name!='bin':
        raise ValueError('工具链需包含 bin 目录')
    accepted=any(folder==base or base in folder.parents for base in sdks)
    for base in code:
        if base in folder.parents:
            parts=folder.relative_to(base).parts
            accepted=accepted or (len(parts) in (4,5) and parts[-3:-1]==('workspace','tools'))
    if not accepted or folder.resolve()!=folder:
        raise ValueError('请将工具链放在可信目录，不能使用目录链接')
    for tool in tc.TOOLS:
        f=Path(prefix+tool)
        if folder not in f.resolve().parents or not f.is_file() or not os.access(f,os.X_OK):
            raise ValueError('工具缺失或不可执行 '+tool)
    return folder


def fingerprint(folder,prefix):
    digest=hashlib.sha256(Path(prefix+'gcc').name.encode())
    total=count=0
    for base,dirs,files in os.walk(folder,onerror=raise_io):
        dirs.sort()
        for name in sorted(dirs+files):
            path=Path(base)/name
            info=path.lstat()
            count+=1
            if count>100000:
                raise ValueError('SDK 文件数量超限')
            key=str(path.relative_to(folder))
            if stat.S_ISLNK(info.st_mode):
                value=['link',os.readlink(path)]
            elif stat.S_ISDIR(info.st_mode):
                continue
            elif stat.S_ISREG(info.st_mode):
                total+=info.st_size
                if total>4*1024**3:
                    raise ValueError('SDK 超过 4 GiB')
                h=hashlib.sha256()
                with path.open('rb') as f:
                    for buf in iter(lambda:f.read(1024*1024),b''):
                        h.update(buf)
                value=['file',h.hexdigest()]
            else:
                raise ValueError('SDK 含特殊文件')
            digest.update(json.dumps([key,value]).encode())
    return digest.hexdigest()


def raise_io(exc):
    raise exc


def inspect(home,prefix):
    root=sdk_root(home,prefix)
    digest=fingerprint(root,prefix)
    def query(flag):
        try:
            result=subprocess.run([prefix+'gcc',flag],cwd=root,timeout=5,check=True,
                env={'PATH':'/usr/bin:/bin','LC_ALL':'C'},stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        except (OSError,subprocess.SubprocessError):
            raise ValueError('无法读取 GCC 版本或目标架构')
        text=result.stdout.decode('ascii','replace').strip()
        if not re.fullmatch(r'[\w.+-]{1,120}',text):
            raise ValueError('GCC 返回内容不可识别')
        return text
    return dict(digest=digest,target=query('-dumpmachine'),version=query('-dumpfullversion'))


def directories(root):
    if root.is_symlink() or not root.is_dir():
        return []
    return sorted(d for d in islice(root.iterdir(),512) if not d.name.startswith('.')
                  and not d.is_symlink() and d.is_dir())[:128]


def candidates(home):
    code,sdks=paths(home)
    folders=[]
    for root in sdks:
        folders.extend([root,*directories(root)])
        for child in directories(root):
            if not (child/'bin').is_dir():
                folders.extend(directories(child))
    for root in code:
        for child in directories(root):
            for parent in [child,*directories(child)]:
                folders.extend(directories(parent/'workspace/tools'))
    for folder in folders:
        bindir=folder/'bin'
        if bindir.is_symlink() or not bindir.is_dir():
            continue
        for f in sorted(islice(bindir.glob('*gcc'),64)):
            if f.name=='gcc' or f.name.endswith('-gcc'):
                yield str(f)[:-3]


def read(home):
    f=home/FILE
    return json.loads(f.read_text()) if f.exists() else dict(tools={},hidden=[])


def write(home,db):
    tmp=home/('gcc-'+secrets.token_hex(8)+'.tmp')
    with tmp.open('x') as out:
        json.dump(db,out,ensure_ascii=False,indent=2)
    tmp.replace(home/FILE)


def revision(t):
    return hashlib.sha256(json.dumps(t,sort_keys=True).encode()).hexdigest()[:20]


def scan(home):
    with LOCK:
        db=read(home)
        tools=db['tools']
        found={}
        observed={}
        warnings=[]
        added=duplicates=0
        for index,prefix in enumerate(candidates(home)):
            if index>=128:
                warnings.append('已达到单次扫描上限')
                break
            try:
                meta=inspect(home,prefix)
            except (ValueError,OSError,RuntimeError) as e:
                warnings.append(prefix+' · '+(str(e) if isinstance(e,ValueError) else '目录不可读'))
                continue
            digest=meta['digest']
            observed[prefix]=digest
            if digest in db['hidden']:
                continue
            if digest in found:
                duplicates+=1
                found[digest]['paths'].append(prefix)
            else:
                found[digest]=dict(meta,paths=[prefix])
        existing={t['digest']:t for t in tools.values()}
        for digest,t in found.items():
            if digest in existing:
                old=existing[digest]
                old['paths']=list(dict.fromkeys(old['paths']+t['paths']))
            elif len(tools)<MAX_TOOLS:
                name=t['target']+' · '+t['version']
                if any(v['name']==name for v in tools.values()):
                    name+=' · '+digest[:8]
                tools[secrets.token_hex(8)]=dict(t,name=name)
                added+=1
            else:
                warnings.append('最多保存 64 套工具链')
        for t in tools.values():
            stale=set(t.get('stale',[]))
            for path in t['paths']:
                if path in observed:
                    if observed[path]==t['digest']:
                        stale.discard(path)
                    else:
                        stale.add(path)
            t['stale']=sorted(stale)
        write(home,db)
        return dict(added=added,duplicates=duplicates,warnings=warnings[:10])


def checked(db,data):
    uid=data.get('id')
    t=db['tools'].get(uid) if isinstance(uid,str) else None
    if not t or data.get('revision')!=revision(t):
        raise ValueError('工具链已更新或不存在，请刷新')
    return t


def change(home,data):
    with LOCK:
        db=read(home)
        uid=data.get('id')
        old=checked(db,data) if 'id' in data else None
        if data['op']=='removeTool':
            if not old or data.get('confirm')!='确认':
                raise ValueError('请确认删除工具链登记')
            db['hidden'].append(old['digest'])
            db['tools'].pop(uid)
        else:
            name=data.get('name')
            if not isinstance(name,str) or not 1<=len(name.strip())<=80:
                raise ValueError('请填写工具链名称')
            prefix=data.get('prefix')
            meta=inspect(home,prefix)
            if any((v['digest']==meta['digest'] or v['name']==name.strip()) for k,v in db['tools'].items() if k!=uid):
                raise ValueError('已存在相同工具链或名称，请使用已有记录')
            if not old and len(db['tools'])>=MAX_TOOLS:
                raise ValueError('最多保存 64 套工具链')
            same=old and old['digest']==meta['digest']
            if old and not same:
                db['hidden'].append(old['digest'])
            copies=old['paths'] if same else []
            db['hidden']=[h for h in db['hidden'] if h!=meta['digest']]
            uid=uid or secrets.token_hex(8)
            db['tools'][uid]=dict(meta,name=name.strip(),paths=list(dict.fromkeys([prefix,*copies])),
                                  stale=[p for p in (old.get('stale',[]) if same else []) if p!=prefix])
            for key,other in db['tools'].items():
                if key!=uid and prefix in other['paths']:
                    other['stale']=sorted(set(other.get('stale',[]))|{prefix})
        write(home,db)
        return dict(id=uid)


def source():
    return Path(SITE['mleak_source'])


def inventory(home):
    import sdk_import
    report={}
    if not (home/FILE).exists():
        report=scan(home)
    tools=[]
    for uid,t in read(home)['tools'].items():
        good=[]
        for path in t['paths']:
            if path in t.get('stale',[]):
                continue
            try:
                sdk_root(home,path)
                good.append(path)
            except (ValueError,OSError,RuntimeError):
                pass
        tools.append(dict(t,id=uid,revision=revision(t),ready=bool(good),arch=arch(t['target']),
                          prefix=(good or t['paths'])[0]))
    checks=[tc.check_path('源码',source()/n,'file','请补齐源码') for n in tc.SOURCES]
    return dict(tools=tools,source=str(source()),missing=[Path(c['path']).name for c in checks if not c['ok']],
                roots=[str(d) for d in roots()[1]],uploads=sdk_import.pending(home),report=report)


def build_config(home,data):
    with LOCK:
        t=checked(read(home),data)
        for prefix in t['paths']:
            if prefix in t.get('stale',[]):
                continue
            try:
                meta=inspect(home,prefix)
            except (OSError,ValueError,RuntimeError):
                continue
            if meta['digest']==t['digest']:
                break
        else:
            raise ValueError('工具链缺失或内容已改变，请重新扫描')
        checks=tc.common_checks(source(),prefix)
        return tc.checked(checks,source=str(source()),kind='generic',standalone=True,compiler_prefix=prefix,
                          platform=dict(tool_id=data['id'],tool_name=t['name'],sdk_sha256=t['digest'],
                                        profile_revision=data['revision']))
