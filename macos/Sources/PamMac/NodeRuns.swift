import Darwin
import Foundation

/// Core 发来的一条 invoke 在本机的运行（proto/CONTRACT.md「节点调用」）：Core 发 invoke.cancel 或超过执行时限（等确认框的时间不算）时
/// 停掉它的 Task 和起的子进程（连子孙进程一起）；阶段（confirming / running）和新输出经 client.invoke.progress 报回。
final class InvokeRun: @unchecked Sendable {
    let id: String
    private let limit: TimeInterval?
    private let report: @Sendable ([String: Any]) -> Void
    private let lock = NSLock()
    private var procs: [Process] = []
    private var stopped = false
    private var started = Date()
    private var paused: TimeInterval = 0
    private var confirmingSince: Date?
    private var pendingOut = Data()
    private var flushQueued = false

    init(id: String, limit: TimeInterval?, report: @escaping @Sendable ([String: Any]) -> Void) {
        self.id = id
        self.limit = limit
        self.report = report
    }

    var isStopped: Bool { lock.withLock { stopped } }

    /// 执行时限还剩几秒；在等确认时不走（nil = 没有时限）
    var remaining: TimeInterval? {
        guard let limit else { return nil }
        return lock.withLock {
            let now = Date()
            let held = paused + (confirmingSince.map { now.timeIntervalSince($0) } ?? 0)
            return limit - (now.timeIntervalSince(started) - held)
        }
    }

    func phase(_ p: String) {
        lock.withLock {
            if p == "confirming", confirmingSince == nil { confirmingSince = Date() }
            if p == "running", let c = confirmingSince { paused += Date().timeIntervalSince(c); confirmingSince = nil }
        }
        if !isStopped { report(["phase": p]) }
    }

    /// 子进程起来了：记下，停的时候一起杀；已经停了就立刻杀
    func adopt(_ p: Process) {
        let late = lock.withLock { () -> Bool in
            if stopped { return true }
            procs.append(p)
            return false
        }
        if late { Self.killTree(p.processIdentifier) }
    }

    func release(_ p: Process) { lock.withLock { procs.removeAll { $0 === p } } }

    func stop() {
        let ps = lock.withLock { () -> [Process] in
            stopped = true
            defer { procs = [] }
            return procs
        }
        ps.forEach { Self.killTree($0.processIdentifier) }
    }

    /// 子进程的新输出：攒着，最多每秒报一次（不在 UTF-8 字符中间切开）
    func output(_ d: Data) {
        let schedule = lock.withLock { () -> Bool in
            pendingOut.append(d)
            if pendingOut.count > 64_000 { pendingOut = pendingOut.suffix(64_000) }
            if flushQueued { return false }
            flushQueued = true
            return true
        }
        if schedule { DispatchQueue.global().asyncAfter(deadline: .now() + 1) { self.flush() } }
    }

    private func flush() {
        let d = lock.withLock { () -> Data in
            let cut = Self.utf8Cut(pendingOut)
            let out = pendingOut.prefix(cut)
            pendingOut = pendingOut.suffix(from: pendingOut.startIndex + cut)
            flushQueued = !pendingOut.isEmpty
            return Data(out)
        }
        if flushQueued { DispatchQueue.global().asyncAfter(deadline: .now() + 1) { self.flush() } }
        if !d.isEmpty, !isStopped { report(["output": String(decoding: d, as: UTF8.self)]) }
    }

    /// 最长的不以半个 UTF-8 字符结尾的前缀长度
    static func utf8Cut(_ d: Data) -> Int {
        let b = [UInt8](d.suffix(4))
        var i = b.count - 1
        while i >= 0, b[i] & 0xC0 == 0x80 { i -= 1 }
        guard i >= 0 else { return d.count }
        let lead = b[i], need = lead >= 0xF0 ? 4 : lead >= 0xE0 ? 3 : lead >= 0xC0 ? 2 : 1
        return b.count - i >= need ? d.count : d.count - (b.count - i)
    }

    /// 杀掉进程和它派出的所有子孙进程（zsh -lc 派出的命令不在同一个进程组里，只杀 shell 会留下后台在跑的）
    static func killTree(_ pid: pid_t) {
        guard pid > 0 else { return }
        var all: [pid_t] = [], todo = [pid]
        while let p = todo.popLast() {
            all.append(p)
            todo += children(p)
        }
        for p in all { Darwin.kill(p, SIGKILL) }
    }

    private static func children(_ pid: pid_t) -> [pid_t] {
        let n = proc_listchildpids(pid, nil, 0)
        guard n > 0 else { return [] }
        var buf = [pid_t](repeating: 0, count: Int(n) + 16)
        let got = buf.withUnsafeMutableBytes { proc_listchildpids(pid, $0.baseAddress, Int32($0.count)) }
        return buf.prefix(Int(max(0, min(got, Int32(buf.count))))).filter { $0 > 0 }
    }
}

enum InvokeContext {
    /// 当前这条命令的运行：exec 起的子进程挂到它上面，确认框按它报阶段
    @TaskLocal static var run: InvokeRun?
}

/// 本机在跑的 invoke：按 id 停；结果没送出去（发结果时连接已经断了）就留着，同一个 Core 重新连上、node.register 之后补交。
@MainActor
final class NodeRuns {
    static let shared = NodeRuns()

    private struct Weak { weak var c: CoreClient? }
    private var runs: [String: (run: InvokeRun, task: Task<Void, Never>, core: String)] = [:]
    private var outbox: [String: (core: String, payload: [String: Any], at: Date)] = [:]
    private var clients: [String: Weak] = [:]  // core_id -> 最近一条注册好节点的连接
    private static let keep: TimeInterval = 35 * 60  // 比 Core 后台命令的上限多留几分钟

    func start(_ id: String, _ cmd: String, _ params: [String: Any], timeoutMs: Int?, from c: CoreClient) {
        guard runs[id] == nil else { return }  // 同一条重发：不重跑
        let core = c.coreID
        let run = InvokeRun(id: id, limit: timeoutMs.map { Double($0) / 1000 }) { p in
            Task { @MainActor in NodeRuns.shared.progress(core, id, p) }
        }
        weak var origin = c
        let task = Task {
            // 改应用界面的 computer.* 命令：被操作的窗口挂遮罩和「正在使用 · 停止」（T-133）；窗口归别的对话就不做
            if let no = OperateBanner.shared.enter(id, cmd, params, core: origin) { await self.done(core, id, no, origin); return }
            let r = await InvokeContext.$run.withValue(run) { await NodeCommands.run(cmd, params) }
            OperateBanner.shared.leave(id, cmd, params)
            await self.done(core, id, r, origin)
        }
        runs[id] = (run, task, core)
        if timeoutMs != nil { watch(id, run) }
    }

    func cancel(_ id: String) {
        guard let r = runs.removeValue(forKey: id) else { return }
        r.run.stop()
        r.task.cancel()
    }

    /// 用户在本机停下（OperateBanner.stop）：当场掐掉这条命令，并把结果（stopped）交给 Core，让它结束这一轮；
    /// 送不到就留在 outbox，连回来补交。之后任务自己跑完的 done 因为 runs 里已经没有它，不会再交第二次
    func abort(_ id: String, with r: InvokeResult) {
        guard let entry = runs.removeValue(forKey: id) else { return }
        entry.run.stop()
        entry.task.cancel()
        let p: [String: Any] = ["invoke_id": id, "ok": false, "error": ["code": r.code, "message": r.message]]
        Task {
            if await self.send(entry.core, p, nil) { return }
            self.outbox[id] = (entry.core, p, Date())
        }
    }

    /// 这条连接上 node.register 成功：之后这个 Core 的进度和结果走它，先补交留着的结果和没发出去的停止
    func attached(_ c: CoreClient) {
        OperateBanner.shared.attached(c)
        clients[c.coreID] = Weak(c: c)
        let now = Date()
        outbox = outbox.filter { now.timeIntervalSince($0.value.at) < Self.keep }
        for (id, o) in outbox where o.core == c.coreID {
            Task {
                if await self.send(o.core, o.payload, c) { self.outbox.removeValue(forKey: id) }
            }
        }
    }

    /// 执行时限到了（等确认的时间不算）：自己停，不等 Core 发 invoke.cancel
    private func watch(_ id: String, _ run: InvokeRun) {
        Task { [weak self] in
            while let left = run.remaining, !run.isStopped {
                if left <= 0 { self?.cancel(id); return }
                try? await Task.sleep(nanoseconds: UInt64(min(left, 1) * 1_000_000_000))
                guard self?.runs[id] != nil else { return }
            }
        }
    }

    private func done(_ core: String, _ id: String, _ r: InvokeResult, _ origin: CoreClient?) async {
        guard let entry = runs.removeValue(forKey: id), !entry.run.isStopped else { return }  // 被停了：Core 已经不等它
        var p: [String: Any] = ["invoke_id": id, "ok": r.ok]
        if r.ok { p["result"] = r.result } else { p["error"] = ["code": r.code, "message": r.message] }
        if await send(core, p, origin) { return }
        outbox[id] = (core, p, Date())
    }

    /// 送到了（或 Core 明确说不等了）回 true；连接断了、没有可用连接回 false
    private func send(_ core: String, _ p: [String: Any], _ origin: CoreClient?) async -> Bool {
        guard let c = origin?.isOpen == true ? origin : clients[core]?.c, c.isOpen else { return false }
        do {
            _ = try await c.request("client.invoke.result", p, timeout: 120)  // 结果可能有 1 MB（fs.read 一段），慢线路上多给点时间；超时留在 outbox 连回来再交
            return true
        } catch CoreError.remote {
            return true
        } catch {
            return false
        }
    }

    private func progress(_ core: String, _ id: String, _ p: [String: Any]) {
        guard runs[id] != nil, let c = clients[core]?.c, c.isOpen else { return }
        var q = p
        q["invoke_id"] = id
        Task { _ = try? await c.request("client.invoke.progress", q) }
    }
}
