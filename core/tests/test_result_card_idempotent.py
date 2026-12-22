# 点子执行里工具参数出错后重试：校验没过的调用不留产物 / 卡，同样的结果重交不再多落一份；同一条目标进展短时间内只记一条。
import json

from conftest import tool_call


def tokens(m, r, t):
    return "给你：" + " ".join(json.loads(x["content"]).get("embed_token", "") for x in m if x["role"] == "tool")


def _letters(res):
    return list({p["presentation_id"]: p for p in res["presentations"] if p["kind"] == "letter"}.values())


async def test_failed_result_call_leaves_nothing_and_retry_makes_one_card(app, fake_llm):
    app.session_store.main_session_id()
    # 失败样本必须是「渲染不了」的结构错（某行格子比列名多）：格子写多长都不算错（容量只限展示，agent-execution-contract §2.5）
    bad = dict(action="result", shape="compare", title="对比", table={"columns": ["a"], "rows": [["长" * 90, "x"]]}, body_md="正文")
    ok = dict(bad, table={"columns": ["a", "b"], "rows": [["短", "x"]]})
    before = app.db.one("SELECT COUNT(*) AS n FROM artifacts")["n"]
    fake_llm.push(tool_call("widget", **bad), tool_call("widget", **ok), tool_call("widget", **ok), tokens)  # 失败 → 成功 → 又交一遍
    res = await app.agent.run_turn("对比一下", session_id="main")
    assert len(_letters(res)) == 1
    assert app.db.one("SELECT COUNT(*) AS n FROM artifacts")["n"] == before + 1  # 失败那次没落产物，重复那次没再落
    calls = [c for c in res["tool_calls"] if c["name"].startswith("widget")]
    assert [c["status"] for c in calls][0] == "error" and "duplicate" in calls[2]["content"]


async def test_different_results_in_one_turn_still_make_two_cards(app, fake_llm):
    app.session_store.main_session_id()
    fake_llm.push(tool_call("widget", action="result", shape="report", title="甲", points=["一", "二", "三"], body_md="甲文"),
                  tool_call("widget", action="result", shape="report", title="乙", points=["一", "二", "三"], body_md="乙文"), tokens)
    res = await app.agent.run_turn("两份", session_id="main")
    assert len(_letters(res)) == 2


def test_same_goal_update_within_window_recorded_once(app):
    g = app.goals.create("买水")
    n0 = app.db.one("SELECT COUNT(*) AS n FROM goal_updates WHERE goal_id=?", (g["goal_id"],))["n"]
    a = app.goals.add_update(g["goal_id"], "查了三家", "都比较过")
    b = app.goals.add_update(g["goal_id"], "查了三家", "都比较过")
    c = app.goals.add_update(g["goal_id"], "查了三家", "补充了价格")
    assert b["update_id"] == a["update_id"] and b.get("duplicate") and c["update_id"] != a["update_id"]
    assert app.db.one("SELECT COUNT(*) AS n FROM goal_updates WHERE goal_id=?", (g["goal_id"],))["n"] == n0 + 2
