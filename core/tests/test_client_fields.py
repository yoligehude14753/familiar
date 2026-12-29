# M30 Core 给三端补的结构化字段（只加不删）：每个被改的接口 / 事件一条「新字段在、取值在枚举内、旧字段原样还在」的断言。
# 端上显示的句子不在这里：成品句子由模型按界面语言给，没有模型调用的位置只给枚举 / 结构化值（见 proto/CONTRACT.md「端上显示字段」）。
# 跑：REMOTE_HOST=daheng REMOTE_PYTEST_FILES="tests/test_client_fields.py tests/test_engines_platforms.py" bash ops/release/tools/remote_test.sh core
from __future__ import annotations

import json

from pam.model import engines
from test_phone_card import on  # noqa: F401 —— 手机任务卡的夹具（用 conftest 的 app）


def write_log(app, text: str):
    log, _ = engines._install_files(app)
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(engines.RUN_MARK + "2026-11-15 10:00:00 test\n" + text, encoding="utf-8")


# ---------- 1. 安装失败：fail_code / fail_text ----------
def test_install_progress_has_fail_code_and_text(app):
    write_log(app, "STEP:start:model\nFAILURE:" + json.dumps({"step": "model", "class": "disk", "next": "清出磁盘空间后重试"}, ensure_ascii=False)
              + "\nSTEP:fail:model:No space left on device\n")
    p = engines.install_progress(app)
    assert p["fail_code"] == "disk" and p["fail_text"] == "清出磁盘空间后重试"
    assert "class" not in p and "next" not in p and p["error"]  # 旧字段已删（M59）


def test_install_progress_unknown_class_maps_to_unknown_and_success_has_none(app):
    write_log(app, "STEP:start:model\nFAILURE:" + json.dumps({"step": "model", "class": "weird", "next": ""}) + "\nSTEP:fail:model:boom\n")
    p = engines.install_progress(app)
    assert p["fail_code"] == "unknown" and p["fail_text"] is None and p["fail_code"] in engines.FAIL_CODES
    write_log(app, "STEP:start:model\nSTEP:done:model\nSTEP:done:wait\n")
    p = engines.install_progress(app)
    assert p["state"] == "done" and p["fail_code"] is None and p["fail_text"] is None


async def test_install_plan_failure_carries_fail_code(monkeypatch):
    async def fake(model, *, allow_untested, lang):
        assert model is None and allow_untested is False and lang == "zh"
        return {"ok": False, "reason": "磁盘不够", "class": "disk", "next": "清出空间"}
    monkeypatch.setattr(engines, "_install_plan", fake)
    out = await engines.install_plan(None)
    assert out["fail_code"] == "disk" and out["fail_text"] == "清出空间" and "class" not in out and "next" not in out and out["reason"] == "磁盘不够"

    async def ok(model, *, allow_untested, lang):
        assert model is None and allow_untested is False and lang == "zh"
        return {"ok": True, "model": "x"}
    monkeypatch.setattr(engines, "_install_plan", ok)
    assert "fail_code" not in await engines.install_plan(None)


# ---------- 5. 通知内容：notify / notify_text ----------
ACTIONS = {"payment", "module_on", "module_off", "danger", "send_email", "send_sms", "send_call", "send_web", "send_app", "send_local_net", "send_message",
           "exec", "web_fetch", "browser_submit", "browser_upload", "phone_send", "checkout", "login", "other"}
DETAIL_FIELDS = {"device", "command", "app", "intent", "content", "address", "site", "recipient", "party", "subject", "body", "attachments", "merchant",
                 "amount", "summary", "route"}


def test_approval_requested_carries_structured_notify(app):
    from pam.initiative import push

    card = {"kind": "send", "channel": "email", "recipient": "a@b.c", "subject": "周报", "body": "**见附件** [[widget:x]]", "parties": [{"label": "抄送", "value": "d@e.f"}],
            "attachments": [{"name": "w.pdf"}]}
    p = app.bus.emit("approval.requested", {"approval_id": "n1", "status": "pending", "tool": "email.send", "card": card})["payload"]
    n = p["notify"]
    assert n["action"] == "send_email" and n["open_only"] is False and p["push"]["cls"] == "blocked" and p["card"] == card  # 旧字段原样
    assert {d["field"] for d in n["details"]} <= DETAIL_FIELDS
    body = next(d["value"] for d in n["details"] if d["field"] == "body")
    assert "**" not in body and "[[" not in body  # 清掉 markdown 和卡片记号
    assert {"field": "party", "label": "抄送", "value": {"label": "抄送", "value": "d@e.f"}, "line": "抄送：d@e.f"} in n["details"]
    assert n["action_text"] == "发邮件" and n["title"] == "需要你批准：发邮件" and "收件人：a@b.c" in n["body"].split("\n") and "附件：w.pdf" in n["body"]
    from pam.jobs.approval_card import view_extra

    def paid(card):  # 出卡时 sentinel.view 把付款卡的展示字段（含带币种的 amount_text）并进卡里
        return {"payment": True, "card": {**card, **view_extra(card)}}

    pay = push.approval_notify(paid({"kind": "payment", "merchant": "某店", "amount": 12, "amount_minor": 1234, "currency": "CNY"}))
    assert pay["action"] == "payment" and pay["open_only"] is True and {d["field"] for d in pay["details"]} == {"merchant", "amount"}
    assert next(d["line"] for d in pay["details"] if d["field"] == "amount") == "预计总价：¥12.34"  # 金额带币种格式（pay_card.money）
    assert pay["body"].split("\n")[0] == "付款 · 点开核对后再批" and pay["title"] == "需要你批准：付款"
    assert push.approval_notify(paid({"kind": "payment", "amount_minor": 500, "currency": "USD"}), "en")["body"].endswith("Estimated total: $5.00")
    dg = push.approval_notify({"card": {"kind": "danger", "device_display": "mac", "command": "rm -rf x\ny"}})
    assert dg["details"][1]["field"] == "command" and dg["details"][1]["value"] == "rm -rf x" and dg["body"].endswith("点开看完整命令后再批")
    mod = push.approval_notify({"card": {"kind": "module", "name": "日记", "on": True}})  # 模块卡带模块名
    assert mod["action"] == "module_on" and mod["action_text"] == "打开「日记」" and mod["details"][0]["field"] == "module" and mod["details"][0]["value"] == "日记"
    assert mod["body"] == "点开查看详情" and push.approval_notify({"card": {"kind": "module", "name": "日记"}}, "en")["action_text"] == "Turn off “日记”"
    for tool, want in (("web_fetch", "web_fetch"), ("nope", "other")):
        assert push.approval_notify({"tool": tool, "card": {}})["action"] in ACTIONS and push.approval_notify({"tool": tool, "card": {}})["action"] == want


def test_login_requested_has_no_notify_left_and_bot_message_notify(app):
    p = app.bus.emit("login.requested", {"request_id": "r9", "display_name": "我的手机", "route": "lan"})["payload"]
    assert "push" not in p or p["push"] is None, "login.requested 不再往站外推"
    assert "notify" not in p, "登录请求的通知模板（login_notify）已经删掉"
    m = app.bus.emit("bot_message", {"session_id": "main", "message_id": "mx", "preview": "**提醒**：喝水 [[widget:a]]"})["payload"]
    assert m["notify_body"] == "提醒：喝水" and m["preview"].startswith("**")  # 没有 notify_body 时补一份清过的，preview 原样
    m2 = app.bus.emit("bot_message", {"session_id": "main", "message_id": "my", "preview": "x", "notify_body": "已有的"})["payload"]
    assert m2["notify_body"] == "已有的"
    assert "notify_text" not in m and m["notify_body"] == "提醒：喝水" and m2["notify_body"] == "已有的"  # 通知正文的成品（端上直接显示）


def test_notify_body_by_kind():
    from pam.chat.presentations import notify_body, notify_kind

    assert notify_kind("reply", None) == "reply" and notify_kind("task", None) == "result" and notify_kind("task", "reminder") == "reminder"
    long = "第一句。" + "**重点**内容 art_0123abcdef " * 20
    assert notify_body("reply", "", long).count("**") == 0 and "art_0123abcdef" not in notify_body("reply", "", long)
    assert notify_body("reminder", "提醒：喝水", "") == "喝水"
    assert notify_body("result", "第一句。", "第一句。后面还有很多") == "第一句。后面还有很多"  # notify_text 只是开头一句：用整条
    assert notify_body("result", "另写的摘要", "完全不同的正文") == "另写的摘要"
    assert notify_body("result", "", "只有正文") == "只有正文"


async def test_sentinel_view_carries_notify(app):
    from pam.tasking.sentinel import Sentinel

    s = Sentinel(app.db, app.bus)
    row = {"approval_id": "v1", "tool": "email.send", "payload": "{}", "card": json.dumps({"kind": "send", "channel": "sms", "recipient": "138", "body": "hi"}), "status": "pending",
           "scope": "{}", "created_at": 1.0}
    v = s.view(row)
    assert v["notify"]["action"] == "send_sms" and v["card"]["body"] == "hi" and "grant_options" not in v


# ---------- 6. 表情回应：reaction_summary ----------
TONE_SET = {"red", "yellow", "blue", "accent"}


async def test_reaction_summary_on_react_event_and_history(app):
    from pam.store.events import MESSAGE_REACTION
    from pam.turn.reactions import summary, tone
    from pam.entry.rpc import Rpc
    from test_reactions import evs, seed

    assert summary([]) == {"user": None, "assistant": None}
    assert tone("❤") == "red" and tone("👍") == "yellow" and tone("😢") == "blue" and tone("🌈") == "accent"
    assert summary([{"by": "assistant", "emoji": "🙏"}, {"by": "user", "emoji": "❤️"}]) == {"user": "❤️", "assistant": "🙏"}
    _, m1 = seed(app, ("user", "提醒我交房租"), ("assistant", "好"))
    r, s0 = Rpc(app, lambda c: None), app.bus.last_seq()
    out = await r.call("messages.react", {"message_id": m1, "emoji": "❤️"})
    assert out["reactions"] == [{"by": "user", "emoji": "❤️", "tone": "red"}] and out["reaction_summary"]["user"] == "❤️" and "user_tone" not in out["reaction_summary"]
    ev = evs(app, s0, MESSAGE_REACTION)
    assert ev[0]["reactions"] == [{"by": "user", "emoji": "❤️", "tone": "red"}] and ev[0]["reaction_summary"] == {"user": "❤️", "assistant": None}
    h = await r.call("chat.history", {})
    mine = next(m for m in h["messages"] if m["message_id"] == m1)
    assert mine["reactions"] == [{"by": "user", "emoji": "❤️", "tone": "red"}] and mine["reaction_summary"]["assistant"] is None
    plain = next(m for m in h["messages"] if m["role"] == "user")
    assert plain["reaction_summary"] == {"user": None, "assistant": None}


# ---------- 7. 手机任务卡：task_state 等 ----------
VOCAB = {"queued", "starting", "running", "parked", "waiting_compute", "paused", "awaiting_user", "orphaned", "succeeded", "failed", "cancelled", "expired", "merged"}


async def test_phone_card_display_fields(on):  # noqa: F811
    from pam.phone import phone_card
    from test_phone_card import mk

    run = mk()
    c = phone_card.view(on, run)
    assert c["state"] == "working" and c["title"] and c["steps"] == [] and c["started_ms"]  # 旧字段原样
    assert c["task_state"] == "running" and c["ended"] is False and c["shows_screen"] is True and c["outcome_kind"] is None and c["steps_total"] == 0
    assert c["elapsed_ms"] >= 0 and c["task_state"] in VOCAB
    run.held = "paused"
    assert phone_card.view(on, run)["task_state"] == "paused"


def test_phone_card_display_enums():
    from pam.phone import phone_card

    d = phone_card.display
    base = {"started_ms": 1000, "steps": [{"n": 0, "text": "a"}, {"n": 1, "text": "你说", "kind": "steer"}]}
    assert d({**base, "state": "queued"}, 5000)["task_state"] == "queued" and d({**base, "state": "queued"}, 5000)["shows_screen"] is False
    for st in ("choose", "approve", "hands_on"):
        assert d({**base, "state": st}, 5000)["task_state"] == "awaiting_user"
    x = d({**base, "state": "done", "ended_ms": 4000}, 9999)
    assert x == {"task_state": "succeeded", "ended": True, "elapsed_ms": 3000, "shows_screen": False, "outcome_kind": None, "steps_total": 1}
    for o, kind, ts in (("stopped", "stopped", "cancelled"), ("interrupted", "interrupted", "cancelled"), ("uncertain", "uncertain", "failed"),
                        (None, "failed", "failed"), ("whatever", "failed", "failed")):
        r = d({**base, "state": "not_done", "outcome": o, "ended_ms": 2000}, 9999)
        assert r["outcome_kind"] == kind and r["task_state"] == ts and r["ended"] is True and r["task_state"] in VOCAB
    assert "steered" not in str(d({**base, "state": "working"}, 5000))  # 不新增 steered 状态
    row = {"status": "interrupted", "outcome": "interrupted", "ended_at": 3.0}
    e = phone_card.ended_row({**base, "state": "working", "run_id": "r"}, row)
    assert e["state"] == "not_done" and e["task_state"] == "cancelled" and e["outcome_kind"] == "interrupted" and e["ended"] is True


# ---------- 8. 目标 loop：loop.display ----------
def test_loop_display_states_and_next_time():
    from datetime import datetime, timezone, timedelta

    from pam.tasking import loop_display as ld

    tz = timezone(timedelta(hours=8))
    now = int(datetime(2026, 11, 17, 10, 0, tzinfo=tz).timestamp() * 1000)
    at = lambda h, days=0: int((datetime(2026, 11, 17, h, 30, tzinfo=tz) + timedelta(days=days)).timestamp() * 1000)  # noqa: E731
    base = {"status": "active", "running": False, "held": None, "bg_paused": False, "waiting_for": None, "next_run_at": None, "reason": None, "last_step": None}
    d = ld.display({**base, "next_run_at": at(14)}, tz, now)
    assert d["state"] == "scheduled" and d["tone"] == "ok" and d["can_run_now"] and not d["can_resume"] and d["on"] is True
    assert d["next"] == {"at_ms": at(14), "local_date": "2026-11-17", "local_time": "14:30", "day": "today", "due": False}
    assert ld.display({**base, "next_run_at": at(9, 1)}, tz, now)["next"]["day"] == "tomorrow"
    assert ld.display({**base, "next_run_at": at(9, 5)}, tz, now)["next"]["day"] == "later"
    due = ld.display({**base, "next_run_at": at(9)}, tz, now)
    assert due["state"] == "due" and due["next"]["due"] is True
    assert ld.display({**base, "running": True, "next_run_at": at(14)}, tz, now)["state"] == "running"
    assert ld.display({**base, "running": True, "bg_paused": True}, tz, now)["state"] == "bg_held"
    assert ld.display({**base, "held": "spend"}, tz, now)["state"] == "spend_held"
    assert ld.display({**base, "waiting_for": "new_data"}, tz, now)["state"] == "waiting_new_data" and ld.display(base, tz, now)["state"] == "active"
    for st, tone, resume in (("paused", "none", True), ("stalled", "warn", True), ("failing", "bad", True)):
        x = ld.display({**base, "status": st, "next_run_at": at(14)}, tz, now)
        assert (x["state"], x["tone"], x["can_resume"], x["can_run_now"], x["next"]) == (st, tone, resume, False, None)
    for reason, want in (("done", "done"), ("deadline", "deadline"), ("goal_done", "goal_done"), ("user", "stopped"), (None, "stopped")):
        f = ld.display({**base, "status": "finished", "reason": reason}, tz, now)
        assert f["on"] is False and f["state"] == "off" and f["finish"] == want and want in ld.FINISH
    f = ld.display({**base, "status": "finished", "reason": "last_step", "last_step": {"state": "waiting"}}, tz, now)
    assert f["finish"] == "last_step_waiting" and f["waiting_you"] is True
    for x in (d, due, f):
        assert x["state"] in ld.STATES and x["tone"] in ld.TONES


async def test_goals_get_and_list_carry_loop_display(app):
    from pam.entry.rpc import Rpc

    r = Rpc(app, lambda c: None)
    g = app.goals.create("盯快递到签收", "猫抓板那单")
    gid = g["goal_id"]
    assert (await r.call("goals.get", {"goal_id": gid}))["goals"][0]["loop"] is None
    d = (await r.call("goals.loop.update", {"goal_id": gid, "op": "start", "done_when": "物流显示已签收", "every": "interval@2h"}))["goals"][0]
    got = (await r.call("goals.get", {"goal_id": gid}))["goals"][0]["loop"]
    assert got["status"] == "active" and got["done_when"] == "物流显示已签收" and got["next_run_at"] > 1e12  # 旧字段原样
    assert d["loop"]["display"]["state"] in ("scheduled", "due") and got["display"]["next"]["at_ms"] == got["next_run_at"]
    assert got["display"]["next"]["local_time"] and got["display"]["can_run_now"] is True
    listed = next(x for x in (await r.call("goals.list", {}))["goals"] if x["goal_id"] == gid)
    assert listed["loop"]["display"] == got["display"]
    p = (await r.call("goals.loop.update", {"goal_id": gid, "op": "pause"}))["goals"][0]["loop"]
    assert p["display"]["state"] == "paused" and p["display"]["can_resume"] is True and p["display"]["next"] is None
    s = (await r.call("goals.loop.update", {"goal_id": gid, "op": "stop"}))["goals"][0]["loop"]
    assert s["display"]["on"] is False and s["display"]["finish"] == "stopped"


# ---------- 10. 动态卡与日记卡：source_names / days / diary.card ----------
def test_feed_source_names_and_unit_out():
    from pam.feeds.feed_card import source_names
    from pam.feeds.feed_stream import unit_out

    srcs = [{"title": "标题一", "url": "https://www.example.com/a?x=1"}, {"title": "again", "url": "https://example.com/b"}, {"title": "没有网址的来源名字特别特别特别长长长长", "url": ""},
            {"title": "", "url": ""}]
    assert source_names(srcs) == ["example.com", "没有网址的来源名字特别特别特别…"] and source_names(None) == []
    u = {"unit_id": "unit_1", "title": "t", "body_md": "全文。", "summary": "一句结论", "points": "[]", "kicker": "出行", "beat": "b", "stake_type": None, "act_by": None,
         "sources": srcs[:2], "why_did_i_see_this": "w", "verify_hint": "", "reaction": None, "seen_at": None}
    o = unit_out(u)
    assert o["source_names"] == ["example.com"] and o["sources"] == [{"title": "标题一", "url": "https://www.example.com/a?x=1"}, {"title": "again", "url": "https://example.com/b"}]
    assert o["summary"] == "一句结论" and o["layer"] == "card" and o["tags"] == ["出行"] and o["body"] == "全文。"  # 旧字段原样


async def test_feed_list_groups_editions_by_day(app, monkeypatch):
    from pam.entry.rpc import Rpc

    eds = [{"edition_id": "e1", "kind": "morning", "day": "2026-11-16", "units": []}, {"edition_id": "e2", "kind": "evening", "day": "2026-11-17", "units": []},
           {"edition_id": "e3", "kind": "morning", "day": "2026-11-17", "units": []}]
    monkeypatch.setattr(app.feed, "show", lambda days=3: eds)
    monkeypatch.setattr(app.feed, "auto_start", lambda bg: False)
    out = await Rpc(app, lambda c: None).call("feed.list", {})
    assert [e["edition_id"] for e in out["editions"]] == ["e1", "e2", "e3"] and out["generating"] is False  # 旧字段原样
    assert out["days"] == [{"day": "2026-11-17", "edition_ids": ["e2", "e3"]}, {"day": "2026-11-16", "edition_ids": ["e1"]}]


def test_diary_out_carries_card_block():
    from types import SimpleNamespace

    from pam.mem import diary

    def mk(title, text):
        d = SimpleNamespace(diary=text, title=title)
        d.to_detail = lambda: {"date": "2026-11-11", "title": title, "diary": text, "generatedAt": 1}
        return d

    o = diary.out(mk("排查 relay", "今天把 502 查到了上游超时。后来又对了一遍重试。"))
    assert o["card"] == {"date": "2026-11-11", "month": "2026-11", "title": "排查 relay", "summary": o["summary"]} and o["diary"] and o["title"] == "排查 relay"  # 旧字段原样
    n = diary.out(mk("", "下雨，没出门。下午在家读了一本书。"))["card"]
    assert n["date"] == "2026-11-11" and n["month"] == "2026-11" and n["title"] == "下雨，没出门" and n["summary"] == "下午在家读了一本书。"
    e = diary.out(mk("", ""))["card"]
    assert e["title"] == "" and e["summary"] == ""


# ---------- 9. 审批卡 options：decision + 模型给的 label ----------
def _apr_row(card, origin="chat", status="pending", tool="email.send"):
    return {"approval_id": "o1", "tool": tool, "payload": "{}", "card": json.dumps(card), "status": status, "scope": json.dumps({"channel": card.get("channel"),
            "recipient": card.get("recipient")}), "created_at": 1.0, "origin": origin}


def test_approval_options_come_only_from_model_labels(app):
    from pam.tasking.sentinel import Sentinel

    s = Sentinel(app.db, app.bus)
    card = {"kind": "send", "channel": "email", "recipient": "a@b.c", "body": "hi"}
    # 模型给了三个选项的文字 → 原样下发（decision 是结构化枚举，旧字段原样在）
    labels = {"allow_once": "发出去", "deny": "先别发", "allow_always:recipient": "以后发给他都直接发"}
    v = s.view(_apr_row({**card, "option_labels": labels}))
    assert [(o["id"], o["decision"], o["label"]) for o in v["options"]] == [("allow_once", "allow_once", "发出去"), ("deny", "deny", "先别发"),
                                                                           ("allow_always:recipient", "allow_always", "以后发给他都直接发")]
    assert v["options"][2]["scope"] == "recipient" and v["options"][2]["value"] == "a@b.c"
    assert "grant_options" not in v and v["status"] == "pending" and v["card"]["body"] == "hi"
    # 缺一个 → 那个选项不下发；空串、非字符串也算没给；一个都没给 → 空列表，不补默认文字
    v = s.view(_apr_row({**card, "option_labels": {"allow_once": "发出去", "deny": "  ", "allow_always:recipient": 3}}))
    assert [o["id"] for o in v["options"]] == ["allow_once"]
    assert s.view(_apr_row(card))["options"] == [] and s.view(_apr_row({**card, "option_labels": "x"}))["options"] == []
    # 已决定的卡没有选项；选项 id 之外的 label 不下发
    assert s.view(_apr_row({**card, "option_labels": labels}, status="approved"))["options"] == []
    assert s.view(_apr_row({**card, "option_labels": {"allow_once": "好", "random": "乱写"}}))["options"] == [{"id": "allow_once", "decision": "allow_once", "label": "好"}]
    for o in s.view(_apr_row({**card, "option_labels": labels}))["options"]:
        assert o["decision"] in ("allow_once", "allow_session", "allow_always", "deny", "deny_session", "deny_always")


def test_approval_option_slots_follow_card_kind_and_origin(app):
    from pam.tasking.sentinel import Sentinel

    every = lambda ids: {i: i for i in ids}  # noqa: E731
    allids = ["allow_once", "deny", "allow_session", "deny_session", "allow_always:recipient", "deny_always:recipient", "allow_always:channel"]
    card = {"kind": "send", "channel": "email", "recipient": "a@b.c", "option_labels": every(allids)}
    s = Sentinel(app.db, app.bus)
    ids = lambda row: [o["id"] for o in s.view(row)["options"]]  # noqa: E731
    assert ids(_apr_row(card)) == ["allow_once", "deny", "allow_always:recipient", "deny_always:recipient", "allow_always:channel"]
    assert ids(_apr_row(card, origin="schedule")) == ["allow_once", "deny", "allow_session", "deny_session", "allow_always:recipient", "deny_always:recipient", "allow_always:channel"]
    assert "allow_session" in ids(_apr_row(card, origin="idea")) and "deny_session" not in ids(_apr_row(card, origin="idea"))
    pay = {"kind": "payment", "merchant": "店", "amount": "1", "option_labels": every(allids)}
    assert ids(_apr_row(pay, tool="checkout.submit")) == ["allow_once", "deny"]


def test_core_source_has_no_fixed_button_text():
    import ast
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "src" / "pam" / "tasking/sentinel.py").read_text(encoding="utf-8")
    literals = {n.value for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    assert literals
    for text in ("允许", "拒绝", "今天都允许", "这次允许", "Allow", "Deny", "Allow today", "Allow once"):
        assert text not in literals, text


def test_open_only_when_send_card_is_incomplete():
    from pam.initiative import push

    base = {"kind": "send", "channel": "email", "recipient": "a@b.c", "body": "hi"}
    assert push.approval_notify({"card": base})["open_only"] is False
    assert push.approval_notify({"card": {**base, "body": "x" * 201}})["open_only"] is True
    assert push.approval_notify({"card": {**base, "attachments": [{"name": f"f{i}"} for i in range(6)]}})["open_only"] is True
    assert push.approval_notify({"card": {**base, "attachments": [{"name": f"f{i}"} for i in range(5)]}})["open_only"] is False
    assert push.approval_notify({"card": {"kind": "module", "module": "x"}})["open_only"] is True


def test_granted_text_is_a_core_sentence():
    from pam.tasking.sentinel import grant_text

    zh = grant_text({"effect": "allow", "scope": "channel", "value": "email"}, {"kind": "send", "channel": "email"}, "zh")
    assert zh and "邮件" in zh
    en = grant_text({"effect": "allow", "scope": "channel", "value": "email"}, {"kind": "send", "channel": "email"}, "en")
    assert en and en != zh


def test_message_done_carries_notify_body():
    from pam.chat.presentations import reply_notify_body

    body = reply_notify_body("**好的** [[widget:x]]，已经办完了。" + "字" * 400)
    assert "**" not in body and "[[" not in body and len(body) <= 301
