"""Local operator only. Snapshot a stopped service into a private new directory."""
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
from contextlib import closing


def database(base):
    return closing(sqlite3.connect((base/'inventory.db').absolute().as_uri()+'?mode=ro', uri=True))


def counts(base):
    with database(base) as db:
        if db.execute('PRAGMA quick_check').fetchone()!=('ok',):
            raise ValueError('数据库一致性检查失败')
        return {name:db.execute('SELECT count(*) FROM "'+name.replace('"','""')+'"').fetchone()[0]
                for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}


def idle(base):
    tables=counts(base)
    with database(base) as db:
        for table,where in [('analyses',"state IN ('running','queued')"),('jobs',"status IN ('running','queued')"),
                            ('process_watch','enabled=1'),('resource_watch','enabled=1'),('monitors','enabled=1'),
                            ('realdebug_tickets',"used=0 AND expires>=strftime('%s','now')")]:
            if table in tables and db.execute('SELECT 1 FROM '+table+' WHERE '+where+' LIMIT 1').fetchone():
                raise ValueError('仍有任务、监控或确认单，请先核实 '+table)


def files(root,live=False):
    def walk(folder):
        for p in sorted(folder.iterdir()):
            if live and folder==root and (p.name.startswith(('release-','env.')) or
                    p.name in ('prepared','deps','inventory.db-shm','inventory.db-wal','inventory.db-journal')):
                continue
            if p.is_symlink():
                raise ValueError('备份拒绝符号链接 '+p.name)
            if p.is_dir():
                yield from walk(p)
            elif p.is_file():
                yield p.relative_to(root)
            else:
                raise ValueError('备份拒绝特殊文件 '+p.name)
    yield from walk(root)


def hashes(root):
    result={}
    for rel in files(root):
        h=hashlib.sha256()
        with (root/rel).open('rb') as f:
            for chunk in iter(lambda:f.read(1024*1024),b''):
                h.update(chunk)
        result[str(rel)]=[h.hexdigest(),bool((root/rel).stat().st_mode & 0o100)]
    return result


def private_copy(src,dst):
    shutil.copyfile(src,dst)
    dst.chmod(0o700 if src.stat().st_mode & 0o100 else 0o600)


def snapshot(base,dest):
    if base.resolve() in dest.resolve().parents or base.resolve()==dest.resolve():
        raise ValueError('备份请放在数据目录之外')
    idle(base)
    src=list(files(base,True))
    if Path('devices.key') not in src:
        raise ValueError('缺少设备密钥')
    dest.mkdir(mode=0o700,parents=True)
    data=dest/'data'
    data.mkdir(mode=0o700)
    if shutil.disk_usage(dest).free < sum((base/p).stat().st_size for p in src)+150*1024**2:
        raise ValueError('备份磁盘空间不足')
    for rel in src:
        target=data/rel
        target.parent.mkdir(parents=True,exist_ok=True)
        if str(rel)=='inventory.db':
            with database(base) as db,closing(sqlite3.connect(str(target))) as out:
                db.backup(out)
            target.chmod(0o600)
        else:
            private_copy(base/rel,target)
    if counts(data)!=counts(base):
        raise ValueError('备份前后数据库记录数不同')
    info=dict(version=1,base=str(base.resolve()),files=hashes(data),counts=counts(data))
    (dest/'manifest.json').write_text(json.dumps(info,sort_keys=True))
    return info


def verify_backup(dest):
    data=dest/'data'
    meta=json.loads((dest/'manifest.json').read_text())
    if data.is_symlink() or meta['version']!=1 or hashes(data)!=meta['files'] or counts(data)!=meta['counts']:
        raise ValueError('备份校验失败，未恢复')
    return meta


def restore(dest,target):
    if target.exists() or target.is_symlink():
        raise FileExistsError('拒绝覆盖现有目录')
    info=verify_backup(dest)
    if dest.resolve() in target.resolve().parents:
        raise ValueError('恢复目录不能在备份内')
    target.mkdir(mode=0o700,parents=True)
    for rel in files(dest/'data'):
        p=target/rel
        p.parent.mkdir(parents=True,exist_ok=True)
        private_copy(dest/'data'/rel,p)
    if hashes(target)!=info['files'] or counts(target)!=info['counts']:
        raise ValueError('恢复结果校验失败，请保留现场')
    return info
