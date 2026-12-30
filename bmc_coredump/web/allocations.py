"""Bounded, on-demand mleak allocation snapshots. Never polled by the scheduler."""
import asyncio
import hashlib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

from tornado import web

import memory

cooldowns = {}


def validate(raw):
    if not isinstance(raw,dict) or not isinstance(raw.get('blocks'),list):
        raise ValueError('请选择 mleak 的 blocks JSON 快照')
    rows = raw['blocks']
    total = memory.number(raw.get('total'))
    if (len(rows)>MAX_ROWS or memory.number(raw.get('shown'))!=len(rows) or total<len(rows)
            or raw.get('truncated') not in (0,1) or bool(raw['truncated'])!=(total>len(rows))):
        raise ValueError('请核对快照总量、显示条数及截断标志')
    cleaned = []
    for row in rows:
        if not isinstance(row,dict):
            raise ValueError('请检查分配记录')
        item = {'size':memory.number(row.get('size'))}
        for key in ('ptr','caller','last_realloc_caller'):
            addr = row.get(key,None if key=='ptr' else '0x0')
            if not isinstance(addr,str) or not re.fullmatch(r'0x[0-9a-fA-F]{1,16}',addr):
                raise ValueError('请检查快照地址')
            item[key]=addr
        for key in ('func','module','thread','last_realloc_func','last_realloc_module','last_realloc_thread'):
            value = row.get(key,'')
            if not isinstance(value,str) or len(value)>512:
                raise ValueError('请检查函数、模块或线程字段')
            value.encode('utf-8')
            item[key]=value
        for key in ('time','tid','realloc_count','last_realloc_time','last_realloc_tid'):
            item[key]=memory.number(row.get(key,0))
        cleaned.append(item)
    if len({int(x["ptr"],16) for x in cleaned})!=len(rows):
        raise ValueError("请检查重复地址")
    memory.number(sum(x['size'] for x in cleaned))
    return dict(total=total,shown=len(rows),truncated=total>len(rows),blocks=cleaned)


MAX_BYTES = 48 * 1024**2
MAX_ROWS = 65536
worker = ThreadPoolExecutor(max_workers=1)


async def background(fn, *args):
    return await asyncio.get_running_loop().run_in_executor(worker, fn, *args)


def check_capability(stats):
    if not stats.get('full_limit') or not stats.get('session_ms'):
        raise ValueError('请升级设备端 mleak，旧版只支持轻量快照')
    if memory.number(stats['live_blocks']) > min(MAX_ROWS, memory.number(stats['full_limit'])):
        raise ValueError('请稍后重试，块数超出完整采集上限，已停止')


def checked(raw, full):
    if full and isinstance(raw,dict) and raw.get('error'):
        reason = {'cpu':'CPU 繁忙或无法测量','memory':'可用内存不足',
                  'cooldown':'处于冷却期','budget':'采集超时、锁忙或块数超限'}
        raise ValueError('设备已停止采集，'+reason.get(raw['error'],'安全检查未通过'))
    snap = validate(raw)
    if full and snap['truncated']:
        raise ValueError('设备返回不完整，未保存')
    return snap


def label(row, mode, last=False):
    prefix = 'last_realloc_' if last and row['realloc_count'] else ''
    if mode=='thread':
        return (row[prefix+'thread'] or '未记录',row[prefix+'tid'])
    module = row[prefix+'module'] or '未记录'
    if mode=='module':
        return (module,)
    func = row[prefix+'func'] or '未知函数'
    if mode=='rank':
        return (re.sub(r'\+0x[0-9a-fA-F]+$','',func),module)
    return (func,module,row[prefix+'caller'])


def metadata(db):
    return [dict(r,stats=json.loads(r['stats']) or {}) for r in db.execute(
        'SELECT id,name,stamp,stats FROM allocation_snapshots WHERE id NOT IN (SELECT id FROM allocation_trash) ORDER BY stamp DESC,id DESC')]


def identity(meta):
    return tuple(meta['stats'].get(k) for k in ('source','proc','pid','session_ms'))


@lru_cache(maxsize=2)
def snapshot(home, database, key):
    with database() as db:
        row=db.execute('SELECT body FROM allocation_snapshots WHERE id=?',(key,)).fetchone()
    return validate(json.loads(row[0]))


@lru_cache(maxsize=3)
def summary(home, database, key):
    snap=snapshot(home,database,key).copy()
    sizes={}
    for block in snap.pop('blocks'):
        site=label(block,'rank')
        sizes[site]=sizes.get(site,0)+block['size']
    return dict(snap,size=sum(sizes.values())),sizes


def analyze(data,home,database):
    with database() as db:
        files=metadata(db)
    by_id={f['id']:f for f in files}
    current=by_id.get(memory.number(data['id']))
    base_id=memory.number(data.get('baseline',0))
    base=by_id.get(base_id)
    if not current or (base_id and (not base or base==current)):
        raise ValueError('请选择有效且不同的快照')
    # Never infer a continuous run from a reused PID on a legacy device.
    key=identity(current)
    if base and base['stats'] and current['stats'] and (identity(base)[:3]!=key[:3] or
            (identity(base)[3] and key[3] and identity(base)[3]!=key[3])):
        raise ValueError('设备、进程或会话不同，无法比较')
    series=[f for f in files[files.index(current):] if identity(f)==key][:3] if all(key) else [current]
    info=[summary(home,database,f['id']) for f in reversed(series)][::-1]
    previous=series[1]['id'] if len(series)>1 else 0
    target=info[0][0]
    growth=None
    if previous:
        growth=dict(blocks=target['total']-info[1][0]['total'],
                    size=current['stats']['live_bytes']-series[1]['stats']['live_bytes'])
    ranking=[]
    if not all(key):
        reason='缺少会话标识，已停用自动对比与排名。可手动选择基线。'
    elif any(x[0]['truncated'] for x in info):
        reason='近期快照有截断，暂停排名。请连续保存三份完整快照。'
    elif any(f['stats'].get('untracked')!=0 for f in series):
        reason='跟踪有遗漏或状态未知，暂停排名。'
    elif len(series)<3:
        reason='同一进程会话还需 %d 份完整快照。'%(3-len(series))
    else:
        latest,prev,first=[i[1] for i in info]
        for site,n in latest.items():
            a,b=first.get(site,0),prev.get(site,0)
            if n>b>a and site[0] not in ('未知函数','??','?'):
                ranking.append(dict(label=site,delta=n-a,periods=2,values=[a,b,n]))
        ranking=sorted(ranking,key=lambda x:-x['delta'])[:5]
        reason='最近三份快照没有连续增长的已知函数。' if not ranking else ''
    mode=data.get('mode','func')
    last=data.get('last') is True
    focus=data.get('focus')
    query=str(data.get('query','')).strip().lower()
    groups={}
    details=[]
    if mode not in ('func','module','thread','detail'):
        raise ValueError('请选择归因方式')
    for side,f in enumerate((base,current)):
        if not f:
            continue
        for row in snapshot(home,database,f['id'])['blocks']:
            if focus and list(label(row,focus['mode'],last))!=focus['label']:
                continue
            if query and query not in ' '.join(map(str,row.values())).lower():
                continue
            if mode=='detail':
                details.append((side,row))
            else:
                site=label(row,mode,last)
                if site not in groups:
                    groups[site]=dict(label=site,count=[0,0],bytes=[0,0])
                g=groups[site]
                g['count'][side]+=1
                g['bytes'][side]+=row['size']
    sort=data.get('sort')
    if mode=='detail':
        def score(pair):
            r=pair[1]
            if sort in ('addr','addrDesc'):
                return int(r['ptr'],16)
            return r[{'time':'time','realloc':'realloc_count'}.get(sort,'size')]
        rows=sorted(details,key=score,reverse=sort not in ('small','addr'))
    else:
        for g in groups.values():
            g.update(delta=g['bytes'][1]-g['bytes'][0],change=g['count'][1]-g['count'][0])
        def score(g):
            return {'delta':g['delta'],'drop':-g['delta'],'change':g['change'],
                    'count':g['count'][1]}.get(sort,g['bytes'][1])
        rows=sorted(groups.values(),key=score,reverse=True)
    page=min(memory.number(data.get('page',0)),max(0,(len(rows)-1)//25))
    visible=rows[page*25:page*25+25]
    if mode=='detail':
        visible=[dict(r,side=('基线','当前')[side]) for side,r in visible]
    difference=None
    if base and current['stats'] and base['stats']:
        difference=current['stats']['live_bytes']-base['stats']['live_bytes']
    return dict(rows=visible,count=len(rows),page=page,target=target,difference=difference,
                base=summary(home,database,base_id)[0] if base else None,previous=previous,
                growth=growth,ranking=ranking,reason=reason,series=[f['id'] for f in reversed(series)])


def handlers(Base,home,database):
    @web.stream_request_body
    class Import(Base):
        def prepare(self):
            super().prepare()
            self.request.connection.set_max_body_size(MAX_BYTES)
            self.buf=bytearray()

        def data_received(self,chunk):
            if len(self.buf)+len(chunk)>MAX_BYTES:
                raise web.HTTPError(413)
            self.buf.extend(chunk)

        async def post(self):
            try:
                data=dict(op='import',name=self.get_argument('name')[:128],text=self.buf.decode())
                self.finish(await handle(data,home,database))
            except (ValueError,TypeError,RecursionError):
                self.set_status(400)
                self.finish(dict(error='请检查 blocks JSON 格式、地址唯一性和块数上限'))
    return [(r'/allocation-import',Import)]


async def capture(data,home,database):
    address = memory.endpoint(data,home,database)
    pid = memory.number(data.get('pid'))
    start = time.monotonic()
    if memory.busy:
        raise ValueError('请稍后再试，正在读取其他服务')
    if start < cooldowns.get(address,0):
        raise ValueError('请等待 60 秒后再采集同一服务')
    if not memory.collector.GATE.acquire(False):
        raise ValueError('设备采集通道忙，请稍后重试')
    cooldowns.update({address:start+60})
    memory.busy=True
    try:
        before=await memory.read(address,'stats')
        if before['pid']!=pid:
            raise ValueError
        full=data.get('full') is True
        if full:
            check_capability(before)
            if 'session_ms' in data and (data['session_ms']!=before['session_ms'] or before.get('untracked')!=0):
                raise ValueError('设备会话变化或存在未跟踪分配')
        raw=await memory.read(address,'blocks-full' if full else 'blocks')
        after=await memory.read(address,'stats')
        if (after['pid']!=pid or not isinstance(after['proc'],str)
                or before['proc']!=after['proc'] or before.get('session_ms')!=after.get('session_ms')):
            raise ValueError
        stats=dict(proc=after['proc'][:100],pid=pid,source=address,
                   live_bytes=memory.number(after['live_bytes']),vm_rss_kb=memory.number(after['vm_rss_kb']))
        stats.update(session_ms=memory.number(after.get('session_ms',0)),untracked=memory.number(after.get('untracked',1)))
        return await background(checked,raw,full),stats
    except ValueError as exc:
        if str(exc).startswith(('请','设备')):
            raise
        raise ValueError('请确认 mleak 响应与 PID，未保存') from exc
    except Exception as exc:
        raise ValueError('请确认 mleak 响应及 PID，读取失败或进程发生变化，未保存') from exc
    finally:
        memory.busy=False
        memory.collector.GATE.release()


async def handle(data,home,database):
    op=data.get('op')
    if op=='capture':
        raw,stats=await capture(data,home,database)
        return await background(store,data,home,database,raw,stats)
    if op=='analysis':
        return await background(analyze,data,home,database)
    return await background(store,data,home,database)


def store(data,home,database,raw=None,stats=None):
    op=data.get('op')
    if op=='capture':
        name='%s · %s · PID %s'%(stats['source'],stats['proc'],stats['pid'])
        text=json.dumps(raw,ensure_ascii=False)
    elif op=='import':
        name=data['name']
        text=data['text']
        if not isinstance(name,str) or not isinstance(text,str) or len(text.encode())>MAX_BYTES:
            raise ValueError('请选择 48 MiB 以内的明细快照')
        try:
            validate(json.loads(text))
        except RecursionError:
            raise ValueError('请检查 JSON 层级')
        stats=None
    with database() as db:
        db.execute('''CREATE TABLE IF NOT EXISTS allocation_snapshots(
            id INTEGER PRIMARY KEY, digest TEXT UNIQUE, name TEXT, stamp INTEGER,
            body TEXT, stats TEXT)''')
        db.execute('CREATE TABLE IF NOT EXISTS allocation_trash(id INTEGER PRIMARY KEY, removed INTEGER)')
        if op=='list':
            return dict(files=metadata(db))
        if op=='open':
            row=db.execute('SELECT * FROM allocation_snapshots WHERE id=? AND id NOT IN (SELECT id FROM allocation_trash)',
                           (memory.number(data['id']),)).fetchone()
            if not row:
                raise ValueError('请选择已保存的快照')
            return dict(validate(json.loads(row['body'])),stats=json.loads(row['stats']),
                        name=row['name'],id=row['id'],stamp=row['stamp'])
        if op not in ('import','capture'):
            raise ValueError('请选择明细操作')
        digest=hashlib.sha256(text.encode()).hexdigest() if op=='import' else None
        cursor=db.execute('INSERT OR IGNORE INTO allocation_snapshots(digest,name,stamp,body,stats) VALUES(?,?,?,?,?)',
                          (digest,name[:128],int(time.time()),text,json.dumps(stats)))
        if cursor.rowcount:
            return dict(id=cursor.lastrowid)
        duplicate=db.execute('SELECT id FROM allocation_snapshots WHERE digest=?',(digest,)).fetchone()[0]
        if db.execute('SELECT 1 FROM allocation_trash WHERE id=?',(duplicate,)).fetchone():
            raise ValueError('请在历史快照的回收站中恢复此文件')
        return dict(id=duplicate)
