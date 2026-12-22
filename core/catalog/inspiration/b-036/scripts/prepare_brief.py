"""Check required evidence fields in a user-supplied promo brief.
Run: python3 prepare_brief.py BRIEF.json
Needs: Python 3. No media or renderer is invoked.
"""
import json
import sys
from pathlib import Path

REQUIRED = ("audience", "promise", "duration_seconds", "aspect_ratio", "claims")


def inspect(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Brief must be a JSON object")
    missing = [key for key in REQUIRED if not data.get(key)]
    duration = data.get("duration_seconds")
    if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not 0 < duration < float("inf"):
        missing.append("duration_seconds must be a finite positive number")
    if data.get("aspect_ratio") not in ("16:9", "9:16", "1:1", "4:3"):
        missing.append("aspect_ratio must be 16:9, 9:16, 1:1, or 4:3")
    claims = data.get("claims", [])
    if not isinstance(claims, list):
        missing.append("claims must be an array")
        claims = []
    unproven = [index for index, claim in enumerate(claims) if not isinstance(claim, dict) or not claim.get("evidence")]
    if unproven:
        missing.append("claims without evidence at indexes " + ",".join(map(str, unproven)))
    return {"brief": str(Path(path)), "ready_for_storyboard": not missing, "blockers": missing,
            "production_status": "not_run"}


if __name__ == "__main__":
    try:
        result = inspect(sys.argv[1])
    except (IndexError, OSError, ValueError) as exc:
        result = {"ready_for_storyboard": False, "blockers": [str(exc)], "production_status": "not_run"}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result["ready_for_storyboard"] else 2)
