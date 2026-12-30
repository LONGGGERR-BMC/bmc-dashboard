import unittest
import sqlite3
import tempfile
from pathlib import Path
import core_analysis as ca
import materials
import resumable

class TestP0(unittest.TestCase):
    def test_diagnosis(self):
        frames=[dict(thread='Thread 1 (LWP 38):',frame='#2  0x14 in __GI_abort ()'),
                dict(thread='Thread 1 (LWP 38):',frame='#3  0x54 in BMC_SignalEventHandleThread ()',locals=' iSig = 7\n',location='test.c:19')]
        r=dict(signal='SIGABRT',frames=frames,arch='ARM',current_thread=frames[0]['thread'])
        self.assertEqual(ca.diagnose(r)['event'],'SIGBUS (7)')
        frames[0]['frame']='#2  0x14 in logger (msg="abort()")'
        self.assertFalse(ca.diagnose(r)['event'])
        frames[0]['frame']='#2  0x14 in __GI_abort ()'
        frames[1]['thread']='Thread 2'
        self.assertFalse(ca.diagnose(r)['event'])
        self.assertFalse(ca.diagnose(dict(signal='SIGABRT'))['event'])
    def test_recover_once(self):
        db=sqlite3.connect(':memory:')
        ca.schema(db)
        db.execute("insert into analyses(capture,state,stamp) values(1,'running',1)")
        ca.schema(db)
        self.assertEqual(db.execute('select state from analyses').fetchone()[0],'queued')
        db.execute("update analyses set state='running'")
        ca.schema(db)
        self.assertEqual(db.execute('select state from analyses').fetchone()[0],'failed')
    def test_resume(self):
        path=Path(tempfile.mkdtemp())/'part'
        self.assertEqual(resumable.append(path,0,6,b'abc'),3)
        with self.assertRaises(ValueError):
            resumable.append(path,0,6,b'xyz')
        self.assertEqual(resumable.append(path,3,6,b'def'),6)
        self.assertEqual(path.read_bytes(),b'abcdef')
