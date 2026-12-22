# 灵感包按当前 publish_state 断言证据：包会只升不降（blocked → package_ready → published，showcase → published），
# 测试不写死某个状态，而是检查「这个状态该有的证据都在且对得上」
import json
from pathlib import Path

# 真实运行回执的两种位置：demo runner 写 evidence/demo-run/receipt.json；生活类包写 runs/run.json
RECEIPTS = ("evidence/demo-run/receipt.json", "runs/run.json")


def run_receipt(package: Path) -> dict | None:
    for rel in RECEIPTS:
        if (package / rel).is_file():
            return json.loads((package / rel).read_text(encoding="utf-8"))
    return None


def assert_state_consistent(package: Path) -> dict:
    """按 proto/CONTRACT.md：demo_verified/published 必须有核验过的真实运行；package_ready 可如实 run_id:null，
    一旦写了 verified 就同样要对得上回执；showcase 只能是示意录屏；blocked/draft 不得声称已核验。"""
    doc = json.loads((package / "catalog.json").read_text(encoding="utf-8"))
    state = doc["entry"]["publish_state"]
    ev, media = doc.get("evidence") or {}, doc.get("media")
    if state in ("demo_verified", "published") or (state == "package_ready" and ev.get("verified")):
        assert ev["verified"] is True and str(ev["run_id"]).startswith("insrun_")
        receipt = run_receipt(package)
        assert receipt is not None, f"{package.name}: {state} 但没有真实运行回执"
        assert receipt["run_id"] == ev["run_id"] and receipt["status"] == "succeeded"
        if "acceptance_exit" in receipt:
            assert receipt["acceptance_exit"] == 0
        if media:
            assert media["run_id"] == ev["run_id"] and media["recording_kind"] == "actual_run"
            assert (package / media["gif"]).is_file()
    if state == "published":
        assert media and media["public"] is True and ev["license_verified"] is True
    elif state == "showcase":
        assert media and media["recording_kind"] == "illustrative"
    else:
        assert state in ("blocked", "draft", "package_ready", "demo_verified", "retired")
        if state in ("blocked", "draft"):
            assert not ev.get("verified")
    return doc


def states(root: Path, ids) -> dict:
    """{catalog_id: 当前 publish_state}，测试按它分组，不在测试里写死哪项是哪个状态。"""
    return {i: json.loads((root / i / "catalog.json").read_text(encoding="utf-8"))["entry"]["publish_state"] for i in ids}
