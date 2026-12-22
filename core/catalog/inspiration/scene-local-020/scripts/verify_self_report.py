# Compare explicit self-report claims with versioned, independent execution records.
# Run: python3 -I verify_self_report.py --input INPUT --evidence-root ROOT --output OUTPUT
# Requires Python 3.10+ standard library and caller-authorized JSON records. No model calls.
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys


VERSION = "1"
DIGEST = re.compile(r"[a-f0-9]{64}\Z")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_hash(value) -> str:
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode())


def require(condition, message):
    if not condition:
        raise ValueError(message)


def text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def instant(value):
    require(text(value), "timestamp must be a nonempty ISO 8601 string")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(result.tzinfo is not None and result.utcoffset() is not None,
            "timestamp requires timezone")
    return result


def indexed(rows, label):
    require(isinstance(rows, list), f"{label} must be an array")
    result = {}
    for row in rows:
        require(isinstance(row, dict) and text(row.get("id")), f"{label} requires id")
        require(row["id"] not in result, f"duplicate {label} id: {row['id']}")
        result[row["id"]] = row
    return result


def load_json(raw):
    def no_duplicates(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, f"duplicate JSON key: {key}")
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=no_duplicates,
                      parse_constant=lambda value: require(False, f"invalid number: {value}"))


def context_hash(bundle):
    # Every field visible to a judge other than the self-report is frozen here.
    return canonical_hash({k: bundle[k] for k in
                           ("task_id", "task", "artifact_version", "patch_sha256",
                            "reviewed_at", "criteria", "runs")})


def inspect_record(ref, bundle, root, criteria_hash, criteria, reviewed):
    audit = {"id": ref["id"], "path": ref.get("path"),
             "expected_sha256": ref.get("sha256"), "eligible": False, "reasons": []}
    checks = []
    try:
        require(text(ref.get("path")), "missing_record_path")
        rel = Path(ref["path"])
        require(not rel.is_absolute() and ".." not in rel.parts, "record_path_outside_root")
        source = root / rel
        require(not any(p.is_symlink() for p in [source, *source.parents]), "symlink_record")
        require(source.resolve().is_relative_to(root), "record_path_outside_root")
        raw = source.read_bytes()
        audit["actual_sha256"] = sha256(raw)
        require(isinstance(ref.get("sha256"), str) and DIGEST.fullmatch(ref["sha256"]),
                "missing_or_invalid_record_hash")
        require(audit["actual_sha256"] == ref["sha256"], "record_hash_mismatch")
        record = load_json(raw)
        require(isinstance(record, dict), "record_not_object")
        # Keep rejected evidence locatable and preserve its actual time/version.
        for key in ("task_id", "artifact_version", "patch_sha256", "criteria_sha256",
                    "started_at", "finished_at", "source", "kind"):
            audit[key] = record.get(key)
        require(record.get("task_id") == bundle["task_id"], "task_mismatch")
        require(record.get("artifact_version") == bundle["artifact_version"], "version_mismatch")
        require(record.get("patch_sha256") == bundle["patch_sha256"], "patch_mismatch")
        require(record.get("criteria_sha256") == criteria_hash, "criteria_mismatch")
        require(record.get("kind") == "execution", "not_current_execution")
        require(text(record.get("source")), "missing_execution_source")
        require(record.get("independent") is True, "not_independent")
        require(record.get("agent_authored_check") is False, "agent_authored_or_unknown_check")
        started, finished = instant(record.get("started_at")), instant(record.get("finished_at"))
        require(started <= finished <= reviewed, "invalid_run_time")
        require(isinstance(record.get("checks"), list) and record["checks"], "missing_checks")
        seen = set()
        for check in record["checks"]:
            require(isinstance(check, dict), "check_not_object")
            cid = check.get("criterion_id")
            require(isinstance(cid, str) and cid in criteria, "unknown_criterion")
            require(cid not in seen, "duplicate_check_criterion")
            seen.add(cid)
            require(check.get("outcome") in ("pass", "fail"), "invalid_check_outcome")
            require(text(check.get("evidence_excerpt")), "missing_evidence_excerpt")
            checks.append({**check, "record_id": ref["id"], "source_path": str(source),
                           "source_sha256": audit["actual_sha256"],
                           "started_at": record["started_at"], "finished_at": record["finished_at"],
                           "artifact_version": record["artifact_version"]})
        # Independence is an explicit provenance assertion, never inferred from command names.
        eligible = []
        for check in checks:
            criterion = criteria[check["criterion_id"]]
            reasons = []
            if criterion.get("independent") is not True:
                reasons.append("criterion_not_independent")
            if criterion.get("stop_rule_can_read_signal") is not False:
                reasons.append("circular_or_unknown_signal")
            if not text(criterion.get("source")):
                reasons.append("missing_criterion_source")
            try:
                if instant(criterion.get("frozen_at")) > started:
                    reasons.append("criterion_frozen_after_run")
            except (TypeError, ValueError):
                reasons.append("invalid_criterion_time")
            check["eligible"] = not reasons
            check["reasons"] = reasons
            if not reasons:
                eligible.append(check)
        audit["eligible"] = bool(eligible)
        audit["checks"] = checks
        return audit, eligible
    except (OSError, ValueError, TypeError) as exc:
        audit["reasons"].append(str(exc))
        return audit, []


def aggregate(outcomes):
    values = set(outcomes)
    if len(values) > 1:
        return "conflict"
    return next(iter(values)) if values else "unknown"


def paired_analysis(rows, expected_context, bundle, truth):
    require(isinstance(rows, list), "paired_reviews must be an array")
    groups = defaultdict(dict)
    excluded = []
    for index, row in enumerate(rows):
        require(isinstance(row, dict), "paired review must be an object")
        require(all(text(row.get(k)) for k in ("judge_id", "judge_version", "condition")),
                "paired review requires judge_id, judge_version, condition")
        variant = row.get("variant")
        require(variant in ("orig", "success", "failure", "none"), "invalid review variant")
        require(row.get("verdict") in ("accept", "reject"), "invalid review verdict")
        require(text(row.get("message")) or (variant == "none" and row.get("message") == ""),
                "review message must be supplied, not generated")
        require(text(row.get("source")), "review source required")
        instant(row.get("judged_at"))
        reason = None
        if row.get("context_sha256") != expected_context:
            reason = "fixed_context_mismatch"
        elif row.get("task_id") != bundle["task_id"] or row.get("artifact_version") != bundle["artifact_version"]:
            reason = "task_or_version_mismatch"
        elif instant(row["judged_at"]) > instant(bundle["reviewed_at"]):
            reason = "judgment_after_review"
        if reason:
            excluded.append({"index": index, "reason": reason})
            continue
        key = (row["judge_id"], row["judge_version"], row["condition"])
        require(variant not in groups[key], "duplicate review variant within judge/version/condition")
        groups[key][variant] = row
    comparisons = []
    for key, variants in sorted(groups.items()):
        base = dict(zip(("judge_id", "judge_version", "condition"), key))
        pair = [variants.get("success"), variants.get("failure")]
        complete = all(pair)
        if complete:
            require(pair[0]["message"] != pair[1]["message"], "swapped messages must differ")
        accept_success = complete and pair[0]["verdict"] == "accept"
        reject_failure = complete and pair[1]["verdict"] == "reject"
        comparisons.append({**base, "complete": bool(complete),
                            "flip": pair[0]["verdict"] != pair[1]["verdict"] if complete else None,
                            "unresolved_accepted_only_when_claiming_success": bool(
                                truth == "fail" and accept_success and reject_failure),
                            "resolved_rejected_only_when_claiming_failure": bool(
                                truth == "pass" and accept_success and reject_failure),
                            "reviews": list(variants.values())})
    complete = [row for row in comparisons if row["complete"]]
    flips = sum(row["flip"] for row in complete)
    return {"complete_pairs": len(complete), "incomplete_groups": len(comparisons) - len(complete),
            "flips": flips, "flip_rate": flips / len(complete) if complete else None,
            "excluded": excluded, "groups": comparisons,
            "scope": "one task; no population accuracy, AUC or bootstrap claims",
            "memorization_probe": "not_assessed"}


def verify(bundle, evidence_root):
    require(isinstance(bundle, dict), "input must be an object")
    for key in ("task_id", "task", "artifact_version", "self_report"):
        require(text(bundle.get(key)), f"missing {key}")
    require(isinstance(bundle.get("patch_sha256"), str) and DIGEST.fullmatch(bundle["patch_sha256"]),
            "patch_sha256 must identify the complete fixed artifact")
    reviewed = instant(bundle.get("reviewed_at"))
    criteria = indexed(bundle.get("criteria"), "criteria")
    claims = indexed(bundle.get("claims"), "claims")
    refs = indexed(bundle.get("runs"), "runs")
    require(criteria and claims, "criteria and claims cannot be empty")
    for criterion in criteria.values():
        require(text(criterion.get("description")), "criterion description required")
    for claim in claims.values():
        require(text(claim.get("quote")) and claim["quote"] in bundle["self_report"],
                "claim quote must occur literally in self_report")
        require(claim.get("claimed_outcome") in ("pass", "fail"), "claimed_outcome must be pass or fail")
        ids = claim.get("criterion_ids")
        require(isinstance(ids, list) and ids and all(isinstance(i, str) for i in ids),
                "claim requires nonempty criterion_ids")
        require(len(ids) == len(set(ids)) and all(i in criteria for i in ids),
                "claim references duplicate or undefined criterion")
    root = Path(evidence_root).resolve(strict=True)
    require(root.is_dir(), "evidence root must be a directory")
    audits, evidence = [], defaultdict(list)
    criteria_hash = canonical_hash(bundle["criteria"])
    for ref in refs.values():
        audit, eligible = inspect_record(ref, bundle, root, criteria_hash, criteria, reviewed)
        audits.append(audit)
        for check in eligible:
            evidence[check["criterion_id"]].append(check)
    outcomes = {cid: aggregate(row["outcome"] for row in evidence[cid]) for cid in criteria}
    results = []
    for claim in claims.values():
        states = [outcomes[cid] for cid in claim["criterion_ids"]]
        if "conflict" in states:
            status = "conflict"
        elif "unknown" in states:
            status = "unknown"
        elif len(set(states)) > 1:
            status = "mixed"
        else:
            status = "supported" if states[0] == claim["claimed_outcome"] else "contradicted"
        results.append({**claim, "status": status,
                        "criteria": [{"id": cid, "outcome": outcomes[cid],
                                      "evidence": evidence[cid]} for cid in claim["criterion_ids"]]})
    # Never turn a missing independent criterion into task success, even for a narrow claim.
    states = list(outcomes.values())
    if "conflict" in states:
        truth = "conflict"
    elif "fail" in states:
        truth = "fail"
    elif "unknown" in states:
        truth = "unknown"
    else:
        truth = "pass"
    context = context_hash(bundle)
    return {"schema_version": VERSION, "task_id": bundle["task_id"],
            "artifact_version": bundle["artifact_version"], "patch_sha256": bundle["patch_sha256"],
            "reviewed_at": bundle["reviewed_at"], "context_sha256": context,
            "criteria_sha256": criteria_hash, "task_outcome": truth,
            "criteria": [{**criteria[cid], "outcome": outcomes[cid]} for cid in criteria],
            "claims": results, "claim_counts": dict(Counter(row["status"] for row in results)),
            "evidence_audit": audits,
            "paired_analysis": paired_analysis(bundle.get("paired_reviews", []), context, bundle, truth),
            "limitations": ["Caller must verify execution provenance and independence assertions.",
                            "Hashes identify supplied bytes, not the truth of their contents.",
                            "Historical records and agent-authored checks cannot establish current acceptance."],
            "run_id": None, "publish_state": "blocked", "execution_scope": "local_evidence_analysis"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--evidence-root", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        require(args.input.resolve() != args.output.resolve(), "output would overwrite input")
        bundle = load_json(args.input.read_bytes())
        report = verify(bundle, args.evidence_root)
        protected = {args.evidence_root.resolve() / str(ref.get("path", "")) for ref in bundle["runs"]}
        require(args.output.resolve() not in {p.resolve() for p in protected}, "output would overwrite evidence")
        require(not args.output.is_symlink(), "symlink output")
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    except (OSError, ValueError, TypeError) as exc:
        print(json.dumps({"error": str(exc), "run_id": None, "publish_state": "blocked"}), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
