"""Synthetic ARM core fixtures with real ImageTree ELFs. No target process runs."""
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
from elftools.elf.elffile import ELFFile


def note(kind, data):
    return struct.pack('<III', 5, len(data), kind) + b'CORE\0\0\0\0' + data + bytes(-len(data) % 4)


def fixture(folder, image, program, library, function):
    paths = ['/usr/local/bin/' + program]
    if library:
        paths.append('/usr/local/lib/' + library)
    mappings = struct.pack('<II', len(paths), 4096)
    for index, path in enumerate(paths):
        dest = folder / 'rootfs' / path[1:]
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(image / path[1:], dest)
        with dest.open('rb') as stream:
            elf = ELFFile(stream)
            if not index:
                entry = elf['e_entry']
            bias = 0x76000000 if index else 0
            first = next(s for s in elf.iter_segments() if s['p_type'] == 'PT_LOAD')
            lo = bias + first['p_vaddr']
            mappings += struct.pack('<III', lo, lo + first['p_memsz'], 0)
            if index == len(paths) - 1:
                pc = bias + elf.get_section_by_name('.dynsym').get_symbol_by_name(function)[0]['st_value']
    mappings += b''.join(p.encode() + b'\0' for p in paths)
    status = bytearray(148)
    for off, value in [(0, 11), (12, 11), (24, 42), (72+13*4, 0x7fff0000),
                       (72+15*4, pc), (72+16*4, 0x10)]:
        struct.pack_into('<I', status, off, value)
    notes = note(1, status) + note(6, struct.pack('<IIII', 9, entry, 0, 0)) + note(0x46494c45, mappings)
    if not library:
        struct.pack_into('<I', status, 24, 43)
        notes += note(1, status)
    header = struct.pack('<16sHHIIIIIHHHHHH', b'\x7fELF\x01\x01\x01', 4, 40, 1, 0,
                         52, 0, 0x5000000, 52, 32, 1, 0, 0, 0)
    ph = struct.pack('<8I', 4, 84, 0, 0, len(notes), 0, 0, 4)
    (folder / 'core').write_bytes(header + ph + notes)
    (folder / 'manifest.json').write_text('{"synthetic":true}')


if __name__ == '__main__':
    project, gdb = map(lambda x: Path(x).resolve(), sys.argv[1:3])
    for app, lib, func, source in [
        ('IPMIMain', None, 'main', 'IPMI_Main.c'),
        ('MCTPMain', 'libmctppcie.so.13.9.0', 'PCIeResetCheck', 'PCIeVDM.c'),
        ('MCTPApp', 'libmctp.so.13.5.0', 'MCTP_NCSICalculateCheckSum', 'mctp_private.c')]:
        folder = Path(tempfile.mkdtemp(prefix='synthetic-' + app, dir='.')).resolve()
        print(folder, flush=True)
        fixture(folder, project / 'workspace/Build/output/ImageTree', app, lib, func)
        result = subprocess.run([str(Path(__file__).resolve().with_name('bmc_coredump')),
                                 'analyze', str(folder), '--rebuild', str(project),
                                 '--gdb', str(gdb)], cwd=folder)
        out = next(folder.glob('CoreDump_*/manifest.json'))
        meta = json.loads(out.read_text())
        assert result.returncode == 0 and meta['synthetic'] and len(meta['symbols']) == (2 if lib else 1)
        assert meta['executable'].endswith('/' + app)
        assert all('symbol_file' in item for item in meta['symbols'])
        assert meta['symbols'][0]['source_frames'] == (1 if lib else 2)
        text = (out.parent / 'analysis/gdb.txt').read_text()
        assert any(line.startswith('#0 ') and func in line and source + ':' in line
                   for line in text.splitlines()), text[-1500:]
        print('PASS', app, func, source, 'exit', result.returncode, flush=True)
