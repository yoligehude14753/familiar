# W3-T3：单一 memory_fts 投影 + bigram 列（2 字中文命中不再扫 memory_items 全表 LIKE）。
# 跑：core/.venv/bin/python -m pytest core/tests/test_wave3_memory_fts_bigram.py -q
from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager

import pytest

import pam.mem.memory as M
from pam.mem import forget_run


def _ensure_v3(app):
    """隔离夹具若还是 pre-v3 三列表（没有 topic/bigrams），按 T1 的 v3 契约补成五列，专门测 v3 路径。"""
    cols = {r["name"] for r in app.db.all("PRAGMA table_info(memory_fts)")}
    if not {"topic", "bigrams"} <= cols:
        with app.db.write() as c:
            c.execute("DROP TABLE memory_fts")
            c.execute("CREATE VIRTUAL TABLE memory_fts USING fts5(ref, kind, text, topic, bigrams, tokenize='trigram')")


def _add_claim(app, cid, text, *, status="kept", topic=None, kind="fact", at=None):
    t = at if at is not None else time.time()
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,created_at,target,origin,confidence,"
                  "hypothesis,explicit,first_seen,reinforced_at,topic) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (cid, kind, text, "x", "", status, t, "memory", "user_said", 0.8, 0, 1, t, t, topic))


def _add_item(app, iid, text, *, state="extracted", consolidated=1):
    with app.db.write() as c:
        c.execute("INSERT INTO memory_items(item_id,text,source,created_at,consolidated,consolidation_state)"
                  " VALUES(?,?,?,?,?,?)", (iid, text, "screen", time.time(), consolidated, state))


def _spy_sql(app, monkeypatch):
    seen: list[str] = []
    real_all = app.db.all

    def spy(sql, args=()):
        seen.append(sql + " || " + repr(args))
        return real_all(sql, args)

    monkeypatch.setattr(app.db, "all", spy)
    return seen


def test_bigram_recall_hits_single_index_without_any_like_scan(app, monkeypatch):
    _ensure_v3(app)
    _add_claim(app, "clm_landlord", "房东同意押金下周退", status="kept")
    _add_claim(app, "clm_hotel", "韩彬确认高级双床房补贴后要付款", status="kept", topic="酒店预订")
    _add_item(app, "mem_target", "房东说押金下周退", state="extracted")
    _add_item(app, "mem_noise", "物业通知：周六检修电梯", state="extracted")
    with app.db.write() as c:  # 铺一批噪声，证明候选不是靠全表扫出来的
        c.executemany("INSERT INTO memory_items(item_id,text,source,created_at,consolidated,consolidation_state) VALUES(?,?,?,?,?,?)",
                      [(f"mem_bg_{i}", f"第 {i} 条无关观察：超市牛奶打折", "screen", time.time(), 1, "extracted") for i in range(300)])
    app.memory.reindex()

    seen = _spy_sql(app, monkeypatch)
    # 2 字中文单查：claim 直接经 bigrams 列命中（tier=like），不扫 memory_items
    hits = {h["ref"]: h for h in app.memory.search("房东", top_k=8)}
    assert "clm_landlord" in hits and hits["clm_landlord"]["tier"] == "like"
    sql = "\n".join(seen).lower()
    assert " like " not in sql and "%房东%" not in sql
    assert any("memory_fts" in s.lower() and "match" in s.lower() and "bigrams" in s.lower() for s in seen)

    # 2 字中文双词：观察条目（item 档）经同一 bigrams 列召回，要求命中 ≥2 词
    seen.clear()
    hits = {h["ref"]: h for h in app.memory.search("房东 押金", top_k=8)}
    assert hits["mem_target"]["kind"] == "item" and hits["mem_target"]["tier"] == "item" and hits["mem_target"]["hits"] == 2
    sql = "\n".join(seen).lower()
    assert not any(" like " in s.lower() for s in seen)
    assert not any("like" in s.lower() and ("memory_items" in s.lower() or "memory_claims" in s.lower()) for s in seen)

    # 2 字中文只在 topic 里：同一个 bigrams 投影也命中（正文没有「酒店」两个字）
    topic_hits = {h["ref"]: h for h in app.memory.search("酒店", top_k=8)}
    assert "clm_hotel" in topic_hits and "酒店" not in "韩彬确认高级双床房补贴后要付款"


def test_single_projection_covers_old_claims_and_retained_items_only(app):
    _ensure_v3(app)
    _add_claim(app, "clm_live", "他的图书馆借书证快到期", status="kept", topic=" 借书   证件 ")
    _add_claim(app, "clm_old", "他以前的图书馆借书证到期了", status="superseded")
    _add_claim(app, "clm_exp", "他过期的图书馆借书证", status="expired")
    _add_claim(app, "clm_gone", "被忘掉的图书馆借书证", status="forgotten")
    _add_item(app, "mem_keep", "图书馆借书证 到期提醒", state="extracted", consolidated=1)
    _add_item(app, "mem_secret", "图书馆借书证 密码 123456", state="blocked_secret", consolidated=1)
    _add_item(app, "mem_drop", "图书馆借书证 无关内容", state="dropped_judge", consolidated=1)
    app.ws.write("MEMORY.md", "# MEMORY\n\n## 长期事实\n- 图书馆借书证在钱包里\n")
    diary = f"memory/{app.memory.today()}.md"
    app.ws.write(diary, f"# {app.memory.today()}\n- 图书馆借书证续期\n")
    app.ws.write("memory/people/老王.md", "# 老王\n- 图书馆借书证\n")
    app.ws.write("memory/groups/项目组.md", "# 项目组\n- 图书馆借书证\n")
    app.memory.reindex()

    rows = {r["ref"]: r for r in app.db.all("SELECT ref, kind, text, topic, bigrams FROM memory_fts")}
    assert rows["clm_live"]["kind"] == "claim" and rows["clm_live"]["topic"] == "借书 证件"
    assert "~借书~" in rows["clm_live"]["bigrams"] and "~证件~" in rows["clm_live"]["bigrams"]
    assert rows["clm_live"]["text"] == "他的图书馆借书证快到期"
    assert rows["clm_old"]["kind"] == "claim" and rows["clm_exp"]["kind"] == "claim"  # 旧说法也在同一投影里
    assert "clm_gone" not in rows
    assert rows["mem_keep"]["kind"] == "item"  # 整理过的 item 也在同一个索引里
    assert "mem_secret" not in rows and "mem_drop" not in rows  # blocked_secret / dropped_judge 不进
    assert rows["MEMORY.md#0"]["kind"] == "file" and rows["MEMORY.md#0"]["topic"] == ""
    assert rows[f"{diary}#0"]["kind"] == "diary"
    assert rows["memory/people/老王.md#0"]["kind"] == "person"
    assert rows["memory/groups/项目组.md#0"]["kind"] == "group"
    assert {r["kind"] for r in rows.values()} <= {"claim", "item", "file", "diary", "person", "group"}

    # 旧说法要 ≥2 个检索词才回流（old 档）；单个词仍只给现状
    old = [h for h in app.memory.search("图书馆 借书证", top_k=8) if h["ref"] == "clm_old"]
    assert old and old[0]["tier"] == "old" and old[0]["status"] == "superseded"
    assert "clm_old" not in [h["ref"] for h in app.memory.search("图书馆", top_k=8)]
    # 被拦下的观察条目读不到也搜不到
    assert "mem_secret" not in {h["ref"] for h in app.memory.search("图书馆 借书证", top_k=8)}
    assert app.memory.read("mem_secret") is None

    # index_rows 五元组口径与 rebuild_index 的 claim/item 投影一致；sync_index 幂等且不动未变行 rowid
    read = lambda sql, args=(): [tuple(r.values()) for r in app.db.all(sql, args)]  # noqa: E731
    rows5 = M.index_rows(app.ws.root, [diary], read)
    assert rows5 and all(len(r) == 5 for r in rows5)
    assert any(r[0] == "clm_live" and r[3] == "借书 证件" and r[4] == rows["clm_live"]["bigrams"] for r in rows5)
    pre = {r["ref"]: r["rowid"] for r in app.db.all("SELECT rowid, ref FROM memory_fts WHERE kind IN ('claim','item')")}
    app.memory.reindex()
    post = {r["ref"]: r["rowid"] for r in app.db.all("SELECT rowid, ref FROM memory_fts WHERE kind IN ('claim','item')")}
    assert pre == post
    with app.db.write() as c:
        n = M.rebuild_index(c)
    assert n >= 4
    rebuilt = {r["ref"]: r for r in app.db.all("SELECT ref, kind, text, topic, bigrams FROM memory_fts")}
    assert rebuilt["clm_old"]["bigrams"] == rows["clm_old"]["bigrams"]
    assert rebuilt["mem_keep"]["kind"] == "item" and "mem_secret" not in rebuilt
    # 重建 claims/items 不能把 MEMORY.md / 日记 / 人物 / 群组分块清掉
    for ref, kind in (("MEMORY.md#0", "file"), (f"{diary}#0", "diary"), ("memory/people/老王.md#0", "person"),
                      ("memory/groups/项目组.md#0", "group")):
        assert rebuilt[ref]["kind"] == kind and rebuilt[ref]["text"] == rows[ref]["text"]


def test_legacy_pre_v3_schema_still_works_gracefully(app):
    # 显式退回 pre-v3 三列表（没有 topic/bigrams 列）：检索 / 重建不能炸，2 字查询走索引表内 LIKE 兜底。
    with app.db.write() as c:
        c.execute("DROP TABLE memory_fts")
        c.execute("CREATE VIRTUAL TABLE memory_fts USING fts5(ref, kind, text, tokenize='trigram')")
    _add_claim(app, "clm_legacy", "房东同意下周退押金", status="kept")
    _add_item(app, "mem_legacy", "房东说押金下周退", state="extracted")
    app.memory.reindex()
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_fts WHERE kind='claim'")["n"] == 1
    hits = {h["ref"]: h for h in app.memory.search("房东", top_k=8)}
    assert "clm_legacy" in hits and hits["clm_legacy"]["tier"] == "like"
    with app.db.write() as c:
        assert M.rebuild_index(c) == 2
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_fts WHERE kind='item'")["n"] == 1


def test_norm_text_and_bigram_token_padding():
    assert M.norm_text("  ＡＢＣ，咖啡-1号_ ") == "abc咖啡1号"
    grams = M.bigram_tokens("咖啡 店")
    assert "~咖啡~" in grams and "~啡店~" in grams and "~店~" not in grams
    assert grams.split() == sorted(set(grams.split()))
    assert M.bigram_tokens("") == "" and M.bigram_tokens("咖啡店") != ""
    # 2 字查询构造的 token 与投影里的 token 完全一致
    assert f"~{M.norm_text('房东')}~" in M.bigram_tokens("房东同意押金下周退")


def test_normalized_bigram_recall_handles_punctuation_fullwidth_space_and_mixed(app):
    _ensure_v3(app)
    _add_claim(app, "clm_punct", "周末去咖啡-店坐了一会儿", status="kept")
    _add_claim(app, "clm_full", "ＡＢＣ咖啡的营业时间是九点", status="kept")
    _add_claim(app, "clm_space", "地址 信息 记在旧本子上", status="kept")
    _add_claim(app, "clm_cpan", "系统装在C盘里", status="kept")
    _add_claim(app, "clm_floor", "会议室在3楼", status="kept")
    _add_item(app, "mem_punct_item", "咖啡-店 会员积分 月底过期", state="extracted")
    app.memory.reindex()

    hits = {h["ref"]: h for h in app.memory.search("咖啡店", top_k=8)}
    assert "clm_punct" in hits and hits["clm_punct"]["tier"] == "bm25"
    assert "clm_full" in {h["ref"] for h in app.memory.search("ABC", top_k=8)}
    assert "clm_full" in {h["ref"] for h in app.memory.search("ＡＢＣ", top_k=8)}
    assert "clm_space" in {h["ref"] for h in app.memory.search("址信", top_k=8)}
    cpan = {h["ref"]: h for h in app.memory.search("C盘", top_k=8)}
    assert "clm_cpan" in cpan and cpan["clm_cpan"]["tier"] == "like"
    assert "clm_floor" in {h["ref"] for h in app.memory.search("3楼", top_k=8)}
    item_hits = {h["ref"]: h for h in app.memory.search("咖啡店 积分", top_k=8)}
    assert item_hits.get("mem_punct_item", {}).get("kind") == "item"
    assert item_hits["mem_punct_item"]["hits"] == 2
    assert M.query_terms("C盘") == ["c盘"]
    assert M.query_terms("3楼") == ["3楼"]
    assert M.query_terms("a咖") == ["a咖"]


def test_old_claim_topic_only_hits_are_returned(app):
    _ensure_v3(app)
    _add_claim(app, "clm_old_topic", "那条记录后来改过", status="superseded", topic="酒店预订")
    app.memory.reindex()
    old = [h for h in app.memory.search("酒店 预订", top_k=8) if h["ref"] == "clm_old_topic"]
    assert old and old[0]["tier"] == "old" and old[0]["status"] == "superseded"


def test_legacy_memory_items_without_state_keep_consolidated_rows(tmp_path):
    """老库 memory_items 没有 consolidation_state、整批 consolidated=1：index_rows / sync_index / forget 同一口径全保留。"""
    conn = sqlite3.connect(tmp_path / "legacy.db")
    try:
        conn.execute("CREATE TABLE memory_claims(claim_id TEXT PRIMARY KEY, text TEXT, topic TEXT, status TEXT)")
        conn.execute("CREATE TABLE memory_items(item_id TEXT PRIMARY KEY, text TEXT, source TEXT, created_at REAL,"
                     " consolidated INTEGER, source_ref TEXT, observed_at REAL, kind TEXT)")
        conn.execute("CREATE VIRTUAL TABLE memory_fts USING fts5(ref, kind, text, topic, bigrams, tokenize='trigram')")
        conn.execute("INSERT INTO memory_items(item_id, text, source, created_at, consolidated, source_ref, observed_at, kind)"
                     " VALUES('mem_legacy', '整理过的观察条目', 'screen', 1, 1, NULL, NULL, NULL)")
        conn.commit()

        def read(sql, args=()):
            return [tuple(r) for r in conn.execute(sql, args).fetchall()]

        @contextmanager
        def write():
            yield conn
            conn.commit()

        rows = M.index_rows(tmp_path, [], read)
        assert any(r[0] == "mem_legacy" and r[1] == "item" for r in rows)
        M.sync_index(rows, read, write, 10)
        assert conn.execute("SELECT COUNT(*) FROM memory_fts WHERE ref='mem_legacy' AND kind='item'").fetchone()[0] == 1

        M.forget(None, forget_run.ForgetScope(), cx=conn)
        assert conn.execute("SELECT COUNT(*) FROM memory_fts WHERE ref='mem_legacy' AND kind='item'").fetchone()[0] == 1
    finally:
        conn.close()
