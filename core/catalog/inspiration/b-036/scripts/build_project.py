#!/usr/bin/env python3
"""Turn a checked promo brief into an editable HyperFrames project (index.html, assets, fonts).
Run: python3 -I build_project.py fixtures/brief.json --font fixtures/fonts/X.ttf --out OUT_DIR
Then: cd OUT_DIR && npx --yes hyperframes@0.9.10 check && npx --yes hyperframes@0.9.10 render
Needs: Python 3. Every on-screen line must be a brief claim with evidence (prepare_brief.py rules).
"""
import argparse
import html
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import prepare_brief  # noqa: E402

HYPERFRAMES = "hyperframes@0.9.10"
SIZES = {"16:9": (1920, 1080), "9:16": (1080, 1920), "1:1": (1080, 1080), "4:3": (1440, 1080)}


def build(brief_path, font, out):
    brief_path = Path(brief_path).resolve()
    check = prepare_brief.inspect(brief_path)
    if not check["ready_for_storyboard"]:
        raise ValueError("brief not ready: " + "; ".join(check["blockers"]))
    data = json.loads(brief_path.read_text(encoding="utf-8"))
    base = brief_path.parent.parent if brief_path.parent.name == "fixtures" else brief_path.parent
    claims = {c["id"]: c for c in data["claims"]}
    banned = [w for w in data.get("forbidden_words", []) if any(w in c["text"] for c in data["claims"])]
    if banned:
        raise ValueError("claims use forbidden words: " + ",".join(banned))
    shots = data.get("shots")
    if not isinstance(shots, list) or not shots:
        raise ValueError("brief needs a shots list")
    width, height = SIZES[data["aspect_ratio"]]
    total = data["duration_seconds"]
    cursor = 0
    for shot in shots:
        if abs(shot["start"] - cursor) > 1e-6 or shot["duration"] <= 0:
            raise ValueError(f"shot {shot['id']} must start where the previous one ends")
        cursor = shot["start"] + shot["duration"]
        missing = [c for c in shot["claims"] if c not in claims]
        if missing:
            raise ValueError(f"shot {shot['id']} cites unknown claims {missing}")
    if abs(cursor - total) > 1e-6:
        raise ValueError("shots must cover duration_seconds exactly")

    out = Path(out).resolve()
    (out / "assets").mkdir(parents=True, exist_ok=True)
    font = Path(font).resolve()
    shutil.copy(font, out / "assets" / font.name)
    shot_list, body, tweens = [], [], []
    for k, shot in enumerate(shots):
        sid = f"shot-{shot['id']}"
        media = None
        if shot.get("media"):
            source = (base / shot["media"]).resolve()
            if not source.is_file():
                raise ValueError(f"missing media {shot['media']}")
            media = f"assets/{source.name}"
            shutil.copy(source, out / media)
        lines = [claims[c]["text"] for c in shot["claims"]]
        visual = (f'<img class="photo" src="{media}" alt="" />' if media else "")
        text = "".join(f'<p class="line l{j}" id="{sid}-l{j}">{html.escape(t)}</p>' for j, t in enumerate(lines))
        body.append(f'      <section id="{sid}" class="clip shot" data-start="{shot["start"]}" data-duration="{shot["duration"]}"'
                    f' data-track-index="0">{visual}<div class="copy">'
                    + (f'<p class="brand">{html.escape(data["brand"])}</p>' if k == len(shots) - 1 else "")
                    + f'{text}</div><p class="badge">AI 生成示意图</p></section>')
        for j in range(len(lines)):
            tweens.append(f'tl.fromTo("#{sid}-l{j}", {{opacity: 0, y: 24}}, {{opacity: 1, y: 0, duration: 0.5, ease: "power3.out"}}, {shot["start"] + 0.3 + 0.35 * j});')
        if media:
            tweens.append(f'tl.fromTo("#{sid} .photo", {{scale: 1.0}}, {{scale: 1.06, duration: {shot["duration"]}, ease: "none"}}, {shot["start"]});')
        shot_list.append({"shot": shot["id"], "start": shot["start"], "duration": shot["duration"], "media": shot.get("media"),
                          "on_screen": lines, "evidence": [claims[c]["evidence"] for c in shot["claims"]]})
    page = f"""<!doctype html>
<html lang="zh-CN">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width={width}, height={height}" />
    <script src="https://cdn.jsdelivr.net/npm/gsap@3.15.0/dist/gsap.min.js"></script>
    <style>
      @font-face {{ font-family: "PromoSans"; src: url("assets/{font.name}"); font-weight: 700; }}
      :root {{ --ground: #2f2a24; --ink: #fbf6ee; --accent: #e8c79a; }}
      * {{ margin: 0; padding: 0; box-sizing: border-box; }}
      html, body {{ width: {width}px; height: {height}px; overflow: hidden; background: var(--ground); }}
      #root {{ position: relative; width: 100%; height: 100%; font-family: "PromoSans", sans-serif; font-weight: 700; color: var(--ink); }}
      .shot {{ position: absolute; inset: 0; overflow: hidden; background: var(--ground); }}
      .photo {{ position: absolute; right: 120px; top: 90px; height: {height - 180}px; width: auto; border-radius: 24px; transform-origin: 50% 50%; }}
      .copy {{ position: absolute; left: 140px; top: 50%; transform: translateY(-50%); width: {width - 140 - 120 - (height - 180) * 3 // 4 - 60}px; }}
      .line {{ font-size: 64px; line-height: 1.3; margin-bottom: 28px; opacity: 0; }}
      .line.l1 {{ font-size: 40px; color: var(--accent); white-space: nowrap; }}
      .brand {{ font-size: 120px; margin-bottom: 24px; }}
      .badge {{ position: absolute; right: 40px; bottom: 28px; font-size: 24px; color: rgba(251, 246, 238, 0.8); }}
    </style>
  </head>
  <body>
    <div id="root" data-composition-id="main" data-start="0" data-duration="{total}" data-width="{width}" data-height="{height}">
{chr(10).join(body)}
    </div>
    <script>
      const tl = gsap.timeline({{ paused: true }});
      {chr(10) + '      '.join(tweens)}
      window.__timelines["main"] = tl;
      tl.seek(0);
    </script>
  </body>
</html>
"""
    (out / "index.html").write_text(page, encoding="utf-8")
    (out / "hyperframes.json").write_text(json.dumps({"$schema": "https://hyperframes.heygen.com/schema/hyperframes.json",
        "paths": {"blocks": "compositions", "components": "compositions/components", "assets": "assets"},
        "media": {"autoProxy": True}, "authoringSkill": "general-video"}, indent=2) + "\n", encoding="utf-8")
    (out / "package.json").write_text(json.dumps({"name": "promo", "private": True, "type": "module", "scripts": {
        "check": f"npx --yes {HYPERFRAMES} check", "snapshot": f"npx --yes {HYPERFRAMES} snapshot",
        "render": f"npx --yes {HYPERFRAMES} render"}}, indent=2) + "\n", encoding="utf-8")
    (out / "shot-list.json").write_text(json.dumps({"brief": brief_path.name, "size": [width, height], "duration": total,
        "shots": shot_list}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"status": "project_built", "project": str(out), "shots": len(shot_list), "size": [width, height],
            "duration": total, "rendered": False, "familiar_run_id": None}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("brief")
    cli.add_argument("--font", required=True)
    cli.add_argument("--out", required=True)
    args = cli.parse_args()
    try:
        result = build(args.brief, args.font, args.out)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"status": "input_rejected", "error": str(exc), "rendered": False}, ensure_ascii=False))
        raise SystemExit(2)
    print(json.dumps(result, ensure_ascii=False, indent=2))
