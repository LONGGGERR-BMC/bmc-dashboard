"""Boot the prepared package on loopback with a fresh empty data directory."""
import http.client
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import time

home=Path.home()/'.local/share/bmc-dashboard'
if (home/'inventory.db').exists():
    sys.exit('仅限空白测试环境')
release=Path((home/'prepared').read_text())
env=dict(HOME=str(Path.home()),PATH='/usr/bin:/bin',LANG='C.UTF-8',PYTHONPATH=str(release/'deps'),
         BMC_HOST='127.0.0.1',BMC_PORT='18866',BMC_DATA=str(home))
proc=subprocess.Popen([sys.executable,'-BS',str(release/'server.py')],cwd=release,env=env)
try:
    ctx=ssl.create_default_context(cafile=str(home/'server.crt'))
    for _ in range(60):
        if proc.poll() is not None:
            raise RuntimeError('启动失败')
        conn=http.client.HTTPSConnection('127.0.0.1',18866,timeout=3,context=ctx)
        try:
            conn.request('GET','/api/state')
            resp=conn.getresponse()
            if resp.status!=200 or json.loads(resp.read())['devices']!=[]:
                raise RuntimeError('非空环境或接口异常')
            break
        except ConnectionRefusedError:
            time.sleep(.25)
        finally:
            conn.close()
    else:
        raise RuntimeError('启动超时')
    for path in ['/','/app.js','/analysis.js','/style.css']:
        conn=http.client.HTTPSConnection('127.0.0.1',18866,timeout=5,context=ctx)
        conn.request('GET',path)
        resp=conn.getresponse()
        if resp.status!=200 or not resp.read():
            raise RuntimeError(path)
        conn.close()
    print('PASS HTTPS /api/state + static files',sys.version.split()[0])
finally:
    if proc.poll() is None:
        proc.terminate()
        proc.wait(timeout=8)
