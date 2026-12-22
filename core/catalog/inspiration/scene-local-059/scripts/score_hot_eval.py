#!/usr/bin/env python3
"""Score imported per-sample records; this script never calls a model."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import stat
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

PACKAGE = Path(__file__).resolve().parents[1]
HEX_SHA256 = re.compile(r"^[0-9a-f]{64}$")
ALLOWED_PERMISSION = {"private_authorized", "public_authorized"}


class InputError(ValueError):
    pass


def _object(value: Any, where: str) -> dict:
    if not isinstance(value, dict):
        raise InputError(f"{where} must be an object")
    return value


def _array(value: Any, where: str) -> list:
    if not isinstance(value, list):
        raise InputError(f"{where} must be an array")
    return value


def _text(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InputError(f"{where} must be a non-empty string")
    return value.strip()


def _positive(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise InputError(f"{where} must be a finite positive number")
    return float(value)


def _safe_relative_file(root: Path, value: Any, where: str) -> Path:
    raw = _text(value, where)
    rel = Path(raw)
    if rel.is_absolute() or ".." in rel.parts:
        raise InputError(f"{where} must stay inside the input directory")
    current = root
    for part in rel.parts:
        current = current / part
        try:
            mode = current.lstat().st_mode
        except OSError as exc:
            raise InputError(f"{where} does not exist: {raw}") from exc
        if stat.S_ISLNK(mode):
            raise InputError(f"{where} must not use a symbolic link")
    resolved_root = root.resolve(strict=True)
    resolved = current.resolve(strict=True)
    if not resolved.is_relative_to(resolved_root) or not resolved.is_file():
        raise InputError(f"{where} must be a file inside the input directory")
    return resolved


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _manifest_sha256(tasks: list[dict]) -> str:
    manifest = [{"id": task["id"], "input_sha256": task["input_sha256"]} for task in tasks]
    encoded = json.dumps(manifest, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _verify_reference(root: Path, reference: str, expected_hash: str, where: str) -> str:
    path = _safe_relative_file(root, reference, where)
    if _sha256(path) != expected_hash:
        raise InputError(f"{where} hash mismatch: {reference}")
    return Path(reference).as_posix()


def _validate_bundle(bundle: Any) -> tuple[dict, list, list, list, bool]:
    bundle = _object(bundle, "root")
    if bundle.get("format") != "hot-review-records.v1":
        raise InputError('format must be "hot-review-records.v1"')
    test_only = bundle.get("test_only", False)
    if not isinstance(test_only, bool):
        raise InputError("test_only must be boolean")

    evaluation = _object(bundle.get("evaluation"), "evaluation")
    for key in ("id", "version", "rubric_version"):
        _text(evaluation.get(key), f"evaluation.{key}")
    repeats = evaluation.get("repeats")
    if isinstance(repeats, bool) or not isinstance(repeats, int) or repeats < 1:
        raise InputError("evaluation.repeats must be a positive integer")

    sample_set = _object(evaluation.get("sample_set"), "evaluation.sample_set")
    for key in ("id", "version", "source"):
        _text(sample_set.get(key), f"evaluation.sample_set.{key}")
    sample_hash = _text(sample_set.get("sha256"), "evaluation.sample_set.sha256")
    if not HEX_SHA256.fullmatch(sample_hash):
        raise InputError("evaluation.sample_set.sha256 must be a lowercase SHA-256")
    permission = _text(sample_set.get("permission_status"), "evaluation.sample_set.permission_status")
    if not test_only and permission not in ALLOWED_PERMISSION:
        raise InputError("sample-set permission must be verified before scoring")

    tasks = _array(evaluation.get("tasks"), "evaluation.tasks")
    if not tasks:
        raise InputError("evaluation.tasks must not be empty")
    task_ids: set[str] = set()
    for index, raw_task in enumerate(tasks):
        task = _object(raw_task, f"evaluation.tasks[{index}]")
        task_id = _text(task.get("id"), f"evaluation.tasks[{index}].id")
        if task_id in task_ids:
            raise InputError(f"duplicate task id: {task_id}")
        task_ids.add(task_id)
        _text(task.get("input_ref"), f"task {task_id}.input_ref")
        task_input_hash = _text(task.get("input_sha256"), f"task {task_id}.input_sha256")
        if not HEX_SHA256.fullmatch(task_input_hash):
            raise InputError(f"task {task_id}.input_sha256 must be a lowercase SHA-256")
        _positive(task.get("weight"), f"task {task_id}.weight")
        checks = _array(task.get("objective_checks", []), f"task {task_id}.objective_checks")
        rubric = _array(task.get("rubric", []), f"task {task_id}.rubric")
        if not checks and not rubric:
            raise InputError(f"task {task_id} needs an objective check or rubric")
        check_ids: set[str] = set()
        for check_index, raw_check in enumerate(checks):
            check = _object(raw_check, f"task {task_id}.objective_checks[{check_index}]")
            check_id = _text(check.get("id"), "objective check id")
            if check_id in check_ids:
                raise InputError(f"duplicate objective check id in task {task_id}: {check_id}")
            check_ids.add(check_id)
            _text(check.get("path"), f"objective check {check_id}.path")
            _positive(check.get("weight"), f"objective check {check_id}.weight")
            op = check.get("op")
            if not isinstance(op, str) or op not in {"equals", "required", "type"}:
                raise InputError(f"objective check {check_id} has unsupported op")
            expected_type = check.get("expected_type")
            if op == "type" and (not isinstance(expected_type, str) or expected_type not in {"object", "array", "string", "number", "integer", "boolean", "null"}):
                raise InputError(f"objective check {check_id} has unsupported expected_type")
            if op == "equals" and "expected" not in check:
                raise InputError(f"objective check {check_id} is missing expected")
        rubric_ids: set[str] = set()
        for rubric_index, raw_criterion in enumerate(rubric):
            criterion = _object(raw_criterion, f"task {task_id}.rubric[{rubric_index}]")
            criterion_id = _text(criterion.get("id"), "rubric criterion id")
            if criterion_id in rubric_ids or criterion_id in check_ids:
                raise InputError(f"duplicate score item id in task {task_id}: {criterion_id}")
            rubric_ids.add(criterion_id)
            _positive(criterion.get("weight"), f"rubric criterion {criterion_id}.weight")
            _positive(criterion.get("max_score"), f"rubric criterion {criterion_id}.max_score")
    if sample_hash != _manifest_sha256(tasks):
        raise InputError("sample-set SHA-256 does not match the ordered task/input manifest")

    models = _array(bundle.get("models"), "models")
    if not models:
        raise InputError("models must not be empty")
    model_ids: set[str] = set()
    for index, raw_model in enumerate(models):
        model = _object(raw_model, f"models[{index}]")
        model_id = _text(model.get("id"), f"models[{index}].id")
        if model_id in model_ids:
            raise InputError(f"duplicate model id: {model_id}")
        model_ids.add(model_id)
        _text(model.get("version"), f"model {model_id}.version")
        _text(model.get("route"), f"model {model_id}.route")
        _text(model.get("prompt_version"), f"model {model_id}.prompt_version")
        for ref_key, hash_key in (("prompt_ref", "prompt_sha256"), ("config_ref", "config_sha256")):
            _text(model.get(ref_key), f"model {model_id}.{ref_key}")
            model_hash = _text(model.get(hash_key), f"model {model_id}.{hash_key}")
            if not HEX_SHA256.fullmatch(model_hash):
                raise InputError(f"model {model_id}.{hash_key} must be a lowercase SHA-256")

    runs = _array(bundle.get("runs"), "runs")
    run_ids: set[str] = set()
    run_keys: set[tuple[str, int]] = set()
    for index, raw_run in enumerate(runs):
        run = _object(raw_run, f"runs[{index}]")
        run_id = _text(run.get("run_id"), f"runs[{index}].run_id")
        if run_id in run_ids:
            raise InputError(f"duplicate run_id: {run_id}")
        run_ids.add(run_id)
        model_id = _text(run.get("model_id"), f"run {run_id}.model_id")
        if model_id not in model_ids:
            raise InputError(f"run {run_id} references an unknown model")
        repeat = run.get("repeat")
        if isinstance(repeat, bool) or not isinstance(repeat, int) or not 1 <= repeat <= repeats:
            raise InputError(f"run {run_id}.repeat is outside the frozen repeat count")
        key = (model_id, repeat)
        if key in run_keys:
            raise InputError(f"duplicate run for model/repeat: {model_id}/{repeat}")
        run_keys.add(key)
        run_status = run.get("status")
        if not isinstance(run_status, str) or run_status not in {"complete", "failed"}:
            raise InputError(f"run {run_id}.status must be complete or failed")
        _text(run.get("started_at"), f"run {run_id}.started_at")
        if run.get("status") == "complete":
            _text(run.get("finished_at"), f"run {run_id}.finished_at")
        _array(run.get("task_results", []), f"run {run_id}.task_results")
    independent = evaluation.get("independent_expected_results", False)
    if not isinstance(independent, bool):
        raise InputError("evaluation.independent_expected_results must be boolean")
    return evaluation, tasks, models, runs, test_only


def _pointer(value: Any, pointer: str) -> tuple[bool, Any]:
    if pointer == "":
        return True, value
    if not pointer.startswith("/"):
        raise InputError("JSON Pointer path must be empty or start with '/'")
    current = value
    for raw_token in pointer[1:].split("/"):
        if re.search(r"~(?![01])", raw_token):
            raise InputError(f"invalid JSON Pointer escape: {pointer}")
        token = raw_token.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict) and token in current:
            current = current[token]
        elif isinstance(current, list) and token.isdigit() and (token == "0" or not token.startswith("0")):
            index = int(token)
            if index >= len(current):
                return False, None
            current = current[index]
        else:
            return False, None
    return True, current


def _type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    if isinstance(value, str):
        return "string"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    return "unknown"


def _json_equal(left: Any, right: Any) -> bool:
    """Compare JSON values recursively, keeping booleans distinct from numbers."""
    if type(left) in (int, float) and type(right) in (int, float):
        return left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_json_equal(left[key], right[key]) for key in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(_json_equal(a, b) for a, b in zip(left, right))
    return (left is None or isinstance(left, (str, bool))) and left == right


def _objective_scores(checks: list, output: Any) -> tuple[list[dict], list[dict]]:
    results, score_items = [], []
    for check in checks:
        found, actual = _pointer(output, check["path"])
        op = check["op"]
        if op == "required":
            passed = found
        elif op == "equals":
            passed = found and _json_equal(actual, check["expected"])
        else:
            actual_type = _type_name(actual) if found else "missing"
            expected_type = check["expected_type"]
            passed = found and (actual_type == expected_type or (expected_type == "number" and actual_type == "integer"))
        weight = float(check["weight"])
        score_items.append((weight, 1.0 if passed else 0.0))
        results.append({"id": check["id"], "passed": bool(passed), "weight": weight})
    return results, score_items


def _human_scores(rubric: list, supplied: Any, where: str) -> tuple[list[dict], list[dict]]:
    supplied_rows = _array(supplied, where)
    by_id: dict[str, dict] = {}
    for row_index, raw in enumerate(supplied_rows):
        row = _object(raw, f"{where}[{row_index}]")
        row_id = _text(row.get("id"), f"{where}[{row_index}].id")
        if row_id in by_id:
            raise InputError(f"duplicate human score {row_id} in {where}")
        by_id[row_id] = row
    expected = {criterion["id"] for criterion in rubric}
    if set(by_id) != expected:
        raise InputError(f"{where} must contain each frozen rubric item exactly once")
    details, score_items = [], []
    for criterion in rubric:
        row = by_id[criterion["id"]]
        score = row.get("score")
        maximum = float(criterion["max_score"])
        if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(score) or not 0 <= score <= maximum:
            raise InputError(f"human score {criterion['id']} must be between zero and {maximum:g}")
        reason = _text(row.get("reason"), f"human score {criterion['id']}.reason")
        weight = float(criterion["weight"])
        score_items.append((weight, float(score) / maximum))
        details.append({"id": criterion["id"], "score": float(score), "max_score": maximum, "weight": weight, "reason": reason})
    return details, score_items


def _load_output(result: dict, input_root: Path) -> Any:
    has_inline = "output" in result
    has_path = "output_path" in result
    if has_inline == has_path:
        raise InputError("complete task result needs exactly one of output or output_path")
    if has_inline:
        return result["output"]
    path = _safe_relative_file(input_root, result["output_path"], "output_path")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise InputError(f"output_path is not readable JSON: {result['output_path']}") from exc


def _evidence(result: dict, input_root: Path) -> list[dict]:
    refs = _array(result.get("evidence", []), "task result evidence")
    checked = []
    for index, raw in enumerate(refs):
        ref = _object(raw, f"evidence[{index}]")
        path = _safe_relative_file(input_root, ref.get("path"), f"evidence[{index}].path")
        expected_hash = _text(ref.get("sha256"), f"evidence[{index}].sha256")
        if not HEX_SHA256.fullmatch(expected_hash):
            raise InputError(f"evidence[{index}].sha256 must be a lowercase SHA-256")
        actual_hash = _sha256(path)
        if actual_hash != expected_hash:
            raise InputError(f"evidence hash mismatch: {ref['path']}")
        checked.append({"path": Path(ref["path"]).as_posix(), "sha256": actual_hash})
    return checked


def score_bundle(bundle: Any, input_root: Path) -> dict:
    evaluation, tasks, models, runs, test_only = _validate_bundle(bundle)
    tasks_by_id = {task["id"]: task for task in tasks}
    runs_by_key = {(run["model_id"], run["repeat"]): run for run in runs}
    verified_task_inputs = {task["id"]: _verify_reference(input_root, task["input_ref"], task["input_sha256"], f"task {task['id']} input") for task in tasks}
    verified_model_refs = {
        model["id"]: {key: _verify_reference(input_root, model[ref_key], model[hash_key], f"model {model['id']} {ref_key}")
                      for key, ref_key, hash_key in (("prompt_ref", "prompt_ref", "prompt_sha256"), ("config_ref", "config_ref", "config_sha256"))}
        for model in models
    }
    model_reports = []

    for model in models:
        planned_max = evaluation["repeats"] * sum(float(task["weight"]) * 100 for task in tasks)
        earned = 0.0
        scored_max = 0.0
        complete_count = failed_count = missing_count = invalid_count = 0
        task_totals: dict[str, list[float]] = defaultdict(list)
        repeat_scores: list[float] = []
        records = []
        for repeat in range(1, evaluation["repeats"] + 1):
            run = runs_by_key.get((model["id"], repeat))
            repeat_earned = 0.0
            repeat_max = sum(float(task["weight"]) * 100 for task in tasks)
            results_by_task: dict[str, dict] = {}
            if run:
                for raw_result in run.get("task_results", []):
                    row = _object(raw_result, f"run {run['run_id']} task_result")
                    task_id = _text(row.get("task_id"), "task_result.task_id")
                    if task_id not in tasks_by_id:
                        raise InputError(f"run {run['run_id']} references unknown task {task_id}")
                    if task_id in results_by_task:
                        raise InputError(f"duplicate task result in run {run['run_id']}: {task_id}")
                    status = row.get("status")
                    if not isinstance(status, str) or status not in {"complete", "failed", "missing"}:
                        raise InputError(f"task result {task_id} has invalid status")
                    results_by_task[task_id] = row

            for task in tasks:
                task_id = task["id"]
                row = results_by_task.get(task_id)
                status = "failed" if run and run["status"] == "failed" else ("missing" if not run or row is None else row["status"])
                detail: dict = {"model_id": model["id"], "repeat": repeat, "task_id": task_id, "status": status,
                                "input_ref": verified_task_inputs[task_id], "input_sha256": task["input_sha256"], "score_percent": None}
                if row is not None:
                    detail["output_ref"] = row.get("output_path") or (f"run:{run['run_id']}#task:{task_id}" if "output" in row else None)
                if status == "missing":
                    missing_count += 1
                    records.append(detail)
                    continue
                if status == "failed":
                    failed_count += 1
                    failure_row = row if row is not None else run
                    detail["failure"] = str(failure_row.get("failure") or "recorded_failure")[:300]
                    records.append(detail)
                    continue
                try:
                    output = _load_output(row, input_root)
                    objective, objective_items = _objective_scores(task.get("objective_checks", []), output)
                    human, human_items = _human_scores(task.get("rubric", []), row.get("human_scores", []), f"{task_id}.human_scores")
                    evidence = _evidence(row, input_root)
                except InputError as exc:
                    invalid_count += 1
                    detail["status"] = "invalid"
                    detail["error"] = str(exc)
                    records.append(detail)
                    continue
                all_items = objective_items + human_items
                weight_sum = sum(weight for weight, _ in all_items)
                task_percent = 100 * sum(weight * fraction for weight, fraction in all_items) / weight_sum
                weighted_points = float(task["weight"]) * task_percent
                earned += weighted_points
                scored_max += float(task["weight"]) * 100
                repeat_earned += weighted_points
                task_totals[task_id].append(task_percent)
                complete_count += 1
                detail.update({"score_percent": round(task_percent, 4), "objective_checks": objective, "human_scores": human, "evidence": evidence})
                records.append(detail)
            repeat_scores.append(100 * repeat_earned / repeat_max if repeat_max else 0.0)

        task_summary = []
        for task in tasks:
            values = task_totals[task["id"]]
            task_summary.append({"task_id": task["id"], "input_ref": verified_task_inputs[task["id"]], "input_sha256": task["input_sha256"],
                                 "completed_n": len(values), "planned_n": evaluation["repeats"],
                                 "observed_mean_percent": round(sum(values) / len(values), 4) if values else None,
                                 "task_weight": float(task["weight"])})
        total = len(tasks) * evaluation["repeats"]
        model_reports.append({
            "model_id": model["id"], "model_version": model["version"], "route": model["route"],
            "prompt_version": model["prompt_version"], "prompt_ref": verified_model_refs[model["id"]]["prompt_ref"],
            "prompt_sha256": model["prompt_sha256"], "config_ref": verified_model_refs[model["id"]]["config_ref"],
            "config_sha256": model["config_sha256"],
            "counts": {"planned": total, "complete": complete_count, "failed": failed_count, "missing": missing_count, "invalid": invalid_count},
            "planned_denominator": {"earned_weighted_points": round(earned, 4), "possible_weighted_points": round(planned_max, 4),
                                     "score_percent": round(100 * earned / planned_max, 4) if planned_max else None},
            "completed_denominator": {"earned_weighted_points": round(earned, 4), "possible_weighted_points": round(scored_max, 4),
                                       "score_percent": round(100 * earned / scored_max, 4) if scored_max else None},
            "repeat_variation": {"n": len(repeat_scores), "mean_percent": round(sum(repeat_scores) / len(repeat_scores), 4) if repeat_scores else None,
                                 "min_percent": round(min(repeat_scores), 4) if repeat_scores else None,
                                 "max_percent": round(max(repeat_scores), 4) if repeat_scores else None},
            "tasks": task_summary, "records": records,
        })

    permission = evaluation["sample_set"]["permission_status"]
    missing_or_bad = any(report["counts"][key] for report in model_reports for key in ("failed", "missing", "invalid"))
    return {"format": "hot-review-score-report.v1", "evaluation": {"id": evaluation["id"], "version": evaluation["version"],
            "rubric_version": evaluation["rubric_version"], "sample_set": evaluation["sample_set"], "repeats": evaluation["repeats"]},
            "evidence_class": "synthetic_test_only" if test_only else "imported_real_records",
            "score_status": "incomplete_or_invalid" if missing_or_bad else "scored_import",
            "models": model_reports, "limitations": ["This report scores supplied records only; it does not call a model.",
                "A mean over completed samples is not the full planned-set score.", "Cross-model comparisons require identical frozen tasks, samples, routes, and scoring versions."],
            "familiar": {"integrated": False, "run_id": None}, "publish_state": "blocked",
            "release_gates": {"authorized_fixture": permission in ALLOWED_PERMISSION and not test_only,
                              "independent_expected_results": evaluation["independent_expected_results"] and not test_only,
                              "familiar_runner": False, "all_records_valid": not missing_or_bad, "public_release": False}}


def _preflight() -> dict:
    required = [PACKAGE / "skill.yaml", PACKAGE / "SKILL.md", PACKAGE / "references" / "work-contract.md",
                PACKAGE / "references" / "acceptance.md", PACKAGE / "scripts" / "score_hot_eval.py",
                PACKAGE / "assets" / "manifest.json", PACKAGE / "examples" / "demo" / "manifest.json"]
    present = {path.relative_to(PACKAGE).as_posix(): path.is_file() and not path.is_symlink() for path in required}
    blockers = ["未提供可公开且去标识化的实际输入夹具。", "缺少可独立核对的期望结果。",
                "Core/Familiar 共用 runner 尚未接入。", "没有对应真实 Familiar run 的连续录屏，不能制作 GIF。",
                "历史素材及报告的再分发许可未核实。"]
    script = PACKAGE / "scripts" / "score_hot_eval.py"
    try:
        compile(script.read_text(encoding="utf-8"), str(script), "exec")
        method_script_compiled = True
    except (OSError, UnicodeError, SyntaxError) as exc:
        method_script_compiled = False
        blockers.append(f"评分脚本语法检查失败：{exc}")
    return {"format": "hot-review-local-verification.v1", "kind": "package_preflight_not_model_run",
            "package_id": "scene-local-059", "package_files_present": present,
            "method_script_compiled": method_script_compiled, "authorized_fixture": False, "independent_expected_results": False,
            "familiar_runner": False, "familiar_run_id": None, "model_calls": 0, "publish_state": "blocked",
            "run_demo_enabled": False, "show_demo_enabled": False, "gif": None, "blockers": blockers}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Score imported model-evaluation records without calling models.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--input", type=Path, help="Path to a hot-review-records.v1 JSON file")
    mode.add_argument("--preflight", action="store_true", help="Record package readiness without an evaluation run")
    parser.add_argument("--output", required=True, type=Path, help="Private JSON report path")
    args = parser.parse_args(argv)
    try:
        if args.preflight:
            report = _preflight()
        else:
            if args.input.is_symlink():
                raise InputError("input must be a regular non-symlink file")
            input_path = args.input.resolve(strict=True)
            if not input_path.is_file():
                raise InputError("input must be a regular non-symlink file")
            bundle = json.loads(input_path.read_text(encoding="utf-8"))
            report = score_bundle(bundle, input_path.parent)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    except (InputError, OSError, UnicodeError, json.JSONDecodeError) as exc:
        print(f"blocked: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"output": str(args.output), "publish_state": report["publish_state"],
                      "familiar_run_id": report.get("familiar", {}).get("run_id", report.get("familiar_run_id")),
                      "kind": report.get("evidence_class", report.get("kind"))}, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
