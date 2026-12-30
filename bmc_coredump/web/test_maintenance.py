import sqlite3
import tempfile
import unittest
from pathlib import Path
import maintenance as m


class Recovery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.base, self.backup, self.new = root/'site', root/'backup', root/'restored'
        self.base.mkdir()
        with sqlite3.connect(str(self.base/'inventory.db')) as db:
            db.execute('CREATE TABLE devices(id INTEGER)')
            db.execute('INSERT INTO devices VALUES (2)')
        (self.base/'devices.key').write_bytes(b'sample')
        (self.base/'archives').mkdir()
        (self.base/'archives/core').write_bytes(b'core')
        (self.base/'release-old').mkdir()

    def test_round_trip(self):
        m.snapshot(self.base,self.backup)
        m.restore(self.backup,self.new)
        self.assertEqual((self.new/'archives/core').read_bytes(), b'core')
        self.assertFalse((self.new/'release-old').exists())
        self.assertEqual(m.counts(self.new),{'devices':1})
        with self.assertRaises(FileExistsError):
            m.restore(self.backup,self.new)

    def test_damage(self):
        m.snapshot(self.base,self.backup)
        (self.backup/'data/archives/core').write_bytes(b'changed')
        with self.assertRaises(ValueError):
            m.restore(self.backup,self.new)
        self.assertFalse(self.new.exists())

    def test_link(self):
        (self.base/'external').symlink_to('/etc/hosts')
        with self.assertRaises(ValueError):
            m.snapshot(self.base,self.backup)

    def test_busy(self):
        with sqlite3.connect(str(self.base/'inventory.db')) as db:
            db.executescript('CREATE TABLE jobs(status TEXT); INSERT INTO jobs VALUES ("running");')
        with self.assertRaises(ValueError):
            m.idle(self.base)

    def test_sdk_permissions(self):
        sdk=self.base/'debugger'
        sdk.write_bytes(b'test only')
        sdk.chmod(0o755)
        m.snapshot(self.base,self.backup)
        m.restore(self.backup,self.new)
        self.assertEqual((self.new/'debugger').stat().st_mode & 0o777,0o700)
        self.assertEqual((self.new/'devices.key').stat().st_mode & 0o777,0o600)
        (self.backup/'data/debugger').chmod(0o600)
        with self.assertRaises(ValueError):
            m.verify_backup(self.backup)
