// 菜单栏状态项：没连上时图标半透明；菜单第一行总是连接状态（已连接 / 首次「正在连接…」/ 断开后「正在重新连接…」，文案同 web ConnBar），
// 下面是正在进行的事（在回复 / 等你确认的会话、正在跑的定时任务，点了直接去那一页），再是 新旁聊 / 打开 / 设置… / 退出（specs/macos-native.md §4.2，MC27）。
// 不显示核心名、地址等内部信息。主窗口关掉后“打开”会重建窗口。
import AppKit
import Combine

/// 托盘和显示菜单共用的会话 / 任务快照：连上后拉一次，agent.status / tasks.updated / sessions.updated 来了 1 s 内合并再拉（AppState.handleEvent 调 refreshSoon）
@MainActor
final class TrayModel: ObservableObject {
    static let shared = TrayModel()
    @Published private(set) var running: [ShellNav.Running] = []
    @Published private(set) var sideOrder: [String] = []  // 旁聊顺序（同侧栏），显示菜单的上一个 / 下一个旁聊用
    /// 连上时 AppState 设、断开时清：发一条 RPC 给 Core。
    /// 每次赋值都是一次新连接（或断开），代际 +1；异步回包和菜单项都按代际丢弃过期结果。
    private(set) var generation = 0
    var request: ((String, [String: Any]) async throws -> [String: Any])? {
        didSet {
            generation &+= 1
            pendingToken &+= 1
            pending?.cancel()
            pending = nil
            running = []
            sideOrder = []
        }
    }
    private var pending: Task<Void, Never>?
    private var pendingToken = 0

    func refreshSoon() {
        guard pending == nil else { return }
        let gen = generation, token = pendingToken
        pending = Task { [weak self] in
            do { try await Task.sleep(nanoseconds: 1_000_000_000) } catch { return }
            guard let self, !Task.isCancelled, self.generation == gen, self.pendingToken == token else { return }
            await self.refresh()
            guard self.pendingToken == token else { return }
            self.pending = nil
        }
    }

    func refresh() async {
        let gen = generation
        guard let request else { running = []; sideOrder = []; return }
        let sessions = (try? await request("sessions.list", [:]))?["sessions"] as? [[String: Any]]
        guard gen == generation, !Task.isCancelled else { return }
        let tasks = (try? await request("tasks.list", [:]))?["tasks"] as? [[String: Any]]  // goals 模块关着时回 module_disabled：当没有
        guard gen == generation, !Task.isCancelled else { return }
        guard let sessions else { return }  // 这次没拉到：保留上次的
        running = ShellNav.running(sessions: sessions, tasks: tasks ?? [])
        sideOrder = ShellNav.sideOrder(sessions)
    }

    func disconnected() { request = nil }
}

/// 每次打开前一次性换入完整快照。跟踪期间连接和任务的变化不重排菜单，也不等待 RPC。
@MainActor
final class MenuBarController: NSObject, NSMenuDelegate {
    private var state: AppState { .shared }
    private var statusItem: NSStatusItem?
    private var subscriptions = Set<AnyCancellable>()
    private var tracking = false

    func install() {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        statusItem = item
        let icon = NSApp.applicationIconImage.copy() as! NSImage
        icon.size = NSSize(width: 19, height: 19)
        icon.isTemplate = false
        item.button?.image = icon
        item.button?.setAccessibilityLabel(appTitle)
        updateIcon()

        let menu = NSMenu()
        menu.autoenablesItems = false
        menu.delegate = self
        menuNeedsUpdate(menu)
        item.menu = menu

        // @Published 在赋值前发出通知，等本轮赋值完成再读状态。
        state.$conn.combineLatest(state.$removed, state.$everConnected, state.$upgradingSince)
            .dropFirst().receive(on: DispatchQueue.main)
            .sink { [weak self] _ in self?.updateIcon() }
            .store(in: &subscriptions)
        // 锁上时立即收起含会话标题的菜单，不能等到下一次打开。
        AppLock.shared.$locked.removeDuplicates().dropFirst().sink { [weak self] locked in
            if locked, self?.tracking == true { menu.cancelTrackingWithoutAnimation() }
        }.store(in: &subscriptions)
    }

    private var connected: Bool {
        if case .connected = state.conn { return true }
        return false
    }

    private func updateIcon() {
        statusItem?.button?.alphaValue = connected ? 1 : 0.55
        statusItem?.button?.setAccessibilityValue(MenuBarIcon.statusText(state))
    }

    // NSMenuDelegate 要求在 menuNeedsUpdate 填充，menuWillOpen / menuDidClose 不能改结构。
    func menuNeedsUpdate(_ menu: NSMenu) {
        guard !tracking else { return }
        let locked = AppLock.shared.locked, fallback = ShellModel.shared.fallback
        let generation = TrayModel.shared.generation
        var items: [NSMenuItem] = []
        func add(_ title: String, _ action: Selector? = nil, enabled: Bool = true, route: String? = nil, key: String = "", connectionBound: Bool = false) {
            let item = NSMenuItem(title: title, action: action, keyEquivalent: key)
            if action != nil { item.target = self }
            item.isEnabled = action != nil && enabled
            item.representedObject = route
            if connectionBound { item.tag = generation + 1 }
            items.append(item)
        }

        add(MenuBarIcon.statusText(state))
        if let hint = state.versionHint, !locked {
            items.append(.separator())
            add(hint.text)
            add(L("切到本机"), #selector(switchToLocal))
            add(L("稍后"), #selector(dismissHint))
        }
        if case .offline = state.conn, state.removed, !locked {
            add(L("重新连接"), #selector(reconnect))
        }
        items.append(.separator())
        if locked {
            add(L("应用已锁定"))
            items.append(.separator())
        } else if connected {
            let running = TrayModel.shared.running, maxRows = 6
            if running.isEmpty {
                add(L("没有正在进行的事"))
            } else {
                add(L("正在进行"))
                for row in running.prefix(maxRows) {
                    add("\(row.title) · \(row.detail)", #selector(go(_:)), enabled: !fallback, route: row.route, connectionBound: true)
                }
                if running.count > maxRows { add(L("还有 %d 项", running.count - maxRows)) }
            }
            items.append(.separator())
        }
        add(L("新旁聊"), #selector(newChat), enabled: !fallback && !locked)
        add(L("打开 %@", appTitle), #selector(openWindow))
        add(L("设置…"), #selector(go(_:)), enabled: !fallback && !locked, route: "#/settings")
        if state.canRemoveLocalService {
            items.append(.separator())
            add(L("移除这台 Mac 上的 Familiar…"), #selector(removeLocalService), enabled: !locked)
        }
        items.append(.separator())
        add(L("退出 %@", appTitle), #selector(quit), key: "q")
        menu.items = items
    }

    func menuWillOpen(_ menu: NSMenu) {
        tracking = true
        updateIcon()
        TrayModel.shared.refreshSoon()
    }

    func menuDidClose(_ menu: NSMenu) { tracking = false }

    @objc private func switchToLocal() { state.switchToLocalCore() }
    @objc private func dismissHint() { state.dismissVersionHint() }
    @objc private func reconnect() {
        guard case .offline = state.conn, state.removed else { return }
        Task { @MainActor in if await state.rejoin() { Shell.open() } }
    }
    @objc private func go(_ item: NSMenuItem) {
        guard !ShellModel.shared.fallback, !AppLock.shared.locked,
              item.tag == 0 || item.tag == TrayModel.shared.generation + 1,
              let route = item.representedObject as? String else { return }
        Shell.go(route)
    }
    @objc private func newChat() {
        guard !ShellModel.shared.fallback, !AppLock.shared.locked else { return }
        Shell.key("n")
    }
    @objc private func openWindow() { Shell.open() }
    @objc private func removeLocalService() { SoloRemovalPrompt.confirmAndRun(state) }
    @objc private func quit() { NSApp.terminate(nil) }
}

enum MenuBarIcon {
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
