// 浏览器数据源（FAMILIAR C0/C1' 设计 §2.1 C 行）：Safari History.db、Chrome / Edge / Arc / Brave 各 profile 的 History、两家书签。
// 历史是游标型：游标 (visit_time, id)，首次从 90 天前回填，之后每 15 分钟增量，每天把最近 1 天重读一遍对账；
// 90 天前更早的由 history 模式从新到旧读完（游标 h_<键>t / h_<键>id 严格递减，读完记 h_<键>done）。
// 同一个网址一天只有一条观察（0.3.9 C4）：读到某网址的新访问，就把它当天（本机时区）的访问全数一遍，发一条带当天访问次数 visits 和
// 最近访问时间（observed_at）的 browser.visit，raw_ref = <浏览器>:<profile>:day:<日期>:<网址指纹>。次数是当天的绝对值，重读、重推结果一样；
// Core 按 raw_ref 原地更新这一条（见 core/src/pam/ingest/__init__.py put_observations），不再每次访问各存一条。
// 只读 url / title / visit_time（Safari 另读 load_successful），库先复制到临时目录再开（IngestSQLite）；不读 Cookies / Login Data / Web Data。
// URL 里像凭证的查询参数抹成 [redacted]（Ingest.redactURL）。书签是全量快照 + 基线差分。只依赖 Foundation，可单独编译测试。
import Foundation

enum BrowserURL {
    /// 只要网页：chrome://、about:、data:、javascript:、扩展页、file 之外的本地页都不要
    static func keep(_ url: String) -> Bool {
        let l = url.lowercased()
        return l.hasPrefix("http://") || l.hasPrefix("https://")
    }

    static func host(_ url: String) -> String { URLComponents(string: url)?.host ?? "" }
}

/// 共用的游标翻页：(t, id) 严格递增；回填起点 = now - 90 天，对账另用 r_t / r_id 从 now - 1 天重读一遍
enum VisitCursor {
    static func start(_ mode: SyncMode, _ c: [String: String], prefix: String, now: Date) -> (t: Double, id: Int64, key: String) {
        let unix = now.timeIntervalSince1970
        if mode == .reconcile {
            let t = Ingest.epoch(c["r_" + prefix + "t"]) ?? (unix - Ingest.day)
            return (t, Int64(c["r_" + prefix + "id"] ?? "0") ?? 0, "r_" + prefix)
        }
        if mode == .history {
            let t = Ingest.epoch(c["h_" + prefix + "t"]) ?? (unix - Ingest.backfillWindow)
            return (t, Int64(c["h_" + prefix + "id"] ?? "") ?? Int64.max, "h_" + prefix)
        }
        let t = Ingest.epoch(c[prefix + "t"]) ?? (unix - Ingest.backfillWindow)
        return (t, Int64(c[prefix + "id"] ?? "0") ?? 0, prefix)
    }

    /// 写回游标；对账读完（没有下一批）就把 r_ 键清掉，下次对账重新从 1 天前开始
    static func store(_ c: inout [String: String], key: String, t: Double, id: Int64, done: Bool, reconcile: Bool) {
        if reconcile && done { c[key + "t"] = nil; c[key + "id"] = nil; return }
        if key.hasPrefix("h_") { c[key + "done"] = done ? "1" : nil }
        c[key + "t"] = Ingest.fmt(t)
        c[key + "id"] = String(id)
    }
}

// MARK: Safari

final class SafariHistorySource: SyncSource {
    let name = "safari"
    let forwardInterval: TimeInterval = 15 * 60
    let reconcileInterval: TimeInterval = Ingest.day
    let db: URL
    var hasHistory: Bool { true }

    /// Safari 的 visit_time 是 CFAbsoluteTime（2001-01-01 起的秒）
    static let cfEpoch = 978_307_200.0

    init(home: String = NSHomeDirectory()) { db = URL(fileURLWithPath: home + "/Library/Safari/History.db") }
    init(db: URL) { self.db = db }

    func available() -> Bool { FileManager.default.fileExists(atPath: db.path) || FileManager.default.fileExists(atPath: db.deletingLastPathComponent().path) }

    func next(_ mode: SyncMode, cursor: [String: String], limit: Int, now: Date) throws -> IngestBatch {
        let rd = try SQLiteReader(opening: db)
        let st = VisitCursor.start(mode, cursor, prefix: "", now: now)
        let older = mode == .history
        let rows = try rd.query("""
            SELECT v.id AS id, v.visit_time AS t, v.history_item AS item, i.url AS url, v.load_successful AS ok
            FROM history_visits v JOIN history_items i ON i.id = v.history_item
            WHERE \(older ? "v.visit_time < ? OR (v.visit_time = ? AND v.id < ?)" : "v.visit_time > ? OR (v.visit_time = ? AND v.id > ?)")
            ORDER BY \(older ? "v.visit_time DESC, v.id DESC" : "v.visit_time, v.id") LIMIT ?
            """, [st.t - Self.cfEpoch, st.t - Self.cfEpoch, st.id, limit])
        var days = VisitDays(browser: "safari", profile: "default")
        var lastT = st.t, lastID = st.id
        for r in rows {
            let t = (r.dbl("t") ?? 0) + Self.cfEpoch
            lastT = t; lastID = r.i64("id") ?? 0
            let url = r.s("url"), item = r.i64("item") ?? 0
            guard BrowserURL.keep(url), (r.i64("ok") ?? 1) != 0 else { continue }
            let d = VisitDays.day(t)
            guard days.first(item, d.key) else { continue }
            // 这个网址当天全部成功的访问：次数、最近一次的时间和标题
            let all = try rd.query("""
                SELECT visit_time AS t, title FROM history_visits
                WHERE history_item = ? AND visit_time >= ? AND visit_time < ? AND COALESCE(load_successful, 1) != 0 ORDER BY visit_time, id
                """, [item, d.start - Self.cfEpoch, d.end - Self.cfEpoch])
            guard let latest = all.last else { continue }
            days.add(url: url, title: latest.s("title"), day: d.key, visits: all.count, last: (latest.dbl("t") ?? 0) + Self.cfEpoch)
        }
        var c = cursor
        let more = rows.count >= limit
        VisitCursor.store(&c, key: st.key, t: lastT, id: lastID, done: !more, reconcile: mode == .reconcile)
        if older {
            c["h_state"] = more ? "reading" : "done"; c["h_oldest"] = Ingest.fmt(lastT.rounded())
            c["h_left"] = String((try? rd.query("SELECT COUNT(*) AS n FROM history_visits WHERE visit_time < ?", [lastT - Self.cfEpoch]).first?.i64("n")) ?? 0)
        }
        return IngestBatch(items: days.observations(), cursor: c, more: more)
    }
}

/// 一批访问按（网址, 天）合并：同一批里同一个网址同一天只数一次；抹掉凭证参数后相同的网址并成一条（次数相加）
struct VisitDays {
    let browser: String
    let profile: String
    private var seen: Set<String> = []
    private var order: [String] = []
    private var rows: [String: (url: String, title: String, day: String, visits: Int, last: Double)] = [:]

    init(browser: String, profile: String) { self.browser = browser; self.profile = profile }

    /// t 所在的那一天（本机时区）：日期串和起止时间
    static func day(_ t: Double, calendar: Calendar = .current) -> (key: String, start: Double, end: Double) {
        let start = calendar.startOfDay(for: Date(timeIntervalSince1970: t))
        let end = calendar.date(byAdding: .day, value: 1, to: start) ?? start.addingTimeInterval(Ingest.day)
        let c = calendar.dateComponents([.year, .month, .day], from: start)
        return (String(format: "%04d-%02d-%02d", c.year ?? 0, c.month ?? 0, c.day ?? 0), start.timeIntervalSince1970, end.timeIntervalSince1970)
    }

    /// 这一批里第一次碰到库里的这个网址（按库内 id）的这一天：true = 要去数
    mutating func first(_ id: Int64, _ day: String) -> Bool { seen.insert("\(id)|\(day)").inserted }

    mutating func add(url: String, title: String, day: String, visits: Int, last: Double) {
        let clean = Ingest.redactURL(url)
        let k = day + "|" + clean
        let t = title.trimmingCharacters(in: .whitespacesAndNewlines)
        if let r = rows[k] {
            rows[k] = (clean, last >= r.last && !t.isEmpty ? t : r.title, day, r.visits + visits, max(r.last, last))
        } else {
            order.append(k)
            rows[k] = (clean, t, day, visits, last)
        }
    }

    func observations() -> [Observation] {
        order.compactMap { rows[$0] }.map { BrowserObs.visit(browser: browser, profile: profile, url: $0.url, title: $0.title, day: $0.day, visits: $0.visits, last: $0.last) }
    }
}

enum BrowserObs {
    /// 一个网址一天一条：url 已抹过凭证参数；observed_at = 当天最近一次访问；正文不带次数（次数在 [meta] 行），同一网址各天的正文一样
    static func visit(browser: String, profile: String, url: String, title: String, day: String, visits: Int, last: Double) -> Observation {
        let ref = "\(browser):\(profile):day:\(day):\(Ingest.sha256(url).prefix(16))"
        return Observation(kind: "browser.visit", observedAt: Date(timeIntervalSince1970: last),
                           text: title.isEmpty ? url : title + "\n" + url, rawRef: ref,
                           entities: [BrowserURL.host(url)].filter { !$0.isEmpty },
                           meta: ["browser": browser, "profile": profile, "url": url, "title": title, "domain": BrowserURL.host(url),
                                  "day": day, "visits": visits],
                           hashKey: "\(ref)|\(visits)|\(Int(last))")
    }
}

// MARK: Chromium 系（Chrome / Edge / Arc / Brave）

final class ChromiumHistorySource: SyncSource {
    let name: String
    let forwardInterval: TimeInterval = 15 * 60
    let reconcileInterval: TimeInterval = Ingest.day
    var hasHistory: Bool { true }
    let root: URL

    /// visit_time：1601-01-01 起的微秒
    static let webkitEpochOffset = 11_644_473_600.0

    /// 各家用户数据目录（相对 ~/Library/Application Support）
    static let roots: [(String, String)] = [
        ("chrome", "Google/Chrome"), ("edge", "Microsoft Edge"), ("arc", "Arc/User Data"), ("brave", "BraveSoftware/Brave-Browser"),
    ]

    init(name: String, root: URL) { self.name = name; self.root = root }

    static func all(home: String = NSHomeDirectory()) -> [ChromiumHistorySource] {
        roots.map { ChromiumHistorySource(name: $0.0, root: URL(fileURLWithPath: home + "/Library/Application Support/" + $0.1)) }
    }

    /// Default、Profile 1…：目录里有 History 文件的才算
    func profiles() -> [String] {
        let fm = FileManager.default
        guard let kids = try? fm.contentsOfDirectory(atPath: root.path) else { return [] }
        return kids.filter { k in
            (k == "Default" || k.hasPrefix("Profile ")) && fm.fileExists(atPath: root.appendingPathComponent(k).appendingPathComponent("History").path)
        }.sorted()
    }

    func available() -> Bool { !profiles().isEmpty }

    static func unix(_ webkit: Int64) -> Double { Double(webkit) / 1_000_000 - webkitEpochOffset }
    static func webkit(_ unix: Double) -> Int64 { Int64(((unix + webkitEpochOffset) * 1_000_000).rounded()) }

    func next(_ mode: SyncMode, cursor: [String: String], limit: Int, now: Date) throws -> IngestBatch {
        var c = cursor
        var items: [Observation] = []
        var more = false
        let older = mode == .history
        var oldest = Double.infinity, hLeft = 0
        // 多个 profile 轮流：每个 profile 自己一套游标键（p<序号>_），一批里先满的那个决定 more
        for prof in profiles() {
            let left = limit - items.count
            guard left > 0 else { more = true; break }
            let key = "p:" + prof + ":"
            if older, c["h_" + key + "done"] == "1" { continue }
            let st = VisitCursor.start(mode, c, prefix: key, now: now)
            let rd = try SQLiteReader(opening: root.appendingPathComponent(prof).appendingPathComponent("History"))
            let wt = Self.webkit(st.t)
            let rows = try rd.query("""
                SELECT v.id AS id, v.visit_time AS t, v.url AS uid, u.url AS url, u.title AS title
                FROM visits v JOIN urls u ON u.id = v.url
                WHERE \(older ? "v.visit_time < ? OR (v.visit_time = ? AND v.id < ?)" : "v.visit_time > ? OR (v.visit_time = ? AND v.id > ?)")
                ORDER BY \(older ? "v.visit_time DESC, v.id DESC" : "v.visit_time, v.id") LIMIT ?
                """, [wt, wt, st.id, left])
            var days = VisitDays(browser: name, profile: prof)
            var lastT = st.t, lastID = st.id
            for r in rows {
                let t = Self.unix(r.i64("t") ?? 0)
                lastT = t; lastID = r.i64("id") ?? 0
                let url = r.s("url"), uid = r.i64("uid") ?? 0
                guard BrowserURL.keep(url) else { continue }
                let d = VisitDays.day(t)
                guard days.first(uid, d.key) else { continue }
                let agg = try rd.query("SELECT COUNT(*) AS n, MAX(visit_time) AS t FROM visits WHERE url = ? AND visit_time >= ? AND visit_time < ?",
                                         [uid, Self.webkit(d.start), Self.webkit(d.end)]).first
                days.add(url: url, title: r.s("title"), day: d.key, visits: Int(agg?.i64("n") ?? 1), last: Self.unix(agg?.i64("t") ?? r.i64("t") ?? 0))
            }
            items += days.observations()
            let pMore = rows.count >= left
            if pMore { more = true }
            VisitCursor.store(&c, key: st.key, t: lastT, id: lastID, done: !pMore, reconcile: mode == .reconcile)
            if older {
                oldest = min(oldest, lastT)
                hLeft += Int((try? rd.query("SELECT COUNT(*) AS n FROM visits WHERE visit_time < ?", [Self.webkit(lastT)]).first?.i64("n")) ?? 0)
            }
        }
        if older {
            c["h_state"] = more ? "reading" : "done"; c["h_left"] = String(hLeft)
            if oldest < .infinity { c["h_oldest"] = Ingest.fmt(oldest.rounded()) }
        }
        return IngestBatch(items: items, cursor: c, more: more)
    }
}

// MARK: 书签（Safari Bookmarks.plist + Chromium Bookmarks JSON），全量快照 + 基线差分

final class BookmarksSource: SyncSource {
    let name = "bookmarks"
    let forwardInterval: TimeInterval = 15 * 60
    let reconcileInterval: TimeInterval = Ingest.day
    let home: String
    let chromium: [ChromiumHistorySource]

    init(home: String = NSHomeDirectory()) {
        self.home = home
        chromium = ChromiumHistorySource.all(home: home)
    }

    var safariPlist: String { home + "/Library/Safari/Bookmarks.plist" }

    func available() -> Bool { FileManager.default.fileExists(atPath: safariPlist) || chromium.contains { $0.available() } }

    struct Mark { var browser, profile, folder, title, url: String }

    func snapshot() throws -> [Mark] {
        var out: [Mark] = []
        if FileManager.default.fileExists(atPath: safariPlist) {
            do {
                let d = try Data(contentsOf: URL(fileURLWithPath: safariPlist))
                if let root = try PropertyListSerialization.propertyList(from: d, format: nil) as? [String: Any] {
                    Self.walkSafari(root, folder: "", into: &out)
                }
            } catch { throw SQLiteReader.mapped(error) }
        }
        for c in chromium {
            for p in c.profiles() {
                let f = c.root.appendingPathComponent(p).appendingPathComponent("Bookmarks")
                guard let d = try? Data(contentsOf: f), let o = try? JSONSerialization.jsonObject(with: d) as? [String: Any],
                      let roots = o["roots"] as? [String: Any] else { continue }
                for (_, v) in roots.sorted(by: { $0.key < $1.key }) {
                    if let node = v as? [String: Any] { Self.walkChromium(node, browser: c.name, profile: p, folder: "", into: &out) }
                }
            }
        }
        return out
    }

    static func walkSafari(_ n: [String: Any], folder: String, into out: inout [Mark]) {
        let type = n["WebBookmarkType"] as? String ?? ""
        if type == "WebBookmarkTypeLeaf", let url = n["URLString"] as? String, BrowserURL.keep(url) {
            let title = (n["URIDictionary"] as? [String: Any])?["title"] as? String ?? ""
            out.append(Mark(browser: "safari", profile: "default", folder: folder, title: title, url: url))
            return
        }
        // 阅读列表（com.apple.ReadingList）也是书签夹，照收
        let name = n["Title"] as? String ?? ""
        let sub = name.isEmpty || name == "BookmarksBar" || name == "BookmarksMenu" ? folder : (folder.isEmpty ? name : folder + "/" + name)
        for k in n["Children"] as? [[String: Any]] ?? [] { walkSafari(k, folder: sub, into: &out) }
    }

    static func walkChromium(_ n: [String: Any], browser: String, profile: String, folder: String, into out: inout [Mark]) {
        if n["type"] as? String == "url", let url = n["url"] as? String, BrowserURL.keep(url) {
            out.append(Mark(browser: browser, profile: profile, folder: folder, title: n["name"] as? String ?? "", url: url))
            return
        }
        let name = n["name"] as? String ?? ""
        let sub = folder.isEmpty ? name : folder + "/" + name
        for k in n["children"] as? [[String: Any]] ?? [] { walkChromium(k, browser: browser, profile: profile, folder: sub, into: &out) }
    }

    func next(_ mode: SyncMode, cursor: [String: String], limit: Int, now: Date) throws -> IngestBatch {
        let marks = try snapshot()
        let items = marks.map { m -> SnapshotItem in
            let url = Ingest.redactURL(m.url)
            let id = Ingest.sha256("\(m.browser)|\(m.profile)|\(url)").prefix(24)
            let text = (m.title.isEmpty ? url : m.title + "\n" + url) + (m.folder.isEmpty ? "" : "\n" + m.folder)
            let o = Observation(kind: "browser.bookmark", observedAt: now, text: text, rawRef: "\(m.browser):\(m.profile):bookmark:\(id)",
                                entities: [BrowserURL.host(url)].filter { !$0.isEmpty },
                                meta: ["browser": m.browser, "profile": m.profile, "url": url, "title": m.title, "folder": m.folder])
            return SnapshotItem(id: o.rawRef, hash: Ingest.sha256(text), observation: o)
        }
        return BaselineDiff.step(items, cursor: cursor, removedKind: "browser.bookmark.removed", limit: limit, now: now)
    }
}
