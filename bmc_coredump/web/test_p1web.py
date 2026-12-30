import unittest
import json
import sqlite3
import crash_history as ch
import offline_gdb as g

class P1(unittest.TestCase):
    def test_cluster(self):
        r=dict(arch='ARM',signal='SIGSEGV',executable='/bin/demo',current_thread='Thread 1',
               frames=[dict(thread='Thread 1',frame='#0  0x1234 in foo (x=1)',location='a.c:4')])
        a=ch.signature(r)
        r['frames'][0]['frame']='#0  0x5555 in foo (x=2)'
        self.assertEqual(a,ch.signature(r))
        r['frames'][0]['location']='a.c:5'
        self.assertNotEqual(a,ch.signature(r))
        r['current_thread']=''
        self.assertIsNone(ch.signature(r))
    def test_address(self):
        data=dict(op='asm',id=1,analysis=6,index=0,address='0x104')
        g.validate(data)
        with self.assertRaises(ValueError):g.validate(dict(data,address='0x11\nquit'))
    def test_epoch(self):
        p=dict(start=1,ticks=20)
        s=dict(boot='a',total=200,stamp=102,cores=2)
        self.assertIsNone(ch.cpu(s,p,dict(s,boot='b',total=100,stamp=100),dict(p,ticks=10)))
        self.assertEqual(ch.cpu(s,p,dict(s,total=100,stamp=100),dict(p,ticks=10)),20)
