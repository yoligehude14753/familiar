// macOS 作为 Agent Computer 的 DSH worker：认证和 Worker RPC 复用当前 CoreClient，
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

    /// 执行设备上报的并发：环境变量显式指定优先，否则按本机 CPU 核数的一半派生；校验到 1..4096（真实 GPU 的 max_num_seqs 可更大）。
    static func maxConcurrency() -> Int {
        let raw = ProcessInfo.processInfo.environment["PAM_MAC_WORKER_MAX_CONCURRENCY"]?
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let requested = raw.flatMap { Int($0) }
            ?? max(1, ProcessInfo.processInfo.activeProcessorCount / 2)
        return min(4096, max(1, requested))
    }

    init(client: CoreClient, transport: ShellTransportBridge, onExit: @escaping () -> Void) {
        self.client = client
        self.transport = transport
        self.onExit = onExit
    }

    func start() throws {
        let fm = FileManager.default
        let home = fm.homeDirectoryForCurrentUser
        let dsh = home.appendingPathComponent(".local/bin/dsh")
        guard fm.isExecutableFile(atPath: dsh.path),
              let runtime = IngestHub.agentWorkerRuntime(),
              fm.isReadableFile(atPath: runtime.coreSrc.appendingPathComponent(
                "pam/tools/subagent/agent_worker_client.py"
              ).path) else {
            throw CoreError.bad("DSH worker runtime unavailable")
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
            "PATH": [
                dsh.deletingLastPathComponent().path,
                "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin",
            ].joined(separator: ":"),
            "PYTHONPATH": runtime.coreSrc.path + ":" + runtime.diarySrc.path,
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
            "TMPDIR": NSTemporaryDirectory(),
            "LANG": "en_US.UTF-8",
            "LC_ALL": "en_US.UTF-8",
        ]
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
            try write([
                "type": "start",
                "worker_id": Store.nodeID,
                "dsh_command": [dsh.path],
                "workspace": workspace.path,
                "project_roots": projectRoots,
                "max_concurrency": Self.maxConcurrency(),
            ])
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
            let message: String
            switch error {
            case .remote(let c, let m): code = c; message = m
            default: code = "offline"; message = error.localizedDescription
            }
            try? write(["type": "reply", "id": id, "ok": false,
                        "error": ["code": code, "message": message]])
        } catch {
            guard !stopping else { return }
            try? write(["type": "reply", "id": id, "ok": false,
                        "error": ["code": "offline", "message": "主机连接已断开"]])
        }
    }

    private func write(_ frame: [String: Any]) throws {
        guard let input else { throw CoreError.bad("DSH worker pipe closed") }
        let data = try JSONSerialization.data(withJSONObject: frame, options: [.sortedKeys])
        guard data.count <= Self.maxFrameBytes else { throw CoreError.bad("DSH worker frame too large") }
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
