# 0.3.9.1：同一天两期晚报（15:05 补跑、19:01 定时）出了两张标题一字不差的卡——第二期搜索全失败，退回记忆当材料，模型照着上一期重写了同题。
# 生成端：和给模型看的那份「最近已写过的标题」一模一样的（去空白标点、不分大小写）不再入库，同一期里重复的也只留一张。
# 不按天数：同一件事有没有新进展、要不要再写由选题和写作判断（HARD-RULES D-02）。
import pytest

from conftest import finish, step_of
from pam.feeds.feed import FeedUnavailable, title_key

DUP = "AI 生成的测试代码可能掩盖真实缺陷，覆盖率有误导"  # 在标题上限内（policies/feed.toml [card] title_max_chars），入库不会被收短


def _responder(titles: list[str]):
    def r(messages, role, tools):
        st = step_of(messages)
        if st == "feed/plan":
            return finish(beats=[{"beat": "AI", "query": "AI 测试 本周"}])
        if st == "feed/write_edition":
            cid = next(t.split("]")[0][1:] for t in messages[0]["content"].split("\n") if t.startswith("[c"))
            return finish(title="晚报", units=[{"beat": "AI", "kicker": "测试", "title": t, "body_md": f"{t} 的正文。", "source_ids": [cid],
                                               "why_did_i_see_this": "你关注测试", "verify_hint": "", "stake_type": "work", "act_by": "", "category": "ai"} for t in titles])
        if st == "feed/judge":
            return finish(reviews=[{"index": i, "grounded": True, "fresh": True, "verdict": "keep", "fix": ""} for i in range(len(titles))])
        return "好的。"
    return r


def test_title_key_ignores_spacing_punct_case():
    assert title_key(DUP) == title_key("AI生成的测试代码可能掩盖真实缺陷 覆盖率有误导。")
    assert title_key("OpenAI Ships GPT") == title_key("openai ships gpt!")
    assert title_key("应用安全成为趋势") != title_key(DUP)
    assert title_key(None) == ""


@pytest.mark.cfg(modules={"feed": True})
async def test_second_edition_drops_titles_seen_recently(app, fake_llm):
    app.feed.set_prompt("AI 测试")
    fake_llm.responder = _responder([DUP, "应用安全成为 2026 年显著技术趋势"])
    await app.feed.generate(kind="evening")
    fake_llm.responder = _responder([DUP + "。", "轻量模型发布", "轻量模型发布"])
    r = await app.feed.generate(kind="evening")
    assert r["editions"][0]["units"] == 1
    titles = [u["title"] for u in app.db.all("SELECT title FROM units ORDER BY created_at, position")]
    assert titles.count(DUP) == 1 and titles.count("轻量模型发布") == 1 and len(titles) == 3


@pytest.mark.cfg(modules={"feed": True})
async def test_dedupe_only_against_the_titles_the_model_saw(app, fake_llm, monkeypatch):
    app.feed.set_prompt("AI 测试")
    fake_llm.responder = _responder([DUP])
    await app.feed.generate(kind="morning")
    with app.db.write() as c:
        c.execute("UPDATE units SET created_at=created_at-4*86400")  # 四天前写的：还在最近标题里，一模一样的照样不入库
    with pytest.raises(FeedUnavailable):  # 整期都是写过的：不出空的一期
        await app.feed.generate(kind="evening")
    assert app.db.one("SELECT COUNT(*) AS n FROM units WHERE title=?", (DUP,))["n"] == 1
    fake_llm.responder = _responder(["轻量模型发布"])
    await app.feed.generate(kind="evening")
    monkeypatch.setattr("pam.feeds.feed.RECENT_TITLES", 1)  # 那份标题里已经没有它了：模型没被告知写过，程序也不拦
    seen = []
    inner = _responder([DUP])

    def r(messages, role, tools):
        if step_of(messages) == "feed/plan":
            seen.append(messages[0]["content"])
        return inner(messages, role, tools)
    fake_llm.responder = r
    await app.feed.generate(kind="evening")
    assert app.db.one("SELECT COUNT(*) AS n FROM units WHERE title=?", (DUP,))["n"] == 2
    assert "- 轻量模型发布" in seen[0] and DUP not in seen[0]
