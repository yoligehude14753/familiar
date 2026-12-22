#!/usr/bin/env python3
"""Validate an approved bedtime story, optionally narrate it, and write a summary log."""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TOOL_TIMEOUT_S = 600  # say / espeak / ffmpeg 卡住时不一直挂着（超时抛 TimeoutExpired，脚本非零退出）

COLUMNS = [
    "date", "title", "theme", "conflict", "setting", "characters", "moral",
    "char_count", "audio_seconds", "audio_file", "note",
]
HAN = re.compile(r"[㐀-䶿一-鿿]")
DEFAULT_SIMILARITY_THRESHOLD = 0.30
LOW_VOLUME_MAX_DB = -10.0


class InputError(ValueError):
    pass


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def parse_date(value: str) -> dt.date:
    try:
        parsed = dt.date.fromisoformat(value)
    except ValueError as exc:
        raise InputError("date must use YYYY-MM-DD") from exc
    if parsed.isoformat() != value:
        raise InputError("date must use YYYY-MM-DD")
    return parsed


def _range(value, field: str, lower: int, upper: int) -> tuple[int, int]:
    if not isinstance(value, dict):
        raise InputError(f"profile {field} must be an object with min and max")
    low, high = value.get("min"), value.get("max")
    if (isinstance(low, bool) or not isinstance(low, int) or
            isinstance(high, bool) or not isinstance(high, int) or
            low < lower or high > upper or low > high):
        raise InputError(f"profile {field} must be between {lower} and {upper}, with min <= max")
    return low, high


def validate_profile(data: object) -> dict:
    if not isinstance(data, dict):
        raise InputError("profile JSON must contain an object")
    closing = data.get("closing_line")
    if not isinstance(closing, str) or not closing.strip() or "\n" in closing:
        raise InputError("profile closing_line must be a non-empty single line")
    target_chars = _range(data.get("target_characters"), "target_characters", 1, 10000)
    target_seconds = _range(data.get("target_seconds"), "target_seconds", 1, 3600)
    clean = {"closing_line": closing.strip(), "target_characters": target_chars,
             "target_seconds": target_seconds}
    for key in ("avoid_terms", "preferred_terms"):
        values = data.get(key, [])
        if not isinstance(values, list) or any(not isinstance(term, str) or not term for term in values):
            raise InputError(f"profile {key} must be an array of non-empty strings")
        clean[key] = values
    threshold = data.get("similarity_threshold", DEFAULT_SIMILARITY_THRESHOLD)
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not 0 <= threshold <= 1:
        raise InputError("profile similarity_threshold must be between 0 and 1")
    clean["similarity_threshold"] = float(threshold)
    return clean


def read_profile(path: Path) -> dict:
    try:
        return validate_profile(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise InputError(f"cannot read profile JSON: {exc}") from exc


def read_log(path: Path) -> list[dict[str, str]]:
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as source:
            reader = csv.DictReader(source)
            if reader.fieldnames != COLUMNS:
                raise InputError("log CSV header does not match the required 11 columns")
            rows = list(reader)
    except (OSError, UnicodeError, csv.Error) as exc:
        raise InputError(f"cannot read log CSV: {exc}") from exc
    for index, row in enumerate(rows, start=2):
        if None in row or any(row.get(column) is None for column in COLUMNS):
            raise InputError(f"log CSV row {index} has the wrong number of columns")
        parse_date(row["date"])
    return rows


def bigram_similarity(left: str, right: str) -> float:
    def grams(text: str) -> set[str]:
        normalized = re.sub(r"\s+", "", text).casefold()
        if len(normalized) < 2:
            return {normalized} if normalized else set()
        return {normalized[index:index + 2] for index in range(len(normalized) - 1)}

    a, b = grams(left), grams(right)
    return len(a & b) / max(1, len(a | b))


def parse_story(text: str, profile: dict) -> tuple[str, list[str], int]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) < 4 or not lines[0].startswith("# "):
        raise InputError("story needs a '# title', at least one paragraph, a moral line, and a closing line")
    title = lines[0][2:].strip()
    if not title:
        raise InputError("story title must not be empty")
    if lines[-1] != profile["closing_line"]:
        raise InputError("story final line does not match profile closing_line")
    moral_lines = [line for line in lines[1:] if line.startswith("寓意：")]
    if len(moral_lines) != 1:
        raise InputError("story must contain exactly one line beginning with 寓意：")
    if len(lines[1:-1]) < 2:
        raise InputError("story needs at least one body paragraph and a moral line")
    body = [line for line in lines[1:] if not line.startswith("寓意：")]
    count = len(HAN.findall("".join(body)))
    low, high = profile["target_characters"]
    if not low <= count <= high:
        raise InputError(f"story has {count} Han characters, outside profile range {low}-{high}")
    text_body = "\n".join(lines[1:])
    hits = [term for term in profile["avoid_terms"] if term in text_body]
    if hits:
        raise InputError("story contains configured avoid terms: " + ", ".join(hits))
    missing = [term for term in profile["preferred_terms"] if term not in text_body]
    if missing:
        raise InputError("story is missing configured preferred terms: " + ", ".join(missing))
    return title, lines[1:], count


def validate_candidate(profile: dict, rows: list[dict[str, str]], date: str,
                       story_text: str, metadata: dict[str, str]) -> dict:
    parse_date(date)
    if any(row["date"] == date for row in rows):
        raise InputError("date already exists in the log; refusing to overwrite it")
    for key in ("theme", "conflict", "setting", "characters", "moral"):
        if not isinstance(metadata.get(key), str) or not metadata[key].strip():
            raise InputError(f"{key} metadata must be non-empty")
    title, paragraphs, char_count = parse_story(story_text, profile)
    similar = []
    for row in rows:
        comparisons = {key: bigram_similarity(metadata[key], row[key])
                       for key in ("theme", "conflict", "moral") if row.get(key)}
        exact = [key for key in comparisons if metadata[key].strip().casefold() == row[key].strip().casefold()]
        high = [key for key, score in comparisons.items() if score >= profile["similarity_threshold"]]
        if exact or high:
            similar.append({"date": row["date"], "exact": exact, "similar": high})
    if similar:
        raise InputError("theme/conflict/moral overlaps an earlier log entry: " + json.dumps(similar, ensure_ascii=False))
    return {"title": title, "paragraphs": paragraphs, "char_count": char_count}


def _tool(name: str) -> str:
    value = shutil.which(name)
    if not value:
        raise InputError(f"required local tool not found: {name}")
    return value


def synthesize(paragraphs: list[str], target: Path, voice: str, rate: int, volume: float, gap_ms: int) -> None:
    ffmpeg = _tool("ffmpeg")
    if platform.system() == "Darwin" and shutil.which("say"):
        text = (f"[[volm {volume}]]" + f"\n[[slnc {gap_ms}]]\n".join(paragraphs))
        source = target.with_suffix(".txt")
        source.write_text(text, encoding="utf-8")
        try:
            subprocess.run([shutil.which("say"), "-v", voice, "-r", str(rate),
                            "--file-format=m4af", "--data-format=aac", "-o", str(target), "-f", str(source)],
                           check=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TOOL_TIMEOUT_S)
        finally:
            source.unlink(missing_ok=True)
        return
    espeak = _tool("espeak-ng")
    ffprobe = _tool("ffprobe")
    with tempfile.TemporaryDirectory(prefix="bedtime-audio-") as temp_name:
        temp = Path(temp_name)
        silence = temp / "silence.wav"
        subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i",
                        "anullsrc=r=22050:cl=mono", "-t", str(gap_ms / 1000), str(silence)],
                       check=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TOOL_TIMEOUT_S)
        inputs: list[Path] = []
        for index, paragraph in enumerate(paragraphs):
            wav = temp / f"part-{index:04d}.wav"
            subprocess.run([espeak, "-v", "cmn", "-s", str(int(rate * 1.6)), "-w", str(wav), paragraph],
                           check=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TOOL_TIMEOUT_S)
            inputs.append(wav)
            if index < len(paragraphs) - 1:
                inputs.append(silence)
        args = [ffmpeg, "-v", "error", "-y"]
        for item in inputs:
            args.extend(["-i", str(item)])
        refs = "".join(f"[{index}:a]" for index in range(len(inputs)))
        args.extend(["-filter_complex", f"{refs}concat=n={len(inputs)}:v=0:a=1,volume={volume}[out]",
                     "-map", "[out]", "-ar", "22050", "-ac", "1", "-c:a", "aac", str(target)])
        subprocess.run(args, check=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TOOL_TIMEOUT_S)


def measure_audio(path: Path, duration_range: tuple[int, int]) -> dict[str, float]:
    ffprobe, ffmpeg = _tool("ffprobe"), _tool("ffmpeg")
    duration = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration",
                               "-of", "csv=p=0", str(path)], check=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TOOL_TIMEOUT_S)
    volume = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path), "-af", "volumedetect",
                             "-f", "null", "-"], check=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TOOL_TIMEOUT_S)
    mean = re.search(r"mean_volume: (-?[\d.]+) dB", volume.stderr)
    peak = re.search(r"max_volume: (-?[\d.]+) dB", volume.stderr)
    try:
        seconds = float(duration.stdout.strip())
    except ValueError as exc:
        raise InputError("ffprobe returned no valid audio duration") from exc
    if not mean or not peak:
        raise InputError("ffmpeg did not return audio volume measurements")
    result = {"seconds": seconds, "mean_dbfs": float(mean.group(1)), "peak_dbfs": float(peak.group(1))}
    low, high = duration_range
    if not low <= seconds <= high:
        raise InputError(f"audio duration {seconds:.1f}s outside profile range {low}-{high}s")
    if result["mean_dbfs"] > LOW_VOLUME_MAX_DB:
        raise InputError(f"audio mean volume {result['mean_dbfs']:.1f} dBFS exceeds quiet threshold {LOW_VOLUME_MAX_DB} dBFS")
    return result


def write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def preflight(manifest_path: Path) -> dict:
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise InputError(f"cannot read asset manifest: {exc}") from exc
    assets = manifest.get("assets") if isinstance(manifest, dict) else None
    excluded = manifest.get("excluded_assets") if isinstance(manifest, dict) else None
    if not isinstance(assets, list) or not isinstance(excluded, list):
        raise InputError("asset manifest must contain assets and excluded_assets arrays")
    approved = [asset for asset in assets if isinstance(asset, dict) and
                asset.get("permission_status") == "public-approved" and asset.get("public_status") == "approved"]
    return {
        "status": "ready" if approved else "blocked_pending_permission",
        "public_approved_assets": len(approved),
        "excluded_assets": len(excluded),
        "demo_fixture_available": bool(approved),
        "familiar_verified": False,
        "publish_state": "blocked",
        "reason": None if approved else "No asset is marked public-approved; no historical child/story/audio asset may be used as a demo fixture.",
    }


def process(args) -> dict:
    profile_path, log_path, story_path = (Path(args.profile).resolve(), Path(args.log).resolve(), Path(args.story).resolve())
    for path in (profile_path, log_path, story_path):
        if not path.is_file():
            raise InputError(f"input file does not exist: {path}")
    profile, rows = read_profile(profile_path), read_log(log_path)
    story_text = story_path.read_text(encoding="utf-8")
    metadata = {key: getattr(args, key) for key in ("theme", "conflict", "setting", "characters", "moral")}
    candidate = validate_candidate(profile, rows, args.date, story_text, metadata)
    out = Path(args.out).expanduser().resolve()
    if out in (profile_path, log_path, story_path) or any(path == out or out in path.parents for path in (profile_path, log_path, story_path)):
        raise InputError("output directory must not contain or replace an input file")
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise InputError("output directory must be new or empty")
    if not args.approve_story:
        raise InputError("adult review is required; pass --approve-story only after reviewing this exact story")
    if not 20 <= args.rate <= 500 or not 0 < args.volume <= 1 or not 0 <= args.gap_ms <= 10000:
        raise InputError("rate, volume or gap_ms is outside allowed bounds")
    low, high = profile["target_seconds"]

    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="bedtime-run-", dir=out.parent) as stage_name:
        stage = Path(stage_name)
        audio = stage / f"{args.date}.m4a"
        synthesize(candidate["paragraphs"], audio, args.voice, args.rate, args.volume, args.gap_ms)
        measured = measure_audio(audio, (low, high))
        row = {"date": args.date, "title": candidate["title"], **metadata,
               "char_count": str(candidate["char_count"]), "audio_seconds": str(round(measured["seconds"])),
               "audio_file": f"{args.date}.m4a", "note": args.note}
        combined = rows + [row]
        story_out = stage / f"{args.date}.md"
        story_out.write_text(story_text.rstrip() + "\n", encoding="utf-8")
        log_out = stage / "story-log.csv"
        write_csv(log_out, combined)
        if out.exists() and any(out.iterdir()):
            raise InputError("output directory became non-empty during processing; no output was written")
        out.mkdir(parents=True, exist_ok=True)
        targets = [(story_out, out / "stories" / story_out.name),
                   (audio, out / "audio" / audio.name),
                   (log_out, out / "story-log.csv")]
        committed: list[Path] = []
        try:
            for source, target in targets:
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    raise InputError(f"output already exists: {target}")
                os.replace(source, target)
                committed.append(target)
        except Exception:
            for target in committed:
                target.unlink(missing_ok=True)
            raise
    return {"status": "completed_local_processing", "date": args.date, "title": candidate["title"],
            "char_count": candidate["char_count"], "audio": str(out / "audio" / f"{args.date}.m4a"),
            "audio_measurements": measured, "log": str(out / "story-log.csv"),
            "adult_review_asserted": True, "inputs_unchanged": True, "familiar_verified": False}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("preflight", help="report whether demo assets have public permission")
    check.add_argument("--asset-manifest", type=Path,
                       default=Path(__file__).resolve().parents[1] / "assets" / "manifest.json")
    run = commands.add_parser("process", help="validate and narrate an explicitly provided approved story")
    run.add_argument("--profile", required=True, type=Path)
    run.add_argument("--log", required=True, type=Path)
    run.add_argument("--story", required=True, type=Path)
    run.add_argument("--date", required=True)
    run.add_argument("--theme", required=True)
    run.add_argument("--conflict", required=True)
    run.add_argument("--setting", required=True)
    run.add_argument("--characters", required=True)
    run.add_argument("--moral", required=True)
    run.add_argument("--note", default="")
    run.add_argument("--out", required=True, type=Path)
    run.add_argument("--voice", default="Tingting")
    run.add_argument("--rate", type=int, default=90)
    run.add_argument("--volume", type=float, default=0.4)
    run.add_argument("--gap-ms", type=int, default=600)
    run.add_argument("--approve-story", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = preflight(args.asset_manifest) if args.command == "preflight" else process(args)
    except (InputError, OSError, subprocess.SubprocessError) as exc:
        print(f"story_ops: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
