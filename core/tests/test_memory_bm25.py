# 记忆检索排序（BM25）：≥3 字检索词按 FTS5 bm25() 排（取相反数 × 日记降权），2 字中文词靠 LIKE 补充、排在 BM25 结果后且去重，
# 同分时条目排在日记、文件分块前面。直接往 memory_fts 写行，排除整理 / 重建索引的影响；全部假数据。
from __future__ import annotations


def put_rows(app, rows: list[tuple[str, str, str]]) -> None:
    from pam.mem.memory import bigram_tokens

    cols = {r["name"] for r in app.db.all("PRAGMA table_info(memory_fts)")}
    with app.db.write() as c:
        if {"topic", "bigrams"} <= cols:
            c.executemany("INSERT INTO memory_fts(ref,kind,text,topic,bigrams) VALUES(?,?,?,?,?)",
                          [(ref, kind, text, "", bigram_tokens(text)) for ref, kind, text in rows])
        else:
            c.executemany("INSERT INTO memory_fts(ref,kind,text) VALUES(?,?,?)", rows)


def test_more_relevant_ranks_first_by_bm25(app):
    """两条各命中一个检索词（旧算法「命中词个数」打平），BM25 按词的稀有度把罕见词那条排前。"""
    common = [(f"MEMORY.md#{i}", "file", f"weekend hiking trip number {i}") for i in range(6)]
    put_rows(app, common + [("MEMORY.md#99", "file", "bought a kayak last spring")])
    hits = app.memory.search("kayak hiking")
    assert hits[0]["ref"] == "MEMORY.md#99"
    assert all(h["tier"] == "bm25" for h in hits) and hits[0]["score"] > hits[1]["score"] > 0
    assert [h["score"] for h in hits] == sorted((h["score"] for h in hits), reverse=True)


def test_two_char_words_fall_back_to_like_after_bm25(app):
    put_rows(app, [("MEMORY.md#1", "file", "房东说下个月要涨租"), ("MEMORY.md#2", "file", "押金退还要等一周，房东也同意了")])
    only_short = app.memory.search("房东")
    assert {h["ref"] for h in only_short} == {"MEMORY.md#1", "MEMORY.md#2"} and all(h["tier"] == "like" for h in only_short)
    hits = app.memory.search("房东 押金退还")
    assert [h["ref"] for h in hits] == ["MEMORY.md#2", "MEMORY.md#1"]  # BM25 命中的在前，只靠 2 字词 LIKE 命中的在后
    assert [h["tier"] for h in hits] == ["bm25", "like"]  # 同一行不在两档里各出一次


def test_diary_decay_still_multiplies_bm25(app):
    today = app.memory.today()
    put_rows(app, [("memory/2020-01-01.md#0", "diary", "- 周末去游泳馆训练"), (f"memory/{today}.md#0", "diary", "- 周末去游泳馆训练")])
    hits = app.memory.search("游泳馆")
    assert [h["ref"] for h in hits] == [f"memory/{today}.md#0", "memory/2020-01-01.md#0"]
    assert hits[0]["tier"] == hits[1]["tier"] == "bm25" and 0 < hits[1]["score"] < hits[0]["score"] * 0.01  # 老日记降权到几乎为 0


def test_same_score_claim_comes_first(app):
    # 用当天日记（降权=1）而不是 MEMORY.md 分块：分块被条目覆盖时 _covered_chunks 会把它去掉。
    # FTS5 的 bm25() 按整行（含 ref、kind 列）的长度归一化，所以条目 id 取和日记 ref 一样长，两行才真正同分
    diary_ref = f"memory/{app.memory.today()}.md#0"
    claim_id = "clm_" + "t" * (len(diary_ref) - 4)
    with app.db.write() as c:  # 索引只负责排序，条目必须有仍然可见的来源。
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,status,created_at) VALUES(?, 'fact', ?, 'kept', 1)",
                  (claim_id, "喜欢喝手冲咖啡"))
    put_rows(app, [(diary_ref, "diary", "喜欢喝手冲咖啡"), (claim_id, "claim", "喜欢喝手冲咖啡")])
    hits = app.memory.search("手冲咖啡")
    assert hits[0]["score"] == hits[1]["score"] and [h["ref"] for h in hits] == [claim_id, diary_ref]
    many = app.memory.search_many(["手冲咖啡", "手冲"])
    assert many[0]["ref"] == claim_id and many[0]["tier"] == "bm25"


def test_ref_column_does_not_match(app):
    """日记的 ref 里有「memory」：查「memory」只该命中正文里有这个词的行。"""
    put_rows(app, [(f"memory/{app.memory.today()}.md#0", "diary", "周末去爬山"), ("MEMORY.md#3", "file", "the memory palace trick")])
    assert [h["ref"] for h in app.memory.search("memory")] == ["MEMORY.md#3"]
