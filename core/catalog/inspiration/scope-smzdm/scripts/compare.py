#!/usr/bin/env python3
# Validate authorized local price evidence and compare exact product variants.
# Run: python3 -I compare.py compare --input INPUT --as-of ISO_TIME --run-id ID --out OUTPUT
# Requires Python 3.10+ standard library and reviewed source text. No network access.
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

SKILL_ID = "scope-smzdm"
VERSION = "1.0.0"


class InputError(ValueError):
    pass


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value.strip() != "N/A"


def obj(value: object, where: str) -> dict:
    if not isinstance(value, dict):
        raise InputError(f"{where}: expected object")
    return value


def timestamp(value: object, where: str) -> datetime:
    if not isinstance(value, str) or "T" not in value:
        raise InputError(f"{where}: expected timezone-aware ISO timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise InputError(f"{where}: invalid timestamp") from exc
    if parsed.utcoffset() is None:
        raise InputError(f"{where}: timezone is required")
    return parsed


def read_json(path: Path) -> tuple[dict, str]:
    raw = path.read_bytes()
    try:
        data = json.loads(raw, parse_constant=lambda v: (_ for _ in ()).throw(InputError(f"non-finite JSON number: {v}")))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InputError("invalid UTF-8 JSON") from exc
    return obj(data, "input"), digest(raw)


def direct_url(platform: object, value: object) -> bool:
    if not isinstance(value, str) or any(c.isspace() for c in value):
        return False
    try:
        u = urlsplit(value)
        if u.scheme != "https" or u.username or u.password or u.port not in (None, 443) or u.fragment:
            return False
    except ValueError:
        return False
    if platform == "smzdm":
        return u.hostname == "www.smzdm.com" and re.fullmatch(r"/p/[0-9]+/?", u.path) is not None and not u.query
    if platform == "jd":
        return u.hostname == "item.jd.com" and re.fullmatch(r"/[0-9]+\.html", u.path) is not None and not u.query
    allowed = {"taobao": "item.taobao.com", "tmall": "detail.tmall.com"}
    query = parse_qs(u.query, keep_blank_values=True)
    return (isinstance(platform, str) and platform in allowed and u.hostname == allowed[platform]
            and u.path == "/item.htm" and set(query) == {"id"} and len(query["id"]) == 1
            and re.fullmatch(r"[0-9]+", query["id"][0]) is not None)


def money(value: object, where: str) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise InputError(f"{where}: expected decimal amount or null")
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise InputError(f"{where}: invalid decimal amount") from exc
    if not result.is_finite() or result < 0 or result != result.quantize(Decimal("0.01")):
        raise InputError(f"{where}: expected finite nonnegative amount with at most two decimals")
    return result


def amount(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.01")), "f")


def source_text(source: dict, root: Path, reasons: list[str]) -> dict | None:
    authorization = obj(source.get("authorization", {}), "source.authorization")
    if authorization.get("permission") not in ("private-authorized", "public-approved") or not text(authorization.get("reference")):
        reasons.append("source_authorization_missing")
        return None
    if not all(text(source.get(k)) for k in ("file", "sha256", "quote")):
        reasons.append("source_file_hash_or_quote_missing")
        return None
    rel = Path(source["file"])
    if rel.is_absolute() or ".." in rel.parts:
        raise InputError("source.file: must be relative to input directory without parent traversal")
    candidate = root / rel
    if any(p.is_symlink() for p in (candidate, *candidate.parents)):
        raise InputError("source.file: symbolic links are not accepted")
    if not candidate.is_file():
        reasons.append("source_file_missing")
        return None
    raw = candidate.read_bytes()
    actual = digest(raw)
    if source["sha256"] != actual:
        reasons.append("source_hash_mismatch")
        return None
    try:
        content = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise InputError("source.file: expected authorized UTF-8 text, not an image") from exc
    if source["quote"] not in content:
        reasons.append("source_quote_not_found")
    return {"file": rel.as_posix(), "sha256": actual, "permission": authorization["permission"]}


def inspect_offer(offer: object, target: dict, root: Path, as_of: datetime, age: int) -> dict:
    offer = obj(offer, "offer")
    if not text(offer.get("id")) or offer.get("kind") not in ("historical", "current"):
        raise InputError("offer: require nonempty id and kind historical|current")
    reasons: list[str] = []
    identity = obj(offer.get("identity", {}), "offer.identity")
    for field in ("brand", "model", "specification", "sku"):
        if not text(identity.get(field)) or not text(target.get(field)):
            reasons.append(f"identity_{field}_missing")
        elif identity[field] != target[field]:
            reasons.append(f"identity_{field}_mismatch")
    if offer.get("identity_verified") is not True:
        reasons.append("identity_not_reviewed")
    source = obj(offer.get("source", {}), "offer.source")
    if source.get("verified") is not True:
        reasons.append("source_not_reviewed")
    platform = source.get("platform")
    expected = ("smzdm",) if offer["kind"] == "historical" else ("jd", "taobao", "tmall")
    if platform not in expected or not direct_url(platform, source.get("url")):
        reasons.append("direct_platform_detail_url_required")
    observed = timestamp(source["observed_at"], "source.observed_at") if source.get("observed_at") is not None else None
    if observed is None:
        reasons.append("observation_time_missing")
    elif observed > as_of:
        reasons.append("future_observation")
    elif offer["kind"] == "current" and as_of - observed > timedelta(hours=age):
        reasons.append("current_price_stale")
    published = None
    if offer["kind"] == "historical":
        if source.get("published_at") is None:
            reasons.append("historical_post_time_missing")
        else:
            published = timestamp(source["published_at"], "source.published_at")
            if published > as_of or (observed and published > observed):
                reasons.append("historical_post_after_observation")
    artifact = source_text(source, root, reasons)
    price = obj(offer.get("price", {}), "offer.price")
    value = money(price.get("amount"), "price.amount")
    if value is None:
        reasons.append("price_missing")
    if price.get("currency") != "CNY":
        reasons.append("only_CNY_supported")
    # No arithmetic for cashback, deposits, preorder, or inferred coupon values.
    if price.get("basis") not in ("listed", "payable"):
        reasons.append("unsupported_price_basis")
    conditions = offer.get("conditions")
    context = obj(offer.get("context", {}), "offer.context")
    if not isinstance(conditions, list) or any(not text(c) for c in conditions):
        raise InputError("offer.conditions: explicit array of nonempty strings required, [] means no conditions")
    if offer.get("eligibility_verified") is not True:
        reasons.append("eligibility_not_verified")
    for field in ("region", "membership", "shipping"):
        if not text(context.get(field)):
            reasons.append(f"context_{field}_missing")
    if not text(offer.get("seller")):
        reasons.append("seller_missing")
    return {
        "id": offer["id"], "kind": offer["kind"], "identity": identity,
        "source": {"platform": platform, "url": source.get("url"),
                   "observed_at": observed.isoformat() if observed else "N/A",
                   "published_at": published.isoformat() if published else None,
                   "quote": source.get("quote"), "artifact": artifact},
        "seller": offer.get("seller") or "N/A", "context": context, "conditions": conditions,
        "price_basis": price.get("basis"), "currency": price.get("currency") or "N/A",
        "price": amount(value) if value is not None and not reasons else "N/A",
        "status": "reviewed_input" if not reasons else "blocked", "reasons": reasons,
    }


def compare(data: dict, root: Path, as_of: datetime, age: int) -> dict:
    if type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise InputError("schema_version must be integer 1")
    target = obj(data.get("product"), "product")
    raw_offers = data.get("offers")
    if not isinstance(raw_offers, list):
        raise InputError("offers: expected array")
    rows = [inspect_offer(o, target, root, as_of, age) for o in raw_offers]
    if len({r["id"] for r in rows}) != len(rows):
        raise InputError("offer ids must be unique")
    comparisons = []
    for old in (r for r in rows if r["kind"] == "historical"):
        for current in (r for r in rows if r["kind"] == "current"):
            reasons = list(dict.fromkeys(old["reasons"] + current["reasons"]))
            if old["context"] != current["context"]:
                reasons.append("offer_context_mismatch")
            if old["conditions"] != current["conditions"] or old["price_basis"] != current["price_basis"]:
                reasons.append("price_conditions_or_basis_mismatch")
            if old["source"]["published_at"] and current["source"]["observed_at"] != "N/A":
                if timestamp(old["source"]["published_at"], "published_at") > timestamp(current["source"]["observed_at"], "observed_at"):
                    reasons.append("historical_post_after_current_capture")
            comparisons.append({"historical_id": old["id"], "current_id": current["id"],
                                "status": "not_comparable" if reasons else "comparable",
                                "difference_current_minus_historical": "N/A" if reasons else amount(Decimal(current["price"]) - Decimal(old["price"])),
                                "currency": "CNY" if not reasons else "N/A", "reasons": reasons})
    good = [p for p in comparisons if p["status"] == "comparable"]
    issues = []
    if not comparisons:
        issues.append("historical_and_current_pair_missing")
    if any(r["status"] == "blocked" for r in rows) or len(good) != len(comparisons):
        issues.append("some_evidence_or_comparisons_blocked")
    # A minimum is explicitly a sample minimum; never a market or all-time low.
    included = {p[k] for p in good for k in ("historical_id", "current_id")}
    eligible = [r for r in rows if r["id"] in included]
    same_scope = bool(eligible) and all(
        (r["context"], r["conditions"], r["price_basis"]) ==
        (eligible[0]["context"], eligible[0]["conditions"], eligible[0]["price_basis"])
        for r in eligible
    )
    minimum = min(eligible, key=lambda r: Decimal(r["price"])) if same_scope else None
    return {"status": "ready_for_review" if good and not issues else "partial" if good else "blocked",
            "product": target, "as_of": as_of.isoformat(), "max_current_age_hours": age,
            "offers": rows, "comparisons": comparisons, "issues": issues,
            "minimum_reviewed_sample": {"offer_id": minimum["id"], "amount": minimum["price"], "currency": "CNY"} if minimum else "N/A",
            "minimum_scope": "Only comparable submitted samples with identical context and price conditions. No whole-market or all-time claim."}


def audit(data: dict) -> dict:
    # Research can prove a gap or identify leads, never a verified price.
    if "skills" in data:
        records = data["skills"]
        if isinstance(records, dict):
            records = [records[SKILL_ID]] if SKILL_ID in records else []
        if not isinstance(records, list):
            raise InputError("research.skills: expected array or object")
        chosen = [r for r in records if isinstance(r, dict) and r.get("id") == SKILL_ID]
        if len(chosen) != 1:
            raise InputError("research: require exactly one scope-smzdm record")
        selected = chosen[0]
        count = len(selected.get("specific_material_files", []))
        kind = "selected_skill_research"
    elif "webSearchResults" in data and "search_queries" in data:
        count = len(data["webSearchResults"])
        kind = "search_archive"
    else:
        raise InputError("unsupported research document; not a price-evidence input")
    return {"status": "blocked", "research_kind": kind, "identified_records": count,
            "verified_price_records": 0, "price": "N/A", "fixture_state": "blocked",
            "reason": "Research metadata/search leads do not establish direct same-SKU price evidence or redistribution permission."}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offline evidence adapter; never performs website collection")
    parser.add_argument("mode", choices=("compare", "audit-materials"))
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--as-of", help="required for compare, timezone-aware ISO timestamp")
    parser.add_argument("--max-current-age-hours", type=int, default=24)
    args = parser.parse_args(argv)
    try:
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,100}", args.run_id):
            raise InputError("run-id: use a short identifier without paths")
        if args.out and args.out.resolve() == args.input.resolve():
            raise InputError("output must not overwrite input")
        data, input_hash = read_json(args.input)
        if args.mode == "compare":
            if not args.as_of or not 1 <= args.max_current_age_hours <= 168:
                raise InputError("compare requires --as-of and age between 1 and 168 hours")
            report = compare(data, args.input.resolve().parent, timestamp(args.as_of, "--as-of"), args.max_current_age_hours)
            if args.out:
                for raw_offer in data["offers"]:
                    source_file = raw_offer.get("source", {}).get("file")
                    if isinstance(source_file, str) and args.out.resolve() == (args.input.resolve().parent / source_file).resolve():
                        raise InputError("output must not overwrite source evidence")
        else:
            report = audit(data)
        # Keep host paths out of saved reports; placeholders make redaction explicit.
        command = ["python3", "-I", "scripts/compare.py", args.mode,
                   "--input", "INPUT_JSON", "--run-id", args.run_id]
        if args.as_of is not None:
            command += ["--as-of", args.as_of]
        command += ["--max-current-age-hours", str(args.max_current_age_hours)]
        if args.out:
            command += ["--out", "REPORT_JSON"]
        report.update({"skill_id": SKILL_ID, "adapter_version": VERSION, "run_id": args.run_id,
                       "executed_at": datetime.now(timezone.utc).isoformat(),
                       "input": {"name": args.input.name, "sha256": input_hash},
                       "adapter_sha256": digest(Path(__file__).read_bytes()),
                       "command": command,
                       "command_path_policy": "Template: replace INPUT_JSON and REPORT_JSON with local paths; host paths are omitted.",
                       "validation_scope": "offline evidence rules" if args.mode == "compare" else "research boundary only",
                       "artifacts": ["REPORT_JSON"] if args.out else [],
                       "familiar_verified": False, "recording": None,
                       "limits": ["Human review assertions are not independently proven by the adapter.",
                                  "No live website collection, platform integration, or Familiar execution is verified."]})
        serialized = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        if args.out:
            args.out.write_text(serialized, encoding="utf-8")
        else:
            sys.stdout.write(serialized)
    except (OSError, InputError, InvalidOperation) as exc:
        print(f"smzdm-compare: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
