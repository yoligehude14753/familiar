# 设置 › 模型（R24，pam.model_sources）：本机起一个 OpenAI 兼容假服务，覆盖测试通过/失败、key 不外泄、多来源切换与恢复后切回、
# 平台组停用时不偷偷走平台、主备时期用 ha.token 封的 key 标成解不开、导出不带 key。
from __future__ import annotations

import asyncio
import json
import logging
import stat
import time
import zipfile
from contextlib import asynccontextmanager

import pytest
from aiohttp import web

from pam.app import App
from pam.base.rpc_base import RpcError
from pam.conf.config import PLATFORM, SRC_PREFIX, load_config
from pam.model.llm import LLMClient, LLMError

KEY_A = "sk-test-AAAAAAAAAAAAAAAA1111"
KEY_B = "sk-test-BBBBBBBBBBBBBBBB2222"


class FakeOpenAI:
    """/<path>/v1/chat/completions：path 决定行为。ok 正常；thinking 不关 thinking 就只给 reasoning；notools 不走 tool_calls；
    down 回 503；bad_key 校验 key（错了 401 并把 Authorization 原样回显，测 scrub）。"""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.mode: dict[str, str] = {}
        self.tools_error: web.Response | None = None
        self.keys: dict[str, str] = {}
        self.model_modes: dict[str, dict] = {}
        self.model_calls: list[tuple[str, dict]] = []

    async def models(self, req: web.Request) -> web.Response:
        path = req.match_info["path"]
        self.model_calls.append((path, dict(req.headers)))
        spec = self.model_modes.get(path)
        if spec is None:
            return web.json_response({"data": []})
        status = int(spec.get("status", 200))
        if "raw" in spec:
            return web.Response(text=str(spec["raw"]), status=status, content_type=spec.get("content_type", "text/plain"))
        return web.json_response(spec.get("json", {"data": []}), status=status)

    async def handle(self, req: web.Request) -> web.StreamResponse:
        path = req.match_info["path"]
        body = await req.json()
        self.calls.append((path, body))
        mode = self.mode.get(path, "ok")
        want = self.keys.get(path)
        auth = req.headers.get("Authorization", "")
        if want and auth != f"Bearer {want}":
            return web.json_response({"error": {"message": f"Incorrect API key provided: {auth}"}}, status=401)
        if mode == "down":
            return web.json_response({"error": "engine restarting"}, status=503)
        if body.get("tools") and self.tools_error is not None:
            return self.tools_error
        msg: dict = {"role": "assistant", "content": "42"}
        has_img = any(isinstance(m.get("content"), list) and any(p.get("type") == "image_url" for p in m["content"]) for m in body["messages"])
        if has_img and mode == "noimg":
            return web.json_response({"error": {"message": "Invalid content type. image_url is only supported by certain models."}}, status=400)
        if mode == "atem" and body.get("tools"):
            msg["content"] = self.atem_tools
        elif mode == "atem" and not (has_img or body.get("response_format")):
            msg["content"] = self.atem_reply
        elif has_img:
            msg["content"] = "红色"
        elif body.get("tools") and mode != "notools":
            msg = {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "get_weather", "arguments": '{"city": "上海"}'}}]}
        elif body.get("response_format"):
            msg["content"] = '{"answer": 42, "unit": "个"}' if mode != "nojson" else "答案是 42"
        elif mode == "thinking" and (body.get("chat_template_kwargs") or {}).get("enable_thinking") is not False:
            msg = {"role": "assistant", "content": "", "reasoning_content": "17 加 25 等于 42"}
        return web.json_response({"model": body["model"], "choices": [{"index": 0, "message": msg, "finish_reason": "stop"}],
                                  "usage": {"prompt_tokens": 3, "completion_tokens": 1}})


@pytest.fixture
async def server():
    fake = FakeOpenAI()
    wa = web.Application()
    wa.router.add_post("/{path}/v1/chat/completions", fake.handle)
    wa.router.add_get("/{path}/v1/models", fake.models)
    runner = web.AppRunner(wa)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    fake.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    yield fake
    await runner.cleanup()


def make_app(data_dir) -> App:
    cfg = load_config(data_dir)
    cfg.probe_ttl_s = 0
    cfg.max_retries = 0
    return App(cfg, llm_factory=LLMClient)


@pytest.fixture
async def mapp(tmp_path):
    a = make_app(tmp_path / "pam")
    yield a
    await a.llm.aclose()
    await a.close()


async def add(app, server, path: str, key: str, **kw) -> dict:
    server.keys[path] = key
    return await app.rpc_call("models.set", {"preset": "custom", "base_url": f"{server.url}/{path}/v1", "key": key, "model": f"m-{path}", **kw})


@pytest.fixture(autouse=True)
def _rpc(monkeypatch):
    async def rpc_call(self, method, params):
        from pam.entry.rpc import Rpc

        if not hasattr(self, "_test_rpc"):
            self._test_rpc = Rpc(self, background=lambda c: None)
        return await self._test_rpc.call(method, params)

    monkeypatch.setattr(App, "rpc_call", rpc_call, raising=False)


async def test_set_runs_three_checks_and_saves(mapp, server, caplog):
    caplog.set_level(logging.DEBUG)
    r = await add(mapp, server, "a", KEY_A, name="我的 A")
    assert r["saved"] and r["ok"]
    assert [c["id"] for c in r["checks"]] == ["reply", "tools", "json_schema", "vision"] and all(c["ok"] for c in r["checks"])
    assert r["structured"] == "json_schema"
    # 四项都是真实请求，带了工具、response_format 和图，发给上游的是真实模型名
    sent = [b for p, b in server.calls if p == "a"]
    assert len(sent) == 4 and all(b["model"] == "m-a" for b in sent)
    assert any(b.get("tools") for b in sent) and any(b.get("response_format") for b in sent)
    src = next(s for s in r["sources"] if s["kind"] == "user")
    assert src["key_hint"] == "1111" and src["name"] == "我的 A" and src["in_use"]
    assert [s["id"] for s in r["sources"]] == [src["id"], PLATFORM]  # 新来源排在平台组前
    # 用起来：chat 先走用户来源
    res = await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")
    assert res.provider.startswith("user:") and res.text == "42"
    assert mapp.cfg.structured_mode(SRC_PREFIX + src["id"]) == "json_schema"
    # key 不出现在：RPC 返回、kv（只有密文）、日志；只在 0600 的 key 文件里，并登记进 Redactor
    lst = await mapp.rpc_call("models.list", {})
    for blob in (json.dumps(r), json.dumps(lst), mapp.db.kv_get("models.sources"), caplog.text):
        assert KEY_A not in blob
    kf = mapp.model_sources.key_file(src["id"])
    assert kf.read_text() == KEY_A and stat.S_IMODE(kf.stat().st_mode) == 0o600
    assert KEY_A in mapp.redactor.values()
    assert mapp.redactor.redact(f"token={KEY_A}") != f"token={KEY_A}"


@pytest.mark.parametrize("lang", ["zh", "en"])
async def test_models_test_bad_key_has_no_provider_dump_on_add_or_edit(mapp, server, lang):
    mapp.cfg.language = lang
    server.keys["a"] = KEY_A
    draft = {"preset": "custom", "base_url": f"{server.url}/a/v1", "key": "sk-bad-invalid-9999", "model": "m-a"}
    for editing in (False, True):
        if editing:
            saved = await add(mapp, server, "a", KEY_A)
            draft["id"] = saved["id"]
        before = mapp.db.kv_get("models.sources")
        result = await mapp.rpc_call("models.test", draft)
        assert not result["ok"] and result["error_kind"] == "auth"
        assert ("The API key" if lang == "en" else "API key 不对") in result["error"]
        assert result["error_detail"] is None
        assert result["checks"][0]["error"] == result["error"]
        assert all(ck["error_detail"] is None for ck in result["checks"])
        assert [ck["state"] for ck in result["checks"]] == ["fail", "skipped", "skipped", "skipped"]
        blob = json.dumps(result, ensure_ascii=False)
        for leak in ("LLMError", "HTTP 401", "Incorrect API key", "provider", "9999", "Bearer", "Traceback"):
            assert leak not in blob
        if lang == "en":
            assert not any("一" <= ch <= "鿿" for ch in blob)
        assert before == mapp.db.kv_get("models.sources")
        if editing:
            assert mapp.model_sources.key_file(saved["id"]).read_text() == KEY_A


@pytest.mark.parametrize("lang,expected", [
    ("zh", "这个模型没有按要求调用工具，请换用支持工具调用的模型。"),
    ("en", "The model did not call the requested tool. Choose a model that supports tool calls."),
])
@pytest.mark.parametrize("status,payload", [
    (500, {"error": {"code": 500, "message": "tools param requires --jinja flag", "type": "server_error"}}),
    (400, {"object": "error", "message": '"auto" tool choice requires --enable-auto-tool-choice and --tool-call-parser to be set',
           "type": "BadRequestError", "param": None, "code": 400}),
    (500, {"error": {"message": "This model does not support tools"}}),
    (422, {"error": {"message": "Function calling is currently not supported"}}),
    (500, {"error": {"message": "Function calling for this model is not supported"}}),
    (500, {"error": {"message": "Missing --tool-call-parser"}}),
    (500, {"error": {"message": "Tool calling is disabled for this model"}}),
    (500, {"error": {"message": "Tools are disabled"}}),
    (500, {"error": {"message": "Tool is disabled"}}),
])
async def test_models_test_explicit_tools_rejection(mapp, server, status, payload, lang, expected):
    mapp.cfg.language = lang
    server.tools_error = web.json_response(payload, status=status)
    result = await mapp.rpc_call("models.test", {"base_url": f"{server.url}/a/v1", "model": "m-a"})
    checks = {c["id"]: c for c in result["checks"]}
    assert not result["ok"] and checks["reply"]["ok"] and not checks["tools"]["ok"]
    assert result["error_kind"] == checks["tools"]["error_kind"] == "tools_unsupported"
    assert result["error"] == checks["tools"]["error"] == expected
    assert result["error_detail"] is None and checks["tools"]["error_detail"] is None
    assert checks["json_schema"]["state"] == checks["vision"]["state"] == "skipped"
    assert [bool(body.get("tools")) for _, body in server.calls] == [False, True]


@pytest.mark.parametrize("status,body,kind", [
    (500, "internal server error", "upstream"),
    (500, "", "upstream"),
    (500, "internal error processing tools", "upstream"),
    (500, "internal server error in tool-call-parser", "upstream"),
    (500, "Internal server error: failed to set --tool-call-parser because memory allocation failed", "upstream"),
    (502, "bad gateway", "upstream"),
    (503, "tools param requires --jinja flag", "upstream"),
    (400, "invalid function name in tools", "bad_request"),
    (400, "This endpoint does not support parameter temperature when using tools", "bad_request"),
    (422, "invalid tool schema", "bad_request"),
])
async def test_models_test_other_tools_errors_keep_original_kind(mapp, server, status, body, kind):
    from pam.model.model_errors import message

    server.tools_error = web.Response(text=body, status=status)
    result = await mapp.rpc_call("models.test", {"base_url": f"{server.url}/a/v1", "model": "m-a"})
    tools = result["checks"][1]
    assert tools["id"] == "tools" and not tools["ok"]
    assert result["error_kind"] == tools["error_kind"] == kind
    assert result["error"] == tools["error"] == message(kind)


@pytest.mark.parametrize(("reply", "tools", "passed"), [
    (" to=self计算过程assistant to=user42", "valid", True),
    (" to=self计算过程", "valid", False),
    ("42", "hidden", False),
    ("42", "missing_city", False),
    ("42", "json", False),
])
async def test_atem_source_probe_checks_visible_reply_and_real_call(mapp, server, reply, tools, passed):
    from types import SimpleNamespace
    from pam.model.model_sources import _visible_reply_text
    from test_inline_calls import ATEM

    server.mode["a"] = "atem"
    server.atem_reply = reply
    server.atem_tools = {"valid": ATEM, "hidden": " to=self" + ATEM,
                         "missing_city": ATEM.replace("上海", " "),
                         "json": '{"name":"get_weather","arguments":{"city":"上海"}}'}[tools]
    visible = _visible_reply_text(SimpleNamespace(text=reply))
    assert visible == ("" if reply == " to=self计算过程" else "42")
    result = await mapp.rpc_call("models.test", {"base_url": f"{server.url}/a/v1", "model": "muse-glimmer", "level": "basic"})
    assert result["ok"] is passed
    assert result["checks"][0]["ok"] == bool(visible)
    assert result["checks"][1]["state"] == ("skipped" if not visible else "pass" if passed else "fail")


async def test_failed_test_explains_error_without_raw_detail_and_saves_nothing(mapp, server):
    server.keys["a"] = KEY_A
    r = await mapp.rpc_call("models.set", {"preset": "custom", "base_url": f"{server.url}/a/v1", "key": KEY_B, "model": "m-a"})
    assert r["saved"] is False and r["ok"] is False
    assert r["error_kind"] == "auth" and "key 不对" in r["error"] and "HTTP" not in r["error"]  # 给用户看的说明
    assert r["error_detail"] is None and "Incorrect API key" not in json.dumps(r)
    assert r["checks"][0]["error_kind"] == "auth" and r["checks"][0]["error_detail"] == r["error_detail"]
    assert KEY_B not in json.dumps(r) and "2222" not in json.dumps(r)
    assert mapp.db.kv_get("models.sources") is None and not [p for p in mapp.cfg.providers if p.user]
    # 工具调用不通也算不通过；json_schema 不通只记下来、改用工具交结构化结果
    server.mode["b"] = "notools"
    r = await add(mapp, server, "b", KEY_B)
    assert r["saved"] is False and r["checks"][1]["ok"] is False and r["error_kind"] == "tools_unsupported" and "工具" in r["error"]
    server.mode["c"] = "nojson"
    r = await add(mapp, server, "c", KEY_B)
    assert r["saved"] and r["structured"] == "tool" and r["checks"][2]["ok"] is False


async def test_thinking_detected_and_written_to_model_options(mapp, server):
    server.mode["q"] = "thinking"
    r = await add(mapp, server, "q", KEY_A)
    assert r["saved"] and r["model_options"] == {"chat_template_kwargs": {"enable_thinking": False}}
    alias = SRC_PREFIX + r["id"]
    assert mapp.cfg.model_options[alias] == {"chat_template_kwargs": {"enable_thinking": False}}
    server.calls.clear()
    await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")  # 思考模式默认开：聊天打开，探测出的开关参数照用
    assert server.calls[-1][1]["chat_template_kwargs"] == {"enable_thinking": True} and "reasoning_effort" not in server.calls[-1][1]
    await mapp.llm.chat([{"role": "user", "content": "hi"}], role="memory")  # 后台流水线不受开关影响，保持探测时写下的关闭
    assert server.calls[-1][1]["chat_template_kwargs"] == {"enable_thinking": False}
    row = next(s for s in (await mapp.rpc_call("models.prefs.set", {"id": r["id"], "thinking": False}))["sources"] if s["id"] == r["id"])
    assert row["thinking"] == {"on": False, "available": True}
    await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")
    assert server.calls[-1][1]["chat_template_kwargs"] == {"enable_thinking": False}


async def test_failover_to_next_source_and_back(mapp, server, monkeypatch):
    a = (await add(mapp, server, "a", KEY_A))["id"]
    b = (await add(mapp, server, "b", KEY_B))["id"]
    mapp.cfg.fallback = []
    view = await mapp.rpc_call("models.order", {"order": [a, b, PLATFORM]})
    assert [s["id"] for s in view["sources"]] == [a, b, PLATFORM]
    sleeps = []

    async def fake_pause(_prio, delay):
        sleeps.append(delay)

    # 只截模型调用自己的退避（LLMClient._pause）；别 monkeypatch 全局 asyncio.sleep，否则后台任务的 sleep 也会混进来
    monkeypatch.setattr("pam.model.llm.LLMClient._pause", staticmethod(fake_pause))
    msgs = [{"role": "user", "content": "hi"}]
    assert (await mapp.llm.chat(msgs)).provider.endswith("#" + a)
    server.mode["a"] = "down"  # 503：立即切下一个来源，不在这条路上退避
    r = await mapp.llm.chat(msgs)
    assert r.provider.endswith("#" + b) and sleeps == []
    view = await mapp.rpc_call("models.list", {})
    assert view["in_use"] == b and next(s for s in view["sources"] if s["id"] == a)["cooling"]
    server.mode["a"] = "ok"
    for k in list(mapp.llm._down):  # 冷却到期（60 s）：回到第一个来源
        mapp.llm._down[k] = time.monotonic() - 1
    assert (await mapp.llm.chat(msgs)).provider.endswith("#" + a)
    assert (await mapp.rpc_call("models.list", {}))["in_use"] == a


async def test_connect_error_switches_immediately(mapp, server, monkeypatch):
    a = (await add(mapp, server, "a", KEY_A))["id"]
    b = (await add(mapp, server, "b", KEY_B))["id"]
    mapp.cfg.max_retries = 2
    # 来源 a 改成一个没人监听的端口（服务器关机）：ConnectError 直接换 b
    d = json.loads(mapp.db.kv_get("models.sources"))
    for it in d["items"]:
        if it["id"] == a:
            it["base_url"] = "http://127.0.0.1:9/v1"
    mapp.db.kv_set("models.sources", json.dumps(d))
    sleeps = []

    async def fake_pause(_prio, delay):
        sleeps.append(delay)

    monkeypatch.setattr("pam.model.llm.LLMClient._pause", staticmethod(fake_pause))
    r = await mapp.llm.chat([{"role": "user", "content": "hi"}])  # before_chat 同步了 kv 改动
    assert r.provider.endswith("#" + b) and sleeps == []


async def test_platform_disabled_never_falls_back_to_platform(mapp, server):
    a = (await add(mapp, server, "a", KEY_A))["id"]
    plat = [p for p in mapp.cfg.providers if not p.user]
    assert plat  # config.toml 默认那组
    with pytest.raises(Exception):
        await mapp.rpc_call("models.order", {"disabled": [a, PLATFORM]})  # 至少留一个
    await mapp.rpc_call("models.order", {"disabled": [PLATFORM]})
    assert mapp.cfg.sources == [SRC_PREFIX + a]
    assert mapp.cfg.providers_for(mapp.cfg.base_model_for("chat")) == []  # 平台 provider 一条也不给
    server.mode["a"] = "down"
    with pytest.raises(LLMError):
        await mapp.llm.chat([{"role": "user", "content": "hi"}])
    # 删掉最后一个自己的来源：平台组自动回来，行为同旧版
    view = await mapp.rpc_call("models.remove", {"id": a})
    assert [s["id"] for s in view["sources"]] == [PLATFORM] and view["sources"][0]["enabled"]
    assert mapp.cfg.sources == [] and not mapp.model_sources.key_file(a).exists()


async def test_usable_flag_for_ready_page(mapp, server):
    """models.list.usable：就绪页据此决定要不要直接给「填 API / 输口令」（user journey 4.1）。"""
    from pam.model.model_sources import usable

    # 新装的 Core：平台组没有 provider（providers = []）→ 不可用；config.toml 默认那组有 provider → 可用
    view = await mapp.rpc_call("models.list", {})
    assert view["usable"] is bool(next(s for s in view["sources"] if s["id"] == PLATFORM)["providers"])
    assert usable([{"id": PLATFORM, "kind": "platform", "providers": [], "enabled": True}]) is False
    assert usable([{"id": PLATFORM, "kind": "platform", "providers": ["heyi"], "enabled": True}]) is True
    # 平台组有 provider 但一条都用不了（token 文件不在 / 探测判死）不算（K12：配置里写着开发机的隧道，聊天却回「模型还没有配好」）
    assert usable([{"id": PLATFORM, "kind": "platform", "providers": ["heyi"], "reachable": False, "enabled": True}]) is False
    # 用户来源：开着就算；停用 / key 解不开不算
    assert usable([{"id": "s1", "kind": "user", "enabled": True}]) is True
    assert usable([{"id": "s1", "kind": "user", "enabled": False}]) is False
    assert usable([{"id": "s1", "kind": "user", "enabled": True, "unreadable": True}]) is False
    # 共享来源：被踢 / 撤销 / 过期不算；额度用完、对方离线是临时状态，仍算有来源
    assert usable([{"id": "s2", "kind": "share", "enabled": True, "state": "revoked"}]) is False
    assert usable([{"id": "s2", "kind": "share", "enabled": True, "state": "daily_limit"}]) is True
    assert usable([]) is False
    # 真加一个来源之后 usable 变 true；全部停用（只留平台组、平台组没 provider 时）由 order 的「至少留一个」兜住
    r = await add(mapp, server, "a", KEY_A)
    assert r["saved"] and r["usable"] is True


async def test_new_user_machine_without_any_source_is_not_in_use(tmp_path, server):
    """新装的用户机器：config.toml 没有 provider、也没加任何来源。设置 › 模型 不出「平台模型」这一行（T-249：用不上的行不摆），
    更不能写「正在使用」（主聊天回「模型还没有配好」，前后矛盾）；加了自己的来源后，它才是 in_use。"""
    (tmp_path / "config.toml").write_text("providers = []\n")  # 没有 [[providers]]（空文件会被当成新数据目录换上开发隧道）
    app = make_app(tmp_path)
    try:
        v = app.model_sources.view()
        assert not [s for s in v["sources"] if s["id"] == PLATFORM]
        assert v["in_use"] is None and v["usable"] is False
    finally:
        await app.llm.aclose()
        await app.close()


async def test_platform_reachable_needs_token_file_and_live_probe(tmp_path, server):
    """平台组的 reachable：token 文件不在的那条不算，探测判死（_rtt = inf）的不算，从没探过的算。"""
    (tmp_path / "config.toml").write_text(
        f'[[providers]]\nname = "relay"\nbase_url = "{server.url}/ok/v1"\ntoken_file = "{tmp_path}/missing.token"\nmodels = ["*"]\n'
        f'[[providers]]\nname = "tunnel"\nbase_url = "http://127.0.0.1:9/v1"\ntoken_file = ""\nmodels = ["*"]\n')
    app = make_app(tmp_path)
    try:
        plat = lambda: next(s for s in app.model_sources.view()["sources"] if s["id"] == PLATFORM)  # noqa: E731
        assert len(plat()["providers"]) == 2 and plat()["reachable"] is True  # tunnel 还没探过
        app.llm._rtt["tunnel"] = float("inf")
        assert plat()["reachable"] is False and app.model_sources.view()["usable"] is False
        # /models 探测失败只降序，不禁止正式请求：保留为未验证候选，但不能冒充已验证的 active。
        view = app.model_sources.view()
        assert plat()["in_use"] and view["in_use"] == PLATFORM and view["active_id"] is None
        assert view["chat_state"] == "unknown"
        (tmp_path / "missing.token").write_text("t\n")
        assert plat()["reachable"] is True and plat()["in_use"]
    finally:
        await app.llm.aclose()
        await app.close()


async def test_edit_without_key_keeps_stored_key(mapp, server):
    a = (await add(mapp, server, "a", KEY_A))["id"]
    r = await mapp.rpc_call("models.set", {"id": a, "name": "改个名"})
    assert r["saved"] and next(s for s in r["sources"] if s["id"] == a)["name"] == "改个名"
    r = await mapp.rpc_call("models.test", {"id": a})
    assert r["ok"]


async def test_module_off_drops_user_sources(mapp, server):
    await add(mapp, server, "a", KEY_A)
    assert mapp.cfg.sources
    mapp.modules.set("model_sources", False)
    mapp.model_sources.sync()
    assert mapp.cfg.sources == [] and not [p for p in mapp.cfg.providers if p.user]
    with pytest.raises(Exception):
        await mapp.rpc_call("models.list", {})


async def test_legacy_ha_sealed_key_is_unreadable(tmp_path, server):
    """主备层删了：以前用 ha.token 封的 key 解不开，这条不用、列表里标出来，不报错。"""
    pri = make_app(tmp_path / "pri")
    try:
        r = await add(pri, server, "a", KEY_A)
        d = json.loads(pri.db.kv_get("models.sources"))
    finally:
        await pri.llm.aclose()
        await pri.close()
    d["items"][0]["key"]["by"] = "ha"
    other = make_app(tmp_path / "other")
    try:
        other.db.kv_set("models.sources", json.dumps(d))
        other.model_sources.sync()
        view = other.model_sources.view()
        assert next(s for s in view["sources"] if s["id"] == r["id"])["unreadable"]
        assert not [p for p in other.cfg.providers if p.user]
    finally:
        await other.llm.aclose()
        await other.close()


async def test_export_excludes_sources_and_key(mapp, server, tmp_path):
    from pam.datalife.data_controls import build_archive

    await add(mapp, server, "a", KEY_A)
    out = tmp_path / "export.zip"
    build_archive(mapp, out)
    with zipfile.ZipFile(out) as z:
        z.extract("pam.db", tmp_path / "x")
        names = z.namelist()
    import sqlite3

    c = sqlite3.connect(tmp_path / "x" / "pam.db")
    assert c.execute("SELECT count(*) FROM kv WHERE key LIKE 'models.%'").fetchone()[0] == 0
    assert not any("model-" in n and n.endswith(".key") for n in names)
    assert KEY_A.encode() not in out.read_bytes()


async def test_unreachable_provider_explained_not_raw(mapp, tmp_path):
    """连不上（端口没人听）：说明是「连不上模型来源」，不是 ConnectError 原文；本机地址不提示出口代理。"""
    r = await mapp.rpc_call("models.test", {"base_url": "http://127.0.0.1:9/v1", "key": KEY_A, "model": "m"})
    assert r["ok"] is False and r["error_kind"] == "connect" and r["error"].startswith("连不上模型来源")
    assert "Connect" not in r["error"] and "出口代理" not in r["error"] and r["error_detail"] is None and "ConnectError" not in json.dumps(r)


async def test_policy_limits_show_in_view_for_paid_user_source_only(mapp, server, monkeypatch):
    """M19：policy 里按来源 id 配的 rpm / tpm 只读带出；本机来源配了被忽略；models.prefs.set 改不了。"""
    from pam.conf import config_check
    from pam.model import model_sources

    r = await add(mapp, server, "a", KEY_A)
    sid = next(s for s in r["sources"] if s["kind"] == "user")["id"]
    monkeypatch.setattr(config_check, "rate_limits", lambda i: (30, 5000) if i == sid else (0, 0))
    mapp.model_sources.sync(force=True)
    row = next(s for s in mapp.model_sources.view()["sources"] if s["id"] == sid)
    assert (row["rpm"], row["tpm"]) == (0, 0)  # 假服务在本机：不限
    monkeypatch.setattr(model_sources, "is_paid", lambda url: True)
    mapp.model_sources.sync(force=True)
    row = next(s for s in mapp.model_sources.view()["sources"] if s["id"] == sid)
    assert (row["rpm"], row["tpm"]) == (30, 5000)
    prov = next(p for p in mapp.cfg.providers if p.name.endswith("#" + sid))
    assert (prov.rpm, prov.tpm) == (30, 5000)
    await mapp.rpc_call("models.prefs.set", {"id": sid, "vision": True, "rpm": 1, "tpm": 1})
    row = next(s for s in mapp.model_sources.view()["sources"] if s["id"] == sid)
    assert (row["rpm"], row["tpm"]) == (30, 5000)


# ---------- 关掉的来源：摘出使用顺序、点名也不用、重新打开放最后、变化有日志 ----------
async def _two(mapp, server):
    a = (await add(mapp, server, "a", KEY_A))["id"]
    b = (await add(mapp, server, "b", KEY_B))["id"]
    return a, b  # 顺序：a, b, platform（新来源排在平台前面）


def _order(mapp) -> list[str]:
    return json.loads(mapp.db.kv_get("models.sources"))["order"]


async def _assert_device_capacity(app, concurrency):
    host = (await app.rpc_call("devices.list", {}))["host"]
    agent = next(a for a in host["agents"] if a["id"] == "local:subagent")
    assert agent["derived_from"] == "model_concurrency"
    assert (agent["model_concurrency"], agent["max_concurrency"]) == (concurrency, 2 * concurrency)


@asynccontextmanager
async def _expect_source_updates(app, *, devices, models=None):
    # 写锁忙时 EventBus 会延后派发，先等准备阶段的事件发完，再只统计本次操作。
    bus = app.bus
    if bus._deferred_task is not None:
        await bus._deferred_task
    q = bus.subscribe(lambda e: e["event"] in {"models.updated", "devices.updated"})
    try:
        yield
        if bus._deferred_task is not None:
            await bus._deferred_task
        events = [q.get_nowait()["event"] for _ in range(q.qsize())]
        assert events.count("devices.updated") == devices
        if models is not None:
            assert events.count("models.updated") == models
    finally:
        bus.unsubscribe(q)


async def test_model_prefs_notify_devices_once_per_effective_capacity_change(mapp):
    from pam.model.model_sources import SourceError

    ms = mapp.model_sources
    ms.set_prefs(PLATFORM, {"concurrency": 3})
    await _assert_device_capacity(mapp, 3)
    for n in (2, 3):
        async with _expect_source_updates(mapp, devices=1, models=1):
            ms.set_prefs(PLATFORM, {"concurrency": n})
        await _assert_device_capacity(mapp, n)
    for prefs in ({"concurrency": 3}, {"vision": True}, {"max_inflight": 3}):
        async with _expect_source_updates(mapp, devices=0, models=1):
            ms.set_prefs(PLATFORM, prefs)
    async with _expect_source_updates(mapp, devices=1, models=1):
        ms.set_prefs(PLATFORM, {"max_inflight": 2})
    async with _expect_source_updates(mapp, devices=0, models=1):
        ms.set_prefs(PLATFORM, {"concurrency": 4})  # 仍受物理上限约束
    async with _expect_source_updates(mapp, devices=0, models=0):
        with pytest.raises(SourceError):
            ms.set_prefs(PLATFORM, {"concurrency": 0})
    await _assert_device_capacity(mapp, 2)


async def test_devices_follow_first_own_source_on_add_reorder_and_remove(mapp, server):
    mapp.model_sources.set_prefs(PLATFORM, {"concurrency": 3})
    async with _expect_source_updates(mapp, devices=1):
        sid = (await add(mapp, server, "a", KEY_A, concurrency=2, max_inflight=8))["id"]
    await _assert_device_capacity(mapp, 2)
    async with _expect_source_updates(mapp, devices=1):
        await mapp.rpc_call("models.order", {"order": [PLATFORM, sid]})
    await _assert_device_capacity(mapp, 3)
    async with _expect_source_updates(mapp, devices=0):
        mapp.model_sources.set_prefs(sid, {"concurrency": 3})  # 非首选来源
        await mapp.rpc_call("models.order", {"order": [sid, PLATFORM]})  # 同容量切换
    async with _expect_source_updates(mapp, devices=1):
        mapp.model_sources.set_prefs(sid, {"concurrency": 4})
    await _assert_device_capacity(mapp, 4)
    async with _expect_source_updates(mapp, devices=1):
        await mapp.rpc_call("models.remove", {"id": sid})
    await _assert_device_capacity(mapp, 3)


@pytest.mark.parametrize(("base_limit", "new_limit", "expected"), [(2, 5, 5), (None, None, 7)])
async def test_devices_follow_raised_or_reset_platform_resource_limit(mapp, base_limit, new_limit, expected):
    from pam.conf.config import ModelResource

    if base_limit is not None:
        mapp.cfg.providers[0].resource = ModelResource("engine:platform", base_limit)
    mapp.model_sources.set_prefs(PLATFORM, {"concurrency": 7, "max_inflight": 2})
    await _assert_device_capacity(mapp, 2)
    async with _expect_source_updates(mapp, devices=1, models=1):
        mapp.model_sources.set_prefs(PLATFORM, {"max_inflight": new_limit})
    await _assert_device_capacity(mapp, expected)


@pytest.mark.parametrize("capacity,before,after", [(1, None, 1), (3, None, 1), (1, 1, None), (3, 3, 1)])
async def test_hot_limit_shares_inflight_and_queue(mapp, capacity, before, after):
    from pam.conf.config import Provider
    from pam.model import model_gate

    ms, gate = mapp.model_sources, mapp.llm.gate
    mapp.cfg.providers = [Provider("only", "http://127.0.0.1:9/v1", concurrency=capacity)]
    ms.set_prefs(PLATFORM, {"max_inflight": before})
    old = mapp.cfg.providers[0]
    first = await gate.acquire(old, model_gate.USER)
    ms.set_prefs(PLATFORM, {"max_inflight": after})
    current = mapp.cfg.providers[0]
    second = asyncio.create_task(gate.acquire(current, model_gate.USER))
    try:
        await asyncio.sleep(0)
        assert not second.done() and gate.total() == gate.total_max() == 1
        assert gate.lane(old) is first.lane
        assert gate.total_max() == 1 and first.lane.prov is current
        assert len(first.lane.waiting) == 1
        gate.release(old, first)
        nxt = await asyncio.wait_for(second, 1)
        assert nxt.lane is first.lane and gate.total() == 1
        gate.release(current, nxt)
        assert gate.total() == 0
    finally:
        if first in first.lane.inflight:
            gate.release(old, first)
        if not second.done():
            second.cancel()
        await asyncio.gather(second, return_exceptions=True)


async def test_raising_limit_wakes_existing_queue_without_reviving_old_cap(mapp):
    from pam.conf.config import Provider
    from pam.model import model_gate

    ms, gate = mapp.model_sources, mapp.llm.gate
    mapp.cfg.providers = [Provider("only", "http://127.0.0.1:9/v1", concurrency=4)]
    ms.set_prefs(PLATFORM, {"max_inflight": 1})
    old = mapp.cfg.providers[0]
    first = await gate.acquire(old, model_gate.USER)
    waiting = asyncio.create_task(gate.acquire(old, model_gate.USER))
    await asyncio.sleep(0)
    assert not waiting.done() and len(first.lane.waiting) == 1
    ms.set_prefs(PLATFORM, {"max_inflight": 2})
    second = await asyncio.wait_for(waiting, 1)
    assert gate.lane(old) is second.lane is first.lane
    assert gate.total() == gate.total_max() == 2
    gate.release(old, first)
    gate.release(old, second)
    assert gate.total() == 0


@pytest.mark.parametrize("same_alias", [True, False])
async def test_device_capacity_follows_selected_platform_backend(mapp, server, same_alias):
    from pam.conf.config import Provider
    from pam.model import concurrency

    primary = mapp.cfg.base_model_for("chat")
    alias = primary if same_alias else "other"
    first = Provider("p1", f"{server.url}/p1/v1", models=[primary], concurrency=4)
    second = Provider("p2", f"{server.url}/p2/v1", models=[alias], concurrency=1)
    mapp.cfg.providers = [first, second]
    target = dict(provider_name="p2", endpoint=f"{server.url}/p2", alias=alias, wire_model=alias)
    ms = mapp.model_sources
    assert concurrency.model_capacity(mapp) == 4
    async with _expect_source_updates(mapp, devices=1, models=1):
        assert ms.platform_chat_target(save=target) == target
    assert concurrency.main_backend(mapp) is second
    await _assert_device_capacity(mapp, 1)
    async with _expect_source_updates(mapp, devices=0):
        assert ms.platform_chat_target(save=target) == target
    assert (await mapp.llm.chat([{"role": "user", "content": "hi"}], role="chat")).provider == "p2"
    sid = (await add(mapp, server, "own", KEY_A, concurrency=3))["id"]
    assert concurrency.main_backend(mapp).name.endswith("#" + sid)
    await _assert_device_capacity(mapp, 3)


@pytest.mark.parametrize("manual,events", [(False, 1), (True, 0)])
async def test_late_platform_probe_notifies_only_on_capacity_change(mapp, monkeypatch, manual, events):
    from pam.conf.config import Provider
    from pam.model import concurrency

    ms = mapp.model_sources
    p = Provider("local", "http://127.0.0.1:9/v1")
    mapp.cfg.providers = [p]
    ready, resume = asyncio.Event(), asyncio.Event()

    async def facts(url, key):
        ready.set()
        await resume.wait()
        return {"slots": 8, "gpus": "RTX 5090"}

    monkeypatch.setattr(ms, "_facts", facts)
    ms.set_prefs(PLATFORM, {"concurrency": 2})
    await asyncio.wait_for(ready.wait(), 1)
    if not manual:
        ms.set_prefs(PLATFORM, {"concurrency": None})
    assert concurrency.model_capacity(mapp) == 2
    async with _expect_source_updates(mapp, devices=events, models=events):
        resume.set()
        await asyncio.gather(*ms._plat_tasks)
    assert concurrency.model_capacity(mapp) == (2 if manual else 4)
    async with _expect_source_updates(mapp, devices=0, models=0):
        await ms._read_platform_slots(p.base_url, "")


async def test_devices_ignore_limit_change_above_reduced_capacity(mapp):
    ms = mapp.model_sources
    ms.set_prefs(PLATFORM, {"concurrency": 8})
    ms.set_prefs(PLATFORM, {"max_inflight": 7})
    mapp.llm.gate.step_down(mapp.cfg.providers[0], "error")
    await _assert_device_capacity(mapp, 4)
    async with _expect_source_updates(mapp, devices=0, models=1):
        ms.set_prefs(PLATFORM, {"max_inflight": 6})
    await _assert_device_capacity(mapp, 4)


async def test_devices_follow_recovered_source_once(mapp, server):
    from test_model_recovery_unified import settle_recover

    mapp.model_sources.set_prefs(PLATFORM, {"concurrency": 3})
    sid = (await add(mapp, server, "a", KEY_A, concurrency=2))["id"]
    view = await mapp.rpc_call("models.order", {"disabled": [sid]})
    await _assert_device_capacity(mapp, 3)
    async with _expect_source_updates(mapp, devices=1):
        op = await mapp.rpc_call("models.recover", {"action": "verify_and_use", "source_id": sid, "rev": view["order_rev"]})
        assert (await settle_recover(mapp, op))["ok"]
    await _assert_device_capacity(mapp, 2)


async def test_disable_removes_from_order_and_reenable_goes_last(mapp, server):
    a, b = await _two(mapp, server)
    assert _order(mapp) == [a, b, PLATFORM]
    view = await mapp.rpc_call("models.order", {"order": [a, b, PLATFORM], "disabled": [b]})
    assert _order(mapp) == [a, PLATFORM]  # 关掉的不在使用顺序里
    assert [s["id"] for s in view["sources"]] == [a, PLATFORM, b] and not view["sources"][-1]["enabled"]  # 列表里仍看得到、排在开着的后面
    assert mapp.cfg.sources == [SRC_PREFIX + a, PLATFORM]
    await mapp.rpc_call("models.order", {"order": [b, a, PLATFORM], "disabled": []})  # 客户端把它放回原位也不算：打开 = 放最后
    assert _order(mapp) == [a, PLATFORM, b]
    assert mapp.cfg.sources[-1] == SRC_PREFIX + b
    # 之后新加来源 / 别的保存不会把关着的补回顺序
    await mapp.rpc_call("models.order", {"disabled": [a]})
    c = (await add(mapp, server, "c", KEY_A))["id"]
    assert a not in _order(mapp) and c in _order(mapp)


async def test_pinned_disabled_source_is_not_a_candidate(mapp, server):
    a, b = await _two(mapp, server)
    await mapp.rpc_call("models.order", {"disabled": [b]})
    assert SRC_PREFIX + b not in mapp.llm.candidates("chat", model=SRC_PREFIX + b)  # 点名也不行
    assert mapp.llm.candidates("chat", model=SRC_PREFIX + b)[0] == SRC_PREFIX + a  # 落回正常顺序
    assert SRC_PREFIX + b in mapp.llm.candidates("test", model=SRC_PREFIX + b)  # models.test 例外
    await mapp.rpc_call("models.order", {"disabled": []})
    assert mapp.llm.candidates("chat", model=SRC_PREFIX + b)[0] == SRC_PREFIX + b  # 打开后点名恢复


async def test_pinned_platform_model_when_platform_disabled(mapp, server):
    a, _ = await _two(mapp, server)
    await mapp.rpc_call("models.order", {"disabled": [PLATFORM]})
    base = mapp.cfg.base_model_for("chat")
    assert base not in mapp.llm.candidates("chat", model=base)


async def test_kind_cfg_and_switch_target_drop_disabled(mapp, server):
    from dataclasses import replace

    from pam.model import kind_call, llm_kinds

    a, b = await _two(mapp, server)
    await mapp.rpc_call("models.order", {"disabled": [b]})
    pinned = replace(llm_kinds.KindCfg(kind="x"), model=SRC_PREFIX + b, fallback=(SRC_PREFIX + b, SRC_PREFIX + a))
    cfg = llm_kinds._drop_disabled(mapp, pinned)
    assert cfg.model == "" and cfg.fallback == (SRC_PREFIX + a,)
    assert kind_call.switch_target(mapp, replace(pinned, fallback=(SRC_PREFIX + b,)), "chat", SRC_PREFIX + a) != SRC_PREFIX + b


async def test_toggle_and_reorder_are_logged(mapp, server, caplog):
    a, b = await _two(mapp, server)
    caplog.set_level(logging.INFO, logger="pam.model_sources")
    await mapp.rpc_call("models.order", {"disabled": [b]})
    line = next(r.getMessage() for r in caplog.records if "disabled" in r.getMessage() and "models.order" in r.getMessage())
    assert b in line and "->" in line


async def test_reenabled_paid_source_lands_behind_free_and_hits_paid_gate(mapp, server, monkeypatch):
    from pam.model import model_sources

    a, b = await _two(mapp, server)  # a 付费且原来排第一、b 免费
    monkeypatch.setattr(model_sources, "is_paid", lambda url: "/a/" in url)
    mapp.model_sources.sync(force=True)
    await mapp.rpc_call("models.order", {"disabled": [a]})
    await mapp.rpc_call("models.order", {"disabled": []})
    cands = mapp.llm.candidates("chat")
    assert cands[0] == SRC_PREFIX + b and cands[-1] == SRC_PREFIX + a  # 没有回到第一位
    keep, held, policy, _ = mapp.llm._hold_paid(cands)
    assert policy == "ask" and [h["id"] for h in held] == [a] and SRC_PREFIX + a not in keep  # 现有的付费确认接手


# ---------- 获取上游可用模型列表（models.upstream_models）：只读草稿能力 ----------
async def _upstream(mapp, server, path="a", *, key=KEY_A, base_url=None, **extra):
    p = {"base_url": base_url or f"{server.url}/{path}/v1", **extra}
    if key is not None:
        p["key"] = key
    return await mapp.rpc_call("models.upstream_models", p)


async def test_upstream_models_openai_data_dedupes_and_preserves_order(mapp, server):
    server.model_modes["a"] = {"json": {"data": [
        {"id": "gpt-b", "owned_by": "openai"},
        {"id": "gpt-a", "name": "GPT A"},
        {"id": "gpt-b", "owned_by": "other"},
        {"id": "   "},
        {"id": "gpt-c", "owned_by": "gpt-c", "name": "gpt-c"},
    ]}}
    before = mapp.db.kv_get("models.sources")
    r = await _upstream(mapp, server, "a", base_url=f"{server.url}/a/v1/")
    assert r["ok"] is True and r["count"] == 3 and r["truncated"] is False
    assert [m["id"] for m in r["models"]] == ["gpt-b", "gpt-a", "gpt-c"]  # 保留原顺序，去重、跳过空 id
    assert r["models"][0] == {"id": "gpt-b", "owned_by": "openai"}
    assert r["models"][1] == {"id": "gpt-a", "name": "GPT A"}
    assert r["models"][2] == {"id": "gpt-c"}  # 和 id 相同的 owned_by / name 不重复附上
    assert mapp.db.kv_get("models.sources") == before  # 纯只读：没写 sources
    assert server.model_calls[-1][0] == "a"
    assert server.model_calls[-1][1].get("Authorization") == f"Bearer {KEY_A}"


async def test_upstream_models_models_key_and_string_list_variants(mapp, server):
    server.model_modes["a"] = {"json": {"models": [
        {"model": "m1", "name": "模型一"},
        {"name": "m2"},
        "m3",
        "m1",
        "",
    ]}}
    r = await _upstream(mapp, server)
    assert r["ok"] is True
    assert r["models"] == [{"id": "m1", "name": "模型一"}, {"id": "m2"}, {"id": "m3"}]
    server.model_modes["b"] = {"json": ["s1", "s2", "s1"]}
    r = await _upstream(mapp, server, "b")
    assert r["ok"] is True and r["models"] == [{"id": "s1"}, {"id": "s2"}]


async def test_upstream_models_caps_at_500_and_marks_truncated(mapp, server):
    server.model_modes["a"] = {"json": {"data": [{"id": f"m{i}"} for i in range(505)]}}
    r = await _upstream(mapp, server)
    assert r["ok"] is True and r["count"] == 500 and len(r["models"]) == 500
    assert r["truncated"] is True and r["models"][0]["id"] == "m0" and r["models"][-1]["id"] == "m499"
    server.model_modes["a"] = {"json": {"data": [{"id": f"m{i}"} for i in range(500)]}}
    r = await _upstream(mapp, server)
    assert r["ok"] is True and r["count"] == 500 and r["truncated"] is False


async def test_upstream_models_anthropic_headers(mapp, server, monkeypatch):
    class Resp:
        status_code = 200
        text = '{"data": [{"id": "claude-a", "owned_by": "anthropic"}]}'

    class HTTP:
        def __init__(self):
            self.calls: list[tuple[str, dict, float]] = []

        async def get(self, url, headers=None, timeout=None):
            self.calls.append((url, dict(headers or {}), timeout))
            return Resp()

    http = HTTP()
    monkeypatch.setattr(mapp.llm, "http", lambda prov: http)
    r = await _upstream(mapp, server, base_url="https://api.anthropic.com/v1/", key=KEY_A)
    assert r["ok"] is True and r["models"] == [{"id": "claude-a", "owned_by": "anthropic"}]
    url, headers, timeout = http.calls[-1]
    assert url == "https://api.anthropic.com/v1/models" and timeout == 15
    assert headers["Authorization"] == f"Bearer {KEY_A}"
    assert headers["x-api-key"] == KEY_A and headers["anthropic-version"] == "2023-06-01"
    # preset == anthropic 时即使主机名不是 anthropic.com 也带同样两个头
    r = await _upstream(mapp, server, base_url="https://proxy.example.com/v1", key=KEY_A, preset="anthropic")
    assert r["ok"] is True
    _, headers, _ = http.calls[-1]
    assert headers["x-api-key"] == KEY_A and headers["anthropic-version"] == "2023-06-01"


async def test_upstream_models_plain_http_needs_confirm_unless_plain_ok(mapp, server, monkeypatch):
    class Resp:
        status_code = 200
        text = '{"data": [{"id": "m1"}]}'

    class HTTP:
        def __init__(self):
            self.calls = 0

        async def get(self, url, headers=None, timeout=None):
            self.calls += 1
            return Resp()

    http = HTTP()
    monkeypatch.setattr(mapp.llm, "http", lambda prov: http)
    r = await mapp.rpc_call("models.upstream_models", {"base_url": "http://api.example.com/v1", "key": KEY_A})
    assert r["ok"] is False and r["models"] == [] and http.calls == 0
    assert r["needs_confirm"] == "plain_http" and r["error_kind"] == "plain_http"
    assert "http://" in r["error"] and "明文" in r["error"]
    r = await mapp.rpc_call("models.upstream_models", {"base_url": "http://api.example.com/v1", "key": KEY_A, "plain_ok": True})
    assert r["ok"] is True and r["models"] == [{"id": "m1"}] and http.calls == 1
    assert mapp.db.kv_get("models.sources") is None


async def test_upstream_models_edit_reuses_stored_key_and_refuses_changed_host(mapp, server):
    a = (await add(mapp, server, "a", KEY_A))["id"]
    server.model_modes["a"] = {"json": {"data": [{"id": "m-a"}]}}
    r = await mapp.rpc_call("models.upstream_models", {"id": a, "base_url": f"{server.url}/a/v1"})
    assert r["ok"] is True and r["models"] == [{"id": "m-a"}]
    assert server.model_calls[-1][1].get("Authorization") == f"Bearer {KEY_A}"
    # 编辑时改了地址、没重填 key：拒绝复用旧地址的 key
    with pytest.raises(RpcError) as e:
        await mapp.rpc_call("models.upstream_models", {"id": a, "base_url": f"{server.url}/b/v1"})
    assert e.value.code == "bad_request" and "重新填 key" in str(e.value)
    # 重填 key 后可正常获取新地址的模型
    server.model_modes["b"] = {"json": {"data": [{"id": "m-b"}]}}
    r = await mapp.rpc_call("models.upstream_models", {"id": a, "base_url": f"{server.url}/b/v1", "key": KEY_B})
    assert r["ok"] is True and r["models"] == [{"id": "m-b"}]
    assert server.model_calls[-1][1].get("Authorization") == f"Bearer {KEY_B}"


async def test_upstream_models_graceful_errors(mapp, server, monkeypatch):
    import httpx

    server.model_modes["a"] = {"status": 401, "json": {"error": {"message": f"Incorrect API key provided: {KEY_A}"}}}
    r = await _upstream(mapp, server)
    assert r["ok"] is False and r["models"] == [] and r["error_kind"] == "auth"
    assert "key" in r["error"] and r["error_detail"] is None and KEY_A not in json.dumps(r)
    assert "1111" not in json.dumps(r) and "HTTP 401" not in json.dumps(r)

    server.model_modes["a"] = {"status": 403, "json": {"error": "forbidden"}}
    r = await _upstream(mapp, server)
    assert r["ok"] is False and r["error_kind"] == "forbidden" and r["error"]

    server.model_modes["a"] = {"status": 404, "json": {"error": "Not Found"}}
    r = await _upstream(mapp, server)
    assert r["ok"] is False and r["models"] == [] and r["error_kind"] == "address"
    assert "/models" not in r["error"] and "手动" in r["error"] and r["error_detail"] is None and "404" not in json.dumps(r)

    server.model_modes["a"] = {"status": 429, "json": {"error": {"message": "Rate limit reached"}}}
    r = await _upstream(mapp, server)
    assert r["ok"] is False and r["error_kind"] == "rate"

    server.model_modes["a"] = {"status": 503, "json": {"error": "engine restarting"}}
    r = await _upstream(mapp, server)
    assert r["ok"] is False and r["error_kind"] == "upstream"

    server.model_modes["a"] = {"json": {"data": []}}
    r = await _upstream(mapp, server)
    assert r["ok"] is False and r["models"] == [] and "手动" in r["error"] and "模型" in r["error"]

    server.model_modes["a"] = {"raw": "<html>not json</html>", "content_type": "text/html"}
    r = await _upstream(mapp, server)
    assert r["ok"] is False and r["error_kind"] == "upstream" and "无法读取模型列表" in r["error"]
    assert r["error_detail"] is None and "JSON" not in json.dumps(r)

    server.model_modes["a"] = {"json": {"unexpected": []}}
    r = await _upstream(mapp, server)
    assert r["ok"] is False and r["models"] == [] and "模型列表" in r["error"]

    # 超时：不抛未捕获异常
    class TimeoutHTTP:
        async def get(self, *a, **k):
            raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(mapp.llm, "http", lambda prov: TimeoutHTTP())
    r = await _upstream(mapp, server)
    assert r["ok"] is False and r["models"] == [] and r["error_kind"] == "timeout"
    assert "很久没有回应" in r["error"]


async def test_upstream_models_connect_error_and_readonly(mapp, server):
    r = await mapp.rpc_call("models.upstream_models", {"base_url": "http://127.0.0.1:9/v1", "key": KEY_A})
    assert r["ok"] is False and r["models"] == [] and r["error_kind"] == "connect"
    assert r["error"].startswith("连不上模型来源") and "Connect" not in r["error"]

    a = (await add(mapp, server, "a", KEY_A))["id"]
    server.model_modes["a"] = {"json": {"data": [{"id": "m-a"}]}}
    kv0 = mapp.db.kv_get("models.sources")
    files0 = sorted(p.name for p in mapp.model_sources.dir.iterdir())
    providers0 = [(p.name, p.base_url) for p in mapp.cfg.providers]
    sources0 = list(mapp.cfg.sources)
    r = await mapp.rpc_call("models.upstream_models", {"id": a, "base_url": f"{server.url}/a/v1"})
    assert r["ok"] is True
    assert mapp.db.kv_get("models.sources") == kv0
    assert sorted(p.name for p in mapp.model_sources.dir.iterdir()) == files0
    assert [(p.name, p.base_url) for p in mapp.cfg.providers] == providers0
    assert list(mapp.cfg.sources) == sources0


async def test_upstream_models_rejects_key_with_whitespace_and_non_owner(mapp, server):
    from types import SimpleNamespace

    from pam.base.rpc_base import RpcError
    from pam.entry.rpc import Rpc

    with pytest.raises(RpcError) as e:
        await _upstream(mapp, server, key="sk bad key")
    assert e.value.code == "bad_request" and "空白" in str(e.value)
    c = SimpleNamespace(who={"node_id": "vnc-viewer", "platform": "web"}, platform="web", node_ids=set(), public=False, origin=None)
    with pytest.raises(RpcError) as e:
        await Rpc(mapp, background=lambda x: None).call("models.upstream_models", {"base_url": f"{server.url}/a/v1"}, c)
    assert e.value.code in ("forbidden", "denied")
    assert server.model_calls == []  # 非 owner 在发请求前就被拒

async def test_legacy_check_is_clean_on_read_without_rewriting_source(mapp, server):
    from pam.model.model_errors import message

    saved = await add(mapp, server, "a", KEY_A)
    data = mapp.model_sources._load()
    data["items"][0]["checks"] = [{"id": "reply", "ok": False, "error_kind": "auth",
        "error": "LLMError: HTTP 401: {}", "error_detail": "/Users/me/token_file", "detail": "Traceback"}]
    mapp.model_sources._save(data)
    before = mapp.db.kv_get("models.sources")
    rows = (await mapp.rpc_call("models.list", {}))["sources"]
    ck = next(r for r in rows if r["id"] == saved["id"])["checks"][0]
    assert ck["error"] == message("auth") and ck["error_detail"] is None and ck["detail"] == ""
    assert mapp.db.kv_get("models.sources") == before


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_model_failure_guidance_keeps_request_outcome_without_jargon(lang):
    from pam.model.model_errors import message

    for kind in ("credential_missing", "credential_unreadable", "resource_lease_unavailable", "resource_lease_unknown",
                 "upstream_models_not_found", "upstream_models_no_list", "upstream_models_invalid_json", "upstream_models_empty"):
        text = message(kind, lang)
        for forbidden in ("租约", "协调器", "凭据文件", "credential file", "lease", "authority", "/models", "JSON"):
            assert forbidden not in text
    assert ("没有发出" if lang == "zh" else "not sent") in message("resource_lease_unavailable", lang)
    assert ("先查看对话" if lang == "zh" else "Check the chat") in message("resource_lease_unknown", lang)

async def test_english_source_validation_is_returned_without_exception_name(mapp):
    from pam.model.model_errors import classify

    mapp.cfg.language = "en"
    for method, draft, text in (
        ("models.test", {"base_url": "http://127.0.0.1", "model": ""}, "Enter a model name."),
        ("models.upstream_models", {"base_url": "http://127.0.0.1", "key": "bad key"}, "Remove any spaces from the API key."),
        ("models.test", {"base_url": "http://[", "key": KEY_B, "model": "one"}, "Check the host and port in the API address."),
        ("models.upstream_models", {"base_url": "http://[", "key": KEY_B}, "Check the host and port in the API address."),
        ("models.test", {"base_url": "invalid", "model": "one"}, "Start the API address with http:// or https://."),
    ):
        with pytest.raises(RpcError) as exc:
            await mapp.rpc_call(method, draft)
        assert exc.value.code == "bad_request" and str(exc.value) == text
    assert classify(401, "Incorrect API key provided. See https://example.org/billing") == "auth"
