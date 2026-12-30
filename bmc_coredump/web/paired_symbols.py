"""Bounded, data-only rootfs ingestion. Runs in the offline worker's namespaces."""
from pathlib import Path
import shutil
import tarfile
import zipfile

import collector as c


def members(archive):
    with archive.open('rb') as f:
        magic=f.read(2)
    if magic==b'PK':
        with zipfile.ZipFile(archive) as z:
            for member in z.infolist():
                if not member.is_dir():
                    yield member.filename,member.file_size,lambda:z.open(member)
    else:
        with tarfile.open(archive,'r|gz') as tar:
            for i,member in enumerate(tar):
                if i>=30000 or member.offset_data+member.size>8*c.LIMIT or member.issparse():
                    raise ValueError('符号包条目或解压大小超限')
                if member.isfile():
                    yield member.name,member.size,lambda:tar.extractfile(member)


def layout(core):
    from elftools.elf.elffile import ELFFile
    with core.open('rb') as stream:
        elf=ELFFile(stream)
        maps={}
        for seg in elf.iter_segments():
            if seg['p_type']!='PT_NOTE':
                continue
            for note in seg.iter_notes():
                if note['n_type']!='NT_FILE':
                    continue
                desc=note['n_desc']
                for name,item in zip(desc.filename,desc.Elf_Nt_File_Entry):
                    maps.setdefault(name.decode(errors='replace'),[]).append(
                        (item.vm_start,item.vm_end,item.page_offset*desc.page_size))
        return (elf['e_machine'],elf.elfclass,elf.little_endian),maps


def verify(path,identity,ranges,main):
    from elftools.elf.elffile import ELFFile
    with path.open('rb') as stream:
        elf=ELFFile(stream)
        if (elf['e_machine'],elf.elfclass,elf.little_endian)!=identity:
            return False
        if elf['e_type'] not in (('ET_EXEC','ET_DYN') if main else ('ET_DYN',)):
            return False
        loads=[s for s in elf.iter_segments() if s['p_type']=='PT_LOAD' and s['p_filesz']]
        if not loads or not ranges or not any(s['p_flags']&1 for s in loads):
            return False
        first=loads[0]
        candidates={lo-off-first['p_vaddr']+first['p_offset'] for lo,hi,off in ranges
                    if off<=first['p_offset']<off+hi-lo}
        return any(all(any(lo<=base+s['p_vaddr']<hi and base+s['p_vaddr']-lo+off==s['p_offset']
                           for lo,hi,off in ranges) for s in loads) for base in candidates)


def apply(archive,work,exe,libs):
    identity,maps=layout(work/'core')
    wanted={name for name in [exe,*libs] if c.LIB.fullmatch(name) and '..' not in Path(name).parts}
    selected={}
    budget=8*c.LIMIT
    prefix=None
    for i,(name,size,open_file) in enumerate(members(archive)):
        budget-=size
        parts=Path(name).parts
        if i>=30000 or budget<0 or '..' in parts or name.startswith('/'):
            raise ValueError('符号包路径或解压大小异常')
        # Require a complete mapped path under one common archive root.
        for j,part in enumerate(parts):
            if part not in ('usr','lib','lib32','lib64','bin','sbin'):
                continue
            target='/'+'/'.join(parts[j:])
            if target in wanted:
                break
        else:
            continue
        if target in selected or (prefix is not None and prefix!=parts[:j]):
            raise ValueError('符号包中存在多个根目录或重复映射文件')
        prefix=parts[:j]
        if not 0<size<=c.LIMIT:
            raise ValueError('符号文件大小异常')
        dest=work/'candidates'/target[1:]
        dest.parent.mkdir(parents=True,exist_ok=True)
        with open_file() as src,dest.open('xb') as out:
            shutil.copyfileobj(src,out,128*1024)
        if dest.stat().st_size!=size or not verify(dest,identity,maps.get(target),target==exe):
            raise ValueError('符号文件架构或 ELF 映射布局不匹配 '+target)
        selected[target]=dest
    if exe not in selected:
        raise ValueError('符号包中未找到映射主程序 '+exe)
    matches={}
    for target,src in selected.items():
        dst=work/'rootfs'/target[1:]
        dst.parent.mkdir(parents=True,exist_ok=True)
        proof='路径、架构及映射布局相符，版本未证实'
        if dst.exists():
            import symbols
            a,b=symbols.identity(dst),symbols.identity(src)
            if a[:4]!=b[:4]:
                raise ValueError('符号文件与采集 ELF 不一致 '+target)
            if a[1]:
                proof='Build ID、机器码及布局一致'
            else:
                proof='机器码及布局一致，无 Build ID'
            if a[-1]>=b[-1]:
                matches[target]=proof
                continue
            dst.rename(work/('original-'+str(len(matches))+'.elf'))
        src.rename(dst)
        matches[target]=proof
    return matches
