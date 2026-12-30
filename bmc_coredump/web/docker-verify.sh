#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$(realpath "$0")")"
./dashboard verify
# Supply exactly the manifest set, never include host data or other packages.
for version in 20.04 22.04 24.04; do
  tag="bmc-dashboard-test:$version"
  if [[ ${1:-} != --offline ]]; then
    { cut -c67- SHA256SUMS; echo SHA256SUMS; } | tar --no-recursion -cf - -T - |
      docker build --build-arg UBUNTU="$version" -t "$tag" -f Dockerfile.verify -
  fi
  docker run --pull=never --network=none --read-only --tmpfs /tmp:rw,exec,size=384m,mode=1777 \
    --cap-drop=ALL --security-opt=no-new-privileges --cpus=1 --memory=768m --pids-limit=128 \
    "$tag" bash -ec 'echo "$1  SHA256SUMS" | sha256sum -c -; mkdir -p "$HOME"; ./dashboard prepare; python3 -IB smoke.py' _ "$(sha256sum SHA256SUMS|cut -d' ' -f1)"
done
