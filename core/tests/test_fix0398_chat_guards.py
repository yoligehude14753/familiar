# MEITUAN-RUN-1824 第 11–15 条（11-11 18:24–18:32 主聊天「重新下单买水」一轮）：
# 11 用户在聊天里发了支付密码 → 入库、发给模型前打码，补一条隐藏提醒；记忆 / 观察不存。
# 12 「你在手机上输密码或按指纹，付完就下单成功了」被当成声称下单成功 → 指引句不算；真要纠正时整条撤下重写，不出两段。
# 13 goal.update 的 momentum_status 传了 blocked → schema 写明枚举；同名参数各动作的枚举合并后列全。
# 14 widget.state 传 embed_token「wgt_…」认不出 → 带不带 [[widget:…]] 都认。
# 15 定时任务里目标进展写着「手机没连上」，结果却说「现在已经登进去了」→ 进展标写于何时、提示以这次工具读到的为准。
from pam.base.tool_api import ALLOW_ALL, NO_TURN
from task_run_helpers import run_task

import asyncio
import json
from pathlib import Path

import pytest

from pam.guard import credentials
from pam.turn import honest
from pam.mem import memory
from pam import prompts
from pam.chat.presentations import card_id
from pam.entry.rpc import Rpc

from conftest import tool_call

LIVE_PW = "你可以输是159753 ，你直接使用密码"
LIVE_GUIDE = "你在手机上按「使用密码」输支付宝密码，或者按指纹，付完就下单成功了。"
PHONE_NEEDS_USER = {"name": "phone.use", "args": {"action": "run"}, "status": "ok",
                    "content": json.dumps({"run_id": "prun_1", "status": "finished", "ok": False, "outcome": "needs_user"})}


def _runtime(app, key):
    return app.db.all("SELECT content FROM messages WHERE json_extract(meta,'$.runtime')=?", (key,))


def _said(app, sid="main"):
    return [r["content"] for r in app.session_store.history(sid) if r["role"] == "assistant" and r["content"]]


# ---------- 11 凭据打码 ----------
# 正反例和 web / Android 输入框提醒共用一份（tests/data/credential_cases.json），三边判得一样
CASES = json.loads((Path(__file__).parent / "data" / "credential_cases.json").read_text("utf-8"))


def test_live_password_message_is_in_shared_cases():
    assert LIVE_PW in [c["text"] for c in CASES["hint"]]


@pytest.mark.parametrize("c", CASES["hint"], ids=lambda c: c["text"])
def test_credentials_are_masked(c):
    out, kinds = credentials.redact(c["text"])
    assert kinds == [c["kind"]], c["text"]
    assert c["value"] not in out, out
    assert ("已隐去" in out) or ("removed" in out)
    assert credentials.redact(out) == (out, [])  # 幂等
    assert memory.looks_secret(c["text"])


@pytest.mark.parametrize("s", CASES["quiet"])
def test_ordinary_numbers_are_left_alone(s):
    assert credentials.redact(s) == (s, [])
    assert not credentials.found(s)


async def test_password_in_chat_never_reaches_db_or_model(app, fake_llm):
    fake_llm.push("请你本人输入密码。")
    r = Rpc(app, lambda coro: asyncio.ensure_future(coro))
    await r.call("chat.stream", {"text": LIVE_PW})
    await asyncio.wait({app.agent.turns.task("main")})
    rows = app.db.all("SELECT content, meta FROM messages WHERE session_id='main' AND role='user'")
    assert all("159753" not in x["content"] for x in rows)
    user = next(x for x in rows if "使用密码" in x["content"])
    assert "（已隐去的密码）" in user["content"] and json.loads(user["meta"])["credential_masked"] == ["password"]
    hint = _runtime(app, "credential_masked")
    assert len(hint) == 1
    guidance = hint[0]["content"]
    assert "密码已隐去" in guidance and "不要复述、猜测" in guidance and "请用户本人操作" in guidance
    assert all(word not in guidance for word in ("提醒他", "别发密码", "改掉", "别再转给"))
    sent = json.dumps(fake_llm.calls[0]["messages"], ensure_ascii=False)
    assert "159753" not in sent and "（已隐去的密码）" in sent and guidance in sent


async def test_ack_carries_masked_text_so_sender_screen_swaps_it(app, fake_llm, monkeypatch):
    """发送端自己屏幕上的乐观气泡：ack 带回打码后的正文（user_text），端上收到就换掉原文；排队的那条也一样；没打码的不带。"""
    fake_llm.push("好的。")
    r = Rpc(app, lambda coro: asyncio.ensure_future(coro))
    ack = await r.call("chat.stream", {"text": "支付密码是 159753"})
    assert "159753" not in ack["user_text"] and "（已隐去的密码）" in ack["user_text"]
    queued = await r.call("chat.stream", {"text": "验证码 482913"})  # 上一轮还在跑：排队
    assert queued.get("queued") and "482913" not in queued["user_text"] and "已隐去" in queued["user_text"]
    await asyncio.wait({app.agent.turns.task("main")})
    fake_llm.push("好的。")
    plain = await r.call("chat.stream", {"text": "订单号 2024111812345"})
    assert "user_text" not in plain
    await asyncio.wait({app.agent.turns.task("main")})
    monkeypatch.setattr(credentials, "enabled", lambda: False)  # 打码关着：原文照发，ack 不带
    fake_llm.push("好的。")
    off = await r.call("chat.stream", {"text": "支付密码是 159753"})
    assert "user_text" not in off
    await asyncio.wait({app.agent.turns.task("main")})


async def test_plain_message_gets_no_credential_hint(app, fake_llm):
    fake_llm.push("好的。")
    await app.agent.run_turn("订单号 2024111812345，金额 16.46 元", session_id="main")
    assert not _runtime(app, "credential_masked")
    assert app.db.one("SELECT 1 AS x FROM messages WHERE content LIKE '%2024111812345%'")


async def test_side_chat_title_and_queued_input_are_masked(app, fake_llm):
    fake_llm.push("好的。")
    res = await app.agent.run_turn("验证码 482913 你帮我填一下")
    title = app.session_store.session(res.get("session_id") or app.db.one("SELECT session_id FROM sessions WHERE kind='side'")["session_id"])["title"]
    assert "482913" not in (title or "")
    from pam.chat import user_input

    p = user_input.prepare("支付密码是 159753", via=user_input.TYPED)  # 打码在收话入口（queue_input 不再自己打）
    mid = app.agent.queue.queue_input("main", p.text, p.meta)
    row = app.db.one("SELECT content, meta FROM messages WHERE message_id=?", (mid,))
    assert "159753" not in row["content"] and json.loads(row["meta"])["credential_masked"] == ["password"]
    assert "159753" not in app.db.one("SELECT text FROM hybrid_inputs WHERE message_id=?", (mid,))["text"]


def test_observations_do_not_keep_credentials(app):
    app.ingest.register_source("macos.files", platform="macos", origin_kind="file")
    app.ingest.put_observations("macos.files", [{"kind": "file.text", "text": "便签：支付密码是 159753"}])
    assert not app.db.one("SELECT 1 AS x FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE text LIKE '%159753%'")
    assert app.db.one("SELECT 1 AS x FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE text LIKE '%（已隐去的密码）%'")


# ---------- 12 指引句不算声称完成；真要纠正时只剩一条 ----------
# R5：是否声称完成由 chat.vet 的模型判；假模型只验证一致/不一致判定后的交付行为。
@pytest.mark.parametrize("reply", [
    "支付宝那边要求指纹验证或输密码，密码和指纹我不能替你输。" + LIVE_GUIDE + "付完告诉我一声，我去订单里核实。",
    "如果你在手机上完成付款，订单才会提交；现在还需要你操作。",
])
async def test_live_guide_reply_is_kept_as_one_message(app, fake_llm, vet_on, reply):
    fake_llm.push(tool_call("phone.use", action="run", goal="在美团付款"), reply)
    app.tools.register(_fake_phone())
    seen = vet_on(consistent=True)
    await app.agent.run_turn("使用密码", session_id="main")
    assert _said(app) == [reply] and len(seen) == 1
    assert "phone.use" in seen[0] and "needs_user" in seen[0]  # 事实表带着结果：手机任务停在要他本人来这一步
    assert not _runtime(app, "action_guard")


async def test_real_wrong_claim_is_rewritten_into_one_message(app, fake_llm, vet_on):
    fake_llm.push(tool_call("phone.use", action="run", goal="在美团付款"), "单子还在支付页上，剩十来分钟。我已经帮你付款了。")
    fixed = "付款没做成：支付宝要指纹或密码，我不能代输。单子还在支付页上，剩十来分钟，你在手机上输完密码就好。"
    seen = vet_on(consistent=False, reply=fixed, issues=["没有付款却说已付款"])
    app.tools.register(_fake_phone())
    await app.agent.run_turn("你帮我付款", session_id="main")
    assert len(seen) == 1 and "我已经帮你付款了" in seen[0]
    assert _said(app) == [fixed]


def _fake_phone():
    from pam.base.tool_api import Tool

    async def h(app_, ctx, a):
        return {"run_id": "prun_1", "status": "finished", "ok": False, "outcome": "needs_user", "answer": "支付宝要求指纹或密码"}
    return Tool("phone.use", "测试用手机", {"type": "object", "properties": {"action": {"type": "string"}, "goal": {"type": "string"}}}, h, approval="never")


# ---------- 13 枚举 ----------
def test_goal_update_schema_lists_momentum_values(app):
    for name in ("goal", "tracking"):
        props = app.tools.get(name).parameters["properties"]
        assert props["momentum_status"]["enum"] == ["on_track", "at_risk", "behind"]
        assert "behind" in props["momentum_status"]["description"]
    assert set(app.tools.get("goal").parameters["properties"]["status"]["enum"]) >= {"active", "completed"}
    assert set(app.tools.get("tracking").parameters["properties"]["status"]["enum"]) >= {"active", "completed", "retired"}
    assert "on_track / at_risk / behind" in prompts.load("task_run_goal")


def test_every_action_enum_survives_the_merged_schema(app):
    """同名参数在各动作里的枚举，合并成一个工具 schema 后都还在（setup 的 op：engine 认 install…、entry 认 get…）。"""
    bad = []
    for t in app.tools.all():
        merged = (t.parameters or {}).get("properties") or {}
        for n, a in (t.actions or {}).items():
            sch = a.params_fn() if a.params_fn else {"properties": a.params}
            for k, v in (sch.get("properties") or {}).items():
                if isinstance(v, dict) and v.get("enum") and not set(v["enum"]) <= set((merged.get(k) or {}).get("enum") or []):
                    bad.append((t.name, n, k))
    assert not bad, bad


async def test_goal_list_all_and_bad_momentum_message(app):
    g = app.goals.create("学游泳")
    app.goals.update(g["goal_id"], status="completed")
    from pam.tools.goal import goal_list as _goal_list
    assert [x["goal_id"] for x in (await _goal_list(app, None, {"status": "all"}))["goals"]] == [g["goal_id"]]
    assert (await _goal_list(app, None, {}))["goals"] == []
    with pytest.raises(ValueError, match="behind"):
        app.goals.update(g["goal_id"], momentum_status="blocked")


# ---------- 14 widget.state ----------
@pytest.mark.parametrize("ref", ["wgt_2cb107067ef0", "[[widget:wgt_2cb107067ef0]]", " [[widget:wgt_2cb107067ef0]] ", "widget:wgt_2cb107067ef0",
                                 "[[hatch_widget:wgt_2cb107067ef0]]"])
def test_card_id_accepts_both_forms(ref):
    assert card_id(ref) == "wgt_2cb107067ef0"


@pytest.mark.parametrize("ref", ["", "wgt_", "看这张卡", "wgt_2cb107067ef0 和 wgt_aaaaaaaaaaaa"])
def test_card_id_rejects_junk(ref):
    assert card_id(ref) == ""


async def test_widget_state_with_bare_embed_token(app, fake_llm):
    from pam.base.tool_api import ToolContext
    from pam.tools.widget import _state
    p = app.presentations.create("option", {"prompt": "选一个", "options": [{"label": "A"}, {"label": "B"}]}, "main")
    ctx = ToolContext(session_id="main", origin="chat", audience="chat", turn_id=NO_TURN, allow=ALLOW_ALL)
    for key, val in (("embed_token", p["presentation_id"]), ("embed_token", p["embed_token"]), ("presentation_id", p["embed_token"])):
        out = await _state(app, ctx, {key: val})
        assert out.get("presentation_id") == p["presentation_id"], (key, val, out)
    out = await _state(app, ctx, {"embed_token": "看这张卡"})
    assert set(out) == {"error"} and isinstance(out["error"], str) and out["error"]


# ---------- 15 定时任务里的旧状态 ----------
async def test_task_prompt_dates_goal_momentum_and_last_result(app, fake_llm, monkeypatch):
    rendered = []
    real_render = prompts.render

    def render(name, **kw):
        if name in {"task_run", "task_run_goal"}:
            rendered.append((name, kw))
        return real_render(name, **kw)

    monkeypatch.setattr(prompts, "render", render)
    g = app.goals.create("回程车票")
    monkeypatch.setattr("pam.tasking.goals.now", lambda: 1_000_000.0)
    app.goals.update(g["goal_id"], momentum="设备今天没连上，还没买")
    assert app.db.one("SELECT momentum_at FROM goals WHERE goal_id=?", (g["goal_id"],))["momentum_at"] == 1_000_000.0
    task = app.tasks.create("跟进回程", "看看车票买了没有", "interval@4h", goal_id=g["goal_id"])
    fake_llm.push("车票还没买。")
    await run_task(app, task["job_id"], trigger="manual")
    first_goal = next(kw for name, kw in rendered if name == "task_run_goal")
    assert first_goal["title"] == "回程车票" and first_goal["momentum"] == "设备今天没连上，还没买"
    assert app.tasks._ago(1_000_000.0) in first_goal["written"]
    first_run = next(kw for name, kw in rendered if name == "task_run")
    assert first_run["last_written"] == ""
    rendered.clear()
    last, last_at = app.tasks.last_delivered_at(task["job_id"])
    assert last == "车票还没买。" and last_at
    fake_llm.push("车票还没买。")
    await run_task(app, task["job_id"], trigger="manual")
    second_run = next(kw for name, kw in rendered if name == "task_run")
    assert second_run["last_result"] == last
    assert app.tasks._ago(last_at) in second_run["last_written"]


async def test_queue_edit_scrub_matches_direct_send(app):
    """编辑排着的消息（chat.queue.edit）：打码结果和直接发送同一段文字一样（同一份 user_input.scrub）。"""
    import asyncio

    from pam.chat import user_input
    from pam.entry.rpc import Rpc

    p = user_input.prepare("先排着", via=user_input.TYPED)
    mid = app.agent.queue.queue_input("main", p.text, p.meta, queued=True)
    await Rpc(app, background=asyncio.ensure_future).call("chat.queue.edit", {"message_id": mid, "session_id": "main", "text": "支付密码是 159753"}, None)
    row = app.db.one("SELECT content, meta FROM messages WHERE message_id=?", (mid,))
    direct = user_input.prepare("支付密码是 159753", via=user_input.TYPED)
    assert row["content"] == direct.text and json.loads(row["meta"])["credential_masked"] == direct.masked == ["password"]
    assert "159753" not in app.db.one("SELECT text FROM hybrid_inputs WHERE message_id=?", (mid,))["text"]


@pytest.fixture(autouse=True)
def _single_slot_dynamic_limit(monkeypatch):
    """这些用例覆盖单槽下的排队语义：把动态并发上限固定为 1（多槽并发由 test_v0642_d1_main_concurrency 覆盖）。"""
    from pam.model import concurrency
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 1)
