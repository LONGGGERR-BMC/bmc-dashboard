"""Offline regression and optional authentic capture replay."""
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from isolated_server import isolated_server
import core_analysis as ca
from core_worker import extract, frames


def setUpModule():
    global s
    s = isolated_server()


class Analysis(unittest.TestCase):
    def test_source_digest_not_symbol_pack(self):
        temp=Path(tempfile.mkdtemp())
        (temp/'archives').mkdir()
        archive=temp/'archives'/'upload'
        archive.write_bytes(b'example')
        row=dict(id=1,artifact=str(archive),digest='2'*64)
        cfg=dict(project=str(Path.cwd()),sources={'abcd':{'main.c':'a'*64}})
        with patch.object(ca,'profile',return_value=cfg),patch.object(ca.shutil,'which',return_value='/usr/bin/true'),patch.object(ca.subprocess,'run') as run:
            with self.assertRaises(ValueError):
                ca.execute(temp,row)
        self.assertIsNone(json.loads(run.call_args.kwargs['env']['BMC_ANALYSIS'])['symbol_sha'])

    def test_symbol_archive_paths(self):
        import paired_symbols
        home=Path(tempfile.mkdtemp())
        with tarfile.open(home/'syms','w:gz') as t:
            member=tarfile.TarInfo('tree/../usr/bin/app')
            member.size=1
            t.addfile(member,io.BytesIO(b'X'))
        with patch.object(paired_symbols,'layout',return_value=(None,{})):
            with self.assertRaisesRegex(ValueError,'路径'):
                paired_symbols.apply(home/'syms',home,'/usr/bin/app',[])
        self.assertFalse((home/'candidates').exists())

    def test_stacks(self):
        log='#0  provisional\nThread 2 (LWP 17):\n#0  foo () at example.c:34\n  n = 12\nThread 1 (LWP 8):\n#0  ??\nEND_THREAD_STACKS\n#0  foo () at example.c:34'
        stack=frames(log)
        self.assertEqual(len(stack),2)
        self.assertEqual(stack[0]['location'],'example.c:34')
        self.assertIn('n = 12',stack[0]['locals'])
        self.assertNotEqual(stack[0]['thread'],stack[1]['thread'])

    def test_location_with_unreadable_argument(self):
        text='Thread 1 (LWP 1):\n#0  demo (p=<error: Cannot access memory at address 0x3>) at lib/demo.c:12'
        self.assertEqual(frames(text)[0]['location'],'lib/demo.c:12')

    def test_bundle(self):
        for name in ['rootfs/../../escape','rootfs/usr/bin/app']:
            tmp=Path(tempfile.mkdtemp())
            with tarfile.open(tmp/'a','w:gz') as tar:
                for file,content in [('core',b'core'),(name,b'different'),('SHA256SUMS',b'0'*64+b'  '+name.encode()+b'\n')]:
                    m=tarfile.TarInfo('CoreDump_test/'+file)
                    m.size=len(content)
                    tar.addfile(m,io.BytesIO(content))
            with self.assertRaises(ValueError):
                extract(tmp/'a',tmp/'out',hashlib.sha256(b'core').hexdigest())
            self.assertFalse((tmp/'escape').exists())

    def test_queue(self):
        with self.assertRaises(ValueError):
            ca.command(s.database,dict(id=999,op='start'))
        with self.assertRaises(ValueError):
            ca.command(s.database,dict(id=1,op='start',project='/other'))
        engine=s.engine
        path=engine.directory()/'upload'
        path.write_bytes(b'invalid')
        engine.record(0,'local','test','unique-test','0'*64,path,{})
        with s.database() as db:
            uid=db.execute('SELECT id FROM captures WHERE fingerprint=?',('unique-test',)).fetchone()[0]
        self.assertEqual(ca.command(s.database,dict(id=uid,op='start'))['state'],'queued')
        with patch.object(ca,'execute',side_effect=ValueError('校验失败')):
            ca.step(s.database,s.HOME)
        self.assertEqual(ca.command(s.database,dict(id=uid,op='get'))['state'],'failed')
        with s.database() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM analyses WHERE capture=?',(uid,)).fetchone()[0],1)

    def test_no_line_numbers_is_partial(self):
        path=s.engine.directory()/'upload'
        path.write_bytes(b'fixture')
        s.engine.record(0,'local','test','partial-test','0'*64,path,{})
        uid=s.engine.state()['captures'][0]['id']
        with patch.object(ca,'execute',return_value={'frames':[{'location':''}],'issues':['缺少符号']}):
            ca.step(s.database,s.HOME)
        self.assertEqual(ca.command(s.database,dict(id=uid,op='get'))['state'],'partial')

    @unittest.skipUnless(os.environ.get('CORE_REPLAY'),'需要指定真实 BusyBox 现场包')
    def test_real(self):
        project=os.environ.get('CORE_REPLAY_PROJECT')
        self.assertTrue(project,'请设置 CORE_REPLAY_PROJECT 指向匹配的本地构建工程')
        (s.HOME/'core-analysis.json').write_text(json.dumps(dict(project=project,gdb=os.getenv('CORE_REPLAY_GDB'))))
        path=s.engine.directory()/'upload'
        shutil.copyfile(os.environ['CORE_REPLAY'],path)
        self.assertTrue(s.engine.upload(path,'original.tar.gz'))
        uid=s.engine.state()['captures'][0]['id']
        ca.step(s.database,s.HOME)
        result=ca.command(s.database,dict(id=uid,op='get'))
        print('Evidence',s.HOME,result['state'],result.get('note'))
        self.assertEqual(result['state'],'done')
        report=result['report']
        self.assertEqual(report['digest'],'9a17c3700d45fd27306d58984dc035c751bc073d6dc1e5fbe473d52ef99c0341')
        hit=next(f for f in report['frames'] if f['location'].endswith('procps/kill.c:265'))
        self.assertIn('pid = 23511',hit['locals'])
        self.assertIn('kill(pid, signo)',hit['source'])
        self.assertIn('SIGABRT',report['signal'])
        self.assertEqual(report['symbols'][0]['status'],'重编校验通过')
        print(report['signal'],len(report['frames']),hit['location'],report['symbols'][0]['match'])


class ArmReplay(unittest.TestCase):
    @unittest.skipUnless(os.getenv('CORE_ARM_REPLAY'),'需提供 ARM 回调现场和解析配置目录')
    def test_arm_callback(self):
        import sqlite3
        import runpy
        import offline_gdb
        import site_config
        src=Path(os.environ['CORE_ARM_REPLAY'])
        home=Path(tempfile.mkdtemp())
        shutil.copyfile(src/'core-analysis.json',home/'core-analysis.json')
        with sqlite3.connect((src/'inventory.db').as_uri()+'?mode=ro',uri=True) as db:
            db.row_factory=sqlite3.Row
            row=dict(db.execute('SELECT id,artifact,digest,ip,meta FROM captures WHERE id=1').fetchone())
        archive=Path(row['artifact'])
        self.assertIn((src/'archives').resolve(),archive.resolve().parents)
        (home/'archives').mkdir()
        local=home/'archives'/'sample.tar.gz'
        shutil.copyfile(archive,local)
        row['artifact']=str(local)
        with patch.object(site_config,'SITE',site_config.load(src)):
            # Recreate the import-time path policy under the fixture's site settings.
            policy=runpy.run_path(offline_gdb.collector.__file__)['LIB']
            result=ca.execute(home,row)
        self.assertEqual(result['issues'],[])
        self.assertEqual(len(result['frames']),5)
        self.assertIn('unwind',result)
        frame=result['frames'][3]
        self.assertTrue(frame['location'].endswith('doubleClist.c:110'))
        self.assertIn('FreeData(ptr->addr)',frame['source'])
        work=next((home/'analyses').iterdir())
        with patch.object(offline_gdb.collector,'LIB',policy):
            values=[offline_gdb.inspect_frame(home,work,result,f,row['ip']) for f in result['frames']]
        self.assertIn('iMarker = 748',values[2]['locals'])
        self.assertIn('iValue = 731',values[2]['locals'])
        self.assertIn('iCount = 1',values[4]['locals'])

    def test_callsite_requires_arm_call(self):
        from core_worker import arm_call
        self.assertTrue(arm_call(0xe12fff37))  # blx r7
        self.assertTrue(arm_call(0xeb000010))  # bl
        self.assertFalse(arm_call(0xe12fff17))  # bx
        self.assertFalse(arm_call(0xe3500000))

    def test_unknown_libc_unchanged(self):
        from core_worker import arm_unwind
        home=Path(tempfile.mkdtemp())
        src=home/'libc.so.6'
        src.write_bytes(b'not the verified runtime')
        self.assertIsNone(arm_unwind(src,home))
        self.assertEqual(list(home.iterdir()),[src])

    def test_multiple_mappings(self):
        import runpy,sys
        parent=Path(__file__).resolve().parent
        kit=parent/'corekit' if (parent/'corekit').is_dir() else parent.parent
        with patch.object(sys,'path',[str(kit)]+sys.path):
            choose=runpy.run_path(str(kit/'bmc_coredump'))['load_bias']
        segment=dict(p_flags=5,p_vaddr=0x1000)
        self.assertEqual(choose({0x3000:5,0x2000:4},segment),0x2000)
        for flags in (5,None):
            self.assertIsNone(choose({0x3000:5,0x2000:flags},segment))
        self.assertIsNone(choose({0x3000:5,0x2000:4},dict(segment,p_flags=4)))

if __name__=='__main__':
    unittest.main()
