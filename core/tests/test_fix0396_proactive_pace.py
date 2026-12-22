# 0.3.9.6 T3 出行的三个工具类卡点（mvp-scenarios-0.3.9.5.md「T3」）：
# 4. 主动消息间隔不分轻重：先发的闲聊类提议把「已约定且有日期」的提议挡了 120 分钟；他只回「看情况」的事也发了提议。
#    0.3.9.8 起：judge 交 standing=agreed + when → 有时效（timely），出口卡另起一张、不看两条间隔；普通的照旧受间隔挡；差一步的在等他回话，不并进当天那张卡。
#    0.3.9.3 起（用户 11-12）：别人刚发来、他还没回的（standing=open）引出的卡也按有时效的出——对方在等回，不该被间隔压两小时。
#    同日再改（用户 11-12「至少间隔两小时是什么设计，删掉」）：两条之间的最小间隔整条删了，普通的也不再因为刚发过一条而存着；有时效只决定要不要另起一张、通知响不响。
# 5. 差一步之前的只读核实没有步数 / 时间上限（实测 9 分钟）。
# 6. 交回回合里同一会话还有任务在途，主 agent 先说「都没查到」。
# 假模型；通知走真上报路径（同 test_proactive_event_chain）。
from __future__ import annotations

import asyncio
import json

from conftest import agent_tasks, chat_rows, finish, prompt_of, step_of, tool_call
from test_proactive_event_chain import cards, notif, phone, publish, signal_of  # noqa: F401
from test_proactive_pipeline import _companion_defaults, _restore_design_state, policy  # noqa: F401
from pam.initiative import proactive_ledger as ledger

HZ = "11月21号周五下午来杭州吧，22号中午一起吃饭，晚上回"
SZ = "下周三去苏州客户那边开会，一起吗"


def judge(seen: dict, research: str = ""):
    """judge 按发言人分三种：LL / 老张 = 对方在问（open）；小林 = 他回了「行」、有日期（agreed + when）；
    王工 = 他回「看情况」，模型照提示词交 quiet、standing 交 undecided。"""
    def r(m, role, tools):
        st = step_of(m)
        if st == "proactive/judge":
            body = signal_of(m)
            seen.setdefault("event", []).append(body)
            if not body.startswith("新消息 / 新事件）"):
                return finish(exit="quiet", reason="不是事件", topic="其他")
            if "王工" in body:
                return finish(exit="quiet", reason="他回「看情况」，还没定，定了再接", topic="苏州会议", standing="undecided", when="下周三")
            if "小林" in body:
                return finish(exit="one_step", reason="他回了「行」，约好 21 号去杭州", topic="杭州行程", standing="agreed", when="11 月 21 日",
                              seen=f"小林：{HZ}", plan="小林约你 21 号去杭州，你回了「行」。要我查票吗？", button="帮我查票", no="先不用",
                              do="查 21 号去杭州的票，到支付前停下", research=research)
            who = "老张" if "老张" in body else "LL"
            return finish(exit="one_step", reason=f"{who} 在问", topic="周六看电影" if who == "老张" else "买桶装水", standing="open", when="",
                          seen=f"{who} 在问你", plan=f"{who} 在问你，要我帮忙吗？", button="好，帮我办", no="不用了", do="办到支付前停下")
        if st == "proactive_work/offer":
            seen["offer"] = prompt_of(m)
            return finish(text="小林约你 21 号去杭州。去程票已在售；住宿还没来得及查。要我接着查票和住宿吗？", yes="帮我查票", no="先不用", do="查票，到支付前停下")
        if st:
            return finish(outcome="no_change", reason="不是这条用例的步骤")
        if "开口问他之前的只读核实" in json.dumps(m, ensure_ascii=False):
            return seen["research"](m, tools)
        return "好的。"
    return r


def work_policy(app, body: str) -> None:
    f = app.cfg.data_dir / "design" / "policies" / "proactive_work.toml"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(body)


def hangzhou():
    return notif(text="行", who="小林", messages=[{"sender": "小林", "text": HZ}, {"sender": "我", "text": "行"}])


def just_sent_other(app) -> None:
    """刚发过一条别的主动消息（不是出口卡，今天也还没有出口卡）：两条间隔从它算起。"""
    ledger.log_outcome(app, None, {"key": "msg:other:1", "category": "W", "fp_text": "别的主动消息"}, "delivered", "别的主动消息", priority="regular")


def answered(base, who: str):
    """who 发来的那件事他已经回过了（standing=agreed、没有日期）：对方不在等回，普通一档。"""
    def r(m, role, tools):
        out = base(m, role, tools)
        if step_of(m) == "proactive/judge" and who in signal_of(m):
            out["tool_calls"][0][1]["standing"] = "agreed"
        return out
    return r


def by_topic(app) -> dict:
    return {c["topic"]: c for c in cards(app)}


# ---------- 4a：间隔按有没有约定和日期分两档 ----------
async def test_agreed_dated_card_is_timely_and_nothing_is_held_by_interval(phone, fake_llm):
    app, seen = phone, {}
    fake_llm.responder = answered(judge(seen), "LL")
    just_sent_other(app)
    await publish(app, notif())  # LL 那件事他已经回过、没有日期：普通一档；刚发过别的一条也照发（没有两条之间的间隔）
    await app.proactive.run_now(wait=20)
    ll = by_topic(app)["买桶装水"]
    assert not ll["held_reason"] and ll["message_id"] and not ll["timely"]
    await publish(app, hangzhou())  # 已约定且有日期：有时效，出口卡另起一张
    r = await app.proactive.run_now(wait=20)
    assert [x["priority"] for x in r["results"] if x.get("outcome") == "enqueued"] == ["high"]
    by = by_topic(app)
    hz, ll = by["杭州行程"], by["买桶装水"]
    assert hz["timely"] and hz["exit"] == "one_step" and hz["message_id"] and not hz["held_reason"]
    assert not ll["held_reason"] and ll["message_id"] != hz["message_id"]  # 两张各出各的
    assert json.loads(app.db.one("SELECT meta FROM messages WHERE message_id=?", (hz["message_id"],))["meta"])["item_ids"] == [hz["item_id"]]
    w = app.db.one("SELECT work_id, brief FROM proactive_work WHERE topic='杭州行程'")
    assert json.loads(w["brief"])["priority"] == "high" and json.loads(w["brief"])["timely"] is True
    assert app.db.one("SELECT priority FROM proactive_log WHERE item_key=?", (f"msg:card:{hz['item_id']}",))["priority"] == "high"
    # 不按条数（用户 11-11）：今天已经发过两条、旧的 daily_cap 键写成 2，有时效的照发
    policy(app, "daily_cap = 2\n[quiet_hours]\nlearn = false\n")
    assert ledger.delivered_today(app) >= 1
    assert app.proactive.notify_gate(w["work_id"]) is None and app.proactive_exits._gate(True) is None


async def test_agreed_without_date_stays_in_the_ordinary_tier(phone, fake_llm):
    app, seen = phone, {}
    base = judge(seen)

    def r(m, role, tools):
        out = base(m, role, tools)
        if step_of(m) == "proactive/judge" and "小林" in signal_of(m):
            out["tool_calls"][0][1]["when"] = ""  # 答应了但没有日期：没有时效，不插队
        return out

    fake_llm.responder = r
    just_sent_other(app)
    await publish(app, notif())
    await app.proactive.run_now(wait=20)
    await publish(app, hangzhou())
    await app.proactive.run_now(wait=20)
    c = by_topic(app)["杭州行程"]
    assert not c["timely"] and not c["held_reason"] and c["message_id"]  # 没有时效，但也不因为刚发过一条而存着


async def test_same_day_one_step_waits_its_turn_timely_gets_its_own(phone, fake_llm):
    # 差一步的不并进今天那张卡；别人刚发来、他还没回的（对方在等回）各出各的；他答应了但没日期的也照发（没有两条之间的间隔），同样自己一张
    app, seen = phone, {}
    fake_llm.responder = answered(judge(seen), "老张")
    await publish(app, notif())
    await app.proactive.run_now(wait=20)
    first = by_topic(app)["买桶装水"]
    assert first["message_id"] and not first["held_reason"] and first["timely"]
    await publish(app, notif(text="好", who="老张", messages=[{"sender": "老张", "text": "周六一起去看电影吗"}, {"sender": "我", "text": "好"}]))
    await app.proactive.run_now(wait=20)
    movie = by_topic(app)["周六看电影"]
    assert movie["message_id"] and movie["message_id"] != first["message_id"] and not movie["held_reason"] and not movie["timely"]
    pres = app.presentations.get(first["presentation_id"])
    assert [x["item_id"] for x in pres["data"]["items"]] == [first["item_id"]]
    await publish(app, hangzhou())
    await app.proactive.run_now(wait=20)
    hz = by_topic(app)["杭州行程"]
    assert hz["timely"] and hz["message_id"] and hz["message_id"] != first["message_id"] and hz["presentation_id"] != first["presentation_id"]
    n = app.db.one("SELECT COUNT(*) AS n FROM messages WHERE meta LIKE '%\"category\": \"proactive_card\"%'")["n"]
    assert n == 3


# ---------- 4b：「看情况」不出卡——规矩在提示词里，模型交 quiet；代码不再按 standing 硬改（补-2） ----------
async def test_undecided_reply_is_not_offered(phone, fake_llm):
    app, seen = phone, {}
    fake_llm.responder = judge(seen)
    await publish(app, notif(text="看情况", who="王工", package="com.ss.android.lark", app_name="飞书",
                             messages=[{"sender": "王工", "text": SZ}, {"sender": "我", "text": "看情况"}]))
    r = await app.proactive.run_now(wait=5)
    [ev] = [x for x in r["results"] if x["kind"] == "event"]
    assert f"王工：{SZ}" in seen["event"][0] and "我：看情况" in seen["event"][0]  # 判断看到的就是 T3 那两句
    assert ev["outcome"] == "quiet" and "还没定" in ev["reason"]
    assert not cards(app) and not app.db.one("SELECT 1 AS x FROM proactive_work")
    log = app.db.one("SELECT outcome, reason FROM proactive_log WHERE item_key LIKE 'trg:%' ORDER BY created_at DESC")
    assert log["outcome"] == "quiet" and "还没定" in log["reason"]


def test_judge_schema_has_standing_and_when():
    from pam.initiative.proactive_triggers import JUDGE

    p = JUDGE["properties"]
    assert p["standing"]["enum"] == ["agreed", "undecided", "open"] and "when" in p and "timely" in p


# ---------- 5：差一步之前的核实有步数 / 时间上限，到了带着已有的先出卡 ----------
async def test_offer_research_stops_at_step_cap_and_card_still_goes_out(phone, fake_llm):
    app, seen = phone, {"calls": []}
    work_policy(app, "offer_research_max_steps = 3\n")

    def research(m, tools):
        seen["calls"].append(bool(tools))
        if tools:  # 还有工具就一直查下去（T3：米其林、天气……）
            return tool_call("memory.search", queries=[f"杭州 第{len(seen['calls'])}次"])
        seen["last_note"] = json.dumps(m, ensure_ascii=False)
        return "去程票 11/7 起售，今天已在售（来源：12306 公告）。\n没查到：住宿、吃饭地点（步数用完）。"

    seen["research"] = research
    fake_llm.responder = judge(seen, research="去程票开售没有、住宿、吃饭地点")
    await publish(app, hangzhou())
    await app.proactive.run_now(wait=20)
    assert seen["calls"] == [True, True, False]  # 第 3 步收走工具，只能写结论
    assert "这是最后一步" in seen["last_note"]
    assert "去程票 11/7 起售" in seen["offer"] and "没查到：住宿" in seen["offer"]
    [c] = cards(app)
    assert c["exit"] == "one_step" and c["message_id"] and "住宿还没来得及查" in c["did"]


async def test_offer_research_timeout_carries_partial_findings(phone, fake_llm):
    app, seen = phone, {"n": 0}
    work_policy(app, "offer_research_timeout_s = 1\n")

    def research(m, tools):
        return tool_call("memory.search", queries=["杭州 去程票"])

    async def hook(msgs):
        if "开口问他之前的只读核实" in json.dumps(msgs, ensure_ascii=False):
            seen["n"] += 1
            if seen["n"] > 1:  # 第一步的工具结果已经落库，第二步卡住直到超时
                await asyncio.sleep(30)

    seen["research"] = research
    fake_llm.hook = hook
    fake_llm.responder = judge(seen, research="去程票开售没有、住宿")
    await publish(app, hangzhou())
    await app.proactive.run_now(wait=20)
    assert "核实没做完：到了时间上限" in seen["offer"] and "没出现在这里的都算没核实到" in seen["offer"]
    assert "\n- [" in seen["offer"]  # 已拿到的工具结果带进了写提议这一步
    [c] = cards(app)
    assert c["exit"] == "one_step" and c["message_id"]  # 没丢：照样出卡，并说了哪项没核实到
    step = app.db.one("SELECT output FROM workflow_steps WHERE step='research' ORDER BY id DESC")
    assert json.loads(step["output"])["status"] == "timeout"


async def test_offer_research_session_carries_phone_budget(phone, fake_llm):
    """核实会话带手机预算（context.phone_budget，来自 policy offer_research_phone_*）：phone.use 在它里面一次最多几步、只看一次（11-16 买水彩排核实 153 秒）。"""
    app, seen = phone, {}
    work_policy(app, "offer_research_phone_steps = 5\noffer_research_phone_runs = 2\n")
    seen["research"] = lambda m, tools: "上次 11 月 1 日在美团买的桶装水。"
    fake_llm.responder = judge(seen, research="上次买水的店、规格")
    await publish(app, hangzhou())
    await app.proactive.run_now(wait=20)
    sess = json.loads(app.db.one("SELECT context FROM sessions WHERE kind='task' AND title LIKE '主动核实：%'")["context"])
    assert sess["phone_budget"] == {"steps": 5, "runs": 2}


def test_offer_research_phone_budget_defaults_and_prompt_prefers_memory():
    from pam.base import design
    from pam import prompts

    pol = design.policy("proactive_work")
    assert int(pol.get("offer_research_phone_steps")) == 8 and int(pol.get("offer_research_phone_runs")) == 1
    text = prompts.load("steps/proactive_offer_research")
    assert text.index("memory.search") < text.index("phone.use") and "不要再去手机上重看" in text and "只看这一次" in text


def test_offer_research_caps_live_in_policy_and_prompt_says_so():
    from pam.base import design
    from pam import prompts

    pol = design.policy("proactive_work")
    assert int(pol.get("offer_research_max_steps")) == 8 and float(pol.get("offer_research_timeout_s")) == 300
    assert "核实没做完" in prompts.load("steps/proactive_offer") and "没核实到" in prompts.load("steps/proactive_offer")


# ---------- 6：交回回合里把同会话还在途的任务如实给到模型 ----------
async def test_handoff_turn_lists_tasks_still_in_flight(app, fake_llm):
    gates = {"查车票": asyncio.Event(), "查住宿": asyncio.Event()}
    handoffs, n = [], {"parent": 0}

    def sub_task(msgs) -> str:
        """子 agent 的输入里「[子任务]」后面那一行（它自己的任务）；不是子 agent 的调用返回空。"""
        for x in chat_rows(msgs):
            c = x["content"] if isinstance(x.get("content"), str) else ""
            if x["role"] == "user" and "[子任务]" in c:
                return c.split("[子任务]")[1].strip().splitlines()[0]
        return ""

    async def hook(msgs):
        t = sub_task(msgs)
        if t:
            await gates[t[:3]].wait()

    def responder(m, role, tools):
        if role == "subagent":
            return "G7591 14:05 发车，二等座有票" if sub_task(m).startswith("查车票") else "西湖边两家有房，480 元起"
        last = [x["content"] for x in m if x["role"] == "user" and isinstance(x["content"], str)][-1]
        if "[后台更新]" in last and "没有发话" in last:
            if last not in handoffs:
                handoffs.append(last)
            return "车票查到了：G7591 14:05。住宿还在查，回来告诉你。" if len(handoffs) == 1 else "住宿也查到了：西湖边 480 元起。"
        n["parent"] += 1
        if n["parent"] == 1:
            return {"text": "", "tool_calls": [("subagent.spawn", {"task": "查车票：21 号去杭州"}), ("subagent.spawn", {"task": "查住宿：杭州一晚"})]}
        return "我派了两趟去查"

    fake_llm.hook, fake_llm.responder = hook, responder
    turn = await asyncio.wait_for(app.agent.run_turn("帮我查票和住宿", session_id="main"), 5)
    assert turn["status"] == "done"
    rows = {("查车票" if "查车票" in r["task"] else "查住宿"): r for r in app.db.all("SELECT agent_id, task FROM subagents")}
    tasks = {k: app.subagents.tasks[r["agent_id"]] for k, r in rows.items()}
    assert len(app.subagents.in_flight("main")) == 2

    async def settle(name):
        gates[name].set()
        await asyncio.wait_for(tasks[name], 5)
        while agent_tasks():
            await asyncio.wait_for(asyncio.gather(*list(agent_tasks())), 5)

    await settle("查车票")  # 车票先回来，住宿还在跑
    assert len(handoffs) == 1 and "G7591" in handoffs[0]
    assert "还没回来" in handoffs[0] and "查住宿：杭州一晚" in handoffs[0] and "不算「没查到」" in handoffs[0]
    assert "查车票：21 号去杭州" not in handoffs[0].split("还没回来")[-1]  # 已交回的不列进在途
    await settle("查住宿")  # 最后一趟回来：没有在途的了，不拼这段
    assert len(handoffs) == 2 and "480" in handoffs[1] and "还没回来" not in handoffs[1]
    assert app.subagents.in_flight("main") == []


def test_in_flight_ignores_running_rows_left_by_a_dead_process(app):
    from pam.store.db import now

    with app.db.write() as c:
        c.execute("INSERT INTO subagents(agent_id,parent_session_id,session_id,depth,title,task,status,created_at) VALUES('sub_old','main','s',1,'旧的','x','running',?)",
                  (now(),))
    assert app.subagents.in_flight("main") == []
