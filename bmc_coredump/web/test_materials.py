import io, tempfile, unittest, zipfile
from pathlib import Path
import materials as m

class Materials(unittest.TestCase):
    def test_choice(self):
        a=dict(digest='a',items=[['usr/bin/app',40,1,1,'abc',True]])
        meta=dict(executable='/usr/bin/app',machine=40,bits=32,endian='little')
        self.assertEqual(m.choose([a],meta),'a')
        self.assertEqual(m.choose([a],dict(meta,bits=64)),'')
        with self.assertRaises(ValueError):
            m.choose([a,dict(a,digest='b')],meta)
    def test_sources(self):
        folder=Path(tempfile.mkdtemp())
        path=folder/'src.zip'
        with zipfile.ZipFile(path,'w') as z:
            z.writestr('main.c','first\nsecond')
            z.writestr('README','not code')
        frames=[dict(location='main.c:2',source='')]
        self.assertEqual(m.snippets(path,frames),1)
        self.assertIn('second',frames[0]['source'])
        with zipfile.ZipFile(folder/'bad.zip','w') as z:
            z.writestr('../main.c','bad')
        with self.assertRaises(ValueError):
            m.index(folder/'bad.zip','source')
    def test_index(self):
        folder=Path(tempfile.mkdtemp())
        with zipfile.ZipFile(folder/'test.zip','w') as z:
            z.write('/usr/bin/true','root/usr/bin/true')
        self.assertEqual(m.index(folder/'test.zip','symbols')[0][0],'usr/bin/true')
