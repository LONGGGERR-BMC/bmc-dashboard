import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from isolated_server import isolated_server
import toolchains as tc
import toolchains_generic as generic
from tornado.testing import AsyncHTTPTestCase


def setUpModule():
    global server
    server = isolated_server()


class Toolchains(AsyncHTTPTestCase):
    def get_app(self):
        server.PORT=self.get_http_port()
        return server.application()

    def post(self,data,code):
        response=self.fetch('/api/toolchains',method='POST',body=json.dumps(data),
                            headers={'X-BMC':'1','Content-Type':'application/json'})
        self.assertEqual(response.code,code,response.body)
        return json.loads(response.body)

    def test_purge_requires_exact_snapshot(self):
        home=Path(tempfile.mkdtemp())
        tags=['20261226-160500-00000'+str(i) for i in range(3)]
        def fixture(tag):
            folder=home/'mleak-trash'/tag
            folder.mkdir(parents=True)
            (folder/'record.json').write_text(json.dumps(dict(id=tag,ok=False)))
            return folder
        first,second=map(fixture,tags[:2])
        with patch.object(server,'HOME',home),patch.object(tc.shutil,'rmtree') as remove:
            def snapshot():
                rows=self.post({'op':'list'},200)['trash']
                self.assertTrue(all(r['bytes']>0 for r in rows))
                return {r['id']:r['revision'] for r in rows}
            req=dict(op='emptyTrash',versions=snapshot(),confirm='确认')
            self.post(dict(req,confirm=''),400)
            self.post(dict(req,versions={}),400)
            self.post(dict(req,op='purge'),400)
            self.post(dict(req,op='purge',versions={'../invalid':'x'}),400)
            (first/'build.log').write_text('changed')
            self.post(req,400)
            req['versions']=snapshot()
            fixture(tags[2])
            self.post(req,400)
            req['versions']=snapshot()
            with patch.object(tc,'version_blocks',return_value={tags[1]:['设备引用']}):
                self.post(req,400)
            with patch.object(tc,'busy',True):
                self.post(req,400)
            remove.assert_not_called()
            single=dict(req,op='purge',versions={tags[0]:req['versions'][tags[0]]})
            self.post(single,200)
            remove.assert_called_once_with(first)
            remove.reset_mock()
            self.post(req,200)
            self.assertEqual({call.args[0] for call in remove.call_args_list},{first,second,home/'mleak-trash'/tags[2]})
            remove.reset_mock()
            (second/'link').symlink_to(first/'record.json')
            self.post(req,400)
            remove.assert_not_called()

    def test_unrelated_device_activity(self):
        import threading
        tag='20261226-164655-a12f09'
        home=Path(tempfile.mkdtemp())
        folder=home/'mleak-builds'/tag
        folder.mkdir(parents=True)
        (folder/'record.json').write_text(json.dumps(dict(id=tag,ok=False)))
        req=dict(op='delete',id=tag,confirm='确认')
        lock=threading.Lock()
        with patch.object(server,'HOME',home),patch.dict(server.real_debug.operation_locks,{106:lock}),lock:
            self.post(req,200)
            row=next(r for r in self.post(dict(op='list'),200)['trash'] if r['id']==tag)
            with patch.object(tc.shutil,'rmtree') as remove:
                self.post(dict(op='purge',versions={tag:row['revision']},confirm='确认'),200)
                remove.assert_called_once_with(home/'mleak-trash'/tag)
            self.post(dict(req,op='restore'),200)
            self.assertTrue(folder.is_dir())
            with patch.object(server.real_debug,'storage_faults',{106}):
                self.assertIn('存储',self.post(req,400)['error'])
                self.assertTrue(self.post(dict(op='list'),200)['versions'][0]['blocked'])

    def test_reservations_cover_both_services(self):
        from unittest.mock import patch
        import time
        tag='20261226-164655-123abc'
        other='20261226-164655-456abc'
        m=server.real_mctp
        def check(data):
            blocks=tc.version_blocks(server.real_debug)
            self.assertTrue(tc.blocked_by(blocks,tag))
            self.assertFalse(tc.blocked_by(blocks,other))
            raise ValueError('offline fixture')
        with patch.object(m,'_perform',side_effect=check):
            with self.assertRaisesRegex(ValueError,'offline fixture'):
                m.perform(dict(op='prepare',device=901,action='enable',build=tag))
            self.assertFalse(tc.blocked_by(tc.version_blocks(server.real_debug),tag))
            with m.database() as db:
                db.execute('INSERT INTO realdebug_tickets VALUES(?,?,?,0,?)',('pin-test',901,int(time.time())+90,json.dumps(dict(build=tag))))
            def consume(data):
                with m.database() as db:
                    db.execute('UPDATE realdebug_tickets SET used=1 WHERE ticket=?',('pin-test',))
                check(data)
            with patch.object(m,'_perform',side_effect=consume):
                with self.assertRaisesRegex(ValueError,'offline fixture'):
                    m.perform(dict(op='confirm',ticket='pin-test'))
            self.assertFalse(tc.blocked_by(tc.version_blocks(server.real_debug),tag))

    def test_recycle_build(self):
        import time
        tag='20261226-155400-012abc'
        folder=server.HOME/'mleak-builds'/tag
        folder.mkdir(parents=True,exist_ok=True)
        for name in tc.OUTPUTS:
            (folder/name).write_bytes(b'fixture')
        record=dict(id=tag,ok=True,hashes={n:tc.digest(folder/n) for n in tc.OUTPUTS})
        (folder/'record.json').write_text(json.dumps(record))
        req=dict(op='delete',id=tag)
        self.post(req,400)
        req['confirm']='确认'
        self.post(dict(req,id='../'+tag),400)
        with patch.object(tc,'busy',True):
            self.post(req,400)
        with server.database() as db:
            db.execute('INSERT INTO realdebug VALUES(?,?)',(99,json.dumps(dict(phase='unknown',build=tag))))
        def reasons():
            listing=self.post({'op':'list'},200)
            return next(r['blocked'] for r in listing['versions'] if r['id']==tag)
        self.assertIn('设备 #99',reasons()[0])
        self.assertIn('待核验',reasons()[0])
        self.assertIn('设备 #99',self.post(req,400)['error'])
        with server.database() as db:
            db.execute('UPDATE realdebug SET state=? WHERE device=99',(json.dumps(dict(phase='normal')),))
            db.execute('INSERT INTO realdebug_tickets VALUES(?,?,?,0,?)',('fixture',99,int(time.time())+90,json.dumps(dict(build=tag))))
        self.assertIn('预检',reasons()[0])
        self.post(req,400)
        with server.database() as db:
            db.execute('UPDATE realdebug_tickets SET used=1 WHERE ticket=?',('fixture',))
        self.assertEqual(reasons(),[])
        self.assertTrue(folder.exists())
        self.post(req,200)
        self.assertFalse(folder.exists())
        listing=self.post(dict(op='list'),200)
        self.assertNotIn(tag,[r['id'] for r in listing['versions']])
        self.assertIn(tag,[r['id'] for r in listing['trash']])
        self.assertEqual(self.fetch('/mleak-build/'+tag).code,409)
        self.post(req,400)
        self.post(dict(req,op='restore'),200)
        self.assertEqual(self.fetch('/mleak-build/'+tag).body,b'fixture')
        self.assertEqual(json.loads((folder/'record.json').read_text()),record)

    def test_missing_files_and_recheck(self):
        home=Path(tempfile.mkdtemp())
        with patch.object(tc,'defaults',return_value=(home,home)):
            report=tc.profile(home)
            self.assertFalse(report['ready'])
            self.assertEqual(len(report['checks']),12)
            self.assertTrue(all(c['hint'] and c['path'].startswith(str(home)) for c in report['checks']))
            for item in report['checks']:
                path=Path(item['path'])
                path.parent.mkdir(exist_ok=True,parents=True)
                if item['type']=='dir':
                    path.mkdir(exist_ok=True)
                else:
                    path.write_text('fixture')
            report=tc.profile(home)
            self.assertEqual(len(report['missing']),4)
            for c in report['checks']:
                if c['type']=='tool':
                    self.assertEqual(c['status'],'缺少执行权限')
                    Path(c['path']).chmod(0o700)
            self.assertTrue(tc.profile(home)['ready'])

    def test_bad_config_keeps_versions(self):
        import asyncio
        home=Path(tempfile.mkdtemp())
        folder=home/'mleak-builds'/'20261226-100000-000000'
        folder.mkdir(parents=True)
        (folder/'record.json').write_text(json.dumps(dict(id=folder.name,ok=False)))
        for bad in ['{','[]','{"project":null,"source":"/tmp"}','{"kind":"generic"}']:
            (home/'toolchains.json').write_text(bad)
            result=asyncio.run(tc.handle(dict(op='list'),home))
            self.assertEqual(result['versions'][0]['id'],folder.name)
            self.assertFalse(result['profile']['ready'])
            self.assertTrue(result['profile']['error'])
            with self.assertRaises(ValueError):
                asyncio.run(tc.handle(dict(op='build'),home))

    def test_generic_checks(self):
        home=Path(tempfile.mkdtemp())
        values=dict(kind='generic',source=str(home),compiler_prefix=str(home/'target-'),
                    reference=str(home/'app'),library_dirs=[str(home/'lib')])
        (home/'toolchains.json').write_text(json.dumps(values))
        report=tc.profile(home)
        self.assertFalse(report['ready'])
        self.assertEqual(len(report['checks']),10)
        self.assertIn(str(home/'target-gcc'),[c['path'] for c in report['checks']])
        self.assertEqual(report['config'],values)

    def test_fixed_inputs(self):
        with patch.object(tc,'defaults',return_value=(server.HOME,server.HOME)):
            self.assertFalse(self.post({'op':'list'},200)['profile']['ready'])
            self.post({'op':'build','command':'test'},400)
            self.post({'op':'verify','id':'../unknown'},400)
            self.post({'op':'build'},400)

    def test_artifact_integrity(self):
        folder=Path(tempfile.mkdtemp())
        for name in tc.OUTPUTS:
            (folder/name).write_bytes(b'fixture')
        record={'hashes':{n:tc.digest(folder/n) for n in tc.OUTPUTS}}
        self.assertTrue(tc.intact(folder,record))
        (folder/tc.OUTPUTS[0]).write_bytes(b'changed')
        self.assertFalse(tc.intact(folder,record))

    def test_abi(self):
        tc.arm_header('Class: ELF32\nData: little endian\nMachine: ARM\nFlags: Version5 EABI, soft-float ABI',True)
        for text in ('ELF64', 'Machine: ARM\nFlags: Version5 EABI, hard-float ABI'):
            with self.assertRaises(ValueError):
                tc.arm_header(text,True)

    def test_generic_profile_rejects_browser_commands(self):
        with self.assertRaises(ValueError):
            generic.profile(dict(kind='generic', command='gcc'))
        with self.assertRaises(ValueError):
            generic.profile(dict(kind='generic', source='relative', compiler_prefix='/usr/bin/',
                                 reference='/usr/bin/true', library_dirs=['/lib']))

    def test_generic_abi_is_not_arm_only(self):
        header='Class: ELF64\nData: little endian\nMachine: AArch64\nOS/ABI: UNIX - System V\nABI Version: 0'
        self.assertEqual(generic.elf_identity(header)['Machine'],'AArch64')
        self.assertEqual(generic.elf_identity(header),generic.elf_identity(header.replace('System V','GNU')))
        self.assertNotEqual(generic.elf_identity(header),generic.elf_identity(header.replace('ELF64','ELF32')))
        with self.assertRaises(ValueError):
            generic.elf_identity(header.replace('AArch64','unknown'))


if __name__=='__main__':
    unittest.main()
