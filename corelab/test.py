"""Integration tests. Keep all generated files in private directories."""
from elftools.elf.elffile import ELFFile
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest


class Samples(unittest.TestCase):
    def test_scenarios(self):
        for case, count, opt in [('segv', 5, '2'), ('abort', 1, '0'), ('fpe', 3, '1')]:
            with self.subTest(case=case):
                out = Path(tempfile.mkdtemp(prefix='corelab-check-'))
                subprocess.run([sys.executable, str(Path(__file__).with_name('corelab.py')),
                                '--out', str(out), '--case', case, '--threads', str(count),
                                '--opt', opt, '--variants'], check=True, timeout=90)
                run, = out.iterdir()
                report = json.loads((run / 'result.json').read_text())
                self.assertTrue(all(report['checks'].values()))
                self.assertEqual(report['signal'], {'segv':'SIGSEGV','abort':'SIGABRT','fpe':'SIGFPE'}[case])
                with tarfile.open(run / 'core.tar.gz') as bundle:
                    self.assertEqual(bundle.getnames(), ['core'])
                    self.assertEqual(bundle.extractfile('core').read(4), b'\x7fELF')
                with tarfile.open(run / 'rootfs_symbol.tgz') as bundle:
                    self.assertIn('rootfs_symbol/usr/local/bin/corelab', bundle.getnames())
                    self.assertIn('rootfs_symbol/usr/local/lib/libcorelab.so', bundle.getnames())
                    self.assertTrue(all(m.isfile() for m in bundle))
                    with (run / 'dump/core').open('rb') as stream:
                        elf = ELFFile(stream)
                        note, = [n['n_desc'] for seg in elf.iter_segments() if seg['p_type'] == 'PT_NOTE'
                                 for n in seg.iter_notes() if n['n_type'] == 'NT_FILE']
                        for member in bundle.getmembers():
                            path = member.name[len('rootfs_symbol'):].encode()
                            if path not in note.filename:
                                continue
                            entries = [e for k, e in zip(note.filename, note.Elf_Nt_File_Entry) if k == path]
                            for seg in ELFFile(bundle.extractfile(member)).iter_segments():
                                if seg['p_type'] == 'PT_LOAD' and seg['p_filesz']:
                                    self.assertTrue(any(0 <= seg['p_offset'] - e.page_offset * note.page_size
                                                        < e.vm_end - e.vm_start for e in entries), path)
                for variant in ('stripped', 'wrong-arch'):
                    with tarfile.open(run / ('symbols-' + variant + '.tgz')) as bundle:
                        data = bundle.extractfile('rootfs_symbol/usr/local/lib/libcorelab.so').read()
                        if variant == 'stripped':
                            self.assertNotIn(b'.debug_info', data)
                        else:
                            self.assertEqual(data[18:20], bytes(2))
                for line in (run / 'SHA256SUMS').read_text().splitlines():
                    digest, name = line.split()
                    self.assertEqual(hashlib.sha256((run / name).read_bytes()).hexdigest(), digest)


if __name__ == '__main__':
    unittest.main()
