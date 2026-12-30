import json
import unittest
from unittest.mock import patch, AsyncMock

from isolated_server import isolated_server
import memory
from tornado.testing import AsyncHTTPTestCase

HISTORY = dict(recent_times=[10, 20, 50], recent_leak=[999, 100, 115],
               recent_rss=[22, 33, 44], session_count=2)
STATS = dict(pid=33, proc='Demo', live_bytes=115, live_blocks=3,
             vm_size_kb=300, vm_rss_kb=44, untracked=0)


def setUpModule():
    global server
    server = isolated_server()


class TestMemory(AsyncHTTPTestCase):
    def get_app(self):
        server.PORT = self.get_http_port()
        return server.application()

    def post(self, data, status=200):
        r = self.fetch('/api/memory', method='POST', body=json.dumps(data),
                       headers={'Content-Type':'application/json','X-BMC':'1'})
        self.assertEqual(r.code, status, r.body)
        return json.loads(r.body)

    def test_rate(self):
        self.assertEqual(memory.history(HISTORY)['rate'], 30)
        for item in [dict(session_count=1), dict(recent_times=[10,21,21])]:
            self.assertIsNone(memory.history({**HISTORY, **item})['rate'])
        with self.assertRaises(ValueError):
            memory.history(dict(HISTORY, recent_rss=[]))

    def test_archive(self):
        data = dict(version=1, recent=[[11,23,45]], long=[[9,30,45]])
        req = dict(op='import', name='history_8080.json', text=json.dumps(data))
        saved = self.post(req)
        self.assertEqual(self.post(req)['id'], saved['id'])
        result = self.post(dict(op='open', id=saved['id']))
        self.assertEqual(result['recent'], data['recent'])
        self.assertIsNone(result['rate'])
        self.post(dict(req, text='{"recent":[[1,-1,1]],"version":1}'), 400)
        self.post(dict(req, text='{}'), 400)

    def test_failures(self):
        from tornado.httpclient import HTTPClientError
        from tornado.simple_httpclient import HTTPTimeoutError
        cases = [([ConnectionRefusedError()], '拒绝连接', 'stats'),
                 ([HTTPTimeoutError('fixture')], '超时', 'stats'),
                 ([HTTPClientError(404)], 'HTTP 404', 'stats'),
                 ([STATS, {}], '格式', 'history')]
        for i,(responses,reason,stage) in enumerate(cases):
            port=18200+i
            (server.HOME/'mleak.json').write_text(json.dumps({'test':'127.0.0.1:%d'%port}))
            with patch.object(memory,'read',new_callable=AsyncMock) as read:
                read.side_effect=responses
                req=dict(op='live',source='test')
                msg=self.post(req,400)['error']
                self.assertIn(reason,msg)
                self.assertIn('/api/'+stage,msg)
                self.assertIn(str(port),msg)
                self.assertNotIn('fixture',msg)
                self.assertEqual(self.post(req,400)['error'],msg)
                self.assertEqual(read.await_count,len(responses))

    def test_live(self):
        device = server.HOME/'mleak.json'
        device.write_text('{"local":"127.0.0.1:18097"}')
        with patch.object(memory,'read',new_callable=AsyncMock) as read:
            read.side_effect = [STATS, HISTORY]
            req = dict(op='live', source='local')
            self.post(dict(req, source='other'),400)
            self.assertEqual(self.post(req)['stats'], STATS)
            self.assertEqual(self.post(req)['rate'],30)
            self.assertEqual(read.await_count,2)


    def test_process_check(self):
        ip='192.168.12.123'
        import sqlite3
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript('CREATE TABLE devices(id INTEGER PRIMARY KEY, ip TEXT);'
                         'CREATE TABLE process_guard(ip TEXT,trip TEXT,due INTEGER);')
        uid=db.execute('INSERT INTO devices(ip) VALUES(?)',(ip,)).lastrowid
        isolated=patch.object(server,'database',return_value=db)
        isolated.start()
        self.addCleanup(isolated.stop)
        port=memory.SITE['mleak_ports'][0]
        req=dict(op='check',device=uid,ip=ip,port=port,pid=33,proc='Demo')
        with patch.object(memory,'read',new_callable=AsyncMock) as read:
            read.return_value=STATS
            for wrong in [dict(port=0),dict(ip='192.168.12.122'),dict(source='local'),dict(pid=True)]:
                self.post(dict(req,**wrong),400)
            read.assert_not_called()
            result=self.post(req)
            self.assertEqual(result['stats']['live_bytes'],115)
            self.assertFalse(result['cached'])
            for wrong in [dict(pid=34),dict(proc='other')]:
                result=self.post(dict(req,**wrong))
                self.assertNotIn('stats',result)
                self.assertFalse(result['matched'])
            self.assertTrue(self.post(req)['cached'])
            read.assert_awaited_once_with('%s:%d'%(ip,port),'stats')
            read.return_value=HISTORY
            full=self.post(dict(op='live',device=uid,port=port))
            self.assertEqual(full['stats'],STATS)
            self.assertEqual(full['rate'],30)
            self.assertEqual([c.args[1] for c in read.await_args_list],['stats','history'])


if __name__ == '__main__':
    unittest.main()
