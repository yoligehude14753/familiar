# Antigravity（Gemini CLI 家的 IDE/CLI）：brain/<uuid>/ 一个会话目录，聊天记录在
#   <uuid>/.system_generated/logs/transcript.jsonl          （合并版，正文截断，字段 truncated_fields）
#   <uuid>/.system_generated/logs/transcript_full.jsonl     （同一份事件的全正文版）
#   <uuid>/.system_generated/logs/chunks/transcript/*.jsonl （上面那份的 100KB 轮转切片）
#   <uuid>/.system_generated/logs/chunks/transcript_full/*.jsonl
# 本机只读实测（159 个 brain 会话，2026-12）：
#   - transcript_full.jsonl 与 transcript.jsonl **行数、step_index、created_at、usage 完全一致**（159/159），
#     只差正文是否被截断 → 读其中一份就够，两份都读就是 2× 重复累加；
#   - chunks/transcript/*.jsonl 按文件名排序拼接后的字节 == transcript.jsonl（159/159）→ 同一份数据的轮转，同理只读一份；
#   - 163 个目录里 4 个是空壳（连 .jsonl 都没有），其余 159 个齐全。
# 口径（CONTRACT.md §4.2 + v4.2 §1）：
#   - source=USER/USER_EXPLICIT/HUMAN 的行才是人打的字，计入 turns / user_texts；SYSTEM 行（系统提示、权限说明）整行忽略；
#   - source=MODEL 且带 usage 的行（type=PLANNER_RESPONSE）是一轮 API 回包：input_tokens / cache_read_tokens / output_tokens；
#   - created_at 是带偏移的 ISO 串（本机真实样本是 ...Z，契约示例是 +08:00），统一交给 common.to_epoch 落成 epoch 秒；
#   - 行内事件时间按 tz 的本地年过滤，跨年文件只留目标年那几行；
#   - **逐轮切片**（§1.3）：一轮一个 `UsageSlice`，长上下文由 `pricing.is_long_context(该轮模型, 该轮用量)` 逐轮判，
#     `Session.long_context` 恒 False；**显式占位**模型的轮次整轮跳过（§1.3.3），空模型名照记账（取会话主模型 /
#     会话级也没有就记 `model=""`，按未知模型 0 价）；源里没有 usage 才走文本估算并标 estimated。
#
# 为什么 `parse` 必须能吃**目录**（本轮修的「antigravity 漏扫」根因）：
#   发现表给的位点是 `names=("transcript.jsonl",)` 的**文件**，而真实会话的边界是 `brain/<uuid>/` 这个**目录**：
#   ① 只认单一文件名 → 布局一改（transcript_full / chunks 轮转）整场会话就整年漏掉；
#   ② 上层若按目录下发（parse_file(dir)），`iter_jsonl` 打开目录必然 OSError，于是静默返回 []，一场会话凭空消失。
#   现在目录与单文件两种输入都归一成「这一场会话该读哪些文件」（`_transcript_files`），并且**只读一层**、
#   不把同一份数据的副本读两遍；实在不认识的布局才退回「.system_generated 下所有 *.jsonl」兜底。
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import tzinfo
from pathlib import Path

from ..types import Session, Usage, UsageEvidence
from . import common
from .jsonl_generic import Ledger, guarded, in_year, num, split_input

log = logging.getLogger(__name__)

DEFAULT_AGENT = "antigravity"

# 会话正文所在的系统目录（用户/工具自己写的东西在 scratch/ 与 .user_uploaded/，一律不读）
SESSION_DIR = ".system_generated"
# 合并版 transcript 位点，**前者优先**：正文更全，usage 与后者逐行一致（实测）
TRANSCRIPT_NAMES = ("transcript_full.jsonl", "transcript.jsonl")
# 轮转版位点（<chunks>/<owner>/*.jsonl）；只是合并版的分片，合并版在就永远走不到这里
CHUNK_OWNERS = ("transcript_full", "transcript")
# 这些子目录里可能是用户或 agent 自己落的 jsonl（scratch/session.jsonl 之类），绝不能当会话正文读
SKIP_PARTS = frozenset({"scratch", ".user_uploaded", "media", "tasks", "steps", "undelivered"})


@dataclass(frozen=True)
class _Round:
    """一轮 API 回包的候选账：同一身份的多行只留 usage.total 最大的那一份（§1.3.1）。"""

    model: str  # default-ok: 空=这一行没写模型名（收尾时取会话主模型；会话级也没有就记空串）
    usage: Usage


def parse(source, path: Path, *, year: int, tz: tzinfo | None = None) -> list[Session]:
    """Antigravity 的一场 brain 会话 → `list[Session]`（§1.2）：`path` 是**目录或文件**都认。

    目录 = `brain/<uuid>/`（或它的任意子目录）；文件 = transcript / transcript_full / 某个 chunk。
    两种输入都归一成同一场会话（`_transcript_files`），签到给 `[session]`；
    空目录 / 脏文件 / 没有目标年的行 → `[]`，永不抛（I6）。
    """
    return guarded(_brain, source, path, year=year, tz=tz)


def _tokens(obj: dict) -> Usage | None:
    """一行 MODEL 的用量 → 四维 Usage（三个 token 字段都没有就 None，交给文本估算）。

    input 是否含缓存读逐行判：本机 159 场真实会话里 `cache_read_tokens > input_tokens` 占绝大多数
    （缓存命中比新输入大得多），那说明 input 已经扣过缓存 → 直接照搬；反过来才按含缓存扣（`split_input`）。
    只扣一次，绝不把同一份缓存读既算进 input 又算进 cached_input。
    """
    inp = num(obj, "input_tokens", "inputTokens", "prompt_tokens")
    out = num(obj, "output_tokens", "outputTokens", "completion_tokens")
    cached = num(obj, "cache_read_tokens", "cacheReadTokens", "cached_tokens") or 0
    write = num(obj, "cache_write_tokens", "cacheWriteTokens", "cache_creation_tokens") or 0
    reasoning = num(obj, "reasoning_tokens", "thinking_tokens") or 0
    if inp is None and out is None and not cached and not write:
        return None
    def has(*keys: str) -> bool:
        return any(num(obj, key) is not None for key in keys)

    raw_inp = max(0, inp or 0)
    uncached, cached = split_input(inp or 0, cached)
    derived = ("input",) if cached > 0 and raw_inp >= cached else ()
    reported = tuple(dim for dim, present in (
        ("input", has("input_tokens", "inputTokens", "prompt_tokens")),
        ("cached_input", has("cache_read_tokens", "cacheReadTokens", "cached_tokens")),
        ("cache_write", has("cache_write_tokens", "cacheWriteTokens", "cache_creation_tokens")),
        ("output", has("output_tokens", "outputTokens", "completion_tokens")),
    ) if present)
    return Usage(input=uncached, cached_input=cached, cache_write=max(0, write),
                 output=max(0, out or 0), reasoning=max(0, reasoning),
                 evidence=UsageEvidence(parser="antigravity", reported=reported, derived=derived))


def _session_root(path: Path) -> Path:
    """这个路径属于哪一场会话：`brain/<uuid>/` 里的东西都归 `<uuid>/`；不是 brain 布局就用路径自己（或它的目录）。

    一旦认出会话根目录，就按**整场会话**扫，而不是按调用方恰好递进来的那一个文件扫——
    这正是「只认 transcript.jsonl 单一位点」会漏掉 transcript_full / chunks 的原因。
    """
    start = path if path.is_dir() else path.parent
    for cand in (start, *start.parents):
        if cand.parent.name == "brain":  # <home>/.gemini/antigravity-cli/brain/<uuid>/
            return cand
    return start


def _jsonl_under(root: Path) -> list[Path]:
    """会话根目录下值得读的 jsonl：优先 .system_generated（正文都在那儿），并跳过 scratch / 上传 / 工具输出目录。"""
    base = root / SESSION_DIR if (root / SESSION_DIR).is_dir() else root
    depth = len(base.parts)
    out: list[Path] = []
    for item in sorted(base.rglob("*.jsonl")):
        try:
            if not item.is_file():
                continue
        except OSError:  # 权限 / 断链：当它不存在，别打断整场会话
            continue
        if SKIP_PARTS & set(item.parts[depth:]):
            continue
        out.append(item)
    return out


def _transcript_files(path: Path) -> list[Path]:
    """这一场会话该读哪些文件：**只取一层**（合并版 > 轮转版 > 兜底），绝不把同一份数据的副本读两遍。

    顺序与理由：
      1. `transcript_full.jsonl`（正文全、usage 与 transcript.jsonl 逐行一致）；
      2. `transcript.jsonl`（老布局 / 没有 full 版时）；
      3. `chunks/transcript_full/*.jsonl` → 4. `chunks/transcript/*.jsonl`（合并版被裁掉后的现场，按序拼就是同一份）；
      5. 都不认识 → `.system_generated` 下所有 `*.jsonl`（布局再变也不漏，靠 `_round_key` 的逐轮去重兜底）。
    """
    root = _session_root(path)
    files = _jsonl_under(root)
    for name in TRANSCRIPT_NAMES:
        hits = [item for item in files if item.name == name]
        if hits:
            return hits
    for owner in CHUNK_OWNERS:
        hits = [item for item in files if item.parent.name == owner and item.parent.parent.name == "chunks"]
        if hits:
            return hits
    if files:
        log.debug("antigravity 布局不认识，按 .system_generated 下全部 jsonl 读：%s（%d 份）", root, len(files))
        return files
    return [path] if path.is_file() else []


def _brain_id(path: Path) -> str:
    """会话 id：路径里 brain/<uuid>/ 的 <uuid>；结构不一样就退回上四级目录名，再不行用路径名。"""
    parts = path.parts
    if "brain" in parts:
        idx = len(parts) - 1 - parts[::-1].index("brain")
        if idx + 1 < len(parts):
            return parts[idx + 1]
    if path.is_dir():
        return path.name or str(path)
    return parts[-4] if len(parts) >= 4 else path.stem


def _round_key(obj: dict, idx: int, ts: float | None) -> str:
    """这一行的轮次身份（§1.3.1）：`step_index` + `created_at` + 类型 / 来源。

    为什么不只按 `step_index`：实测有 3 场会话是「续写 / 压缩后续跑」的 append-only 文件，
    step_index 会从头再数一遍（同一 step 号对应两次真实调用、时间与用量都不同）——
    只按 step_index 去重会把真账压掉；带上 created_at 就既不会误合并，也能挡住同一事件被写两遍。
    `step_index` 缺失时退回「行号 + 时间戳」，它天然唯一。
    """
    step = obj.get("step_index")
    stamp = "" if ts is None else f"{ts:.3f}"
    if step is None:
        return f"line:{idx}:{stamp}"
    return f"step:{step}:{stamp}:{obj.get('type')}:{obj.get('source')}"


def _brain(source, path: Path, *, year: int, tz: tzinfo | None = None) -> Session | None:
    """逐行扫这场会话的 transcript：认人话 / 模型回话 / 模型用量，其余（GENERIC 工具事件）只当正文背景。"""
    root = _session_root(path)
    files = _transcript_files(path)
    if not files:
        log.debug("antigravity 没有可读 transcript：%s", path)
        return None
    led = Ledger.of(source, path, session_id=_brain_id(root))
    rounds: dict[str, _Round] = {}
    seen_turns: set[str] = set()
    idx = 0
    for item in files:
        for obj in common.iter_jsonl(item):
            if not isinstance(obj, dict):
                continue
            idx += 1
            ts = common.to_epoch(obj.get("created_at") if obj.get("created_at") is not None else obj.get("timestamp"))
            if not in_year(ts, year, tz):
                continue
            who = str(obj.get("source") or "").strip().upper()
            kind = str(obj.get("type") or "").strip().upper()
            if who.startswith("SYSTEM"):
                continue  # 系统提示 / 权限说明：不是人打的字，也不是模型回的话
            led.note_model(str(obj.get("model") or ""))
            led.note_cwd(str(obj.get("cwd") or ""))
            common.remember_project_identity(led, common.project_identity_from_metadata(obj, source=DEFAULT_AGENT))
            key = _round_key(obj, idx, ts)
            usage = _tokens(obj)
            if usage is not None:
                # 同一身份只留最终 / 最大的那份 usage（§1.3.1）；并列取后出现的
                best = rounds.get(key)
                if best is None or usage.total >= best.usage.total:
                    rounds[key] = _Round(model=str(obj.get("model") or "").strip(), usage=usage)
                led.saw += 1
            text = common.text_of(obj.get("content"))
            if who.startswith("USER") or who == "HUMAN" or kind == "USER_INPUT":
                if key in seen_turns:
                    continue  # 同一行被写两遍：turns 不虚增（I5）
                seen_turns.add(key)
                led.saw += 1
                led.user(ts, text)
            elif who == "MODEL" or kind == "PLANNER_RESPONSE":
                led.saw += 1
                led.assistant(ts, text)
    # 去重后的每一轮进账本，收尾时由 Ledger 一轮一个 UsageSlice（长上下文逐轮判，§1.3.2）
    for rnd in rounds.values():
        led.add_usage(rnd.usage, model=rnd.model)
    return led.session()
