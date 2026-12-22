"""Inspect a product project's documented HyperFrames entry without rendering.
Run: python3 -I inspect_project.py PROJECT/production/composition
Needs: Python 3 and a real authorized HyperFrames project, read only.
"""
import argparse
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path


class Media(HTMLParser):
    def __init__(self):
        super().__init__()
        self.clips = []
        self.assets = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "data-start" in attrs or "data-duration" in attrs:
            self.clips.append({"tag": tag, **{k: v for k, v in attrs.items() if k.startswith("data-")}})
        if tag in ("video", "audio", "img", "source") and attrs.get("src"):
            self.assets.append(attrs["src"])


def inspect(project):
    project = Path(project).resolve()
    manifest = json.loads((project / "package.json").read_text(encoding="utf-8"))
    config = json.loads((project / "hyperframes.json").read_text(encoding="utf-8"))
    source = (project / "index.html").read_text(encoding="utf-8")
    parser = Media()
    parser.feed(source)
    scripts = manifest.get("scripts", {})
    if not all(isinstance(scripts.get(k), str) and "hyperframes" in scripts[k] for k in ("check", "render")):
        raise ValueError("Project must declare actual HyperFrames check and render scripts")
    assets = []
    for src in parser.assets:
        remote = "://" in src or src.startswith("data:")
        assets.append({"source": src, "kind": "remote" if remote else "local", "exists": None if remote else (project / src).is_file(), "license": "unknown", "public": False})
    return {"project_source": project.as_uri(), "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
            "authoring_skill": config.get("authoringSkill"), "declared_scripts": scripts,
            "timed_elements": parser.clips, "assets": assets,
            "status": "project_inspected", "rendered": False, "familiar_run_id": None}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("project")
    args = cli.parse_args()
    try:
        result = inspect(args.project)
    except (OSError, ValueError, TypeError) as exc:
        print(json.dumps({"status": "input_rejected", "error": str(exc), "rendered": False}, ensure_ascii=False))
        raise SystemExit(2)
    print(json.dumps(result, ensure_ascii=False, indent=2))
