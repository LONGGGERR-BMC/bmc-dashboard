import unittest
import processes as p


def sample(total=1000, start=40, ticks=12, stamp=100):
    raw=('H\tboot\t%d\t2\t50\nP\t10\t10\tmy ) app\tS\t1\t%d\t20\t128\n'
         'T\t10\t10\tmain\tS\t1\t%d\t8\t0\nT\t10\t20\tworker\tD\t1\t41\t%d\t0\nE\t0\n')%(total,start,start,ticks)
    return p.parse(raw,stamp)


class Monitor(unittest.TestCase):
    def test_identity_and_cpu(self):
        a=sample()
        b=sample(1200,ticks=22,stamp=160)
        rows=p.render([a,b],None)['processes']
        self.assertEqual(rows[0]['trend'],[[100,128],[160,128]])
        thread=rows[0]['threads'][1]
        self.assertEqual((thread['cpu'],thread['d']),(10,2))
        c=sample(1400,start=41,stamp=220)
        row=p.render([a,b,c],None)['processes'][0]
        self.assertIsNone(row['cpu'])
        self.assertEqual(len(row['trend']),1)
        self.assertEqual(row['threads'][1]['d'],1)

    def test_bad_or_incomplete(self):
        for data in ('','H\tboot\t100\t1\t1\n','H\tboot\t100\t1\t1\nE\t0'):
            with self.assertRaises(ValueError):p.parse(data,1)

    def test_gap_and_reboot(self):
        a=sample()
        for b in [sample(1200,stamp=500),dict(sample(1200,stamp=160),boot='new')]:
            row=p.render([a,b],None)['processes'][0]
            self.assertEqual(row['threads'][1]['d'],1)
            self.assertIsNone(row['cpu'])


class CacheTests(unittest.TestCase):
    def test_cache_offline_and_wrong_device(self):
        import sqlite3
        from unittest.mock import Mock
        db=sqlite3.connect(':memory:')
        db.execute('CREATE TABLE realdebug(device INTEGER,state TEXT)')
        manager=Mock(database=lambda:db,live_lock=p.threading.Lock(),operation_locks={})
        manager.device.return_value={'ip':'192.0.2.1'}
        remote=manager.remote_factory.return_value
        remote.run.return_value='G\t20\t8.59\t2\nH\tboot\t100\t1\t5\nP\t1\t1\tinit\tS\t0\t10\t20\t10\nE\t0'
        monitor=p.Monitor(manager)
        self.assertIsNone(monitor.handle(dict(op='latest',device=1)))
        self.assertFalse(remote.run.called)
        self.assertFalse(monitor.handle(dict(op='sample',device=1))['cached'])
        self.assertTrue(monitor.handle(dict(op='sample',device=1))['cached'])
        self.assertEqual(remote.run.call_count,1)
        with self.assertRaises(ValueError):monitor.handle(dict(op='sample',device=1,command='bad'))
        manager.device.return_value={'ip':'192.0.2.2'}
        self.assertIsNone(monitor.handle(dict(op='latest',device=1)))
        db.close()

    def test_mleak_only_matches_current_thread(self):
        import sqlite3,json
        db=sqlite3.connect(':memory:')
        db.executescript('CREATE TABLE realdebug(device,state); CREATE TABLE allocation_snapshots(id,stamp,stats,body);')
        snap=sample()
        snap['processes']['10']['name']='IPMIMain'
        state=dict(phase='debug',current=dict(boot='boot',target=[['10','40']]))
        db.execute('INSERT INTO realdebug VALUES(1,?)',(json.dumps(state),))
        stats=dict(pid=10,source='device:1 via SSH loopback',live_bytes=200)
        body=dict(shown=2,total=20,blocks=[dict(tid=20,thread='worker',size=100),dict(tid=20,thread='old',size=25)])
        db.execute('INSERT INTO allocation_snapshots VALUES(1,90,?,?)',(json.dumps(stats),json.dumps(body)))
        self.assertEqual(p.allocation_link(db,1,snap)['groups'],{'20':[1,100]})
        snap['boot']='another'
        self.assertIsNone(p.allocation_link(db,1,snap))
        db.close()




class Protection(unittest.TestCase):
    def setUp(self):
        import sqlite3
        from unittest.mock import Mock, patch
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE realdebug(device INTEGER,state TEXT)')
        self.m=Mock(database=lambda:self.db,live_lock=p.threading.Lock(),operation_locks={})
        self.m.device.return_value={'ip':'192.0.2.10'}
        self.remote=self.m.remote_factory.return_value
        self.raw='G\t20\t8.59\t2\nH\tboot\t100\t1\t50\nP\t10\t10\tcompmanager\tS\t1\t40\t8\t128\t1\nE\t0'
        self.remote.run.return_value=self.raw
        self.monitor=p.Monitor(self.m)
        clock=patch('processes.time.time',return_value=1000)
        self.clock=clock.start()
        self.addCleanup(clock.stop)

    def request(self,op='sample',**kwargs):
        return self.monitor.handle(dict(device=1,op=op,**kwargs))

    def test_anomaly_count_uses_current_evidence(self):
        self.assertEqual(self.request()['anomalies'],[])
        self.clock.return_value+=301
        self.remote.run.return_value=self.raw.replace('E\t0','P\t11\t11\tworker\tZ\t1\t42\t8\t128\t1\nE\t0')
        self.assertEqual([a['pid'] for a in self.request()['anomalies']],[11])
        self.clock.return_value+=301
        self.remote.run.return_value='STOP\tmemory'
        self.assertEqual([a['pid'] for a in self.request()['anomalies']],[11])
        self.clock.return_value+=301
        self.remote.run.return_value=self.raw.replace('\tS\t','\tZ\t')
        result=self.request()
        self.assertTrue(result['trip'])
        self.assertEqual([a['pid'] for a in result['anomalies']],[10])
        self.assertEqual(self.request('latest')['anomalies'],result['anomalies'])

    def test_anomaly_count_no_sample_or_changed_identity(self):
        self.remote.run.return_value='STOP\tcpu'
        self.assertIsNone(self.request()['anomalies'])
        self.clock.return_value+=301
        self.remote.run.return_value=self.raw
        self.request()
        self.clock.return_value+=301
        self.remote.run.return_value=self.raw.replace('\t40\t','\t44\t')
        self.assertEqual([a['name'] for a in self.request()['anomalies']],['compmanager'])

    def test_slow_sample_keeps_one_minute_and_incident(self):
        self.request('start')
        def slow(*args,**kwargs):
            self.clock.return_value+=5
            return self.raw.replace('\tS\t','\tZ\t')
        self.remote.run.side_effect=slow
        self.monitor.tick()
        result=self.request('latest')
        self.assertEqual(result['remaining'],55)
        self.assertEqual(result['incident']['stamp'],1005)
        self.assertFalse(result['watch'])

    def test_server_watch_persists_and_pauses(self):
        self.monitor.tick()
        self.assertTrue(self.request('start')['watch'])
        self.remote.run.assert_not_called()
        self.monitor=p.Monitor(self.m)
        self.monitor.tick()
        self.clock.return_value+=59
        self.monitor.tick()
        self.assertEqual(self.remote.run.call_count,1)
        self.assertTrue(self.request('latest')['watch'])
        with self.assertRaises(ValueError): self.request('start')
        self.clock.return_value+=1
        self.remote.run.return_value='STOP\tcpu'
        self.monitor.tick()
        self.assertTrue(self.request('latest')['deferred'])
        self.clock.return_value+=60
        self.remote.run.return_value=self.raw
        self.monitor.tick()
        self.assertFalse(self.request('latest')['deferred'])
        self.assertFalse(self.request('pause')['watch'])
        self.clock.return_value+=301
        self.monitor.tick()
        self.assertEqual(self.remote.run.call_count,3)

    def test_auto_critical_stop_never_restarts_on_ack(self):
        self.request('start')
        self.monitor.tick()
        self.clock.return_value+=301
        self.remote.run.return_value=self.raw.replace('\t40\t','\t44\t')
        self.monitor.tick()
        result=self.request('latest')
        self.assertTrue(result['trip'])
        self.assertFalse(result['watch'])
        with self.assertRaises(ValueError): self.request('start')
        self.clock.return_value+=301
        self.request('reset',confirm=True)
        self.monitor.tick()
        self.assertEqual(self.remote.run.call_count,2)

    def test_watch_target_and_deep(self):
        with self.assertRaises(ValueError): self.request('start',mode='deep',confirm=True)
        self.remote.run.return_value=self.raw.replace('compmanager','helper')
        self.request()
        with self.assertRaises(ValueError): self.request('start',mode='target',pid=10,start=41)
        self.request('start',mode='target',pid=10,start=40)
        self.monitor.tick()
        self.assertEqual(self.remote.run.call_count,1)
        self.clock.return_value+=60
        self.remote.run.return_value='STOP\tidentity'
        self.monitor.tick()
        self.assertEqual(self.request('latest')['watch']['mode'],'summary')
        self.assertEqual(self.remote.run.call_count,2)

    def test_exits_summary_only(self):
        self.db.execute("CREATE TABLE alerts(stamp,message,delivery,retry)")
        rows=''.join('P\t%d\t%d\t%s\tS\t1\t40\t8\t128\t1\n'%(n,n,name)
                     for n,name in [(20,'IPMIMain'),(30,'MCTPMain')])
        raw=self.raw.replace('E\t0',rows+'E\t3\t51,52,53')
        self.remote.run.return_value=raw
        result=self.request(mode='summary')
        self.assertEqual(result['trip'],'')
        self.assertEqual(result['exited'],[51,52,53])
        self.assertEqual(self.request('latest')['exited'],[51,52,53])
        self.assertEqual(self.remote.run.call_count,1)
        self.assertEqual(self.db.execute('SELECT count(*) FROM alerts').fetchone()[0],0)
        snap=p.parse(raw,1000)
        for mode in ('deep','target'):
            self.assertTrue(p.validate(dict(snap,mode=mode),{},None,None))
        for bad in (raw.replace('MCTPMain','other'),raw.replace('\tS\t','\tD\t'),
                    raw.replace('E\t3\t51,52,53','E\t4'),raw.replace('E\t3\t51,52,53','E\t1')):
            self.assertTrue(p.validate(dict(p.parse(bad,1000),mode='summary'),{},None,None))
        for bad in ('3\t51,51,52','3\t51,52','1\t10','1\tbad','-1','4\t51,52,53,54'):
            with self.assertRaises(ValueError): p.parse(raw.split('E\t')[0]+'E\t'+bad,1000)
        self.clock.return_value+=301
        self.remote.run.return_value=raw.replace('\t40\t','\t41\t')
        self.assertIn('compmanager',self.request()['trip'])

    def test_trip_evidence_separate_from_history(self):
        self.request()
        self.clock.return_value=1301
        self.remote.run.return_value=self.raw.replace('G\t20','G\t55.13').replace('E\t0','E\t3')
        r=self.request()
        self.assertIn('3 条',r['deferred'])
        self.assertEqual(r['pressure']['cpu'],20)
        self.assertEqual(r['incident']['pressure']['cpu'],55.13)
        self.assertEqual(r['incident']['stamp'],1301)
        self.assertEqual(r['incident']['critical'][0]['name'],'compmanager')
        self.assertEqual(self.request('latest')['incident'],r['incident'])
        self.clock.return_value=1602
        self.assertFalse(self.request('latest')['trip'])
        self.remote.run.return_value='STOP\tmemory'
        self.assertNotIn('incident',self.request())
        self.assertEqual(self.remote.run.call_count,3)

    def test_old_trip_and_zombie(self):
        self.remote.run.return_value=self.raw.replace('E\t0','E\t3')
        with unittest.mock.patch.object(p,'validate',return_value='进程记录缺失或关键进程状态异常'):
            self.request()
        r=self.request('latest')
        self.assertIn('3 条',r['deferred'])
        self.assertNotIn('stamp',r)
        snap=p.parse(self.raw.replace('\tS\t','\tZ\t'),100)
        self.assertIn('compmanager',p.validate(snap,{},None,None))

    def test_modes_cache_and_identity(self):
        self.assertEqual(self.request(mode='summary')['processes'][0]['count'],1)
        self.assertTrue(self.request()['cached'])
        with self.assertRaises(ValueError): self.request(mode='deep',confirm=False)
        with self.assertRaises(ValueError): self.request(mode='target',pid=True)
        with self.assertRaises(ValueError): self.request(mode='target',pid=10,start=40)
        self.clock.return_value=1301
        self.remote.run.return_value=self.raw.replace('E\t0','T\t10\t10\tmain\tD\t1\t40\t8\t0\t1\nE\t0')
        self.assertEqual(self.request(mode='target',pid=10,start=40)['mode'],'target')
        self.clock.return_value=1602
        self.assertEqual(self.request(mode='deep',confirm=True)['mode'],'deep')
        self.assertEqual(self.remote.run.call_count,3)

    def test_transient_failures_auto_recover(self):
        self.db.execute('CREATE TABLE alerts(stamp,message,delivery,retry)')
        self.request()
        for failure in ['STOP\tmemory','STOP\tcpu','STOP\tmetrics','STOP\tbudget','STOP\tpriority',
                        'incomplete',TimeoutError(),self.raw.replace('E\t0','E\t4')]:
            self.clock.return_value+=301
            self.remote.run.side_effect=failure if isinstance(failure,Exception) else None
            self.remote.run.return_value=failure
            r=self.request()
            self.assertFalse(r['trip'])
            self.assertTrue(r['deferred'])
            self.assertEqual(r['remaining'],60)
            calls=self.remote.run.call_count
            self.monitor=p.Monitor(self.m)
            self.assertEqual(self.request('latest')['deferred'],r['deferred'])
            self.clock.return_value+=59
            self.assertTrue(self.request()['deferred'])
            self.assertEqual(self.remote.run.call_count,calls)
            self.clock.return_value+=1
            self.remote.run.side_effect=None
            self.remote.run.return_value=self.raw
            ok=self.request()
            self.assertFalse(ok['deferred'] or ok['trip'] or ok['cached'])
        self.assertEqual(self.db.execute('SELECT count(*) FROM alerts').fetchone()[0],0)

    def test_critical_alert_once_after_delay(self):
        self.db.execute('CREATE TABLE alerts(stamp,message,delivery,retry)')
        self.request()
        self.clock.return_value+=301
        self.remote.run.return_value='STOP\tmemory'
        self.assertTrue(self.request()['deferred'])
        self.clock.return_value+=301
        self.remote.run.return_value=self.raw.replace('\t40\t','\t42\t')
        self.assertIn('compmanager',self.request()['trip'])
        self.monitor=p.Monitor(self.m)
        self.clock.return_value+=600
        self.assertTrue(self.request()['trip'])
        self.assertEqual(self.remote.run.call_count,3)
        self.assertEqual(self.db.execute('SELECT count(*) FROM alerts').fetchone()[0],1)
        self.assertFalse(self.request('reset',confirm=True)['trip'])

    def test_identity_stop_for_critical_target(self):
        self.request()
        self.clock.return_value+=301
        self.remote.run.return_value='STOP\tidentity'
        self.assertIn('compmanager',self.request(mode='target',pid=10,start=40)['trip'])

    def test_ordinary_target_exit_never_reuses_pid(self):
        self.remote.run.return_value=self.raw.replace('compmanager','helper')
        self.request()
        self.clock.return_value+=301
        self.remote.run.return_value='STOP\tidentity'
        result=self.request(mode='target',pid=10,start=40)
        self.assertTrue(result['deferred'])
        self.assertTrue(result['needSummary'])
        self.assertFalse(result['trip'])
        self.assertFalse(result['targets'])

    def test_reboot_refreshes_baseline(self):
        self.request()
        self.clock.return_value+=301
        self.remote.run.return_value=self.raw.replace('boot','other')
        self.assertTrue(self.request()['needSummary'])
        self.clock.return_value+=301
        self.assertFalse(self.request()['deferred'])

    def test_critical_restart_and_timeout(self):
        self.request()
        self.clock.return_value=1301
        self.remote.run.return_value=self.raw.replace('\t40\t','\t41\t')
        self.assertIn('compmanager',self.request()['trip'])
        self.assertTrue(self.request('latest')['trip'])
        self.assertEqual(self.request('latest')['stamp'],1000)

    def test_bad_data(self):
        self.remote.run.return_value='incomplete'
        self.assertTrue(self.request()['deferred'])
        self.assertEqual(self.remote.run.call_count,1)

    def test_stale_selection(self):
        self.request()
        self.clock.return_value+=301
        with self.assertRaisesRegex(ValueError,'身份'):
            self.request(mode='target',pid=10,start=39)
        self.assertEqual(self.remote.run.call_count,1)

    def test_cpu_deferred(self):
        self.remote.run.return_value='G\t92.5\t0.05\t0\nSTOP\tcpu\n'
        self.assertIn('92.50%',self.request()['deferred'])
        self.assertIn('85%',self.request('latest')['deferred'])
        self.assertEqual(self.remote.run.call_count,1)

    def test_pressure_changes(self):
        a=dict(sample(),mode='deep',pressure=dict(cpu=12,load=8,blocked=1))
        b=dict(sample(1200,stamp=401),mode='deep',pressure=dict(cpu=14,load=9,blocked=3))
        a['processes']['10']['threads']['20']['state']='S'
        current=p.render([a,b],None)['pressure']
        self.assertEqual((current['blockedDelta'],current['dDelta']),(2,1))
        self.assertNotIn('dDelta',p.render([a,dict(b,mode='summary')],None)['pressure'])

    def test_shared_gate(self):
        with p.collector.GATE:
            with self.assertRaises(ValueError): self.request()
        self.assertFalse(self.remote.run.called)

    def test_reset_blocks_old_pollers(self):
        self.remote.run.return_value=self.raw.replace('\tS\t','\tZ\t')
        self.assertTrue(self.request()['trip'])
        with self.assertRaises(ValueError): self.request('reset',confirm=True)
        self.clock.return_value=1400
        self.assertEqual(self.request('reset',confirm=True)['epoch'],1)
        with self.assertRaises(ValueError): self.request()
        self.assertEqual(self.remote.run.call_count,1)

    def test_target_still_available_after_sixty_samples(self):
        self.request()
        self.remote.run.return_value=self.raw.replace('E\t0','T\t10\t10\tmain\tS\t1\t40\t8\t0\t1\nE\t0')
        for i in range(61):
            self.clock.return_value+=301
            result=self.request(mode='target',pid=10,start=40)
        self.assertEqual(result['targets'][0]['pid'],10)

    def test_bad_thread_count_no_alert(self):
        self.db.execute('CREATE TABLE alerts(stamp,message,delivery,retry)')
        self.request()
        self.clock.return_value+=301
        self.assertTrue(self.request(mode='target',pid=10,start=40)['deferred'])
        self.assertTrue(self.request()['deferred'])
        self.assertEqual(self.db.execute('SELECT count(*) FROM alerts').fetchone()[0],0)

    def test_five_minute_cpu(self):
        a=dict(sample(),mode='summary')
        b=dict(sample(1200,stamp=403),mode='summary')
        self.assertEqual(p.render([a,b],None)['processes'][0]['cpu'],0)

class OfflineShell(unittest.TestCase):
    def setUp(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        folder=TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        self.write('loadavg','0.25 0.08 0.12 1/32 1')
        self.write('uptime','120.00 13.40')
        self.write('meminfo','MemTotal: 512000 kB\nMemAvailable: 250000 kB')
        self.write('sys/kernel/random/boot_id','fixture')
        self.setUpStat()

    def setUpStat(self):
        self.write('stat','cpu  100 0 0 200 10 0 0 0\ncpu0 100 0 0 200 10 0 0 0\nintr 0')
        self.write('later','cpu 120 0 0 250 40 0 0 0 99 88\ncpu0 0 0\nprocs_blocked 3')
        self.write('self/smaps','KernelPageSize:        4 kB')
        for n in (10,20):
            stat=f'{n} (test proc) S 1 0 0 0 0 0 0 0 0 0 8 3 0 0 20 0 1 0 40 50000 12'
            self.write(f'{n}/stat',stat)
            self.write(f'{n}/task/{n}/stat',stat)

    def write(self,path,value):
        f=self.root/'proc'/path
        f.parent.mkdir(parents=True,exist_ok=True)
        f.write_text(value+'\n')

    def shell(self,mode):
        import subprocess
        script=p.script(mode,10,[],40).replace('/proc/','./proc/')
        script=script.replace('sleep 2','cp ./proc/later ./proc/stat')
        return subprocess.run(['sh'],input=script,cwd=self.root,text=True,capture_output=True,
                              check=True,timeout=4).stdout

    def test_exited_pids_vs_unreadable_stat(self):
        # Simulate paths expanded before short-lived tasks exit.
        import subprocess
        def run(extra):
            self.setUpStat()
            cmd=p.script('summary',None,[]).replace('set -- /proc/[0-9]*/stat',
                'set -- /proc/[0-9]*/stat '+extra).replace('/proc/','./proc/')
            cmd=cmd.replace('sleep 2','cp ./proc/later ./proc/stat')
            raw=subprocess.check_output(['sh'],input=cmd,cwd=self.root,text=True,timeout=4)
            return p.parse(raw,0)
        for n in (1,2,3,4):
            result=run(' '.join('/proc/%d/stat'%pid for pid in range(31,31+n)))
            self.assertEqual(result['missed'],n)
            self.assertEqual(result['exited'],list(range(31,31+n)) if n<=3 else [])
        self.write('31/status','still exists')
        self.assertEqual(run('/proc/31/stat')['exited'],[])
        self.write('31/stat','invalid')
        self.assertEqual(run('/proc/32/stat')['exited'],[])

    def test_busybox_exit_checks(self):
        import shutil
        from unittest.mock import patch
        if not shutil.which('busybox'):
            self.skipTest('BusyBox is not installed')
        original=p.script
        def busybox_script(*args):
            return original(*args).replace('exec awk ','exec busybox awk ').replace('$(awk ','$(busybox awk ')
        with patch.object(p,'script',busybox_script):
            self.test_exited_pids_vs_unreadable_stat()

    def test_target_precheck(self):
        import subprocess
        script=p.script('target',10,[],39).replace('/proc/','./proc/')
        script=script.replace('sleep 2','cp ./proc/later ./proc/stat')
        output=subprocess.check_output(['sh'],input=script,text=True,cwd=self.root)
        self.assertEqual(output,'STOP\tidentity\n')

    def test_load_is_context_not_cpu(self):
        self.write('loadavg','8.59 7.60 7.07 1/40 2')
        snap=p.parse(self.shell('summary'),0)
        self.assertEqual(snap['resources']['total'],512000)
        self.assertEqual(snap['resources']['free'],250000)
        self.assertEqual(snap['resources']['loads'],[8.59,7.6,7.07])
        self.assertEqual(snap['pressure'],dict(cpu=20,load=8.59,blocked=3))
        self.setUpStat()
        self.write('loadavg','invalid')
        self.assertIsNone(p.parse(self.shell('summary'),0)['pressure']['load'])

    def test_cpu_guard(self):
        for user,idle,reason in [(185,215,'cpu'),(196,204,'cpu'),(100,200,'metrics'),(99,220,'metrics')]:
            self.setUpStat()
            self.write('later',f'cpu {user} 0 0 {idle} 10 0 0 0 99 88\ncpu0 0 0\nprocs_blocked 4')
            raw=self.shell('deep')
            self.assertIn('STOP\t'+reason,raw)
            self.assertNotIn('P\t10',raw)

    def test_scope(self):
        for mode,expected in [('summary',{'10':0,'20':0}),('target',{'10':1}),('deep',{'10':1,'20':1})]:
            self.setUpStat()
            rows=p.parse(self.shell(mode),0)['processes']
            self.assertEqual({k:len(v['threads']) for k,v in rows.items()},expected)
            self.assertEqual(rows['10']['rss'],48)
            self.assertEqual(rows['10']['count'],1)

    def test_stop_before_scan(self):
        self.write('meminfo','MemTotal: 512000 kB\nMemAvailable: 50000 kB')
        self.assertIn('STOP\tmemory',self.shell('deep'))


if __name__=='__main__': unittest.main()
