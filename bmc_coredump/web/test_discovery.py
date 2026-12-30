"""Offline SSH doubles and a real POSIX shell in a temporary directory."""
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
import discovery as d


def setUpModule():
    global s
    s = isolated_server()


class Discovery(unittest.TestCase):
    def setUp(self):
        self.root=Path(tempfile.mkdtemp(dir='/tmp'))
        self.calls=[]
        def read(cmd):
            self.calls.append(cmd)
            return subprocess.check_output(['sh','-c',cmd])
        self.read=read

    def sample(self,relative):
        path=self.root/relative
        path.parent.mkdir(exist_ok=True,parents=True)
        path.write_bytes(core())
        os.utime(path,(time.time()-80,)*2)
        return path

    def test_recursive(self):
        good=self.sample('a/b/c/core.1')
        self.sample('a/b/c/sub/core')
        self.sample('network/core')
        (self.root/'alias').symlink_to(self.root/'a')
        mounts=d.mounts('1 0 0:1 / / rw - ext4 x rw\n2 1 0:2 / '+str(self.root/'network')+' rw - nfs x rw')
        got=d.walk(self.read,[(str(self.root),3,0)],mounts)
        self.assertEqual([x.split()[-1] for x in got['files']],[str(good)])
        self.assertFalse(got['queue'])

    def test_config(self):
        for path in ['/etc','/tmp/../etc','/tmp/;echo','/tmp/a b','//tmp','/tmp/*']:
            with self.assertRaises(ValueError):
                d.encode(dict(mode='multi',path=path),c.validate)
        self.assertEqual(d.encode(dict(path='/tmp'),c.validate),'/tmp')
        self.assertEqual(d.encode(dict(mode='smart'),c.validate),'smart:3:')
        self.assertIsNone(d.allowed('/tmp',{'/':'nfs'}))

    def test_rule(self):
        good=self.sample('dump-24')
        self.sample('dump-wrong')
        page=d.walk(self.read,[(str(self.root),0,0)],{'/':'ext4'},'smart',str(self.root)+'/dump-%p')
        self.assertEqual([x.split()[-1] for x in page['files']],[str(good)])
        self.assertEqual(d.pattern_glob('|/some/handler'), '')
        self.assertEqual(d.pattern_glob('dump-$(id)'), '')

    def test_multiple_and_file(self):
        good=self.sample('a/demo.dump')
        page=d.walk(self.read,[(str(good),0,0)],{'/':'ext4'},'file')
        self.assertEqual(page['files'][0].split()[-1],str(good))
        self.sample('b/core')
        page=d.walk(self.read,[(str(self.root/k),0,0) for k in ('a','b','missing')],{'/':'ext4'},'multi')
        self.assertEqual((len(page['files']),len(page['missing'])),(1,1))

    def test_resume(self):
        for i in range(35):
            self.sample('core.%02d'%i)
        a=d.walk(self.read,[(str(self.root),1,0)],{'/':'ext4'})
        b=d.walk(self.read,a['queue'],{'/':'ext4'})
        self.assertEqual([len(k['files']) for k in (a,b)],[32,3])

    def test_engine(self):
        path=self.sample('child/core')
        with s.database() as db:
            uid=s.save(db,dict(ip='10.1.2.36',password='fixture'))
        e=s.engine
        def init(r,home,dev,pwd,rate,stop):
            r.home,r.rate,r.budget=home,rate*1024,0
        with patch.object(c.Remote,'__init__',init),patch.object(c.Remote,'read',side_effect=self.read),patch.object(c,'ROOTS',(str(self.root),)):
            for i in range(2):
                e.last.clear()
                e.command('collect',dict(ids=[uid],mode='smart'))
                e.tick()
                job=e.state()['jobs'][0]
                self.assertEqual(job['status'],'done',job)
                self.assertIn('已存在 1' if i else '已归档 1',job['note'])
                self.assertIn(str(path),job['note'])
            self.assertFalse(any('meminfo' in cmd for cmd in self.calls))
