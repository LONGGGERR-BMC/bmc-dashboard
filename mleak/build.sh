#!/bin/sh
# build.sh - simple build entry for mleak.
#
# Usage:
#   ./build.sh                     build host products in build/
#   ./build.sh host                same as above
#   ./build.sh arm                 build ARM products in build/arm/
#   ./build.sh arm-lib             build ARM libmleak.so and libmleak.a
#   ./build.sh arm-ci              build ARM compile-in libmleak.a
#   ./build.sh clean [target]      clean host / arm / arm-ci / all
#   ./build.sh info                show toolchain and output paths
#
# Environment:
#   HOST_CC                        default: gcc
#   ARM_CC                         default: /tmp/armcc/.../arm-soft-linux-gnueabi-gcc
#   BUILD_DIR                      override the host output directory
#
# Examples:
#   ./build.sh host -j4
#   ./build.sh arm -j4
#   ARM_CC=/path/to/arm-gcc ./build.sh arm
#   ./build.sh clean all

set -eu

ROOT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$ROOT_DIR"

HOST_CC=${HOST_CC:-gcc}
ARM_CC=${ARM_CC:-/tmp/armcc/arm-soft-linux-gnueabi/bin/arm-soft-linux-gnueabi-gcc}
HOST_BUILD_DIR=${BUILD_DIR:-build/host}
ARM_BUILD_DIR=${ARM_BUILD_DIR:-build/arm}
ARM_CI_BUILD_DIR=${ARM_CI_BUILD_DIR:-build/arm_ci}

usage()
{
    sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'
}

require_arm_cc()
{
    if [ ! -x "$ARM_CC" ]; then
        echo "ERROR: ARM compiler not found or not executable: $ARM_CC" >&2
        echo "Set ARM_CC=/path/to/arm-soft-linux-gnueabi-gcc and retry." >&2
        exit 2
    fi
}

build_host()
{
    make BUILD_DIR="$HOST_BUILD_DIR" CC="$HOST_CC" all "$@"
}

build_arm()
{
    require_arm_cc
    make BUILD_DIR="$ARM_BUILD_DIR" CC="$ARM_CC" all "$@"
}

build_arm_lib()
{
    require_arm_cc
    make BUILD_DIR="$ARM_BUILD_DIR" CC="$ARM_CC" \
        "$ARM_BUILD_DIR/lib/libmleak.so" \
        "$ARM_BUILD_DIR/lib/libmleak.a" "$@"
}

build_arm_ci()
{
    require_arm_cc
    make BUILD_DIR="$ARM_CI_BUILD_DIR" CC="$ARM_CC" \
        CFLAGS="-DMLEAK_COMPILE_IN=1 -O2 -g -fPIC -Wall -fno-builtin-malloc -fno-builtin-calloc -fno-builtin-realloc -fno-builtin-free" \
        "$ARM_CI_BUILD_DIR/lib/libmleak.a" "$@"
}

clean_targets()
{
    clean_target=${1:-host}
    case "$clean_target" in
        host)
            make BUILD_DIR="$HOST_BUILD_DIR" clean
            ;;
        arm)
            make BUILD_DIR="$ARM_BUILD_DIR" clean
            ;;
        arm-ci)
            make BUILD_DIR="$ARM_CI_BUILD_DIR" clean
            ;;
        all)
            make BUILD_DIR="$HOST_BUILD_DIR" clean
            make BUILD_DIR="$ARM_BUILD_DIR" clean
            make BUILD_DIR="$ARM_CI_BUILD_DIR" clean
            ;;
        *)
            echo "ERROR: unknown clean target: $clean_target" >&2
            echo "Use: host, arm, arm-ci or all" >&2
            exit 2
            ;;
    esac
}

show_info()
{
    echo "ROOT_DIR       = $ROOT_DIR"
    echo "HOST_CC        = $HOST_CC"
    echo "ARM_CC         = $ARM_CC"
    echo "HOST_BUILD_DIR = $HOST_BUILD_DIR"
    echo "ARM_BUILD_DIR  = $ARM_BUILD_DIR"
    echo "ARM_CI_DIR     = $ARM_CI_BUILD_DIR"
}

command=${1:-host}
if [ $# -gt 0 ]; then
    shift
fi

case "$command" in
    host)
        build_host "$@"
        ;;
    arm)
        build_arm "$@"
        ;;
    arm-lib)
        build_arm_lib "$@"
        ;;
    arm-ci)
        build_arm_ci "$@"
        ;;
    clean)
        clean_targets "$@"
        ;;
    info)
        show_info
        ;;
    help|-h|--help)
        usage
        ;;
    *)
        echo "ERROR: unknown command: $command" >&2
        usage >&2
        exit 2
        ;;
esac
