// 应用锁（specs/app-lock.md）：LocalAuthentication .deviceOwnerAuthentication（触控 ID 或 Mac 登录密码），App 不碰任何密码。
// 设置存 UserDefaults：app_lock.enabled、app_lock.after_s（照 Muse AppLockTimeout：0 / 60 / 300 / 900，默认 900）。“离开时刻”只在内存（ContinuousClock，含睡眠）。
// 照 Muse Android（settings-re/muse-android.md §7）：开关打开、关闭都先验证；锁屏是 Logo、「应用已锁定」、说明、「解锁」。Muse macOS 有没有应用锁未取证。
// 何时锁（§3.9）：冷启动必锁；失去活跃 / 睡眠 / 切换用户记离开，「立即」当场盖；后台到点就盖（窗口在后台也看得见）；回来时超时才锁。
// 锁屏是盖在 WKWebView 上的 SwiftUI 层（AppLockOverlay），下面的页面、连接、流式回复照常运行。
// 锁着时不在主窗口上弹 sheet（节点命令确认、下载失败、系统授权引导）：present(_:) 等解锁后再弹；锁上时已经弹着的，先收起，解锁后原样再弹（§3.5、§3.10）。
// 应用锁模块关着只是不能再打开（set 回 module_off）：已经开着的照常锁，在这台 Mac 上解锁后自己关（不能从别的设备远程解除）。
// 桥（WebView.swift）：app_lock.get → {enabled, after_s, available, biometry}；app_lock.set {enabled?, after_s?} → {ok, reason?}；app_lock.verify → {ok}（保留给旧页面）。
import AppKit
import Combine
import LocalAuthentication
import WebKit
// 不在这里 import SwiftUI：两者同文件会拉进 _LocalAuthentication_SwiftUI 跨模块覆盖层，本机 CLT 的 SDK 与编译器版本不配套会编不过。锁屏视图在 AppLockView.swift。

@MainActor
final class AppLock: ObservableObject {
    static let shared = AppLock()
    static let afterOptions = [0, 60, 300, 900]
    static let afterDefault = 900

    /// unlock：锁屏解锁；toggle：应用锁页开、关开关（Muse 两种情况弹同一个验证）；dataOp：重置、恢复数据前（R3-37，不看应用锁开没开）
    enum Purpose { case unlock, toggle, dataOp
        var reason: String {
            switch self {
            // 系统显示为 "<appname>" is trying to <reason>.，理由用小写动宾短语；按钮「解锁」英文要大写，分两个键
            case .unlock: return L("解锁（系统验证理由）")
            case .toggle: return L("修改应用锁设置")
            case .dataOp: return L("重置或恢复 Familiar 的数据")
            }
        }
    }
    enum Result { case success, cancelled, lockout, noPassword, failed }
    enum Hint { case tooMany, failed }

    @Published private(set) var locked = false
    @Published var hint: Hint?
    @Published private(set) var touchID = false
    private var waiters: [CheckedContinuation<Void, Never>] = []
    /// 锁上时被收起的 sheet：解锁后再弹
    private var suspended: [ObjectIdentifier: NSAlert] = [:]
    private static let suspendedCode = NSApplication.ModalResponse(rawValue: 9_001)
    private(set) var authenticating = false
    private var prompted = false
    private var leftAt: ContinuousClock.Instant?
    private var timer: Timer?

    private let d = UserDefaults.standard
    /// 用户在这台 Mac 的应用锁页设的开关
    var configured: Bool { d.bool(forKey: "app_lock.enabled") }
    /// 锁只跟这台 Mac 自己的开关走：别的设备关掉「应用锁」模块不会解开这里的锁
    var enabled: Bool { configured }
    /// 模块确定关着（hello_ok.modules / modules.updated 记下的，存 app_lock.module_off，冷启动按上次的）
    var moduleOff: Bool { d.bool(forKey: "app_lock.module_off") }
    /// Core 下发模块表：只记下关没关（关着时不能再打开），不动已经开着的锁
    func setModules(_ modules: [String: Any]?) {
        guard let off = AppLockModule.off(modules) else { return }
        d.set(off, forKey: "app_lock.module_off")
    }
    var afterS: Int { let v = d.object(forKey: "app_lock.after_s") as? Int ?? Self.afterDefault; return Self.afterOptions.contains(v) ? v : Self.afterDefault }

    private init() {
        refreshBiometry()
        if enabled { locked = true }  // 冷启动：不知道离开了多久，一律先锁
        let nc = NotificationCenter.default, ws = NSWorkspace.shared.notificationCenter
        nc.addObserver(forName: NSApplication.willResignActiveNotification, object: nil, queue: .main) { _ in Task { @MainActor in AppLock.shared.left() } }
        nc.addObserver(forName: NSApplication.didBecomeActiveNotification, object: nil, queue: .main) { _ in Task { @MainActor in AppLock.shared.cameBack() } }
        for n in [NSWorkspace.willSleepNotification, NSWorkspace.sessionDidResignActiveNotification] {
            ws.addObserver(forName: n, object: nil, queue: .main) { _ in Task { @MainActor in AppLock.shared.left(force: true) } }
        }
        for n in [NSWorkspace.didWakeNotification, NSWorkspace.sessionDidBecomeActiveNotification] {
            ws.addObserver(forName: n, object: nil, queue: .main) { _ in Task { @MainActor in AppLock.shared.cameBack() } }
        }
    }

    /// 能力预检；biometryType 只有 canEvaluatePolicy 之后才准
    func available() -> (ok: Bool, noPassword: Bool) {
        let c = LAContext()
        var err: NSError?
        let ok = c.canEvaluatePolicy(.deviceOwnerAuthentication, error: &err)
        touchID = c.biometryType == .touchID
        return (ok, (err as? LAError)?.code == .passcodeNotSet)
    }
    func refreshBiometry() { _ = available() }

    func setEnabled(_ on: Bool) {
        d.set(on, forKey: "app_lock.enabled")
        if !on { unlock() }
    }
    func setAfter(_ s: Int) { d.set(Self.afterOptions.contains(s) ? s : Self.afterDefault, forKey: "app_lock.after_s") }

    private func left(force: Bool = false) {
        guard enabled, !locked, force || !authenticating else { return }
        leftAt = .now
        if AppLockModule.lockOnLeave(afterS: afterS) { lock(); return }
        // 窗口在后台仍然看得见：到点就盖上，不等回来
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: TimeInterval(afterS), repeats: false) { _ in
            Task { @MainActor in if !NSApp.isActive { AppLock.shared.lock() } }
        }
    }

    private func cameBack() {
        guard enabled else { leftAt = nil; return }
        if authenticating { return }
        let a = available()
        if !a.ok && a.noPassword {  // §3.8：Mac 没有登录密码了，验证永远过不了，自动关掉
            setEnabled(false)
            alert(L("这台 Mac 已没有登录密码，应用锁已自动关闭。"), nil)
            return
        }
        timer?.invalidate(); timer = nil
        if let t = leftAt {
            leftAt = nil
            if AppLockModule.lockOnReturn(away: ContinuousClock.now - t, afterS: afterS) { lock() }
        }
        if locked && !prompted { prompted = true; Task { _ = await authenticate(.unlock) } }
    }

    private func lock() {
        timer?.invalidate(); timer = nil
        if !locked { prompted = false; hint = nil }
        locked = true
        // 已经弹着的 sheet 收起来（它在锁屏层上面，还能按回车点默认按钮）；我们自己的 NSAlert 解锁后再弹，文件选择框直接取消
        if let w = Shell.mainWindow { for sh in w.sheets { w.endSheet(sh, returnCode: Self.suspendedCode) } }
        // 键盘焦点从页面拿走，锁着时按键不进输入框
        Shell.web?.window?.makeFirstResponder(nil)
        Shell.pushAttention()
    }
    private func unlock() {
        locked = false; hint = nil; leftAt = nil; timer?.invalidate(); timer = nil
        Shell.ensureWebFocus()  // 锁上时把 first responder 清成了窗口本身，解锁后还给页面，否则输入框点了也打不了字
        Shell.focusComposer()
        Shell.pushAttention()
        let w = waiters; waiters = []
        w.forEach { $0.resume() }
    }

    /// 等到没锁再继续（没开应用锁或已解锁时立刻返回）
    func waitUnlocked() async {
        while locked { await withCheckedContinuation { waiters.append($0) } }
    }

    /// present(until:) 到点还没回应时的返回值
    static let expiredCode = NSApplication.ModalResponse(rawValue: 9_002)

    /// 在主窗口上弹 NSAlert sheet：锁着时先等解锁；弹着时被锁上就收起，解锁后再弹同一个。没有主窗口时 runModal。
    /// until：到点还没回应就收起（排在别的 sheet 后面没轮到也算），返回 expiredCode；锁着等到过点也不再弹。
    /// visibleFor：挂出来之后最多等这么久（从真正挂到窗口上算，排队、锁着的时间不算）。调用方的 Task 被取消时也收起、返回 expiredCode。
    func present(_ a: NSAlert, on window: NSWindow? = nil, until deadline: Date? = nil, visibleFor: TimeInterval? = nil) async -> NSApplication.ModalResponse {
        let stop = StopFlag()
        return await withTaskCancellationHandler {
            while true {
                if stop.on { return Self.expiredCode }
                if let d = deadline {
                    while locked { if Date() >= d || stop.on { return Self.expiredCode }; try? await Task.sleep(nanoseconds: 300_000_000) }
                    if Date() >= d { return Self.expiredCode }
                } else {
                    await waitUnlocked()
                }
                guard let w = window ?? Shell.mainWindow else { return a.runModal() }
                let timer: Task<Void, Never>? = deadline != nil || visibleFor != nil ? Task { @MainActor in
                    var shownAt: Date?
                    while !Task.isCancelled {  // 排队中的 sheet 还没挂上：等它挂上再收
                        let on = w.sheets.contains(a.window)
                        if on, shownAt == nil { shownAt = Date() }
                        let late = deadline.map { Date() >= $0 } ?? false
                        let stale: Bool = { guard let v = visibleFor, let t = shownAt else { return false }; return Date().timeIntervalSince(t) >= v }()
                        if on, late || stale || stop.on { w.endSheet(a.window, returnCode: Self.expiredCode) }
                        try? await Task.sleep(nanoseconds: 300_000_000)
                    }
                } : nil
                let r: NSApplication.ModalResponse = await withCheckedContinuation { c in a.beginSheetModal(for: w) { c.resume(returning: $0) } }
                timer?.cancel()
                if r != Self.suspendedCode { return r }
            }
        } onCancel: {
            stop.set()
        }
    }

    /// 锁屏「解锁」按钮、出现时自动弹
    func unlockTapped() { prompted = true; Task { _ = await authenticate(.unlock) } }

    /// 每次新建一个 LAContext；只在 App 活跃时发起
    func authenticate(_ p: Purpose) async -> Result {
        guard !authenticating else { return .cancelled }
        guard NSApp.isActive else { prompted = false; return .cancelled }  // 下次回到前台再弹
        authenticating = true
        defer { authenticating = false }
        let c = LAContext()
        let r: Result
        do {
            r = try await c.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: p.reason) ? .success : .failed
        } catch let e as LAError {
            switch e.code {
            case .userCancel, .systemCancel, .appCancel: r = .cancelled
            case .biometryLockout: r = .lockout
            case .passcodeNotSet: r = .noPassword
            default: r = .failed
            }
        } catch { r = .failed }
        if p == .unlock {
            switch r {
            case .success: unlock()
            case .noPassword: setEnabled(false); alert(L("这台 Mac 已没有登录密码，应用锁已自动关闭。"), nil)
            case .lockout: hint = .tooMany
            case .failed: hint = .failed
            case .cancelled: break
            }
        }
        return r
    }

    // MARK: 桥

    func snapshot() -> [String: Any] {
        let a = available()
        return ["enabled": configured, "after_s": afterS, "available": a.ok || !a.noPassword, "biometry": touchID ? "touch_id" : "none", "module_off": moduleOff]
    }

    /// 打开、关闭都先验证，过了才保存（照 Muse）；改时间直接保存。
    /// 关闭时这台 Mac 已没有登录密码：没法验证，直接关（自定，否则开关永远关不掉）
    func set(enabled want: Bool?, afterS s: Int?) async -> [String: Any] {
        if let s { setAfter(s) }
        guard let want else { return ["ok": true] }
        if want == configured { return ["ok": true] }
        if !AppLockModule.canTurnOn(want: want, moduleOff: moduleOff) { return ["ok": false, "reason": "module_off"] }
        let a = available()
        if !a.ok && a.noPassword {
            if want { noPasswordAlert(); return ["ok": false, "reason": "not_available"] }
            setEnabled(false); return ["ok": true]
        }
        switch await authenticate(.toggle) {
        case .success: setEnabled(want); return ["ok": true]
        case .cancelled: return ["ok": false, "reason": "cancelled"]
        case .noPassword:
            if want { noPasswordAlert(); return ["ok": false, "reason": "not_available"] }
            setEnabled(false); return ["ok": true]
        default: return ["ok": false, "reason": "failed"]
        }
    }

    func verify() async -> [String: Any] {
        guard enabled else { return ["ok": true] }
        let r = await authenticate(.toggle)
        if r == .noPassword {  // §3.8：和解锁、回前台两条路径一样提示一次
            setEnabled(false)
            alert(L("这台 Mac 已没有登录密码，应用锁已自动关闭。"), nil)
            return ["ok": true]
        }
        return ["ok": r == .success]
    }

    /// device.verify：重置、恢复前的系统验证（触控 ID 或登录密码），应用锁关着也验。这台 Mac 没设登录密码就没法验，放行（Core 侧照样只认 macOS / Android 连接）
    func verifyDataOp() async -> [String: Any] {
        let r = await authenticate(.dataOp)
        return ["ok": r == .success || r == .noPassword, "reason": "\(r)"]
    }

    private func noPasswordAlert() { alert(L("这台 Mac 没有设置登录密码"), L("应用锁要用触控 ID 或 Mac 登录密码验证。设置登录密码后再开启。")) }

    private func alert(_ title: String, _ text: String?) {
        let a = NSAlert()
        a.messageText = title
        if let text { a.informativeText = text }
        a.addButton(withTitle: L("知道了"))
        Task { _ = await present(a) }
    }
}

/// 调用方的 Task 被取消（Core 停了这条命令）：确认框收起
private final class StopFlag: @unchecked Sendable {
    private let lock = NSLock()
    private var v = false
    var on: Bool { lock.lock(); defer { lock.unlock() }; return v }
    func set() { lock.lock(); v = true; lock.unlock() }
}
