from pathlib import Path
import json, tempfile, unittest
from unittest.mock import patch
from tornado.testing import AsyncHTTPTestCase
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from isolated_server import isolated_server


def setUpModule():
    global s
    s = isolated_server()


def key():
    return Ed25519PrivateKey.generate().public_key().public_bytes(Encoding.OpenSSH,PublicFormat.OpenSSH).decode()

class Trust(AsyncHTTPTestCase):
    def get_app(self):
        s.PORT=self.get_http_port()
        return s.application()

    def post(self,code=200,**data):
        r=self.fetch('/api/hostkeys',method='POST',headers={'X-BMC':'1'},body=json.dumps(data))
        self.assertEqual(r.code,code,r.body)
        return json.loads(r.body)

    def test_first_file(self):
        folder=Path(tempfile.mkdtemp())
        path=folder/'known_hosts'
        key1=key()
        s.hostkeys.append(path,'192.168.9.4',key1)
        self.assertEqual(path.stat().st_mode & 0o777,0o600)
        self.assertEqual(s.hostkeys.saved_keys(path,'192.168.9.4'),[key1])

    def test_trust(self):
        with s.database() as db:
            uid=s.save(db,dict(ip='192.168.9.2'))
        path=s.HOME/'known_hosts'
        first,other=key(),key()
        path.write_text('192.168.9.3 '+other+'\n')
        with patch('hostkeys.fetch_key',return_value=[first]) as fetch:
            self.post(400,op='inspect',id=uid,ip='192.168.9.1')
            self.post(400,op='inspect',id=999)
            fetch.assert_not_called()
            info=self.post(op='inspect',id=uid)
            self.assertEqual(info['status'],'new')
            request=dict(op='trust',id=uid,ticket=info['ticket'],fingerprint=info['fingerprint'])
            self.post(400,**dict(request,fingerprint='SHA256:bad'))
            fetch.return_value=[other]
            request["ticket"]=self.post(op="inspect",id=uid)["ticket"]
            fetch.return_value=[first]
            request["fingerprint"]=s.hostkeys.fingerprint(other)
            self.assertEqual(self.post(**request)["status"],"changed")
            request["fingerprint"]=info["fingerprint"]
            self.assertNotIn(first,path.read_text())
            fetch.return_value=[first]
            request['ticket']=self.post(op='inspect',id=uid)['ticket']
            self.post(**request)
            self.post(400,**request)
            self.assertEqual(path.read_text(),'192.168.9.3 '+other+'\n192.168.9.2 '+first+'\n')
            self.assertEqual(self.post(op='inspect',id=uid)['status'],'trusted')
            fetch.return_value=[other]
            for _ in range(2):
                r=self.post(op='inspect',id=uid)
                self.assertEqual(r['status'],'changed')
                self.assertNotIn('ticket',r)
            self.assertEqual(path.read_text().count(first),1)
            with s.database() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM alerts').fetchone()[0],1)

if __name__=='__main__':unittest.main()
