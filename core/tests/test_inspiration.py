# 灵感库服务测试：临时规范包、真实 Agent/FakeLLM 与 SQLite 持久化。
# 运行：PYTHONPATH=core/src:diary/src python -m pytest core/tests/test_inspiration.py。
# 使用 conftest.py 的 app/fake_llm，不依赖生产目录已有发布内容。
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from pam.base import yamlish
from pam.feeds.inspiration import Inspiration
from pam.feeds.inspiration_catalog import Catalog, STATE_BLOCKED, STATE_SHOWCASE
from conftest import gw_tasks, mk


@pytest.fixture
def inspiration(app, tmp_path):
    root = tmp_path / "catalog"
    package = root / "sample"
    package.mkdir(parents=True)
    (package / "skill.yaml").write_text(yamlish.dumps({"name": "inspiration_sample", "title": "示例技能",
        "description": "根据材料生成报告", "category": "Work and knowledge"}))
    (package / "SKILL.md").write_text("# 示例技能\n\n## Read the source\n读取附件并核对事实。\n\n"
        "## Write the result\n生成可打开的报告。\n\n## Available connectors\n无。\n\n"
        "## Alternatives for better results\n请用户核对报告。\n")
    for directory in ("fixtures", "media", "references", "scripts"):
        (package / directory).mkdir()
    (package / "fixtures/input.txt").write_text("真实示例材料")
    (package / "references/guide.txt").write_text("核对来源")
    (package / "scripts/do_not_run.py").write_text("raise RuntimeError('must never execute during installation')")
    for name in ("demo.gif", "poster.png", "demo.mp4"):
        (package / "media" / name).write_bytes(b"test fixture media")
    document = {"schema_version": 1, "entry": {"id": "sample", "version": "1.0", "name": "示例报告",
        "summary": "从材料生成报告", "market_category": "生产力", "tags": ["报告"], "icon": "file",
        "skill_ref": "inspiration_sample", "source": [{"url": "test-fixture", "license": "CC0"}], "publish_state": "published"},
        "prerequisites": [{"id": "source", "type": "material", "required": True, "description": "源材料", "accepts": [".txt"], "setup": "上传文本"}],
        "fixture": {"id": "example", "version": "1", "prompt": "根据材料生成报告文件", "files": [{"path": "fixtures/input.txt",
            "prerequisite_id": "source", "source": "test", "license": "CC0", "public": True}], "expected": ["报告文件"],
            "acceptance": "打开报告并逐项核对来源", "restrictions": ["不向外发送"], "estimated_seconds": 10, "cost_note": "测试不计费"},
        "media": {"gif": "media/demo.gif", "poster": "media/poster.png", "source_video": "media/demo.mp4", "run_id": "evidence_run",
                  "recorded_at": "2026-11-04T00:00:00Z", "recording_kind": "actual_run", "public": True},
        "evidence": {"run_id": "evidence_run", "verified": True, "license_verified": True, "acceptance_result": "fixture evidence"}}
    (package / "catalog.json").write_text(json.dumps(document, ensure_ascii=False))
    assert Catalog.validate(package) == []
    service = mk(app, Inspiration)
    service.catalog = Catalog(root)
    app.inspiration = service
    app.modules.set("inspiration", True)
    return service, document, package


def update(package, document):
    (package / "catalog.json").write_text(json.dumps(document, ensure_ascii=False))


def make_showcase(package, document, fixture=True):
    document["entry"]["publish_state"] = STATE_SHOWCASE
    document["media"] = {"gif": "media/demo.gif", "poster": "media/poster.png", "source_video": "media/demo.mp4",
                         "run_id": None, "recorded_at": "2026-10-01T00:00:00Z", "recording_kind": "illustrative", "public": True}
    document["evidence"] = {"run_id": None, "verified": False, "license_verified": False, "acceptance_result": None}
    if not fixture:
        document["fixture"] = None
    update(package, document)


async def test_showcase_is_public_labelled_and_needs_no_run_evidence(app, inspiration):
    from aiohttp.test_utils import TestClient, TestServer
    from pam.entry.gateway import Gateway

    service, doc, package = inspiration
    make_showcase(package, doc)
    assert Catalog.validate(package) == []
    # 带真实核对器：showcase 不查 run 证据也能公开
    service.catalog = Catalog(package.parent, service._verify_run)
    listed = service.list()["entries"]
    assert [e["id"] for e in listed] == ["sample"]
    entry = listed[0]
    # 列表如实回报包里写的状态（夹具设成示意），不在这里写死
    assert entry["publish_state"] == doc["entry"]["publish_state"] and entry["media_label"] == "示意"
    assert entry["actions"] == {"add": True, "run_demo": False, "show_demo": True}  # 「运行演示」开关默认关
    detail = service.get("sample")
    assert detail["entry"]["media_label"] == "示意"
    assert detail["media"]["gif"] == "/v1/inspiration/assets/sample/media/demo.gif"
    assert detail["media"]["recording_kind"] == "illustrative"
    assert service.add("sample")["enabled"] is True
    assert service.list()["entries"][0]["actions"]["add"] is False
    assert service.prepare("sample")["readiness"]["ready"] is True
    gateway = Gateway(app)
    client = TestClient(TestServer(gateway.make_app()))
    await client.start_server()
    try:
        catalog = await (await client.get("/v1/inspiration/catalog")).json()
        assert catalog["entries"][0]["media_label"] == "示意"
        public = await (await client.get("/v1/inspiration/catalog/sample")).json()
        assert public["entry"]["media_label"] == "示意" and public["media"]["recording_kind"] == "illustrative"
        asset = await client.get("/v1/inspiration/assets/sample/media/demo.gif")
        assert asset.status == 200
    finally:
        await client.close()


def test_run_demo_follows_switch_and_fixture(app, inspiration):
    service, doc, package = inspiration
    assert app.modules.enabled("inspiration") and not app.modules.enabled("inspiration_demo_run")  # 默认关
    assert [e["actions"]["run_demo"] for e in service.list()["entries"]] == [False]
    assert service.get("sample")["entry"]["actions"]["run_demo"] is False
    app.modules.set("inspiration_demo_run", True)  # 设置里打开：不用重启，列表和详情立刻跟着变
    assert [e["actions"]["run_demo"] for e in service.list()["entries"]] == [True]
    assert service.get("sample")["entry"]["actions"]["run_demo"] is True
    app.modules.set("inspiration_demo_run", False)
    assert service.list()["entries"][0]["actions"]["run_demo"] is False
    # 开关开着但包没有示例材料：仍然 false
    app.modules.set("inspiration_demo_run", True)
    make_showcase(package, doc, fixture=False)
    assert service.list()["entries"][0]["actions"]["run_demo"] is False
    app.modules.set("inspiration_demo_run", False)


def test_run_demo_off_when_inspiration_module_off(app, inspiration):
    service, *_ = inspiration
    app.modules.set("inspiration_demo_run", True)
    assert service.list()["entries"][0]["actions"]["run_demo"] is True
    app.modules.set("inspiration", False)  # 灵感库整个关着：子开关跟着不生效
    assert not app.modules.enabled("inspiration_demo_run")
    assert service.list()["entries"][0]["actions"]["run_demo"] is False
    app.modules.set("inspiration", True)
    app.modules.set("inspiration_demo_run", False)


def test_demo_switch_change_emits_inspiration_updated(app, inspiration, monkeypatch):
    seen = []
    emit = app.bus.emit
    monkeypatch.setattr(app.bus, "emit", lambda name, payload=None, *a, **k: (seen.append((name, payload)), emit(name, payload, *a, **k))[1])
    app.modules.set("inspiration_demo_run", True)
    app.modules.set("inspiration_demo_run", False)
    assert [p for n, p in seen if n == "inspiration.updated"] == [{"change": "demo_run"}] * 2


async def test_demo_interfaces_stay_callable_with_switch_off(app, inspiration):
    from pam.entry.rpc import Rpc

    assert not app.modules.enabled("inspiration_demo_run")
    rpc = Rpc(app, background=lambda c: None)  # 制作灵感包的工具（ops/inspiration_demo.py）不受开关限制
    prepared = await rpc.call("inspiration.demo.prepare", {"catalog_id": "sample"})
    assert prepared["catalog_id"] == "sample" and prepared["fixture"] is not None
    assert "ready" in prepared["readiness"]
    assert (await rpc.call("inspiration.get", {"catalog_id": "sample"}))["entry"]["actions"]["run_demo"] is False


def test_showcase_without_fixture_shows_but_cannot_run(app, inspiration):
    service, doc, package = inspiration
    make_showcase(package, doc, fixture=False)
    assert Catalog.validate(package) == []
    entry = service.list()["entries"][0]
    assert entry["actions"]["run_demo"] is False and entry["actions"]["show_demo"] is True
    readiness = service.readiness("sample")
    assert not readiness["ready"]
    assert any(b["code"] == "fixture_missing" for b in readiness["blockers"])
    run, sid, _ = service.begin_run("sample", "showcase-no-fixture")
    assert run["status"] == "failed" and sid is None


def test_published_gate_unchanged_and_illustrative_limited_to_showcase(app, inspiration):
    service, doc, package = inspiration
    service.catalog = Catalog(package.parent, service._verify_run)
    # 随包证据在制作机上跑出，本机库里没有这条 run：信包内证据（已由 Catalog.validate 静态核过），条目可见
    assert [e["id"] for e in service.list()["entries"]] == ["sample"]
    doc["media"]["recording_kind"] = "illustrative"
    update(package, doc)
    assert any("only allowed for showcase" in p for p in Catalog.validate(package))
    for state in ("package_ready", "demo_verified"):
        doc["entry"]["publish_state"] = state
        update(package, doc)
        assert any("only allowed for showcase" in p for p in Catalog.validate(package))
    make_showcase(package, doc)
    doc["media"]["public"] = False
    update(package, doc)
    assert any("showcase requires public media" in p for p in Catalog.validate(package))
    make_showcase(package, doc)
    doc["entry"]["source"] = [{"url": "file:///Users/someone/private.gif", "license": "unknown"}]
    update(package, doc)
    assert any("public URLs" in p for p in Catalog.validate(package))


def test_add_idempotent_installs_without_execution_and_preserves_disabled(app, inspiration):
    service, doc, package = inspiration
    first = service.add("sample")
    installed = app.skills.root / doc["entry"]["skill_ref"]
    assert (installed / "scripts/do_not_run.py").is_file()
    assert (installed / "references/guide.txt").read_text() == "核对来源"
    assert not (installed / "fixtures").exists()
    assert service.add("sample") == first
    disabled = service.set_enabled("sample", False)
    assert service.add("sample") == disabled
    assert not disabled["enabled"]
    assert len(service.list(added_only=True)["entries"]) == 1
    assert service.get("sample")["evidence"]["verified"] is True
    assert service.get("sample")["fixture"]["files"][0]["path"].startswith("/v1/inspiration/assets/sample/")


def test_install_conflict_preserves_user_package(app, inspiration):
    service, doc, package = inspiration
    target = app.skills.root / doc["entry"]["skill_ref"]
    target.mkdir()
    (target / "user.txt").write_text("user-owned")
    with pytest.raises(ValueError, match="package_conflict"):
        service.install("sample")
    assert (target / "user.txt").read_text() == "user-owned"
    assert service.readiness("sample")["ready"] is False


def test_changed_installed_package_is_not_overwritten(app, inspiration):
    service, doc, package = inspiration
    service.install("sample")
    target = app.skills.root / doc["entry"]["skill_ref"] / "SKILL.md"
    target.write_text(target.read_text() + "\n用户修改")
    assert service.install("sample")["modified"] is True  # 改过的照常能用，不覆盖、不报冲突（T-145）
    assert target.read_text().endswith("用户修改")


def _bump(package, doc, version="1.1", note="新版说明"):
    doc["entry"]["version"] = version
    update(package, doc)
    (package / "SKILL.md").write_text((package / "SKILL.md").read_text() + f"\n{note}\n")


def test_unmodified_adoption_upgrades_with_catalog(app, inspiration):
    service, doc, package = inspiration
    events, emit = [], app.bus.emit
    app.bus.emit = lambda name, payload: (events.append((name, payload)), emit(name, payload))[1]
    service.add("sample")
    _bump(package, doc)
    entry = next(e for e in service.list(added_only=True)["entries"] if e["id"] == "sample")
    assert entry["adoption"]["version"] == "1.1" and entry["adoption"]["modified"] is False
    skill = app.skills.root / doc["entry"]["skill_ref"] / "SKILL.md"
    assert "新版说明" in skill.read_text()
    assert any(p.get("change") == "upgraded" for _, p in events)
    assert "skills/inspiration_sample/SKILL.md" in service.selected_context(["sample"])
    assert service.upgrade("sample") is False  # 已是新版：再调不重装


def test_modified_adoption_is_kept_marked_and_usable(app, inspiration):
    service, doc, package = inspiration
    service.add("sample")
    skill = app.skills.root / doc["entry"]["skill_ref"] / "SKILL.md"
    skill.write_text(skill.read_text() + "\n用户修改\n")
    _bump(package, doc)
    entry = next(e for e in service.list(added_only=True)["entries"] if e["id"] == "sample")
    assert entry["adoption"]["version"] == "1.0" and entry["adoption"]["modified"] is True
    assert skill.read_text().endswith("用户修改\n") and "新版说明" not in skill.read_text()
    assert "skills/inspiration_sample/SKILL.md" in service.selected_context(["sample"])
    assert service.readiness("sample")["checks"][0]["ready"] is True


def test_delisted_adoption_stays_usable_and_can_be_removed(app, inspiration):
    service, doc, package = inspiration
    service.add("sample")
    doc["entry"]["publish_state"] = STATE_BLOCKED
    update(package, doc)
    entries = service.list(added_only=True)["entries"]
    assert [(e["id"], e["name"], e.get("delisted")) for e in entries] == [("sample", "示例报告", True)]
    assert service.list()["entries"][-1]["delisted"] is True
    assert service.get("sample")["entry"]["delisted"] is True
    assert service.readiness("sample")["blockers"][0]["code"] == "delisted"
    assert "skills/inspiration_sample/SKILL.md" in service.selected_context(["sample"])
    assert service.set_enabled("sample", False)["enabled"] is False
    with pytest.raises(ValueError):
        service.selected_context(["sample"])
    assert service.remove("sample") == {"catalog_id": "sample", "removed": True, "kept_files": False}
    assert not (app.skills.root / doc["entry"]["skill_ref"]).exists()
    assert service.list(added_only=True)["entries"] == []
    with pytest.raises(KeyError):
        service.remove("sample")


def test_remove_keeps_user_edits(app, inspiration):
    service, doc, package = inspiration
    service.add("sample")
    skill = app.skills.root / doc["entry"]["skill_ref"] / "SKILL.md"
    skill.write_text(skill.read_text() + "\n用户修改\n")
    assert service.remove("sample")["kept_files"] is True
    assert skill.read_text().endswith("用户修改\n")
    assert service.adoption("sample") is None
    # 留着的是用户自己的技能：再添加会报同名冲突，不覆盖
    with pytest.raises(ValueError, match="package_conflict"):
        service.add("sample")


def test_concurrent_add_installs_once(app, inspiration):
    import threading

    service, doc, package = inspiration
    errors, results = [], []

    def go(by):
        try:
            results.append(service.add("sample", by))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=go, args=({"by": "agent", "session_id": f"s{i}"} if i % 2 else None,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors and len(results) == 6 and len({r["added_at"] for r in results}) == 1
    assert app.db.one("SELECT COUNT(*) AS n FROM inspiration_adoptions")["n"] == 1
    assert not [p for p in app.skills.root.iterdir() if p.name.startswith(".inspiration-")]


def test_missing_runtime_blocks_without_creating_session(app, fake_llm, inspiration):
    service, doc, package = inspiration
    doc["prerequisites"].append({"id": "runtime", "type": "runtime", "required": True, "description": "Missing runtime",
                                 "command": "pam-test-command-does-not-exist", "setup": "安装运行环境"})
    update(package, doc)
    before = app.db.one("SELECT COUNT(*) AS n FROM sessions")["n"]
    assert service.prepare("sample")["requires_confirmation"] is False  # 点运行就是同意，不再要确认
    run, sid, reused = service.begin_run("sample", "blocked")
    assert run["status"] == "failed" and sid is None and not reused
    assert any(b["code"] == "runtime_missing" for b in run["blockers"])
    assert app.db.one("SELECT COUNT(*) AS n FROM sessions")["n"] == before
    assert not fake_llm.calls


def test_materials_resolve_requires_real_existing_file(app, inspiration):
    service, doc, package = inspiration
    assert not service.readiness("sample", "user", {"source": "made-up"})["ready"]
    att = service._stage_fixture("sample", doc["fixture"])[0]
    assert service.readiness("sample", "user", {"source": att["file_id"]})["ready"]
    app.ws.path(att["path"]).unlink()
    assert not service.readiness("sample", "user", {"source": att["file_id"]})["ready"]


@pytest.mark.asyncio
async def test_connection_requires_probe_and_disconnected_never_ready(app, inspiration, monkeypatch):
    service, doc, package = inspiration
    doc["prerequisites"].append({"id": "mail", "type": "connection", "required": True, "description": "Mail",
                                 "connector_id": "test_mail", "setup": "连接邮箱"})
    update(package, doc)
    conn = {"id": "test_mail", "configured": True, "state": "connected"}
    monkeypatch.setattr(app.connectors, "get", lambda cid: conn)
    async def probe(c):
        return {"status": "connected"}
    monkeypatch.setattr(app.connectors, "check", probe)
    assert not service.readiness("sample")["ready"]
    assert (await service.refresh_readiness("sample"))["ready"]
    conn["state"] = "disconnected"
    assert not service.readiness("sample")["ready"]
    assert not (await service.refresh_readiness("sample"))["ready"]


def test_device_must_be_online_and_have_capability(app, inspiration, monkeypatch):
    service, doc, package = inspiration
    doc["prerequisites"].append({"id": "device", "type": "device", "required": True, "description": "phone",
                                 "capability": "camera.capture", "setup": "连接手机"})
    update(package, doc)
    node = {"online": False, "platform": "android", "commands": [{"name": "camera.capture"}]}
    monkeypatch.setattr(app.nodes, "list", lambda: [node])
    assert not service.readiness("sample")["ready"]
    node["online"] = True
    assert service.readiness("sample")["ready"]
    node["commands"] = []
    assert not service.readiness("sample")["ready"]


@pytest.mark.asyncio
async def test_run_idempotency_real_agent_and_unverified_outputs(app, fake_llm, inspiration):
    service, doc, package = inspiration
    run, sid, reused = service.begin_run("sample", "request-1")
    assert run["status"] == "queued" and sid and not reused
    assert app.session_store.session(sid)["kind"] == "side"
    assert app.session_store.session(sid)["context"]["inspiration"]["catalog_id"] == "sample"
    assert app.session_store.history(sid)[0]["meta"] and "inspiration_anchor" in app.session_store.history(sid)[0]["meta"]
    def respond(messages, role, tools):
        app.artifacts.create("报告", "来源核对报告", session_id=sid)
        return "报告文件已生成，请核对来源。"
    fake_llm.responder = respond
    result = await service.run(run["run_id"])
    assert fake_llm.calls
    assert result["status"] == "needs_user" and "尚未" in result["error"]
    assert result["outputs"]
    hidden = [json.loads(m["meta"]) for m in app.session_store.history(sid) if json.loads(m["meta"]).get("hidden")]
    assert hidden and hidden[0]["attachments"][0]["file_id"].startswith("upl_")
    assert app.ws.path(hidden[0]["attachments"][0]["path"]).read_text() == "真实示例材料"
    doc["entry"]["version"] = "2.0"
    doc["entry"]["publish_state"] = STATE_BLOCKED
    doc["fixture"]["version"] = "2"
    update(package, doc)
    repeated, sid2, reused = service.begin_run("sample", "request-1")
    assert reused and sid2 == sid and repeated["run_id"] == run["run_id"]
    assert repeated["catalog_version"] == "1.0" and repeated["fixture_version"] == "1"
    calls = len(fake_llm.calls)
    await service.run(run["run_id"])
    assert len(fake_llm.calls) == calls
    with pytest.raises(ValueError, match="idempotency_conflict"):
        service.begin_run("another-catalog", "request-1")


@pytest.mark.asyncio
async def test_package_ready_can_run_before_publication_and_then_be_verified(app, fake_llm, inspiration):
    service, doc, package = inspiration
    doc["entry"]["publish_state"] = "package_ready"
    update(package, doc)
    service.catalog = Catalog(package.parent, service._verify_run)
    assert service.catalog.entries() == []
    assert service.prepare("sample")["readiness"]["ready"] is True
    run, sid, _ = service.begin_run("sample", "prepublish-run")
    def respond(messages, role, tools):
        app.artifacts.create("公开报告", "运行后真实产物", session_id=sid)
        return "生成完成。"
    fake_llm.responder = respond
    result = await service.run(run["run_id"])
    assert result["status"] == "needs_user"
    service.verify_run(run["run_id"], True, "输出含来源和逐项核对结果")
    doc["entry"]["publish_state"] = "published"
    doc["media"]["run_id"] = run["run_id"]
    doc["evidence"].update(run_id=run["run_id"], verified=True,
                           acceptance_result="输出含来源和逐项核对结果")
    update(package, doc)
    assert service.catalog.entries()[0]["id"] == "sample"


@pytest.mark.asyncio
async def test_only_locally_verified_run_can_back_published_catalog(app, fake_llm, inspiration):
    service, doc, package = inspiration
    run, sid, _ = service.begin_run("sample", "verify-publish")
    def respond(messages, role, tools):
        app.artifacts.create("核对报告", "真实可核对输出", session_id=sid)
        return "报告已生成。"
    fake_llm.responder = respond
    await service.run(run["run_id"])
    # 本机库里有这条 run 但还没人工验收：不能撑起 published
    doc["entry"]["publish_state"] = "published"
    doc["media"]["run_id"] = run["run_id"]
    doc["evidence"].update(run_id=run["run_id"], verified=True, acceptance_result="人工核对通过：字段与来源匹配")
    update(package, doc)
    with pytest.raises(KeyError):
        Catalog(package.parent, service._verify_run).get("sample")
    verified = service.verify_run(run["run_id"], True, "人工核对通过：字段与来源匹配")
    assert verified["status"] == "succeeded" and verified["verified_at"]
    doc["entry"]["publish_state"] = "published"
    doc["media"]["run_id"] = run["run_id"]
    doc["evidence"].update(run_id=run["run_id"], verified=True,
                           acceptance_result="人工核对通过：字段与来源匹配")
    update(package, doc)
    service.catalog = Catalog(package.parent, service._verify_run)
    assert service.catalog.get("sample")["evidence"]["run_id"] == run["run_id"]
    doc["evidence"]["acceptance_result"] = "未核对"
    update(package, doc)
    assert service.catalog.entries() == []


@pytest.mark.asyncio
async def test_llm_text_alone_does_not_pass_acceptance(app, fake_llm, inspiration):
    service, doc, package = inspiration
    run, sid, _ = service.begin_run("sample", "plain-text")
    fake_llm.push("已完成。")
    result = await service.run(run["run_id"])
    assert result["status"] == "failed" and "未生成" in result["error"]


@pytest.mark.asyncio
async def test_run_checks_gate_before_model_execution(app, fake_llm, inspiration):
    service, doc, package = inspiration
    run, _, _ = service.begin_run("sample", "disabled")
    app.modules.set("inspiration", False)
    result = await service.run(run["run_id"])
    assert result["status"] == "failed" and "module_disabled" in result["error"]
    assert not fake_llm.calls


@pytest.mark.asyncio
async def test_run_cancel_and_exception_are_persisted(app, inspiration, monkeypatch):
    service, doc, package = inspiration
    async def cancel(*args, **kwargs):
        raise asyncio.CancelledError()
    monkeypatch.setattr(app.agent, "run_turn", cancel)
    run, _, _ = service.begin_run("sample", "cancel")
    with pytest.raises(asyncio.CancelledError):
        await service.run(run["run_id"])
    assert service.get_run(run["run_id"])["status"] == "cancelled"
    async def fail(*args, **kwargs):
        raise RuntimeError("real failure")
    monkeypatch.setattr(app.agent, "run_turn", fail)
    run, _, _ = service.begin_run("sample", "exception")
    assert (await service.run(run["run_id"]))["status"] == "failed"
    assert "real failure" in service.get_run(run["run_id"])["error"]


def test_recovery_preserves_needs_user_and_does_not_restart(app, inspiration):
    service, doc, package = inspiration
    first, _, _ = service.begin_run("sample", "recover-queued")
    second, _, _ = service.begin_run("sample", "recover-running")
    third, _, _ = service.begin_run("sample", "recover-needs-user")
    service._finish(second["run_id"], "running")
    service._finish(third["run_id"], "needs_user", "等待用户核验")
    restored = mk(app, Inspiration)
    assert restored.recover() == 2
    assert restored.get_run(first["run_id"])["status"] == "failed"
    assert restored.get_run(second["run_id"])["status"] == "failed"
    assert restored.get_run(third["run_id"])["status"] == "needs_user"
    assert restored.recover() == 0


def test_recommendations_feedback_current_state_and_added_exclusion(app, inspiration):
    service, doc, package = inspiration
    assert service.recommendations("报告")["entries"][0]["id"] == "sample"
    assert not service.recommendations("unmatched")["entries"]
    service.feedback("sample", "dismiss")
    assert not service.recommendations()["entries"]
    service.feedback("sample", "none")
    assert len(service.recommendations()["entries"]) == 1
    assert app.db.one("SELECT count(*) AS n FROM inspiration_feedback")["n"] == 1
    service.add("sample")
    assert not service.recommendations()["entries"]


async def test_rpc_http_gate_auth_assets_and_idempotency(app, inspiration, fake_llm):
    from aiohttp.test_utils import TestClient, TestServer
    from pam.entry.gateway import Gateway
    from pam.base.rpc_base import RpcError
    from test_gateway import connect, login

    service, doc, package = inspiration
    gateway = Gateway(app)
    client = TestClient(TestServer(gateway.make_app()))
    await client.start_server()
    try:
        app.modules.set("inspiration", False)
        response = await client.get("/v1/inspiration/catalog")
        assert response.status == 404
        assert (await response.json())["error"]["code"] == "module_disabled"
        with pytest.raises(RpcError) as error:
            await gateway.rpc.call("inspiration.list", {})
        assert error.value.code == "module_disabled"
        app.modules.set("inspiration", True)
        response = await client.get("/v1/inspiration/catalog")
        assert response.status == 200
        assert (await response.json())["entries"][0]["id"] == "sample"
        response = await client.get("/v1/inspiration/catalog/sample")
        detail = await response.json()
        assert response.status == 200
        assert set(detail) == {"entry", "prerequisites", "fixture", "media"}
        assert detail["media"]["gif"] == "/v1/inspiration/assets/sample/media/demo.gif"
        assert detail["fixture"]["files"][0]["path"].startswith("/v1/inspiration/assets/")
        response = await client.get("/v1/inspiration/assets/sample/fixtures/input.txt")
        assert response.status == 200 and await response.text() == "真实示例材料"
        response = await client.get("/v1/inspiration/assets/sample/SKILL.md")
        assert response.status == 404
        bad, hello = await connect(client, "invalid")
        assert hello["type"] == "error"
        await bad.ws.close()
        tokens = await login(client, app)
        ws, hello = await connect(client, tokens["access_token"])
        assert hello["type"] == "hello_ok"
        response = await ws.req("inspiration.add", {"catalog_id": "sample"})
        assert response["ok"] and response["result"]["enabled"] is True
        response = await ws.req("inspiration.set_enabled", {"catalog_id": "sample", "enabled": "false"})
        assert not response["ok"] and response["error"]["code"] == "bad_request"
        prepared = await ws.req("inspiration.demo.prepare", {"catalog_id": "sample"})
        assert prepared["result"]["readiness"]["ready"] is True
        # 不带 confirmed 就能运行；旧客户端仍带 confirmed:true，照常接受
        result = await ws.req("inspiration.demo.run", {"catalog_id": "sample", "request_id": "ws-1"})
        run = result["result"]["run"]
        repeated = await ws.req("inspiration.demo.run", {"catalog_id": "sample", "request_id": "ws-1", "confirmed": True})
        assert repeated["result"]["reused"] and repeated["result"]["run"]["run_id"] == run["run_id"]
        await ws.ws.close()
    finally:
        for task in list(gw_tasks()):
            task.cancel()
        if gw_tasks():
            await asyncio.gather(*list(gw_tasks()), return_exceptions=True)
        await client.close()


async def test_chat_selection_survives_history_and_user_event(app, inspiration, fake_llm):
    from pam.entry.rpc import Rpc

    service, _, _ = inspiration
    service.add("sample")
    sid = app.session_store.new_session("side", title="绑定恢复")
    await app.agent.run_turn("核对报告", session_id=sid, input_meta={"inspiration_ids": ["sample"]})
    rpc = Rpc(app, lambda coro: asyncio.create_task(coro))
    history = await rpc.call("chat.history", {"session_id": sid})
    user = next(m for m in history["messages"] if m["role"] == "user")
    assert user["inspiration_ids"] == ["sample"]
    assert all("inspiration_ids" not in m for m in history["messages"] if m["role"] == "assistant")
    events = app.db.all("SELECT payload FROM events WHERE type='delta.message_start'")
    assert any(json.loads(e["payload"]).get("inspiration_ids") == ["sample"] for e in events)
    app.session_store.add_message(sid, "user", "旧消息")
    app.session_store.add_message(sid, "user", "非法字段", meta={"inspiration_ids": ["sample", {"private": "value"}]})
    history = await rpc.call("chat.history", {"session_id": sid})
    assert all("inspiration_ids" not in m for m in history["messages"] if m["text"] in ("旧消息", "非法字段"))


async def test_chat_selection_binds_only_enabled_installed_skills(app, inspiration, monkeypatch):
    from pam.entry.rpc import Rpc
    from pam.base.rpc_base import RpcError

    service, _, _ = inspiration
    captured = []
    async def turn(text, **kwargs):
        captured.append((text, kwargs))
        return {"status": "done"}
    monkeypatch.setattr(app.agent, "run_turn", turn)
    tasks = []
    def background(coro):
        task = asyncio.create_task(coro)
        tasks.append(task)
        return task
    rpc = Rpc(app, background)
    with pytest.raises(RpcError, match="尚未添加"):
        await rpc.call("chat.stream", {"text": "核对报告", "inspiration_ids": ["sample"]})
    service.add("sample")
    await rpc.call("chat.stream", {"text": "核对报告", "inspiration_ids": ["sample"]})
    for _ in range(200):  # 这一轮经排队开（agent.queue.kick），不在 rpc 的 background 里
        if captured:
            break
        await asyncio.sleep(0.01)
    await asyncio.gather(*tasks)
    assert captured[0][0].startswith("核对报告") and "<<<外部内容" in captured[0][0]  # 灵感选择写成正文里的外部引用，ack 与入库正文一致
    assert "skills/inspiration_sample/SKILL.md" in captured[0][0]  # 方案04：选定技能随正文的外部引用交给模型，不再另走 extra_system
    assert captured[0][1]["input_meta"]["inspiration_ids"] == ["sample"]
    assert app.db.one("SELECT COUNT(*) AS n FROM inspiration_runs")["n"] == 0
    if (holder := app.agent.turns.holder("main")) is not None:
        app.agent.turns.finish(holder, "done")
    service.set_enabled("sample", False)
    with pytest.raises(RpcError, match="已停用"):
        await rpc.call("chat.stream", {"text": "核对报告", "inspiration_ids": ["sample"]})
    app.modules.set("inspiration", False)
    with pytest.raises(RpcError) as error:
        await rpc.call("chat.stream", {"text": "核对报告", "inspiration_ids": ["sample"]})
    assert error.value.code == "module_disabled"


def test_installed_demo_is_not_discoverable_until_added(app, inspiration):
    service, doc, package = inspiration
    service.install("sample")
    assert not any(s["name"] == "inspiration_sample" for s in app.skills.list())
    service.add("sample")
    assert any(s["name"] == "inspiration_sample" for s in app.skills.list())
    service.set_enabled("sample", False)
    assert not any(s["name"] == "inspiration_sample" for s in app.skills.list())
    assert app.skills.get("inspiration_sample") is not None
    service.set_enabled("sample", True)
    app.modules.set("skills", False)
    assert not app.modules.enabled("inspiration")
    assert not any(s["name"] == "inspiration_sample" for s in app.skills.list())


async def test_visibility_hides_from_list_recommendations_and_public_catalog(app, inspiration):
    """管理页「显示哪些灵感」：隐藏后列表、推荐、公开目录都不出现；include_hidden 带回并标 hidden；已添加的技能不受影响。"""
    from pam.entry.rpc import Rpc
    from pam.base.rpc_base import RpcError

    service, doc, package = inspiration
    r = Rpc(app, background=lambda c: None)
    service.add("sample")
    assert [e["id"] for e in (await r.call("inspiration.list", {}))["entries"]] == ["sample"]
    assert (await r.call("inspiration.visibility.set", {"hidden": ["sample", "sample"]}))["hidden"] == ["sample"]
    assert (await r.call("inspiration.list", {}))["entries"] == []
    assert service.public_entries() == [] and service.recommendations()["entries"] == []
    full = (await r.call("inspiration.list", {"include_hidden": True}))["entries"]
    assert [(e["id"], e["hidden"]) for e in full] == [("sample", True)] and full[0]["adoption"]["enabled"] is True
    for bad, code in (({"hidden": "sample"}, "bad_request"), ({"hidden": ["nope"]}, "not_found"), ({}, "bad_request")):
        with pytest.raises(RpcError) as e:
            await r.call("inspiration.visibility.set", bad)
        assert e.value.code == code
    assert (await r.call("inspiration.visibility.set", {"hidden": []}))["hidden"] == []
    assert app.db.kv_get("inspiration.hidden") is None
    assert [e["hidden"] for e in (await r.call("inspiration.list", {}))["entries"]] == [False]
