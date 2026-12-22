// 推送（docs/design/ios-node.md §4、push.md「iPhone（APNs）」）：拿到 device token 后 push.apns.register {token, env}；
// 审批 / 付款通知不带任何按钮（规矩《审批卡》《付款确认》）：点通知按 familiar 跳到会话或审批卡，在卡上批；
// 静默推送 familiar.dismiss 撤掉通知栏里那几条；App 在前台时不出横幅（站内看得到）。不设角标。
import UIKit
import UserNotifications

@MainActor
final class PushNode: NSObject, NodeCapability, UNUserNotificationCenterDelegate {
    static let shared = PushNode()

    private let center = UNUserNotificationCenter.current()
    private var token: String?
    private var status: UNAuthorizationStatus = .notDetermined
    /// 这个进程里已经登记过的（core_id|token），同一台 Core 不重复登记
    private var registered: String?

    var commands: [[String: Any]] { [] }
    func invoke(_ command: String, params: [String: Any]) async throws -> [String: Any] { throw NodeError.unsupported(command) }

    var permissions: [String: String] {
        switch status {
        case .authorized, .provisional, .ephemeral: return ["notifications": "granted"]
        case .denied: return ["notifications": "denied"]
        default: return ["notifications": "not_determined"]
        }
    }

    func setup() {
        center.delegate = self
        center.setNotificationCategories([])  // 升级后清掉旧版注册过的允许 / 拒绝类别；Core 也不再下发 category
        Task { await refreshStatus() }
    }

    func refreshStatus() async {
        let s = await center.notificationSettings().authorizationStatus
        let changed = s != status
        status = s
        if [.authorized, .provisional, .ephemeral].contains(s) { UIApplication.shared.registerForRemoteNotifications() }
        if changed { NodeHost.shared.changed() }
    }

    /// 第一次连上 Core 时问（Permissions.askOnce）
    func requestAccess() async {
        guard status == .notDetermined else { return }
        _ = try? await center.requestAuthorization(options: [.alert, .sound])
        await refreshStatus()
    }

    func gotToken(_ data: Data) {
        token = PushPayload.tokenHex(data)
        if let l = NodeWake.shared.current { register(l) }
    }

    func attached(_ link: CoreLink) {
        Task { await refreshStatus() }
        register(link)
    }

    /// 实时活动的 push-to-start token 来了 / 变了：当前连接重新登记一次
    func reregister() {
        if let l = NodeWake.shared.current { register(l) }
    }

    private func register(_ link: CoreLink) {
        let live = LiveActivityNode.shared.startToken
        guard let t = token else { return }
        let key = link.coreID + "|" + t + "|" + (live ?? "")
        guard registered != key else { return }
        let env = PushPayload.apsEnvironment(provision: Bundle.main.url(forResource: "embedded", withExtension: "mobileprovision").flatMap { try? Data(contentsOf: $0) })
        Task {
            do {
                _ = try await link.request("push.apns.register", PushPayload.registerParams(token: t, env: env, liveToken: live))
                registered = key
            } catch {
                NSLog("push.apns.register 失败：\(error.localizedDescription)")  // 旧 Core 没有这个方法：不推，照常用
            }
        }
    }

    // MARK: 收推送

    func dismiss(_ keys: [String]) -> UIBackgroundFetchResult {
        guard !keys.isEmpty else { return .noData }
        center.removeDeliveredNotifications(withIdentifiers: keys)
        LiveActivityNode.shared.dismiss(keys)
        return .newData
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification) async -> UNNotificationPresentationOptions {
        []  // 前台：站内已经看得到
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse) async {
        let info = response.notification.request.content.userInfo
        let box = InfoBox(info)
        await MainActor.run { NodeRoute.shared.open(PushPayload.route(PushPayload.parse(box.value))) }
    }

    private struct InfoBox: @unchecked Sendable { let value: [AnyHashable: Any]; init(_ v: [AnyHashable: Any]) { value = v } }
}
