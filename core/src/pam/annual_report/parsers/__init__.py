# 解析层注册表：走 pam 既有发现表（agent_ingest/sources.py 的 SOURCES / roots），一条源一个处理器。
# 规矩：parse_file 永不抛异常（脏文件返回 []），单文件流式读，不整份进内存；事件时间按目标年过滤（跨年文件按行判）。
# v4.2 §1.2：**一个文件可以产出多条 Session**（`parse_file -> list[Session]`）——SQLite 源（OpenCode / Devin /
# Cursor 的聊天库 / Familiar 自己的 pam.db）整库逐 Session 拆开，不再被「1 库 = 1 Session」压扁。
from __future__ import annotations

import json
import logging
import os
import subprocess
import zlib
from collections.abc import Callable, Iterator
from pathlib import Path

from ...agent_ingest import sources as _sources
from ...agent_ingest.sources import Source
from ..types import Session

log = logging.getLogger(__name__)

# 处理器允许漏出来的异常（脏文件的各种现实死法）：解析层**不吞 Exception**——
# 门禁 ratchet_swallow 只减不增，宽捕获会让整条链红的；这里逐个点名，漏掉的异常会冒到测试里被立刻发现。
_DIRT = (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, UnicodeError,
         json.JSONDecodeError, zlib.error, subprocess.SubprocessError, RecursionError)

# source.id → parse(source, path, *, year, tz) -> list[Session]
HANDLERS: dict[str, Callable] = {}

# Familiar 自己不在 agent_ingest 的发现表里：那张表描述「外部 agent 的目录」，而 pam.db 是 Core 自己的库，
# 路径规则归 conf.config（resolve_data_dir + db_path）。这里只给它一个同样的 Source 壳，让扫描层走同一套代码。
OWN_SOURCE = Source("familiar", "familiar", "Familiar", (".pam/pam.db",), (".pam/pam.db",),
                         fmt="sqlite", exts=(".db",))


def _load() -> None:
    """把各家族处理器登记进 HANDLERS；import 失败只影响那一条源，不影响其它源。"""
    if HANDLERS:
        return
    from . import antigravity, claude, codex, dsh, familiar, gemini, jsonl_generic, sqlite, workbuddy

    HANDLERS.update({
        "claude": claude.parse,
        "codex": codex.parse,
        "antigravity": antigravity.parse,
        "dsh": dsh.parse,
        "gemini": gemini.parse_gemini,
        "hermes": gemini.parse_hermes,
        "cline": gemini.parse_cline,
        "opencode": sqlite.parse_opencode,
        "cursor_db": sqlite.parse_cursor_db,
        "devin": sqlite.parse_devin,
        "kimi": jsonl_generic.parse_kimi,
        "grok": jsonl_generic.parse_grok,
        "muse": jsonl_generic.parse_muse,
        "qoder": jsonl_generic.parse_qoder,
        "workbuddy": workbuddy.parse,
        "codebuddy": jsonl_generic.parse_codebuddy,
        "cursor": jsonl_generic.parse_cursor,
        "openclaw": jsonl_generic.parse_openclaw,
        "pi": jsonl_generic.parse_pi,
        "droid": jsonl_generic.parse_droid,
        "copilot": jsonl_generic.parse_copilot,
        "familiar": familiar.parse,
    })


def parse_file(source, path: Path | str | None, *, year: int, tz=None) -> list[Session]:
    """一个会话文件 → `list[Session]`；脏文件 / 不认识的格式返回 `[]`，不抛。

    year / tz 是**事件时间**过滤口径：跨年文件里只留 year 年的行（按 tz 的本地年），
    所以同一个文件在 2025 / 2026 跑两遍会得到不同的 Session。
    """
    _load()
    handler = HANDLERS.get(getattr(source, "id", ""))
    if handler is None:
        return []
    try:
        rows = handler(source, Path(path) if path is not None else None, year=year, tz=tz)
        if path and source.id in {"claude", "workbuddy"} and "subagents" in Path(path).parts:
            rows = [row for row in rows if not row.estimated and row.slices]
            for row in rows:
                row.human = False
                row.turns = 0
                row.user_texts = []
                row.user_times = ()
                row.session_id = Path(path).stem
                row.project = ""
                row.project_identity = None
                row.project_identity_provenance = None
        return rows
    except _DIRT as exc:  # 单文件脏数据不许打断整年扫描；原因记 debug，别静默
        log.debug("annual_report: 解析失败 %s %s：%r", getattr(source, "id", "?"), path, exc)
        from .common import record_parse_error
        record_parse_error()
        return []


def parse_file_with_status(source, path: Path | str | None, *, year: int, tz=None) -> tuple[list[Session], bool]:
    """与 parse_file 相同地隔离单文件失败，并把内部已记录的失败状态交给本地 coverage 扫描。"""
    from .common import capture_parse_errors

    with capture_parse_errors() as state:
        rows = parse_file(source, path, year=year, tz=tz)
    return rows, bool(state["failed"])


OWN_DB_REL = (".pam", "pam.db")  # Familiar 默认数据目录（`PAM_HOME` 没改过时的形状）


def familiar_db_path(home: Path | None = None) -> Path | None:
    """Familiar 自己的 pam.db 在哪：库文件不存在就返回 None（空盘 / 从没跑过 Core 的机器）。

    `home` 给了就以它为准（`census --home /别处` 是「只扫这一份盘」的意思，不能把本机的库偷偷算进来）；
    路径按 `~/.pam/pam.db` 这个默认形状拼；`PAM_HOME` / 自定义数据目录不在这个形状里，由 `familiar.default_db_path()`
    按 conf.config 的数据目录规则解析。
    """
    from . import familiar

    if home is not None:
        candidate = Path(home).joinpath(*OWN_DB_REL)
        if candidate.exists():
            return candidate
        if Path(home) != Path.home():
            return None  # 指定了别的家目录，就只认它的库；它没有就是没有
    path = familiar.default_db_path()
    return path if path is not None and path.exists() else None


def _canonical(path: Path | str) -> str:
    raw = str(path or "")
    if not raw:
        return ""
    try:
        real = os.path.realpath(os.path.expanduser(raw))
    except OSError:
        real = raw
    # 根目录必须保留，不能 rstrip 成空串。
    return real.casefold().rstrip("/") or "/"


def _blocked(path: Path | str, blocked: tuple[str, ...]) -> bool:
    if not blocked:
        return False
    def lexical(raw: Path | str) -> str:
        try:
            return os.path.normpath(os.path.expanduser(str(raw))).casefold().rstrip("/") or "/"
        except (TypeError, ValueError):
            return ""
    orig = lexical(path)
    if not orig:
        return False
    bases = [lexical(item) for item in blocked if lexical(item)]
    # 原文已经命中时不做 realpath/stat：屏蔽目录内部零元数据访问。
    if any(base == "/" or orig == base or orig.startswith(base + "/") for base in bases):
        return True
    low = _canonical(path)
    if not low:
        return False
    for raw in blocked:
        base = _canonical(str(raw))
        if base and (base == "/" or low == base or low.startswith(base + "/")):
            return True
    return False


def _lex_abs(raw: Path | str) -> str:
    try:
        return os.path.normpath(os.path.expanduser(str(raw))).replace("\\", "/").casefold().rstrip("/") or "/"
    except (TypeError, ValueError):
        return ""


def _lex_resolve_symlinks(path: str, stop_roots: tuple[str, ...] = ()) -> str:
    """不调用 realpath/stat 地按词法解析路径中每一段软链（只对允许遍历路径的链接 readlink）。
    目标一旦落在 disabled 根下立即停止解析，从而不查询关闭来源的目录元数据。"""
    p = _lex_abs(path)
    if p in ("", "/"):
        return p
    def closed(candidate: str) -> bool:
        return any(r == "/" or candidate == r or candidate.startswith(r + "/") or r.startswith(candidate + "/")
                   for r in stop_roots if r)

    for _ in range(24):
        if p != "/" and closed(p):
            return p
        parts = [x for x in p.split("/") if x]
        prefix = ""
        changed = False
        for i, part in enumerate(parts):
            prefix = prefix + "/" + part
            # 进入已关闭根的词法位置：直接返回，不再 islink/stat 目标。
            if any(prefix == r or prefix.startswith(r + "/") for r in stop_roots if r and r != "/"):
                return prefix
            try:
                # 直接 readlink（不先 islink/lstat）：关闭来源的根也可词法解析真实位置用于别名判定，不触碰目标子树元数据。
                target = os.readlink(prefix)
                rest = "/".join(parts[i + 1:])
                joined = target if os.path.isabs(target) else os.path.join(os.path.dirname(prefix), target)
                p = _lex_abs(joined + (("/" + rest) if rest else ""))
                changed = True
                break
            except OSError:
                continue
        if not changed:
            return p
    return p



_AUTO_OWN_DB = object()


def iter_files(home: Path, *, since: float, until: float, blocked: tuple[str, ...] = (),
               disabled: frozenset[str] = frozenset(), all_off: bool = False,
               pin_home: bool = False, only_source_ids: frozenset[str] | None,
               own_db: Path | None | object = _AUTO_OWN_DB) -> Iterator[tuple]:
    """(Source, Path)：按发现表找会话文件，跳过整棵不该进的目录；元数据在发现阶段就按来源/屏蔽范围剪枝。

    关闭来源不进入根，已知屏蔽目录/根目录在 `scandir` 前剪掉；只有合法且未屏蔽的文件才交给解析器。
    SQLite 源的根是库文件本身，不按目录遍历；不存在的来源根静默跳过。
    `pin_home=True` 表示显式指定了 home：只按这个家目录找根，忽略各家环境变量覆盖，且不改进程环境。
    `only_source_ids` 供本地 worker 精确筛 physical Source.id，不把同一 agent 下的来源一并打开。
    `own_db` 由调用方给出 Familiar 自己的数据库路径；缺省时只认 `home` 下的默认位置。
    """
    from .common import record_discovery_error

    def discovery_failed(exc: OSError) -> None:
        # 缺失来源是正常情况，权限、设备 I/O 和目录类型错误会让 coverage 失真。
        if not isinstance(exc, FileNotFoundError):
            record_discovery_error()

    # 屏蔽根目录时，没有任何来源可读：连自带库、来源根都不能 stat/scandir。
    if any(_canonical(str(item)) == "/" for item in blocked):
        return
    env = dict(os.environ)
    if pin_home:
        env["PAM_AGENT_HOME"] = str(Path(home))
    disabled_roots: list[str] = []
    for dsrc in _sources.SOURCES:
        disabled_by_source = dsrc.id in disabled or str(getattr(dsrc, "agent", "") or "") in disabled
        if only_source_ids is not None:
            disabled_by_source = dsrc.id not in only_source_ids or dsrc.id in disabled
        if all_off or disabled_by_source:
            for droot in _sources.roots(dsrc, h=Path(home), env=env):
                label = _lex_abs(droot)
                if not label:
                    continue
                # 关闭来源自身也可被合法迁移（软链到另一位置）；同时记录词法 + 词法解析后的实际目标，启用来源指向同一实体时拒绝。
                for candidate in (label, _lex_resolve_symlinks(label, ())):
                    if candidate and candidate not in disabled_roots:
                        disabled_roots.append(candidate)
    disabled_root_tuple = tuple(disabled_roots)
    for src in (() if all_off else _sources.SOURCES):
        if only_source_ids is not None:
            if src.id not in only_source_ids or src.id in disabled:
                continue
        elif src.id in disabled or str(getattr(src, "agent", "") or "") in disabled:
            continue
        for root in _sources.roots(src, h=Path(home), env=env):
            if _blocked(root, blocked):
                continue
            # 来源根（含父目录/根目录本身为软链，或 SQLite 根文件为软链）指向已关闭来源：按词法解析目标后跳过，
            # 不 stat 关闭根；指向其它允许位置的合法重定位继续读取。
            root_lex = _lex_abs(root)
            root_target = _lex_resolve_symlinks(root_lex, disabled_root_tuple)
            if any(r == root_target or root_target.startswith(r + "/") or r.startswith(root_target + "/")
                   for r in disabled_root_tuple if r and root_target != "/"):
                continue
            # SQLite 源（opencode.db / devin / cursor 的 state.vscdb）根就是库文件本身：
            # 库不存在 = 这台机器没装那个工具，跳过；存在就直接交出去，绝不按目录遍历。
            if src.fmt == "sqlite":
                try:
                    if os.path.isfile(str(root)):
                        yield src, root
                except OSError as exc:
                    discovery_failed(exc)
                    continue
                continue
            visited: set[str] = set()

            def walk(directory: Path) -> Iterator[tuple]:
                real_dir = _canonical(directory)
                if real_dir in visited or _blocked(directory, blocked):
                    return
                visited.add(real_dir)
                try:
                    # 稳定按名称排序：目录枚举顺序取决于文件系统 / 创建顺序，不排序会让引语顺序与
                    # 采纳的十条素材在不同机器上漂移；with 保证 scandir 句柄关闭。
                    with os.scandir(str(directory)) as it:
                        entries = sorted(it, key=lambda entry: entry.name)
                except OSError as exc:
                    discovery_failed(exc)
                    return
                for entry in entries:
                    path = Path(entry.path)
                    try:
                        # 不跟随目录/文件软链：既避免绕进已关闭来源（如 Claude 下的 alias→Cursor），也不探其元数据。
                        if entry.is_symlink():
                            continue
                    except OSError as exc:
                        discovery_failed(exc)
                        continue
                    if _blocked(path, blocked):
                        continue
                    include_subagents = src.id in {"claude", "workbuddy"}
                    if any(part in _sources.WALK_SKIP and not (include_subagents and part == "subagents")
                           for part in path.parts):
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if entry.name.lower() in src.exclude_dirs:
                                continue
                            yield from walk(path)
                            continue
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        if not src.accepts(str(path), include_subagents=include_subagents):
                            continue
                        mtime = entry.stat(follow_symlinks=False).st_mtime
                    except OSError as exc:
                        discovery_failed(exc)
                        continue
                    if mtime < since:
                        continue
                    yield src, path

            yield from walk(root)
    own = familiar_db_path(Path(home)) if own_db is _AUTO_OWN_DB else own_db
    if only_source_ids is not None and OWN_SOURCE.id not in only_source_ids:
        own = None
    if own is not None and not _blocked(own, blocked):
        yield OWN_SOURCE, own
