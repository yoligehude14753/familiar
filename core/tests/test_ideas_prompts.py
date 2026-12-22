import pytest
# ideas-prompts（specs/agent-ideas-prompts.md）：policy 读取与覆盖、可见文案硬检查、修复/丢卡、退场证据时间、
# 写手只拿 brief、提示词拼装顺序、执行隐藏输入与步数上限。跑：uv run pytest tests/test_ideas_prompts.py
import json
import re
import time

from conftest import finish, schema_names, step_of

from pam.base import design
from pam.feeds.ideas import copy_problems, limits_text, nchars, pick_icon, pick_source, sentences

GOOD = {"icon": "👟", "title": "要不要我盯着半马报名截止？", "summary": "你 10 月 26 日说想报杭州半马，报名 11 月 7 日截止。",
        "category_label": "半马报名", "date_label": "11月7日前", "rationale": "你提过想报名，截止只剩一周多。",
        "build_summary": "我会把报名入口整理好，截止前两天提醒你。",
        "items": [{"kind": "reminder", "title": "半马报名提醒", "summary": "截止前两天提醒你"}],
        "prerequisite_notes": "无", "install_notes": "只用公开信息", "expires_at": "2099-11-07T00:00:00Z",
        "contract": {"outcome": "建好一条报名提醒", "requirements": [], "constraints": ["只用公开来源"], "success_criteria": ["提醒存在且时间对"]},
        "self_ratings": {"feasibility": 4, "personalization": 5, "novelty": 3, "value": 4}}


def test_policy_defaults_and_override(app):
    p = design.policy("ideas")
    assert p.get("copy.title_max_zh", 0) == 20 and p.get("execute.max_steps", 0) == 0 and p.get("write.full_research", True) is False
    o = app.cfg.data_dir / "design" / "policies" / "ideas.toml"
    o.parent.mkdir(parents=True, exist_ok=True)
    o.write_text("[copy]\ntitle_max_zh = 5\n")
    try:
        assert design.policy("ideas").get("copy.title_max_zh", 0) == 5
        assert any("title 超过 5 字" in x for x in copy_problems(GOOD, "zh"))
        assert "title ≤ 5" in limits_text("zh")
    finally:
        o.unlink()
    assert copy_problems(GOOD, "zh") == []


def test_copy_checks():
    assert nchars("你 好 a") == 3 and sentences("一句。两句。") == 2 and sentences("Nov 7 is fine.") == 1
    bad = {**GOOD, "summary": "你说想报名。截止很近！", "title": "exploit：盯设备节点上的 cron 任务", "date_label": "本周",
           "rationale": "理由 —— 很充分 😀"}
    probs = "\n".join(copy_problems(bad, "zh"))
    for want in ("summary 只能写 1 句", "exploit", "设备节点", "cron", "date_label 用了相对说法", "rationale 有 emoji"):
        assert want in probs, (want, probs)
    assert "感叹号" not in probs and "破折号" not in probs  # I-07：这两条不再硬查，由审稿把关
    assert copy_problems({**GOOD, "title": "Stretch your legs before the session", "date_label": "By Nov 7"}, "en") == []  # 英文正常用法不误伤
    assert pick_icon("👟", "shopping") == "👟" and pick_icon("跑鞋", "shopping") == "🛍️" and pick_icon("", None) == "💡"
    assert pick_icon("👨‍👩‍👧", None) == "👨‍👩‍👧" and pick_icon("👟👟", "career") == "💼"
    assert pick_source("goal") == "goal" and pick_source(None) == "chat" and pick_source("email") == "chat"


def _responder(state):
    def r(messages, role, tools):
        st, sysmsg = step_of(messages), messages[0]["content"]
        state.setdefault("sys", {})[st] = sysmsg
        if st == "ideas/plan":
            return finish(briefs=[
                {"signal": "想报杭州半马", "grounding": "[聊天 msg:abc123 · 10月26日（3天前）] 用户：想报杭州半马", "source": "chat",
                 "lane": "exploit", "domain": "health_fitness", "angle": "报名", "payoff": "不用自己盯截止"},
                {"signal": "出差票据没报销", "grounding": "出差票据没报销", "lane": "explore", "domain": "finance", "angle": "报销", "payoff": "不用自己理票据"},
                {"signal": "想学吉他", "grounding": "想学吉他", "lane": "stretch", "domain": "learning_hobbies", "angle": "吉他", "payoff": "x"}],
                retirements=state["retire"])
        if st.startswith("ideas/draft_"):
            b = json.loads(sysmsg.split("brief：\n", 1)[1].split("\n\n同批", 1)[0])
            if b["angle"] == "吉他":
                return finish(outcome="no_change")
            if b["angle"] == "报名":
                return finish(**GOOD)
            return finish(**{**GOOD, "icon": "🧾", "title": "我在每周帮你整理所有出差和报销以及票据的事情", "summary": "x。y。"})
        if st == "ideas/verify_ideas":
            return finish(reviews=[{"index": 0, "single_signal": True}, {"index": 1, "single_signal": True}])
        if st.startswith("ideas/repair_"):
            state["repairs"] = state.get("repairs", 0) + 1
            return finish(**{**GOOD, "icon": "❌", "title": "把出差票据理成一张表", "summary": "仍然两句。真的。"})
        if st.startswith("ideas/recheck_"):
            return finish(single_signal=True, issues=[])
        return "好的。"
    return r


async def test_generate_hard_checks_retire_and_assembly(app, fake_llm):
    t_new, t_old = time.time() - 3600, time.time() - 86400 * 5
    with app.db.write() as c:
        c.execute("INSERT INTO ideas(idea_id,title,dedup_key,expires_at,status,created_at) VALUES('idea_a',?,'ka',9e12,'active',?)", ("旧卡甲", t_old))
        c.execute("INSERT INTO ideas(idea_id,title,dedup_key,expires_at,status,created_at) VALUES('idea_b',?,'kb',9e12,'active',?)", ("旧卡乙", t_new))
    ev = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - 86400))
    state = {"retire": [{"idea_id": "idea_a", "reason": "completed", "evidence": "说报完了", "evidence_at": ev},
                        {"idea_id": "idea_b", "reason": "completed", "evidence": "早于卡片", "evidence_at": ev}]}
    app.ws.write("MEMORY.md", "# 记忆\n喜欢跑步\n")
    app.session_store.add_message(app.session_store.main_session_id(), "user", "想报杭州半马，11月7日截止")
    fake_llm.responder = _responder(state)
    r = await app.ideas.generate(trigger="manual", force=True)
    # 证据晚于卡片才退场；报销卡修完仍超两句 → 丢；吉他 no_change
    assert r["retired"] == ["idea_a"] and r["dropped_hard"] == 1 and len(r["created"]) == 1 and state["repairs"] == 1, r
    i = app.ideas.get(r["created"][0])
    assert i["icon"] == "👟" and i["source"] == "chat" and i["category_label"] == "半马报名" and i["action"] == "只用公开信息"
    assert json.loads(i["items"])[0]["title"] == "半马报名提醒" and i["prerequisite_notes"] == "无"
    plan, draft, judge = state["sys"]["ideas/plan"], state["sys"]["ideas/draft_0"], state["sys"]["ideas/verify_ideas"]
    assert "[记忆 MEMORY.md#L2] 喜欢跑步" in plan and "[聊天 msg:" in plan and "（今天）] 用户：想报杭州半马" in plan
    assert "设备节点" not in plan and "outbox" not in plan and "云电脑的浏览器" in plan
    assert "近期对话（用户）" not in draft  # 写手默认不拿完整研究材料（W02）
    # 拼装顺序：brief → 同批 → 现有标题 → 能力清单 → 写的顺序 → 文案规则（含字数上限）
    order = [draft.index(x) for x in ("brief：", "同批其他", "现有卡片标题", "能力清单", "按这个顺序写", "点子卡文案规则", "title ≤ 20")]
    assert order == sorted(order), order
    assert "点子卡文案规则" in judge and "install_notes" not in judge.split("待审卡片：", 1)[1].split("已有卡片：", 1)[0]
    assert "lane" not in judge.split("待审卡片：", 1)[1].split("已有卡片：", 1)[0]
    # 一条规则只说一遍：写法都在文案规则里，写卡那步只说每个字段放什么
    assert draft.count("先给答案") == 1 and draft.count("相对说法") == 1 and "代码不查的那组禁用" in judge
    assert "grounding 里没有日期或期限就不写那半句" in draft


def test_ideas_prompts_carry_no_made_up_examples():
    """提示词里不放编出来的例句（用户 11-12 定）：卡上的事实只来自 brief 的 grounding，规则里没有可以照抄的日期、人和事。"""
    for uid in ("ideas.card_style", "ideas.write", "ideas.plan", "ideas.repair", "ideas.judge"):
        text = design.prompt(uid)
        assert not re.search(r"\d+ ?月 ?\d+ ?日|\b(?:Oct|Nov)\b|半马", text), uid
    assert not [u for u in design.units() if "card_examples" in u["id"]]


async def test_english_instance_gets_english_limits(app, fake_llm):
    state = {"retire": []}
    app.session_store.add_message(app.session_store.main_session_id(), "user", "想报杭州半马，11月7日截止")
    fake_llm.responder = _responder(state)
    app.cfg.language = "en"
    try:
        await app.ideas.generate(trigger="manual", force=True)
    finally:
        app.cfg.language = "zh"
    draft = state["sys"]["ideas/draft_0"]
    assert "title ≤ 60" in draft and "## Good" not in draft


async def test_execute_visible_reference_and_system_rules(app, fake_llm):
    with app.db.write() as c:
        c.execute("INSERT INTO ideas(idea_id,title,summary,rationale,action,dedup_key,expires_at,status,created_at,contract,items,build_summary)"
                  " VALUES('idea_x','整理报销表','你说没报销。','r','只用公开信息','kx',9e12,'active',1,?,?,'我会理成一张表。')",
                  (json.dumps({"outcome": "一张表"}), json.dumps([{"kind": "document", "title": "报销表", "summary": "按日期排"}])))
    seen = []

    def r(messages, role, tools):
        seen.append(messages)
        return {"text": "", "tool_calls": [("memory.search", {"query": "x"})]}
    fake_llm.responder = r
    app.cfg.max_steps = 12
    o = app.cfg.data_dir / "design" / "policies" / "ideas.toml"  # I-08：线上覆盖里留着旧的执行预算不报错、也不再生效
    o.parent.mkdir(parents=True, exist_ok=True)
    o.write_text("[execute]\nmax_steps = 8\nsearch_budget = 4\n", encoding="utf-8")
    turn = await app.ideas.do("idea_x")
    assert turn["status"] == "max_steps" and len(seen) == 12  # 步数上限是全局的，点子执行不再另设 8 步
    text = seen[0][-1]["content"] if seen[0][-1]["role"] == "user" and "执行契约" in seen[0][-1]["content"] else next(
        m["content"] for m in seen[0] if m["role"] == "user" and "执行契约" in m["content"])
    assert "步是兜底上限" not in text and "搜索最多" not in text and any("材料够用就停" in m["content"] for m in seen[0] if m["role"] == "system") and "报销表：按日期排" in text and "执行备注：只用公开信息" in text
    sid = app.ideas.get("idea_x")["session_id"]
    vis = [m["content"] for m in app.session_store.history(sid) if m["role"] == "user" and not json.loads(m["meta"] or "{}").get("hidden")]
    assert len(vis) == 1 and vis[0].startswith("帮我整理报销表。\n\n<<<外部内容")
    fake_llm.responder = lambda m, ro, t: "做好了。"
    await app.ideas.do("idea_x", session_id=sid, retry=True)
    hist = app.session_store.history(sid)
    vis = [m["content"] for m in hist if m["role"] == "user" and not json.loads(m["meta"] or "{}").get("hidden")]
    assert len(vis) == 2 and vis[1].startswith("再试一次\n\n<<<外部内容")
    assert "做成的不重做" in app.agent.prompt.build_prompt(sid, "", None, origin="idea")[0]
    assert app.ideas.get("idea_x")["build_status"] == "complete"
    # 锚点不算新信号、不进研究材料；详情不下发契约 outcome
    assert app.ideas._signal_watermark() < max(m["created_at"] for m in hist if m["role"] == "user")
    assert "帮我整理报销表" not in app.ideas.research()["research_user_context"]
    assert app.ideas.detail("idea_x")["outcome"] == ""


def test_anchor_reads_as_user_request():
    from pam.feeds.ideas import _anchor_title as a
    assert [a(t, "zh") for t in ("要不要我盯着半马报名截止？", "我可以帮你列一份搬家物品清单", "把上周出差的票据理成一张表")] == [
        "盯着半马报名截止", "列一份搬家物品清单", "把上周出差的票据理成一张表"]
    assert a("Want me to track the half marathon signup deadline?", "en") == "track the half marathon signup deadline"
    assert a("I can draft your moving checklist", "en") == "draft my moving checklist"
    # 第一人称提议的各种开头都要剥掉，不能拼出“帮我我可以…”“Please i can…”
    assert [a(t, "zh") for t in ("我可以帮你跟进机票退款", "我能帮你查一下快递", "我来帮你整理周报", "帮你订周五的餐厅")] == [
        "跟进机票退款", "查一下快递", "整理周报", "订周五的餐厅"]
    assert [a(t, "en") for t in ("I can follow up on your airline refund", "I'd draft a reply for you", "Happy to help you plan the trip")] == [
        "follow up on my airline refund", "draft a reply for me", "plan the trip"]


def test_copy_checks_prereq_source_banned():
    bad = {**GOOD, "prerequisite_notes": "a\nb\nc\nd", "data_connections": [{"source": "一个非常非常长的来源名字", "why": "x"}], "category_label": "探索"}
    probs = "\n".join(copy_problems(bad, "zh"))
    assert "prerequisite_notes 最多 3 条" in probs and "data_connections[0].source 超过" in probs and "探索" in probs
    assert copy_problems({**GOOD, "title": "Help you stay active this week", "summary": "You said so.", "date_label": "",
                          "category_label": "Fitness", "items": [{"title": "Plan", "summary": "x"}]}, "en") == []


def test_review_fixes_sentences_banned_anchor():
    from pam.feeds.ideas import anchor_text, sentences
    # 分号和英文缩写的点不算句末（英文好例子本身要过硬查）
    assert sentences("On Oct 26 you said you want to run the Hangzhou half; signup closes Nov 7.") == 1
    assert sentences("On Nov. 3 you said you need a new passport.") == 1
    assert sentences("Dr. Lee said 9 a.m. works.") == 1
    assert sentences("You said so. Then you left.") == 2
    # 研究材料的 handle、内部 id、snake_case 枚举和工具名上卡是硬问题
    probs = "\n".join(copy_problems({**GOOD, "summary": "你在 [聊天 msg:a1b2c3] 说想报名，进度 at_risk。"}, "zh"))
    assert "msg:a1b2c3" in probs and "at_risk" in probs
    assert copy_problems({**GOOD, "build_summary": "我会用 web_search 查"}, "zh")
    assert copy_problems({**GOOD, "rationale": "见 MEMORY.md#L12 和 [USER]"}, "zh")
    # 执行锚点不出病句
    assert [anchor_text(t, "zh") for t in ("你想让我帮你订机票吗？", "让我们一起整理衣柜", "京都旅行：要不要我排行程？")] == [
        "帮我订机票。", "帮我整理衣柜。", "京都旅行：帮我排行程。"]
    assert anchor_text("Kyoto trip: want me to draft an itinerary?", "en") == "Kyoto trip: please draft an itinerary."
    assert anchor_text("Turn last week's trip receipts into one expense sheet", "en") == "Please turn last week's trip receipts into one expense sheet."


def test_research_lang_and_capabilities(app):
    app.cfg.language = "en"
    from pam.base import locale as i18n
    if i18n.effective(app) == "en":
        r = app.ideas.research()
        blob = "\n".join(v for k, v in r.items() if k != "research_capabilities")  # 能力清单正文按约定只有中文一套
        assert "记忆" not in blob and "（无" not in blob and "近期对话" not in blob
        assert not any("一" <= ch <= "鿿" for ch in app.ideas.today())
    app.cfg.language = "zh"
    assert "周" in app.ideas.today()
    caps = app.ideas.capabilities()
    assert "邮箱" not in caps  # 邮箱、日历没做完（hidden），不写进「没连上」；见 test_hidden_modules


def test_review4_copy_dates_limits_and_empty():
    from pam.feeds.ideas import _empty, _writer_brief
    # judge 的“无”各种写法都算没有重复
    assert all(_empty(x) for x in (None, "", "无", "（无）", "没有", "None", "N/A", "(none)", "null", "None."))
    assert not _empty("旧卡甲")
    # 相对日期：中英都要求带具体月日
    for d, lang in (("This weekend", "en"), ("By Friday", "en"), ("这个月底", "zh"), ("周五", "zh"), ("月底", "zh")):
        assert any("date_label" in p for p in copy_problems({**GOOD, "date_label": d}, lang)), d
    for d in ("11月7日前", "周六 11月1日", "11月底"):
        assert not any("date_label" in p for p in copy_problems({**GOOD, "date_label": d}, "zh")), d
    # 漏交 items / build_summary 是硬问题；中文卡里的 active 硬查
    probs = "\n".join(copy_problems({k: v for k, v in GOOD.items() if k not in ("items", "build_summary")}, "zh"))
    assert "items 要" in probs and "build_summary 为空" in probs
    assert any("active" in p for p in copy_problems({**GOOD, "rationale": "保持 active 状态"}, "zh"))
    # 硬查的上限都告诉模型
    t = limits_text("zh")
    assert "data_connections[].source ≤ 8" in t and "prerequisite_notes 最多 3 行" in t
    assert "lane" not in _writer_brief({"signal": "s", "lane": "explore", "domain": "finance"}) and "domain" not in _writer_brief({"domain": "x"})


async def test_review4_generate_status_default_single_signal_caps(app, fake_llm):
    state = {"retire": []}
    base = _responder(state)

    def r(messages, role, tools):
        st = step_of(messages)
        if st.startswith("ideas/draft_"):
            b = json.loads(messages[0]["content"].split("brief：\n", 1)[1].split("\n\n同批", 1)[0])
            assert "lane" not in b and "domain" not in b
            if b["angle"] == "报名":
                return finish(**{**GOOD, "data_connections": [{"source": "聊天记录", "why": "你说过想报名"}]})
        if st == "ideas/verify_ideas":
            return finish(reviews=[{"index": 0, "single_signal": True, "duplicate_of": "None"},
                                   {"index": 1, "single_signal": False}])
        if st.startswith("ideas/repair_"):
            state["repairs"] = state.get("repairs", 0) + 1
            return finish(**{**GOOD, "icon": "🧾", "title": "把出差票据理成一张表"})
        if st.startswith("ideas/recheck_"):
            return finish(single_signal=False, issues=[])
        return base(messages, role, tools)
    app.session_store.add_message(app.session_store.main_session_id(), "user", "想报杭州半马，11月7日截止")
    fake_llm.responder = r
    out = await app.ideas.generate(trigger="manual", force=True)
    # 报名卡：duplicate_of 写 None 不算重复；status 缺省按 not_connected；报销卡 single_signal=false → 修一次，仍编织 → 丢
    assert len(out["created"]) == 1 and out["dropped_hard"] == 1 and state["repairs"] == 1, out
    assert app.ideas.detail(out["created"][0])["data_connections"][0]["status"] == "not_connected"
    plan = state["sys"]["ideas/plan"]
    assert plan.count("云电脑的浏览器") == 1 and "research_capabilities" not in plan  # 能力清单只出现一次


@pytest.mark.cfg(modules={"ideas": True})  # 点子 11-05 起默认关；这里测点子本身
async def test_review4_execute_outcome(app, fake_llm):
    app.modules.set("ideas", True)  # 点子模块 11-06 起默认关（35eb66c1）：这条用例测的是它开着时的行为
    from conftest import tool_call
    for k in ("a", "b", "c"):
        with app.db.write() as c:
            c.execute("INSERT INTO ideas(idea_id,title,summary,rationale,action,dedup_key,expires_at,status,created_at)"
                      f" VALUES('idea_{k}','整理报销表','s','r','a','k{k}',9e12,'active',1)")
    # partial：可以再试一次，卡留在列表
    fake_llm.push(lambda m, ro, t: {"text": "表做了一半，差 10 月的票据。", "tool_calls": [("idea.finish", {"outcome": "partial"})]})
    await app.ideas.do("idea_a")
    i = app.ideas.get("idea_a")
    assert (i["build_status"], i["status"]) == ("failed", "active")
    # needs_user：等他回话，端上显示“等你确认”，重启不当失败
    seen = []

    def ask(m, ro, t):
        seen.append(schema_names(t))
        return {"text": "人数你还没定，是 2 位吗？", "tool_calls": [("idea.finish", {"outcome": "needs_user"})]}
    fake_llm.push(ask)
    await app.ideas.do("idea_b")
    assert "idea.finish" in seen[0]
    b = app.ideas.detail("idea_b")
    assert b["build_status"] == "in_progress" and b["waiting_approval"] is True and b["status"] == "active"
    app.ideas.recover()
    assert app.ideas.get("idea_b")["build_status"] == "in_progress"
    # 追问轮里做完再交 completed
    fake_llm.push(tool_call("idea.finish", outcome="completed"), "好的，按 2 位订好了草稿。")
    await app.agent.run_turn("对，2 位", session_id=app.ideas.get("idea_b")["session_id"])
    assert (app.ideas.get("idea_b")["build_status"], app.ideas.get("idea_b")["status"]) == ("complete", "done")
    # 没交 outcome、正常结束 → completed；主聊天里不下发 idea.finish
    fake_llm.push("做好了。")
    await app.ideas.do("idea_c")
    assert app.ideas.get("idea_c")["build_status"] == "complete"
    main_tools = []
    fake_llm.push(lambda m, ro, t: main_tools.append(schema_names(t)) or "嗯。")
    await app.agent.run_turn("你好")
    assert "idea.finish" not in main_tools[0]
