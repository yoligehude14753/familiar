#!/usr/bin/env python3
"""Validate and summarize imported application-evaluation records; never calls a model."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

SCHEMA = "familiar.app-eval-records.v1"
RUN_STATUSES = {"succeeded", "failed", "candidate_not_evaluable", "missing"}
SCORE_STATUSES = {"pass", "fail", "not_scored"}
HUMAN_STATUSES = {"pass", "fail", "pending", "not_required"}


def _nonempty(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _validate_binding(document: dict[str, Any]) -> list[str]:
    issues = []
    if document.get("schema") != SCHEMA:
        issues.append("schema_missing_or_unsupported")
    for key in ("evaluation_id", "recorded_at", "task_version", "scoring_rules_version"):
        if not _nonempty(document.get(key)):
            issues.append(f"{key}_missing")
    target = document.get("target")
    if not isinstance(target, dict) or not all(_nonempty(target.get(k)) for k in ("id", "version")):
        issues.append("target_binding_missing")
    if document.get("fixture_authorization") != "authorized":
        issues.append("fixture_authorization_unconfirmed")
    declared = document.get("declared_metrics")
    if not isinstance(declared, list) or not declared or any(not _nonempty(x) for x in declared):
        issues.append("declared_metrics_missing")
    if not isinstance(document.get("samples"), list) or not document.get("samples"):
        issues.append("samples_missing")
    return issues


def evaluate(document: dict[str, Any]) -> dict[str, Any]:
    """Return a fail-closed report while retaining every declared sample row."""
    binding_issues = _validate_binding(document)
    declared = document.get("declared_metrics")
    declared_metrics = declared if isinstance(declared, list) else []
    samples = document.get("samples")
    samples = samples if isinstance(samples, list) else []
    seen: set[str] = set()
    rows = []
    counts = {"succeeded": 0, "failed": 0, "candidate_not_evaluable": 0, "missing": 0}
    metric_counts: dict[str, dict[str, int]] = {
        name: {"denominator": len(samples), "pass": 0, "fail": 0, "not_scored": 0, "missing": 0}
        for name in declared_metrics if _nonempty(name)
    }
    human_counts = {"pass": 0, "fail": 0, "pending": 0, "not_required": 0, "missing": 0}

    for index, raw_sample in enumerate(samples):
        sample = raw_sample if isinstance(raw_sample, dict) else {}
        sample_id = sample.get("sample_id")
        version = sample.get("input_version")
        if not _nonempty(sample_id):
            sample_id = f"invalid_sample_{index + 1}"
            binding_issues.append(f"sample_id_missing:{index + 1}")
        if sample_id in seen:
            binding_issues.append(f"sample_id_duplicate:{sample_id}")
        seen.add(sample_id)
        if not _nonempty(version):
            binding_issues.append(f"input_version_missing:{sample_id}")
        raw_status = sample.get("status")
        status = raw_status if isinstance(raw_status, str) and raw_status in RUN_STATUSES else "candidate_not_evaluable"
        if status != raw_status:
            binding_issues.append(f"sample_status_invalid:{sample_id}")
        if status in {"failed", "candidate_not_evaluable", "missing"} and not _nonempty(sample.get("error_reason")):
            binding_issues.append(f"error_reason_missing:{sample_id}")
        if status == "succeeded" and not _nonempty(sample.get("request")):
            binding_issues.append(f"request_missing:{sample_id}")
        if status == "succeeded" and not _nonempty(sample.get("response")):
            binding_issues.append(f"response_missing:{sample_id}")
            status = "candidate_not_evaluable"
        evidence = sample.get("evidence_refs")
        if not isinstance(evidence, list) or not evidence or any(not _nonempty(ref) for ref in evidence):
            binding_issues.append(f"evidence_reference_missing:{sample_id}")

        score_rows = sample.get("automatic_scores")
        score_rows = score_rows if isinstance(score_rows, list) else []
        scores_by_metric = {}
        for score in score_rows:
            if not isinstance(score, dict):
                binding_issues.append(f"automatic_score_invalid:{sample_id}")
                continue
            name = score.get("metric")
            if not isinstance(name, str) or name not in metric_counts:
                binding_issues.append(f"undeclared_metric:{sample_id}")
                continue
            score_status = score.get("status")
            if not isinstance(score_status, str) or score_status not in SCORE_STATUSES or not _nonempty(score.get("rule_version")):
                binding_issues.append(f"automatic_score_invalid:{sample_id}:{name}")
                score_status = "not_scored"
            if score_status != "not_scored" and not _nonempty(score.get("evidence_ref")):
                binding_issues.append(f"automatic_score_evidence_missing:{sample_id}:{name}")
            if score_status == "pass" and status != "succeeded":
                binding_issues.append(f"automatic_score_status_conflict:{sample_id}:{name}")
                score_status = "not_scored"
            if name in scores_by_metric:
                binding_issues.append(f"automatic_score_duplicate:{sample_id}:{name}")
            scores_by_metric[name] = {
                "status": score_status,
                "value": score.get("value"),
                "reason": _text(score.get("reason")),
                "rule_version": _text(score.get("rule_version")),
                "evidence_ref": _text(score.get("evidence_ref")),
            }

        for metric, tally in metric_counts.items():
            score = scores_by_metric.get(metric)
            if not score:
                tally["missing"] += 1
                if status == "succeeded":
                    binding_issues.append(f"metric_record_missing:{sample_id}:{metric}")
            else:
                tally[score["status"]] += 1

        human = sample.get("human_adjudication")
        if human is not None and not isinstance(human, dict):
            binding_issues.append(f"human_adjudication_invalid:{sample_id}")
            human = None
        if isinstance(human, dict):
            human_status = human.get("status")
            if not isinstance(human_status, str) or human_status not in HUMAN_STATUSES:
                binding_issues.append(f"human_status_invalid:{sample_id}")
                human_status = "pending"
            if human_status in {"pass", "fail"} and not _nonempty(human.get("rationale")):
                binding_issues.append(f"human_rationale_missing:{sample_id}")
            human_evidence = human.get("evidence_refs")
            if human_status in {"pass", "fail"} and (not isinstance(human_evidence, list) or not human_evidence):
                binding_issues.append(f"human_evidence_missing:{sample_id}")
            human_counts[human_status] += 1
            human = {"status": human_status, "rationale": _text(human.get("rationale")),
                     "evidence_refs": human_evidence if isinstance(human_evidence, list) else []}
        elif status == "succeeded":
            review_required = sample.get("human_review_required")
            if review_required is True:
                human = {"status": "pending", "rationale": None, "evidence_refs": []}
                human_counts["pending"] += 1
            elif review_required is False:
                human = {"status": "not_required", "rationale": None, "evidence_refs": []}
                human_counts["not_required"] += 1
            else:
                human = None
                human_counts["missing"] += 1
                binding_issues.append(f"human_review_requirement_missing:{sample_id}")
        else:
            human = None
            human_counts["not_required"] += 1

        counts[status] += 1
        rows.append({
            "sample_id": sample_id,
            "input_version": _text(version),
            "status": status,
            "request": _text(sample.get("request")),
            "response": _text(sample.get("response")),
            "error_reason": _text(sample.get("error_reason")),
            "automatic_scores": scores_by_metric,
            "human_adjudication": human,
            "evidence_refs": evidence if isinstance(evidence, list) else [],
        })

    if document.get("expected_sample_count") != len(samples):
        binding_issues.append("expected_sample_count_mismatch")
    binding_issues = list(dict.fromkeys(binding_issues))
    status = "blocked" if binding_issues else (
        "complete" if counts["failed"] == 0 and counts["candidate_not_evaluable"] == 0
        and counts["missing"] == 0 and human_counts["pending"] == 0
        and all(not tally["missing"] and not tally["not_scored"] for tally in metric_counts.values())
        else "incomplete"
    )
    return {
        "schema": "familiar.app-eval-report.v1",
        "evaluation_id": _text(document.get("evaluation_id")),
        "recorded_at": _text(document.get("recorded_at")),
        "task_version": _text(document.get("task_version")),
        "scoring_rules_version": _text(document.get("scoring_rules_version")),
        "target": document.get("target") if isinstance(document.get("target"), dict) else None,
        "status": status,
        "sample_counts": {"denominator": len(samples), **counts},
        "metric_counts": metric_counts,
        "human_adjudication_counts": human_counts,
        "binding_issues": binding_issues,
        "samples": rows,
        "execution_kind": "imported_records_only",
        "run_id": None,
        "publish_state": "blocked",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.output.exists() or args.output.is_symlink():
        parser.error("output must be a new non-symlink file")
    try:
        document = json.loads(args.input.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        parser.error(f"cannot read input JSON: {exc}")
    if not isinstance(document, dict):
        parser.error("input root must be a JSON object")
    report = evaluate(document)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"report": str(args.output), "status": report["status"],
                      "samples": report["sample_counts"], "run_id": None,
                      "publish_state": "blocked"}, ensure_ascii=False))
    return 0 if report["status"] == "complete" else 2


if __name__ == "__main__":
    raise SystemExit(main())
