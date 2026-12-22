import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)

PACKAGE = Path(__file__).parents[1] / "catalog" / "inspiration" / "scope-mika"
SCRIPT = PACKAGE / "scripts" / "mika_task.py"
SPEC = importlib.util.spec_from_file_location("mika_task_scope", SCRIPT)
mika = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mika)


def test_skill_descriptor_passes_existing_core_validator():
    from pam.base import yamlish
    from pam.tools.skills.skills import Skills
    descriptor = yamlish.loads((PACKAGE / "skill.yaml").read_text(encoding="utf-8"))
    assert Skills.validate(descriptor, (PACKAGE / "SKILL.md").read_text(encoding="utf-8")) == []


def test_research_audit_selects_exact_id_and_keeps_missing_material_blocked(tmp_path):
    source = tmp_path / "research.json"
    source.write_text(json.dumps({"skills": [
        {"id": "scope-mika-extra", "name": "not this one"},
        {"id": "scope-mika", "name": "Mika手機助理", "specific_material_files": [], "material_reuse_records": []},
    ]}), encoding="utf-8")
    result = mika.audit(source)
    assert result["state"] == "blocked"
    assert result["selected_id"] == "scope-mika"
    assert result["specific_material_files_count"] == 0
    assert result["material_reuse_records_count"] == 0
    assert "No authorized real phone-task input/output/readback fixture supplied" in result["blockers"]


def test_audit_requires_single_exact_id(tmp_path):
    source = tmp_path / "research.json"
    source.write_text(json.dumps({"skills": [{"id": "scope-mika-old"}]}), encoding="utf-8")
    try:
        mika.audit(source)
    except ValueError as exc:
        assert "exactly one" in str(exc)
    else:
        raise AssertionError("near-match research ID must not be selected")


def test_snapshot_binds_id_and_only_accepts_known_states():
    result = mika.snapshot({"task_id": "same-task", "status": "done", "verified": True}, "same-task")
    assert result["remote_status"] == "done"
    assert result["terminal"] is True
    assert result["remote_verified"] is True
    assert result["acceptance_passed"] is False
    assert result["readback"] == "not_independently_checked"
    for payload in [
        {"task_id": "other-task", "status": "done"},
        {"task_id": "same-task", "status": "made_up"},
        {"task_id": "same-task", "status": "done", "verified": "true"},
    ]:
        if payload.get("verified") == "true":
            assert mika.snapshot(payload, "same-task")["remote_verified"] is None
            continue
        try:
            mika.snapshot(payload, "same-task")
        except ValueError:
            pass
        else:
            raise AssertionError("mismatched ID and unknown state must fail")


def test_failed_snapshot_keeps_upstream_reason_and_conversation():
    result = mika.snapshot({"task_id": "t", "status": "failed", "conversation": "mcp-c", "reason": "phone app control unavailable",
                            "failure_kind": "gaveup"}, "t")
    assert result["conversation_id"] == "mcp-c"
    assert result["remote_reason"] == "phone app control unavailable"
    assert result["failure_kind"] == "gaveup"
    assert result["acceptance_passed"] is False


def test_owner_authorized_phone_is_bound_to_its_serial(tmp_path):
    goal = b"authorized goal"
    auth = {
        "device_label": "UserRedmiK20Pro", "device": "87be1e43",
        "goal_sha256": hashlib.sha256(goal).hexdigest(), "owner_authorized_device": True,
        "task_authorized": True, "no_payment_order_or_contact": True,
        "reference": "owner authorization", "account_scope": "file transfer helper only",
        "app": "com.tencent.mm", "device_lock_reference": "shared ui lock",
    }
    path = tmp_path / "authorization.json"
    path.write_text(json.dumps(auth), encoding="utf-8")
    assert mika.authorization(path, goal, "87be1e43")
    for change in ({"device": "other"}, {"owner_authorized_device": False}, {"device_label": "Medium_Phone"}):
        path.write_text(json.dumps({**auth, **change}), encoding="utf-8")
        try:
            mika.authorization(path, goal, "87be1e43")
        except ValueError:
            pass
        else:
            raise AssertionError("personal phone needs its own serial and the owner's grant")


def test_device_run_evidence_chains_reports_and_stays_unpublished():
    base = PACKAGE / "evidence" / "device-run-2026-11-07"
    summary = json.loads((base / "summary.json").read_text(encoding="utf-8"))
    for run in summary["runs"]:
        goal = (base / run["goal_file"]).read_bytes()
        assert hashlib.sha256(goal).hexdigest() == run["goal_sha256"]
        auth_digest = hashlib.sha256((base / run["authorization_file"]).read_bytes()).hexdigest()
        previous = None
        for name in run["reports"]:
            report = json.loads((base / name).read_text(encoding="utf-8"))
            assert report["task_id"] == run["task_id"]
            assert report["goal_sha256"] == run["goal_sha256"] and report["authorization_sha256"] == auth_digest
            assert report["acceptance_passed"] is False and report["published"] is False
            if previous:
                assert report["previous_sha256"] == hashlib.sha256((base / previous).read_bytes()).hexdigest()
            previous = name
        assert report["remote_status"] == run["remote_status"] and report["terminal"] is True
    final = json.loads((base / "wechat-final-status.json").read_text(encoding="utf-8"))
    assert final["task_id"] == summary["runs"][0]["task_id"] and final["status"] == "failed"
    catalog = json.loads((PACKAGE / "catalog.json").read_text(encoding="utf-8"))
    assert catalog["unverified_fixture"]["run_evidence"] == "evidence/device-run-2026-11-07/summary.json"


def test_handoff_is_not_a_terminal_success():
    for status in ("waiting_for_answer", "waiting_on_phone"):
        result = mika.snapshot({"task_id": "task-1", "status": status}, "task-1")
        assert result["terminal"] is False
        assert result["outcome"] == "handoff"
        assert result["acceptance_passed"] is False


def test_authorization_binds_goal_device_and_forbidden_actions(tmp_path):
    goal = b"authorized goal"
    auth = {
        "device_label": "ChubV2Shots", "device": "serial-1",
        "goal_sha256": hashlib.sha256(goal).hexdigest(), "isolated_test_device": True,
        "task_authorized": True, "no_payment_order_or_contact": True,
        "reference": "explicit user authorization", "account_scope": "test-only",
        "app": "test app", "device_lock_reference": "locked device confirmation",
    }
    path = tmp_path / "authorization.json"
    path.write_text(json.dumps(auth), encoding="utf-8")
    assert mika.authorization(path, goal, "serial-1") == hashlib.sha256(path.read_bytes()).hexdigest()
    for change in ({"device": "other"}, {"device_label": ""}, {"task_authorized": False}, {"no_payment_order_or_contact": False}):
        altered = {**auth, **change}
        path.write_text(json.dumps(altered), encoding="utf-8")
        try:
            mika.authorization(path, goal, "serial-1")
        except ValueError:
            pass
        else:
            raise AssertionError("unauthorized device or action scope must fail")


def test_catalog_and_fixture_do_not_claim_published_run():
    catalog = json.loads((PACKAGE / "catalog.json").read_text(encoding="utf-8"))
    fixture = json.loads((PACKAGE / "examples/demo/manifest.json").read_text(encoding="utf-8"))
    media = json.loads((PACKAGE / "assets/manifest.json").read_text(encoding="utf-8"))
    # 不写死包当前状态，只查不变量：没有实跑就不能声称 run，媒体只能是示意
    assert catalog["entry"]["publish_state"] in ("blocked", "showcase", "retired")
    assert catalog["fixture"] is None
    assert catalog["evidence"]["run_id"] is None
    assert catalog["evidence"]["verified"] is False
    assert catalog["media"] is None or (catalog["media"]["recording_kind"] == "illustrative" and catalog["media"]["run_id"] is None)
    assert fixture["inputs"] == [] and fixture["outputs"] == []
    assert media["recording"] is None
    runs = PACKAGE / "examples/demo/runs"
    assert not runs.exists() or not list(runs.iterdir())  # git 不保存空目录，干净检出时可能不存在


def test_runner_writes_blocked_research_audit_without_phone_execution(tmp_path):
    source = tmp_path / "research.json"
    source.write_text(json.dumps({"skills": [{"id": "scope-mika", "specific_material_files": [], "material_reuse_records": []}]}), encoding="utf-8")
    out = tmp_path / "evidence.json"
    code = mika.main(["audit-materials", "--input", str(source), "--run-id", "audit-test", "--out", str(out)])
    assert code == 0
    evidence = json.loads(out.read_text(encoding="utf-8"))
    assert evidence["state"] == "blocked"
    assert evidence["familiar_verified"] is False
    assert evidence["published"] is False
    assert evidence["recording"] is None
    assert evidence["input_sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    assert "<redacted>" in evidence["command"]
    assert str(source) not in evidence["command"]
    assert str(out) not in evidence["command"]


def test_submission_unknown_is_not_replayed_and_request_id_is_saved(tmp_path, monkeypatch):
    goal = tmp_path / "goal.txt"
    goal.write_bytes(b"unit-test-only, no device operation")
    auth = tmp_path / "auth.json"
    auth.write_text(json.dumps({
        "device_label": "ChubV2Shots", "device": "unit-test-serial",
        "goal_sha256": hashlib.sha256(goal.read_bytes()).hexdigest(),
        "isolated_test_device": True, "task_authorized": True,
        "no_payment_order_or_contact": True, "reference": "unit test only",
        "account_scope": "unit test", "app": "unit test",
        "device_lock_reference": "not a real lock; test only",
    }), encoding="utf-8")
    out = tmp_path / "result.json"
    calls = []

    def test_cli(prefix, serial, action, timeout=25):
        calls.append(action)
        saved = json.loads(out.read_text(encoding="utf-8"))
        assert saved["task_id"] == saved["request_id"]
        if action == ["doctor"]:
            return {"connection": "ok", "api_version": 1}, 0
        assert action[:2] == ["task", "run"]
        assert saved["state"] == "submission_outcome_unknown"
        assert action[-1] == saved["request_id"]
        return {"error": {"code": "outcome_unknown"}}, 4

    monkeypatch.setattr(mika, "call_cli", test_cli)
    code = mika.main(["run", "--device", "unit-test-serial", "--goal-file", str(goal),
                      "--authorization", str(auth), "--run-id", "unit-test", "--out", str(out)])
    assert code == 0
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["state"] == "outcome_unknown"
    assert len(calls) == 2
    assert calls[0] == ["doctor"]
    assert saved["familiar_verified"] is False
    assert saved["published"] is False


def test_missing_authorization_never_invokes_cli(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("CLI must not run without bound authorization")
    monkeypatch.setattr(mika, "call_cli", forbidden)
    assert mika.main(["run", "--device", "Medium_Phone", "--run-id", "not-authorized",
                      "--out", str(tmp_path / "result.json")]) == 2
    assert not (tmp_path / "result.json").exists()


def test_untrusted_symlink_input_is_rejected(tmp_path):
    source = tmp_path / "real.json"
    source.write_text('{"skills": []}', encoding="utf-8")
    alias = tmp_path / "alias.json"
    alias.symlink_to(source)
    try:
        mika.audit(alias)
    except ValueError as exc:
        assert "Symbolic links" in str(exc)
    else:
        raise AssertionError("symlink input must be refused")


def test_retired_in_favour_of_builtin_phone_use():
    # 依赖另装的 Mika App / CLI 的灵感下线：不进公开目录、不可跑，改用 Familiar 内置的 phone.use
    from pam.feeds.inspiration_catalog import Catalog
    catalog = json.loads((PACKAGE / "catalog.json").read_text(encoding="utf-8"))
    assert catalog["entry"]["publish_state"] == "retired"
    assert catalog["retired"]["replacement"] == "phone.use" and catalog["media"] is None
    root = PACKAGE.parent
    assert Catalog.validate(PACKAGE) == []
    for get in (Catalog(root).get, Catalog(root).get_for_run):
        try:
            get("scope-mika")
        except KeyError:
            pass
        else:
            raise AssertionError("retired package must stay out of the catalog")
    assert "已下线" in (PACKAGE / "SKILL.md").read_text(encoding="utf-8")
