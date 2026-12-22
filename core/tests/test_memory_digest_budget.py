# 记忆整理（memory.digest）按 token 装一轮（用户 11-25 定）：消息全文进转录、USER.md 全文进提示词，不再按字数截断；
# 一轮装到 memory_writer 模型 input_max 扣掉提示词固定部分为止，装不下的留给下一轮；只有单条超过整轮预算才只截那一条。
from __future__ import annotations

import pytest
from conftest import finish, prompt_of, step_of

from pam.model import context_budget
from pam.model.context_budget import ContextBudget
from pam.model.tokens import estimate_text_budget


def _patch_input_max(monkeypatch, input_max: int) -> None:
    def fake_budget_for(cfg, model, learned_tokens=None):
        return ContextBudget(window=input_max * 2, reserve=0, trigger=input_max, hard=input_max * 2, input_max=input_max, keep_recent=0)

    monkeypatch.setattr(context_budget, "budget_for", fake_budget_for)


def _add_messages(app, contents: list[str]) -> list[str]:
    for content in contents:
        app.session_store.add_message("main", "user", content)
    return contents


def test_long_message_is_not_truncated(app):
    long_text = "我最近在准备马拉松，" + "每天早上跑十公里。" * 600
    assert len(long_text) > 1200
    _add_messages(app, [long_text])
    rows, _, _ = app.memory.window()
    assert [row["content"] for row in rows] == [long_text]


async def test_transcript_and_user_md_are_given_in_full(app, fake_llm):
    long_text = "我在杭州工作，" + "周末喜欢去西湖边骑车。" * 400
    profile_tail = "长期在意的事：家人健康（USER.md 末尾标记 ZZTAIL）"
    app.ws.write("USER.md", app.ws.read("USER.md").rstrip() + "\n" + "- 喜欢安静的咖啡馆\n" * 150 + profile_tail + "\n")
    _add_messages(app, [long_text])
    extract_prompts: list[str] = []

    def responder(messages, role, tools):
        if step_of(messages) == "memory/extract":
            extract_prompts.append(prompt_of(messages))
        return finish(claims=[])

    fake_llm.responder = responder
    await app.memory.consolidate()
    assert extract_prompts, "没有调抽取"
    assert long_text in extract_prompts[0]
    assert profile_tail in extract_prompts[0]


def test_round_is_filled_by_tokens_and_rest_left_for_next_round(app, monkeypatch):
    contents = _add_messages(app, [f"第{index}条：我今天去了第{index}家书店，买了一本关于城市规划的书。" * 5 for index in range(12)])
    per_message_tokens = estimate_text_budget(contents[0]) + app.memory.TRANSCRIPT_LINE_PREFIX_TOKENS
    monkeypatch.setattr(type(app.memory), "_transcript_token_budget", lambda self, items: per_message_tokens * 5 + 1)

    first_round, _, _ = app.memory.window()
    assert [row["content"] for row in first_round] == contents[:5]
    app.db.kv_set("memory.watermark", str(app.memory._window_max))

    second_round, _, _ = app.memory.window()
    assert [row["content"] for row in second_round] == contents[5:10]
    app.db.kv_set("memory.watermark", str(app.memory._window_max))

    third_round, _, _ = app.memory.window()
    assert [row["content"] for row in third_round] == contents[10:]


def test_budget_subtracts_fixed_prompt_parts(app, monkeypatch):
    _patch_input_max(monkeypatch, 200_000)
    before = app.memory._transcript_token_budget([])
    assert before < 200_000 - app.memory.DIGEST_PROMPT_OVERHEAD_TOKENS
    added = "\n" + "他喜欢在周末去山里徒步，" * 100
    app.ws.write("USER.md", app.ws.read("USER.md") + added)
    after = app.memory._transcript_token_budget([])
    assert before - after == pytest.approx(estimate_text_budget(added), abs=4)


def test_only_an_oversized_single_message_is_cut(app, monkeypatch, caplog):
    huge = "\n\n".join(f"第{index}段：今天和朋友聊了很久关于换工作的事情。" * 10 for index in range(40))
    small = "明天早上九点开会。"
    _add_messages(app, [huge, small])
    monkeypatch.setattr(type(app.memory), "_transcript_token_budget", lambda self, items: 600)

    with caplog.at_level("WARNING", logger="pam.memory"):
        first_round, _, _ = app.memory.window()
    assert len(first_round) == 1
    assert huge.startswith(first_round[0]["content"]) and len(first_round[0]["content"]) < len(huge)
    assert estimate_text_budget(first_round[0]["content"]) <= 600
    assert any("超过一轮预算" in record.getMessage() for record in caplog.records)

    app.db.kv_set("memory.watermark", str(app.memory._window_max))
    second_round, _, _ = app.memory.window()
    assert [row["content"] for row in second_round] == [small]


async def test_consolidate_runs_extra_rounds_until_backlog_is_empty(app, fake_llm, monkeypatch):
    contents = _add_messages(app, [f"第{index}件事：我打算学{index}种新菜。" * 4 for index in range(6)])
    per_message_tokens = estimate_text_budget(contents[0]) + app.memory.TRANSCRIPT_LINE_PREFIX_TOKENS
    monkeypatch.setattr(type(app.memory), "_transcript_token_budget", lambda self, items: per_message_tokens * 2 + 1)
    seen_transcripts: list[str] = []

    def responder(messages, role, tools):
        if step_of(messages) == "memory/extract":
            seen_transcripts.append(prompt_of(messages))
        return finish(claims=[])

    fake_llm.responder = responder
    result = await app.memory.consolidate()
    assert result["rounds"] == 3
    assert len(seen_transcripts) == 3
    for round_index, transcript in enumerate(seen_transcripts):
        for message_index, content in enumerate(contents):
            assert (content in transcript) == (message_index // 2 == round_index)
