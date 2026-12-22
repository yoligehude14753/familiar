# 动态无限流 1d 排序与调整面板：feedstream.prefs.get/set 存 kv feed_stream.prefs（AI 占比、探索位间隔、排序、屏蔽话题 / 源），
# 夹值 / 枚举校验 → bad_request；只影响之后的 feedstream.next；set 成功发 feed.updated {change: stream_prefs}
import time

import pytest

from pam.feeds.feed_stream import DEFAULT_PREFS, SOURCES, TOPIC_NAMES
from pam.base.rpc_base import RpcError
from test_feed_stream import gen_items, gen_responder, rpc, stream  # noqa: F401  stream 夹具


async def drain(app, n=None, per=6):
    """把池子刷空（或刷满 n 批），每张标已读（免得下一次被当没看过的补回），返回下发的 unit。"""
    nxt = rpc(app).handler("feedstream.next")
    us, k = [], 0
    while n is None or k < n:
        out = await nxt({"n": per}, None)
        if not out["units"]:
            break
        us += out["units"]; k += 1
        for u in out["units"]:
            app.feed.seen(u["unit_id"], 1500)
    return us


def uses(app):
    return [r["use"] for r in app.db.all("SELECT h.use FROM harvest_items h JOIN units u ON u.unit_id=h.unit_id ORDER BY u.position")]


def ready_by(app, col):
    return {r["k"]: r["n"] for r in app.db.all(f"SELECT {col} AS k, COUNT(*) AS n FROM harvest_items WHERE state='ready' GROUP BY {col}")}


async def test_curation_only_receives_user_goals(stream, fake_llm):
    from conftest import step_of

    app, _, _ = stream
    app.goals.create("用户目标唯一标记", source="user_goal")
    app.goals.create("自动追踪唯一标记", source="assistant_tracking")
    await app.feed_stream._run()
    calls = [c for c in fake_llm.calls if step_of(c["messages"]) == "feed_stream/curate"]
    assert calls
    text = "\n".join(str(m.get("content") or "") for c in calls for m in c["messages"])
    assert "用户目标唯一标记" in text
    assert "自动追踪唯一标记" not in text


async def test_defaults_and_panel_counts(stream):
    app, _, _ = stream
    r = await rpc(app).handler("feedstream.prefs.get")({}, None)
    assert r["prefs"] == DEFAULT_PREFS == {"ai_ratio": 0.4, "explore_every": 6, "order": "recommended", "muted_topics": [], "muted_sources": []}
    assert [t["name"] for t in r["topics"]] == list(TOPIC_NAMES) and all(t["n"] == 0 for t in r["topics"])  # 池空：TOPICS 全部、n=0、按 TOPICS 顺序
    assert [s["name"] for s in r["sources"]] == list(SOURCES) and all(s["n"] == 0 for s in r["sources"])
    await app.feed_stream._run()
    r = await rpc(app).handler("feedstream.prefs.get")({}, None)
    assert r["topics"][0] == {"name": "科技/AI", "n": 16} and r["topics"][1]["n"] == 0 and len(r["topics"]) == len(TOPIC_NAMES)
    by = ready_by(app, "source")
    assert {s["name"]: s["n"] for s in r["sources"] if s["n"]} == by and set(by) == {"36氪", "IT之家", "V2EX", "B站热门"} and sum(by.values()) == 16
    # 存盘坏了用默认
    app.db.kv_set("feed_stream.prefs", "不是 JSON")
    assert app.feed_stream.prefs() == DEFAULT_PREFS
    app.db.kv_set("feed_stream.prefs", '{"ai_ratio": "x", "explore_every": 7, "order": 3, "muted_topics": "a"}')
    assert app.feed_stream.prefs() == DEFAULT_PREFS


async def test_set_then_get_clamps_and_rejects(stream):
    app, _, _ = stream
    st, gt = rpc(app).handler("feedstream.prefs.set"), rpc(app).handler("feedstream.prefs.get")
    r = await st({"ai_ratio": 0.37, "explore_every": 3, "order": "newest", "muted_topics": ["科技/AI", "不存在", "科技/AI", "美食"], "muted_sources": ["V2EX", "V2EX", "没有这个源"]}, None)
    want = {"ai_ratio": 0.35, "explore_every": 3, "order": "newest", "muted_topics": ["科技/AI", "美食"], "muted_sources": ["V2EX"]}
    assert r["prefs"] == want and "topics" in r and "sources" in r
    assert (await gt({}, None))["prefs"] == want
    assert (await st({"ai_ratio": 1.7}, None))["prefs"]["ai_ratio"] == 1.0  # 只传一个字段：别的不动、超界夹住
    assert (await st({"ai_ratio": -2, "muted_sources": []}, None))["prefs"] == {**want, "ai_ratio": 0.0, "muted_sources": []}
    assert (await st({"explore_every": 6.0, "order": None}, None))["prefs"]["explore_every"] == 6  # None 当没传
    for bad in ({"explore_every": 5}, {"explore_every": "6"}, {"order": "hot"}, {"ai_ratio": "0.5"}, {"ai_ratio": True}, {"muted_topics": "科技/AI"}, {"muted_sources": [1]}):
        with pytest.raises(RpcError) as e:
            await st(bad, None)
        assert e.value.code == "bad_request", bad
    with pytest.raises(RpcError) as e:
        await st([], None)
    assert e.value.code == "bad_request"
    assert (await gt({}, None))["prefs"]["explore_every"] == 6  # 失败的 set 没动存盘


async def test_module_off(app):
    for m in ("feedstream.prefs.get", "feedstream.prefs.set"):
        with pytest.raises(RpcError) as e:
            await rpc(app).call(m, {})
        assert e.value.code == "module_disabled"


async def test_set_emits_stream_prefs_event(stream):
    app, _, _ = stream
    seq0 = app.bus.last_seq()
    await rpc(app).handler("feedstream.prefs.set")({"order": "newest"}, None)
    evs = [e for e in app.bus.since(seq0) if e["event"] == "feed.updated"]
    assert evs and evs[-1]["payload"] == {"change": "stream_prefs"}
    seq1 = app.bus.last_seq()
    with pytest.raises(RpcError):
        await rpc(app).handler("feedstream.prefs.set")({"order": "x"}, None)
    assert not [e for e in app.bus.since(seq1) if e["event"] == "feed.updated"]  # 失败不发


async def test_explore_every_zero_and_three(stream):
    app, _, _ = stream
    await app.feed_stream._run()
    app.feed_stream._harvested_at = time.time()
    app.feed_stream.set_prefs({"explore_every": 0})
    ne = ready_by(app, "use").get("explore", 0)
    us = await drain(app)
    assert len(us) == 16 and 2 <= ne < 16
    u = uses(app)
    assert "explore" not in u[:16 - ne] and u[16 - ne:] == ["explore"] * ne  # 没有探索位；探索池只在主位用完时兜底


async def test_explore_every_three(stream):
    app, _, _ = stream
    await app.feed_stream._run()
    app.feed_stream._harvested_at = time.time()
    app.feed_stream.set_prefs({"explore_every": 3})
    await drain(app, 2)
    u = uses(app)
    assert [u[i] for i in (2, 5, 8, 11)] == ["explore"] * 4 and "explore" not in [u[i] for i in (0, 1, 3, 4, 6, 7, 9, 10)]


async def test_newest_order(stream):
    app, _, _ = stream
    await app.feed_stream._run()
    app.feed_stream._harvested_at = time.time()
    app.feed_stream.set_prefs({"explore_every": 12})  # 他指定了间隔：探索卡只进探索位，主位里没有
    # 让每张的时间不一样：标题序号越大越新；最旧的那张优先级最高
    with app.db.write() as c:
        c.execute("UPDATE harvest_items SET fetched_at = fetched_at - 3600 * (20 - CAST(substr(title, 3) AS INTEGER))")
        c.execute("UPDATE harvest_items SET priority = 1.0 WHERE state='ready' AND use!='explore' AND fetched_at = (SELECT MIN(fetched_at) FROM harvest_items WHERE state='ready' AND use!='explore')")
    oldest = app.db.one("SELECT title FROM harvest_items WHERE priority = 1.0")["title"]
    newest = app.db.one("SELECT title FROM harvest_items WHERE state='ready' AND use!='explore' ORDER BY fetched_at DESC LIMIT 1")["title"]
    first = lambda: app.db.one("SELECT h.title FROM units u JOIN harvest_items h ON h.unit_id=u.unit_id ORDER BY u.position DESC LIMIT 1")["title"]  # noqa: E731
    out = await rpc(app).handler("feedstream.next")({"n": 1}, None)
    assert len(out["units"]) == 1 and first() == oldest  # recommended：优先级压过时间
    app.feed_stream.set_prefs({"order": "newest"})
    out = await rpc(app).handler("feedstream.next")({"have": [out["units"][0]["unit_id"]], "n": 1}, None)
    assert first() == newest  # newest：只看时间
    # 之后每张也按时间降序（一张一张要，避开「相邻不同源」的让位）
    for _ in range(4):
        have = [u["unit_id"] for u in app.db.all("SELECT unit_id FROM units")]
        await rpc(app).handler("feedstream.next")({"have": have, "n": 1}, None)
    ts = [r["fetched_at"] for r in app.db.all("SELECT h.fetched_at FROM units u JOIN harvest_items h ON h.unit_id=u.unit_id WHERE u.position BETWEEN 1 AND 4 ORDER BY u.position")]
    assert len(ts) == 4 and ts == sorted(ts, reverse=True) and "explore" not in uses(app)[:6]


async def test_muted_sources_and_topics(stream):
    app, _, _ = stream
    await app.feed_stream._run()
    app.feed_stream._harvested_at = time.time()
    by = ready_by(app, "source")
    app.feed_stream.set_prefs({"muted_sources": ["V2EX", "B站热门"]})
    us = await drain(app)
    srcs = {u["sources"][0]["title"] for u in us}
    assert srcs == {"36氪", "IT之家"} and len(us) == by["36氪"] + by["IT之家"]
    assert app.feed_stream.pool_size() == by["V2EX"] + by["B站热门"]  # 屏蔽的还在池里，没被删
    app.feed_stream.set_prefs({"muted_sources": [], "muted_topics": ["科技/AI"]})
    out = await rpc(app).handler("feedstream.next")({}, None)
    assert out["units"] == [] and out["done"] == "exhausted"  # 全部话题都屏蔽了：没得发
    app.feed_stream.set_prefs({"muted_topics": []})
    rest = await drain(app)  # 放开后已下发的不重排、剩下的接着来
    assert len(rest) == 16 - len(us) and {u["sources"][0]["title"] for u in rest} == {"V2EX", "B站热门"}


@pytest.fixture
def gen_stream(app, fake_llm, monkeypatch):
    log: list[str] = []
    fake_llm.responder = gen_responder(log)

    async def fetch():
        return gen_items(), {}
    monkeypatch.setattr(app.feed_stream, "fetch", fetch)
    app.modules.set("feed_stream", True)
    return app


async def test_ai_ratio_zero_hides_gen_cards(gen_stream):
    app = gen_stream
    assert (await app.feed_stream._run())["gen"] == 2
    app.feed_stream._harvested_at = time.time()
    app.feed_stream.set_prefs({"ai_ratio": 0})
    us = await drain(app)
    assert us and all(u["origin"] == "harvest" for u in us) and app.feed_stream.gen.ready() == 2  # 生成卡留在池里
    app.feed_stream.set_prefs({"ai_ratio": 1.0})
    more = await drain(app)  # 调回来：剩下的生成卡接着出，已下发的不动
    assert [u["origin"] for u in more] == ["gen", "gen"]


async def test_feed_gen_ratio_respects_adjacent_source(gen_stream):
    """G10-F6：生成卡占比位也过相邻同源检查。ai_ratio=1.0 时主位还有别的来源，就不连着出两张生成卡（除非已无别的可选）。"""
    app = gen_stream
    await app.feed_stream._run()
    app.feed_stream._harvested_at = time.time()
    app.feed_stream.set_prefs({"ai_ratio": 1.0})
    us = await drain(app)
    origins = [u["origin"] for u in us]
    assert origins.count("gen") == 2 and "harvest" in origins
    first_gen = origins.index("gen")
    assert origins[first_gen + 1] != "gen", origins  # 两张生成卡之间隔着搜集卡


async def test_ai_ratio_one_and_topic_mute_spares_gen(gen_stream):
    app = gen_stream
    await app.feed_stream._run()
    app.feed_stream._harvested_at = time.time()
    app.feed_stream.set_prefs({"ai_ratio": 1.0, "muted_topics": ["科技/AI"]})  # 话题屏蔽不影响生成卡
    us = await drain(app)
    assert [u["origin"] for u in us] == ["gen", "gen"]
