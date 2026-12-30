#!/bin/sh
# Focused regression for code-review findings.
set -u

ROOT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
BUILD_DIR="$ROOT_DIR/build/host"
TEST_DIR="$ROOT_DIR/build/host/review_tests"
WORK_DIR="/tmp/mleak_review_regression"
RESULT_DIR="/tmp/mleak_review_regression/results"
LIB="$BUILD_DIR/lib/libmleak.so"
PORT_REALLOC=18091
PORT_METADATA=18092
PORT_ESCAPE=18093
PORT_FORK=18094
PORT_CONCURRENCY=18095
PORT_THREAD=18096
TARGET_BIN="$ROOT_DIR/build/host/review_tests/regression_web"
WAIT_LIMIT=30
WAIT_SLEEP=0.2
PASS_COUNT=0
FAIL_COUNT=0
BLOCK_COUNT=0
OWN_PIDS=''

mkdir -p "$TEST_DIR" "$WORK_DIR" "$RESULT_DIR"
rm -rf "$WORK_DIR"/*
: > "$WORK_DIR/review.log"

cleanup()
{
    if [ -n "${TARGET_PID:-}" ] && [ "$TARGET_PID" != "0" ]; then
        kill "$TARGET_PID" 2>/dev/null || true
    fi
    # Shell variable intentionally holds a list; each entry is a PID recorded by
    # this script. This is not process-name matching.
    for iPid in $OWN_PIDS; do
        kill "$iPid" 2>/dev/null || true
    done
    rm -f /tmp/mleak_review_*.stop 2>/dev/null || true
}
trap cleanup EXIT INT TERM

record_pid()
{
    OWN_PIDS="$OWN_PIDS $1"
}

pass()
{
    echo "PASS: $1" | tee -a "$WORK_DIR/review.log"
    PASS_COUNT=$((PASS_COUNT + 1))
}

fail()
{
    echo "FAIL: $1" | tee -a "$WORK_DIR/review.log"
    FAIL_COUNT=$((FAIL_COUNT + 1))
}

blocked()
{
    echo "BLOCKED: $1" | tee -a "$WORK_DIR/review.log"
    BLOCK_COUNT=$((BLOCK_COUNT + 1))
}

port_busy()
{
    iPort=$1
    netstat -tln 2>/dev/null | grep -Eq ":$iPort[[:space:]]"
}

start_target()
{
    iPort=$1
    iMode=$2
    iExtra=${3:-}

    if port_busy "$iPort"; then
        blocked "$iMode port $iPort occupied"
        return 1
    fi

    LD_PRELOAD="$LIB" \
    MLEAK_WEB=1 \
    MLEAK_WEB_ADDR=127.0.0.1 \
    MLEAK_WEB_PORT="$iPort" \
    MLEAK_QUIET=1 \
    "$TARGET_BIN" "$iMode" "$iPort" $iExtra \
        > "$WORK_DIR/${iMode}_${iPort}.log" 2>&1 &
    TARGET_PID=$!
    record_pid "$TARGET_PID"

    iWait=0
    while [ "$iWait" -lt "$WAIT_LIMIT" ]; do
        if curl -fsS --max-time 1 "http://127.0.0.1:$iPort/api/stats" \
            > "$WORK_DIR/${iMode}_stats.json" 2>/dev/null; then
            return 0
        fi
        kill -0 "$TARGET_PID" 2>/dev/null || break
        sleep "$WAIT_SLEEP"
        iWait=$((iWait + 1))
    done
    return 1
}

stop_target()
{
    if [ -n "${TARGET_PID:-}" ] && [ "$TARGET_PID" != "0" ]; then
        kill "$TARGET_PID" 2>/dev/null || true
        iWait=0
        while kill -0 "$TARGET_PID" 2>/dev/null && [ "$iWait" -lt 10 ]; do
            sleep "$WAIT_SLEEP"
            iWait=$((iWait + 1))
        done
    fi
    TARGET_PID=""
}

test_overflow()
{
    LD_PRELOAD="$LIB" "$TEST_DIR/regression_overflow" \
        > "$WORK_DIR/overflow.log" 2>&1
    if [ "$?" -eq 0 ] && grep -q 'failures=0' "$WORK_DIR/overflow.log"; then
        pass "huge allocation overflow checks"
    else
        fail "huge allocation overflow checks"
    fi
}

test_concurrent_init()
{
    LD_PRELOAD="$LIB" "$TEST_DIR/regression_concurrent_init" \
        > "$WORK_DIR/concurrent_init.log" 2>&1
    if [ "$?" -eq 0 ] && grep -q 'failures=0' "$WORK_DIR/concurrent_init.log"; then
        pass "concurrent initialization"
    else
        fail "concurrent initialization"
    fi
}

test_realloc_dual_attribution()
{
    if ! start_target "$PORT_REALLOC" churn; then
        fail "realloc target startup"
        stop_target
        return
    fi

    if curl -fsS --max-time 5 "http://127.0.0.1:$PORT_REALLOC/api/blocks" \
        > "$WORK_DIR/realloc_blocks.json"; then
        result=$(python3 - "$WORK_DIR/realloc_blocks.json" <<'PY'
import json, sys
try:
    d=json.load(open(sys.argv[1], encoding='utf-8'))
    rows=d.get('blocks', [])
    print('OK' if any('last_realloc_func' in r and 'last_realloc_time' in r for r in rows) else 'MISSING_FIELDS')
except Exception as exc:
    print('BAD_JSON ' + repr(exc))
PY
)
        if [ "$result" = "OK" ]; then
            pass "realloc dual attribution API fields"
        else
            fail "realloc dual attribution API fields ($result)"
        fi
    else
        fail "realloc /api/blocks request"
    fi
    stop_target
}

test_metadata_snapshot()
{
    if ! start_target "$PORT_METADATA" churn; then
        fail "metadata target startup"
        stop_target
        return
    fi

    for iRound in 1 2 3 4 5; do
        if ! curl -fsS --max-time 5 "http://127.0.0.1:$PORT_METADATA/api/blocks" \
            > "$WORK_DIR/metadata_$iRound.json"; then
            fail "metadata snapshot $iRound request"
            break
        fi
        result=$(python3 - "$WORK_DIR/metadata_$iRound.json" <<'PY'
import json, sys
try:
    d=json.load(open(sys.argv[1], encoding='utf-8'))
    rows=d.get('blocks', [])
    total=d.get('total')
    shown=d.get('shown')
    truncated=int(d.get('truncated', 0))
    if len(rows)==shown and total>=shown and (truncated == (total > shown)):
        print('OK')
    else:
        print('MISMATCH total=%s shown=%s truncated=%s rows=%s' %
              (total, shown, truncated, len(rows)))
except Exception as exc:
    print('BAD_JSON ' + repr(exc))
PY
)
        if [ "$result" != "OK" ]; then
            fail "metadata snapshot $iRound ($result)"
            break
        fi
        pass "metadata snapshot $iRound"
    done
    pass "repeated blocks snapshot consistency"
    stop_target
}

test_json_escape()
{
    ESCAPE_DIR="$WORK_DIR/path\"quote"
    TARGET="$ESCAPE_DIR/regression_web"
    mkdir -p "$ESCAPE_DIR"
    cp "$TEST_DIR/regression_web" "$TARGET"

    LD_PRELOAD="$LIB" \
    MLEAK_WEB=1 MLEAK_WEB_ADDR=127.0.0.1 MLEAK_WEB_PORT=$PORT_ESCAPE MLEAK_QUIET=1 \
    "$TARGET" churn "$PORT_ESCAPE" > "$WORK_DIR/escape.log" 2>&1 &
    TARGET_PID=$!
    record_pid "$TARGET_PID"

    iWait=0
    while [ "$iWait" -lt "$WAIT_LIMIT" ]; do
        if curl -fsS --max-time 1 "http://127.0.0.1:$PORT_ESCAPE/api/blocks" \
            > "$WORK_DIR/escape_blocks.json" 2>/dev/null; then
            break
        fi
        kill -0 "$TARGET_PID" 2>/dev/null || break
        sleep "$WAIT_SLEEP"
        iWait=$((iWait + 1))
    done

    result=$(python3 - "$WORK_DIR/escape_blocks.json" <<'PY'
import json, sys
try:
    d=json.load(open(sys.argv[1], encoding='utf-8'))
    print('OK' if any('quote' in r.get('module', '') for r in d.get('blocks', [])) else 'NO_PATH')
except Exception as exc:
    print('BAD_JSON ' + repr(exc))
PY
)
    if [ "$result" = "OK" ]; then
        pass "JSON escaping for quoted module path"
    else
        fail "JSON escaping for quoted module path ($result)"
    fi
    stop_target
}

test_fork_web_restart()
{
    CHILD_PID_FILE="$WORK_DIR/fork_child.pid"
    : > "$CHILD_PID_FILE"

    if ! start_target "$PORT_FORK" fork "$CHILD_PID_FILE"; then
        fail "fork target startup"
        stop_target
        return
    fi

    # Parent exits in fork mode. The child must still expose a monitor.
    iWait=0
    while [ "$iWait" -lt "$WAIT_LIMIT" ]; do
        if curl -fsS --max-time 1 "http://127.0.0.1:$PORT_FORK/api/stats" \
            > "$WORK_DIR/fork_stats.json" 2>/dev/null; then
            break
        fi
        sleep "$WAIT_SLEEP"
        iWait=$((iWait + 1))
    done
    if curl -fsS --max-time 2 "http://127.0.0.1:$PORT_FORK/api/stats" \
        > /dev/null; then
        pass "fork child Web restart"
    else
        fail "fork child Web restart"
    fi
    # The parent may already be gone. The child writes its exact PID so cleanup
    # never needs process-name matching or listener introspection.
    CHILD_PID=$(head -1 "$CHILD_PID_FILE" 2>/dev/null)
    if [ -n "$CHILD_PID" ]; then
        record_pid "$CHILD_PID"
    fi
    stop_target
}

test_web_concurrency()
{
    TARGET_BIN="$TEST_DIR/regression_web"
    if ! start_target "$PORT_CONCURRENCY" churn; then
        fail "web concurrency target startup"
        stop_target
        return
    fi

    # Three clients connect but never send a full request. The old synchronous
    # accept loop would block behind them; the poll state machine must keep
    # serving a fourth client.
    iClient=0
    while [ "$iClient" -lt 3 ]; do
        python3 -S - "$PORT_CONCURRENCY" <<'PYEOF' &
import socket, sys, time
try:
    s = socket.create_connection(("127.0.0.1", int(sys.argv[1])), timeout=2)
    time.sleep(5)
    s.close()
except Exception:
    pass
PYEOF
        record_pid "$!"
        iClient=$((iClient + 1))
    done
    sleep 0.4

    if curl -fsS --max-time 2 "http://127.0.0.1:$PORT_CONCURRENCY/api/stats" \
        > "$WORK_DIR/concurrency_stats.json" 2>/dev/null; then
        pass "slow clients do not block Web loop"
    else
        fail "slow clients do not block Web loop"
    fi
    stop_target
}

test_thread_attr()
{
    TARGET_BIN="$TEST_DIR/regression_thread_attr"
    if ! start_target "$PORT_THREAD" thread_attr; then
        fail "thread attribution target startup"
        stop_target
        return
    fi

    curl -fsS --max-time 5 "http://127.0.0.1:$PORT_THREAD/api/blocks" \
        > "$WORK_DIR/thread_blocks.json" 2>/dev/null || true

    THREAD_OK=$(python3 - "$WORK_DIR/thread_blocks.json" <<'PY'
import json, sys
try:
    d = json.load(open(sys.argv[1], encoding="utf-8"))
    rows = [r for r in d.get("blocks", []) if r.get("size") == 2223]
    if not rows:
        print("NO_TARGET_BLOCK")
        raise SystemExit(0)
    r = rows[0]
    required = ("tid", "thread", "last_realloc_tid", "last_realloc_thread",
                "func", "module", "time", "last_realloc_func",
                "last_realloc_module", "last_realloc_time", "realloc_count")
    missing = [k for k in required if k not in r]
    if missing:
        print("MISSING " + ",".join(missing))
    elif (int(r["tid"]) > 0 and int(r["last_realloc_tid"]) > 0
          and r["thread"] and r["last_realloc_thread"]
          and r["func"] and r["module"] and int(r["realloc_count"]) >= 1):
        print("OK")
    else:
        print("BAD_FIELDS")
except Exception as exc:
    print("BAD_JSON " + repr(exc))
PY
)
    if [ "$THREAD_OK" = "OK" ]; then
        pass "thread attribution API fields"
    else
        fail "thread attribution API fields: $THREAD_OK"
    fi
    stop_target
}

test_shadow_pointer()
{
    LOG_FILE="$WORK_DIR/shadow_pointer.log"

    LD_PRELOAD="$LIB" \
    MLEAK_POINTER_MODE=shadow \
    MLEAK_QUIET=1 \
        "$TEST_DIR/regression_shadow_pointer" > "$LOG_FILE" 2>&1
    iRc=$?

    if [ "$iRc" -ne 0 ]; then
        fail "shadow pointer identity target exit: $iRc"
        sed -n '1,5p' "$LOG_FILE"
        return
    fi
    if ! grep -qF "shadow pointer identity ok" "$LOG_FILE"; then
        fail "shadow pointer identity was not confirmed"
        return
    fi
    pass "shadow mode keeps the real malloc pointer"
}

test_uds_session()
{
    UDS_LOG="$WORK_DIR/uds_session.log"
    HARNESS_ITER=30
    UDS_OK=""

    for iMode in control shadow_ignore header_ignore; do
        UDS_RAW="$WORK_DIR/uds_session_$iMode.log"
        case "$iMode" in
            control)
                env -u LD_PRELOAD -u MLEAK_POINTER_MODE -u MLEAK_UNTRACKED_FREE \
                    HARNESS_ITER=30 "$TEST_DIR/uds_session_harness" \
                    > "$UDS_RAW" 2>&1
                ;;
            shadow_ignore)
                LD_PRELOAD="$LIB" MLEAK_POINTER_MODE=shadow \
                    MLEAK_UNTRACKED_FREE=ignore MLEAK_QUIET=1 \
                    HARNESS_ITER=30 "$TEST_DIR/uds_session_harness" \
                    > "$UDS_RAW" 2>&1
                ;;
            header_ignore)
                LD_PRELOAD="$LIB" MLEAK_UNTRACKED_FREE=ignore MLEAK_QUIET=1 \
                    HARNESS_ITER=30 "$TEST_DIR/uds_session_harness" \
                    > "$UDS_RAW" 2>&1
                ;;
        esac
        UDS_OK=$(grep -oE 'sessions=[0-9]+ failed=[0-9]+' "$UDS_RAW" | head -1)
        if [ "$UDS_OK" = "sessions=40 failed=0" ]; then
            pass "uds session works in $iMode mode"
        else
            fail "uds session in $iMode mode: $UDS_OK"
        fi
    done
}

test_untracked_free_policy()
{
    LOG_FILE="$WORK_DIR/untracked_free.log"

    LD_PRELOAD="$LIB" \
    MLEAK_UNTRACKED_FREE=ignore \
    MLEAK_QUIET=1 \
        "$TEST_DIR/regression_untracked_free" > "$LOG_FILE" 2>&1
    iRc=$?

    if [ "$iRc" -ne 0 ]; then
        fail "untracked free policy target exit: $iRc"
        return
    fi
    if ! grep -qF "free on interior pointer, ignored" "$LOG_FILE"; then
        fail "interior free was not reported"
        return
    fi
    if ! grep -qF "free on untracked pointer, ignored" "$LOG_FILE"; then
        fail "untracked free was not reported"
        return
    fi
    pass "untracked and interior free are ignored in diagnostic mode"
}

test_history_persistence()
{
    iPort=18097
    HIST_FILE="$WORK_DIR/history_persist.json"

    if port_busy "$iPort"; then
        blocked "history persistence port $iPort occupied"
        return
    fi

    : > "$HIST_FILE"
    TARGET_BIN="$TEST_DIR/regression_web"
    LD_PRELOAD="$LIB" \
    MLEAK_WEB=1 \
    MLEAK_WEB_ADDR=127.0.0.1 \
    MLEAK_WEB_PORT="$iPort" \
    MLEAK_WEB_SAMPLE_INTERVAL_SEC=1 \
    MLEAK_WEB_LONG_INTERVAL_SEC=2 \
    MLEAK_HISTORY_FILE="$HIST_FILE" \
    MLEAK_QUIET=1 \
        "$TARGET_BIN" churn "$iPort" > "$WORK_DIR/history_persist_1.log" 2>&1 &
    TARGET_PID=$!
    record_pid "$TARGET_PID"

    iWait=0
    while [ "$iWait" -lt "$WAIT_LIMIT" ]; do
        if curl -fsS --max-time 1 "http://127.0.0.1:$iPort/api/stats" \
            > /dev/null 2>&1; then
            break
        fi
        sleep "$WAIT_SLEEP"
        iWait=$((iWait + 1))
    done

    sleep 5
    curl -fsS --max-time 5 "http://127.0.0.1:$iPort/api/history" \
        > "$WORK_DIR/history_persist_before.json" 2>/dev/null || true
    stop_target

    LD_PRELOAD="$LIB" \
    MLEAK_WEB=1 \
    MLEAK_WEB_ADDR=127.0.0.1 \
    MLEAK_WEB_PORT="$iPort" \
    MLEAK_WEB_SAMPLE_INTERVAL_SEC=1 \
    MLEAK_WEB_LONG_INTERVAL_SEC=2 \
    MLEAK_HISTORY_FILE="$HIST_FILE" \
    MLEAK_QUIET=1 \
        "$TARGET_BIN" churn "$iPort" > "$WORK_DIR/history_persist_2.log" 2>&1 &
    TARGET_PID=$!
    record_pid "$TARGET_PID"

    iWait=0
    while [ "$iWait" -lt "$WAIT_LIMIT" ]; do
        if curl -fsS --max-time 1 "http://127.0.0.1:$iPort/api/stats" \
            > /dev/null 2>&1; then
            break
        fi
        sleep "$WAIT_SLEEP"
        iWait=$((iWait + 1))
    done

    curl -fsS --max-time 5 "http://127.0.0.1:$iPort/api/history" \
        > "$WORK_DIR/history_persist_after.json" 2>/dev/null || true

    PERSIST_OK=$(python3 - "$HIST_FILE" "$WORK_DIR/history_persist_after.json" <<'PY'
import json, os, sys
try:
    if not os.path.exists(sys.argv[1]) or os.path.getsize(sys.argv[1]) == 0:
        print("NO_FILE")
        raise SystemExit(0)
    d = json.load(open(sys.argv[2], encoding="utf-8"))
    if not isinstance(d.get("long_interval"), int):
        print("NO_LONG_INTERVAL")
        raise SystemExit(0)
    if 1 > len(d.get("long_leak", [])):
        print("NO_LONG_DATA")
        raise SystemExit(0)
    print("OK")
except Exception as exc:
    print("BAD " + repr(exc)[:120])
PY
)
    if [ "$PERSIST_OK" = "OK" ]; then
        pass "history persists across restart"
    else
        fail "history persists across restart: $PERSIST_OK"
    fi
    stop_target
}

if [ ! -x "$LIB" ]; then
    echo "ERROR: host library not found: $LIB" >&2
    exit 2
fi

echo "building review targets..." | tee -a "$WORK_DIR/review.log"
CC=${CC:-gcc}
gcc -std=gnu99 -Wall -Wextra -I"$ROOT_DIR" \
    -o "$TEST_DIR/regression_web" "$ROOT_DIR/tests/regression_web.c" \
    "$LIB" -ldl -lpthread || exit 2
gcc -std=gnu99 -Wall -Wextra \
    -o "$TEST_DIR/regression_overflow" "$ROOT_DIR/tests/regression_overflow.c" || exit 2
gcc -std=gnu99 -Wall -Wextra \
    -o "$TEST_DIR/regression_concurrent_init" "$ROOT_DIR/tests/regression_concurrent_init.c" \
    -lpthread || exit 2
gcc -std=gnu99 -Wall -Wextra -D_GNU_SOURCE \
    -o "$TEST_DIR/regression_thread_attr" "$ROOT_DIR/tests/regression_thread_attr.c" \
    -lpthread || exit 2
gcc -std=gnu99 -Wall -Wextra \
    -o "$TEST_DIR/regression_untracked_free" "$ROOT_DIR/tests/regression_untracked_free.c" || exit 2
gcc -std=gnu99 -Wall -Wextra \
    -o "$TEST_DIR/uds_session_harness" "$ROOT_DIR/tests/uds_session_harness.c" -lpthread || exit 2
gcc -std=gnu99 -Wall -Wextra \
    -o "$TEST_DIR/regression_shadow_pointer" "$ROOT_DIR/tests/regression_shadow_pointer.c" || exit 2
test_overflow
test_concurrent_init
test_realloc_dual_attribution
test_metadata_snapshot
test_json_escape
test_fork_web_restart
test_web_concurrency
test_thread_attr
test_shadow_pointer
test_untracked_free_policy
test_uds_session
test_history_persistence

echo "===== review regression: $PASS_COUNT passed, $FAIL_COUNT failed, $BLOCK_COUNT blocked ====="
[ "$FAIL_COUNT" -eq 0 ] && [ "$BLOCK_COUNT" -eq 0 ]
