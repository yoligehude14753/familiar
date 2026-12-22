// 读别家 App 的 SQLite（Safari / Chrome 历史、Mail Envelope Index、iMessage chat.db、Cursor 等其他 AI 工具的库）：只读打开原库，不复制。
// 以前先把库连同 -wal / -shm 复制到 $TMPDIR/pam-ingest-*，原库每改一块副本就多占一块，Cursor 的 state.vscdb 动辄几十 GB，
// 副本开着时整理一次就实打实占满；App 被杀时副本永远留着（资源审计 A3）。现在：
//   - file:<路径>?mode=ro 只读连接 + query_only，不回写、不 checkpoint，和 Core 本机核 agent_ingest/sqlite_child.py 同一种打开法；
//   - 对方拿着锁（Chrome 的 History 是独占锁）：库没有正在写的日志（无 -wal / -journal 或长度为 0）时改用 immutable=1 读一次；
//     有正在写的日志就抛 IngestError.busy，游标不动，下一轮再读；
//   - 启动时 sweepLeftovers() 清掉旧版本留下的 $TMPDIR/pam-ingest-*。
// 打开前过 IngestDeny：浏览器凭据库（Cookies / Login Data / Web Data）在这一层就拒。只依赖 Foundation + SQLite3。
import Foundation
import SQLite3

final class SQLiteReader {
    private var db: OpaquePointer?
    private let path: String
    private(set) var immutable = false

    /// 只读打开 src；没有完全磁盘访问时抛 IngestError.permission("full_disk_access")，对方拿着锁读不了时抛 IngestError.busy
    init(opening src: URL) throws {
        let name = src.lastPathComponent
        guard !IngestDeny.credentialFiles.contains(name.lowercased()) else { throw IngestError.failed("denied") }
        guard FileManager.default.fileExists(atPath: src.path) else { throw IngestError.unavailable(name) }
        path = src.path
        // 先按普通文件打开一次：缺完全磁盘访问时这里是 EPERM，SQLite 只会报 cantopen，分不出是缺权限
        let fd = Darwin.open(path, O_RDONLY)
        guard fd >= 0 else {
            let e = errno
            if e == EPERM || e == EACCES { throw IngestError.permission("full_disk_access") }
            if e == ENOENT { throw IngestError.unavailable(name) }
            throw IngestError.failed("open: \(e)")
        }
        Darwin.close(fd)
        do {
            try open(immutable: false)
            _ = try step("SELECT 1 FROM sqlite_master LIMIT 1", []) { _ in 0 }
        } catch IngestError.busy {
            guard quiet else { sqlite3_close(db); db = nil; throw IngestError.busy }
            try open(immutable: true)
        }
    }

    deinit { sqlite3_close(db) }

    /// 库现在没有在写：没有 -wal / -journal，或者长度为 0（提交完的 TRUNCATE 日志、checkpoint 完的 WAL）
    private var quiet: Bool {
        ["-wal", "-journal"].allSatisfy { sfx in
            let a = try? FileManager.default.attributesOfItem(atPath: path + sfx)
            return ((a?[.size] as? NSNumber)?.intValue ?? 0) == 0
        }
    }

    private func open(immutable imm: Bool) throws {
        sqlite3_close(db); db = nil
        let flags = SQLITE_OPEN_READONLY | SQLITE_OPEN_URI | SQLITE_OPEN_NOMUTEX
        let rc = sqlite3_open_v2(Self.uri(path, immutable: imm), &db, flags, nil)
        guard rc == SQLITE_OK else {
            let msg = db.map { String(cString: sqlite3_errmsg($0)) } ?? "open"
            sqlite3_close(db); db = nil
            if rc == SQLITE_BUSY || rc == SQLITE_LOCKED || (!imm && rc == SQLITE_CANTOPEN) { throw IngestError.busy }
            throw IngestError.failed("sqlite_open: \(msg)")
        }
        sqlite3_busy_timeout(db, 2000)
        sqlite3_exec(db, "PRAGMA query_only = ON", nil, nil, nil)
        immutable = imm
    }

    /// file: URI；路径里的 ? # % 空格等转义（非 ASCII 也转，SQLite 按 UTF-8 解回）
    static func uri(_ path: String, immutable: Bool) -> String {
        let keep = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~/")
        let p = path.addingPercentEncoding(withAllowedCharacters: keep) ?? path
        return "file:\(p)?mode=ro" + (immutable ? "&immutable=1" : "")
    }

    /// 旧版本（≤0.3.9.4x）复制快照留下的 $TMPDIR/pam-ingest-*：App 被杀时 deinit 没跑，永远不会被删。启动时清一次
    @discardableResult
    static func sweepLeftovers(in dir: URL = FileManager.default.temporaryDirectory) -> Int {
        let fm = FileManager.default
        let names = (try? fm.contentsOfDirectory(atPath: dir.path)) ?? []
        var n = 0
        for name in names where name.hasPrefix("pam-ingest-") {
            if (try? fm.removeItem(at: dir.appendingPathComponent(name))) != nil { n += 1 }
        }
        return n
    }

    static func mapped(_ error: Error) -> IngestError {
        if let e = error as? IngestError { return e }
        let ns = error as NSError
        let under = ns.userInfo[NSUnderlyingErrorKey] as? NSError
        let posix = ns.domain == NSPOSIXErrorDomain ? ns.code : (under?.domain == NSPOSIXErrorDomain ? under!.code : 0)
        if posix == Int(EPERM) || posix == Int(EACCES) || (ns.domain == NSCocoaErrorDomain && ns.code == NSFileReadNoPermissionError) {
            return .permission("full_disk_access")
        }
        if ns.domain == NSCocoaErrorDomain && ns.code == NSFileReadNoSuchFileError { return .unavailable("missing") }
        return .failed("read: \(ns.domain) \(ns.code)")
    }

    /// 表有哪些列（Mail / Messages 各版本 schema 不同，按列存在与否拼 SQL）
    func columns(_ table: String) -> Set<String> {
        Set((try? query("PRAGMA table_info(\(table))"))?.compactMap { $0["name"] as? String } ?? [])
    }

    func tables() -> Set<String> {
        Set((try? query("SELECT name FROM sqlite_master WHERE type='table'"))?.compactMap { $0["name"] as? String } ?? [])
    }

    /// 参数：Int / Int64 / Double / String / Data / nil。回每行 {列名: Int64 / Double / String / Data}，NULL 不放
    func query(_ sql: String, _ args: [Any?] = []) throws -> [[String: Any]] {
        try step(sql, args) { st in
            var row: [String: Any] = [:]
            for c in 0..<sqlite3_column_count(st) {
                if let v = Self.value(st, c) { row[String(cString: sqlite3_column_name(st, c))] = v }
            }
            return row
        }
    }

    /// 同 query，每行按列顺序回数组，NULL 是 NSNull（Core 下发的 SELECT 按列位置取值）
    func rows(_ sql: String, _ args: [Any?] = []) throws -> [[Any]] {
        try step(sql, args) { st in (0..<sqlite3_column_count(st)).map { Self.value(st, $0) ?? NSNull() } }
    }

    private static func value(_ st: OpaquePointer?, _ c: Int32) -> Any? {
        switch sqlite3_column_type(st, c) {
        case SQLITE_INTEGER: return sqlite3_column_int64(st, c)
        case SQLITE_FLOAT: return sqlite3_column_double(st, c)
        case SQLITE_TEXT: return String(cString: sqlite3_column_text(st, c))
        case SQLITE_BLOB:
            let n = Int(sqlite3_column_bytes(st, c))
            return n > 0 ? Data(bytes: sqlite3_column_blob(st, c), count: n) : Data()
        default: return nil
        }
    }

    private static func locked(_ rc: Int32) -> Bool { rc & 0xff == SQLITE_BUSY || rc & 0xff == SQLITE_LOCKED }

    private func step<R>(_ sql: String, _ args: [Any?], _ row: (OpaquePointer?) -> R) throws -> [R] {
        var st: OpaquePointer?
        let prc = sqlite3_prepare_v2(db, sql, -1, &st, nil)
        guard prc == SQLITE_OK else {
            if Self.locked(prc) { throw IngestError.busy }
            throw IngestError.failed("sqlite_prepare: \(String(cString: sqlite3_errmsg(db)))")
        }
        defer { sqlite3_finalize(st) }
        let transient = unsafeBitCast(-1, to: sqlite3_destructor_type.self)
        for (i, a) in args.enumerated() {
            let idx = Int32(i + 1)
            switch a {
            case let v as Int: sqlite3_bind_int64(st, idx, Int64(v))
            case let v as Int64: sqlite3_bind_int64(st, idx, v)
            case let v as Double: sqlite3_bind_double(st, idx, v)
            case let v as String: sqlite3_bind_text(st, idx, v, -1, transient)
            case let v as Data: _ = v.withUnsafeBytes { sqlite3_bind_blob(st, idx, $0.baseAddress, Int32(v.count), transient) }
            default: sqlite3_bind_null(st, idx)
            }
        }
        var out: [R] = []
        while true {
            let rc = sqlite3_step(st)
            if rc == SQLITE_DONE { break }
            guard rc == SQLITE_ROW else {
                if Self.locked(rc) { throw IngestError.busy }
                throw IngestError.failed("sqlite_step: \(String(cString: sqlite3_errmsg(db)))")
            }
            out.append(row(st))
        }
        return out
    }
}

extension Dictionary where Key == String, Value == Any {
    func i64(_ k: String) -> Int64? { (self[k] as? Int64) ?? (self[k] as? Double).map { Int64($0) } ?? (self[k] as? String).flatMap { Int64($0) } }
    func dbl(_ k: String) -> Double? { (self[k] as? Double) ?? (self[k] as? Int64).map(Double.init) ?? (self[k] as? String).flatMap(Double.init) }
    func s(_ k: String) -> String { (self[k] as? String) ?? "" }
}
