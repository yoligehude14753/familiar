// 首次打开页的纯逻辑：入口地址 / 加入链接解析、共享算力口令识别与规范化。
// 从 macos/Sources/PamMac/FirstOpen.swift 原样搬来（同 web lib/join.ts、Android net/JoinLink.kt）。测试：bash ios/scripts/test_familiarkit.sh
import Foundation

enum FirstOpen {
    /// 填完入口后探一次 /v1/health 最多等多久：局域网 http 3 s，https（可能经 Cloudflare）5 s；探不通就回填地址页（AppState.connectEntry）
    static func probeTimeout(_ url: String) -> TimeInterval { url.lowercased().hasPrefix("https://") ? 5 : 3 }

    /// 「我已经有 Familiar 入口」解析结果；FirstOpenView 转成 Store.CustomEntry
    struct Entry: Equatable {
        let url: String
        let hostId: String?
        let corePub: String?
    }

    /// 用户填的入口：http(s) 地址或别人发来的链接。没写协议按 http；中继链接 <relay>/h/<host_id> 带出 host_id；
    /// query / fragment 里的 core_pub=… 一并钉住。保存的地址去掉 query / fragment 和末尾斜杠；不是 http(s) 或没有主机名返回 nil
    static func parseEntry(_ text: String) -> Entry? {
        var t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return nil }
        if !t.lowercased().hasPrefix("http://"), !t.lowercased().hasPrefix("https://") {
            guard !t.contains("://") else { return nil }
            t = "http://" + t
        }
        guard var c = URLComponents(string: t), let scheme = c.scheme?.lowercased(), ["http", "https"].contains(scheme),
              let host = c.host, !host.isEmpty else { return nil }
        let items = (c.queryItems ?? []) + (c.fragment.flatMap { URLComponents(string: "x://x?" + $0)?.queryItems } ?? [])
        let pub = items.first(where: { $0.name == "core_pub" })?.value.flatMap { $0.isEmpty ? nil : $0 }
        c.query = nil; c.fragment = nil; c.scheme = scheme
        guard var url = c.string else { return nil }
        while url.hasSuffix("/") { url.removeLast() }
        var hostId: String?
        if let r = url.range(of: #"/h/([a-z2-7]{16})$"#, options: .regularExpression) { hostId = String(url[r].dropFirst(3)) }
        return Entry(url: url, hostId: hostId, corePub: pub)
    }

    /// 加入链接（proto/CONTRACT.md「扫码加入」，服务器上 pam pair 打出来的）：`familiar://join#<base64url(JSON)>`，
    /// JSON = {v:1, t:配对令牌, r:[{url, kind}] 名册, k:core_pub, h:host_id}。同 web lib/join.ts parseJoinLink、Android net/JoinLink.kt
    struct Join: Equatable {
        struct Addr: Equatable { let url: String; let kind: String? }
        let token: String
        let roster: [Addr]
        let corePub: String
        let hostId: String
    }

    /// 文字里（整条或夹在一段话里）的加入链接；不是 v1、缺令牌、core_pub 不是 32 字节、名册为空都返回 nil
    static func parseJoin(_ text: String) -> Join? {
        guard let r = text.range(of: "familiar://join#[A-Za-z0-9_-]+=*", options: .regularExpression),
              let d = b64url(String(text[r].dropFirst("familiar://join#".count))),
              let o = try? JSONSerialization.jsonObject(with: d) as? [String: Any],
              (o["v"] as? NSNumber)?.intValue == 1, let t = o["t"] as? String, !t.isEmpty,
              let k = o["k"] as? String, b64url(k)?.count == 32 else { return nil }
        let roster = (o["r"] as? [[String: Any]] ?? []).compactMap { e -> Join.Addr? in
            guard var u = e["url"] as? String, !u.isEmpty else { return nil }
            while u.hasSuffix("/") { u.removeLast() }
            return Join.Addr(url: u, kind: e["kind"] as? String)
        }
        guard !roster.isEmpty else { return nil }
        return Join(token: t, roster: roster, corePub: k, hostId: o["h"] as? String ?? "")
    }

    /// 加入成功后交给 AppState 的会话：hello_ok.auth 原样，名册 = 连上的那条（最优先）+ 链接里其余地址 + Core 自己报的（回环地址不要：
    /// 那是服务器自己的 127.0.0.1，在这台 Mac 上会连到别的东西）；core_pub 缺了用链接里的
    static func joinSession(auth: [String: Any], join: Join, worked: Int) -> [String: Any] {
        var s = auth
        let id = join.hostId.isEmpty ? "join" : join.hostId
        var roster: [[String: Any]] = join.roster.enumerated().map { i, a in
            var e: [String: Any] = ["core_id": id, "url": a.url, "priority": i == worked ? -1 : i]
            if let k = a.kind { e["kind"] = k }
            return e
        }
        for e in auth["roster"] as? [[String: Any]] ?? [] {
            guard let u = e["url"] as? String, !isLoopback(u), !roster.contains(where: { ($0["url"] as? String) == u }) else { continue }
            roster.append(e)
        }
        s["roster"] = roster
        if (s["core_pub"] as? String ?? "").isEmpty { s["core_pub"] = join.corePub }
        return s
    }

    static func isLoopback(_ url: String) -> Bool {
        guard let h = URLComponents(string: url)?.host?.lowercased() else { return false }
        return h == "localhost" || h == "::1" || h.hasPrefix("127.")
    }

    static func b64url(_ s: String) -> Data? {
        var b = s.replacingOccurrences(of: "=", with: "").replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
        while b.count % 4 != 0 { b += "=" }
        return Data(base64Encoded: b)
    }

    /// 文字里的共享算力口令原文（FAMILIAR-XXXX-XXXX-XXXX-XXXX，允许空白 / 连字符分隔，不区分大小写）；没有返回 nil。
    /// 同 web lib/shareCode.ts findCode、Android ShareCode.find 的正则；只看前 4096 字
    static func shareCode(in text: String?) -> String? {
        guard let t = text?.prefix(4096), let r = t.range(of: "FAMILIAR[\\s-]*([0-9A-TV-Z]{4}[\\s-]*){3}[0-9A-TV-Z]{4}", options: [.regularExpression, .caseInsensitive]) else { return nil }
        return String(t[r])
    }

    /// 规范形 FAMILIAR-XXXX-XXXX-XXXX-XXXX：大写、去分隔、O→0、I/L→1（同 web findCode / Android ShareCode.find）
    static func normalizeCode(_ raw: String) -> String {
        let body = raw.uppercased().replacingOccurrences(of: "[^0-9A-Z]", with: "", options: .regularExpression).dropFirst(4)  // 去掉 FAMILIAR
        let fixed = String(body).replacingOccurrences(of: "O", with: "0").replacingOccurrences(of: "I", with: "1").replacingOccurrences(of: "L", with: "1")
        var groups: [String] = []
        var rest = Substring(fixed)
        while !rest.isEmpty { groups.append(String(rest.prefix(4))); rest = rest.dropFirst(4) }
        return "FAMILIAR-" + groups.joined(separator: "-")
    }

    /// 剪贴板文字 → 要记下的口令（没有返回 nil）。handled 是已处理清单（Store.handledShareCodes）：「接受算力分享」同一个口令只问一次，
    /// 问过 / 加过的口令即使还留在剪贴板里，下次启动也不再记
    static func pendingCode(fromClipboard text: String?, handled: [String] = []) -> String? {
        shareCode(in: text).map(normalizeCode).flatMap { handled.contains($0) ? nil : $0 }
    }

    /// 已处理清单加一个口令：规范形、最新的在前、去重、最多 cap 条；不是口令原样返回
    static func handledCodes(_ list: [String], adding raw: String?, cap: Int = 50) -> [String] {
        guard let code = shareCode(in: raw).map(normalizeCode) else { return list }
        return Array(([code] + list.filter { $0 != code }).prefix(cap))
    }

    /// 分享人署名：文字 / 链接里 &from=<昵称>（同 web lib/shareCode.ts findFrom）；% 解码，去控制字符和尖括号，最多 20 字；没有返回 nil
    static func sharer(in text: String?) -> String? {
        guard let t = text?.prefix(4096), let r = t.range(of: "[#&?]from=[^&#\\s]{1,240}", options: .regularExpression) else { return nil }
        let raw = String(t[r]).split(separator: "=", maxSplits: 1).last.map(String.init) ?? ""
        let decoded = (raw.replacingOccurrences(of: "+", with: " ").removingPercentEncoding ?? raw)
            .replacingOccurrences(of: "[\\u0000-\\u001f\\u007f<>]", with: "", options: .regularExpression)
            .trimmingCharacters(in: .whitespaces)
        let v = String(decoded.prefix(20)).trimmingCharacters(in: .whitespaces)
        return v.isEmpty ? nil : v
    }

    /// 交给页面的待兑换口令：「口令&from=署名」（页面 findCode 认口令、findFrom 认署名），没署名就只是口令
    static func withSharer(_ code: String, _ from: String?) -> String {
        guard let f = from, let enc = f.addingPercentEncoding(withAllowedCharacters: .alphanumerics) else { return code }
        return code + "&from=" + enc
    }

    /// 口令链接 → 规范口令：familiar://share?code=FAMILIAR-…（口令页「在 Familiar 里打开」）或 https://…/s#FAMILIAR-…；别的链接返回 nil
    static func code(fromLink url: URL) -> String? {
        guard let scheme = url.scheme?.lowercased(), ["familiar", "https"].contains(scheme) else { return nil }
        let s = url.absoluteString
        return shareCode(in: s.removingPercentEncoding ?? s).map(normalizeCode)
    }
}
