// 读这台 Mac 上其他 AI 工具（Claude Code / Codex / Cursor …）的会话。
// 年报计量由随包 Python worker 在本机解析，只经 agents.ingest.aggregate 上传匿名统计。
// 会话正文沿 Core 的 agents.ingest.plan → diff → push 路径上传，Core 解析并写入 agent.transcript observations；
// 两条路径共用 plan 的来源开关、发现根目录和让路策略。
// local_worker v1 经 stdin/stdout JSONL 运行，只接收 plan 下发的 identity_secret；结果只含匿名 session_key 和计量字段。
// 本机运行时复用与 uv.lock 匹配的 runtime env，不联网安装依赖或启动完整 Core；缺失时 annual aggregate 明确报错，
// 已有 transcript 文件仍可经既有 Core ingestion path 同步。
// 节奏：按来源分页、按偏移续传、压缩归档流式解压、SQLite 只读分页；Core advice.wait_ms / yield 和本机 busy 会让路。
// local_worker 取消 / 超时时杀进程并等它退出、清理临时目录。
// 触发：连上 Core 20 s 后跑一轮；之后会话目录有变化（FSEvents）至少隔 60 s 再跑，没有变化每 5 分钟跑；没读完的 1 分钟后接着读。
// Core 就在这台 Mac 上（本机核自己读盘）时 plan 回 on:false / core_reads_local，这里不读。
import CoreFoundation
import CryptoKit
import Darwin
import Foundation

/// 解析 worker 的本机运行时：解释器 + 包内 Core/src 与 diary/src（PYTHONPATH）。
/// 选择规则与 macos/scripts/run_core.sh:151-155 一致：<PAM_RUNTIME_DIR>/envs/<uv.lock 哈希前 12 位>/bin/python，
/// 必须有 .ready 且解释器可执行；不联网、不装依赖、不解压 seed。
struct AgentWorkerRuntime: Equatable {
    let python: URL
    let coreSrc: URL
    let diarySrc: URL
    var parserAvailable: Bool = true

    init(python: URL, coreSrc: URL, diarySrc: URL, parserAvailable: Bool = true) {
        self.python = python
        self.coreSrc = coreSrc
        self.diarySrc = diarySrc
        self.parserAvailable = parserAvailable
    }
}

enum AgentRuntimeSelector {
    /// uv.lock 的 sha256 前 6 字节 = 12 位十六进制（run_core.sh 用 shasum -a 256 | cut -c1-12）
    static func lockHash(_ lockURL: URL) -> String? {
        guard let data = try? Data(contentsOf: lockURL) else { return nil }
        return SHA256.hash(data: data).prefix(6).map { String(format: "%02x", $0) }.joined()
    }

    static func select(bundleCore: URL, runtimeRoot: URL, fileManager: FileManager = .default) -> AgentWorkerRuntime? {
        let lock = bundleCore.appendingPathComponent("core/uv.lock")
        guard let hash = lockHash(lock) else { return nil }
        let env = runtimeRoot.appendingPathComponent("envs").appendingPathComponent(hash)
        let ready = env.appendingPathComponent(".ready")
        let python = env.appendingPathComponent("bin/python")
        guard fileManager.fileExists(atPath: ready.path), fileManager.isExecutableFile(atPath: python.path) else { return nil }
        let coreSrc = bundleCore.appendingPathComponent("core/src")
        let diarySrc = bundleCore.appendingPathComponent("diary/src")
        let parser = coreSrc.appendingPathComponent("pam/agent_ingest/local_worker.py")
        return AgentWorkerRuntime(python: python, coreSrc: coreSrc, diarySrc: diarySrc,
                                  parserAvailable: fileManager.isReadableFile(atPath: parser.path))
    }
}

enum AgentWorkerError: Error, Equatable {
    case runtimeMissing
    case parserUnavailable
    case permissionDenied
    case timedOut
}

struct AgentWorkerProcessResult: Sendable {
    let status: Int32
    let stdout: Data
    let stderrBytes: Int
}

private final class AgentWorkerProcessState: @unchecked Sendable {
    let lock = NSLock()
    var continuation: CheckedContinuation<AgentWorkerProcessResult, Error>?
    var started = false
    var exited = false
    var finished = false
    var cancelled = false
    var timedOut = false
    var pid: Int32 = -1
    var status: Int32 = -1
    var stdout = Data()
    var stderrBytes = 0
}

enum AgentWorkerProcess {
    static let defaultTimeout: TimeInterval = 600

    /// 用三条 pipe 跑 `python -m pam.agent_ingest.local_worker`：stdin 写请求并关闭，stdout 收 JSONL，stderr 只计数丢弃
    /// （不保留、不打印正文）；超时 / 取消直接 SIGKILL，等进程退出、管道 EOF、临时目录删掉后才返回 / 抛错。
    static func run(runtime: AgentWorkerRuntime, request: Data, timeout: TimeInterval = defaultTimeout) async throws -> AgentWorkerProcessResult {
        if Task.isCancelled { throw CancellationError() }
        let fm = FileManager.default
        let tmp = fm.temporaryDirectory.appendingPathComponent("pam-agent-worker-\(UUID().uuidString)", isDirectory: true)
        do {
            try fm.createDirectory(at: tmp, withIntermediateDirectories: true)
        } catch {
            throw AgentWorkerError.runtimeMissing
        }
        defer { try? fm.removeItem(at: tmp) }

        let p = Process()
        p.executableURL = runtime.python
        p.arguments = ["-m", "pam.agent_ingest.local_worker"]
        p.environment = [
            "PYTHONPATH": runtime.coreSrc.path + ":" + runtime.diarySrc.path,
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
            "PYTHONPYCACHEPREFIX": tmp.appendingPathComponent("pycache", isDirectory: true).path,
            "TMPDIR": tmp.path,
            "HOME": tmp.path,
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "LANG": "en_US.UTF-8",
            "LC_ALL": "en_US.UTF-8",
        ]
        let inPipe = Pipe(), outPipe = Pipe(), errPipe = Pipe()
        p.standardInput = inPipe
        p.standardOutput = outPipe
        p.standardError = errPipe
        let state = AgentWorkerProcessState()

        return try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (c: CheckedContinuation<AgentWorkerProcessResult, Error>) in
                state.lock.lock()
                if state.cancelled {
                    state.lock.unlock()
                    c.resume(throwing: CancellationError())
                    return
                }
                state.continuation = c
                state.lock.unlock()
                let group = DispatchGroup()
                group.enter()
                p.terminationHandler = { proc in
                    state.lock.lock()
                    state.status = proc.terminationStatus
                    state.exited = true
                    state.lock.unlock()
                    group.leave()
                }
                do {
                    try p.run()
                } catch {
                    p.terminationHandler = nil
                    group.leave()
                    let ns = error as NSError
                    let posix = ns.domain == NSPOSIXErrorDomain ? ns : (ns.userInfo[NSUnderlyingErrorKey] as? NSError)
                    let denied = posix?.domain == NSPOSIXErrorDomain && (posix?.code == Int(EACCES) || posix?.code == Int(EPERM))
                    state.lock.lock()
                    state.finished = true
                    state.exited = true
                    let cont = state.continuation
                    state.continuation = nil
                    state.lock.unlock()
                    cont?.resume(throwing: denied ? AgentWorkerError.permissionDenied : AgentWorkerError.runtimeMissing)
                    return
                }
                state.lock.lock()
                state.started = true
                state.pid = p.processIdentifier
                let cancelledEarly = state.cancelled
                state.lock.unlock()
                if cancelledEarly { kill(state.pid, SIGKILL) }

                DispatchQueue.global().async {
                    let h = inPipe.fileHandleForWriting
                    _ = fcntl(h.fileDescriptor, F_SETNOSIGPIPE, 1)
                    do {
                        try h.write(contentsOf: request)
                        try h.close()
                    } catch {
                        try? h.close()
                    }
                }

                group.enter()
                DispatchQueue.global().async {
                    let data = outPipe.fileHandleForReading.readDataToEndOfFile()
                    state.lock.lock()
                    state.stdout = data
                    state.lock.unlock()
                    group.leave()
                }
                group.enter()
                DispatchQueue.global().async {
                    let h = errPipe.fileHandleForReading
                    var count = 0
                    while true {
                        let d = h.availableData
                        if d.isEmpty { break }
                        count += d.count
                    }
                    state.lock.lock()
                    state.stderrBytes = count
                    state.lock.unlock()
                    group.leave()
                }
                if timeout > 0 {
                    DispatchQueue.global().asyncAfter(deadline: .now() + timeout) {
                        state.lock.lock()
                        if state.finished || state.exited || state.timedOut || state.cancelled {
                            state.lock.unlock()
                            return
                        }
                        state.timedOut = true
                        let pid = state.pid
                        state.lock.unlock()
                        if pid > 0 { kill(pid, SIGKILL) }
                    }
                }
                group.notify(queue: .global()) {
                    state.lock.lock()
                    if state.finished {
                        state.lock.unlock()
                        return
                    }
                    state.finished = true
                    let cancelled = state.cancelled
                    let timedOut = state.timedOut
                    let status = state.status
                    let stdout = state.stdout
                    let errBytes = state.stderrBytes
                    let cont = state.continuation
                    state.continuation = nil
                    state.lock.unlock()
                    if cancelled {
                        cont?.resume(throwing: CancellationError())
                    } else if timedOut {
                        cont?.resume(throwing: AgentWorkerError.timedOut)
                    } else {
                        cont?.resume(returning: AgentWorkerProcessResult(status: status, stdout: stdout, stderrBytes: errBytes))
                    }
                }
            }
        } onCancel: {
            state.lock.lock()
            var killPid: Int32 = -1
            if !state.finished {
                state.cancelled = true
                if state.started { killPid = state.pid }
            }
            state.lock.unlock()
            if killPid > 0 { kill(killPid, SIGKILL) }
        }
    }
}

private func agentJSONInt(_ v: Any?) -> Int? {
    guard let n = v as? NSNumber else { return nil }
    if CFGetTypeID(n) == CFBooleanGetTypeID() { return nil }
    return n.intValue
}

private func agentJSONBool(_ v: Any?) -> Bool? {
    guard let n = v as? NSNumber else { return nil }
    if CFGetTypeID(n) != CFBooleanGetTypeID() { return nil }
    return n.boolValue
}

private func agentJSONDouble(_ v: Any?) -> Double? {
    guard let n = v as? NSNumber else { return nil }
    if CFGetTypeID(n) == CFBooleanGetTypeID() { return nil }
    return n.doubleValue
}

struct AgentWorkerScan {
    let year: Int
    let timezone: String
    let parserVersion: String
    let coverage: [String: Any]
    let sessions: [[String: Any]]
}

/// 请求构造 + 响应白名单校验：只留协议允许的字段，任何正文 / 路径 / cwd / 标题 / 工具 / 原始 id / 额外字段都丢弃。
enum AgentWorkerProtocol {
    static let protocolVersion = 1
    static let forbiddenFields: Set<String> = ["text", "transcript", "path", "cwd", "title", "tool", "raw_session_id",
                                               "session_id", "project", "user_texts", "user_times", "activity_cwds"]
    static let usageDims: Set<String> = ["input", "cached_input", "cache_write", "output"]

    static func scanRequest(identitySecret: String, home: String, year: Int, timezone: String,
                            sources: [String], blocked: [String], parserVersion: String?) -> [String: Any] {
        var req: [String: Any] = [
            "op": "scan", "protocol_version": protocolVersion, "identity_secret": identitySecret,
            "home": home, "year": year, "timezone": timezone, "sources": sources,
        ]
        if !blocked.isEmpty { req["blocked"] = blocked }
        if let pv = parserVersion, !pv.isEmpty { req["parser_version"] = pv }
        return req
    }

    static func encode(_ obj: [String: Any]) throws -> Data {
        var data = try JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys])
        data.append(0x0a)
        return data
    }

    private static func responseObject(_ data: Data) -> [String: Any]? {
        if let obj = try? JSONSerialization.jsonObject(with: data, options: [.fragmentsAllowed]) as? [String: Any] { return obj }
        for line in String(decoding: data, as: UTF8.self).split(whereSeparator: { $0 == "\n" || $0 == "\r" }) {
            if let d = String(line).data(using: .utf8),
               let obj = try? JSONSerialization.jsonObject(with: d, options: [.fragmentsAllowed]) as? [String: Any],
               obj["ok"] != nil { return obj }
        }
        return nil
    }

    private static func isPermissionError(_ obj: [String: Any]) -> Bool {
        let err = obj["error"] as? [String: Any] ?? [:]
        let code = (err["code"] as? String ?? "").lowercased()
        let msg = (err["message"] as? String ?? "").lowercased()
        return code.contains("permission") || code.contains("denied")
            || msg.contains("permission denied") || msg.contains("operation not permitted") || msg.contains("permission")
    }

    private static func sanitizeDims(_ raw: Any?) -> [String]? {
        guard let arr = raw as? [Any] else { return nil }
        var out: [String] = []
        for x in arr {
            guard let s = x as? String, usageDims.contains(s), !out.contains(s) else { return nil }
            out.append(s)
        }
        return out
    }

    private static func sanitizeCoverage(_ raw: Any?) -> [String: Any]? {
        guard let d = raw as? [String: Any] else { return nil }
        var out: [String: Any] = [:]
        let status = (d["status"] as? String) ?? "complete"
        guard ["complete", "partial", "failed", "unsupported"].contains(status) else { return nil }
        out["status"] = status
        if let single = d["source"] as? String, !single.isEmpty { out["source"] = single }
        if let sources = d["sources"] as? [Any] {
            var seen = Set<String>(), list: [String] = []
            for x in sources {
                guard let s = x as? String, !s.isEmpty else { return nil }
                if seen.insert(s).inserted { list.append(s) }
            }
            out["sources"] = list
        }
        for key in ["files", "sessions", "skipped", "errors"] {
            if let v = d[key] {
                guard let i = agentJSONInt(v), i >= 0 else { return nil }
                out[key] = i
            }
        }
        for key in ["started_at", "finished_at"] {
            if let v = d[key] {
                guard let n = agentJSONDouble(v), n >= 0 else { return nil }
                out[key] = n
            }
        }
        if let s = out["started_at"] as? Double, let e = out["finished_at"] as? Double, e < s { return nil }
        if let reason = d["reason"] {
            guard let s = reason as? String else { return nil }
            out["reason"] = String(s.prefix(500))
        }
        return out
    }

    private static func sanitizeUsage(_ raw: Any?) -> [String: Any]? {
        guard let d = raw as? [String: Any] else { return nil }
        var out: [String: Any] = [:]
        for key in ["input", "cached_input", "cache_write", "output"] {
            guard let v = d[key], let i = agentJSONInt(v), i >= 0 else { return nil }
            out[key] = i
        }
        if let v = d["reasoning"] {
            guard let i = agentJSONInt(v), i >= 0 else { return nil }
            out["reasoning"] = i
        }
        return out
    }

    private static func sanitizeEvidence(_ raw: Any?) -> [String: Any]? {
        guard let d = raw as? [String: Any] else { return nil }
        var out: [String: Any] = [:]
        for key in ["reported", "derived", "conflicts"] {
            guard let dims = sanitizeDims(d[key]) else { return nil }
            out[key] = dims
        }
        return out
    }

    private static func sanitizeSlice(_ raw: Any?) -> [String: Any]? {
        guard let d = raw as? [String: Any],
              let model = d["model"] as? String,
              let tier = d["service_tier"] as? String,
              let longContext = agentJSONBool(d["long_context"]),
              let usage = sanitizeUsage(d["usage"]),
              let evidence = sanitizeEvidence(d["evidence"]) else { return nil }
        var out: [String: Any] = [
            "model": String(model.prefix(128)), "service_tier": String(tier.prefix(64)),
            "long_context": longContext, "usage": usage, "evidence": evidence,
        ]
        if let rk = d["replay_key"] as? String, !rk.isEmpty { out["replay_key"] = String(rk.prefix(128)) }
        return out
    }

    private static func sanitizeSession(_ raw: Any?) -> [String: Any]? {
        guard let d = raw as? [String: Any],
              let key = d["session_key"] as? String, !key.isEmpty, key.count <= 128,
              let source = d["source"] as? String, !source.isEmpty,
              let started = agentJSONDouble(d["started_at"]), started >= 0,
              let ended = agentJSONDouble(d["ended_at"]), ended >= started,
              let human = agentJSONBool(d["human"]),
              let turns = agentJSONInt(d["turns"]), turns >= 0,
              let model = d["model"] as? String,
              let rawSlices = d["slices"] as? [Any] else { return nil }
        var slices: [[String: Any]] = []
        for rs in rawSlices {
            guard let s = sanitizeSlice(rs) else { return nil }
            slices.append(s)
        }
        var out: [String: Any] = [
            "session_key": key, "source": source, "started_at": started, "ended_at": ended,
            "human": human, "turns": turns, "model": String(model.prefix(128)), "slices": slices,
        ]
        if let v = d["estimated"], let b = agentJSONBool(v) { out["estimated"] = b }
        if let v = d["usage_missing"], let i = agentJSONInt(v), i >= 0 { out["usage_missing"] = i }
        return out
    }

    static func parse(_ data: Data) throws -> AgentWorkerScan {
        guard let obj = responseObject(data) else { throw AgentWorkerError.parserUnavailable }
        if let pv = obj["protocol_version"], agentJSONInt(pv) != protocolVersion {
            throw AgentWorkerError.parserUnavailable
        }
        if let op = obj["op"] {
            guard let s = op as? String, s == "scan" else { throw AgentWorkerError.parserUnavailable }
        }
        guard agentJSONBool(obj["ok"]) == true else {
            throw isPermissionError(obj) ? AgentWorkerError.permissionDenied : AgentWorkerError.parserUnavailable
        }
        guard let result = obj["result"] as? [String: Any],
              let year = agentJSONInt(result["year"]), (1970...9999).contains(year),
              let timezone = result["timezone"] as? String, !timezone.isEmpty,
              let parserVersion = result["parser_version"] as? String, !parserVersion.isEmpty,
              let coverage = sanitizeCoverage(result["coverage"]),
              let rawSessions = result["sessions"] as? [Any] else { throw AgentWorkerError.parserUnavailable }
        var sessions: [[String: Any]] = []
        for rs in rawSessions {
            guard let s = sanitizeSession(rs) else { throw AgentWorkerError.parserUnavailable }
            sessions.append(s)
        }
        return AgentWorkerScan(year: year, timezone: timezone, parserVersion: parserVersion,
                               coverage: coverage, sessions: sessions)
    }
}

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


final class AgentTranscriptSync: @unchecked Sendable {
    typealias Call = @Sendable (String, [String: Any]) async throws -> [String: Any]
    struct Round { var added = 0, pushes = 0, more = false, yielded = false, roots: [String] = [], denied = false }

    static let turn = 3

    var busy: () -> Bool = { false }
    private let lock = NSLock()
    private var settled: [String: (Int, Double)] = [:]
    private var settledAt = Date.distantPast
    private var dbSeen: [String: (String, Bool)] = [:]
    private var nextSource: String?
    private var cursorDevice: String?
    private var preferArchive: [String: Bool] = [:]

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

    func round(deviceID: String, home: String, env: [String: String], plan: [String: Any], call: Call) async throws -> Round {
        var r = Round()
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

final class AgentReader: @unchecked Sendable {
    typealias Call = @Sendable (String, [String: Any]) async throws -> [String: Any]
    struct Round {
        var on = false, reason = "", added = 0, pushes = 0, more = false, yielded = false
        var roots: [String] = [], denied = false
    }

    static let idle: UInt64 = 300, retry: UInt64 = 60, minGap: UInt64 = 60, firstDelay: UInt64 = 20
    static let turn = AgentTranscriptSync.turn

    /// 兼容入口：DSH 根目录补全与 zstd 判据的唯一实现都在 AgentTranscriptSync，外部 / 测试可直接经 AgentReader 访问。
    static func sourceRoots(id: String, agent: String?, roots: [String], home: String, env: [String: String]) -> [String] {
        AgentTranscriptSync.sourceRoots(id: id, agent: agent, roots: roots, home: home, env: env)
    }
    static func isZstdPath(_ path: String) -> Bool { AgentTranscriptSync.isZstdPath(path) }

    var busy: () -> Bool = { false }
    var onPermission: () -> Void = {}
    /// 本机 runtime 选择器：生产在 IngestRuntime 注入（LocalCore.runtimeURL + PAM_RUNTIME_DIR），测试注入假选择器。
    var selectRuntime: () -> AgentWorkerRuntime? = { nil }
    var blockedPaths: () -> [String] = { [] }
    var generationProvider: () -> String = { UUID().uuidString }
    var workerTimeout: TimeInterval = AgentWorkerProcess.defaultTimeout
    var now: () -> Date = Date.init
    var timeZoneIdentifier: () -> String = { TimeZone.current.identifier }
    let transcriptSync = AgentTranscriptSync()

    private let lock = NSLock()
    private var task: Task<Void, Never>?
    private var watcher: FSEventsWatcher?
    private var watched: [String] = []
    private var kicked = false

    func start(deviceID: String, call: @escaping Call) {
        stop()
        task = Task.detached(priority: .background) { [weak self] in
            try? await Task.sleep(nanoseconds: Self.firstDelay * 1_000_000_000)  // 连上先让页面、审批和别的源跑
            while !Task.isCancelled {
                guard let self else { return }
                var wait = Self.idle
                do {
                    let r = try await self.round(deviceID: deviceID, home: NSHomeDirectory(), env: ProcessInfo.processInfo.environment, call: call)
                    if r.reason == "core_reads_local" { return }
                    if r.reason == "local_parser_unavailable" || r.reason == "runtime_missing" {
                        wait = Self.retry  // 缺本地解析器 / 运行时：过一会儿再试，不联网装、不回落原文
                    } else if !r.on {
                        wait = 6 * Self.idle  // 模块关着：过一阵再问
                    }
                    if r.more { wait = Self.retry }
                    if r.denied { self.onPermission() }
                    self.watch(r.roots)
                } catch is CancellationError {
                    return
                } catch {
                    if Task.isCancelled { return }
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

    private static func allowedSources(plan: [String: Any], planSources: [[String: Any]]) -> [String]? {
        if let raw = plan["allowed_sources"] as? [String] {
            var seen = Set<String>(), out: [String] = []
            for s in raw where !s.isEmpty && seen.insert(s).inserted { out.append(s) }
            return out
        }
        if let raw = plan["sources"] as? [String] {
            var seen = Set<String>(), out: [String] = []
            for s in raw where !s.isEmpty && seen.insert(s).inserted { out.append(s) }
            return out
        }
        if let raw = plan["sources"] {
            guard raw is [[String: Any]] else { return nil }
        } else if plan["allowed_sources"] == nil {
            return nil  // plan 没下发允许来源 = parser 不可用
        }
        var seen = Set<String>(), out: [String] = []
        for src in planSources {
            guard let id = src["id"] as? String, !id.isEmpty else { return nil }
            if seen.insert(id).inserted { out.append(id) }
        }
        return out
    }

    private static func roots(planSources: [[String: Any]]) -> [String] {
        var out: [String] = []
        for src in planSources {
            out += (src["roots"] as? [String] ?? [])
        }
        return out
    }

    func round(deviceID: String, home: String, env: [String: String], call: Call) async throws -> Round {
        var r = Round()
        if Task.isCancelled { r.yielded = true; r.more = true; return r }
        var plan = try await call("agents.ingest.plan", ["device_id": deviceID, "platform": "macos", "home": home])
        let requestedEnv = (plan["env_keys"] as? [String] ?? []).reduce(into: [String: String]()) {
            if let value = env[$1], !value.isEmpty { $0[$1] = value }
        }
        if !requestedEnv.isEmpty {
            plan = try await call("agents.ingest.plan", [
                "device_id": deviceID, "platform": "macos", "home": home, "env": requestedEnv,
            ])
        }
        r.on = agentJSONBool(plan["on"]) ?? false
        r.reason = plan["reason"] as? String ?? ""
        let planSources = plan["sources"] as? [[String: Any]] ?? []
        let allowed = Self.allowedSources(plan: plan, planSources: planSources)
        // 来源白名单（allowed_sources）同样约束本机 transcript 同步：plan 里即使带了别的来源，
        // 也不读它的根目录、不 push 它的文件；annual worker 的 sources 也只用这份允许列表。
        var effectiveSources = planSources
        var transcriptPlan = plan
        if let allowed {
            let allowedSet = Set(allowed)
            effectiveSources = planSources.filter { src in
                guard let id = src["id"] as? String else { return false }
                return allowedSet.contains(id)
            }
            transcriptPlan["sources"] = effectiveSources
        }
        r.roots = Self.roots(planSources: effectiveSources)
        guard r.on else { return r }

        transcriptSync.busy = busy
        let transcript = try await transcriptSync.round(deviceID: deviceID, home: home, env: env, plan: transcriptPlan, call: call)
        r.added += transcript.added
        r.pushes += transcript.pushes
        r.more = transcript.more
        r.yielded = transcript.yielded
        r.denied = transcript.denied
        r.roots = Array(Set(r.roots + transcript.roots)).sorted()
        if transcript.yielded || Task.isCancelled { return r }

        guard let allowed else {
            r.reason = "local_parser_unavailable"
            return r
        }
        guard let secret = plan["identity_secret"] as? String, (16...256).contains(secret.count) else {
            r.reason = "local_parser_unavailable"
            return r
        }
        guard let runtime = selectRuntime() else {
            r.reason = "runtime_missing"
            return r
        }
        guard runtime.parserAvailable else {
            r.reason = "local_parser_unavailable"
            return r
        }

        var advice = plan["advice"] as? [String: Any] ?? [:]
        func pace(_ extra: Any? = nil) async -> Bool {
            if let a = extra as? [String: Any] { advice = a }
            if advice["yield"] as? Bool == true || busy() || Task.isCancelled { return true }
            let ms = min(max(agentJSONInt(advice["wait_ms"]) ?? 0, 0), 120_000)
            if ms > 0 {
                try? await Task.sleep(nanoseconds: UInt64(ms) * 1_000_000)
            }
            return advice["yield"] as? Bool == true || busy() || Task.isCancelled
        }
        if await pace() {
            r.yielded = true
            r.more = true
            return r
        }

        let year = agentJSONInt(plan["year"]) ?? agentJSONInt(plan["parser_year"])
            ?? Calendar(identifier: .gregorian).component(.year, from: now())
        let tz = (plan["timezone"] as? String).flatMap { $0.isEmpty ? nil : $0 }
            ?? (plan["parser_timezone"] as? String).flatMap { $0.isEmpty ? nil : $0 }
            ?? timeZoneIdentifier()
        let planParserVersion = (plan["parser_version"] as? String).flatMap { $0.isEmpty ? nil : $0 }
        var blocked = blockedPaths()
        if let extraBlocked = plan["blocked"] as? [String] { blocked += extraBlocked }
        let req = AgentWorkerProtocol.scanRequest(identitySecret: secret, home: home, year: year, timezone: tz,
                                                  sources: allowed, blocked: blocked, parserVersion: planParserVersion)
        let reqData = try AgentWorkerProtocol.encode(req)

        let out: AgentWorkerProcessResult
        do {
            out = try await AgentWorkerProcess.run(runtime: runtime, request: reqData, timeout: workerTimeout)
        } catch AgentWorkerError.runtimeMissing {
            r.reason = "runtime_missing"
            return r
        } catch AgentWorkerError.parserUnavailable {
            r.reason = "local_parser_unavailable"
            return r
        } catch AgentWorkerError.permissionDenied {
            r.denied = true
            r.reason = "local_parser_unavailable"
            return r
        } catch is CancellationError {
            throw CancellationError()
        }

        let scan: AgentWorkerScan
        do {
            scan = try AgentWorkerProtocol.parse(out.stdout)
        } catch AgentWorkerError.permissionDenied {
            r.denied = true
            r.reason = "local_parser_unavailable"
            return r
        } catch {
            r.reason = "local_parser_unavailable"
            return r
        }
        guard out.status == 0 else {
            r.reason = "local_parser_unavailable"
            return r
        }

        let allowedSet = Set(allowed)
        for s in scan.sessions {
            guard let src = s["source"] as? String, allowedSet.contains(src) else {
                r.reason = "local_parser_unavailable"
                return r
            }
        }
        var grouped: [String: [[String: Any]]] = [:]
        for s in scan.sessions {
            if let src = s["source"] as? String { grouped[src, default: []].append(s) }
        }
        var batches: [(source: String?, sessions: [[String: Any]])] = []
        for src in allowed {
            let items = grouped[src] ?? []
            var start = 0
            while start < items.count {
                let end = min(start + 500, items.count)
                batches.append((src, Array(items[start..<end])))
                start = end
            }
        }
        if batches.isEmpty { batches.append((nil, [])) }
        let workerComplete = (scan.coverage["status"] as? String) == "complete"
        let generation = generationProvider()
        let totalSessions = scan.sessions.count

        for (idx, batch) in batches.enumerated() {
            if Task.isCancelled || busy() {
                r.yielded = true
                r.more = true
                return r
            }
            let isLast = idx == batches.count - 1
            var coverage = scan.coverage
            var complete = false
            if isLast {
                complete = workerComplete
                coverage["status"] = workerComplete ? "complete" : (coverage["status"] as? String ?? "partial")
                if !allowed.isEmpty { coverage["sources"] = allowed }
                coverage["sessions"] = totalSessions
                if !workerComplete { r.more = true }
            } else {
                coverage["status"] = "partial"
                coverage["sources"] = batch.source.map { [$0] } ?? []
                coverage["sessions"] = batch.sessions.count
            }
            let params: [String: Any] = [
                "device_id": deviceID, "year": scan.year, "timezone": scan.timezone,
                "parser_version": scan.parserVersion, "generation": generation, "complete": complete,
                "coverage": coverage, "sessions": batch.sessions,
            ]
            let resp = try await call("agents.ingest.aggregate", params)
            r.pushes += 1
            if let n = agentJSONInt(resp["accepted"]) { r.added += n }
            else if let n = agentJSONInt(resp["added"]) { r.added += n }
            if !isLast, await pace(resp["advice"]) {
                r.yielded = true
                r.more = true
                return r
            }
        }
        return r
    }
}
