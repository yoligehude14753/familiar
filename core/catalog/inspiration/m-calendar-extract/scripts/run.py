"""Render reviewed calendar items as Markdown and RFC5545 ICS. Run: python3 -I run.py INPUT.json --out EMPTY_DIR. Python 3.11+, standard library only."""
import argparse
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import re


def escape(value):
    return (str(value).replace("\\", "\\\\").replace("\r\n", "\n").replace("\r", "\n")
            .replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n"))


def fold(line):
    chunks, current, limit = [], "", 75
    for char in line:
        if len((current + char).encode("utf-8")) > limit:
            chunks.append(current)
            current = " "
            limit = 75
        current += char
    chunks.append(current)
    return "\r\n".join(chunks)


def build(data):
    events = data.get("events")
    if not isinstance(events, list) or not events:
        raise ValueError("events must be a non-empty list of reviewed event objects")
    checked, lines = [], ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Familiar//Reviewed calendar draft//EN", "CALSCALE:GREGORIAN"]
    uids = set()
    for event in events:
        if not isinstance(event, dict):
            raise ValueError("each event must be an object")
        for key in ("title", "start", "end", "timezone", "source"):
            if not isinstance(event.get(key), str) or not event[key].strip():
                raise ValueError(f"event missing {key}")
        event_id = event.get("event_id")
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValueError("event_id must be a stable source event key across rescheduling")
        try:
            zone = ZoneInfo(event["timezone"])
            all_day = event.get("all_day", False)
            if type(all_day) is not bool:
                raise ValueError("all_day must be boolean")
            if all_day:
                start, end = datetime.fromisoformat(event["start"]), datetime.fromisoformat(event["end"])
                if start.time() != datetime.min.time() or end.time() != datetime.min.time() or end.date() <= start.date():
                    raise ValueError("all-day end must be an exclusive later date")
                start_line = "DTSTART;VALUE=DATE:" + start.strftime("%Y%m%d")
                end_line = "DTEND;VALUE=DATE:" + end.strftime("%Y%m%d")
                shown_start, shown_end = event["start"], event["end"]
            else:
                start = datetime.fromisoformat(event["start"])
                end = datetime.fromisoformat(event["end"])
                if start.tzinfo is None or end.tzinfo is None or end <= start:
                    raise ValueError("start/end require offsets and end must follow start")
                if start.astimezone(zone).replace(tzinfo=None) != start.replace(tzinfo=None) or end.astimezone(zone).replace(tzinfo=None) != end.replace(tzinfo=None):
                    raise ValueError("ISO offsets disagree with declared IANA timezone")
                start_line = "DTSTART:" + start.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                end_line = "DTEND:" + end.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                shown_start, shown_end = event["start"], event["end"]
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError(f"invalid date or IANA timezone: {exc}") from exc
        uid = hashlib.sha256(event_id.encode("utf-8")).hexdigest()[:24] + "@familiar.local"
        if uid in uids:
            raise ValueError("duplicate event identity detected")
        uids.add(uid)
        lines.extend(["BEGIN:VEVENT", "UID:" + uid, "DTSTAMP:" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
                      start_line, end_line, "SUMMARY:" + escape(event["title"]),
                      "DESCRIPTION:" + escape("Source: " + event["source"] + ("\n" + event.get("notes", "") if event.get("notes") else ""))])
        if event.get("location"):
            lines.append("LOCATION:" + escape(event["location"]))
        status = event.get("status", "CONFIRMED")
        if status not in ("CONFIRMED", "TENTATIVE"):
            raise ValueError("status must be CONFIRMED or TENTATIVE")
        lines.extend(["STATUS:" + status, "TRANSP:" + ("TRANSPARENT" if status == "TENTATIVE" or all_day else "OPAQUE")])
        anchor = start.replace(tzinfo=zone) if all_day else start
        fired = []
        for trigger in event.get("reminders", []):
            if isinstance(trigger, str) and re.fullmatch(r"-P(?:[0-9]+D)?(?:T(?:[0-9]+H)?(?:[0-9]+M)?(?:[0-9]+S)?)?", trigger) and trigger != "-P":
                m = re.fullmatch(r"-P(?:([0-9]+)D)?(?:T(?:([0-9]+)H)?(?:([0-9]+)M)?(?:([0-9]+)S)?)?", trigger)
                d, h, mi, se = (int(x or 0) for x in m.groups())
                at = anchor - timedelta(days=d, hours=h, minutes=mi, seconds=se)
                trigger_line = "TRIGGER:" + trigger
            elif isinstance(trigger, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?[+-]\d{2}:\d{2}", trigger):
                at = datetime.fromisoformat(trigger)
                trigger_line = "TRIGGER;VALUE=DATE-TIME:" + at.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            else:
                raise ValueError("reminders must be negative RFC5545 durations or ISO datetimes with offset")
            if at >= (end.replace(tzinfo=zone) if all_day else end):
                raise ValueError(f"reminder {trigger} fires after the event ends")
            fired.append(at.astimezone(zone).strftime("%Y-%m-%d %H:%M"))
            lines.extend(["BEGIN:VALARM", "ACTION:DISPLAY", trigger_line,
                          "DESCRIPTION:" + escape(event["title"]), "END:VALARM"])
        lines.append("END:VEVENT")
        checked.append(f"- {event['title']} | {shown_start} to {shown_end} [{event['timezone']}] | {status} | reminders: {', '.join(fired) or 'none'} | source: {event['source']}")
    lines.append("END:VCALENDAR")
    md = ["# Reviewed calendar draft", "", "## New events", "", *checked]
    for key, heading in (("conflicts", "Conflicts"), ("already_in_calendar", "Already in calendar"),
                         ("skipped", "Skipped"), ("needs_confirmation", "Needs confirmation")):
        rows = data.get(key) or []
        if not isinstance(rows, list) or not all(isinstance(r, dict) and r.get("title") and r.get("reason") for r in rows):
            raise ValueError(f"{key} must be a list of objects with title and reason")
        md += ["", "## " + heading, ""]
        md += [f"- {r['title']} | {r['reason']}" + (f" | source: {r['source']}" if r.get("source") else "") for r in rows] or ["- none"]
    return "\n".join(md) + "\n", "\r\n".join(fold(x) for x in lines) + "\r\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        data = json.loads(args.input.read_text(encoding="utf-8"))
        if not data.get("source_materials"):
            raise ValueError("source_materials must identify the reviewed input files")
        md, ics = build(data)
        if args.out.exists() and (not args.out.is_dir() or any(args.out.iterdir())):
            raise ValueError(f"{args.out} must be a new or empty directory")
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "calendar.md").write_text(md, encoding="utf-8")
        (args.out / "calendar.ics").write_bytes(ics.encode("utf-8"))
        print(json.dumps({"status": "draft_created", "outputs": [str(args.out / "calendar.md"), str(args.out / "calendar.ics")], "calendar_write": False}))
    except (ValueError, OSError, TypeError) as exc:
        parser.exit(2, f"blocked: {exc}\n")


if __name__ == "__main__":
    main()
