# 会话压缩的结构化摘要（docs/design/context-budget.md §7.3）：序列化要压的库行 → 交模型出六节 JSON → 拼成文字。
# 序列化照 pi serializeConversation（MIT，见 prompts/THIRD_PARTY_NOTICES.md）：[用户]: / [助手]: / [助手调用工具]: / [工具结果 name]:，
#   防止摘要模型把对话「接着说下去」；工具结果只留开头 2000 字（pi TOOL_RESULT_MAX_CHARS，唯一保留的截断）。
# 增量：上一次的摘要不再当普通消息重喂，而是放进 <previous-summary> 用 steps/compaction_update 合并；
#   输入放不下摘要模型的 input_max 时按 token 分段，第 i 段以第 i-1 段的结果为上一次摘要，天然不用再合并。
# 输出不设 max_tokens（照 pi）；上游报 finish_reason == "length"（被截断）算失败，不把半截摘要当检查点。
from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any, Callable

from .. import prompts
from ..model import kind_call, llm_json
from ..model.llm import LLMError, LLMResult
from ..model.llm_kinds import kind_cfg
from ..model.segments import split_by_budget
from ..model.tokens import estimate_text_budget

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.compaction_summary")

KIND = "chat.compaction"
ROLE = "compaction"
TOOL_RESULT_MAX_CHARS = 2000
SUMMARY_MESSAGE_PREFIXES = ("[早前对话摘要]\n", "[早前对话摘要]")  # turn_compaction 写摘要行时加的标题，取上一次摘要时去掉
MIN_SEGMENT_TOKENS = 1000  # 扣掉提示词和上一次摘要后预算再小也按这个分段，免得切成一字一段

_LABELS = {
    "zh": {"user": "[用户]", "assistant": "[助手]", "tool_calls": "[助手调用工具]", "tool_result": "[工具结果 {name}]",
           "tool_result_unnamed": "[工具结果]", "omitted": "（还有 {count} 字被省略）"},
    "en": {"user": "[User]", "assistant": "[Assistant]", "tool_calls": "[Assistant tool calls]", "tool_result": "[Tool result {name}]",
           "tool_result_unnamed": "[Tool result]", "omitted": "[... {count} more characters truncated]"},
}

_HEADINGS = {
    "zh": {"goal": "目标", "constraints_preferences": "约束与偏好", "progress": "进度", "done": "已完成", "in_progress": "进行中",
           "blocked": "受阻", "key_decisions": "关键决定", "next_steps": "下一步", "critical_context": "关键上下文", "none": "（无）"},
    "en": {"goal": "Goal", "constraints_preferences": "Constraints & Preferences", "progress": "Progress", "done": "Done",
           "in_progress": "In Progress", "blocked": "Blocked", "key_decisions": "Key Decisions", "next_steps": "Next Steps",
           "critical_context": "Critical Context", "none": "(none)"},
}

_STRING_LIST = {"type": "array", "items": {"type": "string"}}
SUMMARY_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "goal": _STRING_LIST,
        "constraints_preferences": _STRING_LIST,
        "progress": {
            "type": "object",
            "properties": {"done": _STRING_LIST, "in_progress": _STRING_LIST, "blocked": _STRING_LIST},
            "required": ["done", "in_progress", "blocked"],
            "additionalProperties": False,
        },
        "key_decisions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"decision": {"type": "string"}, "rationale": {"type": "string"}},
                "required": ["decision", "rationale"],
                "additionalProperties": False,
            },
        },
        "next_steps": _STRING_LIST,
        "critical_context": _STRING_LIST,
    },
    "required": ["goal", "constraints_preferences", "progress", "key_decisions", "next_steps", "critical_context"],
    "additionalProperties": False,
}
RESPONSE_FORMAT = {"type": "json_schema", "json_schema": {"name": "compaction_summary", "strict": True, "schema": SUMMARY_SCHEMA}}


def _labels(lang: str) -> dict[str, str]:
    return _LABELS["en" if lang == "en" else "zh"]


def _meta_of(row: dict) -> dict:
    raw = row.get("meta")
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw or "{}")
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _clip_tool_result(text: str, lang: str) -> str:
    """工具结果只留开头 TOOL_RESULT_MAX_CHARS 字，后面标还有多少字被省略（pi truncateForSummary）。"""
    if len(text) <= TOOL_RESULT_MAX_CHARS:
        return text
    omitted_count = len(text) - TOOL_RESULT_MAX_CHARS
    return text[:TOOL_RESULT_MAX_CHARS] + "\n\n" + _labels(lang)["omitted"].format(count=omitted_count)


def _tool_call_texts(raw_tool_calls: Any) -> list[str]:
    """库里 tool_calls（OpenAI 形状的 JSON 串或列表）→ ["name(key=值, …)", …]，参数值按 JSON 写（同 pi）。"""
    if not raw_tool_calls:
        return []
    try:
        calls = json.loads(raw_tool_calls) if isinstance(raw_tool_calls, str) else raw_tool_calls
    except ValueError:
        return []
    texts = []
    for call in calls if isinstance(calls, list) else []:
        if not isinstance(call, dict):
            continue
        function = call.get("function") if isinstance(call.get("function"), dict) else call
        name = str(function.get("name") or "")
        raw_arguments = function.get("arguments")
        try:
            arguments = json.loads(raw_arguments) if isinstance(raw_arguments, str) else (raw_arguments or {})
        except ValueError:
            arguments = raw_arguments
        if isinstance(arguments, dict):
            arguments_text = ", ".join(f"{key}={json.dumps(value, ensure_ascii=False)}" for key, value in arguments.items())
        else:
            arguments_text = str(arguments or "")
        texts.append(f"{name}({arguments_text})")
    return texts


def _attachment_lines(meta: dict, lang: str, describe: Callable[[Any, str], str]) -> str:
    attachments = meta.get("attachments") or []
    return "".join("\n" + describe(attachment, lang) for attachment in attachments if attachment)


def serialize_rows(rows: list[dict], lang: str, describe: Callable[[Any, str], str]) -> list[str]:
    """库行 → 每条一项的文字（按时间顺序）。隐藏消息和上一次的压缩摘要不进；附件只以 describe(附件, lang) 的说明行进。
    助手同时有正文和工具调用时出两项（正文一项、调用一项），同 pi。"""
    labels = _labels(lang)
    items: list[str] = []
    for row in rows:
        meta = _meta_of(row)
        if meta.get("hidden") or meta.get("compaction"):
            continue
        role = row.get("role")
        content = str(row.get("content") or "")
        attachments = _attachment_lines(meta, lang, describe)
        if role == "user":
            text = (content + attachments).strip()
            if text:
                items.append(f"{labels['user']}: {text}")
        elif role == "assistant":
            text = (content + attachments).strip()
            if text:
                items.append(f"{labels['assistant']}: {text}")
            call_texts = _tool_call_texts(row.get("tool_calls"))
            if call_texts:
                items.append(f"{labels['tool_calls']}: {'; '.join(call_texts)}")
        elif role == "tool":
            text = (content + attachments).strip()
            if text:
                name = str(row.get("name") or "")
                label = labels["tool_result"].format(name=name) if name else labels["tool_result_unnamed"]
                items.append(f"{label}: {_clip_tool_result(text, lang)}")
    return items


def previous_summary_of(rows: list[dict]) -> tuple[str | None, list[dict]]:
    """最近一条 meta.compaction 行的摘要正文（去掉「[早前对话摘要]」标题），和去掉所有摘要行后的 rows；没有摘要行时摘要为 None。"""
    summary: str | None = None
    remaining: list[dict] = []
    for row in rows:
        if _meta_of(row).get("compaction"):
            text = str(row.get("content") or "")
            for prefix in SUMMARY_MESSAGE_PREFIXES:
                if text.startswith(prefix):
                    text = text[len(prefix):]
                    break
            summary = text.strip() or None
            continue
        remaining.append(row)
    return summary, remaining


def _string_list(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return [text for text in (str(item).strip() for item in value if item is not None) if text]


def _decision_list(value: Any) -> list[tuple[str, str]]:
    decisions = []
    for item in value if isinstance(value, list) else []:
        if isinstance(item, dict):
            decision, rationale = str(item.get("decision") or "").strip(), str(item.get("rationale") or "").strip()
        else:
            decision, rationale = str(item or "").strip(), ""
        if decision or rationale:
            decisions.append((decision, rationale))
    return decisions


def render_summary(data: dict, lang: str) -> str:
    """六节结构 → 文字：## 目标 / ## 约束与偏好 / ## 进度（### 已完成 / ### 进行中 / ### 受阻）/ ## 关键决定 / ## 下一步 / ## 关键上下文；空节写（无）。
    全部六节（含进度三小项和关键决定）规范化后都为空时返回空串：空摘要不能当检查点把历史悄悄清掉。"""
    headings = _HEADINGS["en" if lang == "en" else "zh"]
    none_line = headings["none"]

    def bullets(lines: list[str], marker: str = "- ") -> list[str]:
        return [marker + line for line in lines] if lines else [none_line]

    progress = data.get("progress") if isinstance(data.get("progress"), dict) else {}
    goal = _string_list(data.get("goal"))
    constraints = _string_list(data.get("constraints_preferences"))
    done = _string_list(progress.get("done"))
    in_progress = _string_list(progress.get("in_progress"))
    blocked = _string_list(progress.get("blocked"))
    decisions = _decision_list(data.get("key_decisions"))
    next_steps = _string_list(data.get("next_steps"))
    critical = _string_list(data.get("critical_context"))
    if not any((goal, constraints, done, in_progress, blocked, decisions, next_steps, critical)):
        return ""
    decision_lines = [f"- **{decision}**: {rationale}" if rationale else f"- **{decision}**" for decision, rationale in decisions]
    sections = [
        f"## {headings['goal']}", *bullets(goal), "",
        f"## {headings['constraints_preferences']}", *bullets(constraints), "",
        f"## {headings['progress']}",
        f"### {headings['done']}", *bullets(done, "- [x] "), "",
        f"### {headings['in_progress']}", *bullets(in_progress, "- [ ] "), "",
        f"### {headings['blocked']}", *bullets(blocked), "",
        f"## {headings['key_decisions']}", *(decision_lines or [none_line]), "",
        f"## {headings['next_steps']}", *([f"{index}. {step}" for index, step in enumerate(next_steps, 1)] or [none_line]), "",
        f"## {headings['critical_context']}", *bullets(critical),
    ]
    return "\n".join(sections).strip()


def _step_task(previous_summary: str | None) -> str:
    if previous_summary:
        return prompts.render("steps/compaction_update", previous_summary=previous_summary).strip()
    return prompts.render("steps/compaction").strip()


def _system_prompt(previous_summary: str | None) -> str:
    # 用管线步骤的块集拼（身份 / 基本规矩 / 本步任务 / 怎么交结果）；人物记录那块是读写人物页的规矩，摘要用不上
    return prompts.assemble("pipeline_step", {
        "workflow": "context", "step": "compaction_update" if previous_summary else "compaction",
        "task": _step_task(previous_summary), "pipeline_map": "",
        "example": json.dumps(llm_json.shape_of(SUMMARY_SCHEMA), ensure_ascii=False)[:1500], "no_change_hint": "",
    }, skip={"pipeline_step/person_records"})


def _user_message(items: list[str]) -> str:
    return "<conversation>\n" + "\n\n".join(items) + "\n</conversation>\n\n直接输出本步结果的 JSON 对象。"


def _reject_truncated(result: LLMResult) -> None:
    if result.finish_reason == "length":
        raise LLMError("压缩摘要被截断（finish_reason=length），不用半截摘要")


async def _summarize_segment(app: "App", items: list[str], previous_summary: str | None, lang: str) -> str:
    """一段一次调用：经 kind_call.ask_json（选模型、能带 schema 就带、不能就写进提示词、取 JSON 按 schema 校验、不合格重问）→ 拼文字。
    空输入不调模型；每段拼出来为空立即失败（不能把第 1 段丢掉、拿第 2 段的结果当整段摘要继续压）。"""
    if not items:
        raise LLMError("压缩摘要是空的")
    kcfg = kind_cfg(app, KIND)
    messages = [{"role": "system", "content": _system_prompt(previous_summary)}, {"role": "user", "content": _user_message(items)}]
    data = await kind_call.ask_json(app, kcfg, messages, role=kcfg.role or ROLE, schema=RESPONSE_FORMAT, on_result=_reject_truncated)
    if not isinstance(data, dict):
        raise LLMError("压缩摘要没有交出合格的 JSON 对象")
    summary_text = render_summary(data, lang)
    log.info("压缩摘要：%d 条输入、%s上一次摘要 → %d 字", len(items), "带" if previous_summary else "不带", len(summary_text))
    if not summary_text:
        raise LLMError("压缩摘要是空的")
    return summary_text


async def _segment_budget(app: "App", previous_summary: str | None) -> int:
    """一段对话能占的 token：摘要模型的 input_max 扣掉系统提示（含上一次摘要）的估算。"""
    kcfg = kind_cfg(app, KIND)
    plan = await kind_call.plan(app, kcfg, role=kcfg.role or ROLE, with_input_max=True)
    overhead = estimate_text_budget(_system_prompt(previous_summary))
    return max(MIN_SEGMENT_TOKENS, (plan.input_max or 0) - overhead)


async def summarize(app: "App", items: list[str], previous_summary: str | None, *, lang: str) -> str:
    """items = serialize_rows 的结果。首次用 steps/compaction，有上一次摘要用 steps/compaction_update；
    放不下 input_max 时分段，逐段增量更新（第 i 段的上一次摘要是第 i-1 段的结果）。失败抛 LLMError（含输出被截断）。"""
    if not items:
        raise LLMError("压缩摘要是空的")
    segments = split_by_budget(items, await _segment_budget(app, previous_summary)) or [[]]
    if len(segments) > 1:
        log.info("压缩输入放不下摘要模型的预算，分 %d 段逐段增量摘要", len(segments))
    summary = previous_summary
    for segment in segments:
        summary = await _summarize_segment(app, segment, summary, lang)
    if not summary:
        raise LLMError("压缩摘要是空的")
    return summary
