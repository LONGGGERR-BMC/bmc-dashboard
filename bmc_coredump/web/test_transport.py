"""Local test doubles only. No connections to devices or alert destinations."""
import os
import subprocess
import tempfile
import time
import json
import tarfile
import zipfile
import io
import unittest
from unittest.mock import patch
from pathlib import Path
from tornado.testing import AsyncHTTPTestCase
from test_phase2 import core
import collector as c
from isolated_server import isolated_server
import delivery


def setUpModule():
    global s
    s = isolated_server()


class TestFlow(unittest.TestCase):
    def test_ssh(self):
        e=s.engine
        # The SSH double passes this path through the real remote path policy.
        # A build server's TMPDIR can be outside the permitted device roots.
        remote_dir = tempfile.TemporaryDirectory(dir='/tmp')
        self.addCleanup(remote_dir.cleanup)
        source = Path(remote_dir.name)/'core.demo'
        source.write_bytes(core())
        bad=source.with_name('core.1')
        bad.write_bytes(b'not an ELF')
        os.utime(bad,(time.time()-90,)*2)
        os.utime(source,(time.time()-90,)*2)
        with s.database() as db:
            uid=s.save(db,dict(ip='192.168.12.5',password='test'))
        e.command('monitor',dict(ids=[uid],path=str(source.parent),process='IPMIMain',interval=60))
        commands=[]
        high=False
        initial=e.state()['total']
        def init(remote,home,device,pwd,rate,stopped):
            remote.home=home
            remote.ip=device['ip']
            remote.rate=rate*1024
            remote.budget=0
        def read(remote,cmd):
            commands.append(cmd)
            if cmd=='date +%s':return str(int(time.time())).encode()
            if cmd==c.HEALTH:
                from test_p0 import metrics
                return b'invalid' if high=='missing' else metrics(92,1024) if high else metrics()
            if 'if [ -d ' in cmd:
                result=subprocess.check_output(['sh','-c',cmd[cmd.index('if [ -d '):]])
                return b'pid 12\n'+result
            self.assertTrue(cmd.startswith(('test -f ','dd if=')))
            self.assertIn(str(source.parent),cmd)
            return subprocess.check_output(['sh','-c',cmd])
        def advance():
            e.last.clear()
            c._stops.pop('192.168.12.5',None)  # simulate the next scheduled interval
            with s.database() as db:
                db.execute('UPDATE monitors SET due=0')
            e.tick()
        with patch.object(c.Remote,'__init__',init),patch.object(c.Remote,'read',read):
            e.tick()
            self.assertEqual(e.state()['total'],initial+1,e.state()['jobs'])
            advance()
            self.assertEqual(sum(x.startswith('dd if='+str(source)) for x in commands),1)
            self.assertEqual(sum(x.startswith('dd if='+str(bad)) for x in commands),1)
            high=True
            source.write_bytes(core()+b'zero')
            os.utime(source,(time.time()-90,)*2)
            advance()
            self.assertEqual(e.state()['jobs'][0]['status'],'done')
            self.assertEqual(e.state()['monitors'][0]['stats']['cpu'],92)
            self.assertEqual(e.state()['monitors'][0]['stats']['free'],1024)
            high='missing'
            advance()
            self.assertEqual(e.state()['jobs'][0]['status'],'done')
            self.assertEqual(sum(x.startswith('dd if='+str(source)) for x in commands),2)
            self.assertEqual(sum(x.startswith('dd if='+str(bad)) for x in commands),1)
            self.assertIsNone(e.state()['monitors'][0]['stats']['cpu'])
            with patch.object(c.Remote,'read',side_effect=ConnectionError()):
                advance()
                self.assertEqual(e.state()['jobs'][0]['status'],'failed')
            high=False
            advance()
            self.assertEqual(e.state()['total'],initial+2)
            self.assertTrue(any('恢复' in x['message'] for x in e.state()['alerts']))
            self.assertEqual(source.read_bytes(),core()+b'zero')
        with s.database() as db:
            artifact=db.execute('SELECT artifact FROM captures WHERE device=?',(uid,)).fetchone()[0]
        with tarfile.open(artifact) as t:
            self.assertTrue(any(x.name.endswith('/core') for x in t))
        e.command('pause',dict(ids=[uid]))

    def test_retry_only_failed_channels(self):
        with s.database() as db:
            uid=db.execute("INSERT INTO alerts(message,retry) VALUES('retry fixture',1)").lastrowid
        routes={'email':'fake','webhook':'fake'}
        with patch.object(delivery,'routes',return_value=routes), patch.object(
                delivery,'deliver',side_effect=[None,OSError(),None,None]) as send:
            delivery.send_one(s.engine)
            with s.database() as db:
                db.execute('UPDATE alerts SET retry=1 WHERE id=?',(uid,))
            delivery.send_one(s.engine)
            self.assertEqual([x.args[0] for x in send.call_args_list],['email','webhook','webhook'])
            with s.database() as db:
                row=db.execute('SELECT delivery,retry FROM alerts WHERE id=?',(uid,)).fetchone()
                self.assertEqual(tuple(row),('已发送',0))

    def test_notify(self):
        conf=s.HOME/'notifications.json'
        conf.write_text(json.dumps({n:'https://example.invalid/test' for n in ('email','wecom','dingtalk','feishu','webhook')}))
        with s.database() as db:
            s.engine.alert(db,'fixture')
        with patch.object(delivery,'deliver') as send:
            delivery.send_one(s.engine)
            self.assertEqual(send.call_count,5)
        conf.write_text('{}')


class TestUpload(AsyncHTTPTestCase):
    def get_app(self):
        s.PORT=self.get_http_port()
        return s.application()

    def send(self,data):
        return self.fetch('/upload',method='POST',body=data,headers={'X-BMC':'1','X-Name':'core'})

    def test_upload(self):
        content=core()+bytes(3*1024**2)
        self.assertEqual(self.send(b'bad').code,400)
        response=self.send(content)
        self.assertTrue(json.loads(response.body)['created'])
        self.assertFalse(json.loads(self.send(content).body)['created'])
        uid=s.engine.state()['captures'][0]['id']
        self.assertEqual(self.fetch('/download/'+str(uid)).body,content)
        f=io.BytesIO()
        with zipfile.ZipFile(f,'w') as z:
            z.writestr('nested/core',core())
        self.assertEqual(self.send(f.getvalue()).code,200)
        f=io.BytesIO()
        with tarfile.open(fileobj=f,mode='w:gz') as z:
            member=tarfile.TarInfo('bundle/core')
            member.size=len(core())
            z.addfile(member,io.BytesIO(core()))
        self.assertEqual(self.send(f.getvalue()).code,200)



class SymbolUpload(AsyncHTTPTestCase):
    def get_app(self):
        s.PORT=self.get_http_port()
        return s.application()

    def test_dual_upload(self):
        def post(body,**kwargs):
            return self.fetch('/upload',method='POST',body=body,headers={'X-BMC':'1',**kwargs})
        def bundle(name,data):
            out=io.BytesIO()
            with tarfile.open(fileobj=out,mode='w:gz') as t:
                m=tarfile.TarInfo(name)
                m.size=len(data)
                t.addfile(m,io.BytesIO(data))
            return out.getvalue()
        sym=bundle('rootfs_symbol/usr/bin/test',b'fake')
        r=post(sym,**{'X-Kind':'symbols'})
        self.assertEqual(r.code,200)
        digest=json.loads(r.body)['sha256']
        data=bundle('crash/1_core-000-example-1',core())
        for bad in ('../missing','0'*64):
            self.assertEqual(post(data,**{'X-Symbols':bad}).code,400)
        r=post(data,**{'X-Symbols':digest})
        self.assertTrue(json.loads(r.body)['created'])
        self.assertFalse(json.loads(post(data,**{'X-Symbols':digest}).body)['created'])
        self.assertTrue(json.loads(post(data).body)['created'])

if __name__=='__main__':
    unittest.main()
