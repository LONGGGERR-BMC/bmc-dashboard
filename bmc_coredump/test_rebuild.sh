#!/bin/bash
set -eu
tool="$(realpath "$(dirname "$0")")/bmc_coredump"
original=$(realpath "$1")
project=$(realpath "$2")
gdb=$(realpath "$3")
work=$(mktemp -d "$PWD/replay.XXXXXXXX")
echo "$work"
cd "$work"
"$tool" analyze "$original" --rebuild "$project" --gdb "$gdb"
result=$(dirname "$(echo CoreDump_*/core)")
cmp "$original/core" "$result/core"
grep 'kill_main .*procps/kill.c:265' "$result/analysis/gdb.txt"
grep 'pid = 23511' "$result/analysis/gdb.txt"
grep 'kill(pid, signo)' "$result/analysis/gdb.txt"
(cd "$result" && sha256sum -c SHA256SUMS)
mkdir wrong
cp -r "$original/rootfs" wrong/
cp "$original/manifest.json" "$original/core" wrong/
python3 - <<'PY'
from elftools.elf.elffile import ELFFile
with open('wrong/rootfs/usr/bin/busybox','r+b') as stream:
    off = ELFFile(stream).get_section_by_name('.text')['sh_offset']
    stream.seek(off)
    value = stream.read(1)[0]
    stream.seek(off)
    stream.write(bytes([value ^ 1]))
PY
cd wrong
rc=0
"$tool" analyze . --rebuild "$project" --gdb "$gdb" || rc=$?
test "$rc" = 2
grep '校验失败' CoreDump_*/analysis/report.md
test ! -e CoreDump_*/symbols/main.elf
