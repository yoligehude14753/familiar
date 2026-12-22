# 选项体系统一（docs/design/options.md）：选项的文字只由模型出，代码里没有写死的选项文案。
# 线上 11-16 00:09 那条「你平时用的是哪台手机？一台 A，一台 B」是个选择题却没有选项卡：模型没调 widget.options（约 79% 的回复漏），
# 正文末尾还抄了旧消息的 token。现在：主模型自己放（提示词要求）→ 漏了就由 option_agent 单独问一次模型（输出 JSON）→ 模型不可用就不出卡。
# 11-16 晚（UNIFY-SPEC）：连「要不要去问」也不再用词表预筛——回合结束没带卡就交给模型判断 need；点选项 = 他说了那句话，没有 dismiss 标记，也没有「不用 / 算了」词表。
# 跑：PYTHONPATH=core/src:diary/src python -m pytest tests/test_option_unify.py -q -p no:cacheprovider
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json
import pathlib
import re

import pytest
from conftest import tool_call

from pam.chat import cards
from pam.model import model_gate
from pam.turn import option_agent
from pam.model.llm import LLMError
from pam.chat.presentations import token

# 线上那条的正文（设备型号是设备清单里的，不是聊天内容）：问号在句中，结尾是「那台。」
SHOT = ("问你一件小事，不想答就跳过：你平时用的是哪台手机？现在连着两台，一台 Xiaomi 2312DRA50C（通讯录、短信这些权限都开了），"
        "一台 Redmi K20 Pro（多项权限是关的，看着像测试机）。以后派手机上的活我就默认走你说的那台。")
pytestmark = pytest.mark.option_agent
MARK = "只输出 JSON：{\"need\""  # 选项补全那次调用的系统提示里的固定一句


def is_agent(messages) -> bool:
    return any(MARK in (m.get("content") or "") for m in messages if m.get("role") == "system")


def agent_says(need: bool, *opts, tier3: str = "blocked_decision"):
    """选项模型的回答：opts 是模型自己「想出来」的文字（测试里随便写，证明卡上的字只来自它）。
    tier3 = Tier 3 判定标签（option_agent.tier3_due 认的那几个词）：这些用例问的都是「等他拍板才能往下走」，默认按这一档。"""
    return json.dumps({"need": need, "tier3": tier3, "options": list(opts)}, ensure_ascii=False)


def only_agent(fake_llm, reply):
    """选项模型答 reply，其余调用照默认；返回「选项模型被调了几次」的计数器。"""
    n = {"agent": 0}

    def r(m, role, t):
        if is_agent(m):
            n["agent"] += 1
            return reply() if callable(reply) else reply
        return "好的。"

    fake_llm.responder = r
    return n


async def turn(app, *a, **k):
    """跑一轮并等后台补选项做完（回复先发、卡稍后补：卡不在 run_turn 的返回里，要等 settle_options）；把补上的 option 卡并进 res["presentations"]。"""
    res = await app.agent.run_turn(*a, **k)
    await app.agent.settle_options()
    have = {p["presentation_id"] for p in res["presentations"]}
    res["presentations"] = res["presentations"] + [p for m in res["message_ids"] for p in app.presentations.for_message(m) if p["kind"] == "option" and p["presentation_id"] not in have]
    return res


def texts(opts):
    return [o["text"] for o in opts]


# ---------- 不再按词预筛：要不要出由模型判断 ----------
def test_no_wording_prefilter_left():
    """option_agent 里没有「像不像在问」的词表和 should_check；只剩结构上的闸（空正文、简报类）。"""
    assert not hasattr(option_agent, "should_check") and not hasattr(option_agent, "_TRIGGER") and not hasattr(option_agent, "DISMISS_RULE")
    src = "\n".join(l for l in pathlib.Path(option_agent.__file__).read_text().splitlines() if not l.lstrip().startswith("#"))
    assert "re.compile" not in src and "import re" not in src
    assert option_agent.worth_asking(SHOT) and option_agent.worth_asking("今天这么忙还是早点休息吧。") and option_agent.worth_asking("麻烦你挑一个")  # 有正文就问模型
    assert not option_agent.worth_asking("") and not option_agent.worth_asking("[[widget:wgt_0123456789ab]]")
    assert not option_agent.worth_asking("要不要看看这封简报？", "letter")  # 简报自带卡


async def test_non_question_reply_is_still_judged_by_the_model(app, fake_llm):
    """没有问号、没有任何「要不要」：「麻烦你挑一个」。旧词表漏掉的，现在模型说 need 就出卡；修辞问句 / 纯告知模型说不需要就不出。"""
    n = only_agent(fake_llm, agent_says(True, "选周五", "选周六"))
    fake_llm.push("周五和周六都有空位，麻烦你挑一个")
    res = await turn(app, "约个时间", session_id="main")
    assert [texts(p["data"]["options"]) for p in res["presentations"] if p["kind"] == "option"] == [["选周五", "选周六"]] and n["agent"] == 1
    n = only_agent(fake_llm, agent_says(False))
    fake_llm.push("今天这么忙还是早点休息吧。")  # 修辞问句：旧词表会误触；现在模型判断不需要
    res = await turn(app, "累", session_id="main")
    assert [p for p in res["presentations"] if p["kind"] == "option"] == [] and n["agent"] == 1  # 问了，模型说不用


def test_code_has_no_hardcoded_option_text():
    """选项文字不能写在代码里：option_agent 的实现里只有给模型的命名建议，没有任何一项会直接挂到卡上的字。"""
    src = pathlib.Path(option_agent.__file__).read_text()
    code = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith("#"))
    assert not re.search(r'\{"text":\s*"', code)  # 没有字面量选项
    assert "default_options" not in code and "plan_options" not in code
    assert not (pathlib.Path(option_agent.__file__).parent / "proactive_choice.py").exists()
    assert not (pathlib.Path(option_agent.__file__).parent / "option_infer.py").exists()


def test_old_decline_wordlist_and_dismiss_semantics_are_gone():
    """旧词表（decline_patterns）和 dismiss 标记语义已从选项这条链里删掉：策略文件、工具校验、补全、形状规则里都没有。"""
    from pam.base import design
    from pam.turn import option_shape
    from pam.tools import reply as builtin_tools

    root = pathlib.Path(option_agent.__file__).parent.parent  # pam/ 根
    assert "decline_patterns" not in (root / "prompts/policies/tools.toml").read_text()
    assert "agent_tail_chars" not in (root / "prompts/policies/tools.toml").read_text()
    assert "decline_patterns" not in design.policy("tools").get("options", {})
    assert not hasattr(builtin_tools, "_decline_re") and not hasattr(builtin_tools, "SKIP") and not hasattr(option_shape, "SKIP")
    for f in (option_agent, option_shape):
        code = "\n".join(l for l in pathlib.Path(f.__file__).read_text().splitlines() if not l.lstrip().startswith("#"))
        assert "dismiss" not in code and "decline" not in code, f.__name__
    code = pathlib.Path(builtin_tools.__file__).read_text()
    a = code.index("async def create_options")
    assert "dismiss" not in code[a:code.index("def _may_stay_silent")] and "decline" not in code[a:code.index("def _may_stay_silent")]


def test_when_to_offer_options_is_written_once():
    """「何时出选项」只写在 blocks/shared/presentations.md 的一条里；其它三处（brief.md、widget 工具说明、选项模型的提示词）只指向它或原文引用它。"""
    from pam import prompts
    from pam.tools.widget import register as register_widget_tools

    rule = option_agent.when_rule()
    assert rule and "必须同时给一键选项" in rule
    blk = prompts.load("blocks/shared/presentations")
    assert blk.count("何时出选项") == 1
    line = next(l for l in prompts.load("tools/brief").splitlines() if l.startswith("- options："))
    wsrc = pathlib.Path(register_widget_tools.__code__.co_filename).read_text()
    wdesc = wsrc[wsrc.index('"options": Action(create_options'):].split("audiences=U)", 1)[0]
    for text in (line, wdesc):
        assert "先不用" not in text and "不用 / 算了" not in text and "跳过" not in text and "不算拒绝" not in text  # 旧的几种说法没了
        assert "卡片和选项" in text  # 都指向同一处
    sys = prompts.render("steps/option_agent", audience="聊天回复", when_rule=rule, max=4, chars=20, reply="x")
    assert rule in sys and "{{" not in sys and "dismiss" not in sys


# ---------- 模型的输出怎么把关：只看形状，不改字、不补字、不认「不用」 ----------
def test_clean_shapes(app):
    c = lambda d, a="chat": option_agent.clean(app, d, a)  # noqa: E731
    assert c({"need": False, "options": ["好"]}) == []  # 模型说不需要
    assert c("乱写") == [] and c(None) == [] and c({"need": True, "options": "x"}) == []
    assert c({"need": True, "options": ["A", "A", " B "]}) == [{"text": "A"}, {"text": "B"}]  # 去重、去空白，只有文字
    assert texts(c({"need": True, "options": ["x" * 21, "好"]})) == ["好"]  # 超长的丢掉，不截字
    assert len(c({"need": True, "options": list("ABCDEF")})) == 4  # 最多 4 个
    assert c({"need": True, "options": [{"text": "好", "dismiss": True}]}) == [{"text": "好"}]  # 老格式的 dismiss 被丢掉，不带进卡
    # 「先不用 / 跳过 / 算了」不是特殊词：模型写了就是普通选项，位置、个数都不动
    assert texts(c({"need": True, "options": ["先不用", "订周五", "跳过", "算了"]})) == ["先不用", "订周五", "跳过", "算了"]
    assert texts(c({"need": True, "options": ["先不用", "去办"]}, "delivery")) == ["先不用", "去办"]
    # 主动消息：至少两项
    assert c({"need": True, "options": ["好"]}, "delivery") == []
    assert c({"need": True, "options": ["好"]}) == [{"text": "好"}]


# ---------- 主聊天回复：模型出选项，档位跟着这一轮 ----------
async def test_chat_reply_gets_card_from_the_option_model(app, fake_llm):
    n = only_agent(fake_llm, agent_says(True, "选小米那台", "选红米那台"))
    fake_llm.push("你平时用哪台手机？一台小米，一台红米。")
    res = await turn(app, "帮我看看手机", session_id="main")
    [card] = [p for p in res["presentations"] if p["kind"] == "option"]
    assert texts(card["data"]["options"]) == ["选小米那台", "选红米那台"] and n["agent"] == 1  # 字只来自模型
    assert [p["presentation_id"] for p in app.presentations.for_message(res["message_ids"][-1])] == [card["presentation_id"]]
    call = [c for c in fake_llm.calls if is_agent(c["messages"])][0]
    assert "你平时用哪台手机" in call["messages"][0]["content"] and call["role"] == "subagent"  # 回复原文交给模型
    assert "{{" not in call["messages"][0]["content"]


async def test_option_call_runs_at_the_turn_tier(app, fake_llm):
    """他当面的回复：补选项的那次调用跟这一轮同档（用户档）；不是低优先的后台活。"""
    seen: list = []

    def r(m, role, t):
        if is_agent(m):
            seen.append(model_gate.priority())
            return agent_says(True, "好的，订上")
        return "好的。"

    fake_llm.responder = r
    fake_llm.push("要我把票订上吗？")
    await turn(app, "周五去上海", session_id="main")
    assert seen == [model_gate.USER]


async def test_model_says_no_options_means_no_card(app, fake_llm):
    only_agent(fake_llm, agent_says(False))
    fake_llm.push("你一般几点出门？")  # 开放提问：模型判断不用选项
    res = await turn(app, "嗯", session_id="main")
    assert [p for p in res["presentations"] if p["kind"] == "option"] == []


@pytest.mark.parametrize("failure", ["error", "timeout", "garbage"])
async def test_model_unavailable_means_no_card_and_reply_still_sent(app, fake_llm, monkeypatch, failure):
    def r(m, role, t):
        if not is_agent(m):
            return "好的。"
        if failure == "error":
            raise LLMError("no_source")
        return "不是 JSON，随便写写"

    fake_llm.responder = r
    if failure == "timeout":
        async def slow(messages):
            if is_agent(messages):
                await asyncio.sleep(5)

        fake_llm.hook = slow
        import dataclasses

        real = option_agent.kind_cfg
        monkeypatch.setattr(option_agent, "kind_cfg", lambda a, k: (lambda c: dataclasses.replace(c, params=dataclasses.replace(c.params, timeout_s=0.05)))(real(a, k)))
    fake_llm.push("要我把票订上吗？")
    res = await turn(app, "周五去上海", session_id="main")
    assert [p for p in res["presentations"] if p["kind"] == "option"] == []  # 没有写死的兜底卡
    assert res["text"].startswith("要我把票订上吗")  # 回复照常发出
    assert not app.db.one("SELECT 1 AS x FROM presentations WHERE kind='option'")


async def test_model_made_card_is_not_duplicated_and_agent_not_called(app, fake_llm):
    n = only_agent(fake_llm, agent_says(True, "不该出现"))
    fake_llm.push(tool_call("widget.options", options=["周五下午", "周六上午"]), "你选哪个时间？")
    res = await turn(app, "约个时间", session_id="main")
    cards = [p for p in res["presentations"] if p["kind"] == "option"]
    assert len(cards) == 1 and texts(cards[0]["data"]["options"]) == ["周五下午", "周六上午"]
    assert n["agent"] == 0  # 主模型自己放了，不再问第二个模型


async def test_background_turn_is_not_touched(app, fake_llm):
    n = only_agent(fake_llm, agent_says(True, "好"))
    fake_llm.push("要我继续查吗？")
    res = await turn(app, "每日检查", session_id="main", origin="schedule")
    assert [p for p in res["presentations"] if p["kind"] == "option"] == [] and n["agent"] == 0  # 没人在场的回合不补


async def test_policy_switch_off_stops_the_agent(app, fake_llm, monkeypatch):
    n = only_agent(fake_llm, agent_says(True, "好"))
    monkeypatch.setattr(option_agent, "_pol", lambda k, d: False if k == "agent" else d)
    fake_llm.push("要我继续查吗？")
    res = await turn(app, "嗯", session_id="main")
    assert [p for p in res["presentations"] if p["kind"] == "option"] == [] and n["agent"] == 0


# ---------- 线上那条：抄了旧消息的 token ----------
async def test_stale_token_message_gets_card_from_the_model(app, fake_llm):
    old_mid = app.session_store.post_agent_message("main", "先说一件事。")
    old = app.presentations.create("option", {"prompt": "", "options": [{"text": "好，先只读核对再推上去"}, {"text": "先只核对，不推"}]}, "main")
    app.presentations.attach_ids([old["presentation_id"]], "main", old_mid)
    new_mid = app.session_store.post_agent_message("main", SHOT + "\n\n" + token(old["presentation_id"]))
    app.presentations.bind("main", new_mid, SHOT + token(old["presentation_id"]))  # 模型抄的旧 token：已挂在旧消息上，挂不过来
    assert app.presentations.for_message(new_mid) == []
    only_agent(fake_llm, agent_says(True, "Xiaomi 2312DRA50C", "Redmi K20 Pro", "跳过"))
    got = await option_agent.supply(app, "main", new_mid, SHOT, audience="delivery", tier=model_gate.PROACTIVE)
    [card] = app.presentations.for_message(new_mid)
    assert card["kind"] == "option" and card["presentation_id"] == got[0]["presentation_id"]
    assert texts(card["data"]["options"]) == ["Xiaomi 2312DRA50C", "Redmi K20 Pro", "跳过"] and all("dismiss" not in o for o in card["data"]["options"])
    assert [p["presentation_id"] for p in app.presentations.for_message(old_mid)] == [old["presentation_id"]]  # 旧卡原样
    assert await option_agent.supply(app, "main", new_mid, SHOT, audience="delivery") == []  # 已经有卡不再补


async def test_proactive_tier_cap_is_kept(app, fake_llm):
    """主动消息补选项：档位是投递回合自己的档（最高第 3 档），不会比它高。"""
    seen: list = []

    def r(m, role, t):
        seen.append(model_gate.priority())
        return agent_says(True, "去办", "先不用")

    fake_llm.responder = r
    mid = app.session_store.post_agent_message("main", "要我去办吗？")
    await option_agent.supply(app, "main", mid, "要我去办吗？", audience="delivery", tier=model_gate.PROACTIVE)
    assert seen == [model_gate.PROACTIVE] and seen[0] >= model_gate.SCHEDULED


# ---------- 点选项等于什么（登记表分类） ----------
def test_registry_click_semantics():
    by = {c.kind: c.click for c in cards.REGISTRY}
    assert by["option"] == by["image_picker"] == by["generic_list"] == "say"  # 点了 = 他说了那句话
    assert all(c.click == "act" for c in cards.REGISTRY if c.category == "action") and by["approval"] == by["proactive_card"] == by["idea"] == "act"
    assert by["letter"] == by["file"] == by["navigation"] == "open"
    assert set(by.values()) <= {"say", "act", "open"}


# ---------- 回复先发、选项稍后补（options.md §6.1） ----------
async def test_reply_is_done_before_the_option_model_is_called(app, fake_llm):
    """回复先发：选项模型被调用时，这条回复的 message_done 已经发出（回复不被补选项拖住），卡随后补上并仍在本轮结果里。"""
    from pam.store.events import DELTA_MESSAGE_DONE

    done: list = []
    app.bus.observe(lambda ev: done.append(ev) if ev.get("event") == DELTA_MESSAGE_DONE else None)
    seen: list = []

    def r(m, role, t):
        if is_agent(m):
            seen.append(len(done))
            return agent_says(True, "订上")
        return "好的。"

    fake_llm.responder = r
    fake_llm.push("要我把票订上吗？")
    res = await turn(app, "周五去上海", session_id="main")
    assert seen and seen[0] >= 1, "选项模型被调用时回复还没发完"
    assert [p for p in res["presentations"] if p["kind"] == "option"]


async def test_turn_ends_before_the_option_model_answers(app, fake_llm):
    """回复先发、选项稍后补（§3.4，agent_async）：选项模型还没答，这一轮已经结束、回复已入库；卡晚到后挂在同一条回复上，库里和事件都有。"""
    gate = asyncio.Event()

    async def hold(messages):
        if is_agent(messages):
            await gate.wait()

    fake_llm.hook = hold
    fake_llm.responder = lambda m, role, t: agent_says(True, "订上") if is_agent(m) else "好的。"
    fake_llm.push("要我把票订上吗？")
    got: list = []
    app.bus.observe(lambda ev: got.append(ev["payload"]) if ev.get("event") == "delta.presentation" else None)
    res = await app.agent.run_turn("周五去上海", session_id="main")  # 不等补选项就返回
    assert res["status"] == "done" and res["text"].startswith("要我把票订上吗")
    mid = res["message_ids"][-1]
    assert app.presentations.for_message(mid) == [] and not got  # 卡还没到
    gate.set()
    await app.agent.settle_options()
    [card] = app.presentations.for_message(mid)
    assert card["kind"] == "option" and texts(card["data"]["options"]) == ["订上"]
    assert [e for e in got if e["host_message_id"] == mid and e["kind"] == "option"]  # 端上收到 delta.presentation


async def test_async_off_keeps_the_old_blocking_behaviour(app, fake_llm, monkeypatch):
    from pam.base import design

    monkeypatch.setitem(design.policy("tools").data["options"], "agent_async", False)
    fake_llm.responder = lambda m, role, t: agent_says(True, "订上") if is_agent(m) else "好的。"
    fake_llm.push("要我把票订上吗？")
    res = await app.agent.run_turn("周五去上海", session_id="main")
    assert [p for p in res["presentations"] if p["kind"] == "option"]  # 同一轮的结果里就有卡


@pytest.fixture
def annual_rpc(monkeypatch):
    """只替换本机扫描和外部模型。RPC 负责实际渲染、写文件和创建卡片。"""
    from pam.annual_report import census, rpc
    from pam.base import clock

    fixture = pathlib.Path(__file__).parent / "annual_report/fixtures/census_real_2026.json"
    data = json.loads(fixture.read_text(encoding="utf-8"))
    data.update(year=clock.now_local().year, censused_with=census.CENSUS_VERSION)
    monkeypatch.setattr(census, "scan", lambda *args, **kwargs: data)
    monkeypatch.setattr(rpc, "_caller_for", lambda module, app: None)
    return rpc


def annual_result(app, action):
    row = app.db.one("SELECT content FROM messages WHERE session_id='main' AND role='tool' "
                     "AND name=? ORDER BY rowid DESC LIMIT 1", (f"annual_report.{action}",))
    result = json.loads(row["content"])
    assert result["ok"] and app.artifacts.file_of(result["artifact_id"])[0].stat().st_size > 0
    return result


@pytest.mark.parametrize("agent_async", [True, False])
async def test_annual_report_binds_its_own_cards_and_skips_options(app, fake_llm, monkeypatch, agent_async, annual_rpc):
    """主聊天没有抄卡片 token 时，年报仍交付唯一一张交互式年报卡，只有下一轮才可补选项。"""
    from pam.base import design

    monkeypatch.setitem(design.policy("tools").data["options"], "agent_async", agent_async)
    other = app.presentations.create("file", {"title": "另一份文件"}, None)
    calls = only_agent(fake_llm, agent_says(True, "选周五", "选周六"))
    fake_llm.push(tool_call("annual_report", action="generate"), "做好了。")
    res = await turn(app, "生成今年的年终总结", session_id="main")
    assert res["status"] == "done"
    report = annual_result(app, "generate")
    mid = res["message_ids"][-1]
    preview = report["preview"]
    assert preview["kind"] == "html_widget"
    card_id = preview["presentation_id"]
    [bound] = app.presentations.for_message(mid)
    assert bound["presentation_id"] == card_id and bound["session_id"] == "main"
    assert bound["kind"] == "html_widget" and bound["data"]["annual_report"] is True
    assert bound["data"]["artifact_id"] == report["artifact_id"]
    assert [p["presentation_id"] for p in res["presentations"]] == [card_id]
    assert json.loads(app.db.one("SELECT meta FROM messages WHERE message_id=?", (mid,))["meta"])["card_host"]
    # 单卡交付：工具结果顶层的 presentation_id 就是这张交互年报卡（模型照抄也只会指向同一张）；
    # 别人/旧消息的卡不被认领
    assert report["presentation_id"] == card_id
    assert app.presentations.get(card_id)["message_id"] == mid
    assert app.presentations.get(other["presentation_id"])["message_id"] is None
    assert calls["agent"] == 0
    fake_llm.push("周五还是周六？")
    later = await turn(app, "再约个时间", session_id="main")
    assert [p["kind"] for p in later["presentations"]] == ["option"] and calls["agent"] == 1
    assert card_id not in [p["presentation_id"] for p in later["presentations"]]


async def test_reangle_keeps_previous_file_and_binds_preview_once(app, fake_llm, annual_rpc):
    """重出时旧消息保留原卡，新回复只挂一张新交互年报卡，正文引用的预览只挂一次。"""
    old = app.session_store.post_agent_message("main", "原来的报告")
    original = annual_rpc.generate(app)
    old_ids = [original["presentation_id"], original["preview"]["presentation_id"]]
    app.presentations.attach_ids(old_ids, "main", old)
    calls = only_agent(fake_llm, agent_says(True, "再换一版"))

    def quote_preview(messages, role, tools):
        return "已更新。" + annual_result(app, "reangle")["preview"]["embed_token"]

    fake_llm.push(tool_call("annual_report", action="reangle"), quote_preview)
    res = await turn(app, "换个视角", session_id="main")
    assert res["status"] == "done"
    updated = annual_result(app, "reangle")
    assert updated["artifact_id"] == original["artifact_id"]
    assert [p["presentation_id"] for p in app.presentations.for_message(old)] == old_ids
    preview = updated["preview"]
    assert preview["kind"] == "html_widget" and preview["presentation_id"] not in old_ids
    ids = [preview["presentation_id"]]
    # 工具结果顶层指向这张新的交互年报卡（不再指向文件卡）；旧消息上的两张原卡保持不动
    assert updated["presentation_id"] == preview["presentation_id"]
    assert preview["presentation_id"] not in old_ids
    assert annual_rpc.latest(app)["artifact_id"] == original["artifact_id"]
    mid = res["message_ids"][-1]
    assert sorted(p["presentation_id"] for p in res["presentations"]) == sorted(ids)
    assert sorted(p["presentation_id"] for p in app.presentations.for_message(mid)) == sorted(ids)
    [card] = (app.presentations.get(pid) for pid in ids)
    assert card["kind"] == "html_widget" and card["data"]["annual_report"] is True
    assert card["data"]["artifact_id"] == original["artifact_id"]
    assert (card["session_id"], card["message_id"]) == ("main", mid)
    assert calls["agent"] == 0


# ---------- 同一份形状规则：模型自己放的卡和补全出的卡一致 ----------
def fake_ctx(app, audience):
    from pam.base.tool_api import ToolContext

    return ToolContext(session_id="main", audience=audience, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)


@pytest.mark.parametrize("audience", ["chat", "delivery"])
async def test_tool_and_agent_paths_shape_the_same(app, fake_llm, audience):
    """同一组原始选项，经 widget.options 工具和经补全（clean）出来的卡，文字、顺序必须一样（都不带 dismiss）。"""
    from pam.tools.reply import create_options as _create_options

    raw = ["去办", "先不用", "改天", "跳过", "去办"]  # 重复、带「先不用 / 跳过」：都是普通选项
    r = await _create_options(app, fake_ctx(app, audience), {"options": raw})
    assert "error" not in r
    tool_opts = app.presentations.get(r["presentation_id"])["data"]["options"]
    agent_opts = option_agent.clean(app, {"need": True, "options": raw}, audience)
    assert [o["text"] for o in tool_opts] == [o["text"] for o in agent_opts] == ["去办", "先不用", "改天", "跳过"]
    assert all(set(o) == {"text", "option_id"} for o in tool_opts)  # 卡上只有文字和 id


async def test_tool_accepts_what_used_to_be_declined(app, fake_llm):
    """聊天里模型写「先不用 / 算了 / skip」不再被工具拒绝，也没有任何标记：点了就是他说了这句。"""
    from pam.tools.reply import create_options as _create_options

    r = await _create_options(app, fake_ctx(app, "chat"), {"options": ["选小米那台", "算了", "skip"]})
    assert [(o["text"], "dismiss" in o) for o in app.presentations.get(r["presentation_id"])["data"]["options"]] == [("选小米那台", False), ("算了", False), ("skip", False)]
    r = await _create_options(app, fake_ctx(app, "chat"), {"options": [{"text": "好", "dismiss": True}]})  # 老调用方带 dismiss：丢掉
    assert app.presentations.get(r["presentation_id"])["data"]["options"][0].keys() == {"text", "option_id"}


async def test_tool_rejects_what_it_should_and_says_why(app, fake_llm):
    from pam.tools.reply import create_options as _create_options

    assert "选项太长" in (await _create_options(app, fake_ctx(app, "chat"), {"options": ["字" * 21]}))["error"]
    assert "需要" in (await _create_options(app, fake_ctx(app, "chat"), {"options": []}))["error"]
    assert "需要" in (await _create_options(app, fake_ctx(app, "chat"), {"options": ["a", "b", "c", "d", "e"]}))["error"]  # 最多 4 个
    assert "需要" in (await _create_options(app, fake_ctx(app, "delivery"), {"options": ["好"]}))["error"]  # 主动消息至少两项
    ctx = fake_ctx(app, "chat")
    await _create_options(app, ctx, {"options": ["甲"]})
    assert "只放一组" in (await _create_options(app, ctx, {"options": ["乙"]}))["error"]  # 同一轮第二组仍只报错


async def test_card_data_never_carries_dismiss(app):
    """presentations.create 是所有选项卡的出口（工具、补全、重启说明、手机任务）：任何调用方带 dismiss 都不进卡。"""
    p = app.presentations.create("option", {"prompt": "", "options": [{"text": "接着做"}, {"text": "不用了", "dismiss": True}]}, "main")
    assert [set(o) for o in app.presentations.get(p["presentation_id"])["data"]["options"]] == [{"text", "option_id"}] * 2


# ---------- 「是不是在问」不再看问号：模型自己表态 ----------
async def test_todo_continue_no_longer_looks_at_question_marks(app, monkeypatch):
    """回合结束清单里还有未完成项：以前回复以问号结尾就不续跑（agent._asks_user）。现在不看标点——这一轮放了选项卡（模型明说在等他选）才不续跑；
    没放卡的开放提问，由模型把等他答复的项标 blocked（提示词写在 shared/presentations.md），续跑那一轮读到就静默收口。"""
    from pam.turn import agent as agent_mod

    assert not hasattr(agent_mod, "_asks_user")
    with app.db.write() as c:
        c.execute("INSERT INTO todos(session_id,items,updated_at) VALUES('main',?,0)", (json.dumps([{"text": "整理报销", "status": "in_progress"}], ensure_ascii=False),))
    calls: list = []

    async def fake_continue(sid):
        calls.append(sid)

    monkeypatch.setattr(app.agent.recovery, "run_todo_continue", fake_continue)
    app.agent.recovery.maybe_continue_todo("main", asked=True)  # 放了选项卡：在等他
    await asyncio.sleep(0)
    assert calls == []
    app.agent.recovery.maybe_continue_todo("main")  # 没放卡（回复就算以问号结尾也一样）：续跑，由模型决定标 blocked 还是接着做
    await asyncio.sleep(0)
    assert calls == ["main"]
    assert "blocked" in option_agent.prompts.load("blocks/shared/presentations")


# ---------- 抄旧 token：库里正文不再留着挂不上的 token ----------
async def test_copied_old_token_is_removed_from_the_stored_text(app):
    old_mid = app.session_store.post_agent_message("main", "先说一件事。")
    old = app.presentations.create("option", {"prompt": "", "options": [{"text": "甲"}, {"text": "乙"}]}, "main")
    app.presentations.attach_ids([old["presentation_id"]], "main", old_mid)
    body = "你用哪台？" + token(old["presentation_id"]) + " 还有这个 [[widget:wgt_0123456789ab]]"  # 一个是别的消息的卡，一个根本不存在
    new_mid = app.session_store.post_agent_message("main", body)
    app.presentations.bind("main", new_mid, body)
    stored = app.db.one("SELECT content FROM messages WHERE message_id=?", (new_mid,))["content"]
    assert "[[widget:" not in stored and stored.startswith("你用哪台？")
    assert [p["presentation_id"] for p in app.presentations.for_message(old_mid)] == [old["presentation_id"]]  # 旧卡原样、仍在旧消息上
    assert app.presentations.for_message(new_mid) == []


async def test_own_and_unattached_tokens_stay_in_the_stored_text(app):
    mid = app.session_store.post_agent_message("main", "x")
    mine = app.presentations.create("option", {"prompt": "", "options": [{"text": "甲"}]}, "main")
    app.presentations.attach_ids([mine["presentation_id"]], "main", mid)
    fresh = app.presentations.create("option", {"prompt": "", "options": [{"text": "乙"}]}, "main")
    body = "正文 " + token(mine["presentation_id"]) + token(fresh["presentation_id"])
    with app.db.write() as c:
        c.execute("UPDATE messages SET content=? WHERE message_id=?", (body, mid))
    app.presentations.bind("main", mid, body)
    assert app.db.one("SELECT content FROM messages WHERE message_id=?", (mid,))["content"] == body  # 自己的、还没挂的都不动
