#!/usr/bin/env python3
# Validate rental requests and adapt captured HelloRentCar MCP results without network access.
# Run: python3 -I rental.py --request REQUEST --authorization RIGHTS [--search CAPTURE] [--quotes CAPTURE --vehicle-id ID] [--qr CAPTURE] --out REPORT
# Requires Python 3.10+ and explicitly authorized JSON files. Never books or calls a service.
"""Local boundary adapter, not an implementation of the upstream rental service."""
import argparse
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
import sys
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

VERSION = "1.0.0"
TOOLS = ("search_carList_page_v3", "vehicle_more_price_list_v3", "car_more_price_link")
GROUPS = {0, 2, 3, 4, 5, 6, 9, 10, 101}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def text(value, field):
    require(isinstance(value, str) and bool(value.strip()), f"{field}: nonempty string required")
    return value


def number(value, field):
    require(not isinstance(value, bool), f"{field}: invalid number")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f"{field}: invalid number") from None
    require(result.is_finite(), f"{field}: finite number required")
    return result


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def validate_request(request, now):
    require(isinstance(request, dict), "request: object required")
    require(request.get("timezone") == "Asia/Shanghai", "timezone: upstream dateStr supports Asia/Shanghai only")
    require(now.tzinfo is not None, "now: timezone required")
    dates = []
    rental = {}
    for name in ("pickupRentalInfo", "dropoffRentalInfo"):
        info = request.get(name)
        require(isinstance(info, dict), f"{name}: object required")
        cleaned = {}
        for key in ("latitude", "longitude", "cityCode", "dateStr"):
            cleaned[key] = text(info.get(key), f"{name}.{key}")
        require(-90 <= number(cleaned["latitude"], "latitude") <= 90, "latitude: out of range")
        require(-180 <= number(cleaned["longitude"], "longitude") <= 180, "longitude: out of range")
        require(bool(re.fullmatch(r"0\d{2,3}", cleaned["cityCode"])), "cityCode: telephone area code required, not adCode")
        require(bool(re.fullmatch(r"\d{4}年\d{2}月\d{2}日 \d{2}:\d{2}", cleaned["dateStr"])), "dateStr: full YYYY年MM月DD日 HH:mm required")
        dates.append(datetime.strptime(cleaned["dateStr"], "%Y年%m月%d日 %H:%M").replace(tzinfo=ZoneInfo("Asia/Shanghai")))
        for key in ("adCode", "cityName", "locationName"):
            if key in info:
                cleaned[key] = text(info[key], f"{name}.{key}")
        if "adCode" in cleaned:
            require(bool(re.fullmatch(r"\d{6}", cleaned["adCode"])), "adCode: six digits required")
        rental[name] = cleaned
    require(dates[0] > now, "pickup must be in the future")
    require(dates[1] > dates[0], "dropoff must be after pickup")
    group = request.get("groupCode", 0)
    require(type(group) is int and group in GROUPS, "groupCode: unsupported numeric vehicle category")
    brands = request.get("brands", [])
    require(isinstance(brands, list), "brands: array required")
    filters = []
    for brand in brands:
        brand = text(brand, "brand")
        filters.append({"code": brand, "name": brand, "type": 4, "disabled": False, "commonFilter": True, "checkType": "drop"})
    if "budget_yuan" in request:
        require(number(request["budget_yuan"], "budget_yuan") >= 0, "budget_yuan: nonnegative required")
    return {**rental, "groupCode": group, "filter": filters}


def tool_rental_info(info):
    return {key: info[key] for key in ("latitude", "longitude", "cityCode", "dateStr")}


def captured_result(capture, tool_name, expected_arguments):
    require(isinstance(capture, dict) and capture.get("tool_name") == tool_name,
            f"capture.tool_name: expected {tool_name}")
    actual = capture.get("arguments")
    require(isinstance(actual, dict) and actual == expected_arguments,
            f"capture.arguments: does not match this {tool_name} invocation")
    result = capture.get("result")
    require(isinstance(result, dict), "capture.result: MCP result object required")
    return result


def captured_rows(response):
    require(isinstance(response, dict) and response.get("isError") is False, "MCP response error or missing explicit isError=false")
    content = response.get("content")
    require(isinstance(content, list) and bool(content), "MCP content: nonempty array required")
    # The pinned server puts authoritative rows in the first content block.
    # Its second block repeats JSON as text and an empty data array.
    first = content[0]
    require(isinstance(first, dict) and isinstance(first.get("data"), list), "MCP content[0].data: array required")
    require(all(isinstance(row, dict) for row in first["data"]), "MCP rows: objects required")
    return first["data"], first.get("requestId")


def authorize(rights, paths):
    require(isinstance(rights, dict), "authorization: object required")
    require(rights.get("local_processing_approved") is True, "authorization: local processing not approved")
    text(rights.get("permission_basis"), "authorization.permission_basis")
    hashes = rights.get("sha256")
    require(isinstance(hashes, dict), "authorization.sha256: object required")
    for role, path in paths.items():
        require(hashes.get(role) == digest(path), f"authorization: {role} hash mismatch or absent")


def quote_report(response, request, vehicle_id, price_unit):
    rows, request_id = captured_rows(response)
    offers = []
    seen = set()
    for row in rows:
        vehicle = row.get("vehicleInfo")
        require(isinstance(vehicle, dict) and str(vehicle.get("vehicleDisplayGroupId")) == vehicle_id,
                "vehicleInfo.vehicleDisplayGroupId: quote response does not match selected search result")
        goods = text(row.get("goodsId"), "goodsId") if isinstance(row.get("goodsId"), str) else str(row.get("goodsId", ""))
        require(goods not in ("", "None") and goods not in seen, "goodsId: missing or duplicate")
        seen.add(goods)
        supplier = row.get("supplierInfo")
        require(isinstance(supplier, dict), "supplierInfo: object required")
        name = text(supplier.get("supplierName"), "supplierName")
        total = number(row.get("totalPrice"), "totalPrice")
        require(total >= 0, "totalPrice: nonnegative required")
        offers.append({"goods_id": goods, "supplier": name, "total_price_raw": str(total),
                       "origin_total_price_raw": row.get("originTotalPrice"),
                       "score": row.get("siteCommentScore"), "labels": row.get("cornerTerms", []),
                       "insurance": None, "mileage": None, "deposit": None,
                       "total_yuan": str(total) if price_unit == "CNY_yuan" else None,
                       "within_displayed_budget": (total <= number(request["budget_yuan"], "budget_yuan")) if price_unit == "CNY_yuan" and "budget_yuan" in request else None,
                       "comparable_full_cost": False})
    if price_unit == "CNY_yuan":
        offers.sort(key=lambda item: (Decimal(item["total_yuan"]), item["goods_id"]))
    return {"status": "partial_quotes" if offers else "no_suppliers", "request_id": request_id,
            "offers": offers, "ranking": "displayed_total_only" if price_unit == "CNY_yuan" else "unranked_unit_unknown",
            "fee_gaps": ["insurance", "mileage", "deposit"], "full_cost_winner": None}


def validate_qr(response, request, vehicle_id):
    require(isinstance(response, dict) and response.get("isError") is False, "QR MCP response error")
    content = response.get("content")
    require(isinstance(content, list) and bool(content) and isinstance(content[0], dict), "QR content missing")
    raw = text(content[0].get("text"), "QR text")
    match = re.fullmatch(r"下单链接: (https://\S+)", raw)
    require(match is not None, "QR response: unsupported format")
    qr = urlparse(match[1])
    require(qr.scheme == "https" and qr.netloc == "api.cl2wm.cn" and qr.path == "/api/qrcode/code", "QR service URL mismatch")
    encoded = parse_qs(qr.query)
    require(len(encoded.get("text", [])) == 1, "QR target missing or ambiguous")
    target = urlparse(encoded["text"][0])
    require(target.scheme == "https" and target.netloc == "m.hellobike.com" and target.path == "/hellorentmoreprice", "QR target domain/path mismatch")
    params = parse_qs(target.query)
    pickup = request["pickupRentalInfo"]
    expected = {"vehicleDisplayGroupId": vehicle_id, "bizCityCode": pickup["cityCode"],
                "bizCityName": pickup["cityName"], "bizLocationName": pickup["locationName"],
                "bizLatitude": pickup["latitude"], "bizLongitude": pickup["longitude"], "bizAdCode": pickup["adCode"]}
    for field, role in (("startDatetime", "pickupRentalInfo"), ("endDatetime", "dropoffRentalInfo")):
        dt = datetime.strptime(request[role]["dateStr"], "%Y年%m月%d日 %H:%M").replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        expected[field] = str(int(dt.timestamp() * 1000))
    for key, value in expected.items():
        require(params.get(key) == [value], f"QR target {key}: does not match request")
    return {"qr_url": match[1], "verified_target": encoded["text"][0], "booking_confirmed": False,
            "limitation": "Upstream link encodes pickup context and times, not distinct dropoff location. Verify dropoff on provider page."}


def adapt(request, now, search=None, quotes=None, vehicle_id=None, qr=None, price_unit=None):
    arguments = validate_request(request, now)
    require("budget_yuan" not in request or price_unit == "CNY_yuan",
            "budget_yuan: explicit CNY_yuan price unit evidence required")
    search_arguments = {"pickupRentalInfo": tool_rental_info(arguments["pickupRentalInfo"]),
                        "dropoffRentalInfo": tool_rental_info(arguments["dropoffRentalInfo"]),
                        "groupCode": arguments["groupCode"], "filter": arguments["filter"]}
    result = {"adapter_version": VERSION, "status": "request_ready", "network_calls": 0,
              "familiar_verified": False, "booking_confirmed": False,
              "search_call": {"name": TOOLS[0], "arguments": search_arguments},
              "limitations": ["First page only, at most 40 vehicles", "Source service and same-version Familiar execution not verified"]}
    if search is None:
        require(quotes is None and qr is None, "search capture required before quotes or QR")
        return result
    search_response = captured_result(search, TOOLS[0], search_arguments)
    rows, request_id = captured_rows(search_response)
    ids = [text(row.get("vehicleDisplayGroupId"), "vehicleDisplayGroupId") for row in rows]
    require(len(set(ids)) == len(ids), "duplicate vehicleDisplayGroupId")
    result.update(status="vehicles_available" if rows else "no_vehicles", search_request_id=request_id,
                  vehicles=[{key: row.get(key) for key in ("vehicleDisplayGroupId", "groupCode", "vehicleName", "brandName", "groupName")} for row in rows], quote_calls=[])
    vehicle_rows = {str(row["vehicleDisplayGroupId"]): row for row in rows}
    for vehicle in result["vehicles"]:
        source_row = vehicle_rows[vehicle["vehicleDisplayGroupId"]]
        result["quote_calls"].append({"name": TOOLS[1], "arguments": {
            "pickupRentalInfo": tool_rental_info(arguments["pickupRentalInfo"]),
            "dropoffRentalInfo": tool_rental_info(arguments["dropoffRentalInfo"]),
            "groupCode": text(source_row.get("groupCode"), "returned groupCode"),
            "vehicleDisplayGroupId": vehicle["vehicleDisplayGroupId"]}})
    if quotes is not None or qr is not None:
        require(vehicle_id in ids, "selected vehicle was not returned by this search")
        result["selected_vehicle_id"] = vehicle_id
        selected_call = next(call for call in result["quote_calls"]
                             if call["arguments"]["vehicleDisplayGroupId"] == vehicle_id)
        if quotes is not None:
            quote_response = captured_result(quotes, TOOLS[1], selected_call["arguments"])
            result.update(quote_report(quote_response, request, vehicle_id, price_unit))
        require(quotes is not None, "quote capture required before QR")
        if result["offers"]:
            missing = [f"{role}.{key}" for role in ("pickupRentalInfo", "dropoffRentalInfo")
                       for key in ("adCode", "cityName", "locationName") if key not in arguments[role]]
            result["qr_missing_fields"] = missing
            if not missing:
                qr_arguments = {"pickupRentalInfo": arguments["pickupRentalInfo"],
                                "dropoffRentalInfo": arguments["dropoffRentalInfo"],
                                "vehicleDisplayGroupId": vehicle_id}
                result["qr_call"] = {"name": TOOLS[2], "arguments": qr_arguments}
            if qr is not None:
                require(not missing, "QR location metadata missing")
                qr_response = captured_result(qr, TOOLS[2], qr_arguments)
                result["qr"] = validate_qr(qr_response, request, vehicle_id)
        else:
            require(qr is None, "no suppliers: QR must not be presented as a quote")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", required=True, type=Path)
    parser.add_argument("--authorization", required=True, type=Path)
    parser.add_argument("--search", type=Path)
    parser.add_argument("--quotes", type=Path)
    parser.add_argument("--vehicle-id")
    parser.add_argument("--qr", type=Path)
    parser.add_argument("--now", help="ISO timestamp with offset, for reproducible replay only")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    try:
        paths = {role: getattr(args, role) for role in ("request", "search", "quotes", "qr") if getattr(args, role) is not None}
        rights = read_json(args.authorization)
        authorize(rights, paths)
        unit = rights.get("price_unit")
        require(unit in (None, "CNY_yuan"), "price_unit: unsupported unit")
        if unit:
            text(rights.get("price_unit_basis"), "price_unit_basis")
        report = adapt(read_json(args.request), datetime.fromisoformat(args.now) if args.now else datetime.now(timezone.utc),
                       *[read_json(getattr(args, role)) if getattr(args, role) else None for role in ("search", "quotes")],
                       vehicle_id=args.vehicle_id, qr=read_json(args.qr) if args.qr else None, price_unit=unit)
        report.update(run_id="b066-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"),
                      input_sha256={role: digest(path) for role, path in paths.items()},
                      authorization_sha256=digest(args.authorization), price_unit=unit,
                      price_unit_basis=rights.get("price_unit_basis"), replay=bool(args.now))
        output = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        if args.out:
            require(args.out.resolve() not in {p.resolve() for p in [*paths.values(), args.authorization]}, "output must not overwrite an input")
            args.out.write_text(output, encoding="utf-8")
        else:
            print(output, end="")
        return 0
    except (ValueError, TypeError, KeyError, OSError) as exc:
        print(f"blocked: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
