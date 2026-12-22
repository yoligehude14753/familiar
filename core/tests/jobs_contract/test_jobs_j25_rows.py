# LLM 任务管理器 · 步 10 契约 J25：运行中心统一行（docs/design/task-system.md，开关 jobs.ui.rows，默认关）。
#   · 每个 job 行都带用户可见的 why（中英两份，过术语守卫）；类 / 阶段 / 状态 / 调序小字 / 能做的操作都由 Core 写好；
#   · 生成卡片汇总成一行（在做几个 · 排队几个 · 等模型几个），逐条在展开里（先做 / 往后放 / 取消），不再平铺进 rows；
#   · 开着 card.workers 以后排队的工单没有闸门票、只在登记表：旧的行读不到它，统一行读得到（这是步 10 要确认的那一点）；
#   · 总暂停时排着的后台活写「已暂停」；交办的子项带着它的根（parent）；
#   · 开关关着：runs.status 一个字不多（没有 jobs_ui），旧的 runs / gate 照旧；各端（web / Android）读 jobs_ui，macOS / Windows 同 web，iOS 没有运行中心页。
from __future__ import annotations

from pam.jobs.registry import MIRRORED, NO_DELEGATION, NO_PARENT, NO_SESSION, SYSTEM_ORIGIN

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from jobs_contract_helpers import Clock, set_flags
from test_jobs_j15_card_one_job import mk_trigger, mk_work

from pam.model import concurrency
from pam.base import locale as i18n
from pam.jobs import run_center
from pam.jobs import pins
from pam.jobs import registry as R

BANNED = re.compile(r"官方云|token|Token|中继|Core|服务商|官方|隐私|同意", re.I)
ROOT = Path(__file__).resolve().parents[3]
NEW_KEYS = ["job.kind.turn", "job.kind.option_completion", "job.kind.loop_round", "job.kind.scheduled_run", "job.kind.ingest_batch", "job.kind.pipeline_step",
            "job.kind.subagent", "job.kind.workflow_run", "job.kind.phone_task", "job.kind.browser_task", "job.kind.command", "job.state.running",
            "job.state.paused.total", "job.action.cancel", "job.action.reset", "job.card.summary"]


@pytest.fixture(autouse=True)
def model_gate_stub(app, monkeypatch):
    """测试里的假模型没有模型门：runs.status 要读的 gate.status() 给个空的。"""
    monkeypatch.setattr(app.llm, "gate", SimpleNamespace(status=lambda: {"backends": [], "queued": {}, "preempted": 0}), raising=False)


@pytest.fixture
def env(app, monkeypatch):
    set_flags(monkeypatch, observe=True, gate_on_registry=True, card__one_job=True, ui__rows=True, ui__reorder=True)
    monkeypatch.setattr(concurrency, "n_of", lambda a: 4)
    app.compute_share.shared_cap = 2
    clock = Clock()
    g = app.job_manager.gate
    g.clock, g._boot = clock, clock()
    g.tickets.clear()
    g.test_clock, g._swept = clock, float("inf")
    return app


def payload(app):
    return run_center.status(app).get("jobs_ui")


def card_items(app):
    return payload(app)["card_gen"]["items"]


def test_j25_every_new_string_exists_in_both_languages_without_banned_words():
    for k in NEW_KEYS:
        assert k in i18n.STRINGS, k
        for lang in ("zh", "en"):
            s = i18n.STRINGS[k].get(lang)
            assert s and not BANNED.search(s), (k, lang, s)
    assert i18n.t("job.card.summary", "zh", r=2, q=5, w=3) == "在做 2 · 排队 5 · 等模型 3"
    assert i18n.t("job.card.summary", "en", r=2, q=5, w=3) == "2 working · 5 queued · 3 waiting for the model"


def test_j25_the_three_card_names_are_one(env):
    app = env
    mk_trigger(app, "k1", ago=10)
    [it] = card_items(app)
    assert it["kind_label"] == "生成卡片" and payload(app)["card_gen"]["label"] == "生成卡片"
    assert "主动判断" not in str(payload(app)) and "主动准备" not in str(payload(app))


def test_j25_card_gen_is_one_expandable_summary_row_with_per_item_actions(env):
    app = env
    t1, t2 = mk_trigger(app, "k1", ago=30), mk_trigger(app, "k2", ago=20)
    t3 = mk_trigger(app, "k3", ago=10, reason="等算力：模型暂时用不了")
    p = payload(app)
    assert p["rows"] == [] or all(r["kind"] != "card_gen" for r in p["rows"])      # 逐条不平铺
    g = p["card_gen"]
    assert (g["running"], g["queued"], g["waiting"]) == (0, 2, 1) and g["text"] == "在做 0 · 排队 2 · 等模型 1"
    assert len(g["items"]) == 3
    by = {i["key"]: i for i in g["items"]}
    assert by[f"trg:{t3}"]["state"] == R.WAITING_COMPUTE and by[f"trg:{t3}"]["why"] == i18n.t("job.state.waiting_compute", "zh")
    assert [a["label"] for a in by[f"trg:{t1}"]["actions"]] == ["先做", "往后放", "取消"]
    assert by[f"trg:{t1}"]["ahead"] == 0 and by[f"trg:{t2}"]["ahead"] == 1 and "前面还有 1 件" in by[f"trg:{t2}"]["why"]
    assert by[f"trg:{t1}"]["stop"] == {"kind": "card_gen", "key": f"trg:{t1}"}


def test_j25_a_pinned_row_says_so_and_offers_to_reset(env):
    app = env
    t1, t2 = mk_trigger(app, "k1", ago=30), mk_trigger(app, "k2", ago=20)
    pins.reorder(app, "front", kind="card_gen", key=f"trg:{t2}")
    by = {i["key"]: i for i in card_items(app)}
    assert by[f"trg:{t2}"]["pin_text"] == "你把它提前了" and by[f"trg:{t2}"]["ahead"] == 0 and by[f"trg:{t1}"]["ahead"] == 1
    assert by[f"trg:{t2}"]["actions"][-2]["label"] == "恢复默认顺序"
    assert by[f"trg:{t1}"]["pin_text"] == ""
    pins.reorder(app, "back", kind="card_gen", key=f"trg:{t2}")
    assert {i["key"]: i for i in card_items(app)}[f"trg:{t2}"]["pin_text"] == "你把它往后放了"


def test_j25_with_card_workers_a_queued_work_order_is_only_in_the_registry_and_the_unified_rows_read_it(env, monkeypatch):
    set_flags(monkeypatch, observe=True, gate_on_registry=True, card__one_job=True, card__workers=True, ui__rows=True, ui__reorder=True)
    app = env
    tid = mk_trigger(app, "k9", ago=60)
    mk_work(app, tid)
    [it] = card_items(app)
    assert it["key"] == f"trg:{tid}" and it["state"] == R.QUEUED                   # 统一行读登记表，读得到
    assert it["actions"][-1]["id"] == "cancel"


def test_j25_gate_tickets_are_rows_with_their_own_stop_key_and_a_why(env):
    app = env
    g = app.job_manager.gate
    for i in range(8):
        assert g.request("loop", f"run{i}", f"目标{i}", rank="routine") is True
    g.test_clock.t += 1
    assert g.request("loop", "q1", "排着的目标", rank="routine") is False
    rows = {r["key"]: r for r in payload(app)["rows"]}
    q = rows["q1"]
    assert q["state"] == R.QUEUED and q["stop"] == {"kind": "loop", "key": "q1"} and q["why"] and q["kind_label"] == "持续推进" and q["title"] == "排着的目标"
    assert rows["run1"]["state"] == R.RUNNING and rows["run1"]["why"] == "正在做" and rows["run1"]["actions"] == []


def test_j25_a_queued_ticket_offers_cancel_only_where_the_owner_takes_the_ticket_back(env):
    """A20-001：闸门里排着的票，主人接了收尾钩子的（目标圈）才出「取消」；没接的（摄入按来源排队，没有批次身份）撤了也白撤，不出假取消。"""
    app = env
    g = app.job_manager.gate
    for i in range(8):
        assert g.request("loop", f"run{i}", f"目标{i}", rank="routine") is True
    g.test_clock.t += 1
    assert g.request("loop", "q1", "排着的目标", rank="routine") is False
    assert g.request("ingest", "ingest:demo.pictures", "demo.pictures", rank="routine") is False
    rows = {r["key"]: r for r in payload(app)["rows"]}
    assert "cancel" in [a["id"] for a in rows["q1"]["actions"]]                  # 目标圈：闸门叫主人收尾，真停得住
    assert "cancel" not in [a["id"] for a in rows["ingest:demo.pictures"]["actions"]]


def test_j25_total_pause_marks_queued_background_work_as_paused(env):
    app = env
    mk_trigger(app, "k1", ago=10)
    app.background.set_paused(True)
    p = payload(app)
    [it] = p["card_gen"]["items"]
    assert p["paused"] is True and it["state"] == R.PAUSED and it["why"] == "后台已全部暂停，恢复后接着做"
    app.background.set_paused(False)
    assert card_items(app)[0]["state"] == R.QUEUED


def test_j25_a_child_carries_its_root(env):
    app = env
    reg = app.job_manager.registry
    root = reg.begin("delegated", "cf:1", label="订明天的车票", owner="user", delegated=True, claims=[("jobs", 1)], origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    reg.begin("subagent", "a1", label="查车次", owner="user", delegated=True, parent=root.job_id, claims=[("subagent", 1)], origin=SYSTEM_ORIGIN, via=MIRRORED, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    rows = {r["key"]: r for r in payload(app)["rows"]}
    assert rows["cf:1"]["kind_label"] == "交办的事" and rows["a1"]["parent"] == "delegated:cf:1" and rows["a1"]["kind_label"] == "子任务"


def test_j25_english_rows_read_in_english(env):
    app = env
    app.cfg.language = "en"
    try:
        mk_trigger(app, "k1", ago=10)
        [it] = card_items(app)
        assert it["kind_label"] == "Preparing cards" and "ahead" in it["why"] and payload(app)["card_gen"]["text"] == "0 working · 1 queued · 0 waiting for the model"
        assert [a["label"] for a in it["actions"]] == ["Do this first", "Do this later", "Cancel"]
    finally:
        app.cfg.language = "zh"


def test_j25_the_clients_read_the_unified_rows():
    web = (ROOT / "web/src/lib/goalLoop.ts").read_text()
    panel = (ROOT / "web/src/components/BackgroundPanel.tsx").read_text()
    droid = "".join(p.read_text() for p in (ROOT / "android/app/src/main").rglob("LoopLogic.kt")) + "".join(p.read_text() for p in (ROOT / "android/app/src/main").rglob("LoopViews.kt"))
    assert "jobs_ui" in web and "jobs_ui" in panel and "runs.reorder" in panel
    assert "jobs_ui" in droid and "runs.reorder" in droid
    assert "jobs_ui" in (ROOT / "proto/CONTRACT.md").read_text() and "runs.reorder" in (ROOT / "proto/CONTRACT.md").read_text()
