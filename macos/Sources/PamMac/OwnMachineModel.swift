// 「用自己的机器当 Core」的非 UI 协调层：React（OwnMachine.tsx / OwnMachineSsh.tsx）经 OwnMachineSSHBridge 读这里的状态、调这里的方法。
// 模型来源由 Core 自己接（探引擎、登记、自检；docs/design/onboarding.md 3.1）：这里只促一下（models.autosetup）、等 models.list.usable，
// 客户端不再对检测到的引擎跑 models.test → models.set；手动填地址那条路还在（testModel）。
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
    /// 新脚本（detect_engines.sh）才有：有没有 内置引擎 能用的显卡（NVIDIA / AMD / Intel Arc / Apple 芯片）、厂商、是不是统一内存。老脚本只有 has_nvidia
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
    let name: String
    let ok: Bool
    let required: Bool
    let skipped: Bool
    let ms: Int?
    let detail: String?
}

struct ModelTestResult: Equatable {
    let ok: Bool
    let checks: [ModelCheck]
    let error: String?

    /// 逐项列出原因时才去重，单独显示接入结果时用完整的 error。
    var summaryError: String? {
        guard let error, !checks.contains(where: { $0.detail == error }) else { return nil }
        return error
    }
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
        let kind = o["kind"] as? String ?? ""
        let name = (o["name"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? kind
        return EngineCandidate(name: kind.lowercased() == "strata" || name.lowercased() == "strata" ? L("推理引擎") : name,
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

enum EngineInstallState: Equatable {
    case idle
    case running(last: String)   // 本地化的下载进度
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

// MARK: - 引擎显示与云电脑自检（从已退役的原生界面抽出的纯逻辑，React / 桥共用）

/// 检测结果的引导：no_weights 时给「检测到 X，但没找到模型权重」和要沿用的引擎地址
enum EnginesGuide: Equatable {
    case none
    case noEngine
    case noWeights(name: String, baseURL: String)
}

func enginesGuide(_ d: DetectResult?) -> EnginesGuide {
    switch d?.guide?.kind {
    case "no_engine": return .noEngine
    case "no_weights":
        let e = d?.engines.first(where: { !$0.base_url.isEmpty }) ?? d?.engines.first
        return .noWeights(name: engineDisplayName(e?.kind ?? "unknown"), baseURL: e?.base_url ?? "")
    default: return (d?.engines.isEmpty ?? true) ? .noEngine : .none
    }
}

/// 引擎显示名映射
func engineDisplayName(_ kind: String) -> String {
    switch kind.lowercased() {
    case "strata", "unknown": return L("推理引擎")
    case "vllm": return "vLLM"
    case "sglang": return "SGLang"
    case "ollama": return "Ollama"
    case "lmstudio": return "LM Studio"
    case "llamacpp": return "llama.cpp"
    case "tgi": return "TGI"
    default: return L("推理引擎")
    }
}

/// 引擎页「正在接上模型」一行的文案（纯函数）：name 是「引擎 · 模型」
func enginesLinkingText(_ name: String) -> String {
    name.isEmpty ? L("正在接上模型…") : L("正在接上模型（%@）…", name)
}

/// 云电脑自检客户端。session 默认 .shared：App 启动时注册了 TunnelURLProtocol（PamMacApp.swift），
/// 发往当前 Core（含名册 / 出厂入口里的地址）的 /v1/ 请求在 Noise 连上时自动走加密通道；中继地址先经 url(base:tunnelHost:) 改写。
enum BrowserSelfCheck {
    static let path = "v1/browser/selfcheck"

    static func run(base: URL, accessToken: String, session: URLSession = .shared, timeout: TimeInterval = 10) async -> BrowserCheck {
        guard let url = url(base: base, tunnelHost: Tunnel.current?.host) else {
            return BrowserCheck(status: .unverified, reason: L("还没连上这台机器"))
        }
        var req = URLRequest(url: url)
        req.httpMethod = "GET"
        req.timeoutInterval = timeout
        req.setValue("Bearer " + accessToken, forHTTPHeaderField: "Authorization")
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        // 总超时：请求和计时器赛跑，先到的为准，另一个取消
        return await withTaskGroup(of: BrowserCheck?.self) { g in
            g.addTask {
                do {
                    let (data, resp) = try await session.data(for: req)
                    return parse(status: (resp as? HTTPURLResponse)?.statusCode ?? 0, body: data)
                } catch {
                    if Task.isCancelled { return nil }
                    return BrowserCheck(status: .unverified, reason: L("连不上这台机器"))
                }
            }
            g.addTask {
                try? await Task.sleep(nanoseconds: UInt64(max(0, timeout) * 1_000_000_000))
                return Task.isCancelled ? nil : BrowserCheck(status: .unverified, reason: L("检查超时"))
            }
            var out = BrowserCheck(status: .unverified, reason: L("检查超时"))
            for await r in g { if let r { out = r; break } }
            g.cancelAll()
            return out
        }
    }

    /// 请求地址。中继地址 <relay>/h/<host_id> 不转 HTTP，只能走 Noise 里的 HTTP：TunnelURLProtocol 只认路径以 /v1/ 开头、
    /// 主机是当前隧道的请求，所以去掉 /h/<host_id> 前缀拼到中继根上，隧道收到的路径就是 /v1/browser/selfcheck。
    /// 当前没有连到这个中继的隧道时返回 nil（直连中继必然拿不到结果，直接判未验证）。
    static func url(base: URL, tunnelHost: String?) -> URL? {
        let s = base.absoluteString
        guard let r = s.range(of: #"/h/[a-z2-7]{16}/?$"#, options: .regularExpression) else { return base.appendingPathComponent(path) }
        guard let root = URL(string: String(s[..<r.lowerBound])), let h = root.host,
              h + (root.port.map { ":\($0)" } ?? "") == tunnelHost else { return nil }
        return root.appendingPathComponent(path)
    }

    /// 自检返回的 reason 可能含命令、版本或异常信息，只用已知状态和可识别的原因生成文案。
    static func parse(status code: Int, body: Data) -> BrowserCheck {
        guard code == 200 else {
            NSLog("Familiar browser self-check: HTTP %d", code)
            return BrowserCheck(status: .unverified, reason: code == 401 || code == 403
                                ? L("请重新登录后再检查") : L("暂时无法确认服务器状态，请稍后重试"))
        }
        guard let o = (try? JSONSerialization.jsonObject(with: body)) as? [String: Any],
              let s = o["status"] as? String, let status = BrowserStatus(rawValue: s) else {
            return BrowserCheck(status: .unverified, reason: L("暂时无法确认服务器状态，请稍后重试"))
        }
        let reason = o["reason"] as? String ?? ""
        switch status {
        case .ok: return BrowserCheck(status: .ok, reason: "")
        case .failed: return BrowserCheck(status: .failed, reason: L("云电脑未能启动，请检查服务器上的安装情况"))
        case .unverified:
            let message: String
            if reason.hasPrefix("正在安装云电脑") { message = L("云电脑正在安装，可以先聊天") }
            else if reason == "检查超时" || reason.hasPrefix("Chromium --version") { message = L("检查超时") }
            else { message = L("暂时无法确认服务器状态，请稍后重试") }
            return BrowserCheck(status: .unverified, reason: message)
        }
    }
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

// MARK: - 外部依赖（OwnMachineDeps.live 接 ClaimLogin.swift / OwnMachineEntry.swift 的 BrowserSelfCheck）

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
    var rpc: @MainActor (_ pairing: OwnMachinePairing, _ login: LoginResult, _ method: String, _ params: [String: Any]) async throws -> [String: Any]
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
            saveEntry: { p, l in try await MainActor.run { try OwnMachineCore.adopt(p, l) } },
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
        case .unauthorized: return Msg(L("登录码无效或已过期，请重新开始安装"))
        case .nodeTaken: return Msg(L("这台 Mac 已连接过这台 Agent Computer，请先在它的设备列表中移除旧连接"))
        case .deviceRemoved: return Msg(L("这台 Mac 已被移除，请从已登录的设备上重新添加"))
        case .clientTooOld: return Msg(L("请先更新这台 Mac 上的 Familiar 再登录"))
        case .wrongCore: return Msg(L("请先在设置的「Agent Computer」中断开原来的连接"))
        case .refused: return Msg(L("服务器拒绝了这次登录，请重新开始安装"))
        case .badResponse: return Msg(L("无法确认登录结果，请检查 Agent Computer 上的 Familiar 版本"))
        case .timeout: return Msg(L("登录超时，请稍后重试"))
        case .network: return Msg(L("连不上这台机器"))
        }
    }
    struct Msg: Error, LocalizedError { let m: String; init(_ m: String) { self.m = m }; var errorDescription: String? { m } }
}

/// 直接对新机器说话（不经 AppState 的主连接）：经中继 /h/<host_id> 开一条钉住 core_pub 的 Noise 连接
@MainActor
enum OwnMachineCore {
    static func client(_ p: OwnMachinePairing, _ l: LoginResult) async throws -> CoreClient {
        guard let pin = NoiseXX.pin(fromB64url: p.corePub) else { throw CoreError.bad(L("无法确认服务器身份，请重新连接")) }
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
    static func adopt(_ p: OwnMachinePairing, _ l: LoginResult) throws {
        let machine = AdoptedMachine(hostId: p.hostId, corePub: p.corePub, relayURL: p.relayURL, coreId: nil,
                                     adoptedAt: Date().timeIntervalSince1970 * 1000, lastOkURL: p.entryURL)
        guard AppState.shared.adoptWebSession([
            "access_token": l.access, "refresh_token": l.refresh, "expires_in": l.expiresIn, "owner_id": l.ownerID,
            "core_pub": l.corePub.isEmpty ? p.corePub : l.corePub, "host_id": p.hostId, "base": p.entryURL,
            "roster": [["core_id": p.hostId, "url": p.entryURL, "priority": -1, "kind": "relay"]],
        ], adopting: machine) else { throw CoreError.bad(L("无法保存登录信息")) }
    }
}

// MARK: - 实现

@MainActor
final class OwnMachineModel: OwnMachineHost {
    // 纯状态协调者（不依赖任何 UI 框架）；状态变化通过 onEvent 交给 OwnMachineSSHBridge 推给 React。
    private(set) var phase: OwnMachinePhase = .form { didSet { notify() } }
    private(set) var step: Int = 0 { didSet { notify() } }
    private(set) var stepState: StepState = .running { didSet { notify() } }
    private(set) var error: OwnMachineError? { didSet { notify() } }
    private(set) var detect: DetectResult? { didSet { notify() } }
    private(set) var engineStates: [String: EngineRunState] = [:] { didSet { notify() } }
    private(set) var browser: BrowserCheck? { didSet { notify() } }
    private(set) var modelReady: Bool? = true { didSet { notify() } }
    private(set) var shareAvailable = false { didSet { notify() } }
    private(set) var enginePlan: EnginePlan? { didSet { notify() } }
    private(set) var engineInstall: EngineInstallState = .idle { didSet { notify() } }
    private(set) var reconnecting = false { didSet { notify() } }
    private(set) var modelLink: ModelLinkState = .idle { didSet { notify() } }
    private(set) var canAutoSetup = false { didSet { notify() } }
    /// 中继配对好之后的在线信息（进度事件里带给 React）
    private(set) var online: OwnMachinePairing? { didSet { notify() } }
    /// 状态变化回调（OwnMachineSSHBridge 设置；测试可不设）
    var onEvent: ((OwnMachineModel) -> Void)?

    private let deps: OwnMachineDeps
    private let selfcheckTimeoutNs: UInt64
    private let linkPollNs: UInt64          // 等 Core 接上模型：多久读一次 models.list
    private let linkDeadline: TimeInterval  // 最多等多久
    private var installer: OwnMachineInstaller!
    private var lastForm: (host: String, port: Int?, user: String?, password: String)?
    var pendingDefaults: UserDefaults = .standard
    private var task: Task<Void, Never>?
    private var installGen = 0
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

    private func notify() { onEvent?(self) }

    /// 出错后能不能重试（用上次的表单）
    var canRetry: Bool { error != nil && lastForm != nil }
    /// 安装任务是否还在跑（bridge 的 busy 判定只看任务，不把“出错停留 installing”当永久占线）
    var installInProgress: Bool { task != nil }

    // MARK: 安装

    func start(host: String, port: Int?, user: String?, password: String) {
        guard phase == .form || error != nil, task == nil else { return }
        lastForm = (host, port, user, password)
        error = nil; detect = nil; engineStates = [:]; browser = nil; pairing = nil; login = nil
        online = nil
        modelReady = true; shareAvailable = false; enginePlan = nil; engineInstall = .idle
        linkGen += 1; modelLink = .idle; canAutoSetup = false
        step = 0; stepState = .running; phase = .installing
        OwnMachinePending(host: host, port: port, user: user, step: 0).save(pendingDefaults)
        installGen += 1
        let gen = installGen
        task = Task { [weak self] in
            await self?.install(host: host, port: port, user: user, password: password)
            if self?.installGen == gen { self?.task = nil }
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
    func forgetPending() { OwnMachinePending.clear(pendingDefaults); notify() }

    /// React 的 ownmachine.ssh.cancel(scope: install)：取消还没结束的安装任务（保留待续装信息）
    func cancelInstall() {
        guard phase == .installing else { return }
        installGen += 1
        task?.cancel(); task = nil
        error = OwnMachineError(code: "cancelled", message: L("已取消"))
        stepState = .error(L("已取消"))
        phase = .form
    }

    /// React 的 ownmachine.ssh.engine_plan：现场问脚本一份安装计划并更新状态
    @discardableResult
    func requestEnginePlan() async -> EnginePlan? {
        await loadEnginePlan()
        return enginePlan
    }

    private func install(host: String, port: Int?, user: String?, password: String) async {
        let p: OwnMachinePairing
        do { p = try await installer.start(host: host, port: port, user: user, password: password) }
        catch { return }  // 进度回调里已经设了 error
        guard !Task.isCancelled else { return }
        pairing = p
        // claim 首次登录、存入口：失败算 claimFailed，停在最后一步
        do {
            let l = try await deps.claimLogin(p.hostId, p.corePub, p.relayURL, p.claim)
            do { try await deps.saveEntry(p, l) }
            catch {
                if !Task.isCancelled { fail(OwnMachineError(code: "claimFailed", message: L("无法保存登录信息"))) }
                return
            }
            deps.markReachable(p.entryURL)  // claim 登录就是经这个入口连上的
            guard !Task.isCancelled else { return }
            login = l
        } catch {
            if Task.isCancelled { return }
            fail(OwnMachineError(code: "claimFailed", message: (error as? OwnMachineDeps.Pending.Msg)?.m ?? L("首次登录失败，请重新开始安装")))
            return
        }
        guard !Task.isCancelled else { return }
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
        if let o = p.online { online = o }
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
            do {
                let r = try await deps.rpc(p, l, "models.autosetup", [:])
                guard let self, self.linkGen == gen else { return }
                switch r["status"] as? String {
                case "ok", "already": break
                default: self.linkVerdict = Self.autoSetupReason(r)
                }
            } catch CoreError.remote("unknown_method", _) {
                // 旧版由安装脚本登记，仍以 models.list 为准。
                return
            } catch {
                guard let self, self.linkGen == gen else { return }
                self.linkVerdict = Self.rpcFailure(error)
            }
        }
        Task { [weak self] in
            while Date() < end {
                let v: [String: Any]
                do { v = try await deps.rpc(p, l, "models.list", [:]) }
                catch {
                    guard let self, self.linkGen == gen else { return }
                    self.modelLink = .failed(self.linkVerdict ?? Self.rpcFailure(error))
                    return
                }
                guard let self, self.linkGen == gen else { return }
                if let why = Self.listFailure(v) { self.modelLink = .failed(self.linkVerdict ?? why); return }
                if ModelSetupEntry.read(v).usable { self.linked(v); return }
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

    /// Core 给了明确可操作的失败原因就原样透传；真没给才按状态给默认说明。
    static func autoSetupReason(_ r: [String: Any]) -> String {
        if let why = concreteFailureReason(r) { return why }
        switch r["status"] as? String {
        case "none":
            if let first = (r["candidates"] as? [[String: Any]])?.first {
                return first["state"] as? String == "running" ? L("请先选择一个聊天模型") : L("请先启动推理引擎")
            }
            return L("这台机器和它的局域网里都没找到在跑的推理引擎")
        case "choose": return L("这台机器上没有在跑的推理引擎")
        default: return L("找到了推理引擎，但它没通过自检")
        }
    }

    /// 旧版可能把 HTTP 状态、内部路径或堆栈当作用户提示返回。
    private static func modelText(_ value: Any?) -> String? {
        guard let s = (value as? String)?.trimmingCharacters(in: .whitespacesAndNewlines), !s.isEmpty,
              s.range(of: #"(?i)\bHTTP(?:/\d(?:\.\d)?)?\s+\d{3}\b|(?:^|[\s（(：:])(?:/[^\s/]|[a-z]:[\\/])|Traceback|[\r\n]"#,
                      options: .regularExpression) == nil else { return nil }
        return s
    }

    private static func rpcFailure(_ error: Error, fallback: String = L("连不上这台机器")) -> String {
        switch error {
        case CoreError.remote("unknown_method", _): return L("当前版本不支持这个操作")
        case CoreError.remote(_, let message): return modelText(message) ?? error.localizedDescription
        case CoreError.bad(let message) where !["closed", "login", "cancelled"].contains(message):
            return modelText(message) ?? fallback
        default:
            if let message = modelText((error as NSError).userInfo[NSLocalizedDescriptionKey]) { return message }
            if error is URLError { return fallback }
            return modelText((error as? LocalizedError)?.errorDescription) ?? fallback
        }
    }

    private static func listFailure(_ v: [String: Any]) -> String? {
        if v["ok"] as? Bool != false, ModelSetupEntry.read(v).usable { return nil }
        if let why = concreteFailureReason(v) { return why }
        if v["ok"] as? Bool == false || (v["usable"] as? Bool == nil && v["sources"] as? [[String: Any]] == nil) {
            return L("连不上这台机器")
        }
        return nil
    }

    private static func modelChecks(_ r: [String: Any]) -> [[String: Any]] {
        let test = r["test"] as? [String: Any]
        return (r["checks"] as? [[String: Any]] ?? []) + (test?["checks"] as? [[String: Any]] ?? [])
    }

    private static func checkReason(_ c: [String: Any]) -> String? {
        [c["detail"], c["error"], c["reason"]].compactMap(modelText)
            .first { !["未通过", "未执行", "Failed", "Skipped"].contains($0) }
    }

    static func concreteFailureReason(_ r: [String: Any]) -> String? {
        let test = r["test"] as? [String: Any]
        let failed = modelChecks(r).filter { $0["ok"] as? Bool != true && $0["state"] as? String != "skipped" }
        let required = failed.filter { $0["required"] as? Bool != false }
        if let why = required.compactMap(checkReason).first { return why }
        let optional = failed.filter { $0["required"] as? Bool == false }.compactMap(checkReason)
        for value in [r["error"], r["reason"], test?["error"], test?["reason"]] {
            if let why = modelText(value), !optional.contains(why) { return why }
        }
        let candidates = (r["candidates"] as? [[String: Any]]) ?? []
        return candidates.compactMap { modelText($0["error"]) ?? modelText($0["note"]) ?? modelText($0["detail"]) }
            .first { !optional.contains($0) }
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
            case .failure(let error): self.modelLink = .failed(Self.rpcFailure(error))
            case .success(let o):
                // choose 也带本机自检失败或未启动的引擎，只有局域网候选能在此确认接入。
                let cands = (o["candidates"] as? [[String: Any]] ?? [])
                    .filter { $0["where"] as? String != "local" && ($0["state"] as? String ?? "running") == "running" }
                    .compactMap(EngineCandidate.parse)
                switch o["status"] as? String {
                case "ok", "already": self.modelReady = nil; await self.refreshModels()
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
            case .failure(let error): self.modelLink = .failed(Self.rpcFailure(error))
            case .success(let o):
                if o["saved"] as? Bool == true { self.modelReady = nil; await self.refreshModels() }
                else if let why = Self.concreteFailureReason(o) {
                    self.modelLink = .failed(why)
                } else {
                    switch o["reason_code"] as? String {
                    case "engine_not_found", "engine_mismatch", "ambiguous_target": self.modelLink = .failed(L("请重新查找推理引擎"))
                    case "no_chat_model", "model_not_found": self.modelLink = .failed(L("请先选择一个聊天模型"))
                    default: self.modelLink = .failed(L("这个引擎没通过自检"))
                    }
                }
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
            return ModelTestResult(ok: false, checks: [], error: Self.rpcFailure(error, fallback: L("无法测试模型，请检查连接后重试")))
        }
        guard r.ok else { return r }
        do {
            let s = try await deps.rpc(p, l, "models.set", Self.setParams(base: base, model: model))
            if s["saved"] as? Bool == false {
                return ModelTestResult(ok: false, checks: r.checks, error: Self.concreteFailureReason(s) ?? L("测试通过，但未能保存模型设置"))
            }
        } catch {
            return ModelTestResult(ok: false, checks: r.checks, error: Self.rpcFailure(error, fallback: L("测试通过，但未能保存模型设置")))
        }
        linkGen += 1; modelLink = .idle  // 手动接上了：还在等的那一轮不要了
        phase = .ready
        Task { [weak self] in await self?.checkBrowser() }
        return r
    }

    /// Core models.test 回 {ok, checks:[{id|name, ok, ms, detail, error, required?}], error}；required:false 的失败不算失败
    static func parseTest(_ o: [String: Any]) -> ModelTestResult {
        let checks = modelChecks(o).map { c in
            let name: String
            switch (c["id"] ?? c["name"]) as? String {
            case "reply": name = L("普通回复")
            case "tools": name = L("工具调用")
            case "json_schema": name = L("结构化回复")
            case "vision": name = L("图片识别")
            default: name = L("模型检查")
            }
            let passed = c["ok"] as? Bool ?? false
            let skipped = c["state"] as? String == "skipped"
            let detail = checkReason(c) ?? (skipped ? L("未执行") : L("未通过"))
            return ModelCheck(name: name, ok: passed, required: c["required"] as? Bool != false,
                              skipped: skipped, ms: c["ms"] as? Int, detail: passed ? nil : detail)
        }
        let ok = o["ok"] as? Bool == true && checks.allSatisfy { !$0.required || $0.ok }
        let error: String? = ok ? nil : (concreteFailureReason(o) ?? L("无法测试模型，请检查连接后重试"))
        return ModelTestResult(ok: ok, checks: checks, error: error)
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
        modelReady = nil
        phase = .ready
        Task { [weak self] in
            await self?.refreshModels()
            await self?.checkBrowser()
        }
    }

    func refreshModels() async {
        guard let p = pairing, let l = login else { modelLink = .failed(L("还没连上这台机器")); return }
        let gen = linkGen
        let v: [String: Any]
        do { v = try await deps.rpc(p, l, "models.list", [:]) }
        catch {
            guard linkGen == gen else { return }
            modelLink = .failed(Self.rpcFailure(error))
            return
        }
        guard linkGen == gen else { return }
        if let why = Self.listFailure(v) { modelLink = .failed(why); return }
        let r = ModelSetupEntry.read(v)
        shareAvailable = r.share
        canAutoSetup = v["autosetup"] != nil
        modelReady = r.usable
        modelLink = .idle
    }

    func setupModel() {
        finish()
        deps.openRoute(ModelSetupEntry.hash)
    }

    // MARK: 装引擎（3.27）

    func loadEnginePlan() async {
        enginePlan = try? await installer.enginePlan()
    }

    /// 用户点了「安装推理引擎」：在那台机器上跑 install_engine.sh --yes；装好后把 内置引擎 补进检测结果（running，带模型），然后等 Core 把它接上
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
            }
        }
        Task { [weak self, installer] in
            do {
                let models = try await installer!.installEngine(onLine: onLine)
                self?.engineInstalled(models, label: plan.label)
            } catch is CancellationError {
                self?.engineInstall = .idle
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
        installGen += 1
        task?.cancel(); task = nil
        linkGen += 1
        Task { [installer] in await installer!.finish() }
        lastForm = nil
        deps.finishFirstRun()
    }
}
