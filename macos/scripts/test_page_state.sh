#!/bin/bash
# PageState.swift 单元测试：把真实的 PageState.swift + L.swift 和测试 main 一起用 swiftc 编成可执行文件跑（不抄逻辑）。
# 跑：bash macos/scripts/test_page_state.sh；需要：Command Line Tools 的 swiftc。
# 为什么不用 swift test：本机 CLT 的 ManifestAPI 里残留 Swift 5.10 的 PackageDescription.private.swiftinterface（比 6.0.3 的公开接口优先加载），
#   清单链接时找不到 Package.init(swiftLanguageVersions:)；CLT 也不带 XCTest。可用 SwiftPM 的写法见 PR 说明（-Xmanifest -vfsoverlay）。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-page-state.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
mkdir -p "$OUT"
cat >"$OUT/main.swift" <<'TEST'
import Foundation

var failed = 0
func check(_ name: String, _ ok: Bool) {
    print(ok ? "ok   \(name)" : "FAIL \(name)"); if !ok { failed += 1 }
}
let t0 = Date()
func at(_ s: TimeInterval) -> Date { t0.addingTimeInterval(s) }

// 15 s 计时
var a = ConnectAttempt()
check("初始 busy", a.phase(online: true) == .busy)
check("初始离线", a.phase(online: false) == .offline)
check("begin 新开一轮", a.begin(at: at(0)))
check("同一轮再 begin 不重开（连核心 → 加载页面不重新计时）", !a.begin(at: at(10)))
a.tick(at: at(14.9)); check("14.9 s 仍 busy", a.phase(online: true) == .busy)
a.tick(at: at(15)); check("15 s → unreachable", a.phase(online: true) == .unreachable)

// 进入失败态后保持：之后的自动重试（begin / tick / fail）都不回到 busy
a.begin(at: at(20)); a.tick(at: at(20))
check("stuck 后 begin 不回 busy", a.phase(online: true) == .unreachable)
a.fail(at: at(21))
check("stuck 后 fail 不回 busy", a.phase(online: true) == .unreachable)
a.tick(at: at(22))
check("stuck 后 tick 不回 busy", a.phase(online: true) == .unreachable)
for i in 0..<10 { a.begin(at: at(30 + Double(i) * 5)); a.tick(at: at(31 + Double(i) * 5)) }
check("连续多轮自动重试后仍保持", a.phase(online: true) == .unreachable)
check("失败态下离线优先", a.phase(online: false) == .offline)

// 立即重试：回到 busy 并重新计 15 s
a.retry(at: at(100))
check("retry → busy", a.phase(online: true) == .busy)
check("retry 后离线仍优先", a.phase(online: false) == .offline)
a.tick(at: at(114)); check("retry 后 14 s 仍 busy（重新计时）", a.phase(online: true) == .busy)
a.tick(at: at(115)); check("retry 后 15 s → unreachable", a.phase(online: true) == .unreachable)

// 离线优先于所有分支：初始 / busy 中途 / stuck 都返回 offline
var d = ConnectAttempt()
check("初始态离线", d.phase(online: false) == .offline)
d.begin(at: at(0)); d.tick(at: at(5))
check("busy 中途（计时器进行中）离线优先", d.phase(online: false) == .offline)
d.fail(at: at(6)); d.fail(at: at(7))
check("有失败但未 stuck 时离线优先", d.phase(online: false) == .offline)
d.tick(at: at(15))
check("stuck 后离线优先", d.phase(online: false) == .offline)
d.retry(at: at(20))
check("retry 后离线优先", d.phase(online: false) == .offline)

// 3 次失败：「正在连接…」至少显示 3 s
var b = ConnectAttempt()
b.fail(at: at(0)); b.fail(at: at(1)); check("2 次失败仍 busy", b.phase(online: true) == .busy)
b.fail(at: at(2)); check("3 次失败但不满 3 s 仍 busy（连接中至少 3 s）", b.phase(online: true) == .busy)
b.tick(at: at(2.9)); check("2.9 s 仍 busy", b.phase(online: true) == .busy)
b.tick(at: at(3)); check("3 次失败 + 满 3 s → unreachable", b.phase(online: true) == .unreachable)
b.succeed(); check("成功清零", b == ConnectAttempt())
var b2 = ConnectAttempt()
b2.begin(at: at(0)); b2.fail(at: at(4)); b2.fail(at: at(5)); b2.fail(at: at(6))
check("满 3 s 后第 3 次失败立即 unreachable", b2.phase(online: true) == .unreachable)
// 立即重试后快速连续失败：仍先显示 3 s「正在连接…」
b2.retry(at: at(10)); b2.fail(at: at(10.1)); b2.fail(at: at(10.2)); b2.fail(at: at(10.3))
check("retry 后 0.3 s 内连败 3 次仍 busy", b2.phase(online: true) == .busy)
b2.tick(at: at(13)); check("retry 后满 3 s → unreachable", b2.phase(online: true) == .unreachable)
// 单入口 5 s 自动重试：失败计数一直涨、本轮不重开，进入失败态后不会回到 busy（不再 15 s 循环）
var c = ConnectAttempt(); c.begin(at: at(0))
for i in 0..<12 { let t = Double(i) * 5; c.fail(at: at(t + 1)); c.begin(at: at(t + 5)); c.tick(at: at(t + 5)) }
check("单入口自动重试 60 s 全程停在 unreachable", c.phase(online: true) == .unreachable)

// 文案：只看 phase；品牌名 = appTitle；离线无按钮
for f in [PageStateContent.Flow.connect, .pageLoad, .pageFailed] {
    let busy = PageStateContent.make(phase: .busy, flow: f)
    check("busy 文案 \(f)", busy.title == "正在连接…" && busy.button == nil && busy.busy && busy.polite)
    let off = PageStateContent.make(phase: .offline, flow: f)
    check("离线无按钮 \(f)", off.button == nil && !off.busy && off.title == "你现在没有联网，联网后会自动重新连接。")
    let un = PageStateContent.make(phase: .unreachable, flow: f)
    check("连不上带立即重试 \(f)", un.button == "立即重试" && !un.busy && !un.polite && un.title.contains(appTitle))
}
check("连核心措辞", PageStateContent.make(phase: .unreachable, flow: .connect).title == "暂时连不上 \(appTitle)，正在重试。")
check("加载页面措辞", PageStateContent.make(phase: .unreachable, flow: .pageFailed).title == "暂时打不开 \(appTitle)，正在重试。")
check("遮罩与兜底页同一态同文案", PageStateContent.make(phase: .unreachable, flow: .pageLoad) == PageStateContent.make(phase: .unreachable, flow: .pageFailed))

// 播报去重
var n = Announcer()
check("首次播", n.shouldAnnounce("正在连接…"))
check("同文字（兜底页重载 / 遮罩再出现）不播", !n.shouldAnnounce("正在连接…"))
let unreachMsg = PageStateContent.make(phase: .unreachable, flow: .pageFailed).title
check("状态变了播", n.shouldAnnounce(unreachMsg))
check("5 s 重载同文字不播", !n.shouldAnnounce(unreachMsg))
n.reset(); check("加载成功后下次出现重新播", n.shouldAnnounce("正在连接…"))

// 品牌名一律 appTitle，文案中不硬编码 Familiar / Pam
for p in [PagePhase.busy, .unreachable, .offline] {
    for f in [PageStateContent.Flow.connect, .pageLoad, .pageFailed] {
        let c = PageStateContent.make(phase: p, flow: f)
        let hasBrand = c.title.contains("Familiar") || c.title.contains("Pam")
        let usesAppTitle = !hasBrand || c.title.contains(appTitle)
        check("appTitle \(p) \(f)", usesAppTitle)
    }
}

print(failed == 0 ? "ALL PASS" : "\(failed) FAILED")
exit(failed > 0 ? 1 : 0)
TEST
# CLT 里残留的 usr/include/swift/module.modulemap 与 bridging.modulemap 重复定义 SwiftBridging：同 build_app.sh 用 vfsoverlay 遮成空文件
ARGS=()
CLT="$(xcode-select -p)"; STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}\n' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
swiftc -O "${ARGS[@]}" -o "$OUT/run" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/main.swift" Sources/PamMac/PageState.swift Sources/PamMac/L.swift) "$OUT/main.swift"
"$OUT/run"
