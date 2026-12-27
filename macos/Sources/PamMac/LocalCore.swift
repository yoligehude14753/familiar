// 这台 Mac 上跑的那台 Familiar（本机核）的唯一入口：launchd uk.yoliyoli.pam-solo、数据 ~/.pam-solo、端口 18820
// （渠道包由 AppVariant 从 Info.plist 覆盖 label / 目录 / 端口）。
// 旧的 HA 本地核（uk.yoliyoli.pam-core、~/.pam-core、18810）已经彻底废弃：不起、不回落、连端口都不再问——
// 一台设备只连一台 Core，端口上答话的不是绑定的那台就不接（docs/design/one-core-per-user.md）。
// 首次安装 / 换新代码（更新后不重启 launchd 服务就跑旧代码）/ 等就绪 / 启不来的原因诊断都在这里。
// 纯逻辑（诊断判定与日志尾巴）测试：bash macos/scripts/test_local_core.sh
import Combine
import Darwin
import Foundation

/// 包内 Core 运行时的位置（install-core / renew-core / run-core 都在这下面）；LaunchAgent 的诊断信息也用这里的路径
enum LocalCore {
    static var runtimeURL: URL { Bundle.main.resourceURL!.appendingPathComponent("Core") }
    /// 页面里显示的本机服务标识（WebView 注入 __PAM_NATIVE__.launchd）：现在常驻的只有本机核这一个
    static let label = AppVariant.current.soloLabel
    static var logURL: URL { SoloCore.logURL }
}

/// 「在这台 Mac 上运行」（user journey 2.5）：同一个包内 installer 以 PAM_STANDALONE=1 装成 launchd 常驻服务
/// （label uk.yoliyoli.pam-solo、数据 ~/.pam-solo、端口 18820），不要 ha.toml、没有云端 peer，自己就是唯一主核。
/// 装好后 AppState.adoptSoloCore 把它记成已接管的自有机器，之后每次启动直接连它。

/// 本机核「装 / 拉起 / 就绪」的唯一状态机（P6 的壳侧一半）。
///
/// 为什么要有它：以前壳里三处各记各的——FirstOpenView 的 SoloInstall.step / failed（安装那一屏）、
/// AppState 的选路循环（连不上就一直转）、LocalCore.kickService 的返回值（只写进日志）。后台的
/// kickService 把服务拉起来、端口真的开始答话之后，安装那一屏的失败态还挂着（用户看到一张永远失败的卡，
/// 其实本机核早就在服务了 —— 这就是 P6 的「假死 UI」）。
///
/// 现在只有这一处状态：谁把本机核弄起来、谁让它失败，都往这里写；界面订阅它，进入 .ready 即清掉失败态。
/// 订阅方式两条路都给了：SwiftUI / Combine 直接观察这个 ObservableObject，非 UI 代码听
/// NotificationCenter 的 `SoloReadinessState.changed`（W07 的 SoloInstall 与 AppState 各接一行即可）。
@MainActor
final class SoloReadinessState: ObservableObject {
    enum Phase: Equatable {
        case idle                 // 没在装、也没在拉
        case installing(Int)      // 安装中（0 = 装 runtime，1 = 等 /v1/health 就绪）
        case retrying(Date)       // 后台 kickService / 重试中：按钮置灰显示「正在重试…」
        case ready(String)        // 本机核在服务（地址）
        case failed(String)       // 上一次尝试失败（分类原因；原文由安装那一屏自己留）

        /// 通知里用的稳定标识（跨文件订阅不认 Swift 枚举值）
        var key: String {
            switch self {
            case .idle: return "idle"
            case .installing: return "installing"
            case .retrying: return "retrying"
            case .ready: return "ready"
            case .failed: return "failed"
            }
        }
    }

    static let shared = SoloReadinessState()
    /// userInfo："phase"（Phase.key）、可选 "url"、"reason"
    static let changed = Notification.Name("solo.readiness.changed")

    @Published private(set) var phase: Phase = .idle
    /// 最近一次失败的原因（就绪时清空）
    @Published private(set) var failure: String?

    /// 正在重试（按钮据此置灰）
    var isRetrying: Bool { if case .retrying = phase { return true }; return false }
    var isReady: Bool { if case .ready = phase { return true }; return false }

    func set(_ p: Phase) {
        // 已经就绪之后，晚到的失败（另一次 kick 的旧结果）不许把界面打回失败态
        if case .ready = phase, case .failed = p { return }
        phase = p
        switch p {
        case .failed(let why): failure = why
        case .ready: failure = nil      // P6：已就绪即清掉失败态
        default: break
        }
        var info: [String: Any] = ["phase": p.key]
        if case .ready(let url) = p { info["url"] = url }
        if case .failed(let why) = p { info["reason"] = why }
        NotificationCenter.default.post(name: Self.changed, object: nil, userInfo: info)
    }

    func reset() { set(.idle) }
}

enum SoloCore {
    static let port = AppVariant.current.soloPort
    static let label = AppVariant.current.soloLabel
    static let url = AppVariant.current.soloURL
    static var dataURL: URL { URL(fileURLWithPath: SecretFile.home).appendingPathComponent(AppVariant.current.soloHome) }
    static var logURL: URL { dataURL.appendingPathComponent("pam-core.log") }
    /// 本机核的本机回环口令文件（core/src/pam/runtime/core_lock.py 写的 0600 core.json，见 LocalAuth.swift）
    static var coreInfoURL: URL { LocalAuth.infoURL }
    static var plistURL: URL {
        URL(fileURLWithPath: SecretFile.home).appendingPathComponent("Library/LaunchAgents/\(label).plist")
    }

    /// plist 文件在（不判断它指向的路径还在不在）：移除入口、诊断这类「用户还要看到」的地方用它
    static var agentPresent: Bool { FileManager.default.fileExists(atPath: plistURL.path) }

    /// 已经装好、而且 plist 指向的路径都还在：再点「在这台 Mac 上运行」只等它就绪，不重装（FIX-MAC-AGENT）。
    /// 以前只判文件在不在：一条指着已经被移动的 .app 的 plist 被当成「装好了」，ensureRunning 直接去 bootstrap 它，
    /// launchd 每 10 秒重试一次、Core 永远起不来（用户机上 runs=2276）。
    static var installed: Bool { if case .healthy = LaunchAgent.verdict(at: plistURL, label: label) { return true }; return false }

    /// 包里的 Core 运行时就绪没：run-core 在、可执行（更新 / 移动 .app 之后这里变 false）
    static var coreReady: Bool {
        FileManager.default.isExecutableFile(atPath: LocalCore.runtimeURL.appendingPathComponent("run-core").path)
    }

    /// 跑 installer --apply（里面会 uv 装 Python 3.12 和锁定依赖，第一次要几分钟）；阻塞，调用方放到后台
    static func install() throws {
        try requireCoreRuntime()
        // 用户明确要在这台 Mac 上重新运行：之前加入别的 Familiar 时留下的退休标记不再拦（存档里的旧数据留着）
        try? FileManager.default.removeItem(at: dataURL.appendingPathComponent(RetireMarker.name))
        let installer = LocalCore.runtimeURL.appendingPathComponent("install-core")
        guard FileManager.default.fileExists(atPath: installer.path) else {
            throw CoreError.bad(L("这个安装包缺了在这台 Mac 上运行 Familiar 要用的部分，请用完整安装包"))
        }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/bash")
        p.arguments = [installer.path, "--apply"]
        var env = ProcessInfo.processInfo.environment
        env["PAM_STANDALONE"] = "1"
        env["PAM_CORE_RUNTIME"] = LocalCore.runtimeURL.path
        env["PAM_LOCAL_HOME"] = dataURL.path
        env["PAM_PORT"] = String(port)
        env["PAM_CORE_LABEL"] = label
        env["PAM_LOCALE"] = Bundle.main.object(forInfoDictionaryKey: "PamLocale") as? String ?? "zh"
        env.removeValue(forKey: "PAM_HA_CONFIG")
        p.environment = env
        let errors = Pipe()
        p.standardOutput = FileHandle.nullDevice
        p.standardError = errors
        try p.run()
        let errorData = errors.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        guard p.terminationStatus == 0 else {
            throw CoreError.bad(String(decoding: errorData, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines))
        }
    }

    // MARK: 登录项自愈（FIX-MAC-AGENT）

    /// 写 plist 之前先问一句：这一版包里的 Core 真的在吗（run-core 可执行 + Core 目录在）。
    /// 不在就不写——plist 一旦指到不存在的目录，launchd 在 spawn 阶段 chdir 就失败（EX_CONFIG=78），
    /// run-core 连一行都跑不到，而 KeepAlive 会一直重试。顺手把指向死路径的旧登记拔掉（不留一条会自己重启的坏 agent）。
    static func requireCoreRuntime() throws {
        guard coreReady else {
            _ = healAgent()  // coreReady == false：只会 bootout + 把坏 plist 挪走，不会去写新的
            throw CoreError.bad(L("这个安装包缺了在这台 Mac 上运行 Familiar 要用的部分，请用完整安装包"))
        }
    }

    /// 启动（或本机核安装 / 更新）前后跑一次：自家 plist 还指着已经不存在的路径时，launchd 会按 ThrottleInterval
    /// 一直重试（用户机上实测 10 s 一次、runs=2276），而 spawn 阶段的 chdir 失败发生在 exec 之前，
    /// run-core / renew-core 的判断一律无效。所以在这里先 bootout 把重试停住，能重写就按本 App 的 Core 路径重写，
    /// Core 没就绪就把坏 plist 挪走。只动「label 是我们的、PAMManagedBy 也是我们的」那一份。
    @discardableResult
    static func healAgent() -> LaunchAgentRepair.Result {
        let result = LaunchAgentRepair.run(label: label, plist: plistURL, domain: "gui/\(getuid())", coreReady: coreReady,
                                           launchctl: launchctl, rewrite: { try rewriteAgent() })
        switch result.outcome {
        case .rewritten(let dead):
            NSLog("本机核的登录项还指着已经不存在的 %@：已按 %@ 重写并重新登记", dead.joined(separator: "、"), LocalCore.runtimeURL.path)
        case .dropped(let dead):
            NSLog("本机核的登录项指着已经不存在的 %@，当前 App 的 Core 还没就绪：已 bootout 并挪走 plist（不再每 %d 秒重试一次）",
                  dead.joined(separator: "、"), LaunchAgent.defaultThrottle)
        case .stuck(let dead):
            NSLog("本机核的登录项指着已经不存在的 %@，但 plist 挪不走：需要手动 launchctl bootout gui/%d/%@", dead.joined(separator: "、"), getuid(), label)
        case .foreign(let why):
            NSLog("本机核的登录项不是我们写的（%@）：不碰它", why)
        case .absent, .healthy:
            break
        }
        return result
    }

    /// W6：bound_local=true（曾绑定本机核）或接管的是本机核 mac-solo，但 LaunchAgent plist 被误删 / 丢失时，补写并重新登记一次。
    /// 只在 ensureRunning / renewIfStale 明确允许的 .absent 分支调用；判定纯逻辑在 MissingAgentHeal（LaunchAgent.swift）。
    /// 首次打开（未绑定）/ 已切去远端主机（boundLocal=false 且不是 mac-solo / retired.json 在）/ 数据目录不在 / Core 没就绪都绝不写。
    private static func repairMissingAgentIfBound() -> Bool {
        let fm = FileManager.default
        let verdict = LaunchAgent.verdict(at: plistURL, label: label, fm: fm)
        // 本机核 mac-solo 接管记录同样是「绑过这台 Mac 的本机核」：更新后 plist 丢了也要能自愈
        let soloAdopted = OwnMachineEntry.load()?.hostId == OwnMachineEntry.soloHostID
        let boundLocal = ShellBinding.current.allowsRecovery(in: dataURL) || soloAdopted
        let dataExists = fm.fileExists(atPath: dataURL.path)
        let retired = RetireMarker.exists(in: dataURL, fm: fm)
        let allowed = MissingAgentHeal.allowed(allow: true, boundLocal: boundLocal, dataExists: dataExists,
                                               retired: retired, coreReady: coreReady, verdict: verdict)
        guard allowed else {
            NSLog("本机核登录项自愈跳过：plist=%@ boundLocal=%@ solo=%@ data=%@ retired=%@ coreReady=%@",
                  "\(verdict)", "\(boundLocal)", "\(soloAdopted)", "\(dataExists)", "\(retired)", "\(coreReady)")
            return false
        }
        NSLog("本机核的登录项 plist 缺失（%@），开始自愈：boundLocal=%@ solo=%@ 数据目录=%@",
              plistURL.path, "\(boundLocal)", "\(soloAdopted)", dataURL.path)
        let started = Date()
        let wrote = MissingAgentHeal.repair(allow: true, boundLocal: boundLocal, dataExists: dataExists,
                                            retired: retired, coreReady: coreReady, verdict: verdict,
                                            rewrite: { try rewriteAgent() })
        if wrote {
            NSLog("本机核的登录项 plist 缺失（%@），但曾绑定本机核且数据目录 %@ 还在：已按 %@ 重写并重新登记（耗时 %.1fs）",
                  plistURL.path, dataURL.path, LocalCore.runtimeURL.path, Date().timeIntervalSince(started))
        } else {
            NSLog("本机核的登录项 plist 缺失（%@），但重写失败（耗时 %.1fs）：按未安装处理", plistURL.path, Date().timeIntervalSince(started))
        }
        return wrote
    }

    /// install-core 子进程的自愈 / 重写最多等多久：正常只要一两秒，挂死时绝不无限拖住 ensureRunning / renewIfStale。
    static let installerTimeout: TimeInterval = 90

    /// 跑包内 install-core：明确超时（SIGTERM，3 s 后仍未退再 SIGKILL）+ 开始 / 结束 / 超时日志。
    /// 返回是否 exit 0；阻塞调用方，只从后台 Task 调。
    private static func runInstaller(_ installer: URL, arguments: [String], env: [String: String], why: String,
                                     timeout: TimeInterval = installerTimeout) -> Bool {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/bash")
        p.arguments = [installer.path] + arguments
        p.environment = env
        p.standardOutput = FileHandle.nullDevice
        p.standardError = FileHandle.nullDevice
        let done = DispatchSemaphore(value: 0)
        p.terminationHandler = { _ in done.signal() }
        let started = Date()
        do { try p.run() } catch {
            NSLog("本机核自愈（%@）：启动 install-core 失败：%@", why, error.localizedDescription)
            return false
        }
        let pid = p.processIdentifier
        if done.wait(timeout: .now() + timeout) == .timedOut {
            NSLog("本机核自愈（%@）：install-core 超过 %d 秒没有结束（pid %d），终止它", why, Int(timeout), pid)
            if p.isRunning { p.terminate() }
            if done.wait(timeout: .now() + 3) == .timedOut {
                NSLog("本机核自愈（%@）：install-core 终止后仍未退出（pid %d），强制结束", why, pid)
                kill(pid, SIGKILL)
            }
            return false
        }
        let ok = p.terminationStatus == 0
        NSLog("本机核自愈（%@）：install-core 结束 status=%d 耗时=%.1fs", why, p.terminationStatus, Date().timeIntervalSince(started))
        return ok
    }

    /// 写 plist 的唯一真源是包内 installer（Core/install-core → macos/scripts/install_core.py）：它会先校验 run-core /
    /// WorkingDirectory 存在、原子写、自己 bootout + bootstrap。壳不自己渲染 plist，只把「本 App 的 Core 在哪」交给它。
    private static func rewriteAgent() throws -> Bool {
        let installer = LocalCore.runtimeURL.appendingPathComponent("install-core")
        guard FileManager.default.isExecutableFile(atPath: installer.path) else {
            NSLog("本机核自愈：包里缺 Core/install-core（%@），无法重写登录项", installer.path)
            return false
        }
        var env = ProcessInfo.processInfo.environment
        env["PAM_STANDALONE"] = "1"
        env["PAM_CORE_RUNTIME"] = LocalCore.runtimeURL.path
        env["PAM_LOCAL_HOME"] = dataURL.path
        env["PAM_CORE_LABEL"] = label
        env["PAM_PORT"] = String(port)
        env["PAM_LOCALE"] = Bundle.main.object(forInfoDictionaryKey: "PamLocale") as? String ?? "zh"
        env.removeValue(forKey: "PAM_HA_CONFIG")
        return runInstaller(installer,
                            arguments: ["--apply", "--standalone", "--data-home", dataURL.path,
                                        "--label", label, "--port", String(port)],
                            env: env, why: "重写登录项")
    }

    private static func launchctl(_ verb: String, _ args: [String]) -> Bool {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/launchctl")
        p.arguments = [verb] + args
        p.standardOutput = FileHandle.nullDevice
        p.standardError = FileHandle.nullDevice
        guard (try? p.run()) != nil else { return false }
        p.waitUntilExit()
        return p.terminationStatus == 0
    }

    @MainActor private static var renewing = false

    /// 更新只换 .app，launchd 看着的 Core 进程不停、还跑更新前的代码：包内 renew-core 比对起它的 build，不同就停掉、等端口放开、用新代码起一次
    /// （同 Windows core-keeper.ts）。没装本机核、开发包没有 build 号、已是这一版时什么都不做；同一时间只跑一个。
    /// 换成了这一版（updated / failed）之后马上让选路循环重连一次：旧进程已经停了，connecting 会一直卡到退避结束。
    @MainActor static func renewIfStale(fromEnsureRunning: Bool = false) async {
        guard !renewing else { return }
        // ensureRunning 自己会先 heal + repair 再调这里；它还在跑时别让独立的启动 / 回前台调用并发动 plist
        if !fromEnsureRunning, ensuring != nil { return }
        renewing = true
        defer { renewing = false }
        // 曾绑定本机核（boundLocal）或接管的是 mac-solo，但 plist 被误删 / 丢失：不能因为 installed == false 就静默跳过，
        // 先确定性地自愈登录项（.absent 时走 W6 重写），让更新后的本机核照常换上这一版代码。
        let fm = FileManager.default
        let boundLocal = Store.boundLocal || OwnMachineEntry.load()?.hostId == OwnMachineEntry.soloHostID
        if !installed, boundLocal, fm.fileExists(atPath: dataURL.path) {
            let healed = await Task.detached(operation: { healAgent() }).value
            if case .absent = healed.outcome {
                _ = await Task.detached(operation: { repairMissingAgentIfBound() }).value
            }
        }
        let script = LocalCore.runtimeURL.appendingPathComponent("renew-core")
        guard installed, FileManager.default.isExecutableFile(atPath: script.path) else { return }
        let home = dataURL.path
        let corePort = port, coreLabel = label
        let state = await Task.detached { () -> String in
            let p = Process()
            p.executableURL = URL(fileURLWithPath: "/bin/bash")
            p.arguments = [script.path]
            var env = ProcessInfo.processInfo.environment
            env["PAM_HOME"] = home
            env["PAM_PORT"] = String(corePort)
            env["PAM_CORE_LABEL"] = coreLabel
            p.environment = env
            let out = Pipe()
            p.standardOutput = out
            p.standardError = FileHandle.nullDevice
            guard (try? p.run()) != nil else { return "failed" }
            let d = out.fileHandleForReading.readDataToEndOfFile()
            p.waitUntilExit()
            return String(decoding: d, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
        }.value
        guard state == "updated" || state == "failed" else { return }
        NSLog("本机核换成这一版的代码：\(state)")
        AppState.shared.retryNow()  // 进程换了，当前那条连接已经不在了：跳过退避马上重连
    }

    // MARK: 起来 / 就绪

    @MainActor private static var ensuring: Task<Bool, Never>?

    @MainActor static func cancelRecovery() {
        ensuring?.cancel()
        watching?.cancel()
    }

    /// 启动时保活（AppState.startConnection）：装过本机核才管它——换掉更新前的旧代码、没在跑就拉起来、等 /v1/health 就绪。
    /// 没装过什么都不做（装本机核只在「将这台电脑设为我的 Agent Computer」那一屏发生，不在启动时替用户装）。
    /// 同一时间只跑一个；返回是不是就在服务（false = 没装 / 起不来，原因已经写进日志）。
    @discardableResult
    @MainActor static func ensureRunning(timeout: TimeInterval = 120) async -> Bool {
        guard !Task.isCancelled, ShellBinding.current.allowsRecovery(in: dataURL) else { return false }
        if let ensuring { return await ensuring.value }  // 已经在起：等同一次的结果，不重复拉
        let task = Task { () -> Bool in
            // 先自愈登录项（FIX-MAC-AGENT）：plist 还指着已经不存在的 .app 时，bootstrap 只会让 launchd 每 10 秒重试一次，
            // 而 run-core 在 spawn 阶段的 chdir 就失败了、脚本里的判断全无效。修不掉（本 App 的 Core 没就绪）就把它挪走，
            // 不要再拉起一条注定起不来的登记。
            let healed = await Task.detached(operation: { healAgent() }).value
            guard !Task.isCancelled, Store.boundLocal else { return false }
            switch healed.outcome {
            case .dropped, .stuck: return false
            case .absent:
                // W6：plist 缺失但曾绑定本机核、数据目录还在、没退休、包内 Core 就绪时才补写一次；
                // 首次打开 / 已切去远端主机绝不替用户写 plist（判定见 MissingAgentHeal）。
                _ = await Task.detached(operation: { repairMissingAgentIfBound() }).value
            default: break
            }
            guard !Task.isCancelled, ShellBinding.current.allowsRecovery(in: dataURL), installed else { return false }
            await renewIfStale(fromEnsureRunning: true)
            if let h = await CoreHTTP.health(url, timeout: 1), h.serving, h.coreID == SoloIdentity.nodeID {
                noteReady(url)   // 已在服务：顺手把（上一次启动留下的）失败态清掉
                return true
            }
            guard !Task.isCancelled, ShellBinding.current.allowsRecovery(in: dataURL) else { return false }
            SoloReadinessState.shared.set(.retrying(Date()))   // 后台拉起中：安装那一屏显示「正在重试…」而不是失败
            await Task.detached { _ = kickService() }.value  // 服务没在跑（刚开机 / 被 bootout 过 / 换了登录项）：拉起来，不重装
            do {
                _ = try await waitReady(timeout: timeout)
                noteReady(url)
                return true
            } catch {
                guard !Task.isCancelled, Store.boundLocal else { return false }
                NSLog("本机核没有就绪：\(error.localizedDescription)")
                SoloReadinessState.shared.set(.failed(error.localizedDescription))
                // P6「假死 UI」：launchd 被 throttle 到 60 s 之后真把它拉起来时，失败态要自己消失、直接进主界面，
                // 而不是等用户再点一次「重试」。后台每 2 s 看一眼，最多盯 3 分钟（一次就够，重试由用户 / 定时器触发）。
                watchUntilReady()
                return false
            }
        }
        ensuring = task
        let ok = await task.value
        ensuring = nil
        return ok
    }

    /// 本机核开始服务：清掉失败态（P6「已就绪即清掉失败态」）。adopt 成功、健康检查通过、后台 kick 生效都走这里。
    @MainActor static func noteReady(_ url: String) { SoloReadinessState.shared.set(.ready(url)) }

    @MainActor private static var watching: Task<Void, Never>?

    /// 失败之后继续在后台看着（P6 假死 UI 的另一半）：本机核稍后自己起来了就清掉失败态并马上重连。
    /// 同一时间只跑一个；只在 ensureRunning 失败时由它启动（用户重试、安装流程另有自己的路径）。
    @MainActor static func watchUntilReady(limit: TimeInterval = 180, every: TimeInterval = 2) {
        guard watching == nil else { return }
        watching = Task { () -> Void in
            defer { watching = nil }
            let deadline = Date().addingTimeInterval(limit)
            while Date() < deadline, !Task.isCancelled {
                try? await Task.sleep(nanoseconds: UInt64(every * 1_000_000_000))
                if let h = await CoreHTTP.health(url, timeout: 1), h.serving, h.coreID == SoloIdentity.nodeID {
                    NSLog("本机核在失败之后自己起来了：清掉失败态并重连")
                    noteReady(url)
                    AppState.shared.retryNow()   // 进程已就绪：跳过退避马上重连
                    return
                }
            }
        }
    }

    /// launchd 里那个服务有没有进程：nil = 问不出来（拿不到 launchctl 的答复），false = 没加载 / 没进程
    static func serviceRunning() -> Bool? {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/launchctl")
        p.arguments = ["print", "gui/\(getuid())/\(label)"]
        let out = Pipe()
        p.standardOutput = out
        p.standardError = FileHandle.nullDevice
        guard (try? p.run()) != nil else { return nil }
        let d = out.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        guard p.terminationStatus == 0 else { return false }  // 这个 label 没加载：不会是我们在服务
        return String(decoding: d, as: UTF8.self).range(of: #"(?m)^\s*pid = \d+"#, options: .regularExpression) != nil
    }

    /// 服务在 launchd 里但没进程就 kickstart 一次；根本没加载就 bootstrap 上 plist。返回有没有叫起来
    @discardableResult
    static func kickService() -> Bool {
        // 指向死路径的 plist 绝不 bootstrap：launchd 会在 spawn 阶段反复失败（每 ThrottleInterval 一次）、Core 永远起不来
        if case .dead = LaunchAgent.verdict(at: plistURL, label: label) { return false }
        let uid = getuid()
        let domain = "gui/\(uid)"
        let printTask = Process()
        printTask.executableURL = URL(fileURLWithPath: "/bin/launchctl")
        printTask.arguments = ["print", "\(domain)/\(label)"]
        printTask.standardOutput = FileHandle.nullDevice
        printTask.standardError = FileHandle.nullDevice
        guard (try? printTask.run()) != nil else { return false }
        printTask.waitUntilExit()
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/launchctl")
        p.arguments = printTask.terminationStatus == 0
            ? ["kickstart", "\(domain)/\(label)"]
            : ["bootstrap", domain, plistURL.path]
        p.standardOutput = FileHandle.nullDevice
        p.standardError = FileHandle.nullDevice
        guard (try? p.run()) != nil else { return false }
        p.waitUntilExit()
        return p.terminationStatus == 0
    }

    /// 端口上有没有人听 TCP（只看 127.0.0.1:port 连不连得上，不建会话）：0.3 s 内没连上算没人
    static func portAccepts() -> Bool { portAccepts(port) }

    static func portAccepts(_ port: Int, timeoutMs: Int32 = 300) -> Bool {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else { return false }
        defer { close(fd) }
        var addr = sockaddr_in()
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = UInt16(port).bigEndian
        addr.sin_addr.s_addr = inet_addr("127.0.0.1")
        let flags = fcntl(fd, F_GETFL, 0)
        _ = fcntl(fd, F_SETFL, flags | O_NONBLOCK)
        var sa = addr
        let r = withUnsafePointer(to: &sa) { p in
            p.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) }
        }
        if r == 0 { return true }
        guard errno == EINPROGRESS else { return false }
        var pfd = pollfd(fd: fd, events: Int16(POLLOUT), revents: 0)
        guard poll(&pfd, 1, timeoutMs) > 0 else { return false }
        var err: Int32 = 0
        var len = socklen_t(MemoryLayout<Int32>.size)
        guard getsockopt(fd, SOL_SOCKET, SO_ERROR, &err, &len) == 0 else { return false }
        return err == 0
    }

    /// 等 /v1/health 说 serving（安装器已经交给 launchd 之后）。等不到就按 BUG-27 分开说原因：
    /// 端口被别的程序占着 / 服务刚起就退出 / 起来了但一直没就绪 / 干脆没起来，四种都带上 pam-core.log 的尾巴（2 KB）
    private static func waitReady(timeout: TimeInterval, installing: Bool = false) async throws -> String {
        let deadline = Date().addingTimeInterval(timeout)
        var silent = 0
        var everAnswered = false
        while Date() < deadline {
            let h = await CoreHTTP.health(url, timeout: 1)
            try Task.checkCancellation()
            if let h {
                // 端口上答话的是另一个 Familiar（开发时留下的核 / 别家的）：不接、报清楚（docs/design/one-core-per-user.md）
                if let why = SoloIdentity.occupied(h.coreID, port: port) { throw CoreError.bad(why) }
                if h.serving { return url }
                everAnswered = true
            }
            silent += 1
            // 首装时 launchd 可能尚未拉起进程，数据库也可能正在初始化。首装任务必须等到就绪或期限届满，
            // 否则后台探测即使后来成功，发起安装的页面也已收到了最终失败，无法完成接管。
            if !installing, silent >= CoreBootDiagnosis.gracePolls,
               let f = CoreBootDiagnosis.failure(.init(healthServing: h?.serving, everAnswered: everAnswered,
                                                      portAccepts: portAccepts(), serviceRunning: serviceRunning(),
                                                      silentPolls: silent)) {
                throw CoreError.bad(CoreBootDiagnosis.message(f, port: port, seconds: Int(timeout),
                                                             logPath: logURL.path, log: CoreBootDiagnosis.tail(logURL)))
            }
            try await Task.sleep(nanoseconds: 500_000_000)
        }
        let failure = CoreBootDiagnosis.failure(.init(healthServing: nil, everAnswered: everAnswered,
                                                       portAccepts: portAccepts(), serviceRunning: serviceRunning(),
                                                       silentPolls: silent)) ?? .timeout
        throw CoreError.bad(CoreBootDiagnosis.message(failure, port: port, seconds: Int(timeout),
                                                     logPath: logURL.path, log: CoreBootDiagnosis.tail(logURL)))
    }

    /// 安装（后台线程）→ 等 /v1/health 就绪。返回地址；失败抛出给用户看的原因
    static func installAndWait(timeout: TimeInterval = 120, onStep: @MainActor (Int) -> Void = { _ in }) async throws -> String {
        await SoloReadinessState.shared.set(.installing(0))
        await onStep(0)
        do {
            try await Task.detached { try install() }.value
            try Task.checkCancellation()
            await renewIfStale()  // 已装过时 installer 不重起服务，在跑的可能还是更新前的代码
            try Task.checkCancellation()
            await SoloReadinessState.shared.set(.installing(1))
            await onStep(1)
            let url = try await waitReady(timeout: timeout, installing: true)
            try Task.checkCancellation()
            await noteReady(url)
            return url
        } catch {
            // 取消或真正失败后，本次首装结束。后台保活不能替这次选择接管另一台 Core。
            if Task.isCancelled { await SoloReadinessState.shared.reset() }
            else { await SoloReadinessState.shared.set(.failed(error.localizedDescription)) }
            throw error
        }
    }
}

/// BUG-27：启核等不到就绪时把真因分开（纯逻辑，没有本机核的机器上也能单测）。
/// 以前只有一句「%d 秒内没有启动好，日志在 …」：端口被别的程序占着、服务装完就退、起来了却没就绪，用户都无法分辨。
/// 现在按「端口上有没有人听 / 服务有没有进程 / 健康检查答没答过」判定，并把 pam-core.log 的尾巴（默认 2 KB）一起带出来。
enum CoreBootDiagnosis {
    /// 尾巴读多少字节（够看清一个 Python traceback 的最后几行）
    static let logTailBytes = 2048
    /// 连续多少轮（每轮 0.5 s）没有就绪才下结论：刚起那一两秒端口 / 服务都还没定型
    static let gracePolls = 4

    /// 一次观察
    struct Observation: Equatable {
        /// /v1/health 答话了且 serving；nil = 没答话（连接不通 / 不是 Familiar 的应答）
        let healthServing: Bool?
        /// 这次等的过程里 /v1/health 至少答过一次（答过就说明端口上确实是 Familiar，只是没就绪）
        let everAnswered: Bool
        /// 端口有人听 TCP
        let portAccepts: Bool
        /// launchd 里那个服务有进程；nil = 看不出
        let serviceRunning: Bool?
        /// 连续没拿到 serving 的轮数
        let silentPolls: Int
    }

    enum Failure: Equatable {
        case portBusy     // 端口有人听，却从没答过健康检查：别的程序（老核 / 开发核 / 别的 Familiar）占着
        case serviceDown  // 服务没在跑：装完就退出、被 bootout、launchd 没加载
        case notReady     // 答过话（确实在跑），但一直没 ready
        case timeout      // 还在起（服务在跑、端口没开）直到超时
    }

    /// nil = 还没有结论，接着等
    static func failure(_ o: Observation) -> Failure? {
        guard o.silentPolls >= gracePolls, o.healthServing != true else { return nil }
        if !o.everAnswered, o.portAccepts { return .portBusy }
        if o.serviceRunning == false { return .serviceDown }
        if o.everAnswered { return .notReady }
        return nil
    }

    /// 给用户看的一句话 + 日志尾巴（中文原文，英文包走 Localizable.strings）
    static func message(_ f: Failure, port: Int, seconds: Int, logPath: String, log: String) -> String {
        // 每条文案都是一行（key 里不带换行）：英文包按句译，日志尾巴另外拼在后面
        let head: String
        switch f {
        case .portBusy:
            head = L("这台电脑上的 Familiar 没能启动：端口 %d 被别的程序占着（它不回应 Familiar 的就绪检查）。先关掉占这个端口的程序，再点一次「再试一次」。", port)
        case .serviceDown:
            head = L("这台电脑上的 Familiar 起来了又马上退出（服务已经不在跑）。多半是数据目录或运行环境有问题。")
        case .notReady:
            head = L("这台电脑上的 Familiar 在跑，但 %d 秒内一直没有就绪。", seconds)
        case .timeout:
            head = L("这台电脑上的 Familiar %d 秒内没有启动好（日志在 %@）。", seconds, logPath)
        }
        return head + "\n" + L("日志最后几行：") + "\n" + (log.isEmpty ? L("（日志里还没有内容）") : log)
    }

    /// 日志尾巴：读最后 bytes 字节，按 UTF-8 尽力解码（截断处可能切在多字节字符中间）
    static func tail(_ url: URL, bytes: Int = logTailBytes) -> String {
        guard let h = try? FileHandle(forReadingFrom: url) else { return "" }
        defer { try? h.close() }
        let size = (try? h.seekToEnd()) ?? 0
        let start = size > UInt64(bytes) ? size - UInt64(bytes) : 0
        try? h.seek(toOffset: start)
        let d = (try? h.readToEnd()) ?? Data()
        return String(decoding: d, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
    }
}
