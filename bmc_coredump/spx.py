"""Build and verify symbols for standard AMI SPX apps and shared libraries."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from rebuild import verify


def build_settings(workspace):
    """Derive the recipe from the firmware build, never from a host product name."""
    image=workspace/'Build/output/ImageTree'
    configs=list((image/'info').glob('*.PRJ'))
    compilers=list((workspace/'tools').glob('*/bin/*-gcc'))
    libs=[p for p in (image/'lib').glob('*-linux-*') if p.is_dir()]
    if len(configs)!=1 or len(compilers)!=1 or len(libs)!=1:
        raise ValueError('无法唯一识别镜像 PRJ、交叉 GCC 或 ABI 目录')
    target=compilers[0].name[:-3]
    if not re.fullmatch(r'[\w.+-]+-',target):
        raise ValueError('交叉编译前缀不合法')
    fields={}
    for key,value in re.findall(r'^CONFIG_SPX_@(ARCH|BASESOC|SOC|PLATFORM|OEM)_([\w.]+)-[0-9.]+=YES\b',
                                configs[0].read_text(),re.M):
        if key in fields and fields[key]!=value:
            raise ValueError('镜像 PRJ 平台信息冲突')
        fields[key]=value
    if len(fields)!=5:
        raise ValueError('镜像 PRJ 平台信息不完整')
    flags='-msoft-float' if libs[0].name.endswith('-gnueabi') and target.startswith('arm-') else ''
    return dict(fields,CROSS_COMPILE=target,ARCH_CFLAGS=flags,MULTI_ARCH_LIB=libs[0].name,
                PATH=str(compilers[0].parent)+os.pathsep+os.environ['PATH'])


class SPX:
    def __init__(self, project, output):
        w = project.resolve()
        self.w = w / 'workspace' if (w / 'workspace').is_dir() else w
        self.b = self.w / 'Build'
        self.out = output
        self.packages = sorted((self.b / '.build').glob('*-src'))

    def locate(self, name):
        if not re.fullmatch(r'[a-zA-Z0-9_][a-zA-Z0-9_.+-]*', name):
            return None
        key = name.split('.so')[0].lower() + '-'
        likely = [p for p in self.packages if p.name.lower().startswith(key)]
        return self._select(name, likely) or self._select(name, self.packages)

    def _select(self, name, packages):
        matches = []
        for pkg in packages:
            data = pkg / 'data'
            if not (data / name).is_file() and not (
                    '.so' in name and any(data.glob(name + '.*'))):
                continue
            if (data / 'Makefile').is_file() and (pkg / 'spx/INFO').is_file():
                matches.append(data)
        valid = []
        for data in set(matches):
            make = (data / 'Makefile').read_text(errors='replace')
            if not re.search(r'Rules\.make\.(apps|libs)\b', make):
                continue
            info = (data.parent / 'spx/INFO').read_text(errors='replace')
            version = re.search(r'(?im)^Version\s*:\s*(\d+)\.(\d+)\.(\d+)', info)
            key = re.search(r'(?im)^Source\s*:\s*([\w.+-]+)', info)
            if not version or not key:
                continue
            for field, value in re.findall(r'(?m)^\s*(TARGET|LIBRARY_NAME)\s*[:?]?=\s*([\w.+-]+)', make):
                target = value if field == 'TARGET' else value + '.so.' + '.'.join(version.groups())
                if target == name or ('.so' in name and target.startswith(name + '.')):
                    valid.append((data, key[1], version.groups(), target))
        if len(valid) > 1:
            raise ValueError('存在多个候选包 ' + name)
        return valid[0] if valid else None

    def build(self, original, dest, spec):
        data, package, version, target = spec
        w, b = self.w, self.b
        root = self.out / 'rebuild' / data.parent.name
        root.mkdir(parents=True, exist_ok=True)
        scratch = Path(tempfile.mkdtemp(prefix='spx-debug-'))
        for f in data.iterdir():
            if f.is_file() and (f.name == 'Makefile' or f.suffix in
                                ('.c', '.cc', '.cpp', '.h', '.hpp', '.inc', '.def')):
                shutil.copyfile(f, scratch / f.name)
        tool = w / 'tools'
        env = dict(os.environ, **build_settings(w),
                   DEVAREA=str(w), BLDPRJAREA=str(b), BUILD=str(b / '.build'), TOOLDIR=str(tool),
                   SPXINC=str(b / 'include'), SPXLIB=str(b / 'lib'), TARGETDIR=str(b / 'target'),
                   IMAGE_TREE=str(b / 'output/ImageTree'), KERNEL_SRC=str(b / 'kernel'),
                   PACKAGE=package,
                   PKG_MAJOR=version[0], PKG_MINOR=version[1], PKG_AUX=version[2])
        for line in (b / 'include/projdef.mk').read_text().splitlines():
            key, _, value = line.partition('=')
            if key.startswith('CONFIG_SPX_') and key.isidentifier():
                env[key] = value
        (scratch / 'debug.mk').write_text(
            'include Makefile\noverride STRIP_NEED=n\n'
            'override CFLAGS += -g -fdebug-prefix-map=' + str(scratch) + '=' + str(data) + '\n')
        cmd = ['make', '-j4', '-f', 'debug.mk', 'STRIP_NEED=n', target]
        with (root / 'build.log').open('w') as log:
            print(scratch, data, cmd, sep='\n', file=log, flush=True)
            subprocess.run(cmd, env=env, cwd=scratch, check=True, timeout=300,
                           stdout=log, stderr=subprocess.STDOUT)
        result = verify(original, scratch / target)
        if result['timestamp_bytes']:
            raise ValueError('SPX 文件的只读数据不同')
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(scratch / target, dest)
        result.update(package=data.parent.name, source=str((w / 'source' / data.parent.name / 'data').resolve()),
                      status='重编校验通过', symbols='DWARF', match='分配节内容及布局一致')
        return result


def build_files(args):
    if not args.rebuild:
        raise ValueError('build-symbols 需要 --rebuild 工程目录')
    out = Path(tempfile.mkdtemp(prefix='Symbols_', dir='.')).resolve()
    print(out, flush=True)
    builder = SPX(args.rebuild, out)
    records = []
    for item in [args.host] + args.lib:
        original = Path(item)
        record = dict(target=str(original))
        try:
            spec = builder.locate(original.name)
            if not spec:
                raise ValueError('没有匹配的标准 SPX 包')
            if (out / original.name).exists():
                raise ValueError('重名输出')
            record.update(builder.build(original, out / original.name, spec))
        except Exception as error:
            record.update(error=str(error))
        print(record, flush=True)
        records.append(record)
    (out / 'manifest.json').write_text(json.dumps(records, indent=2, ensure_ascii=False))
    return 2 if any('error' in r for r in records) else 0


def rebuild_mapped(folder, project, exe, verified, issues):
    builder = SPX(project, folder)
    records = []
    for i, original in enumerate(verified):
        path = '/' + str(original.relative_to(folder / 'rootfs'))
        record = dict(target=path, status='无对应 SPX 源码包')
        records.append(record)
        try:
            if path != exe and path.startswith(('/lib/', '/usr/lib/')) and '-linux-' in path:
                record['status'] = '系统库，使用采集文件'
                continue
            spec = builder.locate(original.name)
            if not spec:
                if path == exe:
                    issues.append('主程序未找到标准 SPX 源码包 ' + path)
                continue
            name = 'main.elf' if path == exe else 'lib%d.elf' % i
            dest = folder / 'symbols' / name
            record.update(builder.build(original, dest, spec))
            record['symbol_file'] = name
        except Exception as error:
            record['status'] = '重编失败'
            issues.append(path + ' 回退原始文件 ' + str(error))
    return records
