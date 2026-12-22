# Phase 4「Core / 提示词层」的契约（familiar_v2_eval_fix_design_20261210.md §7.2，P1-5 四条真实模型行为缺陷）：
#   PE10 不调 phone、凭记忆答 → 系统提示里的「设备实时事实优先」条款（blocks/shared/tools.md，tools.usage 唯一正本）；
#   M13 停在订单列表页       → phone.use 结果里的 actionable_controls / screen（phone_use._screen_block：字段齐全、来源如实）；
#   schedule 4 条只说不做    → cron.add 的工具说明 + tools/brief 的 cron 节 + user_chat/recurring_work 里的「必须拿到 job_id」；
#   card:required 4 条 / 啰嗦 → 卡片与简洁度在 blocks/shared/presentations.md 集中，带正反例；output_cards 只指向它。
# 这些都只改提示词与工具返回的信息完整性：不加硬拦截、不改写模型输出（所以这里断言的是文本契约与结果结构，不是行为拦截）。
# 用法：cd core && uv run pytest tests/test_prompt_contracts.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam import prompts
from pam.phone import phone_use, phone_knowledge


def _run(**kw) -> phone_use.Run:
    base = dict(token="t_pc", run_id="prun_pc", node_id="phone-1", goal="看我的订单物流",
                ctx=ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, params={})
    return phone_use.Run(**{**base, **kw})


# ---------- ① phone.use 的结果带这一屏能点的控件（M13） ----------
def test_actionable_controls_fields_complete():
    """操作器报上来的控件 → actionable_controls: [{id,label,action,next,kind,visited,blocked}]，前四个字段一个不少，
    next 没报就是 None；kind / visited / blocked 是 CORE-ARCH-2 的导航状态机加的（纯增量，见 tests/test_phone_nav_state.py）。"""
    run = _run()
    phone_use.note_screen(run, app_name="美团", page="订单列表",
                          controls=[{"ref": "@e12", "label": "查看物流", "action": "tap", "next": "物流详情"},
                                    {"id": "e13", "name": "订单详情"},              # 缺 action / next：补默认 tap / None
                                    {"label": "   "},                               # 没有字：丢掉
                                    {"ref": "@e12", "label": "查看物流", "action": "tap"}])  # 同一条重复：只留一条
    v = phone_use._view_body(run)
    ctl = v["actionable_controls"]
    assert [(c["label"], c["action"], c["next"]) for c in ctl] == [("查看物流", "tap", "物流详情"), ("订单详情", "tap", None)]
    for c in ctl:  # 老的四个字段齐全（值可以是 None，键必须在）
        assert {"id", "label", "action", "next"} <= set(c)
        assert {"kind", "visited", "blocked"} <= set(c)
    assert ctl[0]["id"] == "@e12" and ctl[1]["id"] == "e13"
    screen = v["screen"]
    assert screen["app"] == "美团" and screen["page"] == "订单列表"
    assert screen["controls_reported"] is True and screen["controls_from"] == "operator"


def test_actionable_controls_from_element_table_and_empty_notice():
    """元素表（节点树 / 截图引擎每屏交来的 `@eN role "名字" (x,y)`）也认得出控件；没有名字的输入框不算一条。
    没有上报控件时也要给出 screen 与空数组，并说明「空不代表没有下一步」——模型不能因此说页面上没有。"""
    kn = phone_knowledge.Use(goal="看物流", constraints=[], target="美团")
    kn.last_screens = ['第 7 步。前台：com.sankuai.meituan\n'
                       '@e1 text "我的订单" (500,60)\n'
                       '@e12 button "查看物流" (500,420)\n'
                       '@e13 button "订单详情" (800,420)\n'
                       '@e14 edittext "" (500,900)\n'
                       '@e15 button "再来一单" (500,600)']
    run = _run(goal="看我的订单物流")
    run.kn = kn
    v = phone_use._view_body(run)
    assert [c["label"] for c in v["actionable_controls"]] == ["我的订单", "查看物流", "订单详情", "再来一单"]
    assert {c["id"] for c in v["actionable_controls"]} == {"@e1", "@e12", "@e13", "@e15"}
    assert v["screen"]["controls_from"] == "element_table" and v["screen"]["controls_reported"] is False
    assert v["screen"]["page"] is None  # 元素表里看不出这是哪一页：不编页名

    bare = _run()
    phone_use.note_screen(bare, app_name="美团", page="订单列表")
    vb = phone_use._view_body(bare)
    assert vb["actionable_controls"] == [] and vb["screen"]["controls_reported"] is False
    assert "不代表没有下一步" in vb["screen"]["note"] and "摘要" in vb["screen"]["note"]


def test_progress_payload_records_controls():
    """phone.task.progress 报的 controls 直接进 run.screen（不改手机行为，只多记一份事实）。"""
    run = _run()
    phone_use.note_screen(run, app_name="美团", page="订单列表", controls=[{"ref": "@e12", "label": "查看物流", "next": "物流详情"}])
    assert run.screen["controls"][0]["ref"] == "@e12"
    assert phone_use.controls_in_screen("这一屏读不到任何元素，只能看截图。") == []


def test_phone_use_desc_states_list_page_is_incomplete(app):
    """工具说明里写明：列表页只是目录、详情 / 物流必须逐级点进去，并说明 actionable_controls 怎么接。"""
    desc = app.tools._tools["phone.use"].description
    assert "actionable_controls" in desc and "next" in desc and "screen" in desc
    assert "列表页只是目录" in desc and "必须用 reply 点进去" in desc
    assert "不代表没有下一步" in desc  # 控件没报上来不等于没有下一步


# ---------- ② schedule：必须调用并拿到 ID（4 条「只说不做」） ----------
def test_schedule_tool_description_requires_a_real_id(app):
    add = app.tools._tools["cron"].actions["add"].description
    assert "必须先调用这个动作并成功拿到返回的 job_id" in add
    assert "不许说「已帮你设好" in add and "口头答应不算设上" in add
    upd = app.tools._tools["cron"].actions["update"].description
    assert "拿到返回的 job_id 才能说改好了" in upd


def test_schedule_prompt_and_brief_carry_the_same_rule():
    """提示词两处（每轮都带的主对话块 + 主聊天每步带的工具短说明）与工具说明是同一句硬约束，不会各说一套。"""
    blk = prompts.load("blocks/user_chat/recurring_work")
    assert "必须先真的调成工具、拿到它返回的 id" in blk
    assert "不许说「已帮你设好" in blk
    brief = prompts.load("tools/brief")
    assert "必须先调用并成功拿到返回的 job_id" in brief
    # 三条硬约束都写了「没调到就不许说已设好」这件事（同一件事只换说法，不换结论）
    for text in (blk, brief):
        assert "job_id" in text and "设好" in text


# ---------- ③ 设备实时事实优先（PE10：不调 phone、凭记忆答） ----------
PE10_DEVICES = ("通话记录", "物流", "审批", "日程", "相册", "近期文件")


def test_prompt_has_device_facts_first_clause():
    """系统提示的唯一正本在 blocks/shared/tools.md：动的东西先查再答，记忆只用来认「是谁 / 哪件事」。"""
    blk = prompts.load("blocks/shared/tools")
    assert "设备上的实时事实优先于记忆" in blk
    assert "禁止仅凭记忆作答" in blk and "必须先调用对应的查询工具核验" in blk
    for what in PE10_DEVICES:
        assert what in blk, what
    # 主对话（还有旁聊 / worker / 子 agent）的系统提示都拼这一块
    for layout in ("user_chat", "side_chat", "subagent", "scheduler_worker"):
        assert "shared/tools" in prompts.LAYOUTS[layout], layout


def test_device_facts_clause_survives_assembly():
    """拼出来的主对话系统提示里真的有这条（不是只躺在文件里）。"""
    sys = prompts.assemble("user_chat", {"identity_name": "Familiar", "user_call_name": "你", "output_cards": True})
    assert "设备上的实时事实优先于记忆" in sys
    assert "phone.call_log" in sys and "context.notifications" in sys


# ---------- ④ 卡片触发与回复简洁度（card:required 4 条 / 啰嗦 8 条） ----------
def test_card_rules_centralized_with_examples():
    blk = prompts.load("blocks/shared/presentations")
    assert blk.count("什么时候必须出卡") == 1
    assert "widget.options" in blk and "widget.result" in blk and "不出卡" in blk
    assert "有卡就短" in blk
    assert blk.count("好：") == 1 and blk.count("差：") == 2  # 一条正例、两条反例，短就好
    assert "只照「卡片和选项」那两条定" in prompts.load("blocks/shared/output_cards")
    assert "何时出选项" in blk and blk.count("何时出选项") == 1  # option_agent 按行首读这一条，别写第二条


def test_card_rules_reach_the_main_chat_prompt():
    sys = prompts.assemble("user_chat", {"identity_name": "Familiar", "user_call_name": "你", "output_cards": True})
    assert "什么时候必须出卡" in sys and "有卡就短" in sys


# ---------- 不越界：这些改动只加字段，不改原有结果的形状 ----------
def test_screen_block_is_purely_additive():
    """没有这一屏的事实时不加任何键（排队中 / 刚派出去的结果和以前逐字一样）：
    零行为变化的自检——改的是提示词和结果字段，没有拦截或改写模型输出。"""
    bare = _run()
    assert set(phone_use._view_body(bare)) == {"run_id", "status", "elapsed_s", "last_step", "ok", "outcome", "kind", "kind_label", "message"}
    done = _run()
    done.phase = phone_use.ENDED
    done.result = {"ok": True, "outcome": "done", "answer": "已签收", "engine": "s1"}
    assert set(phone_use._view_body(done)) == {"run_id", "status", "ok", "outcome", "answer", "engine", "kind", "kind_label"}
