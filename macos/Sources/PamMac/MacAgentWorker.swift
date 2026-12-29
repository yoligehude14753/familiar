// macOS 作为 Agent Computer 的 DSH / Codex worker：认证和 Worker RPC 复用当前 CoreClient，
// 任务只在本机专用目录运行，项目目录缺少本机授权映射时由 Python adapter 拒绝。
import CoreFoundation
import Foundation

@MainActor
final class MacAgentWorker {
    static let maxFrameBytes = 2 * 1024 * 1024
    private static let allowedMethods: Set<String> = [
        "agent_worker.register", "agent_worker.claim", "agent_worker.heartbeat",
        "agent_worker.progress", "agent_worker.complete", "agent_worker.fail", "agent_worker.cancel",
    ]

    private weak var client: CoreClient?
    /// 统一原生传输桥：Worker RPC 和主连接 / 网页走同一条已鉴权的会话（不再绕过传输层）。
    private let transport: ShellTransportBridge
    private let onExit: () -> Void
    private var process: Process?
    private var input: FileHandle?
    private var output: FileHandle?
    private var lineBuffer = Data()
    private var stopping = false
    private var exitNotified = false
    private var shutdownTask: Task<Void, Never>?
    private let mappings = AgentProjectDirectoryMappings.shared

    /// Python 从 start 帧读取命令数组。未安装的执行器必须省略，不能发送空的 codex_command。
    static func executors(
        home: URL,
        environment: [String: String] = ProcessInfo.processInfo.environment,
        isExecutable: (String) -> Bool = { FileManager.default.isExecutableFile(atPath: $0) }
    ) -> (commands: [String: [String]], path: String)? {
        let pathDirs = (environment["PATH"] ?? "").split(separator: ":").map(String.init)
        let systemDirs = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]
        func find(_ name: String, override: String?, extra: [String]) -> URL? {
            if let explicit = override?.trimmingCharacters(in: .whitespacesAndNewlines), !explicit.isEmpty {
                return isExecutable(explicit) ? URL(fileURLWithPath: explicit) : nil
            }
            let userDirs = ([".local/bin", "bin"] + extra).map { home.appendingPathComponent($0).path }
            var seen = Set<String>()
            for dir in pathDirs + userDirs + systemDirs where seen.insert(dir).inserted {
                let file = URL(fileURLWithPath: dir).appendingPathComponent(name)
                if isExecutable(file.path) { return file }
            }
            return nil
        }

        let dsh = find("dsh", override: environment["PAM_DSH_BIN"] ?? environment["DSH_BIN"],
                       extra: [".dsh/bin"])
        let codex = find("codex", override: environment["PAM_CODEX_BIN"] ?? environment["CODEX_BIN"],
                         extra: [".npm-global/bin", ".npm/bin", ".volta/bin"])
        guard dsh != nil || codex != nil else { return nil }
        var commands: [String: [String]] = [:]
        commands["dsh_command"] = dsh.map { [$0.path] }
        commands["codex_command"] = codex.map { [$0.path] }
        // npm 的 codex 通过 /usr/bin/env node 启动，Node 和命令可能分装在不同目录。
        let node = codex == nil ? nil : find("node", override: nil, extra: [".volta/bin"])
        let dirs = [dsh, codex, node].compactMap { $0?.deletingLastPathComponent().path }
        var seen = Set<String>()
        let path = (dirs + systemDirs).filter { seen.insert($0).inserted }.joined(separator: ":")
        return (commands, path)
    }

    init(client: CoreClient, transport: ShellTransportBridge, onExit: @escaping () -> Void) {
        self.client = client
        self.transport = transport
        self.onExit = onExit
    }

    func start() throws {
        let fm = FileManager.default
        let home = fm.homeDirectoryForCurrentUser
        guard let executors = Self.executors(home: home),
              let runtime = IngestHub.agentWorkerRuntime(),
              fm.isReadableFile(atPath: runtime.coreSrc.appendingPathComponent(
                "pam/tools/subagent/agent_worker_client.py"
              ).path) else {
            throw CoreError.bad(L("这台 Mac 暂时无法执行任务。"))
        }

        let workspace = home.appendingPathComponent(
            "Library/Application Support/\(AppVariant.current.supportDir)/agent-worker/workspace",
            isDirectory: true
        )
        try fm.createDirectory(at: workspace, withIntermediateDirectories: true,
                               attributes: [.posixPermissions: 0o700])
        let projectRoots = mappings.startWorkerAccess()

        let child = Process()
        let toChild = Pipe()
        let fromChild = Pipe()
        child.executableURL = runtime.python
        child.arguments = ["-m", "pam.tools.subagent.agent_worker_client"]
        child.currentDirectoryURL = workspace
        child.environment = [
            "HOME": home.path,
            "PATH": executors.path,
            "PYTHONPATH": runtime.coreSrc.path + ":" + runtime.diarySrc.path,
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
            "TMPDIR": NSTemporaryDirectory(),
            "LANG": "en_US.UTF-8",
            "LC_ALL": "en_US.UTF-8",
        ]
        // 只转交显式设置，启动和设备页共用 Python 的解析规则。
        for key in ["PAM_HOST_WORKER_MAX_CONCURRENCY", "PAM_MAC_WORKER_MAX_CONCURRENCY",
                    "PAM_WORKER_MAX_CONCURRENCY", "PAM_DSH_WORKER_MAX_CONCURRENCY"] {
            child.environment?[key] = ProcessInfo.processInfo.environment[key]
        }
        child.standardInput = toChild
        child.standardOutput = fromChild
        child.standardError = FileHandle.nullDevice
        process = child
        input = toChild.fileHandleForWriting
        output = fromChild.fileHandleForReading
        child.terminationHandler = { [weak self] _ in
            Task { @MainActor in self?.childExited() }
        }

        do {
            try child.run()
        } catch {
            mappings.stopWorkerAccess()
            throw error
        }
        output?.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty else {
                handle.readabilityHandler = nil
                Task { @MainActor in self?.childExited() }
                return
            }
            Task { @MainActor in self?.consume(data) }
        }
        do {
            var start: [String: Any] = [
                "type": "start",
                "worker_id": Store.nodeID,
                "workspace": workspace.path,
                "project_roots": projectRoots,
            ]
            for (key, command) in executors.commands { start[key] = command }
            try write(start)
        } catch {
            stopping = true
            output?.readabilityHandler = nil
            try? input?.close()
            input = nil
            child.terminate()
            process = nil
            mappings.stopWorkerAccess()
            throw error
        }
    }

    func stop() {
        guard !stopping else { return }
        stopping = true
        try? write(["type": "stop"])
        try? input?.close()
        input = nil
        if let child = process {
            shutdownTask = Task { @MainActor [self, child] in
                try? await Task.sleep(nanoseconds: 2_000_000_000)
                if child.isRunning {
                    child.terminate()
                    try? await Task.sleep(nanoseconds: 2_000_000_000)
                    if child.isRunning { child.interrupt() }
                }
                while child.isRunning, !Task.isCancelled {
                    try? await Task.sleep(nanoseconds: 100_000_000)
                }
                childExited()
            }
        } else {
            mappings.stopWorkerAccess()
        }
    }

    private func consume(_ data: Data) {
        guard !stopping else { return }
        lineBuffer.append(data)
        while let newline = lineBuffer.firstIndex(of: 0x0A) {
            let line = Data(lineBuffer[..<newline])
            lineBuffer.removeSubrange(...newline)
            guard line.count <= Self.maxFrameBytes,
                  let frame = try? JSONSerialization.jsonObject(with: line) as? [String: Any] else {
                stop()
                return
            }
            Task { @MainActor [weak self] in await self?.handle(frame) }
        }
        if lineBuffer.count > Self.maxFrameBytes { stop() }
    }

    private func handle(_ frame: [String: Any]) async {
        guard !stopping,
              frame["type"] as? String == "rpc",
              let rawID = frame["id"] as? NSNumber,
              CFGetTypeID(rawID) != CFBooleanGetTypeID(),
              rawID.intValue > 0,
              let method = frame["method"] as? String,
              Self.allowedMethods.contains(method),
              let params = frame["params"] as? [String: Any],
              self.client != nil, transport.isOpen else {
            stop()
            return
        }
        let id = rawID.intValue
        do {
            let result = try await transport.request(method, params)
            guard !stopping else { return }
            try write(["type": "reply", "id": id, "ok": true, "result": result])
        } catch let error as CoreError {
            guard !stopping else { return }
            let code: String
            if case .remote(let c, _) = error { code = c } else { code = "offline" }
            NSLog("Mac task request failed: %@", code)
            try? write(["type": "reply", "id": id, "ok": false,
                        "error": ["code": code, "message": error.localizedDescription]])
        } catch {
            guard !stopping else { return }
            NSLog("Mac task connection failed: %@", String(describing: error))
            try? write(["type": "reply", "id": id, "ok": false,
                        "error": ["code": "offline", "message": L("连接已断开")]])
        }
    }

    private func write(_ frame: [String: Any]) throws {
        guard let input else { throw CoreError.bad(L("任务已中断。")) }
        let data = try JSONSerialization.data(withJSONObject: frame, options: [.sortedKeys])
        guard data.count <= Self.maxFrameBytes else { throw CoreError.bad(L("数据量太大，请减少内容后重试。")) }
        var line = data
        line.append(0x0A)
        try input.write(contentsOf: line)
    }

    private func childExited() {
        guard !exitNotified else { return }
        exitNotified = true
        stopping = true
        output?.readabilityHandler = nil
        try? input?.close()
        input = nil
        output = nil
        process = nil
        mappings.stopWorkerAccess()
        shutdownTask?.cancel()
        shutdownTask = nil
        onExit()
    }
}
