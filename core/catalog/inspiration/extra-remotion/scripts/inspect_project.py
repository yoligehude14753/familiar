"""Inspect a supplied Remotion project without changing it or rendering.
Run: python3 -I inspect_project.py PROJECT_DIRECTORY
Needs: Python 3 and a project package.json.
"""
import hashlib
import json
import sys
from pathlib import Path


def inspect(root):
    root = Path(root).resolve()
    package_file = root / "package.json"
    package = json.loads(package_file.read_text(encoding="utf-8"))
    deps = {**package.get("dependencies", {}), **package.get("devDependencies", {})}
    remotion = {name: version for name, version in deps.items() if name.startswith("remotion") or name.startswith("@remotion/")}
    scripts = package.get("scripts", {})
    candidates = [key for key, value in scripts.items() if "render" in key.lower() and isinstance(value, str)]
    lockfiles = [name for name in ("package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lockb", "bun.lock") if (root / name).is_file()]
    return {"project": root.name, "package_name": package.get("name"),
            "package_sha256": hashlib.sha256(package_file.read_bytes()).hexdigest(),
            "remotion_dependencies": remotion, "render_script_names": candidates,
            "lockfiles": lockfiles, "status": "remotion_project_detected" if remotion else "remotion_not_detected",
            "rendered": False, "familiar_run_id": None}


if __name__ == "__main__":
    try:
        result = inspect(sys.argv[1])
    except (IndexError, OSError, ValueError) as exc:
        print(json.dumps({"status": "input_rejected", "error": str(exc), "rendered": False}, ensure_ascii=False))
        raise SystemExit(2)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result["status"] == "remotion_project_detected" else 2)
