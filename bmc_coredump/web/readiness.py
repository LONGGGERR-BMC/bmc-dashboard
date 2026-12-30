"""Explicit, bounded checks for one PID. No changes to limits, files or processes."""
import re
import subprocess
import time
from pathlib import PurePosixPath

import collector as c

QUERY=r"""
export LC_ALL=C
p=/proc/@PID@
birth(){ awk '{sub(/^.*\) /,""); print $20}' "$p/stat" 2>/dev/null; }
printf 'birth=%s\n' "$(birth)"
printf 'name=%s\n' "$(head -1 "$p/comm" 2>/dev/null)"
printf 'cwd=%s\n' "$(readlink "$p/cwd" 2>/dev/null)"
printf 'pattern=%s\n' "$(head -1 /proc/sys/kernel/core_pattern 2>/dev/null)"
printf 'append=%s\n' "$(head -1 /proc/sys/kernel/core_uses_pid 2>/dev/null)"
awk '/^Max core file size/ {print "soft=" $5;print "hard=" $6}
     /^Max file size/ {print "file=" $4}' "$p/limits" 2>/dev/null
printf 'end=%s\n' "$(birth)"
"""


def evaluate(data):
    issues=[]
    pattern=data.get('pattern','')
    cwd=data.get('cwd','')
    piped=pattern.startswith('|')
    result=dict(issues=issues,pattern='管道处理程序' if piped else pattern,pipe=piped,
                directory='',cwd=cwd,pid=data['pid'],name=data.get('name',''),
                soft=data.get('soft',''),hard=data.get('hard',''),append=data.get('append',''))
    if not data.get('birth','').isdigit() or data['birth']!=data.get('end'):
        issues.append('目标已退出、身份变化或无法核验，请重新确认 PID')
        return result
    if piped:
        issues.append('内核将 Core 交给管道程序，需另行确认程序的归档位置和格式')
        return result
    if result['soft']=='0' or data.get('file')=='0':
        issues.append('目标进程的 Core 或普通文件软限制为 0，不能直接落盘')
    elif result['soft']!='unlimited':
        if result['soft'].isdigit():
            issues.append('目标进程有大小限制，Core 可能被截断')
        else:
            issues.append('无法读取目标进程的 Core 软限制')
    if not pattern or pattern.endswith('/'):
        issues.append('内核文件名规则为空或不可用，无法推导采集路径')
        return result
    if not pattern.startswith('/') and not cwd.startswith('/'):
        issues.append('文件名为相对路径，未取得进程工作目录')
        return result
    path=PurePosixPath(cwd,pattern)
    directory=str(path.parent)
    result['directory']=directory
    if directory=='/' or '%' in directory or not any(directory==r or directory.startswith(r+'/') for r in c.ROOTS):
        issues.append('目录不在允许扫描的范围，或包含运行时变量')
    else:
        try:
            c.validate(directory)
            result['allowed']=True
        except ValueError:
            issues.append('目录包含不支持的字符')
    sample=re.sub(r'%[A-Za-z%]','1',path.name)
    if data.get('append')=='1' and '%p' not in path.name:
        sample+='.1'
    if not c.CORE.fullmatch(sample):
        issues.append('命名规则可能不符合当前采集器支持的格式')
    return result


def check(engine,data):
    uid,pid=data.get('id'),data.get('pid')
    if (set(data)!={'id','pid'} or type(uid)!=int or not 0<uid<2**63 or
            type(pid)!=int or not 1<=pid<=4194304):
        raise ValueError('请选择设备并输入有效 PID')
    if not c.GATE.acquire(False):
        raise ValueError('采集通道忙，请稍后再试')
    try:
        with engine.db() as db:
            row=db.execute('SELECT id,ip,user FROM devices WHERE id=?',(uid,)).fetchone()
            if not row:
                raise ValueError('设备不存在')
            ip=row['ip']
            c.check_protection(db,ip,core=True)
            if engine.active(db,uid) or engine.last.get(ip,0)+60>time.time():
                raise ValueError('已有采集任务或仍在 60 秒保护间隔内')
        engine.last[ip]=int(time.time())
        remote=c.Remote(engine.home,row,engine.secret(uid),256,lambda:False)
        raw=remote.read(QUERY.replace('@PID@',str(pid))).decode(errors='replace')
        items={}
        for line in raw.splitlines():
            k,sep,v=line.partition('=')
            if not sep or k in items or len(v)>512:
                raise ValueError('设备返回格式异常，无法核对环境')
            items[k]=v
        result=evaluate(dict(items,pid=pid))
        result.update(checked=int(time.time()))
        if result.get('allowed'):
            # Only query the validated directory if it is on a local, non-network mount.
            path=c.validate(result['directory'])
            command=r"""
d=@DIR@
awk -v d="$d" '
 NR>512 {exit 1}
 ($5=="/" || d==$5 || index(d,$5 "/")==1) && length($5)>=best {
    best=length($5); mode=$6
    for(i=7;i<=NF && $i!="-";i++) {}
    fs=$(i+1)
 }
 END { if (fs !~ /^(tmpfs|devtmpfs|squashfs|cramfs|jffs2|ubifs|ext[234]|vfat|f2fs|erofs|overlay|rootfs|xfs|ramfs)$/) exit 1
       print (mode~/^ro(,|$)/ ? "ro" : "rw") }' /proc/self/mountinfo || exit 0
test -d "$d" && [ "$(cd "$d" && pwd -P)" = "$d" ] || exit 0
df -k "$d" 2>/dev/null | awk 'END {if (NF>=5 && $(NF-2)~/^[0-9]+$/) print $(NF-2)}'
""".replace('@DIR@',path)
            space=remote.read(command).decode(errors='replace').splitlines()
            if space and space[0]=='ro':
                result['issues'].append('目标文件系统只读')
            if len(space)==2 and space[1].isdigit():
                result['available']=int(space[1])
                if not result['available']:
                    result['issues'].append('目标分区无可用空间')
            else:
                result['issues'].append('无法核实本地目录和空间，请检查挂载及读取权限')
        return result
    except c.Deferred as exc:
        raise ValueError(str(exc)) from None
    except (OSError,subprocess.TimeoutExpired):
        raise ValueError('SSH 读取失败或超时，请检查连接和主机密钥') from None
    finally:
        c.GATE.release()
