// 原生层总控：本机免登录 / 刷新令牌（令牌失效静默重新自动登录）、按名册优先级连核心、断线退避重连、云端两台都不可用时切本地核、云端恢复后切回。
// 退避（docs/archive/network-optimization.md §2.4）：断开后第一次立即重连，之后 0.5 s→15 s，10 次后每 60 s 探测；
// 网络路径变化（Wi-Fi 切换、VPN 起落）/ 从睡眠唤醒时让当前连接立刻探一次（半开连接 3 s 内判死）。
import AppKit
import Foundation
import Network
import UserNotifications

/// 只复制 JSON 容器（字典 / 数组），标量原样返回；用于 hello_ok 公开字段的完整深拷贝。
private func deepCopyJSON(_ value: Any) -> Any {
    if let dict = value as? [String: Any] {
        var out: [String: Any] = [:]
        out.reserveCapacity(dict.count)
        for (key, item) in dict { out[key] = deepCopyJSON(item) }
        return out
    }
    if let array = value as? [Any] {
        return array.map { deepCopyJSON($0) }
    }
    return value
}

// 壳里的一条只读提示：现在连着的远端 Core 比这台 Mac 上已经起来的 Core 旧——用户看到的旧品牌名、旧的分享清单、「分享服务没连上」
// 都是那台旧实例的，很容易误判成本机。判定只在「远端更旧」且「本机核健康」时给（ShellVersionHint.decide）。
// 版本号一律从 /v1/health 的 core_version.version 读，壳里不写任何品牌 / 版本字面量（品牌走 L.swift 的 productName）。
// <shell-hint>
struct ShellVersionHint: Equatable {
    /// 远端入口的主机名（用户认得的是地址，不写 core_id）
    let host: String
    let remoteVersion: String
    let localVersion: String
    /// 切到本机要写进去的东西；decide 不管这两项（判定只看版本和健康），由调用方用本机 health 补齐
    var localBase: String = ""
    var localHostID: String = ""

    /// remoteVersion / localVersion：两边 /v1/health 的 core_version.version（nil = 没探到 / 旧 Core 没有这个字段）；
    /// localHealthy：本机核起来了（health 说 serving）。远端更旧 + 本机健康才给提示，其余一律不给
    static func decide(remoteVersion: String?, localVersion: String?, localHealthy: Bool, host: String) -> ShellVersionHint? {
        guard localHealthy, let r = remoteVersion, let l = localVersion, compare(r, l) == -1 else { return nil }
        let h = host.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !h.isEmpty else { return nil }
        return ShellVersionHint(host: h, remoteVersion: r, localVersion: l)
    }

    /// 版本号比较：-1 / 0 / 1，nil = 认不出来（空、非数字段）——认不出来宁可不提示，也不拿字符串瞎比。
    /// 按点切成数字段逐个比，缺的段当 0（0.5.1.7 < 0.6.1）；构建号（+462890）不参与。
    /// 预发布后缀参与（0.6.1-beta.3 这种）：同版本号时 release > 任何预发布，预发布之间按 semver 的标识符比，
    /// 所以 -beta.2 < -beta.10（以前把 -beta.N 整段切掉，两个 beta 全当 0.6.1，谁都不比谁旧）
    static func compare(_ a: String, _ b: String) -> Int? {
        guard let x = Version(a), let y = Version(b) else { return nil }
        for i in 0..<max(x.numbers.count, y.numbers.count) {
            let l = i < x.numbers.count ? x.numbers[i] : 0, r = i < y.numbers.count ? y.numbers[i] : 0
            if l != r { return l < r ? -1 : 1 }
        }
        return preCompare(x.pre, y.pre)
    }

    /// 0.6.1-beta.10 → numbers [0, 6, 1]，pre ["beta", "10"]；0.6.1 → pre []（正式版）
    struct Version: Equatable {
        let numbers: [Int]
        let pre: [String]

        init?(_ v: String) {
            var s = v.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            if s.hasPrefix("v") { s.removeFirst() }
            if let plus = s.firstIndex(of: "+") { s = String(s[s.startIndex..<plus]) }  // 构建号不参与比较
            var preIDs: [String] = []
            if let dash = s.firstIndex(of: "-") {
                preIDs = String(s[s.index(after: dash)...]).split(separator: ".").map(String.init).filter { !$0.isEmpty }
                // 老写法 -beta6 / -beta 10：把尾部的数字拆出来，和 -beta.6 等价
                if preIDs.count == 1, let tail = Version.splitTail(preIDs[0]) { preIDs = tail }
                s = String(s[s.startIndex..<dash])
            }
            guard !s.isEmpty else { return nil }
            var out: [Int] = []
            for part in s.split(separator: ".", omittingEmptySubsequences: false) {
                guard let n = Int(part), n >= 0 else { return nil }
                out.append(n)
            }
            numbers = out
            pre = preIDs
        }

        /// "beta6" → ["beta", "6"]；没有数字尾巴返回 nil
        static func splitTail(_ s: String) -> [String]? {
            let digits = String(s.reversed().prefix { $0.isNumber }.reversed())
            guard !digits.isEmpty, digits.count < s.count else { return nil }
            return [String(s.dropLast(digits.count)), digits]
        }
    }

    /// semver 的预发布比较：没有预发布 > 有预发布；两边都有就逐段比（都是数字按数值，否则按字面），前缀相同更短的小
    static func preCompare(_ a: [String], _ b: [String]) -> Int {
        if a.isEmpty || b.isEmpty { return a.isEmpty == b.isEmpty ? 0 : a.isEmpty ? 1 : -1 }
        for i in 0..<min(a.count, b.count) where a[i] != b[i] {
            if let x = Int(a[i]), let y = Int(b[i]) { return x < y ? -1 : 1 }
            return a[i] < b[i] ? -1 : 1
        }
        if a.count == b.count { return 0 }
        return a.count < b.count ? -1 : 1
    }
}
// </shell-hint>

/// /v1/health 的只读探测：CoreHealth（DesktopCore.swift）不解析 core_version，而这条提示要比的就是两边的版本，
/// 所以照同一条链路的路径和超时（RouteStats.probeTimeout，与 CoreHTTP.health 同一个口径）再读一次 JSON。只读，不改任何状态。
enum ShellProbe {
    struct Health {
        let core: CoreHealth
        let version: String  // core_version.version；旧 Core 没这个字段就是空
    }

    static func health(_ base: String, timeout: TimeInterval? = nil) async -> Health? {
        let b = base.hasSuffix("/") ? String(base.dropLast()) : base
        guard let url = URL(string: b + "/v1/health") else { return nil }
        var req = URLRequest(url: url, timeoutInterval: timeout ?? RouteStats.probeTimeout(b))
        req.httpMethod = "GET"
        guard let (data, resp) = try? await URLSession.shared.data(for: req), (resp as? HTTPURLResponse)?.statusCode == 200,
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
        return Health(core: CoreHealth(obj), version: (obj["core_version"] as? [String: Any])?["version"] as? String ?? "")
    }
}

@MainActor
final class AppState: ObservableObject {
    static let shared = AppState()

    enum Conn: Equatable { case offline, connecting, connected(String) }

    @Published var conn: Conn = .offline { didSet { if oldValue != conn { transportBridge?.pushState(transportStateSnapshot()) } } }
    /// 本次运行连上过：菜单栏没连上时据此分“正在连接…”（从没连上过）和“正在重新连接…”（断开后），同 web ConnBar（§4.2）
    @Published private(set) var everConnected = false
    /// 计划内重启（core.restarting，proto/CONTRACT.md「计划内重启」）：Core 说要重启后断开的时刻；菜单状态行这段说「正在升级」，重新连上清掉
    @Published private(set) var upgradingSince: Date?
    private var restartAnnounced = false
    @Published var activeURL: String?       // 连接地址，与包内页面来源无关
    @Published var accessToken: String?
    @Published var sessionVersion = 0       // 令牌变化时 +1，WebView 据此推 setSession
    /// 在读绑定、名册、公钥之前恢复同一份快照。未配置时直接显示包内分流页，不发登录请求。
    @Published var firstRun: Bool = {
        let defaults = UserDefaults.standard
        // 迁移会从 mac-solo 推断本机归属，须先按旧版实际写入的远端绑定消除冲突。
        if let host = defaults.string(forKey: "bound_host"), !host.isEmpty, !defaults.bool(forKey: "bound_local") {
            OwnMachineEntry.clearLegacySolo(defaults)
        }
        return ShellBinding.restore(defaults: defaults, bundleID: FirstRun._testBundleID ?? Bundle.main.bundleIdentifier ?? "",
                                    dataDir: SoloCore.dataURL) == .unconfigured
    }()

    var pendingCoreBase: String? {
        guard !showsFirstOpen else { return nil }
        if Store.firstOpenPending, let entry = Store.customEntry { return entry.url }
        return activeURL ?? loginBase ?? ShellBinding.current.base
    }
    var shouldClearWebStorage: Bool { firstRun && !Store.firstOpenPending }

    // apply（含换机）、退出和清凭据都会赋值。仅回存名册不会令正在轮换的令牌过期。
    private var refreshToken: String? = nil { didSet { credentialGeneration += 1 } }
    /// HTTP / Noise 刷新令牌正在进行：WebView 在没有会话时据此给一轮有限连接遮罩，而不是直接判定被清空
    private var refreshInFlight: Bool { refreshFlight?.generation == credentialGeneration }
    /// 原生最近一次 apply（拿到新令牌）的时刻（ms）：web 页回传的会话比它旧就是过期副本（adoptWebSession）
    private var appliedAtMs: Int = 0
    /// 上一次 hello_ok 的数据纪元：换了纪元 / Core 报 reset 时让网页清掉事件去重表（transport.hello.resync）。
    private var lastTransportEpoch: String?
    private var ownerID = ""
    private var corePub = Store.corePub  // Core 的 Noise 静态公钥（登录时拿到，落盘；对不上时重新登录）
    private var expiresIn = 3600

    private(set) var client: CoreClient?
    /// 统一原生传输桥（WebView 持有；AppState 只弱引用推送事件 / 状态 / 会话）。
    weak var transportBridge: ShellTransportBridge?
    private var refreshTask: Task<Void, Never>?
    private var loopTask: Task<Void, Never>?
    private var failures = 0
    private var transportRole = TransportRole()
    /// 本地模式结束、切回云端的时刻（ms）：注入 __PAM_NATIVE__.back_on_cloud，web 连接条显示 8 s「已切回云端。」（onboarding-empty §8.1 S7）
    var backOnCloudAt: Double { transportRole.backOnCloudAt }
    /// 这台 Familiar 说过只允许局域网（错误帧 lan_only / 闭码 4403，proto/CONTRACT.md「联网方式」）：cloud 只留局域网入口，切网或用户点重试时清掉
    private var lanOnly = false
    /// 这台设备已在设备页被移除（settings-devices §7.4）：不再自动登录 / 重连；落盘（Store.deviceRemoved），重启后照样停住。
    /// 恢复：菜单栏 / 兜底页「重新连接」走 rejoin()，或壳内 web 整屏「重新连接」rejoin 登录后 session.save 过来（adoptWebSession）
    @Published private(set) var removed = Store.deviceRemoved { didSet { Store.deviceRemoved = removed } }
    /// 连到的 Core 不是这台设备加入的那台（登录 / 握手回 wrong_core，或 host_id 对不上）：停在离线，不重试、不换过去；
    /// 页面落在那台 Core 上时 web 整屏问「要换到另一个 Familiar 吗？」，用户选了之后 adoptWebSession 清掉标记（docs/design/one-core-per-user.md）
    @Published private(set) var wrongCore = false
    /// 原生 rejoin 成功后让 WebView 带新会话重新加载（页面可能正停在 web 的「已移除」整屏或原生兜底页）
    static let reloadWebNote = Notification.Name("pam.reloadWeb")
    private let pathMonitor = NWPathMonitor()
    private var lastPath: String?
    private var lastAddrs: String?
    /// 协议版本对不上（要升级）：重试放慢到 60 s（ConnTimings.versionHoldSeconds），其余失败一律按 15 s 封顶的退避走
    private var versionHold = false
    /// HTTP /v1/auth/refresh 这一轮每条入口都只是连不上（没有任何一条拒绝令牌）：改用 Noise hello 换令牌（契约 2）
    private var httpRefreshUnreachable = false
    /// 这次连接尝试里还没定胜负的连接（赛跑中的首选 / 下一条）：切网时据此掐掉
    private var racers: [CoreClient] = []
    /// 连接尝试代际：旧一代 CoreClient 的迟到回调不得改动当前状态或握手快照
    private var connectAttemptId = 0
    /// 切网时掐掉了连接尝试：这次失败不算入口的错，马上在新网络上再来
    private var attemptAborted = false
    private var localStartTask: Task<Void, Never>?
    private var sleeping = false
    private(set) var desktopState: [String: Any] = [:]
    private(set) var sleepHandoff: [String: Any] = [:]

    /// 冷启动、重连和切网共用同一份候选。公网和指定入口的调试开关只作用于远端。
    private var connectionPlan: [RosterEntry] {
        let binding = ShellBinding.current
        if !binding.ownsLocalCore, let p = Store.pinEntry { return [RosterEntry(core_id: "pin", url: p, priority: 0)] }
        let base = Store.roster.filter { !$0.isLocal && (!Store.publicOnly || RosterEntry.isPublic($0.url)) && !(lanOnly && RosterEntry.isPublic($0.url)) }
        let plan = OwnMachineEntry.connectionPlan(adopted: binding.adopted, roster: base, bootstrap: Store.bootstrap,
                                                  boundLocal: binding.boundLocal)
        return plan.filter { ShellBinding.usable($0.url) && (binding.ownsLocalCore || RosterEntry.isRelay($0.url) || !RosterEntry.isLoopback($0.url)) }
    }
    private var cloud: [RosterEntry] { connectionPlan.filter { !$0.isLocal } }
    private var local: RosterEntry {
        Store.roster.first { $0.url == Store.localURL } ?? RosterEntry(core_id: RosterEntry.localID, url: Store.localURL, priority: 99)
    }

    /// 本机核删除后，旧绑定仍在会话文件里。归属看绑定，已确认的本机也会公布 LAN 和中继地址。
    init() {
        guard firstRun else { return }  // restore 已确认的本机或远端会话不参与清理
        guard let binding = Store.unrestoredBinding() else {
            // 无法确认归属，保留原文件，由正常的凭据恢复流程处理。
            firstRun = false
            return
        }
        let bootstrap = Store.bootstrap(for: binding)
        let adopted = binding.adopted
        let creds = FirstRun.credentialState()
        let hasSession = creds.hasAny
        let hasRoster = !binding.roster.isEmpty
        let hasExternalBinding = Self.hasExternalBinding(binding)
        let localPresent = Self.localCorePresentOnDisk() && (SoloCore.agentPresent || !Store.emptySoloDirectory(SoloCore.dataURL))
        let cleanFirstRun = OwnMachineEntry.isFirstRun(hasSession: hasSession, hasRefreshToken: creds.hasRefreshToken, hasRoster: hasRoster,
                                                       adopted: adopted, bootstrap: bootstrap, localCorePresent: localPresent,
                                                       hasDeviceSecret: creds.hasDeviceSecret, hasExternalBinding: hasExternalBinding,
                                                       boundLocal: binding.boundLocal)
        if OwnMachineEntry.shouldCleanDanglingStartup(hasSession: hasSession, hasRefreshToken: creds.hasRefreshToken, hasRoster: hasRoster,
                                                       adopted: adopted, bootstrap: bootstrap, localCorePresent: localPresent,
                                                       hasDeviceSecret: creds.hasDeviceSecret, hasExternalBinding: hasExternalBinding,
                                                       boundLocal: binding.boundLocal) {
            // reset(replace: true) 一次清掉绑定、刷新令牌和设备凭据，保留本机设备标识。
            if !Store.forgetCore() { NSLog("启动时未能清除已删除的本机核会话") }
        } else if cleanFirstRun {
            Keychain.clearDanglingCredentialRemnants()
        }
        firstRun = cleanFirstRun
        // 无凭据但存在外部绑定：不猜成首次、也不清配置，进入「需要重新加入」等用户重新验证
        if !creds.hasAny, hasExternalBinding, !cleanFirstRun {
            reverify = true
        }
    }

    // 读取原始 boundLocal。Store.boundLocal 已合并接管记录，可能被旧 mac-solo 覆盖。
    nonisolated private static func hasExternalBinding(_ binding: ShellBinding) -> Bool {
        let entries = [binding.coreURL, binding.lastGood, binding.adopted?.lastOkURL, binding.adopted?.relayURL].compactMap { $0 }
        return OwnMachineEntry.hasExternalBinding(boundHost: binding.boundHost, boundLocal: binding.boundLocal,
                                                  rosterURLs: binding.roster.map(\.url) + entries,
                                                  hasCustomEntry: binding.customEntry != nil, adopted: binding.adopted)
    }

    /// 没有凭据时 restore 不会激活绑定，仍要保留磁盘上的远端入口。
    nonisolated static func hasExternalBinding() -> Bool {
        let active = ShellBinding.current
        let binding = active == ShellBinding() ? Store.unrestoredBinding() ?? active : active
        return !Store.bootstrap(for: binding).isEmpty || hasExternalBinding(binding)
    }

    /// 这台 Mac 上的本机核数据目录 / plist 是否还在（启动判定与 WebView 不把旧本机核用户误判成被清掉）
    nonisolated static func localCorePresentOnDisk() -> Bool {
        let fm = FileManager.default
        return fm.fileExists(atPath: SoloCore.dataURL.path) || fm.fileExists(atPath: SoloCore.plistURL.path)
    }

    /// 纯中继入口：走中继且没有可打的公网直连 HTTP（登录 / 刷新打不到 Core，只能靠 Noise hello 换令牌）
    nonisolated static func isPureRelayEntry(_ e: RosterEntry) -> Bool {
        let relay = RosterEntry.isRelay(e.url) || e.kind == "relay" || RosterEntry.kindOf(e.url) == "relay"
        guard relay else { return false }
        let bases = RosterEntry.httpBases(e.url)
        return bases.allSatisfy { RosterEntry.isRelay($0) || RosterEntry.kindOf($0) == "relay" }
    }

    // MARK: 自动登录

    /// 免登录：Core 开了 [auth] auto_login，本机回环直接换令牌；挨个试名册里的核心（默认 Store.defaultCoreURL）。
    /// 公网入口一律不免登录（401 / 503）：这台设备要么手里有令牌（刷新），要么用加入链接重新加入。
    @discardableResult
    func autoLogin() async -> Bool {
        if firstRun || removed || Task.isCancelled { return false }
        let generation = credentialGeneration
        var needsJoin = false, sawWrongCore = false
        var targets = authTargets(), tried = Set<String>()
        while !targets.isEmpty {
            guard !Task.isCancelled, !firstRun else { return false }
            let base = targets.removeFirst()
            guard tried.insert(base).inserted else { continue }
            let r: AuthResult
            do { r = try await CoreHTTP.login(base) }
            catch where generation != credentialGeneration || firstRun || Task.isCancelled { return false }
            catch CoreError.deviceRemoved { removed = true; return false }
            catch CoreError.wrongCore { sawWrongCore = true; continue }  // 这台不是设备加入的那台：试别的入口，都不是才停
            catch CoreError.lanOnly { loginIssue = "lan_only"; continue }
            catch CoreError.tooMany { loginIssue = "too_many"; continue }
            catch CoreError.notPrimary(let topology) { adoptTopology(topology); targets += authTargets(); continue }
            catch CoreError.http(let c, _) where c == 401 || c == 503 { needsJoin = true; continue }  // 公网入口不免登录：这台设备没有有效令牌，只能用加入链接重新加入
            catch { continue }
            guard generation == credentialGeneration, !firstRun, !Task.isCancelled else { return false }
            let prev = loginBase
            loginBase = base
            guard apply(r, from: base) else { loginBase = prev; sawWrongCore = true; continue }
            return true
        }
        guard !Task.isCancelled, !firstRun else { return false }
        if needsJoin { reverify = true }  // 兜底页给「在已登录的设备上生成加入链接」这一条路
        if sawWrongCore { wrongCore = true }
        return false
    }

    /// 登录被拒但不是令牌问题：lan_only（只允许局域网）/ too_many（太频繁）；兜底页照实说，主循环照常退避重试；登录成功清掉
    @Published private(set) var loginIssue: String?

    /// 这台 Mac 手里的刷新令牌被 Core 拒绝、已清掉（LoginRecovery.verdict），或者 Core 不再认这台设备（/v1/auth/login 回 401 / 503）：
    /// 兜底页整页换成「需要重新加入」——只说一件事：在已登录的设备上生成一条加入链接贴回来（不再有确认码 / 口令登录）。
    /// 加入成功（apply）或回分流页 / 退出登录时清掉
    @Published private(set) var reverify = false

    /// 「重新连接」（被移除后）：带 rejoin 登录（Core 清掉移除标记后照常签发，宽松的是本机回环这一条路）。
    /// 公网入口不再有「别的设备允许」这条通道：Core 回 401 / 503 就整页转「需要重新加入」，让用户贴一条加入链接
    @discardableResult
    func rejoin() async -> Bool {
        let generation = credentialGeneration
        var needsJoin = false
        for base in authTargets() {
            let r: AuthResult
            do { r = try await CoreHTTP.login(base, rejoin: true) }
            catch where generation != credentialGeneration || firstRun || Task.isCancelled { return false }
            catch CoreError.http(let c, _) where c == 401 || c == 503 { needsJoin = true; continue }  // 公网入口不免登录：只能用加入链接重新加入
            catch CoreError.lanOnly { loginIssue = "lan_only"; continue }
            catch CoreError.tooMany { loginIssue = "too_many"; continue }
            catch { continue }
            guard generation == credentialGeneration, !firstRun, apply(r, from: base) else { return false }
            NotificationCenter.default.post(name: Self.reloadWebNote, object: nil)
            return true
        }
        if needsJoin && !firstRun { reverify = true }
        return false
    }

    /// 登录 / 刷新试哪些地址：当前的在前；中继不转 HTTP（/v1/auth/* 也不走 Noise 隧道），换成两条公网入口（同 Android AuthApi.authBases）
    /// 还没连上时：冷启动并发探到的入口在前，其次上次连上的，记过不通的放最后（ColdStart.authOrder）
    private func authTargets() -> [String] {
        if Store.boundLocal { return [Store.localURL] }
        var targets = cloud.map(\.url)
        if Store.firstOpenPending, let entry = Store.customEntry { targets = [entry.url] }
        if let a = activeURL { targets.insert(a, at: 0) }
        var seen = Set<String>()
        let bases = targets.flatMap { RosterEntry.httpBases($0, known: targets) }.filter { !RosterEntry.isRelay($0) && seen.insert($0).inserted }
        let prefer = [activeURL, warm?.entry.url, ShellBinding.current.lastGood].compactMap { $0 }.flatMap { RosterEntry.httpBases($0) }
        return ColdStart.authOrder(bases, prefer: prefer, unreachable: routeStats.skip)
    }

    /// 冷启动并发探测选出的入口（warmUp），ColdStart.warmSeconds 内给 pickTarget 直接用
    private var warm: (entry: RosterEntry, at: Date)?

    /// 冷启动还没令牌：先并发探一轮名册，刷新 / 登录先打探通的那条
    private func warmUp() async {
        guard activeURL == nil, let e = await firstReachable(connectionPlan) else { return }
        warm = (e, Date())
    }

    private func takeWarm() -> RosterEntry? {
        defer { warm = nil }
        guard let w = warm, Date().timeIntervalSince(w.at) < ColdStart.warmSeconds, !routeStats.skip(w.entry.url), !routeStats.demoted(w.entry.url) else { return nil }
        return w.entry
    }

    private var loginBase: String?

    /// Core 没配 public_url 时名册里是它自己的 127.0.0.1；从别的机器登录时那是本机地址，换成实际登录地址。
    /// 再并入默认的局域网 / tailnet 地址，按 URL 去重。
    private func normalized(_ given: [RosterEntry], from source: String? = nil, switching: Bool = false) -> [RosterEntry] {
        let base = source ?? loginBase ?? activeURL ?? Store.roster.first(where: { !$0.isLocal })?.url
        var out: [RosterEntry] = []
        for var e in given {
            if e.core_id != RosterEntry.localID, RosterEntry.isLoopback(e.url), let base, !RosterEntry.isLoopback(base) { e.url = base }
            out.append(e)
        }
        if let base, !out.contains(where: { $0.url == base }) { out.insert(RosterEntry(core_id: "primary", url: base, priority: -1), at: 0) }
        if !switching {
            for d in Store.defaultRoster where !out.contains(where: { $0.url == d.url }) { out.append(d) }
        }
        var seen = Set<String>()
        return out.filter { seen.insert($0.url).inserted }.sorted { $0.priority < $1.priority }
    }

    /// not_primary 的主核和名册用于下一次选路，不触发设备确认。
    private func adoptTopology(_ topology: CoreTopology) {
        var roster = topology.roster.isEmpty ? Store.roster : normalized(topology.roster)
        if let primary = topology.primary, let u = URL(string: primary), ["http", "https"].contains(u.scheme ?? ""), u.host != nil {
            if let index = roster.firstIndex(where: { $0.url == primary }) { roster[index].priority = -1 }
            else { roster.insert(RosterEntry(core_id: "primary", url: primary, priority: -1), at: 0) }
        }
        let before = Store.roster.map { "\($0.url)|\($0.kind ?? "")" }
        Store.roster = roster
        // hello_ok 带回的名册变了（如新加了局域网 / 国内入口）：空闲时按新名册重新选路
        if roster.map({ "\($0.url)|\($0.kind ?? "")" }) != before { recheckRoute("roster") }
    }

    /// rebind：用户明确选了要加入这台 Familiar（加入链接 / web 的「换到这个 Familiar」）：覆盖绑定，并把本机上不是它的 Core 退休。
    /// 其余情况（自动登录 / 刷新 / 选路）host_id 对不上就不收这份会话、不改绑定，返回 false（Core 已回 wrong_core，这里是老 Core 的兜底）
    @discardableResult
    private func apply(_ r: AuthResult, from base: String? = nil, rebind: Bool = false,
                       adopting machine: AdoptedMachine? = nil, entry: Store.CustomEntry? = nil, nodeID: String? = nil) -> Bool {
        guard !Task.isCancelled, !r.refresh.isEmpty, !r.access.isEmpty else { return false }
        let host = r.hostID.lowercased()
        if !rebind, Binding.mismatch(bound: Store.boundHost, got: host) { wrongCore = true; return false }
        let source = !rebind && Store.boundLocal ? Store.localURL :
            base ?? (rebind ? nil : loginBase ?? activeURL) ?? r.roster.min(by: { $0.priority < $1.priority })?.url
        guard let source, ShellBinding.usable(source) else { return false }
        let roster = normalized(r.roster, from: source, switching: rebind)
        let node = nodeID ?? Store.nodeID
        Keychain.flush()
        let replace = rebind || firstRun || Store.firstOpenPending
        guard ShellBinding.update(refresh: r.refresh, secret: r.deviceSecret.isEmpty ? nil : r.deviceSecret,
                                  replace: replace, { profile in
            if rebind {
                profile = ShellBinding()
            }
            if let machine { profile.adopted = machine }
            if let entry { profile.customEntry = entry; profile.lastGood = entry.url }
            if Binding.valid(host), rebind || profile.boundHost.isEmpty { profile.boundHost = host }
            profile.coreURL = source
            if rebind || profile.boundHost.isEmpty || profile.adopted == nil && !profile.boundLocal {
                profile.boundLocal = LocalAuth.isLocalCore(source)
            }
            if let machine = profile.adopted, OwnMachineEntry.accepts(machine, hostId: host, url: source) {
                profile.adopted?.lastOkURL = source
            }
            profile.nodeID = node
            profile.deviceRemoved = false
            profile.firstOpenPending = false
            if !r.corePub.isEmpty { profile.corePub = r.corePub }
            profile.roster = roster.filter { $0.core_id != Store.customID && $0.url != profile.customEntry?.url }
        }) else {
            // 换机失败由调用方呈现。原生连接仍持有上一台机器的有效令牌。
            if !rebind && entry == nil && accessToken == nil {
                loginIssue = "save_failed"
                reverify = true
            }
            return false
        }
        if let nodeID, nodeID != Store.nodeID { Store.rotateNodeID(to: nodeID) }
        loginBase = source
        // 在通知页面或关闭上一个连接前更新本机入口，避免状态推送仍携带旧 LAN 地址。
        if Store.boundLocal { activeURL = Store.localURL }
        else if replace { OwnMachineEntry.clearLegacySolo(.standard) }
        if rebind, !Store.boundLocal, Binding.valid(host) { retireStrayLocalCores() }
        wrongCore = false
        removed = false
        reverify = false
        httpRefreshUnreachable = false  // 又有可用令牌了：HTTP 刷新这条路恢复了（下一轮不可达时再置位）
        appliedAtMs = Int(Date().timeIntervalSince1970 * 1000)
        loginIssue = nil
        refreshToken = r.refresh
        accessToken = r.access
        client?.updateAccessToken(r.access)
        ownerID = r.ownerID
        corePub = Store.corePub
        expiresIn = r.expiresIn
        sessionVersion += 1
        NotificationCenter.default.post(name: Notification.Name("pam.sessionRotated"), object: nil)
        refreshTask?.cancel()
        let wait = UInt64(max(60, r.expiresIn - 120)) * 1_000_000_000
        refreshTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: wait)
            guard !Task.isCancelled else { return }
            _ = await self?.refresh()
        }
        // 首次流程里 claim 登录也走这里（OwnMachineCore.adopt → adoptWebSession），但不在这退出首次：
        // 用户还要看引擎页 / 就绪页，点「开始使用」（OwnMachineModel.finish → completeFirstRun）才切到 WebView
        return true
    }

    /// 加入了别处的 Familiar 之后：本机上还在答话、但 host_id 不是绑定那台的 Core（Mac 独立核 / 旧本地核）退休——停服务、plist 挪开不再随登录启动、
    /// 数据移进存档目录（不删）。认不出的（老核没有 host_id、没在跑）不动。开发时自己另起的进程不归我们管：不杀、不动它的数据（它占着端口时本机核回退本来就被绑定挡住）
    private func retireStrayLocalCores() {
        let bound = Store.boundHost
        guard !bound.isEmpty else { return }
        Task.detached {
            var answers: [(LocalCoreService, String?)] = []
            for s in LocalCoreService.all(home: URL(fileURLWithPath: SecretFile.home)) {
                let h = await CoreHTTP.health("http://127.0.0.1:\(s.port)", timeout: 1)
                answers.append((s, h.flatMap { $0.hostID.isEmpty ? nil : $0.hostID }))
            }
            for s in LocalRetirePlan.targets(bound: bound, answers: answers) { await Self.retire(s, to: bound) }
        }
    }

    private nonisolated static func retire(_ s: LocalCoreService, to bound: String) async {
        let fm = FileManager.default
        let home = URL(fileURLWithPath: SecretFile.home)
        // 旧登录任务可能在用户已换回本机后才返回。退休前再次确认绑定与登录项的归属。
        guard Store.boundHost == bound, !Store.boundLocal else { return }
        switch s.agentVerdict(home: home) {
        case .absent, .foreign: return
        case .healthy, .dead: break
        }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/launchctl")
        p.arguments = ["bootout", "gui/\(getuid())/\(s.label)"]
        p.standardOutput = FileHandle.nullDevice
        p.standardError = FileHandle.nullDevice
        try? p.run()
        p.waitUntilExit()
        let plist = s.plist(home: home)
        let aside = plist.appendingPathExtension("retired")
        try? fm.removeItem(at: aside)
        try? fm.moveItem(at: plist, to: aside)
        // 端口还在答话：不是 launchd 管的那个（开发进程），数据不动
        var stopped = false
        for _ in 0..<20 {
            if await CoreHTTP.health("http://127.0.0.1:\(s.port)", timeout: 1) == nil { stopped = true; break }
            try? await Task.sleep(nanoseconds: 500_000_000)
        }
        guard stopped else { NSLog("本机核 \(s.label) 停不下来，未归档它的数据"); return }
        guard Store.boundHost == bound, !Store.boundLocal else { return }
        do { try RetireMarker.retire(s.dataDir, to: bound) } catch { NSLog("本机核 \(s.label) 数据存档失败：\(error.localizedDescription)") }
    }

    /// 试连新入口才走免登录。已绑定的会话优先刷新，明确作废回到重新验证，离线保留绑定。
    @discardableResult
    func refresh() async -> Bool {
        if firstRun || removed || Task.isCancelled { return false }
        let generation = credentialGeneration
        if let flight = refreshFlight, flight.generation == generation { return await flight.task.value }
        // 先登记再挂起。调用者（包括旧定时器）被取消时，其他等待者仍可收到轮换结果。
        let task = Task { await self.refreshOnce(generation) }
        refreshFlight = (generation, task)
        defer { if refreshFlight?.task == task { refreshFlight = nil } }
        return await task.value
    }

    private var credentialGeneration = 0
    private var refreshFlight: (generation: Int, task: Task<Bool, Never>)?

    private func refreshOnce(_ generation: Int) async -> Bool {
        func current() -> Bool { !Task.isCancelled && !firstRun && !removed && generation == credentialGeneration }
        guard current() else { return false }
        var rt = refreshToken
        if Store.firstOpenPending { return await autoLogin() }
        if rt == nil { rt = await Keychain.get() }  // 后台队列读凭据文件，不卡主线程
        guard current() else { return false }
        guard let rt else {
            // 刷新令牌不在了，但设备凭据（pds_…）还在：交给选路循环用 Noise hello 的 .secret 握手换回新会话，
            // 不能直接置 reverify 把用户踢回「需要重新加入」。
            let secret = await Keychain.deviceSecret()
            guard current() else { return false }
            if let secret, !secret.isEmpty, !corePub.isEmpty {
                httpRefreshUnreachable = true
                return false
            }
            reverify = true; return false
        }
        var tries: [RefreshTry] = []
        var sawWrongCore = false
        for base in authTargets() {
            guard current() else { return false }
            let loopback = RosterEntry.isLoopback(base)
            do {
                let auth = try await CoreHTTP.refresh(base, token: rt)
                guard current() else { return false }
                let prev = loginBase
                loginBase = base
                guard apply(auth, from: base) else { loginBase = prev; sawWrongCore = true; continue }
                return true
            } catch {
                guard current() else { return false }
                switch error {
                case CoreError.wrongCore: sawWrongCore = true
                case CoreError.notPrimary(let topology): adoptTopology(topology)
                case CoreError.deviceRemoved: removed = true; return false
                case CoreError.lanOnly:
                    loginIssue = "lan_only"
                    tries.append(RefreshTry(loopback: loopback, outcome: .other))
                case CoreError.tooMany:
                    loginIssue = "too_many"
                    tries.append(RefreshTry(loopback: loopback, outcome: .other))
                case CoreError.http(let code, _) where code == 401 || code == 403:
                    tries.append(RefreshTry(loopback: loopback, outcome: .rejected))
                default: tries.append(RefreshTry(loopback: loopback, outcome: .unreachable))
                }
            }
        }
        guard current() else { return false }
        if LoginRecovery.verdict(tries) == .tokenDead { dropDeadToken(); return false }
        if LoginRecovery.anyRejected(tries), Store.boundLocal { return await autoLogin() }
        if sawWrongCore { wrongCore = true }  // 连到的都不是设备加入的那台：停在选择页，不当成令牌作废、也不重新登录
        // 契约 2：每条入口都只是连不上（没有一条给出令牌的结论）—— HTTP 刷新这条路此刻走不通，
        // 让选路循环改用 Noise WS 的 hello 换令牌（能连上中继就还能连上，不用等回家连 Wi-Fi）
        httpRefreshUnreachable = !tries.isEmpty && tries.allSatisfy { $0.outcome == .unreachable }
        return false
    }

    /// 契约 2：访问令牌没了，而 HTTP /v1/auth/refresh 这条路走不通时，用 Noise WS 的 hello 换新会话。
    /// 走这条的前提：中继路由（中继不转 HTTP，登录 / 刷新一律打不到）或 HTTP 刷新整轮都只是连不上（httpRefreshUnreachable），
    /// 并且手上有 Core 的 Noise 公钥（没有就是老 Core，不在明文连接上换令牌）。
    /// 优先刷新令牌；刷新令牌也没有（被拒过 / 清过）就用这台设备留着的凭据（pds_…）。
    private func helloRefreshAuth(_ target: RosterEntry) async -> HelloAuth? {
        guard !corePub.isEmpty else { return nil }
        guard RosterEntry.isRelay(target.url) || RosterEntry.kindOf(target.url) == "relay" || httpRefreshUnreachable else { return nil }
        if let rt = refreshToken { return .refresh(rt) }
        if let saved = await Keychain.get() { return .refresh(saved) }  // 后台队列读凭据文件，不卡主线程
        if let secret = await Keychain.deviceSecret() { return .secret(secret) }
        return nil
    }

    /// 刷新令牌被 Core 拒绝、确认作废：清掉它（内存 + 凭据文件），不再拿它刷新；之后的登录要么本机免登录，要么贴着加入链接重新加入
    private func dropDeadToken() {
        NSLog("刷新令牌被 Core 拒绝，作废令牌已清掉，这台 Mac 需要重新验证")
        refreshToken = nil
        Keychain.set(nil)
        refreshTask?.cancel()
        reverify = true
    }

    // MARK: 与 web 前端共享会话（web/src/lib/bridge.ts 的 StoredSession）

    /// 统一原生传输桥用的 NativeSession：refresh_token 不交给页面（原生是唯一刷新者）。
    func nativeSession() -> [String: Any]? {
        guard !showsFirstOpen, let a = accessToken, let base = pendingCoreBase, hasRecoverableCredential else { return nil }
        var out: [String: Any] = ["transport_protocol": 1,
                "access_token": a, "expires_in": expiresIn, "owner_id": ownerID,
                "roster": ColdStart.webRoster(Store.boundLocal ? connectionPlan : Store.roster, onLocal: RosterEntry.isLoopback(base),
                                              isLocal: { $0.isLocal || RosterEntry.isLoopback($0.url) }).map { e -> [String: Any] in
                    var o: [String: Any] = ["core_id": e.core_id, "url": e.url, "priority": e.priority]
                    if let k = e.kind { o["kind"] = k }  // web 选路按名册类型分档（net.ts routeTier）
                    return o
                },
                "base": base, "node_id": Store.nodeID,
                "saved_at": appliedAtMs > 0 ? appliedAtMs : Int(Date().timeIntervalSince1970 * 1000)]
        if !corePub.isEmpty { out["core_pub"] = corePub }
        if !Store.boundHost.isEmpty { out["host_id"] = Store.boundHost }  // web 据此带 bound，落到别的 Familiar 时停下问用户
        if let c = Store.customEntry, let d = try? JSONEncoder().encode(c),
           let o = try? JSONSerialization.jsonObject(with: d) { out["custom_entry"] = o }
        return out
    }

    /// 兼容旧名字：库内只保留 NativeSession（不含 refresh_token）。
    func webSession() -> [String: Any]? { nativeSession() }

    /// web 层自己刷新令牌后 session.save：刷新令牌已轮换，原生层跟着换，否则下次原生刷新会用作废的旧令牌。
    /// 但页面手里的会话也可能是过期副本（原生已经轮换过、页面还没收到推送，Core 重启后 hello_ok 名册变了又会把整份会话原样存回来）：
    /// 这种回传的 saved_at 早于原生最近一次拿到令牌的时刻，不能拿它覆盖凭据文件——否则下次启动用作废的刷新令牌被 401，
    /// 免登录又只在 Core 本机成立，设备就卡在「暂时连不上」（11-16 0.3.9.80 发布后 Mac 的实际故障）。
    @discardableResult
    func adoptWebSession(_ s: [String: Any], adopting machine: AdoptedMachine? = nil) -> Bool {
        // 缺失或空串令牌的 session.save 直接忽略：绝不能用它把原生有效的 session.json 覆写成无令牌文件。
        guard let access = s["access_token"] as? String, !access.isEmpty,
              let refresh = s["refresh_token"] as? String, !refresh.isEmpty else {
            NSLog("忽略缺少令牌的页面回传会话")
            return false
        }
        guard let o = try? CoreHTTP.parseAuth(s), !o.access.isEmpty, !o.refresh.isEmpty,
              let base = s["base"] as? String, ShellBinding.usable(base) else { return false }
        let host = o.hostID.lowercased()
        let entry: Store.CustomEntry?
        if let raw = s["custom_entry"], !(raw is NSNull) {
            guard let verified = Store.CustomEntry.verified(raw, host: host, pub: o.corePub, base: base) else { return false }
            entry = verified
        } else { entry = nil }
        if let machine {
            guard machine.hostId == host, machine.corePub == o.corePub else { return false }
        }
        // 只有配对、认领或换机明确提交的新入口可以切换主机。旧页面的后台刷新不能反向改绑。
        let switched = machine != nil || (!Store.boundHost.isEmpty && Store.boundHost != host)
        guard !switched || machine != nil || entry != nil else { return false }
        if o.refresh == refreshToken && entry == nil && machine == nil { return !choosingHost }
        let savedAt = (s["saved_at"] as? NSNumber)?.intValue
        guard Self.shouldAdoptWebSession(savedAtMs: savedAt, hasNativeToken: refreshToken != nil, nativeAppliedAtMs: appliedAtMs) else {
            NSLog("忽略页面回传的过期会话（saved_at \(savedAt ?? 0) < 原生 \(appliedAtMs)）")
            return false
        }
        let fromFirstOpen = showsFirstOpen
        guard apply(o, from: base, rebind: switched, adopting: machine, entry: entry) else { return false }
        // 写盘后再交接。包内分流页要等 firstopen.done 才换文档，否则 session.save 的回执会丢失。
        if fromFirstOpen { firstRun = true; choosingHost = false }
        if switched || entry != nil || fromFirstOpen {
            closePreviousConnection()
            if !Store.boundLocal { activeURL = base }
            if !firstRun { startConnection() }
        }
        installingLocal?.cancel()
        return true
    }

    /// 统一传输桥的 session.save：带 refresh_token 的走 adoptWebSession（首次 / 换机 / 登录）；
    /// 已经是原生会话（NativeSession，无 refresh_token）只更新访问令牌 / 名册 / 自选入口，不覆盖原生持有的刷新令牌。
    @discardableResult
    func saveNativeSession(_ session: [String: Any], customEntry: Any?) -> Bool {
        var s = session
        let ce: [String: Any]? = (customEntry as? [String: Any]) ?? (s["custom_entry"] as? [String: Any])
        if let ce { s["custom_entry"] = ce }
        else if s["custom_entry"] is NSNull { s.removeValue(forKey: "custom_entry") }
        if let rt = s["refresh_token"] as? String, !rt.isEmpty { return adoptWebSession(s) }
        guard let a = s["access_token"] as? String, !a.isEmpty,
              (s["node_id"] as? String)?.isEmpty == false,
              let baseRaw = s["base"] as? String, ShellBinding.usable(baseRaw),
              hasRecoverableCredential else { return false }
        let host = (s["host_id"] as? String ?? Store.boundHost).lowercased()
        if !host.isEmpty, Binding.mismatch(bound: Store.boundHost, got: host) { wrongCore = true; return false }
        let base = baseRaw
        let savedAt = (s["saved_at"] as? NSNumber)?.intValue
        guard Self.shouldAdoptWebSession(savedAtMs: savedAt, hasNativeToken: refreshToken != nil, nativeAppliedAtMs: appliedAtMs) else {
            NSLog("忽略页面回传的过期会话（saved_at \(savedAt ?? 0) < 原生 \(appliedAtMs)）")
            return false
        }
        if let ce {
            let pub = (s["core_pub"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? Store.corePub
            guard let verified = Store.CustomEntry.verified(ce, host: host.isEmpty ? Store.boundHost : host,
                                                            pub: pub, base: base) else { return false }
            guard Store.saveCustomEntry(verified) else { return false }
        }
        if let raw = s["roster"] as? [[String: Any]] {
            let roster = raw.compactMap { e -> RosterEntry? in
                guard let id = e["core_id"] as? String, let u = e["url"] as? String else { return nil }
                return RosterEntry(core_id: id, url: u, priority: e["priority"] as? Int ?? 9, kind: e["kind"] as? String)
            }
            if !roster.isEmpty { Store.roster = normalized(roster, from: base, switching: false) }
        }
        wrongCore = false
        removed = false
        reverify = false
        loginIssue = nil
        if accessToken != a { credentialGeneration += 1 }
        accessToken = a
        client?.updateAccessToken(a)
        if let o = s["owner_id"] as? String { ownerID = o }
        if let e = s["expires_in"] as? Int { expiresIn = e }
        if let pub = s["core_pub"] as? String, !pub.isEmpty { corePub = pub; Store.corePub = pub }
        if let saved = savedAt { appliedAtMs = max(appliedAtMs, saved) }
        else { appliedAtMs = max(appliedAtMs, Int(Date().timeIntervalSince1970 * 1000)) }
        sessionVersion += 1
        NotificationCenter.default.post(name: Notification.Name("pam.sessionRotated"), object: nil)
        if !firstRun && loopTask == nil { startConnection() }
        return true
    }

    /// 页面回传的会话要不要采纳：原生还没有令牌（首次 / 退出登录后）或回传不带 saved_at（配对流程 OwnMachineModel.adopt）照收；
    /// 带了 saved_at 的，只收不比原生最近一次 apply 更旧的（页面自己刷新 / 登录后 saved_at 是当时的 Date.now()）。
    nonisolated static func shouldAdoptWebSession(savedAtMs: Int?, hasNativeToken: Bool, nativeAppliedAtMs: Int) -> Bool {
        guard hasNativeToken, let savedAtMs else { return true }
        return savedAtMs >= nativeAppliedAtMs
    }

    // MARK: 连接主循环

    func start() {
        if firstRun { return }  // 首次打开：不连任何入口，等 React 首屏 / 本机核交接完成
        // 乙链路（2.4）：启动时读剪贴板，识别 FAMILIAR 算力链接存 UserDefaults；处理过的链接不记（同一条只问一次，页面那边也再查一遍自己的清单）
        let clip = NSPasteboard.general.string(forType: .string)
        if let code = FirstOpen.pendingCode(fromClipboard: clip, handled: Store.handledShareCodes) {
            Store.pendingShareCode = FirstOpen.withSharer(code, FirstOpen.sharer(in: clip))
        }
        startConnection()
    }

    /// 已解析的设备加入链接只交给正在显示的加入页。
    var firstOpenJoinLink: String?

    func queueJoinLink(_ url: URL) -> Bool {
        guard showsFirstOpen else { return false }
        firstOpenJoinLink = url.absoluteString
        NotificationCenter.default.post(name: FirstOpen.joinLinkPending, object: nil)
        return true
    }

    /// 算力链接：记成待兑换链接（页面启动时读 pending_share_code，Core 就绪后弹「接受算力分享」）；页面已开着就直接通知它。
    /// 这个链接是否处理过由页面判断（处理过只提示一句、不再弹），所以这里不查清单。
    /// 认不出链接（抄错 / 截断，不是 FAMILIAR-XXXX-XXXX-XXXX-XXXX）要弹框说明，不能静默只把 App 拉到前台（0.3.7 冒烟 B6；文案同 Android shr_link_bad）
    func openShareLink(_ url: URL) {
        if FirstOpen.isTeamInvite(url) { openTeamInvite(); return }  // 团队邀请不是加入链接：先按语义分开，别掉进「不是算力链接」那条
        if FirstOpen.parseJoin(url.absoluteString) != nil {
            Shell.open()
            // 深链不切换已登录账户，也不清已有会话；换入口必须由用户在应用里主动操作。
            if !queueJoinLink(url) {
                let alert = NSAlert()
                alert.messageText = L("这台电脑已经连接了 Familiar")
                alert.informativeText = L("加入链接用于添加新设备，请在还未登录的设备上打开。")
                alert.addButton(withTitle: L("知道了"))
                Task { _ = await AppLock.shared.present(alert) }
            }
            return
        }
        guard let code = FirstOpen.code(fromLink: url) else {
            Shell.open()
            let a = NSAlert()
            a.messageText = L("链接里没有有效的算力链接")
            a.informativeText = L("算力链接的格式是 FAMILIAR-XXXX-XXXX-XXXX-XXXX，请核对链接后重试。")
            a.addButton(withTitle: L("知道了"))
            Task { _ = await AppLock.shared.present(a) }  // 应用锁锁着时等解锁再弹；主窗口还没建好就 runModal
            return
        }
        let pending = FirstOpen.withSharer(code, FirstOpen.sharer(in: url.absoluteString))  // 分享页拉起时带 &from=<分享人署名>
        Store.pendingShareCode = pending
        if firstRun { NotificationCenter.default.post(name: FirstOpen.shareCodePending, object: nil) }
        Shell.shareCode(pending)
    }

    /// 团队邀请（`familiar://invite#…` / `#invite=…`）：语义是「加入一个团队」，和配对加入这台 Familiar（join）相反。
    /// 没有团队功能的那份构建只画一页固定说明：不解析载荷（# 后面是什么都不看）、不发任何请求、不记失败（docs/design/nogroup-variant.md §4）。
    /// 有团队功能的构建这条链接归页面（web 的 JoinTeam 属 Group），壳只把窗口拉到前面并说清在哪儿打开。
    private func openTeamInvite() {
        Shell.open()
        let a = NSAlert()
        if AppVariant.current.groupEnabled {
            a.messageText = L("这是一条团队邀请")
            a.informativeText = L("在 Familiar 的团队页里打开它才能加入。")
        } else {
            a.messageText = L("这个 Familiar 版本没有团队功能")
            a.informativeText = L("请安装团队版来接受邀请。")
        }
        a.addButton(withTitle: L("返回首页"))
        Task { _ = await AppLock.shared.present(a) }
    }

    func completeFirstRun() {
        installingLocal?.cancel()  // 改选了别的入口，迟到的本机就绪不得再接管
        guard firstRun else { return }
        firstRun = false
        startConnection()
    }

    /// 分流页「我已经有 Familiar 入口」：地址存成自选入口（同 设置 › 用我自己的机器），结束首次页，交给正常的登录 / 连接流程
    /// （局域网免登录；公网入口一律不免登录，兜底页转「需要重新加入」贴一条加入链接）。不先等检查：同时探一次入口，探不通就自己回到填地址页，不让人干等 15 s
    private func connectEntry(_ e: Store.CustomEntry) {
        // 中继入口（host_id != nil）不托管 HTTP、也不做免登录：无会话且没有可用的刷新令牌 + Noise 公钥时，
        // 直接 completeFirstRun() 会把人推进连接遮罩死锁；留在首屏给出明确错误，改走加入链接 / 本机安装。
        if FirstOpen.relayEntryNeedsSession(hostId: e.host_id,
                                            hasSession: webSession() != nil || accessToken != nil,
                                            hasRefreshToken: hasRefreshCredential,
                                            hasCorePub: !(e.core_pub ?? "").isEmpty || !Store.corePub.isEmpty || !corePub.isEmpty) {
            firstOpenNotice = FirstOpenNotice(text: e.url, message: L("这个远程转发地址需要加入链接，或这台 Mac 上已登录的会话才能连接。请粘贴加入链接，或在这台电脑上安装 Familiar。"))
            NSLog("拒绝无会话的中继入口：%@", e.url)
            return
        }
        credentialGeneration += 1
        ShellBinding.stage(ShellBinding(customEntry: e))
        firstOpenNotice = nil
        completeFirstRun()
        guard e.host_id == nil else { return }  // 中继链接不托管 HTTP，探不了，交给连接流程
        Task { [weak self] in
            let h = await CoreHTTP.health(e.url, timeout: FirstOpen.probeTimeout(e.url))
            let ok = !(h?.coreID ?? "").isEmpty  // 回的不是 Core（别的网站）也算不对
            if let self, h?.newDevice == "invite", !self.everConnected, Store.customEntry == e { self.entryInvite = true }
            guard let self, !ok, !self.everConnected, Store.customEntry == e else { return }
            self.returnToFirstOpen(FirstOpenNotice(text: e.url, message: L("连不上这个地址。检查地址有没有写错，以及这台 Mac 和它是不是在同一个网络里。")))
        }
    }

    /// 回分流页时带回去的东西：入口页预填的地址和一句说明（nil = 用户自己点的「换一个入口」，回选择页）
    struct FirstOpenNotice: Equatable { var text: String; var message: String }
    @Published private(set) var firstOpenNotice: FirstOpenNotice?
    /// 分流页填的地址是别人的 Familiar（/v1/health 说 new_device=invite，多半是把下载站或朋友的地址当成了入口）：「需要重新加入」页先说清楚要加入链接
    @Published private(set) var entryInvite = false

    /// 连接页 / 「需要重新加入」页上能不能「换一个入口」：入口是这次在分流页填的、还一次都没连上过（公开包才有分流页）
    var canReturnToFirstOpen: Bool { !firstRun && ((Store.firstOpenPending && !everConnected && Store.customEntry != nil) || reverify || removed) }

    /// 仅切换包内页面。保留旧绑定和原生连接，直至 session.save 写盘成功。
    @Published private var choosingHost = false
    func chooseHost() {
        installingLocal?.cancel()
        if !firstRun && !Store.firstOpenPending { choosingHost = true }
        else { returnToFirstOpen(force: true) }
    }

    /// 停掉对那个入口的登录 / 重新加入 / 重连，清掉自选入口，整页回到分流页（notice 有值时直接进填地址页并显示说明）
    /// force = 连接失败页的「换个地址」：不管入口是不是这次在分流页填的，都放用户回分流页（不再只有「立即重试」这一条死路）
    func returnToFirstOpen(_ notice: FirstOpenNotice? = nil, force: Bool = false) {
        guard canReturnToFirstOpen || (force && !firstRun) else { return }
        stopConnection()
        ShellBinding.stage()
        removed = false
        firstOpenNotice = notice
    }

    /// 页面确认退出后不能再自动免登录，重新选择入口才建立下一份会话。
    func signedOutByWeb() { resetThisMac() }

    /// 统一传输桥的 session.clear：停连接（WS / 隧道 / 在途请求一起关）+ 清绑定 / 刷新令牌 / 设备凭据。
    /// 返回是否落盘成功；失败时由页面按 clear_failed 重试本机清理（不重复 auth.logout）。
    @discardableResult
    func clearSessionForBridge() -> Bool {
        stopConnection()
        lastTransportEpoch = nil
        let ok = Store.forgetCore()
        removed = false
        return ok
    }

    /// 统一传输桥 transport.start：已有会话但连接循环没跑起来时拉起它。
    func ensureTransportStarted() {
        guard !firstRun, !removed, !reverify, !wrongCore else { return }
        if loopTask == nil { startConnection() }
    }

    /// transport.stop / session.clear：只停连接和隧道，不动凭据（凭据由 session.clear 清）。
    func pauseTransport() {
        loopTask?.cancel(); loopTask = nil
        closePreviousConnection()
    }

    /// 统一传输桥的 TransportStatePayload（transport.state / transport.status）。
    func transportStateSnapshot() -> [String: Any] {
        let state: String
        switch conn {
        case .offline: state = (failures > 0 || everConnected) ? "reconnecting" : (loopTask != nil && !firstRun ? "connecting" : "idle")
        case .connecting: state = everConnected ? "reconnecting" : "connecting"
        case .connected: state = transportRole.connectedState
        }
        var out: [String: Any] = [
            "state": state,
            "via_relay": RosterEntry.isRelay(activeURL ?? ""),
            "uses_relay_http": Tunnel.current != nil && RosterEntry.isRelay(activeURL ?? ""),
            "http_base": activeURL ?? client?.entry.url ?? ShellBinding.current.base ?? "",
            "seq": Store.lastSeq,
        ]
        if let c = client, !c.coreID.isEmpty { out["coreId"] = c.coreID }
        if let v = activeURL, !v.isEmpty { out["via"] = v }
        if let e = transportErrorCode() { out["error"] = e }
        if failures > 0 { out["fails"] = failures }
        if case .connected = conn {
            out["role"] = transportRole.role
            out["connection_generation"] = connectAttemptId
            if transportRole.role != nil { out["back_on_cloud"] = Int(backOnCloudAt) }
        }
        if upgradingSince != nil { out["restarting"] = "soon" }
        if let issue = loginIssue, !issue.isEmpty { out["issue"] = issue }
        return out
    }

    private func transportErrorCode() -> String? {
        if removed { return "removed" }
        if wrongCore { return "wrong_core" }
        if reverify { return "needs_join" }
        if let issue = loginIssue {
            switch issue {
            case "lan_only": return "lan_only"
            case "too_many": return "too_many"
            default: break
            }
        }
        if versionHold { return "core_too_old" }
        if conn == .offline && failures > 0 && !everConnected { return "lost" }
        return nil
    }

    func transportStatusReply() -> [String: Any] {
        let via = activeURL ?? ""
        let sessionValue: Any = nativeSession().map { $0 as Any } ?? NSNull()
        return [
            "ok": true,
            "state": transportStateSnapshot(),
            "session": sessionValue,
            "via": via,
            "via_relay": RosterEntry.isRelay(via),
            "uses_relay_http": Tunnel.current != nil && RosterEntry.isRelay(via),
            "http_base": via,
        ]
    }

    /// hello_ok → transport.hello：协议无关透传。
    /// 整份原始 hello_ok 深拷贝后交给页面，只剔除协议信封 `type` 与原生独占的凭据控制面
    /// （`auth` / `refresh_token` / `device_secret` / `access_token`）；不维护字段白名单，
    /// `min_proto`、`reset_reason`、dict / string 形态的 `restarting` 以及 Core 未来新增字段全部原样保留。
    /// 只按需补齐 / 规范化桥已有的固定键（coreId、seq、last_seq、platform、resync），不覆写其他公开字段。
    func forwardTransportHello(_ f: [String: Any]) {
        var h = deepCopyJSON(f) as? [String: Any] ?? [:]
        for key in ["type", "auth", "refresh_token", "device_secret", "access_token"] {
            h.removeValue(forKey: key)
        }
        let coreID = (h["core_id"] as? String).flatMap { $0.isEmpty ? nil : $0 }
            ?? (h["coreId"] as? String).flatMap { $0.isEmpty ? nil : $0 }
            ?? client?.coreID ?? ""
        h["coreId"] = coreID
        // 同一文档重连时不会再注入 nativeJSON。把本次握手确认的回切时间一起交给页面。
        h["connection_generation"] = connectAttemptId
        h["transport_via"] = activeURL
        h["back_on_cloud"] = transportRole.role == nil ? nil : Int(backOnCloudAt)
        let rawSeq: Any
        if let v = f["seq"] { rawSeq = v }
        else if let v = h["seq"] { rawSeq = v }
        else { rawSeq = 0 }
        h["seq"] = (rawSeq as? NSNumber)?.intValue ?? (rawSeq as? Int) ?? 0
        h["last_seq"] = Store.lastSeq
        if (h["platform"] as? String)?.isEmpty != false {
            h["platform"] = "macos"
        }
        let epoch = (h["epoch"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        var epochChanged = false
        if !epoch.isEmpty {
            if let prev = lastTransportEpoch, !prev.isEmpty, prev != epoch { epochChanged = true }
            lastTransportEpoch = epoch
        }
        if h["reset"] as? Bool == true || h["resync"] as? Bool == true || epochChanged {
            h["resync"] = true
            transportBridge?.resetEventReplay()
        }
        transportBridge?.pushHello(h)
    }

    private func requeueShareCode() {
        // 上一次问过的算力链接在换核后重新问一次——但用户明确点过「不用这条算力」的不再打扰（判断在 FirstOpen.requeueAfterCoreSwitch）
        if Store.pendingShareCode == nil,
           let code = FirstOpen.requeueAfterCoreSwitch(handled: Store.handledShareCodes, rejected: Store.rejectedShareCodes) {
            Store.pendingShareCode = code
        }
    }
    /// 连接失败页「重置本机设置」：忘掉这台 Mac 记住的入口、会话和名册，回到最开始的分流页（不碰本机上已装好的数据和别的设备）
    /// 保持设备标识不变：重置后用加入链接连回同一台 Familiar，Core 认的还是原来那台设备，
    /// 设备列表不会多出重复条目、perm.* 和配对也不会丢（换身份只在被移除后成功切到本机与 node_taken 重试）。
    func resetThisMac() {
        let reload = showsFirstOpen
        stopConnection()
        removed = false; wrongCore = false; loginIssue = nil; entryInvite = false; reverify = false
        corePub = ""
        OwnMachineEntry.clear()
        Keychain.clearSessionNow()  // SecretsFile 里的 refresh_token + device_secret 一起彻底清掉（不只是 Keychain.set(nil)）
        Store.forgetCore()  // 清入口 / 名册（roster）/ 绑定（bound_host / bound_local），不换 node_id：重连同一台 Familiar 仍是原来那台设备
        firstOpenNotice = nil
        firstRun = true
        if reload { NotificationCenter.default.post(name: Self.reloadWebNote, object: nil) }
    }

    private func closePreviousConnection() {
        transportBridge?.clearHello()
        loopTask?.cancel(); loopTask = nil
        localStartTask?.cancel(); localStartTask = nil
        SoloCore.cancelRecovery()
        backoff?.cancel()
        attemptAborted = true
        for racer in racers { racer.close() }
        racers = []
        client?.close(); client = nil
        transportRole = TransportRole()
        warm = nil; switchTarget = nil; wrongCore = false
        everConnected = false; failures = 0; lanOnly = false; httpRefreshUnreachable = false; routeStats.clear()
        conn = .offline
    }

    private func stopConnection() {
        firstRun = true
        choosingHost = false
        installingLocal?.cancel()
        refreshTask?.cancel()
        closePreviousConnection()
        accessToken = nil; refreshToken = nil; activeURL = nil; loginBase = nil
        corePub = ""; ownerID = ""
        loginIssue = nil; entryInvite = false; reverify = false
        firstOpenNotice = nil
    }
    /// 菜单里「移除这台 Mac 上的 Familiar」：入口只在这台 Mac 装过本机服务、并记成了自己的 Familiar 时出现（SoloRemoval.available）。
    /// plist 文件在就算装过（哪怕它指向的 .app 已经被移走、launchd 起不来）：数据还在，用户要能把它清掉
    var canRemoveLocalService: Bool {
        SoloRemoval.available(plistExists: SoloCore.agentPresent, adoptedHostID: OwnMachineEntry.load()?.hostId, soloHostID: OwnMachineEntry.soloHostID)
    }

    /// 移除这台 Mac 上的 Familiar：只有当前连着的就是它才发 machine.uninstall（清单同 npx @yoliyoli/familiar uninstall，由 Familiar 自己停服务、删数据、解除通道登记）。
    /// 成功后忘掉这台 Mac 记住的入口和登录（含「已记成自己的 Familiar」），回到最开始的选择页；App 本身留着，拖进废纸篓即可。
    func removeLocalService() async -> SoloRemoval.Outcome {
        guard case .connected = conn, let client else { return .notConnected }
        guard SoloRemoval.isThisMac(activeURL) else { return .notThisMac }
        let o = await SoloRemoval.run { m, p in try await client.request(m, p, timeout: 30) }
        if case .removed = o {
            OwnMachineEntry.clear()
            resetThisMac()
        }
        return o
    }

    /// 本机安装和版本提示共用这次交接。健康检查只表示可试连，原会话要保留到新绑定写盘。
    func adoptSoloCore(url: String, host: String = "") async throws {
        guard LocalAuth.isLocalCore(url) else { throw CoreError.wrongCore(host) }
        let wasRemoved = removed
        let node = wasRemoved ? Store.newNodeID() : Store.nodeID
        try Task.checkCancellation()
        let auth = try await CoreHTTP.login(url, nodeID: node, bound: host)
        try Task.checkCancellation()
        guard host.isEmpty || auth.hostID == host else { throw CoreError.wrongCore(auth.hostID) }
        try await CoreHTTP.verifyLocalSession(auth, url: url, nodeID: node)
        try Task.checkCancellation()
        let machine = AdoptedMachine(hostId: OwnMachineEntry.soloHostID, corePub: auth.corePub, relayURL: "",
            coreId: SoloIdentity.nodeID, adoptedAt: Date().timeIntervalSince1970 * 1000, lastOkURL: url)
        guard apply(auth, from: url, rebind: true, adopting: machine, nodeID: node) else {
            throw CoreError.bad(L("无法保存登录信息"))
        }
        if wasRemoved { requeueShareCode() }
        closePreviousConnection()
        firstRun = false
        choosingHost = false
        entryInvite = false
        firstOpenNotice = nil
        KeepAwake.shared.start()
        startConnection()
    }

    /// 用加入链接换到的会话（令牌和名册形状同 Core 登录回复）：交给同一条会话路径后结束首次页
    func adoptAccountSession(_ s: [String: Any]) throws {
        let r = try CoreHTTP.parseAuth(s)
        guard apply(r, from: s["base"] as? String, rebind: true) else { throw CoreError.bad(L("无法保存登录信息")) }
        completeFirstRun()
    }

    // MARK: 包内 Web 首屏（app://familiar/index.html，P14/P7）

    /// 正在跑的那一次「在这台电脑上装 Familiar」（桥 localcore.install）：同一时刻只跑一次，重复点击共用同一次
    @MainActor private var installingLocal: Task<String, Error>?
    var showsFirstOpen: Bool { firstRun || choosingHost || reverify || removed }
    /// 进度与安装任务同寿命，重新加载页面或再次点击不会重置步骤。
    private(set) var localCoreProgress: [String: Any]?
    var localCoreInstalling: Bool { installingLocal != nil }

    /// 「在这台电脑上运行」：装好本机核并等它能服务（几分钟，第一次要装运行环境）。成功时记成自有机器、结束首启并开始连它。
    @MainActor
    func installLocalCore() async throws -> String {
        if let installingLocal { return try await installingLocal.value }
        guard showsFirstOpen else { throw CancellationError() }
        let task = Task { @MainActor () -> String in
            var step = "prepare"
            do {
                try Task.checkCancellation()
                let url = try await SoloCore.installAndWait { index in
                    step = index == 0 ? "prepare" : "wait"
                    self.localCoreProgress = ["step": step, "state": "running", "since": Int(Date().timeIntervalSince1970 * 1000)]
                }
                try Task.checkCancellation()
                guard self.showsFirstOpen else { throw CancellationError() }
                try await self.adoptSoloCore(url: url)
                self.installingLocal = nil
                self.localCoreProgress = ["step": "wait", "state": "done"]
                return url
            } catch {
                self.installingLocal = nil
                if error is CancellationError || Task.isCancelled {
                    self.localCoreProgress = nil
                } else {
                    let why = InstallFailureText.message(for: error)
                    self.localCoreProgress = ["step": step, "state": "failed", "error": why, "line": why]
                }
                throw error
            }
        }
        installingLocal = task
        return try await task.value
    }

    /// 包内首屏的 Web 配对 / 加入成功（桥 firstopen.done）：会话已经由 session.save 交给原生（adoptWebSession），
    /// 这里只负责结束首启 / 重新加入这两种态，并让连接主循环按新会话跑起来（WebView 随后重载到会话入口）。
    @MainActor
    @discardableResult
    func finishFirstOpenByWeb() -> Bool {
        // 会话刚由 session.save 交过来：这时 activeURL 可能还没定（连接主循环还没跑到），所以只判令牌到手
        guard !choosingHost, accessToken != nil, refreshToken != nil else { return false }
        reverify = false
        removed = false
        entryInvite = false
        firstOpenNotice = nil
        Store.firstOpenPending = false
        if firstRun {
            completeFirstRun()
        } else {
            NotificationCenter.default.post(name: Self.reloadWebNote, object: nil)
        }
        return true
    }

    /// 包内首屏「连接我已有的 Agent Computer」填的入口（桥 firstopen.entry）：存成自选入口并按正常流程连它。
    /// 只收 http(s)：包内页不能借这条把壳带到别的 scheme 去。解析统一走 FirstOpen.parseEntry（与原生分流页同一口径：
    /// 去掉 query / fragment。裸中继地址没有加入凭据，要求改用完整加入链接）。
    /// 返回 nil = 地址不收，字符串 = 收到的入口。
    @MainActor
    func connectEntryFromWeb(_ base: String) -> String? {
        // 已有会话只能用带握手结果的 session.save 交接。旧桥不能凭一个地址替换绑定。
        guard firstRun, accessToken == nil, refreshToken == nil else { return nil }
        let text = base.trimmingCharacters(in: .whitespacesAndNewlines)
        let lower = text.lowercased()
        firstOpenNotice = nil
        guard lower.hasPrefix("https://") || lower.hasPrefix("http://"), let e = FirstOpen.parseEntry(text),
              ShellBinding.usable(e.url) else { return nil }
        if FirstOpen.relayEntryNeedsSession(hostId: e.hostId,
                                            hasSession: webSession() != nil || accessToken != nil,
                                            hasRefreshToken: hasRefreshCredential,
                                            hasCorePub: !(e.corePub ?? "").isEmpty || !Store.corePub.isEmpty || !corePub.isEmpty) {
            firstOpenNotice = FirstOpenNotice(text: e.url, message: L("这个远程转发地址需要加入链接，或这台 Mac 上已登录的会话才能连接。请粘贴加入链接，或在这台电脑上安装 Familiar。"))
            NSLog("firstopen.entry 拒绝无会话的中继入口：%@", e.url)
            return nil
        }
        connectEntry(Store.CustomEntry(url: e.url, host_id: e.hostId, core_pub: e.corePub, saved_at: Date().timeIntervalSince1970 * 1000))
        return e.url.hasSuffix("/") ? e.url : e.url + "/"
    }

    // MARK: 没有会话时的有限连接 / 回包内首屏

    /// 本机核正在拉起 / 安装 / 重试中（AppState 的有限启动动作）
    var localCoreStarting: Bool {
        if localStartTask != nil { return true }
        switch SoloReadinessState.shared.phase {
        case .installing, .retrying: return true
        default: return false
        }
    }

    /// 本机核此刻可能可用：正在启动 / 已就绪 / 数据目录或 plist 还在
    var localCorePresent: Bool {
        localCoreStarting || SoloReadinessState.shared.isReady || Self.localCorePresentOnDisk()
    }

    /// 手上还有可用的刷新令牌（内存或凭据文件）
    var hasRefreshCredential: Bool { refreshToken != nil || FirstRun.hasSavedToken() }

    /// 还有可恢复凭据（刷新令牌或设备凭据任一）
    var hasRecoverableCredential: Bool { refreshToken != nil || FirstRun.hasSavedCredential() }

    /// 没有会话时 WebView 该等一轮有限连接（本机核在起 / 刷新令牌在跑 / 还有可恢复凭据或本机核），而不是空转重试
    var hasFiniteConnectionInFlight: Bool {
        localCoreStarting || refreshInFlight || hasRecoverableCredential || localCorePresent
    }

    /// 没有会话、没有刷新令牌、本机核也不在（被清掉了）：切回包内首屏（有绑定 → 需要重新加入；否则 → 首次分流），
    /// 立即渲染包内 FirstOpen，不空转连接遮罩（黄小鸡）
    @MainActor
    func fallbackToBundledFirstOpenForMissingSession() -> Bool {
        guard webSession() == nil, !showsFirstOpen else { return showsFirstOpen }
        loopTask?.cancel(); loopTask = nil
        backoff?.cancel(); refreshTask?.cancel()
        client?.close(); client = nil
        accessToken = nil; refreshToken = nil; activeURL = nil; loginBase = nil; warm = nil
        conn = .offline
        removed = false; loginIssue = nil; entryInvite = false
        if FirstRun.credentialState().hasAny {
            // 有可恢复凭据（刷新令牌或设备凭据）：不是缺会话残骸，交给连接主循环刷新，绝不进首次态或清配置
            return false
        }
        if Self.hasExternalBinding() {
            // 无凭据但仍有外部绑定：保留 roster / bound_host / core_pub / last_seq / node_id，进入重新验证
            reverify = true
        } else {
            // 未配置 / 已被清空的干净态：静默清掉悬挂的接管记录与无凭据残骸，直接进首次分流
            OwnMachineEntry.clear()
            Store.forgetCore()
            Keychain.clearDanglingCredentialRemnants()
            reverify = false
            firstOpenNotice = nil
            firstRun = true
        }
        return true
    }

    private func startConnection() {
        startNetworkWatch()
        // 本机核常驻待命；App 退出不停止（launchd 管）。装过才管它（换掉更新前的旧代码 / 没在跑就拉起来 / 等就绪），没装不替用户装；
        // mac-solo 和已确认的本机绑定才可自愈，断网不能把远端绑定换成本机核。
        // 唯一实现是 SoloCore（18820）；旧 HA 本地核的 18810 回落已经彻底废弃
        let adopted = OwnMachineEntry.load()
        let soloAdopted = adopted?.hostId.trimmingCharacters(in: .whitespacesAndNewlines) == OwnMachineEntry.soloHostID
        // 明确绑过本机核（boundLocal）或接管的是本机核 mac-solo 时确定性拉起它；其余仍按原规则（自有远端机器 / 配了别的入口不抢）
        let wantsLocal = soloAdopted || Store.boundLocal ||
            (OwnMachineEntry.allowsLocalCore(adopted: adopted) &&
             Binding.allowsStartingLocal(bound: Store.boundHost, boundViaLoopback: Store.boundLocal, hasOtherEntries: !cloud.isEmpty))
        if localStartTask == nil, !Store.publicOnly, !removed, wantsLocal {
            localStartTask = Task {
                defer { if !Task.isCancelled { localStartTask = nil } }
                if await SoloCore.ensureRunning() || Task.isCancelled { return }
                NSLog("本机核未就绪：\(SoloCore.logURL.path)")  // 原因（端口被占 / 刚起就退 / 没就绪）在日志尾巴里
            }
        }
        loopTask?.cancel()
        loopTask = Task { [weak self] in await self?.runLoop() }
    }

    @discardableResult
    func desktopStatus() async throws -> [String: Any] {
        let result = try await CoreHTTP.desktop("desktop.status")
        desktopState = result
        return result
    }

    func configureDesktop(mode: String) async throws -> [String: Any] {
        guard ["auto", "cloud"].contains(mode) else { throw CoreError.bad("桌面模式只能为 auto 或 cloud") }
        let result = try await CoreHTTP.desktop("desktop.configure", ["mode": mode])
        desktopState = result
        client?.close()  // 由同一选路循环重连，WebView 仍只有一个活动入口。
        return result
    }

    /// 睡眠交接仅调用本地控制入口；checkpoint / push / release 由 Core 在 3 s 内完成。
    /// App 要退出：告诉 Core 是退出了（之后的不在线照实说「Familiar 退出了」）
    func willQuit() { client?.reportState("quitting") }

    private func desktopWillSleep() {
        sleeping = true
        if Store.publicOnly { return }
        do { sleepHandoff = try DesktopControl.sleep(base: Store.localURL) }
        catch { NSLog("Mac 睡眠交接未确认，等待 Core 租约处理：\(error.localizedDescription)") }
    }

    private func desktopDidWake() async {
        sleeping = false
        if Store.publicOnly { client?.probe(); return }
        do { desktopState = try await CoreHTTP.desktop("desktop.wake") }
        catch { NSLog("Mac 唤醒通知未送达本地核：\(error.localizedDescription)") }
        // wake 不 claim / configure，会话继续留在当前写者；之后的新回合由 Core 决定。
        client?.probe()
    }

    private var watching = false
    private func startNetworkWatch() {
        guard !watching else { return }
        watching = true
        pathMonitor.pathUpdateHandler = { [weak self] path in
            let sig = "\(path.status)|" + path.availableInterfaces.map(\.name).joined(separator: ",")
            let addrs = ConnTimings.ipv4Signature()
            Task { @MainActor in
                guard let self else { return }
                let addrChanged = ConnTimings.addressChanged(prev: self.lastAddrs, now: addrs)  // 同一块网卡换了 IPv4（换子网 / DHCP 换址）：接口名不变，路径签名看不出来
                if (self.lastPath != nil && self.lastPath != sig) || addrChanged {
                    self.routeStats.clear()  // 上一个网络里的质量（如出门前的局域网）和「最近连上的入口」不作数，重新量
                    self.client?.probe()
                    Shell.netChanged()
                    self.recheckRoute("net")
                    self.networkChanged()
                }
                self.lastPath = sig
                if !addrs.isEmpty { self.lastAddrs = addrs }
            }
        }
        pathMonitor.start(queue: .main)
        Task { [weak self] in  // 连着时定期重新比一次各入口（docs/design/conn-route.md）；两次之间记录里已看得出别的入口明显更好（当前这条回音变慢、超时）就马上比
            var last = Date()
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: UInt64(Self.evalEvery * 1_000_000_000))
                guard let self else { return }
                if Date().timeIntervalSince(last) >= Self.recheckEvery { last = Date(); self.recheckRoute("periodic") }
                else if self.betterKnown() { self.recheckRoute("stats") }
            }
        }
        NSWorkspace.shared.notificationCenter.addObserver(forName: NSWorkspace.willSleepNotification, object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated {
                self?.client?.reportState("sleeping")  // 先告诉 Core 是睡了，不是断网 / 退出
                self?.desktopWillSleep()
            }
        }
        for (name, state) in [("com.apple.screenIsLocked", "locked"), ("com.apple.screenIsUnlocked", "active")] {
            DistributedNotificationCenter.default().addObserver(forName: .init(name), object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated { self?.client?.reportState(state) }  // 锁屏时 Core 不再发点按、截屏，如实告诉用户要先解锁
            }
        }
        NSWorkspace.shared.notificationCenter.addObserver(forName: NSWorkspace.didWakeNotification, object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor in await self?.desktopDidWake() }
        }
    }

    /// 同一绑定的不同入口共用访问令牌。中继不转 HTTP，刷新不可达时由 Noise hello 换令牌。
    func loginForConnection(_ target: RosterEntry) async throws -> AuthResult? {
        guard accessToken == nil, !RosterEntry.isRelay(target.url), !httpRefreshUnreachable, !reverify, !removed else { return nil }
        return try await CoreHTTP.login(target.url)
    }

    private func runLoop() async {
        if accessToken == nil, !removed {
            await warmUp()
            guard !Task.isCancelled else { return }
            // 令牌到手就让页面从探通的入口开始加载，跟下面的原生长连接同时进行（连上后 onReady 再按实际入口设）
            if await refresh(), activeURL == nil, let w = warm { activeURL = w.entry.url }
        }
        while !Task.isCancelled {
            if reverify {
                // 需要重新加入（令牌被拒 / 被清）：停在包内首屏，不用废令牌无限重连；加入成功（apply）或换入口会清掉 reverify
                conn = .offline
                try? await Task.sleep(nanoseconds: 1_000_000_000)
                continue
            }
            if removed {
                // 被移除：停在离线，不打 Core；web 层整屏「已移除」，点「重新连接」后 adoptWebSession 清掉标记
                conn = .offline
                try? await Task.sleep(nanoseconds: 1_000_000_000)
                continue
            }
            if wrongCore {
                // 连到的不是设备加入的那台：停在离线，不打这台 Core；用户在 web 选择页选了之后 adoptWebSession 清掉标记
                conn = .offline
                try? await Task.sleep(nanoseconds: 1_000_000_000)
                continue
            }
            if sleeping {
                try? await Task.sleep(nanoseconds: 1_000_000_000)
                continue
            }
            conn = .connecting
            let target = await pickTarget()
            guard !Task.isCancelled else { return }
            if let target, !RosterEntry.isRelay(target.url), accessToken == nil, !Store.firstOpenPending, httpRefreshUnreachable {
                // 离线冷启后入口重新可达，先拿原凭据刷新，避免空登录的 401 把有效远端绑定打回首启。
                _ = await refresh()
                guard !Task.isCancelled else { return }
            }
            if let target {
                let generation = credentialGeneration
                do {
                    if let auth = try await loginForConnection(target) {
                        guard generation == credentialGeneration, !Task.isCancelled else { continue }
                        guard apply(auth, from: target.url) else { continue }
                    }
                } catch where generation != credentialGeneration || Task.isCancelled {
                    continue
                } catch CoreError.wrongCore {
                    wrongCore = true
                    continue
                } catch CoreError.notPrimary(let topology) {
                    adoptTopology(topology)
                    accessToken = nil
                } catch CoreError.deviceRemoved {
                    removed = true
                    continue
                } catch CoreError.http(let c, _) where (c == 401 || c == 503) && !target.isLocal {
                    // 免登录只在 Core 本机成立：这个入口不认空登录，原地再试永远是 401（令牌作废后 Mac 就是这样卡在「暂时连不上」）。
                    // 整页转「需要重新加入」（加入链接），别的入口手里有令牌照样接着试
                    accessToken = nil
                    reverify = true
                } catch {
                    accessToken = nil
                }
            }
            // 这次 hello 用哪种凭据（契约 2）：常态是访问令牌；手上没有令牌、而 HTTP 刷新这条路走不通（只走中继 / 都连不上）时，
            // 用刷新令牌在 Noise WS 的 hello 上换，换来的会话收下就继续用这条连接
            let helloGeneration = credentialGeneration
            var helloAuth: HelloAuth? = accessToken.map { HelloAuth.access($0) }
            if helloAuth == nil, let target { helloAuth = await helloRefreshAuth(target) }
            if let target, let auth = helloAuth {
                readyThisConnect = false
                // 赛跑的下一条入口（首选 1.5 s 没 hello_ok 就并发起它）：本地核不赛跑；名册里没有别的入口就没有
                // 用刷新令牌 / 设备凭据换令牌时也不赛跑：刷新令牌是一次性的（用一次就轮换），两条连接同时去换只会互相作废
                let altEntry: RosterEntry? = (target.isLocal || auth.needsRefresh) ? nil : {
                    let list = cloud
                    return EntryRace.alternate(primary: target.url, urls: list.map(\.url), kinds: list.map { $0.kind ?? RosterEntry.kindOf($0.url) }, stats: routeStats).map { list[$0] }
                }()
                let secretFallback = auth.needsRefresh ? await Keychain.deviceSecret() : nil  // 4401 回退用（契约 2）
                guard !Task.isCancelled, helloGeneration == credentialGeneration else { continue }
                let (why, used) = await connectOnce(target, hello: auth, secretFallback: secretFallback, alt: altEntry)  // used = 连上的那条入口（没连上 = 最后失败的那条）
                guard !Task.isCancelled else { return }
                NSLog("核心 \(used.core_id) 断开：\(why.text)")
                // 纯中继没有 HTTP 刷新可打：Noise hello 被拒（unauthorized / 401 / 4401）就是令牌问题的直接结论。
                // 与 HTTP 401 同一口径：访问令牌被拒先丢掉它，下一轮用刷新令牌 / 设备凭据在 Noise 里换新会话；
                // 换令牌本身也被拒就清掉失效令牌、置 reverify = true，直接进包内「需要重新加入」页，不再无限重连。
                if why.isUnauthorizedHello, Self.isPureRelayEntry(used) {
                    var canRelayRefresh = hasRefreshCredential
                    if !canRelayRefresh, await Keychain.deviceSecret() != nil { canRelayRefresh = true }
                    guard !Task.isCancelled, helloGeneration == credentialGeneration else { continue }
                    if accessToken != nil, canRelayRefresh {
                        NSLog("中继 hello 被拒（%@）：丢掉被拒的访问令牌，改用刷新令牌重试", why.text)
                        accessToken = nil
                    } else {
                        NSLog("中继 hello 被拒（%@）：失效令牌已清掉，转「需要重新加入」", why.text)
                        dropDeadToken()
                        Keychain.setDeviceSecret(nil)
                    }
                    failures = 0
                    client = nil
                    conn = .offline
                    continue
                }
                if !used.isLocal, why.isEntryFault, client?.sawBye != true {
                    if readyThisConnect {
                        // 连着时断开：等重连上比过 started_at 再记（Core 重启不算入口坏）
                        pendingDrop = (used.url, client?.startedAt)
                    } else {
                        // 没等到 hello_ok 就断：握手不通，连续几次这条入口降档（RouteStats.demoteAfter）
                        routeStats.handshakeFail(used.url)
                        NSLog("入口 \(used.url) 记一次失败（失败率 \(Int((routeStats.failRate(used.url) ?? 0) * 100))%）")
                    }
                }
                if !readyThisConnect { failures += 1 } // 握手前失败：和拿不到入口 / 令牌一样进退避（S03-F1）
                if why == .lanOnly { lanOnly = true; loginIssue = "lan_only" }
                if why == .removed { removed = true; continue }
                if why == .wrongCore { wrongCore = true; continue }
                // 协议版本对不上：要升级 App 或 Familiar 服务器，不是线路问题；改成 60 秒才试一次，升级后用户点重试（retryNow）马上连
                if why == .clientTooOld || why == .coreTooOld {
                    NSLog(why == .clientTooOld ? "这个 App 版本太旧，Familiar 服务器拒绝连接，请升级 App" : "Familiar 服务器版本太旧，请先升级服务器")
                    failures = max(failures, 11)
                    versionHold = true
                }
                if why.refreshesRoster { await refresh() }
                if why == .pinMismatch { corePub = ""; Store.corePub = ""; await autoLogin() }  // Core 换了密钥：重新登录拿新公钥
            } else {
                failures += 1
            }
            if Task.isCancelled { return }
            conn = .offline
            // 连上过又断开：立即重连；一直连不上：0.5 s 起 ×2，封顶 15 s 后一直是 15 s，每次最多缩短 25%（ConnTimings.reconnectDelay）；版本对不上才 60 s
            let delay = ConnTimings.reconnectDelay(failures: failures, justDropped: readyThisConnect, versionHold: versionHold)
            let wait = Task {
                _ = try? await Task.sleep(nanoseconds: UInt64(delay * 1_000_000_000))
            }
            backoff = wait
            await wait.value
            backoff = nil
        }
    }

    private func shouldUseLocalHybrid() async -> Bool {
        guard !Store.publicOnly, let health = await CoreHTTP.health(Store.localURL, timeout: 1), health.role == "hybrid", health.serving,
              Binding.allowsLocal(bound: Store.boundHost, localHostID: health.hostID, hasOtherEntries: !cloud.isEmpty),
              let result = try? await CoreHTTP.desktop("desktop.status") else { return false }
        desktopState = result
        return DesktopStatus(body: result).prefersLocal
    }

    private var backoff: Task<Void, Never>?
    /// 这一次 connectOnce 收到过 hello_ok
    private var readyThisConnect = false
    /// 连着时断开、还没定要不要记成入口坏了一次：(入口, 断开前的 started_at)，下次 hello_ok 时比
    private var pendingDrop: (url: String, startedAt: Int64?)?
    /// 整页「立即重试」/ 恢复联网：跳过当前退避等待，马上再连一次。[user] = 用户亲手点的：握手不通被降档的入口按原档位重新试
    func retryNow(user: Bool = false) {
        if user { routeStats.clearDemoted(); lanOnly = false } // 用户点了重试：只允许局域网时跳过的公网入口也重新试
        failures = 0
        versionHold = false
        backoff?.cancel()
    }

    /// 网络变了（Wi-Fi↔有线、换子网 / 换 IP、断网恢复）：还没连上的尝试绑在旧网络上，掐掉（不记成入口坏）；没连着就跳过退避马上在新网络上再连。连着的情况由 probe / recheckRoute 处理
    private func networkChanged() {
        lanOnly = false // 换了网络：公网入口重新可试
        if case .connected = conn { return }
        attemptAborted = true
        for r in racers { r.close() }
        retryNow()
    }

    /// 设置 › 用我自己的机器：写入 / 清掉自选入口，断开当前连接，由选路循环按新名册（自选入口排第一）重连
    func setCustomEntry(_ e: Store.CustomEntry?) -> Bool {
        guard Store.saveCustomEntry(e) else { return false }
        failures = 0
        backoff?.cancel()
        client?.close()
        return true
    }

    /// 云端按 RoutePick 选（firstReachable）；云端全挂且已失败 ≥3 轮则拉起本地核（design.md §5.1）。
    func pickTarget() async -> RosterEntry? {
        if await shouldUseLocalHybrid() { return local }
        let plan = connectionPlan
        var picked = switchTarget.flatMap { s in plan.first { $0.url == s } }
        if picked == nil, let warm = takeWarm() { picked = plan.first { $0.url == warm.url } }
        switchTarget = nil
        // 最近一次 hello_ok 的入口（切网 / IP 变 / 它握手失败都会作废，RouteStats.lastGood）：还有效就先直连它，不把名册探一遍——探测上限 8 s，探完才开始握手，
        // 这条刚通过，直接连比探一遍快，也不会因为探测抖动（health 成功率约 70%）被误判不通。这次没成，下一轮照下面的选路走
        if picked == nil, Store.pinEntry == nil, let g = routeStats.lastGood, let e = plan.first(where: { $0.url == g }), !routeStats.demoted(g),
           !RoutePick.betterKnown(cur: g, urls: plan.map(\.url), kinds: plan.map { $0.kind ?? RosterEntry.kindOf($0.url) }, stats: routeStats) {
            picked = e
        }
        if picked == nil { picked = await firstReachable(plan) }
        if let picked { return picked }
        if Store.publicOnly { return nil }
        let adoptedNow = OwnMachineEntry.load()
        let soloAdopted = adoptedNow?.hostId.trimmingCharacters(in: .whitespacesAndNewlines) == OwnMachineEntry.soloHostID
        if !OwnMachineEntry.allowsLocalCore(adopted: adoptedNow), !soloAdopted, !Store.boundLocal { return nil }
        let others = !cloud.isEmpty
        if let h = await CoreHTTP.health(local.url, timeout: 1), h.role == "local", h.serving {
            // 本机核当回退：只有设备绑的就是它、或设备根本没配别的入口才行；host_id 对不上（开发时留下的核、另一个 Familiar）不接
            guard Binding.allowsLocal(bound: Store.boundHost, localHostID: h.hostID, hasOtherEntries: others) else { return nil }
            return local
        }
        let localAllowed = soloAdopted || Store.boundLocal ||
            Binding.allowsStartingLocal(bound: Store.boundHost, boundViaLoopback: Store.boundLocal, hasOtherEntries: others)
        guard failures >= 3, localAllowed else { return nil }
        // 已绑定的本机核正在自愈时复用同一次任务，不触发第二次安装。
        if let localStartTask { await localStartTask.value } else { _ = await SoloCore.ensureRunning() }
        guard !Task.isCancelled, soloAdopted || Store.boundLocal, let h = await CoreHTTP.health(local.url, timeout: 1), h.serving,
              Binding.allowsLocal(bound: Store.boundHost, localHostID: h.hostID, hasOtherEntries: others) else { return nil }
        if h.role == "hybrid", !(await shouldUseLocalHybrid()) { return nil }
        return local
    }

    /// 全部地址同时探，按 RoutePick 选（EntryHealth.swift，三端同一套）：局域网通就用；tailnet 和公网同档按最近的成功率和延迟；中继前两档都不通才用。
    private func firstReachable(_ list: [RosterEntry]) async -> RosterEntry? {
        let kinds = list.map { $0.kind ?? RosterEntry.kindOf($0.url) }
        return await RoutePick.pick(list.map(\.url), kinds: kinds, stats: routeStats) { await CoreHTTP.healthy($0) }.map { list[$0] }
    }
    private let routeStats = RouteStats()

    /// 连着时重新选路（docs/design/conn-route.md）：网络变了、定期（5 分钟）、名册变了、记录里已看得出别的入口明显更好（每 10 s 看一次）。按 RoutePick.shouldSwitch 判断要不要换：
    /// 更低一档就换（回家后的局域网），同档要明显更好，不往中继换。页面回复进行中先不换（问 web __pamBusy），等空闲再断开直连选中的入口，不打断回合。
    static let recheckEvery: TimeInterval = 300, recheckGap: TimeInterval = 20, evalEvery: TimeInterval = 10
    private func betterKnown() -> Bool {
        guard case .connected = conn, let cur = client?.entry, !cur.isLocal else { return false }
        return RoutePick.betterKnown(cur: cur.url, urls: cloud.map(\.url), kinds: cloud.map { $0.kind ?? RosterEntry.kindOf($0.url) }, stats: routeStats)
    }
    private var rechecking = false, lastRecheck = Date.distantPast
    /// recheckRoute 选好的入口：断开后选路循环直接连它，不再探一轮
    private var switchTarget: String?
    static func canSwitchRoute(from source: CoreClient, current: CoreClient?, conn: Conn, busy: Bool) -> Bool {
        guard !Task.isCancelled, !busy, current === source, source.isOpen, case .connected = conn else { return false }
        return true
    }

    private func recheckRoute(_ why: String) {
        guard !rechecking, case .connected = conn, let source = client, !source.entry.isLocal, Store.pinEntry == nil else { return }
        let cur = source.entry
        if why != "net" && Date().timeIntervalSince(lastRecheck) < Self.recheckGap { return }
        rechecking = true
        lastRecheck = Date()
        Task { [weak self] in
            defer { self?.rechecking = false }
            guard let self, let best = await self.firstReachable(self.cloud), best.url != cur.url else { return }
            let tier = { (e: RosterEntry) in self.routeStats.tier(e.url, kind: e.kind ?? RosterEntry.kindOf(e.url)) }  // 降档的不算「更低一档」
            guard RoutePick.shouldSwitch(curTier: tier(cur), curCost: self.routeStats.cost(cur.url),
                                         bestTier: tier(best), bestCost: self.routeStats.cost(best.url)) else { return }
            while await Shell.busy() {
                guard !Task.isCancelled, self.client === source, source.isOpen else { return }
                try? await Task.sleep(nanoseconds: 1_000_000_000)
            }
            // 查询页面会让出主线程。同一地址可能已重连，必须在最后一次查询后核对对象。
            let busy = await Shell.busy()
            guard Self.canSwitchRoute(from: source, current: self.client, conn: self.conn, busy: busy) else { return }
            NSLog("选路（\(why)）：入口 \(cur.url) 换到 \(best.url)")
            self.switchTarget = best.url
            source.close()  // 选路循环直接连 switchTarget
        }
    }

    /// 连一次，直到断开，返回断开原因和实际入口。每 10 秒检查是否需要在本地接替与远端之间切换。
    /// 入口赛跑（happy eyeballs）：alt 非 nil 时，首选 e 在 ConnTimings.raceDelay（1.5 s）内没 hello_ok 就并发起 alt，首选先失败则立刻起；先 hello_ok 的为准，另一条关掉。
    private func connectOnce(_ first: RosterEntry, hello: HelloAuth, secretFallback: String? = nil,
                            alt: RosterEntry? = nil) async -> (why: DisconnectReason, entry: RosterEntry) {
        connectAttemptId += 1
        let attemptId = connectAttemptId
        let authGeneration = credentialGeneration
        return await withCheckedContinuation { (c: CheckedContinuation<(why: DisconnectReason, entry: RosterEntry), Never>) in
            let pub = first.core_id == Store.customID ? (Store.customEntry?.core_pub).flatMap { $0.isEmpty ? nil : $0 } ?? corePub : corePub  // 自选入口带了中继给的公钥就钉它
            var done = false
            var watcher: Task<Void, Never>?
            var live: [CoreClient] = []          // 还没定胜负的连接
            var winner: CoreClient?
            var altLeft = alt
            var raceTask: Task<Void, Never>?
            var wrongSeen = false                // 赛跑里有入口连到了不是设备加入的那台 Familiar：别的入口都没成功时按它算，停在选择页
            attemptAborted = false
            racers = []
            @MainActor func finish(_ why: DisconnectReason, _ entry: RosterEntry) {
                guard !done else { return }
                done = true; raceTask?.cancel(); racers = []
                c.resume(returning: (why, entry))
            }
            @MainActor func start(_ e: RosterEntry) {
                let cl = CoreClient(entry: e, hello: hello, pin: NoiseXX.pin(fromB64url: pub), fallbackSecret: secretFallback, transport: transportBridge)  // 有 Core 公钥就走 Noise
                live.append(cl); racers = live
                cl.onReady = { [weak self, weak cl] coreID in
                    guard let self, let cl else { return }
                    guard self.connectAttemptId == attemptId, !self.firstRun, !done, !self.attemptAborted else { cl.close(); return }
                    if cl.auth != nil, self.credentialGeneration != authGeneration { cl.close(); return }
                    // 赛跑：已经有赢家（这条来晚了）就关掉；否则它是赢家，其余在途的关掉（它们的 onClose 因 winner !== 自己被忽略）
                    if winner != nil { cl.close(); return }
                    winner = cl; raceTask?.cancel()
                    for o in live where o !== cl { o.close() }
                    live = [cl]; racers = []
                    self.client = cl
                    if e.url != first.url { NSLog("入口赛跑：\(e.url) 先于首选 \(first.url) 握手成功") }
                    let t = Date().timeIntervalSince1970 * 1000
                    self.offlineMs = self.offlineSince.map { t - $0 } ?? 0
                    self.helloSeq = cl.helloSeq
                    self.offlineSince = nil
                    self.failures = 0; self.versionHold = false
                    self.readyThisConnect = true
                    if !e.isLocal { self.routeStats.handshakeOk(e.url) }
                    if let p = self.pendingDrop, RouteStats.dropCounts(bye: false, before: p.startedAt, after: cl.startedAt) {
                        self.routeStats.fail(p.url)
                        NSLog("入口 \(p.url) 记一次失败（失败率 \(Int((self.routeStats.failRate(p.url) ?? 0) * 100))%）")
                    }
                    self.pendingDrop = nil
                    self.everConnected = true
                    self.restartAnnounced = false
                    self.upgradingSince = nil
                    Store.firstOpenPending = false
                    self.activeURL = e.url
                    if !e.isLocal { ShellBinding.update { $0.lastGood = e.url } }
                    // 契约 2：这条连接是用刷新令牌 / 设备凭据握进来的 —— hello_ok.auth 当场带回新会话：
                    // 收下并落盘（apply 会换掉内存令牌、写凭据文件、起下一次刷新的定时器），连接照旧用这一条，不断线
                    if let a = cl.auth, let r = try? CoreHTTP.parseAuth(a) {
                        let prev = self.loginBase
                        self.loginBase = e.url
                        if self.apply(r, from: e.url) {
                            NSLog("Noise 握手换到新令牌（%@），这条连接继续用", e.url)
                        } else {
                            self.loginBase = prev  // 不是绑定的那台：apply 已置 wrongCore，下面按断开处理
                            cl.close()
                            return
                        }
                    }
                    // 只有胜出并提交为当前连接的 winner 才发布握手快照（输掉竞速 / 旧代际 / apply 失败都不写 lastHello）
                    let helloRole = cl.helloFrame?["role"] as? String
                    self.transportRole.connected(role: helloRole, via: e, at: t)
                    if let f = cl.helloFrame { self.forwardTransportHello(f) }
                    self.conn = .connected(coreID)
                    if helloRole == nil {
                        Task { [weak self, weak cl] in
                            guard let cl, let status = try? await cl.request("core.status", [:]),
                                  let role = status["role"] as? String,
                                  let self, self.connectAttemptId == attemptId, self.client === cl,
                                  cl.isOpen, case .connected = self.conn else { return }
                            self.transportRole.connected(role: role, via: e, at: t)
                            self.transportBridge?.pushState(self.transportStateSnapshot())
                        }
                    }
                    self.backfillApprovals(cl)
                    IngestHub.shared.attach(cl)  // C0 数据摄取：推到这条连接
                    // 站外通知设置（push.settings，所有设备共用）：本机自己发起的通知（权限、确认）按它开关；旧 Core 没有这个方法时不改
                    Task { if let r = try? await cl.request("push.settings", [:]) { PushGate.save(r) } }
                    TrayModel.shared.request = { [weak cl] m, p in  // 托盘「正在进行」、显示菜单的旁聊顺序（MenuBar.swift）
                        guard let cl else { throw CoreError.bad("closed") }
                        return try await cl.request(m, p)
                    }
                    TrayModel.shared.refreshSoon()
                    self.probeVersionHint()  // 连上就探一次：远端是不是比本机核旧（只读，提示见 Views.swift / MenuBar.swift）
                    watcher = Task { [weak self] in
                        while !Task.isCancelled {
                            try? await Task.sleep(nanoseconds: 10_000_000_000)
                            guard let self, !Task.isCancelled else { return }
                            if e.isLocal {
                                let role = await CoreHTTP.health(e.url, timeout: 1)?.role
                                if role == "hybrid", await self.shouldUseLocalHybrid() { continue }
                                let candidates = e.recoveryTargets(role: role, roster: self.cloud)
                                guard !candidates.isEmpty, let target = await self.firstReachable(candidates) else { continue }
                                let busy = await Shell.busy()
                                guard Self.canSwitchRoute(from: cl, current: self.client, conn: self.conn, busy: busy) else { continue }
                                self.switchTarget = target.url
                                cl.close(reason: role == "local" ? .cloudRecovered : .localStandby)
                                return
                            } else if await self.shouldUseLocalHybrid() {
                                let busy = await Shell.busy()
                                guard Self.canSwitchRoute(from: cl, current: self.client, conn: self.conn, busy: busy) else { continue }
                                cl.close(reason: .localHybridReady)
                                return
                            }
                        }
                    }
                }
                cl.onTopology = { [weak self, weak cl] topology in
                    guard let self, let cl, self.connectAttemptId == attemptId, !self.firstRun, self.client === cl else { return }
                    self.adoptTopology(topology)
                }
                cl.onBye = { [weak self] in
                    guard let self, self.connectAttemptId == attemptId else { return }
                    self.routeStats.holdForRestart()
                }
                if !e.isLocal {
                    cl.onPong = { [weak self] rtt in
                        guard let self, self.connectAttemptId == attemptId else { return }
                        if let rtt { self.routeStats.echo(e.url, rtt: rtt) } else { self.routeStats.ok(e.url) }
                    }
                }
                cl.onEvent = { [weak self, weak cl] name, frame in
                    guard let self, let cl, self.connectAttemptId == attemptId, self.client === cl else { return }
                    self.handleEvent(name, frame)
                    self.transportBridge?.pushEvent(frame)
                }
                cl.onFrame = { [weak self, weak cl] frame in
                    guard let self, let cl, self.connectAttemptId == attemptId, self.client === cl else { return }
                    self.transportBridge?.pushTemporaryFrame(frame)
                }
                cl.onClose = { [weak self, weak cl] why in
                    guard !done else { return }  // 本次竞速已收束：旧代际 / 迟到回调不得再改状态或握手快照
                    if let self, self.connectAttemptId != attemptId {
                        done = true; raceTask?.cancel()
                        c.resume(returning: (why, e))
                        return
                    }
                    if let w = winner, w !== cl { return }  // 输掉赛跑被关的：和这次连接无关
                    if let self, let cl, self.client === cl { self.transportBridge?.clearHello() }
                    if why == .wrongCore { wrongSeen = true }
                    if winner == nil, let self, let cl {
                        // 没等到 hello_ok：这条入口握手没成。赛跑里还有别的在途 / 没起的入口就记一次失败后等它们（首选失败得早，下一条立刻起）；切网掐的不算
                        live.removeAll { $0 === cl }; racers = live
                        NSLog("握手没成 \(e.url)：\(why.text)")
                        if self.attemptAborted { for o in live { o.close() }; live = []; racers = [] }
                        else if !live.isEmpty || altLeft != nil {
                            if !e.isLocal, why.isEntryFault, !cl.sawBye { self.routeStats.handshakeFail(e.url) }
                            if live.isEmpty, let a = altLeft { altLeft = nil; raceTask?.cancel(); start(a) }
                            return
                        }
                    }
                    if let self, self.offlineSince == nil { self.offlineSince = Date().timeIntervalSince1970 * 1000 }
                    if let self, self.restartAnnounced { self.restartAnnounced = false; self.upgradingSince = Date() }
                    watcher?.cancel()
                    if let cl { IngestHub.shared.detach(cl) }
                    TrayModel.shared.disconnected()
                    self?.versionHint = nil  // 提示说的是「你现在连的是 <host>」：断了就不再成立，重连上再探
                    finish(wrongSeen && winner == nil ? .wrongCore : why, e)
                }
                client = cl
                cl.connect()
            }
            start(first)
            if altLeft != nil {
                raceTask = Task { @MainActor in
                    try? await Task.sleep(nanoseconds: UInt64(ConnTimings.raceDelay * 1_000_000_000))
                    guard !Task.isCancelled, winner == nil, !done, let a = altLeft else { return }
                    altLeft = nil
                    NSLog("并发起下一条入口 \(a.url)（首选 \(first.url) 还没握手成功）")
                    start(a)
                }
            }
        }
    }

    // MARK: 版本提示：连着的远端 Core 比本机核旧

    /// 远端 Core 版本更旧、本机核已就绪时的提示（Views.swift 底部提示条 / MenuBar.swift 菜单项显示）
    @Published private(set) var versionHint: ShellVersionHint?
    /// 本次运行不再提示（点了「稍后」，或已经切到本机）：不落盘，下次启动照旧探一次
    private var versionHintMuted = false
    private var hintProbe: Task<Void, Never>?

    /// 只认本渠道管理的回环端口，历史 local_url 不能把本机操作改投到另一台 Core。
    static var localCoreBases: [String] { [Store.localURL] }

    /// 本机核的 health：只认答话的就是本机核（SoloIdentity.nodeID，同「在这台 Mac 上运行」的核对）且 serving。
    /// 端口上答话的是别的 Familiar（开发时另起的核）就不算——那台不是「本机 Familiar Core」
    private static func localCoreHealth(_ bases: [String]) async -> (base: String, health: ShellProbe.Health)? {
        for b in bases {
            guard let h = await ShellProbe.health(b, timeout: 1.5) else { continue }
            if h.core.coreID == SoloIdentity.nodeID, h.core.serving { return (b, h) }
        }
        return nil
    }

    /// 远端 Core 的版本：先读 /v1/health 的 core_version.version；中继地址不托管 HTTP（探不到），
    /// 就沿已经连上的那条连接问 core.status——status_rpc 里的 core_version 和 health 是同一个来源
    private static func remoteCoreVersion(base: String, client: CoreClient) async -> String? {
        if let h = await ShellProbe.health(base), !h.version.isEmpty { return h.version }
        let r = try? await client.request("core.status", [:])
        return ((r?["core_version"] as? [String: Any])?["version"] as? String).flatMap { $0.isEmpty ? nil : $0 }
    }

    /// 连上之后探一次（onReady）：远端版本 + 本机核版本、健康。只读——探完只发布一条提示，不切、不改入口
    private func probeVersionHint() {
        guard !versionHintMuted, !firstRun, case .connected = conn, let remote = activeURL, let cl = client else {
            versionHint = nil
            return
        }
        hintProbe?.cancel()
        hintProbe = Task { [weak self] in
            let remoteVersion = await Self.remoteCoreVersion(base: remote, client: cl)
            let local = await Self.localCoreHealth(Self.localCoreBases)
            guard let self, !Task.isCancelled, !self.versionHintMuted else { return }
            guard var hint = ShellVersionHint.decide(remoteVersion: remoteVersion, localVersion: local?.health.version,
                                                    localHealthy: local != nil, host: URL(string: remote)?.host ?? remote) else {
                self.versionHint = nil
                return
            }
            hint.localBase = local?.base ?? ""
            hint.localHostID = local?.health.core.hostID ?? ""
            self.versionHint = hint
            NSLog("远端 %@ 的 Core %@ 比本机核 %@ 旧（本机核在 %@），提示切到本机", hint.host, hint.remoteVersion, hint.localVersion, hint.localBase)
        }
    }

    /// 提示上「稍后」：本次运行不再提示（不落盘）
    func dismissVersionHint() {
        versionHintMuted = true
        hintProbe?.cancel()
        hintProbe = nil
        versionHint = nil
    }

    /// 提示上「切到本机」也要完成试连。现有会话和页面一直可用，直至本机绑定写盘。
    func switchToLocalCore() {
        guard let hint = versionHint, !hint.localBase.isEmpty, installingLocal == nil, !showsFirstOpen else { return }
        installingLocal = Task { @MainActor in
            defer { self.installingLocal = nil }
            do {
                try await self.adoptSoloCore(url: hint.localBase, host: hint.localHostID)
                self.dismissVersionHint()
                Shell.open()
                NotificationCenter.default.post(name: Self.reloadWebNote, object: nil)
                return hint.localBase
            } catch {
                if !Task.isCancelled {
                    let alert = NSAlert()
                    alert.messageText = L("未能切到本机，已保留原连接")
                    alert.informativeText = InstallFailureText.message(for: error)
                    _ = await AppLock.shared.present(alert)
                }
                throw error
            }
        }
    }

    // MARK: 事件

    /// 断线是什么时候开始的、这次连上是什么时候、断了多久（毫秒）：离线超过 10 分钟重连补推来的事件只弹卡在你身上的（PushGate.replaySkips）
    /// helloSeq：连上那一刻 Core 的最大 seq（hello_ok.seq）；补推按 seq 判，不拿 Core 钟比本机钟（r2 S20-F1）
    private var offlineSince: Double?
    private var helloSeq = 0
    private var offlineMs: Double = 0

    /// 真弹出来了才告诉 Core 记一笔（push.shown）：没弹的不占后面的间隔和去重。旧 Core 没有 key、没有这个方法，忽略
    private func reportShown(_ p: [String: Any], event: String) {
        guard let key = PushGate.key(p), case .on(let cls, let alert) = PushGate.stamp(p), let cl = client else { return }
        Task { _ = try? await cl.request("push.shown", ["key": key, "cls": cls, "alert": alert, "event": event, "session_id": p["session_id"] as? String ?? ""]) }
    }

    private func handleEvent(_ name: String, _ f: [String: Any]) {
        // 聊天、Feed 等由 web 层自己那条连接处理；原生层只管系统通知（specs/macos-native.md §4.6）。Dock 不显示未读数。
        let p = f["payload"] as? [String: Any] ?? [:]
        IngestHub.shared.noteEvent(name, p)  // 有进行中的回合时摄取回填让路
        let ts = (f["ts_ms"] as? NSNumber)?.doubleValue ?? 0
        let seq = (f["seq"] as? NSNumber)?.intValue ?? 0  // 判补推按 seq（PushGate.replaySkips），ts 只用来判新鲜度
        let fresh = CoreClock.fresh(ts)  // 重连补推的旧事件不弹；不带 ts_ms 的当旧事件（三端统一 10 分钟，settings-notify-appearance §3.8）；按 Core 钟比（G-C8-07）
        let n = Notifier.shared
        if ["agent.status", "tasks.updated", "sessions.updated"].contains(name) { TrayModel.shared.refreshSoon() }
        switch name {
        case "core.restarting":
            restartAnnounced = (p["phase"] as? String) != "cancelled"
        case "bot_message":
            let sid = p["session_id"] as? String ?? "", mid = p["message_id"] as? String ?? "\(f["seq"] ?? UUID().uuidString)"
            let src = p["source"] as? String
            // 推不推由 Core 的 push 戳定（docs/design/push.md）：null 只在站内；有值时只有 Familiar 在前台才不弹（你要的提醒只在正看着那个会话时不弹）。
            // 没有 push 键是旧 Core：照旧规则——正看着这个会话、或 route=in_app（用户在 App 里活跃）不弹
            var alert = true
            var level: String?
            switch PushGate.stamp(p) {
            case .off: return
            case .legacy: guard (p["route"] as? String) != "in_app", !Shell.viewing(session: sid) else { return }
            case .on(let cls, let a):
                guard PushGate.showNow(cls: cls, foreground: Shell.foreground, viewing: Shell.viewing(session: sid)),
                      !PushGate.replaySkips(seq: seq, helloSeq: helloSeq, offlineMs: offlineMs, cls: cls) else { return }
                alert = a
                level = cls
            }
            guard fresh, Store.notifyAllowed(nil), n.firstTime("m:\(mid)") else { return }
            var route = "#/chat"
            if !sid.isEmpty {
                var q = URLComponents(); q.queryItems = [URLQueryItem(name: "s", value: sid), URLQueryItem(name: "m", value: mid)]
                route += "?" + (q.percentEncodedQuery ?? "")
            }
            // 文字同 Android：Core 给的 notify_title / notify_body 成品，原样显示；
            // 打扰程度按 Core 给的类（PushGate.loud）：卡在你身上的、你要的弹横幅加声音，其余按来源（聊天回复只进通知中心）
            let kind = NotifyText.kind(source: src, notifyKind: p["notify_kind"] as? String)
            let category = kind == .reminder ? L("提醒") : kind == .task ? L("定时任务") : ""
            let assistant = (p["title"] as? String).flatMap { $0.trimmingCharacters(in: .whitespaces).isEmpty ? nil : $0 } ?? "mili"
            Task { [weak self] in
                let conv = await self?.conversationTitle(sid: sid, assistant: assistant) ?? assistant
                let t = NotifyText.note(kind: kind, category: category, conversation: conv, notifyTitle: p["notify_title"] as? String,
                                        notifyBody: p["notify_body"] as? String, label: (p["label"] as? [String: Any])?["text"] as? String)
                n.post(id: "msg:\(mid)", thread: sid.isEmpty ? "messages" : sid, title: t.title, subtitle: t.subtitle, body: t.body,
                       route: route, quiet: !alert || !PushGate.loud(cls: level, kind: kind))
            }
            reportShown(p, event: name)
        case "sessions.updated":
            // 别的设备读过了（chat.mark_seen）或会话删了、归档了：撤掉这个会话已投递的消息通知（同 Android App.kt sessions.updated）
            if let c = p["change"] as? String, c == "seen" || c == "deleted" || c == "archived" { n.clearSession(p["session_id"] as? String ?? "") }
        case "approval.requested":
            // 离线超过 10 分钟重连补推来的旧审批可能早就批过了：以连上时 approvals.list 补弹的为准
            if fresh, !(offlineMs > PushGate.longOfflineMs && seq > 0 && seq <= helloSeq) { showApproval(p) }
        case "approval.decided", "approval.deleted":
            if let aid = p["approval_id"] as? String { n.remove("apr:\(aid)") }
        case "push.settings.updated":
            PushGate.save(p)
        case "security.notice":
            // 登录安全通知（新设备加入、其他设备被退出）：文案由 Core 写好、不经模型；做这件事的就是这台 Mac 时不弹；
            // 在前台也弹，不受「推到系统通知的事」档位限制；点开落在设置 › 设备
            guard fresh, PushGate.stamp(p) != .off, Store.notifyAllowed(nil), let eid = (p["event_id"] as? NSNumber)?.intValue,
                  (p["actor_node_id"] as? String) != Store.nodeID,
                  !PushGate.replaySkips(seq: seq, helloSeq: helloSeq, offlineMs: offlineMs, cls: "security") else { return }
            let title = p["notify_title"] as? String ?? "", text = p["notify_body"] as? String ?? ""
            guard !title.isEmpty || !text.isEmpty, n.firstTime("sec:\(eid)") else { return }
            n.post(id: "sec:\(eid)", thread: "security", title: title.isEmpty ? L("登录动态") : title, body: text, route: "#/settings?p=devices")
            reportShown(p, event: name)
        default: break
        }
    }

    /// 审批通知（§4.6）：照 Core 的 push 戳（Familiar 在前台不弹，审批卡就在页面里）；旧 Core 前台也弹（PU-37）。
    /// 自动放行的审计事件、已决定的、本次运行弹过的不再弹。backfill：连上时补弹还在等的（列表里没有戳），看本机存的设置里「等你处理的事」开没开
    private func showApproval(_ p: [String: Any], backfill: Bool = false) {
        var alert = true
        if backfill { guard PushGate.pushes("blocked") else { return } } else {
            switch PushGate.stamp(p) {
            case .off: return
            case .legacy: break
            case .on(let cls, let a):
                guard PushGate.showNow(cls: cls, foreground: Shell.foreground, viewing: false) else { return }
                alert = a
            }
        }
        guard let aid = p["approval_id"] as? String, p["auto"] as? Bool != true,
              (p["status"] as? String ?? "pending") == "pending", Store.notifyAllowed(nil),
              Notifier.shared.firstTime("a:\(aid)") else { return }
        // 通知的标题和正文是 Core 按界面语言拼好的（approval.requested.notify.title / body），端上只显示
        guard let note = p["notify"] as? [String: Any], let title = note["title"] as? String, !title.isEmpty else { return }
        Notifier.shared.post(id: "apr:\(aid)", thread: "approvals", title: title,
                             body: note["body"] as? String ?? "", route: Self.approvalRoute(p["session_id"] as? String, aid), quiet: !alert)
        if !backfill { reportShown(p, event: "approval.requested") }
    }

    /// 每次连上：先按 Core 的待批列表撤掉已经不在等的审批通知（前台也撤）；主窗口不在前台时再补弹仍在等的（同 Android backfillApprovals）。
    /// 请求失败什么都不动（不能把失败当成空列表撤掉真待批的）；在前台时页面里的审批卡就看得到，不一次弹一串
    private func backfillApprovals(_ cl: CoreClient) {
        Task { [weak self] in
            guard let r = try? await cl.request("approvals.list", [:]), let list = r["approvals"] as? [[String: Any]] else { return }
            let pending = Set(list.filter { ($0["status"] as? String ?? "pending") == "pending" }.compactMap { $0["approval_id"] as? String })
            Notifier.shared.removeApprovals(except: pending)
            guard !Shell.foreground else { return }
            for a in list { self?.showApproval(a, backfill: true) }
        }
    }

    /// 通知标题里的会话名（MN3）：旁聊用旁聊标题，主聊天用助理名字（同 Android 主聊天通知）。定时任务结果发回的是建任务的那个会话
    /// （Core tasks.delivery_session，隐藏的运行会话不会出现在这里），所以不会露任务名（F02）
    private func conversationTitle(sid: String, assistant: String) async -> String {
        guard !sid.isEmpty, sid != "main", let r = try? await client?.request("sessions.get", ["session_id": sid]),
              r["is_primary"] as? Bool != true else { return assistant }
        return (r["title"] as? String).flatMap { $0.trimmingCharacters(in: .whitespaces).isEmpty ? nil : $0 } ?? assistant
    }

    /// 点审批通知落到审批所在会话、滚到那张卡（proactive-ui PU-28）：#/chat?s=<会话>&a=<审批>
    static func approvalRoute(_ sid: String?, _ aid: String) -> String {
        var q = URLComponents(); q.queryItems = (sid.map { $0.isEmpty ? [] : [URLQueryItem(name: "s", value: $0)] } ?? []) + [URLQueryItem(name: "a", value: aid)]
        return "#/chat?" + (q.percentEncodedQuery ?? "")
    }
}
