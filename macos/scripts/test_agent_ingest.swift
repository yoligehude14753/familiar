// 读其他 AI 工具会话（IngestAgents.swift）的纯逻辑测试：发现、按偏移读整行、裁剪、raw deflate、SQLite 只读快照按列回数组、一轮 plan → diff → push（假 Core）。
// 全部在临时目录下，不读真实的 ~/.claude 等，不连 Core。跑法：bash macos/scripts/test_agent_ingest.sh
import Foundation
import SQLite3

var fails = 0
func check(_ name: String, _ ok: Bool) {
    if !ok { fails += 1 }
    print(ok ? "ok  " : "FAIL", name)
}

let fm = FileManager.default
let tmp = fm.temporaryDirectory.appendingPathComponent("pam-test-agent-ingest-\(UUID().uuidString)")
try! fm.createDirectory(at: tmp, withIntermediateDirectories: true)
defer { try? fm.removeItem(at: tmp) }

func line(_ o: [String: Any]) -> String { String(decoding: try! JSONSerialization.data(withJSONObject: o, options: [.sortedKeys]), as: UTF8.self) + "\n" }
func write(_ p: String, _ s: String, mtime: Double? = nil) {
    try? fm.createDirectory(atPath: (p as NSString).deletingLastPathComponent, withIntermediateDirectories: true)
    try! s.write(toFile: p, atomically: true, encoding: .utf8)
    if let mtime { try! fm.setAttributes([.modificationDate: Date(timeIntervalSince1970: mtime)], ofItemAtPath: p) }
}
func inflate(_ b64: String) -> String {
    String(decoding: (try! (Data(base64Encoded: b64)! as NSData).decompressed(using: .zlib)) as Data, as: UTF8.self)
}
func parsed(_ s: String) -> [NSDictionary] {
    s.split(separator: "\n").map { try! JSONSerialization.jsonObject(with: Data($0.utf8)) as! NSDictionary }
}
func run<T>(_ f: @escaping () async throws -> T) -> T {
    var out: T?
    let sem = DispatchSemaphore(value: 0)
    Task { out = try! await f(); sem.signal() }
    sem.wait()
    return out!
}

let claudeRules = AgentRules(["keep": [["type": ["user", "assistant"]]], "drop": ["toolUseResult", "snapshot"], "cap_in": ["tool_result"], "cap": 20])
let match = AgentMatch(["exts": [".jsonl"], "seg": "", "names": [] as [String], "prefix": "", "skip_dirs": ["subagents"]])

// ---------- 谓词 ----------
let codex = AgentMatch(["exts": [".jsonl", ".jsonl.zst"], "prefix": "rollout-"])
check("codex rollout .zst 收", codex.accepts("/h/.codex/sessions/2026/rollout-a.jsonl.zst"))
// zstd 归档判据（AgentReader.isZstdPath）：.zst 与 .zstd 都算 —— DSH 的会话是 session.v4.jsonl.zstd。
// 只认 .zst 会让这类源退化成按明文读，切不出一行
check("摄取认 .jsonl.zst", AgentReader.isZstdPath("/h/.codex/sessions/rollout-a.jsonl.zst"))
check("摄取认 .jsonl.zstd（DSH）", AgentReader.isZstdPath("/h/.dsh/sessions/s1/session.v4.jsonl.zstd"))
check("摄取认大写 .ZSTD", AgentReader.isZstdPath("/h/.dsh/sessions/s1/SESSION.V4.JSONL.ZSTD"))
check("明文 .jsonl 不算 zstd", !AgentReader.isZstdPath("/h/.claude/projects/a.jsonl"))
check("名字里带 zst 不算", !AgentReader.isZstdPath("/h/notes/zstd-cheatsheet.md"))
check("codex 非 rollout 不收", !codex.accepts("/h/.codex/sessions/2026/x.jsonl"))
let cursor = AgentMatch(["exts": [".jsonl"], "seg": "agent-transcripts"])
check("cursor 只收 agent-transcripts 下的", cursor.accepts("/h/.cursor/projects/p/agent-transcripts/a.jsonl") && !cursor.accepts("/h/.cursor/projects/p/x/a.jsonl"))
check("names 限定文件名", AgentMatch(["exts": [".jsonl"], "names": ["wire.jsonl"]]).accepts("/k/wire.jsonl") && !AgentMatch(["exts": [".jsonl"], "names": ["wire.jsonl"]]).accepts("/k/x.jsonl"))

// ---------- 裁剪（同 Core parse.trim_line） ----------
check("不要的行回 nil", claudeRules.trim(["type": "file-history-snapshot", "snapshot": [:]]) == nil)
let t = claudeRules.trim(["type": "user", "message": ["content": String(repeating: "长", count: 30)], "toolUseResult": ["big": 1]]) as? [String: Any]
check("去掉 drop 字段、用户说的话不截", t?["toolUseResult"] == nil && ((t?["message"] as? [String: Any])?["content"] as? String) == String(repeating: "长", count: 30))
let tr = claudeRules.trim(["type": "user", "message": ["content": [["type": "tool_result", "content": [["type": "text", "text": String(repeating: "长", count: 30)]]]]]]) as? [String: Any]
let trText = (((tr?["message"] as? [String: Any])?["content"] as? [[String: Any]])?.first?["content"] as? [[String: Any]])?.first?["text"] as? String
check("工具结果块里的字符串截到 cap 字", trText == String(repeating: "长", count: 20))
let codexRules = AgentRules(["keep": [["type": ["session_meta"]], ["type": ["response_item"], "payload.type": ["message"]]], "drop": [] as [String], "cap": 100])
check("点路径匹配", codexRules.trim(["type": "response_item", "payload": ["type": "message"]]) != nil && codexRules.trim(["type": "response_item", "payload": ["type": "reasoning"]]) == nil)
let tl = claudeRules.trimLines(Data((line(["type": "user", "message": ["content": "hi"]]) + "not json\n" + line(["type": "progress"])).utf8))
check("trimLines 丢坏行和不要的行", parsed(String(decoding: tl, as: UTF8.self)) == [["type": "user", "message": ["content": "hi"]]] as [NSDictionary])
check("raw deflate 往返", inflate(AgentFiles.deflate(Data("hello\n".utf8))) == "hello\n")

// ---------- 发现 / 读 ----------
let root = tmp.appendingPathComponent(".claude/projects").path
write(root + "/p/old.jsonl", line(["type": "user", "message": ["content": "old"]]), mtime: 1000)
write(root + "/p/mid.jsonl", line(["type": "assistant", "message": ["content": "mid"]]) + line(["type": "progress"]), mtime: 2000)
write(root + "/p/new.jsonl", line(["type": "user", "message": ["content": "new"], "toolUseResult": ["x": 1]]))
write(root + "/p/subagents/s.jsonl", line(["type": "user"]))
write(root + "/p/note.txt", "x")
let found = AgentFiles.discover(roots: [root, tmp.appendingPathComponent("missing").path], match: match)
check("发现：从新到旧、跳过 skip_dirs 和别的扩展名", found.map { ($0.path as NSString).lastPathComponent } == ["new.jsonl", "mid.jsonl", "old.jsonl"])

let rp = tmp.appendingPathComponent("r.jsonl").path
write(rp, line(["a": 1]) + line(["b": 2]) + "{\"partial\":")
let r1 = try! AgentFiles.readRange(rp, offset: 0, chunk: 1024)
check("读到最后一个换行为止", String(decoding: r1.data, as: UTF8.self) == line(["a": 1]) + line(["b": 2]) && r1.end == r1.data.count && !r1.reset)
let r2 = try! AgentFiles.readRange(rp, offset: 0, chunk: 4)
check("一块装不下一行：往后找换行，不截半行", String(decoding: r2.data, as: UTF8.self) == line(["a": 1]) + line(["b": 2]))
let r3 = try! AgentFiles.readRange(rp, offset: r1.end, chunk: 1024)
check("只剩没写完的一行：不读", r3.data.isEmpty && r3.end == r1.end)
write(rp, line(["a": 1]))
check("截短了：从头读", (try! AgentFiles.readRange(rp, offset: r1.end, chunk: 1024)).reset)

// ---------- 外部 SQLite：只读打开原库、不复制、按列回数组 ----------
let dbp = tmp.appendingPathComponent("oc/opencode.db").path
try! fm.createDirectory(atPath: (dbp as NSString).deletingLastPathComponent, withIntermediateDirectories: true)
var h: OpaquePointer?
sqlite3_open(dbp, &h)
sqlite3_exec(h, "PRAGMA journal_mode=WAL; CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT, n TEXT); INSERT INTO t(v, n) VALUES ('a', NULL), ('b', 'x'), ('c', NULL);", nil, nil, nil)
// 不关：-wal 里的行也要读得到
func tmpCopies() -> Int { ((try? fm.contentsOfDirectory(atPath: fm.temporaryDirectory.path)) ?? []).filter { $0.hasPrefix("pam-ingest-") }.count }
let copiesBefore = tmpCopies()
let snap = try! SQLiteReader(opening: URL(fileURLWithPath: dbp))
let rows = try! snap.rows("SELECT id, v, n FROM t WHERE id > ? ORDER BY id LIMIT ?", [1, 5])
check("按列顺序回数组，NULL 是 NSNull", rows.count == 2 && rows[0][0] as? Int64 == 2 && rows[0][1] as? String == "b" && rows[1][2] is NSNull)
check("只读：写不了原库", (try? snap.rows("DELETE FROM t")) == nil)
check("没在临时目录复制库", tmpCopies() == copiesBefore && !snap.immutable)

// 对方用独占锁拿着库（Chrome 的 History）：日志是空的 → immutable 读；正在写（日志有内容）→ busy，下一轮再试
let xp = tmp.appendingPathComponent("ex dir/中 文?#%.db").path
try! fm.createDirectory(atPath: (xp as NSString).deletingLastPathComponent, withIntermediateDirectories: true)
var xh: OpaquePointer?
sqlite3_open(xp, &xh)
sqlite3_exec(xh, "PRAGMA journal_mode=TRUNCATE; PRAGMA locking_mode=EXCLUSIVE; CREATE TABLE v(id INTEGER PRIMARY KEY, u TEXT); INSERT INTO v(u) VALUES ('x'), ('y');", nil, nil, nil)
let ex = try! SQLiteReader(opening: URL(fileURLWithPath: xp))
check("独占锁、没在写：immutable 读得到（路径带空格、中文、? # %）", ex.immutable && (try? ex.rows("SELECT COUNT(*) FROM v"))?.first?.first as? Int64 == 2)
sqlite3_exec(xh, "BEGIN EXCLUSIVE; INSERT INTO v(u) VALUES ('z');", nil, nil, nil)
var gotBusy = false
do { _ = try SQLiteReader(opening: URL(fileURLWithPath: xp)) } catch IngestError.busy { gotBusy = true } catch {}
check("独占锁、正在写：报 busy，不复制", gotBusy && tmpCopies() == copiesBefore)
sqlite3_exec(xh, "COMMIT;", nil, nil, nil)
sqlite3_close(xh)
check("URI 转义", SQLiteReader.uri("/a b/c?#%.db", immutable: true) == "file:/a%20b/c%3F%23%25.db?mode=ro&immutable=1")

// 启动清残留：只删 pam-ingest-*
let sweepDir = tmp.appendingPathComponent("sweep")
for n in ["pam-ingest-AAA", "pam-ingest-BBB", "keep-me"] {
    try! fm.createDirectory(at: sweepDir.appendingPathComponent(n), withIntermediateDirectories: true)
    try! Data("x".utf8).write(to: sweepDir.appendingPathComponent(n).appendingPathComponent("state.vscdb"))
}
check("启动清掉残留快照目录、别的不动", SQLiteReader.sweepLeftovers(in: sweepDir) == 2
      && (try! fm.contentsOfDirectory(atPath: sweepDir.path)) == ["keep-me"])

// ---------- 一轮（假 Core） ----------
final class FakeCore: @unchecked Sendable {
    var calls: [(String, [String: Any])] = []
    var offsets: [String: Int] = [:]
    var pushes = 0, yieldAfter = Int.max, on = true
    var dbQueries = 0
    let root: String, db: String
    init(root: String, db: String) { self.root = root; self.db = db }
    func call(_ m: String, _ p: [String: Any]) async throws -> [String: Any] {
        calls.append((m, p))
        switch m {
        case "agents.ingest.plan":
            guard on else { return ["on": false, "reason": "core_reads_local", "sources": [] as [Any]] }
            return ["on": true, "env_keys": ["CLAUDE_CONFIG_DIR"], "advice": ["wait_ms": 0],
                    "limits": ["chunk_bytes": 1 << 20, "push_bytes": 1 << 20, "push_files": 1, "diff_page": 2, "sql_limit": 2, "whole_bytes": 1 << 20],
                    "sources": [["id": "claude", "fmt": "jsonl", "roots": [root], "match": ["exts": [".jsonl"], "skip_dirs": ["subagents"]],
                                 "lines": ["keep": [["type": ["user", "assistant"]]], "drop": ["toolUseResult"], "cap": 100]],
                                ["id": "opencode", "fmt": "sqlite", "roots": [db], "match": ["exts": [".db"]],
                                 "sqlite": [db: ["sql": "SELECT id, v FROM t WHERE id > ? ORDER BY id LIMIT ?", "params": [0, 2], "cursor": ["id": 0]]]]]]
        case "agents.ingest.diff":
            let files = p["files"] as? [[String: Any]] ?? []
            return ["want": files.compactMap { f -> [String: Any]? in
                let path = f["path"] as! String, size = f["size"] as! Int
                return (offsets[path] ?? 0) < size ? ["source": "claude", "path": path, "offset": offsets[path] ?? 0] : nil }]
        default:
            pushes += 1
            var done: [[String: Any]] = []
            for f in p["files"] as? [[String: Any]] ?? [] {
                offsets[f["path"] as! String] = f["end"] as? Int
                done.append(["path": f["path"]!, "offset": f["end"]!, "done": (f["end"] as! Int) >= (f["size"] as! Int)])
            }
            var out: [String: Any] = ["added": 1, "files": done, "advice": ["wait_ms": 0, "yield": pushes >= yieldAfter]]
            if let d = (p["db"] as? [[String: Any]])?.first {
                dbQueries += 1
                let rows = d["rows"] as? [[Any]] ?? []
                let last = (rows.last?.first as? Int64).map(Int.init) ?? 0
                let more = rows.count == 2
                out["db"] = [["more": more, "query": ["sql": "SELECT id, v FROM t WHERE id > ? ORDER BY id LIMIT ?", "params": [last, 2], "cursor": ["id": last]]]]
            }
            return out
        }
    }
}

let core = FakeCore(root: root, db: dbp)
let reader = AgentReader()
let res = run { try await reader.round(deviceID: "mac1", home: tmp.path, env: ["CLAUDE_CONFIG_DIR": "/x/claude", "SECRET": "s"], call: core.call) }
let plans = core.calls.filter { $0.0 == "agents.ingest.plan" }
check("只带 Core 要的环境变量重新 plan", plans.count == 2 && (plans[1].1["env"] as? [String: String]) == ["CLAUDE_CONFIG_DIR": "/x/claude"])
let totals = core.calls.first { $0.0 == "agents.ingest.diff" && $0.1["totals"] != nil }?.1["totals"] as? [String: [String: Any]]
check("报总数", totals?["claude"]?["files"] as? Int == 3)
let pushed = core.calls.filter { $0.0 == "agents.ingest.push" }.compactMap { ($0.1["files"] as? [[String: Any]])?.first }
check("从新到旧推", pushed.map { (($0["path"] as! String) as NSString).lastPathComponent } == ["new.jsonl", "mid.jsonl", "old.jsonl"])
check("裁剪后压缩上传", parsed(inflate(pushed[0]["z"] as! String)) == [["type": "user", "message": ["content": "new"]]] as [NSDictionary])
check("end 是读到的字节数（含不要的行）", pushed[1]["end"] as? Int == (line(["type": "assistant", "message": ["content": "mid"]]) + line(["type": "progress"])).utf8.count)
let dbPushes = core.calls.filter { $0.0 == "agents.ingest.push" }.compactMap { ($0.1["db"] as? [[String: Any]])?.first }
check("SQLite 一批批读到 Core 说没有下一批", dbPushes.count == 2 && (dbPushes[0]["rows"] as? [[Any]])?.count == 2 && (dbPushes[1]["rows"] as? [[Any]])?.count == 1
      && (dbPushes[1]["cursor"] as? [String: Any])?["id"] as? Int == 2)
check("一轮读完不标 more", res.on && !res.more && !res.yielded && res.roots.contains(root))

// 第二轮：没变的文件不再报给 diff；库没变也不再复制快照
core.calls = []
write(root + "/p/old.jsonl", line(["type": "user", "message": ["content": "old"]]) + line(["type": "assistant", "message": ["content": "more"]]), mtime: 1000)
_ = run { try await reader.round(deviceID: "mac1", home: tmp.path, env: [:], call: core.call) }
let diffed = core.calls.filter { $0.0 == "agents.ingest.diff" && $0.1["totals"] == nil }.flatMap { ($0.1["files"] as? [[String: Any]] ?? []).map { (($0["path"] as! String) as NSString).lastPathComponent } }
check("第二轮只报变了的文件", diffed == ["old.jsonl"])
check("库没变不再读", core.calls.filter { $0.0 == "agents.ingest.push" && $0.1["db"] != nil }.isEmpty)

// Core 说让路：这一轮停下
let busy = FakeCore(root: root, db: dbp)
busy.yieldAfter = 1
let y = run { try await AgentReader().round(deviceID: "mac1", home: tmp.path, env: [:], call: busy.call) }
check("Core 说 yield 就停", y.yielded && y.more && busy.calls.filter { $0.0 == "agents.ingest.push" }.count == 1)
// 本机有进行中的回合
let r4 = AgentReader()
r4.busy = { true }
let b2 = FakeCore(root: root, db: dbp)
let y2 = run { try await r4.round(deviceID: "mac1", home: tmp.path, env: [:], call: b2.call) }
check("本机忙就停", y2.yielded && b2.calls.filter { $0.0 == "agents.ingest.push" }.count == 1)
// Core 就在本机
let local = FakeCore(root: root, db: dbp)
local.on = false
let l = run { try await AgentReader().round(deviceID: "mac1", home: tmp.path, env: [:], call: local.call) }
check("Core 自己读盘：plan 之后就停", !l.on && l.reason == "core_reads_local" && local.calls.count == 1)
sqlite3_close(h)

// ---------- SQLite 来源同样受 turn 上限：大库不能独占一轮把后序来源饿死 ----------
let bigDb = tmp.appendingPathComponent("oc-turn/opencode.db").path
try! fm.createDirectory(atPath: (bigDb as NSString).deletingLastPathComponent, withIntermediateDirectories: true)
var bh: OpaquePointer?
sqlite3_open(bigDb, &bh)
sqlite3_exec(bh, "CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT);", nil, nil, nil)
for i in 1...20 {
    sqlite3_exec(bh, "INSERT INTO t(v) VALUES ('v\(i)');", nil, nil, nil)
}
let wbRoot = tmp.appendingPathComponent("turn/workbuddy").path
write(wbRoot + "/wb.jsonl", line(["type": "user", "message": ["content": "wb"]]))
final class SqliteTurnCore: @unchecked Sendable {
    let db: String, wbRoot: String
    var offsets: [String: Int] = [:]
    var dbPushes = 0, wbPushes = 0
    var order: [String] = []
    init(db: String, wbRoot: String) { self.db = db; self.wbRoot = wbRoot }
    func call(_ m: String, _ p: [String: Any]) async throws -> [String: Any] {
        switch m {
        case "agents.ingest.plan":
            return ["on": true, "env_keys": [] as [String], "advice": ["wait_ms": 0],
                    "limits": ["chunk_bytes": 1 << 20, "push_bytes": 1 << 20, "push_files": 1, "diff_page": 50, "sql_limit": 2, "whole_bytes": 1 << 20],
                    "sources": [
                        ["id": "opencode", "agent": "opencode", "fmt": "sqlite", "roots": [db],
                         "match": ["exts": [".db"], "skip_dirs": [] as [String]],
                         "sqlite": [db: ["sql": "SELECT id, v FROM t WHERE id > ? ORDER BY id LIMIT ?", "params": [0, 2], "cursor": ["id": 0]]]],
                        ["id": "workbuddy", "agent": "workbuddy", "fmt": "jsonl", "roots": [wbRoot],
                         "match": ["exts": [".jsonl"], "skip_dirs": [] as [String]]]]]
        case "agents.ingest.diff":
            return ["want": (p["files"] as? [[String: Any]] ?? []).compactMap { f -> [String: Any]? in
                let path = f["path"] as! String, size = f["size"] as! Int
                return (offsets[path] ?? 0) < size ? ["source": f["source"]!, "path": path, "offset": offsets[path] ?? 0] : nil }]
        default:
            if let d = (p["db"] as? [[String: Any]])?.first {
                dbPushes += 1; order.append("opencode")
                let rows = d["rows"] as? [[Any]] ?? []
                let last = (rows.last?.first as? Int64).map(Int.init) ?? 0
                return ["added": rows.count, "advice": ["wait_ms": 0],
                        "db": [["more": true, "query": ["sql": "SELECT id, v FROM t WHERE id > ? ORDER BY id LIMIT ?", "params": [last, 2], "cursor": ["id": last]]]]]
            }
            for f in p["files"] as? [[String: Any]] ?? [] {
                offsets[f["path"] as! String] = f["end"] as? Int
                wbPushes += 1; order.append("workbuddy")
            }
            return ["added": 1, "files": [] as [Any], "advice": ["wait_ms": 0]]
        }
    }
}
let stc = SqliteTurnCore(db: bigDb, wbRoot: wbRoot)
let sr0 = run { try await AgentReader().round(deviceID: "mac-sqlite-turn", home: tmp.path, env: [:], call: stc.call) }
check("SQLite 来源单轮最多 turn 批，跑满即让出本源", stc.dbPushes == AgentReader.turn && sr0.more && !sr0.yielded)
check("大 SQLite 不饿死后序来源：同轮轮到 workbuddy 并入库", stc.wbPushes == 1 && stc.order == ["opencode", "opencode", "opencode", "workbuddy"])
sqlite3_close(bh)

// ---------- zstd 流式解压（Zstd.swift，译自 fzstd） ----------
func unzstd(_ d: Data, step: Int) throws -> Data {
    let s = ZstdStream()
    var out = Data(), i = 0
    while i < d.count {
        let j = min(i + step, d.count)
        try s.push([UInt8](d[i..<j]), final: false) { out.append(contentsOf: $0) }
        i = j
    }
    try s.push([], final: true) { out.append(contentsOf: $0) }
    return out
}
// 内置的一小份（zstd -19 压的，带校验和），不依赖本机有没有 zstd 命令
let tinyZ = Data(base64Encoded: "KLUv/SQ7hQEAlAJ7ImEiOjF9CnsiYiI6ImhlbGxvIHpzdGQifQp7ImMiOlsxLDIsM119CgEA4hUm8qQXqQ==")!
let tinyText = "{\"a\":1}\n{\"b\":\"hello hello hello hello zstd\"}\n{\"c\":[1,2,3]}\n"
check("解压内置样本（一次喂完 / 一字节一字节喂）", (try? unzstd(tinyZ, step: 1 << 20)) == Data(tinyText.utf8) && (try? unzstd(tinyZ, step: 1)) == Data(tinyText.utf8))
check("坏数据报错不崩", (try? unzstd(Data(tinyZ.prefix(20)) + Data(repeating: 0xff, count: 40), step: 7)) == nil)

// ---------- 跨来源轮转：yield 只暂停本轮，不把排在后面的来源饿死 ----------
final class RotCore: @unchecked Sendable {
    let roots: [String]
    var offsets: [String: Int] = [:]
    var sourceOf: [String: String] = [:]
    var pushed: [String] = []
    init(roots: [String]) { self.roots = roots }
    func call(_ m: String, _ p: [String: Any]) async throws -> [String: Any] {
        switch m {
        case "agents.ingest.plan":
            let ids = ["codex", "dsh", "workbuddy"]
            return ["on": true, "env_keys": [] as [String], "advice": ["wait_ms": 0],
                    "limits": ["chunk_bytes": 1 << 20, "push_bytes": 1 << 20, "push_files": 1, "diff_page": 50, "sql_limit": 2, "whole_bytes": 1 << 20],
                    "sources": zip(ids, roots).map { id, root in
                        ["id": id, "agent": id, "fmt": "jsonl", "roots": [root],
                         "match": ["exts": [".jsonl"], "skip_dirs": [] as [String]]] as [String: Any] }]
        case "agents.ingest.diff":
            return ["want": (p["files"] as? [[String: Any]] ?? []).compactMap { f -> [String: Any]? in
                let path = f["path"] as! String, size = f["size"] as! Int
                return (offsets[path] ?? 0) < size ? ["source": f["source"]!, "path": path, "offset": offsets[path] ?? 0] : nil }]
        default:
            for f in p["files"] as? [[String: Any]] ?? [] {
                let path = f["path"] as! String
                offsets[path] = f["end"] as? Int
                if let s = sourceOf[(path as NSString).lastPathComponent] { pushed.append(s) }
            }
            return ["added": 0, "files": [] as [Any], "advice": ["wait_ms": 0, "yield": true]]
        }
    }
}
let rotRoots = ["codex", "dsh", "workbuddy"].map { name -> String in
    let root = tmp.appendingPathComponent("rot/\(name)").path
    for i in 0..<4 {
        let p0 = root + "/\(name)-\(i).jsonl"
        write(p0, line(["i": i]), mtime: 1000 + Double(i))
    }
    return root
}
let rot = RotCore(roots: rotRoots)
for name in ["codex", "dsh", "workbuddy"] {
    for i in 0..<4 { rot.sourceOf["\(name)-\(i).jsonl"] = name }
}
let rotReader = AgentReader()
var rotSeq: [String] = []
var rotYielded = true
for _ in 0..<6 {
    let rr = run { try await rotReader.round(deviceID: "mac-rot", home: tmp.path, env: [:], call: rot.call) }
    rotYielded = rotYielded && rr.yielded && rr.more
}
rotSeq = rot.pushed
check("yield 不饿死后序来源：来源游标跨轮轮转", rotYielded && rotSeq == ["codex", "dsh", "workbuddy", "codex", "dsh", "workbuddy"])

// ---------- 同一来源：活跃明文 .jsonl 与历史 .jsonl.zst backlog 交替推进 ----------
let laneRoot = tmp.appendingPathComponent("lane/codex/sessions").path
let activePath = laneRoot + "/rollout-active.jsonl"
let old1 = laneRoot + "/rollout-old1.jsonl.zst", old2 = laneRoot + "/rollout-old2.jsonl.zst"
var activeText = (0..<200).map { line(["a": $0]) }.joined()
write(activePath, activeText, mtime: 5000)
write(old1, String(decoding: tinyZ, as: UTF8.self), mtime: 1000)
write(old2, String(decoding: tinyZ, as: UTF8.self), mtime: 1100)
final class LaneCore: @unchecked Sendable {
    let root: String
    var offsets: [String: Int] = [:], done: Set<String> = [], pushes: [[String: Any]] = []
    init(root: String) { self.root = root }
    func call(_ m: String, _ p: [String: Any]) async throws -> [String: Any] {
        switch m {
        case "agents.ingest.plan":
            return ["on": true, "advice": ["wait_ms": 0],
                    "limits": ["chunk_bytes": 100, "push_bytes": 1 << 20, "push_files": 1, "diff_page": 50, "sql_limit": 2, "whole_bytes": 1 << 20],
                    "sources": [["id": "codex", "agent": "codex", "fmt": "jsonl", "roots": [root],
                                 "match": ["exts": [".jsonl", ".jsonl.zst"], "prefix": "rollout-", "skip_dirs": [] as [String]]]]]
        case "agents.ingest.diff":
            return ["want": (p["files"] as? [[String: Any]] ?? []).compactMap { f -> [String: Any]? in
                let path = f["path"] as! String, size = f["size"] as! Int
                return !(path.hasSuffix(".zst") && done.contains(path)) && (offsets[path] ?? 0) < size ? ["source": "codex", "path": path, "offset": offsets[path] ?? 0] : nil }]
        default:
            var out: [[String: Any]] = []
            for f in p["files"] as? [[String: Any]] ?? [] {
                let path = f["path"] as! String, end = f["end"] as? Int ?? 0
                offsets[path] = end
                if path.hasSuffix(".zst") && f["eof"] as? Bool == true { done.insert(path) }
                pushes.append(f)
                out.append(["path": path, "offset": end, "done": path.hasSuffix(".zst") ? done.contains(path) : end >= (f["size"] as? Int ?? 0)])
            }
            return ["added": 0, "files": out, "advice": ["wait_ms": 0]]
        }
    }
}
let lc = LaneCore(root: laneRoot), lr = AgentReader()
let l1 = run { try await lr.round(deviceID: "mac-lane", home: tmp.path, env: [:], call: lc.call) }
let round1Paths = lc.pushes.map { ($0["path"] as! String) as NSString }.map { $0.lastPathComponent }
check("同一来源第一轮先推增量明文（大文件占满份额），历史归档留到下一轮", l1.more && !round1Paths.isEmpty && round1Paths.allSatisfy { $0 == "rollout-active.jsonl" } && !round1Paths.contains { $0.hasSuffix(".zst") })
lc.pushes = []
activeText += line(["a": 201]); write(activePath, activeText, mtime: 5100)
_ = run { try await lr.round(deviceID: "mac-lane", home: tmp.path, env: [:], call: lc.call) }
let round2Paths = lc.pushes.map { ($0["path"] as! String) as NSString }.map { $0.lastPathComponent }
let zstRound2 = round2Paths.filter { $0.hasSuffix(".jsonl.zst") }
check("同一来源下一轮先推历史 .zst backlog，不被持续增长的 .jsonl 饿死", zstRound2.count == 2 && zstRound2.first == round2Paths.first)
lc.pushes = []
activeText += line(["a": 202]); write(activePath, activeText, mtime: 5200)
_ = run { try await lr.round(deviceID: "mac-lane", home: tmp.path, env: [:], call: lc.call) }
let round3Paths = lc.pushes.map { ($0["path"] as! String) as NSString }.map { $0.lastPathComponent }
check("同一来源两类文件交替优先：第三轮又回到增量 .jsonl", round3Paths.first == "rollout-active.jsonl" && round3Paths.allSatisfy { $0 == "rollout-active.jsonl" })

// ---------- DSH_HOME 指向临时目录：仍扫描默认 ~/.dsh/sessions，去重 ----------
let dshHome = tmp.appendingPathComponent("dsh-real-home").path
let dshTmp = tmp.appendingPathComponent("dsh-tmp-home").path
let realSession = dshHome + "/.dsh/sessions/proj/u1/session.v4.jsonl.zstd"
let tempSession = dshTmp + "/sessions/proj/u2/session.v4.jsonl.zstd"
write(realSession, String(decoding: tinyZ, as: UTF8.self))
write(tempSession, String(decoding: tinyZ, as: UTF8.self))
let sr = AgentReader.sourceRoots(id: "dsh", agent: "dsh", roots: [dshTmp + "/sessions"], home: dshHome, env: ["DSH_HOME": dshTmp])
check("DSH_HOME 临时目录：同时保留 DSH_HOME/sessions 与默认 ~/.dsh/sessions", sr.count == 2 && sr.contains(dshTmp + "/sessions") && sr.contains(dshHome + "/.dsh/sessions"))
let srDup = AgentReader.sourceRoots(id: "dsh", agent: "dsh", roots: [dshHome + "/.dsh/sessions"], home: dshHome, env: ["DSH_HOME": dshHome + "/.dsh"])
check("DSH 根目录去重（默认 == DSH_HOME/sessions 时只扫一次）", srDup == [dshHome + "/.dsh/sessions"])
final class DshCore: @unchecked Sendable {
    let tmpRoot: String
    var diffed: [String] = [], pushed: [String] = []
    init(tmpRoot: String) { self.tmpRoot = tmpRoot }
    func call(_ m: String, _ p: [String: Any]) async throws -> [String: Any] {
        switch m {
        case "agents.ingest.plan":
            return ["on": true, "env_keys": ["DSH_HOME"], "advice": ["wait_ms": 0],
                    "limits": ["chunk_bytes": 1 << 20, "push_bytes": 1 << 20, "push_files": 40, "diff_page": 50, "sql_limit": 2, "whole_bytes": 1 << 20],
                    "sources": [["id": "dsh", "agent": "dsh", "fmt": "jsonl", "roots": [tmpRoot + "/sessions"],
                                 "match": ["exts": [".jsonl.zstd"], "prefix": "session.", "skip_dirs": [] as [String]]]]]
        case "agents.ingest.diff":
            let files = p["files"] as? [[String: Any]] ?? []
            diffed += files.compactMap { $0["path"] as? String }
            return ["want": files.map { ["source": "dsh", "path": $0["path"]!, "offset": 0] }]
        default:
            for f in p["files"] as? [[String: Any]] ?? [] { pushed.append(f["path"] as! String) }
            return ["added": 0, "files": [] as [Any], "advice": ["wait_ms": 0]]
        }
    }
}
let dc = DshCore(tmpRoot: dshTmp), dr = AgentReader()
_ = run { try await dr.round(deviceID: "mac-dsh", home: dshHome, env: ["DSH_HOME": dshTmp], call: dc.call) }
let canon = { (p: String) in URL(fileURLWithPath: p).resolvingSymlinksInPath().path }
let gotDsh = Set(dc.diffed.map(canon))
check("DSH_HOME 临时目录时真实 ~/.dsh/sessions 也被发现并推送", gotDsh == Set([canon(realSession), canon(tempSession)]) && Set(dc.pushed.map(canon)) == gotDsh)

/// 生成的假会话：n 行，内容有重复也有变化（压出来有 Huffman 字面量、FSE 序列、重复偏移）
func fakeSession(_ n: Int) -> String {
    (0..<n).map { (i: Int) -> String in
        let body: String = String(repeating: String("abcdefghij".dropFirst(i % 10)), count: 3 + i % 17)
        let text: String = "第 \(i) 句 \(body) \(i * 7919 % 10007)"
        let role: String = i % 2 == 0 ? "user" : "assistant"
        let content: [[String: Any]] = [["type": "input_text", "text": text]]
        let payload: [String: Any] = ["type": "message", "role": role, "content": content]
        return line(["type": "response_item", "payload": payload])
    }.joined()
}
let zstdBin = ["/opt/homebrew/bin/zstd", "/usr/local/bin/zstd", "/usr/bin/zstd"].first { fm.isExecutableFile(atPath: $0) }
let bigText = fakeSession(20000)
let bigPlain = tmp.appendingPathComponent("big.jsonl").path
write(bigPlain, bigText + "{\"tail-without-newline\":1}")
if let zstdBin {
    func zstd(_ args: [String], _ out: String) {
        let p = Process(); p.executableURL = URL(fileURLWithPath: zstdBin); p.arguments = ["-q", "-f"] + args + [bigPlain, "-o", out]
        try! p.run(); p.waitUntilExit()
    }
    for (name, args) in [("-1", ["-1"]), ("-3 带校验和", ["-3", "--check"]), ("-19", ["-19"]), ("--long=27 大窗口", ["-9", "--long=27"])] {
        let out = tmp.appendingPathComponent("big\(args.joined()).zst").path
        zstd(args, out)
        let z = try! Data(contentsOf: URL(fileURLWithPath: out))
        check("解压 zstd \(name)：和原文逐字节一致（按 1MB / 4099 字节分块喂）",
              (try? unzstd(z, step: 1 << 20)) == Data((bigText + "{\"tail-without-newline\":1}").utf8) && (try? unzstd(z, step: 4099)) == Data((bigText + "{\"tail-without-newline\":1}").utf8))
    }
    let two = tmp.appendingPathComponent("two.zst").path
    zstd(["-3"], two)
    let twoZ = try! Data(contentsOf: URL(fileURLWithPath: two))
    check("多帧连在一起", (try? unzstd(twoZ + twoZ, step: 65536)) == Data((bigText + "{\"tail-without-newline\":1}").utf8) + Data((bigText + "{\"tail-without-newline\":1}").utf8))

    // ---------- .zst 分段读（ZstSegments） ----------
    let zp = tmp.appendingPathComponent("codex/archived_sessions/rollout-big.jsonl.zst").path
    try! fm.createDirectory(atPath: (zp as NSString).deletingLastPathComponent, withIntermediateDirectories: true)
    zstd(["-3"], zp)
    let zsize = (try! fm.attributesOfItem(atPath: zp)[.size] as! NSNumber).intValue
    func segs(_ off: Int, _ chunk: Int) -> [ZstSegments.Segment] {
        let r = try! ZstSegments(path: zp, size: zsize, mtime: 0, offset: off, chunk: chunk)
        var out: [ZstSegments.Segment] = []
        while let s = try! r.next() { out.append(s) }
        return out
    }
    let all = segs(0, 64 * 1024)
    check("分段：好几段、每段接着上一段的 end", all.count > 10 && zip(all, all.dropFirst()).allSatisfy { $0.end == $1.offset })
    check("分段：每段切在换行、不超过一段（一行比一段长除外）", all.dropLast().allSatisfy { $0.data.last == 0x0a && $0.data.count <= 64 * 1024 })
    check("分段：拼起来就是原文的整行部分，最后一段 eof、没换行的半行不要",
          all.reduce(Data()) { $0 + $1.data } == Data(bigText.utf8) && all.last!.eof && !all.dropLast().contains { $0.eof } && all.last!.end == bigText.utf8.count)
    let mid = all[4].end
    let rest = segs(mid, 1 << 20)
    check("从水位接着读", rest.first?.offset == mid && rest.reduce(Data()) { $0 + $1.data } == Data(bigText.utf8).suffix(from: mid))
    let gone = segs(bigText.utf8.count + 999, 4096)
    check("归档被重写、比水位短：reset 从头读", gone.count == 1 && gone[0].reset && gone[0].end == 0)

    // ---------- 一轮：大 .jsonl 和 .zst 都一段接一段推，最后一段带 eof ----------
    final class BigCore: @unchecked Sendable {
        var pushes: [[String: Any]] = []
        var at: [String: Int] = [:], finished: Set<String> = []
        let root: String
        init(root: String) { self.root = root }
        func call(_ m: String, _ p: [String: Any]) async throws -> [String: Any] {
            switch m {
            case "agents.ingest.plan":
                return ["on": true, "advice": ["wait_ms": 0],
                        "limits": ["chunk_bytes": 64 * 1024, "push_bytes": 200 * 1024, "push_files": 3, "diff_page": 50, "sql_limit": 2, "whole_bytes": 1 << 20],
                        "sources": [["id": "codex", "fmt": "jsonl", "roots": [root], "match": ["exts": [".jsonl", ".jsonl.zst"], "prefix": "rollout-"]]]]
            case "agents.ingest.diff":
                return ["want": (p["files"] as? [[String: Any]] ?? []).compactMap { f -> [String: Any]? in
                    let path = f["path"] as! String
                    return finished.contains(path) ? nil : ["source": "codex", "path": path, "offset": at[path] ?? 0] }]
            default:
                let files = p["files"] as? [[String: Any]] ?? []
                pushes += files
                for f in files {
                    let path = f["path"] as! String
                    at[path] = f["end"] as? Int
                    if (f["eof"] as? Bool ?? false) || (!path.hasSuffix(".zst") && (f["end"] as? Int ?? 0) >= (f["size"] as? Int ?? 0) - "{\"partial\":".utf8.count) { finished.insert(path) }  // 末尾那行没写完
                }
                return ["added": 0, "files": files.map { ["path": $0["path"]!, "offset": $0["end"]!, "done": $0["eof"] as? Bool ?? false] }, "advice": ["wait_ms": 0]]
            }
        }
    }
    let croot = tmp.appendingPathComponent("codex").path
    write(croot + "/sessions/rollout-plain.jsonl", bigText + "{\"partial\":")
    let bc = BigCore(root: croot)
    let br = AgentReader()
    var brRounds = 0  // 每个来源一轮只传几批（AgentReader.turn）：两份大文件分几轮读完，每份内部一段接一段
    while brRounds < 20 { brRounds += 1; if !(run { try await br.round(deviceID: "mac1", home: tmp.path, env: [:], call: bc.call) }).more { break } }
    check("份额用完换下一轮接着读", brRounds > 1 && brRounds < 20)
    for name in ["rollout-plain.jsonl", "rollout-big.jsonl.zst"] {
        let mine = bc.pushes.filter { ($0["path"] as! String).hasSuffix(name) }
        check("一轮里 \(name) 一段接一段推完", mine.count > 10 && zip(mine, mine.dropFirst()).allSatisfy { $0["end"] as? Int == $1["offset"] as? Int }
              && mine.map { inflate($0["z"] as! String) }.joined() == bigText)
    }
    let zs = bc.pushes.filter { ($0["path"] as! String).hasSuffix(".zst") }
    check(".zst 只有最后一段带 eof", zs.last?["eof"] as? Bool == true && zs.dropLast().allSatisfy { $0["eof"] as? Bool == false })

    // 读到一半 Core 说让路：下一轮从 Core 记的水位接着（同一个 AgentReader 接着解压），拼起来还是整份
    final class YieldCore: @unchecked Sendable {
        var got: [[String: Any]] = [], mark: [String: Int] = [:], eof = false, n = 0
        let root: String
        init(root: String) { self.root = root }
        func call(_ m: String, _ p: [String: Any]) async throws -> [String: Any] {
            switch m {
            case "agents.ingest.plan":
                return ["on": true, "advice": ["wait_ms": 0],
                        "limits": ["chunk_bytes": 64 * 1024, "push_bytes": 1 << 20, "push_files": 1, "diff_page": 50, "sql_limit": 2, "whole_bytes": 1 << 20],
                        "sources": [["id": "codex", "fmt": "jsonl", "roots": [root], "match": ["exts": [".jsonl.zst"], "prefix": "rollout-"]]]]
            case "agents.ingest.diff":
                return ["want": eof ? [] : (p["files"] as? [[String: Any]] ?? []).map { ["source": "codex", "path": $0["path"]!, "offset": mark[$0["path"] as! String] ?? 0] }]
            default:
                for f in p["files"] as? [[String: Any]] ?? [] { got.append(f); mark[f["path"] as! String] = f["end"] as? Int; eof = eof || f["eof"] as? Bool == true }
                n += 1
                return ["added": 0, "files": [] as [Any], "advice": ["wait_ms": 0, "yield": n % 3 == 0]]
            }
        }
    }
    let yc = YieldCore(root: croot), yr = AgentReader()
    var rounds = 0
    while !yc.eof && rounds < 100 { rounds += 1; _ = run { try await yr.round(deviceID: "mac1", home: tmp.path, env: [:], call: yc.call) } }
    check("让路后下一轮接着读，拼起来是整份", rounds > 3 && zip(yc.got, yc.got.dropFirst()).allSatisfy { $0["end"] as? Int == $1["offset"] as? Int }
          && yc.got.map { inflate($0["z"] as! String) }.joined() == bigText)
} else {
    print("skip 没有 zstd 命令：大样本解压和分段读没测（内置样本已测）")
}

print(fails == 0 ? "全部通过" : "\(fails) 项失败")
exit(fails == 0 ? 0 : 1)
