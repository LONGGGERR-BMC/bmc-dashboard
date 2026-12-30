"""First service adapter: AMI IPMIMain. Not a restriction on mleak itself."""
import re

ID="ami-ipmimain-v1"
NAME="IPMIMain"
PORT=19813

EXE = '/usr/local/bin/IPMIMain'


IMPACT = '真实重启 IPMIMain：IPMI 会短暂中断，SOL、USB 网络、共享防火墙及依赖业务可能受影响；其他 PID 未变不代表业务无影响。异常不自动二次重启，恢复须再次确认。'


ACTIONS = {'enable', 'restart', 'restore'}


COMMON = r'''
set -eu
export PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
file_stamp() {
 test -f "$1" && test ! -L "$1" || return 1
 stat -c '%d:%i:%s:%z' "$1"
}
environment_script() {
 # gawk's NUL record terminator is checked before emitting any source.
 # Single-quote every complete assignment; values never become shell syntax.
 LC_ALL=C awk 'BEGIN {RS="\0"; q=sprintf("%c",39)}
 function quote(s, out,i,c) {
   out=q
   for(i=1;i<=length(s);i++) {
     c=substr(s,i,1); out=out (c==q ? q "\\" q q : c)
   }
   return out q
 }
 {
   pos=index($0,"="); name=substr($0,1,pos-1)
   if(RT!="\0" || pos<2 || name!~/^[A-Za-z_][A-Za-z0-9_]*$/ || seen[name]++) bad=1
   lines[++n]="export " quote($0)
 }
 END {
   if(bad || !n) exit 1
   print "set -eu"
   for(name in ENVIRON) {
     if(name!~/^[A-Za-z_][A-Za-z0-9_]*$/) exit 1
     print "unset " name
   }
   for(i=1;i<=n;i++) print lines[i]
 }' "$1"
}
same_environment() {
 # Shell export order differs; compare complete key/value records privately.
 LC_ALL=C awk 'BEGIN {RS="\0"}
 {p=index($0,"="); k=substr($0,1,p-1); if(RT!="\0" || p<2) bad=1}
 FILENAME==ARGV[1] {if(k in a) bad=1; a[k]=$0; ++n; next}
 {if(k in b) bad=1; b[k]=$0; ++i; if (!(k in a) || ("x" $0)!=("x" a[k])) bad=1}
 END {exit (bad || n==0 || n!=i)}' "$1" "$2"
}
pids() { for e in /proc/[0-9]*/exe; do
 if [ "$(readlink "$e" 2>/dev/null)" = /usr/local/bin/IPMIMain ]; then x=${e#/proc/}; echo "${x%/exe}"; fi
done; }
no_sol() { for c in /proc/[0-9]*/comm; do
 read n < "$c" 2>/dev/null || continue
 [ "$n" != solssh ] || { echo 'SOL active' >&2; exit 1; }
done; }
identity() { sed 's/.*) //' /proc/$1/stat | awk '{print $20}'; }
'''


REQUIRED_TOOLS='stat curl readlink sed awk grep sort cut cat wc sleep df tail uname id mkdir'.split()
CAPABILITIES = r'''
missing=0
for tool in '''+' '.join(REQUIRED_TOOLS)+r'''; do
 if ! command -v "$tool" >/dev/null; then
  echo "BMC_CHECK:missing:$tool" >&2
  missing=1
 fi
done
if test "$missing" = 1; then exit 1; fi
# Exercise parsing, quote escaping and export clearing without starting a service.
export BMC_SHELL_POLLUTION=must_be_cleared
awk_path=$(command -v awk)
nul_result=$(printf 'BMC_NUL_CHECK=two words ; $literal\000BMC_EMPTY=\000BMC_QUOTE=a\047b\000SHLVL=19\000' | environment_script -) || { echo BMC_CHECK:env >&2; exit 1; }
/bin/sh -c "$nul_result
 test \"\$BMC_NUL_CHECK\" = 'two words ; \$literal'
 test \"\${BMC_EMPTY+x}\" = x && test -z \"\$BMC_EMPTY\"
 test \"\$BMC_QUOTE\" = \"a'b\"
 test \"\${BMC_SHELL_POLLUTION+x}\" != x
 exec '$awk_path' 'BEGIN {exit (ENVIRON[\"SHLVL\"] != 19 || \"BMC_SHELL_POLLUTION\" in ENVIRON)}'
" || { echo BMC_CHECK:env >&2; exit 1; }
curl --version >/dev/null
'''

PORT_FREE = r'''
# TCP listener 19813 is hexadecimal 4D65. Missing/invalid proc files fail closed.
test -r /proc/net/tcp
awk '$2 ~ /:4D65$/ && $4 == "0A" {print "BMC_CHECK:occupied"; exit 1}' /proc/net/tcp
if test -e /proc/net/tcp6; then
 test -r /proc/net/tcp6
 awk '$2 ~ /:4D65$/ && $4 == "0A" {print "BMC_CHECK:occupied"; exit 1}' /proc/net/tcp6
fi
'''


def preflight_script(action):
    return CAPABILITIES + (PORT_FREE if action=='enable' else '')


def preflight(remote, action):
    remote.run(COMMON+preflight_script(action))


SNAPSHOT_BODY = r'''
echo "BOOT $(cat /proc/sys/kernel/random/boot_id)"
echo "ARCH $(uname -m)"
echo "UID $(id -u)"
echo "SPACE $(df -Pk /tmp | tail -1 | awk '{print $4}')"
for p in $(pids); do
 echo "TARGET $p $(identity "$p")"
 printf 'CWD '; readlink /proc/$p/cwd
printf 'ARGS '; LC_ALL=C awk 'BEGIN {RS="\0"} {printf "%s ",$0} END {print ""}' /proc/$p/cmdline
 preload=$(LC_ALL=C awk 'BEGIN {RS="\0"}
  /^LD_/ {
    count++
    if ($0 ~ /^LD_PRELOAD=\/tmp\/bmc-mleak-[0-9a-f]{24}\/libmleak\.so$/) managed=$0
  }
  END {if (count==0) print ""; else if (count==1 && managed!="") print managed; else print "unsupported"}' /proc/$p/environ)
 printf 'PRELOAD %s\n' "$preload"
 case "$preload" in LD_PRELOAD=*)
   lib=${preload#LD_PRELOAD=}
   if test -f "$lib" && test ! -L "$lib"; then
     resolved=$(readlink -f "$lib")
     inode=$(stat -c %i "$lib")
     awk -v file="$resolved" -v ino="$inode" '
       $6==file {if (NF!=6 || $5!=ino) exit 1; found=1}
       END {if (found) print "RESOLVED " file}' /proc/$p/maps
   fi;;
 esac
 printf 'MLEAK '; grep '/libmleak.so' /proc/$p/maps | awk '{print $NF}' | sort -u; echo
done
for e in /proc/[0-9]*/exe; do
 x=${e#/proc/}; p=${x%/exe}; n=$(readlink "$e" 2>/dev/null) || continue
 case "$n" in /usr/local/bin/*) [ "$n" = /usr/local/bin/IPMIMain ] || echo "OTHER $p $(identity "$p" 2>/dev/null) $n";; esac
done
'''


def mapping_name(mapped, resolved, logical):
    # Accept only the board-resolved path of this exact session file.
    if (mapped == resolved and re.fullmatch(r'/tmp/bmc-mleak-[a-f0-9]{24}/libmleak\.so', logical)
            and resolved.endswith(logical[4:])):
        return logical
    return mapped


def snapshot(remote, *, observe=False):
    text = remote.run(COMMON + ('' if observe else 'no_sol\n') + SNAPSHOT_BODY)
    return parse_snapshot(text)


def parse_snapshot(text):
    result = dict(target=[], other=[], preload=[], mleak=[])
    for line in text.splitlines():
        key, _, value = line.partition(' ')
        if key in ('BOOT', 'ARCH', 'UID', 'SPACE', 'ARGS', 'CWD', 'ENVHASH', 'RESOLVED'):
            result[key.lower()] = value.strip()
        elif key == 'TARGET':
            fields = value.split()
            if len(fields)!=2 or not all(s.isdigit() for s in fields):
                raise ValueError('进程身份格式异常')
            result['target'].append(fields)
        elif key == 'OTHER':
            result['other'].append(value)
        elif key in ('PRELOAD', 'MLEAK'):
            result[key.lower()].append(value.strip())
        elif line.startswith('LD_') or line.startswith('/'):
            raise ValueError('不支持的多项预加载配置')
    if (not re.fullmatch(r'[a-f0-9-]{36}',result.get('boot',''))
            or result.get('arch') not in ('armv7l','armv6l') or result.get('uid')!='0'
            or not re.fullmatch(r'[0-9]{1,20}',result.get('space',''))
            or int(result['space'])<16384 or len(result['target'])>1):
        raise ValueError('设备架构、权限、空间或目标进程数量不符合要求')
    if len(result['preload'])==1 and result['preload'][0].startswith('LD_PRELOAD='):
        logical=result['preload'][0].split('=',1)[1]
        if result['mleak'] and result['mleak']!=['']:
            if not result.get('resolved') or result['mleak']!=[result['resolved']]:
                raise ValueError('无法核对运行库文件与进程映射')
            result['mleak']=[mapping_name(m,result['resolved'],logical) for m in result['mleak']]
            if result['mleak']!=[logical] or not result['resolved'].endswith(logical[4:]):
                raise ValueError('运行库路径与设备解析结果不一致')
    return result


RUNTIME=(EXE,'/etc/init.d/ipmistack')+tuple('/lib/arm-linux-gnueabi/'+name for name in
    ('libdl.so.2','libpthread.so.0','libc.so.6','ld-linux.so.3'))


def read_files(expected,runtime=RUNTIME):
    if set(expected)!=set(runtime) and not (len(expected)==1 and
            re.fullmatch(r'/tmp/bmc-mleak-[0-9a-f]{24}/libmleak\.so',next(iter(expected)))):
        raise ValueError('校验文件范围不符合设备适配器')
    if not all(isinstance(d,str) and re.fullmatch('[0-9a-f]{64}',d) for d in expected.values()):
        raise ValueError('兼容清单摘要无效')
    return """set -eu
export PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
for file in """+' '.join(expected)+"""; do
 test -f "$file"
 case "$file" in /tmp/*) test ! -L "$file";; esac
 size=$(wc -c < "$file")
 test "$size" -gt 0 && test "$size" -le 16777216 || exit 1
 printf 'BMC1 %d\\n' "$size"
 cat "$file"
done
"""


def compatible(remote, record):
    expected=record['manifest'].get('runtime_hashes')
    if not isinstance(expected,dict) or set(expected)!=set(RUNTIME):
        raise ValueError('此构建缺少完整的 AMI IPMIMain 兼容清单')
    read_files(expected)
    return remote.verify_files(expected)


def check_profile(snap, state, action):
    if not snap['target']:
        if action!='restore' or not state.get('original'):
            raise ValueError('IPMIMain 不在运行；仅允许带原始快照的显式恢复')
        return
    if not re.fullmatch(r'/[a-zA-Z0-9_./-]*',snap.get('cwd','')) or '..' in snap['cwd'].split('/'):
        raise ValueError('原进程工作目录不支持')
    if snap.get('args')!=EXE+' --daemonize --reg-with-procmgr':
        raise ValueError('启动参数与支持的固定方案不一致')
    if state.get('original'):
        allowed=state['remote']+'/libmleak.so'
        if snap['mleak'] not in ([allowed],['']) or snap['preload'] not in (['LD_PRELOAD='+allowed],['']):
            raise ValueError('存在非本任务预加载库，已阻止操作')
    elif snap['preload']!=[''] or snap['mleak']!=['']:
        raise ValueError('原始服务已有预加载配置，不能覆盖')


def same_identity(a,b):
    return all(a.get(k)==b.get(k) for k in ('boot','target','args','preload','mleak','cwd'))


def checked_stamp(remote,path):
    stamp=remote.run(COMMON+'file_stamp '+path+'\n').strip()
    if not re.fullmatch(r'[0-9]+:[0-9]+:[0-9]+:[0-9 .:+-]{19,48}',stamp):
        raise ValueError('文件标识读取失败')
    return stamp


def verify_session_files(remote,work,action,before):
    root=work['remote']
    if not re.fullmatch(r'/tmp/bmc-mleak-[a-f0-9]{24}',root):
        raise ValueError('会话路径无效')
    env=root+'/original.environ'
    stamp=checked_stamp(remote,env)
    if action=='enable':
        remote.run(COMMON+'same_environment '+env+' /proc/'+before['target'][0][0]+'/environ\n')
        work['environment_stamp']=stamp
    elif work.get('environment_stamp')!=stamp:
        raise ValueError('原始环境文件标识变化或旧会话缺少校验记录')
    guards="test \"$(file_stamp "+env+")\" = '"+stamp+"'\n"
    if action!='restore':
        lib=root+'/libmleak.so'
        lib_stamp=checked_stamp(remote,lib)
        remote.verify_files({lib:work['hashes']['libmleak.so']})
        guards+="test \"$(file_stamp "+lib+")\" = '"+lib_stamp+"'\n"
    return guards


def transition_script(snap, action, remote_dir, guards, cwd='/'):
    # All fragments originate in validated snapshots or server-generated identifiers.
    script=COMMON+preflight_script(action)+'test \"$(wc -c < '+remote_dir+'/original.environ)\" -le 16384\n'+'test -d '+remote_dir+' && test ! -L '+remote_dir+'\ntest -f '+remote_dir+'/original.environ && test ! -L '+remote_dir+'/original.environ\n'+'test "$(cat /proc/sys/kernel/random/boot_id)" = '+snap['boot']+'\n'
    script+=guards
    # Here-doc expansion is data, never re-parsed as a delimiter or shell syntax.
    # Keep the private environment off argv; no producer pipeline can mask failure.
    script+='launch=$(environment_script '+remote_dir+'/original.environ)\n/bin/sh -s <<BMC_MLEAK_ENV_CHECK\n$launch\nBMC_MLEAK_ENV_CHECK\n'
    if snap['target']:
        pid,start=snap['target'][0]
        script+='test "$(pids)" = '+pid+'\ntest "$(identity '+pid+')" = '+start+'\n'
        script+='no_sol\ntest "$(identity '+pid+')" = '+start+'\nkill -HUP '+pid+'\n'
        script+='i=0; while test "$i" -lt 25; do test -z "$(pids)" && break; sleep 1; i=$((i+1)); done\n'
    script+='test -z "$(pids)"\n'
    script+='cd '+cwd+'\n'
    launch=''
    if action!='restore':
        launch='export MLEAK_WEB=1 MLEAK_WEB_ADDR=127.0.0.1 MLEAK_WEB_PORT=19813 MLEAK_POINTER_MODE=shadow MLEAK_QUIET=1 MLEAK_WEB_SAMPLE_INTERVAL_SEC=10 MLEAK_HISTORY_FILE='+remote_dir+'/history.json LD_PRELOAD='+remote_dir+'/libmleak.so; '
    script+='/bin/sh -s >>'+remote_dir+'/startup.log 2>&1 <<BMC_MLEAK_ENV_START\n$launch\n'+launch+'exec '+EXE+' --daemonize --reg-with-procmgr </dev/null\nBMC_MLEAK_ENV_START\n'
    script+='sleep 3\ntest -n "$(pids)"\n'
    return script

