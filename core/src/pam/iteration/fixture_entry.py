# 「只给目录」的采集入口（Golden Case 真实管线 / T-122 的夹具适配层）。
#
# 这个模块只做**接线**，不实现采集逻辑：探针过滤、归因、敏感闸、检查点、变更集、摘要、入账
# 全部调 `pam.iteration.pipeline` 里已有的阶段函数，账本追加走 `ledger.append_events_sync`，
# MD 渲染走 `renderer.render_iteration_md` + `write_md_atomic`（都在 `commit_iteration` 里）。
#
# 入口：`run_fixture(project_dir=…)` —— 给定一个项目目录（业务文件 + `.familiar/sessions/*.jsonl`
# + `.familiar/project.json`），把每个会话跑成一行账本，产出 `.familiar/iterations.jsonl`、
# `.familiar/checkpoints/<it_id>.json`、`.familiar/ITERATION.md`，命中凭据的会话写
# `.familiar/audit_events.jsonl` 并**不入账**（WP-02 之后不再「降级成 private」：私有平面已下线）。
#
# 幂等：账本里已有该 `session_id` 的 add 行就跳过（重跑第二次行数不变，检查点也不被改写）。
#
# 字段对齐说明（夹具是验收标准，所以「怎么取」写在这里，而不是改渲染器/管线）：
#   - `checkpoint.inputs` = 读过的文件 + 项目资料底座（底稿/参考/logs/data/diff）+ 非交付物的写入目标；
#     没有底稿的项目（Case 3 的缺陷形态）如实得到 `inputs: []`，不补假条目。
#   - `checkpoint.id` / `checkpoint_id` = `ck_` + it_id 序号（`it_0001` → `ck_0001`），确定性、可重算。
#   - `changes[]` = 本回合写过的文件 + 与上一版 `snapshot/<v>` 内容不同的文件（Case 2 的
#     `tests/test_parser.py` 就是这样进变更集的：它真的和上一版不一样）。
#   - `flags` = 未授权外部动作 → `external_unverified`；首轮没有任何底座 → `context_gap`。
from __future__ import annotations


from pathlib import Path
from typing import Any

from pam.group_core import fixture_io as io
from pam.iteration import checkpoint as ckpt_mod
from pam.iteration import pipeline as pl


def _session_object(session: dict[str, Any], root: Path) -> dict[str, Any]:
    """给 `checkpoint.build_checkpoint` 的会话视图（首轮指令取第一条 role=user 的正文）。"""
    meta = session.get("meta") or {}
    messages = [
        {"role": str(m.get("role") or ""), "content": str(m.get("text") or "")}
        for m in session.get("messages") or []
    ]
    return {
        "session_id": session["session_id"],
        "title": str(meta.get("title") or ""),
        "root": str(root),
        "messages": messages,
        "model": meta.get("model"),
    }


def _tools_allowed(session: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for tool in session.get("tools") or ():
        name = str(tool.get("name") or "").strip()
        if name and name not in out:
            out.append(name)
    return out


def _snapshot_changed(root: Path, prev_version: str) -> list[str]:
    """上一版快照 → 当前项目：内容不同（或已删除）的文件就是这一版改过的。"""
    if not prev_version:
        return []
    base = root / "snapshot" / prev_version
    if not base.is_dir():
        return []
    out: list[str] = []
    for path in sorted(p for p in base.rglob("*") if p.is_file()):
        rel = io.posix(path.relative_to(base))
        current = root / rel
        try:
            same = current.is_file() and current.read_bytes() == path.read_bytes()
        except OSError:
            same = False
        if not same and rel not in out:
            out.append(rel)
    return out


def _changes_of(session: dict[str, Any], root: Path, it_id: str, prev_version: str) -> list[dict[str, Any]]:
    touched: list[str] = []
    for rel in io.written_paths(session) + _snapshot_changed(root, prev_version):
        if rel not in touched:
            touched.append(rel)
    if not touched:
        return []
    return pl.build_changes(None, touched, root, it_id)


def _flags_of(session: dict[str, Any], external: list[dict[str, Any]], inputs: list[dict[str, Any]]) -> list[str]:
    flags: list[str] = []
    if any(not act.get("authorized", False) for act in external):
        flags.append(pl.FLAG_EXTERNAL_UNVERIFIED)
    if not inputs:
        flags.append("context_gap")
    failed = [t for t in session.get("tools") or () if t.get("ok") is False]
    if failed:
        flags.append("tests_failing")
    return flags


def _next_at(raw: Any, last_epoch: float) -> tuple[str, float]:
    """账本时间：会话结束时间，且必须比上一轮晚（`fold` 按 `at` 排序，时间倒退会把轮次排乱）。

    夹具里的会话时间是手写的，出现过 `T110:36` 这种笔误；`iso_at` 先把小时位收敛，这里再保证单调。
    """
    at = io.iso_at(raw)
    epoch = io.epoch_of(at)
    if last_epoch and epoch <= last_epoch:
        epoch = last_epoch + 60.0
        at = io.iso_at(epoch)
    return at, epoch


def _ck_id(it_id: str) -> str:
    """`it_0007` → `ck_0007`：同一轮重算得到同一个检查点 id（幂等的基础）。"""
    tail = str(it_id or "").rsplit("_", 1)[-1] or "0001"
    return f"ck_{tail}"


def run_fixture(project_dir: Any = None, workdir: Any = None, project: Any = None, out_dir: Any = None,
                seeder: Any = None, **_: Any) -> dict[str, Any]:
    """把一个项目目录跑成账本 + 检查点 + ITERATION.md。返回 `{"stages": [...], "iterations": n}`。"""
    root = io.root_of(project_dir, workdir, project, out_dir)
    meta = io.project_meta(root)
    pid = io.project_id(root)
    team_id = str(meta.get("team_id") or "tm_fixture")
    sessions = io.load_sessions(root)

    db = io.open_db(root)
    stages: list[str] = ["pam.group_core.fixture_io.open_db"]
    try:
        io.seed_db(db, sessions, project_id_value=pid, seeder=seeder)
        stages.append("pam.group_core.fixture_io.seed_db")

        gate = io.gate_callback(root)
        recorded = 0
        last_epoch = max((io.epoch_of(r.get("at")) for r in pl.ledger_records(root)), default=0.0)
        for session in sessions:
            sid = session["session_id"]
            records = pl.ledger_records(root)
            if sid in {str(r.get("session_id") or "") for r in records if (r.get("op") or "add") == "add"}:
                continue  # 幂等：这一段会话已经入账

            payload = pl.build_session_payload(db, sid, project_id=pid)
            stages.append("pam.iteration.pipeline.build_session_payload")
            verdict = pl.run_gate(payload, gate=gate, use_shared_gate=False)
            stages.append("pam.iteration.pipeline.run_gate")

            if verdict["blocked"]:
                # 命中凭据：写审计 + 中断入账（本地会话不删）。
                # WP-02：不再把会话「降级成 private」——私有平面已下线，凭据内容靠脱敏闸 / 导出闸挡。
                io.write_audit(root, [io.audit_row(
                    verdict["receipt"], session_id=sid, project_id_value=pid, team_id=team_id,
                    at=io.iso_at(session["meta"].get("ended_at")),
                )])
                stages.append("pam.share_sync.sensitive_gate")
                continue

            it_id = pl.next_iteration_id(records)
            version = pl.next_version(records)
            prev_version = str(records[-1].get("version") or "") if records else ""
            inputs = io.checkpoint_inputs(session, root)
            external = pl.extract_external_actions(db, sid)
            stages.append("pam.iteration.pipeline.extract_external_actions")

            built = ckpt_mod.build_checkpoint(
                _session_object(session, root),
                inputs=inputs,
                model=(session["meta"] or {}).get("model"),
                tools_allowed=_tools_allowed(session),
                external_actions=external,
                root=root,
            )
            ck_id = _ck_id(it_id)
            built["id"] = ck_id
            built["checkpoint_id"] = ck_id
            built["it_id"] = it_id
            ckpt_mod.ensure_checkpoint(root, it_id, lambda: built)
            stages.append("pam.iteration.checkpoint.ensure_checkpoint")

            at, at_epoch = _next_at(
                (session["meta"] or {}).get("ended_at") or (session["meta"] or {}).get("started_at"), last_epoch)
            last_epoch = at_epoch

            changes = _changes_of(session, root, it_id, prev_version)
            stages.append("pam.iteration.pipeline.build_changes")
            summary = io.posix(session.get("summary")) or pl.deterministic_summary(changes)

            event = {
                "op": "add",
                "it_id": it_id,
                "project_id": pid,
                "version": version,
                "parent": (str(records[-1].get("it_id") or "") or None) if records else None,
                "at": at,
                "by": str((session["meta"] or {}).get("owner") or "mem_owner"),
                "session_id": sid,
                "checkpoint": built,
                "changes": changes,
                "summary": summary,
                "flags": _flags_of(session, external, inputs),
                "visibility": "team",
            }
            pl.commit_iteration(
                root, event, db=db, project_meta=meta,
                archive_info={"path": session["rel"], "bytes": session["bytes"], "part": "1/1"},
            )
            stages.append("pam.iteration.pipeline.commit_iteration")
            recorded += 1
    finally:
        io.close_db(db)

    return {"stages": list(dict.fromkeys(stages)), "iterations": recorded,
            "ledger_rows": len(pl.ledger_records(root)), "project_dir": str(root)}


__all__ = ["run_fixture"]
