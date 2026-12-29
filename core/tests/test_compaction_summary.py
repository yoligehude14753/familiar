# 会话压缩的结构化摘要（turn/compaction_summary.py，docs/design/context-budget.md §7.3）：序列化、取上次摘要、首次 / 增量提示词、分段逐段增量、截断报错、六节文字。
# 模型调用全部 mock：kind_call.plan / kind_call.chat 换成假的，不发真实请求。
import json

import pytest

from pam.model import kind_call
from pam.model.llm import LLMError, LLMResult
from pam.turn import compaction_summary as summary_module


def describe_attachment(attachment, lang):
    return f"〔附件 {attachment.get('name')} {lang}〕"


def full_structured_result():
    return {
        "goal": ["把订单 #A-1024 退款"],
        "constraints_preferences": ["只用中文"],
        "progress": {"done": ["查到订单"], "in_progress": ["提交退款 未完成"], "blocked": []},
        "key_decisions": [{"decision": "走原路退回", "rationale": "用户要求"}],
        "next_steps": ["等商家确认", "告诉用户结果"],
        "critical_context": ["https://example.com/order/A-1024"],
    }


class FakeModelCalls:
    """记下每次 chat 的消息，按顺序吐出预设的结果。"""

    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    plan_result = kind_call.Plan(None, None, False, 100000)

    async def plan(self, app, kcfg, *, role, model=None, schema=None, with_input_max=False, auto_expanded=False):
        return self.plan_result

    async def chat(self, llm, cfg, messages, *, role, **kwargs):
        self.calls.append({"messages": messages, "role": role, "kwargs": kwargs})
        return self.results.pop(0) if len(self.results) > 1 else self.results[0]


@pytest.fixture
def fake_calls(monkeypatch, app):
    def install(results):
        fake = FakeModelCalls(results)
        monkeypatch.setattr(summary_module.kind_call, "plan", fake.plan)
        monkeypatch.setattr(summary_module.kind_call, "chat", fake.chat)
        return fake
    return install


def json_result(data, finish_reason="stop"):
    return LLMResult(text=json.dumps(data, ensure_ascii=False), model="fake-model", finish_reason=finish_reason)


def test_serialize_rows_format_and_tool_result_truncation():
    long_result = "开" + "x" * 2499
    rows = [
        {"role": "user", "content": "帮我看下订单", "meta": json.dumps({"attachments": [{"name": "a.png"}]})},
        {"role": "assistant", "content": "好的", "tool_calls": json.dumps([{"id": "c1", "function": {"name": "order.get", "arguments": json.dumps({"id": "A-1024", "full": True})}}]), "meta": "{}"},
        {"role": "tool", "name": "order.get", "content": long_result, "meta": None},
        {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "noop", "arguments": "{}"}}], "meta": {}},
    ]
    items = summary_module.serialize_rows(rows, "zh", describe_attachment)
    assert items[0] == "[用户]: 帮我看下订单\n〔附件 a.png zh〕"
    assert items[1] == "[助手]: 好的"
    assert items[2] == '[助手调用工具]: order.get(id="A-1024", full=true)'
    assert items[3].startswith("[工具结果 order.get]: 开" + "x" * 1999 + "\n\n")
    assert items[3].endswith("（还有 500 字被省略）")
    assert "x" * 2000 not in items[3]
    assert items[4] == "[助手调用工具]: noop()"
    assert len(items) == 5

    english_items = summary_module.serialize_rows(rows, "en", describe_attachment)
    assert english_items[0].startswith("[User]: ")
    assert english_items[1] == "[Assistant]: 好的"
    assert english_items[2].startswith("[Assistant tool calls]: ")
    assert english_items[3].startswith("[Tool result order.get]: ")
    assert english_items[3].endswith("[... 500 more characters truncated]")


def test_serialize_rows_short_tool_result_untouched():
    rows = [{"role": "tool", "name": "", "content": "y" * 2000, "meta": "{}"}]
    assert summary_module.serialize_rows(rows, "zh", describe_attachment) == ["[工具结果]: " + "y" * 2000]


def test_serialize_rows_skips_hidden_and_compaction_rows():
    rows = [
        {"role": "user", "content": "[早前对话摘要]\n旧摘要", "meta": json.dumps({"hidden": True, "compaction": True})},
        {"role": "user", "content": "隐藏的系统话", "meta": json.dumps({"hidden": True})},
        {"role": "user", "content": "摘要行但没标隐藏", "meta": {"compaction": True}},
        {"role": "user", "content": "真问题", "meta": "{}"},
    ]
    assert summary_module.serialize_rows(rows, "zh", describe_attachment) == ["[用户]: 真问题"]


def test_previous_summary_of_takes_latest_and_drops_summary_rows():
    rows = [
        {"message_id": "m1", "role": "user", "content": "[早前对话摘要]\n第一次摘要", "meta": json.dumps({"hidden": True, "compaction": True})},
        {"message_id": "m2", "role": "user", "content": "问题", "meta": "{}"},
        {"message_id": "m3", "role": "user", "content": "[早前对话摘要]\n## 目标\n- 第二次", "meta": {"hidden": True, "compaction": True}},
        {"message_id": "m4", "role": "assistant", "content": "回答", "meta": None},
    ]
    summary, remaining = summary_module.previous_summary_of(rows)
    assert summary == "## 目标\n- 第二次"
    assert [row["message_id"] for row in remaining] == ["m2", "m4"]

    assert summary_module.previous_summary_of(rows[1:2]) == (None, rows[1:2])


def test_render_summary_six_sections_zh_and_en():
    text = summary_module.render_summary(full_structured_result(), "zh")
    assert text.splitlines()[0] == "## 目标"
    for heading in ("## 约束与偏好", "## 进度", "### 已完成", "### 进行中", "### 受阻", "## 关键决定", "## 下一步", "## 关键上下文"):
        assert heading in text
    assert "- [x] 查到订单" in text
    assert "- [ ] 提交退款 未完成" in text
    assert "### 受阻\n（无）" in text
    assert "- **走原路退回**: 用户要求" in text
    assert "1. 等商家确认\n2. 告诉用户结果" in text
    assert "- https://example.com/order/A-1024" in text

    sparse_text = summary_module.render_summary({"goal": ["只填了目标"]}, "en")
    for heading in ("## Goal", "## Constraints & Preferences", "## Progress", "### Done", "### In Progress", "### Blocked",
                    "## Key Decisions", "## Next Steps", "## Critical Context"):
        assert heading in sparse_text
    assert sparse_text.count("(none)") == 7
    # 全部规范化后为空 → 空串（不能拿空摘要当检查点清掉历史）
    assert summary_module.render_summary({}, "en") == ""
    assert summary_module.render_summary({"progress": {"done": [], "in_progress": ["  "], "blocked": []},
                                          "key_decisions": [{"decision": "", "rationale": " "}]}, "zh") == ""


async def test_summarize_first_time_uses_compaction_prompt(app, fake_calls, monkeypatch):
    templates = []
    render = summary_module.prompts.render

    def spy(name, **kw):
        templates.append(name)
        return render(name, **kw)

    monkeypatch.setattr(summary_module.prompts, "render", spy)
    fake = fake_calls([json_result(full_structured_result())])
    text = await summary_module.summarize(app, ["[用户]: 退款 #A-1024"], None, lang="zh")
    assert text.startswith("## 目标\n- 把订单 #A-1024 退款")
    assert len(fake.calls) == 1
    call = fake.calls[0]
    system, user = call["messages"][0]["content"], call["messages"][-1]["content"]
    assert call["role"] == "compaction"
    assert "<previous-summary>" not in system
    assert "steps/compaction" in templates and "steps/compaction_update" not in templates
    assert "<conversation>\n[用户]: 退款 #A-1024\n</conversation>" in user
    assert call["kwargs"]["max_tokens"] == summary_module.SUMMARY_OUTPUT_MAX_TOKENS


async def test_summarize_with_previous_summary_uses_update_prompt(app, fake_calls):
    fake = fake_calls([json_result(full_structured_result())])
    await summary_module.summarize(app, ["[用户]: 新消息"], "## 目标\n- 旧目标", lang="zh")
    system = fake.calls[0]["messages"][0]["content"]
    assert "<previous-summary>\n## 目标\n- 旧目标\n</previous-summary>" in system


async def test_summarize_segments_are_incremental(app, fake_calls, monkeypatch):
    first = full_structured_result()
    second = dict(full_structured_result(), goal=["第二段目标"])
    third = dict(full_structured_result(), goal=["第三段目标"])
    fake = fake_calls([json_result(first), json_result(second), json_result(third)])
    async def small_budget(app, previous_summary):
        return 30

    monkeypatch.setattr(summary_module, "_segment_budget", small_budget)
    items = [f"[用户]: 第{index}条 " + "内容" * 15 for index in range(3)]
    text = await summary_module.summarize(app, items, None, lang="zh")
    assert len(fake.calls) == 3
    systems = [call["messages"][0]["content"] for call in fake.calls]
    assert "<previous-summary>" not in systems[0]
    assert summary_module.render_summary(first, "zh") in systems[1]
    assert summary_module.render_summary(second, "zh") in systems[2]
    users = [call["messages"][-1]["content"] for call in fake.calls]
    assert all(f"第{index}条" in users[index] for index in range(3))
    assert text == summary_module.render_summary(third, "zh")


async def test_summarize_length_truncation_raises(app, fake_calls):
    fake_calls([json_result(full_structured_result(), finish_reason="length")])
    with pytest.raises(LLMError, match="截断"):
        await summary_module.summarize(app, ["[用户]: 你好"], None, lang="zh")


async def test_summarize_non_json_raises(app, fake_calls):
    fake_calls([LLMResult(text="我来总结一下……", model="fake-model", finish_reason="stop")])
    with pytest.raises(LLMError):
        await summary_module.summarize(app, ["[用户]: 你好"], None, lang="zh")


async def test_summarize_all_empty_sections_raises(app, fake_calls):
    """模型交出合法 JSON 但六节全空：不能当成功摘要返回，按失败抛 LLMError。"""
    empty = {"goal": [], "constraints_preferences": [], "progress": {"done": [], "in_progress": [], "blocked": []},
             "key_decisions": [], "next_steps": [], "critical_context": []}
    fake_calls([json_result(empty)])
    with pytest.raises(LLMError, match="压缩摘要是空的"):
        await summary_module.summarize(app, ["[用户]: 你好"], None, lang="zh")


async def test_summarize_passes_schema_when_plan_allows_it(app, fake_calls):
    fake = fake_calls([json_result(full_structured_result())])
    fake.plan_result = kind_call.Plan(None, summary_module.RESPONSE_FORMAT, True, 100000)
    await summary_module.summarize(app, ["[用户]: 你好"], None, lang="en")
    assert fake.calls[0]["kwargs"]["response_format"] == summary_module.RESPONSE_FORMAT


async def test_summarize_prompt_mode_writes_shape_into_user_message(app, fake_calls):
    fake = fake_calls([json_result(full_structured_result())])
    await summary_module.summarize(app, ["[用户]: 你好"], None, lang="zh")
    assert "response_format" not in fake.calls[0]["kwargs"]
    user = fake.calls[0]["messages"][-1]["content"]
    assert all(f'"{field}"' in user for field in summary_module.SUMMARY_SCHEMA["required"])


async def test_segment_budget_uses_plan_input_max(app, fake_calls):
    fake_calls([json_result(full_structured_result())])
    budget = await summary_module._segment_budget(app, None)
    assert summary_module.MIN_SEGMENT_TOKENS < budget < 100000


async def test_kind_call_plan_with_input_max_matches_context_budget(app):
    from pam.model.context_budget import budget_for
    from pam.model.llm_kinds import kind_cfg

    kcfg = kind_cfg(app, summary_module.KIND)
    plan_without = await kind_call.plan(app, kcfg, role="compaction")
    plan_with = await kind_call.plan(app, kcfg, role="compaction", with_input_max=True)
    assert plan_without.input_max is None
    chosen_model = plan_with.model or app.cfg.model_for("compaction")
    assert plan_with.input_max == budget_for(app.cfg, chosen_model).input_max


async def test_summarize_empty_intermediate_segment_raises_immediately_and_keeps_previous_summary(app, fake_calls, monkeypatch):
    """第 1 段全空必须立刻失败：不能丢掉上一份摘要、拿第 2 段的结果当整段摘要继续压历史。"""
    empty = {"goal": [], "constraints_preferences": [], "progress": {"done": [], "in_progress": [], "blocked": []},
             "key_decisions": [], "next_steps": [], "critical_context": []}
    second = dict(full_structured_result(), goal=["第二段目标"])
    fake = fake_calls([json_result(empty), json_result(second)])

    async def small_budget(app, previous_summary):
        return 30

    monkeypatch.setattr(summary_module, "_segment_budget", small_budget)
    items = [f"[用户]: 第{index}条 " + "内容" * 15 for index in range(3)]
    with pytest.raises(LLMError, match="压缩摘要是空的"):
        await summary_module.summarize(app, items, "## 目标\n- 旧摘要还在", lang="zh")
    assert len(fake.calls) == 1  # 第 1 段空就停，绝不调用第 2 段
    system = fake.calls[0]["messages"][0]["content"]
    assert "<previous-summary>\n## 目标\n- 旧摘要还在\n</previous-summary>" in system


async def test_summarize_empty_items_aborts_before_calling_model(app, fake_calls):
    fake = fake_calls([json_result(full_structured_result())])
    with pytest.raises(LLMError, match="压缩摘要是空的"):
        await summary_module.summarize(app, [], None, lang="zh")
    assert fake.calls == []


async def test_summarize_empty_segment_rejected_directly(app, fake_calls):
    blank = {"goal": [], "constraints_preferences": [], "progress": {"done": [], "in_progress": [], "blocked": []},
             "key_decisions": [], "next_steps": [], "critical_context": []}
    fake = fake_calls([json_result(blank)])
    with pytest.raises(LLMError, match="压缩摘要是空的"):
        await summary_module._summarize_segment(app, ["[用户]: 你好"], "旧摘要", "zh")
    assert len(fake.calls) == 1
    fake2 = fake_calls([json_result(full_structured_result())])
    with pytest.raises(LLMError, match="压缩摘要是空的"):
        await summary_module._summarize_segment(app, [], None, "zh")
    assert fake2.calls == []
