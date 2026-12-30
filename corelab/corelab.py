#!/usr/bin/env python3
"""Generate a private Linux fault fixture and check it with a fresh GDB."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
APP = '/usr/local/bin/corelab'
LIB = '/usr/local/lib/libcorelab.so'
MODES = {'segv': 0, 'abort': 1, 'fpe': 2}
ENV = {'PATH': '/usr/bin:/bin', 'LC_ALL': 'C', 'HOME': '/tmp', 'DEBUGINFOD_URLS': ''}


def execute(run, log, command):
    with (run / log).open('a') as stream:
        result = subprocess.run(command, cwd=run, env=ENV, stdout=stream,
                                stderr=subprocess.STDOUT, timeout=45)
    if result.returncode:
        raise RuntimeError(f'{command[0]} 失败，见 {run / log}')
    return (run / log).read_text(errors='replace')


def compile_fixture(run, opt):
    flags = ['gcc', '-g3', '-O' + opt, '-Wall', '-Wextra', '-Werror', '-fno-inline',
             '-fno-omit-frame-pointer', '-fno-optimize-sibling-calls', '-Wl,--build-id']
    for name in ['fault.c', 'main.c']:
        shutil.copyfile(HERE / name, run / name)
    execute(run, 'build.log', flags + ['-shared', '-fPIC', '-Wl,-soname,libcorelab.so',
                                       'fault.c', '-o', 'libcorelab.so'])
    execute(run, 'build.log', flags + ['main.c', '-pthread', '-L.', '-lcorelab',
                                       '-Wl,-rpath,/usr/local/lib', '-o', 'corelab'])


def debug(run, log, commands, capture=False):
    args = ['bwrap', '--unshare-all', '--die-with-parent', '--new-session',
            '--ro-bind', '/usr', '/usr', '--proc', '/proc', '--dev', '/dev',
            '--tmpfs', '/usr/local', '--tmpfs', '/tmp', '--dir', '/work', '--chdir', '/work']
    for name in ['/bin', '/lib', '/lib64']:
        if Path(name).exists():
            args.extend(['--ro-bind', name, name])
    if capture:
        for name in [APP, LIB]:
            args.extend(['--ro-bind', str(run / Path(name).name), name])
        args.extend(['--bind', str(run / 'dump'), '/dump'])
    else:
        args.extend(['--ro-bind', str(run / 'replay'), '/dump'])
    args += ['gdb', '-q', '-nx', '-batch', '-iex', 'set auto-load off',
             '-iex', 'set auto-load libthread-db on', '-ex', 'set confirm off',
             '-ex', 'set disable-randomization off']
    if not capture:
        args += ['-ex', 'set sysroot /dump/rootfs_symbol']
    args += ['-ex', 'file ' + (APP if capture else '/dump/rootfs_symbol' + APP)]
    for cmd in commands:
        args += ['-ex', cmd]
    return execute(run, log, args)


def archive(run, variants):
    core = run / 'dump/core'
    with tarfile.open(run / 'core.tar.gz', 'x:gz', compresslevel=2) as tar:
        tar.add(core, 'core')
    from elftools.elf.elffile import ELFFile
    with core.open('rb') as stream:
        elf = ELFFile(stream)
        paths = {os.fsdecode(p) for seg in elf.iter_segments() if seg['p_type'] == 'PT_NOTE'
                 for note in seg.iter_notes() if note['n_type'] == 'NT_FILE'
                 for p in note['n_desc'].filename}
    if not {APP, LIB} <= paths:
        raise RuntimeError('Core 缺少程序或测试库的 NT_FILE 映射')
    files = {}
    for path in sorted(paths):
        if not path.startswith(('/lib/', '/lib64/', '/usr/lib/', '/usr/lib64/')) and path not in (APP, LIB):
            raise RuntimeError('意外的映射路径 ' + path)
        src = run / Path(path).name if path in (APP, LIB) else Path(path)
        files[path] = src
        with src.open('rb') as stream:
            for seg in ELFFile(stream).iter_segments():
                if seg['p_type'] == 'PT_INTERP':
                    interp = Path(seg.get_interp_name())
                    if not any(interp.samefile(p) for p in paths if p not in (APP, LIB)):
                        raise RuntimeError('加载器与映射不符')
                    files[str(interp)] = interp
                if seg['p_type'] == 'PT_DYNAMIC':
                    for tag in seg.iter_tags('DT_SONAME'):
                        if Path(tag.soname).name != tag.soname:
                            raise RuntimeError('异常 SONAME')
                        files[str(Path(path).with_name(tag.soname))] = src
    packages = {'rootfs_symbol.tgz': 'full'}
    if variants:
        packages.update({'symbols-stripped.tgz': 'stripped', 'symbols-wrong-arch.tgz': 'wrong-arch'})
    for filename, variant in packages.items():
        with tarfile.open(run / filename, 'x:gz', dereference=True) as tar:
            for path, original in files.items():
                src = original
                if path in (APP, LIB) and variant != 'full':
                    src = run / (variant + '-' + original.name)
                    if variant == 'stripped':
                        execute(run, 'build.log', ['strip', '--strip-all', '-o', src.name, original.name])
                    else:
                        data = bytearray(original.read_bytes())
                        data[18:20] = bytes(2)
                        src.write_bytes(data)
                tar.add(src, 'rootfs_symbol' + path, recursive=False)
    # Replay only the two freshly created archives, with no source tree.
    for filename in ['core.tar.gz', 'rootfs_symbol.tgz']:
        with tarfile.open(run / filename) as tar:
            for member in tar:
                if not member.isfile() or member.name.startswith('/') or '..' in Path(member.name).parts:
                    raise RuntimeError('异常归档条目')
                dest = run / 'replay' / member.name
                dest.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(member) as stream, dest.open('xb') as output:
                    shutil.copyfileobj(stream, output)
    return sorted(paths)


def generate(run, args):
    compile_fixture(run, args.opt)
    (run / 'dump').mkdir()
    capture = debug(run, 'capture.log', [
        'run %d %d' % (MODES[args.case], args.threads),
        'generate-core-file /dump/core', 'kill'], True)
    if not (run / 'dump/core').is_file():
        raise RuntimeError('未取得 Core，见 capture.log')
    paths = archive(run, args.variants)
    trace = debug(run, 'replay.log', [
        'core-file /dump/core', 'info threads', 'bt', 'thread apply all bt',
        'python f=gdb.newest_frame()',
        'python exec("while f and f.name() != \'test_crash\': f=f.older()")',
        'python f.select()', 'frame', 'info locals',
        'python gdb.set_convenience_variable("thread_total", gdb.Value(len(gdb.selected_inferior().threads())))',
        'printf "CHECK threads=%d marker=%d id=%d value=%d\\n", '
        '$thread_total, marker, record.id, record.value'])
    sig = ['SIGSEGV', 'SIGABRT', 'SIGFPE'][MODES[args.case]]
    checks = {'capture': sig in capture, 'replay': sig in trace,
              'stack': all(re.search(r'#[0-9]+ .*?\b' + name + r'\s*\(', trace)
                           for name in ['main', 'dispatch', 'test_crash']),
              'line': bool(re.search(r'\bfault\.c:[1-9]\d*', trace)),
              'locals_threads': f'CHECK threads={args.threads} marker=123456 id=731 value=123456' in trace}
    report = {'signal': sig, 'threads': args.threads, 'optimization': args.opt,
              'method': 'gdb-signal-stop', 'mapped': paths, 'checks': checks}
    (run / 'result.json').write_text(json.dumps(report, indent=2) + '\n')
    with (run / 'SHA256SUMS').open('x') as out:
        for name in ['core.tar.gz', 'rootfs_symbol.tgz', 'result.json'] + sorted(p.name for p in run.glob('symbols-*.tgz')):
            out.write(hashlib.sha256((run / name).read_bytes()).hexdigest() + '  ' + name + '\n')
    print(sig, checks)
    if not all(checks.values()):
        raise RuntimeError('回放不符合预期，请检查 replay.log')


def main():
    parser = argparse.ArgumentParser(description='独立 Core 生成和回放工具（仅本机测试程序）')
    parser.add_argument('--case', choices=MODES, default='segv')
    parser.add_argument('--threads', type=int, choices=range(1, 17), default=5)
    parser.add_argument('--opt', choices=['0', '1', '2'], default='2')
    parser.add_argument('--out', type=Path, default=Path.cwd() / 'corelab-runs')
    parser.add_argument('--variants', action='store_true', help='额外生成去符号和错误架构测试包')
    args = parser.parse_args()
    os.umask(0o077)
    for dep in ['gcc', 'bwrap', 'gdb'] + (['strip'] if args.variants else []):
        if not shutil.which(dep, path=ENV['PATH']):
            parser.error('缺少 ' + dep)
    try:
        import elftools
        args.out.mkdir(parents=True, exist_ok=True)
        run = Path(tempfile.mkdtemp(prefix=args.case + '-', dir=args.out.resolve()))
        print(run, flush=True)
        generate(run, args)
    except (OSError, ImportError, subprocess.TimeoutExpired, RuntimeError) as exc:
        parser.exit(1, str(exc) + '\n')


if __name__ == '__main__':
    main()
