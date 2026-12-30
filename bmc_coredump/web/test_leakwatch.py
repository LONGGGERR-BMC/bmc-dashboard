import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch
from isolated_server import isolated_server
import allocations
import leakwatch as w


def setUpModule():
    global server
    server = isolated_server()


def stats(n=10,session=88):
    return dict(pid=7,proc='demo',live_blocks=2,live_bytes=n,session_ms=session,
                full_limit=65536,untracked=0,vm_rss_kb=4)


class WatchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.watch=w.Watch(server.HOME,server.database,{})
        (server.HOME/'mleak.json').write_text('{"demo":"127.0.0.1:18099"}')
        self.config=dict(op='start',route=dict(source='demo',op='live'),pid=7,proc='demo',
                         session=88,mode='smart',minutes=5,kib=1)
        self.watch.read=AsyncMock(return_value=dict(stats=stats(),checked=1))
        self.watch.capture=AsyncMock(return_value=dict(id=12))

    async def sample(self,n,epoch,session=88):
        self.watch.read.return_value=dict(stats=stats(n,session),checked=epoch)
        await self.watch.tick()

    async def test_default_and_growth(self):
        await self.watch.tick()
        self.watch.read.assert_not_called()
        await self.watch.handle(self.config)
        for i in range(1,5):
            await self.sample(i*400,i)
        self.watch.capture.assert_not_called()
        for i in range(2,5):
            self.watch.job['due']=0
            await self.sample(i*400,i)
        self.watch.capture.assert_awaited_once()
        self.assertEqual(self.watch.job['snapshot'],12)
        await self.watch.handle(dict(op='stop'))
        self.assertFalse(self.watch.job['enabled'])

    async def test_timed_and_session_change(self):
        await self.watch.handle(dict(self.config,mode='deep'))
        self.watch.job.update(due=0,next_full=0)
        await self.sample(22,2)
        self.watch.capture.assert_awaited_once()
        self.watch.job['due']=0
        await self.sample(44,3,session=90)
        self.assertFalse(self.watch.job['enabled'])
        self.assertIn('会话',self.watch.job['note'])

    async def test_stopped_while_reading(self):
        await self.watch.handle(dict(self.config,mode='deep'))
        self.watch.job.update(due=0,next_full=0)
        async def stop(*a):
            await self.watch.handle(dict(op='stop'))
            return dict(stats=stats(),checked=4)
        self.watch.read.side_effect=stop
        await self.watch.tick()
        self.watch.capture.assert_not_called()

    async def test_protection(self):
        for change in [dict(minutes=1),dict(route={'op':'confirm','device':1}),dict(session=0)]:
            with self.assertRaises(ValueError):
                await self.watch.handle(dict(self.config,**change))
        await self.watch.handle(dict(self.config,mode='deep'))
        self.watch.job.update(due=0,next_full=0)
        self.watch.capture.side_effect=ValueError('设备已停止采集，CPU 繁忙')
        await self.sample(22,2)
        self.assertFalse(self.watch.job['enabled'])
        self.assertIn('CPU',self.watch.job['note'])

    async def test_limit_and_repeated_check(self):
        await self.watch.handle(dict(self.config,mode='deep',limit=1))
        self.watch.job.update(due=0,next_full=0,checked=10)
        await self.sample(20,10)
        self.watch.capture.assert_not_called()
        self.watch.job['due']=0
        await self.sample(24,11)
        self.assertEqual(self.watch.job['saved'],1)
        self.assertFalse(self.watch.job['enabled'])
        await self.watch.tick()
        self.watch.capture.assert_awaited_once()

    async def test_hold_on_old_session(self):
        import memory
        with patch.object(memory,'read',new_callable=AsyncMock,return_value=stats(session=99)) as read:
            with self.assertRaisesRegex(ValueError,'会话变化'):
                await w.Watch.capture(self.watch,dict(route=self.config['route'],pid=7,session=88))
            read.assert_awaited_once_with('127.0.0.1:18099','stats')

    async def test_light_only(self):
        await self.watch.handle(dict(self.config,mode='light',session=0))
        for i in range(1,7):
            self.watch.job['due']=0
            await self.sample(i*2000,i,session=0)
        self.assertTrue(self.watch.job['enabled'])
        self.watch.capture.assert_not_called()

    async def test_reports(self):
        await allocations.handle(dict(op='list'),server.HOME,server.database)
        def add(n,session=88,cut=0):
            rows=[dict(ptr='0x1',size=n,func='pool+0x12',module='m',time=91000),
                  dict(ptr='0x2',size=8,func='hold',module='m',time=100001)]
            raw=dict(blocks=rows,shown=2,total=2+cut,truncated=cut)
            with server.database() as db:
                return db.execute('INSERT INTO allocation_snapshots(name,stamp,body,stats) VALUES(?,?,?,?)',
                    ('test',100000,json.dumps(raw),json.dumps(dict(stats(session=session),source='test')))).lastrowid
        add(20);add(22,session=99);add(26,cut=1);key=add(30)
        result=await self.watch.handle(dict(op='trend',id=key,site=['pool','m']))
        self.assertEqual([r['bytes'] for r in result['points']],[20,None,30])
        result=await self.watch.handle(dict(op='age',id=key,seconds=3600))
        self.assertEqual(result['unknown'],1)
        self.assertEqual(result['rows'][0]['oldest'],9000)
        self.assertEqual(result['rows'][0]['bytes'],30)
