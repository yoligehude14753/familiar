#!/usr/bin/env python3
# Record the real Familiar web session of one inspiration demo run and export demo.mp4/demo.gif/poster.png into the package.
# Run: python3 ops/inspiration_record.py <catalog_id> <run_id> <session_id> [--url http://127.0.0.1:18877]
# Requires: core venv playwright with installed Chromium, ffmpeg. Records only the given session page; prints no tokens.
from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from playwright.async_api import async_playwright

PACKAGES = Path(__file__).resolve().parents[1] / "core/catalog/inspiration"
VIEWPORT = {"width": 1280, "height": 800}


async def capture(url: str, session_id: str, workdir: Path) -> tuple[Path, Path]:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        context = await browser.new_context(viewport=VIEWPORT, record_video_dir=str(workdir),
                                            record_video_size=VIEWPORT, device_scale_factor=1)
        page = await context.new_page()
        await page.goto(url + "/")
        await page.wait_for_timeout(1500)
        start = page.get_by_role("button", name="继续")
        if await start.count():
            await start.first.click()
            await page.wait_for_timeout(800)
        # Opening #/chat?s= straight after onboarding can leave the history as a loading skeleton; enter chat first.
        await page.goto(f"{url}/#/chat")
        await page.wait_for_timeout(1500)
        await page.goto(f"{url}/#/chat?s={session_id}")
        try:
            await page.wait_for_function(
                "() => document.querySelectorAll('[data-message-id], [data-role=\"assistant\"]').length > 0"
                " || /灵感库示例/.test(document.body.innerText)", timeout=30000)
        except Exception:
            pass
        await page.wait_for_timeout(2500)
        scroller = "document.querySelector('[data-chat-scroll]') || document.scrollingElement"
        await page.evaluate(f"(() => {{ const s = {scroller}; s.scrollTo({{top: 0}}); }})()")
        await page.wait_for_timeout(1500)
        height = await page.evaluate(f"(() => {{ const s = {scroller}; return s.scrollHeight - s.clientHeight; }})()")
        steps = max(1, min(12, int(height // 220) + 1))
        for i in range(1, steps + 1):
            await page.evaluate(f"(() => {{ const s = {scroller}; s.scrollTo({{top: {height} * {i} / {steps}, behavior: 'smooth'}}); }})()")
            await page.wait_for_timeout(900)
        await page.wait_for_timeout(1500)
        poster = workdir / "poster.png"
        await page.screenshot(path=str(poster))
        await context.close()
        await browser.close()
    video = next(workdir.glob("*.webm"))
    return video, poster


def export(video: Path, poster: Path, dest: Path) -> dict:
    dest.mkdir(parents=True, exist_ok=True)
    mp4, gif, png = dest / "demo.mp4", dest / "demo.gif", dest / "poster.png"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(video), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-movflags", "+faststart", str(mp4)], check=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(video), "-vf",
                    "fps=8,scale=800:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=128[p];[b][p]paletteuse=dither=bayer",
                    str(gif)], check=True)
    shutil.copy2(poster, png)
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(mp4)],
                           capture_output=True, text=True, check=True, encoding="utf-8", errors="replace")
    return {"duration_seconds": round(float(probe.stdout.strip()), 2),
            "bytes": {p.name: p.stat().st_size for p in (mp4, gif, png)}}


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog_id")
    parser.add_argument("run_id")
    parser.add_argument("session_id")
    parser.add_argument("--url", default="http://127.0.0.1:18877")
    args = parser.parse_args()
    package = PACKAGES / args.catalog_id
    if not (package / "catalog.json").is_file():
        raise SystemExit(f"unknown package {args.catalog_id}")
    with tempfile.TemporaryDirectory(prefix="insrec-") as temp:
        video, poster = await capture(args.url.rstrip("/"), args.session_id, Path(temp))
        info = export(video, poster, package / "media")
    record = {"catalog_id": args.catalog_id, "run_id": args.run_id, "session_id": args.session_id,
              "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "recording_kind": "actual_run", "source": "Familiar web chat page of this run's session", **info}
    (package / "media" / "recording.json").write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(record, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
