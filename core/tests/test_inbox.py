# 事件入口（pam/ingest/inbox.py）：通知归一（A9 叠字、系统界面空通知）、分类、语义去重、event.in 广播、重放、注入。
# 跑：uv run pytest tests/test_inbox.py
from pam.ingest.inbox import EVENT_IN, notification_event


def notif(**kw):
    base = {"key": "0|com.tencent.mm|1", "package": "com.tencent.mm", "app_name": "微信", "title": "LL", "text": "家里水快喝完了，是不是要买水了",
            "conversation": "LL", "is_group": False, "messages": [{"sender": "LL", "text": "家里水快喝完了，是不是要买水了"}],
            "category": "msg", "ongoing": False, "posted_at": "2026-11-11T01:07:06+08:00", "actions": [], "can_reply": True}
    return {**base, **kw}


def test_messaging_text_not_doubled():
    # 0.3.9.3 A9：adb 注入的 messaging 通知入库成「通知 Shell · LL：LL · LL：LL：家里水快喝完了…」
    ev = notification_event(notif(package="com.android.shell", app_name="Shell", title="LL · LL",
                                  messages=[{"sender": "LL", "text": "LL:家里水快喝完了，是不是要买水了"}]))
    assert ev["text"] == "通知 Shell · LL：家里水快喝完了，是不是要买水了"
    assert (ev["cls"], ev["actor"], ev["conversation"], ev["body"]) == ("message", "LL", "LL", "家里水快喝完了，是不是要买水了")


def test_group_shows_group_and_sender():
    ev = notification_event(notif(title="家人群", conversation="家人群", is_group=True, messages=[{"sender": "妈", "text": "周末回来吃饭吗"}]))
    assert ev["text"] == "通知 微信 · 家人群：妈：周末回来吃饭吗"
    assert ev["group"] and ev["actor"] == "妈" and ev["conversation"] == "家人群"


def test_earlier_lines_of_same_notification_kept_as_context():
    # T3：朋友约出行、他回「行」——只留最后一句判不出他答应了什么，前几句带发言人放进 context
    ev = notification_event(notif(title="小林", conversation="小林", text="行", messages=[
        {"sender": "小林", "text": "11月21号周五下午来杭州吧，22号中午一起吃饭，晚上回"}, {"sender": "我", "text": "行"}]))
    assert (ev["actor"], ev["body"]) == ("我", "行") and ev["context"] == ["小林：11月21号周五下午来杭州吧，22号中午一起吃饭，晚上回"]
    assert "context" not in notification_event(notif())  # 只有一句时不带


def test_plain_notification_title_is_actor_and_prefix_stripped():
    ev = notification_event(notif(messages=[], title="张三", conversation="", text="张三: 明天几点到？"))
    assert ev["text"] == "通知 微信 · 张三：明天几点到？" and ev["cls"] == "message"


def test_system_ui_and_empty_and_ongoing_are_dropped():
    assert notification_event(notif(package="com.android.systemui", app_name="系统界面", title="", text="", messages=[])) is None
    assert notification_event(notif(package="com.foo", app_name="Foo", title="Foo", text="", messages=[])) is None
    assert notification_event(notif(ongoing=True)) is None
    assert notification_event(notif(package="com.foo", category="progress")) is None


def test_order_notification_classified():
    ev = notification_event(notif(package="com.sankuai.meituan", app_name="美团", title="订单已送达", text="您的桶装水订单已送达", messages=[], conversation=""))
    assert ev["cls"] == "order"


async def test_store_dedups_same_sentence_within_bucket_and_emits_once(app):
    app.modules.set("phone", True)
    seen = []
    app.bus.observe(lambda e: e.get("event") == EVENT_IN and seen.append(e["payload"]))
    a = app.inbox.inject("android.notifications", notif())
    # 同一句通知更新（换了 key / posted_at 但在同一个 10 分钟内）：不算新事件
    b = app.inbox.inject("android.notifications", notif(key="0|com.tencent.mm|2", posted_at="2026-11-11T01:07:40+08:00"))
    # 系统界面空通知：不入库
    c = app.inbox.inject("android.notifications", notif(package="com.android.systemui", app_name="系统界面", title="", text="", messages=[]))
    assert (a["added"], b["added"], c["added"]) == (1, 0, 0)
    assert len(seen) == 1 and seen[0]["cls"] == "message" and seen[0]["actor"] == "LL" and not seen[0]["replay"]
    row = app.db.one("SELECT * FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE id=?", (a["obs_id"],))
    assert row["event_class"] == "message" and row["text"] == "通知 微信 · LL：家里水快喝完了，是不是要买水了"
    # 隔了更久再说同一句：新事件（T2-6「LL 再发同一句」要能进来）
    d = app.inbox.inject("android.notifications", notif(posted_at="2026-11-12T09:00:00+08:00"))
    assert d["added"] == 1


async def test_replay_reemits_existing_observation(app):
    app.modules.set("phone", True)
    a = app.inbox.inject("android.notifications", notif())
    seen = []
    app.inbox.on(seen.append)
    ev = app.inbox.replay(a["obs_id"])
    assert ev["replay"] and seen and seen[0]["obs_id"] == a["obs_id"] and seen[0]["replay"]
