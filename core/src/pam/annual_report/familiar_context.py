# Familiar 原生上下文（CONTRACT v4.2 §6.2）：年终报告里「他自己」那一层 —— 在做的事、开着的目标、画像、关于你、
# 记得住的说法、屏蔽的目录、遗忘的说法、开着的数据源。**只读**：本模块不写库、不写文件、不改任何 Familiar 状态与开关。
#
# 口径（逐条对齐 §6.2，别在这里另立一套）：
#   - collect(app) 是唯一入口；app=None、或任何一步取数抛错 → 空上下文（is_empty() 为 True），绝不往上抛；
#   - 取数一律软探测（getattr / try-except）：宿主没有这个模块、这个方法、这张表、这一列，就当那一条没有，
#     **不要求**宿主字段一定存在（独立 CLI / 评测仓 import 本模块不炸，也不拉起 Familiar 的任何运行时）；
#   - 每个字段都接 Familiar 既有注册表与守卫，不另起平行轮子：
#       projects       ← mem/work_graph.snap(app)（大事 + made_by）＋ mem/history_loop.projects(app)（项目现状）＋ tasking/goals.own("active")
#       goals          ← app.goals.own("active")（他自己开的目标；接过来的目标不算）
#       portrait       ← app.portrait.get()（mem/memory_portrait.Portrait），「边界 / Boundaries」键与整节都剔掉
#       about_you      ← app.about_you.get()["text"]（mem/about_you.AboutYou）；没有正文时读 memory/about_you.md，≤4000 字
#       claims         ← memory_claims：status='kept' 且 sensitivity!='sensitive'
#       blocked_dirs   ← guard/credpaths.blocked_folders(app)（<data_dir>/blocked_folders.json）
#       forgotten      ← mem/forget_block.rules(app.db)（禁用表 + 墓碑）
#       sources_enabled← app.ingest.sources() 里 read_enabled 为真的源 id（原样；给 allows_path 这类老调用方）
#       sources_disabled ← app.ingest.sources() 里 read_enabled=0 的行，**归一成 parser 的 source.id**
#                        （agent.claude_code → claude；详见 _parser_ids —— 真实 Core 是两套命名，直接比会全判成「没开」）
#       ingest_all_off ← app.ingest.on() 明说关着，或已登记源非空却没一条 read_enabled 为真
#   - 四重护栏（每一条都有单测）：
#     ① 源开关：ingest_sources.read_enabled=0 的源**不进** sources_enabled，并且进 sources_disabled（census 的**黑名单**）；
#     ② 屏蔽目录：blocked_folders.json 里的目录 allows_path() 返回 False，且它的项目**不进** projects；
#     ③ 遗忘：forget_block 词条进 forgotten，scrub() 按句把它们从提示词与产物里过滤掉；
#     ④ 敏感记忆：sensitivity='sensitive' 的记忆**绝不进** claims（收集期就拦，scrub 不必再兜这一层）。
#   - 延迟 import：模块顶层只有标准库，Familiar 的模块都在函数里取（_api），取不到就退空。
from __future__ import annotations

import functools
import contextvars
import importlib
import json
import logging
import os
import re
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("pam.annual_report.familiar_context")

ABOUT_YOU_MAX = 4000  # about_you 正文进上下文的字数上限（§6.2）
NAME_MAX, NOTE_MAX = 80, 160  # 项目名 / 一行说明的截断：只给命名那一步当原料，不做整段搬运


class PrivacyPolicyUnavailable(RuntimeError):
    """宿主模式下隐私策略（源开关 / 屏蔽目录 / 遗忘词）读不出来。

    宿主模式与独立 CLI/评测模式的分界不是「能不能扫到文件」，而是「有没有宿主隐私约束要遵守」：
    宿主在，就必须拿到一份可判定的策略；读不到时只能停（fail closed），绝不能退成 ctx=None 继续扫描。
    独立模式直接调用 `census.scan(ctx=None)`，不经过这个入口。
    """

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = str(reason)


# 宿主要求 fail closed 的上下文契约：缺任何一个关键字段都说明策略不可判定（不能按空清单放行）。
_REQUIRED_CTX_FIELDS = ("blocked_dirs", "sources_disabled", "sources_enabled", "ingest_all_off",
                        "forgotten", "scrub")

# 最近一次宿主隐私上下文读取失败的原因。记在模块里而不是只打日志：调用方与排障都能拿到明确原因。
_LAST_FAILURE: dict[str, Any] | None = None

# 严格模式（仅 host_context / host_scope 打开）：护栏字段读不出来就抛 PrivacyPolicyUnavailable，
# 而不是像 collect() 的软降级那样悄悄变成空清单。用 ContextVar 而不是全局 bool：RPC 在工作线程里并发跑。
_STRICT: contextvars.ContextVar[bool] = contextvars.ContextVar("pam_annual_familiar_context_strict", default=False)


def _strict() -> bool:
    return bool(_STRICT.get())


def record_failure(reason: str, *, error: Any = None) -> dict[str, Any]:
    """在 familiar_context 模块留一条隐私策略读取失败的原因（同时打 warning 日志）。"""
    global _LAST_FAILURE
    detail = "" if error is None else f"{type(error).__name__}: {error}"
    _LAST_FAILURE = {"reason": str(reason), "error": detail}
    log.warning("familiar_context: 隐私策略读取失败，已停止生成（%s）%s", reason,
                f"：{detail}" if detail else "")
    return dict(_LAST_FAILURE)


def last_failure() -> dict[str, Any] | None:
    """最近一次隐私策略读取失败的原因；没有失败过返回 None。"""
    return dict(_LAST_FAILURE) if _LAST_FAILURE is not None else None


def clear_failure() -> None:
    """清掉失败记录（测试隔离 / 排障复位用）。"""
    global _LAST_FAILURE
    _LAST_FAILURE = None


def validate_context(ctx: Any) -> FamiliarContext:
    """宿主模式拿到的上下文必须完整可判：None / 缺关键字段一律抛 PrivacyPolicyUnavailable。

    为什么单独校验：`census` 里过去用 `getattr(ctx, "blocked_dirs", ())` 软读缺字段，
    一个返回 None 或半截对象的 `collect` 会悄悄变成「没有屏蔽、没有关源、没有遗忘词」，然后照常扫盘。
    """
    if ctx is None:
        raise PrivacyPolicyUnavailable("context_missing")
    missing = [name for name in _REQUIRED_CTX_FIELDS if not hasattr(ctx, name)]
    if missing:
        raise PrivacyPolicyUnavailable("context_incomplete:" + ",".join(missing))
    if not callable(getattr(ctx, "scrub", None)):
        raise PrivacyPolicyUnavailable("context_incomplete:scrub")
    for name in ("blocked_dirs", "sources_disabled", "sources_enabled", "forgotten"):
        if getattr(ctx, name, None) is None:
            raise PrivacyPolicyUnavailable(f"context_incomplete:{name}")
    return ctx  # type: ignore[return-value]

# 取数的真实失败面（软探测用）：宿主半装配（AttributeError / TypeError）、库坏了 / 表缺列缺（sqlite3 那两条）、
# 数据与配置畸形（ValueError / KeyError / IndexError）、盘与权限（OSError）、宿主自己的运行期错（RuntimeError），
# 外加编码 / 查找 / 算术（时间戳为 None 时换算就会抛）。**刻意不写 `Exception`**，也不写 `sqlite3.Error`
# （它就是 DatabaseError 的别名，吞错棘轮按宽捕获计）—— 列全失败面，但只列真实会发生的。
# 这里不列 `RpcError`：本模块顶层只许有标准库（独立 CLI 直接 import 本文件时相对 import 就不成立），
# 而它守的都是服务层取数（goals / portrait / ingest.sources / db.all），服务层不抛 app 层那个 RpcError。
SQLITE_ERRORS = (sqlite3.DatabaseError, sqlite3.InterfaceError)
HOST_ERRORS = (AttributeError, TypeError, ValueError, KeyError, IndexError, OSError, RuntimeError,
               UnicodeError, LookupError, ArithmeticError, *SQLITE_ERRORS)
# importlib 拉起 Familiar 的模块：模块自身装配失败（缺依赖 ImportError / 装配期抛错）也算「没有这一层」。
IMPORT_ERRORS = (*HOST_ERRORS, ImportError)

# 项目排序档位：0 是他自己定过名字的大事（made_by='user'，最高优先），1 是他机器上真在做的工作目录（事实级），
# 2 是 Familiar 归类时起的名字，3 是他自己开的目标。去重时同一档位先到先得，低档位压掉高档位。
_RANK_USER, _RANK_HISTORY, _RANK_GRAPH, _RANK_GOAL = 0, 1, 2, 3

_BOUNDARY_KEY = frozenset({"边界", "boundary", "boundaries"})  # 画像里整节不要的那一节（§6.2 portrait 已剔「边界」键）
_BOUNDARY_HEAD = re.compile(r"^#{1,6}\s*(?:边界|Boundar(?:y|ies))\b", re.I)
_HEADING = re.compile(r"^(#{1,6})\s")
_SENT = re.compile(r"[^。！？!?…\n]*[。！？!?…\n]|[^。！？!?…\n]+")  # 按句切（句末标点跟着前一句走）
_DEVICE_KEY = re.compile(r"^node:([^:]+):(.*)$")  # work_graph.dir_key / history_projects.project 的「设备 + 路径」写法
_NOT_WORD = re.compile(r"[\s\W_]+")
_CURRENT_TIME = object()


# ---------------------------------------------------------------- 延迟 import


@functools.lru_cache(maxsize=32)
def _mod(dotted: str) -> Any | None:
    """按相对名字取 Familiar 的一个模块（`.privacy` / `..mem.work_graph`）；取不到返回 None 并记住这一次。
    相对名字跟着本模块的 __package__ 走：独立 CLI / 评测仓里直接 import 本文件时 __package__ 不对，这里一律返回 None，
    不会把 Familiar 拉起来。"""
    try:
        return importlib.import_module(dotted, package=__package__ or "")
    except IMPORT_ERRORS:  # 取不到就是没有这一层（模块不在 / 依赖缺 / 装配期抛错），不算错误
        return None


@functools.lru_cache(maxsize=32)
def _api(dotted: str, name: str) -> Callable | None:
    """模块上的一个可调用对象（`_mod` 的薄封装）；不是函数 / 取不到一律 None。"""
    mod = _mod(dotted)
    if mod is None:
        return None
    fn = getattr(mod, name, None)
    return fn if callable(fn) else None


def _call(dotted: str, name: str, *args: Any, **kw: Any) -> Any:
    """取到就调一次，取不到或调炸都返回 None（软探测：缺模块 / 缺方法 / 宿主状态怪，一律当「没有这一条」）。"""
    fn = _api(dotted, name)
    if fn is None:
        return None
    try:
        return fn(*args, **kw)
    except HOST_ERRORS as e:  # 单个来源取数失败不影响其它来源（宿主那一条的真实失败面，不是全 Exception）
        log.debug("familiar_context: %s.%s 取数失败：%s", dotted, name, e)
        return None


# ---------------------------------------------------------------- 小工具


def _text(value: Any, limit: int) -> str:
    """一段文字压成一行并截断（空 / 非字符串一律空串）。"""
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return ""
    return " ".join(str(value).split())[:limit]


def _key(name: Any) -> str:
    """比较名字用的键（去空白 / 符号 / 下划线并转小写）：有 base.textnorm 就用它，取不到按同一口径就地做。"""
    fn = _api("..base.textnorm", "key")
    if fn is not None:
        try:
            return str(fn(name) or "")
        except HOST_ERRORS:  # 归一化那一步炸了就按本文件同一口径就地做
            pass
    return _NOT_WORD.sub("", str(name or "")).lower()


def _norm_path(path: Any) -> str:
    """路径比较用的规范形：反斜杠转正斜杠、多余的斜杠并掉、去掉尾部分隔符（根 / 保留）。大小写**不**在这里动。"""
    s = str(path or "").strip().strip("\"'")
    if not s:
        return ""
    if s.startswith("~"):
        try:
            s = os.path.expanduser(s)
        except (RuntimeError, KeyError):  # 没有家目录（服务账号 / 容器）：原样比
            pass
    s = s.replace("\\", "/")
    while "//" in s[1:]:
        s = s[:1] + s[1:].replace("//", "/")
    return s.rstrip("/") or "/"


def _under_blocked(path: str, blocked: tuple[str, ...]) -> bool:
    """原路径与真实路径任一命中屏蔽目录即拒绝（根 /、软链、大小写等价；命中原文时不再探真实目录）。"""
    if not path or not blocked:
        return False
    def tidy(raw: Any) -> str:
        value = _norm_path(str(raw or ""))
        return value
    original = tidy(path).casefold().rstrip("/") or ("/" if str(path).strip() == "/" else "")
    if not original:
        return False
    lexical_hit = False
    for b in blocked:
        d = tidy(b).casefold().rstrip("/") or ("/" if str(b).strip() == "/" else "")
        if not d:
            continue
        if d == "/" or original == d or original.startswith(d + "/"):
            lexical_hit = True
            break
    if lexical_hit:
        return True
    try:
        real = os.path.realpath(os.path.expanduser(tidy(path))).casefold().rstrip("/") or "/"
    except OSError:
        real = original
    forms = {original, real}
    for b in blocked:
        d = tidy(b).casefold().rstrip("/") or ("/" if str(b).strip() == "/" else "")
        if not d:
            continue
        bases = {d}
        try:
            bases.add(os.path.realpath(os.path.expanduser(tidy(b))).casefold().rstrip("/") or "/")
        except OSError:
            pass
        if any(base == "/" or f == base or f.startswith(base + "/") for base in bases for f in forms):
            return True
    return False

def _owner_source(path: str) -> str:
    """这个路径归哪一条数据源（agent_ingest.sources.owner → agent_ingest.source_id）：认不出返回空串。
    只用来把「read_enabled=0 的源」也挡在 allows_path 之外（§6.2 的 blocked_folders / read_enabled 两条）。"""
    owner = _api("..agent_ingest.sources", "owner")
    if owner is None:
        return ""
    try:
        src = owner(path)
    except HOST_ERRORS:  # 归不到任何一条源：当没有源（不影响屏蔽目录那一条判据）
        return ""
    sid = str(getattr(src, "id", "") or "")
    if not sid:
        return ""
    fn = _api("..agent_ingest", "source_id")
    if fn is not None:
        try:
            return str(fn(f"agent:{sid}"))
        except HOST_ERRORS:  # 取不到归一 id 就按本文件的写法拼
            pass
    return f"agent.{sid}"



def _allows(path: Any, blocked: tuple[str, ...], enabled: tuple[str, ...]) -> bool:
    """路径能不能用：① 屏蔽目录前缀命中 → False；② 归某条数据源但那一条 read_enabled=0 → False；其余 True。
    blocked 与 enabled 只读不改（collect 与 FamiliarContext.allows_path 共用这一条判据，不各写一份）。"""
    p = _norm_path(path)
    if not p:
        return False
    if _under_blocked(p, blocked):
        return False
    sid = _owner_source(p)
    return not sid or any(_same_source(sid, e) for e in enabled)


def _same_source(one: str, other: str) -> bool:
    """两个源 id 是不是同一条源：ingest-schema 里同一个工具的历史写法不止一个
    （agent_ingest.SOURCE_ALIAS：claude → claude_code），按 agent_ingest.agent_of 归一后比，取不到就按名字比。"""
    if not one or not other:
        return False
    if one == other:
        return True
    fn = _api("..agent_ingest", "agent_of")
    if fn is not None:
        try:
            return str(fn(one)) == str(fn(other))
        except HOST_ERRORS:  # 归一失败就按名字后缀比（下面那一行）
            pass
    return one.split(".", 1)[-1] == other.split(".", 1)[-1]


@functools.lru_cache(maxsize=256)
def _parser_ids(source: str) -> tuple[str, ...]:
    """一条 ingest 源 id → 它管的 **parser `source.id`** 列表（护栏①的归一那一步）。

    为什么必须归一：真实 Core 的 `app.ingest.sources()` 给的是 ingest 目录名 `agent.<agent>`
    （`agent.claude_code` / `agent.codex` / `files`），而 `Session.source` 是解析器自己的 `source.id`
    （`claude` / `codex` / `opencode` / `pi` / `antigravity`）。两套命名直接比 → 真实 Core 上「开着」的
    claude / codex 全被判成「没开」，外部 Agent 被静默清零。

    归一规则：`agent_ingest.agent_of()` 把 `agent.claude_code` 折回 `claude`（`SOURCE_ALIAS` 的逆映射），
    那正是 parser 的 source.id；同一个 agent 在发现表里可能挂着多条 parser 源（`cursor` 与 `cursor_db`
    都属 `agent=cursor`），一并算上 —— 否则「关掉 Cursor」只挡掉 jsonl 那条，IDE 聊天库照样进账。
    不是 agent 的源（`files` 这类导入 / 设备源）归一后原样保留，census 侧比对不到任何 parser id 就忽略。
    """
    raw = str(source or "").strip()
    if not raw:
        return ()
    names = [raw]
    fn = _api("..agent_ingest", "agent_of")
    if fn is not None:
        try:
            names = [str(fn(raw) or raw)]
        except HOST_ERRORS:  # 归一那一步炸了就按原 id 比，下面照样补发现表里的兄弟源
            names = [raw]
    agent = names[0]
    table = getattr(_mod("..agent_ingest.sources"), "SOURCES", None) or ()
    for src in table:
        if str(getattr(src, "agent", "") or "") != agent:
            continue
        sid = str(getattr(src, "id", "") or "")
        if sid and sid not in names:
            names.append(sid)
    return tuple(dict.fromkeys(name for name in names if name))


def _basename(path: str) -> str:
    """末级目录名：三平台都认（/Users/x/proj、C:\\work\\proj、尾部带斜杠都行）。"""
    p = _norm_path(path)
    return p.rsplit("/", 1)[-1].strip() if p and p != "/" else ""


def _label(name: Any) -> str:
    """大事名 → 展示名：名字里带路径的只留末级（base.shown_path.node_label 那一套），取不到就退到 basename。"""
    raw = str(name or "").strip()
    if not raw:
        return ""
    out = _call("..base.shown_path", "node_label", raw)
    if isinstance(out, str) and out.strip():
        return out.strip()[:NAME_MAX]
    return (_basename(raw) or raw)[:NAME_MAX]


def _path_name(path: str) -> str:
    """工作目录 → 项目名：先问隐私层已经有的 project_name（人话化），取不到就退到末级目录名。"""
    out = _call(".privacy", "project_name", path)
    if isinstance(out, str) and out.strip():
        return out.strip()[:NAME_MAX]
    return _basename(path)[:NAME_MAX]


def _project_path(key: Any) -> str:
    """「设备 + 路径」的目录键（work_graph.dir_key 与 history_projects.project 同一个写法）→ 路径。"""
    s = str(key or "")
    m = _DEVICE_KEY.match(s)
    return (m.group(2) if m else s).strip()


def _project_root(key: Any) -> str:
    """目录键的规范形：保留 `node:<device>:` 设备边界，路径部分才做分隔符归一。"""
    s = str(key or "").strip()
    if not s:
        return ""
    m = _DEVICE_KEY.match(s)
    if m:
        path = _norm_path(m.group(2))
        return f"node:{m.group(1)}:{path}" if path else ""
    return _norm_path(s)


def _boundary_key(key: Any) -> bool:
    """这一步键是不是「边界」那一节（边界 / boundary / boundaries，允许带 # 与冒号）。"""
    k = str(key or "").strip().strip("#").strip().strip(":").strip().lower()
    return k in _BOUNDARY_KEY or k.startswith("边界") or k.startswith("boundary")


def _strip_boundary(md: str) -> str:
    """去掉「边界 / Boundaries」整节（到下一个同级或更高标题为止）：优先用画像层那一条，取不到按同一口径就地做。"""
    fn = _api("..mem.memory_portrait", "strip_boundary")
    if fn is not None:
        try:
            out = fn(md)
            if isinstance(out, str):
                return out
        except HOST_ERRORS:  # 画像层那条取不到 / 炸了，就按同一口径就地切
            pass
    out: list[str] = []
    skip, level = False, 0
    for line in md.splitlines():
        m = _HEADING.match(line)
        if m:
            if skip and len(m.group(1)) <= level:
                skip = False
            if _BOUNDARY_HEAD.match(line):
                skip, level = True, len(m.group(1))
                continue
        if not skip:
            out.append(line)
    return "\n".join(out)


def _clip(text: str, limit: int) -> str:
    """按字符截到 limit 以内、尽量停在句末（画像层的 clip 同一口径；取不到就地做）。"""
    t = re.sub(r"\s+\n", "\n", (text or "").strip())
    if len(t) <= limit:
        return t
    fn = _api("..mem.memory_portrait", "clip")
    if fn is not None:
        try:
            out = fn(t, limit)
            if isinstance(out, str):
                return out
        except HOST_ERRORS:  # 画像层那条取不到 / 炸了，就按同一口径就地截
            pass
    cut = t[:limit]
    i = max(cut.rfind(p) for p in "。！？.!?")
    return cut[: i + 1] if i >= limit // 2 else cut


def _all(db: Any, sql: str,
         params: tuple = ()) -> list[dict]:  # default-ok: 无 WHERE 参数时 SQL 占位本就是空元组，是查询常态而非安全默认值
    """一次只读查询（db 缺 / 方法缺 / 表缺 / 列缺一律空列表，不抛）。"""
    fn = getattr(db, "all", None)
    if not callable(fn):
        return []
    try:
        rows = fn(sql, params)
    except HOST_ERRORS:  # 表不存在 / 列不存在 / 库损坏 / 宿主封装自己的错：当没有这一条
        return []
    return [dict(r) for r in (rows or []) if isinstance(r, dict)]


# ---------------------------------------------------------------- 遗忘词匹配


@functools.lru_cache(maxsize=4096)
def _term_re(term: str) -> "re.Pattern[str]":
    """说法 → 正则：字母数字开头 / 结尾的按词边界（"ann" 不中 "annual"），中文仍按子串（与 mem/forget_block.term_hit 同口径）。"""
    pre = r"(?<![a-z0-9])" if re.match(r"[a-z0-9]", term) else ""
    post = r"(?:'s|s|es)?(?![a-z0-9])" if re.search(r"[a-z0-9]$", term) else ""
    return re.compile(pre + re.escape(term) + post)


def _local_term_hit(text: str, terms: tuple[str, ...]) -> bool:
    """forget_block.term_hit 取不到时的同一口径实现（独立 CLI / 评测仓里走这一条）。"""
    low = (text or "").lower()
    return any(t and t in low and _term_re(t).search(low) for t in terms)


_HITTER: list[Callable] = []  # [判定函数]：只在第一次 scrub 时决定用 Familiar 那一份还是本地的


def _hitter() -> Callable:
    if not _HITTER:
        fn = _api("..mem.forget_block", "term_hit")
        _HITTER.append(fn if fn is not None else _local_term_hit)
    return _HITTER[0]



# ---------------------------------------------------------------- 形状


@dataclass(frozen=True)
class FamiliarContext:
    """年终报告用的 Familiar 原生上下文（CONTRACT v4.2 §6.2 的唯一形状；frozen，取到就不再改）。"""

    projects: tuple[dict, ...] = field(default_factory=tuple)  # [{name, source: "work_graph"|"history"|"goal", sessions?, note?}]
    # 只有可追溯的显式登记（pam.db.projects / work_graph made_by='user'）；history_projects / 模型推断 / 目标不是项目身份。
    confirmed_projects: tuple[dict, ...] = field(default_factory=tuple)
    goals: tuple[str, ...] = field(default_factory=tuple)
    portrait: dict = field(default_factory=dict)  # app.portrait.get()，已剔「边界」
    about_you: str = ""
    claims: tuple[str, ...] = field(default_factory=tuple)
    blocked_dirs: tuple[str, ...] = field(default_factory=tuple)
    forgotten: tuple[str, ...] = field(default_factory=tuple)
    forgotten_excludes: tuple[str, ...] = field(default_factory=tuple)
    forgotten_released: tuple[tuple[str, float], ...] = field(default_factory=tuple)
    # 只读字段：allows_path 拿它跟 ingest id 比对；**census 的判定只读下面两个字段**。
    sources_enabled: tuple[str, ...] = field(default_factory=tuple)
    # 护栏①的黑名单（census 唯一依据）：read_enabled=0 的源，已归一成 **parser 的 source.id**
    # （`agent.claude_code → claude`、`agent.cursor → cursor + cursor_db`；`files` 这种非 agent 源原样保留）。
    sources_disabled: tuple[str, ...] = field(default_factory=tuple)
    sources_disabled_devices: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    # ingest 整体关着（`app.ingest.on()` 为假，或已登记源非空却没一条 read_enabled 为真）：
    # census 据此把除 familiar 自己以外的 Session 全部跳过。
    ingest_all_off: bool = False
    # 唯一逻辑 Agent 策略的待确认 / 不可判定来源：年报据此标不完整，但不因某个来源冲突丢掉其它来源统计。
    source_policy_unresolved: tuple[str, ...] = ()  # default-ok: 空=未观察到待确认冲突，不是权限放行
    source_policy_blocked: tuple[str, ...] = ()  # default-ok: 空=未观察到不可判定来源，不是权限放行

    def is_empty(self) -> bool:
        """一条内容都没有（只有护栏清单时也算空：屏蔽目录 / 遗忘词本身不构成「他的这一年」）。"""
        return not (
            self.projects or self.goals or self.portrait or self.about_you.strip()
            or self.claims or self.forgotten or self.sources_enabled
        )

    def project_names(self) -> tuple[str, ...]:
        """已确认项目名（显式登记 / 用户自己命名）；history_projects 的模型推断不在其中。"""
        return self.confirmed_project_names()

    def confirmed_project_names(self) -> tuple[str, ...]:
        """确认项目的名字（保持顺序去重）：只读显式来源，不把模型推断当事实。"""
        if self.confirmed_projects:
            names = (str(p.get("name") or "").strip() for p in self.confirmed_projects if isinstance(p, dict))
            return tuple(dict.fromkeys(name for name in names if name))
        # 支持原调用点手工构造的 FamiliarContext(projects=(...))：history / goal / made_by=model 仍不算确认。
        held: list[str] = []
        for item in self.projects:
            if not isinstance(item, dict):
                continue
            if item.get("confirmed") is False or item.get("source") in ("history", "goal"):
                continue
            made_by = str(item.get("made_by") or "").strip().lower()
            if made_by and made_by != "user":
                continue
            name = str(item.get("name") or "").strip()
            if name and name not in held:
                held.append(name)
        return tuple(held)

    def scrub(self, text: str, at: Any = _CURRENT_TIME) -> str:
        """遗忘词过滤（§6.2 护栏③）：**按句**丢 —— 命中遗忘词的整句不要，其余原样留着（一句都不剩就是空串）。
        敏感记忆在收集期就不进 claims（护栏④）。解禁过的说法仅挡 `at <= released_at` 的历史内容；
        缺省按当前材料时间（现在），显式 `at=None` 对未知历史时间保守照挡。整句匹配在拆句前先覆盖原文，
        组合词跨 `!` 等标点时不会因先切句再拼回而漏掉。"""
        if not isinstance(text, str) or not text:
            return ""
        terms = self.forgotten
        if not terms:
            return text
        hit = _hitter()
        now = time.time() if at is _CURRENT_TIME else (None if at is None else float(at))
        released = dict(self.forgotten_released)
        effective = [t for t in terms if t not in released or now is None or now <= float(released[t])]
        if not effective:
            return text
        pieces = _SENT.findall(text)
        excludes = self.forgotten_excludes
        keep_flags = [True] * len(pieces)
        for i, piece in enumerate(pieces):
            if hit(piece, effective, excludes):
                keep_flags[i] = False
        if all(keep_flags) and not hit(text, effective, excludes):
            return text.strip()
        # 跨句读标点的组合词（如 "Hello! Project"）在原文命中，而逐句都没命中：把组成命中的相邻片段整组丢掉。
        for i in range(len(pieces)):
            if not keep_flags[i]:
                continue
            acc = ""
            for j in range(i, len(pieces)):
                if not keep_flags[j]:
                    break
                acc += pieces[j]
                if hit(acc, effective, excludes):
                    for k in range(i, j + 1):
                        keep_flags[k] = False
                    break
                if len(acc) > max((len(t) for t in effective), default=0) * 4 + 256:
                    break
        return "".join(piece for piece, keep in zip(pieces, keep_flags) if keep).strip()

    def allows_path(self, path: str) -> bool:
        """这个路径能不能读 / 能不能展示（§6.2 护栏②）：屏蔽目录前缀命中 → False；
        归某条数据源而那一条 read_enabled=0 → False；其余 True。空路径当不能读。"""
        return _allows(path, self.blocked_dirs, self.sources_enabled)


# ---------------------------------------------------------------- 取数：每个来源一个函数，各自退空


def _source_rows(ing: Any) -> list[dict] | None:
    """数据源页的行（ingest_sources 全表：`{source, platform, origin, state, permission, read_enabled, …}`）。

    读不出来返回 **None** —— 与「一条源都没开」严格区分：读不出来是「不知道」，下面按「判不了就别喊全关」处理。
    """
    rows_fn = getattr(ing, "sources", None)
    if not callable(rows_fn):
        if _strict():
            raise PrivacyPolicyUnavailable("sources_unreadable")
        return None
    try:
        got = rows_fn()
    except HOST_ERRORS as e:  # 数据源页读不出来：不知道开关状态，不当成「全关」
        if _strict():
            raise PrivacyPolicyUnavailable("sources_unreadable") from e
        log.debug("familiar_context: 读数据源开关失败：%s", e)
        return None
    if got is None:
        if _strict():
            raise PrivacyPolicyUnavailable("sources_unreadable")
        got = ()
    return [r for r in got if isinstance(r, dict)]


def _source_policy(app: Any, rows: list[dict]) -> tuple[Any | None, dict[str, dict[str, Any]]]:
    """唯一逻辑 Agent 读取策略的只读评估。读不出来在宿主严格模式下 fail-closed。"""
    mod = _mod("..agent_ingest.policy")
    if mod is None:
        return None, {}
    db = getattr(app, "db", None)
    try:
        decisions = mod.evaluate_db(db, rows=rows, sources_db=getattr(app, "agent_db", None))
    except HOST_ERRORS as e:
        if not callable(getattr(db, "kv_get", None)):
            # 仅有只读 all() 的旧式夹具：KV 读不到不等于有策略可读，按旧行退回，让后续 forgotten / blocked 等
            # 具体护栏各自报出真实的不可读原因；采集侧的真实 DB 始终走 kv_get 并 fail-closed。
            return mod, mod.evaluate_all(None, None, rows)
        if _strict():
            raise PrivacyPolicyUnavailable("source_policy_unreadable") from e
        log.debug("familiar_context: 读逻辑 Agent 读取策略失败：%s", e)
        sources_mod = _mod("..agent_ingest.sources")
        agents = tuple(getattr(sources_mod, "AGENTS", ()) or ()) if sources_mod is not None else ()
        blocked = {"read": False, "status": "blocked", "reason": "policy_unreadable",
                   "inputs": {"ingest_sources": {}, "agent_settings": None}}
        return mod, {a: {"agent": a, **blocked} for a in agents}
    return mod, decisions


def _logical_agent_for(source: Any) -> str | None:
    """旧/裸 source 行（`cursor` / `agent.cursor_db` 等）归到唯一逻辑 Agent。"""
    raw = str(source or "").strip()
    if not raw:
        return None
    mod = _mod("..agent_ingest.policy")
    fn = getattr(mod, "agent_for_source", None) if mod is not None else None
    if callable(fn):
        try:
            got = fn(raw)
        except HOST_ERRORS:
            got = None
        if got:
            return str(got)
    fn = _api("..agent_ingest", "agent_of")
    if fn is None:
        return None
    try:
        agent = str(fn(raw) or "")
    except HOST_ERRORS:
        return None
    agents = tuple(getattr(_mod("..agent_ingest.sources"), "AGENTS", ()) or ())
    return agent if agent and agent in agents else None


def _ingest_state(app: Any) -> tuple[tuple[str, ...], tuple[str, ...], bool, tuple[str, ...], tuple[str, ...]]:
    """数据源开关的五层结论 `(sources_enabled, sources_disabled, ingest_all_off, policy_unresolved, policy_blocked)`，
    一次只读一遍 ingest 行与唯一逻辑 Agent 策略。

    - `sources_enabled`：read_enabled 为真的 ingest 源 id，**原样不归一**（`allows_path` 拿它跟 `_owner_source`
      给的 ingest id 比；census 不再按它判断，判断走下面两条）；
    - `sources_disabled`：read_enabled=0 的行经 `_parser_ids` 归一成 parser 的 `source.id`；
      `app.ingest.on()` 明说关着时**所有**已登记源都进这一列（「全关」在字段里也自洽）；
    - `ingest_all_off`：`on()` 为假，或已登记的 Agent 源（含显式评估过的逻辑 Agent）非空却没有一条可读。
      非 Agent 源（mac.* / android.* / ios.* / files 等）与「一条源都没登记」都不参与这个判断 → **False**：
      「判不了」不等于「全关」，新装 Mac 只有设备源时绝不能把整年当成 Agent 全关。
    """
    ing = getattr(app, "ingest", None)
    if ing is None:
        if _strict():
            # 真实宿主一定带 ingest；缺失说明半装配 / 读不到，不能当成「一条源都没开」
            raise PrivacyPolicyUnavailable("ingest_unavailable")
        return (), (), False, (), ()
    master: bool | None = None
    gate = getattr(ing, "on", None)
    if callable(gate):
        try:
            master = bool(gate())
        except HOST_ERRORS as e:  # 总开关探不通就当不知道（不据此判全关，下面按行判 read_enabled）
            if _strict():
                raise PrivacyPolicyUnavailable("ingest_switch_unreadable") from e
            master = None
    elif _strict():
        raise PrivacyPolicyUnavailable("ingest_switch_unreadable")
    rows = _source_rows(ing)
    if rows is None:
        if _strict():
            raise PrivacyPolicyUnavailable("sources_unreadable")
        rows = []
    policy_mod, decisions = _source_policy(app, rows)
    enabled: list[str] = []
    disabled: list[str] = []
    unresolved: list[str] = []
    blocked: list[str] = []
    agent_rows_seen = False
    any_agent_read = False
    for row in rows:
        sid = str(row.get("source") or "").strip()
        if not sid:
            continue
        agent = _logical_agent_for(sid)
        if agent is not None:
            agent_rows_seen = True
            dec = decisions.get(agent)
            if not isinstance(dec, dict) or "read" not in dec:
                on = False
                if agent not in blocked:
                    blocked.append(agent)
            else:
                status = str(dec.get("status") or "")
                on = bool(dec.get("read")) and status not in ("conflict", "needs_confirmation", "unresolved", "blocked")
            any_agent_read = any_agent_read or on
            if on and master is not False:
                enabled.append(sid)
            else:
                disabled.extend(_parser_ids(sid))
        else:
            # 非 Agent 源（mac.mail / mac.safari_history / mac.fs / files 等）不参与「Agent 全关」判断，
            # 也不进 sources_disabled：它们没有对应的 parser 黑名单 id，误塞会连坐设备源。
            on = bool(row.get("read_enabled"))
            if on and master is not False:
                enabled.append(sid)
    for agent, dec in decisions.items():
        status = str(dec.get("status") or "")
        read = bool(dec.get("read"))
        if status != "default":
            # 显式评估过的逻辑 Agent（canonical 决定 / 旧行迁移 / 冲突排除）同样纳入全关判断；
            agent_rows_seen = True
            any_agent_read = any_agent_read or read
        elif not agent_rows_seen and read:
            # 一条 Agent 行都没登记时，其余逻辑 Agent 的默认可用决定说明并非「全关」。
            any_agent_read = True
        if not read:
            disabled.extend(_parser_ids(f"agent.{agent}"))
        if status == "conflict":
            unresolved.append(agent)
        elif status == "blocked":
            blocked.append(agent)
    return (tuple(dict.fromkeys(enabled)), tuple(dict.fromkeys(disabled)),
            master is False or (agent_rows_seen and not any_agent_read),
            tuple(dict.fromkeys(unresolved)), tuple(dict.fromkeys(blocked)))


def _blocked_dirs(app: Any) -> tuple[str, ...]:
    """用户在设置里屏蔽的文件夹（§6.2 护栏②）：guard/credpaths.blocked_folders 读 <data_dir>/blocked_folders.json；
    那个模块取不到时按同一口径直接读那份 JSON（只认以 / 开头的绝对路径，与它一致）。"""
    # 文件存在却读不出、JSON 损坏、形状不对（含 [null]）：无论严格还是软入口都 fail-closed，
    # 绝不能退成「没有屏蔽目录」。只有新装缺文件是合法空清单。
    data_dir = getattr(getattr(app, "cfg", None), "data_dir", None)
    if data_dir:
        try:
            text = (Path(data_dir) / "blocked_folders.json").read_text(encoding="utf-8")
        except FileNotFoundError:
            raw: Any = []
        except (OSError, ValueError) as e:
            raise PrivacyPolicyUnavailable("blocked_dirs_unreadable") from e
        else:
            try:
                raw = json.loads(text)
            except ValueError as e:
                raise PrivacyPolicyUnavailable("blocked_dirs_unreadable") from e
            if not isinstance(raw, list) or any(not isinstance(x, str) or not x.strip() for x in raw):
                raise PrivacyPolicyUnavailable("blocked_dirs_unreadable")
    else:
        raw = _call("..guard.credpaths", "blocked_folders", app)
        if raw is None:
            raw = []
        if not isinstance(raw, (list, tuple)) or any(not isinstance(x, str) or not x.strip() for x in raw):
            raise PrivacyPolicyUnavailable("blocked_dirs_unreadable")
    # 相对路径本来就不是可屏蔽的用户目录（与 guard/credpaths 口径一致丢掉）；非字符串项上面已判损坏。
    out = (_norm_path(p) for p in raw if isinstance(p, str) and p.strip() and p.strip().startswith("/"))
    return tuple(dict.fromkeys(p for p in out if p))


def _forgotten_snapshot(app: Any) -> tuple[tuple[str, ...], tuple[str, ...], tuple[tuple[str, float], ...]]:
    """一次严格读取：全部遗忘词（含解禁墓碑）、exclude、released_at 时间窗。"""
    db = getattr(app, "db", None)
    if db is None or (not isinstance(db, sqlite3.Connection) and not callable(getattr(db, "all", None))):
        return (), (), ()
    fn = _api("..mem.forget_block", "snapshot")
    if fn is not None:
        try:
            snap = fn(db)
        except HOST_ERRORS as e:
            if isinstance(e, sqlite3.OperationalError) and ("no such table" in str(e) or "no such column" in str(e)):
                return (), (), ()
            raise PrivacyPolicyUnavailable("forgotten_unreadable") from e
        if not (isinstance(snap, (list, tuple)) and len(snap) == 3 and isinstance(snap[0], (list, tuple))):
            raise PrivacyPolicyUnavailable("forgotten_unreadable")
        terms = [str(t).strip() for t in snap[0] if isinstance(t, str) and t.strip()]
        released_raw = snap[2] if isinstance(snap[2], (list, tuple)) else ()
        released: list[tuple[str, float]] = []
        for item in released_raw:
            if not (isinstance(item, (list, tuple)) and len(item) == 2 and isinstance(item[0], str)):
                raise PrivacyPolicyUnavailable("forgotten_unreadable")
            try:
                released.append((item[0].strip(), float(item[1])))
            except (TypeError, ValueError) as e:
                raise PrivacyPolicyUnavailable("forgotten_unreadable") from e
        all_terms = tuple(dict.fromkeys(terms + [t for t, _when in released if t]))
        excludes = tuple(str(x).strip() for x in (snap[1] if isinstance(snap[1], (list, tuple)) else ())
                         if isinstance(x, str) and x.strip())
        return all_terms, tuple(dict.fromkeys(excludes)), tuple((t, w) for t, w in released)
    # 独立 / 旧库回退：只读表；strict 下缺表或读取失败按不可读处理（老库可能尚无墓碑表）。
    if _strict():
        raise PrivacyPolicyUnavailable("forgotten_unreadable")
    return (), (), ()


def _forgotten(app: Any) -> tuple[str, ...]:
    """遗忘的说法（§6.2 护栏③）：mem/forget_block.rules(app.db) —— 禁用表（他说过别记的）+ 墓碑（删过一次的）；
    那一份取不到时直接读禁用表（墓碑表在老库里可能还没有）。"""
    return _forgotten_snapshot(app)[0]


def _claims(app: Any) -> tuple[str, ...]:
    """记得住的说法（§6.2 护栏④）：memory_claims 里 status='kept' 且 sensitivity!='sensitive' 的正文。
    老库没有 sensitivity 这一列时只按 status 取（列名先 PRAGMA 探一遍，不假定列一定在）。"""
    db = getattr(app, "db", None)
    cols = {str(r.get("name") or "") for r in _all(db, "PRAGMA table_info(memory_claims)")}
    if not cols:
        return ()
    where = ["status='kept'", "text!=''"]
    if "sensitivity" in cols:
        where.append("COALESCE(sensitivity,'normal')!='sensitive'")
    order = " ORDER BY created_at" if "created_at" in cols else ""
    sql = f"SELECT text FROM memory_claims WHERE {' AND '.join(where)}{order}"
    rows = _all(db, sql)
    return tuple(dict.fromkeys(t for t in (_text(r.get("text"), 400) for r in rows) if t))


def _about_you(app: Any) -> str:
    """关于你（§6.2）：app.about_you.get()["text"]（mem/about_you.AboutYou）；没有正文时读 memory/about_you.md。"""
    got = _call_method(app, "about_you", "get")
    text = ""
    if isinstance(got, dict):
        text = str(got.get("text") or "")
    elif isinstance(got, str):
        text = got
    if not text.strip():
        path = _call_method(app, "ws", "path", "memory/about_you.md")
        if isinstance(path, (str, Path)):
            try:
                text = Path(path).read_text(encoding="utf-8")
            except (OSError, ValueError):
                text = ""
    return _clip(text, ABOUT_YOU_MAX)


def _portrait(app: Any) -> dict:
    """画像（§6.2）：app.portrait.get()（mem/memory_portrait.Portrait），「边界 / Boundaries」键整条剔掉，
    正文里那一节也切干净（他只让 Familiar 遵守，不让它上报告）。"""
    got = _call_method(app, "portrait", "get")
    if not isinstance(got, dict):
        return {}
    out = {k: v for k, v in got.items() if not _boundary_key(k)}
    if isinstance(out.get("text"), str):
        out["text"] = _strip_boundary(out["text"]).strip()
    themes = out.get("themes")
    if isinstance(themes, list):
        out["themes"] = [t for t in themes if isinstance(t, dict) and not _boundary_key(t.get("key") or t.get("label"))]
    return out


def _call_method(obj: Any, holder: str, name: str, *args: Any) -> Any:
    """obj.<holder>.<name>(*args) 的软探测版：holder 缺 / 方法缺 / 调用抛错都返回 None。"""
    owner = getattr(obj, holder, None)
    if owner is None:
        return None
    fn = getattr(owner, name, None)
    if not callable(fn):
        return None
    try:
        return fn(*args)
    except HOST_ERRORS as e:  # 宿主那一层炸了不影响别的来源
        log.debug("familiar_context: %s.%s 取数失败：%s", holder, name, e)
        return None


def _goal_rows(app: Any) -> list[dict]:
    """他自己开的目标（不接别的 AI 工具来的那一批）：app.goals.own("active")，退到 list("active")，再退到直读表。"""
    own = _call_method(app, "goals", "own", "active")
    if not isinstance(own, list):
        own = _call_method(app, "goals", "list", "active")
    if not isinstance(own, list):
        own = _all(getattr(app, "db", None), "SELECT * FROM goals WHERE status='active' ORDER BY position, created_at")
    return [g for g in own if isinstance(g, dict)]


def _goal_titles(rows: list[dict]) -> tuple[str, ...]:
    titles = (_text(g.get("title"), 120) for g in rows)
    return tuple(dict.fromkeys(t for t in titles if t))


def _history_rows(app: Any) -> list[dict]:
    """在做的项目现状：mem/history_loop.projects(app)（最近有动静的在前），取不到直接读 history_projects。"""
    got = _call("..mem.history_loop", "projects", app)
    if isinstance(got, list):
        return [r for r in got if isinstance(r, dict)]
    return _all(getattr(app, "db", None), "SELECT * FROM history_projects ORDER BY last_at DESC")


def _history_projects(rows: list[dict], blocked: tuple[str, ...], enabled: tuple[str, ...]) -> list[tuple[int, dict]]:
    """history_projects → 项目候选：被屏蔽目录里的那条不进展示（§6.2 护栏②）。"""
    out: list[tuple[int, dict]] = []
    for r in rows:
        path = _project_path(r.get("project"))
        if path and not _allows(path, blocked, enabled):
            continue
        name = _text(r.get("name"), NAME_MAX) or _path_name(path)
        if not name:
            continue
        note = _text(r.get("goal"), NOTE_MAX) or _text(r.get("progress"), NOTE_MAX)
        out.append((_RANK_HISTORY, {"name": name, "source": "history", "confirmed": False,
                                    **({"note": note} if note else {})}))
    return out


def _registry_projects(app: Any, blocked: tuple[str, ...], enabled: tuple[str, ...]) -> list[tuple[int, dict]]:
    """产品项目注册（pam.db.projects 的 active 行）→ 已确认项目；同名不同 project_id 保持各自一条。"""
    rows = _all(getattr(app, "db", None), "SELECT * FROM projects")
    out: list[tuple[int, dict]] = []
    for row in rows:
        status = str(row.get("status") or "active").strip().lower()
        if status not in ("", "active") or row.get("deleted_at") not in (None, "", 0):
            continue
        pid = str(row.get("project_id") or "").strip()
        name = _text(row.get("name"), NAME_MAX)
        if not pid or not name:
            continue
        root = _norm_path(row.get("root"))
        if root and not _allows(root, blocked, enabled):
            continue
        out.append((_RANK_USER, {
            "name": name, "source": "familiar.projects", "kind": "product_registry",
            "project_id": f"pam.project:{pid}", "root": root, "confirmed": True,
        }))
    return out


def _graph_projects(app: Any, blocked: tuple[str, ...], enabled: tuple[str, ...]) -> list[tuple[int, dict]]:
    """work_graph 的大事（mem/work_graph.snap）：made_by='user' 的排最前；名字本身是被屏蔽目录、或它下面的目录全被屏蔽的一件不进展示。"""
    gate = _api("..mem.work_graph", "on")
    if gate is not None:
        try:
            if not gate():
                return []
        except HOST_ERRORS:  # 总开关探不通就按「开着」读，读不到自然是空
            pass
    sn = _call("..mem.work_graph", "snap", app)
    nodes = getattr(sn, "nodes", None)
    if not isinstance(nodes, dict) or not nodes:
        return []
    down = getattr(sn, "down", None) or {}
    primary: dict[str, str] = {}
    up = getattr(sn, "up", None)
    if isinstance(up, dict):
        for (kind, child), links in up.items():
            if kind != "dir":
                continue
            root = _project_root(child)
            if not root:
                continue
            candidates: list[tuple[tuple[int, int, float, str], str]] = []
            for link in links or ():
                if not isinstance(link, dict):
                    continue
                parent = str(link.get("parent_id") or "").strip()
                if parent not in nodes:
                    continue
                try:
                    main = int(link.get("main") or 0)
                except (TypeError, ValueError):
                    main = 0
                rank = {"user": 0, "fact": 1, "model": 2}.get(str(link.get("basis") or "").strip().lower(), 9)
                try:
                    created = float(link.get("created_at") or 0.0)
                except (TypeError, ValueError):
                    created = 0.0
                candidates.append(((-main, rank, created, parent), parent))
            if candidates:
                candidates.sort(key=lambda item: item[0])
                primary[root] = candidates[0][1]
    else:
        for parent, pairs in down.items():
            for kind, child in pairs or ():
                if kind == "dir" and (root := _project_root(child)):
                    primary[root] = str(parent)
    roots_by_node: dict[str, list[str]] = {}
    for root, parent in primary.items():
        roots_by_node.setdefault(parent, []).append(root)
    # 同一节点可能同时有主归属/次要归属目录：判定是否可见时看该节点绑定的全部目录，
    # 不能因为次要归属没有成为 primary 就当成“无目录节点”放行。
    bound_by_node: dict[str, set[str]] = {}
    for parent, pairs in down.items():
        for kind, child in pairs or ():
            if kind == "dir" and (root := _project_root(child)):
                bound_by_node.setdefault(str(parent), set()).add(root)
    if isinstance(up, dict):
        for (kind, child), links in up.items():
            if kind != "dir":
                continue
            root = _project_root(child)
            if not root:
                continue
            for link in links or ():
                parent = str(link.get("parent_id") or "").strip() if isinstance(link, dict) else ""
                if parent in nodes:
                    bound_by_node.setdefault(parent, set()).add(root)
    out: list[tuple[int, dict]] = []
    for node in sorted(nodes.values(), key=lambda n: -float(n.get("created_at") or 0)):
        if not isinstance(node, dict) or node.get("status") not in (None, "active"):
            continue
        raw = str(node.get("name") or "").strip()
        if raw and _under_blocked(_norm_path(raw), blocked):  # 名字就是那个被屏蔽的目录
            continue
        raw_roots = sorted(set(roots_by_node.get(str(node.get("node_id") or ""), [])))
        all_roots = sorted(set(raw_roots) | bound_by_node.get(str(node.get("node_id") or ""), set()))
        paths = [_project_path(cid) for cid in all_roots]
        paths = [p for p in paths if p]
        if paths and not any(_allows(p, blocked, enabled) for p in paths):  # 它下面能看见的目录全被屏蔽
            continue
        visible_roots = [cid for cid in raw_roots if _allows(_project_path(cid), blocked, enabled)]
        name = _label(raw)
        if not name:
            continue
        note = _text(node.get("what"), NOTE_MAX)
        rank = _RANK_USER if str(node.get("made_by") or "") == "user" else _RANK_GRAPH
        out.append((rank, {"name": name, "source": "work_graph", **({"note": note} if note else {})}))
        out[-1][1].update({"confirmed": made_by_is_user(node), "made_by": str(node.get("made_by") or ""),
                           "project_id": f"work_graph:{node.get('node_id')}",
                           "roots": visible_roots, "kind": "user_registered"})
    return out


def made_by_is_user(node: dict) -> bool:
    """work_graph 节点是不是用户自己登记 / 命名的（模型归类不算）。"""
    return str(node.get("made_by") or "").strip().lower() == "user"


def _goal_projects(rows: list[dict]) -> list[tuple[int, dict]]:
    """他自己开的目标也当项目候选（命名那一步要看见「他本人在追什么」）。"""
    out: list[tuple[int, dict]] = []
    for g in rows:
        name = _text(g.get("title"), NAME_MAX)
        if not name:
            continue
        note = _text(g.get("summary"), NOTE_MAX) or _text(g.get("momentum"), NOTE_MAX)
        out.append((_RANK_GOAL, {"name": name, "source": "goal", "confirmed": False,
                                 **({"note": note} if note else {})}))
    return out


def _projects(app: Any, blocked: tuple[str, ...], enabled: tuple[str, ...]) -> tuple[dict, ...]:
    """projects（§6.2）：三级来源合流 → 按档位排序（made_by='user' 最高）→ 按名字去重（同一件只留一档）。"""
    cands: list[tuple[int, dict]] = []
    cands += _registry_projects(app, blocked, enabled)
    cands += _graph_projects(app, blocked, enabled)
    cands += _history_projects(_history_rows(app), blocked, enabled)
    cands += _goal_projects(_goal_rows(app))
    cands.sort(key=lambda x: x[0])  # 稳定排序：同档位保持来源自己的时间序（最近有动静的在前）
    seen: set[str] = set()
    out: list[dict] = []
    for _rank, item in cands:
        k = _key(item.get("name"))
        if not k or k in seen:
            continue
        seen.add(k)
        out.append(item)
    return tuple(out)


def _confirmed_projects(app: Any, blocked: tuple[str, ...], enabled: tuple[str, ...]) -> tuple[dict, ...]:
    """显式确认的项目身份（不按名字去重，保留同名不同 ID / 跨来源根路径）：产品注册 + 用户 work_graph。"""
    out: list[dict] = []
    seen: set[str] = set()
    for _rank, item in (*_registry_projects(app, blocked, enabled), *_graph_projects(app, blocked, enabled)):
        if item.get("confirmed") is not True:
            continue
        pid = str(item.get("project_id") or "").strip()
        if not pid or pid in seen:
            continue
        seen.add(pid)
        out.append(item)
    return tuple(out)


# ---------------------------------------------------------------- 入口


def device_switches(raw: str | None) -> tuple[tuple[str, str], ...]:
    config = {} if raw is None else json.loads(raw)
    if not isinstance(config, dict):
        raise ValueError("device switches")
    pairs = set()
    for source, devices in config.items():
        if not source.strip() or not isinstance(devices, list) or not all(isinstance(d, str) and d.strip() for d in devices):
            raise ValueError("device switches")
        pairs.update((parser, device) for parser in _parser_ids(source) for device in devices)
    return tuple(sorted(pairs))


def _disabled_devices(app: Any) -> tuple[tuple[str, str], ...]:
    try:
        from ..ingest import DEVICE_OFF_KV
        db = getattr(app, "db", None) or app.ingest.db
        if callable(getattr(db, "kv_get", None)):
            raw = db.kv_get(DEVICE_OFF_KV)
        elif callable(getattr(db, "one", None)):
            row = db.one("SELECT value FROM kv WHERE key=?", (DEVICE_OFF_KV,))
            raw = row["value"] if row else None
        else:
            return ()
        return device_switches(raw)
    except HOST_ERRORS as exc:
        if _strict():
            raise PrivacyPolicyUnavailable("device_switches_unreadable") from exc
        return ()


def scan_scope(app: Any) -> FamiliarContext:
    """计量只需要数据源和屏蔽目录，不读取画像、记忆或项目名称。"""
    sources, disabled, all_off, unresolved, blocked = _ingest_state(app)
    return FamiliarContext(blocked_dirs=_blocked_dirs(app), sources_enabled=sources,
                           sources_disabled=disabled, sources_disabled_devices=_disabled_devices(app), ingest_all_off=all_off,
                           source_policy_unresolved=unresolved, source_policy_blocked=blocked)


def collect(app: Any) -> FamiliarContext:
    """取这一份 FamiliarContext（CONTRACT v4.2 §6.2）。app=None 或任何一步取数抛错 → 空上下文（is_empty() 为 True）。
    只读：全程不写库、不写文件、不改任何开关。"""
    if app is None:
        return FamiliarContext()
    try:
        scope = scan_scope(app)
        goals = _goal_rows(app)
        forgotten_terms, forgotten_excludes, forgotten_released = _forgotten_snapshot(app)
        return FamiliarContext(
            projects=_projects(app, scope.blocked_dirs, scope.sources_enabled),
            confirmed_projects=_confirmed_projects(app, scope.blocked_dirs, scope.sources_enabled),
            goals=_goal_titles(goals),
            portrait=_portrait(app),
            about_you=_about_you(app),
            claims=_claims(app),
            blocked_dirs=scope.blocked_dirs,
            forgotten=forgotten_terms,
            forgotten_excludes=forgotten_excludes,
            forgotten_released=forgotten_released,
            sources_enabled=scope.sources_enabled,
            sources_disabled=scope.sources_disabled,
            sources_disabled_devices=scope.sources_disabled_devices,
            ingest_all_off=scope.ingest_all_off,
            source_policy_unresolved=scope.source_policy_unresolved,
            source_policy_blocked=scope.source_policy_blocked,
        )
    except PrivacyPolicyUnavailable:
        raise
    except HOST_ERRORS as e:  # §6.2：任何一个来源的取数失败都退空上下文，绝不把宿主的问题带进报告
        if _strict():
            raise PrivacyPolicyUnavailable(f"collect_failed:{type(e).__name__}") from e
        log.warning("familiar_context: 取数失败，退空上下文：%s", e)
        return FamiliarContext()


def host_context(app: Any) -> FamiliarContext:
    """宿主模式取上下文的严格入口：读取失败 / 返回 None / 缺关键字段 → 记录原因并抛异常（fail closed）。

    `collect()` 的软降级是给独立 CLI / 评测夹具用的；宿主 RPC 必须走这一条，不能把「不知道策略」
    降级成「没有策略」继续扫描。
    """
    token = _STRICT.set(True)
    try:
        try:
            ctx = collect(app)
        except PrivacyPolicyUnavailable as exc:
            record_failure(exc.reason)
            raise
        except Exception as exc:
            record_failure("collect_failed", error=exc)
            raise PrivacyPolicyUnavailable(f"collect_failed: {type(exc).__name__}") from exc
    finally:
        _STRICT.reset(token)
    try:
        return validate_context(ctx)
    except PrivacyPolicyUnavailable as exc:
        record_failure(exc.reason)
        raise


def host_scope(app: Any) -> FamiliarContext:
    """宿主模式取计量范围（源开关 / 屏蔽目录）的严格入口；失败同样 fail closed。"""
    token = _STRICT.set(True)
    try:
        try:
            ctx = scan_scope(app)
        except PrivacyPolicyUnavailable as exc:
            record_failure(exc.reason)
            raise
        except Exception as exc:
            record_failure("scan_scope_failed", error=exc)
            raise PrivacyPolicyUnavailable(f"scan_scope_failed: {type(exc).__name__}") from exc
    finally:
        _STRICT.reset(token)
    try:
        return validate_context(ctx)
    except PrivacyPolicyUnavailable as exc:
        record_failure(exc.reason)
        raise


def host_scope_context(app: Any) -> FamiliarContext:
    """宿主模式取「隐私范围」完整上下文：只读源开关 / 屏蔽目录 / 遗忘清单，不读项目名 / 画像 / 记忆正文。

    发布事务内复核隐私范围变化只认 scope + forgotten 字段（与 census.privacy_scope_fingerprint 同源）；
    这里不碰大表扫描和画像，避免把整个 collect 塞进数据库写事务里。
    """
    token = _STRICT.set(True)
    try:
        try:
            scope = scan_scope(app)
            forgotten_terms, forgotten_excludes, forgotten_released = _forgotten_snapshot(app)
        except PrivacyPolicyUnavailable as exc:
            record_failure(exc.reason)
            raise
        except Exception as exc:
            record_failure("scope_context_failed", error=exc)
            raise PrivacyPolicyUnavailable(f"scope_context_failed: {type(exc).__name__}") from exc
    finally:
        _STRICT.reset(token)
    ctx = FamiliarContext(
        blocked_dirs=scope.blocked_dirs,
        forgotten=forgotten_terms,
        forgotten_excludes=forgotten_excludes,
        forgotten_released=forgotten_released,
        sources_enabled=scope.sources_enabled,
        sources_disabled=scope.sources_disabled,
        sources_disabled_devices=scope.sources_disabled_devices,
        ingest_all_off=scope.ingest_all_off,
        source_policy_unresolved=scope.source_policy_unresolved,
        source_policy_blocked=scope.source_policy_blocked,
    )
    try:
        return validate_context(ctx)
    except PrivacyPolicyUnavailable as exc:
        record_failure(exc.reason)
        raise


__all__ = ["FamiliarContext", "PrivacyPolicyUnavailable", "collect", "scan_scope",
           "host_context", "host_scope", "host_scope_context",
           "validate_context", "record_failure", "last_failure", "clear_failure"]
