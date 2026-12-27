# 观察原文、索引一致性和遗忘边界，使用合成记录。
# 用法：cd core && .venv/bin/python -m pytest tests/test_memory_item_index.py
# 依赖：Core 的 app 临时库夹具与 pytest。
from __future__ import annotations

import time

import pytest

import pam.mem.memory as memory_mod


def add_items(app, texts: list[str], *, source="screen", consolidated=1) -> list[str]:
    """一批观察条目（截图 / 通知 / 文件里读到的）。默认 consolidated=1：整理过的也进同一份 memory_fts（角色 item）。"""
    first = app.db.one("SELECT COUNT(*) AS n FROM memory_items")["n"]
    ids = [f"mem_it_{first + i}" for i in range(len(texts))]
    t = time.time()
    with app.db.write() as c:
        c.executemany("INSERT INTO memory_items(item_id, text, source, created_at, consolidated) VALUES(?,?,?,?,?)",
                      [(i, x, source, t, consolidated) for i, x in zip(ids, texts)])
    return ids


def add_claim(app, cid, text, *, status="kept", kind="fact") -> None:
    from pam.mem.memory import bigram_tokens

    cols = {r["name"] for r in app.db.all("PRAGMA table_info(memory_fts)")}
    t = time.time()
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,created_at,target,origin,confidence,"
                  "hypothesis,explicit,first_seen,reinforced_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (cid, kind, text, "x", "", status, t, "memory", "user_said", 0.8, 0, 1, t, t))
        if {"topic", "bigrams"} <= cols:
            c.execute("INSERT INTO memory_fts(ref,kind,text,topic,bigrams) VALUES(?,?,?,?,?)",
                      (cid, "claim", text, "", bigram_tokens(text)))
        else:
            c.executemany("INSERT INTO memory_fts(ref,kind,text) VALUES(?,?,?)", [(cid, "claim", text)])


def item_refs(hits: list[dict]) -> list[tuple[str, int]]:
    return [(h["ref"], h["hits"]) for h in hits if h["kind"] == "item"]


def test_single_generic_term_does_not_promote_history(app):
    add_items(app, ["咖啡店会员积分月底过期"])
    app.memory.reindex()
    assert not item_refs(app.memory.search("咖啡店"))
    assert item_refs(app.memory.search("咖啡店 积分"))


def test_deleted_item_and_reused_rowid(app):
    old = add_items(app, ["旧场馆 路线变更"], consolidated=0)[0]
    app.memory.reindex()
    rid = app.db.one("SELECT rowid AS id FROM memory_items WHERE item_id=?", (old,))["id"]
    with app.db.write() as c:
        c.execute("DELETE FROM memory_items WHERE item_id=?", (old,))
        c.execute("INSERT INTO memory_items(rowid,item_id,text,created_at,consolidated) VALUES(?, 'new', '新场馆 营业时间', 1, 1)", (rid,))
    assert app.memory.get(old) is None
    assert not item_refs(app.memory.search("新场馆 营业"))  # 还没 reindex：新条目不能从旧索引/旧源复活
    app.memory.reindex()
    assert not item_refs(app.memory.search("旧场馆 路线"))
    assert item_refs(app.memory.search("新场馆 营业")) == [("new", 2)]
    app.memory.reindex()
    assert app.db.one("SELECT 1 FROM memory_fts WHERE ref=?", (old,)) is None


def test_changed_text_and_same_id_is_not_stale(app):
    iid = add_items(app, ["旧场馆 路线变更"], consolidated=0)[0]
    app.memory.reindex()
    with app.db.write() as c:
        c.execute("UPDATE memory_items SET text='新场馆 营业时间' WHERE item_id=?", (iid,))
    assert app.memory.get(iid) == "新场馆 营业时间"
    assert not item_refs(app.memory.search("旧场馆 路线变更"))
    app.memory.reindex()
    assert item_refs(app.memory.search("新场馆 营业时间"))[0][0] == iid


def test_old_match_not_hidden_by_newer_unrelated_rows(app):
    old = add_items(app, ["高铁 出行记录"])[0]
    add_items(app, [f"取件通知 {n}" for n in range(210)])
    app.memory.reindex()
    assert item_refs(app.memory.search("高铁 出行")) == [(old, 2)]


@pytest.mark.parametrize("state", ["blocked_secret", "dropped_judge"])
def test_rejected_observation_hidden_while_index_is_stale(app, state):
    iid = add_items(app, ["体检报告 复查预约"], consolidated=0)[0]
    app.memory.reindex()
    with app.db.write() as c:
        c.execute("UPDATE memory_items SET consolidated=1, consolidation_state=? WHERE item_id=?", (state, iid))
    assert app.memory.read(iid) is None
    assert not item_refs(app.memory.search("体检报告 复查"))


def test_reindex_after_forget_does_not_restore_stale_source(app):
    from contextlib import contextmanager

    iid = add_items(app, ["海棠花园 停车费"], consolidated=0)[0]
    cid = "clm_old_rent"
    add_claim(app, cid, "老房东 月租六千")
    with app.db.write() as c:
        c.execute("DELETE FROM memory_fts WHERE ref=?", (cid,))

    @contextmanager
    def write():
        with app.db.write() as c:
            c.execute("DELETE FROM memory_items WHERE item_id=?", (iid,))
            c.execute("UPDATE memory_claims SET status='forgotten', text='' WHERE claim_id=?", (cid,))
            yield c

    def read(sql, args=()):
        return [tuple(r.values()) for r in app.db.all(sql, args)]

    rows = memory_mod.index_rows(app.ws.root, (), read)
    memory_mod.sync_index(rows, read, write, 100)
    assert not app.db.all("SELECT ref FROM memory_fts WHERE ref IN (?,?)", (iid, cid))


def test_noise_cap_and_order_unchanged(app):
    """反向守卫：名额上限、条目优先的顺序都不动——条目占 top_k 的比例照旧不超过一半。"""
    add_claim(app, "clm_bill", "他的信用卡账单金额是 ¥1042.20，最后还款日是 2026-11-25")
    add_items(app, [f"信用卡账单金额 还款日 截图观察 第 {i} 张" for i in range(12)])
    app.memory.reindex()
    hits = app.memory.search("信用卡 账单金额", top_k=8)
    refs = [h["ref"] for h in hits]
    assert refs[0] == "clm_bill"  # 条目（claim）优先
    assert len(refs) == len(set(refs))
    assert 1 <= sum(1 for h in hits if h["kind"] == "item") <= 8 // 2


def test_world_item_is_a_clue_not_an_index_hit(app):
    """单一投影：已整理的观察也进 memory_fts，但角色恒为 item、档位恒为 item（补充档，不挤占 claim 名额）。"""
    ids = add_items(app, ["体检报告：血脂偏高，三个月后复查"], source="screen")
    app.memory.reindex()
    found = {h["ref"]: h for h in app.memory.search("体检 血脂")}
    assert ids[0] in found
    assert found[ids[0]]["kind"] == "item" and found[ids[0]]["tier"] == "item"
    assert app.db.one("SELECT kind FROM memory_fts WHERE ref=?", (ids[0],)) == {"kind": "item"}


@pytest.mark.parametrize("q", ["8月", "15号", "30元", "2小时"])
def test_quantity_alone_is_not_two_independent_terms(app, q):
    add_items(app, ["8月 15号 停车费 30元 2小时"])
    assert not item_refs(app.memory.search(q))


@pytest.mark.parametrize("q", ["8月 账单", "15号 房租", "30元 停车费"])
def test_number_unit_terms_feed_item_tier(app, q):
    """数字 + 量词合成一个词之后，条目档也认得：两个检索词齐了才命中（8月 / 15号 / 30元 单独一个词不触发）。"""
    add_items(app, ["8月账单 ¥55.00 最后还款日 15号", "停车费 30元 一小时，可以开发票", "房租 15号 交，6200 一个月"])
    app.memory.reindex()
    assert item_refs(app.memory.search(q, top_k=8))
