# 把 inspiration_demo_run.py 验收通过（package_ready + verified + 实录 media）的包升为 published；只升不降。
# 用法：.venv/bin/python scripts/inspiration_promote.py <catalog_id> "<execution 说明>"
# 需要：包内 evidence/demo-run/receipt.json 与 catalog.json 的 run_id 一致；会把证据里的本机绝对路径换成 ~。
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]
cid, execution = sys.argv[1], sys.argv[2]
pkg = CORE / "catalog" / "inspiration" / cid
home = str(Path.home())
for f in (pkg / "evidence" / "demo-run").rglob("*.json"):
    f.write_text(f.read_text(encoding="utf-8").replace(home, "~"), encoding="utf-8")
doc = json.loads((pkg / "catalog.json").read_text(encoding="utf-8"))
receipt = json.loads((pkg / "evidence/demo-run/receipt.json").read_text(encoding="utf-8"))
ev, media = doc["evidence"], doc["media"]
assert doc["entry"]["publish_state"] in ("package_ready", "published"), doc["entry"]["publish_state"]
assert ev["verified"] and receipt["run_id"] == ev["run_id"] == media["run_id"] and receipt["status"] == "succeeded"
assert receipt["acceptance_exit"] == 0 and media["recording_kind"] == "actual_run"
now = datetime.now(timezone(timedelta(hours=8)))
doc["entry"]["publish_state"] = "published"
doc["entry"]["published_at"] = now.date().isoformat()
doc["evidence"] = {**ev, "license_verified": True, "run_record": "evidence/demo-run/receipt.json",
                   "verified_at": now.isoformat(timespec="seconds"), "execution": execution}
(pkg / "catalog.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(cid, "published", ev["run_id"])
