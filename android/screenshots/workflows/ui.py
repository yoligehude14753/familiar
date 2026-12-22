# 截图脚本的点按小工具：按界面文字找控件并点中心（uiautomator dump），找不到就往下翻再找。
# 怎么跑：python3 ui.py tap "文字" [--contains] [--scroll N] [--up]；python3 ui.py has "文字"（有就退出 0）；python3 ui.py wait "文字" [秒]
# 需要：环境变量 ANDROID_SERIAL 指向截图模拟器；adb 在 ~/Library/Android/sdk/platform-tools/
import os
import re
import subprocess
import sys
import time

ADB = os.path.expanduser("~/Library/Android/sdk/platform-tools/adb")


def dump() -> list[tuple[str, str, tuple[int, int, int, int]]]:
    subprocess.run([ADB, "shell", "uiautomator", "dump", "/sdcard/u.xml"], capture_output=True)
    xml = subprocess.run([ADB, "shell", "cat", "/sdcard/u.xml"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    out = []
    for node in re.findall(r"<node [^>]*>", xml):
        a = dict(re.findall(r'([\w-]+)="([^"]*)"', node))
        b = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", a.get("bounds", ""))
        if b:
            out.append((a.get("text", ""), a.get("content-desc", ""), tuple(int(x) for x in b.groups())))
    return out


def find(text: str, contains: bool):
    for t, d, b in dump():
        for s in (t, d):
            if s and (text in s if contains else s == text):
                return b
    return None


def swipe(up: bool) -> None:
    a, b = (700, 1700) if up else (1700, 700)
    subprocess.run([ADB, "shell", "input", "swipe", "540", str(a), "540", str(b), "300"])
    time.sleep(1)


def main() -> int:
    cmd, text = sys.argv[1], sys.argv[2]
    if cmd == "wait":  # 等到界面上出现这段文字（最多 N 秒）；中途弹「isn't responding」就点 Wait
        limit = int(sys.argv[3]) if len(sys.argv) > 3 else 90
        t0 = time.time()
        while time.time() - t0 < limit:
            nodes = dump()
            for t, d, b in nodes:
                if t == "Wait":
                    subprocess.run([ADB, "shell", "input", "tap", str((b[0] + b[2]) // 2), str((b[1] + b[3]) // 2)])
            if any(text in (t or d) for t, d, _ in nodes):
                return 0
            time.sleep(3)
        print(f"等不到：{text}", file=sys.stderr)
        return 1
    contains = "--contains" in sys.argv
    up = "--up" in sys.argv
    n = int(sys.argv[sys.argv.index("--scroll") + 1]) if "--scroll" in sys.argv else 0
    for i in range(n + 1):
        b = find(text, contains)
        if b:
            if cmd == "tap":
                subprocess.run([ADB, "shell", "input", "tap", str((b[0] + b[2]) // 2), str((b[1] + b[3]) // 2)])
                time.sleep(1.5)
            return 0
        if i < n:
            swipe(up)
    print(f"没找到：{text}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
