# 历史回填（Group §4.2 T-125）：给「还没有账本」的项目补上一份诚实的初始时间线。
#
# 五种历史情形都要覆盖，且**只有证据才落账**：
#   git_and_session  版本历史与会话记录都在，而且每条会话都配得上一次版本 → confidence 最高的那档
#   git_only         只有版本历史（会话已被清理/换了机器）→ 变更集照抄版本历史，指令与模型记「不可知」
#   session_only     只有会话（版本库没建起来）→ 变更集只能给空 `[]`，置信度最低
#   mixed            两边都有，但有的配得上、有的配不上 → 各自按证据落行，互不顶替
#   empty            两边都没有 → **只返回提示，不造数据**（T-125 明令禁止伪造历史）
#
# 统一约定：回填出来的每一行都带 `backfilled: true` 与数值 `confidence`（§3.2 的 `confidence` 是数字），
# `origin_kind: "backfill"` 让人一眼看出这不是当时记的。`at` 用原来的时间（版本提交时间 / 会话更新时间），
# 不写成「现在」——回填是补历史，不是造新版本。
#
# 用法：
#   from pam.iteration.backfill import backfill
#   out = backfill(project_root, sessions, db=db)      # sessions: [{"session_id": …, "at": …}, …]
#   out["case"]        # "git_and_session" / "git_only" / "session_only" / "mixed" / "empty"
#   out["recorded"]    # 落了几条；0 且 case="empty" 时 out["hint"] 是给用户的提示
#
# 依赖：pam.iteration.{ledger, renderer, checkpoint, pipeline}、pam.store.versioned_root、pam.project.service。
from __future__ import annotations

import datetime as _dt
import os
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from pam.base.oscompat import posix
from pam.iteration import checkpoint as ckpt_mod
from pam.iteration.ledger import append_events_sync, fold, read_events
from pam.iteration.pipeline import LEDGER_REL, MD_REL, project_event
from pam.iteration.renderer import render_iteration_md, write_md_atomic

BACKFILL_ORIGIN = "backfill"
PROJECT_JSON_DEFAULT_OWNER = "mem_owner"
PAIR_WINDOW_S = 6 * 3600
"""会话与版本配对的默认时间窗（秒）：同一场工作里「先说后改」，前后 6 小时内的都算同一次迭代。"""

CONFIDENCE: dict[str, float] = {"git_and_session": 0.6, "git_only": 0.5, "session_only": 0.4, "mixed": 0.5}
"""每种情形的基础置信度（数字，进账本的 `confidence`）。"""

HINT_NO_HISTORY = "这个项目还没有任何历史：既没有版本记录，也没有可回填的会话。正常用几次 Familiar，再来回填就有内容了。"
"""两边都没有时的提示：明确说「没有」，绝不用假数据凑一条。"""


# ---------------------------------------------------------------- 小工具


def _clip(text: str, limit: int = 200) -> str:
    s = (text or "").strip().replace("\r\n", "\n").replace("\n", " ")
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _iso(ts: float) -> str:
    return _dt.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def _session_row(db: Any, session_id: str) -> dict[str, Any] | None:
    """库里的会话行（只读）；没有/表不在就给 None，绝不抛。"""
    if db is None or not session_id:
        return None
    try:
        row = db.one("SELECT session_id, kind, title, context, summary, created_at, updated_at"
                     " FROM sessions WHERE session_id=?", (session_id,))
    except Exception:  # noqa: BLE001  best-effort: 补建历史账本时单条读坏不整批失败，下次重跑还能补
        return None
    if row is None:
        return None
    row = dict(row)
    try:
        row["context"] = __import__("json").loads(row.get("context") or "{}")
    except (TypeError, ValueError):
        row["context"] = {}
    return row


def _first_user_text(db: Any, session_id: str) -> str:
    """会话里第一条 role=user 的正文（回填的「当时的指令」只能是它）。"""
    try:
        row = db.one("SELECT content FROM messages WHERE session_id=? AND role='user'"
                     " ORDER BY created_at, message_id LIMIT 1", (session_id,))
    except Exception:  # noqa: BLE001  best-effort: 补建历史账本时单条读坏不整批失败，下次重跑还能补
        return ""
    return str(row.get("content") or "").strip() if row else ""


def _epoch(value: Any) -> float | None:
    """ISO 串 / epoch 秒 → epoch 秒；解析不了就 None（不拿「现在」冒充历史时间）。"""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        pass
    try:
        return _dt.datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _session_entry(item: Any, db: Any) -> dict[str, Any]:
    """归一一条会话输入：dict / 会话号字符串都收；缺 at 时回库查更新时间。"""
    if isinstance(item, Mapping):
        entry = dict(item)
    else:
        entry = {"session_id": str(item or "")}
    sid = str(entry.get("session_id") or entry.get("id") or "")
    entry["session_id"] = sid
    at = _epoch(entry.get("at") or entry.get("updated_at"))
    if db is not None and sid:
        row = _session_row(db, sid)
        if row is not None:
            if at is None:
                at = _epoch(row.get("updated_at")) or _epoch(row.get("created_at"))
            entry.setdefault("summary", row.get("summary"))
            entry.setdefault("title", row.get("title"))
            entry.setdefault("context", row.get("context"))
            # 首轮指令要真去库里取第一条 user 正文：退到 title 就等于自己编了一句指令
            if not entry.get("prompt") and not entry.get("messages"):
                text = _first_user_text(db, sid)
                if text:
                    entry["messages"] = [{"role": "user", "content": text}]
    entry["at"] = at
    return entry


def _commits(versioned_root: Any) -> list[dict[str, Any]]:
    """版本历史（新的在前），剔掉版本库自己的初始化那一版——它不是一个「迭代」。"""
    if versioned_root is None:
        return []
    try:
        versioned_root.flush()
        rows = versioned_root.versions(".", n=200)
    except Exception:  # noqa: BLE001  版本库坏了就当没有（宁可判「仅会话」，也不编版本）
        return []
    out = [
        {"commit": str(r.get("commit") or ""), "at": float(r.get("at") or 0), "message": str(r.get("message") or ""),
         "files": [posix(f) for f in (r.get("files") or []) if posix(f) and not posix(f).startswith(".familiar/")]}
        for r in rows
    ]
    kept = [c for c in out if c["message"].strip() not in ("init workspace",)]
    return [c for c in kept if c["commit"]]


def _commit_changes(versioned_root: Any, commits: Sequence[Mapping[str, Any]], index: int) -> list[dict[str, Any]]:
    """某次版本相对上一次版本的变更集；没有上一次（最早那版）就把文件全按 add 记。"""
    commit = str(commits[index]["commit"])
    previous = str(commits[index + 1]["commit"]) if index + 1 < len(commits) else None
    out: list[dict[str, Any]] = []
    if previous:
        try:
            stats = versioned_root.diff_stat(previous, commit, ".")
        except Exception:  # noqa: BLE001  best-effort: 补建历史账本时单条读坏不整批失败，下次重跑还能补
            stats = []
        for item in stats:
            rel = posix(item.get("file"))
            if not rel or rel.startswith(".familiar/"):
                continue
            op = {"added": "add", "deleted": "delete", "modified": "modify", "renamed": "rename"}.get(str(item.get("change") or ""), "modify")
            size = versioned_root.size(commit, rel)
            out.append({"path": rel, "op": op, "bytes": size if isinstance(size, int) else None, "summary": ""})
        return sorted(out, key=lambda c: c["path"])
    for rel in commits[index].get("files") or []:
        size = versioned_root.size(commit, rel)
        out.append({"path": rel, "op": "add", "bytes": size if isinstance(size, int) else None, "summary": ""})
    return sorted(out, key=lambda c: c["path"])


def _pair(sessions: Sequence[Mapping[str, Any]], commits: Sequence[Mapping[str, Any]], window: float) -> tuple[list[tuple[int, int]], list[int], list[int]]:
    """会话 ↔ 版本最近邻配对（一对一，时间窗内）。返回 (配对, 剩余会话下标, 剩余版本下标)。"""
    pairs: list[tuple[int, int]] = []
    free_commits = set(range(len(commits)))
    used_sessions: set[int] = set()
    for si, session in enumerate(sessions):
        at = session.get("at")
        if at is None:
            continue
        best: tuple[float, int] | None = None
        for ci in free_commits:
            delta = abs(float(commits[ci]["at"]) - float(at))
            if delta <= window and (best is None or delta < best[0]):
                best = (delta, ci)
        if best is not None:
            pairs.append((si, best[1]))
            free_commits.discard(best[1])
            used_sessions.add(si)
    left_sessions = [i for i in range(len(sessions)) if i not in used_sessions]
    return pairs, left_sessions, sorted(free_commits)


def _summary_for(changes: Sequence[Mapping[str, Any]], *, session: Mapping[str, Any] | None = None) -> str:  # default-ok: 摘要用的会话视图：不传=只按 changes 生成，不读会话原文
    """回填摘要：先认会话自己的摘要（那是当时的原话），否则按变更文件数说一句确定的话。"""
    if session is not None:
        text = session.get("summary")
        if isinstance(text, str) and text.strip():
            return _clip(text.strip(), 200)
        for msg in session.get("messages") or []:
            if isinstance(msg, Mapping) and str(msg.get("role")) == "user" and isinstance(msg.get("content"), str):
                return _clip(msg["content"].strip(), 200)
    n = len(changes)
    if n == 0:
        return _clip("历史回填：这一条只有会话记录，没有可核对的变更文件", 200)
    names = "、".join(posix(c.get("path")) for c in changes[:3])
    return _clip(f"历史回填：改了 {n} 个文件" + (f"（{names}{' 等' if n > 3 else ''}）" if names else ""), 200)


def _row(
    *,
    it_id: str,
    project_id: str,
    version: str,
    parent: str | None,
    at: float,
    by: str,
    session_id: str | None,
    changes: Sequence[Mapping[str, Any]],
    summary: str,
    checkpoint: Mapping[str, Any],
    flags: Sequence[str],
    confidence: float,
    source: str,
) -> dict[str, Any]:
    return {
        "op": "add",
        "it_id": it_id,
        "project_id": project_id,
        "version": version,
        "parent": parent,
        "at": _iso(at),
        "by": by,
        "session_id": session_id,
        "checkpoint": dict(checkpoint),
        "changes": [dict(c) for c in changes],
        "summary": summary,
        "flags": list(flags),
        "visibility": "team",
        "backfilled": True,
        "confidence": float(confidence),
        "origin_kind": BACKFILL_ORIGIN,
        "backfill_source": source,
    }


def _empty_checkpoint(session: Any, *, root: Path | None = None) -> dict[str, Any]:
    """回填用的检查点：指令能取就取、取不到就空串；模型与工具不可知就留 None / []（不编）。"""
    try:
        return ckpt_mod.build_checkpoint(session, inputs=None, model=None, tools_allowed=None,
                                         external_actions=None, root=root)
    except Exception:  # noqa: BLE001  会话形态怪也不该让回填整批失败
        return {"id": "ck_unknown", "prompt": "", "inputs": [], "model": None, "tools_allowed": [], "external_actions": []}


# ---------------------------------------------------------------- 主入口


def backfill(
    root: str | os.PathLike[str],
    sessions: Iterable[Any] | None = None,
    *,
    db: Any = None,
    write: bool = True,
    versioned_root: Any = None,
    window: float = PAIR_WINDOW_S,
    now: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """按证据给项目补历史。返回 `{case, recorded, backfilled, iterations[], hint, written}`。

    `write=True` 时把记账写进 `iterations.jsonl` 并重建 `ITERATION.md`；`False` 只做推演（单测/预览）。
    """
    project_dir = Path(root)
    from pam.project import service

    meta = service.load_project(project_dir, strict=False)
    if meta is None:
        raise ValueError(f"{project_dir}/.familiar/project.json 不存在：这个目录还不是项目")
    project_id = str(meta.get("project_id") or "")
    by = str(meta.get("owner") or PROJECT_JSON_DEFAULT_OWNER)

    norm_sessions = [e for e in (_session_entry(s, db) for s in (sessions or ())) if e.get("session_id")]
    norm_sessions.sort(key=lambda s: (s.get("at") is None, s.get("at") or 0))

    if versioned_root is None:
        try:
            from pam.store.versioned_root import VersionedRoot

            versioned_root = VersionedRoot(project_dir)
        except Exception:  # noqa: BLE001  best-effort: 补建历史账本时单条读坏不整批失败，下次重跑还能补
            versioned_root = None
    commits = _commits(versioned_root)

    result: dict[str, Any] = {"project_id": project_id, "backfilled": True, "case": "empty",
                              "recorded": 0, "iterations": [], "hint": "", "written": None,
                              "git": len(commits), "sessions": len(norm_sessions)}
    if not commits and not norm_sessions:
        result["hint"] = HINT_NO_HISTORY
        return result

    pairs, left_sessions, left_commits = _pair(norm_sessions, commits, window)
    if commits and norm_sessions:
        result["case"] = "mixed" if (left_sessions or left_commits) else "git_and_session"
    elif commits:
        result["case"] = "git_only"
    else:
        result["case"] = "session_only"

    base_conf = CONFIDENCE.get(result["case"], 0.4)
    rows: list[dict[str, Any]] = []
    # (时间, 同一秒里的先后, 行)：同一秒里多个版本必须按「提交的先后」排，不能靠 dict 顺序——
    # 否则两条同一秒的历史会颠倒，`parent` 链和 v0.1/v0.2 也跟着错。
    timeline: list[tuple[float, int, int, dict[str, Any]]] = []
    stamp = (now or time.time)()

    # 配对成功的：版本给变更集，会话给指令与摘要
    for si, ci in pairs:
        session = norm_sessions[si]
        changes = _commit_changes(versioned_root, commits, ci)
        at = float(commits[ci]["at"]) or float(session.get("at") or stamp)
        ck = _empty_checkpoint({**session, "session_id": session["session_id"]}, root=project_dir)
        row = _row(it_id="", project_id=project_id, version="", parent=None, at=at, by=by,
                   session_id=session["session_id"], changes=changes,
                   summary=_summary_for(changes, session=session), checkpoint=ck,
                   flags=[], confidence=base_conf, source="session+version")
        timeline.append((at, len(commits) - 1 - ci, len(timeline), row))

    # 只剩版本的：只有变更集，指令与模型记「不可知」
    for ci in left_commits:
        commit = commits[ci]
        changes = _commit_changes(versioned_root, commits, ci)
        ck = _empty_checkpoint({}, root=project_dir)
        at = float(commit["at"]) or stamp
        row = _row(it_id="", project_id=project_id, version="", parent=None, at=at, by=by,
                   session_id=None, changes=changes, summary=_summary_for(changes), checkpoint=ck,
                   flags=["context_gap"], confidence=CONFIDENCE["git_only"], source="version")
        timeline.append((at, len(commits) - 1 - ci, len(timeline), row))

    # 只剩会话的：没有可核对的变更，变更集老实给空
    for si in left_sessions:
        session = norm_sessions[si]
        at = float(session.get("at") or stamp)
        ck = _empty_checkpoint(session, root=project_dir)
        row = _row(it_id="", project_id=project_id, version="", parent=None, at=at, by=by,
                   session_id=session["session_id"], changes=[], summary=_summary_for([], session=session),
                   checkpoint=ck, flags=["context_gap"], confidence=CONFIDENCE["session_only"],
                   source="session")
        timeline.append((at, -1, len(timeline), row))

    timeline.sort(key=lambda item: item[:3])
    # 账本可能已经有内容（先正常记过几条再回填）：编号接着往后排，parent 接到已有最后一条，
    # 绝不复用已有 it_id —— 复用会被 fold() 当成 patch 合并，把两条历史缝成一条。
    existing = fold(read_events(project_dir / LEDGER_REL)[0])
    offset = len(existing)
    previous_id = str(existing[-1]["it_id"]) if existing else None
    for index, (_at, _rank, _seq, row) in enumerate(timeline, start=1):
        seq = offset + index
        row["it_id"] = f"it_{seq:04d}"
        row["version"] = f"v0.{seq}"
        row["parent"] = previous_id
        previous_id = row["it_id"]
        rows.append(row)

    result["iterations"] = rows
    result["recorded"] = len(rows)
    result["confidence"] = base_conf
    if not rows:
        result["hint"] = HINT_NO_HISTORY
        return result
    if not write:
        return result

    ledger = project_dir / LEDGER_REL
    append_events_sync(ledger, rows)
    events, bad = read_events(ledger)
    records = fold(events)
    write_md_atomic(project_dir / MD_REL, render_iteration_md(records, dict(meta)))
    result["written"] = {"ledger": str(ledger), "rows": len(rows), "bad_lines": bad, "records": len(records)}
    if db is not None:
        projected = 0
        for row in rows:
            try:
                project_event(db, row)  # 只写投影，不再追加账本（上面已经写过了）
                projected += 1
            except Exception:  # noqa: BLE001  投影失败不回滚账本（账本是真相，可重建）
                pass
        result["written"]["projected"] = projected
    return result


__all__ = [
    "BACKFILL_ORIGIN",
    "CONFIDENCE",
    "HINT_NO_HISTORY",
    "PAIR_WINDOW_S",
    "backfill",
]
