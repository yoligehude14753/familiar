# 块4（C4-02 / C4-04 / C4-05 / C4-06 / C4-08 / C4-11 / C4-12 / C4-13 / C4-14 / C4-15 / X2-06）：
# 遗忘 / 删除的单一《数据面清册》（store/tables.py 的 FACE + FILE_SURFACES）、按 ID 级联、
# 遗忘与数据操作共用的 DataLifecycleLock、不可逆墓碑 + 强读过滤 + 持久补偿队列、独立只追加的 data_audit_log。
# 跑：core/.venv/bin/python -m pytest -o addopts="" core/tests/test_b4_forget_inventory.py -q
from __future__ import annotations

import asyncio
import json
import threading

import pytest

from pam.base.rpc_base import RpcError
from pam.mem import forget_block, forget_run
from pam.store import tables as tb
from rpc_util import fns

TERM = "阿杰"


def _seed(app, term: str = TERM) -> str:
    """一句话写进清册里的几个面：记忆文件、条目、结论、纠正规则、会话标题、索引。返回那个会话号。"""
    app.ws.write("MEMORY.md", f"# MEMORY\n\n- 前任叫{term}\n- 喜欢美式咖啡\n")
    src = app.session_store.add_message("main", "user", f"我前任叫{term}")
    sid = app.session_store.new_session("side", title=f"和{term}的事", context={"origin_kind": "test"})
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at,source_message_id)"
                  " VALUES('clm_b4','fact',?,'x','','kept','r',1,?)", (f"用户的前任叫{term}", src))
        c.execute("INSERT INTO memory_items(item_id, text, source, created_at, source_ref) VALUES('item_b4', ?, 'x', 2, '')",
                  (f"前任叫{term}",))
        # 纠正规则里一个字都不含那件事：只有按 claim_id 级联才清得到
        c.execute("INSERT INTO memory_corrections(rule_id, origin, topic, text, claim_id, action, created_at)"
                  " VALUES('cor_b4','x','', '那个人不要再提', 'clm_b4', 'replace', 3)")
    app.memory.reindex()
    return sid


def _n(db, sql: str, args=()) -> int:
    return db.one(sql, args)["n"]


def _fts_has(db, needle: str) -> list:
    return [r for r in db.all("SELECT ref, text FROM memory_fts") if needle in (r["text"] or "")]


# ---------------------------------------------------------------- 1) 遗忘后立刻零命中
def test_forget_leaves_no_hit_on_any_visible_face(app):
    sid = _seed(app)
    assert app.memory.search_many([TERM])  # 忘之前搜得到
    out = app.forget.execute([TERM])
    assert out["verified_clean"] is True and out["deleted"] > 0 and not out["residue"]
    assert app.memory.search_many([TERM]) == []
    assert app.memory.search(TERM) == []  # 源也被清干净了：不是只靠出口围栏挡
    assert _fts_has(app.db, TERM) == []
    # 会话标题 / 摘要这一面（以前 plan 报的、删的、核验的都漏了它）
    assert TERM not in (app.db.one("SELECT title FROM sessions WHERE session_id=?", (sid,))["title"] or "")


# ---------------------------------------------------------------- 2) 清册是唯一口径
def test_inventory_is_declared_once_and_shared(app):
    inv = tb.inventory_digest()
    plan = app.forget.plan([TERM], "main")
    rec = json.loads(app.db.kv_get("forget.plan:" + plan["plan_id"]))
    snap = app.forget.snapshot([TERM])
    assert rec["inventory"] == snap["inventory"] == inv
    stored = json.loads(app.db.kv_get("forget.snap:" + snap["terms_key"]))
    assert stored["digest"] == rec["snapshot"]["digest"]  # 计划给用户看的那一份 === 执行时用的那一份
    # 存原文的用户数据表都得在清册里写明类别和处置（新表漏了这里就红）
    missing = [n for n, t in tb.all_tables().items()
               if t.text_cols and t.data in ("user", "privacy") and not (t.user_visible and t.mode in tb.FORGET_MODES)]
    assert not missing, f"这些表存原文却没进清册：{missing}"
    # 块4 补齐的四张：sessions 的标题 / 摘要、goals、tasks、memory_corrections 的级联列
    assert "title" in tb.face_of("sessions").text_cols and tb.face_of("sessions").user_category == "chats"
    assert tb.face_of("goals").mode == "keep" and tb.face_of("tasks").mode == "keep"
    assert tb.face_of("memory_corrections").fk_cascade_col == "claim_id"
    # 文件面也只声明一次（MEMORY.md / USER.md / 人设 / 日记 / 人物页 / 相处总结 / 承诺）
    cats = {s.user_category for s in tb.file_surfaces()}
    assert {"memory", "profile", "persona", "diary", "people", "alignment", "promises"} <= cats


def test_plan_counts_match_what_confirm_deletes(app):
    _seed(app)
    plan = app.forget.plan([TERM], "main")
    rec = json.loads(app.db.kv_get("forget.plan:" + plan["plan_id"]))
    memory = next(c["count"] for c in plan["categories"] if c["category"] == app.forget.label("memory"))
    # 长期记忆这一格 = MEMORY.md 命中行 + 快照点名的条目 + 结论
    assert memory == 1 + len(rec["snapshot"]["items"]) + len(rec["snapshot"]["claims"])
    out = app.forget.execute([TERM], snap=rec["snapshot"])
    assert out["verified_clean"] is True


# ---------------------------------------------------------------- 3) 按 ID 级联
def test_corrections_follow_the_claim_id(app):
    _seed(app)
    app.forget.execute([TERM])
    cor = app.db.one("SELECT text, claim_id FROM memory_corrections WHERE rule_id='cor_b4'")
    assert (cor["text"] or "") == "" and cor["claim_id"] == "clm_b4"  # 正文清空、行留着（它的正文不含那件事，只有 ID 级联清得到）


# ---------------------------------------------------------------- 4) 墓碑 / 补偿队列
def test_file_write_failure_is_not_reported_as_success(app, monkeypatch):
    from pam.mem import memory_commit as mc

    _seed(app)
    real = mc.commit
    state = {"fail": True}

    def flaky(a, change):
        if state["fail"]:
            class _Refused:
                ok = False
                outcome = "write_refused"

            return _Refused()
        return real(a, change)

    monkeypatch.setattr(mc, "commit", flaky)
    out = app.forget.execute([TERM])
    assert out["verified_clean"] is False  # 写不进去就不是「忘掉了」，也不许返回 0 假装成功
    assert "MEMORY.md" in out["residue"]
    jobs = forget_run.compensations(app.db)
    assert [j["kind"] for j in jobs] == ["file"] and jobs[0]["target"] == "MEMORY.md"
    assert "阿杰" not in json.dumps(jobs[0]["payload"])  # 队列只记行号和摘要哈希，不存原文
    # 源还脏的时候 reindex：墓碑回放 + 出口围栏，检索面仍然零命中
    app.memory.reindex()
    assert app.memory.search_many([TERM]) == []
    # 写入恢复后补偿队列把文件清掉，源干净了：再 reindex 也不会复活
    state["fail"] = False
    forget_run.drain(app, forget=app.forget)
    assert forget_run.compensations(app.db) == []
    app.memory.reindex()
    assert app.memory.search(TERM) == [] and app.memory.search_many([TERM]) == []


def test_single_char_terms_are_rejected_at_write(app):
    with pytest.raises(ValueError):
        with app.db.write() as c:
            forget_block.add(c, ["我"], label="x")
    assert _n(app.db, "SELECT COUNT(*) AS n FROM forget_block WHERE term='我'") == 0
    forget_run.ready(app.db)
    with app.db.write() as c:
        assert forget_run.tombstone(c, ["我", "的"]) == 0  # 单字不进墓碑：挡不住任何东西
    assert _n(app.db, "SELECT COUNT(*) AS n FROM forget_tombstones") == 0


# ---------------------------------------------------------------- 5) 恢复旧备份不复活
def test_restoring_an_old_backup_does_not_revive(app, tmp_path):
    from pam.datalife import data_controls as dc

    _seed(app)
    old = tmp_path / "old.zip"
    dc.build_archive(app, old)  # 忘掉之前的包（包里还带着那件事）
    assert app.forget.execute([TERM])["verified_clean"] is True
    app.forget.block([TERM])
    dc.apply_archive(app, old, finish=True)
    assert TERM not in app.ws.read("MEMORY.md") and "美式咖啡" in app.ws.read("MEMORY.md")
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id='clm_b4'")["status"] == "forgotten"
    assert _fts_has(app.db, TERM) == []
    assert app.memory.search_many([TERM]) == []


# ---------------------------------------------------------------- 6) 并发：恢复与遗忘串行
async def test_restore_and_forget_are_serialised(app):
    from pam.datalife import data_operations as ops

    _seed(app)
    order: list[str] = []
    running = threading.Event()
    release = threading.Event()

    async def body(op):
        order.append("op-in")
        running.set()
        await asyncio.get_running_loop().run_in_executor(None, release.wait, 5)
        order.append("op-out")
        return {}

    op = ops.DataOperation(app, "backup", body=body, resources=(), journalised=False)
    op.start()
    assert await asyncio.get_running_loop().run_in_executor(None, running.wait, 5)  # 数据操作已经拿到锁

    def forget_job():
        order.append("forget-enter")
        app.forget.execute([TERM])
        order.append("forget-done")

    t = threading.Thread(target=forget_job, name="b4-forget")
    t.start()
    for _ in range(100):  # 给它一点时间真去抢锁
        if order[1:] == ["forget-enter"]:
            break
        await asyncio.sleep(0.01)
    assert order == ["op-in", "forget-enter"], f"遗忘没等锁就动手了：{order}"
    assert forget_run.DATA_LIFECYCLE.waits >= 1  # 真等过，不是碰巧先后
    release.set()
    await op.wait()
    await asyncio.get_running_loop().run_in_executor(None, t.join, 10)
    assert order == ["op-in", "forget-enter", "op-out", "forget-done"]


# ---------------------------------------------------------------- 7) halt 失败一条不删
async def test_halt_failure_deletes_no_session(app, monkeypatch):
    from pam.chat import sessions as sessions_mod
    from pam.datalife import cascade

    sid = app.session_store.new_session("side", title="留着", parent_id="main", context={"origin_kind": "test"})
    app.session_store.add_message(sid, "user", "还有话在里面")

    async def never(app_, sids, timeout_s=None):
        return False

    monkeypatch.setattr(cascade, "halt", never)
    delete = fns(sessions_mod.routes(app))["session.delete"]
    with pytest.raises(RpcError) as e:
        await delete({"session_id": sid}, None)
    assert e.value.code == "busy", (e.value.code, str(e.value))
    assert app.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (sid,))
    assert app.db.all("SELECT message_id FROM messages WHERE session_id=?", (sid,))

    async def fine(app_, sids, timeout_s=None):
        return True

    monkeypatch.setattr(cascade, "halt", fine)
    await delete({"session_id": sid}, None)  # 停稳了才删
    assert not app.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (sid,))


def test_task_delete_aborts_while_its_run_is_busy(app, monkeypatch):
    from pam.store.db import now

    with app.db.write() as c:
        c.execute("INSERT INTO tasks(job_id, title, kind, prompt, schedule_key, enabled, created_at, updated_at)"
                  " VALUES('job_b4','x','agent','y','k',1,?,?)", (now(), now()))
    sid = app.session_store.new_session("task", title="跑着的", parent_id="job_b4", context={"origin_kind": "test"})
    real = app.agent.busy
    monkeypatch.setattr(app.agent, "busy", lambda s: s == sid)
    with pytest.raises(TimeoutError):  # halt 没成功（回合还在跑）：严格中止，任务和会话一条不删
        app.tasks.delete("job_b4")
    assert app.db.one("SELECT 1 AS x FROM tasks WHERE job_id='job_b4'")
    assert app.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (sid,))
    monkeypatch.setattr(app.agent, "busy", real)  # 停稳了：照常删
    assert app.tasks.delete("job_b4") is True
    assert not app.db.one("SELECT 1 AS x FROM tasks WHERE job_id='job_b4'")
    assert not app.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (sid,))


# ---------------------------------------------------------------- 8) 只追加审计
def test_audit_log_is_append_only(app):
    _seed(app)
    app.forget.execute([TERM])
    n = _n(app.db, "SELECT COUNT(*) AS n FROM data_audit_log")
    assert n > 0 and forget_run.verify_audit(app.db)[0]
    # 遗忘清册里它是 keep：跑一整遍也点不到它，条数只增
    reports = forget_run.run(app, forget_run.make_scope(app, [TERM]))
    assert "data_audit_log" not in {r.name for r in reports}
    assert _n(app.db, "SELECT COUNT(*) AS n FROM data_audit_log") >= n
    # 覆盖被触发器挡住
    with pytest.raises(Exception):
        with app.db.write() as c:
            c.execute("UPDATE data_audit_log SET items=999")
    assert _n(app.db, "SELECT COUNT(*) AS n FROM data_audit_log") == n + len([r for r in reports if r.total])
    # 删掉一行：链断了（只追加是看得见的，不是靠谁自觉）
    with app.db.write() as c:
        c.execute("DELETE FROM data_audit_log WHERE rowid=(SELECT MAX(rowid) FROM data_audit_log)")
    ok, op = forget_run.verify_audit(app.db)
    assert not ok and op


def test_reset_keeps_the_audit_log(app):
    from pam.datalife import data_controls as dc

    _seed(app)
    app.forget.execute([TERM])
    n = _n(app.db, "SELECT COUNT(*) AS n FROM data_audit_log")
    dc.wipe(app, finish=True)  # 重置：用户自己的数据清空，审计留着
    assert _n(app.db, "SELECT COUNT(*) AS n FROM data_audit_log") >= n
