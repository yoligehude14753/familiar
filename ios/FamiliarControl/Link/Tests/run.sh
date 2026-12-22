#!/bin/bash
# 接通层纯逻辑单测（状态机、文案、配对文件、镜像校验和续传换源、回环包对调）：swiftc 编成一个 Mac 可执行文件跑，不联网、不要 Xcode。
# 跑法：bash ios/FamiliarControl/Link/Tests/run.sh；需要 Command Line Tools 的 swiftc。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="${TMPDIR:-/tmp}/pam-test-ctl-link"
mkdir -p "$OUT"
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 ios/scripts/test_familiarkit.sh：遮掉 CLT 里重复的 modulemap
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
# 只编平台无关的那几份（其余的要 UIKit / NetworkExtension）
SRC=(LinkState.swift LinkCopy.swift LinkPairingFile.swift LinkDiskImage.swift ../../FamiliarTunnel/LoopbackPacket.swift Tests/main.swift Tests/disk_image_tests.swift)
swiftc -swift-version 5 ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/run" "${SRC[@]}"
"$OUT/run"
