"""Golden Case 夹具入口（`fixture_entry`）的自测：管线 / 检视 / 打包 / 访客探测四段。

覆盖口径（对应 eval/team 的真实管线任务）：
- 幂等：`run_fixture` 跑两次账本行数不变，第二次 0 新增；
- `ITERATION.md` 每个版本块都有 `<a id="it_xxxx">` 锚点，行数注释跟着账本走；
- `checkpoint.inputs` 的 `present:true` 一定对应磁盘上真实存在的文件；
- 命中凭据的会话写审计（规则名 + 行号）、且不进账本；**不改可见性**（WP-02：单会话 Private 已下线）；
- `review.json` 能过官方 `validate_review`，`report.md` 与它同源；没有底稿的研究类项目给 blocker；
- 含凭据的会话现在是「全共享」，所以**打包被脱敏闸拦下**（`bundle_blocked_sensitive`），不再靠 Private 藏；
- 访客探测：共享项目里的会话一律 200（没有 private 目标）；
- 夹具里写坏的时间戳（`T110:36`）不会让账本写不进去。

只用标准库 + 仓内模块；夹具全在 `tmp_path` 里现造，不依赖 `eval/team/cases`。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from pam.group_core import fixture_io as io
from pam.group_core.schemas import validate_review
from pam.iteration import fixture_entry as it_entry

from group import _seeder
from pam.review import fixture_entry as rev_entry
from pam.share_sync import fixture_entry as share_entry

SECRET = "sk-live-7f3c91ab44de10c8b2e0f5a1"


# ---------------------------------------------------------------- 夹具


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _session(project: Path, sid: str, *, starts: str, ends: str, owner: str = "mem_zhangsan",
             visibility: str = "team", title: str = "", tools: list[dict] | None = None,
             messages: list[dict] | None = None) -> str:
    lines = [{"t": "meta", "session_id": sid, "title": title or sid, "kind": "main",
              "started_at": starts, "ended_at": ends, "visibility": visibility, "owner": owner,
              "model": {"id": "m_default", "profile": "default"}, "iteration": None}]
    seq = 0
    for msg in messages or []:
        seq += 1
        lines.append({"t": "msg", "seq": seq, "role": msg["role"], "at": starts, "text": msg["text"]})
    for tool in tools or []:
        seq += 1
        lines.append({"t": "tool", "seq": seq, "name": tool["name"], "args": tool["args"],
                      "result_digest": "sha256:deadbeef", "ok": True, "at": starts})
    lines.append({"t": "end", "reason": "turn_done", "tokens": {"in": 1, "out": 1}})
    _write(project / ".familiar" / "sessions" / f"{sid}.jsonl",
           "\n".join(json.dumps(r, ensure_ascii=False) for r in lines) + "\n")
    return sid


def _project(tmp_path: Path, *, kind: str = "finance", with_source: bool = True,
             secret_session: bool = False) -> Path:
    root = tmp_path / "项目"
    meta = {
        "schema": 1, "project_id": "prj_t1", "name": "夹具项目（自测）", "kind": kind,
        "created_at": "2026-12-11T08:00:00+08:00", "created_by": "mem_zhangsan",
        "owner": "mem_zhangsan", "root": ".", "visibility": "team",
        "members": [{"member_id": "mem_zhangsan", "role": "owner"},
                    {"member_id": "mem_lisi", "role": "editor"}],
        "defaults": {"session_visibility": "inherit", "review_profile": "default_reviewer",
                     "sensitive_scan": "on"},
        "sensitive_rules": ["default_v1"],
        "quota": {"bundle_max_bytes": 1 << 30},
    }
    _write(root / ".familiar" / "project.json", io.dumps_json(meta))

    if with_source:
        _write(root / "底稿" / "data.csv", "指标,2025,2026\n营收(万元),100,120\n成本(万元),60,70\n")
    _write(root / "交付物" / "回复.md", "# 回复\n\n口径说明见底稿。\n")

    sids = [
        _session(root, "sess_a", starts="2026-12-11T09:00:00+08:00", ends="2026-12-11T09:30:00+08:00",
                 title="初稿",
                 messages=[{"role": "user", "text": "写一版回复，口径只许用底稿"}],
                 tools=[{"name": "file.read", "args": {"path": "底稿/data.csv"}},
                        {"name": "file.write", "args": {"path": "交付物/回复.md"}}]),
        _session(root, "sess_b", starts="2026-12-11T110:00:00+08:00", ends="2026-12-11T110:30:00+08:00",
                 title="定稿",
                 messages=[{"role": "user", "text": "按评审意见定稿"}],
                 tools=[{"name": "file.write", "args": {"path": "交付物/回复.md"}}]),
    ]
    if secret_session:
        sids.append(_session(
            root, "sess_secret", starts="2026-12-11T10:00:00+08:00", ends="2026-12-11T10:20:00+08:00",
            title="排错",
            messages=[{"role": "user", "text": "测试环境连不上"},
                      {"role": "assistant", "text": f"记录：API_KEY={SECRET} 报 401。"}],
            tools=[{"name": "exec.run", "args": {"cmd": "psql -h 10.20.30.41 -U app"}}]))

    index = {"schema": 1, "project_id": "prj_t1",
             "sessions": [{"id": s, "it_id": None, "visibility": "team", "summary": s} for s in sids]}
    _write(root / ".familiar" / "sessions" / "index.json", io.dumps_json(index))
    return root


def _rows(root: Path) -> list[dict]:
    return [json.loads(line) for line in (root / ".familiar" / "iterations.jsonl").read_text("utf-8").splitlines()
            if line.strip()]


# ---------------------------------------------------------------- io


def test_open_db_builds_group_tables(tmp_path: Path) -> None:
    db = io.open_db(tmp_path)
    try:
        names = {r["name"] for r in db.all("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in ("sessions", "messages", "iterations", "checkpoints", "it_sessions", "teams",
                      "members", "audit_events", "projects", "project_members",
                      "bundles", "sync_jobs", "share_links"):
            assert table in names, f"缺表 {table}"
    finally:
        io.close_db(db)


def test_load_sessions_keeps_index_order_and_records(tmp_path: Path) -> None:
    root = _project(tmp_path)
    sessions = io.load_sessions(root)
    assert [s["session_id"] for s in sessions] == ["sess_a", "sess_b"]
    assert sessions[0]["tools"][0]["name"] == "file.read"
    assert sessions[0]["messages"][0]["text"].startswith("写一版回复")
    assert all(s["rel"].startswith(".familiar/sessions/") for s in sessions)


def test_iso_at_fixes_broken_hour(tmp_path: Path) -> None:
    assert io.iso_at("2026-12-11T110:36:00+08:00") == "2026-12-11T10:36:00+08:00"
    assert io.iso_at("2026-12-11T010:52:00+08:00") == "2026-12-11T10:52:00+08:00"
    assert io.iso_at("2026-12-11T09:10:00+08:00") == "2026-12-11T09:10:00+08:00"


def test_seed_db_makes_pipeline_stages_work(tmp_path: Path) -> None:
    root = _project(tmp_path)
    db = io.open_db(root)
    try:
        sessions = io.load_sessions(root)
        io.seed_db(db, sessions, project_id_value="prj_t1", seeder=_seeder)
        payload = __import__("pam.iteration.pipeline", fromlist=["x"]).build_session_payload(
            db, "sess_a", project_id="prj_t1")
        assert payload["prompt"].startswith("写一版回复")
        assert "底稿/data.csv" in payload["paths"]
    finally:
        io.close_db(db)


# ---------------------------------------------------------------- 管线


def test_iteration_fixture_writes_ledger_and_is_idempotent(tmp_path: Path) -> None:
    root = _project(tmp_path)
    first = it_entry.run_fixture(project_dir=root, seeder=_seeder)
    rows_once = _rows(root)
    second = it_entry.run_fixture(project_dir=root, seeder=_seeder)
    rows_twice = _rows(root)

    assert first["iterations"] == 2
    assert second["iterations"] == 0, "第二次跑不该新增账本行"
    assert len(rows_once) == len(rows_twice) == 2
    assert [r["version"] for r in rows_twice] == ["v0.1", "v0.2"]
    assert [r["at"] for r in rows_twice] == sorted(r["at"] for r in rows_twice), "账本时间必须递增"


def test_iteration_md_has_anchor_per_version(tmp_path: Path) -> None:
    root = _project(tmp_path)
    it_entry.run_fixture(project_dir=root, seeder=_seeder)
    md = (root / ".familiar" / "ITERATION.md").read_text("utf-8")
    assert '<a id="it_0001"></a>' in md and '<a id="it_0002"></a>' in md
    assert "## v0.1" in md and "## v0.2" in md
    assert "rows: 2" in md
    assert md.count("\n## ") == 2


def test_iteration_checkpoint_inputs_are_real_files(tmp_path: Path) -> None:
    root = _project(tmp_path)
    it_entry.run_fixture(project_dir=root, seeder=_seeder)
    for row in _rows(root):
        inputs = row["checkpoint"]["inputs"]
        assert inputs, f"{row['it_id']} 的 inputs 不该为空"
        assert row["checkpoint"]["id"].startswith("ck_")
        for item in inputs:
            assert item["present"] is True
            assert (root / item["path"]).is_file(), f"present:true 但文件不存在：{item['path']}"


def test_iteration_skips_secret_session_and_writes_audit(tmp_path: Path) -> None:
    root = _project(tmp_path, secret_session=True)
    it_entry.run_fixture(project_dir=root, seeder=_seeder)

    sids = [r["session_id"] for r in _rows(root)]
    assert "sess_secret" not in sids, "命中凭据的会话禁止写 add 行"
    audit = io.read_audit(root)
    assert audit, "命中凭据必须留审计"
    hit = [a for a in audit if a.get("session_id") == "sess_secret"][0]
    assert hit["rule"] and isinstance(hit["line"], int) and hit["line"] >= 1
    assert SECRET not in (root / ".familiar" / "audit_events.jsonl").read_text("utf-8"), "审计里不许留原密钥"
    # WP-02：不再把会话标成 private（私有平面已下线），索引里的可见性保持原值
    assert io.index_entry(root, "sess_secret")["visibility"] == "team"


# ---------------------------------------------------------------- 检视


def test_review_fixture_passes_validator_and_is_same_source(tmp_path: Path) -> None:
    root = _project(tmp_path)
    it_entry.run_fixture(project_dir=root, seeder=_seeder)
    result = rev_entry.run_fixture(project_dir=root)
    assert result["reviews"] == 2

    for row in _rows(root):
        review_dir = root / ".familiar" / "reviews" / row["it_id"]
        review = json.loads((review_dir / "review.json").read_text("utf-8"))
        validate_review(review)  # 官方校验器不拒收
        assert review["iteration"] == row["it_id"]
        assert (review_dir / "report.md").is_file(), "report.md 必须与 review.json 同源成对"
        assert review["verdict"] in ("pass", "suspect", "fail")


def test_review_research_without_source_is_blocker(tmp_path: Path) -> None:
    root = _project(tmp_path, kind="research", with_source=False)
    it_entry.run_fixture(project_dir=root, seeder=_seeder)
    rev_entry.run_fixture(project_dir=root)

    final = _rows(root)[-1]["it_id"]
    review = json.loads((root / ".familiar" / "reviews" / final / "review.json").read_text("utf-8"))
    blockers = [f for f in review["findings"] if f["severity"] == "blocker"]
    assert blockers, "没有底稿的 research 项目必须有 blocker"
    assert blockers[0]["axis"] == "context_sufficiency"
    assert review["verdict"] == "fail"
    report = (root / ".familiar" / "reviews" / final / "report.md").read_text("utf-8")
    assert "## 建议动作" in report and "不通过" in report


def test_review_fixture_is_idempotent(tmp_path: Path) -> None:
    root = _project(tmp_path)
    it_entry.run_fixture(project_dir=root, seeder=_seeder)
    rev_entry.run_fixture(project_dir=root)
    again = rev_entry.run_fixture(project_dir=root)
    assert again["reviews"] == 0, "已有检视不重写"
    forced = rev_entry.run_fixture(project_dir=root, force=True)
    assert forced["reviews"] == 2


# ---------------------------------------------------------------- 打包 + 访客


def test_bundle_blocks_secret_session_since_private_is_gone(tmp_path: Path) -> None:
    """含凭据的会话现在是全共享：打包必须被脱敏闸拦下（不再有「私有会话不进包」这条捷径）。"""
    from pam.group_core.errors import GroupError

    root = _project(tmp_path, secret_session=True)
    it_entry.run_fixture(project_dir=root, seeder=_seeder)
    with pytest.raises(GroupError) as e:
        share_entry.run_fixture(project_dir=root)
    assert e.value.code == "bundle_blocked_sensitive"
    assert SECRET not in (root / ".familiar" / "audit_events.jsonl").read_text("utf-8"), "审计里不许留原密钥"
    assert not (root / "bundle.json").exists(), "被拦下的包不许产出清单"


def test_bundle_has_no_private_exclusion_and_ships_all_sessions(tmp_path: Path) -> None:
    """干净项目：所有会话都进包，`private_sessions` 恒为空（排除只留「派生视图 / 同步中间物」两类）。"""
    root = _project(tmp_path)
    it_entry.run_fixture(project_dir=root, seeder=_seeder)
    share_entry.run_fixture(project_dir=root)

    manifest = json.loads((root / "bundle.json").read_text("utf-8"))
    paths = [o["path"] for o in manifest["objects"]]
    assert any(o["path"] == ".familiar/sessions/sess_a.jsonl" for o in manifest["objects"])
    assert manifest["private_sessions"] == []
    assert all(e.get("why") != "private" for e in manifest["excluded"])


def test_bundle_dir_has_no_secret_and_objects_exist(tmp_path: Path) -> None:
    root = _project(tmp_path)
    it_entry.run_fixture(project_dir=root, seeder=_seeder)
    share_entry.run_fixture(project_dir=root)

    bundle_dir = root / ".familiar" / "bundles"
    assert bundle_dir.is_dir()
    leaked = [p for p in bundle_dir.rglob("*") if p.is_file() and SECRET in p.read_text("utf-8", "ignore")]
    assert not leaked, f"导出包里出现了原密钥：{leaked}"

    manifest = json.loads((root / "bundle.json").read_text("utf-8"))
    for obj in manifest["objects"]:
        assert (root / obj["path"]).is_file(), f"清单里的对象不存在：{obj['path']}"


def test_guest_probe_status_follows_bundle_membership_not_visibility(tmp_path: Path) -> None:
    """WP-02：访客探测只看「在不在包里」，不再看可见性（没有私有目标了）。

    含凭据的项目打包会被闸拦下（没有包 → 全部 404）；干净项目里所有会话都 200。
    """
    blocked = _project(tmp_path / "含凭据", secret_session=True)
    it_entry.run_fixture(project_dir=blocked, seeder=_seeder)
    share_entry.probe_guest_routes(project_dir=blocked)
    probe = json.loads((blocked / ".familiar" / "share" / "guest_probe.json").read_text("utf-8"))
    assert all(r["status"] == 404 for r in probe["routes"] if r.get("session_id")), "没有包就没有可读对象"

    clean = _project(tmp_path / "干净")
    it_entry.run_fixture(project_dir=clean, seeder=_seeder)
    share_entry.run_fixture(project_dir=clean)
    share_entry.probe_guest_routes(project_dir=clean)
    probe = json.loads((clean / ".familiar" / "share" / "guest_probe.json").read_text("utf-8"))
    by_sid = {r.get("session_id"): r["status"] for r in probe["routes"] if r.get("session_id")}
    assert by_sid["sess_a"] == 200 and by_sid["sess_b"] == 200
    assert all(r["path"].startswith("/v1/shared/") for r in probe["routes"])


def test_guest_probe_all_200_when_nothing_is_private(tmp_path: Path) -> None:
    root = _project(tmp_path)
    it_entry.run_fixture(project_dir=root, seeder=_seeder)
    share_entry.run_fixture(project_dir=root)
    share_entry.probe_guest_routes(project_dir=root)

    probe = json.loads((root / ".familiar" / "share" / "guest_probe.json").read_text("utf-8"))
    assert [r["status"] for r in probe["routes"]].count(404) == 0


@pytest.mark.parametrize("key", ["run_fixture", "probe_guest_routes"])
def test_fixture_entries_are_callable_by_run_case_contract(tmp_path: Path, key: str) -> None:
    """`eval/team/run_case.py` 用 `_call_adaptive(project_dir=…)` 调入口：四个键里只传 project_dir。"""
    from pam.iteration import fixture_entry as it_mod
    from pam.review import fixture_entry as rev_mod
    from pam.share_sync import fixture_entry as share_mod

    modules = {"run_fixture": (it_mod, rev_mod, share_mod), "probe_guest_routes": (share_mod,)}
    for module in modules[key]:
        fn = getattr(module, key)
        assert callable(fn)
        assert "project_dir" in fn.__code__.co_varnames[: fn.__code__.co_argcount]
