# 聊天通知 / 短信渲染时带 chat 实体（bugs-0.3.9.3 A8）。0.3.9.8 起消息只走事件入口（proactive_events → judge，见 test_proactive_t_cases），
# 旧的「按会话合成触发 → 隐藏投递回合」已删：这里只留渲染，以及观察表里的聊天通知不再另起触发。假模型。
from __future__ import annotations

import json
import time

from test_proactive_pipeline import _companion_defaults, _restore_design_state, policy  # noqa: F401
from test_proactive_triggers import obs

from pam.ingest.android import render

BASE = "[quiet_hours]\nenabled = false\n\n[triggers]\ndebounce_seconds = -1\n"
WX = {"key": "0|com.tencent.mm|1", "package": "com.tencent.mm", "app_name": "微信", "title": "小林", "conversation": "小林", "posted_at": "2026-11-11T01:30:00+08:00",
      "messages": [{"sender": "小林", "text": "11 月 21 号周五下午来杭州，22 号中午吃饭，晚上回"}, {"sender": "我", "text": "行"}], "text": "行"}


def _ents(ob: dict) -> list[dict]:
    return ob["entities"]


def _chat_obs(app, oid: str, item: dict, created_at: float | None = None) -> None:
    ob = render("notifications", item)
    obs(app, oid, "android.notifications", "notification", ob["text"], entities=json.dumps(ob["entities"], ensure_ascii=False), created_at=created_at)


def test_render_marks_chat_notifications_and_contact_sms():
    ents = _ents(render("notifications", WX))
    assert {"type": "chat", "value": "小林"} in ents
    assert {"type": "person", "value": "小林", "role": "sender"} in ents and {"type": "person", "value": "我", "role": "sender"} in ents
    lark = {"package": "com.ss.android.lark", "app_name": "飞书", "title": "王工", "text": "下周三去苏州客户那边开会，要不要一起", "conversation": "王工"}
    assert {"type": "chat", "value": "王工"} in _ents(render("notifications", lark))
    shop = {"package": "com.xunmeng.pinduoduo", "app_name": "拼多多", "title": "限时秒杀", "text": "你关注的商品降价了"}
    assert not any(e["type"] == "chat" for e in _ents(render("notifications", shop)))
    sysui = {"package": "com.android.systemui", "app_name": "系统界面", "title": "x", "messages": [{"sender": "a", "text": "b"}], "text": "b"}
    assert render("notifications", sysui) is None  # 系统界面通知在事件入口就不落库
    ongoing = {**WX, "ongoing": True}
    assert not any(e["type"] == "chat" for e in (render("notifications", ongoing) or {}).get("entities", []))
    sms = render("sms", {"contact_name": "妈妈", "address": "138", "body": "周末回家吃饭吗", "message_id": "1"})
    assert {"type": "chat", "value": "妈妈"} in sms["entities"]
    bank = render("sms", {"address": "95588", "body": "您的账户支出 100 元", "message_id": "2"})
    assert not any(e["type"] == "chat" for e in bank["entities"])
    mine = render("sms", {"contact_name": "妈妈", "address": "138", "body": "好", "direction": "out", "message_id": "3"})
    assert not any(e["type"] == "chat" for e in mine["entities"])


async def test_backfilled_old_messages_do_not_trigger(app, fake_llm):
    policy(app, BASE)
    app.proactive._executor = None
    ob = render("notifications", WX)
    obs(app, "obs_old", "android.notifications", "notification", ob["text"], observed_at=time.time() - 3 * 86400,
        entities=json.dumps(ob["entities"], ensure_ascii=False))
    res = await app.proactive.tick()
    assert res["collected"] == 0 and not fake_llm.calls


async def test_chat_observation_does_not_start_a_separate_trigger(app, fake_llm):
    """消息由事件入口判（event.in → kind=event），观察表里的同一条不再另起消息触发，免得同一条消息判两遍。"""
    policy(app, BASE)
    app.proactive._executor = None
    _chat_obs(app, "obs_m1", WX)
    res = await app.proactive.tick()
    assert res["collected"] == 0 and not app.db.all("SELECT 1 FROM proactive_triggers WHERE subtype='message'")
