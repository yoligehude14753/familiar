#!/usr/bin/env python3
# Import native benchmark results without running models or evaluators.
# Run: python3 -I gradebook.py --help
# Requires Python 3.11+ and local JSON evidence. Outputs are private local reports.
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
from pathlib import Path
import sys

SCHEMA = "benchmark-gradebook-input.v1"
SCOPES = {"selected_native", "success_only", "partial_selection", "diagnostic"}


def reject_symlink_path(path):
    path = Path(path).absolute()
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError(f"symlink path is not accepted: {path}")


def read_json(path):
    reject_symlink_path(path)
    return json.loads(Path(path).read_text(encoding="utf-8"),
                      parse_constant=lambda x: (_ for _ in ()).throw(ValueError(f"nonfinite JSON: {x}")))


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def pointer(value, ref):
    if not isinstance(ref, str) or (ref and not ref.startswith("/")):
        raise ValueError("expected JSON pointer")
    for part in ref.split("/")[1:]:
        key = part.replace("~1", "/").replace("~0", "~")
        value = value[int(key)] if isinstance(value, list) else value[key]
    return value


def local_path(root, value):
    if not isinstance(value, str) or not value:
        raise ValueError("missing evidence path")
    path = Path(value)
    if not path.is_absolute():
        path = root / path
    # Do not follow links or permit references outside the explicitly supplied root.
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError("symlink evidence is not accepted")
    path = path.resolve()
    if not path.is_relative_to(root):
        raise ValueError("evidence outside --evidence-root")
    return path


def issue(issues, code, detail):
    issues.append({"code": code, "detail": str(detail)})


def count(value):
    return type(value) is int and value >= 0


def ratio_metric(name, data, numerator, denominator, value, scope, unit, path, base=""):
    return {"name": name, "scope": scope, "unit": unit,
            "value": data.get(value), "numerator": data.get(numerator),
            "denominator": data.get(denominator),
            "source": {"path": path, "pointer": base + "/" + value,
                       "numerator_pointer": base + "/" + numerator,
                       "denominator_pointer": base + "/" + denominator}}


def import_history(status, root):
    """Known historical layout is an import format, never an execution dependency."""
    if status.get("schema") != "qwen35-1104-native-per-benchmark-status.v1":
        raise ValueError("unsupported historical status schema")
    result = {"schema": SCHEMA, "model": {"id": None, "route": None},
              "recorded_at": None, "task_version": None, "benchmarks": []}
    for name, raw in status["benchmarks"].items():
        source = raw.get("run_path")
        issues = []
        row = {"id": name, "selected_n": raw.get("canonical_n"),
               "selection": {"version": None, "sha256": None, "path": None},
               "evaluator": {"name": raw.get("native_evaluator"), "revision": None},
               "permission": "unknown", "status": raw.get("status"),
               "reason": raw.get("blocker") or raw.get("status"),
               "counts": {}, "metrics": [], "evidence": [],
               "reported_metric_raw": raw.get("native_metric_raw"),
               "reported_metric_verification": "historical summary only",
               "import_issues": issues}
        for key in ("attempted", "model_success", "null_or_blocked"):
            unit = "unknown"
            if name == "AppWorld":
                unit = "model_calls" if key == "model_success" else "tasks"
            elif name == "MARBLE":
                unit = "complete_sse" if key == "model_success" else "http_requests"
            row["counts"][key] = {"value": raw.get(key), "unit": unit}
        try:
            path = local_path(root, source)
            if path.is_dir():
                candidates = (["BFCL_CATEGORY_RESULT.json"] if name == "BFCL" else
                              ["native_score.json", "native_result.json"])
                path = next((path / p for p in candidates if (path / p).is_file()), path / candidates[0])
            row["evidence"].append({"path": str(path), "sha256": None})
            native = read_json(path)
            row["reported_metric_verification"] = "native file located, individual fields checked separately"
            ref = str(path)
            if name == "IFEval":
                result["model"]["id"] = native.get("model")
                row["evaluator"]["revision"] = native.get("evaluator", {}).get("revision")
                pairs = {"canonical_n": "requested", "model_success": "success", "null_or_blocked": "failed"}
                for old, new in pairs.items():
                    if raw.get(old) != native.get(new):
                        issue(issues, "summary_conflict", f"{old} differs from native {new}")
                for mode in ("strict", "loose"):
                    for kind in ("prompt", "instruction"):
                        row["metrics"].append(ratio_metric(
                            f"{mode}_{kind}_accuracy", native.get(mode, {}), f"{kind}_correct",
                            f"{kind}_total", f"{kind}_accuracy", "success_only", kind,
                            ref, "/" + mode))
                    if raw.get("native_metric_raw", {}).get(mode) != {
                            k: v for k, v in native.get(mode, {}).items() if k != "official_output"}:
                        issue(issues, "summary_conflict", f"{mode} metrics differ from native result")
                for key in ("requested", "success", "failed"):
                    row["counts"][key] = {"value": native.get(key), "unit": "tasks"}
                row["reason"] = native.get("failure_scoring")
            elif name in {"RuleTaker", "LongMemEval"}:
                if raw.get("canonical_n") != native.get("requested_N"):
                    issue(issues, "summary_conflict", "selected count differs from requested_N")
                if name == "RuleTaker":
                    for summary_key, native_key in (("model_success", "complete_N"),
                                                    ("null_or_blocked", "transport_failed_N")):
                        if raw.get(summary_key) != native.get(native_key):
                            issue(issues, "summary_conflict", f"{summary_key} differs from {native_key}")
                row["metrics"].append({"name": "native_metric", "value": native.get("metric"),
                    "scope": "selected_native", "unit": "tasks", "numerator": None, "denominator": None,
                    "source": {"path": ref, "pointer": "/metric"}})
                diag = ("completed_subset_diagnostic" if name == "RuleTaker" else
                        "non_native_completed_judge_subset_diagnostic")
                row["metrics"].append(ratio_metric("completed_subset_accuracy", native.get(diag, {}),
                    "correct", "total", "accuracy", "diagnostic", "tasks", ref, "/" + diag))
                if raw.get("native_metric_raw") != native.get("metric"):
                    issue(issues, "summary_conflict", "summary metric differs from native metric")
                for key in ("requested_N", "complete_N", "transport_failed_N", "admitted_N",
                            "generation_complete_N", "judge_complete_N", "context_blocked_N"):
                    if key in native:
                        row["counts"][key] = {"value": native[key], "unit": "tasks"}
                row["reason"] = native.get("status")
            elif name == "BFCL":
                for category in native.get("selected_categories", []):
                    row["metrics"].append({"name": category["category"], "value": category.get("accuracy"),
                        "scope": "partial_selection", "unit": "tasks", "denominator": category.get("n"),
                        "numerator": None, "note": category.get("metric_note"),
                        "source": {"path": ref, "pointer": "/selected_categories/" +
                                   str(len(row["metrics"])) + "/accuracy",
                                   "denominator_pointer": "/selected_categories/" +
                                   str(len(row["metrics"])) + "/n"}})
                if sum(c["n"] for c in native.get("selected_categories", [])) != row["selected_n"]:
                    issue(issues, "denominator_conflict", "category selection counts do not sum to selected_n")
                overall = native.get("source", {}).get("overall_accuracy")
                row["metrics"].append({"name": "overall_accuracy", "value": overall,
                    "scope": "partial_selection", "unit": "weighted_cross_section", "denominator": None,
                    "numerator": None, "note": native.get("metric_scope"),
                    "source": {"path": ref, "pointer": "/source/overall_accuracy"}})
                if raw.get("native_metric_raw", {}).get("overall_accuracy") != overall:
                    issue(issues, "summary_conflict", "overall differs from structured native explanation")
                row["csv_integrity"] = native.get("csv_integrity")
                issue(issues, "csv_not_independently_reconstructed",
                      "Structured native explanation imported. Ambiguous CSV is not repaired without upstream column-order evidence.")
            elif name == "FalseQA":
                row["reason"] = native.get("reason") or row["reason"]
                row["metrics"].append({"name": "native_score", "value": native.get("score"),
                    "scope": "selected_native", "unit": "tasks", "denominator": None, "numerator": None,
                    "source": {"path": ref, "pointer": "/score"}})
            else:
                # Unknown native layouts remain evidence, not silently promoted summary scores.
                issue(issues, "native_mapping_required", "No reviewed metric field mapping for this native layout")
            if not row["metrics"]:
                issue(issues, "native_mapping_required", "No independently mapped metric")
        except (OSError, ValueError, KeyError, TypeError, StopIteration) as exc:
            issue(issues, "native_evidence_unavailable", exc)
        result["benchmarks"].append(row)
    return result


def validate_metric(metric, row, root, issues):
    problems = []
    def fail(code, detail):
        issue(problems, code, detail)
    if metric.get("scope") not in SCOPES:
        fail("metric_scope_missing", metric.get("name"))
    if not metric.get("unit"):
        fail("metric_unit_missing", metric.get("name"))
    value, num, den = (metric.get(k) for k in ("value", "numerator", "denominator"))
    if value is None and not row.get("reason"):
        fail("null_reason_missing", metric.get("name"))
    if den is not None and (not count(den) or den == 0):
        fail("denominator_invalid", metric.get("name"))
    if num is not None and (not count(num) or not count(den) or num > den):
        fail("numerator_invalid", metric.get("name"))
    if type(value) in (int, float) and num is not None and count(den) and den > 0:
        # Native summaries may round to four decimal places, but cannot change the denominator.
        if not math.isclose(value, num / den, abs_tol=0.000051):
            fail("ratio_conflict", metric.get("name"))
    if value is not None and metric.get("unit") != "weighted_cross_section" and den is None:
        fail("denominator_missing", metric.get("name"))
    if metric.get("scope") == "selected_native" and metric.get("unit") == "tasks" and den is not None:
        if den != row.get("selected_n"):
            fail("denominator_conflict", "selected_native task denominator differs from selected_n")
    if metric.get("scope") == "success_only" and metric.get("unit") == "prompt":
        success = row.get("counts", {}).get("success", {}).get("value")
        if success is not None and success != den:
            fail("denominator_conflict", "success-only prompt denominator differs from success count")
    src = metric.get("source", {})
    try:
        native = read_json(local_path(root, src.get("path")))
        for field, key in (("value", "pointer"), ("numerator", "numerator_pointer"),
                           ("denominator", "denominator_pointer")):
            if metric.get(field) is not None and key not in src:
                fail("metric_binding_missing", f"{metric.get('name')}.{field}")
            if key in src and pointer(native, src[key]) != metric.get(field):
                fail("evidence_conflict", f"{metric.get('name')}.{field}")
        if "pointer" not in src:
            fail("metric_evidence_missing", metric.get("name"))
    except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        fail("metric_evidence_unavailable", exc)
    metric["verification"] = "blocked" if problems else "field_matched"
    issues.extend(problems)


def summarize(document, root):
    if document.get("schema") != SCHEMA:
        raise ValueError("unsupported input schema")
    output = copy.deepcopy(document)
    global_issues = []
    for field in ("recorded_at", "task_version"):
        if not output.get(field):
            issue(global_issues, "version_missing", field)
    for field in ("id", "route"):
        if not output.get("model", {}).get(field):
            issue(global_issues, "model_identity_missing", field)
    rows = output.get("benchmarks")
    if not isinstance(rows, list) or not rows:
        raise ValueError("benchmarks must be a nonempty list")
    ids = [r.get("id") for r in rows]
    if any(not isinstance(i, str) or not i for i in ids) or len(ids) != len(set(ids)):
        raise ValueError("benchmark IDs must be nonempty and unique")
    for row in rows:
        issues = row.pop("import_issues", [])
        if not count(row.get("selected_n")):
            issue(issues, "selection_count_invalid", row.get("selected_n"))
        sel = row.get("selection", {})
        if not sel.get("version") or not sel.get("sha256"):
            issue(issues, "selection_version_missing", "selection version and SHA256 required")
        if not row.get("evaluator", {}).get("name"):
            issue(issues, "evaluator_name_missing", row.get("id"))
        if not row.get("evaluator", {}).get("revision"):
            issue(issues, "evaluator_revision_missing", row.get("id"))
        if row.get("permission") not in {"private-authorized", "public-approved"}:
            issue(issues, "permission_unknown", "local read does not establish redistribution permission")
        if not row.get("status"):
            issue(issues, "native_status_missing", row.get("id"))
        for name, item in row.get("counts", {}).items():
            if item.get("value") is not None and not count(item["value"]):
                issue(issues, "count_invalid", name)
            if item.get("unit") in (None, "unknown"):
                issue(issues, "count_unit_unknown", name)
        references = list(row.get("evidence", []))
        known_paths = {ref.get("path") for ref in references}
        for metric in row.get("metrics", []):
            source_path = metric.get("source", {}).get("path")
            if source_path not in known_paths:
                references.append({"path": source_path, "sha256": None, "role": "metric"})
                known_paths.add(source_path)
        references.append({"path": sel.get("path"), "sha256": sel.get("sha256"), "role": "selection"})
        try:
            selection_data = read_json(local_path(root, sel.get("path")))
            if "count_pointer" not in sel:
                issue(issues, "selection_count_binding_missing", "bind selected_n to an array or native count")
            else:
                selected = pointer(selection_data, sel["count_pointer"])
                observed_n = len(selected) if isinstance(selected, list) else selected
                if not count(observed_n) or observed_n != row.get("selected_n"):
                    issue(issues, "selection_count_conflict", "selection evidence differs from selected_n")
        except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            issue(issues, "selection_unavailable", exc)
        checked = []
        for reference in references:
            record = dict(reference)
            if not record.get("path"):
                record["available"] = False
                record["reason"] = "no source path pinned"
                checked.append(record)
                issue(issues, "evidence_reference_missing", record.get("role", "evidence"))
                continue
            try:
                path = local_path(root, reference.get("path"))
                record["observed_sha256"] = digest(path)
                if not reference.get("sha256"):
                    issue(issues, "evidence_hash_unpinned", str(path))
                elif record["observed_sha256"] != reference["sha256"]:
                    issue(issues, "evidence_hash_conflict", str(path))
                record["available"] = True
            except (OSError, ValueError, TypeError) as exc:
                record["available"] = False
                issue(issues, "evidence_unavailable", exc)
            checked.append(record)
        row["checked_evidence"] = checked
        for metric in row.get("metrics", []):
            validate_metric(metric, row, root, issues)
        if not row.get("metrics"):
            issue(issues, "metrics_unmapped", "summary values retained only as unverified historical claims")
        row["issues"] = issues
        row["validation"] = "blocked" if issues or global_issues else "field_checks_passed"
    output.update({"schema": "benchmark-gradebook-report.v1", "issues": global_issues,
                   "run_id": None, "publish_state": "blocked", "execution_kind": "local_import_only",
                   "new_model_evaluation": "not_run", "familiar_integration": "not_connected"})
    return output


def render(report):
    lines = ["# 模型基准成绩册", "", "仅导入原生结果。未调用模型，未运行评分器，非 Familiar run。",
             "不产生跨基准总分。所有本地输出保持私密，publish_state=blocked。", "",
             "模型与版本：" + json.dumps({k: report.get(k) for k in ("model", "recorded_at", "task_version")}, ensure_ascii=False)]
    for row in report["benchmarks"]:
        lines.extend(["", "## " + row["id"],
                      f"选择范围：{row.get('selected_n')}，仅本次选择，不代表官方全量题库。",
                      "选择版本：" + json.dumps(row.get("selection"), ensure_ascii=False),
                      "评分器：" + json.dumps(row.get("evaluator"), ensure_ascii=False),
                      f"原生状态：{row.get('status')}。核验状态：{row['validation']}。",
                      f"原因：{row.get('reason')}",
                      "计数与独立单位：" + json.dumps(row.get("counts"), ensure_ascii=False)])
        for metric in row.get("metrics", []):
            lines.append("指标：" + json.dumps(metric, ensure_ascii=False))
        if "reported_metric_raw" in row:
            lines.append("历史汇总声明（不是重新评分或复核通过）：" + json.dumps(row["reported_metric_raw"], ensure_ascii=False))
        if row.get("csv_integrity"):
            lines.append("CSV异常说明（来源声明）：" + json.dumps(row["csv_integrity"], ensure_ascii=False))
        lines.append("可回放证据引用与哈希：" + json.dumps(row["checked_evidence"], ensure_ascii=False))
        lines.append("阻塞：" + json.dumps(row["issues"], ensure_ascii=False))
    lines.extend(["", "## 全局缺口", json.dumps(report["issues"], ensure_ascii=False), ""])
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--input", type=Path, help="benchmark-gradebook-input.v1 JSON")
    source.add_argument("--status", type=Path, help="read-only historical status JSON")
    parser.add_argument("--evidence-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="JSON report, existing parent required")
    parser.add_argument("--markdown", type=Path, help="optional private Markdown report")
    args = parser.parse_args(argv)
    try:
        document = read_json(args.input or args.status)
        root = args.evidence_root.resolve(strict=True)
        reject_symlink_path(args.evidence_root)
        if args.status:
            document = import_history(document, root)
        report = summarize(document, root)
        outputs = [p for p in (args.output, args.markdown) if p]
        # Avoid overwriting evidence, including the caller's input manifest.
        protected = {(args.input or args.status).resolve()}
        for row in report["benchmarks"]:
            for ref in row["checked_evidence"]:
                if ref.get("path"):
                    protected.add(local_path(root, ref["path"]))
            for metric in row.get("metrics", []):
                if metric.get("source", {}).get("path"):
                    protected.add(local_path(root, metric["source"]["path"]))
        if len({p.resolve() for p in outputs}) != len(outputs):
            raise ValueError("output paths must be distinct")
        for path in outputs:
            reject_symlink_path(path)
            if path.resolve() in protected:
                raise ValueError("output would overwrite input evidence")
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        if args.markdown:
            args.markdown.write_text(render(report), encoding="utf-8")
        blocked = bool(report["issues"] or any(r["issues"] for r in report["benchmarks"]))
        print(json.dumps({"local_import": "completed", "benchmarks": len(report["benchmarks"]),
                          "validation": "blocked" if blocked else "field_checks_passed",
                          "run_id": None, "publish_state": "blocked"}, ensure_ascii=False))
        return 2 if blocked else 0
    except (OSError, ValueError, TypeError, KeyError, IndexError) as exc:
        print(json.dumps({"error": type(exc).__name__, "detail": str(exc), "run_id": None,
                          "publish_state": "blocked"}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
