"""Offline MCTP lifecycle and isolation tests; no SSH access."""
import copy
import json
import unittest
from unittest.mock import patch
import realdebug as r
import realdebug_ipmi as ipmi
import realdebug_mctp as m
import toolchains
import test_realdebug


class MctpTests(unittest.TestCase):
    def setUp(self):
        test_realdebug.DebugTests.setUp(self)
        self.ipmi_manager=self.manager
        self.manager=r.Manager(self.home,self.db,lambda uid:'fixture',self.ipmi_manager.remote_factory,
                               adapter_module=m,namespace='mctp')
        self.snap['args']=m.EXE
        self.record['manifest']['runtime_profiles']={m.ID:{name:'a'*64 for name in m.RUNTIME}}
        self.mp=patch.object(m,'snapshot',return_value=self.snap)
        self.snapshot=self.mp.start()
        self.addCleanup(self.mp.stop)

    def prepare(self,action='enable'):
        return self.manager.perform(dict(op='prepare',device=1,action=action,build='test',adapter=m.ID))

    def test_prepare_readonly_and_separate_ticket(self):
        with self.ipmi_manager.database() as db:
            r.save(db,1,dict(phase='debug',build='ipmi-fixture',current={'pid':7}))
        ticket=self.prepare()
        self.assertEqual(ticket['adapter'],m.ID)
        self.assertEqual(ticket['before']['args'],m.EXE)
        self.assertFalse(any('kill -HUP' in c or 'binary upload' in c for c in self.commands))
        with self.assertRaises(ValueError):
            self.ipmi_manager.perform(dict(op='confirm',ticket=ticket['ticket'],confirm='确认'))
        with self.db() as db:
            self.assertEqual(r.get_state(db,1)['build'],'ipmi-fixture')
        self.assertTrue(toolchains.version_blocks(self.ipmi_manager)['test'])
        self.assertTrue(toolchains.version_blocks(self.ipmi_manager)['ipmi-fixture'])
        self.manager.perform(dict(op='cancel',ticket=ticket['ticket']))

    def test_enable_and_restore_keep_ipmi(self):
        with self.db() as db:
            r.save(db,1,dict(phase='debug',build='ipmi-fixture'))
        ticket=self.prepare()
        lib=ticket['remote']+'/libmleak.so'
        after=dict(self.snap,target=[['321','777']],preload=['LD_PRELOAD='+lib],mleak=[lib])
        self.snapshot.side_effect=[self.snap,after]
        result=self.manager.perform(dict(op='confirm',ticket=ticket['ticket'],confirm='确认'))
        self.assertEqual(result['state']['phase'],'debug')
        script=next(c for c in self.commands if 'kill -HUP' in c)
        self.assertIn('kill -HUP 123',script)
        self.assertIn('MLEAK_WEB_PORT=19814',script)
        self.assertNotIn('exec /usr/local/bin/IPMIMain',script)
        self.assertNotIn('--daemonize',script)
        self.snapshot.side_effect=None
        self.snapshot.return_value=after
        restore=self.prepare('restore')
        self.snapshot.side_effect=[after,dict(self.snap,target=[['555','999']])]
        result=self.manager.perform(dict(op='confirm',ticket=restore['ticket'],confirm='确认'))
        self.assertEqual(result['state']['phase'],'normal')
        with self.db() as db:
            self.assertEqual(r.get_state(db,1),dict(phase='debug',build='ipmi-fixture'))

    def test_compatible_is_service_specific(self):
        remote=self.manager.remote(1)
        with self.assertRaises(ValueError):
            m.compatible(remote,dict(manifest={'runtime_hashes':{k:'a'*64 for k in ipmi.RUNTIME}}))
        script=m.read_files(dict(reversed(list(self.record['manifest']['runtime_profiles'][m.ID].items()))))
        self.assertIn(m.EXE,script)
        self.assertIn('/etc/init.d/mctpstack',script)
        self.assertNotIn('ipmistack',script)
        with self.assertRaises(ValueError):m.read_files({'/etc/shadow':'a'*64})

    def test_identity_change_blocks_signal(self):
        ticket=self.prepare()
        self.snapshot.return_value=dict(self.snap,target=[['123','999']])
        result=self.manager.perform(dict(op='confirm',ticket=ticket['ticket'],confirm='确认'))
        self.assertEqual(result['state']['phase'],'normal')
        self.assertFalse(any('kill -HUP' in c for c in self.commands))

    def test_shared_operation_lock_and_channel(self):
        import collector
        self.assertIs(self.manager.operation_locks,self.ipmi_manager.operation_locks)
        self.assertIs(self.manager.busy,self.ipmi_manager.busy)
        collector.GATE.acquire()
        try:
            with self.assertRaisesRegex(ValueError,'采集通道忙'):self.prepare()
        finally:collector.GATE.release()

    def test_restore_script_original_environment(self):
        script=m.transition_script(self.snap,'restore','/tmp/bmc-mleak-'+'a'*24,'')
        self.assertNotIn('MLEAK_WEB_PORT=',script)
        self.assertIn('exec '+m.EXE+' </dev/null',script)
        self.assertLess(script.index('launch=$(environment_script'),script.index('kill -HUP'))
        self.assertNotIn('killall',script)


if __name__=='__main__':unittest.main()
