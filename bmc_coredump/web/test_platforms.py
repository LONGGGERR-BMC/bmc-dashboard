"""Registry tests use only isolated fixtures, with no firmware tree."""
import asyncio
import io
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import toolchains as tc
import toolchain_profiles as sdk


class Registry(unittest.TestCase):
    def setUp(self):
        self.home=Path(tempfile.mkdtemp())
        self.root=self.home/'trusted'
        self.src=self.home/'source'
        self.src.mkdir()
        for name in tc.SOURCES:
            (self.src/name).write_text('source')
        for ctx in (patch.object(sdk,'roots',return_value=([self.home/'code'],[self.root])),
                    patch.object(sdk,'source',return_value=self.src)):
            ctx.start()
            self.addCleanup(ctx.stop)

    def fixture(self,folder):
        base=folder/'bin'
        base.mkdir(parents=True)
        for tool in tc.TOOLS:
            p=base/('arm-linux-'+tool)
            p.write_text('#!/bin/sh\necho 8.3.0\n')
            p.chmod(0o700)
        return str(base/'arm-linux-')

    def api(self,op,**data):
        return asyncio.run(tc.handle(dict(op=op,**data),self.home))

    def test_group_and_edit(self):
        a=self.fixture(self.root/'one')
        self.fixture(self.home/'code/nested/project/workspace/tools/arm-linux')
        result=self.api('scan')
        self.assertEqual(result['duplicates'],1)
        self.assertEqual(len(self.api('list',catalog=True)['tools']),1)
        t=self.api('list',catalog=True)['tools'][0]
        self.assertEqual(len(t['paths']),2)
        self.assertTrue(t['ready'])
        self.assertEqual(self.api('scan')['added'],0)
        self.api('saveTool',id=t['id'],revision=t['revision'],name='ARM测试',prefix=a)
        with self.assertRaises(ValueError):
            self.api('removeTool',id=t['id'],revision=t['revision'],confirm='确认')
        t=self.api('list',catalog=True)['tools'][0]
        self.assertEqual(t['name'],'ARM测试')
        with self.assertRaises(ValueError):
            self.api('removeTool',id=t['id'],revision=t['revision'],confirm='')
        self.api('removeTool',id=t['id'],revision=t['revision'],confirm='确认')
        self.api('scan')
        self.assertEqual(self.api('list',catalog=True)['tools'],[])
        self.assertTrue(Path(a+'gcc').is_file())
        self.api('saveTool',name='重新登记',prefix=a)

    def test_manual_and_boundary(self):
        prefix=self.fixture(self.root/'one')
        self.api('saveTool',name='sdk',prefix=prefix)
        for path in [prefix,'/tmp/gcc-',str(self.root)+'/../one/bin/arm-linux-']:
            with self.assertRaises(ValueError):
                self.api('saveTool',name='x',prefix=path)
        with self.assertRaises(ValueError):
            self.api('scan',root='/')
        with self.assertRaises(ValueError):
            self.api('build',id='missing',revision='bad')

    def test_different_sdk(self):
        self.fixture(self.root/'a')
        self.fixture(self.root/'b')
        (self.root/'b/version').write_text('changed')
        self.assertEqual(self.api('scan')['added'],2)

    def test_changed_sdk(self):
        prefix=self.fixture(self.root/'a')
        self.api('scan')
        t=self.api('list',catalog=True)['tools'][0]
        Path(prefix+'nm').write_text('other')
        with self.assertRaises(ValueError):
            self.api('build',id=t['id'],revision=t['revision'])

        self.api('scan')
        rows=self.api('list',catalog=True)['tools']
        self.assertEqual(len(rows),2)
        self.assertFalse(next(row for row in rows if row['id']==t['id'])['ready'])

    def test_changed_copy(self):
        a=self.fixture(self.root/'a')
        b=self.fixture(self.root/'b')
        self.api('scan')
        t=self.api('list',catalog=True)['tools'][0]
        Path(a+'nm').write_text('new')
        self.api('scan')
        rows=self.api('list',catalog=True)['tools']
        old=next(row for row in rows if row['id']==t['id'])
        self.assertEqual(old['prefix'],b)
        self.assertTrue(old['ready'])
        self.assertEqual(sdk.build_config(self.home,old)['compiler_prefix'],b)

    def test_unsafe_archive(self):
        import sdk_import
        for name in ['../outside','/absolute','a/../../escape']:
            b=io.BytesIO()
            with tarfile.open(fileobj=b,mode='w:gz') as tf:
                tf.addfile(tarfile.TarInfo(name))
            b.seek(0)
            with self.assertRaises(ValueError):
                sdk_import.unpack(b,self.home)


if __name__=='__main__':
    unittest.main()
