// 冷启动提速（不在家时重启后约 30 s 才出内容）：
// 1. 还没令牌时先并发探一轮名册（RoutePick，约 1 s），刷新 / 登录先打探通的、再打上次连上的，记过不通的放最后——以前按名册顺序串行，局域网不通要白等 10 s 超时；
//    探到的入口 warmSeconds 内直接给选路用，不再探第二轮；刷新成功就把它设成 activeURL，页面和原生长连接同时开始。
// 2. 本次运行第一次加载页面用 WebKit 缓存里的入口页（index.html 是 no-cache，每次回源；tailnet 走 DERP 时光这一个请求就好几秒），
//    页面出来后后台取一次最新入口页，主脚本对不上（Core 发了新版）就整页从源站重载。
// 3. 给 web 的名册去掉本机回环 / 本地核：令牌是云端 Core 发的，web 却把回环当局域网最先连，被拒后再选一轮。
// 4. 回到上次打开的会话（0.3.9.1 M16）：页面路由变了就记下最近的聊天会话（原生记，不随前端地址换 localStorage 丢）；
//    本次运行第一次加载、页面自己没带路由时，文档开始前把 hash 换成它，页面一出来就在那段旁聊，不先闪主聊天。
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

    /// 页面请求：本次运行第一次加载先用缓存（没缓存照常回源）；换入口、重试照常按 Cache-Control 回源
    static func pageRequest(_ url: URL, firstLoad: Bool) -> URLRequest {
        URLRequest(url: url, cachePolicy: firstLoad ? .returnCacheDataElseLoad : .useProtocolCachePolicy)
    }

    /// 入口页（或已加载页面的脚本地址）里的主脚本文件名 index-<hash>.js
    static func indexScript(_ s: String) -> String? {
        s.range(of: #"index-[A-Za-z0-9_-]+\.js"#, options: .regularExpression).map { String(s[$0]) }
    }

    /// 缓存页是不是旧构建：两边都认得出主脚本且不同才算（取不到最新入口页、页面没主脚本时不动）
    static func stale(loadedScript: String, freshHTML: String) -> Bool {
        guard let a = indexScript(loadedScript), let b = indexScript(freshHTML) else { return false }
        return a != b
    }

    /// 要记的聊天路由：聊天页只留会话 s（去掉 m 等定位参数），主聊天是 "chat"；新旁聊草稿（s=new）和别的页面返回 nil（不改记下的）。
    /// 包内会话页（纯中继回落的 app://familiar/index.html，firstOpen=false）和 Core 托管的 http(s) 页同一个路由形状。
    static func chatRoute(_ url: URL?) -> String? {
        guard let u = url, let s = u.scheme?.lowercased(), let f = u.fragment, f.hasPrefix("/") else { return nil }
        let bundled = s == "app" && u.host?.lowercased() == "familiar"
        guard s == "http" || s == "https" || bundled else { return nil }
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

    /// 上次连上的入口（下次冷启动登录 / 刷新先试它）
    static var lastGood: String? {
        get { UserDefaults.standard.string(forKey: "pam.coldstart.last_entry") }
        set { UserDefaults.standard.set(newValue, forKey: "pam.coldstart.last_entry") }
    }
}
