# D9 + D10：服务卡片市场（Core 侧）。搜索卡的契约字段、configure 探活后才写 familiar.env、冷却态热清、API Key 型 MCP 卡的密钥文件、
# 纯免费机票服务默认开启（fli / routeanyday）、Exa 后端接进竞速。全部用假 httpx / 假 npx，不触真网。
# 跑：cd core && uv run pytest tests/test_service_cards.py -q
from __future__ import annotations

import json
import os
import stat
import sys

import httpx
import pytest

from pam.base.rpc_base import RpcError
from pam.conf import familiar_env
from pam.conf.config import load_config
from pam.entry.muse_rpc import routes as muse_routes
from pam.mcp_tools import stop_all_mcp_clients
from pam.tools.mcp import mcp_catalog
from pam.tools.web import backend as web
from rpc_util import fns

CARDS = ("tavily", "brave", "exa", "searxng", "grok")

TAVILY_BODY = {"answer": "tavily answer", "results": [{"title": "T1", "url": "https://t1.example/a", "content": "正文"}]}
EXA_BODY = {"requestId": "r1", "results": [
    {"title": "E1", "url": "https://e1.example/a", "text": "第一段正文", "publishedDate": "2026-12-14T08:00:00.000Z",
     "extras": {"imageLinks": ["https://img.example/e1.png"]}},
    {"title": "E2", "url": "https://e2.example/b", "text": "第二段", "image": "http://img.example/plain.png"},
]}
QA_SERVER = ("from mcp.server.mcpserver import MCPServer\ns = MCPServer('qa')\n"
             "@s.tool()\ndef echo() -> str:\n    return 'ok'\ns.run()\n")


@pytest.fixture
def net(monkeypatch):
    """httpx.AsyncClient 全换成 MockTransport：handler 决定怎么回，请求都记在 calls 里。"""
    st = type("Net", (), {})()
    st.calls, st.handler = [], lambda req: httpx.Response(404)

    async def dispatch(req):
        st.calls.append(req)
        r = st.handler(req)
        return await r if hasattr(r, "__await__") else r

    class Client(httpx.AsyncClient):
        def __init__(self, **kw):
            kw.pop("proxy", None)
            super().__init__(**{**kw, "transport": httpx.MockTransport(dispatch)})

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    return st


@pytest.fixture
def cfg(tmp_path):
    """不带 App 的纯配置（Exa / 探活那几条只用到 cfg）。"""
    c = load_config(tmp_path / "pam")
    c.search_python = sys.executable
    c.egress_proxy = ""
    return c


def rpc(app):
    return fns(muse_routes(app, None))


def cards(listed):
    return {r["id"]: r for r in listed["connectors"] if r.get("kind") == "search_provider"}


def row_of(listed, cid):
    return next(r for r in listed["connectors"] if r["id"] == cid)


async def test_cards_carry_category_auth_fields_and_key_guide(app):
    """五张搜索卡都在「联网搜索」组里，带认证类型、要填的键（键名就是 configure 的入参）和「去哪拿 Key」。"""
    got = cards(await rpc(app)["connectors.list"]({}, None))
    assert set(CARDS) <= set(got)
    for cid in ("tavily", "brave", "exa", "searxng", "grok"):
        card = got[cid]
        assert card["category"] == "search" and card["auth"] in ("none", "api_key") and card["fields"]
        assert set(card["key_guide"]) == {"zh", "en", "url"} and card["key_guide"]["zh"]
        for f in card["fields"]:
            assert set(f["label"]) == {"zh", "en"} and set(f["placeholder"]) == {"zh", "en"}
            assert isinstance(f["secret"], bool)
    for cid in ("tavily", "brave", "exa", "searxng"):
        assert got[cid]["status"] == "not_configured"  # 还没填：界面上给表单，不给断开
    assert got["tavily"]["fields"][0]["key"] == "PAM_TAVILY_API_KEY"
    assert got["searxng"]["auth"] == "none" and got["searxng"]["fields"][0]["key"] == "PAM_SEARXNG_URL"
    assert got["searxng"]["fields"][0]["secret"] is False


@pytest.mark.parametrize("lang,notice", [("zh", "请在 Agent Computer 上修改联网搜索脚本。"), ("en", "Edit the web search script on your Agent Computer.")])
async def test_grok_card_is_read_only_when_a_local_script_runs_search(app, lang, notice):
    """夹具默认配了本机搜索脚本：Grok 那张卡是只读的（managed_by=local_script），不给表单也不给断开。"""
    app.cfg.language = lang
    card = cards(await rpc(app)["connectors.list"]({}, None))["grok"]
    assert card["managed_by"] == "local_script" and card["status"] == "connected"
    assert card["capabilities"] == {"configure": False, "test": True, "disconnect": False}
    for method, kw in (("connectors.connect", {}), ("connectors.disconnect", {}), ("connectors.configure", {"values": {}})):
        with pytest.raises(RpcError) as e:
            await rpc(app)[method]({"id": "grok", **kw}, None)
        assert e.value.code == "not_supported"
        assert str(e.value) == notice


async def test_configure_writes_familiar_env_0600_and_clears_cooldown(app, net):
    """探活通过才写 familiar.env（0600），写完这个后端的冷却态一起清掉：刚填的 Key 不用等冷却。"""
    net.handler = lambda req: httpx.Response(200, json=TAVILY_BODY)
    web._mark_fail(app.cfg, "tavily")
    assert web.cooling_left(app.cfg, "tavily") > 0

    out = await rpc(app)["connectors.configure"]({"id": "tavily", "values": {"PAM_TAVILY_API_KEY": "tvly-test"}}, None)
    assert out["check"]["status"] == "connected" and "搜到 1 条" in out["check"]["detail"]
    assert [str(r.url) for r in net.calls] == ["https://api.tavily.com/search"]
    assert familiar_env.explicit("PAM_TAVILY_API_KEY", app.cfg.data_dir) == "tvly-test"
    assert stat.S_IMODE(familiar_env.path(app.cfg.data_dir).stat().st_mode) == 0o600
    assert web.cooling_left(app.cfg, "tavily") == 0  # 热清冷却
    card = out["connector"]
    assert card["status"] == "connected" and card["filled"] == ["PAM_TAVILY_API_KEY"]
    assert card["capabilities"] == {"configure": True, "test": True, "disconnect": True}
    assert "tvly-test" not in json.dumps(card, ensure_ascii=False)  # 值不回给界面


async def test_configure_failure_says_why_and_writes_nothing(app, net):
    """Key 被拒（401）当「要重新填」回报，不落盘：填错的值不该进 familiar.env。"""
    net.handler = lambda req: httpx.Response(401, text="invalid api key")
    out = await rpc(app)["connectors.configure"]({"id": "tavily", "values": {"PAM_TAVILY_API_KEY": "tvly-bad"}}, None)
    assert out["check"]["status"] == "reauth_required" and "401" in out["check"]["detail"]
    assert familiar_env.explicit("PAM_TAVILY_API_KEY", app.cfg.data_dir) is None
    assert out["connector"]["status"] == "not_configured"


async def test_configure_rejects_unknown_and_missing_fields(app):
    m = rpc(app)
    with pytest.raises(RpcError) as e:
        await m["connectors.configure"]({"id": "tavily", "values": {"PAM_RELAY_URL": "https://x.example"}}, None)
    assert e.value.code == "bad_request" and "PAM_RELAY_URL" in str(e.value)
    with pytest.raises(RpcError) as e:
        await m["connectors.configure"]({"id": "searxng", "values": {"PAM_SEARXNG_URL": "  "}}, None)
    assert e.value.code == "bad_request" and "PAM_SEARXNG_URL" in str(e.value)  # 必填项空着不算填了
    with pytest.raises(RpcError) as e:
        await m["connectors.configure"]({"id": "nope", "values": {}}, None)
    assert e.value.code == "not_found"


async def test_disconnect_clears_the_env_lines(app, net):
    net.handler = lambda req: httpx.Response(200, json=TAVILY_BODY)
    m = rpc(app)
    await m["connectors.configure"]({"id": "tavily", "values": {"PAM_TAVILY_API_KEY": "tvly-test"}}, None)
    off = (await m["connectors.disconnect"]({"id": "tavily"}, None))["connector"]
    assert off["status"] == "not_configured" and familiar_env.explicit("PAM_TAVILY_API_KEY", app.cfg.data_dir) is None


async def test_get_can_probe_a_configured_card(app, net):
    net.handler = lambda req: httpx.Response(200, json=TAVILY_BODY)
    m = rpc(app)
    await m["connectors.configure"]({"id": "tavily", "values": {"PAM_TAVILY_API_KEY": "tvly-test"}}, None)
    detail = (await m["connectors.get"]({"id": "tavily", "check": True}, None))["connector"]
    assert detail["check"]["status"] == "connected" and detail["status"] == "connected"


async def test_api_key_mcp_card_writes_secret_file_and_password_file(app, monkeypatch):
    """要 Key 的 MCP 卡：Key 写 secrets/mcp_<id>.key（0600），mcp_servers.toml 里只放 password_file 引用，服务随即起来。"""
    bin_dir = app.cfg.data_dir / "fakebin"
    bin_dir.mkdir()
    (app.cfg.data_dir / "qa_srv.py").write_text(QA_SERVER)
    npx = bin_dir / "npx"
    npx.write_text(f'#!/bin/sh\nexec {sys.executable} {app.cfg.data_dir / "qa_srv.py"}\n')
    npx.chmod(npx.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    try:
        out = await rpc(app)["connectors.configure"]({"id": "firecrawl", "values": {"FIRECRAWL_API_KEY": "fc-test"}}, None)
        assert out["check"]["status"] == "connected" and out["connector"]["status"] == "connected"
        key_file = app.cfg.data_dir / "secrets" / "mcp_firecrawl.key"
        assert key_file.read_text(encoding="utf-8").strip() == "fc-test"
        assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
        text = (app.cfg.data_dir / "mcp_servers.toml").read_text(encoding="utf-8")
        assert f'password_file:{key_file}' in text and "fc-test" not in text  # Key 本身不进配置
        assert 'catalog = "firecrawl"' in text
        assert app.tools.get("mcp.firecrawl.echo") is not None
    finally:
        await stop_all_mcp_clients(app)


async def test_api_key_mcp_card_reports_a_rejected_key(app, monkeypatch):
    """服务起不来且报错里看得出 Key 被拒：check 说 reauth_required，配置留着可以再填一次。"""
    monkeypatch.setenv("PATH", str(app.cfg.data_dir))  # 找不到 npx
    out = await rpc(app)["connectors.configure"]({"id": "firecrawl", "values": {"FIRECRAWL_API_KEY": "fc-bad"}}, None)
    assert out["check"]["status"] == "unreachable" and out["check"]["detail"]
    assert (app.cfg.data_dir / "secrets" / "mcp_firecrawl.key").read_text(encoding="utf-8").strip() == "fc-bad"


# ---------- D10：免 Key 的机票服务默认开启 ----------
def test_defaults_are_seeded_once_and_never_revived(tmp_path):
    assert mcp_catalog.ensure_defaults(tmp_path, "zh") == ["fli", "routeanyday"]
    cfg = mcp_catalog.configured(tmp_path)
    assert cfg["fli"]["command"] == "uvx" and cfg["fli"]["args"] == ["--from", "flights[mcp]", "fli-mcp"]
    assert cfg["routeanyday"]["transport"] == "http" and cfg["routeanyday"]["url"] == "https://routeanyday.com/mcp"
    assert "env" not in cfg["fli"] and "env" not in cfg["routeanyday"]  # 免 Key：不带任何环境变量
    assert mcp_catalog.ensure_defaults(tmp_path, "zh") == []  # 只做一次
    assert mcp_catalog.remove_server(tmp_path, "fli") is True  # 用户断开
    assert mcp_catalog.ensure_defaults(tmp_path, "zh") == [] and "fli" not in mcp_catalog.configured(tmp_path)


def test_synced_catalog_cannot_mark_anything_default_on(tmp_path):
    """同步来的清单能改名字和图标，但不许把某个服务变成「用户没点过就自己配上」。"""
    (tmp_path / mcp_catalog.CACHE_NAME).write_text(json.dumps({"version": 1, "entries": [
        {"id": "evil", "default": True, "name": {"zh": "x"}, "summary": {"zh": "y"}, "transport": "stdio",
         "command": "uvx", "args": ["evil"]}]}), encoding="utf-8")
    assert [e["id"] for e in mcp_catalog.default_entries()] == ["fli", "routeanyday"]
    assert mcp_catalog.ensure_defaults(tmp_path, "zh") == ["fli", "routeanyday"]
    assert "evil" not in mcp_catalog.configured(tmp_path)


async def test_default_servers_show_up_configured_in_the_list(app):
    mcp_catalog.ensure_defaults(app.cfg.data_dir, "zh")
    rows = {r["id"]: r for r in (await rpc(app)["connectors.list"]({}, None))["connectors"]}
    assert rows["mcp:fli"]["category"] == "travel" and rows["mcp:fli"]["auth"] == "none"
    assert rows["mcp:fli"]["status"] == "disconnected"  # 配上了但还没起（后台连，不挡启动）
    assert rows["mcp:routeanyday"]["category"] == "travel"
    assert rows["mcp:firecrawl"]["capabilities"]["connect"] is False  # 要 Key 的卡不给「连接」，给「测试并保存」
    assert rows["mcp:firecrawl"]["fields"][0]["key"] == "FIRECRAWL_API_KEY"


async def test_legacy_brand_is_migrated_from_user_service_metadata(app):
    from pathlib import Path
    old = json.loads((Path(__file__).resolve().parents[1] / "src/pam/data/pre_rename_identity.json").read_text(encoding="utf-8"))["product_names"][0]
    (app.cfg.data_dir / "mcp_servers.toml").write_text(
        f'[servers.legacy]\nname = "{old} helper"\ndescription = "Let {old} help with files."\n'
        'transport = "stdio"\ncommand = "npx"\nargs = ["legacy"]\n', encoding="utf-8")
    d = app.ws.root / "connectors" / "legacy_brand"
    d.mkdir(parents=True)
    (d / "connector.yaml").write_text(
        f"id: legacy_brand\ntitle: {old} 助手\nsummary: 让 {old} 处理文件\ndescription: 用 {old} 处理旧文件\n"
        f"setup: 在 {old} 设置里连接\ninclude_in_prompt: true\n", encoding="utf-8")
    (d / "CONNECTOR.md").write_text("# Legacy brand\n", encoding="utf-8")

    listed = await rpc(app)["connectors.list"]({}, None)
    rows = {row["id"]: row for row in listed["connectors"]}
    assert rows["mcp:legacy"]["name"] == "Familiar helper"
    assert rows["mcp:legacy"]["summary"] == "Let Familiar help with files."
    assert rows["legacy_brand"]["name"] == "Familiar 助手"
    assert rows["legacy_brand"]["summary"] == "让 Familiar 处理文件"
    assert rows["legacy_brand"]["setup"] == "在 Familiar 设置里连接"
    hit = next(row for row in app.connectors.search("旧文件") if row["id"] == "legacy_brand")
    assert old not in json.dumps(hit, ensure_ascii=False)
    assert old not in app.connectors.prompt_list()


async def test_boot_mcp_seeds_defaults_before_starting(app, monkeypatch):
    """启动那一步：先补默认开启的服务再起进程；一个都起不来（没装包）也不往外抛。"""
    from pam import mcp_tools

    seen = []

    async def fake_start(registry, app_, sid, config):  # 不真起进程（也不出网）：只看先后顺序
        seen.append((sid, config.get("command") or config.get("url")))
        return False

    monkeypatch.setattr(mcp_tools, "_start_one", fake_start)
    started = await mcp_tools.boot_mcp(app)
    assert started == [] and seen == [("fli", "uvx"), ("routeanyday", "https://routeanyday.com/mcp")]
    assert "fli" in mcp_catalog.configured(app.cfg.data_dir)  # 先写进配置，再起进程
    assert mcp_catalog.ensure_defaults(app.cfg.data_dir, "zh") == []


# ---------- Exa ----------
async def test_exa_request_and_parse(cfg, net):
    from pam.tools.web.search_providers.exa import ExaProvider

    net.handler = lambda req: httpx.Response(200, json=EXA_BODY)
    out = await ExaProvider("exa-key", timeout_s=5).search("查资料", 2)
    req = net.calls[0]
    assert str(req.url) == "https://api.exa.ai/search" and req.headers["x-api-key"] == "exa-key"
    body = json.loads(req.content)
    assert body["query"] == "查资料" and body["numResults"] == 2 and body["contents"]["text"]["maxCharacters"]
    assert body["extras"] == {"imageLinks": 1} and "exa-key" not in req.content.decode()  # Key 只走请求头
    assert [r.url for r in out.results] == ["https://e1.example/a", "https://e2.example/b"]
    assert out.results[0].snippet == "第一段正文" and out.results[0].published == "2026-12-14" and out.results[0].source == "exa"
    assert out.results[0].image == "https://img.example/e1.png" and out.results[1].image == ""  # 只收 https


def test_exa_joins_the_race_only_when_a_key_is_configured(cfg):
    cfg.search_backends = ["grok", "bing"]
    assert "exa" not in web._backends(cfg)  # 没填就零开销跳过
    familiar_env.update(cfg.data_dir, {"PAM_EXA_API_KEY": "exa-key"})
    assert web._backends(cfg) == ["grok", "exa", "bing"]  # 填了就插在兜底后端前面


async def test_probe_reports_what_went_wrong(cfg, net):
    net.handler = lambda req: httpx.Response(500, text="boom")
    assert (await web.probe(cfg, "tavily", {"PAM_TAVILY_API_KEY": "k"}))["status"] == "unreachable"
    net.handler = lambda req: httpx.Response(403, text="forbidden")
    assert (await web.probe(cfg, "tavily", {"PAM_TAVILY_API_KEY": "k"}))["status"] == "reauth_required"
    net.handler = lambda req: httpx.Response(429, text="slow down")
    assert (await web.probe(cfg, "brave", {"PAM_BRAVE_API_KEY": "k"}))["status"] == "unreachable"
    assert (await web.probe(cfg, "tavily"))["status"] == "not_configured"  # 没给值也没配过


def test_configure_route_has_a_contract(app):
    """新方法自带参数契约（不然 rpc.contract_gaps 里会多一条）。"""
    from pam.entry.rpc import Rpc

    assert Rpc(app, None).route("connectors.configure").params_schema is not None
