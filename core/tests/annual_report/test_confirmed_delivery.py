# 核对首屏年报和历史邀请的单卡交付、文件兜底及旧消息归属。
# 旧邀请改由通用直接动作 provider 认领；不再有独立的主动邀请生成模块。
# 在 core 下运行 pytest tests/annual_report/test_confirmed_delivery.py。
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from card_click import click
from test_first_screen import rpc as chat_rpc, turn_done
from test_profile_seed import point_at
from test_proactive_card_run import run_of
from test_proactive_exits import daytime  # noqa: F401  让邀请立即显示在主聊天

from pam.annual_report import census, render, rpc
from pam.base import clock
from pam.base.rpc_base import RpcError
from pam.chat.presentations import token
from pam.works import artifacts


@pytest.fixture
def offline_census(monkeypatch):
    monkeypatch.setattr(rpc, "_caller_for", lambda module, app: None)
    data = json.loads(Path(__file__).with_name("fixtures").joinpath("census_real_2026.json").read_text())
    data["year"] = clock.now_local().year
    data["censused_with"] = census.CENSUS_VERSION
    data["projects"]["identity_schema"] = getattr(census, "PROJECT_IDENTITY_SCHEMA", 1)
    monkeypatch.setattr(census, "scan", Mock(return_value=data))
    return data


def legacy_invitation(app, year: int) -> str:
    """历史年度邀请卡的等价形态：走主动出口的真实卡行，由插件 provider 识别并认领。"""
    label = "生成我的年度总结"
    item = app.proactive_exits.post(
        exit="suggest", seen=f"{year} 年的年度总结", did="你点头我就去做", why="",
        button=(label, "go"), dismiss=None, topic=f"{year} 年度总结",
        kind="annual_report", origin=f"annual_report:{year}", timely=True,
        payload={"year": year}, do=f"帮我把 {year} 年的年度总结做出来",
    )
    assert item and item["exit"] == "suggest"
    return item["item_id"]


@pytest.fixture
def invitation(app, offline_census):
    return legacy_invitation(app, clock.now_local().year)


def _assert_delivered(app, iid, via):
    [attempt] = app.db.all("SELECT via, message_id, state FROM proactive_action_attempts WHERE item_id=?", (iid,))
    assert attempt["via"] == via and attempt["state"] == "done"
    assert app.proactive_exits.get(iid)["progress"]["state"] == "done"
    _assert_report_reply(app, attempt["message_id"])


def _assert_report_reply(app, user_message_id):
    [reply] = app.db.all(
        "SELECT message_id, content FROM messages WHERE session_id=? AND role='assistant' AND reply_to=? AND content!=''",
        (app.session_store.main_session_id(), user_message_id),
    )
    [card] = app.presentations.for_message(reply["message_id"])
    latest = rpc.latest(app)
    assert card["kind"] == "html_widget" and card["data"]["annual_report"] is True
    assert latest["preview"]["presentation_id"] == card["presentation_id"]
    assert latest["preview"]["embed_token"] == token(card["presentation_id"])
    aid = card["data"]["artifact_id"]
    assert aid == latest["artifact_id"] == latest["preview"]["artifact_id"]
    path, _ = app.artifacts.file_of(aid)
    assert path.suffix == ".html" and "<html" in path.read_text().lower()
    assert str(clock.now_local().year) in reply["content"]
    assert len(app.db.all("SELECT 1 FROM messages WHERE role='tool' AND name='annual_report.generate'")) == 1
    return card


@pytest.mark.parametrize("language", ["zh", "en"])
async def test_first_screen_delivers_one_report_in_app_language(monkeypatch, tmp_path, app, fake_llm, offline_census, language):
    point_at(monkeypatch, tmp_path, "open")
    monkeypatch.setattr(app.first_screen, "doing", lambda background: None)  # 首屏「正在做的事」后台任务与年报交付无关，避免抢答假模型调用
    app.cfg.language = language
    client = chat_rpc(app)
    assert not (await client.call("home.first_screen", {}))["starters"]
    await client.call("onboarding.complete", {"version": 2})
    starter, _, _ = (await client.call("home.first_screen", {}))["starters"]
    assert starter["kind"] == "annual_report" and starter["by"] == "trigger"
    assert not app.db.one("SELECT 1 FROM messages WHERE session_id='main'")
    request = {"text": starter["prompt"], "first_screen_id": starter["id"], "client_message_id": "annual-first-click"}
    ack = await client.call("chat.stream", request)
    await turn_done(app, ack["session_id"])
    retry = await client.call("chat.stream", request)
    assert retry["duplicate"] and retry["message_id"] == ack["message_id"]
    card = _assert_report_reply(app, ack["message_id"])
    html = card["data"]["html"]
    payload = json.loads(html.split(render._tag(), 1)[1].split("</script>", 1)[0])
    assert payload["lang"] == payload["narrative"]["lang"] == rpc.latest(app)["language"] == language
    assert all(f'data-screen="{i}"' in html for i in range(1, 6))
    assert not fake_llm.calls
    assert not app.db.one("SELECT 1 FROM proactive_exits WHERE origin LIKE 'annual_report:%'")
    assert not app.db.one("SELECT 1 FROM proactive_action_attempts")
    await client.call("chat.clear", {})
    assert (await client.call("home.first_screen", {}))["starters"] == []


@pytest.mark.parametrize("language,other,prompt,explicit_request", [
    ("zh", "en", "Generate my AI year in review", "请用英文重做这份年报"),
    ("en", "zh", "帮我生成 AI 年报", "Please redo that report in Chinese"),
])
async def test_agent_changes_report_language_only_on_explicit_request(app, fake_llm, offline_census, language, other, prompt, explicit_request):
    app.cfg.language = language
    sid = app.session_store.main_session_id()
    fake_llm.push({"tool_calls": [("annual_report", {"action": "generate"})]}, "Done.")
    await app.agent.run_turn(prompt, session_id=sid)
    first = rpc.latest(app)
    assert first["language"] == language
    fake_llm.push({"tool_calls": [("annual_report", {"action": "generate", "language": other})]}, "Done.")
    await app.agent.run_turn(explicit_request, session_id=sid)
    second = rpc.latest(app)
    assert second["language"] == other and app.cfg.language == language
    assert first["artifact_id"] == second["artifact_id"]
    assert first["preview"]["presentation_id"] != second["preview"]["presentation_id"]


async def test_model_copying_all_legacy_report_references_still_delivers_one_card(app, fake_llm, offline_census):
    """模型把工具结果里顶层和 preview 的引用都抄进正文，也只能挂一张年报卡。"""
    seen_result = {}

    def copy_all_references(messages, role, tools):
        tool_message = next(m for m in reversed(messages) if m["role"] == "tool")
        body = json.loads(tool_message["content"])
        seen_result.update(body)
        preview = body.get("preview") or {}
        return f"年度总结好了 {body.get('embed_token', '')} {preview.get('embed_token', '')}"

    fake_llm.push({"tool_calls": [("annual_report", {"action": "generate"})]})
    fake_llm.responder = copy_all_references
    sid = app.session_store.main_session_id()
    await app.agent.run_turn("请生成我的 AI 年报", session_id=sid)

    latest = rpc.latest(app)
    assert latest["embed_token"] != latest["preview"]["embed_token"]
    assert seen_result["embed_token"] == seen_result["preview"]["embed_token"]
    [reply] = app.db.all("SELECT message_id FROM messages WHERE session_id=? AND role='assistant' AND content LIKE '%年度总结好了%'",
                         (sid,))
    [card] = app.presentations.for_message(reply["message_id"])
    assert card["kind"] == "html_widget" and card["data"]["annual_report"] is True
    assert card["presentation_id"] == latest["preview"]["presentation_id"]
    assert len(app.presentations.for_message(reply["message_id"])) == 1

    first_pid = card["presentation_id"]
    fake_llm.push({"tool_calls": [("annual_report", {"action": "latest"})]})
    await app.agent.run_turn("再展示一次刚才的年报", session_id=sid)
    [second_reply] = app.db.all("SELECT message_id FROM messages WHERE session_id=? AND role='assistant' AND content LIKE '%年度总结好了%' ORDER BY created_at DESC LIMIT 1",
                                (sid,))
    [second_card] = app.presentations.for_message(second_reply["message_id"])
    assert second_card["kind"] == "html_widget" and second_card["data"]["annual_report"] is True
    assert second_card["presentation_id"] != first_pid
    assert len(app.presentations.for_message(second_reply["message_id"])) == 1


async def test_click_delivers_once_even_on_replay_and_second_click(app, invitation):
    ex = app.proactive_exits
    ack = await click(ex, invitation, "go", request_id="first")
    assert ack["accepted"]
    await run_of(app, invitation)
    replay = await click(ex, invitation, "go", request_id="first")
    assert replay["attempt_id"] == ack["attempt_id"] and replay["message_id"] == ack["message_id"]
    repeat = await click(ex, invitation, "go")
    assert not repeat["accepted"] and repeat["reason"] == "already_attempted"
    assert ex.turn_started(invitation, ack["attempt_id"]) is None
    _assert_delivered(app, invitation, "click")


@pytest.mark.parametrize("extra_generate", [False, True])
async def test_chat_confirmation_generates_once(app, fake_llm, invitation, extra_generate):
    calls = [("proactivity", {"action": "card_accept", "item_id": invitation})]
    if extra_generate:
        calls.insert(0, ("annual_report", {"action": "generate"}))
    fake_llm.push({"tool_calls": calls})
    await app.agent.run_turn("好，生成我的年度总结", session_id=app.session_store.main_session_id())
    _assert_delivered(app, invitation, "chat")


@pytest.mark.parametrize("via", ["generate", "reangle", "restyle", "click", "chat"])
async def test_reissue_attaches_one_card_without_workspace_scan(app, fake_llm, invitation, monkeypatch, via):
    """旧消息留原卡。重做时即使工作区扫描已到上限，本轮也能挂上新预览或兜底文件卡。"""
    sid = app.session_store.main_session_id()

    async def generate(args):
        fake_llm.push({"tool_calls": [("annual_report", args)]}, "报告已完成。")
        await app.agent.run_turn("请生成年度总结", session_id=sid)

    def last_card(*, fallback=False):
        reply = app.db.one("SELECT message_id FROM messages WHERE session_id=? AND role='assistant' "
                           "AND content!='' ORDER BY rowid DESC LIMIT 1", (sid,))
        [card] = app.presentations.for_message(reply["message_id"])
        tool = app.db.one("SELECT content FROM messages WHERE session_id=? AND role='tool' "
                          "AND name LIKE 'annual_report.%' ORDER BY rowid DESC LIMIT 1", (sid,))
        result = json.loads(tool["content"])
        if fallback:
            assert not result["preview"] and card["kind"] == "file"
            ref = result
        else:
            assert card["kind"] == "html_widget" and card["data"]["annual_report"] is True
            ref = result["preview"]
        assert ref["presentation_id"] == card["presentation_id"]
        assert ref["embed_token"] == token(card["presentation_id"])
        assert ref["artifact_id"] == result["artifact_id"] == card["data"]["artifact_id"]
        return card

    await generate({"action": "generate"})
    old = last_card()
    file_pid = rpc.latest(app)["presentation_id"]
    monkeypatch.setattr(artifacts, "MAX_WALK", 0)
    if via == "click":
        assert (await click(app.proactive_exits, invitation, "go"))["accepted"]
        await run_of(app, invitation)
    elif via == "chat":
        fake_llm.push({"tool_calls": [("proactivity", {"action": "card_accept", "item_id": invitation})]})
        await app.agent.run_turn("好，生成我的年度总结", session_id=sid)
    else:
        if via == "generate":
            monkeypatch.setattr(rpc, "_preview", lambda *args, **kwargs: {})
        await generate({"action": via, **({"style": "roast"} if via == "restyle" else {})})

    fresh = last_card(fallback=via == "generate")
    assert old["message_id"] != fresh["message_id"]
    assert old["presentation_id"] != fresh["presentation_id"]
    assert old["data"]["artifact_id"] == fresh["data"]["artifact_id"]
    assert app.presentations.get(old["presentation_id"])["message_id"] == old["message_id"]
    latest = rpc.latest(app)
    assert latest["presentation_id"] == file_pid
    assert (latest["preview"] or latest)["presentation_id"] == fresh["presentation_id"]


async def test_stale_invitation_cannot_start_generation(app, invitation):
    ex = app.proactive_exits
    revision = ex.get(invitation)["card_revision"]
    with app.db.write() as c:
        c.execute("UPDATE proactive_exits SET card_revision=card_revision+1 WHERE item_id=?", (invitation,))
    rejected = await click(ex, invitation, "go", card_revision=revision)
    assert not rejected["accepted"] and rejected["reason"] == "stale_card"
    assert not app.db.one("SELECT 1 FROM proactive_action_attempts WHERE item_id=?", (invitation,))
    census.scan.assert_not_called()


async def test_previous_year_invitation_cannot_generate_this_year(app, offline_census):
    previous = legacy_invitation(app, clock.now_local().year - 1)
    ack = await click(app.proactive_exits, previous, "go")
    if ack["accepted"]:
        await run_of(app, previous)
        assert app.proactive_exits.get(previous)["progress"]["state"] == "failed"
    census.scan.assert_not_called()
    assert not app.db.one("SELECT 1 FROM messages WHERE role='tool' AND name='annual_report.generate'")


@pytest.mark.parametrize("failure", ["empty", "error"])
async def test_no_success_without_report(app, invitation, monkeypatch, failure):
    renderer = Mock(return_value="", side_effect=RpcError("internal", "无法渲染") if failure == "error" else None)
    monkeypatch.setattr(render, "render_html", renderer)
    ack = await click(app.proactive_exits, invitation, "go")
    await run_of(app, invitation)
    renderer.assert_called_once()
    assert app.proactive_exits.get(invitation)["progress"]["state"] == "failed"
    assert app.db.one("SELECT state FROM proactive_action_attempts WHERE attempt_id=?", (ack["attempt_id"],))["state"] == "failed"
    assert not app.db.one("SELECT 1 FROM presentations WHERE kind IN ('file','html_widget') AND message_id IS NOT NULL")
    assert not app.db.one("SELECT 1 FROM artifacts WHERE deleted=0")
