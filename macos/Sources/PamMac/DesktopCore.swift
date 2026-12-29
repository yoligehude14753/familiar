// 桌面连接判定的纯数据：健康角色、not_primary 名册与模块状态。
// 只处理 Core 响应，不访问服务、用户偏好或系统界面；scripts/test_desktop.sh 可单独编译。
import Foundation

struct RosterEntry: Codable, Equatable {
    static func isLoopback(_ u: String) -> Bool {
        guard let h = URL(string: u)?.host?.trimmingCharacters(in: CharacterSet(charactersIn: "[]")) else { return false }
        return h == "127.0.0.1" || h == "localhost" || h == "::1"
    }

    var core_id: String
    var url: String
    var priority: Int
    /// 名册条目类型 lan / tailscale / public / relay / local（Core 配置给出，proto/CONTRACT.md「登录」roster）；老 Core 没有
    var kind: String? = nil

    static let localID = "mac-local"
    var isLocal: Bool { core_id == Self.localID || url == Store.localURL }
    /// 独立主核也会出现在启动名册里。只有临时接替或进入待命的本机核才需要回切。
    func recoveryTargets(role: String?, roster: [RosterEntry]) -> [RosterEntry] {
        guard isLocal, role == "local" || role == "hybrid" || role == "standby" else { return [] }
        return roster.filter {
            !$0.isLocal && $0.url != url && $0.kind != "local" && Self.kindOf($0.url) != "local"
        }
    }
    /// 中继地址（<relay>/h/<host_id>）：只走 Noise WS，不转 HTTP（同 web client.ts isRelay）
    static func isRelay(_ u: String) -> Bool { u.range(of: #"/h/[a-z2-7]{16}/?$"#, options: .regularExpression) != nil }
    /// 地址类型（同 Core auth.url_kind、Android AuthApi.urlKind、web urlKind）：中继路径 relay；IP 按网段（100.64/10 tailscale，
    /// 私网 / 链路本地 lan，其余 public）；域名 https → public、http → lan；回环 local。不认具体主机
    static func kindOf(_ u: String) -> String? {
        if isRelay(u) { return "relay" }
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
    /// 公网入口或中继：不在家时还能用的那些
    static func isPublic(_ u: String) -> Bool { ["public", "relay"].contains(kindOf(u) ?? "") }

    /// 同一台 Core 的公网直连入口（不含中继），按名册 + 出厂入口的顺序
    static func publicDirect(_ known: [String]? = nil) -> [String] {
        var seen = Set<String>()
        return (known ?? (Store.roster.map(\.url) + Store.bootstrap)).filter { kindOf($0) == "public" && seen.insert($0).inserted }
    }

    /// HTTP（登录 / 刷新 / 文件）用哪些地址：中继不转 HTTP，换成同一台 Core 的每条公网入口（同 Android AuthApi.authBases）
    static func httpBases(_ u: String, known: [String]? = nil) -> [String] {
        guard isRelay(u) else { return [u] }
        let p = publicDirect(known)
        return p.isEmpty ? [u] : p
    }
}

/// 只有胜出并通过认证的握手才改变服务角色。回环入口也可以是独立主核。
struct TransportRole {
    private(set) var role: String?
    private var lastConfirmedRole: String?
    private(set) var backOnCloudAt: Double = 0
    var connectedState: String { role == "local" ? "local" : "connected" }

    mutating func connected(role next: String?, via entry: RosterEntry, at now: Double) {
        role = next
        // 旧核的角色待 core.status 确认，不能用 nil 覆盖上一条已确认的角色。
        guard let next else { return }
        let remotePrimary = next == "primary" && !entry.isLocal && entry.kind != "local"
            && !RosterEntry.isLoopback(entry.url) && RosterEntry.kindOf(entry.url) != "local"
        if !remotePrimary { backOnCloudAt = 0 }
        else if lastConfirmedRole == "local" { backOnCloudAt = now }
        lastConfirmedRole = next
    }
}

struct CoreHealth {
    let coreID: String
    let role: String
    let draining: Bool
    let topology: CoreTopology
    let webBuild: String  // 托管的 web 构建（index.html hash），没构建 / 旧 Core 为空
    let autoLogin: Bool?  // 这次请求能不能免登录进（Core gateway.auto_ok，只在本机回环成立）；旧 Core 没有这个字段为 nil
    let newDevice: String  // 经公网问时为 "invite"：新设备要加入链接或口令（Core gateway.h_health）；局域网、旧 Core 为空
    let hostID: String  // 这台 Familiar 的身份（Noise 公钥指纹，Core /v1/health.host_id）；旧 Core 为空。设备绑定核对用（LocalBinding.swift）

    init(_ body: [String: Any]) {
        coreID = body["core_id"] as? String ?? ""
        webBuild = body["web_build"] as? String ?? ""
        newDevice = body["new_device"] as? String ?? ""
        hostID = body["host_id"] as? String ?? ""
        autoLogin = body["auto_login"] as? Bool
        role = body["role"] as? String ?? "primary"  // 兼容尚未上报角色的旧单核。
        draining = body["draining"] as? Bool ?? false
        topology = CoreTopology(body)
    }

    var serving: Bool { !draining && ["primary", "hybrid", "local"].contains(role) }
}

struct CoreTopology {
    let primary: String?
    let roster: [RosterEntry]

    init(_ body: [String: Any]) {
        primary = body["primary"] as? String
        roster = (body["roster"] as? [[String: Any]] ?? []).compactMap {
            guard let id = $0["core_id"] as? String, let url = $0["url"] as? String,
                  let u = URL(string: url), ["http", "https"].contains(u.scheme ?? ""), u.host != nil else { return nil }
            return RosterEntry(core_id: id, url: url, priority: $0["priority"] as? Int ?? 9, kind: $0["kind"] as? String)
        }
    }

    static func isNotPrimary(_ body: [String: Any]) -> Bool {
        (body["error"] as? [String: Any])?["code"] as? String == "not_primary" || body["error"] as? String == "not_primary"
    }
}

struct DesktopStatus {
    let body: [String: Any]
    var enabled: Bool { body["enabled"] as? Bool ?? body["module_enabled"] as? Bool ?? false }
    var mode: String { body["mode"] as? String ?? "cloud" }
    var role: String { body["role"] as? String ?? "standby" }
    var prefersLocal: Bool { enabled && mode == "auto" && role == "hybrid" }
}

/// 独立回环会话不走 TunnelURLProtocol。willSleep 的回调返回前最多等待 3 s，避免 Task 排到系统休眠之后才执行。
enum DesktopControl {
    enum Failure: Error, LocalizedError {
        case invalid, timeout, remote(String)
        var errorDescription: String? {
            switch self {
            case .invalid: return "桌面控制只允许本机回环入口"
            case .timeout: return "睡眠交接在 3 s 内未确认"
            case .remote(let message): return message
            }
        }
    }

    static func request(_ method: String, params: [String: Any] = [:], base: String) throws -> URLRequest {
        guard RosterEntry.isLoopback(base), let url = URL(string: base + "/v1/desktop"),
              ["http", "https"].contains(url.scheme ?? ""),
              ["desktop.status", "desktop.configure", "desktop.sleep", "desktop.wake"].contains(method) else { throw Failure.invalid }
        var req = URLRequest(url: url, timeoutInterval: 3)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try JSONSerialization.data(withJSONObject: ["method": method, "params": params])
        return req
    }

    private static func session() -> URLSession {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = []
        config.timeoutIntervalForRequest = 3
        config.timeoutIntervalForResource = 3
        return URLSession(configuration: config)
    }

    private static func decode(_ data: Data, _ response: URLResponse) throws -> [String: Any] {
        guard let obj = try JSONSerialization.jsonObject(with: data) as? [String: Any] else { throw Failure.remote("桌面控制响应无效") }
        guard (response as? HTTPURLResponse)?.statusCode == 200 else {
            let error = obj["error"] as? [String: Any] ?? [:]
            throw Failure.remote("\(error["code"] as? String ?? "error")：\(error["message"] as? String ?? "")")
        }
        return obj
    }

    static func call(_ method: String, params: [String: Any] = [:], base: String) async throws -> [String: Any] {
        let req = try request(method, params: params, base: base)
        let session = session()
        defer { session.invalidateAndCancel() }
        let (data, response) = try await session.data(for: req)
        return try decode(data, response)
    }

    private final class Reply: @unchecked Sendable {
        var value: Result<[String: Any], Error>?
    }

    static func sleep(base: String) throws -> [String: Any] {
        let req = try request("desktop.sleep", base: base)
        let session = session(), done = DispatchSemaphore(value: 0), reply = Reply()
        defer { session.invalidateAndCancel() }
        session.dataTask(with: req) { data, response, error in
            reply.value = Result {
                if let error { throw error }
                guard let data, let response else { throw Failure.remote("桌面控制响应为空") }
                return try decode(data, response)
            }
            done.signal()
        }.resume()
        guard done.wait(timeout: .now() + 3) == .success else { throw Failure.timeout }
        return try reply.value!.get()
    }
}
