# 记忆来源分级（CORE-ARCH-3）：读侧凭模糊记忆直接答、不查设备；写侧把「用户亲口说的 / 手机读到的 / 模型推断的」混在一起。
# 这里守四件事，全用假模型、假数据（样例是编的），不读真实记忆、不依赖钟点：
#   ① 他人地址（同事家、别人发来的临时地址）不进长期记忆，只留作线索；
#   ② 他自己明说「我住 X」必落库，标 user_explicit、排进归并；
#   ③ 手机里读到的订单事实标 device_observed，带观测时间戳；
#   ④ 每轮注入的记忆块头部写明「带来源标签的历史快照只是线索，编号/金额/物流/审批/时间状态要先核验」。
# 跑：uv run pytest tests/test_memory_provenance.py
from __future__ import annotations

import time

from conftest import finish, step_of

from pam import prompts
from pam.mem import memory_provenance as provenance
from pam.mem import memory_source
from pam.store.db import new_id, now

MEMORY = "# MEMORY\n\n## 近况\n\n## 偏好\n\n## 长期事实\n\n## 进行中\n\n## 边界\n"
DEVICE_SMS = "device:android.sms"


def add_item(app, text: str, *, source: str = DEVICE_SMS, kind: str = "sms", ref: str = "obs_1", seen: float | None = None) -> str:
    """一条摄取来的材料（设备数据 / 文件 / 浏览）：来源决定 origin，observed_at 是那件事本身的时间。"""
    iid = new_id("mem")
    with app.db.write() as c:
        c.execute("INSERT INTO memory_items(item_id,text,source,created_at,source_ref,observed_at,kind) VALUES(?,?,?,?,?,?,?)",
                  (iid, text, source, time.time(), ref, seen, kind))
    return iid


def writer(seen: list, *, chat=None, material=None, edits=None):
    """记忆管线各步的假写手：抽取交 claims，核对全 keep；edits 给了就照它并进 MEMORY.md（默认不写，看条目卡在哪一步）。"""
    def r(m, role, t):
        st = step_of(m)
        seen.append(st)
        if st == "memory/extract":
            return finish(claims=chat(m)) if chat else finish(outcome="no_change")
        if st == "memory/extract_import":
            return finish(claims=material(m)) if material else finish(outcome="no_change")
        if st == "memory/verify_claims":
            return finish(verdicts=[{"index": i, "verdict": "keep"} for i in range(40)])
        if st in ("memory/reconcile", "memory/repair"):
            return finish(edits=edits(m) if edits else [])
        if st in ("memory/review", "memory/preservation_review"):
            return finish(reviews=[{"index": i, "approve": True} for i in range(20)])  # 改了的行都过（不审就等于没并进去）
        return finish(outcome="no_change")
    return r


def claim_of(app, needle: str) -> dict:
    return app.db.one("SELECT * FROM memory_claims WHERE text LIKE ? ORDER BY created_at DESC LIMIT 1", (f"%{needle}%",))


# ---------- ① 他人地址：只当线索，不进长期记忆 ----------
async def test_memory_extract_third_party_address_is_a_clue_not_long_term(app, fake_llm):
    """同事家地址不是他的长期属性：落库也标 transient_third_party、状态 demoted（当线索），MEMORY.md / USER.md 一个字不写。"""
    app.ws.write("MEMORY.md", MEMORY)
    mem_before, user_before = app.ws.read("MEMORY.md"), app.ws.read("USER.md")
    app.session_store.add_message("main", "user", "我同事王强住朝阳区八里庄北里 12 号楼，这周六他搬家")
    seen: list[str] = []
    fake_llm.responder = writer(seen, chat=lambda m: [{
        "kind": "fact", "text": "同事王强住朝阳区八里庄北里 12 号楼", "source": "m1",
        "quote": "我同事王强住朝阳区八里庄北里 12 号楼", "about": "other", "topic": "同事住址"}])
    await app.memory.consolidate()
    c = claim_of(app, "八里庄")
    assert c and c["provenance"] == provenance.PROVENANCE[2] == "transient_third_party"
    assert c["status"] == "demoted"  # 留在条目库里当线索：并进文件的那一批（queued / retry）选不到它
    assert c["valid_until"] and c["valid_until"] <= time.time() + 3 * 86400 + 60  # 短到期日，不是长期记忆
    assert "memory/reconcile" not in seen  # 没有要并进常用页的，写手那一轮没被叫
    assert "八里庄" not in app.ws.read("MEMORY.md") and app.ws.read("MEMORY.md") == mem_before
    assert "八里庄" not in app.ws.read("USER.md") and app.ws.read("USER.md") == user_before
    # 他自己的住处写法不同：同一条管线里标成他亲口说、并进常用页（对照，说明不是把地址整体挡掉）
    mine = "他住朝阳区望京西园三区 305 号楼"
    app.session_store.add_message("main", "user", "我住朝阳区望京西园三区 305 号楼")
    fake_llm.responder = writer(seen, chat=lambda m: [{
        "kind": "fact", "text": mine, "source": "m1",
        "quote": "我住朝阳区望京西园三区 305 号楼", "about": "self", "topic": "住处"}],
        edits=lambda m: [{"op": "insert_after", "line": 3, "text": f"- {mine}"}])
    await app.memory.consolidate()
    own = claim_of(app, "望京西园")
    assert own["provenance"] == "user_explicit" and own["status"] == "kept"
    assert mine in app.ws.read("MEMORY.md") and "八里庄" not in app.ws.read("MEMORY.md")


# ---------- ② 他明说自己住哪：必落库，标 user_explicit ----------
async def test_memory_extract_self_attribute_lands_as_user_explicit(app, fake_llm):
    """「我住 X」是他亲口说的长期属性：落库、排进归并（长期记忆的入口），来源标 user_explicit。"""
    app.ws.write("MEMORY.md", MEMORY)
    app.session_store.add_message("main", "user", "我住杭州西湖区文三路 90 号")
    seen: list[str] = []
    mine = "他住杭州西湖区文三路 90 号"
    fake_llm.responder = writer(seen, chat=lambda m: [{
        "kind": "fact", "text": mine, "source": "m1", "quote": "我住杭州西湖区文三路 90 号",
        "about": "self", "target": "memory", "topic": "住处"}],
        edits=lambda m: [{"op": "insert_after", "line": 3, "text": f"- {mine}"}])
    await app.memory.consolidate()
    c = claim_of(app, "文三路")
    assert c["provenance"] == "user_explicit"
    assert c["status"] == "kept" and mine in app.ws.read("MEMORY.md")  # 排进归并、并进常用页，不是只当线索
    assert c["valid_until"] is None  # 长期属性不替他定到期日
    line = app.memory.claim_line(c)
    assert line.startswith("他住杭州西湖区文三路 90 号") and "〔他亲口说〕" in line


# ---------- ③ 手机读到的订单：device_observed + 观测时间戳 ----------
async def test_memory_extract_device_fact_is_device_observed_with_timestamp(app, fake_llm):
    """短信里读到的订单：来源 device_observed，带着材料上那一天的时间戳，读侧标签写明「手机读到 日期」。"""
    app.ws.write("MEMORY.md", MEMORY)
    at = time.time() - 2 * 86400
    add_item(app, "【京东】您的订单已发货，运单号 JD8823，预计 12-12 送到", seen=at)
    seen: list[str] = []
    fake_llm.responder = writer(seen, material=lambda m: [{
        "kind": "fact", "text": "他在京东有一单已发货，运单号 JD8823", "source": "n1", "quote": "运单号 JD8823",
        "about": "self", "topic": "快递", "confidence": 0.6}])
    await app.memory.consolidate()
    c = claim_of(app, "JD8823")
    assert c["provenance"] == "device_observed" and c["origin"] == DEVICE_SMS
    assert abs(float(c["observed_at"]) - round(at, 3)) < 1  # 带观测时间戳（材料上那一天，不是整理那天）
    day = time.strftime("%Y-%m-%d", time.localtime(at))
    line = app.memory.claim_line(c)
    assert f"〔手机读到 {day}〕" in line and "[材料]" not in line  # 一行只给一个来源：有分级就不再加旧的依据标签


# ---------- ④ 记忆块头部：带来源标签的历史快照只是线索 ----------
def test_memory_context_block_marks_clues_and_needs_verification(app):
    """读取侧「主证据 vs 线索」分离：记忆块头部说清三件事——历史快照、属于线索、编号/金额/物流/审批/时间状态要先核验。"""
    ctx = prompts.context("user_chat", {"memory_hits": "（无）"})
    for must in ("带来源标签的历史快照", "属于线索", "不是当前主证据", "先调工具核验", "〔他亲口说〕", "〔手机读到 日期〕", "他人/临时未证实"):
        assert must in ctx, must
    turn = app.agent.prompt.build_prompt("main", "好的", None)[1]
    assert "属于线索" in turn and "先调工具核验" in turn


def test_memory_context_states_rules_even_when_hits_are_empty(app):
    """四类都空（「（无）」）时这几句照样在：空记忆不等于可以凭印象答编号和金额。"""
    hits = app.agent.prompt.memory_hits()
    assert hits == "（无）"
    ctx = prompts.context("user_chat", {"memory_hits": hits})
    assert "属于线索" in ctx and ctx.endswith("（无）\n") is False and "（无）" in ctx


# ---------- 三态定义与读侧标签 ----------
def test_memory_extract_classifier_covers_three_states(app):
    """三态只认结构化信号：明说 / 说的是谁（about）/ 来源 / 只是推断；不按内容词表分类。"""
    classify = provenance.classify
    assert classify(origin="chat", explicit=1) == "user_explicit"
    assert classify(origin="chat", about="self") == "user_explicit"
    assert classify(origin=DEVICE_SMS, about="self") == "device_observed"
    assert classify(origin="screen:mac", about="self") == "device_observed"
    assert classify(origin="file:fs", about="self") == "device_observed"
    assert classify(origin=DEVICE_SMS, about="other") == "transient_third_party"
    assert classify(origin="chat", about="other") == "transient_third_party"  # 他说的是别人的事：只当线索
    assert classify(origin="chat", hypothesis=1) == "transient_third_party"
    assert classify(basis="model", origin="chat") == "transient_third_party"
    assert set(provenance.PROVENANCE) == {"user_explicit", "device_observed", "transient_third_party"}
    assert set(provenance.LONG_TERM) == {"user_explicit", "device_observed"}  # 进长期记忆的两态


def test_memory_context_lines_carry_the_three_provenance_labels(app):
    """读侧拼装：三种来源各给各的标签（他亲口说 / 手机读到 日期 / 他人临时未证实），老数据没有这一列就不标签。"""
    said = {"claim_id": "clm_said", "text": "他不吃香菜", "created_at": now(), "status": "kept", "origin": "user_said", "explicit": 1,
            "provenance": "user_explicit"}
    seen_row = {"claim_id": "clm_seen", "text": "他在京东有一单已发货", "created_at": now(), "status": "demoted", "origin": DEVICE_SMS,
                "observed_at": now() - 86400, "provenance": "device_observed"}
    other = {"claim_id": "clm_other", "text": "同事王强住八里庄北里 12 号楼", "created_at": now(), "status": "demoted", "origin": "chat",
             "provenance": "transient_third_party"}
    old = {"claim_id": "clm_old", "text": "他养了一只猫", "created_at": now(), "status": "kept"}
    lines = [app.memory.claim_line(c) for c in (said, seen_row, other, old)]
    assert "〔他亲口说〕" in lines[0] and lines[0].startswith("他不吃香菜")
    assert "〔手机读到 " in lines[1] and "〔手机读到 " in lines[1]
    assert "〔他人/临时未证实〕" in lines[2]
    assert "〔" not in lines[3] and "[" not in lines[3]  # 升级前的条目没有这一列：不猜、不标签


async def test_memory_extract_note_without_his_words_is_a_clue(app):
    """主聊天记下的一条别人家的地址（没他的原话、又不算明说记住）：落成线索，不进长期记忆。"""
    app.ws.write("MEMORY.md", MEMORY)
    with app.db.write() as c:  # 直接走写入口：和 memory.note / 抽取共用同一道漏斗
        memory_source.add_claim(app.db, {"claim_id": "clm_addr", "kind": "fact", "text": "同事家住在八里庄北里 12 号楼",
                                        "status": "pending", "created_at": now(), "origin": "chat", "about": "other",
                                        "valid_until": None}, c)
    c = claim_of(app, "八里庄北里")
    assert c["provenance"] == "transient_third_party"
    # 写入漏斗按来源分类：材料来源补成 device_observed，他明说的补成 user_explicit
    with app.db.write() as cx:
        memory_source.add_claim(app.db, {"claim_id": "clm_sms", "kind": "fact", "text": "快递已放到丰巢 3 号柜",
                                         "status": "demoted", "created_at": now(), "origin": DEVICE_SMS}, cx)
        memory_source.add_claim(app.db, {"claim_id": "clm_own", "kind": "fact", "text": "他住在杭州文三路 90 号",
                                         "status": "queued", "created_at": now(), "origin": "user_said", "explicit": 1}, cx)
    assert claim_of(app, "丰巢")["provenance"] == "device_observed"
    assert claim_of(app, "文三路")["provenance"] == "user_explicit"
