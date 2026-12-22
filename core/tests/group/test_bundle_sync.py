"""T-160 / T-161 / T-162：项目包（CAS 清单）、增量、幂等落地、通道选择、断点续传、离线队列、配额。

验收口径对齐 §4.2 T-160/T-161/T-162：
- 打包排除 `ITERATION.md`（派生视图）、`.familiar/bundles/`（上传中间物）、`visibility=private` 的会话（D-04）；
- 命中敏感 → `bundle_blocked_sensitive`，回执带 文件 + 规则 + 行号；
- 超配额 → `bundle_too_large` / `disk_full`（不静默丢任务）；
- 增量只传差集（缺的 sha + 账本 offset 之后的行）；重复应用按 it_id 去重 → 幂等；
- 断点续传从 60% 接着传；离线 3 条按序补传；同一个包重复发布幂等。

跑：cd core && .venv/bin/python -m pytest tests/group/test_bundle_sync.py -q
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from pam.group_core.errors import GroupError
from pam.group_core.schemas import validate_bundle
from pam.share_sync import (
    OfflineQueue,
    SensitiveGate,
    apply_bundle,
    build_bundle,
    diff_bundle,
    ensure_room,
    pick_channel,
    plan_chunks,
    resume_point,
    state_of,
)
from pam.share_sync.bundle import append_rows, blob_path

AKIA = "AKIAIOSFODNN7EXAMPLE"


def _row(it_id: str) -> str:
    return json.dumps({"op": "add", "it_id": it_id, "project_id": "prj_7f3c1a"}, ensure_ascii=False)


def make_project(root: Path, extra: dict[str, str] | None = None) -> Path:
    """最小项目树：一份交付物 + 账本 3 行 + 一段团队会话 + 一段私有会话 + 派生视图 + 中间物。"""
    files = {
        "AGENTS.md": "# 说明\n干净内容\n",
        "交付物/反馈意见_v2.md": "# 反馈\n共 12 条\n",
        "ITERATION.md": "# 视图（派生）\n",
        ".familiar/ITERATION.md": "# 视图（派生）\n",
        ".familiar/project.json": json.dumps({"schema": 1, "project_id": "prj_7f3c1a"}, ensure_ascii=False),
        ".familiar/iterations.jsonl": "\n".join(_row(f"it_000{i}") for i in (1, 2, 3)) + "\n",
        ".familiar/sessions/index.json": json.dumps(
            {"sessions": [{"id": "sess_01", "visibility": "team"}, {"id": "sess_02", "visibility": "private"}]}),
        ".familiar/sessions/sess_01.jsonl": '{"turn": 1}\n',
        ".familiar/sessions/sess_02.jsonl": '{"turn": 1}\n',
        ".familiar/bundles/bnd_x/objects/deadbeef": "中间物\n",
        ".git/HEAD": "ref: refs/heads/main\n",
    }
    files.update(extra or {})
    for rel, body in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, "utf-8")
    return root


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    return make_project(tmp_path / "proj")


# ---------------------------------------------------------------------------
# 打包：排除规则
# ---------------------------------------------------------------------------


def test_bundle_excludes_derived_view_and_upload_intermediates(project: Path) -> None:
    manifest = build_bundle(project, project_id="prj_7f3c1a", team_id="tm_2a91", gate=SensitiveGate())
    paths = [o["path"] for o in manifest["objects"]]
    assert "ITERATION.md" not in paths and ".familiar/ITERATION.md" not in paths
    assert not any(p.startswith(".familiar/bundles/") for p in paths)
    excluded = {e["path"]: e["why"] for e in manifest["excluded"]}
    assert excluded["ITERATION.md"] == "ignored"
    assert excluded[".familiar/bundles/bnd_x/objects/deadbeef"] == "sync_intermediate"
    # WP-02（REV-03）：单会话 Private 下线 —— 老索引里写着 private 的会话也进包（共享项目 100% 全共享）
    assert ".familiar/sessions/sess_02.jsonl" not in excluded


def test_bundle_includes_legacy_private_session_and_declares_none(project: Path) -> None:
    """老索引写着 visibility=private：现在按全共享进包，清单里 `private_sessions` 恒为空。"""
    manifest = build_bundle(project, project_id="prj_7f3c1a", team_id="tm_2a91", gate=SensitiveGate())
    paths = [o["path"] for o in manifest["objects"]]
    assert ".familiar/sessions/sess_01.jsonl" in paths
    assert ".familiar/sessions/sess_02.jsonl" in paths
    assert manifest["private_sessions"] == []


def test_bundle_manifest_passes_the_frozen_schema(project: Path) -> None:
    manifest = build_bundle(project, project_id="prj_7f3c1a", team_id="tm_2a91", gate=SensitiveGate())
    out = validate_bundle(manifest)
    assert out["schema"] == 1 and out["signature"] == ""
    assert out["ledger_upto"] == "it_0003" and len(out["objects"]) >= 3


def test_bundle_bundle_id_is_stable_for_the_same_objects(project: Path) -> None:
    a = build_bundle(project, project_id="prj_7f3c1a", team_id="tm_2a91", gate=SensitiveGate())
    b = build_bundle(project, project_id="prj_7f3c1a", team_id="tm_2a91", gate=SensitiveGate())
    assert a["bundle_id"] == b["bundle_id"]


# ---------------------------------------------------------------------------
# 打包：敏感闸与配额
# ---------------------------------------------------------------------------


def test_bundle_blocked_sensitive_receipt_names_file_rule_and_line(tmp_path: Path) -> None:
    root = make_project(tmp_path / "proj", {
        "deploy/prod.env": "API=1\n",
        "src/config.js": "export const a = 1;\nconst k = '" + AKIA + "';\n",
    })
    with pytest.raises(GroupError) as caught:
        build_bundle(root, project_id="prj_7f3c1a", team_id="tm_2a91", gate=SensitiveGate())
    assert caught.value.code == "bundle_blocked_sensitive"
    receipt = json.loads(caught.value.detail)
    files = {(f["path"], f["rule"], f["line"]) for f in receipt["files"]}
    assert ("deploy/prod.env", "env_file", 0) in files
    assert ("src/config.js", "aws_access_key", 2) in files


def test_bundle_too_large_reports_the_limit(project: Path) -> None:
    with pytest.raises(GroupError) as caught:
        build_bundle(project, project_id="prj_7f3c1a", team_id="tm_2a91", gate=SensitiveGate(),
                     quota={"bundle_max_bytes": 16})
    assert caught.value.code == "bundle_too_large"
    detail = json.loads(caught.value.detail)
    assert detail["limit"] == 16 and detail["bytes"] > 16


def test_bundle_disk_full_uses_the_low_water_line(project: Path) -> None:
    with pytest.raises(GroupError) as caught:
        build_bundle(project, project_id="prj_7f3c1a", team_id="tm_2a91", gate=SensitiveGate(),
                     quota={"disk_free_bytes": 32, "disk_reserve_bytes": 32})
    assert caught.value.code == "disk_full"
    assert json.loads(caught.value.detail)["free"] == 32


# ---------------------------------------------------------------------------
# 打包：账本偏移与分块
# ---------------------------------------------------------------------------


def test_bundle_ledger_object_is_append_with_offset(project: Path) -> None:
    ledger = project / ".familiar" / "iterations.jsonl"
    first_row = len(_row("it_0001").encode("utf-8")) + 1
    manifest = build_bundle(project, project_id="prj_7f3c1a", team_id="tm_2a91", gate=SensitiveGate(),
                            since_offset=first_row)
    entry = next(o for o in manifest["objects"] if o["path"] == ".familiar/iterations.jsonl")
    assert (entry["mode"], entry["offset"]) == ("append", first_row)
    tail = ledger.read_bytes()[first_row:]
    assert manifest["ledger_rows_sha"] == hashlib.sha256(tail).hexdigest()
    assert manifest["mode"] == "incremental" and manifest["ledger_upto"] == "it_0003"


def test_bundle_splits_large_files_into_chunks(project: Path) -> None:
    (project / "底稿").mkdir()
    (project / "底稿" / "明细.csv").write_text("a\n" * 100, "utf-8")  # 200 字节
    manifest = build_bundle(project, project_id="prj_7f3c1a", team_id="tm_2a91", gate=SensitiveGate(),
                            chunk_bytes=64)
    entry = next(o for o in manifest["objects"] if o["path"] == "底稿/明细.csv")
    assert entry["chunked"] is True and entry["chunks"] == 4 and entry["bytes"] == 200


# ---------------------------------------------------------------------------
# 增量
# ---------------------------------------------------------------------------


def test_diff_only_returns_missing_objects(project: Path) -> None:
    manifest = build_bundle(project, project_id="prj_7f3c1a", team_id="tm_2a91", gate=SensitiveGate())
    have = next(o for o in manifest["objects"] if o["path"] == "交付物/反馈意见_v2.md")
    local = {"objects": [{"path": "交付物/反馈意见_v2.md", "sha256": have["sha256"], "bytes": have["bytes"]},
                         {"path": ".familiar/iterations.jsonl", "sha256": "0" * 64, "bytes": 0}]}
    todo = diff_bundle(manifest, local)
    assert "交付物/反馈意见_v2.md" not in [o["path"] for o in todo]
    # 账本本地是 0 字节 → 全量给
    ledger = next(o for o in todo if o["path"] == ".familiar/iterations.jsonl")
    assert ledger["offset"] == 0
    assert ledger["bytes"] == (project / ".familiar" / "iterations.jsonl").stat().st_size
    assert [o["path"] for o in todo] == [".familiar/iterations.jsonl", ".familiar/project.json",
                                         ".familiar/sessions/index.json", ".familiar/sessions/sess_01.jsonl",
                                         ".familiar/sessions/sess_02.jsonl", "AGENTS.md"]


def test_diff_ledger_only_sends_rows_after_the_offset(project: Path) -> None:
    ledger = project / ".familiar" / "iterations.jsonl"
    offset = len(_row("it_0001").encode("utf-8")) + 1
    manifest = build_bundle(project, project_id="prj_7f3c1a", team_id="tm_2a91", gate=SensitiveGate(),
                            since_offset=offset)
    local = {"objects": [{"path": ".familiar/iterations.jsonl", "sha256": "x" * 64, "bytes": offset}]}
    todo = diff_bundle(manifest, local)
    entry = next(o for o in todo if o["path"] == ".familiar/iterations.jsonl")
    assert entry["offset"] == offset
    assert entry["bytes"] == ledger.stat().st_size - offset
    assert entry["incremental"] is True


def test_diff_is_empty_when_receiver_is_up_to_date(project: Path) -> None:
    manifest = build_bundle(project, project_id="prj_7f3c1a", team_id="tm_2a91", gate=SensitiveGate())
    local = {"objects": [{"path": o["path"], "sha256": o["sha256"], "bytes": o["bytes"]}
                         for o in manifest["objects"]]}
    assert diff_bundle(manifest, local) == []


# ---------------------------------------------------------------------------
# 落地：幂等
# ---------------------------------------------------------------------------


def test_apply_bundle_writes_files_and_ledger_rows(project: Path, tmp_path: Path) -> None:
    bundle_dir = project / ".familiar" / "bundles" / "bnd_x"
    manifest = build_bundle(project, project_id="prj_7f3c1a", team_id="tm_2a91", gate=SensitiveGate(),
                            out_dir=bundle_dir)
    target = tmp_path / "other"
    out = apply_bundle(target, bundle_dir, manifest)
    assert out["applied"] >= 2 and out["rows"] == 3 and out["idempotent"] is False
    assert (target / "交付物" / "反馈意见_v2.md").read_text("utf-8") == (project / "交付物" / "反馈意见_v2.md").read_text("utf-8")
    assert len((target / ".familiar" / "iterations.jsonl").read_text("utf-8").splitlines()) == 3


def test_apply_bundle_twice_is_idempotent(project: Path, tmp_path: Path) -> None:
    bundle_dir = project / ".familiar" / "bundles" / "bnd_x"
    manifest = build_bundle(project, project_id="prj_7f3c1a", team_id="tm_2a91", gate=SensitiveGate(),
                            out_dir=bundle_dir)
    target = tmp_path / "other"
    apply_bundle(target, bundle_dir, manifest)
    second = apply_bundle(target, bundle_dir, manifest)
    assert second["applied"] == 0 and second["rows"] == 0 and second["idempotent"] is True
    assert len((target / ".familiar" / "iterations.jsonl").read_text("utf-8").splitlines()) == 3


def test_append_rows_dedupes_by_it_id(project: Path, tmp_path: Path) -> None:
    target = tmp_path / "iterations.jsonl"
    target.write_text(_row("it_0001") + "\n", "utf-8")
    data = (_row("it_0001") + "\n" + _row("it_0002") + "\n").encode("utf-8")
    added, ids = append_rows(target, data, 0)
    assert (added, ids) == (1, ["it_0002"])
    assert len(target.read_text("utf-8").splitlines()) == 2


def test_apply_bundle_rejects_a_tampered_object(project: Path, tmp_path: Path) -> None:
    bundle_dir = project / ".familiar" / "bundles" / "bnd_x"
    manifest = build_bundle(project, project_id="prj_7f3c1a", team_id="tm_2a91", gate=SensitiveGate(),
                            out_dir=bundle_dir)
    entry = next(o for o in manifest["objects"] if o["path"] == "交付物/反馈意见_v2.md")
    blob = blob_path(bundle_dir, entry)
    blob.write_bytes(b"tampered")
    with pytest.raises(GroupError) as caught:
        apply_bundle(tmp_path / "other", bundle_dir, manifest)
    assert caught.value.code == "sync_partial"
    assert json.loads(caught.value.detail)["path"] == "交付物/反馈意见_v2.md"


# ---------------------------------------------------------------------------
# 通道选择
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("caps, expected", [
    ({"localfs": True, "lan": True, "wan": True, "relay": True}, "localfs"),
    ({"localfs": False, "lan": True, "wan": True, "relay": True}, "lan"),
    ({"localfs": False, "lan": False, "wan": True, "relay": True}, "wan"),
    ({"localfs": False, "lan": False, "wan": False, "relay": True}, "relay"),
    (["wan", "relay"], "wan"),
])
def test_pick_channel_follows_the_probe_result(caps, expected: str) -> None:
    assert pick_channel(caps) == expected


def test_pick_channel_accepts_a_probe_object() -> None:
    class Probe:
        localfs = False
        lan = False
        wan = False
        relay = True

    assert pick_channel(Probe()) == "relay"


def test_pick_channel_honours_an_explicit_name() -> None:
    assert pick_channel("lan") == "lan"
    with pytest.raises(ValueError):
        pick_channel("carrier-pigeon")


@pytest.mark.parametrize("mode", ["auto", "", {"localfs": False, "lan": False, "wan": False, "relay": False}])
def test_pick_channel_without_a_usable_probe_asks_to_queue(mode) -> None:
    with pytest.raises(GroupError) as caught:
        pick_channel(mode)
    assert caught.value.code == "sync_partial"


# ---------------------------------------------------------------------------
# 分块计划与断点
# ---------------------------------------------------------------------------


def test_plan_chunks_sends_big_files_over_the_bulk_channel() -> None:
    manifest = {"objects": [{"path": "small.md", "sha256": "a" * 64, "bytes": 1 << 20},
                            {"path": "big.zip", "sha256": "b" * 64, "bytes": 9 << 20}]}
    plan = plan_chunks(manifest)
    assert [p["channel"] for p in plan] == ["stream", "bulk"]
    assert plan[1]["bulk"] is True


def test_plan_chunks_carries_the_relay_soft_limit() -> None:
    manifest = {"objects": [{"path": "a.md", "sha256": "a" * 64, "bytes": 10}]}
    plan = plan_chunks(manifest, channel="relay")
    assert plan[0]["channel"] == "relay" and plan[0]["throttle_bps"] == 250_000


def test_resume_point_continues_from_60_percent() -> None:
    job = {"job_id": "job_1", "bytes": 100, "chunk_bytes": 10}
    point = resume_point(job, 6)
    assert point["percent"] == 60.0
    assert point["resume_from"] == 6 and point["offset"] == 60
    assert len(point["pending"]) == 4 and point["state"] == "partial"
    assert point["done"] is False


@pytest.mark.parametrize("received, state", [(0, "pending"), (10, "synced")])
def test_resume_point_reports_the_edge_states(received: int, state: str) -> None:
    job = {"bytes": 100, "chunk_bytes": 10}
    point = resume_point(job, received)
    assert point["state"] == state
    assert state_of(job, received) == state
    assert point["done"] is (state == "synced")


# ---------------------------------------------------------------------------
# 离线队列
# ---------------------------------------------------------------------------


def test_offline_queue_drains_three_publishes_in_local_order() -> None:
    queue = OfflineQueue()
    for i in (1, 2, 3):
        assert queue.enqueue_publish("prj_7f3c1a", bundle_id=f"bnd_{i}")["queued"] is True
    assert len(queue) == 3
    sent: list[str] = []
    out = queue.drain(lambda item: sent.append(item["bundle_id"]) or True)
    assert sent == ["bnd_1", "bnd_2", "bnd_3"]
    assert out["sent_count"] == 3 and out["left"] == 0 and out["state"] == "synced"


def test_offline_queue_republish_is_idempotent() -> None:
    queue = OfflineQueue()
    assert queue.enqueue_publish("prj_7f3c1a", bundle_id="bnd_x")["queued"] is True
    again = queue.enqueue_publish("prj_7f3c1a", bundle_id="bnd_x")
    assert again["queued"] is False and again["duplicate"] is True
    assert len(queue) == 1
    assert queue.drain(lambda item: True)["sent"] == ["bnd_x"]


def test_offline_queue_stops_at_the_first_failure_and_keeps_order() -> None:
    queue = OfflineQueue()
    for i in (1, 2, 3):
        queue.enqueue_publish("prj_7f3c1a", bundle_id=f"bnd_{i}")
    sent: list[str] = []

    def send(item: dict) -> bool:
        if item["bundle_id"] == "bnd_2":
            return False
        sent.append(item["bundle_id"])
        return True

    out = queue.drain(send)
    assert sent == ["bnd_1"]
    assert out["left"] == 2 and out["next_key"] == "bnd_2"
    # 恢复后再补传：顺序不乱，重复发布的那条不会再排一次
    assert queue.drain(lambda item: True)["sent"] == ["bnd_2", "bnd_3"]


# ---------------------------------------------------------------------------
# 磁盘低水位
# ---------------------------------------------------------------------------


def test_ensure_room_reports_disk_full_with_the_low_water_reason(tmp_path: Path) -> None:
    assert ensure_room(tmp_path, 1) > 0
    with pytest.raises(GroupError) as caught:
        ensure_room(tmp_path, 1 << 62)
    assert caught.value.code == "disk_full"
    assert caught.value.detail
