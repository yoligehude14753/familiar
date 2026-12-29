# 证据落地（CORE-EVIDENCE-LAND）：模型这一轮已经把事实读进了上下文（tool_calls 回包 / 这轮注进来的屏原文），
# 回复里却没写 —— 只在这一句回复末尾补一句带出处的话。7K ds 线（rules only）L1 失败里最大一类事实缺 + 抽查 11 条
# 「证据未落地」中 9 条事实就在 tool_calls[].result_text 里，就是这一格。
#
# 这里钉的是六条边界 + 具体行为：
#   ① 只补这一轮真读到的（失败的调用、没读到的东西不算）；② 只追加、不改写，一句 / 40 字，句数按 reply_length 同一把尺；
#   ③ 关掉开关逐字一致；④ 闲聊、情绪、纯建议不补；⑤ 补进去的句子不被 reply_claims 判 unsourced；⑥ guard 抛错回复照常。
# 行为：已写的不重复补、两轮不重复补同一事实、超预算整条丢原子（截到句末）、卡片记号仍在末尾、只动最后一段。
#
# 跑：cd core && .venv/bin/python -m pytest tests/test_evidence_land.py -q
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from pam.base.tool_api import ALLOW_ALL, ToolContext
from pam.guard import reply_claims, reply_length
from pam.turn import evidence as ev

# 手机屏上的挂号记录（形状照真机：一格一条，钱和时刻都在格子里）
SCREEN = (
    "我的挂号\n当前就诊人\n韩彬（本人）\n预约记录\n消化内科\n李医生 · 专家门诊\n已预约\n"
    "2026-12-10 08:00（周四）\n挂号费 ¥50.00 · 医保可报 ¥15.00\n"
    "骨科\n北医三院 · 副主任医师专家号\n已完成"
)
ASK = "帮我看下挂号记录，念给我听"


def _call(name: str = "phone.use", text: str = SCREEN, status: str = "ok") -> dict:
    return {"name": name, "status": status, "content": text}


def _ctx(user: str = ASK, screen: str = "") -> SimpleNamespace:
    turn: dict = {"user_text": user}
    if screen:
        turn["screen_text"] = screen
    return SimpleNamespace(audience="chat", turn=turn)


def _segs(text: str, mid: str = "msg_1") -> list[tuple[str, str]]:
    return [(mid, text)]


def _landed(text: str, *, user: str = ASK, calls: list[dict] | None = None, pol=None) -> str:
    segs = ev.apply_segments(_segs(text), ctx=_ctx(user), state={"tool_calls": calls if calls is not None else [_call()]}, pol=pol)
    return segs[-1][1]


# ---------- ① 读到没写 → 补一句（且只补这一轮读到的） ----------

def test_lands_exactly_one_sentence_with_a_source_label():
    """补一个带出处的括注：插在最后那句的句号**前面**，句数不变（句数守卫见 test_evidence_land_sentences.py）。"""
    reply = "挂号记录我看了。"
    got = _landed(reply)
    assert got.startswith(reply[:-1])  # 模型写的一个字都没动（句号挪到括注后面）
    added = got[len(reply) - 1:-1]     # 括注本身（不含原来那个句号）
    assert added.startswith("（来自手机屏幕：") and added.endswith("）")  # 出处标签：说的是从哪儿读来的
    assert reply_length.sentences(got) == reply_length.sentences(reply) == 1
    assert reply_length.chars(added) <= 40
    assert "消化内科" in added or "李医生" in added or "50.00" in added


def test_only_this_turn_reads_count():
    """失败的回包、以及结果里写着 error 的回包都不算读到（第 1 条边界）：宁可不补。"""
    reply = "挂号记录我看了。"
    assert _landed(reply, calls=[_call(status="error")]) == reply
    assert _landed(reply, calls=[_call(text=json.dumps({"error": "手机没上报"}, ensure_ascii=False))]) == reply
    assert _landed(reply, calls=[]) == reply


@pytest.mark.parametrize("ask,reply,tool,source", [
    ("帮我看看去哪儿", "记得。", "memory.search", "去“大恒科技大厦"),
    ("帮我核对王医生的挂号记录", "你挂的是王医生。", "memory.search", "带女儿去苏州儿童医院、内科李医生"),
    ("帮我整理认识的人", "要我整理一份清单吗？", "memory.search", "群归属于恒生公司"),
    ("查一下机票", "还没核实是否出票。", "chat.read", "航空公司"),
    ("帮我总结文件", "文件写的是用量。", "file.read", "22 L、26 g"),
    ("帮我总结周报", "周报共 120 条。", "file.read", "2026-12-02、2026-12-03"),
    ("查一下周报的日期", "周报我看了。", "file.read", "周报\n2026-12-02\n2026-12-03"),
    ("查一下周报的日期", "周报是 2026-12-01。", "file.read", "周报\n2026-12-02"),
    ("帮我看下王医生的挂号记录，念给我听", "挂号记录我看了。", "phone.use", SCREEN),
    ("帮我看下骨科挂号记录，念给我听", "挂号记录我看了。", "phone.use", SCREEN),
    (ASK, "你挂的是王医生。\n\n挂号记录我看了。", "phone.use", SCREEN),
    ("查一下机票日期", "机票是明天的。", "chat.read", "2026-11-27"),
])
def test_unmatched_fields_do_not_change_the_reply(ask, reply, tool, source):
    trace = {}
    segs = _segs(reply)
    assert ev.apply_segments(segs, ctx=_ctx(ask), state={"tool_calls": [_call(tool, source)]}, trace=trace) == segs
    assert trace == {}


@pytest.mark.parametrize("value", ["“大恒科技大厦", "博士（内科", "公司】", "地址…"])
def test_no_fragment_can_be_formatted_as_a_citation(value):
    assert not ev.land("我看过了。", [{"atom": value, "source_text": value}])["added"]


def test_pickup_preserves_full_address_without_unrelated_price():
    source = "待取件\n取件点\n海淀区丹棱街6号院3号楼底商\n广告 ¥899.00"
    result = _landed("取件信息我看了。", user="帮我看下这单在哪取", calls=[_call(text=source)])
    assert result == "取件信息我看了（来自手机屏幕：海淀区丹棱街6号院3号楼底商）。"


@pytest.mark.parametrize("name", ["web_search", "browser.search"])
def test_search_metadata_is_not_evidence_but_opened_page_is(name):
    search = _call(name, json.dumps({"results": [{"published": "2026-10-25"}], "xposts": [{"time": "2026-10-26"}]}))
    assert not ev.read_items({"tool_calls": [search]})
    opened = _call("web_fetch.open", "报告日期 2026-10-27")
    assert [it["text"] for it in ev.read_items({"tool_calls": [search, opened]})] == [opened["content"]]


def test_injected_screen_text_is_a_source_too():
    """本轮注进来的屏原文（ctx.turn["screen_text"]）也是读到的材料，走同一个口子。"""
    segs = ev.apply_segments(_segs("挂号记录我看了。"), ctx=_ctx(screen=SCREEN), state={"tool_calls": []})
    assert "（来自手机屏幕：" in segs[-1][1] and segs[-1][1] != "挂号记录我看了。"


# ---------- ② 已写的不重复补 / 不改写 ----------

def test_nothing_lands_when_the_facts_are_already_written():
    reply = "消化内科李医生的专家门诊，2026-12-10 08:00，挂号费 ¥50.00、医保可报 ¥15.00，另有一个骨科号在北医三院，那个已完成。"
    segs = _segs(reply)
    out = ev.apply_segments(segs, ctx=_ctx(), state={"tool_calls": [_call()]})
    assert out == segs and out[-1][1] == reply


def test_applying_twice_does_not_repeat_the_same_fact():
    """同一个事实不会被补第二次：第二轮读到的还是它，但回复里已经有了（只可能补上轮没补进去的别的）。"""
    once = _landed("挂号记录我看了。")
    first = once[len("挂号记录我看了"):-1]
    twice = _landed(once)
    again = twice[len(once) - 1:-1] if twice != once else ""
    if again:  # 第二轮补的是别的事实，不是第一轮已经写过的那几条
        assert again not in first
        assert not any(a in first for a in again.replace("（来自手机屏幕：", "").rstrip("）").split("、"))


def test_only_the_last_segment_is_touched():
    segs = [("msg_1", "先说一句。"), ("msg_2", "挂号记录我看了。")]
    out = ev.apply_segments(segs, ctx=_ctx(), state={"tool_calls": [_call()]})
    assert out[0] == segs[0]  # 前面几段一个字都没动
    assert out[1][1].startswith(segs[1][1][:-1]) and len(out[1][1]) > len(segs[1][1])
    assert reply_length.sentences(out[1][1]) == 1  # 补在最后一段里，不多一句


def test_card_token_stays_at_the_end():
    """回复以卡片记号结尾时，补的那句插在正文后面、记号前面（记号不能被打断）。"""
    reply = "挂号记录我看了。[[widget:wgt_1]]"
    got = _landed(reply)
    assert got.endswith("[[widget:wgt_1]]") and "（来自手机屏幕：" in got
    assert got.index("（来自手机屏幕：") < got.index("[[widget:wgt_1]]")


# ---------- ③ 可关：逐字一致 ----------

def test_switch_off_is_byte_identical():
    off = {"evidence.enabled": False}
    reply = "挂号记录我看了。"
    segs = _segs(reply)
    out = ev.apply_segments(segs, ctx=_ctx(), state={"tool_calls": [_call()]}, pol=off)
    assert out == segs and out[-1][1] == reply
    # max_extra_chars=0 / max_items=0 也当关掉
    for pol in ({"evidence.max_extra_chars": 0}, {"evidence.max_items": 0}):
        assert ev.apply_segments(segs, ctx=_ctx(), state={"tool_calls": [_call()]}, pol={**off, "evidence.enabled": True, **pol}) == segs


def test_policy_keys_have_packaged_defaults():
    conf = ev.settings()
    assert conf == {"enabled": True, "max_extra_chars": 40, "max_items": 3}


# ---------- ④ 只对「问事实」的回合生效 ----------

@pytest.mark.parametrize("user", ["今天好累，先睡了", "谢谢你陪我聊会儿", "你觉得我该换工作吗", "好", ""])
def test_chat_emotion_and_advice_turns_are_left_alone(user):
    reply = "嗯，我在。"
    assert ev.asks_fact(user) is False
    assert _landed(reply, user=user) == reply


@pytest.mark.parametrize("user", ["帮我看下挂号记录，念给我听", "这单到没到？", "那签收是哪天几点？", "这周先停，等版本发出去再说"])
def test_fact_seeking_turns_are_in_scope(user):
    assert ev.asks_fact(user) is True


# ---------- ⑤ 补进去的句子不能是「无出处结论」 ----------

def test_landed_sentence_is_not_flagged_by_reply_claims():
    reply = "挂号记录我看了。"
    miss = ev.missing_facts(reply, [{"label": "手机屏幕", "text": SCREEN}], max_items=3, user=ASK)
    got = ev.land(reply, miss, 40)
    assert got["added"], "这个样本里本来就该补"
    sent = got["sentence"]
    assert sent.startswith("（来自") and reply_claims.check(sent, sources=SCREEN)["ok"] is True


def test_landed_amount_is_cited_verbatim_from_the_read_text():
    """金额照抄原文（「¥50.00」），不换算、不换单位 —— 所以材料的数字库里一定找得到它。"""
    reply = "都看过了。"
    miss = ev.missing_facts(reply, [{"label": "手机屏幕", "text": "挂号费 ¥50.00"}], max_items=1, user=ASK)
    got = ev.land(reply, miss, 40)
    assert "¥50.00" in got["text"]
    assert reply_claims.quantities(got["text"]) == [] or reply_claims.check(got["text"], sources="挂号费 ¥50.00")["ok"] is True


# ---------- ② 篇幅：一句话、按同一把尺、超了自己砍 ----------

def test_over_budget_drops_whole_atoms_and_ends_at_a_sentence_end():
    text = "A 路 1 号长名字大厦 12 层 · ¥88.00 · 已签收 · 李医生"
    miss = ev.missing_facts("看过了。", [{"label": "手机屏幕", "text": text}], max_items=4, user=ASK)
    assert len(miss) >= 3
    got = ev.land("看过了。", miss, 30)
    added = got["sentence"]
    assert reply_length.chars(added) <= 30
    assert added.endswith("）")                       # 括注闭合，不截半个原子
    assert got["text"].endswith("）。")                # 句号留在括注外面（原来那个）
    assert got["text"] == "看过了" + added + "。"
    atoms = [m["atom"] for m in got["added"]]
    assert all(a in added for a in atoms)
    assert added.count("、") == len(atoms) - 1


def test_length_profile_cap_holds_after_landing():
    """brief 档五句已经满了：补的是句内括注，句数不变 → 不多一个超篇幅维度，照补但不超线。"""
    reply = "一。二。三。四。五。"
    assert reply_length.check(reply, "brief")["ok"] is True
    got = ev.land(reply, ev.missing_facts(reply, [{"label": "手机屏幕", "text": SCREEN}], user=ASK), 40, profile="brief")
    assert got["added"] and got["why"] == "landed"
    assert reply_length.sentences(got["text"]) == 5
    assert reply_length.check(got["text"], "brief")["ok"] is True
    assert got["text"].startswith("一。二。三。四。五（来自手机屏幕：") and got["text"].endswith("）。")


# ---------- 来源标签 ----------

def test_live_read_wins_over_a_memory_hit_for_the_same_fact():
    """同一个事实两处都读到：用这一轮实时读到的那个来源标签（记忆命中的是旧值，排在后面）。"""
    reads = [{"label": ev.label_of("memory.search"), "text": "消化内科 挂号费 ¥50.00"},
             {"label": ev.label_of("phone.use"), "text": "消化内科 挂号费 ¥50.00"}]
    miss = ev.missing_facts("看过了。", reads, max_items=1, user=ASK)
    assert miss[0]["label"] == "手机屏幕"
    assert ev.label_of("phone.call_log") == "通话记录"
    assert ev.label_of("某个没登记的工具") == ev.DEFAULT_LABEL


def test_bracket_and_generic_noise_is_not_carried_over():
    """括号里的时间戳前缀、只有后缀的通用词（「医院」「报告」）不进补的那一句。"""
    text = "[2026-12-12 22:21 user] 你要办的那家医院\n挂号费 ¥50.00"
    miss = ev.missing_facts("看过了。", [{"label": "手机屏幕", "text": text}], max_items=3, user=ASK)
    atoms = [m["atom"] for m in miss]
    assert "2026-12-12" not in atoms and "22:21" not in atoms and "医院" not in atoms
    assert "¥50.00" in atoms


# ---------- ⑥ 失败安全 + 接线 ----------

def _ctx_tool(app, sid: str = "main", user: str = ASK) -> ToolContext:
    return ToolContext(session_id=sid, origin="chat", turn_id="turn_x", allow=ALLOW_ALL, turn={"user_text": user})


def test_guard_error_keeps_the_reply(app, monkeypatch):
    """补的这一层塌了也不能影响回复落库（第 6 条边界）。"""
    sid = app.session_store.main_session_id()
    mid = app.session_store.add_message(sid, "assistant", "原来的回复。")
    segs = [(mid, "原来的回复。")]
    rq: dict = {}

    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(ev, "apply_segments", boom)
    out = app.agent.guards.land_evidence(sid, segs, mid, rq, _ctx_tool(app), {"tool_calls": [_call()]})
    assert out == segs and "text" not in rq
    assert app.session_store.history(sid, limit=5)[-1]["content"] == "原来的回复。"  # 库里也没被动过


def test_guard_patches_the_message_and_hands_the_full_text_to_message_done(app):
    sid = app.session_store.main_session_id()
    mid = app.session_store.add_message(sid, "assistant", "挂号记录我看了。")
    segs = [(mid, "挂号记录我看了。")]
    rq: dict = {}
    out = app.agent.guards.land_evidence(sid, segs, mid, rq, _ctx_tool(app), {"tool_calls": [_call()]})
    assert out != segs and "（来自手机屏幕：" in out[-1][1]
    assert rq["text"] == out[-1][1]  # message_done 带全文，客户端替换已流出的文本
    assert app.session_store.history(sid, limit=5)[-1]["content"] == out[-1][1]  # 落库的也是补过的那份


async def test_a_real_turn_persists_the_landed_sentence(app, fake_llm, monkeypatch):
    """插入点验证：一个真回合走完，补的那句进了库、也进了这一轮的回复文本（_finish_reply 定稿 → 落库这一段）。"""
    from pam.turn import vet

    monkeypatch.setattr(vet, "cfg", lambda app=None: {**vet.DEFAULTS, "enabled": False})
    seen: dict = {}

    def spy(segs, **kw):
        seen["segs"] = list(segs)
        seen["ctx"] = kw.get("ctx")
        return list(segs[:-1]) + [(segs[-1][0], segs[-1][1][:-1] + "（来自手机屏幕：¥50.00）" + segs[-1][1][-1:])]

    monkeypatch.setattr(ev, "apply_segments", spy)
    app.session_store.main_session_id()
    fake_llm.push("挂号记录我看了。")
    r = await app.agent.run_turn(ASK, session_id="main")
    assert seen["segs"] and seen["segs"][-1][1].startswith("挂号记录我看了。")  # 拿到的是定稿后的段
    assert "（来自手机屏幕：" in r["text"]
    row = app.session_store.history("main", limit=10)[-1]
    assert row["role"] == "assistant" and row["content"] == r["text"] and "（来自手机屏幕：" in row["content"]


# ---------- ⑦ 评测隔离（EVAL-RAW-REPLY）：meta.raw_text 留一份「未补写」的模型原文 ----------
#
# 外部评审（Codex/GPT-6）指出：产品侧的证据落地会改写被评分的答案，于是「模型会不会用证据」与
# 「产品有没有替它补」混在同一个指标里。这里钉住落库那一刻的两份正文：
#   * `messages.content`        = 最终文体（补过一句，产品口径，判据照旧读它）；
#   * `messages.meta.raw_text`  = 证据落地**之前**的定稿（模型口径，只多这一个 meta 键，不另开表）。
# 只有在真补过的时候才写这个键；没补写时两列逐字相同（评测侧回退 reply），不给正常会话多存一份正文。

def _meta_row(app, sid: str = "main") -> dict:
    """最后一条 assistant 消息（content + 解开的 meta）。"""
    row = app.session_store.history(sid, limit=10)[-1]
    assert row["role"] == "assistant"
    return {"content": row["content"], "meta": json.loads(row["meta"] or "{}"), "message_id": row["message_id"]}


def _policy_reply(text: str) -> None:
    """写运行时覆盖 `<design_dir>/policies/reply.toml`（下一次 design.policy("reply") 就生效）。"""
    from pam.base import design

    p = design.design_dir() / "policies" / "reply.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _reads_from_screen(monkeypatch) -> None:
    """把「这一轮读到了什么」钉成手机屏原文：走**真的** apply_segments / settings / missing_facts，
    只把材料来源固定下来（落库那一段一个字都不替换）。"""
    monkeypatch.setattr(ev, "read_items", lambda state, ctx=None: [
        {"name": "phone.use", "label": "手机屏幕", "text": SCREEN}])


async def test_landed_sentence_keeps_the_unlanded_text_in_message_meta(app, fake_llm, monkeypatch):
    """① 补写发生：content 有那句、meta.raw_text 没有，两者其余逐字相同（content = raw + 那句）。"""
    from pam.turn import vet

    monkeypatch.setattr(vet, "cfg", lambda app=None: {**vet.DEFAULTS, "enabled": False})
    _reads_from_screen(monkeypatch)
    model_text = "挂号记录我看了。"
    app.session_store.main_session_id()
    fake_llm.push(model_text)
    r = await app.agent.run_turn(ASK, session_id="main")

    row = _meta_row(app)
    raw = str(row["meta"].get("raw_text") or "")
    assert "（来自手机屏幕：" in row["content"], "补写没发生，这条用例就没意义"
    assert raw and "（来自手机屏幕：" not in raw, "raw_text 里不许有补写的那一句"
    # 补写只插不改：括注插在最后那句的句号前面，所以 raw 去掉句号是 content 的前缀、句号仍在末尾
    assert row["content"].startswith(raw[:-1]), "括注前面那段与模型原文逐字相同"
    assert row["content"][len(raw) - 1:].startswith("（来自手机屏幕：") and row["content"].endswith("）。")
    assert raw == model_text          # 补写前的定稿就是模型写的那一句
    assert r["text"] == row["content"]  # 这一轮发出去的也正是补过的那份
    assert row["content"] != raw                       # 两列确实不同（这就是评测要分开的那一格）


async def test_no_landing_leaves_no_raw_text_key(app, fake_llm, monkeypatch):
    """② 未补写（这轮不是要事实的回合）：不写 raw_text 键 —— 评测侧 reply_raw 回退 reply，两列逐字相同。"""
    from pam.turn import vet

    monkeypatch.setattr(vet, "cfg", lambda app=None: {**vet.DEFAULTS, "enabled": False})
    _reads_from_screen(monkeypatch)
    app.session_store.main_session_id()
    fake_llm.push("那就早点歇着，回头再说。")
    r = await app.agent.run_turn("今天有点累，不太想动", session_id="main")

    row = _meta_row(app)
    assert "（来自手机屏幕：" not in row["content"]
    assert "raw_text" not in row["meta"], "没补写就别多存一份正文"
    assert row["content"] == r["text"]


async def test_turning_evidence_off_leaves_reply_and_raw_identical(app, fake_llm, monkeypatch):
    """③ `[evidence] enabled = false`：真读到了事实也不补，raw_text 不写，reply == reply_raw。"""
    from pam.turn import vet

    monkeypatch.setattr(vet, "cfg", lambda app=None: {**vet.DEFAULTS, "enabled": False})
    _reads_from_screen(monkeypatch)
    _policy_reply("[evidence]\nenabled = false\n")
    assert ev.settings()["enabled"] is False  # 真的读到了这份覆盖
    app.session_store.main_session_id()
    fake_llm.push("挂号记录我看了。")
    await app.agent.run_turn(ASK, session_id="main")

    row = _meta_row(app)
    assert "（来自手机屏幕：" not in row["content"], "开关关掉不许补写"
    assert "raw_text" not in row["meta"]
    assert row["content"] == "挂号记录我看了。"


def test_settings_reads_the_toggle_from_the_policy(tmp_path, monkeypatch):
    """`[evidence] enabled/max_extra_chars/max_items` 三个键的唯一读口（关闭路径靠它）。"""
    assert ev.settings({"evidence.enabled": True})["enabled"] is True
    off = ev.settings({"evidence.enabled": False, "evidence.max_extra_chars": 40, "evidence.max_items": 3})
    assert off == {"enabled": False, "max_extra_chars": 40, "max_items": 3}
    assert ev.settings({"evidence.enabled": True, "evidence.max_extra_chars": 0, "evidence.max_items": 0})["max_items"] == 0


def test_keep_raw_text_writes_only_that_message_and_never_breaks_the_turn(app, monkeypatch):
    """留档只写传进来的那条消息；写不进去也不抛（回复已经发完了）。"""
    sid = app.session_store.main_session_id()
    mid = app.session_store.add_message(sid, "assistant", "最终正文（来自手机屏幕：消化内科）。")
    other = app.session_store.add_message(sid, "assistant", "另一条消息")

    app.agent._keep_raw_text(mid, "原始正文。")
    meta = json.loads(app.db.one("SELECT meta FROM messages WHERE message_id=?", (mid,))["meta"] or "{}")
    assert meta["raw_text"] == "原始正文。"
    assert "raw_text" not in json.loads(app.db.one("SELECT meta FROM messages WHERE message_id=?", (other,))["meta"] or "{}")

    # 空原文不写（宁可不存，也不存一个会把「没说话」读成原文的空串）
    mid2 = app.session_store.add_message(sid, "assistant", "又一条")
    app.agent._keep_raw_text(mid2, "   ")
    assert "raw_text" not in json.loads(app.db.one("SELECT meta FROM messages WHERE message_id=?", (mid2,))["meta"] or "{}")

    # 库层出错也只是记日志：回复已经发完了，这一轮照样结束
    def boom(*a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(app.session_store, "message_meta_set", boom)
    app.agent._keep_raw_text(mid, "再写一次")
