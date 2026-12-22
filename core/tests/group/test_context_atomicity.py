# -*- coding: utf-8 -*-
"""FIX-02（Review §2.2「并发数据一致性 P0」）+ WP-02：会话 context 的原子写。

问题（修复前的反例）：`chat.session_store.set_session_context` 是**整体替换**，两路并发各自「先读整份 ctx、
改自己那个键、再整份写回」，必然丢对方的键。现在的口径：
1. `update_session_context` 在 BEGIN IMMEDIATE 里读-合并-写：20 个任务真并发（线程 + Barrier 同时起跑）
   写同一个 sid，谁的键都不许丢；
2. 生产模块 `chat/session_store.py` 里没有夹具灌库函数（AST 扫定义 + 扫全文），它们搬到了 `_seeder.py`；
3. WP-02（REV-03）下线了敏感闸的「自动降级成 private」状态机：`iteration.pipeline` 里**没有**
   `downgrade_private`，也没有任何「写可见性」的副作用；`sessions.context.set_visibility` 这个 RPC 也
   不再登记（调用走 unknown_method，不是 403）；
4. `set_session_context` 的**整体替换**语义没变（老调用方行为不变），`update_session_context` 的合并语义
   （浅合并 / 嵌套 dict 整体替换 / None 写成 null）与文档一致。

跑：cd core && PYTHONPATH=src .venv/bin/python -m pytest tests/group/test_context_atomicity.py -q
"""
from __future__ import annotations

import ast
import json
import threading
from pathlib import Path

import pytest

from pam.chat import session_store
from pam.iteration import pipeline
from pam.project import service as project_service
from pam.team import store as team_store

try:  # 同目录夹具（pytest 把 tests/ 放进 sys.path，`group.*` 也能 import）
    from ._seeder import seed_message_row, seed_session_row
except ImportError:  # pragma: no cover - 直跑单文件时
    from _seeder import seed_message_row, seed_session_row

REPO = Path(__file__).resolve().parents[3]
SESSION_STORE_PATH = REPO / "core/src/pam/chat/session_store.py"
PIPELINE_PATH = REPO / "core/src/pam/iteration/pipeline.py"
try:  # 模块级别名：用例体里直接 `seeder=_seeder`
    import _seeder  # type: ignore  # noqa: E402
except ImportError:  # pragma: no cover - 以包方式导入时走这条
    from . import _seeder  # type: ignore  # noqa: E402

SEEDER_PATH = Path(__file__).resolve().parent / "_seeder.py"
SID = "sess_fix02"


# ---------------------------------------------------------------- 夹具小工具


def seed(app, sid: str, context: dict, **kw) -> None:
    """灌一行会话（走测试夹具的 seeder，不再从生产模块 import）。"""
    with app.db.write() as c:
        seed_session_row(c, sid, context=context, **kw)


def context_of(app, sid: str) -> dict:
    row = app.db.one("SELECT context FROM sessions WHERE session_id=?", (sid,))
    assert row is not None, f"会话 {sid} 不见了"
    return json.loads(row["context"])


def run_concurrently(workers: list, timeout: float = 60.0) -> None:
    """真并发：所有线程在 Barrier 上对齐后同时冲同一个会话（不是串行跑一遍假装并发）。

    线程里的异常先收起来，回到主线程再断言（否则 pytest 看不到、测试会「静默通过」）。
    """
    barrier = threading.Barrier(len(workers))
    errors: list[str] = []

    def wrap(fn):
        def inner() -> None:
            try:
                barrier.wait(timeout=timeout)
                fn()
            except BaseException as exc:  # noqa: BLE001 - 线程里的任何异常都要带回主线程
                errors.append(f"{threading.current_thread().name}: {type(exc).__name__}: {exc}")
        return inner

    threads = [threading.Thread(target=wrap(fn), name=f"ctx-{i:02d}") for i, fn in enumerate(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout)
    assert [t.name for t in threads if t.is_alive()] == [], "并发任务没跑完（库锁被谁占死了？）"
    assert errors == [], f"并发写 context 报错：{errors}"


def project_with_root(app, root: Path, pid: str = "prj_fix02") -> str:
    """建一个真项目行（归档 / 归属那几条派生链要按 context.project_id 查 root）。"""
    root.mkdir(parents=True, exist_ok=True)
    team_store.ensure_schema(app.db)
    return project_service.create_project(app.db, root, name="并发一致性项目", kind="finance",
                                          owner_member="mem_owner", team_id="tm_fix02")


# ---------------------------------------------------------------- 1. 并发不丢键


def test_concurrent_context_updates_never_lose_a_key(app):
    """20 个任务真并发：10 路写 visibility、10 路写 iteration/note，结束后一个字段都不许丢。"""
    seed(app, SID, {"project_id": "prj_fix02", "member_id": "mem_owner",
                    "visibility": "team", "origin_kind": "chat"})

    workers: list = []
    for i in range(20):
        if i % 2 == 0:  # 10 路：只改 visibility（脱敏标记，合并写）
            workers.append(lambda: session_store.update_session_context(app.db, SID, {"visibility": "redacted"}))
        else:  # 10 路：迭代归属那条路（改自己的两个键）
            workers.append(lambda i=i: session_store.update_session_context(
                app.db, SID, {"iteration": f"it_{i:02d}", "note": i}))
    run_concurrently(workers)

    ctx = context_of(app, SID)
    # 10 路 visibility 之后，10 路「别的键」谁都不许把它抹回 team
    assert ctx["visibility"] == "redacted", f"visibility 被覆盖了：{ctx}"
    # 另一路的键也不许丢（哪一路最后写都行，但字段必须在，且 iteration 与 note 是同一次写进去的一对）
    assert ctx["iteration"] in {f"it_{i:02d}" for i in range(1, 20, 2)}, ctx
    assert ctx["note"] == int(str(ctx["iteration"])[3:]), f"成对写的 iteration/note 被拆开了：{ctx}"
    # 灌进去的既有键一个都不许少
    assert ctx["project_id"] == "prj_fix02" and ctx["member_id"] == "mem_owner" and ctx["origin_kind"] == "chat", ctx


def test_concurrent_distinct_key_writes_all_survive(app):
    """更硬的一条：20 路各写各的**独有键**，20 个键必须全在（整体替换在这里会只剩最后一个）。"""
    seed(app, SID, {"visibility": "team"})
    run_concurrently([lambda i=i: session_store.update_session_context(app.db, SID, {f"slot_{i:02d}": i})
                      for i in range(20)])

    ctx = context_of(app, SID)
    assert {k for k in ctx if k.startswith("slot_")} == {f"slot_{i:02d}" for i in range(20)}, \
        f"并发写丢了键：{sorted(ctx)}"
    assert all(ctx[f"slot_{i:02d}"] == i for i in range(20))
    assert ctx["visibility"] == "team"  # 谁都没把别人的键写丢，也没人碰 visibility


# ---------------------------------------------------------------- 2. 灌库函数在生产模块里绝迹


def test_no_seeder_functions_in_production_session_store():
    """AST 扫 `chat/session_store.py`：不许再定义灌库函数；整个模块里连名字都不许出现。"""
    src = SESSION_STORE_PATH.read_text(encoding="utf-8")
    tree = ast.parse(src)
    defined = {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    assert "seed_session_row" not in defined
    assert "seed_message_row" not in defined
    # 名字整个模块里都不许再出现（半截的 re-export / 注释引用也算没搬干净）
    assert "seed_session_row" not in src and "seed_message_row" not in src
    # 搬走了，不是删了：原子入口在，夹具函数在 _seeder.py
    assert "update_session_context" in defined and "set_session_context" in defined
    moved = {n.name for n in ast.parse(SEEDER_PATH.read_text(encoding="utf-8")).body if isinstance(n, ast.FunctionDef)}
    assert {"seed_session_row", "seed_message_row"} <= moved


def test_fixture_io_seed_matches_test_seeder(tmp_path):
    """夹具侧内联的那份 SQL 与 `_seeder.py` 必须逐列相等（两份漂了这条会红）。"""
    from pam.group_core import fixture_io as io

    session = {"session_id": "sess_pin_a", "summary": "摘要：把底稿整理好", "visibility": "redacted",
               "meta": {"kind": "main", "title": "钉住 SQL", "started_at": 100.0, "ended_at": 120.0,
                        "owner": "mem_owner", "origin_kind": "chat", "parent_id": "ses_parent"},
               "records": [{"t": "msg", "seq": 1, "at": 101.0, "role": "user", "text": "报价单底价 42 万"},
                           {"t": "tool", "seq": 2, "at": 102.0, "name": "file.read", "args": {"path": "底稿/data.csv"}},
                           {"t": "msg", "seq": 3, "at": 103.0, "role": "assistant", "text": "读到了，底价 42 万"},
                           {"t": "unknown", "seq": 4}]}  # 不是 msg/tool 的行两条路径都不灌
    db = io.open_db(tmp_path, db_path=tmp_path / "pin.db")
    try:
        # A 路：group_core.fixture_io.seed_db（Golden Case / eval/team 走这条）
        io.seed_db(db, [session], project_id_value="prj_pin", seeder=_seeder)
        # B 路：测试夹具 _seeder.py（同一份语义，手工给等价的参数）
        with db.write() as c:
            seed_session_row(c, "sess_pin_b", kind="main", title="钉住 SQL", parent_id="ses_parent",
                             context={"project_id": "prj_pin", "member_id": "mem_owner",
                                      "visibility": "redacted", "origin_kind": "chat"},
                             summary="摘要：把底稿整理好", created_at=100.0, updated_at=120.0)
            seed_message_row(c, "sess_pin_b_m001", "sess_pin_b", role="user", content="报价单底价 42 万",
                             created_at=101.0)
            seed_message_row(c, "sess_pin_b_m002", "sess_pin_b", role="tool", content="",
                             tool_calls=[{"name": "file.read", "args": {"path": "底稿/data.csv"}}],
                             name="file.read", created_at=102.0)
            seed_message_row(c, "sess_pin_b_m003", "sess_pin_b", role="assistant", content="读到了，底价 42 万",
                             created_at=103.0)

        def rows(table: str, sid: str, order: str) -> list[dict]:
            out = []
            for row in db.all(f"SELECT * FROM {table} WHERE session_id=? ORDER BY {order}", (sid,)):
                row = dict(row)
                if "context" in row:
                    row["context"] = json.loads(row["context"] or "{}")  # 只比结构，不比 JSON 文本的键序
                out.append({k: (v.replace(sid, "{sid}") if isinstance(v, str) else v) for k, v in row.items()})
            return out

        assert rows("sessions", "sess_pin_a", "session_id") == rows("sessions", "sess_pin_b", "session_id")
        a = rows("messages", "sess_pin_a", "created_at, message_id")
        b = rows("messages", "sess_pin_b", "created_at, message_id")
        assert len(a) == len(b) == 3
        assert a == b
    finally:
        io.close_db(db)


# ---------------------------------------------------------------- 3. 下线证据：降级状态机与 set_visibility RPC


def test_pipeline_has_no_private_downgrade_state_machine():
    """WP-02（REV-03）：`downgrade_private` / 私有可见性副作用在 pipeline 里彻底消失（不是加个 if 关掉）。"""
    src = PIPELINE_PATH.read_text(encoding="utf-8")
    assert "downgrade_private" not in src
    assert "set_session_visibility" not in src  # 改可见性那条派生链没人再调
    tree = ast.parse(src)
    defined = {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    assert "downgrade_private" not in defined and "_sync_archive_visibility" not in defined
    # 敏感闸命中仍然是「拦下不记账」，理由是 sensitive_blocked（没有降级这件事了）
    assert "sensitive_blocked" in src
    assert not hasattr(pipeline, "downgrade_private")


def test_sensitive_gate_block_records_nothing_and_writes_no_visibility(app):
    """敏感闸命中：不记账、不写可见性状态（以前会降级成 private）。"""
    seed(app, SID, {"project_id": "prj_fix02", "member_id": "mem_owner", "visibility": "team"})
    out = pipeline.run_gate({"files": [{"path": "底稿/身份证.txt", "text": "110101199001011234"}]},
                            gate=lambda payload: {"blocked": True, "verdict": "block"},
                            use_shared_gate=False)
    assert out["blocked"] is True and out["source"] == "callback"
    ctx = context_of(app, SID)
    assert ctx["visibility"] == "team", "敏感闸不许再改会话可见性"


async def test_set_visibility_rpc_is_not_registered(app):
    """`sessions.context.set_visibility` 从 RPC 表里移除：调用返回 unknown_method（不是 403/denied）。"""
    from pam.entry.rpc import Rpc
    from pam.base.rpc_base import RpcError

    for mid in ("iteration", "project", "team", "share_sync"):
        app.modules.set(mid, True)
    team_store.ensure_schema(app.db)
    with pytest.raises(RpcError) as e:
        await Rpc(app, background=lambda c: None).call(
            "sessions.context.set_visibility", {"session_id": SID, "visibility": "redacted"})
    assert e.value.code in ("unknown_method", "method_not_found")


# ---------------------------------------------------------------- 4. 两个入口的语义（回归）


def test_set_session_context_still_replaces_whole_dict(app):
    """老入口的行为没变：整份替换（ctx 里没写的键会被抹掉），返回改到的行数，会话不在返回 0。"""
    seed(app, SID, {"visibility": "team", "iteration": "it_0009", "keep": "x"})

    assert session_store.set_session_context(app.db, SID, {"visibility": "redacted"}) == 1

    assert context_of(app, SID) == {"visibility": "redacted"}  # 整体替换：iteration / keep 都没了
    assert session_store.set_session_context(app.db, "sess_fix02_nope", {"visibility": "redacted"}) == 0


def test_update_session_context_merge_semantics(app):
    """合并语义照文档：浅合并、嵌套 dict 整体替换、None 写成 null（不删键）、返回完整字典、会话不在抛 KeyError。"""
    seed(app, SID, {"visibility": "team", "project_id": "prj_fix02", "meta": {"a": 1, "b": 2}})

    merged = session_store.update_session_context(
        app.db, SID, {"visibility": "redacted", "project_id": None, "meta": {"a": 9}})

    assert merged == {"visibility": "redacted", "project_id": None, "meta": {"a": 9}}  # meta 整体替换，不深合并
    assert "project_id" in merged, "None 是写 null，不是删键"
    assert context_of(app, SID) == merged, "返回的字典必须就是库里落下的那份"

    with pytest.raises(KeyError):
        session_store.update_session_context(app.db, "sess_fix02_nope", {"visibility": "redacted"})
    with pytest.raises(TypeError):
        session_store.update_session_context(app.db, SID, ["visibility"])  # 传 list 是调用方写错，当场抛
