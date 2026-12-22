#!/usr/bin/env python3
"""调真实的 Qwen-Image-Edit-2509（ComfyUI）做一次局部编辑，再只把批准区域贴回原图，区域外逐像素保持原样。
Run: "$PAM_PYTHON" edit_image.py --request edit-request.json --image still-life.png --out outputs/edit [--comfy http://127.0.0.1:18190]
Needs: Pillow；一个已加载 qwen_image_edit_2509 权重的 ComfyUI（地址用 --comfy 或环境变量 EDIT_COMFY_URL）。
不改原图。服务不可用时 status=blocked、退出码 3，不生成任何替代图。
"""
import argparse
import hashlib
import io
import json
import os
import sys
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

MODELS = {"unet": "qwen_image_edit_2509_fp8_e4m3fn.safetensors", "clip": "qwen_2.5_vl_7b_fp8_scaled.safetensors",
          "vae": "qwen_image_vae.safetensors"}


# 编辑服务经 ssh 隧道挂在本机回环地址，不能走系统/环境代理
DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(base, path, data=None, ctype="application/json", timeout=60):
    req = urllib.request.Request(base + path, data=data, headers={"Content-Type": ctype} if data else {})
    with DIRECT.open(req, timeout=timeout) as r:
        return r.read()


def upload(base, png: Path):
    boundary = uuid.uuid4().hex
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{uuid.uuid4().hex[:8]}-{png.name}\"\r\n"
            "Content-Type: image/png\r\n\r\n").encode() + png.read_bytes() + f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"overwrite\"\r\n\r\ntrue\r\n--{boundary}--\r\n".encode()
    return json.loads(call(base, "/upload/image", body, f"multipart/form-data; boundary={boundary}"))["name"]


def workflow(name, instruction, negative, seed, steps, cfg):
    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": MODELS["unet"], "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": MODELS["clip"], "type": "qwen_image", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": MODELS["vae"]}},
        "4": {"class_type": "LoadImage", "inputs": {"image": name}},
        "5": {"class_type": "TextEncodeQwenImageEditPlus", "inputs": {"clip": ["2", 0], "vae": ["3", 0], "image1": ["4", 0], "prompt": instruction}},
        "6": {"class_type": "TextEncodeQwenImageEditPlus", "inputs": {"clip": ["2", 0], "vae": ["3", 0], "image1": ["4", 0], "prompt": negative}},
        "7": {"class_type": "VAEEncode", "inputs": {"pixels": ["4", 0], "vae": ["3", 0]}},
        "8": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["1", 0], "shift": 3.0}},
        "9": {"class_type": "KSampler", "inputs": {"model": ["8", 0], "positive": ["5", 0], "negative": ["6", 0], "latent_image": ["7", 0],
                                                    "seed": seed, "steps": steps, "cfg": cfg, "sampler_name": "euler", "scheduler": "simple", "denoise": 1.0}},
        "10": {"class_type": "VAEDecode", "inputs": {"samples": ["9", 0], "vae": ["3", 0]}},
        "11": {"class_type": "SaveImage", "inputs": {"images": ["10", 0], "filename_prefix": "v-edit-image"}},
    }


def mask_for(size, region, feather):
    m = Image.new("L", size, 0)
    d = ImageDraw.Draw(m)
    box = region["box"]
    (d.ellipse if region.get("shape") == "ellipse" else d.rectangle)(box, fill=255)
    if feather:
        # 只往区域内羽化，区域外保持 0，保证外面逐像素不变
        inner = m.filter(ImageFilter.GaussianBlur(feather))
        m = ImageChops.multiply(m, inner.point(lambda v: min(255, v * 2)))
    return m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--request", type=Path, required=True)
    ap.add_argument("--image", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--comfy", default=os.environ.get("EDIT_COMFY_URL", "http://127.0.0.1:18190"))
    ap.add_argument("--timeout", type=int, default=900)
    a = ap.parse_args()
    req = json.loads(a.request.read_text(encoding="utf-8"))
    src_bytes = a.image.read_bytes()
    sha = hashlib.sha256(src_bytes).hexdigest()
    if req.get("source_sha256") and req["source_sha256"] != sha:
        print(json.dumps({"status": "error", "error": "原图 SHA256 和编辑请求里批准的不一致，区域不能套用"}, ensure_ascii=False))
        return 2
    base = a.comfy.rstrip("/")
    try:
        stats = json.loads(call(base, "/system_stats", timeout=10))
        info = json.loads(call(base, f"/object_info/UNETLoader", timeout=10))
        names = info["UNETLoader"]["input"]["required"]["unet_name"][0]
        if MODELS["unet"] not in names:
            raise RuntimeError(f"ComfyUI 里没有 {MODELS['unet']}")
    except Exception as exc:  # 服务不通或没装权重：如实报阻塞，不画替代图
        print(json.dumps({"status": "blocked", "error": f"编辑服务不可用：{exc}", "endpoint": base}, ensure_ascii=False))
        return 3
    a.out.mkdir(parents=True, exist_ok=True)
    started = time.time()
    name = upload(base, a.image)
    seed = int(req.get("seed", 34))
    wf = workflow(name, req["instruction"], req.get("negative", ""), seed, int(req.get("steps", 20)), float(req.get("cfg", 2.5)))
    pid = json.loads(call(base, "/prompt", json.dumps({"prompt": wf, "client_id": "v-edit-image"}).encode()))["prompt_id"]
    hist = {}
    while time.time() - started < a.timeout:
        hist = json.loads(call(base, f"/history/{pid}")).get(pid) or {}
        if hist.get("status", {}).get("completed") or hist.get("status", {}).get("status_str") == "error":
            break
        time.sleep(3)
    files = [img for node in (hist.get("outputs") or {}).values() for img in node.get("images", [])]
    if not files:
        print(json.dumps({"status": "failed", "error": "ComfyUI 没有返回编辑结果", "prompt_id": pid,
                          "comfy_status": hist.get("status")}, ensure_ascii=False))
        return 1
    f = files[0]
    raw = call(base, f"/view?filename={urllib.parse.quote(f['filename'])}&subfolder={urllib.parse.quote(f.get('subfolder', ''))}&type={f.get('type', 'output')}")
    original = Image.open(io.BytesIO(src_bytes)).convert("RGB")
    model_out = Image.open(io.BytesIO(raw)).convert("RGB")
    resized = model_out.size != original.size
    if resized:
        model_out = model_out.resize(original.size, Image.LANCZOS)
    model_out.save(a.out / "model-output.png")
    mask = mask_for(original.size, req["region"], int(req.get("feather", 6)))
    mask.save(a.out / "region-mask.png")
    Image.composite(model_out, original, mask).save(a.out / "edited.png")
    record = {"status": "ok", "endpoint": base, "comfyui_version": stats.get("system", {}).get("comfyui_version"),
              "models": MODELS, "prompt_id": pid, "seed": seed, "steps": wf["9"]["inputs"]["steps"], "cfg": wf["9"]["inputs"]["cfg"],
              "instruction": req["instruction"], "region": req["region"], "source_sha256": sha,
              "model_output_sha256": hashlib.sha256(raw).hexdigest(), "model_output_resized_to_source": resized,
              "seconds": round(time.time() - started, 1),
              "composite": "模型输出只在批准区域内（区域内羽化）贴回原图，区域外取原图像素"}
    (a.out / "edit-record.json").write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: record[k] for k in ("status", "prompt_id", "seconds", "model_output_sha256")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
