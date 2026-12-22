# restraint（companion §5.1、P15）：回复里的承诺不再按词表检测、补步、记账（F-01）；克制块进主聊天、旁聊。
# 跑：PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_restraint.py
from __future__ import annotations

import json

from conftest import tool_call

from pam import prompts

CRON = dict(title="交房租", prompt="提醒他交房租", schedule_key="runonce@2099-11-01T09:00")


def ledger(app) -> list[dict]:
    p = app.cfg.data_dir / "promises.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def hidden_checks(app) -> list[dict]:
    return app.db.all("SELECT content FROM messages WHERE meta LIKE '%promise_check%'")


async def test_reply_is_not_scanned_for_promise_words(app, fake_llm):
    """F-01：回复里说了「我提醒你」、这一轮没建任务，程序不再按词表补一步，也不再记 promises.jsonl；答应了就当场建写在系统提示里。"""
    fake_llm.push("好，明天早上我提醒你交房租。")
    res = await app.agent.run_turn("明天要交房租", session_id="main")
    assert not hidden_checks(app) and len(fake_llm.calls) == 1 and len(res["message_ids"]) == 1 and ledger(app) == []
    system = fake_llm.calls[0]["messages"][0]["content"]
    assert "答应的事要有工具兜底，没有就别答应" in system and "不要只是答应记着" in system


async def test_promise_with_task_leaves_no_ledger(app, fake_llm):
    fake_llm.push(tool_call("cron.add", **CRON), "好，明天早上我提醒你。")
    await app.agent.run_turn("明天要交房租", session_id="main")
    assert not hidden_checks(app) and len(fake_llm.calls) == 2 and len(app.tasks.list()) == 1 and ledger(app) == []


def test_old_promise_keys_in_override_are_ignored(app):
    """旧覆盖文件里留着被删的键不报错、不读（HARD-RULES-PLAN 第七条）。"""
    from pam.base import design

    pol = design.policy("restraint")
    assert pol.get("promise.patterns") is None and pol.get("promise.covered_overlap") is None and pol.get("promise.review.lookback_h") == 24
    assert design.check() == []


def test_restraint_block_in_chat_layouts():
    # 0.3.9.5 提示词瘦身后 shared/restraint、writing_style_follow_ups 并入 shared/writing_style（一次只问一个问题、多大的事做多大在 shared/tools）
    for lay in ("user_chat", "side_chat"):
        bs = prompts.blocks_of(lay)
        assert bs.index("shared/tools") < bs.index("shared/writing_style") < bs.index("shared/formatting")
        assert "shared/restraint" not in bs and "shared/writing_style_follow_ups" not in bs
    style, tools = prompts.load("blocks/shared/writing_style"), prompts.load("blocks/shared/tools")
    assert "先接住他说的那件事，不评判、不急着列方案" in style and "不把聊天变成任务" in style and "结尾要追问，只问一件" in style
    assert "他问多大的事就做多大" in tools and "一次只问一个问题" in tools


async def test_second_question_is_not_cut(app, fake_llm):
    # F-02：一条回复里问了两个问题，程序不再把第二个删掉；「一次只问一个问题」只在提示词里说
    from pam.base import design
    d = design.design_dir() / "policies"
    d.mkdir(parents=True, exist_ok=True)
    (d / "restraint.toml").write_text("[questions]\nmax = 1\nstrip = true\n", encoding="utf-8")  # 线上覆盖文件里留着旧键：不读、不报错
    text = "恭喜！是哪个 offer？什么时候入职、待遇如何？"
    try:
        fake_llm.push(text)
        res = await app.agent.run_turn("我拿到 offer 了", session_id="main")
    finally:
        (d / "restraint.toml").unlink()
    assert res["text"] == text


async def test_reply_is_sent_as_written(app, fake_llm):
    # R-13：回复里写到工具名、内部词的句子不再由程序删；「不对他提工具名和内部 id」只在提示词「写作风格」里说一遍
    from pam.base import design
    d = design.design_dir() / "policies"
    d.mkdir(parents=True, exist_ok=True)
    (d / "reply.toml").write_text('[leak]\nstrip = true\nwords = ["\\\\bend_turn\\\\b"]\n', encoding="utf-8")  # 线上覆盖文件里留着旧键：不读、不报错
    text = "cron.add 是建定时任务用的工具，end_turn 是结束这一轮用的记号。The user asked about tools. 你想了解哪一个？"
    try:
        fake_llm.push(text)
        res = await app.agent.run_turn("你平时用什么建提醒", session_id="main")
    finally:
        (d / "reply.toml").unlink()
    assert res["text"] == text


async def test_empty_chitchat_is_not_acknowledged_by_a_fake_reaction(app, fake_llm):
    fake_llm.push("")
    res = await app.agent.run_turn("haha thanks", session_id="main", max_steps=1)
    assert res["status"] == "error" and res["error_kind"] == "empty_reply"
    assert not app.db.one("SELECT 1 FROM message_reactions WHERE message_id=? AND by='assistant'", (res["user_mid"],))


def test_workspace_write_is_atomic(tmp_path, monkeypatch):
    """写到一半出错（磁盘满、被杀）：旧文件原样留着，也不留临时文件。"""
    import os

    import pytest

    from pam.store import workspace as wsmod

    ws = wsmod.Workspace(tmp_path)
    ws.write("MEMORY.md", "# MEMORY\n- 旧的\n")

    def full(*a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(wsmod.os, "fsync", full)
    with pytest.raises(OSError):
        ws.write("MEMORY.md", "# MEMORY\n- 新的\n")
    assert ws.read("MEMORY.md") == "# MEMORY\n- 旧的\n" and os.listdir(tmp_path) == ["MEMORY.md"]
    monkeypatch.undo()
    ws.write("MEMORY.md", "# MEMORY\n- 新的\n")
    assert ws.read("MEMORY.md") == "# MEMORY\n- 新的\n" and os.listdir(tmp_path) == ["MEMORY.md"]
