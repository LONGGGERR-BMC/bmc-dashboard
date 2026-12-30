"""Ubuntu x86_64 offline installer. Invoked via dashboard with the system Python."""
import hashlib
import ipaddress
import json
import os
import platform
from pathlib import Path
import shutil
import socket
import subprocess as sp
import sys
import tarfile
import tempfile
import time
from datetime import datetime

ROOT = Path(__file__).resolve().parent
BASE = Path.home()/'.local/share/bmc-dashboard'
UNIT = Path.home()/'.config/systemd/user/bmc-dashboard.service'
NAME = UNIT.name
PY = sys.executable
KIT = ['corekit/'+n for n in ('bmc_coredump','symbols.py','rebuild.py','spx.py')]
FILES = KIT+['isolated_server.py','registration.py','test_registration.py','registered-control.sh','managed.py','service-manager.sh','profile-pair.sh','test_managed.py','static/catalog.js','catalog.py','test_catalog.py','maintenance.py','test_maintenance.py','smoke.py','Dockerfile.verify','docker-verify.sh','OPERATIONS.md','report_export.py','crash_history.py','test_p1web.py','resumable.py','test_p0web.py','materials.py','test_materials.py','discovery.py','test_discovery.py','paired_symbols.py','site_config.py','test_portable.py','readiness.py','test_p0.py','offline_gdb.py','test_offline_gdb.py','core_analysis.py','core_worker.py','test_analysis.py','static/analysis.js','dashboard','deploy.py','askpass','requirements.txt','README.md','server.py','workbench.py','diskspace.py','static/workbench.js',
         'hostkeys.py','test_hostkeys.py','collector.py','delivery.py','engine.py','transfers.py','static/phase.js','static/memory.js','memory.py','test_memory.py',
         'leakarchive.py','test_leakarchive.py','static/leakarchive.js','insights.py','test_insights.py','leakwatch.py','test_leakwatch.py','static/leakwatch.js','allocations.py','static/allocations.js','test_allocations.py',
         'sdk_import.py','toolchain_profiles.py','test_platforms.py','toolchains.py','toolchains_generic.py','TOOLCHAINS.md','test_toolchains.py','static/toolchains.js',
         'processes.py','test_processes.py','static/processes.js','realdebug.py','realdebug_ipmi.py','realdebug_mctp.py','test_realdebug.py','test_mctp.py','static/realdebug.js',
         'test_phase2.py','test_transport.py','test_web.py','test_offline.sh','static/app.js','static/index.html',
         'static/style.css','static/lucide.min.js','static/lucide.LICENSE']
FILES += ['test_help.py','static/help/index.html','static/help/manual.pdf','static/help/reader.js']
FILES += ['static/help/%02d.png' % n for n in range(1,56)]
PIP = 'pip-24.3.1-py3-none-any.whl'
SUPPORTED = {'20.04':'3.8','22.04':'3.10','24.04':'3.12'}


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def run(*args, **kwargs):
    return sp.run(args, check=True, **kwargs)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def package_files():
    return FILES + sorted(str(p) for p in Path('wheels').glob('*.whl'))


def source_file(name):
    # In a source checkout the CLI is shared. Offline packs contain their own copy.
    if name in KIT and not (ROOT/name).exists():
        return ROOT.parent/Path(name).name
    return ROOT/name


def manifest():
    return ''.join(digest(source_file(p))+'  '+p+'\n' for p in package_files())


def verify():
    require(Path('SHA256SUMS').is_file() and Path('SHA256SUMS').read_text()==manifest(),
            '部署包不完整或已更改，请重新解压原始离线包')
    for tag in ('38','310','312'):
        require(list(Path('wheels').glob('cffi-*-cp'+tag+'-cp'+tag+'-*.whl')), '缺少 cffi cp'+tag)
    require((ROOT/'wheels'/PIP).is_file(),'缺少离线 pip')
    print('部署文件校验通过')


def pack():
    verify()
    dest = ROOT/('bmc-dashboard-ubuntu-amd64-'+datetime.now().strftime('%Y%m%d-%H%M%S')+'.tar.gz')
    with tarfile.open(dest,'x:gz') as archive:
        for path in package_files()+['SHA256SUMS']:
            require(not source_file(path).is_symlink(), '打包文件不能为符号链接')
            archive.add(source_file(path),arcname='bmc-dashboard/'+path,recursive=False)
    print(dest, digest(dest))


def check(service):
    verify()
    release = dict(line.split('=',1) for line in Path('/etc/os-release').read_text().splitlines() if '=' in line)
    osver = release['VERSION_ID'].strip('"')
    version = '%d.%d'%sys.version_info[:2]
    print(release['PRETTY_NAME'], platform.machine(), PY, version, flush=True)
    require(release['ID'].strip('"')=='ubuntu' and osver in SUPPORTED, '支持 Ubuntu 20.04、22.04、24.04')
    require(platform.machine()=='x86_64' and sys.implementation.name=='cpython' and version in SUPPORTED.values(),
            '需要 x86_64 和 CPython 3.8、3.10 或 3.12')
    if version != SUPPORTED[osver]:
        print('提示：当前解释器不是该 Ubuntu 版本的默认 Python')
    missing = [t for t in ['sh','awk','openssl','ssh','ssh-keygen','ssh-keyscan']+(['ip','systemctl','loginctl'] if service else []) if not shutil.which(t)]
    require(not missing,'缺少系统工具 '+', '.join(missing)+'，请预装 openssl、openssh-client、iproute2、systemd')
    run(PY,'-I','-S','-c','import sqlite3,ssl,ctypes,xml.parsers.expat,zlib,bz2,lzma')
    require(shutil.disk_usage(Path.home()).free>150*1024**2,'用户目录至少需要 150 MiB 可用空间')
    if not shutil.which('bwrap') or sp.run(['/usr/bin/python3','-IB','-c','import elftools'],stderr=sp.DEVNULL).returncode:
        print('提示：CoreDump 解析需要 bubblewrap 和 python3-pyelftools，缺少时仍可归档。')
    if service:
        bus=sp.run(['systemctl','--user','show-environment'],stdout=sp.DEVNULL)
        require(bus.returncode==0,'systemd 用户会话不可用，请以部署用户正常登录并检查 dbus-user-session')
        linger=sp.run(['loginctl','show-user',str(os.getuid()),'-p','Linger'],capture_output=True,text=True)
        if 'Linger=yes' not in linger.stdout:
            print('提示：未启用 Linger，退出登录后服务可能停止。开机运行需管理员启用 loginctl enable-linger 用户名')
    print('系统依赖检查通过，离线安装无需系统 pip 或 sshpass')


def address(value, port):
    choices=[]
    # The launcher uses -I. Load only the verified sibling without adding cwd to sys.path.
    import runpy
    PRIVATE = runpy.run_path(str(ROOT / "site_config.py"))["PRIVATE"]
    for item in json.loads(sp.check_output(['ip','-j','-4','addr','show','up'])):
        for a in item.get('addr_info',[]):
            ip=ipaddress.IPv4Address(a['local'])
            if any(ip in n for n in PRIVATE):
                choices.append(str(ip))
    require(1024<=port<=65535,'端口须在 1024 至 65535 之间')
    if not value:
        require(len(choices)==1,'未找到唯一内网 IP，请指定 ./dashboard install IP 端口。候选 '+str(choices))
        value=choices[0]
    require(value in choices,'IP 必须是本机已启用的内网 IPv4 地址')
    return value


def certificate(host):
    key,crt=BASE/'server.key',BASE/'server.crt'
    if not key.exists() and not crt.exists():
        run('openssl','req','-x509','-newkey','rsa:3072','-nodes','-days','365','-subj','/CN='+host,
            '-addext','subjectAltName=IP:'+host,'-keyout',key,'-out',crt,stderr=sp.PIPE)
    require(key.is_file() and crt.is_file(),'服务器证书或私钥不完整，不覆盖现有文件')
    import ssl
    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(crt,key)
    run('openssl','x509','-in',crt,'-noout','-checkend','0','-fingerprint','-sha256')
    sans=sp.check_output(['openssl','x509','-in',crt,'-noout','-ext','subjectAltName'],text=True)
    require('IP Address:'+host in [s.strip() for s in sans.splitlines()[-1].split(',')],
            '已有证书不包含目标 IP，请先为新地址配置证书。未覆盖已有密钥。')


def prepare(host,publish=True):
    BASE.mkdir(mode=0o700,parents=True,exist_ok=True)
    require(not (BASE/'inventory.db').exists() or (BASE/'devices.key').is_file(),'已有数据库缺少密钥，停止安装')
    release=Path(tempfile.mkdtemp(prefix='release-',dir=BASE))
    deps=release/'deps'
    print('独立运行目录',release,flush=True)
    for name in FILES:
        dest=release/name
        dest.parent.mkdir(exist_ok=True)
        shutil.copy2(source_file(name),dest)
    env=dict(PATH='/usr/bin:/bin',HOME=str(Path.home()),PIP_CONFIG_FILE=os.devnull,LANG='C.UTF-8')
    run(PY,'-I','-S','-B',str(ROOT/'wheels'/PIP/'pip'),'install','--no-index','--no-cache-dir',
        '--disable-pip-version-check','--no-compile','--only-binary=:all:','--ignore-installed',
        '--find-links',str(ROOT/'wheels'),'--target',deps,'-r','requirements.txt',env=env)
    env.update(PYTHONPATH=str(deps))
    run(PY,'-B','-S',str(release/'test_web.py'),cwd=release,env=env)
    certificate(host)
    if publish:
        (BASE/'prepared').write_text(str(release))
    return release


def maintenance():
    import runpy
    return runpy.run_path(str(ROOT/'maintenance.py'))


def stopped():
    state=sp.check_output(['systemctl','--user','show',NAME,'--property=ActiveState','--value'],text=True).strip()
    require(state in ('inactive','failed'),'请先停止诊断中心')


def upgrade(host,port):
    ops=maintenance()
    require(UNIT.exists() and (BASE/'inventory.db').exists(),'升级需要已安装的服务')
    require(('BMC_HOST='+host+'"') in UNIT.read_text() and ('BMC_PORT='+str(port)+'"') in UNIT.read_text(),
            '升级必须沿用原地址和端口')
    ops['idle'](BASE)
    release=prepare(host,False)
    backup=BASE.parent/'bmc-backups'/datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    print('升级备份目录',backup,flush=True)
    run('systemctl','--user','stop',NAME)
    try:
        stopped()
        ops['snapshot'](BASE,backup)
        ops['verify_backup'](backup)
        shutil.copyfile(UNIT,backup/'service.unit')
        # Rehearse the same schema migration against a private database copy.
        trial=backup/'migration-check'
        trial.mkdir(mode=0o700)
        for name in ['inventory.db','devices.key','platform.json','core-analysis.json','gcc-inventory.json']:
            src=backup/'data'/name
            if src.exists():
                shutil.copyfile(src,trial/name)
        run(PY,'-BS','-c','import server,site_config; site_config.load(server.HOME)',
            cwd=release,env=dict(HOME=str(Path.home()),PATH='/usr/bin:/bin',LANG='C.UTF-8',
                                 BMC_DATA=str(trial),PYTHONPATH=str(release/'deps')))
        before=ops['counts'](backup/'data')
        after=ops['counts'](trial)
        require(all(after.get(k,-1)>=n for k,n in before.items()),'迁移预演记录数减少')
        print('迁移预演通过',len(before),'张表',flush=True)
        install(host,port,release)
    finally:
        if sp.run(['systemctl','--user','is-active','--quiet',NAME]).returncode:
            run('systemctl','--user','start',NAME)


def install(host,port,release=None):
    import ssl
    import http.client
    require(not any(c in str(Path.home())+PY for c in '%"$\\\n\r'),'用户目录或解释器路径包含不支持的字符')
    with socket.socket() as sock:
        # Match Tornado on Linux: allow TIME_WAIT, never share a live listener.
        sock.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        try:
            sock.bind((host,port))
        except OSError:
            active=sp.run(['systemctl','--user','is-active','--quiet',NAME]).returncode==0
            require(active and UNIT.exists() and ('BMC_HOST='+host+'"') in UNIT.read_text() and
                    ('BMC_PORT='+str(port)+'"') in UNIT.read_text(),'端口已占用，请指定其他端口')
    release=release or prepare(host,False)
    UNIT.parent.mkdir(parents=True, exist_ok=True)
    previous=UNIT.read_bytes() if UNIT.exists() else None
    if previous:
        with tempfile.NamedTemporaryFile(prefix='previous-',dir=release,delete=False) as old:
            old.write(previous)
    UNIT.write_text(f"""[Unit]
Description=BMC Diagnostics
After=network-online.target
StartLimitIntervalSec=0
[Service]
WorkingDirectory={release}
Environment="PYTHONPATH={release}/deps" "BMC_HOST={host}" "BMC_PORT={port}" "BMC_DATA={BASE}"
ExecStart="{PY}" -B -S "{release}/server.py"
Restart=on-failure
RestartSec=8
UMask=0077
NoNewPrivileges=yes
[Install]
WantedBy=default.target
""")
    try:
        run('systemctl','--user','daemon-reload')
        run('systemctl','--user','enable',NAME)
        run('systemctl','--user','restart',NAME)
        ctx=ssl.create_default_context(cafile=str(BASE/'server.crt'))
        for _ in range(30):
            conn=http.client.HTTPSConnection(host,port,context=ctx,timeout=2)
            try:
                conn.request('GET','/api/state')
                res=conn.getresponse()
                if res.status==200 and 'devices' in json.loads(res.read()):
                    (BASE/'prepared').write_text(str(release))
                    print('部署成功 https://%s:%s'%(host,port))
                    return
            except (OSError,http.client.HTTPException):
                time.sleep(.5)
            finally:
                conn.close()
        raise RuntimeError('HTTPS 健康检查失败')
    except Exception:
        if previous:
            UNIT.write_bytes(previous)
            run('systemctl','--user','daemon-reload')
            run('systemctl','--user','restart',NAME)
        else:
            sp.run(['systemctl','--user','disable','--now',NAME])
        raise


if __name__=='__main__':
    action=sys.argv[1]
    if action=='pack':
        pack()
    elif action=='verify':
        verify()
    elif action in ('backup','restore','verify-backup'):
        verify()
        require(len(sys.argv)==3 or (action=='restore' and len(sys.argv)==4),'请指定备份目录')
        ops=maintenance()
        folder=Path(sys.argv[2]).absolute()
        if action=='backup':
            stopped()
            ops['snapshot'](BASE,folder)
        elif action=='restore':
            target=Path(sys.argv[3]).absolute() if len(sys.argv)==4 else BASE
            if target.resolve()==BASE.resolve():
                stopped()
                require(ops['verify_backup'](folder)['base']==str(BASE.resolve()),'在线数据目录须沿用原绝对路径')
            ops['restore'](folder,target)
        info=ops['verify_backup'](folder)
        print(action,'完成，文件数',len(info['files']),'数据表',len(info['counts']))
    elif action in ('check','prepare','install','upgrade'):
        check(action!='prepare')
        if action=='prepare':
            require(not (BASE/'server.key').exists(),'prepare 仅用于隔离测试，请使用空 HOME')
            prepare('127.0.0.1')
        elif action in ('install','upgrade'):
            port=int(sys.argv[3]) if len(sys.argv)>3 else 8866
            (upgrade if action=='upgrade' else install)(address(sys.argv[2] if len(sys.argv)>2 else '',port),port)
    else:
        sys.exit('dashboard install [IP] [PORT] | upgrade IP PORT | backup DIR | verify-backup DIR | restore DIR [NEW] | check | verify | start | stop | restart | status | logs | pack')
