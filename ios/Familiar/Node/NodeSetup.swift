// 原生能力模块的总装（docs/design/ios-node.md）：App 委托在启动时登记模块、通知代理、后台刷新任务，把 NodeWake 接到 AppModel 的连接循环。
// FamiliarApp 里只要一行 @UIApplicationDelegateAdaptor(NodeAppDelegate.self)。
import BackgroundTasks
import UIKit

final class NodeAppDelegate: NSObject, UIApplicationDelegate {
    func application(_ application: UIApplication, didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        MainActor.assumeIsolated { NodeSetup.install() }
        return true
    }

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        MainActor.assumeIsolated { PushNode.shared.gotToken(deviceToken) }
    }

    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
        NSLog("APNs 注册失败：\(error.localizedDescription)")
    }

    /// 静默推送（familiar.dismiss）：撤掉通知栏里那几条
    func application(_ application: UIApplication, didReceiveRemoteNotification userInfo: [AnyHashable: Any],
                     fetchCompletionHandler completionHandler: @escaping (UIBackgroundFetchResult) -> Void) {
        let keys = PushPayload.dismissKeys(userInfo)
        MainActor.assumeIsolated { completionHandler(PushNode.shared.dismiss(keys)) }
    }
}

@MainActor
enum NodeSetup {
    static let refreshTask = "dev.yoli.pam.ios.refresh"
    private static var done = false

    static func install() {
        guard !done else { return }
        done = true
        let wake = NodeWake.shared
        wake.open = { AppModel.shared.foreground() }
        wake.close = { AppModel.shared.background() }
        wake.isActive = { UIApplication.shared.applicationState == .active }
        for m: NodeCapability in [wake, PushNode.shared, CalendarNode.shared, ContactsNode.shared, LocationNode.shared, PhotosNode.shared, DeviceNode.shared,
                                  HealthNode.shared, AlarmNode.shared, ShareInbox.shared, DataSync.shared] {
            NodeHost.shared.add(m)
        }
        #if FAMILIAR_CONTROL
        ControlPhoneNode.shared.setup()
        #endif
        BGTaskScheduler.shared.register(forTaskWithIdentifier: refreshTask, using: .main) { task in
            MainActor.assumeIsolated { runRefresh(task) }
        }
        NotificationCenter.default.addObserver(forName: UIApplication.didEnterBackgroundNotification, object: nil, queue: .main) { _ in
            MainActor.assumeIsolated { scheduleRefresh() }
        }
        start()
    }

    private static var started = false

    /// 会去读数据、要权限的模块（推送令牌、位置变化、健康后台推送）：同意告知页之后才起（ConsentCenter 同意时再调一次）
    static func start() {
        guard ConsentCenter.shared.dataAgreed, !started else { return }
        started = true
        PushNode.shared.setup()
        LiveActivityNode.shared.setup()
        LocationNode.shared.setup()
        HealthNode.shared.setup()
    }

    /// 后台刷新：最早 30 分钟后，系统按使用习惯挑时机
    static func scheduleRefresh() {
        let r = BGAppRefreshTaskRequest(identifier: refreshTask)
        r.earliestBeginDate = Date(timeIntervalSinceNow: 30 * 60)
        try? BGTaskScheduler.shared.submit(r)
    }

    private static func runRefresh(_ task: BGTask) {
        scheduleRefresh()
        guard ConsentCenter.shared.dataAgreed else { task.setTaskCompleted(success: true); return }
        let work = Task { @MainActor in
            let ok = (try? await NodeWake.shared.with(timeout: 20) { link -> Void in
                await ShareInbox.shared.flush(link)
                await DataSync.shared.round(link, photos: true)
            }) != nil
            task.setTaskCompleted(success: ok)
        }
        task.expirationHandler = { work.cancel() }
    }
}

/// 设备命令的 params_schema（node.register 的 commands 项）
enum NodeCmd {
    static func make(_ name: String, _ desc: String, required: [(String, String, String)] = [], optional: [(String, String, String)] = [],
                     timeout: Int = 30_000) -> [String: Any] {
        var props: [String: Any] = [:]
        for (k, type, d) in required + optional { props[k] = ["type": type, "description": d] }
        return ["name": name, "description": desc, "timeout_ms": timeout,
                "params_schema": ["type": "object", "properties": props, "required": required.map(\.0)]]
    }

    static func denied(_ what: String) -> NodeError {
        NodeError(code: "permission_denied", message: "没有\(what)权限：在 iPhone 的「设置 › Familiar」里打开\(what)")
    }

    static var appActive: Bool { UIApplication.shared.applicationState == .active }
}
