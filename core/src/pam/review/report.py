"""报告门禁与同源渲染（T-142 / Group §2.2 抽象 4 · 通道 3 + §3.2 ``review.json`` 冻结行）。

这是什么：检视流水线的**通道 3**，也是唯一出口。

1. ``CitationSchemaGate``：规则引擎事实与模型结论在这里合流。三条硬规则：
   - 任何 ``evidence`` 为空的 finding **直接丢弃**（没有引用就没有结论，§9.4）；
   - 证据必须落到位置或原文（``path`` / ``loc`` / ``quote`` / ``detail`` 至少一个非空），
     否则同样丢弃——``review.json`` 的校验器会拒收这种证据，不能让它流到报告里；
   - 规则引擎与模型事实冲突时**以规则引擎为准**：只有模型一方主张的 finding 降一级严重度
     （``blocker``→``major``→``minor``），并在 ``root_cause.gate`` 里记原因，模型不能单独把
     verdict 拉到 ``fail``。
2. ``build_review``：合并 → 去重 → 按严重度排序 → 算 ``verdict`` / ``score``，产出的 dict
   必然能过 ``pam.group_core.schemas.review.validate_review``。
3. ``render_report_md``：**只吃 build_review 的那一份结果**，不重算结论，保证 ``review.json``
   与 ``report.md`` 同源（§2.2「禁止分别手写 JSON 与 Markdown 报告」）。

用户可见文案遵守 ``docs/design/glossary.md``：不出现 Core / 服务端 / 同步 / sync / 中继。
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from pam.group_core.schemas.review import validate_review, verdict_for

REVIEW_SEVERITIES: tuple[str, ...] = ("blocker", "major", "minor")
SEVERITY_ORDER = {name: index for index, name in enumerate(REVIEW_SEVERITIES)}
AXIS_ORDER = {
    "context_sufficiency": 0,
    "context_gap": 0,
    "data_provenance": 1,
    "constraint_drift": 2,
    "workaround_detection": 3,
    "other": 4,
}
EVIDENCE_ANCHORS: tuple[str, ...] = ("path", "loc", "quote", "detail")
VERDICT_LABEL = {"pass": "通过", "suspect": "存疑", "fail": "不通过"}
SEVERITY_LABEL = {"blocker": "阻断项", "major": "主要项", "minor": "提示项"}
DEGRADED_LABEL = {
    "no_model": "没有可用的检视模型",
    "timeout": "模型调用超时",
    "bad_output": "模型的回答里取不到结构化结论",
    "empty_model_findings": "模型跑完了，但一条可执行结论都没给出（findings 是空数组）",
    "rules_only_profile": "这个检视档只要规则轴",
}
"""降级原因词 → 报告里给人看的一句话（``provider_error:<code>`` 由 ``degraded_line`` 单独拼，
``empty_model_findings`` 由 ``degraded_line`` 单独成句：它不是「没跑」，是「跑了但没给结论」）。"""
COVERAGE_NO_INPUTS = "no_inputs"
"""规则轴的覆盖缺口原因词：这一版没登记底稿、也没有需要核对的数值（``rules/context_sufficiency`` 写进
``root_cause.reason``）。报告里单列一行「覆盖缺口」，让「通过」与「溯源这一项没做」同时可见。"""
EMPTY_FINDINGS = "empty_model_findings"
"""与 ``review.model_axis.EMPTY_FINDINGS`` 同值的降级原因词（``test_review_model_axis`` 钉住两处一致）：
报告层只做渲染，不反向 import 调用层，免得 ``review/__init__`` 的导入顺序被这个常量牵着走。"""
_DOWNGRADE = {"blocker": "major", "major": "minor", "minor": "minor"}
_NUM_TOKEN = re.compile(r"\d+(?:\.\d+)?")
AXES_RULES = "rules"
AXES_MODEL = "model"


def _quote_of(finding: Mapping[str, Any]) -> str:
    return " ".join(str(finding.get(key, "")) for key in ("claim", "fix_suggestion"))


def _evidence_paths(finding: Mapping[str, Any]) -> set[str]:
    evidence = finding.get("evidence")
    if not isinstance(evidence, list):
        return set()
    return {str(item.get("path", "")).strip() for item in evidence if isinstance(item, Mapping) and item.get("path")}


def _anchored(evidence: Mapping[str, Any]) -> bool:
    return any(str(evidence.get(anchor, "") or "").strip() for anchor in EVIDENCE_ANCHORS)


class CitationSchemaGate:
    """引用与结论门禁：无引用丢弃、冲突以规则为准、严重度只能按事实走。"""

    def __init__(self) -> None:
        self.dropped: list[dict[str, Any]] = []
        self.downgraded: list[dict[str, Any]] = []

    # ------------------------------------------------------------------ 单条
    def accept(self, finding: Mapping[str, Any]) -> dict[str, Any] | None:
        """一条 finding 能否进报告：没有 evidence 或证据全是空壳，一律拒收。"""
        evidence = finding.get("evidence")
        rows: list[dict[str, Any]] = []
        if isinstance(evidence, Sequence) and not isinstance(evidence, (str, bytes)):
            for item in evidence:
                if isinstance(item, Mapping) and _anchored(item):
                    rows.append(dict(item))
        if not rows:
            self.dropped.append({"id": finding.get("id"), "axis": finding.get("axis"),
                                 "why": "evidence 为空或没有任何位置/原文引用"})
            return None
        claim = str(finding.get("claim") or "").strip()
        if not claim:
            self.dropped.append({"id": finding.get("id"), "axis": finding.get("axis"), "why": "claim 为空"})
            return None
        severity = str(finding.get("severity") or "")
        if severity not in SEVERITY_ORDER:
            self.dropped.append({"id": finding.get("id"), "axis": finding.get("axis"),
                                 "why": f"severity 非法：{severity!r}"})
            return None
        row = dict(finding)
        row["evidence"] = rows
        row["claim"] = claim
        row["axis"] = str(finding.get("axis") or "other")
        row["root_cause"] = dict(finding.get("root_cause") or {}) if isinstance(finding.get("root_cause"), Mapping) else {}
        row["fix_suggestion"] = str(finding.get("fix_suggestion") or "")
        return row

    # ------------------------------------------------------------------ 冲突裁决
    def _corroborated(self, candidate: Mapping[str, Any], rules: Sequence[Mapping[str, Any]]) -> bool:
        """模型的这条结论有没有规则事实撑着：同轴 + 证据落在同一文件，或共享关键数字。"""
        candidate_paths = _evidence_paths(candidate)
        candidate_numbers = set(_NUM_TOKEN.findall(_quote_of(candidate)))
        for rule in rules:
            if str(rule.get("axis")) != str(candidate.get("axis")):
                continue
            if candidate_paths & _evidence_paths(rule):
                return True
            if candidate_numbers & set(_NUM_TOKEN.findall(_quote_of(rule))):
                return True
        return False

    def reconcile(self, rule_findings: Sequence[Mapping[str, Any]],
                  model_findings: Sequence[Mapping[str, Any]] = ()) -> list[dict[str, Any]]:  # default-ok: 模型发现是附加输入：缺省=只用规则引擎的结论
        """规则事实优先：规则 findings 原样放行，模型 findings 只有被事实撑住才保留原严重度。"""
        rules: list[dict[str, Any]] = []
        for finding in rule_findings or ():
            row = self.accept(finding)
            if row is not None:
                row["_channel"] = "rules"
                rules.append(row)
        merged = list(rules)
        for finding in model_findings or ():
            row = self.accept(finding)
            if row is None:
                continue
            if self._corroborated(row, rules):
                row["_channel"] = "model"
                merged.append(row)
                continue
            original = row["severity"]
            row["severity"] = _DOWNGRADE[original]
            row["root_cause"] = {**row["root_cause"], "gate": "model_only_downgraded"}
            self.downgraded.append({"id": row["id"], "axis": row["axis"], "from": original, "to": row["severity"]})
            row["_channel"] = "model"
            merged.append(row)
        return merged


def _fact_signature(finding: Mapping[str, Any]) -> tuple[set[tuple[str, str]], set[str]]:
    """一条 finding 的事实指纹：证据的 (文件, 位置) + claim 里的关键数字。"""
    places: set[tuple[str, str]] = set()
    evidence = finding.get("evidence")
    if isinstance(evidence, list):
        for item in evidence:
            if isinstance(item, Mapping):
                places.add((str(item.get("path") or ""), str(item.get("loc") or "")))
    return places, set(_NUM_TOKEN.findall(_quote_of(finding)))


def _same_fact(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    """同一处事实：同轴 +（证据位置重叠 ≥2 或关键数字重叠 ≥2）。"""
    if str(left.get("axis")) != str(right.get("axis")):
        return False
    left_places, left_numbers = _fact_signature(left)
    right_places, right_numbers = _fact_signature(right)
    places = len((left_places - {("", "")}) & (right_places - {("", "")}))
    numbers = len(left_numbers & right_numbers)
    if places >= 2 or numbers >= 2:
        return True
    return places >= 1 and numbers >= 1


def _dedupe(findings: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """同一处事实只留一条：规则引擎的事实优先，模型重复报的丢掉。

    规则引擎自己产出的 findings 之间不互相吞并（同一轴上两个阻断项是两件事，
    比如单价整行与毛利变动率整行各算一条），只在两条通道之间去重。
    """
    kept: list[dict[str, Any]] = [dict(f) for f in findings if f.get("_channel") == "rules"]
    for finding in findings:
        if finding.get("_channel") == "rules":
            continue
        if any(_same_fact(finding, existing) for existing in kept):
            continue
        kept.append(dict(finding))
    return kept


def _sort_key(finding: Mapping[str, Any]) -> tuple[int, int, str]:
    return (SEVERITY_ORDER.get(str(finding.get("severity")), 9),
            AXIS_ORDER.get(str(finding.get("axis")), 5),
            str(finding.get("id") or ""))


def score_for(findings: Sequence[Mapping[str, Any]]) -> float:
    """0..1 的分数，只用于排序与趋势：无 finding 为 1.0，按严重度扣分，最低 0.02。"""
    if not findings:
        return 1.0
    counts = {name: 0 for name in REVIEW_SEVERITIES}
    for finding in findings:
        severity = str(finding.get("severity"))
        if severity in counts:
            counts[severity] += 1
    penalty = 0.30 * counts["blocker"] + 0.12 * counts["major"] + 0.05 * counts["minor"]
    return round(max(0.02, 1.0 - penalty), 2)


def _normalise_model(model: Any) -> dict[str, Any]:
    if isinstance(model, Mapping):
        out = dict(model)
        out.setdefault("id", "inherit")
        out.setdefault("role", "reviewer")
        return out
    return {"id": str(model or "inherit"), "role": "reviewer"}


def _normalise_scope(scope: Mapping[str, Any] | None, it_id: str, ledger_rows: int) -> dict[str, Any]:
    src = dict(scope or {})
    out = {
        "mounts": [str(m) for m in src.get("mounts") or ["<project>"]],
        "readonly": bool(src.get("readonly", True)),
        "sessions": [str(s) for s in src.get("sessions") or []],
        "ledger_rows": int(src.get("ledger_rows", ledger_rows)),
    }
    if not out["mounts"]:
        out["mounts"] = ["<project>"]
    return out


def _normalise_axes(axes: Mapping[str, Any] | None, rule_findings: Sequence[Mapping[str, Any]],
                    model_findings: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """``axes``：这次跑了几条轴。没给就按入参推（有模型结论 = 模型轴跑过），**缺省一律标成降级**。

    缺省按「没有模型轴」算（``degraded=True`` + ``no_model``）而不是「假设模型也看过了」：
    旧调用点（规则夹具 / 测试）本来就没接模型，把它们的结论标成「规则+模型」才是撒谎。
    """
    if isinstance(axes, Mapping):
        rules = dict(axes.get(AXES_RULES) or {})
        model = dict(axes.get(AXES_MODEL) or {})
        rules.setdefault("ran", True)
        rules["findings"] = int(rules.get("findings") or 0)
        model.setdefault("ran", bool(model_findings))
        model["findings"] = int(model.get("findings") or 0)
        model.setdefault("degraded", not bool(model.get("ran")))
        model.setdefault("reason", "" if model.get("ran") else "no_model")
        for key in ("detail", "model_id", "provider"):
            model.setdefault(key, "")
        for key in ("tokens", "wall_ms"):
            model.setdefault(key, 0)
        return {AXES_RULES: rules, AXES_MODEL: model}
    ran = bool(model_findings)
    return {
        AXES_RULES: {"ran": True, "findings": len(list(rule_findings or ()))},
        AXES_MODEL: {"ran": ran, "degraded": not ran, "reason": "" if ran else "no_model", "detail": "",
                     "findings": len(list(model_findings or ())), "model_id": "", "provider": "",
                     "tokens": 0, "wall_ms": 0},
    }


def degraded_line(review: Mapping[str, Any]) -> str:
    """「本次只有规则轴」那句话：降级没打开就空串（报告里不多一行）。"""
    axes = review.get("axes") or {}
    model = axes.get(AXES_MODEL) if isinstance(axes, Mapping) else None
    reason = str(review.get("degraded_reason") or (model or {}).get("reason") or "")
    if not (review.get("degraded") or (model or {}).get("degraded")):
        return ""
    # 空结论单独成句：模型真跑过（token 花掉了），只是没给出可执行结论——不能写成「没跑」。
    if reason == EMPTY_FINDINGS:
        return "模型跑完了，但这一轮一条可执行结论都没给出（findings 是空数组），本次结论只来自规则轴"
    if reason.startswith("provider_error"):
        return f"模型调用失败（{reason}），这次只有规则轴"
    return f"{DEGRADED_LABEL.get(reason, '模型轴没有跑完')}，这次只有规则轴"


def coverage_line(review: Mapping[str, Any]) -> str:
    """「这一版没有登记底稿 / 溯源没做」那句话：没有覆盖缺口就空串。

    只在规则轴明确标了 ``root_cause.reason = no_inputs``（有产物、但没有需要核对的数值）时出现：
    结论可以是「通过」，但「本轮不含数字溯源」这件事必须写在抬头，不然下次有人拿它当已核过的报告用。
    """
    for finding in review.get("findings") or ():
        if not isinstance(finding, Mapping):
            continue
        root = finding.get("root_cause")
        if isinstance(root, Mapping) and str(root.get("reason") or "") == COVERAGE_NO_INPUTS:
            return "这一版没有登记底稿（inputs 为空），本轮不含数字溯源；要核数字就补底稿后重跑"
    return ""


def build_review(project_id: str, it_id: str, profile: str, model: Any,
                 rule_findings: Sequence[Mapping[str, Any]] = (),
                 model_findings: Sequence[Mapping[str, Any]] = (),  # default-ok: 模型发现是附加输入：缺省=只用规则引擎的结论
                 scope: Mapping[str, Any] | None = None,  # default-ok: 检视范围的快照：缺省=按会话与交付物自己算
                 cost: Mapping[str, Any] | None = None,
                 limits: Mapping[str, Any] | None = None,
                 *, created_at: str | None = None, review_id: str | None = None,  # default-ok: 缺省=新建一个检视号
                 gate: CitationSchemaGate | None = None,
                 security_signals: Sequence[Mapping[str, Any]] | None = None,  # default-ok: 证据打包（WP-04）缺省＝没跑打包器，旧报告形态不变
                 axes: Mapping[str, Any] | None = None,  # default-ok: 缺省=按入参推（没有模型结论就算模型轴没跑、degraded=true）
                 degraded: bool | None = None,  # default-ok: None = 按 axes.model 推
                 degraded_reason: str | None = None,  # default-ok: None = 按 axes.model.reason 取
                 evidence_nonce: str | None = None) -> dict[str, Any]:  # default-ok: 同上
    """合并规则事实与模型结论，产出能过 ``validate_review`` 的 review.json。

    ``security_signals`` / ``evidence_nonce`` 是 WP-04 的留痕：给了才写进 review.json（空列表也算没命中，
    不落键），缺省时产出的字段集与加这道闸之前逐键相同——旧报告、旧夹具、前端都不受影响。
    """
    gate = gate or CitationSchemaGate()
    merged = _dedupe(gate.reconcile(rule_findings, model_findings))
    merged.sort(key=_sort_key)
    findings: list[dict[str, Any]] = []
    for index, finding in enumerate(merged, start=1):
        row = {key: value for key, value in finding.items() if not key.startswith("_")}
        row["id"] = f"F{index}"
        row.setdefault("root_cause", {})
        row.setdefault("fix_suggestion", "")
        findings.append(row)
    scope_out = _normalise_scope(scope, it_id, len(findings))
    review = {
        "review_id": review_id or f"rv_{project_id}_{it_id}".replace("-", "_"),
        "project_id": project_id,
        "iteration": it_id,
        "profile": profile,
        "model": _normalise_model(model),
        "scope": scope_out,
        "verdict": verdict_for(findings),
        "score": score_for(findings),
        "findings": findings,
        "cost": {"tokens": int((cost or {}).get("tokens", 0)), "wall_ms": int((cost or {}).get("wall_ms", 0))},
        "limits": {"timeout": bool((limits or {}).get("timeout", False)),
                   "truncated": [str(x) for x in (limits or {}).get("truncated") or []]},
    }
    if created_at:
        review["created_at"] = created_at
    # D-04：这次跑了几条轴，以及降级没有、为什么 —— 报告页与 report.md 都读这一份（不许静默把
    # 「只有规则轴」当成「模型也看过了」）。
    axes_out = _normalise_axes(axes, rule_findings, model_findings)
    model_axis = axes_out[AXES_MODEL]
    review["axes"] = axes_out
    review["degraded"] = bool(model_axis.get("degraded", True)) if degraded is None else bool(degraded)
    review["degraded_reason"] = (str(model_axis.get("reason") or "") if degraded_reason is None
                                 else str(degraded_reason))
    if security_signals:
        review["security_signals"] = [dict(signal) for signal in security_signals]
    if evidence_nonce:
        review["evidence_nonce"] = str(evidence_nonce)
    return validate_review(review)


def _evidence_line(item: Mapping[str, Any]) -> str:
    kind = str(item.get("type") or "evidence")
    place = str(item.get("path") or "")
    loc = str(item.get("loc") or "")
    quote = str(item.get("quote") or "")
    detail = str(item.get("detail") or "")
    cols = item.get("searched_cols")
    head = " · ".join(part for part in (place, loc) if part)
    body = f"「{quote}」" if quote else detail
    if cols:
        body = (body + f"（已查列：{'、'.join(str(c) for c in cols)}）").strip()
    return f"[{kind}] {head}{' — ' if head and body else ''}{body}".strip()


def render_report_md(review: Mapping[str, Any]) -> str:
    """把同一份 review 渲染成 report.md：结论 → 阻断项 → 主要项 → 提示项 → 建议动作。"""
    verdict = str(review.get("verdict") or "pass")
    findings = [f for f in review.get("findings") or [] if isinstance(f, Mapping)]
    scope = review.get("scope") or {}
    model = review.get("model") or {}
    cost = review.get("cost") or {}
    lines: list[str] = [
        f"# 检视报告 · {review.get('project_id')} / {review.get('iteration')}",
        "",
        f"- 结论：{VERDICT_LABEL.get(verdict, verdict)}（{verdict}）",
        f"- 评分：{review.get('score')}",
        f"- 检视档案：{review.get('profile')}（模型 {model.get('id')}）",
        f"- 检视范围：只读挂载 {'、'.join(str(m) for m in scope.get('mounts') or ['<project>'])}"
        f"，账本 {scope.get('ledger_rows', 0)} 行"
        + (f"，会话 {'、'.join(str(s) for s in scope.get('sessions') or [])}" if scope.get("sessions") else ""),
        f"- 成本：{cost.get('tokens', 0)} tokens / {round(float(cost.get('wall_ms') or 0) / 1000, 1)} s",
    ]
    # D-04：哪几条轴真的**出了结论**（「只有规则轴」必须写在报告抬头，不能让人以为模型也看过了）。
    # 只认「跑了且没降级」：调用了但失败的那一趟不算模型轴（原因写在下面那行降级里）。
    # beta.29-2：跑了、但一条结论都没给（空 findings → degraded）也不算——抬头要能区分
    # 「模型跑过但没给结论」与「压根没跑」。
    axes = review.get("axes") or {}
    model_axis = axes.get(AXES_MODEL) if isinstance(axes, Mapping) else None
    out = degraded_line(review)
    model_ran = isinstance(model_axis, Mapping) and bool(model_axis.get("ran"))
    model_count = int(model_axis.get("findings") or 0) if isinstance(model_axis, Mapping) else 0
    if model_ran and not out:
        lines.append(f"- 检视轴：规则轴 + 模型轴（{model_count} 条模型结论）")
    elif model_ran:
        lines.append("- 检视轴：规则轴（模型轴跑过，但没有给出可执行结论）")
    else:
        lines.append("- 检视轴：只有规则轴")
    if out:
        lines.append(f"- 降级：{out}")
    covered = coverage_line(review)
    if covered:
        lines.append(f"- 覆盖缺口：{covered}")
    if (review.get("limits") or {}).get("timeout"):
        lines.append("- 限制：本轮检视超时，结论只覆盖已完成的部分")
    truncated = (review.get("limits") or {}).get("truncated") or []
    if truncated:
        lines.append(f"- 限制：{'、'.join(str(t) for t in truncated)} 未纳入本轮检视")
    signals = [s for s in review.get("security_signals") or [] if isinstance(s, Mapping)]
    if signals:
        hits = sum(int(s.get("count") or 0) for s in signals)
        where = sorted({str(s.get("path") or "") for s in signals} - {""})
        lines.append(f"- 安全信号：正文里 {hits} 处注入标记已在入包前转义（{'、'.join(where)}）")
    lines += ["", "## 结论", ""]
    counts = {name: sum(1 for f in findings if f.get("severity") == name) for name in REVIEW_SEVERITIES}
    lines.append(
        f"本轮共 {len(findings)} 条结论：阻断项 {counts['blocker']} 条、主要项 {counts['major']} 条、"
        f"提示项 {counts['minor']} 条；总判定为{VERDICT_LABEL.get(verdict, verdict)}。"
    )
    if not findings:
        lines.append("已完成的检查未发现问题。")
    for severity in REVIEW_SEVERITIES:
        group = [f for f in findings if f.get("severity") == severity]
        lines += ["", f"## {SEVERITY_LABEL[severity]}", ""]
        if not group:
            lines.append("无。")
            continue
        for finding in group:
            lines.append(f"### {finding.get('id')} · {finding.get('axis')} · {SEVERITY_LABEL[severity]}")
            lines.append("")
            lines.append(f"- 结论：{finding.get('claim')}")
            evidence = [e for e in finding.get("evidence") or [] if isinstance(e, Mapping)]
            if evidence:
                lines.append("- 证据：")
                for index, item in enumerate(evidence, start=1):
                    lines.append(f"  {index}. {_evidence_line(item)}")
            root = finding.get("root_cause") or {}
            if root:
                lines.append(f"- 根因：{root.get('checkpoint') or '—'} {root.get('detail') or ''}".rstrip())
            if finding.get("fix_suggestion"):
                lines.append(f"- 建议：{finding.get('fix_suggestion')}")
            lines.append("")
    lines += ["## 建议动作", ""]
    actions: list[str] = []
    for finding in findings:
        fix = str(finding.get("fix_suggestion") or "").strip()
        if fix and fix not in actions:
            actions.append(fix)
    if not actions:
        actions.append("本轮未发现需要整改的问题，按当前版本继续。")
    for action in actions:
        lines.append(f"- {action}")
    lines.append("")
    return "\n".join(lines)


def write_review_files(review: Mapping[str, Any], review_dir: Any, *,
                       review_name: str = "review.json", report_name: str = "report.md") -> tuple[str, str]:
    """把 review.json 与 report.md 落到同一个目录（同一份 review，不重算结论）。"""
    from pathlib import Path

    base = Path(review_dir)
    base.mkdir(parents=True, exist_ok=True)
    payload = dict(review)
    json_path = base / review_name
    md_path = base / report_name
    json_path.write_text(_dumps(payload), encoding="utf-8")
    md_path.write_text(render_report_md(payload), encoding="utf-8")
    return str(json_path), str(md_path)


def _dumps(obj: Any) -> str:
    import json

    return json.dumps(obj, ensure_ascii=False, indent=2) + "\n"


__all__ = [
    "AXES_MODEL", "AXES_RULES", "COVERAGE_NO_INPUTS", "CitationSchemaGate", "DEGRADED_LABEL", "EMPTY_FINDINGS",
    "SEVERITY_LABEL", "VERDICT_LABEL", "build_review", "coverage_line", "degraded_line", "render_report_md",
    "score_for", "write_review_files",
]
