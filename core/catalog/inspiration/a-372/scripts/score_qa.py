#!/usr/bin/env python3
"""Score real per-sample QA responses against independent gold answers and emit familiar.app-eval-records.v1.

Automatic metrics (SQuAD-style normalization): exact_match (pass when the normalized response equals any
normalized gold answer) and token_f1 (max token F1 over gold answers; pass when >= --f1-threshold).
Human adjudication is never decided here: every succeeded sample whose exact_match fails is marked
human_review_required=true and left pending for a person; the script does not call any model.
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import string
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = "familiar.app-eval-records.v1"
RULES_VERSION = "squad-norm-em-f1.v1"
_ARTICLES = re.compile(r"\b(a|an|the)\b")
_PUNCT = set(string.punctuation) | {"‘", "’", "“", "”", "–", "—"}


def normalize(text: str) -> str:
    text = text.lower().replace(" ", " ")
    text = "".join(ch for ch in text if ch not in _PUNCT)
    text = _ARTICLES.sub(" ", text)
    return " ".join(text.split())


def token_f1(prediction: str, gold: str) -> float:
    pred, ref = normalize(prediction).split(), normalize(gold).split()
    if not pred or not ref:
        return float(pred == ref)
    common = collections.Counter(pred) & collections.Counter(ref)
    same = sum(common.values())
    if same == 0:
        return 0.0
    precision, recall = same / len(pred), same / len(ref)
    return 2 * precision * recall / (precision + recall)


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        row = json.loads(line)
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"].strip():
            raise ValueError(f"{path.name}:{number}: each line must be an object with a non-empty string id")
        rows.append(row)
    ids = [r["id"] for r in rows]
    if len(ids) != len(set(ids)):
        raise ValueError(f"{path.name}: duplicate id")
    return rows


def build_records(questions, gold, responses, *, evaluation_id, target_id, target_version,
                  task_version, authorization, f1_threshold, refs) -> dict[str, Any]:
    gold_by_id = {g["id"]: g for g in gold}
    resp_by_id = {r["id"]: r for r in responses}
    samples = []
    for q in questions:
        sid = q["id"]
        request = q.get("question") if isinstance(q.get("question"), str) else None
        if request and isinstance(q.get("context"), str):
            request = f"Context: {q['context']}\nQuestion: {request}"
        answers = gold_by_id.get(sid, {}).get("answers")
        answers = [a for a in answers if isinstance(a, str) and a.strip()] if isinstance(answers, list) else []
        resp = resp_by_id.get(sid)
        row: dict[str, Any] = {
            "sample_id": sid, "input_version": f"{refs['questions_name']}@{refs['questions_sha']}",
            "request": request, "response": None, "error_reason": None, "gold_answers": answers,
            "evidence_refs": [f"{refs['questions_name']}#{sid}", f"{refs['gold_name']}#{sid}"],
            "automatic_scores": [], "human_adjudication": None,
        }
        if resp is None:
            row.update(status="missing", error_reason="no response recorded for this sample id")
        elif resp.get("status", "succeeded") != "succeeded":
            row.update(status="failed", error_reason=str(resp.get("error") or "call failed without reason"))
            row["evidence_refs"].append(f"{refs['responses_name']}#{sid}")
        elif not answers:
            row.update(status="candidate_not_evaluable", response=resp.get("response"),
                       error_reason="no independent gold answer for this sample id")
            row["evidence_refs"].append(f"{refs['responses_name']}#{sid}")
        elif not isinstance(resp.get("response"), str) or not resp["response"].strip():
            row.update(status="candidate_not_evaluable", error_reason="empty response")
            row["evidence_refs"].append(f"{refs['responses_name']}#{sid}")
        else:
            text = resp["response"]
            em = any(normalize(text) == normalize(a) for a in answers)
            f1 = max(token_f1(text, a) for a in answers)
            score_ref = f"{refs['responses_name']}#{sid}"
            row.update(status="succeeded", response=text, human_review_required=not em)
            row["evidence_refs"].append(score_ref)
            row["automatic_scores"] = [
                {"metric": "exact_match", "status": "pass" if em else "fail", "value": int(em),
                 "rule_version": RULES_VERSION, "evidence_ref": score_ref,
                 "reason": "normalized response equals a gold answer" if em else "no normalized gold answer matches"},
                {"metric": "token_f1", "status": "pass" if f1 >= f1_threshold else "fail", "value": round(f1, 4),
                 "rule_version": f"{RULES_VERSION};threshold={f1_threshold}", "evidence_ref": score_ref,
                 "reason": f"max token F1 over {len(answers)} gold answer(s)"},
            ]
        samples.append(row)
    unknown = sorted(set(resp_by_id) - {q["id"] for q in questions})
    return {
        "schema": SCHEMA, "evaluation_id": evaluation_id,
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "task_version": task_version, "scoring_rules_version": RULES_VERSION,
        "target": {"id": target_id, "version": target_version},
        "fixture_authorization": authorization,
        "declared_metrics": ["exact_match", "token_f1"],
        "expected_sample_count": len(questions), "samples": samples,
        "unmatched_response_ids": unknown,
    }


def main() -> int:
    import hashlib
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--questions", required=True, type=Path, help="JSONL: id, question[, context]")
    parser.add_argument("--gold", required=True, type=Path, help="JSONL: id, answers[list]")
    parser.add_argument("--responses", required=True, type=Path,
                        help="JSONL written from real calls: id, response[, status=succeeded|failed, error]")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--target-id", required=True)
    parser.add_argument("--target-version", required=True)
    parser.add_argument("--evaluation-id", required=True)
    parser.add_argument("--task-version", default="open-domain-short-answer.v1")
    parser.add_argument("--fixture-authorization", choices=("authorized", "unknown"), default="unknown")
    parser.add_argument("--f1-threshold", type=float, default=0.5)
    args = parser.parse_args()
    if args.output.exists() or args.output.is_symlink():
        parser.error("output must be a new non-symlink file")
    try:
        questions, gold, responses = (read_jsonl(p) for p in (args.questions, args.gold, args.responses))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    refs = {"questions_name": args.questions.name, "gold_name": args.gold.name,
            "responses_name": args.responses.name,
            "questions_sha": hashlib.sha256(args.questions.read_bytes()).hexdigest()[:12]}
    doc = build_records(questions, gold, responses, evaluation_id=args.evaluation_id,
                        target_id=args.target_id, target_version=args.target_version,
                        task_version=args.task_version, authorization=args.fixture_authorization,
                        f1_threshold=args.f1_threshold, refs=refs)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    counts = collections.Counter(s["status"] for s in doc["samples"])
    print(json.dumps({"records": str(args.output), "samples": len(doc["samples"]), "status_counts": counts,
                      "unmatched_response_ids": doc["unmatched_response_ids"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
