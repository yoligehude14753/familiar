"""Build a local, read-only index for report and issue evidence references.
Run: python3 -I build_handoff_index.py HANDOFF.json
Input: report_id, report_revision, issues[{issue_id,test_case_id,evidence_ref,root_cause_status}].
"""
import json
import sys
from pathlib import Path


def build(data):
    if not isinstance(data, dict):
        raise ValueError("Input must be an object")
    report = data.get("report_id")
    revision = data.get("report_revision")
    issues = data.get("issues")
    if (not isinstance(report, str) or not report.strip() or
            not isinstance(revision, str) or not revision.strip() or
            not isinstance(issues, list) or not issues):
        raise ValueError("Require report_id, report_revision, and a non-empty issues array")
    seen = set()
    index = []
    for issue in issues:
        if not isinstance(issue, dict):
            raise ValueError("Issue rows must be objects")
        ident = issue.get("issue_id")
        state = issue.get("root_cause_status", "unknown")
        if state not in ("unknown", "hypothesis", "evidence_backed"):
            raise ValueError("root_cause_status must be unknown, hypothesis, or evidence_backed")
        root_cause_evidence = issue.get("root_cause_evidence_ref")
        if state == "evidence_backed" and (not isinstance(root_cause_evidence, str) or not root_cause_evidence.strip()):
            raise ValueError("Evidence-backed root cause needs root_cause_evidence_ref")
        test_case = issue.get("test_case_id")
        evidence = issue.get("evidence_ref")
        if (not isinstance(ident, str) or not ident.strip() or ident in seen or
                not isinstance(test_case, str) or not test_case.strip() or
                not isinstance(evidence, str) or not evidence.strip()):
            raise ValueError("Every issue needs unique issue_id, test_case_id, and evidence_ref")
        seen.add(ident)
        index.append({"issue_id": ident, "test_case_id": test_case, "evidence_ref": evidence,
                      "root_cause_status": state, "root_cause_evidence_ref": root_cause_evidence, "report_id": report,
                      "report_revision": revision, "receipt_status": "not_sent"})
    return {"handoff_index": index, "status": "local_draft", "tracker_written": False,
            "warning": "References and IDs are caller supplied. No report or tracker was contacted."}


if __name__ == "__main__":
    try:
        result = build(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
    except (IndexError, OSError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"status": "input_rejected", "error": str(exc), "tracker_written": False}, ensure_ascii=False))
        raise SystemExit(2)
    print(json.dumps(result, ensure_ascii=False, indent=2))
