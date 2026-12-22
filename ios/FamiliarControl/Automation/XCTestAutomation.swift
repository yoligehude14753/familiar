// Adapted from Poki <https://github.com/JosssphZhou/poki> @ 291a904c42930b7b6a5efd3e92235ce97ca07349:
// native/ios-app/Poki/Runtime/InProcessWDA.swift (one queue for actions and reads, screenshots beside it, a wedged
// request's queue replaced, touches moved by the viewport, typing timeouts), native/ios-app/Poki/App/AppModel.swift
// (idle stand-by, the passcode wait after 5 s), native/ios/PokiCore/Sources/PokiCore/Computer.swift and Actions.swift
// (what a read lists, text from the picture, typing in at most 4 bursts).
// Copyright (c) 2026 Joseph Zhou and contributors. Licensed under AGPL-3.0-only; see THIRD_PARTY_NOTICES.md.
// Familiar 的改动：WDA 请求表换成 PhoneAutomation 的方法，直接回 ActionOutcome / ScreenReading；空闲时默认关会话
// （Poki 默认只关自动化模式）；开会话前先查方法签名（AutomationPreflight）；锁屏时动作不发。
import CoreGraphics
import Foundation
import UIKit

final class XCTestAutomation: PhoneAutomation, @unchecked Sendable {
    let backend = AutomationBackend.xctest
    private let native = PKInProcess.shared()
    private let idleAction: IdleAction
    private let osVersion: String
    /// 截图不排在读树后面（同 WDA）
    private let pictures = DispatchQueue(label: "dev.yoli.pam.control.automation.picture", qos: .userInitiated)
    private let numberingLock = NSLock()
    private let numbering = ScreenNumbering()

    private let lock = NSLock()
    // 以下在 lock 里读写
    /// 动作和读树一个一个来。一个请求卡住超过 `wedged` 秒（App 主线程卡死时读树），之后的调用换一条新队列，卡住的那个让它自己结束。
    private var queue = XCTestAutomation.makeQueue()
    private var inFlightSince: Double?
    private var gate = OpenGate()
    private var idle: IdleClock
    private var humanize: Humanize
    private var state: AutomationState = .closed
    private var automationMode = false
    private var lasting: AutomationUnavailable?
    private var preflighted = false
    private var openingToken: UUID?
    private var waitedForPasscode = false
    private var listeners: [UUID: AsyncStream<AutomationStatus>.Continuation] = [:]
    private var screenPoints: CGSize?
    private var timer: DispatchSourceTimer?

    static let wedged: Double = 20
    static let maxTypingBursts = 4

    init(humanize: Bool = true, idleSeconds: Double = 60, idleAction: IdleAction = .closeSession) {
        self.humanize = Humanize(enabled: humanize)
        idle = IdleClock(idleSeconds: idleSeconds)
        self.idleAction = idleAction
        let os = ProcessInfo.processInfo.operatingSystemVersion
        osVersion = "\(os.majorVersion).\(os.minorVersion)"
        if idleSeconds > 0 {
            let t = DispatchSource.makeTimerSource(queue: .global(qos: .utility))
            t.schedule(deadline: .now() + 5, repeating: 5, leeway: .seconds(1))
            t.setEventHandler { [weak self] in self?.checkIdle() }
            t.resume()
            timer = t
        }
    }

    deinit { timer?.cancel() }

    private static func makeQueue() -> DispatchQueue { DispatchQueue(label: "dev.yoli.pam.control.automation", qos: .userInitiated) }
    private static func uptime() -> Double { ProcessInfo.processInfo.systemUptime }
    private static func ms(since t: Double) -> Int { Int(((uptime() - t) * 1000).rounded()) }

    // MARK: 会话

    func status() async -> AutomationStatus { currentStatus() }

    func prepare() async -> AutomationStatus {
        _ = await run { [self] in ensureOpen() }
        return currentStatus()
    }

    func close() async {
        await run { [self] in
            let closed = native.close()
            NSLog("FamiliarInProcess: closed (%@)", String(describing: closed))
            lock.withLock { state = .closed; automationMode = false }
        }
        emit()
    }

    func setAutomationMode(_ on: Bool) async -> AutomationStatus {
        if on { return await prepare() }
        await run { [self] in
            let paused = native.pauseAutomation()
            if paused["paused"] as? Bool == true { lock.withLock { automationMode = false } }
            NSLog("FamiliarInProcess: automation mode off: %@", String(describing: paused))
        }
        emit()
        return currentStatus()
    }

    func appInFront(_ inFront: Bool) { lock.withLock { gate.inFront = inFront } }

    func allowPasscodePromptAgain() {
        let changed: Bool = lock.withLock {
            gate.declined = false
            guard state == .unavailable(.passcodeDeclined) else { return false }
            state = .closed
            return true
        }
        if changed { emit() }
    }

    var events: AsyncStream<AutomationStatus> {
        let id = UUID()
        return AsyncStream { continuation in
            lock.withLock { listeners[id] = continuation }
            continuation.yield(currentStatus())
            continuation.onTermination = { [weak self] _ in self?.lock.withLock { _ = self?.listeners.removeValue(forKey: id) } }
        }
    }

    private func currentStatus() -> AutomationStatus {
        let (state, mode) = lock.withLock { (self.state, automationMode) }
        return AutomationStatus(backend: .xctest, state: state, screenLocked: native.screenLocked(), automationMode: mode,
                                developerImageMounted: PKInProcess.developerImageMounted(), osVersion: osVersion)
    }

    private func emit() {
        let status = currentStatus()
        let targets = lock.withLock { Array(listeners.values) }
        for c in targets { c.yield(status) }
    }

    private func setState(_ s: AutomationState, mode: Bool? = nil) {
        let changed: Bool = lock.withLock {
            let before = (state, automationMode)
            state = s
            if let mode { automationMode = mode }
            return before != (state, automationMode)
        }
        if changed { emit() }
    }

    /// 在队列上调：会话开着就复用（几毫秒），没开就过闸门开一个。nil：开好了。
    private func ensureOpen() -> AutomationUnavailable? {
        if let lasting = lock.withLock({ lasting }) { return lasting }
        guard PKInProcess.developerImageMounted() else {
            setState(.unavailable(.developerImageMissing), mode: false)
            return .developerImageMissing
        }
        if !lock.withLock({ preflighted }) {
            if let code = native.loadLibraries() {
                let reason = PrepareFailure.classify(code: code, detail: "", domainKnown: true)
                setState(.unavailable(reason), mode: false)
                return reason
            }
            let mismatches = AutomationPreflight.mismatches()
            lock.withLock { preflighted = true }
            if !mismatches.isEmpty {
                NSLog("FamiliarInProcess: private API does not match this iOS: %@", mismatches.joined(separator: "; "))
                let reason = AutomationUnavailable.apiMismatch(mismatches)
                lock.withLock { lasting = reason }
                setState(.unavailable(reason), mode: false)
                return reason
            }
        }
        if let refusal = lock.withLock({ gate.begin() }) {
            let reason = PrepareFailure.classify(code: refusal, detail: "", domainKnown: true)
            setState(.unavailable(reason))
            return reason
        }
        let token = UUID()
        let wasReady: Bool = lock.withLock {
            openingToken = token
            waitedForPasscode = false
            return state.isReady && automationMode
        }
        if !wasReady { setState(.opening) }
        DispatchQueue.global().asyncAfter(deadline: .now() + OpenGate.passcodeAfter) { [weak self] in
            guard let self else { return }
            let waiting: Bool = self.lock.withLock {
                guard self.openingToken == token else { return false }
                self.waitedForPasscode = true
                return true
            }
            if waiting { self.setState(.waitingForPasscode) }
        }
        let result = native.prepare()
        let waited: Bool = lock.withLock {
            openingToken = nil
            return waitedForPasscode
        }
        if result["ok"] as? Bool == true {
            let generation = (result["generation"] as? NSNumber)?.uint64Value ?? native.generation()
            lock.withLock { gate.finish(ok: true, passcodeMissed: false) }
            setState(.ready(generation: generation), mode: true)
            return nil
        }
        let code = result["code"] as? String ?? "unknown", detail = result["detail"] as? String ?? ""
        let missed = OpenGate.passcodeMissed(waitedForPasscode: waited, detail: detail)
        lock.withLock { gate.finish(ok: false, passcodeMissed: missed) }
        let reason = missed ? .passcodeDeclined : PrepareFailure.classify(code: code, detail: detail, domainKnown: !code.contains(" "))
        NSLog("FamiliarInProcess: prepare failed: %@ %@", code, detail)
        setState(.unavailable(reason), mode: false)
        return reason
    }

    // MARK: 空闲

    private func checkIdle() {
        let due = lock.withLock { idle.shouldStandBy(now: Self.uptime(), sessionOpen: automationMode) }
        guard due else { return }
        let lane = lock.withLock { queue }
        lane.async { [self] in
            guard lock.withLock({ idle.shouldStandBy(now: Self.uptime(), sessionOpen: automationMode) }) else { return }
            switch idleAction {
            case .closeSession:
                _ = native.close()
                NSLog("FamiliarInProcess: idle %.0f s: session closed", idle.idleSeconds)
                setState(.closed, mode: false)
            case .pauseAutomation:
                let paused = native.pauseAutomation()
                NSLog("FamiliarInProcess: idle %.0f s: automation mode off (%@)", idle.idleSeconds, String(describing: paused))
                if paused["paused"] as? Bool == true { setState(lock.withLock { state }, mode: false) }
                else { _ = native.close(); setState(.closed, mode: false) }
            }
        }
    }

    /// 在动作 / 读树的队列上跑；算进空闲计时。
    private func run<T>(_ work: @escaping () -> T) async -> T {
        let lane: DispatchQueue = lock.withLock {
            if let since = inFlightSince, Self.uptime() - since > Self.wedged {
                NSLog("FamiliarInProcess: a request has held the queue for %.0f s; later ones go to a new queue", Self.uptime() - since)
                queue = Self.makeQueue()
                inFlightSince = nil
            }
            idle.began(at: Self.uptime())
            return queue
        }
        return await withCheckedContinuation { continuation in
            lane.async { [self] in
                let began = Self.uptime()
                lock.withLock { inFlightSince = began }
                let out = work()
                lock.withLock {
                    if inFlightSince == began { inFlightSince = nil }
                    idle.ended(at: Self.uptime())
                }
                continuation.resume(returning: out)
            }
        }
    }

    // MARK: 输入

    /// 没锁屏（press 除外）、会话开好了才发。
    private func act(allowLocked: Bool = false, _ body: @escaping () -> ActionOutcome) async -> ActionOutcome {
        await run { [self] in
            let started = Self.uptime()
            if !allowLocked, native.screenLocked() { return .notSent("screen_locked") }
            if let reason = ensureOpen() { return .notSent(reason.code, reason.detail) }
            var out = body()
            if out.ms == 0 { out.ms = Self.ms(since: started) }
            return out
        }
    }

    private func send(_ fingers: [[TouchSample]]) -> ActionOutcome {
        guard !fingers.isEmpty, fingers.allSatisfy({ !$0.isEmpty }) else { return .notSent("invalid_touch") }
        // 坐标是前台 App 区域里的点（分屏时），挪回整块屏幕
        let viewport = native.viewport
        let shift = viewport.isNull ? CGPoint.zero : viewport.origin
        let paths = fingers.map { $0.map { PKTouchPoint.at(CGPoint(x: $0.x + shift.x, y: $0.y + shift.y), offset: $0.t) } }
        return Self.outcome(native.touch(paths, timeout: Humanize.seconds(of: fingers) + 3))
    }

    private static func outcome(_ o: PKOutcome) -> ActionOutcome {
        let delivery: Delivery
        switch o.delivery {
        case .sent: delivery = .sent
        case .notSent: delivery = .notSent
        default: delivery = .unknown
        }
        return ActionOutcome(delivery: delivery, code: o.code, detail: o.detail, ms: Int((o.seconds * 1000).rounded()))
    }

    func tap(_ point: CGPoint, within frame: CGRect?) async -> ActionOutcome {
        let samples = lock.withLock { humanize.tap(at: point, within: frame) }
        return await act { [self] in send([samples]) }
    }

    func longPress(_ point: CGPoint, seconds: Double, within frame: CGRect?) async -> ActionOutcome {
        let samples = lock.withLock { humanize.longPress(at: point, seconds: max(0.1, seconds), within: frame) }
        return await act { [self] in send([samples]) }
    }

    func swipe(from: CGPoint, to: CGPoint, seconds: Double, hold: Double, rest: Double) async -> ActionOutcome {
        let samples = lock.withLock { humanize.drag(from: from, to: to, seconds: max(0.05, seconds), hold: max(0, hold), rest: max(0, rest)) }
        return await act { [self] in send([samples]) }
    }

    func pinch(center: CGPoint, from: Double, to: Double, seconds: Double) async -> ActionOutcome {
        let fingers = lock.withLock { humanize.pinch(at: center, from: from, to: to, seconds: max(0.1, seconds)) }
        return await act { [self] in send(fingers) }
    }

    func touch(_ fingers: [[TouchSample]]) async -> ActionOutcome {
        await act { [self] in send(fingers) }
    }

    func type(_ text: String) async -> ActionOutcome {
        guard !text.isEmpty else { return .notSent("invalid_text") }
        let plan = lock.withLock { Humanize.merged(humanize.typing(text), into: Self.maxTypingBursts) }
        return await act { [self] in
            let started = Self.uptime()
            var typed = 0
            for burst in plan {
                if burst.gapBefore > 0 { Thread.sleep(forTimeInterval: burst.gapBefore) }
                let speed = max(1, min(240, burst.frequency)), count = Double(burst.text.count)
                var out = Self.outcome(native.type(burst.text, typingSpeed: UInt(speed), timeout: 3 + count / Double(speed) + 0.02 * count))
                if out.delivery != .sent {
                    // 前面几段已经打进去了：整段不知道打没打完，别重发
                    if typed > 0 {
                        out.delivery = .unknown
                        out.detail = "typed \(typed) of \(text.count) characters before: \(out.code ?? "")\(out.detail.map { " (\($0))" } ?? "")"
                    }
                    out.ms = Self.ms(since: started)
                    return out
                }
                typed += burst.text.count
            }
            return ActionOutcome(delivery: .sent, code: nil, detail: nil, ms: Self.ms(since: started))
        }
    }

    func press(_ button: HardwareButton) async -> ActionOutcome {
        await act(allowLocked: true) { [self] in
            let started = Self.uptime()
            return NativeFailure.outcome(native.press(button.rawValue), ms: Self.ms(since: started))
        }
    }

    func app(_ bundleID: String, _ operation: AppOperation) async -> ActionOutcome {
        guard !bundleID.isEmpty else { return .notSent("invalid_argument", "bundleID is empty") }
        return await act { [self] in
            let started = Self.uptime()
            return NativeFailure.outcome(native.app(bundleID, action: operation.rawValue), ms: Self.ms(since: started))
        }
    }

    // MARK: 读屏

    func resetNumbering() { numberingLock.withLock { numbering.reset() } }

    func frontApp() async -> FrontApp? {
        await run { [self] in
            guard ensureOpen() == nil else { return nil }
            return Self.front(native.frontApp())
        }
    }

    func screenshot() async -> Screenshot? {
        let points = await screenSize()
        let ready = await run { [self] in ensureOpen() == nil }
        guard ready else { return nil }
        return await picture(points: points)
    }

    private func picture(points: CGSize) async -> Screenshot? {
        await withCheckedContinuation { continuation in
            pictures.async { [self] in
                var code: NSString?
                let data = native.screenshot(&code)
                if data == nil { NSLog("FamiliarInProcess: no screenshot: %@", (code as String?) ?? "unknown") }
                let viewport = native.viewport
                let width = viewport.isNull ? points.width : viewport.width
                continuation.resume(returning: data.flatMap { Screenshot(data: $0, pointWidth: Double(width)) })
            }
        }
    }

    private static func front(_ info: [String: Any]) -> FrontApp? {
        guard let bundle = info["bundleId"] as? String, !bundle.isEmpty else { return nil }
        let pid = (info["pid"] as? NSNumber)?.int32Value ?? 0
        return FrontApp(bundleID: bundle, name: info["name"] as? String ?? "", pid: pid)
    }

    @MainActor private static func mainScreenSize() -> CGSize {
        let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
        return scenes.first?.screen.bounds.size ?? .zero
    }

    private func screenSize() async -> CGSize {
        if let known = lock.withLock({ screenPoints }), known != .zero { return known }
        let size = await MainActor.run { Self.mainScreenSize() }
        if size != .zero { lock.withLock { screenPoints = size } }
        return size
    }

    func readScreen(_ options: ReadOptions) async -> ScreenReading {
        let started = Self.uptime()
        let points = await screenSize()
        struct Tree { var xml: String?; var code: String?; var focus: [AnyHashable: Any]?; var front: FrontApp?; var refused: AutomationUnavailable?; var locked: Bool }
        let tree: Tree = await run { [self] in
            let locked = native.screenLocked()
            if locked { return Tree(locked: true) }
            if let reason = ensureOpen() { return Tree(refused: reason, locked: false) }
            var code: NSString?
            var focus: NSDictionary?
            let xml = native.sourceXML(&focus, maxDepth: options.maxDepth, maxChildren: options.maxChildren, code: &code)
            return Tree(xml: xml, code: code as String?, focus: focus as? [AnyHashable: Any], front: Self.front(native.frontApp()), locked: false)
        }
        var reading = ScreenReading(front: tree.front, screenSize: points, locked: tree.locked)
        if tree.locked {
            reading.notes = ["screen_locked"]
            reading.ms = Self.ms(since: started)
            return reading
        }
        if let refused = tree.refused {
            reading.notes = ["\(refused.code)\(refused.detail.map { ": \($0)" } ?? "")"]
            reading.ms = Self.ms(since: started)
            return reading
        }
        let viewport = native.viewport
        let screen = viewport.isNull ? points : viewport.size
        reading.screenSize = screen
        // 树读完再截图：同一时刻的画面（WDA 也是先 source 再 screenshot）
        let needPicture = options.picture || options.textFromPicture || options.collapsedText
        let shot = needPicture ? await picture(points: points) : nil
        if needPicture, shot == nil { reading.notes.append("no_screenshot") }

        let parsed = tree.xml.flatMap { SourceXML.parse(Data($0.utf8)) }
        let all = parsed?.elements ?? []
        let treeRead = parsed != nil
        if !treeRead { reading.notes.append("no_tree: \(tree.code ?? "unknown")") }
        if reading.front != nil, reading.front?.name.isEmpty == true, let name = parsed?.rootLabel { reading.front?.name = name }

        var shown: [ScreenElement] = []
        if treeRead {
            let visible = ScreenLayout.listable(all, screen: screen)
            shown = options.full ? visible : ScreenLayout.lean(visible)
            let collapsed = Set(shown.filter { ScreenLayout.isCollapsed($0, in: all) }.map(\.node))
            let emptyWeb = shown.contains { $0.type == "WebView" && collapsed.contains($0.node) }
            if options.collapsedText || options.full || emptyWeb, !collapsed.isEmpty, let shot {
                if let lines = await TextFromPicture.lines(in: shot.data, within: 4) {
                    shown = PictureText.inserted(into: shown, collapsed: collapsed, lines: lines, screen: screen)
                } else {
                    reading.notes.append("no text read from the picture inside collapsed elements within 4 s")
                }
            }
            reading.source = .tree
        } else if options.textFromPicture, let shot {
            if let lines = await TextFromPicture.lines(in: shot.data, within: 3.5) {
                shown = PictureText.elements(lines, screen: screen)
                if shown.isEmpty { reading.notes.append("no text found in the picture") } else { reading.source = .picture }
            } else {
                reading.notes.append("text could not be read from the picture within 3.5 s")
            }
        }

        let sketch = shot.map { PictureSketch(image: $0.data) }
        let numbered = numberingLock.withLock {
            numbering.number(shown, all: all, bundleID: reading.front?.bundleID, treeRead: treeRead, picture: sketch, screen: screen)
        }
        reading.controls = numbered.controls
        reading.renumbered = numbered.renumbered
        reading.change = numbered.change
        if options.picture { reading.screenshot = shot }
        if let f = tree.focus {
            func number(_ key: String) -> Double { (f[key] as? NSNumber)?.doubleValue ?? 0 }
            reading.focusedField = FocusedField(value: f["value"] as? String ?? "", placeholder: f["placeholderValue"] as? String,
                                                frame: CGRect(x: number("x"), y: number("y"), width: number("width"), height: number("height")))
        }
        reading.ms = Self.ms(since: started)
        return reading
    }
}
