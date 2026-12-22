#!/usr/bin/env python3
# Recompute explainer-route checks from explicitly bound local evidence, without services.
# Run: python3 -I compare_explainers.py --input bundle.json --output report.json [--probe]
# Requires Python 3.11+, and optionally ffprobe for lightweight media metadata readback.
"""Dedicated checks only. This is neither a marketplace runner nor a semantic judge."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import sys

VERSION = "explainer-route-checks/1"
STEPS = ("model", "editing", "render", "audio")
STATES = {"completed", "failed", "missing", "not_applicable"}


def load(path):
    def invalid(value):
        raise ValueError(f"non-finite JSON: {value}")
    return json.loads(Path(path).read_text(encoding="utf-8-sig"), parse_constant=invalid)


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def timestamp(value):
    if finite(value):
        require(value >= 0, "negative time")
        return float(value)
    require(isinstance(value, str), "invalid timestamp")
    match = re.fullmatch(r"(?:(\d+):)?(\d{2}):(\d{2})[.,](\d{3})", value)
    require(match is not None, f"invalid timestamp: {value}")
    hours, minutes, seconds, millis = match.groups()
    require(int(seconds) < 60 and (hours is None or int(minutes) < 60), "timestamp range")
    return int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds) + int(millis) / 1000


def parse_srt(text):
    rows = []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").strip()):
        lines = block.splitlines()
        require(len(lines) >= 3 and lines[0].isdigit(), "invalid SRT block")
        times = lines[1].split(" --> ")
        require(len(times) == 2, "invalid SRT arrow")
        rows.append({"id": int(lines[0]), "start": timestamp(times[0]),
                     "end": timestamp(times[1]), "text": " ".join(lines[2:])})
    require(len({r["id"] for r in rows}) == len(rows), "duplicate cue IDs")
    return rows


def timeline(rows, duration, tolerance):
    if not rows:
        return "missing", ["empty_timeline"]
    issues, previous = [], 0.0
    for index, row in enumerate(rows):
        start, end = timestamp(row["start"]), timestamp(row["end"])
        if end <= start:
            issues.append(f"{index}:nonpositive_interval")
        if start < previous - tolerance:
            issues.append(f"{index}:overlap_or_out_of_order")
        elif start > previous + tolerance:
            issues.append(f"{index}:gap")
        if end > duration + tolerance:
            issues.append(f"{index}:beyond_duration")
        previous = end
    if abs(previous - duration) > tolerance:
        issues.append("end_duration_mismatch")
    return ("failed" if issues else "completed"), issues


def narration_body(text):
    lines = text.replace("\r\n", "\n").splitlines()
    first_scene = next((i for i, line in enumerate(lines) if line.startswith("## ")), None)
    if first_scene is None:
        return ""
    return "\n".join(line for line in lines[first_scene:]
                     if not line.startswith("#") and line.strip())


def normalize(text):
    # Retain numbers, units, qualifiers and negations. Only whitespace is ignored.
    return re.sub(r"\s+", "", text)


def compare(bundle, root, probe=False):
    require(bundle.get("schema_version") == 1, "unsupported schema_version")
    task = bundle.get("task", {})
    require(isinstance(task.get("version"), str) and task["version"], "task.version required")
    duration, tolerance = task.get("duration_seconds"), task.get("tolerance_seconds", 0.05)
    require(finite(duration) and duration > 0, "positive duration_seconds required")
    require(finite(tolerance) and 0 <= tolerance <= 1, "tolerance_seconds must be 0..1")
    evidence, reads = {}, {}
    for ref in bundle.get("evidence", []):
        key = ref["id"]
        require(key not in evidence, "duplicate evidence ID")
        require(ref.get("permission") in {"private", "unknown", "public-approved"}, "permission required")
        require(re.fullmatch(r"[0-9a-f]{64}", ref.get("sha256", "")) is not None, "sha256 required")
        path = Path(ref["path"])
        path = path if path.is_absolute() else root / path
        require(not any(p.is_symlink() for p in (path, *path.parents)), "symlink evidence forbidden")
        state = "missing" if not path.is_file() else "completed" if sha(path) == ref["sha256"] else "failed"
        evidence[key] = {**ref, "status": state}
        if state == "completed":
            reads[key] = path

    def text(key):
        return reads[key].read_text(encoding="utf-8-sig") if key in reads else None

    def document(key):
        return load(reads[key]) if key in reads else None

    def backed(key):
        return key in reads

    output = []
    routes = bundle.get("routes", [])
    require(isinstance(routes, list) and bool(routes), "at least one route required")
    require(len({r["id"] for r in routes}) == len(routes), "duplicate route ID")
    for route in routes:
        require(route.get("task_version") == task["version"], "route task version mismatch")
        checks = []

        def check(key, status, detail=None, refs=None):
            checks.append({"id": key, "status": status, "detail": detail, "evidence": refs or []})

        bindings = route.get("artifacts", {})
        for kind in ("video", "captions", "narration", "storyboard", "call_manifest"):
            key = bindings.get(kind)
            check(f"artifact.{kind}", evidence.get(key, {}).get("status", "missing"), refs=[key] if key else [])
        cues, scenes = [], []
        captions = text(bindings.get("captions"))
        story = document(bindings.get("storyboard"))
        narration = text(bindings.get("narration"))
        if route.get("narration_format", "plain") == "scene_markdown" and narration is not None:
            narration = narration_body(narration)
        else:
            require(route.get("narration_format", "plain") == "plain", "unsupported narration_format")
        if captions is not None:
            try:
                cues = parse_srt(captions)
                state, issues = timeline(cues, duration, tolerance)
                check("captions.timeline", state, issues, [bindings["captions"]])
            except (ValueError, KeyError, TypeError) as exc:
                check("captions.timeline", "failed", str(exc))
        else:
            check("captions.timeline", "missing")
        if story is not None:
            try:
                scenes = story["scenes"]
                state, issues = timeline(scenes, duration, tolerance)
                check("scenes.timeline", state, issues, [bindings["storyboard"]])
            except (ValueError, KeyError, TypeError) as exc:
                scenes = []
                check("scenes.timeline", "failed", str(exc))
        else:
            check("scenes.timeline", "missing")
        check("captions.narration_text", "missing" if not cues or narration is None else
              "completed" if normalize("".join(c["text"] for c in cues)) == normalize(narration) else "failed",
              "Scene Markdown headings and preamble excluded; remaining text compared after whitespace-only normalization.")
        surfaces = {"narration": narration, "captions": "\n".join(c["text"] for c in cues) if cues else None,
                    "screen": "\n".join(str(s.get("on_screen_text", "")) for s in scenes) if scenes else None}
        facts = bundle.get("facts", [])
        check("facts.baseline", "completed" if facts and all(backed(f.get("source")) for f in facts) else "missing")
        for fact in facts:
            require(isinstance(fact.get("id"), str), "fact.id required")
            # Scope is a literal subject anchor, not an arbitrary executable regular expression.
            require(bool(fact.get("anchor")) and bool(fact.get("expected")), "fact anchor and expected required")
            for surface in fact.get("surfaces", ["narration", "captions", "screen"]):
                require(surface in surfaces, "unsupported fact surface")
                value = surfaces[surface]
                status, locations = "missing", []
                if value is not None and backed(fact.get("source")):
                    clauses = re.split(r"[。！？\n]", value)
                    hits = [(i, c) for i, c in enumerate(clauses) if fact["anchor"] in c]
                    locations = [i for i, _ in hits]
                    # Even an exact phrase remains a candidate pending independent semantic review.
                    status = "unknown" if not hits or all(fact["expected"] in c for _, c in hits) else "failed"
                check(f"fact.{fact['id']}.{surface}", status,
                      {"clause_indexes": locations, "method": "literal_candidate_screen_only"}, [fact.get("source")])
        for step in STEPS:
            row = route.get("steps", {}).get(step, {})
            state = row.get("status", "missing")
            require(state in STATES, f"invalid step status: {step}")
            if state == "completed" and not backed(row.get("evidence")):
                state = "missing"
            if state == "not_applicable" and not row.get("reason"):
                state = "missing"
            check(f"step.{step}", state, row.get("reason"), [row["evidence"]] if row.get("evidence") else [])
        attempts = route.get("attempts", [])
        require(isinstance(attempts, list), "attempts must be a list")
        require(len({a["id"] for a in attempts}) == len(attempts), "duplicate attempt ID")
        known, unknown = [], []
        for attempt in attempts:
            seconds = attempt.get("seconds")
            valid = finite(seconds) and seconds >= 0 and backed(attempt.get("evidence"))
            (known if valid else unknown).append(attempt["id"])
        known_sum = sum(a["seconds"] for a in attempts if a["id"] in known)
        complete = bool(attempts) and not unknown and route.get("attempt_inventory_complete") is True
        check("timing.model_attempts", "completed" if complete else "missing")
        timing = {"attempts": attempts, "known_seconds_sum": known_sum,
                  "unknown_attempt_ids": unknown, "total_model_seconds": known_sum if complete else None,
                  "scope": "sum of model calls, excludes gaps and other phases", "phases": {}}
        for phase in ("render", "audio", "editing", "end_to_end"):
            row = route.get("timing", {}).get(phase, {})
            seconds = row.get("seconds")
            ok = finite(seconds) and seconds >= 0 and backed(row.get("evidence")) and bool(row.get("scope"))
            timing["phases"][phase] = {**row, "seconds": seconds if ok else None}
            check(f"timing.{phase}", "completed" if ok else "missing")
        video = bindings.get("video")
        media = None
        if probe and video in reads:
            try:
                result = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                                         "format=duration:stream=codec_type,width,height,codec_name",
                                         "-of", "json", str(reads[video].resolve())],
                                        capture_output=True, text=True, timeout=30, check=True, encoding="utf-8", errors="replace")
                media = json.loads(result.stdout)
                measured = float(media["format"]["duration"])
                ok = math.isfinite(measured) and abs(measured - duration) <= tolerance
                ok &= any(s.get("codec_type") == "video" for s in media.get("streams", []))
                ok &= any(s.get("codec_type") == "audio" for s in media.get("streams", []))
                check("media.readback", "completed" if ok else "failed", media, [video])
            except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
                check("media.readback", "failed", str(exc), [video])
        else:
            check("media.readback", "missing", "Use --probe for lightweight ffprobe metadata readback")
        # Independent review must bind task version and final bytes. Imported claims remain claims.
        reviews = route.get("reviews", [])
        for topic in ("semantic_facts", "av_sync", "visual_boundaries", "independent_qa"):
            valid = [r for r in reviews if r.get("topic") == topic and r.get("independent") is True
                     and r.get("reviewer") and r.get("task_version") == task["version"]
                     and video in evidence and r.get("video_sha256") == evidence[video]["sha256"]
                     and backed(video) and backed(r.get("evidence")) and r.get("historical") is False
                     and r.get("result") in {"pass", "fail"}]
            state = "failed" if any(r["result"] == "fail" for r in valid) else "completed" if valid else "unknown"
            check(f"review.{topic}", state, {"accepted_imported_claims": len(valid), "authenticated": False},
                  [r["evidence"] for r in valid])
        audio_state = route.get("audio_publication_state", "unknown")
        check("audio.publication", "failed" if audio_state in {"PREVIEW_ONLY", "NOT_PUBLICATION_READY"} else "unknown",
              audio_state)
        counts = Counter(c["status"] for c in checks)
        output.append({"id": route["id"], "checks": checks, "counts": dict(counts),
                       "applicable_check_denominator": len(checks) - counts["not_applicable"],
                       "timing": timing, "editing_steps": route.get("editing_steps", []),
                       "provenance": route.get("provenance", {}), "reviews": reviews,
                       "audio_publication_state": audio_state, "media": media})
    return {"checker_version": VERSION, "task_version": task["version"], "run_id": None,
            "execution_kind": "local_evidence_recheck", "publish_state": "blocked",
            "integration": "not_connected_to_shared_runner", "ranking": None,
            "evidence": list(evidence.values()), "routes": output,
            "blockers": ["shared_familiar_runner_and_run_id", "public_approved_fixture_and_independent_expected_checks",
                         "per_asset_redistribution_and_redaction_review", "current_independent_semantic_and_av_review",
                         "same_version_familiar_run_recording_and_gif"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--probe", action="store_true")
    args = parser.parse_args()
    try:
        report = compare(load(args.input), args.input.resolve().parent, args.probe)
        require(args.output.resolve() != args.input.resolve(), "output must not overwrite input")
        require(args.output.resolve() not in {Path(r["path"]).resolve() if Path(r["path"]).is_absolute()
                                            else (args.input.resolve().parent / r["path"]).resolve()
                                            for r in report["evidence"]}, "output must not overwrite evidence")
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        print(json.dumps({"output": str(args.output), "run_id": None, "publish_state": "blocked",
                          "routes": len(report["routes"])}))
        return 0
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(f"input/check error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
