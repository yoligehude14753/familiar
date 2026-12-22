"""T-120 / T-122：7 阶段采集管线（探针过滤 / 归因 / 敏感闸 / 归档 / 检查点+变更集 / 摘要 / 入账）。

验收口径对齐 §4.2 T-120/T-122：探针会话被过滤、无项目会话 0 入账、归因优先级「显式 > 文件落点」、
敏感闸命中不入账且会话降级 private、`summarizer` 超时降级仍成功入账、账本行能被官方校验器接受、
`ITERATION.md` 能被 `renderer.render_iteration_md` 渲染且带锚点。阶段函数全部单测（依赖注入）。
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest

from pam.group_core.schemas import validate_iteration, validate_iterations_file
from pam.iteration import ledger
from pam.iteration import pipeline as pl
from pam.iteration.pipeline import (
    FLAG_EXTERNAL_UNVERIFIED,
    IngestionPipeline,
    attribute_project,
    deterministic_summary,
    probe_filter,
)
from pam.iteration.renderer import render_iteration_md
from pam.project import service
from pam.store.db import DB
from pam.store.versioned_root import VersionedRoot
from pam.team import store as team_store

NOW = time.time()


# ---------------------------------------------------------------- 夹具


@pytest.fixture()
def db(tmp_path: Path) -> DB:
    d = DB(tmp_path / "pam.db")
    team_store.ensure_schema(d, at=NOW)
    yield d
    d.close()


def make_project(db: DB, where: Path, name: str = "某项目") -> tuple[Path, str]:
    where.mkdir(parents=True, exist_ok=True)
    pid = service.create_project(db, where, name=name, kind="finance", owner_member="mem_zhangsan")
    return where, pid


@pytest.fixture()
def project(tmp_path: Path, db: DB) -> Path:
    root, _pid = make_project(db, tmp_path / "项目A")
    return root


def add_session(db: DB, session_id: str, context: dict | None = None, *, summary: str = "") -> None:
    with db.write() as cx:
        cx.execute(
            "INSERT INTO sessions(session_id,kind,title,context,summary,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
            (session_id, "main", "会话", json.dumps(context or {}), summary, NOW, NOW),
        )


def add_message(db: DB, session_id: str, role: str, content: str = "", *, tool_calls=None, at: float | None = None) -> None:
    with db.write() as cx:
        cx.execute(
            "INSERT INTO messages(message_id,session_id,role,content,tool_calls,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
            (f"{session_id}_{time.time_ns()}", session_id, role, content,
             json.dumps(tool_calls) if tool_calls is not None else None,
             at if at is not None else NOW, at if at is not None else NOW),
        )


def call(name: str, args: dict) -> list[dict]:
    return [{"id": "c1", "function": {"name": name, "arguments": json.dumps(args)}}]


def ledger_rows(root: Path) -> list[dict]:
    path = root / ".familiar" / "iterations.jsonl"
    if not path.exists():
        return []
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def pipeline_for(db: DB, **kw) -> IngestionPipeline:
    kw.setdefault("use_shared_gate", False)
    return IngestionPipeline(db=db, **kw)


# ---------------------------------------------------------------- ① 探针过滤


def test_probe_session_is_filtered(db: DB, project: Path) -> None:
    add_session(db, "sess_probe", {"project_id": "prj_x", "origin_kind": "probe"})
    add_message(db, "sess_probe", "user", "冒烟")
    stage = probe_filter(db, "sess_probe")
    assert stage == {"skip": True, "reason": "probe_session", "origin_kind": "probe"}

    out = asyncio.run(pipeline_for(db).collect("sess_probe", project_root=project))
    assert out["recorded"] is False
    assert out["reason"] == "probe_session"
    assert ledger_rows(project) == [], "探针会话一条都不许进账本"


def test_missing_session_is_skipped(db: DB, project: Path) -> None:
    out = asyncio.run(pipeline_for(db).collect("sess_nope", project_root=project))
    assert out["recorded"] is False
    assert out["reason"] == "session_missing"


def test_normal_session_is_not_filtered(db: DB) -> None:
    add_session(db, "sess_ok", {"project_id": "prj_x"})
    assert probe_filter(db, "sess_ok")["skip"] is False


# ---------------------------------------------------------------- ② 归因


def test_session_without_project_records_nothing(db: DB, tmp_path: Path) -> None:
    add_session(db, "sess_free", {})
    add_message(db, "sess_free", "user", "随便聊聊")
    attr = attribute_project(db, "sess_free", None)
    assert attr["project_id"] is None and attr["source"] == "none"
    out = asyncio.run(pipeline_for(db).collect("sess_free", project_root=None))
    assert out["recorded"] is False and out["reason"] == "no_project"


def test_attribution_explicit_beats_file_drop(db: DB, tmp_path: Path) -> None:
    root_a, pid_a = make_project(db, tmp_path / "项目A")
    root_b, _pid_b = make_project(db, tmp_path / "项目B", name="另一个项目")
    (root_b / "笔记.md").write_text("x", encoding="utf-8")
    add_session(db, "sess_attr", {"project_id": pid_a})
    add_message(db, "sess_attr", "assistant", "", tool_calls=call("file.write", {"path": "笔记.md"}))

    attr = attribute_project(db, "sess_attr", root_b, changed=["笔记.md"])
    assert attr["project_id"] == pid_a, "显式 project_id 永远赢过文件落点"
    assert attr["confidence"] == "high" and attr["source"] == "explicit"
    assert Path(attr["root"]) == root_a


def test_attribution_by_file_drop_is_medium(db: DB, tmp_path: Path) -> None:
    root_b, pid_b = make_project(db, tmp_path / "项目B", name="另一个项目")
    (root_b / "笔记.md").write_text("x", encoding="utf-8")
    add_session(db, "sess_drop", {})
    add_message(db, "sess_drop", "assistant", "", tool_calls=call("file.write", {"path": "笔记.md"}))

    attr = attribute_project(db, "sess_drop", None)
    assert attr["project_id"] == pid_b
    assert attr["confidence"] == "medium" and attr["source"] == "files"
    assert Path(attr["root"]) == root_b


def test_attribution_root_only_is_medium(db: DB, project: Path) -> None:
    add_session(db, "sess_root", {})
    attr = attribute_project(db, "sess_root", project)
    assert attr["source"] == "root" and attr["confidence"] == "medium"
    assert Path(attr["root"]) == project


# ---------------------------------------------------------------- ③ 敏感闸


def test_blocked_session_is_not_recorded_and_visibility_untouched(db: DB, project: Path) -> None:
    """WP-02（REV-03）：敏感闸命中只「拦下不记账」——不再降级成 private，也不再改任何可见性字段。"""
    add_session(db, "sess_secret", {"project_id": "prj_x"})
    add_message(db, "sess_secret", "user", "内网密码是 password=abc123")

    def gate(payload: dict) -> dict:
        return {"blocked": True, "verdict": "block", "receipt": {"rule": "password_assignment"}}

    out = asyncio.run(pipeline_for(db, gate=gate).collect("sess_secret", project_root=project))
    assert out["recorded"] is False and out["reason"] == "sensitive_blocked"
    assert ledger_rows(project) == [], "命中 L1/L2 必须中断入账"

    ctx = json.loads(db.one("SELECT context FROM sessions WHERE session_id='sess_secret'")["context"])
    assert "visibility" not in ctx, "命中敏感闸不再写可见性（私有状态机已下线）"
    assert ctx["project_id"] == "prj_x", "其余字段一个字都不许动"
    assert db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id='sess_secret'")["n"] == 1, "本地会话不删"
    assert db.one("SELECT COUNT(*) AS n FROM audit_events WHERE target='sess_secret'")["n"] == 1


def test_no_gate_means_pass(db: DB, project: Path) -> None:
    add_session(db, "sess_plain", {"project_id": "prj_x"})
    add_message(db, "sess_plain", "user", "把毛利率补上")
    out = asyncio.run(pipeline_for(db, gate=None, use_shared_gate=False).collect("sess_plain", project_root=project))
    assert out["gate"]["blocked"] is False and out["gate"]["source"] == "none"
    assert out["recorded"] is True


def test_shared_gate_module_is_preferred_when_available(db: DB, project: Path) -> None:
    if pl._shared_gate() is None:  # 另一个 Worker 的模块还没落地：这条用例没有对象可测
        pytest.skip("share_sync.sensitive_gate 尚未落地")
    add_session(db, "sess_mod", {"project_id": "prj_x"})
    add_message(db, "sess_mod", "user", "把毛利率补上")
    out = asyncio.run(pipeline_for(db, use_shared_gate=True).collect("sess_mod", project_root=project))
    assert out["gate"]["source"] == "module"


# ---------------------------------------------------------------- ⑥ 摘要降级


async def test_summary_timeout_falls_back_and_still_records(db: DB, project: Path) -> None:
    async def slow(payload: dict) -> str:
        await asyncio.sleep(5)
        return "永远不会到这里"

    add_session(db, "sess_slow", {"project_id": "prj_x"})
    add_message(db, "sess_slow", "user", "写点东西")
    out = await pipeline_for(db, summarize=slow, summary_timeout=0.05).collect("sess_slow", project_root=project)

    assert out["recorded"] is True, "摘要超时绝不阻断入账"
    assert out["summary_info"]["degraded"] is True
    assert out["summary_info"]["reason"] == "timeout"
    assert "改了" in out["summary_info"]["summary"] or out["summary_info"]["summary"]


def test_summary_error_falls_back_to_deterministic_text(db: DB, project: Path) -> None:
    def boom(payload: dict) -> str:
        raise RuntimeError("模型挂了")

    add_session(db, "sess_err", {"project_id": "prj_x"})
    add_message(db, "sess_err", "user", "写点东西")
    out = asyncio.run(pipeline_for(db, summarize=boom).collect("sess_err", project_root=project))
    assert out["recorded"] is True
    assert out["summary_info"]["reason"].startswith("error:")
    assert out["summary_info"]["summary"] == deterministic_summary(out["changes"])


def test_deterministic_summary_wording() -> None:
    assert deterministic_summary([]) == "这一版没有产生文件变更"
    text = deterministic_summary([{"path": f"f{i}.md"} for i in range(5)])
    assert text.startswith("改了 5 个文件")
    assert "等" in text
    assert len(text) <= 200


# ---------------------------------------------------------------- ⑦ 入账


def test_ledger_row_passes_official_schema(db: DB, project: Path) -> None:
    add_session(db, "sess_commit", {"project_id": "prj_x", "member_id": "mem_lisi"})
    add_message(db, "sess_commit", "user", "把毛利率补上")
    out = asyncio.run(pipeline_for(db).collect("sess_commit", project_root=project))
    assert out["recorded"] is True

    rows, bad = validate_iterations_file(project / ".familiar" / "iterations.jsonl")
    assert bad == []
    assert len(rows) == 1
    row = rows[0]
    assert row["it_id"] == "it_0001" and row["version"] == "v0.1" and row["parent"] is None
    assert row["by"] == "mem_lisi"
    assert row["visibility"] == "team" and row["backfilled"] is False
    assert row["checkpoint"]["prompt"] == "把毛利率补上"
    assert row["confidence"] == pytest.approx(0.95)


def test_iteration_md_matches_renderer_and_keeps_anchor(db: DB, project: Path) -> None:
    add_session(db, "sess_md", {"project_id": "prj_x"})
    add_message(db, "sess_md", "user", "把毛利率补上")
    asyncio.run(pipeline_for(db).collect("sess_md", project_root=project))

    events = [json.loads(ln) for ln in (project / ".familiar" / "iterations.jsonl").read_text().splitlines() if ln]
    expected = render_iteration_md(events, service.load_project(project))
    md = (project / ".familiar" / "ITERATION.md").read_text(encoding="utf-8")
    assert md == expected, "MD 必须是账本的纯函数视图（R-02）"
    assert '<a id="it_0001"></a>' in md
    assert "把毛利率补上" in md
    assert (project / "ITERATION.md").exists(), "根目录默认维护指向 .familiar 的软链"


def test_unauthorized_external_action_adds_flag(db: DB, project: Path) -> None:
    add_session(db, "sess_ext", {"project_id": "prj_x"})
    add_message(db, "sess_ext", "user", "补全行业对比")
    add_message(db, "sess_ext", "assistant", "", tool_calls=call("web_search", {"query": "毛利率 行业"}))
    out = asyncio.run(pipeline_for(db).collect("sess_ext", project_root=project))

    actions = out["event"]["checkpoint"]["external_actions"]
    assert actions == [{"kind": "web_search", "count": 1, "queries": ["毛利率 行业"], "authorized": False}]
    assert FLAG_EXTERNAL_UNVERIFIED in out["event"]["flags"]
    md = (project / ".familiar" / "ITERATION.md").read_text(encoding="utf-8")
    assert "未授权" in md, "时间线上要看得见「外部检索（未授权）」"


def test_emit_receives_iteration_recorded(db: DB, project: Path) -> None:
    seen: list[tuple[str, dict]] = []
    add_session(db, "sess_emit", {"project_id": "prj_x"})
    add_message(db, "sess_emit", "user", "写")
    out = asyncio.run(pipeline_for(db, emit=lambda t, p: seen.append((t, p))).collect("sess_emit", project_root=project))
    assert out["committed"]["emitted"] is True
    assert seen[0][0] == "iteration.recorded"
    assert seen[0][1]["it_id"] == out["it_id"]


def test_changes_come_from_versioned_root(db: DB, project: Path) -> None:
    vr = VersionedRoot(project)
    vr.init()
    vr.flush()
    try:
        add_session(db, "sess_vr", {"project_id": "prj_x"})
        (project / "交付物").mkdir()
        (project / "交付物" / "回复.md").write_text("# 回复\n毛利\n", encoding="utf-8")
        add_message(db, "sess_vr", "assistant", "", tool_calls=call("file.write", {"path": "交付物/回复.md"}))
        out = asyncio.run(pipeline_for(db, versioned_root=vr).collect("sess_vr", project_root=project))
    finally:
        vr.close()
    changes = out["changes"]
    assert [c["path"] for c in changes] == ["交付物/回复.md"]
    assert changes[0]["op"] == "add"
    assert changes[0]["bytes"] == len("# 回复\n毛利\n".encode())
    assert (project / ".familiar" / "checkpoints" / "it_0001.json").exists(), "检查点必须落盘"


def test_second_turn_gets_next_version_and_parent(db: DB, project: Path) -> None:
    add_session(db, "sess_1", {"project_id": "prj_x"})
    add_message(db, "sess_1", "user", "第一版")
    first = asyncio.run(pipeline_for(db).collect("sess_1", project_root=project))
    add_session(db, "sess_2", {"project_id": "prj_x"})
    add_message(db, "sess_2", "user", "第二版")
    second = asyncio.run(pipeline_for(db).collect("sess_2", project_root=project))

    assert first["it_id"] == "it_0001" and second["it_id"] == "it_0002"
    assert second["version"] == "v0.2"
    assert second["event"]["parent"] == "it_0001"
    rows, bad = validate_iterations_file(project / ".familiar" / "iterations.jsonl")
    assert bad == [] and len(rows) == 2


def test_archive_and_projection_are_written(db: DB, project: Path) -> None:
    add_session(db, "sess_proj", {"project_id": "prj_x"})
    add_message(db, "sess_proj", "user", "写")
    out = asyncio.run(pipeline_for(db).collect("sess_proj", project_root=project))
    assert Path(project / out["archive"]["path"]).exists()
    assert db.one("SELECT session_id FROM it_sessions WHERE it_id='it_0001'")["session_id"] == "sess_proj"
    assert db.one("SELECT prompt FROM checkpoints WHERE it_id='it_0001'")["prompt"] == "写"
    assert db.one("SELECT summary FROM iterations WHERE it_id='it_0001'")["summary"] == out["event"]["summary"]


# ---------------------------------------------------------------- 事件入口契约


def test_on_turn_completed_never_raises(db: DB, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    add_session(db, "sess_boom", {"project_id": "prj_x"})
    add_message(db, "sess_boom", "user", "写")

    def boom(*args, **kwargs):
        raise RuntimeError("采集管线内部炸了")

    monkeypatch.setattr(pl, "probe_filter", boom)
    out = asyncio.run(pipeline_for(db).on_turn_completed("sess_boom", project_root=project))
    assert out["recorded"] is False and out["reason"] == "error", "R-03：采集出错不许打断对话"


def test_collect_is_idempotent_for_checkpoint_file(db: DB, project: Path) -> None:
    add_session(db, "sess_ck", {"project_id": "prj_x"})
    add_message(db, "sess_ck", "user", "写")
    out = asyncio.run(pipeline_for(db).collect("sess_ck", project_root=project))
    path = project / ".familiar" / "checkpoints" / f"{out['it_id']}.json"
    before = path.read_bytes()
    from pam.iteration.checkpoint import build_checkpoint, save_checkpoint

    save_checkpoint(project, out["it_id"], build_checkpoint({"session_id": "x", "prompt": "换掉"}, root=project))
    assert path.read_bytes() == before, "已生成的检查点不许被原地改"


def test_collect_writes_summary_only_under_limit(db: DB, project: Path) -> None:
    add_session(db, "sess_long", {"project_id": "prj_x"})
    add_message(db, "sess_long", "user", "写")
    out = asyncio.run(pipeline_for(db, summarize=lambda p: "长" * 500).collect("sess_long", project_root=project))
    assert len(out["event"]["summary"]) <= 200
    assert validate_iteration(out["event"])["summary"] == out["event"]["summary"]


# ---------------------------------------------------------------- 版本号（B2）


def test_next_version_uses_max_not_record_count() -> None:
    """版本号按账本里**已有版本号的最大值**递增，不看记录条数（旧实现 = v0.{len+1}，两条记录就敢算 v0.3）。"""
    assert pl.next_version([]) == "v0.1"
    assert pl.next_version([{"version": "v0.1"}]) == "v0.2"
    assert pl.next_version([{"version": "v0.1"}, {"version": "v0.2"}]) == "v0.3"
    # 记录条数与版本号无关：两条记录、最大是 v0.3 → 下一条 v0.4（不是 v0.3）
    assert pl.next_version([{"version": "v0.1"}, {"version": "v0.3"}]) == "v0.4"
    # 认不出来的写法不参与取最大值（手工补记里的怪字符串不该把版本号带偏）
    assert pl.next_version([{"version": "v0.2"}, {"version": "初版"}]) == "v0.3"


def test_next_version_keeps_r_suffix_on_derived_line() -> None:
    """派生线（版本带 -rN）沿用同基版本递增：v0.4-r1 → v0.4-r2（旧实现给 v0.2，倒退且撞基线号）。"""
    assert pl.next_version([{"version": "v0.4-r1"}]) == "v0.4-r2"
    assert pl.next_version([{"version": "v0.4-r1"}, {"version": "v0.4-r2"}]) == "v0.4-r3"


def test_next_version_does_not_go_backwards_on_legacy_derived_ledger() -> None:
    """旧实现已经写坏的派生线账本（v0.4-r1 → v0.2）：下一条要越过 v0.2 落回 v0.4-r2，不退回去。"""
    assert pl.next_version([{"version": "v0.4-r1"}, {"version": "v0.2"}]) == "v0.4-r2"


def test_derived_line_never_reuses_origin_labels() -> None:
    """派生线一路走下去：单调、不撞号，也不进原线的 v<主>.<次> 命名空间（B2 的「硬配两代」根因）。"""
    origin = ["v0.1", "v0.2", "v0.3", "v0.4"]
    rows: list[dict] = [{"version": "v0.4-r1"}]
    seen = ["v0.4-r1"]
    for _ in range(5):
        nxt = pl.next_version(rows)
        assert nxt not in seen, f"{nxt} 和已有版本号撞了"
        assert nxt not in origin, f"{nxt} 撞上原线的版本号：两条不同代际会被硬配成一对"
        rows.append({"version": nxt})
        seen.append(nxt)
    assert seen == ["v0.4-r1", "v0.4-r2", "v0.4-r3", "v0.4-r4", "v0.4-r5", "v0.4-r6"]


def test_collect_on_derived_ledger_keeps_r_suffix(db: DB, project: Path) -> None:
    """真账本：首行是派生基线 v0.4-r1 的项目，第二条迭代记 v0.4-r2（旧实现记成 v0.2）。"""
    ledger.append_events_sync(service.ledger_path(str(project)),
                              [{"op": "add", "it_id": "it_0001", "project_id": "prj_x", "version": "v0.4-r1",
                                "parent": "it_0004", "at": "2026-12-11T09:00:00+08:00", "by": "mem_owner",
                                "session_id": None, "checkpoint": {}, "changes": [],
                                "summary": "从某项目 v0.4 派生重跑", "flags": ["fork"], "visibility": "team"}])
    add_session(db, "sess_fork", {"project_id": "prj_x"})
    add_message(db, "sess_fork", "user", "在新线上改一版")
    out = asyncio.run(pipeline_for(db).collect("sess_fork", project_root=project))
    assert out["it_id"] == "it_0002"
    assert out["version"] == "v0.4-r2", "派生线的版本号要单调递增，不许退回 v0.2"
    assert out["event"]["parent"] == "it_0001"
