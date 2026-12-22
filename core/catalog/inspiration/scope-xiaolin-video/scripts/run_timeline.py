#!/usr/bin/env python3
"""Fact-checked finance explainer: facts -> say narration -> upstream timeline -> Remotion render.

Run: python3 -I run_timeline.py --episode fixtures/episode.json --facts fixtures/facts.json
         --assets fixtures/assets.json --host fixtures/host.json --art fixtures/art --out OUT [--render]
Uses the vendored digital-human-koubo finance-explainer build_timeline.py (MIT, scripts/upstream).
--render copies scripts/upstream/engine into OUT/engine, installs the pinned Remotion 4.0.408 packages
with npm (network on first run) and renders OUT/episode.mp4. Remotion has its own license: free for
individuals and companies of up to three people, a company license otherwise (remotion.dev/license).
Set FINANCE_EXPLAINER_ROOT to use a different reviewed upstream checkout instead of the vendored copy.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_facts  # noqa: E402
import narrate_say  # noqa: E402


def upstream_root():
    root = os.environ.get("FINANCE_EXPLAINER_ROOT")
    if root:
        base = Path(root).expanduser().resolve()
        return base / "scripts" / "build_timeline.py", base / "templates" / "engine"
    return HERE / "upstream" / "build_timeline.py", HERE / "upstream" / "engine"


def run(cmd, cwd=None, log=None):
    done = subprocess.run([str(c) for c in cmd], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if log:
        Path(log).write_text(done.stdout + done.stderr, encoding="utf-8")
    if done.returncode:
        raise RuntimeError(f"{Path(str(cmd[0])).name} exited {done.returncode}: {(done.stderr or done.stdout)[-600:]}")
    return done.stdout


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("episode", "facts", "assets", "host", "art", "out"):
        cli.add_argument(f"--{name}", required=True)
    cli.add_argument("--render", action="store_true")
    cli.add_argument("--browser", default=os.environ.get("REMOTION_BROWSER", ""),
                     help="Chrome/Chromium executable; avoids Remotion downloading its headless shell")
    cli.add_argument("--crf", type=int, help="Override the upstream CRF 16 for smaller review renders")
    cli.add_argument("--badge", default="系统合成语音 · 资料来自 FDIC 与美联储公告")
    a = cli.parse_args()
    out = Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    builder, engine_src = upstream_root()
    if not builder.is_file():
        print(json.dumps({"error": f"upstream builder not found: {builder}"}, ensure_ascii=False))
        return 2
    report = {"steps": []}
    try:
        facts = check_facts.check(a.episode, a.facts)
        (out / "fact-check.json").write_text(json.dumps(facts, ensure_ascii=False, indent=2), encoding="utf-8")
        report["steps"].append({"step": "check_facts", "ok": facts["ok"]})
        if not facts["ok"]:
            raise ValueError("fact check failed: " + "; ".join(facts["problems"]))
        voice = narrate_say.narrate(a.episode, out / "narration")
        report["steps"].append({"step": "narrate_say", **voice})
        engine = out / "engine"
        public = engine / "public"
        if engine.exists() and not (engine / "node_modules").exists():
            shutil.rmtree(engine)
        shutil.copytree(engine_src, engine, dirs_exist_ok=True, ignore=shutil.ignore_patterns("node_modules", "package.upstream.json"))
        for sub in ("assets", "host"):
            (public / sub).mkdir(parents=True, exist_ok=True)
        shutil.copy(Path(a.art) / "title_card.png", public / "assets" / "title_card.png")
        shutil.copy(Path(a.art) / "anchor.png", public / "host" / "anchor.png")
        summary = run([sys.executable, "-I", builder, a.episode, out / "narration" / "timings.json", public,
                       "--assets", a.assets, "--host", a.host, "--badge", a.badge], log=out / "build_timeline.log")
        tl = json.loads((public / "timeline.json").read_text(encoding="utf-8"))
        tl["meta"]["channel"] = json.loads(Path(a.episode).read_text(encoding="utf-8"))["meta"]["channel"]
        tl["sfx"] = []  # upstream sound effects are not bundled; no sfx files are shipped with this package
        (public / "timeline.json").write_text(json.dumps(tl, ensure_ascii=False, indent=1), encoding="utf-8")
        report["steps"].append({"step": "build_timeline", "summary": summary.strip(), "duration": tl["meta"]["duration"],
                                "beats": len(tl["beats"]), "subs": len(tl["subs"]),
                                "missing_assets": [k for k, v in tl["assets"].items() if not v.get("src")]})
        if a.render:
            npm, npx = shutil.which("npm"), shutil.which("npx")
            if not (npm and npx):
                raise ValueError("npm and npx are required for --render")
            if not (engine / "node_modules" / "remotion").is_dir():
                run([npm, "install", "--no-audit", "--no-fund", "--ignore-scripts", "--fetch-retries=5"], cwd=engine,
                    log=out / "npm-install.log")
            browser = a.browser or next((c for c in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                                                     shutil.which("chromium") or "", shutil.which("google-chrome") or "") if c and Path(c).is_file()), "")
            cmd = [npx, "remotion", "render", "src/index.ts", "Episode", str(out / "episode.mp4"), "--concurrency=2"]
            if browser:
                cmd.append(f"--browser-executable={browser}")
            if a.crf:
                cmd.append(f"--crf={a.crf}")
            run(cmd, cwd=engine, log=out / "render.log")
            probe = run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_name,width,height",
                         "-of", "json", out / "episode.mp4"])
            report["steps"].append({"step": "remotion_render", "probe": json.loads(probe)})
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        report["error"] = str(exc)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 2
    report["familiar_run"] = False
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
