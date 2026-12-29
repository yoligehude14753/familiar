// C0 摄取层（Ingest*.swift）的纯逻辑测试：每个 SyncSource 用临时 SQLite / 临时目录造的样本跑，不碰真实的浏览器、邮件、信息库。
// 跑法：bash macos/scripts/test_ingest.sh
import Foundation
import SQLite3

var fails = 0
func check(_ name: String, _ ok: Bool) {
    if !ok { fails += 1 }
    print(ok ? "ok  " : "FAIL", name)
}

let fm = FileManager.default
let tmp = fm.temporaryDirectory.appendingPathComponent("pam-test-ingest-\(UUID().uuidString)")
try! fm.createDirectory(at: tmp, withIntermediateDirectories: true)
defer { try? fm.removeItem(at: tmp) }

func mkdb(_ path: String, _ sql: [String], wal: Bool = false) {
    try? fm.createDirectory(atPath: (path as NSString).deletingLastPathComponent, withIntermediateDirectories: true)
    var db: OpaquePointer?
    precondition(sqlite3_open(path, &db) == SQLITE_OK)
    if wal { sqlite3_exec(db, "PRAGMA journal_mode=WAL", nil, nil, nil) }
    for s in sql {
        var err: UnsafeMutablePointer<CChar>?
        if sqlite3_exec(db, s, nil, nil, &err) != SQLITE_OK { print("SQL 失败：", String(cString: err!), s); fails += 1 }
    }
    sqlite3_close(db)
}

func blob(_ db: String, _ sql: String, _ data: Data) {
    var h: OpaquePointer?, st: OpaquePointer?
    sqlite3_open(db, &h)
    sqlite3_prepare_v2(h, sql, -1, &st, nil)
    _ = data.withUnsafeBytes { sqlite3_bind_blob(st, 1, $0.baseAddress, Int32(data.count), unsafeBitCast(-1, to: sqlite3_destructor_type.self)) }
    sqlite3_step(st); sqlite3_finalize(st); sqlite3_close(h)
}

func run<T>(_ f: @escaping () async -> T) -> T {
    var out: T?
    let sem = DispatchSemaphore(value: 0)
    Task { out = await f(); sem.signal() }
    sem.wait()
    return out!
}

let now = Date()
let unix = now.timeIntervalSince1970

// MARK: 调度：分批、确认后才推进游标、忙时暂停

final class FakeSource: SyncSource {
    let name = "fake"
    let forwardInterval: TimeInterval = 900
    let reconcileInterval: TimeInterval = 86_400
    var total = 450
    var calls: [SyncMode] = []
    func available() -> Bool { true }
    func next(_ mode: SyncMode, cursor: [String: String], limit: Int, now: Date) throws -> IngestBatch {
        calls.append(mode)
        let from = Int(cursor["pos"] ?? "0") ?? 0
        let to = min(total, from + limit)
        let items = (from..<to).map { Observation(kind: "x", observedAt: now, text: "item \($0)", rawRef: "fake:\($0)") }
        var c = cursor; c["pos"] = String(to)
        return IngestBatch(items: items, cursor: c, more: to < total)
    }
}

do {
    let store = IngestCursorStore(url: tmp.appendingPathComponent("cursors.json"))
    let src = FakeSource()
    var published: [Int] = []
    var sent: [(String, [String: String]?)] = []
    var accept = true
    let runner = IngestRunner(sources: [src], store: store) { id, items, cursor in
        published.append(items.count); sent.append((id, cursor))
        return accept
    }
    var busy = true
    runner.isBusy = { busy }
    check("回填批间默认有停顿", runner.batchPause > 0)
    runner.batchPause = 0.05
    var r = run { await runner.runOnce(now: now) }
    check("忙时回填不跑", r["fake"] == 0 && published.isEmpty && runner.status()[0].paused)
    busy = false
    let t0 = Date()
    r = run { await runner.runOnce(now: now) }
    check("回填分三批推完", published == [200, 200, 50] && r["fake"] == 450)
    check("回填批与批之间停一下（最后一批之后不停）", Date().timeIntervalSince(t0) >= 0.1)
    check("推给 Core 的数据源 id、每批带游标", sent.allSatisfy { $0.0 == "mac.fake" } && sent.map { $0.1?["pos"] ?? "" } == ["200", "400", "450"])
    check("最后一批的游标带回填完成", sent.last?.1?["backfill_done"] == "1" && sent[0].1?["backfill_done"] == nil)
    check("游标推进并标回填完成", store.get("fake")["pos"] == "450" && store.get("fake")["backfill_done"] == "1" && store.get("fake")["published"] == "450")
    let reread = IngestCursorStore(url: tmp.appendingPathComponent("cursors.json"))
    check("游标落盘", reread.get("fake")["pos"] == "450")
    let attrs = try? fm.attributesOfItem(atPath: tmp.appendingPathComponent("cursors.json").path)
    check("游标文件 0600", (attrs?[.posixPermissions] as? Int) == 0o600)
    published = []
    r = run { await runner.runOnce(now: now.addingTimeInterval(60)) }
    check("没到增量间隔不跑", r["fake"] == nil && published.isEmpty)
    src.total = 460
    runner.trigger("fake")
    r = run { await runner.runOnce(now: now.addingTimeInterval(61)) }
    check("触发后立即增量", r["fake"] == 10 && src.calls.last == .forward)
    src.total = 470
    accept = false
    runner.trigger("fake")
    r = run { await runner.runOnce(now: now.addingTimeInterval(62)) }
    check("Core 没收（读取已关）：游标不动", store.get("fake")["pos"] == "460" && runner.status()[0].lastError == "core_rejected")
    accept = true
    runner.trigger("fake")
    _ = run { await runner.runOnce(now: now.addingTimeInterval(63)) }
    check("下一轮重推同一批", store.get("fake")["pos"] == "470")
    r = run { await runner.runOnce(now: now.addingTimeInterval(86_400 * 2)) }
    check("对账到期", src.calls.last == .reconcile)
    runner.isEnabled = { _ in false }
    runner.trigger("fake")
    r = run { await runner.runOnce(now: now.addingTimeInterval(86_400 * 3)) }
    check("关掉的源不跑", r.isEmpty)
    runner.isEnabled = { _ in true }
    runner.autoSync = { _ in false }
    runner.trigger("fake")
    r = run { await runner.runOnce(now: now.addingTimeInterval(86_400 * 3)) }
    check("持续同步关：自动轮不跑", r.isEmpty)
    src.total = 475
    let manual = run { await runner.sync("fake", mode: .forward, now: now.addingTimeInterval(86_400 * 3)) }
    check("持续同步关：显式 sync 照跑", manual == 5)

    // 按字节切块
    let big = FakeSource(); big.total = 10
    var chunks: [Int] = []
    var cursors: [[String: String]?] = []
    let r2 = IngestRunner(sources: [big], store: IngestCursorStore(url: tmp.appendingPathComponent("c2.json"))) { _, items, c in chunks.append(items.count); cursors.append(c); return true }
    r2.maxBatchBytes = 300; r2.batchPause = 0
    _ = run { await r2.runOnce(now: now) }
    check("超过字节上限切成多块", chunks.count > 1 && chunks.reduce(0, +) == 10)
    check("游标只随最后一块", cursors.dropLast().allSatisfy { $0 == nil } && cursors.last??["pos"] == "10")
    // 回填一条都没有：也推一次空批，让 Core 记下水位
    let none = FakeSource(); none.total = 0
    var empty: [(Int, [String: String]?)] = []
    let r3 = IngestRunner(sources: [none], store: IngestCursorStore(url: tmp.appendingPathComponent("c3.json"))) { _, items, c in empty.append((items.count, c)); return true }
    _ = run { await r3.runOnce(now: now) }
    check("空回填也推一次水位", empty.count == 1 && empty[0].0 == 0 && empty[0].1?["backfill_done"] == "1")
    _ = run { await r3.runOnce(now: now.addingTimeInterval(1000)) }
    check("空增量不推", empty.count == 1)
}

// MARK: 脱敏

check("验证码", Ingest.redact("您的验证码是 384920，5 分钟内有效") == "您的验证码是 [code]，5 分钟内有效")
check("英文验证码", Ingest.redact("Your verification code: 112233").contains("[code]"))
check("数字在前的验证码", Ingest.redact("123456 is your Apple ID code").hasPrefix("[code]"))
check("普通数字不动", Ingest.redact("会议在 2026 年 11 月，房间 3021") == "会议在 2026 年 11 月，房间 3021")
check("URL token 参数", Ingest.redactURL("https://x.com/a?token=abc123&q=hi").contains("token=[redacted]") && Ingest.redactURL("https://x.com/a?token=abc123&q=hi").contains("q=hi"))
check("重置链接长段", Ingest.redactURL("https://x.com/reset/AbCdEf0123456789XyZ0123").contains("[redacted]"))
check("正文里的链接", Ingest.redact("点这里 https://a.com/v?code=999999 完成").contains("code=[redacted]"))
check("没秘密的 URL 不变", Ingest.redactURL("https://example.com/path?q=1") == "https://example.com/path?q=1")

// MARK: 硬拒绝与分区

let H = "/Users/tester"
check("~/.ssh 拒", IngestDeny.denied(H + "/.ssh/id_rsa", home: H))
check("~/.gnupg 拒", IngestDeny.denied(H + "/.gnupg", home: H))
check("~/.aws 拒", IngestDeny.denied(H + "/.aws/credentials", home: H))
check("~/.config/gh 拒", IngestDeny.denied(H + "/.config/gh/hosts.yml", home: H))
check("~/.config 其他不拒", !IngestDeny.denied(H + "/.config/nvim/init.lua", home: H))
check("Keychains 拒", IngestDeny.denied(H + "/Library/Keychains/login.keychain-db", home: H))
check("Chrome Cookies 拒", IngestDeny.denied(H + "/Library/Application Support/Google/Chrome/Default/Cookies", home: H))
check("Login Data 拒", IngestDeny.denied(H + "/Library/Application Support/Google/Chrome/Default/Login Data", home: H))
check("Web Data 拒", IngestDeny.denied(H + "/x/Web Data", home: H))
check("History 不拒", !IngestDeny.denied(H + "/Library/Application Support/Google/Chrome/Default/History", home: H))
check("1Password 组容器拒", IngestDeny.denied(H + "/Library/Group Containers/2BUA8C4S2C.com.1password/Library/x", home: H))
check("Bitwarden 拒", IngestDeny.denied(H + "/Library/Containers/com.bitwarden.desktop/Data", home: H))
check("大小写不同也拒", IngestDeny.denied(H + "/.SSH/config", home: H))
check("密码管理器 bundle id", ["com.1password.1password", "com.agilebits.onepassword7", "com.bitwarden.desktop", "com.dashlane.dashlanephonefinal",
                              "com.lastpass.LastPass", "com.nordsec.nordpass", "me.proton.pass.electron"].allSatisfy { IngestDeny.passwordManager(bundleID: $0) })
check("普通 App 不算", !IngestDeny.passwordManager(bundleID: "com.apple.Safari") && !IngestDeny.passwordManager(bundleID: nil))
// 文件源记什么（IngestFileRules）
do {
    let R = IngestFileRules.self
    check("规则：点目录不进", [".codex", ".claude", ".android", ".git", ".venv", ".cache", ".Trash"].allSatisfy { R.skipDir($0, atHome: true) && R.skipDir($0, atHome: false) })
    check("规则：~/Library 不进，别处叫 Library 的照常", R.skipDir("Library", atHome: true) && !R.skipDir("Library", atHome: false))
    check("规则：依赖 / 构建 / 缓存 / 临时目录不进", ["node_modules", "build", "dist", "target", "DerivedData", "Pods", "__pycache__", "venv", "site-packages",
                                                 "Caches", "cache", "tmp", "Temp", "logs"].allSatisfy { R.skipDir($0, atHome: false) })
    check("规则：应用包等 bundle 不进", ["Familiar.app", "Photos Library.photoslibrary", "X.framework", "App.xcodeproj", "a.dSYM"].allSatisfy { R.skipDir($0, atHome: false) })
    check("规则：普通目录照常进", ["Desktop", "Documents", "Downloads", "项目资料", "code", "src", "2026.11"].allSatisfy { !R.skipDir($0, atHome: true) })
    check("规则：文档类扩展名记", ["方案.docx", "预算.xlsx", "汇报.pptx", "合同.PDF", "笔记.md", "a.txt", "图.png", "IMG_1.HEIC", "录音.m4a", "片子.mp4", "包.zip",
                                 "稿.psd", "界面.fig", "模型.blend", "幻灯.key", "文稿.pages", "页面.html"].allSatisfy(R.docName))
    check("规则：源代码、配置、数据库、二进制不记", ["main.py", "App.swift", "index.ts", "x.json", "c.yaml", "a.toml", "pam.db", "a.o", "lib.dylib", "HEAD", "x.log",
                                              "Makefile", "a.lock", "b.plist", "c.sqlite"].allSatisfy { !R.docName($0) })
    check("规则：隐藏文件、Office 锁文件不记", !R.docName(".DS_Store") && !R.docName(".hidden.md") && !R.docName("~$报告.docx"))
    let rel = { (p: String) in p.split(separator: "/") }
    check("规则：路径中间有不进的目录就走不到", !R.reachable(rel(".codex/.tmp/git-dHNeMU/HEAD")) && !R.reachable(rel(".claude/file-history/a/b.md"))
          && !R.reachable(rel(".android/metrics/x.txt")) && !R.reachable(rel("Library/Caches/x.png")) && !R.reachable(rel("code/app/node_modules/react/README.md"))
          && !R.reachable(rel("Applications/Familiar.app/Contents/Resources/a.png")) && !R.reachable(rel("Documents/稿.pages/Data/a.jpg")))
    check("规则：普通路径走得到", R.reachable(rel("Documents/项目/方案.docx")) && R.reachable(rel("Desktop/a.png")) && R.reachable(rel("work/Library/手册.pdf")))
    check("规则：小的 .key 当私钥不记，Keynote 文稿和文档包照记", R.tinyKey("server.key", size: 1704, isDir: false) && !R.tinyKey("汇报.key", size: 3_000_000, isDir: false)
          && !R.tinyKey("汇报.key", size: 96, isDir: true) && !R.tinyKey("a.pdf", size: 10, isDir: false))
    check("规则：三份清单互不相交、都是小写", R.docExts.isDisjoint(with: R.packageExts) && (R.docExts.union(R.packageExts).union(R.skipDirs)).allSatisfy { $0 == $0.lowercased() })
}
check("像密钥的文件", IngestDeny.secretLike(".env") && IngestDeny.secretLike(".env.local") && IngestDeny.secretLike("server.pem") && IngestDeny.secretLike("id_ed25519.pub") && !IngestDeny.secretLike("notes.md"))

// MARK: Safari

/// 往前数 ago 天那天（本机时区）的中午：同一天内加几分钟不会跨天
let noon = { (ago: Int) in Calendar.current.startOfDay(for: now.addingTimeInterval(-Double(ago) * 86_400)).timeIntervalSince1970 + 43_200 }

do {
    let db = tmp.appendingPathComponent("Safari/History.db").path
    let cf = { (d: Double) in d - SafariHistorySource.cfEpoch }
    mkdb(db, [
        "CREATE TABLE history_items (id INTEGER PRIMARY KEY, url TEXT, visit_count INTEGER)",
        "CREATE TABLE history_visits (id INTEGER PRIMARY KEY, history_item INTEGER, visit_time REAL, title TEXT, load_successful BOOLEAN DEFAULT 1)",
        "INSERT INTO history_items VALUES (1,'https://old.example.com/',1),(2,'https://news.example.com/a?token=SECRET',1),(3,'about:blank',1),(4,'https://b.example.org/x',1)",
        "INSERT INTO history_visits VALUES (1,1,\(cf(noon(100))),'Old',1),(2,2,\(cf(noon(10))),'News A',1),(3,2,\(cf(noon(10) + 60)),'News A',1),(4,2,\(cf(noon(10) + 120)),'News A v2',1),"
            + "(5,3,\(cf(noon(9))),'',1),(6,4,\(cf(noon(8))),'B',1),(7,4,\(cf(noon(8) + 60)),'B failed',0),(8,2,\(cf(noon(7))),'News A',1)",
    ], wal: true)
    let s = SafariHistorySource(db: URL(fileURLWithPath: db))
    var all: [Observation] = [], c: [String: String] = [:], rounds = 0
    repeat {
        let b = try! s.next(.backfill, cursor: c, limit: 2, now: now)
        all += b.items; c = b.cursor; rounds += 1
        if !b.more { break }
    } while rounds < 20
    let byHash = Dictionary(all.map { ($0.contentHash, $0) }, uniquingKeysWith: { a, _ in a })
    let d10 = VisitDays.day(noon(10)).key, d7 = VisitDays.day(noon(7)).key
    let news10 = all.first { $0.meta["day"] as? String == d10 }
    check("Safari：分批读完；同一网址一天一条（跨批重复发的指纹相同）", rounds > 2 && byHash.count == 3 && Set(all.map(\.rawRef)).count == 3)
    check("Safari：90 天外的不收、about: 不收", !all.contains { $0.text.contains("old.example") || $0.text.contains("about:") })
    check("Safari：当天访问次数、最近一次的时间和标题", news10?.meta["visits"] as? Int == 3 && news10?.meta["title"] as? String == "News A v2"
          && abs((news10?.observedAt.timeIntervalSince1970 ?? 0) - (noon(10) + 120)) < 1)
    check("Safari：不同天各一条", all.contains { $0.meta["day"] as? String == d7 && $0.meta["visits"] as? Int == 1 })
    check("Safari：加载失败的不算次数", all.first { ($0.meta["title"] as? String) == "B" }?.meta["visits"] as? Int == 1)
    check("Safari：URL token 抹掉", (news10?.meta["url"] as? String)?.contains("SECRET") == false)
    check("Safari：raw_ref 按 浏览器:profile:day:日期:网址指纹", news10?.rawRef.hasPrefix("safari:default:day:\(d10):") == true && news10?.rawRef.count == "safari:default:day:\(d10):".count + 16)
    check("Safari：正文不带次数（同一网址各天正文一样）", news10?.text == "News A v2\nhttps://news.example.com/a?token=%5Bredacted%5D" || news10?.text.hasPrefix("News A v2\nhttps://news.example.com/a?token=") == true)
    let done = try! s.next(.backfill, cursor: c, limit: 2, now: now)
    check("Safari：读完", done.items.isEmpty && !done.more && done.cursor["t"] == c["t"])
    mkdb(db, ["INSERT INTO history_items VALUES (5,'https://c.example.net/',1)",
              "INSERT INTO history_visits VALUES (9,5,\(cf(noon(7) + 600)),'C',1),(10,2,\(cf(noon(7) + 660)),'News A',1)"])
    let b3 = try! s.next(.forward, cursor: c, limit: 200, now: now)
    let again = b3.items.first { $0.meta["title"] as? String == "News A" }
    let before = all.first { $0.meta["day"] as? String == d7 }
    check("Safari：增量只拿新访问涉及的网址", b3.items.count == 2 && b3.items.contains { $0.meta["title"] as? String == "C" })
    check("Safari：当天再访问 → 同一个 raw_ref、次数加一、指纹变了（Core 据此原地更新）",
          again?.rawRef == before?.rawRef && again?.meta["visits"] as? Int == 2 && again?.contentHash != before?.contentHash)
    let rc = try! s.next(.reconcile, cursor: b3.cursor, limit: 200, now: now)
    check("Safari：对账读完清掉对账游标、不动回填游标", rc.cursor["r_t"] == nil && rc.cursor["t"] == b3.cursor["t"])
    check("Safari：重读同样的访问指纹不变", (try! s.next(.forward, cursor: c, limit: 200, now: now)).items.map(\.contentHash).sorted() == b3.items.map(\.contentHash).sorted())
}

// MARK: Chromium + 凭据库拒绝

do {
    let root = tmp.appendingPathComponent("Chrome")
    let wk = { (d: Double) in ChromiumHistorySource.webkit(d) }
    for (p, base) in [("Default", 0), ("Profile 1", 100)] {
        mkdb(root.appendingPathComponent(p).appendingPathComponent("History").path, [
            "CREATE TABLE urls (id INTEGER PRIMARY KEY, url TEXT, title TEXT, visit_count INTEGER, last_visit_time INTEGER)",
            "CREATE TABLE visits (id INTEGER PRIMARY KEY, url INTEGER, visit_time INTEGER, from_visit INTEGER, transition INTEGER)",
            "INSERT INTO urls VALUES (1,'https://\(p.replacingOccurrences(of: " ", with: "")).example.com/','\(p) page',1,0),(2,'chrome://settings','Settings',1,0)",
            "INSERT INTO visits VALUES (\(base + 1),1,\(wk(noon(5))),0,0),(\(base + 2),2,\(wk(noon(4))),0,0),(\(base + 3),1,\(wk(noon(200))),0,0),"
                + "(\(base + 4),1,\(wk(noon(5) + 60)),0,0),(\(base + 5),1,\(wk(noon(5) + 120)),0,0),(\(base + 6),1,\(wk(noon(3))),0,0)",
        ])
    }
    mkdb(root.appendingPathComponent("Default/Cookies").path, ["CREATE TABLE cookies (name TEXT, value TEXT)", "INSERT INTO cookies VALUES ('sid','SECRETCOOKIE')"])
    let c = ChromiumHistorySource(name: "chrome", root: root)
    check("Chromium：发现两个 profile", c.profiles() == ["Default", "Profile 1"])
    let b = try! c.next(.backfill, cursor: [:], limit: 200, now: now)
    let d5 = VisitDays.day(noon(5)).key
    let five = b.items.filter { $0.meta["day"] as? String == d5 }
    check("Chromium：每个 profile 同一网址一天一条（3 次访问并成 1 条），chrome:// 和 90 天外的不收", b.items.count == 4 && five.count == 2 && !b.more)
    check("Chromium：访问次数与最近访问时间", five.allSatisfy { $0.meta["visits"] as? Int == 3 && abs($0.observedAt.timeIntervalSince1970 - (noon(5) + 120)) < 1 })
    check("Chromium：raw_ref 带 profile 和日期", Set(five.map(\.rawRef)).count == 2 && five.contains { $0.rawRef.hasPrefix("chrome:Profile 1:day:\(d5):") })
    check("Chromium：每个 profile 自己的游标", b.cursor["p:Default:t"] != nil && b.cursor["p:Profile 1:t"] != nil)
    var paged: [Observation] = [], pc: [String: String] = [:], n = 0
    repeat {
        let x = try! c.next(.backfill, cursor: pc, limit: 2, now: now)
        paged += x.items; pc = x.cursor; n += 1
        if !x.more { break }
    } while n < 20
    check("Chromium：小批翻页结果一样（重复发的指纹相同）", Set(paged.map(\.contentHash)) == Set(b.items.map(\.contentHash)))
    var denied = false
    do { _ = try SQLiteReader(opening: root.appendingPathComponent("Default/Cookies")) } catch IngestError.failed(let w) { denied = w == "denied" } catch {}
    check("Cookies 库在打开前就拒", denied)
    check("没有的浏览器不可用", !ChromiumHistorySource(name: "edge", root: tmp.appendingPathComponent("nope")).available())
}

// MARK: 书签：全量快照 + 基线差分

do {
    let home = tmp.appendingPathComponent("bmhome").path
    let safari: [String: Any] = ["WebBookmarkType": "WebBookmarkTypeList", "Children": [
        ["WebBookmarkType": "WebBookmarkTypeList", "Title": "BookmarksBar", "Children": [
            ["WebBookmarkType": "WebBookmarkTypeLeaf", "URLString": "https://a.example.com/", "URIDictionary": ["title": "A"]],
        ]],
        ["WebBookmarkType": "WebBookmarkTypeList", "Title": "旅行", "Children": [
            ["WebBookmarkType": "WebBookmarkTypeLeaf", "URLString": "https://tibet.example.com/guide", "URIDictionary": ["title": "西藏路书"]],
        ]],
    ]]
    try! fm.createDirectory(atPath: home + "/Library/Safari", withIntermediateDirectories: true)
    try! PropertyListSerialization.data(fromPropertyList: safari, format: .binary, options: 0).write(to: URL(fileURLWithPath: home + "/Library/Safari/Bookmarks.plist"))
    let chromeDir = home + "/Library/Application Support/Google/Chrome/Default"
    try! fm.createDirectory(atPath: chromeDir, withIntermediateDirectories: true)
    mkdb(chromeDir + "/History", ["CREATE TABLE urls (id INTEGER)"])
    let writeChrome = { (title: String) in
        let j: [String: Any] = ["roots": ["bookmark_bar": ["type": "folder", "name": "Bar", "children": [["type": "url", "name": title, "url": "https://c.example.com/"]]]]]
        try! JSONSerialization.data(withJSONObject: j).write(to: URL(fileURLWithPath: chromeDir + "/Bookmarks"))
    }
    writeChrome("C")
    let s = BookmarksSource(home: home)
    let b1 = try! s.next(.backfill, cursor: [:], limit: 200, now: now)
    check("书签：三家合计 3 条", b1.items.count == 3)
    check("书签：文件夹路径", b1.items.contains { ($0.meta["folder"] as? String) == "旅行" && $0.text.contains("西藏路书") })
    let b2 = try! s.next(.forward, cursor: b1.cursor, limit: 200, now: now)
    check("书签：没变不发", b2.items.isEmpty)
    writeChrome("C renamed")
    let b3 = try! s.next(.forward, cursor: b2.cursor, limit: 200, now: now)
    check("书签：改名发一条", b3.items.count == 1 && b3.items[0].text.contains("C renamed"))
    try! fm.removeItem(atPath: chromeDir + "/Bookmarks")
    let b4 = try! s.next(.forward, cursor: b3.cursor, limit: 200, now: now)
    check("书签：删掉发 removed", b4.items.count == 1 && b4.items[0].kind == "browser.bookmark.removed" && b4.items[0].rawRef == b3.items[0].rawRef)
    let p1 = try! s.next(.backfill, cursor: [:], limit: 1, now: now)
    check("书签：分页", p1.items.count == 1 && p1.more)
}

// MARK: MIME

do {
    let raw = """
    From: =?utf-8?B?5byg5LiJ?= <zhang@example.com>\r
    Subject: =?gbk?Q?=C4=E3=BA=C3?=\r
    Content-Type: multipart/mixed; boundary="XX"\r
    \r
    --XX\r
    Content-Type: multipart/alternative; boundary="YY"\r
    \r
    --YY\r
    Content-Type: text/plain; charset=utf-8\r
    Content-Transfer-Encoding: quoted-printable\r
    \r
    =E4=BD=A0=E5=A5=BD=EF=BC=8C=E8=AF=B7=E7=9C=8B=E9=99=84=E4=BB=B6=\r
    =E3=80=82\r
    --YY\r
    Content-Type: text/html; charset=utf-8\r
    \r
    <p>HTML version</p>\r
    --YY--\r
    --XX\r
    Content-Type: application/pdf; name="plan.pdf"\r
    Content-Disposition: attachment; filename="plan.pdf"\r
    Content-Transfer-Encoding: base64\r
    \r
    JVBERi0xLjQK\r
    --XX--\r

    """
    let m = MIME.parse(Data(raw.utf8))
    check("MIME：alternative 取 text/plain + QP 解码", m.text == "你好，请看附件。")
    check("MIME：附件只记文件名", m.attachments == ["plan.pdf"])
    check("MIME：RFC 2047 base64 头", MIME.decodeHeader("=?utf-8?B?5byg5LiJ?= <z@x.com>") == "张三 <z@x.com>")
    check("MIME：RFC 2047 gbk Q 头", MIME.decodeHeader("=?gbk?Q?=C4=E3=BA=C3?=") == "你好")
    let gbk = "Content-Type: text/plain; charset=gb2312\nContent-Transfer-Encoding: base64\n\n" + Data([0xC4, 0xE3, 0xBA, 0xC3]).base64EncodedString() + "\n"
    check("MIME：gb2312 base64 正文", MIME.parse(Data(gbk.utf8)).text == "你好")
    let html = "Content-Type: text/html\n\n<html><head><style>p{}</style></head><body><p>第一段</p><p>第二&amp;段</p><script>x()</script></body></html>"
    check("MIME：只有 HTML 时去标签", MIME.parse(Data(html.utf8)).text == "第一段\n第二&段")
    let emlx = Data("12\nSubject: x\n\nhi<?xml plist?>".utf8)
    check("emlx：按首行字节数截取", String(decoding: MIME.emlxPayload(emlx), as: UTF8.self) == "Subject: x\n\n")
}

// MARK: Apple Mail

do {
    let mail = tmp.appendingPathComponent("Mail")
    let v = mail.appendingPathComponent("V10")
    let acct = "ACCT-1"
    mkdb(v.appendingPathComponent("MailData/Envelope Index").path, [
        "CREATE TABLE messages (ROWID INTEGER PRIMARY KEY, message_id TEXT, sender INTEGER, subject_prefix TEXT, subject INTEGER, date_sent INTEGER, date_received INTEGER, mailbox INTEGER, read INTEGER, flagged INTEGER, deleted INTEGER)",
        "CREATE TABLE subjects (ROWID INTEGER PRIMARY KEY, subject TEXT)",
        "CREATE TABLE addresses (ROWID INTEGER PRIMARY KEY, address TEXT, comment TEXT)",
        "CREATE TABLE mailboxes (ROWID INTEGER PRIMARY KEY, url TEXT)",
        "CREATE TABLE recipients (ROWID INTEGER PRIMARY KEY, message INTEGER, address INTEGER, type INTEGER, position INTEGER)",
        "INSERT INTO subjects VALUES (1,'项目周报'),(2,'登录验证'),(3,'旧邮件'),(4,'垃圾')",
        "INSERT INTO addresses VALUES (1,'boss@example.com','老板'),(2,'me@example.com',''),(3,'noreply@example.com','')",
        "INSERT INTO mailboxes VALUES (1,'imap://\(acct)/INBOX'),(2,'imap://\(acct)/Junk')",
        "INSERT INTO messages VALUES (5,'<a@x>',1,'',1,\(Int(unix) - 3600),\(Int(unix) - 3600),1,0,1,0)",
        "INSERT INTO messages VALUES (1234,'<b@x>',3,'',2,\(Int(unix) - 600),\(Int(unix) - 600),1,1,0,0)",
        "INSERT INTO messages VALUES (2,'<c@x>',1,'',3,\(Int(unix) - 200 * 86_400),\(Int(unix) - 200 * 86_400),1,1,0,0)",
        "INSERT INTO messages VALUES (7,'<d@x>',3,'',4,\(Int(unix) - 60),\(Int(unix) - 60),2,0,0,0)",
        "INSERT INTO recipients VALUES (1,5,2,0,0),(2,1234,2,0,0)",
    ])
    let m5 = v.appendingPathComponent("\(acct)/INBOX.mbox/UUID-1/Data/Messages")
    try! fm.createDirectory(at: m5, withIntermediateDirectories: true)
    let body5 = "Subject: 项目周报\nContent-Type: text/plain; charset=utf-8\n\n本周进度：完成 C0 设计。\n"
    try! Data("\(body5.utf8.count)\n\(body5)<plist/>".utf8).write(to: m5.appendingPathComponent("5.emlx"))
    let s = MailSource(mailRoot: mail)
    check("Mail：找到 V 目录", s.versionDir()?.lastPathComponent == "V10" && s.available())
    check("Mail：分片路径", MailSource.shardPath(1234) == "1/Messages" && MailSource.shardPath(123456) == "3/2/1/Messages" && MailSource.shardPath(5) == "Messages")
    let b = try! s.next(.backfill, cursor: [:], limit: 200, now: now)
    check("Mail：90 天外、垃圾箱不收", b.items.count == 2 && !b.items.contains { $0.rawRef == "mail:2" || $0.rawRef == "mail:7" })
    let w = b.items.first { $0.rawRef == "mail:5" }
    check("Mail：头和正文都有", w?.text.contains("From: 老板 <boss@example.com>") == true && w?.text.contains("To: me@example.com") == true && w?.text.contains("本周进度：完成 C0 设计。") == true)
    check("Mail：元数据", (w?.meta["mailbox"] as? String) == "INBOX" && (w?.meta["flagged"] as? Bool) == true && (w?.meta["body_status"] as? String) == "ok")
    let otp = b.items.first { $0.rawRef == "mail:1234" }
    check("Mail：正文没下载先发头，记进 missing", (otp?.meta["body_status"] as? String) == "missing" && b.cursor["missing"] == "1234")
    check("Mail：ROWID 游标", b.cursor["rowid"] == "1234")
    let m1234 = v.appendingPathComponent("\(acct)/INBOX.mbox/UUID-1/Data/1/Messages")
    try! fm.createDirectory(at: m1234, withIntermediateDirectories: true)
    let body1234 = "Subject: 登录验证\n\n你的验证码是 556677，请勿告诉他人。\n"
    try! Data("\(body1234.utf8.count)\n\(body1234)".utf8).write(to: m1234.appendingPathComponent("1234.partial.emlx"))
    let rc = try! s.next(.reconcile, cursor: b.cursor, limit: 200, now: now)
    check("Mail：对账补正文且验证码抹掉", rc.items.count == 1 && rc.items[0].text.contains("[code]") && !rc.items[0].text.contains("556677"))
    check("Mail：补上后 missing 清空、hash 变了", rc.cursor["missing"] == nil && rc.items[0].contentHash != otp?.contentHash)
    let f = try! s.next(.forward, cursor: rc.cursor, limit: 200, now: now)
    check("Mail：增量没有新邮件", f.items.isEmpty && f.cursor["rowid"] == "1234")
}

// MARK: iMessage

do {
    let db = tmp.appendingPathComponent("Messages/chat.db").path
    let ns = { (d: Double) in Int64((d - MessagesSource.appleEpoch) * 1e9) }
    mkdb(db, [
        "CREATE TABLE message (ROWID INTEGER PRIMARY KEY, guid TEXT, text TEXT, attributedBody BLOB, handle_id INTEGER, date INTEGER, is_from_me INTEGER, service TEXT, associated_message_type INTEGER DEFAULT 0, item_type INTEGER DEFAULT 0, cache_has_attachments INTEGER DEFAULT 0, date_edited INTEGER DEFAULT 0, date_retracted INTEGER DEFAULT 0)",
        "CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT, service TEXT)",
        "CREATE TABLE chat (ROWID INTEGER PRIMARY KEY, chat_identifier TEXT, display_name TEXT)",
        "CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER)",
        "INSERT INTO handle VALUES (1,'+8613800000000','iMessage')",
        "INSERT INTO chat VALUES (1,'+8613800000000',''),(2,'chat123','家人群')",
        "INSERT INTO message (ROWID,guid,text,handle_id,date,is_from_me,service) VALUES (1,'G1','很久以前',1,\(ns(unix - 120 * 86_400)),0,'iMessage')",
        "INSERT INTO message (ROWID,guid,text,handle_id,date,is_from_me,service) VALUES (2,'G2','周六一起吃饭？',1,\(ns(unix - 3 * 86_400)),0,'iMessage')",
        "INSERT INTO message (ROWID,guid,text,handle_id,date,is_from_me,service,associated_message_type) VALUES (3,'G3','Loved “周六一起吃饭？”',1,\(ns(unix - 3 * 86_400 + 10)),1,'iMessage',2000)",
        "INSERT INTO message (ROWID,guid,text,handle_id,date,is_from_me,service) VALUES (4,'G4',NULL,0,\(ns(unix - 86_400)),1,'iMessage')",
        "INSERT INTO message (ROWID,guid,text,handle_id,date,is_from_me,service) VALUES (5,'G5','【银行】验证码 908172，请勿泄露',1,\(ns(unix - 3600)),0,'SMS')",
        "INSERT INTO chat_message_join VALUES (1,1),(1,2),(1,3),(2,4),(1,5)",
    ])
    // 新系统 text 为空、正文在 attributedBody：…NSString…+ <长度> <UTF-8>
    let msg = "好的，我订位"
    var ab = Data([0x04, 0x0B]) + Data("streamtyped".utf8) + Data([0x81, 0xE8, 0x03, 0x84, 0x01, 0x40, 0x84, 0x84, 0x84, 0x12])
    ab += Data("NSAttributedString".utf8) + Data([0x00, 0x84, 0x84, 0x08]) + Data("NSObject".utf8) + Data([0x00, 0x85, 0x92, 0x84, 0x84, 0x84, 0x08])
    ab += Data("NSString".utf8) + Data([0x01, 0x94, 0x84, 0x01, 0x2B, UInt8(msg.utf8.count)]) + Data(msg.utf8) + Data([0x86, 0x84])
    blob(db, "UPDATE message SET attributedBody = ? WHERE ROWID = 4", ab)
    check("attributedBody 解码", MessagesSource.attributedText(ab) == msg)
    let long = String(repeating: "长", count: 100)
    let ab2 = Data("NSString".utf8) + Data([0x01, 0x2B, 0x81]) + Data([UInt8(long.utf8.count & 0xFF), UInt8(long.utf8.count >> 8)]) + Data(long.utf8)
    check("attributedBody 两字节长度", MessagesSource.attributedText(ab2) == long)
    let s = MessagesSource(db: URL(fileURLWithPath: db))
    let b = try! s.next(.backfill, cursor: [:], limit: 200, now: now)
    check("iMessage：基线从 90 天内第一条开始", !b.items.contains { $0.rawRef == "imessage:G1" })
    check("iMessage：表情回应不收", !b.items.contains { $0.rawRef == "imessage:G3" })
    check("iMessage：收到 3 条", b.items.map(\.rawRef) == ["imessage:G2", "imessage:G4", "imessage:G5"])
    check("iMessage：attributedBody 正文 + 群名", b.items[1].text == "me: 好的，我订位" && (b.items[1].meta["chat"] as? String) == "家人群")
    check("iMessage：验证码抹掉", b.items[2].text.contains("[code]") && !b.items[2].text.contains("908172"))
    check("iMessage：时间换算（纳秒）", abs(b.items[0].observedAt.timeIntervalSince1970 - (unix - 3 * 86_400)) < 1)
    check("iMessage：ROWID 游标", b.cursor["rowid"] == "5")
    mkdb(db, ["INSERT INTO message (ROWID,guid,text,handle_id,date,is_from_me,service) VALUES (6,'G6','到了',1,\(ns(unix - 30)),0,'iMessage')",
              "INSERT INTO chat_message_join VALUES (1,6)",
              "UPDATE message SET text='周日一起吃饭？', date_edited=\(ns(unix - 20)) WHERE ROWID=2"])
    let f = try! s.next(.forward, cursor: b.cursor, limit: 200, now: now)
    check("iMessage：增量只拿新的", f.items.map(\.rawRef) == ["imessage:G6"])
    let rc = try! s.next(.reconcile, cursor: f.cursor, limit: 200, now: now)
    check("iMessage：对账重发编辑过的", rc.items.count == 1 && rc.items[0].text.contains("周日") && (rc.items[0].meta["edited"] as? Bool) == true)
    check("iMessage：同 raw_ref 新 hash", rc.items[0].rawRef == "imessage:G2" && rc.items[0].contentHash != b.items[0].contentHash)
}

// MARK: 日历 / 提醒 / 通讯录（基线差分）

do {
    var events = [
        PIMEvent(id: "E1", title: "和投资人见面", start: now.addingTimeInterval(86_400), end: now.addingTimeInterval(90_000), location: "国贸", calendar: "工作", attendees: ["李四 <li@x.com>"]),
        PIMEvent(id: "E2", title: "牙医", start: now.addingTimeInterval(3 * 86_400), end: now.addingTimeInterval(3 * 86_400 + 1800), calendar: "个人"),
    ]
    let src = PIMSnapshotSource(name: "calendar", removedKind: "calendar.event.removed", available: { true },
                                snapshot: { _ in events.map(PIMSnapshotSource.item) })
    let b1 = try! src.next(.backfill, cursor: [:], limit: 200, now: now)
    check("日历：首次全量", b1.items.count == 2 && b1.items.allSatisfy { $0.kind == "calendar.event" })
    check("日历：正文含地点和参与人", b1.items.first { $0.rawRef == "calendar:E1" }?.text.contains("国贸") == true)
    let b2 = try! src.next(.forward, cursor: b1.cursor, limit: 200, now: now)
    check("日历：没变不发", b2.items.isEmpty)
    events[0].start = events[0].start.addingTimeInterval(3600)
    events.remove(at: 1)
    events.append(PIMEvent(id: "E3", title: "团建", start: now.addingTimeInterval(86_400 * 10), end: now.addingTimeInterval(86_400 * 10 + 3600)))
    let b3 = try! src.next(.forward, cursor: b2.cursor, limit: 200, now: now)
    check("日历：改时间 + 新增 + 删除", Set(b3.items.map(\.kind)) == ["calendar.event", "calendar.event.removed"] && b3.items.count == 3)
    check("日历：删除的 raw_ref", b3.items.contains { $0.kind == "calendar.event.removed" && $0.rawRef == "calendar:E2" })
    let p = try! src.next(.forward, cursor: b1.cursor, limit: 1, now: now)
    check("日历：分页只推进这批的基线", p.items.count == 1 && p.more)
    let p2 = try! src.next(.forward, cursor: p.cursor, limit: 10, now: now)
    check("日历：续上剩下的", p2.items.count == 2 && !p2.more)

    let rem = PIMSnapshotSource.item(PIMReminder(id: "R1", title: "交房租", list: "家", due: now, completed: false), now: now)
    check("提醒：渲染", rem.observation.text.hasPrefix("[ ] 交房租") && rem.observation.kind == "reminder")
    let con = PIMSnapshotSource.item(PIMContact(id: "C1", name: "王五", organization: "某公司", jobTitle: "CTO", emails: ["w@x.com"], phones: ["+86 138"]), now: now)
    check("通讯录：渲染", con.observation.text.hasPrefix("王五 · CTO @ 某公司") && con.observation.entities.contains("w@x.com"))
    let con2 = PIMSnapshotSource.item(PIMContact(id: "C1", name: "王五", organization: "某公司", jobTitle: "CTO", emails: ["w@x.com"], phones: ["+86 138"]), now: now.addingTimeInterval(100))
    check("通讯录：同内容同 hash（快照时间不影响去重）", con.observation.contentHash == con2.observation.contentHash)
}

// MARK: 文件系统

do {
    let home = tmp.appendingPathComponent("fshome").path
    let mk = { (rel: String, body: String) in
        let p = home + "/" + rel
        try! fm.createDirectory(atPath: (p as NSString).deletingLastPathComponent, withIntermediateDirectories: true)
        try! Data(body.utf8).write(to: URL(fileURLWithPath: p))
    }
    let age = { (rel: String, secs: Double) in try! fm.setAttributes([.modificationDate: now.addingTimeInterval(-secs)], ofItemAtPath: home + "/" + rel) }
    mk("Documents/plan.md", "# plan")
    mk("Documents/report.pdf", "%PDF")
    mk("Documents/photo.heic", "img")
    mk("Documents/old.pdf", "%PDF"); age("Documents/old.pdf", 200 * 86_400)
    mk("Documents/稿.pages/Data/a.jpg", "img")
    mk("Documents/~$report.docx", "lock")
    mk("Documents/server.key", "-----BEGIN PRIVATE KEY-----")
    mk("go/pkg/mod/github.com/x/README.md", "x")
    mk("Downloads/西藏路书.pdf", "%PDF")
    mk(".ssh/id_rsa", "KEY")
    mk(".aws/credentials", "x")
    mk(".codex/.tmp/git-dHNeMU/HEAD", "ref: refs/heads/main")
    mk(".codex/notes.md", "x")
    mk(".claude/file-history/abc/readme.md", "x")
    mk(".android/metrics/m.txt", "x")
    mk("code/app/.env", "TOKEN=1")
    mk("code/app/main.py", "print(1)")
    mk("code/app/README.md", "# app")
    mk("code/app/docs/design.pdf", "%PDF")
    mk("code/app/node_modules/react/index.js", "x")
    mk("code/app/.git/HEAD", "ref")
    mk("scripts/tool.py", "print(1)")
    mk("scripts/notes.txt", "x")
    mk("scripts/config.json", "{}")
    mk("proj/build/out.pdf", "%PDF")
    mk("proj/dist/site.html", "x")
    mk("proj/.venv/lib/readme.txt", "x")
    mk("proj/tmp/a.png", "x")
    mk("Apps/Familiar.app/Contents/Resources/icon.png", "x")
    mk("Pictures/Photos Library.photoslibrary/originals/1.heic", "x")
    for i in 0..<10 { mk("frames/f\(i).png", "x"); age("frames/f\(i).png", Double(i) * 1000) }
    mk("Library/Caches/foo/bar.png", "x")
    mk("Library/Application Support/Google/Chrome/Default/Cookies", "x")
    mk("Library/Group Containers/2BUA8C4S2C.com.1password/data.txt", "x")
    mk("secret/hidden.txt", "x")
    try! fm.createSymbolicLink(atPath: home + "/link", withDestinationPath: home + "/Documents")
    let s = FilesSource(home: home)
    s.blocked = { [home + "/secret"] }
    s.currentEventID = { 42 }
    s.dirCap = 5
    var all: [Observation] = []
    var c: [String: String] = [:]
    var rounds = 0
    repeat {
        let b = try! s.next(.backfill, cursor: c, limit: 3, now: now)
        all += b.items; c = b.cursor; rounds += 1
        if !b.more { break }
    } while rounds < 50
    let rel = { (o: Observation) in String((o.meta["path"] as? String ?? "").dropFirst(home.count + 1)) }
    let files = Set(all.filter { $0.kind == "file.meta" }.map(rel))
    let dirs = Dictionary(all.filter { $0.kind == "file.dir_meta" }.map { (rel($0), $0) }, uniquingKeysWith: { a, _ in a })
    check("文件：分批发完且不重复，发完清掉回填游标", rounds > 2 && Set(all.map(\.rawRef)).count == all.count && c["bf_t"] == nil && c["bf_n"] == nil)
    let mt = all.map { $0.meta["mtime"] as? Int ?? 0 }
    check("文件：按修改时间从新到旧发", mt == mt.sorted(by: >) && all.last?.text == "~/Documents/old.pdf")
    check("文件：只记这些文档（含文档包整个一条），多一个少一个都不行",
          files == ["Documents/plan.md", "Documents/report.pdf", "Documents/old.pdf", "Documents/photo.heic", "Documents/稿.pages", "Downloads/西藏路书.pdf", "scripts/notes.txt",
                    "frames/f0.png", "frames/f1.png", "frames/f2.png", "frames/f3.png", "frames/f4.png"])
    check("文件：点目录（.codex / .claude / .android）、~/Library 一条都没有", !all.contains { rel($0).hasPrefix(".") || rel($0).hasPrefix("Library") })
    check("文件：凭证目录、Cookies、1Password、屏蔽目录连元数据都没有",
          !all.contains { let p = rel($0); return p.contains(".ssh") || p.contains(".aws") || p.hasSuffix("Cookies") || p.contains("1password") || p.hasPrefix("secret") })
    check("文件：构建产物、虚拟环境、临时目录、应用包、照片图库不进", !all.contains { let p = rel($0); return p.hasPrefix("proj") || p.hasPrefix("Apps") || p.hasPrefix("Pictures") })
    check("文件：源代码、配置、小 .key、Go 模块缓存不记", !files.contains { $0.hasSuffix(".py") || $0.hasSuffix(".json") || $0.hasSuffix(".env") || $0.hasSuffix(".key") || $0.hasPrefix("go") })
    check("文件：代码仓库只记仓库根一条，里面的文档也不记", dirs["code/app"]?.meta["zone"] as? String == "repo" && !all.contains { rel($0).hasPrefix("code/app/") })
    check("文件：90 天前改的也回填（全量）", files.contains("Documents/old.pdf"))
    check("文件：一个目录超过上限只记最近改的几个，另记一条总数", dirs["frames"]?.meta["zone"] as? String == "bulk" && dirs["frames"]?.meta["children"] as? Int == 10 && dirs.count == 2)
    check("文件：符号链接不跟", !all.contains { rel($0).hasPrefix("link") })
    let md = all.first { rel($0) == "Documents/plan.md" }
    check("文件：文本类标 deep，raw_ref 是 file://", (md?.meta["deep"] as? Bool) == true && md?.rawRef == "file://" + home + "/Documents/plan.md" && md?.text == "~/Documents/plan.md")
    check("文件：图片不深读", (all.first { ($0.meta["name"] as? String) == "photo.heic" }?.meta["deep"] as? Bool) == false)
    check("文件：观察里没有文件内容", !all.contains { $0.text.contains("# plan") || $0.text.contains("TOKEN") })
    check("文件：回填起点记下 FSEvents 事件 id 和规则版本", c["event_id"] == "42" && c["rules"] == FilesSource.rules)

    // 回填总量上限：只要最近改的那几条，到了就算回填完成
    let capped = FilesSource(home: home)
    capped.blocked = { [home + "/secret"] }; capped.currentEventID = { 1 }; capped.backfillCap = 5; capped.dirCap = 5
    var got: [Observation] = [], cc: [String: String] = [:], n = 0, more = true
    repeat {
        let b = try! capped.next(.backfill, cursor: cc, limit: 3, now: now)
        got += b.items; cc = b.cursor; n += 1; more = b.more
    } while more && n < 50
    check("文件：回填到总量上限就停，留下的是最近改的", !more && got.map(\.rawRef) == all.prefix(5).map(\.rawRef) && cc["bf_t"] == nil && cc["bf_n"] == nil)
    // 旧规则留下的游标（停在某个文件上）：按新规则从头走
    let old = try! s.next(.backfill, cursor: ["last": home + "/code/app/main.py", "event_id": "7"], limit: 200, now: now)
    check("文件：旧规则的游标作废、从头按新规则走", old.items.map(\.rawRef) == all.map(\.rawRef) && old.cursor["rules"] == FilesSource.rules
          && old.cursor["event_id"] == "7" && old.cursor["last"] == nil && !old.more)
    // 扫描分批：每批只看几个目录项，扫的那几批不上报，扫完再发
    let slow = FilesSource(home: home)
    slow.blocked = { [home + "/secret"] }; slow.currentEventID = { 1 }; slow.dirCap = 5; slow.visitCap = 6
    var step: [Observation] = [], sc: [String: String] = [:], empties = 0
    n = 0
    repeat {
        let b = try! slow.next(.backfill, cursor: sc, limit: 200, now: now)
        if b.items.isEmpty, b.more { empties += 1 }
        step += b.items; sc = b.cursor; n += 1; more = b.more
    } while more && n < 100
    check("文件：扫描分多批、扫的时候不上报，结果一样", empties > 2 && step.map(\.rawRef) == all.map(\.rawRef))
    // App 重启（内存里的扫描结果没了）：重扫后从游标之后接着发，不重不漏
    let first = FilesSource(home: home)
    first.blocked = { [home + "/secret"] }; first.currentEventID = { 1 }; first.dirCap = 5
    let b1 = try! first.next(.backfill, cursor: [:], limit: 4, now: now)
    let again = FilesSource(home: home)
    again.blocked = { [home + "/secret"] }; again.currentEventID = { 1 }; again.dirCap = 5
    let b2 = try! again.next(.backfill, cursor: b1.cursor, limit: 200, now: now)
    check("文件：重启后接着发，不重不漏", b1.more && b1.cursor["bf_n"] == "4" && (b1.items + b2.items).map(\.rawRef) == all.map(\.rawRef) && !b2.more)
    // 对账：只发上次对账以来改过的
    age("Documents/plan.md", 40 * 86_400); age("Downloads/西藏路书.pdf", 40 * 86_400); age("scripts/notes.txt", 40 * 86_400); age("Documents/photo.heic", 40 * 86_400)
    for i in 0..<10 { age("frames/f\(i).png", 40 * 86_400) }
    age("Documents/稿.pages", 40 * 86_400)
    let rcl = try! s.next(.reconcile, cursor: ["rules": FilesSource.rules, "event_id": "9", "reconciled_at": String(Int(unix - 10 * 86_400))], limit: 200, now: now)
    check("文件：对账只发上次对账以来改过的", Set(rcl.items.filter { $0.kind == "file.meta" }.map(rel)) == ["Documents/report.pdf"] && !rcl.more)

    // FSEvents 增量：文档改动排自己，仓库里的改动折成仓库根，文档包里的折成文档包；拒绝的、点目录、~/Library、构建目录、源代码直接丢
    mk("Documents/new.txt", "hello")
    try! fm.removeItem(atPath: home + "/Documents/report.pdf")
    s.enqueue(home + "/Documents/new.txt", id: 50)
    s.enqueue(home + "/Documents/report.pdf", id: 51)
    s.enqueue(home + "/.ssh/id_rsa", id: 52)
    s.enqueue(home + "/Library/Caches/foo/bar.png", id: 53)
    s.enqueue("/etc/hosts", id: 54)
    s.enqueue(home + "/.codex/.tmp/git-dHNeMU/HEAD", id: 55)
    s.enqueue(home + "/.claude/file-history/abc/readme.md", id: 56)
    s.enqueue(home + "/scripts/tool.py", id: 57)
    s.enqueue(home + "/proj/build/out.pdf", id: 58)
    s.enqueue(home + "/secret/hidden.txt", id: 59)
    check("文件：不该记的事件不进队列", s.pendingCount == 2)
    s.enqueue(home + "/code/app/main.py", id: 60)
    s.enqueue(home + "/code/app/src/deep/x.swift", id: 61, isDir: false)
    s.enqueue(home + "/code/app/docs/design.pdf", id: 62)
    s.enqueue(home + "/code/app/.git/index", id: 63)
    s.enqueue(home + "/code/app/node_modules/react/index.js", id: 64)
    check("文件：仓库里的改动折成仓库根一个，.git / node_modules 里的不算", s.pendingCount == 3 && s.queueKey(home + "/code/app/main.py", isDir: false) == home + "/code/app")
    s.enqueue(home + "/Documents/稿.pages/Data/a.jpg", id: 65)
    check("文件：文档包里的改动折成文档包", s.pendingCount == 4 && s.queueKey(home + "/Documents/稿.pages/Data/a.jpg", isDir: false) == home + "/Documents/稿.pages")
    let f = try! s.next(.forward, cursor: c, limit: 200, now: now)
    check("文件：增量 = 新文件、删除、仓库根、文档包各一条", f.items.count == 4 && f.items.contains { $0.kind == "file.removed" && $0.text == "~/Documents/report.pdf" }
          && f.items.contains { $0.kind == "file.meta" && $0.text == "~/Documents/new.txt" } && f.items.contains { $0.kind == "file.meta" && $0.text == "~/Documents/稿.pages" }
          && f.items.contains { $0.kind == "file.dir_meta" && $0.text == "~/code/app" && $0.meta["zone"] as? String == "repo" })
    check("文件：事件 id 游标", f.cursor["event_id"] == "65")
    s.committed(f.cursor)
    check("文件：确认后出队", s.pendingCount == 0)
    s.enqueue(home + "/code/app/main.py", id: 70)
    let f2 = try! s.next(.forward, cursor: f.cursor, limit: 200, now: now)
    check("文件：同一个仓库同一天再改，指纹不变（Core 去重，一天一条）", f2.items.count == 1 && f2.items[0].contentHash == f.items.first { $0.kind == "file.dir_meta" }?.contentHash)
    // 新建目录的事件：看它的直接子文件，同样过规则
    mk("Inbox/a.docx", "x"); mk("Inbox/b.py", "x"); mk("Inbox/.hidden.md", "x")
    s.enqueue(home + "/Inbox", id: 80, isDir: true)
    let f3 = try! s.next(.forward, cursor: f2.cursor, limit: 200, now: now)
    check("文件：目录事件只收直接子项里的文档", f3.items.filter { $0.kind == "file.meta" }.map(\.text) == ["~/Inbox/a.docx"])
    check("文件：路径顺序比较", FilesSource.notAfter(FilesSource.comps("/a/b"), FilesSource.comps("/a/b/c")) && !FilesSource.notAfter(FilesSource.comps("/a/c"), FilesSource.comps("/a/b/z")))
}

// MARK: 文件系统：worktree、整目录删除、媒体折叠、增量上限（bugs-0.3.9.1 M2）

do {
    let home = tmp.appendingPathComponent("fshome2").path
    let mk = { (rel: String, body: String) in
        let p = home + "/" + rel
        try! fm.createDirectory(atPath: (p as NSString).deletingLastPathComponent, withIntermediateDirectories: true)
        try! Data(body.utf8).write(to: URL(fileURLWithPath: p))
    }
    // git worktree / submodule：.git 是一个指针文件
    mk("Documents/pam-wt/.git", "gitdir: /Users/u/repo/.git/worktrees/pam-wt")
    mk("Documents/pam-wt/README.md", "# x")
    for i in 0..<30 { mk("Documents/pam-wt/shots/s\(i).png", "x"); mk("Documents/pam-wt/docs/d\(i).md", "x") }
    // CI runner 的工作目录：检出是仓库，旁边的 _actions / _temp 不进
    mk("actions-runner/_work/repo/repo/.git/HEAD", "ref")
    mk("actions-runner/_work/repo/repo/README.md", "x")
    mk("actions-runner/_work/_actions/_temp_ef1f/_staging/upload-artifact-x/CODE_OF_CONDUCT.md", "x")
    mk("actions-runner/_work/_temp/report.html", "x")
    mk("actions-runner/_diag/Runner_1.log.txt", "x")
    // 解包出来的 drawable：25 张图 + 2 个文档；另一个目录只有 3 张图
    for i in 0..<25 { mk("Documents/apk/res/drawable/i\(i).png", "x") }
    mk("Documents/apk/res/drawable/notes.md", "x"); mk("Documents/apk/res/drawable/spec.pdf", "x")
    for i in 0..<3 { mk("Desktop/shot\(i).png", "x") }
    let s = FilesSource(home: home)
    s.currentEventID = { 1 }
    var all: [Observation] = [], c: [String: String] = [:], n = 0
    repeat {
        let b = try! s.next(.backfill, cursor: c, limit: 200, now: now)
        all += b.items; c = b.cursor; n += 1
        if !b.more { break }
    } while n < 50
    let rel = { (o: Observation) in String((o.meta["path"] as? String ?? "").dropFirst(home.count + 1)) }
    let dirs = Dictionary(all.filter { $0.kind == "file.dir_meta" }.map { (rel($0), $0) }, uniquingKeysWith: { a, _ in a })
    check("文件：worktree（.git 是文件）只记仓库根一条", dirs["Documents/pam-wt"]?.meta["zone"] as? String == "repo" && !all.contains { rel($0).hasPrefix("Documents/pam-wt/") })
    check("文件：worktree 的 .git 文件在增量里也认成仓库", s.isRepo(home + "/Documents/pam-wt") && s.queueKey(home + "/Documents/pam-wt/shots/s1.png", isDir: false) == home + "/Documents/pam-wt")
    check("文件：runner 的检出只记仓库根，_actions / _temp / _diag 不进",
          dirs["actions-runner/_work/repo/repo"]?.meta["zone"] as? String == "repo" && !all.contains { let p = rel($0); return p.hasPrefix("actions-runner/") && p != "actions-runner/_work/repo/repo" })
    check("文件：一个目录多于 20 张图只记一条 media，文档照记",
          dirs["Documents/apk/res/drawable"]?.meta["zone"] as? String == "media" && dirs["Documents/apk/res/drawable"]?.meta["children"] as? Int == 25
          && Set(all.filter { $0.kind == "file.meta" && rel($0).hasPrefix("Documents/apk/") }.map(rel)) == ["Documents/apk/res/drawable/notes.md", "Documents/apk/res/drawable/spec.pdf"])
    check("文件：图少的目录逐个记", all.filter { $0.kind == "file.meta" && rel($0).hasPrefix("Desktop/shot") }.count == 3)

    // 整个 worktree 删掉（.git 也没了，认不出仓库）：排着的几十个删除只记最上面一层一条
    let wtFiles = (0..<30).flatMap { ["Documents/pam-wt/shots/s\($0).png", "Documents/pam-wt/docs/d\($0).md"] } + ["Documents/pam-wt/README.md"]
    try! fm.removeItem(atPath: home + "/Documents/pam-wt")
    let fresh = FilesSource(home: home)  // 新实例：没有仓库缓存，和 App 重启后重放 FSEvents 一样
    for (i, f) in wtFiles.enumerated() { fresh.enqueue(home + "/" + f, id: UInt64(100 + i), isDir: false) }
    fresh.enqueue(home + "/Documents/pam-wt/shots", id: 200, isDir: true)
    let f1 = try! fresh.next(.forward, cursor: c, limit: 500, now: now)
    check("文件：删掉的 worktree 只记一条目录级删除", f1.items.count == 1 && f1.items[0].kind == "file.removed" && f1.items[0].text == "~/Documents/pam-wt"
          && f1.items[0].meta["zone"] as? String == "dir" && (f1.items[0].meta["children"] as? Int ?? 0) >= wtFiles.count)
    fresh.committed(f1.cursor)
    // 目录还在、一批删了 25 张：只记目录一条；同目录只删 2 个：逐个记
    for i in 0..<25 { try! fm.removeItem(atPath: home + "/Documents/apk/res/drawable/i\(i).png"); fresh.enqueue(home + "/Documents/apk/res/drawable/i\(i).png", id: UInt64(300 + i), isDir: false) }
    for i in 0..<2 { try! fm.removeItem(atPath: home + "/Desktop/shot\(i).png"); fresh.enqueue(home + "/Desktop/shot\(i).png", id: UInt64(400 + i), isDir: false) }
    let f2 = try! fresh.next(.forward, cursor: f1.cursor, limit: 500, now: now)
    check("文件：一批删多了记目录一条，删得少逐个记", f2.items.count == 3 && f2.items.allSatisfy { $0.kind == "file.removed" }
          && f2.items.contains { $0.text == "~/Documents/apk/res/drawable" && $0.meta["zone"] as? String == "bulk" && $0.meta["children"] as? Int == 25 }
          && f2.items.filter { $0.text.hasPrefix("~/Desktop/shot") }.count == 2)
    fresh.committed(f2.cursor)
    // 一批拷进 30 张图：按目录重看，折成一条 media
    for i in 0..<30 { mk("Downloads/pack/p\(i).jpg", "x"); fresh.enqueue(home + "/Downloads/pack/p\(i).jpg", id: UInt64(500 + i), isDir: false) }
    let f3 = try! fresh.next(.forward, cursor: f2.cursor, limit: 500, now: now)
    check("文件：一批拷进很多图只记一条 media", f3.items.count == 1 && f3.items[0].kind == "file.dir_meta" && f3.items[0].meta["zone"] as? String == "media")
    fresh.committed(f3.cursor)
    // 每天总量上限：删除也算，到了就不再报，第二天重新计
    let capped = FilesSource(home: home)
    capped.forwardCap = 3
    for i in 0..<5 { mk("Inbox2/n\(i).md", "x"); capped.enqueue(home + "/Inbox2/n\(i).md", id: UInt64(600 + i), isDir: false) }
    var gc = f3.cursor
    gc["fw_n"] = nil
    let g1 = try! capped.next(.forward, cursor: gc, limit: 500, now: now)
    check("文件：增量每天到上限就不再报", g1.items.count == 3 && g1.cursor["fw_n"] == "3" && g1.cursor["event_id"] == "604")
    capped.committed(g1.cursor)
    capped.enqueue(home + "/Inbox2/n0.md", id: 700, isDir: false)
    try! fm.removeItem(atPath: home + "/Desktop/shot2.png"); capped.enqueue(home + "/Desktop/shot2.png", id: 701, isDir: false)
    let g2 = try! capped.next(.forward, cursor: g1.cursor, limit: 500, now: now)
    check("文件：上限按天，删除也计入", g2.items.isEmpty && g2.cursor["fw_n"] == "3" && g2.cursor["event_id"] == "701" && !g2.more)
    let g3 = try! capped.next(.forward, cursor: g1.cursor, limit: 500, now: now.addingTimeInterval(Ingest.day))
    check("文件：第二天重新计", g3.items.count == 2 && g3.cursor["fw_n"] == "2")

    // 当天已达 forwardCap：不列目录（0 次 list）、推进 event_id 到队列最大 id、返回 more=false，经 IngestRunner 一次性清掉积压且不空转
    let wakeDir = home + "/Downloads/_pm_deliverable_assets/re/Wake"
    for i in 0..<25 { mk("Downloads/_pm_deliverable_assets/re/Wake/sub-\(i)/a.md", "x") }
    let cappedRunnerSrc = FilesSource(home: home)
    cappedRunnerSrc.forwardCap = 3
    var walkedAtCap: [String] = []
    cappedRunnerSrc.onList = { walkedAtCap.append($0) }
    for i in 0..<25 { cappedRunnerSrc.enqueue(wakeDir + "/sub-\(i)", id: UInt64(801 + i), isDir: true) }
    let capStore = IngestCursorStore(url: tmp.appendingPathComponent("cap-cursors.json"))
    let capDay = Int(now.timeIntervalSince1970 / Ingest.day)
    capStore.set("files", [
        "rules": FilesSource.rules, "backfill_done": "1",
        "reconciled_at": Ingest.fmt(now.timeIntervalSince1970.rounded()),
        "forward_at": Ingest.fmt((now.timeIntervalSince1970 - 120).rounded()),
        "event_id": "800", "fw_d": String(capDay), "fw_n": "3",
    ])
    var capPublishes = 0
    let capRunner = IngestRunner(sources: [cappedRunnerSrc], store: capStore) { _, _, _ in capPublishes += 1; return true }
    capRunner.batchLimit = 5
    capRunner.batchPause = 0
    let capOut = run { await capRunner.runOnce(now: now) }
    let capSaved = capStore.get("files")
    check("文件：到日上限后 forward 0 次 list()、一次性清空积压并推进 event_id",
          capOut["files"] == 0 && capPublishes == 0 && walkedAtCap.isEmpty && cappedRunnerSrc.pendingCount == 0
          && capSaved["event_id"] == "825" && capSaved["forward_at"] == Ingest.fmt(now.timeIntervalSince1970.rounded())
          && capRunner.due(cappedRunnerSrc, cursor: capSaved, now: now.addingTimeInterval(15), triggered: false) == nil)
    // 中途触达上限：第一批发完剩余额度，下一批立即短路清掉剩余目录（不再走后面 20 个目录）
    let midSrc = FilesSource(home: home)
    midSrc.forwardCap = 3
    var midWalked: [String] = []
    midSrc.onList = { midWalked.append($0) }
    for i in 0..<25 { midSrc.enqueue(wakeDir + "/sub-\(i)", id: UInt64(901 + i), isDir: true) }
    let midStore = IngestCursorStore(url: tmp.appendingPathComponent("mid-cursors.json"))
    midStore.set("files", [
        "rules": FilesSource.rules, "backfill_done": "1",
        "reconciled_at": Ingest.fmt(now.timeIntervalSince1970.rounded()),
        "forward_at": Ingest.fmt((now.timeIntervalSince1970 - 120).rounded()),
        "event_id": "900", "fw_d": String(capDay), "fw_n": "2",
    ])
    let midRunner = IngestRunner(sources: [midSrc], store: midStore) { _, _, _ in true }
    midRunner.batchLimit = 5
    midRunner.batchPause = 0
    let midOut = run { await midRunner.runOnce(now: now) }
    check("文件：中途到上限后剩余积压立即短路排空，不继续遍历目录",
          midOut["files"] == 1 && midSrc.pendingCount == 0 && midWalked.count == 5
          && midStore.get("files")["event_id"] == "925" && midStore.get("files")["fw_n"] == "3")
}

// MARK: 屏幕：AX 降噪文本

do {
    func el(_ role: String, title: String = "", value: String = "", subrole: String = "", desc: String = "", depth: Int = 1) -> UIElement {
        var e = UIElement(role: role); e.title = title; e.value = value; e.subrole = subrole; e.desc = desc; e.depth = depth; return e
    }
    let tree = [
        el("AXWindow", title: "登录", depth: 0),
        el("AXGroup", depth: 1),
        el("AXGroup", depth: 2),
        el("AXStaticText", title: "欢迎回来", depth: 2),
        el("AXTextField", value: "me@example.com", desc: "邮箱", depth: 2),
        el("AXTextField", value: "hunter2", subrole: "AXSecureTextField", desc: "密码", depth: 2),
        el("AXTextField", value: "s3cr3t", desc: "Password", depth: 2),
        el("AXStaticText", title: "欢迎回来", depth: 2),
        el("AXButton", title: "登录", depth: 2),
    ]
    let d = AXDigest.render(tree)
    check("AX：没字的空 Group 省略", !d.text.contains("Group"))
    check("AX：稀疏编号只给可操作的", d.text.contains("[0] TextField \"邮箱\" = me@example.com") && d.text.contains("[3] Button \"登录\"") && !d.text.contains("] StaticText"))
    check("AX：安全输入框值脱敏", !d.text.contains("hunter2") && !d.text.contains("s3cr3t") && d.text.components(separatedBy: "[redacted]").count == 3)
    check("AX：连续重复行不合并时保留、静态文字无编号", d.text.contains("欢迎回来"))
    check("AX：计数", d.count == 4)
    let many = (0..<1000).map { el("AXStaticText", title: "行 \($0)", depth: 1) }
    let big = AXDigest.render(many)
    check("AX：限行数", big.truncated && big.text.split(separator: "\n").count <= AXDigest.maxLines)

    let q = ScreenSource()
    check("屏幕：收下", q.add(app: "Safari", bundleID: "com.apple.Safari", window: "西藏路书", digest: d.text, elements: d.count, dwell: 31, at: now))
    check("屏幕：10 分钟内同内容不重复", !q.add(app: "Safari", bundleID: "com.apple.Safari", window: "西藏路书", digest: d.text, elements: d.count, dwell: 40, at: now.addingTimeInterval(60)))
    q.add(app: "Notes", bundleID: "com.apple.Notes", window: "购物", digest: "", elements: 0, dwell: 30, at: now)
    let b = try! q.next(.forward, cursor: [:], limit: 200, now: now)
    check("屏幕：forward 出队列", b.items.count == 2 && b.items[0].kind == "screen.app" && b.items[0].text.hasPrefix("Safari — 西藏路书"))
    check("屏幕：没有图", !b.items.contains { $0.meta.keys.contains { $0.contains("png") || $0.contains("image") || $0.contains("screenshot") } })
    q.committed(b.cursor)
    check("屏幕：确认后清队列", q.queued == 0)
    q.committed(["seq": "other:99"])
    check("屏幕：别的进程的游标不误删", q.queued == 0)
    let empty = try! q.next(.backfill, cursor: [:], limit: 200, now: now)
    check("屏幕：没有回填", empty.items.isEmpty && !empty.more)
}

// ---------- 上报形状（ingest-schema §4 / §5 sources.publish） ----------
do {
    let at = Date(timeIntervalSince1970: 1_762_700_000.5)
    let o = Observation(kind: "mail.message", observedAt: at, text: "subject", rawRef: "mail:7",
                        entities: ["a@b.com", "+86 138 0000 0000", "example.com", "张三"], meta: ["mailbox": "INBOX", "body_status": "missing"])
    let d = o.dict()
    check("形状：只有 schema 的键", Set(d.keys) == ["kind", "observed_at", "text", "raw_ref", "dedup_key", "entities"])
    check("形状：observed_at 毫秒", d["observed_at"] as? Int == 1_762_700_000_500)
    check("形状：dedup_key = contentHash", d["dedup_key"] as? String == o.contentHash)
    check("形状：meta 折进正文末行", (d["text"] as? String) == "subject\n[meta] body_status=missing; mailbox=INBOX")
    let ents = d["entities"] as? [[String: String]] ?? []
    check("形状：实体补 type", ents.map { $0["type"] ?? "" } == ["email", "phone", "url", "mention"] && ents[3]["value"] == "张三")
    let gone = Observation(kind: "contact.removed", observedAt: at, text: "", rawRef: "contact:X1").dict()
    check("形状：删除类正文不空", gone["text"] as? String == "contact.removed contact:X1" && gone["entities"] == nil)
    check("数据源 id 合 ingest-schema §1", Ingest.contracts.values.allSatisfy { $0.id.range(of: #"^[a-z0-9_]+(\.[a-z0-9_]+){1,2}$"#, options: .regularExpression) != nil && $0.id.count <= 64 })
    let kinds = ["browser.visit", "browser.bookmark.removed", "calendar.event.removed", "imessage.retracted", "file.dir_meta", "screen.app"]
    check("kind 不超 32 字、小写", kinds.allSatisfy { $0.count <= 32 && $0 == $0.lowercased() })
    check("origin_kind 在 schema 枚举里", Set(Ingest.contracts.values.map(\.origin)).isSubset(of: ["device", "file", "browser", "agent_runtime", "screen", "mail", "message", "import", "app", "image"]))
}

// ---------- 开关：忙、每源开关、退避 ----------
do {
    let f = IngestFlags()
    check("开关：默认全开、不忙", f.enabled("mail") && f.syncing("mail") && !f.busy)
    f.status(session: "s1", activity: "working"); f.status(session: "s2", activity: "thinking")
    f.status(session: "s1", activity: "idle")
    check("开关：还有会话在跑就算忙", f.busy)
    f.status(session: "s2", activity: "needs_approval")
    check("开关：等审批不算忙", !f.busy)
    f.set("mail", read: false, sync: true)
    f.set("files", read: true, sync: false)
    check("开关：按 Core 的读取 / 持续同步", !f.enabled("mail") && f.enabled("files") && !f.syncing("files") && f.syncing("mail"))
    f.set("mail", read: true, sync: true)
    check("开关：再打开", f.enabled("mail"))
    let devs: [[String: Any]] = [["device_id": "mac-a", "read_enabled": false], ["device_id": "mac-b", "read_enabled": true]]
    check("开关：数据源页单关这台，这台停读", !IngestFlags.readOn(["read_enabled": true, "devices": devs], device: "mac-a"))
    check("开关：单关别的电脑不影响这台", IngestFlags.readOn(["read_enabled": true, "devices": devs], device: "mac-b"))
    check("开关：这台还没有数据（不在 devices 里）按整源", IngestFlags.readOn(["read_enabled": true, "devices": devs], device: "mac-c")
          && IngestFlags.readOn(["read_enabled": true], device: "mac-c"))
    check("开关：整源关了哪台都停", !IngestFlags.readOn(["read_enabled": false, "devices": devs], device: "mac-b"))
    let t = Date(timeIntervalSince1970: 1_000_000)
    check("退避：模块关着全停", IngestFlags.backoffKey("module_disabled", source: "mac.mail") == "*")
    check("退避：条目不合法只停这个", IngestFlags.backoffKey("bad_request", source: "mac.mail") == "mac.mail")
    check("退避：没登记、断线不停", IngestFlags.backoffKey("not_found", source: "mac.mail") == nil && IngestFlags.backoffKey("timeout", source: "mac.mail") == nil)
    f.pause("mac.mail", now: t)
    check("退避：期间停、别的不停", f.paused("mac.mail", now: t.addingTimeInterval(60)) && !f.paused("mac.fs", now: t.addingTimeInterval(60)))
    check("退避：到点恢复", !f.paused("mac.mail", now: t.addingTimeInterval(IngestFlags.backoff + 1)))
    f.pause("*", now: t)
    check("退避：* 全停", f.paused("mac.fs", now: t.addingTimeInterval(60)))
    f.resetPause()
    check("退避：换连接清掉", !f.paused("mac.fs", now: t.addingTimeInterval(60)))
}

print(fails == 0 ? "全部通过" : "\(fails) 项失败")
exit(fails == 0 ? 0 : 1)
