# 主动消息怎么说（docs/design/proactive.md「怎么说」）：写消息的每一步手里都有来路（哪项功能看到的、在哪、什么时候），卡上「来自」一行由代码按它拼；
# 给他看的一句（say）和给后台的任务（plan）分开，任务不上卡；给他看的话超了上限在句子边界上收短；别人刚发来、他还没回的事按有时效的出；两条之间没有最小间隔，普通的也不存着。
# 假模型，不连真服务；时间只用触发记录里的时间，不看钟点。
from __future__ import annotations

import json
import os
import time
from datetime import datetime

from conftest import prompt_of, step_of
from test_proactive_dedup import ASK, BASE, WHO, cards, model, run, say, set_policy, water
from test_proactive_dedup import _phone, phone  # noqa: F401
from test_proactive_event_chain import notif

from pam.mem import last_step
from pam import prompts
from pam.chat import user_text
from pam.initiative import proactive_settings as ps
from pam.initiative.proactive_exits import card_limit, fit_say, from_line, from_text
from pam.initiative import proactive_ledger as ledger

SAY = "家里的水快喝完了，我可以按上次那家再订一桶，要我下单吗？"
TASK = "找上次那家店的同一款下单，到付款那一下出卡给他确认"


def when(app, at: float) -> str:
    return datetime.fromtimestamp(at, ps.tz(app)).strftime("%m-%d %H:%M")


# ---------- 来路：每一类触发都说得出哪项功能、在哪、什么时候 ----------
def test_provenance_by_trigger_kind(phone):
    tr, at = phone.proactive, time.time() - 600
    msg = tr.provenance({"kind": "event", "origin": f"event:com.tencent.mm:{WHO}", "created_at": at + 60,
                         "payload": json.dumps({"cls": "message", "app": "微信", "conversation": WHO, "at": at})})
    assert msg == {"feature": "别人发来的消息", "where": f"微信 · {WHO}", "place": "微信", "when": when(phone, at)}  # 时间用消息自己的，不是判断的时间
    order = tr.provenance({"kind": "event", "origin": "event:shop:order", "created_at": at, "payload": json.dumps({"cls": "order", "app": "购物 App"})})
    assert order["feature"] == "订单" and order["place"] == "购物 App" and order["when"] == when(phone, at)
    tool = tr.provenance({"kind": "material", "origin": "ingest:agent.codex", "created_at": at, "payload": json.dumps({"count": 1, "sources": ["agent.codex"]})})
    assert tool == {"feature": "读取其他 AI 助手的会话", "where": "Codex", "place": "Codex", "when": when(phone, at)}  # 功能名用模块页上那一项
    files = tr.provenance({"kind": "material", "origin": "ingest:macos.documents", "created_at": at, "payload": json.dumps({"count": 3, "sources": ["macos.documents"]})})
    assert files["feature"] == "新文件" and files["where"].startswith("Mac")
    assert tr.provenance({"kind": "background", "origin": "claims", "created_at": at, "payload": "{}"}) == {"feature": "新了解到的你", "when": when(phone, at)}
    assert tr.provenance({"kind": "reaction", "origin": "reaction:x", "payload": "{}"}) == {"feature": "你的反应"}  # 查不到的那一项留空，不补


def test_from_text_and_line_skip_what_is_missing():
    full = {"feature": "别人发来的消息", "where": f"微信 · {WHO}", "place": "微信", "when": "11-12 09:30"}
    assert from_text(full) == f"- 哪项功能看到的：别人发来的消息\n- 在哪看到的：微信 · {WHO}\n- 什么时候：11-12 09:30"
    assert from_line(full) == "来自：别人发来的消息 · 微信 · 11-12 09:30"  # 卡上只到 App，不带会话名
    assert from_text({"feature": "你的反应"}) == "- 哪项功能看到的：你的反应" and from_line({"feature": "你的反应"}) == "来自：你的反应"
    assert from_text({}) == "（没有记录）" and from_text(None, en=True) == "(none recorded)" and from_line({}) == ""
    assert from_line({"feature": "Orders", "when": "11-12 09:30"}, en=True) == "From: Orders · 11-12 09:30"


# ---------- 判断、提议两步都拿到来路；卡上是对他说的那一句，任务不上卡 ----------
async def test_card_shows_source_line_and_what_was_said_not_the_task(phone, fake_llm):
    seen = {}
    base = model(fake_llm, lambda sig, p: water(say=SAY, plan=TASK, research="上次订的那家今天还送不送"), seen)
    inner = fake_llm.responder

    def r(m, role, tools):
        if step_of(m) == "proactive_work/offer":
            seen["offer"] = prompt_of(m)
        return inner(m, role, tools)

    fake_llm.responder = r
    [res] = await run(phone, say(ASK))
    assert res["outcome"] == "enqueued" and base is seen
    judge = seen["judge"][0]
    src = judge.split("来路（")[1].split("他的背景")[0]
    assert "- 哪项功能看到的：别人发来的消息" in src and f"- 在哪看到的：微信 · {WHO}" in src and "- 什么时候：" in src
    assert f"不超过 {card_limit('seen_max_chars')} 字" in judge and f"不超过 {card_limit('say_max_chars')} 字" in judge and "{{" not in judge
    assert "- 哪项功能看到的：别人发来的消息" in seen["offer"] and f"起草的提议：{SAY}" in seen["offer"]  # 起草的是给他看的那句，不是任务
    [c] = cards(phone)
    assert c["why"].startswith("来自：别人发来的消息 · 微信 · ") and WHO not in c["why"]
    assert TASK not in c["did"] and TASK not in (c["seen"] or "") and "他" not in c["did"]
    w = json.loads(phone.db.one("SELECT brief FROM proactive_work")["brief"])
    assert w["from"]["feature"] == "别人发来的消息" and w["value_now"] == TASK  # 任务照旧交给后台


async def test_suggest_card_says_the_sentence_and_why_is_the_source_not_the_reason(phone, fake_llm):
    model(fake_llm, lambda sig, p: water(exit="suggest", say=SAY, plan="", button="好", do="", reason="内部理由：对方在问"))
    await run(phone, say(ASK))
    [c] = cards(phone)
    assert c["exit"] == "suggest" and c["did"] == SAY and c["do"] == SAY
    assert c["why"].startswith("来自：别人发来的消息 · 微信 · ") and "内部理由" not in c["why"]


async def test_only_plan_given_still_works(phone, fake_llm):
    # 旧的提示词覆盖只交 plan：给他看的那一句退回用它，不出空卡
    model(fake_llm, lambda sig, p: water(exit="suggest", plan=SAY, button="好", do=""))
    await run(phone, say(ASK))
    [c] = cards(phone)
    assert c["did"] == SAY


async def test_long_text_is_cut_at_a_sentence_boundary(phone, fake_llm):
    long_say = SAY + "上次是在同一家店订的同一款。" * 6 + "我还顺便看了另外几家的价钱和送达时间。"
    long_seen = f"我在微信看到{WHO}问：{ASK}，" + "后面还跟了很长的一段说明" * 8
    model(fake_llm, lambda sig, p: water(exit="suggest", say=long_say, seen=long_seen, plan="", button="好", do=""))
    await run(phone, say(ASK))
    [c] = cards(phone)
    assert user_text.measure(c["did"]) <= card_limit("say_max_chars") and c["did"].startswith(SAY) and c["did"].endswith("。")
    assert user_text.measure(c["seen"]) <= card_limit("seen_max_chars") and c["seen"].startswith("我在微信看到")
    set_policy(phone, "[card]\nsay_max_chars = 30\n")  # 上限在 policy，热改
    assert card_limit("say_max_chars") == 30 and user_text.measure(fit_say(long_say)) <= 30
    assert card_limit("say_max_chars", en=True) == 220


# ---------- 对方在等回的事按有时效的出；普通的也不被「刚发过一条」压着 ----------
async def test_message_waiting_for_reply_is_timely_and_ordinary_one_goes_out_too(phone, fake_llm):
    f = phone.cfg.data_dir / "design" / "policies" / "proactive.toml"
    f.write_text("min_interval_minutes = 120\n" + BASE)  # 旧覆盖文件里留着的间隔：不再读，不报错
    st = f.stat()
    os.utime(f, (st.st_atime, st.st_mtime + 20))
    ledger.log_outcome(phone, None, {"key": "msg:other:1", "category": "W", "fp_text": "别的主动消息"}, "delivered", "别的主动消息", priority="regular")
    assert not phone.proactive_exits._gate(False) and not phone.proactive_exits._gate(True)  # 刚发过一条：都不挡
    def answer(sig, p):
        if "同事" in sig.split("来路（")[0]:  # 只看这条信号自己的正文（后面还列着之前的卡）
            return water(topic="周末聚餐", standing="agreed", seen="同事约你周末吃饭，你回了好")
        return water()

    model(fake_llm, answer)
    await run(phone, say(ASK))  # 对方在问、他还没回
    [r2] = await run(phone, notif("好", "同事", messages=[{"sender": "同事", "text": "周末一起吃饭吗"}, {"sender": "我", "text": "好"}]))  # 他已经回了、没有日期
    assert r2["outcome"] == "enqueued", r2
    by = {c["topic"]: c for c in cards(phone)}
    assert by["订桶装水"]["timely"] and by["订桶装水"]["message_id"] and not by["订桶装水"]["held_reason"]
    assert not by["周末聚餐"]["timely"] and not by["周末聚餐"]["held_reason"] and by["周末聚餐"]["message_id"]  # 没有时效的也照发，不因为刚发过一条存着


# ---------- 接过来的目标：卡上是对他说的话，四样留在目标页 ----------
def test_handoff_result_becomes_what_the_card_says():
    four = {"did": "补了导出", "where": "exports/", "step": "发消息给同事", "effect": "对方收到"}
    told = "这是我从 Codex 接过来的事，导出已经补好，只差把结果发给同事，要我发吗？"
    assert last_step.fields(told, four) == {**four, "say": told}
    labelled = "做了什么：补了导出\n产物在哪：exports/\n最后一步是什么：发消息给同事\n点了会发生什么：对方收到"
    assert "say" not in last_step.fields(labelled) and "say" not in last_step.fields(labelled, four)  # 旧的四行报告体照旧
    assert "say" not in last_step.fields("确定做不成：原项目删了")  # 没有最后一步的不是交付的话


def test_handoff_round_prompt_gets_source(phone):
    from test_last_step import handoff_goal

    gid = handoff_goal(phone)
    g = phone.goals._row(gid)
    frm = last_step.provenance(phone, g)
    assert frm["feature"] == "跟上你在做的事" and frm["where"] == "Claude Code · bookkeeping" and frm["place"] == "Claude Code" and frm["when"]
    text = prompts.render("loop_round_handoff", source=from_text(frm))
    assert "- 哪项功能看到的：跟上你在做的事" in text and "- 在哪看到的：Claude Code · bookkeeping" in text and "{{" not in text


# ---------- 提示词：变量都填得上，不放编出来的例句 ----------
def test_prompts_have_no_made_up_examples_and_no_unfilled_vars():
    judge = prompts.load("steps/proactive_judge")
    for gone in ("拼多多", "猫抓板", "美团", "杭州之行", "桶装水", "帮我订票", "（如「"):
        assert gone not in judge, gone
    assert "seen / did" not in judge and "- say：" in judge and "{{source}}" in judge  # 字段名和 schema 对得上
    from pam.initiative.proactive_triggers import JUDGE
    assert {"seen", "say", "plan", "do", "research", "button", "no"} <= set(JUDGE["properties"])
    offer = prompts.load("steps/proactive_offer")
    assert "查不到就不写" not in offer and "已经告诉过你" in offer and "{{source}}" in offer
    make = prompts.load("steps/proactive_work_make")
    assert "两三句" not in make and "必须产出文件内容" not in make and "{{say_max}}" in make
    for name in ("steps/proactive_work_act", "loop_round_handoff"):
        assert "{{source}}" in prompts.load(name), name
    assert "{{max_sentences}}" in prompts.load("blocks/proactive_delivery/present")


async def test_event_judge_full_system_keeps_hourly_rules_out_of_event_cards(phone, fake_llm):
    """走真实 judge 拼装路径：不能只查步骤模板而漏掉共用管线说明。"""
    seen = model(fake_llm, lambda sig, p: water())
    [result] = await run(phone, say(ASK))
    assert result["outcome"] == "enqueued"
    system = seen["judge"][0]
    assert "## 每小时候选推送" not in system  # 已下线的小时候选链不拼入事件卡
    assert "{{" not in system


async def test_delivery_full_system_does_not_restore_old_repeat_and_batch_rules(phone, fake_llm):
    """真实投递 layout 也拼共同块，不能让后一道把新规则覆盖掉。"""
    fake_llm.push("我看到一件需要你留意的事。")
    await phone.agent.run_turn("[后台更新] 一条编的、已核实的材料。", origin="proactive", layout="proactive_delivery")
    system = prompt_of(fake_llm.calls[-1]["messages"])
    assert "# 要不要发" in system and "# 怎么说" in system
    assert "先不用不等于永久屏蔽" in system and "不同事情各发各的" in system
    assert "明确说过以后不用管的仍尊重" in system and "不执行任何对外动作" in system
    for stale in ("接受或拒绝过的，不发", "又没有新东西，不发", "一个提议只问一次", "材料明确要把几件事合成一条时"):
        assert stale not in system


# ---------- 11-15 sunny 第二轮：卡上不露包名 ----------
def test_provenance_never_shows_a_package_name(phone):
    from pam.ingest.inbox import app_label

    tr, at = phone.proactive, time.time() - 600
    mm = tr.provenance({"kind": "event", "origin": f"event:com.tencent.mm:{WHO}", "created_at": at,
                        "payload": json.dumps({"cls": "message", "app": "com.tencent.mm", "package": "com.tencent.mm", "conversation": WHO, "at": at})})
    assert mm["place"] == "微信" and mm["where"] == f"微信 · {WHO}" and "com." not in from_line(mm)
    unknown = tr.provenance({"kind": "event", "origin": "event:x:y", "created_at": at,
                             "payload": json.dumps({"cls": "message", "app": "com.example.secretchat", "package": "com.example.secretchat", "conversation": WHO, "at": at})})
    assert unknown["place"] == "某个应用" and "com." not in from_line(unknown)
    # 手机给了应用名就照它；带点的正常名字不被当成包名
    assert app_label("微信", "com.tencent.mm") == "微信" and app_label("Node.js", "") == "Node.js"
    assert app_label("com.tencent.mm", "", en=True) == "WeChat" and app_label("com.nobody.app", "", en=True) == "an app"
    assert app_label("", "com.tencent.mm") == "微信" and app_label("", "") == ""


def test_present_block_pins_interface_wording_without_getting_longer():
    """手机冒烟第 2 轮 N-3：主动消息正文里出现「本机核」「Core」（材料来自开发对话提取的记忆）。投递提示词里加一句「用词照界面叫法」，
    同时删了等长的旧句：整块不比修之前（923 字）长；改名后品牌名由 4 字变 8 字，上限按 927 钉住。"""
    text = prompts.load("blocks/proactive_delivery/present")
    assert "用词照界面里的叫法" in text and "内部名词不照搬" in text
    assert len(text) <= 927
