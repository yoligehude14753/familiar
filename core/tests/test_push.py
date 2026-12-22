# 站外通知统一判定（pam/initiative/push.py、policies/push.toml）：只有卡在你身上 / 你要的提醒 / 要紧的主动消息推系统通知，其余只在站内。
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN

import pytest

from pam.initiative import push
from pam.base.tool_api import ToolContext


@pytest.fixture(autouse=True)
def _awake(monkeypatch):
    monkeypatch.setattr(push, "_quiet", lambda app: False)


def _bare(d):
    return {k: v for k, v in d.items() if k != "key"} if d else d


def bot(app, shown=False, **p):
    """bot_message 的戳（不含 key）；shown=True 当端上弹出来了、报一次 push.shown。"""
    p.setdefault("session_id", "main")
    p.setdefault("message_id", f"m{len(app.db.all('SELECT seq FROM events'))}")
    d = app.bus.emit("bot_message", p)["payload"]["push"]
    if d and shown:
        push.shown(app, d)
    return _bare(d)


def apr(app, aid, shown=False, **p):
    d = app.bus.emit("approval.requested", {"approval_id": aid, "status": "pending", **p})["payload"]["push"]
    if d and shown:
        push.shown(app, d)
    return _bare(d)


def user_says(app, sid, text):
    app.session_store.add_message(sid, "user", text)


def test_approval_pushes_once_and_auto_never(app):
    assert apr(app, "a1") == {"cls": "blocked", "alert": True}
    assert apr(app, "a1", shown=True) == {"cls": "blocked", "alert": True}  # 上一次端上没弹出来（离线 / 前台压掉）：不算推过
    assert apr(app, "a1") is None  # 真弹过了：同一件事只推一次
    assert app.bus.emit("approval.requested", {"approval_id": "a2", "auto": True})["payload"]["push"] is None
    # login.requested（6 位确认 / 新设备登录请求）整个事件类型已经删掉：发出去也没有 push 判定，只剩站内
    assert app.bus.emit("login.requested", {"request_id": "r1"})["payload"].get("push") is None


def test_chat_reply_stays_in_app_unless_asked_to_tell(app):
    sid = app.session_store.main_session_id()
    user_says(app, sid, "帮我查一下明天北京天气")
    assert bot(app, session_id=sid, source="reply", origin="chat") is None
    # 最新一句说了「做完告诉我」不再算数：要推的回复由发的地方带 push_cls（记在派出去的事上，见 test_notify_tell.py）
    user_says(app, sid, "把这几家店比一下，弄完告诉我")
    assert bot(app, session_id=sid, source="reply", origin="chat") is None
    assert bot(app, shown=True, session_id=sid, source="reply", push_cls="asked", push_key="tell:sub:a1") == {"cls": "asked", "alert": True}
    assert bot(app, session_id=sid, source="reply", push_cls="asked", push_key="tell:sub:a1") is None  # 同一次「做完告诉我」只推一次
    assert not hasattr(push, "asked_to_tell")  # M45：用户的话里有没有「做完告诉我」由模型听，调 task.tell_me（见 test_notify_tell.py）


def test_results_feed_and_background_stay_in_app(app):
    assert bot(app, source="task") is None
    assert bot(app, source="hook") is None
    assert bot(app, source="system", route="in_app") is None
    assert bot(app, source="browser") is None
    ev = app.bus.emit("feed.updated", {"change": "edition_created", "units": 3})
    assert "push" not in ev["payload"]


def test_proactive_only_urgent_and_promised(app):
    assert bot(app, source="proactive", priority="urgent", route="push") == {"cls": "urgent", "alert": True}
    assert bot(app, source="proactive", priority="high", category="memory", route="push") is None  # 值得说的：只在站内
    assert bot(app, source="proactive", priority="regular", category="share", route="push") is None  # 有意思的：只在站内
    assert bot(app, source="proactive", priority="urgent", route="in_app") == {"cls": "urgent", "alert": True}  # 前台压不压由端上判（N-3）
    assert bot(app, source="proactive", category="proactive_card", priority="high", route="in_app")["cls"] == "urgent"
    assert bot(app, source="proactive", priority="high", route="in_app") is None
    assert bot(app, source="proactive", category="proactive_card", priority="high", route="push")["cls"] == "urgent"
    assert bot(app, source="proactive", category="proactive_card", priority="regular", route="push") is None
    assert bot(app, source="proactive", weight="urgent", route="push")["cls"] == "urgent"
    # 承诺账本的追问（「买水那件事还等你一句话」）按分级走：值得的只在站内，要紧的才推
    assert bot(app, source="proactive", category="commitment", priority="high", route="push", notify_body="LL 问要不要买水那句你还没回。") is None
    assert bot(app, source="proactive", category="commitment", priority="urgent", route="push")["cls"] == "urgent"


def test_asked_categories_from_policy(app, monkeypatch):
    real = push.pol

    class P:
        def get(self, k, d=None):
            return ["commitment"] if k == "asked_categories" else real().get(k, d)

    monkeypatch.setattr(push, "pol", lambda: P())
    p = bot(app, shown=True, source="proactive", category="commitment", priority="high", route="push", notify_body="到点了，提醒你：交房租")
    assert p and p["cls"] == "asked"
    assert bot(app, source="proactive", category="commitment", priority="high", route="push", notify_body="到点了，提醒你：交房租") is None


def test_reminders_and_explicit_classes(app):
    assert bot(app, source="task", notify_kind="reminder")["cls"] == "asked"
    p = app.bus.emit("bot_message", {"session_id": "s", "message_id": "x", "source": "phone", "push_cls": "blocked", "push_key": "phone:r1:handover:a"})["payload"]
    assert p["push"]["cls"] == "blocked" and "push_cls" not in p and "push_key" not in p


def test_quiet_hours_only_blocked(app, monkeypatch):
    """N-05：安静时段站外只推卡在他身上的（blocked）；他要的提醒（asked）同样守安静时段。"""
    monkeypatch.setattr(push, "_quiet", lambda app: True)
    assert bot(app, source="proactive", priority="urgent", route="push") is None
    assert bot(app, source="task", notify_kind="reminder") is None
    assert push.pol().get("quiet_classes") == ["blocked"] and push.settings(app)["quiet_classes"] == ["blocked"]
    monkeypatch.setattr(push, "_quiet", lambda app: False)
    assert bot(app, source="task", notify_kind="reminder")["cls"] == "asked"  # 不在安静时段照推
    monkeypatch.setattr(push, "_quiet", lambda app: True)
    assert app.bus.emit("approval.requested", {"approval_id": "q1", "status": "pending"})["payload"]["push"]["cls"] == "blocked"


def test_after_quiet_hours_at_most_one_catch_up(app, monkeypatch):
    """安静时段只管往外的通知（用户 11-12）：时段里要紧的主动消息照常进对话、不推；时段过了最多补一条——一条就是它自己，几条合成一句；
    这期间他在 App 里说过话（已经看到了）就不补；卡在他身上的事、他要的提醒时段里照推，不进补发。"""
    monkeypatch.setattr(push, "_quiet", lambda app: True)
    assert bot(app, source="proactive", priority="urgent", message_id="n1", title="Familiar", notify_body="房租今晚到期") is None
    assert bot(app, source="proactive", priority="regular", message_id="n0") is None  # 本来就只在站内的不记
    assert bot(app, source="task", notify_kind="reminder", message_id="r1") is None  # N-05：他要的提醒也不在安静时段推，记一笔等时段过了补
    assert push.catch_up(app) is False  # 还在安静时段：不补
    monkeypatch.setattr(push, "_quiet", lambda app: False)
    q = app.bus.subscribe()
    assert push.catch_up(app) is True and push.catch_up(app) is False  # 只补一次（两件合成一条）
    ev = q.get_nowait()
    assert ev["event"] == "bot_message" and ev["payload"]["message_id"] == "r1" and "2 件" in ev["payload"]["notify_body"]
    assert ev["payload"]["push"]["cls"] in ("urgent", "asked") and "push_cls" not in ev["payload"]
    monkeypatch.setattr(push, "_quiet", lambda app: True)
    for i in range(3):
        bot(app, source="proactive", priority="urgent", message_id=f"k{i}", title="Familiar", notify_body=f"第 {i} 件")
    monkeypatch.setattr(push, "_quiet", lambda app: False)
    q = app.bus.subscribe()
    assert push.catch_up(app) is True
    ev = q.get_nowait()["payload"]
    assert ev["message_id"] == "k2" and "3 件" in ev["notify_body"] and "notify_title" not in ev and ev["push"]["cls"] == "urgent"
    monkeypatch.setattr(push, "_quiet", lambda app: True)
    bot(app, source="proactive", priority="urgent", message_id="s1", title="Familiar", notify_body="x")
    user_says(app, app.session_store.main_session_id(), "早")  # 他已经打开说过话了
    monkeypatch.setattr(push, "_quiet", lambda app: False)
    assert push.catch_up(app) is False and app.db.kv_get(push.MISSED) is None


@pytest.mark.asyncio
async def test_scheduler_sends_one_catch_up_after_quiet_hours(app, monkeypatch):
    from pam.tasking.tasks import Scheduler

    scheduler = Scheduler(app, app.db, app.cfg)
    monkeypatch.setattr(scheduler, "claim", lambda at: [])
    monkeypatch.setattr(push, "_quiet", lambda app: True)
    session_id = app.session_store.main_session_id()
    for text in ("First reminder", "Second reminder"):
        latest_message_id = app.session_store.post_agent_message(session_id, text, meta={"source": "task", "push_cls": "asked"})
    assert app.db.kv_get(push.MISSED)

    delivered = []
    app.bus._observers.append(lambda event: delivered.append(event["payload"]) if event["event"] == "bot_message" else None)
    await scheduler.tick()
    assert not delivered

    monkeypatch.setattr(push, "_quiet", lambda app: False)
    await scheduler.tick()
    await scheduler.tick()
    assert len(delivered) == 1
    assert delivered[0]["message_id"] == latest_message_id
    assert delivered[0]["push"]["cls"] == "asked"
    assert app.db.kv_get(push.MISSED) is None


def test_no_min_gap_between_alerts(app):
    """两条会响的通知之间不设最小间隔（用户 11-12）：紧挨着的第二条照样响；旧覆盖文件里留着 min_gap_minutes / gap_exempt 不报错。"""
    f = app.cfg.data_dir / "design" / "policies" / "push.toml"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text('min_gap_minutes = 120\ngap_exempt = ["blocked", "asked"]\n')
    assert bot(app, shown=True, source="proactive", priority="urgent", route="push") == {"cls": "urgent", "alert": True}
    assert bot(app, shown=True, source="proactive", priority="urgent", route="push") == {"cls": "urgent", "alert": True}
    assert apr(app, "g1", shown=True) == {"cls": "blocked", "alert": True}
    assert apr(app, "g2") == {"cls": "blocked", "alert": True}
    assert bot(app, source="task", notify_kind="reminder") == {"cls": "asked", "alert": True}
    assert not hasattr(push, "min_gap_s")


def test_shown_records_once_and_ignores_junk(app):
    d = app.bus.emit("approval.requested", {"approval_id": "w1", "status": "pending"})["payload"]["push"]
    assert d["key"] == "blocked:apr:w1" or d["key"] == "apr:w1"
    assert push.shown(app, d) == {"recorded": True}
    assert push.shown(app, d) == {"recorded": False}  # 手机和电脑都弹了：只记第一次
    assert push.shown(app, {"key": "x", "cls": "nope"}) == {"recorded": False}
    assert push.shown(app, {"cls": "asked"}) == {"recorded": False}
    assert app.db.one("SELECT COUNT(*) AS n FROM push_log")["n"] == 1


def test_settings_levels(app):
    assert push.settings(app)["level"] == "all"
    assert "levels" not in push.settings(app)  # 三档的名字由端上自己写，Core 不再把键表发给客户端（0.6.1 删）
    events = []
    app.bus._observers.append(lambda ev: events.append(ev["event"]))
    assert push.update(app, {"level": "blocked"})["classes"] == ["blocked"]
    assert push.SETTINGS_UPDATED in events
    assert bot(app, source="task", notify_kind="reminder") is None
    assert app.bus.emit("approval.requested", {"approval_id": "s1", "status": "pending"})["payload"]["push"]["cls"] == "blocked"
    push.update(app, {"level": "off"})
    assert app.bus.emit("approval.requested", {"approval_id": "s2", "status": "pending"})["payload"]["push"] is None
    with pytest.raises(ValueError):
        push.update(app, {"classes": ["nope"]})
    assert push.update(app, {"classes": ["urgent", "asked"]})["classes"] == ["asked", "urgent"]


def test_device_notify_only_when_user_asked(app):
    assert push.device_notify(app, ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL)) is not None
    assert push.device_notify(app, ToolContext(session_id="main", origin="proactive", turn_id=NO_TURN, allow=ALLOW_ALL)) is None
    job = app.tasks.create("每天提醒喝水", "提醒我喝水", "daily@09:00")
    assert push.device_notify(app, ToolContext(session_id="s", origin="schedule", job_id=job["job_id"], turn_id=NO_TURN, allow=ALLOW_ALL)) is not None
    hb = app.db.one("SELECT job_id FROM tasks WHERE is_heartbeat=1")
    if hb:
        assert push.device_notify(app, ToolContext(session_id="s", origin="schedule", job_id=hb["job_id"], turn_id=NO_TURN, allow=ALLOW_ALL)) is None


def test_post_agent_message_passes_class_without_leaking_into_meta(app):
    sid = app.session_store.main_session_id()
    mid = app.session_store.post_agent_message(sid, "该喝水了", meta={"source": "task", "push_cls": "asked", "push_key": "run:1"})
    ev = app.db.one("SELECT payload FROM events WHERE type='bot_message' ORDER BY seq DESC LIMIT 1")
    assert '"cls": "asked"' in ev["payload"]
    meta = app.db.one("SELECT meta FROM messages WHERE message_id=?", (mid,))["meta"]
    assert "push_cls" not in meta
