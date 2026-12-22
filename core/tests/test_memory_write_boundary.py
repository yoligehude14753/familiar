# 记忆写入边界（6J CORE-MEMORY-WRITE 簇）：只守三件事，全用假模型、假数据（样例是编的），不读真实记忆、不依赖钟点。
#   ① 该写的写入成功：他明说「记住」→ stored、accepted、explicit=1、不落短到期日，当轮就检索得到（写后回读一致）；
#   ② 该写的没被吞：措辞几乎一样但数字变了（08:00 → 09:00、681 → 861）是另一件事，不许走「同一件事又被提到」只强化旧条；
#      明说「记住」撞上一条还只是材料看来的线索（demoted + 短到期日）、或他从没亲口确认过的旧条（explicit=0）时，
#      写一条新的取代它——不然他说了记住，这条照样过期、照样被写手挑着不写；
#   ③ 不该写的不写：模型自己的推断 / 别人的一次性信息只当线索（demoted），密码、卡号这类不落库。
#
# 6J 的 7 条 state:has（V2-M02 / M08 / M10 / M12 两条线）在这套代码上的真实原因不在写侧：
# 6 条根本没调 memory.note（库里那几条是 demoted 的旧行 / 只躺在 memory/*.md 文件里），1 条（qwen M12）调了一次就记上了。
# 判据侧 `eval/golden/v3/axes.py::_active_db_hit` 把 demoted 当退场态跳过，于是「库里有、只是不在常用页」的条目一律判成漏写。
# 这里不碰那条口径，只把写侧的两处真缺口钉住。
# 跑：cd core && .venv/bin/python -m pytest tests/test_memory_write_boundary.py -q
from __future__ import annotations

import time

from pam.mem import memory_provenance as provenance

CLINIC_08 = "他预约了12月18日口腔科的专家门诊，选中08:00时段，挂号费50元"
CLINIC_09 = "他预约了12月18日口腔科的专家门诊，选中09:00时段，挂号费50元"
REIMBURSE = "这笔报销金额681元还在审批中"
REIMBURSE_WRONG = "这笔报销金额861元还在审批中"


def add(app, cid, text, *, status="accepted", kind="fact", origin="chat", explicit=0, hypothesis=0, at=None, until=None):
    """插一条旧条：origin / explicit / hypothesis 决定它是「他说的」还是「材料看来的线索」。"""
    t = at or time.time()
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,created_at,target,origin,confidence,"
                  "hypothesis,explicit,first_seen,reinforced_at,valid_until)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (cid, kind, text, "x", "", status, t, "memory", origin, 0.8, hypothesis, explicit, t, t, until))


def row(app, cid):
    return app.db.one("SELECT * FROM memory_claims WHERE claim_id=?", (cid,))


def st(app, cid):
    r = row(app, cid)
    return r["status"] if r else None


def claim_hits(app, *terms):
    return [h for h in app.memory.search_many(list(terms)) if h["kind"] == "claim"]


def count(app) -> int:
    return app.db.one("SELECT count(*) AS n FROM memory_claims")["n"]


# ---------- ① 该写的写入成功 + 写后回读一致 ----------
async def test_explicit_note_is_stored_and_readable_in_the_same_turn(app):
    """他说「记住」：stored、accepted、explicit=1、没有短到期日；当轮 memory.search 就命中同一条编号。
    （state:has 的「该写没写」在写侧的正确形态：返回 stored 与库里那一行必须对得上。）"""
    res = await app.memory.note("他下周三下午三点去换驾驶证", kind="event", quote="我下周三下午三点去换驾驶证", explicit=True)
    assert res["ok"] is True and res["stored"] is True and res["note_status"] == "stored"
    assert res["reason_code"] == "written" and res["claim_status"] == "accepted"
    got = row(app, res["claim_id"])
    assert got["status"] == "accepted" and got["explicit"] == 1 and got["valid_until"] is None
    assert got["origin"] == "user_said" and got["confidence"] == 1.0
    hits = claim_hits(app, "换驾驶证")
    assert [h["ref"] for h in hits] == [res["claim_id"]] and "下午三点" in hits[0]["text"]
    assert app.memory.search("换驾驶证")  # 裸检索（记忆页 / CLI）也读得到


# ---------- ② 该写的没被去重吞掉 ----------
async def test_a_different_number_is_a_different_memory(app):
    """同一句话只差时辰（08:00 → 09:00）：不是「同一件事又被提到」，新正文必须落库，回读要读到 09:00。
    修复前它过 dedup.similarity（实测 0.93）走只强化那条路：返回 stored，但 09:00 一个字都没写进去。"""
    first = await app.memory.note(CLINIC_08, kind="event")
    second = await app.memory.note(CLINIC_09, kind="event")
    assert second["claim_id"] != first["claim_id"] and second["reason_code"] == "written"
    assert count(app) == 2 and st(app, first["claim_id"]) == "pending"
    texts = [h["text"] for h in claim_hits(app, "口腔科")]
    assert any("08:00" in t for t in texts) and any("09:00" in t for t in texts)


async def test_a_corrected_amount_is_a_different_memory(app):
    """金额改了同理（681 → 861）：新数字单独成条，别并进旧条把 861 丢掉。"""
    first = await app.memory.note(REIMBURSE, kind="fact")
    second = await app.memory.note(REIMBURSE_WRONG, kind="fact")
    assert second["claim_id"] != first["claim_id"]
    texts = " ".join(h["text"] for h in claim_hits(app, "报销"))
    assert "681" in texts and "861" in texts


async def test_the_same_statement_is_still_only_reinforced(app):
    """数字一致的重述照旧只强化：不新增行，编号不变（去重该管的还管着）。"""
    first = await app.memory.note(CLINIC_08, kind="event")
    again = await app.memory.note(CLINIC_08 + "。", kind="event")
    assert again["reason_code"] == "reinforced" and again["claim_id"] == first["claim_id"]
    assert count(app) == 1 and st(app, first["claim_id"]) == "pending"


async def test_explicit_remember_marks_a_row_he_now_confirmed(app):
    """他说「记住」撞上一条已经在库里、但他从没亲口确认过的旧条（origin=chat、explicit=0）：要么写新条取代，
    要么把 explicit 落下来——两条路都得让它进得了常用页。修复前只刷 reinforced_at（explicit 还是 0），
    整理时按「写手可以挑着写」处理，几天后落回 demoted，下次问还是「没写入」。"""
    add(app, "clm_chat", "他每天早上七点去楼下买豆浆", status="accepted", kind="fact", origin="chat", explicit=0)
    app.memory.reindex()
    res = await app.memory.note("他每天早上七点去楼下买豆浆", kind="fact",
                                quote="记住，我每天早上七点去楼下买豆浆", explicit=True)
    assert res["stored"] is True
    got = row(app, res["claim_id"])
    assert got["explicit"] == 1 and got["origin"] == "user_said" and got["status"] == "accepted"
    assert app.memory._must_write(got)  # 明说记住的：整理时必须进常用页，不会再被挤回 demoted
    assert st(app, "clm_chat") == "superseded"  # 同一条不留在库里打两份


async def test_explicit_remember_upgrades_a_material_clue(app):
    """他说「记住」撞上一条只是材料看来的线索（demoted + 短到期日）：写一条新的取代它、标他亲口说。
    修复前只强化旧条 —— explicit 还是 0，短到期日照旧压着，三天后过期，下次问就是「没记」。"""
    soon = time.time() + 3600
    add(app, "clm_clue", CLINIC_08, status="demoted", kind="event", origin="image:android.screenshots",
        explicit=0, hypothesis=1, until=soon)
    app.memory.reindex()
    res = await app.memory.note(CLINIC_08, kind="event", quote="记住，12月18日那个门诊是08:00", explicit=True)
    assert res["stored"] is True and res["reason_code"] == "written" and res["claim_id"] != "clm_clue"
    got = row(app, res["claim_id"])
    assert got["status"] == "accepted" and got["explicit"] == 1 and got["valid_until"] is None
    assert got["provenance"] == "user_explicit" if "provenance" in got.keys() else True
    assert st(app, "clm_clue") == "superseded"  # 旧线索被取代，不在检索里跟新条打架
    assert [h["ref"] for h in claim_hits(app, "口腔科")] == [res["claim_id"]]


# ---------- ③ 不该写的不写（边界没放宽）----------
async def test_a_model_guess_stays_a_clue_not_long_term_memory(app):
    """模型自己的推断（basis=model）不许进长期记忆：落 demoted + 短到期日，但条目留着、查得到——
    别人家的门牌这类线索就是这样处理的，写侧不因为这次改动松口。"""
    res = await app.memory.note("同事老周家的门牌是文体路12号", kind="fact", basis="model")
    assert res["stored"] is True and res["claim_status"] == "demoted"
    got = row(app, res["claim_id"])
    assert got["explicit"] == 0 and got["valid_until"] is not None
    assert got["valid_until"] <= time.time() + 3 * 86400 + 60  # provenance.transient_days 默认 3 天
    assert claim_hits(app, "文体路")  # 线索还在库里，检索得到，只是进不了常用页


async def test_secret_like_text_is_rejected_and_writes_nothing(app):
    """卡号 / 密码这类不落库：rejected、一条都不写（stored=False 才算没记）。"""
    res = await app.memory.note("他的银行卡号 6222 0000 1111 2222 密码 123456", kind="fact")
    assert res["stored"] is False and res["reason_code"] == "secret"
    assert count(app) == 0


def test_settle_keeps_the_boundary_for_transient_claims():
    """写侧边界的唯一落点（memory_provenance.settle）：他人 / 一次性 / 只是推断 → demoted + 短到期日；
    他亲口说、设备读到的照旧是长期记忆。这条规则这次一个字都没动。"""
    now = time.time()
    status, until = provenance.settle("transient_third_party", "pending", None, now_ts=now)
    assert status == "demoted" and until is not None and until <= now + 3 * 86400 + 60
    for prov in ("user_explicit", "device_observed"):
        assert provenance.settle(prov, "accepted", None, now_ts=now) == ("accepted", None)
