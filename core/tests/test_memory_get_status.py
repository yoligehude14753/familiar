"""memory.get / memory.read 与脱敏、墓碑：按编号读一条记忆时，旧说法不能当现状回去，忘掉 / 撤回的根本读不回来。
原来 read() 的 claim 兜底只取 text / source / quote：不列 status，一条被取代（superseded）或已过期（expired）的旧说法
直接以「原文」的样子返回，模型看不出来它是旧的（检索面倒是带 status，两条路口径不一致）。
反向守卫：现状（kept / demoted / pending）照旧原样读出，不多一句；item id 照旧读得回来；墓碑与 forgotten 两道都挡。
用法：cd core && .venv/bin/python -m pytest tests/test_memory_get_status.py -q
"""
from __future__ import annotations

import time


def add_claim(app, cid, text, *, status="kept", kind="fact", quote="", supersedes=None, cleared=False) -> None:
    t = time.time()
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,created_at,target,origin,confidence,"
                  "hypothesis,explicit,first_seen,reinforced_at,supersedes_claim_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (cid, kind, "" if cleared else text, "x", quote, status, t, "memory", "user_said",
                   0.8, 0, 1, t, t, supersedes))


def add_item(app, iid, text) -> None:
    with app.db.write() as c:
        c.execute("INSERT INTO memory_items(item_id, text, source, created_at, consolidated) VALUES(?,?,?,?,1)",
                  (iid, text, "screen", time.time()))


# ---------- ① 旧说法：读得到，但带着「不是现状」 ----------
def test_get_superseded_is_labelled(app):
    add_claim(app, "clm_old", "他的手机号是 13900000000", status="superseded")
    found = app.memory.read("clm_old")
    assert found and found["kind"] == "claim"
    assert "13900000000" in found["text"]  # 旧说法本身照给（「以前是这么说的」是判断变了的依据）
    assert "旧说法" in found["text"] and "已被更新的说法取代" in found["text"] and "不是现状" in found["text"]
    assert app.memory.get("clm_old") == found["text"]


def test_get_expired_is_labelled(app):
    add_claim(app, "clm_due", "房租 15 号交", status="expired")
    text = app.memory.get("clm_due")
    assert "旧说法" in text and "已过期" in text and "不是现状" in text


def test_get_retracted_is_hidden(app):
    add_claim(app, "clm_ret", "他在准备搬家", status="retracted")
    assert app.memory.get("clm_ret") is None


def test_current_claim_reads_plain(app):
    """反向守卫：现状不加任何尾巴（别把「不是现状」这句贴到每一条上）。"""
    add_claim(app, "clm_now", "他现在的手机号是 13800000000", status="kept")
    text = app.memory.get("clm_now")
    assert text.startswith("他现在的手机号是 13800000000")
    assert "旧说法" not in text and "不是现状" not in text


# ---------- ② 忘掉 / 撤回的：按编号也读不回来 ----------
def test_get_forgotten_returns_none(app):
    add_claim(app, "clm_gone", "", status="forgotten", cleared=True)
    assert app.memory.read("clm_gone") is None and app.memory.get("clm_gone") is None


def test_get_tombstoned_returns_none(app):
    """墓碑点过名的编号：换库 / 恢复旧备份把行带回来、状态还是有效的，也读不回来（与检索面同一道闸）。"""
    add_claim(app, "clm_tomb", "他在城西租房，月租 5800", status="kept")
    with app.db.write() as c:
        c.execute("INSERT OR REPLACE INTO forget_tombstones(tombstone_id, kind, term, claim_id, category, label, created_at)"
                  " VALUES(?,?,?,?,?,?,?)", ("tb_test", "claim", "城西租房", "clm_tomb", "memory", "", time.time()))
    assert app.memory.read("clm_tomb") is None and app.memory.get("clm_tomb") is None


def test_indexed_superseded_read_is_labelled(app):
    """同一条旧说法进了 memory_fts（重建残留 / 换库带回来）：走索引那条路也要带旧说法标记，不能只给正文。"""
    add_claim(app, "clm_idx_old", "他的车牌是 苏E12345", status="superseded")
    with app.db.write() as c:
        c.executemany("INSERT INTO memory_fts(ref,kind,text) VALUES(?,?,?)", [("clm_idx_old", "claim", "他的车牌是 苏E12345")])
    text = app.memory.get("clm_idx_old")
    assert "苏E12345" in text and "已被更新的说法取代" in text


def test_indexed_forgotten_read_returns_none(app):
    add_claim(app, "clm_idx_gone", "", status="forgotten", cleared=True)
    with app.db.write() as c:
        c.executemany("INSERT INTO memory_fts(ref,kind,text) VALUES(?,?,?)", [("clm_idx_gone", "claim", "不该漏出来的正文")])
    assert app.memory.read("clm_idx_gone") is None


# ---------- ③ 观察条目 id 照旧读得回来（第 3 档给的就是 item id）----------
def test_get_item_id_still_reads(app):
    add_item(app, "mem_shot", "截图：2026-12-09 G1974 次列车 苏州—成都东 09:12 开")
    found = app.memory.read("mem_shot")
    assert found and found["kind"] == "item" and found["text"].startswith("截图：")
    assert app.memory.get("mem_shot") == found["text"]


def test_missing_claim_source_is_not_read_back_from_index(app):
    with app.db.write() as c:
        c.execute("INSERT INTO memory_fts(ref, kind, text) VALUES('clm_deleted', 'claim', '海棠花园 月租七千')")
    assert app.memory.get("clm_deleted") is None
    assert not app.memory.search("海棠花园 月租")


def test_forbidden_terms_filter_item_quote_and_file_lines(app):
    from pam.mem import forget_block

    add_claim(app, "clm_quote", "他曾经到过城南", quote="在海棠花园")
    add_item(app, "mem_hidden", "海棠花园 停车费")
    app.ws.write("MEMORY.md", "第一行\n海棠花园 停车费\n最后一行\n")
    with app.db.write() as c:
        forget_block.add(c, ["海棠花园"], label="住址")
    assert app.memory.read("clm_quote") is None
    assert app.memory.read("mem_hidden") is None
    assert not app.memory.search("海棠花园 停车费")
    assert app.memory.read("MEMORY.md")["text"].splitlines() == ["第一行", "", "最后一行"]


def test_hidden_chat_is_never_a_reference_or_neighbor(app):
    sid = app.session_store.new_session("side")
    visible = app.session_store.add_message(sid, "user", "花园里有月季", created_at=1)
    for i, raw in enumerate(['{"hidden" : true}', '{"hidden":1}'], start=2):
        mid = app.session_store.add_message(sid, "assistant", "花园里的隐藏内容", created_at=i)
        with app.db.write() as c:
            c.execute("UPDATE messages SET meta=? WHERE message_id=?", (raw, mid))
        assert app.memory.read(f"chat:{mid}") is None
    assert "隐藏内容" not in app.memory.get(f"chat:{visible}")
    assert [h["ref"] for h in app.memory.search_chat(["花园"], 10)] == [f"chat:{visible}"]
