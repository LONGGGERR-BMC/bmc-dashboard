"""Bounded Core discovery. Only fixed commands and validated paths reach sh."""
from pathlib import PurePosixPath
import json
import re
import time

LOCAL={'tmpfs','ramfs','rootfs','overlay','jffs2','ubifs','ext2','ext3','ext4',
       'vfat','f2fs','erofs','xfs','squashfs','cramfs','btrfs'}
SAFE=re.compile(r'/[A-Za-z0-9_./-]{1,179}')
MODES={'smart','tree','multi','file'}


def encode(data,validate):
    mode=data.get('mode','')
    path=data.get('path','')
    if not mode:
        return validate(path)
    depth=str(data.get('depth',3))
    if not isinstance(mode,str) or mode not in MODES or depth not in ('0','1','2','3') or not isinstance(path,str):
        raise ValueError('扫描方式或深度无效')
    paths=[] if mode=='smart' else list(dict.fromkeys(p.strip() for p in path.splitlines() if p.strip()))
    if mode!='smart' and not 1<=len(paths)<=(8 if mode=='multi' else 1):
        raise ValueError('请填写允许的路径，多目录最多 8 行')
    for p in paths:
        validate(p)
        if mode=='file' and not re.fullmatch(r'(?:core(?:[._-][A-Za-z0-9_.-]+)?|[A-Za-z0-9_.-]+\.(?:core|dump))',PurePosixPath(p).name):
            raise ValueError('指定文件应为 core、core.*、core-*、core_* 、*.core 或 *.dump')
        if p.startswith('//'):
            raise ValueError('路径无效')
    return mode+':'+depth+':'+','.join(paths)


def mounts(text):
    result={}
    for line in text.splitlines():
        if ' - ' not in line:
            raise ValueError('无法识别挂载信息')
        before,after=line.split(' - ',1)
        fields=before.split()
        root,target=fields[3:5]
        result[target]=after.split()[0] if root=='/' and target not in result else 'skip'
    if '/' not in result or len(text.splitlines())>512:
        raise ValueError('挂载信息不完整')
    return result


def allowed(path,table):
    if not SAFE.fullmatch(path) or path.startswith('//') or '..' in path.split('/') or str(PurePosixPath(path))!=path:
        return None
    for part in [path]+[str(p) for p in PurePosixPath(path).parents]:
        if part in table and table[part] not in LOCAL:
            return None
    return True


# Reject links before inspecting descendants. Stop before inspecting a
# child mount, even if it is an unavailable network filesystem.
PAGE=r"""
export LC_ALL=C
p=@PATH@
@PARENTS@
if [ -f "$p" ]; then
  [ @ACCEPT@ = 1 ] || { echo SKIP; exit; }
  stat -c '%s %Y %i %n' "$p" || exit 1
  echo END 1
  exit
fi
if [ ! -d "$p" ] || [ ! -r "$p" ] || [ ! -x "$p" ]; then echo MISSING; exit; fi
if [ @FILE@ = 1 ] || [ "$(cd "$p" && pwd -P)" != "$p" ]; then echo SKIP; exit; fi
i=0
n=0
for f in "$p"/* "$p"/.[!.]* "$p"/..?*; do
  i=$((i+1))
  [ "$i" -gt @START@ ] || continue
  if [ "$i" -gt @STOP@ ] || [ "$n" -ge @LIMIT@ ]; then echo MORE $((i-1)); exit; fi
  case "$f" in *[!A-Za-z0-9_./-]*@EXCLUDE@) continue;; esac
  [ "${#f}" -le 180 ] && [ ! -L "$f" ] || continue
  if [ -d "$f" ]; then
    if [ @DEPTH@ -gt 0 ]; then echo D "$f"; fi
    continue
  fi
  case "${f##*/}" in core|core.?*|core-?*|core_?*|?*.core@RULE@) ;; *) continue;; esac
  [ -f "$f" ] || continue
  stat -c '%s %Y %i %n' "$f" || exit 1
  n=$((n+1))
done
echo END "$i"
"""


def pattern_glob(pattern):
    # Accept only literal filename characters and Linux placeholders. Never
    # interpolate a pipe command, path separator or unrecognised shell syntax.
    if pattern.startswith('|'):
        return ''
    name=PurePosixPath(pattern).name
    if not re.fullmatch(r'(?:[a-zA-Z0-9_.-]|%[cdeEFghiInpPstu])+',name):
        return ''
    if name=='core':
        return ''
    return '|'+re.sub(r'%[a-zA-Z]','?*',name)


def walk(read,queue,table,mode='tree',pattern=''):
    queue=list(queue)
    files={}
    missing=[]
    skipped=[]
    started=time.monotonic()
    visits=entries=0
    while queue and visits<16 and entries<512 and len(files)<32 and time.monotonic()-started<8:
        path,depth,start=queue.pop(0)
        visits+=1
        if not allowed(path,table):
            skipped.append(path)
            continue
        exclude=''.join('|'+p for p in table if SAFE.fullmatch(p) and str(PurePosixPath(p).parent)==path)
        parents=list(reversed(PurePosixPath(path).parents))[1:]+[path]
        checks='\n'.join('if [ -L '+str(p)+' ]; then echo SKIP; exit; fi' for p in parents)
        rule=pattern_glob(pattern) if mode=='smart' and (
            not pattern.startswith('/') or str(PurePosixPath(pattern).parent)==path) else ''
        cmd=PAGE.replace('@RULE@',rule).replace('@PARENTS@',checks)
        root_file=PurePosixPath(path).parent==PurePosixPath('/') and path.startswith('/core')
        accept=mode=='file' or root_file
        for key,value in dict(PATH=path,START=int(start),STOP=start+min(128,512-entries),
                              DEPTH=int(depth),FILE=int(accept),ACCEPT=int(accept),LIMIT=32-len(files),EXCLUDE=exclude).items():
            cmd=cmd.replace('@'+key+'@',str(value))
        lines=read(cmd).decode().splitlines()
        if lines==['MISSING'] or lines==['SKIP']:
            (missing if lines==['MISSING'] else skipped).append(path)
            continue
        if not lines or not re.fullmatch(r'(END|MORE) [0-9]+',lines[-1]):
            raise ValueError('目录返回不完整')
        end=int(lines[-1].split()[1])
        entries+=max(0,end-start)
        if lines.pop().startswith('MORE'):
            queue.append((path,depth,end))
        for line in lines:
            item=line.split()[-1]
            if not allowed(item,table) or (item!=path and str(PurePosixPath(item).parent)!=path):
                continue
            if line.startswith('D ') and depth and item!=path:
                child=(item,depth-1,0)
                if child not in queue:
                    queue.append(child)
            elif re.fullmatch(r'[0-9]+ [0-9]+ [0-9]+ /[A-Za-z0-9_./-]+',line):
                if rule:
                    name=PurePosixPath(pattern).name
                    expr=''.join('[0-9]+' if tok[0]=='%' and tok[1] not in 'eEh' else
                                 '[a-zA-Z0-9_.-]+' if tok.startswith('%') else re.escape(tok)
                                 for tok in re.findall(r'%[a-zA-Z]|.',name))
                    if not re.fullmatch(expr,PurePosixPath(item).name):
                        from collector import CORE
                        if not CORE.fullmatch(PurePosixPath(item).name):
                            continue
                files[item]=line
    return dict(files=list(files.values()),queue=queue,visits=visits,missing=missing,skipped=skipped)


def discover(remote,job,engine,roots,validate,extra):
    mode,depth,paths=job['path'].split(':',2)
    spec=encode(dict(mode=mode,depth=depth,path=paths.replace(',','\n')),validate)
    if spec!=job['path']:
        raise ValueError('扫描参数错误')
    proc=job['process']
    if not re.fullmatch('[a-zA-Z0-9_.-]{0,15}',proc):
        raise ValueError('进程名无效')
    key=spec+'|'+proc
    query="head -n 513 /proc/self/mountinfo || exit 1\necho PATTERN\ncat /proc/sys/kernel/core_pattern || exit 1\n"
    if extra:
        query+=extra.replace('echo "pid ${p##*/}"','echo "pid ${p##*/}"; readlink "$p/cwd" || :')
    lines=remote.read(query).decode(errors='replace').splitlines()
    boundary=lines.index('PATTERN')
    table=mounts('\n'.join(lines[:boundary]))
    pattern=lines[boundary+1]
    tail=lines[boundary+2:]
    with engine.db() as db:
        row=db.execute('SELECT todo FROM discovery_cursor WHERE device=? AND path=?',
                       (job['device'],key)).fetchone()
    queue=json.loads(row[0]) if row else []
    if not queue:
        targets=paths.split(',') if paths else []
        if mode=='smart':
            if pattern.startswith('/'):
                targets.append(str(PurePosixPath(pattern).parent))
            elif not pattern.startswith('|'):
                relative=PurePosixPath(pattern).parent
                targets.extend(str(PurePosixPath(p)/relative) for p in tail if p.startswith('/'))
            targets.extend([*roots,'/core'])
        for path in dict.fromkeys(targets):
            try:
                validate(path)
            except ValueError:
                continue
            queue.append([path,int(depth),0])
    queue=[(validate(p),n,k) for p,n,k in queue]
    result=walk(remote.read,queue,table,mode,pattern)
    result['key']=key
    result['pattern']=pattern[:160] if mode=='smart' else ''
    result['pids']=[p[4:] for p in tail if re.fullmatch(r'pid [0-9]+',p)]
    return result
