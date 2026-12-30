"""Operator-configured outbound routes. Web users cannot set destinations."""
import json
import smtplib
import ssl
import time
import urllib.request
from email.message import EmailMessage


def routes(home):
    path=home/'notifications.json'
    if not path.exists():
        return {}
    try:
        if path.stat().st_mode & 0o077 or path.stat().st_size>65536:
            return {}
        config=json.loads(path.read_text())
        return {k:v for k,v in config.items() if k in ('webhook','wecom','dingtalk','feishu','email') and v}
    except (OSError,ValueError,AttributeError):
        return {}


def channels(home):
    return list(routes(home))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None


def deliver(kind,config,text):
    if kind=='email':
        msg=EmailMessage()
        msg['Subject']='BMC 诊断中心告警'
        msg['From']=config['from']
        msg['To']=config['to']
        msg.set_content(text)
        with smtplib.SMTP_SSL(config['host'],config.get('port',465),timeout=8,context=ssl.create_default_context()) as smtp:
            if config.get('username'):
                smtp.login(config['username'],config['password'])
            smtp.send_message(msg)
        return
    if not config.startswith('https://'):
        raise ValueError()
    body={'webhook':{'text':text},'wecom':{'msgtype':'text','text':{'content':text}},
          'dingtalk':{'msgtype':'text','text':{'content':text}},
          'feishu':{'msg_type':'text','content':{'text':text}}}[kind]
    request=urllib.request.Request(config,json.dumps(body,ensure_ascii=False).encode(),{'Content-Type':'application/json'})
    with urllib.request.build_opener(NoRedirect).open(request,timeout=8) as res:
        if kind!='webhook':
            data=json.loads(res.read(8192))
            if data.get('errcode',data.get('code',data.get('StatusCode')))!=0:
                raise ValueError()


def send_one(engine):
    now=int(time.time())
    with engine.db() as db:
        row=db.execute('SELECT * FROM alerts WHERE retry>0 AND retry<=? ORDER BY id LIMIT 1',(now,)).fetchone()
    if not row:
        return
    config=routes(engine.home)
    with engine.db() as db:
        sent={r[0] for r in db.execute('SELECT channel FROM alert_receipts WHERE alert=?',(row['id'],))}
    # Existing retries from before receipt tracking already list their failed routes.
    if row['attempts'] and row['delivery'].startswith('失败 '):
        pending=set(row['delivery'][3:].split(','))
        config={k:v for k,v in config.items() if k in pending}
    failed=[]
    for kind,dest in config.items():
        if kind in sent:
            continue
        try:
            deliver(kind,dest,'[BMC] '+row['message'])
        except Exception:
            failed.append(kind)
        else:
            # Commit each receipt before moving on to the next destination.
            with engine.db() as db:
                db.execute('INSERT OR IGNORE INTO alert_receipts VALUES(?,?)',(row['id'],kind))
    attempts=row['attempts']+1
    retry=now+60*attempts if failed and attempts<3 else 0
    status=('失败 '+','.join(failed)) if failed else ('已发送' if config else '站内')
    with engine.db() as db:
        db.execute('UPDATE alerts SET delivery=?,attempts=?,retry=? WHERE id=?',(status,attempts,retry,row['id']))
