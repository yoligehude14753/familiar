# 设置 › 模型（R24，pam.model_sources）：本机起一个 OpenAI 兼容假服务，覆盖测试通过/失败、key 不外泄、多来源切换与恢复后切回、
# 平台组停用时不偷偷走平台、主备时期用 ha.token 封的 key 标成解不开、导出不带 key。
from __future__ import annotations

import json
import logging
import stat
import time
import zipfile

import pytest
from aiohttp import web

from pam.app import App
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
        self.keys: dict[str, str] = {}

    async def models(self, req: web.Request) -> web.Response:
        return web.json_response({"data": []})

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
        msg: dict = {"role": "assistant", "content": "42"}
        has_img = any(isinstance(m.get("content"), list) and any(p.get("type") == "image_url" for p in m["content"]) for m in body["messages"])
        if has_img and mode == "noimg":
            return web.json_response({"error": {"message": "Invalid content type. image_url is only supported by certain models."}}, status=400)
        if has_img:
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


async def test_failed_test_explains_error_keeps_raw_in_detail_and_saves_nothing(mapp, server):
    server.keys["a"] = KEY_A
    r = await mapp.rpc_call("models.set", {"preset": "custom", "base_url": f"{server.url}/a/v1", "key": KEY_B, "model": "m-a"})
    assert r["saved"] is False and r["ok"] is False
    assert r["error_kind"] == "auth" and "key 不对" in r["error"] and "HTTP" not in r["error"]  # 给用户看的说明
    assert "401" in r["error_detail"] and "Incorrect API key" in r["error_detail"]  # 原始错误收进详情
    assert r["checks"][0]["error_kind"] == "auth" and r["checks"][0]["error_detail"] == r["error_detail"]
    assert KEY_B not in json.dumps(r) and "…2222" in r["error_detail"]  # 上游回显的 key 只留末四位
    assert mapp.db.kv_get("models.sources") is None and not [p for p in mapp.cfg.providers if p.user]
    # 工具调用不通也算不通过；json_schema 不通只记下来、改用工具交结构化结果
    server.mode["b"] = "notools"
    r = await add(mapp, server, "b", KEY_B)
    assert r["saved"] is False and r["checks"][1]["ok"] is False and r["error_kind"] == "unsupported" and "工具" in r["error"]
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

    async def fake_sleep(d):
        sleeps.append(d)

    monkeypatch.setattr("pam.model.llm.asyncio.sleep", fake_sleep)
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

    async def fake_sleep(x):
        sleeps.append(x)

    monkeypatch.setattr("pam.model.llm.asyncio.sleep", fake_sleep)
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
        assert not plat()["in_use"] and app.model_sources.view()["in_use"] is None  # 一条都用不了：不写「正在使用」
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
    assert "Connect" not in r["error"] and "出口代理" not in r["error"] and "ConnectError" in r["error_detail"]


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
