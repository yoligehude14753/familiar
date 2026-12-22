#!/usr/bin/env python3
"""Create a local rest-time and user-supplied activity candidate report."""

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import sys
from urllib.parse import urlparse
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


VERSION = "1.0.0"
ACTIVITY_KINDS = {
    "walk", "gym", "yoga", "cycling", "swimming", "fitness_class", "stretch"
}
MAX_HORIZON = timedelta(days=7)
SOURCE_MAX_AGE = timedelta(hours=24)
POST_WORK_BUFFER = timedelta(minutes=15)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def require_object(value, field):
    require(isinstance(value, dict), f"{field}: object required")
    return value


def require_keys(value, required, optional, field):
    missing = set(required) - set(value)
    unknown = set(value) - set(required) - set(optional)
    require(not missing, f"{field}: missing fields {', '.join(sorted(missing))}")
    require(not unknown, f"{field}: unknown fields {', '.join(sorted(unknown))}")


def nonempty_text(value, field):
    require(isinstance(value, str) and bool(value.strip()), f"{field}: nonempty string required")
    return value.strip()


def parse_timestamp(value, field, zone):
    require(isinstance(value, str) and bool(value.strip()), f"{field}: timestamp required")
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        raise ValueError(f"{field}: ISO 8601 timestamp required") from None
    require(parsed.tzinfo is not None and parsed.utcoffset() is not None,
            f"{field}: explicit UTC offset required")
    require(parsed.astimezone(zone).utcoffset() == parsed.utcoffset(),
            f"{field}: UTC offset does not match timezone")
    return parsed


def no_overlap(rows, field):
    ordered = sorted(rows, key=lambda row: row[0])
    for previous, current in zip(ordered, ordered[1:]):
        require(previous[1] <= current[0], f"{field}: overlapping intervals")


def validate_request(raw):
    request = require_object(raw, "input")
    required = ("schema_version", "timezone", "as_of", "work_sessions", "available_windows", "preferences")
    optional = ("nearby_activities",)
    require_keys(request, required, optional, "input")
    require(request["schema_version"] == 1 and type(request["schema_version"]) is int,
            "schema_version: supported version is 1")
    timezone_name = nonempty_text(request["timezone"], "timezone")
    try:
        zone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError("timezone: valid IANA timezone required") from None
    as_of = parse_timestamp(request["as_of"], "as_of", zone)

    raw_sessions = request["work_sessions"]
    require(isinstance(raw_sessions, list) and bool(raw_sessions),
            "work_sessions: at least one recent completed session required")
    sessions = []
    for index, value in enumerate(raw_sessions):
        field = f"work_sessions[{index}]"
        value = require_object(value, field)
        require_keys(value, ("start", "end", "recorded_from"), (), field)
        start = parse_timestamp(value["start"], f"{field}.start", zone)
        end = parse_timestamp(value["end"], f"{field}.end", zone)
        require(start < end, f"{field}: end must be after start")
        require(end <= as_of, f"{field}: work session must have ended by as_of")
        require(as_of - start <= MAX_HORIZON, f"{field}: work session must be within the previous seven days")
        sessions.append((start, end, nonempty_text(value["recorded_from"], f"{field}.recorded_from")))
    no_overlap([(row[0], row[1]) for row in sessions], "work_sessions")

    raw_windows = request["available_windows"]
    require(isinstance(raw_windows, list) and bool(raw_windows),
            "available_windows: at least one user-confirmed window required")
    windows = []
    for index, value in enumerate(raw_windows):
        field = f"available_windows[{index}]"
        value = require_object(value, field)
        require_keys(value, ("start", "end"), ("label",), field)
        start = parse_timestamp(value["start"], f"{field}.start", zone)
        end = parse_timestamp(value["end"], f"{field}.end", zone)
        require(start < end, f"{field}: end must be after start")
        require(start >= as_of, f"{field}: window must not start before as_of")
        require(end <= as_of + MAX_HORIZON, f"{field}: window must be within the next seven days")
        label_value = value.get("label")
        if label_value is not None:
            require(isinstance(label_value, str), f"{field}.label: string required")
        label = label_value.strip() or None if label_value is not None else None
        windows.append((start, end, label))
    no_overlap([(row[0], row[1]) for row in windows], "available_windows")

    preferences = require_object(request["preferences"], "preferences")
    require_keys(preferences, ("rest_minutes", "activity_kinds"), ("max_distance_km",), "preferences")
    rest_minutes = preferences["rest_minutes"]
    require(type(rest_minutes) is int and 5 <= rest_minutes <= 120,
            "preferences.rest_minutes: integer from 5 through 120 required")
    activity_kinds = preferences["activity_kinds"]
    require(isinstance(activity_kinds, list), "preferences.activity_kinds: array required")
    require(all(isinstance(kind, str) and kind in ACTIVITY_KINDS for kind in activity_kinds),
            "preferences.activity_kinds: unsupported activity kind")
    require(len(activity_kinds) == len(set(activity_kinds)),
            "preferences.activity_kinds: duplicate activity kind")
    max_distance = preferences.get("max_distance_km")
    if max_distance is not None:
        require(not isinstance(max_distance, bool) and isinstance(max_distance, (int, float))
                and math.isfinite(max_distance) and max_distance >= 0,
                "preferences.max_distance_km: finite nonnegative number required")

    raw_activities = request.get("nearby_activities", [])
    require(isinstance(raw_activities, list), "nearby_activities: array required")
    activities = []
    for index, value in enumerate(raw_activities):
        field = f"nearby_activities[{index}]"
        value = require_object(value, field)
        require_keys(value, ("name", "kind", "start", "end", "location_label", "evidence"),
                     ("distance_km",), field)
        name = nonempty_text(value["name"], f"{field}.name")
        kind = value["kind"]
        require(isinstance(kind, str) and kind in ACTIVITY_KINDS,
                f"{field}.kind: unsupported activity kind")
        start = parse_timestamp(value["start"], f"{field}.start", zone)
        end = parse_timestamp(value["end"], f"{field}.end", zone)
        require(start < end, f"{field}: end must be after start")
        require(start >= as_of and end <= as_of + MAX_HORIZON,
                f"{field}: activity must be in the next seven days")
        location = nonempty_text(value["location_label"], f"{field}.location_label")
        distance = value.get("distance_km")
        if distance is not None:
            require(not isinstance(distance, bool) and isinstance(distance, (int, float))
                    and math.isfinite(distance) and distance >= 0,
                    f"{field}.distance_km: finite nonnegative number required")

        evidence = require_object(value["evidence"], f"{field}.evidence")
        require_keys(evidence, ("source_kind", "source_label"), ("source_url", "checked_at"),
                     f"{field}.evidence")
        source_kind = evidence["source_kind"]
        require(source_kind in ("user", "web"), f"{field}.evidence.source_kind: user or web required")
        source_label = nonempty_text(evidence["source_label"], f"{field}.evidence.source_label")
        source_url = evidence.get("source_url")
        checked_at = None
        if source_kind == "web":
            source_url = nonempty_text(source_url, f"{field}.evidence.source_url")
            parsed_url = urlparse(source_url)
            require(parsed_url.scheme == "https" and bool(parsed_url.netloc),
                    f"{field}.evidence.source_url: HTTPS URL required")
            checked_at = parse_timestamp(evidence.get("checked_at"), f"{field}.evidence.checked_at", zone)
            require(checked_at <= as_of, f"{field}.evidence.checked_at: later than as_of")
        else:
            require(source_url is None and "checked_at" not in evidence,
                    f"{field}.evidence: user source cannot claim a web URL or checked_at")
        activities.append({
            "index": index,
            "name": name,
            "kind": kind,
            "start": start,
            "end": end,
            "location_label": location,
            "distance_km": distance,
            "source_kind": source_kind,
            "source_label": source_label,
            "source_url": source_url,
            "checked_at": checked_at,
        })

    return {
        "timezone_name": timezone_name,
        "zone": zone,
        "as_of": as_of,
        "sessions": sessions,
        "windows": windows,
        "rest_minutes": rest_minutes,
        "activity_kinds": activity_kinds,
        "max_distance_km": max_distance,
        "activities": activities,
    }


def local_time(value, zone):
    return value.astimezone(zone).isoformat()


def activity_plan(request):
    rest = None
    latest_end = max(session[1] for session in request["sessions"])
    required_start = latest_end + POST_WORK_BUFFER
    duration = timedelta(minutes=request["rest_minutes"])
    for start, end, label in sorted(request["windows"], key=lambda item: item[0]):
        candidate_start = max(start, required_start)
        candidate_end = candidate_start + duration
        if candidate_end <= end:
            rest = {
                "start": local_time(candidate_start, request["zone"]),
                "end": local_time(candidate_end, request["zone"]),
                "duration_minutes": request["rest_minutes"],
                "available_window_label": label,
                "basis": "earliest user-confirmed available window after the latest recorded work session and a 15 minute transition buffer",
                "medical_assessment": False,
            }
            break

    exclusions = {}
    candidates = []
    preferred_rank = {kind: index for index, kind in enumerate(request["activity_kinds"])}
    rest_start = datetime.fromisoformat(rest["start"]) if rest else None
    rest_end = datetime.fromisoformat(rest["end"]) if rest else None
    for activity in request["activities"]:
        reason = None
        if activity["kind"] not in preferred_rank:
            reason = "not_in_activity_preferences"
        elif not any(start <= activity["start"] and activity["end"] <= end
                     for start, end, _ in request["windows"]):
            reason = "outside_available_window"
        elif any(activity["start"] < end and start < activity["end"]
                 for start, end, _ in request["sessions"]):
            reason = "overlaps_work_session"
        elif rest_start and activity["start"].astimezone(timezone.utc) < rest_end.astimezone(timezone.utc) \
                and rest_start.astimezone(timezone.utc) < activity["end"].astimezone(timezone.utc):
            reason = "overlaps_rest_option"
        elif request["max_distance_km"] is not None and activity["distance_km"] is None:
            reason = "distance_unknown_under_distance_limit"
        elif request["max_distance_km"] is not None and activity["distance_km"] > request["max_distance_km"]:
            reason = "outside_distance_limit"
        elif activity["source_kind"] == "web" and request["as_of"] - activity["checked_at"] > SOURCE_MAX_AGE:
            reason = "web_source_older_than_24_hours"
        if reason:
            exclusions[reason] = exclusions.get(reason, 0) + 1
            continue

        freshness = "user_supplied_not_independently_verified"
        if activity["source_kind"] == "web":
            freshness = "user_supplied_web_reference_not_fetched_by_adapter"
        candidates.append({
            "name": activity["name"],
            "kind": activity["kind"],
            "start": local_time(activity["start"], request["zone"]),
            "end": local_time(activity["end"], request["zone"]),
            "location_label": activity["location_label"],
            "distance_km": activity["distance_km"],
            "source": {
                "kind": activity["source_kind"],
                "label": activity["source_label"],
                "url": activity["source_url"],
                "checked_at": local_time(activity["checked_at"], request["zone"]) if activity["checked_at"] else None,
                "verification": freshness,
            },
            "reservation_confirmed": False,
        })
    candidates.sort(key=lambda item: (
        preferred_rank[item["kind"]],
        item["distance_km"] if item["distance_km"] is not None else math.inf,
        item["start"],
        item["name"],
    ))
    return rest, candidates[:3], exclusions


def create_report(request, input_sha256, run_id=None, created_at=None):
    rest, activities, exclusions = activity_plan(request)
    return {
        "adapter_version": VERSION,
        "run_id": run_id or f"rest-{uuid4().hex}",
        "created_at": (created_at or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
        "input_sha256": input_sha256,
        "as_of": request["as_of"].isoformat(timespec="minutes"),
        "timezone": request["timezone_name"],
        "routine_basis": {
            "work_sessions_read": len(request["sessions"]),
            "latest_work_end": local_time(max(row[1] for row in request["sessions"]), request["zone"]),
            "record_sources": sorted({row[2] for row in request["sessions"]}),
        },
        "rest_option": rest,
        "nearby_activity_candidates": activities,
        "activity_exclusions_by_reason": exclusions,
        "limitations": [
            "Work sessions, availability, activity details and source labels are user-provided, not independently authenticated.",
            "The adapter does not fetch web pages or verify venue location, opening hours, current availability, route, or booking status.",
            "Suggestions are not medical advice or an exercise prescription.",
            "This local adapter run does not establish Familiar integration or demo readiness.",
        ],
        "network_calls": 0,
        "familiar_verified": False,
        "publish_state": "blocked",
    }


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    try:
        input_path = args.input.resolve(strict=True)
        output_path = args.out.resolve()
        require(input_path != output_path, "output must not overwrite input")
        raw = json.loads(input_path.read_text(encoding="utf-8"))
        request = validate_request(raw)
        report = create_report(request, sha256(input_path))
        output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return 0
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        print(f"blocked: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
