#!/usr/bin/env python3
"""Audit registered material or prepare a draft from supplied menu snapshots."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path


INPUT_SCHEMA = "food-order-snapshot/v1"


class InputError(ValueError):
    pass


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parse_time(value: str, label: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise InputError(f"{label} must be an ISO timestamp with timezone")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise InputError(f"{label} must be an ISO timestamp with timezone") from exc
    if parsed.tzinfo is None:
        raise InputError(f"{label} must include a timezone")
    return parsed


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
    if out is None:
        return
    resolved = out.resolve()
    if any(resolved == item.resolve() for item in inputs):
        raise InputError("output path must not overwrite an input")


def write_result(result: dict, out: Path | None) -> None:
    text = json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if out is None:
        print(text, end="")
        return
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")


def audit_materials(manifest_path: Path, run_id: str) -> dict:
    manifest, raw = read_json(manifest_path)
    assets = manifest.get("assets")
    if not isinstance(assets, list):
        raise InputError("manifest.assets must be a list")
    checks = []
    all_ready = True
    for asset in assets:
        if not isinstance(asset, dict) or not asset.get("id") or not asset.get("path"):
            raise InputError("each asset needs id and path")
        path = Path(str(asset["path"]))
        exists = path.exists()
        permission = asset.get("permission", "unknown")
        allowed = asset.get("included") is True and permission in {
            "public_approved", "user_authorized_private_use"
        }
        status = "ready" if exists and allowed else "blocked"
        all_ready = all_ready and status == "ready"
        checks.append({
            "asset_id": asset["id"],
            "exists": exists,
            "permission": permission,
            "status": status,
            "reason": None if status == "ready" else (
                "source path missing" if not exists else "not included with an accepted permission state"
            ),
        })
    return {
        "schema": "food-order-material-audit/v1",
        "run_id": run_id,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "status": "ready" if all_ready and checks else "blocked",
        "manifest_sha256": sha256(raw),
        "assets": checks,
        "content_read": False,
        "files_copied": 0,
        "familiar_verified": False,
        "publish_state": "blocked",
    }


def _nonnegative_int(value, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise InputError(f"{label} must be a non-negative integer")
    return value


def _required_text(value, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InputError(f"{label} must be a non-empty string")
    return value.strip()


def _validate_input(data: dict, as_of: datetime) -> tuple[dict, list[dict]]:
    if data.get("schema") != INPUT_SCHEMA:
        raise InputError(f"schema must be {INPUT_SCHEMA}")
    if data.get("user_authorized_private_use") is not True:
        raise InputError("user_authorized_private_use must be true for local processing")
    request = data.get("request")
    candidates = data.get("candidates")
    if not isinstance(request, dict) or not isinstance(candidates, list) or not candidates:
        raise InputError("request object and at least one candidate are required")
    address_ref = _required_text(request.get("address_ref"), "request.address_ref")
    currency = _required_text(request.get("currency"), "request.currency")
    if len(currency) != 3 or not currency.isascii() or not currency.isalpha() or currency.upper() != currency:
        raise InputError("request.currency must be a three-letter uppercase ISO currency code")
    budget = request.get("budget_minor")
    if budget is not None:
        budget = _nonnegative_int(budget, "request.budget_minor")
    deadline = parse_time(request.get("latest_arrival"), "request.latest_arrival") if request.get("latest_arrival") else None
    freshness = request.get("max_quote_age_minutes", 30)
    if isinstance(freshness, bool) or not isinstance(freshness, int) or freshness < 0:
        raise InputError("request.max_quote_age_minutes must be a non-negative integer")
    basket = request.get("items")
    if not isinstance(basket, list) or not basket:
        raise InputError("request.items must contain at least one requested item")
    wanted = []
    identities = set()
    for index, item in enumerate(basket):
        if not isinstance(item, dict):
            raise InputError(f"request.items[{index}] must be an object")
        product_id = _required_text(item.get("product_id"), f"request.items[{index}].product_id")
        variant = _required_text(item.get("variant"), f"request.items[{index}].variant")
        quantity = item.get("quantity")
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1:
            raise InputError(f"request.items[{index}].quantity must be a positive integer")
        key = (product_id, variant)
        if key in identities:
            raise InputError("request.items contains a duplicate product and variant")
        identities.add(key)
        wanted.append({"product_id": product_id, "variant": variant, "quantity": quantity})

    normalized = []
    candidate_ids = set()
    for index, candidate in enumerate(candidates):
        prefix = f"candidates[{index}]"
        if not isinstance(candidate, dict):
            raise InputError(f"{prefix} must be an object")
        candidate_id = _required_text(candidate.get("candidate_id"), f"{prefix}.candidate_id")
        if candidate_id in candidate_ids:
            raise InputError("candidate_id values must be unique")
        candidate_ids.add(candidate_id)
        shop = _required_text(candidate.get("shop_name"), f"{prefix}.shop_name")
        source = _required_text(candidate.get("source_ref"), f"{prefix}.source_ref")
        if candidate.get("currency") != currency:
            raise InputError(f"{prefix}.currency must match request.currency")
        observed = parse_time(candidate.get("observed_at"), f"{prefix}.observed_at")
        age_seconds = (as_of - observed).total_seconds()
        age_minutes = int(age_seconds // 60)
        entries = candidate.get("items")
        if not isinstance(entries, list):
            raise InputError(f"{prefix}.items must be a list")
        by_key = {}
        for item_index, entry in enumerate(entries):
            entry_prefix = f"{prefix}.items[{item_index}]"
            if not isinstance(entry, dict):
                raise InputError(f"{entry_prefix} must be an object")
            key = (
                _required_text(entry.get("product_id"), f"{entry_prefix}.product_id"),
                _required_text(entry.get("variant"), f"{entry_prefix}.variant"),
            )
            if key in by_key:
                raise InputError(f"{prefix} has a duplicate product and variant")
            by_key[key] = entry

        lines, reasons, warnings, subtotal = [], [], [], 0
        for item in wanted:
            key = (item["product_id"], item["variant"])
            entry = by_key.get(key)
            if entry is None:
                reasons.append(f"missing_requested_item:{item['product_id']}:{item['variant']}")
                continue
            if entry.get("available") is not True:
                reasons.append(f"unavailable:{item['product_id']}:{item['variant']}")
                continue
            price = _nonnegative_int(entry.get("unit_price_minor"), f"{prefix}.items price")
            line_total = price * item["quantity"]
            subtotal += line_total
            lines.append({**item, "name": _required_text(entry.get("name"), f"{prefix}.items name"),
                          "unit_price_minor": price, "line_total_minor": line_total})

        candidate_address = _required_text(candidate.get("address_ref"), f"{prefix}.address_ref")
        if candidate_address != address_ref:
            reasons.append("address_ref_mismatch")
        arrival = parse_time(candidate.get("estimated_arrival"), f"{prefix}.estimated_arrival")
        if deadline and arrival > deadline:
            reasons.append("arrival_after_deadline")
        if arrival <= as_of:
            reasons.append("estimated_arrival_not_future")
        if age_seconds < 0:
            reasons.append("snapshot_from_future")
        elif age_seconds > freshness * 60:
            reasons.append("stale_snapshot")

        fees = candidate.get("fees", {})
        if not isinstance(fees, dict):
            raise InputError(f"{prefix}.fees must be an object")
        delivery = _nonnegative_int(fees.get("delivery_fee_minor", 0), f"{prefix}.fees.delivery_fee_minor")
        other = _nonnegative_int(fees.get("other_fee_minor", 0), f"{prefix}.fees.other_fee_minor")
        coupon = candidate.get("coupon")
        discount, coupon_label = 0, None
        if coupon is not None:
            if not isinstance(coupon, dict):
                raise InputError(f"{prefix}.coupon must be an object or null")
            coupon_label = _required_text(coupon.get("label"), f"{prefix}.coupon.label")
            discount = _nonnegative_int(coupon.get("discount_minor"), f"{prefix}.coupon.discount_minor")
            if coupon.get("eligible") is not True:
                warnings.append("coupon_eligibility_unconfirmed")
                discount = 0
        total = subtotal + delivery + other - discount
        if total < 0:
            raise InputError(f"{prefix} discount exceeds subtotal and fees")
        if budget is not None and total > budget:
            reasons.append("over_budget")
        normalized.append({
            "candidate_id": candidate_id,
            "shop_name": shop,
            "currency": currency,
            "source_ref": source,
            "observed_at": observed.isoformat(),
            "age_minutes_at_run": age_minutes,
            "address_ref": candidate_address,
            "estimated_arrival": arrival.isoformat(),
            "items": lines,
            "subtotal_minor": subtotal,
            "delivery_fee_minor": delivery,
            "other_fee_minor": other,
            "coupon": {"label": coupon_label, "discount_minor": discount} if coupon else None,
            "total_minor": total,
            "eligible": not reasons,
            "exclusion_reasons": reasons,
            "warnings": warnings,
        })
    return request, normalized


def prepare(input_path: Path, out: Path | None, run_id: str, as_of_text: str) -> dict:
    check_output_path(out, [input_path])
    as_of = parse_time(as_of_text, "--as-of")
    data, raw = read_json(input_path)
    request, candidates = _validate_input(data, as_of)
    eligible = sorted((item for item in candidates if item["eligible"]),
                      key=lambda item: (item["total_minor"], parse_time(item["estimated_arrival"], "estimated_arrival").timestamp(), item["candidate_id"]))
    return {
        "schema": "food-order-draft/v1",
        "run_id": run_id,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "execution_mode": "supplied_snapshot_only",
        "status": "awaiting_user_confirmation" if eligible else "no_eligible_candidate",
        "recommendation": eligible[0] if eligible else None,
        "candidates": candidates,
        "request_summary": {
            "address_ref": request["address_ref"],
            "currency": request["currency"],
            "budget_minor": request.get("budget_minor"),
            "latest_arrival": request.get("latest_arrival"),
        },
        "payment_status": "not_started",
        "external_write_performed": False,
        "input_sha256": sha256(raw),
        "command": ["python3", "-I", "scripts/prepare_order.py", "prepare", "--input", "<private-input>",
                    "--out", "<private-output>", "--run-id", run_id, "--as-of", as_of_text],
        "verification_scope": ["input schema", "exact product and variant match", "integer price arithmetic",
                               "explicit address, deadline, freshness, budget and coupon eligibility checks"],
        "limitations": ["No live menu, stock, price or delivery verification",
                        "No login, location permission, phone control, cart mutation, order submission or payment",
                        "No Familiar integration or end-to-end validation"],
        "familiar_verified": False,
        "publish_state": "blocked",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    audit = commands.add_parser("audit-materials", help="check manifest paths and permission states")
    audit.add_argument("--manifest", type=Path, required=True)
    audit.add_argument("--out", type=Path)
    audit.add_argument("--run-id", required=True)
    run = commands.add_parser("prepare", help="prepare a draft from user-provided snapshots")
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
        result = prepare(args.input, args.out, args.run_id, args.as_of)
        write_result(result, args.out)
        return 0
    except InputError as exc:
        print(f"input error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"I/O error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
