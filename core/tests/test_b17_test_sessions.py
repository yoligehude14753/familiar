# B17：测试会话不进用户的旁聊列表与搜索（D-TST-02/04、G7-01），清理只删带标记的（默认 dry-run），旁聊标题去掉开头的方括号系统前缀（G7-03）。
from __future__ import annotations

from pam.chat import sidechat
from pam.chat.sessions import list_rows
from pam.chat.sidechat import purge_tagged, side_title, tagged_sessions
from test_gateway import client, connect, login  # noqa: F401  （client 是夹具）


def _side(app, title: str, text: str, origin_kind: str | None = None) -> str:
    sid = app.session_store.new_session("side", title=title, context={"origin_kind": origin_kind} if origin_kind else None)
    app.session_store.add_message(sid, "user", text)
    return sid


def test_tagged_sessions_are_not_listed_but_untagged_lookalikes_are(app):
    real = _side(app, "测试一下新耳机", "测试一下新耳机音质怎么样")  # 标题像测试，但没有标记：是用户自己的对话，照常列
    probe = _side(app, "冒烟", "回复 OK", origin_kind="probe")
    test = _side(app, "e2e", "17 乘 3", origin_kind="test")
    ids = [r["session_id"] for r in list_rows(app)]
    assert real in ids and probe not in ids and test not in ids
    every = [r["session_id"] for r in list_rows(app, hidden=True)]
    assert probe in every and test in every  # include_hidden 才看得到


def test_purge_is_dry_run_by_default_and_never_touches_untagged(app):
    real = _side(app, "测试一下新耳机", "测试一下新耳机音质怎么样")
    probe = _side(app, "冒烟", "回复 OK", origin_kind="probe")
    n0 = app.db.one("SELECT COUNT(*) AS n FROM sessions")["n"]
    rows = purge_tagged(app)
    assert [r["session_id"] for r in rows] == [probe]
    assert app.db.one("SELECT COUNT(*) AS n FROM sessions")["n"] == n0  # dry-run：一个都没删
    purge_tagged(app, apply=True)
    left = {r["session_id"] for r in app.db.all("SELECT session_id FROM sessions")}
    assert probe not in left and real in left
    assert app.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id=?", (real,))["n"] == 1  # 用户的对话一条没少
    assert tagged_sessions(app) == []


def test_origin_kind_only_accepts_known_values():
    assert sidechat.origin_kind_of("test") == "test" and sidechat.origin_kind_of("probe") == "probe"
    assert sidechat.origin_kind_of("user") is None and sidechat.origin_kind_of(None) is None and sidechat.origin_kind_of(1) is None


def test_side_title_drops_leading_bracket_tags_only():
    assert side_title("[已隐藏] 帮我看看这个") == "帮我看看这个"
    assert side_title("[图片][已隐去]这个") == "这个"
    assert side_title("我的密码是[已隐藏]，记一下") == "我的密码是[已隐藏]，记一下"  # 正文中间的不动
    assert side_title("数组 a[0] 怎么取") == "数组 a[0] 怎么取"
    assert side_title("[已隐藏]") == ""


async def test_chat_stream_origin_kind_hides_side_from_list_and_search(client, app, fake_llm):  # noqa: F811
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])

    async def call(m, p=None):
        r = await w.req(m, p, timeout=10)
        assert r["ok"], (m, r.get("error"))
        return r["result"]

    bad = await w.req("chat.stream", {"text": "你好", "side": True, "origin_kind": "nope"})
    assert bad["error"]["code"] == "bad_request"
    fake_llm.push("好")
    t = await call("chat.stream", {"text": "冒烟紫藤萝一号", "side": True, "origin_kind": "test"})
    await w.until(lambda f: f.get("event") == "delta.turn_done" and f["payload"]["session_id"] == t["session_id"])
    fake_llm.push("好")
    u = await call("chat.stream", {"text": "紫藤萝什么时候开", "side": True})
    await w.until(lambda f: f.get("event") == "delta.turn_done" and f["payload"]["session_id"] == u["session_id"])
    ids = [s["session_id"] for s in (await call("sessions.list"))["sessions"]]
    assert u["session_id"] in ids and t["session_id"] not in ids
    assert t["session_id"] in [s["session_id"] for s in (await call("sessions.list", {"include_hidden": True}))["sessions"]]
    from pam.chat.search import Search

    found = {h["session_id"] for h in Search(app, app.db, app.cfg, app.ws)._side(["紫藤萝"])}
    assert u["session_id"] in found and t["session_id"] not in found
