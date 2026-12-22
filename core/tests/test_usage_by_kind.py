"""M38：用量按类别查询、llm.kinds.list 的近 7 天用量、首字 / 总用时、记用量只剩 ledger.insert 一个入口。"""
from __future__ import annotations

import ast
import time
from pathlib import Path
from types import SimpleNamespace

from pam.store import ledger
from pam.model import llm
from pam.model import model_gate as mg
from pam.entry.rpc import Rpc
from test_model_rate_limit import FakeLimiter
from test_usage_accounting import MSGS, rows, up, wire  # noqa: F401

SRC = Path(__file__).resolve().parents[1] / "src" / "pam"
DAY = 86400


def _seed(app):
    now = time.time()
    rec = app.ledger.record
    rec(role="chat", model="m", prompt=10, completion=5, kind="chat.main", at=now, dur_ms=1000, ttft_ms=200)
    rec(role="chat", model="m", prompt=20, completion=5, kind="chat.main", at=now, dur_ms=3000, ttft_ms=400)
    rec(role="chat", model="m", prompt=7, completion=0, kind="chat.main", status="failed", at=now)
    rec(role="chat", model="m", prompt=4, completion=1, kind="chat.main", status="cancelled", at=now)
    rec(role="subagent", model="m", prompt=3, completion=3, kind="phone.operator", at=now)
    rec(role="chat", model="m", prompt=1, completion=1, at=now)  # 老行：没有 kind
    rec(role="chat", model="m", prompt=9, completion=9, kind="chat.main", at=now - 8 * DAY)  # 8 天前


def test_stats_by_kind_matches_inserted_rows_and_groups_unmarked(app):
    _seed(app)
    out = app.ledger.stats(by="kind", since=time.time() - 30 * DAY)
    by = {r["key"]: r for r in out["rows"]}
    main = by["chat.main"]
    assert (main["calls"], main["prompt"], main["completion"]) == (5, 50, 20)
    assert main["failed_calls"] == 1 and main["interrupted_calls"] == 2  # failed + cancelled
    assert (main["avg_dur_ms"], main["max_dur_ms"], main["avg_ttft_ms"]) == (2000, 3000, 300)  # 只统计非空
    assert by["phone.operator"]["calls"] == 1 and by["phone.operator"]["avg_dur_ms"] is None
    assert by[""]["calls"] == 1  # 老行归「未标记」（键为空串，文案不在 Core 里拼）


async def test_llm_kinds_list_has_usage_7d_and_survives_app_rebuild(app):
    _seed(app)
    r = Rpc(app, background=lambda c: None)
    out = await r.call("llm.kinds.list", {}, None)
    row = {x["kind"]: x for x in out["kinds"]}
    assert row["chat.main"]["usage_7d"] == {"calls": 4, "failed": 1, "cut": 2}  # 8 天前那行不计
    assert row["phone.operator"]["usage_7d"] == {"calls": 1, "failed": 0, "cut": 0}
    assert row["option.supply"]["usage_7d"] == {"calls": 0, "failed": 0, "cut": 0}
    assert all("hits" not in x and "last_hit_ms" not in x for x in out["kinds"])
    # 数来自 usage 表，不来自进程内存：换一个 Rpc / 再取一次不变
    again = await Rpc(app, background=lambda c: None).call("llm.kinds.list", {}, None)
    assert {x["kind"]: x["usage_7d"] for x in again["kinds"]} == {x["kind"]: x["usage_7d"] for x in out["kinds"]}


async def test_chat_rows_carry_kind_from_scope_and_timing(app, up, monkeypatch):  # noqa: F811
    c = wire(app, up, monkeypatch)
    with ledger.scope(kind="chat.main", session_id="main"):
        await c.chat(MSGS)
    [r] = rows(app)
    assert r["kind"] == "chat.main" and r["session_id"] == "main"
    assert r["dur_ms"] is not None and r["ttft_ms"] is not None and r["dur_ms"] >= r["ttft_ms"] >= 0
    await c.aclose()


def test_timing_uses_the_gate_clock_and_leaves_ttft_empty_without_first_token():
    t = [100.0]
    e = SimpleNamespace(clk=lambda: t[0], first_at=None)
    att = {"t0": 100.0, "e": e}
    t[0] = 102.5
    assert llm._timing(att) == {"ttft_ms": None, "dur_ms": 2500}  # 没收到首字（失败 / 被撤下）：ttft 留空
    e.first_at = 100.4
    t[0] = 103.0
    assert llm._timing(att) == {"ttft_ms": 400, "dur_ms": 3000}
    assert llm._timing({"t0": None, "e": None}) == {}  # 没进过门的尝试：两列都不填


def test_account_passes_timing_to_the_ledger(app):
    c = llm.LLMClient(app.cfg)
    c.usage = app.bg_paid  # X30：用量端口（UsageSink）
    prov = SimpleNamespace(name="platform", sign=False, user=False)
    c._account(prov, "m", "chat", False, status="failed", out="半截", ttft_ms=None, dur_ms=1234)
    [r] = rows(app)
    assert r["status"] == "failed" and r["ttft_ms"] is None and r["dur_ms"] == 1234


def _calls(root: Path):
    for p in root.rglob("*.py"):
        try:
            tree = ast.parse(p.read_text())
        except SyntaxError:
            continue
        yield p, tree


def test_usage_entry_points_do_not_call_retired_accounting_apis():
    # 只检查模型调用、用量写入和共享转发入口；不扫描无关业务和测试。
    for rel in ("model/llm.py", "store/ledger.py", "compute_share/store.py"):
        tree = ast.parse((SRC / rel).read_text())
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
        assert calls, rel
        for n in calls:
            name = n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
            assert name not in ("record_usage", "from_call_site", "Booked"), f"{rel}:{n.lineno}"


def test_insert_into_usage_only_in_the_ledger_and_the_session_mirror():
    allowed = {"store/ledger.py", "chat/sessions.py"}  # hybrid/sessions.py 的镜像写入是唯一例外
    matched = set()
    for p, tree in _calls(SRC):
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and "INSERT INTO USAGE(" in n.value.upper().replace("INSERT INTO USAGE (", "INSERT INTO USAGE("):
                matched.add(p.relative_to(SRC).as_posix())
                assert p.relative_to(SRC).as_posix() in allowed, f"{p}:{n.lineno}"
    assert "store/ledger.py" in matched, "没有命中 ledger 的真实写入入口，不能空过"


async def test_oversized_request_is_charged_at_tpm_not_rejected(app, up, monkeypatch):  # noqa: F811
    """配了 tpm 的来源：llm.chat 把估的输入字数作为 cost 交给模型门；超过 tpm 的请求按 tpm 扣、照常发出，不报错。限流器是假的，时间手动拨。"""
    FakeLimiter.made = []
    monkeypatch.setattr(mg, "AsyncLimiter", FakeLimiter)
    c = wire(app, up, monkeypatch)
    orig = c.cfg.providers_for

    def with_tpm(model):
        ps = orig(model)
        for p in ps:
            p.tpm = 100
        return ps

    monkeypatch.setattr(c.cfg, "providers_for", with_tpm)
    big = [{"role": "user", "content": "你好" * 2000}]
    from pam.model.tokens import estimate_prompt

    assert estimate_prompt(big) > 100
    res = await c.chat(big, role="subagent")
    assert res.text and [r["status"] for r in rows(app)] == ["ok"]
    [lim] = FakeLimiter.made
    assert lim.max_rate == 100 and lim.level == 100  # 按 tpm 封顶扣，不是扣估出来的整数
    lim.tick()  # 窗口翻页：下一次又够
    await c.chat(MSGS, role="subagent")
    assert 0 < lim.level < 100
    await c.aclose()


async def test_three_entries_write_non_empty_kind_on_usage_rows(app, fake_llm):
    """假模型自己 ledger.record，类别取记账上下文：kind_call.chat、管线 wf.model、回合 run_turn 三类入口的行 kind 都非空。"""
    from conftest import finish
    from pam.model import kind_call
    from pam.model.llm_kinds import kind_cfg
    from pam.jobs.pipeline import Workflow

    await kind_call.chat(app.llm, kind_cfg(app, "chat.compaction"), [{"role": "user", "content": "x"}], role="compaction")
    fake_llm.responder = lambda m, r, t: finish(x="好")
    wf = Workflow(app, "ideas", trigger="manual")
    await wf.model("plan", role="ideas_writer", schema={"type": "object", "properties": {"x": {"type": "string"}}, "required": ["x"]}, task="做一步", llm_kind="ideas.write")
    fake_llm.responder = None
    await app.agent.run_turn("你好", session_id="main")
    got = rows(app)
    assert len(got) >= 3 and all(r["kind"] for r in got), [(r["role"], r["kind"]) for r in got]
    assert {"chat.compaction", "ideas.write", "chat.main"} <= {r["kind"] for r in got}
