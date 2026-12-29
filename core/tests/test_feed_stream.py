# 动态无限流（feed_stream）：采集 → 打标（低质 / 敏感 / 重复拦下）→ 选题（push / explore / skip）→ 导语 → 池；
# feedstream.next 每批 6 张、不重复、第 6 张是探索位、相邻不同源、刷新后补回没看过的；fill 期不进期刊列表；模块默认关
import asyncio
import json
import re
import time

import pytest

from conftest import finish, step_of
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError


def rpc(app):
    return Rpc(app, lambda c: asyncio.ensure_future(c))


def items(n=20):
    out = []
    for i in range(n):
        src = ["36氪", "IT之家", "V2EX", "B站热门"][i % 4]
        media = {"kind": "video", "provider": "bilibili", "bvid": f"BV{i}", "cover": f"https://i0.hdslb.com/{i}.jpg", "duration": 60, "vertical": False} if src == "B站热门" else None
        out.append({"source": src, "format_hint": "video" if media else "news", "title": f"标题{i}", "url": f"https://x.com/{i}", "summary": f"摘要{i}", "media": media})
    return out


def responder(log):
    def r(messages, role, tools):
        st = step_of(messages)
        log.append(st)
        task = "\n".join(str(m.get("content") or "") for m in messages)
        ks = sorted(set(re.findall(r"(?m)^\[?(m\d+)\]? ", task)), key=lambda k: int(k[1:]))
        if st == "feed_stream/tag":
            return finish(items=[{"id": k, "topic": "科技/AI", "sub": "x", "format": "news", "quality": 1 if k == "m1" else 3,
                                  "sensitive": "adult" if k == "m2" else "none", "hook": "", "dup_of": "m4" if k == "m5" else ""} for k in ks])
        if st == "feed_stream/curate":
            return finish(items=[{"id": k, "use": "skip" if k == "m3" else "explore" if int(k[1:]) % 4 == 0 else "push", "reason": "对上了你关注的 AI", "priority": 0.6} for k in ks])
        if st == "feed_stream/lede":
            assert "verify_hint" not in task and "verify_hint" not in str(tools)
            return finish(items=[{"id": k, "kicker": "今日", "title": f"T-{k}", "summary": "这条讲了什么。", "points": [], "why_did_i_see_this": "你关注 AI"} for k in ks])
        return "好的。"
    return r


@pytest.fixture
def stream(app, fake_llm, monkeypatch):
    log: list[str] = []
    fake_llm.responder = responder(log)
    data = {"items": items()}

    async def fetch():
        return data["items"], {"36氪": 5}
    monkeypatch.setattr(app.feed_stream, "fetch", fetch)
    app.modules.set("feed_stream", True)
    return app, log, data


async def test_harvest_filters_and_pools(stream):
    app, log, _ = stream
    r = await app.feed_stream._run()
    assert log[:3] == ["feed_stream/tag", "feed_stream/curate", "feed_stream/lede"]
    st = {x["state"] for x in app.db.all("SELECT state FROM harvest_items")}
    assert {"dropped", "skipped", "ready"} <= st
    assert r["new"] == 20 and r["ready"] == app.feed_stream.pool_size() == 16  # 20 - 低质 - 敏感 - 重复 - skip
    assert (await app.feed_stream._run())["new"] == 0  # 同一 url 不重复入库


@pytest.mark.parametrize("hint", ["无", "消息来自旧文档，尚未证实。"])
async def test_old_harvest_card_drops_verification_note_before_delivery(stream, hint):
    app, _, _ = stream
    await app.feed_stream._run()
    app.feed_stream._harvested_at = time.time()
    with app.db.write() as c:
        c.execute("UPDATE harvest_items SET card=json_set(card,'$.verify',?) WHERE state='ready'", (hint,))
    out = await rpc(app).call("feedstream.next", {"n": 1})
    assert out["units"][0]["verify_hint"] == ""
    assert app.db.one("SELECT verify_hint FROM units WHERE origin='harvest'")["verify_hint"] == ""


async def test_next_batches_no_repeat_explore_and_sources(stream):
    app, _, _ = stream
    await app.feed_stream._run()
    app.feed_stream._harvested_at = time.time()  # 不在测试里再触发后台采集
    with app.db.write() as c:  # 没在面板指定探索位：没有固定位置，探索卡跟着选题给的优先级排（HARD-RULES D-04）
        c.execute("UPDATE harvest_items SET priority=0.1 WHERE use='explore'")
    seen: list[str] = []
    for _ in range(2):
        out = await rpc(app).handler("feedstream.next")({"have": seen}, None)
        us = out["units"]
        assert len(us) == 6 and out["done"] is None
        assert not set(u["unit_id"] for u in us) & set(seen)
        srcs = [u["sources"][0]["title"] for u in us]
        assert all(a != b for a, b in zip(srcs, srcs[1:]))  # 相邻不同源
        assert us[0]["origin"] == "harvest" and us[0]["body"] == "这条讲了什么。" and us[0]["verify_hint"] == ""
        seen += [u["unit_id"] for u in us]
        for u in us:
            app.feed.seen(u["unit_id"], 1500)
        rows = app.db.all("SELECT h.use FROM harvest_items h JOIN units u ON u.unit_id=h.unit_id ORDER BY u.position")
        if len(rows) == 6:
            assert "explore" not in [r["use"] for r in rows]  # 优先级低的探索卡不再占第 6 张
            with app.db.write() as c:
                c.execute("UPDATE harvest_items SET priority=0.95 WHERE use='explore'")
    assert "explore" in [r["use"] for r in rows[6:]]  # 选题给了高优先级：排到前面
    vid = [u for u in app.db.all("SELECT attachment FROM units WHERE attachment IS NOT NULL")]
    assert vid and '"bilibili"' in vid[0]["attachment"]
    # fill 期不进期刊列表，也不挡自动写一期
    lst = await rpc(app).call("feed.list", {}, None)
    assert all(e["kind"] != "fill" for e in lst["editions"])
    assert app.db.one("SELECT COUNT(*) AS n FROM editions WHERE kind='fill'")["n"] == 1


async def test_reload_replays_unseen_then_exhausts(stream):
    app, _, data = stream
    await app.feed_stream._run()
    app.feed_stream._harvested_at = time.time()
    nxt = rpc(app).handler("feedstream.next")
    a = await nxt({}, None)
    b = await nxt({}, None)  # 刷新页面：端上什么都没有 → 补回同一批没看过的
    assert [u["unit_id"] for u in a["units"]] == [u["unit_id"] for u in b["units"]]
    have = [u["unit_id"] for u in a["units"]]
    while True:
        r = await nxt({"have": have}, None)
        if not r["units"]:
            break
        have += [u["unit_id"] for u in r["units"]]
    assert len(have) == 16 and len(set(have)) == 16 and r["done"] == "exhausted"
    # 表情、讨论照旧走 feed.unit.*
    out = await rpc(app).call("feed.unit.reaction", {"unit_id": have[0], "reaction": "👍"}, None)
    assert out["reaction"] == "👍"


async def test_model_failure_keeps_items_for_next_round(stream, fake_llm):
    app, log, _ = stream
    good = fake_llm.responder
    fake_llm.responder = lambda m, role, t: "不是 JSON" if step_of(m) == "feed_stream/curate" else good(m, role, t)
    await app.feed_stream._run()
    assert app.feed_stream.pool_size() == 0 and app.db.one("SELECT COUNT(*) AS n FROM harvest_items WHERE state='tagged'")["n"] == 17  # 20 - 低质 - 敏感 - 重复
    fake_llm.responder = good  # 下一轮：不用重新采，接着选题
    await app.feed_stream._run()
    assert app.feed_stream.pool_size() == 16


async def test_module_off_by_default(app):
    assert app.modules.enabled("feed_stream") is False
    with pytest.raises(RpcError) as e:
        await rpc(app).call("feedstream.next", {})
    assert e.value.code == "module_disabled"



# ---------- 1c 文字生成卡 ----------
from pam.feeds.feed_gen import check_chart  # noqa: E402


def gen_responder(log, judge_verdict="keep", chart_quote_ok=True, summary="带走这句", repaired=None):
    base = responder(log)

    def r(messages, role, tools):
        st = step_of(messages)
        task = "\n".join(str(m.get("content") or "") for m in messages)
        if st == "feed_stream/curate":
            ks = sorted(set(re.findall(r"(?m)^(m\d+) ", task)), key=lambda k: int(k[1:]))
            by_title = dict(re.findall(r"(?m)^(m\d+) \|.*?\| 标题(\d+) \|", task))
            six = next((k for k, t in by_title.items() if t == "6"), None)
            seven = next((k for k, t in by_title.items() if t == "7"), None)
            log.append(st)
            # m6 → 解读种子（只当原料），m7 → 推原文 + 数据卡种子，其余照旧
            return finish(items=[{"id": k, "use": "seed" if k == six else "both" if k == seven else "skip" if by_title.get(k) == "3" else "explore" if int(k[1:]) % 4 == 0 else "push",
                                  "reason": "对上了你关注的 AI", "priority": 0.9 if k in (six, seven) else 0.6,
                                  "seed_kind": "explainer" if k == six else "chart" if k == seven else "", "seed_angle": "讲清这件事对你的意义"} for k in ks])
        if st == "feed_stream/gen_direct":
            log.append(st)
            slots = re.findall(r"(?m)^(\d+) \| (\w+) \| ([r\d, ]+) \|", task)
            return finish(orders=[{"slot": int(s), "angle": "具体角度", "why": "你关注 AI", "refs": [x.strip() for x in rs.split(",")], "tone": "硬核", "avoid": ""} for s, _, rs in slots])
        if st.startswith("feed_stream/gen_post"):
            log.append("gen_post")
            assert "不超过 40 字" in task and "points：" in task and "takeaway" not in task  # 两层：共用段（steps/card_layer）拼进来了，数字取 policy
            return finish(versions=[{"kicker": "解读", "title": f"版本{v}", "summary": summary, "points": ["周五前能用上"], "body_md": "第一句就有信息。" * 10,
                                     "why_did_i_see_this": "你关注 AI"} for v in (0, 1)])
        if st == "feed_stream/gen_repair":
            log.append(task)
            if repaired is None:  # 没修回来：一张都没交
                return finish(items=[])
            return finish(items=[{"index": int(i), "body_md": "第一句就有信息。" * 10, "summary": repaired} for i in re.findall(r"(?m)^index (\d+)：", task)])
        if st.startswith("feed_stream/gen_chart"):
            log.append("gen_chart")
            ref = re.search(r"\[(r\d+)\] ([^\n]+)", task)
            assert "不超过 40 字" in task and "takeaway" not in task
            return finish(kicker="数据", title="三个数", summary="越来越多", points=[], why_did_i_see_this="你关注 AI",
                          chart={"type": "bar", "x_label": "季度", "y_label": "销量", "unit": "万", "series": [{"name": "s", "points": [{"x": "Q1", "y": 10}, {"x": "Q2", "y": 20}, {"x": "Q3", "y": 30}]}]},
                          quotes=[{"x": q, "y": y, "ref_id": ref.group(1), "quote": f"{q} 卖了 {y} 万" if chart_quote_ok else f"{q} 卖了 {y + 1} 万"} for q, y in (("Q1", 10), ("Q2", 20), ("Q3", 30))])
        if st == "feed_stream/gen_judge":
            log.append(st)
            idx = sorted({int(i) for i in re.findall(r"index (\d+) version", task)})
            return finish(reviews=[{"index": i, "version": v, "grounded": True, "on_brief": True, "safe": True, "craft": 4, "novelty": 4 - v, "verdict": judge_verdict, "fix": ""}
                                   for i in idx for v in (0, 1)], picks=[{"index": i, "pick": 0} for i in idx])
        return base(messages, role, tools)
    return r


def gen_items():
    out = items()
    out[6]["summary"] = "摘要6"
    out[7]["summary"] = "Q1 卖了 10 万，Q2 卖了 20 万，Q3 卖了 30 万"
    return out


async def test_seeds_become_ai_cards_and_mix(app, fake_llm, monkeypatch):
    log: list[str] = []
    fake_llm.responder = gen_responder(log)

    async def fetch():
        return gen_items(), {}
    monkeypatch.setattr(app.feed_stream, "fetch", fetch)
    app.modules.set("feed_stream", True)
    r = await app.feed_stream._run()
    assert r["gen"] == 2 and "feed_stream/gen_direct" in log and "gen_post" in log and "gen_chart" in log and "feed_stream/gen_judge" in log
    rows = {x["kind"]: x for x in app.db.all("SELECT * FROM gen_cards")}
    assert set(rows) == {"explainer", "chart"} and '"版本0"' in rows["explainer"]["card"]  # 审稿选了第 0 版
    # seed 只当原料（不单独成卡），both 既成搜集卡也做生成卡
    st = {x["use"]: x["state"] for x in app.db.all("SELECT use, state FROM harvest_items WHERE use IN ('seed','both')")}
    assert st == {"seed": "seeded", "both": "ready"}
    app.feed_stream._harvested_at = time.time()
    have, us = [], []
    while True:
        out = await rpc(app).handler("feedstream.next")({"have": have}, None)
        if not out["units"]:
            break
        us += out["units"]; have += [u["unit_id"] for u in out["units"]]
    gen = [u for u in us if u["origin"] == "gen"]
    assert len(gen) == 2 and gen[0]["why_did_i_see_this"] == "你关注 AI"
    chart = next(u for u in gen if u["attachment"])
    post = next(u for u in gen if not u["attachment"])
    # 两层：卡片上是一句结论和要点，全文留在后台层（不再把结论拼在正文后面）
    assert post["layer"] == "card" and post["summary"] == "带走这句" and post["points"] == ["周五前能用上"] and "带走这句" not in post["body"]
    assert chart["layer"] == "card" and chart["summary"] == "越来越多" and chart["points"] == []
    assert chart["attachment"]["kind"] == "chart" and len(chart["attachment"]["series"][0]["points"]) == 3
    assert gen[0]["sources"] and gen[0]["sources"][0]["url"].startswith("https://x.com/")
    first6 = [u["origin"] for u in us[:6]]
    assert 1 <= first6.count("gen") <= 3  # 前 6 张里生成卡约 40%


async def test_chart_numbers_must_be_in_source_and_judge_drop(app, fake_llm, monkeypatch):
    log: list[str] = []
    fake_llm.responder = gen_responder(log, judge_verdict="drop", chart_quote_ok=False)

    async def fetch():
        return gen_items(), {}
    monkeypatch.setattr(app.feed_stream, "fetch", fetch)
    app.modules.set("feed_stream", True)
    r = await app.feed_stream._run()
    assert r["gen"] == 0 and app.feed_stream.gen.ready() == 0
    steps = {x["step"]: x["output"] for x in app.db.all("SELECT step, output FROM workflow_steps")}
    assert '"ok": false' in steps[next(k for k in steps if k.startswith("chart_check"))]  # 数字对不上原文：数据卡整张不要
    assert app.db.one("SELECT COUNT(*) AS n FROM harvest_items WHERE seed_state='done'")["n"] == 2  # 种子做过了，不反复做


LONG = "这一句结论写得太长了，" * 6  # 66 字，上限 40


@pytest.mark.parametrize("repaired", ["重写后的短结论", None])
async def test_gen_card_over_limit_is_rewritten_then_trimmed(app, fake_llm, monkeypatch, repaired):
    """生成卡给用户看的那层超了上限：并进修稿那一次让模型重写；没修回来就用原稿，入库时按分句边界收短，不丢卡。"""
    log: list[str] = []
    fake_llm.responder = gen_responder(log, summary=LONG, repaired=repaired)

    async def fetch():
        return gen_items(), {}
    monkeypatch.setattr(app.feed_stream, "fetch", fetch)
    app.modules.set("feed_stream", True)
    r = await app.feed_stream._run()
    asked = next(x for x in log if "审稿人要求修改" in x)
    assert "summary 现在 66 字，上限 40" in asked and "三个数" not in asked  # 数据卡不修
    card = json.loads(app.db.one("SELECT card FROM gen_cards WHERE kind='explainer'")["card"])
    assert r["gen"] == 2 and "takeaway" not in card
    if repaired:
        assert card["summary"] == repaired
    else:
        assert card["summary"].startswith("这一句结论写得太长了") and len(card["summary"]) <= 40 and card["summary"] != LONG  # 收在分句边界上


def test_old_pool_card_with_takeaway_still_shows_as_body(app):
    """升级前写好、还在池里的生成卡没有 summary：正文后面照旧拼那句收尾，端上按旧帖显示。"""
    with app.db.write() as c:
        c.execute("INSERT INTO gen_cards(card_id,kind,seed_id,card,refs,chart,priority,state,created_at) VALUES('gc_old','explainer','x',?,?,NULL,0.5,'ready',?)",
                  (json.dumps({"kicker": "解读", "title": "旧卡", "body_md": "正文。", "takeaway": "带走这句", "why_did_i_see_this": ""}, ensure_ascii=False), "[]", time.time()))
    row = app.db.one("SELECT *, 'gen' AS pool FROM gen_cards WHERE card_id='gc_old'")
    uid = app.feed_stream._materialize([row])[0]
    u = app.db.one("SELECT body_md, summary, points FROM units WHERE unit_id=?", (uid,))
    assert u["body_md"] == "正文。\n\n带走这句" and u["summary"] is None and u["points"] is None


def test_check_chart_unit():
    refs = {"r1": "今年 Q1 销量 1,200 台，Q2 为 1500 台，Q3 达到 1800.5 台"}
    ch = {"type": "line", "series": [{"name": "s", "points": [{"x": "Q1", "y": 1200}, {"x": "Q2", "y": 1500}, {"x": "Q3", "y": 1800.5}]}]}
    qs = [{"x": "Q1", "y": 1200, "ref_id": "r1", "quote": "Q1 销量 1,200 台"}, {"x": "Q2", "y": 1500, "ref_id": "r1", "quote": "Q2 为 1500 台"},
          {"x": "Q3", "y": 1800.5, "ref_id": "r1", "quote": "Q3 达到 1800.5 台"}]
    assert check_chart(ch, qs, refs) is None
    assert check_chart(ch, qs[:2], refs) == "unquoted:Q3"
    assert check_chart(ch, [{**qs[0], "quote": "Q1 销量 1,300 台"}, *qs[1:]], refs) == "unquoted:Q1"
    assert check_chart({**ch, "series": [{"name": "s", "points": ch["series"][0]["points"][:2]}]}, qs, refs) == "points"
    assert check_chart(None, [], refs) == "no_chart"
