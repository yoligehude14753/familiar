# Evaluate timestamped quotes (a fetch_quotes.py snapshot or a replay file) against rules into alert drafts; never sends or fetches.
# Run: python3 -I evaluate.py --quotes FILE --rule FILE --as-of ISO --out DIR [--state FILE] [--mode live|file_replay]
# Requires Python standard library. The rule file holds one rule or {"rules": [...]}.
from __future__ import annotations

import argparse
import hashlib
import json
import math
import operator
from datetime import datetime, time
from pathlib import Path

OPS = {"gt": operator.gt, "gte": operator.ge, "lt": operator.lt, "lte": operator.le}
FIELDS = {"close", "change_pct", "abs_change_pct", "volume", "amount"}


def instant(value):
    date = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if date.tzinfo is None:
        raise ValueError("timestamps require a timezone")
    return date


def window_bound(value, as_of):
    """Absolute ISO instant, or a time of day with offset such as 09:30:00+08:00 applied to the as_of date."""
    text = str(value)
    if "T" in text or len(text) >= 10 and text[4] == "-":
        return instant(text)
    clock = time.fromisoformat(text)
    if clock.tzinfo is None:
        raise ValueError("timestamps require a timezone")
    day = instant(as_of).astimezone(clock.tzinfo).date()
    return datetime.combine(day, clock)


def sources(rule):
    return [rule["source"]] if isinstance(rule["source"], str) else list(rule["source"])


def number(value):
    if isinstance(value, bool):
        raise ValueError("boolean is not a quote number")
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("numeric value must be finite")
    return value


def validate_rule(rule, as_of="2026-01-01T00:00:00+00:00"):
    for key in ("id", "symbols", "source", "conditions", "logic", "window_start", "window_end",
                "max_age_seconds", "cooldown_seconds"):
        if not rule.get(key) and rule.get(key) != 0:
            raise ValueError(f"rule requires {key}")
    if not isinstance(rule["symbols"], list) or not all(isinstance(s, str) and s for s in rule["symbols"]):
        raise ValueError("symbols must be an explicit nonempty list")
    if rule["logic"] not in ("AND", "OR"):
        raise ValueError("logic must be AND or OR")
    if not isinstance(rule["conditions"], list) or not rule["conditions"]:
        raise ValueError("conditions must be nonempty")
    for c in rule["conditions"]:
        if c["field"] not in FIELDS or c["operator"] not in OPS:
            raise ValueError("unsupported field or operator")
        number(c["threshold"])
        if not c.get("unit"):
            raise ValueError("each condition requires an explicit unit, change_pct is a fraction")
        if c["field"] in ("change_pct", "abs_change_pct") and c["unit"] != "fraction":
            raise ValueError("change_pct unit must be fraction")
    if number(rule["max_age_seconds"]) <= 0 or number(rule["cooldown_seconds"]) < 0:
        raise ValueError("max_age_seconds must be positive and cooldown_seconds nonnegative")
    if not sources(rule) or not all(isinstance(s, str) and s for s in sources(rule)):
        raise ValueError("source must be a nonempty string or list")
    if window_bound(rule["window_start"], as_of) >= window_bound(rule["window_end"], as_of):
        raise ValueError("window must start before it ends")


def evaluate(quotes, rule, as_of, state=None, mode="file_replay"):
    """Pure evaluation adapted from upstream AND/OR, scope, freshness and cooldown concepts."""
    validate_rule(rule, as_of)
    cutoff = instant(as_of)
    start, end = window_bound(rule["window_start"], as_of), window_bound(rule["window_end"], as_of)
    state = json.loads(json.dumps(state or {}))
    # State is bound to the full rule, so changing conditions cannot reuse an old active edge.
    revision = hashlib.sha256(json.dumps(rule, sort_keys=True).encode()).hexdigest()
    events, decisions = [], []
    for index, row in enumerate(quotes, 1):
        try:
            for key in ("symbol", "source", "as_of", "observed_at"):
                if not row.get(key):
                    raise ValueError(f"missing {key}")
            symbol = row["symbol"]
            quote_time, observed = instant(row["as_of"]), instant(row["observed_at"])
            if row["source"] not in sources(rule) or symbol not in rule["symbols"]:
                reason = "outside_source_or_symbols"
            elif observed > cutoff or not start <= observed < end:
                reason = "outside_monitoring_window"
            elif (observed - quote_time).total_seconds() < 0:
                reason = "future_quote"
            elif (observed - quote_time).total_seconds() > number(rule["max_age_seconds"]):
                reason = "stale_quote"
            else:
                key = revision + ":" + symbol
                prior = state.get(key, {})
                if prior.get("quote_time") and quote_time <= instant(prior["quote_time"]):
                    decisions.append({"rule_id": rule["id"], "row": index, "symbol": symbol, "reason": "duplicate_or_out_of_order_quote"})
                    continue
                if prior.get("observed_at") and observed < instant(prior["observed_at"]):
                    raise ValueError("observed_at is out of order")
                checks = [{"field": c["field"], "operator": c["operator"],
                           "threshold": number(c["threshold"]), "unit": c["unit"],
                           "value": number(row[c["field"]]),
                           "hit": OPS[c["operator"]](number(row[c["field"]]), number(c["threshold"]))}
                          for c in rule["conditions"]]
                hit = (all if rule["logic"] == "AND" else any)(c["hit"] for c in checks)
                last_fire = prior.get("last_fire")
                cooling = last_fire and (observed - instant(last_fire)).total_seconds() < number(rule["cooldown_seconds"])
                reason = "not_hit"
                if hit:
                    reason = "same_crossing" if prior.get("active") else "cooldown" if cooling else "alert_draft"
                    if reason == "alert_draft":
                        events.append({"rule_id": rule["id"], "rule_title": rule.get("title", rule["id"]), "symbol": symbol,
                                       "name": row.get("name", symbol), "source": row["source"],
                                       "quote_as_of": row["as_of"], "observed_at": row["observed_at"],
                                       "logic": rule["logic"], "conditions": checks,
                                       "mode": mode, "delivery": "not_sent"})
                        last_fire = row["observed_at"]
                # A crossing suppressed by cooldown may emit after cooldown if still active.
                state[key] = {"active": hit and reason != "cooldown", "quote_time": row["as_of"],
                              "observed_at": row["observed_at"], "last_fire": last_fire}
            decisions.append({"rule_id": rule["id"], "row": index, "symbol": row.get("symbol"), "reason": reason,
                              "age_seconds": (observed - quote_time).total_seconds()})
        except (ValueError, TypeError, KeyError) as exc:
            raise ValueError(f"quote row {index}: {exc}") from exc
    return {"status": "live_snapshot_checked" if mode == "live" else "local_replay_checked", "run_id": None,
            "live_monitoring": False, "alerts": events, "decisions": decisions, "state": state, "sent": False}


def evaluate_all(quotes, rules, as_of, state=None, mode="file_replay"):
    """Evaluate every rule in turn, threading one shared state through them."""
    rules = rules["rules"] if isinstance(rules, dict) and "rules" in rules else [rules]
    merged = {"alerts": [], "decisions": []}
    for rule in rules:
        result = evaluate(quotes, rule, as_of, state, mode)
        state = result["state"]
        merged["alerts"] += result["alerts"]
        merged["decisions"] += result["decisions"]
    return {**result, **merged, "state": state, "as_of": as_of}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--quotes", type=Path)
    p.add_argument("--rule", type=Path)
    p.add_argument("--as-of")
    p.add_argument("--state", type=Path, help="read previous state, new state is in output receipt")
    p.add_argument("--mode", choices=("file_replay", "live"), default="file_replay",
                   help="live only for a snapshot fetched just now by fetch_quotes.py")
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    try:
        if not all((a.quotes, a.rule, a.as_of)):
            raise ValueError("quote file, explicit rule and --as-of are required")
        result = evaluate_all(json.loads(a.quotes.read_text(encoding="utf-8")), json.loads(a.rule.read_text(encoding="utf-8")), a.as_of,
                              json.loads(a.state.read_text(encoding="utf-8")) if a.state else None, a.mode)
        result["input_sha256"] = {str(x): hashlib.sha256(x.read_bytes()).hexdigest() for x in (a.quotes, a.rule)}
        code = 0
    except (ValueError, OSError, TypeError, KeyError) as exc:
        result, code = {"status": "blocked", "run_id": None, "blockers": [str(exc)], "sent": False}, 2
    (a.out / "receipt.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
