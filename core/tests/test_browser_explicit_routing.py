"""点名云电脑 / 浏览器：R4 起由模型自己选工具，代码不再按关键词预载浏览器组、不再追加「点名云电脑」指令、不再把模型选的 web_fetch / exec.run 改写成 browser.browse。
（旧版 smoke 444565 W4 的用例在这里：正则判点名 → 预载 + 改写。现在这些都删了。）
这里确定性地测：同样一句「用云电脑打开 X」，第一步工具表里没有被偷偷预载的 browser.browse、没有关键词触发的指令；模型要用浏览器时有显式的加载办法（tool_search 里列着 browser 组，加载后本会话一直带着）；
模型选了别的工具就执行别的工具，不改写。不调真实模型（FakeLLM），每条一个新 app。"""

from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import pytest

from conftest import schema_names, prompt_of, tool_call
from pam.base.tool_api import ToolContext

# 以前会被正则认成「点名云电脑」的说法（现在不认、也不需要认）：中英文、带不带网址、云电脑 / 云浏览器 / 浏览器 / cloud PC / remote browser
EXPLICIT = [
    "用云电脑打开淘宝",
    "用云电脑打开 https://example.com，告诉我页面标题",
    "用你的云电脑看看 https://www.jd.com 首页有什么活动",
    "在云浏览器里登录一下我的微博",
    "云电脑上登录一下淘宝",
    "云电脑里打开 bilibili 搜一下黑神话",
    "云电脑上帮我登录一下 github",
    "云电脑帮我打开淘宝",
    "云浏览器里查一下 iPhone 17 的价格",
    "帮我用浏览器查一下 iPhone 17 Pro 的价格",
    "用浏览器打开 example.com 看看标题",
    "在浏览器里打开 12306 查明天去上海的车票",
    "通过云电脑访问 https://github.com/trending",
    "开云电脑帮我填一下这个报名表 https://example.com/form",
    "让云电脑去小红书搜搜露营装备",
    "打开云浏览器，去携程看下周末杭州的酒店",
    "用远程浏览器打开 https://news.ycombinator.com",
    "拿云电脑帮我在拼多多下单一包纸巾",
    "[冒烟] 用云电脑打开 https://example.com，告诉我页面标题",
    "open example.com in your cloud browser",
    "open https://example.com in the cloud browser",
    "Use the cloud PC to open https://example.com",
    "use your cloud computer to log in to my Amazon account",
    "Using a remote browser, visit example.com",
    "use a browser to check the price of AirPods on bestbuy.com",
    "launch the cloud browser and search Google for Hangzhou weather",
    "with the cloud desktop, open twitter.com and read my notifications",
    "via a real browser, sign in to https://example.com/login",
]
# 只是在聊浏览器 / 云电脑，或普通查询
NOT_EXPLICIT = [
    "浏览器缓存怎么清",
    "推荐个浏览器",
    "浏览器历史怎么清",
    "云电脑是什么，贵不贵",
    "云电脑怎么收费的",
    "Chrome 和 Safari 哪个浏览器省电",
    "https://example.com 的标题是什么",
    "帮我查一下杭州天气",
    "clear my browser cache",
    "what is a cloud PC?",
    "which browser extension blocks ads best",
]


def test_no_explicit_cloudpc_machinery():
    from pam.browser import tools as browser_tools

    for gone in ("explicit_request", "rewrite_to_browse", "REWRITE_FROM"):
        assert not hasattr(browser_tools, gone), gone


async def _first_call(app, fake_llm, text: str) -> tuple[set[str], str, str]:
    seen: dict = {}

    def responder(messages, role, tools):
        seen.setdefault("tools", schema_names(tools or []))
        seen.setdefault("system", prompt_of(messages))
        seen.setdefault("index", next((t["function"]["description"] for t in tools or [] if t["function"]["name"] == "tool_search"), ""))
        return "好的。"

    fake_llm.responder = responder
    r = await app.agent.run_turn(text, session_id="main")
    assert r["status"] == "done"
    return seen["tools"], seen["system"], seen["index"]


@pytest.mark.parametrize("text", EXPLICIT + NOT_EXPLICIT)
async def test_same_first_step_whatever_he_says(app, fake_llm, text):
    """不管这句话点没点名云电脑：browser.browse 都不被关键词偷偷预载，也没有「他这句点名要用云电脑」的指令；
    browser 组在 tool_search 的目录里列着（一句话说明含云电脑），模型要用就自己加载。"""
    tools, system, index = await _first_call(app, fake_llm, text)
    assert "browser.browse" not in tools, sorted(tools)
    assert "他这句点名要用云电脑" not in system
    assert "- browser：" in index and "云电脑" in index


async def test_model_loads_the_browser_group_explicitly(app, fake_llm):
    """显式的「加载工具组」：模型调 tool_search{action:load, groups:[browser]}，之后本会话每步都带 browser.browse。"""
    assert "browser" not in app.tools.loaded(app, "main")
    got = await app.tools.get("tool_search", {"action": "load"}).handler(app, ToolContext("main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"groups": ["browser"]})
    assert "browser" in app.tools.loaded(app, "main") and "browser" in str(got)
    tools, _system, _index = await _first_call(app, fake_llm, "用云电脑打开 https://example.com")
    assert {"browser", "browser.browse", "browser__browse"} & tools, sorted(tools)


async def test_model_choice_is_executed_as_is_not_rewritten_to_browse(app, fake_llm):
    """点名云电脑的话，模型却选了 exec：照它选的执行（不再被改写成 browser.browse，也不会出浏览器任务卡）。"""
    fake_llm.push(tool_call("exec", action="run", command="echo chosen-by-model"), "跑完了。")
    r = await app.agent.run_turn("[探针] 用云电脑打开 https://example.com，告诉我页面标题", session_id="main")
    assert r["status"] == "done"
    assert "chosen-by-model" in " ".join(m["content"] or "" for m in app.session_store.history("main", limit=50) if m["role"] == "tool")
    assert not app.db.all("SELECT 1 FROM presentations WHERE kind='browser_task' AND session_id='main'")


async def test_model_picks_browser_by_itself_and_gets_the_task_card(app, fake_llm):
    """模型自己选 browser.browse（组没预载也行：调到没加载的组，Agent 替它加载）：出浏览器任务卡。"""
    from test_browser import FakeRuntime
    from pam.browser import get_manager

    mgr = get_manager(app)
    mgr.runtime_factory = FakeRuntime.start
    step = {"n": 0}

    def responder(messages, role, tools):
        if role != "chat":
            return {"text": '{"status": "completed", "summary": "打开了。"}'}
        step["n"] += 1
        if step["n"] == 1:
            return {"text": "", "tool_calls": [("browser", {"action": "browse", "task_id": "new", "task": "打开 https://example.com 读标题", "url": "https://example.com", "title": "看标题"})]}
        return "打开了，页面标题是 Example Domain。"

    fake_llm.responder = responder
    try:
        r = await app.agent.run_turn("用云电脑打开 https://example.com", session_id="main")
    finally:
        await mgr.shutdown()
    assert r["status"] == "done"
    assert app.db.all("SELECT data FROM presentations WHERE kind='browser_task' AND session_id='main'"), "没有浏览器任务卡"
