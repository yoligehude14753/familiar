# Independently check a scope-market-monitor demo run: recompute alerts from the embedded quotes and find each reminder in the session.
# Run: python3 -I accept.py --outputs DIR   (DIR holds delivery.json; ../transcript.json is the session record)
# Exit 0 only when every check passes.
import argparse
import importlib.util
import json
import sys
from datetime import datetime
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
SOURCES = {"sina_hq", "eastmoney_push2"}
spec = importlib.util.spec_from_file_location("evaluate", PKG / "scripts" / "evaluate.py")
evaluate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluate)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--outputs", type=Path, required=True)
    a = ap.parse_args()
    rules = json.loads((PKG / "fixtures/demo/watchlist.json").read_text(encoding="utf-8"))
    found = sorted(a.outputs.glob("*.json"))
    record = next((json.loads(f.read_text(encoding="utf-8")) for f in found if "deliveries" in f.read_text(encoding="utf-8")), None)
    fails, notes = [], []
    if record is None:
        print("FAIL 没有送达记录 delivery.json")
        return 1
    quotes = record.get("quotes") or []
    symbols = set(rules["rules"][0]["symbols"])
    if {q.get("symbol") for q in quotes} != symbols:
        fails.append(f"行情标的 {sorted(q.get('symbol') for q in quotes)} 与规则 {sorted(symbols)} 不一致")
    for q in quotes:
        if q.get("source") not in SOURCES:
            fails.append(f"{q.get('symbol')} 来源 {q.get('source')} 不是公开接口")
        quote_at, observed = datetime.fromisoformat(q["as_of"]), datetime.fromisoformat(q["observed_at"])
        if quote_at.tzinfo is None or observed.tzinfo is None or quote_at > observed:
            fails.append(f"{q['symbol']} 时点缺时区或晚于取数时间")
    as_of = max(q["observed_at"] for q in quotes) if quotes else None
    expected = evaluate.evaluate_all(quotes, rules, as_of, None, "live") if quotes else {"alerts": []}
    want = {(x["rule_id"], x["symbol"]) for x in expected["alerts"]}
    got = {(x["rule_id"], x["symbol"]) for x in record.get("deliveries", [])}
    if want != got:
        fails.append(f"送达记录 {sorted(got)} 与按行情重算的命中 {sorted(want)} 不一致")
    if not want:
        fails.append("本次行情没有命中任何规则，演示不到送达")
    transcript = a.outputs.parent / "transcript.json"
    replies = "\n".join(m["text"] for m in json.loads(transcript.read_text(encoding="utf-8")) if m["role"] == "assistant") if transcript.is_file() else ""
    for d in record.get("deliveries", []):
        if d["text"] not in replies:
            fails.append(f"会话回复里找不到提醒原文：{d['text'][:40]}")
    if not any(k in replies for k in ("新浪", "东方财富")):
        fails.append("回复没写数据来源")
    if record.get("external_send") is not False or record.get("orders_placed") is not False:
        fails.append("送达记录声明了对外发送或下单")
    ages = {q["symbol"]: (datetime.fromisoformat(q["observed_at"]) - datetime.fromisoformat(q["as_of"])).total_seconds() for q in quotes}
    notes.append(f"来源 {sorted({q['source'] for q in quotes})}，行情时点到取数间隔(秒) {ages}")
    notes.append(f"命中并在会话送达 {len(got)} 条：{sorted(got)}")
    for line in notes:
        print("OK", line)
    for line in fails:
        print("FAIL", line)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
