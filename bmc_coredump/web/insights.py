"""Local allocation evidence. No browser-supplied path reaches a symbol tool."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess

import allocations as a
import memory


def risk(current,files,data,home,database):
    key=a.identity(current)
    samples=[]
    reason='至少需要三份时间不同、同会话且无遗漏的完整快照'
    if not all(key):
        return dict(rows=[],samples=0,reason='缺少会话标识，无法可靠评分')
    for f in files[files.index(current):]:
        if a.identity(f)!=key:
            continue
        if f['stats'].get('untracked')!=0:
            reason='存在未跟踪分配或跟踪状态未知'
            break
        summary,sizes=a.summary(home,database,f['id'])
        if summary['truncated']:
            reason='遇到截断快照，不能跨越缺失区间评分'
            break
        if not samples or samples[-1][0]>f['stamp']:
            samples.append((f['stamp'],sizes,f['id']))
        if len(samples)==12:
            break
    if len(samples)<3:
        return dict(rows=[],samples=len(samples),reason=reason)
    samples.reverse()
    span=samples[-1][0]-samples[0][0]
    rows=[]
    query=str(data.get('query','')).casefold()
    # Aggregate by module and original function. A large stable pool scores zero.
    for site in samples[-1][1]:
        if site[0] in ('未知函数','??','?','<no symbol>','<unknown>') or query not in ' '.join(site).casefold():
            continue
        values=[s.get(site,0) for _,s,_ in samples]
        delta=values[-1]-values[0]
        rises=[b>v for v,b in zip(values,values[1:])]
        tail=0
        for up in reversed(rises):
            if not up:
                break
            tail+=1
        rate=round(delta*3600/span)
        parts=[0,0,0,0]
        if delta>0 and tail:
            parts=[round(30*sum(rises)/len(rises)),min(30,10*tail),
                   min(20,delta//4096),min(20,max(0,rate)//4096)]
        score=sum(parts)
        if tail<2 or span<600:
            score=min(score,49)
        rows.append(dict(label=site,score=score,parts=parts,delta=delta,rate=rate,tail=tail,
                         rises=sum(rises),bytes=values[-1],values=values))
    rows.sort(key=lambda x:(-x['score'],-x['delta'],-x['bytes'],x['label']))
    offset=memory.number(data.get('page',0))*25
    return dict(samples=len(samples),span=span,ids=[s[2] for s in samples],count=len(rows),
                reason='' if rows else '没有匹配的具名函数',rows=rows[offset:offset+25])


def elf_info(path):
    """Compare ELF ABI, load layout, build-id notes and all SHF_ALLOC data."""
    if path.stat().st_size>256*1024**2:
        raise ValueError('符号文件超过限制')
    raw=path.read_bytes()
    if raw[:4]!=b'\x7fELF' or raw[4] not in (1,2) or raw[5] not in (1,2):
        raise ValueError('无效 ELF')
    endian='<' if raw[5]==1 else '>'
    wide=raw[4]==2
    def fields(fmt,offset):
        return struct.unpack_from(endian+fmt,raw,offset)
    typ,machine,_,entry,ph,sh,flags,_,ps,pn,ss,sn,strings=fields('HHI'+('QQQ' if wide else 'III')+'IHHHHHH',16)
    if typ not in (2,3) or not sn or strings>=sn:
        raise ValueError('不支持的 ELF 格式')
    loads=[]
    for i in range(pn):
        row=fields('IIQQQQQQ' if wide else 'IIIIIIII',ph+i*ps)
        if row[0]==1:
            loads.append(row)
    if not loads:
        raise ValueError('缺少加载段')
    base=min((r[3]-r[2] if wide else r[2]-r[1]) for r in loads)
    sections=[fields('IIQQQQIIQQ' if wide else 'IIIIIIIIII',sh+i*ss) for i in range(sn)]
    start,length=sections[strings][4:6]
    names=raw[start:start+length]
    table=[]
    debug=set()
    executable=[]
    for row in sections:
        idx,kind,bits,addr,pos,size=row[:6]
        name=names[idx:names.index(b'\0',idx)]
        if name in (b'.debug_info',b'.debug_line',b'.zdebug_info',b'.zdebug_line') and size:
            debug.add(name)
        if not bits&2 and name!=b'.note.gnu.build-id':
            continue
        if kind!=8 and pos+size>len(raw):
            raise ValueError('ELF 节内容不完整')
        digest=None if kind==8 else hashlib.sha256(raw[pos:pos+size]).digest()
        table.append((name,kind,bits,addr,size,digest))
        if bits&4 and kind==1:
            executable.append((addr,addr+size))
    return ((raw[:9],typ,machine,entry,flags,loads,table),dict(sha=hashlib.sha256(raw).hexdigest(),
            machine=machine,base=base,ranges=executable),len(debug)>=2)


def verify(original,debug):
    left,raw,_=elf_info(original)
    right,ref,dwarf=elf_info(debug)
    if left!=right or not dwarf or not ref['ranges']:
        raise ValueError('运行库与符号文件不匹配，或缺少 DWARF 行号')
    return dict(ref,runtime=raw['sha'])


def resolve(debug,ref,func):
    if hashlib.sha256(debug.read_bytes()).hexdigest()!=ref['sha']:
        raise ValueError('调试文件已变化，请重新校验')
    match=re.search(r'\+0x([a-fA-F0-9]{1,16})$',func)
    if not match:
        raise ValueError('缺少模块相对偏移')
    offset=int(match[1],16)
    # mleak records the return address. Select an address inside the call.
    pc=ref['base']+offset
    if ref['machine']==40:
        pc=(pc&~1)-(2 if pc&1 else 4)
    else:
        pc-=4 if ref['machine']==183 else 1
    if not any(lo<=pc<hi for lo,hi in ref['ranges']):
        raise ValueError('调用点超出可执行节')
    tool=shutil.which('addr2line')
    if not tool:
        raise ValueError('服务器缺少 addr2line')
    result=subprocess.run([tool,'-f','-C','-e',str(debug),hex(pc)],timeout=4,
                          stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,
                          env={'PATH':'/usr/bin:/bin','LC_ALL':'C','DEBUGINFOD_URLS':''})
    lines=result.stdout.splitlines()
    where=re.match(r'(.+):([1-9][0-9]*)(?: |$)',lines[1]) if len(lines)>1 else None
    if result.returncode or not where or lines[0]=='??':
        raise ValueError('DWARF 未提供该调用点的源码行')
    return dict(function=lines[0],file=Path(where[1]).name,line=int(where[2]),
                location=where[1],pc=hex(pc),offset=hex(offset),digest=ref['runtime'])


def binding(meta,module):
    identity=a.identity(meta)
    if not all(identity):
        raise ValueError('快照缺少会话标识')
    return hashlib.sha256(json.dumps([identity,module]).encode()).hexdigest()


def register(home,meta,module,original,debug,expected_sha):
    """Server administration only. Bind a verified mapped image to one session."""
    ref=verify(original,debug)
    if ref['runtime']!=expected_sha:
        raise ValueError('实机模块摘要不匹配')
    folder=home/'allocation-symbols'
    folder.mkdir(mode=0o700,exist_ok=True)
    dest=folder/(binding(meta,module)+'.json')
    text=json.dumps(dict(ref,path=str(debug.resolve())))
    if dest.exists() and dest.read_text()==text:
        return dest
    with dest.open('x') as f:
        f.write(text)
    return dest


def source(current,data,home,database):
    site=data.get('site')
    if not isinstance(site,list) or len(site)!=2 or not all(isinstance(s,str) for s in site):
        raise ValueError('请选择已有函数')
    snap=a.snapshot(home,database,current['id'])
    funcs=sorted({r['func'] for r in snap['blocks'] if a.label(r,'rank')==tuple(site)})
    if not funcs:
        raise ValueError('请选择快照内的函数')
    try:
        dest=home/'allocation-symbols'/(binding(current,site[1])+'.json')
        if not dest.is_file():
            raise ValueError('此会话的模块尚无已校验调试符号')
        ref=json.loads(dest.read_text())
        result=[]
        for func in funcs[:24]:
            try:
                result.append(dict(symbol=func,**resolve(Path(ref['path']),ref,func)))
            except ValueError as exc:
                result.append(dict(symbol=func,reason=str(exc)))
        return dict(rows=result,count=len(funcs))
    except (OSError,KeyError,struct.error,subprocess.SubprocessError,ValueError) as exc:
        return dict(rows=[],reason=str(exc) if type(exc) is ValueError else '无法读取已校验符号，请检查本地文件')


if __name__=='__main__':
    import argparse
    import os
    import sqlite3
    parser=argparse.ArgumentParser(description='登记已核验的进程模块与 DWARF 符号（仅编译服务器）')
    parser.add_argument('--home',type=Path,default=Path(os.environ.get('BMC_DATA',Path.home()/'.local/share/bmc-dashboard')))
    parser.add_argument('--snapshot',type=int,required=True)
    parser.add_argument('--module',required=True)
    parser.add_argument('--runtime',type=Path,required=True)
    parser.add_argument('--debug',type=Path,required=True)
    parser.add_argument('--mapped-sha256',required=True,help='独立校验的实机映射文件摘要')
    args=parser.parse_args()
    with sqlite3.connect((args.home/'inventory.db').resolve().as_uri()+'?mode=ro',uri=True) as db:
        body,stats=db.execute('SELECT body,stats FROM allocation_snapshots WHERE id=?',(args.snapshot,)).fetchone()
    if not stats or args.module not in {x['module'] for x in a.validate(json.loads(body))['blocks']}:
        parser.error('该快照不包含目标模块或缺少进程信息')
    print(register(args.home,dict(stats=json.loads(stats)),args.module,args.runtime,args.debug,args.mapped_sha256))
