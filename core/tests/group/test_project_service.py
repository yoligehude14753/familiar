# 项目实体单测（T-113 / §3.1 目录契约 / D-06）。
# 覆盖四类行为：
#   1. 建项目落盘字段齐全（project.json 的必填字段 + .familiar 骨架 + index 映射 + DB 投影）；
#   2. 目录改名 / 移动后 project_id 不断链，账本字节不变（只更新映射，不改账本 —— 任务书硬要求）；
#   3. doctor 在「正常 / 缺 ITERATION.md / 账本坏行 / 目录压根不是项目」四种情况下的返回，且永远不抛；
#   4. delete(soft) 不删文件只标状态。
# DB 用 pam.store.db 在 tmp_path 里现建最小表（store/tables.py 由另一个 Worker 独占登记，这里不依赖它）。
from __future__ import annotations

import json
from pathlib import Path

import pytest

from pam.group_core.errors import GroupError
from pam.project import service
from pam.store.db import DB

PRJ_PREFIX = "prj_"

# 最小投影表：列名照 service.PROJECT_DDL / 规格 §3.3（正式 DDL 由 store/tables.py 登记）。
MINIMAL_DDL = """
CREATE TABLE IF NOT EXISTS projects (
  project_id TEXT PRIMARY KEY, team_id TEXT, name TEXT NOT NULL, kind TEXT NOT NULL,
  root TEXT NOT NULL, owner_member TEXT NOT NULL, visibility TEXT NOT NULL DEFAULT 'team',
  status TEXT NOT NULL DEFAULT 'active', schema INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL, updated_at REAL NOT NULL, deleted_at REAL,
  meta_json TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS project_members (
  project_id TEXT NOT NULL, member_id TEXT NOT NULL, role TEXT NOT NULL,
  granted_by TEXT, granted_at REAL NOT NULL, PRIMARY KEY (project_id, member_id));
"""


@pytest.fixture()
def db(tmp_path: Path) -> DB:
    d = DB(tmp_path / "pam.db")
    d.ensure(MINIMAL_DDL)
    return d


def _make(db: DB | None, root: Path, **kw) -> str:
    params = {"name": "某项目证监会二轮反馈", "kind": "finance", "owner_member": "mem_zhangsan"}
    params.update(kw)
    return service.create_project(db, root, **params)


def _write_ledger(root: Path, rows: list[dict]) -> None:
    with open(service.ledger_path(root), "a", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _row(it_id: str = "it_0001") -> dict:
    return {"op": "add", "it_id": it_id, "project_id": "prj_x", "version": "v0.1",
            "parent": None, "at": "2026-12-11T19:00:00+08:00", "by": "mem_zhangsan",
            "session_id": "sess_1", "checkpoint": {"prompt": "首轮指令"}, "changes": [],
            "summary": "第一次迭代", "flags": [], "visibility": "team"}


def _write_matching_md(root: Path, meta: dict, records: list[dict]) -> None:
    """按 renderer 的真实输出写 ITERATION.md；renderer 还没落地就写一段普通 MD（doctor 会记 skipped）。"""
    text = "# 项目迭代\n\n## v0.1 第一次迭代\n\n- 首轮指令：首轮指令\n"
    try:
        from pam.iteration import renderer  # 另一个 Worker 并行写，可能还不存在

        fn = getattr(renderer, "render_iteration_md", None)
        if callable(fn):
            text = fn(records, meta)  # 用渲染器的真实输出，doctor 的漂移检查才该判 ok
    except Exception:  # noqa: BLE001  renderer 半成品不该让用例失败
        pass
    service.iteration_md_path(root).write_text(text, encoding="utf-8")


# ---------------------------------------------------------------- 1. 建项目

def test_create_project_lands_full_project_json(db: DB, tmp_path: Path) -> None:
    root = tmp_path / "项目A"
    pid = _make(db, root, members=[{"member_id": "mem_zhangsan", "role": "owner"},
                                   {"member_id": "mem_lisi", "role": "editor"}])

    assert pid.startswith(PRJ_PREFIX) and len(pid) == len(PRJ_PREFIX) + 12
    meta = json.loads(service.project_json_path(root).read_text(encoding="utf-8"))
    assert meta["schema"] == 1
    assert meta["project_id"] == pid
    assert meta["name"] == "某项目证监会二轮反馈"
    assert meta["kind"] == "finance"
    assert meta["owner"] == "mem_zhangsan" and meta["created_by"] == "mem_zhangsan"
    assert meta["visibility"] == "team"
    assert meta["root"] == "."
    # WP-02：旧 6 角色在写 project.json 时按迁移表归一（owner/editor → write）
    assert {m["member_id"]: m["role"] for m in meta["members"]} == {
        "mem_zhangsan": "write", "mem_lisi": "write"}
    assert meta["defaults"] == {"session_visibility": "inherit",
                                "review_profile": "default_reviewer", "sensitive_scan": "on"}
    assert meta["sensitive_rules"] == ["default_v1"]
    assert meta["quota"] == {"bundle_max_bytes": 2147483648, "review_tokens_per_day": 400000}
    assert meta["sync"] == {"mode": "auto", "channel": "relay", "last_published": None}
    assert meta["status"] == "active"
    assert meta["created_at"]  # ISO 时间戳

    # 目录契约：.familiar 骨架齐全，账本空文件已建，根目录 MD 软链/副本存在
    for sub in service.SUBDIRS:
        assert (service.familiar_dir(root) / sub).is_dir()
    assert service.ledger_path(root).is_file()
    assert service.iteration_md_path(root).is_file()

    # path -> project_id 映射
    assert service.index_map(root)[str(root.resolve())] == pid

    # DB 投影（表已登记时写入）
    assert db.one("SELECT project_id, name, role FROM projects JOIN project_members "
                  "USING (project_id) WHERE project_id=? AND member_id='mem_lisi'",
                  (pid,))["role"] == "write"


def test_create_project_does_not_touch_user_subdirs(db: DB, tmp_path: Path) -> None:
    root = tmp_path / "项目B"
    (root / "交付物").mkdir(parents=True)
    (root / "底稿").mkdir()
    (root / "交付物" / "报告.md").write_text("原样", encoding="utf-8")
    _make(db, root)
    assert (root / "交付物" / "报告.md").read_text(encoding="utf-8") == "原样"
    assert sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")) == ["交付物", "底稿"]


def test_create_project_is_idempotent(db: DB, tmp_path: Path) -> None:
    root = tmp_path / "项目C"
    pid = _make(db, root)
    again = _make(db, root, name="改个名但目录没换")
    assert again == pid  # 目录 ↔ 项目 1:1：已有 project.json 就沿用原 ID
    assert json.loads(service.project_json_path(root).read_text(encoding="utf-8"))["name"] == "某项目证监会二轮反馈"


def test_create_project_rejects_bad_args(db: DB, tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        _make(db, tmp_path / "x", kind="gossip")
    with pytest.raises(ValueError):
        _make(db, tmp_path / "y", visibility="public")
    with pytest.raises(ValueError):
        _make(db, tmp_path / "z", name="   ")


def test_create_project_without_db_works(tmp_path: Path) -> None:
    """DB 投影是可选增强：没有 db（或表还没登记）也照样能建项目。"""
    pid = _make(None, tmp_path / "无库项目")
    assert service.stable_id(tmp_path / "无库项目") == pid


# ---------------------------------------------------------------- 2. 稳定 ID / 改名 / 移动

def test_stable_id_survives_directory_rename(db: DB, tmp_path: Path) -> None:
    root = tmp_path / "原名"
    pid = _make(db, root, members=[{"member_id": "mem_zhangsan", "role": "owner"},
                                   {"member_id": "mem_wangwu", "role": "reviewer"}])
    _write_ledger(root, [_row()])

    moved = tmp_path / "改名后"
    root.rename(moved)  # 用户自己在 Finder / mv 里改名

    assert service.stable_id(moved) == pid
    assert service.stable_id(root) is None  # 旧路径已经不是项目
    mapping = service.index_map(moved)
    assert mapping[str(moved.resolve())] == pid
    assert str(root.resolve()) not in mapping  # 旧映射被清掉，不留悬空指针
    # 账本跟着目录走，内容不变
    assert json.loads(service.ledger_path(moved).read_text(encoding="utf-8").splitlines()[0])["it_id"] == "it_0001"


def test_move_only_remaps_and_keeps_ledger_bytes(db: DB, tmp_path: Path) -> None:
    src = tmp_path / "旧位置" / "项目"
    pid = _make(db, src)
    _write_ledger(src, [_row("it_0001"), _row("it_0002")])
    before = service.ledger_path(src).read_bytes()

    dst = tmp_path / "新位置" / "项目"
    assert service.move(db, src, dst) == pid

    assert not src.exists()
    assert service.stable_id(dst) == pid
    assert service.ledger_path(dst).read_bytes() == before  # 账本一个字节都不动
    assert service.index_map(dst)[str(dst.resolve())] == pid
    assert json.loads(service.project_json_path(dst).read_text(encoding="utf-8"))["project_id"] == pid
    # DB 里的 root 跟着更新
    assert Path(db.one("SELECT root FROM projects WHERE project_id=?", (pid,))["root"]).name == "项目"


def test_move_refuses_existing_target(db: DB, tmp_path: Path) -> None:
    src = tmp_path / "a"
    _make(db, src)
    (tmp_path / "b").mkdir()
    with pytest.raises(ValueError):
        service.move(db, src, tmp_path / "b")


def test_move_missing_source_raises_group_error(tmp_path: Path) -> None:
    with pytest.raises(GroupError) as err:
        service.move(None, tmp_path / "没有这个", tmp_path / "target")
    assert err.value.code == "project_not_found"


def test_rename_keeps_id_and_ledger(db: DB, tmp_path: Path) -> None:
    root = tmp_path / "项目D"
    pid = _make(db, root)
    _write_ledger(root, [_row()])
    before = service.ledger_path(root).read_bytes()

    meta = service.rename(db, root, "新名字")
    assert meta["name"] == "新名字"
    assert meta["project_id"] == pid
    assert service.stable_id(root) == pid
    assert service.ledger_path(root).read_bytes() == before


def test_load_project_reports_newer_schema(db: DB, tmp_path: Path) -> None:
    root = tmp_path / "未来版本"
    pid = _make(db, root)
    pj = service.project_json_path(root)
    meta = json.loads(pj.read_text(encoding="utf-8"))
    meta["schema"] = 99
    pj.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    assert service.stable_id(root) == pid  # ID 照旧能认出来
    with pytest.raises(GroupError) as err:
        service.load_project(root)
    assert err.value.code == "schema_too_new"
    with pytest.raises(GroupError):
        _make(db, root)  # 建项目也不许覆盖更新版本的项目


# ---------------------------------------------------------------- 3. doctor

def test_doctor_clean_project(db: DB, tmp_path: Path) -> None:
    root = tmp_path / "健康项目"
    pid = _make(db, root)
    _write_ledger(root, [_row("it_0001"), _row("it_0002")])
    meta = json.loads(service.project_json_path(root).read_text(encoding="utf-8"))
    _write_matching_md(root, meta, [_row("it_0001"), _row("it_0002")])

    report = service.doctor(root)
    assert report["ok"] is True, report
    assert report["project_id"] == pid
    assert report["checks"]["project_json"] == "ok"
    assert report["checks"]["ledger"] == "ok"
    assert report["checks"]["iteration_md"] == "ok"
    assert report["checks"]["render"] in {"ok", "skipped"}  # renderer 未落地时记 skipped
    assert report["issues"] == []


def test_doctor_missing_iteration_md(db: DB, tmp_path: Path) -> None:
    root = tmp_path / "缺MD"
    _make(db, root)
    _write_ledger(root, [_row()])
    service.iteration_md_path(root).unlink()
    (root / service.ITERATION_MD).unlink()

    report = service.doctor(root)
    assert report["ok"] is False
    assert report["checks"]["iteration_md"] == "missing"
    assert {i["code"] for i in report["issues"]} >= {"iteration_md_missing"}


def test_doctor_detects_corrupt_ledger_line(db: DB, tmp_path: Path) -> None:
    root = tmp_path / "坏账本"
    _make(db, root)
    _write_ledger(root, [_row()])
    with open(service.ledger_path(root), "a", encoding="utf-8") as f:
        f.write('{"op": "add", "it_id": \n')  # 被截断的行
        f.write(json.dumps({"op": "unknown-op", "it_id": "it_0009"}) + "\n")

    report = service.doctor(root)
    assert report["ok"] is False
    assert report["checks"]["ledger"] == "corrupt"
    assert report["counts"]["bad_lines"] == 2
    lines = {i.get("line") for i in report["issues"] if i["check"] == "ledger"}
    assert lines == {2, 3}


def test_doctor_render_skipped_when_renderer_absent(db: DB, tmp_path: Path, monkeypatch) -> None:
    """renderer 模块还没落地（另一个 Worker 并行写）时，render 检查记 skipped，不误报漂移。"""
    root = tmp_path / "无渲染器"
    _make(db, root)
    _write_ledger(root, [_row()])
    # 把 pam.iteration.renderer 摘成 None：惰性导入拿不到渲染函数 → render 检查记 skipped
    import pam.iteration as iteration_pkg

    monkeypatch.setattr(iteration_pkg, "renderer", None, raising=False)
    report = service.doctor(root)
    assert report["checks"]["render"] == "skipped"
    assert report["ok"] is True


def test_doctor_detects_md_drift(db: DB, tmp_path: Path) -> None:
    """手改 ITERATION.md → doctor 检出 drift（T-102 的 rebuild 由 iteration 模块负责收口）。"""
    pytest.importorskip("pam.iteration.renderer")
    root = tmp_path / "手改MD"
    _make(db, root)
    records = [_row("it_0001"), _row("it_0002")]
    _write_ledger(root, records)
    meta = json.loads(service.project_json_path(root).read_text(encoding="utf-8"))
    _write_matching_md(root, meta, records)
    assert service.doctor(root)["checks"]["render"] == "ok"

    with open(service.iteration_md_path(root), "a", encoding="utf-8") as f:
        f.write("\n## 手写一段（账本里没有）\n")
    report = service.doctor(root)
    assert report["checks"]["render"] == "drift"
    assert report["ok"] is False
    assert {i["code"] for i in report["issues"]} >= {"render_drift"}


def test_doctor_never_raises(tmp_path: Path) -> None:
    # 目录压根不存在
    report = service.doctor(tmp_path / "不存在")
    assert report["ok"] is False
    assert report["checks"]["project_json"] == "missing"

    # project.json 是坏 JSON
    bad = tmp_path / "坏JSON"
    service.familiar_dir(bad).mkdir(parents=True)
    service.project_json_path(bad).write_text("{not json", encoding="utf-8")
    report = service.doctor(bad)
    assert report["ok"] is False
    assert report["checks"]["project_json"] == "invalid"

    # 字段缺失（members 为空、owner 不在成员里）
    hollow = tmp_path / "空心"
    service.familiar_dir(hollow).mkdir(parents=True)
    service.project_json_path(hollow).write_text(
        json.dumps({"schema": 1, "project_id": "prj_000000000001", "name": "", "kind": "x",
                    "owner": "mem_nobody", "visibility": "team", "members": []}, ensure_ascii=False),
        encoding="utf-8")
    report = service.doctor(hollow)
    assert report["ok"] is False
    assert any(i["code"] == "project_json_field" for i in report["issues"])


def test_doctor_flags_stale_index_as_non_fatal(db: DB, tmp_path: Path) -> None:
    root = tmp_path / "索引漂移"
    _make(db, root)
    _write_ledger(root, [_row()])
    meta = json.loads(service.project_json_path(root).read_text(encoding="utf-8"))
    _write_matching_md(root, meta, [_row()])  # 先把 MD 与账本对齐，本用例只测索引漂移
    service.index_json_path(root).write_text(
        json.dumps({"schema": 1, "paths": {"/somewhere/else": "prj_other"}, "projects": {}}),
        encoding="utf-8")

    report = service.doctor(root)
    assert report["checks"]["index"] == "stale"
    assert any(i["code"] == "index_stale" and i["fatal"] is False for i in report["issues"])
    assert report["ok"] is True  # 索引是可重建缓存，不算项目失败


# ---------------------------------------------------------------- 4. soft delete

def test_delete_soft_marks_status_only(db: DB, tmp_path: Path) -> None:
    root = tmp_path / "待删除"
    pid = _make(db, root)
    (root / "交付物").mkdir()
    (root / "交付物" / "报告.md").write_text("交付物正文", encoding="utf-8")
    _write_ledger(root, [_row()])

    meta = service.delete(db, root, soft=True)
    assert meta["status"] == "deleted" and meta["deleted_at"]
    assert json.loads(service.project_json_path(root).read_text(encoding="utf-8"))["status"] == "deleted"
    # 文件一个都没少
    assert (root / "交付物" / "报告.md").read_text(encoding="utf-8") == "交付物正文"
    assert service.ledger_path(root).read_text(encoding="utf-8").strip()
    assert service.stable_id(root) == pid  # 软删除后 ID 仍能认出来
    # index 与 DB 投影都标了状态
    idx = json.loads(service.index_json_path(root).read_text(encoding="utf-8"))
    assert idx["projects"][pid]["status"] == "deleted"
    assert db.one("SELECT status FROM projects WHERE project_id=?", (pid,))["status"] == "deleted"


def test_delete_hard_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        service.delete(None, tmp_path, soft=False)
