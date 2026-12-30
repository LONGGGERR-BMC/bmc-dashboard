"""AMI MCTP service lifecycle, using the mctpstack HUP shutdown contract."""
import re
import realdebug_ipmi as ipmi

ID='ami-mctpmain-v1'
NAME='MCTPMain'
PORT=19814
EXE='/usr/local/bin/MCTPMain'
IMPACT='重启 MCTPMain 会暂时中断 MCTP 消息传输，依赖 MCTP 的设备状态与请求可能受影响。仅向目标 PID 发送 HUP，不停止其他进程。异常不自动再次重启，恢复需人工确认。'
ACTIONS=ipmi.ACTIONS
REQUIRED_TOOLS=ipmi.REQUIRED_TOOLS
COMMON=ipmi.COMMON.replace('/usr/local/bin/IPMIMain',EXE)
SNAPSHOT_BODY=ipmi.SNAPSHOT_BODY.replace('/usr/local/bin/IPMIMain',EXE)
PORT_FREE=ipmi.PORT_FREE.replace('19813','19814').replace('4D65','4D66')
RUNTIME=(EXE,'/etc/init.d/mctpstack')+ipmi.RUNTIME[2:]


def preflight_script(action):
    return ipmi.CAPABILITIES+(PORT_FREE if action=='enable' else '')


def preflight(remote,action):
    remote.run(COMMON+preflight_script(action))


def snapshot(remote,*,observe=False):
    return ipmi.parse_snapshot(remote.run(COMMON+SNAPSHOT_BODY))


def read_files(expected):
    return ipmi.read_files(expected,RUNTIME)


def compatible(remote,record):
    expected=record['manifest'].get('runtime_profiles',{}).get(ID)
    if not isinstance(expected,dict) or set(expected)!=set(RUNTIME):
        raise ValueError('此构建缺少 MCTPMain 兼容清单，请重新独立编译 mleak')
    read_files(expected)
    return remote.verify_files(expected)


def check_profile(snap,state,action):
    if not snap['target']:
        if action!='restore' or not state.get('original'):
            raise ValueError('MCTPMain 不在运行；仅允许带原始快照的显式恢复')
        return
    if snap.get('args')!=EXE or snap.get('cwd')!='/':
        raise ValueError('MCTPMain 启动参数或工作目录与 mctpstack 方案不一致')
    if state.get('original'):
        allowed=state['remote']+'/libmleak.so'
        if snap['mleak'] not in ([allowed],['']) or snap['preload'] not in (['LD_PRELOAD='+allowed],['']):
            raise ValueError('存在非本任务预加载库，已阻止操作')
    elif snap['preload']!=[''] or snap['mleak']!=['']:
        raise ValueError('原始服务已有预加载配置，不能覆盖')


same_identity=ipmi.same_identity
verify_session_files=ipmi.verify_session_files


def transition_script(snap,action,remote_dir,guards,cwd='/'):
    script=COMMON+preflight_script(action)
    script+='test "$(wc -c < '+remote_dir+'/original.environ)" -le 16384\n'
    script+='test -d '+remote_dir+' && test ! -L '+remote_dir+'\ntest -f '+remote_dir+'/original.environ && test ! -L '+remote_dir+'/original.environ\n'
    script+='test "$(cat /proc/sys/kernel/random/boot_id)" = '+snap['boot']+'\n'+guards
    script+='launch=$(environment_script '+remote_dir+'/original.environ)\n/bin/sh -s <<BMC_MLEAK_ENV_CHECK\n$launch\nBMC_MLEAK_ENV_CHECK\n'
    if snap['target']:
        pid,start=snap['target'][0]
        script+='test "$(pids)" = '+pid+'\ntest "$(identity '+pid+')" = '+start+'\nkill -HUP '+pid+'\n'
        script+='i=0; while test "$i" -lt 25; do test -z "$(pids)" && break; sleep 1; i=$((i+1)); done\n'
    script+='test -z "$(pids)"\ncd /\n'
    launch=''
    if action!='restore':
        launch='export MLEAK_WEB=1 MLEAK_WEB_ADDR=127.0.0.1 MLEAK_WEB_PORT=19814 MLEAK_POINTER_MODE=shadow MLEAK_QUIET=1 MLEAK_WEB_SAMPLE_INTERVAL_SEC=10 MLEAK_HISTORY_FILE='+remote_dir+'/history.json LD_PRELOAD='+remote_dir+'/libmleak.so; '
    # MCTPMain performs fork/setsid/chdir itself and accepts no daemon flags.
    script+='/bin/sh -s >>'+remote_dir+'/startup.log 2>&1 <<BMC_MLEAK_ENV_START\n$launch\n'+launch+'exec '+EXE+' </dev/null\nBMC_MLEAK_ENV_START\n'
    script+='sleep 3\ntest -n "$(pids)"\n'
    return script
