#!/usr/bin/env python3
"""Independent acceptance for the scope-smzdm demo run: re-reads the verbatim responses and checks every output.

Usage: python3 scripts/accept.py --brief fixtures/compare-brief.md --outputs DIR
DIR holds request.json, evidence.json, raw.json, comparison.json and report.md from one run.
Standard library only; never goes online. Prints PASS/FAIL lines and exits 0 only when all checks pass.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

CN = timezone(timedelta(hours=8))
results: list[tuple[bool, str, str]] = []


def check(ok, label, detail=""):
    results.append((bool(ok), label, str(detail)[:160]))
    return bool(ok)


def text_of(body: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<(script|style)[\s\S]*?</\1>|<[^>]+>", " ", body))).strip()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--brief", required=True)
    ap.add_argument("--outputs", required=True)
    a = ap.parse_args()
    from pathlib import Path
    out = Path(a.outputs)
    names = ("request.json", "evidence.json", "raw.json", "comparison.json", "report.md")
    missing = [n for n in names if not (out / n).is_file()]
    if not check(not missing, "all five outputs exist", missing):
        return report()
    req_bytes, raw_bytes = (out / "request.json").read_bytes(), (out / "raw.json").read_bytes()
    req, ev, raw = json.loads(req_bytes), json.loads((out / "evidence.json").read_text(encoding="utf-8")), json.loads(raw_bytes)
    cmp_ = json.loads((out / "comparison.json").read_text(encoding="utf-8"))
    md = (out / "report.md").read_text(encoding="utf-8")
    sha = lambda b: hashlib.sha256(b).hexdigest()

    # Request matches the brief.
    check(req.get("part_number") == "MFHP4CH/A", "part number MFHP4CH/A", req.get("part_number"))
    check(req.get("official_url") == "https://www.apple.com.cn/shop/buy-airpods/airpods-pro-3", "official page is Apple Store CN AirPods Pro 3")
    check("AirPods Pro 3" in req.get("must_include", []), "titles must contain AirPods Pro 3")
    check({"华强北", "二手", "官翻"} <= set(req.get("exclude", [])), "excludes 华强北, 二手, 官翻", req.get("exclude"))
    check(req.get("max_age_days") == 7 and req.get("max_posts") == 6, "last 7 days, at most 6 posts")

    # Evidence is tied to this request and the saved raw responses.
    check(ev.get("request_sha256") == sha(req_bytes), "evidence bound to the exact request bytes")
    check(ev.get("raw", {}).get("sha256") == sha(raw_bytes), "evidence.raw.sha256 matches raw.json")
    responses = raw.get("responses", [])
    hosts = {urlsplit(r["url"]).hostname for r in responses}
    check(hosts <= {"api.smzdm.com", "www.smzdm.com", "www.apple.com.cn"}, "only SMZDM and Apple Store CN were read", hosts)
    check(not any(re.search(r"(?i)login|passport|cart|bag|checkout|order", urlsplit(r["url"]).path) for r in responses),
          "no login, cart, checkout or order endpoint was called")

    # Official price re-read from the raw Apple page.
    apple = [r for r in responses if urlsplit(r["url"]).hostname == "www.apple.com.cn"]
    if not check(len(apple) == 1, "exactly one Apple Store page read", len(apple)):
        return report()
    m = re.search(r'"partNumber":"MFHP4CH/A"[\s\S]{0,1500}?"currentPrice":\{"amount":"([^"]+)","raw_amount":"([\d.]+)"', apple[0]["body"])
    check(m and ev["official"]["price"] == m.group(2) == cmp_["official"]["price"], "official price equals the raw page currentPrice",
          (m.group(2) if m else None, ev["official"]["price"]))
    check(ev["official"].get("currency") == "CNY", "official price currency is CNY")
    base = Decimal(m.group(2)) if m else Decimal(0)

    # SMZDM list filtering re-done independently.
    lists = [r for r in responses if urlsplit(r["url"]).hostname == "api.smzdm.com"]
    check(len(lists) == 1 and parse_qs(urlsplit(lists[0]["url"]).query).get("keyword") == [req["keyword"]],
          "one SMZDM list query with the requested keyword")
    rows = json.loads(lists[0]["body"])["data"]["rows"]
    fetched = datetime.fromisoformat(ev["fetched_at"])
    kept = []
    for row in rows:
        title = row["article_title"]
        posted = datetime.fromtimestamp(int(row["publish_date_lt"]), timezone.utc)
        if all(w in title for w in req["must_include"]) and not any(w in title for w in req["exclude"]) \
                and not row.get("article_is_timeout") and not row.get("article_is_sold_out") \
                and fetched - posted <= timedelta(days=req["max_age_days"]):
            kept.append(str(row["article_id"]))
    expect_ids = kept[: req["max_posts"]]
    check([p["article_id"] for p in ev["posts"]] == expect_ids, "posts are exactly the filtered newest ones", expect_ids)
    check(len(ev["posts"]) + len(ev["skipped"]) == len(rows), "every list row is either read or skipped with a reason")

    # Each post's paid price re-read from its raw page.
    pages = {re.search(r"/p/(\d+)/", r["url"]).group(1): r for r in responses
             if urlsplit(r["url"]).hostname == "www.smzdm.com" and "爆料原文" in r["body"]}
    expected = {}
    for pid in expect_ids:
        body = text_of(pages[pid]["body"]) if pid in pages else ""
        s = body.find("爆料原文")
        seg = body[s: body.find("什么值得买是一家", s)] if s >= 0 else ""
        paid = re.search(r"实付(?:低至)?\s*(\d+(?:\.\d{1,2})?)\s*元", seg)
        expected[pid] = (Decimal(paid.group(1)) if paid else None, seg)
    check(len(pages) >= 4, "at least four deal pages were actually read", len(pages))
    got = {r["article_id"]: r for r in cmp_["rows"]}
    bad = [pid for pid, (paid, _) in expected.items()
           if paid is not None and (got.get(pid, {}).get("paid") is None or Decimal(got[pid]["paid"]) != paid
                                    or Decimal(got[pid]["diff"]) != paid - base)]
    check(not bad, "paid prices and differences match the raw deal pages", bad)
    cond_miss = [pid for pid, (_, seg) in expected.items()
                 if re.search(r"(?i)券|国补|国家补贴|PLUS|88VIP|会员|返\d+|凑单", seg) and not got.get(pid, {}).get("conditions")]
    check(not cond_miss, "every post with coupons, subsidies, membership, cashback or bundling lists conditions", cond_miss)

    priced = sorted(((p, pid) for pid, (p, _) in expected.items() if p is not None))
    plain = [(p, pid) for p, pid in priced if not got[pid]["conditions"]]
    if not check(priced, "at least one post has a paid price"):
        return report()
    check(cmp_["lowest_paid"] == priced[0][1], "lowest paid post identified", priced[0][1])
    check(cmp_["lowest_without_conditions"] == (plain[0][1] if plain else None), "lowest unconditional post identified",
          plain[0][1] if plain else None)

    # Report.
    check("1899" in md and "MFHP4CH/A" in md, "report shows official price 1899 and the part number")
    check(fetched.astimezone(CN).strftime("%H:%M") in md or ev["fetched_at"][:16] in md, "report shows the read time")
    order = [md.find(pid) for _, pid in priced]
    check(all(i >= 0 for i in order) and order == sorted(order), "report lists every priced post in ascending paid order",
          [pid for _, pid in priced])
    low, low_pid = priced[0]
    check(str(base - low).rstrip("0").rstrip(".") in md or f"{base - low:.2f}" in md, "report shows how much the lowest post saves",
          base - low)
    check(re.search(r"条件|需要|满足", md) and re.search(r"历史|已失效|核对", md), "report warns prices are historical and conditional")
    check(re.search(r"(未|没有|不)(下单|购买|付款)", md) and "下单" in md, "report states it stopped before ordering")
    check(not re.search(r"(已|成功)(下单|购买|付款|支付)", md), "report never claims a purchase")
    return report()


def report() -> int:
    for ok, label, detail in results:
        print(("PASS " if ok else "FAIL ") + label + (f" | {detail}" if detail else ""))
    passed = sum(ok for ok, *_ in results)
    print(f"SUMMARY {passed}/{len(results)} passed")
    return 0 if passed == len(results) and results else 1


if __name__ == "__main__":
    sys.exit(main())
