// App 入口：单个主窗口 + 菜单栏状态项 + 主菜单；启动即自动登录并连核心，HA 本地核常驻，不随 App 退出。
// 关窗只关窗口，App 留在 Dock，原生连接、通知、角标继续；点 Dock 图标 / 菜单栏“打开” / 点通知时重建窗口（specs/macos-native.md §4.4）。
import AppKit
import SwiftUI

final class AppDelegate: NSObject, NSApplicationDelegate {
    @MainActor private lazy var menuBar = MenuBarController()
    /// 被登录项拉起（KeepAwake.swift 登记的）：只进菜单栏，不弹主窗口
    private var atLogin = false

    func applicationWillFinishLaunching(_ n: Notification) {
        atLogin = KeepAwake.launchedAsLoginItem()
        // 单实例防双开：已经有同一份 App 在跑（双击第二次 / 登录项又拉起一份）就把那一份拉到前面，这份直接退出。
        // 两份同时跑会各自连一条 Core 连接、各自做一次本机核保活，最轻的症状是事件被抢、重连翻倍
        guard SingleInstance.claim() else { NSApp.terminate(nil); return }
        NSWindow.allowsAutomaticWindowTabbing = false  // 窗口菜单里不要标签页项
        // delegate 必须在启动完成前同步设好，冷启动点通知才收得到 didReceive（§4.6）；Task 要等下一轮 run loop，可能来不及
        MainActor.assumeIsolated {
            NSApp.appearance = NSAppearance(named: .aqua)
            UserDefaults.standard.removeObject(forKey: "theme")
            Notifier.shared.install()
            _ = AppLock.shared
            WindowFit.install()
            WindowChrome.install()
        }
    }

    func applicationDidFinishLaunching(_ n: Notification) {
        NSApp.setActivationPolicy(.regular)  // 裸二进制运行时也要有 Dock 图标和菜单
        menuBar.install()
        URLProtocol.registerClass(TailnetHTTPProtocol.self)  // URLSession.shared 发往 tailnet（100.64/10）的明文 HTTP 直连 TCP：ATS 不放行 CGNAT、系统代理也常漏例外（TailnetProbe.swift）
        URLProtocol.registerClass(SslipURLProtocol.self)   // URLSession.shared 发往 *.sslip.io 的请求本地解析 IP、绕过 fake-IP（SslipDns.swift）
        URLProtocol.registerClass(TunnelURLProtocol.self)  // URLSession.shared 发往这台 Core 的数据请求走 Noise（Tunnel.swift）；后注册先匹配，Noise 隧道优先
        Task { @MainActor in await Notifier.shared.requestOnLaunch() }  // 首次 / 升级后首次打开申请一次通知授权（NotifyAuth）
        MainActor.assumeIsolated {
            _ = AppState.shared  // 恢复绑定后才决定是否维护本机服务
            if Store.boundLocal { Store.syncBlockedFolders() }
        }
        Task { @MainActor in
            AppState.shared.start()
            await Updater.shared.check(auto: true)  // OTA：启动时后台查一次（auto：连不上不改状态，关于页不会挂着「检查失败」）
        }
        // 更新后第一次打开：本机核换成这一版的代码；曾绑定本机核（boundLocal / mac-solo）但 plist 丢了时，先确定性自愈登录项再换代码
        Task { @MainActor in await SoloCore.renewIfStale() }
        MainActor.assumeIsolated { if Store.boundLocal { KeepAwake.shared.start() } }  // 这台在跑本机核：登记一次登录项（不让睡眠由本机核自己持有，run_core.sh）
        if atLogin {  // 登录时拉起：SwiftUI 已把主窗口建出来，关掉它，App 留在菜单栏（点菜单栏「打开」/ Dock 图标再建）
            DispatchQueue.main.async { MainActor.assumeIsolated { Shell.mainWindow?.close() } }
        } else {
            // 用户自己打开（不是登录项拉起）：一定要有可见窗口。SwiftUI 建窗是异步的、状态恢复也可能把窗口留成不可见，
            // 结果就是「App 起来了却什么都没有」——等它一趟，仍然没有可见窗就走和点 Dock 图标同一条路重建（Shell.open）
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { MainActor.assumeIsolated { self.ensureVisibleWindow() } }
        }
    }

    /// 没有可见的主窗口就重建（同 applicationShouldHandleReopen 的路径）；有就摆到前面
    @MainActor private func ensureVisibleWindow() {
        guard !atLogin else { return }
        if let w = Shell.mainWindow {
            if w.isMiniaturized { w.deminiaturize(nil) }
            if !w.isVisible { w.orderFront(nil) }
            return
        }
        guard !NSApp.windows.contains(where: { $0.isVisible && $0.canBecomeMain }) else { return }
        Task { @MainActor in Shell.open() }
    }

    func applicationDidBecomeActive(_ n: Notification) {  // OTA：每次回到前台查一次（auto：用户没点、不该把「连不上」写成失败）
        Task { @MainActor in await Updater.shared.check(auto: true) }
        Task { @MainActor in if ShellBinding.current.allowsRecovery(in: SoloCore.dataURL) { await SoloCore.renewIfStale() } }  // 启动时本机核没在服务（还在起）就没换，回前台再看
    }

    func application(_ app: NSApplication, open urls: [URL]) {
        MainActor.assumeIsolated { urls.forEach(AppState.shared.openShareLink) }
    }

    func applicationWillTerminate(_ n: Notification) {
        MainActor.assumeIsolated { AppState.shared.willQuit() }
        RunLoop.current.run(until: Date().addingTimeInterval(0.3))  // 给 node.state 一点时间发出去
        Keychain.flush()
        MainActor.assumeIsolated { if let r = ColdStart.chatRoute(Shell.web?.url) { ColdStart.lastChat = r } }  // 下次冷启动回到这段会话
    }
func applicationShouldTerminateAfterLastWindowClosed(_ s: NSApplication) -> Bool { false }

    func applicationShouldHandleReopen(_ s: NSApplication, hasVisibleWindows: Bool) -> Bool {
        if !hasVisibleWindows { Task { @MainActor in Shell.open() } }
        return true
    }
}

/// 单实例防双开：同一份 .app（同一个可执行文件、同一个 bundle id）已经在跑时，第二个进程只把第一个拉到前面就退出。
/// 为什么要拦：两份同时跑会各自建一条 Core 连接（事件两边抢）、各自做一次本机核保活，还可能在同一个登录项上打架。
/// 只认同一个可执行文件，所以这台机器上的另一个渠道包（治理版 / 英文包）互不影响。
enum SingleInstance {
    static func claim() -> Bool {
        guard let id = Bundle.main.bundleIdentifier else { return true }
        let me = ProcessInfo.processInfo.processIdentifier
        let mine = Bundle.main.executableURL?.resolvingSymlinksInPath().path
        let others = NSRunningApplication.runningApplications(withBundleIdentifier: id).filter {
            $0.processIdentifier != me && (mine == nil || $0.executableURL?.resolvingSymlinksInPath().path == mine)
        }
        guard let other = others.first else { return true }
        NSLog("这一份已经在跑（pid %d）：不再开第二份，把它拉到前面", other.processIdentifier)
        other.activate(options: [.activateAllWindows])
        return false
    }
}

@main
struct PamMacApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var delegate
    @StateObject private var state = AppState.shared

    var body: some Scene {
        Window(appTitle, id: Shell.mainID) {
            RootView(state: state).frame(minWidth: 900, minHeight: 600).tint(StateColor.accent)
        }
        .defaultSize(width: 1200, height: 800)
        .commands { MainCommands() }
    }
}
