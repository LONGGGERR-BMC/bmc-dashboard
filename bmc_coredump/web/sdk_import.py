"""Quarantine uploads. Only a local administrator can promote a verified SDK."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sys
import tarfile
import tempfile
from urllib.parse import unquote

LIMIT=1024**3


def unpack(stream,root):
    # Write regular files first. No extraction through a symbolic link.
    total=0
    links=[]
    seen=set()
    with tarfile.open(fileobj=stream,mode='r:*') as archive:
        for i,m in enumerate(archive):
            p=Path(m.name)
            if (i>=100000 or p.is_absolute() or '..' in p.parts or len(m.name)>1024 or
                    p in seen or (not p.parts and not m.isdir())):
                raise ValueError('归档路径或文件数量无效')
            seen.add(p)
            dest=root/p
            dest.parent.mkdir(parents=True,exist_ok=True)
            if m.isdir():
                dest.mkdir(exist_ok=True)
            elif m.isfile():
                total+=m.size
                if total>4*LIMIT or m.size<0 or m.sparse:
                    raise ValueError('解压大小或文件格式超限')
                with archive.extractfile(m) as src,dest.open('xb') as out:
                    shutil.copyfileobj(src,out)
                dest.chmod(0o700 if m.mode&0o111 else 0o600)
            elif m.issym() or m.islnk():
                if Path(m.linkname).is_absolute():
                    raise ValueError('不允许绝对链接')
                links.append((dest,m))
            else:
                raise ValueError('不允许特殊文件')
    for dest,m in links:
        target=(dest.parent if m.issym() else root)/m.linkname
        if root not in target.resolve().parents or root not in dest.resolve().parents:
            raise ValueError('链接超出归档目录')
        if m.issym():
            dest.symlink_to(m.linkname)
        elif target.is_file() and not target.is_symlink():
            os.link(target,dest)
        else:
            raise ValueError('硬链接目标无效')
    for dest,m in links:
        if root not in dest.resolve().parents:
            raise ValueError('链接超出归档目录')
    return total


def approve(home,digest):
    if not re.fullmatch('[0-9a-f]{64}',digest):
        raise ValueError('请提供已独立核实的 SHA256')
    base=home/'approved-sdks'
    base.mkdir(mode=0o700,exist_ok=True)
    if (base/digest).exists():
        raise ValueError('已经导入')
    if shutil.disk_usage(home).free<6*LIMIT:
        raise ValueError('请至少保留 6 GiB 空间')
    with (home/'sdk-inbox'/(digest+'.archive')).open('rb') as f:
        h=hashlib.sha256()
        for chunk in iter(lambda:f.read(1024*1024),b''):
            h.update(chunk)
        if h.hexdigest()!=digest:
            raise ValueError('SHA256 不一致')
        f.seek(0)
        tmp=Path(tempfile.mkdtemp(dir=home,prefix='sdk-review-'))
        unpack(f,tmp)
    if not any(list(p.glob('*gcc')) for p in [tmp/'bin',*tmp.glob('*/bin')]):
        raise ValueError('要求 bin 或单层目录下的 bin 包含 GCC')
    tmp.rename(base/digest)


def pending(home):
    result=[]
    for path in (home/'sdk-inbox').glob('*.json'):
        info=json.loads(path.read_text())
        info['approved']=(home/'approved-sdks'/path.stem).is_dir()
        result.append(info)
    return result


def handler(base,home):
    import asyncio
    from tornado import web

    @web.stream_request_body
    class Upload(base):
        active=False
        stream=None

        def prepare(self):
            super().prepare()
            if self.request.method!='POST':
                raise web.HTTPError(405)
            if Upload.active:
                raise web.HTTPError(429)
            self.size=int(self.request.headers.get('Content-Length','0'))
            self.name=Path(unquote(self.request.headers.get('X-Name',''))).name[:160]
            if not self.name.lower().endswith(('.tar.gz','.tgz','.tar.xz','.tar.bz2','.tar')):
                raise web.HTTPError(400)
            if not 0<self.size<=LIMIT:
                raise web.HTTPError(413)
            folder=home/'sdk-inbox'
            folder.mkdir(mode=0o700,exist_ok=True)
            if (shutil.disk_usage(home).free<2*self.size+6*LIMIT or
                    sum(f.stat().st_size for f in folder.iterdir())+self.size>8*LIMIT or
                    len(list(folder.iterdir()))>=256):
                raise web.HTTPError(507)
            self.request.connection.set_max_body_size(LIMIT)
            self.request.connection.set_body_timeout(900)
            self.h=hashlib.sha256()
            self.stream=tempfile.TemporaryFile(dir=folder)
            Upload.active=True

        async def data_received(self,chunk):
            self.h.update(chunk)
            await asyncio.get_running_loop().run_in_executor(None,self.stream.write,chunk)

        def store(self,source,digest):
            folder=home/'sdk-inbox'
            dest=folder/(digest+'.archive')
            with source:
                if not dest.exists():
                    source.seek(0)
                    tmp=folder/(secrets.token_hex(12)+'.partial')
                    with tmp.open('xb') as target:
                        shutil.copyfileobj(source,target,1024*1024)
                    tmp.rename(dest)
                info=dest.with_suffix('.json')
                if not info.exists():
                    tmp=folder/(secrets.token_hex(12)+'.partial')
                    tmp.write_text(json.dumps(dict(name=self.name,sha256=digest,size=self.size)))
                    tmp.rename(info)

        async def post(self):
            source,self.stream=self.stream,None
            digest=self.h.hexdigest()
            try:
                await asyncio.get_running_loop().run_in_executor(None,self.store,source,digest)
                self.finish(dict(sha256=digest))
            finally:
                Upload.active=False

        def on_finish(self):
            if self.stream:
                self.stream.close()
                self.stream=None
                Upload.active=False

        def on_connection_close(self):
            self.on_finish()

    return Upload


if __name__=='__main__':
    if len(sys.argv)!=2:
        sys.exit('用法 python3 sdk_import.py <经独立核实的归档 SHA256>')
    approve(Path(os.getenv('BMC_DATA',Path.home()/'.local/share/bmc-dashboard')),sys.argv[1])
    print('摘要核验与隔离导入完成，请在解析向导点击“刷新工具链”或在工具链管理重新扫描。')
