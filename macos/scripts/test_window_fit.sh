#!/bin/bash
# WindowFit.swift（bugs-0.3.9.2 N8：主窗口恢复到超出屏幕的位置）几何判断的单元测试：只编 WindowFit.swift + 下面的用例，
# Shell.mainWindow 用替身（用例不碰真窗口）。跑法：bash macos/scripts/test_window_fit.sh；需要 Command Line Tools 的 swiftc。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-window-fit.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
mkdir -p "$OUT"
cat >"$OUT/stub.swift" <<'STUB'
import AppKit
@MainActor enum Shell { static var mainWindow: NSWindow? { nil } }
STUB
cat >"$OUT/main.swift" <<'MAIN'
import AppKit
var failures = 0
func check(_ ok: Bool, _ name: String) { print(ok ? "ok   \(name)" : "FAIL \(name)"); if !ok { failures += 1 } }
let minSize = CGSize(width: 900, height: 600)
// 本机实测：1280×832 点的屏，菜单栏 33、Dock 在底下 → 可见区 (0,70) 1280×729
let small = CGRect(x: 0, y: 70, width: 1280, height: 729)

// 报告里的落点：左上 (138,55)、1200×800（AppKit 坐标原点在左下：y = 832 - 55 - 800 = -23）→ 右、下都超出
let f = WindowFit.fitted(CGRect(x: 138, y: -23, width: 1200, height: 800), visible: small, minSize: minSize)
check(f != nil, "超出屏幕的窗口要挪")
if let f {
  check(small.contains(f), "挪完整个在可见区里")
  check(f.width == 1200 && f.height == 729, "宽放得下就保留，高缩到可见区高度")
  check(abs(f.midX - small.midX) <= 1 && abs(f.midY - small.midY) <= 1, "在可见区居中")
}
check(WindowFit.fitted(CGRect(x: 20, y: 80, width: 1180, height: 700), visible: small, minSize: minSize) == nil, "整个在可见区里：不动")
check(WindowFit.fitted(CGRect(x: 0, y: 70, width: 1280, height: 729), visible: small, minSize: minSize) == nil, "正好贴满可见区：不动")
check(WindowFit.fitted(CGRect(x: 0.5, y: 69.5, width: 1280, height: 729), visible: small, minSize: minSize) == nil, "差不到 1 pt：不动")

// 上次在外接大屏上、现在只剩笔记本屏：整个在屏外 → 回到主屏可见区，大小按放得下缩
let big = CGRect(x: 2000, y: 100, width: 1600, height: 1000)
let screen = WindowFit.bestVisible(for: big, screens: [small], main: small)
check(screen == small, "和哪块屏都不重叠：用主屏")
if let g = WindowFit.fitted(big, visible: screen, minSize: minSize) {
  check(small.contains(g) && g.width == 1280 && g.height == 729, "缩到可见区大小并放进来")
} else { check(false, "屏外窗口要挪") }

// 两块屏：窗口主要在右边那块上 → 按右边那块收
let right = CGRect(x: 1280, y: 0, width: 1920, height: 1050)
let straddle = CGRect(x: 1200, y: 100, width: 1200, height: 800)
check(WindowFit.bestVisible(for: straddle, screens: [small, right], main: small) == right, "跨两块屏：选重叠多的那块")
if let h = WindowFit.fitted(straddle, visible: right, minSize: minSize) {
  check(right.contains(h) && h.size == straddle.size, "放得下就不改大小，只挪进来")
} else { check(false, "跨屏窗口要挪") }

// 可见区比最小尺寸还小：以可见区为准，不能更大
let tiny = CGRect(x: 0, y: 0, width: 800, height: 500)
if let t = WindowFit.fitted(CGRect(x: -50, y: 0, width: 1200, height: 800), visible: tiny, minSize: minSize) {
  check(tiny.contains(t), "屏比最小尺寸小：按屏的大小")
} else { check(false, "小屏也要挪") }

print(failures == 0 ? "全部通过" : "\(failures) 处失败")
exit(failures == 0 ? 0 : 1)
MAIN
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 build_app.sh：遮掉 CLT 里重复的 modulemap
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
swiftc -O -swift-version 5 ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/run" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/stub.swift" --stub "$OUT/main.swift" Sources/PamMac/WindowFit.swift) "$OUT/stub.swift" "$OUT/main.swift"
"$OUT/run"
