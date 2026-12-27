# 事件循环里不扫大表（11-20 线上卡顿：0.3–2 s 一批、12–24 s 几次，栈 97% 在 db._fetch；plan/tasks/事件循环卡顿.md §2.2、§3.2）。
# 假大表：每次碰 observations / agent_ingest_files 的查询在 _fetch 里多花 QUERY_S（线上 2 GB 库上这就是 0.3–0.6 s 的整表扫），
# 再放一批真数据让查询有东西可查。两层断言：
#   1) 确定性：这些查询没有一条在事件循环线程里执行（去掉 to_thread 就红）；
#   2) 行为：并发调这些入口时，事件循环的最大延迟不超过 LAG_MAX_S。
# 跑：cd core && uv run pytest -q tests/test_loop_stall_scans.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, Origin

import asyncio
import json
import threading
import time

import pytest
from pam.base.tool_api import ToolContext
from pam.entry.rpc import Rpc
from pam.ingest import agent_recent
from pam.ingest.agent_recent import agent_sessions
from pam.store.agent_sessions import AgentSessionsDB
from pam.store.db import DB, now
from test_agent_recent import add, msgs
from test_history_loop import add_session, answer, hist, spin  # noqa: F401  hist 是 fixture

QUERY_S = 0.1  # 每条「大表」查询的假耗时
LAG_MAX_S = 0.25  # 并发跑这些入口时事件循环最多晚醒多久。放在循环里的话每条查询就占 QUERY_S、一个入口十几条，远超这个数；留余量给机器忙（CI 机上别的任务）造成的几十毫秒抖动
BIG = ("observations", "agent_ingest_files")


class Probe:
    """事件循环探针：每 5 ms 醒一次，记最大晚醒；同时记每条「大表」查询在哪个线程跑。"""

    def __init__(self, monkeypatch):
        self.loop_tid = threading.get_ident()
        self.on_loop: list[str] = []
        self.sqls: list[str] = []
        self.lag = 0.0
        real = DB._fetch
        areal = AgentSessionsDB._fetch

        def slow(c, sql, args, one):
            if any(t in sql for t in BIG):
                self.sqls.append(sql)
                if threading.get_ident() == self.loop_tid:
                    self.on_loop.append(sql[:90])
                time.sleep(QUERY_S)
            return real(c, sql, args, one)

        def aslow(self_, sql, args, one):
            if any(t in sql for t in BIG):
                self.sqls.append(sql)
                if threading.get_ident() == self.loop_tid:
                    self.on_loop.append(sql[:90])
                time.sleep(QUERY_S)
            return areal(self_, sql, args, one)

        monkeypatch.setattr(DB, "_fetch", staticmethod(slow))
        monkeypatch.setattr(AgentSessionsDB, "_fetch", aslow)

    async def watch(self, stop: asyncio.Event) -> None:
        last = time.monotonic()
        while not stop.is_set():
            await asyncio.sleep(0.005)
            t = time.monotonic()
            self.lag = max(self.lag, t - last - 0.005)
            last = t

    async def run(self, *aws) -> list:
        stop = asyncio.Event()
        w = asyncio.create_task(self.watch(stop))
        await asyncio.sleep(0.02)
        try:
            return list(await asyncio.gather(*aws))
        finally:
            stop.set()
            await w


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


class Conn:
    node_ids = {"mac-1"}


def fill(app, n_sessions: int = 40) -> None:
    """假大表：一批会话（state 带大 pending）+ 几个来源下几百条观察。"""
    t = now()
    for i in range(n_sessions):
        add(app, "claude", f"node:mac-1:/h/.claude/projects/p{i}/s{i}.jsonl", f"s{i}", f"/p/app{i}", t - 60 - i, f"任务 {i}",
            pending=msgs(f"任务 {i}", ("say", "进展 " * 50)), done="已经做完的前半段 " * 20)
    app.ingest.register_source("android.sms", platform="android", origin_kind="message")
    app.ingest.put_observations("android.sms", [{"kind": "message", "text": f"第 {i} 条", "observed_at": t - i, "raw_ref": f"sms:{i}"} for i in range(300)], device_id="phone-1")


async def test_sources_list_and_status_run_off_the_loop(app, monkeypatch):
    from pam import ingest as ing_mod

    monkeypatch.setattr(ing_mod, "TALLY_TTL_S", 0.0)  # 不让计数缓存把整源查询藏起来：这里测的是缓存没命中时在哪个线程
    fill(app)
    r = rpc(app)
    await r.call("sources.list", {}, Conn())  # 先热一遍：第一次调用的惰性 import 不是要测的东西
    await r.call("agents.ingest.status", {}, Conn())
    pr = Probe(monkeypatch)
    out = await pr.run(r.call("sources.list", {}, Conn()), r.call("sources.list", {}, Conn()), r.call("agents.ingest.status", {}, Conn()))
    assert any(s["source"] == "android.sms" and s["observations"] == 300 and s["pending"] == 300 for s in out[0]["sources"])
    assert out[2]["agents"], out[2]
    assert pr.sqls, "假大表没被碰到：用例失效"
    assert pr.on_loop == [], f"这些查询跑在事件循环线程里：{pr.on_loop}"
    assert pr.lag < LAG_MAX_S, f"事件循环被占住 {pr.lag * 1000:.0f} ms"


async def test_source_set_and_register_render_off_the_loop(app, monkeypatch):
    fill(app)
    pr = Probe(monkeypatch)
    r = rpc(app)
    out = await pr.run(r.call("sources.set", {"source": "android.sms", "read_enabled": False}, Conn()),
                       r.call("sources.set", {"source": "android.sms", "read_enabled": True, "device_id": "phone-1"}, Conn()),
                       r.call("sources.register", {"source": "android.calendar", "platform": "android", "origin_kind": "message"}, Conn()))
    assert out[0]["source"]["read_enabled"] is False and out[2]["source"]["source"] == "android.calendar"
    assert pr.sqls and pr.on_loop == [] and pr.lag < LAG_MAX_S, (pr.on_loop, pr.lag)


async def test_agent_sessions_scan_runs_off_the_loop_and_in_batches(app, monkeypatch):
    fill(app, 60)
    pr = Probe(monkeypatch)
    ctx = ToolContext("main", turn_id="t-stall", origin=Origin.CHAT, allow=ALLOW_ALL)
    out = await pr.run(agent_sessions(app, ctx, {"queries": ["根本找不到的词"]}), agent_sessions(app, ctx, {}))
    assert out[1]["sessions"], out[1]
    assert pr.on_loop == [], f"逐个扫会话的查询跑在事件循环线程里：{pr.on_loop}"
    assert pr.lag < LAG_MAX_S, f"事件循环被占住 {pr.lag * 1000:.0f} ms"
    # 没命中时 60 个候选要一路读完：整行一批 chunk 个读，不再一个 path 一次往返
    assert not [q for q in pr.sqls if "WHERE path=?" in q]
    full_reads = [q for q in pr.sqls if "WHERE path IN" in q]
    assert 1 <= len(full_reads) <= 60 // agent_recent.DEFAULTS["chunk"] + 2, len(full_reads)


async def test_agent_sessions_stops_at_its_time_budget(app, monkeypatch):
    fill(app, 60)
    Probe(monkeypatch)
    monkeypatch.setattr(agent_recent, "pol", lambda k: {"budget_s": 0.15, "chunk": 4}.get(k, agent_recent.DEFAULTS[k]))
    t0 = time.monotonic()
    out = await agent_sessions(app, ToolContext("main", turn_id="t-budget", origin=Origin.CHAT, allow=ALLOW_ALL), {"queries": ["根本找不到的词"]})
    assert time.monotonic() - t0 < 5  # 没预算会把 60 个全读完
    assert "没扫完" in out["note"] and out["sessions"] == []


async def test_history_round_reads_transcripts_off_the_loop(hist, fake_llm, monkeypatch):  # noqa: F811
    app = hist
    t0 = now()
    for i in range(3):
        add_session(app, f"/h/.claude/projects/app/s{i}.jsonl", f"s{i}", "/p/app", t0 - 86400 - i, f"改登录页按钮{i}", "按钮改好了。")
    app.goals.create("写 README", "安装和用法")
    fake_llm.responder = answer
    pr = Probe(monkeypatch)
    app.loops.ensure_presets()
    await pr.run(spin(app, t0 + 61))
    assert [q for q in pr.sqls if "agent.transcript" in q], "没读到原文：用例失效"
    assert not [q for q in pr.on_loop if "agent.transcript" in q], pr.on_loop


# ---------- 计数缓存：数字不能陈旧 ----------
def test_tally_is_cached_and_every_ingest_change_invalidates_it(app, monkeypatch):
    ing = app.ingest
    ing.register_source("android.sms", platform="android", origin_kind="message")
    pr = Probe(monkeypatch)
    pr.loop_tid = -1  # 这个用例在主线程里同步调，只数查询条数
    monkeypatch.setattr(time, "sleep", lambda s: None)

    def counted() -> tuple[int, int, int]:
        t = ing.tally("android.sms")
        return t["observations"], t["pending"], sum(d["n"] for d in t["devices"].values())

    assert counted() == (0, 0, 0)
    n = len(pr.sqls)
    for _ in range(5):
        assert counted() == (0, 0, 0)
    assert len(pr.sqls) == n, "缓存期内重复查库"  # 轮询不再每次整源扫
    ing.put_observations("android.sms", [{"kind": "message", "text": "a", "observed_at": now(), "raw_ref": "sms:1"}], device_id="phone-1")
    assert counted() == (1, 1, 1)  # 写入走 _emit：立刻作废，不等 TTL
    assert [d["observations"] for d in ing.devices("android.sms")] == [1]
    ing.put_observations("android.sms", [{"kind": "message", "text": "b", "observed_at": now(), "raw_ref": "sms:2"}], device_id="phone-2")
    assert counted() == (2, 2, 2) and {d["device_id"] for d in ing.devices("android.sms")} == {"phone-1", "phone-2"}


def test_tally_ttl_bounds_staleness_for_writes_without_events(app, monkeypatch):
    """摘要标已读不发事件：数字最多旧 TALLY_TTL_S 秒，过了就是准的。"""
    from pam import ingest as ing_mod

    ing = app.ingest
    ing.register_source("android.sms", platform="android", origin_kind="message")
    ing.put_observations("android.sms", [{"kind": "message", "text": "a", "observed_at": now(), "raw_ref": "sms:1"}], device_id="phone-1")
    assert ing.tally("android.sms")["pending"] == 1
    with app.db.write() as c:
        c.execute("UPDATE observations SET summarized_at=? WHERE source='android.sms'", (now(),))
    assert ing.pending("android.sms") == 0  # 决定用的 pending() 永远精确
    assert ing.tally("android.sms")["pending"] == 1  # 缓存期内旧
    clock = [time.monotonic() + ing_mod.TALLY_TTL_S + 1]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    assert ing.tally("android.sms")["pending"] == 0  # 过期就准
