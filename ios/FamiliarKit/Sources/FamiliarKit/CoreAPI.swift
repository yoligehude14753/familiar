// 名册条目、登录 / 刷新 / 新设备确认码 / health（proto/CONTRACT.md「登录」「新设备登录」）：照 macos CoreClient.swift 的 CoreHTTP，
// 设备身份由调用方给（DeviceIdentity），不读 App 的存储。
// iPhone 报 platform=ios、device_family=phone；还不认 ios 的旧 Core 回 400 bad_request 时改报 web 再试一次（设备照样算手机）。
import Foundation

struct RosterEntry: Codable, Equatable {
    var core_id: String
    var url: String
    var priority: Int
    /// lan / tailscale / public / relay / local（Core 给的名册类型）；老 Core 没有
    var kind: String? = nil

    static func isLoopback(_ u: String) -> Bool {
        guard let h = URL(string: u)?.host?.trimmingCharacters(in: CharacterSet(charactersIn: "[]")) else { return false }
        return h == "127.0.0.1" || h == "localhost" || h == "::1"
    }
    /// 中继地址（<relay>/h/<host_id>）：只走 Noise WS，不转 HTTP（同 web client.ts isRelay）
    static func isRelay(_ u: String) -> Bool { u.range(of: #"/h/[a-z2-7]{16}/?$"#, options: .regularExpression) != nil }

    /// 地址类型（同 Core auth.url_kind、web urlKind、macOS CoreClient.urlKind）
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

    var resolvedKind: String? { kind ?? Self.kindOf(url) }

    /// HTTP（登录 / 刷新）用哪些地址：中继不转 HTTP，换成同一台 Core 的公网直连入口（同 Android AuthApi.authBases）
    static func httpBases(_ u: String, known: [String]) -> [String] {
        guard isRelay(u) else { return [u] }
        var seen = Set<String>()
        let p = known.filter { kindOf($0) == "public" && seen.insert($0).inserted }
        return p.isEmpty ? [u] : p
    }
}

/// 这台设备在 Core 那里的身份
struct DeviceIdentity: Equatable {
    var nodeID: String
    var displayName: String
    var platform = "ios"
    var family = "phone"
    /// 旧 Core 不认 platform=ios 时的退路
    static let legacyPlatform = "web"
    func legacy() -> DeviceIdentity { var d = self; d.platform = Self.legacyPlatform; return d }
    var loginFields: [String: Any] { ["node_id": nodeID, "platform": platform, "display_name": displayName, "device_family": family] }
}

struct AuthResult: Equatable {
    var access: String
    var refresh: String
    var expiresIn: Int
    var roster: [RosterEntry]
    var ownerID: String
    var corePub: String = ""
}

enum CoreError: Error, LocalizedError, Equatable {
    case http(Int, String)
    case bad(String)
    case remote(String, String)
    case deviceRemoved
    case lanOnly
    case tooMany
    case notPrimary
    var errorDescription: String? {
        switch self {
        case .http(let c, _): return "HTTP \(c)"
        case .bad(let m): return m
        case .remote(let c, let m): return "\(c)：\(m)"
        case .deviceRemoved: return "device_removed"
        case .lanOnly: return "lan_only"
        case .tooMany: return "too_many"
        case .notPrimary: return "not_primary"
        }
    }
    /// 旧 Core 不认 platform 取值（400 bad_request）
    var isBadRequest: Bool { if case .http(400, _) = self { return true }; return false }
}

struct CoreHealth {
    let coreID: String
    let role: String
    let draining: Bool
    let autoLogin: Bool
    init(_ body: [String: Any]) {
        coreID = body["core_id"] as? String ?? ""
        role = body["role"] as? String ?? "primary"
        draining = body["draining"] as? Bool ?? false
        autoLogin = body["auto_login"] as? Bool ?? false
    }
    var serving: Bool { !draining && ["primary", "hybrid", "local"].contains(role) }
}

enum CoreHTTP {
    static func post(_ base: String, _ path: String, _ body: [String: Any], timeout: TimeInterval = 10) async throws -> [String: Any] {
        guard let url = URL(string: base + path) else { throw CoreError.bad("地址无效：\(base)") }
        var req = URLRequest(url: url, timeoutInterval: timeout)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try JSONSerialization.data(withJSONObject: body)
        let (data, resp) = try await URLSession.shared.data(for: req)
        return try check((resp as? HTTPURLResponse)?.statusCode ?? 0, data)
    }

    /// 按状态码和错误码分类（纯函数，测试用）
    static func check(_ code: Int, _ data: Data) throws -> [String: Any] {
        let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] ?? [:]
        let errCode = (obj["error"] as? [String: Any])?["code"] as? String
        if code == 403, errCode == "device_removed" { throw CoreError.deviceRemoved }
        if code == 403, errCode == "lan_only" { throw CoreError.lanOnly }
        if code == 429 { throw CoreError.tooMany }
        if code == 503, errCode == "not_primary" || obj["role"] != nil && obj["primary"] != nil { throw CoreError.notPrimary }
        guard code == 200 else { throw CoreError.http(code, String(decoding: data, as: UTF8.self)) }
        return obj
    }

    static func health(_ base: String, timeout: TimeInterval? = nil) async -> CoreHealth? {
        guard let url = URL(string: base + "/v1/health") else { return nil }
        let req = URLRequest(url: url, timeoutInterval: timeout ?? RouteStats.probeTimeout(base))
        guard let (data, resp) = try? await URLSession.shared.data(for: req), (resp as? HTTPURLResponse)?.statusCode == 200,
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
        return CoreHealth(obj)
    }

    static func healthy(_ base: String, timeout: TimeInterval? = nil) async -> Bool {
        await health(base, timeout: timeout)?.serving == true
    }

    static func parseAuth(_ o: [String: Any]) throws -> AuthResult {
        guard let a = o["access_token"] as? String, let r = o["refresh_token"] as? String else { throw CoreError.bad("登录响应缺少令牌") }
        let roster = (o["roster"] as? [[String: Any]] ?? []).compactMap { e -> RosterEntry? in
            guard let id = e["core_id"] as? String, let u = e["url"] as? String else { return nil }
            return RosterEntry(core_id: id, url: u, priority: e["priority"] as? Int ?? 9, kind: e["kind"] as? String)
        }
        return AuthResult(access: a, refresh: r, expiresIn: o["expires_in"] as? Int ?? 3600, roster: roster,
                          ownerID: o["owner_id"] as? String ?? "", corePub: o["core_pub"] as? String ?? "")
    }

    /// 旧 Core 回 400（不认 platform=ios）就改报 web 再试一次
    static func withLegacy<T>(_ device: DeviceIdentity, _ call: (DeviceIdentity) async throws -> T) async throws -> T {
        do { return try await call(device) } catch let e as CoreError where e.isBadRequest && device.platform != DeviceIdentity.legacyPlatform {
            return try await call(device.legacy())
        }
    }

    /// 免登录（局域网 auto_login）；rejoin = 被移除后用户点「重新连接」
    static func login(_ base: String, device: DeviceIdentity, rejoin: Bool = false) async throws -> AuthResult {
        try await withLegacy(device) { d in
            var body = d.loginFields
            body["passphrase"] = ""
            if rejoin { body["rejoin"] = true }
            return try parseAuth(await post(base, "/v1/auth/login", body))
        }
    }

    /// 新设备从公网登录：拿 6 位确认码，等已登录设备允许
    static func loginRequest(_ base: String, device: DeviceIdentity) async throws -> (id: String, secret: String, code: String) {
        try await withLegacy(device) { d in
            let o = try await post(base, "/v1/auth/login_request", d.loginFields)
            guard let id = o["request_id"] as? String, let sec = o["secret"] as? String, let code = o["code"] as? String else { throw CoreError.bad("login_request") }
            return (id, sec, code)
        }
    }

    static let loginWaitS = 20
    /// approved 返回令牌；pending 返回 nil；denied / expired 抛 .remote(status, "")
    static func loginPoll(_ base: String, id: String, secret: String) async throws -> AuthResult? {
        guard let o = try? await post(base, "/v1/auth/login_poll", ["request_id": id, "secret": secret, "wait_s": loginWaitS],
                                      timeout: TimeInterval(loginWaitS + 10)) else { return nil }
        return try pollResult(o)
    }

    static func pollResult(_ o: [String: Any]) throws -> AuthResult? {
        switch o["status"] as? String {
        case "approved": return try parseAuth(o)
        case let s? where s == "denied" || s == "expired": throw CoreError.remote(s, "")
        default: return nil
        }
    }

    static func refresh(_ base: String, token: String, nodeID: String) async throws -> AuthResult {
        try parseAuth(await post(base, "/v1/auth/refresh", ["refresh_token": token, "node_id": nodeID]))
    }
}
