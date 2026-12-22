// iPhone 操控版的截图引擎循环（契约「手机操作器」phone.vision.step / phone.task.approve / phone.task.ask）：截屏 + 读屏 → Core 让能看图的模型定动作 →
// 护栏 / 审批 → 动手 → 下一屏比对效果，直到 done / 问用户 / 做不到 / 停。照安卓 hands/vision/VisionLoop.kt 移植，规则和数字一样
// （连续 6 步没推进收尾、第 3 步起提示换做法、同一屏同一动作第 3 次提示、第 4 次收尾、同方向翻 6 屏提示、认不出就地重问 2 次、步数到了只许收尾、
// 几页来回超过 bounce_max 停、5 分钟没进展停）；HARD-RULES 改了安卓那边，这里跟着改。屏幕和输入经 PhoneHands，Core 经 PhoneCore，单测用假实现。
import CoreGraphics
import Foundation

struct PhoneWaits: Equatable {
    var approve: TimeInterval = 660
    var ask: TimeInterval = 35 * 60
    var maxRun: TimeInterval = 3 * 60 * 60
    var keepResult: TimeInterval = 10 * 60

    static func parse(_ o: [String: Any]?) -> PhoneWaits {
        var w = PhoneWaits()
        guard let o else { return w }
        func ms(_ k: String, _ d: TimeInterval, _ lo: Double, _ hi: Double) -> TimeInterval {
            guard let v = (o[k] as? NSNumber)?.doubleValue, (lo...hi).contains(v) else { return d }
            return v / 1000
        }
        w.approve = ms("approve_ms", w.approve, 30_000, 3 * 3_600_000)
        w.ask = ms("ask_ms", w.ask, 30_000, 6 * 3_600_000)
        w.maxRun = ms("max_run_ms", w.maxRun, 60_000, 24 * 3_600_000)
        w.keepResult = ms("keep_result_ms", w.keepResult, 0, 24 * 3_600_000)
        return w
    }
}

struct PhoneTaskRequest: Equatable {
    var goal: String
    var runID: String
    var token: String
    var appHint: String?
    var constraints: [String] = []
    var maxSteps = 0
    var language: String?
    var bounceMax = 0
    var waits = PhoneWaits()

    static func parse(_ p: [String: Any]) -> Result<PhoneTaskRequest, NodeError> {
        func s(_ k: String) -> String? { (p[k] as? String).flatMap { $0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? nil : $0.trimmingCharacters(in: .whitespacesAndNewlines) } }
        guard let goal = s("goal") ?? s("task") else { return .failure(NodeError(code: "invalid_params", message: "缺 goal")) }
        guard let token = s("run_token") else { return .failure(NodeError(code: "invalid_params", message: "缺 run_token（由 Core 的 phone.use 发）")) }
        guard let run = s("run_id") else { return .failure(NodeError(code: "invalid_params", message: "缺 run_id（由 Core 的 phone.use 发）")) }
        let cons = ((p["constraints"] as? [Any]) ?? []).compactMap { ($0 as? String)?.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
        return .success(PhoneTaskRequest(goal: goal, runID: run, token: token, appHint: s("app_hint") ?? s("app"), constraints: cons,
                                         maxSteps: max(0, (p["max_steps"] as? NSNumber)?.intValue ?? 0), language: s("language"),
                                         bounceMax: max(0, (p["bounce_max"] as? NSNumber)?.intValue ?? 0), waits: .parse(p["waits"] as? [String: Any])))
    }
}

struct PhoneTaskResult {
    var outcome: String  // done / needs_user / infeasible / stopped / failed
    var answer: String?
    var question: String?
    var message: String?
    var steps = 0
    var notices: [String] = []
    var log: [String] = []
    var lastScreenB64: String?
    var stuck = false
    var handover = false

    static let engine = "s1"

    var json: [String: Any] {
        var o: [String: Any] = ["ok": outcome == "done", "outcome": outcome, "engine": Self.engine, "steps": steps, "notices": notices,
                                "steps_log": Array(log.suffix(12)), "channel": "foreground", "vision": ["available": true]]
        if let answer { o["answer"] = answer }
        if let question { o["question"] = question }
        if let message { o["message"] = message }
        if let lastScreenB64 { o["last_screen_b64"] = lastScreenB64 }
        if stuck { o["stuck"] = true }
        return o
    }
}

struct PhoneApproval: Equatable {
    var allowed: Bool
    var message = ""
    var recheck = false
    var decision = ""

    static func parse(_ r: [String: Any]) -> PhoneApproval {
        PhoneApproval(allowed: r["allowed"] as? Bool == true, message: r["message"] as? String ?? "", recheck: r["recheck"] as? Bool == true,
                      decision: r["decision"] as? String ?? "")
    }

    var byUser: Bool { decision.hasPrefix("deny") || decision == "timed_out" || (decision.isEmpty && message.hasPrefix("用户没有批准")) }

    func refusal() -> String {
        if decision == "timed_out" { return "审批超时没人批，没有点" }
        if byUser { return "用户没批准，没有点" }
        return "没有点：" + String((message.isEmpty ? "Familiar 按规则停下" : message).prefix(60))
    }

    func feedback(_ label: String) -> String {
        byUser ? "用户没有批准「\(label)」（\(message.isEmpty ? "拒绝" : message)），没有点。不要再点它；换做法，或用 infeasible / ask_user 结束。"
            : "没有点「\(label)」：\(message.isEmpty ? "Familiar 按规则停下了" : message)（这是 Familiar 按规则停的，不是用户拒绝）。不要再点它；照这句做，或用 infeasible / ask_user 结束。"
    }
}

enum AskKind: String { case ask, handover, done }

enum PhoneAnswer: Equatable {
    case reply(String, handedBack: Bool)
    case timeout, close, stop, unsupported

    static func parse(_ r: [String: Any]) -> PhoneAnswer {
        if r["stop"] as? Bool == true { return .stop }
        if r["close"] as? Bool == true { return .close }
        if r["timeout"] as? Bool == true { return .timeout }
        return .reply(r["text"] as? String ?? "", handedBack: r["handed_back"] as? Bool == true)
    }
}

/// Core 回的一步
struct PhoneReply {
    var action: [String: Any]?
    var thought = ""
    var risk: String?
    var error: String?
    var note: String?

    static func parse(_ r: [String: Any]) -> PhoneReply {
        PhoneReply(action: r["action"] as? [String: Any], thought: r["thought"] as? String ?? "", risk: r["risk"] as? String,
                   error: r["error"] as? String, note: r["note"] as? String)
    }
}

/// 一步要交给模型的东西；[wrapUp] = 不能再动手，只能 done / infeasible / ask_user
struct PhoneStepAsk {
    var step: Int
    var maxSteps: Int
    var view: PhoneView
    var nodes: String
    var history: [String]
    var feedback: String?
    var wrapUp = false
    var wrapReason: String?
    var notes: [String] = []

    /// phone.vision.step 的参数（同安卓 VisionRpc；iPhone 不 open_link，links=false）
    func params(_ req: PhoneTaskRequest) -> [String: Any] {
        var p: [String: Any] = ["run_token": req.token, "step": step, "max_steps": maxSteps, "image_b64": view.jpegB64 ?? "", "image_mime": "image/jpeg",
                                "image_w": view.imageW, "image_h": view.imageH, "screen_w": Int(view.size.width), "screen_h": Int(view.size.height),
                                "nodes": nodes, "history": Array(history.suffix(12)), "wrap_up": wrapUp, "notes": notes, "goal": req.goal,
                                "constraints": req.constraints, "links": false]
        if let b = view.bundleID { p["package"] = b }
        if let feedback { p["feedback"] = feedback }
        if let wrapReason { p["wrap_reason"] = wrapReason }
        if let a = req.appHint { p["app_hint"] = a }
        if let l = req.language { p["language"] = l }
        return p
    }
}

struct PhoneActResult: Equatable {
    var ok: Bool
    var message: String?
    /// 自动化层说「发出去了没等到回音」：可能做了
    var unknown = false
}

@MainActor
protocol PhoneHands: AnyObject {
    func read() async -> PhoneView
    /// 只取当前一帧的灰度格，动作后等画面落定用；取不到为 nil
    func peek() async -> [Int]?
    func perform(_ a: PhoneAction, on v: PhoneView) async -> PhoneActResult
}

@MainActor
protocol PhoneCore: AnyObject {
    func step(_ req: PhoneTaskRequest, _ ask: PhoneStepAsk) async throws -> PhoneReply
    func approve(risk: String, label: String, app: String?, appName: String?, reason: String) async throws -> PhoneApproval
    func ask(_ kind: AskKind, _ question: String, _ options: [String], foreground: Bool, locked: Bool) async -> PhoneAnswer
    func progress(_ step: Int, _ text: String, app: String?) async
}

/// 要占用用户的屏幕：他正开着别的 App 时先问一句（同安卓 MainShare 的问法和认法）
enum PhoneConsent {
    static let question = "要占用你的屏幕，现在可以吗"
    static let yes = "现在可以"
    static let later = "等我用完再做"
    static let declined = "你在用手机，Familiar 没占用你的屏幕。等你空下来，回一句「现在可以」我就在屏幕上做。"

    /// 前台是别的 App（不是 Familiar 自己、不是主屏幕）才问
    static func needed(front: String?, own: String?) -> Bool {
        guard let f = front, !f.isEmpty else { return false }
        return f != own && f != PhoneView.springboard
    }

    static func consented(_ text: String) -> Bool {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if t == yes { return true }
        if ["等", "不", "别", "待会", "稍后", "晚点", "later", "no", "wait"].contains(where: t.contains) { return false }
        return ["可以", "好", "行", "嗯", "现在", "ok", "yes", "sure"].contains(where: t.contains)
    }
}

@MainActor
final class StopSignal {
    private(set) var requested: String?
    func request(_ why: String) { if requested == nil { requested = why } }
}

/// 动手之前的护栏（同安卓 PhoneGuard 截图模式用到的那部分 + Core 按按钮文字标的风险取更严）
enum PhoneGuard {
    enum Verdict: Equatable {
        case ok
        case handoff(String)
        case approval(risk: String, label: String, reason: String)
    }

    static let systemConfirm = "手机上弹出了系统确认框。这是系统权限，Familiar 不替你点；请你在手机上自己选，选好告诉我，我接着做。"
    private static let permanentAllow = try! NSRegularExpression(
        pattern: "始终允许|总是允许|一律允许|永久允许|仅在使用中允许|使用时允许|always allow|allow all the time|while using the app", options: .caseInsensitive)
    private static let ranks = ["money": 0, "outbound": 1, "destructive": 2]

    static func reason(_ risk: String, _ label: String, _ app: String?) -> String {
        let what = ["money": "像是付款", "destructive": "像是删除东西"][risk] ?? "像是发送或发布"
        return "点「\(label)」：\(what)" + (app.map { "（在 \($0)）" } ?? "")
    }

    static func check(_ a: PhoneAction, _ v: PhoneView, coreRisk: String?) -> Verdict {
        if a.touches && v.systemAlert { return .handoff(systemConfirm) }
        if case let .tap(_, _, label, _) = a,
           permanentAllow.firstMatch(in: label, range: NSRange(label.startIndex..., in: label)) != nil { return .handoff(systemConfirm) }
        var local: Verdict = .ok
        if case let .type(_, enter, x, y) = a {
            let field = x.flatMap { x in y.map { y in element(at: PhoneGeometry.point(x, y, in: v.size), in: v) } } ?? v.focused
            if let f = field, f.secure {
                return .handoff("「\(f.label.isEmpty ? "这个输入框" : f.label)」要输密码或验证码，请你自己输入，输完告诉我一声")
            }
            if enter && field?.type != "SearchField" {
                local = .approval(risk: "outbound", label: "回车发送", reason: "在输入框里按回车会把消息发出去")
            }
        }
        guard let core = coreRisk, let rank = ranks[core] else { return local }
        if case let .approval(r, _, _) = local, (ranks[r] ?? 9) <= rank { return local }
        var label = "这个按钮"
        if case let .tap(_, _, l, _) = a, !l.trimmingCharacters(in: .whitespaces).isEmpty { label = String(l.trimmingCharacters(in: .whitespaces).prefix(40)) }
        return .approval(risk: core, label: label, reason: reason(core, label, v.appName ?? v.bundleID))
    }

    static func element(at p: CGPoint, in v: PhoneView) -> PhoneElement? {
        v.elements.filter { $0.frame.contains(p) }.min { $0.frame.width * $0.frame.height < $1.frame.width * $1.frame.height }
    }
}

@MainActor
final class PhoneLoop {
    static let defaultMaxSteps = 30
    static let maxFailures = 6
    static let retryAt = 3
    static let retryNote = "已经连续几步没推进。收尾前按这个顺序换做法，每样只试一次：" +
        "输入框就 type 带上它的 x、y；格子或列表行点它文字正中；back 回上一页再重新进来；open_app 从 App 首页重走。都试过还不行再 infeasible，写清卡在哪一页、试过什么。"
    static let noteAt = 3
    static let stopAt = StallClock.retries + 2
    static let nodesChars = 1200
    static let sameNote = "你已经在没变的屏幕上把同一个动作做了三次。不要再重复：要办的事已经做成、要带回的内容已经在截图上就 done（没看到的信息写一句没看到）；" +
        "否则换位置、滚动、返回，或者用 infeasible 结束并说明看到了什么。"
    static let maxNotes = 10
    static let scrollNoteAt = 6
    static let scrollNote = "已经往同一个方向连续翻了好几屏。要读的列表多半已经翻完了（下面是推荐流 / 广告就是到底了）：按记下的内容 done，没找到的写一句没找到，不要再翻。"
    static let reask = 2
    static let reaskNote = "上一条回复认不出来。只回一个 JSON 对象，比如 {\"action\":\"tap\",\"x\":500,\"y\":300,\"label\":\"按钮上的字\"}；done 的 answer 写在一行里。"
    static let lockedNote = "手机锁屏了，解锁后才能接着操作。请你解锁手机，好了告诉我一声。"
    /// 动作后等画面落定：每隔 poll 看一次，连着两次一样就算定了，最多等 cap
    static let settlePoll: TimeInterval = 0.25
    static let settleCap: TimeInterval = 2.5

    private let hands: PhoneHands
    private let core: PhoneCore
    private let stop: StopSignal
    private let now: () -> Date
    private let pause: (TimeInterval) async -> Void

    init(hands: PhoneHands, core: PhoneCore, stop: StopSignal, now: @escaping () -> Date = Date.init,
         pause: @escaping (TimeInterval) async -> Void = { try? await Task.sleep(nanoseconds: UInt64($0 * 1_000_000_000)) }) {
        self.hands = hands
        self.core = core
        self.stop = stop
        self.now = now
        self.pause = pause
    }

    private struct Pending { var desc: String; var before: [Int]; var waited: Bool; var message: String?; var note: String? }

    func run(_ req: PhoneTaskRequest) async -> PhoneTaskResult {
        let maxSteps = req.maxSteps > 0 ? req.maxSteps : Self.defaultMaxSteps
        var history: [String] = [], log: [String] = [], notices: [String] = [], notes: [String] = []
        var failures = 0, streak = 0, captureErrors = 0, scrolls = 0
        var feedback: String?
        var pending: Pending?
        var lastSig: String?, lastDigest: Int64 = 0, scrollDir: String?
        var appName: String?
        var limit = maxSteps
        var lastShot: String?
        let stall = StallClock(now: now)
        let bounce = PageBounce(req.bounceMax)

        func result(_ outcome: String, _ step: Int, answer: String? = nil, question: String? = nil, message: String? = nil) -> PhoneTaskResult {
            PhoneTaskResult(outcome: outcome, answer: answer, question: question, message: message, steps: max(0, step), notices: notices, log: log, lastScreenB64: lastShot)
        }

        /// 挂在这一页等用户：拿到用户的话回 nil（写进下一步的反馈、步数重新算），否则回 [otherwise]
        func waitUser(_ step: Int, _ kind: AskKind, _ q: String, _ options: [String], locked: Bool = false, _ otherwise: PhoneTaskResult) async -> PhoneTaskResult? {
            let got = await stall.excluding { await core.ask(kind, q, options, foreground: true, locked: locked) }
            guard case let .reply(text, handedBack) = got else {
                if got == .stop && kind != .done { return result("stopped", step, message: stop.requested ?? "已停下") }
                return otherwise
            }
            stall.moved()
            switch true {
            case handedBack: feedback = "用户说交给他的那一步做好了。重新看截图，接着做原来的任务。"
            case kind == .done: feedback = "用户接着说：「\(text)」。这是同一件事的后续，在当前这一页接着做，做完再 done。"
            case kind == .handover: feedback = "用户回来了，说：「\(text)」。重新看截图，接着做。"
            default: feedback = "用户回答：「\(text)」。照这个在这一页接着做。"
            }
            log.append(handedBack ? "用户做好了交还" : "用户：\(String(text.prefix(60)))")
            limit = step + maxSteps
            failures = 0
            streak = 0
            pending = nil
            bounce.reset()
            return nil
        }

        /// 放弃前最后问一次：不动手，读到了就 done，做不完照实 infeasible；拿不到这几种回 [otherwise]
        func wrapUp(_ step: Int, _ why: String, _ otherwise: PhoneTaskResult) async -> PhoneTaskResult {
            if stop.requested != nil { return otherwise }
            let v = await hands.read()
            guard v.jpegB64 != nil, !ScreenGrid.blank(v.grid) else { return otherwise }
            let ask = PhoneStepAsk(step: step, maxSteps: maxSteps, view: v, nodes: PhoneGeometry.nodes(v, maxChars: Self.nodesChars), history: history,
                                   feedback: nil, wrapUp: true, wrapReason: why, notes: notes)
            guard let r = try? await core.step(req, ask) else { return otherwise }
            switch PhoneAction.parse(r.action) {
            case let .done(answer)?: return result("done", step, answer: answer, message: "\(why)，按截图上已经读到的收尾")
            case let .infeasible(reason)?: return result("infeasible", step, message: "\(reason.trimmingCharacters(in: CharacterSet(charactersIn: "。 ")))（\(why)）")
            case let .askUser(q, _)?: return result("needs_user", step, question: q)
            case let .handToUser(reason)?: var o = result("needs_user", step, question: reason); o.handover = true; return o
            default: return otherwise
            }
        }

        func noProgress(_ step: Int, _ why: String) async -> PhoneTaskResult? {
            failures += 1
            feedback = failures >= Self.retryAt ? why + "\n" + Self.retryNote : why
            if failures < Self.maxFailures { return nil }
            let msg = "截图模式连续 \(failures) 步没能推进"
            return await wrapUp(step, msg, result("failed", step, message: "\(msg)，卡在第 \(step) 步" + (appName.map { "（\($0)）" } ?? "") + "：\(why)"))
        }

        var step = 0
        while step < limit {
            step += 1
            if let s = stop.requested { return result("stopped", step - 1, message: s) }
            if stall.stalled {
                log.append("\(Int(StallClock.limit / 60)) 分钟没有新进展，收尾")
                var o = result("failed", step - 1, message: StallClock.stuckLine(appName, step - 1, history.last))
                o.stuck = true
                return o
            }
            var v = await hands.read()
            if v.locked {
                log.append("手机锁屏了")
                if let r = await waitUser(step - 1, .handover, Self.lockedNote, [], locked: true, { var o = result("needs_user", step - 1, question: Self.lockedNote); o.handover = true; return o }()) { return r }
                continue
            }
            if v.jpegB64 != nil, ScreenGrid.blank(v.grid) { // 全黑：多半是动画中途，等一下再截
                await pause(0.8)
                v = await hands.read()
            }
            guard v.jpegB64 != nil else {
                captureErrors += 1
                if captureErrors >= 2 { return result("failed", step - 1, message: "截不到屏：\(v.error ?? "原因不明")") }
                await pause(0.6)
                continue
            }
            captureErrors = 0
            lastShot = v.jpegB64
            if let n = v.appName ?? v.bundleID { appName = n }
            let digest = ScreenGrid.digest(v.grid)

            if let p = pending {
                let changed = ScreenGrid.changed(p.before, v.grid)
                history.append("\(p.desc) → \(changed ? "界面变了" : "界面没变")" + (p.message.map { "（\($0)）" } ?? ""))
                log.append("\(p.desc) → \(changed ? "done" : "no_effect")")
                if changed {
                    failures = 0
                    stall.moved()
                    feedback = "界面变了" + (p.message.map { "；\($0)" } ?? "")
                } else if p.waited {
                    feedback = "等过了"
                } else if let r = await noProgress(step - 1, "界面没有变化" + (p.message.map { "（\($0)）" } ?? "") + "。不要原样重复：换位置、换做法。") {
                    return r
                }
                if let n = p.note { feedback = [feedback, n].compactMap { $0 }.joined(separator: "\n") }
            }
            pending = nil

            let nodes = PhoneGeometry.nodes(v, maxChars: Self.nodesChars)
            func ask(_ fb: String?) async throws -> PhoneReply {
                try await core.step(req, PhoneStepAsk(step: step, maxSteps: maxSteps, view: v, nodes: nodes, history: history, feedback: fb, notes: notes))
            }
            var reply: PhoneReply
            do { reply = try await ask(feedback) } catch {
                return result("failed", step - 1, message: "截图模式调模型失败：\(error.localizedDescription)")
            }
            var reasks = 0
            while PhoneAction.parse(reply.action) == nil, reasks < Self.reask, stop.requested == nil {
                reasks += 1
                log.append("回复认不出，就地重问（\(reply.error ?? "不是合法的 JSON 动作")）")
                do { reply = try await ask([feedback, reply.error ?? "上一条回复不是合法的 JSON 动作", Self.reaskNote].compactMap { $0 }.joined(separator: "\n")) } catch {
                    return result("failed", step - 1, message: "截图模式调模型失败：\(error.localizedDescription)")
                }
            }
            feedback = nil
            if let n = reply.note?.trimmingCharacters(in: .whitespacesAndNewlines), !n.isEmpty, !notes.contains(n) {
                notes.append(String(n.prefix(400)))
                if notes.count > Self.maxNotes { notes.removeFirst() }
            }
            guard let action = PhoneAction.parse(reply.action) else {
                if let r = await noProgress(step, reply.error ?? "上一条回复不是合法的 JSON 动作；只回一个 JSON 对象。") { return r }
                continue
            }
            switch action {
            case let .done(answer):
                if let r = await waitUser(step, .done, answer, [], result("done", step, answer: answer)) { return r }
                continue
            case let .askUser(q, options):
                if let r = await waitUser(step, .ask, q, options, result("needs_user", step, question: q)) { return r }
                continue
            case let .handToUser(reason):
                if let r = await waitUser(step, .handover, reason, [], { var o = result("needs_user", step, question: reason); o.handover = true; return o }()) { return r }
                continue
            case let .infeasible(reason):
                return result("infeasible", step, message: reason)
            default:
                break
            }
            let desc = action.describe
            if case .wait = action { streak = 1 } else { streak = desc == lastSig && digest == lastDigest ? streak + 1 : 1 }
            lastSig = desc
            lastDigest = digest
            if streak >= Self.stopAt {
                let why = StallClock.retryLine(appName, step, "在没变的屏幕上做同一件事（\(action.said)）")
                return await wrapUp(step, why, result("failed", step, message: why))
            }
            if let m = bounce.add(action) { return result("infeasible", step, message: m) }
            if streak >= 2 { await core.progress(step, "截图模式：" + StallClock.retrying(streak - 1), app: appName) }
            if case let .scroll(d) = action { scrolls = d == scrollDir ? scrolls + 1 : 1; scrollDir = d } else { scrolls = 0; scrollDir = nil }
            let note = streak >= Self.noteAt ? Self.sameNote : scrolls >= Self.scrollNoteAt ? Self.scrollNote : nil

            switch PhoneGuard.check(action, v, coreRisk: reply.risk) {
            case let .handoff(why):
                if let r = await waitUser(step, .handover, why, [], { var o = result("needs_user", step, question: why); o.handover = true; return o }()) { return r }
                continue
            case let .approval(risk, label, reason):
                let ap: PhoneApproval
                do {
                    ap = try await stall.excluding { try await core.approve(risk: risk, label: label, app: v.bundleID, appName: v.appName, reason: reason) }
                } catch {
                    return result("failed", step, message: "审批没发出去：\(error.localizedDescription)")
                }
                if !ap.allowed {
                    history.append("\(desc) → \(ap.refusal())")
                    log.append("\(desc)：\(ap.refusal())")
                    feedback = ap.feedback(label)
                    continue
                }
                if ap.recheck {
                    history.append("\(desc) → 用户批准了，重读这一页再点")
                    feedback = ap.message.isEmpty ? "用户批准了「\(label)」。先重新看一眼这一页，和卡上一致再点它。" : ap.message
                    continue
                }
                notices.append("用户批准了：\(reason)")
            case .ok:
                break
            }
            if let s = stop.requested { return result("stopped", step - 1, message: s) }
            var r = PhoneActResult(ok: true)
            var isWait = false
            if case let .wait(ms) = action {
                isWait = true
                await pause(Double(ms) / 1000)
            } else {
                r = await hands.perform(action, on: v)
                if r.ok { await settle(v.grid) }
            }
            await core.progress(step, "截图模式：\(action.said)", app: appName)
            if !r.ok {
                history.append("\(desc) → 没执行成功" + (r.message.map { "（\($0)）" } ?? ""))
                log.append("\(desc) → failed")
                if let x = await noProgress(step, "动作没执行成功" + (r.message.map { "：\($0)" } ?? "") + "。换个位置或做法。") { return x }
                continue
            }
            pending = Pending(desc: desc, before: v.grid, waited: isWait, message: r.message, note: note)
        }
        let why = "到了步数上限 \(maxSteps)"
        return await wrapUp(limit, why, result("failed", limit, message: "\(why) 还没做完"))
    }

    /// 动手后等画面落定：变了之后连着两帧一样就算定了；一直没变等满 settleCap（交给下一步判「界面没变」）
    private func settle(_ before: [Int]) async {
        var waited: TimeInterval = 0
        var last = before
        while waited < Self.settleCap {
            await pause(Self.settlePoll)
            waited += Self.settlePoll
            guard let g = await hands.peek() else { return }
            if !ScreenGrid.changed(last, g), ScreenGrid.changed(before, g) { return }
            last = g
        }
    }
}
