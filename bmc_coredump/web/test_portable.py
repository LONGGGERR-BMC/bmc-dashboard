import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import site_config as cfg
import core_analysis as ca


class Portable(unittest.TestCase):
    def setUp(self):
        self.home=Path(tempfile.mkdtemp())

    def setup_file(self,**data):
        (self.home/'platform.json').write_text(json.dumps(data))
        return cfg.load(self.home)

    def test_new_server(self):
        with patch.dict(os.environ,{'PATH':''}):
            self.assertEqual(ca.configuration(self.home),(None,None))
        values=self.setup_file(core_roots=['/srv/dumps'],default_core='/srv/dumps',
                               critical_processes=['supervisor'],mleak_ports=[19012])
        self.assertEqual(values['mleak_ports'],[19012])
        self.assertEqual(values['default_core'],'/srv/dumps')

    def test_bad_settings(self):
        for item in [dict(core_roots=['/']),dict(default_core='/tmp/../../etc'),
                     dict(core_roots=['/proc/files']),dict(mapped_files=['/dev/x']),
                     dict(mleak_ports=[22]),dict(critical_processes=['bad name']),
                     dict(networks=['0.0.0.0/0']),dict(sdk_roots=['relative']),dict(mispelled=[])]:
            with self.assertRaises(ValueError):
                self.setup_file(**item)

    def test_existing_address(self):
        import sqlite3,collector,memory
        db=sqlite3.connect(':memory:')
        db.executescript("CREATE TABLE devices(id,ip); INSERT INTO devices VALUES(1,'10.2.0.4');")
        with patch.dict(cfg.SITE,networks=['10.3.0.0/16']):
            with self.assertRaisesRegex(ValueError,'网段'):
                memory.endpoint(dict(device=1,port=18080),self.home,lambda:db)
            with self.assertRaisesRegex(ValueError,'网段'):
                collector.Remote(self.home,dict(ip='10.2.0.4'),' ',256,lambda:False)

    def test_per_device(self):
        for name in ['one','two']:
            (self.home/'projects'/name).mkdir(parents=True)
        (self.home/'core-analysis.json').write_text(json.dumps(dict(
            project=str(self.home/'projects'/'one'),devices={'10.1.1.2':{'project':str(self.home/'projects'/'two')}})))
        self.assertEqual(ca.configuration(self.home,'10.1.1.2')[0],self.home/'projects'/'two')
        self.assertEqual(ca.configuration(self.home,'10.1.1.3')[0],self.home/'projects'/'one')

if __name__=='__main__':
    unittest.main()
