// 本机节点能力的系统授权：检测（能查的才查）、缺权限时引导用户去系统设置打开（specs/macos-native.md 范围：屏幕录制、自动化等）。
// 引导：主窗口在前台时弹确认框（打开系统设置 / 以后再说），否则发系统通知，点通知直接打开对应面板；同一种权限 10 分钟内只提示一次。
// 桥：web 设置页用 permissions.get 取状态、permissions.open 打开面板（WebView.swift）。
// 权限页（settings-permissions 4.5、4.7）：屏幕录制 / 完全磁盘访问权限 / 通知 三项，状态实时读、不缓存；回到前台重读，变了推给页面并重报 node.register。
import AppKit
import ApplicationServices
import CoreGraphics
import UserNotifications

@MainActor
enum SystemAccess {
    enum Kind: String, CaseIterable { case screen, automation, files, accessibility }

    /// 系统设置 › 隐私与安全性 下的面板锚点
    static func anchor(_ k: Kind) -> String {
        switch k {
        case .screen: return "Privacy_ScreenCapture"
        case .automation: return "Privacy_Automation"
        case .files: return "Privacy_AllFiles"
        case .accessibility: return "Privacy_Accessibility"
        }
    }

    static func openSettings(_ anchor: String) {
        // 只在还没生效时记：已开启时点进去看（或去关掉）不算，关掉不用重开
        if anchor == "Privacy_ScreenCapture", !CGPreflightScreenCaptureAccess() { sentToScreenSettings = true }
        if anchor == "notifications" {
            // 带 id 的扩展深链（macOS 13+）；打不开时退回通知总页，再不行退回旧的偏好设置面板（4.5）。
            // open() 只在系统设置没接这个地址时返回 false，地址接了但没定位到本 App 的情况读不到，14 / 15 未真机核对
            let id = Bundle.main.bundleIdentifier ?? ""
            for s in ["x-apple.systempreferences:com.apple.Notifications-Settings.extension?id=\(id)",
                      "x-apple.systempreferences:com.apple.Notifications-Settings.extension",
                      "x-apple.systempreferences:com.apple.preference.notifications"] {
                if let u = URL(string: s), NSWorkspace.shared.open(u) { return }
            }
            return
        }
        if let u = URL(string: "x-apple.systempreferences:com.apple.preference.security?\(anchor)") { NSWorkspace.shared.open(u) }
    }

    // MARK: 状态

    /// granted / denied / unknown（自动化、文件、辅助功能没有不打扰用户的查询方式，记 unknown）
    static func status() async -> [String: String] {
        var out: [String: String] = [
            "screen": CGPreflightScreenCaptureAccess() ? "granted" : "denied",
            "automation": "unknown", "files": "unknown",
            "accessibility": AXIsProcessTrusted() ? "granted" : "denied",
        ]
        if Bundle.main.bundleIdentifier != nil {
            let s = await UNUserNotificationCenter.current().notificationSettings()
            out["notifications"] = s.authorizationStatus == .authorized || s.authorizationStatus == .provisional ? "granted"
                : s.authorizationStatus == .notDetermined ? "unknown" : "denied"
            // 设置 › 通知分开说「没申请过 / 申请了系统没弹框 / 你没允许 / 已允许」（M22）；旧页面只读上面那个扁平键
            out["notifications_state"] = await Notifier.shared.authDetail()
        }
        // computer.* 命令需要的三个权限（computer.screenshot 需要 screen_recording，mouse/keyboard 需要 accessibility，read_screen 需要 accessibility）
        // screen_recording / accessibility 复用上面的状态，input_monitoring 需要额外检测（无静默查询 API，标记 unknown）
        out["screen_recording_computer"] = out["screen"]!
        out["accessibility_computer"] = out["accessibility"]!
        out["input_monitoring"] = "unknown"  // 无 preflight API，只有在真正调用 CGEventPost 等 API 时才能知道
        return out
    }

    // MARK: 权限页（settings-permissions）

    /// 权限页的系统授权项 → 系统设置锚点
    static let itemAnchor: [String: String] = [
        "screen_recording": "Privacy_ScreenCapture", "full_disk_access": "Privacy_AllFiles",
        "accessibility": "Privacy_Accessibility", "automation": "Privacy_Automation", "notifications": "notifications",
        // computer.* 命令需要的三个权限
        "screen_recording_computer": "Privacy_ScreenCapture",
        "accessibility_computer": "Privacy_Accessibility",
        "input_monitoring": "Privacy_ListenEvent",  // 输入监控面板
    ]

    /// 这次启动里把用户送去过 屏幕录制 设置（还没生效时点了「去开启」，或首次系统框之后用户离开过 App）：
    /// 之后预检仍是 false，多半是开了但要重开 App 才生效（M@11512）。预检在进程内有缓存，开了也读不到，只能这样推断；
    /// 用户去了但没开，本次启动内会一直显示「重新打开」，重开后回到「去开启」（推断的代价，未真机核对）。
    private static var sentToScreenSettings = false
    /// 首次系统框刚弹出：CGRequestScreenCaptureAccess 立即返回 false，这时还不算去过设置。
    /// 弹框之后 App 失去过前台（用户点了框里的「打开系统设置」）再回来，才记 sentToScreenSettings
    private static var screenPromptPending = false
    private static var leftSincePrompt = false

    /// granted / denied / not_determined（restricted 这三项没有 API 能读到，不出现）
    static func systemState() async -> [String: String] {
        var out: [String: String] = [:]
        let screenAsked = UserDefaults.standard.bool(forKey: "perm.screen_requested")
        out["screen_recording"] = CGPreflightScreenCaptureAccess() ? "granted" : screenAsked || sentToScreenSettings ? "denied" : "not_determined"
        out["full_disk_access"] = fullDiskAccess()
        out["automation"] = automationState()
        // 辅助功能：运行命令里用 osascript 点击、按键时要（-25211）。AX 没有"没决定过"，只能按本机有没有请求过区分
        out["accessibility"] = AXIsProcessTrusted() ? "granted" : UserDefaults.standard.bool(forKey: "perm.ax_requested") ? "denied" : "not_determined"
        if Bundle.main.bundleIdentifier != nil {
            switch await UNUserNotificationCenter.current().notificationSettings().authorizationStatus {
            case .authorized, .provisional, .ephemeral: out["notifications"] = "granted"
            case .notDetermined: out["notifications"] = "not_determined"
            default: out["notifications"] = "denied"
            }
        }
        // computer.* 命令需要的权限（独立项供权限页展示）
        out["screen_recording_computer"] = out["screen_recording"]!
        out["accessibility_computer"] = out["accessibility"]!
        // 输入监控：macOS 没有 preflight API，只能在实际调用 CGEventPost 时检测权限；记为 not_determined
        let inputAsked = UserDefaults.standard.bool(forKey: "perm.input_requested")
        out["input_monitoring"] = inputAsked ? "denied" : "not_determined"  // 无法直接判断 granted，靠用户去设置打开
        return out
    }

    /// 完全磁盘访问权限没有公开 API：打开受保护的文件，按 errno 分：能打开 = 已开，EPERM / EACCES = 没开，
    /// 文件不存在就换下一个；都不存在返回 unknown（页面显示「去设置」），不再一律判没开。
    /// 首选用户级 TCC.db（系统一直有这个文件），没上真机核对过（4.5、unknowns 13）。
    nonisolated static func fullDiskAccess() -> String {
        let home = NSHomeDirectory()
        for p in ["\(home)/Library/Application Support/com.apple.TCC/TCC.db", "\(home)/Library/Safari/Bookmarks.plist",
                  "\(home)/Library/Safari/History.db", "/Library/Application Support/com.apple.TCC/TCC.db"] {
            let fd = Darwin.open(p, O_RDONLY)
            if fd >= 0 { close(fd); return "granted" }
            if errno == EPERM || errno == EACCES { return "denied" }
        }
        return "unknown"
    }

    /// 自动化：没有总的状态，按目标 App 分别授权。拿「系统事件」（osascript 点击、按键都经它）当代表读，不弹框。
    /// 系统事件没在运行时读不到（procNotFound），记 unknown，页面显示「去设置」，也不报 Core。
    nonisolated static func automationState(ask: Bool = false) -> String {
        AutomationGate.state("com.apple.systemevents", ask: ask)
    }

    static func needsRestart(_ sys: [String: String]) -> [String] {
        sentToScreenSettings && sys["screen_recording"] != "granted" ? ["screen_recording"] : []
    }

    /// 报给 Core 的部分（CONTRACT 只收 granted/denied/not_determined/restricted）：去掉读不到的 unknown。
    /// CoreClient 拿它和上次报的比，状态没变不重报
    nonisolated static func reportable(_ sys: [String: String]) -> [String: String] { sys.filter { $0.value != "unknown" } }

    /// permissions.get 的完整回复：旧的扁平键（通知提示条用）+ actions + system + needs_restart
    static func snapshot() async -> [String: Any] {
        let sys = await systemState()
        var out: [String: Any] = await status()
        out["actions"] = Dictionary(uniqueKeysWithValues: NodeCommands.capabilities.map { ($0, Store.policy(capability: $0).rawValue) })
        out["system"] = sys
        out["needs_restart"] = needsRestart(sys)
        out["blocked_folders"] = Store.blockedFolders.map { ["path": $0, "name": NodeCommands.display($0)] }
        out["blocked_apps"] = Store.blockedApps.map { ["path": $0, "name": $0] }
        return out
    }

    /// 被屏蔽的文件夹（SP-24）：系统选文件夹面板选一个加进来。回 {status, name}，页面据此给提示：
    /// added 加上了；exists 已在列表里；covered 在已屏蔽的文件夹里面（name 是那个上级）；cancelled 没选。
    /// 传 path 时不弹面板，直接加（「移除」后的撤销用）。同一个文件夹按磁盘身份比，大小写、符号链接不同的写法不重复加。
    static func addBlockedFolder(_ given: String? = nil) async -> [String: Any] {
        var picked = given
        if picked == nil {
            let panel = NSOpenPanel()
            panel.canChooseDirectories = true
            panel.canChooseFiles = false
            panel.allowsMultipleSelection = false
            panel.canCreateDirectories = false
            panel.prompt = L("屏蔽")
            panel.message = L("选一个不让 %@ 碰的文件夹", productName)
            let resp: NSApplication.ModalResponse
            if let w = Shell.mainWindow { resp = await panel.beginSheetModal(for: w) } else { resp = panel.runModal() }
            if resp == .OK { picked = panel.url?.path }
        }
        guard let raw = picked, !raw.isEmpty else { return ["status": "cancelled"] }
        let path = BlockedPaths.canonical(raw)
        var list = Store.blockedFolders
        if let hit = BlockedPaths.match(path, in: list) {
            let same = BlockedPaths.fileID(hit).map { $0 == BlockedPaths.fileID(path) } ?? (hit == path)
            return ["status": same ? "exists" : "covered", "name": NodeCommands.display(hit)]
        }
        list.removeAll { BlockedPaths.match($0, in: [path]) != nil }  // 新加的是上级文件夹：里面已屏蔽的子文件夹并进来
        list.append(path)
        Store.blockedFolders = list
        changed()
        return ["status": "added", "name": NodeCommands.display(path)]
    }

    /// 被屏蔽的 App：名字或 bundle id；重复的（不分大小写）不再加。回 {status: added/exists}
    static func addBlockedApp(_ name: String) -> [String: Any] {
        let n = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !n.isEmpty else { return ["status": "cancelled"] }
        if let hit = ScreenModel.appBlocked(n, in: Store.blockedApps) { return ["status": "exists", "name": hit, "path": hit] }
        Store.blockedApps.append(n)
        changed()
        return ["status": "added", "name": n, "path": n]
    }

    static func removeBlockedApp(_ name: String) {
        Store.blockedApps = Store.blockedApps.filter { $0.caseInsensitiveCompare(name) != .orderedSame }
        changed()
    }

    static func removeBlockedFolder(_ path: String) {
        Store.blockedFolders = Store.blockedFolders.filter { $0 != path }
        changed()
    }

    /// 没决定过：弹系统授权框；其余：打开系统设置
    static func request(_ item: String) async {
        switch item {
        case "screen_recording", "screen_recording_computer":
            let first = !UserDefaults.standard.bool(forKey: "perm.screen_requested")
            UserDefaults.standard.set(true, forKey: "perm.screen_requested")
            // 首次：系统弹框并立即返回 false，用户还没去开，不能马上显示「重新打开」；等用户离开 App 再回来才算（observe）。
            // 不是首次：系统不再弹框，直接带去系统设置
            if !CGRequestScreenCaptureAccess() {
                if first { screenPromptPending = true; leftSincePrompt = false } else { openSettings("Privacy_ScreenCapture") }
            }
        case "automation":
            // 没决定过：向系统事件要一次授权（系统弹「允许 Familiar 控制系统事件」）；其余去系统设置。阻塞调用，放到后台线程
            if automationState() == "not_determined" {
                _ = await Task.detached { automationState(ask: true) }.value
            } else { openSettings("Privacy_Automation") }
        case "accessibility", "accessibility_computer":
            UserDefaults.standard.set(true, forKey: "perm.ax_requested")
            // 弹系统的"要在辅助功能里打开"提示框；已请求过时系统不再弹，直接去系统设置
            let opts = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
            if !AXIsProcessTrustedWithOptions(opts) { openSettings("Privacy_Accessibility") }
        case "input_monitoring":
            UserDefaults.standard.set(true, forKey: "perm.input_requested")
            // 输入监控没有请求 API，直接打开系统设置面板
            openSettings("Privacy_ListenEvent")
        case "notifications":
            _ = await Notifier.shared.requestAuthNow()
        default:
            open(item)
        }
        changed()
    }

    static func open(_ item: String) {
        if let a = itemAnchor[item] { openSettings(a) }
    }

    /// 重开 App（屏幕录制授权要重开才生效）
    static func relaunch() {
        let url = Bundle.main.bundleURL
        let cfg = NSWorkspace.OpenConfiguration()
        cfg.createsNewApplicationInstance = true
        NSWorkspace.shared.openApplication(at: url, configuration: cfg) { _, _ in
            DispatchQueue.main.async { NSApp.terminate(nil) }
        }
    }

    static let changedNote = Notification.Name("pam.permissions.changed")
    private static var observing = false

    /// 档位或授权状态可能变了：推给页面（WebView 监听）并重报 node.register（CoreClient 监听，状态没变不重报）
    static func changed() {
        Task { @MainActor in
            let snap = await snapshot()
            NotificationCenter.default.post(name: changedNote, object: nil, userInfo: snap)
        }
    }

    /// App 回到前台时重读一遍（4.7）
    static func observe() {
        guard !observing else { return }
        observing = true
        NotificationCenter.default.addObserver(forName: NSApplication.didResignActiveNotification, object: nil, queue: .main) { _ in
            Task { @MainActor in if screenPromptPending { leftSincePrompt = true } }
        }
        NotificationCenter.default.addObserver(forName: NSApplication.didBecomeActiveNotification, object: nil, queue: .main) { _ in
            Task { @MainActor in
                if screenPromptPending && leftSincePrompt {  // 首次系统框之后用户去过别处（多半是系统设置）
                    screenPromptPending = false
                    if !CGPreflightScreenCaptureAccess() { sentToScreenSettings = true }
                }
                changed()
            }
        }
    }

    /// 缺系统授权时回给模型的话（4.11），不弹授权框
    nonisolated static func missingText(_ item: String) -> String {
        // 入口只在 Mac 版的「设置 > 权限 / 通知」里有（web 权限页只在 macOS 壳里显示），所以写明是这台 Mac 上的 App
        switch item {
        case "screen_recording": return L("这台 Mac 还没给 %1$@ 开启屏幕录制，可以在这台 Mac 上打开 %1$@，到 设置 > 权限 里开启。", productName)
        case "full_disk_access": return L("这台 Mac 还没给 %1$@ 开启完全磁盘访问权限，可以在这台 Mac 上打开 %1$@，到 设置 > 权限 里开启。", productName)
        case "accessibility": return L("这台 Mac 还没给 %1$@ 开启辅助功能，点击和按键做不了，可以在这台 Mac 上打开 %1$@，到 设置 > 权限 里开启。", productName)
        case "automation": return L("这台 Mac 还没允许 %1$@ 操作这个 App（自动化），可以在这台 Mac 上打开 %1$@，到 设置 > 权限 里开启。", productName)
        case "notifications": return L("这台 Mac 还没允许 %1$@ 发通知，可以在这台 Mac 上打开 %1$@，到 设置 > 通知 里开启。", productName)
        case "screen_recording_computer": return L("这台 Mac 还没给 %1$@ 开启屏幕录制（computer.screenshot 命令需要），可以在这台 Mac 上打开 %1$@，到 设置 > 权限 里开启。", productName)
        case "accessibility_computer": return L("这台 Mac 还没给 %1$@ 开启辅助功能（鼠标、键盘、读屏命令需要），可以在这台 Mac 上打开 %1$@，到 设置 > 权限 里开启。", productName)
        case "location": return L("这台 Mac 还没允许 %1$@ 使用位置，可以在“系统设置 › 隐私与安全性 › 定位服务”里打开 %1$@。", productName)
        case "location_services": return L("这台 Mac 的定位服务关着，可以在“系统设置 › 隐私与安全性 › 定位服务”里打开。")
        case "input_monitoring": return L("这台 Mac 还没给 %1$@ 开启输入监控（键盘输入和鼠标事件需要），可以在这台 Mac 上打开 %1$@，到 设置 > 权限 里开启。", productName)
        default: return L("这台 Mac 还没给 %1$@ 开启需要的权限，可以在这台 Mac 上打开 %1$@，到 设置 > 权限 里开启。", productName)
        }
    }

    // MARK: 引导

    static func title(_ k: Kind) -> String {
        switch k {
        case .screen: return L("需要屏幕录制权限")
        case .automation: return L("需要自动化权限")
        case .files: return L("需要文件访问权限")
        case .accessibility: return L("需要辅助功能权限")
        }
    }

    static func body(_ k: Kind) -> String {
        switch k {
        case .screen: return L("要让 %1$@ 看到你的屏幕，请在“系统设置 › 隐私与安全性 › 屏幕与系统录音”里打开 %1$@，然后重新打开 %1$@。", appTitle)
        case .automation: return L("要让 %1$@ 操作其他 App，请在“系统设置 › 隐私与安全性 › 自动化”里允许 %1$@ 控制对应的 App。", appTitle)
        case .files: return L("要让 %1$@ 读写这个位置，请在“系统设置 › 隐私与安全性 › 完全磁盘访问权限”里打开 %1$@。", appTitle)
        case .accessibility: return L("要让 %1$@ 点击和输入，请在“系统设置 › 隐私与安全性 › 辅助功能”里打开 %1$@。", appTitle)
        }
    }

    /// 缺权限时调用：每种系统授权只引导一次（弹框，或在后台时发一条通知），记在 perm.guided.<授权>，重启后也不再弹。
    /// 之后缺授权只靠命令结果里的 permission_missing + missingText 告诉 Core，由助理在聊天里说；权限页的「去开启」走 request / open，不经这里。
    static func guide(_ k: Kind) {
        let d = UserDefaults.standard
        guard !ConsentOnce.guided(d, k.rawValue) else { return }
        // agent 动作里不弹系统授权框（4.11），只引导去系统设置；首次授权框由权限页「去开启」触发
        guard Shell.foreground, let w = Shell.mainWindow else {
            guard Store.notifyAllowed(nil), PushGate.pushes("blocked") else { return }  // 总开关或「推到系统通知的事」里关了「等你处理的事」就不发（§4.7、docs/design/push.md）；没提示出去不算引导过
            ConsentOnce.markGuided(d, k.rawValue)
            Notifier.shared.post(id: "perm:\(k.rawValue)", thread: "permissions", title: title(k), body: body(k), route: "settings:\(anchor(k))")
            return
        }
        ConsentOnce.markGuided(d, k.rawValue)
        let a = NSAlert()
        a.messageText = title(k)
        a.informativeText = body(k)
        a.addButton(withTitle: L("打开系统设置"))
        a.addButton(withTitle: L("以后再说"))
        Task { if await AppLock.shared.present(a, on: w) == .alertFirstButtonReturn { openSettings(anchor(k)) } }  // 应用锁锁着时等解锁再弹
    }

    /// 从命令失败信息里认出是缺了哪种系统授权
    nonisolated static func kind(forError text: String) -> Kind? {
        if text.contains("-1743") || text.localizedCaseInsensitiveContains("not authorized to send apple events") { return .automation }
        if text.contains("-25211") || text.localizedCaseInsensitiveContains("assistive access") { return .accessibility }
        if text.localizedCaseInsensitiveContains("operation not permitted") { return .files }
        return nil
    }
}
