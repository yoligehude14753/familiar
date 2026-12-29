// 原生层到 Agent Core 的一条连接：HTTP 免口令登录/刷新 + WebSocket（proto/CONTRACT.md）。
// 负责 hello/last_seq 补推、存活检测（任何入站帧都算存活；空闲 25 s 发 ping、等回音 10 s；网络路径变化 / 唤醒 / 刚被挂起过立刻探一次、等 5 s；
// 判定在 EntryHealth.swift 的 PingLiveness，docs/archive/network-optimization.md §2.3）、req/res、node.register、执行 invoke 并回 client.invoke.result。
// 重连与主备/本地切换由 AppState 决定，这里只报告断开。
import CoreGraphics
import CryptoKit
import Foundation

struct AuthResult {
    var access: String
    var refresh: String
    var expiresIn: Int
    var roster: [RosterEntry]
    var ownerID: String
    var corePub: String = ""  // Core 的 Noise 静态公钥（base64url），连 /v1/noise 时钉住
    var hostID: String = ""   // 这台 Familiar 的身份（登录响应 host_id）：和设备绑定的核对（LocalBinding.swift）
    var deviceSecret: String = ""  // 这台设备的长期凭据（pds_…）：刷新令牌也过期时用它自己回来（契约 2 的 4401 回退）
}

enum CoreError: Error, LocalizedError {
    case http(Int, String)
    case bad(String)
    case remote(String, String)
    case deviceRemoved                       // login / refresh 403 device_removed（settings-devices §7.3-7.4）
    case lanOnly                             // 403 lan_only：这台 Familiar 只允许局域网连接，公网入口一律拒
    case tooMany                             // 429：登录申请 / 口令尝试太频繁，等一会儿
    case wrongCore(String)                   // 409 wrong_core：这台设备加入的不是这台 Familiar（参数是它的 host_id，可能为空）
    case notPrimary(CoreTopology)
    case nodeTaken                           // 409 node_taken：Core 上这个 node_id 还登录着，且不认「替换申请」（老 Core）或设备类型对不上
    /// 403 device_limit：这台 Familiar 已经到 16 台设备上限（跨路契约第 1 条）。
    /// **单独一个 case，不并进 .http(403, …)**：AppState.refresh 里 `catch CoreError.http(code) where code == 401 || 403`
    /// 会把 403 当「令牌作废」清掉会话，而设备上限跟令牌好坏毫无关系——那样用户每被挡一次就掉一次登录。
    /// 这里让它落到通用分支（= 这次没结论、保留令牌、稍后再试），提示文案由前端 / 关于页说。
    case deviceLimit
    var errorDescription: String? {
        switch self {
        case .http(401, _), .remote("unauthorized", _), .remote("token_expired", _),
             .remote("token_revoked", _), .remote("token_invalid", _): return L("请重新登录 Familiar。")
        case .http(403, _), .remote("forbidden", _), .remote("denied", _): return L("你没有执行这项操作的权限。")
        case .http(429, _), .remote("too_many", _), .tooMany: return L("请求过于频繁，请稍后重试。")
        case .remote("timeout", _): return L("请求超时")
        case .remote("too_large", _): return L("数据量太大，请减少内容后重试。")
        case .remote("text_too_long", _): return L("消息太长，请把内容存成文件，用附件发送。")
        case .remote("backup_failed", _): return L("自动备份失败，操作未开始。请先导出数据再重试。")
        case .remote("rolled_back", _): return L("操作未完成，数据已恢复到操作前的状态。")
        case .remote("disk_full", _): return L("Agent Computer 的磁盘空间不足，请腾出空间后重试。")
        case .remote("cancelled", _), .bad("cancelled"): return L("请求已取消")
        case .http, .remote: return L("Agent Computer 暂时无法完成请求，请稍后重试。")
        case .bad("closed"): return L("连接已关闭")
        case .bad("login"): return L("登录未完成，请重新登录。")
        case .bad(let detail):
            // 本机安装和连接也用 bad 传递已翻译的提示。只显示能与本地文案完全匹配的内容。
            if let message = Self.localMessages.first(where: { $0 == detail }) { return message }
            if let digits = detail.split(whereSeparator: { !$0.isNumber }).first, let seconds = Int(digits) {
                for failure in [CoreBootDiagnosis.Failure.notReady, .timeout] {
                    let message = CoreBootDiagnosis.message(failure, seconds: seconds)
                    if detail == message { return message }
                }
            }
            NSLog("Core request failed: %@", detail)
            return L("请求未完成，请重试。")
        case .deviceRemoved: return L("这台 Mac 已被移除，请从已登录的设备上重新添加")
        case .lanOnly: return L("请连接到 Agent Computer 所在的局域网。")
        case .wrongCore: return L("连接的 Agent Computer 与预期不符，请核对后重试。")
        case .notPrimary: return L("Agent Computer 正在切换，请稍后重试。")
        case .nodeTaken: return L("这台 Mac 已连接过这台 Agent Computer，请先在它的设备列表中移除旧连接")
        case .deviceLimit: return L("已达到设备数量上限，请先移除一台设备。")
        }
    }

    private static let localMessages = [
        L("请求超时"), L("连接已断开"), L("连接已关闭"), L("请检查 Agent Computer 的地址。"),
        L("登录未完成，请重新登录。"), L("无法保存登录信息"), L("无法确认服务器身份，请重新连接"),
        L("未能连接这台 Mac 上的 Familiar，请重试。"), L("请先退出这台 Mac 上另一个正在运行的 Familiar，再重试。"),
        L("安装文件不完整，请重新安装 Familiar。"), L("未能安装 Familiar，请重试。"),
        CoreBootDiagnosis.message(.portBusy, seconds: 0), CoreBootDiagnosis.message(.serviceDown, seconds: 0),
        L("未能建立文件传输连接，请重试。"), L("无法连接到 Agent Computer，请检查网络后重试。"),
        L("这台 Mac 暂时无法执行任务。"), L("任务已中断。"), L("数据量太大，请减少内容后重试。"),
    ]
}

extension CoreError {
    /// Core 回的三个「可以稍后重试」的错误码（proto/CONTRACT.md 通用错误，M58）：方法超时、回包过大、连接 / 方法过载。
    /// 当「暂时不可用」处理（下一轮照常重试、不记成失败也不退避暂停），不当普通失败；用户可见的显示在网页里（web/src/lib/errors.ts，现有的通用状态），这里不写文案。
    static let retryLaterCodes: Set<String> = ["timeout", "too_large", "overloaded"]

    /// Core 在 res 帧里回的「稍后再试」（本地等超时是 .bad，不算）
    var isRetryLater: Bool {
        if case .remote(let code, _) = self { return Self.retryLaterCodes.contains(code) }
        return false
    }

    /// 纯读请求：遇到「稍后再试」自动重试一次（带退避）；写类绝不自动重试（第一次可能已经做了一半）
    static func isReadMethod(_ method: String) -> Bool {
        method.hasSuffix(".list") || method.hasSuffix(".get") || ["chat.history", "chat.unread_count", "core.status", "background.status"].contains(method)
    }
    static let retryLaterBackoff: TimeInterval = 0.8
}

/// 统一原生传输桥的 HTTP 请求 / 响应（ShellTransportBridge、FileOpen 和 Mac 原生侧共用）。
/// 鉴权头由 CoreClient 按当前原生会话补齐，调用方（网页）只给路径、方法和非敏感头。
struct CoreHTTPRequest {
    var method: String = "GET"
    var path: String
    var headers: [String: String] = [:]
    var body: Data? = nil
    var auth: String = "session"
    var timeout: TimeInterval = 30
    var progress: ((Double) -> Void)? = nil

    init(method: String = "GET", path: String, headers: [String: String] = [:], body: Data? = nil,
         auth: String = "session", timeout: TimeInterval = 30, progress: ((Double) -> Void)? = nil) {
        self.method = method
        self.path = path
        self.headers = headers
        self.body = body
        self.auth = auth
        self.timeout = timeout
        self.progress = progress
    }
}

struct CoreHTTPResponse {
    var status: Int
    var headers: [String: String]
    var body: Data
    var expectedBytes: Int64 = -1
    /// 带进度下载时落到临时文件，避免把大文件整份读进内存（FileOpen 再 move/rename 进缓存）。
    var fileURL: URL? = nil

    init(status: Int, headers: [String: String], body: Data = Data(), expectedBytes: Int64 = -1, fileURL: URL? = nil) {
        self.status = status
        self.headers = headers
        self.body = body
        self.expectedBytes = expectedBytes
        self.fileURL = fileURL
    }

    var isOK: Bool { (200..<300).contains(status) }
}

enum CoreHTTPError: Error, Equatable {
    case status(Int)
    case size
    case network
    case cancelled
    case offline
    case other(String)

    var code: String {
        switch self {
        case .status(let s): return "http_\(s)"
        case .size: return "size"
        case .network: return "network"
        case .cancelled: return "cancelled"
        case .offline: return "offline"
        case .other: return "error"
        }
    }
    var message: String {
        switch self {
        case .status(404): return L("文件已不存在。")
        case .status(let s): return CoreError.http(s, "").localizedDescription
        case .size: return L("文件下载不完整，请重试。")
        case .network: return L("网络请求失败")
        case .cancelled: return L("请求已取消")
        case .offline: return L("连接已断开")
        case .other(L("地址不对")), .other("origin_not_allowed"): return L("地址不对")
        case .other: return L("无法传输文件，请重试。")
        }
    }
}

enum CoreHTTP {
    static func post(_ base: String, _ path: String, _ body: [String: Any], timeout: TimeInterval = 10) async throws -> [String: Any] {
        guard let url = URL(string: base + path) else { throw CoreError.bad(L("请检查 Agent Computer 的地址。")) }
        var req = URLRequest(url: url, timeoutInterval: timeout)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        // 本机核（回环 + 本机核端口）要带 core.json 里的本机回环口令（B1 Mac / 契约第 1 条）；
        // 中继 / 公网 / 局域网入口一律不带——那是另一台机器，口令没有意义也不该离开这台机器
        LocalAuth.apply(&req, base: base)
        req.httpBody = try JSONSerialization.data(withJSONObject: body)
        let (data, resp) = try await URLSession.shared.data(for: req)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] ?? [:]
        let errCode = (obj["error"] as? [String: Any])?["code"] as? String
        if code == 403, errCode == "device_limit" { throw CoreError.deviceLimit }   // 设备上限：绝不清会话
        if code == 403, errCode == "device_removed" { throw CoreError.deviceRemoved }
        if code == 403, errCode == "lan_only" { throw CoreError.lanOnly }
        if code == 429 { throw CoreError.tooMany }
        if code == 409, errCode == "wrong_core" { throw CoreError.wrongCore((obj["error"] as? [String: Any])?["host_id"] as? String ?? "") }
        if code == 409, errCode == "node_taken" { throw CoreError.nodeTaken }
        if code == 503, CoreTopology.isNotPrimary(obj) { throw CoreError.notPrimary(CoreTopology(obj)) }
        guard code == 200 else { throw CoreError.http(code, String(data: data, encoding: .utf8) ?? "") }
        return obj
    }

    /// health 的 200 只代表进程存活；standby / draining 不等于能接会话。
    static func health(_ base: String, timeout: TimeInterval? = nil) async -> CoreHealth? {
        guard let url = URL(string: base + "/v1/health") else { return nil }
        var req = URLRequest(url: url, timeoutInterval: timeout ?? RouteStats.probeTimeout(base))
        LocalAuth.apply(&req, base: base)   // 本机核要本机回环口令（Core 还没写完 core.json 时不带：那时也还没就绪）
        guard let (data, resp) = try? await URLSession.shared.data(for: req), (resp as? HTTPURLResponse)?.statusCode == 200,
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
        return CoreHealth(obj)
    }

    static func healthy(_ base: String, timeout: TimeInterval? = nil) async -> Bool {
        await health(base, timeout: timeout)?.serving == true
    }

    /// 独立的可信回环控制入口：不会经当前云端 Noise 隧道，3 s 内返回交接结果。
    static func desktop(_ method: String, _ params: [String: Any] = [:], base: String = Store.localURL) async throws -> [String: Any] {
        try await DesktopControl.call(method, params: params, base: base)
    }

    static func parseAuth(_ o: [String: Any]) throws -> AuthResult {
        // 空串和缺失同样不可接受：空令牌一旦落盘会把有效的 session.json 覆写成无令牌文件。
        guard let a = o["access_token"] as? String, !a.isEmpty,
              let r = o["refresh_token"] as? String, !r.isEmpty else {
            throw CoreError.bad(L("登录未完成，请重新登录。"))
        }
        let roster = (o["roster"] as? [[String: Any]] ?? []).compactMap { e -> RosterEntry? in
            guard let id = e["core_id"] as? String, let u = e["url"] as? String else { return nil }
            return RosterEntry(core_id: id, url: u, priority: e["priority"] as? Int ?? 9, kind: e["kind"] as? String)
        }
        return AuthResult(access: a, refresh: r, expiresIn: o["expires_in"] as? Int ?? 3600, roster: roster,
                          ownerID: o["owner_id"] as? String ?? "", corePub: o["core_pub"] as? String ?? "", hostID: o["host_id"] as? String ?? "",
                          deviceSecret: o["device_secret"] as? String ?? "")
    }

    /// 登录 / 刷新 / 申请带上设备绑定的 host_id（没绑定不带）：Core 不是这台就回 409 wrong_core，不签令牌
    static func withBound(_ body: [String: Any], bound: String = Store.boundHost) -> [String: Any] {
        var b = body
        if !bound.isEmpty { b["bound"] = bound }
        return b
    }

    /// 设备登录（proto/CONTRACT.md）：本机回环靠 [auth] auto_login 免登录直接签发；公网 / 局域网入口一律 401 / 503，
    /// 那边的设备要么手里有刷新令牌，要么用加入链接重新加入。
    /// rejoin：被移除后用户点了「重新连接」，Core 清掉移除标记后照常签发（settings-devices §7.4）
    static func login(_ base: String, rejoin: Bool = false, nodeID: String = Store.nodeID, bound: String = Store.boundHost) async throws -> AuthResult {
        var body: [String: Any] = [
            "node_id": nodeID,
            "platform": "macos", "display_name": Store.displayName,
            "device_family": "computer",  // 设备页：电脑（settings-devices §8.2）
        ]
        if rejoin { body["rejoin"] = true }
        return try parseAuth(await post(base, "/v1/auth/login", withBound(body, bound: bound)))
    }

    /// 验证新本机核时不用旧主机的绑定、游标、拓扑或连接回调。普通登录和试连共用本机口令。
    @MainActor
    static func verifyLocalSession(_ auth: AuthResult, url: String, nodeID: String) async throws {
        guard LocalAuth.isLocalCore(url), let ws = ClaimLogin.noiseURL(base: url),
              !auth.access.isEmpty, !auth.refresh.isEmpty, Binding.valid(auth.hostID), !auth.corePub.isEmpty,
              ShellBinding.matchesLocalIdentity(in: SoloCore.dataURL, host: auth.hostID, corePub: auth.corePub) else {
            throw CoreError.wrongCore(auth.hostID)
        }
        let request = LocalAuth.apply(URLRequest(url: ws), base: url)
        let transport = WebSocketClaimTransport(task: SslipHost.webSocketTask(request, base: url))
        var hello = CoreClient.readerHello(nodeID: nodeID, lastSeq: 0)
        hello["access_token"] = auth.access
        hello["bound"] = auth.hostID
        let reply: [String: Any]
        do {
            reply = try await ClaimLogin.handshake(corePub: auth.corePub, hello: hello, transport: transport,
                                                   timeout: CoreClient.helloTimeout(url))
        } catch let error as ClaimLoginError {
            NSLog("Local verification failed: %@", error.code)
            throw CoreError.bad(L("未能连接这台 Mac 上的 Familiar，请重试。"))
        }
        guard reply["host_id"] as? String == auth.hostID, reply["core_id"] as? String == SoloIdentity.nodeID,
              ["primary", "local", "hybrid"].contains(reply["role"] as? String ?? ""),
              (reply["proto"] as? Int ?? 0) >= CoreClient.minCoreProto else { throw CoreError.wrongCore(auth.hostID) }
    }

    static func refresh(_ base: String, token: String) async throws -> AuthResult {
        try parseAuth(await post(base, "/v1/auth/refresh", withBound(["refresh_token": token, "node_id": Store.nodeID])))
    }
}

/// hello 里用哪种凭据换令牌（契约 2）：
///   access  常态：手里有访问令牌；
///   refresh 只走中继（中继不转 HTTP）或 HTTP /v1/auth/refresh 打不通：hello 带 refresh_token，**不带 access_token**；
///   secret  refresh_token 也过期 / 上次旋转的回包丢在路上（Core 回 4401）：再用这台设备的长期凭据握一次
enum HelloAuth: Equatable {
    case access(String)
    case refresh(String)
    case secret(String)

    /// 只有“换令牌”的那种才需要 Core 回来发新会话；access 是常态
    var needsRefresh: Bool { if case .access = self { return false }; return true }

    /// 把凭据写进 hello 帧（契约 2）：换令牌的两种额外带显示名 / 设备类型（Core 据此把这台设备登记到设备页），
    /// 且**不带 access_token**——一帧里只有一种凭据
    func apply(to hello: inout [String: Any], displayName: String) {
        switch self {
        case .access(let t):
            hello["access_token"] = t
        case .refresh(let t):
            hello["refresh_token"] = t
            hello["display_name"] = displayName
            hello["device_family"] = "computer"
        case .secret(let s):
            hello["device_secret"] = s
            hello["display_name"] = displayName
            hello["device_family"] = "computer"
        }
    }
}

@MainActor
final class CoreClient {
    let entry: RosterEntry
    /// 统一原生传输桥（WebView / AppState 共用）；nil 时只作为原生直接连接（冒烟 / 离线脚本）。
    weak var transport: ShellTransportBridge?
    /// 最近一次 hello_ok 原文：只有 AppState 在入口竞速中胜出并提交为当前连接后，才取它发布 transport.hello。
    private(set) var helloFrame: [String: Any]?
    /// 这条连接 hello 用的凭据（收到 hello_ok.auth 后换成新访问令牌；4401 时换成设备凭据）
    private var helloAuth: HelloAuth
    /// 换刷新令牌时一次性回退用的设备凭据（AppState 从钥匙串读出来传进来；没有就不回退）
    private let fallbackSecret: String?
    private var usedSecretFallback = false
    /// hello_ok.auth：这条连接是用刷新令牌 / 设备凭据换进来的，Core 当场发了新会话（AppState 收下并落盘后连接照旧不动）
    private(set) var auth: [String: Any]?
    /// socket 代次：4401 回退时同一时间窗内有两条 WS（旧的那条正在被取消），老 socket 的收帧结果按代次丢掉
    private var generation = 0
    private var task: URLSessionWebSocketTask?
    private var pending: [String: CheckedContinuation<[String: Any], Error>] = [:]
    private var nextID = 0
    private var agentWorker: MacAgentWorker?
    private var workerRestartPending = false
    private var workerMappingsObserver: NSObjectProtocol?
    private var lastPong = Date()          // 最近一次入站帧
    private var probeNow = false
    private var pingAt: Date?
    private var pinger: Task<Void, Never>?
    private var closed = false
    private var awake: NSObjectProtocol?   // beginActivity 的凭据，断开时交还
    /// 收到过 hello_ok
    private var ready = false
    /// 这条连接上收到过 res（线路验证过能往返）：没收到过的连接上，首批请求发出 FirstReply.wait 内没有任何入站帧就让存活检测马上探一次
    private var replied = false
    var isOpen: Bool { !closed }
    /// hello_ok 回的 core_id（没回时用名册条目的）：Mac 上留着没送出去的命令结果只补交给同一个 Core
    private(set) var coreID: String

    var onReady: ((String) -> Void)?          // hello_ok，参数 core_id
    /// 最近一次 hello_ok.seq（连上那一刻 Core 的最大 seq）：seq 不大于它的事件是重连补推来的（PushGate.replaySkips）；onReady 之前设好
    private(set) var helloSeq = 0
    var onEvent: ((String, [String: Any]) -> Void)?
    /// 顶层业务推送帧（stream.frame / stream.snapshot / voice.transcript / voice.error 及未来新增 type）：
    /// 不落事件表、无 seq，原样转给 Web
    var onFrame: (([String: Any]) -> Void)?
    var onClose: ((DisconnectReason) -> Void)?   // 断开原因（枚举，DisconnectReason.swift）
    var onTopology: ((CoreTopology) -> Void)?
    var onPong: ((TimeInterval?) -> Void)?    // 心跳回音，参数是往返时间（AppState 记进 RouteStats）

    /// pin = Core 的 Noise 静态公钥：有就走 /v1/noise 加密通道并钉住；没有（老 Core）才走明文 /v1/ws
    private let pin: Data?
    private var noiseTx: NoiseXX.CipherState?
    private var noiseRx: NoiseXX.CipherState?
    private var noiseBuf = Data()

    init(entry: RosterEntry, hello: HelloAuth, pin: Data? = nil, fallbackSecret: String? = nil,
         transport: ShellTransportBridge? = nil) {
        self.entry = entry
        self.helloAuth = hello
        self.pin = pin
        self.fallbackSecret = fallbackSecret
        self.transport = transport
        self.coreID = entry.core_id
        workerMappingsObserver = NotificationCenter.default.addObserver(
            forName: AgentProjectDirectoryMappings.changedNote, object: nil, queue: .main
        ) { [weak self] _ in
            Task { @MainActor in self?.restartAgentWorkerForProjectMappings() }
        }
    }

    /// 常态连接：手里有访问令牌（手机 / 网页同一条路；只有选路循环那条主连接会用刷新令牌换，见 HelloAuth）
    convenience init(entry: RosterEntry, accessToken: String, pin: Data? = nil) {
        self.init(entry: entry, hello: .access(accessToken), pin: pin)
    }

    /// 当前这条原生连接手里的访问令牌（HTTP 用；中继 / Noise 握手后替换成 Core 下发的新令牌）。
    var currentAccessToken: String? {
        if case .access(let t) = helloAuth, !t.isEmpty { return t }
        return nil
    }

    /// 原生刷新 / 页面回传带来了新的访问令牌：同步到这条连接的 HTTP 鉴权。
    /// hello_ok 之前的 .refresh/.secret 握手凭据不被覆盖，等 Core 在 hello_ok.auth 里发新令牌。
    func updateAccessToken(_ token: String) {
        guard !token.isEmpty else { return }
        if case .access = helloAuth {
            helloAuth = .access(token)
        } else if ready {
            helloAuth = .access(token)
        }
    }

    /// 传输桥状态快照（只含连接 / 路由信息，绝不含令牌原文）。
    var transportSnapshot: [String: Any] {
        let state: String
        if closed { state = "idle" }
        else if ready { state = "connected" }
        else { state = "connecting" }
        var out: [String: Any] = [
            "core_id": coreID,
            "base": entry.url,
            "state": state,
            "via": entry.url,
            "via_relay": RosterEntry.isRelay(entry.url),
            "uses_relay_http": Tunnel.current != nil && RosterEntry.isRelay(entry.url),
            "http_base": entry.url,
            "seq": Store.lastSeq,
        ]
        if ready { out["ready"] = true }
        out["has_token"] = currentAccessToken != nil
        return out
    }

    /// Core 在网页登记渲染能力前就开始补推，reader 必须在握手时声明按需加载。
    static func readerHello(nodeID: String, lastSeq: Int) -> [String: Any] {
        ["type": "hello", "node_id": nodeID, "platform": "macos", "last_seq": lastSeq,
         "proto": proto, "connection_role": "reader", "stream_modes": ["v2"], "lazy_widget_html": true]
    }

    /// build / route / tz（proto/CONTRACT.md「WebSocket 帧」）：CFBundleVersion、这次连上的路线和设备时区；没有就不带，老 Core 忽略
    /// proto：协议版本（proto/CONTRACT.md「协议版本」，同 web net.ts PROTO）；epoch：上次 hello_ok 的数据纪元
    private var hello: [String: Any] {
        var h = Self.readerHello(nodeID: Store.nodeID, lastSeq: Store.lastSeq)
        helloAuth.apply(to: &h, displayName: Store.displayName)
        if !Store.dataEpoch.isEmpty { h["epoch"] = Store.dataEpoch }
        if !Store.boundHost.isEmpty { h["bound"] = Store.boundHost }  // 设备加入的那台 Familiar：不是这台 Core 回 wrong_core（4412）
        if let b = Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String, !b.isEmpty { h["build"] = b }
        if let r = route { h["route"] = r }
        let tz = TimeZone.current.identifier
        if !tz.isEmpty { h["tz"] = tz }  // 设备时区：Core 按它判所在地（CONTRACT「WebSocket 帧」hello.tz）
        return h
    }

    /// hello.route：本机核 local；其余用名册条目的 kind（Core 配置给出）；没给 kind 时按 urlKind 的通用规则兜底
    private var route: String? {
        if entry.isLocal { return "local" }
        if let k = entry.kind, ["lan", "tailscale", "public", "relay", "local"].contains(k) { return k }
        return Self.urlKind(entry.url)
    }

    /// 同 Core auth.url_kind / web urlKind：中继路径 relay；IP 按网段；域名 https → public、http → lan。不认具体主机
    nonisolated static func urlKind(_ u: String) -> String? {
        if u.range(of: #"/h/[a-z2-7]{16}/?$"#, options: .regularExpression) != nil { return "relay" }
        guard let c = URLComponents(string: u), let host = c.host?.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: "[]")) else { return nil }
        if host == "localhost" || host == "::1" || host.hasPrefix("127.") { return "local" }
        let p = host.split(separator: ".", omittingEmptySubsequences: false).map { Int($0) }
        if p.count == 4, let a = p[0], let b = p[1], p[2] != nil, p[3] != nil {
            if a == 100 && (64..<128).contains(b) { return "tailscale" }
            return a == 10 || (a == 172 && (16..<32).contains(b)) || (a == 192 && b == 168) || (a == 169 && b == 254) ? "lan" : "public"
        }
        if host.contains(":") { return host.hasPrefix("fc") || host.hasPrefix("fd") || host.hasPrefix("fe80") ? "lan" : "public" }
        return c.scheme == "https" ? "public" : "lan"
    }

    func connect() {
        openSocket()
        // 对端不应答（TCP / TLS / Noise 握手挂住）时收帧回调可能永远不来：限时没 hello_ok 就按这次连不上处理（同 web helloTimeoutFor、Android helloTimeoutMs）
        let limit = Self.helloTimeout(entry.url)
        Task { [weak self] in
            try? await Task.sleep(nanoseconds: UInt64(limit * 1_000_000_000))
            guard let self, !self.ready, !self.closed else { return }
            self.finish(.helloTimeout)
        }
    }

    private func openSocket() {
        var s = entry.url
        if s.hasPrefix("https://") { s = "wss://" + s.dropFirst(8) } else if s.hasPrefix("http://") { s = "ws://" + s.dropFirst(7) }
        guard let url = URL(string: s + (pin == nil ? "/v1/ws" : "/v1/noise")) else { finish(.failure(L("地址不对"))); return }
        // *.sslip.io 本地解析、绕过 fake-IP（SslipDns.swift）；本机核的握手带本机回环口令（B1 Mac / 契约第 1 条）
        let t = SslipHost.webSocketTask(LocalAuth.apply(URLRequest(url: url), base: entry.url), base: entry.url)
        task = t
        generation += 1
        let gen = generation
        // 连着 Core 的这段时间不让系统对 App 做 App Nap：窗口不在前台时计时器和网络会被压低优先级，心跳、收命令都跟着变慢。不拦系统空闲睡眠
        if awake == nil { awake = ProcessInfo.processInfo.beginActivity(options: .userInitiatedAllowingIdleSystemSleep, reason: "connected to Familiar as a device node") }
        t.resume()
        if let pin { Task { await self.noiseHandshake(t, pin, gen) }; return }
        send(hello)
        receiveLoop(gen)
    }

    /// msg1 → 读 msg2、钉公钥（对不上不发 msg3）→ msg3 带 hello → 之后进普通收帧循环
    private func noiseHandshake(_ t: URLSessionWebSocketTask, _ pin: Data, _ gen: Int) async {
        let hs = NoiseXX.Handshake(initiator: true, s: Curve25519.KeyAgreement.PrivateKey())
        do {
            try await t.send(.data(try hs.write()))
            guard case .data(let m2) = try await t.receive() else { throw NoiseError.state }
            _ = try hs.read(m2)
            guard gen == generation else { return }  // 握手期间已经换过 socket（4401 回退）：这条当没发生
            guard hs.rs == pin else { t.cancel(with: .normalClosure, reason: nil); finish(.pinMismatch); return }
            let h = try JSONSerialization.data(withJSONObject: hello)
            try await t.send(.data(try hs.write(h)))
            (noiseTx, noiseRx) = hs.split()
            receiveLoop(gen)
        } catch {
            NSLog("Noise handshake failed: %@", String(describing: error))
            finish(.failure(L("未能建立安全连接，请重试。")))
        }
    }

    /// 契约 2：hello 带 refresh_token 被 4401 打回（刷新令牌也过期，或上一次旋转的回包丢在路上）→ 换设备凭据再握一次。
    /// 只在还留着一张设备凭据（同一份钥匙串里的 pds_…）时回退一次，不来回换
    private func retryWithSecret(_ secret: String) {
        guard !closed, !usedSecretFallback else { return }
        usedSecretFallback = true
        helloAuth = .secret(secret)
        ready = false
        helloFrame = nil
        noiseTx = nil; noiseRx = nil; noiseBuf = Data()
        task?.cancel(with: .goingAway, reason: nil)
        openSocket()
    }

    func close(reason: DisconnectReason = .closedByUs) { finish(reason) }

    /// 绑定统一传输桥并尝试启动 DSH Worker（连接已在运行时）。
    func attachTransport(_ t: ShellTransportBridge) {
        transport = t
        startAgentWorkerIfNeeded()
    }

    /// 取消一条在途请求（transport.cancel）：按调用方传入的 id 结算，网页侧不需要一直等到超时。
    func cancel(_ id: String) {
        guard let c = pending.removeValue(forKey: id) else { return }
        c.resume(throwing: CoreError.bad("cancelled"))
    }

    /// 读类请求遇到 Core 回的「稍后再试」（timeout / too_large / overloaded）等一会儿重试一次，写类不重试（CoreError.isRetryLater）
    func request(_ method: String, _ params: [String: Any], timeout: TimeInterval = CoreClient.requestTimeout) async throws -> [String: Any] {
        try await request(method, params, timeout: timeout, id: nil)
    }

    /// 带调用方请求 id 的 RPC（统一传输桥用；transport.cancel 可按 id 取消）。
    func request(_ method: String, _ params: [String: Any], timeout: TimeInterval = CoreClient.requestTimeout,
                 id: String?) async throws -> [String: Any] {
        do {
            return try await requestOnce(method, params, timeout: timeout, id: id)
        } catch let e as CoreError where e.isRetryLater && CoreError.isReadMethod(method) {
            try? await Task.sleep(nanoseconds: UInt64(CoreError.retryLaterBackoff * 1_000_000_000))
            return try await requestOnce(method, params, timeout: timeout, id: id)
        }
    }

    /// timeout 秒内没回 res 就抛 CoreError.bad(requestTimeoutReason)，调用方不会一直挂着（连接半开时尤其如此）
    private func requestOnce(_ method: String, _ params: [String: Any], timeout: TimeInterval, id: String? = nil) async throws -> [String: Any] {
        // 同 reportState 的闸门：连接 finish() 之后再发的请求 failPending 结算不到，以前只能等 timeout（30 s）报「请求超时」
        guard ready, !closed else { throw CoreError.bad(Self.disconnectedReason) }
        let rid: String
        if let id, !id.isEmpty { rid = id } else { nextID += 1; rid = "m\(nextID)" }
        return try await withCheckedThrowingContinuation { c in
            pending[rid] = c
            send(["type": "req", "id": rid, "method": method, "params": params])
            if !replied, FirstReply.applies(timeout: timeout) {
                let sentAt = Date()
                Task { [weak self] in
                    try? await Task.sleep(nanoseconds: UInt64(FirstReply.wait * 1_000_000_000))
                    guard let self, !self.closed else { return }
                    if FirstReply.suspect(replied: self.replied, pending: self.pending[rid] != nil, lastRx: self.lastPong, sentAt: sentAt) { self.probe() }
                }
            }
            Task { [weak self] in
                try? await Task.sleep(nanoseconds: UInt64(timeout * 1_000_000_000))
                guard let self, let c = self.pending.removeValue(forKey: rid) else { return }
                c.resume(throwing: CoreError.bad(Self.requestTimeoutReason))
                self.probe()  // 可能是半开连接：马上探一次，5 s 没回音就判死重连
            }
        }
    }

    /// 业务二进制帧（语音上行等）：Noise 走 binary 标志帧，明文 WS 直接发字节。
    func sendBinary(_ data: Data) -> Bool {
        guard ready, !closed else { return false }
        if pin != nil {
            guard let tx = noiseTx else { return false }
            var i = 0
            repeat {
                let end = min(i + NoiseXX.chunk, data.count)
                let flag: UInt8 = UInt8(end >= data.count ? 1 : 0) | 2
                var block = Data([flag])
                block.append(data.subdata(in: i..<end))
                guard let ct = try? tx.encrypt(Data(), block) else { return false }
                task?.send(.data(ct)) { [weak self] err in
                    if let err { Task { @MainActor in self?.sendFailed(err) } }
                }
                i = end
            } while i < data.count
            return true
        }
        task?.send(.data(data)) { [weak self] err in
            if let err { Task { @MainActor in self?.sendFailed(err) } }
        }
        return true
    }

    /// 原生统一 HTTP：补齐当前会话的 Authorization 与（仅本机核的）X-Pam-Local，经同一 Noise 隧道 / 路由发出。
    /// path 可以是相对 `/v1/...`、中继 `/h/<id>/v1/...` 或已校验过的完整地址。
    func http(_ req: CoreHTTPRequest) async throws -> CoreHTTPResponse {
        let (url, base) = try Self.resolveHTTPTarget(path: req.path, entry: entry)
        var r = URLRequest(url: url, timeoutInterval: max(1, req.timeout))
        r.httpMethod = req.method.uppercased()
        for (k, v) in Self.sanitizedHeaders(req.headers) {
            r.setValue(v, forHTTPHeaderField: k)
        }
        if req.auth == "session" {
            if let tok = currentAccessToken { r.setValue("Bearer \(tok)", forHTTPHeaderField: "Authorization") }
        } else {
            r.setValue(nil, forHTTPHeaderField: "Authorization")
            r.setValue(nil, forHTTPHeaderField: "X-Pam-Local")
        }
        // 本机核回环口令只在目标是本机回环 + 本机核端口时带；中继 / 公网 / 局域网一律不带
        if req.auth == "session" { LocalAuth.apply(&r, base: base) }
        if let body = req.body {
            r.httpBody = body
            if r.value(forHTTPHeaderField: "Content-Type") == nil { r.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type") }
        }
        if let progress = req.progress {
            return try await Self.download(r, progress: progress)
        }
        do {
            let (data, resp) = try await URLSession.shared.data(for: r)
            let http = resp as? HTTPURLResponse
            return CoreHTTPResponse(status: http?.statusCode ?? 0, headers: Self.headers(http), body: data,
                                    expectedBytes: resp.expectedContentLength)
        } catch is CancellationError {
            throw CoreHTTPError.cancelled
        } catch let e as URLError where e.code == .cancelled {
            throw CoreHTTPError.cancelled
        } catch {
            throw CoreHTTPError.network
        }
    }

    /// 配置过的 Familiar Core 入口 origin（当前连接、名册 / 自选入口、本机核、接管机器的中继入口）。
    static func configuredCoreOrigins() -> Set<String> {
        var raw: [String] = Store.ownURLs
        raw += Store.roster.map(\.url)
        if let u = AppState.shared.activeURL { raw.append(u) }
        if let u = ShellBinding.current.coreURL { raw.append(u) }
        if let u = ShellBinding.current.customEntry?.url { raw.append(u) }
        if let m = ShellBinding.current.adopted {
            raw.append(m.relayURL)
            if !m.relayURL.isEmpty { raw.append(m.relayURL.trimmingCharacters(in: CharacterSet(charactersIn: "/")) + "/h/" + m.hostId) }
            if let u = m.lastOkURL { raw.append(u) }
        }
        return Set(raw.compactMap { URL(string: $0) }.compactMap { urlOrigin($0) })
    }

    nonisolated static func urlOrigin(_ url: URL) -> String? {
        guard let scheme = url.scheme?.lowercased(), ["http", "https"].contains(scheme),
              let host = url.host?.lowercased(), !host.isEmpty else { return nil }
        let port = url.port ?? (scheme == "https" ? 443 : 80)
        return "\(scheme)://\(host):\(port)"
    }

    /// 路径里不允许 `.` / `..` 段、反斜杠或编码的斜杠 / 反斜杠（防止绕过文件路径白名单 / Core 归一化后越界）。
    nonisolated static func safeHTTPPath(_ p: String) -> Bool {
        let lower = p.lowercased()
        if lower.contains("%2f") || lower.contains("%5c") || p.contains("\\") { return false }
        let decoded = p.removingPercentEncoding ?? p
        if decoded.contains("\\") { return false }
        let segs = decoded.split(separator: "/", omittingEmptySubsequences: false).map(String.init)
        return !segs.contains(".") && !segs.contains("..")
    }

    /// 查询 / 片段里不允许出现令牌或加入口令（ticket 不是 bearer，允许保留）；片段一律拒绝。
    nonisolated static func componentsHaveForbiddenAuth(_ comps: URLComponents) -> Bool {
        if let f = comps.fragment, !f.isEmpty { return true }
        for item in comps.queryItems ?? [] {
            let n = item.name.lowercased()
            if n == "join" || n == "auth" || n.hasSuffix("token") || n.contains("secret") { return true }
        }
        return false
    }

    nonisolated static func urlHasForbiddenAuth(_ url: URL) -> Bool {
        guard let comps = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return false }
        return componentsHaveForbiddenAuth(comps)
    }

    /// 相对路径 / 完整 URL → 实际请求地址 + 本机口令判定用 base。
    /// 中继路径 `/h/<id>/v1/...` 去掉 `/h/<id>` 拼到中继根（TunnelURLProtocol 只拦 host 相同且 path 以 /v1/ 开头的请求）；
    /// 绝对地址只允许配置过的 Familiar 入口（调用方已做路径白名单，这里再兜一层防令牌外泄）。
    static func resolveHTTPTarget(path raw: String, entry: RosterEntry) throws -> (URL, String) {
        guard !ControlCharGuard.hasCRorLFOrNul(raw) else { throw CoreHTTPError.other(L("地址不对")) }
        let path = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !path.isEmpty else { throw CoreHTTPError.other(L("地址不对")) }
        func stripReflectPrefix(_ p: String) -> String {
            if let r = p.range(of: #"^/h/[a-z2-7]{16}(?=/v1/)"#, options: .regularExpression) {
                return String(p[r.upperBound...])
            }
            return p
        }
        func root(_ base: String) -> String {
            var s = base.trimmingCharacters(in: CharacterSet(charactersIn: "/ "))
            if let r = s.range(of: #"/h/[a-z2-7]{16}$"#, options: .regularExpression) { s.removeSubrange(r) }
            return s
        }
        if path.lowercased().hasPrefix("http://") || path.lowercased().hasPrefix("https://") {
            guard var comps = URLComponents(string: path), let scheme = comps.scheme?.lowercased(),
                  ["http", "https"].contains(scheme), let host = comps.host, !host.isEmpty,
                  comps.user == nil, comps.password == nil,
                  !Self.componentsHaveForbiddenAuth(comps),
                  Self.safeHTTPPath(comps.percentEncodedPath), Self.safeHTTPPath(comps.path),
                  let first = URL(string: path), let origin = urlOrigin(first) else { throw CoreHTTPError.other(L("地址不对")) }
            guard configuredCoreOrigins().contains(origin) else { throw CoreHTTPError.other("origin_not_allowed") }
            comps.path = stripReflectPrefix(comps.path)
            guard let url = comps.url else { throw CoreHTTPError.other(L("地址不对")) }
            return (url, first.absoluteString)
        }
        let base = root(entry.url)
        let direct = path.hasPrefix("/") ? path : "/" + path
        let rawPathPart = direct.split(separator: "?", maxSplits: 1, omittingEmptySubsequences: false).first.map(String.init) ?? direct
        guard Self.safeHTTPPath(rawPathPart) else { throw CoreHTTPError.other(L("地址不对")) }
        if let comps = URLComponents(string: "http://placeholder" + direct), Self.componentsHaveForbiddenAuth(comps) {
            throw CoreHTTPError.other(L("地址不对"))
        }
        let rel = stripReflectPrefix(direct)
        guard let url = URL(string: base + rel) else { throw CoreHTTPError.other(L("地址不对")) }
        return (url, entry.url)
    }

    /// 原生 HTTP 头清洗：网页只能带普通请求头；鉴权 / 本机口令 / cookie / Host / 所有 X-Pam-* 一律由原生决定。
    nonisolated static func sanitizedHeaders(_ headers: [String: String]?) -> [String: String] {
        guard let headers else { return [:] }
        var out: [String: String] = [:]
        for (k, v) in headers {
            let lk = k.lowercased()
            if lk == "authorization" || lk == "cookie" || lk == "host" || lk.hasPrefix("x-pam-") { continue }
            if ControlCharGuard.hasCRorLFOrNul(k) || ControlCharGuard.hasCRorLFOrNul(v) { continue }
            out[k] = v
        }
        return out
    }

    nonisolated static func headers(_ resp: HTTPURLResponse?) -> [String: String] {
        guard let resp else { return [:] }
        var out: [String: String] = [:]
        for (k, v) in resp.allHeaderFields {
            out[String(describing: k)] = String(describing: v)
        }
        return out
    }

    /// 带进度下载（产物 / 安装包）：经 URLSession.shared，TunnelURLProtocol 自动走 Noise。
    private static func download(_ req: URLRequest, progress: @escaping (Double) -> Void) async throws -> CoreHTTPResponse {
        try await withCheckedThrowingContinuation { cont in
            var observable: NSKeyValueObservation?
            let task = URLSession.shared.downloadTask(with: req) { tmp, resp, err in
                observable?.invalidate()
                if let err {
                    if let u = err as? URLError, u.code == .cancelled { cont.resume(throwing: CoreHTTPError.cancelled) }
                    else { cont.resume(throwing: CoreHTTPError.network) }
                    return
                }
                guard let tmp, let resp else { cont.resume(throwing: CoreHTTPError.network); return }
                let http = resp as? HTTPURLResponse
                let dest = FileManager.default.temporaryDirectory.appendingPathComponent("pam-http-\(UUID().uuidString).part")
                do {
                    try? FileManager.default.removeItem(at: dest)
                    try FileManager.default.moveItem(at: tmp, to: dest)
                    cont.resume(returning: CoreHTTPResponse(status: http?.statusCode ?? 0, headers: headers(http), body: Data(),
                                                            expectedBytes: resp.expectedContentLength, fileURL: dest))
                } catch {
                    cont.resume(throwing: CoreHTTPError.other(error.localizedDescription))
                }
            }
            observable = task.progress.observe(\.fractionCompleted) { p, _ in
                let f = p.fractionCompleted
                Task { @MainActor in progress(f) }
            }
            task.resume()
        }
    }

    /// 报这台 Mac 的状态（node.state）：active / locked（锁屏）/ sleeping（要睡了）/ quitting（App 要退出了）。Core 据此分清睡眠、锁屏、退出和断网，
    /// 锁屏时不照发点按、截屏这些命令
    func reportState(_ state: String) {
        guard ready, !closed else { return }
        notify("node.state", ["node_id": Store.nodeID, "state": state])
    }

    /// 只发不等回复（睡眠、退出前报状态：等不到回复也没关系）
    func notify(_ method: String, _ params: [String: Any]) {
        nextID += 1
        send(["type": "req", "id": "m\(nextID)", "method": method, "params": params])
    }

    private func sendFailed(_ error: Error) {
        NSLog("WS send failed: %@", String(describing: error))
        finish(.failure(L("发送失败")))
    }

    private func send(_ obj: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: obj),
              let s = String(data: data, encoding: .utf8) else { return }
        let done: @Sendable (Error?) -> Void = { [weak self] err in
            if let err { Task { @MainActor in self?.sendFailed(err) } }
        }
        if pin != nil {  // Noise：握手完成前不发；每块首字节 bit0 = 末块
            guard let tx = noiseTx else { return }
            var i = 0
            repeat {
                let end = min(i + NoiseXX.chunk, data.count)
                var block = Data([end >= data.count ? 1 : 0]); block.append(data.subdata(in: i..<end))
                guard let ct = try? tx.encrypt(Data(), block) else { finish(.failure(L("无法安全发送数据。"))); return }
                task?.send(.data(ct), completionHandler: done)
                i = end
            } while i < data.count
            return
        }
        task?.send(.string(s), completionHandler: done)
    }

    private var tunnel: Tunnel?

    /// 一条 HTTP 流帧，单独成块（首字节 0b101）
    private func sendStream(_ f: Data) {
        guard let tx = noiseTx, f.count <= NoiseXX.chunk, let ct = try? tx.encrypt(Data(), Data([5]) + f) else { return }
        streamsInFlight += 1
        task?.send(.data(ct)) { [weak self] _ in Task { @MainActor in self?.streamsInFlight -= 1; self?.lastStreamSent = Date() } }
    }

    /// 隧道上传（附件经 Noise 走 HTTP）还没写出去的块数、最近一块写出的时间：心跳 ping 排在这些块后面，
    /// 慢链路（中继）上 3 s 等不到 pong 不代表连接死了（11-05 实测 512 KB 附件经中继上传时被误判「心跳超时」断开）
    private var streamsInFlight = 0
    private var lastStreamSent = Date.distantPast
    /// 正在往上传：pong 宽限放到 60 s（真卡死时 Core 那边 2 分钟没 ACK 会 RESET 流）
    var uploading: Bool { streamsInFlight > 0 || Date().timeIntervalSince(lastStreamSent) < 5 }

    /// Noise 收到一块：解密、拼帧；拼完返回文本（二进制帧丢掉）
    private func noiseOpen(_ ct: Data) -> String? {
        guard let rx = noiseRx, let pt = try? rx.decrypt(Data(), ct), let flag = pt.first else { finish(.failure(L("无法读取收到的数据。"))); return nil }
        if flag & 4 != 0 { tunnel?.onFrame(Data(pt.dropFirst())); return nil }  // HTTP 流帧（Tunnel.swift）
        noiseBuf.append(pt.dropFirst())
        if noiseBuf.count > NoiseXX.maxFrame { finish(.failure(L("收到的数据太大。"))); return nil }
        guard flag & 1 == 1 else { return nil }
        defer { noiseBuf = Data() }
        return flag & 2 == 0 ? String(data: noiseBuf, encoding: .utf8) : nil
    }

    /// 读连接（和自动回协议级 PONG）在 URLSession 的后台队列上一直挂着，不等主线程（FramePump）；帧在这里按到达顺序逐个处理
    private func receiveLoop(_ gen: Int) {
        guard let t = task else { return }
        let frames = FramePump.frames(t)
        Task { @MainActor [weak self] in
            for await frame in frames {
                guard let self, !self.closed else { t.cancel(with: .goingAway, reason: nil); return }  // 没人收了：连接也关掉
                guard self.generation == gen else { return }  // 旧 socket（4401 回退时被换掉的）：它的话不再算数
                self.received(frame)
            }
        }
    }

    private func received(_ frame: FramePump.Frame) {
        switch frame {
        case .failure(let e):
            let code = task?.closeCode.rawValue
            // 契约 2：刷新令牌也被打回（4401）—— 还有这张设备凭据就用它再握一次，别让用户「出门 12 小时就必须回家连 Wi-Fi」
            if code == 4401 {
                if case .refresh = helloAuth, let secret = fallbackSecret {
                    NSLog("刷新令牌被拒（4401），改用这台设备的凭据重连一次")
                    retryWithSecret(secret)
                    return
                }
                // 令牌被拒（401 / 4401）：必须报成 helloRejected（不能落成普通 failure 被当成入口故障无限重连），
                // AppState 才能按 HTTP 401 同一口径清掉失效令牌并转「需要重新加入」
                NSLog("WS authorization rejected (4401)")
                finish(.helloRejected(code: "unauthorized", message: L("请重新登录 Familiar。")))
                return
            }
            NSLog("WS receive failed (%d): %@", code ?? 0, String(describing: e))
            finish(code == 4503 ? .notPrimary : code == 4409 ? .dataReplaced : code == 4412 ? .wrongCore : code == 4403 ? .lanOnly : .failure(Self.disconnectedReason))
        case .success(let msg):
            lastPong = Date()
            var text: String?
            switch msg {
            case .string(let s): text = pin == nil ? s : nil  // Noise 连接上不收明文
            case .data(let d): text = pin == nil ? String(data: d, encoding: .utf8) : noiseOpen(d)
            @unknown default: break
            }
            if let text, let data = text.data(using: .utf8),
               let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                handle(obj)
            }
        }
    }

    /// 帧分发（internal 供单测直接投喂，生产经 receiveLoop → received → handle）。
    func handle(_ f: [String: Any]) {
        switch f["type"] as? String {
        case "hello_ok":
            ready = true
            // 契约 2：用刷新令牌 / 设备凭据换进来的连接，Core 当场发新会话（hello_ok.auth）：收下、之后这条连接就用新访问令牌。
            // 令牌落盘与刷新定时器由 AppState 在 onReady 里收（apply），这里只把连接自己的那份换掉
            if let a = f["auth"] as? [String: Any] {
                auth = a
                if let t = a["access_token"] as? String, !t.isEmpty { helloAuth = .access(t) }
            }
            CoreClock.note((f["now_ms"] as? NSNumber)?.doubleValue)
            onTopology?(CoreTopology(f))
            AppLock.shared.setModules(f["modules"] as? [String: Any])
            RouteConfig.apply(f["client_config"] as? [String: Any]); BulkRoute.apply(f["client_config"] as? [String: Any])  // Core 下发的选路阈值；旧 Core 没带就回到本地默认
            if let role = f["role"] as? String, !["primary", "local", "hybrid"].contains(role) { finish(.notPrimary); return }
            if (f["proto"] as? Int ?? 0) < Self.minCoreProto { finish(.coreTooOld); return }  // 老 Core 不带 proto 算 0
            // 老 Core 不核对 hello.bound：自己对 host_id。对不上就当没连上，不记 seq / 纪元、不注册节点（下面都是这台 Core 的数据）
            if Binding.mismatch(bound: Store.boundHost, got: f["host_id"] as? String ?? "") { finish(.wrongCore); return }
            // 换了核心且对方更短时回退；reset（落后超过补推上限 / 纪元变了）从 Core 当前 seq 接着收，不重放
            // 游标只在这里起头（proto/CONTRACT.md「续推」）：第一次拿到这台 Core 的 epoch 时也用 Core 当前 seq；之后 hello 总带 epoch，
            // last_seq=0 在 Core 眼里是「从 0 之后续推」，首个事件前断开也不丢（S04-F2）
            let epoch = f["epoch"] as? String ?? ""
            let firstEpoch = Store.dataEpoch.isEmpty && !epoch.isEmpty
            if let seq = f["seq"] as? Int, seq < Store.lastSeq || f["reset"] as? Bool == true || firstEpoch { Store.lastSeq = seq }
            helloSeq = (f["seq"] as? NSNumber)?.intValue ?? 0
            if !epoch.isEmpty { Store.dataEpoch = epoch }
            startedAt = (f["started_at"] as? NSNumber)?.int64Value
            if pin != nil, let u = URL(string: entry.url), let h = u.host {  // 原生数据请求也走这条加密连接（Tunnel.swift）
                let t = Tunnel(host: h + (u.port.map { ":\($0)" } ?? ""), deny: Tunnel.denyList(f["client_config"] as? [String: Any])) { [weak self] f in Task { @MainActor in self?.sendStream(f) } }
                tunnel = t; Tunnel.set(t)
                // 大文件没有直连入口时另开第二条加密连接（BulkConn.swift）：怎么开（同一个入口、同一把 Core 公钥）和怎么取票（在这条聊天连接上）交给它
                if let pin {
                    BulkConn.shared.bind(.init(url: entry.url, pin: pin, nodeID: Store.nodeID) { [weak self] in
                        guard let self else { throw CoreError.bad(L("连接已关闭")) }
                        guard let ticket = try await self.request("bulk.ticket", [:])["ticket"] as? String else { throw CoreError.bad(L("未能建立文件传输连接，请重试。")) }
                        return ticket
                    })
                }
            }
            if let cid = f["core_id"] as? String, !cid.isEmpty { coreID = cid }
            startPinger()
            Task { await self.registerNode() }
            helloFrame = f
            onReady?(f["core_id"] as? String ?? entry.core_id)
        case "bye":  // Core 要重启 / 停服：接下来的断开不记成入口坏了（AppState 看 sawBye）
            sawBye = true
            onBye?()
        case "pong":
            lastPong = Date()
            onPong?(pingAt.map { Date().timeIntervalSince($0) })
            pingAt = nil
        case "ping":
            // Core 侧探活帧：已由 received() 计入存活，控件帧不透传给页面
            break
        case "res":
            replied = true
            guard let id = f["id"] as? String, let c = pending.removeValue(forKey: id) else { return }
            if f["ok"] as? Bool == true {
                c.resume(returning: f["result"] as? [String: Any] ?? [:])
            } else {
                let e = f["error"] as? [String: Any] ?? [:]
                c.resume(throwing: CoreError.remote(e["code"] as? String ?? "error", e["message"] as? String ?? ""))
            }
        case "event":
            if let seq = f["seq"] as? Int, seq > Store.lastSeq { Store.lastSeq = seq }
            let name = f["event"] as? String ?? ""
            if name == "config.updated" { RouteConfig.apply(f["payload"] as? [String: Any]); BulkRoute.apply(f["payload"] as? [String: Any]) }
            if name == "modules.updated" { AppLock.shared.setModules((f["payload"] as? [String: Any])?["modules"] as? [String: Any]) }
            onEvent?(name, f)
        case "invoke":
            guard let id = f["id"] as? String, let cmd = f["command"] as? String else { return }
            let params = f["params"] as? [String: Any] ?? [:]
            // 放在连接之外跑（NodeRuns）：这条连接断了命令照样跑完，结果等连回来补交；Core 发 invoke.cancel 时停掉
            NodeRuns.shared.start(id, cmd, params, timeoutMs: f["timeout_ms"] as? Int, from: self)
        case "invoke.cancel":
            guard let id = f["id"] as? String else { return }
            NodeRuns.shared.cancel(id)
        case "error":
            // hello 被拒（令牌过期等）
            let e = f["error"] as? [String: Any] ?? f
            // 契约 2：hello 里带 refresh_token 被拒（也有的 Core 用 error 帧而不是 4401 闭码）→ 换设备凭据再握一次
            if e["code"] as? String == "unauthorized", case .refresh = helloAuth, let secret = fallbackSecret {
                retryWithSecret(secret)
                return
            }
            if e["code"] as? String == "device_removed" { finish(.removed); return }  // 设备页把这台移除了
            if e["code"] as? String == "client_too_old" { finish(.clientTooOld); return }  // Core 嫌这个 App 太旧
            if e["code"] as? String == "wrong_core" { finish(.wrongCore); return }  // 这台设备加入的不是这台 Familiar：停下，不重试、不换过去
            if e["code"] as? String == "lan_only" { finish(.lanOnly); return }  // 只允许局域网：AppState 选路跳过公网 / 中继入口
            if e["code"] as? String == "not_primary" {
                onTopology?(CoreTopology(f))
                finish(.notPrimary)
                return
            }
            let code = e["code"] as? String ?? ""
            NSLog("WS hello rejected (%@): %@", code, e["message"] as? String ?? "")
            finish(.helloRejected(code: code, message: L("Agent Computer 拒绝了连接。")))
        default:
            // 协议无关透传：任何非控制帧且带非空 type 字符串的服务端推送都原样交给 Web，
            // 将来 Core 新增 future.push 等顶层帧 Mac 零改动即可透传（不推进持久事件游标 lastSeq）
            if let type = f["type"] as? String,
               !type.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                onFrame?(f)
            }
        }
    }

    /// 上次报给 Core 的系统授权状态（settings-permissions 4.14）：变了才重报
    private var lastPerms: [String: String] = [:]
    private var permObserver: NSObjectProtocol?

    private func registerNode() async {
        let perms = SystemAccess.reportable(await SystemAccess.systemState())
        lastPerms = perms
        if permObserver == nil {
            permObserver = NotificationCenter.default.addObserver(forName: SystemAccess.changedNote, object: nil, queue: .main) { [weak self] n in
                guard let all = n.userInfo?["system"] as? [String: String] else { return }
                let sys = SystemAccess.reportable(all)  // 和 registerNode 报的同一份比，不因页面多出的项每次重报
                Task { @MainActor in
                    guard let self, !self.closed, sys != self.lastPerms else { return }
                    await self.registerNode()
                }
            }
        }
        let hardware = await Task.detached(priority: .utility) { SystemInfo.hardware() }.value
        do {
            _ = try await request("node.register", [
                "node_id": Store.nodeID, "display_name": Store.displayName,
                "platform": "macos", "commands": NodeCommands.specs, "permissions": perms,
                "hardware": hardware,
                "state": ScreenLock.isLocked ? "locked" : "active",
            ])
            NodeRuns.shared.attached(self)
            startAgentWorkerIfNeeded()
        } catch {
            NSLog("node.register 失败：\(error.localizedDescription)")
        }
    }

    private func startAgentWorkerIfNeeded() {
        guard ready, !closed, agentWorker == nil, let transport else { return }
        let worker = MacAgentWorker(client: self, transport: transport) { [weak self] in
            guard let self else { return }
            self.agentWorker = nil
            if self.workerRestartPending {
                self.workerRestartPending = false
                self.startAgentWorkerIfNeeded()
            }
        }
        do {
            try worker.start()
            agentWorker = worker
        } catch {
            NSLog("DSH worker 未启动：%@", error.localizedDescription)
        }
    }

    private func restartAgentWorkerForProjectMappings() {
        guard ready, !closed else { return }
        if let worker = agentWorker {
            workerRestartPending = true
            worker.stop()
        } else {
            startAgentWorkerIfNeeded()
        }
    }

    /// 立刻探一次（网络路径变了、从睡眠唤醒）：5 s 内没任何入站帧就判死，由 AppState 重连
    func probe() { probeNow = true }

    private func startPinger() {
        pinger?.cancel()
        lastPong = Date()
        var live = PingLiveness(now: Date().timeIntervalSinceReferenceDate)
        pinger = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: UInt64(PingLiveness.tick * 1_000_000_000))
                guard let self, !Task.isCancelled else { return }
                let probe = self.probeNow
                self.probeNow = false
                switch live.step(now: Date().timeIntervalSinceReferenceDate, lastRx: self.lastPong.timeIntervalSinceReferenceDate, probe: probe, uploading: self.uploading) {
                case .none: break
                case .ping: self.pingAt = Date(); self.send(["type": "ping"])
                case .dead(let why): self.finish(why); return
                }
            }
        }
    }

    private func failPending(_ why: String) {
        let ps = pending
        pending = [:]
        for c in ps.values { c.resume(throwing: CoreError.bad(why)) }
    }

    /// 协议版本（proto/CONTRACT.md「协议版本」）：不兼容地改帧或握手时 proto 加 1；能连的最低 Core 协议是 minCoreProto
    static let proto = 1, minCoreProto = 0
    /// 握手限时：局域网 6 s，其余一律 20 s（三端同一个值，ConnTimings.swift）；请求默认 30 s。原来中继 25 s、https 20 s、其余 15 s
    static func helloTimeout(_ url: String) -> TimeInterval { ConnTimings.helloTimeout(url) }
    nonisolated static let requestTimeout: TimeInterval = 30
    nonisolated static let requestTimeoutReason = L("请求超时")
    nonisolated static let disconnectedReason = L("连接已断开")
    /// hello_ok.started_at（Core 进程启动时刻 ms）：重连后变了就是 Core 重启过
    private(set) var startedAt: Int64?
    /// 收到过 bye（Core 要重启 / 停服）
    private(set) var sawBye = false
    var onBye: (() -> Void)?

    private func finish(_ why: DisconnectReason) {
        guard !closed else { return }
        closed = true
        helloFrame = nil
        agentWorker?.stop()
        agentWorker = nil
        workerRestartPending = false
        if let observer = workerMappingsObserver {
            NotificationCenter.default.removeObserver(observer)
            workerMappingsObserver = nil
        }
        if let t = tunnel, Tunnel.current === t { Tunnel.set(nil); BulkConn.shared.bind(nil) }
        pinger?.cancel()
        task?.cancel(with: .goingAway, reason: nil)
        if let a = awake { ProcessInfo.processInfo.endActivity(a); awake = nil }
        failPending(Self.disconnectedReason)
        onClose?(why)
    }
}

/// Core 的钟（G-C8-07）：hello_ok.now_ms 到时记下 Core 钟减本机钟；事件的 ts_ms 是 Core 钟，「10 分钟内的事件才弹」按 Core 钟比，
/// Mac 钟快慢多少都不影响。旧 Core 不给 now_ms 时差为 0，照旧按本机钟。
enum CoreClock {
    static let freshMs: Double = 600_000
    private(set) static var skewMs: Double = 0

    static func note(_ coreNowMs: Double?, localNow: Double = Date().timeIntervalSince1970 * 1000) {
        skewMs = (coreNowMs ?? 0) > 0 ? coreNowMs! - localNow : 0
    }

    static func fresh(_ tsMs: Double, localNow: Double = Date().timeIntervalSince1970 * 1000) -> Bool {
        tsMs > 0 && localNow + skewMs - tsMs < freshMs
    }
}

/// 屏幕锁没锁：登录窗口会话的 CGSSessionScreenIsLocked（锁屏 / 屏保要密码时为 true）。变化靠 com.apple.screenIsLocked / screenIsUnlocked 分布式通知
enum ScreenLock {
    static var isLocked: Bool {
        (CGSessionCopyCurrentDictionary() as? [String: Any])?["CGSSessionScreenIsLocked"] as? Bool == true
    }
}
