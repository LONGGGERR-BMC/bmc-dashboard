import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import AsyncMock

from isolated_server import isolated_server
import allocations
import leakwatch
import insights


def setUpModule():
    global server
    server = isolated_server()


class Insights(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.w=leakwatch.Watch(server.HOME,server.database,{})
        await allocations.handle(dict(op='list'),server.HOME,server.database)
        self.source=self.id()
        (server.HOME/'mleak.json').write_text('{"a":"127.0.0.1:18080","b":"127.0.0.1:18081"}')

    def add(self,t,n,proc='A',session=9,cut=0,untracked=0):
        blocks=[dict(ptr=hex(i+1),size=4096,func='grow+0x5',module='a.so') for i in range(n)]
        blocks.append(dict(ptr='0xffff',size=800000,func='cache+0x3',module='b.so'))
        blocks.append(dict(ptr='0xfffe',size=n*4096,func='<unknown>',module='<unknown>'))
        raw=dict(blocks=blocks,shown=n+2,total=n+2+cut,truncated=cut)
        info=dict(proc=proc,pid=44,session_ms=session,source=self.source,untracked=untracked)
        with server.database() as db:
            return db.execute('INSERT INTO allocation_snapshots(name,stamp,body,stats) VALUES(?,?,?,?)',
                              ('test',t,json.dumps(raw),json.dumps(info))).lastrowid

    async def test_rating(self):
        for i in range(5):
            key=self.add(100+i*900,1+20*i)
            self.add(100+i*900,100,proc='B')
        report=await self.w.handle(dict(op='risk',id=key))
        grow,cache=report['rows']
        self.assertGreaterEqual(grow['score'],70)
        self.assertEqual(grow['delta'],80*4096)
        self.assertEqual(grow['rate'],80*4096)
        self.assertEqual(cache['score'],0)
        self.assertEqual(report['samples'],5)
        for args in [dict(cut=1),dict(untracked=1),dict(session=0),dict(session=10)]:
            key=self.add(3900,101,**args)
            self.assertFalse((await self.w.handle(dict(op='risk',id=key)))['rows'])

    async def test_serial_jobs(self):
        cfg=dict(op='start',proc='demo',pid=3,mode='light',minutes=5,kib=16,session=9)
        first=await self.w.handle(dict(cfg,route=dict(op='live',source='a')))
        second=await self.w.handle(dict(cfg,proc='second',pid=4,route=dict(op='live',source='b')))
        self.assertEqual(len(second['jobs']),2)
        self.w.read=AsyncMock(side_effect=ValueError('设备无响应'))
        await self.w.tick()
        await self.w.tick()
        self.w.read.assert_awaited_once()
        state=await self.w.handle(dict(op='status'))
        self.assertTrue(state['enabled'])
        self.assertFalse(state['jobs'][0]['enabled'])
        self.assertTrue(state['jobs'][1]['enabled'])
        await self.w.handle(dict(op='stop',key=second['jobs'][1]['key']))
        self.assertFalse((await self.w.handle(dict(op='status')))['enabled'])

    def test_strict(self):
        folder=Path(tempfile.mkdtemp())
        src=folder/'fixture.c'
        debug=folder/'a.so'
        original=folder/'a.stripped'
        src.write_text('int demo(void){return 11;}\n')
        subprocess.run(['cc','-g','-fPIC','-shared',str(src),'-o',str(debug)],check=True)
        subprocess.run(['strip','-o',str(original),str(debug)],check=True)
        offset=int(next(x.split()[0] for x in subprocess.check_output(['nm','-D',debug],text=True).splitlines() if x.endswith(' demo')),16)+1
        ref=insights.verify(original,debug)
        result=insights.resolve(debug,ref,'demo+'+hex(offset))
        self.assertEqual(result['line'],1)
        self.assertEqual(result['file'],'fixture.c')
        src.write_text('int demo(void){return 18;}\n')
        subprocess.run(['cc','-g','-fPIC','-shared',str(src),'-o',str(debug)],check=True)
        with self.assertRaises(ValueError):
            insights.verify(original,debug)
        with self.assertRaises(ValueError):
            insights.resolve(debug,ref,'demo+'+hex(offset))
