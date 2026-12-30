import contextlib
import copy
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import realdebug as r
import realdebug_ipmi as a


class DebugTests(unittest.TestCase):
    def setUp(self):
        # Test evidence is deliberately retained, consistent with no deletion policy.
        self.home=Path(tempfile.mkdtemp(prefix='bmc-realdebug-test-'))
        @contextlib.contextmanager
        def db():
            c=sqlite3.connect(self.home/'test.db')
            c.row_factory=sqlite3.Row
            try:
                with c:
                    yield c
            finally:
                c.close()
        self.db=db
        with db() as c:
            c.execute('CREATE TABLE devices(id INTEGER,ip TEXT,user TEXT)')
            c.execute("INSERT INTO devices VALUES(1,'192.168.1.2','root')")
        self.commands=[]
        outer=self
        class Remote:
            def __init__(self,*args): pass
            def upload_library(self,path,blob):
                outer.commands.append("binary upload "+path)
            def verify_files(self,expected):
                return 1
            def run(self,script):
                outer.commands.append(script)
                if script.splitlines()[-1].startswith('file_stamp '):
                    return '1:2:3:2026-12-25 10:22:33.123 +0800'
                return ''
        self.manager=r.Manager(self.home,db,lambda uid:'not-a-real-password',Remote)
        self.snap=dict(boot='12345678-1234-1234-1234-123456789012',target=[['123','456']],
                       other=['50 90 /usr/local/bin/other'],args=a.EXE+' --daemonize --reg-with-procmgr',
                       preload=[''],mleak=[''],cwd='/')
        self.folder=self.home/'build';self.folder.mkdir()
        (self.folder/'libmleak.so').write_bytes(b'fake-test-library')
        self.record={'manifest':{'runtime_hashes':{}},'hashes':{'libmleak.so':r.hashlib.sha256(b'fake-test-library').hexdigest()}}
        self.patches=[patch.object(r.toolchains,'lookup',return_value=(self.folder,self.record)),
                      patch.object(a,'compatible'),patch.object(a,'snapshot',return_value=self.snap)]
        self.lookup,self.compat,self.snapshot=[p.start() for p in self.patches]
        self.addCleanup(lambda:[p.stop() for p in self.patches])

    def test_detach_local_only(self):
        import realdebug_mctp as mctp
        other=r.Manager(self.home,self.db,None,adapter_module=mctp,namespace='mctp')
        old=dict(phase='debug',build='previous',original=self.snap)
        for m in (other,self.manager):
            with m.database() as db:
                r.save(db,1,old)
                db.execute("INSERT INTO realdebug_tickets VALUES('pending',1,9999999999,0,'{}')")
        token=other.perform({'op':'state'})['states'][0]['association']
        request=dict(op='detach',device=1,ip='192.168.1.2',association=token,confirm=True)
        for changes in [dict(confirm=False),dict(confirm=1),dict(ip='192.168.1.3'),dict(association='old')]:
            with self.assertRaises(ValueError):
                other.perform(dict(request,**changes))
        with self.assertRaises(ValueError):
            self.manager.perform(request)
        with patch.object(r,'evidence',side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                other.perform(request)
        with other.database() as db:
            self.assertEqual(r.get_state(db,1),old)
        with patch.object(other,'remote',side_effect=AssertionError):
            other.perform(request)
        with self.assertRaises(ValueError):
            other.perform(request)
        with other.database() as db:
            self.assertTrue(r.get_state(db,1)['detached'])
            row=db.execute('SELECT * FROM realdebug_audit').fetchone()
            self.assertEqual(json.loads(Path(row['evidence']).read_text())['previous'],old)
            self.assertEqual(db.execute('SELECT used FROM realdebug_tickets').fetchone()[0],1)
        with self.db() as db:
            self.assertEqual(r.get_state(db,1),old)
            self.assertEqual(db.execute('SELECT used FROM realdebug_tickets').fetchone()[0],0)
        self.assertFalse(self.commands)

    def test_detach_guard(self):
        for phase in ('running','normal','unknown'):
            with self.db() as db:
                r.save(db,1,dict(phase=phase))
            token=self.manager.perform({'op':'state'})['states'][0]['association']
            req=dict(op='detach',device=1,ip='192.168.1.2',association=token,confirm=True)
            if phase=='unknown':
                self.manager.perform(req)
            else:
                with self.assertRaises(ValueError):
                    self.manager.perform(req)

    def prepare(self,action='enable'):
        return self.manager.perform(dict(op='prepare',device=1,action=action,build='test',adapter=a.ID))

    def confirm(self,t):
        self.assertEqual(t['phrase'],'确认')
        return self.manager.perform(dict(op='confirm',ticket=t['ticket'],confirm=t['phrase']))

    def test_alias_and_readonly_recheck(self):
        t=self.prepare()
        lib=t['remote']+'/libmleak.so'
        mapped=dict(self.snap,target=[['321','777']],preload=['LD_PRELOAD='+lib],
                    mleak=['/var'+lib])
        self.snapshot.side_effect=[self.snap,mapped]
        self.assertEqual(self.confirm(t)['state']['phase'],'unknown')
        self.snapshot.side_effect=None
        self.snapshot.return_value=dict(mapped,mleak=[lib])
        self.commands.clear()
        stats=dict(proc='IPMIMain',pid=321,live_bytes=512,live_blocks=4,vm_rss_kb=128)
        with patch.object(r,'read_stats',return_value=stats):
            result=self.manager.perform(dict(op='recheck',device=1))
            self.assertTrue(result['managed'])
            self.assertEqual(result['pid'],321)
            self.assertEqual(self.prepare('restore')['before']['target'],mapped['target'])
            self.assertFalse(any('kill -HUP' in c or 'binary upload' in c for c in self.commands))
            events=self.manager.perform(dict(op='state'))['events']
            self.assertEqual(events[0]['after_pid'],321)
            self.assertEqual(events[1]['result'],'unknown')
            stats['pid']=999
            with self.assertRaises(ValueError):
                self.manager.perform(dict(op='recheck',device=1))

    def test_mapping_alias_requires_verified_path(self):
        lib='/tmp/bmc-mleak-'+'a'*24+'/libmleak.so'
        self.assertEqual(a.mapping_name('/var'+lib,'/var'+lib,lib),lib)
        for wrong in ('/opt'+lib,'/var'+lib+' (deleted)','/var'+lib.replace('a'*24,'b'*24)):
            self.assertNotEqual(a.mapping_name(wrong,'/var'+lib,lib),lib)

    def test_real_snapshot_alias_and_missing_proof(self):
        from unittest.mock import Mock
        lib='/tmp/bmc-mleak-'+'a'*24+'/libmleak.so'
        text=('BOOT '+self.snap['boot']+'\nARCH armv7l\nUID 0\nSPACE 32000\nTARGET 123 456\n'
              'PRELOAD LD_PRELOAD='+lib+'\nMLEAK /var'+lib+'\n')
        remote=Mock()
        remote.run.return_value=text+'RESOLVED /var'+lib+'\n'
        with self.subTest(case="board mapping"):
            self.patches[-1].stop()
            self.assertEqual(a.snapshot(remote)['mleak'],[lib])
            remote.run.return_value=text
            with self.assertRaises(ValueError):a.snapshot(remote)
            remote.run.return_value=text.replace('MLEAK /var','MLEAK ')+'RESOLVED /var'+lib+'\n'
            with self.assertRaises(ValueError):a.snapshot(remote)
            remote.run.return_value=text+'RESOLVED /opt'+lib+'\n'
            with self.assertRaises(ValueError):a.snapshot(remote)

    def test_minimal_environment_roundtrip(self):
        import subprocess
        source=self.home/'original.environ'
        marker=self.home/'must-not-exist'
        values={'EMPTY':'', 'QUOTES':"a'b\"c", 'LINES':'a\nBMC_TEST_ENV\nBMC_MLEAK_ENV_CHECK\nBMC_MLEAK_ENV_START\nb\n',
                'PAYLOAD':'$(touch '+str(marker)+'); `false` \\ $HOME', 'PATH':'/original/path'}
        source.write_bytes(b''.join(k.encode()+b'='+v.encode()+b'\0' for k,v in values.items()))
        script=a.COMMON+'launch=$(environment_script "$1")\n/usr/bin/busybox sh -s <<BMC_TEST_ENV\n$launch\nexec /usr/bin/env -0 </dev/null\nBMC_TEST_ENV\n'
        # env is a host-only observation instrument, never sent to the BMC.
        proc=subprocess.run(['sh','-c',script,'test',str(source)],capture_output=True)
        self.assertEqual(proc.returncode,0,proc.stderr)
        self.assertEqual(dict(item.split(b'=',1) for item in proc.stdout.split(b'\0') if item),
                         {k.encode():v.encode() for k,v in values.items()})
        self.assertFalse(marker.exists())

    def test_transition_environment_never_enters_shell_argv(self):
        import subprocess
        source=self.home/'original.environ'
        secret='private-argv-marker-42'
        source.write_bytes(('SECRET='+secret+'\0PATH=/usr/bin:/bin\0').encode())
        calls=self.home/'shell-argv.jsonl'
        wrapper=self.home/'checked-shell'
        wrapper.write_text('#!/usr/bin/python3\nimport os,sys,json\n'
                          +'with open('+repr(str(calls))+',"a") as f: f.write(json.dumps(sys.argv[1:])+"\\n")\n'
                          +'os.execv("/usr/bin/busybox",["busybox","sh"]+sys.argv[1:])\n')
        wrapper.chmod(0o700)
        marker=self.home/'launched'
        target=self.home/'fake-target'
        target.write_text('#!/bin/dash\nset -eu\ntest "$SECRET" = '+secret+'\ntest "$(readlink /proc/$$/fd/0)" = /dev/null\n: > '+str(marker)+'\n')
        target.chmod(0o700)
        snap=dict(self.snap,target=[],boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip())
        script=a.transition_script(snap,'restore',str(self.home),'')
        overrides='\npids() { if test -f '+str(marker)+'; then echo 999; fi; }; sleep() { :; };\n'
        script=script.replace(a.COMMON,a.COMMON+overrides,1).replace('/bin/sh',str(wrapper)).replace(a.EXE,str(target))
        result=subprocess.run(['/bin/sh','-s'],input=script.encode(),capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertTrue(marker.exists())
        argv=[json.loads(line) for line in calls.read_text().splitlines()]
        self.assertGreaterEqual(len(argv),3)
        self.assertTrue(all(secret not in json.dumps(args) for args in argv),argv)
        self.assertEqual(argv[-2:],[['-s'],['-s']])

    def test_environment_rejects_malformed_records_before_signal(self):
        import subprocess
        source=self.home/'malformed.environ'
        for value in (b'',b'A=1',b'A=1\0A=2\0',b'BAD-NAME=x\0',b'broken\0'):
            source.write_bytes(value)
            result=subprocess.run(['sh','-c',a.COMMON+'environment_script "$1"','test',str(source)],capture_output=True)
            self.assertNotEqual(result.returncode,0,value)
            self.assertFalse(result.stdout,value)
        script=a.transition_script(self.snap,'restart','/tmp/bmc-test','')
        self.assertLess(script.index('launch=$(environment_script'),script.index('kill -HUP'))

    def test_binary_upload_exact_bytes_and_existing_path_blocked(self):
        import subprocess
        remote=r.Remote.__new__(r.Remote)
        remote.cmd=['ssh','-oStrictHostKeyChecking=yes','root@192.0.2.1','sh -s']
        remote.env={}
        folder=Path('/tmp/bmc-mleak-'+r.secrets.token_hex(12));folder.mkdir(mode=0o700)
        blob=bytes(range(256))*32+b'\0$(false)\n'
        run=subprocess.run
        def local_transport(cmd,**kwargs):
            self.assertEqual(cmd[:-1],remote.cmd[:-1])
            return run(['/bin/sh','-c',cmd[-1]],**kwargs)
        with patch.object(r.subprocess,'run',side_effect=local_transport):
            remote.upload_library(str(folder),blob)
            self.assertEqual((folder/'libmleak.so').read_bytes(),blob)
            with self.assertRaises(r.RemoteFailure):remote.upload_library(str(folder),b'overwrite')
        self.assertEqual((folder/'libmleak.so').read_bytes(),blob)

    def test_minimal_tools_no_legacy_requirements(self):
        self.assertFalse(set(a.REQUIRED_TOOLS)&{'env','base64','tr','seq','xargs'})
        import subprocess
        absent='command() { case "$2" in env|base64|tr|seq|xargs) return 127;; *) builtin command "$@";; esac; }; '
        result=subprocess.run(['/bin/sh','-c',a.COMMON+absent+a.CAPABILITIES.replace('/bin/sh -c','/usr/bin/busybox sh -c')],capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_binary_stream_integrity(self):
        import io
        data=b'abc'+bytes(range(256))*500
        digest=r.hashlib.sha256(data).hexdigest()
        packet=b'BMC1 '+str(len(data)).encode()+b'\n'+data
        self.assertEqual(r.verify_stream(io.BytesIO(packet*2),{'a':digest,'b':digest}),2*len(data))
        for bad in (packet[:-1],packet+b'x',packet[:-1]+b'X',b'BMC1 999999999\n',b''):
            with self.assertRaises(ValueError):
                r.verify_stream(io.BytesIO(bad),{'a':digest})

    def test_private_comparison(self):
        import subprocess
        left,right=self.home/'left',self.home/'right'
        left.write_bytes(b'A=1\0B=two words\0')
        for raw in (left.read_bytes(),b'A=2\0B=two words\0',b'A=1\0B=two words',b'A=1\0'):
            right.write_bytes(raw)
            proc=subprocess.run(['sh','-c',a.COMMON+'same_environment "$1" "$2"','test',left,right],capture_output=True)
            self.assertEqual(proc.returncode==0,raw==left.read_bytes())
            self.assertFalse(proc.stdout)

    def test_private_comparison_ignores_export_order(self):
        import subprocess
        left,right=self.home/'ordered',self.home/'reordered'
        left.write_bytes(b'A=1\0B=two words\0')
        right.write_bytes(b'B=two words\0A=1\0')
        proc=subprocess.run(['sh','-c',a.COMMON+'same_environment "$1" "$2"','test',left,right],capture_output=True)
        self.assertEqual(proc.returncode,0,proc.stderr)
        self.assertFalse(proc.stdout)

    def test_corrupt_readback_blocks_action(self):
        t=self.prepare()
        with patch.object(self.manager.remote_factory,'verify_files',side_effect=ValueError('mismatch')):
            self.assertEqual(self.confirm(t)['state']['phase'],'normal')
        self.assertFalse(any('kill -HUP' in cmd for cmd in self.commands))

    def test_manifest_scope(self):
        self.patches[1].stop()
        class Reader:
            def verify_files(self,files):
                self.files=files
        reader=Reader()
        files={n:'a'*64 for n in a.RUNTIME}
        a.compatible(reader,{'manifest':{'runtime_hashes':files}})
        self.assertEqual(reader.files,files)
        for bad in ({a.EXE:'a'*64},dict(files,extra='a'*64),dict(files,**{a.EXE:'bad'})):
            with self.assertRaises(ValueError):
                a.compatible(reader,{'manifest':{'runtime_hashes':bad}})

    def test_read_only_failure_does_not_suggest_restore(self):
        import subprocess
        remote=r.Remote.__new__(r.Remote)
        remote.cmd=[]
        remote.env={}
        self.manager.remote_factory=lambda *args:remote
        for code,err,label in [(1,b'BMC_CHECK:missing:awk\nprivate text','awk'),
                               (1,b'private text','工具与端口'),(255,b'private text','SSH')]:
            with patch.object(subprocess,'run',return_value=subprocess.CompletedProcess([],code,b'',err)):
                with self.assertRaises(ValueError) as caught:self.prepare()
            msg=str(caught.exception)
            self.assertIn(label,msg)
            self.assertIn('未执行重启',msg)
            self.assertNotIn('恢复',msg)
            self.assertNotIn('private',msg)
        with self.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM realdebug_tickets').fetchone()[0],0)
            self.assertEqual(r.get_state(db,1)['phase'],'normal')

    def test_prepare_never_signals(self):
        self.prepare()
        self.assertFalse(any('kill -HUP' in x for x in self.commands))

    def test_expired_wrong_confirmation_and_replay(self):
        t=self.prepare()
        with self.assertRaises(ValueError):
            self.manager.perform(dict(op='confirm',ticket=t['ticket'],confirm='wrong'))
        with self.db() as db:
            db.execute('UPDATE realdebug_tickets SET expires=0')
        with self.assertRaises(ValueError): self.confirm(t)
        t=self.prepare()
        self.manager.perform(dict(op='cancel',ticket=t['ticket']))
        with self.assertRaises(ValueError): self.confirm(t)

    def test_changed_pid_fails_closed_without_signal(self):
        t=self.prepare()
        self.snapshot.return_value=dict(self.snap,target=[['124','457']])
        out=self.confirm(t)
        self.assertEqual(out['state']['phase'],'normal')
        self.assertNotIn('original',out['state'])
        self.assertFalse(any('kill -HUP' in x for x in self.commands))
        with self.assertRaises(ValueError): self.confirm(t)

    def test_success_enable_restore_preserves_other_process_evidence(self):
        t=self.prepare()
        after=dict(self.snap,target=[['124','457']],mleak=[t['remote']+'/libmleak.so'],
                   preload=['LD_PRELOAD='+t['remote']+'/libmleak.so'])
        self.snapshot.side_effect=[self.snap,after]
        out=self.confirm(t)
        self.assertEqual(out['state']['phase'],'debug')
        self.assertEqual(out['state']['business_health'],'unknown')
        self.assertEqual(out['state']['other_process_changes'],[])
        self.snapshot.side_effect=None;self.snapshot.return_value=after
        t=self.prepare('restore')
        self.snapshot.side_effect=[after,dict(self.snap,target=[['125','458']])]
        out=self.confirm(t)
        self.assertEqual(out['state']['phase'],'normal')
        self.assertEqual(sum('kill -HUP' in x for x in self.commands),2)
        self.assertTrue(Path(out['state']['evidence']).is_file())

    def test_remote_failure_never_auto_restores(self):
        t=self.prepare()
        original=self.manager.remote_factory
        class Failed(original):
            def run(self,script):
                if 'kill -HUP' in script: raise ValueError('timeout')
                return super().run(script)
        self.manager.remote_factory=Failed
        self.assertEqual(self.confirm(t)['state']['phase'],'unknown')
        with self.assertRaises(ValueError): self.prepare('restart')

    def test_restart_server_marks_inflight_unknown(self):
        with self.db() as db:r.save(db,1,dict(phase='running'))
        r.Manager(self.home,self.db,lambda uid:'',self.manager.remote_factory)
        with self.db() as db:self.assertEqual(r.get_state(db,1)['phase'],'unknown')

    def enable_session(self):
        ticket=self.prepare()
        after=dict(self.snap,target=[['124','457']],mleak=[ticket['remote']+'/libmleak.so'],
                   preload=['LD_PRELOAD='+ticket['remote']+'/libmleak.so'])
        self.snapshot.side_effect=[self.snap,after]
        self.assertEqual(self.confirm(ticket)['state']['phase'],'debug')
        self.snapshot.side_effect=None
        self.snapshot.return_value=after
        return after

    def test_restore_checks_original_environment_and_cwd(self):
        after=self.enable_session()
        ticket=self.prepare('restore')
        wrong=dict(self.snap,target=[['125','458']],cwd='/tmp')
        self.snapshot.side_effect=[after,wrong]
        result=self.confirm(ticket)['state']
        self.assertEqual(result['phase'],'unknown')
        self.assertIn('original',result)

    def test_restore_independent_of_debug_library(self):
        after=self.enable_session()
        self.lookup.side_effect=ValueError('library unavailable')
        ticket=self.prepare('restore')
        self.snapshot.side_effect=[after,dict(self.snap,target=[['125','458']])]
        self.assertEqual(self.confirm(ticket)['state']['phase'],'normal')

    def test_evidence_failure_releases_busy_and_preserves_state(self):
        ticket=self.prepare()
        with patch.object(r,'evidence',side_effect=OSError('disk full')):
            result=self.confirm(ticket)['state']
        self.assertEqual(result['phase'],'normal')
        self.assertIn('evidence_error',result)
        self.assertNotIn(1,self.manager.busy)
        with self.db() as db:self.assertEqual(r.get_state(db,1)['phase'],'normal')

    def test_final_evidence_failure_still_saves_recovery(self):
        ticket=self.prepare()
        after=dict(self.snap,target=[['124','457']],mleak=[ticket['remote']+'/libmleak.so'])
        self.snapshot.side_effect=[self.snap,after]
        with patch.object(r,'evidence',side_effect=['intent.json',OSError('disk full')]):
            result=self.confirm(ticket)['state']
        self.assertEqual(result['phase'],'debug')
        self.assertNotIn(1,self.manager.busy)
        with self.db() as db:self.assertIn('original',r.get_state(db,1))

    def test_database_failure_releases_busy_and_blocks_more_operations(self):
        ticket=self.prepare()
        original_save=r.save
        calls=[]
        def failing_save(db,uid,value):
            calls.append(value['phase'])
            if len(calls)>1:raise sqlite3.OperationalError('disk full')
            return original_save(db,uid,value)
        after=dict(self.snap,target=[['124','457']],mleak=[ticket['remote']+'/libmleak.so'])
        self.snapshot.side_effect=[self.snap,after]
        with patch.object(r,'save',side_effect=failing_save):
            result=self.confirm(ticket)['state']
        self.assertIn('persistence_error',result)
        self.assertNotIn(1,self.manager.busy)
        self.assertIn(1,self.manager.storage_faults)
        with self.assertRaises(ValueError):self.prepare('restore')
        with self.db() as db:
            pending=r.get_state(db,1)
            self.assertEqual(pending['phase'],'running')
            self.assertIn('original',pending)
            self.assertIn('reference',pending)

    def test_device_lock_shared_with_sampling(self):
        import threading
        lock=threading.Lock()
        self.manager.operation_locks[1]=lock
        lock.acquire()
        try:
            with self.assertRaises(ValueError):self.prepare()
            with self.assertRaises(ValueError):self.manager.perform(dict(op='live',device=1))
        finally:lock.release()

    def test_capability_check_runs_before_signal(self):
        script=a.transition_script(self.snap,'enable','/tmp/bmc-test','')
        self.assertLess(script.index('nul_result='),script.index('kill -HUP'))
        self.assertLess(script.index('/proc/net/tcp'),script.index('kill -HUP'))
        restart=a.transition_script(self.snap,'restart','/tmp/bmc-test','')
        self.assertNotIn('/proc/net/tcp',restart)
        self.assertIn('nul_result=',restart)

    def test_missing_tools_report_together(self):
        import subprocess
        absent='command() { case "$2" in awk|curl|stat) return 127;; *) return 0;; esac; }; '
        result=subprocess.run(['/bin/sh','-c','set -eu;'+absent+a.CAPABILITIES],capture_output=True)
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(result.stdout,b'')
        result.stderr+=b'BMC_CHECK:missing:awk\nBMC_CHECK:missing:private\n'
        self.assertEqual(r.failure_reason(result),'设备缺少命令 stat、curl、awk')

    def test_nul_environment_selftest_and_missing_tool_fail_closed(self):
        import subprocess
        good=subprocess.run(['sh','-c',a.COMMON+a.CAPABILITIES.replace('/bin/sh -c','/usr/bin/busybox sh -c')],capture_output=True)
        self.assertEqual(good.returncode,0,good.stderr)
        # Override the lookup builtin for a missing awk without changing PATH.
        missing='command() { test "$2" != awk || return 127; return 0; }; '
        bad=subprocess.run(['sh','-c',a.COMMON+missing+a.CAPABILITIES],capture_output=True)
        self.assertNotEqual(bad.returncode,0)

    def test_port_guard_refuses_listener_and_allows_restart(self):
        import subprocess
        table=self.home/'tcp'
        table.write_text(' 0: 0100007F:4D65 00000000:0000 0A\n')
        check=a.PORT_FREE.replace('/proc/net/tcp6',str(self.home/'tcp6')).replace('/proc/net/tcp',str(table))
        occupied=subprocess.run(['sh','-c','set -eu;'+check],capture_output=True)
        self.assertNotEqual(occupied.returncode,0)
        table.write_text(' 0: 0100007F:4D66 00000000:0000 0A\n')
        free=subprocess.run(['sh','-c','set -eu;'+check],capture_output=True)
        self.assertEqual(free.returncode,0,free.stderr)
        self.assertNotIn(a.PORT_FREE,a.preflight_script('restart'))

    def test_fixed_script_has_sol_and_identity_guards(self):
        script=a.transition_script(self.snap,'enable','/tmp/bmc-mleak-abcd','')
        self.assertLess(script.rindex('no_sol'),script.index('kill -HUP'))
        self.assertIn('test "$(identity 123)" = 456',script)
        self.assertIn('/bin/sh -s <<BMC_MLEAK_ENV_CHECK',script)
        for forbidden in ('killall','reboot','procmgr stop','rm '):self.assertNotIn(forbidden,script)

    def test_profile_rejects_custom_configuration(self):
        with self.assertRaises(ValueError):a.check_profile(dict(self.snap,args='custom'),{},'enable')
        with self.assertRaises(ValueError):a.check_profile(dict(self.snap,preload=['LD_PRELOAD=/evil']),{},'enable')
        with self.assertRaises(ValueError):a.check_profile(dict(self.snap,target=[]),{},'enable')

    def test_extra_parameters_rejected(self):
        with self.assertRaises(ValueError):self.manager.perform(dict(op='state',command='anything'))

    def test_memory_view_is_read_only_and_session_bound(self):
        request=dict(op='monitor',device=1)
        with self.assertRaises(ValueError):self.manager.perform(request)
        with self.db() as db:r.save(db,1,dict(phase='debug',current=self.snap))
        calls=[]
        class Reader:
            def __init__(self,*args):pass
            def run(self,script):
                calls.append(script)
                if '/api/history' in script:return '{"times":[1,2],"leak":[1,2],"rss":[1,2]}'
                return json.dumps(dict(proc='IPMIMain',pid=123,live_bytes=2,live_blocks=1,
                                       vm_rss_kb=2,vm_size_kb=3,untracked=0))
        self.manager.remote_factory=Reader
        self.assertEqual(self.manager.perform(request)['stats']['pid'],123)
        self.assertEqual(len(self.manager.perform(request)['recent']),2)
        self.assertEqual(len(calls),2)
        self.assertTrue(all('/api/blocks' not in s and 'kill -HUP' not in s for s in calls))
        with self.db() as db:r.save(db,1,dict(phase='debug',current=dict(self.snap,target=[['222','999']])))
        with self.assertRaises(ValueError):self.manager.perform(request)
        with self.assertRaises(ValueError):self.manager.perform(dict(request,port=18080))

    def test_manual_complete_capture(self):
        current=dict(self.snap,mleak=['/tmp/test/libmleak.so'])
        with self.db() as db:r.save(db,1,dict(phase='debug',current=current))
        self.snapshot.return_value=current
        requests=[]
        fixtures={
            'stats':dict(pid=123,proc='IPMIMain',live_bytes=2500,live_blocks=1250,vm_rss_kb=1,
                         vm_size_kb=2,untracked=0,session_ms=12,full_limit=65536),
            'history':dict(times=[1,2],leak=[0,0],rss=[1,1]),
            'blocks-full':dict(total=1250,shown=1250,truncated=0,
                               blocks=[dict(ptr=hex(i+1),size=2) for i in range(1250)])}
        class LiveRemote:
            def __init__(self,*args):pass
            def run(self,script,**kwargs):
                name=script.strip().rsplit('/',1)[1]
                requests.append(name)
                return json.dumps(fixtures[name])
        self.manager.remote_factory=LiveRemote
        out=self.manager.perform(dict(op='capture',device=1,pid=123,full=True))
        with self.db() as db:
            body,stats=db.execute('SELECT body,stats FROM allocation_snapshots WHERE id=?',(out['id'],)).fetchone()
        self.assertEqual(json.loads(body)['shown'],1250)
        self.assertEqual(json.loads(stats)['session_ms'],12)
        self.assertEqual(requests,['stats','history','blocks-full'])

    def test_live_snapshot_is_saved_and_rate_limited(self):
        current=dict(self.snap,mleak=['/tmp/test/libmleak.so'])
        with self.db() as db:r.save(db,1,dict(phase='debug',current=current))
        self.snapshot.return_value=current
        fixtures={
            'stats':dict(pid=123,proc='IPMIMain',live_bytes=0,live_blocks=0,vm_rss_kb=1,vm_size_kb=2,untracked=0),
            'history':dict(times=[1,2],leak=[0,0],rss=[1,1]),
            'blocks':dict(total=0,shown=0,truncated=0,blocks=[])}
        class LiveRemote:
            def __init__(self,*args):pass
            def run(self,script):
                return json.dumps(fixtures[script.strip().rsplit('/',1)[1]])
        self.manager.remote_factory=LiveRemote
        output=self.manager.perform(dict(op='live',device=1))
        self.assertTrue(Path(output['evidence']).is_file())
        self.assertEqual(output['stats']['pid'],123)
        self.assertIsNotNone(output['history_id'])
        self.assertGreater(output['allocation_id'],0)
        with self.assertRaises(ValueError):self.manager.perform(dict(op='live',device=1))

    def test_unsupported_adapter_is_rejected(self):
        with self.assertRaises(ValueError):
            self.manager.perform(dict(op='prepare',device=1,action='enable',build='test',adapter='unknown'))

    def test_live_requires_active_session(self):
        with self.assertRaises(ValueError):self.manager.perform(dict(op='live',device=1))

if __name__=='__main__':unittest.main()
