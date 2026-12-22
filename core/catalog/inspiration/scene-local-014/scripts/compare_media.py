#!/usr/bin/env python3
# Compare frozen media outputs and retain failures without inventing quality scores.
# Run: python3 -I compare_media.py audit --task TASK.json --output REPORT.json [--reviews REVIEWS.json] [--decode-video]
# Needs Python 3.12+, Pillow for images, ffprobe for video, ffmpeg for optional full decoding.
"""Package-specific importer/auditor, not a generation service or Familiar runner."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys

KINDS = {"image_generation", "image_edit", "video_generation", "video_edit"}
METRIC = "protected_rgb_changed_fraction"


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def text(value):
    return isinstance(value, str) and bool(value.strip())


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def check(condition, message):
    if not condition:
        raise ValueError(message)


def local_file(root, value):
    check(text(value), "file path must be nonempty")
    p = Path(value)
    p = p if p.is_absolute() else root / p
    check(not any(x.is_symlink() for x in (p, *p.parents)), "symlink inputs are not supported")
    check(p.is_file() and p.stat().st_size > 0, f"missing or empty file: {value}")
    return p.resolve()


def artifact(root, record):
    check(isinstance(record, dict), "artifact must contain path and sha256")
    p = local_file(root, record.get("path"))
    actual = digest(p)
    check(record.get("sha256") == actual, f"sha256 mismatch: {record.get('path')}")
    return {"path": str(p), "sha256": actual, "bytes": p.stat().st_size}


def validate_task(task):
    check(isinstance(task, dict), "task must be an object")
    for key in ("task_id", "version", "prompt"):
        check(text(task.get(key)), f"task requires {key}")
    check(task.get("kind") in KINDS, "unsupported task kind")
    check(isinstance(task.get("inputs"), list) and task["inputs"], "task requires versioned inputs")
    for item in task["inputs"]:
        check(isinstance(item, dict) and text(item.get("version")), "input requires version")
    criteria = task.get("criteria", {})
    check(isinstance(criteria, dict), "criteria must be an object")
    dims = criteria.get("dimensions")
    check(isinstance(dims, list) and dims, "criteria requires dimension definitions")
    seen = set()
    for d in dims:
        check(isinstance(d, dict) and text(d.get("id")) and text(d.get("definition")), "dimension requires id and definition")
        check(d["id"] not in seen, "duplicate criterion dimension")
        seen.add(d["id"])
    rows = task.get("candidates")
    check(isinstance(rows, list) and len(rows) >= 2, "comparison requires at least two expected candidates")
    ids = [r.get("id") if isinstance(r, dict) else None for r in rows]
    check(all(text(x) for x in ids) and len(set(ids)) == len(ids), "candidate ids must be unique nonempty strings")
    if task["kind"] == "image_edit":
        rule = criteria.get("protection")
        check(isinstance(rule, dict), "image_edit requires explicit protection criterion")
        check(rule.get("metric") == METRIC, f"supported protection metric: {METRIC}")
        check(type(rule.get("channel_delta")) is int and 0 <= rule["channel_delta"] <= 255, "channel_delta must be supplied in 0..255")
        check(number(rule.get("max_fraction")) and 0 <= rule["max_fraction"] <= 1, "max_fraction must be supplied in 0..1")
        check(type(rule.get("source_input")) is int and 0 <= rule["source_input"] < len(task["inputs"]), "source_input must identify the original image")
        check(text(rule.get("standard_basis")), "protection requires task-owned standard_basis")


def image_info(path):
    from PIL import Image
    with Image.open(path) as im:
        im.verify()
    with Image.open(path) as im:
        check(getattr(im, "n_frames", 1) == 1, "animated images require a separate temporal criterion")
        # verify() does not decode JPEG pixels; truncated payloads can pass it.
        im.load()
        return {"status": "passed", "width": im.width, "height": im.height, "format": im.format}


def protection(root, rule, inputs, output):
    from PIL import Image
    masks = {k: artifact(root, rule.get(k)) for k in ("protected_mask", "edit_mask")}
    source = Path(inputs[rule["source_input"]]["path"])
    with Image.open(source) as original, Image.open(output) as candidate:
        # No resizing, alignment, EXIF transform or color conversion is silently inferred.
        check(original.mode == candidate.mode == "RGB", "protection requires canonical RGB images")
        check(original.size == candidate.size, "edited output size differs from original")
        base = list(original.getdata())
        out = list(candidate.getdata())
        selected = {}
        for key, rec in masks.items():
            with Image.open(rec["path"]) as mask:
                check(mask.mode in ("1", "L") and mask.size == original.size, "masks must be same-size binary grayscale images")
                values = list(mask.convert("L").getdata())
                check(set(values) <= {0, 255}, "mask must use only 0 and 255")
                selected[key] = [v == 255 for v in values]
                check(any(selected[key]), f"{key} must be nonempty")
        protected, edited = selected["protected_mask"], selected["edit_mask"]
        check(not any(a and b for a, b in zip(protected, edited)), "protected and edit masks overlap")
        changed = sum(keep and max(abs(a - b) for a, b in zip(before, after)) > rule["channel_delta"]
                      for before, after, keep in zip(base, out, protected))
        count = sum(protected)
    fraction = changed / count
    return {"status": "passed" if fraction <= rule["max_fraction"] else "failed", "metric": METRIC,
            "protected_pixels": count, "changed_pixels": changed, "value": fraction,
            "channel_delta": rule["channel_delta"], "max_fraction": rule["max_fraction"],
            "standard_basis": rule["standard_basis"], "masks": masks,
            "edit_region_pixels": sum(edited), "edit_success": "requires_dimension_review"}


def command(argv, timeout):
    completed = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False, encoding="utf-8", errors="replace")
    check(completed.returncode == 0 and not completed.stderr.strip(), f"media command failed: {completed.stderr[-1200:]}")
    return completed.stdout


def video_info(path, decode):
    probe = shutil.which("ffprobe")
    check(probe, "ffprobe is unavailable")
    data = json.loads(command([probe, "-v", "error", "-protocol_whitelist", "file", "-show_entries",
        "format=duration:stream=index,codec_type,codec_name,width,height,sample_rate,channels", "-of", "json", str(path)], 15))
    streams = data.get("streams", [])
    check(any(s.get("codec_type") == "video" for s in streams), "output has no video stream")
    duration = float(data.get("format", {}).get("duration", 0))
    check(math.isfinite(duration) and duration > 0, "video duration must be positive")
    result = {"status": "pending", "duration_seconds": duration, "streams": streams,
              "has_audio": any(s.get("codec_type") == "audio" for s in streams), "decode": "not_run"}
    if decode:
        ffmpeg = shutil.which("ffmpeg")
        check(ffmpeg, "ffmpeg is unavailable")
        command([ffmpeg, "-nostdin", "-v", "error", "-xerror", "-max_error_rate", "0",
                 "-protocol_whitelist", "file", "-threads", "1", "-i", str(path),
                 "-map", "0:v", "-map", "0:a?", "-threads", "1", "-f", "null", "-"], 60)
        result.update(status="passed", decode="all_video_and_audio_streams_passed")
    return result


def full_coverage(intervals, duration):
    if not isinstance(intervals, list) or not intervals:
        return False
    ordered = []
    for interval in intervals:
        if not isinstance(interval, list) or len(interval) != 2:
            return False
        a, b = interval
        if not (number(a) and number(b) and 0 <= a < b <= duration):
            return False
        ordered.append((a, b))
    end = 0
    for a, b in sorted(ordered):
        if a > end:
            return False
        end = max(end, b)
    return end >= duration


def review_candidate(root, criteria, review, output_hash, technical, is_video):
    check(isinstance(review, dict), "missing candidate review")
    check(review.get("output_sha256") == output_hash, "review output hash is stale")
    check(text(review.get("reviewer")) and text(review.get("reviewed_at")), "reviewer and reviewed_at are required")
    evidence = artifact(root, review.get("evidence"))
    dimensions = review.get("dimensions")
    check(isinstance(dimensions, list), "review dimensions must be a list")
    expected = {d["id"] for d in criteria["dimensions"]}
    check(all(isinstance(d, dict) for d in dimensions), "review dimension must be an object")
    check(len(dimensions) == len(expected) and {d.get("id") for d in dimensions} == expected, "review must cover exactly the frozen dimensions")
    for d in dimensions:
        check(d.get("verdict") in ("pass", "fail", "uncertain") and text(d.get("evidence")), "dimension requires verdict and specific evidence")
    issues = review.get("issues")
    check(isinstance(issues, list) and all(text(i) for i in issues), "review requires issues list")
    temporal = None
    if is_video:
        temporal = review.get("video")
        check(isinstance(temporal, dict), "video requires full watch/listen attestation")
        duration = technical["duration_seconds"]
        check(full_coverage(temporal.get("watched_intervals"), duration), "video has unreviewed visual intervals")
        if technical["has_audio"]:
            check(full_coverage(temporal.get("listened_intervals"), duration), "video has unheard audio intervals")
        else:
            check(temporal.get("audio_absent_confirmed") is True, "silent video requires explicit absent-audio review")
        check(isinstance(temporal.get("continuity_issues"), list) and all(text(i) for i in temporal["continuity_issues"]), "continuity_issues must be recorded")
        check(text(temporal.get("continuity_notes")), "record continuity observations after full playback")
    verdicts = {d["verdict"] for d in dimensions}
    status = "failed" if "fail" in verdicts or issues or (temporal and temporal["continuity_issues"]) else "pending" if "uncertain" in verdicts else "passed"
    return {"status": status, "reviewer": review["reviewer"], "reviewed_at": review["reviewed_at"],
            "dimensions": dimensions, "issues": issues, "evidence": evidence, "video": temporal,
            "verification": "human_attestation_bound_to_output_not_machine_verified_playback"}


def audit(task_path, reviews_path=None, decode=False):
    task_path = local_file(Path.cwd(), str(task_path))
    task = read_json(task_path)
    validate_task(task)
    root = task_path.parent
    task_hash = digest(task_path)
    inputs = [dict(artifact(root, item), version=item["version"]) for item in task["inputs"]]
    reviews = read_json(local_file(Path.cwd(), str(reviews_path))) if reviews_path else {}
    check(isinstance(reviews, dict), "reviews must be an object")
    if reviews:
        check(reviews.get("task_sha256") == task_hash, "reviews must bind the exact frozen task file")
        check(isinstance(reviews.get("candidates"), dict), "reviews requires candidates map")
        check(set(reviews["candidates"]) <= {c["id"] for c in task["candidates"]}, "review references unknown candidate")
    rows = []
    is_video = task["kind"].startswith("video_")
    for c in task["candidates"]:
        row = {"id": c["id"], "model": c.get("model"), "model_version": c.get("model_version"),
               "config": c.get("config"), "execution_status": c.get("status"), "output": None,
               "declared_output": c.get("output"), "declared_execution_evidence": c.get("execution_evidence"),
               "technical": {"status": "not_checked"}, "protection": None, "review": None,
               "elapsed_seconds": c.get("elapsed_seconds"), "usage": c.get("usage"),
               "status": "failed", "problems": []}
        rows.append(row)
        try:
            # Check output first: omitted, empty and lost outputs always fail, even with success logs.
            row["output"] = artifact(root, c.get("output"))
            check(c.get("status") == "succeeded", "candidate execution did not succeed")
            check(text(c.get("model")) and text(c.get("model_version")) and isinstance(c.get("config"), dict), "record model, version and exact config")
            check(number(c.get("elapsed_seconds")) and c["elapsed_seconds"] >= 0, "record elapsed_seconds")
            check(isinstance(c.get("usage"), dict) and c["usage"], "record usage or explicit unknown reason")
            row["execution_evidence"] = artifact(root, c.get("execution_evidence"))
            output = Path(row["output"]["path"])
            row["technical"] = video_info(output, decode) if is_video else image_info(output)
            if task["kind"] == "image_edit":
                row["protection"] = protection(root, task["criteria"]["protection"], inputs, output)
        except (ValueError, OSError, TypeError, KeyError, ImportError, subprocess.SubprocessError) as exc:
            row["problems"].append(str(exc))
            continue
        try:
            row["review"] = review_candidate(root, task["criteria"], reviews.get("candidates", {}).get(c["id"]),
                row["output"]["sha256"], row["technical"], is_video)
        except (ValueError, OSError, TypeError, KeyError) as exc:
            row["problems"].append(str(exc))
        states = [row["technical"]["status"], (row["protection"] or {}).get("status", "passed"),
                  (row["review"] or {}).get("status", "pending")]
        row["status"] = "failed" if "failed" in states else "passed" if all(s == "passed" for s in states) else "pending"
    counts = Counter(r["status"] for r in rows)
    return {"schema": "scene-local-014.audit.v1", "record_type": "local_media_audit", "created_at": datetime.now(timezone.utc).isoformat(),
            "run_id": None, "publish_state": "blocked", "task_id": task["task_id"], "version": task["version"],
            "task_sha256": task_hash, "kind": task["kind"], "prompt": task["prompt"], "inputs": inputs,
            "criteria": task["criteria"], "candidates": rows,
            "summary": {"expected": len(rows), **{s: counts[s] for s in ("passed", "failed", "pending")}},
            "quality_acceptance": "passed" if counts["passed"] == len(rows) else "not_passed",
            "publication_blockers": ["Familiar marketplace runner is not connected", "Per-asset public redistribution and deidentification review is separate", "No same-version Familiar run recording"],
            "limitations": ["Import only: no model calls or new generation", "Human judgments are attestations, not automatically verified playback", "No cross-task universal score or ranking"]}


def readiness(package):
    package = Path(package).resolve()
    fixture = read_json(package / "examples/demo/manifest.json")
    assets = read_json(package / "assets/manifest.json")
    return {"schema": "scene-local-014.readiness.v1", "record_type": "local_readiness_check_not_demo",
            "checked_at": datetime.now(timezone.utc).isoformat(), "run_id": None, "publish_state": "blocked",
            "fixture_status": fixture["status"], "asset_count": len(assets["assets"]),
            "public_approved_count": sum(a.get("public_status") == "public-approved" for a in assets["assets"]),
            "blockers": fixture["missing"] + ["Familiar runner entry and run_id unavailable", "Same-version real Familiar capture/GIF missing"],
            "entry_exists": (package / "scripts/compare_media.py").is_file(), "effect_passed": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    run = sub.add_parser("audit", help="Import frozen task and candidate artifacts without calling models")
    run.add_argument("--task", type=Path, required=True)
    run.add_argument("--reviews", type=Path)
    run.add_argument("--decode-video", action="store_true", help="Full A/V decode, one thread, 60 s timeout. Schedule large inputs remotely instead.")
    run.add_argument("--output", type=Path, required=True)
    ready = sub.add_parser("readiness", help="Report actual blocked demo prerequisites")
    ready.add_argument("--package", type=Path, default=Path(__file__).resolve().parents[1])
    ready.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = audit(args.task, args.reviews, args.decode_video) if args.action == "audit" else readiness(args.package)
        # A report must never overwrite its frozen task, review, input, output or evidence files.
        target = args.output.resolve()
        protected = {p.resolve() for p in (getattr(args, "task", None), getattr(args, "reviews", None)) if p}
        if args.action == "audit":
            evidence_root = args.task.resolve().parent
            def paths(value):
                if isinstance(value, dict):
                    for key, val in value.items():
                        if key == "path" and isinstance(val, str):
                            p = Path(val)
                            protected.add((p if p.is_absolute() else evidence_root / p).resolve())
                        else:
                            paths(val)
                elif isinstance(value, list):
                    for item in value:
                        paths(item)
            paths(read_json(args.task))
            if args.reviews:
                paths(read_json(args.reviews))
            paths(report)
        else:
            protected.update((args.package.resolve() / p).resolve() for p in ("examples/demo/manifest.json", "assets/manifest.json", "scripts/compare_media.py"))
        check(target not in protected, "report output would overwrite frozen evidence")
        check(not any(p.is_symlink() for p in (args.output, *args.output.parents)), "symlink outputs are not supported")
        check(target.parent.is_dir(), "output parent must already exist")
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        print(json.dumps({"output": str(target), "run_id": None, "publish_state": "blocked", "summary": report.get("summary"), "effect_passed": report.get("quality_acceptance") == "passed"}, ensure_ascii=False))
        return 0 if report.get("quality_acceptance") == "passed" else 2
    except (ValueError, OSError, TypeError, KeyError) as exc:
        print(json.dumps({"error": str(exc), "run_id": None, "publish_state": "blocked"}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
