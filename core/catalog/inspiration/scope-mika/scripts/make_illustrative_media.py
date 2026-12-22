#!/usr/bin/env python3
# What: render the scope-mika showcase media (demo.gif, poster.png, demo.mp4) as labelled illustrative frames.
# Run: python3 scripts/make_illustrative_media.py --font NotoSansCJK.ttc --out media
# Needs: Pillow, ffmpeg, Noto Sans CJK (SIL OFL 1.1). Frames are drawn text cards, not a device or Familiar recording.
"""Draw the delegate-then-read-back flow as text cards. Every frame carries an "illustrative, not a real run" label."""

import argparse
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H = 640, 400
INK, MUTED, ACCENT, BG, CARD = "#1d1d1f", "#6e6e73", "#0a7cff", "#f5f5f7", "#ffffff"
LABEL = "示意画面 · 非实机录屏"

# (title, lines): the flow the skill instructions describe, using the example goal from SKILL.md.
STEPS = [
    ("1 确认目标与授权", ["目标：在微信里给文件传输助手发一条消息：1",
                      "设备：用户本人选定并授权的 Android 手机",
                      "授权 JSON 绑定设备 serial 和目标 SHA-256"]),
    ("2 连接 Mika", ["mika connect --device SERIAL --json",
                   "mika doctor  →  connection ok · api_version 1",
                   "doctor 不证明模型或目标 App 可用"]),
    ("3 只提交一次", ["先保存 request UUID，再 task run",
                   "回执丢失或超时：查同一 ID，不重发"]),
    ("4 读同一任务 ID", ["task wait UUID --timeout 45",
                     "running → done（或 waiting_on_phone 交给用户）"]),
    ("5 独立读回再验收", ["adb UI dump 读微信聊天页",
                      "消息原文与目标一致才算通过",
                      "Mika 报告 done 不等于验收通过"]),
]


def card(font_path: str, title: str, lines: list[str]) -> Image.Image:
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    big, mid, small = (ImageFont.truetype(font_path, s) for s in (30, 20, 15))
    d.text((32, 22), "Mika手机助理", font=mid, fill=MUTED)
    d.rounded_rectangle((24, 64, W - 24, H - 56), radius=18, fill=CARD)
    d.text((48, 86), title, font=big, fill=INK)
    y = 150
    for line in lines:
        d.text((48, y), line, font=mid, fill=ACCENT if line.startswith(("mika ", "task ")) else INK)
        y += 42
    d.text((32, H - 40), LABEL, font=small, fill=MUTED)
    return img


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--font", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    frames = [card(a.font, t, ls) for t, ls in STEPS]
    # First frame is the readback step so the card is understandable on its own, then the flow plays in order.
    ordered = [frames[-1], *frames]
    ordered[0].save(out / "poster.png")
    ordered[0].save(out / "demo.gif", save_all=True, append_images=ordered[1:], duration=1000, loop=0, optimize=True)
    # Card icon: 128x128, 6 frames x 0.4 s, the step number pulsing through the flow.
    icon_font = ImageFont.truetype(a.font, 44)
    icons = []
    for i in range(6):
        im = Image.new("RGB", (128, 128), BG)
        dr = ImageDraw.Draw(im)
        dr.rounded_rectangle((10, 10, 118, 118), radius=26, fill=INK)
        dr.rounded_rectangle((30, 40, 98, 88), radius=10, fill=CARD)
        dr.text((64, 64), str(i % 5 + 1) if i < 5 else "✓", font=icon_font, fill=ACCENT, anchor="mm")
        icons.append(im)
    icons[0].save(out / "icon.gif", save_all=True, append_images=icons[1:], duration=400, loop=0, optimize=True)
    with tempfile.TemporaryDirectory() as tmp:
        for i, f in enumerate(ordered):
            f.save(Path(tmp) / f"f{i:02d}.png")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", "1", "-i", str(Path(tmp) / "f%02d.png"),
                        "-vf", "fps=10", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                        str(out / "demo.mp4")], check=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
