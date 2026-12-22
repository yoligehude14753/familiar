# Validate one user-owned item into a reviewable draft. Never calls Goofish or publishes.
# Run: python3 -I scripts/prepare_listing.py --manifest ITEM.json --images IMAGE_DIR --out OUTPUT.json
# Needs Python 3.11+. The pinned upstream CLI/MCP is not installed by this adapter.
import argparse
import hashlib
import json
from pathlib import Path

REQUIRED = {"title", "description", "price", "category", "location", "scope"}
FORBIDDEN_KEYS = {"password", "token", "cookie", "secret", "credential"}

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("--images", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    manifest_path = a.manifest.resolve(strict=True)
    output_path = a.out.resolve()
    if output_path == manifest_path or (a.out.exists() and a.out.samefile(manifest_path)):
        raise ValueError("output must not overwrite the listing manifest")
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    missing = REQUIRED - data.keys()
    if missing: raise ValueError("missing required user fields: " + ", ".join(sorted(missing)))
    if any(str(k).lower() in FORBIDDEN_KEYS for k in data): raise ValueError("credentials cannot be listing data")
    if not isinstance(data["title"], str) or not data["title"].strip() or len(data["title"]) > 60: raise ValueError("title must be 1-60 characters")
    if not isinstance(data["description"], str) or not data["description"].strip(): raise ValueError("description must be user supplied")
    if isinstance(data["price"], bool) or not isinstance(data["price"], (int, float)) or data["price"] <= 0: raise ValueError("price must be a positive user-confirmed number")
    if not isinstance(data["category"], dict) or not data["category"].get("cat_id"): raise ValueError("category must include selected cat_id")
    if not isinstance(data["location"], dict) or not data["location"].get("divisionId"): raise ValueError("location must include user-selected divisionId")
    if not isinstance(data["scope"], str) or not data["scope"].strip(): raise ValueError("publish or delist scope must be explicit")
    images_root = a.images.resolve()
    names = data.get("images", [])
    if not isinstance(names, list) or not 1 <= len(names) <= 9: raise ValueError("supply 1-9 user-owned image paths")
    images = []
    source_image_paths = []
    for name in names:
        path = (images_root / name).resolve()
        if not path.is_relative_to(images_root) or not path.is_file(): raise ValueError("image missing or outside approved image directory")
        source_image_paths.append(path)
        images.append({"name": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    if output_path in source_image_paths or (a.out.exists() and any(a.out.samefile(path) for path in source_image_paths)):
        raise ValueError("output must not overwrite a product image")
    draft = {"mode": "local_preflight_only", "run_id": None, "status": "awaiting_user_confirmation_and_account_connection",
             "title": data["title"], "description": data["description"], "price": data["price"],
             "category": data["category"], "location": data["location"], "scope": data["scope"], "images": images,
             "external_write_performed": False,
             "next_steps": ["show exact draft to the user", "obtain explicit item-specific confirmation", "use connected approved Goofish CLI/MCP once", "read item_get by returned item_id"],
             "retry_rule": "submission_unknown requires manual item-list readback; never auto-retry"}
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(draft, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": draft["status"], "image_count": len(images), "external_write_performed": False,
                      "output": str(a.out), "run_id": None}, ensure_ascii=False))

if __name__ == "__main__": main()
