#!/bin/bash
# 自动化授权门（AutomationGate.swift）的测试：认目标 App、执行前和执行中发现在等系统授权框；授权状态用假的读法：和测试主程序一起 swiftc 编译后运行。
# 跑法：bash macos/scripts/test_automation_gate.sh；需要 Xcode 命令行工具里的 swiftc。不发 AppleEvent、不弹授权框。
set -e
cd "$(dirname "$0")/.."
out="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-automation-gate.XXXXXX")"; trap 'rm -rf "$out"' EXIT
mkdir -p "$out"
cp scripts/test_automation_gate.swift "$out/main.swift"
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 build_app.sh：遮掉 CLT 里重复的 modulemap
  : >"$out/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$out/empty.modulemap" >"$out/vfs.yaml"
  ARGS+=(-vfsoverlay "$out/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$out/vfs.yaml")
fi
swiftc -O "${ARGS[@]}" -o "$out/run" $(python3 -I scripts/lib/swift_deps.py --stub "$out/main.swift" Sources/PamMac/ScreenModel.swift Sources/PamMac/L.swift Sources/PamMac/AutomationGate.swift) "$out/main.swift"
"$out/run"
