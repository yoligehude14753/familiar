# 测试模型跨对话工具（chat.list_sessions / chat.create_session / chat.read_messages 增强版）
from pam.base.tool_api import ALLOW_ALL, Origin

import pytest

from pam.store.db import dumps, new_id, now


@pytest.mark.asyncio
async def test_list_sessions_all(app):
    """列所有会话（含主聊天、旁聊、目标线程、点子执行、定时任务运行）"""
    from pam.session_tools import _list_sessions
    from pam.base.tool_api import ToolContext

    # 创建几个测试会话
    with app.db.write() as c:
        t = now()
        c.execute("INSERT INTO sessions (session_id, kind, title, created_at, updated_at, archived) VALUES (?, 'side', '测试旁聊', ?, ?, 0)", (new_id("side"), t, t))
        c.execute("INSERT INTO sessions (session_id, kind, title, created_at, updated_at, archived) VALUES (?, 'goal', '测试目标', ?, ?, 0)", (new_id("goal"), t, t))
        c.execute("INSERT INTO sessions (session_id, kind, title, created_at, updated_at, archived) VALUES (?, 'idea', '测试点子', ?, ?, 0)", (new_id("idea"), t, t))
        c.execute("INSERT INTO sessions (session_id, kind, title, created_at, updated_at, archived) VALUES (?, 'task', '测试任务', ?, ?, 0)", (new_id("task"), t, t))

    ctx = ToolContext(session_id="main", audience="chat", goal_id=None, turn_id=new_id("turn"), origin=Origin.CHAT, allow=ALLOW_ALL)
    result = await _list_sessions(app, ctx, {})

    assert "sessions" in result
    assert len(result["sessions"]) >= 5
    assert result["total"] >= 5

    # 检查返回的字段
    for session in result["sessions"]:
        assert "session_id" in session
        assert "kind" in session
        assert "title" in session
        assert "snippet" in session
        assert "updated_at" in session
        assert "unread_count" in session


@pytest.mark.asyncio
async def test_list_sessions_kind_filter(app):
    """按 kind 过滤会话"""
    from pam.session_tools import _list_sessions
    from pam.base.tool_api import ToolContext

    with app.db.write() as c:
        t = now()
        c.execute("INSERT INTO sessions (session_id, kind, title, created_at, updated_at, archived) VALUES (?, 'side', '旁聊1', ?, ?, 0)", (new_id("side"), t, t))
        c.execute("INSERT INTO sessions (session_id, kind, title, created_at, updated_at, archived) VALUES (?, 'side', '旁聊2', ?, ?, 0)", (new_id("side"), t, t))
        c.execute("INSERT INTO sessions (session_id, kind, title, created_at, updated_at, archived) VALUES (?, 'goal', '目标', ?, ?, 0)", (new_id("goal"), t, t))

    ctx = ToolContext(session_id="main", audience="chat", goal_id=None, turn_id=new_id("turn"), origin=Origin.CHAT, allow=ALLOW_ALL)

    # 只列旁聊
    result = await _list_sessions(app, ctx, {"kind": "side"})
    assert all(s["kind"] == "side" for s in result["sessions"])
    assert result["total"] >= 2

    # 只列主聊天
    result = await _list_sessions(app, ctx, {"kind": "main"})
    assert all(s["session_id"] == "main" for s in result["sessions"])


@pytest.mark.asyncio
async def test_list_sessions_query_filter(app):
    """按关键词过滤会话"""
    from pam.session_tools import _list_sessions
    from pam.base.tool_api import ToolContext

    with app.db.write() as c:
        t = now()
        sid_coffee = new_id("side")
        sid_tea = new_id("side")
        c.execute("INSERT INTO sessions (session_id, kind, title, created_at, updated_at, archived) VALUES (?, 'side', '关于咖啡的对话', ?, ?, 0)", (sid_coffee, t, t))
        c.execute("INSERT INTO sessions (session_id, kind, title, created_at, updated_at, archived) VALUES (?, 'side', '关于茶的对话', ?, ?, 0)", (sid_tea, t, t))
        # 添加消息
        c.execute("INSERT INTO messages (message_id, session_id, role, content, created_at) VALUES (?, ?, 'user', '我喜欢喝咖啡', ?)", (new_id("msg"), sid_coffee, t))
        c.execute("INSERT INTO messages (message_id, session_id, role, content, created_at) VALUES (?, ?, 'user', '绿茶很好', ?)", (new_id("msg"), sid_tea, t))

    ctx = ToolContext(session_id="main", audience="chat", goal_id=None, turn_id=new_id("turn"), origin=Origin.CHAT, allow=ALLOW_ALL)

    # 搜索"咖啡"
    result = await _list_sessions(app, ctx, {"query": "咖啡"})
    assert result["total"] >= 1
    assert any("咖啡" in s["title"] for s in result["sessions"])

    # 搜索"茶"
    result = await _list_sessions(app, ctx, {"query": "茶"})
    assert result["total"] >= 1
    assert any("茶" in s["title"] for s in result["sessions"])


@pytest.mark.asyncio
async def test_list_sessions_pagination(app):
    """分页功能"""
    from pam.session_tools import _list_sessions
    from pam.base.tool_api import ToolContext

    # 创建10个会话
    with app.db.write() as c:
        t = now()
        for i in range(10):
            c.execute("INSERT INTO sessions (session_id, kind, title, created_at, updated_at, archived) VALUES (?, 'side', ?, ?, ?, 0)", (new_id("side"), f"会话{i}", t, t))

    ctx = ToolContext(session_id="main", audience="chat", goal_id=None, turn_id=new_id("turn"), origin=Origin.CHAT, allow=ALLOW_ALL)

    # 第一页
    result1 = await _list_sessions(app, ctx, {"limit": 5, "offset": 0})
    assert len(result1["sessions"]) == 5
    assert result1["total"] >= 10

    # 第二页
    result2 = await _list_sessions(app, ctx, {"limit": 5, "offset": 5})
    assert len(result2["sessions"]) == 5

    # 确保两页不重复
    ids1 = {s["session_id"] for s in result1["sessions"]}
    ids2 = {s["session_id"] for s in result2["sessions"]}
    assert ids1.isdisjoint(ids2)


@pytest.mark.asyncio
async def test_create_session_new_side(app):
    """新建旁聊"""
    from pam.session_tools import _create_session
    from pam.base.tool_api import ToolContext

    ctx = ToolContext(session_id="main", audience="chat", goal_id=None, turn_id=new_id("turn"), origin=Origin.CHAT, allow=ALLOW_ALL)

    # 创建带标题的旁聊
    result = await _create_session(app, ctx, {"title": "新旁聊测试", "kind": "side"})

    assert "session_id" in result
    assert result["kind"] == "side"
    assert result["title"] == "新旁聊测试"
    assert result["session_id"].startswith("side_")

    # 验证数据库
    row = app.db.one("SELECT * FROM sessions WHERE session_id=?", (result["session_id"],))
    assert row is not None
    assert row["title"] == "新旁聊测试"
    assert row["kind"] == "side"


@pytest.mark.asyncio
async def test_create_session_fork(app):
    """从消息分叉新会话"""
    from pam.session_tools import _create_session
    from pam.base.tool_api import ToolContext

    # 创建原始会话和消息
    with app.db.write() as c:
        t = now()
        msg_id = new_id("msg")
        c.execute("INSERT INTO messages (message_id, session_id, role, content, created_at) VALUES (?, 'main', 'user', '测试消息', ?)", (msg_id, t))

    ctx = ToolContext(session_id="main", audience="chat", goal_id=None, turn_id=new_id("turn"), origin=Origin.CHAT, allow=ALLOW_ALL)

    # 从消息分叉
    result = await _create_session(app, ctx, {"forked_from_message": msg_id, "title": "分叉测试"})

    assert "session_id" in result
    assert result["kind"] == "side"
    assert result["title"] == "分叉测试"

    # 验证分叉关系
    row = app.db.one("SELECT context FROM sessions WHERE session_id=?", (result["session_id"],))
    import json
    ctx_obj = json.loads(row["context"] or "{}")
    assert "forked_from" in ctx_obj
    assert ctx_obj["forked_from"]["session_id"] == "main"


@pytest.mark.asyncio
async def test_read_messages_single_session(app):
    """单会话模式（原有行为）"""
    from pam.session_tools import _read_messages_enhanced
    from pam.base.tool_api import ToolContext

    # 创建会话和消息
    with app.db.write() as c:
        t = now()
        c.execute("INSERT INTO messages (message_id, session_id, role, content, created_at) VALUES (?, 'main', 'user', '你好', ?)", (new_id("msg"), t))
        c.execute("INSERT INTO messages (message_id, session_id, role, content, created_at) VALUES (?, 'main', 'assistant', '你好！有什么可以帮助你的？', ?)", (new_id("msg"), t))

    ctx = ToolContext(session_id="main", audience="chat", goal_id=None, turn_id=new_id("turn"), origin=Origin.CHAT, allow=ALLOW_ALL)

    result = await _read_messages_enhanced(app, ctx, {"session_id": "main"})

    assert result["session_id"] == "main"
    assert "messages" in result
    assert len(result["messages"]) >= 2
    for msg in result["messages"]:
        assert msg["session_id"] == "main"
        assert msg["role"] in ("user", "assistant")


@pytest.mark.asyncio
async def test_read_messages_cross_session(app):
    """跨会话搜索模式"""
    from pam.session_tools import _read_messages_enhanced
    from pam.base.tool_api import ToolContext

    # 创建多个会话和消息
    with app.db.write() as c:
        t = now()
        sid1 = new_id("side")
        sid2 = new_id("side")
        c.execute("INSERT INTO sessions (session_id, kind, title, created_at, updated_at, archived) VALUES (?, 'side', '会话1', ?, ?, 0)", (sid1, t, t))
        c.execute("INSERT INTO sessions (session_id, kind, title, created_at, updated_at, archived) VALUES (?, 'side', '会话2', ?, ?, 0)", (sid2, t, t))

        # 会话1: 关于咖啡
        c.execute("INSERT INTO messages (message_id, session_id, role, content, created_at) VALUES (?, ?, 'user', '我想了解咖啡豆的种类', ?)", (new_id("msg"), sid1, t))
        c.execute("INSERT INTO messages (message_id, session_id, role, content, created_at) VALUES (?, ?, 'assistant', '咖啡豆主要有阿拉比卡和罗布斯塔两大类', ?)", (new_id("msg"), sid1, t))

        # 会话2: 关于茶
        c.execute("INSERT INTO messages (message_id, session_id, role, content, created_at) VALUES (?, ?, 'user', '绿茶和红茶的区别', ?)", (new_id("msg"), sid2, t))
        c.execute("INSERT INTO messages (message_id, session_id, role, content, created_at) VALUES (?, ?, 'assistant', '绿茶是不发酵茶，红茶是全发酵茶', ?)", (new_id("msg"), sid2, t))

    # 确保 FTS 索引更新
    app.db.conn.commit()

    ctx = ToolContext(session_id="main", audience="chat", goal_id=None, turn_id=new_id("turn"), origin=Origin.CHAT, allow=ALLOW_ALL)

    # 跨会话搜索"咖啡"
    result = await _read_messages_enhanced(app, ctx, {"query": "咖啡"})

    assert "messages" in result
    assert "session_count" in result
    assert result["query"] == "咖啡"
    assert result["session_count"] >= 1

    # 至少有一条消息来自包含"咖啡"的会话
    assert any("咖啡" in msg["content"] for msg in result["messages"])

    # 每条消息都有 session_id 和 session_title
    for msg in result["messages"]:
        assert "session_id" in msg
        assert "session_title" in msg
        assert "role" in msg
        assert "content" in msg


@pytest.mark.asyncio
async def test_cross_session_data_sharing_e2e(app):
    """端到端测试：会话 A 写入 → 会话 B 检索到 → 会话 B 引用"""
    from pam.session_tools import _create_session, _read_messages_enhanced
    from pam.base.tool_api import ToolContext

    # 会话 A：写入关于项目的讨论
    with app.db.write() as c:
        t = now()
        sid_a = new_id("side")
        c.execute("INSERT INTO sessions (session_id, kind, title, created_at, updated_at, archived) VALUES (?, 'side', '项目讨论', ?, ?, 0)", (sid_a, t, t))
        c.execute("INSERT INTO messages (message_id, session_id, role, content, created_at) VALUES (?, ?, 'user', '我们项目的 API 端点是 /api/v1/users', ?)", (new_id("msg"), sid_a, t))
        c.execute("INSERT INTO messages (message_id, session_id, role, content, created_at) VALUES (?, ?, 'assistant', '好的，我记下了。API 端点 /api/v1/users 用于用户管理。', ?)", (new_id("msg"), sid_a, t))


    # 会话 A 记下结论（走 pam.memory_note 的真实写入路径：memory_claims 表，没有 claims 表）
    assert (await app.memory.note("项目的 API 端点是 /api/v1/users，用于用户管理", kind="fact", explicit=True))["ok"]

    # 会话 B：检索"API 端点"
    ctx_b = ToolContext(session_id="main", audience="chat", goal_id=None, turn_id=new_id("turn"), origin=Origin.CHAT, allow=ALLOW_ALL)
    result = await _read_messages_enhanced(app, ctx_b, {"query": "API 端点"})

    # 验证检索到了会话 A 的消息
    assert result["session_count"] >= 1
    assert any("API" in msg["content"] and msg["session_id"] == sid_a for msg in result["messages"])

    # 会话 B 可以引用会话 A 的结论
    found_message = next((msg for msg in result["messages"] if "API" in msg["content"] and msg["session_id"] == sid_a), None)
    assert found_message is not None
    assert found_message["session_title"] == "项目讨论"

    # 验证记忆也能被搜到（通过 pam.memory_search）
    from pam.tools.memory import memory_search as _memory_search
    memory_result = await _memory_search(app, ctx_b, {"queries": ["API 端点", "api endpoint"]})
    assert len(memory_result["hits"]) > 0  # _memory_search 返回 {"hits": [...]}
    # 至少有一个结果是会话 A 记下的结论
    assert any("API" in r["text"] or "api" in r["text"].lower() for r in memory_result["hits"])


@pytest.mark.asyncio
async def test_create_session_invalid_kind(app):
    """测试无效的 kind 参数"""
    from pam.session_tools import _create_session
    from pam.base.tool_api import ToolContext

    ctx = ToolContext(session_id="main", audience="chat", goal_id=None, turn_id=new_id("turn"), origin=Origin.CHAT, allow=ALLOW_ALL)

    result = await _create_session(app, ctx, {"kind": "invalid"})
    assert "error" in result
    assert "只能是" in result["error"]


@pytest.mark.asyncio
async def test_create_session_nonexistent_message(app):
    """测试从不存在的消息分叉"""
    from pam.session_tools import _create_session
    from pam.base.tool_api import ToolContext

    ctx = ToolContext(session_id="main", audience="chat", goal_id=None, turn_id=new_id("turn"), origin=Origin.CHAT, allow=ALLOW_ALL)

    result = await _create_session(app, ctx, {"forked_from_message": "msg_nonexistent"})
    assert "error" in result
    assert "不存在" in result["error"]


@pytest.mark.asyncio
async def test_read_messages_cross_session_no_query(app):
    """跨会话模式缺少 query 参数"""
    from pam.session_tools import _read_messages_enhanced
    from pam.base.tool_api import ToolContext

    ctx = ToolContext(session_id="main", audience="chat", goal_id=None, turn_id=new_id("turn"), origin=Origin.CHAT, allow=ALLOW_ALL)

    # 不指定 session_id 也不指定 query
    result = await _read_messages_enhanced(app, ctx, {})
    assert "error" in result
    assert "query 必填" in result["error"]
