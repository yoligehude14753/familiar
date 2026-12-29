// 文件系统数据源（FAMILIAR C0/C1' 设计 §2.1 F 行）：只产出元数据观察和 raw_ref（file://路径），内容抽取交给 Core 侧解析器（C0-5）。
// 记什么（0.3.9 C1，规则在 IngestFileRules）：只记文档类文件；点目录、~/Library、依赖 / 构建 / 缓存目录、应用包不进也不记；
// 代码仓库（有 .git 的目录，.git 是目录或 worktree / submodule 的指针文件都算）只记仓库根一条 file.dir_meta{zone: repo}，不往里走；
// 一个目录里图片 / 音视频多于 IngestFileRules.mediaDirCap 个只记一条 file.dir_meta{zone: media}。硬拒绝（凭证目录、密码管理器、浏览器凭据库、
// 用户屏蔽的文件夹）照旧连元数据都不记。符号链接不跟。
// 回填分两段：先扫——从 ~ 按目录先序走一遍（一个目录先看它自己的文件，再按名字进子目录），每批最多看 visitCap 个目录项，
// 不设修改时间窗口，所有文档候选记在内存里，不上报；一个目录最多留最近改的 dirCap 个（超出另记一条
// file.dir_meta{zone: bulk} 说明总数）。再发——候选按修改时间从新到旧排，每批 limit 条，全部发完（最近改的优先，
// 不是按字母序先到先得；规则 4 起不设总量上限）。游标 = 已发的最后一条的（修改时间, 路径）；App 重启后重扫一遍、从游标之后接着发。
// 增量：FSEvents（FSEventsWatcher）事件进队列，仓库里的改动折成仓库根一条（每个仓库每天最多一条），其余同样过规则；
// 删除按目录折叠（整个目录没了记最上面一层一条，一批删多了记目录一条），每天最多 forwardCap 条。
// 游标 = 已推的最大事件 id，重启时从这个 id 重放系统日志里的事件。
// 对账（每周）：再走一遍，只发上次对账以来改过的（补 FSEvents 漏掉的）。只依赖 Foundation + CoreServices。
import CoreServices
import Foundation

final class FilesSource: SyncSource {
    let name = "files"
    let forwardInterval: TimeInterval = 60
    let reconcileInterval: TimeInterval = 7 * Ingest.day
    let root: String
    let home: String
    var blocked: () -> [String] = { [] }
    var currentEventID: () -> UInt64 = { UInt64(FSEventsGetCurrentEventId()) }
    /// 一批最多看多少个目录项（跳过的也算）：实测这台 Mac 冷盘每秒只走得动约 5 千项，一批约 1 秒，批间再停 IngestRunner.batchPause
    var visitCap = 5_000
    /// 一个目录最多记几个文件（按最近修改取）：渲染帧、数据集、几千张截图这类不逐个记
    var dirCap = 200
    /// 整次回填（和每次对账）最多记多少条：按修改时间从新到旧取。全量（规则 4）：不设上限
    var backfillCap = Int.max

    /// 游标里记的规则版本：和它不一样的游标是旧规则走出来的，回填从头按新规则走（Core 按 dedup_key 去重，重走不会重复入库）
    static let rules = "4"  // 4：回填改成全量（不设 90 天窗口和总量上限），旧规则回填过的按新规则重走、接着读到更早的
    /// 增量（FSEvents）每天最多报多少条（新增 / 改动 / 删除都算）：一次拷进、删掉一大批文件不至于一天灌几千行，超出的等每周对账补
    var forwardCap = 2_000
    /// 同一批增量里一个还在的目录下删了多于这么多个文件：只记一条目录级的删除
    var removedFold = 20

    private var pending: [String: UInt64] = [:]
    /// 回填扫描中的状态（只在内存）：扫到哪个目录、已找到的候选；plan = 扫完排好序、还没发的
    private var scanAfter: String?
    private var scanFound: [Cand] = []
    private var plan: [Cand]?
    private var repoCache: [String: Bool] = [:]
    private var repoCacheAt = Date.distantPast
    private let lock = NSLock()
    static let maxPending = 50_000

    init(home: String = NSHomeDirectory(), root: String? = nil) {
        self.home = (home as NSString).standardizingPath
        self.root = ((root ?? home) as NSString).standardizingPath
    }

    func available() -> Bool { FileManager.default.fileExists(atPath: root) }

    // MARK: FSEvents 队列

    /// FSEvents 回调进来的路径：过一遍规则，留下的按「要重新看的路径」排队——仓库里的改动排仓库根，文档包里的排文档包，
    /// 文档类文件排自己，目录排自己（看它的直接子文件）；其余（源代码、缓存、点目录、~/Library……）直接丢。isDir 不给就现查
    func enqueue(_ path: String, id: UInt64, isDir: Bool? = nil) {
        let p = (path as NSString).standardizingPath
        guard let key = queueKey(p, isDir: isDir) else { return }
        lock.lock(); defer { lock.unlock() }
        if pending.count >= Self.maxPending, pending[key] == nil { return }
        pending[key] = max(pending[key] ?? 0, id)
    }

    func queueKey(_ p: String, isDir: Bool?) -> String? {
        guard p != root, p.hasPrefix(root + "/") else { return nil }
        let rel = p.dropFirst(root.count).split(separator: "/")
        let atHome = root == home
        // 先看整条路径有没有不进的目录（仓库里的 .git、build 也在这一步丢掉，不算仓库有改动），再找文档包 / 仓库根
        for (i, c) in rel.dropLast().enumerated() where IngestFileRules.skipDir(String(c), atHome: atHome && i == 0) { return nil }
        var dir = root
        for c in rel.dropLast() {
            let n = String(c)
            dir += "/" + n
            if IngestFileRules.docExts.contains(IngestFileRules.ext(n)) { return denied(dir) ? nil : dir }  // 文档包里面的改动 = 这个文档改了
            if isRepo(dir) { return denied(dir) ? nil : dir }
        }
        guard let last = rel.last.map(String.init), !IngestFileRules.hidden(last), !denied(p) else { return nil }
        if IngestFileRules.docName(last) { return p }
        guard isDir ?? (Self.lstatInfo(p)?.isDir ?? false), !IngestFileRules.skipDir(last, atHome: atHome && rel.count == 1) else { return nil }
        return p
    }

    private func denied(_ p: String) -> Bool { IngestDeny.denied(p, home: home, blocked: blocked()) }

    /// 目录里有 .git（目录或 worktree 的指针文件）就是仓库根。结果缓存 10 分钟（构建时同一批目录会来成千上万个事件）
    func isRepo(_ dir: String) -> Bool {
        lock.lock()
        if Date().timeIntervalSince(repoCacheAt) > 600 || repoCache.count > 20_000 { repoCache = [:]; repoCacheAt = Date() }
        let hit = repoCache[dir]
        lock.unlock()
        if let hit { return hit }
        let v = Self.lstatInfo(dir + "/.git") != nil
        lock.lock(); repoCache[dir] = v; lock.unlock()
        return v
    }

    var pendingCount: Int { lock.lock(); defer { lock.unlock() }; return pending.count }

    /// 整源删除后重新回填：回填会重走全部，排着的增量不用再推
    func resetQueue() { lock.lock(); pending = [:]; plan = nil; scanAfter = nil; scanFound = []; lock.unlock() }

    func committed(_ cursor: [String: String]) {
        guard let id = UInt64(cursor["event_id"] ?? "") else { return }
        lock.lock(); pending = pending.filter { $0.value > id }; lock.unlock()
    }

    // MARK: 观察

    func display(_ p: String) -> String { p == home ? "~" : p.hasPrefix(home + "/") ? "~" + p.dropFirst(home.count) : p }

    func fileObs(_ p: String, size: Int64, mtime: Double) -> Observation {
        let name = (p as NSString).lastPathComponent
        let secret = IngestDeny.secretLike(name)
        let deep = !secret && IngestDeny.textClass(name)
        var meta: [String: Any] = ["path": p, "name": name, "ext": (name as NSString).pathExtension.lowercased(),
                                   "size": size, "mtime": Int(mtime * 1000), "deep": deep]
        if secret { meta["secret_like"] = true }
        return Observation(kind: "file.meta", observedAt: Date(timeIntervalSince1970: mtime), text: display(p),
                           rawRef: "file://" + p, meta: meta, hashKey: "file|\(p)|\(size)|\(Int(mtime))")
    }

    /// 目录级的一条：zone = repo（代码仓库根，at = 最近有改动的时间）、bulk（文件太多只逐个记了最近的 dirCap 个，children = 符合条件的总数）
    /// 或 media（图片 / 音视频太多，一个都没逐个记，children = 个数）。
    /// 去重键按天：同一个仓库 / 目录一天最多一条
    func dirObs(_ p: String, zone: String, at: Double, children: Int) -> Observation {
        Observation(kind: "file.dir_meta", observedAt: Date(timeIntervalSince1970: at), text: display(p), rawRef: "file://" + p,
                    meta: ["path": p, "zone": zone, "children": children, "mtime": Int(at * 1000), "deep": false],
                    hashKey: "dir|\(p)|\(zone)|\(Int(at / Ingest.day))")
    }

    /// 目录级的删除：zone = dir（整个目录不在了）或 bulk（目录还在，一批删了 children 个）。同一目录一天最多一条
    func removedObs(_ d: String, zone: String, children: Int, day: Int, now: Date) -> Observation {
        Observation(kind: "file.removed", observedAt: now, text: display(d), rawRef: "file://" + d,
                    meta: ["path": d, "zone": zone, "children": children], hashKey: "removed|\(d)|\(zone)|\(day)")
    }

    /// p 已经不在了：往上找到最上面一层也不在了的目录（到 root 为止）；上一层还在就是 p 自己
    func goneTop(_ p: String) -> String {
        var top = p
        while true {
            let up = (top as NSString).deletingLastPathComponent
            guard up.hasPrefix(root + "/"), Self.lstatInfo(up) == nil else { return top }
            top = up
        }
    }

    /// 仓库最近有动静的时间：仓库根、.git、.git/index（暂存 / 提交都会改）三个里最新的
    func repoActivity(_ p: String) -> Double {
        [p, p + "/.git", p + "/.git/index"].compactMap { Self.lstatInfo($0)?.mtime }.max() ?? 0
    }

    /// 遍历找到的一条候选：文件（含文档包），或目录级的一条（zone 不为空）
    struct Cand { var path: String; var size: Int64; var mtime: Double; var zone: String? = nil; var children = 0 }

    func obs(_ c: Cand) -> Observation {
        c.zone.map { dirObs(c.path, zone: $0, at: c.mtime, children: c.children) } ?? fileObs(c.path, size: c.size, mtime: c.mtime)
    }

    struct Stat { var isDir: Bool; var isReg: Bool; var isLink: Bool; var size: Int64; var mtime: Double }

    static func lstatInfo(_ p: String) -> Stat? {
        var st = stat()
        guard lstat(p, &st) == 0 else { return nil }
        let fmt = st.st_mode & S_IFMT
        return Stat(isDir: fmt == S_IFDIR, isReg: fmt == S_IFREG, isLink: fmt == S_IFLNK, size: Int64(st.st_size),
                    mtime: Double(st.st_mtimespec.tv_sec) + Double(st.st_mtimespec.tv_nsec) / 1e9)
    }

    struct Entry { var name: String; var isDir: Bool; var isReg: Bool }

    /// 上次遍历有目录因为系统授权读不了（没开完全磁盘访问时的桌面 / 文稿 / 下载等）：运行时据此引导用户去开
    private(set) var permissionDenied = false
    /// 测试挂点：每次调用 list(_:) 列目录前触发（生产默认 nil，零开销）
    var onList: ((String) -> Void)?

    /// 目录项（按名字排序）。类型取 readdir 给的，不逐个 stat；符号链接、设备等既不是目录也不是普通文件，后面都不看
    func list(_ dir: String) -> [Entry]? {
        onList?(dir)
        guard let d = opendir(dir) else {
            if errno == EPERM || errno == EACCES { permissionDenied = true }
            return nil
        }
        defer { closedir(d) }
        var out: [Entry] = []
        while let e = readdir(d) {
            let name = withUnsafeBytes(of: &e.pointee.d_name) { String(cString: $0.bindMemory(to: CChar.self).baseAddress!) }
            if name == "." || name == ".." { continue }
            var isDir = Int32(e.pointee.d_type) == DT_DIR, isReg = Int32(e.pointee.d_type) == DT_REG
            if Int32(e.pointee.d_type) == DT_UNKNOWN, let st = Self.lstatInfo(dir + "/" + name) { isDir = st.isDir; isReg = st.isReg }
            out.append(Entry(name: name, isDir: isDir, isReg: isReg))
        }
        return out.sorted { $0.name < $1.name }
    }

    /// 一个目录自己的那一份：直接子项里的文档类文件（含文档包），minMtime 之后改过的。图片 / 音视频多于 mediaDirCap 个的整批折成一条 media；
    /// 剩下的多于 dirCap 个只留最近改的，另加一条 bulk
    func docs(in dir: String, _ kids: [Entry], minMtime: Double?, blocked: [String]) -> [Cand] {
        var found: [Cand] = []
        for k in kids where (k.isReg || k.isDir) && IngestFileRules.docName(k.name) {
            let p = dir + "/" + k.name
            guard let st = Self.lstatInfo(p), !st.isLink, minMtime.map({ st.mtime >= $0 }) ?? true,
                  !IngestFileRules.tinyKey(k.name, size: st.size, isDir: st.isDir), !IngestDeny.denied(p, home: home, blocked: blocked) else { continue }
            found.append(Cand(path: p, size: st.isDir ? 0 : st.size, mtime: st.mtime))
        }
        var out: [Cand] = []
        let media = found.filter { IngestFileRules.media(($0.path as NSString).lastPathComponent) }
        if media.count > IngestFileRules.mediaDirCap {
            out.append(Cand(path: dir, size: 0, mtime: media.map(\.mtime).max() ?? 0, zone: "media", children: media.count))
            let m = Set(media.map(\.path))
            found.removeAll { m.contains($0.path) }
        }
        guard found.count > dirCap else { return out + found }
        let bulk = Cand(path: dir, size: 0, mtime: found.map(\.mtime).max() ?? 0, zone: "bulk", children: found.count)
        let keep = Set(found.sorted { $0.mtime > $1.mtime }.prefix(dirCap).map(\.path))
        return out + [bulk] + found.filter { keep.contains($0.path) }
    }

    // MARK: 遍历

    static func comps(_ p: String) -> [Substring] { p.split(separator: "/") }

    /// a 在遍历顺序里是否不晚于 b（按路径段逐段比较；祖先排在子孙前面）
    static func notAfter(_ a: [Substring], _ b: [Substring]) -> Bool {
        for (x, y) in zip(a, b) where x != y { return x < y }
        return a.count <= b.count
    }

    static func isAncestor(_ a: [Substring], of b: [Substring]) -> Bool { a.count < b.count && Array(b.prefix(a.count)) == a }

    struct WalkState {
        var after: [Substring]?
        var limit: Int
        var minMtime: Double?
        var items: [Cand] = []
        var visited = 0
        var last: String?
        var stopped = false
    }

    /// 先序：这个目录自己的一份（仓库根一条，或它的文档类文件），然后按名字进子目录。s.after = 上次发完的最后一个目录，
    /// 它和它的祖先自己那份已经发过，只往下找还没走的
    func walk(_ dir: String, _ s: inout WalkState, blocked: [String]) {
        guard !s.stopped else { return }
        var done = false
        if let a = s.after {
            let dc = Self.comps(dir)
            if dc == a { s.after = nil; done = true } else if Self.isAncestor(dc, of: a) { done = true }
        }
        if !done, s.items.count >= s.limit || s.visited >= visitCap { s.stopped = true; return }
        guard let kids = list(dir) else { if !done { s.last = dir }; return }
        if dir != root, kids.contains(where: { $0.name == ".git" }) {
            if !done {
                s.visited += 1
                let at = repoActivity(dir)
                if s.minMtime.map({ at >= $0 }) ?? true { s.items.append(Cand(path: dir, size: 0, mtime: at, zone: "repo", children: kids.count)) }
                s.last = dir
            }
            return
        }
        if !done {
            s.visited += kids.count
            s.items += docs(in: dir, kids, minMtime: s.minMtime, blocked: blocked)
            s.last = dir
        }
        let atHome = dir == home
        for k in kids where k.isDir {
            if s.stopped { return }
            if IngestFileRules.skipDir(k.name, atHome: atHome) || IngestFileRules.docExts.contains(IngestFileRules.ext(k.name)) { continue }
            let p = dir == "/" ? "/" + k.name : dir + "/" + k.name
            if let a = s.after {
                let pc = Self.comps(p)
                if pc != a, !Self.isAncestor(pc, of: a) {
                    if Self.notAfter(pc, a) { continue }
                    s.after = nil
                }
            }
            if IngestDeny.denied(p, home: home, blocked: blocked) { continue }
            walk(p, &s, blocked: blocked)
        }
    }

    func next(_ mode: SyncMode, cursor: [String: String], limit: Int, now: Date) throws -> IngestBatch {
        var c = cursor
        let bl = blocked()
        switch mode {
        case .history:  // 回填本来就是全量，没有更早的可读
            return IngestBatch(items: [], cursor: c, more: false)
        case .backfill, .reconcile:
            if c["event_id"] == nil { c["event_id"] = String(currentEventID()) }
            if c["rules"] != Self.rules {
                c["rules"] = Self.rules
                for k in ["last", "r_last", "r_n", "bf_t", "bf_p", "bf_n"] { c[k] = nil }
                lock.lock(); plan = nil; scanAfter = nil; scanFound = []; lock.unlock()
            }
            if FileManager.default.isReadableFile(atPath: root) == false { throw IngestError.permission("full_disk_access") }
            if mode == .reconcile {
                // 对账：边走边发，游标 = 最后发完的目录；一次对账也不超过总量上限
                let sent = Int(c["r_n"] ?? "0") ?? 0
                var s = WalkState(after: c["r_last"].map(Self.comps), limit: max(1, min(limit, backfillCap - sent)),
                                  minMtime: (Ingest.epoch(c["reconciled_at"]) ?? 0) - Ingest.day)
                permissionDenied = false
                walk(root, &s, blocked: bl)
                let more = s.stopped && s.last != nil && sent + s.items.count < backfillCap
                c["r_last"] = more ? s.last : nil
                c["r_n"] = more ? String(sent + s.items.count) : nil
                return IngestBatch(items: s.items.map(obs), cursor: c, more: more)
            }
            lock.lock(); var todo = plan; let from = scanAfter; lock.unlock()
            if todo == nil {
                // 扫：这一批只找候选、不上报
                var s = WalkState(after: from.map(Self.comps), limit: .max, minMtime: 0)
                if from == nil { permissionDenied = false }
                walk(root, &s, blocked: bl)
                lock.lock(); scanFound += s.items; lock.unlock()
                if s.stopped, let l = s.last {
                    lock.lock(); scanAfter = l; lock.unlock()
                    return IngestBatch(items: [], cursor: c, more: true)
                }
                // 扫完：从新到旧排，去掉上次（重启前）已经发过的
                lock.lock(); var all = scanFound; scanFound = []; scanAfter = nil; lock.unlock()
                all.sort { $0.mtime != $1.mtime ? $0.mtime > $1.mtime : $0.path < $1.path }
                if let t = Ingest.epoch(c["bf_t"]) {
                    let p = c["bf_p"] ?? ""
                    all.removeAll { $0.mtime > t || ($0.mtime == t && $0.path <= p) }
                }
                todo = all
            }
            var rest = todo ?? []
            var sent = Int(c["bf_n"] ?? "0") ?? 0
            let batch = Array(rest.prefix(max(0, min(limit, backfillCap - sent))))
            rest.removeFirst(batch.count)
            sent += batch.count
            let more = !rest.isEmpty && sent < backfillCap  // 到总量上限：回填到此为止，之后靠增量和对账
            if more, let l = batch.last { c["bf_t"] = "\(l.mtime)"; c["bf_p"] = l.path; c["bf_n"] = String(sent) } else { c["bf_t"] = nil; c["bf_p"] = nil; c["bf_n"] = nil }
            lock.lock(); plan = more ? rest : nil; lock.unlock()
            return IngestBatch(items: batch.map(obs), cursor: c, more: more)
        case .forward:
            let day = Int(now.timeIntervalSince1970 / Ingest.day)
            var sent = c["fw_d"] == String(day) ? Int(c["fw_n"] ?? "0") ?? 0 : 0
            var maxID = UInt64(c["event_id"] ?? "0") ?? 0
            if sent >= forwardCap {
                // 当天已达增量上限：不再排序队列、不再调 opendir/readdir/lstat，直接把 event_id 推到队列最大 id 并返回 more=false；
                // IngestRunner 落盘后调 committed() 一次性清掉积压（超出的改动由每周对账补，见文件头说明）
                lock.lock()
                if let top = pending.values.max() { maxID = max(maxID, top) }
                lock.unlock()
                c["fw_d"] = String(day); c["fw_n"] = String(sent)
                c["event_id"] = String(maxID)
                return IngestBatch(items: [], cursor: c, more: false)
            }
            lock.lock()
            let batch = pending.sorted { $0.value < $1.value }.prefix(max(0, limit))
            lock.unlock()
            var items: [Observation] = []
            // 删除按目录折叠：整个目录没了（删掉的 worktree、CI 的检出——这时 .git 也没了，认不出是仓库）只记最上面那层一条；
            // 目录还在、一批删了多于 removedFold 个也只记一条。新增 / 改动的文档同一目录一批来了多于 mediaDirCap 个，按目录事件重看（走媒体 / 数量折叠）
            var gone: [String: Int] = [:], removed: [String: [String]] = [:], changed: [String: [Observation]] = [:]
            for (p, id) in batch {
                maxID = max(maxID, id)
                if IngestDeny.denied(p, home: home, blocked: bl) { continue }
                let name = (p as NSString).lastPathComponent
                let parent = (p as NSString).deletingLastPathComponent
                guard let st = Self.lstatInfo(p) else {
                    let top = goneTop(p)
                    if top != p || !IngestFileRules.docName(name) { gone[top, default: 0] += 1 } else { removed[parent, default: []].append(p) }
                    continue
                }
                if st.isLink { continue }
                if IngestFileRules.docName(name) {
                    if st.isReg || st.isDir, !IngestFileRules.tinyKey(name, size: st.size, isDir: st.isDir) {
                        changed[parent, default: []].append(fileObs(p, size: st.isDir ? 0 : st.size, mtime: st.mtime))
                    }
                } else if st.isDir, let kids = list(p) {
                    if kids.contains(where: { $0.name == ".git" }) {
                        items.append(dirObs(p, zone: "repo", at: now.timeIntervalSince1970, children: kids.count))
                    } else {
                        // 目录事件（新建、MustScanSubDirs）：只看直接子文件
                        items += docs(in: p, kids, minMtime: nil, blocked: bl).map(obs)
                    }
                }
            }
            for d in changed.keys.sorted() {
                let o = changed[d]!
                if o.count > IngestFileRules.mediaDirCap, let kids = list(d) { items += docs(in: d, kids, minMtime: nil, blocked: bl).map(obs) } else { items += o }
            }
            for d in gone.keys.sorted() { items.append(removedObs(d, zone: "dir", children: gone[d]!, day: day, now: now)) }
            for d in removed.keys.sorted() {
                let ps = removed[d]!
                if ps.count > removedFold {
                    items.append(removedObs(d, zone: "bulk", children: ps.count, day: day, now: now))
                } else {
                    items += ps.map { Observation(kind: "file.removed", observedAt: now, text: display($0), rawRef: "file://" + $0,
                                                  meta: ["path": $0], hashKey: "removed|\($0)|\(Int(now.timeIntervalSince1970))") }
                }
            }
            // 每天总量上限：删除排在最后，先被截掉
            items = Array(items.prefix(max(0, forwardCap - sent)))
            sent += items.count
            c["fw_d"] = String(day); c["fw_n"] = String(sent)
            c["event_id"] = String(maxID)
            lock.lock(); let left = pending.contains { $0.value > maxID }; lock.unlock()
            return IngestBatch(items: items, cursor: c, more: !batch.isEmpty && left && batch.count >= limit)
        }
    }
}

/// FSEvents 监听（文件级事件，5 s 合并）：sinceWhen 给上次已推的事件 id，重启后系统把中间的事件重放出来
final class FSEventsWatcher {
    private var stream: FSEventStreamRef?
    private let handler: ([(String, UInt64, Bool)]) -> Void
    private let queue = DispatchQueue(label: "pam.ingest.fsevents", qos: .utility)

    /// handler 收到 (路径, 事件 id, 是不是目录)
    init(handler: @escaping ([(String, UInt64, Bool)]) -> Void) { self.handler = handler }

    func start(paths: [String], since: UInt64?) {
        stop()
        var ctx = FSEventStreamContext(version: 0, info: Unmanaged.passUnretained(self).toOpaque(), retain: nil, release: nil, copyDescription: nil)
        let cb: FSEventStreamCallback = { _, info, n, paths, flags, ids in
            guard let info else { return }
            let me = Unmanaged<FSEventsWatcher>.fromOpaque(info).takeUnretainedValue()
            let arr = unsafeBitCast(paths, to: NSArray.self) as? [String] ?? []
            var out: [(String, UInt64, Bool)] = []
            for i in 0..<n where i < arr.count {
                if flags[i] & UInt32(kFSEventStreamEventFlagHistoryDone) != 0 { continue }
                let dir = flags[i] & UInt32(kFSEventStreamEventFlagItemIsDir | kFSEventStreamEventFlagMustScanSubDirs) != 0
                out.append((arr[i], ids[i], dir))
            }
            if !out.isEmpty { me.handler(out) }
        }
        let flags = UInt32(kFSEventStreamCreateFlagFileEvents | kFSEventStreamCreateFlagUseCFTypes | kFSEventStreamCreateFlagNoDefer)
        guard let s = FSEventStreamCreate(nil, cb, &ctx, paths as CFArray,
                                          since.map { FSEventStreamEventId($0) } ?? FSEventStreamEventId(kFSEventStreamEventIdSinceNow),
                                          5.0, flags) else { return }
        FSEventStreamSetDispatchQueue(s, queue)
        FSEventStreamStart(s)
        stream = s
    }

    func stop() {
        guard let s = stream else { return }
        FSEventStreamStop(s)
        FSEventStreamInvalidate(s)
        FSEventStreamRelease(s)
        stream = nil
    }

    deinit { stop() }
}
