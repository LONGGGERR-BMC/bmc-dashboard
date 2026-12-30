import json
import os
from pathlib import Path
import unittest
import offline_gdb as g

FRAME=dict(id=1,analysis=1,index=1,op='frame')
MEM=dict(FRAME,op='memory',address='0x7ea4e1f8',size=16)


class DebugTests(unittest.TestCase):
    def test_identity(self):
        frame='#1  0x0010 in foo (s="long argument") at t.c:8'
        self.assertTrue(g.same_frame(frame,'#1  0x10 in foo (s=...) at t.c:8'))
        for wrong in ('#2  0x10 in foo ()','#1  0x11 in foo ()','#1  0x10 in bar ()','No frame'):
            self.assertFalse(g.same_frame(frame,wrong))
        self.assertFalse(g.same_frame('#2 foo () at t.c:8','#2 foo () at t.c:9'))

    def test_boundary(self):
        for bad in [dict(FRAME,index=True),dict(FRAME,id=0),dict(FRAME,analysis=-1),
                    dict(FRAME,op='attach'),dict(FRAME,cmd='run'),dict(MEM,size=1024),
                    dict(MEM,address='0x10\nquit'),dict(MEM,address='0xffffffffffffffff')]:
            with self.assertRaises(ValueError):
                g.command(None,None,bad)

    @unittest.skipUnless(os.getenv('CORE_DEBUG_FIXTURE'),'optional archived analysis')
    def test_real(self):
        import sqlite3
        from unittest.mock import patch
        if os.getenv('CORE_REPLAY_GDB') or os.getenv('CORE_REPLAY_PROJECT'):
            project=Path(os.environ['CORE_REPLAY_PROJECT']) if os.getenv('CORE_REPLAY_PROJECT') else None
            override=patch.object(g.core_analysis,'configuration',return_value=(project,os.getenv('CORE_REPLAY_GDB')))
            override.start()
            self.addCleanup(override.stop)
        home=Path(os.environ['CORE_DEBUG_FIXTURE'])
        report=next(home.glob('analyses/1-*/result.json')).read_text()
        db=sqlite3.connect(':memory:')
        db.executescript("""CREATE TABLE captures(id,digest,ip);
            CREATE TABLE analyses(id,capture,state,report);""")
        db.execute('INSERT INTO captures VALUES(1,?,NULL)',(json.loads(report)['digest'],))
        db.execute("INSERT INTO analyses VALUES(1,1,'done',?)",(report,))
        def query(**data):
            return g.command(lambda: db,home,data)
        frame=query(**FRAME)
        self.assertIn('pid = 23511',frame['locals'])
        self.assertEqual(frame['regs']['sp'],'0x7ea4e1f8')
        self.assertEqual(query(**dict(FRAME,index=0))['regs']['pc'],'0x76dc099c')
        self.assertEqual(query(**MEM)['hex'],'00'*12+'81445000')
        for bad in [dict(MEM,address='0x0'),dict(FRAME,index=999),dict(FRAME,analysis=2)]:
            with self.assertRaises(ValueError):
                query(**bad)
        db.execute("UPDATE captures SET digest='wrong'")
        with self.assertRaises(ValueError):
            query(**FRAME)


if __name__=='__main__':
    unittest.main()
