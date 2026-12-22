# 长期论证与更新（docs/design/portrait.md §C，memory_review.py）：印证加把握、有第二份材料就升为确定；被否定降级并留记录；到期没有新证据过期；
# 用户删过的不再从同一份材料推出来；闲时复核（同一件事合并 / 印证 / 否定）；没读成的图重读；画像每句带依据。
from __future__ import annotations

import json
import re
import time

from conftest import finish, step_of
from test_memory_infer import add_claim, add_item, claims, mem_responder, rpc
from test_proactive_pipeline import _companion_defaults, _restore_design_state  # noqa: F401

DAY = 86400
NOW = time.time()


def put_claim(app, cid, text, *, ref, origin="image:android.screenshots", topic=None, seen=None, created=None, **kw):
    add_claim(app, cid, text, origin=origin, topic=topic, created=created, **kw)
    with app.db.write() as c:
        c.execute("UPDATE memory_claims SET source_ref=?, observed_at=? WHERE claim_id=?", (ref, seen or NOW, cid))


def row(app, cid) -> dict:
    return app.db.one("SELECT * FROM memory_claims WHERE claim_id=?", (cid,))


def changes(app, cid=None) -> list[str]:
    return [r["action"] for r in app.db.all("SELECT action FROM memory_changes" + (" WHERE claim_id=?" if cid else "") + " ORDER BY created_at, rowid", (cid,) if cid else ())]


def same_as(text, topic):
    return mem_responder(material=lambda m: [{"kind": "state", "text": text, "source": "n1", "quote": text[-6:], "topic": topic}])[0]


async def test_second_source_promotes(app, fake_llm):
    """另一份材料也这么说：把握上升并升为确定（不看是不是同一天、同一类来源），记忆页看得到几份材料和这次变化。再来一份只记印证。"""
    put_claim(app, "clm_a", "用户在准备搬到杭州", ref="obs:shot1", topic="搬家", seen=NOW - 3 * DAY)
    add_item(app, "2026-11-10 聊天截图里用户在准备搬到杭州", source="image:android.screenshots", kind="image", ref="obs:shot2", seen=NOW - 3 * DAY + 60)
    fake_llm.responder = same_as("用户在准备搬到杭州", "搬家")
    await app.memory.consolidate()
    r = row(app, "clm_a")
    assert r["confidence"] == 0.8 and r["hypothesis"] == 0 and changes(app, "clm_a") == ["promoted"]  # 同一天、同一类来源的第二份：也算印证
    add_item(app, "文件：杭州租房合同.pdf，用户在准备搬到杭州", source="file:mac.fs", kind="file", ref="obs:file9", seen=NOW - DAY)
    await app.memory.consolidate()
    r = row(app, "clm_a")
    assert r["confidence"] == 0.8 and r["hypothesis"] == 0 and changes(app, "clm_a") == ["promoted", "corroborated"]
    page = await rpc(app).call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None)
    it = next(i for s in page["sections"] for i in s["items"] if i["claim_id"] == "clm_a")
    assert it["evidence"] == 3 and it["hypothesis"] is False and it["confidence"] == 0.8
    assert [c["action"] for c in page["changes"]] == ["corroborated", "promoted"] and page["changes"][0]["claim_id"] == "clm_a"
    assert "也这么说" in page["changes"][0]["reason"]
    # 同一份材料再报一遍不重复算
    add_item(app, "文件：杭州租房合同.pdf，用户在准备搬到杭州", source="file:mac.fs", kind="file", ref="obs:file9", seen=NOW - DAY)
    await app.memory.consolidate()
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_evidence WHERE claim_id='clm_a'")["n"] == 3 and len(changes(app, "clm_a")) == 2


async def test_deleted_is_not_rederived_from_same_material(app, fake_llm):
    """用户删过的：同一份材料重读时不再推出来（删除连主题词一起清，别的材料推出的是全新条目，封顶规则只管改写，见 test_memory_infer）。"""
    put_claim(app, "clm_x", "用户可能在找新工作", ref="obs:shot7", topic="找工作")
    with app.db.write() as cx:
        app.memory_review.change(cx, row(app, "clm_x"), "corroborated", "另一张截图也这么说")
    await rpc(app).call("memory.forget", {"claim_id": "clm_x"}, None)
    assert changes(app) == [] and (await rpc(app).call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None))["changes"] == []  # 变化记录跟着删
    add_item(app, "截图：招聘网站页面，用户可能在找新工作", source="image:android.screenshots", kind="image", ref="obs:shot7", seen=NOW)  # 同一张图被重读
    fake_llm.responder = same_as("用户可能在找新工作", "找工作")
    await app.memory.consolidate()
    assert [c["text"] for c in claims(app) if c["text"]] == []
    add_item(app, "截图：另一个招聘页面，用户可能在找新工作", source="image:android.screenshots", kind="image", ref="obs:shot8", seen=NOW - 2 * DAY)
    await app.memory.consolidate()
    assert [c["text"] for c in claims(app) if c["text"]] and not [c for c in claims(app) if c["claim_id"] == "clm_x" and c["text"]]


async def test_state_extends_on_new_evidence_else_expires_with_a_record(app, fake_llm):
    put_claim(app, "clm_s", "用户这阵子在装修", ref="obs:s1", topic="装修", seen=NOW - 13 * DAY)
    put_claim(app, "clm_t", "用户近期在成都出差", ref="obs:t1", topic="出差", seen=NOW - 20 * DAY)
    with app.db.write() as c:
        c.execute("UPDATE memory_claims SET valid_until=? WHERE claim_id='clm_s'", (NOW + DAY,))
        c.execute("UPDATE memory_claims SET valid_until=? WHERE claim_id='clm_t'", (NOW - DAY,))
    add_item(app, "截图：建材订单，用户这阵子在装修", source="image:android.screenshots", kind="image", ref="obs:s2", seen=NOW)
    fake_llm.responder = same_as("用户这阵子在装修", "装修")
    await app.memory.consolidate()
    s, t = row(app, "clm_s"), row(app, "clm_t")
    assert s["status"] == "kept" and s["valid_until"] > NOW + 13 * DAY and "extended" in changes(app, "clm_s")
    assert t["status"] == "expired" and changes(app, "clm_t") == ["expired"]
    page = await rpc(app).call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None)
    exp = next(c for c in page["changes"] if c["action"] == "expired")
    assert exp["claim_id"] is None and "出差" in exp["display"]  # 已经不在记忆页上的条目，变化还看得到，但点不过去


async def test_idle_review_merges_supports_and_demotes(app, fake_llm):
    app.ws.write("MEMORY.md", "# MEMORY\n\n## 长期事实\n- 用户在北京海淀上班\n- 用户的公司在北京海淀区\n- 用户养了一只叫团子的猫\n- 用户在做 easychat 项目\n")
    old = NOW - 10 * DAY
    put_claim(app, "c1", "用户在北京海淀上班", ref="obs:a1", topic="工作地点", kind="fact", seen=old, created=old)
    put_claim(app, "c2", "用户的公司在北京海淀区", ref="obs:a2", topic="工作地点", kind="fact", origin="file:mac.fs", seen=NOW - 2 * DAY, created=NOW - 100)
    put_claim(app, "c3", "用户养了一只叫团子的猫", ref="obs:a3", topic="宠物", kind="fact", seen=old, created=old)
    add_claim(app, "c4", "我家猫叫团子", kind="fact", origin="chat", topic="宠物", conf=0.8, hyp=0, created=NOW - 50)
    put_claim(app, "c5", "用户在做 easychat 项目", ref="obs:a5", topic="easychat", kind="fact", seen=old, created=old)
    put_claim(app, "c6", "用户已经不做 easychat 了，转去做 Familiar", ref="obs:a6", topic="easychat", kind="fact", origin="file:mac.fs", seen=NOW - DAY, created=NOW - 10)
    seen = []

    def pair(txt, key):
        """清单里第一条提到 key 的结论（[n] 开头那行）和它下面第一条相关条目的字母。一对条目只会问一次，哪边当结论都行。"""
        return next(int(ln[1:ln.index("]")]) for ln in txt.splitlines() if re.match(r"\[\d+\] （", ln) and key in ln), "a"

    def judge(m, role, t):
        assert step_of(m) == "memory_review/judge"
        seen.append(m[0]["content"])
        out = []
        for key, relation in (("海淀", "same"), ("团子", "support"), ("easychat", "against")):
            n, o = pair(m[0]["content"], key)
            out.append({"claim": n, "other": o, "relation": relation, "reason": "新材料说他转去做 Familiar 了" if relation == "against" else ""})
        return finish(verdicts=out)

    fake_llm.responder = judge
    res = await app.memory_review.run()
    assert res["outcome"] == "reviewed", res
    assert len(re.findall(r"^\[\d+\] （", seen[0], re.M)) == 3 and "   a. " in seen[0] and "用户自己说的" in seen[0]  # 三对各问一次，不正反各问一遍
    # 同一件事：留更早的那条，证据并在一起（两天、两类来源 → 升为确定），重复的那行从文件里拿掉
    assert row(app, "c2")["status"] == "superseded" and row(app, "c1")["hypothesis"] == 0 and row(app, "c1")["confidence"] == 0.8
    assert changes(app, "c1") == ["merged", "promoted"]
    md = app.ws.read("MEMORY.md")
    assert "用户在北京海淀上班" in md and "公司在北京海淀区" not in md
    # 用户自己在聊天里说了：直接算数
    assert row(app, "c3")["hypothesis"] == 0 and changes(app, "c3") == ["promoted"]
    # 被更新的材料否定：降级、退回假设、留记录；再被否定一次降到底，标过期并从文件里拿掉
    c5 = row(app, "c5")
    assert c5["status"] == "kept" and c5["confidence"] == 0.4 and c5["hypothesis"] == 1 and changes(app, "c5") == ["demoted"]
    page = await rpc(app).call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None)
    dem = next(c for c in page["changes"] if c["action"] == "demoted")
    assert dem["claim_id"] == "c5" and "Familiar" in dem["reason"]
    put_claim(app, "c7", "用户把 easychat 仓库归档了", ref="obs:a7", topic="easychat", kind="fact", origin="browser:chrome", seen=time.time(), created=time.time())

    def judge2(m, role, t):
        lines = m[0]["content"].splitlines()
        i = next(k for k, ln in enumerate(lines) if "在做 easychat 项目" in ln)  # 这一对里 c5 可能是结论，也可能是相关条目
        if re.match(r"\[\d+\] （", lines[i]):
            return finish(verdicts=[{"claim": int(lines[i][1:lines[i].index("]")]), "other": "a", "relation": "against", "reason": "仓库已归档"}])
        n = next(int(ln[1:ln.index("]")]) for ln in reversed(lines[:i]) if re.match(r"\[\d+\] （", ln))
        return finish(verdicts=[{"claim": n, "other": lines[i].strip()[0], "relation": "against", "reason": "仓库已归档"}])

    fake_llm.responder = judge2
    await app.memory_review.run()
    assert row(app, "c5")["status"] == "expired" and changes(app, "c5") == ["demoted", "stale"] and "在做 easychat 项目" not in app.ws.read("MEMORY.md")
    # 没有新的相关条目：不调模型
    fake_llm.responder = lambda m, role, t: (_ for _ in ()).throw(AssertionError("不该调模型"))
    assert (await app.memory_review.run())["outcome"] == "idle"


async def test_review_merge_keeps_the_call_name_in_user_md(app, fake_llm):
    """A28：并掉的那条提到他的账号名（路径里带着），USER.md「称呼：」那行和它字面重合度高，被当成同一件事清空了。
    复核不碰 USER.md 的标签行；记忆页删一条提到这个名字的推断也不清称呼。"""
    app.ws.write("USER.md", "# USER\n<!-- 你在帮的这个人。\n     「他在意的事」：在做的事。 -->\n名字：\n称呼：familiaruser01\n时区：\n\n## 他在意的事\n")
    app.ws.write("MEMORY.md", "# MEMORY\n\n## 近况\n- 他最近在编辑器里处理 muse-ref 工作区（路径 /Users/familiaruser01/Documents/muse-ref），涉及小程序开发任务\n")
    put_claim(app, "k1", "他在编辑器里推进 muse-ref 相关开发任务", ref="obs:k1", topic="开发", kind="state", origin="screen:mac.screen", seen=NOW - 3 * DAY, created=NOW - 3 * DAY)
    put_claim(app, "d1", "他最近在编辑器里处理 muse-ref 工作区（路径 /Users/familiaruser01/Documents/muse-ref），涉及小程序开发任务", ref="obs:k2", topic="开发",
              kind="state", origin="screen:mac.screen", seen=NOW - DAY, created=NOW - DAY)
    fake_llm.responder = lambda m, role, t: finish(verdicts=[{"claim": 1, "other": "a", "relation": "same"}])
    assert (await app.memory_review.run())["outcome"] == "reviewed"
    assert row(app, "d1")["status"] == "superseded"
    assert "称呼：familiaruser01" in app.ws.read("USER.md") and "muse-ref 工作区" not in app.ws.read("MEMORY.md")
    put_claim(app, "d2", "他在终端里用 familiaruser01 这个账号登录服务器", ref="obs:k3", kind="fact", origin="screen:mac.screen")
    await rpc(app).call("memory.forget", {"claim_id": "d2"}, None)
    assert "称呼：familiaruser01" in app.ws.read("USER.md")


def test_consolidation_cannot_clear_a_filled_label():
    from pam.mem.memory import check_edits

    lines = ["# USER", "名字：", "称呼：小林", "", "## 他在意的事"]
    ok, probs = check_edits(lines, [{"op": "replace", "line": 3, "text": "称呼："}], 10_000, title="# USER", profile=True)
    assert ok == [] and "不能清空" in probs[0]
    ok, _ = check_edits(lines, [{"op": "replace", "line": 3, "text": "称呼：小李"}, {"op": "replace", "line": 2, "text": "名字：林一"}], 10_000, title="# USER", profile=True)
    assert len(ok) == 2


async def test_review_never_touches_what_the_user_said(app, fake_llm):
    add_claim(app, "u1", "我在上海工作", kind="fact", origin="user_said", topic="工作地点", conf=1.0, hyp=0, explicit=1, created=NOW - 5 * DAY)
    put_claim(app, "m1", "用户在北京工作", ref="obs:b1", topic="工作地点", kind="fact", seen=NOW, created=NOW)
    asked = []

    def judge(m, role, t):
        asked.append(m[0]["content"])
        return finish(verdicts=[{"claim": 1, "other": "a", "relation": "against"}])

    fake_llm.responder = judge
    await app.memory_review.run()
    assert len(asked) == 1 and asked[0].count("[1]") == 1 and "[2]" not in asked[0]  # 只复核材料结论 m1，用户说的那条只当参照
    assert row(app, "u1")["status"] == "kept" and row(app, "u1")["confidence"] == 1.0
    assert row(app, "m1")["status"] == "kept" and changes(app) == []  # 更早的话不能否定更新的材料；等用户自己说


async def test_device_facts_are_not_reviewed_or_lowered(app, fake_llm):
    """第一分钟里设备直接给的事实（把握 1）不拿去复核；整理时碰上别的材料也这么说，把握不会被「加」低，被否定也不动。
    真实验证里，一张手机截图「印证」了「在用 Xiaomi（Android）」，把握反而从 1 掉到了 0.8。"""
    put_claim(app, "d1", "在用 Xiaomi 14（Android）", ref="", origin="device:first_open", topic="设备", kind="fact", conf=1.0, hyp=0, created=NOW - DAY)
    put_claim(app, "m1", "用户在 Android 手机上配置模型", ref="obs:s1", topic="设备", kind="fact", created=NOW)
    asked = []

    def judge(m, role, t):
        asked.append(m[0]["content"])
        return finish(verdicts=[{"claim": 1, "other": "a", "relation": "support"}])

    fake_llm.responder = judge
    await app.memory_review.run()
    assert len(asked) == 1 and row(app, "d1")["reviewed_at"] is None and row(app, "m1")["reviewed_at"]  # 被复核的只有材料结论，设备给的只当参照
    with app.db.write() as cx:
        d1 = row(app, "d1")
        assert app.memory_review.support(cx, d1, "obs:s1", "image:android.screenshots", NOW) == "corroborated"
        assert app.memory_review.against(cx, d1, row(app, "m1")) is None
    assert row(app, "d1")["confidence"] == 1.0 and row(app, "d1")["hypothesis"] == 0 and changes(app, "d1") == []


async def test_unread_images_are_requeued_when_vision_is_available(app, monkeypatch):
    from pam.ingest import images

    src = "android.screenshots"
    app.ingest.register_source(src, platform="android", origin_kind="image")
    meta = "\n[meta] album=Screenshots; name=s.jpg; size={}; type=screenshot"
    app.ingest.put_observations(src, [{"kind": "image", "text": "a" + meta.format("1220x2712"), "raw_ref": f"raw:{src}/1.jpg", "dedup_key": "1"},
                                      {"kind": "image", "text": "b" + meta.format("1220x2712"), "raw_ref": f"raw:{src}/2.jpg", "dedup_key": "2"},
                                      {"kind": "image", "text": "c" + meta.format("1220x9800"), "raw_ref": f"raw:{src}/3.jpg", "dedup_key": "3"}])
    ids = {r["text"][0]: r["id"] for r in app.db.all("SELECT id, text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id")}
    with app.db.write() as c:
        c.execute("UPDATE observations SET summarized_at=1")
        c.execute("UPDATE observations SET entities=? WHERE id=?", (json.dumps([{"type": "image_skip", "value": "no_vision"}]), ids["a"]))
        c.execute("UPDATE observations SET entities=? WHERE id=?", (json.dumps([{"type": "image_type", "value": "chat"}]), ids["b"]))
        c.execute("UPDATE observations SET entities=? WHERE id=?", (json.dumps([{"type": "image_skip", "value": "no_vision"}]), ids["c"]))
    pend = lambda: {r["id"] for r in app.db.all("SELECT id FROM observations WHERE summarized_at IS NULL")}  # noqa: E731
    assert app.memory_review.requeue_images() == 1 and pend() == {ids["a"]}  # 读过的不动；长图本来就不给看图，不重读
    for _ in range(3):  # 每张最多重读 2 次
        with app.db.write() as c:
            c.execute("UPDATE observations SET summarized_at=1, entities=? WHERE id=?", (json.dumps([{"type": "image_skip", "value": "unreadable"}]), ids["a"]))
        app.memory_review.requeue_images()
    assert pend() == set()

    async def no(app_, role):
        return False, "没有看图模型"

    monkeypatch.setattr(images, "can_see", no)
    assert (await app.memory_review.run())["outcome"] == "idle"


async def test_portrait_sentences_trace_back_to_entries(app, fake_llm):
    app.ws.write("USER.md", "# USER\n称呼：小林\n")
    app.ws.write("MEMORY.md", "# MEMORY\n\n## 长期事实\n- 用户在北京海淀上班\n- 用户养了一只叫团子的猫\n")
    put_claim(app, "p1", "用户在北京海淀上班", ref="obs:p1", kind="fact", hyp=0)
    put_claim(app, "p2", "用户养了一只叫团子的猫", ref="obs:p2", kind="fact", hyp=1)  # 只从一张照片看出来的
    seen = {}

    def r(m, role, t):
        seen["task"] = m[0]["content"]
        return finish(portrait="你叫小林，在海淀上班。家里有只猫叫团子。你喜欢爬山。",
                      sentences=[{"text": "你叫小林，在海淀上班。", "refs": [1, 2]}, {"text": "家里好像有只猫叫团子（推断）。", "refs": [3]},
                                 {"text": "你喜欢爬山。", "refs": [9]}, {"text": "你很努力。", "refs": []}])

    fake_llm.responder = r
    assert (await app.portrait.run())["outcome"] == "written"
    assert "[1] 称呼：小林" in seen["task"] and "[2] 用户在北京海淀上班\n" in seen["task"]
    assert "[3] 用户养了一只叫团子的猫（推断）" in seen["task"]  # 还只是推断的行标出来，画像里不能写成确定的事
    p = (await rpc(app).call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None))["portrait"]
    assert p["text"] == "你叫小林，在海淀上班。家里好像有只猫叫团子。"  # 找不到依据的两句没有写进去；标记不进正文
    assert [s["claims"] for s in p["sentences"]] == [["p1"], ["p2"]]
    fake_llm.responder = lambda m, role, t: finish(portrait="你叫小林。")  # 没按句给：照整段写，不出依据
    await app.portrait.run()
    p = app.portrait.get()
    assert p["text"] == "你叫小林。" and p["sentences"] == []


async def test_review_changes_rewrite_portrait_only_outside_the_gap(app, fake_llm):
    """复核改了条目（这里是被新材料否定、降为推断）：「我了解的你」跟着重写，但守 page.portrait_min_gap_hours——
    刚写过就不再调模型；一轮接一轮都有变化时（大批材料进来）不是每一轮都重写一遍。"""
    import os

    app.ws.write("MEMORY.md", "# MEMORY\n\n## 长期事实\n- 用户在做 easychat 项目\n- 用户常去城西的游泳馆\n- 用户每周三晚上学日语\n")
    old = NOW - 10 * DAY
    put_claim(app, "c5", "用户在做 easychat 项目", ref="obs:a5", topic="easychat", kind="fact", seen=old, created=old)
    put_claim(app, "c8", "用户常去城西的游泳馆", ref="obs:a8", topic="游泳", kind="fact", seen=old, created=old)
    put_claim(app, "c11", "用户每周三晚上学日语", ref="obs:a11", topic="日语", kind="fact", seen=old, created=old)
    calls = {"judge": 0, "portrait": 0}

    def r(m, role, t):
        if step_of(m) == "memory_review/judge":
            calls["judge"] += 1
            lines = m[0]["content"].splitlines()
            n = next(int(ln[1:ln.index("]")]) for ln in lines if re.match(r"\[\d+\] （", ln))
            return finish(verdicts=[{"claim": n, "other": "a", "relation": "against", "reason": "新材料说的不一样"}])
        if step_of(m).startswith("about_you"):  # 复核顺手跑的「关于你」是另一条工作流，不算画像调用
            return finish()
        calls["portrait"] += 1
        return finish(portrait="x", sentences=[{"theme": "other", "text": "你常去游泳。", "refs": [2]}])

    fake_llm.responder = r
    assert (await app.portrait.run())["outcome"] == "written" and calls["portrait"] == 1
    put_claim(app, "c6", "用户已经不做 easychat 了", ref="obs:a6", topic="easychat", kind="fact", origin="file:mac.fs", seen=NOW - DAY, created=time.time())
    res = await app.memory_review.run()
    assert res["outcome"] == "reviewed" and calls["judge"] == 1 and "demoted" in changes(app)
    assert calls["portrait"] == 1  # 画像刚写过：这一轮有变化也不重写
    put_claim(app, "c9", "用户把游泳卡退了", ref="obs:a9", topic="游泳", kind="fact", origin="file:mac.fs", seen=NOW - DAY, created=time.time() + 1)
    await app.memory_review.run()
    assert calls["judge"] == 2 and calls["portrait"] == 1  # 紧接着的下一轮又有变化：还是不重写
    pth = app.ws.path("memory/portrait.md")
    os.utime(pth, (time.time() - 7 * 3600, time.time() - 7 * 3600))  # 离上次写画像过了间隔
    put_claim(app, "c12", "用户把日语课停了", ref="obs:a12", topic="日语", kind="fact", origin="browser:chrome", seen=NOW, created=time.time() + 2)
    await app.memory_review.run()
    assert calls["judge"] == 3 and calls["portrait"] == 2  # 文件没动、条目的把握变了：过了间隔照样重写
    assert changes(app) == ["demoted"] * 3


def test_two_againsts_in_one_batch_both_count(app):
    """同一批里两条否定：第二条从第一条降过的把握值往下减（0.6 → 0.4 → 0.2），降到底标过期。"""
    put_claim(app, "clm_d", "用户每天去健身房", ref="obs:g1", topic="健身", kind="fact", origin="file:mac.fs")
    c = row(app, "clm_d")
    with app.db.write() as cx:
        assert app.memory_review.against(cx, c, {"claim_id": "o1", "source_ref": "obs:g2", "origin": "file:mac.fs"}) == "demoted"
        assert app.memory_review.against(cx, c, {"claim_id": "o2", "source_ref": "obs:g3", "origin": "file:mac.fs"}) == "stale"
    r = row(app, "clm_d")
    assert r["confidence"] == 0.2 and r["status"] == "expired" and c["confidence"] == 0.2
