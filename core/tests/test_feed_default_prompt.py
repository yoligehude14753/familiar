# 动态「生成一期」不被缺指令挡住：没写过指令用默认指令；外部搜索全挂时用记忆/目标/最近聊天当材料；什么都没有时给用户看得懂的话
import pytest

from conftest import finish, step_of, mk
from pam.feeds.feed import DEFAULT_BRIEF, OLD_DEFAULT_BRIEF, Feed, FeedUnavailable
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError


def responder(seen: dict):
    def r(messages, role, tools):
        st = step_of(messages)
        sysmsg = messages[0]["content"]
        if st == "feed/plan":
            seen["plan"] = sysmsg
            return finish(beats=[{"beat": "近况", "query": "我的目标 进展 本周"}])
        if st == "feed/write_edition":
            seen["write"] = sysmsg
            cid = next(t.split("]")[0][1:] for t in sysmsg.split("\n") if t.startswith("[c") and ("(goal)" in t or "(web)" in t))
            return finish(title="今天", units=[{"beat": "近况", "kicker": "目标", "title": "目标这周的进展", "body_md": "你的目标还差一步。", "source_ids": [cid],
                                                "why_did_i_see_this": "来自你的目标", "verify_hint": "无", "stake_type": "work", "act_by": "", "category": "me"}])
        if st == "feed/judge":
            return finish(reviews=[{"index": 0, "grounded": True, "fresh": True, "verdict": "keep", "fix": ""}])
        return "好的。"
    return r


async def test_generate_without_prompt_uses_default(app, fake_llm):
    seen = {}
    fake_llm.responder = responder(seen)
    assert app.feed.prompts() == []
    r = await app.feed.generate()
    assert r["editions"][0]["edition_id"] and r["editions"][0]["units"] == 1
    p = app.feed.get_prompt("default")
    assert p and p["prompt"].startswith(DEFAULT_BRIEF)  # 默认指令落库，端上能看到并改
    assert DEFAULT_BRIEF in seen["plan"]


async def test_default_brief_names_no_field_and_old_one_is_renewed(app, fake_llm):
    """D-05：默认指令不点名哪个领域；以前程序写进库的那句换成新的，他自己加在后面的话留着，他自己写的指令不动。"""
    assert "科技" not in DEFAULT_BRIEF and "AI" not in DEFAULT_BRIEF and "融资" not in DEFAULT_BRIEF
    app.feed.set_prompt(OLD_DEFAULT_BRIEF + "\n我在意的事：在做开源机器鸭", name="default")
    app.feed.set_prompt("只看科技与 AI 领域的硬件新闻", name="mine")
    before = app.feed.get_prompt("default")["updated_at"]
    mk(app, Feed)  # Core 下次启动
    p = app.feed.get_prompt("default")
    assert p["prompt"] == DEFAULT_BRIEF + "\n我在意的事：在做开源机器鸭" and p["updated_at"] == before  # 不算他改过指令
    assert app.feed.get_prompt("mine")["prompt"] == "只看科技与 AI 领域的硬件新闻"


async def test_default_prompt_picks_up_user_md_and_goals(app, fake_llm):
    app.ws.write("USER.md", "# USER\n<!-- 模板说明 -->\n名字：\n称呼：\n\n## 他在意的事\n在做开源机器鸭和 ESP32 语音硬件\n")
    p = app.feed.ensure_default_prompt()["prompt"]
    assert "开源机器鸭和 ESP32 语音硬件" in p
    assert "名字" not in p and "模板说明" not in p  # 模板空字段和注释不进指令


async def test_search_down_falls_back_to_personal_material(app, fake_llm):
    seen = {}
    fake_llm.responder = responder(seen)
    app.cfg.search_script = app.cfg.search_script.with_name("missing.py")  # Grok 脚本不存在 = 外部搜索全挂
    app.memory.append("用户在做 Familiar 的动态信息流", source="agent")
    app.goals.create("做完 Familiar 动态信息流")
    r = await app.feed.generate()
    assert r["editions"][0]["units"] == 1
    assert "(goal) 你的目标：做完 Familiar 动态信息流" in seen["write"] and "URL: \n" not in seen["write"]
    u = app.feed.show()[0]["units"][0]
    assert u["sources"][0]["url"] == "" and u["sources"][0]["title"].startswith("你的目标")


async def test_nothing_at_all_gives_readable_error(app, fake_llm):
    fake_llm.responder = responder({})
    app.cfg.search_script = app.cfg.search_script.with_name("missing.py")
    with pytest.raises(FeedUnavailable) as e:
        await app.feed.generate()
    msg = str(e.value)
    assert "暂时找不到可写的材料" in msg and "pam " not in msg and "`" not in msg
    with pytest.raises(RpcError) as e2:
        await Rpc(app, lambda c: None).call("feed.regenerate", {}, None)
    assert e2.value.code == "unavailable" and "pam " not in str(e2.value)


async def test_internal_errors_not_leaked(app, fake_llm):
    def boom(messages, role, tools):
        raise RuntimeError("upstream 502 at http://127.0.0.1:18792 run_abc123")
    fake_llm.responder = boom
    with pytest.raises(RpcError) as e:
        await Rpc(app, lambda c: None).call("feed.regenerate", {}, None)
    assert str(e.value) == "这一期没写完，稍后再试"


async def test_default_memory_query_keeps_interests_and_recent_notes(app):
    # 中文模板会占完 query_terms 的 40 个词，个人关注点不应排在模板后面。
    app.memory.append("我在做农业育种的田间记录，周五复核样本。", source="agent")
    for prompt in (DEFAULT_BRIEF, DEFAULT_BRIEF + "\n我在意的事：农业育种"):
        _, _, _, material = app.feed._context_prep(prompt)
        assert any(x["type"] == "memory" and "田间记录" in x["text"] for x in material)


async def test_sparse_search_keeps_personal_sources_and_respects_judge(app, fake_llm, monkeypatch):
    from pam.feeds import feed as feed_mod

    app.goals.create("复核育种样本")
    app.memory.append("周五提交育种试验记录。", source="agent")
    app.session_store.add_message("main", "user", "帮我整理桌上的文件")
    captured = {}
    calls = []

    async def search(cfg, query):
        calls.append(query)
        return {"results": [{"title": "公开数据更新", "url": "https://example.org/update", "snippet": "新增育种数据。"}], "xposts": []}

    def respond(messages, role, tools):
        step = step_of(messages)
        if step == "feed/plan":
            return finish(beats=[{"beat": "数据", "query": "育种数据"}, {"beat": "试验", "query": " 育种数据 "}])
        if step == "feed/write_edition":
            text = captured["write"] = messages[0]["content"]
            units = []
            for kind, title in [("web", "公开数据更新"), ("goal", "复核育种样本"), ("memory", "周五提交记录"), ("web", "无依据的延伸")]:
                cid = next(s.split("]")[0][1:] for s in text.splitlines() if s.startswith("[c") and f"({kind})" in s)
                units.append(dict(beat="育种", kicker="实验", title=title, summary=title + "的进展", points=["关注时间"],
                                  body_md=title + "。", source_ids=[cid], why_did_i_see_this="你的实验", verify_hint="", stake_type="work", act_by=""))
            return finish(title="实验进度", units=units)
        if step == "feed/judge":
            captured["judge"] = messages[0]["content"]
            return finish(reviews=[dict(index=i, verdict="keep" if i < 3 else "drop", drop_reason="" if i < 3 else "ungrounded") for i in range(4)])
        return "好的。"

    fake_llm.responder = respond
    monkeypatch.setattr(feed_mod, "web_search", search)
    app.feed.set_prompt(DEFAULT_BRIEF)
    result = await app.feed.generate()
    assert calls == ["育种数据"]
    assert DEFAULT_BRIEF in captured["judge"]
    assert result["editions"][0]["units"] == 3
    assert "写满 6 条" in captured["write"]
    assert "帮我整理桌上的文件" not in captured["write"]
    assert not any("] (chat)" in line for line in captured["write"].splitlines() if line.startswith("[c"))
    rows = app.feed.show()[0]["units"]
    assert [u["sources"][0]["type"] for u in rows] == ["web", "goal", "memory"]
    assert all(u["title"] != "无依据的延伸" for u in rows)
