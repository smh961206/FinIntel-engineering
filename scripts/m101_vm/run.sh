#!/bin/bash
# 仅为 ADR-050 合成实验构建临时只读来宾。无宿主目录挂入容器或虚拟机。
set -euo pipefail
umask 077
cd "$(dirname "$0")"
kernel=/Applications/Docker.app/Contents/Resources/linuxkit/kernel
expected=d6c74ff0bba899bc61041a8e9e000d1afec947bead096085a0af673051725d6c
[[ $(shasum -a 256 "$kernel" | cut -d' ' -f1) == "$expected" ]] || { echo '内核版本未核对'; exit 1; }
work=$(mktemp -d "${TMPDIR:-/tmp}/m101-vm.XXXXXXXX")
trap 'python3 -c "import shutil,sys; shutil.rmtree(sys.argv[1])" "$work"' EXIT
lld="$(rustc --print sysroot)/lib/rustlib/aarch64-apple-darwin/bin/rust-lld"
case "${1:-normal}" in
    normal|focus) flag=-DTEST_NORMAL ;;
    switch) flag=-DTEST_SWITCH ;;
    *) exit 2 ;;
esac
clang "$flag" --target=aarch64-linux-gnu -ffreestanding -fno-stack-protector -Os -Wall -Werror -c init.c -o "$work/init.o"
"$lld" -flavor gnu -static -e _start "$work/init.o" -o "$work/init"
docker run --pull=never --rm -i --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges --tmpfs /tmp:rw,noexec,nosuid,size=32m,mode=1777 \
  --entrypoint /bin/sh finintel-collector:linux-arm64 -ec '
  mkdir -p /tmp/root/dev
  cat >/tmp/root/init
  chmod 755 /tmp/root/init
  truncate -s 16M /tmp/root.img
  /sbin/mke2fs -t ext4 -F -q -m 0 -O ^has_journal -d /tmp/root /tmp/root.img
  cat /tmp/root.img' < "$work/init" > "$work/root.img"
[[ $(stat -f %z "$work/root.img") == 16777216 ]]
swiftc -parse-as-library Console.swift -o "$work/console"
printf '%s\n' '<plist version="1.0"><dict><key>com.apple.security.virtualization</key><true/></dict></plist>' > "$work/vm.plist"
codesign --force --sign - --entitlements "$work/vm.plist" "$work/console"
"$work/console" "$kernel" "$work/root.img" "${1:-normal}"
