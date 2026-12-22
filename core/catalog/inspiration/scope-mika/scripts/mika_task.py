#!/usr/bin/env python3
# Delegate once to an explicitly authorized Mika device and inspect the same task.
# Run: python3 -I mika_task.py --help. Requires Python 3.10+, optional upstream CLI.
# Offline material audits do not connect to devices or demonstrate phone execution.
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import uuid

ID = "scope-mika"
REVISION = "7172c91311b2b9142bc395b0f2af4571f4c39c51"
ACTIVE = {"starting", "queued", "running", "paused"}
HANDOFF = {"waiting_for_answer", "waiting_on_phone"}
TERMINAL = {"done", "failed", "cancelled"}
# Label -> required serial (None: emulator serial varies per launch). Medium_Phone stays excluded.
DEVICES = {"ChubV2Shots": None, "UserRedmiK20Pro": "87be1e43"}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read_file(path):
    p = Path(path)
    if any(x.is_symlink() for x in [p, *p.parents]):
        raise ValueError("Symbolic links are not accepted")
    return p.read_bytes()


def read_json(path):
    raw = read_file(path)
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("Expected JSON object")
    return value, sha(raw)


def snapshot(value, task_id):
    if not isinstance(value, dict) or value.get("task_id") != task_id:
        raise ValueError("Mika task ID does not match the saved request ID")
    state = value.get("status")
    if not isinstance(state, str) or state not in ACTIVE | HANDOFF | TERMINAL:
        raise ValueError("Unknown Mika task status")
    verified = value.get("verified")
    return {
        "task_id": task_id,
        "conversation_id": value.get("conversation"),
        "remote_status": state,
        "terminal": state in TERMINAL,
        "outcome": "handoff" if state in HANDOFF else state,
        "remote_verified": verified if type(verified) is bool else None,
        "answer": value.get("answer"),
        "result": value.get("result"),
        "remote_reason": value.get("reason"),
        "failure_kind": value.get("failure_kind"),
        "question": value.get("question"),
        "steers": value.get("steers"),
        "progress": value.get("progress"),
        "remote_snapshot_sha256": sha(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()),
        "acceptance_passed": False,
        "readback": "not_independently_checked",
        "result_retrieval": "Returned fields are saved locally. Use upstream task status on this same ID for any additional result fields. Do not publish private evidence.",
    }


def audit(path):
    doc, digest = read_json(path)
    rows = doc.get("skills")
    if not isinstance(rows, list):
        raise ValueError("Research document must contain skills list")
    matches = [x for x in rows if isinstance(x, dict) and x.get("id") == ID]
    if len(matches) != 1:
        raise ValueError("Expected exactly one scope-mika research record")
    row = matches[0]
    materials = row.get("materials")
    return {
        "state": "blocked", "input_sha256": digest,
        "selected_id": ID, "selected_record_sha256": sha(json.dumps(row, sort_keys=True, ensure_ascii=False).encode()),
        "name": row.get("name"),
        "specific_material_files_count": len(row.get("specific_material_files") or []),
        "material_reuse_records_count": len(row.get("material_reuse_records") or []),
        "materials_shape": "object" if isinstance(materials, dict) else "list" if isinstance(materials, list) else "missing",
        "verification_scope": "Only exact-ID research extraction and material boundary checks. No phone, task or fixture execution.",
        "blockers": ["No authorized real phone-task input/output/readback fixture supplied", "No second existing authorized task material for generalization", "No device lock or test account approval supplied", "No Familiar integration run or continuous recording"],
    }


def authorization(path, goal, serial):
    doc, digest = read_json(path)
    if doc.get("device") != serial or doc.get("goal_sha256") != sha(goal):
        raise ValueError("Authorization must bind the exact device and goal SHA-256")
    for key in ("reference", "account_scope", "app", "device_lock_reference"):
        if not isinstance(doc.get(key), str) or not doc[key].strip():
            raise ValueError("Authorization requires " + key)
    label = doc.get("device_label")
    if label not in DEVICES or DEVICES[label] not in (None, serial):
        raise ValueError("This workstream permits only ChubV2Shots or the user-authorized UserRedmiK20Pro serial")
    # The user's own phone is not isolated; it needs the owner's explicit grant instead.
    scope = "isolated_test_device" if DEVICES[label] is None else "owner_authorized_device"
    for key in (scope, "task_authorized", "no_payment_order_or_contact"):
        if doc.get(key) is not True:
            raise ValueError("Authorization requires explicit true " + key)
    if not isinstance(doc.get("device_label"), str) or not doc["device_label"].strip():
        raise ValueError("Authorization requires the user-named device_label")
    return digest


def call_cli(prefix, serial, action, timeout=25):
    cmd = prefix + ["--device", serial, *action, "--json"]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        # A process timeout after a write is ambiguous, never safe to submit again.
        return {"error": {"code": "local_cli_unavailable_or_timeout"}}, 4
    try:
        value = json.loads(result.stdout)
        if not isinstance(value, dict):
            raise ValueError()
    except (ValueError, TypeError):
        return {"error": {"code": "invalid_cli_response"}}, 4
    return value, result.returncode


def execute(args, report):
    if not args.device or not args.authorization or not args.goal_file:
        raise ValueError("Device, authorization and goal file are required")
    goal = read_file(args.goal_file)
    if not goal.decode("utf-8").strip():
        raise ValueError("Goal must be nonempty UTF-8")
    digest = authorization(args.authorization, goal, args.device)
    report.update(goal_sha256=sha(goal), authorization_sha256=digest)
    prefix = [args.cli] if not args.cli_script else [sys.executable, "-I", args.cli_script]
    if args.action == "run":
        # Persist a recoverable UUID before any possible external write.
        task_id = str(uuid.uuid4())
        report.update(state="prepared_not_submitted", task_id=task_id, request_id=task_id)
        write_report(args.out, report)
        doctor, code = call_cli(prefix, args.device, ["doctor"])
        if code != 0 or doctor.get("connection") != "ok" or doctor.get("api_version") != 1:
            report.update(state="blocked", reason="Mika doctor did not confirm task API v1 connection")
            return
        report.update(state="submission_outcome_unknown")
        write_report(args.out, report)
        response, code = call_cli(prefix, args.device, ["task", "run", "--goal-file", str(Path(args.goal_file).absolute()), "--request-id", task_id])
    else:
        previous, digest = read_json(args.previous)
        if previous.get("skill_id") != ID or previous.get("goal_sha256") != sha(goal) or previous.get("authorization_sha256") != report["authorization_sha256"]:
            raise ValueError("Previous evidence does not bind the same skill, goal and authorization")
        task_id = previous.get("task_id")
        if not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", task_id):
            raise ValueError("Previous evidence requires a Mika task ID")
        report.update(task_id=task_id, previous_sha256=digest)
        action = ["task", args.action, task_id]
        if args.action == "wait":
            action += ["--timeout", str(args.wait_seconds)]
        response, code = call_cli(prefix, args.device, action, args.wait_seconds + 10 if args.action == "wait" else 25)
    if code == 4:
        report.update(state="outcome_unknown", reason="Do not resubmit. Query this same task ID on the same phone.")
    elif "error" in response or code not in (0, 1):
        report.update(state="blocked", reason="CLI returned an error. Inspect locally with the upstream CLI, without publishing credentials or private answers.")
    else:
        try:
            report.update(snapshot(response, task_id), state="observed")
        except ValueError:
            if args.action != "run":
                raise
            report.update(state="outcome_unknown", reason="Submission response could not be bound to the saved request ID. Do not resubmit.")


def sanitized_command(argv):
    path_flags = {"--input", "--goal-file", "--authorization", "--device", "--cli", "--cli-script", "--previous", "--out"}
    result = []
    redact_next = False
    for arg in argv:
        if redact_next:
            result.append("<redacted>")
            redact_next = False
            continue
        key, separator, value = arg.partition("=")
        if separator and key in path_flags:
            result.append(key + "=<redacted>")
        else:
            result.append(arg)
            redact_next = arg in path_flags
    return result


def write_report(path, value):
    p = Path(path)
    if not p.parent.is_dir() or any(x.is_symlink() for x in [p, *p.parents]):
        raise ValueError("Output parent must exist and must not be a symbolic link")
    # Reports can contain private task identifiers. Keep them local and owner-readable.
    with p.open("w", encoding="utf-8") as f:
        p.chmod(0o600)
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.write("\n")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["audit-materials", "run", "status", "wait"])
    p.add_argument("--input")
    p.add_argument("--goal-file")
    p.add_argument("--authorization")
    p.add_argument("--device")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--cli", default="mika")
    group.add_argument("--cli-script")
    p.add_argument("--previous")
    p.add_argument("--wait-seconds", type=int, default=45)
    p.add_argument("--run-id", required=True)
    p.add_argument("--out", required=True)
    args = p.parse_args(argv)
    try:
        if not args.run_id.strip() or not 1 <= args.wait_seconds <= 50:
            raise ValueError("Run ID must be nonempty and wait must be 1 to 50 seconds")
        out = Path(args.out)
        if out.exists():
            raise ValueError("Use a new evidence output path. Existing reports must not be overwritten")
        # Prevent output overwriting any input, including when inputs do not yet exist.
        for source in (args.input, args.goal_file, args.authorization, args.previous, args.cli_script):
            if source and out.resolve() == Path(source).resolve():
                raise ValueError("Output must differ from every input")
        report = {"schema_version": 1, "skill_id": ID, "run_id": args.run_id,
                  "executed_at": datetime.now(timezone.utc).isoformat(),
                  "command": [Path(__file__).name, *sanitized_command(argv if argv is not None else sys.argv[1:])],
                  "script_sha256": sha(Path(__file__).read_bytes()), "upstream_revision": REVISION,
                  "familiar_verified": False, "published": False, "recording": None,
                  "recording_reason": "No actual Familiar and device continuous recording was captured"}
        if args.action == "audit-materials":
            if not args.input:
                raise ValueError("Research input is required")
            report.update(audit(args.input))
        else:
            if args.action in {"status", "wait"} and not args.previous:
                raise ValueError("Status and wait require previous evidence")
            execute(args, report)
        write_report(args.out, report)
        print(json.dumps({"state": report["state"], "run_id": args.run_id, "out": args.out}, ensure_ascii=False))
        return 0
    except (ValueError, OSError, UnicodeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
