#!/bin/sh
# mleak_symbolize.sh - resolve a code address of the leak report.
# Usage: ./mleak_symbolize.sh <module> <off-address>
# The off-address is the off= value of the report line, for example:
#   ./mleak_symbolize.sh ./demo/leaky_app 0x1a60bc
#lijielong_BMC_20261209 +, add address resolve helper.

MODULE="$1"
ADDRESS="$2"

if [ $# -ne 2 ]; then
    echo "usage: $0 <module> <off-address>"
    exit 1
fi

if [ ! -f "$MODULE" ]; then
    echo "module not found: $MODULE"
    exit 1
fi

echo "== source =="
# The report prints the return address, the call instruction starts one byte
# earlier, so subtract 1 before asking addr2line.
OFFSET=$(printf '0x%x' $(( ADDRESS - 1 )))
addr2line -f -C -e "$MODULE" "$OFFSET"
