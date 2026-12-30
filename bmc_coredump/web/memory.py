"""Read existing mleak endpoints and retain imported histories on the server."""
import hashlib
import collector
from site_config import SITE,check_device
import ipaddress
import json
import time

from tornado.httpclient import HTTPClientError
from tornado.simple_httpclient import SimpleAsyncHTTPClient, HTTPTimeoutError


def number(value):
    if type(value) is not int or not 0 <= value <= 2**53-1:
        raise ValueError('请检查 mleak 样本数值')
    return value


def history(data):
    if not isinstance(data, dict):
        raise ValueError('请提供 mleak 历史 JSON')
    disk = 'recent' in data or 'long' in data
    if disk and data.get('version') != 1:
        raise ValueError('请使用 mleak v1 历史文件')
    result = {'rate': None}
    for key in ('recent', 'long'):
        if disk:
            rows = data.get(key, [])
        else:
            prefix = '' if key == 'recent' and 'recent_times' not in data else key+'_'
            cols = [data.get(prefix+k, []) for k in ('times','leak','rss')]
            if not all(isinstance(c, list) for c in cols) or len(set(map(len,cols))) != 1:
                raise ValueError('请检查 mleak 时间与数据长度')
            rows = list(map(list,zip(*cols)))
        if not isinstance(rows,list) or len(rows)>10000:
            raise ValueError('请检查 mleak 样本数量')
        for row in rows:
            if not isinstance(row,list) or len(row)!=3 or number(row[0])>253402300799:
                raise ValueError('请检查 mleak 采样格式')
            number(row[1])
            number(row[2])
        result[key] = rows
    if not disk and 'recent_times' not in data and 'times' not in data and 'long_times' not in data:
        raise ValueError('请提供 mleak 历史数据')
    # History persisted by mleak has no process boundary.
    if not disk:
        count = min(7, number(data.get('session_count',0)))
        points = result['recent'][-count:] if count else []
        if len(points)>=2 and all(a[0]<b[0] for a,b in zip(points,points[1:])):
            result['rate'] = (points[-1][1]-points[0][1])*60/(points[-1][0]-points[0][0])
    return result


def sources(home):
    path = home/'mleak.json'
    if not path.is_file():
        return {}
    try:
        items = json.loads(path.read_text())
        for name,address in items.items():
            host,port = address.split(':')
            ip = ipaddress.IPv4Address(host)
            if not name or not (ip.is_private or ip.is_loopback) or not 1<=int(port)<=65535:
                raise ValueError
            if not ip.is_loopback:
                check_device(host)
            items[name] = '%s:%d' % (ip,int(port))
        return items
    except (AttributeError,TypeError,ValueError,OSError):
        raise ValueError('请检查服务器 mleak.json 配置')


async def read(address, path):
    large = path=='blocks-full'
    client = SimpleAsyncHTTPClient(force_instance=True, max_body_size=48*1024**2 if large else 1024**2)
    try:
        r = await client.fetch('http://'+address+'/api/'+path, follow_redirects=False,
                               connect_timeout=2, request_timeout=65 if large else 4, decompress_response=False)
        if large:
            import asyncio
            return await asyncio.get_running_loop().run_in_executor(None,json.loads,r.body)
        return json.loads(r.body)
    finally:
        client.close()


cache = {}
busy = False


async def live(address, stats_only=False):
    global busy
    now = time.monotonic()
    old = cache.get(address,{})
    reuse_stats = old.get('stats_only') and now < old['due'] and not stats_only
    if now < old.get('due',0) and not reuse_stats:
        if 'error' in old:
            raise ValueError(old['error'])
        return old['result']
    if busy:
        raise ValueError('请稍后重试，已有读取任务')
    if address not in cache and len(cache)>=32:
        expired = [k for k,v in cache.items() if v['due']<=now]
        if not expired:
            raise ValueError('请稍后重试，已有多个服务正在读取')
        cache.pop(expired[0])
    if not collector.GATE.acquire(False):
        raise ValueError('设备采集通道忙，请稍后重试')
    busy = True
    stage = 'stats'
    try:
        # A full view may follow a one-shot check. Reuse its statistics, but
        # fetch history only for that full view and retain the original timestamp.
        stats = old['result']['stats'] if reuse_stats else await read(address,'stats')
        if not isinstance(stats['proc'],str):
            raise ValueError
        extra = {k:number(stats[k]) for k in ('session_ms','full_limit') if k in stats}
        stats = dict(proc=stats['proc'][:100], **extra, **{k:number(stats[k]) for k in
                     ('pid','live_bytes','live_blocks','vm_rss_kb','vm_size_kb','untracked')})
        if stats_only:
            if not stats['proc'] or not stats['pid']:
                raise ValueError
            result = dict(stats=stats, checked=int(time.time()))
            cache[address] = dict(result=result, due=now+15, stats_only=True)
            return result
        result = old.get('result',{})
        if now>=old.get('next_history',0) or any(result.get('stats',{}).get(k)!=stats.get(k)
                                                   for k in ('pid','proc','session_ms')):
            stage = 'history'
            result = history(await read(address,'history'))
            result['sampled'] = int(time.time())
            old['next_history'] = now+60
        result.update(stats=stats, checked=old['result']['checked'] if reuse_stats else int(time.time()))
        cache[address] = dict(result=result,due=old['due'] if reuse_stats else now+15,next_history=old['next_history'])
        return result
    except Exception as exc:
        if isinstance(exc,ConnectionRefusedError):
            reason = '目标拒绝连接，请核实服务是否已启动、监听地址和端口'
        elif isinstance(exc,(HTTPTimeoutError,TimeoutError)):
            reason = '连接或读取超时，请检查网络和设备负载'
        elif isinstance(exc,HTTPClientError) and exc.code!=599:
            reason = 'HTTP %d，请确认这是 mleak 接口' % exc.code
        elif isinstance(exc,(ValueError,KeyError,TypeError,IndexError,RecursionError)):
            reason = '响应格式不符合 mleak 要求，请核对服务版本'
        else:
            reason = '未能读取响应，请检查服务与网络'
        msg = '设备 %s/api/%s · %s。失败后 60 秒内不重复访问设备。' % (address,stage,reason)
        cache[address] = dict(error=msg,due=now+60)
        raise ValueError(msg) from exc
    finally:
        busy = False
        collector.GATE.release()


def parse_history(text):
    try:
        return history(json.loads(text))
    except json.JSONDecodeError:
        pass
    samples = []
    identity = None
    for line in text.splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if not isinstance(row,dict) or not isinstance(row.get('proc'),str) or 'epoch' not in row:
            raise ValueError('请选择包含 epoch、进程和内存统计的 JSONL')
        key = (row['proc'],number(row['pid']))
        if identity and key!=identity:
            raise ValueError('请分开导入不同进程的统计数据')
        identity = key
        t = row['epoch']
        if type(t) not in (int,float) or not 0<t<253402300799 or (samples and t<=samples[-1][0]):
            raise ValueError('请检查 epoch 是否递增')
        samples.append([t,number(row['live_bytes']),number(row['vm_rss_kb'])])
    if not samples or len(samples)>10000:
        raise ValueError('请检查 JSONL 行数')
    return dict(recent=samples,long=[],rate=None,proc=identity[0],pid=identity[1])


def endpoint(data,home,database):
    if 'source' in data:
        address = sources(home).get(data['source'])
    else:
        with database() as db:
            row = db.execute('SELECT ip FROM devices WHERE id=?',(number(data['device']),)).fetchone()
        if row:
            check_device(row[0])
        port = number(data['port'])
        address = row and port in SITE['mleak_ports'] and '%s:%d'%(row[0],port)
    if not address:
        raise ValueError('请选择已登记设备与 mleak 端口')
    with database() as db:
        try:
            collector.check_protection(db,address.split(':')[0])
        except collector.Deferred as exc:
            raise ValueError('设备保护中 · '+str(exc)) from None
    return address


async def handle(data, home, database):
    op = data.get('op')
    if op == 'check':
        if (set(data) != {'op','device','ip','port','proc','pid'} or
                not isinstance(data['proc'],str) or not 0<len(data['proc'])<=100 or
                number(data['pid'])<=1):
            raise ValueError('请选择快照中的业务进程')
        address=endpoint(data,home,database)
        if address.split(':')[0] != data['ip']:
            raise ValueError('设备地址已变更，请刷新')
        cached=time.monotonic()<cache.get(address,{}).get('due',0)
        result=await live(address,stats_only=True)
        stats=result['stats']
        matched=stats['proc']==data['proc'] and stats['pid']==data['pid']
        reply=dict(matched=matched,proc=stats['proc'],pid=stats['pid'],
                   checked=result['checked'],cached=cached,address=address)
        if matched:
            reply['stats']=stats
        return reply
    if op == 'live':
        address=endpoint(data,home,database)
        return dict(await live(address),address=address)
    with database() as db:
        db.execute('''CREATE TABLE IF NOT EXISTS mleak_history(
            id INTEGER PRIMARY KEY, digest TEXT UNIQUE, name TEXT, stamp INTEGER, body TEXT)''')
        if op=='list':
            return dict(sources=list(sources(home)),files=[dict(r) for r in db.execute(
                'SELECT id,name,stamp FROM mleak_history ORDER BY id DESC')])
        if op=='import':
            text = data['text']
            if not isinstance(text,str) or len(text.encode())>1024*1024:
                raise ValueError('请选择 1 MiB 以内的 JSON 文件')
            try:
                report = parse_history(text)
            except RecursionError:
                raise ValueError('请检查 JSON 格式')
            if not report['recent'] and not report['long']:
                raise ValueError('请导入有采样记录的历史文件')
            digest = hashlib.sha256(text.encode()).hexdigest()
            db.execute('INSERT OR IGNORE INTO mleak_history(digest,name,stamp,body) VALUES(?,?,?,?)',
                       (digest,str(data['name'])[:120],int(time.time()),text))
            return dict(id=db.execute('SELECT id FROM mleak_history WHERE digest=?',(digest,)).fetchone()[0])
        if op=='open':
            row = db.execute('SELECT body FROM mleak_history WHERE id=?',(number(data['id']),)).fetchone()
            if row:
                return parse_history(row[0])
        raise ValueError('请选择有效的 mleak 记录')
