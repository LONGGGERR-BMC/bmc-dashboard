"""Local-only mleak notifications and snapshot exports."""
import hashlib
from html import escape
import io
import json
import secrets
import time
import zipfile

import allocations as a
import insights


# Accessed only on allocations.worker. A confirmation is valid for one exact selection.
_pending = {}


def alert(database, job, kind, detail):
    now=int(time.time())
    scope=json.dumps([job['address'],job['proc'],job['pid'],job['session'],kind])
    with database() as db:
        db.execute('CREATE TABLE IF NOT EXISTS leak_notice(scope TEXT PRIMARY KEY, stamp INTEGER)')
        inserted=db.execute('''INSERT INTO leak_notice VALUES(?,?)
            ON CONFLICT(scope) DO UPDATE SET stamp=excluded.stamp
            WHERE leak_notice.stamp<=excluded.stamp-1800''',(scope,now))
        if inserted.rowcount:
            message='mleak · %s · %s · %s PID %s · %s'%(
                kind,job['address'],job['proc'][:128],job['pid'],detail)
            db.execute("INSERT INTO alerts(stamp,message,delivery,retry) VALUES(?,?,'站内',0)",(now,message))


def report(meta,files,home,database):
    summary,sizes=a.summary(home,database,meta['id'])
    risk=insights.risk(meta,files,{},home,database)
    stats=meta['stats']
    def table(head,rows):
        return '<table><thead><tr>'+''.join('<th>'+h+'</th>' for h in head)+'</tr></thead><tbody>'+''.join(
            '<tr>'+''.join('<td>'+escape(str(v))+'</td>' for v in row)+'</tr>' for row in rows)+'</tbody></table>'
    content=['''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline'">
    <title>mleak 内存诊断报告</title><style>body{max-width:960px;margin:4% auto;font:16px/1.65 sans-serif;color:#183053}
    h2{border-top:1px solid #ccd8ea;padding-top:16px}table{width:100%;border-collapse:collapse}
    td,th{text-align:left;padding:8px;overflow-wrap:anywhere;border-bottom:1px solid #dde6f3}
    th{background:#eef4fa}tr{break-inside:avoid}h2,h3{break-after:avoid}</style><body>
    <h1>mleak 内存诊断报告</h1><h2>已确认事实</h2>''']
    content.append(table(['快照 #'+str(meta['id']),'记录值'],[
        ('来源',meta['name']),('保存时间',time.strftime('%F %T %z',time.localtime(meta['stamp']))),
        ('会话标识',stats.get('session_ms') or '未知'),('未跟踪块',stats.get('untracked','未知')),
        ('可见块 / 总块','%d / %d · %s'%(summary['shown'],summary['total'],'已截断，仅分析可见块' if summary['truncated'] else '未截断')),
        ('可见字节',summary['size']),('快照 SHA-256',meta['sha256'])]))
    content.append('<h3>可见分配前十名</h3>')
    content.append(table(['原始函数','模块','字节'],[(f,m,n) for (f,m),n in
        sorted(sizes.items(),key=lambda item:-item[1])[:10]]))
    content.append('<h2>推测原因</h2>')
    if risk['rows']:
        content.append('<p>同会话快照 %s，跨度 %s 秒。评分仅用于排序，满分 100。</p>'%(
            ' → '.join('#'+str(i) for i in risk['ids']),risk['span']))
        content.append(table(['函数','模块','评分','净增字节','连续增长次数'],
            [(*r['label'],r['score'],r['delta'],r['tail']) for r in risk['rows'][:10]]))
        content.append('<p>'+('存在持续增长线索，可能与缓存扩张或对象未及时释放有关。'
            if any(r['score'] and r['tail']>=2 for r in risk['rows']) else '当前排名未显示持续增长。')+'</p>')
    else:
        content.append('<p>暂不评分。'+escape(risk['reason'])+'</p>')
    content.append('''<p>未释放分配可能包含正常常驻对象，单凭这些记录无法确认或排除泄漏。</p>
    <h2>待验证项</h2><p>核对进程会话及采集完整性，在相同负载和业务空闲后对比至少三份完整快照。
    对持续增长函数核对匹配符号、分配调用点及对应释放路径。</p></body></html>''')
    return ''.join(content).encode()


def handle(data,home,database):
    op=data.get('op')
    if op=='list':
        active=a.store({'op':'list'},home,database)['files']
        with database() as db:
            trash=[dict(r,stats=json.loads(r['stats']) or {}) for r in db.execute(
                'SELECT id,name,stamp,stats,removed FROM allocation_snapshots JOIN allocation_trash USING(id) ORDER BY removed DESC,id DESC')]
        return dict(files=active,trash=trash)
    ids=data.get('ids')
    if (op not in ('prepare','trash','restore','raw','zip','report') or not isinstance(ids,list)
            or not 1<=len(ids)<=20 or any(type(i)!=int or not 0<i<2**63 for i in ids)
            or len(set(ids))!=len(ids) or (op in ('raw','report') and len(ids)!=1)):
        raise ValueError('请选择 1 至 20 份不同快照')
    marks=','.join('?' for i in ids)
    with database() as db:
        if op in ('trash','restore'):
            db.execute('BEGIN IMMEDIATE')
        clause='id IN ('+marks+') AND id '+('IN' if op=='restore' else 'NOT IN')+' (SELECT id FROM allocation_trash)'
        if db.execute('SELECT count(*) FROM allocation_snapshots WHERE '+clause,ids).fetchone()[0]!=len(ids):
            raise ValueError('请刷新列表，所选快照状态已变化')
        if op=='prepare':
            now=time.monotonic()
            for key,(_,expiry) in list(_pending.items()):
                if expiry<=now or len(_pending)>=128:
                    _pending.pop(key)
            token=secrets.token_urlsafe(24)
            _pending[token]=(tuple(ids),now+90)
            return dict(token=token)
        if op=='trash':
            selected,expiry=_pending.pop(str(data.get('token')), ((),0))
            if data.get('confirm')!='确认' or selected!=tuple(ids) or expiry<=time.monotonic():
                raise ValueError('请重新确认要移入回收站的快照')
            db.executemany('INSERT INTO allocation_trash VALUES(?,?)',[(i,int(time.time())) for i in ids])
            for key,(group,_) in list(_pending.items()):
                if set(group).intersection(ids):
                    _pending.pop(key)
            return dict(ok=True)
        if op=='restore':
            db.execute('DELETE FROM allocation_trash WHERE id IN ('+marks+')',ids)
            return dict(ok=True)
        if db.execute('SELECT sum(length(CAST(body AS BLOB))) FROM allocation_snapshots WHERE '+clause,ids).fetchone()[0]>64*1024**2:
            raise ValueError('请分批导出，每批原始明细最多 64 MiB')
        stream=io.BytesIO()
        manifest=[]
        with zipfile.ZipFile(stream,'w',zipfile.ZIP_DEFLATED,compresslevel=1) as out:
            for row in db.execute('SELECT * FROM allocation_snapshots WHERE '+clause,ids):
                raw=row['body'].encode()
                if op=='raw':
                    return 'snapshot-%d.json'%ids[0],raw
                meta=dict(id=row['id'],name=row['name'],stamp=row['stamp'],stats=json.loads(row['stats']) or {},
                          sha256=hashlib.sha256(raw).hexdigest())
                if op=='report':
                    files=a.metadata(db)
                    current=next(f for f in files if f['id']==ids[0])
                    current.update(sha256=meta['sha256'])
                    return 'diagnosis-%d.html'%ids[0],report(current,files,home,database)
                manifest.append(meta)
                out.writestr('%d.json'%row['id'],raw)
            out.writestr('manifest.json',json.dumps(manifest,ensure_ascii=False,indent=2))
        return 'mleak-snapshots.zip',stream.getvalue()
