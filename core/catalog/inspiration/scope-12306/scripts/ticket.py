#!/usr/bin/env python3
"""Offline validator for authorized train-query evidence; never contacts 12306."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit

SKILL_ID = "scope-12306"
VERSION = "1.0.0"
SEAT_RE = re.compile(r"^[\w一-鿿][\w一-鿿 -]{0,31}$", re.UNICODE)
ALIAS_RE = re.compile(r"^traveler-[1-9][0-9]{0,2}$")
TIME_RE = re.compile(r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,100}$")


CN_TZ = timezone(timedelta(hours=8))


class InputError(ValueError):
    pass


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def fail(message: str):
    raise InputError(message)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            fail(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def no_constant(value):
    fail(f"non-finite JSON value: {value}")


def read_json(path: Path) -> tuple[dict, str]:
    try:
        raw = path.read_bytes()
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object, parse_constant=no_constant)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InputError(f"cannot read UTF-8 JSON: {path.name}") from exc
    if not isinstance(value, dict):
        fail("top-level JSON value must be an object")
    return value, digest(raw)


def nonempty(value, where: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        fail(f"{where}: expected a trimmed nonempty string")
    return value


def timestamp(value, where: str) -> datetime:
    if not isinstance(value, str):
        fail(f"{where}: expected timezone-aware ISO timestamp")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise InputError(f"{where}: invalid ISO timestamp") from exc
    if result.utcoffset() is None:
        fail(f"{where}: timezone is required")
    return result


def iso_date(value, where: str) -> date:
    if not isinstance(value, str):
        fail(f"{where}: expected YYYY-MM-DD")
    try:
        result = date.fromisoformat(value)
    except ValueError as exc:
        raise InputError(f"{where}: invalid YYYY-MM-DD") from exc
    if result.isoformat() != value:
        fail(f"{where}: expected YYYY-MM-DD")
    return result


def exact_keys(data: dict, allowed: set[str], where: str) -> None:
    extra = set(data) - allowed
    if extra:
        fail(f"{where}: unsupported fields: {', '.join(sorted(extra))}")


def validate_request(data: dict) -> dict:
    exact_keys(data, {"schema_version", "passengers", "travel_date", "origin", "destination", "seat_preferences", "deadline",
                      "depart_after", "depart_before"}, "request")
    if type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        fail("schema_version must be integer 1")
    passengers = data.get("passengers")
    if not isinstance(passengers, list) or not passengers or len(passengers) > 10:
        fail("passengers must contain 1 to 10 local aliases")
    if any(not isinstance(item, str) or not ALIAS_RE.fullmatch(item) for item in passengers):
        fail("passengers may contain only traveler-N aliases, never names or identity data")
    if len(set(passengers)) != len(passengers):
        fail("passengers aliases must be unique")
    travel = iso_date(data.get("travel_date"), "travel_date")
    origin = nonempty(data.get("origin"), "origin")
    destination = nonempty(data.get("destination"), "destination")
    if origin == destination:
        fail("origin and destination must differ")
    preferences = data.get("seat_preferences")
    if not isinstance(preferences, list) or not preferences or len(preferences) > 12:
        fail("seat_preferences must contain 1 to 12 explicit seat names")
    if any(not isinstance(item, str) or not SEAT_RE.fullmatch(item) for item in preferences):
        fail("seat_preferences contain an invalid name")
    if len(set(preferences)) != len(preferences):
        fail("seat_preferences must be unique")
    deadline = timestamp(data.get("deadline"), "deadline")
    if deadline <= datetime.now(timezone.utc):
        fail("deadline must be in the future")
    window = {}
    for key in ("depart_after", "depart_before"):
        if key in data:
            if not isinstance(data[key], str) or not TIME_RE.fullmatch(data[key]):
                fail(f"{key}: expected HH:MM")
            window[key] = data[key]
    if len(window) == 2 and window["depart_after"] >= window["depart_before"]:
        fail("depart_after must be earlier than depart_before")
    return {"schema_version": 1, "passenger_count": len(passengers), "travel_date": travel.isoformat(),
            "origin": origin, "destination": destination, "seat_preferences": preferences,
            "deadline": deadline.isoformat(), **window}


def verified_source(source, observed: datetime, now: datetime, age_minutes: int) -> list[str]:
    reasons = []
    if not isinstance(source, dict):
        return ["source_missing"]
    exact_keys(source, {"url", "observed_at", "verified", "authorization"}, "source")
    auth = source.get("authorization")
    if isinstance(auth, dict):
        exact_keys(auth, {"permission", "reference"}, "source.authorization")
    url = source.get("url")
    try:
        parsed = urlsplit(url) if isinstance(url, str) else None
        valid_url = (parsed is not None and parsed.scheme == "https" and parsed.hostname is not None
                     and (parsed.hostname == "12306.cn" or parsed.hostname.endswith(".12306.cn"))
                     and parsed.username is None and parsed.password is None and parsed.port in (None, 443)
                     and not parsed.fragment)
    except ValueError:
        valid_url = False
    if not valid_url:
        reasons.append("direct_12306_source_required")
    if source.get("verified") is not True:
        reasons.append("source_not_reviewed")
    auth = source.get("authorization")
    if (not isinstance(auth, dict) or auth.get("permission") not in ("private-authorized", "public-approved")
            or not isinstance(auth.get("reference"), str) or not auth["reference"].strip()):
        reasons.append("source_authorization_missing")
    try:
        source_time = timestamp(source.get("observed_at"), "source.observed_at")
    except InputError:
        reasons.append("source_time_missing_or_invalid")
    else:
        if source_time != observed:
            reasons.append("source_time_mismatch")
        if source_time > now:
            reasons.append("future_observation")
        elif now - source_time > timedelta(minutes=age_minutes):
            reasons.append("query_stale")
    return reasons


def money(value, where: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        fail(f"{where}: expected nonnegative decimal or null")
    try:
        amount = Decimal(str(value))
    except InvalidOperation as exc:
        raise InputError(f"{where}: invalid decimal") from exc
    if not amount.is_finite() or amount < 0 or amount != amount.quantize(Decimal("0.01")):
        fail(f"{where}: expected finite nonnegative amount with at most two decimals")
    return format(amount.quantize(Decimal("0.01")), "f")


def review_results(data: dict, request: dict, request_hash: str, now: datetime, age_minutes: int) -> dict:
    exact_keys(data, {"schema_version", "request_sha256", "queried_at", "source", "trains", "raw"}, "results")
    raw = data.get("raw")
    if raw is not None and (not isinstance(raw, dict) or set(raw) != {"file", "sha256"}
                            or not isinstance(raw["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", raw["sha256"])):
        fail("raw: expected {file, sha256} of the saved official responses")
    if type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        fail("results schema_version must be integer 1")
    if data.get("request_sha256") != request_hash:
        fail("results request_sha256 must match the exact request file")
    queried = timestamp(data.get("queried_at"), "queried_at")
    trains = data.get("trains")
    if not isinstance(trains, list) or len(trains) > 500:
        fail("trains must be an array of at most 500 candidates")
    ids = set()
    rows = []
    for index, item in enumerate(trains):
        where = f"trains[{index}]"
        if not isinstance(item, dict):
            fail(f"{where}: expected object")
        exact_keys(item, {"id", "train_no", "origin", "destination", "travel_date", "departure_at", "arrival_at", "availability", "queried_at", "source", "seats"}, where)
        candidate_id = nonempty(item.get("id"), f"{where}.id")
        if candidate_id in ids:
            fail("candidate ids must be unique")
        ids.add(candidate_id)
        train_no = nonempty(item.get("train_no"), f"{where}.train_no")
        origin = nonempty(item.get("origin"), f"{where}.origin")
        destination = nonempty(item.get("destination"), f"{where}.destination")
        travel = iso_date(item.get("travel_date"), f"{where}.travel_date")
        departure = timestamp(item.get("departure_at"), f"{where}.departure_at")
        arrival = timestamp(item.get("arrival_at"), f"{where}.arrival_at")
        if arrival <= departure:
            fail(f"{where}: arrival_at must be after departure_at")
        availability = item.get("availability")
        if availability not in ("available", "waitlist", "sold_out", "unknown"):
            fail(f"{where}.availability: invalid state")
        seats = item.get("seats")
        if not isinstance(seats, list):
            fail(f"{where}.seats: expected array")
        seen_seats = set()
        selected_seats = []
        for seat in seats:
            if not isinstance(seat, dict):
                fail(f"{where}.seats: expected objects")
            exact_keys(seat, {"type", "remaining", "shown", "fare"}, f"{where}.seats")
            seat_name = nonempty(seat.get("type"), f"{where}.seats.type")
            if seat_name in seen_seats:
                fail(f"{where}.seats: duplicate seat type")
            seen_seats.add(seat_name)
            remaining = seat.get("remaining")
            if remaining is not None and (type(remaining) is not int or remaining < 0):
                fail(f"{where}.seats.remaining: expected nonnegative integer or null")
            fare = seat.get("fare")
            if not isinstance(fare, dict):
                fail(f"{where}.seats.fare: expected object")
            exact_keys(fare, {"amount", "currency"}, f"{where}.seats.fare")
            amount = money(fare.get("amount"), f"{where}.seats.fare.amount")
            currency = fare.get("currency")
            if currency is not None and (not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency)):
                fail(f"{where}.seats.fare.currency: expected ISO currency code or null")
            shown = seat.get("shown")
            if shown is not None and (not isinstance(shown, str) or len(shown) > 8):
                fail(f"{where}.seats.shown: expected the short text 12306 displayed")
            if seat_name in request["seat_preferences"]:
                selected_seats.append({"type": seat_name, "remaining": remaining, "shown": shown,
                                       "fare": amount or "N/A", "currency": currency or "N/A"})
        reasons = []
        if origin != request["origin"] or destination != request["destination"]:
            reasons.append("route_mismatch")
        if travel.isoformat() != request["travel_date"]:
            reasons.append("travel_date_mismatch")
        if departure.date() != travel:
            reasons.append("departure_date_mismatch")
        if departure <= now:
            reasons.append("train_already_departed")
        clock = departure.astimezone(CN_TZ).strftime("%H:%M")
        if clock < request.get("depart_after", "00:00") or clock > request.get("depart_before", "23:59"):
            reasons.append("outside_time_window")
        if not selected_seats:
            reasons.append("preferred_seat_missing")
        if availability == "waitlist":
            reasons.append("waitlist_not_confirmed_ticket")
        elif availability == "sold_out":
            reasons.append("sold_out")
        elif availability == "unknown":
            reasons.append("availability_unknown")
        seat_reasons = []
        for seat in selected_seats:
            problems = []
            if seat["fare"] == "N/A":
                problems.append("fare_missing")
            if seat["currency"] == "N/A":
                problems.append("currency_missing")
            if seat["remaining"] is None and seat["shown"] == "有":
                # 12306 shows 有 when seats are ample but gives no exact count; that is available, not unknown.
                pass
            elif seat["remaining"] is None:
                problems.append("seat_count_unknown")
            elif seat["remaining"] == 0:
                problems.append("preferred_seat_unavailable")
            elif seat["remaining"] < request["passenger_count"]:
                problems.append("insufficient_seats_for_passengers")
            seat["usable"] = not problems
            seat_reasons.append(problems)
        # Seat preferences are alternatives: one fully usable preferred seat is enough for the candidate.
        if seat_reasons and all(seat_reasons):
            for problems in seat_reasons:
                reasons.extend(problems)
        try:
            candidate_queried = timestamp(item.get("queried_at"), f"{where}.queried_at")
        except InputError:
            reasons.append("candidate_query_time_missing_or_invalid")
            candidate_queried = None
        if candidate_queried is not None and candidate_queried != queried:
            reasons.append("candidate_query_time_mismatch")
        if candidate_queried is not None and candidate_queried > now:
            reasons.append("future_observation")
        elif candidate_queried is not None and now - candidate_queried > timedelta(minutes=age_minutes):
            reasons.append("query_stale")
        if item.get("source") != data.get("source"):
            reasons.append("candidate_source_mismatch")
        reasons.extend(verified_source(data.get("source"), queried, now, age_minutes))
        rows.append({"id": candidate_id, "train_no": train_no, "origin": origin, "destination": destination,
                     "travel_date": travel.isoformat(), "departure_at": departure.isoformat(),
                     "arrival_at": arrival.isoformat(), "availability": availability,
                     "preferred_seats": selected_seats, "status": "eligible_for_confirmation" if not reasons else "blocked",
                     "reasons": list(dict.fromkeys(reasons))})
    return {"status": "candidates_available" if any(r["status"] == "eligible_for_confirmation" for r in rows) else "blocked",
            "queried_at": queried.isoformat(), "candidate_count": len(rows), "candidates": rows,
            "notice": "Eligibility is evidence-structure review only. No booking has been submitted or reserved."}


def preflight(confirmations: dict, reviewed: dict, candidate_id: str) -> dict:
    candidate = next((row for row in reviewed["candidates"] if row["id"] == candidate_id), None)
    if candidate is None:
        fail("candidate_id does not identify a reviewed candidate")
    if not isinstance(confirmations, dict):
        fail("confirmation: expected object")
    required = ("passenger_reviewed", "itinerary_reviewed", "seat_and_fare_reviewed", "user_confirmed")
    exact_keys(confirmations, set(required), "confirmation")
    if any(type(confirmations.get(key)) is not bool for key in required):
        fail("confirmation fields must be booleans")
    if any(confirmations[key] is not True for key in required):
        return {"status": "blocked_confirmation_required", "candidate_id": candidate_id,
                "missing_confirmations": [key for key in required if confirmations[key] is not True],
                "order_id": None, "submitted": False}
    if candidate["status"] != "eligible_for_confirmation":
        return {"status": "blocked_candidate_not_eligible", "candidate_id": candidate_id,
                "reasons": candidate["reasons"], "order_id": None, "submitted": False}
    return {"status": "ready_for_user_confirmation", "candidate_id": candidate_id,
            "order_id": None, "submitted": False,
            "next_step": "User must review and submit only in the authorized official 12306 flow."}


BASE = "https://kyfw.12306.cn/otn"
QUERY_PATH = "leftTicket/queryG"
# Seat columns of the public leftTicket row and the fare codes of queryTicketPrice for the same seat.
SEAT_COLUMNS = {"商务座": (32, "A9"), "一等座": (31, "M"), "二等座": (30, "O"), "软卧": (23, "A4"),
                "硬卧": (28, "A3"), "硬座": (29, "A1"), "无座": (26, "WZ")}


class Official:
    """Read-only client for the public 12306 left-ticket query; keeps every response body verbatim."""

    def __init__(self, timeout: float = 15.0):
        import http.cookiejar
        import urllib.request
        self.request = urllib.request
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.timeout = timeout
        self.log: list[dict] = []

    def get(self, path: str, params: dict | None = None) -> bytes:
        from urllib.parse import urlencode
        url = f"{BASE}/{path}" + (f"?{urlencode(params)}" if params else "")
        req = self.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": f"{BASE}/leftTicket/init"})
        with self.opener.open(req, timeout=self.timeout) as resp:
            body = resp.read()
        self.log.append({"url": url, "fetched_at": datetime.now(timezone.utc).isoformat(), "sha256": digest(body),
                         "body": body.decode("utf-8", "replace") if not path.endswith(".js") else None})
        return body


def resolve_stations(client: Official, names: list[str]) -> dict[str, str]:
    text = client.get("resources/js/framework/station_name.js").decode("utf-8")
    table = {}
    for item in text.split("@")[1:]:
        parts = item.split("|")
        if len(parts) > 2:
            table[parts[1]] = parts[2]
    missing = [name for name in names if name not in table]
    if missing:
        fail(f"station name not found in 12306 station list: {', '.join(missing)}")
    return {name: table[name] for name in names}


def official_json(body: bytes, where: str) -> dict:
    try:
        value = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InputError(f"{where}: 12306 did not return JSON (login wall or rate limit)") from exc
    if not isinstance(value, dict):
        fail(f"{where}: unexpected 12306 response")
    return value


def clock_minutes(text: str) -> int | None:
    """12306 的 HH:MM 换成分钟数。跨午夜车次它给 24:00（甚至更大），strptime 认不得，所以不走 strptime。"""
    m = re.fullmatch(r"(\d{1,2}):([0-5]\d)", text.strip()) if isinstance(text, str) else None
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


def window_min(request: dict, key: str, default: int) -> int:
    return clock_minutes(request[key]) if key in request else default


def row_times(f: list[str]):
    """(发车时刻, 到站时刻, 发车分钟数)；读不懂返回 None。发车 = 当天 0 点 + 时长，24:00 自然落到次日 0 点。"""
    depart_min, run_min = clock_minutes(f[8]), clock_minutes(f[10])
    try:
        day = datetime.strptime(f[13], "%Y%m%d").replace(tzinfo=CN_TZ)
    except ValueError:
        return None
    if depart_min is None or run_min is None:
        return None
    start = day + timedelta(minutes=depart_min)
    return start, start + timedelta(minutes=run_min), depart_min


def window_summary(request: dict, results: dict, limit: int = 3000) -> str:
    """窗口内（起止站、发车时段都符合）车次的纯文本摘要，按发车时间排序，≤limit 字节；全量仍在 RESULTS.json。"""
    rows = []
    for t in results["trains"]:
        if t["origin"] != request["origin"] or t["destination"] != request["destination"]:
            continue
        start = datetime.fromisoformat(t["departure_at"])
        minutes = int((start - datetime.fromisoformat(request["travel_date"] + "T00:00:00+08:00")).total_seconds() // 60)
        if not window_min(request, "depart_after", 0) <= minutes <= window_min(request, "depart_before", 23 * 60 + 59):
            continue
        seats = " ".join(f"{s['type']}{s['shown'] or '-'}" + (f"¥{s['fare']['amount']}" if s["fare"]["amount"] else "") for s in t["seats"])
        arrive = datetime.fromisoformat(t["arrival_at"])
        nxt = "+1" if arrive.date() > start.date() else ""
        rows.append((start, f"{t['train_no']} {start:%H:%M}→{arrive:%H:%M}{nxt} {seats} [{t['availability']}]"))
    rows.sort(key=lambda r: r[0])
    head = (f"窗口内车次 {len(rows)} 趟（{request['origin']}→{request['destination']} {request['travel_date']} "
            f"{request.get('depart_after', '00:00')}–{request.get('depart_before', '23:59')}，按发车时间；完整数据在 --out 文件）")
    out, size = [head], len(head.encode("utf-8"))
    for i, (_, line) in enumerate(rows):
        extra = len(line.encode("utf-8")) + 1
        if size + extra > limit - 120:
            out.append(f"…还有 {len(rows) - i} 趟没列，读 --out 文件")
            break
        out.append(line)
        size += extra
    return "\n".join(out)


def query_official(request: dict, request_hash: str, client: Official) -> dict:
    codes = resolve_stations(client, [request["origin"], request["destination"]])
    client.get("leftTicket/init")
    params = {"leftTicketDTO.train_date": request["travel_date"], "leftTicketDTO.from_station": codes[request["origin"]],
              "leftTicketDTO.to_station": codes[request["destination"]], "purpose_codes": "ADULT"}
    path = QUERY_PATH
    for _ in range(2):
        data = official_json(client.get(path, params), "leftTicket")
        if data.get("status") is False and isinstance(data.get("c_url"), str) and data["c_url"].startswith("leftTicket/"):
            path = data["c_url"]
            continue
        break
    result = (data.get("data") or {}).get("result") if isinstance(data.get("data"), dict) else None
    names = (data.get("data") or {}).get("map") or {}
    if not isinstance(result, list):
        fail("12306 query returned no result list; it may require login or be rate limited")
    queried = datetime.now(timezone.utc).replace(microsecond=0)
    source = {"url": f"{BASE}/{path}", "observed_at": queried.isoformat(), "verified": True,
              "authorization": {"permission": "public-approved",
                                "reference": "12306 public left-ticket query without login; read only, no order submitted"}}
    trains = []
    for row in result:
        f = row.split("|")
        if len(f) < 33:
            continue
        times = row_times(f)
        if times is None:  # 12306 给了读不懂的日期/时刻：跳过这一行，不让一行坏数据拖垮整次查询
            continue
        start, arrive, depart_min = times
        in_window = window_min(request, "depart_after", 0) <= depart_min <= window_min(request, "depart_before", 23 * 60 + 59)
        fares = {}
        if in_window and f[1] == "预订" and f[11] == "Y":
            price = official_json(client.get("leftTicket/queryTicketPrice", {
                "train_no": f[2], "from_station_no": f[16], "to_station_no": f[17], "seat_types": f[35],
                "train_date": request["travel_date"]}), "queryTicketPrice")
            fares = price.get("data") if isinstance(price.get("data"), dict) else {}
        seats = []
        for name, (column, code) in SEAT_COLUMNS.items():
            shown = f[column].strip()
            if not shown:
                continue
            remaining = int(shown) if shown.isdigit() else (0 if shown == "无" else None)
            fare = fares.get(code)
            amount = fare.lstrip("¥") if isinstance(fare, str) and fare.startswith("¥") else None
            seats.append({"type": name, "remaining": remaining, "shown": shown,
                          "fare": {"amount": amount, "currency": "CNY" if amount else None}})
        preferred = [s for s in seats if s["type"] in request["seat_preferences"]]
        if f[11] != "Y" or f[1] != "预订":
            availability = "unknown"
        elif any(s["remaining"] or s["shown"] == "有" for s in preferred):
            availability = "available"
        elif preferred and any(s["shown"] == "候补" for s in preferred):
            availability = "waitlist"
        elif preferred:
            availability = "sold_out"
        else:
            availability = "unknown"
        trains.append({"id": f"{f[3]}-{f[6]}-{f[7]}-{f[13]}", "train_no": f[3], "origin": names.get(f[6], f[6]),
                       "destination": names.get(f[7], f[7]), "travel_date": request["travel_date"],
                       "departure_at": start.isoformat(), "arrival_at": arrive.isoformat(),
                       "availability": availability, "queried_at": queried.isoformat(), "source": source,
                       "seats": seats})
    return {"schema_version": 1, "request_sha256": request_hash, "queried_at": queried.isoformat(),
            "source": source, "trains": trains}


def write_report(report: dict, out: Path | None, protected: list[Path]):
    if out is None:
        sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
        return
    resolved = out.resolve()
    if any(resolved == p.resolve() for p in protected):
        fail("output must not overwrite an input")
    if not out.parent.is_dir():
        fail("output directory must already exist")
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def add_evidence(report: dict, args, input_path: Path, input_hash: str, mode: str):
    command = ["python3", "-B", "-I", "scripts/ticket.py", mode,
               "--input", "INPUT_JSON", "--run-id", args.run_id]
    if hasattr(args, "request"):
        command += ["--request", "REQUEST_JSON", "--max-age-minutes", str(args.max_age_minutes)]
    if hasattr(args, "candidate_id"):
        command += ["--candidate-id", args.candidate_id, "--confirmation", "CONFIRMATION_JSON"]
    if args.out:
        command += ["--out", "REPORT_JSON"]
    report.update({"skill_id": SKILL_ID, "adapter_version": VERSION, "run_id": args.run_id,
                   "executed_at": datetime.now(timezone.utc).isoformat(),
                   "input": {"name": input_path.name, "sha256": input_hash},
                   "adapter_sha256": digest(Path(__file__).read_bytes()), "command": command,
                   "validation_scope": "offline structure and evidence assertions only",
                   "artifacts": ["REPORT_JSON"] if args.out else [], "familiar_verified": False, "recording": None,
                   "limits": ["Authorization and review flags are caller assertions, not independently verified.",
                              "No live query, booking submission, payment, notification, or Familiar execution is performed."]})


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Offline ticket-evidence validation; no network or booking actions")
    sub = parser.add_subparsers(dest="mode", required=True)
    query = sub.add_parser("query", help="read-only public 12306 query; writes RESULTS and the verbatim responses")
    query.add_argument("--input", type=Path, required=True)
    query.add_argument("--out", type=Path, required=True)
    query.add_argument("--raw-out", type=Path, required=True)
    query.add_argument("--run-id", required=True)
    for mode in ("validate-request", "review-results", "booking-preflight"):
        command = sub.add_parser(mode)
        command.add_argument("--input", type=Path, required=True)
        command.add_argument("--out", type=Path)
        command.add_argument("--run-id", required=True)
        if mode != "validate-request":
            command.add_argument("--request", type=Path, required=True)
            command.add_argument("--max-age-minutes", type=int, default=5)
        if mode == "booking-preflight":
            command.add_argument("--candidate-id", required=True)
            command.add_argument("--confirmation", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if not RUN_ID_RE.fullmatch(args.run_id):
            fail("run-id must be a short identifier without paths")
        data, input_hash = read_json(args.input)
        protected = [args.input]
        if args.mode == "query":
            request = validate_request(data)
            for target in (args.out, args.raw_out):
                if not target.parent.is_dir() or target.resolve() == args.input.resolve():
                    fail("query outputs need an existing directory and must not overwrite the request")
            client = Official()
            try:
                results = query_official(request, input_hash, client)
            except OSError as exc:
                raise InputError(f"12306 connection failed: {exc.__class__.__name__}") from exc
            raw = {"run_id": args.run_id, "request_sha256": input_hash, "responses": client.log,
                   "notice": "Verbatim public 12306 responses. Read only; no login, booking, queue or payment."}
            raw_bytes = (json.dumps(raw, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            args.raw_out.write_bytes(raw_bytes)
            results["raw"] = {"file": args.raw_out.name, "sha256": digest(raw_bytes)}
            args.out.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(json.dumps({"status": "queried", "queried_at": results["queried_at"], "trains": len(results["trains"]),
                              "fare_requests": sum(1 for r in client.log if "queryTicketPrice" in r["url"])},
                             ensure_ascii=False))
            print(window_summary(request, results))
            return 0
        if args.mode == "validate-request":
            report = {"status": "valid_request", "request": validate_request(data), "passenger_data_emitted": False}
        else:
            if not 1 <= args.max_age_minutes <= 60:
                fail("max-age-minutes must be between 1 and 60")
            request_data, request_hash = read_json(args.request)
            request = validate_request(request_data)
            protected.append(args.request)
            confirmation_data = None
            if args.mode == "booking-preflight":
                confirmation_data, confirmation_hash = read_json(args.confirmation)
                protected.append(args.confirmation)
            reviewed = review_results(data, request, request_hash, datetime.now(timezone.utc), args.max_age_minutes)
            if args.mode == "booking-preflight":
                report = preflight(confirmation_data, reviewed, args.candidate_id)
                report["request_input"] = {"name": args.request.name, "sha256": request_hash}
                report["confirmation_input"] = {"name": args.confirmation.name, "sha256": confirmation_hash}
            else:
                report = reviewed
                report["request_input"] = {"name": args.request.name, "sha256": request_hash}
        add_evidence(report, args, args.input, input_hash, args.mode)
        write_report(report, args.out, protected)
    except (InputError, OSError, InvalidOperation) as exc:
        print(f"ticket-validator: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
