"""T-125：历史回填（五种情形：git+会话 / 仅 git / 仅会话 / 都没有 / 混合）。

验收口径对齐 §4.2 T-125：五种夹具各一例；回填行统一带 `backfilled: true` 与数值 `confidence`；
**没有历史时返回明确提示而不是造假数据**；落盘的账本行能被官方校验器接受、`ITERATION.md` 能重建。
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

import pytest

from pam.group_core.schemas import validate_iterations_file
from pam.iteration.backfill import CONFIDENCE, HINT_NO_HISTORY, backfill
from pam.iteration.renderer import render_iteration_md
from pam.project import service
from pam.store.db import DB
from pam.store.versioned_root import VersionedRoot
from pam.team import store as team_store

NOW = time.time()
requires_git = pytest.mark.skipif(shutil.which("git") is None, reason="回填的版本分支需要系统 git")


@pytest.fixture()
def db(tmp_path: Path) -> DB:
    d = DB(tmp_path / "pam.db")
    team_store.ensure_schema(d, at=NOW)
    yield d
    d.close()


def make_project(db: DB, where: Path, name: str = "某项目") -> tuple[Path, str]:
    where.mkdir(parents=True, exist_ok=True)
    pid = service.create_project(db, where, name=name, kind="code", owner_member="mem_zhangsan")
    return where, pid


def commit_files(root: Path, files: dict[str, str], message: str = "改了一版") -> None:
    """在项目里记一版（真的走 VersionedRoot，回填读的就是它的历史）。"""
    vr = VersionedRoot(root)
    vr.init()
    vr.flush()
    try:
        for name, content in files.items():
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        vr.commit_files(list(files), message).result()
    finally:
        vr.close()


def ledger_rows(root: Path) -> list[dict]:
    path = root / ".familiar" / "iterations.jsonl"
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def add_session(db: DB, session_id: str, *, prompt: str = "", summary: str = "", at: float | None = None) -> None:
    with db.write() as cx:
        cx.execute(
            "INSERT INTO sessions(session_id,kind,title,context,summary,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
            (session_id, "main", "会话", "{}", summary, at or NOW, at or NOW),
        )
        cx.execute(
            "INSERT INTO messages(message_id,session_id,role,content,tool_calls,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
            (f"{session_id}_m", session_id, "user", prompt, None, at or NOW, at or NOW),
        )


# ---------------------------------------------------------------- ① 都没有


def test_empty_case_returns_hint_and_writes_nothing(db: DB, tmp_path: Path) -> None:
    root, _pid = make_project(db, tmp_path / "空项目", name="空项目")
    before = (root / ".familiar" / "iterations.jsonl").read_bytes()
    out = backfill(root, [], db=db)
    assert out["case"] == "empty"
    assert out["recorded"] == 0 and out["iterations"] == []
    assert out["hint"] == HINT_NO_HISTORY
    assert out["backfilled"] is True
    assert (root / ".familiar" / "iterations.jsonl").read_bytes() == before, "没有历史时一条都不许写"


def test_not_a_project_raises(tmp_path: Path) -> None:
    plain = tmp_path / "普通目录"
    plain.mkdir()
    with pytest.raises(ValueError):
        backfill(plain, [])


# ---------------------------------------------------------------- ② 仅 git


def test_git_only_case(db: DB, tmp_path: Path) -> None:
    root, _pid = make_project(db, tmp_path / "只有版本", name="只有版本")
    commit_files(root, {"a.md": "one\n"}, "第一次改")
    commit_files(root, {"a.md": "one\ntwo\n", "b.md": "new\n"}, "第二次改")

    out = backfill(root, [], db=db, write=False)
    assert out["case"] == "git_only"
    assert out["recorded"] == 2
    assert out["confidence"] == CONFIDENCE["git_only"]
    first = out["iterations"][0]
    assert first["backfilled"] is True and first["confidence"] == CONFIDENCE["git_only"]
    assert first["origin_kind"] == "backfill"
    assert first["session_id"] is None
    assert first["checkpoint"]["prompt"] == "", "版本历史里没有指令：记空，不许编"
    assert first["checkpoint"]["model"] is None
    assert [c["path"] for c in first["changes"]] == ["a.md"]
    assert "context_gap" in first["flags"]
    assert first["version"] == "v0.1" and first["it_id"] == "it_0001"
    assert first["parent"] is None and out["iterations"][1]["parent"] == "it_0001"


# ---------------------------------------------------------------- ③ 仅会话


def test_session_only_case(db: DB, tmp_path: Path) -> None:
    root, _pid = make_project(db, tmp_path / "只有会话", name="只有会话")
    add_session(db, "sess_a", prompt="帮我把毛利率补上", at=NOW - 3600)

    out = backfill(root, ["sess_a"], db=db, write=False)
    assert out["case"] == "session_only"
    assert out["recorded"] == 1
    row = out["iterations"][0]
    assert row["changes"] == [], "没有版本历史就没有可核对的变更，不许编文件"
    assert row["checkpoint"]["prompt"] == "帮我把毛利率补上"
    assert row["summary"].startswith("帮我把毛利率补上") or "没有可核对" in row["summary"]
    assert row["confidence"] == CONFIDENCE["session_only"]


# ---------------------------------------------------------------- ④ git + 会话


def test_git_and_session_case(db: DB, tmp_path: Path) -> None:
    root, _pid = make_project(db, tmp_path / "两者都有", name="两者都有")
    commit_files(root, {"交付物/报告.md": "# 第一版\n"}, "第一版")
    add_session(db, "sess_pair", prompt="出个报告", at=NOW)

    out = backfill(root, ["sess_pair"], db=db, write=False)
    assert out["case"] == "git_and_session"
    assert out["recorded"] == 1
    row = out["iterations"][0]
    assert row["session_id"] == "sess_pair"
    assert row["checkpoint"]["prompt"] == "出个报告"
    assert [c["path"] for c in row["changes"]] == ["交付物/报告.md"]
    assert row["confidence"] == CONFIDENCE["git_and_session"]
    assert row["flags"] == [], "两边证据齐全就不该挂上下文不足的标记"


# ---------------------------------------------------------------- ⑤ 混合


def test_mixed_case(db: DB, tmp_path: Path) -> None:
    root, _pid = make_project(db, tmp_path / "混合", name="混合")
    commit_files(root, {"a.md": "one\n"}, "第一次改")
    commit_files(root, {"b.md": "two\n"}, "第二次改")
    add_session(db, "sess_one", prompt="只配得上一次", at=NOW)

    out = backfill(root, ["sess_one"], db=db, write=False, window=3600)
    assert out["case"] == "mixed"
    assert out["recorded"] == 2
    with_session = [r for r in out["iterations"] if r["session_id"]]
    without = [r for r in out["iterations"] if not r["session_id"]]
    assert len(with_session) == 1 and len(without) == 1
    assert with_session[0]["confidence"] == CONFIDENCE["mixed"]
    assert without[0]["confidence"] == CONFIDENCE["git_only"]


def test_session_outside_window_is_not_paired(db: DB, tmp_path: Path) -> None:
    root, _pid = make_project(db, tmp_path / "窗口外", name="窗口外")
    commit_files(root, {"a.md": "one\n"}, "第一次改")
    add_session(db, "sess_old", prompt="很久以前的会话", at=NOW - 30 * 86400)

    out = backfill(root, ["sess_old"], db=db, write=False, window=60)
    assert out["case"] == "mixed"
    assert sorted((r["session_id"] or "") for r in out["iterations"]) == ["", "sess_old"]


# ---------------------------------------------------------------- 落盘与校验


def test_write_produces_valid_ledger_and_md(db: DB, tmp_path: Path) -> None:
    root, _pid = make_project(db, tmp_path / "落盘", name="落盘项目")
    commit_files(root, {"a.md": "one\n"}, "第一次改")
    add_session(db, "sess_w", prompt="出个报告", at=NOW)

    out = backfill(root, ["sess_w"], db=db)
    assert out["written"]["rows"] == out["recorded"]
    rows, bad = validate_iterations_file(root / ".familiar" / "iterations.jsonl")
    assert bad == []
    assert len(rows) == out["recorded"]
    assert all(r["backfilled"] is True for r in rows)
    assert all(isinstance(r["confidence"], float) for r in rows)

    md = (root / ".familiar" / "ITERATION.md").read_text(encoding="utf-8")
    assert md == render_iteration_md(rows, service.load_project(root))
    assert '<a id="it_0001"></a>' in md
    assert db.one("SELECT COUNT(*) AS n FROM iterations")["n"] == out["recorded"]


def test_backfill_appends_after_existing_ledger(db: DB, tmp_path: Path) -> None:
    root, _pid = make_project(db, tmp_path / "接着写", name="接着写")
    existing = {
        "op": "add", "it_id": "it_0001", "project_id": service.stable_id(root), "version": "v0.1",
        "parent": None, "at": "2026-12-01T10:00:00+08:00", "by": "mem_zhangsan", "session_id": "sess_old",
        "checkpoint": {"prompt": "当时记的", "inputs": [], "model": None, "tools_allowed": [], "external_actions": []},
        "changes": [], "summary": "当时那一版", "flags": [], "visibility": "team",
    }
    with open(root / ".familiar" / "iterations.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(existing, ensure_ascii=False) + "\n")
    add_session(db, "sess_new", prompt="后来的会话", at=NOW)

    out = backfill(root, ["sess_new"], db=db)
    rows, bad = validate_iterations_file(root / ".familiar" / "iterations.jsonl")
    assert bad == []
    assert [r["it_id"] for r in rows] == ["it_0001", "it_0002"], "回填接着已有编号往后排，不复用 it_0001"
    assert rows[1]["parent"] == "it_0001"
    assert rows[1]["backfilled"] is True
    assert out["recorded"] == 1


def test_backfilled_rows_keep_original_time(db: DB, tmp_path: Path) -> None:
    root, _pid = make_project(db, tmp_path / "时间", name="时间")
    old = NOW - 20 * 86400
    add_session(db, "sess_time", prompt="很久以前", at=old)
    out = backfill(root, ["sess_time"], db=db, write=False)
    row = out["iterations"][0]
    assert abs(time.mktime(time.strptime(row["at"][:19], "%Y-%m-%dT%H:%M:%S")) - old) < 120, \
        "回填用的是原来的时间，不是「现在」"
