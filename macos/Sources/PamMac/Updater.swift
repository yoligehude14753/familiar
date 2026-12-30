// OTA：启动、回前台、连上 Core（含发版重启 Core 后的重连，auto）、每 30 分钟查 Core 的 GET /v1/app/manifest?platform=macos&channel=zh|en；build 比本包 CFBundleVersion 大就后台静默下载 zip、校验 sha256、
// ditto 解压，并核对新包与本包同一个 bundle id、同一个签名 designated requirement（codesign -dr -；本包是 ad-hoc 时改核 Developer ID 团队）后才进入 ready（侧边栏小标记这时才出现）。
// manifest 没写 sha256 当作没有可用更新。
// 清单里的 url / mirror 可以是相对当前 Core 的路径，也可以是绝对地址（R2 内容寻址直链 https://dl.familiar.yoliyoli.uk/v1/app/i/<sha16>/…、
// 国内下载口的 http://<IP>:<端口>/…）：绝对地址直接下、不带本机 Core 的令牌，下载后照 sha256 强校验（BUG-28）。
// 点小标记 = install()：先看装不装得进去（从下载位置直接打开、所在文件夹写不进时当场说原因，不退出）；
// 能装就起一个小 shell 脚本（swapScript：等本进程退出，新包整份放进当前 .app 同目录后才删旧包；不成就放回旧包、下次启动说原因）→ 退出。
// 没装上的都撤掉就绪标记，这次运行里不再自动重下这一版。
// bundle id 与 DR 不变，屏幕录制 / 自动化 / 日历 / 辅助功能等 TCC 授权沿用。
// 就绪后主动弹 NSAlert「有新版本 x」+ 更新说明（manifest notes 按「；」拆条）+「立即更新」「稍后」：立即更新 = install()；
// 稍后 = 至少 30 分钟不再弹，之后离开过再回前台时再问；更新的一版下好照问；侧边栏小标记保留。
// 你不在时（Familiar 不在前台、5 分钟没碰键盘鼠标、下好满 1 小时）先再查一次清单、还是这一版才自动装（UpdatePolicy）；
// 装不进去或你一直在用别的程序时发一条系统通知「新版本准备好了」，点了就装（每个版本一条，跟「推到系统通知的事」里等你处理的那类）。
// 已下好的一版在更新的一版下好、核过之前一直保留、照样能装（docs/design/ota-sync.md）。
// 只是 web 内容更新时不走这里：页面自己比较 /v1/health 的 web_build 并刷新（web/src/lib/client.ts）。
import AppKit
import Combine
import CryptoKit
import Foundation

@MainActor
final class Updater: ObservableObject {
    /// 外部依赖注入（默认接真运行态；单测可传入隔离环境，不碰网络与全局单例）
    @MainActor
    struct Env {
        var isAppBundle: @MainActor () -> Bool = { Bundle.main.bundleURL.pathExtension == "app" }
        var currentBuild: @MainActor () -> Int = { Int(Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? "") ?? 0 }
        var channel: @MainActor () -> String = { AppVariant.current.otaChannel }
        var uptime: @MainActor () -> TimeInterval = { ProcessInfo.processInfo.systemUptime }
        var now: @MainActor () -> Date = Date.init
        var isActive: @MainActor () -> Bool = { NSApp?.isActive ?? false }
        var idleSeconds: @MainActor () -> TimeInterval = {
            CGEventSource.secondsSinceLastEventType(.combinedSessionState, eventType: CGEventType(rawValue: ~0)!)
        }
        var installBlocked: @MainActor () -> Bool = {
            let bundle = Bundle.main.bundleURL
            return Updater.installBlock(appPath: bundle.path, folderWritable: FileManager.default.isWritableFile(atPath: bundle.deletingLastPathComponent().path)) != nil
        }
        var firstRun: @MainActor () -> Bool = { AppState.shared.firstRun }
        var accessToken: @MainActor () -> String? = { AppState.shared.accessToken }
        var conn: @MainActor () -> AppState.Conn = { AppState.shared.conn }
        var activeURL: @MainActor () -> String? = { AppState.shared.activeURL }
        var boundLocal: @MainActor () -> Bool = { Store.boundLocal }
        var localURL: @MainActor () -> String = { Store.localURL }
        var lastGood: @MainActor () -> String? = { ShellBinding.current.lastGood }
        var roster: @MainActor () -> [RosterEntry] = { Store.roster }
        var bootstrap: @MainActor () -> [String] = { Store.bootstrap }
        var publicOnly: @MainActor () -> Bool = { Store.publicOnly }
        var pinEntry: @MainActor () -> String? = { Store.pinEntry }
        var defaultCoreURL: @MainActor () -> String = { Store.defaultCoreURL }
        var fetch: (URLRequest) async -> (Data, Int)? = { req in
            guard let (d, r) = try? await URLSession.shared.data(for: req),
                  let code = (r as? HTTPURLResponse)?.statusCode else { return nil }
            return (d, code)
        }
        var stage: (_ src: String, _ sha256: String, _ token: String?, _ build: Int) async throws -> URL = { src, sha256, token, build in
            try await Updater.stage(src, sha256: sha256, token: token, build: build)
        }
        var onPrompt: (@MainActor (Release) async -> Void)? = nil
    }

    static let shared = Updater()
    private let env: Env
    private let wireSystem: Bool
    private var bag = Set<AnyCancellable>()
    private var timers: [Timer] = []
    private convenience init() { self.init(env: Env(), wireSystem: true) }

    init(env: Env, wireSystem: Bool = false) {
        self.env = env
        self.wireSystem = wireSystem
        guard wireSystem else { return }
        // 连上 Core（含重连）查一次；离开前台记下来（「稍后」的再提醒、装不进去时发通知）
        AppState.shared.$conn.removeDuplicates().sink { [weak self] c in
            if case .connected = c { Task { @MainActor in await self?.check(auto: true) } }
        }.store(in: &bag)
        NotificationCenter.default.publisher(for: NSApplication.didResignActiveNotification).sink { [weak self] _ in
            self?.leftSinceSnooze = true; self?.settle()
        }.store(in: &bag)
        timers = [
            Timer.scheduledTimer(withTimeInterval: UpdatePolicy.checkEvery, repeats: true) { _ in Task { @MainActor in await Updater.shared.check(auto: true) } },
            Timer.scheduledTimer(withTimeInterval: 5 * 60, repeats: true) { _ in Task { @MainActor in Updater.shared.settle() } },
        ]
    }
    /// mirror：另一个下载口上同一个包（国内下载口 ops/public_cn_dl.sh，或 R2 直链），先从它下、不带令牌，不通或校验不过再从 url 下
    struct Release: Decodable, Equatable { let version: String; let build: Int; let url: String; let sha256: String; var notes: String? = nil; var mirror: String? = nil }

    /// 清单里的绝对下载地址（BUG-28）：R2 内容寻址直链 `https://dl.familiar.yoliyoli.uk/v1/app/i/<sha16>/…zip`、
    /// 自装 Core 转来的公开站点包、国内下载口 `http://<IP>:<端口>/…`——凡是带主机名的 http(s) 地址都能直接下。
    /// 不再按旧 ECS 镜像的 `/v1/app/i/<sha16>/<文件>.zip` 形态写死匹配：换了域名、换了文件名照样能装，
    /// 真正的把关是清单里的 sha256（stage 里强校验，对不上就退回来路重下）。
    /// E7：**公网明文 http 一律不认**（`UpdatePolicy.transportAllowed`）——只允许 https，或回环 / 局域网 / tailscale 的 http。
    /// 认不出来返回 nil，调用方就会退到「当这一版不可用」（不下载、不弹错），绝不装一个能被中间人换掉的包。
    nonisolated static func directURL(_ raw: String?) -> String? {
        guard let raw, !raw.isEmpty, let u = URL(string: raw), let sc = u.scheme?.lowercased(),
              sc == "https" || sc == "http", u.host?.isEmpty == false else { return nil }
        guard UpdatePolicy.transportAllowed(raw) else { return nil }
        return raw
    }

    /// manifest 的 notes（发版脚本用「；」拼的提交标题）拆成条目；兜底的 "update" 不算说明
    static func noteItems(_ notes: String?) -> [String] {
        (notes ?? "").split(whereSeparator: { $0 == "；" || $0 == ";" }).map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty && $0 != "update" }
    }
    private var asking = 0        // 正弹着的 build
    private var snoozed: (build: Int, at: Date)?  // 点了「稍后」的那一版和时间
    private var leftSinceSnooze = false
    private var readySince: Date?  // 这一版什么时候下好的（自动装要等够 UpdatePolicy.autoInstallAfter）
    private var lastAuto: TimeInterval = -.infinity
    private var lastAutoCoreID: String?
    private var autoInstalling = false
    private static let notifiedKey = "ota_notified_build"  // 发过「新版本准备好了」的 build，重启 App 也不重发

    /// 已下载、校验、解压好的新版；非 nil 时侧边栏显示“新版本已就绪”，一直到装上新版。
    @Published private(set) var ready: Release?
    /// 设置 → 关于的“检查更新”状态（settings-structure §6.3）；自动检查和手动检查共用这一个。
    /// installFailed：下好的新版没装上，原因 translocated / not_writable / swap_failed（web lib/bridge.ts UpdateStatus 同一套）
    /// noService：这个安装压根没有更新服务（自编译 / open 档、或更新检查被关了），原因码 no_channel / dev_build / disabled。
    ///   它不是检查失败：关于页照它说「不提供自动更新」，不给重试（settings-structure §6.3）。
    enum Status: Equatable { case idle, checking, latest, downloading(String), ready(String), failed, installFailed(String), noService(String) }
    @Published private(set) var status: Status = .idle
    /// 给 web 的 {state, version, reason}
    var statusDict: [String: Any] {
        switch status {
        case .idle: return ["state": "idle"]
        case .checking: return ["state": "checking"]
        case .latest: return ["state": "latest"]
        case .failed: return ["state": "failed"]
        case .downloading(let v): return ["state": "downloading", "version": v]
        case .ready(let v): return ["state": "ready", "version": v]
        case .installFailed(let r): return ["state": "install_failed", "reason": r]
        case .noService(let r): return ["state": "off", "reason": r]
        }
    }
    /// 装不上的那一版和原因（只记这次运行）：自动检查不再重下它，用户点「检查更新」才再来
    private var failed: (build: Int, reason: String)?
    /// 替换脚本失败时写的记录（"<build>"），下次启动 check() 读到就说原因；放在 work 外面，清预下载时不会被删
    nonisolated private static let swapResult = FileManager.default.temporaryDirectory.appendingPathComponent("pam-ota-swap-failed" + AppVariant.current.tmpSuffix)

    /// 装之前就能看出装不进去的情况：从下载位置 / 磁盘映像直接打开（App Translocation，只读）、所在文件夹没有写入权限
    nonisolated static func installBlock(appPath: String, folderWritable: Bool) -> String? {
        if appPath.contains("/AppTranslocation/") { return "translocated" }
        return folderWritable ? nil : "not_writable"
    }
    private static func short(_ v: String) -> String { String(v.split(separator: "+").first ?? Substring(v)) }
    /// 撤掉手上下好的包（清单撤回、或已是新版）：解压的 .app 和 work 临时目录一起删
    private func dropReady() {
        if ready != nil || staged != nil {
            if wireSystem { try? FileManager.default.removeItem(at: Self.work) }
            if let s = staged, s.path.hasPrefix(Self.work.path + "/") { try? FileManager.default.removeItem(at: s) }
        }
        ready = nil; staged = nil; readySince = nil
    }
    private var staged: URL?        // 解压出来的新 .app

    /// 中继入口是 `<relay>/h/<host_id>`：HTTP（manifest / 相对下载）只能打中继根，带 `/h/<host_id>` 会 404
    nonisolated static func relayRoot(_ raw: String) -> String {
        var s = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        while s.hasSuffix("/") { s.removeLast() }
        if let r = s.range(of: #"/h/[a-z2-7]{16}$"#, options: .regularExpression) { s.removeSubrange(r) }
        return s
    }

    /// 有序去重的 manifest 候选列表（返回原始地址，不提前剥离 `/h/<id>`）：
    /// - `boundLocal == true` → `[localURL]`
    /// - `pinEntry` 非空 → `[pinEntry]`
    /// - `connected == true` 且 `activeURL` 非空 → `[activeURL]` 排第一，再追加去重的 `publicDirect` 兜底
    /// - `connected == false` → 过滤 `isLocal` 与纯中继（无 Noise 隧道时中继 HTTP 404），遵循 `publicOnly`，
    ///   按「公网直连优先 → `lastGood`（非中继/回环）→ 其余非本机名册条目（LAN/tailscale）」排序；全空时再回退 `defaultCoreURL`。
    nonisolated static func manifestBases(
        boundLocal: Bool,
        localURL: String,
        connected: Bool,
        activeURL: String?,
        lastGood: String?,
        roster: [RosterEntry],
        publicOnly: Bool,
        pinEntry: String?,
        defaultCoreURL: String
    ) -> [String] {
        func clean(_ raw: String?) -> String? {
            guard var s = raw?.trimmingCharacters(in: .whitespacesAndNewlines), !s.isEmpty else { return nil }
            while s.hasSuffix("/") { s.removeLast() }
            return s.isEmpty ? nil : s
        }
        let cleanedLocal = clean(localURL)
        if boundLocal { return cleanedLocal.map { [$0] } ?? [] }
        if let pin = clean(pinEntry) { return [pin] }

        var out: [String] = []
        var seen = Set<String>()
        func add(_ raw: String?) {
            guard let s = clean(raw), seen.insert(s).inserted else { return }
            out.append(s)
        }

        let sorted = roster.enumerated()
            .sorted { $0.element.priority != $1.element.priority ? $0.element.priority < $1.element.priority : $0.offset < $1.offset }
            .map(\.element)
        func isLocalEntry(_ e: RosterEntry) -> Bool {
            e.isLocal || e.kind == "local" || RosterEntry.isLoopback(e.url) || (cleanedLocal != nil && clean(e.url) == cleanedLocal)
        }
        func isRelayEntry(_ e: RosterEntry) -> Bool {
            RosterEntry.isRelay(e.url) || e.kind == "relay" || RosterEntry.kindOf(e.url) == "relay"
        }
        func isPublicDirect(_ e: RosterEntry) -> Bool {
            !isLocalEntry(e) && !isRelayEntry(e) && (e.kind ?? RosterEntry.kindOf(e.url)) == "public"
        }

        if connected, let active = clean(activeURL) {
            add(active)
            for e in sorted where isPublicDirect(e) { add(e.url) }
            return out
        }

        // 过滤本机/回环与中继，并遵循 publicOnly（含 Core 显式标注的 kind）
        let eligible = sorted.filter { e in
            guard !isLocalEntry(e), !isRelayEntry(e) else { return false }
            if publicOnly { return isPublicDirect(e) }
            return true
        }

        // 未连上：忽略过期 activeURL，仅在当前已过滤名册内排序：
        // 公网直连优先 → lastGood（仅提升仍在 eligible 中的条目，不向已删除历史地址发令牌）→ 其余非本机非中继条目
        for e in eligible where isPublicDirect(e) { add(e.url) }
        if let good = clean(lastGood), eligible.contains(where: { clean($0.url) == good }) {
            add(good)
        }
        for e in eligible { add(e.url) }

        // 仅当原始 roster 为空时才用 defaultCoreURL 兜底；roster 非空但全被 publicOnly 等过滤时绝不绕过
        if roster.isEmpty, out.isEmpty, let fallback = clean(defaultCoreURL),
           !RosterEntry.isRelay(fallback), RosterEntry.kindOf(fallback) != "relay",
           !RosterEntry.isLoopback(fallback), fallback != cleanedLocal, RosterEntry.kindOf(fallback) != "local",
           (!publicOnly || RosterEntry.kindOf(fallback) == "public") {
            add(fallback)
        }
        return out
    }

    /// 相对路径下载的入口解析：保留原始 `rawBase`（未剥离 `/h/<id>`）交给 `RosterEntry.httpBases` 识别中继并优先切到公网直连；
    /// 若无公网直连（纯中继），再剥离 `/h/<id>` 走 Noise 隧道根路径。
    nonisolated static func relativeDownloadBase(rawBase: String, known: [String]? = nil) -> String {
        let picked = RosterEntry.httpBases(rawBase, known: known).first ?? Self.relayRoot(rawBase)
        return Self.relayRoot(picked)
    }

    private var channel: String { env.channel() }
    private var current: Int { env.currentBuild() }
    private var isConnected: Bool {
        if case .connected = env.conn() { return true }
        return false
    }
    private var currentCoreID: String {
        if case .connected(let id) = env.conn() { return id }
        return ""
    }
    private func currentCandidates() -> [String] {
        Self.manifestBases(
            boundLocal: env.boundLocal(),
            localURL: env.localURL(),
            connected: isConnected,
            activeURL: env.activeURL(),
            lastGood: env.lastGood(),
            roster: env.roster(),
            publicOnly: env.publicOnly(),
            pinEntry: env.pinEntry(),
            defaultCoreURL: env.defaultCoreURL()
        )
    }
    nonisolated private static let work = FileManager.default.temporaryDirectory.appendingPathComponent("pam-ota" + AppVariant.current.tmpSuffix)

    /// 查一次清单：逐条探测候选入口（LAN/http 3s，https 8s），遇网络错/超时/非 200 且未取消时立即回退下一条。
    /// off = Core 说这个安装没有更新服务（不是失败，别让关于页说「检查失败」）
    private enum Fetched { case ok(Release), off(String), failed }
    private func fetchManifest(candidates: [String]) async -> (Fetched, String?) {
        let ch = channel
        let token = env.accessToken()
        for rawBase in candidates {
            guard !Task.isCancelled else { return (.failed, nil) }
            let httpBase = Self.relayRoot(rawBase)
            guard let u = URL(string: "\(httpBase)/v1/app/manifest?platform=macos&channel=\(ch)") else { continue }
            var req = URLRequest(url: u)
            req.cachePolicy = .reloadIgnoringLocalCacheData
            req.timeoutInterval = RouteStats.probeTimeout(httpBase)
            // 本机核要带 core.json 里的本机回环口令（B1 Mac / 跨路契约第 1 条）；公网 / 中继入口不带
            LocalAuth.apply(&req, base: httpBase)
            if let token { req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization") }  // 公网入口要访问令牌（局域网免登录时 Core 不看）
            guard let (d, code) = await env.fetch(req) else {
                if Task.isCancelled { return (.failed, nil) }
                continue
            }
            if let why = UpdatePolicy.noServiceReason(code: code, body: d) { return (.off(why), rawBase) }
            if code == 200, let rel = try? JSONDecoder().decode(Release.self, from: d) { return (.ok(rel), rawBase) }
            if Task.isCancelled { return (.failed, nil) }
        }
        return (.failed, nil)
    }

    private struct CheckFlight {
        let id: UUID
        let base: String
        let auto: Bool
        var downloading: Bool
        let task: Task<Void, Never>
    }
    private var flight: CheckFlight?
    private var settleTask: Task<Void, Never>?

    /// retry = 用户点的（帮助 › 检查更新、关于页）：没装上的那一版也重新来；
    /// auto = 连上 Core / 定时触发的：1 分钟内同一 coreID 只查一次，不显示「正在检查」，连不上不改状态
    func check(retry: Bool = false, auto: Bool = false) async {
        await performCheck(retry: retry, auto: auto, ignoreThrottle: false)
    }

    private func performCheck(retry: Bool, auto: Bool, ignoreThrottle: Bool) async {
        if auto && env.firstRun() { return }
        if retry { failed = nil }
        let coreID = currentCoreID
        if auto, !ignoreThrottle, let lastID = lastAutoCoreID, lastID == coreID,
           UpdatePolicy.autoThrottled(now: env.uptime(), last: lastAuto) {
            return
        }
        let candidates = currentCandidates()
        let primary = candidates.first ?? ""
        var effectiveAuto = auto
        if let running = flight {
            if running.downloading {
                // 下载中绝不取消；手动触发立即返回（不阻塞 checkByUser() 命中 .downloading）
                if !auto, let r = ready { await triggerPrompt(r) }
                return
            }
            if running.base != primary || (running.auto && !auto) {
                // 若正在跑的是手动检查（running.auto == false），新 flight 必须继承手动语义（effectiveAuto = false），
                // 避免 .checking 状态在顶替任务失败时被 auto 吞掉而永久卡死在「正在检查…」
                effectiveAuto = running.auto && auto
                running.task.cancel()
            } else {
                if !auto, let r = ready { await triggerPrompt(r) }
                await running.task.value
                await waitSupersedingFlights(after: running.id, auto: auto)
                return
            }
        }
        let id = UUID()
        let task = Task<Void, Never> { @MainActor [weak self] in
            await self?.runCheck(id: id, candidates: candidates, coreID: coreID, auto: effectiveAuto, ignoreThrottle: ignoreThrottle)
        }
        flight = CheckFlight(id: id, base: primary, auto: effectiveAuto, downloading: false, task: task)
        await task.value
        if flight?.id == id { flight = nil }
        await waitSupersedingFlights(after: id, auto: auto)
    }

    /// 若手动检查（!auto）等待的任务被更新路由的 flight 顶替，继续等待顶替 flight 收尾（非下载中），确保调用方拿到终态而非中间 .checking
    private func waitSupersedingFlights(after initialID: UUID, auto: Bool) async {
        var curID = initialID
        while !auto, let next = flight, next.id != curID, !next.downloading {
            curID = next.id
            await next.task.value
        }
    }

    private func triggerPrompt(_ rel: Release) async {
        if let hook = env.onPrompt {
            await hook(rel)
            return
        }
        guard wireSystem else { return }
        await prompt(rel)
    }

    private func runCheck(id: UUID, candidates: [String], coreID: String, auto: Bool, ignoreThrottle: Bool) async {
        defer { if flight?.id == id { flight = nil } }
        guard !Task.isCancelled else { return }
        // 裸二进制运行（swift run）时没有可替换的包：这不是「已是最新版本」，是这个安装没有更新服务（同 no_update_service，关于页说 off、不给重试）
        guard env.isAppBundle() else { status = .noService("dev_build"); return }
        if auto, !ignoreThrottle, let lastID = lastAutoCoreID, lastID == coreID,
           UpdatePolicy.autoThrottled(now: env.uptime(), last: lastAuto) {
            return
        }
        // 本机 build 读不到（noVersion）同样不升级：按「没有可用的更新服务」说，不冒充「已是最新版本」
        if UpdatePolicy.decide(manifest: nil, current: current, ready: nil).next == .noVersion { status = .noService("dev_build"); return }
        if wireSystem { takeSwapResult() }
        if ready == nil, failed == nil, !auto { status = .checking }
        let token = env.accessToken()
        let (fetched, matchedBase) = await fetchManifest(candidates: candidates)
        guard !Task.isCancelled else { return }
        let rel: Release
        let rawBase: String
        switch fetched {
        case .failed:
            // 连不上：已就绪的保持原状；手动检查时仍弹出已有就绪包提示（避免 checkByUser() 见 .ready 静默返回）
            if let r = ready {
                if !auto { await triggerPrompt(r) }
            } else if !auto {
                status = .failed
            }
            return
        case .off(let why):
            // 没有更新服务：这是确定答案（不是连不上），自动检查也照说，关于页才不会一直挂着「检查更新」等一次注定失败的检查
            lastAuto = env.uptime()
            lastAutoCoreID = coreID
            if let r = ready {
                if !auto { await triggerPrompt(r) }
            } else {
                status = .noService(why)
            }
            return
        case .ok(let r):
            guard let matchedBase else { return }
            lastAuto = env.uptime()
            lastAutoCoreID = coreID
            rel = r
            rawBase = matchedBase
        }
        // 清单没写 sha256 / 没有包地址 / 下载地址是公网明文 http：当作清单就是本机这一版（CONTRACT「必须校验」+ E7）。
        // 相对地址（"/v1/app/…"）跟着 manifest 自己的入口走，复用本次命中的 rawBase 消除 TOCTOU。
        let httpBase = Self.relayRoot(rawBase)
        let absolute = Self.directURL(rel.url)
        let transportOK = absolute != nil || UpdatePolicy.transportAllowed(httpBase)
        let usable = !rel.url.isEmpty && Self.verifiable(rel.sha256) && transportOK
        let d = UpdatePolicy.decide(manifest: usable ? rel.build : current, current: current, ready: ready?.build)
        if !d.keepReady { dropReady() }
        if d.next == .latest {
            failed = nil; status = .latest
            if wireSystem { Notifier.shared.remove(Self.noteID) }
            return
        }
        if let f = failed, f.build == rel.build { status = .installFailed(f.reason); return }
        if d.next == .ready, ready == rel {
            status = .ready(Self.short(rel.version))
            await triggerPrompt(rel)
            if wireSystem { settle() }
            return
        }
        if flight?.id == id { flight?.downloading = true }
        // 手上已有下好的旧一版：它照样能装（小标记、弹窗、关于页都还在），新的下好、核过才替换
        if ready == nil { status = .downloading(Self.short(rel.version)) }
        let known = env.roster().map(\.url) + env.bootstrap()
        let bulk = Self.relativeDownloadBase(rawBase: rawBase, known: known)  // 连着中继时安装包走公网入口（中继不转 HTTP；无公网直连时剥离 /h/<id> 走 Noise 隧道）
        // 绝对地址（R2 直链 / 公开站点包 / 国内下载口）直接下、不带本机 Core 的令牌；相对地址拼当前入口
        let direct = Self.directURL(rel.url)
        let src = direct ?? bulk + rel.url
        let srcToken: String? = direct == nil ? token : nil
        var app: URL?
        if let m = Self.directURL(rel.mirror) { app = try? await env.stage(m, rel.sha256, nil, rel.build) }
        if app == nil { app = try? await env.stage(src, rel.sha256, srcToken, rel.build) }
        guard let app else {
            if let r = ready {
                status = .ready(Self.short(r.version))
                if !auto { await triggerPrompt(r) }
            } else {
                status = .failed
            }
            return
        }
        if let old = staged, old != app, old.path.hasPrefix(Self.work.path + "/") {
            try? FileManager.default.removeItem(at: old.deletingLastPathComponent())  // 旧一版的解压目录
        }
        ready = rel; staged = app; readySince = env.now(); status = .ready(Self.short(rel.version))
        await triggerPrompt(rel)
        if wireSystem { settle() }
    }

    /// 你不在时：能自动装就先再查一次清单、还是这一版才装；装不进去或你一直在用别的程序，发一条「新版本准备好了」。
    /// 定时器每 5 分钟、离开前台、下好时各看一次
    func settle() {
        guard let rel = ready, let since = readySince, !autoInstalling, current > 0 else { return }
        let active = env.isActive()
        let blocked = env.installBlocked()
        let readyFor = env.now().timeIntervalSince(since)
        let idle = env.idleSeconds()
        if UpdatePolicy.autoInstall(active: active, idle: idle, readyFor: readyFor, blocked: blocked) {
            autoInstalling = true
            settleTask = Task<Void, Never> { @MainActor [weak self] in
                await self?.reconcileBeforeAutoInstall(rel)
            }
            return
        }
        guard wireSystem else { return }
        let d = UserDefaults.standard
        guard UpdatePolicy.notify(active: active, readyFor: readyFor, blocked: blocked, build: rel.build, notifiedBuild: d.integer(forKey: Self.notifiedKey)),
              Store.notifyAllowed(nil), PushGate.pushes("blocked") else { return }
        d.set(rel.build, forKey: Self.notifiedKey)
        Notifier.shared.post(id: Self.noteID, thread: "update", title: L("新版本准备好了"), body: L("我已经把 %@ 下好了，点一下就能安装。", Self.short(rel.version)), route: Self.noteRoute)
    }

    /// 安装前复核：仍在清单且未回到前台才安装；若已撤回/变更则立刻清理旧就绪包并绕过 60s lastAuto 节流重新核对（CONTRACT 撤回契约）
    private func reconcileBeforeAutoInstall(_ rel: Release) async {
        defer { autoInstalling = false; settleTask = nil }
        let (fetched, _) = await fetchManifest(candidates: currentCandidates())
        if case .ok(let now) = fetched {
            if now == rel, ready == rel, !env.isActive() {
                install()
                return
            }
            if now != rel, ready == rel {
                dropReady()
                if case .ready = status {
                    status = UpdatePolicy.isUpgrade(remote: now.build, local: current) ? .idle : .latest
                }
            }
        }
        await performCheck(retry: false, auto: true, ignoreThrottle: true)
    }

    /// 单测等待 settle() 异步安装前复核收尾
    func waitForSettle() async {
        await settleTask?.value
    }
    nonisolated static let noteID = "update.ready"
    /// 通知的落点：Notifier.didReceive 认这个值，打开主窗口并 install()
    nonisolated static let noteRoute = "update:install"

    /// 帮助 › 检查更新…（MC27）：用户自己点的，结果一定给个交代——有新版照常问装不装（本进程点过「稍后」也再问），
    /// 已是最新 / 正在下载 / 查不到各弹一句；和自动检查共用 check() 与状态（设置 › 关于同步显示）
    func checkByUser() async {
        Shell.open()  // 结果挂在主窗口上；窗口关着时先重建
        snoozed = nil
        await check(retry: true)
        let a = NSAlert()
        switch status {
        case .ready: return  // check() 里已经弹了「有新版本」
        case .installFailed(let r): return await explain(r)
        case .latest:
            let v = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? ""
            a.messageText = L("已是最新版本")
            a.informativeText = "\(appTitle) \(v)"
        case .downloading(let v):
            a.messageText = L("正在下载新版本 %@", v)
            a.informativeText = L("下载好以后会问你要不要安装。")
        case .noService(let why):
            a.messageText = L("这个版本不提供自动更新")
            a.informativeText = why == "disabled" ? L("自动更新已关闭，可以在设置里重新打开检查。") : L("%@ 是自编译的版本，没有官方更新源。", appTitle)
        default:
            a.messageText = L("现在查不到更新")
            a.informativeText = L("没连上 %@，稍后再试。", productName)
        }
        _ = await AppLock.shared.present(a)
    }

    /// 选 NSAlert 而不是主窗口横幅：主窗口内容是 web 页，横幅要么另造一套原生样式、要么等页面实现，都不如系统弹窗明显；
    /// 走 AppLock.present：挂在主窗口上当 sheet，锁着先等解锁。没有主窗口（窗口已关、App 在 Dock）时先不弹，下次回前台 check() 再弹。
    private func prompt(_ rel: Release) async {
        guard asking != rel.build, Shell.mainWindow != nil, NSApp?.isActive == true else { return }
        if let s = snoozed, !UpdatePolicy.ask(build: rel.build, snoozedBuild: s.build, snoozedFor: Date().timeIntervalSince(s.at), leftSince: leftSinceSnooze) { return }
        asking = rel.build
        defer { asking = 0 }
        let a = NSAlert()
        a.messageText = L("有新版本 %@", Self.short(rel.version))
        let items = Self.noteItems(rel.notes)
        a.informativeText = items.isEmpty ? L("新版本已下载好，现在安装吗？") : L("这次更新：") + "\n" + items.map { "• " + $0 }.joined(separator: "\n")
        a.addButton(withTitle: L("立即更新"))
        a.addButton(withTitle: L("稍后"))
        if await AppLock.shared.present(a) == .alertFirstButtonReturn, ready == rel { install(); return }
        snoozed = (rel.build, Date()); leftSinceSnooze = false
    }

    /// 下载 → sha256 → 解压 → 核对 bundle id 与签名 DR；都过了返回新 .app 的路径。在后台线程跑，不卡界面。
    /// 解压到 work/<build>/：已下好的旧一版在另一个目录里，新的没核过之前不动它
    nonisolated private static func stage(_ src: String, sha256: String, token: String?, build: Int) async throws -> URL {
        guard let u = URL(string: src) else { throw err("bad url") }
        // E7：下载这一步再拦一次（清单可以是老 Core 给的、镜像可以是别人写的）：公网明文 http 一个字节都不下
        guard UpdatePolicy.transportAllowed(src) else { throw err("insecure transport") }
        var req = URLRequest(url: u)
        if let token { req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization") }
        LocalAuth.apply(&req, base: src)   // 从本机核自己的包目录下载（局域网 / 回环入口）时也要本机口令
        let (tmp, r) = try await URLSession.shared.download(for: req)
        defer { try? FileManager.default.removeItem(at: tmp) }
        guard (r as? HTTPURLResponse)?.statusCode == 200 else { throw err("HTTP \((r as? HTTPURLResponse)?.statusCode ?? 0)") }
        guard verifiable(sha256), try hash(tmp) == sha256.lowercased() else { throw err("sha256 mismatch") }
        let fm = FileManager.default
        let dir = work.appendingPathComponent(String(build))
        try? fm.removeItem(at: dir)
        try fm.createDirectory(at: dir, withIntermediateDirectories: true)
        try run("/usr/bin/ditto", ["-x", "-k", tmp.path, dir.path])
        guard let app = try fm.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil).first(where: { $0.pathExtension == "app" })
        else { throw err("zip 里没有 .app") }
        // 解压出来的包必须是清单里的那一版：只信 zip 里的 Info.plist 会和磁盘上已有版本脱节（降级 / 同号循环更新）
        guard stagedBuild(app) == build else { throw err("zip 里的 .app 版本与清单不一致（期望 \(build)）") }
        try sameIdentity(app, as: Bundle.main.bundleURL)
        return app
    }

    /// 解压后 `.app` 的 `Info.plist` `CFBundleVersion`（读不出 / 非数字返回 nil）
    nonisolated static func stagedBuild(_ app: URL) -> Int? {
        let plistURL = app.appendingPathComponent("Contents/Info.plist")
        guard let data = try? Data(contentsOf: plistURL),
              let plist = (try? PropertyListSerialization.propertyList(from: data, options: [], format: nil)) as? [String: Any]
        else { return nil }
        if let raw = plist["CFBundleVersion"] as? String {
            return Int(raw.trimmingCharacters(in: .whitespacesAndNewlines))
        }
        if let raw = plist["CFBundleVersion"] as? NSNumber { return raw.intValue }
        return nil
    }

    nonisolated static func verifiable(_ sha256: String) -> Bool {
        sha256.count == 64 && sha256.allSatisfy { $0.isHexDigit }
    }

    /// 本包是 ad-hoc 时，新包要由这个团队的 Developer ID 证书签（苹果根证书链 + 证书里的团队 ID）。自己签包的在 Info.plist 写 PamUpdateTeam 覆盖。
    nonisolated static let releaseTeam = "HQ736YN4XP"

    /// 新包必须签名有效、bundle id 相同；本包是证书签名时 DR 也必须一致（换证书 / 换 id 会让 TCC 授权失效，拒绝替换）。
    /// 本包是 ad-hoc（DR 只是 cdhash，每次构建都变）时不能拿 DR 比：改成核新包的证书链和团队 ID，同 bundle id 的任意签名不再放行；
    /// 从 ad-hoc 迁到证书签名的这一次授权会重新要一遍。
    nonisolated private static func sameIdentity(_ new: URL, as old: URL) throws {
        try run("/usr/bin/codesign", ["--verify", "--deep", "--strict", new.path])
        let id = { (u: URL) in Bundle(url: u)?.bundleIdentifier ?? "" }
        guard !id(new).isEmpty, id(new) == id(old) else { throw err("bundle id 不一致：\(id(new)) ≠ \(id(old))") }
        let oldDR = try dr(old)
        if oldDR.contains("cdhash") {
            let pinned = (Bundle(url: old)?.object(forInfoDictionaryKey: "PamUpdateTeam") as? String) ?? ""
            let team = pinned.isEmpty ? releaseTeam : pinned
            try run("/usr/bin/codesign", ["--verify", "--deep", "--strict", "-R", "=anchor apple generic and certificate leaf[subject.OU] = \"\(team)\"", new.path])
            return
        }
        let newDR = try dr(new)
        guard newDR == oldDR else { throw err("签名 DR 不一致：\(newDR) ≠ \(oldDR)") }
    }

    /// codesign -dr - 输出里 designated => 之后的 designated requirement 原文。
    nonisolated private static func dr(_ app: URL) throws -> String {
        let p = Process(); p.executableURL = URL(fileURLWithPath: "/usr/bin/codesign"); p.arguments = ["-dr", "-", app.path]
        let pipe = Pipe(); p.standardOutput = pipe; p.standardError = Pipe()
        try p.run(); let d = pipe.fileHandleForReading.readDataToEndOfFile(); p.waitUntilExit()
        guard p.terminationStatus == 0,
              let line = String(decoding: d, as: UTF8.self).split(separator: "\n").first(where: { $0.hasPrefix("designated => ") })
        else { throw err("读不到 \(app.lastPathComponent) 的 designated requirement") }
        return String(line.dropFirst("designated => ".count))
    }

    nonisolated private static func hash(_ f: URL) throws -> String {
        let h = try FileHandle(forReadingFrom: f); defer { try? h.close() }
        var sha = SHA256()
        while let chunk = try h.read(upToCount: 1 << 20), !chunk.isEmpty { sha.update(data: chunk) }
        return sha.finalize().map { String(format: "%02x", $0) }.joined()
    }

    /// 替换脚本（scripts/test_ota_swap.sh 直接取这段跑）。$1 旧进程 pid，$2 新 .app，$3 旧 .app，$4 目标 .app（可与 $3 相同），$5 新版 build，$6 失败记录
    /// 等旧进程退出 → 新包先整份拷到目标旁边（$4.new，同一文件夹）并验签 → 目标处原有的包挪成 .old → .new 改名成目标 → 都成了才删 .old 和旧包；
    /// 哪一步不成：删掉 .new、把 .old 放回、记下失败（旧包下次启动说原因）、打开旧包
    nonisolated static let swapScript = """
    #!/bin/sh
    while kill -0 "$1" 2>/dev/null; do sleep 0.2; done
    rm -f "$6"
    rm -rf "$4.new" "$4.old"
    open_app="$4"
    if ditto "$2" "$4.new" && codesign --verify --deep --strict "$4.new" 2>/dev/null \\
       && { [ ! -e "$4" ] || mv "$4" "$4.old"; } && mv "$4.new" "$4"; then
      rm -rf "$4.old" "$2"
      [ "$3" != "$4" ] && rm -rf "$3"
    else
      [ -e "$4.old" ] && [ ! -e "$4" ] && mv "$4.old" "$4"
      open_app="$3"
      printf '%s' "$5" > "$6"
    fi
    rm -rf "$4.new"
    # E6：这里原来有一句 `xattr -dr com.apple.quarantine "$open_app"`——等于替 Gatekeeper 放行任意包。
    # 正式包已经 Developer ID 签名（可选 notarytool 公证 + stapler），系统自己就放行；没公证的包不该绕开
    # 这道检查（那正是「静默装一个被换掉的包」的最后一环）。所以删掉，交给系统判定。
    open "$open_app"
    """

    /// 点小标记：先看装不装得进去（装不进去就说原因、不退出）；能装就等本进程退出后用已就绪的新 .app 替换当前包并重新打开。
    func install() {
        guard let rel = ready, let app = staged, FileManager.default.fileExists(atPath: app.path) else { ready = nil; staged = nil; status = .idle; return }
        // E7：替换前最后一道闸——远端 build 必须严格大于当前（相等会变成装完还是同号的无限更新循环，更小是降级包）
        guard UpdatePolicy.isUpgrade(remote: rel.build, local: current) else {
            NSLog("清单里的 build %d 不大于本机 %d：不替换（防循环 / 防降级）", rel.build, current)
            dropReady(); failed = nil; status = .latest
            return
        }
        Notifier.shared.remove(Self.noteID)
        let bundle = Bundle.main.bundleURL
        let folder = bundle.deletingLastPathComponent().path
        if let why = Self.installBlock(appPath: bundle.path, folderWritable: FileManager.default.isWritableFile(atPath: folder)) { return fail(rel, why) }
        do {
            // 新包按 zip 里的名字装到旧包同目录（如 /Applications/Muse Personal.app → /Applications/Familiar.app），装好后删旧包；bundle id 不变，系统授权保留
            let dest = bundle.deletingLastPathComponent().appendingPathComponent(app.lastPathComponent).path
            let script = Self.work.appendingPathComponent("swap.sh")
            try Self.swapScript.write(to: script, atomically: true, encoding: .utf8)
            let pid = ProcessInfo.processInfo.processIdentifier
            let q = { (s: String) in "'" + s.replacingOccurrences(of: "'", with: "'\\''") + "'" }
            try Self.run("/bin/sh", ["-c", "nohup /bin/sh \(q(script.path)) \(pid) \(q(app.path)) \(q(bundle.path)) \(q(dest)) \(rel.build) \(q(Self.swapResult.path)) >/dev/null 2>&1 &"])
            NSApp.terminate(nil)
        } catch {
            fail(rel, "swap_failed")  // 起不了替换脚本
        }
    }

    /// 没装上：撤掉就绪标记（侧边栏、关于页的安装按钮），这次运行里不再自动重下这一版，弹窗说原因
    private func fail(_ rel: Release, _ why: String) {
        if let s = staged { try? FileManager.default.removeItem(at: s) }
        ready = nil; staged = nil; failed = (rel.build, why); status = .installFailed(why)
        Task { await explain(why) }
    }

    /// 上次替换脚本失败留下的记录：本包还没到那个 build（旧包被放回来了）就说原因；读完就删
    private func takeSwapResult() {
        guard let s = try? String(contentsOf: Self.swapResult, encoding: .utf8) else { return }
        try? FileManager.default.removeItem(at: Self.swapResult)
        guard let b = Int(s.trimmingCharacters(in: .whitespacesAndNewlines)), b > current else { return }
        failed = (b, "swap_failed"); status = .installFailed("swap_failed")
        Task { await explain("swap_failed") }
    }

    private func explain(_ why: String) async {
        guard Shell.mainWindow != nil else { return }  // 没窗口时只在关于页说
        let a = NSAlert()
        a.messageText = L("新版本没有装上")
        switch why {
        case "translocated": a.informativeText = L("%1$@ 是从下载位置或磁盘映像里直接打开的，系统不让它替换自己。把 %1$@ 拖进「应用程序」文件夹，从那里打开后再更新。", productName)
        case "not_writable": a.informativeText = L("%1$@ 所在的文件夹没有写入权限，新版本放不进去。把 %1$@ 拖进「应用程序」文件夹，从那里打开后再更新。", productName)
        default: a.informativeText = L("新版本没能放进 %@ 所在的文件夹，已恢复成原来的版本。可以稍后在「帮助 › 检查更新」里再试。", productName)
        }
        _ = await AppLock.shared.present(a)
    }

    nonisolated private static func err(_ m: String) -> NSError { NSError(domain: "pam.ota", code: 1, userInfo: [NSLocalizedDescriptionKey: m]) }

    nonisolated private static func run(_ exe: String, _ args: [String]) throws {
        let p = Process(); p.executableURL = URL(fileURLWithPath: exe); p.arguments = args
        p.standardOutput = FileHandle.nullDevice; p.standardError = FileHandle.nullDevice
        try p.run(); p.waitUntilExit()
        guard p.terminationStatus == 0 else { throw err("\((exe as NSString).lastPathComponent) 退出码 \(p.terminationStatus)") }
    }
}
