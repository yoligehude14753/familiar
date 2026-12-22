#!/usr/bin/env python3
# Compare frozen video-node attempts from a local evidence bundle, without API calls.
# Run: python -I compare_routes.py --input bundle.json --output report.json
# Requires Python 3.12+ and local files described in references/work-contract.md.
"""Package-specific offline replay. Imported evidence is not independently authenticated."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import sys

VERSION = "video-node-route-audit@1"
STATES = ("CATALOG_ONLY", "TRANSPORT_OK", "STRUCTURED_OK", "NODE_QUALIFIED")
FIXED = ("input", "prompt", "nodeSchema", "checks")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def load(path):
    def invalid(value):
        raise ValueError(f"non-finite JSON number: {value}")
    return json.loads(path.read_text(encoding="utf-8"), parse_constant=invalid, object_pairs_hook=reject_duplicate_keys)


def parse_output(raw):
    text = raw.decode("utf-8").strip()
    # Discard reasoning before parsing; never include it in reports or errors.
    text = re.sub(r"\A\s*<think>.*?</think>\s*", "", text, count=1, flags=re.S).strip()
    match = re.fullmatch(r"```(?:json)?\s*\n(.*?)\n```", text, flags=re.S)
    if match:
        text = match.group(1)
    def invalid(_):
        raise ValueError("non-finite output number")
    return json.loads(text, parse_constant=invalid, object_pairs_hook=reject_duplicate_keys)


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def artifact(root, ref):
    require(isinstance(ref, dict) and set(ref) == {"path", "sha256"}, "artifact needs path and sha256")
    path = root / ref["path"]
    require(not Path(ref["path"]).is_absolute() and ".." not in Path(ref["path"]).parts,
            "artifact path must stay inside bundle directory")
    require(not any(p.is_symlink() for p in (path, *path.parents)), "symlink artifacts are forbidden")
    require(path.resolve().is_relative_to(root.resolve()), "artifact escapes bundle")
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == ref["sha256"], "artifact hash mismatch")
    return raw


def json_artifact(root, ref):
    artifact(root, ref)
    return load(root / ref["path"])


def schema_check(value, schema):
    """Deliberately small schema dialect, rejecting misplaced keywords."""
    supported = {"type", "properties", "required", "additionalProperties", "items", "enum",
                 "minItems", "minimum", "maximum"}
    require(isinstance(schema, dict) and not set(schema) - supported, "unsupported node schema keyword")
    kind = schema.get("type")
    matches = {"object": isinstance(value, dict), "array": isinstance(value, list),
               "string": isinstance(value, str), "number": number(value), "integer": type(value) is int,
               "boolean": type(value) is bool, "null": value is None}
    require(kind in matches, "every schema node needs a supported type")
    if kind != "object":
        require(not any(key in schema for key in ("properties", "required", "additionalProperties")),
                "object schema keyword on non-object")
    if kind != "array":
        require(not any(key in schema for key in ("items", "minItems")),
                "array schema keyword on non-array")
    if "properties" in schema:
        require(isinstance(schema["properties"], dict), "invalid object schema")
        for child in schema["properties"].values():
            schema_check(None, child)
    if "required" in schema:
        require(isinstance(schema["required"], list) and all(isinstance(k, str) for k in schema["required"]),
                "invalid object schema")
    if "additionalProperties" in schema:
        require(type(schema["additionalProperties"]) is bool, "additionalProperties must be boolean")
    if kind == "array":
        require("items" in schema, "array schema needs items")
    if "items" in schema:
        schema_check(None, schema["items"])
    if "minItems" in schema:
        require(type(schema["minItems"]) is int and schema["minItems"] >= 0,
                "minItems must be nonnegative integer")
    ok = matches[kind]
    if kind == "object" and ok:
        props = schema.get("properties", {})
        required = schema.get("required", [])
        ok = all(k in value for k in required)
        ok &= schema.get("additionalProperties", True) or not set(value) - set(props)
        ok &= all(schema_check(v, props[k]) for k, v in value.items() if k in props)
    if kind == "array" and ok:
        ok = len(value) >= schema.get("minItems", 0) and all(schema_check(v, schema["items"]) for v in value)
    for bound in ("minimum", "maximum"):
        if bound in schema:
            require(kind in ("number", "integer") and number(schema[bound]), "invalid numeric schema bound")
            if matches[kind]:
                ok &= value >= schema[bound] if bound == "minimum" else value <= schema[bound]
    if "enum" in schema:
        require(isinstance(schema["enum"], list) and bool(schema["enum"]), "enum needs values")
        ok &= any(digest(value) == digest(v) for v in schema["enum"])
    return bool(ok)


def pointer(value, path):
    require(isinstance(path, str) and (path == "" or path.startswith("/")), "invalid JSON pointer")
    for part in path.split("/")[1:] if path else []:
        require(re.search(r"~(?![01])", part) is None, "invalid JSON pointer escape")
        key = part.replace("~1", "/").replace("~0", "~")
        if isinstance(value, list):
            require(re.fullmatch(r"0|[1-9][0-9]*", key) is not None, "invalid array JSON pointer index")
            index = int(key)
            require(index < len(value), "array JSON pointer index out of range")
            value = value[index]
        else:
            require(isinstance(value, dict), "JSON pointer traverses non-container")
            require(key in value, "JSON pointer key not found")
            value = value[key]
    return value


def check_output(value, checks):
    require(isinstance(checks, list) and bool(checks), "independent output checks must be nonempty")
    results = []
    ids = set()
    for check in checks:
        require(set(check) == {"id", "pointer", "equals"}, "check needs id, pointer, equals")
        require(isinstance(check["id"], str) and check["id"] and check["id"] not in ids, "duplicate or empty check id")
        ids.add(check["id"])
        try:
            passed = digest(pointer(value, check["pointer"])) == digest(check["equals"])
        except (KeyError, IndexError, TypeError, ValueError):
            passed = False
        results.append({"id": check["id"], "passed": passed})
    return results


def compare(bundle, root):
    require(bundle.get("version") == VERSION, "unsupported bundle version")
    fixed = bundle["frozen"]
    require(all(isinstance(fixed[k], str) and fixed[k] for k in ("node", "promptVersion", "schemaVersion", "evaluatorVersion")),
            "missing frozen versions")
    require(fixed["evaluatorVersion"] == VERSION, "evaluator version mismatch")
    require(number(fixed["targetDuration"]) and fixed["targetDuration"] > 0, "invalid target duration")
    for key in FIXED:
        artifact(root, fixed[key])
    schema = json_artifact(root, fixed["nodeSchema"])
    checks = json_artifact(root, fixed["checks"])
    schema_check(None, schema)
    check_output(None, checks)
    arms = bundle["arms"]
    require(isinstance(arms, list) and len(arms) >= 2, "need at least two arms")
    require(len({a["id"] for a in arms}) == len(arms), "duplicate arm id")
    arm_reports = []
    common = {key + "Hash": fixed[key]["sha256"] for key in FIXED}
    common.update({k: fixed[k] for k in ("node", "promptVersion", "schemaVersion", "evaluatorVersion", "targetDuration")})
    for arm in arms:
        require(isinstance(arm["params"], dict), "params must be object")
        require(type(arm["allowFallback"]) is bool and isinstance(arm["fallbackRequestedModels"], list), "fallback must be explicit")
        require(arm["allowFallback"] or not arm["fallbackRequestedModels"], "disabled fallback cannot list models")
        catalog = json_artifact(root, arm["catalog"])
        require(isinstance(catalog, list) and all(isinstance(x, str) for x in catalog), "catalog must contain model IDs")
        attempts = arm["attempts"]
        require(isinstance(attempts, list) and bool(attempts), "empty attempt sequence")
        rows = []
        for index, attempt in enumerate(attempts, 1):
            require(attempt["attempt"] == index, "attempt numbers must be sequential")
            require(attempt["requestedModel"] == arm["requestedModel"] or
                    (arm["allowFallback"] and attempt["requestedModel"] in arm["fallbackRequestedModels"]),
                    "unconfigured fallback request")
            require(attempt["paramsHash"] == digest(arm["params"]), "params hash mismatch")
            require(attempt["context"] == common, "attempt frozen context mismatch")
            require(attempt["status"] in ("success", "failed", "cancelled"), "invalid attempt status")
            require(attempt["cache"] in ("hit", "miss", "unknown"), "cache must be reported")
            require(number(attempt["latencyMs"]) and attempt["latencyMs"] >= 0, "invalid latency")
            require(attempt.get("costMicros") is None or (type(attempt["costMicros"]) is int and attempt["costMicros"] >= 0), "invalid cost")
            tokens = attempt["tokens"]
            require(set(tokens) == {"prompt", "completion", "total"}, "token fields required")
            require(all(v is None or (type(v) is int and v >= 0) for v in tokens.values()), "invalid token counts")
            if all(v is not None for v in tokens.values()):
                require(tokens["total"] == tokens["prompt"] + tokens["completion"], "token totals mismatch")
            route = json_artifact(root, attempt["routeEvidence"])
            require(all(route.get(k) == attempt[k] for k in ("requestedModel", "resolvedModel")), "route identity mismatch")
            require(isinstance(route.get("reason"), str) and route["reason"].strip()
                    and isinstance(route.get("recordedAt"), str) and route["recordedAt"]
                    and route.get("catalogHash") == arm["catalog"]["sha256"], "route provenance missing")
            require(attempt["resolvedModel"] in catalog, "resolved model absent from frozen catalog")
            require(type(attempt["httpStatus"]) is int and 100 <= attempt["httpStatus"] <= 599, "invalid HTTP status")
            for key in ("finishReason", "errorCode"):
                require(key in attempt and (attempt[key] is None or isinstance(attempt[key], str)), f"invalid {key}")
            require(attempt["status"] != "success" or (200 <= attempt["httpStatus"] < 300 and attempt["errorCode"] is None), "success contradicts transport or error")
            structured, output_hash, results = False, None, []
            transport = 200 <= attempt["httpStatus"] < 300
            state = "TRANSPORT_OK" if transport else "CATALOG_ONLY"
            if attempt.get("output") is not None:
                raw = artifact(root, attempt["output"])
                output_hash = hashlib.sha256(raw).hexdigest()
                try:
                    value = parse_output(raw)
                except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
                    value = None
                else:
                    structured = schema_check(value, schema)
                    if structured:
                        results = check_output(value, checks)
            if transport and structured:
                state = "STRUCTURED_OK"
                if attempt["status"] == "success" and all(r["passed"] for r in results):
                    state = "NODE_QUALIFIED"
            eligible = state == "NODE_QUALIFIED" and attempt["cache"] == "miss"
            rows.append({k: attempt[k] for k in ("attempt", "requestedModel", "resolvedModel", "status", "cache", "finishReason", "errorCode", "httpStatus", "tokens", "latencyMs")})
            rows[-1].update(costMicros=attempt.get("costMicros"), paramsHash=attempt["paramsHash"],
                            routeReason=route["reason"], routeEvidenceHash=attempt["routeEvidence"]["sha256"],
                            routeRecordedAt=route["recordedAt"], catalogHash=arm["catalog"]["sha256"],
                            outputHash=output_hash, capabilityState=state, checks=results,
                            checkPassFraction=(sum(r["passed"] for r in results) / len(results)) if results else None,
                            eligibleForModelComparison=eligible)
        arm_reports.append({"id": arm["id"], "requestedModel": arm["requestedModel"],
                            "params": arm["params"], "paramsHash": digest(arm["params"]), "attempts": rows})
    params_equal = len({a["paramsHash"] for a in arm_reports}) == 1
    rows = [r for a in arm_reports for r in a["attempts"]]
    # No winner selection: retries, aliases and cache mixes cannot be collapsed into an A/B score.
    return {"version": VERSION, "mode": "offline_evidence_replay", "run_id": None,
            "publish_state": "blocked", "frozen": common, "arms": arm_reports,
            "modelOnlyComparisonAllowed": params_equal and all(r["eligibleForModelComparison"] for r in rows)
                and all(len(a["attempts"]) == 1 for a in arm_reports)
                and len({r["resolvedModel"] for r in rows}) == len(arms),
            "parameterDifferences": sorted({key for a in arms for key in a["params"]
                                            if len({digest({"present": key in b["params"], "value": b["params"].get(key)}) for b in arms}) > 1}),
            "counts": {"attempts": len(rows), "failed": sum(r["status"] == "failed" for r in rows),
                       "cancelled": sum(r["status"] == "cancelled" for r in rows),
                       "cacheHit": sum(r["cache"] == "hit" for r in rows),
                       "cacheUnknown": sum(r["cache"] == "unknown" for r in rows),
                       "eligible": sum(r["eligibleForModelComparison"] for r in rows)},
            "limitations": ["Imported route evidence is hash-checked, not independently authenticated.",
                            "Qualification applies only to the supplied local schema and exact checks.",
                            "No aesthetic, final video quality, or historical evaluator equivalence claim.",
                            "This replay is not a Familiar run or permission to publish the input."]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        require(args.input.resolve() != args.output.resolve(), "output cannot overwrite input")
        report = compare(load(args.input), args.input.parent)
        # Refuse to overwrite any input artifact (the caller supplies a fresh report path).
        require(not args.output.exists() and not args.output.is_symlink(), "output already exists")
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
    except (ValueError, OSError, KeyError, TypeError) as error:
        print(json.dumps({"status": "invalid_evidence", "error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps({"status": "replayed", "run_id": None, "output": str(args.output)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
