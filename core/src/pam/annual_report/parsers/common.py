# 解析层公用工具（WP-A2）：流式 JSONL（含 zstd 归档）、整份 JSON、时间归一、SQLite 只读、文本清洗。
# 口径见 CONTRACT.md §4.1b —— 这里的签名是 A3（antigravity/dsh/gemini/sqlite/jsonl_generic）的 import 契约，不许改。
# 三条硬纪律：
#   1. 单文件流式读，不整份进内存（6500 个文件 / 1.5GB 要能冷扫 P95 ≤ 8s）；
#   2. 脏数据一律 log.debug 记原因后跳过或返回 None，绝不往上抛（census 的分块任务不许被一个坏文件打断）；
#   3. 跨年文件按**行内事件时间**判年（event_year），文件 mtime 只用来剪枝。
from __future__ import annotations

import json
import logging
import re
import sqlite3
import subprocess
from contextlib import contextmanager
from contextvars import ContextVar
from collections.abc import Callable, Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import quote

from ...agent_ingest import parse as _parse
from ...agent_ingest.scanner import _zst_stream, is_archive
from ..types import PROJECT_IDENTITY_KINDS, ProjectIdentity, ProjectIdentityProvenance

log = logging.getLogger(__name__)

_PARSE_ERROR_STATE: ContextVar[dict[str, bool] | None] = ContextVar("annual_report_parse_error_state", default=None)


@contextmanager
def capture_parse_errors():
    """给本次文件解析收集内部已处理的失败；不改变年报扫描继续读取其他文件的行为。"""
    state = {"failed": False, "discovery_errors": 0}
    token = _PARSE_ERROR_STATE.set(state)
    try:
        yield state
    finally:
        _PARSE_ERROR_STATE.reset(token)


def record_parse_error() -> None:
    """标记当前捕获范围内的单文件读取或解析失败。"""
    state = _PARSE_ERROR_STATE.get()
    if state is not None:
        state["failed"] = True


def record_discovery_error() -> None:
    """标记来源发现阶段的一个不可忽略 I/O 失败。"""
    state = _PARSE_ERROR_STATE.get()
    if state is not None:
        state["discovery_errors"] = int(state.get("discovery_errors") or 0) + 1

_CHUNK = 1 << 20  # 流式读的块大小：1MB 够大（少 syscall），又不至于单块就吃掉内存
_MAX_JSON = 256 << 20  # 整份 JSON 的软上限：再大就放弃（Gemini/Hermes/Cline 的会话文档都在几 MB 量级）
_URL_RE = re.compile(r"\b(?:https?|ftp|file|ssh|ws|wss)://[^\s<>\"'）】]+", re.I)
_REMINDER_RE = re.compile(r"<system[-_]reminders?\b[^>]*>.*?</system[-_]reminders?>", re.S | re.I)
_FENCE_RE = re.compile(r"```.*?(?:```|$)", re.S)  # 代码块：整段删（堆栈/大段代码是关键词与凌晨原话的脏词源）
_INLINE_RE = re.compile(r"`([^`\n]{0,300})`")  # 行内代码：留内容去反引号（it's `pytest` 这种要保住词）
_WIN_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s\"'<>|]+")
_ABS_ROOT_RE = re.compile(r"/(?:Users|home|root|usr|var|tmp|private|opt|etc|Library|System|Applications|Volumes|mnt|data|srv|proc)"
                          r"/[\w.@%+-]*(?:/[\w.@%+-]+)*")
_POSIX_PATH_RE = re.compile(r"(?:/[A-Za-z0-9._@%+-]+){2,}/?")
_SPACE_RE = re.compile(r"\s+")  # 换行也压成空格：清洗后要进 Top 词 / 凌晨原话，不能带换行
_ISO_NO_COLON_RE = re.compile(r"^(.*[+-]\d{2})(\d{2})$")
_NUM_RE = re.compile(r"^\d+(?:\.\d+)?$")


# ---------------------------------------------------------------- 行读取

def iter_jsonl(path: Path, *, max_line: int = 8_000_000,
               need: tuple[str | bytes, ...] = (),
               skip: tuple[str | bytes, ...] = ()) -> Iterator[dict]:
    """流式逐行读 JSONL：坏行跳过、单行超过 max_line 整行跳过，`.jsonl.zst` / `.jsonl.zstd` 自动解压。

    只产 dict（JSON 数组 / 标量行跳过）。解码按 UTF-8 容错（replace 语义由 json 自己抛的 ValueError 兜住），
    所以被截断的尾巴行不会污染整个文件。

    字节级预筛（CONTRACT-v3.3 §9）——两个可选开关，默认空元组 = 老行为一字不差：
      * `need`：行内**一个都不含**这些字节片段 → 直接丢，不做 decode 也不做 `json.loads`
       （实测 `json.loads` 比一次 `bytes.__contains__` 慢两个数量级，1.5GB 冷扫靠它省时间）；
      * `skip`：行内含**任一**片段 → 整行丢掉，用来甩掉大块 `tool_result` / `snapshot` 回显行
       （这类行只有一个巨型文本字段，对 token 计数、用户原话、元数据都没贡献）。
    两者都只看原始字节，不解析、不抛错；片段大小写必须与文件里的写法一致（JSON 键名/类型值是固定写法）。
    先 `skip` 后 `need` 只为省扫描：要丢的行不必再走白名单，两个判定的结果与顺序无关。
    """
    p = Path(path)
    need_bytes = _needles(need)
    skip_bytes = _needles(skip)
    filtered = 0
    for line_no, raw in _iter_lines(p, max_line):
        if len(raw) < 2:  # 空行 / 单字符行：JSON 对象至少要 "{}" 两个字节
            continue
        if skip_bytes and any(frag in raw for frag in skip_bytes):
            filtered += 1
            continue
        if need_bytes and not any(frag in raw for frag in need_bytes):
            filtered += 1
            continue
        try:
            # 先自己 decode 再 loads：cpython 的 json.loads(bytes) 要额外探一次编码，实测慢 ~30%
            text = raw.decode("utf-8", "replace")
            try:
                obj = json.loads(text, parse_int=_json_safe_int)
            except TypeError:
                # 轻量测试替身的 loads 只接一个参数；保持真实解析走安全整数钩子。
                obj = json.loads(text)
        except ValueError as exc:  # 截断行 / 非 JSON 行：跳过
            log.debug("坏 JSON 行跳过 %s:%d（%s）", p, line_no, exc)
            record_parse_error()
            continue
        if isinstance(obj, dict):
            yield obj
        else:
            log.debug("非对象行跳过 %s:%d（%s）", p, line_no, type(obj).__name__)
            record_parse_error()
    if filtered:
        log.debug("字节预筛丢行 %s：%d 行", p, filtered)


def _json_safe_int(text: str):
    """JSON 大整数不触发 Python 4300 位限制，也不变成 float：超安全范围的数字保留原十进制文本。
    这样 token 维度会被当缺失，但大整数消息 ID 仍保留原值、不会因哨兵而把不同回合误合并。"""
    if len(text) < 16:  # 常见的时间、用量和流式片段序号一定在安全范围内
        return int(text)
    digits = text[1:] if text.startswith("-") else text
    if len(digits) > 16:
        return text
    value = int(text)
    return value if -(1 << 53) < value < (1 << 53) else text


def _needles(parts: tuple[str | bytes, ...]) -> tuple[bytes, ...]:
    """预筛片段统一成 bytes（str 按 UTF-8 编码）；空串丢掉，免得空片段匹配所有行把整份文件筛没。"""
    out: list[bytes] = []
    for part in parts:
        frag = part.encode("utf-8") if isinstance(part, str) else bytes(part)
        if frag:
            out.append(frag)
    return tuple(out)


def _iter_lines(path: Path, max_line: int) -> Iterator[tuple[int, bytes]]:
    """(行号, 行字节)：普通文件用 readline 循环（单行长度有硬上限，超长的整行丢掉）；
    压缩归档没有 readline，走 `_split_lines` + `scanner._zst_stream`（venv 没有 zstandard 时它回退到 CLI）。"""
    try:
        if is_archive(str(path)):
            with _zst_stream(str(path), check_exit=True) as stream:
                if stream is None:
                    log.debug("没有 zstd 解压器，跳过压缩会话：%s", path)
                    record_parse_error()
                    return
                yield from _split_lines(stream.read, max_line)
            return
        with open(path, "rb") as fh:
            line_no = 0
            while True:
                raw = fh.readline(max_line + 2)  # 多读两个字节：好把「正好 max_line」和「超了」分开
                if not raw:
                    break
                line_no += 1
                if len(raw) > max_line + 1:  # 超长行：读到换行为止，整行不给上层
                    if not raw.endswith(b"\n"):
                        while True:
                            rest = fh.readline(_CHUNK)
                            if not rest or rest.endswith(b"\n"):
                                break
                    log.debug("超长行跳过 %s:%d（> %d 字节）", path, line_no, max_line)
                    record_parse_error()
                    continue
                yield line_no, raw.rstrip(b"\r\n")
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("读会话文件失败 %s：%s", path, exc)
        record_parse_error()


def _split_lines(read: Callable[[int], bytes], max_line: int) -> Iterator[tuple[int, bytes]]:
    """把 `read(n)` 的字节流切成行：超长行原地丢弃（不攒进内存），行尾 `\\r` 去掉（Windows 上写的会话）。"""
    buf = bytearray()
    overflow = False  # 这一行的前半段已被判超长：读到换行为止都丢
    line_no = 0
    while True:
        chunk = read(_CHUNK)
        if not chunk:
            break
        pos = 0
        while pos < len(chunk):
            # 只在新读的块里找换行。跨块的大行不反复复制、搜索已读前缀。
            nl = chunk.find(b"\n", pos)
            end = len(chunk) if nl < 0 else nl
            if not overflow and len(buf) + end - pos > max_line:
                overflow = True
                buf.clear()
                record_parse_error()
            if nl < 0:
                if not overflow:
                    buf.extend(chunk[pos:])
                break
            line_no += 1
            if not overflow:
                if buf:
                    buf.extend(chunk[pos:nl])
                    line = bytes(buf)
                    buf.clear()
                else:
                    line = chunk[pos:nl]
                yield line_no, (line[:-1] if line.endswith(b"\r") else line)
            overflow = False
            pos = nl + 1
    if buf and not overflow and len(buf) <= max_line:
        yield line_no + 1, bytes(buf[:-1] if buf.endswith(b"\r") else buf)


def read_json(path: Path) -> object | None:
    """整份 JSON（Gemini / Hermes / Cline 的文档型会话）；不存在 / 坏文件 / 超大返回 None。支持 `.zst/.zstd`。"""
    p = Path(path)
    try:
        if is_archive(str(p)):
            with _zst_stream(str(p), check_exit=True) as stream:
                if stream is None:
                    log.debug("没有 zstd 解压器，跳过压缩会话：%s", p)
                    record_parse_error()
                    return None
                parts: list[bytes] = []
                total = 0
                while True:
                    chunk = stream.read(_CHUNK)
                    if not chunk:
                        break
                    parts.append(chunk)
                    total += len(chunk)
                    if total > _MAX_JSON:
                        log.debug("压缩 JSON 超过上限，跳过：%s", p)
                        record_parse_error()
                        return None
                raw = b"".join(parts)
        else:
            if p.stat().st_size > _MAX_JSON:
                log.debug("JSON 超过上限，跳过：%s", p)
                record_parse_error()
                return None
            raw = p.read_bytes()
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("读 JSON 失败 %s：%s", p, exc)
        record_parse_error()
        return None
    if not raw:
        log.debug("空 JSON 文件：%s", p)
        record_parse_error()
        return None
    try:
        return json.loads(raw)
    except ValueError as exc:
        log.debug("坏 JSON 文件 %s：%s", p, exc)
        record_parse_error()
        return None


# ---------------------------------------------------------------- 时间

def to_epoch(value: Any) -> float | None:
    """ISO 串 / 秒 / 毫秒（顺带认微秒、纳秒）/ datetime → epoch 秒；认不出或非正数返回 None。

    无时区的 ISO 串按 UTC 解释（各家会话文件里的裸时间都是 UTC 语义，见 types.py 的口径注释）。
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    if isinstance(value, (int, float)):
        x = float(value)
        if x <= 0:
            return None
        if x >= 1e17:  # 纳秒
            return x / 1e9
        if x >= 1e14:  # 微秒
            return x / 1e6
        if x >= 1e11:  # 毫秒
            return x / 1e3
        return x
    text = str(value).strip()
    if not text:
        return None
    if text[0].isdigit() and _NUM_RE.fullmatch(text):
        return to_epoch(float(text))
    iso = text
    if iso[-1] in "Zz":
        iso = iso[:-1] + "+00:00"
    elif len(iso) > 5 and iso[-5] in "+-" and iso[-4:].isdigit():  # +0800 / -0700：fromisoformat 不认没冒号的偏移
        m = _ISO_NO_COLON_RE.match(iso)
        if m:
            iso = f"{m.group(1)}:{m.group(2)}"
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        log.debug("认不出的时间格式：%r", text)
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def event_year(ts: float, tz: Any = None) -> int:
    """epoch 秒 → 该事件在 tz 下的本地年；跨年文件「哪些行算今年的」只认这一个口径。tz=None 走系统本地时区。"""
    return datetime.fromtimestamp(ts, tz).year


def year_window(year: int, tz: Any = None) -> tuple[float, float]:
    """目标年的 epoch 区间 [起, 止)：tz 下 1-1 00:00 到次年 1-1 00:00。

    解析器一个文件只算一次，然后逐行 `start <= ts < end`：比每行 datetime.fromtimestamp 快一个数量级
    （尤其 tz=None 要现查系统时区）。语义与 event_year(ts, tz) == year 一致。
    """
    return (datetime(year, 1, 1, tzinfo=tz).timestamp(),
            datetime(year + 1, 1, 1, tzinfo=tz).timestamp())


def span(times: list[float]) -> tuple[float, float]:
    """(最早, 最晚)；空列表或全是 0 返回 (0.0, 0.0)（census 拿 0 当「没有时间」。）"""
    vals = [float(t) for t in times if t]
    if not vals:
        return 0.0, 0.0
    return min(vals), max(vals)


# ---------------------------------------------------------------- 模型名（契约 §1.3.3 根部口径）

# 显式占位模型名：它们不是模型，是「这段回包没有真模型」的标记（错误消息 / 合成消息 / 客户端自己都说不知道）。
# 存小写，判定前统一小写化，所以 `<Synthetic>` / `<SYNTHETIC>` / `UNKNOWN` 一并算占位。
# **不含空串**：空名不是占位，是源里没写模型名（opencode 无 modelID、kimi 的 step.end、muse、codebuddy 都这样），
# 按「空名 = 占位」整轮丢掉就是静默丢账（实测 120–1020 token/轮）。空名一律照记账，见 billing_model()。
PLACEHOLDER_MODELS = frozenset({"<synthetic>", "synthetic", "unknown"})


def placeholder_model(name: Any) -> bool:
    """这个模型名是不是**显式占位**（§1.3.3）：只有 `<synthetic>` / `synthetic` / `unknown`（大小写不敏感）为 True。

    空串 / 纯空白 / None **不是**占位 —— 那是「源里没写模型名」，与「源里明说没有真模型」是两件事：
    前者照样有真 usage，丢掉就是静默丢账；后者是错误 / 合成消息，整轮不许进账单。
    这是全解析层唯一的占位判定（各家处理器都调它，不许在各自文件里再抄一份名单）。
    """
    return str(name or "").strip().lower() in PLACEHOLDER_MODELS


def real_model(name: Any) -> str:
    """**会话主模型候选**用的模型名：真名原样返回，显式占位与空名返回 ""。

    只管「绝大多数轮跑的是哪个模型」这一件事（`§8.2` 的占位名不许当主模型）。
    **不代表这一轮记不记账**：记账口径是 `billing_model`（空名照样记账）。两份名单分工不同，别合并。
    """
    value = str(name or "").strip()
    return "" if not value or placeholder_model(value) else value


def billing_model(round_model_name: Any, session_model: Any = "") -> str | None:  # default-ok: 空串=这一场会话没有已知模型名（记账按未知模型 0 价），不是安全默认值
    """一轮回包该记在哪个模型名下：`None` = 整轮不记账；`str` = 记账用的模型名（可能是 `""`）。

    判定顺序（与 §1.3.3 逐字对齐）：
      1. 这一轮自己报的模型名是**显式占位** → `None`（整轮不进切片、不进 usage；这是唯一允许丢账的情形）；
      2. 这一轮报了真模型名 → 用它；
      3. 这一轮模型名为空（源里没写）→ 取会话级模型 `session_model`；
      4. 会话级也没有（或它本身就是占位）→ 返回 `""`：切片 `model=""`、按未知模型 0 价计费，
         但 token 一分不少地进 `usage.total` 与切片 —— 空名绝不构成丢账理由。
    """
    name = str(round_model_name or "").strip()
    if placeholder_model(name):
        return None
    if name:
        return name
    fallback = str(session_model or "").strip()
    return "" if placeholder_model(fallback) else fallback


# ---------------------------------------------------------------- SQLite


def connect_ro(path: Path) -> sqlite3.Connection | None:
    """SQLite 只读 + immutable 打开：不改库、不生成 -wal/-shm，打不开返回 None。

    只读姿态是硬要求（这些库都是 IDE / CLI 正在用的活库，写一下就毁了）。
    """
    p = Path(path)
    try:
        if not p.is_file():
            log.debug("SQLite 不存在：%s", p)
            record_parse_error()
            return None
    except OSError as exc:
        log.debug("SQLite stat 失败 %s：%s", p, exc)
        record_parse_error()
        return None
    target = str(p.absolute()).replace("\\", "/")
    try:
        return sqlite3.connect(f"file:{quote(target, safe='/:')}?mode=ro&immutable=1", uri=True, timeout=5.0)
    except (sqlite3.DatabaseError, sqlite3.InterfaceError, ValueError) as exc:
        # 打不开就退回 None（census 会把这条源当「没数据」）；不用 sqlite3.Error 宽捕获，吞错棘轮会拦
        log.debug("SQLite 只读打开失败 %s：%s", p, exc)
        record_parse_error()
        return None


# ---------------------------------------------------------------- 文本

def clean_text(text: str) -> str:
    """用户原话清洗：先复用 `agent_ingest.parse.clean`（去 IDE 包的上下文标签、还原 `<user_query>`），
    再删 `<system-reminder>`、代码块、URL、绝对路径，最后压掉多余空白。

    census 的 Top 词与凌晨原话都用这一份文本，脏词（堆栈、链接、本机路径）必须在这里清干净。
    """
    if not text:
        return ""
    s = _parse.clean(text)
    if "<" in s:
        s = _REMINDER_RE.sub(" ", s)
    if "```" in s:
        s = _FENCE_RE.sub(" ", s)
    if "`" in s:
        s = _INLINE_RE.sub(r"\1", s)
    if "://" in s:
        s = _URL_RE.sub(" ", s)
    if "\\" in s:
        s = _WIN_PATH_RE.sub(" ", s)
    if "/" in s:
        s = _ABS_ROOT_RE.sub(" ", s)
        s = _POSIX_PATH_RE.sub(" ", s)
    s = _SPACE_RE.sub(" ", s)
    return s.strip()


def text_of(content: Any) -> str:
    """消息 content → 纯文本：`"str"` / `[{"type":"text","text":…}]` / `{"text":…}` / `{"content":…}`。

    只收正文类型（text / input_text / output_text）；thinking、tool_use、tool_result 一律不算用户原话。
    """
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        inner = content.get("text")
        if isinstance(inner, str):
            return inner
        nested = content.get("content")
        return text_of(nested) if nested is not None else ""
    if isinstance(content, (list, tuple)):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                kind = item.get("type")
                body = item.get("text")
                if isinstance(body, str) and kind in (None, "text", "input_text", "output_text"):
                    parts.append(body)
        return "\n".join(parts)
    return ""


def as_count(value: Any) -> int:
    """宽松取 token 数：None / bool / 非数字串都归 0，负值归 0（各家 usage 字段偶尔是字符串或负数）。"""
    if value is None or isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return max(0, int(value))
    try:
        return max(0, int(float(str(value).strip())))
    except (TypeError, ValueError):
        return 0


def project_of(cwd: str) -> str:
    """cwd → 工作区末级目录名（历史辅助工具；**不是项目身份**）。

    旧的 parser / 单测曾拿它当项目名。新口径里目录 basename 只用于工作区归组，项目身份一律走
    `make_project_identity` / `project_identity_from_metadata`；保留本函数只为旧调用方不改签名。
    """
    s = str(cwd or "").strip().rstrip("/\\")
    if not s:
        return "unknown"
    return s.replace("\\", "/").rsplit("/", 1)[-1] or "unknown"


# ---------------------------------------------------------------- 显式项目身份（只有证据才成立）

def make_project_identity(project_id: Any, name: Any, *, kind: str, source: str, field: str,
                          record_id: Any = "") -> ProjectIdentity | None:  # default-ok: 缺独立记录号时用 project_id 回查
    """显式来源 → `ProjectIdentity`；缺稳定 ID / 显式名字 / 合法 kind 一律返回 None。

    这里不按名字长短、占位词、哈希形状、目录名做过滤：只要是权威来源明说的登记 / 元数据，就原样成立。
    """
    pid = str(project_id or "").strip()
    label = " ".join(str(name or "").split())
    if not pid or not label or kind not in PROJECT_IDENTITY_KINDS or not str(source or "").strip() \
            or not str(field or "").strip():
        return None
    prov = ProjectIdentityProvenance(kind=str(kind), source=str(source), field=str(field),
                                     record_id=str(record_id or pid).strip())
    return ProjectIdentity(project_id=pid, name=label, provenance=prov)


def native_project_identity(source: str, raw_id: Any, name: Any, *, field: str,
                           record_id: Any = "", provenance_source: str = "") -> ProjectIdentity | None:  # default-ok: 缺省取 raw_id / source
    """工具原生显式项目元数据 → 带独立命名空间的规范 ID（不同工具的裸 ID 不会误撞）。"""
    pid = str(raw_id or "").strip()
    if not pid:
        return None
    prefix = f"native:{source}:"
    canonical = pid if pid.startswith(prefix) else prefix + pid
    return make_project_identity(canonical, name, kind="tool_native", source=provenance_source or source,
                                 field=field, record_id=record_id or pid)


def remember_project_identity(holder: Any, identity: ProjectIdentity | None) -> None:
    """会话/构建器只记首个显式项目身份，后续目录或弱声明不能覆盖它。"""
    if identity is not None and holder.project_identity is None:
        holder.project_identity = identity
        holder.project_identity_provenance = identity.provenance


_NATIVE_ID_KEYS = ("project_id", "projectId", "projectID", "projectHash")
_NATIVE_NAME_KEYS = ("project_name", "projectName", "projectTitle", "project_title")
_PROJECT_REF_ID_KEYS = ("id", "project_id", "projectId", "projectID", "hash")
_PROJECT_REF_NAME_KEYS = ("name", "project_name", "projectName", "title")


def _text_scalar(value: Any) -> str:
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, (str, int)):
        return str(value).strip()
    return ""


def project_identity_from_metadata(meta: Any, *, source: str, field_prefix: str = "",
                                   id_keys: tuple[str, ...] = _NATIVE_ID_KEYS,
                                   name_keys: tuple[str, ...] = _NATIVE_NAME_KEYS) -> ProjectIdentity | None:
    """会话元数据行里**同时**存在显式项目 ID 与项目名时，才认定是工具原生项目元数据。

    只查元数据行（session/session_meta 等）或顶层对象，不扫用户 / 助手正文；只有 `cwd` / `workspace` /
    `directory` 或只有 `projectHash`（没有显式名字）都不会在这里变成项目。嵌套的 `project: {id, name}`
    是显式成对写法；两者缺一就返回 None。
    """
    if not isinstance(meta, Mapping):
        return None
    prefix = f"{field_prefix}." if field_prefix else ""
    for id_key in id_keys:
        raw_id = _text_scalar(meta.get(id_key))
        if not raw_id:
            continue
        for name_key in name_keys:
            label = _text_scalar(meta.get(name_key))
            if label:
                return native_project_identity(source, raw_id, label,
                                               field=f"{prefix}{id_key}+{name_key}", record_id=raw_id)
    nested = meta.get("project")
    if isinstance(nested, Mapping):
        raw_id = next((_text_scalar(nested.get(k)) for k in _PROJECT_REF_ID_KEYS if _text_scalar(nested.get(k))), "")
        label = next((_text_scalar(nested.get(k)) for k in _PROJECT_REF_NAME_KEYS if _text_scalar(nested.get(k))), "")
        if raw_id and label:
            return native_project_identity(source, raw_id, label,
                                           field=f"{prefix}project.id+project.name", record_id=raw_id)
    return None
