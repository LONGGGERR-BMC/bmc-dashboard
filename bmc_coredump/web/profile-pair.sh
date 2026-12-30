#!/bin/sh
# Install a regular copy as control in each registered service directory.
set -efu
cd "${0%/*}"
[ -x ./normal ] && [ -x ./mleak ] || exit 1
read -r port < port
case "$port" in ''|*[!0-9]*) exit 1;; esac
[ "$port" -gt 0 ] && [ "$port" -le 65535 ] || exit 1
current() {
    mode= pid=
    for profile in normal mleak; do
        [ -s "$profile.pid" ] || continue
        [ -z "$mode" ] || return 1
        pid=$(cat "$profile.pid") || return 1
        case "$pid" in ''|*[!0-9]*) return 1;; esac
        mode=$profile
    done
    [ -n "$mode" ]
}
case "$1" in
    status)
        current
        [ "$mode" = mleak ] || port=0
        printf '%s %s %s\n' "$mode" "$pid" "$port";;
    restart)
        case "$2" in normal|mleak) ;; *) exit 1;; esac
        current
        [ "$pid" = "$3" ] && [ "$mode" = "$4" ] || exit 1
        "./$mode" stop
        [ ! -d "/proc/$pid" ] || exit 1
        [ ! -s normal.pid ] && [ ! -s mleak.pid ] || exit 1
        "./$2" start;;
    *) exit 1;;
esac
