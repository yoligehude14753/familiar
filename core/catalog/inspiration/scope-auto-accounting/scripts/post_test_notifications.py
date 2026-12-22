# Post the package's test payment notifications onto an emulator with adb (run by the demo harness, not by the agent).
# Run: python3 -I post_test_notifications.py --notifications ../fixtures/demo/test-notifications.json --serial emulator-5600
# Requires adb and a disposable emulator. Notifications come from com.android.shell and are clearly test data.
import argparse
import json
import os
import shlex
import shutil
import subprocess
import time
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument("--notifications", type=Path, required=True)
p.add_argument("--serial", required=True)
a = p.parse_args()
tool = os.environ.get("ADB") or shutil.which("adb")
for n in json.loads(a.notifications.read_text(encoding="utf-8")):
    command = "cmd notification post -S bigtext -t " + " ".join(shlex.quote(x) for x in (n["title"], n["tag"], n["text"]))
    subprocess.run([tool, "-s", a.serial, "shell", command], check=True, capture_output=True, timeout=30)
    print("posted", n["tag"])
    time.sleep(1.5)  # shell 包连发会被系统通知限流丢掉
