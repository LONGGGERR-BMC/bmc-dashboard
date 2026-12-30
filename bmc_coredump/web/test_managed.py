import unittest
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import Mock,patch
import managed


class Managed(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.service=self.root/'services'/'sample'
        self.service.mkdir(parents=True)
        self.agent=Path('service-manager.sh').read_text().replace('/etc/bmc-services',str(self.root/'services')).replace('/proc/',str(self.root)+'/proc/').replace('/run/bmc-service.lock',str(self.root/'lock'))
        for pid in range(22,26):
            p=self.root/'proc'/str(pid)
            p.mkdir(parents=True)
            (p/'comm').write_text('sample\n')
            (p/'stat').write_text(str(pid)+' (sample) '+'0 '*19+str(pid*10)+'\n')
        (self.service/'status').write_text('normal 22 0\n')
        handler=self.service/'control'
        handler.write_text("""#!/bin/sh
cd "$(dirname "$0")"
read mode pid port <status
case "$1" in
 status) cat status;;
 restart) echo "$2 $((pid+1)) $([ "$2" = mleak ] && echo 18092 || echo 0)" >status;;
 *) exit 1;;
esac
""")
        handler.chmod(0o700)

    def call(self,op,pid,name='sample'):
        return subprocess.run(['sh','-s','--',name,op,str(pid),str(pid*10)],input=self.agent,text=True,capture_output=True).stdout.strip()

    def test_cycle(self):
        self.assertEqual(self.call('status',22),'normal 22 220 0')
        self.assertEqual(self.call('enable',22),'mleak 23 230 18092')
        self.assertEqual(self.call('restart',23),'mleak 24 240 18092')
        self.assertEqual(self.call('restore',24),'normal 25 250 0')

    def test_reject(self):
        for op,pid,name in [('restore',22,'sample'),('enable',23,'sample'),('enable',22,'../sample'),('enable',22,'missing'),('bad',22,'sample')]:
            self.assertNotIn('mleak',self.call(op,pid,name))
        self.assertEqual(self.call('status',22),'normal 22 220 0')

    def test_web(self):
        m=Mock(home=self.root)
        m.device.return_value={'ip':'192.0.2.1'}
        m.database.return_value=__import__('sqlite3').connect(':memory:')
        remote=m.remote_factory.return_value
        remote.run.side_effect=['normal 22 220 0','mleak 23 230 18092']
        data=dict(device=3,ip='192.0.2.1',pid=22,start=220,name='sample',op='status')
        with patch('collector.check_protection'):
            self.assertFalse(managed.handle(m,data)['ready'])
            with self.assertRaises(ValueError):
                managed.handle(m,dict(data,op='enable',key='x'*40))
            (self.root/'service.key').write_text('x'*40)
            (self.root/'service.key').chmod(0o600)
            with self.assertRaises(ValueError):
                managed.handle(m,dict(data,op='enable',key='z'*40))
            self.assertEqual(managed.handle(m,dict(data,op='enable',key='x'*40))['port'],18092)
            self.assertEqual(remote.run.call_count,2)
            command=remote.run.call_args[0][0]
            self.assertIn("BMC_SERVICE=sample",command)
            self.assertNotIn("manager sample",command)

    def test_paired_services(self):
        for profile in ('normal','mleak'):
            unit=self.service/profile
            unit.write_text("""#!/bin/sh
case "$1" in
stop) : > "$0.pid"; [ ! -f exited ] || mv ../../proc/22 ../../proc/previous;;
start) echo 23 > "$0.pid";;
esac
""")
            unit.chmod(0o700)
        (self.service/'normal.pid').write_text('22\n')
        (self.service/'port').write_text('18092\n')
        (self.service/'control').write_text(Path('profile-pair.sh').read_text().replace('/proc/',str(self.root)+'/proc/'))
        self.assertEqual(self.call('enable',22),'uncertain')
        self.assertFalse((self.service/'mleak.pid').exists())
        (self.service/'normal.pid').write_text('22\n')
        (self.service/'exited').touch()
        self.assertEqual(self.call('enable',22),'mleak 23 230 18092')
        (self.service/'normal.pid').write_text('24\n')
        self.assertEqual(self.call('status',23),'unknown')

    def test_private_service_selector(self):
        import os
        agent=self.root/'manager'
        agent.write_text(self.agent)
        # No service name or service directory in manager/control argv.
        (self.service/'control').write_text('#!/bin/sh\n[ "$0" = ./control ] || exit 1\nprintf "normal 22 0\\n"\n')
        result=subprocess.run(['sh',str(agent),'status','22','220'],env=dict(os.environ,BMC_SERVICE='sample'),capture_output=True,text=True)
        self.assertEqual(result.stdout.strip(),'normal 22 220 0')
