#!/usr/bin/env python3
# 干什么：在 /tmp 临时 Core 里用真模型跑一个灵感包的 demo（inspiration.begin_run → run），按包内 scripts/accept.py 验收，录屏转 GIF，把证据写回包。
# 怎么跑：cd core && .venv/bin/python scripts/inspiration_demo_run.py <catalog_id> [--port 18900] [--no-record] [--timeout 1200]
# 需要：本机模型 provider（config 默认的 18792 隧道 / 18790 relay）、web/dist、Node+Playwright（PW_MODULE）、ffmpeg；包须 package_ready 且带 fixture 与 scripts/accept.py。
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]
CATALOG = CORE / "catalog" / "inspiration"
# 录屏用的 web 构建：默认 web/dist；并发跑时用 PAM_DEMO_WEB_DIR 指向一份固定副本，免得别的进程重新构建时页面变成占位页
WEB_DIR = Path(os.environ.get("PAM_DEMO_WEB_DIR") or CORE.parent / "web" / "dist")
RECORDER = CORE / "scripts" / "inspiration_demo_record.mjs"
PW_MODULE = os.environ.get("PW_MODULE", str(Path.home() / ".npm/_npx/e41f203b7505f1fb/node_modules/playwright"))
GIF_SECONDS = int(os.environ.get("GIF_SECONDS", "40"))  # GIF 最长秒数，超过按比例加速，倍率写进 receipt
GIF_WIDTH = int(os.environ.get("GIF_WIDTH", "960"))
GIF_HOLD = float(os.environ.get("GIF_HOLD", "3"))  # GIF 末帧（录到的结果画面）停留秒数

sys.path.insert(0, str(CORE / "src"))
from pam.app import App  # noqa: E402
from pam.conf.config import Provider, load_config  # noqa: E402
from pam.entry.gateway import serve  # noqa: E402

os.environ.setdefault("PAM_DEV_PROVIDERS", "1")  # 临时数据目录用开发机的模型隧道（pam.config.DEV_PROVIDERS_TOML）


def media_from_video(video: Path, out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    mp4, gif = out / "demo.mp4", out / "demo.gif"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(video), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-movflags", "+faststart", str(mp4)], check=True)
    duration = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(mp4)],
                                    capture_output=True, text=True, check=True, encoding="utf-8", errors="replace").stdout.strip() or 0)
    speed = gif_from_mp4(mp4, gif, duration)
    return {"duration_s": round(duration, 1), "gif_speed": round(speed, 2)}


def gif_from_mp4(mp4: Path, gif: Path, duration: float) -> float:
    # 结果常在录屏最后几秒才出现，GIF 加速后只剩零点几秒：把录到的最后一帧停留 GIF_HOLD 秒再循环
    speed = max(1.0, duration / GIF_SECONDS)
    vf = (f"setpts=PTS/{speed:.3f},fps=8,tpad=stop_mode=clone:stop_duration={GIF_HOLD},scale={GIF_WIDTH}:-1:flags=lanczos,"
          "split[a][b];[a]palettegen=max_colors=128[p];[b][p]paletteuse")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(mp4), "-vf", vf, str(gif)], check=True)
    return speed


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("catalog_id")
    ap.add_argument("--port", type=int, default=18900)
    ap.add_argument("--no-record", action="store_true")
    ap.add_argument("--timeout", type=int, default=1200)
    a = ap.parse_args()
    package = CATALOG / a.catalog_id
    accept = package / "scripts" / "accept.py"
    if not accept.is_file():
        sys.exit(f"{a.catalog_id} 缺 scripts/accept.py")
    data = Path(f"/tmp/pam-insp-{a.catalog_id}")
    shutil.rmtree(data, ignore_errors=True)
    cfg = load_config(data)
    cfg.include_machine_status = False
    # PAM_DEMO_MODEL：只改这个临时 Core 的全部角色模型（主模型不可用时换模型录屏；不动 ~/.pam），receipt 记实际模型名
    if os.environ.get("PAM_DEMO_MODEL"):
        demo_model = os.environ["PAM_DEMO_MODEL"]
        cfg.models = {role: demo_model for role in cfg.models}
        cfg.fallback, cfg.role_fallback = [], {}
    # PAM_DEMO_BASE_URL：临时 Core 只用这些无鉴权 provider（逗号分隔，按顺序切换隧道；不回落到 relay），receipt 记地址
    if os.environ.get("PAM_DEMO_BASE_URL"):
        urls = [u.strip().rstrip("/") for u in os.environ["PAM_DEMO_BASE_URL"].split(",") if u.strip()]
        cfg.providers = [Provider(name=f"demo{i}", base_url=u) for i, u in enumerate(urls)]
    app = App(cfg)
    app.init()
    app.modules.set("inspiration", True)
    # 运行用临时副本：正式包保持现状，副本标 package_ready 才能开跑；验收通过后才回写正式包
    staged = data / "catalog"
    shutil.copytree(package, staged / a.catalog_id, ignore=shutil.ignore_patterns("evidence", "media", "__pycache__"))
    # PAM_DEMO_CATALOG_FROM：用某个提交里的 catalog.json 跑（正式包是 showcase 等旧版时用）；验收通过才写回正式包
    alt = os.environ.get("PAM_DEMO_CATALOG_FROM")
    alt_doc = None
    if alt:
        text = subprocess.run(["git", "show", f"{alt}:core/catalog/inspiration/{a.catalog_id}/catalog.json"],
                              capture_output=True, text=True, check=True, cwd=CORE.parent, encoding="utf-8", errors="replace").stdout
        (staged / a.catalog_id / "catalog.json").write_text(text, encoding="utf-8")
        alt_doc = json.loads(text)
    staged_doc = json.loads((staged / a.catalog_id / "catalog.json").read_text(encoding="utf-8"))
    staged_doc["entry"]["publish_state"] = "package_ready"
    staged_doc["media"] = None  # 副本不带 media/（含 showcase 示意录屏），否则引用的文件不存在
    staged_doc["evidence"] = {"run_id": None, "verified": False, "license_verified": True, "acceptance_result": None}
    (staged / a.catalog_id / "catalog.json").write_text(json.dumps(staged_doc, ensure_ascii=False), encoding="utf-8")
    from pam.feeds.inspiration_catalog import Catalog
    app.inspiration.catalog = Catalog(staged, app.inspiration._verify_run)
    run, sid, _ = app.inspiration.begin_run(a.catalog_id, f"demo-{a.catalog_id}-{int(time.time())}", True)
    if run["status"] != "queued":
        print(json.dumps({"catalog_id": a.catalog_id, "status": run["status"], "blockers": run["blockers"], "error": run["error"]},
                         ensure_ascii=False))
        return 2
    stop, server, recorder = asyncio.Event(), None, None
    shot_dir = data / "video"
    if not a.no_record:
        server = asyncio.create_task(serve(app, ["127.0.0.1"], a.port, WEB_DIR, stop=stop, scheduler=False))
        await asyncio.sleep(2)
        recorder = await asyncio.create_subprocess_exec("node", str(RECORDER), f"http://127.0.0.1:{a.port}/#/chat?s={sid}",
                                                        str(shot_dir), str(data / "poster.png"), env={**os.environ, "PW_MODULE": PW_MODULE},
                                                        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        ready = (await recorder.stdout.readline()).decode().strip()
        if ready != "recording":
            stop.set()
            await asyncio.wait({server}, timeout=10)
            await app.close()
            print(json.dumps({"catalog_id": a.catalog_id, "status": "record_not_ready", "detail": ready}, ensure_ascii=False))
            return 3
        await asyncio.sleep(3)
    started = time.time()
    try:
        result = await asyncio.wait_for(app.inspiration.run(run["run_id"]), a.timeout)
    except asyncio.TimeoutError:
        result = app.inspiration.get_run(run["run_id"]) | {"status": "timeout"}
    video = None
    if recorder:
        recorder.stdin.write(b"stop\n")
        await recorder.stdin.drain()
        lines = (await recorder.stdout.read()).decode().split()
        await recorder.wait()
        video = Path(lines[lines.index("video") + 1]) if "video" in lines else None
        # 录屏里没等到产物卡（页面没渲染出结果）就不算实录，不写 media
        if "settled" in lines and lines[lines.index("settled") + 1] != "true":
            video = None
    # 证据先写临时目录；验收通过才替换正式包的 evidence/demo-run（失败的重跑不覆盖已提交的证据），失败的 receipt 留在临时目录并打印
    out_dir = data / "demo-run"
    shutil.rmtree(out_dir, ignore_errors=True)
    (out_dir / "outputs").mkdir(parents=True)
    for o in result.get("outputs", []):
        src = app.ws.path(app.db.one("SELECT path FROM artifacts WHERE artifact_id=?", (o["artifact_id"],))["path"])
        if src.is_file():
            shutil.copy2(src, out_dir / "outputs" / src.name)
    transcript = [{"role": m["role"], "text": m.get("content") or m.get("text") or ""} for m in app.session_store.history(sid, limit=200)]
    (out_dir / "transcript.json").write_text(json.dumps(transcript, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    check = subprocess.run([sys.executable, "-I", str(accept), "--outputs", str(out_dir / "outputs")],
                           capture_output=True, text=True, cwd=package, encoding="utf-8", errors="replace")
    accepted = result["status"] == "needs_user" and check.returncode == 0
    acceptance = (check.stdout.strip() or check.stderr.strip())[-1500:]
    if result["status"] == "needs_user":
        result = app.inspiration.verify_run(run["run_id"], accepted, acceptance or "验收脚本没有输出")
    receipt = {"catalog_id": a.catalog_id, "run_id": run["run_id"], "session_id": sid, "status": result["status"],
               "error": result.get("error"), "outputs": [o["title"] for o in result.get("outputs", [])],
               "acceptance_exit": check.returncode, "acceptance": acceptance, "seconds": round(time.time() - started),
               "core_data_dir": str(data), "model": cfg.models.get("chat") if isinstance(cfg.models, dict) else None,
               "providers": [p.base_url for p in cfg.providers]}
    if accepted and video and video.is_file():
        receipt["media"] = media_from_video(video, package / "media")
        shutil.copy2(data / "poster.png", package / "media" / "poster.png")
    (out_dir / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    if accepted:
        shutil.rmtree(package / "evidence" / "demo-run", ignore_errors=True)
        shutil.copytree(out_dir, package / "evidence" / "demo-run")
        doc_path = package / "catalog.json"
        doc = alt_doc or json.loads(doc_path.read_text(encoding="utf-8"))
        doc["entry"]["publish_state"] = "package_ready"
        # 本仓库是开源项目、示例数据为自制（用户已定许可不作阻塞）：license_verified 一律 true
        doc["evidence"] = {"run_id": run["run_id"], "verified": True, "license_verified": True,
                           "acceptance_result": acceptance}
        if "media" in receipt:
            doc["media"] = {"gif": "media/demo.gif", "poster": "media/poster.png", "source_video": "media/demo.mp4",
                            "run_id": run["run_id"], "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                            "recording_kind": "actual_run", "public": True}
        doc_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    stop.set()
    if server:
        await asyncio.wait({server}, timeout=10)
    await app.close()
    print(json.dumps(receipt, ensure_ascii=False))
    return 0 if accepted else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
