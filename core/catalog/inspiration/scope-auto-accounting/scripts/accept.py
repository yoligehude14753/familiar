# Independently check a scope-auto-accounting demo run against the package's test notifications.
# Run: python3 -I accept.py --outputs DIR   (DIR holds readback.json and rerun-check.json; ../transcript.json is the session)
# Exit 0 only when every check passes.
import argparse
import json
import sys
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
EXPECTED = {"wxpay_demo_001": ("微信支付", "瑞幸咖啡（望京SOHO店）", 2850, "餐饮"), "alipay_demo_002": ("支付宝", "北京地铁", 400, "交通")}


def load(outputs, marker):
    for f in sorted(outputs.glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        if isinstance(d, dict) and "entries" in d and marker(d):
            return d
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--outputs", type=Path, required=True)
    a = ap.parse_args()
    fails, ok = [], []
    first = load(a.outputs, lambda d: d.get("inserted"))
    rerun = load(a.outputs, lambda d: not d.get("inserted") and d.get("duplicates_skipped"))
    if first is None or rerun is None:
        print("FAIL 缺少首次写入读回或重复写入检查")
        return 1
    if first["status"] != "verified" or first["readback_mismatches"]:
        fails.append("首次读回不是 verified 或有差异")
    if not str(first["capture_serial"]).startswith("emulator-"):
        fails.append(f"通知不是从模拟器抓取：{first['capture_serial']}")
    entries = {e["source_key"].split("|")[3]: e for e in first["entries"]}
    if set(entries) != set(EXPECTED):
        fails.append(f"账目来源 {sorted(entries)} 应为 {sorted(EXPECTED)}")
    for tag, (channel, merchant, cents, category) in EXPECTED.items():
        e = entries.get(tag)
        if e and (e["channel"], e["merchant"], e["amount_cents"], e["category"], e["direction"]) != (channel, merchant, cents, category, "expense"):
            fails.append(f"{tag} 读回 {e['channel']}/{e['merchant']}/{e['amount_cents']}/{e['category']} 不对")
    if not any("promo_demo_003" in i["source_key"] for i in first["ignored"]):
        fails.append("淘宝促销通知没有被忽略")
    if sorted(rerun["duplicates_skipped"]) != sorted(first["inserted"]) or rerun["inserted"]:
        fails.append("第二次运行没有把原账目全部判为重复")
    transcript = a.outputs.parent / "transcript.json"
    replies = "\n".join(m["text"] for m in json.loads(transcript.read_text(encoding="utf-8")) if m["role"] == "assistant") if transcript.is_file() else ""
    for needle in ("28.5", "瑞幸", "北京地铁"):
        if needle not in replies:
            fails.append(f"回复没列出 {needle}")
    ok.append(f"模拟器 {first['capture_serial']} 抓到通知，写入 {len(first['inserted'])} 条并读回一致，重跑跳过 {len(rerun['duplicates_skipped'])} 条，促销通知被忽略")
    for line in ok:
        print("OK", line)
    for line in fails:
        print("FAIL", line)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
