# browser 工具（browse / windows / close / profiles，target cloud / phone）：档案增删与 in_use_by、删默认 / 删在用被拒、删除要审批、
# 旧名 browser.browse / browser.windows 别名可调用、没有手机节点时 target=phone 报错；PhoneRuntime 用假 app.nodes 核对下发的命令和参数。
# 用法：pytest tests/test_browser_tool.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import base64
import json

import pytest

from conftest import tool_call
from test_browser import FakeRuntime, worker_of
from pam.mesh import nodes
from pam.jobs import bg
from pam.browser import get_manager
from pam.browser.phone import PhoneRuntime
from pam.browser.runtime import ActionRefused
from pam.base.tool_api import ToolContext

JPEG = b"\xff\xd8\xff\xe0fake-jpeg"


class TabbedRuntime(FakeRuntime):
    """FakeRuntime 加 tab_list 和关 tab（windows 列 tabs、close 只关一个 tab）。"""

    def __init__(self, task_id, root, state):
        super().__init__(task_id, root, state)
        self.state = state
        self.tabs["t2"] = self.tabs["t1"]

    async def tab_list(self):
        return [{"tab": t, "title": "购物车", "url": "https://shop.example/cart", "active": t == self.active} for t in self.tabs]

    async def tabs_op(self, a):
        if a.get("kind") == "close":
            if a.get("tab") not in self.tabs:
                raise ActionRefused("unknown_tab", f"没有 tab {a.get('tab')}")
            self.tabs.pop(a["tab"])
            return {"closed": a["tab"], "tabs": await self.tab_list()}
        return {"tabs": await self.tab_list()}


@pytest.fixture
async def mgr(app, fake_llm):
    m = get_manager(app)
    m.runtime_factory = TabbedRuntime.start

    def responder(messages, role, tools):  # 浏览器 agent 一上来就交差
        if worker_of(tools):
            return tool_call("browser__report", status="completed", summary="看过了")
        return "好"

    fake_llm.responder = responder
    yield m
    await m.shutdown()


def tool(app, n="browser"):
    t = app.tools.get(n)
    assert t is not None, n
    return t


async def call(app, a, n="browser"):
    actual = n
    t = app.tools.get(actual, a) if hasattr(app.tools, "resolve") else tool(app, n)
    return await t.handler(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), a)


async def browse(app, mgr, **kw):
    out = await call(app, {"action": "browse", "task_id": "new", "task": "看一下 https://shop.example/cart", **kw})
    assert out.get("accepted"), out
    await asyncio.wait_for(mgr.entries[out["task_id"]].run, 10)
    return out["task_id"]


# ---------- 注册 ----------
def test_browser_tool_registered(app):
    t = tool(app)
    assert t.audiences == frozenset({"chat", "side", "worker", "delivery"})
    props = json.dumps(t.parameters, ensure_ascii=False)
    for k in ("browse", "windows", "close", "profiles", "profile", "target", "device_id", "answer_to", "account_hint"):
        assert k in props
    sub = {x.name for x in app.tools.for_audience("subagent", depth=1)}
    assert "browser" not in sub and "browser.browse" not in sub
    if t.approval_fn:  # 临时模式：整个工具按动作现算审批；S1 接口在时审批挂在 profiles 动作上
        assert t.approval_fn(app, {"action": "profiles", "op": "delete", "profile": "work"}) == "ask"
        assert t.approval_fn(app, {"action": "profiles", "op": "create", "profile": "work"}) == "never"
        assert t.approval_fn(app, {"action": "browse", "task_id": "new", "task": "x"}) == "never"


async def test_required_params(app, mgr):
    out = await call(app, {"action": "browse", "task_id": "new"})
    assert "error" in out and "task" in out["error"]
    out = await call(app, {"action": "close"})
    assert "error" in out


# ---------- browse / windows / close ----------
async def test_browse_windows_close(app, mgr):
    mgr.interactive = True  # 任务结束后窗口保留，才能列 tabs、关 tab
    tid = await browse(app, mgr, title="看购物车")
    e = mgr.entries[tid]
    assert e.target == "cloud" and e.profile == "default" and e.runtime.state == mgr.profile_path("default")
    w = await call(app, {"action": "windows"})
    win = next(x for x in w["windows"] if x["task_id"] == tid)
    assert win["target"] == "cloud" and win["profile"] == "default" and {t["tab"] for t in win["tabs"]} == {"t1", "t2"}
    assert win["control_owner"] == "agent" and w["profiles"][0]["name"] == "default"
    # 已有窗口不能换档案 / target
    out = await call(app, {"action": "browse", "task_id": tid, "task": "继续", "profile": "default", "target": "phone"})
    assert "error" in out and "new" in out["error"]
    # 只关一个 tab
    out = await call(app, {"action": "close", "task_id": tid, "tab": "t2"})
    assert out["closed"] == "t2" and [t["tab"] for t in out["tabs"]] == ["t1"] and e.task.alive
    out = await call(app, {"action": "close", "task_id": tid, "tab": "t9"})
    assert out["error"] == "unknown_tab"
    # 关整个窗口
    out = await call(app, {"action": "close", "task_id": tid})
    assert out["stopped_task_ids"] == [tid] and not e.task.alive and e.runtime is None
    assert "error" in await call(app, {"action": "close", "task_id": "browser-task:00000000-0000-0000-0000-00000000dead"})


async def test_old_names_still_callable(app, mgr):
    out = await tool(app, "browser.browse").handler(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"task_id": "new", "task": "看一下购物车"})
    assert out.get("accepted") and out["task_id"].startswith("browser-task:")
    await asyncio.wait_for(mgr.entries[out["task_id"]].run, 10)
    w = await tool(app, "browser.windows").handler(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "list"})
    assert out["task_id"] in [x["task_id"] for x in w["windows"]] and "profiles" in w
    closed = await tool(app, "browser.windows").handler(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "close", "task_id": out["task_id"]})
    assert closed["stopped_task_ids"] == [out["task_id"]]


# ---------- profiles ----------
async def test_profiles_create_list_delete(app, mgr):
    out = await call(app, {"action": "profiles", "op": "list"})
    assert [p["name"] for p in out["profiles"]] == ["default"] and out["profiles"][0]["is_default"]
    assert "error" in await call(app, {"action": "profiles", "op": "create", "profile": "Bad Name"})
    assert "error" in await call(app, {"action": "profiles", "op": "create"})
    out = await call(app, {"action": "profiles", "op": "create", "profile": "work"})
    assert out["created"] == "work" and mgr.profile_path("work").is_file()
    assert "error" in await call(app, {"action": "profiles", "op": "create", "profile": "work"})  # 重名
    assert "error" in await call(app, {"action": "profiles", "op": "create", "profile": "default"})
    # 不存在的档案不能用来开窗口
    out = await call(app, {"action": "browse", "task_id": "new", "task": "x", "profile": "nope"})
    assert "error" in out and "nope" in out["error"]
    # 用 work 开窗口：in_use_by 带上它，运行时读写的是 work 的 storage_state
    tid = await browse(app, mgr, profile="work")
    assert mgr.entries[tid].profile == "work"
    lst = {p["name"]: p for p in (await call(app, {"action": "profiles", "op": "list"}))["profiles"]}
    assert lst["work"]["in_use_by"] == [tid] and lst["default"]["in_use_by"] == [] and not lst["work"]["is_default"]
    # 删默认被拒、删正在用的被拒
    out = await call(app, {"action": "profiles", "op": "delete", "profile": "default"})
    assert "error" in out and "default" in out["error"]
    out = await call(app, {"action": "profiles", "op": "delete", "profile": "work"})
    assert "error" in out and tid in out["error"] and mgr.profile_path("work").is_file()
    # 关掉窗口后可以删
    await call(app, {"action": "close", "task_id": tid})
    out = await call(app, {"action": "profiles", "op": "delete", "profile": "work"})
    assert out["deleted"] == "work" and not mgr.profile_path("work").exists()
    assert "error" in await call(app, {"action": "profiles", "op": "delete", "profile": "work"})


# ---------- target=phone（manager 侧） ----------
async def test_phone_target_without_node(app, mgr):
    n = len(mgr.entries)
    out = await call(app, {"action": "browse", "task_id": "new", "task": "在手机上看", "target": "phone"})
    assert "error" in out and "没有可用的手机" in out["error"] and len(mgr.entries) == n
    out = await call(app, {"action": "browse", "task_id": "new", "task": "x", "target": "tv"})
    assert "error" in out


class FakePhoneRuntime(TabbedRuntime):
    seen: list = []

    @classmethod
    async def start(cls, task_id, root, *, app, node_id, profile):
        cls.seen.append({"node_id": node_id, "profile": profile})
        rt = cls(task_id, root, None)
        rt.node_id = node_id
        return rt


async def test_phone_target_with_node(app, mgr):
    async def send(frame):  # 节点连接：browse 不经过这里（phone_factory 被替换）
        pass

    app.nodes.register("phone-1", "我的手机", "android", [{"name": "browser.open"}, {"name": "browser.act"}])
    app.nodes.attach("phone-1", send)
    app.nodes.register("phone-2", "旧手机", "android", [{"name": "notify"}])  # 没有 browser.open：不选
    app.nodes.attach("phone-2", send)
    mgr.phone_factory = FakePhoneRuntime.start
    mgr.interactive = True
    FakePhoneRuntime.seen = []
    assert nodes.pick(app, platforms=("android",), need_cmds={"android": ("browser.open",)}).node_id == "phone-1"
    out = await call(app, {"action": "browse", "task_id": "new", "task": "x", "target": "phone", "device_id": "phone-2"})
    assert "error" in out and "phone-2" in out["error"]
    tid = await browse(app, mgr, target="phone")
    e = mgr.entries[tid]
    assert e.target == "phone" and e.device_id == "phone-1" and FakePhoneRuntime.seen == [{"node_id": "phone-1", "profile": "default"}]
    rec = mgr.record(e)
    assert rec["target"] == "phone" and rec["takeover_allowed"] is False and rec["vnc_available"] is False
    att = mgr.attach(tid)
    assert att["available"] is False and "手机" in att["reason"]
    s = next(x for x in mgr.sessions() if x["browser_task_id"] == tid)
    assert s["target"] == "phone" and s["profile"] == "default"
    w = await call(app, {"action": "windows"})
    assert next(x for x in w["windows"] if x["task_id"] == tid)["device_id"] == "phone-1"


# ---------- PhoneRuntime（假节点） ----------
class FakeNodes:
    """invoke 记下每次调用，按命令 / op 回结果；fail 里的 op 回 ok:false。"""

    def __init__(self, fail=None):
        self.calls = []
        self.fail = fail or {}
        self.tabs = ["t1"]

    async def invoke(self, node_id, command, params):
        self.calls.append((node_id, command, dict(params)))
        if command == "browser.open":
            if params.get("session"):
                self.tabs.append(f"t{len(self.tabs) + 1}")
            return {"ok": True, "result": {"session": "s1", "tab": self.tabs[-1], "url": params.get("url") or "", "title": ""}}
        if command == "browser.status":
            return {"ok": True, "result": {"sessions": [{"session": "s1", "profile": "default", "active_tab": self.tabs[-1],
                                                         "tabs": [{"tab": t, "url": "https://m.example/", "title": "手机页", "active": t == self.tabs[-1]}
                                                                  for t in self.tabs]}]}}
        if command == "browser.close":
            if params.get("tab"):
                self.tabs.remove(params["tab"])
                return {"ok": True, "result": {"closed": [params["tab"]]}}
            return {"ok": True, "result": {"closed": list(self.tabs)}}
        op = params.get("op")
        if op in self.fail:
            return {"ok": True, "result": {"ok": False, "reason": self.fail[op], "detail": "被弹窗挡住了"}}
        base = {"ok": True, "url": "https://m.example/", "title": "手机页", "tab": params.get("tab")}
        if op == "observe":
            return {"ok": True, "result": {**base, "content": '- button "下单" [ref=e3]'} if params.get("mode") == "auto"
                    else {**base, "element": {"text": "下单"}}}
        if op == "read":
            return {"ok": True, "result": {**base, "text": "正文"}}
        if op == "capture":
            return {"ok": True, "result": {**base, "image_b64": base64.b64encode(JPEG).decode(), "width": 1080, "height": 2400}}
        return {"ok": True, "result": base}


class FakeApp:
    def __init__(self, nodes):
        self.nodes = nodes


def ops(nodes):
    return [p["op"] for _, c, p in nodes.calls if c == "browser.act"]


async def test_phone_runtime_view_and_act(tmp_path):
    nodes = FakeNodes()
    rt = await PhoneRuntime.start("browser-task:x", tmp_path, app=FakeApp(nodes), node_id="ph1", profile="work")
    assert nodes.calls[0] == ("ph1", "browser.open", {"profile": "work"}) and rt.session == "s1" and rt.active == "t1"
    assert rt.vnc_ws_port is None and rt.display is None and rt.downloads == []
    v = await rt.view()
    assert v["content"] == '- button "下单" [ref=e3]' and v["url"] == "https://m.example/" and v["tab"] == "t1"
    shot = v["screenshot"]
    assert shot["action_id"] == "act_0001" and shot["width"] == 1080 and shot["height"] == 2400
    assert (tmp_path / "screens" / "act_0001.jpg").read_bytes() == JPEG
    assert ops(nodes) == ["observe", "capture"]
    assert nodes.calls[1][2] == {"session": "s1", "tab": "t1", "op": "observe", "mode": "auto"}
    v = await rt.view(mode="text", query="正文")
    assert v["text"] == "正文" and nodes.calls[-2][2]["op"] == "read" and nodes.calls[-2][2]["query"] == "正文"
    v = await rt.view(mode="element", ref="e3", fields=["text"])
    assert v["element"] == {"text": "下单"} and nodes.calls[-2][2]["ref"] == "e3"
    with pytest.raises(ActionRefused) as ex:
        await rt.view(mode="element")
    assert ex.value.reason == "needs_reference"
    assert rt.page("t1").url == "https://m.example/"

    nodes.calls.clear()
    out = await rt.act({"tab": "t1", "intent": "下单", "actions": [
        {"kind": "navigate", "url": "https://m.example/p"}, {"kind": "click", "ref": "e3", "count": 2},
        {"kind": "fill", "look": "“搜索”", "text": "耳机", "mode": "append"}, {"kind": "back"},
        {"kind": "press", "key": "Enter", "modifiers": ["Shift"]}, {"kind": "scroll", "direction": "down", "pages": 2},
        {"kind": "wait", "text": "完成", "timeout_ms": 3000}]})
    assert [r["status"] for r in out["results"]] == ["done"] * 7
    acts = [p for _, c, p in nodes.calls if c == "browser.act"]
    assert [p["op"] for p in acts] == ["navigate", "click", "fill", "history", "press", "scroll", "wait", "observe", "capture"]
    assert acts[0] == {"session": "s1", "tab": "t1", "op": "navigate", "url": "https://m.example/p"}
    assert acts[1]["ref"] == "e3" and acts[1]["count"] == 2
    assert acts[2] == {"session": "s1", "tab": "t1", "op": "fill", "look": "“搜索”", "mode": "append", "text": "耳机"}
    assert acts[3]["direction"] == "back" and acts[4]["modifiers"] == ["Shift"] and acts[5]["pages"] == 2
    assert acts[6]["condition"] == "visible" and acts[6]["text"] == "完成"
    assert out["view"]["screenshot"]["action_id"] == "act_0004"


async def test_phone_runtime_unsupported_and_refused(tmp_path):
    nodes = FakeNodes(fail={"click": "covered"})
    rt = await PhoneRuntime.start("browser-task:y", tmp_path, app=FakeApp(nodes), node_id="ph1")
    for kind in ("drag", "set_checked", "hold", "mouse_down", "mouse_move", "mouse_up", "program"):
        nodes.calls.clear()
        out = await rt.act({"tab": "t1", "actions": [{"kind": kind, "look": "x"}, {"kind": "reload"}]})
        assert out["results"] == [{"index": 0, "kind": kind, "status": "refused", "reason": "unsupported", "detail": f"手机浏览器不支持 {kind}"}]
        assert "reload" not in ops(nodes)  # 第一步拒绝就停
    out = await rt.act({"tab": "t1", "actions": [{"kind": "navigate", "url": "file:///etc/passwd"}]})
    assert out["results"][0]["reason"] == "bad_url"
    nodes.calls.clear()
    out = await rt.act({"tab": "t1", "actions": [{"kind": "reload"}, {"kind": "click", "ref": "e3"}, {"kind": "hover", "ref": "e3"}]})
    assert [r["status"] for r in out["results"]] == ["done", "refused"]
    assert out["results"][1]["reason"] == "covered" and out["results"][1]["detail"] == "被弹窗挡住了"
    assert ops(nodes)[:2] == ["reload", "click"] and "hover" not in ops(nodes)
    with pytest.raises(ActionRefused) as ex:
        await rt._op("click", ref="e3")  # 节点 ok:false -> ActionRefused(reason, detail)
    assert ex.value.reason == "covered"
    with pytest.raises(ActionRefused) as ex:
        await rt.files({"kind": "upload", "tab": "t1"}, {})
    assert ex.value.reason == "unsupported"
    with pytest.raises(ActionRefused):
        rt.page("t9")
    assert await rt.save_state(tmp_path / "x.json") is None and not (tmp_path / "x.json").exists()


async def test_phone_runtime_tabs(tmp_path):
    nodes = FakeNodes()
    rt = await PhoneRuntime.start("browser-task:z", tmp_path, app=FakeApp(nodes), node_id="ph1")
    out = await rt.tabs_op({"kind": "list"})
    assert out["tabs"] == [{"tab": "t1", "title": "手机页", "url": "https://m.example/", "active": True}]
    nodes.calls.clear()
    out = await rt.tabs_op({"kind": "open", "url": "https://m.example/b"})
    assert out["opened"] == "t2" and nodes.calls[0] == ("ph1", "browser.open", {"session": "s1", "profile": "default", "url": "https://m.example/b"})
    assert [t["tab"] for t in out["tabs"]] == ["t1", "t2"] and out["view"]["tab"] == "t2" and rt.active == "t2"
    with pytest.raises(ActionRefused) as ex:
        await rt.tabs_op({"kind": "open", "url": "javascript:alert(1)"})
    assert ex.value.reason == "bad_url"
    nodes.calls.clear()
    out = await rt.tabs_op({"kind": "select", "tab": "t1"})
    assert rt.active == "t1" and nodes.calls[0][2] == {"session": "s1", "tab": "t1", "op": "info"}
    nodes.calls.clear()
    out = await rt.tabs_op({"kind": "close", "tab": "t2"})
    assert out["closed"] == "t2" and nodes.calls[0] == ("ph1", "browser.close", {"session": "s1", "tab": "t2"})
    assert [t["tab"] for t in out["tabs"]] == ["t1"] and rt.active == "t1"
    nodes.calls.clear()
    await rt.close()
    assert nodes.calls == [("ph1", "browser.close", {"session": "s1"})] and rt.session is None


async def test_phone_text_survives_unavailable_capture(tmp_path):
    nodes = FakeNodes(fail={"capture": "not_visible"})
    rt = await PhoneRuntime.start("browser-task:hidden", tmp_path, app=FakeApp(nodes), node_id="ph1")
    view = await rt.view(mode="text")
    assert view["text"] == "正文" and "screenshot" not in view
    assert view["screenshot_unavailable"]["reason"] == "not_visible"


# ---------- 旁聊结果交回后关窗口；归档 / 删除会话时关掉它开的窗口 ----------
async def _browse_in(app, mgr, sid):
    t = app.tools.get("browser", {"action": "browse"})
    out = await t.handler(app, ToolContext(session_id=sid, audience="side", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "browse", "task_id": "new", "task": "看一下 https://ifconfig.me/ip"})
    assert out.get("accepted"), out
    await asyncio.wait_for(mgr.entries[out["task_id"]].run, 10)
    return out["task_id"]


async def test_handoff_turn_can_close_only_own_windows(app, mgr):
    mgr.interactive = True
    side, other = app.session_store.new_session("side", title="旁聊"), app.session_store.new_session("side", title="另一个旁聊")
    tid = await _browse_in(app, mgr, side)
    names = app.tools.display_names("delivery")  # 结果交回的隐藏回合（proactive_delivery 布局）
    assert {"browser.close", "browser.windows", "browser.browse"} <= names and "browser.profiles" not in names
    close, browse = app.tools.get("browser.close"), app.tools.get("browser.browse")
    # 交回回合能让本会话已有的窗口接着做（查到一半步数用完的），不能开新窗口，也不能动别的会话的窗口
    out = await browse.handler(app, ToolContext(session_id=side, audience="delivery", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "browse", "task_id": "new", "task": "再查一遍"})
    assert "已有的浏览器窗口" in out["error"]
    out = await browse.handler(app, ToolContext(session_id=other, audience="delivery", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "browse", "task_id": tid, "task": "接着查回程"})
    assert "已有的浏览器窗口" in out["error"]
    out = await browse.handler(app, ToolContext(session_id=side, audience="delivery", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "browse", "task_id": tid, "task": "接着查回程"})
    assert out.get("accepted"), out
    await asyncio.wait_for(mgr.entries[tid].run, 10)
    out = await close.handler(app, ToolContext(session_id=other, audience="delivery", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "close", "task_id": tid})
    assert "别的会话" in out["error"] and mgr.entries[tid].task.alive
    out = await close.handler(app, ToolContext(session_id=other, audience="side", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "close", "task_id": tid})
    assert "别的会话" in out["error"]
    out = await close.handler(app, ToolContext(session_id=side, audience="delivery", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "close", "task_id": tid})
    assert out["stopped_task_ids"] == [tid] and mgr.entries[tid].runtime is None


async def test_archive_and_delete_close_session_windows(app, mgr):
    from pam.chat.sessions import set_archived

    mgr.interactive = True
    a, b, keep = (app.session_store.new_session("side", title=t) for t in ("归档的", "删除的", "留着的"))
    ta, tb, tk = [await _browse_in(app, mgr, s) for s in (a, b, keep)]
    assert all(mgr.entries[t].runtime is not None for t in (ta, tb, tk))
    set_archived(app, a, True)
    app.session_store.delete_session(b)
    await asyncio.wait_for(asyncio.gather(*bg.pending("browser.")), 10)
    e = mgr.entries[ta]
    assert e.runtime is None and not e.task.alive and e.dismissed
    assert tb not in mgr.entries and not app.db.one("SELECT 1 AS x FROM browser_windows WHERE task_id=?", (tb,))  # 删掉的会话：关完窗口连行和目录一起删（forget-cascade T-096）
    assert mgr.entries[tk].runtime is not None and mgr.entries[tk].task.alive
    assert tk in {s["browser_task_id"] for s in mgr.sessions()} and not {ta, tb} & {s["browser_task_id"] for s in mgr.sessions() if s["status"] != "closed"}
