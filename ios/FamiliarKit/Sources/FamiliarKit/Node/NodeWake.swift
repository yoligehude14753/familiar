// App 不在前台时也要连一下 Core（点通知按钮、快捷指令、后台刷新、位置变化）：借 App 本体的连接循环，连上用完再断。
// App 启动时设 open / close / isActive（ios/Familiar/Node/NodeSetup.swift 接到 AppModel.foreground / background）。
// 当前连接从 NodeHost.attached 拿：本身是一个没有命令的模块，NodeHost.shared.add(NodeWake.shared)。
import Foundation

@MainActor
final class NodeWake: NodeCapability {
    static let shared = NodeWake()

    /// 开始连（App 在后台时也连）；close：断开；isActive：App 在前台（前台的连接归 App 管，用完不断）
    var open: (() -> Void)?
    var close: (() -> Void)?
    var isActive: () -> Bool = { true }

    private(set) var link: CoreLink?
    private var waiters: [UUID: CheckedContinuation<CoreLink?, Never>] = [:]
    private var holds = 0
    private var opened = false

    var commands: [[String: Any]] { [] }
    func invoke(_ command: String, params: [String: Any]) async throws -> [String: Any] { throw NodeError.unsupported(command) }

    func attached(_ l: CoreLink) {
        link = l
        let w = waiters
        waiters = [:]
        for c in w.values { c.resume(returning: l) }
    }

    func detached() { link = nil }

    var current: CoreLink? { link.flatMap { $0.isOpen ? $0 : nil } }

    /// 拿一条连上的连接做事；没有就请 App 连，最多等 timeout 秒。是这里叫醒的、用完时 App 仍在后台，就断开
    func with<T>(timeout: TimeInterval = 15, _ body: (CoreLink) async throws -> T) async throws -> T {
        holds += 1
        defer {
            holds -= 1
            if holds == 0, opened {
                opened = false
                if !isActive() { close?() }
            }
        }
        if let l = current { return try await body(l) }
        if !isActive() { opened = true }
        open?()
        guard let l = await wait(timeout) else { throw NodeError(code: "offline", message: "连不上你的 Familiar") }
        return try await body(l)
    }

    func wait(_ timeout: TimeInterval) async -> CoreLink? {
        if let l = current { return l }
        let id = UUID()
        return await withCheckedContinuation { c in
            waiters[id] = c
            Task { @MainActor [weak self] in
                try? await Task.sleep(nanoseconds: UInt64(max(0, timeout) * 1_000_000_000))
                self?.waiters.removeValue(forKey: id)?.resume(returning: nil)
            }
        }
    }
}

/// 点通知要打开的页面：网页加载好以后由 WebContainer 设 handler；之前点的先存着，设上时补走
@MainActor
final class NodeRoute {
    static let shared = NodeRoute()
    private(set) var pending: String?

    var handler: ((String) -> Void)? {
        didSet { if let h = handler, let p = pending { pending = nil; h(p) } }
    }

    func open(_ hash: String) {
        if let h = handler { h(hash) } else { pending = hash }
    }
}
