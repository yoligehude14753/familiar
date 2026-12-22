# 数据摄取层（ingest 模块，status/mvp/contracts/ingest-schema.md）：迁移幂等、hash 去重、水位只在写入成功后推进、摘要钩子、TTL、
# 整源删除级联（observations / memory_items / claims 经 memory.forget / 原始仓）、RPC 形状与错误码、模块关着时回 module_disabled。
from __future__ import annotations
from task_run_helpers import run_task


import pytest

from pam.store.db import now
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError

SRC = "mac.safari_history"


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


class Conn:
    def __init__(self, node_ids=("mac1",)):
        self.who = {"platform": "macos", "node_id": node_ids[0] if node_ids else "x"}
        self.node_ids = set(node_ids)
        self.platform = "macos"


def reg(app, source=SRC, **kw):
    return app.ingest.register_source(source, platform=kw.pop("platform", "macos"), origin_kind=kw.pop("origin_kind", "browser"), **kw)


def events(app, name="ingest.updated"):
    seen: list[dict] = []
    app.bus.observe(lambda ev: seen.append(ev["payload"]) if ev["event"] == name else None)
    return seen


# ---------- 迁移 ----------
def test_register_source_idempotent_keeps_user_switches(app):
    r = reg(app, permission="not_determined")
    assert r["origin"] == "browser:mac.safari_history" and r["read_enabled"] and r["sync_enabled"] and r["cursor"] is None
    app.ingest.set_switches(SRC, sync_enabled=False)
    r = reg(app, origin_kind="file", permission="granted")  # 重复登记：只更新权限，不改用户开关和 origin
    assert r["permission"] == "granted" and r["sync_enabled"] is False and r["origin"] == "browser:mac.safari_history"
    for bad in ({"source": "Safari"}, {"source": "a"}, {"source": "a.b.c.d"}):
        with pytest.raises(ValueError):
            app.ingest.register_source(bad["source"], platform="macos", origin_kind="browser")
    with pytest.raises(ValueError):
        app.ingest.register_source("mac.x", platform="symbian", origin_kind="browser")
    with pytest.raises(ValueError):
        app.ingest.register_source("mac.x", platform="macos", origin_kind="chat")


# ---------- 去重 ----------
def test_hash_dedup(app):
    reg(app)
    seen = events(app)
    items = [{"kind": "visit", "text": "Rust 异步教程", "observed_at": 1762700000.0}, {"kind": "visit", "text": "西藏路书", "observed_at": 1762700100.0}]
    assert app.ingest.put_observations(SRC, items) == 2
    assert app.ingest.put_observations(SRC, items) == 0  # 同一批重报：全部跳过
    assert app.ingest.put_observations(SRC, [items[0], items[0], {**items[0], "observed_at": 1762700001.0}]) == 1  # 批内重复只算一次；时间不同算新事件
    # dedup_key：同一条记录（联系人改了版本前）重复上报不新增，即使文字变了
    assert app.ingest.put_observations(SRC, [{"kind": "bookmark", "text": "A", "dedup_key": "bm:1"}]) == 1
    assert app.ingest.put_observations(SRC, [{"kind": "bookmark", "text": "A 改名", "dedup_key": "bm:1"}]) == 0
    reg(app, "win.chrome_history", platform="windows")  # 不同源同文字不互相去重
    assert app.ingest.put_observations("win.chrome_history", [items[0]]) == 1
    assert app.db.one("SELECT COUNT(*) AS n FROM observations WHERE source=?", (SRC,))["n"] == 4
    assert app.ingest.get_source(SRC)["items_count"] == 4
    assert [e["added"] for e in seen if e["source"] == SRC and e["change"] == "observations"] == [2, 1, 1]  # 0 条新增不发 observations 事件


# ---------- 水位 ----------
def test_cursor_advances_only_after_successful_write(app):
    reg(app)
    ing = app.ingest
    assert ing.put_observations(SRC, [{"kind": "visit", "text": "a"}], cursor={"rowid": 10}) == 1
    assert ing.get_cursor(SRC) == {"rowid": 10}
    with pytest.raises(ValueError):  # 一条坏的：整批不写、水位不动
        ing.put_observations(SRC, [{"kind": "visit", "text": "b"}, {"kind": "visit", "text": ""}], cursor={"rowid": 20})
    assert ing.get_cursor(SRC) == {"rowid": 10}
    assert app.db.one("SELECT COUNT(*) AS n FROM observations")["n"] == 1
    assert ing.put_observations(SRC, [], cursor={"rowid": 30}) == 0  # 没有新数据也能记下扫到哪里
    assert ing.get_cursor(SRC) == {"rowid": 30} and ing.get_source(SRC)["last_synced_at"]
    ing.set_state(SRC, "error", "读不到 History.db")
    assert ing.get_source(SRC)["error"] == "读不到 History.db"
    assert ing.put_observations(SRC, [{"kind": "visit", "text": "c"}], cursor={"rowid": 40}) == 1
    assert ing.get_source(SRC)["state"] == "idle" and ing.get_source(SRC)["error"] is None  # 成功写入清掉错误
    ing.set_switches(SRC, read_enabled=False)  # 读取关着：不写、水位不动
    assert ing.put_observations(SRC, [{"kind": "visit", "text": "d"}], cursor={"rowid": 50}) == 0
    assert ing.get_cursor(SRC) == {"rowid": 40} and not ing.enabled(SRC)
    with pytest.raises(KeyError):
        ing.put_observations("mac.nope", [])


def test_ttl_from_policy_and_purge(app):
    reg(app)
    ing = app.ingest
    raw = ing.raw_dir(SRC) / "2026-11-10"
    raw.mkdir()
    (raw / "a.json").write_text("{}")
    (raw / "b.json").write_text("{}")
    ing.put_observations(SRC, [{"kind": "visit", "text": "x", "raw_ref": f"raw:{SRC}/2026-11-10/a.json#row=1"},
                               {"kind": "visit", "text": "y", "raw_ref": f"raw:{SRC}/2026-11-10/b.json"},
                               {"kind": "visit", "text": "z", "raw_ref": f"raw:{SRC}/2026-11-10/b.json#row=2", "observed_at": 1.0}])
    rows = app.db.all("SELECT text, created_at, ttl_until FROM observations o JOIN observation_bodies b ON b.obs_id=o.id")
    assert all(r["ttl_until"] is None for r in rows)  # 还没摘要的不过期
    with app.db.write() as c:
        c.execute("UPDATE observations SET ttl_until=1, summarized_at=1 WHERE id IN (SELECT obs_id FROM observation_bodies WHERE text IN ('x', 'y'))")
    out = ing.purge_expired()
    assert out == {"observations": 2, "kept_as_ref": 0, "raw_files": 1}  # b.json 还被 z 引用，留着
    assert not (raw / "a.json").exists() and (raw / "b.json").exists()
    assert ing.get_source(SRC)["items_count"] == 3  # 累计计数不因 TTL 减少
    assert ing._raw_path("raw:../../etc/passwd") is None


async def test_expiry_waits_for_summary_keeps_cited_and_drops_import_original(app, monkeypatch):
    """T-117：还没摘要的（含图片源暂停期间收下的）不过期；摘要时记「摘要时间 + 90 天」；被记忆条目当出处的只留一行出处；
    一批导入的观察都过期后原件一起删、批次说明留着。时钟用 now() 注入，不看真实钟点。"""
    import pam.ingest as ingest_mod
    from pam.ingest import imports

    reg(app)
    ing = app.ingest
    ing.summarizers.clear()
    t0 = 1_800_000_000.0
    monkeypatch.setattr(ingest_mod, "now", lambda: t0)
    ing.put_observations(SRC, [{"kind": "visit", "text": f"页面 {i}", "observed_at": t0 - 400 * 86400 + i} for i in range(3)])  # 很久以前的历史回读
    assert ing.purge_expired(t0 + 365 * 86400)["observations"] == 0  # 一年后还没摘要：一条不删
    assert ing.pending(SRC) == 3

    async def summarize(app_, obs):
        return [{"text": "常看 Rust 文档", "refs": [obs[0]["id"]]}]

    ing.register_summarizer(summarize)
    t1 = t0 + 365 * 86400
    monkeypatch.setattr(ingest_mod, "now", lambda: t1)
    await ing.observations_to_items()
    rows = app.db.all("SELECT id, ttl_until FROM observations WHERE source=?", (SRC,))
    assert all(r["ttl_until"] == pytest.approx(t1 + 90 * 86400) for r in rows)  # 摘要之后再留 90 天
    cited = app.db.one("SELECT source_ref FROM memory_items")["source_ref"][4:]
    out = ing.purge_expired(t1 + 91 * 86400)
    assert out["observations"] == 2 and out["kept_as_ref"] == 1
    left = app.db.one("SELECT id, text, ttl_until, raw_ref FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE source=?", (SRC,))
    assert left["id"] == cited and left["text"].startswith("（原文已过期删除") and SRC in left["text"] and left["ttl_until"] is None
    assert ing.purge_expired(t1 + 999 * 86400)["observations"] == 0  # 出处那行不再过期

    monkeypatch.setattr(imports, "now", lambda: t1)
    meta = imports.import_paste(app, "喜欢爬山\n不吃香菜")
    d = ing.raw_dir(meta["source"])
    (d / "export.zip").write_text("x")
    with app.db.write() as c:
        c.execute("UPDATE observations SET summarized_at=?, ttl_until=? WHERE source=?", (t1, t1 + 1, meta["source"]))
    ing.purge_expired(t1 + 2)
    assert not (d / "export.zip").exists() and (d / imports.META).exists()


# ---------- 摘要钩子 ----------
async def test_observations_to_items_hook(app):
    reg(app)
    reg(app, "android.contacts", platform="android", origin_kind="device")
    ing = app.ingest
    ing.summarizers.clear()  # App 构造时装的 C0-5 Summarizer 摘掉：这里只测钩子本身
    ing.put_observations(SRC, [{"kind": "visit", "text": f"页面 {i}", "observed_at": 1762700000.0 + i} for i in range(3)])
    ing.put_observations("android.contacts", [{"kind": "contact", "text": "张三"}])
    assert await ing.observations_to_items() == {"observations": 0, "items": 0, "pending": 4, "skipped_sources": ["android.contacts", SRC]}  # 没有 summarizer 不动（来源先后：通讯录在浏览前）
    got: list[list[dict]] = []

    async def summarize(app_, obs):
        got.append(obs)
        return [{"text": "最近在看 Rust 异步", "refs": [obs[0]["id"], obs[1]["id"]], "kind": "state"},
                {"text": "密码是 hunter2abc"},  # 疑似密码：丢弃
                {"text": "  "}]

    ing.register_summarizer(summarize, sources=[SRC])
    out = await ing.observations_to_items()
    assert out == {"observations": 3, "items": 1, "pending": 1, "skipped_sources": ["android.contacts"]}
    assert len(got) == 1 and [o["text"] for o in got[0]] == ["页面 2", "页面 1", "页面 0"] and got[0][0]["entities"] == []  # 先近后远
    it = app.db.one("SELECT * FROM memory_items WHERE source=?", ("browser:mac.safari_history",))
    assert it["text"] == "最近在看 Rust 异步" and it["kind"] == "state" and it["consolidated"] == 0
    assert it["source_ref"] == f"obs:{got[0][0]['id']},obs:{got[0][1]['id']}" and it["observed_at"] == 1762700002.0
    assert ing.pending(SRC) == 0
    assert (await ing.observations_to_items())["observations"] == 0  # 都处理过：不再调

    async def boom(app_, obs):
        raise RuntimeError("model down")

    ing.register_summarizer(boom)  # 全局兜底；抛错 = 这批不标，下次再试
    assert (await ing.observations_to_items())["pending"] == 1
    assert ing.pending("android.contacts") == 1


async def test_bad_item_is_isolated_and_source_moves_on(app):
    """T-118：一批里有一条每次都让整理失败：批次逐次减半找出它，单独试 3 次仍失败就隔离，其余照常进记忆；
    来源状态标出卡住 / 跳过了几条；模型暂时用不了（连不上）不缩批、不隔离。"""
    from pam.model.llm import LLMError
    from pam.entry.rpc import Rpc

    reg(app)
    ing = app.ingest
    ing.summarizers.clear()
    ing.put_observations(SRC, [{"kind": "visit", "text": f"页面 {i}", "observed_at": 1762700000.0 + i} for i in range(8)])
    down = {"on": True}
    sizes: list[int] = []

    async def summarize(app_, obs):
        sizes.append(len(obs))
        if down["on"]:
            raise LLMError("connection refused", kind="connect")
        if any(o["text"] == "页面 5" for o in obs):
            raise ValueError("模型回的格式坏了")
        return [{"text": f"看过 {o['text']}", "refs": [o["id"]]} for o in obs]

    ing.register_summarizer(summarize)
    for _ in range(3):
        await ing.observations_to_items()
    assert sizes == [8, 8, 8] and ing._stuck(SRC) is None and ing.skipped(SRC) == 0  # 连不上：原样重试，不算这批的错
    down["on"] = False
    for _ in range(12):
        await ing.observations_to_items()
        if not ing.pending(SRC):
            break
    assert ing.pending(SRC) == 0 and ing.skipped(SRC) == 1
    assert sizes[3:6] == [8, 4, 2]  # 先整批，失败后减半
    bad = app.db.one("SELECT entities, summarized_at FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE text='页面 5'")
    assert '"summarize_failed"' in bad["entities"] and bad["summarized_at"]
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_items")["n"] == 7
    v = next(s for s in (await Rpc(app, background=lambda c: None).call("sources.list", {}))["sources"] if s["source"] == SRC)
    assert v["skipped_items"] == 1 and not v["summarize_stuck"] and v["state"] == "error" and v["error"].startswith("部分内容整理不了")


async def test_transient_summarizer_failure_is_one_warning_line_not_a_traceback(app, caplog):
    """本机核没配模型来源（kind=config）或连不上：每拍每个来源都会撞一次，只记一行 WARNING（没有堆栈、没有 ERROR），也不缩批；
    真正的坏批（非暂时错误）仍记 ERROR 带堆栈并进入「整理卡住」。"""
    import logging

    from pam.model.llm import LLMError

    reg(app)
    ing = app.ingest
    ing.summarizers.clear()
    ing.put_observations(SRC, [{"kind": "visit", "text": f"页面 {i}", "observed_at": 1762700000.0 + i} for i in range(4)])
    mode = {"err": LLMError("所有模型/provider 均失败：没有 provider 服务这些模型")}

    async def summarize(app_, obs):
        raise mode["err"]

    ing.register_summarizer(summarize)
    assert LLMError("所有模型/provider 均失败：没有 provider 服务这些模型").kind == "config"
    with caplog.at_level(logging.DEBUG, logger="pam.ingest"):
        for _ in range(3):
            await ing.observations_to_items()
    recs = [r for r in caplog.records if r.name == "pam.ingest" and "summarizer" in r.getMessage()]
    assert recs and all(r.levelno == logging.WARNING and r.exc_info is None for r in recs)
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert ing._stuck(SRC) is None and ing.skipped(SRC) == 0 and ing.pending(SRC) == 4

    caplog.clear()
    mode["err"] = ValueError("模型回的格式坏了")
    with caplog.at_level(logging.DEBUG, logger="pam.ingest"):
        await ing.observations_to_items()
    bad = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert bad and bad[0].exc_info is not None and ing._stuck(SRC) is not None


# ---------- 整源删除 ----------
async def test_forget_cascades(app):
    reg(app)
    reg(app, "win.chrome_history", platform="windows")
    ing = app.ingest
    ing.put_observations(SRC, [{"kind": "visit", "text": "西藏路书", "observed_at": 1_762_700_000}], cursor={"rowid": 9})
    ing.put_observations("win.chrome_history", [{"kind": "visit", "text": "别的源"}])
    (ing.raw_dir(SRC) / "h.db").write_text("x")
    origin = "browser:mac.safari_history"
    t = now()
    md = app.ws.read("MEMORY.md")
    app.ws.write("MEMORY.md", md.rstrip("\n") + "\n- 可能在关注西藏自驾旅行路线\n", commit_msg="test")
    with app.db.write() as c:
        c.execute("INSERT INTO memory_items(item_id, text, source, created_at, source_ref) VALUES('mem_a', '看了西藏路书', ?, ?, 'obs:x')", (origin, t))
        c.execute("INSERT INTO memory_items(item_id, text, source, created_at) VALUES('mem_b', '聊天里说的', 'agent', ?)", (t,))
        for cid, text, org, st in (("clm_a", "可能在关注西藏自驾旅行路线", origin, "kept"), ("clm_b", "常用 Chrome 查资料", "browser:win.chrome_history", "kept"),
                                   ("clm_c", "早就被取代的旧推断", origin, "superseded")):
            c.execute("INSERT INTO memory_claims(claim_id, kind, text, status, created_at, origin, hypothesis) VALUES(?,?,?,?,?,?,1)", (cid, "fact", text, st, t, org))
    seen = events(app)
    out = await rpc(app).call("sources.forget", {"source": SRC})
    assert {k: out[k] for k in ("source", "observations", "items", "claims", "kept_claims", "raw_deleted")} == {
        "source": SRC, "observations": 1, "items": 1, "claims": 1, "kept_claims": 0, "raw_deleted": True}
    assert app.db.one("SELECT COUNT(*) AS n FROM observations WHERE source=?", (SRC,))["n"] == 0
    assert app.db.one("SELECT COUNT(*) AS n FROM observations")["n"] == 1  # 别的源不动
    assert {r["item_id"] for r in app.db.all("SELECT item_id FROM memory_items")} == {"mem_b"}
    claims = {r["claim_id"]: r for r in app.db.all("SELECT claim_id, status, text FROM memory_claims")}
    assert claims["clm_a"]["status"] == "forgotten" and claims["clm_a"]["text"] == ""
    assert claims["clm_c"]["text"] == "" and claims["clm_b"]["status"] == "kept"  # 取代链里的旧文字也抹掉；别的源的 claim 不动
    assert "西藏自驾" not in app.ws.read("MEMORY.md")  # memory.forget 连带删了 MEMORY.md 那一行
    assert not (app.cfg.data_dir / "raw" / SRC).exists()
    s = ing.get_source(SRC)
    assert s["cursor"] == {"rowid": 9} and s["items_count"] == 0 and s["read_enabled"]  # 水位不清（端上不从头重读），计数清空，开关保留
    # 整源删除记时间水位 deleted_at：删除前发生的再报上来不入库，之后的新数据照常收（不关开关、不留指纹表）
    assert s["deleted_at"]
    assert ing.put_observations(SRC, [{"kind": "visit", "text": "西藏路书", "observed_at": 1_762_700_000}]) == 0
    assert ing.put_observations(SRC, [{"kind": "visit", "text": "新看的网页", "observed_at": s["deleted_at"] + 60}]) == 1
    assert not app.db.one("SELECT 1 AS x FROM memory_corrections")  # 整源删除不算用户纠正
    assert {"source": SRC, "added": 0, "change": "forgotten"} in seen


# ---------- RPC ----------
async def test_rpc_list_set_publish_sync(app):
    r = rpc(app)
    conn = Conn()
    out = await r.call("sources.register", {"source": SRC, "platform": "macos", "origin_kind": "browser", "permission": "granted"}, conn)
    assert out["source"]["origin"] == "browser:mac.safari_history" and out["source"]["can_sync"] is True
    ms = 1762700000123
    out = await r.call("sources.publish", {"source": SRC, "items": [{"kind": "visit", "text": "a", "observed_at": ms, "entities": [{"type": "url", "value": "https://x"}]}],
                                           "cursor": {"visit_time": 1}, "device_id": "mac1"}, conn)
    assert out["added"] == 1 and out["cursor"] == {"visit_time": 1}
    row = app.db.one("SELECT observed_at, device_id, entities FROM observations")
    assert abs(row["observed_at"] - ms / 1000) < 1e-6 and row["device_id"] == "mac1" and "https://x" in row["entities"]
    lst = (await r.call("sources.list", {}))["sources"]
    assert lst[0]["source"] == SRC and lst[0]["observations"] == 1 and lst[0]["pending"] == 1 and lst[0]["items_count"] == 1
    assert isinstance(lst[0]["last_synced_at"], int) and lst[0]["last_synced_at"] > 1e12  # 毫秒
    for bad, code in (({"source": SRC, "items": "x"}, "bad_request"), ({"source": SRC, "items": [{"kind": "visit", "text": ""}]}, "bad_request"),
                      ({"source": SRC, "items": [{"kind": "v", "text": "t"}] * 201}, "bad_request"), ({"source": "mac.nope", "items": []}, "not_found"),
                      ({"source": SRC, "items": [], "device_id": "phone9"}, "forbidden"), ({"source": SRC, "items": [], "cursor": 3}, "bad_request")):
        with pytest.raises(RpcError) as e:
            await r.call("sources.publish", bad, conn)
        assert e.value.code == code, bad
    assert app.ingest.get_cursor(SRC) == {"visit_time": 1}
    # set
    seen = events(app)
    out = await r.call("sources.set", {"source": SRC, "sync_enabled": False})
    assert out["source"]["sync_enabled"] is False and out["source"]["read_enabled"] is True
    assert seen == [{"source": SRC, "added": 0, "change": "settings"}]
    for bad, code in (({"source": SRC}, "bad_request"), ({"source": SRC, "read_enabled": "no"}, "bad_request"), ({"source": "mac.nope", "read_enabled": True}, "not_found")):
        with pytest.raises(RpcError) as e:
            await r.call("sources.set", bad)
        assert e.value.code == code
    # sync：没有 Core 采集器 → 发给客户端
    req = events(app, "ingest.sync_requested")
    assert await r.call("sources.sync", {"source": SRC}) == {"source": SRC, "started": "client"}
    assert req == [{"source": SRC, "platform": "macos"}]
    await r.call("sources.set", {"source": SRC, "read_enabled": False})
    assert (await r.call("sources.publish", {"source": SRC, "items": [{"kind": "v", "text": "b"}], "cursor": {"visit_time": 2}}, conn))["cursor"] == {"visit_time": 1}
    with pytest.raises(RpcError) as e:
        await r.call("sources.sync", {"source": SRC})
    assert e.value.code == "bad_request"


async def test_sync_runs_core_syncer(app):
    import asyncio

    ing = app.ingest
    ing.register_source("agent.claude_code", platform="core", origin_kind="agent_runtime")
    ran = asyncio.Event()

    async def syncer(app_, source):
        app_.ingest.put_observations(source, [{"kind": "session", "text": "修 Core 测试"}], cursor={"offset": 7})
        ran.set()

    ing.register_syncer("agent.claude_code", syncer)
    tasks: list = []
    r = Rpc(app, background=lambda c: tasks.append(asyncio.ensure_future(c)))
    assert await r.call("sources.sync", {"source": "agent.claude_code"}) == {"source": "agent.claude_code", "started": "core"}
    assert ing.get_source("agent.claude_code")["state"] == "syncing"
    await asyncio.gather(*tasks)
    s = ing.get_source("agent.claude_code")
    assert ran.is_set() and s["state"] == "idle" and s["cursor"] == {"offset": 7} and s["items_count"] == 1

    async def broken(app_, source):
        raise OSError("目录不可读")

    ing.register_syncer("agent.claude_code", broken)
    await ing.run_syncer("agent.claude_code")
    s = ing.get_source("agent.claude_code")
    assert s["state"] == "error" and "目录不可读" in s["error"] and s["cursor"] == {"offset": 7}  # 失败水位不动


# ---------- 模块 ----------
async def test_module_default_on_and_off_disables(app):
    assert app.modules.enabled("ingest")
    assert {r["job_id"] for r in app.db.all("SELECT job_id FROM tasks WHERE kind='ingest'")} == {"heartbeat-ingest-summarize", "heartbeat-ingest-ttl", "heartbeat-media-text"}
    reg(app)
    app.ingest.put_observations(SRC, [{"kind": "visit", "text": "a"}], cursor={"rowid": 1})
    app.modules.set("ingest", False)
    r = rpc(app)
    for m, p in (("sources.list", {}), ("sources.set", {"source": SRC, "read_enabled": False}), ("sources.sync", {"source": SRC}),
                 ("sources.forget", {"source": SRC}), ("sources.register", {"source": SRC, "platform": "macos", "origin_kind": "browser"}),
                 ("sources.publish", {"source": SRC, "items": []})):
        with pytest.raises(RpcError) as e:
            await r.call(m, p)
        assert e.value.code == "module_disabled", m
    assert app.ingest.put_observations(SRC, [{"kind": "visit", "text": "b"}], cursor={"rowid": 2}) == 0  # 关着：采集写入不落库
    assert app.bus.emit("ingest.updated", {}).get("muted") is True
    run = await run_task(app, 'heartbeat-ingest-summarize', trigger='manual')
    assert "modules.ingest = false" in (run["result"] or "")
    app.modules.set("ingest", True)  # 打开：数据和水位都在
    assert app.ingest.get_cursor(SRC) == {"rowid": 1}
    assert (await r.call("sources.list", {}))["sources"][0]["observations"] == 1


async def test_ingest_jobs_run(app):
    reg(app)
    app.ingest.put_observations(SRC, [{"kind": "visit", "text": "a"}])
    run = await run_task(app, 'heartbeat-ingest-summarize', trigger='manual')
    assert run["status"] == "succeeded" and '"pending": 1' in run["result"]
    run = await run_task(app, 'heartbeat-ingest-ttl', trigger='manual')
    assert run["status"] == "succeeded" and '"observations": 0' in run["result"]
    assert not app.db.all("SELECT 1 FROM messages WHERE session_id='main' AND role='assistant'")  # 后台整理不投递消息


# ---------- 0.3.9 C6：sources.list 的水位只给摘要、sources.observations 只读分页 ----------
async def test_sources_list_cursor_is_brief_and_publish_keeps_full_cursor(app):
    import json

    r, conn = rpc(app), Conn()
    await r.call("sources.register", {"source": "mac.bookmarks", "platform": "macos", "origin_kind": "browser"}, conn)
    big = {"baseline": json.dumps({f"id{i}": "h" * 40 for i in range(600)}), "published": "258", "backfill_done": "1"}
    out = await r.call("sources.publish", {"source": "mac.bookmarks", "items": [{"kind": "browser.bookmark", "text": "a"}], "cursor": big, "device_id": "mac1"}, conn)
    assert out["cursor"] == big and app.ingest.get_cursor("mac.bookmarks") == big  # 采集方对账用的仍是完整水位
    lst = await r.call("sources.list", {})
    cur = lst["sources"][0]["cursor"]
    assert set(cur) == set(big) and cur["published"] == "258" and cur["backfill_done"] == "1"
    assert cur["baseline"].endswith(f"（共 {len(big['baseline'])} 字，已省略）") and len(json.dumps(lst)) < 1000 < len(big["baseline"])
    await r.call("sources.register", {"source": "mac.mail", "platform": "macos", "origin_kind": "mail"}, conn)
    assert next(s for s in (await r.call("sources.list", {}))["sources"] if s["source"] == "mac.mail")["cursor"] is None  # 没同步过仍是 null（Mac 靠它判断整源删除）


async def test_sources_observations_pages_by_source_and_time(app):
    r, conn = rpc(app), Conn()
    await r.call("sources.register", {"source": SRC, "platform": "macos", "origin_kind": "browser"}, conn)
    await r.call("sources.register", {"source": "mac.fs", "platform": "macos", "origin_kind": "file"}, conn)
    t0 = 1762700000000
    items = [{"kind": "browser.visit" if i % 2 else "browser.bookmark", "text": f"第 {i} 条 " + "长" * 900, "observed_at": t0 + i * 1000, "raw_ref": f"safari:{i}",
              "entities": [{"type": "url", "value": f"https://x/{i}"}]} for i in range(7)]
    await r.call("sources.publish", {"source": SRC, "items": items, "device_id": "mac1"}, conn)
    await r.call("sources.publish", {"source": "mac.fs", "items": [{"kind": "file.meta", "text": "~/a.md", "observed_at": t0}], "device_id": "mac1"}, conn)
    p1 = await r.call("sources.observations", {"source": SRC, "limit": 3})
    assert [o["text"][:5] for o in p1["observations"]] == ["第 6 条", "第 5 条", "第 4 条"] and p1["total"] == 7 and p1["next"]
    o = p1["observations"][0]
    assert o["observed_at"] == t0 + 6000 and len(o["text"]) == 500 and o["text_chars"] == 906 and o["entities"] == [{"type": "url", "value": "https://x/6"}]
    assert o["raw_ref"] == "safari:6" and o["device_id"] == "mac1" and o["summarized"] is False and o["source"] == SRC and o["created_at"] > 1e12
    p2 = await r.call("sources.observations", {"source": SRC, "limit": 3, "before": p1["next"]})
    p3 = await r.call("sources.observations", {"source": SRC, "limit": 3, "before": p2["next"]})
    assert [x["text"][:5] for x in p2["observations"] + p3["observations"]] == ["第 3 条", "第 2 条", "第 1 条", "第 0 条"] and p3["next"] is None
    rng = await r.call("sources.observations", {"source": SRC, "since": t0 + 2000, "until": t0 + 5000, "max_chars": 5})
    assert [x["text"] for x in rng["observations"]] == ["第 4 条", "第 3 条", "第 2 条"] and rng["total"] == 3 and rng["next"] is None
    assert (await r.call("sources.observations", {"source": SRC, "kind": "browser.bookmark"}))["total"] == 4
    assert (await r.call("sources.observations", {"source": "mac.fs"}))["total"] == 1
    for bad, code in (({}, "bad_request"), ({"source": "mac.nope"}, "not_found"), ({"source": SRC, "limit": 0}, "bad_request"), ({"source": SRC, "since": "x"}, "bad_request"),
                      ({"source": SRC, "before": "abc"}, "bad_request")):
        with pytest.raises(RpcError) as e:
            await r.call("sources.observations", bad)
        assert e.value.code == code
    assert len((await r.call("sources.observations", {"source": SRC, "limit": 9999}))["observations"]) == 7  # 上限 200，不报错


# ---------- MVP 核心集 A3：接上了哪些数据来源、各读到多少条 ----------
async def test_sources_list_counts_each_source_against_what_was_read(app):
    """两台设备、三个源（一个登记了还没读到东西）：sources.list 每个源的条数等于真正入库的条数，也等于 sources.observations 的 total；
    同一批重报不加数，删掉一个源只清它自己。"""
    r, mac, phone = rpc(app), Conn(("mac1",)), Conn(("ph1",))
    phone.platform, phone.who = "android", {"platform": "android", "node_id": "ph1"}
    for src, plat, kind in ((SRC, "macos", "browser"), ("mac.fs", "macos", "file"), ("android.sms", "android", "device")):
        await r.call("sources.register", {"source": src, "platform": plat, "origin_kind": kind, "permission": "granted"}, phone if plat == "android" else mac)
    visits = [{"kind": "browser.visit", "text": f"网页 {i}", "observed_at": 1762700000000 + i} for i in range(5)]
    files = [{"kind": "file.meta", "text": f"~/Documents/报告{i}.md"} for i in range(2)]
    assert (await r.call("sources.publish", {"source": SRC, "items": visits, "device_id": "mac1"}, mac))["added"] == 5
    assert (await r.call("sources.publish", {"source": "mac.fs", "items": files, "device_id": "mac1"}, mac))["added"] == 2
    assert (await r.call("sources.publish", {"source": SRC, "items": visits[:3], "device_id": "mac1"}, mac))["added"] == 0  # 重报
    want = {SRC: 5, "mac.fs": 2, "android.sms": 0}

    async def counts() -> dict:
        return {s["source"]: (s["observations"], s["items_count"]) for s in (await r.call("sources.list", {}))["sources"]}

    got = await counts()
    assert got == {k: (v, v) for k, v in want.items()}
    for src, n in want.items():
        assert app.db.one("SELECT COUNT(*) AS n FROM observations WHERE source=?", (src,))["n"] == n
        assert (await r.call("sources.observations", {"source": src}))["total"] == n
    await r.call("sources.forget", {"source": "mac.fs"})
    assert await counts() == {SRC: (5, 5), "mac.fs": (0, 0), "android.sms": (0, 0)}
