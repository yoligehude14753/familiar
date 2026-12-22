#!/bin/bash
# 中继配对（RelayPairing.swift）的本机回归测试：固定向量 + URLProtocol 打桩。
# 跑法：bash macos/scripts/test_relay_pairing.sh；需要 Xcode 命令行工具里的 swiftc。不打网络。
set -e
cd "$(dirname "$0")/.."
out="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-relay-pairing.XXXXXX")"; trap 'rm -rf "$out"' EXIT
mkdir -p "$out"
cp scripts/test_relay_pairing.swift "$out/main.swift"
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 build_app.sh：遮掉 CLT 里重复的 modulemap
  : >"$out/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$out/empty.modulemap" >"$out/vfs.yaml"
  ARGS+=(-vfsoverlay "$out/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$out/vfs.yaml")
fi
swiftc -O "${ARGS[@]}" -o "$out/run" $(python3 -I scripts/lib/swift_deps.py --stub "$out/main.swift" Sources/PamMac/RelayPairing.swift) -parse-as-library "$out/main.swift"
"$out/run"
