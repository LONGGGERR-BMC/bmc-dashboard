#!/bin/sh
# Run in a fresh directory and keep all evidence for review.
set -eu
ulimit -c 0
cd "$(dirname "$0")/.."
out=$(mktemp -d)
echo "$out"
make -s BUILD_DIR="$out" "$out/lib/libmleak.so"
cc -Wall -Wextra -fno-builtin tests/regression_startup.c -o "$out/startup"
cc -ffunction-sections -fdata-sections -Wl,--gc-sections tests/regression_history_save.c -pthread -o "$out/save"
cd "$out"
failed=0
for disabled in 0 1; do
for mode in header shadow; do
    status=0
    MLEAK_DISABLE="$disabled" MLEAK_QUIET=1 MLEAK_WEB=0 MLEAK_POINTER_MODE="$mode" LD_PRELOAD="$out/lib/libmleak.so" ./startup || status=$?
    echo "disabled=$disabled $mode startup status=$status"
    if [ "$status" != 0 ]; then failed=1; fi
done
done
status=0
./save || status=$?
echo "history status=$status"
if [ "$status" != 0 ]; then failed=1; fi
exit "$failed"
