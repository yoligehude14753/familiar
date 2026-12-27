# 每轮记忆注入按「本轮原话」排序（fix/memory-rank）：四类固定槽位之外补一节相关命中、7 天内的安排相关度优先、
# 注入留痕落真实 score / rank；灰度键 auto_hits.recall_by_query 关掉逐字节回旧行为。
# 对着的缺陷：E2E-C 同一句「成都……」的召回是昵称 + 2 条边界 + 发票/邮件/医疗/购药，8 条里 0 条成都；
# memory.search 那一轮 0 次调用；memory_recall_log.score 整列 NULL。
# 跑：cd core && uv run pytest tests/test_memory_rank_by_query.py
from __future__ import annotations

import time

from faithful import faithful
from pam.base import design

HOUR = 3600.0
DAY = 86400.0
Q = "成都的行程怎么安排"  # E2E-C 那句的同一形状：实体 + 要安排（原话留在会话里，memory_hits 从会话里取）
HEAD_ZH = "和这轮说的有关"


def add_claim(app, cid, text, *, kind="fact", status="kept", target="memory", at=None, salience=2, until=None, explicit=1):
    """直接写 claim + 索引行（绕开整理：这里只看注入怎么挑、怎么排）。"""
    from pam.mem.memory import bigram_tokens

    t = at if at is not None else time.time()
    cols = {r["name"] for r in app.db.all("PRAGMA table_info(memory_fts)")}
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,created_at,target,origin,confidence,"
                  "hypothesis,explicit,first_seen,reinforced_at,salience,topic,valid_until) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (cid, kind, text, "chat:main", "", status, t, target, "chat", 0.8, 0, explicit, t, t, salience, None, until))
        if {"topic", "bigrams"} <= cols:
            c.execute("INSERT INTO memory_fts(ref,kind,text,topic,bigrams) VALUES(?,?,?,?,?)",
                      (cid, "claim", text, "", bigram_tokens(text)))
        else:
            c.execute("INSERT INTO memory_fts(ref,kind,text) VALUES(?,?,?)", (cid, "claim", text))


def seed_e2e_c(app):
    """E2E-C 那份形状：昵称 + 2 条边界（进 USER.md / 边界的槽位）+ 5 条 7 天内的安排（发票、邮件、医疗、购药、牙医），
    成都那趟（clm_trip，已记住的事实）四个槽位都不收：旧行为 8 行里一条成都都没有。"""
    now = time.time()
    add_claim(app, "clm_nick", "他希望大家叫他「小何」", target="user", status="pending")  # 还没并进 USER.md：第一类槽位
    add_claim(app, "clm_bd1", "别主动提他前任", kind="boundary", status="pending")
    add_claim(app, "clm_bd2", "别在群里提他向公司投简历", kind="boundary", status="pending")
    for i, (cid, text) in enumerate([("clm_bill", "12 月 18 日之前把差旅发票交给财务"),
                                     ("clm_mail", "12 月 18 日回周敏那封关于年度体检的邮件"),
                                     ("clm_med", "12 月 19 日陪他母亲去复查甲状腺"),
                                     ("clm_medbuy", "12 月 19 日顺手买他常吃的那种维生素")]):
        add_claim(app, cid, text, kind="event", until=now + (i + 1) * HOUR)
    add_claim(app, "clm_dent", "12 月 19 日下午三点看牙", kind="event", until=now + 5 * HOUR)
    add_claim(app, "clm_trip", "12 月 21 日去成都出差三天，住高新区天府三街")
    # 已并入常用页的事实：四个槽位都不收它，只有按原话检索这一条路能把它带进来
    add_claim(app, "clm_cd_fact", "他在成都高新区的房子租到明年三月，房东姓周")
    app.session_store.add_message("main", "user", Q)


def section_lines(hits: str) -> list[str]:
    """把「和这轮说的有关」那一节拆成行（不含标题）。没有这一节就是空列表。"""
    if HEAD_ZH not in hits:
        return []
    body = hits.split(HEAD_ZH, 1)[1].split("\n", 1)[1].split("\n\n", 1)[0]  # 只到这一节结束（后面是四类那几节）
    return [ln for ln in body.split("\n") if ln.startswith("- [")]


# ---------- ① 原话里的「成都」把 trip claim 带进前 3 条（并且带进只有检索才够得着的那条） ----------
def test_query_puts_trip_claim_in_top3(app):
    seed_e2e_c(app)
    hits = app.agent.prompt.memory_hits("main", "")  # 不传 query：按会话里最后一条用户消息算（真实回合走的就是这条路）
    dash = [ln for ln in hits.split("\n") if ln.startswith("- [")]
    cd = [i for i, ln in enumerate(dash, 1) if "成都" in ln]
    assert cd and cd[0] <= 3, dash  # 成都进前 3 行（旧行为：8 行里一条都没有）
    lines = section_lines(hits)
    top3 = " ".join(lines[:3])
    assert lines and "clm_trip" in top3 and "clm_cd_fact" in top3, f"该有「和这轮说的有关」一节：{hits}"
    # 四类槽位照旧在：昵称、2 条边界
    assert "「小何」" in hits and "别主动提他前任" in hits and "别在群里提他向公司投简历" in hits


# ---------- ② 无关的 query：7 天内的安排仍然全按时间序 ----------
def test_unrelated_query_keeps_time_order(app):
    seed_e2e_c(app)
    old = [c["claim_id"] for c in app.memory.upcoming()]
    new = [c["claim_id"] for c in app.memory.upcoming(query="量子色动力学与规范场论")]
    assert new == old == ["clm_bill", "clm_mail", "clm_med", "clm_medbuy", "clm_dent"]  # 纯时间序，trip 照旧被 LIMIT 5 切掉
    assert app.memory.query_hits("量子色动力学与规范场论", top_k=3) == []
    hits = app.agent.prompt.memory_hits("main", "量子色动力学与规范场论")
    assert section_lines(hits) == [] and "成都" not in hits  # 没有命中就不加节，也不改四类


# ---------- ②b 有命中时：命中的那条排到 7 天内安排的最前面，其余照旧 ----------
def test_query_hit_jumps_ahead_in_upcoming(app):
    seed_e2e_c(app)
    assert [c["claim_id"] for c in app.memory.upcoming(query=Q)] == ["clm_bill", "clm_mail", "clm_med", "clm_medbuy", "clm_dent"]
    got = [c["claim_id"] for c in app.memory.upcoming(query="维生素")]  # 原话对得上时间排第 4 的那条
    assert got[0] == "clm_medbuy" and got[1:] == ["clm_bill", "clm_mail", "clm_med", "clm_dent"]  # 其余仍是时间序


# ---------- ③ 灰度关：逐字节回到旧行为 ----------
def test_gray_off_restores_old_behaviour(app, monkeypatch):
    seed_e2e_c(app)
    design.write_policy("memory", {"auto_hits": {"recall_by_query": False}})
    hits = app.agent.prompt.memory_hits("main", Q)
    dash = [ln for ln in hits.split("\n") if ln.startswith("- [")]
    assert section_lines(hits) == [] and "成都" not in hits and len(dash) == 8  # 那一节不出现，成都一条都不带（E2E-C 的旧样子）
    assert "「小何」" in hits and "别主动提他前任" in hits and "12 月 18 日之前把差旅发票交给财务" in hits  # 四类照旧
    assert [c["claim_id"] for c in app.memory.upcoming(query=Q)] == ["clm_bill", "clm_mail", "clm_med", "clm_medbuy", "clm_dent"]
    # 灰关也不去检索：不该为了「关了的功能」多付一次 memory.search
    def no_search(*a, **kw):
        raise AssertionError("灰关时不该检索")

    monkeypatch.setattr(app.memory, "search", faithful(no_search, app.memory.search))
    assert app.agent.prompt.memory_hits("main", Q)  # 不抛就算过


# ---------- ④ 留痕：score / rank 不再是 NULL ----------
def test_log_recall_persists_score_and_rank(app):
    seed_e2e_c(app)
    app.agent.prompt.memory_hits("main", Q)
    rows = app.db.all("SELECT claim_id, score, rank, query, turn_ref FROM memory_recall_log ORDER BY rank")
    assert rows, "这一轮真进 prompt 的几条要留痕"
    assert all(r["score"] is not None and r["rank"] is not None for r in rows), rows
    assert rows[0]["claim_id"] in {"clm_trip", "clm_cd_fact"} and rows[0]["score"] > 0 and rows[0]["rank"] == 1  # 相关命中的真实检索分
    assert {r["query"] for r in rows} == {Q} and all(r["turn_ref"] for r in rows)
    slots = [r for r in rows if r["claim_id"] not in {"clm_trip", "clm_cd_fact"}]
    assert all(r["score"] == 1.0 for r in slots)  # 四类直给的不经过检索：score 记 1.0，rank 是注入行序
    assert [r["rank"] for r in rows] == list(range(1, len(rows) + 1))


# ---------- ⑤ 注入块的长度预算：那一节不超过 auto_hits.query_chars ----------
def test_query_section_stays_within_budget(app):
    long_tail = "，".join(f"第{i}项要提前跟行政确认再报备" for i in range(20))  # 一条几百字的长 claim（不占任何槽位）
    add_claim(app, "clm_long", "成都出差前把材料备齐：" + long_tail)
    add_claim(app, "clm_short", "成都那边的会面定在周四下午")
    budget = design.policy("memory").get("auto_hits.query_chars", 600)
    hits = app.agent.prompt.memory_hits("main", "成都出差")
    used = sum(len(ln) for ln in section_lines(hits))
    assert 0 < used <= budget, (used, budget)  # 放不下就整行丢，不截半句
    design.write_policy("memory", {"auto_hits": {"query_chars": 60}})  # 预算小到一行都放不下：这一节干脆不出现
    assert section_lines(app.agent.prompt.memory_hits("main", "成都出差")) == []
    design.write_policy("memory", {"auto_hits": {"query_chars": 4000}})
    assert "clm_long" in app.agent.prompt.memory_hits("main", "成都出差")
