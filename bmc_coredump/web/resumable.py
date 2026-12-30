"""One MiB chunks, persistent upload receipts and idempotent finalization."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import threading
from urllib.parse import unquote

import collector
import materials

LOCK = threading.Lock()
CHUNK = 1024**2


def append(path,offset,total,data):
    with path.open('ab') as out:
        if offset!=out.tell() or not data or len(data)>min(CHUNK,total-offset):
            raise ValueError('分片偏移不一致，请重新选择原文件续传')
        out.write(data)
        return out.tell()


def store(engine,headers,body):
    uid=headers.get('X-Upload','')
    kind=headers.get('X-Kind','')
    size=int(headers.get('X-Size','0'))
    name=Path(unquote(headers.get('X-Name',''))).name[:160]
    if not re.fullmatch('[0-9a-f]{48}',uid) or kind not in ('stage','library','source','sdk'):
        raise ValueError('上传标识错误')
    if not name or not 0<size<=(collector.LIMIT if kind=='stage' else 4*collector.LIMIT):
        raise ValueError('Core 限制 256 MiB，其他压缩包限制 1 GiB')
    if kind=='sdk' and not name.lower().endswith(('.tgz','.tar.gz','.tar.xz','.tar.bz2','.tar')):
        raise ValueError('工具链需要 tar 压缩包')
    folder=engine.storage/('part-'+uid)
    folder.mkdir(mode=0o700,exist_ok=True)
    path=folder/'upload'
    receipt=folder/'receipt.json'
    meta=folder/'request.json'
    request=[kind,name,size]
    if meta.exists():
        if json.loads(meta.read_text())!=request:
            raise ValueError('上传参数已经变化')
    else:
        meta.write_text(json.dumps(request))
    if receipt.exists():
        return dict(result=json.loads(receipt.read_text()))
    op=headers.get('X-Step')
    if op=='status':
        hashes=[]
        if path.exists():
            with path.open('rb') as f:
                for block in iter(lambda:f.read(CHUNK),b''):
                    hashes.append(hashlib.sha256(block).hexdigest())
        return dict(offset=path.stat().st_size if path.exists() else 0,hashes=hashes)
    collector.space(engine.home)
    if op=='chunk':
        return dict(offset=append(path,int(headers['X-Offset']),size,body))
    if op!='finish' or not path.exists() or path.stat().st_size!=size:
        raise ValueError('上传尚未完成')
    if kind=='stage':
        result=materials.stage(engine,path,name)
    elif kind=='sdk':
        inbox=engine.home/'sdk-inbox'
        inbox.mkdir(mode=0o700,exist_ok=True)
        digest=collector.checksum(path)
        dst=inbox/(digest+'.archive')
        if not dst.exists():
            if (shutil.disk_usage(inbox).free<6*1024**3 or len(list(inbox.iterdir()))>=256 or
                    sum(f.stat().st_size for f in inbox.iterdir())+size>8*1024**3):
                raise ValueError('工具链隔离区空间不足')
            os.link(path,dst)
        if collector.checksum(dst)!=digest:
            raise ValueError('工具链摘要不一致')
        result=dict(sha256=digest,size=size,name=name)
        info=dst.with_suffix('.json')
        if not info.exists():
            temp=folder/'info'
            temp.write_text(json.dumps(result))
            temp.replace(info)
    else:
        result=materials.register(engine,path,name,'symbols' if kind=='library' else 'source')
    temp=folder/'done'
    temp.write_text(json.dumps(result))
    temp.replace(receipt)
    return dict(result=result)


def handler(base,engine):
    def guarded(headers,body):
        if not LOCK.acquire(False):
            raise ValueError('上传服务忙，请稍后重试续传')
        try:
            return store(engine,headers,body)
        finally:
            LOCK.release()

    class Chunk(base):
        async def post(self):
            try:
                result=await asyncio.get_running_loop().run_in_executor(None,guarded,self.request.headers,self.request.body)
                self.finish(result)
            except Exception as exc:
                self.set_status(400)
                self.finish(dict(error=str(exc) if type(exc)==ValueError else '处理失败，请检查格式与空间后重试'))
    return Chunk
