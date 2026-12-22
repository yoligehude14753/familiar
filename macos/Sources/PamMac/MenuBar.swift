// 菜单栏状态项：没连上时图标半透明；菜单第一行总是连接状态（已连接 / 首次「正在连接…」/ 断开后「正在重新连接…」，文案同 web ConnBar），
// 下面是正在进行的事（在回复 / 等你确认的会话、正在跑的定时任务，点了直接去那一页），再是 新旁聊 / 打开 / 设置… / 退出（specs/macos-native.md §4.2，MC27）。
// 不显示核心名、地址等内部信息。主窗口关掉后“打开”会重建窗口。
import AppKit
import SwiftUI

/// 托盘和显示菜单共用的会话 / 任务快照：连上后拉一次，agent.status / tasks.updated / sessions.updated 来了 1 s 内合并再拉（AppState.handleEvent 调 refreshSoon）
@MainActor
final class TrayModel: ObservableObject {
    static let shared = TrayModel()
    @Published private(set) var running: [ShellNav.Running] = []
    @Published private(set) var sideOrder: [String] = []  // 旁聊顺序（同侧栏），显示菜单的上一个 / 下一个旁聊用
    /// 连上时 AppState 设、断开时清：发一条 RPC 给 Core
    var request: ((String, [String: Any]) async throws -> [String: Any])?
    private var pending: Task<Void, Never>?

    func refreshSoon() {
        guard pending == nil else { return }
        pending = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 1_000_000_000)
            await self?.refresh()
            self?.pending = nil
        }
    }

    func refresh() async {
        guard let request else { running = []; return }
        let sessions = (try? await request("sessions.list", [:]))?["sessions"] as? [[String: Any]]
        let tasks = (try? await request("tasks.list", [:]))?["tasks"] as? [[String: Any]]  // goals 模块关着时回 module_disabled：当没有
        guard let sessions else { return }  // 这次没拉到：保留上次的
        running = ShellNav.running(sessions: sessions, tasks: tasks ?? [])
        sideOrder = ShellNav.sideOrder(sessions)
    }

    func disconnected() { request = nil; pending?.cancel(); pending = nil; running = [] }
}

struct MenuBarMenu: View {
    @ObservedObject var state: AppState
    @ObservedObject var shell = ShellModel.shared
    @ObservedObject var tray = TrayModel.shared
    @ObservedObject var lock = AppLock.shared
    static let maxRows = 6
    var body: some View {
        Text(verbatim: status)
        if let hint = state.versionHint, !lock.locked {  // 连着的远端 Core 比本机核旧：菜单里也给同一条提示和两个动作（判定在 AppState.swift）
            Divider()
            Text(verbatim: hint.text)
            Button(L("切到本机")) { state.switchToLocalCore() }
            Button(L("稍后")) { state.dismissVersionHint() }
        }
        if case .offline = state.conn, state.removed, !lock.locked {  // settings-devices §7.4：不再自动重连，给「重新连接」
            Button(L("重新连接")) { Task { if await state.rejoin() { Shell.open() } } }
        }
        Divider()
        if lock.locked {  // 应用锁锁着：不露会话标题，不能跳页、开旁聊，只能打开窗口去解锁
            Text(L("应用已锁定"))
            Divider()
        } else if case .connected = state.conn {
            if tray.running.isEmpty {
                Text(L("没有正在进行的事"))
            } else {
                Text(L("正在进行"))  // 不用 Section：它自带上下分隔线，和这里的 Divider 叠成两条
                ForEach(Array(tray.running.prefix(Self.maxRows).enumerated()), id: \.offset) { _, r in
                    Button { Shell.go(r.route) } label: { Text(verbatim: "\(r.title) · \(r.detail)") }.disabled(shell.fallback)
                }
                if tray.running.count > Self.maxRows { Text(L("还有 %d 项", tray.running.count - Self.maxRows)) }
            }
            Divider()
        }
        Button(L("新旁聊")) { Shell.key("n") }.disabled(shell.fallback || lock.locked)
        Button(L("打开 %@", appTitle)) { Shell.open() }
        Button(L("设置…")) { Shell.go("#/settings") }.disabled(shell.fallback || lock.locked)  // 兜底页时置灰（§4.12），同主菜单
        if state.canRemoveLocalService {  // 这台 Mac 上装过本机服务才有（docs/design/install-uninstall.md §3.4）
            Divider()
            Button(L("移除这台 Mac 上的 Familiar…")) { SoloRemovalPrompt.confirmAndRun(state) }.disabled(lock.locked)
        }
        Divider()
        Button(L("退出 %@", appTitle)) { NSApp.terminate(nil) }.keyboardShortcut("q")
    }

    private var status: String { MenuBarIcon.statusText(state) }
}

struct MenuBarIcon: View {
    @ObservedObject var state: AppState
    var body: some View {
        Image(nsImage: NSApp.applicationIconImage)
            .renderingMode(.original).resizable().interpolation(.high).scaledToFit()
            .frame(width: 19, height: 19)
            .opacity(connected ? 1 : 0.55)
            // VoiceOver 同时读 App 名和连接状态。
            .accessibilityLabel(Text(verbatim: appTitle))
            .accessibilityValue(Text(verbatim: Self.statusText(state)))
    }

    private var connected: Bool {
        if case .connected = state.conn { return true }
        return false
    }

    // 两次尝试之间 conn 也是 .offline，所以“重新连接”看本次运行有没有连上过，不看 offline / connecting
    @MainActor static func statusText(_ state: AppState) -> String {
        switch state.conn {
        case .connected: return L("已连接")
        case .offline where state.removed: return L("这台设备已从 %@ 移除", appTitle)
        case .offline, .connecting:
            // 计划内重启断开的这段（5 分钟内，同 web CONN_UI.upgradeMs）不算连不上
            if let t = state.upgradingSince, Date().timeIntervalSince(t) < 300 { return L("%@ 正在升级，马上回来。", appTitle) }
            return state.everConnected ? L("正在重新连接…") : L("正在连接…")
        }
    }
}
