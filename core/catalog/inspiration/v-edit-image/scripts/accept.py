#!/usr/bin/env python3
"""v-edit-image 图片精修工作室：独立验收一次运行的产物，按包内原图和编辑请求重新逐像素核对。
Run: python3 -I scripts/accept.py --outputs <产物目录>
Needs: Core 虚拟环境的 python（PAM_PYTHON 或 core/.venv，带 Pillow）跑 scripts/check_edit.py。
产物：edited.png、model-output.png、region-mask.png、edit-record.json、check.json。
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import shutil
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
SRC = PKG / "fixtures/demo/still-life.png"
REQ = PKG / "fixtures/demo/edit-request.json"
results = []


def check(ok, label, detail=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + label + (f" | {detail}" if detail else ""))
    return bool(ok)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--outputs", type=Path, required=True)
    out = ap.parse_args().outputs
    names = ("edited.png", "model-output.png", "region-mask.png", "edit-record.json", "check.json")
    files = {n: next(iter(sorted(out.rglob(f"*{n}"))), None) for n in names}
    if not check(all(files.values()), "产物含编辑结果、模型原始输出、区域、编辑记录和核对报告", ",".join(n for n, f in files.items() if not f) or "5/5"):
        print(f"SUMMARY {sum(results)}/{len(results)} passed")
        return 1
    rec = json.loads(files["edit-record.json"].read_text(encoding="utf-8"))
    req = json.loads(REQ.read_text(encoding="utf-8"))
    check(rec.get("status") == "ok" and rec.get("prompt_id") and rec.get("models", {}).get("unet", "").startswith("qwen_image_edit_2509"),
          "编辑记录来自真实 Qwen-Image-Edit-2509 调用（有 ComfyUI prompt_id 和模型文件名）", str(rec.get("prompt_id")))
    check(rec.get("source_sha256") == req["source_sha256"] and rec.get("region") == req["region"] and rec.get("seed") == req["seed"],
          "编辑用的是批准的原图、区域和种子")
    py = os.environ.get("PAM_PYTHON") or str(PKG.parents[2] / ".venv/bin/python")
    with tempfile.TemporaryDirectory(prefix="vedit-accept-") as tmp:
        for n in ("edited.png", "model-output.png", "edit-record.json"):
            shutil.copy2(files[n], Path(tmp) / n)
        r = subprocess.run([py, "-I", str(PKG / "scripts/check_edit.py"), "--source", str(SRC), "--request", str(REQ), "--edit", tmp],
                           capture_output=True, text=True, timeout=300, encoding="utf-8", errors="replace")
        try:
            mine = json.loads(r.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            mine = {"checks": {}, "error": r.stderr[-300:]}
    for key, label in (("edited_decodes_same_size", "结果可解码，尺寸与原图一致"),
                       ("source_unchanged", "原图未被覆盖"),
                       ("outside_region_pixel_identical", "批准区域外与原图逐像素相同"),
                       ("target_change_visible", "区域内改动可见（≥50% 像素变化）"),
                       ("target_hue_in_range", f"区域内主色相落在目标 {req['target_hue_deg']} 度")):
        check(mine.get("checks", {}).get(key) is True, label, json.dumps(mine.get("hue_deg"), ensure_ascii=False) if key == "target_hue_in_range" else "")
    theirs = json.loads(files["check.json"].read_text(encoding="utf-8"))
    check(theirs.get("status") == "ok" and theirs.get("hue_deg") == mine.get("hue_deg"), "交付的 check.json 与验收重算一致")
    check("model_output_changed_outside_region" in theirs, "如实记录模型原始输出在区域外的改动比例",
          str(theirs.get("model_output_changed_outside_region")))
    print(f"SUMMARY {sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
