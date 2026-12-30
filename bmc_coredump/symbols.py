"""Match project ELF symbols against collected binaries, using candidate names and ELF metadata."""
import hashlib
import os
from pathlib import Path
import re
import shutil

from elftools.elf.elffile import ELFFile
from elftools.common.exceptions import ELFError


def identity(path):
    with path.open('rb') as stream:
        elf = ELFFile(stream)
        note = elf.get_section_by_name('.note.gnu.build-id')
        bid = next((n['n_desc'] for n in note.iter_notes()
                    if n['n_type'] == 'NT_GNU_BUILD_ID'), None) if note else None
        sections = list(elf.iter_sections())
        layout = [(s.name, s['sh_addr'], s['sh_size'], s['sh_flags'])
                  for s in sections if s['sh_flags'] & 2]
        code = hashlib.sha256()
        for section in sections:
            if section['sh_flags'] & 4 and section['sh_type'] == 'SHT_PROGBITS':
                code.update(section.data())
        level = 2 if any(s.name in ('.debug_info', '.zdebug_info') for s in sections) else int(
            any(s.name == '.symtab' for s in sections))
        return (elf['e_machine'], elf.elfclass, elf.little_endian, elf['e_type'],
                elf['e_entry']), bid, layout, code.digest(), level


def match(folder, verified, exe, projects, allow_code):
    records = []
    main = None
    for path in verified:
        target = '/' + str(path.relative_to(folder / 'rootfs'))
        arch, bid, layout, code, _ = identity(path)
        records.append(dict(target=target, build_id=bid, status='未匹配'))
        if target == exe:
            main = (arch, layout, code)
    names = {}
    for i, record in enumerate(records):
        name = Path(record['target']).name
        for suffix in ('', '.debug', '.dbg', '_unstripped', '.unstripped', '.elf'):
            names.setdefault(name + suffix, set()).add(i)
        bid = record['build_id']
        if bid:
            names.setdefault(bid[2:] + '.debug', set()).add(i)
    choices = {}
    for root in projects:
        if not root.is_dir():
            raise ValueError('工程目录不存在 ' + str(root))
        for base, dirs, files in os.walk(root.resolve()):
            dirs[:] = sorted(d for d in dirs if d not in ('.git', 'node_modules', '__pycache__') and
                             not d.startswith('CoreDump_'))
            for name in sorted(names.keys() & set(files)):
                source = Path(base) / name
                if source.is_symlink() or not source.is_file():
                    continue
                try:
                    arch, bid, layout, code, level = identity(source)
                except (OSError, ELFError, ValueError):
                    continue
                if not level:
                    continue
                for i in names[name]:
                    record = records[i]
                    if bid and bid == record['build_id'] and re.fullmatch('[a-f0-9]{4,}', bid):
                        if arch != identity(verified[i])[0]:
                            continue
                        mode = 'Build ID'
                    elif (not bid and not record['build_id'] and record['target'] == exe
                          and main == (arch, layout, code) and code != hashlib.sha256().digest()):
                        mode = '机器码及段布局一致，未验证版本'
                    else:
                        continue
                    if i not in choices or level > choices[i][0]:
                        choices[i] = (level, mode, source)
    for i, (level, mode, source) in choices.items():
        record = records[i]
        record.update(source=str(source), match=mode, symbols='DWARF' if level == 2 else 'symtab')
        bid = record['build_id']
        if bid:
            dest = folder / 'symbols/.build-id' / bid[:2] / (bid[2:] + '.debug')
        elif allow_code:
            dest = folder / 'symbols/main.elf'
        else:
            record['status'] = '候选未启用'
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
        record['status'] = '已提供给 GDB'
    return records
