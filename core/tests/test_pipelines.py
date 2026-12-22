# 管线（逆向 E0 骨架）：Feed（taste/plan/write/judge/repair，beat/stake_type/act_by）、Ideas（lanes/plan/writer/judge/repair/
# 去重/退役/他的反应/gate）、Goals、产物
from task_run_helpers import run_task
import json
from datetime import datetime, timedelta

import pytest

from conftest import finish, step_of, tool_call, prompt_of
from pam.feeds.feed import FeedUnavailable
from pam.feeds.ideas import NO_EXPIRY


def _units(day_soon: str) -> list[dict]:
    return [
        {"beat": "主动助理", "kicker": "产品", "title": "个人助理支持主动提醒", "summary": "某 agent 上线了主动提醒。", "points": [], "body_md": "某 agent 发布主动提醒。", "source_ids": ["c1"],
         "why_did_i_see_this": "你的 brief 关注个人助理", "verify_hint": "发布日期需核验", "stake_type": "work", "act_by": "", "category": "ai"},
        {"beat": "开源", "kicker": "开源", "title": "报名截止的开源活动", "summary": "开源活动报名快截止了。", "points": [], "body_md": "x", "source_ids": ["c99"], "why_did_i_see_this": "",
         "verify_hint": "", "stake_type": "time", "act_by": day_soon, "category": "ai"},
    ]


def feed_responder(day_soon: str):
    def r(messages, role, tools):
        st = step_of(messages)
        sysmsg = prompt_of(messages)
        if st == "feed/taste_summary":
            return finish(summary="喜欢具体产品进展", likes=["个人助理"], avoid=["融资八卦"])
        if st == "feed/plan":
            return finish(beats=[{"beat": "主动助理", "query": "AI agent 新进展 本周"}, {"beat": "开源", "query": "personal assistant agent latest"}])
        if st == "feed/write_edition":
            assert "[c1]" in sysmsg and "example.com/agent-news-1" in sysmsg and ("不是聚合器" in sysmsg or "not an aggregator" in sysmsg)
            return finish(title="Agent 周报", units=_units(day_soon))
        if st == "feed/judge":
            assert role == "feed_judge"
            return finish(reviews=[{"index": 0, "grounded": True, "fresh": True, "verdict": "keep", "fix": ""},
                                   {"index": 1, "grounded": False, "fresh": True, "verdict": "fix", "fix": "来源 id 不存在，换成 c2"}])
        if st == "feed/repair":
            u = {**_units(day_soon)[1], "index": 1, "source_ids": ["c2"], "body_md": "某开源项目支持定时任务，活动报名快截止。"}
            return finish(units=[u])
        return "这条说的是主动提醒功能。需核验发布日期。"
    return r


@pytest.mark.cfg(modules={"feed": True})  # 测动态本身：feed 11-05 起默认关，这里显式打开
async def test_feed_generate_interact_discuss(app, fake_llm):
    soon = (datetime.now(app.tasks.tz) + timedelta(days=1)).strftime("%Y-%m-%d")
    fake_llm.responder = feed_responder(soon)
    app.feed.set_prompt("AI agent 与个人助理领域的新进展")
    r = await app.feed.generate(kind="morning")
    ed = r["editions"][0]
    assert ed["kind"] == "morning" and ed["units"] == 2 and ed["candidates"] >= 3
    eds = app.feed.show()
    units = eds[0]["units"]
    # 有 act_by 的按日期排在前面（有用性排序）；修过一次的帖子来源已校正
    assert units[0]["act_by"] == soon and units[0]["stake_type"] == "time" and units[0]["beat"] == "开源"
    assert units[0]["sources"][0]["url"] == "https://example.com/agent-news-2"
    u = units[1]
    assert u["sources"][0]["url"] == "https://example.com/agent-news-1" and u["beat"] == "主动助理"
    assert u["why_did_i_see_this"] and u["verify_hint"] and u["act_by"] is None
    steps = [s["step"] for s in app.db.all("SELECT step FROM workflow_steps WHERE run_id=? ORDER BY id", (ed["run_id"],))]
    assert steps == ["window", "plan", "collect", "write_edition", "judge", "repair", "persist"]  # 无口味证据时不跑 taste
    assert any(e["event"] == "feed.updated" and e["payload"].get("change") == "edition_created" for e in app.bus.since(0, 10000))
    app.feed.react(u["unit_id"], "❤️")
    app.feed.seen(u["unit_id"], 1200)
    u2 = app.feed.unit(u["unit_id"])
    assert u2["reaction"] == "❤️" and u2["seen_at"] and u2["dwell_ms"] == 1200  # 旧值 love 存成表情
    turn = await app.feed.discuss(u["unit_id"])
    assert turn["status"] == "done"
    s = app.session_store.session(turn["session_id"])
    assert s["kind"] == "feed" and s["context"]["unit_id"] == u["unit_id"]
    assert s["title"] == u["title"]
    assert u["title"] in prompt_of(fake_llm.calls[-1]["messages"])  # 夹具标题随 unit 传进旁聊
    assert app.feed.unit(u["unit_id"])["discuss_count"] == 1
    # 有了反应与 Discuss：下一期跑 taste summary，writer 读到口味而不是聊天原文
    with pytest.raises(FeedUnavailable):  # 假模型又写了同样两个标题：整期都是写过的，不出空的一期
        await app.feed.generate(kind="evening")
    steps2 = [s["step"] for s in app.db.all("SELECT step FROM workflow_steps WHERE run_id=(SELECT run_id FROM workflow_steps ORDER BY id DESC LIMIT 1) ORDER BY id")]
    assert steps2[1] == "taste_summary"
    w = [c for c in fake_llm.calls if step_of(c["messages"]) == "feed/write_edition"][-1]
    assert "喜欢具体产品进展" in prompt_of(w["messages"])
    app.feed.delete_unit(u["unit_id"])
    assert u["unit_id"] not in {x["unit_id"] for e in app.feed.show() for x in e["units"]}


@pytest.mark.cfg(modules={"feed": True})  # 测动态本身：feed 11-05 起默认关，这里显式打开
async def test_feed_via_heartbeat_task(app, fake_llm, monkeypatch):
    noon = datetime.now(app.tasks.tz).replace(hour=12, minute=0, second=0, microsecond=0).timestamp()
    monkeypatch.setattr("pam.feeds.feed.now", lambda: noon)  # 不在夜里免写的时段里，和真实钟点无关
    fake_llm.responder = feed_responder("")
    app.feed.set_prompt("AI agent")
    run = await run_task(app, 'heartbeat-feed-refresh', trigger='scheduled')
    assert run["status"] == "succeeded"
    assert app.feed.show()[0]["kind"] == "update"  # 还没有任何一期：条件直接满足，写一期 update
    assert app.session_store.history("main") == []  # 管线任务不往主聊天发


def card(title, feas=4, craft_hint=""):
    return {"icon": "📰", "title": title, "summary": "你在目标里写了想跟进 AI agent。", "rationale": "目标：跟进 agent", "category_label": "AI 新闻", "prerequisite_notes": "无", "install_notes": "只用公开来源",
            "build_summary": "我会整理一份带链接的清单。", "items": [{"kind": "document", "title": "新闻清单", "summary": "三条以上带链接"}],
            "date_label": "11月7日前",
            "contract": {"promised_outcome": "一份清单", "prerequisites": [], "constraints": ["只用公开来源"], "success_criteria": ["≥3 条带链接"]},
            "self_ratings": {"feasibility": feas, "personalization": 5, "novelty": 3, "value": 4}}


def ideas_responder(state):
    def r(messages, role, tools):
        st = step_of(messages)
        sysmsg = prompt_of(messages)
        if st == "ideas/plan":
            assert "research_user_context" in sysmsg and "research_goals" in sysmsg and "research_capabilities" not in sysmsg and sysmsg.count("能力清单：") == 1
            assert "他对过去点子的反应" in sysmsg and state.get("reactions", "（无）") in sysmsg  # I-04：他的反应原样进 plan，不算权重
            return finish(briefs=[
                {"signal": "目标：跟进 AI agent 领域", "grounding": "目标：跟进 AI agent 领域", "lane": "exploit", "domain": "learning_hobbies", "angle": "周报", "payoff": "不用自己刷新闻"},
                {"signal": "目标：跟进 AI agent 领域", "grounding": "目标：跟进 AI agent 领域", "lane": "explore", "domain": "career", "angle": "重复信号", "payoff": "x"},
                {"signal": "用户说想换工作", "grounding": "用户说想换工作", "lane": "stretch", "domain": "career", "angle": "跳槽", "payoff": "x"},
                {"signal": "用户喜欢咖啡", "grounding": "用户喜欢咖啡", "lane": "explore", "domain": "shopping", "angle": "咖啡", "payoff": "x"}],
                retirements=state.get("retire", []))
        if st.startswith("ideas/draft_"):
            b = json.loads(sysmsg.split("brief：\n", 1)[1].split("\n\n同批", 1)[0])
            if b["angle"] == "跳槽":  # 写手自己判断做不成：不写这张
                return finish(outcome="no_change")
            return finish(**{"周报": card("整理本周 AI agent 新闻"),
                             "咖啡": card(state.get("dup_title", "挑一款适合你的咖啡豆"))}[b["angle"]])
        if st == "ideas/verify_ideas":
            assert role == "ideas_judge"
            return finish(reviews=[{"index": 0, "single_signal": True, "duplicate_of": "", "issues": ["标题太泛"], "fix": "写具体"},
                                   {"index": 1, "single_signal": True, "duplicate_of": state.get("dup_of", "挑一款适合你的咖啡豆吧"), "issues": [], "fix": ""}])
        if st == "ideas/repair_0":
            return finish(**card("每周五整理一份 AI agent 新闻周报"))
        if st == "ideas/recheck_0":  # 修完一次 re-check（H4）
            return finish(single_signal=True, issues=[], fix=state.get("recheck_fix", ""))
        return "已生成产物。"
    return r


async def test_ideas_lanes_judge_dedup_reactions(app, fake_llm):
    g = app.goals.create("跟进 AI agent 领域", "每周掌握新进展")
    old = "挑一款适合你的咖啡豆吧"
    with app.db.write() as c:
        c.execute("INSERT INTO ideas(idea_id,title,dedup_key,expires_at,status,created_at) VALUES('idea_old000000a',?, 'k', 9e12, 'active', 1)", (old,))
    state = {"retire": [{"idea_id": "idea_old000000a", "reason": "invalidated", "evidence": "用户说不喝咖啡了", "evidence_at": "2026-10-29T10:00:00+08:00"}]}
    fake_llm.responder = ideas_responder(state)
    r = await app.ideas.generate(trigger="manual", force=True)
    # 4 个 brief → 同信号去掉 1 → 3 个 writer；写手判断做不成的不写；审稿要求改的修一次；审稿说和旧卡是同一件事的去重
    assert len(r["created"]) == 1 and r["dropped"] == 0 and r["deduped"] == 1 and r["retired"] == ["idea_old000000a"], r
    assert app.ideas.get("idea_old000000a")["status"] == "retired"
    i = app.ideas.get(r["created"][0])
    assert i["title"] == "每周五整理一份 AI agent 新闻周报"  # 修过一次
    assert i["lane"] == "exploit" and i["domain"] == "learning_hobbies" and i["craft"] is None  # 不再有文笔分
    assert i["expires_at"] == NO_EXPIRY and app.ideas.brief(i)["status"] == "active"  # I-05：写手没给到期时刻的卡不过期
    ct = json.loads(i["contract"])
    assert ct["success_criteria"] == ["≥3 条带链接"] and ct["version"] == 2 and ct["outcome"] == "一份清单"  # 旧写法归一成 v2
    assert i["composite"] == 1.0 and i["generator"] == "plan-order"  # I-01：先后照选题给的顺序（第一份 brief），不拼分
    assert i["goal_id"] == g["goal_id"] and app.goals.get(g["goal_id"])["suggestions"][0]["idea_id"] == i["idea_id"]
    steps = [s["step"] for s in app.db.all("SELECT step FROM workflow_steps WHERE run_id=? ORDER BY id", (r["run_id"],))]
    assert steps[:5] == ["allocate", "research_user_context", "research_goals", "research_capabilities", "recent_feed"]
    assert "plan" in steps and "verify_ideas" in steps and "repair_0" in steps and "recheck_0" in steps and steps[-1] == "persist"
    # 没有新信号：gate 直接结束，不调模型
    n = len(fake_llm.calls)
    r2 = await app.ideas.generate(trigger="scheduled")
    assert r2["outcome"] == "no_new_signal" and len(fake_llm.calls) == n
    # 他的反应（赞、去做）原样列给下一次选题
    app.ideas.feedback(i["idea_id"], "like")
    fake_llm.responder = lambda m, ro, t: tool_call("artifact.create_file", title="本周 agent 新闻", content="- a\n- b") if not any(x["role"] == "tool" for x in m) else "已生成产物。"
    turn = await app.ideas.do(i["idea_id"])
    assert turn["status"] == "done" and "执行契约" in fake_llm.calls[-2]["messages"][-1]["content"]
    vis = [m["content"] for m in app.session_store.history(app.ideas.get(i["idea_id"])["session_id"]) if m["role"] == "user" and not json.loads(m.get("meta") or "{}").get("hidden")]
    assert len(vis) == 1 and vis[0].startswith("帮我每周五整理一份 AI agent 新闻周报。") and "<<<外部内容" in vis[0]  # 点卡后气泡是卡上那段话，卡片内容作为外部引用只存这一份
    assert app.ideas.reactions_text() == "- 每周五整理一份 AI agent 新闻周报（exploit / learning_hobbies）：点了赞、让我去做了"
    i2 = app.ideas.get(i["idea_id"])
    assert i2["build_status"] == "complete" and i2["status"] == "done"
    assert app.artifacts.list()[0]["title"] == "本周 agent 新闻"


def test_similarity_and_composite():
    from pam.feeds.ideas import r5, similarity

    assert similarity("挑一款适合你的咖啡豆", "挑一款适合你的咖啡豆吧") > 0.45
    assert similarity("整理本周 AI agent 新闻", "把简历投给三家公司") < 0.1
    assert r5(1) == 0 and r5(5) == 1 and r5(3) == 0.5


async def test_goal_create_momentum_update_context(app, fake_llm):
    fake_llm.push(tool_call("goal.create", title="三个月跑完半马", summary="每周跑 3 次", description="11 月比赛"), "已建立目标。")
    r = await app.agent.run_turn("我想三个月跑完半马", session_id="main")
    gid = json.loads(r["tool_calls"][0]["content"])["goal_id"]
    g = app.goals.get(gid)
    assert g["thread_session_id"] and g["source"] == "user_goal"
    fake_llm.push(tool_call("goal.update", goal_id=gid, momentum="本周只跑了 1 次", momentum_status="at_risk"),
                  tool_call("goal.add_update", goal_id=gid, title="本周复盘", summary="下周补到 3 次"), "已更新。")
    await app.agent.run_turn("这周半马训练只跑了一次", session_id="main")
    sysmsg = prompt_of(fake_llm.calls[-1]["messages"])
    assert "# 三个月跑完半马" in sysmsg and "Summary: 每周跑 3 次" in sysmsg and "Momentum:" in sysmsg
    g = app.goals.get(gid)
    assert g["momentum_status"] == "at_risk" and g["momentum"] == "本周只跑了 1 次"
    titles = [u["title"] for u in g["updates"]]
    assert "本周复盘" in titles and not any("at_risk" in t for t in titles)  # 只改 momentum 不另记时间线（goals.momentum_logs_update=false）
    child = app.goals.create("每周 3 次", parent_id=gid)
    job = app.tasks.create("训练提醒", "提醒跑步", "weekly@mon,wed,fri-07:00", goal_id=gid)
    g = app.goals.get(gid)
    assert g["children"][0]["goal_id"] == child["goal_id"] and g["tasks"][0]["job_id"] == job["job_id"]
    import pytest as _pt

    with _pt.raises(ValueError, match="子目标最多 1 层"):  # 子目标只有一层（goals.max_depth=1）
        app.goals.create("每周一跑 5 公里", parent_id=child["goal_id"])


async def test_memory_search_diary(app, fake_llm):
    app.ws.write("MEMORY.md", "# MEMORY\n\n## 工作\n用户在做 personal-ai-muse 项目。\n")
    app.memory.reindex()
    assert app.memory.search("muse 项目")[0]["ref"].startswith("MEMORY.md")
    app.memory.append("用户喜欢喝美式咖啡")
    hits = app.memory.search_many(["咖啡", "coffee"])
    assert "美式咖啡" in hits[0]["text"]
    assert "美式咖啡" in app.ws.read(f"memory/{app.memory.today()}.md")
    assert "美式咖啡" not in app.ws.read("MEMORY.md")  # 不直接改 MEMORY.md，等整理
    assert app.memory.get(f"memory/{app.memory.today()}.md").startswith("# ")


async def test_artifacts_file_card(app, fake_llm):
    def r(m, role, t):
        if not any(x["role"] == "tool" for x in m):
            return tool_call("artifact.create_file", title="购物清单", content="- 牛奶", kind="markdown")
        tok = json.loads([x for x in m if x["role"] == "tool"][-1]["content"])["embed_token"]
        return f"存好了。\n{tok}"

    fake_llm.responder = r
    res = await app.agent.run_turn("帮我存个购物清单", session_id="main")
    a = app.artifacts.list()[0]
    assert a["path"].startswith("artifacts/") and app.artifacts.show(a["artifact_id"])["content"] == "- 牛奶"
    assert res["presentations"][0]["kind"] == "file" and res["presentations"][0]["data"]["title"] == "购物清单"


# ---------- Qwen 常见错格式：解析容错 + 仍按 schema 校验 ----------
def test_qwen_bad_formats_parse():
    from pam.model.inline_calls import parse_pseudo_calls
    from pam.model.llm_json import extract
    from pam.jobs.pipeline import obj, parse_result

    sc = obj({"opportunities": {"type": "array", "items": {"type": "string"}}})
    assert parse_result('[\"a\", \"b\"]', sc) == {"opportunities": ["a", "b"]}  # 裸列表
    assert parse_result('好的，结果如下：\n```json\n{"opportunities": ["x"]}\n```\n以上。', sc) == {"opportunities": ["x"]}  # 代码块 + 前后带话
    assert parse_result('结果 {"opportunities": ["含}括号"]} 尾巴 {"z": 1}', sc) == {"opportunities": ["含}括号"]}  # 第一个配对完整的对象
    xml = '我来交结果。\n<function=pam__finish_step>\n<parameter=opportunities>\n["p"]\n</parameter>\n</function>'
    assert parse_pseudo_calls(xml) == [("pam__finish_step", {"opportunities": ["p"]})]
    assert parse_result(xml, sc) == {"opportunities": ["p"]}
    hermes = '<tool_call>\n{"name": "pam.finish_step", "arguments": {"output": {"opportunities": ["h"]}}}\n</tool_call>'
    assert parse_result(hermes, sc) == {"opportunities": ["h"]}  # Hermes 标签 + Muse 信封
    assert parse_result('{"name": "finish_step", "arguments": "{\\"opportunities\\": [\\"s\\"]}"}', sc) == {"opportunities": ["s"]}  # 参数是字符串
    assert parse_pseudo_calls('<function=pam__memory_search><parameter=query>李明</parameter></function>') == [("pam__memory_search", {"query": "李明"})]
    assert parse_result("我没什么想说的。", sc) is None and parse_pseudo_calls("普通文字") == []
    assert extract('{"a": "x\\"}y"}') == {"a": 'x"}y'}


async def test_qwen_pseudo_research_call_then_json_finish(app, fake_llm):
    """研究轮里 Qwen 把 memory_search 写成正文伪调用：照样执行；随后 JSON 约束交付，裸列表包回去后过 schema；不认识的伪调用（AskUserQuestion）不执行。"""
    from pam.jobs.pipeline import Workflow, obj

    fake_llm.push({"text": "<function=AskUserQuestion><parameter=q>?</parameter></function>"},  # 不认识：进入 JSON 交付
                  '["李明是室友"]')
    wf = Workflow(app, "t")
    sc = obj({"facts": {"type": "array", "items": {"type": "string"}, "minItems": 1}})
    out = await wf.model("s", role="relationships_writer", task="t", schema=sc, tools=["memory.search"])
    assert out == {"facts": ["李明是室友"]}
    assert fake_llm.calls[0]["tools"] and fake_llm.calls[0]["tool_choice"] == "required" and fake_llm.calls[1]["response_format"]["type"] == "json_schema"
    assert not [m for m in fake_llm.calls[1]["messages"] if m.get("role") == "tool"]  # AskUserQuestion 没执行

    fake_llm.push({"text": "先查一下。<function=memory__search><parameter=query>李明</parameter></function>"},
                  '```json\n{"facts": ["李明约周六打羽毛球"]}\n```')
    out = await wf.model("s2", role="relationships_writer", task="t", schema=sc, tools=["memory.search"])
    assert out == {"facts": ["李明约周六打羽毛球"]}
    last = fake_llm.calls[-1]["messages"]
    assert [m["role"] for m in last[-2:]] == ["assistant", "tool"] and last[-2]["tool_calls"][0]["function"]["name"] == "memory__search"

    fake_llm.push('{"facts": []}', '{"facts": ["修好了"]}')  # 过了语法但不过 schema（minItems）：带错误重问一次
    assert (await wf.model("s3", role="relationships_writer", task="t", schema=sc))["facts"] == ["修好了"]
    assert "至少 1 项" in fake_llm.calls[-1]["messages"][-1]["content"]


async def test_structured_output_failed_degrades_to_plain_json(app, fake_llm):
    """Strata 回 structured_output_failed（422）：不带 response_format 再要一次 JSON，宽松解析后照样过 schema。"""
    from pam.model.llm import LLMError
    from pam.jobs.pipeline import Workflow, obj

    orig = fake_llm.chat

    async def chat(messages, **kw):
        if kw.get("response_format"):
            fake_llm.calls.append({"messages": messages, **kw})
            raise LLMError("stream error: structured_output_failed", 422)
        return await orig(messages, **kw)

    fake_llm.chat = chat
    fake_llm.push('好的：\n```json\n{"n": 3}\n```')
    assert await Workflow(app, "t").model("s", role="chat", task="t", schema=obj({"n": {"type": "integer"}})) == {"n": 3}
    assert "只输出本步结果的 JSON" in fake_llm.calls[-1]["messages"][-1]["content"] and not fake_llm.calls[-1].get("response_format")
