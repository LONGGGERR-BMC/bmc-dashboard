import unittest, time, json, struct, tarfile
from pathlib import Path
from unittest.mock import patch
from isolated_server import isolated_server
import collector as c


def setUpModule():
    global s
    s = isolated_server()


def core():
    header=struct.pack('<16sHHIIIIIHHHHHH',b'\x7fELF\x01\x01\x01',4,40,1,0,52,0,0,52,32,1,0,0,0)
    notes=struct.pack('<III',5,148,1)+b'CORE\0\0\0\0'+bytes(148)
    return header+struct.pack('<8I',4,84,0,0,len(notes),0,0,4)+notes

class Phase(unittest.TestCase):
    def test_workflow(self):
        with s.database() as con:
            ids=[s.save(con,dict(ip='192.168.10.'+str(i),password='dummy')) for i in (7,8)]
        engine=s.engine
        self.assertFalse(engine.state()['monitors'])
        with self.assertRaises(ValueError):
            engine.command('collect',dict(ids=ids,path='/etc/passwd'))
        engine.command('collect',dict(ids=ids,path='/tmp/core'))
        self.assertEqual(len(engine.state()['jobs']),2)
        with patch.object(c,'scan',return_value=('done','ok',{})):
            engine.tick()
            engine.tick()
        self.assertTrue(all(x['status']=='done' for x in engine.state()['jobs']))
        engine.command('monitor',dict(ids=ids,path='/tmp',interval=60))
        self.assertEqual(len(engine.state()['monitors']),2)
        engine.command('pause',dict(ids=ids))
        self.assertFalse(any(m['enabled'] for m in engine.state()['monitors']))
        self.assertTrue(c.window('22:00','06:00','23:20'))
        self.assertFalse(c.window('22:00','06:00','12:00'))
        self.assertGreaterEqual(c.backoff(300,2),600)
        self.assertTrue(c.pressure(85,90000,100000))
        self.assertTrue(c.pressure(0,1024,100000))
        self.assertFalse(c.pressure(.1,90000,100000))

    def test_file(self):
        p=s.HOME/'example'
        p.write_bytes(core())
        self.assertEqual(c.inspect_core(p)['arch'],'ARM')
        p.write_bytes(core()[:-1])
        with self.assertRaises(ValueError):
            c.inspect_core(p)
        for path in ['/tmp/../../etc','/proc','/tmp/core;id','/dev/mem','/tmp/core\n']:
            with self.assertRaises(ValueError): c.validate(path)

if __name__=='__main__':unittest.main()
