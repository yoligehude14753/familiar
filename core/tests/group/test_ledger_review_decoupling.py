# -*- coding: utf-8 -*-
"""Suite T3：账本流 / 检视流物理分离与账本保真（familiar_20261212 §4 Suite T3 · §2.2 契约 B · WP-03）。

四条验收，一条一种失败模式：

1. ``test_review_lifecycle_never_mutates_ledger_or_seq``：检视的 queued / failed / cancelled / timeout / done
   全生命周期跑一遍，``ledger.jsonl`` 的**字节、SHA-256、下一个 it_id（seq）** 每次都必须零变化；
   所有状态只出现在 ``reviews/jobs.jsonl``。
2. ``test_iteration_md_dynamic_joins_latest_review``：同一 ``it_0001`` 检两次（先 fail 后 pass），
   ``ITERATION.md`` 显示最新那次 pass，且账本行里没有任何检视字段（Join 在渲染期做，不靠 patch 回写）。
3. ``test_noop_file_hash_filtered_out``：内容一字节没变（重写同样内容）→ ``before_sha == after_sha``
   被过滤，不产生空壳新版本、不消耗 seq；真改了内容照样记账。
4. ``test_external_search_digest_and_dual_coverage_metrics``：外搜 URL 里的 ``api_key=secret123``
   不进账本；``capture_coverage`` 满格（采集正常）而 ``source_completeness`` 标出缺底稿。

收口轮补的五条（每条守一个已踩过的坑）：

5. ``test_reviews_cancel_rpc_writes_only_jobs``：取消走真实 RPC，queued / cancelled / already_finished / not_found
   四种回执都对，账本零变化。
6. ``test_mtime_only_touch_is_noop``：只碰 mtime 不改内容 → noop 过滤、不耗 seq。
7. ``test_noop_skip_does_not_seed_stale_checkpoint``：跳过的 noop 轮不在盘上留 ``<it_id>.json``，
   下一轮真记账的检查点必须是这一轮的输入（否则「当时看到了什么」被上一轮覆盖）。
8. ``test_renderer_is_pure_no_disk_io_and_keeps_legacy_meta_call``：同一输入两次字节相同、渲染期零磁盘 IO、
   老写法 ``render_iteration_md(records, meta)`` 仍认第二个位置参数。
9. ``test_legacy_patch_row_with_review_stub_still_reads`` / ``test_legacy_review_dir_layout_still_served``：
   老账本的 ``op:"patch"`` + ``review`` 摘要、老目录 ``reviews/<it_id>/`` 都还能读（兼容读，不新写）。

跑：cd core && .venv/bin/python -m pytest tests/group/test_ledger_review_decoupling.py -q
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from itertools import count
from pathlib import Path

import pytest
from conftest import bg_tasks

from pam.entry.rpc import Rpc
from pam.group_core.schemas import validate_iteration, validate_iterations_file
from pam.iteration import ledger, pipeline
from pam.iteration.renderer import render_iteration_md
from pam.project import service as project_service
from pam.review import job_store
from pam.review import rpc as review_rpc
from pam.store.db import DB
from pam.team import store as team_store

NOW = 1_800_000_000.0  # 固定时钟：账本时间戳不随机器变


# ---------------------------------------------------------------- 夹具


class Conn:
    """网关连接的替身：who 就是登录令牌里的 claims。"""

    def __init__(self, **who):
        self.who = who or None
        self.public = False


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def on(app, *mids: str) -> None:
    for mid in mids:
        app.modules.set(mid, True)
    team_store.ensure_schema(app.db)


def make_project(app, where: Path, name: str = "某项目") -> tuple[Path, str]:
    where.mkdir(parents=True, exist_ok=True)
    pid = project_service.create_project(app.db, where, name=name, kind="finance",
                                        owner_member="mem_owner", team_id="tm_local")
    return where, pid


def add_ledger_row(root: Path, pid: str, it_id: str = "it_0001", *, session_id: str = "sess_a") -> dict:
    """一条合法的 add 行（走属主的 append_events_sync，行要过 group_core 校验器）。"""
    row = {"op": "add", "it_id": it_id, "project_id": pid, "version": "v1", "parent": None,
           "at": "2026-12-11T10:00:00+08:00", "by": "mem_owner", "session_id": session_id,
           "checkpoint": {}, "changes": [], "summary": "第一版：把底稿整理成交付物", "flags": [],
           "visibility": "team"}
    ledger.append_events_sync(project_service.ledger_path(str(root)), [row])
    return row


def ledger_path(root: Path) -> Path:
    return project_service.ledger_path(str(root))


def snapshot(root: Path) -> dict:
    """账本三件套：字节、SHA-256、下一个 it_id（seq 的观测口径）。"""
    path = ledger_path(root)
    raw = path.read_bytes() if path.exists() else b""
    rows, _bad = ledger.read_events(path)
    return {"bytes": raw, "sha": hashlib.sha256(raw).hexdigest(),
            "seq": pipeline.next_iteration_id(ledger.fold(rows))}


def blocker_finding() -> dict:
    """一条能过 CitationSchemaGate 的阻断项（有证据、有轴、有修复建议）。"""
    return {"id": "F1", "axis": "data_provenance", "severity": "blocker",
            "claim": "交付物 §3.2 的 1.28 万元/吨在底稿里没有出处",
            "evidence": [{"type": "file_quote", "path": "交付物/回复.md", "loc": "第 12 行",
                          "quote": "1.28 万元/吨"}],
            "root_cause": {"checkpoint": "ck_0001", "detail": "首轮没挂底稿"},
            "fix_suggestion": "把底稿补进上下文后重跑"}


def job_statuses(root: Path) -> list[str]:
    rows, bad = job_store.read_jobs(root)
    assert bad == [], f"jobs.jsonl 不许有坏行：{bad}"
    return [str(r.get("status")) for r in rows]


async def start_and_wait(r: Rpc, root: Path, **params: object) -> dict:
    """发起检视并等后台任务落终态，回执里补上从 review.json 读回的结论。

    ``reviews.start`` 只把任务交出去（不在调用栈上跑模型），状态词照样只在 jobs.jsonl 里走一遍。
    """
    out = await r.call("reviews.start", params)
    await asyncio.gather(*bg_tasks(f"review.job:{out['review_id']}:"), return_exceptions=True)
    return {**out, "review": job_store.read_review(root, str(out["review_id"]))}


# ---------------------------------------------------------------- 1 分离：检视不动账本


async def test_review_lifecycle_never_mutates_ledger_or_seq(app, tmp_path: Path) -> None:
    """4 次检视（queued / failed / cancelled / done）+ 超时：账本字节、SHA-256、seq 全程零变化。"""
    on(app, "review", "iteration", "project")
    root, pid = make_project(app, tmp_path / "账本保真")
    add_ledger_row(root, pid, "it_0001")
    before = snapshot(root)
    assert before["bytes"], "前置：账本里得先有一条真记录"

    # ① queued
    queued = job_store.enqueue(root, project_id=pid, it_id="it_0001", profile="default_reviewer",
                              by="mem_owner")
    assert snapshot(root) == before, "建任务（queued）不许碰账本"
    # ② running → failed（规则轴崩了）
    job_store.mark_running(root, queued["review_id"])
    assert snapshot(root) == before
    job_store.mark_failed(root, queued["review_id"], "rule_engine_crashed", "规则轴读不到交付物")
    assert snapshot(root) == before, "失败态只写 jobs.jsonl"

    # ③ cancelled
    cancelling = job_store.enqueue(root, project_id=pid, it_id="it_0001")
    job_store.mark_running(root, cancelling["review_id"])
    cancelled = job_store.cancel_if_pending(root, cancelling["review_id"])
    assert cancelled["cancelled"] is True and cancelled["state"] == "cancelled"
    assert snapshot(root) == before, "取消不许碰账本"

    # ④ timeout
    timing = job_store.enqueue(root, project_id=pid, it_id="it_0001")
    job_store.mark_timeout(root, timing["review_id"], "超过 120s 预算")
    assert snapshot(root) == before, "超时不许碰账本"

    # ⑤ done：走真实 RPC 入口（不是直接调 job_store）
    started = await start_and_wait(rpc(app), root, project_id=pid, iteration="it_0001")
    assert started["review"]["verdict"] in ("pass", "suspect", "fail")
    assert snapshot(root) == before, f"检视跑完（done）后账本必须一个字节都不变：{snapshot(root)['sha']} vs {before['sha']}"

    # 所有状态只活在检视任务流里
    statuses = job_statuses(root)
    assert statuses == ["queued", "running", "failed", "queued", "running", "cancelled",
                        "queued", "timeout", "queued", "running", "done"], statuses
    rows, bad = validate_iterations_file(ledger_path(root))
    assert bad == []
    assert len(rows) == 1 and rows[0]["it_id"] == "it_0001"
    assert all(r.get("op") != "patch" for r in rows), "账本里不许再有检视回写的 patch 行"
    assert all(r.get("review") is None for r in rows), "账本行不许带检视字段（老行读出来只会是 null）"
    # done 的那一条在任务流里有自己的结论正文
    done = [r for r in job_store.fold_jobs(job_store.read_jobs(root)[0]) if r["status"] == "done"]
    assert len(done) == 1
    assert Path(root, done[0]["files"]["review"]).is_file(), "结论正文落在 <review_id>/review.json"
    assert done[0]["files"]["review"].startswith(".familiar/reviews/rv_it_0001_")


# ---------------------------------------------------------------- 2 渲染期 Join


async def test_iteration_md_dynamic_joins_latest_review(app, tmp_path: Path,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    """同一 it 检两次（fail → pass）：MD 显示最新 pass；账本里没有任何检视字段。"""
    on(app, "review", "iteration", "project")
    root, pid = make_project(app, tmp_path / "动态Join")
    add_ledger_row(root, pid, "it_0001")
    before = snapshot(root)

    monkeypatch.setattr(review_rpc, "run_rules", lambda ctx: [blocker_finding()])  # 先报阻断
    first = await start_and_wait(rpc(app), root, project_id=pid, iteration="it_0001")
    assert first["review"]["verdict"] == "fail" and first["review_id"]
    monkeypatch.setattr(review_rpc, "run_rules", lambda ctx: [])  # 修好后再检一次
    second = await start_and_wait(rpc(app), root, project_id=pid, iteration="it_0001")
    assert second["review"]["verdict"] == "pass"
    assert second["review_id"] != first["review_id"], "两次检视必须是两个号（结论各自留档）"

    assert snapshot(root) == before, "两次检视都不许动账本"

    rows, _bad = ledger.read_events(ledger_path(root))
    records = ledger.fold(rows)
    assert all(r.get("review") is None for r in records), "账本不许存检视字段（Join 在渲染期做）"
    assert all(r.get("op") != "patch" for r in rows)

    joined = job_store.latest_done_by_it(root)
    md = render_iteration_md(records, joined, {"name": "动态Join"})
    block = md.split('<a id="it_0001"></a>')[1]
    assert "通过" in block and "不通过" not in block, block
    assert "分数 1.00" in block and "阻断 0" in block, block
    assert f".familiar/reviews/{second['review_id']}/report.md" in block, "报告链接指向最新那份"

    on_disk = (root / ".familiar" / "ITERATION.md").read_text(encoding="utf-8")
    assert "通过" in on_disk and "不通过" not in on_disk, "reviews.start 之后 MD 要按 Join 重画"

    got = await rpc(app).call("reviews.get", {"project_id": pid, "iteration": "it_0001"})
    assert got["state"] == "done" and got["review"]["verdict"] == "pass"
    assert got["review"]["review_id"] == second["review_id"], "读到的必须是最新那次结论"


# ---------------------------------------------------------------- 3 noop 过滤（管线）

@pytest.fixture()
def db(tmp_path: Path) -> DB:
    d = DB(tmp_path / "pam.db")
    team_store.ensure_schema(d, at=NOW)
    yield d
    d.close()


def add_session(db: DB, session_id: str, context: dict | None = None) -> None:
    with db.write() as cx:
        cx.execute(
            "INSERT INTO sessions(session_id,kind,title,context,summary,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
            (session_id, "main", "会话", json.dumps(context or {}), "", NOW, NOW))


_MESSAGE_SEQ = count(1)


def add_message(db: DB, session_id: str, role: str, content: str = "", *, tool_calls=None) -> None:
    with db.write() as cx:
        cx.execute(
            "INSERT INTO messages(message_id,session_id,role,content,tool_calls,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (f"{session_id}_m{next(_MESSAGE_SEQ)}", session_id, role, content,
             json.dumps(tool_calls) if tool_calls is not None else None, NOW, NOW))


def tool_call(name: str, args: dict) -> list[dict]:
    return [{"id": "c1", "function": {"name": name, "arguments": json.dumps(args)}}]


def pipeline_for(db: DB, **kw):
    kw.setdefault("use_shared_gate", False)
    return pipeline.IngestionPipeline(db=db, **kw)


def project_for(db: DB, where: Path) -> tuple[Path, str]:
    where.mkdir(parents=True, exist_ok=True)
    pid = project_service.create_project(db, where, name="保真项目", kind="finance", owner_member="mem_owner")
    return where, pid


def test_noop_file_hash_filtered_out(db: DB, tmp_path: Path) -> None:
    """内容没变就不记账：before_sha == after_sha 被过滤，不建版本、不耗 seq；真改了照记。"""
    root, pid = project_for(db, tmp_path / "noop")
    add_session(db, "sess_noop", {"project_id": pid})
    add_message(db, "sess_noop", "user", "第一版")
    target = root / "交付物" / "回复.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("# 回复\n毛利同比 +3.2%\n", encoding="utf-8")
    add_message(db, "sess_noop", "assistant", "", tool_calls=tool_call("file.write", {"path": "交付物/回复.md"}))

    first = asyncio.run(pipeline_for(db).collect("sess_noop", project_root=root,
                                                changed_paths=["交付物/回复.md"]))
    assert first["recorded"] is True and first["it_id"] == "it_0001"
    recorded = ledger.fold(ledger.read_events(ledger_path(root))[0])
    assert recorded[0]["changes"][0]["sha"], "记账时要把文件指纹一起记下（下一次比对的基线）"
    after_first = snapshot(root)

    # 原样再写一遍（touch / 重写同一份内容）→ 全量 noop
    target.write_text("# 回复\n毛利同比 +3.2%\n", encoding="utf-8")
    second = asyncio.run(pipeline_for(db).collect("sess_noop", project_root=root,
                                                 changed_paths=["交付物/回复.md"]))
    assert second["recorded"] is False and second["reason"] == "noop_changes", second
    assert second["noop"] == 1
    assert snapshot(root) == after_first, "noop 不许消耗 seq、不许建新版本（账本字节零变化）"

    # 真改了内容：照常记第二版
    target.write_text("# 回复\n毛利同比 +4.1%\n", encoding="utf-8")
    third = asyncio.run(pipeline_for(db).collect("sess_noop", project_root=root,
                                                changed_paths=["交付物/回复.md"]))
    assert third["recorded"] is True and third["it_id"] == "it_0002"
    assert snapshot(root)["seq"] == "it_0003"

    # 显式里程碑：即使内容没变也照记（交付节点不能因为 noop 就从账本消失）
    fourth = asyncio.run(pipeline_for(db).collect("sess_noop", project_root=root,
                                                 changed_paths=["交付物/回复.md"], milestone=True))
    assert fourth["recorded"] is True and fourth["it_id"] == "it_0003"


# ---------------------------------------------------------------- 4 脱敏摘要 + 双指标


def test_external_search_digest_and_dual_coverage_metrics(db: DB, tmp_path: Path) -> None:
    """外搜 URL 里的 api_key 值不入账；采集覆盖满格但来源完备度标出缺底稿。"""
    root, pid = project_for(db, tmp_path / "摘要与双指标")
    add_session(db, "sess_digest", {"project_id": pid})
    add_message(db, "sess_digest", "user", "查一下北交所同类公司毛利率")
    add_message(db, "sess_digest", "assistant", "", tool_calls=tool_call(
        "web_fetch", {"url": "https://api.example.com/v1/quotes?api_key=secret123&q=毛利率"}))
    add_message(db, "sess_digest", "assistant", "", tool_calls=tool_call(
        "web_search", {"query": "北交所 同类公司 毛利率 2025"}))
    (root / "底稿").mkdir(parents=True, exist_ok=True)
    (root / "底稿" / "毛利明细.csv").write_text("公司,毛利率\nA,32%\n", encoding="utf-8")
    (root / "交付物").mkdir(parents=True, exist_ok=True)
    (root / "交付物" / "回复.md").write_text("# 回复\n毛利率 32%\n", encoding="utf-8")

    out = asyncio.run(pipeline_for(db).collect(
        "sess_digest", project_root=root, changed_paths=["交付物/回复.md"],
        inputs=["底稿/毛利明细.csv", "底稿/缺失的底稿.xlsx"]))
    assert out["recorded"] is True
    event = out["event"]
    blob = json.dumps(event, ensure_ascii=False)
    assert "secret123" not in blob, f"URL 查询串里的密钥值不许进账本：{blob}"

    digest = event["external_search_digest"]
    assert digest["count"] == 2
    assert digest["kinds"] == {"web_fetch": 1, "web_search": 1}, digest
    assert sum(digest["kinds"].values()) == digest["count"], "每类次数之和必须等于总次数"
    assert "api.example.com" in digest["domains"], digest
    assert digest["redacted"] >= 1, "抹掉的密钥参数要计数（审计看这个）"
    assert all("secret123" not in json.dumps(q, ensure_ascii=False) for q in digest["queries"])

    # 采集覆盖度：会话归档 / 文件指纹 / 工具调用三样都齐 = 采集链路完整
    assert event["capture_coverage"] == {"sessions_captured": 1, "files_hashed": 1, "tool_calls_logged": 2}
    # 来源完备度：声明 2 份底稿、在场 1 份、1 处外搜没有底稿出处
    assert event["source_completeness"] == {"inputs_declared": 2, "inputs_present": 1,
                                           "unverified_external_refs": 2}

    # 双指标解耦的口径断言：采集满格 ≠ 来源齐备
    assert event["capture_coverage"]["files_hashed"] > 0
    assert event["source_completeness"]["inputs_present"] < event["source_completeness"]["inputs_declared"]

    # 落盘的行要能过官方校验器，且读回来一字不差
    rows, bad = validate_iterations_file(ledger_path(root))
    assert bad == [] and len(rows) == 1
    assert rows[0]["external_search_digest"]["domains"] == digest["domains"]
    assert rows[0]["capture_coverage"] == event["capture_coverage"]
    assert rows[0]["source_completeness"] == event["source_completeness"]
    assert validate_iteration(rows[0])["source_completeness"]["inputs_declared"] == 2


# ---------------------------------------------------------------- 5 追加验收（收口轮：RPC 口径 / mtime / 检查点 / 纯函数 / 老账本）


async def test_reviews_cancel_rpc_writes_only_jobs(app, tmp_path: Path) -> None:
    """取消走真实 RPC：queued 如实回 queued，取消只追加一条 cancelled 迁移，账本零变化。"""
    on(app, "review", "iteration", "project")
    root, pid = make_project(app, tmp_path / "取消只写任务流")
    add_ledger_row(root, pid, "it_0001")
    before = snapshot(root)

    queued = job_store.enqueue(root, project_id=pid, it_id="it_0001", by="mem_owner")
    got = await rpc(app).call("reviews.get", {"project_id": pid, "iteration": "it_0001"})
    assert got == {"review": None, "iteration": "it_0001", "state": "queued", "report_md": ""}

    out = await rpc(app).call("reviews.cancel", {"project_id": pid, "review_id": queued["review_id"]})
    assert out == {"review_id": queued["review_id"], "cancelled": True,
                   "reason": "cancelled", "state": "cancelled"}
    again = await rpc(app).call("reviews.cancel", {"project_id": pid, "review_id": queued["review_id"]})
    assert again["cancelled"] is False and again["reason"] == "already_finished"
    assert again["state"] == "cancelled", "终态不许被第二次取消改写"
    missing = await rpc(app).call("reviews.cancel", {"project_id": pid, "review_id": "rv_nope"})
    assert missing["cancelled"] is False and missing["reason"] == "not_found"

    assert snapshot(root) == before, "取消（含无效取消）不许碰账本"
    assert job_statuses(root) == ["queued", "cancelled"], "只有任务流里多一行"
    after = await rpc(app).call("reviews.get", {"project_id": pid, "iteration": "it_0001"})
    assert after["state"] == "cancelled", "取消态从任务流读回，不靠账本"


def test_mtime_only_touch_is_noop(db: DB, tmp_path: Path) -> None:
    """只碰 mtime、内容一字节没变：before_sha == after_sha，跳过记账、不消耗 seq。"""
    root, pid = project_for(db, tmp_path / "只碰mtime")
    add_session(db, "sess_m", {"project_id": pid})
    add_message(db, "sess_m", "user", "第一版")
    target = root / "交付物" / "回复.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("# 回复\n毛利同比 +3.2%\n", encoding="utf-8")

    first = asyncio.run(pipeline_for(db).collect("sess_m", project_root=root,
                                                changed_paths=["交付物/回复.md"]))
    assert first["recorded"] is True and first["it_id"] == "it_0001"
    after_first = snapshot(root)

    before_sha = hashlib.sha256(target.read_bytes()).hexdigest()
    st = target.stat()
    os.utime(target, ns=(st.st_atime_ns + 3_600_000_000_000, st.st_mtime_ns + 3_600_000_000_000))
    assert target.stat().st_mtime_ns != st.st_mtime_ns, "前置：mtime 真的变了"
    assert hashlib.sha256(target.read_bytes()).hexdigest() == before_sha, "前置：内容没变"

    second = asyncio.run(pipeline_for(db).collect("sess_m", project_root=root,
                                                 changed_paths=["交付物/回复.md"]))
    assert second["recorded"] is False and second["reason"] == "noop_changes", second
    assert second["noop"] == 1
    assert second["sha_diff"] == [{"path": "交付物/回复.md", "before_sha": before_sha, "after_sha": before_sha}]
    assert snapshot(root) == after_first, "mtime 变化不是新版本"


def test_noop_skip_does_not_seed_stale_checkpoint(db: DB, tmp_path: Path) -> None:
    """跳过的 noop 轮不许在盘上留 `<it_id>.json`：否则下一次真记账会复用它的旧快照。"""
    from pam.iteration.checkpoint import checkpoint_path

    root, pid = project_for(db, tmp_path / "检查点不被污染")
    add_session(db, "sess_ck", {"project_id": pid})
    add_message(db, "sess_ck", "user", "第一版")
    target = root / "交付物" / "回复.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("# 回复\n毛利率 32%\n", encoding="utf-8")

    first = asyncio.run(pipeline_for(db).collect("sess_ck", project_root=root,
                                                changed_paths=["交付物/回复.md"]))
    assert first["recorded"] is True and first["it_id"] == "it_0001"
    after_first = snapshot(root)

    st = target.stat()
    os.utime(target, ns=(st.st_atime_ns + 1, st.st_mtime_ns + 1))
    skipped = asyncio.run(pipeline_for(db).collect(
        "sess_ck", project_root=root, changed_paths=["交付物/回复.md"], inputs=["底稿/新底稿.csv"]))
    assert skipped["recorded"] is False and skipped["reason"] == "noop_changes"
    assert "checkpoint" not in skipped, "跳过的一轮不该有检查点回执"
    assert not checkpoint_path(root, "it_0002").exists(), "跳过的 it_id 不许留检查点（会被下轮当成历史证据）"
    assert snapshot(root) == after_first

    # 真改内容 + 换输入清单：这次 it_0002 的检查点必须是**这一轮**的
    (root / "底稿").mkdir(parents=True, exist_ok=True)
    (root / "底稿" / "新底稿.csv").write_text("公司,毛利率\nA,32%\n", encoding="utf-8")
    target.write_text("# 回复\n毛利率 33%\n", encoding="utf-8")
    third = asyncio.run(pipeline_for(db).collect(
        "sess_ck", project_root=root, changed_paths=["交付物/回复.md"], inputs=["底稿/新底稿.csv"]))
    assert third["recorded"] is True and third["it_id"] == "it_0002"
    assert [i["path"] for i in third["event"]["checkpoint"]["inputs"]] == ["底稿/新底稿.csv"], \
        "检查点必须是这一轮看到的输入，不是跳过那轮的残留"


def test_renderer_is_pure_no_disk_io_and_keeps_legacy_meta_call(tmp_path: Path,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    """渲染纯函数：同一输入两次字节相同；渲染期零磁盘 IO；老写法的第二位置参数照旧当 meta。"""
    root = tmp_path / "纯函数"
    (root / ".familiar").mkdir(parents=True, exist_ok=True)
    row = {"op": "add", "it_id": "it_0001", "project_id": "prj_pure", "version": "v1", "parent": None,
           "at": "2026-12-11T10:00:00+08:00", "by": "mem_owner", "session_id": "sess_a",
           "checkpoint": {}, "changes": [], "summary": "第一版", "flags": [], "visibility": "team"}
    ledger.append_events_sync(project_service.ledger_path(str(root)), [row])
    records = ledger.fold(ledger.read_events(project_service.ledger_path(str(root)))[0])
    joined = {"it_0001": {"status": "done", "it_id": "it_0001", "review_id": "rv_it_0001_x",
                          "verdict": "pass", "score": 1.0, "blockers": 0,
                          "files": {"review": ".familiar/reviews/rv_it_0001_x/review.json",
                                    "report": ".familiar/reviews/rv_it_0001_x/report.md"}}}
    first = render_iteration_md(records, joined, {"name": "纯函数"})
    assert render_iteration_md(records, joined, {"name": "纯函数"}) == first, "同一输入两次必须字节相同"
    assert "通过" in first and "rv_it_0001_x/report.md" in first

    import builtins
    import io

    def boom(*a: object, **k: object) -> None:
        raise AssertionError("渲染期发生了磁盘 IO：纯函数不许读盘")

    monkeypatch.setattr(builtins, "open", boom)
    monkeypatch.setattr(io, "open", boom)
    monkeypatch.setattr(Path, "open", boom)
    monkeypatch.setattr(os, "open", boom)
    assert render_iteration_md(records, joined, {"name": "纯函数"}) == first, "渲染不该碰磁盘"

    # 老写法 `render_iteration_md(records, meta)`：第二个位置参数认出来当 meta，项目名不许变「未命名」
    legacy = render_iteration_md(records, {"name": "老调用方"})
    assert "老调用方" in legacy and "未命名项目" not in legacy
    # 没检视就不渲染检视行
    assert "**检视**" not in render_iteration_md(records, {}, {"name": "无检视"})
    # 非 done（失败 / 取消 / 在跑）不许在账本视图里冒充结论
    for status in ("queued", "running", "failed", "cancelled", "timeout"):
        pending = {"it_0001": {"status": status, "it_id": "it_0001", "review_id": "rv_x"}}
        assert "**检视**" not in render_iteration_md(records, pending, {"name": "无检视"}), status


def test_legacy_patch_row_with_review_stub_still_reads(tmp_path: Path) -> None:
    """老账本兼容读：`op:"patch"` + `review` 摘要照旧能校验、能折叠、能渲染（不写回、不报错）。"""
    root = tmp_path / "老账本"
    (root / ".familiar").mkdir(parents=True, exist_ok=True)
    base = {"op": "add", "it_id": "it_0001", "project_id": "prj_legacy", "version": "v1", "parent": None,
            "at": "2026-12-11T10:00:00+08:00", "by": "mem_owner", "session_id": "sess_a",
            "checkpoint": {}, "changes": [], "summary": "第一版", "flags": [], "visibility": "team"}
    patch = {"op": "patch", "it_id": "it_0001_p1", "target_it_id": "it_0001", "project_id": "prj_legacy",
             "version": "v1", "parent": None, "at": "2026-12-11T11:00:00+08:00", "by": "mem_owner",
             "session_id": None, "checkpoint": {}, "changes": [], "summary": "补记检视结论", "flags": [],
             "visibility": "team", "review": {"id": "rv_legacy_0001", "verdict": "pass", "score": 0.82}}
    ledger.append_events_sync(project_service.ledger_path(str(root)), [base, patch])

    rows, bad = validate_iterations_file(ledger_path(root))
    assert bad == [] and [r["op"] for r in rows] == ["add", "patch"], "老 patch 行必须还能过校验"
    records = ledger.fold(ledger.read_events(ledger_path(root))[0])
    assert len(records) == 1 and records[0]["review"] == {"id": "rv_legacy_0001", "verdict": "pass", "score": 0.82}

    md = render_iteration_md(records, {}, {"name": "老账本"})
    assert "通过" in md and "分数 0.82" in md, md
    assert ".familiar/reviews/it_0001/report.md" in md, "老布局的报告链接照旧按 it_id 拼"
    assert job_store.read_jobs(root) == ([], []), "纯读老账本不该凭空造出检视任务流"

    # 渲染期 Join 有了新结论就以新结论为准（老账本字段只是兜底）
    joined = {"it_0001": {"status": "done", "it_id": "it_0001", "review_id": "rv_new_1",
                          "verdict": "fail", "score": 0.2, "blockers": 1,
                          "files": {"report": ".familiar/reviews/rv_new_1/report.md"}}}
    fresh = render_iteration_md(records, joined, {"name": "老账本"})
    assert "不通过" in fresh and "rv_new_1/report.md" in fresh and "rv_legacy_0001" not in fresh


async def test_legacy_review_dir_layout_still_served(app, tmp_path: Path) -> None:
    """拆分前落在 `.familiar/reviews/<it_id>/` 的结论：老项目不搬迁也能读出来。"""
    on(app, "review", "iteration", "project")
    root, pid = make_project(app, tmp_path / "老检视目录")
    add_ledger_row(root, pid, "it_0001")
    legacy = root / ".familiar" / "reviews" / "it_0001"
    legacy.mkdir(parents=True)
    review = {"review_id": "rv_it_0001", "iteration": "it_0001", "profile": "default_reviewer",
              "verdict": "suspect", "score": 0.5, "findings": [], "scope": {"sessions": [], "ledger_rows": 1},
              "model": {"id": "m_default"}, "created_at": "2026-12-11T10:00:00+08:00"}
    (legacy / "review.json").write_text(json.dumps(review, ensure_ascii=False), encoding="utf-8")
    (legacy / "report.md").write_text("# 老报告\n", encoding="utf-8")

    got = await rpc(app).call("reviews.get", {"project_id": pid, "iteration": "it_0001"})
    assert got["state"] == "done" and got["review"]["verdict"] == "suspect"
    assert got["report_md"].startswith("# 老报告")
    assert job_store.read_jobs(root) == ([], []), "读老目录不写任务流"


def test_job_store_has_no_ledger_write_path() -> None:
    """物理隔离的源码级守门：检视任务流模块不碰账本（没有 append、没有 iterations.jsonl）。"""
    source = Path(job_store.__file__).read_text(encoding="utf-8")
    body = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))
    for banned in ("append_events", "iterations.jsonl", "pam.iteration"):
        assert banned not in body, f"检视任务流里不许出现 {banned}"
    assert "latest_done_by_it" in body
