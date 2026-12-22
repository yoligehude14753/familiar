// 自动化授权门（MVP T5：osascript 调 System Events 时系统弹「Familiar 想控制 System Events」，命令一直挂到 120 s 超时，Agent 不知道在等人点）。
// 根因：system.run / system.applescript 起的 osascript 发 AppleEvent，目标 App 还没被授权过时 TCC 弹框并把这次发送卡住，
// NodeCommands.exec 只等子进程退出，看不出它在等人。这里按目标 App 用 AEDeterminePermissionToAutomateTarget（不弹框）读授权：
//   1. 执行前：脚本里点名的 App 有「没决定过」的 → 不执行，由本 App 把系统授权框弹出来，立刻回 permission_missing + 一句人话；
//   2. 执行中：目标 App 当时没在运行读不到（procNotFound）、脚本把它拉起来之后才弹框的 → 每秒再读一次，读到就结束子进程并同样回话。
// 已拒绝（-1743）不归这里：命令会立刻失败，由 SystemAccess.kind(forError:) 认出来。只依赖 ScreenModel（纯逻辑），可单独编译测试。
import AppKit
import ApplicationServices
import Foundation

enum AutomationGate {
    /// 读某个 App 的自动化授权；返回 granted / denied / not_determined / unknown（目标没在运行等读不到的情况）
    typealias StateFn = @Sendable (String) -> String

    // MARK: 脚本里要操作哪些 App（纯逻辑）

    /// shell 命令里经 osascript 点名的 App；没有 osascript 就是空（普通命令不查）。命令行里引号常写成 \"，先还原再认
    static func targets(shell cmd: String) -> [String] {
        guard cmd.range(of: "osascript", options: .caseInsensitive) != nil else { return [] }
        return ScreenModel.scriptApps(cmd.replacingOccurrences(of: "\\\"", with: "\"").replacingOccurrences(of: "\\'", with: "'"))
    }

    /// AppleScript / JXA 原文里点名的 App
    static func targets(script: String) -> [String] { ScreenModel.scriptApps(script) }

    /// 第一个还在等用户决定的 App（没有返回 nil）
    static func waiting(_ apps: [String], state: StateFn = AutomationGate.read) -> String? {
        apps.first { state($0) == "not_determined" }
    }

    // MARK: 读系统授权

    /// App 名 / bundle id → bundle id：先看正在运行的，再按名字找装在哪（同 AppleScript 的找法）
    static func bundleID(_ app: String) -> String? {
        let q = app.lowercased()
        if let hit = ["system events": "com.apple.systemevents", "finder": "com.apple.finder"][q] { return hit }
        if let r = NSWorkspace.shared.runningApplications.first(where: { $0.bundleIdentifier?.lowercased() == q || $0.localizedName?.lowercased() == q }) {
            return r.bundleIdentifier
        }
        if NSWorkspace.shared.urlForApplication(withBundleIdentifier: app) != nil { return app }
        return NSWorkspace.shared.fullPath(forApplication: app).flatMap { Bundle(path: $0)?.bundleIdentifier }
    }

    /// 本 App（连同它起的 osascript）对这个 App 的自动化授权。ask=true 时没决定过就弹系统授权框并一直等到用户选完（阻塞，别在主线程调）
    static func state(_ app: String, ask: Bool) -> String {
        guard let bid = bundleID(app) else { return "unknown" }
        var addr = AEAddressDesc()
        let made = bid.withCString { AECreateDesc(DescType(typeApplicationBundleID), $0, bid.utf8.count, &addr) }
        guard made == noErr else { return "unknown" }
        defer { AEDisposeDesc(&addr) }
        switch AEDeterminePermissionToAutomateTarget(&addr, AEEventClass(typeWildCard), AEEventID(typeWildCard), ask) {
        case noErr: return "granted"
        case OSStatus(errAEEventNotPermitted): return "denied"
        case OSStatus(errAEEventWouldRequireUserConsent): return "not_determined"
        default: return "unknown"  // procNotFound：目标没在运行，读不到
        }
    }

    /// 不弹框地读一次
    static let read: StateFn = { state($0, ask: false) }

    /// 让系统把授权框弹出来（已经弹着的不会再弹一个：用户选完两边一起返回）。不等结果
    static let prompt: @Sendable (String) -> Void = { app in
        DispatchQueue.global().async { _ = state(app, ask: true) }
    }

    /// 回给模型的话：一句说清电脑上弹了什么框、要他做什么、命令执行到哪了
    static func waitingText(_ app: String, started: Bool) -> String {
        started
            ? L("这台 Mac 上弹出了系统授权框「%1$@ 想控制 %2$@」，在等人点。请在电脑上点「允许」，点完告诉我再重跑；这条命令已经中止，没有跑完。", appTitle, app)
            : L("这台 Mac 上弹出了系统授权框「%1$@ 想控制 %2$@」，在等人点。请在电脑上点「允许」，点完告诉我再重跑；这条命令还没有执行。", appTitle, app)
    }

    /// 执行前：有 App 在等用户决定就不执行，把系统授权框弹出来，返回要回给模型的话；都决定过（或读不到）返回 nil
    static func preflight(_ apps: [String], state: StateFn = AutomationGate.read, onHit: (String) -> Void = AutomationGate.prompt) -> String? {
        guard let app = waiting(apps, state: state) else { return nil }
        onHit(app)
        return waitingText(app, started: false)
    }

    // MARK: 命令跑着的时候盯着

    /// 子进程跑着的时候每隔 every 秒读一次：出现「在等用户决定」就结束子进程（连同它的子进程，不留一个等授权的 osascript 在后台），hit 是等的那个 App
    final class Watch: @unchecked Sendable {
        private let apps: [String], every: Double, state: StateFn, onHit: @Sendable (String) -> Void
        private let lock = NSLock()
        private var timer: DispatchSourceTimer?
        private var found: String?

        init(_ apps: [String], every: Double = 1, state: @escaping StateFn = AutomationGate.read,
             onHit: @escaping @Sendable (String) -> Void = AutomationGate.prompt) {
            self.apps = apps; self.every = every; self.state = state; self.onHit = onHit
        }

        var hit: String? { lock.lock(); defer { lock.unlock() }; return found }

        func start(_ proc: Process) {
            guard !apps.isEmpty else { return }
            let t = DispatchSource.makeTimerSource(queue: .global())
            t.schedule(deadline: .now() + every, repeating: every)
            t.setEventHandler { [weak self] in
                guard let self, proc.isRunning, let app = AutomationGate.waiting(self.apps, state: self.state) else { return }
                self.lock.lock(); self.found = app; self.lock.unlock()
                self.stop()
                AutomationGate.kill(proc)
                self.onHit(app)
            }
            lock.lock(); timer = t; lock.unlock()
            t.resume()
        }

        func stop() {
            lock.lock(); let t = timer; timer = nil; lock.unlock()
            t?.cancel()
        }
    }

    /// 结束子进程和它直接起的进程（zsh -lc 起的 osascript）。先停住父进程再清它的子进程：不然 zsh 会接着跑命令里后面的部分
    static func kill(_ proc: Process) {
        let pid = proc.processIdentifier
        Darwin.kill(pid, SIGSTOP)
        let k = Process()
        k.executableURL = URL(fileURLWithPath: "/usr/bin/pkill")
        k.arguments = ["-TERM", "-P", String(pid)]
        k.standardOutput = FileHandle.nullDevice
        k.standardError = FileHandle.nullDevice
        if (try? k.run()) != nil { k.waitUntilExit() }
        Darwin.kill(pid, SIGTERM)
        Darwin.kill(pid, SIGCONT)
    }
}
