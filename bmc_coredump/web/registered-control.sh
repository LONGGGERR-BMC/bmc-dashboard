#!/bin/sh
set -eu
cd "${0%/*}"
. ./config
inspect() {
 count=0
 for f in /proc/[0-9]*/comm; do
  read -r n < "$f" 2>/dev/null || continue
  [ "$n" = "$NAME" ] || continue
  p=${f%/comm}; pid=${p##*/}
  count=$((count+1))
 done
 [ "$count" = 1 ] || return 1
 tick=$(awk '{print $22}' /proc/$pid/stat)
 mode=normal; port=0
 if grep -q '/libmleak.so' /proc/$pid/maps; then mode=mleak; port=$PORT; fi
}
inspect || exit 1
case "$1" in
 status) echo "$mode $pid $port";;
 restart)
  [ "$pid" = "$3" ] && [ "$mode" = "$4" ] || exit 1
  case "$2" in normal|mleak) ;; *) exit 1;; esac
  if [ "$2" = mleak ] && [ "$mode" = normal ]; then
   hex=$(printf '%04X' "$PORT")
   for net in /proc/net/tcp /proc/net/tcp6; do
    [ -r "$net" ] || continue
    awk -v port=":$hex" '$4=="0A" && $2 ~ (port "$") {exit 1}' "$net" || exit 1
   done
  fi
  old=$pid; birth=$tick
  sh ./normal.sh stop >>operations.log 2>&1
  i=0
  while [ -d "/proc/$old" ]; do
   [ "$(awk '{print $22}' /proc/$old/stat)" = "$birth" ] || break
   i=$((i+1)); [ "$i" -le 8 ] || exit 1
   sleep 1
  done
  count=0
  inspect || true
  [ "$count" = 0 ] || exit 1
  sh "./$2.sh" start >>operations.log 2>&1
  i=0
  stable=
  while :; do
   if inspect && [ "$mode" = "$2" ]; then
    identity="$pid:$tick"
    [ "$stable" != "$identity" ] || break
    stable=$identity
   else
    stable=
   fi
   i=$((i+1)); [ "$i" -le 8 ] || exit 1
   sleep 1
  done
  [ "$mode" = "$2" ] || exit 1;;
 *) exit 1;;
esac
