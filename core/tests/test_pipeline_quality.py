# 管线质量：feed judge 全拒时这期不出、copied 判定核对重合度；skill 审计按 [locale] 输出；点子/任务执行的重复调用去重与收尾；主动推送的日期与阈值
import json
import time
from datetime import datetime, timedelta

from conftest import finish, step_of

import pytest

from pam.feeds.feed import FeedUnavailable, overlap
from conftest import modules_on

_mods = modules_on("companion")  # 默认关（MVP V0.1），这里测它开着时


def _unit(i: int, body: str, src: str = "c1") -> dict:
    return {"beat": "b", "kicker": "k", "title": f"帖子 {i}", "body_md": body, "source_ids": [src], "why_did_i_see_this": "brief 关注个人助理",
            "verify_hint": "无", "stake_type": "work", "act_by": "", "category": "ai"}


def _feed_responder(units, reviews):
    def r(messages, role, tools):
        st = step_of(messages)
        if st == "feed/taste_summary":
            return finish(summary="s", likes=[], avoid=[])
        if st == "feed/plan":
            return finish(beats=[{"beat": "b", "query": "q"}])
        if st == "feed/write_edition":
            return finish(title="期", units=units)
        if st == "feed/judge":
            return finish(reviews=reviews)
        return "好的。"
    return r


async def test_feed_all_rejected_publishes_nothing(app, fake_llm, monkeypatch):
    units = [_unit(i, f"第 {i} 条：个人助理现在会主动提醒你待办事项，这是作者自己的解读 {i}。") for i in range(3)]
    reviews = [{"index": 0, "verdict": "drop", "grounded": True, "fresh": False, "score": 2, "drop_reason": "off_brief", "fix": "离题"},
               {"index": 1, "verdict": "drop", "grounded": True, "fresh": False, "score": 4, "drop_reason": "off_brief", "fix": "near-verbatim summary"},
               {"index": 2, "verdict": "drop", "grounded": False, "fresh": True, "score": 5, "drop_reason": "ungrounded", "fix": "无据"}]
    fake_llm.responder = _feed_responder(units, reviews)
    app.feed.set_prompt("AI agent")
    # 审稿一条都没给过：不再硬留评分最高的两条（HARD-RULES D-03），这期不出；他自己点的给一句看得懂的话，后台来看的只记跳过
    with pytest.raises(FeedUnavailable) as e:
        await app.feed.generate()
    assert "没写出我有把握的内容" in str(e.value) and "审稿" not in str(e.value)
    assert app.db.one("SELECT COUNT(*) AS n FROM editions")["n"] == 0 and app.db.one("SELECT COUNT(*) AS n FROM units")["n"] == 0
    monkeypatch.setattr(app.feed, "refresh_due", lambda: None)
    monkeypatch.setattr(app.feed, "_last_edition", lambda: time.time() - 7200)
    assert await app.feed.refresh() == {"skipped": "nothing_passed"}


async def test_feed_copied_verdict_overruled_when_overlap_low(app, fake_llm):
    units = [_unit(0, "一段完全由作者重写、和材料措辞不同的解读：主动提醒会让你少漏事。"),
             _unit(1, "个人助理agent发布了主动提醒功能。")]  # 和假搜索材料原句一样
    reviews = [{"index": 0, "verdict": "drop", "drop_reason": "copied", "score": 3},
               {"index": 1, "verdict": "drop", "drop_reason": "copied", "score": 3}]
    fake_llm.responder = _feed_responder(units, reviews)
    app.feed.set_prompt("AI agent")
    r = (await app.feed.generate())["editions"][0]
    assert r["units"] == 1
    assert app.feed.show()[0]["units"][0]["title"] == "帖子 0"


def test_overlap():
    assert overlap("个人助理 agent 发布了主动提醒功能。", "# Agent 新闻一\n个人助理 agent 发布了主动提醒功能。") == 1.0
    assert overlap("完全不同的一句话写在这里", "个人助理 agent 发布了主动提醒功能。") == 0.0


async def test_feed_judge_prompt_limits_drop(app, fake_llm):
    units = [_unit(0, "x")]
    fake_llm.responder = _feed_responder(units, [{"index": 0, "verdict": "keep", "score": 4}])
    app.feed.set_prompt("AI agent")
    await app.feed.generate()
    j = [c for c in fake_llm.calls if step_of(c["messages"]) == "feed/judge"][-1]["messages"][0]["content"]
    assert "drop 只用于三种情况" in j and "新闻帖转述事实是正常的" in j


# ---------- skill 审计语言 ----------
import pytest  # noqa: E402

from pam.base.locale import language_problem  # noqa: E402

ZH_SKILL = ("# 每日新闻简报\n\n## 先定范围\n\n- 先确认主题和时间窗口，再列最多三个检索词。\n\n## 再写简报\n\n- 每条新闻写一句结论和出处。\n\n## Available connectors\n\n- 用 `connector_search` 找别的连接器。\n\n"
            "## Alternatives for better results\n\n- 换一个更窄的主题再检索。\n")
EN_SKILL = ("# Daily news brief\n\n## Scope first\n\n- Confirm the topic and time window before you search, and list at most three queries.\n\n"
            "## Then write\n\n- Give each story one sentence and a source.\n\n## Available connectors\n\n- Use `connector_search` to find other connectors.\n\n## Alternatives for better results\n\n- Narrow the topic and search again.\n")


def _prop(finding: str, rationale: str, md: str, desc: str) -> dict:
    ui = {"ui_title_zh": "每日新闻简报", "ui_summary_zh": "写新闻简报时，我会先定好范围再搜。", "ui_title_en": "Daily news brief",
          "ui_summary_en": "When I write a news brief, I set the scope before searching."}
    return {"finding": finding, "rationale": rationale, "evidence": ["run_pq1"], "measurement": {"proxy": "简报任务失败次数", "proxy_kind": "task_failures", "match": "简报", "window_days": 7, "success": "降为 0"},
            "document": {"kind": "skill", "descriptor": {"name": "daily_news_brief", "title": "t", "description": desc, "category": "Work and knowledge",
                                                         "include_in_prompt": False, **ui}, "markdown": md, "expected_revision": None}}


EN_PROP = _prop("The daily brief task failed three times after hitting the 12 step limit with repeated identical web searches.",
                "No skill covers news briefs, so the agent retried the same query until it ran out of steps.", EN_SKILL,
                "Write a short daily news brief with a hard search budget")
ZH_PROP = _prop("「每日 AI agent 简报」连续三次撞到 12 步上限：同一查询 `AI agent news last 24 hours` 搜了 7 次，没写出简报。",
                "没有 skill 讲怎么写新闻简报，子 agent 只能重复同一个查询直到步数用完。", ZH_SKILL, "写每日新闻简报时限定检索次数")


def _seed_failures(app):
    job = app.tasks.create("每日 AI agent 简报", "搜新闻写简报", "daily@09:00")
    with app.db.write() as c:
        c.execute("INSERT INTO task_runs(run_id,job_id,trigger,status,started_at,finished_at,error) VALUES('run_pq1',?,'scheduled','failed',1,9e9,'达到 12 步上限')", (job["job_id"],))


def _audit_responder(first: dict, repaired: dict, seen: dict):
    def r(m, role, t):
        st = step_of(m)
        if st == "skill_audit/audit":
            seen["audit"] = m[0]["content"]
            return finish(proposals=[first])
        if st.startswith("skill_audit/verify_proposals"):
            return finish(verdicts=[{"index": 0, "lens": "counterfactual", "verdict": "pass"}, {"index": 0, "lens": "conflict", "verdict": "pass"}])
        if st == "skill_audit/repair_proposals":
            seen["repair"] = m[0]["content"]
            return finish(proposals=[repaired])
        raise AssertionError(st)
    return r


async def test_skill_audit_zh_rejects_english_proposal_and_repairs(app, fake_llm):
    _seed_failures(app)
    seen: dict = {}
    fake_llm.responder = _audit_responder(EN_PROP, ZH_PROP, seen)
    res = await app.skill_audit.run(force=True)
    assert "都用简体中文写" in seen["audit"]
    assert "finding应该用简体中文写" in seen["repair"] and "简体中文" in seen["repair"]
    assert [x["name"] for x in res["installed"]] == ["daily_news_brief"]
    assert "先定范围" in app.ws.read("skills/daily_news_brief/SKILL.md")


@pytest.mark.cfg(language="en")
async def test_skill_audit_en_rejects_chinese_proposal(app, fake_llm):
    _seed_failures(app)
    seen: dict = {}
    fake_llm.responder = _audit_responder(ZH_PROP, ZH_PROP, seen)  # 修复后还是中文：不发布
    res = await app.skill_audit.run(force=True)
    assert "都用English写" in seen["audit"] and "must be written in English" in seen["repair"]
    assert res["installed"] == [] and res["outcome"] == "none_passed"


def test_language_problem():
    assert language_problem(ZH_PROP["finding"], "zh") is None
    assert language_problem(EN_PROP["finding"], "zh")
    assert language_problem(ZH_SKILL, "zh") is None and language_problem(EN_SKILL, "en") is None
    assert language_problem(ZH_PROP["rationale"], "en")
    assert language_problem("ok", "zh") is None  # 太短不判


# ---------- 点子执行 / agent 循环步数 ----------
from conftest import tool_call  # noqa: E402


async def test_agent_dedups_readonly_calls_and_wraps_up(app, fake_llm):
    app.cfg.max_steps = 6
    seen_tools: list = []

    def r(m, role, tools):
        seen_tools.append(tools)
        if tools is None:  # 最后一步：没有工具，必须写回答
            return "对比完了：推荐第一份计划。"
        return tool_call("cron.list")  # 一直重复同一个只读调用

    fake_llm.responder = r
    res = await app.agent.run_turn("对比三份计划", session_id="main")
    assert res["status"] == "done" and "推荐第一份" in res["text"]
    assert seen_tools[-1] is None and all(t for t in seen_tools[:-1])
    tool_msgs = [x["content"] for x in res["tool_calls"]]
    assert "没有再执行" not in tool_msgs[0] and all("没有再执行" in x for x in tool_msgs[1:])
    notes = [c["messages"][-1]["content"] for c in fake_llm.calls]
    assert not any("[步数]" in n for n in notes[:3])
    assert "还剩 3 步" in notes[3] and "不要再搜索" in notes[3] and "最后一步" in notes[5]
    # 摘要不入库
    assert not app.db.one("SELECT 1 AS x FROM messages WHERE content LIKE '[步数]%'")


def test_canon_args_normalizes_queries_and_urls():
    from pam.turn.turn_tools import canon_args

    assert canon_args("browser.search", {"query": "Hal Higdon 12 week plan", "max_results": 5}) == canon_args("browser.search", {"query": "12 week plan hal higdon"})
    assert canon_args("browser.open", {"url": "https://a.com/x/", "max_chars": 9000}) == canon_args("browser.open", {"url": "https://a.com/x#y"})


async def test_idea_without_final_answer_is_failed(app, fake_llm):
    app.cfg.max_steps = 2
    fake_llm.responder = lambda m, r, t: tool_call("cron.list")  # 最后一步仍交工具调用（不听话）
    with app.db.write() as c:
        c.execute("INSERT INTO ideas(idea_id,title,dedup_key,expires_at,created_at) VALUES('idea_x','t','k',9e9,1)")
    turn = await app.ideas.do("idea_x")
    assert turn["status"] == "max_steps" and app.ideas.get("idea_x")["build_status"] == "failed"


# ---------- 主动推送 ----------
def _familiar(app):
    from pam.mem.alignment import STATE

    app.modules.set("companion", True)  # 关系阶段归 companion（默认关；关着恒为 new）
    app.ws.write(STATE, json.dumps({"stage": "familiar"}))  # D 类（目标）要 familiar 才参评（policies/proactive.toml D_goal，#146）


SEND = [{"key": "item:1", "destination": "send", "loss_if_silent": "这周不补就落后", "ready_help": "周四 5km、周六 10km"}]  # compose 每个候选要有去向（#146）


async def _one_goal_candidate(app):
    _familiar(app)
    g = app.goals.create("三个月跑完半马", summary="每周跑 3 次")
    with app.db.write() as c:
        c.execute("UPDATE goals SET momentum_status='at_risk', momentum='本周只跑了 1 次' WHERE goal_id=?", (g["goal_id"],))


def _proactive_r(compose: dict, until: str, seen: dict):
    def r(m, role, t):
        st = step_of(m)
        if st == "proactive/classify":
            return finish(items=[{"id": "item:1", "urgency": "high", "why": "今天不补就落后"}])
        if st == "proactive/research":
            seen["research"] = m[0]["content"]
            return finish(opportunities=[{"key": "item:1", "title": "补练安排", "prepared_work": "周四 5km、周六 10km", "evidence": ["goal"], "action": "建提醒",
                                          "useful_until": until}])
        if st in ("proactive/compose", "proactive/compose_retry"):
            seen["compose"] = m[0]["content"]
            seen["compose_calls"] = seen.get("compose_calls", 0) + 1
            return finish(**compose)
        if any((x.get("content") or "").startswith("[后台更新] 主动推送草稿") for x in m):
            return "这周跑量落后了，我排了周四 5km、周六 10km。"
        raise AssertionError(st)
    return r


def _classify_r(first: list[dict], retry: list[dict] | None, seen: dict):
    """classify 交错 id → classify_retry 单独重问；research 交 no_change 让管线在分类后结束。"""
    def r(m, role, t):
        st = step_of(m)
        seen.setdefault("steps", []).append(st)
        if st == "proactive/classify":
            return finish(items=first)
        if st == "proactive/classify_retry":
            seen["retry_task"] = m[0]["content"]
            return finish(items=retry or [])
        if st == "proactive/research":
            seen["research"] = m[0]["content"]
            return finish(outcome="no_change")
        raise AssertionError(st)
    return r


async def _two_goal_candidates(app):
    _familiar(app)
    for t in ("三个月跑完半马", "每天背 30 个单词"):
        g = app.goals.create(t, summary="")
        with app.db.write() as c:
            c.execute("UPDATE goals SET momentum_status='at_risk', momentum='落后' WHERE goal_id=?", (g["goal_id"],))


def test_feed_judge_schema_accepts_empty_drop_reason_for_kept_cards():
    from pathlib import Path
    from pam.feeds import feed as feed_mod
    from pam.jobs.pipeline import obj, S, validate

    # Inspect the actual production schema definition in feed.py so reverting feed.py breaks this test
    src = Path(feed_mod.__file__).read_text(encoding="utf-8")
    assert '[*DROP_REASONS, ""]' in src
    schema = obj({"reviews": {"type": "array", "items": obj({
        "index": {"type": "integer"}, "grounded": {"type": "boolean"}, "fresh": {"type": "boolean"},
        "score": {"type": "integer", "minimum": 1, "maximum": 5},
        "verdict": {"type": "string", "enum": ["keep", "fix", "drop"]},
        "drop_reason": {"type": "string", "enum": [*feed_mod.DROP_REASONS, ""]}, "fix": S,
    }, ["index", "verdict"])}})
    assert validate({"reviews": [{"index": 0, "verdict": "keep", "drop_reason": ""}]}, schema) == []
    assert validate({"reviews": [{"index": 1, "verdict": "drop", "drop_reason": "copied"}]}, schema) == []
    assert validate({"reviews": [{"index": 2, "verdict": "drop", "drop_reason": "bogus"}]}, schema) != []
