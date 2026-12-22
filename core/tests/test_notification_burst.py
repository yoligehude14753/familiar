# 手机端改成同一会话通知的每一版都报（NotificationsWatcher.queue）之后，Core 这边：连发的几句都入库、并成一个主动触发；
# 同一版重报、带着旧消息的新一版都不多入库、不多触发。
from __future__ import annotations

import json

from test_proactive_event_chain import notif, phone, publish  # noqa: F401
from test_proactive_pipeline import _companion_defaults, _restore_design_state  # noqa: F401


def _obs(app):
    return [r["text"] for r in app.db.all("SELECT text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE source='android.notifications' ORDER BY o.rowid")]


def _trigger(app):
    [t] = app.db.all("SELECT * FROM proactive_triggers WHERE kind='event'")
    return t


async def test_burst_on_one_conversation_keeps_both_lines_and_one_trigger(phone):
    app = phone
    await publish(app, notif(text="看这个", messages=[]), notif(text="[2条]LL: [图片]", messages=[]))
    obs = _obs(app)
    assert len(obs) == 2 and "看这个" in obs[0] and "[图片]" in obs[1]
    t = _trigger(app)
    assert json.loads(t["payload"])["count"] == 2 and "看这个" in t["detail"]

    await publish(app, notif(text="[2条]LL: [图片]", messages=[]))  # 同一版又报一次（通知重发 / 对账）
    assert len(_obs(app)) == 2 and json.loads(_trigger(app)["payload"])["count"] == 2


async def test_update_carrying_old_messages_adds_only_the_new_one(phone):
    app = phone
    await publish(app, notif(text="在吗"))
    await publish(app, notif(text="晚上吃什么", messages=[{"sender": "LL", "text": "在吗"}, {"sender": "LL", "text": "晚上吃什么"}]))
    assert len(_obs(app)) == 2
    assert json.loads(_trigger(app)["payload"])["count"] == 2
