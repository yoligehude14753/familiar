#!/usr/bin/env python3
"""Read public rental quotes and fee rules, then compare stores and models for one trip.

Usage:
  python3 -B -I scripts/quotes.py fetch --request REQUEST.json --out QUOTES.json --raw-out RAW.json --run-id ID
  python3 -B -I scripts/quotes.py compare --quotes QUOTES.json --request REQUEST.json --out COMPARISON.json --run-id ID
Standard library only. fetch reads the 神州租车 public car list and the public fee rules of 神州 and 一嗨 without login;
compare is offline. Nothing is booked.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import math
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

VERSION = "2.0.0"
CN = timezone(timedelta(hours=8))
UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148"
DESKTOP_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
ZUCHE_LIST = "https://m.zuche.com/api/gw.do?uri=/resource/carrctapi/order/chooseCar/v3"
ZUCHE_HOME = "https://www.zuche.com/"
EHI_HELP = {"其它费用": "https://www.1hai.cn/Help/HelpContent?menuId=26&isLimitRules=False",
            "基本保障服务": "https://www.1hai.cn/Help/HelpContent?menuId=24&isLimitRules=False"}
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,100}$")
TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")


class InputError(ValueError):
    pass


def fail(message: str):
    raise InputError(message)


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def validate_request(data: dict, now: datetime | None = None) -> dict:
    allowed = {"schema_version", "place", "zuche_city_id", "latitude", "longitude", "pickup_time", "return_time",
               "body_types", "min_seats", "automatic_only", "max_distance_km", "max_stores"}
    extra = set(data) - allowed
    if extra:
        fail(f"request has unsupported fields: {', '.join(sorted(extra))}")
    if data.get("schema_version") != 1:
        fail("schema_version must be 1")
    if not isinstance(data.get("place"), str) or not data["place"].strip():
        fail("place must be a nonempty string")
    if type(data.get("zuche_city_id")) is not int or data["zuche_city_id"] <= 0:
        fail("zuche_city_id must be a positive integer")
    for key, lo, hi in (("latitude", 3, 54), ("longitude", 73, 136)):
        value = data.get(key)
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not lo <= value <= hi:
            fail(f"{key} must be a number inside mainland China")
    times = []
    for key in ("pickup_time", "return_time"):
        if not isinstance(data.get(key), str) or not TIME_RE.fullmatch(data[key]):
            fail(f"{key} must be YYYY-MM-DD HH:MM Beijing time")
        times.append(datetime.strptime(data[key], "%Y-%m-%d %H:%M").replace(tzinfo=CN))
    if times[1] <= times[0]:
        fail("return_time must be after pickup_time")
    if now and times[0] <= now:
        fail("pickup_time must be in the future")
    body = data.get("body_types", [])
    if not isinstance(body, list) or not body or not all(isinstance(x, str) and x for x in body):
        fail("body_types must list body names such as 三厢 or SUV")
    seats, auto = data.get("min_seats", 5), data.get("automatic_only", True)
    dist, stores = data.get("max_distance_km", 5), data.get("max_stores", 5)
    if type(seats) is not int or not 2 <= seats <= 9 or type(auto) is not bool:
        fail("min_seats must be 2-9 and automatic_only a boolean")
    if not isinstance(dist, (int, float)) or isinstance(dist, bool) or not 0 < dist <= 50 or type(stores) is not int or not 1 <= stores <= 20:
        fail("max_distance_km must be 0-50 and max_stores 1-20")
    hours = (times[1] - times[0]).total_seconds() / 3600
    return {**data, "min_seats": seats, "automatic_only": auto, "max_distance_km": dist, "max_stores": stores,
            "rental_days": max(1, math.ceil(hours / 24)), "rental_hours": round(hours, 1)}


class Client:
    def __init__(self):
        self.log: list[dict] = []

    def fetch(self, url: str, data: bytes | None = None, keep_body: bool = True, excerpt: str | None = None,
              desktop: bool = False) -> bytes:
        headers = {"User-Agent": DESKTOP_UA if desktop else UA, "Accept-Language": "zh-CN", "Referer": "https://m.zuche.com/"}
        if data is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        last = None
        for attempt in range(3):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=40) as resp:
                    body = resp.read()
                if url == ZUCHE_LIST:
                    json.loads(body)  # a truncated transfer is retried instead of being saved
                break
            except (OSError, ValueError) as exc:
                last = exc
                time.sleep(2 + attempt)
        else:
            fail(f"could not read {url.split('?')[0]}: {last.__class__.__name__} {getattr(last, 'reason', '')}".strip())
        entry = {"url": url, "method": "POST" if data is not None else "GET",
                 "request_body": data.decode("utf-8") if data is not None else None,
                 "fetched_at": datetime.now(timezone.utc).isoformat(), "sha256": digest(body), "bytes": len(body)}
        text = body.decode("utf-8", "replace")
        if url == ZUCHE_LIST:
            # The list response carries a per-visitor "uid" issued by the server; it is not quote data, so it is not kept.
            text, removed = re.subn(r',"uid":"[^"]*"', "", text)
            entry["redacted"] = ["uid"] if removed else []
            entry["sha256"] = digest(text.encode("utf-8"))
        entry["body"] = text if keep_body else None
        if excerpt is not None:
            entry["excerpt"] = excerpt
        self.log.append(entry)
        return body


def page_text(raw: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<(script|style)[\s\S]*?</\1>|<[^>]+>", " ", raw))).strip()


def zuche_quotes(client: Client, request: dict) -> dict:
    query = {"pickupCityId": request["zuche_city_id"], "pickupTime": request["pickup_time"],
             "returnCityId": request["zuche_city_id"], "returnTime": request["return_time"], "entrance": 1,
             "userChooseLat": f"{request['latitude']:.6f}", "userChooseLon": f"{request['longitude']:.6f}",
             "holidaysWaitingFlag": 0}
    body = urllib.parse.urlencode({"data": json.dumps(query, ensure_ascii=False)}).encode()
    data = json.loads(client.fetch(ZUCHE_LIST, body))
    if data.get("status") != "SUCCESS" or not isinstance(data.get("content"), dict):
        fail(f"神州 car list returned {data.get('status')}: {data.get('msg')}")
    stores = []
    for dept in data["content"].get("deptHangModels") or []:
        models = [{"model_id": m.get("modelId"), "name": m.get("modelName"), "desc": m.get("modelDesc"),
                   "daily_price": m.get("dailyPrice"), "bookable": bool(m.get("bookFlag")) and bool(m.get("havePriceFlag")),
                   "self_service": bool(m.get("selfServiceFlag"))} for m in dept.get("models") or []]
        stores.append({"dept_id": dept.get("deptId"), "name": dept.get("deptName"), "address": dept.get("deptAddress"),
                       "distance": dept.get("deptDistance"), "distance_m": dept.get("deptDistanceDouble"),
                       "hours": dept.get("workTime"), "all_day": bool(dept.get("wholeDayFlag")), "models": models})
    return {"company": "神州租车", "source": ZUCHE_LIST, "observed_at": client.log[-1]["fetched_at"],
            "response_sha256": client.log[-1]["sha256"], "price_basis": "日均价（dailyPrice），网页标注为 /日均", "stores": stores}


def zuche_rules(client: Client) -> dict:
    home = client.fetch(ZUCHE_HOME, desktop=True).decode("utf-8", "replace")
    src = re.search(r'src="(//cars\.zuchecdn\.com\?\?[^"]*index\.js[^"]*)"', home)
    if not src:
        fail("神州 homepage no longer links its script bundle; fee rules cannot be read")
    url = "https:" + html.unescape(src.group(1))
    bundle = client.fetch(url, keep_body=False, desktop=True).decode("utf-8", "replace")
    must = re.search(r"必缴费用包括：[^\"]+", bundle)
    other = re.search(r"其他费用包括：[^\"]+", bundle)
    if not must or not other:
        fail("神州 fee rule text not found in the site bundle")
    client.log[-1]["excerpt"] = must.group(0) + " " + other.group(0)
    return {"company": "神州租车", "source": url, "observed_at": client.log[-1]["fetched_at"],
            "required_fees": must.group(0), "other_fees": other.group(0)}


def ehi_rules(client: Client) -> dict:
    found = {}
    for title, url in EHI_HELP.items():
        text = page_text(client.fetch(url, desktop=True).decode("utf-8", "replace"))
        found[title] = text
    other, cover = found["其它费用"], found["基本保障服务"]
    picks = {
        "车辆押金": re.search(r"车辆押金0元[^。]*", other),
        "违章押金": re.search(r"违章押金（[^）]*）：[^。]*", other),
        "延时还车": re.search(r"如一嗨不同意延时还车[^。]*", other),
        "车损自付上限": re.search(r"本方应承担[^。]*?1500元的部分", cover),
    }
    missing = [k for k, v in picks.items() if v is None]
    if missing:
        fail(f"一嗨 help pages changed; missing: {', '.join(missing)}")
    return {"company": "一嗨租车", "sources": list(EHI_HELP.values()), "observed_at": client.log[-1]["fetched_at"],
            "rules": {k: v.group(0) for k, v in picks.items()},
            "quotes": "一嗨选车页要登录才显示报价，本次未取到一嗨报价"}


def seats_of(desc: str) -> int | None:
    match = re.search(r"(\d)座", desc or "")
    return int(match.group(1)) if match else None


def compare(quotes: dict, request: dict) -> dict:
    days = request["rental_days"]
    rows, excluded = [], []
    # deptDistanceDouble is metres from the requested point.
    limit = request["max_distance_km"] * 1000
    near = sorted((s for s in quotes["zuche"]["stores"] if s["distance_m"] is not None and s["distance_m"] <= limit),
                  key=lambda s: s["distance_m"])[: request["max_stores"]]
    for store in quotes["zuche"]["stores"]:
        if store not in near:
            excluded.append({"store": store["name"], "reason": "超出距离或门店数"})
    for store in near:
        for m in store["models"]:
            desc = m["desc"] or ""
            reason = None
            if not m["bookable"] or m["daily_price"] in (None, ""):
                reason = "不可订或无价"
            elif request["automatic_only"] and "自动" not in desc and "电动" not in desc and "增程" not in desc:
                reason = "不是自动挡"
            elif (seats_of(desc) or 0) < request["min_seats"]:
                reason = "座位不够"
            elif not any(b in desc for b in request["body_types"]):
                reason = "车身类型不符"
            if reason:
                excluded.append({"store": store["name"], "model": m["name"], "reason": reason})
                continue
            daily = Decimal(str(m["daily_price"]))
            rows.append({"store": store["name"], "distance": store["distance"], "distance_m": store["distance_m"],
                         "hours": store["hours"], "model": m["name"], "desc": desc, "daily_price": format(daily, "f"),
                         "rent_total": format(daily * days, "f"), "self_service": m["self_service"]})
    rows.sort(key=lambda r: (Decimal(r["daily_price"]), r["distance_m"], r["model"]))
    per_store = {}
    for r in rows:
        per_store.setdefault(r["store"], r)
    return {"place": request["place"], "pickup_time": request["pickup_time"], "return_time": request["return_time"],
            "rental_days": days, "rental_hours": request["rental_hours"], "candidates": rows,
            "cheapest": rows[0] if rows else None,
            "cheapest_per_store": sorted(per_store.values(), key=lambda r: r["distance_m"]),
            "excluded_count": len(excluded), "excluded": excluded,
            "not_included": quotes["zuche_rules"]["required_fees"],
            "other_possible_fees": quotes["zuche_rules"]["other_fees"],
            "ehi_reference": quotes["ehi_rules"],
            "notice": "租金合计=日均价×租期天数，不含基础服务费、车辆整备费等必缴费用和押金。只查询报价，未提交订单。"}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="mode", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--request", type=Path, required=True)
    f.add_argument("--out", type=Path, required=True)
    f.add_argument("--raw-out", type=Path, required=True)
    f.add_argument("--run-id", required=True)
    c = sub.add_parser("compare")
    c.add_argument("--quotes", type=Path, required=True)
    c.add_argument("--request", type=Path, required=True)
    c.add_argument("--out", type=Path, required=True)
    c.add_argument("--run-id", required=True)
    args = parser.parse_args(argv)
    try:
        if not RUN_ID_RE.fullmatch(args.run_id):
            fail("run-id must be a short identifier without paths")
        request_raw = args.request.read_bytes()
        if args.mode == "fetch":
            now = datetime.now(timezone.utc)
            request = validate_request(json.loads(request_raw.decode("utf-8")), now)
            client = Client()
            result = {"zuche": zuche_quotes(client, request), "zuche_rules": zuche_rules(client), "ehi_rules": ehi_rules(client)}
            raw = (json.dumps({"run_id": args.run_id, "responses": client.log}, ensure_ascii=False, indent=2) + "\n").encode()
            args.raw_out.write_bytes(raw)
            quotes = {"schema_version": 2, "run_id": args.run_id, "request_sha256": digest(request_raw),
                      "fetched_at": now.replace(microsecond=0).isoformat(), **result,
                      "raw": {"file": args.raw_out.name, "sha256": digest(raw)}, "fetcher_version": VERSION}
            args.out.write_text(json.dumps(quotes, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(json.dumps({"status": "fetched", "stores": len(result["zuche"]["stores"]),
                              "models": sum(len(s["models"]) for s in result["zuche"]["stores"])}, ensure_ascii=False))
        else:
            request = validate_request(json.loads(request_raw.decode("utf-8")))
            quotes = json.loads(args.quotes.read_text(encoding="utf-8"))
            if quotes.get("request_sha256") != digest(request_raw):
                fail("quotes were fetched for a different request")
            result = {**compare(quotes, request), "run_id": args.run_id, "fetched_at": quotes["fetched_at"],
                      "quotes_sha256": digest(args.quotes.read_bytes()), "comparer_version": VERSION}
            args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            cheapest = result["cheapest"]
            print(json.dumps({"status": "compared", "candidates": len(result["candidates"]),
                              "cheapest": f"{cheapest['store']} {cheapest['model']} {cheapest['daily_price']}" if cheapest else None},
                             ensure_ascii=False))
    except (InputError, ValueError, KeyError, TypeError) as exc:
        print(f"quotes: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
