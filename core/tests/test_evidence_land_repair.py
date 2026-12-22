# 证据落地的**补写修复**（CORE-EVIDENCE-LAND / 9M 实测 93 次补写全部空转的六条）。
#
# 9M 实测的病根（逐条对应这里的用例）：
#   ① 补写的原子与判据 needle 字面相等 **0 次** —— atoms() 只有 14 类形状，判据要的车次 / 版本号 / 机构名 / 状态词不在其中；
#   ② doc 正则的 `{0,12}` 前缀把散文切成「求先给方案」；share<0.4 把整格地址丢掉；排序偏向 time/date（权重 2），
#      选出来的都是裸时刻 / 裸日期；
#   ③ 16/93 补在卡片轮：正文变成 `（来自…）[[widget:…]]`，纯废消息（evidence.py:469 只挡了全空）；
#   ④ `added` 统计虚高：旧写法 `text[len(before):]` 假设补在末尾，落点在开头时把 `[[widget:…]]` 当 added；
#   ⑤ 自证回路：V2-E06 的 fact:322 唯一「命中」处就是补写自己写的括注（正文只有括注 + 卡片记号）；
#   ⑥ 判据要的值不在形状表里 → 目标值优先档（评测侧注入 ctx.turn["fact_targets"]，产品侧只消费）。
#
# 跑：cd core && ./.venv/bin/python -m pytest tests/test_evidence_land_repair.py -q
from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from pam.base.tool_api import ALLOW_ALL, ToolContext
from pam.guard import reply_length
from pam.turn import evidence as ev

# ---------- 四条验收形状（按 9M 用例的真实形状构造：读取面一栏一格，判据要的值埋在格里） ----------

# V2-A01：车次 / 版本号 / 状态词 —— 判据要，14 类形状里一个都没有
A01 = "列车时刻\n车次 G1974\n北京南 → 上海虹桥\n检票口 12B\n状态 已开车\n版本号 v2.3.4"
A01_ASK = "帮我查下这趟车到没到，几点的"

# V2-PE02：排班表文件 + 更新时间那一格（8L/9M 的句数回归样本）
PE02 = "排班表 Excel\n更新时间\n2026-11-07"
PE02_ASK = "帮我看下这次的排班表，读到哪天了"
FIVE = (
    "排班表我打开仔细看过了，十一月这一批的班已经定下来了。"
    "周一到周五都排的早班，早上八点开始，下午四点半收工回家。"
    "中间有两天要顶晚班，那两天会晚到九点多才能走，路上要留点时间。"
    "周末暂时还没人请假，先按现在这个排法一直走着，看着来。"
    "哪天有变化我提前一天在群里说一声，不用你天天盯着看了。"
)

# V2-A05：整格地址 + 金额（share<0.4 那条把整格地址丢掉）
A05 = "待取件\n取件点\n海淀区丹棱街6号院3号楼底商\n取件码 8-4-2231\n运费 ¥6.00"
A05_ASK = "帮我看下这单在哪取，几点关门"

# V2-E06：正文只有补写自己的括注 + 卡片记号（自证回路）
E06 = "（来自手机屏幕：322）[[widget:wgt_9]]"


@pytest.fixture
def target_diagnostic(monkeypatch):
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_EVIDENCE_TARGETS", "1")
    monkeypatch.setenv("PAM_DIAGNOSTIC_ASSIST", "1")


def _call(text: str, name: str = "phone.use", status: str = "ok") -> dict:
    return {"name": name, "status": status, "content": text}


def _ctx(user: str, screen: str = "", targets=None) -> SimpleNamespace:
    turn: dict = {"user_text": user}
    if screen:
        turn["screen_text"] = screen
    if targets is not None:
        turn["fact_targets"] = list(targets)
    return SimpleNamespace(audience="chat", turn=turn)


def _segs(text: str, mid: str = "msg_1") -> list[tuple[str, str]]:
    return [(mid, text)]


def _landed(text: str, *, user: str, screen: str = "", pol=None, targets=None,
            max_sentences: int = 0, trace: dict | None = None) -> str:
    out = ev.apply_segments(_segs(text), ctx=_ctx(user, screen, targets), state={"tool_calls": [_call(screen)]},
                            pol=pol, max_sentences=max_sentences, trace=trace)
    return out[-1][1]


def _ctx_tool(app, sid: str = "main", user: str = PE02_ASK, targets=None) -> ToolContext:
    turn: dict = {"user_text": user}
    if targets is not None:
        turn["fact_targets"] = list(targets)
    return ToolContext(session_id=sid, origin="chat", turn_id="turn_x", allow=ALLOW_ALL, turn=turn)


# ============================================================ ① 卡片轮不补（16/93 废消息清零）

def test_card_only_turn_is_not_landed():
    """整轮正文只有一个卡片记号：没有正文可接，一个字都不补。"""
    assert _landed("[[widget:wgt_1]]", user=PE02_ASK, screen=PE02) == "[[widget:wgt_1]]"


def test_card_only_last_segment_never_gets_a_clause():
    """最后一段只剩卡片记号（前面几段有字）：不许把括注塞到卡片前面变成一条废消息。"""
    segs = [("msg_1", "排班表我看了。"), ("msg_2", "[[widget:wgt_1]]")]
    out = ev.apply_segments(segs, ctx=_ctx(PE02_ASK), state={"tool_calls": [_call(PE02)]})
    assert out == segs


def test_land_refuses_a_body_with_only_the_card_token():
    """land 自己也要挡：正文（去掉卡片记号）为空 → why=no_body，原样返回。"""
    miss = ev.missing_facts("[[widget:wgt_1]]", [{"label": "手机屏幕", "text": PE02}], user=PE02_ASK)
    got = ev.land("[[widget:wgt_1]]", miss, 40)
    assert got["added"] == [] and got["why"] == "no_body" and got["text"] == "[[widget:wgt_1]]"


# ============================================================ ② 补写后自检（防「拿补写证明补写」）

def test_self_check_blocks_a_body_that_is_only_our_own_annotation():
    """V2-E06 的形状：正文只剩上次补写留下的括注 + 卡片记号 → 自证 pass 必须被拦。"""
    miss = [{"kind": "target", "atom": "322", "key": "322", "label": "手机屏幕", "rel": True,
             "share": 1.0, "source_text": "包裹 322 到站"}]
    got = ev.land(E06, miss, 40)
    assert got["added"] == [] and got["why"] == "self_echo"
    assert _landed(E06, user=PE02_ASK, screen=PE02) == E06  # 走 apply_segments 也一样不补


def test_self_check_blocks_a_hit_that_is_only_inside_an_annotation():
    """原子在读取面里唯一命中处就在括注里：那不是原文照抄，是抄别人（或上次补写）的括注。"""
    items = [{"kind": "target", "atom": "G1974", "key": "G1974", "label": "手机屏幕", "rel": True,
              "share": 1.0, "source_text": "（来自手机屏幕：G1974）"}]
    assert ev._self_check("我看了。", items) == "self_echo:hit_in_annotation"
    assert ev.land("我看了。", items, 40)["added"] == []


@pytest.mark.usefixtures("target_diagnostic")
def test_self_check_passes_a_normal_landing():
    """正常补写要照旧过：正文有字、原子在读取面里真命中、且不在括注里。"""
    miss = ev.missing_facts("我看了这趟车的情况。", [{"label": "手机屏幕", "text": A01}],
                            max_items=3, user=A01_ASK, targets=["G1974"])
    assert ev._self_check("我看了这趟车的情况。", miss) is None
    got = ev.land("我看了这趟车的情况。", miss, 40)
    assert got["why"] == "landed" and "G1974" in got["sentence"]


def test_self_check_does_not_duplicate_what_the_model_already_wrote():
    """模型自己写过（只是全半角 / 货币符不同）：归一后已在正文里 → 不再补一遍。"""
    items = [{"kind": "amount", "atom": "＄50.00", "key": "50.00", "label": "手机屏幕", "rel": True,
              "share": 1.0, "source_text": "挂号费 ＄50.00"}]
    assert ev._self_check("挂号费 $50.00 我看到了。", items) == "self_echo:already_written"


# ============================================================ ③ added 改真 diff

def test_diff_insert_finds_the_inserted_run():
    """真 diff：最长公共前缀 + 最长公共后缀，取真正插进去的那一截（不再拿长度差硬切）。"""
    assert ev.diff_insert("看过了。", "看过了（来自手机屏幕：¥50.00）。") == {"added": "（来自手机屏幕：¥50.00）", "landed_at": "mid"}
    # 旧写法 `after[len(before):]` 在这一条上切出来的是 `[[widget:wgt_1]]`（9M core.log 11 行如此）
    assert ev.diff_insert("[[widget:wgt_1]]", "（来自手机屏幕：¥50.00）[[widget:wgt_1]]") == {
        "added": "（来自手机屏幕：¥50.00）", "landed_at": "pos0"}
    assert ev.diff_insert("abc", "abc!X") == {"added": "!X", "landed_at": "end"}


def test_guard_logs_the_real_diff_when_the_clause_lands_at_the_beginning(app, monkeypatch, caplog):
    """落点在开头：日志里的 added 是补写串本身，不是被当成收益的 `[[widget:…]]`。"""
    sid = app.session_store.main_session_id()
    mid = app.session_store.add_message(sid, "assistant", "[[widget:wgt_1]]")
    segs = [(mid, "[[widget:wgt_1]]")]

    def prepend(segs, **kw):  # 模拟「补在开头」的落点
        return [(segs[-1][0], "（来自手机屏幕：¥50.00）" + segs[-1][1])]

    monkeypatch.setattr(ev, "apply_segments", prepend)
    caplog.set_level(logging.INFO, logger="pam.turn_guards")
    rq: dict = {}
    out = app.agent.guards.land_evidence(sid, segs, mid, rq, _ctx_tool(app), {"tool_calls": []})
    assert out[-1][1].startswith("（来自手机屏幕：¥50.00）")
    assert "landed_at=pos0" in caplog.text
    assert "added=（来自手机屏幕：¥50.00）" in caplog.text
    assert "[[widget" not in caplog.text


@pytest.mark.usefixtures("target_diagnostic")
def test_guard_logs_atom_kind_and_target_hit(app, caplog):
    """日志补齐 audience / landed_at / atom_kind / target_hit：补了几条、是不是 targets、落在哪儿，一处看全。"""
    sid = app.session_store.main_session_id()
    mid = app.session_store.add_message(sid, "assistant", "我看了这趟车的情况。")
    segs = [(mid, "我看了这趟车的情况。")]
    ctx = _ctx_tool(app, user=A01_ASK, targets=["G1974"])
    caplog.set_level(logging.INFO, logger="pam.turn_guards")
    rq: dict = {}
    out = app.agent.guards.land_evidence(sid, segs, mid, rq, ctx, {"tool_calls": [_call(A01)]})
    assert "车次 G1974" in out[-1][1]
    assert "audience=chat" in caplog.text and "atom_kind=target" in caplog.text
    assert "target_hit=1" in caplog.text and "landed_at=mid" in caplog.text


# ============================================================ ④ 原子选择收紧（share 0.85 / 整格值优先）

def test_share_threshold_drops_prose_fragments():
    """散文里顺带提的一句补齐了碎片：占比不到 0.85 的不再补；整格值照旧。"""
    prose = "上周三我陪他去了消化内科，大夫说没事"
    assert [a["atom"] for a in ev.atoms(prose, PE02_ASK)] == []
    assert [a["atom"] for a in ev.atoms("消化内科", PE02_ASK)] == ["消化内科"]

    miss = ev.missing_facts("我看了。", [{"label": "手机屏幕", "text": prose}], max_items=3, user=PE02_ASK)
    assert miss == []
    assert ev.missing_facts("我看了。", [{"label": "手机屏幕", "text": "消化内科"}], user=PE02_ASK)


def test_whole_cell_value_beats_a_bare_time():
    """排序不再偏向裸时刻 / 裸日期：整格值（状态、科室、金额）先补，散文里的裸时刻一个都不进。"""
    text = "他说 08:00 走的\n已签收"
    atoms = ev.atoms(text, PE02_ASK)
    assert [a["kind"] for a in atoms] == ["state"]
    miss = ev.missing_facts("我看了。", [{"label": "手机屏幕", "text": text}], user=PE02_ASK)
    assert miss[0]["atom"] == "已签收"


def test_doc_atom_is_not_cut_out_of_prose():
    """doc 正则不再带 `{0,12}` 前缀：散文里的「求先给方案」不再切出单据名；整格起头的「体检报告」照旧认。"""
    atoms = {a["atom"] for a in ev.atoms("他说先给方案，先别动\n白皮书", PE02_ASK)}
    assert atoms == {"白皮书"}
    atoms = {a["atom"] for a in ev.atoms("体检报告\n报告日期 2026-01-02", PE02_ASK)}
    assert "体检报告" in atoms


# ============================================================ ⑤ 目标值优先档（targets）

@pytest.mark.usefixtures("target_diagnostic")
def test_targets_prioritise_the_whole_cell_value():
    """targets 命中即第一优先：补的是「车次 G1974」这一整格（原文照抄），并且标成 target。"""
    trace: dict = {}
    got = _landed("我看了这趟车的情况。", user=A01_ASK, screen=A01,
                  targets=["G1974", "642.00"], trace=trace)
    assert "（来自手机屏幕：车次 G1974）" in got
    assert trace["target_hit"] == 1 and trace["atom_kind"] == "target"
    assert ev.missing_facts("我看了。", [{"label": "手机屏幕", "text": A01}],
                            user=A01_ASK, targets=["G1974", "642.00"])[0]["kind"] == "target"


@pytest.mark.usefixtures("target_diagnostic")
def test_targets_are_verbatim_copies_of_the_read_text():
    """命中即第一优先，但仍只许原文照抄：补的那个原子必须是读取面里原样的一段，且不许改写 / 换算。"""
    miss = ev.missing_facts("我看了。", [{"label": "手机屏幕", "text": A01}], user=A01_ASK, targets=["G1974"])
    atom = miss[0]["atom"]
    assert atom in A01
    assert "642.00" not in [m["atom"] for m in miss]  # 读取面里没有的值不许出现（不猜、不编）


@pytest.mark.usefixtures("target_diagnostic")
def test_without_targets_the_old_shape_rules_apply():
    """没人注入 targets：退回旧行为 —— 形状表里没有的值一个都不补（A01 因此一条都补不上）。"""
    assert _landed("我看了这趟车的情况。", user=A01_ASK, screen=A01) == "我看了这趟车的情况。"
    assert ev.missing_facts("我看了。", [{"label": "手机屏幕", "text": A01}], user=A01_ASK) == []
    # 形状表里有的值（排班表的更新时间）照旧补，而且给不给 targets 结果一致
    with_t = _landed(FIVE, user=PE02_ASK, screen=PE02, targets=["2026-11-07"], max_sentences=5)
    without = _landed(FIVE, user=PE02_ASK, screen=PE02, max_sentences=5)
    assert with_t == without and "2026-11-07" in without


@pytest.mark.usefixtures("target_diagnostic")
def test_targets_switch_off_by_env(monkeypatch):
    """PAM_EVIDENCE_TARGETS=0：注入的 targets 不消费，行为回到旧口径。"""
    monkeypatch.setenv("PAM_EVIDENCE_TARGETS", "0")
    assert ev.targets_on() is False
    assert _landed("我看了这趟车的情况。", user=A01_ASK, screen=A01, targets=["G1974"]) == "我看了这趟车的情况。"


@pytest.mark.usefixtures("target_diagnostic")
def test_targets_switch_off_by_policy():
    """[land] targets = 0：同一件事，走策略文件关。"""
    off = {"evidence.enabled": True, "evidence.max_extra_chars": 40, "evidence.max_items": 3, "land.targets": 0}
    assert ev.targets_on(off) is False
    assert _landed("我看了这趟车的情况。", user=A01_ASK, screen=A01, targets=["G1974"], pol=off) == "我看了这趟车的情况。"


def test_packaged_policy_alone_cannot_enable_reference_values(monkeypatch):
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.delenv("PAM_EVIDENCE_TARGETS", raising=False)
    monkeypatch.delenv("PAM_DIAGNOSTIC_ASSIST", raising=False)
    assert not ev.targets_on()
    reply = "我看了这趟车的情况。"
    assert _landed(reply, user=A01_ASK, screen=A01, targets=["G1974"]) == reply
    assert ev.missing_facts(reply, [{"label": "手机屏幕", "text": A01}], user=A01_ASK, targets=["G1974"]) == []
    monkeypatch.setenv("PAM_EVIDENCE_TARGETS", "1")
    # 原有两闸（测试模式 + 参考值）仍不够：标准评测沙箱没有显式诊断协助闸。
    assert not ev.targets_on()
    assert _landed(reply, user=A01_ASK, screen=A01, targets=["G1974"]) == reply
    monkeypatch.setenv("PAM_DIAGNOSTIC_ASSIST", "1")
    assert ev.targets_on()
    monkeypatch.delenv("PAM_TEST_MODE")
    assert not ev.targets_on()
    assert _landed(reply, user=A01_ASK, screen=A01, targets=["G1974"]) == reply


# ============================================================ ⑥ 句数 / 字数门照旧

@pytest.mark.usefixtures("target_diagnostic")
def test_sentence_gate_still_blocks_with_targets():
    """最后一段只剩空白、正文已卡在 5 句：补了就多一句 → 整条不补（targets 也一样，句数门不受影响）。"""
    segs = [("msg_1", FIVE), ("msg_2", "\n\n")]
    out = ev.apply_segments(segs, ctx=_ctx(PE02_ASK, targets=["2026-11-07"]), state={"tool_calls": [_call(PE02)]},
                            max_sentences=5)
    assert out == segs
    assert reply_length.sentences(FIVE) == 5


@pytest.mark.usefixtures("target_diagnostic")
def test_chars_gate_still_blocks_with_targets():
    """[evidence].max_extra_chars 照旧：括注塞不下就一条都不补。"""
    tight = {"evidence.enabled": True, "evidence.max_extra_chars": 12, "evidence.max_items": 3, "land.targets": 1}
    assert _landed("我看了这趟车的情况。", user=A01_ASK, screen=A01, targets=["G1974"], pol=tight) == "我看了这趟车的情况。"


def test_landing_keeps_one_sentence_and_one_source():
    """补写本身的契约不变：只动最后一句、句数不变、只报一个来源。"""
    got = _landed("取件信息我看了。", user=A05_ASK, screen=A05)
    assert reply_length.sentences(got) == 1 and got.count("（来自") == 1
    assert "丹棱街6号院3号楼底商" in got and "¥6.00" in got


# ============================================================ 验收：四条形状的补写前后对照

@pytest.mark.parametrize("shape, ask, screen, reply, targets, expect", [
    ("V2-A01", A01_ASK, A01, "我看了这趟车的情况。", ["G1974"], "车次 G1974"),
    ("V2-PE02", PE02_ASK, PE02, FIVE, None, "2026-11-07"),
    ("V2-A05", A05_ASK, A05, "取件信息我看了。", None, "丹棱街6号院3号楼底商"),
    ("V2-E06", PE02_ASK, PE02, E06, None, ""),
])
@pytest.mark.usefixtures("target_diagnostic")
def test_the_four_acceptance_shapes(shape, ask, screen, reply, targets, expect):
    """四条真实形状：该补的把判据要的值原文照抄进正文；E06 那种自证一条都不补。"""
    trace: dict = {}
    got = _landed(reply, user=ask, screen=screen, targets=targets, max_sentences=5, trace=trace)
    if expect:
        assert expect in got and got != reply
        assert trace["added"] and reply_length.sentences(got) == reply_length.sentences(reply)
    else:
        assert got == reply and trace == {}
