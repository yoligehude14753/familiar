// 操控版自动化层的纯逻辑（FamiliarKit/Sources/FamiliarKit/Control）单测；main.swift 调 controlTests()。
import CoreGraphics
import Foundation
import ImageIO

private func el(_ type: String, _ label: String?, _ x: Double, _ y: Double, _ w: Double, _ h: Double, node: Int = 0, end: Int? = nil) -> ScreenElement {
    ScreenElement(type: type, label: label, value: nil, identifier: nil, frame: CGRect(x: x, y: y, width: w, height: h), node: node, end: end ?? node)
}

private func png(width: Int, height: Int, draw: (CGContext) -> Void) -> Data {
    let ctx = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
    draw(ctx)
    let out = NSMutableData()
    let dest = CGImageDestinationCreateWithData(out, "public.png" as CFString, 1, nil)!
    CGImageDestinationAddImage(dest, ctx.makeImage()!, nil)
    CGImageDestinationFinalize(dest)
    return out as Data
}

func controlTests() {
    let screen = CGSize(width: 402, height: 874)

    print("操控版：读 XML 源码")
    let xml = """
    <?xml version="1.0" encoding="UTF-8"?><AppiumAUT><XCUIElementTypeApplication type="XCUIElementTypeApplication" name="设置" label="设置" x="0" y="0" width="402" height="874">\
    <XCUIElementTypeNavigationBar type="XCUIElementTypeNavigationBar" name="设置" label="设置" x="0" y="62" width="402" height="54">\
    <XCUIElementTypeButton type="XCUIElementTypeButton" name="返回" label="返回" x="8" y="70" width="60" height="40" enabled="false"/></XCUIElementTypeNavigationBar>\
    <XCUIElementTypeCell type="XCUIElementTypeCell" name="无线局域网" label="无线局域网" value="家里" x="16" y="200" width="370" height="52" selected="true"/>\
    <XCUIElementTypeTextField type="XCUIElementTypeTextField" name="搜索" label="搜索" x="16" y="130" width="370" height="36" focused="true"/>\
    <XCUIElementTypeOther type="XCUIElementTypeOther" x="0" y="0" width="0" height="0"/></XCUIElementTypeApplication></AppiumAUT>
    """
    let parsed = SourceXML.parse(Data(xml.utf8))
    eq(parsed?.rootLabel, "设置", "根的 label 是 App 名")
    eq(parsed?.elements.map(\.type), ["NavigationBar", "Button", "Cell", "TextField"], "根和没大小的不列，类型去掉前缀")
    eq(parsed?.elements[1].enabled, false, "enabled=false 读出来")
    eq(parsed?.elements[2].selected, true, "selected")
    eq(parsed?.elements[3].focused, true, "focused")
    eq(parsed?.elements[2].text, "无线局域网 = 家里", "label 和 value 合起来")
    ok(parsed.map { $0.elements[0].contains($0.elements[1]) } == true, "导航栏包着返回按钮")
    ok(parsed.map { !$0.elements[0].contains($0.elements[2]) } == true, "导航栏不包单元格")
    eq(parsed?.elements[1].clickable, false, "禁用的按钮不算能点")
    eq(parsed?.elements[2].clickable, true, "单元格能点")
    eq(SourceXML.parse(Data("<不是xml".utf8))?.elements.count ?? 0, 0, "坏的 XML 不崩")

    print("操控版：哪些值得列")
    let listed = ScreenLayout.listable([
        el("Button", "确定", 10, 300, 80, 40), el("Button", "确定", 10, 300, 80, 40),
        el("Other", nil, 0, 0, 402, 874), el("WebView", nil, 0, 100, 402, 600),
        el("Button", "屏幕外", 500, 300, 40, 40), el("StaticText", "灵动岛", 150, 10, 100, 30), el("StaticText", "9:41", 20, 10, 50, 30),
    ], screen: screen)
    eq(listed.map { $0.label ?? "<web>" }, ["确定", "<web>", "9:41"], "重复只列一次、没字的不列（网页视图例外）、屏幕外和灵动岛不列")

    let lean = ScreenLayout.lean([
        el("Cell", "张三 今天去爬山了", 0, 100, 402, 80, node: 1, end: 3),
        el("StaticText", "今天去爬山了", 10, 120, 300, 20, node: 2),
        el("Button", "点赞", 300, 150, 40, 20, node: 3),
        el("Other", "发送", 0, 800, 402, 60, node: 4, end: 5),
        el("Button", "发送", 340, 810, 50, 40, node: 5),
        el("ScrollBar", "垂直滚动条", 396, 100, 4, 600, node: 6),
    ])
    eq(lean.map { "\($0.type)·\($0.label!)" }, ["Cell·张三 今天去爬山了", "Button·点赞", "Button·发送"], "去掉外层说过的字、和按钮同话的容器、滚动条")
    let long = el("Cell", String(repeating: "长", count: 80), 0, 100, 402, 300, node: 1, end: 2)
    ok(ScreenLayout.isCollapsed(long, in: [long, el("Image", nil, 0, 100, 40, 40, node: 2)]), "字多、里面没有有字的元素：收起的")
    ok(!ScreenLayout.isCollapsed(long, in: [long, el("Button", "赞", 0, 100, 40, 40, node: 2)]), "里面有按钮就不算")

    print("操控版：编号保持稳定")
    let numbering = ScreenNumbering()
    let a = el("Button", "外卖", 20, 200, 80, 40), b = el("Button", "超市", 120, 200, 80, 40), c = el("Button", "药店", 220, 200, 80, 40)
    let d = el("Button", "跑腿", 320, 200, 60, 40)
    var r = numbering.number([a, b, c], all: [a, b, c], bundleID: "com.example.food", treeRead: true, picture: nil, screen: screen)
    eq(r.controls.map(\.ref), [1, 2, 3], "第一次从 1 编")
    eq(r.renumbered, false, "第一次不算重编")
    ok(r.change == nil, "第一次没有前后比较")
    var b2 = b; b2.frame.origin.y = 260
    r = numbering.number([d, a, b2, c], all: [], bundleID: "com.example.food", treeRead: true, picture: nil, screen: screen)
    eq(r.controls.map(\.ref), [4, 1, 2, 3], "还在的保留编号，新来的往后排")
    eq(r.controls.map(\.mark), [.new, .same, .moved, .same], "新的 / 没动 / 挪了")
    eq(r.change?.elementsChanged, true, "元素变了")
    r = numbering.number([d, a, b2, c], all: [], bundleID: "com.example.food", treeRead: true, picture: nil, screen: screen)
    eq(r.change?.elementsChanged, false, "一样的一屏：没变")
    eq(r.change?.changed, false, "没有图时只看元素")
    let ocr = ScreenElement(type: "Text", label: "识字来的", value: nil, identifier: nil, frame: CGRect(x: 10, y: 500, width: 100, height: 20), fromPicture: true)
    r = numbering.number([ocr], all: [], bundleID: "com.example.food", treeRead: false, picture: nil, screen: screen)
    eq(r.controls.map(\.ref), [5], "树没读到：识字的接着往后编，不从 1 开始")
    ok(r.controls[0].clickable, "识字来的算能点")
    let e = el("Button", "全部", 20, 600, 80, 40)
    r = numbering.number([a, b2, c, d, e], all: [], bundleID: "com.example.food", treeRead: true, picture: nil, screen: screen)
    eq(r.controls.map(\.ref), [1, 2, 3, 4, 6], "再读到树：旧编号还在，新的不和识字的撞")
    r = numbering.number([a, b2], all: [], bundleID: "com.example.other", treeRead: true, picture: nil, screen: screen)
    eq(r.controls.map(\.ref), [1, 2], "换了 App 从 1 重编")
    eq(r.renumbered, true, "换 App 算重编")
    let many = (0..<10).map { el("Cell", "第\($0)行", 0, Double(100 + $0 * 50), 402, 44) }
    _ = numbering.number(many, all: [], bundleID: "com.example.other", treeRead: true, picture: nil, screen: screen)
    let others = [many[0], many[1]] + (10..<20).map { el("Cell", "第\($0)行", 0, Double(100 + $0 * 20), 402, 44) }
    r = numbering.number(others, all: [], bundleID: "com.example.other", treeRead: true, picture: nil, screen: screen)
    eq(r.renumbered, true, "旧编号留下不到 30%：新的一屏")
    eq(r.controls.first?.ref, 1, "新的一屏从 1 开始")
    numbering.reset()
    r = numbering.number([c], all: [], bundleID: "com.example.other", treeRead: true, picture: nil, screen: screen)
    eq(r.controls.map(\.ref), [1], "reset 后从 1")
    eq(r.renumbered, false, "reset 后第一次不算重编")

    print("操控版：截图识字")
    let lines = [PictureLine(text: "下面一行", box: CGRect(x: 0.1, y: 0.5, width: 0.3, height: 0.02)),
                 PictureLine(text: "上面一行", box: CGRect(x: 0.1, y: 0.2, width: 0.3, height: 0.02)),
                 PictureLine(text: "", box: CGRect(x: 0, y: 0, width: 0.1, height: 0.1))]
    let fromPicture = PictureText.elements(lines, screen: CGSize(width: 400, height: 1000))
    eq(fromPicture.map(\.label!), ["上面一行", "下面一行"], "识出来的字从上到下，空的不要")
    eq(fromPicture.first?.frame, CGRect(x: 40, y: 200, width: 120, height: 20), "比例换成点")
    ok(fromPicture.allSatisfy { $0.fromPicture && $0.clickable && $0.type == "Text" }, "识字来的能点")
    let holder = el("Cell", String(repeating: "帖", count: 70), 0, 150, 400, 200, node: 3, end: 3)
    let other = el("Button", "发", 0, 900, 400, 60, node: 7)
    let withInside = PictureText.inserted(into: [holder, other], collapsed: [3], lines: lines, screen: CGSize(width: 400, height: 1000))
    eq(withInside.map(\.label!), [holder.label!, "上面一行", "发"], "收起元素里的字插在它后面，别处的字不要")
    eq(PictureText.inserted(into: [other], collapsed: [], lines: lines, screen: CGSize(width: 400, height: 1000)).count, 1, "没有收起的元素不动")

    print("操控版：截图前后比较")
    let white = PictureSketch(cells: [UInt8](repeating: 255, count: 32 * 64))
    var blink = white.cells; blink[100] = 0
    ok(!PictureSketch(cells: blink).differs(from: white), "一个格子变（光标闪）不算变")
    var sheet = white.cells
    for i in (32 * 32)..<(32 * 64) { sheet[i] = 40 }
    let sheetChange = PictureSketch(cells: sheet).change(from: white)
    eq(sheetChange?.share, 0.5, "下半屏弹出卡：一半格子变了")
    eq(sheetChange?.y, 0.5, "变动从一半高度开始")
    ok(PictureSketch(cells: sheet).differs(from: white), "算变了")
    let img1 = png(width: 120, height: 260) { $0.setFillColor(gray: 1, alpha: 1); $0.fill(CGRect(x: 0, y: 0, width: 120, height: 260)) }
    let img2 = png(width: 120, height: 260) { ctx in
        ctx.setFillColor(gray: 1, alpha: 1); ctx.fill(CGRect(x: 0, y: 0, width: 120, height: 260))
        ctx.setFillColor(gray: 0, alpha: 1); ctx.fill(CGRect(x: 0, y: 0, width: 120, height: 130))
    }
    let s1 = PictureSketch(image: img1), s2 = PictureSketch(image: img2)
    eq(s1.cells.count, 32 * 64, "PNG 解成 32×64 灰度")
    ok(s2.differs(from: s1), "真图：下半变黑算变了")
    ok(!PictureSketch(image: img1).differs(from: s1), "同一张图不算变")
    ok(PictureSketch(image: Data("abc".utf8)).hash != nil, "解不开的图退回字节指纹")
    _ = numbering.number([a], all: [], bundleID: "x", treeRead: true, picture: s1, screen: screen)
    r = numbering.number([a], all: [], bundleID: "x", treeRead: true, picture: s2, screen: screen)
    eq(r.change?.elementsChanged, false, "元素一样")
    eq(r.change?.pictureChanged, true, "只有图变了")
    ok((r.change?.pictureShare ?? 0) > 0.4, "变了的比例")
    ok(r.change?.changed == true, "算变了")
    ok((r.change?.pictureBox?.height ?? 0) > 400, "变动范围换成点")

    print("操控版：截图缩小")
    let shot = Screenshot(data: png(width: 1206, height: 2622) { $0.setFillColor(gray: 0.5, alpha: 1); $0.fill(CGRect(x: 0, y: 0, width: 1206, height: 2622)) }, pointWidth: 402)
    eq(shot?.pixelWidth, 1206, "像素宽")
    eq(shot?.scale, 3, "3 倍屏")
    eq(shot?.mime, "image/png", "PNG")
    let small = shot?.jpeg(maxWidth: 402, quality: 0.6)
    let smallShot = small.flatMap { Screenshot(data: $0, pointWidth: 402) }
    eq(smallShot?.pixelWidth, 402, "缩到 402 宽")
    eq(smallShot?.mime, "image/jpeg", "JPEG")
    ok(Screenshot(data: Data("x".utf8), pointWidth: 402) == nil, "不是图回 nil")

    print("操控版：人手处理")
    var h = Humanize(seed: 42)
    var pressOK = true, contactOK = true, insideOK = true
    let frame = CGRect(x: 100, y: 200, width: 80, height: 40)
    for _ in 0..<500 {
        let tap = h.tap(at: CGPoint(x: 140, y: 220))
        let press = tap.last!.t
        if press < 0.05 || press > 0.14 { pressOK = false }
        if abs(tap[0].x - 140) > 2 || abs(tap[0].y - 220) > 2 { contactOK = false }
        let inside = h.tap(at: CGPoint(x: 140, y: 220), within: frame)[0]
        if inside.x < 120 || inside.x > 160 || inside.y < 210 || inside.y > 230 { insideOK = false }
    }
    ok(pressOK, "按住 50–140 ms")
    ok(contactOK, "落点偏不超过 2 点")
    ok(insideOK, "给了元素范围就留在中间一半")
    var presses = (0..<1000).map { _ in h.tap(at: CGPoint(x: 0, y: 0)).last!.t }.sorted()
    ok(abs(presses[500] - 0.075) < 0.008, "按住时长中位约 75 ms（\(Int(presses[500] * 1000)) ms）")
    presses = []
    let lp = h.longPress(at: CGPoint(x: 50, y: 50), seconds: 1.2)
    eq(lp.last?.t, 1.2, "长按时长照给的")
    let drag = h.drag(from: CGPoint(x: 200, y: 700), to: CGPoint(x: 200, y: 200), seconds: 0.4, rest: 0.2)
    ok(zip(drag, drag.dropFirst()).allSatisfy { $0.t <= $1.t }, "拖动时间单调")
    ok(drag.count > 20, "约 16 ms 一个采样")
    eq(drag[drag.count - 1].x, drag[drag.count - 2].x, "停稳后手指不动")
    ok(abs(drag.last!.y - 200) < 2, "拖到终点附近")
    ok(drag.map(\.x).contains { abs($0 - 200) > 0.5 }, "有侧弧，不是直线")
    let flick = h.drag(from: CGPoint(x: 200, y: 700), to: CGPoint(x: 200, y: 200), seconds: 0.25)
    let n = flick.count
    let lastSpeed = abs(flick[n - 1].y - flick[n - 2].y) / max(0.001, flick[n - 1].t - flick[n - 2].t)
    let meanSpeed = 500 / 0.25
    ok(lastSpeed > meanSpeed, "甩：抬起时比平均快（\(Int(lastSpeed)) > \(Int(meanSpeed)) 点/秒）")
    var plain = Humanize(enabled: false)
    eq(plain.tap(at: CGPoint(x: 10, y: 20)), [TouchSample(x: 10, y: 20, t: 0), TouchSample(x: 10, y: 20, t: 0.05)], "关掉时就是两点 50 ms")
    eq(plain.drag(from: CGPoint(x: 0, y: 0), to: CGPoint(x: 0, y: 100), seconds: 0.3).count, 2, "关掉时拖动两点")
    eq(plain.typing("hello"), [Humanize.Burst(text: "hello", frequency: 120, gapBefore: 0)], "关掉时整段每秒 120 字")
    let pinch = h.pinch(at: CGPoint(x: 200, y: 400), from: 40, to: 120, seconds: 0.5)
    eq(pinch.count, 2, "捏合两指")
    let text = "Hello world, 你好世界今天天气不错 123"
    let bursts = h.typing(text)
    eq(bursts.map(\.text).joined(), text, "分段拼回原文")
    ok(bursts.count > 3, "按词分段")
    ok(bursts.allSatisfy { (12...40).contains($0.frequency) }, "短文本每秒 12–40 字")
    ok(bursts.first?.gapBefore == 0, "第一段不停")
    let cjk = h.typing("今天天气不错我们去公园")
    ok(cjk.dropLast().allSatisfy { $0.text.count >= 2 } && cjk.count >= 2, "中文满 2 字起随机断开，不是一整段")
    eq(cjk.map(\.text).joined(), "今天天气不错我们去公园", "中文分段拼回原文")
    let longText = String(repeating: "abcdefghij ", count: 8)
    ok(h.typing(longText).allSatisfy { (40...80).contains($0.frequency) }, "长文本每秒 40–80 字")
    let merged = Humanize.merged(bursts, into: 2)
    eq(merged.count, 2, "合成 2 段")
    eq(merged.map(\.text).joined(), text, "合了照样是原文")
    var h1 = Humanize(seed: 7), h2 = Humanize(seed: 7)
    eq(h1.tap(at: CGPoint(x: 1, y: 1)), h2.tap(at: CGPoint(x: 1, y: 1)), "同一个种子同样的结果")
    ok(Humanize.minimumJerk(0) == 0 && Humanize.minimumJerk(1) == 1 && abs(Humanize.minimumJerk(0.5) - 0.5) < 1e-9, "最小加加速度两头 0、1，中点 0.5")
    ok(Humanize.flick(1) == 1, "甩的曲线到终点")

    print("操控版：方法签名检查")
    let touch = ABISignature("@", ["{CGPoint=dd}", "d"])
    eq(touch.check(returnType: "@", arguments: ["{CGPoint=dd}", "d"]), .ok, "一样：可以调")
    eq(touch.check(returnType: nil, arguments: nil), .missing, "没有这个方法")
    eq(touch.check(returnType: "@", arguments: ["{CGPoint=ff}", "d"]), .mismatch(expected: "@({CGPoint=dd},d)", actual: "@({CGPoint=ff},d)"), "参数类型不同：不调")
    eq(touch.check(returnType: "@", arguments: ["{CGPoint=dd}"]), .mismatch(expected: "@({CGPoint=dd},d)", actual: "@({CGPoint=dd})"), "参数个数不同")
    eq(touch.check(returnType: "v", arguments: ["{CGPoint=dd}", "d"]), .mismatch(expected: "@({CGPoint=dd},d)", actual: "v({CGPoint=dd},d)"), "返回值不同")
    let typing = ABISignature(returns: ["v"], arguments: [["@"], ["d"], ["Q", "q"], ["B", "c"]])
    eq(typing.check(returnType: "v", arguments: ["@", "d", "q", "c"]), .ok, "有无符号整数、B/c 都认")
    eq(typing.check(returnType: "v", arguments: ["@", "d", "i", "B"]), .mismatch(expected: "v(@,d,Q|q,B|c)", actual: "v(@,d,i,B)"), "32 位整数不认")

    print("操控版：60 秒空闲")
    var idle = IdleClock(idleSeconds: 60)
    ok(!idle.shouldStandBy(now: 1000, sessionOpen: true), "没调用过不歇")
    idle.began(at: 0)
    ok(!idle.shouldStandBy(now: 100, sessionOpen: true), "调用还在跑不歇")
    idle.ended(at: 10)
    ok(!idle.shouldStandBy(now: 69, sessionOpen: true), "59 秒不歇")
    ok(idle.shouldStandBy(now: 70, sessionOpen: true), "60 秒歇")
    ok(!idle.shouldStandBy(now: 70, sessionOpen: false), "会话没开不用歇")
    idle.idleSeconds = 0
    ok(!idle.shouldStandBy(now: 1e6, sessionOpen: true), "0 = 不歇")

    print("操控版：开会话的闸门")
    var gate = OpenGate()
    eq(gate.begin(), nil, "第一次可以开")
    eq(gate.begin(), "open_under_way", "同时只开一个")
    gate.finish(ok: false, passcodeMissed: true)
    eq(gate.begin(), "passcode_declined", "没输密码后不再自己开")
    gate.declined = false
    gate.inFront = false
    eq(gate.begin(), "open_familiar_first", "开机后第一次要在前台")
    gate.inFront = true
    eq(gate.begin(), nil, "回前台可以开")
    gate.finish(ok: true, passcodeMissed: false)
    gate.inFront = false
    eq(gate.begin(), nil, "开过一次之后在后台也能开")
    eq(gate.begin(), nil, "开过一次之后不再限制并发")
    ok(OpenGate.passcodeMissed(waitedForPasscode: false, detail: "Timed out while Enabling Automation Mode"), "iOS 说开自动化超时：没输密码")
    ok(!OpenGate.passcodeMissed(waitedForPasscode: false, detail: "something else"), "别的错不算")

    print("操控版：开会话失败归类")
    eq(PrepareFailure.classify(code: "developer_framework_unavailable", detail: "", domainKnown: true), .developerImageMissing, "库加载不了：镜像没挂")
    eq(PrepareFailure.classify(code: "automation_api_unavailable", detail: "", domainKnown: true), .apiMismatch(["automation_api_unavailable"]), "接口没有：版本对不上")
    eq(PrepareFailure.classify(code: "session_timeout", detail: "", domainKnown: true), .failed(code: "session_timeout", detail: ""), "超时：一时的失败")
    eq(PrepareFailure.classify(code: "XCTDaemonErrorDomain 7", detail: "not allowed", domainKnown: false), .automationRefused(code: "XCTDaemonErrorDomain 7", detail: "not allowed"), "系统拒开自动化模式")
    eq(PrepareFailure.classify(code: "passcode_declined", detail: "", domainKnown: true), .passcodeDeclined, "闸门：取消过密码")
    ok(PrepareFailure.isLasting(.apiMismatch([])), "版本对不上不重试")
    ok(!PrepareFailure.isLasting(.developerImageMissing), "镜像挂上就好")

    eq(AutomationUnavailable.developerImageMissing.code, "developer_framework_unavailable", "镜像没挂的 code")
    eq(AutomationUnavailable.apiMismatch(["a", "b"]).detail, "a; b", "签名对不上的明细")
    eq(AutomationUnavailable.automationRefused(code: "X 1", detail: "").detail, nil, "空明细回 nil")

    print("操控版：按键 / 开关 App 的结果")
    eq(NativeFailure.outcome(nil, ms: 5), ActionOutcome(delivery: .sent, code: nil, detail: nil, ms: 5), "nil 是做了")
    eq(NativeFailure.outcome("unknown_button", ms: 0).delivery, .notSent, "参数不对：没发")
    eq(NativeFailure.outcome("session_api_unavailable", ms: 0).delivery, .notSent, "接口没有：没发")
    eq(NativeFailure.outcome("no_reply", ms: 0), ActionOutcome(delivery: .unknown, code: "reply_timeout", detail: "no reply from testmanagerd", ms: 0), "没回音：不知道")
    eq(NativeFailure.outcome("not_in_front", ms: 0).delivery, .unknown, "开了没到前台：不知道")
    eq(NativeFailure.outcome("NSInvalidArgumentException: bad", ms: 0).code, "exception", "抛异常：没发")
    let daemon = NativeFailure.outcome("The application could not be launched", ms: 0)
    eq(daemon.delivery, .unknown, "testmanagerd 回的错：不知道")
    eq(daemon.code, "reply_error", "testmanagerd 回的错的 code")

    print("操控版：选哪条路")
    eq(BackendChoice.pick(osMajor: 17), .unsupported, "iOS 17 不支持")
    eq(BackendChoice.pick(osMajor: 18), .xctest, "iOS 18 走 XCTest")
    eq(BackendChoice.pick(osMajor: 26), .xctest, "iOS 26 走 XCTest")
    eq(BackendChoice.pick(osMajor: 27), .nativeServices, "iOS 27 走原生服务")
    eq(BackendChoice.pick(osMajor: 27, preferXCTest: true), .xctest, "iOS 27 可以强制走 XCTest")
}
