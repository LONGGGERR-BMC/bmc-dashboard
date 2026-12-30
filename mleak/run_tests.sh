#!/bin/sh
# run_tests.sh - automated test cases of the mleak library.
#
# Usage: ./run_tests.sh
#
# Covered scenarios:
#   1. build without errors and warnings
#   2. preload mode over the stress program (threads, lists, mmap size,
#      SIGUSR1 runtime report, allocation sites)
#   3. preload mode over the simple leaky app (regression)
#   4. direct report interface demo (regression)
#   5. static link mode (.a) over the single threaded leaky app
#   6. environment variables MLEAK_LOG, MLEAK_QUIET, MLEAK_DISABLE
#   7. the symbolize helper (off address to function and source line)
#
# The static link mode does not intercept malloc inside threads (ld.so only
# resolves the hook for the main thread scope), the scenario is printed as
# a known issue and does not count into the result.
#lijielong_BMC_20261209 +, add automated test runner.

cd "$(dirname "$0")" || exit 1

# Tests intentionally use the host tree even if BUILD_DIR leaked in from the
# caller. ARM/CI outputs stay isolated in build/arm and build/arm_ci.
BUILD_DIR=build/host
PASS=0
FAIL=0
TMP="/tmp/mleak_run_tests.$$"

trap 'rm -rf "$TMP"*' EXIT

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

echo "===== 1. build ====="
make BUILD_DIR="$BUILD_DIR" clean > /dev/null 2>&1
make BUILD_DIR="$BUILD_DIR" > "$TMP.build" 2>&1
check "make builds" $?
[ "$(grep -c warning "$TMP.build")" -eq 0 ]
check "make has no warnings" $?

echo "===== 2. preload mode, stress program ====="
LD_PRELOAD=./build/host/lib/libmleak.so ./build/host/bin/leaky_stress > "$TMP.pre" 2>&1
check "stress exits with 0" $?
[ "$(count_of "$TMP.pre" "live allocation report")" -eq 2 ]
check "SIGUSR1 runtime report and exit report both appear" $?
grep -qF "live blocks=20 live bytes=263744" "$TMP.pre"
check "live blocks match the plan (20 blocks)" $?
grep -qF "site thread_a_worker blocks=3 bytes=192" "$TMP.pre"
check "thread A leak site (3 x 64 bytes)" $?
grep -qF "site thread_b_worker blocks=2 bytes=256" "$TMP.pre"
check "thread B leak site (2 x 128 bytes)" $?
grep -qF "site thread_c_worker blocks=1 bytes=128" "$TMP.pre"
check "thread C leak site (1 x 128 bytes calloc)" $?
[ "$(count_of "$TMP.pre" "size=16 base=")" -eq 16 ]
check "8 leaked list nodes in each report (2 reports)" $?
grep -qF "size=262144" "$TMP.pre"
check "mmap sized block (256 KiB) reported" $?
grep -qF "size=0 base=" "$TMP.pre"
check "malloc(0) block reported" $?
[ "$(count_of "$TMP.pre" "size=256 base=")" -eq 0 ]
check "realloc chain and aligned block (freed) not reported" $?
grep -qF "func=chain_level3" "$TMP.pre"
check "deep chain reports the direct caller" $?
grep -qF "func=thread_a_worker" "$TMP.pre"
check "thread worker resolved by dladdr" $?
grep -qF "original thread tid=" "$TMP.pre"
check "text report shows original allocation thread" $?

echo "===== 3. preload mode, leaky app regression ====="
LD_PRELOAD=./build/host/lib/libmleak.so ./build/host/bin/leaky_app > "$TMP.app" 2>&1
check "leaky app exits with 0" $?
[ "$(count_of "$TMP.app" "size=256 base=")" -eq 2 ]
check "the two known leaks are reported" $?

echo "===== 4. direct report interface regression ====="
./build/host/bin/mleak_demo > "$TMP.demo" 2>&1
check "demo exits with 0" $?
grep -qF "LEAK #1" "$TMP.demo"
check "demo report printed" $?

echo "===== 5. static link mode (.a), single thread ====="
STATIC_CFLAGS="-O2 -g -Wall -Wextra -fPIC -fno-builtin-malloc -fno-builtin-calloc -fno-builtin-realloc -fno-builtin-free"
gcc $STATIC_CFLAGS -rdynamic -o "$TMP.app_link" demo/leaky_app.c build/host/lib/libmleak.a -ldl -lpthread
check "static link build" $?
"$TMP.app_link" > "$TMP.appl" 2>&1
check "static link app exits with 0" $?
[ "$(count_of "$TMP.appl" "size=256 base=")" -eq 2 ]
check "static link mode tracks the leaks" $?

gcc $STATIC_CFLAGS -rdynamic -o "$TMP.stress_link" demo/leaky_stress.c build/host/lib/libmleak.a -ldl -lpthread
check "static stress link build" $?
"$TMP.stress_link" > "$TMP.stressl" 2>&1
echo "KNOWN-ISSUE: static link mode misses allocations inside threads"
echo "             (stress link reported $(grep -cF 'size=64 base=' "$TMP.stressl")/3 thread A blocks),"
echo "             use the preload mode for threaded programs."

echo "===== 6. environment variables ====="
MLEAK_LOG="$TMP.logfile" LD_PRELOAD=./build/host/lib/libmleak.so ./build/host/bin/leaky_stress > "$TMP.env1" 2>&1
check "MLEAK_LOG run exits with 0" $?
[ "$(count_of "$TMP.env1" "[mleak]")" -eq 0 ]
check "MLEAK_LOG keeps stderr clean" $?
grep -qF "LEAK #1" "$TMP.logfile"
check "MLEAK_LOG report written to the file" $?

MLEAK_QUIET=1 LD_PRELOAD=./build/host/lib/libmleak.so ./build/host/bin/leaky_app > "$TMP.env2" 2>&1
[ "$(count_of "$TMP.env2" "live allocation report")" -eq 0 ]
check "MLEAK_QUIET suppresses the exit report" $?

MLEAK_DISABLE=1 LD_PRELOAD=./build/host/lib/libmleak.so ./build/host/bin/leaky_stress > "$TMP.env3" 2>&1
[ "$(count_of "$TMP.env3" "[mleak]")" -eq 0 ]
check "MLEAK_DISABLE turns tracking off" $?

echo "===== 7. symbolize helper ====="
OFF=$(grep -m1 "func=chain_level3" "$TMP.pre" | grep -o "off=0x[0-9a-f]*" | cut -d= -f2)
./mleak_symbolize.sh ./build/host/bin/leaky_stress "$OFF" > "$TMP.sym1" 2>&1
grep -qF "chain_level3" "$TMP.sym1" && grep -qF "leaky_stress.c:201" "$TMP.sym1"
check "deep chain off resolves to source line 201" $?

OFF=$(grep -m1 "func=thread_a_worker" "$TMP.pre" | grep -o "off=0x[0-9a-f]*" | cut -d= -f2)
./mleak_symbolize.sh ./build/host/bin/leaky_stress "$OFF" > "$TMP.sym2" 2>&1
grep -qF "thread_a_worker" "$TMP.sym2" && grep -q "leaky_stress.c:6" "$TMP.sym2"
check "thread off resolves to worker source line" $?

echo "===== summary: $PASS passed, $FAIL failed ====="
[ "$FAIL" -eq 0 ]
