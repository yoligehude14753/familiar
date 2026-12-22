#!/usr/bin/env python3
"""生成本包自制的演示原图（木桌上的白杯、红苹果、笔记本），固定随机种子，结果可复现。
Run: "$PAM_PYTHON" scripts/make_source.py --out fixtures/demo/still-life.png
Needs: Pillow。只为得到一张许可清楚的原图，不是编辑步骤。
"""
import argparse
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

W, H = 1024, 768


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    rng = random.Random(112)
    img = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(img)
    for y in range(H):  # 墙到桌面的渐变
        t = y / H
        c = (int(222 - 30 * t), int(214 - 40 * t), int(200 - 60 * t)) if y < 420 else (int(150 - 40 * (t - .55)), int(103 - 30 * (t - .55)), int(62 - 20 * (t - .55)))
        d.line([0, y, W, y], fill=c)
    for i in range(70):  # 木纹
        y = 420 + rng.randint(0, H - 420)
        d.line([0, y, W, y + rng.randint(-6, 6)], fill=(120 + rng.randint(-15, 10), 80 + rng.randint(-10, 8), 48), width=rng.randint(1, 3))
    sh = Image.new("L", (W, H), 0)
    sd = ImageDraw.Draw(sh)
    for box in ((170, 560, 420, 610), (520, 585, 700, 625), (720, 600, 960, 640)):
        sd.ellipse(box, fill=120)
    img = Image.composite(Image.new("RGB", (W, H), (60, 40, 25)), img, sh.filter(ImageFilter.GaussianBlur(14)))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([200, 380, 380, 590], radius=18, fill=(244, 244, 240), outline=(200, 200, 196), width=3)  # 杯身
    d.ellipse([200, 360, 380, 400], fill=(232, 232, 228), outline=(200, 200, 196), width=3)
    d.ellipse([214, 368, 366, 394], fill=(90, 58, 36))  # 咖啡
    d.arc([350, 420, 440, 530], -80, 80, fill=(236, 236, 232), width=16)  # 把手
    d.ellipse([530, 470, 690, 615], fill=(196, 28, 34))  # 红苹果
    d.ellipse([560, 492, 600, 530], fill=(232, 96, 90))  # 高光
    d.line([610, 478, 622, 440], fill=(92, 60, 30), width=7)  # 果柄
    d.ellipse([622, 438, 668, 462], fill=(70, 140, 60))  # 叶子
    d.polygon([(730, 610), (960, 600), (948, 520), (742, 532)], fill=(58, 92, 140))  # 笔记本
    d.line([(752, 540), (940, 530)], fill=(230, 230, 220), width=3)
    img = img.filter(ImageFilter.GaussianBlur(1.2))
    a.out.parent.mkdir(parents=True, exist_ok=True)
    img.save(a.out, optimize=True)
    print(a.out)


if __name__ == "__main__":
    main()
