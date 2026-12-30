import asyncio
import json
import unittest
from unittest.mock import patch, AsyncMock

from isolated_server import isolated_server
import allocations
import memory

BLOCK=dict(ptr='0x100',size=12,time=101,caller='0xf0',func='sample',module='test.so',tid=2,thread='worker')
RAW=dict(total=10,shown=1,truncated=1,blocks=[BLOCK])
STATS=dict(proc='demo',pid=22,live_bytes=120,live_blocks=10,vm_rss_kb=4,untracked=0)


def setUpModule():
    global server
    server = isolated_server()


class Allocations(unittest.TestCase):
    def request(self,op,**data):
        return asyncio.run(allocations.handle(dict(op=op,**data),server.HOME,server.database))

    def test_full_analysis(self):
        base=dict(source='local:18000',proc='demo',pid=4222,session_ms=7,untracked=0,live_bytes=0)
        def add(n,**changes):
            rows=[dict(BLOCK,ptr=hex(i+1),size=10,func='sample+0x12') for i in range(n)]
            raw=dict(total=n,shown=n,truncated=0,blocks=rows)
            if changes.pop('cut',False):
                raw.update(total=n+1000,truncated=1)
            stats=dict(base,**changes)
            self.request('list')
            with server.database() as db:
                return db.execute('INSERT INTO allocation_snapshots(name,stamp,body,stats) VALUES(?,?,?,?)',
                    ('fixture',n,json.dumps(raw),json.dumps(stats))).lastrowid
        a=add(1200)
        b=add(1201)
        other=add(1202,session_ms=8)
        c=add(1203)
        result=self.request('analysis',id=c)
        self.assertEqual(result['previous'],b)
        self.assertEqual(result['ranking'][0]['delta'],30)
        self.assertEqual(result['ranking'][0]['periods'],2)
        self.assertEqual(result['rows'][0]['count'],[0,1203])
        compare=self.request('analysis',id=c,baseline=a,mode='detail',page=1)
        self.assertEqual(len(compare['rows']),25)
        self.assertEqual(compare['count'],2403)
        with self.assertRaises(ValueError):
            self.request('analysis',id=c,baseline=other)
        legacy=add(1206,session_ms=0)
        old=add(1207,session_ms=0)
        self.assertIsNone(self.request('analysis',id=old)['growth'])
        self.assertEqual(self.request('analysis',id=old,baseline=legacy)['base']['total'],1206)
        cut=add(1204,cut=True)
        self.assertEqual(self.request('analysis',id=cut)['ranking'],[])
        self.assertEqual(self.request('analysis',id=add(1205,untracked=1))['ranking'],[])

    def test_full_live(self):
        (server.HOME/'mleak.json').write_text('{"new":"127.0.0.1:18091","old":"127.0.0.1:18092"}')
        stats=dict(STATS,live_blocks=1100,full_limit=65536,session_ms=42)
        raw=dict(total=1100,shown=1100,truncated=0,blocks=[dict(BLOCK,ptr=hex(i+1)) for i in range(1100)])
        with patch.object(memory,'read',new_callable=AsyncMock) as read:
            read.side_effect=[stats,raw,stats,STATS]
            saved=self.request('capture',source='new',pid=22,full=True)
            self.assertEqual(self.request('open',**saved)['shown'],1100)
            with self.assertRaisesRegex(ValueError,'旧版'):
                self.request('capture',source='old',pid=22,full=True)
            self.assertEqual([x.args[1] for x in read.await_args_list],['stats','blocks-full','stats','stats'])

    def test_roundtrip(self):
        args=dict(name='blocks120',text=json.dumps(RAW))
        saved=self.request('import',**args)
        self.assertEqual(saved,self.request('import',**args))
        d=self.request('open',id=saved['id'])
        self.assertTrue(d['truncated'])
        self.assertEqual(d['blocks'][0]['size'],12)
        self.assertEqual(d['total'],10)
        for bad in [dict(RAW,total=0),dict(RAW,shown=0),dict(RAW,truncated=0),
                    dict(RAW,blocks=[dict(BLOCK,size=-1)]),{},[]]:
            with self.assertRaises(ValueError):
                self.request('import',name='bad',text=json.dumps(bad))

    def test_snapshot(self):
        (server.HOME/'mleak.json').write_text('{"local":"127.0.0.1:18097"}')
        with patch.object(memory,'read',new_callable=AsyncMock) as read:
            read.side_effect=[STATS,RAW,STATS]
            result=self.request('capture',source='local',pid=22)
            self.assertEqual(self.request('open',**result)['stats']['live_bytes'],120)
            with self.assertRaises(ValueError):
                self.request('capture',source='local',pid=22)
            self.assertEqual([a.args[1] for a in read.await_args_list],['stats','blocks','stats'])

    def test_pid_changed(self):
        (server.HOME/'mleak.json').write_text('{"other":"127.0.0.1:18098"}')
        with patch.object(memory,'read',new_callable=AsyncMock) as read:
            read.side_effect=[STATS,RAW,dict(STATS,pid=23)]
            with self.assertRaises(ValueError):
                self.request('capture',source='other',pid=22)

    def test_jsonl(self):
        text='\n'.join(json.dumps(dict(STATS,epoch=t,live_bytes=t)) for t in (100,160))
        self.assertEqual(memory.parse_history(text)['recent'],[[100,100,4],[160,160,4]])
        with self.assertRaises(ValueError):
            memory.parse_history(text+'\n'+json.dumps(dict(STATS,pid=24,epoch=220)))

if __name__=='__main__':
    unittest.main()
