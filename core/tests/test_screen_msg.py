# 读屏读到的新消息（docs/design/screen-msg.md）：手机一次读屏报一条（摘要 + 列表结构事实 + 新多出来的行 + 识字），Core 定哪些行算消息，
# 拆成和通知一样的消息事件：同一个会话和通知归同一个触发、通知里见过的同一句只入库一次，他自己发的不触发，看不出谁发的不替它安发言人，
# 并排格子、没到底、没标题的列表不算；旧端直接报的 kind=chat 照收。
# 用例数据是编的占位人名和话；不调模型。
from __future__ import annotations

import json
import time

from test_proactive_event_chain import Conn, notif, phone, publish  # noqa: F401
from test_proactive_pipeline import _companion_defaults, _restore_design_state  # noqa: F401

from pam.ingest.android import render, screen_chat_item
from pam.ingest.screen import PLAN, expand, plan
from pam.initiative.proactive_events import event_fields
from pam.entry.rpc import Rpc


def chat(text, conv="小周", side="in", sender=None, group=False, pkg="com.tencent.mm", app_name="微信", both=True, before=(), at=None):
    return {"kind": "chat", "ts_ms": int((at or time.time()) * 1000), "package": pkg, "app": app_name, "conversation": conv, "group": group,
            "both_sides": both, "side": side, "sender": sender, "text": text, "before": list(before)}


async def screen(app, *items):
    return await Rpc(app, background=lambda c: None).call("device.data.publish", {"device_id": "phone-1", "source": "screen", "items": list(items)}, Conn())


def triggers(app):
    return app.db.all("SELECT * FROM proactive_triggers WHERE kind='event' ORDER BY created_at")


def screen_msgs(app):
    return app.db.all("SELECT * FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE source='android.screen' AND event_class IS NOT NULL AND event_class!='other' ORDER BY created_at")


def test_render_fields_like_a_notification():
    ob = render("screen", chat("明天下午三点见", before=[{"side": "out", "text": "几点合适"}]))
    ev = ob["event"]
    assert ob["kind"] == "screen" and ob["text"] == "读屏 微信 · 小周：明天下午三点见"
    assert (ev["cls"], ev["conversation"], ev["actor"], ev["body"], ev["direction"]) == ("message", "小周", "小周", "明天下午三点见", "in")
    assert ev["context"] == ["我：几点合适"] and "side" not in ev
    assert {"type": "chat", "value": "小周"} in ob["entities"] and {"type": "person", "value": "小周", "role": "sender"} in ob["entities"]
    # 群里：发言人是气泡上方那行名字，会话是群名
    g = render("screen", chat("我带投影仪", conv="周末读书会", sender="阿林", group=True))["event"]
    assert (g["conversation"], g["actor"], g["group"]) == ("周末读书会", "阿林", True)
    # 他自己发的：方向 out，发言人记「我」
    o = render("screen", chat("好的", side="out"))["event"]
    assert (o["direction"], o["actor"]) == ("out", "我")
    # 空正文、没会话名的不进
    assert screen_chat_item(chat("")) is None and screen_chat_item(chat("在吗", conv="")) is None
    # 旧的整屏摘要照旧（没有 event）
    assert "event" not in render("screen", {"ts_ms": 1, "package": "com.example.reader", "summary": "[screen] 阅读", "digest": "sha1:x"})


def test_unknown_side_hands_screen_facts_to_judge():
    ev = render("screen", chat("收到", side="unknown", before=[{"side": "in", "text": "文件发你了"}, {"side": "unknown", "text": "看一下"}]))["event"]
    assert ev["actor"] == "" and ev["side"] == "unknown" and ev["direction"] == "in"
    assert ev["context"][:2] == ["小周：文件发你了", "（看不出是谁）：看一下"] and "看不出是对方还是他自己" in ev["context"][-1]
    f = event_fields({**ev, "obs_id": "obs_x", "source": "android.screen"})
    assert f["line"] == "收到" and f["origin"] == "event:com.tencent.mm:小周"
    assert f["detail"].split("\n")[1].startswith("- （这句是读屏读到的")


def test_one_sided_other_app_is_not_a_message():
    ev = render("screen", chat("这个好看", pkg="com.example.video", app_name="某视频", both=False))["event"]
    assert ev["cls"] == "notice"
    assert render("screen", chat("周五交稿", pkg="com.example.chat", app_name="某聊天", both=True))["event"]["cls"] == "message"


async def test_screen_message_joins_notification_trigger_and_dedups(phone):  # noqa: F811
    app = phone
    t = time.time()
    await publish(app, notif("周六去爬山吗", who="小周", posted=t - 60))
    trs = triggers(app)
    assert len(trs) == 1
    # 他点开会话、停在那一页：通知里那句又出现在屏上（不再入库），对方接着说的一句只有读屏看到
    await screen(app, chat("周六去爬山吗", at=t - 30), chat("早上七点出发", at=t - 10))
    rows = screen_msgs(app)
    assert [json.loads(r["event"])["body"] for r in rows] == ["早上七点出发"]
    trs = triggers(app)
    assert len(trs) == 1  # 同一个会话还没判：并进同一个触发
    p = json.loads(trs[0]["payload"])
    assert p["count"] == 2 and "早上七点出发" in trs[0]["detail"] and "周六去爬山吗" in trs[0]["detail"]
    # 他自己在屏上回了一句：入库，但不触发
    await screen(app, chat("行", side="out", at=t))
    assert len(screen_msgs(app)) == 2 and json.loads(triggers(app)[0]["payload"])["count"] == 2


async def test_group_notification_with_sender_in_body_dedups(phone):  # noqa: F811
    app = phone
    t = time.time()
    # 不带发言人列表的群通知：标题是群名，正文是「发言人: 话」（前面还可能带条数）
    n = notif("[2条]阿林: 我带投影仪", who="周末读书会", posted=t - 60, messages=[], is_group=True)
    await publish(app, n)
    await screen(app, chat("我带投影仪", conv="周末读书会", sender="阿林", group=True, at=t - 5))
    assert screen_msgs(app) == []


def read(added, title="小周", pkg="com.tencent.mm", app_name="微信", both=True, grid=False, bottom=True, before=(), src="tree", ocr=None, at=None, digest="sha1:a"):
    lst = {"title": title, "group": False, "both_sides": both, "side_by_side": grid, "at_bottom": bottom, "from": src, "rows": 9,
           "added": [{"side": s, "sender": None, "text": t, "media": t == ""} for s, t in added], "before": [{"side": s, "text": t} for s, t in before]}
    return {"ts_ms": int((at or time.time()) * 1000), "package": pkg, "app": app_name, "title": None, "summary": f"[screen] {app_name}", "nodes": 30,
            "redacted": 0, "digest": digest, "read_ms": 12, "list": lst, **({"ocr": ocr, "ocr_ms": 80} if ocr else {})}


def test_expand_keeps_facts_and_picks_message_rows():
    out = expand(read([("center", "下午 3:20"), ("in", "周六去爬山吗"), ("in", ""), ("out", "好啊")], before=[("in", "在吗")]))
    assert out[0]["list"]["rows"] == 9  # 原条照留（摘要）
    rows = out[1:]
    assert [(r["side"], r["text"]) for r in rows] == [("in", "周六去爬山吗"), ("out", "好啊")]  # 时间行、读不出内容的图片行不拆
    assert [b["text"] for b in rows[1]["before"]] == ["在吗", "下午 3:20", "周六去爬山吗", ""]  # 上文带前面的行（渲染时去掉 center、空的）
    ev = render("screen", rows[1])["event"]
    assert ev["direction"] == "out" and ev["context"] == ["小周：在吗", "小周：周六去爬山吗"]
    # 不算消息的列表只留摘要
    assert len(expand(read([("in", "这个好看")], pkg="com.example.video", both=False))) == 1
    assert len(expand(read([("in", "左"), ("out", "右")], pkg="com.example.shop", grid=True))) == 1
    assert len(expand(read([("in", "旧的")], bottom=False))) == 1
    assert len(expand(read([("in", "没标题")], title=None))) == 1
    # 别的 App 里两边都有气泡的（客服之类）算
    assert len(expand(read([("in", "您好")], pkg="com.example.shop"))) == 2
    # 识字读到的标上，渲染时提醒可能有错字
    o = expand(read([("in", "明天见")], src="ocr"))[1]
    assert o["ocr"] is True and "错字" in render("screen", o)["event"]["context"][-1]
    # 旧端的 kind=chat 原样
    c = chat("在吗")
    assert expand(c) == [c]


def test_summary_carries_ocr_text_and_dedups_on_it():
    a = render("screen", read([], ocr="第一屏的字"))
    b = render("screen", read([], ocr="第二屏的字"))
    assert "[截图识字]\n第一屏的字" in a["text"] and "event" not in a
    assert a["dedup_key"] != b["dedup_key"]
    assert render("screen", read([]))["dedup_key"] == "screen:com.tencent.mm:sha1:a"


def test_plan_defaults_and_rpc():
    assert plan() == PLAN


async def test_screen_plan_rpc(phone):  # noqa: F811
    r = await Rpc(phone, background=lambda c: None).call("screen.plan", {}, Conn())
    assert r == PLAN


async def test_one_read_per_screen_goes_through_the_chain(phone):  # noqa: F811
    app = phone
    t = time.time()
    await publish(app, notif("周六去爬山吗", who="小周", posted=t - 60))
    await screen(app, read([("in", "周六去爬山吗"), ("in", "早上七点出发")], at=t - 10))
    assert [json.loads(r["event"])["body"] for r in screen_msgs(app)] == ["早上七点出发"]
    trs = triggers(app)
    assert len(trs) == 1 and json.loads(trs[0]["payload"])["count"] == 2
    # 摘要那条也记了
    assert app.db.one("SELECT COUNT(*) n FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE source='android.screen' AND text LIKE '[screen]%'")["n"] == 1
