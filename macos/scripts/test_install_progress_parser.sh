#!/bin/bash
# InstallProgressParser 回归测试：把实现和测试主程序一起用 swiftc 编译后运行。
# 跑法：bash macos/scripts/test_install_progress_parser.sh
# 需要 Xcode 命令行工具（swiftc）。
set -e
cd "$(dirname "$0")/.."

out="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-install-progress-parser.XXXXXX")"; trap 'rm -rf "$out"' EXIT
mkdir -p "$out"

ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then
  : >"$out/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' \
    "$STALE" "$out/empty.modulemap" >"$out/vfs.yaml"
  ARGS+=(-vfsoverlay "$out/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$out/vfs.yaml")
fi

cp scripts/test_install_progress_parser.swift "$out/main.swift"

swiftc -O "${ARGS[@]}" -o "$out/run" $(python3 -I scripts/lib/swift_deps.py --stub "$out/main.swift" Sources/PamMac/InstallProgressParser.swift) \
 \
  "$out/main.swift"

"$out/run"
