// iPhone 操控版接成 Core 认得的「一台手机」（契约「手机操作器」iPhone 段，status/batch-release/IPHONE-NODE.md）：
// 报 phone.task / .status / .cancel / .attach 和 permissions.phone_control；phone.task 跑截图引擎（FamiliarKit PhoneLoop），
// 屏幕和输入用 ios-ctl-core 的 ControlAutomation，能不能操控、后台保活用 ios-ctl-link 的 LinkHub。走 App 本体那条 CoreLink，不另开连接。
import Foundation
import UIKit

@MainActor
final class ControlPhoneNode: NodeCapability {
    static let shared = ControlPhoneNode()

    private let automation: PhoneAutomation = ControlAutomation.shared
    private var automationStatus: AutomationStatus?
    private var run: Running?
    private var finished: [String: (json: [String: Any], at: Date, keep: TimeInterval)] = [:]
    private var watching = false

    @MainActor
    private final class Running {
        let runID: String
        let stop = StopSignal()
        let started = Date()
        var step = 0
        var last = ""
        var waiters: [CheckedContinuation<[String: Any], Never>] = []
        init(_ id: String) { runID = id }
    }

    var commands: [[String: Any]] {
        [
            NodeCmd.make("phone.task", "在这台 iPhone 上替用户做完一件事（截图引擎：截屏、读屏、点、滑、打字、开 App）。密码、验证码不代输，交给用户；付款、发送、删除类点按先经 Core 审批。" +
                         "做的时候占用用户的屏幕。由 Core 的 phone.use 调用并带 run_token；模型不要直接调。",
                         required: [("goal", "string", "要做的事"), ("run_token", "string", "Core 发的这次任务凭证"), ("run_id", "string", "Core 给这次任务的 id")],
                         optional: [("app_hint", "string", "先打开哪个 App"), ("constraints", "array", "必须遵守的条件"), ("max_steps", "integer", "步数上限"),
                                    ("language", "string", "最后答复用的语言"), ("bounce_max", "integer", "几页之间来回超过这么多圈就停"),
                                    ("waits", "object", "各段等多久（毫秒）")],
                         timeout: 3 * 3_600_000),
            NodeCmd.make("phone.task.status", "这台 iPhone 上在跑的 phone.task，和现在能不能操控（control.state）。"),
            NodeCmd.make("phone.task.cancel", "停下正在跑的 phone.task。由 Core 发；模型不要直接调。", optional: [("run_id", "string", "只停这一件"), ("force", "boolean", "不等收尾")]),
            NodeCmd.make("phone.task.attach", "Core 重启后接回还在跑的 phone.task。由 Core 发；模型不要直接调。", required: [("run_id", "string", "哪一件")], timeout: 3 * 3_600_000),
        ]
    }

    var permissions: [String: String] { ["phone_control": controlState] }

    var keepsLink: Bool { run != nil }

    /// App 启动时登记（NodeSetup）；前后台告诉自动化层（开机后第一次开会话要 Familiar 在前台）
    func setup() {
        NodeHost.shared.add(self)
        let nc = NotificationCenter.default
        nc.addObserver(forName: UIApplication.didBecomeActiveNotification, object: nil, queue: .main) { [automation] _ in automation.appInFront(true) }
        nc.addObserver(forName: UIApplication.didEnterBackgroundNotification, object: nil, queue: .main) { [automation] _ in automation.appInFront(false) }
        automation.appInFront(UIApplication.shared.applicationState == .active)
    }

    var controlState: String {
        let s = automationStatus
        return PhoneControl.state(locked: s?.screenLocked == true, automation: Self.fact(s?.state), link: LinkHub.shared.current().nodeState)
    }

    static func fact(_ s: AutomationState?) -> PhoneControl.Automation {
        switch s {
        case nil, .closed?, .opening?, .ready?: return .usable
        case .waitingForPasscode?: return .waitingForPasscode
        case let .unavailable(u)?:
            switch u {
            case .unsupportedOS, .notImplemented, .apiMismatch: return .unsupported
            case .developerImageMissing: return .imageMissing
            case .automationRefused: return .automationRefused
            case .passcodeDeclined: return .passcodeDeclined
            case .openFamiliarFirst: return .openFamiliarFirst
            case .failed: return .failed
            }
        }
    }

    func attached(_ link: CoreLink) {
        guard !watching else { return }
        watching = true
        Task { @MainActor in
            for await _ in LinkHub.shared.changes() { NodeHost.shared.changed() }
        }
        Task { @MainActor in
            automationStatus = await automation.status()
            NodeHost.shared.changed()
            for await s in automation.events {
                let before = controlState
                automationStatus = s
                if controlState != before { NodeHost.shared.changed() }
            }
        }
    }

    func invoke(_ command: String, params: [String: Any]) async throws -> [String: Any] {
        switch command {
        case "phone.task": return try await task(params)
        case "phone.task.status": return status()
        case "phone.task.cancel":
            guard let r = run, (params["run_id"] as? String).map({ $0 == r.runID }) ?? true else { return ["cancelled": false] }
            r.stop.request("已按要求停下")
            return ["cancelled": true]
        case "phone.task.attach":
            guard let id = params["run_id"] as? String else { throw NodeError(code: "invalid_params", message: "缺 run_id") }
            if let r = run, r.runID == id { return await withCheckedContinuation { r.waiters.append($0) } }
            prune()
            if let f = finished[id] { return f.json }
            throw NodeError(code: "not_found", message: "手机上没有这件任务（已经结束很久或 App 重启过）")
        default:
            throw NodeError.unsupported(command)
        }
    }

    private func status() -> [String: Any] {
        var o: [String: Any] = ["running": run != nil, "control": ["state": controlState],
                                "parallel": ["sdk": 0, "user_max": 1, "exclusive": true, "pausable": false]]
        if let r = run {
            let one: [String: Any] = ["run_id": r.runID, "engine": PhoneTaskResult.engine, "step": r.step, "last": r.last,
                                      "started_ms": Int(r.started.timeIntervalSince1970 * 1000), "background": false,
                                      "stopping": r.stop.requested != nil, "paused": false, "foreground": true]
            o.merge(one) { $1 }
            o["runs"] = [one]
        } else {
            o["runs"] = [[String: Any]]()
        }
        return o
    }

    private func prune() {
        let now = Date()
        finished = finished.filter { now.timeIntervalSince($0.value.at) < $0.value.keep }
    }

    private func task(_ params: [String: Any]) async throws -> [String: Any] {
        let req: PhoneTaskRequest
        switch PhoneTaskRequest.parse(params) {
        case let .success(r): req = r
        case let .failure(e): throw e
        }
        if let other = run { throw NodeError(code: "busy", message: "手机上另一件任务还没结束（\(other.runID)，做到第 \(other.step) 步）") }
        var link = LinkHub.shared.current()
        if !link.ready, link.selfHealing { link = await LinkHub.shared.prepare(timeout: 60) }
        if !link.ready { throw NodeError(code: "control_off", message: link.say) }
        let cur = Running(req.runID)
        run = cur
        LinkHub.shared.hold()
        NodeHost.shared.changed()
        defer {
            LinkHub.shared.release()
            run = nil
            // 结果要经这条连接交回去：过一会儿还在后台、没有新任务再断
            Task { @MainActor in
                try? await Task.sleep(nanoseconds: 10_000_000_000)
                if self.run == nil, !NodeCmd.appActive { NodeWake.shared.close?() }
            }
        }
        automation.resetNumbering()
        automationStatus = await automation.prepare()
        if let s = automationStatus { report(s) }
        let core = ControlCore(req, cur)
        let limit = Task { @MainActor [weak cur] in
            try? await Task.sleep(nanoseconds: UInt64(req.waits.maxRun * 1_000_000_000))
            cur?.stop.request("这件做了太久（超过 \(Int(req.waits.maxRun / 60)) 分钟），已停下")
        }
        defer { limit.cancel() }
        var result: PhoneTaskResult
        if let front = await automation.frontApp(), PhoneConsent.needed(front: front.bundleID, own: Bundle.main.bundleIdentifier),
           case let answer = await core.ask(.ask, PhoneConsent.question, [PhoneConsent.yes, PhoneConsent.later], foreground: true, locked: false),
           !(answer.replyText.map(PhoneConsent.consented) ?? false) {
            result = answer == .stop ? PhoneTaskResult(outcome: "stopped", message: "已停下") : PhoneTaskResult(outcome: "needs_user", question: PhoneConsent.declined)
        } else {
            result = await PhoneLoop(hands: ControlHands(automation), core: core, stop: cur.stop).run(req)
        }
        if let s = cur.stop.requested, ["failed", "infeasible"].contains(result.outcome) { result.outcome = "stopped"; result.message = s }
        let json = result.json
        finished[req.runID] = (json, Date(), req.waits.keepResult)
        cur.waiters.forEach { $0.resume(returning: json) }
        return json
    }

    /// 自动化层的结果交给接通层汇总（LinkHub README「和 ios-ctl-core 的对应」）
    private func report(_ s: AutomationStatus) {
        switch s.state {
        case .waitingForPasscode: LinkHub.shared.report(automation: .waitingForPasscode)
        case .ready: LinkHub.shared.report(automation: .ready)
        case .unavailable(.automationRefused): LinkHub.shared.report(automation: .uiAutomationOff)
        case .unavailable(.passcodeDeclined): LinkHub.shared.report(automation: .passcodeDeclined)
        case .unavailable(.developerImageMissing): LinkHub.shared.imageLost()
        default: break
        }
    }

    /// 手机 → Core 的回调，凭本次 run_token；断线时等 App 重连（NodeWake），同一个 approve_key / ask_key 重发不会出第二张卡
    @MainActor
    private final class ControlCore: PhoneCore {
        private let req: PhoneTaskRequest
        private weak var run: Running?
        init(_ req: PhoneTaskRequest, _ run: Running) { self.req = req; self.run = run }

        private func call(_ method: String, _ p: [String: Any], tries: Int = 3) async throws -> [String: Any] {
            var last: Error?
            for i in 0..<tries {
                do { return try await NodeWake.shared.with(timeout: 15) { link in try await link.request(method, p) } } catch {
                    last = error
                    if case let CoreError.remote(code, _) = error, code != "offline" { throw error }
                    if i + 1 < tries { try? await Task.sleep(nanoseconds: 2_000_000_000) }
                }
            }
            throw last ?? NodeError(code: "offline", message: "连不上你的 Familiar")
        }

        func step(_ req: PhoneTaskRequest, _ ask: PhoneStepAsk) async throws -> PhoneReply {
            PhoneReply.parse(try await call("phone.vision.step", ask.params(req)))
        }

        func approve(risk: String, label: String, app: String?, appName: String?, reason: String) async throws -> PhoneApproval {
            var p: [String: Any] = ["run_token": req.token, "risk": risk, "label": label, "reason": reason, "approve_key": UUID().uuidString, "recheck": true]
            if let app { p["app"] = app }
            if let appName { p["app_name"] = appName }
            return PhoneApproval.parse(try await call("phone.task.approve", p))
        }

        func ask(_ kind: AskKind, _ question: String, _ options: [String], foreground: Bool, locked: Bool) async -> PhoneAnswer {
            var p: [String: Any] = ["run_token": req.token, "kind": kind.rawValue, "options": options, "foreground": foreground,
                                    "moved_checked": true, "locked": locked, "ask_key": UUID().uuidString]
            p[kind == .done ? "answer" : "question"] = question
            do { return PhoneAnswer.parse(try await call("phone.task.ask", p)) } catch {
                if case let CoreError.remote(code, _) = error, code == "unknown_method" { return .unsupported }
                return .timeout
            }
        }

        func progress(_ step: Int, _ text: String, app: String?) async {
            run?.step = step
            run?.last = text
            var p: [String: Any] = ["run_token": req.token, "step": step, "text": text, "screen": "foreground"]
            if let app { p["app"] = app }
            Task { @MainActor in _ = try? await NodeWake.shared.with(timeout: 5) { link in try await link.request("phone.task.progress", p) } }
        }
    }
}

private extension PhoneAnswer {
    var replyText: String? { if case let .reply(t, _) = self { return t } else { return nil } }
}

/// 截图引擎的手和眼：ControlAutomation 的读屏、截图、点、滑、打字、按键、开 App
@MainActor
final class ControlHands: PhoneHands {
    /// 给模型的截图宽（像素），同安卓短边 720
    static let imageWidth = 720
    static let quality = 0.7
    private static let namesKey = "control.appNames"

    private let automation: PhoneAutomation

    init(_ a: PhoneAutomation) { automation = a }

    func read() async -> PhoneView {
        let r = await automation.readScreen(ReadOptions())
        var v = PhoneView(size: r.screenSize, locked: r.locked)
        if let f = r.front {
            v.bundleID = f.bundleID
            v.appName = f.name.isEmpty ? nil : f.name
            if !f.name.isEmpty, f.bundleID != PhoneView.springboard { learn(f.name, f.bundleID) }
        }
        v.elements = r.controls.map { c in
            PhoneElement(ref: c.ref, type: c.type, label: c.text, identifier: c.identifier ?? "", frame: c.frame, clickable: c.clickable)
        }
        v.focused = v.elements.first { e in r.controls.contains { $0.ref == e.ref && $0.focused } }
        if v.focused == nil, let f = r.focusedField {
            v.focused = PhoneElement(ref: 0, type: "TextField", label: f.placeholder ?? "", frame: f.frame)
        }
        if let shot = r.screenshot, let jpg = shot.jpeg(maxWidth: Self.imageWidth, quality: Self.quality) {
            v.jpegB64 = jpg.base64EncodedString()
            let scale = Double(min(Self.imageWidth, shot.pixelWidth)) / Double(max(1, shot.pixelWidth))
            v.imageW = Int(Double(shot.pixelWidth) * scale)
            v.imageH = Int(Double(shot.pixelHeight) * scale)
            v.grid = PictureSketch(image: shot.data).cells.map(Int.init)
        } else {
            v.error = r.notes.first ?? "截图没拿到"
        }
        return v
    }

    func peek() async -> [Int]? {
        guard let s = await automation.screenshot() else { return nil }
        let cells = PictureSketch(image: s.data).cells
        return cells.isEmpty ? nil : cells.map(Int.init)
    }

    func perform(_ a: PhoneAction, on v: PhoneView) async -> PhoneActResult {
        func at(_ x: Int, _ y: Int) -> CGPoint { PhoneGeometry.point(x, y, in: v.size) }
        func frame(_ p: CGPoint) -> CGRect? { PhoneGuard.element(at: p, in: v)?.frame }
        switch a {
        case let .tap(x, y, _, long):
            let p = at(x, y)
            if long { return Self.result(await automation.longPress(p, seconds: 0.8, within: frame(p))) }
            return Self.result(await automation.tap(p, within: frame(p)))
        case let .type(text, enter, x, y):
            if let x, let y {
                let first = Self.result(await automation.tap(at(x, y), within: frame(at(x, y))))
                if !first.ok { return first }
                try? await Task.sleep(nanoseconds: 300_000_000)
            }
            let typed = Self.result(await automation.type(text))
            if !typed.ok || typed.unknown || !enter { return typed }
            return Self.result(await automation.type("\n"))
        case let .scroll(d):
            let (x1, y1, x2, y2) = PhoneGeometry.scroll(d)
            return Self.result(await automation.swipe(from: at(x1, y1), to: at(x2, y2), seconds: 0.35, hold: 0, rest: 0.15))
        case let .swipe(x1, y1, x2, y2):
            return Self.result(await automation.swipe(from: at(x1, y1), to: at(x2, y2), seconds: 0.4, hold: 0, rest: 0.1))
        case .back:
            switch PhoneGeometry.back(v) {
            case let .tap(p): return Self.result(await automation.tap(p, within: frame(p)))
            case let .swipe(from, to): return Self.result(await automation.swipe(from: from, to: to, seconds: 0.3, hold: 0, rest: 0))
            }
        case .home:
            return Self.result(await automation.press(.home))
        case let .openApp(name):
            return await open(name)
        case .openLink:
            return PhoneActResult(ok: false, message: "iPhone 上不能直接打开链接，从 App 里点进去")
        default:
            return PhoneActResult(ok: true)
        }
    }

    /// 认得这个名字（之前在前台见过）就直接切过去；不认得就回主屏幕、下拉出搜索、输入名字，让模型点结果里的图标
    private func open(_ name: String) async -> PhoneActResult {
        let key = name.trimmingCharacters(in: .whitespaces)
        if let bundle = names[key] {
            let r = Self.result(await automation.app(bundle, .activate))
            if r.ok && !r.unknown { return r }
        }
        let home = Self.result(await automation.press(.home))
        if !home.ok { return home }
        try? await Task.sleep(nanoseconds: 600_000_000)
        let size = (await automation.readScreen(ReadOptions(picture: false))).screenSize
        let pull = Self.result(await automation.swipe(from: CGPoint(x: size.width / 2, y: size.height * 0.35),
                                                      to: CGPoint(x: size.width / 2, y: size.height * 0.6), seconds: 0.3, hold: 0, rest: 0.1))
        if !pull.ok { return pull }
        try? await Task.sleep(nanoseconds: 600_000_000)
        let typed = Self.result(await automation.type(key))
        if !typed.ok { return typed }
        return PhoneActResult(ok: true, message: "这台 iPhone 上还没见过「\(key)」，已在主屏幕搜索里输入它的名字；在结果里点它的图标打开")
    }

    private var names: [String: String] {
        get { UserDefaults.standard.dictionary(forKey: Self.namesKey) as? [String: String] ?? [:] }
        set { UserDefaults.standard.set(newValue, forKey: Self.namesKey) }
    }

    private func learn(_ name: String, _ bundle: String) {
        if names[name] != bundle { names[name] = bundle }
    }

    static func result(_ o: ActionOutcome) -> PhoneActResult {
        switch o.delivery {
        case .sent: return PhoneActResult(ok: true)
        case .unknown: return PhoneActResult(ok: true, message: "发出去了没等到回音，可能已经做了，看截图核对，不要原样重做", unknown: true)
        case .notSent:
            let why = o.code == "screen_locked" ? "手机锁屏了" : [o.code, o.detail].compactMap { $0 }.joined(separator: "：")
            return PhoneActResult(ok: false, message: why.isEmpty ? nil : why)
        }
    }
}
