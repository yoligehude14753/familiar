#!/usr/bin/env python3
"""打开编辑结果和原图逐像素比较：区域外必须不变，区域内的目标改动要看得见，并如实记录模型原始输出在区域外改了多少。
Run: "$PAM_PYTHON" check_edit.py --source still-life.png --request edit-request.json --edit outputs/edit [--report outputs/edit/check.json]
Needs: Pillow。只读 edited.png、model-output.png、edit-record.json，不调用任何服务。
"""
import argparse
import colorsys
import hashlib
import json
import sys
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageStat


def region_mask(size, region):
    m = Image.new("L", size, 0)
    d = ImageDraw.Draw(m)
    (d.ellipse if region.get("shape") == "ellipse" else d.rectangle)(region["box"], fill=255)
    return m


def mean_hue(img, mask):
    # 只统计区域里饱和度够高的像素，避免高光和阴影拉偏
    hs = []
    px, mk = img.load(), mask.load()
    for y in range(0, img.size[1], 2):
        for x in range(0, img.size[0], 2):
            if mk[x, y] > 200:
                h, s, v = colorsys.rgb_to_hsv(*(c / 255 for c in px[x, y]))
                if s > 0.35 and v > 0.25:
                    hs.append(h * 360)
    hs.sort()
    return round(hs[len(hs) // 2], 1) if hs else None, len(hs)


def changed_ratio(a, b, mask, invert=False):
    diff = ImageChops.difference(a, b).convert("L").point(lambda v: 255 if v > 12 else 0)
    m = mask.point(lambda v: 0 if v else 255) if invert else mask
    total = ImageStat.Stat(m).sum[0] / 255
    hit = ImageStat.Stat(ImageChops.multiply(diff, m)).sum[0] / 255
    return round(hit / total, 4) if total else 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", type=Path, required=True)
    ap.add_argument("--request", type=Path, required=True)
    ap.add_argument("--edit", type=Path, required=True, help="edit_image.py 的输出目录")
    ap.add_argument("--report", type=Path)
    a = ap.parse_args()
    req = json.loads(a.request.read_text(encoding="utf-8"))
    rec = json.loads((a.edit / "edit-record.json").read_text(encoding="utf-8"))
    original = Image.open(a.source).convert("RGB")
    edited = Image.open(a.edit / "edited.png").convert("RGB")
    model = Image.open(a.edit / "model-output.png").convert("RGB")
    mask = region_mask(original.size, req["region"])
    h0, _ = mean_hue(original, mask)
    h1, n1 = mean_hue(edited, mask)
    lo, hi = req["target_hue_deg"]
    checks = {
        "edited_decodes_same_size": edited.size == original.size,
        "source_unchanged": hashlib.sha256(a.source.read_bytes()).hexdigest() == req["source_sha256"] == rec["source_sha256"],
        "real_model_output_recorded": bool(rec.get("prompt_id")) and len(str(rec.get("model_output_sha256", ""))) == 64
                                      and (a.edit / "model-output.png").is_file(),
        "outside_region_pixel_identical": ImageChops.difference(
            Image.composite(Image.new("RGB", original.size), edited, mask),
            Image.composite(Image.new("RGB", original.size), original, mask)).getbbox() is None,
        "target_change_visible": changed_ratio(original, edited, mask) >= 0.5,
        "target_hue_in_range": h1 is not None and lo <= h1 <= hi,
    }
    report = {"status": "ok" if all(checks.values()) else "failed", "checks": checks,
              "hue_deg": {"before": h0, "after": h1, "target": [lo, hi], "sampled_pixels": n1},
              "changed_inside_region": changed_ratio(original, edited, mask),
              "model_output_changed_outside_region": changed_ratio(original, model, mask, invert=True),
              "note": "model_output_changed_outside_region 是模型原始输出在区域外改动的像素比例，贴回后这些改动被丢弃，交付图区域外与原图逐像素相同。"}
    if a.report:
        a.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
