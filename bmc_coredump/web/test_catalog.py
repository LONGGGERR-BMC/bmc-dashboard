import unittest,sqlite3
import catalog,processes

class Catalog(unittest.TestCase):
    def test_match(self):
        self.assertEqual(catalog.match('armv7l','arm-linux-gnueabi'),'same')
        self.assertEqual(catalog.match('armv7l','aarch64-linux-gnu'),'different')
        self.assertEqual(catalog.match('','x86_64'),'unknown')

    def test_config(self):
        db=sqlite3.connect(':memory:')
        db.execute('create table devices(id integer, ip text)')
        db.execute("insert into devices values(1,'192.0.2.1')")
        item=dict(name='worker',path='/opt/app',start='systemd',depends=['logger'],arch='arm')
        catalog.save(db,1,'192.0.2.1',item)
        self.assertEqual(catalog.configs(db,1,'192.0.2.1'),[item])
        self.assertEqual(catalog.configs(db,2,'192.0.2.1'),[])
        for patch in [dict(name='a;sh'),dict(depends=['worker']),dict(path='/a/../b'),dict(exec='x')]:
            with self.assertRaises(ValueError):
                catalog.save(db,1,'192.0.2.1',dict(item,**patch))
        with self.assertRaises(ValueError):
            catalog.save(db,1,'192.0.2.2',item)

    def test_metadata(self):
        raw='H\tboot\t100\t2\t1\nP\t1\t1\tinit\tS\t0\t1\t2\t10\t1\tsystemd:init.service\nE\t0\n'
        self.assertEqual(processes.parse(raw,1)['processes']['1']['launch'],'systemd:init.service')
        self.assertNotIn('/etc/init.d/',processes.script('summary',None,[]))
        self.assertIn('/etc/init.d/',processes.script('summary',None,[],catalog=True))

    def test_target_not_all(self):
        import json,zlib,threading
        from unittest.mock import Mock
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE realdebug(device INTEGER,state TEXT)')
        m=Mock(database=lambda:db,live_lock=threading.Lock(),operation_locks={})
        m.device.return_value={'ip':'192.0.2.1'}
        monitor=processes.Monitor(m)
        for i,mode in enumerate(('summary','target')):
            snap=processes.parse('H\tboot\t100\t2\t1\nP\t1\t1\tinit\tS\t0\t1\t2\t10\t1\nE\t0',1+i)
            snap.update(ip='192.0.2.1',mode=mode)
            db.execute('insert into process_samples(device,body) values(1,?)',(zlib.compress(json.dumps(snap).encode()),))
        self.assertEqual(monitor.handle(dict(op='latest',device=1),catalog=True)['stamp'],1)
        self.assertEqual(monitor.handle(dict(op='latest',device=1))['stamp'],2)
        self.assertFalse(m.remote_factory.called)

class Detection(unittest.TestCase):
    def test_app_hints(self):
        raw='H\tboot\t100\t2\t1\nM\t18081 8080\nP\t8\t8\tworker\tS\t1\t2\t10\t4\t1\tunknown\nE\t0'
        self.assertEqual(processes.parse(raw,1)['mleak_ports'],[18081,8080])
        self.assertNotIn('history_',processes.script('summary',None,[]))
        self.assertIn('history_',processes.script('summary',None,[],catalog=True))

    def test_bounded_identity(self):
        import asyncio,time,memory
        from unittest.mock import AsyncMock,patch
        ip='192.168.12.130'
        rows=[dict(pid=i,name='worker',start=i) for i in (4,5)]
        ports=memory.SITE['mleak_ports'][:3]
        now=int(time.time())
        d=dict(rows=rows,stamp=now,warning='',watching=False,_ports=ports,_boot='a')
        answer=dict(stats=dict(proc='worker',pid=5,live_bytes=40,live_blocks=1,vm_rss_kb=2),checked=now)
        with patch.object(memory,'live',new_callable=AsyncMock,return_value=answer) as read, patch.object(memory,'endpoint',side_effect=lambda req,*a:ip+':'+str(req['port'])),patch.object(memory,'sources',return_value={}),patch.object(catalog,'_recent',{}):
            asyncio.run(catalog.detect(d.copy(),dict(op='open',device=5,ip=ip),{},None,None))
            self.assertEqual(read.await_count,2)
            self.assertNotIn('leak',rows[0])
            self.assertEqual(rows[1]['leak']['state'],'enabled')
            self.assertEqual(rows[1]['leak']['port'],ports[0])
            asyncio.run(catalog.detect(d.copy(),dict(op='open',device=5,ip=ip),{},None,None))
            self.assertEqual(read.await_count,2)
            read.reset_mock()
            for op in ('latest','save'):
                asyncio.run(catalog.detect(d.copy(),dict(op=op,device=6,ip=ip),{},None,None))
            self.assertFalse(read.called)

    def test_new_failure_replaces_old_match(self):
        import asyncio,time,memory
        from unittest.mock import AsyncMock,patch
        ip='192.168.12.131'
        ports=memory.SITE['mleak_ports'][:2]
        address=ip+':'+str(ports[0])
        rows=[dict(pid=4,name='worker',start=1)]
        now=int(time.time())
        d=dict(rows=rows,stamp=now-30,warning='',watching=False,_ports=ports,_boot='a')
        old=dict(stats=dict(proc='worker',pid=4,live_bytes=40,live_blocks=1,vm_rss_kb=2),checked=now-20)
        with patch.object(memory,'cache',{address:dict(result=old,due=time.monotonic()-5)}),patch.object(memory,'live',new_callable=AsyncMock,side_effect=ValueError) as read,patch.object(memory,'endpoint',return_value=address),patch.object(memory,'sources',return_value={}),patch.object(catalog,'_recent',{}):
            response=asyncio.run(catalog.detect(d,dict(op='refresh',device=5,ip=ip),{},None,None))
            self.assertEqual(read.await_count,1)
            self.assertNotIn('leak',rows[0])
            self.assertEqual(response['detection'],'partial')
