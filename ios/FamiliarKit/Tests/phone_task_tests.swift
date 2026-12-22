// iPhone 操控版截图引擎（FamiliarKit/Sources/FamiliarKit/PhoneTask）的单测，main.swift 调 phoneTaskTests()。只放函数和类型，不写顶层语句。
import CoreGraphics
import Foundation

private let screen = CGSize(width: 390, height: 844)

private func view(_ shade: Int, bundle: String = "com.example.chat", elements: [PhoneElement] = [], focused: PhoneElement? = nil, locked: Bool = false) -> PhoneView {
    PhoneView(jpegB64: "IMG\(shade)", imageW: 390, imageH: 844, size: screen, grid: Array(repeating: shade, count: 18 * 32), bundleID: bundle,
              appName: "聊天", elements: elements, focused: focused, locked: locked)
}

/// 假手机：每次 read 给脚本里的下一屏（读完停在最后一屏），记下做过的动作
@MainActor
private final class FakePhoneHands: PhoneHands {
    var screens: [PhoneView]
    var done: [String] = []
    init(_ s: [PhoneView]) { screens = s }
    func read() async -> PhoneView { screens.count > 1 ? screens.removeFirst() : screens[0] }
    func peek() async -> [Int]? { nil }
    func perform(_ a: PhoneAction, on v: PhoneView) async -> PhoneActResult {
        switch a {
        case let .tap(_, _, label, _): done.append("tap:\(label)")
        case let .type(text, _, _, _): done.append("type:\(text)")
        default: done.append(a.describe)
        }
        return PhoneActResult(ok: true)
    }
}

/// 假 Core：按脚本回动作；approve / ask 记下来，按设定回
@MainActor
private final class FakePhoneCore: PhoneCore {
    var replies: [[String: Any]]
    var approveAllowed = true
    var answers: [PhoneAnswer] = []
    var events: [String] = []
    var steps: [[String: Any]] = []
    init(_ r: [[String: Any]]) { replies = r }
    func step(_ req: PhoneTaskRequest, _ ask: PhoneStepAsk) async throws -> PhoneReply {
        steps.append(ask.params(req))
        let r = replies.isEmpty ? ["action": ["action": "infeasible", "reason": "脚本完了"]] : replies.removeFirst()
        return PhoneReply.parse(r)
    }
    func approve(risk: String, label: String, app: String?, appName: String?, reason: String) async throws -> PhoneApproval {
        events.append("card:\(risk):\(label)")
        return approveAllowed ? PhoneApproval(allowed: true, decision: "allow_once") : PhoneApproval(allowed: false, message: "拒绝", decision: "deny")
    }
    func ask(_ kind: AskKind, _ question: String, _ options: [String], foreground: Bool, locked: Bool) async -> PhoneAnswer {
        events.append("ask:\(kind.rawValue):\(locked)")
        return answers.isEmpty ? .close : answers.removeFirst()
    }
    func progress(_ step: Int, _ text: String, app: String?) async {}
}

private func act(_ o: [String: Any], risk: String? = nil) -> [String: Any] {
    var r: [String: Any] = ["action": o, "thought": ""]
    if let risk { r["risk"] = risk }
    return r
}

@MainActor
func phoneTaskTests() async {
    print("iPhone 操控：动作解析")
    eq(PhoneAction.parse(["action": "tap", "x": 500, "y": 300, "label": "发送"]), .tap(x: 500, y: 300, label: "发送", long: false), "点")
    eq(PhoneAction.parse(["action": "tap", "x": 1200, "y": 300]), nil, "坐标出 0–999 不认")
    eq(PhoneAction.parse(["action": "type", "text": "明天见", "x": 500, "y": 900, "enter": true]), .type(text: "明天见", enter: true, x: 500, y: 900), "打字带坐标和回车")
    eq(PhoneAction.parse(["action": "wait", "ms": 99_999]), .wait(ms: 5_000), "wait 最多 5 秒")
    eq(PhoneAction.parse(["action": "ask_user", "question": "哪个？", "options": ["A", "A", "B"]]), .askUser(question: "哪个？", options: ["A", "B"]), "选项去重")
    eq(PhoneAction.parse(["action": "ask_user", "question": "哪个？", "options": ["A"]]), .askUser(question: "哪个？", options: []), "少于 2 个选项当自由回答")
    eq(PhoneAction.parse(["action": "fly"]), nil, "不认识的动作")

    print("iPhone 操控：坐标、元素表、返回")
    let p = PhoneGeometry.point(0, 999, in: screen)
    ok(p.x < 1 && p.y > 843 && p.y < 844, "0–999 换成屏幕点")
    let back = PhoneElement(ref: 1, type: "Button", label: "聊天", frame: CGRect(x: 8, y: 50, width: 60, height: 40))
    let bar = PhoneElement(ref: 2, type: "NavigationBar", label: "张三", frame: CGRect(x: 0, y: 44, width: 390, height: 52))
    let send = PhoneElement(ref: 3, type: "Button", label: "发送", frame: CGRect(x: 320, y: 780, width: 60, height: 40))
    eq(PhoneGeometry.nodes(view(0, elements: [bar, send])), "@e2 NavigationBar \"张三\" (500,82)\n@e3 Button \"发送\" (897,947)", "元素表同安卓一行一个")
    eq(PhoneGeometry.back(view(0, elements: [bar, back, send])), .tap(back.center), "导航栏最左的按钮当返回（写的是上一页标题）")
    let named = PhoneElement(ref: 4, type: "Button", label: "", identifier: "Back", frame: CGRect(x: 4, y: 60, width: 30, height: 30))
    eq(PhoneGeometry.back(view(0, elements: [named])), .tap(named.center), "identifier 是 Back")
    eq(PhoneGeometry.back(view(0, elements: [send])), .swipe(from: CGPoint(x: 2, y: 422), to: CGPoint(x: 273, y: 422)), "没有返回按钮就从左边缘往右滑")
    let long = (1...200).map { PhoneElement(ref: $0, type: "Cell", label: "第 \($0) 行订单", frame: CGRect(x: 0, y: $0 * 4, width: 390, height: 4)) }
    let text = PhoneGeometry.nodes(view(0, elements: long))
    ok(text.count <= 1200 && text.hasSuffix("more nodes not shown; scroll or narrow the range"), "元素表超 1200 字截断并写剩几个")

    print("iPhone 操控：报给 Core 的 phone_control")
    eq(PhoneControl.state(locked: false, automation: .usable, link: nil), "ready", "能用")
    eq(PhoneControl.state(locked: true, automation: .usable, link: "ready"), "locked", "锁屏")
    eq(PhoneControl.state(locked: false, automation: .usable, link: "unpaired"), "unpaired", "接通层的状态优先")
    eq(PhoneControl.state(locked: false, automation: .imageMissing, link: nil), "no_image", "镜像没挂")
    eq(PhoneControl.state(locked: false, automation: .automationRefused, link: nil), "automation_off", "UI 自动化没开")
    eq(PhoneControl.state(locked: false, automation: .passcodeDeclined, link: nil), "passcode", "取消过密码框")
    eq(PhoneControl.state(locked: false, automation: .openFamiliarFirst, link: nil), "open_familiar", "开机后先打开操控版")
    eq(PhoneControl.state(locked: false, automation: .unsupported, link: nil), "unsupported", "系统不支持")

    print("iPhone 操控：护栏")
    let pwd = PhoneElement(ref: 5, type: "SecureTextField", label: "密码", frame: CGRect(x: 20, y: 300, width: 350, height: 44))
    if case .handoff = PhoneGuard.check(.type(text: "x", enter: false, x: 500, y: 380), view(0, elements: [pwd]), coreRisk: nil) { ok(true, "密码框不代输") } else { ok(false, "密码框不代输") }
    let search = PhoneElement(ref: 6, type: "SearchField", label: "搜索", frame: CGRect(x: 20, y: 100, width: 350, height: 36))
    eq(PhoneGuard.check(.type(text: "奶茶", enter: true, x: nil, y: nil), view(0, focused: search), coreRisk: nil), .ok, "搜索框回车不算发送")
    let box = PhoneElement(ref: 7, type: "TextView", label: "说点什么", frame: CGRect(x: 20, y: 780, width: 280, height: 40))
    eq(PhoneGuard.check(.type(text: "明天见", enter: true, x: nil, y: nil), view(0, focused: box), coreRisk: nil),
       .approval(risk: "outbound", label: "回车发送", reason: "在输入框里按回车会把消息发出去"), "输入框回车要批")
    eq(PhoneGuard.check(.tap(x: 1, y: 1, label: "支付", long: false), view(0), coreRisk: "money"),
       .approval(risk: "money", label: "支付", reason: "点「支付」：像是付款（在 聊天）"), "Core 标了 money 出付款审批")
    let alert = PhoneElement(ref: 8, type: "Alert", label: "「聊天」想访问你的通讯录", frame: CGRect(x: 40, y: 300, width: 310, height: 200))
    eq(PhoneGuard.check(.tap(x: 500, y: 500, label: "好", long: false), view(0, bundle: PhoneView.springboard, elements: [alert]), coreRisk: nil),
       .handoff(PhoneGuard.systemConfirm), "系统确认框不替点")
    eq(PhoneGuard.check(.tap(x: 500, y: 500, label: "始终允许", long: false), view(0), coreRisk: nil), .handoff(PhoneGuard.systemConfirm), "「始终允许」不替点")

    print("iPhone 操控：转圈")
    let pb = PageBounce(2)
    var hit: String?
    for _ in 0..<3 { for a in [PhoneAction.tap(x: 500, y: 500, label: "预订", long: false), .back] { hit = pb.add(a) ?? hit } }
    ok(hit?.contains("来回了 3 圈") == true, "预订 → 返回 转 3 圈停")

    print("iPhone 操控：读屏 → 点 → 打字 → 发送前出卡 → 批了再发")
    let hands = FakePhoneHands([view(10), view(60), view(120), view(180), view(240)])
    let core = FakePhoneCore([
        act(["action": "tap", "x": 500, "y": 950, "label": "说点什么"]),
        act(["action": "type", "text": "明天见", "x": 500, "y": 950]),
        act(["action": "tap", "x": 900, "y": 950, "label": "发送"], risk: "outbound"),
        act(["action": "done", "answer": "已发送「明天见」"]),
    ])
    let req = PhoneTaskRequest(goal: "给张三发明天见", runID: "r1", token: "t1", bounceMax: 3)
    let r = await PhoneLoop(hands: hands, core: core, stop: StopSignal(), pause: { _ in }).run(req)
    eq(r.outcome, "done", "做完了")
    eq(r.answer, "已发送「明天见」", "带回答复")
    eq(hands.done, ["tap:说点什么", "type:明天见", "tap:发送"], "批了才点发送")
    eq(core.events, ["card:outbound:发送", "ask:done:false"], "发送前出卡，做完挂着等下一句")
    eq(core.steps.first?["links"] as? Bool, false, "iPhone 不要直达链接")
    eq(core.steps.first?["package"] as? String, "com.example.chat", "前台 App 报 bundle id")
    ok((core.steps.last?["history"] as? [String])?.contains { $0.hasPrefix("点 (900,950) 「发送」 → 界面变了") } == true, "历史里有发送和效果")
    eq(r.json["channel"] as? String, "foreground", "结果 channel=foreground")
    eq(r.json["engine"] as? String, "s1", "结果 engine=s1")

    print("iPhone 操控：拒了不发")
    let h2 = FakePhoneHands([view(10), view(60)])
    let c2 = FakePhoneCore([act(["action": "tap", "x": 900, "y": 950, "label": "发送"], risk: "outbound"),
                       act(["action": "infeasible", "reason": "用户没批准发送"])])
    c2.approveAllowed = false
    let r2 = await PhoneLoop(hands: h2, core: c2, stop: StopSignal(), pause: { _ in }).run(req)
    eq(h2.done, [], "没点发送")
    eq(r2.outcome, "infeasible", "照实结束")
    ok((c2.steps.last?["feedback"] as? String)?.contains("用户没有批准「发送」") == true, "下一步告诉模型没批")

    print("iPhone 操控：手机锁着如实报")
    let h3 = FakePhoneHands([view(10, locked: true)])
    let c3 = FakePhoneCore([])
    c3.answers = [.timeout]
    let r3 = await PhoneLoop(hands: h3, core: c3, stop: StopSignal(), pause: { _ in }).run(req)
    eq(c3.events, ["ask:handover:true"], "交给用户解锁，带 locked")
    eq(r3.outcome, "needs_user", "没等到就照实结束")
    eq(r3.question, PhoneLoop.lockedNote, "说的是锁屏")
    eq(c3.steps.count, 0, "锁着不调模型")
    eq(h3.done, [], "锁着不动手")

    print("iPhone 操控：没推进")
    let h4 = FakePhoneHands([view(10)])
    let c4 = FakePhoneCore(Array(repeating: act(["action": "tap", "x": 100, "y": 100, "label": "x"]), count: 10))
    let r4 = await PhoneLoop(hands: h4, core: c4, stop: StopSignal(), pause: { _ in }).run(req)
    eq(r4.outcome, "failed", "同一屏同一动作做到第 4 次收尾")
    eq(h4.done.count, PhoneLoop.stopAt - 1, "只真做了 3 次")
    ok(r4.message?.contains("重试了 2 次仍不行") == true, "说清卡在哪")

    print("iPhone 操控：停下")
    let stop = StopSignal()
    stop.request("已按要求停下")
    let r5 = await PhoneLoop(hands: FakePhoneHands([view(10)]), core: FakePhoneCore([]), stop: stop, pause: { _ in }).run(req)
    eq(r5.outcome, "stopped", "喊停就停")

    print("iPhone 操控：占用屏幕先问")
    ok(PhoneConsent.needed(front: "com.example.chat", own: "dev.yoli.pam.ios.control"), "开着别的 App 要问")
    ok(!PhoneConsent.needed(front: "dev.yoli.pam.ios.control", own: "dev.yoli.pam.ios.control"), "开着 Familiar 自己不问")
    ok(!PhoneConsent.needed(front: PhoneView.springboard, own: "dev.yoli.pam.ios.control"), "在主屏幕不问")
    ok(PhoneConsent.consented("现在可以") && PhoneConsent.consented("好的"), "同意")
    ok(!PhoneConsent.consented("等我用完再做") && !PhoneConsent.consented("不行"), "不同意")

    print("iPhone 操控：请求参数")
    if case let .success(q) = PhoneTaskRequest.parse(["goal": " 发消息 ", "run_token": "t", "run_id": "r", "constraints": ["别发错人", ""], "waits": ["approve_ms": 90_000]]) {
        eq(q.goal, "发消息", "goal 去空白")
        eq(q.constraints, ["别发错人"], "constraints 去空")
        eq(q.waits.approve, 90, "waits 按毫秒")
    } else { ok(false, "请求参数解析") }
    if case let .failure(e) = PhoneTaskRequest.parse(["goal": "x", "run_id": "r"]) { eq(e.code, "invalid_params", "缺 run_token 报错") } else { ok(false, "缺 run_token 报错") }
}
