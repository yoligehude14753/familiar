# 审阅反例（记忆域 6 项）：每条照审查给的最小复现写，修之前必红。
#   1 提交只先登记 MEMORY、库改完才申请 WORKSPACE → 维护方关两道门时「库 after、正文 before」
#   2 拆分：原页没写回去仍清掉合并记录 → 拆分「成功」但人物页没了
#   3 _recover_one 报 unfinished 仍删意图与标记 → 第二次恢复只剩 0
#   4 bots：提交被拒仍建会话与 bots 行（改名路径同样）→ 元数据与正文不一致
#   5 discard_stuck：日记提交被拒仍报「删了 N 条」
#   6 relationships：拒写分支用没定义的 log（NameError），且拒写被当成成功推进水位
# 跑：cd core && ./.venv/bin/python -m pytest tests/test_review_mem.py -q
from __future__ import annotations

import json
import logging
import time

import pytest

from conftest import finish, modules_on, step_of
from pam.base.rpc_base import RpcError
from pam.mem import memory_commit as mc
from pam.mem import people_graph as pg
from pam.mem import relationships as rel
from pam.mem.memory_source import discard_stuck
from pam.store import admission
from test_memory_infer import add_claim

_mods = modules_on("relationships")

MD = "# MEMORY\n\n## 近况\n\n## 偏好\n\n## 长期事实\n- 住在上海\n\n## 进行中\n\n## 边界\n"
PASS = finish(verdicts=[{"reading": "evidence_grounded", "verdict": "pass"}, {"reading": "preservation", "verdict": "pass"}])


def add(app, cid, text, *, status="accepted", kind="fact") -> None:
    t = time.time()
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,created_at,target,origin,confidence,hypothesis,explicit,first_seen)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (cid, kind, text, "x", "", status, t, "memory", "chat", 0.8, 0, 0, t))


def status(app, cid) -> str:
    return app.db.one("SELECT status FROM memory_claims WHERE claim_id=?", (cid,))["status"]


def journal(app) -> list:
    d = app.cfg.data_dir / mc.JOURNAL_DIR
    return sorted(d.glob("*.json")) if d.exists() else []


def person(app, slug, name, *, nick="", rank=1, summary="") -> None:
    app.ws.write(f"memory/people/{slug}.md",
                 f"---\ndisplay_name: {name}\n" + (f"nickname: {nick}\n" if nick else "")
                 + f"summary: {summary or name}\nrank: {rank}\nupdated: 2026-01-01\n---\n# {name}\n\n## Facts\n")


# ---------- 1 ----------
def test_commit_takes_both_doors_before_any_side_effect(app):
    """维护方只关了工作区那道门：这一笔要改正文又要改派生，必须在动数据库之前整体拒掉。
    修复前它先只拿记忆门、提交了 claim 派生，走到 ws.write 才撞上维护门 → 返回「拒写」但库已是 after、正文还是 before。"""
    app.ws.write("MEMORY.md", MD)
    add(app, "c1", "住在上海", status="kept")
    admission.GATE.acquire((admission.WORKSPACE,), "dop_review")
    try:
        res = mc.commit(app, mc.Change(why="two doors", files=[mc.FileIntent("MEMORY.md", after=MD + "- 新的一行\n")],
                                       derive=lambda cx, _sec: cx.execute("UPDATE memory_claims SET status='superseded' WHERE claim_id='c1'")))
    finally:
        admission.GATE.release((admission.WORKSPACE,), "dop_review")
    assert not res.ok and res.outcome == "replaced" and res.detail.get("resource") == admission.WORKSPACE
    assert app.ws.read("MEMORY.md") == MD  # 正文一个字节没落
    assert status(app, "c1") == "kept"  # 派生也没提交：不会出现「库 after、正文 before」
    assert journal(app) == []  # 连持久意图都没落下：副作用为零


# ---------- 2 ----------
def test_split_keeps_the_merged_record_when_the_original_page_cannot_be_written(app, monkeypatch):
    """拆开的头一步就是把并掉的那页写回去。这一步被拒（数据正在替换 / 页刚被改过）时不能清合并记录：
    修复前它照样往下走，把 people_same 的 page / extra 清空，拆分「成功」而那页永远回不来。"""
    rs = app.relationships
    person(app, "zhou-qing", "周晴")
    person(app, "qing-work", "晴晴（工作）")
    pg.merge_pages(rs, "qing-work", "zhou-qing")
    row = app.db.one("SELECT * FROM people_same WHERE state='merged'")
    assert row and row["page"] and not rs.page_text("person", "qing-work")

    monkeypatch.setattr(mc, "save", lambda *a, **k: mc.Result(False, "replaced", detail={"why": "split back"}))
    with pytest.raises(RpcError) as ei:
        pg.split_pages(rs, row["pair_id"])
    assert ei.value.code == "conflict"

    kept = app.db.one("SELECT * FROM people_same WHERE pair_id=?", (row["pair_id"],))
    assert kept["state"] == "merged" and kept["page"] == row["page"] and kept["extra"] == row["extra"]  # 清掉记录 = 原页再也回不来
    assert not rs.page_text("person", "qing-work")  # 没写回去就是没写回去，不假装拆成了


# ---------- 3 ----------
def test_unfinished_recovery_keeps_the_material_for_the_next_run(app, monkeypatch):
    """没恢复完的那一笔（文件既不是前像也不是后像）：意图和标记都要留着。
    修复前照样删掉，第二次启动只剩 {..., unfinished: 0}——恢复材料没了，谁也说不清那笔去哪了。"""
    app.ws.write("MEMORY.md", MD)
    real = app.ws.write

    def boom(r, text, commit_msg=None):
        if r == "MEMORY.md" and "崩溃那一行" in text:
            raise OSError("模拟写到一半进程没了")
        return real(r, text, commit_msg)

    monkeypatch.setattr(app.ws, "write", boom)
    with pytest.raises(OSError):
        mc.commit(app, mc.Change(why="crash unfinished", files=[mc.FileIntent("MEMORY.md", after=MD + "- 崩溃那一行\n")]))
    monkeypatch.setattr(app.ws, "write", real)
    app.ws.write("MEMORY.md", MD + "- 外部编辑器写进来的\n")

    assert mc.recover(app)["unfinished"] == 1
    [p] = journal(app)
    op_id = json.loads(p.read_text(encoding="utf-8"))["op_id"]
    assert p.exists()  # 恢复材料留着
    assert app.db.commit_marker_get(op_id)  # 「派生已提交」这个标记也是材料，一起留着

    assert mc.recover(app) == {"completed": 0, "discarded": 0, "unfinished": 1}  # 第二次启动仍如实报未恢复，不是 0
    assert p.exists() and app.db.commit_marker_get(op_id)


# ---------- 4 ----------
def test_bot_create_leaves_no_metadata_when_the_persona_files_are_not_written(app, monkeypatch):
    """人设文件没落盘（提交被拒）：不建会话、不写 bots 行。
    修复前它不检查 mc.commit 的结果，照样建会话 + 写 bots 记录，库里有一个没有正文的 Bot。"""
    monkeypatch.setattr(mc, "commit", lambda *a, **k: mc.Result(False, "replaced", detail={"why": "bots create"}))
    with pytest.raises(RpcError) as ei:
        app.bots.create("小助手")
    assert ei.value.code == "busy"
    assert not app.db.one("SELECT 1 AS x FROM bots WHERE name='小助手'")
    assert not app.db.all("SELECT 1 FROM sessions WHERE json_extract(context,'$.bot_id') IS NOT NULL")
    assert not app.ws.path("bots").glob("*/IDENTITY.md") if app.ws.path("bots").exists() else True


def test_bot_rename_writes_the_identity_before_the_metadata(app, monkeypatch):
    """改名：先写 IDENTITY.md，写不下去整笔不落。修复前先改 bots.name、再写页且不看结果，
    页没写成时库里的名字和页里的名字分家（拼提示读的是页，界面读的是库）。"""
    b = app.bots.create("小助手")
    monkeypatch.setattr(mc, "commit", lambda *a, **k: mc.Result(False, "replaced", detail={"why": "bots identity"}))
    with pytest.raises(RpcError) as ei:
        app.bots.update(b["bot_id"], name="新名字")
    assert ei.value.code == "busy"
    assert app.bots.get(b["bot_id"])["name"] == "小助手"  # 库里还是旧名字
    assert "名字：小助手" in app.ws.read(f"bots/{b['bot_id']}/IDENTITY.md")  # 页里也是旧名字：两边一致
    assert app.session_store.session(b["session_id"])["title"] == "小助手"


# ---------- 5 ----------
MINE = "- 他在 demo-shop 项目里把结账页做成一步"


def test_discard_stuck_does_not_report_diary_lines_it_did_not_remove(app, monkeypatch):
    """日记行那一笔提交被拒：diary_removed 只能是 0 并如实报冲突。
    修复前不看提交结果，累计 diary_lines 报「删了 1 条」，而日记一个字节没少。"""
    add_claim(app, "clm_stuck_1", "他在 demo-shop 项目里把结账页做成一步", origin="agent_runtime:agent.codex", status="stuck")
    app.memory.append_diary([MINE], "记一笔")
    diary = f"memory/{app.memory.today()}.md"
    before = app.ws.read(diary)

    monkeypatch.setattr(mc, "commit", lambda *a, **k: mc.Result(False, "snapshot_changed", detail={"why": "discard stuck diary"}))
    out = discard_stuck(app, "agent_runtime", apply=True, diary=True)
    assert out["diary_lines"] == 1 and out["diary_removed"] == 0 and out["diary_conflict"] == "snapshot_changed"
    assert app.ws.read(diary) == before and MINE in app.ws.read(diary)  # 一行都没删（留底照写，条目照丢）


# ---------- 6 ----------
async def test_refused_page_batch_is_logged_and_is_not_a_successful_run(app, fake_llm, monkeypatch):
    """拒写分支要能记日志（修复前模块里没有 log，走到这里直接 NameError），
    而且整批被拒不能当成「这次没有变化」：水位不推、页面不写。"""
    assert hasattr(rel, "log") and isinstance(rel.log, logging.Logger)
    app.session_store.add_message("main", "user", "我室友李明周六约我打球")
    page = {"slug": "li-ming", "display_name": "李明", "summary": "用户的大学室友。", "facts": "- 住上海", "evidence": ["msg:x"]}
    fake_llm.responder = lambda m, role, t: (finish(people=[page], groups=[]) if step_of(m) == "relationships/pages"
                                             else PASS if step_of(m).startswith("relationships/verify") else finish(outcome="no_change"))
    monkeypatch.setattr(mc, "commit", lambda *a, **k: mc.Result(False, "snapshot_changed", detail={"why": "relationships apply"}))
    out = await app.relationships.run()
    assert out["outcome"] == "user_changed" and out["pages"] == []  # 不是 no_change / updated
    assert float(app.db.kv_get("relationships.watermark") or 0) == 0  # 水位没被当成成功推进
    assert not app.relationships.page_text("person", "li-ming")
