"""Rebuild debug objects from a trusted BusyBox build tree."""
import os
from pathlib import Path
import re
import shlex
import subprocess

from elftools.elf.elffile import ELFFile
from symbols import identity


UNITS = ('procps/kill', 'shell/ash', 'libbb/appletlib')
STAMP = re.compile(rb'(1\.21\.1 \(?)\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?= CST)')


def verify(original, candidate):
    arch, bid, layout, code, _ = identity(original)
    other, other_id, sections, digest, level = identity(candidate)
    if (arch, bid, layout, code) != (other, other_id, sections, digest) or level != 2:
        raise ValueError('校验失败，架构、Build ID、节布局、机器码或 DWARF 不符合要求')
    differences = 0
    with original.open('rb') as a, candidate.open('rb') as b:
        left, right = ELFFile(a), ELFFile(b)
        for section, peer in zip(
                (s for s in left.iter_sections() if s['sh_flags'] & 2),
                (s for s in right.iter_sections() if s['sh_flags'] & 2)):
            if section['sh_type'] != peer['sh_type']:
                raise ValueError('校验失败，节类型不同')
            if section['sh_type'] == 'SHT_NOBITS':
                continue
            x, y = section.data(), peer.data()
            if x == y:
                continue
            if section.name != '.rodata' or STAMP.sub(rb'\1', x) != STAMP.sub(rb'\1', y):
                raise ValueError('校验失败，内容不同 ' + section.name)
            differences += sum(i != j for i, j in zip(x, y))
    return dict(build_id=bid, code_sha256=code.hex(), timestamp_bytes=differences)


def rebuild(folder, project, exe, verified):
    if not exe or Path(exe).name != 'busybox':
        raise ValueError('此重编流程仅适用于 BusyBox')
    original = folder / 'rootfs' / exe[1:]
    if original not in verified:
        raise ValueError('缺少已采集的 BusyBox')
    workspace = project.resolve()
    if (workspace / 'workspace').is_dir():
        workspace /= 'workspace'
    src = workspace / 'Build/busybox/busybox'
    link = shlex.split((src / 'busybox_unstripped.out').read_text().splitlines()[1])
    if not link or not re.fullmatch(r'[\w.+-]+-gcc',link[0]):
        raise ValueError('无法从 BusyBox 链接记录识别编译器')
    matches=list((workspace/'tools').glob('*/bin/'+link[0]))
    if len(matches)!=1:
        raise ValueError('未找到唯一匹配的 BusyBox 工具链')
    prefix=matches[0].with_name(link[0][:-3])
    out = folder / 'rebuild'
    out.mkdir()
    env = dict(os.environ, PATH=str(prefix.parent) + os.pathsep + os.environ['PATH'])
    with (out / 'build.log').open('w') as log:
        def run(args):
            print(shlex.join(args), file=log, flush=True)
            subprocess.run(args, cwd=src, env=env, stdout=log, stderr=subprocess.STDOUT,
                           check=True, timeout=300)

        def gcc(args, target):
            if args[0] != prefix.name + 'gcc' or args.count('-o') != 1:
                raise ValueError('不支持的编译命令')
            args[0] = str(prefix) + 'gcc'
            args[args.index('-o') + 1] = str(target)
            run(args)

        for unit in UNITS:
            directory, name = unit.split('/')
            cmdfile = src / directory / ('.' + name + '.o.cmd')
            command = cmdfile.read_text().splitlines()[0].split(':=', 1)[1]
            args = shlex.split(command.replace(r'\#', '#'))
            if args[-1] != unit + '.c' or '-c' not in args:
                raise ValueError('不支持的源文件命令 ' + unit)
            obj = out / (name + '.o')
            gcc([x for x in args if not x.startswith('-Wp,-MD,')] + ['-g'], obj)
            archive = out / (directory + '.a')
            # Recreate the archive in the output directory, preserving member order.
            recipe = (src / directory / '.lib.a.cmd').read_text().splitlines()[0]
            members = shlex.split(recipe.split('rcs ', 1)[1])[1:]
            members[members.index(unit + '.o')] = str(obj)
            run([str(prefix) + 'ar', 'rcs', str(archive)] + members)
            link[link.index(directory + '/lib.a')] = str(archive)
        candidate = out / 'busybox_unstripped'
        gcc([x for x in link if not x.startswith(('-Wl,-Map', '-Wl,--verbose'))], candidate)
    result = verify(original, candidate)
    dest = folder / 'symbols/main.elf'
    dest.parent.mkdir(exist_ok=True)
    os.link(candidate, dest)
    result.update(target=exe, source=str(src), symbols='DWARF', status='重编校验通过',
                  match='可执行节及布局一致，编译时间差异 %d 字节，未证明同版' %
                  result['timestamp_bytes'], units=list(UNITS))
    return result
