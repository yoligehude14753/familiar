# 记忆条目和 MEMORY.md / USER.md 双向核对（T-104）：纠正后旧行由代码删；写盘后按文件实际内容核对，没写进去、被挤掉的不标已并入（留在条目库里，照样记得）；
# 记忆页「编辑整份」保存后条目跟着文件走，用户写的行算用户的。全部假模型，不依赖钟点。
from __future__ import annotations

import time

from conftest import finish, step_of

from pam.mem.memory import ensure_sections
from pam.entry.rpc import Rpc

MD = "# MEMORY\n\n## 近况\n\n## 偏好\n\n## 长期事实\n- 住在上海\n\n## 进行中\n\n## 边界\n"


def add(app, cid, text, *, status="accepted", kind="fact", sup=None, origin="chat", explicit=0, target="memory"):
    t = time.time()
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,created_at,target,origin,confidence,hypothesis,explicit,first_seen,supersedes_claim_id)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (cid, kind, text, "x", "", status, t, target, origin, 0.8, 0, explicit, t, sup))


def st(app, cid):
    return app.db.one("SELECT status FROM memory_claims WHERE claim_id=?", (cid,))["status"]


def writer(edits):
    def r(m, role, t):
        s = step_of(m)
        if s == "memory/reconcile":
            return finish(edits=edits)
        if s == "memory/review":
            return finish(reviews=[{"index": i, "approve": True} for i in range(len(edits))])
        return finish(outcome="no_change")
    return r


async def test_correction_old_line_removed_by_code_and_unwritten_not_kept(app, fake_llm):
    """写手只把新说法插进去、忘了删旧行：代码删掉旧行。写手按时效没写的那条不标已并入（demoted）：照样记得，页上照列、查得到，
    在不在 MEMORY.md 里不算「最近的变化」。"""
    app.ws.write("MEMORY.md", MD)
    add(app, "clm_old", "住在上海", status="superseded")
    add(app, "clm_new", "住在杭州", kind="correction", sup="clm_old")
    add(app, "clm_skip", "上周去看了一场画展", kind="event")
    fake_llm.responder = writer([{"op": "insert_after", "line": 7, "text": "- 住在杭州"}])
    await app.memory.consolidate()
    md = app.ws.read("MEMORY.md")
    assert "住在杭州" in md and "住在上海" not in md
    assert st(app, "clm_new") == "kept" and st(app, "clm_skip") == "demoted"
    page = await Rpc(app, background=lambda c: None).call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None)
    shown = {it["claim_id"] for s in page["sections"] for it in s["items"]}
    assert {"clm_new", "clm_skip"} <= shown
    assert [h["ref"] for h in app.memory.search_many(["画展"]) if h["kind"] == "claim"] == ["clm_skip"]
    assert not app.db.one("SELECT 1 FROM memory_changes WHERE claim_id='clm_skip'")
    assert "clm_skip" not in {ch.get("claim_id") for ch in page["changes"]} and all("画展" not in (ch.get("text") or "") for ch in page["changes"])


async def test_squeezed_out_line_demotes_its_kept_claim(app, fake_llm):
    """写手为了新条删掉了一行旧的：那行对应的已并入条目不再标已并入（留在条目库里）。"""
    app.ws.write("MEMORY.md", MD.replace("- 住在上海", "- 住在上海\n- 每天早上喝一杯黑咖啡"))
    add(app, "clm_coffee", "每天早上喝一杯黑咖啡", status="kept", kind="preference")
    add(app, "clm_city", "住在上海", status="kept")
    add(app, "clm_tea", "最近改喝绿茶了", kind="state")
    fake_llm.responder = writer([{"op": "delete", "line": 9}, {"op": "insert_after", "line": 3, "text": "- 最近改喝绿茶了"}])
    await app.memory.consolidate()
    assert "黑咖啡" not in app.ws.read("MEMORY.md")
    assert st(app, "clm_coffee") == "demoted" and st(app, "clm_city") == "kept" and st(app, "clm_tea") == "kept"


async def test_must_write_claims_still_retry_not_demoted(app, fake_llm):
    """明说要记的没写进去：照旧下轮重试，不当成写手挑掉的。"""
    app.ws.write("MEMORY.md", MD)
    add(app, "clm_x", "不要在早上八点前打电话", kind="boundary", explicit=1)
    fake_llm.responder = writer([])
    await app.memory.consolidate()
    assert st(app, "clm_x") == "retry"


async def test_whole_file_edit_syncs_claims(app):
    """编辑整份保存：删掉的行条目跟着删，改过的行旧条被取代、新条是用户的，新写的行建成用户条目（按小节定类）。"""
    rpc = Rpc(app, background=lambda c: None)
    md = ensure_sections("# MEMORY\n", "zh").replace("## 偏好\n", "## 偏好\n- 喜欢吃辣\n- 周末爱爬山\n").replace("## 长期事实\n", "## 长期事实\n- 住在上海\n")
    app.ws.write("MEMORY.md", md)
    add(app, "clm_spicy", "喜欢吃辣", status="kept", kind="preference")
    add(app, "clm_hike", "周末爱爬山", status="kept", kind="preference", origin="file:fs")
    add(app, "clm_city", "住在上海", status="kept")
    snap = await rpc.call("memory.files.get", {"name": "MEMORY"}, None)
    new = md.replace("- 喜欢吃辣\n", "").replace("- 住在上海", "- 住在上海浦东").replace("## 边界\n", "## 边界\n- 不聊前任\n")
    await rpc.call("memory.files.put", {"name": "MEMORY", "content": new, "base_hash": snap["hash"]}, None)
    rows = {r["claim_id"]: r for r in app.db.all("SELECT * FROM memory_claims")}
    assert rows["clm_spicy"]["status"] == "forgotten" and rows["clm_spicy"]["text"] == ""
    assert rows["clm_hike"]["status"] == "kept"
    assert rows["clm_city"]["status"] == "superseded"
    mine = {r["text"]: r for r in rows.values() if r["origin"] == "user_said"}
    assert set(mine) == {"住在上海浦东", "不聊前任"}
    assert mine["住在上海浦东"]["supersedes_claim_id"] == "clm_city" and mine["住在上海浦东"]["kind"] == "fact" and mine["住在上海浦东"]["explicit"] == 1
    assert mine["不聊前任"]["kind"] == "boundary" and mine["不聊前任"]["status"] == "kept"
    assert app.memory._user_owned(next(c for c, r in rows.items() if r["text"] == "不聊前任"))
    # 原样再存一次不再新建
    snap = await rpc.call("memory.files.get", {"name": "MEMORY"}, None)
    await rpc.call("memory.files.put", {"name": "MEMORY", "content": new + "\n", "base_hash": snap["hash"]}, None)
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_claims WHERE origin='user_said'")["n"] == 2


async def test_whole_file_edit_leaves_user_md_labels_alone(app):
    rpc = Rpc(app, background=lambda c: None)
    cur = app.ws.read("USER.md")
    assert "称呼" in cur
    new = cur.replace("称呼：", "称呼：小林", 1) if "称呼：\n" in cur else cur
    new = new.rstrip("\n") + "\n- 在意家人健康\n" if "## " in new else new
    snap = await rpc.call("memory.files.get", {"name": "USER"}, None)
    await rpc.call("memory.files.put", {"name": "USER", "content": new, "base_hash": snap["hash"]}, None)
    texts = [r["text"] for r in app.db.all("SELECT text FROM memory_claims WHERE origin='user_said'")]
    assert not any(t.startswith("称呼") for t in texts) and texts == ["在意家人健康"]
