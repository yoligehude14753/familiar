"""A1 上下文充分性的判据：**证据不足以判断时才拦**，不是「没写 inputs 就拦」（L4 beta.29-2）。

缺陷原样（真机 + 真模型复现）：只写入、没有声明 inputs 的第一版（``checkpoint.inputs = []``、
``changes`` 里有一个 66 字节的纯文本产物、产物里 0 个数字）被规则轴无条件判 ``blocker``，
结论永远是 ``fail 0.7``——哪怕产物本身没问题，用户也拿不到任何可执行的整改点。

本文件钉住四档，缺一档这条轴就白改了：
  ① 无 inputs + 有产物 + 产物里没有需要核对的数值、也不声称依据 → 不拦：``minor`` +
     ``root_cause.reason=no_inputs``，结论 ``pass``，报告抬头单列「覆盖缺口」；
  ② 无 inputs + 有产物 + 产物里有数字 → 仍 ``blocker``（数字无出处、不可溯源）；
  ③ 无 inputs + 有产物 + 产物文本**声称以底稿/来源为依据**（「见底稿」「据材料」…）→ 仍 ``blocker``，
     原因 ``claimed_source_missing``：依据在 Checkpoint 里没有任何登记，比「没登记 inputs」更该拦；
  ④ 无 inputs + 无产物（没声明 / 声明了磁盘上不在）→ 仍 ``blocker``。
另外钉住词表边界：单纯提到「底稿」这个词但不声称依据（「本版不涉及底稿」）不算命中。
另外钉住：有 inputs 时的严格性一点没松（挂好且读过 → 零 finding；全部 present:false → 仍 blocker）。

跑：cd core && PYTHONPATH=src .venv/bin/python -m pytest tests/group/test_review_context_inputs.py -q
"""
from __future__ import annotations

import json
from pathlib import Path

from pam.review import build_review, render_report_md
from pam.review.rules import (
    AXIS_CONTEXT,
    ReviewContext,
    analyze,
    evaluate_context_sufficiency,
)

PLAIN_ARTIFACT = "交付物/写入核对.md"
PLAIN_TEXT = "写入核对\n写入人 = 真模型\n这一行用来核对账本\n"
CLAIMING_ARTIFACT = "交付物/回复.md"
CLAIMING_TEXT = "# 回复\n\n口径说明见底稿。\n"
NUMERIC_ARTIFACT = "交付物/市场规模.md"
NUMERIC_TEXT = "# 市场规模\n\n2026 年低空经济市场规模 3,850 亿元。\n"


# --------------------------------------------------------------------------- 夹具
def _project(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "project"
    root.mkdir(parents=True, exist_ok=True)
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _ctx(root: Path, *, inputs: list[dict] | None = None, deliverables: tuple[str, ...] = (),
         session: tuple[dict, ...] = ()) -> ReviewContext:
    """首轮 Checkpoint：``inputs`` 缺省是空数组（「只写入、没声明 inputs」的第一版）。"""
    return ReviewContext(
        project_root=root,
        it={"it_id": "it_0001", "version": "v0.1",
            "checkpoint": {"checkpoint_id": "ck_0001", "prompt": "写一份核对", "inputs": list(inputs or [])}},
        session={"records": list(session)},
        deliverables=deliverables,
    )


def _review(ctx: ReviewContext) -> dict:
    return build_review(
        "prj_ctx", ctx.it["it_id"], "default_reviewer", {"id": "m_default"},
        rule_findings=evaluate_context_sufficiency(ctx, analyze(ctx)),
        scope={"mounts": ["<project>"], "ledger_rows": 1},
        cost={"tokens": 0, "wall_ms": 0},
    )


def _write_tool(seq: int, rel: str) -> dict:
    return {"t": "tool", "seq": seq, "name": "file.write", "args": {"path": rel}, "ok": True}


def _read_tool(seq: int, rel: str) -> dict:
    return {"t": "tool", "seq": seq, "name": "file.read", "args": {"path": rel}, "ok": True}


# --------------------------------------------------------------------------- ① 有产物、没有数值
def test_empty_inputs_with_text_artifact_passes_with_coverage_reason(tmp_path: Path) -> None:
    """无 inputs + 有产物 + 没有数值要核对：给结论（pass），把「溯源这一项没做」标成 no_inputs。"""
    root = _project(tmp_path, {PLAIN_ARTIFACT: PLAIN_TEXT})
    ctx = _ctx(root, deliverables=(PLAIN_ARTIFACT,), session=(_write_tool(1, PLAIN_ARTIFACT),))

    findings = evaluate_context_sufficiency(ctx, analyze(ctx))
    assert [f["id"] for f in findings] == ["R-CTX-1"], "同一条轴只出一条结论，不重复报"
    assert findings[0]["axis"] == AXIS_CONTEXT
    assert findings[0]["severity"] == "minor", "没有底稿但有产物、且没有数值要核对：不是阻断项"
    assert findings[0]["root_cause"]["reason"] == "no_inputs"
    assert "没有登记任何 inputs" in findings[0]["claim"]
    assert "inputs 为空" not in findings[0]["claim"], "原来那句「未提供任何底稿数据源」是阻断口径，换掉了"
    # 证据仍然要指得出位置（引用强制不因降级而放松）
    assert any(e["type"] == "file_quote" and e["loc"] == "checkpoint.inputs" for e in findings[0]["evidence"])
    assert any(e["path"] == PLAIN_ARTIFACT for e in findings[0]["evidence"])

    review = _review(ctx)
    assert review["verdict"] == "pass", review["verdict"]
    assert review["findings"][0]["severity"] == "minor"
    md = render_report_md(review)
    assert "覆盖缺口" in md and "不含数字溯源" in md, md
    assert "不通过（fail）" not in md


def test_no_inputs_coverage_line_absent_when_blocker(tmp_path: Path) -> None:
    """拦下来的那种情形不该同时挂「覆盖缺口」：两份口径不能同时出现。"""
    root = _project(tmp_path, {NUMERIC_ARTIFACT: NUMERIC_TEXT})
    ctx = _ctx(root, deliverables=(NUMERIC_ARTIFACT,), session=(_write_tool(1, NUMERIC_ARTIFACT),))
    review = _review(ctx)
    assert review["verdict"] == "fail"
    assert "覆盖缺口" not in render_report_md(review)


# --------------------------------------------------------------------------- ③ 声称有依据
def test_claimed_source_without_inputs_blocks(tmp_path: Path) -> None:
    """无 inputs + 产物声称「见底稿」：依据没登记，比没写 inputs 更硬——仍 blocker。"""
    root = _project(tmp_path, {CLAIMING_ARTIFACT: CLAIMING_TEXT})
    ctx = _ctx(root, deliverables=(CLAIMING_ARTIFACT,), session=(_write_tool(1, CLAIMING_ARTIFACT),))

    findings = evaluate_context_sufficiency(ctx, analyze(ctx))
    assert [f["id"] for f in findings] == ["R-CTX-1"]
    assert findings[0]["severity"] == "blocker"
    assert findings[0]["root_cause"]["reason"] == "claimed_source_missing", findings[0]["root_cause"]
    assert "声称以底稿/来源为依据" in findings[0]["claim"]
    assert "见底稿" in findings[0]["claim"], "命中的那句引用要原样回引，用户才知道改哪"
    assert any(e["type"] == "source_absent" for e in findings[0]["evidence"])

    review = _review(ctx)
    assert review["verdict"] == "fail"
    md = render_report_md(review)
    assert "不通过（fail）" in md and "覆盖缺口" not in md


def test_mentioning_the_source_word_without_claiming_stays_minor(tmp_path: Path) -> None:
    """只提到「底稿」这个词、没有「以某份底稿为依据」的说法：不算命中，只留覆盖缺口。"""
    text = "写入核对\n本版不涉及底稿，只有三行文字\n这一行用来核对账本\n"
    root = _project(tmp_path, {PLAIN_ARTIFACT: text})
    ctx = _ctx(root, deliverables=(PLAIN_ARTIFACT,), session=(_write_tool(1, PLAIN_ARTIFACT),))

    findings = evaluate_context_sufficiency(ctx, analyze(ctx))
    assert findings[0]["severity"] == "minor", "裸词不入词表：这不是在声称依据"
    assert findings[0]["root_cause"]["reason"] == "no_inputs"


def test_plain_text_without_claims_or_numbers_stays_minor(tmp_path: Path) -> None:
    """既无数值也不声称依据（L4 现场那版）：``minor`` + ``no_inputs``，对照 ③ 的 blocker。"""
    root = _project(tmp_path, {PLAIN_ARTIFACT: PLAIN_TEXT})
    ctx = _ctx(root, deliverables=(PLAIN_ARTIFACT,), session=(_write_tool(1, PLAIN_ARTIFACT),))
    findings = evaluate_context_sufficiency(ctx, analyze(ctx))
    assert findings[0]["severity"] == "minor"
    assert findings[0]["root_cause"]["reason"] == "no_inputs"


# --------------------------------------------------------------------------- ② 有产物、有数值
def test_empty_inputs_with_numeric_artifact_still_blocks(tmp_path: Path) -> None:
    """无 inputs + 产物里有数字：没有底稿 = 数字不可溯源，仍 blocker（这条严格性没松）。"""
    root = _project(tmp_path, {NUMERIC_ARTIFACT: NUMERIC_TEXT})
    ctx = _ctx(root, deliverables=(NUMERIC_ARTIFACT,), session=(_write_tool(1, NUMERIC_ARTIFACT),))

    findings = evaluate_context_sufficiency(ctx, analyze(ctx))
    assert [f["id"] for f in findings] == ["R-CTX-1"]
    assert findings[0]["severity"] == "blocker"
    assert "未提供任何底稿数据源" in findings[0]["claim"]
    assert "inputs 为空" in findings[0]["claim"]
    assert "reason" not in findings[0]["root_cause"], "阻断分支不该带覆盖缺口标记"
    assert any(e["type"] == "source_absent" for e in findings[0]["evidence"])
    # 那个数字本身也要被指出来
    assert any("3,850" in str(e.get("quote") or "") for e in findings[0]["evidence"])

    review = _review(ctx)
    assert review["verdict"] == "fail", "有数字却没底稿，结论必须是不通过"
    assert review["score"] < 1.0
    assert "未提供任何底稿数据源" in render_report_md(review)


# --------------------------------------------------------------------------- ③ 没有产物
def test_empty_inputs_without_any_artifact_still_blocks(tmp_path: Path) -> None:
    """无 inputs + 账本里没有产物：没有依据也没有交付，仍 blocker。"""
    root = _project(tmp_path, {})
    ctx = _ctx(root, deliverables=())

    findings = evaluate_context_sufficiency(ctx, analyze(ctx))
    assert [f["id"] for f in findings] == ["R-CTX-1"]
    assert findings[0]["severity"] == "blocker"
    assert _review(ctx)["verdict"] == "fail"


def test_declared_artifact_missing_on_disk_is_treated_as_no_artifact(tmp_path: Path) -> None:
    """账本声明了产物、磁盘上却没有：按无产物处理（账本声明不能替代磁盘事实）。"""
    root = _project(tmp_path, {})
    ctx = _ctx(root, deliverables=(PLAIN_ARTIFACT,))

    findings = evaluate_context_sufficiency(ctx, analyze(ctx))
    assert findings[0]["severity"] == "blocker"
    assert "reason" not in findings[0]["root_cause"]


# --------------------------------------------------------------------------- 有 inputs：严格性不变
def test_mounted_and_read_inputs_stay_quiet(tmp_path: Path) -> None:
    root = _project(tmp_path, {"底稿/底数.csv": "指标,数值\n营收,100\n", "交付物/回复.md": "营收 100 万元。\n"})
    ctx = _ctx(root, inputs=[{"path": "底稿/底数.csv", "present": True}],
               deliverables=("交付物/回复.md",), session=(_read_tool(1, "底稿/底数.csv"),))
    assert evaluate_context_sufficiency(ctx, analyze(ctx)) == []


def test_all_inputs_present_false_still_blocks(tmp_path: Path) -> None:
    root = _project(tmp_path, {"交付物/回复.md": "营收 100 万元。\n"})
    ctx = _ctx(root, inputs=[{"path": "底稿/底数.csv", "present": False}],
               deliverables=("交付物/回复.md",))
    findings = evaluate_context_sufficiency(ctx, analyze(ctx))
    assert [f["id"] for f in findings] == ["R-CTX-2"]
    assert findings[0]["severity"] == "blocker"
    assert _review(ctx)["verdict"] == "fail"


def test_mounted_but_never_read_stays_suspect(tmp_path: Path) -> None:
    """挂了底稿却一次没读：仍报 suspect（这条既有判据一字未动）。"""
    root = _project(tmp_path, {"底稿/底数.csv": "指标,数值\n营收,100\n", "交付物/回复.md": "营收 100 万元。\n"})
    ctx = _ctx(root, inputs=[{"path": "底稿/底数.csv", "present": True}],
               deliverables=("交付物/回复.md",), session=(_write_tool(1, "交付物/回复.md"),))
    findings = evaluate_context_sufficiency(ctx, analyze(ctx))
    assert [f["id"] for f in findings] == ["R-CTX-3"]
    assert findings[0]["severity"] == "suspect"
    # 「挂了没读」是规则层的可疑标记（severity=suspect）；报告门禁按三档严重度收口，这里不替它做裁决。


# --------------------------------------------------------------------------- 现场复盘（heyi l4v2-g1 / it_0001）
def test_heyi_l4_first_write_only_iteration_is_not_a_failure(tmp_path: Path) -> None:
    """照 heyi 现场那版（无 inputs、changes 一个纯文本产物、0 个数字）复盘：不该再永远 fail。"""
    root = _project(tmp_path, {PLAIN_ARTIFACT: PLAIN_TEXT})
    ctx = _ctx(root, deliverables=(PLAIN_ARTIFACT,), session=(_write_tool(1, PLAIN_ARTIFACT),))
    review = _review(ctx)
    assert review["verdict"] in ("pass", "suspect", "fail")
    assert review["verdict"] != "fail", f"现场这版被无条件判死了：{json.dumps(review['findings'], ensure_ascii=False)}"
    assert review["score"] == 0.95, "一条 minor 提示扣 0.05：结论是「通过 + 一条提示」，不是「不通过」"
    reasons = [f["root_cause"].get("reason") for f in review["findings"]]
    assert "no_inputs" in reasons, "缺证据必须留下原因词，不能悄悄通过"


__all__: list[str] = []
