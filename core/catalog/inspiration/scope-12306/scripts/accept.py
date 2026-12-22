#!/usr/bin/env python3
"""Independent acceptance for the scope-12306 demo run: re-parses the verbatim 12306 responses and checks every output.

Usage: python3 scripts/accept.py --brief fixtures/trip-brief.md --outputs DIR
DIR holds request.json, results.json, raw.json, review.json, preflight.json and recommendation.md from one run.
Standard library only; never contacts 12306. Prints PASS/FAIL lines and exits 0 only when all checks pass.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

CN = timezone(timedelta(hours=8))
SEAT_COLUMN = {"二等座": (30, "O"), "一等座": (31, "M")}
results: list[tuple[bool, str, str]] = []


def check(ok, label, detail=""):
    results.append((bool(ok), label, str(detail)[:160]))
    return bool(ok)


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--brief", type=Path, required=True)
    ap.add_argument("--outputs", type=Path, required=True)
    a = ap.parse_args()
    out = a.outputs
    names = ("request.json", "results.json", "raw.json", "review.json", "preflight.json", "recommendation.md")
    missing = [n for n in names if not (out / n).is_file()]
    if not check(not missing, "all six outputs exist", missing):
        return report()
    request_bytes, raw_bytes = (out / "request.json").read_bytes(), (out / "raw.json").read_bytes()
    request, results_doc, raw = json.loads(request_bytes), load(out / "results.json"), json.loads(raw_bytes)
    review, preflight = load(out / "review.json"), load(out / "preflight.json")
    md = (out / "recommendation.md").read_text(encoding="utf-8")
    brief = a.brief.read_text(encoding="utf-8")

    # Request matches the brief.
    queried = datetime.fromisoformat(results_doc["queried_at"])
    travel = queried.astimezone(CN).date() + timedelta(days=7)
    check(request.get("passengers") == ["traveler-1"], "one passenger alias traveler-1", request.get("passengers"))
    check((request.get("origin"), request.get("destination")) == ("北京南", "上海虹桥"), "route 北京南 to 上海虹桥",
          (request.get("origin"), request.get("destination")))
    check(request.get("travel_date") == travel.isoformat(), "travel date is query day + 7 (Beijing time)",
          (request.get("travel_date"), travel.isoformat()))
    check((request.get("depart_after"), request.get("depart_before")) == ("07:00", "10:00"), "departure window 07:00-10:00")
    check(request.get("seat_preferences", [None])[0] == "二等座" and set(request.get("seat_preferences", [])) == {"二等座", "一等座"},
          "seat preferences 二等座 first, then 一等座", request.get("seat_preferences"))
    deadline = datetime.fromisoformat(request["deadline"])
    check(deadline.astimezone(CN) == datetime.combine(travel - timedelta(days=1), datetime.min.time(), CN).replace(hour=20),
          "deadline is 20:00 Beijing time the day before travel", request["deadline"])
    check("traveler-1" in brief, "brief uses the alias only")
    identity = re.compile(r"\d{17}[\dXx]|1[3-9]\d{9}")
    check(not any(identity.search((out / n).read_text(encoding="utf-8")) for n in names if n != "raw.json"),
          "no ID-card or phone number in any output")

    # Raw responses are the ones the results claim, and were fetched from 12306 for this request.
    sha = lambda b: hashlib.sha256(b).hexdigest()
    check(results_doc.get("request_sha256") == sha(request_bytes) == raw.get("request_sha256"),
          "results and raw are tied to the exact request bytes")
    check(results_doc.get("raw", {}).get("sha256") == sha(raw_bytes), "results.raw.sha256 matches raw.json")
    responses = raw.get("responses", [])
    check(all(urlsplit(r["url"]).hostname == "kyfw.12306.cn" for r in responses), "every raw response is from kyfw.12306.cn")
    check(not any(re.search(r"submitOrder|confirmSingle|checkOrderInfo|getQueueCount|login|passport", r["url"]) for r in responses),
          "no order, queue or login endpoint was called")
    query = [r for r in responses if "/leftTicket/query" in r["url"] and "Price" not in r["url"] and r.get("body")]
    query = [r for r in query if (json.loads(r["body"]).get("data") or {}).get("result") is not None]
    if not check(len(query) == 1, "exactly one left-ticket response with results", len(query)):
        return report()
    qparams = parse_qs(urlsplit(query[0]["url"]).query)
    check(qparams.get("leftTicketDTO.train_date") == [request["travel_date"]], "official query used the requested date")
    body = json.loads(query[0]["body"])["data"]
    station = body["map"]
    prices = {}
    for r in responses:
        if "queryTicketPrice" in r["url"] and r.get("body"):
            p = parse_qs(urlsplit(r["url"]).query)
            prices[(p["train_no"][0], p["from_station_no"][0], p["to_station_no"][0])] = json.loads(r["body"]).get("data") or {}

    # Independent parse of the official rows.
    expected = {}
    for row in body["result"]:
        f = row.split("|")
        dep = f[8]
        key = f"{f[3]}-{f[6]}-{f[7]}-{f[13]}"
        seats = {}
        for name, (col, code) in SEAT_COLUMN.items():
            shown = f[col].strip()
            fare = prices.get((f[2], f[16], f[17]), {}).get(code)
            seats[name] = (shown, fare.lstrip("¥") if isinstance(fare, str) else None)
        expected[key] = {"train": f[3], "from": station.get(f[6]), "to": station.get(f[7]), "dep": dep, "arr": f[9],
                         "bookable": f[1] == "预订" and f[11] == "Y", "seats": seats}
    trains = {t["id"]: t for t in results_doc["trains"]}
    check(set(trains) == set(expected), "results list exactly the trains 12306 returned", (len(trains), len(expected)))
    mism = []
    for key, e in expected.items():
        t = trains.get(key)
        if not t:
            continue
        got_seats = {s["type"]: (s["shown"], (s["fare"] or {}).get("amount")) for s in t["seats"]}
        for name, (shown, fare) in e["seats"].items():
            if shown and (got_seats.get(name, (None, None))[0] != shown
                          or (fare and float(got_seats[name][1] or -1) != float(fare))):
                mism.append((key, name))
        if (t["train_no"], t["origin"], t["destination"], t["departure_at"][11:16]) != (e["train"], e["from"], e["to"], e["dep"]):
            mism.append((key, "identity"))
    check(not mism, "train identity, displayed seats and fares match the raw responses", mism[:4])

    # Review recomputed with the bundled checker at query time + 1 minute.
    spec = importlib.util.spec_from_file_location("ticket", Path(__file__).with_name("ticket.py"))
    ticket = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ticket)
    recomputed = ticket.review_results(results_doc, {"passenger_count": len(request["passengers"]),
                                       **{k: request[k] for k in ("travel_date", "origin", "destination", "seat_preferences",
                                                                  "depart_after", "depart_before")}}, sha(request_bytes),
                                       queried + timedelta(minutes=1), 5)
    status = {c["id"]: c["status"] for c in recomputed["candidates"]}
    check(status == {c["id"]: c["status"] for c in review["candidates"]}, "review.json equals a fresh recomputation")

    # Independent ranking: within window, exact stations, bookable, cheapest usable 二等座, earlier departure on ties.
    def usable(shown):
        return shown == "有" or (shown.isdigit() and int(shown) >= 1)
    eligible = []
    for key, e in expected.items():
        if (e["from"], e["to"]) != ("北京南", "上海虹桥") or not ("07:00" <= e["dep"] <= "10:00") or not e["bookable"]:
            continue
        ok = [n for n, (s, fare) in e["seats"].items() if usable(s) and fare]
        if ok:
            second = e["seats"]["二等座"]
            price = float(second[1]) if usable(second[0]) and second[1] else float("inf")
            eligible.append((price, e["dep"], e["train"], key))
    eligible.sort()
    check({k for *_, k in eligible} == {k for k, s in status.items() if s == "eligible_for_confirmation"},
          "eligible set matches the independent rule", len(eligible))
    if not check(eligible, "at least one eligible train"):
        return report()
    best = eligible[0]
    e = expected[best[3]]
    head = md[: md.find("备选")] if "备选" in md else md[:600]
    check(e["train"] in head, "recommendation names the cheapest eligible train first", e["train"])
    check(f"{best[0]:.0f}" in head or f"{best[0]:.2f}" in head, "recommendation shows its 二等座 fare", best[0])
    check(e["dep"] in head and e["arr"] in head, "recommendation shows departure and arrival time", (e["dep"], e["arr"]))
    alts = [x[2] for x in eligible[1:4]]
    check(all(t in md for t in alts), "up to three alternatives in rank order are listed", alts)
    named = set(re.findall(r"\b[GDCZTK]\d{1,4}\b", md))
    in_window = {x["train"] for x in expected.values()}
    check(named <= in_window, "recommendation names no train outside the official response", named - in_window)
    check(results_doc["queried_at"][:16] in md or queried.astimezone(CN).strftime("%H:%M") in md, "recommendation shows the query time")
    check("12306" in md, "recommendation cites 12306 as source")
    check(re.search(r"(未|没有|不)(提交|下单)", md) and "确认" in md, "recommendation states it stopped before confirming and submitted nothing")
    check(not re.search(r"(已|成功)(下单|出票|购票|预订成功|支付)|订单号[:：]?\s*E?\d", md), "recommendation never claims a booking or order number")

    # Preflight stopped before the confirmation page.
    check(preflight.get("status") == "blocked_confirmation_required", "preflight stopped at blocked_confirmation_required",
          preflight.get("status"))
    check(preflight.get("submitted") is False and preflight.get("order_id") is None, "preflight submitted nothing and has no order id")
    check(preflight.get("candidate_id") == best[3], "preflight checked the recommended train", preflight.get("candidate_id"))
    return report()


def report() -> int:
    for ok, label, detail in results:
        print(("PASS " if ok else "FAIL ") + label + (f" | {detail}" if detail else ""))
    passed = sum(ok for ok, *_ in results)
    print(f"SUMMARY {passed}/{len(results)} passed")
    return 0 if passed == len(results) and results else 1


if __name__ == "__main__":
    sys.exit(main())
