// APNs 推送的端上约定（通知不带任何按钮：规矩《审批卡》《付款确认》，点开卡再批）（proto/CONTRACT.md「站外通知 › iPhone（APNs）」、core/src/pam/initiative/apns.py）：
// 载荷自定义键 familiar{kind, session_id?, message_id?, approval_id?, payment?, request_id?}；静默推送 familiar.dismiss = [collapse-id]，
// 通知的 identifier 就是 apns-collapse-id（s:<会话> / apr:<审批> / login:<请求>），据此撤掉。
// 点通知落到网页的 hash 路由（同 macOS：#/chat?s=<会话>&a=<审批>）；新设备登录的确认框网页自己会弹，落到主聊天即可。
import Foundation

enum PushPayload {
    enum Kind: Equatable {
        case message(session: String, message: String?)
        case approval(id: String, session: String, payment: Bool)
        case login(request: String)
    }

    static func parse(_ userInfo: [AnyHashable: Any]) -> Kind? {
        guard let p = userInfo["familiar"] as? [String: Any] else { return nil }
        let sid = (p["session_id"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? "main"
        switch p["kind"] as? String {
        case "message": return .message(session: sid, message: p["message_id"] as? String)
        case "approval":
            guard let aid = p["approval_id"] as? String, !aid.isEmpty else { return nil }
            return .approval(id: aid, session: sid, payment: p["payment"] as? Bool ?? false)
        case "login": return .login(request: p["request_id"] as? String ?? "")
        default: return nil
        }
    }

    /// 点通知打开哪个页面（网页 hash 路由）
    static func route(_ k: Kind?) -> String {
        func q(_ items: [URLQueryItem]) -> String {
            var c = URLComponents()
            c.queryItems = items
            return items.isEmpty ? "#/chat" : "#/chat?" + (c.percentEncodedQuery ?? "")
        }
        switch k {
        case .message(let sid, _): return q(sid == "main" ? [] : [URLQueryItem(name: "s", value: sid)])
        case .approval(let aid, let sid, _): return q((sid == "main" ? [] : [URLQueryItem(name: "s", value: sid)]) + [URLQueryItem(name: "a", value: aid)])
        case .login, .none: return "#/chat"
        }
    }

    /// 静默推送里要撤掉的通知 identifier
    static func dismissKeys(_ userInfo: [AnyHashable: Any]) -> [String] {
        ((userInfo["familiar"] as? [String: Any])?["dismiss"] as? [Any] ?? []).compactMap { $0 as? String }.filter { !$0.isEmpty }
    }

    static func tokenHex(_ token: Data) -> String { token.map { String(format: "%02x", $0) }.joined() }

    /// 这个包的推送环境：描述文件（embedded.mobileprovision，CMS 包着一段 plist）里 aps-environment = development → sandbox；
    /// TestFlight / App Store 包没有描述文件 → production
    static func apsEnvironment(provision: Data?) -> String {
        guard let d = provision,
              let start = d.range(of: Data("<?xml".utf8)),
              let end = d.range(of: Data("</plist>".utf8), in: start.lowerBound..<d.endIndex),
              let plist = try? PropertyListSerialization.propertyList(from: d.subdata(in: start.lowerBound..<end.upperBound), format: nil) as? [String: Any],
              let ent = plist["Entitlements"] as? [String: Any]
        else { return "production" }
        return ent["aps-environment"] as? String == "development" ? "sandbox" : "production"
    }

    /// live_token：审批实时活动的 push-to-start token（iOS 17.2 起才有；旧 Core 不认这个键，照常登记）
    static func registerParams(token: String, env: String, liveToken: String? = nil) -> [String: Any] {
        var p: [String: Any] = ["token": token, "env": env]
        if let l = liveToken, !l.isEmpty { p["live_token"] = l }
        return p
    }
}
