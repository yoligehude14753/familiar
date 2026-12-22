# iter-a-items-1：A 类「已确认但没修」清单（plan/tasks/A类待修清单.md）里 Core 侧的修复，每项一条触发用例 + 一条不误伤用例。
# 编号 K1..K18 对应清单。
import asyncio
import json

import pytest

from pam.base.rpc_base import RpcError
from pam.entry.rpc import Rpc
from pam.store.db import new_id, now
from test_gateway import client  # noqa: F401  （夹具）


def _rpc(app):
    return Rpc(app, lambda coro: asyncio.ensure_future(coro))


# ---- K1 只读方法登记成 write ----
async def test_k1_read_only_routes_are_registered_read(app):
    r = _rpc(app)
    table = r.export_table()
    assert table["artifacts.version"][0].kind == "read"
    assert table["tasks.delete_preview"][0].kind == "read"


async def test_k1_real_writes_still_write(app):
    table = _rpc(app).export_table()
    assert table["artifacts.revert"][0].kind == "write"
    assert table["tasks.delete"][0].kind == "write"


def test_k1_proto_table_matches():
    from pathlib import Path

    ms = {m["name"]: m for m in json.loads((Path(__file__).resolve().parents[2] / "proto" / "methods.json").read_text(encoding="utf-8"))["methods"]}
    assert ms["artifacts.version"]["kind"] == "read" and ms["tasks.delete_preview"]["kind"] == "read"
    assert ms["artifacts.revert"]["kind"] == "write"


# ---- K2 安装包清单 build/size 写坏 ----
@pytest.mark.parametrize("bad", ["abc", "", None, "1.5x", [1], {"a": 1}])
async def test_k2_manifest_with_garbage_numbers_still_answers(client, app, bad):
    d = app.cfg.data_dir / "dist"
    d.mkdir(exist_ok=True)
    (d / "ota-manifest.json").write_text(json.dumps({"windows-zh": {"version": "0.1.0+7", "build": bad, "file": "windows-zh.exe",
                                                                    "sha256": "", "size": bad, "notes": ""}}))
    r = await client.get("/v1/app/manifest?platform=windows&channel=zh")
    assert r.status == 200
    m = await r.json()
    assert m["build"] == 0 and m["size"] == 0 and m["version"] == "0.1.0+7"


async def test_k2_manifest_good_numbers_unchanged(client, app):
    d = app.cfg.data_dir / "dist"
    d.mkdir(exist_ok=True)
    (d / "ota-manifest.json").write_text(json.dumps({"windows-zh": {"version": "0.1.0+7", "build": "7", "file": "windows-zh.exe",
                                                                    "sha256": "", "size": 1234, "notes": ""}}))
    m = await (await client.get("/v1/app/manifest?platform=windows&channel=zh")).json()
    assert m["build"] == 7 and m["size"] == 1234


# ---- K3 feed.units.seen / ideas.generate 参数上限 ----
async def test_k3_feed_seen_rejects_oversized_and_garbage(app):
    r = _rpc(app)
    with pytest.raises(RpcError) as e:
        await r.call("feed.units.seen", {"unit_ids": [f"u{i}" for i in range(5000)]})
    assert e.value.code == "bad_request"
    with pytest.raises(RpcError) as e:
        await r.call("feed.units.seen", {"unit_ids": ["u1"], "dwell_ms": "很久"})
    assert e.value.code == "bad_request"


async def test_k3_feed_seen_normal_and_clamped(app, monkeypatch):
    seen = []
    monkeypatch.setattr(app.feed, "seen", lambda uid, dwell=0: seen.append((uid, dwell)) or {})
    r = _rpc(app)
    await r.call("feed.units.seen", {"unit_ids": ["a", "b"], "dwell_ms": 1500})
    await r.call("feed.units.seen", {"unit_ids": ["c"], "dwell_ms": -9})
    await r.call("feed.units.seen", {"unit_ids": ["d"]})
    assert seen == [("a", 1500), ("b", 1500), ("c", 0), ("d", 0)]


@pytest.mark.parametrize("bad", ["abc", 0.5e9, -3, 21, 10**9])
async def test_k3_ideas_generate_rejects_out_of_range(app, bad):
    app.modules.set("ideas", True)
    r = _rpc(app)
    with pytest.raises(RpcError) as e:
        await r.call("ideas.generate", {"max_ideas": bad})
    assert e.value.code == "bad_request"


async def test_k3_ideas_generate_in_range_still_starts(app, monkeypatch):
    got = []

    async def fake(max_ideas=None, trigger="", force=False):
        got.append(max_ideas)
        return {}

    monkeypatch.setattr(app.ideas, "generate", fake)
    app.modules.set("ideas", True)
    r = _rpc(app)
    assert (await r.call("ideas.generate", {"max_ideas": 5})) == {"job": "started"}
    assert (await r.call("ideas.generate", {})) == {"job": "started"}
    for _ in range(20):
        await asyncio.sleep(0.01)
        if len(got) == 2:
            break
    assert sorted(got, key=lambda x: (x is None, x)) == [5, None]


# ---- K4 清空对话取分界点不读全部消息 ----
def _msg(app, sid, role, text, at):
    mid = new_id("msg")
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,meta,created_at) VALUES(?,?,?,?,?,?)",
                  (mid, sid, role, text, "{}", at))
    return mid


async def test_k4_clear_does_not_pull_every_message_into_python(app, monkeypatch):
    t0 = now() - 1000
    for i in range(300):
        _msg(app, "main", "user" if i % 2 else "assistant", f"话 {i}", t0 + i)
    biggest = []
    real_all = app.db.all

    def spy(sql, params=()):
        rows = real_all(sql, params)
        biggest.append(len(rows))
        return rows

    monkeypatch.setattr(app.db, "all", spy)
    res = await _rpc(app).call("chat.clear", {})
    assert res["cleared_at"] / 1000 >= t0 + 299
    assert max(biggest, default=0) < 100  # 修前：为取最后时间把这 300 行整个读进来


async def test_k4_clear_point_skips_queued_messages(app, monkeypatch):
    t0 = now() - 1000
    _msg(app, "main", "assistant", "旧", t0)
    queued = _msg(app, "main", "user", "排队中的话", now() + 500)
    r = _rpc(app)
    monkeypatch.setattr(app.agent.queue, "waiting_ids", lambda sid: {queued})
    res = await r.call("chat.clear", {})
    assert res["cleared_at"] / 1000 < now() + 100  # 排队中的那条（时间更晚）不当成分界点


# ---- K5 抢救坏库分批读、读断了接着探 ----
def _salvage_src(tmp_path, n=10, pk=False):
    import sqlite3

    c = sqlite3.connect(tmp_path / "bad.db")
    c.execute("CREATE TABLE t(k INTEGER PRIMARY KEY, v TEXT)" if pk else "CREATE TABLE t(k INTEGER, v TEXT)")
    c.executemany("INSERT INTO t VALUES(?,?)", [(i, f"行{i}") for i in range(1, n + 1)])
    c.commit()
    return c


def test_k5_read_is_batched_not_fetchall(tmp_path, monkeypatch):
    from pam.store import db_salvage

    monkeypatch.setattr(db_salvage, "SALVAGE_BATCH", 3)
    src = _salvage_src(tmp_path)
    batches = [rows for rows, miss in db_salvage._read(src, "t", ["k", "v"])]
    assert [len(b) for b in batches] == [3, 3, 3, 1]  # 修前一次 fetchall 整张表
    assert [r[0] for b in batches for r in b] == list(range(1, 11))


def test_k5_midway_corruption_resumes_without_duplicating(tmp_path, monkeypatch):
    import sqlite3

    from pam.store import db_salvage

    monkeypatch.setattr(db_salvage, "SALVAGE_BATCH", 3)
    real = _salvage_src(tmp_path)

    class Cur:
        def __init__(self, cur):
            self.cur, self.served = cur, 0

        def fetchmany(self, n):
            if self.served >= 3:
                raise sqlite3.DatabaseError("database disk image is malformed")
            rows = self.cur.fetchmany(min(n, 3 - self.served))
            self.served += len(rows)
            return rows

    class Src:
        def execute(self, sql, params=()):
            cur = real.execute(sql, params)
            return Cur(cur) if sql.startswith("SELECT rowid,") and "ORDER BY" in sql else cur

    got = [r for rows, miss in db_salvage._read(Src(), "t", ["k", "v"]) for r in (rows or [])]
    assert [r[0] for r in got] == list(range(1, 11))  # 前 3 行读过就不再读，剩下的按 rowid 探，一行不重不漏（表没有主键，重复就是真重复）


def test_k5_salvage_end_to_end_many_batches(tmp_path, monkeypatch):
    from pam.store import db_salvage

    monkeypatch.setattr(db_salvage, "SALVAGE_BATCH", 2)
    fresh = db_salvage.DB(tmp_path / "fresh.db")
    src = tmp_path / "bad.db"
    import sqlite3

    c = sqlite3.connect(src)
    cols = fresh.table_columns("messages")
    c.execute(f"CREATE TABLE messages({', '.join(cols)})")
    for i in range(7):
        c.execute(f"INSERT INTO messages({', '.join(cols)}) VALUES({', '.join('?' for _ in cols)})",
                  [f"m{i}" if k == "message_id" else ("main" if k == "session_id" else (i if k == "created_at" else ("user" if k == "role" else ("x" if k == "content" else "")))) for k in cols])
    c.commit()
    c.close()
    res = db_salvage.salvage(src, fresh)
    assert res["copied"] == 7 and res["lost"] == 0 and not res["unreadable"]
    assert fresh.one("SELECT count(*) AS n FROM messages WHERE message_id LIKE 'm%'")["n"] == 7
    fresh.close()


# ---- K6 覆盖项 / exclude 文件原子写 ----
def test_k6_runs_override_written_atomically(tmp_path, monkeypatch):
    from pam.base import design, oscompat
    from pam.model import concurrency

    monkeypatch.setattr(design, "design_dir", lambda: tmp_path)
    calls = []
    real = oscompat.write_atomic
    monkeypatch.setattr(oscompat, "write_atomic", lambda p, data, *a, **k: calls.append(str(p)) or real(p, data, *a, **k))
    concurrency.set_override({"runs.background": 3})
    assert calls and calls[0].endswith("runs.toml")
    assert "background" in (tmp_path / concurrency.OVERRIDE_REL).read_text(encoding="utf-8")
    concurrency.set_override({"runs.background": None})  # 删键也走同一条写法，文件仍在、没有残留临时文件
    assert len(calls) == 2 and not list((tmp_path / concurrency.OVERRIDE_REL).parent.glob("*.tmp"))


def test_k6_workspace_exclude_written_atomically(tmp_path, monkeypatch):
    from pam.base import oscompat
    from pam.store import workspace

    calls = []
    real = oscompat.write_atomic
    monkeypatch.setattr(oscompat, "write_atomic", lambda p, data, *a, **k: calls.append(str(p)) or real(p, data, *a, **k))
    # git_dir 由版本库机器算（VersionedRoot：缺省 <工作区>.git），Workspace 上是只读属性（T-105 之后不再能自己塞）；
    # _exclude 也搬到了版本库机器上（写入 info/exclude 的地方只有那一处），这里照它的默认位置建库、按实例调
    w = workspace.Workspace(tmp_path / "ws")
    gd = w.git_dir
    gd.mkdir(parents=True)
    w._vroot._exclude(["a/", "b.mp4"])
    w._vroot._exclude(["a/", "c"])  # 已有的不重复
    txt = (gd / "info" / "exclude").read_text(encoding="utf-8")
    assert txt.splitlines() == ["a/", "b.mp4", "c"] and len(calls) == 2


# ---- K7 自更新：给用户看的原因不带内部文件名；kv 被手改成非数字不抛 ----
def test_k7_off_reason_has_no_internal_file_name(app, monkeypatch):
    from pam.datalife import selfupdate

    monkeypatch.setattr(selfupdate, "pol", lambda k, d=None: False if k == "enabled" else d)
    why = selfupdate.why_off(app)
    assert why and "toml" not in why and "policies" not in why


def test_k7_status_survives_garbage_running_marker(app, monkeypatch):
    from pam.datalife import selfupdate

    monkeypatch.setattr(selfupdate, "why_off", lambda a: "")
    app.db.kv_set(selfupdate.KV_RUNNING, "1700000000:不是数字")
    st = selfupdate.status(app)  # 修前 int("不是数字") 抛 ValueError
    assert st["state"] in ("latest", "updating", "failed", "available")


def test_k7_status_with_good_marker_unchanged(app, monkeypatch):
    from pam.datalife import selfupdate

    monkeypatch.setattr(selfupdate, "why_off", lambda a: "")
    _, build = selfupdate.current()
    app.db.kv_set(selfupdate.KV_RUNNING, f"1700000000:{build}")  # 已经是目标版本：占位清掉
    selfupdate.status(app)
    assert not app.db.kv_get(selfupdate.KV_RUNNING)


# ---- K8 续写被取消也记账 ----
@pytest.fixture
def llm_cfg(tmp_path):
    from pam.conf.config import Provider, load_config

    c = load_config(tmp_path)
    tok = tmp_path / "tok"
    tok.write_text("secret")
    c.providers = [Provider("relay", "http://relay/v1", tok, ["*"])]
    c.max_retries = 0
    c.fallback = []
    c.probe_ttl_s = 0
    return c


class _Usage:
    def __init__(self):
        self.rows = []

    def record(self, sid, kind, mdl, usage, bg, pre=False, **meta):
        self.rows.append((meta.get("status"), dict(usage)))
        self.links = getattr(self, "links", []) + [meta.get("continues")]
        return len(self.rows)

    def bg_filter(self, m):
        return m, None, None


async def test_k8_cancel_during_continuation_records_its_own_row(llm_cfg, monkeypatch):
    from pam.model.llm import LLMClient, LLMResult

    u = _Usage()
    llm = LLMClient(llm_cfg, usage=u)
    first = LLMResult(text="第一行\n第二行半截而没有", finish_reason="stop", usage={"prompt_tokens": 10, "completion_tokens": 5})

    async def hang(*a, **k):
        raise asyncio.CancelledError

    monkeypatch.setattr(llm, "_once", hang)
    monkeypatch.setattr("pam.base.cutoff.looks_cut", lambda t: "mid_line")
    with pytest.raises(asyncio.CancelledError):  # 取消照常往上抛，续写这次请求按 cancelled 记一行、指回被续写的那行
        await llm._continue_cut("chat", llm_cfg.providers[0], False, "m", [{"role": "user", "content": "x"}], None, lambda t: None, None, None, None, None, None,
                                first, row=7)
    assert [s for s, _ in u.rows] == ["cancelled"] and u.links == [7]


async def test_k8_chat_cancelled_in_continuation_records_both_requests(llm_cfg, monkeypatch):
    import httpx

    from pam.model.llm import LLMClient
    from test_llm_events import ch, sse

    calls = []

    async def handler(req):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  content=sse(ch({"content": "第一行\n第二行半截而没有"}, "stop"), "[DONE]"))
        await asyncio.sleep(30)  # 续写那次请求一直没回

    monkeypatch.setattr("pam.base.cutoff.looks_cut", lambda t: "mid_line")
    u = _Usage()
    llm = LLMClient(llm_cfg, transport=httpx.MockTransport(handler), usage=u)
    task = asyncio.ensure_future(llm.chat([{"role": "user", "content": "hi"}], role="chat"))
    for _ in range(200):
        await asyncio.sleep(0.01)
        if len(calls) >= 2:
            break
    assert len(calls) == 2
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert [s for s, _ in u.rows] == ["ok", "cancelled"]  # 修前一笔都没有：整次调用连同前一段早已收完的用量一起丢了


async def test_k8_normal_continuation_still_one_ok_row(llm_cfg, monkeypatch):
    import httpx

    from pam.model.llm import LLMClient
    from test_llm_events import ch, sse

    calls = []

    def handler(req):
        calls.append(1)
        body = "第一行\n第二行半截而没有" if len(calls) == 1 else "完整了。"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({"content": body}, "stop"), "[DONE]"))

    monkeypatch.setattr("pam.base.cutoff.looks_cut", lambda t: "mid_line" if len(calls) == 1 else None)
    u = _Usage()
    out = await LLMClient(llm_cfg, transport=httpx.MockTransport(handler), usage=u).chat([{"role": "user", "content": "hi"}], role="chat")
    # 单次上游请求占一次名额：续写是第二次请求，单独记一行，continues 指回第一行
    assert len(calls) == 2 and out.text and [s for s, _ in u.rows] == ["ok", "ok"] and u.links == [None, 1]


async def test_cut_continuation_takes_its_own_gate_permit(llm_cfg, monkeypatch):
    """单次上游请求占一次名额：半截续写的那次请求自己过一次 gate.run，名额数 == 上游 _once 次数"""
    import httpx

    from pam.model.llm import LLMClient
    from test_llm_events import ch, sse

    calls = []

    def handler(req):
        calls.append(1)
        body = "第一行\n第二行半截而没有" if len(calls) == 1 else "完整了。"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(ch({"content": body}, "stop"), "[DONE]"))

    monkeypatch.setattr("pam.base.cutoff.looks_cut", lambda t: "mid_line" if len(calls) == 1 else None)
    llm = LLMClient(llm_cfg, transport=httpx.MockTransport(handler), usage=_Usage())
    runs, onces, held = [], [], {"n": 0, "max": 0}
    real_run, real_once = llm.gate.run, llm._once

    async def counting_run(prov, call, **kw):
        runs.append(1)

        async def inside():
            held["n"] += 1
            held["max"] = max(held["max"], held["n"])
            try:
                return await call()
            finally:
                held["n"] -= 1
        return await real_run(prov, inside, **kw)

    async def counting_once(*a, **k):
        onces.append(held["n"])  # 发出上游请求时手里正好拿着一个名额
        return await real_once(*a, **k)

    monkeypatch.setattr(llm.gate, "run", counting_run)
    monkeypatch.setattr(llm, "_once", counting_once)
    out = await llm.chat([{"role": "user", "content": "hi"}], role="chat")
    assert "完整了" in out.text and len(calls) == 2
    assert len(runs) == len(onces) == 2 and onces == [1, 1] and held["max"] == 1



async def test_share_busy_retry_takes_a_permit_per_request(llm_cfg, monkeypatch):
    """单次上游请求占一次名额：共享并发满（中继 429 busy）排队重发时，每次重发都重新过 gate.run，按 Retry-After 等的时候手里不攥着名额"""
    from pam.model.llm import LLMClient, LLMError, LLMResult

    llm_cfg.providers[0].sign = lambda method, url, body: {}
    llm = LLMClient(llm_cfg, usage=_Usage())
    runs, onces, sleeps, held = [], [], [], {"n": 0}
    real_run, real_sleep = llm.gate.run, asyncio.sleep

    async def counting_run(prov, call, **kw):
        runs.append(1)

        async def inside():
            held["n"] += 1
            try:
                return await call()
            finally:
                held["n"] -= 1
        return await real_run(prov, inside, **kw)

    async def busy_then_ok(*a, headers_extra=None, **k):
        onces.append((held["n"], (headers_extra or {}).get("X-Familiar-Queue")))
        if len(onces) <= 2:
            raise LLMError('{"error": {"code": "busy", "type": "familiar_share", "ahead": 1}}', 429)
        return LLMResult(text="轮到了", finish_reason="stop")

    async def watching_sleep(delay, *a, **k):
        sleeps.append(held["n"])
        return await real_sleep(0)

    monkeypatch.setattr(llm.gate, "run", counting_run)
    monkeypatch.setattr(llm, "_once", busy_then_ok)
    monkeypatch.setattr("pam.model.llm.asyncio.sleep", watching_sleep)
    out = await llm.chat([{"role": "user", "content": "hi"}], role="chat")
    assert out.text == "轮到了"
    assert len(runs) == len(onces) == 3 and [n for n, _ in onces] == [1, 1, 1]
    assert onces[0][1] and len({t for _, t in onces}) == 1  # 同一张排队票
    assert sleeps and set(sleeps) == {0}  # 排队等待都在门外

# ---- K9 事件循环换了，旧连接池要关 ----
async def test_k9_client_on_new_loop_closes_old_pool(llm_cfg):
    import threading

    from pam.model.llm import LLMClient

    llm = LLMClient(llm_cfg)
    loop_a = asyncio.new_event_loop()
    t = threading.Thread(target=loop_a.run_forever, daemon=True)
    t.start()
    try:
        prov = llm_cfg.providers[0]

        async def make():
            return llm.http(prov)

        old = await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(make(), loop_a))
        assert not old.is_closed
        new = llm.http(prov)  # 在测试自己的循环里再要一个
        assert new is not old
        for _ in range(100):
            if old.is_closed:
                break
            await asyncio.sleep(0.01)
        assert old.is_closed  # 修前旧池被直接覆盖、没人关
        assert llm.http(prov) is new  # 同一个循环里仍然复用
    finally:
        loop_a.call_soon_threadsafe(loop_a.stop)
        t.join(2)
        loop_a.close()


async def test_k9_old_loop_already_closed_is_not_an_error(llm_cfg):
    import threading

    from pam.model.llm import LLMClient

    llm = LLMClient(llm_cfg)
    box = {}

    def run():  # 另一个线程里建循环、建连接池、关循环
        lp = asyncio.new_event_loop()

        async def make():
            box["old"] = llm.http(llm_cfg.providers[0])

        lp.run_until_complete(make())
        lp.close()

    t = threading.Thread(target=run)
    t.start()
    t.join()
    assert llm.http(llm_cfg.providers[0]) is not box["old"]  # 旧循环已关：不尝试在它上面关，也不抛


# ---- K11 tabs select/close 不带 tab ----
def _rt(tabs, active):
    from pam.browser.runtime import BrowserRuntime

    class P:
        def __init__(self):
            self.closed = False
            self.fronted = False
            self.url = "https://x"

        def is_closed(self):
            return self.closed

        async def close(self):
            self.closed = True

        async def bring_to_front(self):
            self.fronted = True

    class R(BrowserRuntime):
        def __init__(self):
            self.tabs = {t: P() for t in tabs}
            self.active = active
            self._tab_titles = {t: "t" for t in tabs}

        async def tab_list(self):
            return list(self.tabs)

        async def view(self, tid):
            return {"tab": tid}

        async def _new_tab(self, url=None):
            self.tabs["new"] = P()
            return "new"

    return R()


async def test_k11_close_without_tab_closes_active_tab():
    rt = _rt(["t1", "t2"], "t2")
    res = await rt.tabs_op({"kind": "close"})  # 修前 KeyError，而页面已经关掉、tabs 表还留着它
    assert res["closed"] == "t2" and list(rt.tabs) == ["t1"] and rt.active == "t1" and "t2" not in rt._tab_titles


async def test_k11_select_without_tab_keeps_active_and_fronts_it():
    rt = _rt(["t1", "t2"], "t2")
    res = await rt.tabs_op({"kind": "select"})
    assert rt.active == "t2" and rt.tabs["t2"].fronted and res["view"] == {"tab": "t2"}


async def test_k11_explicit_tab_still_works_and_unknown_still_refused():
    from pam.browser.runtime import ActionRefused

    rt = _rt(["t1", "t2"], "t2")
    assert (await rt.tabs_op({"kind": "close", "tab": "t1"}))["closed"] == "t1" and rt.active == "t2"
    with pytest.raises(ActionRefused):
        await rt.tabs_op({"kind": "select", "tab": "nope"})


# ---- K12 归档时收卡失败留日志 ----
def _pending_card(app, sid, aid):
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,session_id,status,reason,created_at,card) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (aid, "x.tool", "{}", "{}", "chat", sid, "pending", "r", now(), "{}"))


async def test_k12_archive_logs_card_that_could_not_be_voided(app, caplog, monkeypatch):
    from pam.chat.sessions import archive_and_stop

    app.session_store.main_session_id()
    sid = app.session_store.new_session("side", title="归档")
    real_stop = app.agent.stop_and_wait

    async def stop_and_wait(tree, why=""):  # 停回合的过程中，正在跑的那一轮又出了两张卡：set_archived 那次作废已经过去了，只有最后这个收尾循环能收它们
        _pending_card(app, sid, "apr_bad")
        _pending_card(app, sid, "apr_ok")
        return await real_stop(tree, why=why)

    monkeypatch.setattr(app.agent, "stop_and_wait", stop_and_wait)
    real = app.sentinel.decide

    def decide(aid, how, *a, **k):
        if aid == "apr_bad":
            raise RuntimeError("boom")
        return real(aid, how, *a, **k)

    monkeypatch.setattr(app.sentinel, "decide", decide)
    with caplog.at_level("WARNING", logger="pam.sessions"):
        await archive_and_stop(app, sid)  # 收一张失败不挡归档、不挡另一张
    assert any("apr_bad" in r.getMessage() for r in caplog.records)  # 修前一声不吭
    st = {r["approval_id"]: r["status"] for r in app.db.all("SELECT approval_id, status FROM approvals")}
    assert st["apr_bad"] == "pending" and st["apr_ok"] != "pending"


async def test_k12_archive_without_failures_logs_nothing(app, caplog):
    from pam.chat.sessions import archive_and_stop

    app.session_store.main_session_id()
    sid = app.session_store.new_session("side", title="归档2")
    _pending_card(app, sid, "apr_fine")  # 归档前就在等：set_archived 作废
    with caplog.at_level("WARNING", logger="pam.sessions"):
        await archive_and_stop(app, sid)
    assert not [r for r in caplog.records if "没能收掉" in r.getMessage()]


# ---- K13 主动工单的回合登记进 jobs.bg ----
async def test_k13_worker_turn_is_registered_in_bg(app, monkeypatch):
    from pam.jobs import bg

    gate = asyncio.Event()
    seen = []

    async def run_turn(*a, **kw):
        seen.append([t for t in bg.pending("proactive_work.turn")])
        await gate.wait()
        return {"status": "ok", "text": "好"}

    monkeypatch.setattr(app.agent, "run_turn", run_turn)
    work = asyncio.ensure_future(app.proactive_work._worker_turn("s9", "t", limit=0))
    await asyncio.sleep(0.05)
    assert len(bg.pending("proactive_work.turn")) == 1  # 修前是没登记的裸任务：关停、运行中心都看不见
    gate.set()
    assert (await work) == {"status": "ok", "text": "好"}
    await asyncio.sleep(0.02)
    assert bg.pending("proactive_work.turn") == []  # 结束自动出账


async def test_k13_worker_turn_still_times_out(app, monkeypatch):
    async def run_turn(*a, **kw):
        await asyncio.sleep(5)

    monkeypatch.setattr(app.agent, "run_turn", run_turn)
    out = await app.proactive_work._worker_turn("s10", "t", limit=0.3)
    assert out["status"] == "timeout"


# ---- K14 「模型没响应」看类型不看文字；回复信号过滤隐藏消息看 JSON 字段不匹配字符串 ----
def test_k14_model_unresponsive_by_type_and_kind():
    import httpx

    from pam.initiative.proactive_work import model_unresponsive
    from pam.jobs.pipeline import StepError
    from pam.model.llm import LLMError

    assert model_unresponsive(LLMError("随便什么文字"))
    assert model_unresponsive(TimeoutError()) and model_unresponsive(httpx.ReadTimeout("x"))
    assert model_unresponsive(StepError("没做出文件（error：…）", kind="connect"))
    assert model_unresponsive(StepError("没做出文件（timeout：超过 3600 秒没做完）", kind="timeout"))


def test_k14_text_alone_no_longer_counts():
    from pam.initiative.proactive_work import model_unresponsive
    from pam.jobs.pipeline import StepError

    # 修前：报错文字里有 provider / timeout / 超时 就算「模型没响应」，文案一变就漏、别的毛病碰巧带这些词就误报
    assert not model_unresponsive(StepError("生成的 pdf 文件打不开"))
    assert not model_unresponsive(StepError("provider 字段缺失 timeout 超时 LLMError"))
    assert not model_unresponsive(ValueError("所有模型"))
    assert StepError("x").kind is None and StepError("x", kind="timeout").kind == "timeout"


async def test_k14_missed_only_when_told_model_down(app):
    assert app.proactive_exits.missed("no_such_work", False) is None
    assert app.proactive_exits.missed("no_such_work", True) is None  # 没有这张单：不出卡也不抛


def test_k14_signal_ignores_hidden_user_message_in_any_json_spacing(app):
    from pam.initiative import proactive_ledger as ledger

    sid = app.session_store.main_session_id()
    t0 = now() - 3600
    mid = _msg(app, sid, "assistant", "主动消息", t0)
    for i, meta in enumerate(['{"hidden":true}', '{"hidden": true}']):  # 紧凑写法 / 带空格写法都是隐藏的系统行
        with app.db.write() as c:
            c.execute("INSERT INTO messages(message_id,session_id,role,content,meta,created_at) VALUES(?,?,?,?,?,?)",
                      (new_id("msg"), sid, "user", "（系统行）", meta, t0 + 60 + i))
    row = {"message_id": mid, "created_at": t0, "feedback": None}
    assert ledger.signal(app, row) != "pos"  # 修前紧凑写法的隐藏行被当成用户回复


def test_k14_signal_counts_real_reply(app):
    from pam.initiative import proactive_ledger as ledger

    sid = app.session_store.main_session_id()
    t0 = now() - 3600
    mid = _msg(app, sid, "assistant", "主动消息", t0)
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,meta,created_at) VALUES(?,?,?,?,?,?)",
                  (new_id("msg"), sid, "user", "好的谢谢", '{"origin":"chat"}', t0 + 60))
    assert ledger.signal(app, {"message_id": mid, "created_at": t0, "feedback": None}) == "pos"


# ---- K15 last_step：send 严格布尔、text 截断、连续失败落库有上限 ----
from test_handoff_asks import in_project, main_msgs  # noqa: E402
from test_proactive_exits import daytime  # noqa: E402,F401  白天：卡直接进主聊天


@pytest.mark.parametrize("send", ["false", "False", "no", "否", 0, None, [], "0"])
async def test_k15_send_that_is_not_a_real_yes_does_not_post(app, fake_llm, daytime, send):
    from pam.mem import last_step as L

    nid, gids = in_project(app, "记账应用", "/p/ledger", 2)
    fake_llm.push(json.dumps({"send": send, "text": "这条不该发出去"}, ensure_ascii=False))
    assert await L.project_say(app, nid) is None  # 修前字符串 "false" 是真值，照发
    assert not main_msgs(app)


@pytest.mark.parametrize("send", [True, "true", "是"])
async def test_k15_real_yes_still_posts(app, fake_llm, daytime, send):
    from pam.mem import last_step as L

    nid, gids = in_project(app, "记账应用", "/p/ledger", 2)
    fake_llm.push(json.dumps({"send": send, "text": "导出能用了，还差两件等你定。"}, ensure_ascii=False))
    assert await L.project_say(app, nid)
    assert len(main_msgs(app)) == 1


async def test_k15_overlong_text_is_clipped(app, fake_llm, daytime):
    from pam.mem import last_step as L

    nid, gids = in_project(app, "记账应用", "/p/ledger", 2)
    fake_llm.push(json.dumps({"send": True, "text": "字" * 6000}, ensure_ascii=False))
    await L.project_say(app, nid)
    (m,) = main_msgs(app)
    assert len(m["content"]) <= L.TEXT_MAX  # 修前提示词里写「一条」，代码不管长度


async def test_k15_failures_are_persisted_and_give_up_at_cap(app, daytime, monkeypatch):
    from pam.mem import last_step as L

    nid, gids = in_project(app, "记账应用", "/p/ledger", 2)
    assert all(L._held(app.loops._row(g)) for g in gids)
    for i in range(4):
        L._count_fail(app, nid)
        L._retry.clear()  # 模拟重启：内存里的退避清空，计数在库里
        assert L._fails(app, nid) == i + 1 and all(L._held(app.loops._row(g)) for g in gids)  # 还没到上限：攒着的不动
    L._count_fail(app, nid)  # 第 5 次：放弃这一批
    assert not any(L._held(app.loops._row(g)) for g in gids) and L._fails(app, nid) == 0
    assert all(app.loops._row(g)["status"] == "active" for g in gids)  # 目标本身不动，目标页照常能点


async def test_k15_success_resets_failure_count(app, fake_llm, daytime):
    from pam.mem import last_step as L

    nid, gids = in_project(app, "记账应用", "/p/ledger", 2)
    L._count_fail(app, nid)
    L._count_fail(app, nid)
    assert L._fails(app, nid) == 2
    L._fails(app, nid, reset=True)
    assert L._fails(app, nid) == 0 and all(L._held(app.loops._row(g)) for g in gids)


async def test_k15_start_counts_a_failed_say(app, daytime, monkeypatch):
    from pam.mem import last_step as L

    nid, gids = in_project(app, "记账应用", "/p/ledger", 2)

    async def boom(*a, **k):
        raise RuntimeError("模型没答")

    monkeypatch.setattr(app.llm, "chat_json", boom)
    assert L._start(app, nid)
    for _ in range(50):
        await asyncio.sleep(0.02)
        if L._fails(app, nid):
            break
    assert L._fails(app, nid) == 1


# ---- K16 goal.list / goal.search 不把接来的目标当「用户自己的目标」 ----
def _pulled_goal(app, title):
    from test_last_step import handoff_goal

    return handoff_goal(app, title=title)


async def test_k16_goal_list_leaves_out_pulled_goals(app):
    from pam.tools.goal import goal_list

    mine = app.goals.create("我自己的目标：学法语")["goal_id"]
    pulled = [_pulled_goal(app, f"接来的第 {i} 件事") for i in range(5)]
    got = [g["goal_id"] for g in (await goal_list(app, None, {"source": "user_goal"}))["goals"]]
    assert got == [mine] and not set(pulled) & set(got)  # 修前接来的一起列出来


async def test_k16_goal_list_other_sources_unchanged(app):
    from pam.tools.goal import goal_list

    mine = app.goals.create("我自己的目标")["goal_id"]
    pulled = _pulled_goal(app, "接来的事")
    both = {g["goal_id"] for g in (await goal_list(app, None, {}))["goals"]}  # 不限 source：用户这边的全部，仍含接来的（目标页也有）
    assert {mine, pulled} <= both


async def test_k16_goal_search_leaves_out_pulled_goals_before_limit(app):
    from pam.tools.goal import _searcher

    mine = app.goals.create("记账小应用")["goal_id"]
    for i in range(12):
        _pulled_goal(app, f"记账 导出 第{i}件")  # 命中词更多、又多，不能把用户的挤出 limit
    out = await _searcher("user_goal")(app, None, {"query": "记账", "limit": 3})
    assert [g["goal_id"] for g in out["goals"]] == [mine]


def test_k16_search_own_flag_default_off(app):
    mine = app.goals.create("记账小应用")["goal_id"]
    pulled = _pulled_goal(app, "记账 导出")
    ids = {g["goal_id"] for g in app.goals.search("记账", source="user_goal")}
    assert {mine, pulled} <= ids  # 别处（追踪、旧调用）不传 own 行为不变


# ---- K17 历史整理给模型看的「现有目标」不含接来的 ----
def test_k17_history_listing_is_only_user_goals(app):
    from pam.mem import history_loop

    mine = [app.goals.create(f"我的目标 {i}")["goal_id"] for i in range(3)]
    for i in range(60):
        _pulled_goal(app, f"接来的第 {i} 件事")
    text, known = history_loop._goals_listing(app)
    assert set(known) == set(mine)  # 修前 40 个名额被接来的占满，用户目标进不去
    assert all(f"我的目标 {i}" in text for i in range(3)) and "接来的" not in text


# ---- K18 目标一圈的 token 按 run_id 算（系统预设目标的工作段只有 run_id、没有会话）----
def _run_row(app, gid, run_id):
    with app.db.write() as c:
        c.execute("INSERT INTO goal_loop_runs(run_id, goal_id, trigger, status, started_at) VALUES(?,?,?,?,?)", (run_id, gid, "manual", "running", now()))


def _usage_row(app, run_id, p, c_, session_id=None):
    with app.db.write() as c:
        c.execute("INSERT INTO usage(session_id,role,model,prompt_tokens,completion_tokens,ts,source,status,run_id) VALUES(?,?,?,?,?,?,?,?,?)",
                  (session_id, "tasks", "m", p, c_, now(), "platform", "ok", run_id))


def test_k18_run_tokens_counted_by_run_id_without_session(app):
    from pam.tasking.loops import Round

    gid = app.goals.create("系统预设")["goal_id"]
    _run_row(app, gid, "lrun_k18")
    _usage_row(app, "lrun_k18", 1000, 200)
    _usage_row(app, "lrun_k18", 300, 50)
    _usage_row(app, "lrun_other", 9999, 9999)  # 别的一圈不算
    app.loops._decide(gid, Round(app.loops, gid, "lrun_k18", "manual"), "succeeded", "", None)
    assert app.db.one("SELECT tokens FROM goal_loop_runs WHERE run_id='lrun_k18'")["tokens"] == 1550  # 修前恒为 0


def test_k18_row_matching_both_run_and_session_counted_once(app):
    from pam.tasking.loops import Round

    gid = app.goals.create("有会话的一圈")["goal_id"]
    _run_row(app, gid, "lrun_k18b")
    _usage_row(app, "lrun_k18b", 100, 20, session_id="sess_x")  # 同时命中 run_id 和 session_id
    _usage_row(app, None, 40, 5, session_id="sess_x")  # 只命中会话
    rnd = Round(app.loops, gid, "lrun_k18b", "manual")
    rnd.session_id = "sess_x"
    app.loops._decide(gid, rnd, "succeeded", "", None)
    assert app.db.one("SELECT tokens FROM goal_loop_runs WHERE run_id='lrun_k18b'")["tokens"] == 165
