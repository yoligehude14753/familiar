# Gemini / Hermes / Cline + 十家 JSONL 源 v5.0 单测：契约 v4.2 §1「多 Session + 逐轮 UsageSlice」。
# 夹具全部在 tmp_path 里现造（最小但结构真实），不读真实 $HOME、不写死本机路径。
# 覆盖：
#   - §1.2 十三个处理器一律 `list[Session]`，脏输入 / 空文件 / 目录 / 不存在 → `[]` 且永不抛（I6）；
#   - §1.3.2 逐轮切片 + 该轮自己的模型名；I1 `usage == usage_of(slices)`；`Session.long_context` 恒 False；
#   - §1.3.3 占位模型（`<synthetic>` / `unknown`）的轮次不进切片不进 usage；
#   - §1.3.4 估算轮不造假切片（Cline / Muse 这类没 usage 的源 estimated=True 且 slices 为空）；
#   - I3 单轮 250K 缓存读 → 那一片 long_context=True，同一会话的小轮仍 False；
#   - I4 30 轮 × 8K（合计 240K > 200K 阈值）→ 0 条 long_context=True 切片（2,144 场虚高的根因回归）；
#   - I5 同一个 `message.id` 的流式重复行只收一份 usage（取 total 大者），turns 不虚增；
#   - **Hermes 根因回归**：真实文件的字段是 `session_id` + `session_start` + `last_updated`，`messages[]` 里
#     **没有**任何时间字段（不是 `created_at`）→ 修复前这类文件整份被年份过滤丢掉、扫出 0 条 Session；
#   - 既有格式不退化：Cline 的两种外形（裸数组 / {messages}）、Kimi 的两个根目录都仍能出 Session。
from __future__ import annotations

import json
import os
import inspect
from datetime import datetime
from pathlib import Path
from typing import get_type_hints
from zoneinfo import ZoneInfo

from pam.agent_ingest import sources
from pam.annual_report.parsers import gemini, jsonl_generic
from pam.annual_report.types import Session, usage_of

TZ = ZoneInfo("Asia/Shanghai")
YEAR = 2026
CLAUDE_THRESHOLD = 200_000  # pricing.long_threshold("claude-sonnet-4-5")：Claude 4/5 族 = 200K


def epoch(text: str) -> float:
    """ISO 串 → epoch 秒（算期望值用）。"""
    return datetime.fromisoformat(text).timestamp()


def millis(text: str) -> int:
    """ISO 串 → 毫秒时间戳（Cline 的 ts 是毫秒）。"""
    return int(epoch(text) * 1000)


def write_json(path: Path, doc) -> Path:
    """整份 JSON 夹具（Gemini / Hermes / Cline 三家的文档型会话）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return path


def write_jsonl(path: Path, rows: list) -> Path:
    """一行一个 JSON 的夹具（十家 jsonl 源）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    return path


def pin_mtime(path: Path, stamp: str = "2026-06-01T12:00:00+08:00") -> Path:
    """把 mtime 钉在目标年内：行内没有时间戳的源（Grok / 无 ts 的 Cline）靠它判年。"""
    at = epoch(stamp)
    os.utime(path, (at, at))
    return path


def one(sessions) -> Session:
    """夹具应当且只应当产出一条 Session；形状不对时给出人话断言。"""
    assert isinstance(sessions, list), f"处理器必须返回 list，实际 {type(sessions).__name__}"
    assert len(sessions) == 1, f"期望 1 条 Session，实际 {len(sessions)} 条"
    return sessions[0]


# 十三个处理器：两条整份 JSON 的家族 + 十家 jsonl（键 = 发现表 source.id）
HANDLERS = {
    "gemini": gemini.parse_gemini,
    "hermes": gemini.parse_hermes,
    "cline": gemini.parse_cline,
    "kimi": jsonl_generic.parse_kimi,
    "grok": jsonl_generic.parse_grok,
    "muse": jsonl_generic.parse_muse,
    "qoder": jsonl_generic.parse_qoder,
    "codebuddy": jsonl_generic.parse_codebuddy,
    "cursor": jsonl_generic.parse_cursor,
    "openclaw": jsonl_generic.parse_openclaw,
    "pi": jsonl_generic.parse_pi,
    "droid": jsonl_generic.parse_droid,
    "copilot": jsonl_generic.parse_copilot,
}


# ---------------------------------------------------------------- 契约 §1.2：一律 list[Session]


def test_every_handler_returns_list_and_declares_it():
    """§1.2：十三个处理器**声明**返回 `list[Session]`，且签名保持 `(source, path, *, year, tz=None)`。"""
    for source_id, handler in HANDLERS.items():
        assert get_type_hints(handler)["return"] == list[Session], f"{source_id} 的返回注解不是 list[Session]"
        sig = inspect.signature(handler)
        assert list(sig.parameters)[:2] == ["source", "path"], source_id
        assert sig.parameters["source"].default is inspect.Parameter.empty, source_id
        kw = {name: p for name, p in sig.parameters.items() if p.kind is p.KEYWORD_ONLY}
        assert set(kw) == {"year", "tz"}, source_id
        assert kw["year"].default is inspect.Parameter.empty and kw["tz"].default is None, source_id


def test_dirty_input_returns_empty_list_never_raises(tmp_path: Path):
    """I6：坏 JSON、纯二进制、空目录、不存在的路径 → 一律 `[]`（不是 None，也不抛）。"""
    junk = tmp_path / "junk.bin"
    junk.write_bytes(b"\x00\x01\x02 not json at all")
    broken_json = tmp_path / "broken.json"
    broken_json.write_text("{不是 JSON", encoding="utf-8")
    broken_jsonl = tmp_path / "broken.jsonl"
    broken_jsonl.write_text("{坏行\n[]\nnot json at all\n", encoding="utf-8")
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    missing = tmp_path / "missing.json"
    for source_id, handler in HANDLERS.items():
        for path in (junk, broken_json, broken_jsonl, empty_dir, missing):
            got = handler(sources.BY_ID[source_id], path, year=YEAR, tz=TZ)
            assert got == [], f"{source_id} 吃 {path.name} 应给 []，实际 {got!r}"


def test_other_year_returns_empty_list(tmp_path: Path):
    """本年一条都不认出来 → `[]`（不是「0 用量的空 Session」）。"""
    old = write_jsonl(tmp_path / ".qoder/projects/p/s1.jsonl", [
        {"type": "user", "timestamp": "2025-03-01T10:00:00+08:00", "message": {"role": "user", "content": "去年的"}},
        {"type": "assistant", "timestamp": "2025-03-01T10:00:05+08:00",
         "message": {"role": "assistant", "model": "claude-sonnet-4-5", "content": "去年的答复",
                     "usage": {"input_tokens": 100, "output_tokens": 20}}},
    ])
    assert jsonl_generic.parse_qoder(sources.BY_ID["qoder"], old, year=YEAR, tz=TZ) == []


# ---------------------------------------------------------------- Gemini CLI（整份 JSON + 逐轮 tokens）


def gemini_fixture(tmp_path: Path) -> Path:
    """Gemini CLI 的真实结构：两轮回包，**一轮一个模型**（flash → pro），第二轮的 thoughts 要并进 output。"""
    return write_json(tmp_path / ".gemini/tmp/hash/chats/session-2026-01-27T08-33.json", {
        "sessionId": "gem-1", "projectHash": "hash",
        "startTime": "2026-01-27T08:33:15.381Z", "lastUpdated": "2026-01-27T08:35:20.423Z",
        "messages": [
            {"id": "u1", "type": "user", "timestamp": "2026-01-27T08:33:15.381Z", "content": "构建为啥挂了"},
            {"id": "m1", "type": "gemini", "timestamp": "2026-01-27T08:33:18.374Z", "model": "gemini-2.5-flash",
             "content": "看下日志",
             "tokens": {"input": 7908, "output": 11, "cached": 6177, "thoughts": 102, "tool": 0, "total": 8021}},
            {"id": "m2", "type": "gemini", "timestamp": "2026-01-27T08:34:44.347Z", "model": "gemini-2.5-pro",
             "content": "换 profile 再跑",
             "tokens": {"input": 7976, "output": 28, "cached": 6123, "thoughts": 194, "tool": 0, "total": 8198}},
            {"id": "i9", "type": "info", "timestamp": "2026-01-27T08:35:00.000Z", "content": "模型已切换"},
        ]})


def test_gemini_per_round_slices_and_thoughts(tmp_path: Path):
    """§1.3.2：两轮 → 两片，每片记**这一轮自己的**模型；thoughts 并进 output 并单留 reasoning；I1 成立。"""
    doc = one(gemini.parse_gemini(sources.BY_ID["gemini"], gemini_fixture(tmp_path), year=YEAR, tz=TZ))
    assert doc.session_id == "gem-1" and doc.agent == "gemini" and doc.source == "gemini"
    assert doc.turns == 1  # info 行不是轮次
    assert doc.estimated is False
    assert len(doc.slices) == 2
    assert [s.model for s in doc.slices] == ["gemini-2.5-flash", "gemini-2.5-pro"]
    assert doc.slices[0].usage.input == 7908 - 6177 and doc.slices[0].usage.cached_input == 6177
    assert doc.slices[0].usage.output == 11 + 102  # thoughts 并进 output
    assert doc.slices[0].usage.reasoning == 102  # 但仍单留一份 reasoning
    assert doc.usage == usage_of(doc.slices)  # I1
    assert doc.long_context is False  # 会话级字段恒 False（逐轮判定已下沉到切片）
    # 主模型：1 flash vs 1 pro 平票 → 取**先出现**的那个（main_model 的稳定口径）；逐轮模型在切片里各归各，
    # 所以会话级 model 只是「代表名」，不参与计费（计费只看切片）。
    assert doc.model == "gemini-2.5-flash"


def test_gemini_placeholder_round_is_skipped(tmp_path: Path):
    """§1.3.3：`<synthetic>` 的轮次不进切片、不进 usage；无名模型的轮次回落到会话主模型照常记账。"""
    path = write_json(tmp_path / ".gemini/tmp/hash/chats/session-2026-03-01T10-00.json", {
        "sessionId": "gem-3", "model": "gemini-2.5-pro", "startTime": "2026-03-01T10:00:00Z",
        "messages": [
            {"id": "u1", "type": "user", "timestamp": "2026-03-01T10:00:00Z", "content": "继续"},
            {"id": "m1", "type": "gemini", "timestamp": "2026-03-01T10:00:05Z", "model": "<synthetic>",
             "content": "错误回包", "tokens": {"input": 500_000, "output": 7}},
            {"id": "m2", "type": "gemini", "timestamp": "2026-03-01T10:00:09Z",
             "content": "正常回包", "tokens": {"input": 1000, "output": 30}},
        ]})
    doc = one(gemini.parse_gemini(sources.BY_ID["gemini"], path, year=YEAR, tz=TZ))
    assert len(doc.slices) == 1, "占位模型的轮次不许进切片"
    assert doc.slices[0].model == "gemini-2.5-pro"  # 无名轮次沿用会话模型
    assert doc.usage.input == 1000 and doc.usage.output == 30  # 占位轮 500K 不许进 usage
    assert doc.usage == usage_of(doc.slices)
    assert all(not s.long_context for s in doc.slices)


def test_gemini_long_context_flag_stays_false_without_long_tier(tmp_path: Path):
    """gemini 家族在价目里**没有**长上下文档（`long_threshold` → None）：再大的一轮也判不出长上下文。"""
    path = write_json(tmp_path / ".gemini/tmp/hash/chats/session-2026-03-02T10-00.json", {
        "sessionId": "gem-big", "model": "gemini-2.5-pro", "startTime": "2026-03-02T10:00:00Z",
        "messages": [
            {"id": "u1", "type": "user", "timestamp": "2026-03-02T10:00:00Z", "content": "喂一份 900K 的文件"},
            {"id": "m1", "type": "gemini", "timestamp": "2026-03-02T10:00:05Z", "model": "gemini-2.5-pro",
             "content": "读完了", "tokens": {"input": 900_000, "output": 800}},
        ]})
    doc = one(gemini.parse_gemini(sources.BY_ID["gemini"], path, year=YEAR, tz=TZ))
    assert doc.slices and doc.slices[0].usage.input == 900_000
    assert doc.slices[0].long_context is False and doc.long_context is False


def test_gemini_streaming_duplicate_round_is_deduped(tmp_path: Path):
    """I5：同一个 `message.id` 写两行（流式重复）→ 只出一份 usage（取 total 大者），turns 不虚增。"""
    path = write_json(tmp_path / ".gemini/tmp/hash/chats/session-2026-04-01T09-00.json", {
        "sessionId": "gem-dup", "startTime": "2026-04-01T09:00:00Z",
        "messages": [
            {"id": "u1", "type": "user", "timestamp": "2026-04-01T09:00:00Z", "content": "跑一下测试"},
            {"id": "u1", "type": "user", "timestamp": "2026-04-01T09:00:00Z", "content": "跑一下测试"},  # 重复行
            {"id": "m1", "type": "gemini", "timestamp": "2026-04-01T09:00:04Z", "model": "gemini-2.5-pro",
             "content": "…", "tokens": {"input": 4000, "output": 20}},
            {"id": "m1", "type": "gemini", "timestamp": "2026-04-01T09:00:09Z", "model": "gemini-2.5-pro",
             "content": "全绿", "tokens": {"input": 4000, "output": 140}},  # 同一轮的最终态（更大）
        ]})
    doc = one(gemini.parse_gemini(sources.BY_ID["gemini"], path, year=YEAR, tz=TZ))
    assert doc.turns == 1, "重复的用户行不许把 turns 刷成 2"
    assert len(doc.slices) == 1, "同一 message.id 只收一份 usage"
    assert doc.slices[0].usage.output == 140
    assert doc.usage == usage_of(doc.slices)


# ---------------------------------------------------------------- Hermes（本轮根因）


def hermes_real_fixture(tmp_path: Path) -> Path:
    """`~/.hermes/sessions/session_*.json` 的**真实**形状（2026-05 实盘 10 份逐字段核对过）。

    关键点：起步时间字段是 `session_start`（不是 `created_at`）；`messages[]` 里一条时间字段都没有；
    会话 id 字段是 `session_id`（不是 `id`）；全程没有 tokens（只有 role / content / reasoning / tool_calls）。
    修复前：startTime 读成 0 → 每条消息 ts=0 → `in_year` 全假 → `saw == 0` → 整份文件不产出 Session。
    """
    return write_json(tmp_path / ".hermes/sessions/session_20260513_155655_4123db.json", {
        "session_id": "20260513_155655_4123db",
        "model": "qwen2.5:7b-instruct-q4_K_M",
        "base_url": "https://openrouter.ai/api/v1",
        "platform": "cli",
        "session_start": "2026-05-13T15:56:56.868442",
        "last_updated": "2026-05-13T15:57:08.814341",
        "system_prompt": "You are Hermes Agent, an intelligent AI assistant created by Nous Research.",
        "tools": [{"name": "browser_navigate"}],
        "message_count": 3,
        "messages": [
            {"role": "user", "content": "帮我把这个月的报销单按金额排个序"},
            {"role": "assistant", "content": "先读一下文件", "reasoning": "先看结构",
             "tool_calls": [{"name": "read_file"}], "finish_reason": "tool_calls"},
            {"role": "tool", "content": "报销单共 12 行", "name": "read_file", "tool_call_id": "c1"},
        ]})


def test_hermes_real_shape_yields_session(tmp_path: Path):
    """**根因回归**：真实形状（session_start + 消息无时间）必须出 1 条 Session，且时间轴落在本年。"""
    path = hermes_real_fixture(tmp_path)
    doc = one(gemini.parse_hermes(sources.BY_ID["hermes"], path, year=YEAR, tz=TZ))
    assert doc.session_id == "20260513_155655_4123db"  # 认 `session_id` 而不是退回文件名
    assert doc.model == "qwen2.5:7b-instruct-q4_K_M"
    assert doc.turns == 1  # 只有 1 条人话；tool 回包不是轮次
    assert doc.started_at == epoch("2026-05-13T15:56:56.868442+00:00")  # 裸 ISO 按 UTC 语义（types.py 口径）
    assert doc.ended_at > doc.started_at  # last_updated 把末次时间补上了
    assert doc.slices == ()  # 源里没有 tokens → 不造假切片
    assert doc.estimated is True and doc.usage.total > 0  # 只能按正文估算并标 estimated


def test_hermes_real_shape_is_year_filtered_by_session_start(tmp_path: Path):
    """同一个真实形状搬到 2025 就该一条都不出（时间轴真的在起作用，而不是「年份过滤失效后全过」）。"""
    path = hermes_real_fixture(tmp_path)
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["session_start"] = "2025-05-13T15:56:56.868442"
    doc["last_updated"] = "2025-05-13T15:57:08.814341"
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    assert gemini.parse_hermes(sources.BY_ID["hermes"], path, year=YEAR, tz=TZ) == []


def test_hermes_legacy_shape_with_tokens_still_works(tmp_path: Path):
    """既有格式不退化：老导出（`id` + `created_at` + 每消息 tokens）照样出 Session，且逐轮切片。"""
    path = write_json(tmp_path / ".hermes/sessions/session_legacy.json", {
        "id": "hermes-1", "created_at": "2026-05-06T10:00:00+08:00", "model": "kimi-k2.7-code",
        "messages": [
            {"role": "user", "content": "把这段 SQL 优化一下",
             "tokens": {"input": 1200, "output": 60, "cache_read": 900}},
            {"role": "assistant", "content": "加了索引", "tokens": {"input": 300, "output": 20}},
        ]})
    doc = one(gemini.parse_hermes(sources.BY_ID["hermes"], path, year=YEAR, tz=TZ))
    assert doc.session_id == "hermes-1" and doc.turns == 1
    assert doc.estimated is False
    assert len(doc.slices) == 2 and doc.usage == usage_of(doc.slices)  # I1
    assert (doc.usage.input, doc.usage.cached_input, doc.usage.output) == (300 + 300, 900, 80)


# ---------------------------------------------------------------- Cline（源里从来没有 usage）


def test_cline_bare_list_is_estimated_without_fake_slices(tmp_path: Path):
    """§1.3.4：Cline 只有正文没有 usage → estimated=True，**不生成任何切片**（不许造幽灵切片）。"""
    path = pin_mtime(write_json(tmp_path / ".cline/data/sessions/cc-9.messages.json", [
        {"role": "user", "content": "帮我把这个组件拆开", "ts": millis("2026-07-08T11:00:00+08:00")},
        {"role": "assistant", "content": "先抽一个 hook", "ts": millis("2026-07-08T11:00:30+08:00")},
    ]))
    doc = one(gemini.parse_cline(sources.BY_ID["cline"], path, year=YEAR, tz=TZ))
    assert doc.session_id == "cc-9"  # <id>.messages.json 去掉后缀
    assert doc.turns == 1 and doc.estimated is True
    assert doc.slices == () and doc.usage.total > 0
    assert doc.started_at == epoch("2026-07-08T11:00:00+08:00")


def test_cline_wrapped_messages_shape_still_works(tmp_path: Path):
    """既有格式不退化：少数版本外面再包一层 {messages:[…], cwd}，同样要能出 Session 并带上 cwd。"""
    path = pin_mtime(write_json(tmp_path / ".cline/data/sessions/cc-10.messages.json", {
        "cwd": "/Users/dev/cline-proj",
        "messages": [
            {"role": "user", "content": "这个报错怎么修", "ts": millis("2026-07-09T09:00:00+08:00")},
            {"role": "assistant", "content": "少了分号", "ts": millis("2026-07-09T09:00:10+08:00")},
        ]}))
    doc = one(gemini.parse_cline(sources.BY_ID["cline"], path, year=YEAR, tz=TZ))
    assert doc.session_id == "cc-10"
    assert doc.cwd == "/Users/dev/cline-proj" and doc.project == ""
    assert getattr(doc, "project_identity", None) is None
    assert getattr(doc, "project_identity_provenance", None) is None
    assert doc.turns == 1 and doc.estimated is True


# ---------------------------------------------------------------- 十家 JSONL 源


def grok_fixture(tmp_path: Path) -> Path:
    """Grok CLI：{type, content, model_id, usage}，行内没有时间戳 → 退回文件 mtime 判年。"""
    return pin_mtime(write_jsonl(tmp_path / ".grok/sessions/slug/g1/chat_history.jsonl", [
        {"type": "user", "content": "这段 rust 借用检查为啥过不了", "model_id": "grok-4.7"},
        {"type": "assistant", "content": "加一个 clone", "model_id": "grok-4.7",
         "usage": {"prompt_tokens": 2400, "output_tokens": 180, "cache_read_tokens": 1200}},
    ]))


def muse_fixture(tmp_path: Path) -> Path:
    """Muse CLI：session.jsonl，{role, content, timestamp} + 行内 usage。"""
    return write_jsonl(tmp_path / ".muse/sessions/m1/session.jsonl", [
        {"role": "user", "content": "把这个 PR 的风险点列一下", "timestamp": "2026-06-11T10:00:00+08:00"},
        {"role": "assistant", "content": "三处风险", "timestamp": "2026-06-11T10:00:12+08:00",
         "model": "claude-sonnet-4-5",
         "usage": {"input_tokens": 1500, "output_tokens": 220, "cache_read_input_tokens": 400}},
    ])


def qoder_fixture(tmp_path: Path) -> Path:
    """Qoder（Claude Code 同族字段）：一轮 250K 输入（超 200K 阈值）+ 一条小轮 + 一条流式重复行。"""
    return write_jsonl(tmp_path / ".qoder/projects/p1/s1.jsonl", [
        {"type": "user", "timestamp": "2026-08-09T10:00:00+08:00",
         "message": {"role": "user", "content": "把整个仓库的导入顺序统一一下"}},
        {"type": "assistant", "timestamp": "2026-08-09T10:00:40+08:00",
         "message": {"id": "msg-big", "role": "assistant", "model": "claude-sonnet-4-5",
                     "content": [{"type": "text", "text": "先看 12 个入口文件"}],
                     "usage": {"input_tokens": 250_000, "output_tokens": 900,
                               "cache_read_input_tokens": 0}}},
        {"type": "assistant", "timestamp": "2026-08-09T10:01:10+08:00",
         "message": {"id": "msg-small", "role": "assistant", "model": "claude-sonnet-4-5",
                     "content": [{"type": "text", "text": "改完了"}],
                     "usage": {"input_tokens": 5000, "output_tokens": 120}}},
    ])


def copilot_fixture(tmp_path: Path) -> Path:
    """GitHub Copilot CLI：type=user.message|assistant.message，正文与用量都在 data 里。"""
    return write_jsonl(tmp_path / ".copilot/session-state/c1.jsonl", [
        {"type": "session.start", "timestamp": "2026-09-02T10:00:00+08:00", "id": "copilot-1",
         "data": {"cwd": "/Users/dev/copilot-proj"}},
        {"type": "user.message", "timestamp": "2026-09-02T10:00:05+08:00",
         "data": {"content": "给我一个 git rebase 的标准流程"}},
        {"type": "assistant.message", "timestamp": "2026-09-02T10:00:20+08:00",
         "data": {"content": "先 fetch 再 rebase", "model": "claude-sonnet-4-5",
                  "usage": {"input_tokens": 1800, "output_tokens": 260}}},
    ])


def kimi_fixture(tmp_path: Path, root: str = ".kimi-code") -> Path:
    """Kimi Code 的事件流：人话在 context.append_message，助手正文分片到 step.end 才成型。"""
    return write_jsonl(tmp_path / root / "sessions" / "k1" / "wire.jsonl", [
        {"type": "context.append_message", "timestamp": "2026-04-05T09:00:00+08:00",
         "message": {"role": "user", "origin": {"kind": "user"}, "content": "把 hook 抽出来"}},
        {"type": "content.part", "timestamp": "2026-04-05T09:00:05+08:00",
         "part": {"type": "text", "text": "可以抽成 useToggle"}},
        {"type": "step.end", "timestamp": "2026-04-05T09:00:07+08:00",
         "model": "kimi-k2.7-code",
         "usage": {"input_tokens": 900, "output_tokens": 120, "cache_read_tokens": 600}},
        {"type": "context.append_message", "timestamp": "2026-04-05T09:00:08+08:00",
         "message": {"role": "user", "origin": {"kind": "tool"}, "content": "工具结果回灌"}},
    ])


def test_jsonl_families_produce_sessions(tmp_path: Path):
    """至少三家：Grok / Muse / Qoder / Copilot 各出 1 条 Session，且 I1 成立（有切片时）。"""
    cases = (
        ("grok", grok_fixture(tmp_path), "grok-4.7"),
        ("muse", muse_fixture(tmp_path), "claude-sonnet-4-5"),
        ("qoder", qoder_fixture(tmp_path), "claude-sonnet-4-5"),
        ("copilot", copilot_fixture(tmp_path), "claude-sonnet-4-5"),
    )
    for source_id, path, model in cases:
        doc = one(HANDLERS[source_id](sources.BY_ID[source_id], path, year=YEAR, tz=TZ))
        assert doc.source == source_id and doc.agent == sources.BY_ID[source_id].agent
        assert doc.turns == 1, source_id
        if model:
            assert doc.model == model, source_id
        if doc.slices:
            assert doc.usage == usage_of(doc.slices), source_id  # I1
        else:
            assert doc.estimated is True, source_id  # 没切片的会话只能是估算会话


def test_grok_usage_split_and_cache(tmp_path: Path):
    """Grok：prompt_tokens 含缓存 → input 扣掉 cache_read，四维口径与 usage_from 一致。"""
    doc = one(jsonl_generic.parse_grok(sources.BY_ID["grok"], grok_fixture(tmp_path), year=YEAR, tz=TZ))
    assert (doc.usage.input, doc.usage.cached_input, doc.usage.output) == (2400 - 1200, 1200, 180)
    assert doc.usage == usage_of(doc.slices)
    assert doc.model == "grok-4.7"


def test_kimi_two_profile_roots(tmp_path: Path):
    """既有格式不退化：`.kimi-code/sessions` 与 `.kimi/sessions` 两个根目录都要能出 Session，id 取上级目录。"""
    for root in (".kimi-code", ".kimi"):
        path = kimi_fixture(tmp_path, root)
        doc = one(jsonl_generic.parse_kimi(sources.BY_ID["kimi"], path, year=YEAR, tz=TZ))
        assert doc.session_id == "k1", root
        assert doc.turns == 1  # origin.kind=tool 的不是人打的字
        assert (doc.usage.input, doc.usage.cached_input, doc.usage.output) == (900 - 600, 600, 120)
        assert doc.usage == usage_of(doc.slices)


def test_jsonl_long_context_is_per_round_not_per_session(tmp_path: Path):
    """I3：250K 输入的那**一轮**落 long_context=True；同一会话里 5K 的那轮仍是 False；会话级恒 False。"""
    doc = one(jsonl_generic.parse_qoder(sources.BY_ID["qoder"], qoder_fixture(tmp_path), year=YEAR, tz=TZ))
    big, small = doc.slices
    assert big.usage.input == 250_000 and big.usage.input > CLAUDE_THRESHOLD
    assert big.long_context is True
    assert small.usage.input == 5000 and small.long_context is False
    assert doc.long_context is False  # 整场加起来还不到阈值，会话级字段一律不许被置真
    assert doc.usage == usage_of(doc.slices)


def test_jsonl_many_small_rounds_have_no_long_context_slice(tmp_path: Path):
    """I4：整场合计 240K（> 200K 阈值）但每轮只 8K 的 30 轮会话 → 0 条 long_context=True 切片。"""
    rows = [{"type": "user", "timestamp": "2026-10-01T10:00:00+08:00",
             "message": {"role": "user", "content": "继续下一段"}}]
    for i in range(30):
        rows.append({"type": "assistant", "timestamp": f"2026-10-01T10:{i:02d}:30+08:00",
                     "message": {"id": f"m{i}", "role": "assistant", "model": "claude-sonnet-4-5",
                                 "content": [{"type": "text", "text": f"第 {i} 段改完"}],
                                 "usage": {"input_tokens": 8000, "output_tokens": 200}}})
    path = write_jsonl(tmp_path / ".qoder/projects/p2/long.jsonl", rows)
    doc = one(jsonl_generic.parse_qoder(sources.BY_ID["qoder"], path, year=YEAR, tz=TZ))
    assert len(doc.slices) == 30
    assert doc.usage.input == 30 * 8000 and doc.usage.input > CLAUDE_THRESHOLD  # 整场确实超阈值
    assert sum(1 for s in doc.slices if s.long_context) == 0  # 但没有任何一轮超
    assert doc.long_context is False
    assert doc.usage == usage_of(doc.slices)


def test_jsonl_duplicate_message_id_deduped(tmp_path: Path):
    """I5：同一个 `message.id` 两行（流式重复）→ 只留 usage.total 大的那份，turns 不虚增。"""
    path = write_jsonl(tmp_path / ".codebuddy/projects/p3/s1.jsonl", [
        {"type": "user", "timestamp": "2026-11-05T09:00:00+08:00",
         "message": {"id": "u1", "role": "user", "content": "把测试补齐"}},
        {"type": "user", "timestamp": "2026-11-05T09:00:00+08:00",
         "message": {"id": "u1", "role": "user", "content": "把测试补齐"}},  # 续跑重复行
        {"type": "assistant", "timestamp": "2026-11-05T09:00:20+08:00",
         "message": {"id": "m1", "role": "assistant", "model": "claude-sonnet-4-5",
                     "content": [{"type": "text", "text": "先补 3 个"}],
                     "usage": {"input_tokens": 3000, "output_tokens": 100}}},
        {"type": "assistant", "timestamp": "2026-11-05T09:00:40+08:00",
         "message": {"id": "m1", "role": "assistant", "model": "claude-sonnet-4-5",
                     "content": [{"type": "text", "text": "补了 7 个"}],
                     "usage": {"input_tokens": 3000, "output_tokens": 420}}},  # 同一轮的最终态
    ])
    doc = one(jsonl_generic.parse_codebuddy(sources.BY_ID["codebuddy"], path, year=YEAR, tz=TZ))
    assert doc.turns == 1, "重复的用户行不许把 turns 刷成 2"
    assert len(doc.slices) == 1, "同一 message.id 只收一份 usage"
    assert doc.slices[0].usage.output == 420
    assert doc.usage == usage_of(doc.slices)


def test_jsonl_placeholder_model_round_is_skipped(tmp_path: Path):
    """§1.3.3：`unknown` 模型名的轮次不进切片也不进 usage（账单里不许出现无模型的幽灵切片）。"""
    path = write_jsonl(tmp_path / ".droid/sessions/d1.jsonl", [
        {"type": "user", "timestamp": "2026-12-01T09:00:00+08:00",
         "message": {"role": "user", "content": "再跑一遍"}},
        {"type": "assistant", "timestamp": "2026-12-01T09:00:05+08:00",
         "message": {"role": "assistant", "model": "unknown", "content": [{"type": "text", "text": "错误回包"}],
                     "usage": {"input_tokens": 120_000, "output_tokens": 5}}},
    ])
    doc = one(jsonl_generic.parse_droid(sources.BY_ID["droid"], path, year=YEAR, tz=TZ))
    assert doc.slices == () and doc.usage.total == 0, "占位模型轮次不许进 usage"
    assert doc.turns == 1


def test_jsonl_estimated_source_has_no_slices(tmp_path: Path):
    """§1.3.4：Cursor transcripts 没有 usage → estimated=True、slices 为空、只用 mtime 判年。"""
    path = write_jsonl(tmp_path / ".cursor/projects/slug/agent-transcripts/t1.jsonl", [
        {"role": "user", "message": {"content": [{"type": "text", "text": "把这个函数改成 async"}]}},
        {"role": "assistant", "message": {"content": [{"type": "text", "text": "改成 async 了"}]}},
    ])
    stamp = epoch("2026-08-01T12:00:00+08:00")
    os.utime(path, (stamp, stamp))
    doc = one(jsonl_generic.parse_cursor(sources.BY_ID["cursor"], path, year=YEAR, tz=TZ))
    assert doc.turns == 1 and doc.estimated is True
    assert doc.slices == () and doc.usage.total > 0
    assert doc.started_at == stamp  # 行内没时间 → 退回文件 mtime


def test_ledger_invariant_holds_for_every_fixture(tmp_path: Path):
    """总收口：上面所有来源里凡是产出切片的 Session，都必须满足 I1，且会话级 long_context 恒 False。"""
    produced = [one(gemini.parse_gemini(sources.BY_ID["gemini"], gemini_fixture(tmp_path), year=YEAR, tz=TZ)),
                one(gemini.parse_hermes(sources.BY_ID["hermes"], hermes_real_fixture(tmp_path), year=YEAR, tz=TZ)),
                one(gemini.parse_cline(sources.BY_ID["cline"], pin_mtime(write_json(
                    tmp_path / ".cline/data/sessions/cc-1.messages.json",
                    [{"role": "user", "content": "嗯", "ts": millis("2026-07-01T10:00:00+08:00")},
                     {"role": "assistant", "content": "好", "ts": millis("2026-07-01T10:00:05+08:00")}])),
                    year=YEAR, tz=TZ)),
                one(jsonl_generic.parse_kimi(sources.BY_ID["kimi"], kimi_fixture(tmp_path), year=YEAR, tz=TZ)),
                one(jsonl_generic.parse_grok(sources.BY_ID["grok"], grok_fixture(tmp_path), year=YEAR, tz=TZ)),
                one(jsonl_generic.parse_qoder(sources.BY_ID["qoder"], qoder_fixture(tmp_path), year=YEAR, tz=TZ)),
                one(jsonl_generic.parse_copilot(sources.BY_ID["copilot"], copilot_fixture(tmp_path), year=YEAR, tz=TZ))]
    sliced = 0
    for doc in produced:
        assert doc.long_context is False, doc.source
        assert doc.started_at <= doc.ended_at, doc.source
        if doc.slices:
            sliced += 1
            assert doc.usage == usage_of(doc.slices), doc.source  # I1
            assert doc.estimated is False, doc.source  # 有真实切片就不许标估算
    assert sliced >= 5, "至少 5 个来源应当有逐轮切片"
