#!/usr/bin/env python3
"""Read SMZDM public deal posts and the brand official store's current price for one exact part number, then compare.

Usage:
  python3 -B -I scripts/deals.py fetch --request REQUEST.json --out EVIDENCE.json --raw-out RAW.json --run-id ID
  python3 -B -I scripts/deals.py compare --evidence EVIDENCE.json --request REQUEST.json --out COMPARISON.json --run-id ID
Standard library only. fetch reads public pages without login; compare is offline. Nothing is bought.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import quote, urlsplit

VERSION = "2.0.0"
CN = timezone(timedelta(hours=8))
SMZDM_API = "https://api.smzdm.com/v1/list"
SMZDM_UA = "smzdm_android_V10.4.1 rv:866 (Pixel;Android10;zh)"
WEB_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
# Official stores whose product pages publish partNumber and currentPrice without login.
OFFICIAL = {"www.apple.com.cn": "Apple Store 中国大陆官网"}
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,100}$")


class InputError(ValueError):
    pass


def fail(message: str):
    raise InputError(message)


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def money(text: str) -> Decimal | None:
    match = re.search(r"(\d+(?:\.\d{1,2})?)", text.replace(",", ""))
    try:
        return Decimal(match.group(1)) if match else None
    except InvalidOperation:
        return None


def validate_request(data: dict) -> dict:
    allowed = {"schema_version", "product", "part_number", "official_url", "keyword", "must_include", "exclude",
               "max_age_days", "max_posts"}
    extra = set(data) - allowed
    if extra:
        fail(f"request has unsupported fields: {', '.join(sorted(extra))}")
    if data.get("schema_version") != 1:
        fail("schema_version must be 1")
    for key in ("product", "part_number", "official_url", "keyword"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            fail(f"{key} must be a nonempty string")
    url = urlsplit(data["official_url"])
    if url.scheme != "https" or url.hostname not in OFFICIAL:
        fail(f"official_url must be an https page on: {', '.join(OFFICIAL)}")
    for key in ("must_include", "exclude"):
        if not isinstance(data.get(key, []), list) or not all(isinstance(x, str) and x for x in data.get(key, [])):
            fail(f"{key} must be a list of nonempty strings")
    days, posts = data.get("max_age_days", 7), data.get("max_posts", 6)
    if type(days) is not int or not 1 <= days <= 30 or type(posts) is not int or not 1 <= posts <= 12:
        fail("max_age_days must be 1-30 and max_posts 1-12")
    return {**data, "max_age_days": days, "max_posts": posts, "must_include": data.get("must_include", []),
            "exclude": data.get("exclude", [])}


class Client:
    def __init__(self):
        self.log: list[dict] = []

    def get(self, url: str, ua: str) -> bytes:
        req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept-Language": "zh-CN"})
        with urllib.request.build_opener().open(req, timeout=20) as resp:
            body = resp.read()
        self.log.append({"url": url, "fetched_at": datetime.now(timezone.utc).isoformat(), "sha256": digest(body),
                         "body": body.decode("utf-8", "replace")})
        return body


def page_text(raw: bytes) -> str:
    text = re.sub(r"<(script|style)[\s\S]*?</\1>|<[^>]+>", " ", raw.decode("utf-8", "replace"))
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def official_price(client: Client, request: dict) -> dict:
    raw = client.get(request["official_url"], WEB_UA)
    body = raw.decode("utf-8", "replace")
    part = request["part_number"]
    pattern = re.compile(r'"partNumber":"' + re.escape(part) + r'"[\s\S]{0,1500}?"currentPrice":\{"amount":"([^"]+)","raw_amount":"([\d.]+)"')
    match = pattern.search(body)
    if not match:
        fail(f"official page has no currentPrice for part number {part}; the page changed or the part is not sold there")
    currency = re.search(r'"priceCurrency":"([A-Z]{3})"', body)
    return {"store": OFFICIAL[urlsplit(request["official_url"]).hostname], "url": request["official_url"],
            "part_number": part, "price": match.group(2), "shown": match.group(1),
            "currency": currency.group(1) if currency else None, "observed_at": client.log[-1]["fetched_at"],
            "response_sha256": client.log[-1]["sha256"]}


def deal_posts(client: Client, request: dict, now: datetime) -> tuple[list[dict], list[dict]]:
    url = f"{SMZDM_API}?keyword={quote(request['keyword'])}&type=youhui&offset=0&limit=20"
    data = json.loads(client.get(url, SMZDM_UA))
    if str(data.get("error_code")) != "0":
        fail(f"SMZDM list API error: {data.get('error_msg')}")
    kept, skipped = [], []
    for row in data.get("data", {}).get("rows", []):
        title = str(row.get("article_title", ""))
        posted = datetime.fromtimestamp(int(row.get("publish_date_lt") or 0), timezone.utc)
        reason = None
        if any(w not in title for w in request["must_include"]) or any(w in title for w in request["exclude"]):
            reason = "title_not_this_product"
        elif row.get("article_is_timeout") or row.get("article_is_sold_out"):
            reason = "expired_or_sold_out"
        elif now - posted > timedelta(days=request["max_age_days"]):
            reason = "older_than_window"
        entry = {"article_id": str(row.get("article_id")), "title": title, "mall": row.get("article_mall"),
                 "list_price_text": row.get("article_price"), "posted_at": posted.isoformat(),
                 "url": row.get("article_url"), "worthy": row.get("article_worthy"), "unworthy": row.get("article_unworthy")}
        (skipped if reason else kept).append({**entry, **({"skip_reason": reason} if reason else {})})
    posts = []
    for entry in kept[: request["max_posts"]]:
        text = ""
        for attempt in range(3):
            body = page_text(client.get(entry["url"], WEB_UA))
            if "爆料原文" in body:
                start = body.find("爆料原文")
                text = body[start + 5: body.find("什么值得买是一家", start)].replace("查看更多", "").strip(" ：:")
                break
            time.sleep(2 + attempt)
        posts.append({**entry, "post_text": text or None, "page_status": "read" if text else "security_check_or_missing"})
    for entry in kept[request["max_posts"]:]:
        skipped.append({**entry, "skip_reason": "over_max_posts"})
    return posts, skipped


def parse_post(post: dict) -> dict:
    text = post.get("post_text") or ""
    listed = re.search(r"(?:活动售价|售价|到手价)\s*(\d+(?:\.\d{1,2})?)\s*元", text)
    paid = re.search(r"实付(?:低至)?\s*(\d+(?:\.\d{1,2})?)\s*元", text)
    conditions = []
    # Anything that depends on who buys, where they live, or what else is in the cart is a condition, not a discount.
    for label, pat in (("优惠券", r"领取?[^，。]*?券"), ("地区国补", r"(?:[^，。]{0,6}地区)?(?:国家补贴|国补)[^，。]*"),
                       ("会员价", r"(?:PLUS|88VIP|会员)[^，。]*"), ("百亿补贴", r"百亿补贴[^，。]*"),
                       ("满减", r"满\d+[^，。]*?减[^，。]*"), ("返现红包", r"返\d+[^，。]*?(?:红包|现金|元)"),
                       ("凑单", r"凑单[^，。]*"), ("立减", r"立减\d+(?:\.\d+)?(?!%)[^，。]{0,4}")):
        found = re.findall(pat, text, flags=re.I)
        if found:
            conditions.append({"type": label, "text": found[0].strip()})
    return {"listed": listed.group(1) if listed else None, "paid": paid.group(1) if paid else None, "conditions": conditions}


def compare(evidence: dict, request: dict) -> dict:
    official = evidence["official"]
    base = Decimal(official["price"])
    rows = []
    for post in evidence["posts"]:
        parsed = parse_post(post)
        paid = Decimal(parsed["paid"]) if parsed["paid"] else None
        row = {"article_id": post["article_id"], "mall": post["mall"], "posted_at": post["posted_at"], "url": post["url"],
               "listed": parsed["listed"], "paid": parsed["paid"], "conditions": parsed["conditions"],
               "page_status": post["page_status"]}
        if paid is None:
            row.update(status="no_paid_price_in_post", diff=None, diff_pct=None)
        else:
            diff = paid - base
            row.update(status="compared", diff=format(diff, "f"),
                       diff_pct=format((diff / base * 100).quantize(Decimal("0.1")), "f"))
            # Coupons, subsidies and membership prices depend on the buyer; they are reported, never assumed.
            row["eligibility"] = "需买家自行核对" if parsed["conditions"] else "帖子未写附加条件"
        rows.append(row)
    compared = sorted((r for r in rows if r["status"] == "compared"), key=lambda r: (Decimal(r["paid"]), r["posted_at"]))
    lowest_plain = next((r for r in compared if not r["conditions"]), None)
    return {"product": request["product"], "part_number": request["part_number"], "official": official,
            "rows": rows, "lowest_paid": compared[0]["article_id"] if compared else None,
            "lowest_without_conditions": lowest_plain["article_id"] if lowest_plain else None,
            "notice": "爆料价是发帖时的历史价，可能已失效；官网价为本次读取时的当前价。只做查询和比价，未下单。"}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="mode", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--request", type=Path, required=True)
    f.add_argument("--out", type=Path, required=True)
    f.add_argument("--raw-out", type=Path, required=True)
    f.add_argument("--run-id", required=True)
    c = sub.add_parser("compare")
    c.add_argument("--evidence", type=Path, required=True)
    c.add_argument("--request", type=Path, required=True)
    c.add_argument("--out", type=Path, required=True)
    c.add_argument("--run-id", required=True)
    args = parser.parse_args(argv)
    try:
        if not RUN_ID_RE.fullmatch(args.run_id):
            fail("run-id must be a short identifier without paths")
        request_raw = args.request.read_bytes()
        request = validate_request(json.loads(request_raw.decode("utf-8")))
        if args.mode == "fetch":
            client = Client()
            now = datetime.now(timezone.utc)
            try:
                official = official_price(client, request)
                posts, skipped = deal_posts(client, request, now)
            except OSError as exc:
                fail(f"network error: {exc.__class__.__name__}")
            raw = (json.dumps({"run_id": args.run_id, "responses": client.log}, ensure_ascii=False, indent=2) + "\n").encode()
            args.raw_out.write_bytes(raw)
            evidence = {"schema_version": 2, "run_id": args.run_id, "request_sha256": digest(request_raw),
                        "fetched_at": now.replace(microsecond=0).isoformat(), "official": official, "posts": posts,
                        "skipped": skipped, "raw": {"file": args.raw_out.name, "sha256": digest(raw)},
                        "fetcher_version": VERSION}
            args.out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(json.dumps({"status": "fetched", "official_price": official["price"], "posts": len(posts),
                              "read": sum(p["page_status"] == "read" for p in posts), "skipped": len(skipped)},
                             ensure_ascii=False))
        else:
            evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
            if evidence.get("request_sha256") != digest(request_raw):
                fail("evidence was fetched for a different request")
            result = {**compare(evidence, request), "run_id": args.run_id, "evidence_sha256": digest(args.evidence.read_bytes()),
                      "fetched_at": evidence["fetched_at"], "comparer_version": VERSION}
            args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(json.dumps({"status": "compared", "rows": len(result["rows"]), "lowest_paid": result["lowest_paid"]},
                             ensure_ascii=False))
    except (InputError, ValueError, KeyError) as exc:
        print(f"deals: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
