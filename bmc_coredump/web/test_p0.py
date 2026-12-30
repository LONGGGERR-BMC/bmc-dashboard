"""Regression scenarios with temporary files, isolated SQLite and no SSH."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
from test_phase2 import core
import collector as c
from isolated_server import isolated_server
import core_analysis as ca


def setUpModule():
    global s
    s = isolated_server()


def metrics(cpu=20,free=90000):
    return (f'cpu 1 0 0 2 0 0 0 0\ncpu {1+cpu} 0 0 {102-cpu} 0 0 0 0\n'
            f'400000 {free}\n2\n9.52 1 1\n{int(time.time())}\n').encode()


class Cases(unittest.TestCase):
    def test_pages_versions(self):
        with s.database() as db:
            for i in range(101):
                db.execute("INSERT INTO captures(device,ip,source,meta,stamp) VALUES(?,?,?,?,?)",
                           (45 if not i else 46,'demo','core.'+str(i),json.dumps({'executable':'sample'}),i))
            uid=db.execute('select id from captures where device=45').fetchone()[0]
            old=db.execute("INSERT INTO analyses(capture,state,stamp,report) VALUES(?,'done',1,'{}')",(uid,)).lastrowid
            db.execute("INSERT INTO analyses(capture,state,stamp) VALUES(?,'failed',2)",(uid,))
        self.assertEqual(s.engine.page(dict(kind='captures',device=45))['rows'][0]['id'],uid)
        self.assertEqual(s.engine.page(dict(kind='captures',device=46,page=4))['total'],100)
        self.assertEqual(s.engine.page(dict(kind='captures',q='core.100'))['total'],1)
        self.assertEqual(ca.command(s.database,dict(op='get',id=uid))['state'],'failed')
        res=ca.command(s.database,dict(op='get',id=uid,version=old))
        self.assertEqual((res['state'],len(res['versions'])),('done',2))
        with self.assertRaises(ValueError):
            ca.command(s.database,dict(op='get',id=uid+1,version=old))

    def test_rotate(self):
        e=s.engine
        folder=Path(tempfile.mkdtemp(dir='/tmp'))
        for i in range(33):
            f=folder/('core.%03d'%i)
            f.write_bytes(core())
            os.utime(f,(time.time()-120,)*2)
        observed=[]
        def read(cmd):
            self.assertNotEqual(cmd,c.HEALTH)
            if 'if [ -d ' in cmd:
                result=subprocess.check_output(['sh','-c',cmd])
                observed.append(result.count(b'/core.'))
                return result
            return subprocess.check_output(['sh','-c',cmd])
        with s.database() as db:
            uid=s.save(db,dict(ip='10.5.1.4',password='fixture'))
        job=dict(device=uid,path=str(folder),rate=256,process='',kind='手动',ip='10.5.1.4',id=42)
        with patch.object(c.Remote,'__init__',lambda *args:None),patch.object(c.Remote,'read',side_effect=read),patch.object(e,'seen',side_effect=[True]*32+[False]):
            for k in range(2):
                with patch.object(c.Remote,'home',e.home,create=True),patch.object(c.Remote,'rate',262144,create=True):
                    result=c.scan(e,job,dict(id=uid))
                if not k:self.assertIn('未扫完',result[1])
        self.assertEqual(observed,[32,1])
        self.assertIn('已归档 1',result[1])

    def test_core_pressure_is_advisory(self):
        ip='10.5.1.29'
        with s.database() as db, patch.dict(c._stops,{ip:(time.monotonic()+60,'CPU')}):
            db.execute("INSERT INTO process_guard VALUES(?,?,?,'{}',0)",(ip,time.time()+60,'可用内存不足'))
            c.check_protection(db,ip,core=True)
            db.execute("UPDATE process_guard SET trip='CPU 使用率达到 85% 保护阈值（预检 92.00%）' WHERE ip=?",(ip,))
            c.check_protection(db,ip,core=True)
            with self.assertRaises(c.Deferred):
                c.check_protection(db,ip)
            db.execute("UPDATE process_guard SET trip='compmanager 消失或身份变化' WHERE ip=?",(ip,))
            with self.assertRaises(c.Deferred):
                c.check_protection(db,ip,core=True)

    def test_protection(self):
        self.assertEqual(c.health(metrics().decode())['cpu'],20)
        for raw in [metrics(85),metrics(10,59000),b'invalid']:
            with self.assertRaises(c.Deferred):
                c.guard(c.health(raw.decode()))

    def test_readiness(self):
        import readiness as r
        base=dict(pattern='core.%p',cwd='/tmp',soft='unlimited',hard='unlimited',pid='23',
                  name='demo',birth='233',end='233',append='0',dump='1')
        self.assertEqual(r.evaluate(base)['directory'],'/tmp')
        for change in [dict(pattern='|/handler arg'),dict(soft='0'),dict(end='400'),dict(pattern='/var/other/custom.%p')]:
            self.assertTrue(r.evaluate(dict(base,**change))['issues'])
        with self.assertRaises(ValueError):
            r.check(s.engine,dict(id=1,pid='1;false'))

if __name__=='__main__':
    unittest.main()
