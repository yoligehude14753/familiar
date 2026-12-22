// 系统通知（specs/macos-native.md §4.6）。通知只由原生按 Core 事件弹（web 层的 notify 桥消息不再弹，避免重复）。
// 标识：msg:<message_id> / apr:<approval_id> / perm:<种类> / ask:<命令>，同一件事再来一次就替换；点通知按 userInfo 落到 hash 路由或系统设置。
// Dock 图标不显示未读数（不申请角标权限、不设 badgeLabel）：推不推由 Core 的 push 戳定，见 NotifyText.swift PushGate、docs/design/push.md。
// 前台弹不弹在投递前就判定（AppState.handleEvent），
// 投递了的 willPresent 显示横幅（不打扰的聊天回复只进通知中心），不再按“主窗口在前台”二次过滤。
// 授权：首次 / 升级后首次打开申请一次（NotifyAuth.swift）；通知文字和打扰程度见 NotifyText.swift。
import AppKit
import UserNotifications

@MainActor
final class Notifier: NSObject, UNUserNotificationCenterDelegate {
    static let shared = Notifier()
    private var available: Bool { Bundle.main.bundleIdentifier != nil }  // 裸二进制运行时没有 bundle，UNUserNotificationCenter 会崩
    private var shown = Set<String>()  // 本次运行弹过的（m:<message_id> / a:<approval_id>），重连补推和补弹不再响一次

    /// 第一次见到这个 key 返回 true
    func firstTime(_ key: String) -> Bool { shown.insert(key).inserted }

    /// applicationWillFinishLaunching 里调：冷启动点通知也能收到 didReceive。
    func install() {
        guard available else { return }
        UNUserNotificationCenter.current().delegate = self
    }

    private var build: String { Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? "" }

    /// 启动时调（NotifyAuth）：首次打开、升级后首次打开各申请一次，系统没决定过才申请，弹出系统授权框
    func requestOnLaunch() async {
        guard available else { return }
        let st = await authStatus()
        guard NotifyAuth.shouldAsk(status: st, askedBuild: UserDefaults.standard.string(forKey: NotifyAuth.askedBuildKey), build: build) else { return }
        await request()
    }

    /// 申请一次并记结果；系统直接拒掉（没弹框）时记 request_failed，日志里留原因
    @discardableResult
    private func request() async -> String {
        var failed = false
        UserDefaults.standard.set(build, forKey: NotifyAuth.askedBuildKey)  // 弹框没答就退出也算问过这一版
        do { _ = try await UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) } catch {
            failed = true
            NSLog("申请通知授权失败：\(error.localizedDescription)（\((error as NSError).domain) \((error as NSError).code)）")
        }
        let st = await authStatus()
        NotifyAuth.record(.standard, build: build, error: failed, statusAfter: st)
        return st
    }

    /// granted / denied / not_determined（裸二进制没有通知中心，当 granted）
    func authStatus() async -> String {
        guard available else { return "granted" }
        let s = await UNUserNotificationCenter.current().notificationSettings()
        switch s.authorizationStatus {
        case .authorized, .provisional, .ephemeral: return "granted"
        case .notDetermined: return "not_determined"
        default: return "denied"
        }
    }

    /// 设置 → 通知页用：在 authStatus 之外多一个 request_failed（申请过但系统没弹框，NotifyAuth.detail）
    func authDetail() async -> String {
        NotifyAuth.detail(status: await authStatus(), failed: NotifyAuth.failed(.standard))
    }

    /// 用户在通知页打开总开关 / 点「再试一次」时申请；已决定过的直接回当前状态
    func requestAuthNow() async -> String {
        guard available else { return "granted" }
        if await authStatus() == "not_determined" { await request() }
        return await authDetail()
    }

    /// 投递一条通知。route：hash 路由（"#/chat…"）或 "settings:<Privacy 锚点>"。
    /// quiet：只进通知中心，不弹横幅、不响（聊天回复，NotifyText.quiet）；其余弹横幅并响
    func post(id: String, thread: String, title: String, subtitle: String = "", body: String, route: String, quiet: Bool = false) {
        guard available else { return }
        let c = UNMutableNotificationContent()
        c.title = title
        c.subtitle = subtitle
        c.body = body
        c.sound = quiet ? nil : .default
        c.interruptionLevel = quiet ? .passive : .active
        c.threadIdentifier = thread
        c.userInfo = ["route": route]
        UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: id, content: c, trigger: nil))
    }

    func remove(_ id: String) {
        guard available else { return }
        UNUserNotificationCenter.current().removeDeliveredNotifications(withIdentifiers: [id])
        UNUserNotificationCenter.current().removePendingNotificationRequests(withIdentifiers: [id])
    }

    /// 重连对账（S10-F1）：已投递 / 排着的审批通知（apr:<id>）里，不在 Core 待批列表的撤掉。断线期间在别处决定或删掉的卡，事件可能永远补不到
    func removeApprovals(except pending: Set<String>) {
        guard available else { return }
        let c = UNUserNotificationCenter.current()
        let stale: (String) -> Bool = { $0.hasPrefix("apr:") && !pending.contains(String($0.dropFirst(4))) }
        c.getDeliveredNotifications { list in
            let ids = list.map(\.request.identifier).filter(stale)
            if !ids.isEmpty { c.removeDeliveredNotifications(withIdentifiers: ids) }
        }
        c.getPendingNotificationRequests { list in
            let ids = list.map(\.identifier).filter(stale)
            if !ids.isEmpty { c.removePendingNotificationRequests(withIdentifiers: ids) }
        }
    }

    /// 撤掉某个会话已投递的消息通知（msg:<id>，按 thread 认会话；主聊天 thread 是 "messages"，session_id 可能是空串或 "main"）
    func clearSession(_ sid: String) {
        guard available else { return }
        let threads: Set<String> = sid.isEmpty || sid == "main" ? ["messages", "main"] : [sid]
        let c = UNUserNotificationCenter.current()
        c.getDeliveredNotifications { list in
            let ids = list.filter { $0.request.identifier.hasPrefix("msg:") && threads.contains($0.request.content.threadIdentifier) }.map(\.request.identifier)
            if !ids.isEmpty { c.removeDeliveredNotifications(withIdentifiers: ids) }
        }
    }

    // MARK: UNUserNotificationCenterDelegate

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification) async -> UNNotificationPresentationOptions {
        // 要不要弹在 post 前已判定（§4.6）；不打扰的（聊天回复）在前台也只进通知中心
        notification.request.content.interruptionLevel == .passive ? [.list] : [.banner, .list, .sound]
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse) async {
        let route = response.notification.request.content.userInfo["route"] as? String ?? "#/chat"
        await MainActor.run {
            if route == Updater.noteRoute {  // 「新版本准备好了」：打开窗口（装不进去时原因弹在上面）再装
                Shell.open()
                Updater.shared.install()
            } else if route.hasPrefix("settings:") {
                SystemAccess.openSettings(String(route.dropFirst("settings:".count)))
            } else if route.hasPrefix("#") {
                Shell.go(route)
            } else {
                Shell.open()
            }
        }
    }
}
