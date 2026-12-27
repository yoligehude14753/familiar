// 冷启动提速（不在家时重启后约 30 s 才出内容）：
// 1. 还没令牌时先并发探一轮名册（RoutePick，约 1 s），刷新 / 登录先打探通的、再打上次连上的，记过不通的放最后——以前按名册顺序串行，局域网不通要白等 10 s 超时；
//    探到的入口 warmSeconds 内直接给选路用，不再探第二轮；刷新成功就把它设成 activeURL，页面和原生长连接同时开始。
// 2. 非本机核的名册排除回环。页面只从应用包加载，Core 地址只用于连接。
// 3. 包内文档首次进入会话时恢复上次的聊天路由。
// 测试：macos/scripts/test_cold_start.sh
import Foundation

enum ColdStart {
    /// 并发探测选出的入口留给紧接着的选路复用的时长（刷新令牌一般一两秒内回）
    static let warmSeconds: TimeInterval = 10

    /// 登录 / 刷新的尝试顺序（targets 已展开 httpBases、去重）：prefer 里在 targets 中的按给的顺序排前，记过不通的挪到最后，其余保持原顺序
    static func authOrder(_ targets: [String], prefer: [String], unreachable: (String) -> Bool) -> [String] {
        var seen = Set<String>()
        let all = (prefer.filter(targets.contains) + targets).filter { seen.insert($0).inserted }
        let late = all.filter { unreachable($0) && !prefer.contains($0) }
        return all.filter { !late.contains($0) } + late
    }

    /// 给 web 的名册：没连在本地核时去掉本机回环 / 本地核条目
    static func webRoster<E>(_ roster: [E], onLocal: Bool, isLocal: (E) -> Bool) -> [E] {
        onLocal ? roster : roster.filter { !isLocal($0) }
    }

    /// 要记的聊天路由：聊天页只留会话 s（去掉 m 等定位参数），主聊天是 "chat"；新旁聊草稿（s=new）和别的页面返回 nil（不改记下的）。
    static func chatRoute(_ url: URL?) -> String? {
        guard ShellTrust.isEntry(url), let f = url?.fragment, f.hasPrefix("/") else { return nil }
        let parts = f.dropFirst().split(separator: "?", maxSplits: 1, omittingEmptySubsequences: false).map(String.init)
        guard parts.first == "chat" else { return nil }
        let sid = URLComponents(string: "?" + (parts.count > 1 ? parts[1] : ""))?.queryItems?.first { $0.name == "s" }?.value ?? ""
        if sid == "new" { return nil }
        if sid.isEmpty || sid == "main" { return "chat" }
        var q = URLComponents(); q.queryItems = [URLQueryItem(name: "s", value: sid)]
        return "chat?" + (q.percentEncodedQuery ?? "")
    }

    /// 第一次加载时注入（文档开始时跑，页面路由还没读 hash）：页面没带路由才换成上次的会话；上次就在主聊天不用换
    static func resumeScript(_ route: String?) -> String? {
        guard let r = route, r != "chat", r.hasPrefix("chat?"),
              let d = try? JSONSerialization.data(withJSONObject: ["#/" + r]) else { return nil }
        let lit = String(decoding: d, as: UTF8.self)
        return "(function(h){var c=location.hash;if(!c||c==='#'||c==='#/'){history.replaceState(history.state,'',location.pathname+location.search+h)}})(\(lit)[0]);"
    }

    /// 上次打开的聊天会话（chatRoute 的结果）
    static var lastChat: String? {
        get { UserDefaults.standard.string(forKey: "pam.coldstart.last_chat") }
        set { UserDefaults.standard.set(newValue, forKey: "pam.coldstart.last_chat") }
    }
}
