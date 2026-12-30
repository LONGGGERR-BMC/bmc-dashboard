#!/bin/sh
# Local registry owned by the firmware administrator. No network listener.
set -efu
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
fail() { printf '%s\n' "$1"; exit 0; }
if [ "$#" = 1 ] && [ "$1" = --protocol ]; then echo 2; exit 0; fi
if [ "$#" = 3 ] && [ -n "${BMC_SERVICE:-}" ]; then
    set -- "$BMC_SERVICE" "$@"
fi
[ "$#" = 4 ] || fail invalid
name=$1 action=$2 old=$3 birth=$4
case "$name" in ''|[!a-zA-Z0-9_]*|*[!a-zA-Z0-9_.-]*) fail invalid;; esac
case "$action" in status|enable|restore|restart) ;; *) fail invalid;; esac
control=/etc/bmc-services/$name/control
[ -x "$control" ] || fail unregistered
cd "${control%/*}" || fail unregistered
control=./control
lock=/run/bmc-service.lock
mkdir "$lock" 2>/dev/null || fail busy
trap 'rmdir "$lock"' EXIT
inspect() {
    row=$("$control" status </dev/null) || return 1
    set -- $row
    [ "$#" = 3 ] || return 1
    mode=$1 pid=$2 port=$3
    case "$pid$port" in *[!0-9]*) return 1;; esac
    [ "$pid" -gt 1 ] || return 1
    case "$mode" in
      normal) [ "$port" = 0 ] || return 1;;
      mleak) [ "$port" -ge 1 ] && [ "$port" -le 65535 ] || return 1;;
      *) return 1;;
    esac
    read -r comm < "/proc/$pid/comm" || return 1
    [ "$comm" = "$name" ] || return 1
    tick=$(awk '{print $22}' "/proc/$pid/stat") || return 1
    case "$tick" in ''|*[!0-9]*) return 1;; esac
}
inspect || fail unknown
[ "$pid:$tick" = "$old:$birth" ] || fail stale
case "$action" in
  enable) [ "$mode" = normal ] || fail conflict; next=mleak;;
  restore) [ "$mode" = mleak ] || fail conflict; next=normal;;
  restart) next=$mode;;
esac
if [ "$action" != status ]; then
    "$control" restart "$next" "$pid" "$mode" </dev/null >/dev/null || fail uncertain
    inspect || fail uncertain
    [ "$mode" = "$next" ] && [ "$pid:$tick" != "$old:$birth" ] || fail uncertain
fi
printf '%s %s %s %s\n' "$mode" "$pid" "$tick" "$port"
