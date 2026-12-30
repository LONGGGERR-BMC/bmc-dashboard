#!/bin/bash
set -eu
tool="$(realpath "$(dirname "$0")")/bmc_coredump"
project=$(realpath "$1")
gdb=$(realpath "$2")
image="$project/workspace/Build/output/ImageTree/usr/local"
work=$(mktemp -d "$PWD/spx.XXXXXXXX")
echo "$work"
cd "$work"
"$tool" build-symbols "$image/bin/IPMIMain" --rebuild "$project" \
    --lib "$image/bin/MCTPMain" --lib "$image/bin/MCTPApp" \
    --lib "$image/lib/libmctp.so.13.5.0" --lib "$image/lib/libmctppcie.so.13.9.0"
for name in IPMIMain MCTPMain MCTPApp libmctp.so.13.5.0 libmctppcie.so.13.9.0; do
    func=main
    case "$name" in
        libmctp.so*) func=MCTP_NCSICalculateCheckSum ;;
        libmctppcie*) func=PCIeResetCheck ;;
    esac
    file=$(realpath Symbols_*/"$name")
    "$gdb" -nx -batch -ex 'set auto-load off' -ex "file $file" -ex "info line $func" > "$name.log"
    grep -E '^Line [0-9]+ of ".*\.c"' "$name.log"
done
