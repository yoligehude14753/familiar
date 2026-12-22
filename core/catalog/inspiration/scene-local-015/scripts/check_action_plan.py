#!/usr/bin/env python3
# Check Matrix-Game 3.0 action plans and source hashes, without model execution.
# Run: python3 -I check_action_plan.py --plan PLAN --audit AUDIT --output REPORT
# Requires Python 3.10+ standard library and caller-owned local JSON inputs.
"""Static preparation only. Neither action scoring nor a Familiar runner."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import sys

VERSION = "matrix_action_preflight_v1"
PLAN_SCHEMA = "embodied-ctrl-v1.matrix-game3-action-plan.v1"
AUDIT_SCHEMA = "embodied-ctrl-v1.matrix-game3-interface-audit.v1"
ACTIONS = {
    "forward": ("w", [1, 0, 0, 0, 0, 0]),
    "left": ("a", [0, 0, 1, 0, 0, 0]),
    "right": ("d", [0, 0, 0, 1, 0, 0]),
    "no_op": ("q", [0, 0, 0, 0, 0, 0]),
}
EXCLUSIONS = {"qwen3_vl": "excluded_from_all_roles", "v_jepa": "excluded_from_all_roles"}
REQUIRED_SOURCE = {"generate.py", "pipeline/inference_interactive_pipeline.py", "utils/utils.py", "wan/modules/action_module.py"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def no_links(path, boundary=None):
    path = Path(path).absolute()
    stop = Path(boundary).absolute() if boundary is not None else path.parent
    require(path == stop or stop in path.parents, "path is outside its symlink-check boundary")
    current = path
    while True:
        require(not current.is_symlink(), f"symlink is not allowed: {current}")
        if current == stop:
            break
        current = current.parent


def read_bytes(path):
    no_links(path)
    require(path.is_file(), f"file missing: {path}")
    return path.read_bytes()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def valid_sha(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def pairs_unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"duplicate JSON key: {key}")
        result[key] = value
    return result


def invalid_number(value):
    raise ValueError(f"non-finite JSON value: {value}")


def load(path):
    value = json.loads(read_bytes(path), object_pairs_hook=pairs_unique, parse_constant=invalid_number)
    require(isinstance(value, dict), "JSON root must be an object")
    return value


def numeric(value):
    return type(value) in (int, float) and math.isfinite(value)


def concrete(value):
    return isinstance(value, str) and bool(value.strip()) and not value.startswith(("REQUIRED_", "pending-"))


def exact(actual, expected):
    # Equality alone accepts True as 1. Actions and frame contracts require real integers.
    return json.dumps(actual, sort_keys=True) == json.dumps(expected, sort_keys=True)


def safe_relative(root, relative):
    require(isinstance(relative, str) and relative != "", "relative path required")
    rel = Path(relative)
    require(not rel.is_absolute() and ".." not in rel.parts, "path must remain in its input directory")
    root = Path(root).absolute()
    path = root / rel
    no_links(path, root)
    return path


def check_audit(audit, source_root):
    require(audit.get("audit_schema_version") == AUDIT_SCHEMA, "unsupported audit schema")
    contract = audit.get("interactive_stdin_contract", {})
    require(isinstance(contract, dict), "audit interactive contract must be object")
    expected = {
        "per_iteration_line_order": ["mouse_key", "keyboard_key"],
        "canonical_mouse_key": "u",
        "mouse_vectors": {"u": [0, 0]},
        "keyboard_vectors": {key: vector for key, vector in ACTIONS.values()},
        "frames_per_iteration": {"first": 57, "subsequent": 40},
    }
    for key, value in expected.items():
        require(exact(contract.get(key), value), f"audit interface drift: {key}")
    upstream = audit.get("upstream")
    require(isinstance(upstream, dict), "audit upstream required")
    files = upstream.get("files")
    require(isinstance(files, list) and files, "audit source file list required")
    entries = {}
    for entry in files:
        require(isinstance(entry, dict), "source entry must be object")
        rel = entry.get("relative_path")
        require(isinstance(rel, str) and rel not in entries, "duplicate or invalid source path")
        safe_relative(Path("."), rel)
        require(valid_sha(entry.get("sha256")), "invalid source SHA-256")
        entries[rel] = entry["sha256"]
    require(REQUIRED_SOURCE <= entries.keys(), "audit lacks required Matrix source files")
    if source_root is not None:
        no_links(source_root, source_root)
        require(source_root.is_dir(), "source root missing")
        for rel, expected_hash in entries.items():
            require(sha(read_bytes(safe_relative(source_root, rel))) == expected_hash, f"source hash mismatch: {rel}")
    return {"status": "hash_verified" if source_root is not None else "not_checked",
            "files_listed": len(entries), "files_checked": len(entries) if source_root is not None else 0,
            "authentication": "caller_supplied_audit_not_independent_authentication"}


def frozen_gaps(controls, root, repetitions):
    """List unresolved controls on a template, reject them on a declared frozen plan."""
    gaps = []
    image = controls.get("initial_image")
    if not (isinstance(image, dict) and concrete(image.get("path")) and valid_sha(image.get("sha256"))):
        gaps.append("frozen_controls.initial_image")
    else:
        require(sha(read_bytes(safe_relative(root, image["path"]))) == image["sha256"], "initial image hash mismatch")
    prompt = controls.get("prompt")
    if not (isinstance(prompt, dict) and concrete(prompt.get("text")) and valid_sha(prompt.get("sha256"))):
        gaps.append("frozen_controls.prompt")
    else:
        require(sha(prompt["text"].encode("utf-8")) == prompt["sha256"], "prompt hash mismatch")
    seed = controls.get("seed")
    if type(seed) is not int or seed < 0:
        gaps.append("frozen_controls.seed")
    for key in ("checkpoint_revision", "size", "vae_type", "attention_mode", "precision_policy"):
        if not concrete(controls.get(key)):
            gaps.append("frozen_controls." + key)
    if not valid_sha(controls.get("source_snapshot_sha256")):
        gaps.append("frozen_controls.source_snapshot_sha256")
    steps = controls.get("num_inference_steps")
    if type(steps) is not int or steps < 1:
        gaps.append("frozen_controls.num_inference_steps")
    for key in ("sample_shift", "sample_guide_scale"):
        if not numeric(controls.get(key)):
            gaps.append("frozen_controls." + key)
    pruning = controls.get("lightvae_pruning_rate")
    if not numeric(pruning) or not 0 <= pruning <= 1:
        gaps.append("frozen_controls.lightvae_pruning_rate")
    seeds = repetitions.get("seeds")
    if not (isinstance(seeds, list) and seeds and all(type(s) is int and s >= 0 for s in seeds)
            and len(set(seeds)) == len(seeds) and seed in seeds):
        gaps.append("repetition.seeds")
    return gaps


def check_plan(plan, audit, root, source_root=None, allow_template=False):
    require(plan.get("schema_version") == PLAN_SCHEMA, "unsupported plan schema")
    require(concrete(plan.get("plan_id")), "plan_id required")
    require(plan.get("candidate_id") == "matrix-game-3.0", "wrong candidate")
    require(plan.get("track") == "world_model" and plan.get("lane_id") == "wm_action_intervention", "wrong lane")
    require(plan.get("sole_variable_under_test") == "keyboard_action_sequence", "only keyboard action may vary")
    state = plan.get("state")
    require(state in ("template", "frozen"), "state must be template or frozen")
    require(state != "template" or allow_template, "template requires --allow-template")
    require(plan.get("protocol_exclusions") == EXCLUSIONS, "protocol exclusions changed")
    interactive = plan.get("interactive_input")
    require(exact(interactive, {"stdin_line_order": ["mouse_key", "keyboard_key"],
                               "canonical_mouse_key": "u", "canonical_mouse_vector": [0, 0]}), "interactive input drift")
    frames = plan.get("frame_contract")
    require(isinstance(frames, dict), "frame contract required")
    iterations = frames.get("num_iterations")
    require(type(iterations) is int and 1 <= iterations <= 10000, "iterations must be integer in 1..10000")
    require(type(frames.get("first_iteration_action_frames")) is int and frames["first_iteration_action_frames"] == 57,
            "first iteration must use 57 action frames")
    require(type(frames.get("subsequent_iteration_action_frames")) is int and frames["subsequent_iteration_action_frames"] == 40,
            "subsequent iterations must use 40 action frames")
    variants = plan.get("action_variants")
    require(isinstance(variants, dict) and set(variants) == set(ACTIONS), "exactly forward/left/right/no_op required")
    for name, (key, vector) in ACTIONS.items():
        require(exact(variants[name], {"keyboard_sequence": [key] * iterations, "keyboard_vector": vector}), f"action drift: {name}")
    controls = plan.get("frozen_controls")
    require(isinstance(controls, dict), "frozen_controls object required")
    require(exact(controls.get("gpu_allocation"), {"physical_gpu_ids": [0, 1], "requires_gpu0_idle": True}),
            "preserve dual GPU allocation and GPU0 idle requirement")
    repetition = plan.get("repetition")
    require(isinstance(repetition, dict), "repetition required")
    count = repetition.get("repetitions_per_variant")
    require(type(count) is int and count >= 1, "positive repetition count required")
    source = check_audit(audit, source_root)
    gaps = frozen_gaps(controls, root, repetition)
    require(state != "frozen" or not gaps, "frozen plan has unresolved controls: " + ", ".join(gaps))
    # Do not infer actual execution, labels, public permission, or GPU availability from a plan.
    blockers = ["public_input_and_redistribution_permission_unverified", "frozen_manifest_missing",
                "independent_future_state_event_labels_missing", "dedicated_action_scorer_missing",
                "model_execution_and_resource_records_missing", "gpu_idle_and_run_authorization_not_checked",
                "familiar_market_runner_not_connected", "accepted_familiar_run_and_recording_missing"]
    if source["status"] == "not_checked":
        blockers.insert(0, "upstream_source_snapshot_not_checked")
    if gaps:
        blockers.insert(0, "unresolved_frozen_controls")
    total = 57 + (iterations - 1) * 40
    return {"schema_version": VERSION, "mode": "static_preflight_only", "static_status": "passed",
            "plan_state": state, "candidate_id": "matrix-game-3.0", "lane_id": "wm_action_intervention",
            "source_check": source, "unresolved_controls": gaps,
            "action_schedule": {name: {"stdin_lines": [part for key in variants[name]["keyboard_sequence"] for part in ("u", key)],
                                       "action_frames": total} for name in ACTIONS},
            "total_action_frames_per_rollout": total, "repetitions_per_variant": count,
            "planned_rollouts": 4 * count * len(repetition["seeds"]) if isinstance(repetition.get("seeds"), list) and not any(g == "repetition.seeds" for g in gaps) else None,
            "result_record": {"status": "not_run", "run_id": None, "manifest_sha256": None,
                              "run_config_sha256": None, "checkpoint_revision": None, "code_revision": None,
                              "environment_lock": None, "seeds": [], "started_at": None, "ended_at": None,
                              "hardware_snapshot": None, "resource_snapshot": None, "command": None,
                              "stdout": None, "stderr": None, "exit_code": None, "evaluator_revision": None,
                              "label_manifest_sha256": None, "metrics": [], "denominators": None,
                              "failure_reason": "not_executed", "invalidation_reason": None, "artifacts": []},
            "run_id": None, "publish_state": "blocked", "readiness": "research_only", "blockers": blockers,
            "limitations": ["Static action frames describe repeated conditions, not measured output video length.",
                            "Source hashes check supplied files against supplied audit, not source authenticity or licensing.",
                            "No model, image decoding, GPU, scoring, device control, or Familiar run was executed."]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--audit", type=Path, required=True)
    parser.add_argument("--source-root", type=Path)
    parser.add_argument("--allow-template", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        no_links(args.output)
        require(not args.output.exists(), "output must be a new file")
        report = check_plan(load(args.plan), load(args.audit), args.plan.parent,
                            args.source_root, args.allow_template)
        report["input_hashes"] = {"plan_sha256": sha(read_bytes(args.plan)), "audit_sha256": sha(read_bytes(args.audit))}
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
    except (ValueError, OSError, TypeError, KeyError) as error:
        print(json.dumps({"status": "invalid_input", "error": str(error), "run_id": None}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps({"static_status": "passed", "publish_state": "blocked", "run_id": None,
                      "output": str(args.output)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
