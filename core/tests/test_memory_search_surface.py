# 检索面（memory.search）补齐：观察条目（memory_items）与旧说法（superseded / expired）也能被检索到，
# memory_fts.kind 统一存「角色」而不是 claim 的语义 kind，query_terms 丢掉单字中文 run，memory.get 认 item id。
# 反向守卫都在这：每条改动都有一个「不这么改就会失败」的断言（噪声上限、hits 门槛、INDEXED 不变、status 过滤真生效）。
# 用法：cd core && uv run pytest tests/test_memory_search_surface.py
from __future__ import annotations

import time
from datetime import datetime

import pam.mem.memory as memory_mod
import pytest


def put_rows(app, rows: list[tuple[str, str, str]]) -> None:
    """直接往 memory_fts 写行（绕开整理 / 重建索引的影响），kind 写角色。"""
    from pam.mem.memory import bigram_tokens

    cols = {r["name"] for r in app.db.all("PRAGMA table_info(memory_fts)")}
    with app.db.write() as c:
        if {"topic", "bigrams"} <= cols:
            c.executemany("INSERT INTO memory_fts(ref,kind,text,topic,bigrams) VALUES(?,?,?,?,?)",
                          [(ref, kind, text, "", bigram_tokens(text)) for ref, kind, text in rows])
        else:
            c.executemany("INSERT INTO memory_fts(ref,kind,text) VALUES(?,?,?)", rows)


def add_claim(app, cid, text, *, status="kept", kind="fact", at=None, origin="user_said", explicit=1, supersedes=None):
    t = at or time.time()
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,created_at,target,origin,confidence,"
                  "hypothesis,explicit,first_seen,reinforced_at,supersedes_claim_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (cid, kind, text, "x", "", status, t, "memory", origin, 0.8, 0, explicit, t, t, supersedes))


def add_item(app, iid, text, *, consolidated=1, at=None):
    """一条观察条目（截图 / 通知 / 文件里读到的）：整理过的也进同一份 memory_fts（角色 item）。"""
    with app.db.write() as c:
        c.execute("INSERT INTO memory_items(item_id, text, source, created_at, consolidated) VALUES(?,?,?,?,?)",
                  (iid, text, "screen", at or time.time(), consolidated))


# ---------- ① 观察条目档：声明过但没进索引的条目要能捞回来 ----------
def test_search_items_fallback(app):
    text = "招商银行信用卡 11 月账单金额 ¥1042.20，最后还款日 2026-11-25"
    add_item(app, "mem_cc_bill", text)
    add_item(app, "mem_unrelated", "小区门口新开了一家面包店，周六打折")
    app.memory.reindex()
    # 单一投影：整理过的条目直接进索引，角色是 item（不再是直查 memory_items 全表的补充档）
    assert app.db.one("SELECT kind FROM memory_fts WHERE ref='mem_cc_bill'") == {"kind": "item"}
    hits = {h["ref"]: h for h in app.memory.search("信用卡 账单金额 还款日", top_k=8)}
    assert "mem_cc_bill" in hits
    assert hits["mem_cc_bill"]["kind"] == "item" and hits["mem_cc_bill"]["tier"] == "item"
    assert hits["mem_cc_bill"]["text"] == text  # 观察条目原样给（没有条目那种日期与来源包装）
    assert "mem_unrelated" not in hits  # 不相关的观察不跟着进来


# ---------- ② 名额上限：条目（claim）优先，观察条目不能占满 top_k ----------
def test_items_noise_cap(app):
    add_claim(app, "clm_bill", "他的信用卡账单金额是 ¥1042.20，最后还款日是 2026-11-25")
    put_rows(app, [("clm_bill", "claim", "他的信用卡账单金额是 ¥1042.20，最后还款日是 2026-11-25")])
    for i in range(12):
        add_item(app, f"mem_noise_{i}", f"信用卡账单金额 还款日 截图观察 第 {i} 张")
    app.memory.reindex()
    hits = app.memory.search("信用卡 账单金额 还款日", top_k=8)
    refs = [h["ref"] for h in hits]
    assert refs[0] == "clm_bill"  # 条目优先
    assert len(refs) == len(set(refs))  # 同一行不在两档里各出一次
    assert 1 <= sum(1 for h in hits if h["kind"] == "item") <= 8 // 2  # 补充档最多占一半名额


# ---------- ③ hits 门槛：泛词（只命中一个检索词）不触发条目档 ----------
def test_items_need_two_hits(app):
    add_item(app, "mem_shop", "他常去的那家咖啡店在楼下")
    app.memory.reindex()
    assert app.memory.search("咖啡店") == []  # 一个检索词：hits=1 < 2，不进来
    add_item(app, "mem_shop2", "他常去的那家咖啡店在楼下，营业到 22 点")
    app.memory.reindex()
    hits = [h for h in app.memory.search("咖啡店 营业") if h["kind"] == "item"]
    assert [h["ref"] for h in hits] == ["mem_shop2"]  # 两个检索词命中才要


# ---------- ④ 旧说法档：superseded 不丢、但压在当前说法之后 ----------
def test_search_superseded_demoted_not_dropped(app):
    # 反向守卫：INDEXED（写侧口径）不动，旧说法靠检索面直查，不靠改状态集合
    assert "superseded" not in memory_mod.INDEXED and "expired" not in memory_mod.INDEXED
    add_claim(app, "clm_card_new", "他的招商银行储蓄卡是工资入账账户，尾号 1273", status="kept")
    put_rows(app, [("clm_card_new", "claim", "他的招商银行储蓄卡是工资入账账户，尾号 1273")])
    add_claim(app, "clm_card_old", "他的招商银行储蓄卡是工资入账账户，尾号 4399", status="superseded")
    put_rows(app, [("clm_card_old", "claim", "他的招商银行储蓄卡是工资入账账户，尾号 4399")])
    hits = [h for h in app.memory.search("招商银行 工资入账账户", top_k=8) if h["ref"].startswith("clm_card_")]
    assert [h["ref"] for h in hits] == ["clm_card_new", "clm_card_old"]
    assert hits[0]["tier"] == "bm25" and hits[1]["tier"] == "old"
    # 降权是「同一条命中按档位权重 0.3 计」：score = 档位权重 × 覆盖 × salience × 时间衰减（这条满覆盖、无衰减 → 0.3）
    assert hits[1]["status"] == "superseded"
    assert hits[1]["score"] == pytest.approx(memory_mod.TIER_WEIGHTS[3] * hits[1]["cov"])
    assert hits[1]["score"] < hits[0]["score"]
    # 只切出一个检索词的查询（两字词）不把旧说法翻出来：记忆页改一条 = 旧的转 superseded，改完只该查到新的
    one = [h["ref"] for h in app.memory.search("招商")]
    assert "clm_card_new" in one and "clm_card_old" not in one


# ---------- ⑤ 结果带 status / replaced_by：模型能分辨新旧 ----------
def test_result_carries_status(app):
    add_claim(app, "clm_phone_now", "他现在的手机号是 13800000000", status="kept", kind="fact")
    put_rows(app, [("clm_phone_now", "claim", "他现在的手机号是 13800000000")])
    add_claim(app, "clm_phone_prev", "他以前的手机号是 13900000000", status="superseded", kind="fact")
    put_rows(app, [("clm_phone_prev", "claim", "他以前的手机号是 13900000000")])
    with app.db.write() as c:
        c.execute("UPDATE memory_claims SET supersedes_claim_id='clm_phone_prev' WHERE claim_id='clm_phone_now'")
    hits = {h["ref"]: h for h in app.memory.search("手机号 13800000000 13900000000", top_k=8)}
    assert hits["clm_phone_now"]["status"] == "kept"
    assert hits["clm_phone_prev"]["status"] == "superseded"
    assert hits["clm_phone_prev"]["replaced_by"] == ["clm_phone_now"]  # 谁接手了
    assert "已被更新的说法取代" in hits["clm_phone_prev"]["text"]  # 正文里也标出来，不靠模型自己比 status


# ---------- ⑥ kind 口径：索引里存角色，不存语义 kind ----------
def test_fts_kind_is_role_not_claim_kind(app):
    add_claim(app, "clm_role", "他养了一只叫团子的橘猫", kind="preference", status="kept")
    with app.db.write() as c:
        memory_mod.rebuild_index(c)  # 评测沙箱 / 灌库走的就是这条路
    rows = {r["ref"]: r["kind"] for r in app.db.all("SELECT ref, kind FROM memory_fts")}
    assert rows["clm_role"] == "claim"  # 角色；修复前这里是 preference，search 判 kind == "claim" 全部落空
    assert "preference" not in set(rows.values())
    # index_rows 与 rebuild_index 同一口径
    read = lambda sql, args=(): [tuple(r.values()) for r in app.db.all(sql, args)]  # noqa: E731  与 _reindex_here 同一种读法
    assert any(kind == "claim" and ref == "clm_role" for ref, kind, *_ in memory_mod.index_rows(app.ws.root, (), read))
    hit = [h for h in app.memory.search("团子的橘猫") if h["ref"] == "clm_role"][0]
    assert hit["claim_kind"] == "preference" and hit["status"] == "kept"  # 语义 kind 换个位置给模型
    # 反向守卫：status 过滤真的生效——索引里残留的已忘条目不出（修复前这道判断对整批数据失效）
    add_claim(app, "clm_gone", "他养了一只叫团子的橘猫", status="forgotten")
    put_rows(app, [("clm_gone", "claim", "他养了一只叫团子的橘猫")])
    assert "clm_gone" not in [h["ref"] for h in app.memory.search("团子的橘猫")]


# ---------- ⑦ 条目结果带 claim_line（日期 + 来源）----------
def test_search_result_carries_claim_line(app):
    ts = datetime(2026, 3, 4, 12, tzinfo=app.memory.tz).timestamp()
    add_claim(app, "clm_rent", "他的房租每月 5800，房东是周敏", status="kept", at=ts)
    put_rows(app, [("clm_rent", "claim", "他的房租每月 5800，房东是周敏")])
    hit = [h for h in app.memory.search("房租 房东") if h["ref"] == "clm_rent"][0]
    assert hit["text"].startswith("[他说]他的房租每月 5800")  # 来源标签
    assert "2026-03-04" in hit["text"]  # 记下日期（修复前 kind 是语义值，这段处理整批不生效）


# ---------- ⑦b 分块去重真的生效（kind 修好之后 _covered_chunks 才认得出条目）----------
def test_covered_chunks_dedupe_takes_effect(app):
    app.ws.write("MEMORY.md", "# MEMORY\n\n## 长期事实\n- 他的房租每月 5800，房东是周敏\n")
    add_claim(app, "clm_rent_dup", "他的房租每月 5800，房东是周敏", status="kept")
    app.memory.reindex()
    refs = [h["ref"] for h in app.memory.search("房租 房东")]
    assert "clm_rent_dup" in refs  # 条目给（带日期与来源）
    assert not any(r.startswith("MEMORY.md#") for r in refs)  # 同一件事的分块不再出现第二遍


# ---------- ⑧ query_terms：单字中文 run 丢掉；量词前面有数字时合成一个词 ----------
def test_query_terms_drops_single_cjk(app):
    assert memory_mod.query_terms("月") == []
    # 「8月」的「月」是单字 run（丢掉）、裸数字「8」不到 2 字（丢掉）：两条都丢就成了空口查询，所以数字 + 量词合成一个词
    # （两字起，走 LIKE / 条目档，不再是单字噪声）；不带数字的裸单字 run 照旧丢
    assert memory_mod.query_terms("8月 账单") == ["8月", "账单"]
    assert memory_mod.query_terms("账单 月") == ["账单"]
    put_rows(app, [("MEMORY.md#1", "file", "十二月要去哈尔滨")])
    assert app.memory.search("月") == []  # 反向守卫：单字查询不再把 LIKE 档扫成上千行


# ---------- ⑨ query_terms：两字词保留，走 LIKE 档 ----------
def test_query_terms_keeps_two_char(app):
    assert memory_mod.query_terms("房东") == ["房东"]
    put_rows(app, [("MEMORY.md#1", "file", "房东说下个月要涨租")])
    hits = app.memory.search("房东")
    assert [h["ref"] for h in hits] == ["MEMORY.md#1"] and hits[0]["tier"] == "like"


# ---------- ⑩ memory.get / read 认 item id ----------
def test_get_item_id(app):
    text = "截图：2026-12-09 G1974 次列车 苏州—成都东 09:12 开，二等座 08 车 12F"
    add_item(app, "mem_train", text)
    app.memory.reindex()
    assert app.db.one("SELECT kind FROM memory_fts WHERE ref='mem_train'") == {"kind": "item"}
    found = app.memory.read("mem_train")
    assert found and found["kind"] == "item" and found["text"] == text
    assert app.memory.get("mem_train") == text
    assert app.memory.read("mem_does_not_exist") is None and app.memory.get("mem_does_not_exist") is None


def test_diary_retrieval_uses_frozen_today(app, monkeypatch):
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-09T09:00:00")
    app.ws.write("memory/2026-12-08.md", "# 前一天\n- 阅读记录\n")
    app.ws.write("memory/2026-12-10.md", "# 下一天\n- 阅读记录\n")
    files = app.memory.diary_files(days=1)
    assert "memory/2026-12-08.md" in files
    assert "memory/2026-12-10.md" not in files


def test_primary_results_reuse_empty_reservations(app):
    for i in range(6):
        add_claim(app, f"clm_day_{i}", f"每周训练地点第{i}项")
    app.memory.reindex()
    hits = app.memory.search("每周训练", top_k=6)
    assert len({h["ref"] for h in hits}) == 6
    assert app.memory.search_many(["每周训练"], top_k=0) == []


def _legacy_brand():
    import json
    from pathlib import Path
    b = json.loads((Path(__file__).resolve().parents[1] / "src/pam/data/pre_rename_identity.json").read_text(encoding="utf-8"))["product_names"][0]
    return b, b.lower(), b.upper()


def test_legacy_brand_only_in_prose(app):
    from pam.mem.history_loop import goal_text

    b, bl, bu = _legacy_brand()
    identifiers = (f"pause compose purpose push re{bl} {b}Kit {b}_1 {b}2 {bl}-desktop /opt/{b}/bin C:\\{b}\\app "
                   f"{bl}.py git@{bl}.dev `{b}` {b}(42) {bl}://join#test {bl} --version")
    raw = f"再往前是 {b} 的发版和演示，{bl} app、{b}设备、{bu}. “{b}.” {b}... {identifiers}"
    expected = f"再往前是 Familiar 的发版和演示，Familiar app、Familiar设备、Familiar. “Familiar.” Familiar... {identifiers}"
    add_item(app, "mem_brand", raw)
    assert app.memory.get("mem_brand") == expected
    assert goal_text(raw) == expected
    assert app.db.one("SELECT text FROM memory_items WHERE item_id='mem_brand'")["text"] == raw


async def test_legacy_brand_recall_and_tools_keep_raw_sources(app):
    from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
    from pam.mem import forget_block

    b, bl, _ = _legacy_brand()
    ctx = ToolContext("main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    raw = f"{b} 的发版和演示"
    add_claim(app, "clm_before", f"{bl} app 内测", status="superseded")
    add_claim(app, "clm_release", raw, status="pending", supersedes="clm_before")
    add_item(app, "mem_build", f"{bl} app 发版 演示")
    mid = app.session_store.add_message("main", "user", f"整理 {b} app 发版")
    with app.db.write() as c:
        c.execute("UPDATE memory_claims SET quote=? WHERE claim_id='clm_release'", (f"记录 {b} app",))
    app.memory.reindex()
    result = await app.tools.get("memory.search").handler(app, ctx, {"queries": ["发版 演示"], "top_k": 10})
    hits = {h["ref"]: h["text"] for h in result["hits"]}
    for ref in ("clm_release", "mem_build", f"chat:{mid}"):
        assert "Familiar" in hits[ref]
        assert "Familiar" in (await app.tools.get("memory.get").handler(app, ctx, {"ref": ref}))["text"]
    timed = {h["ref"]: h["text"] for h in app.memory.search("", since=time.time() - 60)}
    assert "Familiar" in timed["clm_release"] and "Familiar" in timed["mem_build"]
    assert "Familiar 的发版" in app.agent.prompt.memory_hits("main", "发版")
    info = await app.tools.get("memory.explain").handler(app, ctx, {"ref": "clm_release"})
    assert info["text"] == "Familiar 的发版和演示" and info["quote"] == "记录 Familiar app"
    assert info["replaces"][0]["text"] == "Familiar app 内测"
    assert app.db.one("SELECT text FROM memory_claims WHERE claim_id='clm_release'")["text"] == raw
    assert app.db.one("SELECT text FROM memory_fts WHERE ref='clm_release'")["text"] == raw
    with app.db.write() as c:
        forget_block.add(c, [b], label="旧项目")
    assert app.memory.search_many(["发版 演示"]) == []
    assert app.memory.read("clm_release") is None


def test_legacy_brand_file_and_portrait_keep_source_links(app):
    import json
    from pam.mem.memory_files import display_text, page_portrait

    b, bl, _ = _legacy_brand()
    raw = f"你在做 {b} 的发版。"
    shown = "你在做 Familiar 的发版。"
    add_claim(app, "clm_portrait", raw)
    app.ws.write("MEMORY.md", f"# MEMORY\n- {b} app 项目周报\n")
    app.memory.reindex()
    hit = next(h for h in app.memory.search("项目周报") if h["kind"] == "file")
    assert "Familiar app" in hit["text"] == app.memory.get(hit["ref"])
    assert "Familiar app" in app.memory.get("MEMORY.md#L2")
    assert f"{b} app" in app.ws.read("MEMORY.md")
    assert display_text(f"{b} 的发版") == "Familiar 的发版"
    app.ws.write("MEMORY.md", f"# MEMORY\n## 偏好\n- 常用 {b} app\n## 边界\n- 不提 {b} 的发版\n")
    digest = app.agent.prompt.memory_digest()
    assert "常用 Familiar app" in digest and "不提 Familiar 的发版" in digest
    app.ws.write("memory/portrait.md", raw)
    assert app.portrait.for_prompt(100) == shown
    sent = {"text": raw, "lines": [raw], "theme": "doing"}
    app.ws.write("memory/portrait.json", json.dumps([sent]))
    assert shown in app.agent.prompt.memory_digest()
    assert app.portrait.get()["text"] == shown
    assert app.forget.snapshot([bl])["portrait"]
    page = page_portrait(app)
    assert page["text"] == page["sentences"][0]["text"] == shown
    assert page["themes"][0]["sentences"] == [{"text": shown, "claims": ["clm_portrait"]}]
    assert app.ws.read("memory/portrait.md") == raw
    app.ws.write("memory/about_you.md", raw)
    app.ws.write("memory/about_you.json", json.dumps({"sentences": [sent]}))
    about = app.about_you.get()
    assert about["text"] == about["sentences"][0]["text"] == shown
    assert about["sentences"][0]["lines"] == [shown]
