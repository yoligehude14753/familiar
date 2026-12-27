// 读其他 AI 工具会话（IngestAgents.swift）的本地聚合与中央 transcript 同步回归测试：
// 全部用合成临时 home、假 CoreClient、假 runtime 选择器 / 假 python 脚本，不读真实 ~/.claude 等，不连 Core、不联网。
// 断言：annual aggregate 只传匿名白名单；transcript 经 plan/diff/push 分段同步；异常和忙碌状态不丢水位。
import Foundation
import CryptoKit
import Darwin
import SQLite3

var fails = 0
func check(_ name: String, _ ok: Bool) {
    if !ok { fails += 1 }
    print(ok ? "ok  " : "FAIL", name)
    fflush(stdout)
}

let fm = FileManager.default
let tmp = fm.temporaryDirectory.appendingPathComponent("pam-test-agent-ingest-\(UUID().uuidString)")
try! fm.createDirectory(at: tmp, withIntermediateDirectories: true)
defer { try? fm.removeItem(at: tmp) }

func writeText(_ path: String, _ text: String, executable: Bool = false) {
    try! fm.createDirectory(atPath: (path as NSString).deletingLastPathComponent, withIntermediateDirectories: true)
    try! text.write(toFile: path, atomically: true, encoding: .utf8)
    if executable { try! fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: path) }
}

func writeJSON(_ path: String, _ obj: Any) {
    let d = try! JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys])
    try! fm.createDirectory(atPath: (path as NSString).deletingLastPathComponent, withIntermediateDirectories: true)
    try! d.write(to: URL(fileURLWithPath: path))
}

func shq(_ s: String) -> String { "'" + s.replacingOccurrences(of: "'", with: "'\\''") + "'" }

final class TBox<T>: @unchecked Sendable { var value: T? }

func runResult<T>(_ f: @escaping () async throws -> T) -> Result<T, Error> {
    let box = TBox<Result<T, Error>>()
    let sem = DispatchSemaphore(value: 0)
    Task {
        do { box.value = .success(try await f()) } catch { box.value = .failure(error) }
        sem.signal()
    }
    sem.wait()
    return box.value!
}

func run<T>(_ f: @escaping () async throws -> T) -> T {
    switch runResult(f) {
    case .success(let v): return v
    case .failure(let e): fatalError("unexpected throw: \(e)")
    }
}

let forbiddenFields: Set<String> = ["text", "transcript", "path", "cwd", "title", "tool", "raw_session_id",
                                    "session_id", "project", "user_texts", "user_times", "activity_cwds"]
let aggregateTopFields: Set<String> = ["device_id", "year", "timezone", "parser_version", "generation", "complete",
                                       "coverage", "sessions"]
let aggregateSessionFields: Set<String> = ["session_key", "source", "started_at", "ended_at", "human", "turns",
                                           "model", "slices", "estimated", "usage_missing"]
let aggregateSliceFields: Set<String> = ["replay_key", "model", "service_tier", "long_context", "usage", "evidence"]
let aggregateUsageFields: Set<String> = ["input", "cached_input", "cache_write", "output", "reasoning"]
let aggregateEvidenceFields: Set<String> = ["reported", "derived", "conflicts"]
let scanRequestFields: Set<String> = ["op", "protocol_version", "identity_secret", "home", "year", "timezone",
                                      "sources", "blocked", "parser_version"]

func allKeys(_ any: Any) -> Set<String> {
    var out = Set<String>()
    if let d = any as? [String: Any] {
        for (k, v) in d { out.insert(k); out.formUnion(allKeys(v)) }
    } else if let a = any as? [Any] {
        for x in a { out.formUnion(allKeys(x)) }
    }
    return out
}

func containsAnyString(_ any: Any, _ needles: [String]) -> Bool {
    if let s = any as? String { return needles.contains { s.contains($0) } }
    if let d = any as? [String: Any] { return d.values.contains { containsAnyString($0, needles) } }
    if let a = any as? [Any] { return a.contains { containsAnyString($0, needles) } }
    return false
}

func jsonData(_ obj: Any) -> Data { try! JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys]) }

// ---------- 运行时选择器：只认 uv.lock 哈希 + .ready + 可执行 python，不联网、不解 seed ----------
func sha12(_ data: Data) -> String {
    SHA256.hash(data: data).prefix(6).map { String(format: "%02x", $0) }.joined()
}
do {
    let bundle = tmp.appendingPathComponent("bundle/Core", isDirectory: true)
    let lockData = Data("synthetic-lock-v1\n".utf8)
    try! fm.createDirectory(at: bundle.appendingPathComponent("core", isDirectory: true), withIntermediateDirectories: true)
    try! lockData.write(to: bundle.appendingPathComponent("core/uv.lock"))
    try! fm.createDirectory(at: bundle.appendingPathComponent("core/src/pam/agent_ingest", isDirectory: true), withIntermediateDirectories: true)
    try! fm.createDirectory(at: bundle.appendingPathComponent("diary/src", isDirectory: true), withIntermediateDirectories: true)
    try! Data("# synthetic\n".utf8).write(to: bundle.appendingPathComponent("core/src/pam/agent_ingest/local_worker.py"))
    let runtimeRoot = tmp.appendingPathComponent("runtime-home", isDirectory: true)
    let envDir = runtimeRoot.appendingPathComponent("envs/\(sha12(lockData))", isDirectory: true)
    let py = envDir.appendingPathComponent("bin/python")
    writeText(py.path, "#!/bin/sh\nexit 0\n", executable: true)
    // 没有 .ready：不能当成可用环境
    check("runtime 选择：缺 .ready 视为 runtime_missing", AgentRuntimeSelector.select(bundleCore: bundle, runtimeRoot: runtimeRoot) == nil)
    writeText(envDir.appendingPathComponent(".ready").path, "")
    let selected = AgentRuntimeSelector.select(bundleCore: bundle, runtimeRoot: runtimeRoot)
    check("runtime 选择：复用 envs/<lock_hash>/bin/python",
          selected?.python.path == py.path && selected?.parserAvailable == true
          && selected?.coreSrc.path == bundle.appendingPathComponent("core/src").path
          && selected?.diarySrc.path == bundle.appendingPathComponent("diary/src").path)
    // lock 不匹配：哪怕别的 env 存在也不能用
    try! Data("synthetic-lock-v2\n".utf8).write(to: bundle.appendingPathComponent("core/uv.lock"))
    check("runtime 选择：uv.lock 不匹配不复用旧 env",
          AgentRuntimeSelector.select(bundleCore: bundle, runtimeRoot: runtimeRoot) == nil)
    // 匹配但 parser 源码缺失：runtime 在、parser_unavailable
    try! lockData.write(to: bundle.appendingPathComponent("core/uv.lock"))
    try! fm.removeItem(at: bundle.appendingPathComponent("core/src/pam/agent_ingest/local_worker.py"))
    let noParser = AgentRuntimeSelector.select(bundleCore: bundle, runtimeRoot: runtimeRoot)
    check("runtime 选择：缺 local_worker.py 标 parserAvailable=false",
          noParser != nil && noParser?.parserAvailable == false)
}

// ---------- 假 worker 脚本生成 ----------
struct FakeRuntime {
    let runtime: AgentWorkerRuntime
    let envLog: String
    let requestLog: String
    let responsePath: String
    let stderrMarker: String
}

func makeFakeRuntime(_ name: String, response: Any, stderrMarker: String = "STDERR_PRIVATE_MARKER") -> FakeRuntime {
    let dir = tmp.appendingPathComponent("fake-runtime-\(name)", isDirectory: true)
    let coreSrc = dir.appendingPathComponent("core/src", isDirectory: true)
    let diarySrc = dir.appendingPathComponent("diary/src", isDirectory: true)
    try! fm.createDirectory(at: coreSrc, withIntermediateDirectories: true)
    try! fm.createDirectory(at: diarySrc, withIntermediateDirectories: true)
    let envLog = dir.appendingPathComponent("env.log").path
    let requestLog = dir.appendingPathComponent("request.jsonl").path
    let responsePath = dir.appendingPathComponent("response.json").path
    writeJSON(responsePath, response)
    let py = dir.appendingPathComponent("fake-python").path
    let script = """
    #!/bin/sh
    {
      printf 'ARG=%s\\n' "$1"
      printf 'ARG=%s\\n' "$2"
      printf 'PYTHONPATH=%s\\n' "$PYTHONPATH"
      printf 'PYTHONDONTWRITEBYTECODE=%s\\n' "$PYTHONDONTWRITEBYTECODE"
      printf 'PYTHONNOUSERSITE=%s\\n' "$PYTHONNOUSERSITE"
      printf 'TMPDIR=%s\\n' "$TMPDIR"
      printf 'HOME=%s\\n' "$HOME"
    } > \(shq(envLog))
    cat > \(shq(requestLog))
    printf '%s\\n' \(shq(stderrMarker)) >&2
    cat \(shq(responsePath))
    """
    writeText(py, script, executable: true)
    return FakeRuntime(runtime: AgentWorkerRuntime(python: URL(fileURLWithPath: py), coreSrc: coreSrc,
                                                   diarySrc: diarySrc, parserAvailable: true),
                       envLog: envLog, requestLog: requestLog, responsePath: responsePath, stderrMarker: stderrMarker)
}

func envValue(_ logPath: String, _ key: String) -> String? {
    guard let s = try? String(contentsOfFile: logPath, encoding: .utf8) else { return nil }
    for line in s.split(separator: "\n") {
        if line.hasPrefix(key + "=") { return String(line.dropFirst(key.count + 1)) }
    }
    return nil
}

// 合成一个会忽略 stdin、永久 sleep 的 worker；写 pid / TMPDIR 供清理断言
func makeSleepRuntime(_ name: String) -> (runtime: AgentWorkerRuntime, pidPath: String, tmpPath: String) {
    let dir = tmp.appendingPathComponent("fake-sleep-\(name)", isDirectory: true)
    let coreSrc = dir.appendingPathComponent("core/src", isDirectory: true)
    let diarySrc = dir.appendingPathComponent("diary/src", isDirectory: true)
    try! fm.createDirectory(at: coreSrc, withIntermediateDirectories: true)
    try! fm.createDirectory(at: diarySrc, withIntermediateDirectories: true)
    let pidPath = dir.appendingPathComponent("pid.txt").path
    let tmpPath = dir.appendingPathComponent("tmpdir.txt").path
    let py = dir.appendingPathComponent("fake-python").path
    let script = """
    #!/bin/sh
    printf '%s' "$$" > \(shq(pidPath))
    printf '%s' "$TMPDIR" > \(shq(tmpPath))
    exec sleep 30
    """
    writeText(py, script, executable: true)
    return (AgentWorkerRuntime(python: URL(fileURLWithPath: py), coreSrc: coreSrc, diarySrc: diarySrc, parserAvailable: true),
            pidPath, tmpPath)
}

// ---------- 假 CoreClient ----------
final class FakeCore: @unchecked Sendable {
    var calls: [(String, [String: Any])] = []
    var plan: [String: Any]
    var aggregateResponse: [String: Any]
    init(plan: [String: Any], aggregateResponse: [String: Any] = ["ok": true, "accepted": 0, "added": 0]) {
        self.plan = plan
        self.aggregateResponse = aggregateResponse
    }
    var aggregateCount: Int { calls.filter { $0.0 == "agents.ingest.aggregate" }.count }
    func call(_ method: String, _ params: [String: Any]) async throws -> [String: Any] {
        calls.append((method, params))
        switch method {
        case "agents.ingest.plan": return plan
        case "agents.ingest.aggregate": return aggregateResponse
        case "agents.ingest.diff":
            let files = params["files"] as? [[String: Any]] ?? []
            let wants = files.compactMap { file -> [String: Any]? in
                guard let path = file["path"] as? String else { return nil }
                return ["path": path, "offset": 0]
            }
            return ["want": wants, "advice": ["wait_ms": 0]]
        case "agents.ingest.push":
            if let dbItems = params["db"] as? [[String: Any]], let item = dbItems.first {
                let cursor = item["cursor"] as? [String: Any] ?? [:]
                let first = (cursor["id"] as? Int) == 0
                let nextQuery: [String: Any] = [
                    "sql": "SELECT id, value FROM sessions WHERE id > ? ORDER BY id LIMIT ?",
                    "params": [1, 1], "cursor": ["id": 1],
                ]
                return ["added": 1, "db": [["more": first, "query": nextQuery]], "advice": ["wait_ms": 0]]
            }
            let files = params["files"] as? [[String: Any]] ?? []
            return ["added": files.count, "files": files.compactMap { file -> [String: Any]? in
                guard let path = file["path"] as? String else { return nil }
                return ["path": path, "offset": file["end"] ?? 0, "done": true]
            }, "advice": ["wait_ms": 0]]
        default: return [:]
        }
    }
}

func basePlan(sources: [[String: Any]] = [["id": "claude", "roots": ["/synthetic/home/.claude"]],
                                           ["id": "codex", "roots": ["/synthetic/home/.codex"]]],
              advice: [String: Any] = ["wait_ms": 0]) -> [String: Any] {
    ["on": true, "identity_secret": "0123456789abcdef0123456789abcdef", "year": 2026, "timezone": "UTC",
     "sources": sources, "advice": advice, "env_keys": ["CLAUDE_CONFIG_DIR"]]
}

func sessionJSON(key: String, source: String, marker: String) -> [String: Any] {
    [
        "session_key": key, "source": source, "started_at": 100.0, "ended_at": 200.0, "human": true, "turns": 2,
        "model": "synthetic-model", "estimated": false, "usage_missing": 0,
        "slices": [[
            "replay_key": String(repeating: "b", count: 64), "model": "synthetic-model",
            "service_tier": "standard", "long_context": false,
            "usage": ["input": 10, "cached_input": 2, "cache_write": 1, "output": 5, "reasoning": 1,
                      "total": 19, "text": marker],
            "evidence": ["reported": ["input"], "derived": [], "conflicts": [], "parser": "x", "text": marker],
            "text": marker, "path": "/synthetic/secret/path", "cwd": "/synthetic/cwd"
        ]],
        "text": marker, "transcript": marker, "path": "/synthetic/\(marker)", "cwd": "/synthetic/cwd",
        "title": "secret title", "tool": "SecretTool", "session_id": "raw-session-id", "project": "secret-project"
    ]
}

func responseJSON(sessions: [[String: Any]], sources: [String], parserVersion: String = "parser-test-1",
                  marker: String = "PRIVATE_TRANSCRIPT_BODY_MARKER") -> [String: Any] {
    [
        "protocol_version": 1, "ok": true, "op": "scan",
        "result": [
            "year": 2026, "timezone": "UTC", "parser_version": parserVersion,
            "coverage": ["status": "complete", "sources": sources, "files": 3, "sessions": sessions.count,
                         "skipped": 1, "errors": 0, "text": marker, "path": "/synthetic/coverage/path"],
            "sessions": sessions
        ]
    ]
}

func makeReader(_ rt: AgentWorkerRuntime) -> AgentReader {
    let reader = AgentReader()
    reader.selectRuntime = { rt }
    reader.workerTimeout = 5
    return reader
}

let syntheticHome = tmp.appendingPathComponent("synthetic-home", isDirectory: true)
try! fm.createDirectory(at: syntheticHome, withIntermediateDirectories: true)
try! Data("synthetic\n".utf8).write(to: syntheticHome.appendingPathComponent("note.txt"))

// ---------- 主流程：plan -> 本地 worker -> 按来源分批 aggregate；只有最后一批 complete ----------
let marker = "PRIVATE_TRANSCRIPT_BODY_MARKER"
let fr = makeFakeRuntime("main", response: responseJSON(
    sessions: [sessionJSON(key: String(repeating: "a", count: 64), source: "claude", marker: marker),
               sessionJSON(key: String(repeating: "c", count: 64), source: "codex", marker: marker)],
    sources: ["claude", "codex"]), stderrMarker: "STDERR_PRIVATE_TRANSCRIPT_MARKER")
let mainPlan = basePlan()
let core = FakeCore(plan: mainPlan)
let reader = makeReader(fr.runtime)
reader.blockedPaths = { ["/synthetic/blocked-folder"] }
let res = run { try await reader.round(deviceID: "mac1", home: syntheticHome.path, env: [:], call: core.call) }
check("主流程：on 且完成、不 yield/不标 more", res.on && res.reason == "" && !res.yielded && !res.more && res.pushes == 2)
check("没有匹配 transcript 文件时只调 plan + aggregate",
      core.calls.map { $0.0 } == ["agents.ingest.plan", "agents.ingest.aggregate", "agents.ingest.aggregate"]
      && !core.calls.contains { ["agents.ingest.diff", "agents.ingest.push", "agents.ingest.publish"].contains($0.0) })
let aggs = core.calls.filter { $0.0 == "agents.ingest.aggregate" }.map { $0.1 }
check("aggregate 参数只含 8 个约定字段", aggs.count == 2 && aggs.allSatisfy { Set($0.keys) == aggregateTopFields })
let sameGen = aggs.count == 2 && (aggs[0]["generation"] as? String) == (aggs[1]["generation"] as? String)
let sameIdentity = aggs.allSatisfy {
    ($0["device_id"] as? String) == "mac1" && ($0["year"] as? Int) == 2026
    && ($0["timezone"] as? String) == "UTC" && ($0["parser_version"] as? String) == "parser-test-1"
}
check("同 generation 且 device/year/parser/timezone 一致", sameGen && sameIdentity)
check("按来源分批：第一批 claude partial、最后一批 codex complete",
      (aggs[0]["complete"] as? Bool) == false && (aggs[1]["complete"] as? Bool) == true
      && ((aggs[0]["sessions"] as? [[String: Any]])?.allSatisfy { ($0["source"] as? String) == "claude" } ?? false)
      && ((aggs[1]["sessions"] as? [[String: Any]])?.allSatisfy { ($0["source"] as? String) == "codex" } ?? false))
let c0 = aggs[0]["coverage"] as? [String: Any] ?? [:]
let c1 = aggs[1]["coverage"] as? [String: Any] ?? [:]
check("coverage：非末批 partial，末批 complete 且覆盖所有允许来源",
      (c0["status"] as? String) == "partial" && (c1["status"] as? String) == "complete"
      && (c1["sources"] as? [String]) == ["claude", "codex"])

// 聚合 RPC / worker 请求不能夹带正文标记或非白名单字段。
let allCallKeys = allKeys(core.calls.map { ["method": $0.0, "params": $0.1] })
check("RPC payload 禁字段全部不存在", allCallKeys.isDisjoint(with: forbiddenFields))
check("RPC payload 不含正文/路径/stderr 标记",
      !containsAnyString(core.calls.map { ["method": $0.0, "params": $0.1] }, [marker, "STDERR_PRIVATE_TRANSCRIPT_MARKER",
                                                                           "secret title", "SecretTool", "raw-session-id",
                                                                           "secret-project", "/synthetic/secret/path"]))
let allSessions = aggs.flatMap { ($0["sessions"] as? [[String: Any]] ?? []) }
let sessionFieldsOK = allSessions.allSatisfy { Set($0.keys).isSubset(of: aggregateSessionFields) }
let slices = allSessions.flatMap { ($0["slices"] as? [[String: Any]] ?? []) }
let sliceFieldsOK = slices.allSatisfy { Set($0.keys).isSubset(of: aggregateSliceFields) }
let usageFieldsOK = slices.allSatisfy { s in
    guard let u = s["usage"] as? [String: Any] else { return false }
    return Set(u.keys).isSubset(of: aggregateUsageFields) && u["total"] == nil
}
let evidenceFieldsOK = slices.allSatisfy { s in
    guard let e = s["evidence"] as? [String: Any] else { return false }
    return Set(e.keys).isSubset(of: aggregateEvidenceFields) && e["parser"] == nil
}
check("session / slice / usage / evidence 只留白名单字段",
      sessionFieldsOK && sliceFieldsOK && usageFieldsOK && evidenceFieldsOK)

// worker 请求 / 环境 / 临时目录
let reqData = try! Data(contentsOf: URL(fileURLWithPath: fr.requestLog))
let reqObj = try! JSONSerialization.jsonObject(with: reqData) as! [String: Any]
check("worker 请求符合 scan 协议字段",
      Set(reqObj.keys).isSubset(of: scanRequestFields)
      && (reqObj["op"] as? String) == "scan" && (reqObj["protocol_version"] as? Int) == 1
      && (reqObj["identity_secret"] as? String) == "0123456789abcdef0123456789abcdef"
      && (reqObj["home"] as? String) == syntheticHome.path && (reqObj["year"] as? Int) == 2026
      && (reqObj["timezone"] as? String) == "UTC" && (reqObj["sources"] as? [String]) == ["claude", "codex"]
      && (reqObj["blocked"] as? [String]) == ["/synthetic/blocked-folder"])
check("worker 请求不含任何禁字段/正文标记",
      allKeys(reqObj).isDisjoint(with: forbiddenFields) && !containsAnyString(reqObj, [marker, "STDERR_PRIVATE_TRANSCRIPT_MARKER"]))
let envLog = (try? String(contentsOfFile: fr.envLog, encoding: .utf8)) ?? ""
check("worker 命令行是 -m pam.agent_ingest.local_worker",
      envLog.contains("ARG=-m\n") && envLog.contains("ARG=pam.agent_ingest.local_worker\n"))
let pyPath = fr.runtime.coreSrc.path + ":" + fr.runtime.diarySrc.path
check("worker PYTHONPATH 指向 bundle Core/src 与 diary/src",
      envValue(fr.envLog, "PYTHONPATH") == pyPath
      && envValue(fr.envLog, "PYTHONDONTWRITEBYTECODE") == "1" && envValue(fr.envLog, "PYTHONNOUSERSITE") == "1")
let workerTmp = envValue(fr.envLog, "TMPDIR") ?? ""
check("worker 临时目录用后清理，HOME 不指向真实家目录",
      !workerTmp.isEmpty && !fm.fileExists(atPath: workerTmp) && envValue(fr.envLog, "HOME") == workerTmp)

// ---------- 合并主流程：中央同步 transcript + 本机 annual aggregate ----------
do {
    let transcriptRoot = syntheticHome.appendingPathComponent("transcripts", isDirectory: true)
    try! fm.createDirectory(at: transcriptRoot, withIntermediateDirectories: true)
    let transcriptFile = transcriptRoot.appendingPathComponent("session.jsonl")
    let transcriptText = #"{"type":"user","message":"CENTRAL_TRANSCRIPT_MARKER"}"# + "\n"
    try! Data(transcriptText.utf8).write(to: transcriptFile)
    var plan = basePlan(sources: [[
        "id": "claude", "agent": "claude", "fmt": "jsonl", "roots": [transcriptRoot.path],
        "match": ["exts": [".jsonl"], "seg": "", "names": [], "prefix": "", "skip_dirs": []],
        "lines": ["keep": [], "drop": [], "cap_in": [], "cap": 4000],
    ]])
    plan["limits"] = ["chunk_bytes": 4096, "push_bytes": 8192, "push_files": 40, "diff_page": 500, "whole_bytes": 8192]
    let frBoth = makeFakeRuntime("both", response: responseJSON(
        sessions: [sessionJSON(key: String(repeating: "9", count: 64), source: "claude", marker: marker)],
        sources: ["claude"]))
    let c = FakeCore(plan: plan)
    let r = makeReader(frBoth.runtime)
    let out = run { try await r.round(deviceID: "mac1", home: syntheticHome.path, env: [:], call: c.call) }
    let methods = c.calls.map { $0.0 }
    let push = c.calls.first { $0.0 == "agents.ingest.push" }?.1
    let pushedFiles = push?["files"] as? [[String: Any]] ?? []
    let zipped = pushedFiles.first?["z"] as? String
    var decoded: Data?
    if let zipped, let compressed = Data(base64Encoded: zipped) {
        decoded = try? (compressed as NSData).decompressed(using: .zlib) as Data
    }
    let transcriptArrived = decoded.map { String(decoding: $0, as: UTF8.self).contains("CENTRAL_TRANSCRIPT_MARKER") } ?? false
    let aggregateOnly = c.calls.filter { $0.0 == "agents.ingest.aggregate" }.allSatisfy { Set($0.1.keys) == aggregateTopFields }
    check("同一轮同时同步中央 transcript 与本地 annual aggregate",
          out.on && methods.contains("agents.ingest.push") && methods.contains("agents.ingest.aggregate")
          && transcriptArrived && aggregateOnly)
}

// ---------- 压缩归档续读与文件 offset ----------
do {
    let zstdPath = syntheticHome.appendingPathComponent("session.v4.jsonl.zstd")
    let packed = Data(base64Encoded: "KLUv/SQ7hQEAlAJ7ImEiOjF9CnsiYiI6ImhlbGxvIHpzdGQifQp7ImMiOlsxLDIsM119CgEA4hUm8qQXqQ==")!
    try! packed.write(to: zstdPath)
    let expected = "{\"a\":1}\n{\"b\":\"hello hello hello hello zstd\"}\n{\"c\":[1,2,3]}\n"
    let stat = try! fm.attributesOfItem(atPath: zstdPath.path)
    let size = (stat[.size] as? NSNumber)?.intValue ?? 0
    let mtime = (stat[.modificationDate] as? Date)?.timeIntervalSince1970 ?? 0
    let reader = try! ZstSegments(path: zstdPath.path, size: size, mtime: mtime, offset: 0, chunk: 12)
    var segments: [ZstSegments.Segment] = []
    while let segment = try! reader.next() { segments.append(segment) }
    let joined = segments.reduce(into: Data()) { $0.append($1.data) }
    let continuous = zip(segments, segments.dropFirst()).allSatisfy { $0.end == $1.offset }
    check("zstd JSONL 续读保持连续 offset、完整行与 eof",
          String(decoding: joined, as: UTF8.self) == expected && continuous && segments.last?.eof == true
          && AgentTranscriptSync.isZstdPath(zstdPath.path))
    if let middle = segments.first(where: { $0.end > 0 })?.end {
        let resumed = try! ZstSegments(path: zstdPath.path, size: size, mtime: mtime, offset: middle, chunk: 12)
        var tail = Data()
        while let segment = try! resumed.next() { tail.append(segment.data) }
        check("从已确认的解压 offset 续读归档", tail == Data(expected.utf8).suffix(from: middle))
    } else {
        check("从已确认的解压 offset 续读归档", false)
    }
}

// ---------- SQLite transcript 来源按 Core cursor 续查 ----------
do {
    let dbPath = syntheticHome.appendingPathComponent("opencode", isDirectory: true)
        .appendingPathComponent("opencode.db").path
    try! fm.createDirectory(atPath: (dbPath as NSString).deletingLastPathComponent, withIntermediateDirectories: true)
    var handle: OpaquePointer?
    guard sqlite3_open(dbPath, &handle) == SQLITE_OK else { fatalError("synthetic SQLite open failed") }
    sqlite3_exec(handle, "CREATE TABLE sessions(id INTEGER PRIMARY KEY, value TEXT); INSERT INTO sessions(value) VALUES ('one'), ('two');",
                 nil, nil, nil)
    sqlite3_close(handle)
    let query: [String: Any] = [
        "sql": "SELECT id, value FROM sessions WHERE id > ? ORDER BY id LIMIT ?",
        "params": [0, 1], "cursor": ["id": 0],
    ]
    var plan = basePlan(sources: [[
        "id": "opencode", "agent": "opencode", "fmt": "sqlite", "roots": [dbPath],
        "sqlite": [dbPath: query],
    ]])
    plan["limits"] = ["chunk_bytes": 4096, "push_bytes": 8192, "push_files": 40, "diff_page": 500, "whole_bytes": 8192]
    let c = FakeCore(plan: plan)
    let fr = makeFakeRuntime("sqlite", response: responseJSON(sessions: [], sources: ["opencode"]))
    let r = makeReader(fr.runtime)
    let out = run { try await r.round(deviceID: "mac1", home: syntheticHome.path, env: [:], call: c.call) }
    let batches = c.calls.filter { $0.0 == "agents.ingest.push" }.compactMap { $0.1["db"] as? [[String: Any]] }
    let rows = batches.flatMap { $0 }.compactMap { $0["rows"] as? [[Any]] }.flatMap { $0 }
    check("SQLite transcript 使用只读连接并按 Core cursor 分两批上传",
          out.on && batches.count == 2 && rows.count == 2
          && rows[0].first as? Int64 == 1 && rows[1].first as? Int64 == 2
          && c.calls.contains { $0.0 == "agents.ingest.aggregate" })
}

// ---------- annual local_worker 不可用时，中央 transcript 路径仍独立运行 ----------
do {
    let transcriptRoot = syntheticHome.appendingPathComponent("runtime-missing-transcripts", isDirectory: true)
    try! fm.createDirectory(at: transcriptRoot, withIntermediateDirectories: true)
    try! Data("{\"type\":\"user\",\"message\":\"TRANSCRIPT_WITHOUT_LOCAL_RUNTIME\"}\n".utf8)
        .write(to: transcriptRoot.appendingPathComponent("session.jsonl"))
    var plan = basePlan(sources: [[
        "id": "claude", "agent": "claude", "fmt": "jsonl", "roots": [transcriptRoot.path],
        "match": ["exts": [".jsonl"], "seg": "", "names": [], "prefix": "", "skip_dirs": []],
        "lines": ["keep": [], "drop": [], "cap_in": [], "cap": 4000],
    ]])
    plan["limits"] = ["chunk_bytes": 4096, "push_bytes": 8192, "push_files": 40, "diff_page": 500, "whole_bytes": 8192]
    let gone = FakeCore(plan: plan)
    let r = AgentReader()
    r.selectRuntime = { nil }
    let out = run { try await r.round(deviceID: "mac1", home: syntheticHome.path, env: [:], call: gone.call) }
    check("local annual runtime 缺失时仍同步已有 transcript，随后报告 runtime_missing",
          out.reason == "runtime_missing" && gone.calls.map { $0.0 }.contains("agents.ingest.push")
          && !gone.calls.map { $0.0 }.contains("agents.ingest.aggregate"))
}
do {
    var plan = basePlan(sources: [["id": "claude", "roots": ["/synthetic/.claude"]]])
    plan.removeValue(forKey: "identity_secret")
    let c = FakeCore(plan: plan)
    let rt = makeFakeRuntime("secret-missing", response: responseJSON(sessions: [], sources: ["claude"])).runtime
    let r = makeReader(rt)
    let out = run { try await r.round(deviceID: "mac1", home: syntheticHome.path, env: [:], call: c.call) }
    check("identity secret 缺失报 local_parser_unavailable，不跑 annual worker / aggregate",
          out.reason == "local_parser_unavailable" && c.calls.map { $0.0 } == ["agents.ingest.plan"])
}
do {
    var rt = makeFakeRuntime("no-parser", response: responseJSON(sessions: [], sources: ["claude"])).runtime
    rt.parserAvailable = false
    let c = FakeCore(plan: basePlan(sources: [["id": "claude", "roots": ["/synthetic/.claude"]]]))
    let r = makeReader(rt)
    let out = run { try await r.round(deviceID: "mac1", home: syntheticHome.path, env: [:], call: c.call) }
    check("annual parser 不可用报 local_parser_unavailable，不调 aggregate",
          out.reason == "local_parser_unavailable"
          && c.calls.map { $0.0 } == ["agents.ingest.plan"])
}
do {
    let frBad = makeFakeRuntime("bad-response", response: ["protocol_version": 1, "ok": true, "op": "scan",
                                                            "result": ["year": 2026, "timezone": "UTC",
                                                                       "coverage": ["status": "complete", "sources": ["claude"]],
                                                                       "sessions": []]])
    let c = FakeCore(plan: basePlan(sources: [["id": "claude", "roots": ["/synthetic/.claude"]]]))
    let r = makeReader(frBad.runtime)
    let out = run { try await r.round(deviceID: "mac1", home: syntheticHome.path, env: [:], call: c.call) }
    check("worker 缺 parser_version 报 local_parser_unavailable",
          out.reason == "local_parser_unavailable" && c.calls.map { $0.0 } == ["agents.ingest.plan"])
}
do {
    let c = FakeCore(plan: ["on": false, "reason": "core_reads_local", "sources": [] as [Any]])
    let r = AgentReader()
    let out = run { try await r.round(deviceID: "mac1", home: syntheticHome.path, env: [:], call: c.call) }
    check("Core 本机读盘：plan 之后就停", !out.on && out.reason == "core_reads_local" && c.calls.count == 1)
}

// ---------- busy / yield / permission / pace ----------
do {
    let frBusy = makeFakeRuntime("busy", response: responseJSON(
        sessions: [sessionJSON(key: String(repeating: "d", count: 64), source: "claude", marker: marker)],
        sources: ["claude"]))
    let c = FakeCore(plan: basePlan(sources: [["id": "claude", "roots": ["/synthetic/.claude"]]]))
    let r = makeReader(frBusy.runtime)
    r.busy = { true }
    let out = run { try await r.round(deviceID: "mac1", home: syntheticHome.path, env: [:], call: c.call) }
    check("本机忙：让路且不启动 worker / aggregate",
          out.yielded && out.more && c.calls.map { $0.0 } == ["agents.ingest.plan"]
          && !fm.fileExists(atPath: frBusy.requestLog))
}
do {
    let frYield = makeFakeRuntime("yield", response: responseJSON(sessions: [], sources: ["claude"]))
    let c = FakeCore(plan: basePlan(sources: [["id": "claude", "roots": ["/synthetic/.claude"]]],
                                    advice: ["wait_ms": 0, "yield": true]))
    let r = makeReader(frYield.runtime)
    let out = run { try await r.round(deviceID: "mac1", home: syntheticHome.path, env: [:], call: c.call) }
    check("Core advice.yield：让路不扫描", out.yielded && out.more && c.calls.count == 1)
}
do {
    let frMid = makeFakeRuntime("mid-busy", response: responseJSON(
        sessions: [sessionJSON(key: String(repeating: "e", count: 64), source: "claude", marker: marker),
                   sessionJSON(key: String(repeating: "f", count: 64), source: "codex", marker: marker)],
        sources: ["claude", "codex"]))
    let c = FakeCore(plan: basePlan())
    let r = makeReader(frMid.runtime)
    r.busy = { c.aggregateCount >= 1 }
    let out = run { try await r.round(deviceID: "mac1", home: syntheticHome.path, env: [:], call: c.call) }
    check("批间忙：第一批 partial 后让路，不发 complete",
          out.yielded && out.more && c.aggregateCount == 1
          && (c.calls.last?.1["complete"] as? Bool) == false)
}
do {
    let frSlow = makeFakeRuntime("pace", response: responseJSON(
        sessions: [sessionJSON(key: String(repeating: "1", count: 64), source: "claude", marker: marker),
                   sessionJSON(key: String(repeating: "2", count: 64), source: "codex", marker: marker)],
        sources: ["claude", "codex"]))
    let c = FakeCore(plan: basePlan(advice: ["wait_ms": 60]))
    let r = makeReader(frSlow.runtime)
    let start = Date()
    let out = run { try await r.round(deviceID: "mac1", home: syntheticHome.path, env: [:], call: c.call) }
    check("批间按 advice.wait_ms 歇一下", out.on && c.aggregateCount == 2 && Date().timeIntervalSince(start) >= 0.04)
}
do {
    let frPerm = makeFakeRuntime("perm", response: ["protocol_version": 1, "ok": false,
                                                    "error": ["code": "permission_denied", "message": "Permission denied"]])
    let c = FakeCore(plan: basePlan(sources: [["id": "claude", "roots": ["/synthetic/.claude"]]]))
    let r = makeReader(frPerm.runtime)
    let out = run { try await r.round(deviceID: "mac1", home: syntheticHome.path, env: [:], call: c.call) }
    check("permission 错误标 denied，不发送任何数据",
          out.denied && out.reason == "local_parser_unavailable" && c.calls.count == 1)
}

// ---------- 超时 / 取消：kill + wait + 临时目录清理 ----------
do {
    let sr = makeSleepRuntime("timeout")
    let c = FakeCore(plan: basePlan(sources: [["id": "claude", "roots": ["/synthetic/.claude"]]]))
    let r = makeReader(sr.runtime)
    r.workerTimeout = 0.25
    let start = Date()
    let result = runResult { try await r.round(deviceID: "mac1", home: syntheticHome.path, env: [:], call: c.call) }
    let elapsed = Date().timeIntervalSince(start)
    var timedOut = false
    if case .failure(let e) = result, let we = e as? AgentWorkerError, we == .timedOut { timedOut = true }
    var pid: Int32 = -1
    if let s = try? String(contentsOfFile: sr.pidPath, encoding: .utf8) { pid = Int32(s.trimmingCharacters(in: CharacterSet.whitespacesAndNewlines)) ?? -1 }
    let alive = pid > 0 && kill(pid, 0) == 0
    let wt = (try? String(contentsOfFile: sr.tmpPath, encoding: .utf8)) ?? ""
    check("超时 kill/wait：报 timedOut、进程已死、临时目录已删",
          timedOut && elapsed < 5 && !alive && !wt.isEmpty && !fm.fileExists(atPath: wt)
          && c.calls.count == 1)
}
do {
    let sr = makeSleepRuntime("cancel")
    let c = FakeCore(plan: basePlan(sources: [["id": "claude", "roots": ["/synthetic/.claude"]]]))
    let r = makeReader(sr.runtime)
    r.workerTimeout = 30
    let box = TBox<Result<AgentReader.Round, Error>>()
    let sem = DispatchSemaphore(value: 0)
    let task = Task {
        do { box.value = .success(try await r.round(deviceID: "mac1", home: syntheticHome.path, env: [:], call: c.call)) }
        catch { box.value = .failure(error) }
        sem.signal()
    }
    var pid: Int32 = -1
    for _ in 0..<200 {
        if let s = try? String(contentsOfFile: sr.pidPath, encoding: .utf8),
           let p = Int32(s.trimmingCharacters(in: CharacterSet.whitespacesAndNewlines)), p > 0 { pid = p; break }
        Thread.sleep(forTimeInterval: 0.01)
    }
    task.cancel()
    sem.wait()
    var cancelled = false
    if case .failure(let e)? = box.value, e is CancellationError { cancelled = true }
    let alive = pid > 0 && kill(pid, 0) == 0
    let wt = (try? String(contentsOfFile: sr.tmpPath, encoding: .utf8)) ?? ""
    check("取消 kill/wait：抛 CancellationError、进程已死、临时目录已删",
          cancelled && !alive && !wt.isEmpty && !fm.fileExists(atPath: wt) && c.calls.count == 1)
}

// ---------- 来源白名单隔离 / WorkBuddy / DSH 根目录 ----------
do {
    let wbRoot = tmp.appendingPathComponent("allowlist/workbuddy", isDirectory: true).path
    writeText(wbRoot + "/wb.jsonl", "{\"type\":\"user\"}\n")
    var plan = basePlan(sources: [
        ["id": "workbuddy", "agent": "workbuddy", "fmt": "jsonl", "roots": [wbRoot],
         "match": ["exts": [".jsonl"], "skip_dirs": [] as [String]]],
        ["id": "claude", "agent": "claude", "fmt": "jsonl", "roots": ["/synthetic/.claude"],
         "match": ["exts": [".jsonl"], "skip_dirs": [] as [String]]],
    ])
    plan["allowed_sources"] = ["claude"]
    let frIso = makeFakeRuntime("allowlist", response: responseJSON(sessions: [], sources: ["claude"]))
    let c = FakeCore(plan: plan)
    let r = makeReader(frIso.runtime)
    let out = run { try await r.round(deviceID: "mac1", home: syntheticHome.path, env: [:], call: c.call) }
    let reqData = try! Data(contentsOf: URL(fileURLWithPath: frIso.requestLog))
    let reqObj = try! JSONSerialization.jsonObject(with: reqData) as! [String: Any]
    let methods = c.calls.map { $0.0 }
    check("allowed_sources 隔离：transcript 同步不读未允许来源，worker 只收允许来源",
          out.on && !methods.contains("agents.ingest.diff") && !methods.contains("agents.ingest.push")
          && (reqObj["sources"] as? [String]) == ["claude"]
          && !out.roots.contains(wbRoot))
}
do {
    var plan = basePlan(sources: [["id": "workbuddy", "agent": "workbuddy", "fmt": "jsonl", "roots": ["/synthetic/.workbuddy"]]])
    plan["allowed_sources"] = ["claude"]
    let frReject = makeFakeRuntime("allowlist-reject", response: responseJSON(
        sessions: [sessionJSON(key: String(repeating: "6", count: 64), source: "workbuddy", marker: marker)],
        sources: ["workbuddy"]))
    let c = FakeCore(plan: plan)
    let r = makeReader(frReject.runtime)
    let out = run { try await r.round(deviceID: "mac1", home: syntheticHome.path, env: [:], call: c.call) }
    check("worker 返回越界来源会话时拒绝聚合",
          out.reason == "local_parser_unavailable" && c.aggregateCount == 0)
}
do {
    let plan = basePlan(sources: [
        ["id": "workbuddy", "agent": "workbuddy", "fmt": "jsonl", "roots": ["/synthetic/.workbuddy"],
         "match": ["exts": [".jsonl"], "skip_dirs": [] as [String]]],
        ["id": "claude", "agent": "claude", "fmt": "jsonl", "roots": ["/synthetic/.claude"],
         "match": ["exts": [".jsonl"], "skip_dirs": [] as [String]]],
    ])
    let frWb = makeFakeRuntime("workbuddy", response: responseJSON(
        sessions: [sessionJSON(key: String(repeating: "5", count: 64), source: "workbuddy", marker: marker)],
        sources: ["workbuddy"]))
    let c = FakeCore(plan: plan)
    let r = makeReader(frWb.runtime)
    let out = run { try await r.round(deviceID: "mac1", home: syntheticHome.path, env: [:], call: c.call) }
    let aggs = c.calls.filter { $0.0 == "agents.ingest.aggregate" }
    let cov = aggs.first?.1["coverage"] as? [String: Any]
    check("WorkBuddy 作为一等来源：会话被聚合且 coverage 记入允许来源",
          out.on && aggs.count == 1 && (cov?["sources"] as? [String]) == ["workbuddy", "claude"])
}
do {
    let roots = AgentReader.sourceRoots(id: "dsh", agent: "dsh", roots: ["/tmp/dsh-tmp/sessions"],
                                        home: "/Users/synthetic", env: ["DSH_HOME": "/tmp/dsh-tmp"])
    let dup = AgentReader.sourceRoots(id: "dsh", agent: "dsh", roots: ["/Users/synthetic/.dsh/sessions"],
                                      home: "/Users/synthetic", env: ["DSH_HOME": "/Users/synthetic/.dsh"])
    check("DSH_HOME 临时目录：保留 DSH_HOME/sessions 并补默认 ~/.dsh/sessions，去重",
          roots.count == 2 && roots.contains("/tmp/dsh-tmp/sessions") && roots.contains("/Users/synthetic/.dsh/sessions")
          && dup == ["/Users/synthetic/.dsh/sessions"])
}

print(fails == 0 ? "全部通过" : "\(fails) 项失败")
exit(fails == 0 ? 0 : 1)
