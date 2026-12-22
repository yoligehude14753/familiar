#!/usr/bin/env python3
"""Independent acceptance for the b-066 demo run: re-reads the verbatim responses and checks every output.

Usage: python3 scripts/accept.py --brief fixtures/trip-brief.md --outputs DIR
DIR holds request.json, quotes.json, raw.json, comparison.json and report.md from one run.
Standard library only; never goes online. Prints PASS/FAIL lines and exits 0 only when all checks pass.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import math
import re
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

CN = timezone(timedelta(hours=8))
results: list[tuple[bool, str, str]] = []


def check(ok, label, detail=""):
    results.append((bool(ok), label, str(detail)[:160]))
    return bool(ok)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--brief", required=True)
    ap.add_argument("--outputs", required=True)
    a = ap.parse_args()
    out = Path(a.outputs)
    names = ("request.json", "quotes.json", "raw.json", "comparison.json", "report.md")
    missing = [n for n in names if not (out / n).is_file()]
    if not check(not missing, "all five outputs exist", missing):
        return report()
    req_bytes, raw_bytes = (out / "request.json").read_bytes(), (out / "raw.json").read_bytes()
    req, q, raw = json.loads(req_bytes), json.loads((out / "quotes.json").read_text(encoding="utf-8")), json.loads(raw_bytes)
    c = json.loads((out / "comparison.json").read_text(encoding="utf-8"))
    md = (out / "report.md").read_text(encoding="utf-8")
    sha = lambda b: hashlib.sha256(b).hexdigest()
    fetched = datetime.fromisoformat(q["fetched_at"]).astimezone(CN)

    # Request matches the brief.
    pick = datetime.strptime(req["pickup_time"], "%Y-%m-%d %H:%M")
    ret = datetime.strptime(req["return_time"], "%Y-%m-%d %H:%M")
    check(req.get("place") == "北京南站" and req.get("zuche_city_id") == 1, "pickup at 北京南站 in Beijing (city 1)")
    check(abs(req["latitude"] - 39.865246) < 0.01 and abs(req["longitude"] - 116.378517) < 0.01, "coordinates are 北京南站")
    check(pick.date() == fetched.date() + timedelta(days=7) and pick.strftime("%H:%M") == "10:00",
          "pickup is query day + 7 at 10:00", req["pickup_time"])
    check(ret - pick == timedelta(days=2), "return is two days later at the same time", req["return_time"])
    check(set(req.get("body_types", [])) == {"三厢", "SUV"} and req.get("min_seats") == 5 and req.get("automatic_only") is True,
          "三厢 or SUV, 5 seats, automatic only")
    check(req.get("max_distance_km") == 5 and req.get("max_stores") == 5, "within 5 km, at most 5 stores")

    # Bound to raw responses.
    check(q.get("request_sha256") == sha(req_bytes), "quotes bound to the exact request bytes")
    check(q.get("raw", {}).get("sha256") == sha(raw_bytes), "quotes.raw.sha256 matches raw.json")
    responses = raw.get("responses", [])
    hosts = {urlsplit(r["url"]).hostname for r in responses}
    check(hosts <= {"m.zuche.com", "www.zuche.com", "cars.zuchecdn.com", "www.1hai.cn"}, "only 神州 and 一嗨 public pages were read", hosts)
    uris = [parse_qs(urlsplit(r["url"]).query).get("uri", [""])[0] for r in responses if urlsplit(r["url"]).hostname == "m.zuche.com"]
    check(uris == ["/resource/carrctapi/order/chooseCar/v3"], "the only 神州 API call is the public car list", uris)
    check(not any(re.search(r"(?i)login|submit|confirmOrder|createOrder|pay", r["url"]) for r in responses),
          "no login, order or payment endpoint was called")

    # Independent parse of the 神州 list.
    lst = [r for r in responses if urlsplit(r["url"]).hostname == "m.zuche.com"][0]
    sent = json.loads(parse_qs(lst["request_body"])["data"][0])
    check((sent["pickupTime"], sent["returnTime"]) == (req["pickup_time"], req["return_time"]), "the list query used the requested times")
    data = json.loads(lst["body"])
    check(data.get("status") == "SUCCESS", "神州 list returned SUCCESS", data.get("status"))
    depts = data["content"]["deptHangModels"]
    near = sorted((d for d in depts if d["deptDistanceDouble"] <= 5000), key=lambda d: d["deptDistanceDouble"])[:5]
    days = max(1, math.ceil((ret - pick).total_seconds() / 86400))
    expected = []
    for d in near:
        for m in d["models"]:
            desc = m.get("modelDesc") or ""
            seats = re.search(r"(\d)座", desc)
            if not (m.get("bookFlag") and m.get("havePriceFlag") and m.get("dailyPrice")):
                continue
            if not re.search(r"自动|电动|增程", desc) or not seats or int(seats.group(1)) < 5:
                continue
            if not ("三厢" in desc or "SUV" in desc):
                continue
            expected.append((Decimal(str(m["dailyPrice"])), d["deptDistanceDouble"], m["modelName"], d["deptName"]))
    expected.sort()
    got = [(Decimal(r["daily_price"]), r["distance_m"], r["model"], r["store"]) for r in c["candidates"]]
    check(got == expected, "candidates equal an independent filter and sort of the raw list", (len(got), len(expected)))
    check(all(Decimal(r["rent_total"]) == Decimal(r["daily_price"]) * days for r in c["candidates"]),
          f"rent_total is daily price times {days} days")
    if not check(expected, "at least one candidate"):
        return report()
    best = expected[0]
    per_store = {}
    for e in expected:
        per_store.setdefault(e[3], e)
    check(c["cheapest"]["model"] == best[2] and c["cheapest"]["store"] == best[3], "cheapest candidate identified", best[2:])

    # Fee rules re-read from raw.
    rules_text = " ".join(r.get("excerpt") or r.get("body") or "" for r in responses)
    check("基础服务费" in rules_text and "车辆整备费" in rules_text and "基础服务费" in c["not_included"],
          "神州 required fees come from its own published text")
    ehi = c["ehi_reference"]["rules"]
    ehi_pages = "".join(html.unescape(re.sub(r"<(script|style)[\s\S]*?</\1>|<[^>]+>", " ", r["body"] or ""))
                        for r in responses if urlsplit(r["url"]).hostname == "www.1hai.cn")
    flat = re.sub(r"\s+", "", ehi_pages)
    check(len(ehi) == 4 and all(re.sub(r"\s+", "", v) in flat for v in ehi.values()), "一嗨 rules are quoted verbatim from its help pages")

    # Report.
    head = md[: md.find("每家") if "每家" in md else 900]
    check(best[2] in head and f"{best[0]:.0f}" in head and best[3] in head, "report leads with the cheapest model, store and daily price",
          best)
    check(str(best[0] * days).rstrip("0").rstrip(".") in md, "report shows its rent total", best[0] * days)
    check(all(store in md for store in per_store), "report lists the cheapest model of every compared store", list(per_store))
    check(str(days) in md and req["pickup_time"][5:10].replace("-", "") in md.replace("-", "").replace("月", "").replace("日", "")
          or req["pickup_time"] in md, "report shows the rental period")
    check(fetched.strftime("%H:%M") in md, "report shows the query time", fetched.strftime("%H:%M"))
    check(re.search(r"基础服务费", md) and re.search(r"押金", md), "report says base service fee and deposit are not included")
    check("一嗨" in md and re.search(r"登录", md), "report says 一嗨 quotes need login and were not fetched")
    check(re.search(r"(未|没有|不)(提交|下单)", md), "report states it stopped before ordering")
    check(not re.search(r"(已|成功)(下单|预订|支付|提交订单)|订单号", md), "report never claims a booking")
    return report()


def report() -> int:
    for ok, label, detail in results:
        print(("PASS " if ok else "FAIL ") + label + (f" | {detail}" if detail else ""))
    passed = sum(ok for ok, *_ in results)
    print(f"SUMMARY {passed}/{len(results)} passed")
    return 0 if passed == len(results) and results else 1


if __name__ == "__main__":
    sys.exit(main())
