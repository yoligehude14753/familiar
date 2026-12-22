// 原生能力模块（FamiliarKit/Sources/FamiliarKit/Node）的单测，main.swift 调 nodeTests()。只放函数，不写顶层语句。
import Foundation

@MainActor
func nodeTests() async {
    let sh = TimeZone(identifier: "Asia/Shanghai")!

    print("推送载荷")
    let msg = PushPayload.parse(["aps": [:], "familiar": ["kind": "message", "session_id": "sd_1", "message_id": "m1"]])
    eq(msg, .message(session: "sd_1", message: "m1"), "消息通知")
    eq(PushPayload.route(msg), "#/chat?s=sd_1", "点消息通知落到那个会话")
    eq(PushPayload.route(PushPayload.parse(["familiar": ["kind": "message", "session_id": "main"]])), "#/chat", "主聊天落到 #/chat")
    let apr = PushPayload.parse(["familiar": ["kind": "approval", "approval_id": "ap 1", "session_id": "main", "payment": true]])
    eq(apr, .approval(id: "ap 1", session: "main", payment: true), "付款审批")
    eq(PushPayload.route(apr), "#/chat?a=ap%201", "点审批落到卡（主聊天不带 s）")
    eq(PushPayload.route(PushPayload.parse(["familiar": ["kind": "approval", "approval_id": "a2", "session_id": "sd_9"]])), "#/chat?s=sd_9&a=a2", "旁聊里的审批")
    eq(PushPayload.parse(["familiar": ["kind": "approval"]]), nil, "审批没 id 不认")
    eq(PushPayload.route(PushPayload.parse(["familiar": ["kind": "login", "request_id": "r1"]])), "#/chat", "登录请求落到主聊天（确认框网页自己弹）")
    eq(PushPayload.parse(["aps": ["alert": "x"]]), nil, "不是 Familiar 的推送")
    eq(PushPayload.dismissKeys(["aps": ["content-available": 1], "familiar": ["dismiss": ["apr:a1", "", 3, "s:main"]]]), ["apr:a1", "s:main"], "静默推送要撤的")
    eq(PushPayload.tokenHex(Data([0x0a, 0xff, 0x01])), "0aff01", "device token 转十六进制")
    let prov = Data("junk\u{0}<?xml version=\"1.0\"?><plist version=\"1.0\"><dict><key>Entitlements</key><dict><key>aps-environment</key><string>development</string></dict></dict></plist>tail".utf8)
    eq(PushPayload.apsEnvironment(provision: prov), "sandbox", "开发描述文件 → sandbox")
    eq(PushPayload.apsEnvironment(provision: nil), "production", "没有描述文件（TestFlight）→ production")
    eq(PushPayload.apsEnvironment(provision: Data(String(decoding: prov, as: UTF8.self).replacingOccurrences(of: "development", with: "production").utf8)), "production", "发布描述文件 → production")

    print("上报队列")
    let dir = FileManager.default.temporaryDirectory.appendingPathComponent("pam-node-test-\(UUID().uuidString)")
    defer { try? FileManager.default.removeItem(at: dir) }
    let ob = NodeOutbox(url: dir.appendingPathComponent("outbox.json"), cap: 3)
    ob.add("calendar", [["event_id": "1"], ["event_id": "2"]])
    ob.add("location", [["latitude": 1.0, "longitude": 2.0]])
    let p1 = ob.publishParams(device: "ios-1", source: "calendar")
    eq(p1?["seqs"] as? [Int], [1, 2], "序号从 1 递增")
    eq(p1?["queue"] as? String, ob.queueID, "带 queue id")
    eq((p1?["items"] as? [[String: Any]])?.count, 2, "带条目")
    ob.ack("calendar", upTo: 1)
    eq(ob.batch("calendar").seqs, [2], "acked 的删掉")
    let ob2 = NodeOutbox(url: dir.appendingPathComponent("outbox.json"), cap: 3)
    eq(ob2.queueID, ob.queueID, "重开读回同一份队列")
    eq(ob2.batch("calendar").seqs, [2], "没送达的留着")
    ob2.add("calendar", [["event_id": "3"], ["event_id": "4"], ["event_id": "5"]])
    eq(ob2.batch("calendar").seqs, [3, 4, 5], "超过上限丢最旧的，序号接着涨")
    eq(ob2.sources, ["calendar", "location"], "有待传的源")
    ob2.add("calendar", [["bad": Date()]])
    eq(ob2.count("calendar"), 3, "不能序列化的不进队列")
    let oldQ = ob2.queueID
    ob2.reset()
    ok(ob2.queueID != oldQ && ob2.sources.isEmpty, "换 Core 后换新队列")
    ok(ob2.publishParams(device: "ios-1", source: "calendar") == nil, "空队列不发")

    print("时间与参数")
    let t = NodeTime.parse("2026-11-12T14:00:00+08:00")!
    ok(!t.allDay, "带偏移的时间")
    eq(NodeTime.iso(t.date, sh), "2026-11-12T14:00:00+08:00", "ISO 带偏移")
    eq(NodeTime.parse("2026-11-12", sh)?.allDay, true, "日期算全天")
    eq(NodeTime.parse("2026-11-12T09:30", sh).map { NodeTime.iso($0.date, sh) }, "2026-11-12T09:30:00+08:00", "不带偏移按本地时区")
    eq(NodeTime.parse("下周三", sh) == nil, true, "认不出回 nil")
    eq((try? PimArgs.items(["x_json": #"[{"a":1}]"#], "x_json"))?.count, 1, "*_json 给 JSON 字符串")
    eq((try? PimArgs.items(["x_json": [["a": 1]]], "x_json"))?.count, 1, "*_json 给数组")
    ok((try? PimArgs.items(["x_json": "[1]"], "x_json")) == nil, "元素不是对象报错")
    ok((try? PimArgs.items([:], "x_json")) == nil, "缺参数报错")
    eq((try? PimArgs.items([:], "x_json", required: false))?.count, 0, "可选参数缺省为空")
    eq(PimArgs.int(["n": "12"], "n"), 12, "数字字符串")
    eq(PimArgs.int(["n": true], "n"), nil, "布尔不当数字")
    let sp = try? PimArgs.span(start: "2026-11-12", end: "2026-11-13", allDay: true, tz: sh)
    eq(sp.map { NodeTime.iso($0.1, sh) }, "2026-11-14T00:00:00+08:00", "全天：end 含当天，存成次日 0 点")
    let sp2 = try? PimArgs.span(start: "2026-11-12T15:00", end: nil, allDay: false, tz: sh)
    eq(sp2.map { NodeTime.iso($0.1, sh) }, "2026-11-12T16:00:00+08:00", "没给 end 默认一小时")
    do { _ = try PimArgs.span(start: "2026-11-12T15:00", end: "2026-11-12T14:00", allDay: false, tz: sh); ok(false, "end 早于 start 报错") }
    catch let e as ItemError { eq(e.message, "end 要晚于 start", "end 早于 start 报错") } catch { ok(false, "end 早于 start 报错") }
    eq(PimArgs.page([1, 2, 3, 4, 5], limit: 2, offset: 2).rows, [3, 4], "翻页")
    eq(PimArgs.page([1, 2, 3], limit: 2, offset: 2).more, false, "最后一页")
    let batch = try? await PimArgs.each([["n": 1], ["n": 2]]) { i, o in
        if i == 1 { throw ItemError("第二条不行") }
        return ["n": o["n"] ?? 0]
    }
    eq(batch?["succeeded"] as? Int, 1, "批量：成功数")
    eq(((batch?["results"] as? [[String: Any]])?.last?["error"]) as? String, "第二条不行", "批量：单项错误记在结果里")
    var whole = false
    do { _ = try await PimArgs.each([[:]]) { _, _ in throw NodeError(code: "permission_denied", message: "没授权") } } catch { whole = (error as? NodeError)?.code == "permission_denied" }
    ok(whole, "批量：整条做不了直接抛")

    print("日历 / 提醒事项 / 通讯录 / 位置")
    let ev = EventRow(id: "E1", title: "评审", start: t.date, end: t.date.addingTimeInterval(3600), allDay: false, location: "3 楼", calendar: "工作", alarms: [15])
    let ej = ev.json(sh)
    eq(ej["start"] as? String, "2026-11-12T14:00:00+08:00", "日程 start")
    eq(ej["end"] as? String, "2026-11-12T15:00:00+08:00", "日程 end")
    eq(ej["has_reminders"] as? Bool, true, "带提醒")
    let day = NodeTime.parse("2026-11-12", sh)!.date
    let allDay = EventRow(id: "E2", title: "出差", start: day, end: day.addingTimeInterval(2 * 86400 - 1), allDay: true).json(sh)
    eq(allDay["start"] as? String, "2026-11-12", "全天 start 写日期")
    eq(allDay["end"] as? String, "2026-11-13", "全天 end 写最后一天")
    ok(ev.matches("3 楼") && !ev.matches("周会"), "日程按关键词搜")
    let rm = ReminderRow(id: "R1", title: "交房租", due: t.date, completed: false, list: "家里", priority: 1, lastUpdated: t.date)
    let ri = rm.item(sh)
    eq(ri["due"] as? String, "2026-11-12T14:00:00+08:00", "提醒事项到期时间")
    eq(ri["priority"] as? Int, 1, "重要")
    eq(ReminderRow(id: "R2", title: "买菜", due: day, dueHasTime: false).item(sh)["due"] as? String, "2026-11-12", "只有日期的提醒")
    eq(rm.command(sh)["status"] as? String, "scheduled", "reminder.list 的状态")
    let c1 = ContactRow(id: "C1", name: "张三", phones: [.init(value: "138 0000 1111", type: "mobile")], emails: [.init(value: "z@x.com", type: "work")])
    let c2 = ContactRow(id: "C2", name: "李四")
    eq((c1.json()["phones"] as? [[String: String]])?.first?["number"], "138 0000 1111", "联系人电话")
    ok(c1.matches("00001111") && c1.matches("z@x") && !c1.matches("王"), "联系人按号码、邮箱、名字搜")
    var c2b = c2; c2b.note = "同学"
    let df = ContactsDiff.diff(old: ["C1": c1.fingerprint, "C2": c2.fingerprint, "C3": "x"], now: [c1, c2b])
    eq(df.changed.map(\.id), ["C2"], "只传变了的联系人")
    eq(df.deleted, ["C3"], "不在了的发删除")
    let dItems = ContactsDiff.items(changed: df.changed, deleted: df.deleted, at: t.date, sh)
    eq(dItems.last?["change"] as? String, "delete", "删除条目")
    eq((try? ContactInput.phones(["phones": ["139", ["number": "010-1", "type": "WORK"], ["number": "x", "type": "fax"]]]))??.map(\.type), ["mobile", "work", "other"], "电话类型")
    ok((try? ContactInput.phones([:])) == .some(nil), "没给电话 = 不改")
    let fp = Fingerprint.diff(old: ["E1": "old", "E9": "gone"], now: ["E1": ej, "E2": allDay])
    eq(fp.changed.count, 2, "日历：变了的和新的都传")
    eq(fp.deleted, ["E9"], "日历：不在了的")
    eq(Fingerprint.diff(old: fp.prints, now: ["E1": ej, "E2": allDay]).changed.count, 0, "日历：没变不传")
    eq(Fingerprint.deletions(["E9"], key: "event_id", at: t.date, sh).first?["deleted_at"] as? String, "2026-11-12T14:00:00+08:00", "删除带时间")
    let l1 = LocationFix(latitude: 31.2304, longitude: 121.4737, accuracy: 65, at: t.date)
    let l2 = LocationFix(latitude: 31.2324, longitude: 121.4737, accuracy: 65, at: t.date.addingTimeInterval(60))
    ok(abs(l1.meters(to: l2) - 222) < 5, "距离")
    ok(LocationFix.worth(l1, last: nil), "第一次报")
    ok(LocationFix.worth(l2, last: l1), "挪了 200 米以上报")
    ok(!LocationFix.worth(LocationFix(latitude: 31.2305, longitude: 121.4737, accuracy: 65, at: t.date.addingTimeInterval(60)), last: l1), "没怎么动不报")
    ok(LocationFix.worth(LocationFix(latitude: 31.2305, longitude: 121.4737, accuracy: 65, at: t.date.addingTimeInterval(1900)), last: l1), "隔半小时报一次")
    ok(!LocationFix.worth(LocationFix(latitude: 31, longitude: 121, accuracy: 3000, at: t.date), last: nil), "精度太差不报")
    eq(l1.item(sh)["timestamp_local"] as? String, "2026-11-12T14:00:00+08:00", "位置时间")

    print("相册")
    let a1 = PhotoAsset(id: "A/L0/001", created: t.date, width: 4032, height: 3024, screenshot: false)
    let a2 = PhotoAsset(id: "B/L0/001", created: t.date.addingTimeInterval(60), width: 1179, height: 2556, screenshot: true)
    let tiny = PhotoAsset(id: "C/L0/001", created: t.date.addingTimeInterval(120), width: 200, height: 200, screenshot: false)
    let n1 = PhotoPlan.name(a1.id)
    ok(n1.range(of: #"^[A-Za-z0-9_-]{1,80}$"#, options: .regularExpression) != nil, "传图名字合规（不带斜杠）")
    eq(PhotoPlan.name(a1.id), n1, "名字稳定")
    eq(PhotoPlan.pick([a1, a2, tiny], seen: []).map(\.id), [a2.id, a1.id], "先近后远，太小的不读")
    eq(PhotoPlan.pick([a1, a2], seen: [PhotoPlan.name(a2.id)]).map(\.id), [a1.id], "读过的跳过")
    eq(PhotoPlan.pick([a1, a2], seen: [], limit: 1).count, 1, "一批有上限")
    ok(PhotoPlan.fit(4032, 3024) == (1568, 1176), "缩到长边 1568")
    ok(PhotoPlan.fit(800, 600) == (800, 600), "小图不放大")
    ok(PhotoPlan.tooLong(1179, 6000) && !PhotoPlan.tooLong(1179, 2556), "长图")
    let it = PhotoPlan.item(a2, ocr: "订单已发货", rawRef: "raw:ios.photos/x.jpg")
    eq(it["dedup_key"] as? String, "image:" + PhotoPlan.name(a2.id), "dedup_key = image:<名字>")
    eq(it["observed_at"] as? Int64, NodeTime.ms(a2.created), "observed_at 毫秒")
    eq(it["text"] as? String, "订单已发货\n[meta] album=截屏; size=1179x2556; type=screenshot", "正文带 [meta]")
    let noText = PhotoPlan.item(a1, ocr: " ", rawRef: nil)
    ok((noText["text"] as? String ?? "").hasSuffix("ocr=none") && noText["raw_ref"] == nil, "没字写 ocr=none，没传图不带 raw_ref")
    eq(ImageSensitive.reason("您的验证码是 384920，5 分钟内有效"), "otp", "验证码不出设备")
    eq(ImageSensitive.reason("向商家付款"), "payment_code", "付款码不出设备")
    eq(ImageSensitive.reason("今天下午开会"), nil, "普通文字照常读")
    let cur = PhotoPlan.cursor(total: 10, done: 3, skipped: 1, oldest: a1.created, newest: a2.created, state: "reading", at: t.date)
    eq(cur["done"], "3", "水位 done")
    eq(cur["newest"], String(NodeTime.ms(a2.created)), "水位 newest 毫秒")
    let seen = PhotoSeen(url: dir.appendingPathComponent("photos.json"))
    seen.bind(owner: "core-a")
    seen.mark([(n1, "r"), ("p2", "s")])
    eq(PhotoSeen(url: dir.appendingPathComponent("photos.json")).names, [n1, "p2"], "读过的存下来")
    eq(seen.skipped, 1, "敏感跳过计数")
    seen.bind(owner: "core-b")
    eq(seen.count, 0, "换了 Core 清空")

    print("快捷指令")
    eq(AskFamiliar.note(" 周五交报告 "), "记一下：周五交报告", "记一下加前缀")
    eq(AskFamiliar.note("记一下：买牛奶"), "记一下：买牛奶", "已有前缀不重复")
    let askID = AskFamiliar.newMessageID()
    ok(askID.range(of: #"^[A-Za-z0-9_.:-]{8,128}$"#, options: .regularExpression) != nil, "问 Familiar 的编号合 Core 的 client_message_id 规则")
    ok(askID != AskFamiliar.newMessageID(), "每次快捷指令运行一个新编号")
    let askParams = AskFamiliar.sendParams("明天下雨吗", messageID: askID)
    eq(askParams["client_message_id"] as? String, askID, "发送带 client_message_id")
    eq(askParams["text"] as? String, "明天下雨吗", "正文原样")
    eq(AskFamiliar.sendParams("明天下雨吗", messageID: askID)["client_message_id"] as? String, askID, "同一次运行里重发用同一个编号")
    let hist: [[String: Any]] = [
        ["message_id": "u0", "role": "user", "text": "早"], ["message_id": "b0", "role": "assistant", "text": "早上好"],
        ["message_id": "u1", "role": "user", "text": "明天下雨吗"],
        ["message_id": "b1", "role": "assistant", "text": "明天有小雨 [[widget:wgt_1]]\n\n\n\n记得带伞"],
    ]
    eq(AskFamiliar.reply(hist, after: "u1"), "明天有小雨 \n\n记得带伞", "取这一轮的回答，去掉卡片记号")
    eq(AskFamiliar.reply(Array(hist.prefix(3)), after: "u1"), nil, "还没回答")
    var streaming = hist; streaming[3]["streaming"] = true
    eq(AskFamiliar.reply(streaming, after: "u1"), nil, "还在写的不算")
    eq(AskFamiliar.reply(hist, after: "nope"), nil, "找不到自己那条")

    print("后台连接与点通知")
    let wake = NodeWake()
    var opens = 0, closes = 0, active = false
    wake.open = { opens += 1 }
    wake.close = { closes += 1 }
    wake.isActive = { active }
    let fake = CoreLink(entry: RosterEntry(core_id: "c", url: "http://192.168.1.8:18810", priority: 0), accessToken: "t", device: DeviceIdentity(nodeID: "ios-1", displayName: "x"))
    Task { @MainActor in try? await Task.sleep(nanoseconds: 50_000_000); wake.attached(fake) }
    let got = try? await wake.with(timeout: 2) { l in l.entry.core_id }
    eq(got, "c", "后台：请 App 连上再做")
    eq(opens, 1, "叫醒了一次")
    eq(closes, 1, "用完 App 仍在后台：断开")
    _ = try? await wake.with { _ in 1 }
    eq(opens, 1, "已连着就直接用")
    wake.detached()
    active = true
    Task { @MainActor in try? await Task.sleep(nanoseconds: 50_000_000); wake.attached(fake) }
    _ = try? await wake.with(timeout: 2) { _ in 1 }
    eq(closes, 1, "前台的连接用完不断")
    wake.detached()
    var timedOut = false
    do { _ = try await wake.with(timeout: 0.1) { _ in 1 } } catch { timedOut = (error as? NodeError)?.code == "offline" }
    ok(timedOut, "连不上就报 offline")
    let route = NodeRoute()
    route.open("#/chat?s=a")
    var went: [String] = []
    route.handler = { went.append($0) }
    route.open("#/chat")
    eq(went, ["#/chat?s=a", "#/chat"], "页面没好时点的通知先存着，好了补走")
}
