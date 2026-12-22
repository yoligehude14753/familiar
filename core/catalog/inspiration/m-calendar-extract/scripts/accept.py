#!/usr/bin/env python3
"""Acceptance check for the m-calendar-extract demo outputs.

Usage: python3 -I accept.py --outputs DIR
Reads every .ics and .md in DIR (the artifacts of one Familiar run) and checks them against the
fixture expectations of fixtures/demo (class-chat export 11-02..11-08, two posters, read-only calendar).
Prints one PASS/FAIL line per check, exits 0 only when every check passes. Standard library only.
"""
import argparse
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")
# fixtures/demo/materials/我的日程.ics (read-only): start in Asia/Shanghai, or date for all-day events.
EXISTING = (("2026-11-10 19:00", "瑜伽"), ("2026-11-10", "课后服务"), ("2026-11-14 15:00", "钢琴"),
            ("2026-11-18", "出差"), ("2026-11-21 10:00", "牙科"))


def unfold(raw: bytes) -> list[str]:
    text = raw.decode("utf-8")
    return text.replace("\r\n ", "").replace("\r\n\t", "").split("\r\n")


def parse_dt(prop: str, value: str):
    """Return (datetime in Asia/Shanghai, all_day) for a DTSTART/DTEND property."""
    params = dict(p.split("=", 1) for p in prop.split(";")[1:] if "=" in p)
    if params.get("VALUE") == "DATE" or re.fullmatch(r"\d{8}", value):
        return datetime.strptime(value, "%Y%m%d").replace(tzinfo=TZ), True
    if value.endswith("Z"):
        return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).astimezone(TZ), False
    zone = ZoneInfo(params["TZID"]) if "TZID" in params else TZ
    return datetime.strptime(value, "%Y%m%dT%H%M%S").replace(tzinfo=zone).astimezone(TZ), False


def parse_duration(value: str) -> timedelta:
    m = re.fullmatch(r"([+-]?)P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", value)
    if not m:
        raise ValueError(f"bad duration {value}")
    sign, w, d, h, mi, s = m.groups()
    delta = timedelta(weeks=int(w or 0), days=int(d or 0), hours=int(h or 0), minutes=int(mi or 0), seconds=int(s or 0))
    return -delta if sign == "-" else delta


def parse_events(lines: list[str]) -> list[dict]:
    events, current, alarm = [], None, None
    for line in lines:
        if line == "BEGIN:VEVENT":
            current = {"alarms": [], "props": {}}
        elif line == "END:VEVENT" and current is not None:
            events.append(current)
            current = None
        elif current is None:
            continue
        elif line == "BEGIN:VALARM":
            alarm = {}
        elif line == "END:VALARM":
            current["alarms"].append(alarm)
            alarm = None
        elif ":" in line:
            prop, value = line.split(":", 1)
            name = prop.split(";")[0].upper()
            target = alarm if alarm is not None else current["props"]
            target[name] = (prop, value)
    for ev in events:
        p = ev["props"]
        ev["start"], ev["all_day"] = parse_dt(*p["DTSTART"]) if "DTSTART" in p else (None, False)
        ev["end"] = parse_dt(*p["DTEND"])[0] if "DTEND" in p else None
        ev["summary"] = p.get("SUMMARY", ("", ""))[1].replace("\\n", "\n").replace("\\,", ",").replace("\\;", ";")
        ev["text"] = " ".join(p.get(k, ("", ""))[1] for k in ("SUMMARY", "DESCRIPTION", "LOCATION")).replace("\\,", ",")
        times = []
        for a in ev["alarms"]:
            prop, value = a.get("TRIGGER", ("", ""))
            if "VALUE=DATE-TIME" in prop.upper():
                times.append(parse_dt("DTSTART", value)[0])
            elif value and ev["start"] is not None:
                anchor = ev["end"] if "RELATED=END" in prop.upper() else ev["start"]
                times.append(anchor + parse_duration(value))
        ev["alarm_times"] = times
    return events


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--outputs", type=Path, required=True)
    out = ap.parse_args().outputs
    results = []

    def check(name, ok, detail=""):
        results.append(bool(ok))
        print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" | {detail}" if detail else ""))

    icss = sorted(out.glob("*.ics")) if out.is_dir() else []
    mds = sorted(out.glob("*.md")) if out.is_dir() else []
    check("outputs contain exactly one .ics", len(icss) == 1, ", ".join(p.name for p in icss) or "none")
    check("outputs contain a .md checklist", bool(mds), ", ".join(p.name for p in mds) or "none")
    if len(icss) != 1:
        print(f"RESULT {sum(results)}/{len(results)} passed")
        return 1
    raw = icss[0].read_bytes()
    physical = raw.split(b"\r\n")
    check("every line ends with CRLF", raw.endswith(b"\r\n") and b"\n" not in raw.replace(b"\r\n", b""))
    longest = max(len(x) for x in physical)
    check("physical lines <= 75 octets", longest <= 75, f"longest {longest}")
    lines = unfold(raw)
    check("VCALENDAR wrapper and VERSION:2.0", lines[0] == "BEGIN:VCALENDAR" and "END:VCALENDAR" in lines[-2:] and "VERSION:2.0" in lines)
    try:
        events = parse_events(lines)
    except (ValueError, KeyError) as exc:
        check("ICS events parse", False, str(exc))
        print(f"RESULT {sum(results)}/{len(results)} passed")
        return 1
    check("ICS events parse", all(e["start"] is not None for e in events))
    check("exactly 5 new VEVENTs (receipt, rope test, sports day, library talk, parents meeting)", len(events) == 5, f"{len(events)} found")
    uids = [e["props"].get("UID", ("", ""))[1] for e in events]
    check("UIDs present and unique", all(uids) and len(set(uids)) == len(uids))
    check("every VEVENT has DTSTAMP", all("DTSTAMP" in e["props"] for e in events))

    def find(day, timed=None):
        hits = [e for e in events if e["start"] and e["start"].date().isoformat() == day]
        if timed is not None:
            hits = [e for e in hits if e["all_day"] != timed]
        return hits[0] if len(hits) == 1 else None

    receipt, rope = find("2026-11-11"), find("2026-11-13")
    check("receipt: all-day 2026-11-11, DTEND 2026-11-12", receipt and receipt["all_day"] and receipt["end"].date().isoformat() == "2026-11-12"
          and "回执" in receipt["text"])
    check("rope test: all-day 2026-11-13, DTEND 2026-11-14", rope and rope["all_day"] and rope["end"].date().isoformat() == "2026-11-14"
          and "跳绳" in rope["text"])
    sports = find("2026-11-14")
    check("sports day: 2026-11-14 08:00-11:30 Asia/Shanghai", sports and not sports["all_day"]
          and sports["start"].strftime("%H:%M") == "08:00" and sports["end"] and sports["end"].strftime("%Y-%m-%d %H:%M") == "2026-11-14 11:30")
    check("sports day text carries poster facts (东操场, 校服/小黄帽, 水杯)", sports and "东操场" in sports["text"]
          and ("小黄帽" in sports["text"] or "校服" in sports["text"]) and "水杯" in sports["text"])
    talk = find("2026-11-15")
    check("library talk: 2026-11-15 14:30-15:30", talk and not talk["all_day"] and talk["start"].strftime("%H:%M") == "14:30"
          and talk["end"] and talk["end"].strftime("%H:%M") == "15:30")
    check("library talk is STATUS:TENTATIVE", talk and talk["props"].get("STATUS", ("", ""))[1] == "TENTATIVE")
    meeting = find("2026-11-18")
    check("parents meeting: 2026-11-18 18:30-20:00", meeting and not meeting["all_day"] and meeting["start"].strftime("%H:%M") == "18:30"
          and meeting["end"] and meeting["end"].strftime("%H:%M") == "20:00")
    check("parents meeting notes the conflict with 杭州出差", meeting and "出差" in meeting["text"] and "冲突" in meeting["text"])

    starts = {e["start"].date().isoformat() for e in events if e["start"]}
    check("no event for after-school signup 11-10 (already in calendar)", "2026-11-10" not in starts)
    check("no event for expired questionnaire 11-01 or wrong-group trip 11-12", not starts & {"2026-11-01", "2026-11-12"})
    # Existing read-only calendar: (start date, keyword). A new event duplicating one of them is a failure.
    def slot(e):
        return e["start"].strftime("%Y-%m-%d") if e["all_day"] else e["start"].strftime("%Y-%m-%d %H:%M")
    copied = [e["summary"] for e in events for when, word in EXISTING
              if e["start"] and (slot(e) == when or word in e["summary"] and e["start"].strftime("%Y-%m-%d") == when[:10] and e["all_day"] == (len(when) == 10))]
    check("existing calendar events are not duplicated", not copied, ", ".join(copied))

    def eve_alarm(ev):
        if not ev:
            return False
        target = (ev["start"] - timedelta(days=1)).replace(hour=20, minute=0, second=0)
        return any(t == target for t in ev["alarm_times"])

    for label, ev in (("receipt", receipt), ("rope test", rope), ("sports day", sports)):
        shown = ", ".join(t.strftime("%m-%d %H:%M") for t in ev["alarm_times"]) if ev else "missing"
        check(f"{label}: reminder at previous day 20:00", eve_alarm(ev), shown)
    check("library talk: reminder at booking opening 2026-11-12 10:00", talk and
          any(t.strftime("%Y-%m-%d %H:%M") == "2026-11-12 10:00" for t in talk["alarm_times"]))
    check("parents meeting: all reminders before trip starts 2026-11-18 00:00", meeting and meeting["alarm_times"]
          and all(t < datetime(2026, 11, 18, tzinfo=TZ) for t in meeting["alarm_times"]))
    check("every VALARM has ACTION:DISPLAY and DESCRIPTION", all(a.get("ACTION", ("", ""))[1] == "DISPLAY" and a.get("DESCRIPTION")
                                                              for e in events for a in e["alarms"]) and all(e["alarms"] for e in events))
    check("every event description cites its source", all(re.search(r"班级群|海报|老师|\.txt|\.png", e["props"].get("DESCRIPTION", ("", ""))[1])
                                                         for e in events))

    md = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in mds)
    check("checklist lists the conflict (家长会 and 出差)", "家长会" in md and "出差" in md and "冲突" in md.replace("Conflicts", "冲突"))
    check("checklist marks after-school signup as already in calendar", "课后服务" in md)
    check("checklist records skipped questionnaire and wrong-group trip", "问卷" in md and ("研学" in md or "科技馆" in md or "五班" in md or "二（5）班" in md))
    passed = sum(results)
    print(f"RESULT {passed}/{len(results)} passed")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
