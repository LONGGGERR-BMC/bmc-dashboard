"""Executed inside a private mount and network namespace, never on the BMC."""
import json
import os
from pathlib import Path
import re
import resource
import runpy
import shutil
import struct
import sys
import tarfile
import zipfile

if __name__=='__main__':
    sys.path.insert(0,'/kit')
import collector as c


def extract(archive,work,digest):
    """Select one core and only its matching sibling rootfs. Never extract links."""
    work.mkdir(exist_ok=True)
    with archive.open('rb') as f:
        magic=f.read(4)
    core=work/'core'
    group=None
    if magic==b'\x7fELF':
        shutil.copyfile(archive,core)
    else:
        if magic.startswith(b'PK'):
            handle=zipfile.ZipFile(archive)
            def members():
                for item in handle.infolist():
                    if not item.is_dir():
                        yield item.filename,item.file_size,lambda:handle.open(item)
        elif magic.startswith(b'\x1f\x8b'):
            handle=tarfile.open(archive,'r|gz')
            def members():
                for i,item in enumerate(handle):
                    if i>2000 or item.offset_data+item.size>2*c.LIMIT or item.issparse():
                        raise ValueError('压缩包超出解析限制')
                    if item.isfile():
                        yield item.name,item.size,lambda:handle.extractfile(item)
        else:
            raise ValueError('不支持的归档格式')
        budget=2*c.LIMIT
        with handle:
            for i,(name,size,stream) in enumerate(members()):
                if i>2000 or '..' in Path(name).parts or name.startswith('/'):
                    raise ValueError('归档成员路径或数量异常')
                name=str(Path(name))
                prefix,_,base=name.rpartition('/')
                if '/rootfs/' in '/'+name:
                    prefix,_,relative=('/'+name).partition('/rootfs/')
                    prefix=prefix.lstrip('/')
                    if not c.LIB.fullmatch('/'+relative):
                        continue
                    target=work/'rootfs'/relative
                elif base in ('manifest.json','SHA256SUMS'):
                    target=work/base
                elif 18<=size<=c.LIMIT:
                    with stream() as src:
                        header=src.read(18)
                        if not c.is_core_header(header):
                            continue
                        if core.exists() or (group is not None and prefix!=group):
                            raise ValueError('压缩包包含多个现场，请单独上传')
                        group=prefix
                        budget-=size
                        if budget<0:
                            raise ValueError('现场超出解析限制')
                        with core.open('xb') as dest:
                            dest.write(header)
                            shutil.copyfileobj(src,dest,128*1024)
                    continue
                else:
                    continue
                if group is None:
                    group=prefix
                budget-=size
                if (prefix!=group or target.exists() or budget<0 or size>c.LIMIT or
                        (base in ('manifest.json','SHA256SUMS') and size>2*c.MIB)):
                    raise ValueError('请上传一个完整现场，不能混用多套文件')
                target.parent.mkdir(parents=True,exist_ok=True)
                with stream() as src,target.open('xb') as dest:
                    shutil.copyfileobj(src,dest,128*1024)
                if target.stat().st_size!=size:
                    raise ValueError('归档成员长度不符')
    if not core.is_file() or c.checksum(core)!=digest:
        raise ValueError('现场 core SHA256 校验失败')
    sums=work/'SHA256SUMS'
    if sums.exists():
        checks={line[66:]:line[:64] for line in sums.read_text().splitlines() if line[64:66]=='  '}
        for path in [core,work/'manifest.json',*sorted((work/'rootfs').rglob('*'))]:
            if path.is_file() and checks.get(str(path.relative_to(work)))!=c.checksum(path):
                raise ValueError('归档文件 SHA256 不匹配')
    return sums.exists()


def frames(text):
    stack=text.partition('END_THREAD_STACKS')[0]
    start=re.search(r'^Thread \d+ .*:$',stack,re.M)
    result=[]
    thread='当前线程'
    for line in stack[start.start() if start else 0:].splitlines():
        if re.match(r'^Thread \d+ .*:$',line):
            thread=line[:180]
        elif re.match(r'^#\d+\s',line):
            if len(result)>=512:
                break
            loc=re.search(r'^.* at (.+:\d+)\s*$',line)
            result.append(dict(thread=thread,frame=line[:1200],location=loc[1][-400:] if loc else '',
                               locals='',source=''))
        elif result and result[-1]['thread']==thread and len(result[-1]['locals'])<2048:
            result[-1]['locals']=(result[-1]['locals']+line+'\n')[:2048]
    return result


def sources(stack,records,project,index=None):
    if not project:
        return
    roots=[Path(r['source']) for r in records if r.get('status')=='重编校验通过']
    verified={}
    for record in records:
        if record.get('match')!='Build ID' or record.get('status')!='已提供给 GDB':
            continue
        for rel,digest in (index or {}).get(record['build_id'],{}).items():
            path=(project/rel).resolve()
            if (project in path.parents and path.is_file() and path.stat().st_size<=4*c.MIB
                    and c.checksum(path)==digest):
                verified.setdefault(rel,set()).add(path)
    for frame in stack:
        name,_,number=frame['location'].rpartition(':')
        if not name or not re.fullmatch(r'[0-9]{1,7}',number) or not re.search(r'\.(c|cc|cpp|h|hpp)$',name):
            continue
        choices=set(verified.get(name,()))
        if not choices and Path(name).is_absolute():
            for rel,paths in verified.items():
                if name.endswith('/'+rel):
                    choices.update(paths)
        for root in roots:
            path=(root/name).resolve()
            if root.resolve() in path.parents and project in path.parents and path.is_file():
                choices.add(path)
        if len(choices)!=1:
            continue
        path=choices.pop()
        if path.stat().st_size>4*c.MIB:
            continue
        n=int(number)
        lines=path.read_text(errors='replace').splitlines()
        if 1<=n<=len(lines):
            frame['source']='\n'.join(('%s %5d  '%('▶' if j==n else ' ',j))+lines[j-1][:220]
                for j in range(max(1,n-3),min(n+3,len(lines))+1))


def arm_unwind(src,work):
    """Build a private GDB companion only for a byte-identical audited ELF32 runtime."""
    if c.checksum(src)!='48725e3fc439d16b74a2ec36eaa7654585fa8dfcb45324a468489214f74c6ef1':
        return None
    from elftools.elf.elffile import ELFFile
    with src.open('rb') as stream:
        elf=ELFFile(stream)
        dyn=elf.get_section_by_name('.dynsym')
        abort=dyn.get_symbol_by_name('abort')[0]['st_value']
        raise_pc=dyn.get_symbol_by_name('raise')[0]['st_value']
        # Locate the ARM BL raise instruction relative to the exported function.
        call=abort+0x17c
        stream.seek(next(elf.address_offsets(call)))
        if struct.unpack('<I',stream.read(4))[0] != (0xeb000000 | ((raise_pc-call-8)//4)):
            return None
    # At this call only: push {r7,lr}, sub sp,#272. CFA=sp+280.
    # lr=CFA-4, r7=CFA-8. Do not infer values for clobbered r4..r6.
    cie=bytes.fromhex('18000000 ffffffff 0100027c 0e0c0d9802 8e018702 070407050706 00')
    frame=cie+struct.pack('<4I',12,0,call,8)
    # Append non-loaded sections. Never write through the rootfs/solib hard links.
    data=bytearray(src.read_bytes())
    table=elf['e_shoff']
    count=elf['e_shnum']
    headers=data[table:table+40*count]
    names=40*elf['e_shstrndx']
    offset,size=struct.unpack_from('<II',headers,names+16)
    strings=data[offset:offset+size]+b'.debug_frame\0'
    struct.pack_into('<II',headers,names+16,len(data),len(strings))
    data.extend(strings)
    data.extend(bytes(-len(data)%4))
    headers.extend(struct.pack('<10I',size,1,0,0,len(data),len(frame),0,0,4,0))
    data.extend(frame)
    struct.pack_into('<I',data,32,len(data))
    struct.pack_into('<H',data,48,count+1)
    dest=work/'arm-unwind.elf'
    with dest.open('xb') as out:
        out.write(data)
        out.write(headers)
    return dest


def arm_call(word):
    return word>>28!=15 and (word&0x0f000000==0x0b000000 or word&0x0ffffff0==0x012fff30)


def arm_locations(work,stack,records):
    """Use exact DWARF instruction rows only for verified ARM-state callers."""
    from elftools.elf.elffile import ELFFile
    for record in records:
        if record.get('status')!='重编校验通过' or not record.get('load_bias'):
            continue
        bias=int(record['load_bias'],16)
        with (work/'symbols'/record['symbol_file']).open('rb') as stream:
            elf=ELFFile(stream)
            text=elf.get_section_by_name('.text')
            sym=elf.get_section_by_name('.symtab')
            if not text or not sym or not elf.little_endian:
                continue
            candidates={}
            for f in stack:
                m=re.match(r'^#[1-9]\d*\s+0x([\da-fA-F]+) in (\w+) \(',f['frame'])
                if not m or not f['location']:
                    continue
                pc=int(m[1],16)-bias-4
                off=pc-text['sh_addr']
                if pc%4 or not 0<=off<=text['sh_size']-4:
                    continue
                if not any(s['st_info']['type']=='STT_FUNC' and s['st_value']%4==0 and
                           s['st_value']<=pc<s['st_value']+s['st_size']
                           for s in sym.get_symbol_by_name(m[2]) or []):
                    continue
                stream.seek(text['sh_offset']+off)
                if arm_call(struct.unpack('<I',stream.read(4))[0]):
                    candidates.setdefault(pc,[]).append(f)
            if not candidates:
                continue
            rows={pc:set() for pc in candidates}
            dwarf=elf.get_dwarf_info()
            for cu in dwarf.iter_CUs():
                lines=dwarf.line_program_for_CU(cu)
                if not lines or lines['version']>=5:
                    continue
                for entry in lines.get_entries():
                    state=entry.state
                    if (state and not state.end_sequence and state.address in rows and
                            state.line and 0<state.file<=len(lines['file_entry'])):
                        name=lines['file_entry'][state.file-1].name.decode(errors='replace')
                        rows[state.address].add((Path(name).name,state.line))
            for pc,frames_at_pc in candidates.items():
                if len(rows[pc])!=1:
                    continue
                name,line=next(iter(rows[pc]))
                for f in frames_at_pc:
                    path=f['location'].rsplit(':',1)[0]
                    if Path(path).name==name and f['location']!=path+':'+str(line):
                        f['gdb_location']=f['location']
                        f['location']=path+':'+str(line)
                        f['frame']=f['frame'].rsplit(' at ',1)[0]+' at '+f['location']


def analyze(work,project,digest):
    from elftools.elf.elffile import ELFFile
    import symbols
    from rebuild import rebuild
    from spx import rebuild_mapped
    kit=runpy.run_path('/kit/bmc_coredump')
    checked=extract(Path('/capture'),work,digest)
    meta=c.inspect_core(work/'core')
    bases={}
    arch,exe,paths=kit['mappings'](work/'core',bases)
    previous=work/'manifest.json'
    manifest=json.loads(previous.read_text()) if previous.exists() else {}
    if not exe:
        exe=manifest.get('executable')
    elif manifest.get('executable') and manifest['executable']!=exe:
        raise ValueError('归档标注的主程序与 core 映射不一致')
    report=dict(digest=digest,executable=exe,arch=meta['arch'],threads=meta['threads'],
                signal=str(meta['signal'] or '未知'),checked=checked,synthetic=manifest.get('synthetic') is True,
                issues=[],symbols=[],frames=[])
    issues=report['issues']
    if not checked:
        issues.append('采集包没有 SHA256 清单，仅核对归档时的 core 摘要')
    if not exe or not c.LIB.fullmatch(exe) or '..' in Path(exe).parts:
        issues.append('无法确定主程序，请提供含可执行文件的完整采集包')
        return report
    settings=json.loads(os.environ.get('BMC_ANALYSIS','{}'))
    matches={}
    if settings.get('symbol_sha'):
        import paired_symbols
        report.update(sdk=settings.get('sdk'),symbol_sha=settings['symbol_sha'])
        matches=paired_symbols.apply(Path('/symbol-pack'),work,exe,meta['libs'][:128])
        report['paired_count']=len(matches)
        if any('未证实' in proof for proof in matches.values()):
            issues.append('外部符号与映射布局相符，缺少同版证明。行号与变量仅供排查')
    report['sdk']=settings.get('sdk')
    files=[]
    no_debug=[]
    with (work/'core').open('rb') as stream:
        elf=ELFFile(stream)
        core_format=(elf.elfclass,elf.little_endian)
    for name in dict.fromkeys([exe]+meta['libs'][:128]):
        if not c.LIB.fullmatch(name) or '..' in Path(name).parts:
            continue
        path=work/'rootfs'/name[1:]
        if not path.is_file():
            issues.append('缺少映射文件 '+name)
            continue
        try:
            with path.open('rb') as f:
                if ELFFile(f)['e_machine']!=arch:
                    raise ValueError()
            identity=symbols.identity(path)
            if settings.get('preview'):
                with path.open('rb') as stream:
                    candidate=ELFFile(stream)
                    if name==exe and arch=='EM_ARM':
                        version=candidate['e_flags']>>24
                        if version:
                            report['main_eabi']=version
                    if (candidate.elfclass,candidate.little_endian)!=core_format:
                        raise ValueError()
                if identity[-1]!=2:
                    no_debug.append(name)
            files.append(path)
        except Exception:
            issues.append('ELF 无效或架构不符 '+name)
    main=work/'rootfs'/exe[1:]
    if settings.get('preview'):
        from collections import Counter
        report.update(proof=dict(Counter(matches.values())),main=main in files,
                      debugger=settings.get('debugger'),mapped=len(meta['libs']),
                      paired_count=len(matches),no_debug=no_debug,validated=len(files))
        if len(meta['libs'])>128:
            issues.append('仅检查前 128 个库，其余映射待核对')
        return report
    if main not in files:
        issues.append('缺少匹配主程序，无法回溯。请上传含 rootfs 的原始采集包')
        return report
    workspace=project/'workspace' if project and (project/'workspace').is_dir() else project
    search=[workspace] if workspace else []
    if workspace and (workspace/'Build').is_dir():
        build=workspace/'Build'
        # The SDK and kernel trees can have millions of unrelated files.
        search=[p for p in (workspace/'symbols',build/'symbols',build/'lib',build/'target/usr/bin',
                            build/'busybox/busybox' if main.name=='busybox' else build/'.build')
                if p.is_dir()]
    if Path('/symbols').is_dir():
        search.extend(sorted(Path('/symbols').iterdir()))
    records=symbols.match(work,files,exe,search,False)
    report['symbols']=records
    missing=[]
    for path,r in zip(files,records):
        if r['target'] in matches:
            r['match']=matches[r['target']]
        if symbols.identity(path)[-1]==2:
            r.update(status='外部符号包' if r['target'] in matches else '采集文件自带调试信息',symbols='DWARF')
        elif r.get('status')!='已提供给 GDB' or r.get('symbols')!='DWARF':
            missing.append(path)
    if workspace and (workspace/'Build').is_dir() and settings.get('rebuild',True):
        try:
            if main.name=='busybox':
                rebuilt=[rebuild(work,project,exe,files)] if main in missing else []
            else:
                rebuilt=rebuild_mapped(work,project,exe,missing,issues)
            for new in rebuilt:
                r=next(r for r in records if r['target']==new['target'])
                if new.get('symbols') or r['status']=='未匹配':
                    r.update(new)
        except Exception as e:
            issues.append('重编或校验未通过，保留采集文件 · '+str(e)[:260])
    if not any(r.get('symbols')=='DWARF' and r['status']!='候选未启用' for r in records):
        issues.append('未找到可加载的 DWARF，请核对本地工程及编译版本')
    gdb='/debugger' if Path('/debugger').is_file() else None
    if report.get('sdk'):
        gdb='/sdk/bin/gdb'
    companions={}
    runtimes=[p for p in files if p.name.startswith(('libc-','libc.so'))]
    if checked and arch=='EM_ARM' and str(meta['signal'])=='6' and len(runtimes)==1:
        companion=arm_unwind(runtimes[0],work)
        if companion:
            companions[runtimes[0]]=companion
            report['unwind']='已按 libc 完整摘要匹配 ARM abort 调用点的补充栈展开信息'
    kit['analyze'](work,exe,arch,gdb,issues,files,records,bases,companions)
    log=work/'analysis/gdb.txt'
    if log.is_file():
        with log.open('rb') as f:
            text=f.read(4*c.MIB).decode(errors='replace')
        signal=re.search(r'^Program (?:terminated with|received) signal (SIG\w+)',text,re.M)
        if signal:
            report['signal']=signal[1]
        stack=frames(text)
        current=re.search(r'^\[Current thread is (\d+) \(LWP (\d+)\)\]',text,re.M)
        if current:
            report['current_thread']='Thread %s (LWP %s):'%current.groups()
        if report.get('symbol_sha'):
            for f in stack:
                if f['location'].startswith('/'):
                    # Absolute paths in external DWARF may expose build accounts.
                    if not re.match(r'^#\d+\s+0x',f['frame']):
                        import hashlib
                        f['location_digest']=hashlib.sha256(f['location'].encode()).hexdigest()
                    f['location']=Path(f['location']).name
                    f['frame']=f['frame'].rsplit(' at ',1)[0]+' at '+f['location']
        if len(stack)==512 or log.stat().st_size>4*c.MIB:
            issues.append('网页仅展示前 512 帧和前 4 MiB 日志内的内容')
        if arch=='EM_ARM':
            try:
                arm_locations(work,stack,records)
            except Exception:
                issues.append('ARM 调用点核对未完成，请复核 GDB 行号')
        if 'Backtrace stopped:' in text:
            issues.append('调用栈提前中断，部分上层函数可能缺失')
        sources(stack,records,project,settings.get('sources'))
        if Path('/source-pack').is_file():
            import materials
            trusted={}
            for record in records:
                bid=record.get('build_id')
                if bid and record.get('match','').startswith('Build ID'):
                    for path,sha in settings.get('source_index',{}).get(bid,{}).items():
                        if trusted.setdefault(path,sha)!=sha:
                            trusted[path]='conflict'
            report['source_frames']=materials.snippets(Path('/source-pack'),stack,settings.get('source_root',''),trusted)
        report['frames']=stack
        if not stack:
            issues.append('没有可用调用栈')
        elif not any(f['location'] for f in stack):
            issues.append('当前仅能显示调用栈，未解析出源码行号')
    for r in records:
        r.pop('source',None)
    report['issues']=[str(x)[:350] for x in issues[:100]]
    return report


if __name__=='__main__':
    os.umask(0o077)
    os.nice(10)
    resource.setrlimit(resource.RLIMIT_AS,(2**31,2**31))
    resource.setrlimit(resource.RLIMIT_FSIZE,(512*c.MIB,512*c.MIB))
    resource.setrlimit(resource.RLIMIT_CPU,(600,630))
    try:
        result=analyze(Path('/work'),Path(sys.argv[2]) if sys.argv[2] else None,sys.argv[1])
    except ImportError:
        result=dict(error='请为服务器系统 Python 安装 pyelftools')
    except Exception as error:
        import traceback
        traceback.print_exc()
        result=dict(error=str(error)[:240] if type(error)==ValueError else '现场解析失败，请检查归档和隔离任务日志')
    Path('result.json').write_text(json.dumps(result,ensure_ascii=False))
