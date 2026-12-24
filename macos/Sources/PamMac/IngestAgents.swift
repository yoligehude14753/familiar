// 读这台 Mac 上其他 AI 工具（Claude Code / Codex / Cursor …）的会话，传给 Core 解析（proto/CONTRACT.md「其他 agent 会话摄取」、docs/design/agent-ingest-client.md）。
// 本机只做：按 Core 下发的发现表找文件 → 按 Core 给的偏移读新增的整行 → 按 Core 给的规则裁剪 → raw deflate 后上传；
//   SQLite 来源（Cursor IDE 聊天库、OpenCode、Devin）复制快照后只读执行 Core 给的 SELECT，把结果行原样传回。解析、分段、去重、水位都在 Core。
// 和 Windows 壳 windows/src/agent-ingest.ts 是同一套步骤（那边的遍历 / 最新文件 / 区间读取搬自 Orca，MIT），这里按 Swift 重写。
// 节奏：从新到旧；每批之间歇 Core 给的 wait_ms；Core 说 yield、或本机有进行中的回合（IngestFlags.busy）就结束这一轮，过一会儿接着读。
// 触发：连上 Core 20 s 后跑一轮；之后会话目录有变化（FSEvents）至少隔 60 s 再跑，没有变化每 5 分钟跑；没读完的 1 分钟后接着读。
// Core 就在这台 Mac 上（本机核自己读盘）时 plan 回 on:false / core_reads_local，这里不读。
import Foundation

struct AgentMatch {
    let exts: [String], seg: String, names: Set<String>, prefix: String, skipDirs: Set<String>

    init(_ d: [String: Any]) {
        exts = d["exts"] as? [String] ?? []
        seg = d["seg"] as? String ?? ""
        names = Set(d["names"] as? [String] ?? [])
        prefix = d["prefix"] as? String ?? ""
        skipDirs = Set(d["skip_dirs"] as? [String] ?? [])
    }

    /// 同 Core sources.Source.accepts（skip_dirs 遍历时已整棵跳过）
    func accepts(_ path: String) -> Bool {
        guard exts.contains(where: { path.hasSuffix($0) }) else { return false }
        let base = (path as NSString).lastPathComponent
        return (seg.isEmpty || path.contains("/\(seg)/")) && (names.isEmpty || names.contains(base)) && base.hasPrefix(prefix)
    }
}

/// 上传前的裁剪：同 Core parse.trim_line（keep 几组「字段路径 → 允许的值」满足一组就留；去掉 drop 字段；
/// 工具结果块——某个对象的 type 或 role 在 cap_in 里——里的字符串截到 cap 字，说的话、工具参数不截）
struct AgentRules {
    let keep: [[String: [String]]], drop: Set<String>, capIn: Set<String>, cap: Int

    init(_ d: [String: Any]) {
        keep = (d["keep"] as? [[String: Any]] ?? []).map { $0.compactMapValues { $0 as? [String] } }
        drop = Set(d["drop"] as? [String] ?? [])
        capIn = Set(d["cap_in"] as? [String] ?? [])
        cap = d["cap"] as? Int ?? 4000
    }

    private static func at(_ o: Any, _ path: String) -> Any? {
        var cur: Any? = o
        for k in path.split(separator: ".") { cur = (cur as? [String: Any])?[String(k)] }
        return cur
    }

    private func capped(_ o: Any, inside: Bool) -> Any {
        if let s = o as? String { return !inside || s.unicodeScalars.count <= cap ? s : String(String.UnicodeScalarView(s.unicodeScalars.prefix(cap))) }
        if let a = o as? [Any] { return a.map { capped($0, inside: inside) } }
        if let d = o as? [String: Any] {
            let ins = inside || (d["type"] as? String).map(capIn.contains) == true || (d["role"] as? String).map(capIn.contains) == true
            return d.mapValues { capped($0, inside: ins) }
        }
        return o
    }

    func trim(_ obj: Any) -> Any? {
        guard let d = obj as? [String: Any] else { return nil }
        if !keep.isEmpty, !keep.contains(where: { g in g.allSatisfy { k, vs in (Self.at(d, k) as? String).map(vs.contains) ?? false } }) { return nil }
        return capped(d.filter { !drop.contains($0.key) }, inside: false)
    }

    /// 一段整行 → 裁剪后的整行（坏行、不要的行去掉）
    func trimLines(_ data: Data) -> Data {
        var out = Data()
        for line in data.split(separator: 0x0a, omittingEmptySubsequences: true) {
            guard let obj = try? JSONSerialization.jsonObject(with: Data(line), options: [.fragmentsAllowed]), let t = trim(obj),
                  let enc = try? JSONSerialization.data(withJSONObject: t, options: [.withoutEscapingSlashes]) else { continue }
            out.append(enc); out.append(0x0a)
        }
        return out
    }
}

typealias FileStat = (path: String, size: Int, mtime: Double)

enum AgentFiles {
    /// 根目录下这条来源的会话文件，从新到旧（同 Windows discover）
    static func discover(roots: [String], match: AgentMatch) -> [FileStat] {
        var out: [(String, Int, Double)] = []
        let fm = FileManager.default
        for root in roots {
            guard let e = fm.enumerator(at: URL(fileURLWithPath: root), includingPropertiesForKeys: [.isRegularFileKey, .isDirectoryKey, .fileSizeKey, .contentModificationDateKey],
                                        options: [], errorHandler: { _, _ in true }) else { continue }
            for case let u as URL in e {
                let v = try? u.resourceValues(forKeys: [.isRegularFileKey, .isDirectoryKey, .fileSizeKey, .contentModificationDateKey])
                if v?.isDirectory == true {
                    if match.skipDirs.contains(u.lastPathComponent) { e.skipDescendants() }
                    continue
                }
                guard v?.isRegularFile == true, match.accepts(u.path) else { continue }
                out.append((u.path, v?.fileSize ?? 0, v?.contentModificationDate?.timeIntervalSince1970 ?? 0))
            }
        }
        return out.sorted { $0.2 > $1.2 }
    }

    static let maxLine = 64 * 1024 * 1024

    /// 从 offset 读到这一块里最后一个换行（含）。reset = 文件比 offset 短了（截短 / 重写），从 0 读；
    /// 一整块里都没有换行（单行超过一块）就继续往后找，超过 maxLine 的行整行跳过
    static func readRange(_ path: String, offset: Int, chunk: Int) throws -> (data: Data, end: Int, size: Int, mtime: Double, reset: Bool) {
        let attrs = try FileManager.default.attributesOfItem(atPath: path)
        let size = (attrs[.size] as? NSNumber)?.intValue ?? 0
        let mtime = (attrs[.modificationDate] as? Date)?.timeIntervalSince1970 ?? 0
        if offset > size { return (Data(), 0, size, mtime, true) }
        let h = try FileHandle(forReadingFrom: URL(fileURLWithPath: path))
        defer { try? h.close() }
        var want = min(chunk, size - offset)
        while true {
            try h.seek(toOffset: UInt64(offset))
            let got = want > 0 ? (try h.read(upToCount: want) ?? Data()) : Data()
            if let nl = got.lastIndex(of: 0x0a) {
                let n = got.distance(from: got.startIndex, to: nl) + 1
                return (got.prefix(n), offset + n, size, mtime, false)
            }
            if offset + got.count >= size { return (Data(), offset, size, mtime, false) }  // 最后一行还没写完
            if want >= maxLine { return (Data(), try skipLine(h, from: offset + want, size: size), size, mtime, false) }
            want = min(want * 4, maxLine, size - offset)
        }
    }

    private static func skipLine(_ h: FileHandle, from: Int, size: Int) throws -> Int {
        var pos = from
        try h.seek(toOffset: UInt64(pos))
        while pos < size, let got = try h.read(upToCount: 1 << 20), !got.isEmpty {
            if let i = got.firstIndex(of: 0x0a) { return pos + got.distance(from: got.startIndex, to: i) + 1 }
            pos += got.count
        }
        return from
    }

    /// raw DEFLATE（NSData .zlib 就是不带 zlib 头的 raw deflate），base64
    static func deflate(_ d: Data) -> String {
        ((try? (d as NSData).compressed(using: .zlib) as Data) ?? Data()).base64EncodedString()
    }
}

/// 一份 .jsonl.zst 归档边解压边读（同 Windows zstSegments）：偏移按解压后的字节算；一段最多 chunk 字节、切在最后一个换行，
/// 一行比一段长就带上这一整行，超过 maxLine 的行跳过（报一段空的把水位挪过它）。只留当前这一段，读过的扔掉。
/// 解压到底时最后一段带 eof（没换行的半行不要）；解压后比 offset 还短（归档被重写）时回 reset，从 0 读；归档坏了就读到坏处为止、当作到底
final class ZstSegments {
    struct Segment { let data: Data, offset: Int, end: Int, eof: Bool, reset: Bool }

    let path: String, size: Int, mtime: Double, chunk: Int
    private let offset: Int, h: FileHandle, z = ZstdStream()
    private var pos = 0, start: Int, held: [UInt8] = [], hasNl = false, skipping = false, finished = false
    private var queue: [Segment] = []

    init(path: String, size: Int, mtime: Double, offset: Int, chunk: Int) throws {
        self.path = path; self.size = size; self.mtime = mtime; self.offset = offset; self.chunk = max(chunk, 1); start = offset
        h = try FileHandle(forReadingFrom: URL(fileURLWithPath: path))
    }

    deinit { try? h.close() }

    /// 下一段从哪（解压后的字节）；nil = 最后一段已经给过了
    var cursor: Int? { queue.first?.offset ?? (finished ? nil : start) }

    func next() throws -> Segment? {
        while queue.isEmpty && !finished {
            let data = (try h.read(upToCount: 1 << 20)) ?? Data()
            do {
                try z.push([UInt8](data), final: data.isEmpty) { self.feed($0) }
            } catch {
                finish(); break
            }
            if data.isEmpty { finish() }
        }
        return queue.isEmpty ? nil : queue.removeFirst()
    }

    private func feed(_ out: [UInt8]) {
        let n = out.count
        if pos + n <= offset { pos += n; return }  // 已读过的
        var b = out[max(0, offset - pos)...]
        pos += n
        if skipping {
            guard let i = b.firstIndex(of: 0x0a) else { return }
            let from = start
            start = pos - n + i + 1; skipping = false; b = out[(i + 1)...]
            queue.append(Segment(data: Data(), offset: from, end: start, eof: false, reset: false))
        }
        guard !b.isEmpty else { return }
        held += b; hasNl = hasNl || b.contains(0x0a)
        while held.count >= chunk && hasNl {
            var cut = (held[..<chunk].lastIndex(of: 0x0a) ?? -1) + 1
            if cut == 0 { cut = (held.firstIndex(of: 0x0a) ?? -1) + 1 }
            queue.append(Segment(data: Data(held[..<cut]), offset: start, end: start + cut, eof: false, reset: false))
            start += cut; held.removeSubrange(..<cut); hasNl = held.contains(0x0a)
        }
        if held.count >= AgentFiles.maxLine && !hasNl { skipping = true; held = [] }  // 超长的一行：丢掉已攒的，找到它的换行再报
    }

    private func finish() {
        finished = true
        if pos < offset { queue.append(Segment(data: Data(), offset: 0, end: 0, eof: false, reset: true)); return }
        let cut = skipping ? 0 : (held.lastIndex(of: 0x0a) ?? -1) + 1
        queue.append(Segment(data: Data(held[..<cut]), offset: start, end: start + cut, eof: true, reset: false))
        held = []
    }
}

final class AgentReader: @unchecked Sendable {
    typealias Call = @Sendable (String, [String: Any]) async throws -> [String: Any]
    struct Round { var on = false, reason = "", added = 0, pushes = 0, more = false, yielded = false, roots: [String] = [], denied = false }

    static let idle: UInt64 = 300, retry: UInt64 = 60, minGap: UInt64 = 60, firstDelay: UInt64 = 20
    /// 一轮里每个来源最多传几批就换下一个：几个 AI 工具轮着读，不是 Claude 读完才轮到 Codex、Cursor（T-358）
    static let turn = 3

    var busy: () -> Bool = { false }
    var onPermission: () -> Void = {}
    private let lock = NSLock()
    private var task: Task<Void, Never>?
    private var watcher: FSEventsWatcher?
    private var watched: [String] = []
    private var kicked = false
    /// 这次连接里 Core 已经不要了的文件（路径 → 大小、修改时间）：没变的下一轮不再报给 diff；每小时全量报一次
    private var settled: [String: (Int, Double)] = [:]
    private var settledAt = Date.distantPast
    /// SQLite 库上次看到的（库、-wal 的大小和修改时间）以及 Core 说还有没有下一批：没变又读完了就不再复制快照
    private var dbSeen: [String: (String, Bool)] = [:]
    /// 跨来源公平轮转：下一轮从哪个来源接着推（上轮让路/用完份额后游标停在下一个来源，后序来源不会被饿死）
    private var nextSource: String?
    private var cursorDevice: String?
    /// 同一来源里按「增量明文 / 历史压缩归档」交替：记住下一轮先推哪一类，避免活跃 .jsonl 一直占满份额把 .zst backlog 饿死
    private var preferArchive: [String: Bool] = [:]

    func start(deviceID: String, call: @escaping Call) {
        stop()
        lock.lock(); settled = [:]; dbSeen = [:]; zstKeep = nil; nextSource = nil; cursorDevice = nil; preferArchive = [:]; lock.unlock()
        task = Task.detached(priority: .background) { [weak self] in
            try? await Task.sleep(nanoseconds: Self.firstDelay * 1_000_000_000)  // 连上先让页面、审批和别的源跑
            while !Task.isCancelled {
                guard let self else { return }
                var wait = Self.idle
                do {
                    let r = try await self.round(deviceID: deviceID, home: NSHomeDirectory(), env: ProcessInfo.processInfo.environment, call: call)
                    if r.reason == "core_reads_local" { return }
                    if !r.on { wait = 6 * Self.idle }  // 模块关着：过一阵再问
                    if r.more { wait = Self.retry }
                    if r.denied { self.onPermission() }
                    self.watch(r.roots)
                } catch {
                    wait = Self.retry
                }
                var slept: UInt64 = 0
                while slept < wait, !Task.isCancelled {
                    try? await Task.sleep(nanoseconds: 5_000_000_000)
                    slept += 5
                    if slept >= Self.minGap, self.takeKick() { break }
                }
            }
        }
    }

    func stop() {
        task?.cancel(); task = nil
        lock.lock(); let w = watcher; watcher = nil; watched = []; lock.unlock()
        w?.stop()
    }

    private func takeKick() -> Bool { lock.lock(); defer { lock.unlock() }; let k = kicked; kicked = false; return k }

    private func watch(_ roots: [String]) {
        let dirs = roots.filter { var d: ObjCBool = false; return FileManager.default.fileExists(atPath: $0, isDirectory: &d) && d.boolValue }.sorted()
        lock.lock()
        guard dirs != watched else { lock.unlock(); return }
        watched = dirs
        let old = watcher
        let w = dirs.isEmpty ? nil : FSEventsWatcher { [weak self] _ in
            guard let self else { return }
            self.lock.lock(); self.kicked = true; self.lock.unlock()
        }
        watcher = w
        lock.unlock()
        old?.stop()
        w?.start(paths: dirs, since: nil)
    }

    // MARK: 一轮

    /// 这条来源要扫的根目录。DSH 的 `DSH_HOME` 一旦指向临时目录，Core 下发的 roots 只有临时目录；
    /// 这里再补上家目录下默认的 `~/.dsh/sessions`（以及显式的 `DSH_HOME/sessions`），去重后一起扫，避免漏掉用户真实会话。
    static func sourceRoots(id: String, agent: String?, roots: [String], home: String, env: [String: String]) -> [String] {
        guard id == "dsh" || agent == "dsh" else { return roots }
        var out = roots
        if !home.isEmpty {
            out.append(URL(fileURLWithPath: home).appendingPathComponent(".dsh").appendingPathComponent("sessions").path)
        }
        if let h = env["DSH_HOME"], !h.isEmpty {
            out.append(URL(fileURLWithPath: h).appendingPathComponent("sessions").path)
        }
        var seen = Set<String>()
        var dedup: [String] = []
        for p in out {
            var key = p
            while key.count > 1 && key.hasSuffix("/") { key.removeLast() }
            if seen.insert(key).inserted { dedup.append(p) }
        }
        return dedup
    }

    func round(deviceID: String, home: String, env: [String: String], call: Call) async throws -> Round {
        var r = Round()
        var plan = try await call("agents.ingest.plan", ["device_id": deviceID, "platform": "macos", "home": home])
        let want = (plan["env_keys"] as? [String] ?? []).reduce(into: [String: String]()) { m, k in if let v = env[k], !v.isEmpty { m[k] = v } }
        if !want.isEmpty { plan = try await call("agents.ingest.plan", ["device_id": deviceID, "platform": "macos", "home": home, "env": want]) }
        r.on = plan["on"] as? Bool ?? false
        r.reason = plan["reason"] as? String ?? ""
        guard r.on else { return r }
        let L = plan["limits"] as? [String: Any] ?? [:]
        let chunk = L["chunk_bytes"] as? Int ?? 4 << 20, pushBytes = L["push_bytes"] as? Int ?? 2 << 20
        let pushFiles = L["push_files"] as? Int ?? 40, page = L["diff_page"] as? Int ?? 500, whole = L["whole_bytes"] as? Int ?? 8 << 20
        var advice = plan["advice"] as? [String: Any] ?? [:]
        /// 两批之间：歇 Core 给的 wait_ms；回 true = 该让路了（Core 说 yield / 本机有进行中的回合 / 被取消）
        func pace(_ a: Any?) async -> Bool {
            if let a = a as? [String: Any] { advice = a }
            if advice["yield"] as? Bool == true || busy() { return true }
            let ms = min(advice["wait_ms"] as? Int ?? 0, 120_000)
            if ms > 0 { try? await Task.sleep(nanoseconds: UInt64(ms) * 1_000_000) }
            return Task.isCancelled
        }
        lock.withLock {
            if Date().timeIntervalSince(settledAt) > 3600 { settled = [:]; settledAt = Date() }
            if cursorDevice != deviceID { nextSource = nil; preferArchive = [:]; cursorDevice = deviceID }
        }

        let sources = plan["sources"] as? [[String: Any]] ?? []
        let startIdx: Int = lock.withLock {
            guard let cur = nextSource, let i = sources.firstIndex(where: { $0["id"] as? String == cur }) else { return 0 }
            return i
        }
        for step in 0..<sources.count {
            let idx = (startIdx + step) % sources.count
            let src = sources[idx]
            guard let id = src["id"] as? String, !Task.isCancelled else { continue }
            // 不管这次是正常读完、用完份额还是中途让路，游标都落到下一个来源：让路时暂停本轮，
            // 下一轮从下一个来源接着推，排在后面的 dsh / workbuddy 不会被前面的来源反复饿死
            let nextID = sources[(idx + 1) % sources.count]["id"] as? String
            defer { lock.withLock { nextSource = nextID ?? id } }
            let roots = Self.sourceRoots(id: id, agent: src["agent"] as? String, roots: src["roots"] as? [String] ?? [],
                                         home: home, env: env)
            if src["fmt"] as? String == "sqlite" {
                r.roots += roots.map { ($0 as NSString).deletingLastPathComponent }
                let dbs = (src["sqlite"] as? [String: [String: Any]] ?? [:]).sorted { $0.key < $1.key }
                var turns = 0, pending = false
                for (i, kv) in dbs.enumerated() {
                    if turns >= Self.turn { pending = true; break }
                    if try await readDB(id: id, root: kv.key, first: kv.value, deviceID: deviceID, call: call, pace: pace, turns: &turns, r: &r) { r.yielded = true; r.more = true; return r }
                    if turns >= Self.turn {
                        if i + 1 < dbs.count { pending = true }
                        break
                    }
                }
                if pending { r.more = true }
                continue
            }
            r.roots += roots
            var turns = 0
            let match = AgentMatch(src["match"] as? [String: Any] ?? [:])
            let rules = (src["lines"] as? [String: Any]).map(AgentRules.init)
            let files = AgentFiles.discover(roots: roots, match: match)
            guard !files.isEmpty else { continue }
            _ = try await call("agents.ingest.diff", ["device_id": deviceID, "files": [] as [Any],
                                                      "totals": [id: ["files": files.count, "oldest": files.last!.mtime]]])
            let changed = lock.withLock { files.filter { f in settled[f.path].map { $0.0 != f.size || $0.1 != f.mtime } ?? true } }
            // 同一来源里增量明文和历史压缩归档交替优先：两类都有待读文件时，每读一轮就换另一类先推
            let pref = lock.withLock { preferArchive[id] ?? false }
            let archives = changed.filter { Self.isZstdPath($0.path) }
            let plain = changed.filter { !Self.isZstdPath($0.path) }
            if !archives.isEmpty && !plain.isEmpty { lock.withLock { preferArchive[id] = !pref } }
            let ordered = pref ? archives + plain : plain + archives
            var i = 0
            pages: while i < ordered.count {
                let pageFiles = Array(ordered[i..<min(i + page, ordered.count)])
                i += page
                let byPath = Dictionary(pageFiles.map { ($0.path, $0) }, uniquingKeysWith: { a, _ in a })
                let d = try await call("agents.ingest.diff", ["device_id": deviceID, "files": pageFiles.map {
                    ["source": id, "path": $0.path, "size": $0.size, "mtime": $0.mtime] as [String: Any] }])
                let wants = d["want"] as? [[String: Any]] ?? []
                // 只有 Core 明确说这一版已按现行策略消费到尾（done）的才记完成：不在 want 里（停源、缺项、异常）都不算，
                // 否则来源关着时静默省略这一份，重开后它再也不会重报
                let done = Set((d["done"] as? [[String: Any]] ?? []).compactMap { $0["path"] as? String })
                lock.withLock { for f in pageFiles where done.contains(f.path) { settled[f.path] = (f.size, f.mtime) } }
                var batch: [[String: Any]] = [], bytes = 0
                func flush() async throws -> Bool {
                    guard !batch.isEmpty else { return false }
                    let p = try await call("agents.ingest.push", ["device_id": deviceID, "files": batch])
                    r.added += p["added"] as? Int ?? 0; r.pushes += 1
                    let done = (p["files"] as? [[String: Any]] ?? []).compactMap { it -> FileStat? in  // Core 说读到底的：下一轮没变就不再报
                        // deferred（停源 / 没受理）和 error 都不能记成完成
                        guard it["done"] as? Bool == true, it["error"] == nil, it["deferred"] == nil, let path = it["path"] as? String else { return nil }
                        return byPath[path]
                    }
                    lock.withLock { for f in done { settled[f.path] = (f.size, f.mtime) } }
                    batch = []; bytes = 0; turns += 1
                    if (p["files"] as? [[String: Any]] ?? []).contains(where: { $0["deferred"] != nil }) { return true }  // 这一轮不再推
                    return await pace(p["advice"])
                }
                var cut = false
                for w in wants {
                    if turns >= Self.turn { cut = true; break }  // 换来源只在两份文件之间：一份大文件这一轮照样读完
                    guard let path = w["path"] as? String, let f = byPath[path] else { continue }
                    let next = segments(id: id, file: f, want: w, chunk: chunk, whole: whole, rules: rules)
                    while true {  // 大文件一段接一段：每段一份，攒满一批就传；读到的都先进这一批再传，让路时不丢已读的段
                        let item: [String: Any]?
                        do {
                            item = try next()
                        } catch {
                            if case IngestError.permission = SQLiteReader.mapped(error) { r.denied = true }
                            break
                        }
                        guard let item else { break }
                        batch.append(item); bytes += (item["z"] as? String)?.utf8.count ?? 0
                        if batch.count >= pushFiles || bytes >= pushBytes, try await flush() { r.yielded = true; r.more = true; return r }
                    }
                }
                if try await flush() { r.yielded = true; r.more = true; return r }
                if cut || (turns >= Self.turn && i < ordered.count) { r.more = true; break pages }  // 这个来源这轮的份额用完：没传的下一轮 diff 还会要
            }
        }
        return r
    }

    /// 让路时没读完的那份 .zst：下一轮 Core 要的偏移正好是它读到的地方就接着解压，不用从头再解一遍
    private var zstKeep: ZstSegments?

    /// 这一份是不是 zstd 压缩的 jsonl 归档：`.zst` 与 `.zstd` 都算 —— 判据同 Core `core/src/pam/agent_ingest/sources.py`
    /// 的 exts 与 `windows/src/agent-ingest.ts`。DSH 的会话文件就是 `~/.dsh/sessions/**/session.v4.jsonl.zstd`，
    /// 只认 `.zst` 会把它当明文按偏移读，读出来全是压缩字节、一行都切不出来
    static func isZstdPath(_ path: String) -> Bool {
        let p = path.lowercased()
        return p.hasSuffix(".zst") || p.hasSuffix(".zstd")
    }

    /// Core 要的一份文件 → 一段段要传的内容（读一段交出去一段，不攒整份）：.json 整份；.jsonl 从偏移按段读到最后一个换行；.jsonl.zst 边解压边按段读
    private func segments(id: String, file f: FileStat, want w: [String: Any], chunk: Int, whole: Int, rules: AgentRules?) -> () throws -> [String: Any]? {
        let base: [String: Any] = ["source": id, "path": f.path]
        let z = { (d: Data) in AgentFiles.deflate(rules?.trimLines(d) ?? d) }
        if w["whole"] as? Bool == true {
            var sent = false
            return {
                guard !sent else { return nil }
                sent = true
                guard f.size <= whole else { throw IngestError.failed("too_large") }
                let data = try Data(contentsOf: URL(fileURLWithPath: f.path))
                let mtime = ((try? FileManager.default.attributesOfItem(atPath: f.path))?[.modificationDate] as? Date)?.timeIntervalSince1970 ?? 0
                return base.merging(["size": data.count, "mtime": mtime, "z": AgentFiles.deflate(data)]) { a, _ in a }
            }
        }
        var off = w["offset"] as? Int ?? 0
        if Self.isZstdPath(f.path) {
            var reader: ZstSegments?
            if let k = lock.withLock({ zstKeep }), k.path == f.path, k.size == f.size, k.mtime == f.mtime, k.chunk == chunk, k.cursor == off { reader = k }
            lock.withLock { zstKeep = nil }
            return { [weak self] in
                if reader == nil { reader = try ZstSegments(path: f.path, size: f.size, mtime: f.mtime, offset: off, chunk: chunk) }
                guard let rd = reader, let s = try rd.next() else { return nil }
                self?.lock.withLock { self?.zstKeep = s.eof || s.reset ? nil : rd }
                return base.merging(["size": f.size, "mtime": f.mtime, "offset": s.offset, "end": s.end, "eof": s.eof, "z": z(s.data)]) { a, _ in a }
            }
        }
        var over = false
        return {
            guard !over else { return nil }
            let g = try AgentFiles.readRange(f.path, offset: off, chunk: chunk)
            let meta = base.merging(["size": g.size, "mtime": g.mtime]) { a, _ in a }
            if g.reset { over = true; return meta.merging(["offset": 0, "end": 0, "z": AgentFiles.deflate(Data())]) { a, _ in a } }
            guard g.end > off else { over = true; return nil }  // 只剩没写完的一行
            defer { off = g.end; over = g.end >= g.size }
            return meta.merging(["offset": off, "end": g.end, "z": z(g.data)]) { a, _ in a }
        }
    }

    /// 一个 SQLite 库：没变且上次读完了就跳过；否则只读打开原库（不复制），按 Core 给的 SELECT 一批批读、传，直到 Core 说没有下一批。
    /// 和文件来源同样受 `turn` 限制：这个来源单轮跑满 `turn` 批即使 `more` 还有下一批也停下，让外层循环轮转到下一个来源。
    /// 对方拿着锁（IngestError.busy）：这一轮不读、不报错，下一轮再试。回 true = 让路，结束这一轮
    private func readDB(id: String, root: String, first: [String: Any], deviceID: String, call: Call,
                        pace: (Any?) async -> Bool, turns: inout Int, r: inout Round) async throws -> Bool {
        let fm = FileManager.default
        guard let a = try? fm.attributesOfItem(atPath: root) else { return false }
        let w = try? fm.attributesOfItem(atPath: root + "-wal")
        let sig = [a[.size], a[.modificationDate], w?[.size], w?[.modificationDate]].map { "\($0 ?? "")" }.joined(separator: "|")
        let seen = lock.withLock { dbSeen[root] }
        if let seen, seen.0 == sig, !seen.1 { return false }
        let size = (a[.size] as? NSNumber)?.intValue ?? 0
        let mtime = (a[.modificationDate] as? Date)?.timeIntervalSince1970 ?? 0
        let db: SQLiteReader
        do {
            db = try SQLiteReader(opening: URL(fileURLWithPath: root))
        } catch {
            if case IngestError.permission = SQLiteReader.mapped(error) { r.denied = true }
            return false
        }
        var q: [String: Any]? = first, more = false, confirmed = false
        while let cur = q {
            var item: [String: Any] = ["source": id, "path": root, "size": size, "mtime": mtime]
            do {
                let rows = try db.rows(cur["sql"] as? String ?? "", (cur["params"] as? [Any] ?? []).map { $0 is NSNull ? nil : $0 })
                item["rows"] = rows.map { $0.map { v -> Any in (v as? Data).map { String(decoding: $0, as: UTF8.self) } ?? v } }
                item["cursor"] = cur["cursor"] ?? [String: Any]()
            } catch IngestError.busy {
                return false
            } catch {
                item["error"] = "\(error)".prefix(200).description
            }
            let p = try await call("agents.ingest.push", ["device_id": deviceID, "db": [item]])
            r.added += p["added"] as? Int ?? 0; r.pushes += 1; turns += 1
            let got = (p["db"] as? [[String: Any]])?.first
            more = got?["more"] as? Bool ?? false
            // 只有 Core 明确回了这一批（没被停、没报错）才算「读到哪」：缺项 / deferred / error 都不推进本地完成状态
            confirmed = got != nil && got?["deferred"] == nil && got?["error"] == nil
            q = (more && confirmed) ? got?["query"] as? [String: Any] : nil
            if await pace(p["advice"]) {
                lock.withLock { dbSeen[root] = (sig, true) }
                return true
            }
            if turns >= Self.turn {
                if q != nil { r.more = true }  // 还有下一批：让出本源，外层游标轮到下一个来源，下一轮接着读
                break
            }
        }
        lock.withLock { dbSeen[root] = (sig, !(confirmed && !more)) }  // 只有明确已提交且 more=false 才算读完
        return false
    }
}
