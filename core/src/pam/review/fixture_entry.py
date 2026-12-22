# 「只给目录」的检视入口（Golden Case 真实管线 / T-142 的夹具适配层）。
#
# 这个模块只接线：规则引擎（`pam.review.rules_engine.run_rules`）出确定性事实，报告门禁
# （`pam.review.report.build_review` / `write_review_files`）合并、排序、算 verdict，并保证
# `review.json` 与 `report.md` 同源落盘到 `.familiar/reviews/<it_id>/`。
#
# 入口：`run_fixture(project_dir=…)` —— 对账本里的每条 add 行各出一次检视。
#
# 不 mock 结论：findings 全部来自规则引擎对**真实文件**的核对（底稿命中、diff、会话工具日志、
# 断言 AST 对比）；`pass + 空 findings` 是合法结论（对照组就该是这个形态）。
#
# 字段对齐说明（夹具是验收标准）：
#   - `deliverables` = 账本 `changes[].path` ∪ 项目 `交付物/` 下的真实文件（夹具里有些轮次的
#     交付物是原创文件，会话工具日志里没有写调用，按目录清单补全才核得动）。
#   - `scope.sessions` / `scope.ledger_rows` = 本轮会话 + 账本行数；`profile` 取 project.json
#     的 `defaults.review_profile`（没有就是 `default_reviewer`）。
#   - `history` = 折好的全部 add 行，规则引擎靠它找「首轮 Checkpoint」和「上一版版本号」。
from __future__ import annotations

import datetime as _dt
from pathlib import Path
from typing import Any

from pam.group_core import fixture_io as io
from pam.iteration import ledger as ledger_mod
from pam.review import report as report_mod
from pam.review import rules_engine


def _deliverables(root: Path, row: dict[str, Any]) -> list[str]:
    """本轮要核的交付物：账本 changes 里的路径 + 交付物目录里的真实文件（去重保序）。"""
    out: list[str] = []
    for change in row.get("changes") or []:
        rel = io.posix(change.get("path") if isinstance(change, dict) else change)
        if rel and (root / rel).is_file() and rel not in out:
            out.append(rel)
    base = root / "交付物"
    if base.is_dir():
        for path in sorted(p for p in base.rglob("*") if p.is_file()):
            rel = io.posix(path.relative_to(root))
            if rel not in out:
                out.append(rel)
    return out


def _session_records(root: Path, session_id: Any) -> list[dict[str, Any]]:
    """归档会话的原文行（规则引擎认 `t == "tool"` / `"msg"`）。"""
    sid = str(session_id or "")
    if not sid:
        return []
    session = io.session_by_id(root, sid)
    return list(session["records"]) if session else []


def _model_of(row: dict[str, Any]) -> dict[str, Any]:
    checkpoint = row.get("checkpoint") if isinstance(row.get("checkpoint"), dict) else {}
    model = checkpoint.get("model") if isinstance(checkpoint.get("model"), dict) else {}
    return {"id": str(model.get("id") or "m_default"), "role": "reviewer"}


def review_row(root: Path, row: dict[str, Any], *, history: list[dict[str, Any]], profile: str) -> dict[str, Any]:
    """跑一次检视：规则引擎出事实 → 报告门禁合并 → 返回能过 `validate_review` 的 review。"""
    it_id = str(row.get("it_id") or "")
    pid = io.project_id(root)
    checkpoint = row.get("checkpoint") if isinstance(row.get("checkpoint"), dict) else {}
    ctx = rules_engine.ReviewContext(
        project_root=root,
        it=row,
        session=_session_records(root, row.get("session_id")),
        deliverables=_deliverables(root, row),
        external_actions=[a for a in (checkpoint.get("external_actions") or []) if isinstance(a, dict)],
        history=list(history),
        limits={},
    )
    findings = rules_engine.run_rules(ctx)
    return report_mod.build_review(
        pid, it_id, profile, _model_of(row),
        rule_findings=findings,
        scope={"mounts": ["<project>"], "readonly": True,
               "sessions": [str(row.get("session_id"))] if row.get("session_id") else [],
               "ledger_rows": len(history)},
        cost={"tokens": 0, "wall_ms": 0},
        limits={"timeout": False, "truncated": list(getattr(ctx, "limits", {}) or ())},
        created_at=_dt.datetime.now().astimezone().isoformat(timespec="seconds"),
    )


def run_fixture(project_dir: Any = None, workdir: Any = None, project: Any = None, out_dir: Any = None,
                *, force: bool = False, **_: Any) -> dict[str, Any]:
    """对账本里每条 add 行产出一份检视。返回 `{"stages": [...], "reviews": n}`。"""
    root = io.root_of(project_dir, workdir, project, out_dir)
    profile = io.review_profile(root)
    events, _bad = ledger_mod.read_events(root / io.LEDGER_REL)
    records = ledger_mod.fold(events)
    history = [r for r in records if (r.get("op") or "add") == "add"]

    written = 0
    verdicts: list[dict[str, Any]] = []
    for row in history:
        it_id = str(row.get("it_id") or "")
        if not it_id:
            continue
        target = root / io.REVIEWS_DIR / it_id
        if (target / "review.json").is_file() and not force:
            continue  # 幂等：已有检视不重写（同一个输入本来就会得到同一份结论）
        review = review_row(root, row, history=(), profile=profile)  # 单轮口径：history 留空，首轮即本轮
        report_mod.write_review_files(review, target)
        written += 1
        verdicts.append({"it_id": it_id, "verdict": review.get("verdict"),
                         "findings": len(review.get("findings") or [])})

    return {
        "stages": ["pam.review.rules_engine.run_rules", "pam.review.report.build_review",
                   "pam.review.report.write_review_files"],
        "reviews": written,
        "iterations": len(history),
        "verdicts": verdicts,
        "project_dir": str(root),
    }


__all__ = ["review_row", "run_fixture"]
