# 检索窗口的时钟口径（v2 Worker 6）：冻结时钟（PAM_TEST_MODE=1 + PAM_TEST_NOW）下，「最近 N 小时」的窗口要按冻结时间往回推。
#
# 病灶（v2-R01 实测）：冻结 2026-12-09T09:00+08:00、真实系统钟 19:35 时，模型调 context.notifications since_hours=2
# 拿到 messages: []，改成 12 小时才命中 08:41 注入的菜鸟驿站短信——窗口是拿真实 now（19:35）算的：
# 19:35−2h=17:35 把 08:41 那行挡在外面。Reference 族整族拿不到刚注入的通知，都是这一处口径。
#
# 修法：窗口基准改 pam.base.clock.window_now()（注入生效时 = now_local() 冻结时间，生产 = time.time() 一字不差）；
# store.db.now 不动——入库 / 审计时间戳必须还是真实时间，冻了记忆与主动链路的时态实验一起失效。
#
# 跑：core/.venv/bin/python -m pytest core/tests/test_clock_windows.py -q
from __future__ import annotations

import time
from datetime import datetime

from pam.base import clock
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.store.db import now as db_now

FROZEN = "2026-12-09T09:00:00+08:00"
FROZEN_TS = datetime.fromisoformat(FROZEN).timestamp()
CAINIAO = "通知 菜鸟驿站 · 取件码：5-1-8063，您的快件已到菜鸟驿站，请及时取件"
SRC = "android.notifications"


def _frozen(monkeypatch, at: str = FROZEN) -> None:
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", at)


def _real_clock(monkeypatch) -> None:
    monkeypatch.delenv("PAM_TEST_MODE", raising=False)
    monkeypatch.delenv("PAM_TEST_NOW", raising=False)


def _obs(app, oid: str, observed_at: float, text: str, created_at: float | None = None) -> None:
    """直接往库里插一行 observations（同 test_proactive_triggers.obs：不经过端上上报，时间戳自己给）。"""
    t = observed_at if created_at is None else created_at
    app.ingest.register_source(SRC, platform="android", origin_kind="message", permission="granted")  # 源要登记，ingest.enabled(src) 才是真
    with app.db.write() as c:
        c.execute("INSERT INTO observations(id,source,kind,observed_at,entities,content_hash,created_at) VALUES(?,?,?,?,?,?,?)",
                  (oid, SRC, "notification", observed_at, "[]", oid, t))
        c.execute("INSERT INTO observation_bodies(obs_id,text) VALUES(?,?)", (oid, text))


async def _notifications(app, **a):
    a = {"action": "notifications", **a}
    ctx = ToolContext("main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    return await app.tools.get("context", a).handler(app, ctx, a)


# ─────────── window_now 本身 ───────────
def test_window_now_is_real_time_without_frozen_clock(monkeypatch):
    """生产（没开 PAM_TEST_MODE）：window_now 就是现在——和入库用的 db.now 差不到 2 秒，行为与打补丁前一致。"""
    _real_clock(monkeypatch)
    w = clock.window_now()
    assert abs(w - db_now()) < 2.0
    assert abs(w - time.time()) < 2.0


def test_window_now_follows_frozen_clock_but_db_now_does_not(monkeypatch):
    """冻结生效：window_now 就是 09:00；store.db.now 仍是真实时间（入库 / 审计口径没被冻）。"""
    _frozen(monkeypatch)
    assert abs(clock.window_now() - FROZEN_TS) < 1e-6
    assert abs(clock.now_local().timestamp() - FROZEN_TS) < 1e-6
    assert abs(db_now() - time.time()) < 2.0  # 没跟着冻
    assert db_now() > FROZEN_TS  # 真实钟在冻结时间之后（v2 实测：19:35 > 09:00）


# ─────────── context.notifications 的窗口 ───────────
async def test_notifications_since_hours_uses_frozen_clock(app, monkeypatch):
    """冻结时钟下 since_hours=2 要能查到 observed_at=08:41 那条（真实 now − 2h 会把它排除，这正是 v2 Reference 拿不到通知的原因）。"""
    _frozen(monkeypatch)
    app.modules.set("phone", True)
    _obs(app, "obs_cainiao", FROZEN_TS - 19 * 60, CAINIAO)  # 08:41，冻结时间之前 19 分钟
    got = (await _notifications(app, since_hours=2))["messages"]
    assert len(got) == 1 and "5-1-8063" in got[0]["text"]
    # 窗口确实是按冻结时间算的：19 分钟那行在「最近 6 分钟」里应当查不到（窗口下界 = 08:54 > 08:41）
    assert (await _notifications(app, since_hours=0.1))["messages"] == []


async def test_notifications_window_unchanged_without_frozen_clock(app, monkeypatch):
    """非测试模式行为不变：同一套两行数据，窗口照真实 now 往回算（1 小时前命中，11 小时前只在大窗口里命中）。"""
    _real_clock(monkeypatch)
    app.modules.set("phone", True)
    recent = time.time() - 3600
    old = time.time() - 11 * 3600
    _obs(app, "obs_recent", recent, "通知 菜鸟驿站 · 取件码：1-1-1111")
    _obs(app, "obs_old", old, "通知 菜鸟驿站 · 取件码：2-2-2222")
    two = [m["text"] for m in (await _notifications(app, since_hours=2))["messages"]]
    assert len(two) == 1 and "1-1-1111" in two[0]
    twelve = [m["text"] for m in (await _notifications(app, since_hours=12))["messages"]]
    assert len(twelve) == 2 and any("2-2-2222" in t for t in twelve)


# ─────────── context.fetch 的窗口（同一个函数，同一个口径） ───────────
async def test_fetch_since_hours_uses_frozen_clock(app, monkeypatch):
    _frozen(monkeypatch)
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at,meta) VALUES(?,?,?,?,?,?)",
                  ("m_frozen", "main", "user", "刚收到的取件码 5-1-8063", FROZEN_TS - 19 * 60, "{}"))
    a = {"action": "fetch", "since_hours": 2, "queries": ["5-1-8063"]}
    ctx = ToolContext("main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    got = (await app.tools.get("context", a).handler(app, ctx, a))["messages"]
    assert [m["handle"] for m in got] == ["msg:m_frozen"]
