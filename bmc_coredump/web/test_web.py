import unittest, io, json
from pathlib import Path
from isolated_server import isolated_server
from tornado.testing import AsyncHTTPTestCase


def setUpModule():
    global s
    s = isolated_server()


class Test(AsyncHTTPTestCase):
    def test_resource_sample_is_not_a_device_check(self):
        import time
        now=int(time.time())
        uid=self.post('save',dict(ip='192.168.88.210',user='demo',name='fresh resource'))['id']
        with s.database() as db:
            db.execute("UPDATE devices SET checked=?,status='online' WHERE id=?",(now-600,uid))
            db.execute("INSERT INTO resource_samples VALUES(?,?,?)",(uid,now-20,'{}'))
            db.execute("INSERT INTO readings VALUES(?,?,?)",(uid,now-10,'{}'))
        d=next(x for x in s.state()['devices'] if x['id']==uid)
        self.assertEqual((d['status'],d['checked'],d['sampled']),('unknown',now-600,now-10))

    def test_workbench(self):
        import zlib
        from unittest.mock import patch
        for body in ({'id':True},{'id':1,'op':'sample'},{'id':99999}):
            self.post('workbench',body,400)
        ip='192.168.88.50'
        uid=self.post('save',dict(ip=ip,user='demo',name='test'))['id']
        with patch.object(s,'probe',side_effect=AssertionError):
            self.assertIsNone(self.post('workbench',{'id':uid})['process'])
            with s.database() as db:
                db.execute('INSERT INTO readings VALUES(?,?,?)',(uid,1,'{"disk":0,"cpu":12}'))
                snap=dict(ip=ip,stamp=5,mode='summary',processes={'8':dict(pid=8,name='demo',state='Z',count=3)})
                for item in [snap,dict(snap,invalid='bad'),dict(snap,ip='192.168.88.51')]:
                    db.execute('INSERT INTO process_samples(device,body) VALUES(?,?)',(uid,zlib.compress(json.dumps(item).encode())))
            for dev in (uid,uid+1):
                body=dict(device=dev,pid=8,recent_times=[9],recent_leak=[dev],recent_rss=[2])
                self.post('memory',dict(op='import',name='实机设备 %d · demo · PID 8'%dev,text=json.dumps(body)))
            info=self.post('workbench',{'id':uid})
            self.assertEqual(info['disk'],[dict(time=1,free=0)])
            self.assertEqual(info['process']['threads'],3)
            self.assertEqual(info['ranking'][0]['count'],1)
            self.assertEqual(info['leak']['points'],[[9,uid]])
            self.assertFalse(info['enabled'])
        self.assertIn(b'workbench.js',self.fetch('/').body)
        self.assertNotIn('工作台卡片',self.fetch('/app.js').body.decode())

    def get_app(self):
        s.PORT=self.get_http_port()
        return s.application()

    def post(self, action, data, code=200):
        response=self.fetch('/api/'+action, method='POST', body=json.dumps(data),
            headers={'Content-Type':'application/json','X-BMC':'1'})
        self.assertEqual(response.code, code, response.body)
        return json.loads(response.body)

    def test_rehearsal_retired(self):
        page=self.fetch('/').body
        app=self.fetch('/app.js').body.decode()
        self.assertNotIn(b'rehearsal.js',page)
        self.assertNotIn('调试演练',app)
        self.assertNotIn("'debug'",app)
        self.assertIn('实机调试',app)
        self.assertIn(b'realdebug.js',page)
        self.assertEqual(self.fetch('/rehearsal.js').code,404)
        response=self.fetch('/api/rehearsal',method='POST',body='{}',
                            headers={'Content-Type':'application/json','X-BMC':'1'})
        self.assertEqual(response.code,404)

    def test_devices(self):
        info=dict(ip='192.168.8.10',name='test',password='only-test-value',user='demo',project='qa')
        saved=self.post('save',info)
        self.assertNotIn(info['password'],str(saved))
        self.assertNotIn(info['password'].encode(),s.DB.read_bytes())
        self.assertEqual(s.secret(saved['id']),info['password'])
        self.post('save',dict(info,id=saved['id'],password='',name='change'))
        self.assertEqual(s.secret(saved['id']),info['password'])
        self.post('import',{'items':[dict(info,ip='192.168.8.11'),info]},400)
        state=json.loads(self.fetch('/api/state').body)
        self.assertEqual(len(state['devices']),1)
        self.assertNotIn(info['password'],str(state))
        self.post('remove',{'id':saved['id']},400)
        self.post('save',dict(info,id=saved['id'],ip='192.168.8.99'),400)
        self.post('save',dict(info,id=saved['id'],ip='192.168.8.99',password=''),400)
        self.post('save',dict(info,ip='127.0.0.1'),400)
        for phase in ('debug','running','unknown'):
            with s.database() as db:s.realdebug.save(db,saved['id'],{'phase':phase})
            self.post('remove',{'id':saved['id'],'confirm':info['ip']},400)
        with s.database() as db:s.realdebug.save(db,saved['id'],{'phase':'normal'})
        self.post('remove',{'id':saved['id'],'confirm':info['ip']})
        self.assertEqual(json.loads(self.fetch('/api/state').body)['devices'],[])

    def test_pause_evidence_is_historical(self):
        uid=self.post('save',dict(ip='192.168.88.201',user='test',password='fixture'))['id']
        note='CPU 达到 85% 或可用内存低于 32 MiB 或 15%'
        with s.database() as db:
            db.execute('INSERT INTO resource_watch VALUES(?,0,0,?)',(uid,note))
            db.execute('INSERT INTO events(stamp,message) VALUES(1000,?)',('BMC 资源监控 · 设备 %d · 暂停'%uid+note,))
            db.execute('INSERT INTO resource_samples VALUES(?,1000,?)',(uid,json.dumps(dict(cpu=96.2,total=485016,free=192224))))
            db.execute('INSERT INTO resource_samples VALUES(?,2000,?)',(uid,json.dumps(dict(cpu=55.3,total=485016,free=164000))))
        r=self.post('resources',dict(id=uid,op='latest'))
        self.assertEqual(r['pause'],dict(time=1000,legacy=True,cpu=96.2,total=485016,free=192224))
        self.assertEqual(r['rows'][-1]['cpu'],55.3)
        self.assertFalse(r['enabled'])
        s.watch_settings(uid,True)
        self.assertIsNone(self.post('resources',dict(id=uid,op='latest'))['pause'])

    def test_resource_switch(self):
        from unittest.mock import patch
        uid=self.post('save',dict(ip='192.168.88.41',user='test',password='fixture'))['id']
        def op(name):
            return self.post('resources',dict(id=uid,op=name))
        tick=lambda: self.io_loop.run_sync(s.resource_tick)
        with patch.object(s,'probe',return_value=('online',dict(cpu=20,total=200000,free=100000,volumes=[dict(path='/conf',free=4096)]))) as probe:
            self.assertFalse(op('latest')['enabled'])
            tick()
            probe.assert_not_called()
            self.assertTrue(op('start')['enabled'])
            tick()
            due=op('latest')['due']
            self.assertAlmostEqual(due,s.time.time()+60,delta=3)
            self.assertEqual(op('start')['due'],due)
            tick()
            r=op('latest')
            self.assertEqual(r['mounts'][-1]['volumes'][0]['free'],4096)
            self.assertEqual(self.post('workbench',{'id':uid})['mounts'],r['mounts'])
            self.assertEqual(probe.call_count,1)
            self.assertEqual(op('latest')['rows'][-1]['ram'],50)
            self.assertFalse(op('pause')['enabled'])
            with s.database() as db:
                db.execute('UPDATE resource_watch SET due=0 WHERE device=?',(uid,))
            tick()
            self.assertEqual(probe.call_count,1)
            op('start')
            probe.return_value=('online',dict(cpu=88,total=200000,free=100000))
            tick()
            self.assertTrue(op('latest')['enabled'])
            for _ in range(4):
                with s.database() as db:db.execute('UPDATE resource_watch SET due=0 WHERE device=?',(uid,))
                tick()
            self.assertFalse(op('latest')['enabled'])
            self.assertIn('连续 5 次',op('latest')['note'])
            self.assertIn('88.00%',op('latest')['note'])

    def test_resource_pressure_streak(self):
        from unittest.mock import patch
        ids=[self.post('save',dict(ip='192.168.88.'+str(n),user='test',password='fixture'))['id'] for n in (142,143)]
        def state(uid):return self.post('resources',dict(id=uid,op='latest'))
        def toggle(uid,op):return self.post('resources',dict(id=uid,op=op))
        def tick(uid,metrics):
            with s.database() as db:
                db.execute('UPDATE resource_watch SET due=?',(s.time.time()+600,))
                db.execute('UPDATE resource_watch SET due=0 WHERE device=?',(uid,))
            with patch.object(s,'probe',return_value=('online',metrics)):
                self.io_loop.run_sync(s.resource_tick)
        high=dict(cpu=90,total=200000,free=100000)
        lowmem=dict(cpu=30,total=200000,free=10000)
        normal=dict(cpu=30,total=200000,free=100000)
        a,b=ids
        toggle(a,'start');toggle(b,'start')
        for _ in range(4):tick(a,high)
        self.assertTrue(state(a)['enabled'])
        self.assertIn('192.168.88.142',s.collector._stops)
        tick(b,lowmem)
        self.assertTrue(state(b)['enabled'])
        tick(a,normal)
        for _ in range(4):tick(a,lowmem)
        self.assertTrue(state(a)['enabled'])
        toggle(a,'pause');toggle(a,'start')
        for _ in range(4):tick(a,lowmem)
        self.assertTrue(state(a)['enabled'])
        tick(a,lowmem)
        self.assertFalse(state(a)['enabled'])
        self.assertIn('连续 5 次',state(a)['note'])
        self.assertIn('可用内存',state(a)['note'])
        self.assertTrue(state(b)['enabled'])
        tick(b,dict(cpu=None,total=200000,free=100000))
        self.assertFalse(state(b)['enabled'])
        self.assertIn('指标不可用',state(b)['note'])

    def test_resource_old_probe_cannot_stop_restarted_watch(self):
        from unittest.mock import patch
        outcomes=[('online',dict(cpu=20)),('offline',dict(reason='old offline')),RuntimeError('old error'),
                  ('online',dict(cpu=99,total=200000,free=100000))]
        for index,outcome in enumerate(outcomes):
            with self.subTest(outcome=index):
                uid=self.post('save',dict(ip='192.168.88.'+str(150+index),user='test',password='fixture'))['id']
                with s.database() as db:
                    db.execute('UPDATE resource_watch SET due=?',(s.time.time()+600,))
                s.watch_settings(uid,True)
                def delayed_probe(*args):
                    s.watch_settings(uid,False)
                    s.watch_settings(uid,True)
                    if isinstance(outcome,Exception):raise outcome
                    return outcome
                with patch.object(s,'probe',side_effect=delayed_probe):
                    self.io_loop.run_sync(s.resource_tick)
                with s.database() as db:
                    watch=db.execute('SELECT enabled,note FROM resource_watch WHERE device=?',(uid,)).fetchone()
                    self.assertEqual(tuple(watch),(1,''))
                    self.assertEqual(db.execute('SELECT count FROM resource_pressure WHERE device=?',(uid,)).fetchone()[0],0)
                    self.assertEqual(db.execute('SELECT count(*) FROM resource_samples WHERE device=?',(uid,)).fetchone()[0],0)

    def test_resource_history(self):
        from unittest.mock import patch
        uid=self.post('save',dict(ip='192.168.88.30',user='test',password='fixture'))['id']
        history=dict(id=uid,op='latest')
        sample=dict(id=uid,op='sample')
        with patch.object(s,'probe',return_value=('online',dict(cpu=12,ram=42,free=58,total=100,load='0.2',uptime=600,volumes=[dict(path='/conf',free=4096)]))) as probe:
            self.assertEqual(self.post('resources',history)['rows'],[])
            self.post('resources',dict(sample,ip='192.168.88.1'),400)
            with s.database() as db:
                db.execute("INSERT INTO process_guard VALUES('192.168.88.30',0,'compmanager 消失或身份变化','{}',2)")
            self.post('resources',sample,400)
            probe.assert_not_called()
            with s.database() as db:
                db.execute("UPDATE process_guard SET trip='可用内存不足' WHERE ip='192.168.88.30'")
            self.post('resources',sample)
            self.post('resources',sample,400)
            r=self.post('resources',history)
            self.assertEqual([v['cpu'] for v in r['rows']],[12])
            self.assertEqual(r['rows'][0]['ram'],42)
            self.assertEqual(r['mounts'][-1]['volumes'][0]['free'],4096)
            self.assertEqual(probe.call_count,1)
            self.post('processes',dict(device=uid,op='sample',epoch=2),400)
            start=self.post('processes',dict(device=uid,op='start',epoch=2))
            self.assertGreater(start['watch']['due'],s.time.time()+55)
            self.post('processes',dict(device=uid,op='pause'))
            self.assertNotIn('fixture',str(r))
            other=self.post('save',dict(ip='192.168.88.31',user='test',password='fixture'))['id']
            self.assertEqual(self.post('resources',dict(history,id=other))['rows'],[])

    def test_unified_minute(self):
        from unittest.mock import patch, Mock
        uid=self.post('save',dict(ip='192.168.88.42',user='test',password='fixture'))['id']
        resources=dict(id=uid,op='latest')
        remote=Mock()
        remote.run.return_value='G\t20\t8.59\t2\t512000\t250000\t7.60\t7.07\nH\tboot\t100\t1\t50\nP\t10\t10\tcompmanager\tS\t1\t40\t8\t128\t1\nE\t0'
        with patch.object(s,'probe') as probe, patch.object(s.real_debug,'remote_factory',return_value=remote):
            self.post('resources',dict(resources,op='start'))
            self.post('processes',dict(device=uid,op='start',mode='summary'))
            self.io_loop.run_sync(s.monitor_tick)
            self.io_loop.run_sync(s.monitor_tick)
            probe.assert_not_called()
            self.assertEqual(remote.run.call_count,1)
            r=self.post('resources',resources)
            proc=self.post('processes',dict(device=uid,op='latest'))
            self.assertEqual(r['mode'],'summary')
            self.assertTrue(r['enabled'])
            self.assertEqual(len(r['rows']),1)
            row=r['rows'][0]
            self.assertEqual(row['time'],proc['stamp'])
            self.assertEqual((row['total'],row['free'],row['cpu'],row['processCount']),(512000,250000,20,1))
            self.assertEqual(row['abnormalCount'],0)
            self.assertEqual(r['due'],proc['watch']['due'])
            self.assertLessEqual(proc['remaining'],60)
            self.post('resources',dict(resources,op='pause'))
            self.assertFalse(self.post('processes',dict(device=uid,op='latest'))['watch'])
            self.assertFalse(self.post('resources',resources)['enabled'])

    def test_origin(self):
        r=self.fetch('/api/save',method='POST',body='{}',headers={'Origin':'https://example.com','X-BMC':'1'})
        self.assertEqual(r.code,403)
class ProbeFormat(unittest.TestCase):
    def test_disk_pressure(self):
        import subprocess
        first='cpu 10 0 0 100 0 0 0 0'
        for busy,avail,expected in [(84,40000,True),(85,40000,False),(20,30000,False),(20,0,False)]:
            last='cpu %d 0 0 %d 0 0 0 0'%(10+busy,200-busy)
            result=subprocess.run(['sh','-c',s.diskspace.GUARD+'echo allowed'],
                                  env=dict(first=first,last=last,mem='200000 '+str(avail)),
                                  capture_output=True,timeout=2)
            self.assertEqual(b'allowed' in result.stdout,expected)
    def test_disk_sample(self):
        import subprocess
        mounts = """1 0 1:1 / / ro - squashfs /dev/root ro
2 1 2:1 / /var rw - tmpfs /dev/shm rw
3 1 2:1 /patched /usr/local/lib/libscrutiny.so rw - tmpfs /dev/shm rw
4 1 3:1 / /conf rw - jffs2 /dev/mtdblock1 rw
5 1 4:1 / /usr/local/media/cd rw - nfs host:/share rw
6 1 5:1 / /run rw - tmpfs /dev/shm rw
7 1 6:1 / /proc rw - proc proc rw
"""
        fake = """df(){
  printf '%s\\n' "$@" >&2
  echo '/dev/root 34816 34816 0 100% /'
  echo '/dev/shm 242483 42291 200192 17% /var'
  echo '/dev/mtdblock1'
  echo ' 8090 1024 7066 13% /conf'
  echo '/dev/shm 242483 164 242319 1% /run'
}
"""
        query=s.diskspace.QUERY.replace('/proc/self/mountinfo','/dev/stdin')
        run=subprocess.run(['sh','-c',fake+query.replace('df -k "$@" 2>/dev/null','df -k "$@"')],
                           input=mounts,text=True,capture_output=True,timeout=3,check=True)
        self.assertEqual(set(run.stderr.split()),{'-k','/','/conf','/var','/run'})
        raw=b'BMC:arch=armv7l\nBMC:up=1\n'+run.stdout.encode()
        info=s.parse_probe(raw)[1]
        rows={r['path']:r for r in info['volumes']}
        self.assertEqual(rows['/']['free'],0)
        self.assertTrue(rows['/']['ro'])
        self.assertEqual(rows['/conf']['used'],1024)
        self.assertEqual(rows['/run']['free'],242319)
        self.assertEqual(len(rows),4)
        self.assertNotIn('host:/share',run.stdout)
        self.assertEqual(s.parse_probe(raw.replace(b'8090',b'100'))[1]['volumes'][0]['path'],'/')
        self.assertNotIn('/conf',[r['path'] for r in s.parse_probe(raw.replace(b'8090',b'100'))[1]['volumes']])

    def test_missing_release_and_banner(self):
        import subprocess
        query=s.QUERY.replace('/etc/os-release','/nonexistent/bmc-test/os-release')
        output=subprocess.check_output(['/bin/sh','-c',query],timeout=5)
        status,info=s.parse_probe(b'Welcome\r\n'+output+b'Goodbye\n')
        self.assertEqual(status,'online')
        self.assertEqual(info['version'],'')
        self.assertTrue(info['arch'])
        self.assertGreaterEqual(info['uptime'],0)
        self.assertIn('cpu',info)

    def test_bmc_filesystem(self):
        raw=b'BMC:arch=armv7l\nBMC:up=42\nBMC:total=1000\nBMC:avail=400\nBMC:tmp=500 200\nBMC:load=0.10 0.30 0.66 2/88 600\n'
        d=s.parse_probe(raw)[1]
        self.assertEqual((d['total'],d['free']),(1000,400))
        self.assertNotIn('disk',d)
        self.assertNotIn('/tmp',s.QUERY)
        self.assertNotIn('core_pattern',s.RESOURCE_QUERY)
        self.assertEqual(d['loads'],[0.1,0.3,0.66])
        self.assertNotIn('disk',s.parse_probe(raw.replace(b'500 200',b'100 200'))[1])

    def test_partial(self):
        data=b'BMC:arch=armv7l\r\nBMC:up=42\nBMC:pattern=core=%p\nBMC:total=10\nBMC:version="v1"\n'
        status,info=s.parse_probe(data)
        self.assertEqual(status,'online')
        self.assertEqual(info['version'],'v1')
        self.assertEqual(info['pattern'],'core=%p')
        self.assertNotIn('ram',info)
        self.assertNotIn('cpu',info)
        self.assertEqual(s.parse_probe(data.replace(b'42',b'invalid'))[0],'unknown')
        self.assertEqual(s.parse_probe(b'Welcome\n')[0],'unknown')

if __name__ == '__main__': unittest.main()
