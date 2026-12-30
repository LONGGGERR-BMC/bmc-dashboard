#!/bin/sh
set -eu
ulimit -c 0
cd "$(dirname "$0")/.."
out=$(mktemp -d)
echo "$out"
make -s BUILD_DIR="$out" "$out/lib/libmleak.so"
cc -Wall -Wextra -rdynamic -pthread tests/regression_owner.c -o "$out/owner"
for mode in header shadow; do
    MLEAK_WEB=0 MLEAK_QUIET=1 MLEAK_UNTRACKED_FREE=ignore MLEAK_POINTER_MODE="$mode" \
        LD_PRELOAD="$out/lib/libmleak.so" "$out/owner" 2>"$out/$mode.log"
    grep 'interior pointer, ignored:.*owner_size=8388608' "$out/$mode.log"
done
