#!/bin/bash
set -eu
tool="$(realpath "$(dirname "$0")")/bmc_coredump"
work=$(mktemp -d)
echo "$work"
cd "$work"
gcc -g -x c -o demo - <<'C'
int main(void) { volatile int *p = 0; return *p; }
C
gdb -nx -batch -ex run -ex 'generate-core-file core.1' ./demo
cat > ssh <<'SH'
#!/bin/bash
set -eu
command="${!#}"
[[ "$command" == *"cat "* || "$command" == *"stat "* ]]
exec sh -c "$command"
SH
chmod +x ssh
export PATH="$work:$PATH"
"$tool" collect mock --core "$work/core.1"
test "$(stat -c %Y core.1)" = "$(stat -c %Y CoreDump_*/core)"
tar tzf *.tar.gz > contents
grep '/rootfs/.*/demo$' contents
grep '/rootfs/.*libc.*so' contents
grep 'main (' */analysis/gdb.txt
grep -E "Yes.*libc" */analysis/gdb.txt
(cd */ && sha256sum -c SHA256SUMS)
if "$tool" collect mock --core "$work/demo"; then exit 1; fi
mkdir degraded
cd degraded
echo invalid > invalid.so
rc=0
"$tool" collect mock --core "$work/core.1" --lib "$PWD/invalid.so" || rc=$?
test "$rc" = 2
grep 'main (' */analysis/gdb.txt
grep invalid.so */manifest.json
cd "$work"
mkdir project replay
cp demo project/demo_unstripped
strip -p demo
cd replay
"$tool" collect mock --core "$work/core.1" --project ../project
grep 'main .*<stdin>:1' CoreDump_*/analysis/gdb.txt
mkdir offline
cd offline
"$tool" analyze "$(dirname "$(echo ../CoreDump_*/core)")" --project ../../project
grep 'main .*<stdin>:1' CoreDump_*/analysis/gdb.txt
mkdir mismatch
cd mismatch
gcc -g -x c -o demo_unstripped - <<'C'
int main(void) {return 7;}
C
"$tool" analyze "$(dirname "$(echo ../../CoreDump_*/core)")" --project .
test ! -d CoreDump_*/symbols
