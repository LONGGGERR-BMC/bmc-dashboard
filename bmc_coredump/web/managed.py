"""Admin-registered native service profiles only. No browser-defined commands."""
import hmac
import re
import time
import collector

ERRORS = {
    'absent': '设备未安装受控服务接口，当前仅支持只读监控',
    'unregistered': '设备未登记此服务，平台的进程配置不授予控制权限',
    'busy': '设备正在处理服务操作，请稍后核验',
    'stale': '进程实例已变化，请刷新进程列表',
    'conflict': '服务模式已变化，未执行重启',
    'unknown': '无法确认服务状态或唯一实例，未执行重启',
    'uncertain': '重启结果未确认，请核对业务状态，勿重复操作',
}


def operator_key(home):
    path = home/'service.key'
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
            return ''
        value = path.read_text('ascii').strip()
        return value if re.fullmatch('[A-Za-z0-9_-]{32,128}', value) else ''
    except (OSError, UnicodeError):
        return ''


def handle(manager, data):
    op = data.get('op')
    write = op != 'status'
    fields = {'device','ip','pid','start','name','op'}
    if write:
        fields.add('key')
    if set(data) != fields or op not in ('enable','restart','restore','status'):
        raise ValueError('无效服务请求')
    name, uid, pid, start = (data[k] for k in ('name','device','pid','start'))
    if (not isinstance(name,str) or not re.fullmatch('[A-Za-z0-9_][A-Za-z0-9_.-]{0,62}',name)
            or any(type(v)!=int or not 0<v<2**63 for v in (uid,pid,start)) or pid<=1):
        raise ValueError('请重新选择业务进程')
    key = operator_key(manager.home)
    if write and (not key or not isinstance(data['key'],str) or not data['key'].isascii()
                  or not hmac.compare_digest(key,data['key'])):
        raise ValueError('管理密钥未配置或不正确，未执行操作')
    if not collector.GATE.acquire(False):
        raise ValueError('采集通道忙，请稍后再试')
    try:
        device = manager.device(uid)
        if device['ip'] != data['ip']:
            raise ValueError('设备地址已变化')
        with manager.database() as db:
            collector.check_protection(db, device['ip'])
        remote = manager.remote_factory(manager.home,device,manager.secret(uid))
        command = ('run_manager() { '
                   'if [ "$("$1" --protocol)" = 2 ]; then '
                   f'BMC_SERVICE={name} "$1" {op} {pid} {start}; '
                   f'else "$1" {name} {op} {pid} {start}; fi; }}\n'
                   'if [ -x /usr/sbin/bmc-service-manager ]; then '
                   'run_manager /usr/sbin/bmc-service-manager; '
                   'elif [ -x /var/bmc-services/manager ]; then '
                   'run_manager /var/bmc-services/manager; '
                   'else echo absent; fi\n')
        if write:
            with manager.database() as db:
                db.execute('''CREATE TABLE IF NOT EXISTS service_audit(
                    id INTEGER PRIMARY KEY, stamp INTEGER, device INTEGER, ip TEXT,
                    name TEXT, pid INTEGER, action TEXT, result TEXT)''')
                audit = db.execute('INSERT INTO service_audit VALUES(NULL,?,?,?,?,?,?,?)',
                    (int(time.time()),uid,device['ip'],name,pid,op,'unknown')).lastrowid
        try:
            line = remote.run(command,timeout=45 if write else 8,limit=256).strip()
        except (OSError,ValueError):
            raise ValueError(ERRORS['uncertain'] if write else '设备接口读取失败') from None
        if line in ERRORS:
            raise ValueError(ERRORS[line])
        match = re.fullmatch(r'(normal|mleak) ([0-9]{1,7}) ([0-9]{1,20}) ([0-9]{1,5})',line)
        if not match:
            raise ValueError('设备状态返回异常，请核验后再操作')
        mode = match[1]
        new, tick, port = map(int,match.groups()[1:])
        if (new<=1 or not tick or port>65535 or (mode=='normal') != (port==0)
                or ((new,tick)==(pid,start)) == write
                or (op=='enable' and mode!='mleak') or (op=='restore' and mode!='normal')):
            raise ValueError('设备返回的模式或实例不符，请核验后再操作')
        if write:
            with manager.database() as db:
                db.execute('UPDATE service_audit SET result=? WHERE id=?',(line,audit))
        return dict(mode=mode,pid=new,start=tick,port=port,ready=bool(key))
    finally:
        collector.GATE.release()


async def dispatch(manager, data):
    import asyncio
    import memory
    import time
    if data.get('op') in ('autoenable','autorestore'):
        import registration
        try:
            return await asyncio.get_running_loop().run_in_executor(None,registration.automatic,manager,data)
        except collector.Deferred as exc:
            raise ValueError('设备保护中，请稍后再试') from exc
    if data.get('op')=='register':
        import registration
        return await asyncio.get_running_loop().run_in_executor(None,registration.register,manager,data)
    try:
        result = await asyncio.get_running_loop().run_in_executor(None,handle,manager,data)
    except collector.Deferred as exc:
        raise ValueError('设备保护中，请稍后再试') from exc
    result['verified'] = False
    if result['port']:
        try:
            address = memory.endpoint(dict(device=data['device'],port=result['port']),
                                      manager.home,manager.database)
            if address == '%s:%d' % (data['ip'],result['port']):
                report = await memory.live(address,stats_only=True)
                stats = report['stats']
                result['verified'] = (stats['proc']==data['name'] and stats['pid']==result['pid']
                                      and 0<=time.time()-report['checked']<=15)
        except (ValueError,KeyError,collector.Deferred):
            pass
    return result
