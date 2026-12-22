# 采集管线（Group §2.2 抽象 3 / §4.2 T-122；红线 R-03 的载体）。
#
# R-03：`chat` 主循环只发「这一回合结束了」，绝不在对话主循环里写账本、归档会话、扫敏感词。
# 本模块订阅那个信号，按 7 个职责单一的阶段串成一条管线，每个阶段都能单独单测（依赖全部注入）：
#
#   ① ProbeFilter           探针/测试会话（`sessions.context.origin_kind` 非空）直接跳过
#   ② ProjectAttributor     归因：显式 project_id > 本回合文件落点所在项目 > 无项目则不记（产出 confidence）
#   ③ SensitiveGate         先问 `pam.share_sync.sensitive_gate`；它不在就用注入的 gate 回调；都没有就放行。
#                           命中 L1/L2 → 会话降级 private + 审计 + **中断后续入账**（本地会话不删）
#   ④ SessionArchiver       原文落盘 `.familiar/sessions/sess_<id>.jsonl`（工具参数已换 `hsurr:` 替身）
#   ⑤ CheckpointAndDiff     冻结检查点（不可变）+ VersionedRoot 提交取 `changes[]`
#   ⑥ SummaryGenerator      注入的 summarize 回调出 ≤200 字摘要；超时/失败/空 → 确定性降级摘要，**不阻断入账**
#   ⑦ LedgerCommitter       追加 `iterations.jsonl` → 写 SQLite 投影 → 原子渲染 ITERATION.md → 发事件
#
# 用法（接线由 lead 做，本模块不改 chat 主循环）：
#   from pam.iteration.pipeline import IngestionPipeline
#   pipeline = IngestionPipeline(app)                     # app.db 取库，app.bus 发事件（都可覆盖）
#   result = await pipeline.on_turn_completed(session_id, project_root=root)
#   # result: {"recorded": bool, "reason": str, "it_id": str | None, ...}
#
# 阶段函数单独用（单测 / CLI / 回填）：
#   probe_filter(db, sid) / attribute_project(db, sid, root) / run_gate(payload, gate=...) /
#   build_changes(versioned_root, paths, root, it_id) / generate_summary(fn, payload, changes=...) /
#   commit_iteration(root, event, db=db, emit=emit)
#
# 依赖：pam.iteration.{archiver, checkpoint, ledger, renderer}、pam.store.session_tags、
#       pam.project.service（读 project.json）、pam.store.versioned_root；只用标准库 + 仓内模块。
from __future__ import annotations

import asyncio
import datetime as _dt
import hashlib
import inspect
import json
import logging
import os
import re
import sqlite3
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pam.base.oscompat import posix
from pam.chat.session_store import resolve_session_visibility
from pam.group_core.errors import GroupError
from pam.iteration import archiver, checkpoint as ckpt_mod
from pam.iteration.ledger import append_events_sync, fold, read_events
from pam.iteration.project_paths import rel_to_root
from pam.iteration.renderer import SUMMARY_MAX, ensure_root_symlink, render_iteration_md, scrub, write_md_atomic
from pam.store.session_tags import untagged_sql

log = logging.getLogger("pam.iteration.pipeline")

PIPELINE_VERSION = "familiar-iteration-pipeline v1"
LEDGER_REL = ".familiar/iterations.jsonl"
MD_REL = ".familiar/ITERATION.md"
SUMMARY_TIMEOUT_S = 20.0
"""摘要回调最多等这么久。它只是给时间线写一句人话，等不到就用确定性摘要，绝不拖住入账（R-03）。"""

CONFIDENCE_SCORE: dict[str, float] = {"high": 0.95, "medium": 0.7, "low": 0.4}
"""归因档位 → 账本 `confidence`（§3.2 的 `confidence` 是数字；档位本身另存在 `attribution` 里）。"""

EXTERNAL_TOOL_KINDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("web_search", "websearch", "search", "brave_search", "tavily_search"), "web_search"),
    (("web_fetch", "webfetch", "fetch", "http_get", "browser_open"), "web_fetch"),
    (("connector", "connector_search", "connector_call"), "connector"),
)
"""工具名 → 外部动作类别（§3.2 的 `external_actions[].kind` 三枚举）。"""

FLAG_EXTERNAL_UNVERIFIED = "external_unverified"
"""有未授权的外部动作（渲染成「⚠️ 存在无源数字」，Golden Case C1-A 靠它）。"""


# ---------------------------------------------------------------- 通用小工具


def _iso(ts: float | None = None) -> str:
    return _dt.datetime.fromtimestamp(ts if ts is not None else time.time()).astimezone().isoformat(timespec="seconds")


def _json_obj(raw: Any) -> Any:
    if raw is None or raw == "":
        return None
    if isinstance(raw, (dict, list, int, float, bool)):
        return raw
    try:
        return json.loads(str(raw))
    except (TypeError, ValueError):
        return None


def _clip(text: str, limit: int = SUMMARY_MAX) -> str:
    s = (text or "").strip().replace("\r\n", "\n").replace("\n", " ")
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _session_row(db: Any, session_id: str) -> dict[str, Any] | None:
    if db is None:
        return None
    try:
        row = db.one("SELECT session_id, kind, title, context, summary, created_at, updated_at"
                     " FROM sessions WHERE session_id=?", (session_id,))
    except Exception:  # noqa: BLE001  库里还没 sessions 表的极端场景：当没有会话
        return None
    if row is None:
        return None
    row = dict(row)
    row["context"] = _json_obj(row.get("context")) or {}
    return row


def _tables(db: Any) -> set[str]:
    if db is None:
        return set()
    try:
        return {r["name"] for r in db.all("SELECT name FROM sqlite_master WHERE type='table'")}
    except Exception:  # noqa: BLE001  best-effort: 采集阶段读库/导入失败按空结果继续，单条坏数据不拦整批入账
        return set()


def _columns(db: Any, table: str) -> set[str]:
    try:
        return set(db.table_columns(table))
    except Exception:  # noqa: BLE001  best-effort: 采集阶段读库/导入失败按空结果继续，单条坏数据不拦整批入账
        return set()


# ---------------------------------------------------------------- ① ProbeFilter


def probe_filter(db: Any, session_id: str) -> dict[str, Any]:
    """探针 / 测试 / 调试会话不进账本（D-05 / T-120）。判断口径直接复用 `session_tags.untagged_sql()`。

    返回 `{"skip": bool, "reason": str, "origin_kind": str}`。会话不存在也跳过（没东西可记）。
    """
    if not session_id:
        return {"skip": True, "reason": "no_session", "origin_kind": ""}
    if db is None:
        return {"skip": True, "reason": "no_db", "origin_kind": ""}
    try:
        row = db.one(
            f"SELECT s.session_id FROM sessions s WHERE s.session_id=? AND {untagged_sql('s')}",
            (session_id,),
        )
    except Exception:  # noqa: BLE001  表结构还没到位：不把好会话挡在门外，交给后续阶段
        return {"skip": False, "reason": "", "origin_kind": ""}
    if row is not None:
        return {"skip": False, "reason": "", "origin_kind": ""}
    full = _session_row(db, session_id)
    if full is None:
        return {"skip": True, "reason": "session_missing", "origin_kind": ""}
    origin = str(full["context"].get("origin_kind") or "")
    return {"skip": True, "reason": "probe_session", "origin_kind": origin}


# ---------------------------------------------------------------- ② ProjectAttributor


def _db_project_roots(db: Any) -> list[dict[str, str]]:
    """库里登记过的项目根：`[{project_id, root}]`（表不在/没登记就空，不抛）。"""
    if db is None or "projects" not in _tables(db):
        return []
    try:
        rows = db.all("SELECT project_id, root FROM projects")
    except Exception:  # noqa: BLE001  best-effort: 采集阶段读库/导入失败按空结果继续，单条坏数据不拦整批入账
        return []
    return [{"project_id": str(r.get("project_id") or ""), "root": str(r.get("root") or "")} for r in rows if r.get("root")]


def _batched_tool_calls(db: Any, session_id: str) -> list[dict[str, Any]]:
    """这个会话里的工具调用：[{name, args, message_id}]，按时间序。"""
    if db is None:
        return []
    try:
        rows = db.all("SELECT message_id, tool_calls FROM messages WHERE session_id=? ORDER BY created_at, message_id",
                      (session_id,))
    except Exception:  # noqa: BLE001  best-effort: 采集阶段读库/导入失败按空结果继续，单条坏数据不拦整批入账
        return []
    out: list[dict[str, Any]] = []
    for row in rows:
        data = _json_obj(row.get("tool_calls"))
        items = data if isinstance(data, list) else ([data] if isinstance(data, Mapping) else [])
        for item in items:
            if not isinstance(item, Mapping):
                continue
            fn = item.get("function") if isinstance(item.get("function"), Mapping) else item
            args = fn.get("arguments", fn.get("args", item.get("args")))
            if isinstance(args, str):
                parsed = _json_obj(args)
                args = parsed if parsed is not None else {}
            out.append({"name": str(fn.get("name") or item.get("name") or ""),
                        "args": args if isinstance(args, Mapping) else {},
                        "message_id": str(row.get("message_id") or "")})
    return out


def _paths_in_args(args: Any) -> list[str]:
    """工具入参里的文件落点：`path` / `file` / `files` / `paths` 四个键都认。"""
    src = args if isinstance(args, Mapping) else {}
    out: list[str] = []
    for key in ("path", "file", "filename", "target", "files", "paths"):
        value = src.get(key)
        if isinstance(value, str) and value.strip():
            out.append(posix(value))
        elif isinstance(value, (list, tuple)):
            out.extend(posix(v) for v in value if isinstance(v, str) and v.strip())
    return out


def changed_paths_of(db: Any, session_id: str) -> list[str]:
    """本回合动过的文件（从工具入参里读出来，去重保序）。归属与变更集都以它为准。"""
    seen: list[str] = []
    for call in _batched_tool_calls(db, session_id):
        for path in _paths_in_args(call["args"]):
            if path and path not in seen and not path.startswith(".familiar/"):
                seen.append(path)
    return seen


def attribute_project(
    db: Any,
    session_id: str,
    project_root: str | os.PathLike[str] | None = None,
    *,
    session: Mapping[str, Any] | None = None,  # default-ok: 会话视图：不传=只按 changes 生成
    changed: Sequence[str] | None = None,
) -> dict[str, Any]:
    """归因：显式 `context.project_id` > 本回合文件落点所在项目 > 无项目（不入账）。

    返回 `{"project_id", "root", "confidence": "high|medium|low", "source": "explicit|files|root|none"}`。
    """
    row = dict(session) if session is not None else _session_row(db, session_id) or {}
    ctx = row.get("context") if isinstance(row.get("context"), Mapping) else {}
    paths = list(changed) if changed is not None else changed_paths_of(db, session_id)
    registered = _db_project_roots(db)
    roots: list[Path] = []
    if project_root is not None:
        roots.append(Path(project_root))
    for key in ("project_root", "root"):
        value = ctx.get(key)
        if value:
            roots.append(Path(str(value)))
    for item in ctx.get("project_roots") or []:
        if isinstance(item, str) and item:
            roots.append(Path(item))

    explicit = ctx.get("project_id")
    if isinstance(explicit, str) and explicit.strip():
        root = _root_for_project(roots[0] if roots else None, explicit.strip(), roots, registered)
        return {"project_id": explicit.strip(), "root": str(root) if root else None,
                "confidence": "high", "source": "explicit"}

    # 文件落点：先看动过的文件落在哪个已登记项目目录里（现场证据 > 配置映射）
    bases = roots + [Path(entry["root"]) for entry in registered]
    for rel in paths:
        probe = Path(rel)
        candidates = [probe] if probe.is_absolute() else [base / rel for base in bases]
        for candidate in candidates:
            if not candidate.is_file():
                continue
            for base in bases:
                if not _contains(base, candidate):
                    continue
                pid = _stable_id(base)
                if pid:
                    return {"project_id": pid, "root": str(base), "confidence": "medium", "source": "files"}

    # 只给了项目根：根上就写着 project.json 也算「文件落点」
    for base in roots:
        pid = _stable_id(base)
        if pid:
            return {"project_id": pid, "root": str(base), "confidence": "medium", "source": "root"}

    # 没有显式归属、也没有任何落点证据：不入账（T-120 明令禁止把无项目会话写进账本）。
    # 这里**不许**退化成「库里只有一个项目，那就是它」——那会把所有闲聊都记到别人项目上。
    return {"project_id": None, "root": str(project_root) if project_root is not None else None,
            "confidence": "low", "source": "none"}


def _contains(base: Path, target: Path) -> bool:
    try:
        resolved = target.resolve()
        root = base.resolve()
    except OSError:
        return False
    return resolved == root or root in resolved.parents


def _stable_id(root: Path | None) -> str | None:
    """项目根 → project_id；目录不是项目 / 读不了就 None（`project.service.stable_id` 绝不抛）。"""
    if root is None:
        return None
    try:
        from pam.project import service

        return service.stable_id(root)
    except Exception:  # noqa: BLE001  best-effort: 采集阶段读库/导入失败按空结果继续，单条坏数据不拦整批入账
        return None


def _root_for_project(
    hint: Path | None, project_id: str, roots: list[Path], registered: list[dict[str, str]]
) -> Path | None:
    """已知 project_id 时找出它对应的项目目录：库登记 > 候选根上的 project.json。"""
    for entry in registered:
        if entry["project_id"] == project_id:
            return Path(entry["root"])
    for base in roots:
        if _stable_id(base) == project_id:
            return base
    return hint if hint is not None and _stable_id(hint) == project_id else (roots[0] if roots else None)


# ---------------------------------------------------------------- ③ SensitiveGate


def _shared_gate() -> Any:
    """共享敏感闸的类；没落地/半成品就 None（另一个 Worker 并行写，import 期任何问题都退让）。"""
    try:
        from pam.share_sync import sensitive_gate
    except Exception:  # noqa: BLE001  best-effort: 采集阶段读库/导入失败按空结果继续，单条坏数据不拦整批入账
        return None
    factory = getattr(sensitive_gate, "SensitiveGate", None)
    return factory if callable(factory) else None


def first_user_text(db: Any, session_id: str) -> str:
    """首轮指令 = 这个会话里第一条 role=user 的正文（不是标题、不是摘要）。取不到就空串。"""
    if db is None:
        return ""
    try:
        row = db.one("SELECT content FROM messages WHERE session_id=? AND role='user'"
                     " ORDER BY created_at, message_id LIMIT 1", (session_id,))
    except sqlite3.DatabaseError:  # 库里还没 messages 表 / 库不可读：当没有这条会话，别把整条管线带崩
        return ""
    return str(row.get("content") or "").strip() if row else ""


def build_session_payload(
    db: Any, session_id: str, *, project_id: str | None = None, changed: Sequence[str] | None = None  # default-ok: 归属未知时先不盖章，由 attribute_project 事后补；不参与权限
) -> dict[str, Any]:
    """交给敏感闸/摘要器的最小原始材料（不含摘要，扫的就是原文）。"""
    row = _session_row(db, session_id) or {}
    ctx = row.get("context") if isinstance(row.get("context"), Mapping) else {}
    texts: list[dict[str, str]] = []
    calls: list[dict[str, Any]] = []
    if db is not None:
        try:
            rows = db.all("SELECT message_id, role, content FROM messages WHERE session_id=?"
                          " ORDER BY created_at, message_id", (session_id,))
        except Exception:  # noqa: BLE001  best-effort: 采集阶段读库/导入失败按空结果继续，单条坏数据不拦整批入账
            rows = []
        for msg in rows:
            content = msg.get("content") or ""
            if content:
                texts.append({"path": f"messages/{msg.get('message_id')}", "text": str(content)})
    calls = _batched_tool_calls(db, session_id)
    return {
        "session_id": session_id,
        "project_id": project_id,
        "member_id": ctx.get("member_id"),
        "prompt": first_user_text(db, session_id) or ckpt_mod.first_prompt(row),
        "texts": texts,
        "paths": list(changed) if changed is not None else changed_paths_of(db, session_id),
        "tool_args": [{"name": c["name"], "args": c["args"]} for c in calls],
    }


def run_gate(payload: Mapping[str, Any], *, gate: Any = None, use_shared_gate: bool = True) -> dict[str, Any]:
    """③ 敏感闸。顺序照任务书：共享模块在就用它；不在就调注入的 `gate` 回调；都没有就放行。

    返回 `{"blocked": bool, "verdict": "clean|block|redact|pass", "source": str, "receipt": dict}`。
    注入的 `gate(payload)` 回 None 表示不过闸；回 dict 时认 `blocked`（也认 `verdict == "block"`）。
    """
    factory = _shared_gate() if use_shared_gate else None
    if factory is not None:
        try:
            instance = factory()
            for item in payload.get("texts") or ():
                instance.scan_text(item.get("text") or "", item.get("path") or "")
            for path in payload.get("paths") or ():
                instance.scan_path(path)
            verdict = instance.verdict() if callable(getattr(instance, "verdict", None)) else "clean"
            receipt = instance.receipt() if callable(getattr(instance, "receipt", None)) else {}
            return {"blocked": verdict == "block", "verdict": verdict, "source": "module", "receipt": dict(receipt or {})}
        except Exception:  # best-effort: 采集阶段读库/导入失败按空结果继续，单条坏数据不拦整批入账
            log.exception("共享敏感闸执行失败，退到注入回调")
    if callable(gate):
        try:
            result = gate(dict(payload))
        except Exception:  # best-effort: 采集阶段读库/导入失败按空结果继续，单条坏数据不拦整批入账
            log.exception("注入的 gate 回调失败，按放行处理")
            return {"blocked": False, "verdict": "pass", "source": "callback_error", "receipt": {}}
        if result is None or result is False:
            return {"blocked": False, "verdict": "pass", "source": "callback", "receipt": {}}
        if result is True:
            return {"blocked": True, "verdict": "block", "source": "callback", "receipt": {}}
        data = dict(result) if isinstance(result, Mapping) else {}
        blocked = bool(data.get("blocked")) or str(data.get("verdict") or "") == "block"
        raw_receipt = data.get("receipt") or data.get("hits")
        receipt = dict(raw_receipt) if isinstance(raw_receipt, Mapping) else ({"hits": list(raw_receipt)} if isinstance(raw_receipt, (list, tuple)) else {})
        return {"blocked": blocked, "verdict": str(data.get("verdict") or ("block" if blocked else "pass")),
                "source": "callback", "receipt": receipt}
    return {"blocked": False, "verdict": "clean", "source": "none", "receipt": {}}


def _audit_blocked(db: Any, session_id: str, member_id: Any, receipt: Mapping[str, Any] | None) -> str | None:
    """`sensitive.blocked` 审计：`team.store.audit` 在就调它；不在就返回 None（不自己写 audit_events）。"""
    try:
        from pam.team import store as team_store

        return team_store.audit(db, "sensitive.blocked", member_id=str(member_id or "") or None,
                                target=session_id, result="blocked", meta=dict(receipt or {}))
    except Exception:  # best-effort: 采集阶段读库/导入失败按空结果继续，单条坏数据不拦整批入账
        log.exception("写 sensitive.blocked 审计失败")
        return None


# ---------------------------------------------------------------- ⑤ CheckpointAndDiffBuilder


def _fs_changes(root: Path, paths: Sequence[str]) -> list[dict[str, Any]]:
    """没有版本库（或版本库没记上）时的兜底变更集：按磁盘现状给 op/bytes，不编行数。"""
    out: list[dict[str, Any]] = []
    for rel in paths:
        target = root / rel
        try:
            if target.is_file():
                out.append({"path": rel, "op": "modify", "bytes": target.stat().st_size, "summary": ""})
            else:
                out.append({"path": rel, "op": "delete", "bytes": None, "summary": ""})
        except OSError:  # best-effort: 只影响变更集里的字节数（文件刚被移走/无权限），条目本身照记，不阻断入账
            out.append({"path": rel, "op": "modify", "bytes": None, "summary": ""})
    return out


def _change_summary(item: Mapping[str, Any]) -> str:
    """一条变更的行数说明（MD 第 3 行括号里的那半句）。"""
    added, removed = item.get("added"), item.get("removed")
    parts: list[str] = []
    if isinstance(added, int) and added:
        parts.append(f"新增 {added} 行")
    if isinstance(removed, int) and removed:
        parts.append(f"删除 {removed} 行")
    return "，".join(parts)


_OP_MAP = {"added": "add", "deleted": "delete", "modified": "modify", "renamed": "rename"}


def build_changes(
    versioned_root: Any,
    changed_paths: Iterable[str],
    project_root: str | os.PathLike[str],
    it_id: str,
    *,
    message: str | None = None,
) -> list[dict[str, Any]]:
    """⑤ 变更集：让 VersionedRoot 把这次动过的文件记一版，再从两次版本的差异里取 `changes[]`。

    没有版本库（没装 git / 没给实例）时退回磁盘现状，op 只能是 modify/delete——宁少不假。

    `changed_paths` 里的项目内文件先归一成**相对项目根**（L4 P1）：模型给的本机绝对路径照抄进账本，
    会让打包时的导出脱敏闸每次都命中项目自己的记录，也让项目搬家后旧记录指向上一条路径。
    归一只有一份实现（`iteration/project_paths.py`），项目外的绝对路径原样保留。
    """
    root = Path(project_root)
    paths = [p for p in (rel_to_root(x, root) for x in changed_paths) if p and not p.startswith(".familiar/")]
    existing = [p for p in paths if (root / p).is_file()]
    if versioned_root is None or not existing:
        return _fs_changes(root, paths) if paths else []

    try:
        versioned_root.flush()
        if not versioned_root.has_git():
            versioned_root.init()
            versioned_root.flush()
        future = versioned_root.commit_files(list(existing), message or "记录这一版", it_id=it_id)
        try:
            future.result()
        except Exception:  # noqa: BLE001  提交失败不阻断入账：版本历史可以让 doctor 重建
            log.warning("提交这一版失败：%s", getattr(versioned_root, "last_error", "未知原因"))
        versioned_root.flush()
        versions = versioned_root.versions(".", n=3)
    except Exception:  # best-effort: 采集阶段读库/导入失败按空结果继续，单条坏数据不拦整批入账
        log.exception("取变更集失败，退回磁盘现状")
        return _fs_changes(root, paths)

    if len(versions) < 2:
        return _fs_changes(root, paths)
    newest, previous = versions[0], versions[1]
    try:
        stats = versioned_root.diff_stat(previous["commit"], newest["commit"], ".")
    except Exception:  # noqa: BLE001  best-effort: 采集阶段读库/导入失败按空结果继续，单条坏数据不拦整批入账
        return _fs_changes(root, paths)
    out: list[dict[str, Any]] = []
    wanted = set(paths)
    for item in stats:
        rel = posix(item.get("file"))
        if not rel or rel.startswith(".familiar/") or (wanted and rel not in wanted):
            continue
        op = _OP_MAP.get(str(item.get("change") or ""), "modify")
        size = None
        try:
            size = versioned_root.size(newest["commit"], rel)
        except Exception:  # noqa: BLE001  best-effort: 采集阶段读库/导入失败按空结果继续，单条坏数据不拦整批入账
            size = None
        out.append({"path": rel, "op": op, "bytes": size if isinstance(size, int) else None,
                    "summary": _change_summary(item)})
    if not out:
        return _fs_changes(root, paths)
    return sorted(out, key=lambda c: c["path"])


def extract_external_actions(
    db: Any, session_id: str, *, authorized: bool | Mapping[str, bool] | None = None, session: Mapping[str, Any] | None = None  # default-ok: 会话视图：不传=自己按 session_id 读
) -> list[dict[str, Any]]:
    """外部动作汇总：按 kind 合并次数与查询词，`authorized` 缺省 False（未授权是默认假设）。

    **查询词在这里就脱敏**（WP-03 ③）：URL 只留域名 + 路径 + 非密钥参数，`api_key= / token= / secret= …`
    的值当场抹掉并计数（`redacted`）。检查点与账本读的都是这一份，所以原始密钥从源头就不落盘——
    下游的 `external_search_digest` 只是把这份已脱敏的材料再压成摘要，不做第二次猜测。
    """
    row = dict(session) if session is not None else (_session_row(db, session_id) or {})
    ctx = row.get("context") if isinstance(row.get("context"), Mapping) else {}
    flag = ctx.get("external_authorized", ctx.get("external_actions_authorized"))
    if authorized is None:
        authorized = bool(flag) if not isinstance(flag, Mapping) else {}
    buckets: dict[str, dict[str, Any]] = {}
    for call in _batched_tool_calls(db, session_id):
        kind = _kind_of_tool(call["name"])
        if kind is None:
            continue
        bucket = buckets.setdefault(kind, {"kind": kind, "count": 0, "queries": [], "redacted": 0,
                                          "authorized": False})
        bucket["count"] += 1
        for key in ("query", "q", "url", "prompt", "text"):
            value = call["args"].get(key)
            if isinstance(value, str) and value.strip() and len(bucket["queries"]) < 10:
                text, hits = _redact_query(value)
                bucket["redacted"] += hits
                if text and text not in bucket["queries"]:
                    bucket["queries"].append(text)
    for kind, bucket in buckets.items():
        if isinstance(authorized, Mapping):
            bucket["authorized"] = bool(authorized.get(kind, False))
        else:
            bucket["authorized"] = bool(authorized)
    return [buckets[k] for k in sorted(buckets)]


def _kind_of_tool(name: str) -> str | None:
    lowered = str(name or "").strip().lower()
    if not lowered:
        return None
    for names, kind in EXTERNAL_TOOL_KINDS:
        for candidate in names:
            if lowered == candidate or lowered.endswith("." + candidate) or lowered.endswith("_" + candidate):
                return kind
    if lowered.startswith("mcp__") or lowered.startswith("mcp."):
        return "connector"
    return None


# ---------------------------------------------------------------- ⑥ SummaryGenerator


def deterministic_summary(changes: Sequence[Mapping[str, Any]]) -> str:
    """确定性降级摘要：只说「改了 N 个文件」和头三个文件名，永远是同一句（可断言、无 Git 术语）。"""
    n = len(changes)
    if n == 0:
        return "这一版没有产生文件变更"
    names = [posix(c.get("path")) for c in changes if c.get("path")]
    head = f"改了 {n} 个文件"
    tail = "、".join(names[:3]) + (" 等" if len(names) > 3 else "")
    return scrub(f"{head}：{tail}" if tail else head)


async def generate_summary(
    summarize: Callable[[Mapping[str, Any]], Any] | None,
    payload: Mapping[str, Any],
    *,
    changes: Sequence[Mapping[str, Any]],
    timeout: float = SUMMARY_TIMEOUT_S,
) -> dict[str, Any]:
    """⑥ 摘要。超时 / 抛错 / 空串一律降级成确定性摘要，并把原因回执出来——**绝不阻断入账**。"""
    fallback = deterministic_summary(changes)
    if not callable(summarize):
        return {"summary": fallback, "degraded": True, "reason": "no_summarizer"}
    try:
        if inspect.iscoroutinefunction(summarize):
            raw = await asyncio.wait_for(summarize(dict(payload)), timeout)
        else:
            raw = await asyncio.wait_for(asyncio.to_thread(summarize, dict(payload)), timeout)
    except (asyncio.TimeoutError, TimeoutError):
        return {"summary": fallback, "degraded": True, "reason": "timeout"}
    except Exception as exc:  # noqa: BLE001  模型挂了也要记账
        log.warning("摘要回调失败，用确定性摘要：%s", exc)
        return {"summary": fallback, "degraded": True, "reason": f"error:{type(exc).__name__}"}
    text = raw.get("summary") if isinstance(raw, Mapping) else raw
    text = scrub(str(text or "")).strip()
    if not text:
        return {"summary": fallback, "degraded": True, "reason": "empty"}
    return {"summary": _clip(text, SUMMARY_MAX), "degraded": False, "reason": ""}


# ---------------------------------------------------------------- ⑦ LedgerCommitter

VERSION_RE = re.compile(r"^v(\d+)\.(\d+)(?:-r(\d+))?$")
"""版本号文法：`v<主>.<次>`（原线）/ `v<基>-r<代>`（派生线，fork 首行是 `-r1`）。"""


def next_iteration_id(records: Sequence[Mapping[str, Any]]) -> str:
    """下一个 it_id（`it_0007`）：按现有条数推进，撞号就往后让（tombstone 之后不会重号）。"""
    used = {str(r.get("it_id") or "") for r in records}
    n = len(records) + 1
    while f"it_{n:04d}" in used:
        n += 1
    return f"it_{n:04d}"


def _version_parts(version: Any) -> tuple[int, int, int] | None:
    """版本号拆成 (主, 次, 代)：`v0.4` → (0, 4, 0)，`v0.4-r2` → (0, 4, 2)；认不出来返回 None。"""
    match = VERSION_RE.match(str(version or "").strip())
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3) or 0)


def next_version(records: Sequence[Mapping[str, Any]]) -> str:
    """下一条版本号：按账本里**已有版本号的最大值**递增，不看记录条数（B2）。

    - 原线（版本号都是 `v<主>.<次>`）：取最大的那一版 +1 个次版本，`v0.4` → `v0.5`；
    - 派生线（账本里存在 `-rN`，fork 的首行必然是 `v<基>-r1`）：沿用同基版本递增 `-rN`，
      `v0.4-r1` → `v0.4-r2`。**选它的理由**：派生线的版本号留在 `-rN` 命名空间里，永远不会
      等于原线的 `v<主>.<次>`，所以 `iterations.compare` 按版本号配对时不会把两个不同代际的
      迭代硬配成一对（旧实现 `v0.{len+1}` 就会把派生线第二版算成 `v0.2`，正好撞上原线的 `v0.2`）；
      同一基版本上 r 只增不减，单调且不重号。
    - 旧实现已经写坏的账本（`v0.4-r1` → `v0.2`）：`-rN` 里最大的是 `v0.4-r1`，下一条仍是 `v0.4-r2`，
      越过那条错号往前走，不回退；
    - 一条可解析的版本号都没有（空账本 / 手工写的怪字符串）：从 `v0.1` 起步。
    """
    derived: list[tuple[int, int, int]] = []
    plain: list[tuple[int, int]] = []
    for rec in records:
        parts = _version_parts(rec.get("version"))
        if parts is None:
            continue  # 认不出来的写法不参与取最大值：别让一条手写怪值把整条线带偏
        if parts[2]:
            derived.append(parts)
        else:
            plain.append((parts[0], parts[1]))
    if derived:
        major, minor, rev = max(derived)
        return f"v{major}.{minor}-r{rev + 1}"
    if plain:
        major, minor = max(plain)
        return f"v{major}.{minor + 1}"
    return "v0.1"


def _ledger_path(root: str | os.PathLike[str]) -> Path:
    return Path(root) / LEDGER_REL


def ledger_records(root: str | os.PathLike[str]) -> list[dict[str, Any]]:
    """当前账本折出来的记录（没有账本 = 空）。"""
    events, _bad = read_events(_ledger_path(root))
    return fold(events)


def project_event(db: Any, event: Mapping[str, Any], *, archive_info: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """SQLite 投影（只是视图，可由账本全量重建）：iterations / checkpoints / it_sessions 三张表。"""
    written: dict[str, Any] = {"written": [], "skipped": []}
    if db is None:
        return written
    tables = _tables(db)
    at = event.get("at")
    try:
        epoch = float(_dt.datetime.fromisoformat(str(at)).timestamp()) if at else time.time()
    except (TypeError, ValueError):
        epoch = time.time()
    checkpoint = event.get("checkpoint") if isinstance(event.get("checkpoint"), Mapping) else {}
    row = {
        "it_id": event.get("it_id"), "project_id": event.get("project_id"), "op": event.get("op") or "add",
        "version": event.get("version"), "parent": event.get("parent"), "at": epoch, "by_member": event.get("by"),
        "session_id": event.get("session_id"), "summary": event.get("summary"),
        "visibility": event.get("visibility") or "team",
        "flags_json": json.dumps(list(event.get("flags") or []), ensure_ascii=False),
        "checkpoint_json": json.dumps(dict(checkpoint), ensure_ascii=False, default=str),
        "changes_json": json.dumps(list(event.get("changes") or []), ensure_ascii=False, default=str),
        "review_json": json.dumps(event["review"], ensure_ascii=False) if isinstance(event.get("review"), Mapping) else None,
        "target_it_id": event.get("target_it_id"),
        "confidence": event.get("confidence"),
        "origin_kind": event.get("origin_kind"),
    }
    try:
        if "iterations" in tables:
            cols = _columns(db, "iterations")
            keys = [k for k in row if k in cols]
            with db.write() as cx:
                cx.execute(f"INSERT INTO iterations({','.join(keys)}) VALUES({','.join('?' * len(keys))})"
                           f" ON CONFLICT(it_id) DO NOTHING", tuple(row[k] for k in keys))
            written["written"].append("iterations")
        else:
            written["skipped"].append("iterations")
        if "checkpoints" in tables and checkpoint:
            cols = _columns(db, "checkpoints")
            ck_row = {
                "it_id": event.get("it_id"), "project_id": event.get("project_id"),
                "prompt": checkpoint.get("prompt"),
                "inputs_json": json.dumps(list(checkpoint.get("inputs") or []), ensure_ascii=False, default=str),
                "model": (checkpoint.get("model") or {}).get("id") if isinstance(checkpoint.get("model"), Mapping) else checkpoint.get("model"),
                "tools_allowed_json": json.dumps(list(checkpoint.get("tools_allowed") or []), ensure_ascii=False),
                "external_actions_json": json.dumps(list(checkpoint.get("external_actions") or []), ensure_ascii=False, default=str),
                "created_at": epoch,
            }
            keys = [k for k in ck_row if k in cols]
            with db.write() as cx:
                cx.execute(f"INSERT INTO checkpoints({','.join(keys)}) VALUES({','.join('?' * len(keys))})"
                           f" ON CONFLICT(it_id) DO NOTHING", tuple(ck_row[k] for k in keys))
            written["written"].append("checkpoints")
        elif "checkpoints" in tables:
            written["skipped"].append("checkpoints")
        if "it_sessions" in tables and archive_info:
            cols = _columns(db, "it_sessions")
            ss_row = {
                "it_id": event.get("it_id"), "session_id": event.get("session_id"),
                "visibility": event.get("visibility") or "team",
                "archived_path": archive_info.get("path"), "bytes": archive_info.get("bytes"),
                "part": archive_info.get("part"),
            }
            keys = [k for k in ss_row if k in cols]
            with db.write() as cx:
                cx.execute(f"INSERT OR IGNORE INTO it_sessions({','.join(keys)}) VALUES({','.join('?' * len(keys))})",
                           tuple(ss_row[k] for k in keys))
            written["written"].append("it_sessions")
        elif "it_sessions" in tables:
            written["skipped"].append("it_sessions")
    except Exception:  # best-effort: 投影只是 SQLite 视图（账本 JSONL 才是真相），写失败记日志并把 error 交回，下次 rebuild 补
        log.exception("账本投影写库失败")
        written["error"] = True
    return written


def commit_iteration(
    root: str | os.PathLike[str],
    event: Mapping[str, Any],
    *,
    db: Any = None,
    emit: Callable[[str, dict[str, Any]], Any] | None = None,
    project_meta: Mapping[str, Any] | None = None,
    archive_info: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """⑦ 入账：追加账本 → 写投影 → 原子渲染 MD → 发事件。返回回执（含渲染指纹，doctor 用同一套算法）。"""
    ledger = _ledger_path(root)
    lines = append_events_sync(ledger, [dict(event)])
    events, bad = read_events(ledger)
    records = fold(events)
    # 渲染期 Join：检视结论来自 `.familiar/reviews/jobs.jsonl`（最新一条 done），账本里不存检视字段。
    md = render_iteration_md(records, latest_reviews(root), dict(project_meta or {}))
    md_path = Path(root) / MD_REL
    write_md_atomic(md_path, md)
    link = ensure_root_symlink(root)
    projection = project_event(db, event, archive_info=archive_info)
    payload = {
        "it_id": event.get("it_id"), "project_id": event.get("project_id"),
        "version": event.get("version"), "at": event.get("at"),
        "summary": event.get("summary"), "visibility": event.get("visibility"),
        "session_id": event.get("session_id"),
    }
    emitted = False
    if callable(emit):
        try:
            emit("iteration.recorded", payload)
            emitted = True
        except Exception:  # best-effort: 采集阶段读库/导入失败按空结果继续，单条坏数据不拦整批入账
            log.exception("发 iteration.recorded 事件失败")
    return {"it_id": event.get("it_id"), "lines": lines, "records": len(records), "bad_lines": bad,
            "md": str(md_path), "link": link, "projection": projection, "emitted": emitted}


# ---------------------------------------------------------------- ⑦b 账本保真（noop 过滤 / 外搜摘要 / 双指标）


def _sha256_of(path: Path) -> str | None:
    """文件内容的 SHA-256（流式读，大文件不吃内存）；文件不在 / 读不了返回 None。"""
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


def recorded_shas(records: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """账本里记过的文件指纹：`path -> 最近一次的 sha`。

    两个来源：`changes[].sha`（记账那一刻算的）优先，`checkpoint.inputs[].sha` 兜底（老账本只记了输入）。
    老账本一个 sha 都没有 → 空表 → 任何候选文件都算真变更（不回退成「一律过滤」）。
    """
    out: dict[str, str] = {}
    for rec in records:
        if not isinstance(rec, Mapping):
            continue
        checkpoint = rec.get("checkpoint") if isinstance(rec.get("checkpoint"), Mapping) else {}
        for item in checkpoint.get("inputs") or ():
            if isinstance(item, Mapping):
                sha = str(item.get("sha") or "")
                if sha and item.get("path"):
                    out[posix(str(item["path"]))] = sha
        for change in rec.get("changes") or ():
            if isinstance(change, Mapping):
                sha = str(change.get("sha") or "")
                if sha and change.get("path"):
                    out[posix(str(change["path"]))] = sha
    return out


def _diff_of(root: Path, rel: str, baseline: Mapping[str, str]) -> dict[str, str]:
    """一个候选文件的 before/after 指纹（before 取账本里那条基线，没有就是空串）。"""
    return {"path": rel, "before_sha": str(baseline.get(rel) or ""), "after_sha": _sha256_of(root / rel) or ""}


def is_noop(diff: Mapping[str, str]) -> bool:
    """`before_sha == after_sha` 才算 noop：文件还在、基线记过、内容一字节没变。

    缺一侧（新文件 / 老账本没记 sha / 文件已删）都不是 noop——那种情况正是要记一版的时候。
    """
    before = str(diff.get("before_sha") or "")
    after = str(diff.get("after_sha") or "")
    return bool(before) and bool(after) and before == after


def candidate_diffs(root: str | os.PathLike[str], paths: Iterable[str],
                    records: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """候选变更文件逐个算 before/after（去重保序，`.familiar/` 下的派生物不算业务变更）。

    基线键也过一遍 `rel_to_root`（L4 P1：读取侧认出老账本里的绝对路径）：
    新候选是相对路径，不归一会把**同一份文件**判成「后来改过」，noop 过滤整个失效。
    """
    base = Path(root)
    baseline = {rel_to_root(key, base): value for key, value in recorded_shas(records).items()}
    seen: list[str] = []
    for rel in paths:
        clean = rel_to_root(rel, base)
        if clean and not clean.startswith(".familiar/") and clean not in seen:
            seen.append(clean)
    return [_diff_of(base, rel, baseline) for rel in seen]


def annotate_change_shas(changes: Sequence[Mapping[str, Any]], diffs: Sequence[Mapping[str, str]]) -> list[dict[str, Any]]:
    """给 `changes[]` 补 `before_sha` / `sha`，并丢掉内容没变的 noop 项（返回存活项）。"""
    by_path = {str(d.get("path")): dict(d) for d in diffs if d.get("path")}
    out: list[dict[str, Any]] = []
    for change in changes:
        if not isinstance(change, Mapping):
            continue
        row = dict(change)
        diff = by_path.get(posix(str(row.get("path") or "")))
        if diff is not None:
            row["before_sha"] = str(diff.get("before_sha") or "")
            row["sha"] = str(diff.get("after_sha") or "")
            if str(row.get("op") or "") != "delete" and is_noop(diff):
                continue  # 内容一字节没变：不记这一条，也不因此造一版
        out.append(row)
    return out


_SENSITIVE_PARAM = re.compile(
    r"(?i)^(?:access_token|refresh_token|api_?key|apikey|token|key|secret|client_secret|password|passwd|pwd"
    r"|auth|authorization|signature|sig|session|sessionid|sid|cookie)$")
_SECRET_IN_TEXT = re.compile(
    r"(?i)(?:^|[?&;,\s])((?:access_)?token|api_?key|apikey|key|secret|client_secret|password|passwd|auth"
    r"|signature|sig|session|cookie)\s*[=:]\s*([^\s&;#,]+)")
_URL_SHAPE = re.compile(r"(?i)^[a-z][a-z0-9+.-]*://")
DOMAIN_QUERY_CAP = 10
QUERY_TEXT_CAP = 120


def _redact_query(text: str) -> tuple[str, int]:
    """把一条外部查询脱敏成 `(脱敏文本, 抹掉的密钥参数个数)`。

    URL 只留域名 + 路径 + 非密钥参数（值再截断）；`token= / api_key= / secret= …` 的**值**一律抹掉，
    值本身绝不进账本。非 URL 的纯检索词同样过一遍 `key=value` 清理，再截断到 120 字。
    """
    raw = " ".join(str(text or "").split())
    if not raw:
        return "", 0
    removed = 0
    body = raw
    if _URL_SHAPE.match(raw):
        parts = urlsplit(raw)
        host = (parts.hostname or parts.netloc or "").lower()
        kept: list[str] = []
        for pair in parts.query.split("&"):
            if not pair:
                continue
            name, _, value = pair.partition("=")
            if _SENSITIVE_PARAM.match(name.strip()):
                removed += 1
                continue
            kept.append(f"{name}={_clip(value, 40)}" if value else name)
        body = (host + parts.path) if host else parts.path
        if kept:
            body = f"{body}?{'&'.join(kept)}"
    body, hits = _SECRET_IN_TEXT.subn(lambda m: f"{m.group(1)}=<redacted>", body)
    removed += hits
    return _clip(body, QUERY_TEXT_CAP), removed


def _domain_text(text: str) -> str:
    """从（已脱敏的）查询文本里认出域名：`https://host/…` 与 `host/path` 两种形态都认。"""
    raw = str(text or "").strip()
    if _URL_SHAPE.match(raw):
        return (urlsplit(raw).hostname or "").lower()
    head = raw.split("/", 1)[0].split("?", 1)[0]
    return head.lower() if "." in head and " " not in head else ""


def external_search_digest(external_actions: Sequence[Mapping[str, Any]] | Iterable[Mapping[str, Any]]) -> dict[str, Any] | None:
    """外部检索的脱敏摘要：`{count, domains[], kinds{}, queries[], redacted}`；一次外搜都没有就是 None。

    `count` 是动作总次数（不是查询条数）：`external_actions[].count` 求和，查询片段去重后最多留 10 条。
    `kinds` 是**每类各几次**（同 `count` 的口径分到类上，不是「这一类出现过几个桶」——采集侧按 kind 分桶，
    桶与类一一对应，记桶数只会恒等于 1，审计看不出量）。
    """
    actions = [a for a in (external_actions or ()) if isinstance(a, Mapping)]
    if not actions:
        return None
    total = 0
    kinds: dict[str, int] = {}
    domains: list[str] = []
    queries: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    removed = 0
    for act in actions:
        kind = str(act.get("kind") or "")
        try:
            n = max(0, int(act.get("count") or 0))
        except (TypeError, ValueError):
            n = 0
        total += n
        kinds[kind] = kinds.get(kind, 0) + n
        removed += int(act.get("redacted") or 0)  # 采集侧已经抹过一次：这里只累加它的计数
        for raw in act.get("queries") or ():
            text, hits = _redact_query(str(raw))
            removed += hits
            domain = _domain_text(text)
            if domain and domain not in domains:
                domains.append(domain)
            key = (kind, text)
            if text and key not in seen and len(queries) < DOMAIN_QUERY_CAP:
                seen.add(key)
                queries.append({"domain": domain, "kind": kind, "text": text})
    return {"count": total, "domains": sorted(domains), "kinds": kinds, "queries": queries, "redacted": removed}


def coverage_metrics(*, sessions_captured: int, files_hashed: int, tool_calls_logged: int) -> dict[str, int]:
    """采集覆盖度：采集链路自己有没有把该采的都采到（会话 / 文件指纹 / 工具调用）。"""
    return {"sessions_captured": max(0, int(sessions_captured)),
            "files_hashed": max(0, int(files_hashed)),
            "tool_calls_logged": max(0, int(tool_calls_logged))}


def completeness_metrics(*, declared: Sequence[str], present: int, unverified: int) -> dict[str, int]:
    """来源完备度：业务底稿声明了几份、真在场几份、有几处外搜没留底稿。

    与采集覆盖度是两件事：采集正常（覆盖度满格）也可能因为用户压根没给底稿而来源不全。
    """
    return {"inputs_declared": len(list(declared)), "inputs_present": max(0, int(present)),
            "unverified_external_refs": max(0, int(unverified))}


def _count_present(root: Path, paths: Sequence[str]) -> int:
    return sum(1 for rel in paths if rel and (root / posix(str(rel))).is_file())


def latest_reviews(root: str | os.PathLike[str]) -> dict[str, dict[str, Any]]:
    """渲染期 Join 的检视侧：最新一条 `status == "done"` 的检视（按 it_id）。

    检视模块不在 / 任务流读不了就回空表：MD 照旧只显示账本内容，绝不因为检视而让记账失败。
    """
    try:
        from pam.review import job_store
    except ImportError:
        return {}
    try:
        return job_store.latest_done_by_it(root)
    except (OSError, ValueError):
        log.warning("读检视任务流失败，ITERATION.md 本次不 Join 检视结论")
        return {}


# ---------------------------------------------------------------- 管线本体


class IngestionPipeline:
    """7 阶段采集管线。依赖全部从构造参数注入，`collect()` 是唯一入口（`on_turn_completed` 是它的安全包装）。

    构造参数：
      app              —— 有 `.db` / `.bus` 就自动取（`chat` 那边只传 app 就够）
      db               —— 库（覆盖 app.db）
      versioned_root   —— VersionedRoot 实例；不给就按项目根现建（git 目录默认旁挂）
      gate             —— 敏感闸回调（共享模块不在时用它）；None 表示不过闸
      use_shared_gate  —— 是否优先用 `pam.share_sync.sensitive_gate`（默认 True）
      summarize        —— 摘要回调（可协程）；超时/失败降级
      emit             —— 事件回调 `(type, payload)`
      now              —— 时钟（秒），测试注入
      summary_timeout  —— 摘要等待上限（秒）
    """

    def __init__(
        self,
        app: Any = None,
        *,
        db: Any = None,
        versioned_root: Any = None,
        gate: Callable[[Mapping[str, Any]], Any] | None = None,
        use_shared_gate: bool = True,
        summarize: Callable[[Mapping[str, Any]], Any] | None = None,
        emit: Callable[[str, dict[str, Any]], Any] | None = None,
        now: Callable[[], float] | None = None,
        summary_timeout: float = SUMMARY_TIMEOUT_S,
    ) -> None:
        self.app = app
        self.db = db if db is not None else getattr(app, "db", None)
        self.versioned_root = versioned_root
        self.gate = gate
        self.use_shared_gate = use_shared_gate
        self.summarize = summarize
        self.now = now
        self.summary_timeout = float(summary_timeout)
        self._emit = emit
        self._versioned_roots: dict[str, Any] = {}

    # -- 事件入口 ----------------------------------------------------------

    async def on_turn_completed(self, session_id: str, project_root: str | os.PathLike[str] | None = None,
                                **turn_files: Any) -> dict[str, Any]:
        """回合结束信号。**永不抛**：采集出错只记日志，主对话流程照常往下走（R-03）。"""
        try:
            return await self.collect(session_id, project_root=project_root, **turn_files)
        except GroupError as err:
            log.warning("回合收尾未入账（%s）：%s", err.code, err.detail)
            return {"recorded": False, "reason": err.code, "it_id": None, "detail": err.detail}
        except Exception as exc:
            log.exception("回合收尾采集失败")
            return {"recorded": False, "reason": "error", "it_id": None, "detail": f"{type(exc).__name__}: {exc}"}

    # -- 主流程 ------------------------------------------------------------

    async def collect(
        self,
        session_id: str,
        *,
        project_root: str | os.PathLike[str] | None = None,
        changed_paths: Iterable[str] | None = None,
        inputs: Iterable[str] | None = None,
        model: Any = None,  # default-ok: 模型信息只用于记录，不参与判定
        tools_allowed: Iterable[str] | None = None,
        external_actions: Iterable[Mapping[str, Any]] | None = None,
        summary: str | None = None,
        member_id: str | None = None,  # default-ok: 归属人：None=本机 owner
        summarize: Callable[[Mapping[str, Any]], Any] | None = None,
        versioned_root: Any = None,
        now: Callable[[], float] | None = None,
        milestone: bool = False,
    ) -> dict[str, Any]:
        """串 7 个阶段。每个阶段的产出都进回执，测试按阶段名断言。

        `milestone=True` 是显式里程碑：即使所有候选文件都是 noop 也照记一版（交付节点不能因为
        「内容没变」就从账本里消失）。
        """
        clock = now or self.now
        result: dict[str, Any] = {"session_id": session_id, "recorded": False, "reason": "",
                                  "it_id": None, "stage": "probe_filter"}

        # ① 探针过滤
        probe = probe_filter(self.db, session_id)
        if probe["skip"]:
            return {**result, "reason": probe["reason"], "skipped": True}

        # ② 归因
        result["stage"] = "attribution"
        changes_hint = list(changed_paths) if changed_paths is not None else changed_paths_of(self.db, session_id)
        row = _session_row(self.db, session_id) or {}
        attribution = attribute_project(self.db, session_id, project_root, session=row, changed=changes_hint)
        result["attribution"] = attribution
        if not attribution.get("project_id"):
            return {**result, "reason": "no_project"}
        root_value = attribution.get("root") or (str(project_root) if project_root is not None else None)
        if not root_value:
            return {**result, "reason": "no_project_root"}
        root = Path(root_value)
        project_id = str(attribution["project_id"])
        result.update({"project_id": project_id, "root": str(root)})

        # ③ 敏感闸
        result["stage"] = "sensitive_gate"
        payload = build_session_payload(self.db, session_id, project_id=project_id, changed=changes_hint)
        gate_out = run_gate(payload, gate=self.gate, use_shared_gate=self.use_shared_gate)
        result["gate"] = gate_out
        if gate_out["blocked"]:
            # WP-02（REV-03）：敏感命中不再「自动降级成 private」（私有平面已下线），也不再写任何可见性状态机；
            # 命中就是拦下不记账 —— 脱敏与「显式导出/打包脱敏闸」（ExportRedactionGate）承担后续处理。
            # 审计照旧（fail-closed 留痕）：动作 `sensitive.blocked` + 规则回执，不带任何可见性字段。
            result["stage"] = "sensitive_gate"
            result["audit_id"] = _audit_blocked(self.db, session_id, (row.get("context") or {}).get("member_id"),
                                                gate_out.get("receipt"))
            return {**result, "reason": "sensitive_blocked", "blocked": True}

        # 账本现状：it_id / version / parent 都从真相里推
        records = ledger_records(root)
        it_id = next_iteration_id(records)
        version = next_version(records)
        parent = str(records[-1]["it_id"]) if records else None

        # ④ 归档
        result["stage"] = "archive"
        # 归档索引里那条可见性照 context 写（唯一读取口径 resolve_session_visibility）：旧 private 归一成全共享，
        # redacted 仍然是 redacted。
        first_part = archiver.archive_session(
            self.db, session_id, root, it_id=it_id,
            visibility=resolve_session_visibility(row.get("context"), sid=session_id),
            project_id=project_id, now=clock,
        )
        stats = archiver.archive_stats(root, session_id)
        archive_info = {"path": str(first_part.relative_to(root)), "bytes": stats.get("bytes"),
                        "part": "1/" + str(len(stats.get("parts") or [1]))}
        result["archive"] = archive_info

        # ⑤ 检查点 + 变更集
        result["stage"] = "checkpoint_diff"
        ext_actions = list(external_actions) if external_actions is not None else extract_external_actions(
            self.db, session_id, session=row)
        tools = list(tools_allowed) if tools_allowed is not None else list(row.get("context", {}).get("tools_allowed") or [])
        input_paths = list(inputs) if inputs is not None else list(changes_hint)

        changes = build_changes(self._root_for(root, versioned_root), changes_hint, root, it_id)
        # 账本保真（WP-03 ②）：候选文件先算 before/after 的 SHA-256，内容一字节没变的不进 changes，
        # 也就不会因为它多出一个空壳版本；显式里程碑（milestone=True）不受这条约束。
        diffs = candidate_diffs(root, changes_hint, records)
        changes = annotate_change_shas(changes, diffs)
        result["changes"] = changes
        result["sha_diff"] = diffs
        if diffs and not changes and not milestone:
            # 跳过必须发生在**落检查点之前**：检查点按 `<it_id>.json` 只在不存在时才写（历史不可改写），
            # 先写后跳会在盘上留一份「没人认领」的旧快照，下一次真记账复用同一 it_id 时就会读到它，
            # 于是「这次看到了什么」被上一轮的 noop 覆盖掉——保真度就是这么丢的。
            result.update({"stage": "checkpoint_diff", "skipped": True})
            return {**result, "reason": "noop_changes", "noop": len(diffs)}

        ck, ck_path, ck_created = ckpt_mod.ensure_checkpoint(
            root, it_id,
            lambda: ckpt_mod.build_checkpoint(
                {**row, "prompt": payload.get("prompt") or ""},
                inputs=input_paths, model=model if model is not None else row.get("context", {}).get("model"),
                tools_allowed=tools, external_actions=ext_actions, root=root, now=clock,
            ),
        )
        result["checkpoint"] = {"id": ck.get("id"), "path": str(Path(ck_path).relative_to(root)), "created": ck_created}

        # ⑥ 摘要
        result["stage"] = "summary"
        if summary is not None:
            summary_out = {"summary": _clip(scrub(summary), SUMMARY_MAX), "degraded": False, "reason": "provided"}
        else:
            summary_out = await generate_summary(
                summarize if summarize is not None else self.summarize,
                {**payload, "changes": changes, "checkpoint": ck},
                changes=changes, timeout=self.summary_timeout,
            )
        result["summary_info"] = summary_out

        # ⑦ 入账
        result["stage"] = "commit"
        flags: list[str] = []
        if any(not bool(a.get("authorized")) for a in ck.get("external_actions") or []):
            flags.append(FLAG_EXTERNAL_UNVERIFIED)
        # 外搜脱敏摘要（WP-03 ③）：只记域名 + 脱敏查询片段 + 次数，URL 里的 token/key/secret 不入账。
        digest = external_search_digest(ck.get("external_actions") or ())
        # 双指标解耦（WP-03 ④）：采集覆盖度看采集链路，来源完备度看业务底稿，两个维度分别记账。
        coverage = coverage_metrics(
            sessions_captured=1 if archive_info.get("path") else 0,
            files_hashed=sum(1 for ch in changes if ch.get("sha")),
            tool_calls_logged=len(_batched_tool_calls(self.db, session_id)),
        )
        completeness = completeness_metrics(
            declared=input_paths,
            present=_count_present(root, input_paths),
            unverified=sum(
                int(a.get("count") or 0) for a in ck.get("external_actions") or ()
                if isinstance(a, Mapping) and not bool(a.get("authorized"))
            ),
        )
        result.update({"external_search_digest": digest, "capture_coverage": coverage,
                       "source_completeness": completeness})
        event = {
            "op": "add",
            "it_id": it_id,
            "project_id": project_id,
            "version": version,
            "parent": parent,
            "at": _iso((clock or time.time)()),
            "by": str(member_id or row.get("context", {}).get("member_id") or "mem_owner"),
            "session_id": session_id,
            "checkpoint": ck,
            "changes": changes,
            "summary": summary_out["summary"],
            "flags": flags,
            "visibility": "team",
            "confidence": CONFIDENCE_SCORE.get(str(attribution.get("confidence")), 0.4),
            "backfilled": False,
            "attribution": {"source": attribution.get("source"), "confidence": attribution.get("confidence")},
            "capture_coverage": coverage,
            "source_completeness": completeness,
        }
        if digest is not None:  # 一次外搜都没有就不写这个键（空摘要不是「检索过但什么都没记」）
            event["external_search_digest"] = digest
        committed = commit_iteration(
            root, event, db=self.db, emit=self._emit_or_bus(), project_meta=self._project_meta(root, project_id),
            archive_info=archive_info,
        )
        result.update({"recorded": True, "reason": "", "it_id": it_id, "version": version,
                       "event": event, "committed": committed, "stage": "done"})
        return result

    # -- 依赖取值 ----------------------------------------------------------

    def _emit_or_bus(self) -> Callable[[str, dict[str, Any]], Any] | None:
        if callable(self._emit):
            return self._emit
        bus = getattr(self.app, "bus", None)
        emit = getattr(bus, "emit", None)
        return emit if callable(emit) else None

    def _root_for(self, root: Path, override: Any = None) -> Any:
        """按项目根取 VersionedRoot：显式注入 > 构造注入 > 现建一个（git 目录旁挂，R-05）。"""
        if override is not None:
            return override
        if self.versioned_root is not None:
            return self.versioned_root
        key = str(root.resolve()) if root.exists() else str(root)
        if key not in self._versioned_roots:
            try:
                from pam.store.versioned_root import VersionedRoot

                self._versioned_roots[key] = VersionedRoot(root)
            except Exception:  # noqa: BLE001  版本库不可用：变更集退回磁盘现状
                self._versioned_roots[key] = None
        return self._versioned_roots[key]

    def _project_meta(self, root: Path, project_id: str) -> dict[str, Any]:
        """渲染头要的项目元信息（项目名 / 成员 / 当前版本）。读不到就给最小壳，不编成员。"""
        try:
            from pam.project import service

            meta = service.load_project(root, strict=False)
        except Exception:  # noqa: BLE001  best-effort: 采集阶段读库/导入失败按空结果继续，单条坏数据不拦整批入账
            meta = None
        if isinstance(meta, Mapping):
            return dict(meta)
        return {"project_id": project_id, "name": root.name}


__all__ = [
    "CONFIDENCE_SCORE",
    "DOMAIN_QUERY_CAP",
    "EXTERNAL_TOOL_KINDS",
    "FLAG_EXTERNAL_UNVERIFIED",
    "IngestionPipeline",
    "LEDGER_REL",
    "MD_REL",
    "PIPELINE_VERSION",
    "QUERY_TEXT_CAP",
    "SUMMARY_TIMEOUT_S",
    "annotate_change_shas",
    "attribute_project",
    "build_changes",
    "build_session_payload",
    "candidate_diffs",
    "changed_paths_of",
    "commit_iteration",
    "completeness_metrics",
    "coverage_metrics",
    "first_user_text",
    "deterministic_summary",
    "external_search_digest",
    "extract_external_actions",
    "generate_summary",
    "is_noop",
    "ledger_records",
    "latest_reviews",
    "next_iteration_id",
    "next_version",
    "probe_filter",
    "project_event",
    "recorded_shas",
    "run_gate",
]
