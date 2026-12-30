import io
import json
import unittest
import zipfile
from unittest.mock import AsyncMock
from isolated_server import isolated_server
import allocations as a
import leakarchive as archive
import leakwatch


def setUpModule():
    global server
    server = isolated_server()


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.text=json.dumps(dict(total=2,shown=1,truncated=1,blocks=[
            dict(size=123,ptr='0xaa',func='<script>alert(1)</script>')]))
        self.key=a.store(dict(op='import',name='demo',text=self.text),server.HOME,server.database)['id']

    def runop(self,op,**kw):
        return archive.handle(dict(op=op,ids=[self.key],**kw),server.HOME,server.database)

    def test_recycle(self):
        with self.assertRaises(ValueError):
            self.runop('trash')
        token=self.runop('prepare')['token']
        with self.assertRaises(ValueError):
            self.runop('trash',token=token,confirm='yes')
        token=self.runop('prepare')['token']
        self.runop('trash',token=token,confirm='确认')
        self.assertIn(self.key,[x['id'] for x in self.runop('list')['trash']])
        for op in ('raw','report','zip'):
            with self.assertRaises(ValueError):
                self.runop(op)
        with self.assertRaises(ValueError):
            a.store(dict(op='open',id=self.key),server.HOME,server.database)
        self.runop('restore')
        with self.assertRaises(ValueError):
            self.runop('trash',token=token,confirm='确认')
        self.assertEqual(self.runop('raw')[1].decode(),self.text)

    def test_downloads(self):
        html=self.runop('report')[1].decode()
        self.assertIn('截断',html)
        self.assertNotIn('<script>',html)
        self.assertIn('&lt;script&gt;',html)
        with zipfile.ZipFile(io.BytesIO(self.runop('zip')[1])) as z:
            self.assertEqual(json.loads(z.read('manifest.json'))[0]['id'],self.key)
            self.assertEqual(z.read(str(self.key)+'.json').decode(),self.text)
        for keys in ([],[self.key,999999],[self.key]*2,[True],list(range(1,22))):
            with self.assertRaises(ValueError):
                archive.handle(dict(op='zip',ids=keys),server.HOME,server.database)


class AlarmTests(unittest.IsolatedAsyncioTestCase):
    async def test_alerts(self):
        w=leakwatch.Watch(server.HOME,server.database,{})
        (server.HOME/'mleak.json').write_text('{"demo":"127.0.0.1:18099"}')
        cfg=dict(op='start',route=dict(source='demo',op='live'),pid=7,proc='demo',
                 session=88,mode='light',minutes=5,kib=1)
        await w.handle(cfg)
        w.read=AsyncMock()
        for i in range(1,7):
            w.job['due']=0
            w.read.return_value=dict(checked=i,stats=dict(proc='demo',pid=7,session_ms=88 if i<6 else 89,live_bytes=i*400))
            await w.tick()
        self.assertFalse(w.job['enabled'])
        await w.handle(cfg)
        w.next_read.clear()  # Simulate passage of the shared device cooldown.
        w.read.side_effect=TimeoutError('private')
        await w.tick()
        with server.database() as db:
            rows=db.execute("SELECT message FROM alerts WHERE message LIKE 'mleak%' AND retry=0").fetchall()
        self.assertEqual(len(rows),3)
        for row,label in zip(rows,['持续增长','会话变化','采集失败']):
            self.assertIn(label,row[0])
            self.assertNotIn('private',row[0])
