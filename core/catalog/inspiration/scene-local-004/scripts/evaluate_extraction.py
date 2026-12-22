# 按独立字段答案、数值单位和原文偏移评分，不调用模型。
# 运行: python3 -I scripts/evaluate_extraction.py --input INPUT.json --output REPORT.json
# 依赖: Python 3.10+ 标准库，输入契约见 references/work-contract.md。
import argparse
import json
import re
import sys
from collections import Counter
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path

NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)")


def number(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError("invalid number")
    if not NUMBER.fullmatch(str(value)):
        raise ValueError("invalid number")
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("invalid number") from None
    if not result.is_finite():
        raise ValueError("nonfinite number")
    return result


def units(field):
    """Only caller-declared, positive factors relative to the canonical unit."""
    canonical = field.get("unit")
    if not isinstance(canonical, str) or not canonical.strip():
        raise ValueError("number field requires unit (use '1' for dimensionless)")
    result = {canonical: Decimal(1)}
    for unit, factor in field.get("unit_factors", {}).items():
        if not isinstance(unit, str) or not unit:
            raise ValueError("invalid unit")
        result[unit] = number(factor)
        if result[unit] <= 0:
            raise ValueError("unit factor must be positive")
    if result[canonical] != 1:
        raise ValueError("canonical unit factor must be 1")
    return result


def validate(data):
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data.get("schema_version") != 1:
        raise ValueError("expected schema_version=1 object")
    samples = data.get("samples")
    if not isinstance(samples, list) or not samples:
        raise ValueError("samples must be nonempty list")
    seen = set()
    for sample in samples:
        sid = sample.get("id")
        if not isinstance(sid, str) or not sid or sid in seen:
            raise ValueError("sample ids must be nonempty and unique")
        seen.add(sid)
        if sample.get("status", "ok") not in ("ok", "failed"):
            raise ValueError("sample status must be ok or failed")
        if not isinstance(sample.get("source"), str):
            raise ValueError("source must be string")
        fields = sample.get("fields")
        if not isinstance(fields, dict) or not fields:
            raise ValueError("fields must be nonempty object")
        if not isinstance(sample.get("prediction", {}), dict):
            raise ValueError("prediction must be object")
        for name, field in fields.items():
            if not name or not isinstance(field, dict):
                raise ValueError("invalid field")
            if field.get("type") not in ("text", "number"):
                raise ValueError("field type must be text or number")
            if field.get("state") not in ("present", "absent", "unknown"):
                raise ValueError("field state must be present, absent or unknown")
            if field["type"] == "number":
                units(field)
            if field["state"] == "present":
                if field["type"] == "number":
                    number(field.get("value"))
                elif not isinstance(field.get("value"), str) or not field["value"]:
                    raise ValueError("present text requires nonempty value")
            elif field.get("value") is not None:
                raise ValueError("absent/unknown reference must not supply value")
    return samples


def evidence(source, item, field):
    """Validate end-exclusive Unicode spans and literal support, not entailment."""
    refs = item.get("citations")
    if not isinstance(refs, list) or not refs:
        return False, "missing_citation", []
    quotes, spans = [], []
    for ref in refs:
        if not isinstance(ref, dict):
            return False, "invalid_citation", []
        start, end = ref.get("start"), ref.get("end")
        if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(source):
            return False, "invalid_span", []
        quote = source[start:end]
        if ref.get("quote") != quote:
            return False, "quote_mismatch", []
        quotes.append(quote)
        spans.append({"start": start, "end": end})
    value = item.get("value")
    if field["type"] == "text":
        supported = isinstance(value, str) and bool(value) and any(value in q for q in quotes)
    else:
        try:
            wanted = number(value)
        except ValueError:
            return False, "invalid_number", spans
        unit = item.get("unit")
        if not isinstance(unit, str) or unit not in units(field):
            return False, "unit_mismatch", spans
        # Require the submitted quantity itself in a cited span. Conversion is
        # performed only against gold, never guessed from nearby unrelated text.
        pattern = re.compile(r"(?<![\w.,+\-])(" + NUMBER.pattern + r")\s*" + re.escape(unit) + r"(?!\w)")
        supported = any(number(m.group(1)) == wanted for q in quotes for m in pattern.finditer(q))
    return supported, "supported" if supported else "unsupported_value", spans


def score_field(source, field, prediction):
    state = field["state"]
    if state == "absent":
        if prediction is None or (isinstance(prediction, dict) and prediction.get("value") is None):
            return "pass", "correct_abstention", []
        return "fail", "fabricated_absent_field", []
    if prediction is None or (isinstance(prediction, dict) and prediction.get("value") is None):
        return ("unknown", "reference_unknown", []) if state == "unknown" else ("fail", "missing_prediction", [])
    if not isinstance(prediction, dict):
        return "fail", "malformed_prediction", []
    ok, reason, spans = evidence(source, prediction, field)
    if not ok:
        return "fail", reason, spans
    if state == "unknown":
        return "unknown", "reference_unknown", spans
    gold = {"value": field["value"], "citations": field.get("citations"), "unit": field.get("unit")}
    valid_gold, _, _ = evidence(source, gold, field)
    if not valid_gold:
        return "unknown", "reference_not_grounded", spans
    if field["type"] == "text":
        matches = prediction["value"] == field["value"]
    else:
        factors = units(field)
        matches = Fraction(number(prediction["value"])) * Fraction(factors[prediction["unit"]]) == Fraction(number(field["value"]))
    return ("pass", "matched", spans) if matches else ("fail", "value_mismatch", spans)


def evaluate(data):
    samples = validate(data)
    rows = []
    sample_counts = Counter()
    for sample in samples:
        sample_counts[sample.get("status", "ok")] += 1
        predictions = sample.get("prediction", {})
        for name in sorted(set(sample["fields"]) | set(predictions)):
            if sample.get("status") == "failed":
                status, reason, spans = "failed", "execution_failed", []
            elif name not in sample["fields"]:
                status, reason, spans = "fail", "undeclared_field", []
            else:
                status, reason, spans = score_field(sample["source"], sample["fields"][name], predictions.get(name))
            rows.append({"sample_id": sample["id"], "field": name, "status": status, "reason": reason, "citations": spans})
    counts = Counter(row["status"] for row in rows)
    scored = counts["pass"] + counts["fail"]
    return {
        "schema_version": 1,
        "summary": {
            "samples_total": len(samples), "samples_failed": sample_counts["failed"],
            "fields_total": len(rows), "fields_pass": counts["pass"], "fields_fail": counts["fail"],
            "fields_unknown": counts["unknown"], "fields_execution_failed": counts["failed"],
            "scored_denominator": scored, "accuracy": counts["pass"] / scored if scored else None,
            "all_fields_pass_rate": counts["pass"] / len(rows),
        },
        "fields": rows,
        "limits": ["Literal grounding plus independent gold comparison, not semantic entailment.",
                   "No model calls, public-fixture validation, or Familiar run is performed."],
    }


def load_json(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result
    return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite JSON number")))


def main():
    parser = argparse.ArgumentParser(description="Local field extraction evaluator")
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    if Path(args.input).resolve() == Path(args.output).resolve():
        parser.error("output must differ from input")
    try:
        report = evaluate(load_json(args.input))
        Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        print("Input/report error: verify JSON contract and file paths. No input content logged.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
