#!/bin/bash
# 用真实 NSMenu 和模拟状态检查菜单快照、断线重开和锁定，不安装状态项或启动 Familiar。
# 跑法：bash macos/scripts/test_menu_bar.sh
# 需要 macOS Command Line Tools。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-menu-bar.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
cat >"$OUT/Test.swift" <<'SWIFT'
import AppKit
import Combine

@MainActor final class AppState {
    static let shared = AppState()
    enum Conn { case offline, connecting, connected(String) }
    @Published var conn = Conn.offline
    @Published var removed = false
    @Published var everConnected = false
    @Published var upgradingSince: Date?
    struct Hint { let text: String }
    var versionHint: Hint?
    var canRemoveLocalService = false
    func switchToLocalCore() {}
    func dismissVersionHint() {}
    func rejoin() async -> Bool { false }
}
@MainActor final class AppLock { static let shared = AppLock(); @Published var locked = false }
@MainActor final class ShellModel { static let shared = ShellModel(); var fallback = false }
@MainActor enum Shell {
    static var route = ""
    static func go(_ value: String) { route = value }
    static func key(_ key: String) {}
    static func open() {}
}
enum SoloRemovalPrompt { static func confirmAndRun(_ state: AppState) {} }

@main enum Test {
    @MainActor static func main() async {
        _ = NSApplication.shared
        let controller = MenuBarController(), menu = NSMenu(), state = AppState.shared
        menu.autoenablesItems = false
        menu.delegate = controller
        func update() {
            menu.delegate?.menuNeedsUpdate?(menu)
            precondition(!menu.items.isEmpty && !menu.items[0].isEnabled)
            precondition(menu.items.allSatisfy { $0.isSeparatorItem || (!$0.title.isEmpty && $0.view == nil) })
            precondition(!zip(menu.items, menu.items.dropFirst()).contains { $0.isSeparatorItem && $1.isSeparatorItem })
            precondition(menu.items.last?.keyEquivalent == "q" && menu.items.last?.keyEquivalentModifierMask == .command)
        }
        update()
        precondition(menu.items[0].title == "正在连接…" && menu.items.count == 7)
        state.conn = .connected("test")
        state.everConnected = true
        update()
        precondition(menu.item(withTitle: "没有正在进行的事")?.isEnabled == false)
        TrayModel.shared.request = { method, _ in
            guard method == "sessions.list" else { return ["tasks": []] }
            return ["sessions": (1...8).map { ["session_id": "s\($0)", "title": "T\($0)", "status": "working"] }]
        }
        await TrayModel.shared.refresh()
        state.versionHint = .init(text: "hint")
        state.canRemoveLocalService = true
        AppLock.shared.locked = true
        update()
        precondition(menu.item(withTitle: "hint") == nil && !menu.items.contains { $0.title.hasPrefix("T") })
        AppLock.shared.locked = false
        ShellModel.shared.fallback = true
        update()
        precondition(menu.item(withTitle: "T1 · 正在回复")?.isEnabled == false)
        ShellModel.shared.fallback = false
        update()
        let rows = menu.items.filter { $0.title.hasPrefix("T") }
        precondition(rows.count == 6 && menu.item(withTitle: "还有 2 项")?.isEnabled == false)
        precondition(menu.item(withTitle: "切到本机")?.isEnabled == true && menu.item(withTitle: "稍后")?.isEnabled == true)
        menu.performActionForItem(at: menu.index(of: rows[5]))
        precondition(Shell.route == "#/chat?s=s6")
        menu.delegate?.menuWillOpen?(menu)
        state.conn = .offline
        state.versionHint = nil
        TrayModel.shared.disconnected()
        guard TrayModel.shared.sideOrder.isEmpty else { print("断开后仍保留旧旁聊顺序"); exit(1) }
        update()
        precondition(menu.items[0].title == "已连接" && menu.items.contains { $0 === rows[0] })
        // 旧连接首个 RPC 已成功，等第二个 RPC 时断开。新连接先刷新，旧请求最后失败。
        let tray = TrayModel.shared
        tray.request = { method, _ in
            if method == "sessions.list" {
                return ["sessions": [["session_id": "old", "title": "old", "status": "working"]]]
            }
            tray.disconnected()
            state.conn = .connected("new")
            tray.request = { method, _ in
                guard method == "sessions.list" else { return ["tasks": []] }
                return ["sessions": [["session_id": "new", "title": "new", "status": "working"]]]
            }
            await tray.refresh()
            throw CancellationError()
        }
        await tray.refresh()
        guard tray.sideOrder == ["new"], tray.running.map(\.title) == ["new"] else {
            print("旧连接回包覆盖了重连后的快照"); exit(1)
        }
        Shell.route = ""
        menu.performActionForItem(at: menu.index(of: rows[0]))
        guard Shell.route.isEmpty else { print("旧菜单跳转到了新连接"); exit(1) }
        state.conn = .offline
        tray.disconnected()
        menu.delegate?.menuDidClose?(menu)
        ShellModel.shared.fallback = true
        update()
        precondition(menu.items[0].title == "正在重新连接…" && menu.item(withTitle: "正在进行") == nil)
        precondition(menu.item(withTitle: "新旁聊")?.isEnabled == false && menu.item(withTitle: "设置…")?.isEnabled == false)
        state.removed = true
        update()
        precondition(menu.item(withTitle: "重新连接")?.isEnabled == true)
        AppLock.shared.locked = true
        ShellModel.shared.fallback = false
        update()
        precondition(menu.item(withTitle: "重新连接") == nil && menu.item(withTitle: "应用已锁定") != nil)
        precondition(menu.item(withTitle: "移除这台 Mac 上的 Familiar…")?.isEnabled == false)
        precondition(menu.item(withTitle: "打开 Familiar")?.isEnabled == true)
        print("菜单栏快照测试通过")
    }
}
SWIFT
ARGS=()
. scripts/lib/clt_overlay.sh
clt_overlay "$OUT"
swiftc -parse-as-library ${ARGS[@]+"${ARGS[@]}"} Sources/PamMac/{MenuBar,ShellNav,L}.swift "$OUT/Test.swift" -o "$OUT/run"
"$OUT/run"
