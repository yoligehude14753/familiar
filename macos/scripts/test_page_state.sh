#!/bin/bash
# 核对包内页的三种模式、首启优先级和所有状态转换是否重载文档。
# 跑法：bash macos/scripts/test_page_state.sh。需要 Command Line Tools 的 swiftc。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-page-state.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
cat >"$OUT/main.swift" <<'TEST'
import Foundation

var failed = 0
func check(_ name: String, _ ok: Bool) {
    print(ok ? "ok   \(name)" : "FAIL \(name)"); if !ok { failed += 1 }
}
check("未配置", ShellPageMode(firstOpen: true, hasSession: false) == .firstOpen)
check("首启优先于残留会话", ShellPageMode(firstOpen: true, hasSession: true) == .firstOpen)
check("等待原生恢复", ShellPageMode(firstOpen: false, hasSession: false) == .pending)
check("会话已恢复", ShellPageMode(firstOpen: false, hasSession: true) == .session)

// 行是当前模式，列是下一模式。已进入会话后暂时掉线应保留页面和输入。
let modes: [ShellPageMode] = [.firstOpen, .pending, .session]
let reload = [[false, true, true], [true, false, true], [true, false, false]]
for (i, from) in modes.enumerated() {
    for (j, to) in modes.enumerated() {
        check("\(from) → \(to) 是否重载 = \(reload[i][j])", from.needsReload(to: to) == reload[i][j])
    }
}
exit(failed == 0 ? 0 : 1)
TEST
ARGS=()
. scripts/lib/clt_overlay.sh
clt_overlay "$OUT"
swiftc ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/run" $(python3 -I scripts/lib/swift_deps.py Sources/PamMac/PageState.swift) "$OUT/main.swift"
"$OUT/run"
