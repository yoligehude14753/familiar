# 分层记忆第一步（docs/design/memory.md「三层」）：核对过就算记住——进了条目库就查得到、水位就推进；
# 并不并得进 MEMORY.md / USER.md（常用页）是另一步，那一步失败或那一页满了都不影响已经记住。
# 不在常用页的条目照样进检索（带日期）、上记忆页、能改能删；一条在哪一层不给用户看。升级前已经挪出去的条目，重建索引时自己回到可搜范围。
# 全部假模型、假数据，不依赖钟点。
from __future__ import annotations

import time
from datetime import datetime

from conftest import finish, step_of

import pam.mem.memory as memory_mod
from pam.entry.rpc import Rpc

# 常用页里每一行都是他亲口说的：程序不能自己挪走，新来的挤不进去
FULL = "# MEMORY\n\n## 近况\n\n## 偏好\n- 喜欢周末去郊外徒步\n\n## 长期事实\n- 养了一只叫团子的猫\n- 大学学的是建筑\n\n## 进行中\n\n## 边界\n"


def add(app, cid, text, *, status="accepted", kind="fact", at=None, explicit=0, origin="chat", hypothesis=0, target="memory"):
    t = at or time.time()
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,created_at,target,origin,confidence,hypothesis,explicit,first_seen,reinforced_at)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (cid, kind, text, "x", "", status, t, target, origin, 0.8, hypothesis, explicit, t, t))


def st(app, cid):
    return app.db.one("SELECT status FROM memory_claims WHERE claim_id=?", (cid,))["status"]


def override(monkeypatch, **kw):
    orig = memory_mod.pol
    monkeypatch.setattr(memory_mod, "pol", lambda k, d: kw[k] if k in kw else orig(k, d))


def day(ts: float, app) -> str:
    return datetime.fromtimestamp(ts, app.memory.tz).strftime("%Y-%m-%d")


def claim_hits(app, *terms):
    return [h for h in app.memory.search_many(list(terms)) if h["kind"] == "claim"]


async def page_ids(app):
    page = await Rpc(app, background=lambda c: None).call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None)
    return {it["claim_id"] for s in page["sections"] for it in s["items"]}, page


async def test_full_page_new_memory_is_still_remembered(app, fake_llm, monkeypatch):
    """常用页满了、里面全是他亲口说的：新记忆挤不进去，但照样记住——当轮就查得到，这段对话不再重读，也不进「待整理」。"""
    app.ws.write("MEMORY.md", FULL)
    old = time.time() - 40 * 86400
    add(app, "clm_hike", "喜欢周末去郊外徒步", status="kept", kind="preference", at=old, explicit=1, origin="user_said")
    add(app, "clm_cat", "养了一只叫团子的猫", status="kept", at=old, explicit=1, origin="user_said")
    add(app, "clm_arch", "大学学的是建筑", status="kept", at=old, explicit=1, origin="user_said")
    app.session_store.add_message("main", "user", "最近在学做手冲咖啡")
    override(monkeypatch, **{"retention.memory_md_bytes": len(FULL.encode()) + 10})
    seen = []

    def r(m, role, t):
        s = step_of(m)
        seen.append(s)
        if s == "memory/extract":
            return finish(claims=[{"kind": "state", "text": "他最近在学做手冲咖啡", "source": "m1", "quote": "最近在学做手冲咖啡"}])
        if s == "memory/verify_claims":
            return finish(verdicts=[{"index": 0, "verdict": "keep"}])
        if s in ("memory/reconcile", "memory/repair"):  # 写手只会往里插，修了也一样
            return finish(edits=[{"op": "insert_after", "line": 3, "text": "- 最近在学做手冲咖啡"}])
        if s in ("memory/review", "memory/preservation_review"):
            return finish(reviews=[{"index": 0, "approve": True}])
        return finish(outcome="no_change")

    fake_llm.responder = r
    res = await app.memory.consolidate()
    assert res["outcome"] != "applied" and app.ws.read("MEMORY.md") == FULL  # 没挤进去，他说的那几行一行没动
    assert float(app.db.kv_get("memory.watermark") or 0) > 0  # 已经记在条目库里：水位推进
    c = app.db.one("SELECT * FROM memory_claims WHERE text LIKE '%手冲%'")
    assert c["status"] == "retry"
    assert [h["ref"] for h in claim_hits(app, "手冲")] == [c["claim_id"]]  # 当轮查得到
    for _ in range(3):  # 再整理三轮（retry_max = 3 次重试）还是挤不进去
        await app.memory.consolidate()
    assert seen.count("memory/extract") == 1  # 那段对话只读了一遍
    assert st(app, c["claim_id"]) == "demoted" and app.memory.pending_review() == []  # 不再占着重试，也不进「待整理」
    hit = claim_hits(app, "手冲")
    assert [h["ref"] for h in hit] == [c["claim_id"]] and "待整理" not in hit[0]["text"] and f"（{day(c['created_at'], app)} 记下）" in hit[0]["text"]
    shown, _ = await page_ids(app)
    assert c["claim_id"] in shown
    assert app.ws.read("MEMORY.md") == FULL
    assert {st(app, x) for x in ("clm_hike", "clm_cat", "clm_arch")} == {"kept"}


async def test_moved_out_entry_is_found_with_dates_and_can_be_edited_and_deleted(app, fake_llm, monkeypatch):
    """为新记忆腾地方挪出常用页的那条：照样查得到（带记下的日期）、记忆页上看得到、搜得到、能改能删；页上不出现「移出」这回事。"""
    md = FULL.replace("- 喜欢周末去郊外徒步\n", "")
    app.ws.write("MEMORY.md", md)
    now = time.time()
    add(app, "clm_cat", "养了一只叫团子的猫", status="kept", at=now - 300 * 86400)
    add(app, "clm_arch", "大学学的是建筑", status="kept", at=now - 30 * 86400)
    add(app, "clm_new", "最近在学做手冲咖啡", kind="state")
    override(monkeypatch, **{"retention.memory_md_bytes": len(md.encode()) + 10})

    def r(m, role, t):
        s = step_of(m)
        if s in ("memory/reconcile", "memory/repair"):
            return finish(edits=[{"op": "insert_after", "line": 3, "text": "- 最近在学做手冲咖啡"}])
        if s in ("memory/review", "memory/preservation_review"):
            return finish(reviews=[{"index": 0, "approve": True}])
        return finish(outcome="no_change")

    fake_llm.responder = r
    assert (await app.memory.consolidate())["outcome"] == "applied"
    assert "团子" not in app.ws.read("MEMORY.md") and st(app, "clm_cat") == "demoted" and st(app, "clm_new") == "kept"
    hit = claim_hits(app, "团子")
    assert [h["ref"] for h in hit] == ["clm_cat"] and hit[0]["text"] == f"养了一只叫团子的猫（{day(now - 300 * 86400, app)} 记下）"
    assert app.memory.get("clm_cat") == hit[0]["text"]
    shown, page = await page_ids(app)
    assert {"clm_cat", "clm_arch", "clm_new"} <= shown
    assert all("团子" not in (ch.get("text") or "") for ch in page["changes"])  # 在不在常用页不算「最近的变化」
    assert not app.db.one("SELECT 1 FROM memory_changes WHERE claim_id='clm_cat'")
    rpc = Rpc(app, background=lambda c: None)
    app.modules.set("search", True)
    found = await rpc.call("search", {"query": "团子", "types": ["memory"]}, None)
    mem = [x for g in found["groups"] for x in g["items"]]
    assert [(x["id"], x["source"]) for x in mem] == [("clm_cat", "long_term")]  # 页上和别的长期记忆一样，不分层
    # 改：算他亲手改的，下次整理并回常用页
    new = (await rpc.call("memory.claims.update", {"claim_id": "clm_cat", "text": "养了一只叫团子的橘猫"}, None))["claim_id"]
    assert st(app, "clm_cat") == "superseded" and st(app, new) == "accepted"
    assert [h["ref"] for h in claim_hits(app, "团子")] == [new]
    # 删：哪里都不再有
    await rpc.call("memory.forget", {"claim_id": new}, None)
    assert claim_hits(app, "团子") == []
    shown, _ = await page_ids(app)
    assert new not in shown and "clm_cat" not in shown


async def test_spoken_again_goes_back_to_the_merge_queue(app, fake_llm):
    """不在常用页的一条，他在聊天里又说起：重新排进归并（放不放回由整理那一步定）；记下的日期不变，带上又提到的那天。"""
    app.ws.write("MEMORY.md", FULL)
    old = time.time() - 200 * 86400
    add(app, "clm_run", "他每天早上跑步五公里", status="demoted", at=old)
    add(app, "clm_tea", "他喝茶只喝乌龙", status="demoted", at=old, kind="preference")
    app.memory.reindex()
    res = await app.memory.note("他每天早上跑步五公里。", kind="fact")  # 主聊天又记了一遍
    assert res == {"ok": True, "stored": True, "note_status": "stored", "reason_code": "reinforced", "status": "reinforced",
                   "claim_status": "reinforced", "claim_id": "clm_run"} and st(app, "clm_run") == "queued"
    line = claim_hits(app, "跑步")[0]["text"]
    assert day(old, app) in line and "刚记下" in line
    # 抽取那一步看到这条旧的、说他又提到了（reinforce）
    app.session_store.add_message("main", "user", "今天又泡了乌龙")

    def r(m, role, t):
        s = step_of(m)
        if s == "memory/extract":
            return finish(claims=[], reinforce=["clm_tea"])
        if s == "memory/reconcile":
            assert "乌龙" in "\n".join(str(x.get("content") or "") for x in m)  # 又提到的那条交到了写手手里
            return finish(edits=[{"op": "insert_after", "line": 6, "text": "- 喝茶只喝乌龙"}])
        if s == "memory/review":
            return finish(reviews=[{"index": 0, "approve": True}])
        return finish(outcome="no_change")

    fake_llm.responder = r
    assert (await app.memory.consolidate())["outcome"] == "applied"
    assert st(app, "clm_tea") == "kept" and "乌龙" in app.ws.read("MEMORY.md")  # 写手这次把它放回了常用页
    assert app.db.one("SELECT reinforced_at FROM memory_claims WHERE claim_id='clm_tea'")["reinforced_at"] > old + 86400
    assert st(app, "clm_run") == "demoted"  # 写手没写的那条：还是只在条目库里，照样查得到
    hit = claim_hits(app, "跑步")
    assert [h["ref"] for h in hit] == ["clm_run"] and hit[0]["text"] == f"他每天早上跑步五公里（{day(old, app)} 记下，最近一次 {app.memory.today()}）"


async def test_upgrade_reindex_brings_moved_out_entries_back_and_is_reentrant(app):
    """升级前的库：挪出去的条目不在索引里，索引里的条目行带着旧标记。升级后重建索引（启动时就做）自己对齐，做几遍结果都一样；
    单一投影保留所有可检索 claim（含被取代 / 过期的旧说法，检索时在 old 档回流），
    已经删掉 / 撤回 / 丢弃的不会被带回来，库里已经没有的条目也不会。"""
    old = time.time() - 120 * 86400
    add(app, "clm_out1", "他在准备一场半程马拉松", status="demoted", at=old, kind="event")
    add(app, "clm_out2", "他的车是一辆旧的两厢车", status="demoted", at=old, hypothesis=1, origin="file")
    add(app, "clm_wait", "他想把书房改成暗房", status="stuck", at=old)
    for i, s in enumerate(("forgotten", "superseded", "expired", "retracted", "dropped", "rejected")):
        add(app, f"clm_gone{i}", f"他以前养过一缸孔雀鱼第{i}缸", status=s, at=old)
    with app.db.write() as c:  # 旧版本留下的索引行：带标记的、库里早就没有的
        c.execute("INSERT INTO memory_fts(ref,kind,text) VALUES('clm_wait','claim','他想把书房改成暗房（待整理）')")
        c.execute("INSERT INTO memory_fts(ref,kind,text) VALUES('clm_cleared','claim','他以前养过一缸孔雀鱼（待整理）')")
    snap = lambda: sorted((r["ref"], r["text"]) for r in app.db.all("SELECT ref, text FROM memory_fts WHERE kind='claim'"))  # noqa: E731
    app.memory.reindex()
    first = snap()
    assert first == [
        ("clm_gone1", "他以前养过一缸孔雀鱼第1缸"),  # superseded
        ("clm_gone2", "他以前养过一缸孔雀鱼第2缸"),  # expired
        ("clm_out1", "他在准备一场半程马拉松"),
        ("clm_out2", "他的车是一辆旧的两厢车"),
        ("clm_wait", "他想把书房改成暗房"),
    ]
    app.memory.reindex()
    app.memory.reindex()
    assert snap() == first  # 可重入
    assert claim_hits(app, "马拉松")[0]["text"] == f"他在准备一场半程马拉松（{day(old, app)} 记下）"
    assert claim_hits(app, "两厢车")[0]["text"].endswith("（推断）")  # 只从一份材料看出来的：查到时标明
    assert claim_hits(app, "暗房")[0]["text"] == "他想把书房改成暗房（待整理）"
    assert claim_hits(app, "孔雀鱼") == []
    shown, _ = await page_ids(app)
    assert {"clm_out1", "clm_out2", "clm_wait"} == shown
    assert [(r["status"]) for r in app.db.all("SELECT status FROM memory_claims WHERE claim_id LIKE 'clm_out%'")] == ["demoted", "demoted"]  # 迁移不改条目本身


async def test_old_layer_move_records_are_not_shown_as_changes(app):
    """旧版本把「移出常用页」记进了变化记录：升级后记忆页「最近的变化」不再出这些；把握真的变了（被新材料否定）的照旧出。"""
    add(app, "clm_a", "他周末常去河边钓鱼", status="demoted")
    add(app, "clm_b", "他在备考驾照", status="kept", hypothesis=1, origin="file")
    with app.db.write() as cx:
        for reason in ("squeezed_out", "not_written"):
            app.memory_review.change(cx, {"claim_id": "clm_a", "text": "他周末常去河边钓鱼", "confidence": 0.8}, "demoted", reason)
        app.memory_review.change(cx, {"claim_id": "clm_b", "text": "他在备考驾照", "confidence": 0.8}, "demoted", "新材料说他已经拿到驾照", to=0.4)
    _, page = await page_ids(app)
    assert [(ch["action"], ch.get("claim_id")) for ch in page["changes"]] == [("demoted", "clm_b")]


async def test_restore_keeps_a_moved_out_entry_out_of_the_merge_queue(app):
    """撤回又恢复一条不在常用页的：恢复后还是只在条目库里，不借机排进归并。"""
    from pam.mem.memory_source import restore, retract

    add(app, "clm_x", "他去年买过一台二手胶片机", status="demoted")
    retract(app, ["clm_x"], "test")
    assert st(app, "clm_x") == "retracted" and claim_hits(app, "胶片机") == []
    restore(app, "clm_x")
    assert st(app, "clm_x") == "demoted" and [h["ref"] for h in claim_hits(app, "胶片机")] == ["clm_x"]


# ---------- 第二步：只从一份材料看出来的先不进常用页 ----------
import re  # noqa: E402

from pam.store.db import new_id  # noqa: E402

# 常用页里的行是聊天里抽出来的（不是他明说要记的）：程序腾地方时本来可以挪走
PAGE = "# MEMORY\n\n## 近况\n\n## 偏好\n\n## 长期事实\n- 养了一只叫团子的猫\n- 大学学的是建筑\n\n## 进行中\n\n## 边界\n"
THINGS = ["在看一款折叠自行车", "订过去青岛的机票", "下载过一份咖啡烘焙课程表", "收藏了几家露营地", "在比较两款降噪耳机", "买过一箱猫砂",
          "预约过牙科检查", "保存了一份装修预算表", "看过几篇跑步训练计划", "订阅了一份建筑杂志"]


def add_item(app, text, source="file:fs", kind="file", ref=None, seen=None):
    with app.db.write() as c:
        c.execute("INSERT INTO memory_items(item_id,text,source,created_at,source_ref,observed_at,kind) VALUES(?,?,?,?,?,?,?)",
                  (new_id("mem"), text, source, time.time(), ref or new_id("obs"), seen or time.time(), kind))


def writer(seen, material=None, chat=None, line=None):
    """假模型：材料 / 聊天各按给的函数出条目，全部核对通过；写手把这批要并的每条插到最后一条条目行后面（或 line 指定的那一行后面），审的全放行。"""
    def r(m, role, t):
        s, body = step_of(m), m[0]["content"]
        seen.append(s)
        if s == "memory/extract_import":
            return finish(claims=material(body)) if material else finish(outcome="no_change")
        if s == "memory/extract":
            return finish(claims=chat(body)) if chat else finish(outcome="no_change")
        if s == "memory/verify_claims":
            return finish(verdicts=[{"index": i, "verdict": "keep"} for i in range(40)])
        if s in ("memory/reconcile", "memory/repair"):
            new = re.findall(r"^- \[\w+\] ([^（\n]+)", body.split("今天新确认的记忆：")[-1], re.M)
            at = line or max(int(n) for n, ln in re.findall(r"^\s*(\d+)\D ?(.*)$", body.split("快照 hash")[-1].split("今天新确认的记忆：")[0], re.M) if ln.startswith("- "))
            return finish(edits=[{"op": "insert_after", "line": at, "text": "\n".join(f"- {x}" for x in new)}]) if new else finish(outcome="no_change")
        if s in ("memory/review", "memory/preservation_review"):
            return finish(reviews=[{"index": i, "approve": True} for i in range(20)])
        return finish(outcome="no_change")
    return r


def per_item(body):
    """材料那一步：每条材料出一条，正文就是材料里引号里的那句。"""
    return [{"kind": "fact", "text": f"他{q}", "source": f"n{n}", "quote": q, "topic": q} for n, q in re.findall(r"\[n(\d+) [^\]]*\] [^「\n]*「([^」]+)」", body)]


async def test_single_material_entry_stays_out_until_confirmed_or_said(app, fake_llm):
    """只从一份材料看出来的：记住、查得到，但不进常用页，也不去问写手。他在记忆页确认、或在聊天里说到，才排进归并写进去。
    升级前已经排着队的这类条目同样留在条目库；旧版本的「待整理」不动。"""
    app.ws.write("MEMORY.md", PAGE)
    add(app, "clm_q", "他可能在学潜水", status="queued", origin="file:fs", hypothesis=1)
    add(app, "clm_s", "他可能在看房", status="stuck", origin="file:fs", hypothesis=1)
    add_item(app, "下载目录里有一份文件，标题是「在看一款折叠自行车」")
    add_item(app, "下载目录里有一份文件，标题是「订过去青岛的机票」")
    seen = []
    fake_llm.responder = writer(seen, material=per_item)
    await app.memory.consolidate()
    rows = {r["text"]: r for r in app.db.all("SELECT * FROM memory_claims")}
    bike, trip = rows["他在看一款折叠自行车"], rows["他订过去青岛的机票"]
    assert bike["status"] == trip["status"] == "demoted" and bike["hypothesis"] == 1 and st(app, "clm_q") == "demoted" and st(app, "clm_s") == "stuck"
    assert app.ws.read("MEMORY.md") == PAGE and "memory/reconcile" not in seen  # 常用页没动，写手没被叫
    hit = claim_hits(app, "折叠自行车")
    assert [h["ref"] for h in hit] == [bike["claim_id"]] and hit[0]["text"].endswith("（推断）")
    shown, page = await page_ids(app)
    assert {bike["claim_id"], trip["claim_id"], "clm_q"} <= shown
    assert next(i for s in page["sections"] for i in s["items"] if i["claim_id"] == bike["claim_id"])["hypothesis"] is True
    # 他在记忆页点了确认：排进归并，下次整理写进常用页
    new = (await Rpc(app, background=lambda c: None).call("memory.claims.confirm", {"claim_id": bike["claim_id"]}, None))["claim_id"]
    assert st(app, new) == "accepted" and st(app, bike["claim_id"]) == "superseded"
    # 他在聊天里自己说到了另一件：聊天里的说法取代材料里的推测，同样排进归并
    app.session_store.add_message("main", "user", "我订过去青岛的机票")
    fake_llm.responder = writer(seen, chat=lambda b: [{"kind": "fact", "text": "他订过去青岛的机票", "source": "m1", "quote": "我订过去青岛的机票"}])
    assert (await app.memory.consolidate())["outcome"] == "applied"
    md = app.ws.read("MEMORY.md")
    assert "折叠自行车" in md and "青岛" in md and "潜水" not in md and st(app, new) == "kept" and st(app, trip["claim_id"]) == "superseded"
    assert app.db.one("SELECT status FROM memory_claims WHERE text='他订过去青岛的机票' AND origin='chat'")["status"] == "kept"


async def test_bulk_material_does_not_flood_common_page(app, fake_llm, monkeypatch):
    """一次涌进一大批材料：每条都记住，常用页一个字不动。之后另一类材料把它们都印证了，页面放不下：
    程序不为材料来的条目挪走页面上原有的行，放不下的留在条目库里，不重试、不进「待整理」。"""
    app.ws.write("MEMORY.md", PAGE)
    old = time.time() - 40 * 86400
    add(app, "clm_cat", "养了一只叫团子的猫", status="kept", at=old)
    add(app, "clm_arch", "大学学的是建筑", status="kept", at=old)
    override(monkeypatch, **{"retention.memory_md_bytes": len(PAGE.encode()) + 30})
    for x in THINGS:
        add_item(app, f"下载目录里有一份文件，标题是「{x}」", seen=time.time() - 5 * 86400)
    seen = []
    fake_llm.responder = writer(seen, material=per_item)
    await app.memory.consolidate()
    mine = lambda: app.db.all("SELECT * FROM memory_claims WHERE origin='file:fs'")  # noqa: E731
    assert len(mine()) == len(THINGS) and {r["status"] for r in mine()} == {"demoted"} and all(r["hypothesis"] for r in mine())
    assert app.ws.read("MEMORY.md") == PAGE and "memory/reconcile" not in seen
    assert all(claim_hits(app, x[-4:]) for x in THINGS)  # 每条都查得到
    for x in THINGS:  # 另一类材料、另一天，说的是同样的事
        add_item(app, f"浏览记录里有一个页面，标题是「{x}」", source="browser:chrome", kind="browser", seen=time.time())
    monkeypatch.setattr(app.memory, "_foreground_busy", lambda: True)  # 他正在聊：材料来的这批先不并，排着
    await app.memory.consolidate()
    assert "memory/reconcile" not in seen and {r["status"] for r in mine()} == {"queued"} and not any(r["hypothesis"] for r in mine())
    monkeypatch.setattr(app.memory, "_foreground_busy", lambda: False)
    await app.memory.consolidate()
    rows = mine()
    assert "memory/reconcile" in seen  # 都被印证了，闲下来才交给写手
    assert app.ws.read("MEMORY.md") == PAGE and st(app, "clm_cat") == st(app, "clm_arch") == "kept"  # 原有的行没被挤走
    assert {r["status"] for r in rows} == {"demoted"} and not any(r["retries"] for r in rows)
    assert not app.db.one("SELECT 1 FROM memory_claims WHERE status IN ('retry','stuck','queued')")


async def test_program_never_moves_the_preference_section_to_make_room(app, fake_llm, monkeypatch):
    """页面满了要给他新说的事腾地方：偏好一节的行再旧程序也不挪（每轮都带着这一节），挪的是别的节里最久没提的。"""
    md = "# MEMORY\n\n## 近况\n\n## 偏好\n- 喝咖啡不加糖\n\n## 长期事实\n- 养了一只叫团子的猫\n\n## 进行中\n\n## 边界\n"
    app.ws.write("MEMORY.md", md)
    now = time.time()
    add(app, "clm_pref", "喝咖啡不加糖", status="kept", kind="preference", at=now - 300 * 86400)  # 比那条事实旧得多
    add(app, "clm_cat", "养了一只叫团子的猫", status="kept", at=now - 30 * 86400)
    add(app, "clm_new", "他上个月搬到了苏州", status="accepted", at=now)
    override(monkeypatch, **{"retention.memory_md_bytes": len(md.encode()) + 5})
    fake_llm.responder = writer([], line=8)  # 插在「长期事实」标题下面
    assert (await app.memory.consolidate())["outcome"] == "applied"
    out = app.ws.read("MEMORY.md")
    assert "喝咖啡不加糖" in out and "苏州" in out and "团子" not in out
    assert st(app, "clm_pref") == "kept" and st(app, "clm_cat") == "demoted" and st(app, "clm_new") == "kept"


async def test_merged_entries_are_searched_as_entries_not_twice(app):
    """已经并进常用页的条目也按条目进检索（带记下的日期），同一件事不和文件里那一行各出一次；（每轮不再自动预取，模型调 memory.search 拿到的是条目。）
    文件里他亲手写的、没有条目对应的行照常能搜到。"""
    old = time.time() - 50 * 86400
    app.ws.write("MEMORY.md", "# MEMORY\n\n## 近况\n\n## 偏好\n\n## 长期事实\n- 养了一只叫团子的猫\n\n## 进行中\n\n## 边界\n")
    add(app, "clm_cat", "养了一只叫团子的猫", status="kept", at=old)
    app.memory.reindex()
    hits = app.memory.search("团子")
    assert [h["ref"] for h in hits] == ["clm_cat"] and hits[0]["text"] == f"养了一只叫团子的猫（{day(old, app)} 记下）"
    # 他自己往文件里加了一行，没有条目：这一块照常出，条目排在它前面
    app.ws.write("MEMORY.md", app.ws.read("MEMORY.md").replace("- 养了一只叫团子的猫\n", "- 养了一只叫团子的猫\n- 团子每年三月要打疫苗\n"))
    app.memory.reindex()
    hits = app.memory.search("团子")
    assert [h["kind"] for h in hits] == ["claim", "file"] and "三月要打疫苗" in hits[1]["text"]
    n = app.db.one("SELECT COUNT(*) AS n FROM memory_fts")["n"]
    assert app.memory.reindex() and app.db.one("SELECT COUNT(*) AS n FROM memory_fts")["n"] == n  # 再建一次不多不少


async def test_writer_is_told_how_long_each_line_went_unmentioned(app, fake_llm):
    """程序不按「多少天没提」挪行；归并时把每行的情况（多久没提到、他说的还是从材料看到的、他明说要记或改过没有）给写手，由它判断。"""
    app.ws.write("MEMORY.md", PAGE)
    now = time.time()
    add(app, "clm_cat", "养了一只叫团子的猫", status="kept", at=now - 400 * 86400, origin="file:fs")
    add(app, "clm_arch", "大学学的是建筑", status="kept", at=now, explicit=1, origin="user_said")
    with app.db.write() as c:
        c.execute("UPDATE memory_claims SET salience=1")
    assert app.memory.upkeep() == {"expired_claims": 0, "expired_lines": 0}
    assert app.ws.read("MEMORY.md") == PAGE and st(app, "clm_cat") == "kept"
    add(app, "clm_new", "他上个月搬到了苏州", status="accepted", at=now)
    prompts = []

    def r(m, role, t):
        if step_of(m) == "memory/reconcile":
            prompts.append(m[0]["content"])
        return finish(outcome="no_change")

    fake_llm.responder = r
    await app.memory.consolidate()
    facts = prompts[0].split("各行的情况（给你判断用，不写进文件）：")[1].split("\n\n")[0].strip().splitlines()
    gap = (datetime.now(app.memory.tz).date() - datetime.fromtimestamp(now - 400 * 86400, app.memory.tz).date()).days
    assert [ln.strip() for ln in facts] == [f"8: {gap} 天没提到；从材料看到的", "9: 今天提到过；他说的；他明说要记或改过"]
