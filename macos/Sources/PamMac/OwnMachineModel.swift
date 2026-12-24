// 「用自己的机器当 Core」原生 SwiftUI 流程的模型层：四个界面（表单 / 安装进度 / 引擎 / 就绪）只读这里的状态、调这里的方法。
// 模型来源由 Core 自己接（探引擎、登记、自检；docs/design/onboarding.md 3.1）：这里只促一下（models.autosetup）、等 models.list.usable，
// 客户端不再对检测到的引擎跑 models.test → models.set；手动填地址那条路还在（testModel）。
// 类型和协议是界面会话共用的接口，改动先通知 view-form / view-progress / view-engines / view-ready。
// 安装编排在 OwnMachineInstaller.swift；OwnMachineModel 是实现（同文件下方）。
import Foundation

// MARK: - 检测结果（install_core.sh DETECT_RESULT / detect_engines.sh 的 JSON，字段名照搬）

struct DetectEngine: Codable, Equatable {
    let kind: String
    let base_url: String
    let models: [String]
    let state: String              // running / stopped
    let start_cmd: String?
    let model_hint: String?
    let auto_start: Bool?
    let auto_start_reason: String?
    // 本机权重（proto/CONTRACT.md「引擎检测 JSON 格式」，detect 93a7e8f5 起）；老输出没有这几项
    var local_models: [DetectLocalModel]? = nil
    var selected_model: String? = nil   // 选好的权重的 name（不是 path），对应 local_models 里的一项
    var needs_choice: Bool? = nil       // 停着、有多个权重且没配置：要用户挑一个
}

/// 引擎能用的一份本机权重
struct DetectLocalModel: Codable, Equatable {
    let name: String
    let path: String
    let size_gb: Double?
    let configured: Bool?
}

/// 检测结果里的引导：没引擎（no_engine）/ 有引擎没权重（no_weights）；能直接用时为 null
struct DetectGuide: Codable, Equatable {
    let kind: String   // JSON 字段名是 case
    let text: String
    enum CodingKeys: String, CodingKey { case kind = "case", text }
}

struct DetectGPU: Codable, Equatable {
    let index: Int
    let name: String
    let mem_total_mb: Int?
    let mem_free_mb: Int?
}

struct DetectResources: Codable, Equatable {
    let gpus: [DetectGPU]
    let mem_available_gb: Double?
}

struct DetectResult: Codable, Equatable {
    let engines: [DetectEngine]
    let has_nvidia: Bool
    let gpu_info: String?
    let os: String
    let cpu_cores: Int
    let mem_gb: Int
    let disk_free_gb: Int
    let resources: DetectResources?
    var guide: DetectGuide? = nil
    /// 新脚本（detect_engines.sh）才有：有没有 Strata 能用的显卡（NVIDIA / AMD / Intel Arc / Apple 芯片）、厂商、是不是统一内存。老脚本只有 has_nvidia
    var has_gpu: Bool? = nil
    var gpu_vendor: String? = nil
    var unified_memory: Bool? = nil
}

extension DetectResult {
    var hasGpu: Bool { has_gpu ?? has_nvidia }
    /// 换一批引擎、别的字段原样带着（检测结果是不可变值，改引擎列表要重建）
    func with(engines: [DetectEngine], clearGuide: Bool = false) -> DetectResult {
        DetectResult(engines: engines, has_nvidia: has_nvidia, gpu_info: gpu_info, os: os, cpu_cores: cpu_cores, mem_gb: mem_gb, disk_free_gb: disk_free_gb,
                     resources: resources, guide: clearGuide ? nil : guide, has_gpu: has_gpu, gpu_vendor: gpu_vendor, unified_memory: unified_memory)
    }
}

extension DetectEngine {
    /// engineStates 的键：有地址用地址，没地址（还没起来的）用启动命令，再不行用 kind
    var key: String { base_url.isEmpty ? (start_cmd ?? kind) : base_url }
    /// 给人看的模型名：引擎报的第一个 → 自动选好的权重 → model_hint；都没有是 nil
    var modelLabel: String? { models.first ?? selected_model ?? model_hint }
}

// MARK: - 界面状态

enum EngineRunState: Equatable {
    case running
    case stopped
    case starting(auto: Bool)      // auto = 检测结果 auto_start，装完自动起的
    case skipped
    case failed(String)
}

/// 给用户看的错误。code：hostUnreachable / authFailed / needPassword / hostFingerprintMismatch / permissionDenied / commandFailed /
/// engineStartFailed / pairingExpired / claimFailed。needPassword（没填密码、密钥又登录不了）时 phase 回到 form
struct OwnMachineError: Equatable {
    let code: String
    let message: String
}

struct ModelCheck: Equatable {
    let name: String               // reply / tools / json_schema
    let ok: Bool
    let ms: Int?
    let detail: String?
}

struct ModelTestResult: Equatable {
    let ok: Bool
    let checks: [ModelCheck]
    let error: String?
}

/// Core 在局域网里找到的引擎（models.autosetup 的 candidates），等用户点「接上」
struct EngineCandidate: Equatable {
    let name: String
    let host: String
    let baseURL: String
    let model: String

    static func parse(_ o: [String: Any]) -> EngineCandidate? {
        guard let u = o["base_url"] as? String, !u.isEmpty else { return nil }
        let host = o["host"] as? String ?? ""
        return EngineCandidate(name: (o["name"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? (o["kind"] as? String ?? ""),
                               host: host.isEmpty ? (URL(string: u)?.host ?? u) : host, baseURL: u, model: o["model"] as? String ?? "")
    }
}

/// 「接上模型」的状态。引擎页：装完有在跑的引擎就 linking，Core 报 usable 进就绪页，没成 failed；
/// 就绪页「让 Familiar 帮我配」：linking（名字为空 = 还在找）→ 接上了回 idle / choose（局域网里的候选）/ failed
enum ModelLinkState: Equatable {
    case idle
    case linking(String)             // 正在接的「引擎 · 模型」
    case choose([EngineCandidate])
    case failed(String)              // 原因

    var isLinking: Bool { if case .linking = self { return true }; return false }
}

enum BrowserStatus: String {
    case ok, failed, unverified
}

struct BrowserCheck: Equatable {
    let status: BrowserStatus
    let reason: String
}

enum OwnMachinePhase: Equatable {
    case form, installing, engines, ready
}

/// `install_engine.sh --plan` 的输出（proto/CONTRACT.md「装推理引擎」）
struct EnginePlan: Equatable {
    let ok: Bool
    let model: String
    let label: String
    let downloadGB: Double
    let minutes: Int
    let gpu: String
    let vramGB: Int
    let reason: String
    /// 脚本拼好的一句说明（下载多少、按什么速度估、要多久、磁盘留多少）；老脚本没有时为空
    var text: String = ""
    /// ok=false 时：原因分类（network / disk / permission / gpu_unsupported / os_version / memory / memory_untested / manual_model …）和「接下来怎么办」；老脚本没有时为空
    var failClass: String = ""
    var next: String = ""
    /// linux-x86_64 / linux-arm64 / macos-arm64 / windows-x86_64；老脚本没有时为空
    var platform: String = ""

    /// 装不了时给人看的整句：原因 + 下一步
    var unavailableText: String { [reason, next].filter { !$0.isEmpty }.joined(separator: " ") }

    /// 脚本 stdout 里以 { 开头的最后一行是 JSON；解不开返回 nil
    static func parse(_ lines: [String]) -> EnginePlan? {
        guard let line = lines.map({ $0.trimmingCharacters(in: .whitespacesAndNewlines) }).last(where: { $0.hasPrefix("{") }),
              let o = (try? JSONSerialization.jsonObject(with: Data(line.utf8))) as? [String: Any] else { return nil }
        return EnginePlan(ok: o["ok"] as? Bool ?? false, model: o["model"] as? String ?? "", label: o["label"] as? String ?? "",
                          downloadGB: (o["download_gb"] as? NSNumber)?.doubleValue ?? 0, minutes: (o["minutes"] as? NSNumber)?.intValue ?? 0,
                          gpu: o["gpu"] as? String ?? "", vramGB: (o["vram_gb"] as? NSNumber)?.intValue ?? 0, reason: o["reason"] as? String ?? "",
                          text: o["text"] as? String ?? "", failClass: o["class"] as? String ?? "", next: o["next"] as? String ?? "",
                          platform: o["platform"] as? String ?? "")
    }

    /// 安装进度行 `PROGRESS:{…,"text":"已下 X / Y GB，当前 Z MB/s，还要约 N 分钟"}` → text；不是进度行返回 nil
    static func progressText(_ line: String) -> String? {
        guard line.hasPrefix("PROGRESS:"),
              let o = (try? JSONSerialization.jsonObject(with: Data(line.dropFirst("PROGRESS:".count).utf8))) as? [String: Any],
              let t = o["text"] as? String, !t.isEmpty else { return nil }
        return t
    }

    /// 按钮文案：「安装推理引擎（约 7 分钟、占 12 GB）」
    var buttonTitle: String {
        let gb = downloadGB == downloadGB.rounded() ? String(Int(downloadGB)) : String(format: "%.1f", downloadGB)
        return L("安装推理引擎（约 %d 分钟、占 %@ GB）", minutes, gb)
    }
}

enum EngineInstallState: Equatable {
    case idle
    case running(last: String)   // 脚本最近一行输出
    case done(models: [String])
    case failed(String)
}

/// 就绪页「还没有可用的模型」入口打开的 web 页：同 web/src/lib/modelSetup.ts SETUP_ROUTE（一键模型向导选项 ② 的同一入口），改要一起改
enum ModelSetupEntry {
    static let hash = "#/settings?p=model&s=new"

    /// 同 Core model_sources.usable：开着、key 解得开；平台组要有 provider；共享来源没被踢 / 撤销 / 过期。旧 Core 没有 usable 时用
    static func usable(_ rows: [[String: Any]]) -> Bool {
        let dead: Set<String> = ["invalid_token", "revoked", "kicked", "expired"]
        return rows.contains { r in
            guard r["enabled"] as? Bool == true, r["unreadable"] as? Bool != true else { return false }
            if r["kind"] as? String == "platform" { return !((r["providers"] as? [Any]) ?? []).isEmpty }
            if r["kind"] as? String == "share", let s = r["state"] as? String, dead.contains(s) { return false }
            return true
        }
    }

    /// models.list 的回包 → (有没有可用来源, 共享算力链接能不能用)
    static func read(_ v: [String: Any]) -> (usable: Bool, share: Bool) {
        let u = (v["usable"] as? Bool) ?? usable((v["sources"] as? [[String: Any]]) ?? [])
        return (u, ((v["share"] as? [String: Any])?["available"] as? Bool) ?? false)
    }
}

// MARK: - 界面用的接口

@MainActor
protocol OwnMachineModeling: ObservableObject {
    var phase: OwnMachinePhase { get }
    var step: Int { get }                                // 0...5
    var stepState: StepState { get }                     // 来自 InstallProgressParser
    var error: OwnMachineError? { get }
    var detect: DetectResult? { get }
    var engineStates: [String: EngineRunState] { get }   // 键用 DetectEngine.key
    var browser: BrowserCheck? { get }
    /// port / user 是 nil = 表单里没写（交给 ssh）；password 为空 = 只用密钥
    func start(host: String, port: Int?, user: String?, password: String)
    func retry()
    /// ssh 主机指纹变了（hostFingerprintMismatch）：「这是我重装的，继续」忘掉旧指纹、用上次的表单接着装；「不是，回去改」回表单（T-328）
    func trustNewHostKey()
    func backToForm()
    /// 上次装到一半 App 被关掉（T-324）：表单预填、提示接着装；forgetPending =「不用了」
    var pending: OwnMachinePending? { get }
    func forgetPending()
    func startEngine(key: String)
    func skipEngine(key: String)
    /// 手动填的引擎地址（http/https）：models.test 通过再 models.set
    func testModel(key: String, model: String) async -> ModelTestResult
    func finish()

    // 模型由 Core 自己接上（docs/design/onboarding.md 3.1 / 3.3）
    var modelLink: ModelLinkState { get }
    var canAutoSetup: Bool { get }                       // 这台 Core 有 models.autosetup（models.list 带 autosetup 一项）
    func linkModel()                                     // 引擎页：有在跑的引擎时等 Core 接上（装完自动调；失败后「再试一次」）
    func autoSetupModel()                                // 就绪页「让 Familiar 帮我配」：models.autosetup {lan: true}
    func adoptEngine(_ c: EngineCandidate)               // 就绪页候选的「接上」：models.adopt

    // 没检测到引擎也能先跳过进就绪页；就绪页按 models.list.usable 给「填 API key / 输入共享算力链接」入口（user journey 4.1）
    var modelReady: Bool? { get }                        // nil = 正在读；false = 这台 Core 一个可用来源都没有
    var shareAvailable: Bool { get }                     // share_receive 开着且配了中继：入口文案带上口令
    func continueWithoutModel()
    func setupModel()                                    // 结束首次运行，在 web 里打开 ModelSetupEntry.hash
    // 有 NVIDIA 显卡没引擎：「安装推理引擎（约 N 分钟、占 X GB）」，用户点了才装（3.27）
    var enginePlan: EnginePlan? { get }
    var engineInstall: EngineInstallState { get }
    func installEngine()
    func cancelEngineInstall()
    /// 和服务器的连接断了、正在重连（安装还在服务器上跑）
    var reconnecting: Bool { get }
}

extension OwnMachineModeling {
    func cancelEngineInstall() {}
    var reconnecting: Bool { false }
    func trustNewHostKey() {}
    func backToForm() {}
    var pending: OwnMachinePending? { nil }
    func forgetPending() {}
}

/// 装到一半的那台（T-324）：只记服务器、端口、用户名和装到第几步，密码不存。App 中途被关掉、下次打开时表单预填并提示接着装
/// （install_core.sh 按检查点续，装好的部分不重装）；装好或用户说「不用了」时清掉
struct OwnMachinePending: Equatable {
    let host: String; let port: Int?; let user: String?; let step: Int
    static let key = "own_machine_pending"

    var serverText: String { (user.map { "\($0)@" } ?? "") + host + (port.map { $0 == 22 ? "" : ":\($0)" } ?? "") }

    static func load(_ d: UserDefaults = .standard) -> OwnMachinePending? {
        guard let o = d.dictionary(forKey: key), let h = o["host"] as? String, !h.isEmpty else { return nil }
        return OwnMachinePending(host: h, port: o["port"] as? Int, user: o["user"] as? String, step: o["step"] as? Int ?? 0)
    }
    func save(_ d: UserDefaults = .standard) {
        var o: [String: Any] = ["host": host, "step": step]
        if let port { o["port"] = port }
        if let user { o["user"] = user }
        d.set(o, forKey: Self.key)
    }
    static func clear(_ d: UserDefaults = .standard) { d.removeObject(forKey: key) }
}

// MARK: - 外部依赖（OwnMachineDeps.live 接 ClaimLogin.swift / OwnMachineEntry.swift / ReadyView.swift 的 BrowserSelfCheck）

/// claim 首次登录的结果：access_token 等（ClaimLogin.login 返回）
typealias LoginResult = AuthResult

/// 模型层用到的外部动作；测试替换
struct OwnMachineDeps {
    /// ClaimLogin.login：经中继 Noise 通道用 claim 首次登录
    var claimLogin: (_ hostId: String, _ corePub: String, _ relayURL: String, _ claim: String) async throws -> LoginResult
    /// OwnMachineEntry.save + 令牌交给 AppState：之后 AppState 按 OwnMachineEntry.connectionPlan 连这台机器
    var saveEntry: (_ pairing: OwnMachinePairing, _ login: LoginResult) async throws -> Void
    /// OwnMachineEntry.markReachable：连上过的地址，下次启动直接用（不再探出厂地址）
    var markReachable: (_ url: String) -> Void
    /// 在新机器上调 RPC（models.list / models.autosetup / models.adopt / models.test / models.set）
    var rpc: (_ pairing: OwnMachinePairing, _ login: LoginResult, _ method: String, _ params: [String: Any]) async throws -> [String: Any]
    /// GET /v1/browser/selfcheck（BrowserSelfCheck.run，客户端 10 s 超时，超时 / 出错都是 unverified）
    var browserSelfcheck: (_ pairing: OwnMachinePairing, _ login: LoginResult) async -> BrowserCheck
    /// FirstRun.done()：首次运行结束，交给 AppState 正常连接
    var finishFirstRun: @MainActor () -> Void
    /// Shell.go：页面切到某个 hash 路由（页面没就绪时先记下，ready 后执行）
    var openRoute: @MainActor (_ hash: String) -> Void = { _ in }

    struct Pending: Error, LocalizedError { let what: String; var errorDescription: String? { L("%@还没接上", what) } }

    static var live: OwnMachineDeps {
        OwnMachineDeps(
            claimLogin: { h, p, r, c in
                do {
                    return try await ClaimLogin.login(hostId: h, corePub: p, relayURL: r, claim: c,
                                                      nodeId: Store.nodeID, displayName: Store.displayName)
                } catch let e as ClaimLoginError {
                    throw Pending.claim(e)
                }
            },
            saveEntry: { p, l in await MainActor.run { OwnMachineCore.adopt(p, l) } },
            markReachable: { OwnMachineEntry.markReachable(url: $0) },
            rpc: { p, l, m, params in try await OwnMachineCore.rpc(p, l, m, params) },
            browserSelfcheck: { p, l in await OwnMachineCore.selfcheck(p, l) },
            finishFirstRun: { AppState.shared.completeFirstRun() },  // firstRun = false → RootView 换 WebView，AppState 开始正常连接
            openRoute: { Shell.go($0) })
    }
}

extension OwnMachineDeps.Pending {
    /// ClaimLogin 的错误翻成中文（OwnMachineError.message 里用）
    /// 终态码（P0-2）各自一条：换地址 / 重试都不会变好，文案要说清为什么和下一步，不能笼统说「回应看不懂」
    static func claim(_ e: ClaimLoginError) -> Error {
        switch e {
        case .unauthorized: return Msg(L("这台机器不认这次的登录凭证（可能已经用过或过期了），重新开始安装"))
        case .nodeTaken: return Msg(L("这台设备的标识已经在那台 Familiar 上登录着（多半是同一份设置里的旧版 App 还在跑）。登录码还没有被用掉：换一个设备标识后再用同一个登录码重试。"))
        case .deviceRemoved: return Msg(L("这台设备在那台 Familiar 的设备页被移除了，换个登录码换不回权限。请在已登录的设备上重新添加这台机器，再复制新的登录码。"))
        case .clientTooOld: return Msg(L("那台 Familiar 要求更新的 App 版本，这次登录被拒了（登录码没有被用掉）。把这台 Mac 上的 Familiar 升级到最新版再试。"))
        case .wrongCore: return Msg(L("这台 Mac 已经加入了另一台 Familiar，不能再用这个登录码换过去。先在 设置 › 用我自己的 Familiar 里断开原来那台。"))
        case .refused(let code): return Msg(L("那台 Familiar 拒绝了这次登录（%@），请重新开始安装", code.isEmpty ? "refused" : code))
        case .badResponse: return Msg(L("这台机器的回应看不懂，可能版本不对"))
        case .timeout: return Msg(L("20 秒内没等到这台机器回应"))
        case .network(let x): return Msg(L("连不上这台机器：%@", x.localizedDescription))
        }
    }
    struct Msg: Error, LocalizedError { let m: String; init(_ m: String) { self.m = m }; var errorDescription: String? { m } }
}

/// 直接对新机器说话（不经 AppState 的主连接）：经中继 /h/<host_id> 开一条钉住 core_pub 的 Noise 连接
@MainActor
enum OwnMachineCore {
    static func client(_ p: OwnMachinePairing, _ l: LoginResult) async throws -> CoreClient {
        guard let pin = NoiseXX.pin(fromB64url: p.corePub) else { throw CoreError.bad(L("core_pub 不对")) }
        let cl = CoreClient(entry: RosterEntry(core_id: p.hostId, url: p.entryURL, priority: -1, kind: "relay"), accessToken: l.access, pin: pin)
        try await withCheckedThrowingContinuation { (c: CheckedContinuation<Void, Error>) in
            var done = false
            cl.onReady = { _ in if !done { done = true; c.resume() } }
            cl.onClose = { why in if !done { done = true; c.resume(throwing: CoreError.bad(why.text)) } }
            cl.connect()
        }
        return cl
    }

    static func rpc(_ p: OwnMachinePairing, _ l: LoginResult, _ method: String, _ params: [String: Any]) async throws -> [String: Any] {
        let cl = try await client(p, l)
        defer { cl.close() }
        return try await cl.request(method, params)
    }

    /// 自检是 HTTP 端点，中继不转 HTTP：连上后 CoreClient 在 hello_ok 时把这条连接登记成 Tunnel.current（Tunnel.swift），
    /// BrowserSelfCheck.run 把中继地址改写成中继 origin 的 /v1/…，URLSession 请求就经它走 Noise。连不上一律 unverified。
    static func selfcheck(_ p: OwnMachinePairing, _ l: LoginResult) async -> BrowserCheck {
        guard let base = URL(string: p.entryURL) else { return BrowserCheck(status: .unverified, reason: L("地址不对")) }
        guard let cl = try? await client(p, l) else { return BrowserCheck(status: .unverified, reason: L("连不上这台机器")) }
        defer { cl.close() }
        return await BrowserSelfCheck.run(base: base, accessToken: l.access)
    }

    /// 存下这台机器（OwnMachineEntry），令牌交给 AppState（同 web session.save 的路径），之后由它的正常连接流程接手
    static func adopt(_ p: OwnMachinePairing, _ l: LoginResult) {
        OwnMachineEntry.save(AdoptedMachine(hostId: p.hostId, corePub: p.corePub, relayURL: p.relayURL, coreId: nil,
                                            adoptedAt: Date().timeIntervalSince1970 * 1000, lastOkURL: nil))
        AppState.shared.adoptWebSession([
            "access_token": l.access, "refresh_token": l.refresh, "expires_in": l.expiresIn, "owner_id": l.ownerID,
            "core_pub": l.corePub.isEmpty ? p.corePub : l.corePub,
            "roster": [["core_id": p.hostId, "url": p.entryURL, "priority": -1, "kind": "relay"]],
        ])
    }
}

// MARK: - 实现

@MainActor
final class OwnMachineModel: OwnMachineModeling, OwnMachineHost {
    @Published private(set) var phase: OwnMachinePhase = .form
    @Published private(set) var step: Int = 0
    @Published private(set) var stepState: StepState = .running
    @Published private(set) var error: OwnMachineError?
    @Published private(set) var detect: DetectResult?
    @Published private(set) var engineStates: [String: EngineRunState] = [:]
    @Published private(set) var browser: BrowserCheck?
    @Published private(set) var modelReady: Bool? = true
    @Published private(set) var shareAvailable = false
    @Published private(set) var enginePlan: EnginePlan?
    @Published private(set) var engineInstall: EngineInstallState = .idle
    @Published private(set) var reconnecting = false
    @Published private(set) var modelLink: ModelLinkState = .idle
    @Published private(set) var canAutoSetup = false

    private let deps: OwnMachineDeps
    private let selfcheckTimeoutNs: UInt64
    private let linkPollNs: UInt64          // 等 Core 接上模型：多久读一次 models.list
    private let linkDeadline: TimeInterval  // 最多等多久
    private var installer: OwnMachineInstaller!
    private var lastForm: (host: String, port: Int?, user: String?, password: String)?
    var pendingDefaults: UserDefaults = .standard
    private var task: Task<Void, Never>?
    private var pairing: OwnMachinePairing?
    private var login: LoginResult?
    private var linkGen = 0                 // 每开始 / 放弃一轮「接上模型」加一，过期的回调对不上就不动状态
    private var linkVerdict: String?        // 这一轮 models.autosetup 自己说没接上的原因

    init(deps: OwnMachineDeps = .live,
         makeInstaller: ((OwnMachineHost) -> OwnMachineInstaller)? = nil,
         selfcheckTimeoutNs: UInt64 = 10_000_000_000,
         linkPollNs: UInt64 = 2_000_000_000,
         linkDeadline: TimeInterval = 90) {
        self.deps = deps
        self.selfcheckTimeoutNs = selfcheckTimeoutNs
        self.linkPollNs = linkPollNs
        self.linkDeadline = linkDeadline
        installer = makeInstaller?(self) ?? OwnMachineInstaller(host: self)
    }

    // MARK: 安装

    func start(host: String, port: Int?, user: String?, password: String) {
        guard phase == .form || error != nil, task == nil else { return }
        lastForm = (host, port, user, password)
        error = nil; detect = nil; engineStates = [:]; browser = nil; pairing = nil; login = nil
        modelReady = true; shareAvailable = false; enginePlan = nil; engineInstall = .idle
        linkGen += 1; modelLink = .idle; canAutoSetup = false
        step = 0; stepState = .running; phase = .installing
        OwnMachinePending(host: host, port: port, user: user, step: 0).save(pendingDefaults)
        task = Task { [weak self] in
            await self?.install(host: host, port: port, user: user, password: password)
            self?.task = nil
        }
    }

    /// 出错后重来：用上次的表单；没有表单（还在表单页）就什么都不做
    func retry() {
        guard error != nil, let f = lastForm else { return }
        start(host: f.host, port: f.port, user: f.user, password: f.password)
    }

    func trustNewHostKey() {
        guard error?.code == "hostFingerprintMismatch", let f = lastForm else { return }
        SSHClient.forgetHost(f.host, port: f.port)
        retry()
    }

    func backToForm() {
        guard task == nil else { return }
        error = nil; phase = .form
    }

    var pending: OwnMachinePending? { task == nil ? OwnMachinePending.load(pendingDefaults) : nil }
    func forgetPending() { OwnMachinePending.clear(pendingDefaults); objectWillChange.send() }

    private func install(host: String, port: Int?, user: String?, password: String) async {
        let p: OwnMachinePairing
        do { p = try await installer.start(host: host, port: port, user: user, password: password) }
        catch { return }  // 进度回调里已经设了 error
        pairing = p
        // claim 首次登录、存入口：失败算 claimFailed，停在最后一步
        do {
            let l = try await deps.claimLogin(p.hostId, p.corePub, p.relayURL, p.claim)
            try await deps.saveEntry(p, l)
            deps.markReachable(p.entryURL)  // claim 登录就是经这个入口连上的
            login = l
        } catch {
            fail(OwnMachineError(code: "claimFailed", message: L("首次登录这台机器失败：%@", error.localizedDescription)))
            return
        }
        step = 5; stepState = .done
        OwnMachinePending.clear(pendingDefaults)
        phase = .engines
        // 有在跑的引擎：不等用户点，Core 接上就进就绪页
        linkModel()
        // auto_start 的引擎直接起
        for e in detect?.engines ?? [] where e.auto_start == true && e.state != "running" {
            launch(e.key, auto: true)
        }
        // 有 GPU（NVIDIA / AMD / Intel Arc）、没检测到引擎：问脚本能装什么（只算计划，不装）
        if let d = detect, d.hasGpu, d.engines.isEmpty { Task { [weak self] in await self?.loadEnginePlan() } }
    }

    /// OwnMachineInstaller 的进度回调
    nonisolated func ownMachine(_ p: OwnMachineProgress) async {
        await MainActor.run { self.apply(p) }
    }

    private func apply(_ p: OwnMachineProgress) {
        reconnecting = p.reconnecting && p.error == nil
        if let m = p.error {
            // 安装阶段之后（引擎页）启动引擎失败，由 launch 自己处理，这里不覆盖整页错误
            guard phase == .installing else { return }
            step = p.step
            stepState = .error(m)
            error = OwnMachineError(code: p.code ?? "commandFailed", message: m)
            if p.code == "needPassword" { phase = .form }  // 没填密码、密钥又不通：回表单填密码（表单显示这条说明）
            return
        }
        guard phase == .installing else { return }
        step = p.step
        if let f = lastForm { OwnMachinePending(host: f.host, port: f.port, user: f.user, step: p.step).save(pendingDefaults) }
        stepState = p.state == "done" ? .done : .running
        if let d = p.detectResult, let r = try? JSONDecoder().decode(DetectResult.self, from: Data(d.utf8)) {
            detect = r
            for e in r.engines { engineStates[e.key] = e.state == "running" ? .running : .stopped }
        }
        // 第 5 步 done 由 install() 在登录成功后再设，这里先保持 running
        if p.step == 5 { stepState = .running }
    }

    private func fail(_ e: OwnMachineError) {
        error = e
        stepState = .error(e.message)
    }

    // MARK: 引擎

    func startEngine(key: String) { launch(key, auto: false) }

    func skipEngine(key: String) {
        guard engineStates[key] != nil else { return }
        if case .starting = engineStates[key] { return }
        engineStates[key] = .skipped
    }

    private func launch(_ key: String, auto: Bool) {
        guard let st = engineStates[key] else { return }
        if case .starting = st { return }
        if st == .running { return }
        engineStates[key] = .starting(auto: auto)
        Task { [weak self, installer] in
            do {
                let models = try await installer!.startEngine(key: key)
                self?.engineStarted(key, models: models)
            } catch {
                self?.engineStates[key] = .failed(OwnMachineInstaller.message(error))
            }
        }
    }

    /// 起来了：状态 running，探到的模型补进检测结果，然后等 Core 把它接上
    private func engineStarted(_ key: String, models: [String]) {
        engineStates[key] = .running
        defer { linkModel() }
        guard let d = detect, !models.isEmpty else { return }
        let engines = d.engines.map { e in
            e.key == key ? DetectEngine(kind: e.kind, base_url: e.base_url, models: models, state: "running", start_cmd: e.start_cmd,
                                        model_hint: e.model_hint, auto_start: e.auto_start, auto_start_reason: e.auto_start_reason,
                                        local_models: e.local_models, selected_model: e.selected_model, needs_choice: e.needs_choice) : e
        }
        detect = d.with(engines: engines)
    }

    // MARK: 接上模型（Core 自己探、自己登记、自己自检，这里只等结果）

    /// 引擎页：检测结果里有在跑的引擎（且不是「没权重」）时，促 Core 立刻开始（models.autosetup，旧 Core 没有这个方法就当没促），
    /// 每 linkPollNs 读一次 models.list，usable 就进就绪页并跑云电脑自检；autosetup 说没接上或等过 linkDeadline 就停在引擎页给原因。
    /// 旧 Core 的安装脚本在装的时候已经登记了在跑的引擎，models.list 一样会是 usable
    func linkModel() {
        guard phase == .engines, !modelLink.isLinking, detect?.guide == nil, let p = pairing, let l = login,
              let e = detect?.engines.first(where: { engineStates[$0.key] == .running }) else { return }
        linkGen += 1
        let gen = linkGen, deps = self.deps, pollNs = linkPollNs, end = Date().addingTimeInterval(linkDeadline)
        linkVerdict = nil
        modelLink = .linking([engineDisplayName(e.kind), e.modelLabel].compactMap { $0 }.joined(separator: " · "))
        Task { [weak self] in
            guard let r = try? await deps.rpc(p, l, "models.autosetup", [:]), let self, self.linkGen == gen else { return }
            if let s = r["status"] as? String, ["failed", "none", "choose"].contains(s) { self.linkVerdict = Self.autoSetupReason(r) }
        }
        Task { [weak self] in
            while Date() < end {
                let v = try? await deps.rpc(p, l, "models.list", [:])
                guard let self, self.linkGen == gen else { return }
                if let v, ModelSetupEntry.read(v).usable { self.linked(v); return }
                if let why = self.linkVerdict { self.modelLink = .failed(why); return }
                try? await Task.sleep(nanoseconds: pollNs)
            }
            guard let self, self.linkGen == gen else { return }
            self.modelLink = .failed(self.linkVerdict ?? L("等了 %d 秒，这台机器还没报告模型可用", Int(self.linkDeadline.rounded())))
        }
    }

    /// Core 报 usable：进就绪页
    private func linked(_ list: [String: Any]) {
        linkGen += 1
        modelLink = .idle
        modelReady = true
        shareAvailable = ModelSetupEntry.read(list).share
        canAutoSetup = list["autosetup"] != nil
        phase = .ready
        Task { [weak self] in await self?.checkBrowser() }
    }

    /// models.autosetup 没接上时给用户看的原因：Core 给了 reason 用它，没给按 status 说
    static func autoSetupReason(_ r: [String: Any]) -> String {
        if let why = r["reason"] as? String, !why.isEmpty { return why }
        switch r["status"] as? String {
        case "none": return L("这台机器和它的局域网里都没找到在跑的推理引擎")
        case "choose": return L("这台机器上没有在跑的推理引擎")
        default: return L("找到了推理引擎，但它没通过自检")
        }
    }

    /// 就绪页「让 Familiar 帮我配」：让 Core 把本机和它局域网里的引擎都找一遍。本机有就直接接上；局域网里的列出来等用户点
    func autoSetupModel() {
        guard phase == .ready, modelReady == false, !modelLink.isLinking, let p = pairing, let l = login else { return }
        linkGen += 1
        let gen = linkGen, deps = self.deps
        modelLink = .linking("")
        Task { [weak self] in
            let r: Result<[String: Any], Error>
            do { r = .success(try await deps.rpc(p, l, "models.autosetup", ["lan": true])) } catch { r = .failure(error) }
            guard let self, self.linkGen == gen else { return }
            switch r {
            case .failure(let e): self.modelLink = .failed(e.localizedDescription)
            case .success(let o):
                let cands = (o["candidates"] as? [[String: Any]] ?? []).compactMap(EngineCandidate.parse)
                switch o["status"] as? String {
                case "ok", "already": self.modelLink = .idle; self.modelReady = nil; await self.refreshModels()
                case "choose" where !cands.isEmpty: self.modelLink = .choose(cands)
                default: self.modelLink = .failed(Self.autoSetupReason(o))
                }
            }
        }
    }

    /// 候选的「接上」：models.adopt（Core 那边三项真实请求通过才保存）；没成给原因，候选要再点一次「让 Familiar 帮我配」
    func adoptEngine(_ c: EngineCandidate) {
        guard phase == .ready, !modelLink.isLinking, let p = pairing, let l = login else { return }
        linkGen += 1
        let gen = linkGen, deps = self.deps
        modelLink = .linking([c.name, c.model].filter { !$0.isEmpty }.joined(separator: " · "))
        let params: [String: Any] = c.model.isEmpty ? ["base_url": c.baseURL] : ["base_url": c.baseURL, "model": c.model]
        Task { [weak self] in
            let r: Result<[String: Any], Error>
            do { r = .success(try await deps.rpc(p, l, "models.adopt", params)) } catch { r = .failure(error) }
            guard let self, self.linkGen == gen else { return }
            switch r {
            case .failure(let e): self.modelLink = .failed(e.localizedDescription)
            case .success(let o):
                if o["saved"] as? Bool == true { self.modelLink = .idle; self.modelReady = nil; await self.refreshModels() }
                else { self.modelLink = .failed(o["error"] as? String ?? L("这个引擎没通过自检")) }
            }
        }
    }

    // MARK: 手动填地址（引擎页「手动填引擎地址」/ 没权重时填模型名）

    /// models.test → 全过才 models.set 登记来源（key 留空）；登记成功进 ready 并跑云电脑自检。key 是用户填的 http(s) 地址
    func testModel(key: String, model: String) async -> ModelTestResult {
        guard let p = pairing, let l = login else { return ModelTestResult(ok: false, checks: [], error: L("还没连上这台机器")) }
        guard let u = URL(string: key.trimmingCharacters(in: .whitespaces)), ["http", "https"].contains(u.scheme ?? ""), u.host != nil else {
            return ModelTestResult(ok: false, checks: [], error: L("找不到这个引擎的地址"))
        }
        let base = key.trimmingCharacters(in: CharacterSet(charactersIn: "/ "))
        let r: ModelTestResult
        do {
            r = Self.parseTest(try await deps.rpc(p, l, "models.test", ["base_url": base, "key": "", "model": model]))
        } catch {
            return ModelTestResult(ok: false, checks: [], error: error.localizedDescription)
        }
        guard r.ok else { return r }
        do {
            let s = try await deps.rpc(p, l, "models.set", Self.setParams(base: base, model: model))
            if s["saved"] as? Bool == false { return ModelTestResult(ok: false, checks: r.checks, error: s["error"] as? String ?? L("没能登记这个模型")) }
        } catch {
            return ModelTestResult(ok: false, checks: r.checks, error: L("测试通过了，但登记模型失败：%@", error.localizedDescription))
        }
        linkGen += 1; modelLink = .idle  // 手动接上了：还在等的那一轮不要了
        phase = .ready
        Task { [weak self] in await self?.checkBrowser() }
        return r
    }

    /// Core models.test 回 {ok, checks:[{id|name, ok, ms, detail, error, required?}], error}；required:false 的失败不算失败
    static func parseTest(_ o: [String: Any]) -> ModelTestResult {
        let raw = o["checks"] as? [[String: Any]] ?? []
        let checks = raw.map { c in
            ModelCheck(name: c["id"] as? String ?? c["name"] as? String ?? "", ok: c["ok"] as? Bool ?? false,
                       ms: c["ms"] as? Int, detail: (c["error_detail"] as? String) ?? (c["error"] as? String) ?? (c["detail"] as? String))
        }
        let required = zip(raw, checks).filter { ($0.0["required"] as? Bool) != false }.map(\.1)
        let ok = (o["ok"] as? Bool ?? false) && required.allSatisfy(\.ok)
        return ModelTestResult(ok: ok, checks: checks, error: o["error_detail"] as? String ?? o["error"] as? String)
    }

    /// models.set 参数：同 web setParams（source_id 由地址推出，key 留空）
    static func setParams(base: String, model: String) -> [String: Any] {
        let id = "own-" + base.replacingOccurrences(of: #"^https?://"#, with: "", options: .regularExpression)
            .replacingOccurrences(of: #"[^A-Za-z0-9]+"#, with: "-", options: .regularExpression)
            .trimmingCharacters(in: CharacterSet(charactersIn: "-")).lowercased()
        return ["source_id": id, "preset": "custom", "name": model, "base_url": base, "model": model, "key": ""]
    }

    // MARK: 没有模型也先进就绪页（4.1）

    /// 引擎页「先跳过」：不测模型直接进就绪页，就绪页按 models.list.usable 决定给不给入口
    func continueWithoutModel() {
        guard phase == .engines else { return }
        linkGen += 1; modelLink = .idle
        phase = .ready
        modelReady = nil
        Task { [weak self] in
            await self?.refreshModels()
            await self?.checkBrowser()
        }
    }

    private func refreshModels() async {
        guard let p = pairing, let l = login else { modelReady = false; return }
        guard let v = try? await deps.rpc(p, l, "models.list", [:]) else { modelReady = false; return }
        let r = ModelSetupEntry.read(v)
        modelReady = r.usable; shareAvailable = r.share
        canAutoSetup = v["autosetup"] != nil
    }

    func setupModel() {
        finish()
        deps.openRoute(ModelSetupEntry.hash)
    }

    // MARK: 装引擎（3.27）

    private func loadEnginePlan() async {
        enginePlan = try? await installer.enginePlan()
    }

    /// 用户点了「安装推理引擎」：在那台机器上跑 install_engine.sh --yes；装好后把 Strata 补进检测结果（running，带模型），然后等 Core 把它接上
    func installEngine() {
        if case .running = engineInstall { return }
        guard let plan = enginePlan, plan.ok else { return }
        engineInstall = .running(last: L("正在准备…"))
        // 进度回调在 Task 外面建：self 是方法的 self，不是 Task 里被弱捕获的 var
        let onLine: @Sendable (String) -> Void = { [weak self] line in
            Task { @MainActor in
                guard let self, case .running = self.engineInstall else { return }
                let t = line.trimmingCharacters(in: .whitespacesAndNewlines)
                if let p = EnginePlan.progressText(t) { self.engineInstall = .running(last: p) }
                else if !t.isEmpty, !t.hasPrefix("STEP:"), !t.hasPrefix("PROGRESS:") { self.engineInstall = .running(last: t) }
            }
        }
        Task { [weak self, installer] in
            do {
                let models = try await installer!.installEngine(onLine: onLine)
                self?.engineInstalled(models, label: plan.label)
            } catch {
                self?.engineInstall = .failed(OwnMachineInstaller.message(error))
            }
        }
    }

    func cancelEngineInstall() {
        guard case .running = engineInstall else { return }
        Task { [installer] in await installer?.cancelEngineInstall() }
    }

    private func engineInstalled(_ models: [String], label: String) {
        engineInstall = .done(models: models)
        let e = DetectEngine(kind: "strata", base_url: OwnMachineInstaller.engineBaseURL, models: models, state: "running", start_cmd: nil,
                             model_hint: models.first ?? label, auto_start: nil, auto_start_reason: nil,
                             selected_model: models.count == 1 ? models.first : nil)
        if let d = detect {
            detect = d.with(engines: d.engines.filter { $0.key != e.key } + [e], clearGuide: true)
        }
        engineStates[e.key] = .running
        linkModel()
    }

    // MARK: 云电脑自检

    private func checkBrowser() async {
        guard let p = pairing, let l = login else { browser = BrowserCheck(status: .unverified, reason: L("还没连上这台机器")); return }
        let deps = self.deps, ns = selfcheckTimeoutNs
        // BrowserSelfCheck.run 自己有 10 s 总超时；这里再兜一层，连接本身卡住也不让界面一直转
        browser = await withTaskGroup(of: BrowserCheck?.self) { g in
            g.addTask { @MainActor in await deps.browserSelfcheck(p, l) }
            g.addTask { try? await Task.sleep(nanoseconds: ns); return nil }
            let first = await g.next() ?? nil
            g.cancelAll()
            return first ?? BrowserCheck(status: .unverified, reason: L("检查超时"))
        }
    }

    // MARK: 结束

    func finish() {
        task?.cancel(); task = nil
        linkGen += 1
        Task { [installer] in await installer!.finish() }
        lastForm = nil
        deps.finishFirstRun()
    }
}
