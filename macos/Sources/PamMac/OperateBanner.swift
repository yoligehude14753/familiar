// Familiar 在后台操作 Mac 上的应用时的原生提示（T-133，docs/design/mac-operate.md）：被操作的窗口盖一层遮罩，
// 顶上一条「Familiar 正在使用 {App 名} · 停止」；点停止或按 Esc 就掐掉在跑的命令（回 stopped）并停这一轮（Core chat.cancel），
// 不设拒绝期：Core 那边这一轮已经结束，之后再来的操作是新一轮。
// 不问、只提示（DEC-26）；同一个窗口同一时间只给一段对话。整屏接管另做，不在这里。
// 遮罩和提示条不进截图（sharingType = .none）；Familiar 自己点下去的那一下遮罩和提示条放行鼠标，平时遮罩挡住用户的点击、提示条提醒先停止。
// 判定规则在 OperateLease.swift（纯逻辑），这里只画、只接线。NodeRuns.start 在每条命令前后调 enter / leave。
import AppKit

@MainActor
final class OperateBanner {
    static let shared = OperateBanner()

    private struct CoreRef { weak var c: CoreClient?; let id: String }
    /// 唯一状态源：谁占着哪个窗口、上面还有哪些命令在跑。遮罩只按它画（sync），不另记一份
    private var lease = OperateLease()
    private var overlays: [UInt32: OperateOverlay] = [:]
    private var cores: [String: CoreRef] = [:]  // 对话 id -> 发命令来的连接（停的时候从它发 chat.cancel）；空会话不记
    /// 停止时连接不在、chat.cancel 没发出去的：core_id -> 对话 id；这台 Core 重新注册节点时补发（attached）
    private var pendingCancels: [String: Set<String>] = [:]
    private var monitors: [Any] = []
    private var ticker: Timer?

    /// 命令开始前：不是改界面的命令、找不到窗口都照常做（回 nil）；这个窗口归别的对话 → 回 busy
    func enter(_ id: String, _ cmd: String, _ p: [String: Any], core: CoreClient?) -> InvokeResult? {
        guard OperateLease.operating(cmd), let w = target(cmd, p) else { return nil }
        let key = OperateLease.session(p)
        switch lease.claim(w, session: key, run: id, now: Date()) {
        case .busy(let app): return .fail("busy", L("%@ 正被另一段对话使用，等它停下再试。", app))
        case .ok: break
        }
        if !key.isEmpty { cores[key] = CoreRef(c: core, id: core?.coreID ?? "") }
        sync()
        arm()
        return nil
    }

    static var stoppedResult: InvokeResult { .fail("stopped", L("用户在这台 Mac 上停下了 %@ 的操作，不要再接着操作。", productName)) }

    /// 命令做完：从租约上划掉；窗口可能挪了（切到应用、拖动），跟着挪
    func leave(_ id: String, _ cmd: String, _ p: [String: Any]) {
        guard let wid = lease.window(running: id) else { return }
        lease.finish(id, window: Self.windows().first { $0.id == wid }, now: Date())
        sync()
    }

    /// 停止的唯一入口（提示条按钮、Esc 都走这里）：这段对话占着的窗口都收起、上面在跑的命令当场掐掉，
    /// Core 那边这一轮也停（chat.cancel）；连接不在时记下，连回来补发。
    /// 空会话（没有对话 id）只掐当前在跑的命令：Core 收到 stopped 自己收尾，不发 chat.cancel，也不挡这台 Core 之后的操作
    func stop(session key: String) {
        let r = lease.stop(session: key)
        for run in r.runs { NodeRuns.shared.abort(run, with: Self.stoppedResult) }
        if let ref = cores.removeValue(forKey: key), !key.isEmpty {
            if let c = ref.c, c.isOpen {
                Task { _ = try? await c.request("chat.cancel", ["session_id": key]) }
            } else if !ref.id.isEmpty {
                pendingCancels[ref.id, default: []].insert(key)
            }
        }
        NSLog("operate: 用户停下了对话 \(key)（窗口 \(r.released)，掐掉 \(r.runs.count) 条命令）")
        sync()
        disarmIfIdle()
    }

    /// 这台 Core 的节点重新注册上了：补发停止时没发出去的 chat.cancel
    func attached(_ c: CoreClient) {
        guard let sessions = pendingCancels.removeValue(forKey: c.coreID) else { return }
        for s in sessions { Task { _ = try? await c.request("chat.cancel", ["session_id": s]) } }
    }

    private func stop(window id: UInt32) {
        guard let key = lease.holds[id]?.session else { return }
        stop(session: key)
    }

    /// Esc：停下 Familiar 在这台 Mac 上正在用的所有对话
    private func stopAll() {
        for key in Set(lease.holds.values.map(\.session)) { stop(session: key) }
    }

    /// 遮罩跟租约对齐：租约里没有的收起，有的补上、挪到窗口当前位置；上面有命令在跑就放行鼠标（Familiar 自己在点），否则挡住用户
    private func sync() {
        for id in overlays.keys where lease.holds[id] == nil { overlays.removeValue(forKey: id)?.close() }
        for (id, hold) in lease.holds {
            let overlay: OperateOverlay
            if let existing = overlays[id] {
                overlay = existing
            } else {
                overlay = OperateOverlay(hold.window, onStop: { [weak self] in self?.stop(window: id) })
                overlays[id] = overlay
            }
            overlay.place(hold.window)
            overlay.passThrough(!hold.runs.isEmpty)
            overlay.show()
        }
    }

    // MARK: - 找窗口

    private func target(_ cmd: String, _ p: [String: Any]) -> OpWindow? {
        let list = Self.windows()
        let own = ProcessInfo.processInfo.processIdentifier
        switch cmd {
        case "computer.window.focus":
            guard let name = p["app"] as? String, let app = ScreenReader.runningApp(named: name) else { return nil }
            return OperateLease.window(of: app.processIdentifier, in: list).flatMap { $0.pid == own ? nil : $0 }
        case "computer.type", "computer.key":
            guard let app = NSWorkspace.shared.frontmostApplication, app.processIdentifier != own else { return nil }
            return OperateLease.window(of: app.processIdentifier, in: list)
        default:
            let x = NodeCommands.num(p["x"] ?? p["x1"]), y = NodeCommands.num(p["y"] ?? p["y1"])
            guard let x, let y else { return nil }
            return OperateLease.window(at: CGPoint(x: x, y: y), in: list, own: own)
        }
    }

    /// 屏上的普通窗口（层 0），前面的在上面
    static func windows() -> [OpWindow] {
        guard let infos = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] else { return [] }
        return infos.compactMap { i in
            guard (i[kCGWindowLayer as String] as? Int ?? 0) == 0, let id = i[kCGWindowNumber as String] as? Int,
                  let b = i[kCGWindowBounds as String] as? [String: CGFloat] else { return nil }
            return OpWindow(id: UInt32(id), pid: Int32(i[kCGWindowOwnerPID as String] as? Int ?? 0), app: i[kCGWindowOwnerName as String] as? String ?? "",
                            bounds: CGRect(x: b["X"] ?? 0, y: b["Y"] ?? 0, width: b["Width"] ?? 0, height: b["Height"] ?? 0))
        }
    }

    // MARK: - Esc 与收起

    private func arm() {
        guard monitors.isEmpty else { return }
        let esc: (NSEvent) -> Bool = { e in
            e.keyCode == 53 && e.cgEvent?.getIntegerValueField(.eventSourceUserData) != OperateLease.marker  // 自己发的 Esc 不算
        }
        if let g = NSEvent.addGlobalMonitorForEvents(matching: .keyDown, handler: { e in
            if esc(e) { Task { @MainActor in OperateBanner.shared.stopAll() } }
        }) { monitors.append(g) }
        if let l = NSEvent.addLocalMonitorForEvents(matching: .keyDown, handler: { e in
            guard esc(e) else { return e }
            Task { @MainActor in OperateBanner.shared.stopAll() }
            return nil
        }) { monitors.append(l) }
        ticker = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { _ in
            Task { @MainActor in OperateBanner.shared.tick() }
        }
    }

    private func tick() {
        lease.expire(Date())
        sync()
        disarmIfIdle()
    }

    private func disarmIfIdle() {
        guard lease.holds.isEmpty else { return }
        monitors.forEach(NSEvent.removeMonitor)
        monitors = []
        ticker?.invalidate()
        ticker = nil
    }
}

/// 一个被操作窗口上的遮罩 + 提示条
@MainActor
private final class OperateOverlay {
    private let mask: NSPanel
    private let bar: NSPanel
    private let label = NSTextField(labelWithString: "")
    private let stopButton: NSButton
    private var app = ""
    private var flash: DispatchWorkItem?

    init(_ w: OpWindow, onStop: @escaping () -> Void) {
        mask = Self.panel(level: .floating)
        bar = Self.panel(level: NSWindow.Level(rawValue: NSWindow.Level.floating.rawValue + 1))
        stopButton = NSButton(title: L("停止"), target: nil, action: nil)
        let shade = MaskView()
        shade.wantsLayer = true
        shade.layer?.backgroundColor = NSColor.black.withAlphaComponent(0.10).cgColor
        shade.layer?.borderColor = NSColor(StateColor.honey).cgColor
        shade.layer?.borderWidth = 2
        shade.layer?.cornerRadius = 10
        mask.contentView = shade

        let fx = NSView()
        fx.wantsLayer = true
        fx.layer?.backgroundColor = NSColor(StateColor.bgPrimary).cgColor
        fx.layer?.cornerRadius = 12
        fx.layer?.masksToBounds = true
        label.font = .systemFont(ofSize: 13, weight: .medium)
        label.textColor = NSColor(StateColor.textPrimary)
        label.lineBreakMode = .byTruncatingTail
        let dot = NSTextField(labelWithString: "·")
        dot.textColor = NSColor(StateColor.textSecondary)
        stopButton.bezelStyle = .rounded
        stopButton.controlSize = .small
        stopButton.setAccessibilityLabel(L("停止 %@ 的操作", productName))
        let row = NSStackView(views: [label, dot, stopButton])
        row.orientation = .horizontal
        row.spacing = 8
        row.edgeInsets = NSEdgeInsets(top: 6, left: 14, bottom: 6, right: 8)
        row.translatesAutoresizingMaskIntoConstraints = false
        fx.addSubview(row)
        NSLayoutConstraint.activate([row.leadingAnchor.constraint(equalTo: fx.leadingAnchor), row.trailingAnchor.constraint(equalTo: fx.trailingAnchor),
                                     row.topAnchor.constraint(equalTo: fx.topAnchor), row.bottomAnchor.constraint(equalTo: fx.bottomAnchor)])
        bar.contentView = fx

        let tap = StopTarget(onStop)
        stopButton.target = tap
        stopButton.action = #selector(StopTarget.fire)
        objc_setAssociatedObject(stopButton, &StopTarget.key, tap, .OBJC_ASSOCIATION_RETAIN)
        shade.onClick = { [weak self] in self?.blocked() }
        app = w.app
        setText(L("%@ 正在使用 %@", productName, w.app))
    }

    /// 窗口位置（CGEvent 全局坐标，左上角原点）换成 AppKit 坐标（主屏左下角原点）放遮罩，提示条贴在窗口顶部居中
    func place(_ w: OpWindow) {
        if w.app != app { app = w.app; setText(L("%@ 正在使用 %@", productName, w.app)) }
        let h = NSScreen.screens.first?.frame.height ?? w.bounds.maxY
        let r = NSRect(x: w.bounds.minX, y: h - w.bounds.maxY, width: w.bounds.width, height: w.bounds.height)
        mask.setFrame(r, display: true)
        let size = bar.contentView?.fittingSize ?? NSSize(width: 280, height: 34)
        let bw = min(size.width, max(160, r.width - 24))
        bar.setFrame(NSRect(x: r.midX - bw / 2, y: r.maxY - size.height - 10, width: bw, height: size.height), display: true)
    }

    /// Familiar 自己点下去的时候放行鼠标（不然点到的是遮罩），点完恢复挡住用户
    func passThrough(_ on: Bool) {
        mask.ignoresMouseEvents = on
        bar.ignoresMouseEvents = on
    }

    func show() {
        mask.orderFrontRegardless()
        bar.orderFrontRegardless()
    }

    func close() {
        flash?.cancel()
        mask.orderOut(nil)
        bar.orderOut(nil)
    }

    /// 用户点了被挡住的窗口：提示条换一句「要自己用，先点停止」，几秒后换回来
    private func blocked() {
        setText(L("%@ 正在使用 %@，要自己用先点停止", productName, app))
        flash?.cancel()
        let back = DispatchWorkItem { [weak self] in
            guard let self else { return }
            self.setText(L("%@ 正在使用 %@", productName, self.app))
        }
        flash = back
        DispatchQueue.main.asyncAfter(deadline: .now() + 2.5, execute: back)
    }

    private func setText(_ s: String) {
        label.stringValue = s
        guard let cv = bar.contentView, mask.isVisible || bar.isVisible else { return }
        let size = cv.fittingSize
        var f = bar.frame
        f.origin.x = f.midX - size.width / 2
        f.size.width = size.width
        bar.setFrame(f, display: true)
    }

    private static func panel(level: NSWindow.Level) -> NSPanel {
        let p = NSPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        p.isOpaque = false
        p.backgroundColor = .clear
        p.hasShadow = false
        p.level = level
        p.isFloatingPanel = true
        p.hidesOnDeactivate = false
        p.becomesKeyOnlyIfNeeded = true
        p.isReleasedWhenClosed = false
        p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle, .stationary]
        p.sharingType = .none  // 不进截图：模型看到的是应用本身
        return p
    }
}

/// 遮罩：吃掉用户的点击和滚动，告诉提示条闪一下
private final class MaskView: NSView {
    var onClick: (() -> Void)?
    override func mouseDown(with event: NSEvent) { onClick?() }
    override func rightMouseDown(with event: NSEvent) { onClick?() }
    override func scrollWheel(with event: NSEvent) {}
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
}

private final class StopTarget: NSObject {
    static var key: UInt8 = 0
    let fn: () -> Void
    init(_ fn: @escaping () -> Void) { self.fn = fn }
    @objc func fire() { fn() }
}
