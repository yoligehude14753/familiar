# 观察 → 画像的初始深读（0.3.9.8）：线上 2 万条观察一条没被整理——发布线里没有任何摘要器登记，作业每 5 分钟空跑。
# 这里测：采集端实际写进来的类别按来源归并后才给模型（不是一条一次调用）、位置由代码聚出城市、电量 / 删除记录 / 没正文的通知不调模型、
# 来源先后与先近后远、最久未跑保障、摘出的条目经整理成为带来源的 claim（依据 = 外部数据）且不带「可能」。假模型。
from __future__ import annotations

import json
from datetime import timedelta, timezone

from conftest import finish, step_of, mk
from pam.ingest import rollup
from pam.ingest import summarize as sm
from pam.ingest.summarize import Summarizer, plan

TZ = timezone(timedelta(hours=8))
T0 = 1794300000.0  # 2026-11-10 北京时间下午


def ob(i: int, source: str, kind: str, text: str, at: float = T0, ents: list | None = None) -> dict:
    return {"id": f"obs_{i:012x}", "source": source, "kind": kind, "observed_at": at, "text": text, "entities": ents or []}


def visit(i: int, domain: str, title: str, at: float = T0, n: int = 1) -> dict:
    return ob(i, "mac.chrome_history", "browser.visit", f"{title}\nhttps://{domain}/p{i}\n[meta] browser=chrome; day=2026-11-10; domain={domain}; profile=Default; title={title}; url=https://{domain}/p{i}; visits={n}",
              at, [{"type": "url", "value": domain}])


def test_app_registers_a_summarizer(app):
    """根因回归：App 起来就有摘要器，待摘要的来源不再被整批跳过。"""
    assert app.ingest._summarizer("mac.chrome_history") is not None and app.ingest._summarizer("android.call_log") is not None


def test_real_kinds_are_rolled_up_not_one_call_each():
    o = [visit(i, "github.com", f"仓库 {i % 3}", T0 + i) for i in range(300)]
    o += [visit(1000 + i, "12306.cn", "车票预订", T0 - 8 * 86400 + i) for i in range(5)]  # 上一周
    o += [visit(2000, "localhost", "dev"), visit(2001, "192.168.1.5", "路由器")]  # 本机地址不算
    o += [ob(3000 + i, "mac.fs", "file.meta", f"~/Documents/proj-a/src/f{i}.py\n[meta] deep=false; ext=py; mtime=1; name=f{i}.py; path=/Users/u/Documents/proj-a/src/f{i}.py; size=1", T0 + i) for i in range(50)]
    o += [ob(3100, "mac.fs", "file.dir_meta", "~/Documents/proj-a\n[meta] children=20; deep=false; mtime=1; path=/Users/u/Documents/proj-a; zone=repo"),
          ob(3101, "mac.fs", "file.meta", "~/Downloads/行程单.pdf\n[meta] deep=true; ext=pdf; mtime=1; name=行程单.pdf; path=/Users/u/Downloads/行程单.pdf; size=9"),
          ob(3102, "mac.fs", "file.removed", "~/Desktop/x.png\n[meta] path=/Users/u/Desktop/x.png")]
    o += [ob(4000 + i, "android.battery", "battery", "电量：level=100") for i in range(20)]
    o += [ob(5000, "android.notifications", "notification", "通知 系统界面", ents=[{"type": "app", "value": "系统界面"}]),
          ob(5001, "android.notifications", "notification", "通知 小米智能卡 · 钱包：小米智能卡正在运行中…"),
          ob(5002, "android.notifications", "notification", "通知 12306 · 出行提醒：您购买的 11 月 13 日 D17 次列车将于 19:10 开车"),
          ob(5003, "android.notifications", "notification", "通知 12306 · 验证：验证码 384756，请勿泄露")]
    g = plan(o, TZ)
    digests = [x for x in g if x["mode"] == "digest"]
    assert len(g) <= 6 and all(x.get("units") for x in digests)  # 381 条观察：几组，不是几百次调用
    by = {x["kind"]: x for x in digests}
    week = [x for x in digests if x["kind"] == "browsing"]
    assert len(week) == 2  # 浏览按周分组
    gh = next(u for x in week for u in x["units"] if "github.com" in u["text"])
    assert "访问 300 次" in gh["text"] and "仓库 0" in gh["text"] and len(gh["obs"]) == 300
    assert not any("localhost" in u["text"] or "192.168" in u["text"] for x in week for u in x["units"])
    proj = next(u for u in by["files"]["units"] if "proj-a" in u["text"])
    assert "代码仓库" in proj["text"] and "50 个文件" in proj["text"] and "py 50" in proj["text"]
    assert any("行程单.pdf" in u["text"] for u in by["files"]["units"])
    note = by["notification"]["units"]
    assert len(note) == 1 and "12306" in note[0]["text"] and "D17" in note[0]["text"] and "384756" not in note[0]["text"]  # 验证码抹掉；没正文 / 正在运行的不算
    skip = next(x for x in g if x["mode"] == rollup.SKIP)
    kinds = {x["kind"] for x in skip["obs"]}
    assert {"battery", "file.removed", "notification", "browser.visit"} <= kinds and len(skip["obs"]) == 20 + 1 + 2 + 2


def test_promo_test_and_private_never_reach_the_model():
    """线上副本里见到的三类：营销短信、adb 发的测试通知（应用名 Shell）、成人网站——代码里就滤掉，不靠模型自觉。"""
    o = [ob(1, "android.sms", "sms", "短信来自 106853958045652：【京东七鲜】领券满99减20元，最后1天！ 3.cn/v/x 拒收请回复R", ents=[{"type": "phone", "value": "106853958045652"}]),
         ob(2, "android.sms", "sms", "短信来自 1065902560038885：【飞书招聘】你好，感谢投递某公司，现诚邀你参加面试。面试时间：2026-10-30 17:00", ents=[{"type": "phone", "value": "1065902560038885"}]),
         ob(3, "android.sms", "sms", "短信来自 10690000：【淘宝网】验证码 123456，请勿告知他人。", ents=[{"type": "phone", "value": "10690000"}]),
         ob(4, "android.notifications", "notification", "通知 Shell · 相册：相机新增 15 段视频（三亚大东海）", ents=[{"type": "app", "value": "Shell"}]),
         ob(5, "android.notifications", "notification", "通知 Android 系统 · 已连接到 USB 调试：点按即可关闭 USB 调试"),
         ob(6, "android.notifications", "notification", "通知 飞书 · 项目群：明天下午可以再讨论一下"),
         visit(7, "cn.pornhub.com", "某视频"), visit(8, "v2ex.com", "怎么判断一段文字是不是 AI 写的？"),
         ob(9, "android.screen", "screen", "权限管理服务\n是否允许“Familiar”读取通话记录", ents=[{"type": "app", "value": "权限管理服务"}])]
    o += [ob(20 + i, "mac.fs", "file.dir_meta", f"~/Documents/pam-fix-{i}\n[meta] children=9; mtime=1; path=/Users/u/Documents/pam-fix-{i}; zone=repo", T0 + i) for i in range(12)]
    g = plan(o, TZ)
    text = "\n".join(u["text"] for x in g if x["mode"] == "digest" for u in x["units"])
    assert "飞书招聘" in text and "面试" in text and "项目群" in text and "v2ex.com" in text
    for bad in ("京东七鲜", "123456", "淘宝网", "三亚", "USB 调试", "pornhub", "权限管理"):
        assert bad not in text
    dirs = [u for x in g if x["mode"] == "digest" and x["kind"] == "files" for u in x["units"]]
    assert len(dirs) == 1 and "下有 12 个目录" in dirs[0]["text"] and "12 个是代码仓库" in dirs[0]["text"] and len(dirs[0]["obs"]) == 12
    assert {x["id"] for grp in g for x in grp["obs"]} == {x["id"] for x in o}  # 滤掉的也标已读，不会反复捞出来


def test_searches_in_an_adult_browsing_session_are_dropped():
    """演员名、作品名这类搜索词认不出来，但它们和成人站挨着出现：同一段浏览（前后 15 分钟）里的搜索词不进画像，同一段里的普通网页照常保留。"""
    o = [visit(1, "example-adult.xxx", "某视频", T0), visit(2, "www.google.com", "某人名 - Google Search", T0 + 120),
         visit(3, "docs.python.org", "asyncio — Python 文档", T0 + 300), visit(4, "www.google.com", "python asyncio gather - Google Search", T0 + 5 * 3600),
         visit(5, "www.google.com", "some show actress nude - Google Search", T0 + 7 * 3600)]
    text = "\n".join(u["text"] for x in plan(o, TZ) if x["mode"] == "digest" for u in x["units"])
    assert "某人名" not in text and "nude" not in text and "某视频" not in text
    assert "asyncio — Python 文档" in text and "python asyncio gather" in text
    # 成人站在另一批里：调用方从全部浏览记录查好时间传进来，照样认得出
    text = "\n".join(u["text"] for x in plan([visit(2, "www.google.com", "某人名 - Google Search", T0 + 120)], TZ, private_at=[T0]) if x["mode"] == "digest" for u in x["units"])
    assert "某人名" not in text


async def test_private_visits_are_looked_up_across_batches(app):
    app.ingest.register_source("mac.chrome_history", platform="macos", origin_kind="browser")
    app.ingest.put_observations("mac.chrome_history", [{"kind": "browser.visit", "text": visit(1, "example-adult.xxx", "某视频")["text"], "observed_at": T0, "dedup_key": "v1"}])
    s = mk(app, Summarizer)
    assert s.private_visits([visit(2, "www.google.com", "x - Google Search", T0 + 60)]) == [T0]
    assert s.private_visits([ob(3, "android.sms", "sms", "hi")]) is None


def test_test_injected_data_is_recognised_by_where_it_came_from():
    """adb 发的测试通知（包名 com.android.shell，标记 pamsim_*）和写明「模拟注入」的数据不读，哪怕显示名伪装成微信；整批照常标已处理。"""
    fake = ob(1, "android.notifications", "notification", "通知 微信 · 小林：周末一起吃饭吧")
    fake["raw_ref"] = "notif:0|com.android.shell|2020|pamsim_t3|2000"
    marked = ob(2, "android.notifications", "notification", "通知 飞书 · 同事：下周三去苏州（模拟注入）")
    real = ob(3, "android.notifications", "notification", "通知 微信 · 小林：周五见")
    real["raw_ref"] = "notif:0|com.tencent.mm|-17|null|10271"
    g = plan([fake, marked, real], TZ)
    text = "\n".join(u["text"] for x in g if x["mode"] == "digest" for u in x["units"])
    assert "周五见" in text and "周末一起吃饭" not in text and "苏州" not in text
    assert {x["id"] for grp in g for x in grp["obs"]} == {"obs_000000000001", "obs_000000000002", "obs_000000000003"}


async def test_big_group_may_not_return_no_change(app, fake_llm):
    """真实数据上同一周 60 个网站的材料有时整批 no_change：单元多的组不给这个出口（模型硬答 no_change 会被 schema 打回重问）。"""
    s = mk(app, Summarizer)
    big = plan([visit(i, f"site{i}.com", f"标题 {i}", T0 + i) for i in range(20)], TZ)[0]
    small = plan([visit(1, "a.com", "标题"), visit(2, "b.com", "标题")], TZ)[0]
    assert s.must(big) and not s.must(small)
    assert "不要整批不写" in s.task(big, TZ) and "才返回 no_change" in s.task(small, TZ)
    seen = []

    def reply(messages, role, tools):
        seen.append(messages[-1]["content"] if len(seen) else "")
        return finish(outcome="no_change", reason="没有") if not seen[1:] else finish(rows=[{"text": "2026-11 第二周他访问了 20 个网站", "refs": ["o1"]}])

    fake_llm.responder = reply
    specs = await s.summarize(app, big["obs"])
    assert [x["text"] for x in specs] == ["2026-11 第二周他访问了 20 个网站"] and len(seen) == 2  # 第一次 no_change 不被接受，重问后才有


def test_calls_by_contact_name_and_no_full_number():
    o = [ob(i, "android.call_log", "call", "去电：13800001111，时长 1 分 50 秒", T0 - i * 86400, [{"type": "phone", "value": "13800001111"}]) for i in range(6)]
    o += [ob(10, "android.call_log", "call", "来电：075595555，时长 0 分 13 秒", ents=[{"type": "phone", "value": "075595555"}])]  # 只一次、没存名字：不单列
    g = plan(o, TZ, {"13800001111": "示例联系人"})
    u = next(x for x in g if x["mode"] == "digest")["units"]
    assert len(u) == 1 and "通讯录里的「示例联系人」通话 6 次" in u[0]["text"] and "1111" not in u[0]["text"] and "13800001111" not in u[0]["text"] and "共约 11 分钟" in u[0]["text"]


def test_locate_city_and_night_place():
    night = T0 + 9 * 3600  # 次日 0 点多（北京时间）
    rows = [ob(1, "android.location", "location", "位置：39.979576, 116.372419（精度约 36 米）", T0),
            ob(2, "android.location", "location", "位置：39.979601, 116.372476（精度约 30 米）", night),
            ob(3, "android.location", "location", "位置：39.97963, 116.372526（精度约 51 米）", night + 3600)]
    loc = rollup.locate(rows, TZ)
    assert loc["city"] == "北京" and "北京 3 次" in loc["text"] and "夜里（22 点到 7 点）多在同一片（2 次）；白天也多在那一片（1 次）" in loc["text"] and loc["n"] == 3
    assert "39.9" not in loc["text"] and "39.98" in loc["key"]  # 经纬度不进正文（画像里不出现坐标），只用来判断换没换地方
    assert rollup.city_of(31.2, 121.5) == "上海" and rollup.city_of(31.2, 121.5, "en") == "Shanghai"
    assert rollup.city_of(35.0, 95.0) is None  # 表里没有的地方不猜
    assert rollup.locate([ob(4, "android.location", "location", "位置不可用")], TZ) is None


async def test_summarize_rolled_groups_and_location_without_model(app, fake_llm):
    s = mk(app, Summarizer)
    app.ingest.register_source("android.location", platform="android", origin_kind="device")
    locs = [{"kind": "location", "text": f"位置：39.9796, 116.372{i}（精度约 30 米）", "observed_at": T0 + i * 60,
             "entities": [{"type": "place", "value": f"39.9796,116.372{i}"}]} for i in range(3)]
    app.ingest.put_observations("android.location", locs)
    lrows = app.db.all("SELECT * FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE source='android.location'")
    for r in lrows:
        r["entities"] = json.loads(r["entities"])
    seen = []

    def reply(messages, role, tools):
        seen.append(messages[0]["content"])
        return finish(rows=[{"text": "2026-11 第二周他多次打开 github.com 上的仓库页面", "refs": ["o1"]}, {"text": "他是一名律师", "refs": ["o99"]}])

    fake_llm.responder = reply
    batch = [visit(i, "github.com", "仓库", T0 + i) for i in range(40)] + lrows + [ob(900, "android.battery", "battery", "电量：level=100")]
    specs = await s.summarize(app, batch)
    assert len(fake_llm.calls) == 1 and "github.com 访问 40 次" in seen[0] and "已按网站合并" in seen[0]
    by = {x["kind"]: x for x in specs}
    assert set(by) == {"browsing", "location"}  # 对不上任何单元的那句（编出来的）不记
    assert len(by["browsing"]["refs"]) == 40 and by["browsing"]["refs"][0] == batch[39]["id"]  # 一个单元 = 40 条观察，近的在前
    assert "北京 3 次" in by["location"]["text"] and sorted(by["location"]["refs"]) == sorted(r["id"] for r in lrows)
    assert s.location_specs(lrows, TZ) == []  # 没变化不重复记


async def test_source_order_newest_first_and_big_batch(app, fake_llm):
    ing = app.ingest
    ing.register_source("mac.chrome_history", platform="macos", origin_kind="browser")
    ing.register_source("android.notifications", platform="android", origin_kind="device")
    ing.put_observations("mac.chrome_history", [{"kind": "browser.visit", "text": f"页 {i}\nhttps://a.com/{i}\n[meta] domain=a.com; visits=1", "observed_at": T0 - 86400 * 30 + i,
                                               "raw_ref": f"chrome:d:{i}"} for i in range(450)])
    ing.put_observations("android.notifications", [{"kind": "notification", "text": f"通知 微信 · 张三：周五一起吃饭 {i}", "observed_at": T0 + i} for i in range(3)])
    order = []

    async def fn(app_, obs):
        order.append((obs[0]["source"], len(obs), obs[0]["observed_at"] >= obs[-1]["observed_at"]))
        return []

    ing.summarizers.clear()
    ing.register_summarizer(fn)
    out = await ing.observations_to_items()
    assert order == [("android.notifications", 3, True), ("mac.chrome_history", 450, True)]  # 通知在前；浏览一批取完（big_batch）；每批先近后远
    assert out["observations"] == 453 and out["pending"] == 0


async def test_not_starved_by_busy_foreground(app, fake_llm, monkeypatch):
    t = {"now": 1_800_000_000.0}
    monkeypatch.setattr(sm, "now", lambda: t["now"])
    s = mk(app, Summarizer)
    monkeypatch.setattr(app.background, "user_busy", lambda: True)  # 让路判断在后台闸上（wait_clear）
    over = {"yield.poll_s": 0.01, "yield.max_wait_s": 0.03}
    real = sm.pol
    monkeypatch.setattr(sm, "pol", lambda k, d: over[k] if k in over else real(k, d))
    batch = [ob(1, "import.x", "mail", "一封邮件")]
    try:
        await s.summarize(app, batch)
        raise AssertionError("前台一直忙：第一次应当让路")
    except sm.Deferred:
        pass
    assert fake_llm.calls == []
    t["now"] += 1801  # 半小时没摘成过一批：不再等前台
    fake_llm.push(finish(rows=[{"text": "他收到一封关于续费的邮件", "refs": ["o1"]}]))
    assert len(await s.summarize(app, batch)) == 1
    t["now"] += 10  # 刚摘成一批：下一批照常让路
    try:
        await s.summarize(app, [ob(2, "import.x", "mail", "另一封")])
        raise AssertionError("刚跑过：应当让路")
    except sm.Deferred:
        pass


async def test_observation_becomes_sourced_claim(app, fake_llm):
    """整条链：通话记录 → 摘要条目（出处 = 观察）→ 整理成 claim：来源 device:android.call_log、依据 external、hypothesis、正文不带「可能」。"""
    ing = app.ingest
    ing.register_source("android.call_log", platform="android", origin_kind="device")
    ing.register_source("android.contacts", platform="android", origin_kind="device")
    ing.put_observations("android.contacts", [{"kind": "contact", "text": "联系人：示例联系人；电话：138 0000 1111", "observed_at": T0 - 9e6,
                                              "entities": [{"type": "person", "value": "示例联系人"}, {"type": "phone", "value": "138 0000 1111"}]}])
    ing.put_observations("android.call_log", [{"kind": "call", "text": "去电：13800001111，时长 2 分 0 秒", "observed_at": T0 - i * 86400 * 3,
                                              "entities": [{"type": "phone", "value": "13800001111"}]} for i in range(5)])
    tasks = []

    def reply(messages, role, tools):
        st = step_of(messages)
        tasks.append((st, messages[0]["content"]))
        if st.startswith("ingest_summarize/digest_calls"):
            return finish(rows=[{"text": "2026-10 至 2026-11 他和示例联系人（尾号 1111）通话 5 次，大约每三天一次", "refs": ["o1"]}])
        if st.startswith("ingest_summarize/"):
            return finish(outcome="no_change", reason="没有值得记的")
        if st == "memory/extract_import":
            return finish(claims=[{"kind": "fact", "text": "他常和示例联系人通电话，大约每三天一次", "source": "n1", "quote": "和示例联系人通话 5 次", "topic": "家人联系", "confidence": 0.6},
                                  {"kind": "fact", "text": "他和示例联系人住在一起", "source": "n1", "quote": "住在一起", "topic": "家人"},
                                  {"kind": "fact", "text": "他在北京工作", "source": "n7", "quote": "北京", "topic": "工作"}])
        if st == "memory/verify_claims":
            return finish(verdicts=[{"index": 0, "verdict": "keep"}])
        if st == "memory/reconcile":  # 写进文件才算记住（T-104：没写进 MEMORY.md 的不列在记忆页）
            return finish(edits=[{"op": "insert_after", "line": 1, "text": "- 他常和示例联系人通电话，大约每三天一次"}])
        if st == "memory/review":
            return finish(reviews=[{"index": 0, "approve": True}])
        return finish(edits=[], reviews=[])

    fake_llm.responder = reply
    app.ingest_summarizer.kicked = True  # 刚写进来的观察还在去抖窗口里：这里直接跑
    out = await ing.observations_to_items()
    assert out["items"] == 1 and out["pending"] == 0 and out["skipped_sources"] == []
    item = app.db.one("SELECT * FROM memory_items")
    assert "尾号" not in app.db.one("SELECT text FROM memory_items")["text"]  # 模型带上的尾号被抹掉
    assert item["source"] == "device:android.call_log" and item["source_ref"].startswith("obs:") and item["kind"] == "calls"
    call_task = next(t for st, t in tasks if st.startswith("ingest_summarize/digest_calls"))
    assert "通讯录里的「示例联系人」通话 5 次" in call_task and "13800001111" not in call_task
    await app.memory.consolidate(trigger="test")
    claims = app.db.all("SELECT * FROM memory_claims WHERE origin IS NOT NULL AND origin NOT IN ('chat','user_said')")
    assert [c["text"] for c in claims] == ["他常和示例联系人通电话，大约每三天一次"]  # 原文里找不到的话、引了不存在的行的：不记
    c = claims[0]
    assert c["origin"] == "device:android.call_log" and c["basis"] == "external" and c["hypothesis"] == 1 and c["source_ref"].startswith("obs:")
    assert json.loads(c["evidence"])[0]["kind"] == "external" and "可能" not in c["text"]
    from pam.mem.memory_files import page_items

    shown = next(x for sec in page_items(app).values() for x in sec if x["claim_id"] == c["claim_id"])
    assert shown["source"]["kind"] == "external" and not shown["unverified"] and shown["source"]["from"] == "通话记录"  # 记忆页写「来自通话记录」
    from pam.mem.memory_source import origin_name

    assert origin_name(app, "browser:mac.chrome_history") == "Chrome 浏览记录" and origin_name(app, "import:import.chatgpt.imp_1") == "导入的记忆"
    assert origin_name(app, "file:linux.fs") == "电脑上的文件" and origin_name(app, "chat") == "" and origin_name(app, None) == ""  # 名称表里没有的按大类说
    assert origin_name(app, "file:win.fs") == origin_name(app, "file:mac.fs") == "文件"


async def test_summarize_plans_off_the_event_loop_thread(app, fake_llm, monkeypatch):
    """分组要查库、逐条跑正则：一批浏览记录在 Windows 慢盘上把事件循环占住 3 s（sunny 2026-11-19，栈在 rollup.is_private_visit）。必须在工作线程里跑。"""
    import threading

    import pam.ingest.summarize as sm

    s = mk(app, Summarizer)
    main, seen = threading.get_ident(), []
    real = sm.plan

    def spy(*a, **k):
        seen.append(threading.get_ident())
        return real(*a, **k)

    monkeypatch.setattr(sm, "plan", spy)
    fake_llm.responder = lambda messages, role, tools: finish(outcome="no_change", reason="没有")
    await s.summarize(app, [visit(i, f"site{i}.com", f"标题 {i}", T0 + i) for i in range(3)])
    assert seen and main not in seen
