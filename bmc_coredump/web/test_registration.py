import unittest
import registration as r
class Registration(unittest.TestCase):
 def test_patch(self):
  s='#!/bin/sh\ncase "$1" in\nstart)\n /usr/bin/sample --daemon\n ;;\nstop) killall sample;;\nesac\n'
  out=r.debug_script(s,'/usr/bin/sample','/var/bmc-services/sample','192.168.1.2',18097)
  self.assertIn('LD_PRELOAD=',out)
  self.assertIn('stop) killall sample;;',out)
 def test_reject(self):
  for s in ['exec "$EXE"','/usr/bin/sample; reboot',' /usr/bin/sample $(bad)','LD_PRELOAD=other /usr/bin/sample']:
   with self.assertRaises(ValueError):r.debug_script(s,'/usr/bin/sample','/var/bmc-services/sample','192.168.1.2',18097)
 def test_scope(self):
  scope=r.FileScope({'/var/bmc-services/example/config'})
  self.assertIn('BMC1',scope.read_files({'/var/bmc-services/example/config':'x'}))
  with self.assertRaises(ValueError):scope.read_files({'/etc/shadow':'x'})

 def test_relative_background(self):
  s='case "$1" in\n start)\n cd /usr/bin\n ./sample&\n ;;\n stop) echo stop;;\nesac\n'
  out=r.debug_script(s,'/usr/bin/sample','/var/bmc-services/sample','192.168.1.2',18097)
  self.assertIn('LD_PRELOAD=/var/bmc-services/sample/libmleak.so /usr/bin/sample&',out)
 def test_relative_wrong_or_uncertain_directory(self):
  for s in ['cd /other\n./sample&\n','cd /usr/bin\nif false; then cd /other; fi\n./sample&\n','cd /usr/bin\n./sample && reboot\n']:
   with self.assertRaises(ValueError):r.debug_script(s,'/usr/bin/sample','/var/bmc-services/sample','192.168.1.2',18097)
