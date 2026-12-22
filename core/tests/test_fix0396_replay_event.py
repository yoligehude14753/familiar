# 0.3.9.6 真机实测 proactive.replay {observation_id, kind:"event"} 暴露的两个缺口（线上 Core 0.3.9.7，微信通知「LL：这个周末去杭州吧…」）：
# ① 事件类 dry_run 报 'NoneType' object is not subscriptable（当时的事件判断不认 dry_run，拿没落库的 dry:… 触发去入队）；
# ② 按 observation_id 重放通知走通用分支，origin 记成 ingest:android.notifications、payload 没有会话 / 发言人 / 正文 / App。
# 0.3.9.8 起事件和其他几类同走一步 proactive/judge（exit=one_step 交差一步的出口）；规则不变：dry_run 只判不写、重放不被同主题去重吞掉。
# 假模型；夹具借 test_proactive_event_chain（真上报路径）和 test_proactive_triggers（直接插一行旧格式观察）。
from __future__ import annotations

import json
import time

from conftest import finish, step_of
from test_proactive_event_chain import chain, notif, phone, publish  # noqa: F401
from test_proactive_pipeline import _companion_defaults, _restore_design_state  # noqa: F401
from test_proactive_triggers import obs, recognises, work_rows

from pam.ingest import inbox
from pam.entry.rpc import Rpc

HZ = "这个周末去杭州吧，周五下班出发，周日回来"
OLD = f"通知 微信 · LL：{HZ}"  # 事件入口上线前入库的旧行：只有 text，event / event_class 列为空


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def counts(app) -> dict:
    return {t: app.db.one(f"SELECT COUNT(*) AS n FROM {t}")["n"] for t in ("proactive_triggers", "proactive_work", "proactive_log", "proactive_exits")}


def hangzhou(seen: dict, worth=True):
    base = chain(seen)

    def r(m, role, tools):
        if step_of(m) == "proactive/judge":
            seen.setdefault("event", []).append(m[0]["content"])
            if not worth:
                return finish(exit="quiet", reason="寒暄", topic="闲聊")
            return finish(exit="one_step", reason="LL 约他周末去杭州", topic="周末去杭州", seen=f"LL：{HZ}", plan="LL 约你这个周末去杭州，要我看看周五晚上的高铁吗？",
                          button="帮我看车次", no="不用了", do="查周五晚上去杭州的高铁", research="", claim_ids=[], standing="agreed", when="周五")
        return base(m, role, tools)
    return r


def test_parse_notification_text_mirrors_notification_event():
    ev = inbox.notification_event(notif(text=HZ))
    assert ev["text"] == OLD
    assert inbox.parse_notification_text(ev["text"]) == {"app": "微信", "conversation": "LL", "actor": "LL", "body": HZ, "group": False, "direction": "in"}
    g = inbox.notification_event(notif(text="周五见", who="阿杰", conversation="杭州小分队", is_group=True,
                                       messages=[{"sender": "LL", "text": HZ}, {"sender": "阿杰", "text": "周五见"}]))
    assert g["text"] == f"通知 微信 · 杭州小分队：LL：{HZ}\n阿杰：周五见"
    p = inbox.parse_notification_text(g["text"])
    assert (p["conversation"], p["actor"], p["body"], p["group"]) == ("杭州小分队", "阿杰", "周五见", True)
    # 头里只有 App、不是这个格式、没有正文：解析不出
    assert [inbox.parse_notification_text(x) for x in ("通知 美团：您的订单已送达", "和蓝湖开会 地点：望京 SOHO", "通知 微信 · LL：", "")] == [None] * 4


async def test_event_dry_run_only_judges_and_writes_nothing(phone, fake_llm):
    app, seen, r = phone, {}, rpc(phone)
    obs(app, "obs_hz", "android.notifications", "notification", OLD)
    fake_llm.responder = hangzhou(seen)
    before = counts(app)
    dry = await r.call("proactive.replay", {"observation_id": "obs_hz", "kind": "event", "dry_run": True})
    assert dry["outcome"] == "worth" and dry["kind"] == "event" and dry["replay_id"] is None and dry["stage"] == "worth_it" and dry["run_id"], dry
    assert dry["topic"] == "周末去杭州" and dry["reason"] == "LL 约他周末去杭州" and dry["priority"] == "high" and "work_id" not in dry and "work" not in dry
    assert dry["exit"] == "one_step" and dry["brief"]["exit"] == "one_step" and dry["brief"]["timely"] is True  # 已约定 + 有日期 → 有时效
    o = dry["brief"]["offer"]
    assert "高铁" in o["text"] and o["yes"] == "帮我看车次" and (o["conversation"], o["actor"], o["app"], o["body"]) == ("LL", "LL", "微信", HZ)
    assert f"LL：{HZ}" in seen["event"][0]
    assert counts(app) == before  # 不记触发、不入队、不落记录
    # 判成不用接：只返回 quiet，同样什么都不写
    fake_llm.responder = hangzhou(seen, worth=False)
    q = await r.call("proactive.replay", {"observation_id": "obs_hz", "kind": "event", "dry_run": True})
    assert q["outcome"] == "quiet" and "寒暄" in q["reason"] and q["stage"] == "worth_it"
    assert counts(app) == before


async def test_replay_old_notification_row_keeps_who_and_where(phone, fake_llm):
    app, seen, r = phone, {}, rpc(phone)
    obs(app, "obs_hz", "android.notifications", "notification", OLD)
    fake_llm.responder = hangzhou(seen)
    tr = app.proactive
    # 旧行不给 kind：照旧如实说不算触发，不硬判
    na = await r.call("proactive.replay", {"observation_id": "obs_hz"})
    assert na["outcome"] == "not_a_trigger" and fake_llm.calls == []
    out = await r.call("proactive.replay", {"observation_id": "obs_hz", "kind": "event"})
    assert out["outcome"] == "enqueued" and out["exit"] == "one_step" and out["kind"] == "event" and out["key"] == "replay:obs:obs_hz#1" \
        and out["stage"] == "worth_it", out
    t = app.db.one("SELECT * FROM proactive_triggers WHERE trigger_id=?", (out["replay_id"],))
    assert t["origin"] == "event:android.notifications:LL" and t["subtype"] == "message" and t["title"] == f"微信 · LL：{HZ}"  # 单聊标题里发言人只写一次（0398 promise-guard）
    assert t["detail"] == f"- LL：{HZ}" and json.loads(t["refs"]) == ["obs:obs_hz"]
    p = json.loads(t["payload"])
    assert {k: p[k] for k in ("obs_id", "cls", "app", "conversation", "actor", "body", "count")} == {
        "obs_id": "obs_hz", "cls": "message", "app": "微信", "conversation": "LL", "actor": "LL", "body": HZ, "count": 1}
    assert p["replay"]["of"] == "obs:obs_hz" and p["replay_of"]["id"] == "obs_hz"
    w = next(x for x in work_rows(app) if x["work_id"] == out["work_id"])
    offer = json.loads(w["brief"])["offer"]
    assert w["origin"] == t["origin"] and (offer["conversation"], offer["actor"], offer["app"], offer["body"], offer["obs_id"]) == ("LL", "LL", "微信", HZ, "obs_hz")
    assert [x["topic"] for x in tr.priors("event", test=True)] == ["周末去杭州"]  # 下一次判看得到这次提过（重放出来的算测试，test=True 才看）
    # 再重放：不看之前提过同主题，另出一张；dedup=true 时模型点名的那一件才作数
    again = await r.call("proactive.replay", {"observation_id": "obs_hz", "kind": "event"})
    assert again["outcome"] == "enqueued" and again["key"] == "replay:obs:obs_hz#2" and again["work_id"] != out["work_id"]
    fake_llm.responder = recognises(app, fake_llm.responder)
    dd = await r.call("proactive.replay", {"observation_id": "obs_hz", "kind": "event", "dedup": True})
    assert dd["outcome"] == "quiet" and "同一件事" in dd["reason"]
    # 订单类关键词的旧行按 order；格式对不上的保持原来的通用分支
    obs(app, "obs_sf", "android.notifications", "notification", "通知 顺丰速运 · 派送提醒：您的快递正在派送")
    obs(app, "obs_raw", "android.notifications", "notification", "一条没有固定格式的旧通知")
    assert tr.replay_source(observation_id="obs_sf", kind="event")["subtype"] == "order"
    raw = tr.replay_source(observation_id="obs_raw", kind="event")
    assert raw["origin"] == "ingest:android.notifications" and raw["subtype"] == "observation" and "conversation" not in raw["payload"]
    # 显式按别的类判：照旧走通用分支
    assert tr.replay_source(observation_id="obs_hz", kind="material")["origin"] == "ingest:android.notifications"


async def test_replay_inbox_notification_without_kind_is_an_event(phone, fake_llm):
    """事件入口归一过的行（event 列有会话 / 包名）：不给 kind 也按事件判，origin 和真实事件的一样。"""
    app, seen, r = phone, {}, rpc(phone)
    fake_llm.responder = hangzhou(seen)
    tr = app.proactive
    await publish(app, notif(text=HZ))  # 自然到的事件（后台 process 判，不是重放）照旧落记录
    res = await tr.run_now()
    assert [x["outcome"] for x in res["results"]] == ["enqueued"]
    oid = app.db.one("SELECT id FROM observations WHERE source='android.notifications'")["id"]
    src = tr.replay_source(observation_id=oid)
    assert src["kind"] == "event" and src["origin"] == "event:com.tencent.mm:LL" and src["key"] == f"obs:{oid}" and "replay" not in src["payload"]
    assert {k: src["payload"][k] for k in ("package", "app", "conversation", "actor", "body", "cls", "can_reply")} == {
        "package": "com.tencent.mm", "app": "微信", "conversation": "LL", "actor": "LL", "body": HZ, "cls": "message", "can_reply": True}
    out = await r.call("proactive.replay", {"observation_id": oid})
    assert out["outcome"] == "enqueued" and out["kind"] == "event"
    t = app.db.one("SELECT origin, status FROM proactive_triggers WHERE trigger_id=?", (out["replay_id"],))
    assert t["origin"] == "event:com.tencent.mm:LL" == app.db.one("SELECT origin FROM proactive_triggers WHERE key=?", (f"ev:{oid}",))["origin"]
