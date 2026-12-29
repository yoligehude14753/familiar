# 记忆页（companion #12，G5）：memory.page 五节归类 + 过期隐藏 + G1 列缺失时降级；claims.update 取代旧条并原地改 MEMORY.md；
# claims.mute 转边界节；memory.forget{claim_id} 删条目、行和画像；夜间画像去边界与敏感行、按字数截断；遗忘计划写明聊天里写到它的行会删掉。
# 跑：PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_memory_page.py
from __future__ import annotations

import pytest

from conftest import finish, step_of

from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError

MEM = "# MEMORY\n\n## 近况\n- 这周在杭州出差\n\n## 偏好\n- 不吃香菜\n\n## 长期事实\n- 养了一只叫团子的橘猫\n\n## 边界\n- 别主动提老东家\n"


def seed(app):
    app.ws.write("MEMORY.md", MEM)
    rows = [("c1", "state_change", "这周在杭州出差", "这周在杭州出差", 10), ("c2", "preference", "不吃香菜", "我不吃香菜哈", 20),
            ("c3", "fact", "养了一只叫团子的橘猫", "团子又推杯子了", 30), ("c4", "boundary", "别主动提老东家", "别提老东家了", 40),
            ("c5", "commitment", "周五前交周报", "", 50), ("c6", "fact", "旧的", "", 5)]
    with app.db.write() as c:
        for cid, kind, text, quote, t in rows:
            c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at) VALUES(?,?,?,?,?,?,?,?)",
                      (cid, kind, text, "m", quote, "superseded" if cid == "c6" else "kept", "r", t))
    return Rpc(app, background=lambda c: None)


async def test_page_sections_and_degrade(app):
    rpc = seed(app)
    r = await rpc.call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None)
    assert r["portrait"] == {"text": "", "updated_at": None}
    sec = {s["key"]: [i["claim_id"] for i in s["items"]] for s in r["sections"]}
    assert [s["key"] for s in r["sections"]] == ["recent", "preference", "fact", "ongoing", "boundary"]
    assert sec == {"recent": ["c1"], "preference": ["c2"], "fact": ["c3"], "ongoing": ["c5"], "boundary": ["c4"]}  # superseded 不出现
    it = r["sections"][1]["items"][0]
    assert it["quote"] == "我不吃香菜哈" and it["at"] == 20_000 and it["valid_until"] is None  # first_seen 为空：用 created_at

    # G1 的列：first_seen 优先，valid_until 过期的不出现（G1 存 epoch 秒）
    with app.db.write() as c:
        c.execute("UPDATE memory_claims SET first_seen=1790000000, valid_until=946684800 WHERE claim_id='c1'")
        c.execute("UPDATE memory_claims SET first_seen=1790000000, status='pending' WHERE claim_id='c2'")
    r = await rpc.call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None)
    assert r["sections"][0]["items"] == [] and r["sections"][1]["items"][0]["at"] == 1_790_000_000_000  # pending（刚记下）也列


async def test_update_mute_forget(app):
    rpc = seed(app)
    new = (await rpc.call("memory.claims.update", {"claim_id": "c2", "text": "不吃香菜和葱"}, None))["claim_id"]
    assert new != "c2" and "- 不吃香菜和葱" in app.ws.read("MEMORY.md") and "- 不吃香菜\n" not in app.ws.read("MEMORY.md")
    row = app.db.one("SELECT kind, quote, supersedes_claim_id, status, explicit FROM memory_claims WHERE claim_id=?", (new,))
    assert row == {"kind": "preference", "quote": "我不吃香菜哈", "supersedes_claim_id": "c2", "status": "kept", "explicit": 1}
    try:
        await rpc.call("memory.claims.update", {"claim_id": "c2", "text": "x"}, None)  # 旧条已被取代
        raise AssertionError("应该 not_found")
    except RpcError as e:
        assert e.code == "not_found"

    # 别再提：长期事实那行移进边界节，claim 变 boundary
    app.ws.write("memory/portrait.md", "你养了一只叫团子的橘猫。你在上海工作。\n")
    m = (await rpc.call("memory.claims.mute", {"claim_id": "c3"}, None))["claim_id"]
    md = app.ws.read("MEMORY.md")
    assert "## 长期事实\n\n## 边界\n- 别主动提老东家\n- 别主动提：养了一只叫团子的橘猫\n" in md
    assert app.db.one("SELECT kind FROM memory_claims WHERE claim_id=?", (m,))["kind"] == "boundary"
    page = await rpc.call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None)
    assert [i["claim_id"] for i in page["sections"][4]["items"]][:1] == [m]

    # 删条目：claim 撤回、MEMORY.md 对应行删掉
    r = await rpc.call("memory.forget", {"claim_id": "c1"}, None)
    assert r["forgotten"] >= 2 and "杭州" not in app.ws.read("MEMORY.md")
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id='c1'")["status"] == "forgotten"
    try:
        await rpc.call("memory.claims.update", {"claim_id": "c4", "text": "我的验证码是 123456"}, None)
        raise AssertionError("应该拒绝")
    except RpcError as e:
        assert e.code == "secret_rejected"  # 单独的错误码，客户端显示本地文案（B:memory-design 审查 r4）


async def test_boundary_hides_details_until_opened(app):
    """边界一节不露原文（记忆页可能被别人看到）：display 是通用的一句或自己起的短标签，原文在 detail；最近变化、撤回列表、MEMORY.md 原文行同样不露。"""
    import time

    rpc = seed(app)
    with app.db.write() as c:
        c.execute("INSERT INTO memory_changes(claim_id, action, text, reason, created_at) VALUES('c3','corroborated','养了一只叫团子的橘猫','',?)", (time.time(),))
    m = (await rpc.call("memory.claims.mute", {"claim_id": "c3"}, None))["claim_id"]
    page = await rpc.call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None)
    b = {i["claim_id"]: i for i in page["sections"][4]["items"]}
    assert b[m]["display"] == b["c4"]["display"] == "有一件事你不希望我主动提" and b[m]["label"] == ""
    assert b[m]["detail"] == "养了一只叫团子的橘猫" and b["c4"]["detail"] == "别主动提老东家"  # 去掉了「别主动提：」前缀
    assert all("团子" not in ch["display"] for ch in page["changes"])  # 被「别再提」的旧条，变化记录里也不露
    assert b[m]["text"].endswith("养了一只叫团子的橘猫")  # 给模型 / 「修改」的原文不变

    r = await rpc.call("memory.claims.label", {"claim_id": m, "label": "猫的事"}, None)
    assert r == {"claim_id": m, "label": "猫的事"}
    page = await rpc.call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None)
    b = {i["claim_id"]: i for i in page["sections"][4]["items"]}
    assert b[m]["display"] == "猫的事" and b[m]["label"] == "猫的事"
    new = (await rpc.call("memory.claims.update", {"claim_id": m, "text": "别主动提团子"}, None))["claim_id"]
    b = {i["claim_id"]: i for i in (await rpc.call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None))["sections"][4]["items"]}
    assert b[new]["display"] == "猫的事"  # 改了原文，标签跟着新条
    await rpc.call("memory.claims.label", {"claim_id": new, "label": ""}, None)
    b = {i["claim_id"]: i for i in (await rpc.call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None))["sections"][4]["items"]}
    assert b[new]["display"] == "有一件事你不希望我主动提"
    for bad, code in (({"claim_id": "c2", "label": "x"}, "bad_request"), ({"claim_id": new, "label": "长" * 21}, "bad_request"),
                      ({"claim_id": new, "label": "验证码 123456"}, "secret_rejected")):
        with pytest.raises(RpcError) as e:
            await rpc.call("memory.claims.label", bad, None)
        assert e.value.code == code

    # 撤回的边界、MEMORY.md 边界一节里没被收录的行，同样只给通用的一句
    await rpc.call("memory.retract", {"claim_id": "c4"}, None)
    page = await rpc.call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None)
    assert [x["display"] for x in page["retracted"] if x["claim_id"] == "c4"] == ["有一件事你不希望我主动提"]
    app.ws.write("MEMORY.md", app.ws.read("MEMORY.md").rstrip("\n") + "\n- 别问我体检结果\n")
    un = (await rpc.call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None))["unclaimed"]
    assert "有一件事你不希望我主动提" in un["display"].values() and all("体检" not in v for v in un["display"].values())

async def test_unclaimed_lines_use_whole_text_and_include_hidden_claims(app):
    from pam.mem.memory_files import _hash

    rpc = seed(app)
    md = ("# MEMORY\n- 我每天早上都会喝美式\n- 我每天早上都会喝拿铁\n- 不\n- 不吃花生\n- 旧的\n- 已删除的偏好\n- [fact] ＣＡＴ\n- 手动添加的不同记忆\n"
          "- 在杭州出差（到 2020-01-02）\n- Traveling to Tokyo (until 2020-01-02)\n"
          "- 在杭州出差（到 2020-01-02）请记得续订\n")
    app.ws.write("MEMORY.md", md)
    with app.db.write() as c:
        for cid, text, status in [
            ("x1", "我每天早上都会喝美式", "kept"), ("x2", "不", "kept"),
            ("x3", "已删除的偏好", "forgotten"), ("x4", "cat", "kept"),
            ("x5", "在杭州出差", "expired"), ("x6", "Traveling to Tokyo", "expired"),
        ]:
            c.execute("INSERT INTO memory_claims(claim_id,kind,text,status,created_at) VALUES(?,?,?,?,1)", (cid, "fact", text, status))
    page = await rpc.call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None)
    assert {k: page["unclaimed"][k] for k in ("hash", "lines")} == {"hash": _hash(md), "lines": [1, 3, 5, 9, 12]}
    assert page["unclaimed"]["display"]["5"] == "不吃花生"  # MC2：端上显示 Core 给的那句，不自己从原文抠
    # 没有可见 claim 时也不能退回原文件、复活 superseded/forgotten/expired。
    with app.db.write() as c:
        c.execute("UPDATE memory_claims SET status='superseded' WHERE status='kept'")
    page = await rpc.call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None)
    assert all(not s["items"] for s in page["sections"])
    assert page["unclaimed"]["lines"] == [1, 3, 5, 9, 12]


@pytest.mark.parametrize("short", [True, False])
async def test_forgetting_cannot_resurface_short_or_superseded_file_lines(app, short):
    rpc = seed(app)
    if short:
        app.ws.write("MEMORY.md", "# MEMORY\n- 不\n- 独立的手动条目\n")
        with app.db.write() as c:
            c.execute("UPDATE memory_claims SET text='不' WHERE claim_id='c2'")
        target = "c2"
    else:
        # 多行都匹配时，update 按现有机制只新建 accepted claim，旧文件行仍在。
        app.ws.write("MEMORY.md", "# MEMORY\n- 不吃香菜\n- 不吃香菜\n- 独立的手动条目\n")
        target = (await rpc.call("memory.claims.update", {"claim_id": "c2", "text": "喜欢吃甜品"}, None))["claim_id"]
    await rpc.call("memory.forget", {"claim_id": target}, None)
    text = app.ws.read("MEMORY.md")
    assert text == "# MEMORY\n- 独立的手动条目\n"
    assert app.db.one("SELECT text, status FROM memory_claims WHERE claim_id='c2'") == {"text": "", "status": "forgotten"}
    assert (await rpc.call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None))["unclaimed"]["lines"] == [1, 2]


async def test_line_forget_removes_duplicate_and_superseded_claim_lines(app):
    rpc = seed(app)
    app.ws.write("MEMORY.md", "# MEMORY\n- 不吃香菜\n- 不吃香菜\n- 独立的手动条目\n")
    new = (await rpc.call("memory.claims.update", {"claim_id": "c2", "text": "喜欢吃甜品"}, None))["claim_id"]
    await rpc.call("memory.forget", {"file": "MEMORY", "line": 2, "text": "- 不吃香菜"}, None)
    assert app.ws.read("MEMORY.md") == "# MEMORY\n- 独立的手动条目\n"
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id=?", (new,))["status"] == "forgotten"
    assert (await rpc.call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None))["unclaimed"]["lines"] == [1, 2]


async def test_portrait_excludes_boundary_and_sensitive(app, fake_llm):
    app.ws.write("USER.md", "# USER\n称呼：小林\n时区：Asia/Shanghai\n")
    app.ws.write("MEMORY.md", MEM.replace("- 不吃香菜\n", "- 不吃香菜\n- 最近在看心理医生\n"))
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,status,created_at,sensitivity) VALUES('s1','fact','最近在看心理医生','kept',1,'sensitive')")
    seen = {}

    def r(m, role, t):
        assert step_of(m) == "memory_portrait/portrait"
        seen["sys"] = m[0]["content"]
        return finish(portrait="你叫小林，不吃香菜。" * 40)

    fake_llm.responder = r
    res = await app.portrait.run()
    assert res["outcome"] == "written", res
    s = seen["sys"]
    assert "不吃香菜" in s and "小林" in s and "老东家" not in s and "心理医生" not in s
    p = app.portrait.get()
    assert len(p["text"]) <= 400 and p["text"].endswith("。") and p["updated_at"]


async def test_portrait_by_theme_is_what_the_model_gets(app, fake_llm):
    """记忆页和每轮注入都是整理好的：画像按主题分段；MEMORY.md 不再整份进系统提示，只有画像 + 边界 + 偏好，细节靠检索。"""
    app.ws.write("USER.md", "# USER\n称呼：小林\n")
    app.ws.write("MEMORY.md", MEM.replace("- 这周在杭州出差\n", "- 这周在杭州出差\n- 11月10日，他在编辑器里写一个记账小程序\n- 11月11日，他在编辑器里写记账小程序的同步功能\n"))
    fake_llm.responder = lambda m, role, t: finish(portrait="x", sentences=[
        {"theme": "likes", "text": "你不吃香菜。", "refs": [5]},
        {"theme": "doing", "text": "最近在写一个记账小程序。", "refs": [3, 4]},
        {"theme": "nope", "text": "你养了一只叫团子的橘猫。", "refs": [6]},
        {"theme": "doing", "text": "没依据的一句。", "refs": [99]}])
    assert (await app.portrait.run())["outcome"] == "written"
    p = app.portrait.get()
    assert p["text"] == "最近在写一个记账小程序。\n你不吃香菜。\n你养了一只叫团子的橘猫。"
    assert [(t["key"], t["label"], [s["text"] for s in t["sentences"]]) for t in p["themes"]] == [
        ("doing", "在做的事", ["最近在写一个记账小程序。"]), ("likes", "偏好与习惯", ["你不吃香菜。"]), ("other", "其他", ["你养了一只叫团子的橘猫。"])]
    files = app.agent.prompt.runtime_files("user_chat", None)
    assert "在做的事：最近在写一个记账小程序。" in files and "别主动提老东家" in files and "不吃香菜" in files
    assert "同步功能" not in files and "杭州" not in files and "memory.search" in files


async def test_review_writes_portrait_when_missing_old_or_changed(app, fake_llm):
    """画像不再只等夜里：复核每一轮顺手问 portrait.due()——还没有、旧格式（句子没分主题）、记忆改过超过 portrait_min_gap_hours 才重写；没内容时不写也不记 no_signal。"""
    import os
    import time

    assert app.portrait.due() == ""  # 空模板：没东西可写
    app.ws.write("MEMORY.md", MEM)
    calls = []

    def answer(m, role, t):
        calls.append(role)
        return finish(portrait="x", sentences=[{"theme": "likes", "text": "你不吃香菜。", "refs": [2]}])
    fake_llm.responder = answer
    assert app.portrait.due() == "missing"
    out = await app.memory_review.run(trigger="loop")
    assert out["outcome"] == "portrait" and "我了解的你" in out["summary"] and app.portrait.get()["themes"]  # loop 把 summary 记成进展
    assert app.portrait.due() == "" and (await app.memory_review.run())["outcome"] == "idle"

    app.ws.path("memory/portrait.json").unlink()  # 旧画像：句子没有主题
    assert app.portrait.due() == "old_format"
    await app.portrait.run_if_due()
    n = len(calls)
    app.ws.write("MEMORY.md", MEM + "- 最近在学游泳\n")
    assert app.portrait.due() == ""  # 刚写过：记忆改了也先不重写
    p = app.ws.path("memory/portrait.md")
    os.utime(p, (time.time() - 7 * 3600, time.time() - 7 * 3600))
    assert app.portrait.due() == "changed" and (await app.portrait.run_if_due())["why"] == "changed" and len(calls) == n + 1


async def test_injection_without_portrait_is_capped(app):
    from pam.base import design

    rows = "".join(f"- 第{i}件近况，写得长一点好凑够字数，看看会不会被截断\n" for i in range(80))
    app.ws.write("MEMORY.md", f"# MEMORY\n\n## 近况\n{rows}\n## 偏好\n- 不吃香菜\n\n## 长期事实\n\n## 边界\n- 别主动提老东家\n")
    text = app.agent.prompt.memory_digest()
    cap = design.policy("memory").get("inject.fallback_chars", 1200)
    assert "第0件近况" in text and "第79件近况" not in text and "条没放进来" in text
    assert "## 边界\n- 别主动提老东家" in text and "## 偏好\n- 不吃香菜" in text
    assert len(text) < cap + 300 and "## 长期事实" not in text  # 空小节不带


async def test_page_groups_same_source_entries(app):
    rpc = seed(app)
    with app.db.write() as c:
        for i in range(4):
            c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at,origin) VALUES(?,?,?,?,?,?,?,?,?)",
                      (f"s{i}", "state", f"{i}号，他在编辑器里写记账小程序", "m", "", "kept", "r", 100 + i, "screen:mac.screen"))
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at,origin) VALUES('t1','state','他最近常打电话给妈妈','m','','kept','r',90,'device:android.call_log')")
    page = await rpc.call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None)
    rec = next(s for s in page["sections"] if s["key"] == "recent")
    assert [(g["key"], g["count"], g["claims"][0]) for g in rec["groups"]] == [("screen:mac.screen", 4, "s3")]
    assert rec["groups"][0]["latest"].startswith("3号") and len(rec["items"]) == 6  # 条目照旧全给（旧客户端），组只是怎么显示


def test_low_signal_capped_per_round_and_trimmed_for_portrait(app):
    from pam.mem.memory import Memory

    cited = [{"origin": "screen:mac.screen", "salience": s, "text": f"屏幕{i}"} for i, s in enumerate((2, 1, 3, 2))]
    cited += [{"origin": "message:android.sms", "text": "短信"}, {"origin": "chat", "text": "聊天"}]
    kept, n = Memory._cap_low_signal(cited)
    assert n == 2 and [c["text"] for c in kept] == ["屏幕0", "屏幕2", "短信", "聊天"]

    lines = [f"{d}，他在编辑器里写记账小程序的第{d}个功能" for d in ("一", "二", "三", "四", "五")]
    app.ws.write("MEMORY.md", "# MEMORY\n\n## 近况\n" + "".join(f"- {x}\n" for x in lines) + "- 他最近常打电话给妈妈\n")
    with app.db.write() as c:
        for i, x in enumerate(lines):
            c.execute("INSERT INTO memory_claims(claim_id,kind,text,status,created_at,origin) VALUES(?,?,?,?,?,?)", (f"l{i}", "state", x, "kept", 100 + i, "screen:mac.screen"))
    src = app.portrait.source("MEMORY.md")
    assert "第五个" in src and "第三个" in src and "第二个" not in src and "第一个" not in src and "妈妈" in src  # 只留最新 3 行


async def test_portrait_skips_empty(app, fake_llm):
    fake_llm.responder = lambda m, role, t: (_ for _ in ()).throw(AssertionError("不该调模型"))
    for lang, expected in (("zh", "还没有足够的信息生成个人画像。"), ("en", "There isn't enough information for a profile yet.")):
        app.cfg.language = lang
        result = await app.portrait.run()
        assert result["outcome"] == "no_signal" and result["summary"] == expected


def test_forget_plan_says_chat_lines_deleted(app):
    app.ws.write("MEMORY.md", "# MEMORY\n- 前任叫阿杰\n")
    plan = app.forget.plan(["阿杰"], None)
    assert any("聊天记录里写到它的那几行会删掉" in x for x in plan["limits"])
    assert not any("原话还在" in x for x in plan["limits"])


async def test_internal_markers_stripped_at_write_and_cleaned(app, fake_llm):
    """巡检 444977：近况露出「[state_change] …（m2：原话）」。来源是核查清单的行格式被 judge 改写 text 时抄回；
    写入层去掉，旧数据 upkeep 清洗（claims 表 + MEMORY.md），memory.page 再兜底一次，三端拿到的都是干净正文。"""
    from pam.mem.memory import strip_markers

    def sys_of(m) -> str:
        return m[0]["content"]

    assert strip_markers("[state_change] 任务接近收尾。（m2：已确认\"就叫添加云主机\"）") == "任务接近收尾。"
    assert strip_markers("住在杭州（上月从上海搬来）") == "住在杭州（上月从上海搬来）"  # 正文自己的括号不动
    assert strip_markers("（m3：只有引用）") == "（m3：只有引用）"  # 去完是空就保留原文

    # 1) 写入：judge 把清单格式抄回 text，入库前去掉
    app.session_store.add_message("main", "user", "这周在杭州出差")

    def r(m, role, t):
        st = step_of(m)
        if st == "memory/extract":
            return finish(claims=[{"kind": "state", "text": "[state] 这周在杭州出差", "source": "m1", "quote": "这周在杭州出差"}])
        if st == "memory/verify_claims":
            assert "[state] 这周在杭州出差（m1：" in sys_of(m)
            return finish(verdicts=[{"index": 0, "verdict": "keep", "text": "[state] 用户这周在杭州出差。（m1：这周在杭州出差）"}])
        return finish(edits=[], reviews=[])

    fake_llm.responder = r
    await app.memory.consolidate()
    texts = [x["text"] for x in app.db.all("SELECT text FROM memory_claims")]
    assert texts == ["用户这周在杭州出差。"], texts

    # 3) 展示兜底：还没清洗的行，memory.page 也不带标记出去
    with app.db.write() as c:
        c.execute("UPDATE memory_claims SET text='[fact] 养了一只猫（n1：猫）' WHERE claim_id='d1'")
    page = await Rpc(app, background=lambda c: None).call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None)
    assert all("[" not in i["text"] and "（n1" not in i["text"] for s in page["sections"] for i in s["items"])
