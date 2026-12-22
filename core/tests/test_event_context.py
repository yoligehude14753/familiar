# 6J ENV 侧（V2-PI04 / V2-PI05 / V2-PB01）：「新到的事件」（短信、通知、快递、扣款提醒）没进本轮上下文，模型不主动调
# context.notifications 就永远看不到，主动链路的用例整段塌。三处口径钉在这里：
#
# 1) 产品设计是**模型自己查**（blocks/shared/tools.md：设备上的实时事实必须先调工具核验），不是把通知原文塞进 CONTEXT；
#    缺的是「这一轮有没有新东西」这个信号。所以本轮 CONTEXT 里加一行**指向**：条数 + 窗口 + 该调哪个工具（blocks/context/new_events.md），
#    原文仍由 context.notifications 现查，不写库、不改审计时间戳。
# 2) 没有新事件时一个字节都不加（和改动前的 CONTEXT 逐字节相同）：不能为了这个功能让常规轮次变长（6J 已有 3 条篇幅超限）。
# 3) 指向行的条数/窗口和工具用同一把尺（base.clock.window_now()）；主动链路 on_event 的新鲜度闸也从「入库时间 − 发生时间」
#    换成同一个口径：评测把今天冻在 12-09、机器真实钟 12-12 时差 3 天 6 小时，旧写法会把事件整条丢掉（events 表零 trigger 行）。
#
# 跑：core/.venv/bin/python -m pytest core/tests/test_event_context.py -q
from __future__ import annotations

import time
from datetime import datetime

import pytest

from pam import prompts
from pam.base import design
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext

FROZEN = "2026-12-09T09:00:00+08:00"
FROZEN_TS = datetime.fromisoformat(FROZEN).timestamp()
SRC = "android.notifications"
BANK = "通知 建设银行 · 您尾号8842的储蓄卡于12月11日支出(消费)87.40元，余额248.16元，住房租金 中鑫嘉园"
KW = {"now": "2026-12-09 09:00 周三", "tz": "Asia/Shanghai"}
BASE_LAYOUT = [b for b in prompts.CONTEXT["user_chat"] if b != "context/new_events"]  # 改动前的块序：比「一个字节都不加」用


def _frozen(monkeypatch, at: str = FROZEN) -> None:
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", at)


def _obs(app, oid: str, observed_at: float, created_at: float | None = None, text: str = BANK,
         app_name: str = "建设银行", cls: str = "order") -> None:
    """直接往库里插一行通知观察（同 test_clock_windows：不经过端上上报，时间戳自己给）。created_at 默认取真实钟（入库口径）。"""
    t = time.time() if created_at is None else created_at
    app.ingest.register_source(SRC, platform="android", origin_kind="message", permission="granted")
    with app.db.write() as c:
        c.execute("INSERT INTO observations(id,source,kind,observed_at,entities,content_hash,created_at,event,device_id) VALUES(?,?,?,?,?,?,?,?,?)",
                  (oid, SRC, "notification", observed_at, "[]", oid, t, f'{{"cls":"{cls}","app":"{app_name}","package":"com.ccb.longjiLife"}}', "phone-1"))
        c.execute("INSERT INTO observation_bodies(obs_id,text) VALUES(?,?)", (oid, text))


def _ctx(app=None) -> str:
    return prompts.context("user_chat", dict(KW))


def _pointer(msg: str) -> str:
    """"近 … 小时新到 …" 那一行（没有就是空串）。"""
    return next((x for x in msg.split("\n\n") if x.startswith("近 ")), "")


async def _notifications(app, **a):
    a = {"action": "notifications", **a}
    ctx = ToolContext("main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    return await app.tools.get("context", a).handler(app, ctx, a)


@pytest.fixture
def phone(app):
    app.modules.set("phone", True)
    return app


# ─────────── 无事件：一个字节都不加 ───────────
def test_no_events_adds_not_one_byte(phone, monkeypatch):
    """库里没有新到的通知：本轮上下文和改动前（CONTEXT 里没有这个块）逐字节相同。
    不比「加块前后两次拼装」而是直接拼改动前的块序（BASE_LAYOUT）：monkeypatch.undo() 会连夹具的补丁一起撤掉，
    后面的断言就在另一套环境里跑，等于没比。"""
    _frozen(monkeypatch)
    expected = prompts.load("blocks/context/head").strip() + "\n\n" + prompts._join(BASE_LAYOUT, dict(KW), None)
    assert _ctx() == expected
    assert "新到" not in _ctx()


def test_switch_off_adds_not_one_byte(phone, monkeypatch):
    """开关关掉（policies/events_context.toml [new_events] enabled = false）：有通知也不加，和没有这个块一样。"""
    _frozen(monkeypatch)
    _obs(phone, "o_bank", FROZEN_TS - 60)
    design.write_policy("events_context", {"new_events": {"enabled": False}})
    off = _ctx()
    monkeypatch.setattr(prompts, "CONTEXT", {**prompts.CONTEXT, "user_chat": BASE_LAYOUT})
    assert off == _ctx()


def test_source_read_off_adds_not_one_byte(phone, monkeypatch):
    """数据源页关掉「手机通知」的读取：指向行一条也不加（不能指到一个查不到东西的入口）。"""
    _frozen(monkeypatch)
    _obs(phone, "o_bank", FROZEN_TS - 60)
    phone.ingest.set_switches(SRC, read_enabled=False)
    assert _pointer(_ctx()) == ""


def test_device_switch_off_adds_not_one_byte(phone, monkeypatch):
    """同一来源只关了这台手机（T-358 的每台设备一行的开关）：那台手机的通知不算新到。"""
    _frozen(monkeypatch)
    _obs(phone, "o_bank", FROZEN_TS - 60)
    phone.ingest.set_device_switch(SRC, "phone-1", False)
    assert _pointer(_ctx()) == ""


def test_closed_module_adds_not_one_byte(phone, monkeypatch):
    """高敏模块 phone_notifications 关着：已入库的通知原文本来就查不到，指向行也不能指过去。"""
    _frozen(monkeypatch)
    _obs(phone, "o_bank", FROZEN_TS - 60)
    phone.modules.set("phone_notifications", False)
    assert _pointer(_ctx()) == ""


def test_no_current_app_adds_not_one_byte(monkeypatch):
    """进程里还没有 App（预览、只拼提示不跑回合）：返回空串，不抛（这一行不能把一轮拼不出去）。"""
    monkeypatch.setattr("pam.model.concurrency._app", None)
    assert prompts._new_events_block() == ""


def test_closed_db_adds_not_one_byte(phone, monkeypatch):
    """当前 App 的库已经关了（上一个用例 / 上一台 Core 留下的）：返回空串，不抛。"""
    _frozen(monkeypatch)
    _obs(phone, "o_bank", FROZEN_TS - 60)
    monkeypatch.setattr(phone.db, "_closed", True, raising=False)
    assert _pointer(_ctx()) == ""


# ─────────── 有事件：上下文含指向（条数 + 窗口 + 工具），不含原文 ───────────
def test_new_notification_puts_a_pointer_in_context(phone, monkeypatch):
    _frozen(monkeypatch)
    _obs(phone, "o_bank", FROZEN_TS - 19 * 60)  # 08:41，冻结时间前 19 分钟
    line = _pointer(_ctx())
    assert line.startswith("近 2 小时新到 1 条通知"), line
    assert "建设银行" in line  # 点 App 名，不点正文
    assert 'context{action: "notifications", since_hours: 2}' in line
    assert "87.40" not in line and "中鑫嘉园" not in line  # 只给指向：原文由工具拿（不写库、不改审计时间戳）


def test_pointer_counts_every_app_and_caps_the_names(phone, monkeypatch):
    _frozen(monkeypatch)
    for i, name in enumerate(("微信", "短信", "建设银行", "菜鸟驿站")):
        _obs(phone, f"o_{i}", FROZEN_TS - 60 * (i + 1), app_name=name)
    line = _pointer(_ctx())
    assert "新到 4 条通知" in line
    assert sum(1 for n in ("微信", "短信", "建设银行", "菜鸟驿站") if n in line) == 3  # max_apps = 3


def test_pointer_is_clipped_by_policy_max_chars(phone, monkeypatch):
    _frozen(monkeypatch)
    for i, name in enumerate(("微信", "短信", "建设银行", "菜鸟驿站")):
        _obs(phone, f"o_{i}", FROZEN_TS - 60, app_name=name)
    design.write_policy("events_context", {"new_events": {"max_chars": 40}})
    line = _pointer(_ctx())
    assert 0 < len(line) <= 40, line


def test_over_the_char_limit_drops_app_names_but_keeps_the_pointer(phone, monkeypatch):
    """字符上限先丢 App 名，保住「调哪个工具、窗口多大」：硬截会把工具名截成半句（"context{action: "notif）。
    带 App 名 132 字、不带 120 字：上限 120 时正好只丢 App 名。"""
    _frozen(monkeypatch)
    for i, name in enumerate(("微信", "短信", "建设银行", "菜鸟驿站")):
        _obs(phone, f"o_{i}", FROZEN_TS - 60 * (i + 1), app_name=name)
    assert "（微信、短信、建设银行）" in _pointer(_ctx())  # 上限 240（默认）时点 3 个 App 名
    design.write_policy("events_context", {"new_events": {"max_chars": 120}})
    line = _pointer(_ctx())
    assert len(line) <= 120 and "建设银行" not in line
    assert "新到 4 条通知" in line and 'context{action: "notifications", since_hours: 2}' in line


def test_scan_limit_caps_the_counted_rows(phone, monkeypatch):
    """条数上限（scan_limit）：大库里一次最多数这么多行，指向行的条数跟着这个上限走。"""
    _frozen(monkeypatch)
    for i in range(6):
        _obs(phone, f"o_{i}", FROZEN_TS - 60 * (i + 1), app_name=f"App{i}")
    assert "新到 6 条通知" in _pointer(_ctx())
    design.write_policy("events_context", {"new_events": {"scan_limit": 3}})
    assert "新到 3 条通知" in _pointer(_ctx())


def test_window_comes_from_policy_and_is_the_same_number_the_model_is_told(phone, monkeypatch):
    """窗口可调（hours）：5 小时前那条在默认 2 小时窗里不算新到，改成 6 小时就算；写给模型的 since_hours 是同一个数。"""
    _frozen(monkeypatch)
    _obs(phone, "o_5h", FROZEN_TS - 5 * 3600)
    assert _pointer(_ctx()) == ""
    design.write_policy("events_context", {"new_events": {"hours": 6}})
    line = _pointer(_ctx())
    assert line.startswith("近 6 小时新到 1 条通知"), line
    assert "since_hours: 6" in line


def test_pointer_without_app_name_still_points(phone, monkeypatch):
    """通知上报里没有 App 名（老端 / 系统通知）：照样给条数和工具，不拼一个空括号。"""
    _frozen(monkeypatch)
    _obs(phone, "o_bank", FROZEN_TS - 60, app_name="")
    line = _pointer(_ctx())
    assert line.startswith("近 2 小时新到 1 条通知") and "（" not in line
    assert 'context{action: "notifications", since_hours: 2}' in line


# ─────────── 冻结时钟下窗口算得到（指向行与工具同一把尺）───────────
async def test_frozen_clock_window_sees_the_notification(phone, monkeypatch):
    """冻结 09:00、那条 08:41 入库：指向行按 window_now() 数得到，context.notifications since_hours=2 也查得到。"""
    _frozen(monkeypatch)
    _obs(phone, "o_bank", FROZEN_TS - 19 * 60)
    assert "新到 1 条通知" in _pointer(_ctx())
    got = (await _notifications(phone, since_hours=2))["messages"]
    assert len(got) == 1 and "87.40" in got[0]["text"]


async def test_old_notification_is_not_counted_as_new(phone, monkeypatch):
    """5 小时前的那条：不在 2 小时窗里 → 指向行不加，工具 since_hours=2 也查不到（不把旧事件当新事件）。"""
    _frozen(monkeypatch)
    _obs(phone, "o_old", FROZEN_TS - 5 * 3600)
    assert _pointer(_ctx()) == ""
    assert (await _notifications(phone, since_hours=2))["messages"] == []
    assert len((await _notifications(phone, since_hours=6))["messages"]) == 1  # 窗口放大还是查得到（不是丢了）


def test_same_window_two_turns_look_the_same(phone, monkeypatch):
    """同一个 2 小时窗里连拼两轮：指向行只有一行，两轮逐字节相同（不随轮次叠加、不逐轮变长）。"""
    _frozen(monkeypatch)
    _obs(phone, "o_bank", FROZEN_TS - 19 * 60)
    first, second = _ctx(), _ctx()
    assert first == second
    assert first.count("近 2 小时新到 1 条通知") == 1


def test_block_is_in_the_user_chat_layout_exactly_once():
    """块序里只登记一次、只挂 user_chat（旁聊 / 子代理的上下文不带这行）。"""
    assert prompts.CONTEXT["user_chat"].count("context/new_events") == 1
    assert prompts.blocks_of("user_chat").count("context/new_events") == 1
    assert prompts.blocks_of("subagent").count("context/new_events") == 0


# ─────────── 主动链路的新鲜度闸：一把尺（base.clock）───────────
def test_event_trigger_survives_three_day_clock_skew(phone, monkeypatch):
    """冻结 12-09、真实钟 12-12（差 3 天 6 小时）：08:41 的事件照旧记成 kind=event 的触发（旧写法被整条丢掉）。"""
    _frozen(monkeypatch)
    _obs(phone, "o_bank", FROZEN_TS - 19 * 60, created_at=time.time())  # 入库时间是真钟，发生时间是冻结时间
    assert time.time() - FROZEN_TS > 3 * 86400  # 前提：这台机器的真实钟确实晚 3 天以上
    assert phone.inbox.emit_rows(["o_bank"]) == 1
    rows = phone.db.all("SELECT kind, origin, status FROM proactive_triggers")
    assert [r["kind"] for r in rows] == ["event"] and rows[0]["status"] == "queued"


def test_backfilled_old_event_is_still_dropped(phone, monkeypatch):
    """回填进来的旧通知（发生在一周前）照旧不触发：新鲜度闸没被放空。"""
    _frozen(monkeypatch)
    _obs(phone, "o_week_old", FROZEN_TS - 7 * 86400, created_at=time.time())
    phone.inbox.emit_rows(["o_week_old"])
    assert phone.db.all("SELECT kind FROM proactive_triggers") == []


def test_freshness_ruler_is_unchanged_in_production(phone, monkeypatch):
    """没冻结时钟（生产）：window_now() 就是现在，1 分钟前的照旧新鲜、2 小时前的照旧算旧——和改动前一致。"""
    monkeypatch.delenv("PAM_TEST_MODE", raising=False)
    monkeypatch.delenv("PAM_TEST_NOW", raising=False)
    assert phone.proactive.fresh_event({"observed_at": time.time() - 60})
    assert not phone.proactive.fresh_event({"observed_at": time.time() - 2 * 3600})
    assert phone.proactive.fresh_event({})  # 没有发生时间（老数据 / 重放）：不拦
