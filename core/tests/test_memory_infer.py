# 推断扩展（C0 设计 §4.1 / §4.3，memory_infer.py）：claim 带来源 / 原始定位 / 事实时间；材料≠意图（路书用例）；置信度与同主题冲突；
# 纠正回写（记忆页删改推断 → 同 origin 同主题降权）；user_said 不可被模型丢；整理多轮到清空；推测出来的主动候选用「我注意到」。
# 跑：PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_memory_infer.py
from __future__ import annotations

import json
import time

from conftest import finish, step_of
from test_proactive_pipeline import _companion_defaults, _restore_design_state, responder  # noqa: F401

from pam.base import design
from pam.mem import memory_infer as infer
from pam.store.db import new_id
from pam.entry.rpc import Rpc

DAY = 86400


def set_pol(monkeypatch, values: dict) -> None:
    orig = design.Policy.get
    monkeypatch.setattr(design.Policy, "get", lambda p, key, default=None: values[key] if p.domain == "memory" and key in values else orig(p, key, default))


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def add_item(app, text: str, source: str = "file:fs", kind: str | None = "file", ref: str | None = "obs_1", seen: float | None = None) -> str:
    iid = new_id("mem")
    with app.db.write() as c:
        c.execute("INSERT INTO memory_items(item_id,text,source,created_at,source_ref,observed_at,kind) VALUES(?,?,?,?,?,?,?)",
                  (iid, text, source, time.time(), ref, seen, kind))
    return iid


def add_claim(app, cid: str, text: str, *, kind="state", origin="file:fs", topic=None, conf=0.6, hyp=1, status="kept", explicit=0, created=None) -> None:
    t = created or time.time()
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,created_at,target,origin,topic,confidence,hypothesis,explicit,first_seen)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (cid, kind, text, "x", "", status, t, "memory", origin, topic, conf, hyp, explicit, t))


def claims(app) -> list[dict]:
    return app.db.all("SELECT * FROM memory_claims ORDER BY created_at, rowid")


def mem_responder(material=None, chat=None, verify_drop=(), seen=None):
    """extract_import 交 material(m) 的 claims，extract 交 chat(m)，verify 全 keep（verify_drop 里的序号 drop），reconcile 不改。"""
    seen = seen if seen is not None else []

    def r(m, role, t):
        st = step_of(m)
        seen.append((st, m[0]["content"]))
        if st == "memory/extract_import":
            return finish(claims=material(m)) if material else finish(outcome="no_change")
        if st == "memory/extract":
            return finish(claims=chat(m)) if chat else finish(outcome="no_change")
        if st == "memory/verify_claims":
            return finish(verdicts=[{"index": i, "verdict": "drop" if i in verify_drop else "keep"} for i in range(40)])
        if st.startswith("memory/"):
            return finish(outcome="no_change")
        raise AssertionError(st)
    return r, seen


# ---------- 纯规则 ----------
def test_confidence_and_conflict_rules():
    assert infer.base_confidence("user_said") == 1.0 and infer.base_confidence("chat", explicit=True) == 1.0
    assert infer.base_confidence("chat") == 0.8 and infer.base_confidence(None) == 0.8  # 旧数据 origin 为空 = 聊天
    assert infer.base_confidence("file:fs") == 0.6 and infer.base_confidence("browser:safari", proposed=0.9) == 0.6
    assert infer.base_confidence("file:fs", proposed=0.3) == 0.3
    assert infer.multi_source(0.6, "file:fs") == 0.8 and infer.multi_source(0.8, "file:fs") == 0.8  # 推断加分后不超过聊天自述
    assert infer.multi_source(0.8, "chat") == 1.0
    # 同主题：差 <0.2 并存，≥0.2 低者取代；user_said 不会被取代
    assert infer.resolve_conflict({"confidence": 0.6}, {"confidence": 0.5, "origin": "file:fs"}) == "coexist"
    assert infer.resolve_conflict({"confidence": 0.8}, {"confidence": 0.6, "origin": "file:fs"}) == "supersede_old"
    assert infer.resolve_conflict({"confidence": 0.6}, {"confidence": 0.8, "origin": "chat"}) == "supersede_new"
    assert infer.resolve_conflict({"confidence": 1.0}, {"confidence": 0.8, "origin": "user_said"}) == "keep_both"
    # 材料≠意图：非聊天来源只放行 fact / event / state，且强制 hypothesis、target=memory
    c = {"kind": "commitment", "text": "他计划去西藏"}
    assert infer.gate(c, "file:fs") == "intent_from_material"
    assert infer.gate({"kind": "preference", "text": "他喜欢自驾"}, "browser:chrome") == "intent_from_material"
    ok = {"kind": "state", "text": "他可能在关注西藏旅行", "target": "user", "owed_by": "user"}
    assert infer.gate(ok, "file:fs") is None and ok["hypothesis"] == 1 and ok["target"] == "memory" and ok["owed_by"] is None
    assert infer.gate({"kind": "commitment"}, "chat") is None
    # 条目来源：摄取摘要行是材料，记忆页粘贴导入 / CLI 记下的按聊天自述
    assert infer.item_origin({"source": "file:fs", "kind": "file", "source_ref": "obs_1"}) == "file:fs"
    assert infer.item_origin({"source": "", "kind": "chatgpt"}) == "import:chatgpt"
    assert infer.item_origin({"source": "device:calendar"}) == "device:calendar"
    assert infer.item_origin({"source": "import:ChatGPT"}) == "chat" and infer.item_origin({"source": "cli"}) == "chat"
    assert infer.item_origin({"source": "browser:mac.safari_history", "source_ref": "obs:a,obs:b", "kind": "visit"}) == "browser:mac.safari_history"  # ingest-schema §2.3


# ---------- 路书用例：材料 → hypothesis，不产生计划 ----------
async def test_roadbook_file_gives_hypothesis_not_plan(app, fake_llm):
    seen_at = time.time() - 3 * DAY
    iid = add_item(app, "下载目录里有一份《川藏 318 自驾路书.pdf》：成都—拉萨 12 天行程、住宿清单、高反注意事项", seen=seen_at)

    def material(m):
        assert "[n1 file:fs" in m[0]["content"]  # 材料行带来源大类和事实日期
        return [{"kind": "state", "text": "他可能在关注西藏旅行", "source": "n1", "quote": "川藏 318 自驾路书", "topic": "西藏旅行", "confidence": 0.9},
                {"kind": "fact", "text": "他保存过一份川藏 318 自驾路书", "source": "n1", "quote": "川藏 318 自驾路书", "topic": "西藏旅行路书"}]

    def chat(m):  # 聊天那步不该看到材料；就算引用了材料编号想写成计划，也要被代码挡掉
        return [{"kind": "commitment", "text": "他计划去西藏自驾", "source": "n1", "quote": "成都—拉萨 12 天行程", "owed_by": "user"}]
    r, seen = mem_responder(material=material, chat=chat)
    fake_llm.responder = r
    app.session_store.add_message("main", "user", "今天好累")
    await app.memory.consolidate()
    extract = next(s for st, s in seen if st == "memory/extract")
    assert "318" not in extract  # 材料不进聊天抽取
    got = claims(app)
    assert [c["kind"] for c in got] == ["state", "fact"]
    assert not any(c["kind"] in ("commitment", "preference") or "计划" in c["text"] for c in got)
    st = got[0]
    assert st["text"] == "他可能在关注西藏旅行" and st["hypothesis"] == 1 and st["confidence"] == 0.6 and st["origin"] == "file:fs"
    assert st["source_ref"] == "obs_1" and abs(st["observed_at"] - seen_at) < 1 and st["topic"] == "西藏旅行"
    assert st["source"].startswith("obs_1 ") and "n1" not in st["source"]  # 修 V1：来源不再丢成「n1 10-31」
    assert st["valid_until"] is None and st["status"] == "demoted"  # 没给到期日就不过期；只有一份材料：记住，不进常用页
    assert app.db.one("SELECT consolidated FROM memory_items WHERE item_id=?", (iid,))["consolidated"] == 1


async def test_old_material_state_is_not_current(app, fake_llm):
    add_item(app, "2025 年 3 月的日历：每周二晚上在健身房上私教课", source="device:calendar", kind="calendar", ref="obs_9", seen=time.time() - 200 * DAY)
    gone = time.strftime("%Y-%m-%d", time.localtime(time.time() - 180 * DAY))
    fake_llm.responder = mem_responder(material=lambda m: [
        {"kind": "state", "text": "他每周二晚上上私教课", "source": "n1", "quote": "每周二晚上", "topic": "健身", "valid_until": gone},
        {"kind": "fact", "text": "他办过健身房的私教课", "source": "n1", "quote": "健身房上私教课", "topic": "健身房"}])[0]
    await app.memory.consolidate()
    got = claims(app)  # 写的那一步给的到期日早就过了的近况：不当现在的记忆；没给到期日的照常记住，日期用材料上的那天
    assert [c["text"] for c in got] == ["他办过健身房的私教课"] and got[0]["valid_until"] is None
    assert time.strftime("%Y-%m-%d", time.localtime(time.time() - 200 * DAY))[:7] in app.memory.claim_line(got[0])


async def test_forgotten_topic_is_not_inferred_or_portrayed(app, fake_llm):
    """整主题遗忘过的说法（禁用表 forget_block）：遗忘删掉已入库的材料；以后不再记交给整理那一步的模型（{{no_record}} 那一句），写入处不拦。"""
    add_item(app, "下载了一份求职简历模板", ref="obs_1")
    add_item(app, "浏览器里在看露营装备和帐篷", source="browser:chrome", kind="browser", ref="obs_2")
    app.forget.topic(["求职"])
    shown: list[str] = []

    def material(m):
        shown.append("\n".join(x["content"] for x in m if isinstance(x.get("content"), str)))
        # 求职那条材料遗忘时已删掉，剩下的露营材料是 n1
        return [{"kind": "state", "text": "他在准备求职", "source": "n1", "quote": "露营装备", "topic": "求职"},
                {"kind": "state", "text": "他在看露营装备", "source": "n1", "quote": "露营装备", "topic": "露营"}]
    fake_llm.responder = mem_responder(material=material)[0]
    await app.memory.consolidate()
    assert shown and "简历模板" not in shown[0] and "帐篷" in shown[0]
    assert "求职" in app.forget.no_record()
    assert any(app.forget.no_record() in json.dumps(c["messages"], ensure_ascii=False) for c in fake_llm.calls)  # 整理那一步看得到「不再记的话题」
    texts = [c["text"] for c in claims(app)]
    assert "他在看露营装备" in texts


async def test_chat_statement_upgrades_material_guess(app, fake_llm):
    add_claim(app, "clm_tibet", "他可能在关注西藏旅行", topic="西藏旅行")
    app.session_store.add_message("main", "user", "我下个月要去西藏自驾")
    fake_llm.responder = mem_responder(chat=lambda m: [{"kind": "commitment", "text": "他下个月要去西藏自驾", "source": "m1", "quote": "我下个月要去西藏自驾",
                                                         "topic": "西藏旅行", "owed_by": "user"}])[0]
    await app.memory.consolidate()
    old = app.db.one("SELECT status FROM memory_claims WHERE claim_id='clm_tibet'")
    new = app.db.one("SELECT * FROM memory_claims WHERE claim_id!='clm_tibet'")
    assert old["status"] == "superseded"  # 0.8 对 0.6：差 ≥0.2，低的推测被取代
    assert new["kind"] == "commitment" and new["origin"] == "chat" and new["hypothesis"] == 0 and new["confidence"] == 0.8
    assert new["source_ref"] == new["source_message_id"]


async def test_topic_conflicts_between_inferences(app, fake_llm):
    add_claim(app, "clm_run", "他每周跑步三次", kind="fact", origin="chat", topic="跑步", conf=0.8, hyp=0)
    add_claim(app, "clm_book", "他可能在读一本关于创业的书", kind="state", origin="file:fs", topic="读书", conf=0.5)
    add_item(app, "浏览记录：一周没有打开过跑步 App", source="browser:safari", kind="browser", ref="obs_2", seen=time.time())
    add_item(app, "浏览记录：在豆瓣看《从 0 到 1》的书评", source="browser:safari", kind="browser", ref="obs_3", seen=time.time())
    fake_llm.responder = mem_responder(material=lambda m: [
        {"kind": "state", "text": "他可能最近没在跑步", "source": "n1", "quote": "没有打开过跑步 App", "topic": "跑步", "confidence": 0.6},
        {"kind": "state", "text": "他可能在读《从 0 到 1》", "source": "n2", "quote": "从 0 到 1", "topic": "读书", "confidence": 0.6}])[0]
    await app.memory.consolidate()
    by = {c["text"]: c for c in claims(app)}
    assert by["他每周跑步三次"]["status"] == "kept" and by["他每周跑步三次"]["hypothesis"] == 0  # 聊天自述不被低一档的推断动
    assert by["他可能最近没在跑步"]["status"] == "superseded"  # 0.6 对 0.8：新推断是低者
    assert by["他可能在读一本关于创业的书"]["status"] == "kept" and by["他可能在读《从 0 到 1》"]["status"] != "superseded"  # 0.6 对 0.5：并存（假写手没写进文件 = demoted，不算被取代）
    assert by["他可能在读一本关于创业的书"]["hypothesis"] == 1 and by["他可能在读《从 0 到 1》"]["hypothesis"] == 1


async def test_multi_source_agreement_raises_confidence(app, fake_llm):
    add_claim(app, "clm_k", "他可能在学日语", topic="日语", conf=0.6)
    add_item(app, "浏览记录：连续三天访问 NHK 日语学习网站", source="browser:chrome", kind="browser", ref="obs_4", seen=time.time())
    fake_llm.responder = mem_responder(material=lambda m: [{"kind": "state", "text": "他可能在学日语", "source": "n1", "quote": "日语学习网站", "topic": "日语"}])[0]
    await app.memory.consolidate()
    rows = claims(app)
    assert len(rows) == 1 and rows[0]["confidence"] == 0.8 and rows[0]["hypothesis"] == 1  # 文件 + 浏览器一致：+0.2，仍是推测


# ---------- 纠正回写 ----------
def _tibet_material(app, fake_llm):
    add_item(app, "文件：《西藏 7 日游攻略》", ref="obs_5", seen=time.time())
    add_item(app, "浏览记录：搜索拉萨天气", source="browser:safari", kind="browser", ref="obs_6", seen=time.time())
    fake_llm.responder = mem_responder(material=lambda m: [
        {"kind": "state", "text": "他可能想去西藏玩", "source": "n1", "quote": "西藏 7 日游攻略", "topic": "西藏 旅行"},
        {"kind": "state", "text": "他可能在看拉萨的天气", "source": "n2", "quote": "拉萨天气", "topic": "西藏旅行"}])[0]


async def test_edit_on_page_caps_same_origin_topic(app, fake_llm):
    add_claim(app, "clm_t", "他可能在关注西藏旅行", topic="西藏旅行")
    await rpc(app).call("memory.claims.update", {"claim_id": "clm_t", "text": "他可能在关注西藏自驾"}, None)
    rule = app.db.one("SELECT * FROM memory_corrections")
    assert rule["origin"] == "file:fs" and rule["topic"] == "西藏旅行" and rule["action"] == "edit"
    _tibet_material(app, fake_llm)
    await app.memory.consolidate()
    by = {c["text"]: c for c in claims(app) if c["text"]}
    assert by["他可能想去西藏玩"]["confidence"] == 0.4 and by["他可能想去西藏玩"]["hypothesis"] == 1  # 同 origin 同主题：上限 0.4
    assert by["他可能在看拉萨的天气"]["confidence"] == 0.6  # 别的来源不受这条纠正影响


async def test_forget_on_page_clears_topic_and_text(app, fake_llm):
    add_claim(app, "clm_t", "他可能在关注西藏旅行", topic="西藏旅行")
    await rpc(app).call("memory.forget", {"claim_id": "clm_t"}, None)
    for r in app.db.all("SELECT * FROM memory_corrections"):
        assert not r["topic"] and r["text"] == ""
    gone = app.db.one("SELECT * FROM memory_claims WHERE claim_id='clm_t'")
    assert gone["status"] == "forgotten" and gone["text"] == "" and not gone["topic"]
    _tibet_material(app, fake_llm)
    await app.memory.consolidate()
    by = {c["text"]: c for c in claims(app) if c["text"]}
    assert by["他可能想去西藏玩"]["confidence"] == 0.6 and by["他可能在看拉萨的天气"]["confidence"] == 0.6  # 主题词已清，不再封顶
    add_claim(app, "clm_ski", "他可能在关注滑雪", origin="device:android.photos", topic="滑雪")
    await rpc(app).call("memory.forget", {"claim_id": "clm_ski", "correction": False}, None)  # 整源删除逐条撤回：不算纠正
    assert app.db.one("SELECT count(*) AS n FROM memory_corrections WHERE origin='device:android.photos'")["n"] == 0


async def test_edit_and_confirm_on_page(app):
    add_claim(app, "clm_n", "他可能在起草一份保密协议", kind="fact", topic="保密协议")
    new = (await rpc(app).call("memory.claims.update", {"claim_id": "clm_n", "text": "他要准备保密协议的交接材料"}, None))["claim_id"]
    rule = app.db.one("SELECT * FROM memory_corrections")
    assert rule["action"] == "edit" and rule["text"] == "他可能在起草一份保密协议" and rule["origin"] == "file:fs"
    row = app.db.one("SELECT * FROM memory_claims WHERE claim_id=?", (new,))
    assert row["origin"] == "user_said" and row["confidence"] == 1.0 and row["hypothesis"] == 0 and row["topic"] == "保密协议"
    assert infer.corrected(app.db, "file:fs", None, "他可能在起草保密协议", lambda a, b: 1.0 if "保密协议" in a and "保密协议" in b else 0.0)
    # 确认：推测升级为用户确认，可顺带改类
    add_claim(app, "clm_g", "他可能在关注西藏旅行", topic="西藏旅行")
    up = (await rpc(app).call("memory.claims.confirm", {"claim_id": "clm_g", "kind": "commitment"}, None))["claim_id"]
    row = app.db.one("SELECT * FROM memory_claims WHERE claim_id=?", (up,))
    assert row["kind"] == "commitment" and row["origin"] == "user_said" and row["hypothesis"] == 0 and row["explicit"] == 1
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id='clm_g'")["status"] == "superseded"
    assert app.db.one("SELECT count(*) AS n FROM memory_corrections")["n"] == 1  # 确认不是纠正


# ---------- user_said 不可被模型丢 ----------
async def test_user_said_not_dropped_by_model(app, fake_llm):
    add_claim(app, "clm_u", "他住在北京", kind="fact", origin="user_said", topic="住处", conf=1.0, hyp=0, explicit=1)
    add_claim(app, "clm_p", "他喜欢美式咖啡", kind="preference", origin="user_said", conf=1.0, hyp=0, explicit=1, status="pending")
    app.session_store.add_message("main", "user", "周末去上海玩了")
    add_item(app, "照片元数据：上周在杭州拍了 40 张照片", source="device:photos", kind="photos", ref="obs_7", seen=time.time())
    fake_llm.responder = mem_responder(
        chat=lambda m: [{"kind": "fact", "text": "他住在上海", "source": "m1", "quote": "周末去上海玩了", "supersedes": "clm_u", "topic": "住处"}],
        material=lambda m: [{"kind": "fact", "text": "他可能住在杭州", "source": "n1", "quote": "在杭州拍了 40 张照片", "topic": "住处"}],
        verify_drop=(2,))[0]  # 核查想丢那条笔记（清单里排在新抽的两条之后）：用户明说的不能丢
    await app.memory.consolidate()
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id='clm_u'")["status"] == "kept"
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id='clm_p'")["status"] != "dropped"


async def test_user_said_superseded_only_by_users_own_correction(app, fake_llm):
    add_claim(app, "clm_u", "他住在北京", kind="fact", origin="user_said", conf=1.0, hyp=0, explicit=1)
    app.session_store.add_message("main", "user", "我上个月搬到杭州了")
    fake_llm.responder = mem_responder(chat=lambda m: [{"kind": "correction", "text": "他搬到杭州了", "source": "m1", "quote": "我上个月搬到杭州了", "supersedes": "clm_u"}])[0]
    await app.memory.consolidate()
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id='clm_u'")["status"] == "superseded"


# ---------- 多轮到清空、跳过条件 ----------
async def test_consolidate_rounds_until_drained(app, fake_llm, monkeypatch):
    set_pol(monkeypatch, {"pipeline.window_items": 2, "pipeline.round_pause_s": 0})
    for i in range(5):
        add_item(app, f"文件：第 {i} 份周报", ref=f"obs_r{i}", seen=time.time())
    batches = []

    def material(m):
        batches.append(m[0]["content"].count("[n"))
        return []
    fake_llm.responder = mem_responder(material=material)[0]
    res = await app.memory.consolidate()
    assert res["rounds"] == 3 and batches == [2, 2, 1]
    assert app.db.one("SELECT count(*) AS n FROM memory_items WHERE consolidated=0")["n"] == 0


async def test_rounds_yield_to_foreground(app, fake_llm, monkeypatch):
    set_pol(monkeypatch, {"pipeline.window_items": 1, "pipeline.round_pause_s": 0, "pipeline.yield_max_s": 0})
    for i in range(3):
        add_item(app, f"文件：第 {i} 份周报", ref=f"obs_y{i}", seen=time.time())
    fake_llm.responder = mem_responder()[0]
    monkeypatch.setattr(app.background, "user_busy", lambda: True)
    res = await app.memory.consolidate()
    assert res["rounds"] == 1 and app.db.one("SELECT count(*) AS n FROM memory_items WHERE consolidated=0")["n"] == 2  # 他在用：剩下的留给下次


async def test_assistant_only_window_is_not_skipped(app, fake_llm):
    app.session_store.add_message("main", "assistant", "已经帮你把会议改到周五下午三点了")
    r, seen = mem_responder()
    fake_llm.responder = r
    res = await app.memory.consolidate()
    assert res["outcome"] != "no_new_signal" and any(st == "memory/extract" for st, _ in seen)
    fake_llm.calls.clear()
    assert (await app.memory.consolidate())["outcome"] == "no_new_signal" and fake_llm.calls == []  # 没有新消息 / 条目：不调模型


def test_verify_verdicts_follow_the_source_not_a_shifted_index():
    """核查模型把编号写串时，改写的正文会落到别人的出处上（正文说阿里云欠费、出处是一条面试短信）：带了出处就按出处对回去，对不上的不用。"""
    from pam.mem.memory import Memory

    cited = [{"source": "n1", "text": "收到面试邀请"}, {"source": "n2", "text": "收到外卖送达短信"}, {"source": "n3", "text": "收到云服务欠费提醒"}]
    v, bad = Memory._align_verdicts([
        {"index": 0, "source": "n3", "verdict": "keep", "text": "他用的云服务欠费了"},   # 编号串了，出处唯一 → 挪到 2
        {"index": 1, "source": "n9", "verdict": "keep", "text": "他常点外卖"},           # 出处对不上任何一条 → 不用
        {"index": 1, "verdict": "keep"},                                                 # 没带出处 → 照编号
    ], cited)
    assert bad == 2
    assert v[2]["text"] == "他用的云服务欠费了" and 0 not in v
    assert v[1] == {"index": 1, "verdict": "keep"}
