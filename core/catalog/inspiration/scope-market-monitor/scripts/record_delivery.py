# Turn evaluate.py alert drafts into Familiar session reminder messages and a delivery record; never sends elsewhere.
# Run: python3 -I record_delivery.py --receipt EVAL/receipt.json --quotes quotes.json --session-message-out delivery.json
# Requires Python standard library. The agent posts each message text verbatim in its reply, which is the delivery.
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

CST = timezone(timedelta(hours=8))
UNITS = {"fraction": lambda v: f"{v * 100:.2f}%", "CNY": lambda v: f"{v / 1e8:.2f}亿元"}


def show(value, unit):
    return UNITS.get(unit, lambda v: f"{v:g}{unit}")(value)


def message(alert):
    checks = "；".join(f"{c['field']}={show(c['value'], c['unit'])}（阈值 {c['operator']} {show(c['threshold'], c['unit'])}）"
                      for c in alert["conditions"])
    return (f"【行情提醒】{alert['name']}（{alert['symbol']}）命中「{alert['rule_title']}」：{checks}。"
            f"行情时点 {alert['quote_as_of']}，取数 {alert['observed_at']}，来源 {alert['source']}。")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--receipt", type=Path, required=True)
    p.add_argument("--quotes", type=Path, required=True, help="the quotes file that was evaluated, embedded for audit")
    p.add_argument("--session-message-out", type=Path, required=True)
    a = p.parse_args()
    receipt = json.loads(a.receipt.read_text(encoding="utf-8"))
    if receipt.get("status") not in ("live_snapshot_checked", "local_replay_checked"):
        print("receipt is not a checked evaluation", flush=True)
        return 2
    now = datetime.now(CST).replace(microsecond=0).isoformat()
    deliveries = []
    for alert in receipt["alerts"]:
        text = message(alert)
        deliveries.append({"rule_id": alert["rule_id"], "symbol": alert["symbol"], "channel": "familiar_session_message",
                           "mode": alert["mode"], "text": text, "text_sha256": hashlib.sha256(text.encode()).hexdigest(),
                           "prepared_at": now, "status": "posted_in_session_reply"})
    quotes = json.loads(a.quotes.read_text(encoding="utf-8"))
    record = {"channel": "familiar_session_message", "evaluated_as_of": receipt.get("as_of"), "alerts": len(deliveries),
              "deliveries": deliveries, "decisions": receipt.get("decisions", []), "quotes": quotes,
              "quotes_sha256": hashlib.sha256(a.quotes.read_bytes()).hexdigest(), "external_send": False, "orders_placed": False}
    a.session_message_out.write_text(json.dumps(record, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(record, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
