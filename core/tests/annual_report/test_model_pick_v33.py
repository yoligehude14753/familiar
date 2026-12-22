# v3.3 A-model 回归，迁移到 CONTRACT-v4.2：§8.2「选 Session 主模型跳过 `<synthetic>`」+ §9「字节级预筛」
# + §1.3.3「占位模型整轮不记账」+ §1.3.2「长上下文按切片判」。
# 真实盘面的 bug：Claude Code 的错误/合成消息 `model == "<synthetic>"` 以前按「最后一个非空模型胜出」被当成主模型，
# 355 个 Session 凭空造出 $6,449。这里把规则钉死在测试里。
# v4.2 迁移口径（契约 §1.2–§1.4）：
#   - 所有 `parse_*(...)` 一律 `-> list[Session]`：签到一条就 `[0]`，没有就 `== []`（`is None` 已作废）；
#   - §1.3.3：`<synthetic>` / `synthetic` / `unknown`（大小写不敏感）**整轮不进切片、不进 usage**——
#     v3.3 那句「占位只影响选模型、不影响用量」被契约推翻，所以占位轮的 token 期望值是 0，不是原值；
#   - §1.3.2 / I3 / I4：长上下文由「这一轮自己的 input+cached」判，结论落在 `slices[i].long_context` 上，
#     `Session.long_context` 恒 False（整场累计不再参与判定）；
#   - §1.3.4：源里没有 usage 的估算会话允许 `slices == ()` 且 `estimated is True`（不许编造幽灵切片）。
# 纪律：只用 tmp_path 造盘，不读真实 $HOME、不联网、不加依赖。
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from pam.agent_ingest.sources import BY_ID
from pam.annual_report.parsers import claude, jsonl_generic
from pam.annual_report.parsers.jsonl_generic import is_placeholder_model, iter_rows, main_model
from pam.annual_report.types import usage_of

UTC = timezone.utc
YEAR = 2026
SYNTH = "<synthetic>"
REAL = "claude-sonnet-4-6"
# claude-sonnet-4-6 的长上下文阈值（price_book.json 的 long_context.threshold），写死在这里好让期望值自解释
CLAUDE_LONG_THRESHOLD = 200_000


def _write_jsonl(path: Path, rows: list) -> Path:
    """写 JSONL：dict 走 json，str 原样落（用来造坏行 / 截断行）；父目录按需建。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [row if isinstance(row, str) else json.dumps(row, ensure_ascii=False) for row in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _ts(minute: int) -> str:
    """2026-12-10 03:MM:00Z：同一小时内的递增时间戳，够判年也用不着排序。"""
    return f"2026-12-10T03:{minute:02d}:00.000Z"


def _assistant(model: str, *, minute: int, inp: int = 0, out: int = 0, cached: int = 0) -> dict:
    """一条 Claude Code 的 assistant 行（真实形状：model 与 usage 都在 message 里）。

    `cached` = `cache_read_input_tokens`：v4.2 §1.3.2 的长上下文判据是「input + cached > 阈值」，
    造长上下文档必须能单独抬缓存读，所以从 v3.3 的固定 0 改成可传。
    """
    return {"type": "assistant", "timestamp": _ts(minute), "cwd": "/Users/dev/proj",
            "sessionId": "sess-1", "entrypoint": "cli", "isSidechain": False,
            "message": {"role": "assistant", "model": model,
                        "content": [{"type": "text", "text": "改好了"}],
                        "usage": {"input_tokens": inp, "cache_read_input_tokens": cached,
                                  "cache_creation_input_tokens": 0, "output_tokens": out}}}


def _user(text: str, *, minute: int) -> dict:
    """一条真人 user 行（带正文，会计一轮）。"""
    return {"type": "user", "timestamp": _ts(minute), "cwd": "/Users/dev/proj",
            "sessionId": "sess-1", "entrypoint": "cli", "isSidechain": False,
            "message": {"role": "user", "content": text}}


def _anonymous(*, minute: int, inp: int = 0, out: int = 0) -> dict:
    """一条**没写模型名**的 assistant 行（源里就是没有 model 键：opencode / kimi step.end / muse 的常态）。

    与 `_assistant(SYNTH, ...)` 是两件事：§1.3.3 里「显式占位」整轮不记账，「空名」必须照记。
    """
    return {"type": "assistant", "timestamp": _ts(minute), "cwd": "/Users/dev/proj",
            "sessionId": "sess-1", "entrypoint": "cli", "isSidechain": False,
            "message": {"role": "assistant",
                        "content": [{"type": "text", "text": "改好了"}],
                        "usage": {"input_tokens": inp, "cache_read_input_tokens": 0,
                                  "cache_creation_input_tokens": 0, "output_tokens": out}}}


def _claude_file(tmp_path: Path, rows: list) -> Path:
    return _write_jsonl(tmp_path / "projects" / "Users-dev-proj" / "uuid-1.jsonl", rows)


# ---------------------------------------------------------------- §8.2 主模型


def test_主模型跳过占位符取真实模型(tmp_path: Path):
    """`<synthetic>` 出现 10 次、真实模型 3 次 → Session.model 必须是真实模型（真实盘面的 355 个 Session）。"""
    rows = [_assistant(SYNTH, minute=m) for m in range(5)]
    rows += [_assistant("<Synthetic>", minute=m) for m in range(5, 10)]  # 大小写变体同样算占位
    rows += [_assistant(REAL, minute=m, inp=10, out=100) for m in range(10, 13)]
    sessions = claude.parse(BY_ID["claude"], _claude_file(tmp_path, rows), year=YEAR, tz=UTC)
    assert len(sessions) == 1  # §1.2：JSONL 源给 [s]
    session = sessions[0]
    assert session.model == REAL
    assert session.model != SYNTH
    # §1.3.3：10 条占位轮整轮不记账 → 只剩 3 片真实轮（v3.3 口径下这里是 13 轮全进 twice 计数）
    assert [sl.model for sl in session.slices] == [REAL] * 3
    assert (session.usage.input, session.usage.output) == (30, 300)
    assert usage_of(session.slices) == session.usage  # I1


def test_只有占位符时主模型是空串(tmp_path: Path):
    """一个真实模型都没有 → model == ""（census 归 unknown、按 0 价），绝不把占位名交出去。"""
    rows = [_assistant(SYNTH, minute=m, inp=100, out=50) for m in range(6)]
    rows += [_assistant("   ", minute=6)]  # 纯空白也进不了主模型候选（§8.2：空名不许当主模型）
    sessions = claude.parse(BY_ID["claude"], _claude_file(tmp_path, rows), year=YEAR, tz=UTC)
    assert len(sessions) == 1
    session = sessions[0]
    assert session.model == ""
    # §1.3.3 第 3 条（v4.2 修订，与 v3.3「占位不影响用量」相反）：占位模型**整轮不进切片也不进 usage**，
    # 错误 / 合成消息不是账单。所以 6 轮 × (100 in, 50 out) 一分都不记，slices 也一片不留。
    # 第 7 行（纯空白、0 token）不占切片的理由不同：空名**照记**，但 0 token 的轮次本来就不进切片。
    assert (session.usage.input, session.usage.output) == (0, 0)
    assert session.slices == ()
    assert usage_of(session.slices) == session.usage  # I1（空切片 ≡ 零用量）


def test_空模型名不丢账(tmp_path: Path):
    """§1.3.3 第 2 条：**空模型名不是占位**，不许按「空名 = 占位」整轮丢掉（那就是静默丢账）。

    两种形态都要钉住：
      1) 会话里另有一轮报了真模型 → 空名那轮回落成会话主模型（token 一分不少）；
      2) 整份文件一个真模型都没有 → 切片 `model=""`，按未知模型 0 价，但 token 照进 usage 与切片。
    """
    mixed = [_assistant(REAL, minute=0, inp=10, out=5), _anonymous(minute=1, inp=700, out=300)]
    sessions = claude.parse(BY_ID["claude"], _claude_file(tmp_path, mixed), year=YEAR, tz=UTC)
    assert len(sessions) == 1
    session = sessions[0]
    assert session.model == REAL
    assert [(sl.model, sl.usage.input, sl.usage.output) for sl in session.slices] == [
        (REAL, 10, 5), (REAL, 700, 300)]  # 空名回落会话主模型
    assert (session.usage.input, session.usage.output) == (710, 305)
    assert usage_of(session.slices) == session.usage  # I1

    anonymous_only = _write_jsonl(tmp_path / "projects" / "nobody" / "uuid-2.jsonl",
                                  [_anonymous(minute=0, inp=700, out=300)])
    sessions = claude.parse(BY_ID["claude"], anonymous_only, year=YEAR, tz=UTC)
    assert len(sessions) == 1
    session = sessions[0]
    assert session.model == ""  # 没有真模型 → 主模型留空，census 归 unknown
    # 空名不构成丢账理由：切片留下、模型名留空（0 价），token 照记
    assert [(sl.model, sl.usage.input, sl.usage.output) for sl in session.slices] == [("", 700, 300)]
    assert (session.usage.input, session.usage.output) == (700, 300)


def test_占位符夹在中间也不夺主模型(tmp_path: Path):
    """真实模型先出现、占位符后出现且更多：以前「最后一个非空胜出」会让它变成 `<synthetic>`。"""
    rows = [_assistant(REAL, minute=0, inp=1, out=2)]
    rows += [_assistant(SYNTH, minute=m) for m in range(1, 9)]
    sessions = claude.parse(BY_ID["claude"], _claude_file(tmp_path, rows), year=YEAR, tz=UTC)
    assert len(sessions) == 1
    session = sessions[0]
    assert session.model == REAL
    # 同理只留那一片真实轮（占位轮 8 条全丢）
    assert [(sl.model, sl.usage.input, sl.usage.output) for sl in session.slices] == [(REAL, 1, 2)]


def test_平票取先出现的模型(tmp_path: Path):
    """两个真实模型平票：取先出现的那个（dict 插入序 + 严格大于 → 同一份文件重跑结果稳定）。"""
    rows = [_assistant("claude-opus-4-1", minute=0), _assistant("claude-haiku-4-5", minute=1),
            _assistant("claude-opus-4-1", minute=2), _assistant("claude-haiku-4-5", minute=3)]
    sessions = claude.parse(BY_ID["claude"], _claude_file(tmp_path, rows), year=YEAR, tz=UTC)
    assert len(sessions) == 1
    session = sessions[0]
    assert session.model == "claude-opus-4-1"
    # 这四轮 usage 全 0：`Session.push_slice` 不给零轮占切片（免得账单里全是 0 元切片）
    assert session.slices == () and session.usage.total == 0


@pytest.mark.parametrize("name", [SYNTH, "<Synthetic>", "<SYNTHETIC>", "", "   ", "\t\n", None])
def test_占位符判定(name):
    assert is_placeholder_model(name) is True


@pytest.mark.parametrize("name", ["claude-sonnet-4-6", "gpt-5.6", "<synthetic-x>", "synthetic"])
def test_真实模型不算占位符(name):
    # §8.2 只认契约点名的 `<synthetic>` 家族：名字里带 synthetic 的其它写法不许被误杀。
    # 注意 `synthetic` 这一档的分工（v4.2 两份名单）：
    #   - `is_placeholder_model`（本用例）= 「能不能当主模型候选」，只收 `<synthetic>` / 空；
    #   - `NON_BILLABLE_MODELS` / `claude.ROUND_PLACEHOLDERS` = 「这一轮记不记账」，额外收 synthetic / unknown。
    assert is_placeholder_model(name) is False


def test_main_model_空候选返回空串():
    assert main_model({}) == ""
    assert main_model({"a": 2, "b": 1}) == "a"
    assert main_model({"a": 1, "b": 3}) == "b"


def test_jsonl_generic_同一套规则_多数票(tmp_path: Path):
    """十家源共用 Ledger：占位符不进候选、真实模型按次数取胜（qoder 是 Claude 同族字段，拿它验）。"""
    rows = [{"type": "assistant", "timestamp": _ts(m), "cwd": "/Users/dev/proj",
             "message": {"role": "assistant", "model": SYNTH, "content": [{"type": "text", "text": "出错了"}]}}
            for m in range(4)]
    rows += [{"type": "assistant", "timestamp": _ts(m), "cwd": "/Users/dev/proj",
              "message": {"role": "assistant", "model": "qwen3-coder", "content": [{"type": "text", "text": "好"}]}}
             for m in range(4, 6)]
    path = _write_jsonl(tmp_path / "qoder" / "s1.jsonl", rows)
    sessions = jsonl_generic.parse_qoder(BY_ID["qoder"], path, year=YEAR, tz=UTC)
    assert len(sessions) == 1
    sess = sessions[0]
    assert sess.model == "qwen3-coder"
    # §1.3.4：这份盘一行 usage 都没有 → 按正文估算并标 estimated，**不许**编造幽灵切片
    assert sess.estimated is True and sess.slices == ()
    assert sess.usage.total > 0  # 估算是真发生了，不是零账


def test_jsonl_generic_只有占位符时留空(tmp_path: Path):
    rows = [{"type": "assistant", "timestamp": _ts(m), "cwd": "/Users/dev/proj",
             "message": {"role": "assistant", "model": SYNTH, "content": [{"type": "text", "text": "出错了"}]}}
            for m in range(3)]
    path = _write_jsonl(tmp_path / "qoder" / "s2.jsonl", rows)
    sessions = jsonl_generic.parse_qoder(BY_ID["qoder"], path, year=YEAR, tz=UTC)
    assert len(sessions) == 1
    sess = sessions[0]
    assert sess.model == ""
    # 同上：估算会话不算真切片（模型名是空的，绝不能因此多出一条无模型的幽灵切片）
    assert sess.estimated is True and sess.slices == ()


# ---------------------------------------------------------------- §1.3.2 切片级长上下文


def test_长上下文按切片判_会话级恒假(tmp_path: Path):
    """§1.3.2 / I3 / I4：长上下文由「这一轮自己的 input + cached」与该模型阈值判，结论落在切片上；
    `Session.long_context` 恒 False——拿整场累计 token 反推就是 2,144 场被整体乘 2× 的根因。

    claude-sonnet-4-6 的阈值是 200_000（price_book.json 的 `long_context.threshold`）：
      第一轮 32_000 + 0 = 32_000 ≤ 阈值 → 不吃长上下文价；
      第二轮 1_000 + 250_000 = 251_000 > 阈值 → 吃长上下文价。
    整场合计 282_000 已超阈值，若还按整场判，两片会被一起标成 True（这就是要钉死的回归点）。
    """
    rows = [_assistant(REAL, minute=0, inp=32_000, out=1_000),
            _assistant(REAL, minute=1, inp=1_000, cached=250_000, out=2_000)]
    sessions = claude.parse(BY_ID["claude"], _claude_file(tmp_path, rows), year=YEAR, tz=UTC)
    assert len(sessions) == 1
    session = sessions[0]
    assert session.long_context is False  # 会话级开关恒假
    assert [sl.long_context for sl in session.slices] == [False, True]
    # 逐片复核判据本身（I3）：只有第二片过阈值，且阈值来自价格快照不是硬编码
    assert session.slices[0].usage.input + session.slices[0].usage.cached_input <= CLAUDE_LONG_THRESHOLD
    assert session.slices[1].usage.input + session.slices[1].usage.cached_input > CLAUDE_LONG_THRESHOLD
    assert sum(sl.usage.input + sl.usage.cached_input for sl in session.slices) > CLAUDE_LONG_THRESHOLD  # 整场超了
    assert (session.usage.input, session.usage.cached_input, session.usage.output) == (33_000, 250_000, 3_000)
    assert usage_of(session.slices) == session.usage  # I1


# ---------------------------------------------------------------- §9 字节级预筛


def test_预筛不影响用量与轮次(tmp_path: Path):
    """无关行 / 坏行被预筛掉，但四条汇总（用量、轮次、模型、项目）与不预筛时完全一致。"""
    rows = [
        {"note": "无关行：连一个关键 key 都没有", "n": 7},  # 预筛直接跳过
        '{"type": "assistant", "message": {"role": "assist',  # 截断坏行：预筛过了、json 过不去 → 跳过
        _assistant(REAL, minute=0, inp=12, out=800),
        _user("帮我看看这个报错", minute=1),
        {"type": "summary", "summary": "会话小结", "leafUuid": "x"},  # 无关元信息行
    ]
    path = _claude_file(tmp_path, rows)
    sessions = claude.parse(BY_ID["claude"], path, year=YEAR, tz=UTC)
    assert len(sessions) == 1
    session = sessions[0]
    assert (session.usage.input, session.usage.output) == (12, 800)
    assert session.turns == 1 and session.user_texts == ["帮我看看这个报错"]
    assert session.model == REAL and session.project == ""
    assert getattr(session, "project_identity", None) is None
    assert getattr(session, "project_identity_provenance", None) is None
    # 单轮盘 → 一片；坏行 / 元信息行不许造出额外切片
    assert [(sl.model, sl.usage.input, sl.usage.output) for sl in session.slices] == [(REAL, 12, 800)]
    assert usage_of(session.slices) == session.usage  # I1
    # 预筛器本身：只把「有关键 key 且能解析成对象」的行交出去
    assert [row.get("type") for row in iter_rows(path)] == ["assistant", "user", "summary"]


def test_超过8MB的行整行跳过(tmp_path: Path):
    """§9：单行 > 8MB 直接丢，不许进 json.loads（内嵌整份文件的 snapshot 行就是这么吃内存的）。"""
    big = {"type": "assistant", "timestamp": _ts(1),
           "message": {"role": "assistant", "model": "claude-haiku-4-5",
                       "usage": {"input_tokens": 999_999, "output_tokens": 999_999}},
           "snapshot": "x" * (jsonl_generic.LINE_MAX + 1)}
    rows = [_assistant(REAL, minute=0, inp=7, out=3), big]
    path = _claude_file(tmp_path, rows)
    sessions = claude.parse(BY_ID["claude"], path, year=YEAR, tz=UTC)
    assert len(sessions) == 1
    session = sessions[0]
    assert (session.usage.input, session.usage.output) == (7, 3)  # 超长行的 999_999 一点都没漏进来
    assert session.model == REAL  # 主模型的多数票也没被那条超大行刷到 haiku
    assert [sl.usage.input for sl in session.slices] == [7]
    assert len(list(iter_rows(path))) == 1


def test_预筛保留只有元信息的行(tmp_path: Path):
    """Claude 的引导/元信息行可能没有 timestamp：cwd / sessionId / entrypoint 靠 CLAUDE_MARKS 兜住。"""
    path = _write_jsonl(tmp_path / "boot.jsonl", [{"cwd": "/Users/dev/proj", "sessionId": "s9", "entrypoint": "cli"}])
    assert list(claude.iter_rows(path, claude.CLAUDE_MARKS)) == [
        {"cwd": "/Users/dev/proj", "sessionId": "s9", "entrypoint": "cli"}]
    # 同一行走通用标记也认得（十家源共用一份 marks）
    assert len(list(iter_rows(path))) == 1


def test_预筛读得到_zst归档(tmp_path: Path):
    """行读取复用 common._iter_lines：`.jsonl.zst` 也走同一条预筛路径（没有 zstd 就 skip）。"""
    import shutil
    import subprocess

    zstd = shutil.which("zstd")
    if not zstd:
        pytest.skip("本机没有 zstd 命令行")
    raw = _claude_file(tmp_path, [_assistant(REAL, minute=0, inp=5, out=6), {"junk": 1}])
    subprocess.run([zstd, "-q", "-f", str(raw), "-o", str(raw) + ".zst"], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    sessions = claude.parse(BY_ID["claude"], Path(str(raw) + ".zst"), year=YEAR, tz=UTC)
    assert len(sessions) == 1
    session = sessions[0]
    assert (session.usage.input, session.usage.output) == (5, 6) and session.model == REAL
    assert [sl.usage.output for sl in session.slices] == [6]


def test_预筛不改变目标年判年(tmp_path: Path):
    """跨年文件：去年的行照样不算（预筛只省解析，不改 year_window 口径）。"""
    rows = [{"type": "assistant", "timestamp": datetime(2025, 12, 31, 23, 0, tzinfo=UTC).isoformat(),
             "cwd": "/Users/dev/proj", "message": {"role": "assistant", "model": "claude-haiku-4-5",
                                                   "usage": {"input_tokens": 4242, "output_tokens": 2424}}}]
    path = _claude_file(tmp_path, rows)
    assert claude.parse(BY_ID["claude"], path, year=YEAR, tz=UTC) == []  # 整份文件没有今年的行 → 空列表
