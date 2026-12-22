# Read the current notifications of one connected Android device or emulator through adb dumpsys, read-only.
# Run: python3 -I capture_notifications.py --out capture.json [--serial emulator-5554]   (adb from $ADB or PATH)
# Requires adb and a device the user authorized. Never posts, clicks or dismisses notifications.
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

CST = timezone(timedelta(hours=8))
RECORD = re.compile(r"NotificationRecord\(0x[0-9a-f]+: pkg=(?P<pkg>\S+) user=\S+ id=(?P<id>-?\d+) tag=(?P<tag>\S+) ")
EXTRA = re.compile(r"^\s+android\.(title|text|bigText|subText)=(?:String|SpannableString) \((.*)\)\s*$")
NAMES = {"title": "title", "text": "text", "bigText": "big_text", "subText": "sub_text"}


def adb():
    path = os.environ.get("ADB") or shutil.which("adb")
    if not path:
        raise SystemExit("adb not found: set ADB or put platform-tools on PATH")
    return path


def devices(tool):
    out = subprocess.run([tool, "devices"], capture_output=True, text=True, check=True, encoding="utf-8", errors="replace", timeout=30).stdout  # 手机掉线时 adb 会一直等
    return [line.split()[0] for line in out.splitlines()[1:] if line.strip().endswith("device")]


def parse(text):
    rows, current = [], None
    for line in text.splitlines():
        match = RECORD.search(line)
        if match:
            current = {"package": match["pkg"], "id": int(match["id"]), "tag": None if match["tag"] == "null" else match["tag"],
                       "title": None, "text": None, "big_text": None, "posted_at": None}
            rows.append(current)
            continue
        if current is None:
            continue
        if line.strip().startswith("key=") and "key" not in current:
            current["key"] = line.strip()[4:]
        when = re.match(r"^\s+when=(\d+)", line)
        if when and current["posted_at"] is None:
            current["posted_at"] = datetime.fromtimestamp(int(when.group(1)) / 1000, CST).isoformat(timespec="seconds")
        extra = EXTRA.match(line)
        if extra:
            current[NAMES[extra.group(1)]] = extra.group(2)
    return [r for r in rows if r.get("key")]


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--serial")
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    tool = adb()
    online = devices(tool)
    serial = a.serial or (online[0] if len(online) == 1 else None)
    if serial not in online:
        print(json.dumps({"status": "blocked", "reason": "need exactly one online device or --serial", "devices": online}))
        return 2
    model = subprocess.run([tool, "-s", serial, "shell", "getprop", "ro.product.model"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30).stdout.strip()
    dump = subprocess.run([tool, "-s", serial, "shell", "dumpsys", "notification", "--noredact"],
                          capture_output=True, text=True, check=True, encoding="utf-8", errors="replace", timeout=60).stdout
    rows = parse(dump)
    result = {"status": "captured", "method": "adb shell dumpsys notification --noredact", "serial": serial, "model": model,
              "captured_at": datetime.now(CST).isoformat(timespec="seconds"), "notifications": rows}
    a.out.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({**result, "notifications": len(rows)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
