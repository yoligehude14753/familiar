# 记忆超预算时（T-105，G-D13-16）：整理分批做、retry 和最旧的先并；写手修过还超预算时不整批放弃——最旧的条目行挪进日记腾地方，新记忆照常并进去。
# 全部假模型，不依赖钟点。
from __future__ import annotations

import time

from conftest import finish, step_of

import pam.mem.memory as memory_mod

MD = "# MEMORY\n\n## 近况\n\n## 偏好\n\n## 长期事实\n- 养了一只叫团子的猫\n- 大学学的是建筑\n- 喜欢周末去郊外徒步\n\n## 进行中\n\n## 边界\n"


def add(app, cid, text, *, status="accepted", kind="fact", at=None, explicit=0, origin="chat"):
    t = at or time.time()
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,created_at,target,origin,confidence,hypothesis,explicit,first_seen,reinforced_at)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (cid, kind, text, "x", "", status, t, "memory", origin, 0.8, 0, explicit, t, t))


def st(app, cid):
    return app.db.one("SELECT status FROM memory_claims WHERE claim_id=?", (cid,))["status"]


def override(monkeypatch, **kw):
    orig = memory_mod.pol
    monkeypatch.setattr(memory_mod, "pol", lambda k, d: kw[k] if k in kw else orig(k, d))


async def test_over_budget_moves_oldest_out_instead_of_giving_up(app, fake_llm, monkeypatch):
    app.ws.write("MEMORY.md", MD)
    now = time.time()
    add(app, "clm_cat", "养了一只叫团子的猫", status="kept", at=now - 300 * 86400)
    add(app, "clm_arch", "大学学的是建筑", status="kept", at=now - 30 * 86400)
    add(app, "clm_hike", "喜欢周末去郊外徒步", status="kept", kind="preference", at=now - 10 * 86400, explicit=1, origin="user_said")
    add(app, "clm_new", "最近在学做手冲咖啡", kind="state")
    override(monkeypatch, **{"retention.memory_md_bytes": len(MD.encode()) + 10})
    seen = []

    def r(m, role, t):
        s = step_of(m)
        seen.append(s)
        if s in ("memory/reconcile", "memory/repair"):  # 写手修了也还是只插不删
            return finish(edits=[{"op": "insert_after", "line": 3, "text": "- 最近在学做手冲咖啡"}])
        if s in ("memory/review", "memory/preservation_review"):
            return finish(reviews=[{"index": 0, "approve": True}])
        return finish(outcome="no_change")

    fake_llm.responder = r
    res = await app.memory.consolidate()
    md = app.ws.read("MEMORY.md")
    assert res["outcome"] == "applied" and "memory/repair" in seen
    assert "手冲咖啡" in md and len(md.encode()) <= len(MD.encode()) + 10
    assert "团子" not in md and "建筑" in md and "徒步" in md  # 最旧的先挪；用户亲口说的不动
    assert st(app, "clm_new") == "kept" and st(app, "clm_cat") == "demoted"
    assert "团子" in app.ws.read(f"memory/{app.memory.today()}.md")  # 挪出的进日记


async def test_batches_fail_independently_oldest_first(app, fake_llm, monkeypatch):
    app.ws.write("MEMORY.md", MD)
    now = time.time()
    texts = ["在学日语", "在准备马拉松", "在装修新家", "在带一个实习生", "在写一本小说"]
    for i, t in enumerate(texts):
        add(app, f"clm_{i}", t, kind="state", at=now - (10 - i) * 60)
    override(monkeypatch, **{"pipeline.reconcile_batch": 2})
    batches = []

    def r(m, role, t):
        s = step_of(m)
        body = "\n".join(str(x.get("content") or "") for x in m)
        if s == "memory/reconcile":
            got = [x for x in texts if f"[state] {x}" in body]
            batches.append(got)
            if "在装修新家" in got:  # 这一批写手交的计划不合规（越界），修也修不好
                return finish(edits=[{"op": "delete", "line": 999}])
            return finish(edits=[{"op": "insert_after", "line": 3, "text": "- " + "；".join(got)}])
        if s == "memory/repair":
            return finish(edits=[{"op": "delete", "line": 999}])
        if s in ("memory/review", "memory/preservation_review"):
            return finish(reviews=[{"index": 0, "approve": True}])
        return finish(outcome="no_change")

    fake_llm.responder = r
    await app.memory.consolidate()
    assert batches[:3] == [texts[:2], texts[2:4], texts[4:]]  # 最旧的先并，一批两条
    assert [st(app, f"clm_{i}") for i in range(5)] == ["kept", "kept", "retry", "retry", "kept"]
    md = app.ws.read("MEMORY.md")
    assert "在学日语" in md and "在写一本小说" in md
