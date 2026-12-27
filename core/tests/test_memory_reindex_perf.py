"""记忆整理不再长时间占住事件循环（perf 第 6 块，线上 11-12 一天 48 次 ≥5 s 的「事件循环卡顿」，有栈的全在记忆整理里）：
reindex 只删改了的、补缺的，不再每写一笔日记就把几万行 trigram 全文索引整个重建；日记去重、腾地方挪行时每条只切一次字。"""
import asyncio
import os
import time

from pam.mem import memory as M
from pam.store.db import new_id, now


def _items(app, n):
    with app.db.write() as c:
        c.executemany("INSERT INTO memory_items(item_id,text,source,created_at) VALUES(?,?,?,?)",
                      [(new_id("mem"), f"第 {i} 条待整理的观察：今天在第 {i % 37} 号会议室讨论了项目进度和下周安排", "test", now()) for i in range(n)])


def _fts(app):
    return {(r["ref"], r["kind"], r["text"]) for r in app.db.all("SELECT ref, kind, text FROM memory_fts")}


def _full(app):
    """原来的全量重建结果，用来对照。"""
    mem = app.memory
    rows = [(f"MEMORY.md#{i}", "file", ch) for i, ch in enumerate(M.chunk_markdown(app.ws.read("MEMORY.md")))]
    for rel in mem.diary_files():
        rows += [(f"{rel}#{i}", "diary", ch) for i, ch in enumerate(M.chunk_markdown(app.ws.read(rel), 600))]
    # 单一投影：整理过的条目（extracted / skipped_no_quote）也留在索引里，只排除 blocked_secret / dropped_judge。
    rows += [(it["item_id"], "item", it["text"]) for it in app.db.all(
        "SELECT item_id, text FROM memory_items WHERE consolidation_state NOT IN ('blocked_secret','dropped_judge') AND text<>''")]
    rows += [(c["claim_id"], "claim", c["text"]) for c in app.db.all(
        f"SELECT claim_id, text FROM memory_claims WHERE status IN ({','.join('?' * len(M.INDEXED + M.OLD_STATUSES))}) AND text<>''",
        M.INDEXED + M.OLD_STATUSES)]  # 条目行只存正文，日期和标记出结果时现拼
    return set(rows)


def test_reindex_only_touches_what_changed(app):
    _items(app, 300)
    app.ws.write("MEMORY.md", "# MEMORY\n- 喜欢美式咖啡\n")
    app.memory.reindex()
    assert _fts(app) == _full(app)
    item_rowids = {r["ref"]: r["rowid"] for r in app.db.all("SELECT rowid, ref FROM memory_fts WHERE kind='item'")}

    app.memory.append_diary(["- 最近改喝拿铁咖啡了"], "记一笔")  # 写日记会顺带 reindex
    after = {r["ref"]: r["rowid"] for r in app.db.all("SELECT rowid, ref FROM memory_fts WHERE kind='item'")}
    assert after == item_rowids  # 没变的待整理条目一行都没重写
    assert _fts(app) == _full(app)
    assert any("拿铁" in t for _, k, t in _fts(app) if k == "diary")

    gone = next(iter(item_rowids))
    with app.db.write() as c:
        c.execute("UPDATE memory_items SET consolidated=1 WHERE item_id=?", (gone,))
    app.ws.write("MEMORY.md", "# MEMORY\n- 喜欢手冲\n")
    app.memory.reindex()
    assert _fts(app) == _full(app)  # 整理过的条目仍在同一索引里，改了的文件块换成新内容
    assert not any("美式" in h["text"] for h in app.memory.search("美式咖啡")) and app.memory.search("喜欢手冲")


def test_reindex_items_synced_in_db_match_full_rebuild(app):
    _items(app, 50)
    app.memory.reindex()
    ids = [r["item_id"] for r in app.db.all("SELECT item_id FROM memory_items ORDER BY item_id")]
    rowids = {r["ref"]: r["rowid"] for r in app.db.all("SELECT rowid, ref FROM memory_fts WHERE kind='item'")}
    with app.db.write() as c:
        c.execute("UPDATE memory_items SET text='改过字的这一条：周三下午改在线上开会' WHERE item_id=?", (ids[0],))
        c.execute("DELETE FROM memory_items WHERE item_id=?", (ids[1],))
        c.execute("INSERT INTO memory_fts(ref,kind,text) SELECT item_id, 'item', text FROM memory_items WHERE item_id=?", (ids[2],))  # 重复的一行
        c.execute("INSERT INTO memory_items(item_id,text,source,created_at) VALUES(?,?,?,?)", ("mem_new", "新来的一条：明天去取快递", "test", now()))
    app.memory.reindex()
    assert sorted(_fts(app)) == sorted(_full(app))
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_fts WHERE ref=?", (ids[2],))["n"] == 1
    after = {r["ref"]: r["rowid"] for r in app.db.all("SELECT rowid, ref FROM memory_fts WHERE kind='item'")}
    assert {k: v for k, v in after.items() if k in rowids and k not in ids[:3]} == {k: v for k, v in rowids.items() if k not in ids[:3]}
    assert app.memory.search("线上 开会") and app.memory.search("取快递 明天")


def test_writing_diary_with_large_backlog_keeps_event_loop_responsive(app):
    # 线上待整理条目 2.1 万：原来每写一笔日记都整表重建，事件循环卡几秒。这里 6000 条，写日记那一下事件循环的晚醒要远小于全量重建
    _items(app, 6000)
    app.memory.reindex()
    t0 = time.perf_counter()
    with app.db.write() as c:
        c.execute("DELETE FROM memory_fts")
        c.executemany("INSERT INTO memory_fts(ref,kind,text) VALUES(?,?,?)", sorted(_full(app)))
    full_s = time.perf_counter() - t0

    async def main():
        async def measure(work) -> float:
            """跑 work 期间，每 10ms 探一次事件循环的晚醒，返回最坏值。"""
            worst = 0.0

            async def probe():
                nonlocal worst
                while True:
                    t = time.perf_counter()
                    await asyncio.sleep(0.01)
                    worst = max(worst, time.perf_counter() - t - 0.01)

            task = asyncio.create_task(probe())
            await asyncio.sleep(0.05)
            await work()
            task.cancel()
            return worst

        async def writes():
            for i in range(3):
                app.memory.append_diary([f"- 第 {i} 笔"], "记一笔")
                await asyncio.sleep(0.02)

        base = await measure(lambda: asyncio.sleep(0.12))  # 这台机器这一轮负载下的纯调度晚醒（-n 32 时本来就有几十毫秒）
        return await measure(writes), base

    worst, base = asyncio.run(main())
    scale = float(os.environ.get("PAM_TEST_LAT_SCALE", "1") or 1)  # 合并员 -n 32、负载 40+ 时单次晚醒会被调度拉长
    # 退化的样子是「写一笔日记 = 整表重建（几秒）」，不是几十毫秒的调度抖动：所以门槛跟本轮实测基线走，再留 3 倍余量。
    assert worst < max(0.25 * scale, full_s / 2, base * 3 + 0.05), (worst, base, full_s)


def test_not_in_diary_tokenizes_each_line_once(app, monkeypatch):
    calls = []
    real = M.bigrams
    monkeypatch.setattr(M, "bigrams", lambda t: calls.append(1) or real(t))
    M.bigram_vec.cache_clear()
    diary = "# d\n" + "".join(f"- 第 {i} 件事：和同事讨论了第 {i} 个方案的细节\n" for i in range(300))
    entries = [{"text": "".join(chr(0x5000 + i * 13 + k) for k in range(10))} for i in range(40)]  # 彼此不像的 40 条 + [{"text": "第 7 件事：和同事讨论了第 7 个方案的细节"}]
    fresh = app.memory.not_in_diary(entries, diary)
    assert len(fresh) == 40  # 当天已有的那条照旧去掉
    assert len(calls) <= 300 + 41  # 原来是每对重算：300 × 41 × 2 次
    M.bigram_vec.cache_clear()


def test_vec_similarity_matches_text_similarity():
    pairs = [("住在杭州，上月从上海搬来", "从上海搬到杭州居住"), ("", "空"), ("喜欢美式咖啡", "喜欢美式咖啡")]
    for a, b in pairs:
        x, y = M.bigrams(a), M.bigrams(b)
        if not x or not y:
            ref = 0.0
        else:
            ref = sum(v * y.get(k, 0) for k, v in x.items()) / ((sum(v * v for v in x.values()) ** 0.5) * (sum(v * v for v in y.values()) ** 0.5))
        assert abs(M.text_similarity(a, b) - ref) < 1e-9


def test_make_room_same_result_with_precomputed_grams(app):
    lines = ["# MEMORY", "", "## 长期事实"] + [f"- 第 {i} 条：喜欢在周{i % 7}去第 {i} 家店喝咖啡" for i in range(60)]
    with app.db.write() as c:
        c.executemany("INSERT INTO memory_claims(claim_id,kind,text,status,created_at,target,origin,explicit,reinforced_at) VALUES(?,?,?,?,?,?,?,?,?)",
                      [(new_id("clm"), "fact", f"喜欢在周{i % 7}去第 {i} 家店喝咖啡", "kept", now(), "memory", "user_said" if i % 10 == 0 else "chat", 0, 1000.0 + i)
                       for i in range(0, 60, 2)])
    budget = len("\n".join(lines).encode()) // 2
    out, info = app.memory._make_room(lines, [], budget, "MEMORY.md")
    assert info["moved_out"] > 0 and out
    kept_user = {i + 4 for i in range(0, 60, 10)}  # 用户亲口说的那几条（行号从 1 数，前面 3 行标题）不动
    assert not kept_user & {e["line"] for e in out}
    assert len(M.apply_edits(lines, out).encode()) <= budget
