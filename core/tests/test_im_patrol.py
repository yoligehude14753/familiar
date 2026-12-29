# 消息巡检（pam/initiative/im_patrol.py，docs/design/im-patrol.md）：每轮巡检补看到的时候没判过的消息、不带内容的通知提示一次、免打扰常用会话提示一次、
# 通知与副屏读到的同一句只入库一次、手机读未读的安排（im_patrol.plan）、模块与 policy 开关。假钟（im_patrol.now 固定在 2023-11），不看真实时刻。
# 跑：uv run pytest tests/test_im_patrol.py
from __future__ import annotations

import json
import time

import pytest

from pam.initiative import im_patrol as ip
from pam.ingest.inbox import CONTENTLESS, notification_event
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError

T = 1_700_000_000.0  # 假钟：2023-11-15，比任何真实入库时刻都早，刚到时一定判成「不新鲜」


def iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S+08:00", time.localtime(t))


def notif(text="周六一起吃饭吗", who="LL", at=T - 3 * 3600, pkg="com.tencent.mm", app_name="微信", key=None, **kw):
    msgs = [{"sender": who, "text": text, "timestamp_local": iso(at)}] if who else []
    return {"key": key or f"0|{pkg}|{who}|{at}", "package": pkg, "app_name": app_name, "title": who or app_name, "text": text, "conversation": who,
            "is_group": False, "messages": msgs, "category": "msg", "ongoing": False, "posted_at": iso(at), "actions": [], "can_reply": True, **kw}


def hidden(at, pkg="com.tencent.mm", app_name="微信"):
    return notif("你收到了一条消息", who="", at=at, pkg=pkg, app_name=app_name)


@pytest.fixture
def clock(monkeypatch):
    c = {"t": T}
    monkeypatch.setattr(ip, "now", lambda: c["t"])
    return c


def put(app, item, src="android.notifications", created=None):
    r = app.inbox.inject(src, item)
    if r.get("obs_id") and created is not None:  # 入库时刻也放进假钟
        with app.db.write() as c:
            c.execute("UPDATE observations SET created_at=? WHERE id=?", (created, r["obs_id"]))
    return r


def triggers(app):
    return app.db.all("SELECT * FROM proactive_triggers WHERE kind='event' ORDER BY created_at")


def hints(app):
    return app.db.all("SELECT * FROM proactive_exits WHERE kind='im_hint' ORDER BY created_at")


# ---------- 不带内容的通知 ----------
def test_contentless_patterns():
    for s in ("你收到了一条消息", "你收到了一条消息。", "[3条]你收到了3条消息", "有 2 个联系人给你发过来 5 条新消息", "您有一条新消息", "新消息",
              "You have a new message", "3 new messages", "2 new messages from 2 chats"):
        assert CONTENTLESS.match(s), s
    for s in ("今晚吃饭吗", "新消息来了吗", "有消息吗", "我收到你的消息了"):
        assert not CONTENTLESS.match(s), s
    ev = notification_event(hidden(T))
    assert ev["contentless"] is True and ev["cls"] == "notice"
    assert "contentless" not in notification_event(notif()) and notification_event(notif())["cls"] == "message"
    # 有发言人的不算（他朋友真说了一句「新消息」）
    assert "contentless" not in notification_event(notif("新消息", who="LL"))


def test_contentless_patterns_from_policy(monkeypatch):
    import pam.ingest.inbox as inbox
    from pam.base import design
    shipped = design.policy("im_patrol").get("contentless.patterns")
    assert shipped and all(inbox.contentless(x) for x in ("你收到了一条消息", "3 new messages"))  # 出厂 policy 和代码默认一致
    monkeypatch.setattr(inbox.design, "policy", lambda d: _Pol({"contentless.patterns": ["^有人找你$"]}) if d == "im_patrol" else design.policy(d))
    assert inbox.contentless("有人找你") and not inbox.contentless("你收到了一条消息")
    monkeypatch.setattr(inbox.design, "policy", lambda d: _Pol({}) if d == "im_patrol" else design.policy(d))
    assert inbox.contentless("你收到了一条消息")  # 没配回到代码默认


def test_contentless_hint_once_per_app_and_source_note(app, clock):
    app.modules.set("phone", True)
    put(app, hidden(T - 1200))  # 第一条就说（N-01）
    hs = hints(app)
    assert len(hs) == 1 and "微信 › 我 › 设置 › 消息通知" in hs[0]["did"] and json.loads(hs[0]["payload"])["open"] == "settings.data_sources"
    assert hs[0]["button_action"] == "fix"
    for i in range(4):  # 之后再来多少条都只说过那一次
        put(app, hidden(T + i * 900))
    assert len(hints(app)) == 1
    assert not triggers(app)  # 看不出谁说了什么的不进触发
    src = next(s for s in app.db.all("SELECT * FROM ingest_sources") if s["source"] == "android.notifications")
    assert src
    notes = app.im_patrol.notes("android.notifications")
    assert len(notes) == 1 and "通知显示消息详情" in notes[0]
    # 另一个 App 单独数、单独说一次；没列路径的用通用说法
    for i in range(3):
        put(app, hidden(T + i * 900, pkg="com.whatsapp", app_name="WhatsApp"))
    assert len(hints(app)) == 2 and "在「WhatsApp」的设置里" in hints(app)[-1]["did"]
    # 带内容的来了：从头数，数据源页那一行消失
    put(app, notif("在吗", at=T + 3000))
    assert all("微信" not in n for n in app.im_patrol.notes("android.notifications"))


async def test_contentless_note_in_sources_list(app, clock):
    app.modules.set("phone", True)
    for i in range(3):
        put(app, hidden(T + i * 900, pkg="org.telegram.messenger.web", app_name="Telegram"))
    out = await Rpc(app, background=lambda c: None).call("sources.list", {})
    s = next(x for x in out["sources"] if x["source"] == "android.notifications")
    assert s["notes"] and "消息预览" in s["notes"][0]


# ---------- 每轮巡检补看 ----------
def test_patrol_picks_up_messages_not_judged_on_arrival(app, clock):
    app.modules.set("phone", True)
    assert app.im_patrol.patrol()["skipped"] == "first_round"  # 第一次只记下从哪里看起
    clock["t"] = T + 1800
    put(app, notif("周六一起吃饭吗", who="LL", at=T - 3 * 3600), created=T + 600)  # 手机离线三小时后补报：刚到时不新鲜、没判
    assert not triggers(app)
    out = app.im_patrol.patrol()
    assert out["queued"] == 1 and out["conversations"] == 1
    trs = triggers(app)
    assert len(trs) == 1 and json.loads(trs[0]["payload"])["patrol"] is True and "周六一起吃饭吗" in trs[0]["detail"]
    clock["t"] = T + 3600
    assert app.im_patrol.patrol()["queued"] == 0  # 看过的不再看


def test_patrol_skips_judged_replied_and_contentless(app, clock):
    app.modules.set("phone", True)
    app.im_patrol.patrol()
    clock["t"] = T + 1800
    put(app, notif("明天开会带电脑", who="老王", at=T - 7200), created=T + 100)
    # 他之后在同一会话里自己回过了
    put(app, notif("好的", who="老王", at=T - 7000, key="out1", messages=[{"sender": "我", "text": "好的", "timestamp_local": iso(T - 7000)}]), created=T + 200)
    put(app, hidden(T - 600), created=T + 300)
    put(app, notif("下周三有空吗", who="阿May", at=T - 5000), created=T + 400)
    out = app.im_patrol.patrol()
    trs = triggers(app)
    assert out["queued"] == 1 and len(trs) == 1 and "阿May" in trs[0]["origin"]
    # 这个会话在它入库之后已经建过触发（更晚那次带着它当上下文）：不再补
    put(app, notif("那周四呢", who="阿May", at=T + 1700), created=T + 1750)
    clock["t"] = T + 3600
    assert app.im_patrol.patrol()["queued"] == 0


def test_patrol_note_reaches_judge_signal(app, clock):
    from pam.initiative.proactive_triggers import KIND_RULES

    assert "巡检补看" in KIND_RULES["event"]


def test_patrol_off_by_module_and_policy(app, clock, monkeypatch):
    app.modules.set("phone", True)
    app.im_patrol.patrol()
    app.modules.set("im_patrol", False)
    assert app.im_patrol.patrol() == {"skipped": "off"}
    for i in range(3):
        put(app, hidden(T + i * 900))
    assert not hints(app)
    app.modules.set("im_patrol", True)
    monkeypatch.setattr(ip, "pol", lambda: _Pol({"enabled": False}))
    assert app.im_patrol.patrol() == {"skipped": "off"} and app.im_patrol.plan() == {"enabled": False}


class _Pol:
    def __init__(self, d):
        self.d = d

    def get(self, k, default=None):
        return self.d.get(k, default)


# ---------- 免打扰的常用会话 ----------
def watch_chat(conv, preview, at, muted=True, pkg="com.tencent.mobileqq", app_name="QQ"):
    return {"kind": "chat", "package": pkg, "app": app_name, "conversation": conv, "preview": preview, "ts_ms": int(at * 1000), "muted": muted}


def test_muted_frequent_conversation_hinted_once(app, clock):
    app.modules.set("phone", True)
    for d in range(2):
        clock["t"] = T + d * 86400
        put(app, watch_chat("球友群", f"周{d}打球吗", T + d * 86400), src="android.app_watch")
    assert not hints(app)
    clock["t"] = T + 2 * 86400
    put(app, watch_chat("球友群", "周二打球吗", T + 2 * 86400), src="android.app_watch")
    hs = hints(app)
    assert len(hs) == 1 and "球友群" in hs[0]["seen"] and "免打扰" in hs[0]["seen"]
    clock["t"] = T + 3 * 86400
    put(app, watch_chat("球友群", "周三打球吗", T + 3 * 86400), src="android.app_watch")
    assert len(hints(app)) == 1
    assert any("球友群" in n for n in app.im_patrol.notes("android.app_watch"))
    # 没认出免打扰的会话：不管
    for d in range(4):
        put(app, watch_chat("同事", f"第{d}天", T + d * 86400, muted=False), src="android.app_watch")
    assert len(hints(app)) == 1


def test_english_notification_cards_and_source_notes(app, clock):
    app.cfg.language = "en"
    app.modules.set("phone", True)
    put(app, hidden(T - 1200, app_name="WeChat"))
    for d in range(3):
        clock["t"] = T + d * 86400
        put(app, watch_chat("Tennis", f"Day {d}", clock["t"]), src="android.app_watch")
    cards = hints(app)
    assert len(cards) == 2 and "WeChat › Me › Settings" in cards[0]["did"]
    assert "Tennis" in cards[1]["seen"] and "muted" in cards[1]["seen"]
    notes = app.im_patrol.notes("android.notifications") + app.im_patrol.notes("android.app_watch")
    assert len(notes) == 2 and "message previews" in notes[0] and "Tennis" in notes[1]
    for line in notes + [card[field] for card in cards for field in ("seen", "did")]:
        assert not any("\u4e00" <= c <= "\u9fff" for c in line)


# ---------- 通知与副屏去重 ----------
def test_notification_and_app_watch_same_line_stored_once(app, clock):
    app.modules.set("phone", True)
    a = put(app, notif("周六一起吃饭吗，我订了七点的位子", who="小林", pkg="com.tencent.mobileqq", app_name="QQ", at=T))
    assert a["added"] == 1
    b = put(app, watch_chat("小林", "周六一起吃饭吗，我订了七点…", T + 600, muted=False), src="android.app_watch")
    assert b["added"] == 0
    c = put(app, watch_chat("小林", "那就这么定了", T + 900, muted=False), src="android.app_watch")
    assert c["added"] == 1
    # 反过来：副屏先读到、通知后到
    d = put(app, notif("那就这么定了", who="小林", pkg="com.tencent.mobileqq", app_name="QQ", at=T + 1000))
    assert d["added"] == 0


# ---------- 手机读未读的安排 ----------
async def test_plan_rpc(app, clock):
    r = Rpc(app, background=lambda c: None)
    p = await r.call("im_patrol.plan", {})
    assert p["enabled"] and p["interval_s"] == 3600 and "com.tencent.mm" not in p["apps"] and "org.telegram.messenger.web" in p["apps"]
    assert p["lock_fail_backoff_s"] == 7 * 86400
    assert p["wechat"] == {"enabled": True, "idle_s": 300, "need_charging": True, "min_interval_s": 3600, "confirm_backoff_s": 86400}
    assert p["when_locked"] == "auto" and isinstance(p["in_quiet"], bool)
    import pam.initiative.proactive_settings as ps  # 安静时段照读（安静只压通知，用户 11-12）
    orig = ps.in_quiet
    ps.in_quiet = lambda at: True
    try:
        assert (await r.call("im_patrol.plan", {}))["in_quiet"] is False
    finally:
        ps.in_quiet = orig
    app.modules.set("im_patrol", False)
    with pytest.raises(RpcError) as e:
        await r.call("im_patrol.plan", {})
    assert e.value.code == "module_disabled"
