# FIX-10 两线对比（iterations.compare）：按迭代版本对齐两条线，给变更文件清单与文本交付物的 unified diff。
# 跑：cd core && .venv/bin/python -m pytest tests/group/test_compare.py -q
#
# 同样不 mock 版本库：对比读的是两次真实提交的文件树，diff 是真算出来的。
#
# wave3/w16 改口径（B1）：对齐锚点是派生线的来源版（`forked_from`），比的是「基线**最新**提交 ↔ 派生线**最新**提交」，
# 不再取「两条线都有的最后一组版本」—— 那一组恰好是分叉点，而 fork 是按快照逐字节物化出来的副本，
# 同一棵树必然 0 差异，分叉之后的演进就永远看不见了。pairs 里某一侧没有对应版本时给 null
# （前端 ProjectCompare.tsx 按「这条线没走到这一版」渲染）。
from __future__ import annotations

import shutil
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from pam.base.rpc_base import RpcError
from pam.entry.rpc import Rpc
from pam.iteration import ledger
from pam.iteration import pipeline as pl
from pam.project import service as project_service
from pam.store.versioned_root import VersionedRoot
from pam.team import store as team_store

needs_git = pytest.mark.skipif(not shutil.which("git"), reason="没有 git")

PNG_OLD = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR-old"
PNG_NEW = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR-new"


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def on(app, *mids: str) -> None:
    for mid in mids:
        app.modules.set(mid, True)
    team_store.ensure_schema(app.db)


def make_project(app, where: Path, name: str = "底稿项目") -> tuple[Path, str]:
    where.mkdir(parents=True, exist_ok=True)
    return where, project_service.create_project(app.db, where, name=name, kind="finance",
                                                 owner_member="mem_owner", team_id="tm_local")


def record_iteration(root: Path, pid: str, *, it_id: str, version: str, parent: str | None,
                     files: dict[str, str | bytes], summary: str, at: str) -> str:
    """一次真实迭代：写文件 → 版本库记一版（提交信息带 it_id）→ 账本追加一条合法 add 行。返回提交 sha。"""
    vr = VersionedRoot(root)
    vr.init()
    vr.flush()
    written: list[str] = []
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content, encoding="utf-8")
        written.append(rel)
    try:
        assert vr.commit_files(written, "记录这一版", it_id=it_id).result() is None
        vr.flush()
        sha = vr.versions(".", n=1)[0]["commit"]
    finally:
        vr.close()
    row = {"op": "add", "it_id": it_id, "project_id": pid, "version": version, "parent": parent,
           "at": at, "by": "mem_owner", "session_id": "sess_a", "checkpoint": {},
           "changes": [{"path": rel, "op": "add", "bytes": None, "summary": ""} for rel in written],
           "summary": summary, "flags": [], "visibility": "team"}
    ledger.append_events_sync(project_service.ledger_path(str(root)), [row])
    return sha


def later(iso: str, minutes: int = 5) -> str:
    """fork 回执里的时间往后挪几分钟：账本按 `at` 升序折叠，派生基线行之后的那一版必须更晚。"""
    return (datetime.fromisoformat(str(iso)) + timedelta(minutes=minutes)).isoformat(timespec="seconds")


def next_version_of(root: Path) -> str:
    """这一条线该用的下一版版本号（走产品自己的 next_version，不在测试里另编一套规则）。"""
    events, _bad = ledger.read_events(project_service.ledger_path(str(root)))
    return pl.next_version(ledger.fold(events))


def records_of(root: Path) -> list[dict]:
    events, _bad = ledger.read_events(project_service.ledger_path(str(root)))
    return ledger.fold(events)


@needs_git
async def test_compare_two_lines_returns_aligned_diff(app, tmp_path):
    """两线改同一交付物 → compare：锚点版配对 + 非空 unified diff；二进制文件跳过并标 binary。

    （原有用例按新口径重写对齐断言：派生线第二版是 `v0.2` ≠ 基线的 `v0.2` 时**不许**硬配成一对。）
    """
    on(app, "iteration", "project", "team")
    root, pid = make_project(app, tmp_path / "底稿项目")
    record_iteration(root, pid, it_id="it_0001", version="v0.1", parent=None,
                     files={"交付物/报告.md": "第一版\n结论：先看现金流。\n", "交付物/图表.png": PNG_OLD},
                     summary="第一版：出报告", at="2026-12-11T09:00:00+08:00")
    record_iteration(root, pid, it_id="it_0002", version="v0.2", parent="it_0001",
                     files={"交付物/报告.md": "第二版\n结论：现金流没问题。\n", "交付物/图表.png": PNG_OLD},
                     summary="第二版：改写结论", at="2026-12-11T10:00:00+08:00")

    forked = await rpc(app).call("iterations.fork", {"project_id": pid, "target_it_id": "it_0001"})
    fork_root, fork_pid = Path(forked["root"]), forked["project_id"]
    assert forked["version"] == "v0.1-r1"
    # 派生线自己往前走一版（同一套账本 / 版本库约定：版本号按账本推，parent 指向派生基线行）
    second = next_version_of(fork_root)
    record_iteration(fork_root, fork_pid, it_id="it_0002", version=second, parent="it_0001",
                     files={"交付物/报告.md": "第二版\n结论：现金流要再核一遍。\n", "交付物/图表.png": PNG_NEW},
                     summary="派生线第二版：把结论改成待核", at=later(records_of(fork_root)[0]["at"]))

    out = await rpc(app).call("iterations.compare", {"base_project_id": pid, "fork_project_id": fork_pid})

    # 1) 对齐：锚点是分叉时那一版（v0.1）；比的是两条线各自的最新一版
    assert out["aligned_version"] == "v0.1"
    assert out["base"]["project_id"] == pid and out["fork"]["project_id"] == fork_pid
    assert out["base"]["version"] == "v0.2", "基线侧要报它自己的最新一版"
    assert out["fork"]["version"] == second, "派生线侧要报它自己的最新一版"
    assert out["base"]["iterations"] == 2 and out["fork"]["iterations"] == 2
    slots = {p["version"]: p for p in out["pairs"]}
    assert [p["version"] for p in out["pairs"]] == ["v0.1", "v0.2", second]
    # 锚点这一版两侧都有：原线 v0.1 ↔ 派生线的 v0.1-r1（同一份快照派生出来的）
    assert slots["v0.1"]["base"]["it_id"] == "it_0001" and slots["v0.1"]["base"]["version"] == "v0.1"
    assert slots["v0.1"]["fork"]["it_id"] == "it_0001" and slots["v0.1"]["fork"]["version"] == "v0.1-r1"
    # 原线的 v0.2 与派生线的第二版是**两代**：派生线没有 v0.2 这一版，给 null，不硬配
    assert slots["v0.2"]["base"]["it_id"] == "it_0002" and slots["v0.2"]["fork"] is None
    assert slots[second]["base"] is None and slots[second]["fork"]["it_id"] == "it_0002"

    # 2) 变更清单：文本交付物给 unified diff，二进制跳过并标 binary
    by_path = {c["path"]: c for c in out["changes"]}
    assert set(by_path) == {"交付物/报告.md", "交付物/图表.png"}
    text = by_path["交付物/报告.md"]
    assert text["change"] == "modified" and text["binary"] is False
    assert text["diff"], "改过的文本交付物必须有非空 diff"
    assert "--- base/交付物/报告.md" in text["diff"] and "+++ fork/交付物/报告.md" in text["diff"]
    assert "-结论：现金流没问题。" in text["diff"]
    assert "+结论：现金流要再核一遍。" in text["diff"]
    binary = by_path["交付物/图表.png"]
    assert binary["change"] == "modified" and binary["binary"] is True and binary["diff"] is None
    assert out["summary"] == {"modified": 2, "added": 0, "deleted": 0, "binary": 1, "text": 1}


@needs_git
async def test_compare_shows_changes_after_fork_diverges(app, tmp_path):
    """B1 主场景：fork 之后在新线改一份交付物并记一版 → compare 必须给出非空 changes 与非空 unified diff。

    修前：`aligned` 取「两条线都有的最后一组版本」，而这一组就是分叉点（逐字节物化出来的同一棵树），
    所以 `changes=[]`、页面永远落「两边这一版一样，没有差别」。
    """
    on(app, "iteration", "project", "team")
    root, pid = make_project(app, tmp_path / "底稿项目")
    versions = [("it_0001", "v0.1", None, "第一版\n结论：先看现金流。\n", "2026-12-11T09:00:00+08:00"),
                ("it_0002", "v0.2", "it_0001", "第二版\n结论：现金流偏紧。\n", "2026-12-11T09:30:00+08:00"),
                ("it_0003", "v0.3", "it_0002", "第三版\n结论：现金流要补材料。\n", "2026-12-11T10:00:00+08:00"),
                ("it_0004", "v0.4", "it_0003", "第四版\n结论：现金流没问题。\n", "2026-12-11T10:30:00+08:00")]
    for it_id, ver, parent, body, at in versions:
        record_iteration(root, pid, it_id=it_id, version=ver, parent=parent,
                         files={"交付物/报告.md": body}, summary=f"{ver}：出报告", at=at)

    forked = await rpc(app).call("iterations.fork", {"project_id": pid, "target_it_id": "it_0004"})
    fork_root, fork_pid = Path(forked["root"]), forked["project_id"]
    assert forked["version"] == "v0.4-r1" and forked["parent"] == "it_0004"

    # 分叉之后：在新线真的改一份交付物并记一版（版本号按账本推）
    newest = next_version_of(fork_root)
    record_iteration(fork_root, fork_pid, it_id="it_0002", version=newest, parent="it_0001",
                     files={"交付物/报告.md": "第四版\n结论：现金流要再核一遍（派生线自己改的）。\n"},
                     summary="派生线：把结论改成待核", at=later(records_of(fork_root)[0]["at"]))

    out = await rpc(app).call("iterations.compare", {"base_project_id": pid, "fork_project_id": fork_pid})

    assert out["aligned_version"] == "v0.4", "锚点就是 fork 的来源版"
    assert out["changes"], "分叉之后改过的交付物必须出现在 changes 里（对齐口径不许落在分叉点）"
    by_path = {c["path"]: c for c in out["changes"]}
    text = by_path["交付物/报告.md"]
    assert text["change"] == "modified" and text["binary"] is False
    assert text["diff"], "分叉之后的改动必须有非空 unified diff"
    assert "-结论：现金流没问题。" in text["diff"]
    assert "+结论：现金流要再核一遍（派生线自己改的）。" in text["diff"]
    assert out["summary"]["modified"] == 1 and out["summary"]["text"] == 1
    # 配对：锚点两侧都有；分叉之后的版本只有派生线有（原线那一侧给 null）
    slots = {p["version"]: p for p in out["pairs"]}
    assert slots["v0.4"]["base"]["it_id"] == "it_0004" and slots["v0.4"]["fork"]["version"] == "v0.4-r1"
    assert slots[newest]["base"] is None and slots[newest]["fork"]["version"] == newest
    for ver in ("v0.1", "v0.2", "v0.3"):
        assert slots[ver]["fork"] is None, f"{ver} 派生线没走到这一版：给 null，不是空对象"


@needs_git
async def test_compare_anchors_at_fork_point_and_marks_missing_side(app, tmp_path):
    """从旧版 fork（原线已经走到 v0.3）→ 比「原线最新 v0.3 ↔ 派生线最新」；两侧没走到的版本给 null。"""
    on(app, "iteration", "project", "team")
    root, pid = make_project(app, tmp_path / "底稿项目")
    for it_id, ver, parent, body, at in [
            ("it_0001", "v0.1", None, "第一版\n结论：先看现金流。\n", "2026-12-11T09:00:00+08:00"),
            ("it_0002", "v0.2", "it_0001", "第二版\n结论：现金流偏紧。\n", "2026-12-11T09:30:00+08:00"),
            ("it_0003", "v0.3", "it_0002", "第三版\n结论：现金流要补材料。\n", "2026-12-11T10:00:00+08:00")]:
        record_iteration(root, pid, it_id=it_id, version=ver, parent=parent,
                         files={"交付物/报告.md": body}, summary=f"{ver}：出报告", at=at)

    forked = await rpc(app).call("iterations.fork", {"project_id": pid, "target_it_id": "it_0001"})
    fork_root, fork_pid = Path(forked["root"]), forked["project_id"]
    assert forked["version"] == "v0.1-r1"
    newest = next_version_of(fork_root)
    record_iteration(fork_root, fork_pid, it_id="it_0002", version=newest, parent="it_0001",
                     files={"交付物/报告.md": "派生版\n结论：换一个口径复核。\n"},
                     summary="派生线：换口径复核", at=later(records_of(fork_root)[0]["at"]))

    out = await rpc(app).call("iterations.compare", {"base_project_id": pid, "fork_project_id": fork_pid})

    assert out["aligned_version"] == "v0.1", "锚点是派生线的来源版（v0.1），不是原线的最新一版"
    assert out["base"]["version"] == "v0.3" and out["fork"]["version"] == newest
    slots = {p["version"]: p for p in out["pairs"]}
    assert [p["version"] for p in out["pairs"]] == ["v0.1", "v0.2", "v0.3", newest]
    assert slots["v0.1"]["base"]["it_id"] == "it_0001" and slots["v0.1"]["fork"]["version"] == "v0.1-r1"
    assert slots["v0.2"]["base"]["it_id"] == "it_0002" and slots["v0.2"]["fork"] is None
    assert slots["v0.3"]["base"]["it_id"] == "it_0003" and slots["v0.3"]["fork"] is None
    assert slots[newest]["base"] is None

    # 差异取「原线最新提交 ↔ 派生线最新提交」：v0.3 那份正文 vs 派生线改过的正文
    by_path = {c["path"]: c for c in out["changes"]}
    text = by_path["交付物/报告.md"]
    assert text["change"] == "modified" and text["diff"]
    assert "-第三版" in text["diff"] and "+派生版" in text["diff"]


@needs_git
async def test_compare_at_fork_point_is_same_version_not_error(app, tmp_path):
    """刚 fork 完还没动过：两线在锚点版逐字节相同 —— 不是错误，也不是空态缺陷，就是「这一版没差」。"""
    on(app, "iteration", "project", "team")
    root, pid = make_project(app, tmp_path / "底稿项目")
    record_iteration(root, pid, it_id="it_0001", version="v0.1", parent=None,
                     files={"交付物/报告.md": "第一版\n"}, summary="第一版：出报告",
                     at="2026-12-11T09:00:00+08:00")
    record_iteration(root, pid, it_id="it_0002", version="v0.2", parent="it_0001",
                     files={"交付物/报告.md": "第二版\n"}, summary="第二版：改写结论",
                     at="2026-12-11T10:00:00+08:00")

    forked = await rpc(app).call("iterations.fork", {"project_id": pid, "target_it_id": "it_0002"})
    fork_pid = forked["project_id"]
    out = await rpc(app).call("iterations.compare", {"base_project_id": pid, "fork_project_id": fork_pid})

    assert out["aligned_version"] == "v0.2"
    assert out["changes"] == [], "分叉点两侧是同一棵树：这一版确实没差"
    assert out["summary"] == {"modified": 0, "added": 0, "deleted": 0, "binary": 0, "text": 0}
    slots = {p["version"]: p for p in out["pairs"]}
    assert slots["v0.2"]["base"]["it_id"] == "it_0002"
    assert slots["v0.2"]["fork"]["version"] == "v0.2-r1"
    assert slots["v0.1"]["fork"] is None


@needs_git
async def test_compare_reports_not_implemented_without_snapshots(app, tmp_path):
    """两条线都没有文件快照（没版本库）时 compare 说人话，不返回一份空 diff 让人以为「没差别」。"""
    on(app, "iteration", "project", "team")
    root, pid = make_project(app, tmp_path / "甲项目")
    other_root, other_pid = make_project(app, tmp_path / "乙项目")
    ledger.append_events_sync(project_service.ledger_path(str(root)),
                              [{"op": "add", "it_id": "it_0001", "project_id": pid, "version": "v0.1",
                                "parent": None, "at": "2026-12-11T09:00:00+08:00", "by": "mem_owner",
                                "session_id": None, "checkpoint": {}, "changes": [], "summary": "只有账本",
                                "flags": [], "visibility": "team"}])
    ledger.append_events_sync(project_service.ledger_path(str(other_root)),
                              [{"op": "add", "it_id": "it_0001", "project_id": other_pid, "version": "v0.1-r1",
                                "parent": None, "at": "2026-12-11T09:00:00+08:00", "by": "mem_owner",
                                "session_id": None, "checkpoint": {}, "changes": [], "summary": "只有账本",
                                "flags": [], "visibility": "team"}])
    with pytest.raises(RpcError) as e:
        await rpc(app).call("iterations.compare", {"base_project_id": pid, "fork_project_id": other_pid})
    assert e.value.code == "not_implemented"
    assert "文件快照" in str(e.value)


@needs_git
async def test_compare_is_order_independent_after_fork(app, tmp_path):
    """两线对比的参数顺序无关（A7-5 复盘）：`{base: 原线, fork: 派生线}` 与反着传必须给同一份结果。

    为什么要这条：端上两个顺序都真会出现（Projects 页的对比入口让人自己挑「原线 / 派生线」）。
    反着的旧行为不报错，但 `_fork_anchor` 拿的是「派生线那一侧」的 forked_from，反了就成了原线自己
    （它没有 forked_from）→ aligned_version 变 null、pairs 两侧错位，页面落「还没能对上同一版」。
    修法：后端按两条线自己的 forked_from（老账本按首行 parent）判定方向，不认调用方顺序。
    """
    on(app, "iteration", "project", "team")
    root, pid = make_project(app, tmp_path / "底稿项目")
    record_iteration(root, pid, it_id="it_0001", version="v0.1", parent=None,
                     files={"交付物/报告.md": "第一版\n结论：先看现金流。\n"}, summary="第一版：出报告",
                     at="2026-12-11T09:00:00+08:00")
    record_iteration(root, pid, it_id="it_0002", version="v0.2", parent="it_0001",
                     files={"交付物/报告.md": "第二版\n结论：现金流偏紧。\n"}, summary="第二版：改写结论",
                     at="2026-12-11T10:00:00+08:00")

    forked = await rpc(app).call("iterations.fork", {"project_id": pid, "target_it_id": "it_0002"})
    fork_root, fork_pid = Path(forked["root"]), forked["project_id"]
    assert forked["version"] == "v0.2-r1"
    newest = next_version_of(fork_root)
    record_iteration(fork_root, fork_pid, it_id="it_0002", version=newest, parent="it_0001",
                     files={"交付物/报告.md": "第二版\n结论：现金流要再核一遍（派生线自己改的）。\n"},
                     summary="派生线：把结论改成待核", at=later(records_of(fork_root)[0]["at"]))

    straight = await rpc(app).call("iterations.compare", {"base_project_id": pid, "fork_project_id": fork_pid})
    reversed_ = await rpc(app).call("iterations.compare", {"base_project_id": fork_pid, "fork_project_id": pid})

    # 1) 反序不许是「退化视图」：锚点、配对、变更清单、diff 方向全部与正序一致
    assert reversed_ == straight, "参数顺序反了要给同一份结果（后端按 forked_from 判方向）"
    assert reversed_["aligned_version"] == "v0.2"
    assert reversed_["base"]["project_id"] == pid and reversed_["fork"]["project_id"] == fork_pid
    assert reversed_["base"]["version"] == "v0.2" and reversed_["fork"]["version"] == newest
    assert reversed_["summary"] == {"modified": 1, "added": 0, "deleted": 0, "binary": 0, "text": 1}
    diff = reversed_["changes"][0]["diff"]
    assert "-结论：现金流偏紧。" in diff and "+结论：现金流要再核一遍（派生线自己改的）。" in diff
    slots = {p["version"]: p for p in reversed_["pairs"]}
    assert slots["v0.2"]["base"]["it_id"] == "it_0002" and slots["v0.2"]["fork"]["version"] == "v0.2-r1"
    assert slots[newest]["base"] is None and slots[newest]["fork"]["version"] == newest


@needs_git
async def test_compare_without_fork_relation_keeps_caller_order(app, tmp_path):
    """没有派生关系的两条线：不编方向、不报错，按调用方给的顺序并排比，锚点给 null。

    （方向归一只认「项目自己记的派生关系」；两个互不相干的项目同屏对比是现有可用路径，
    不能因为找不到锚点就回 bad_request —— 页面对 bad_request 的文案是「同一个项目」。）
    """
    on(app, "iteration", "project", "team")
    a_root, a_pid = make_project(app, tmp_path / "甲项目")
    b_root, b_pid = make_project(app, tmp_path / "乙项目")
    record_iteration(a_root, a_pid, it_id="it_0001", version="v0.1", parent=None,
                     files={"交付物/报告.md": "甲：第一版\n"}, summary="甲第一版",
                     at="2026-12-11T09:00:00+08:00")
    record_iteration(b_root, b_pid, it_id="it_0001", version="v0.1", parent=None,
                     files={"交付物/报告.md": "乙：第一版\n"}, summary="乙第一版",
                     at="2026-12-11T09:10:00+08:00")

    out = await rpc(app).call("iterations.compare", {"base_project_id": a_pid, "fork_project_id": b_pid})
    assert out["aligned_version"] is None, "没有派生关系就不编一个「对齐到某版」"
    assert out["base"]["project_id"] == a_pid and out["fork"]["project_id"] == b_pid, "按调用方顺序"
    assert [c["path"] for c in out["changes"]] == ["交付物/报告.md"]
    assert out["summary"]["modified"] == 1
    diff = out["changes"][0]["diff"]
    assert "-甲：第一版" in diff and "+乙：第一版" in diff
