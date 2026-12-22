# Fetch one free, keyless A-share snapshot from Sina (fallback Eastmoney) into a timestamped quotes file.
# Run: python3 -I fetch_quotes.py --symbols sh600519,sz000001 --out quotes.json [--source auto|sina|eastmoney]
# Requires Python standard library and network access. No account, key or token is used.
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

CST = timezone(timedelta(hours=8))
SYMBOL = re.compile(r"^(sh|sz|bj)\d{6}$")
SINA = "https://hq.sinajs.cn/list="
EASTMONEY = "https://push2.eastmoney.com/api/qt/stock/get?fields=f43,f47,f48,f57,f58,f59,f60,f86&secid="
TIMEOUT = 10


def get(url: str, referer: str | None = None) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", **({"Referer": referer} if referer else {})})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        return response.read()


def row(symbol, name, price, prev_close, volume, amount, as_of, source, observed):
    change = price / prev_close - 1 if prev_close else 0.0
    return {"symbol": symbol, "name": name, "source": source, "as_of": as_of.isoformat(), "observed_at": observed.isoformat(),
            "close": price, "prev_close": prev_close, "change_pct": round(change, 6), "abs_change_pct": round(abs(change), 6),
            "volume": volume, "amount": amount}


def sina(symbols, observed):
    text = get(SINA + ",".join(symbols), "https://finance.sina.com.cn").decode("gbk")
    rows = []
    for symbol in symbols:
        match = re.search(rf'hq_str_{symbol}="([^"]*)"', text)
        fields = match.group(1).split(",") if match else []
        if len(fields) < 32 or not fields[0]:
            raise ValueError(f"sina returned no quote for {symbol}")
        as_of = datetime.fromisoformat(f"{fields[30]}T{fields[31]}").replace(tzinfo=CST)
        # volume is shares, amount is yuan
        rows.append(row(symbol, fields[0], float(fields[3]), float(fields[2]), float(fields[8]), float(fields[9]), as_of, "sina_hq", observed))
    return rows


def eastmoney(symbols, observed):
    rows = []
    for symbol in symbols:
        market = {"sh": "1", "sz": "0", "bj": "0"}[symbol[:2]]
        data = json.loads(get(EASTMONEY + f"{market}.{symbol[2:]}"))["data"]
        if not data:
            raise ValueError(f"eastmoney returned no quote for {symbol}")
        scale = 10 ** int(data["f59"])
        as_of = datetime.fromtimestamp(int(data["f86"]), CST)
        # f47 is lots of 100 shares, f48 is yuan
        rows.append(row(symbol, data["f58"], data["f43"] / scale, data["f60"] / scale, float(data["f47"]) * 100, float(data["f48"]),
                        as_of, "eastmoney_push2", observed))
    return rows


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--symbols", required=True, help="comma-separated, e.g. sh600519,sz000001")
    p.add_argument("--source", choices=("auto", "sina", "eastmoney"), default="auto")
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    symbols = [s.strip().lower() for s in a.symbols.split(",") if s.strip()]
    if not symbols or not all(SYMBOL.fullmatch(s) for s in symbols):
        print("symbols must look like sh600519 / sz000001 / bj430047", file=sys.stderr)
        return 2
    order = {"auto": ("sina", "eastmoney"), "sina": ("sina",), "eastmoney": ("eastmoney",)}[a.source]
    errors = []
    for name in order:
        observed = datetime.now(CST).replace(microsecond=0)
        try:
            rows = (sina if name == "sina" else eastmoney)(symbols, observed)
            break
        except (OSError, ValueError, KeyError, TypeError) as exc:
            errors.append(f"{name}: {exc}")
    else:
        print(json.dumps({"status": "blocked", "errors": errors}, ensure_ascii=False))
        return 2
    a.out.write_text(json.dumps(rows, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({"status": "fetched", "source": rows[0]["source"], "fallback_errors": errors, "rows": rows}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
