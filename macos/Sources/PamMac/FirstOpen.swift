// 首次分流页的纯逻辑（无 UI、无 AppKit 依赖，FirstOpenView 调用）：万能粘贴框的识别（加入链接 / 算力链接 / 入口地址）、
// 共享算力链接识别与规范化、加入链接的并发探路选路与逐条诊断（先并发 GET /v1/health 选一条入口，再用它做那唯一一次握手）。
// 测试：bash macos/scripts/test_first_open.sh
import Foundation

enum FirstOpen {
    /// 分流页开着时点开了算力链接（AppState.openShareLink 发）：分流页翻到「在这台电脑上安装并开始」
    static let shareCodePending = Notification.Name("pam.firstopen.shareCodePending")
    static let joinLinkPending = Notification.Name("pam.firstopen.joinLinkPending")

    // 算力链接契约（proto/codes.json）在本端的落点：前缀 / 分组 / 组数 / 字母表各只有这一处，
    // 正则与归一化都从它们拼出来，不再各自写死一份（改名或换字母表时漏改一处就是两端认不出同一个算力链接）。
    // ops/ci/gen_codes.py --check-platforms 静态比对这四个常量与本端用法（macos 不在本机跑单测）。
    static let prefix = "FAMILIAR"
    /// 改名前的历史前缀（旧包发出去的口令，唯一真源是 core/src/pam/data/pre_rename_identity.json 的 share_code_prefixes）：
    /// 输入宽容、输出规范 —— 认得出旧口令，规范化后一律用 prefix。剥前缀按长度降序，长的先试（短的可能只是长的子串）。
    static let historicPrefixes = ["PUSE"]
    /// 剥前缀用的全集：历史前缀 + 当前前缀，长度降序（同 Core codes.all_prefixes / web codes.generated 的 ALL_PREFIXES）
    static let stripPrefixes = (historicPrefixes + [prefix]).sorted { $0.count > $1.count }
    static let group = 4
    static let groups = 4
    static let alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    /// 输入侧字符类：字母表 + 归一化时会折成本体字符的 O I L（Crockford base32 里没有这三个字母）
    static let codeClass = "[0-9A-TV-Z]"
    /// 连字符变体（组与组之间允许出现，归一化时整个删掉）：ASCII -（U+002D）、U+2010 HYPHEN、
    /// U+2011 NON-BREAKING HYPHEN（旧版网页把 - 换成它显示，屏幕 / 转发文本里最常见）、U+2012 FIGURE DASH、
    /// U+2013 EN DASH、U+2212 MINUS SIGN、U+FF0D FULLWIDTH HYPHEN-MINUS（全角 －）。
    /// 故意不折 U+2014（em dash 是破折号）与 U+FF0F（全角斜杠）：字符类与 Python / JS / Kotlin 四端逐字一致。
    static let hyphenVariants = ["-", "\u{2010}", "\u{2011}", "\u{2012}", "\u{2013}", "\u{2212}", "\u{FF0D}"]
    /// 分隔字符类的内容：空白 + 连字符变体（`-` 放在字符类里要转义，其余是普通字符，直接按字面拼）
    static let separatorChars = "\\s" + hyphenVariants.map { $0 == "-" ? "\\-" : $0 }.joined()
    /// 组与组之间允许的分隔（字符类，配 codePattern 用）
    static let separatorClass = "[" + separatorChars + "]"
    /// 算力链接形状：(当前前缀 | 历史前缀) + groups 组、每组 group 位，组间允许空白 / 连字符变体
    /// （同 web findCode、Android ShareCode.find、Windows share-code.ts）
    static let codePattern = "(?:" + stripPrefixes.joined(separator: "|") + ")(?:" + separatorClass + "*" + codeClass + "{\(group)}){\(groups)}"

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
        // 裸口令（契约 4 第 4 步）同样不能当地址：否则它会被改写成 http://<16 位本体> 拿去连
        guard !t.isEmpty, shareCode(in: t) == nil, joinLinkRange(in: t) == nil, bareCode(t) == nil else { return nil }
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

    /// firstopen.entry 填的是中继入口（<relay>/h/<host_id>）：中继不托管 HTTP、也不做免登录；没有会话且没有
    /// 可用的刷新令牌 + Noise 公钥时，直接 completeFirstRun() 只会把用户推进连接遮罩死锁，应留在首屏给出明确错误。
    static func relayEntryNeedsSession(hostId: String?, hasSession: Bool, hasRefreshToken: Bool, hasCorePub: Bool = false) -> Bool {
        guard let h = hostId, !h.isEmpty else { return false }
        if hasSession { return false }
        return !(hasRefreshToken && hasCorePub)
    }

    /// 输入框里写了东西但认不出（既不是加入链接、算力链接，也不是入口地址）：框下必须说一句为什么（同 web parseEntryInput）。
    /// 只剩两种说法：看着像算力链接、但没写全 / 抄错 → .code；其余认不出 → .link。空着 / 认得出 → nil。
    /// （四选一和「使用朋友分享的算力」子页都已经删掉，所以这里没有入口分流的分支，也没有 share 参数那套两套说法）
    enum EntryHint: Equatable { case code, link }

    /// 看着是算力链接、但没写全 / 抄错的文字：前缀开头、后面只有字母数字和连字符 / 空格（没有 . : / 这些地址才有的符号）。
    /// 这种输入不当地址（否则会被改写成 http://<链接> 并跳去别的页）
    static func looksLikeBrokenCode(_ text: String) -> Bool {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard shareCode(in: t) == nil else { return false }
        // 前缀可以是当前的或历史的（stripPrefixes）；后面只剩字母数字 / 空白 / 连字符变体（带 . : / 这些地址符号的就不算）
        let broken = "^(?:" + stripPrefixes.joined(separator: "|") + ")" + separatorClass + "+[A-Za-z0-9" + separatorChars + "]*$"
        return t.range(of: broken, options: [.regularExpression, .caseInsensitive]) != nil
    }

    /// 认不出时框下那句话的唯一判断处（FirstOpenView.hint 直接用它，单测也走它）：认得出（加入链接 / 算力链接 / 入口地址）返回 nil。
    /// 顺序是重点：先把「前缀 + 纯字母数字和连字符」这种形状按没写全的算力链接说（否则它会被当成一个主机名去连），
    /// 再让位于真正的地址（带点 / 端口 / 路径的写法 looksLikeBrokenCode 已经认不出）。
    /// 这里只是提示，不拦操作：框里的地址照样可以点「继续」
    static func entryHint(_ text: String) -> EntryHint? {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        // 裸口令整段贴进来也是「认出来了」：不再提示要贴加入链接
        guard !t.isEmpty, parseJoin(t) == nil, shareCode(in: t) == nil, bareCode(t) == nil else { return nil }
        if looksLikeBrokenCode(t) { return .code }
        return parseEntry(t) == nil ? .link : nil
    }

    // MARK: 首屏只有一个「粘贴」口（点开「连接我已有的 Agent Computer」才出现）：贴进来的那段文字是什么

    /// 粘贴口里那段文字的类型。首屏按它决定下一步，不再让用户选「我要用哪种链接」：
    ///   join       加入链接（familiar://join#… / https://…#join=…）→ 直接加入；
    ///   shareCode  算力链接（FAMILIAR-…）→ 不是加入链接，提示一键转本机装（本机核装好后自动接上这条算力）；
    ///   apiKey     模型的 API Key（sk-…）→ 提示先装本机，再在 设置 › 模型 里填；
    ///   entry      入口地址（http(s)://…）→ 存成自选入口；
    ///   brokenCode 看着像算力链接但没写全；brokenLink 其余认不出的文字。
    /// 顺序是重点：`sk-…` 也长得像一个主机名，必须排在 parseEntry 前面，否则会被当成地址去连。同 web FirstOpen 的 classify
    enum PasteKind: Equatable { case join, shareCode, apiKey, entry, brokenCode, brokenLink }

    /// 粘贴口认这一句（FirstOpenView.submit 唯一的分流处，单测也走它）：空着返回 nil。
    /// 顺序是重点，和 entryHint 同一套判断：`FAMILIAR-…` 没写全时也是一个合法主机名，必须先按「没写全的算力链接」认出来，
    /// 否则它会被改写成 http://FAMILIAR-… 当成入口地址去连（`sk-…` 同理，排在 parseEntry 前面）
    static func pasteKind(_ text: String) -> PasteKind? {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return nil }
        if parseJoin(t) != nil { return .join }
        if shareCode(in: t) != nil { return .shareCode }
        if apiKey(in: t) != nil { return .apiKey }
        if looksLikeBrokenCode(t) { return .brokenCode }
        if parseEntry(t) != nil { return .entry }
        // 契约 4 第 4 步（join → 带前缀的口令 → 纯 URL → 整段 16 位裸本体）：parseEntry 已经把裸本体让出来了，
        // 走到这里的 16 位非纯数字本体就是一条算力口令 —— 与带前缀的口令同一个去向（转本机装，装好自动接上）
        if bareCode(t) != nil { return .shareCode }
        return .brokenLink
    }

    // MARK: 裸口令（契约 4 第 4 步）

    /// 用户只贴了 16 位本体、没有 FAMILIAR- 前缀（`7KQ2X9M34N8PA2BQ` / `7KQ2-X9M3-4N8P-A2BQ` / `7kq2 x9m3 4n8p a2bq`）。
    /// **只认输入框整段文本**：去掉分隔（空白 + 连字符变体）后恰好 16 位、不是纯数字（/^\d{16}$/）、
    /// 每位都是 Crockford Base32 的字符（O→0、I/L→1 先折），返回规范形 FAMILIAR-XXXX-XXXX-XXXX-XXXX。
    /// 剪贴板 / 自由文本扫描（shareCode）不放宽 —— 那里只认带前缀的完整口令（契约 4 明文要求）。
    /// 出现地址符号（. : / @ 等）、多一位少一位、全数字，一律不认，交给地址 / 「认不出」那两条路
    static func bareCode(_ text: String?) -> String? {
        guard let raw = text else { return nil }
        let t = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty, shareCode(in: t) == nil else { return nil }
        var out: [Character] = []
        for ch in t.uppercased() {
            if ch.isWhitespace || hyphenVariants.contains(String(ch)) { continue }
            let c: Character = ch == "O" ? "0" : (ch == "I" || ch == "L") ? "1" : ch
            guard alphabet.contains(c) else { return nil }
            out.append(c)
        }
        guard out.count == groups * group, !out.allSatisfy({ $0.isNumber }) else { return nil }
        let body = String(out)
        let parts = stride(from: 0, to: body.count, by: group).map { i -> String in
            let start = body.index(body.startIndex, offsetBy: i)
            let end = body.index(start, offsetBy: group)
            return String(body[start..<end])
        }
        return prefix + "-" + parts.joined(separator: "-")
    }

    /// 输入框整段文本里的算力口令：带前缀的优先（自由文本里的也认），其次 16 位裸本体；规范形，没有返回 nil
    static func shareCodeCandidate(in text: String?) -> String? {
        shareCode(in: text).map(normalizeCode) ?? bareCode(text)
    }

    // MARK: 团队邀请（与加入链接语义相反，不能混）

    /// 团队邀请（`familiar://invite#…`、`#invite=<token>`）：host 归一化后**精确等于** `invite`。
    /// 不许写前缀 / 通配判断（`join` 与 `invite` 长得像、语义相反，判错就把配对入口当团队功能摘掉了；docs/design/nogroup-variant.md §4 防坑）
    static func isTeamInvite(_ url: URL) -> Bool {
        url.host?.trimmingCharacters(in: CharacterSet(charactersIn: ".")).lowercased() == "invite"
    }

    /// 模型的 API Key（`sk-…`，含 sk-ant-… / sk-proj-… 这些写法）：它只能填在 设置 › 模型，不能当加入链接用。
    /// 只看形状不看真假，长度 ≥ 8 才算（免得把随手敲的「sk-abc」当成 Key 拦下）；原文不外传、不落盘
    static func apiKey(in text: String?) -> String? {
        guard let t = text?.prefix(4096),
              let r = t.range(of: "(?<![A-Za-z0-9_-])sk-[A-Za-z0-9_-]{8,}", options: .regularExpression) else { return nil }
        return String(t[r])
    }

    /// 贴完之后的收尾（纯逻辑，FirstOpenView.submit 只照做）：算力链接 / API Key 不该继续躺在框里，但「清空输入框」
    /// 不能被当成「用户改字」——SwiftUI 里程序置空和用户敲字都走 onChange，以前就是在这里把刚设好的纠偏提示
    /// （API Key 那条连「先在这台电脑上装好」按钮）一起抹掉的。清不清框、留什么提示，全在这一处定。
    struct PasteAction: Equatable {
        /// 清空输入框（算力链接 / API Key 贴完就该离开框）
        let clearsInput: Bool
        /// 框下留下的纠偏提示类型（nil = 没有）：.shareCode 转本机装 / .apiKey 先装本机再填 Key
        let advice: PasteKind?
        /// 提示句（用户在框下看到的那一行）；nil = 没有
        let message: String?
    }

    /// 每种分类贴完之后怎么收尾（单测钉住「清了框还留着提示」这条，视图里测不出来）
    static func pasteAction(_ kind: PasteKind) -> PasteAction {
        switch kind {
        case .shareCode:
            return PasteAction(clearsInput: true, advice: .shareCode,
                               message: L("这是算力链接，不是加入链接：先在这台电脑上装好 Familiar，装完自动接上它（点上面的「安装并自动接上算力」）。"))
        case .apiKey:
            return PasteAction(clearsInput: true, advice: .apiKey,
                               message: L("这是模型的 API Key，不是加入链接。先在这台电脑上装好 Familiar，再在 设置 › 模型 里填它。"))
        case .join, .entry, .brokenCode, .brokenLink:
            return PasteAction(clearsInput: false, advice: nil, message: nil)
        }
    }

    /// 加入链接（proto/CONTRACT.md「扫码加入」，服务器上出现的那一条）：`familiar://join#<base64url(JSON)>` 或同源网页入口
    /// `https://<入口>#join=<base64url(JSON)>`（web_link，H5 / 手机扫码用同一份载荷），
    /// JSON = {v:1, t:配对令牌, r:[{url, kind}] 名册, k:core_pub, h:host_id, s?:算力链接}。
    /// 同 web lib/join.ts parseJoinLink、Android net/JoinLink.kt
    struct Join: Equatable {
        struct Addr: Equatable { let url: String; let kind: String? }
        let token: String
        let roster: [Addr]
        let corePub: String
        let hostId: String
        /// 载荷里可选的 `s`（契约 CONTRACT-1plusn §3.1）：机主生成这条加入链接时顺带带上的算力链接，规范形。
        /// 有它就在配对成功后自动接上这条算力（写 Store.pendingShareCode，本机核/页面接着问一次「接受算力分享」），
        /// 全链路手动输入链接保持 ≤ 1 次；没带 / 认不出（老端写空、抄错）就是 nil，行为与今天完全一致。
        let shareCode: String?
    }

    /// 文字里加入链接那一段的位置（只看形状，不校验内容）；粘贴时用它把链接从一段话里取出来。
    /// scheme 由变体决定（familiar / familiar-official / familiar-gov …，Core 按自己变体生成），这里只认「<scheme>://join[/?]#」这个形状，
    /// 内容靠令牌 + core_pub 钉住。三处以前会漏：scheme 里的 `+` `.` `-`（`familiar-official://`）、join 后面多一个 `/`
    /// （Windows 外壳把 `<scheme>://join#…` 规范成 `<scheme>://join/#…`）或 `?`、以及全大写（`FAMILIAR://JOIN#…`）。
    /// 与 web lib/join.ts 的 `RE` 同一形状
    static func joinLinkRange(in text: String) -> Range<String.Index>? {
        if let r = text.range(of: "(?<![A-Za-z0-9+.-])[A-Za-z][A-Za-z0-9+.-]{1,31}://join[/?]?#[A-Za-z0-9_-]+=*",
                              options: [.regularExpression, .caseInsensitive]) { return r }
        // 同源网页入口的写法（Core /v1/health 的 web_link、下载页给的链接）：https://<入口>#join=<base64url>
        return text.range(of: "https?://[^\\s<>\"'`]+#join=[A-Za-z0-9_-]+=*", options: [.regularExpression, .caseInsensitive])
    }

    /// 一条加入链接里的载荷（不含 `#` / `#join=` 前缀）；两种写法都取出同一段 base64url
    static func joinPayload(_ link: String) -> String? {
        if let r = link.range(of: "#join=", options: .caseInsensitive) { return String(link[r.upperBound...]) }
        guard let h = link.firstIndex(of: "#") else { return nil }
        return String(link[link.index(after: h)...])
    }

    /// 文字里（整条或夹在一段话里）的加入链接；不是 v1、缺令牌、core_pub 不是 32 字节、名册为空都返回 nil
    static func parseJoin(_ text: String) -> Join? {
        guard let r = joinLinkRange(in: text), let payload = joinPayload(String(text[r])),
              let d = b64url(payload),
              let o = try? JSONSerialization.jsonObject(with: d) as? [String: Any],
              (o["v"] as? NSNumber)?.intValue == 1, let t = o["t"] as? String, !t.isEmpty,
              let k = o["k"] as? String, b64url(k)?.count == 32 else { return nil }
        let roster = (o["r"] as? [[String: Any]] ?? []).compactMap { e -> Join.Addr? in
            guard var u = e["url"] as? String, !u.isEmpty else { return nil }
            while u.hasSuffix("/") { u.removeLast() }
            return Join.Addr(url: u, kind: e["kind"] as? String)
        }
        guard !roster.isEmpty else { return nil }
        // 可选的 `s`：只认得出是算力链接的才算（带署名 &from=… 的也照认），其余（空串、抄错）当没带
        let share = (o["s"] as? String).flatMap { raw in shareCode(in: raw).map(normalizeCode) }
        return Join(token: t, roster: roster, corePub: k, hostId: o["h"] as? String ?? "", shareCode: share)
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

    // MARK: 并发探路（先 GET /v1/health 选一条入口，再用它做那唯一一次握手）

    /// 一条线路的探路结果（GET /v1/health）：并发探完之后用 pickLine 选胜出者，一条都不通时用 diagnosis 逐条说清为什么
    struct LineProbe: Equatable {
        let url: String
        let kind: String?
        /// true = 这条入口现在能接会话（/v1/health 200 且 serving）；false = 探到上限没答话 / 不 serving；
        /// nil = 还没探完（收口时被放弃的那条：已经有一条更该用的线路了）
        let up: Bool?
        /// 探测耗时（毫秒）；不通时就是耗到这条线路的探测上限
        let ms: Int
    }

    /// 一条入口的探测上限：局域网 / 明文 http 3 s、https（可能经 Cloudflare 中继）8 s。
    /// 与 CoreHTTP.health 同一个口径（RouteStats.probeTimeout），不在这里另写一份
    static func probeLimit(_ url: String) -> TimeInterval { RouteStats.probeTimeout(url) }

    /// 名册里每条入口同时探一次 /v1/health（GET 而不是握手：探路绝不消耗一次性 pairing_token），顺序同名册。
    /// 结果一旦不会被翻盘就立刻收口，不等那些注定用不上的慢线路（局域网 20 ms 就通、https 中继还要探满 8 s 的那种）；
    /// 收口时没回来的线路记 up = nil（诊断里说「这次没等它探完」）。probe 由调用方注入（FirstOpenView 传真探，单测传假的）
    static func probeRoster(_ roster: [Join.Addr], probe: @escaping @Sendable (String) async -> Bool) async -> [LineProbe] {
        guard !roster.isEmpty else { return [] }
        var out = roster.map { LineProbe(url: $0.url, kind: $0.kind, up: nil, ms: 0) }
        var pending = Set(roster.indices)
        // 每条入口一个独立任务（同 RoutePick.pick：收口后没回来的照常跑完，结果直接丢掉，不拖住这次加入）
        var cont: AsyncStream<(Int, LineProbe)>.Continuation!
        let stream = AsyncStream<(Int, LineProbe)> { cont = $0 }
        let c = cont!
        for (i, a) in roster.enumerated() {
            Task.detached { c.yield((i, await probeOne(a.url, kind: a.kind, probe: probe))) }
        }
        for await (i, p) in stream {
            out[i] = p
            pending.remove(i)
            if decided(out, pending: pending) { break }
        }
        c.finish()
        return out
    }

    /// 还能不能被翻盘：已经有一条探通了，而且没有「比它档位更低」的线路还在探 → 现在选出来的就是最终结果。
    /// 同档还在探的不等（同一台 Core 同一档入口，先回的那条已经能用：名册里的局域网不会被另一条局域网的慢探测拖住）
    static func decided(_ probes: [LineProbe], pending: Set<Int>) -> Bool {
        guard let best = pickLine(probes) else { return pending.isEmpty }
        let tier = RoutePick.tier(probes[best].kind)
        return !pending.contains { RoutePick.tier(probes[$0].kind) < tier }
    }

    /// 一条入口：探一次，到上限还没回就算不通。URLSession 的 timeoutInterval 不保证到点就断（DNS 卡住、TLS 慢握手照样挂着），
    /// 所以在这里用「probe 与 sleep 抢」兜住上限：到点立刻返回，不把整次加入拖到 30 s 握手超时
    static func probeOne(_ url: String, kind: String?, probe: @escaping @Sendable (String) async -> Bool) async -> LineProbe {
        let limit = probeLimit(url)
        let t0 = Date()
        let up = await withTaskGroup(of: Bool.self) { g -> Bool in
            g.addTask { await probe(url) }
            g.addTask {
                try? await Task.sleep(nanoseconds: UInt64(limit * 1_000_000_000))
                return false
            }
            let first = await g.next() ?? false
            g.cancelAll()  // 输的那一边取消掉：URLSession 的请求按取消退出
            return first
        }
        return LineProbe(url: url, kind: kind, up: up, ms: Int(Date().timeIntervalSince(t0) * 1000))
    }

    /// 探通了的线路，按该用的先后排：档位（RoutePick.tier：0 局域网 / 本机 → 1 tailnet / 公网 → 2 中继）低的在前，
    /// 同档探得快的在前（毫秒小者），一样快取名册里靠前的。名册顺序只在这个平手时才起作用。
    /// 首选是第一条；握手失败要顺延下一条（FirstOpenView.join）时也用这个顺序，不是名册顺序。
    static func rankedLines(_ probes: [LineProbe]) -> [Int] {
        probes.indices.filter { probes[$0].up == true }.sorted {
            let a = probes[$0], b = probes[$1]
            let ta = RoutePick.tier(a.kind), tb = RoutePick.tier(b.kind)
            if ta != tb { return ta < tb }
            if a.ms != b.ms { return a.ms < b.ms }
            return $0 < $1
        }
    }

    /// 纯决策：探完之后用哪条入口发起那次唯一握手。nil = 一条都不通（up 还不是 true 的都不算通）。
    /// 档位同 RoutePick.tier（0 局域网 / 本机 → 1 tailnet / 公网 → 2 中继）：局域网通就用局域网，中继只在前面几档都不通时才用
    /// （中继自己回 health、总是最快，但长连接最容易断）；同档取探得最快的（毫秒小者），一样快取名册里靠前的。
    /// 名册顺序只在这个平手时才起作用，不再按顺序死等第一条（旧写法一条地址最多等 30 s 握手超时）。
    /// 排序只在 rankedLines 一处，pickLine 就是它的第一条——顺延重试与首选用同一个顺序，不会两套规则漂移
    static func pickLine(_ probes: [LineProbe]) -> Int? { rankedLines(probes).first }

    /// 握手失败了还能不能换下一条线路再试一次（FirstOpenView.join 只顺延一次）。判断依据是「Core 有没有可能已经消费掉 pairing_token」：
    ///   network（连不上 / 中途断开）：令牌根本没到 Core，换条线路再来有意义；
    ///   refused 且码不是 unauthorized 那一类（too_many / bad_request / 将来新码）：Core 回过话，按 proto/CONTRACT.md 只在成功时消费令牌；
    ///   timeout：Core 可能已经收下令牌，再试只会拿到「已用过」，把真因说成过期（所以不重试）；
    ///   bad_response：帧不对，同样的握手重试结果一样（所以不重试）；
    ///   terminal（白名单里的码，含 unauthorized）：Core 已经给这次加入定了性，换线路也是同一句答复。
    /// 码用的是 ClaimLoginError.code（Core 原样下发的，或按闭码还原出来的稳定码）；terminal 由调用方给 ClaimLoginError.isTerminal。
    static func retryableHandshake(_ code: String, terminal: Bool) -> Bool {
        if terminal { return false }
        switch code {
        case "network": return true
        case "timeout", "bad_response": return false
        case "unauthorized": return false  // 兜底：闭码 4401 还原成 unauthorized 时也别再烧一次握手
        default: return true
        }
    }

    /// 诊断里一行开头的线路类型：局域网 / 本机 / 通道 / 入口（kind 由 Core 生成链接时写进名册；「中继」是禁用词，用户面前只说「通道」）
    static func lineLabel(kind: String?) -> String {
        switch kind {
        case "lan": return L("局域网")
        case "local": return L("本机")
        case "relay": return L("通道")  // 术语表：用户面前只说「通道」，不说「中继」（core/tests/glossary_scan.py 会拦）
        default: return L("入口")
        }
    }

    /// 探路 / 握手都没成时给用户看的逐条诊断（不再是笼统的一句「都连不上」）：开头一句结论 + 每行一条线路（顺序同名册），
    /// 先类型和地址，再说这条为什么没成；一条都不通时最后再加一句该去查什么。winner = 探通了、拿去握手的那条（nil = 探路阶段就一条都不通）；
    /// handshake = 那次握手失败的稳定码（ClaimLoginError.code，如 timeout / unauthorized / too_many）
    static func diagnosis(_ probes: [LineProbe], winner: Int? = nil, handshake: String? = nil) -> String {
        let w = winner.flatMap { probes.indices.contains($0) ? $0 : nil }
        var head = L("链接里的地址都连不上（每条都试过能不能连上）：")
        if let w {
            head = L("%@ %@ 能连上（%d 毫秒），但没建起加密连接（%@）。链接里其他地址这次也没接上：",
                     lineLabel(kind: probes[w].kind), probes[w].url, probes[w].ms, handshake ?? L("未知原因"))
        }
        var lines = probes.enumerated().map { i, p -> String in
            "· " + lineLabel(kind: p.kind) + " " + p.url + "：" + reason(p, isWinner: i == w, handshake: handshake)
        }
        // 一条都不通时补一句能动手的：这条比逐条原因更靠后，不抢每行线路的位置
        if w == nil { lines.append(L("· 确认服务器开着；不在同一个局域网时，电脑上要打开 设置 › 设备 ›「在外面也能连回电脑」。")) }
        return ([head] + lines).joined(separator: "\n")
    }

    /// 一条线路在诊断里那句「为什么没成」
    static func reason(_ p: LineProbe, isWinner: Bool, handshake: String?) -> String {
        if isWinner, let handshake { return L("能连上，但没建起加密连接（%@）", handshake) }
        if p.up == true { return L("能连上，这次没用它") }
        if p.up == nil { return L("这次没等它探完（已经选定另一条线路）") }
        return L("等了 %@ 秒没有答话", String(format: "%.1f", Double(p.ms) / 1000))  // 行首已经有「· 局域网 <地址>：」，这里不再重复「连不上：」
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

    /// 文字里的共享算力链接（FAMILIAR-… / 历史前缀那串原文）（前缀 + 4 组 × 4 位，允许空白 / 连字符变体分隔，不区分大小写）；
    /// 没有返回 nil。形状来自 codePattern（常量拼出来的），同 web lib/shareCode.ts findCode、Android ShareCode.find 的正则；
    /// 只看前 32768 字（A10：以前只扫 4096 字，很长的转发 / 聊天记录里口令在后半段就漏识别了；留上限是防整本剪贴板卡主线程）
    static func shareCode(in text: String?) -> String? {
        guard let t = text?.prefix(32768),
              let r = t.range(of: codePattern, options: [.regularExpression, .caseInsensitive]) else { return nil }
        return String(t[r])
    }

    /// 规范形 前缀-XXXX-XXXX-XXXX-XXXX：大写、去分隔、O→0、I/L→1（同 web findCode / Android ShareCode.find）。
    /// 前缀可以是当前前缀或历史前缀（stripPrefixes）：只剥命中的那个、只剥一次 —— 固定剥 prefix.count 的话旧口令会整体削错位
    static func normalizeCode(_ raw: String) -> String {
        let flat = raw.uppercased().replacingOccurrences(of: "[^0-9A-Z]", with: "", options: .regularExpression)
        let body = stripPrefixes.first(where: { flat.hasPrefix($0) }).map { String(flat.dropFirst($0.count)) } ?? flat
        let fixed = body.replacingOccurrences(of: "O", with: "0").replacingOccurrences(of: "I", with: "1").replacingOccurrences(of: "L", with: "1")
        var parts: [String] = []
        var rest = Substring(fixed)
        while !rest.isEmpty { parts.append(String(rest.prefix(group))); rest = rest.dropFirst(group) }
        return prefix + "-" + parts.joined(separator: "-")
    }

    /// 剪贴板文字 → 要记下的算力链接（没有返回 nil）。handled 是已处理清单（Store.handledShareCodes）：「接受算力分享」同一个链接只问一次，
    /// 问过 / 加过的链接即使还留在剪贴板里，下次启动也不再记
    static func pendingCode(fromClipboard text: String?, handled: [String] = []) -> String? {
        shareCode(in: text).map(normalizeCode).flatMap { handled.contains($0) ? nil : $0 }
    }

    /// 已处理清单加一个算力链接：规范形、最新的在前、去重、最多 cap 条；不是算力链接原样返回
    static func handledCodes(_ list: [String], adding raw: String?, cap: Int = 50) -> [String] {
        guard let code = shareCode(in: raw).map(normalizeCode) else { return list }
        return Array(([code] + list.filter { $0 != code }).prefix(cap))
    }

    /// 和 handledCodes(adding:) 对称：页面把一个算力链接重新交回壳暂存（share.pending.set，用户又贴了一次、点了「先不」后反悔）时，
    /// 从已处理清单里拿掉它，启动读剪贴板时又认得出（同 web shareCode.ts unhandleCode）
    static func handledCodes(_ list: [String], removing raw: String?) -> [String] {
        guard let code = shareCode(in: raw).map(normalizeCode) else { return list }
        return list.filter { $0 != code }
    }

    /// 首屏点「不用这条算力」= 拒绝这条码：记进已处理清单（与页面 `share.pending.clear {handled}` 同一份判据）。
    /// 只清待兑换不够——剪贴板里还留着同一条，装好的页面会经 `clipboard.share_code` 桥再读一次（main.tsx 的
    /// readClipboardCode），下次冷启动 AppState.start 也会再认出它。记下之后三处自动识别都不再提这条码。
    /// 拒绝别的码 / 没有码时原样返回（同 handledCodes(adding:)，只是把用途写明白）
    static func handledCodes(_ list: [String], rejecting raw: String?, cap: Int = 50) -> [String] {
        handledCodes(list, adding: raw, cap: cap)
    }

    /// 换核（设置 ›「用我自己的 Familiar」/ 被移除页换核）后，要不要把「上一次问过的算力链接」重新记成待兑换：
    /// 候选就是已处理清单的第一条——用户明确点过「不用这条算力」的不再进队列（那是显式拒绝，换核不是「改变主意」的信号），
    /// 其余（确认框显示过 / 已经兑换过）照旧重新问一次；换了一条新码时它根本不在拒绝清单里，自然照常进队列。
    /// 用户重新粘贴同一条时，提交那一步会把它从拒绝清单里拿掉（handledCodes(removing:)），之后就又允许再问。
    static func requeueAfterCoreSwitch(handled: [String], rejected: [String]) -> String? {
        guard let code = handled.first, !rejected.contains(code) else { return nil }
        return code
    }

    /// 分享人署名：文字 / 链接里 &from=<昵称>（同 web lib/shareCode.ts findFrom）；% 解码，去控制字符和尖括号，最多 20 字；没有返回 nil
    static func sharer(in text: String?) -> String? {
        guard let t = text?.prefix(32768), let r = t.range(of: "[#&?]from=[^&#\\s]{1,240}", options: .regularExpression) else { return nil }
        let raw = String(t[r]).split(separator: "=", maxSplits: 1).last.map(String.init) ?? ""
        let decoded = (raw.replacingOccurrences(of: "+", with: " ").removingPercentEncoding ?? raw)
            .replacingOccurrences(of: "[\\u0000-\\u001f\\u007f<>]", with: "", options: .regularExpression)
            .trimmingCharacters(in: .whitespaces)
        let v = String(decoded.prefix(20)).trimmingCharacters(in: .whitespaces)
        return v.isEmpty ? nil : v
    }

    /// 交给页面的待兑换算力链接：「链接&from=署名」（页面 findCode 认链接、findFrom 认署名），没署名就只是链接
    static func withSharer(_ code: String, _ from: String?) -> String {
        guard let f = from, let enc = f.addingPercentEncoding(withAllowedCharacters: .alphanumerics) else { return code }
        return code + "&from=" + enc
    }

    /// 算力链接 → 规范链接：familiar://share?code=FAMILIAR-…（分享页「在 Familiar 里打开」）或 https://…/s#FAMILIAR-…；别的链接返回 nil
    static func code(fromLink url: URL) -> String? {
        // 自己的变体 scheme（familiar / familiar-gov，系统只会把注册过的交进来）或 https 分享页；明文 http 不要，
        // 本地协议也不要（file:///tmp/FAMILIAR-… 这种会被当成算力链接，纯属误认）
        guard let scheme = url.scheme?.lowercased(), scheme != "http", scheme != "file" else { return nil }
        let s = url.absoluteString
        return shareCode(in: s.removingPercentEncoding ?? s).map(normalizeCode)
    }
}
