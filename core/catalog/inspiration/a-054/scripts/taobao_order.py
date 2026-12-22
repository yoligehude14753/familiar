#!/usr/bin/env python3
"""Validate user-provided Taobao snapshots and prepare a local order draft."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

INPUT_SCHEMA = "taobao-shopping-snapshot/v1"
OUTPUT_SCHEMA = "taobao-order-draft/v1"
ACCEPTED_PRIVATE_PERMISSIONS = {"user_authorized_private_use"}


class InputError(ValueError):
    pass


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parse_time(value: str, label: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise InputError(f"{label} must be an ISO timestamp with timezone")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise InputError(f"{label} must be an ISO timestamp with timezone") from exc
    if result.tzinfo is None or result.utcoffset() is None:
        raise InputError(f"{label} must include a timezone")
    return result


def read_json(path: Path) -> tuple[dict, bytes]:
    try:
        raw = path.read_bytes()
        value = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InputError(f"cannot read JSON input: {exc}") from exc
    if not isinstance(value, dict):
        raise InputError("JSON root must be an object")
    return value, raw


def check_output_path(out: Path | None, inputs: list[Path]) -> None:
    if out is not None and any(out.resolve() == item.resolve() for item in inputs):
        raise InputError("output path must not overwrite an input")


def write_result(result: dict, out: Path | None) -> None:
    text = json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if out is None:
        print(text, end="")
        return
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")


def required_text(value, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InputError(f"{label} must be a non-empty string")
    return value.strip()


def nonnegative_int(value, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise InputError(f"{label} must be a non-negative integer")
    return value


def positive_int(value, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise InputError(f"{label} must be a positive integer")
    return value


def currency_code(value, label: str) -> str:
    code = required_text(value, label)
    if len(code) != 3 or not code.isascii() or not code.isalpha() or code.upper() != code:
        raise InputError(f"{label} must be a three-letter uppercase ISO currency code")
    return code


def _validate(data: dict, as_of: datetime) -> tuple[dict, list[dict]]:
    if data.get("schema") != INPUT_SCHEMA:
        raise InputError(f"schema must be {INPUT_SCHEMA}")
    if data.get("user_authorized_private_processing") is not True:
        raise InputError("user_authorized_private_processing must be true")

    request = data.get("request")
    listings = data.get("listings")
    if not isinstance(request, dict) or not isinstance(listings, list) or not listings:
        raise InputError("request object and at least one listing are required")

    currency = currency_code(request.get("currency"), "request.currency")
    destination_ref = required_text(request.get("destination_ref"), "request.destination_ref")
    budget = request.get("budget_minor")
    if budget is not None:
        budget = nonnegative_int(budget, "request.budget_minor")
    freshness = request.get("max_quote_age_minutes", 30)
    freshness = nonnegative_int(freshness, "request.max_quote_age_minutes")

    wanted = []
    wanted_keys = set()
    requested_items = request.get("items")
    if not isinstance(requested_items, list) or not requested_items:
        raise InputError("request.items must be a non-empty list")
    for index, item in enumerate(requested_items):
        label = f"request.items[{index}]"
        if not isinstance(item, dict):
            raise InputError(f"{label} must be an object")
        product_id = required_text(item.get("product_id"), f"{label}.product_id")
        sku_id = required_text(item.get("sku_id"), f"{label}.sku_id")
        quantity = positive_int(item.get("quantity"), f"{label}.quantity")
        key = (product_id, sku_id)
        if key in wanted_keys:
            raise InputError("request.items contains a duplicate product and SKU")
        wanted_keys.add(key)
        wanted.append({"product_id": product_id, "sku_id": sku_id, "quantity": quantity})

    listing_ids = set()
    normalized = []
    for index, listing in enumerate(listings):
        label = f"listings[{index}]"
        if not isinstance(listing, dict):
            raise InputError(f"{label} must be an object")
        listing_id = required_text(listing.get("listing_id"), f"{label}.listing_id")
        if listing_id in listing_ids:
            raise InputError("listing_id values must be unique")
        listing_ids.add(listing_id)
        seller = required_text(listing.get("seller"), f"{label}.seller")
        source = required_text(listing.get("source_ref"), f"{label}.source_ref")
        if currency_code(listing.get("currency"), f"{label}.currency") != currency:
            raise InputError(f"{label}.currency must match request.currency")
        observed = parse_time(listing.get("observed_at"), f"{label}.observed_at")

        entries = listing.get("items")
        if not isinstance(entries, list):
            raise InputError(f"{label}.items must be a list")
        by_key = {}
        for item_index, entry in enumerate(entries):
            item_label = f"{label}.items[{item_index}]"
            if not isinstance(entry, dict):
                raise InputError(f"{item_label} must be an object")
            key = (required_text(entry.get("product_id"), f"{item_label}.product_id"),
                   required_text(entry.get("sku_id"), f"{item_label}.sku_id"))
            if key in by_key:
                raise InputError(f"{label} contains a duplicate product and SKU")
            if not isinstance(entry.get("available"), bool):
                raise InputError(f"{item_label}.available must be a boolean")
            by_key[key] = entry

        reasons, warnings, lines = [], [], []
        subtotal = 0
        for item in wanted:
            key = (item["product_id"], item["sku_id"])
            entry = by_key.get(key)
            if entry is None:
                reasons.append(f"missing_requested_sku:{key[0]}:{key[1]}")
                continue
            if entry["available"] is not True:
                reasons.append(f"unavailable:{key[0]}:{key[1]}")
                continue
            title = required_text(entry.get("title"), f"{label}.items title")
            unit_price = nonnegative_int(entry.get("unit_price_minor"), f"{label}.items unit_price_minor")
            line_total = unit_price * item["quantity"]
            subtotal += line_total
            lines.append({**item, "title": title, "unit_price_minor": unit_price,
                          "line_total_minor": line_total})

        listing_destination = required_text(listing.get("destination_ref"), f"{label}.destination_ref")
        if listing_destination != destination_ref:
            reasons.append("destination_ref_mismatch")
        age_seconds = (as_of - observed).total_seconds()
        if age_seconds < 0:
            reasons.append("snapshot_from_future")
        elif age_seconds > freshness * 60:
            reasons.append("stale_snapshot")

        fees = listing.get("fees")
        if not isinstance(fees, dict):
            raise InputError(f"{label}.fees must be an object")
        shipping = nonnegative_int(fees.get("shipping_minor"), f"{label}.fees.shipping_minor")
        other = nonnegative_int(fees.get("other_minor", 0), f"{label}.fees.other_minor")
        coupon = listing.get("coupon")
        discount = 0
        coupon_summary = None
        if coupon is not None:
            if not isinstance(coupon, dict):
                raise InputError(f"{label}.coupon must be an object or null")
            coupon_summary = required_text(coupon.get("description"), f"{label}.coupon.description")
            stated_discount = nonnegative_int(coupon.get("discount_minor"),
                                              f"{label}.coupon.discount_minor")
            if not isinstance(coupon.get("eligible"), bool):
                raise InputError(f"{label}.coupon.eligible must be a boolean")
            if coupon["eligible"]:
                discount = stated_discount
            else:
                warnings.append("coupon_eligibility_unconfirmed")
        total = subtotal + shipping + other - discount
        if total < 0:
            raise InputError(f"{label} coupon exceeds the subtotal and fees")
        if budget is not None and total > budget:
            reasons.append("over_budget")
        normalized.append({
            "listing_id": listing_id,
            "seller": seller,
            "source_ref": source,
            "currency": currency,
            "observed_at": observed.isoformat(),
            "age_minutes_at_run": max(0, int(age_seconds // 60)),
            "destination_ref": listing_destination,
            "items": lines,
            "subtotal_minor": subtotal,
            "shipping_minor": shipping,
            "other_minor": other,
            "coupon": {"description": coupon_summary, "discount_minor": discount} if coupon else None,
            "total_minor": total,
            "eligible": not reasons and len(lines) == len(wanted),
            "exclusion_reasons": reasons,
            "warnings": warnings,
        })
    return {"currency": currency, "budget_minor": budget,
            "destination_ref": destination_ref, "items": wanted}, normalized


def prepare(input_path: Path, out: Path | None, run_id: str, as_of_text: str) -> dict:
    check_output_path(out, [input_path])
    as_of = parse_time(as_of_text, "--as-of")
    data, raw = read_json(input_path)
    request, listings = _validate(data, as_of)
    eligible = sorted((item for item in listings if item["eligible"]),
                      key=lambda item: (item["total_minor"], item["listing_id"]))
    return {
        "schema": OUTPUT_SCHEMA,
        "run_id": run_id,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "execution_mode": "user_supplied_snapshot_only",
        "status": "awaiting_user_confirmation" if eligible else "no_eligible_candidate",
        "recommendation": eligible[0] if eligible else None,
        "candidates": listings,
        "request_summary": request,
        "checkout_state": "not_opened",
        "payment_status": "not_started",
        "external_write_performed": False,
        "input_sha256": sha256(raw),
        "command": ["python3", "-I", "scripts/taobao_order.py", "prepare", "--input",
                    "<private-input>", "--out", "<private-output>", "--run-id", run_id,
                    "--as-of", as_of_text],
        "verification_scope": ["input schema and explicit private-processing authorization",
                                "exact product/SKU matching and quantity arithmetic",
                                "integer subtotal, shipping, other fee and coupon arithmetic",
                                "quote age, destination reference, availability and budget exclusions"],
        "limitations": ["No live Taobao page, inventory, price, promotion or delivery verification",
                        "No Taobao connector, browser control, login, cart mutation or order submission",
                        "Payment was not started",
                        "No authorized fixture, second input set or Familiar integration run exists"],
        "familiar_verified": False,
        "platform_adapter_verified": False,
        "publish_state": "blocked",
    }


def audit_materials(manifest_path: Path, run_id: str) -> dict:
    manifest, raw = read_json(manifest_path)
    assets = manifest.get("assets")
    if not isinstance(assets, list):
        raise InputError("manifest.assets must be a list")
    checks = []
    for asset in assets:
        if not isinstance(asset, dict) or not asset.get("id") or not asset.get("path"):
            raise InputError("each asset needs id and path")
        path_text = str(asset["path"])
        local = not path_text.startswith(("http://", "https://", "unavailable-source:"))
        path = Path(path_text) if local else None
        exists = bool(path and path.exists())
        permission = asset.get("permission", "unknown")
        allowed = asset.get("included") is True and permission in ACCEPTED_PRIVATE_PERMISSIONS
        ready = exists and allowed
        checks.append({"asset_id": asset["id"], "exists": exists, "permission": permission,
                       "status": "ready" if ready else "blocked",
                       "reason": None if ready else ("source path missing" if local and not exists
                                                       else "not included with an accepted permission state")})
    all_ready = bool(checks) and all(item["status"] == "ready" for item in checks)
    return {"schema": "taobao-material-audit/v1", "run_id": run_id,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "status": "ready" if all_ready else "blocked", "manifest_sha256": sha256(raw),
            "assets": checks, "content_read": False, "files_copied": 0,
            "familiar_verified": False, "publish_state": "blocked"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    audit = commands.add_parser("audit-materials", help="check registered paths and permission metadata")
    audit.add_argument("--manifest", type=Path, required=True)
    audit.add_argument("--out", type=Path)
    audit.add_argument("--run-id", required=True)
    run = commands.add_parser("prepare", help="prepare a draft from an authorized supplied snapshot")
    run.add_argument("--input", type=Path, required=True)
    run.add_argument("--out", type=Path)
    run.add_argument("--run-id", required=True)
    run.add_argument("--as-of", required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == "audit-materials":
            check_output_path(args.out, [args.manifest])
            result = audit_materials(args.manifest, args.run_id)
            write_result(result, args.out)
            return 0 if result["status"] == "ready" else 3
        check_output_path(args.out, [args.input])
        write_result(prepare(args.input, args.out, args.run_id, args.as_of), args.out)
        return 0
    except InputError as exc:
        print(f"input error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"I/O error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
