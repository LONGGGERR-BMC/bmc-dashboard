"""Data-only archive indexes and offline Core import tickets."""
import io
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import threading
import time

if __name__=='__main__':
    sys.path.insert(0,'/kit')
import collector as c
import paired_symbols

LOCK=threading.Lock()
EXT=('.c','.cc','.cpp','.cxx','.h','.hpp','.S','.rs','.go')


def entries(path):
    budget=8*c.LIMIT
    for i,(name,size,reader) in enumerate(paired_symbols.members(path)):
        p=Path(name)
        budget-=size
        if i>=30000 or budget<0 or len(name)>1024 or p.is_absolute() or '..' in p.parts or '\\' in name:
            raise ValueError('资料包路径或大小异常')
        yield p,size,reader


def index(path,kind):
    from elftools.elf.elffile import ELFFile
    items=[]
    for p,size,reader in entries(path):
        if kind=='source':
            if p.suffix in EXT and 0<size<=4*c.MIB:
                items.append(str(p))
            continue
        parts=p.parts
        start=next((i for i,v in enumerate(parts) if v in ('lib','lib32','lib64','usr','bin','sbin')),None)
        if start is None or not 52<=size<=c.LIMIT:
            continue
        with reader() as f:
            h=f.read(20)
            if h[:4]!=b'\x7fELF':
                continue
            elf=ELFFile(io.BytesIO(h+f.read(size-20)))
            if elf['e_type'] not in ('ET_EXEC','ET_DYN'):
                continue
            note=elf.get_section_by_name('.note.gnu.build-id')
            bid=next((n['n_desc'] for n in note.iter_notes() if n['n_type']=='NT_GNU_BUILD_ID'),'') if note else ''
            debug=any(elf.get_section_by_name(n) is not None for n in ('.debug_info','.zdebug_info'))
            items.append(['/'.join(parts[start:]),int.from_bytes(h[18:20],'little' if h[5]==1 else 'big'),h[4],h[5],bid,debug])
    if not items:
        raise ValueError('未发现可用文件')
    return items


def snippets(path,frames,prefix="",trusted=None):
    # Never unpack or build source uploads. Only unique suffix matches are displayed.
    wanted={}
    for i,f in enumerate(frames):
        name,_,line=f.get('location','').rpartition(':')
        if not f.get('source') and name and re.fullmatch('[1-9][0-9]{0,6}',line):
            wanted.setdefault(Path(name).name,[]).append((i,name,int(line)))
    found={}
    for p,size,reader in entries(path):
        if prefix and not str(p).startswith(prefix+'/'):
            continue
        if p.name not in wanted or p.suffix not in EXT or size>4*c.MIB:
            continue
        with reader() as stream:
            import hashlib
            content=stream.read(size)
            lines=content.decode(errors='replace').splitlines()
            digest=hashlib.sha256(content).hexdigest()
            relative=str(p)[len(prefix)+1:] if prefix else str(p)
            expected=(trusted or {}).get(relative)
        for i,name,n in wanted[p.name]:
            normalized=name.lstrip('/')
            if '/' in normalized and not (normalized==relative or normalized.endswith('/'+relative)):
                continue
            if expected and expected!=digest:
                frames[i]['source']='源码 SHA256 与服务器版本索引不一致，已拦截'
                found[i]=None
            elif i in found:
                found[i]=None
            elif n<=len(lines):
                text='\n'.join(('▶' if j==n else ' ')+str(j)+'  '+lines[j-1][:220]
                               for j in range(max(1,n-3),min(len(lines),n+3)+1))
                proof='索引文件 SHA256 一致，帧归属待核实' if expected else '路径或文件名匹配，版本未核实'
                found[i]='上传源码 · '+proof+'\n'+relative+'\n'+text
            else:
                found[i]=None
    count=0
    for i,text in found.items():
        if text and count<256:
            frames[i]['source']=text
            count+=1
    return count


def choose(packs,meta):
    key=[(meta.get('executable') or '').lstrip('/'),meta['machine'],meta['bits']//32,
         1 if meta['endian']=='little' else 2]
    hits=[p['digest'] for p in packs if any(item[:4]==key for item in p['items'])]
    if len(hits)>1:
        raise ValueError('多个符号包与主程序路径及架构相符，请选择具体版本')
    return hits[0] if hits else ''


def schema(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS capture_bin(id INTEGER PRIMARY KEY,removed INTEGER);
    CREATE TABLE IF NOT EXISTS materials(kind TEXT,digest TEXT,name TEXT,stamp INTEGER,
       size INTEGER,items TEXT,hidden INTEGER DEFAULT 0,PRIMARY KEY(kind,digest));
    CREATE TABLE IF NOT EXISTS imports(token TEXT PRIMARY KEY,stamp INTEGER,artifact TEXT,
       name TEXT,digest TEXT,meta TEXT,checked TEXT);
    """)


def pack(home,kind,digest):
    from core_analysis import symbol_path
    p=symbol_path(home,digest)
    return p if kind=='symbols' else home/'source-packs'/p.name


def register(engine,path,name,kind):
    digest=c.checksum(path)
    with engine.db() as db:
        old=db.execute('SELECT items FROM materials WHERE kind=? AND digest=?',(kind,digest)).fetchone()
    if old:
        items=old[0]
    else:
        cmd=['/usr/bin/bwrap','--unshare-all','--die-with-parent','--new-session',
             '--ro-bind','/usr','/usr','--symlink','usr/lib','/lib','--symlink','usr/lib64','/lib64',
             '--dev','/dev','--ro-bind',str(path),'/data']
        for file in ('materials.py','paired_symbols.py','collector.py','site_config.py'):
            cmd+=['--ro-bind',str(Path(__file__).parent.resolve()/file),'/kit/'+file]
        run=subprocess.run(cmd+['/usr/bin/python3','-IB','/kit/materials.py',kind],
                           capture_output=True,timeout=300,env={'PATH':'/usr/bin:/bin','HOME':'/tmp','LANG':'C.UTF-8'})
        if run.returncode or len(run.stdout)>32*c.MIB:
            raise ValueError('无法建立索引，请检查压缩包格式、目录结构和文件类型')
        items=run.stdout.decode()
    dst=pack(engine.home,kind,digest)
    dst.parent.mkdir(exist_ok=True,mode=0o700)
    try:
        os.link(path,dst)
    except FileExistsError:
        if dst.is_symlink() or c.checksum(dst)!=digest:
            raise ValueError('历史资料摘要不匹配')
    with engine.db() as db:
        db.execute('INSERT OR REPLACE INTO materials VALUES(?,?,?,?,?,?,0)',
                   (kind,digest,name,int(time.time()),path.stat().st_size,items))
    return dict(sha256=digest,count=len(json.loads(items)),reused=bool(old))


def stage(engine,path,name):
    import tempfile
    # A failed unpack or interrupted finalization must be retryable.
    dest=Path(tempfile.mkdtemp(dir=path.parent))/'core'
    core=c.unpack(path,dest)
    meta=c.inspect_core(core)
    with core.open('rb') as f:
        h=f.read(64)
    endian='little' if h[5]==1 else 'big'
    flags=int.from_bytes(h[36:40] if h[4]==1 else h[48:52],endian)
    meta.update(abi=(('EABI '+str(flags>>24) if flags>>24 else 'Core 未声明 ABI') if meta['arch']=='ARM' else 'ELF OSABI '+str(h[7])) ,bits=h[4]*32,endian=endian,machine=int.from_bytes(h[18:20],endian))
    token=secrets.token_hex(24)
    with engine.db() as db:
        db.execute('INSERT INTO imports VALUES(?,?,?,?,?,?,NULL)',
                   (token,int(time.time()),str(path),name,c.checksum(core),json.dumps(meta)))
    return dict(token=token)


def inventory(engine):
    import toolchain_profiles as tp
    with engine.db() as db:
        rows=[]
        for row in db.execute('SELECT * FROM materials ORDER BY stamp DESC'):
            r=dict(row)
            items=json.loads(r.pop('items'))
            r['count']=len(items)
            if r['kind']=='symbols':
                r.update(debug=sum(x[5] for x in items),ids=sum(bool(x[4]) for x in items),
                         arch=sorted(set('%s · %d 位'%({40:'ARM',183:'AArch64',62:'x86_64',3:'x86',8:'MIPS',243:'RISC-V',20:'PowerPC',21:'PowerPC64'}.get(x[1],x[1]),x[2]*32) for x in items)))
            key='symbol_sha' if r['kind']=='symbols' else 'source_sha'
            r['uses']=[x[0] for x in db.execute('SELECT id FROM captures WHERE json_extract(meta,?)=? ORDER BY id DESC',('$.'+key,r['digest']))]
            rows.append(r)
    tools=[dict(id=k,name=t['name'],target=t['target'],version=t['version']) for k,t in tp.read(engine.home)['tools'].items()]
    with engine.db() as db:
        captures=[dict(x) for x in db.execute('''SELECT c.id,c.source,c.bytes,c.stamp,b.removed
              FROM captures c LEFT JOIN capture_bin b ON c.id=b.id ORDER BY c.id DESC''')]
    import sdk_import
    return dict(rows=rows,tools=tools,captures=captures,sdks=sdk_import.pending(engine.home))


def command(engine,data):
    import core_analysis as ca
    op=data['op']
    if op=='list':
        return inventory(engine)
    if op in ('binCore','restoreCore'):
        uid=data['id']
        if type(uid)!=int or data.get('confirm')!='确认':
            raise ValueError('请确认现场编号和操作')
        with engine.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute('SELECT 1 FROM captures WHERE id=?',(uid,)).fetchone():
                raise ValueError('现场不存在')
            if op=='binCore':
                if db.execute("SELECT 1 FROM analyses WHERE capture=? AND state IN ('queued','running')",(uid,)).fetchone():
                    raise ValueError('请等待当前解析完成')
                db.execute('INSERT OR IGNORE INTO capture_bin VALUES(?,?)',(uid,int(time.time())))
            else:
                db.execute('DELETE FROM capture_bin WHERE id=?',(uid,))
        return dict(ok=True)
    if op in ('hide','restore','detail'):
        key=(data['kind'],data['digest'])
        with engine.db() as db:
            row=db.execute('SELECT items FROM materials WHERE kind=? AND digest=?',key).fetchone()
            if not row:
                raise ValueError('未找到资料')
            if op=='detail':
                q=str(data.get('q','')).lower()
                hits=[x for x in json.loads(row[0]) if q in str(x).lower()]
                return dict(count=len(hits),items=hits[:100])
            if data.get('confirm')!='确认':
                raise ValueError('请确认操作')
            db.execute('UPDATE materials SET hidden=? WHERE kind=? AND digest=?',(int(op=='hide'),*key))
        return dict(ok=True)
    if op not in ('check','start') or not LOCK.acquire(False):
        raise ValueError('其他检查正在进行，请稍后重试')
    try:
        with engine.db() as db:
            row=db.execute('SELECT * FROM imports WHERE token=? AND stamp>?',(data['token'],time.time()-86400)).fetchone()
            if not row:
                raise ValueError('上传记录已过期，请重新选择 Core')
            if op=='start':
                checked=json.loads(row['checked'] or '{}')
                if not checked or not checked.get('ticket') or checked['ticket']!=data.get('ticket'):
                    raise ValueError('请重新检查解析环境')
                meta=checked['meta']
            else:
                db.execute('UPDATE imports SET checked=NULL WHERE token=?',(data['token'],))
                meta=json.loads(row['meta'])
                for kind,key in [('symbols','symbol_sha'),('source','source_sha')]:
                    digest=data.get(kind,'')
                    if digest=='auto' and kind=='symbols':
                        digest=choose([dict(digest=r[0],items=json.loads(r[1])) for r in db.execute(
                            "SELECT digest,items FROM materials WHERE hidden=0 AND kind='symbols'")],meta)
                    if digest:
                        if not db.execute('SELECT 1 FROM materials WHERE kind=? AND digest=? AND hidden=0',(kind,digest)).fetchone():
                            raise ValueError('资料已移出，请重新选择')
                        meta[key]=digest
                prefix=data.get('source_root','')
                if prefix and meta.get('source_sha'):
                    if not isinstance(prefix,str) or len(prefix)>512 or Path(prefix).is_absolute() or '..' in Path(prefix).parts:
                        raise ValueError('请填写源码包内的相对目录')
                    root=str(Path(prefix))
                    files=db.execute("SELECT items FROM materials WHERE kind='source' AND digest=?",(meta['source_sha'],)).fetchone()
                    if not any(p.startswith(root+'/') for p in json.loads(files[0])):
                        raise ValueError('源码包中未找到该目录，请在索引中核实路径')
                    meta['source_root']=root
                meta['sdk_choice']=data.get('sdk','auto')
                if not isinstance(meta['sdk_choice'],str) or not meta['sdk_choice']:
                    raise ValueError('请指定工具链')
        if op=='check':
            report=ca.execute(engine.home,dict(row,id=0,ip='本地上传',meta=json.dumps(meta)),preview=True)
            report.update({k:meta[k] for k in ('bits','endian','abi')})
            if report.get('main_eabi'):
                abi='EABI '+str(report['main_eabi'])
                if report['abi'].startswith('EABI ') and report['abi']!=abi:
                    raise ValueError('主程序 ARM EABI 与 Core 声明冲突')
                report['abi']=abi+'（主程序）'
            if not report.get('debugger') or not report.get('main'):
                report['issues'].append('缺少可用调试器或主程序，补充资料后可开始交互调试')
            if report.get('sdk'):
                meta['sdk_pin']=report['sdk']
            else:
                meta['sdk_choice']='server'
            ticket=secrets.token_hex(24) if report.get('debugger') and report.get('main') else None
            with engine.db() as db:
                db.execute('UPDATE imports SET checked=? WHERE token=?',(json.dumps(dict(ticket=ticket,meta=meta)),data['token']))
            return dict(ticket=ticket,report=report,symbols=meta.get('symbol_sha',''),source=meta.get('source_sha',''))
        path=Path(row['artifact'])
        key=c.checksum(path)+':wizard:'+__import__('hashlib').sha256(json.dumps(meta,sort_keys=True).encode()).hexdigest()
        created=engine.record(0,'本地上传',row['name'],key,row['digest'],path,meta)
        with engine.db() as db:
            uid=db.execute('SELECT id FROM captures WHERE device=0 AND fingerprint=?',(key,)).fetchone()[0]
            if db.execute('SELECT 1 FROM capture_bin WHERE id=?',(uid,)).fetchone():
                raise ValueError('相同现场已在回收站，请手动恢复 #'+str(uid))
        return dict(created=created,id=uid)
    finally:
        LOCK.release()


if __name__=='__main__':
    import resource
    resource.setrlimit(resource.RLIMIT_AS,(1024*c.MIB,1024*c.MIB))
    resource.setrlimit(resource.RLIMIT_CPU,(180,190))
    print(json.dumps(index(Path('/data'),sys.argv[1])))
