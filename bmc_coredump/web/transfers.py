import asyncio
import os
from pathlib import Path
from urllib.parse import unquote

from tornado import web
from tornado.iostream import StreamClosedError
import collector as c


def handlers(base,engine):
    import resumable,report_export
    @web.stream_request_body
    class Upload(base):
        stream=None
        active=False
        async def prepare(self):
            super().prepare()
            if self.request.method!='POST':
                raise web.HTTPError(405)
            if Upload.active:
                raise web.HTTPError(429)
            self.symbols=self.request.headers.get('X-Kind')=='symbols'
            self.kind=self.request.headers.get('X-Kind','')
            limit=4*c.LIMIT if self.kind in ('symbols','library','source') else c.LIMIT
            self.size=int(self.request.headers.get('Content-Length','0'))
            if not 0<self.size<=limit:
                raise web.HTTPError(413)
            try:
                c.space(engine.home)
            except c.Deferred:
                raise web.HTTPError(507)
            self.name=Path(unquote(self.request.headers.get('X-Name','core'))).name[:128]
            self.path=engine.directory()/'upload'
            self.stream=self.path.open('xb')
            Upload.active=True
            self.request.connection.set_max_body_size(limit)
            self.request.connection.set_body_timeout(900)

        async def data_received(self,chunk):
            if self.stream:
                await asyncio.get_running_loop().run_in_executor(None,self.stream.write,chunk)

        async def post(self):
            self.stream.close()
            try:
                loop=asyncio.get_running_loop()
                if self.kind in ('stage','library','source'):
                    import materials
                    if self.kind=='stage':
                        result=await loop.run_in_executor(None,materials.stage,engine,self.path,self.name)
                    else:
                        result=await loop.run_in_executor(None,materials.register,engine,self.path,self.name,'symbols' if self.kind=='library' else 'source')
                    self.finish(result)
                    return
                if self.symbols:
                    digest=await loop.run_in_executor(None,engine.store_symbols,self.path)
                    self.finish(dict(sha256=digest))
                    return
                created=await loop.run_in_executor(None,engine.upload,self.path,self.name,
                                                   self.request.headers.get('X-Symbols',''))
                self.finish(dict(created=created))
            except Exception:
                self.set_status(400)
                self.finish({'error':'未成功归档，请检查 Core、符号包格式和可用空间'})

        def on_finish(self):
            if self.stream:
                self.stream.close()
                Upload.active=False

        def on_connection_close(self):
            self.on_finish()

    class Download(base):
        async def get(self,uid):
            with engine.db() as db:
                row=db.execute('SELECT artifact FROM captures WHERE id=?',(uid,)).fetchone()
            if not row or not Path(row[0]).is_file():
                raise web.HTTPError(404)
            path=Path(row[0])
            self.set_header('Content-Type','application/octet-stream')
            self.set_header('Content-Length',str(path.stat().st_size))
            with path.open('rb') as f:
                fmt=f.read(4)
                f.seek(0)
                suffix='.tar.gz' if fmt.startswith(b'\x1f\x8b') else '.zip' if fmt.startswith(b'PK') else '.core'
                self.set_header('Content-Disposition','attachment; filename="capture-'+uid+suffix+'"')
                try:
                    while True:
                        block=await asyncio.get_running_loop().run_in_executor(None,f.read,256*1024)
                        if not block:
                            break
                        self.write(block)
                        await self.flush()
                except StreamClosedError:
                    pass
    class MaterialDownload(base):
        async def get(self,kind,digest):
            import materials
            with engine.db() as db:
                row=db.execute('SELECT name FROM materials WHERE kind=? AND digest=?',(kind,digest)).fetchone()
            if not row:
                raise web.HTTPError(404)
            path=materials.pack(engine.home,kind,digest)
            from urllib.parse import quote
            self.set_header('Content-Disposition',"attachment; filename*=UTF-8''"+quote(row[0],safe=''))
            self.set_header('Content-Type','application/octet-stream')
            with path.open('rb') as f:
                while True:
                    block=await asyncio.get_running_loop().run_in_executor(None,f.read,256*1024)
                    if not block:
                        break
                    self.write(block)
                    await self.flush()

    return [(r'/report/([0-9]{1,18})/([0-9]{1,18})[.](html|pdf|txt|json|zip)',report_export.handler(base,engine)),(r'/chunks',resumable.handler(base,engine)),(r'/material-download/(symbols|source)/([a-f0-9]{64})',MaterialDownload),(r'/upload',Upload),(r'/download/([0-9]+)',Download)]
