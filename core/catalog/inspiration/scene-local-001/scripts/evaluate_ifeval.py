#!/usr/bin/env python3
"""Score keyed IFEval-style JSONL records without calling a model."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

SUPPORTED = {
    "keyword:existence",
    "keyword:frequency",
    "keyword:forbidden_words",
    "length:number_words",
    "length:number_paragraphs",
    "length:nth_paragraph_first_word",
    "content:number_placeholders",
    "content:postscript",
    "format:number_bullet_lists",
    "format:json_format",
    "punctuation:no_comma",
}
RELATIONS = {"less than", "at least"}
RULE_PARAMS = {
    "keyword:existence": {"keywords"},
    "keyword:frequency": {"keyword", "frequency", "relation"},
    "keyword:forbidden_words": {"forbidden_words"},
    "length:number_words": {"num_words", "relation"},
    "length:number_paragraphs": {"num_paragraphs"},
    "length:nth_paragraph_first_word": {"num_paragraphs", "nth_paragraph", "first_word"},
    "content:number_placeholders": {"num_placeholders"},
    "content:postscript": {"postscript_marker"},
    "format:number_bullet_lists": {"num_bullets"},
    "format:json_format": set(),
    "punctuation:no_comma": set(),
}


class InputError(ValueError):
    pass


def _key_token(value: Any, where: str) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise InputError(f"{where}: key must be a string or integer")
    if isinstance(value, str) and not value.strip():
        raise InputError(f"{where}: key must not be empty")
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    try:
        with path.open(encoding="utf-8") as stream:
            for line_no, raw in enumerate(stream, 1):
                if not raw.strip():
                    continue
                try:
                    row = json.loads(raw)
                except json.JSONDecodeError as exc:
                    raise InputError(f"{path}:{line_no}: invalid JSON: {exc.msg}") from exc
                if not isinstance(row, dict):
                    raise InputError(f"{path}:{line_no}: each JSONL row must be an object")
                rows.append(row)
    except OSError as exc:
        raise InputError(f"cannot read {path}: {exc}") from exc
    return rows


def _validate_samples(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    if not rows:
        raise InputError("input sample file must contain at least one record")
    samples = []
    by_key = {}
    for index, row in enumerate(rows, 1):
        where = f"input row {index}"
        token = _key_token(row.get("key"), where)
        if token in by_key:
            raise InputError(f"{where}: duplicate input key {row['key']!r}")
        if not isinstance(row.get("prompt"), str):
            raise InputError(f"{where}: prompt must be a string")
        ids = row.get("instruction_id_list")
        kwargs = row.get("kwargs")
        if not isinstance(ids, list) or not ids:
            raise InputError(f"{where}: instruction_id_list must be a non-empty array")
        if not isinstance(kwargs, list) or len(kwargs) != len(ids):
            raise InputError(f"{where}: kwargs must match instruction_id_list length")
        normalized_rules = []
        for rule_index, (instruction_id, params) in enumerate(zip(ids, kwargs), 1):
            rule_where = f"{where} rule {rule_index}"
            if not isinstance(instruction_id, str) or instruction_id not in SUPPORTED:
                raise InputError(f"{rule_where}: unknown or unsupported rule ID {instruction_id!r}")
            if not isinstance(params, dict):
                raise InputError(f"{rule_where}: kwargs entry must be an object")
            _validate_rule(instruction_id, params, rule_where)
            normalized_rules.append({"id": instruction_id, "kwargs": params})
        sample = {"key": row["key"], "prompt": row["prompt"], "rules": normalized_rules}
        samples.append(sample)
        by_key[token] = sample
    return samples, by_key


def _required(params: dict[str, Any], field: str, kind: type, where: str) -> Any:
    value = params.get(field)
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise InputError(f"{where}: kwargs.{field} must be {kind.__name__}")
    return value


def _validate_relation(params: dict[str, Any], field: str, where: str) -> None:
    relation = params.get(field)
    if not isinstance(relation, str) or relation not in RELATIONS:
        raise InputError(f"{where}: kwargs.{field} must be one of {sorted(RELATIONS)}")


def _validate_patterns(values: list[str], where: str) -> None:
    for value in values:
        try:
            re.compile(value)
        except re.error as exc:
            raise InputError(f"{where}: invalid regular expression {value!r}: {exc}") from exc


def _validate_rule(rule_id: str, params: dict[str, Any], where: str) -> None:
    expected = RULE_PARAMS[rule_id]
    missing = expected - params.keys()
    unexpected = params.keys() - expected
    if missing or unexpected:
        raise InputError(f"{where}: kwargs keys mismatch, missing={sorted(missing)}, unexpected={sorted(unexpected)}")
    if rule_id == "keyword:existence":
        values = _required(params, "keywords", list, where)
        if not values or any(not isinstance(item, str) or not item for item in values):
            raise InputError(f"{where}: kwargs.keywords must contain non-empty strings")
        _validate_patterns(values, where)
    elif rule_id == "keyword:frequency":
        keyword = _required(params, "keyword", str, where)
        if not keyword.strip():
            raise InputError(f"{where}: kwargs.keyword must not be empty")
        _validate_patterns([keyword], where)
        count = _required(params, "frequency", int, where)
        if count < 0:
            raise InputError(f"{where}: kwargs.frequency must be non-negative")
        _validate_relation(params, "relation", where)
    elif rule_id == "keyword:forbidden_words":
        values = _required(params, "forbidden_words", list, where)
        if any(not isinstance(item, str) or not item for item in values):
            raise InputError(f"{where}: kwargs.forbidden_words must contain non-empty strings")
        _validate_patterns(values, where)
    elif rule_id == "length:number_words":
        count = _required(params, "num_words", int, where)
        if count < 0:
            raise InputError(f"{where}: kwargs.num_words must be non-negative")
        _validate_relation(params, "relation", where)
    elif rule_id == "length:number_paragraphs":
        count = _required(params, "num_paragraphs", int, where)
        if count < 0:
            raise InputError(f"{where}: kwargs.num_paragraphs must be non-negative")
    elif rule_id == "length:nth_paragraph_first_word":
        count = _required(params, "num_paragraphs", int, where)
        nth = _required(params, "nth_paragraph", int, where)
        first_word = _required(params, "first_word", str, where)
        if count < 1 or nth < 1 or nth > count or not first_word:
            raise InputError(f"{where}: paragraph indexes are one-based and must fit num_paragraphs")
    elif rule_id == "content:number_placeholders":
        count = _required(params, "num_placeholders", int, where)
        if count < 0:
            raise InputError(f"{where}: kwargs.num_placeholders must be non-negative")
    elif rule_id == "content:postscript":
        marker = _required(params, "postscript_marker", str, where)
        if not marker.strip():
            raise InputError(f"{where}: kwargs.postscript_marker must not be empty")
        if marker.strip().upper() not in {"P.P.S", "P.S."}:
            _validate_patterns([r"\s*" + marker.strip().lower() + r".*$"], where)
    elif rule_id == "format:number_bullet_lists":
        count = _required(params, "num_bullets", int, where)
        if count < 0:
            raise InputError(f"{where}: kwargs.num_bullets must be non-negative")
    elif rule_id == "format:json_format" or rule_id == "punctuation:no_comma":
        if params:
            raise InputError(f"{where}: this rule takes no kwargs")


def _paragraphs(text: str) -> list[str]:
    return text.split(chr(10) * 2)


def _markdown_paragraph_count(text: str) -> tuple[int, bool]:
    paragraphs = text.split("***")
    for index in range(len(paragraphs) - 1):
        if paragraphs[index] and paragraphs[index][-1].isspace():
            paragraphs[index] = paragraphs[index][:-1]
        if paragraphs[index + 1] and paragraphs[index + 1][0].isspace():
            paragraphs[index + 1] = paragraphs[index + 1][1:]
    count = len(paragraphs)
    for index, paragraph in enumerate(paragraphs):
        if not paragraph.strip():
            if index == 0 or index == len(paragraphs) - 1:
                count -= 1
            else:
                return count, False
    return count, True


def _relation(actual: int, expected: int, relation: str) -> bool:
    return actual < expected if relation == "less than" else actual >= expected


def _check(rule_id: str, params: dict[str, Any], answer: str) -> tuple[bool, str]:
    if rule_id == "keyword:existence":
        missing = [word for word in params["keywords"] if not re.search(word, answer, re.IGNORECASE)]
        return not missing, "all required keywords found" if not missing else f"missing keywords: {missing}"
    if rule_id == "keyword:frequency":
        count = len(re.findall(params["keyword"].strip(), answer, re.IGNORECASE))
        passed = _relation(count, params["frequency"], params["relation"])
        return passed, f"found {count} occurrences; expected {params['relation']} {params['frequency']}"
    if rule_id == "keyword:forbidden_words":
        found = [word for word in params["forbidden_words"] if re.search(r"\b" + word + r"\b", answer, re.IGNORECASE)]
        return not found, "no forbidden words found" if not found else f"found forbidden words: {found}"
    if rule_id == "length:number_words":
        count = len(re.findall(r"\w+", answer, re.UNICODE))
        passed = _relation(count, params["num_words"], params["relation"])
        return passed, f"counted {count} words; expected {params['relation']} {params['num_words']}"
    if rule_id == "length:number_paragraphs":
        count, valid = _markdown_paragraph_count(answer)
        passed = valid and count == params["num_paragraphs"]
        return passed, f"counted {count} paragraphs; expected exactly {params['num_paragraphs']}"
    if rule_id == "length:nth_paragraph_first_word":
        paragraphs = _paragraphs(answer)
        index = params["nth_paragraph"] - 1
        count = len(paragraphs)
        for paragraph in paragraphs:
            if not paragraph.strip():
                count -= 1
        passed = index < count
        actual = ""
        if passed:
            paragraph = paragraphs[index].strip()
            if not paragraph:
                passed = False
            else:
                word = paragraph.split()[0].lstrip("'").lstrip('"')
                for character in word:
                    if character in {".", ",", "?", "!", "'", '"'}:
                        break
                    actual += character.lower()
                passed = count == params["num_paragraphs"] and actual == params["first_word"]
        return passed, f"paragraph count {count}; first word at {params['nth_paragraph']} is {actual!r}"
    if rule_id == "content:number_placeholders":
        count = len(re.findall(r"\[.*?\]", answer))
        passed = count >= params["num_placeholders"]
        return passed, f"found {count} bracketed placeholders; minimum {params['num_placeholders']}"
    if rule_id == "content:postscript":
        marker = params["postscript_marker"].strip()
        if marker.upper() == "P.P.S":
            pattern = r"\s*p\.\s?p\.\s?s.*$"
        elif marker.upper() == "P.S.":
            pattern = r"\s*p\.\s?s\..*$"
        else:
            pattern = r"\s*" + marker.lower() + r".*$"
        passed = bool(re.search(pattern, answer.lower(), re.MULTILINE))
        return passed, f"postscript marker {params['postscript_marker']!r} {'found' if passed else 'not found'}"
    if rule_id == "format:number_bullet_lists":
        count = len(re.findall(r"^\s*\*[^\*].*$", answer, re.MULTILINE)) + len(re.findall(r"^\s*-.*$", answer, re.MULTILINE))
        passed = count == params["num_bullets"]
        return passed, f"found {count} bullet points; expected exactly {params['num_bullets']}"
    if rule_id == "format:json_format":
        value = answer.strip()
        value = re.sub(r"^```(?:json)?\s*|\s*```$", "", value, flags=re.IGNORECASE).strip()
        try:
            json.loads(value)
            return True, "response parses as JSON"
        except json.JSONDecodeError as exc:
            return False, f"invalid JSON at line {exc.lineno}, column {exc.colno}"
    if rule_id == "punctuation:no_comma":
        passed = "," not in answer
        return passed, "no comma found" if passed else "comma found"
    raise InputError(f"unsupported rule ID {rule_id!r}")


def evaluate(input_rows: list[dict[str, Any]], response_rows: list[dict[str, Any]], evaluation: dict[str, Any] | None = None) -> dict[str, Any]:
    samples, by_key = _validate_samples(input_rows)
    responses = {}
    for index, row in enumerate(response_rows, 1):
        where = f"response row {index}"
        token = _key_token(row.get("key"), where)
        if token in responses:
            raise InputError(f"{where}: duplicate response key {row['key']!r}")
        if token not in by_key:
            raise InputError(f"{where}: response key {row['key']!r} has no input sample")
        if not isinstance(row.get("response"), str):
            raise InputError(f"{where}: response must be a string")
        responses[token] = row["response"]

    sample_results = []
    rule_totals: Counter[str] = Counter()
    rule_passes: Counter[str] = Counter()
    strict_pass_count = 0
    for sample in samples:
        token = _key_token(sample["key"], "sample")
        answer = responses.get(token)
        status = "missing_response" if answer is None else "empty_response" if not answer.strip() else "evaluated"
        checks = []
        for rule in sample["rules"]:
            if status != "evaluated":
                passed = False
                detail = "response missing" if status == "missing_response" else "response is empty or whitespace"
            else:
                passed, detail = _check(rule["id"], rule["kwargs"], answer)
            checks.append({"id": rule["id"], "kwargs": rule["kwargs"], "passed": passed, "detail": detail})
            rule_totals[rule["id"]] += 1
            rule_passes[rule["id"]] += int(passed)
        strict_passed = status == "evaluated" and all(check["passed"] for check in checks)
        strict_pass_count += int(strict_passed)
        sample_results.append({
            "key": sample["key"],
            "prompt": sample["prompt"],
            "response": answer,
            "status": status,
            "rule_results": checks,
            "strict_passed": strict_passed,
        })

    sample_count = len(samples)
    check_count = sum(rule_totals.values())
    return {
        "schema": "scene-local-001.report.v1",
        "evaluator_version": "scene-local-001.v1",
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "evaluation": evaluation or {},
        "summary": {
            "sample_count": sample_count,
            "strict_pass_count": strict_pass_count,
            "strict_pass_rate": strict_pass_count / sample_count,
            "strict_denominator": sample_count,
            "instruction_check_count": check_count,
            "instruction_pass_count": sum(rule_passes.values()),
            "instruction_pass_rate": sum(rule_passes.values()) / check_count if check_count else 0.0,
            "missing_response_count": sum(row["status"] == "missing_response" for row in sample_results),
            "empty_response_count": sum(row["status"] == "empty_response" for row in sample_results),
        },
        "rule_summary": {
            rule_id: {"passed": rule_passes[rule_id], "total": total, "rate": rule_passes[rule_id] / total}
            for rule_id, total in sorted(rule_totals.items())
        },
        "sample_results": sample_results,
        "familiar_integrated": False,
        "run_id": None,
        "publish_state": "blocked",
    }


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _self_check() -> dict[str, Any]:
    inputs = [
        {"key": "all-pass", "prompt": "Return the required word.", "instruction_id_list": ["keyword:existence", "punctuation:no_comma"], "kwargs": [{"keywords": ["cedar"]}, {}]},
        {"key": "one-rule-fails", "prompt": "Return both required words.", "instruction_id_list": ["keyword:existence", "punctuation:no_comma"], "kwargs": [{"keywords": ["cedar", "birch"]}, {}]},
        {"key": "missing-answer", "prompt": "Answer.", "instruction_id_list": ["keyword:existence"], "kwargs": [{"keywords": ["maple"]}]},
    ]
    report = evaluate(inputs, [
        {"key": "all-pass", "response": "cedar"},
        {"key": "one-rule-fails", "response": "cedar, birch"},
    ], {"id": "local-algorithm-check", "version": "not-a-demo"})
    checks = {
        "strict_pass_count": report["summary"]["strict_pass_count"] == 1,
        "fixed_denominator": report["summary"]["strict_denominator"] == 3,
        "missing_retained": report["summary"]["missing_response_count"] == 1,
        "no_familiar_run": report["run_id"] is None,
        "blocked": report["publish_state"] == "blocked",
    }
    if not all(checks.values()):
        raise RuntimeError(f"local algorithm self-check failed: {checks}")
    return {
        "kind": "local_algorithm_self_check",
        "is_demo": False,
        "is_model_measurement": False,
        "is_familiar_run": False,
        "familiar_run_id": None,
        "publishable": False,
        "sample_data": "ephemeral in-memory algorithm boundary cases only",
        "checks": checks,
        "report_summary": report["summary"],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path)
    parser.add_argument("--responses", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--evaluation-id")
    parser.add_argument("--evaluation-version")
    parser.add_argument("--self-check", action="store_true")
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.self_check:
            if args.inputs or args.responses or args.output:
                raise InputError("--self-check cannot be combined with evaluation file arguments")
            receipt = _self_check()
            if args.receipt:
                _write_json(args.receipt, receipt)
            print(json.dumps(receipt, ensure_ascii=False, indent=2))
            return 0
        if not args.inputs or not args.responses or not args.output:
            raise InputError("--inputs, --responses, and --output are required")
        if not args.evaluation_id or not args.evaluation_version:
            raise InputError("--evaluation-id and --evaluation-version are required for a scored report")
        input_rows = _read_jsonl(args.inputs)
        response_rows = _read_jsonl(args.responses)
        report = evaluate(input_rows, response_rows, {
            "id": args.evaluation_id,
            "version": args.evaluation_version,
        })
        _write_json(args.output, report)
        print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
        return 0
    except (InputError, OSError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
