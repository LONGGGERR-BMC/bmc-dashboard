"""Explicit administrator-owned GCC profiles, independent of a firmware project."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tarfile


def profile(values):
    required = {'kind', 'source', 'compiler_prefix', 'reference', 'library_dirs'}
    if set(values) != required or values['kind'] != 'generic':
        raise ValueError('通用配置需要 kind、source、compiler_prefix、reference、library_dirs')
    for key in ('source', 'compiler_prefix', 'reference'):
        if not isinstance(values[key], str) or not Path(values[key]).is_absolute():
            raise ValueError('通用工具链路径必须为绝对路径')
    dirs = values['library_dirs']
    if not isinstance(dirs, list) or not dirs or any(not isinstance(p, str) or not Path(p).is_absolute() for p in dirs):
        raise ValueError('library_dirs 必须列出目标设备运行库的绝对目录')
    import toolchains as tc
    if any('\0' in v for v in [values['source'],values['compiler_prefix'],values['reference'],*dirs]):
        raise ValueError('配置路径包含无效字符')
    checks=tc.common_checks(values['source'],values['compiler_prefix'])
    checks.append(tc.check_path('目标镜像',values['reference'],'file','reference 应指向与目标设备 ABI 一致的 ELF 程序副本。'))
    checks.extend(tc.check_path('目标镜像',p,'dir','请在 library_dirs 中填写目标设备运行库副本所在的目录。') for p in dirs)
    return tc.checked(checks,**values,prefix=values['compiler_prefix'],target='编译时读取 GCC -dumpmachine',
                      label='通用 GCC 工具链')


def elf_identity(text):
    fields = {}
    for key in ('Class', 'Data', 'Machine', 'OS/ABI', 'ABI Version'):
        match = re.search(r'^\s*'+re.escape(key)+r':\s*(.+)$', text, re.M)
        if not match:
            raise ValueError('无法读取 ELF ABI '+key)
        fields[key] = match.group(1).strip()
    # Linux permits both SYSV and GNU tags in the same dependency graph.
    if fields['OS/ABI'] in ('UNIX - System V', 'UNIX - GNU'):
        fields['OS/ABI'] = 'Linux SYSV/GNU'
    if fields['Machine'] not in ('ARM', 'AArch64', 'Advanced Micro Devices X86-64', 'Intel 80386'):
        raise ValueError('此架构尚无 ABI 校验规则，请先增加对应验证器')
    if fields['Machine'] == 'ARM':
        flags = re.search(r'Flags:\s*(.+)', text)
        if not flags or 'Version5 EABI' not in flags.group(1):
            raise ValueError('ARM 产物需要 EABI5')
        fields['float'] = 'hard' if 'hard-float ABI' in flags.group(1) else 'soft'
    return fields


def compile_libs(config, folder):
    import toolchains as tc
    source = Path(config['source'])
    env = dict(PATH=str(Path(config['compiler_prefix']).parent)+':/usr/bin:/bin',
               LC_ALL='C', HOME=str(folder), TMPDIR=str(folder))

    def run(tool, *args):
        command = config['compiler_prefix']+tool
        with (folder/'build.log').open('a') as log:
            print(command, *args, file=log, flush=True)
            result = subprocess.run([command, *map(str, args)], env=env, cwd=folder,
                                    timeout=60, stdout=subprocess.PIPE, stderr=log, check=True)
        return result.stdout.decode('utf8', 'replace').strip()

    target = run('gcc', '-dumpmachine')
    if not re.fullmatch(r'[A-Za-z0-9_.+-]{1,120}', target):
        raise ValueError('GCC 目标名称无效')
    version = run('gcc', '-dumpfullversion')
    standalone = config.get('standalone', False)
    reference = None if standalone else Path(config['reference'])
    reference_hash = tc.digest(reference) if reference else None
    expected = elf_identity(run('readelf', '-h', reference)) if reference else None
    hashes = {n: tc.digest(source/n) for n in tc.SOURCES}
    for name in tc.SOURCES:
        shutil.copyfile(source/name, folder/name)
        if tc.digest(folder/name) != hashes[name]:
            raise ValueError('源码在复制期间发生变化')
    flags = tc.FLAGS+['-fdebug-prefix-map='+str(folder)+'=.']
    for name in tc.SOURCES[:2]:
        run('gcc', *flags, '-c', name, '-o', name[:-2]+'.o')
    run('gcc', *flags, '-DMLEAK_COMPILE_IN=1', '-c', 'mleak.c', '-o', 'wrap.o')
    run('gcc', '-shared', '-Wl,-z,defs', '-o', tc.LIBS[0], 'mleak.o', 'mleak_web.o', '-ldl', '-lpthread')
    header = run('readelf', '-h', tc.LIBS[0])
    if standalone:
        import toolchain_profiles as profiles
        expected = elf_identity(header)
        machine = {'ARM':'arm','AArch64':'arm64','Intel 80386':'x86','Advanced Micro Devices X86-64':'x86_64'}
        if machine[expected['Machine']] != profiles.arch(target):
            raise ValueError('GCC 目标架构与生成的 ELF 不一致')
    if not re.search(r'Type:\s+DYN', header) or elf_identity(header) != expected:
        raise ValueError('产物架构、字节序或 ABI 与参考程序不匹配')
    for name, obj in ((tc.LIBS[1], 'mleak.o'), (tc.LIBS[2], 'wrap.o')):
        run('ar', 'rcsD', name, obj, 'mleak_web.o')
        if run('ar', 't', name).splitlines() != [obj, 'mleak_web.o']:
            raise ValueError('静态库成员不匹配')
    for name in tc.LIBS:
        args = ['-D'] if name == tc.LIBS[0] else []
        symbols = {line.split()[-1] for line in run('nm', *args, '-g', '--defined-only', name).splitlines() if line.strip()}
        required = {'malloc', 'calloc', 'free', 'realloc', 'mleak_report_live', 'mleak_report_stats'}
        if name == tc.LIBS[2]:
            required.update('__wrap_'+n for n in ('malloc', 'calloc', 'realloc', 'free', 'posix_memalign'))
        if not required <= symbols:
            raise ValueError('产物导出符号不完整')
    deps = re.findall(r'NEEDED.*?\[(.*?)\]', run('readelf', '-d', tc.LIBS[0]))
    versions = run('readelf', '-V', tc.LIBS[0])
    dependency_hashes = {}
    for dep in deps:
        if not re.fullmatch(r'[\w.+-]+', dep):
            raise ValueError('依赖库名称异常')
        if standalone:
            continue
        candidates = [Path(p)/dep for p in config['library_dirs'] if (Path(p)/dep).is_file()]
        if not candidates:
            raise ValueError('目标运行库目录缺少 '+dep)
        library = candidates[0]
        if elf_identity(run('readelf', '-h', library)) != expected:
            raise ValueError('依赖库 ABI 不匹配 '+dep)
        provided = set(re.findall(r'Name: (\S+)', run('readelf', '-V', library)))
        section = versions.split('File: '+dep+' ', 1)[-1].split('File:', 1)[0]
        needed = set(re.findall(r'Name: (\S+)', section))
        if not needed <= provided:
            raise ValueError('目标运行库符号版本不匹配 '+dep)
        dependency_hashes[dep] = tc.digest(library)
    if reference and tc.digest(reference) != reference_hash:
        raise ValueError('参考程序在构建期间发生变化')
    manifest = dict(id=folder.name, profile_kind='sdk' if standalone else 'generic', adapter=None,
                    image_verified=not standalone,
                    compiler=version, target=target, abi=json.dumps(expected, ensure_ascii=False),
                    sources=hashes, source_id=hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest(),
                    compiler_sha256=tc.digest(Path(config['compiler_prefix']+'gcc')),
                    reference_sha256=reference_hash, reference_name=reference.name if reference else None,
                    dependencies=deps, dependency_hashes=dependency_hashes,
                    glibc=sorted(set(re.findall(r'Name: (GLIBC_[\d.]+)', versions))),
                    flags=tc.FLAGS, artifacts={n:tc.digest(folder/n) for n in tc.LIBS+('mleak.h',)})
    manifest.update(config.get('platform',{}))
    if config.get('prj'):
        manifest.update(prj=config['prj'],prj_sha256=tc.digest(Path(config['project'])/'configs'/config['prj']))
        if target!=config['target']:
            raise ValueError('GCC 实际目标与工程配置不一致')
    (folder/'manifest.json').write_text(json.dumps(manifest, indent=2)+'\n')
    (folder/'SHA256SUMS').write_text(''.join(tc.digest(folder/n)+'  '+n+'\n' for n in tc.OUTPUTS[:-2]))
    with tarfile.open(folder/'mleak.tar.gz', 'w:gz') as archive:
        for name in tc.OUTPUTS[:-1]:
            archive.add(folder/name, arcname=name)
    return dict(manifest=manifest, hashes={n:tc.digest(folder/n) for n in tc.OUTPUTS})
