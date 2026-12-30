"""Administrator-owned settings. Web requests cannot select host programs or SDK roots."""
import ipaddress
import json
import os
from pathlib import Path
import re

PRIVATE=tuple(map(ipaddress.ip_network,('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')))
DATA=Path(os.environ.get('BMC_DATA',Path.home()/'.local/share/bmc-dashboard'))


def remote_path(value):
    return (isinstance(value,str) and re.fullmatch(r'/[A-Za-z0-9_./-]{1,179}',value)
            and str(Path(value))==value and not value.startswith('//') and '..' not in Path(value).parts
            and value.split('/')[1] not in ('proc','sys','dev','etc','root','home','run'))


def absolute(value):
    if (not isinstance(value,str) or not Path(value).is_absolute() or '\0' in value
            or '..' in Path(value).parts or Path(value).resolve()==Path('/')):
        raise ValueError('请配置非根目录的 Linux 绝对路径')
    return Path(value)


def load(home):
    file=home/'platform.json'
    cfg=json.loads(file.read_text()) if file.is_file() else {}
    defaults=dict(core_roots=['/tmp','/var/tmp','/var/crash','/var/core','/mnt/core','/conf/core'],
                  default_core=None,mapped_files=[],networks=list(map(str,PRIVATE)),
                  mleak_ports=[*range(18080,18100),8080],critical_processes=['compmanager','IPMIMain','MCTPMain'],
                  project_roots=[],sdk_roots=[str(home/'toolchains'),'/opt/bmc-sdk'],
                  mleak_source=str(home/'mleak'),user_hz=100,ssh_user='root')
    if not isinstance(cfg,dict) or set(cfg)-set(defaults):
        raise ValueError('platform.json 存在未知配置项')
    defaults.update(cfg)
    c=defaults
    for key,values in c.items():
        if key in ('mleak_source','default_core','user_hz','ssh_user'):
            continue
        if not isinstance(values,list) or len(values)>128 or (not values and key not in ('project_roots','sdk_roots','mapped_files','critical_processes')):
            raise ValueError('platform.json 列表无效 '+key)
    for name in c['core_roots']+c['mapped_files']:
        if not remote_path(name):
            raise ValueError('不支持的设备路径')
    if c['default_core'] is None:
        c['default_core']=c['core_roots'][0]
    default=c['default_core']
    if not remote_path(default) or not any(default==root or default.startswith(root+'/') for root in c['core_roots']):
        raise ValueError('默认采集目录必须位于允许范围内')
    for value in c['networks']:
        net=ipaddress.IPv4Network(value)
        if not any(net.subnet_of(base) for base in PRIVATE):
            raise ValueError('设备网段必须位于内网范围')
    if any(type(p)!=int or not 1024<=p<=65535 for p in c['mleak_ports']):
        raise ValueError('mleak 服务端口无效')
    if any(not isinstance(n,str) or not re.fullmatch(r'[\w.+-]{1,15}',n) for n in c['critical_processes']):
        raise ValueError('请检查关键进程名称')
    if not isinstance(c['ssh_user'],str) or not re.fullmatch(r'[a-zA-Z_][a-zA-Z0-9_.-]{0,31}',c['ssh_user']):
        raise ValueError('默认 SSH 用户名无效')
    if type(c['user_hz'])!=int or not 1<=c['user_hz']<=100000:
        raise ValueError('user_hz 无效')
    for value in [*c['project_roots'],*c['sdk_roots'],c['mleak_source']]:
        absolute(value)
    return c


SITE=load(DATA)


def check_device(address):
    ip=ipaddress.IPv4Address(address)
    if not any(ip in ipaddress.IPv4Network(n) for n in SITE['networks']):
        raise ValueError('设备地址不在已配置的内网网段')
    return str(ip)
