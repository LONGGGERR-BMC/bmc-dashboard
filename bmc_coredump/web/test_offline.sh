#!/bin/bash
# Each argument is a Python interpreter. No service registration, no board access.
set -euo pipefail
cd "$(dirname "$(realpath "$0")")"
test "$#" -gt 0 || set -- /usr/bin/python3
for py in "$@"; do
    export BMC_PYTHON="$py"
    export HOME=$(mktemp -d)
    echo "Isolated HOME=$HOME"
    ./dashboard verify
    # Exercise install address selection with the launcher's isolated import path.
    "$py" -I -B -S - <<'CHECK_ADDRESS'
import json, runpy
from unittest.mock import patch
address = runpy.run_path('deploy.py')['address']
sample = '10.1.2.3'
with patch('subprocess.check_output', return_value=json.dumps([{'addr_info':[{'local':sample}]}])):
    assert address('', 8866) == sample
    assert address(sample, 8866) == sample
CHECK_ADDRESS
    ./dashboard prepare
    runtime=$(cat "$HOME/.local/share/bmc-dashboard/prepared")
    PYTHONPATH="$runtime/deps" "$py" -S -B "$runtime/test_web.py"
    PYTHONPATH="$runtime/deps" "$py" -S -B "$runtime/test_portable.py"
    PYTHONPATH="$runtime/deps" "$py" -S -B "$runtime/test_analysis.py"
    PYTHONPATH="$runtime/deps" "$py" -S -B "$runtime/test_offline_gdb.py"
    PYTHONPATH="$runtime/deps" "$py" -S -B "$runtime/test_hostkeys.py"
    PYTHONPATH="$runtime/deps" "$py" -S -B "$runtime/test_phase2.py"
    PYTHONPATH="$runtime/deps" "$py" -S -B "$runtime/test_p0.py"
    PYTHONPATH="$runtime/deps" "$py" -S -B "$runtime/test_transport.py"
    PYTHONPATH="$runtime/deps" "$py" -S -B "$runtime/test_memory.py"
    PYTHONPATH="$runtime/deps" "$py" -S -B "$runtime/test_processes.py"
    PYTHONPATH="$runtime/deps" "$py" -S -B "$runtime/test_realdebug.py"
    PYTHONPATH="$runtime/deps" "$py" -S -B "$runtime/test_toolchains.py"
    PYTHONPATH="$runtime/deps" "$py" -S -B "$runtime/test_platforms.py"
    PYTHONPATH="$runtime/deps" "$py" -S -B "$runtime/test_allocations.py"
    PYTHONPATH="$runtime/deps" "$py" -S -B - "$runtime" <<'PY'
import sys,os,subprocess,json,time,ssl,socket,urllib.request
with socket.socket() as s:
    s.bind(('127.0.0.1',0))
    port=s.getsockname()[1]
env=dict(os.environ,BMC_PORT=str(port),BMC_HOST='127.0.0.1')
p=subprocess.Popen([sys.executable,'-S','-B',sys.argv[1]+'/server.py'],env=env)
try:
    ctx=ssl.create_default_context(cafile=os.path.expanduser('~/.local/share/bmc-dashboard/server.crt'))
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),urllib.request.HTTPSHandler(context=ctx))
    for _ in range(60):
        try:
            with opener.open('https://127.0.0.1:%d/api/state'%port,timeout=3) as r:
                assert json.load(r)['devices']==[]
                print(sys.version.split()[0],'HTTPS OK')
                break
        except urllib.error.URLError:
            if p.poll() is not None: raise
            time.sleep(.2)
    else: raise RuntimeError('service timeout')
finally:
    p.terminate()
    p.wait(timeout=10)
PY
done
