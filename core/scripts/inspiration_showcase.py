#!/usr/bin/env python3
# 把分流表里 kind=reuse_media 的条目改为 showcase：拷入旧灵感库的示意录屏，source 换成可公开引用。
# 用法：python3 core/scripts/inspiration_showcase.py [--apply]（默认只打印计划；可重复运行，已转换的条目跳过）
# 需要：ffmpeg（GIF 转 mp4）、旧库 DEMOS 目录、分流表 TRIAGE。
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

TRIAGE = Path(os.environ.get("TRIAGE", "/Users/yoligehude/Documents/familiar-capability-research/additional-review/phase1-triage.json"))
DEMOS = Path(os.environ.get("DEMOS", "/Users/yoligehude/Documents/pam-wt-inspiration/inspiration/catalog/demos"))
CATALOG = Path(__file__).resolve().parents[1] / "catalog" / "inspiration"
# 一项对应多个旧素材时按工作定义挑：团队周报不能用个人周复盘录屏
PICK = {"a-225": "sc-weekly-report"}
SOURCE_NOTE = "references/historical-sources.json"


def old_id(item: dict) -> str:
    if item["id"] in PICK:
        return PICK[item["id"]]
    m = re.search(r"demo\.gif：(\S+)", item["why"])
    if not m:
        raise SystemExit(f"{item['id']}: 分流表里找不到旧素材 id：{item['why']}")
    return m.group(1)


def safe_source(url: str) -> bool:
    return url.startswith(("http://", "https://")) or not re.match(r"^[a-z][a-z0-9+.-]*:", url) and not url.startswith("/")


def convert(item: dict, apply: bool) -> str:
    pkg = CATALOG / item["id"]
    doc_path = pkg / "catalog.json"
    doc = json.loads(doc_path.read_text(encoding="utf-8"))
    if doc["entry"]["publish_state"] == "showcase":
        return "skip（已是 showcase）"
    src = DEMOS / old_id(item) / "preview"
    gif, poster = src / "demo.gif", src / "poster.png"
    if not gif.is_file() or not poster.is_file():
        raise SystemExit(f"{item['id']}: 缺旧素材 {src}")
    if not apply:
        return f"plan ← {src.parent.name}"
    media = pkg / "media"
    media.mkdir(exist_ok=True)
    shutil.copy2(gif, media / "demo.gif")
    shutil.copy2(poster, media / "poster.png")
    mp4 = media / "demo.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(gif), "-movflags", "+faststart", "-pix_fmt", "yuv420p",
                    "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-c:v", "libx264", "-crf", "23", str(mp4)], check=True)
    # 本机路径不能出现在公开目录里：原始来源整份留在包内 references，source 只保留可公开引用
    entry = doc["entry"]
    kept = [s for s in entry["source"] if safe_source(s.get("url", ""))]
    local = [s for s in entry["source"] if not safe_source(s.get("url", ""))]
    if local:
        (pkg / SOURCE_NOTE).write_text(json.dumps(local, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        kept.append({"url": SOURCE_NOTE, "license": "; ".join(sorted({s.get("license", "unknown") for s in local}))})
    entry["source"] = kept
    entry["publish_state"] = "showcase"
    recorded = datetime.fromtimestamp(gif.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")
    doc["media"] = {"gif": "media/demo.gif", "poster": "media/poster.png", "source_video": "media/demo.mp4",
                    "run_id": None, "recorded_at": recorded, "recording_kind": "illustrative", "public": True}
    doc_path.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return f"done ← {src.parent.name}"


def main() -> None:
    apply = "--apply" in sys.argv
    items = [i for i in json.loads(TRIAGE.read_text(encoding="utf-8")) if i["kind"] == "reuse_media"]
    for item in items:
        print(item["id"], convert(item, apply))
    print(f"{len(items)} 项，{'已写入' if apply else '预演（加 --apply 写入）'}")


if __name__ == "__main__":
    main()
