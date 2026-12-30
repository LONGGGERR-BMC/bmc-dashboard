"""Bounded historical summaries. No device transports or scheduler calls."""
import json
import zlib

import memory
import processes


def process_summary(db, uid, ip):
    latest, counts, valid = None, {}, 0
    rows = db.execute('SELECT body FROM process_samples WHERE device=? ORDER BY id DESC LIMIT 12', (uid,))
    for row in rows:
        try:
            snap = json.loads(zlib.decompress(row[0]))
        except (ValueError, zlib.error):
            continue
        if snap.get('ip') != ip or snap.get('invalid') or snap.get('mode') == 'target':
            continue
        valid += 1
        if latest is None:
            items = snap['processes'].values()
            threads = [p.get('count') for p in items]
            latest = dict(stamp=snap['stamp'], mode=snap.get('mode','summary'), count=len(items),
                          threads=sum(threads) if None not in threads else None)
        for item in processes.abnormal_processes(snap, {}, ''):
            proc=snap['processes'].get(str(item['pid']),{})
            key=(item['name'],item['pid'],snap.get('boot'),proc.get('start',snap['stamp']))
            counts.setdefault(key,dict(item,count=0,stamp=snap['stamp']))['count'] += 1
    ranking = sorted(counts.values(), key=lambda r: -r['count'])[:3]
    return dict(process=latest, ranking=ranking, samples=valid)


def leak_summary(db, uid):
    prefix = '实机设备 %d · ' % uid
    for key, name, body in db.execute(
            'SELECT id,name,body FROM mleak_history WHERE name LIKE ? ORDER BY id DESC LIMIT 4',
            (prefix+'%',)):
        try:
            data = json.loads(body)
            if not isinstance(data, dict) or data.get('device') != uid:
                continue
            report = memory.history(data)
            points = report['recent'] or report['long']
            if points:
                return dict(id=key, name=name[len(prefix):], points=[p[:2] for p in points[-60:]])
        except (ValueError, TypeError):
            continue


def overview(database, resource_history, uid):
    result = resource_history(uid)
    with database() as db:
        db.execute('PRAGMA query_only=ON')
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        result.update(process_summary(db, uid, result['ip']))
        result['leak'] = leak_summary(db, uid) if 'mleak_history' in tables else None
        if 'captures' in tables:
            args=(uid,result['ip'])
            visible=' AND id NOT IN (SELECT id FROM capture_bin)' if 'capture_bin' in tables else ''
            result['coreTotal']=db.execute('SELECT count(*) FROM captures WHERE device=? AND ip=?'+visible,args).fetchone()[0]
            result['coreFiles']=[dict(stamp=t,meta=json.loads(meta)) for t,meta in db.execute(
                'SELECT stamp,meta FROM captures WHERE device=? AND ip=?'+visible+' ORDER BY id DESC LIMIT 2',args)]
        result['services'] = {}
        for table, name in [('realdebug', 'IPMIMain'), ('realdebug_mctp', 'MCTPMain')]:
            if table in tables:
                row = db.execute('SELECT state FROM '+table+' WHERE device=?', (uid,)).fetchone()
                if row:
                    session = json.loads(row[0])
                    result['services'][name] = 'detached' if session.get('detached') else session.get('phase', 'unknown')
        return result
