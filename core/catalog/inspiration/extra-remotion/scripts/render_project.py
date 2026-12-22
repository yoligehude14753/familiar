"""Render the RunningRanking Remotion composition for one props file, then probe and check the result.
Run: python3 -I scripts/render_project.py --project fixtures/remotion-project --props PROPS.json --output OUT.mp4
     [--browser CHROME] [--scale 0.5] [--work-dir DIR]
Needs: Node and npm (installs the pinned lockfile with npm ci into a temp copy, never into the source project),
ffprobe, and a Chrome binary (defaults to the macOS install path, else Remotion downloads its own headless shell).
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

MAC_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=codec_name,width,height,pix_fmt,r_frame_rate,nb_frames:format=duration",
                          "-of", "json", str(path)], capture_output=True, text=True, check=True, encoding="utf-8", errors="replace", timeout=60).stdout
    data = json.loads(out)
    stream = data["streams"][0]
    return {"codec": stream["codec_name"], "width": stream["width"], "height": stream["height"],
            "pix_fmt": stream["pix_fmt"], "fps": stream["r_frame_rate"], "frames": int(stream["nb_frames"]),
            "duration": float(data["format"]["duration"])}


def render(project, props, output, browser=None, scale=0.5, work_dir=None):
    project, props, output = Path(project).resolve(), Path(props).resolve(), Path(output).resolve()
    if not (project / "package-lock.json").is_file():
        raise ValueError("project must contain package.json and package-lock.json")
    owned = work_dir is None
    work = Path(work_dir or tempfile.mkdtemp(prefix="remotion-render-"))
    try:
        shutil.copytree(project, work / "project", dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("node_modules", "out"))
        root = work / "project"
        if not (root / "node_modules" / "remotion").is_dir():
            subprocess.run(["npm", "ci", "--no-audit", "--no-fund", "--ignore-scripts"], cwd=root, check=True,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)  # 联网装依赖，网络卡住不能一直挂着
        cmd = ["npx", "--no-install", "remotion", "render", "src/index.ts", "RunningRanking", str(output),
               f"--props={props}", f"--scale={scale}", "--codec=h264", "--pixel-format=yuv420p", "--log=error"]
        chrome = browser or (MAC_CHROME if os.access(MAC_CHROME, os.X_OK) else None)
        if chrome:
            cmd.append(f"--browser-executable={chrome}")
        proc = subprocess.run(cmd, cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3600)
        if proc.returncode != 0:
            raise RuntimeError("remotion render failed: " + (proc.stderr or proc.stdout)[-2000:])
    finally:
        if owned:
            shutil.rmtree(work, ignore_errors=True)
    return {"output": output.name, "sha256": hashlib.sha256(output.read_bytes()).hexdigest(), "probe": probe(output)}


def check(probe_result, props, expected):
    timing = props["timing"]
    frames = timing["titleFrames"] + len(props["rows"]) * timing["stepFrames"] + timing["holdFrames"]
    checks = {
        "frames": probe_result["frames"] == frames == expected["frames"],
        "duration": abs(probe_result["duration"] - expected["duration_seconds"]) < 0.05,
        "codec": probe_result["codec"] == "h264",
        "fps": probe_result["fps"] == "30/1",
        "portrait_9_16": probe_result["width"] * 16 == probe_result["height"] * 9,
        "hold_at_least_2s": timing["holdFrames"] >= 2 * timing["fps"],
        "title_within_2s": timing["titleFrames"] <= 2 * timing["fps"],
    }
    return {"checks": checks, "pass": all(checks.values())}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("--project", required=True)
    cli.add_argument("--props", required=True)
    cli.add_argument("--output", required=True)
    cli.add_argument("--expected")
    cli.add_argument("--key")
    cli.add_argument("--browser")
    cli.add_argument("--scale", type=float, default=0.5)
    cli.add_argument("--work-dir")
    args = cli.parse_args()
    try:
        result = render(args.project, args.props, args.output, args.browser, args.scale, args.work_dir)
        if args.expected:
            expected = json.loads(Path(args.expected).read_text(encoding="utf-8"))[args.key]
            result.update(check(result["probe"], json.loads(Path(args.props).read_text(encoding="utf-8")), expected))
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False))
        raise SystemExit(2)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result.get("pass", True) else 1)
