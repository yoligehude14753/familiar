#!/usr/bin/env python3
"""b-034 演出摄影预演室：独立验收一次运行的产物，按 fixtures/expected 的逐帧机位和声音时点重新做连续播放检查。
Run: python3 -I scripts/accept.py --outputs <产物目录>
Needs: ffmpeg/ffprobe；重渲染 scene.json 用 Core 虚拟环境的 python（PAM_PYTHON 或 core/.venv）。
产物：scene.json、rehearsal.mp4、edit.mp4、rehearsal-check.json、edit-check.json、previs-report.md。
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
results = []


def check(ok, label, detail=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + label + (f" | {detail}" if detail else ""))
    return bool(ok)


def playback(video, expect):
    r = subprocess.run([sys.executable, "-I", str(PKG / "scripts/check_playback.py"), "--video", str(video), "--expect", str(expect)],
                       capture_output=True, text=True, timeout=300, encoding="utf-8", errors="replace")
    try:
        return r.returncode, json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return r.returncode, {"error": (r.stderr or r.stdout)[-300:]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--outputs", type=Path, required=True)
    out = ap.parse_args().outputs
    names = ("scene.json", "rehearsal.mp4", "edit.mp4", "rehearsal-check.json", "edit-check.json", "previs-report.md")
    files = {n: next(iter(sorted(out.rglob(f"*{n}"))), None) for n in names}
    if not check(all(files.values()), "产物含场景源、排演视频、剪辑、两份播放检查和说明", ",".join(n for n, f in files.items() if not f) or "6/6"):
        print(f"SUMMARY {sum(results)}/{len(results)} passed")
        return 1
    for name, expect in (("rehearsal.mp4", "rehearsal.expect.json"), ("edit.mp4", "edit.expect.json")):
        code, res = playback(files[name], PKG / "fixtures/expected" / expect)
        bad = ",".join(k for k, v in res.items() if v is False) or res.get("error", "")
        check(code == 0 and res.get("status") == "ok", f"{name} 连续播放验收（逐帧号、机位切点、道具连续、声画对齐）", bad or f"声画偏差 {res.get('av_offset_ms')}")
        if name == "edit.mp4":
            check(res.get("cuts_seen") == [42, 66], "剪辑在第 42、66 帧切机位，与剪辑表一致", str(res.get("cuts_seen")))
    for name in ("rehearsal-check.json", "edit-check.json"):
        rep = json.loads(files[name].read_text(encoding="utf-8"))
        check(rep.get("status") == "ok" and all(rep.get("checks", {}).values()), f"{name} 是本次运行写出的通过记录",
              ",".join(k for k, v in rep.get("checks", {}).items() if not v))
    scene = json.loads(files["scene.json"].read_text(encoding="utf-8"))
    want = json.loads((PKG / "fixtures/expected/edit.expect.json").read_text(encoding="utf-8"))
    check(scene.get("sounds") == want["sounds"], "scene.json 的声音时点与说明一致", json.dumps(scene.get("sounds"), ensure_ascii=False))
    check([h[1] for h in scene.get("prop", {}).get("holders", [])] == ["小周", "both", "老陈", "table"],
          "纸箱持有顺序：小周→两人→老陈→桌上")
    py = os.environ.get("PAM_PYTHON") or str(PKG.parents[2] / ".venv/bin/python")
    with tempfile.TemporaryDirectory(prefix="b034-accept-") as tmp:
        r = subprocess.run([py, "-I", str(PKG / "scripts/previs.py"), "--scene", str(files["scene.json"]), "--out", tmp],
                           capture_output=True, text=True, timeout=300, encoding="utf-8", errors="replace")
        ok = r.returncode == 0
        if ok:
            code, res = playback(Path(tmp) / "edit.mp4", PKG / "fixtures/expected/edit.expect.json")
            ok = code == 0
        check(ok, "交付的 scene.json 可重开并重新渲染出同样合格的剪辑", (r.stdout or r.stderr).strip()[-200:])
    report = files["previs-report.md"].read_text(encoding="utf-8")
    sections = [s for s in ("排演可读性", "摄影方案", "生成服从性", "后期可用性") if s not in report]
    check(not sections, "说明分开报告排演可读性、摄影方案、生成服从性、后期可用性", ",".join(sections))
    check(all(w in report for w in ("手指", "面部")) and ("口型" in report or "对白" in report), "说明写明手指、面部、口型或真实对白未验证")
    print(f"SUMMARY {sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
