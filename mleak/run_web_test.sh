#!/bin/sh
# run_web_test.sh - automated test cases of the web monitor.
#
# Usage: ./run_web_test.sh
#
# Covered scenarios:
#   1. build
#   1b. self check of web_app under LD_PRELOAD
#   2. MLEAK_WEB=1 serves /api/stats with the exact live numbers
#   3a. port already in use: the process survives, failure log is throttled
#   3b. MLEAK_WEB unset: no listener
#   4. /api/blocks lists the kept blocks with their callers
#   5. 1200 blocks: the list caps at 1000 rows and marks truncated
#   6. a client that sends nothing only stalls one connection
#   7. / serves the monitor page with canvas, both APIs and the interval
#
# The tests pin a dedicated port through MLEAK_WEB_PORT: the default 8080 is
# often taken by other services on a developer machine and would make the
# results depend on the environment.
#lijielong_BMC_20261209 +, add test runner of the web monitor.

cd "$(dirname "$0")" || exit 1

# Tests intentionally use the host tree even if BUILD_DIR leaked in from the
# caller. ARM/CI outputs stay isolated elsewhere.
BUILD_DIR=build/host
PASS=0
FAIL=0
TMP="/tmp/mleak_run_web.$$"
WEB_ADDR="127.0.0.1"
WEB_PORT="18099"
APP_PID=""
TRACKED_PIDS=""

proc_alive()
{
    iPid=$1
    [ -n "$iPid" ] || return 1
    [ -d "/proc/$iPid" ] || return 1
    ! grep -Eq '^State:[[:space:]]*Z' "/proc/$iPid/status" 2>/dev/null
}

stop_pid()
{
    iPid=$1
    [ -n "$iPid" ] || return 0
    if proc_alive "$iPid"; then
        kill "$iPid" 2>/dev/null || true
    fi
    iWait=0
    while proc_alive "$iPid" && [ "$iWait" -lt 20 ]; do
        sleep 0.1
        iWait=$((iWait + 1))
    done
    if proc_alive "$iPid"; then
        kill -9 "$iPid" 2>/dev/null || true
    fi
    wait "$iPid" 2>/dev/null || true
}

cleanup()
{
    for iPid in $APP_PID $NOPID $STUCK $HOLDER $TRACKED_PIDS; do
        stop_pid "$iPid"
    done
    rm -rf "$TMP"*
}
trap cleanup EXIT INT TERM

check()
{
    if [ "$2" -eq 0 ]; then
        echo "PASS: $1"
        PASS=$((PASS + 1))
    else
        echo "FAIL: $1"
        FAIL=$((FAIL + 1))
    fi
}

# A missing evidence file must not be mistaken for "zero occurrences".
count_of()  # count_of <file> <fixed string>
{
    if [ ! -f "$1" ]; then
        echo -1
        return
    fi
    grep -cF "$2" "$1" 2>/dev/null || true
}

start_app()  # start_app <kept blocks> [sample interval]
{
    iSampleSec=${2:-10}
    HIST_FILE="$TMP.history"
    : > "$HIST_FILE"
    LD_PRELOAD=./$BUILD_DIR/lib/libmleak.so MLEAK_WEB=1 MLEAK_WEB_PORT="$WEB_PORT" MLEAK_WEB_SAMPLE_INTERVAL_SEC="$iSampleSec" MLEAK_HISTORY_FILE="$HIST_FILE" ./$BUILD_DIR/bin/web_app "$1" > /dev/null 2> "$TMP.app" &
    APP_PID=$!
    TRACKED_PIDS="$TRACKED_PIDS $APP_PID"
}

wait_app_log()  # wait until the app printed its pid line and Web is listening
{
    i=0
    while [ "$i" -lt 100 ]; do
        grep -q "^web_app pid=" "$TMP.app" 2>/dev/null || {
            sleep 0.2
            i=$((i + 1))
            continue
        }
        if curl -fsS --max-time 1 "http://$WEB_ADDR:$WEB_PORT/api/stats" \
            > /dev/null 2>&1; then
            return 0
        fi
        sleep 0.2
        i=$((i + 1))
    done
    return 1
}

echo "===== 1. build ====="
make BUILD_DIR="$BUILD_DIR" > "$TMP.build" 2>&1
check "make builds" $?
[ "$(grep -c warning "$TMP.build")" -eq 0 ]
check "make has no warnings" $?

command -v curl > /dev/null 2>&1 && command -v python3 > /dev/null 2>&1
check "curl and python3 are available" $?

echo "===== 1b. self check under LD_PRELOAD ====="
LD_PRELOAD=./build/host/lib/libmleak.so ./build/host/bin/web_app 2> "$TMP.selfcheck"
check "self check passes under LD_PRELOAD" $?
grep -q "^selftest ok$" "$TMP.selfcheck"
check "self check prints selftest ok" $?

echo "===== 2. /api/stats ====="
start_app 3
wait_app_log
check "server app started" $?

APP_PID_LOG=$(grep -m1 -o "pid=[0-9]*" "$TMP.app" | cut -d= -f2)
BASE_BLOCKS=$(grep -m1 -o "base_blocks=[0-9]*" "$TMP.app" | cut -d= -f2)
BASE_BYTES=$(grep -m1 -o "base_bytes=[0-9]*" "$TMP.app" | cut -d= -f2)
STATS=$(curl -s --max-time 3 "http://$WEB_ADDR:$WEB_PORT/api/stats")
[ -n "$STATS" ]
check "stats endpoint answers" $?

BIND_CHECK=$(python3 - "$WEB_PORT" <<'PYEOF'
import sys
port = int(sys.argv[1])
needle = "00000000:%04X" % port
try:
    with open("/proc/net/tcp", encoding="ascii") as f:
        for line in f:
            parts = line.split()
            if len(parts) > 3 and parts[1] == needle and parts[3] == "0A":
                print("OK")
                break
        else:
            print("BAD")
except Exception:
    print("BAD")
PYEOF
)
[ "$BIND_CHECK" = "OK" ]
check "default web bind address is 0.0.0.0" $?

JSON_CHECK=$(python3 - "$STATS" "$APP_PID_LOG" "$BASE_BLOCKS" "$BASE_BYTES" <<'PYEOF'
import json, sys
try:
    d = json.loads(sys.argv[1])
    base_blocks = int(sys.argv[3])
    base_bytes = int(sys.argv[4])
    ok = (d["live_blocks"] == base_blocks + 3
          and d["live_bytes"] == base_bytes + 300
          and d["vm_rss_kb"] > 0 and d["vm_size_kb"] > 0
          and d["untracked"] == 0 and d["pid"] == int(sys.argv[2]))
    print("OK" if ok else "BAD " + json.dumps(d))
except Exception:
    print("BAD parse: " + repr(sys.argv[1]))
PYEOF
)
[ "$JSON_CHECK" = "OK" ]
check "stats delta matches the kept blocks (3 x 100 B) and the pid" $?

kill "$APP_PID" 2>/dev/null
wait "$APP_PID" 2>/dev/null
APP_PID=""

echo "===== 3a. port already in use ====="
# -S skips the site packages, so the holder binds at once instead of after a
# slow interpreter startup.
python3 -S - "$WEB_PORT" <<'PYEOF' &
import socket, sys, time
s = socket.socket()
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("127.0.0.1", int(sys.argv[1])))
s.listen(1)
time.sleep(4)
PYEOF
HOLDER=$!
i=0
while [ "$i" -lt 25 ]; do
    ss -ltn 2>/dev/null | grep -q ":$WEB_PORT " && break
    sleep 0.2
    i=$((i + 1))
done
ss -ltn 2>/dev/null | grep -q ":$WEB_PORT "
check "port holder is listening" $?

start_app 1
sleep 2
kill -0 "$APP_PID" 2>/dev/null
check "app survives a busy port" $?

LINES=$(count_of "$TMP.app" "web monitor")
if [ "$LINES" -ge 1 ] && [ "$LINES" -le 3 ]; then
    check "bind failure logged about once per second, not flooding" 0
else
    check "bind failure logged about once per second, not flooding (lines=$LINES)" 1
fi
kill "$APP_PID" 2>/dev/null
wait "$APP_PID" 2>/dev/null
APP_PID=""
kill "$HOLDER" 2>/dev/null
wait "$HOLDER" 2>/dev/null
sleep 0.3

echo "===== 3b. no MLEAK_WEB ====="
LD_PRELOAD=./build/host/lib/libmleak.so MLEAK_WEB_PORT="$WEB_PORT" ./build/host/bin/web_app 1 > /dev/null 2> "$TMP.nolog" &
NOPID=$!
sleep 1
curl -s --max-time 2 "http://$WEB_ADDR:$WEB_PORT/api/stats" > /dev/null 2>&1
[ "$?" -ne 0 ]
check "no listener without MLEAK_WEB" $?
kill "$NOPID" 2>/dev/null

echo "===== 4. /api/blocks ====="
start_app 3
wait_app_log
check "blocks app started" $?

grep "^ptr=" "$TMP.app" | cut -d= -f2 > "$TMP.ptrs"
[ "$(wc -l < "$TMP.ptrs")" -eq 3 ]
check "app printed 3 pointers" $?

BLOCKS=$(curl -s --max-time 3 "http://$WEB_ADDR:$WEB_PORT/api/blocks")
[ -n "$BLOCKS" ]
check "blocks endpoint answers" $?

BLOCKS_CHECK=$(python3 - "$BLOCKS" "$TMP.ptrs" "$(grep -m1 -o 'base_blocks=[0-9]*' "$TMP.app" | cut -d= -f2)" <<'PYEOF'
import json, sys
try:
    d = json.loads(sys.argv[1])
    base_blocks = int(sys.argv[3])
    printed = [l.strip() for l in open(sys.argv[2]) if l.strip()]
    rows = d["blocks"]
    ok = (d["total"] == base_blocks + 3
          and d["shown"] == d["total"]
          and d["truncated"] == 0
          and len(rows) == 3
          and all(b["size"] == 100 for b in rows)
          and all(p in {b["ptr"] for b in rows} for p in printed)
          and all(isinstance(b["func"], str) and isinstance(b["module"], str)
                  and isinstance(b["tid"], int) and isinstance(b["thread"], str)
                  and isinstance(b["last_realloc_tid"], int)
                  and isinstance(b["last_realloc_thread"], str)
                  for b in rows))
    print("OK" if ok else "BAD " + json.dumps(d)[:400])
except Exception:
    print("BAD parse: " + repr(sys.argv[1])[:400])
PYEOF
)
[ "$BLOCKS_CHECK" = "OK" ]
check "blocks list has the 3 kept pointers, sizes and caller fields" $?

kill "$APP_PID" 2>/dev/null
wait "$APP_PID" 2>/dev/null
APP_PID=""

echo "===== 5. block list cap at 1000 rows ====="
start_app 1200
wait_app_log
check "cap app started" $?

curl -s --max-time 10 "http://$WEB_ADDR:$WEB_PORT/api/blocks" > "$TMP.capjson"
CAP_CHECK=$(python3 - "$(grep -m1 -o 'base_blocks=[0-9]*' "$TMP.app" | cut -d= -f2)" "$TMP.capjson" <<'PYEOF'
import json, sys
try:
    base_blocks = int(sys.argv[1])
    with open(sys.argv[2], encoding="utf-8") as f:
        d = json.load(f)
    ok = (d["total"] == base_blocks + 1200
          and d["shown"] == 1000
          and d["truncated"] == 1
          and len(d["blocks"]) == 1000)
    print("OK" if ok else "BAD total=%s shown=%s truncated=%s rows=%s" %
          (d.get("total"), d.get("shown"), d.get("truncated"),
           len(d.get("blocks", []))))
except Exception as exc:
    print("BAD parse: " + repr(exc)[:200])
PYEOF
)
[ "$CAP_CHECK" = "OK" ]
check "1200 blocks are capped to 1000 rows with truncated=1" $?

kill "$APP_PID" 2>/dev/null
wait "$APP_PID" 2>/dev/null
APP_PID=""

echo "===== 6. stuck client recovery ====="
start_app 1
wait_app_log
check "recovery app started" $?

python3 -S - "$WEB_PORT" <<'PYEOF' &
import socket, sys, time
s = socket.socket()
s.connect(("127.0.0.1", int(sys.argv[1])))
time.sleep(7)
PYEOF
STUCK=$!
sleep 1
curl -s --max-time 12 "http://$WEB_ADDR:$WEB_PORT/api/stats" > /dev/null 2>&1
check "stats still answered while one client sends nothing" $?
kill "$APP_PID" 2>/dev/null
wait "$APP_PID" 2>/dev/null
APP_PID=""
kill "$STUCK" 2>/dev/null
wait "$STUCK" 2>/dev/null

echo "===== 7. monitor page ====="
start_app 1
wait_app_log
check "page app started" $?

curl -s --max-time 3 "http://$WEB_ADDR:$WEB_PORT/" > "$TMP.page"
[ -s "$TMP.page" ]
check "page endpoint answers" $?

PAGE_OK=1
grep -q "/api/stats" "$TMP.page" || PAGE_OK=0
grep -q "/api/blocks" "$TMP.page" || PAGE_OK=0
grep -q "/api/history" "$TMP.page" || PAGE_OK=0
grep -q "10000" "$TMP.page" || PAGE_OK=0
[ "$PAGE_OK" -eq 1 ]
check "page has all APIs and the 10 s interval" $?

# Each time window must be split into one leak chart and one RSS chart. A
# chart owns one series and one Y axis, so the old left/right dual-axis view
# cannot be misread.
TREND_OK=1
for iId in trend-recent-leak trend-recent-rss trend-long-leak trend-long-rss; do
    grep -q "id='$iId'" "$TMP.page" || TREND_OK=0
done
grep -q "最近 1 小时" "$TMP.page" || TREND_OK=0
grep -q "最近 3 天" "$TMP.page" || TREND_OK=0
grep -q "每 10 秒采样" "$TMP.page" || TREND_OK=0
grep -q "每 1 分钟聚合" "$TMP.page" || TREND_OK=0
grep -q "未释放字节" "$TMP.page" || TREND_OK=0
grep -q "RSS(kB)" "$TMP.page" || TREND_OK=0
grep -q "Y 轴：未释放字节" "$TMP.page" || TREND_OK=0
grep -q "Y 轴：RSS(kB)" "$TMP.page" || TREND_OK=0
[ "$TREND_OK" -eq 1 ]
check "page splits recent and 3-day trends into single-axis charts" $?

# The chart must look like a report plot: white plot background, explicit
# rotated Chinese axis titles, horizontal grid and sparse vertical time
# labels. The legend stays on the right, outside the data area.
TREND_OK=1
grep -q "report-card" "$TMP.page" || TREND_OK=0
grep -q "report-legend" "$TMP.page" || TREND_OK=0
grep -q "drawAxisTitles" "$TMP.page" || TREND_OK=0
grep -q "drawVerticalTimeLabels" "$TMP.page" || TREND_OK=0
grep -q "rotate(-Math.PI / 2)" "$TMP.page" || TREND_OK=0
grep -q "时间" "$TMP.page" || TREND_OK=0
grep -q "Y 轴：未释放字节" "$TMP.page" || TREND_OK=0
grep -q "#D9D9D9" "$TMP.page" || TREND_OK=0
grep -qi "#1f2937" "$TMP.page" || TREND_OK=0
[ "$TREND_OK" -eq 1 ]
check "page renders spreadsheet-style single-axis trend charts" $?

# Rendering must use one shared single-series function; the old dual-axis
# functions must be gone rather than merely unused.
TREND_OK=1
grep -q "drawSingleTrend" "$TMP.page" || TREND_OK=0
grep -q "bindSingleTrendHover" "$TMP.page" || TREND_OK=0
grep -Eq "drawTrend\(|drawLongTrend\(" "$TMP.page" && TREND_OK=0
grep -q "等待采样数据" "$TMP.page" || TREND_OK=0
[ "$TREND_OK" -eq 1 ]
check "page uses shared single-axis trend renderer" $?

# The sample history must live on the server side so a page reload keeps
# the trend, plus the rate card, the sortable table and a mobile viewport.
PAGE_OK=1
grep -q "/api/history" "$TMP.page" || PAGE_OK=0
grep -q "内存净增长速率" "$TMP.page" || PAGE_OK=0
grep -q "renderBlocks" "$TMP.page" || PAGE_OK=0
grep -q "viewport" "$TMP.page" || PAGE_OK=0
[ "$PAGE_OK" -eq 1 ]
check "page keeps history server side with rate and sortable table" $?

# /api/history must answer valid JSON with the 10 s interval and equal
# length series. The sampler takes the first sample immediately.
sleep 2
HIST_OK=$(python3 -c '
import json,sys,urllib.request
d=json.load(urllib.request.urlopen("http://127.0.0.1:%s/api/history" % sys.argv[1],timeout=3))
ok=(10==d["interval"] and isinstance(d["leak"],list) and isinstance(d["rss"],list)
    and len(d["leak"])==len(d["rss"]) and 1<=len(d["leak"])<=360
    and 10==d.get("recent_interval")
    and isinstance(d.get("recent_leak"),list)
    and isinstance(d.get("recent_rss"),list)
    and isinstance(d.get("recent_times"),list)
    and len(d.get("recent_leak",[]))==len(d.get("recent_rss",[]))
    and len(d.get("recent_leak",[]))==len(d.get("recent_times",[]))
    and 60==d.get("long_interval")
    and isinstance(d.get("long_leak"),list)
    and isinstance(d.get("long_rss"),list)
    and isinstance(d.get("long_times"),list)
    and len(d.get("long_leak",[]))==len(d.get("long_rss",[]))
    and len(d.get("long_leak",[]))==len(d.get("long_times",[]))
    and len(d.get("long_leak",[]))<=4320
    and all(d["recent_times"][i]-d["recent_times"][i-1]==d["interval"]
            for i in range(1,len(d["recent_times"])))
    and all(d["long_times"][i]-d["long_times"][i-1]==d["long_interval"]
            for i in range(1,len(d["long_times"]))))
print("OK" if ok else "BAD keys=%s" % sorted(d.keys()))' "$WEB_PORT" 2>&1)
[ "$HIST_OK" = "OK" ]
check "/api/history serves compatible recent and 3-day fields" $?

# A chunked history response must not join two numeric elements when a 64-row
# output chunk ends. A missing comma makes adjacent samples look like TB/GB.
kill "$APP_PID" 2>/dev/null
wait "$APP_PID" 2>/dev/null
APP_PID=""

CHUNK_HIST="$TMP.chunk-history"
: > "$CHUNK_HIST"
LD_PRELOAD=./$BUILD_DIR/lib/libmleak.so \
MLEAK_WEB=1 \
MLEAK_WEB_PORT="$WEB_PORT" \
MLEAK_WEB_SAMPLE_INTERVAL_SEC=1 \
MLEAK_WEB_LONG_INTERVAL_SEC=2 \
MLEAK_HISTORY_FILE="$CHUNK_HIST" \
MLEAK_QUIET=1 \
./$BUILD_DIR/bin/web_app 1 > /dev/null 2> "$TMP.chunk.app" &
APP_PID=$!
TRACKED_PIDS="$TRACKED_PIDS $APP_PID"

iWait=0
while [ "$iWait" -lt 70 ]; do
    COUNT=$(curl -s --max-time 2 "http://$WEB_ADDR:$WEB_PORT/api/history" | \
        python3 -c 'import json,sys; print(json.load(sys.stdin).get("recent_count",0))' 2>/dev/null || echo 0)
    [ "$COUNT" -gt 64 ] && break
    sleep 1
    iWait=$((iWait + 1))
done

HIST_OK=$(python3 -c '
import json,sys,time,urllib.request
now=int(time.time())
d=json.load(urllib.request.urlopen("http://127.0.0.1:%s/api/history" % sys.argv[1],timeout=3))
t=d["recent_times"]; leak=d["recent_leak"]; rss=d["recent_rss"]
ok=(d["recent_count"]>64
    and len(t)==d["recent_count"] and len(leak)==d["recent_count"] and len(rss)==d["recent_count"]
    and all(isinstance(v,int) and v>=0 for v in t+leak+rss)
    and max(leak)<1000000000
    and max(rss)<100000000
    and min(t)>=now-70
    and max(t)<=now+10
    and max(t)-min(t)<=70)
print("OK" if ok else "BAD count=%s now=%s min_t=%s max_t=%s max_leak=%s max_rss=%s" %
      (d.get("recent_count"),now,min(t,default=0),max(t,default=0),
       max(leak,default=0),max(rss,default=0)))' "$WEB_PORT" 2>&1)
[ "$HIST_OK" = "OK" ]
check "chunked history keeps numeric elements separated" $?

kill "$APP_PID" 2>/dev/null
wait "$APP_PID" 2>/dev/null
APP_PID=""

echo "===== summary: $PASS passed, $FAIL failed ====="
[ "$FAIL" -eq 0 ]
