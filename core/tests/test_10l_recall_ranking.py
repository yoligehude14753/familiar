# 召回修复（10L recall fix）的守卫：topic 入口、时间衰减压过入库顺序、salience 权重、since/until 窗口、
# 「上周」这种只有时间的查询。每条都对着一处真实缺陷：修复前的名次是「档位 → 命中词个数 → 入库 rowid」，
# 所以旧数据永远压新的、正文里没那个词就查不到、纯时间查询切不出检索词直接返回空。
# 用法：cd core && uv run pytest tests/test_10l_recall_ranking.py
from __future__ import annotations

import time
from datetime import datetime, timedelta

import pam.mem.memory as memory_mod


def put_rows(app, rows: list[tuple[str, str, str]]) -> None:
    """直接往 memory_fts 写行（绕开整理 / 重建：这里只量检索面的排序）。"""
    from pam.mem.memory import bigram_tokens

    cols = {r["name"] for r in app.db.all("PRAGMA table_info(memory_fts)")}
    with app.db.write() as c:
        if {"topic", "bigrams"} <= cols:
            c.executemany("INSERT INTO memory_fts(ref,kind,text,topic,bigrams) VALUES(?,?,?,?,?)",
                          [(ref, kind, text, "", bigram_tokens(text)) for ref, kind, text in rows])
        else:
            c.executemany("INSERT INTO memory_fts(ref,kind,text) VALUES(?,?,?)", rows)


def add_claim(app, cid, text, *, status="kept", kind="fact", at=None, salience=2, topic=None):
    from pam.mem.memory import bigram_tokens

    t = at if at is not None else time.time()
    cols = {r["name"] for r in app.db.all("PRAGMA table_info(memory_fts)")}
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,created_at,target,origin,confidence,"
                  "hypothesis,explicit,first_seen,reinforced_at,salience,topic) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (cid, kind, text, "x", "", status, t, "memory", "user_said", 0.8, 0, 1, t, t, salience, topic))
        if {"topic", "bigrams"} <= cols:
            c.execute("INSERT INTO memory_fts(ref,kind,text,topic,bigrams) VALUES(?,?,?,?,?)",
                      (cid, "claim", text, topic or "", bigram_tokens(f"{text} {topic or ''}".strip())))
        else:
            c.execute("INSERT INTO memory_fts(ref,kind,text) VALUES(?,?,?)", (cid, "claim", text))


# ---------- ① topic 是独立入口：正文里没有那个词，topic 有就算命中 ----------
def test_topic_entry_surfaces_claim_whose_text_misses(app):
    # 正文里一个字都不含查询词，只有 topic 是「酒店预订」
    add_claim(app, "clm_hotel", "韩彬确认高级双床房补贴后 ¥322 并要求继续付款", topic="酒店预订")
    add_claim(app, "clm_other", "韩彬在整理川藏线自驾的行程表", topic="出行计划")
    refs = [h["ref"] for h in app.memory.search("那个酒店", top_k=5)]
    assert "clm_hotel" in refs  # 修复前：正文 LIKE / BM25 都不命中，话题里写着也没入口
    assert "clm_other" not in refs
    hit = [h for h in app.memory.search("那个酒店", top_k=5) if h["ref"] == "clm_hotel"][0]
    assert hit["cov"] > 0  # topic 命中算进覆盖，不是零分捡漏


# ---------- ② 时间衰减压过「入库顺序」----------
def test_decay_beats_insertion_order(app):
    now = time.time()
    # 先入库的这条是新的，后入库的这条是旧的：修复前 LIKE 档 ORDER BY rowid DESC，旧的那条排前面。
    # 用 UNMERGED（pending = 刚记下 / 待整理）的条目：并进常用页的长期事实不按时间变淡（见下一条守卫）。
    add_claim(app, "clm_new", "他喝咖啡偏好冰美式", at=now, status="pending")
    add_claim(app, "clm_old", "他喝咖啡偏好冰美式，偶尔喝拿铁", at=now - 200 * 86400, status="pending")
    got = {h["ref"]: h for h in app.memory.search("咖啡 冰美式", top_k=5)}
    assert list(got).index("clm_new") < list(got).index("clm_old")  # 新的在前
    # 同档同覆盖时，分数差就是衰减差：200 天 ≈ 0.5^(200/30) ≈ 0.0098
    assert got["clm_old"]["score"] < got["clm_new"]["score"] / 10


# ---------- ②b 长期事实不衰减：kept / demoted 的条目不按时间变淡 ----------
def test_remembered_claim_does_not_decay(app):
    from datetime import datetime

    now = datetime.now(app.memory.tz)
    assert app.memory._decay_at((now.timestamp() - 200 * 86400), now, 30) < 0.01  # 材料带时效：200 天削到几乎为 0
    kept = {"kind": "claim", "time": (now.timestamp() - 200 * 86400), "src": {"status": "kept"}}
    pending = {"kind": "claim", "time": (now.timestamp() - 200 * 86400), "src": {"status": "pending"}}
    assert app.memory._row_decay(kept, now, 30) == 1.0  # 「房租 5800、房东周敏」两年后还是这样，不该变淡
    assert app.memory._row_decay(pending, now, 30) < 0.01


# ---------- ③ salience 权重：同样命中，重要的排前面 ----------
def test_salience_weight_orders_equal_hits(app):
    at = time.time()
    add_claim(app, "clm_low", "他喝咖啡偏好冰美式", at=at, salience=1)
    add_claim(app, "clm_high", "他喝咖啡偏好冰美式", at=at, salience=3)
    refs = [h["ref"] for h in app.memory.search("咖啡 冰美式", top_k=5)]
    assert refs.index("clm_high") < refs.index("clm_low")


# ---------- ④ since / until：窗口外的候选不参与，没有日期的分块也不参与 ----------
def test_since_until_window(app):
    now = time.time()
    app.ws.write("MEMORY.md", "# MEMORY\n\n## 偏好\n- 他喝咖啡偏好冰美式\n")
    add_claim(app, "clm_today", "他喝咖啡偏好冰美式", at=now)
    add_claim(app, "clm_40d", "他喝咖啡偏好冰美式加糖", at=now - 40 * 86400)
    app.memory.reindex()
    lo = now - 7 * 86400
    refs = [h["ref"] for h in app.memory.search("咖啡 冰美式", top_k=8, since=lo, until=now + 60)]
    assert "clm_today" in refs and "clm_40d" not in refs
    assert not any(r.startswith("MEMORY.md#") for r in refs)  # MEMORY.md 分块没有日期，窗口内不算
    assert "clm_40d" in [h["ref"] for h in app.memory.search("咖啡 冰美式", top_k=8, since=now - 60 * 86400, until=now - 30 * 86400)]


# ---------- ⑤ 「上周」这种只有时间的查询：折成窗口，按 salience × 衰减列 ----------
def test_window_word_parsing_is_calendarous():
    """纯函数：日期说法折窗口（周一为周首、左闭右开、本地时区）。"""
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("Asia/Shanghai")
    monday = datetime(2026, 12, 14, 13, 0, tzinfo=tz)  # 周一
    word, (lo, hi) = memory_mod.parse_time_window("上周都干嘛了", monday)
    assert word == "上周"
    assert datetime.fromtimestamp(lo, tz).strftime("%Y-%m-%d %H:%M") == "2026-12-07 00:00"
    assert datetime.fromtimestamp(hi, tz).strftime("%Y-%m-%d %H:%M") == "2026-12-14 00:00"
    assert memory_mod.parse_time_window("昨天", monday)[1][0] == datetime(2026, 12, 13, tzinfo=tz).timestamp()
    assert memory_mod.parse_time_window("最近三天", monday)[0] == "最近三天"
    assert memory_mod.parse_time_window("上个月", monday)[1][1] == datetime(2026, 12, 1, tzinfo=tz).timestamp()
    assert memory_mod.parse_time_window("随便聊聊", monday) == (None, None)  # 认不出来就不猜


def test_last_week_query_lists_the_window(app):
    tz = app.memory.tz
    now = datetime.now(tz)
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    last_week = day0 - timedelta(days=day0.weekday() + 7)  # 上一个日历周的周一
    in_win = (last_week + timedelta(days=2, hours=10)).timestamp()
    out_win = (last_week - timedelta(days=9)).timestamp()
    add_claim(app, "clm_in_week", "他去了成都看球票", at=in_win, salience=3)
    add_claim(app, "clm_out_week", "他去了成都看球票", at=out_win, salience=3)
    refs = [h["ref"] for h in app.memory.search("上周", top_k=5)]
    assert "clm_in_week" in refs  # 修复前：切不出检索词，直接返回空
    assert "clm_out_week" not in refs
