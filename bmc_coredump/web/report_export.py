"""Self-contained exports of a selected offline analysis version."""
import asyncio
import html
import io
import json
from pathlib import Path
import subprocess
import zipfile
import threading

LIMIT=threading.BoundedSemaphore(2)


def render(data):
    r=data['report']
    d=r['diagnosis']
    title='CoreDump 现场 #%d · 解析版本 #%d'%(data['capture'],data['id'])
    head=[title,r['executable'] or '未知程序',r['arch']+' · '+str(r['signal'])+' · '+str(r['threads'])+' 个线程',
          'Core SHA256 '+r['digest'],d['kind'],d['thread'] or '未标记现场线程',
          '事件线索 '+(d['event'] or '暂无')+'  '+d['location'],d['rule']]
    if r.get('synthetic'):
        head.append('合成现场，仅供验证')
    head+=r['issues']
    stacks=[]
    last=None
    for f in r['frames']:
        if f['thread']!=last:
            last=f['thread']
            stacks+=['',last]
        stacks.append(f['frame'])
        if f.get('locals'):
            stacks.append(f['locals'].rstrip())
        if f.get('source'):
            stacks.append(f['source'])
    symbols=[x['target']+'  '+x.get('confidence','')+'  '+(x.get('build_id') or '无 Build ID') for x in r['symbols']]
    return title,[('规则诊断',head),('归档调用栈与变量',stacks),('符号依据',symbols)]


def export(database,uid,version,fmt):
    import core_analysis
    data=core_analysis.command(database,dict(id=uid,version=version,op='get'))
    if not data.get('report'):
        raise ValueError('没有已完成的报告')
    title,sections=render(data)
    plain='\n\n'.join(label+'\n'+'\n'.join(lines) for label,lines in sections)
    page='<!doctype html><meta charset="utf-8"><title>'+html.escape(title)+'</title><style>body{margin:4% auto;width:90%;max-width:1080px;color:#183451;font:15px/1.6 sans-serif}h2{border-left:4px solid #3565dc;padding-left:12px}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f4f7fb;padding:18px}</style>'
    page+=''.join('<h2>'+label+'</h2><pre>'+html.escape('\n'.join(lines))+'</pre>' for label,lines in sections)
    if fmt=='pdf':
        run=subprocess.run(['/usr/bin/python3','-IB',str(Path(__file__).resolve())],input=plain.encode(),
                           capture_output=True,timeout=60)
        if run.returncode or not run.stdout.startswith(b'%PDF'):
            raise ValueError('PDF 组件不可用，请下载 HTML 后打印')
        return run.stdout
    files={'report.html':page.encode(),'stacks.txt':plain.encode(),
           'analysis.json':json.dumps(data,ensure_ascii=False,indent=2).encode()}
    if fmt!='zip':
        return next(body for name,body in files.items() if name.endswith('.'+fmt))
    out=io.BytesIO()
    with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as z:
        for name,body in files.items():
            z.writestr(name,body)
    return out.getvalue()


def handler(base,engine):
    def generate(uid,version,fmt):
        if not LIMIT.acquire(False):
            raise ValueError('正在导出其他分析，请稍后重试')
        try:
            return export(engine.db,int(uid),int(version),fmt)
        finally:
            LIMIT.release()
    class Report(base):
        async def get(self,uid,version,fmt):
            try:
                body=await asyncio.get_running_loop().run_in_executor(None,generate,uid,version,fmt)
            except (ValueError,subprocess.TimeoutExpired):
                self.set_status(400)
                self.finish('报告不可用或导出超时，请检查解析版本或改用 HTML')
                return
            self.set_header('Content-Type','application/octet-stream')
            self.set_header('Content-Disposition','attachment; filename="core-%s-v%s.%s"'%(uid,version,fmt))
            self.finish(body)
    return Report


if __name__=='__main__':
    import sys
    import resource
    import cairo
    import gi
    gi.require_version('Pango','1.0')
    gi.require_version('PangoCairo','1.0')
    from gi.repository import Pango,PangoCairo
    resource.setrlimit(resource.RLIMIT_AS,(1024**3,1024**3))
    surface=cairo.PDFSurface(sys.stdout.buffer,595,842)
    canvas=cairo.Context(surface)
    layout=PangoCairo.create_layout(canvas)
    layout.set_font_description(Pango.FontDescription('Noto Sans Mono CJK SC,monospace 8'))
    layout.set_width(520*Pango.SCALE)
    layout.set_wrap(Pango.WrapMode.WORD_CHAR)
    y=38
    for line in sys.stdin.read().splitlines():
        layout.set_text(line.replace('\0',' '),-1)
        for row in layout.get_lines_readonly():
            if y>807:
                canvas.show_page()
                y=38
            canvas.set_source_rgb(.08,.20,.35)
            canvas.move_to(36,y)
            PangoCairo.show_layout_line(canvas,row)
            y+=16
    surface.finish()
