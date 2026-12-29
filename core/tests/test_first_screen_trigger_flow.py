# 首屏三条入口 → 点年报 → 主聊只交付一张年报卡：核验专用触发、一次性消费、忙时排队与去重。
# 在 core 下运行 pytest tests/test_first_screen_trigger_flow.py。
# 使用项目 app、临时数据库和离线盘面，不读取本机对话或调用外部模型。
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from unittest.mock import Mock

import pytest
from conftest import hold_turn
from test_first_screen import rpc

from pam.annual_report import census, rpc as annual_rpc
from pam.base import clock
from pam.base.rpc_base import RpcError
from pam.onboarding import state as onboarding


@pytest.fixture
def offline_census(monkeypatch):
    monkeypatch.setattr(annual_rpc, "_caller_for", lambda module, app: None)
    data = json.loads((Path(__file__).parent / "annual_report" / "fixtures" / "census_real_2026.json").read_text())
    data["year"] = clock.now_local().year
    data["censused_with"] = census.CENSUS_VERSION
    monkeypatch.setattr(census, "scan", Mock(return_value=data))
    return data


async def idle(app, sid: str = "main", timeout: float = 10.0) -> None:
    """等会话空闲且队列里没有 queued/running 的输入（排队年报跑完后才算完）。"""
    end = time.monotonic() + timeout
    while app.agent.busy(sid) or app.db.one(
            "SELECT 1 AS x FROM hybrid_inputs WHERE session_id=? AND status IN ('queued','running')", (sid,)):
        assert time.monotonic() < end, "等不到会话空闲"
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.05)


def annual_tool_count(app) -> int:
    return app.db.one("SELECT COUNT(*) AS n FROM messages WHERE role='tool' AND name='annual_report.generate'")["n"]


def assert_single_annual_card(app, user_message_id: str) -> dict:
    """这条用户消息的回复只有一条、只挂一张交互式年报卡，HTML 文件确实存在。"""
    replies = app.db.all(
        "SELECT message_id, content FROM messages WHERE session_id='main' AND role='assistant' AND reply_to=? AND content!=''",
        (user_message_id,),
    )
    assert len(replies) == 1, replies
    [card] = app.presentations.for_message(replies[0]["message_id"])
    assert card["kind"] == "html_widget" and card["data"]["annual_report"] is True
    aid = card["data"]["artifact_id"]
    path, _ = app.artifacts.file_of(aid)
    assert path.suffix == ".html" and "<html" in path.read_text().lower()
    assert str(clock.now_local().year) in replies[0]["content"]
    assert app.db.one("SELECT COUNT(*) AS n FROM presentations WHERE message_id IS NOT NULL")["n"] == 1
    return card


def add_upload(app, file_id: str = "upl_fs1") -> str:
    path = app.ws.path(f"uploads/{file_id}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("年报素材", encoding="utf-8")
    with app.db.write() as c:
        c.execute("INSERT INTO uploads(file_id,session_id,name,mime,size,path,created_at) VALUES(?,?,?,?,?,?,?)",
                  (file_id, None, "素材.txt", "text/plain", 12, f"uploads/{file_id}", time.time()))
    return app.uploads.resolve([file_id])[0]["file_id"]


@pytest.fixture
def new_install_profile(monkeypatch, tmp_path):
    # 首次安装使用随包的 open 策略。无种子的开发树沿用旧版首屏自动生成动态的行为。
    from test_profile_seed import point_at

    point_at(monkeypatch, tmp_path, "open")


async def test_only_first_pending_starter_generates_annual_report(new_install_profile, app, fake_llm, offline_census):
    """引导完成前没有首屏入口；完成后的首个 pending 年报 starter 直跑工具一次，交付一张年报卡，不调主模型。"""
    client = rpc(app)
    year = clock.now_local().year
    assert not (await client.call("home.first_screen", {}))["starters"]
    assert not app.first_screen.resolve_direct_action("main", "fs_annual_000000000000", f"帮我生成 {year} AI 年报")
    assert fake_llm.calls == []

    await client.call("onboarding.complete", {"version": 2})
    out = await client.call("home.first_screen", {})
    assert out["doing"] is None
    starters = out["starters"]
    assert len(starters) == 3 and [s["kind"] for s in starters] == ["annual_report", "pick", "pick"]
    assert [s["by"] for s in starters] == ["trigger", "pick", "pick"]
    starter = starters[0]
    assert starter["id"].startswith("fs_annual_") and starter["prompt"] == f"帮我生成 {year} AI 年报"

    ack = await client.call("chat.stream", {"text": starter["prompt"], "first_screen_id": starter["id"],
                                             "client_message_id": "annual-first-click-01"})
    await idle(app)
    assert ack["session_id"] == "main" and not ack.get("queued")
    assert annual_tool_count(app) == 1
    census.scan.assert_called_once()
    assert fake_llm.calls == []
    assert_single_annual_card(app, ack["message_id"])
    assert not onboarding.first_screen_pending(app)
    assert (await client.call("home.first_screen", {}))["starters"] == []


@pytest.mark.parametrize("language", ["zh", "en"])
@pytest.mark.parametrize("progress", ["正在扫描 2026 年记录", ""])
async def test_background_annual_trigger_does_not_report_failure(app, fake_llm, offline_census, monkeypatch, language, progress):
    """年报超时转后台时返回 background=True（无卡）：直接回复后台状态文案，不能误判为交付失败。"""
    from pam.annual_report import runner

    app.cfg.language = language
    year = clock.now_local().year

    async def fake_run_generate(*args, **kwargs):
        return False, {
            "ok": True,
            "background": True,
            "already_running": False,
            "status": "running",
            "job_id": "annual-bg-test-1",
            "year": year,
            "stage": "scanning",
            "progress": progress,
            "elapsed_s": 26,
            "note": "后台生成中，不要重试。",
        }

    monkeypatch.setattr(runner, "can_background", lambda app, ctx: True)
    monkeypatch.setattr(runner, "run_generate", fake_run_generate)
    client = rpc(app)
    await client.call("onboarding.complete", {"version": 2})
    starter = (await client.call("home.first_screen", {}))["starters"][0]
    ack = await client.call("chat.stream", {
        "text": starter["prompt"], "first_screen_id": starter["id"],
        "client_message_id": f"bg-annual-{language}-{bool(progress)}-01",
    })
    await idle(app)
    assert annual_tool_count(app) == 1
    [reply] = app.db.all(
        "SELECT content FROM messages WHERE session_id='main' AND role='assistant' AND reply_to=? AND content!=''",
        (ack["message_id"],),
    )
    text = reply["content"]
    if language == "en":
        assert "continuing in the background" in text and "task bar above the composer" in text
        assert ("couldn't deliver" not in text) and (f"({progress})" in text if progress else f"({year}" not in text)
    else:
        assert "已转入后台继续生成" in text and "交办的事" in text and "没能交付" not in text
        assert (f"（{progress}）" in text) if progress else ("（）" not in text)
    assert app.db.one("SELECT COUNT(*) AS n FROM presentations WHERE message_id IS NOT NULL")["n"] == 0


async def test_busy_main_chat_queues_annual_trigger(app, fake_llm, offline_census):
    """主聊正忙时点年报（哪怕客户端要求 interrupt）：进入排队，轮到它时仍按 trigger 直跑并交付一张卡。"""
    client = rpc(app)
    await client.call("onboarding.complete", {"version": 2})
    starter = (await client.call("home.first_screen", {}))["starters"][0]

    entered, release = asyncio.Event(), asyncio.Event()

    async def hook(messages):
        if not entered.is_set():
            entered.set()
            await release.wait()

    fake_llm.hook = hook
    fake_llm.push("后台回合结束。")
    bg = asyncio.create_task(app.agent.queue.submit("后台整理", session_id="main", hidden_input=True, origin="handoff"))
    await asyncio.wait_for(entered.wait(), 5)
    assert app.agent.busy("main") and onboarding.first_screen_pending(app)

    ack = await client.call("chat.stream", {"text": starter["prompt"], "first_screen_id": starter["id"],
                                             "client_message_id": "busy-main-trigger-01", "mode": "interrupt"})
    assert ack["delivery"] == "queue" and ack["queued"] is True
    retry = await client.call("chat.stream", {"text": starter["prompt"], "first_screen_id": starter["id"],
                                              "client_message_id": "busy-main-trigger-01", "mode": "interrupt"})
    assert retry["duplicate"] is True and retry["message_id"] == ack["message_id"] and retry["queued"] is True
    row = app.db.one("SELECT status, run FROM hybrid_inputs WHERE message_id=?", (ack["message_id"],))
    assert row["status"] == "queued" and json.loads(row["run"])["annual_report_trigger"] is True
    assert annual_tool_count(app) == 0
    assert not onboarding.first_screen_pending(app)  # 落库时已消费，但触发参数留在排队行里

    release.set()
    await asyncio.wait_for(bg, 10)
    await idle(app)
    assert app.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (ack["message_id"],))["status"] == "succeeded"
    assert annual_tool_count(app) == 1
    census.scan.assert_called_once()
    assert_single_annual_card(app, ack["message_id"])
    # 年报直跑没把 starter 文案交给普通聊天模型。
    assert not any(starter["prompt"] in json.dumps(c["messages"], ensure_ascii=False) for c in fake_llm.calls)


@pytest.mark.parametrize("case", ["expired_id", "changed_text", "forged_id", "side_chat", "second_starter", "duplicate_cmid"])
async def test_stale_or_duplicate_trigger_does_not_generate(app, fake_llm, offline_census, case):
    """过期 id / 改过的文案 / 伪造 id / 跨会话 / 第二条 starter / 重复 client_message_id 都不产生第二次生成。"""
    client = rpc(app)
    year = clock.now_local().year
    await client.call("onboarding.complete", {"version": 2})
    starter = (await client.call("home.first_screen", {}))["starters"][0]
    fake_llm.push("普通回复。")

    if case == "expired_id":
        # 普通第一条主聊消息也消费 pending；之后首屏消失，旧年报按钮被拒绝且不落库。
        await client.call("chat.stream", {"text": "先聊点别的", "client_message_id": "ordinary-first-msg-01"})
        await idle(app)
        assert not onboarding.first_screen_pending(app)
        assert (await client.call("home.first_screen", {}))["starters"] == []
        with pytest.raises(RpcError) as ei:
            await client.call("chat.stream", {"text": starter["prompt"], "first_screen_id": starter["id"],
                                               "client_message_id": "expired-annual-0001"})
        assert ei.value.code == "expired" and "失效" in str(ei.value)
        assert not app.db.one("SELECT 1 FROM messages WHERE message_id='expired-annual-0001'")
        assert annual_tool_count(app) == 0
        census.scan.assert_not_called()

    elif case == "changed_text":
        # 改过文案却还带着年报 starter id：请求不被当成普通模型消息，明确拒绝，资格不消费。
        changed = f"帮我生成 {year} 年个人计划"
        with pytest.raises(RpcError) as ei:
            await client.call("chat.stream", {"text": changed, "first_screen_id": starter["id"],
                                               "client_message_id": "changed-text-0001"})
        assert ei.value.code == "expired" and "失效" in str(ei.value)
        assert not app.db.one("SELECT 1 FROM messages WHERE message_id='changed-text-0001'")
        assert fake_llm.calls == []
        assert annual_tool_count(app) == 0
        census.scan.assert_not_called()
        assert onboarding.first_screen_pending(app)

    elif case == "forged_id":
        with pytest.raises(RpcError) as ei:
            await client.call("chat.stream", {"text": starter["prompt"], "first_screen_id": "fs_annual_forged000000",
                                               "client_message_id": "forged-annual-0001"})
        assert ei.value.code == "expired" and "失效" in str(ei.value)
        assert not app.db.one("SELECT 1 FROM messages WHERE message_id='forged-annual-0001'")
        assert fake_llm.calls == []
        assert annual_tool_count(app) == 0
        census.scan.assert_not_called()
        assert onboarding.first_screen_pending(app)

    elif case == "side_chat":
        # 年报入口只能用在主聊：带 side:true 在 new_session 之前就拒，不新建旁聊、不落消息。
        with pytest.raises(RpcError) as ei:
            await client.call("chat.stream", {"text": starter["prompt"], "first_screen_id": starter["id"],
                                               "side": True, "client_message_id": "side-annual-000001"})
        assert ei.value.code == "expired" and "失效" in str(ei.value)
        assert not app.db.one("SELECT 1 FROM messages WHERE message_id='side-annual-000001'")
        assert not app.db.one("SELECT 1 FROM sessions WHERE kind='side'")
        assert fake_llm.calls == []
        assert annual_tool_count(app) == 0
        census.scan.assert_not_called()
        assert onboarding.first_screen_pending(app)

    elif case == "second_starter":
        first = await client.call("chat.stream", {"text": starter["prompt"], "first_screen_id": starter["id"],
                                                   "client_message_id": "first-annual-00001"})
        await idle(app)
        assert annual_tool_count(app) == 1
        with pytest.raises(RpcError) as ei:
            await client.call("chat.stream", {"text": starter["prompt"], "first_screen_id": starter["id"],
                                               "client_message_id": "second-annual-0001"})
        assert ei.value.code == "expired" and "失效" in str(ei.value)
        assert not app.db.one("SELECT 1 FROM messages WHERE message_id='second-annual-0001'")
        assert annual_tool_count(app) == 1
        census.scan.assert_called_once()
        assert_single_annual_card(app, first["message_id"])

    else:  # duplicate_cmid
        request = {"text": starter["prompt"], "first_screen_id": starter["id"], "client_message_id": "dup-annual-000001"}
        first, second = await asyncio.gather(client.call("chat.stream", request), client.call("chat.stream", request))
        assert first["message_id"] == second["message_id"]
        assert sorted(bool(a.get("duplicate")) for a in (first, second)) == [False, True]
        ack = first
        await idle(app)
        retry_done = await client.call("chat.stream", request)
        assert retry_done["duplicate"] is True and retry_done["message_id"] == ack["message_id"]
        assert app.db.one("SELECT COUNT(*) AS n FROM messages WHERE message_id=?", (ack["message_id"],))["n"] == 1
        assert annual_tool_count(app) == 1
        census.scan.assert_called_once()
        assert_single_annual_card(app, ack["message_id"])


async def test_annual_trigger_with_attachment_is_rejected(app, fake_llm, offline_census):
    """带附件的年报 starter 不走普通模型请求，也不直跑生成：在建消息之前拒绝，资格不消费。"""
    client = rpc(app)
    await client.call("onboarding.complete", {"version": 2})
    starter = (await client.call("home.first_screen", {}))["starters"][0]
    file_id = add_upload(app, "upl_fs_attach")
    fake_llm.push("我不该收到这条。")
    with pytest.raises(RpcError) as ei:
        await client.call("chat.stream", {
            "items": [{"type": "text", "text": starter["prompt"]}, {"type": "file", "file_id": file_id}],
            "first_screen_id": starter["id"], "client_message_id": "attach-annual-0001",
        })
    assert ei.value.code == "expired" and "失效" in str(ei.value)
    assert not app.db.one("SELECT 1 FROM messages WHERE message_id='attach-annual-0001'")
    assert fake_llm.calls == []
    assert annual_tool_count(app) == 0
    census.scan.assert_not_called()
    assert onboarding.first_screen_pending(app)


async def test_editing_queued_annual_trigger_turns_it_into_ordinary_message(app, fake_llm, offline_census):
    """排队中的年报触发不能被改成 steer；正文被编辑后不再保留专用触发，轮到时按普通消息交给主模型。"""
    client = rpc(app)
    await client.call("onboarding.complete", {"version": 2})
    starter = (await client.call("home.first_screen", {}))["starters"][0]
    busy = asyncio.get_running_loop().create_future()
    holder = hold_turn(app.agent, "main", busy)
    try:
        ack = await client.call("chat.stream", {"text": starter["prompt"], "first_screen_id": starter["id"],
                                                 "client_message_id": "queued-edit-annual-01"})
        assert ack["queued"] is True
        assert app.agent.queue.mark_steer(ack["message_id"], "turn-x") is False
        edited = "帮我列一下这周要做的事"
        updated = await client.call("chat.queue.edit", {"message_id": ack["message_id"], "text": edited})
        assert updated["session_id"] == "main" and updated["text"] == edited
        row = app.db.one("SELECT status, run, text FROM hybrid_inputs WHERE message_id=?", (ack["message_id"],))
        assert row["status"] == "queued" and row["text"] == edited
        run = json.loads(row["run"] or "{}")
        assert "annual_report_trigger" not in run and not run.get("steer")
    finally:
        busy.cancel()
        app.agent.turns.finish(holder, "cancelled")
    fake_llm.push("好的，列一下。")
    app.agent.queue.open("main")
    await idle(app)
    assert fake_llm.calls and annual_tool_count(app) == 0
    census.scan.assert_not_called()
    assert app.db.one("SELECT content FROM messages WHERE message_id=?", (ack["message_id"],))["content"] == edited


@pytest.mark.parametrize("language", ["zh", "en"])
async def test_retry_after_successful_annual_trigger_is_rejected(app, fake_llm, offline_census, language):
    """年报已交付一张卡后再 chat.retry：delivered（英文回英文），不第二次生成、不挂第二张卡。"""
    app.cfg.language = language
    client = rpc(app)
    await client.call("onboarding.complete", {"version": 2})
    starter = (await client.call("home.first_screen", {}))["starters"][0]
    ack = await client.call("chat.stream", {"text": starter["prompt"], "first_screen_id": starter["id"],
                                             "client_message_id": f"retry-ok-{language}-0001"})
    await idle(app)
    assert annual_tool_count(app) == 1
    assert_single_annual_card(app, ack["message_id"])
    with pytest.raises(RpcError) as ei:
        await client.call("chat.retry", {"session_id": "main", "message_id": ack["message_id"]})
    assert ei.value.code == "delivered" and ei.value.extra.get("reason") == "annual_report"
    message = str(ei.value)
    if language == "en":
        assert "already been generated" in message and "retry" in message
    else:
        assert "已经生成" in message
    await idle(app)
    assert annual_tool_count(app) == 1
    census.scan.assert_called_once()
    assert_single_annual_card(app, ack["message_id"])


async def test_retry_after_failed_annual_trigger_generates_once(app, fake_llm, offline_census, monkeypatch):
    """首次年报渲染失败没有交付卡：chat.retry 允许重试，重试生成一次并交付唯一一张卡。"""
    from pam.annual_report import render

    real_render = render.render_html
    attempts = []

    def flaky(*args, **kwargs):
        attempts.append(1)
        return "" if len(attempts) == 1 else real_render(*args, **kwargs)

    monkeypatch.setattr(render, "render_html", flaky)
    client = rpc(app)
    await client.call("onboarding.complete", {"version": 2})
    starter = (await client.call("home.first_screen", {}))["starters"][0]
    ack = await client.call("chat.stream", {"text": starter["prompt"], "first_screen_id": starter["id"],
                                             "client_message_id": "retry-fail-000001"})
    await idle(app)
    assert annual_tool_count(app) == 1
    assert app.db.one("SELECT COUNT(*) AS n FROM presentations WHERE message_id IS NOT NULL")["n"] == 0

    retry = await client.call("chat.retry", {"session_id": "main", "message_id": ack["message_id"]})
    assert retry == {"message_id": ack["message_id"], "session_id": "main"}
    await idle(app)
    assert annual_tool_count(app) == 2  # 首次失败一次 + 重试成功一次
    cards = app.db.all(
        "SELECT p.presentation_id FROM presentations p JOIN messages m ON m.message_id=p.message_id "
        "WHERE m.reply_to=? AND m.role='assistant'",
        (ack["message_id"],),
    )
    assert len(cards) == 1
    assert app.db.one("SELECT COUNT(*) AS n FROM presentations WHERE message_id IS NOT NULL")["n"] == 1


async def test_queued_annual_trigger_issued_last_year_does_not_generate(app, fake_llm, offline_census, monkeypatch):
    """排队期间跨年：签发年份写进 run/ctx，执行时与当前年份不等按失效文案收尾，不生成。"""
    real_now = clock.now_local()
    now = {"dt": real_now}
    monkeypatch.setattr(clock, "now_local", lambda *a, **k: now["dt"])
    client = rpc(app)
    await client.call("onboarding.complete", {"version": 2})
    starter = (await client.call("home.first_screen", {}))["starters"][0]
    busy = asyncio.get_running_loop().create_future()
    holder = hold_turn(app.agent, "main", busy)
    try:
        ack = await client.call("chat.stream", {"text": starter["prompt"], "first_screen_id": starter["id"],
                                                 "client_message_id": "cross-year-annual-01"})
        assert ack["queued"] is True
        run = json.loads(app.db.one("SELECT run FROM hybrid_inputs WHERE message_id=?", (ack["message_id"],))["run"])
        assert run["annual_report_trigger"] is True and run["annual_report_trigger_year"] == real_now.year
        now["dt"] = real_now.replace(year=real_now.year + 1, month=1, day=1)
    finally:
        busy.cancel()
        app.agent.turns.finish(holder, "cancelled")
    app.agent.queue.open("main")
    await idle(app)
    assert annual_tool_count(app) == 0
    census.scan.assert_not_called()
    [reply] = app.db.all(
        "SELECT content FROM messages WHERE session_id='main' AND role='assistant' AND reply_to=? AND content!=''",
        (ack["message_id"],),
    )
    assert "已失效" in reply["content"] and "未生成" in reply["content"]
    assert app.db.one("SELECT COUNT(*) AS n FROM presentations WHERE message_id IS NOT NULL")["n"] == 0


async def test_stale_annual_starter_with_side_does_not_create_side_session(app, fake_llm, offline_census):
    """过期年报 id + side:true：在 new_session('side') 之前拒绝，不留下空旁聊。"""
    client = rpc(app)
    await client.call("onboarding.complete", {"version": 2})
    starter = (await client.call("home.first_screen", {}))["starters"][0]
    fake_llm.push("普通回复。")
    await client.call("chat.stream", {"text": "先聊点别的", "client_message_id": "ordinary-first-side-01"})
    await idle(app)
    assert not onboarding.first_screen_pending(app)
    before = app.db.one("SELECT COUNT(*) AS n FROM sessions")["n"]
    with pytest.raises(RpcError) as ei:
        await client.call("chat.stream", {"text": starter["prompt"], "first_screen_id": starter["id"],
                                           "side": True, "client_message_id": "stale-side-annual-01"})
    assert ei.value.code == "expired"
    assert app.db.one("SELECT COUNT(*) AS n FROM sessions")["n"] == before
    assert app.db.one("SELECT COUNT(*) AS n FROM sessions WHERE kind='side'")["n"] == 0
    assert not app.db.one("SELECT 1 FROM messages WHERE message_id='stale-side-annual-01'")
    assert annual_tool_count(app) == 0


@pytest.fixture(autouse=True)
def _single_slot_dynamic_limit(monkeypatch):
    """这些用例覆盖单槽下的排队 / 顺序语义：把动态并发上限固定为 1（多槽并发由 test_v0642_d1_main_concurrency 覆盖）。"""
    from pam.model import concurrency
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 1)
