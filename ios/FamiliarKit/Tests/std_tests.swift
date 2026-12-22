// 标准版补的原生能力（提醒事项补齐、围栏、健康、闹钟、电量网络、剪贴板、分享、首次同步分批）里的纯逻辑单测，main.swift 调 stdTests()。只放函数。
import Foundation

@MainActor
func stdTests() async {
    let sh = TimeZone(identifier: "Asia/Shanghai")!
    var cal = Calendar(identifier: .gregorian)
    cal.timeZone = sh

    print("提醒事项参数")
    eq(ReminderArgs.repeatOf(nil), "none", "不给 repeat 是一次性")
    eq(ReminderArgs.repeatOf(" Once "), "none", "once 认作 none")
    eq(ReminderArgs.repeatOf("day"), "daily", "day 认作 daily")
    eq(ReminderArgs.repeatOf("WEEK"), "weekly", "week 认作 weekly")
    eq(ReminderArgs.repeatOf("monthly"), nil, "monthly 不认")
    eq(ReminderArgs.snoozeMinutes([:]), 10, "推迟默认 10 分钟")
    eq(ReminderArgs.snoozeMinutes(["minutes": 0]), 1, "推迟至少 1 分钟")
    eq(ReminderArgs.snoozeMinutes(["minutes": "5000"]), 1440, "推迟最多一天")
    let now = NodeTime.parse("2026-11-12T22:00:00+08:00", sh)!.date
    let past = NodeTime.parse("2026-11-10T08:30:00+08:00", sh)!
    do {
        _ = try ReminderArgs.futureOrFail(past, repeat: "none", now: now, calendar: cal)
        ok(false, "一次性的过去时间要报错")
    } catch let e as ItemError {
        ok(e.message.contains("已经过去"), "一次性的过去时间报错")
    } catch { ok(false, "错误类型") }
    eq(NodeTime.iso(try! ReminderArgs.futureOrFail(past, repeat: "daily", now: now, calendar: cal), sh), "2026-11-13T08:30:00+08:00", "每天的顺延到明早同一钟点")
    eq(NodeTime.iso(try! ReminderArgs.futureOrFail(past, repeat: "weekly", now: now, calendar: cal), sh), "2026-11-17T08:30:00+08:00", "每周的顺延到下周同一天")
    let longAgo = NodeTime.parse("2025-01-01T07:00:00+08:00", sh)!
    eq(NodeTime.iso(ReminderArgs.nextOccurrence(longAgo.date, repeat: "daily", now: now, calendar: cal), sh), "2026-11-13T07:00:00+08:00", "很久以前的每天提醒一次跳到明天")
    let future = NodeTime.parse("2026-11-20T09:00:00+08:00", sh)!
    eq(try! ReminderArgs.futureOrFail(future, repeat: "none", now: now, calendar: cal), future.date, "将来的时间原样")
    let today = NodeTime.parse("2026-11-12", sh)!
    eq(try! ReminderArgs.futureOrFail(today, repeat: "none", now: now, calendar: cal), today.date, "全天的不算过去")
    do { _ = try ReminderArgs.id(["reminder_id": "  "]); ok(false, "空 id 要报错") } catch { ok(error is ItemError, "空 reminder_id 报错") }
    let suite = "pam-std-test-\(UUID().uuidString)"
    let ud = UserDefaults(suiteName: suite)!
    defer { ud.removePersistentDomain(forName: suite) }
    let ledger = ReminderLedger(defaults: ud)
    ledger.add("a"); ledger.add("b"); ledger.add("a")
    eq(ledger.ids, ["a", "b"], "记下 Familiar 建的提醒，不重复")
    ledger.remove("a")
    eq(ledger.ids, ["b"], "删了的划掉")
    ledger.clear()
    eq(ledger.ids, [], "全删后清空")

    print("电量和网络")
    let b = DeviceState.battery(level: 0.374, charging: true, lowPower: false, at: now, sh)
    eq(b["level"] as? Int, 37, "电量取整成百分比")
    eq(b["charging"] as? Bool, true, "充电中")
    eq(b["timestamp_local"] as? String, "2026-11-12T22:00:00+08:00", "读取时刻本地时间")
    ok(b["temperature_c"] == nil && b["plugged"] == nil, "iPhone 给不了的字段不给")
    ok(DeviceState.battery(level: -1, charging: false, lowPower: true, at: now, sh)["level"] is NSNull, "读不到电量为 null")
    let off = DeviceState.network(online: false, type: "wifi", metered: true, wifi: true, cellular: false)
    eq(off["type"] as? String, "none", "没网时 type=none")
    eq(off["metered"] as? Bool, false, "没网时不算计费")
    eq(DeviceState.network(online: true, type: "cellular", metered: true, wifi: false, cellular: true)["metered"] as? Bool, true, "蜂窝算计费")

    print("首次同步分批")
    let items: [String: [String: Any]] = ["c": ["id": "c"], "a": ["id": "a"], "b": ["id": "b", "v": 1]]
    eq(BackfillPlan.pending(now: items, sent: [:]), ["a", "b", "c"], "都没发过：全部按 id 排")
    eq(BackfillPlan.pending(now: items, sent: ["a": Fingerprint.of(["id": "a"]), "b": "old"]), ["b", "c"], "发过且没变的跳过，变了的重发")
    eq(BackfillPlan.batch(nil), 100, "旧 Core 没给节奏：一批 100")
    eq(BackfillPlan.batch(["batch": 500]), 200, "一批最多 200（Core 单次上限）")
    eq(BackfillPlan.batch(["batch": 0]), 1, "一批至少 1")
    eq(BackfillPlan.wait(nil), 5, "旧 Core 没给：歇 5 秒")
    eq(BackfillPlan.wait(["wait_ms": 60_000, "yield": true]), 60, "用户在用时照 Core 歇 60 秒")
    eq(BackfillPlan.wait(["wait_ms": 9_000_000]), 600, "最多歇 10 分钟")
    ok(BackfillPlan.goOn(wait: 5, now: now, deadline: now.addingTimeInterval(120)), "前台时间够：接着发")
    ok(!BackfillPlan.goOn(wait: 60, now: now, deadline: now.addingTimeInterval(20)), "后台刷新歇不起：停，下次接着发")

    print("地理围栏")
    func badFence(_ p: [String: Any]) -> String? { do { _ = try FenceRequest.parse(p); return nil } catch let e as NodeError { return e.code + ":" + e.message } catch { return "?" } }
    ok(badFence([:])?.contains("缺少 label") == true, "缺 label")
    ok(badFence(["label": "家"])?.contains("address") == true, "没地址也没坐标")
    ok(badFence(["label": "家", "latitude": 31.2])?.contains("一起给") == true, "经纬度要一起给")
    ok(badFence(["label": "家", "latitude": 91, "longitude": 0])?.contains("-90") == true, "纬度越界")
    ok(badFence(["label": "家", "address": "x", "radius_meters": 0])?.contains("radius") == true, "半径越界")
    ok(badFence(["label": "家", "address": "x", "trigger": "stay"])?.contains("trigger") == true, "trigger 不认")
    let fr = try! FenceRequest.parse(["label": " 公司 ", "latitude": "31.23", "longitude": 121.47, "trigger": "enter_exit", "persistent": true])
    eq(fr.label, "公司", "label 去空白")
    eq(fr.latitude, 31.23, "纬度可以是字符串")
    eq(fr.trigger, "both", "enter_exit 认作 both")
    eq(fr.radius, 150, "半径默认 150")
    ok(fr.persistent, "persistent")
    let fence = Fence(id: "gf_1", label: "公司", latitude: 31.23, longitude: 121.47, trigger: "enter", createdAt: now)
    ok(fence.fires(entering: true) && !fence.fires(entering: false), "enter 只算进入")
    ok(Fence(id: "x", label: "", latitude: 0, longitude: 0, trigger: "both", createdAt: now).fires(entering: false), "both 离开也算")
    ok(!Fence(id: "x", label: "", latitude: 0, longitude: 0, trigger: "exit", createdAt: now).fires(entering: true), "exit 进入不算")
    let ev = fence.event(entering: true, at: now, sh)
    eq(ev["event"] as? String, "enter", "事件 enter")
    eq(ev["timestamp_local"] as? String, "2026-11-12T22:00:00+08:00", "事件时间本地")
    eq(Set(ev.keys), ["id", "label", "event", "timestamp_local", "latitude", "longitude"], "事件字段同 Android")
    eq(fence.notice(entering: false).body, "你已离开「公司」附近", "离开的通知")
    eq(fence.view(sh)["created_at_local"] as? String, "2026-11-12T22:00:00+08:00", "列表带创建时间")
    ok(fence.view(sh)["notification_label"] is NSNull, "没设通知标题为 null")
    ok(FenceRequest.warnings(always: true, enabled: true, insideNow: false, trigger: "enter", radius: 150) == nil, "都正常没有 warning")
    ok(FenceRequest.warnings(always: false, enabled: true, insideNow: true, trigger: "enter", radius: 50)?.contains("始终") == true, "没给始终定位要提醒")
    ok(FenceRequest.warnings(always: true, enabled: true, insideNow: true, trigger: "exit", radius: 150) == nil, "只看离开时人在里面不用提醒")
    let dir = FileManager.default.temporaryDirectory.appendingPathComponent("pam-std-test-\(UUID().uuidString)")
    defer { try? FileManager.default.removeItem(at: dir) }
    let fs = FenceStore(url: dir.appendingPathComponent("geofences.json"))
    fs.add(fence)
    fs.add(Fence(id: "gf_2", label: "家", latitude: 1, longitude: 2, radius: 200, trigger: "both", persistent: true, notificationLabel: "到家了", createdAt: now))
    let fs2 = FenceStore(url: dir.appendingPathComponent("geofences.json"))
    eq(fs2.all, fs.all, "围栏表存盘读回一样")
    eq(fs2.remove("gf_1")?.label, "公司", "删掉返回那条")
    eq(FenceStore(url: dir.appendingPathComponent("geofences.json")).all.map(\.id), ["gf_2"], "删了存盘")
    ok(fs2.remove("nope") == nil, "删不存在的回 nil")
    ok(FenceStore.newID(now).hasPrefix("gf_"), "围栏 id 前缀 gf_")
    let loc = LocationFix(latitude: 31.2, longitude: 121.4, accuracy: 30, at: now.addingTimeInterval(-90)).command(now: now, stale: true, sh)
    eq(loc["age_seconds"] as? Int, 90, "location.get 带 age_seconds")
    eq(loc["stale"] as? Bool, true, "缓存位置标 stale")

    print("健康")
    eq(try! HealthArgs.metrics(["metrics": "steps, HR，spo2"]), ["steps", "heart_rate", "oxygen_saturation"], "逗号分隔 + 别名")
    eq(try! HealthArgs.metrics(["metrics": "[\"sleep\",\"sleep\",\"workout\"]"]), ["sleep", "exercise"], "JSON 字符串、去重")
    eq(try! HealthArgs.metrics(["metrics": ["all"]]).count, 10, "all 是全部 10 项")
    func badHealth(_ p: [String: Any]) -> String? { do { _ = try HealthArgs.metrics(p); return nil } catch let e as NodeError { return e.message } catch { return "?" } }
    ok(badHealth([:])?.contains("缺少 metrics") == true, "缺 metrics")
    ok(badHealth(["metrics": "blood_sugar"])?.contains("不支持") == true, "不认的指标")
    let hq = try! HealthArgs.query([:], now: now, calendar: cal)
    eq(NodeTime.iso(hq.from, sh), "2026-11-12T00:00:00+08:00", "默认从今天 0 点")
    eq(hq.to, now, "默认到现在")
    ok(hq.aggregate && hq.limit == 200, "默认汇总、200 条")
    let hq2 = try! HealthArgs.query(["start_date": "2026-11-01", "end_date": "2026-11-10", "aggregate": false, "limit": 5000], now: now, calendar: cal)
    eq(NodeTime.iso(hq2.to, sh), "2026-11-11T00:00:00+08:00", "只给日期的 end_date 含当天")
    eq(hq2.limit, 1000, "limit 最多 1000")
    eq(NodeTime.iso(try! HealthArgs.query(["end_date": "2027-01-01"], now: now, calendar: cal).to, sh), "2026-11-12T22:00:00+08:00", "结束晚于现在按现在")
    do { _ = try HealthArgs.query(["start_date": "2026-01-01"], now: now, calendar: cal); ok(false, "超过 92 天要报错") } catch { ok("\(error)".contains("92"), "汇总最长 92 天") }
    do { _ = try HealthArgs.query(["start_date": "2026-11-13"], now: now, calendar: cal); ok(false, "开始在未来要报错") } catch { ok(true, "开始在未来报错") }
    let dly = HealthArgs.daily("steps", [("2026-11-11", 8000.4), ("2026-11-12", 0), ("2026-11-10", 120.6)])
    eq(dly["total"] as? Int, 8121, "步数合计取整")
    eq(dly["count"] as? Int, 2, "0 步的天不列")
    eq((HealthArgs.daily("distance", [("2026-11-12", 1234.56)])["total"] as? Double), 1234.6, "距离保留一位")
    eq(HealthArgs.unit("oxygen_saturation"), "%", "血氧单位")
    eq(SleepSessions.stage(3), "light", "core 睡眠算 light")
    let s0 = NodeTime.parse("2026-11-11T23:30:00+08:00", sh)!.date
    let sl = SleepSessions.sessions([
        .init(start: s0, end: s0.addingTimeInterval(3600), stage: "light", source: "com.apple.health"),
        .init(start: s0.addingTimeInterval(3600), end: s0.addingTimeInterval(5400), stage: "deep", source: "com.apple.health"),
        .init(start: s0.addingTimeInterval(5400 + 1800), end: s0.addingTimeInterval(9000 + 1800), stage: "rem", source: "com.apple.health"),
        .init(start: s0.addingTimeInterval(-86_400), end: s0.addingTimeInterval(-80_000), stage: "light", source: "x"),
    ], from: NodeTime.parse("2026-11-12", sh)!.date, sh)
    eq(sl.sessions.count, 1, "间隔不到 1 小时连成一段，昨天那段不算")
    eq(sl.totalMinutes, 180, "一段 3 小时")
    eq((sl.sessions.first?["stage_minutes"] as? [String: Int])?["deep"], 30, "分期合计")
    eq(sl.sessions.first?["start"] as? String, "2026-11-11T23:30:00+08:00", "跨午夜那段从昨晚算")
    var hm = HealthMark()
    let mid = cal.startOfDay(for: now)
    eq(hm.report(day: "2026-11-12", midnight: mid, now: now, steps: 3000, heartRate: (now, 72), baseline: true, sh).count, 0, "第一轮只记水位")
    eq(hm.report(day: "2026-11-12", midnight: mid, now: now, steps: 3000, heartRate: (now, 72), baseline: false, sh).count, 0, "没变不报")
    let hr2 = hm.report(day: "2026-11-12", midnight: mid, now: now, steps: 4200, heartRate: (now.addingTimeInterval(60), 80), baseline: false, sh)
    eq(hr2.map { $0["metric"] as? String ?? "" }, ["steps", "heart_rate"], "步数变了、心率更新都报")
    eq(Set(hr2[0].keys), ["metric", "value", "unit", "period_start", "period_end"], "上报字段同 Android")
    eq(hr2[0]["period_start"] as? String, "2026-11-12T00:00:00+08:00", "步数从 0 点算")
    eq(hm.report(day: "2026-11-13", midnight: mid, now: now, steps: 0, heartRate: nil, baseline: false, sh).count, 0, "新的一天 0 步不报")

    print("闹钟")
    let al = try! AlarmArgs.new(["hour": "7", "minute": 30, "label": "起床", "days": [1, 5, 9, "3", 1]], id: "A")
    eq(al.days, [1, 3, 5], "days 只留 1–7、去重排序")
    ok(al.vibrate && al.enabled, "默认振动、开着")
    do { _ = try AlarmArgs.new(["hour": 24, "minute": 0], id: "x"); ok(false, "hour 越界要报错") } catch { ok(error is ItemError, "hour 越界") }
    do { _ = try AlarmArgs.new(["hour": 7], id: "x"); ok(false, "缺 minute 要报错") } catch { ok(error is ItemError, "缺 minute") }
    let al2 = try! AlarmArgs.updated(al, ["minute": 45, "enabled": false])
    ok(al2.hour == 7 && al2.minute == 45 && al2.label == "起床" && !al2.enabled, "只改给了的字段")
    ok(try! AlarmArgs.updated(al2, [:]).enabled, "enabled 不给默认打开")
    eq(NodeTime.iso(AlarmArgs.next(hour: 23, minute: 0, days: [], now: now, calendar: cal), sh), "2026-11-12T23:00:00+08:00", "今天还没到就今天")
    eq(NodeTime.iso(AlarmArgs.next(hour: 7, minute: 0, days: [], now: now, calendar: cal), sh), "2026-11-13T07:00:00+08:00", "过了就明天")
    eq(NodeTime.iso(AlarmArgs.next(hour: 7, minute: 0, days: [1], now: now, calendar: cal), sh), "2026-11-16T07:00:00+08:00", "每周一：下周一")
    eq(NodeTime.iso(AlarmArgs.next(hour: 23, minute: 0, days: [7], now: now, calendar: cal), sh), "2026-11-15T23:00:00+08:00", "7 是周日")
    eq(try! AlarmArgs.target(["hour": 7, "minute": 30]), .time(7, 30), "按时间找")
    eq(try! AlarmArgs.target(["alarm_id": " A ", "label": "x"]), .id("A"), "alarm_id 优先")
    ok(AlarmArgs.matches(al, .label("起床")) && !AlarmArgs.matches(al, .time(7, 0)), "匹配")
    let al3 = AlarmLedger(defaults: ud)
    al3.put(al); al3.put(al2); al3.put(try! AlarmArgs.new(["hour": 8, "minute": 0], id: "B"))
    eq(al3.all.map(\.minute), [45, 0], "同 id 覆盖")
    al3.remove(["A"])
    eq(al3.all.map(\.id), ["B"], "删掉")
    eq(al.json(next: nil, sh)["next_trigger_local"] is NSNull, true, "关着的闹钟没有下次响铃")

    print("分享给 Familiar")
    let si = ShareItem(id: "1A2B-3C", createdAt: now, note: " 帮我看看 ", texts: ["https://a.example/x", ""], urls: ["https://a.example/x"],
                       files: [.init(name: "a.jpg", mime: "image/jpeg")])
    eq(si.text, "帮我看看\n\nhttps://a.example/x", "用户的话在前，重复和空的去掉")
    eq(si.messageID, "share_1a2b3c", "消息编号合 client_message_id 格式")
    let sp = si.streamParams(fileIDs: ["upl_1"], tz: sh)
    eq((sp["items"] as? [[String: Any]])?.map { $0["type"] as? String ?? "" }, ["text", "file"], "文字一段 + 附件一段")
    eq(sp["client_tz"] as? String, "Asia/Shanghai", "带时区")
    ok(ShareItem(id: "x", createdAt: now, note: " ", texts: [], urls: [], files: []).isEmpty, "什么都没有算空")
    eq(ShareItem.safeName("../a/b.txt", taken: []), "..ab.txt", "去掉路径分隔符")
    eq(ShareItem.safeName("a.txt", taken: ["a.txt", "a 2.txt"]), "a 3.txt", "重名加序号")
    eq(ShareItem.safeName("item.json", taken: []), "file", "不和 item.json 撞名")
    let sd = try! ShareItem.decoder().decode(ShareItem.self, from: ShareItem.encoder().encode(si))
    eq(sd, si, "item.json 读写往返")
    eq(PushPayload.registerParams(token: "ab", env: "sandbox", liveToken: "cd")["live_token"] as? String, "cd", "登记带实时活动 token")
    ok(PushPayload.registerParams(token: "ab", env: "sandbox")["live_token"] == nil, "没有就不带")
    eq(ShareItem.skippedText(.init(), saved: true, zh: true), nil, "都收下了不提示")
    eq(ShareItem.skippedText(.init(tooBig: ["v.mov"]), saved: true, zh: true), "「v.mov」超过 100 MB，我没收下，太大的文件我传不过去。其余的我收下了，会发进我们的聊天。", "太大的说名字和原因")
    eq(ShareItem.skippedText(.init(tooBig: ["a", "b", "c", "d"], overLimit: 2), saved: false, zh: true),
       "「a」「b」「c」等 4 个文件超过 100 MB，我没收下，太大的文件我传不过去。一次最多收 10 个文件，多出来的 2 个我没收下。这次没有能收下的内容。", "多个只列前三个，超过个数也说")
    eq(ShareItem.skippedText(.init(tooBig: ["v.mov"]), saved: true, zh: false),
       "“v.mov” is over 100 MB, so I didn’t take it. Files that big are too large for me to send. I kept the rest and will send it to our chat.", "英文")

    print("告知与同意")
    let cd = UserDefaults(suiteName: "std-consent-\(UUID().uuidString)")!
    let cl = ConsentLedger(defaults: cd)
    ok(cl.record(.data) == nil && !cl.agreed(.data) && !cl.declined(.data), "没问过")
    cl.set(.data, agreed: false, now: now)
    ok(cl.declined(.data) && !cl.agreed(.data), "不同意记下")
    cl.set(.data, agreed: true, now: now)
    eq(cl.record(.data), ConsentRecord(agreed: true, version: ConsentTopic.data.version, at: now), "同意记下时间和版本")
    ok(!cl.agreed(.health), "健康单独一项")
    cd.set(try! JSONEncoder().encode(ConsentRecord(agreed: true, version: 0, at: now)), forKey: ConsentTopic.health.rawValue)
    ok(cl.record(.health) == nil, "文案版本变了旧的同意作废")
    eq(ConsentCopy.policyURL(nil)?.absoluteString, ConsentCopy.defaultPolicyURL, "没配用站点的 /privacy")
    eq(ConsentCopy.policyURL("https://example.org/p")?.absoluteString, "https://example.org/p", "配了用配的")
    ok(ConsentCopy.policyURL("") == nil && ConsentCopy.policyURL("http://example.org/p") == nil, "空字符串不显示、只认 https")
    for l in [ConsentLang.zh, .en] {
        let d = ConsentCopy.data(l), h = ConsentCopy.health(l)
        ok(d.paragraphs.count == 4 && h.paragraphs.count == 4 && !d.agree.isEmpty && !d.decline.isEmpty && !h.agree.isEmpty && !h.decline.isEmpty, "两种语言都有完整文案")
    }
    ok(ConsentCopy.data(.zh).paragraphs[1].contains("模型服务") && ConsentCopy.health(.zh).paragraphs[1].contains("模型服务"), "写明会发给模型服务")
    ok(!(ConsentCopy.data(.zh).paragraphs + ConsentCopy.health(.zh).paragraphs).joined().contains("Familiar 会"), "第一人称")
    eq(ConsentCopy.status(ConsentRecord(agreed: true, version: 1, at: now), .zh, tz: sh).hasPrefix("你在 2026"), true, "同意记录一行")
    eq(ConsentCopy.status(nil, .en), "You haven’t been asked yet.", "没问过")
}
