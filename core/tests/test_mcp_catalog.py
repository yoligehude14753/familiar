# MCP 服务推荐清单（mcp_catalog.py）：新装的 Familiar 连接器页不再是空的。
# 覆盖：随包清单校验、联网同步（缓存 / 撤掉 / 坏文档不覆盖）、从清单「连接」写配置并真起服务注册工具、「断开」只删自己写的那段、用户自己配的服务不被动。
# 不连网：同步用假的下载函数；起服务用临时的假 uvx（脚本里跑真的 MCP SDK stdio 服务）。
import json
import os
import stat
import sys
from types import SimpleNamespace

import pytest

from pam.tools.mcp import mcp_catalog
from pam.mcp_tools import stop_all_mcp_clients
from pam.entry.muse_rpc import routes as muse_routes
from rpc_util import fns
from pam.base.rpc_base import RpcError

SERVER = ("from mcp.server.mcpserver import MCPServer\ns = MCPServer('qa')\n"
          "@s.tool()\ndef echo() -> str:\n    return 'ok'\ns.run()\n")


def rpc(app):
    return fns(muse_routes(app, None))


def rows(listed):
    return {r["id"]: r for r in listed["connectors"] if r["id"].startswith("mcp:")}


def fake_uvx(app, monkeypatch):
    """PATH 上放一个叫 uvx 的脚本，起的是临时的 qa 服务（清单里的命令只认 npx / uvx）。"""
    bin_dir = app.cfg.data_dir / "fakebin"
    bin_dir.mkdir()
    (app.cfg.data_dir / "qa_srv.py").write_text(SERVER)
    uvx = bin_dir / "uvx"
    uvx.write_text(f'#!/bin/sh\nexec {sys.executable} {app.cfg.data_dir / "qa_srv.py"}\n')
    uvx.chmod(uvx.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")


def put_cache(app, *entries):
    (app.cfg.data_dir / mcp_catalog.CACHE_NAME).write_text(json.dumps({"version": 1, "entries": list(entries)}, ensure_ascii=False))


QA = {"id": "qa", "order": 5, "name": {"zh": "测试服务", "en": "QA service"}, "summary": {"zh": "测试用。", "en": "For tests."},
      "transport": "stdio", "command": "uvx", "args": ["qa-server"]}


# ---------- 新用户装完什么都没配也有东西 ----------
async def test_fresh_install_lists_bundled_catalog(app):
    assert not (app.cfg.data_dir / "mcp_servers.toml").exists()  # 新装：没有任何 MCP 配置
    listed = await rpc(app)["connectors.list"]({}, None)
    mcp = rows(listed)
    assert set(mcp) >= {"mcp:fetch", "mcp:time", "mcp:sequential_thinking"}
    assert "mcp:context7" not in mcp
    for r in mcp.values():
        assert r["status"] == "disconnected" and r["issues"] == []
        if r.get("login"):  # 内置连接器（飞书）：不写 MCP 配置，直接「连接」走一键登录
            assert r["capabilities"] == {"connect": False, "disconnect": False, "check": False, "login": True, "logout": False}
            continue
        # 未配置的推荐项：点「连接」才写配置、起服务；远程 OAuth 服务另给「登录」（先连接、401 之后再登录）
        # 要 Key 的服务（Firecrawl / Apify）不给「连接」：卡片上给的是「测试并保存」（connectors.configure），没 Key 起不来
        assert r["capabilities"] == {"connect": r["auth"] != "api_key", "disconnect": False, "check": False,
                                     "login": r.get("auth") == "oauth", "logout": False}
    assert r["name"] and r["summary"]
    assert mcp["mcp:fetch"]["name"] == "网页抓取"
    assert not (app.cfg.data_dir / "mcp_servers.toml").exists()  # 只是列出，不写配置、不起进程


async def test_bundled_oauth_services_are_listed_and_connectable(app):
    """常用平台随包预置：飞书、Slack、Notion 等以远程 OAuth 服务出现，连接前不用先填任何密钥。"""
    mcp = rows(await rpc(app)["connectors.list"]({}, None))
    for cid in ("slack", "notion", "linear", "atlassian", "sentry", "stripe", "figma", "github"):
        row = mcp[f"mcp:{cid}"]
        assert row["auth"] == "oauth" and row["capabilities"]["connect"] is True and row["capabilities"]["login"] is True
        assert row["logged_in"] is False and row["status"] == "disconnected" and row["name"]


async def test_builtin_feishu_is_one_click_not_mcp(app):
    """飞书是内置连接器：不需要预装、不走 MCP、不要回环回调——点「连接」由 Core 按 lark-cli 的协议建应用 + 设备码授权。"""
    row = rows(await rpc(app)["connectors.list"]({}, None))["mcp:feishu"]
    assert row["login"] == "feishu_one_click" and row["capabilities"]["login"] is True
    assert row["capabilities"]["connect"] is False and row["logged_in"] is False


async def test_catalog_follows_language(app):
    app.cfg.language = "en"
    assert rows(await rpc(app)["connectors.list"]({}, None))["mcp:fetch"]["name"] == "Web fetch"


def test_bundled_catalog_is_valid_and_safe():
    raw = json.loads(mcp_catalog.BUNDLED.read_text(encoding="utf-8"))
    got = mcp_catalog.bundled()
    assert len(got) == len(raw["entries"]) >= 3  # 每一条都过了校验，没有被悄悄丢掉
    for e in got:
        assert e.get("login") in (None, "feishu_one_click")  # 内置连接器没有 transport，靠 login 标明登录方式
        assert e["kind"] in ("mcp", "search_provider") and e["category"] in ("search", "travel", "workspace")
        if e.get("login"):
            continue
        if e["kind"] == "search_provider":  # 搜索卡：只说哪个后端、要填哪几个变量，没有 transport / 命令行
            assert "transport" not in e and e["auth"] in ("none", "api_key") and e["backend"]
            continue
        assert e["transport"] in ("stdio", "http")
        assert e.get("command") in (None, "npx", "uvx") and "env" not in e and "headers" not in e
        # 清单里只有变量名，没有值；要 Key 的服务才带 fields
        assert (e["auth"] == "api_key") == bool(e.get("fields"))


def test_bundled_catalog_has_the_search_and_travel_cards():
    """D9/D10 的卡片随包带着：五张联网搜索卡、抓取两张、两张免 Key 的机票服务（默认开着）。"""
    got = {e["id"]: e for e in mcp_catalog.bundled()}
    assert {cid for cid, e in got.items() if e["kind"] == "search_provider"} == {"tavily", "brave", "exa", "searxng", "grok"}
    assert all(got[cid]["category"] == "search" and got[cid]["key_guide"]["zh"] for cid in ("tavily", "brave", "exa", "searxng", "grok"))
    assert {got[cid]["category"] for cid in ("firecrawl", "apify")} == {"workspace"}
    for cid in ("fli", "routeanyday"):
        assert got[cid]["category"] == "travel" and got[cid]["auth"] == "none" and got[cid].get("default") is True
    # 包名要带 [mcp] 额外依赖：只写 `flights` 时 fli-mcp 起来第一句就是「MCP dependencies are not installed」然后退出（FIX-FLI）
    assert got["fli"]["args"] == ["--from", "flights[mcp]", "fli-mcp"]  # 随包那份才允许 --from
    assert got["routeanyday"]["url"] == "https://routeanyday.com/mcp"


# ---------- 校验 ----------
@pytest.mark.parametrize("bad", [
    {**QA, "command": "bash"},  # 只认 npx / uvx
    {**QA, "command": "/usr/bin/uvx"},
    {**QA, "id": "Qa"}, {**QA, "id": "../x"}, {**QA, "id": ""},
    {**QA, "transport": "sse"},
    {**QA, "args": "qa"}, {**QA, "args": ["a"] * 17}, {**QA, "args": ["x\nrm"]},
    {**QA, "name": {"en": "x"}}, {**QA, "summary": {"zh": ""}},
    {"id": "web", "name": QA["name"], "summary": QA["summary"], "transport": "http", "url": "http://example.com/mcp"},  # 只收 https
    {"id": "web", "name": QA["name"], "summary": QA["summary"], "transport": "http", "url": "https://a b"},
])
def test_clean_rejects_unsafe_entries(bad):
    assert mcp_catalog.clean(bad) is None


def test_clean_accepts_and_drops_unknown_fields():
    e = mcp_catalog.clean({**QA, "env": {"KEY": "x"}, "headers": {"A": "b"}})
    assert e is not None and "env" not in e and "headers" not in e
    assert mcp_catalog.clean({"id": "web", "name": QA["name"], "summary": QA["summary"], "transport": "http", "url": "https://example.com/mcp"})["url"]
    assert mcp_catalog.clean({"id": "fetch", "retired": True}) == {"id": "fetch", "retired": True}


SEARCH = {"id": "exa", "kind": "search_provider", "backend": "exa", "auth": "api_key", "category": "search",
          "name": QA["name"], "summary": QA["summary"],
          "fields": [{"key": "PAM_EXA_API_KEY", "label": {"zh": "API Key"}, "secret": True}],
          "key_guide": {"zh": "去控制台拿", "url": "https://dashboard.exa.ai/api-keys"}}


def test_clean_handles_the_new_card_fields():
    """D9 的卡片字段：kind / category / auth / fields / key_guide / default；形状不对一律丢掉。"""
    e = mcp_catalog.clean(SEARCH)
    assert e["kind"] == "search_provider" and e["auth"] == "api_key" and e["backend"] == "exa"
    assert e["fields"][0] == {"key": "PAM_EXA_API_KEY", "label": {"zh": "API Key", "en": "API Key"},
                              "placeholder": {"zh": "", "en": ""}, "secret": True, "required": True}
    assert e["key_guide"] == {"zh": "去控制台拿", "en": "去控制台拿", "url": "https://dashboard.exa.ai/api-keys"}
    assert mcp_catalog.clean({**SEARCH, "key_guide": {"zh": "x", "url": ""}})["key_guide"]["url"] == ""
    for bad in ({**SEARCH, "kind": "plugin"}, {**SEARCH, "category": "games"}, {**SEARCH, "auth": "bearer"},
                {**SEARCH, "transport": "http", "url": "https://x.example"}, {**SEARCH, "backend": "../x"},
                {**SEARCH, "fields": [{"key": "path", "label": {"zh": "x"}}]},
                {**SEARCH, "fields": [{"key": "PAM_X_KEY", "label": {"zh": "x"}, "secret": "yes"}]},
                {**SEARCH, "key_guide": {"zh": "x", "url": "http://insecure.example"}},
                {**QA, "default": "yes"}, {**QA, "auth": "api_key"}):  # 要 Key 的 MCP 卡得写出要填哪几个变量
        assert mcp_catalog.clean(bad) is None, bad
    assert mcp_catalog.clean({**QA, "default": True})["default"] is True


def test_from_flag_is_only_allowed_in_the_bundled_catalog():
    """`uvx --from flights[mcp] fli-mcp` 只在随包那份里放行；同步来的清单用 --from 照样丢掉（它能把下载源换到别处）。"""
    fli = {"id": "fli", "name": QA["name"], "summary": QA["summary"], "transport": "stdio", "command": "uvx",
           "args": ["--from", "flights[mcp]", "fli-mcp"]}
    assert mcp_catalog.clean(fli, trusted=True)["args"] == ["--from", "flights[mcp]", "fli-mcp"]
    assert mcp_catalog.clean(fli) is None
    assert mcp_catalog.clean({**QA, "args": ["-y", "x"]})["args"] == ["-y", "x"]


def test_parse_drops_bad_rows_but_rejects_bad_documents():
    doc = json.dumps({"version": 1, "entries": [QA, {**QA, "command": "bash", "id": "evil"}, QA]})
    assert [e["id"] for e in mcp_catalog.parse(doc)] == ["qa"]  # 坏的丢、重复的只留第一条
    for bad in ('{"version": 2, "entries": []}', '{"version": 1}', "[]", "not json", json.dumps({"version": 1, "entries": [QA] * 201})):
        with pytest.raises(ValueError):
            mcp_catalog.parse(bad)


# ---------- 包内 + 缓存 ----------
async def test_cache_overrides_adds_and_retires(app):
    put_cache(app, QA, {**QA, "id": "fetch", "name": {"zh": "新名字"}, "command": "uvx"}, {"id": "time", "retired": True})
    mcp = rows(await rpc(app)["connectors.list"]({}, None))
    assert "mcp:qa" in mcp and "mcp:time" not in mcp  # 同步来的新增、撤掉
    assert mcp["mcp:fetch"]["name"] == "新名字"  # 同 id 缓存覆盖包内
    assert "mcp:sequential_thinking" in mcp  # 没提到的包内项还在


def test_legacy_brand_is_migrated_from_cached_localized_text(app):
    from pathlib import Path
    old = json.loads((Path(__file__).resolve().parents[1] / "src/pam/data/pre_rename_identity.json").read_text(encoding="utf-8"))["product_names"][0]
    old_low = old.lower()
    legacy = {**QA, "id": "fetch", "name": {"zh": f"{old} 网页抓取", "en": f"{old} web fetch"},
              "summary": {"zh": f"让 {old} 读取一个网址的内容。", "en": f"Let {old} read a web address."},
              "aliases": [f"{old} helper"]}
    put_cache(app, legacy)

    entry = mcp_catalog.get(app.cfg.data_dir, "fetch")
    assert entry is not None
    assert entry["name"] == {"zh": "Familiar 网页抓取", "en": "Familiar web fetch"}
    assert entry["summary"] == {"zh": "让 Familiar 读取一个网址的内容。", "en": "Let Familiar read a web address."}
    assert entry["aliases"] == ["Familiar helper"]
    assert old not in json.dumps(mcp_catalog.publish_doc(app.cfg.data_dir), ensure_ascii=False)
    assert mcp_catalog.visible_text(f"{old_low}-desktop {old}-desktop {old}@example.com {old}+tag@example.com {old}.example {old}147 {old}. {old}") == \
        f"{old_low}-desktop {old}-desktop {old}@example.com {old}+tag@example.com {old}.example {old}147 Familiar. Familiar"
    assert mcp_catalog.clean({**QA, "name": {"zh": f"{old} " * 10}}) is None


async def test_broken_cache_falls_back_to_bundled(app):
    (app.cfg.data_dir / mcp_catalog.CACHE_NAME).write_text("{坏的")
    assert "mcp:fetch" in rows(await rpc(app)["connectors.list"]({}, None))


# ---------- 写配置 / 删配置 ----------
def test_add_and_remove_keep_user_content(tmp_path):
    cfg = tmp_path / "mcp_servers.toml"
    mine = '# 我自己的\n[servers.mine]\ntransport = "stdio"\ncommand = "npx"\nargs = ["-y", "x"]\n'
    cfg.write_text(mine)
    e = mcp_catalog.clean(QA)
    mcp_catalog.add_server(tmp_path, e, "zh")
    servers = mcp_catalog.configured(tmp_path)
    assert servers["qa"]["catalog"] == "qa" and servers["qa"]["args"] == ["qa-server"] and servers["mine"]["command"] == "npx"
    assert cfg.read_text().startswith(mine)  # 用户原有内容原样在前
    assert stat.S_IMODE(cfg.stat().st_mode) == 0o600
    with pytest.raises(FileExistsError):
        mcp_catalog.add_server(tmp_path, e, "zh")
    assert mcp_catalog.remove_server(tmp_path, "qa") is True
    assert cfg.read_text() == mine  # 删得干干净净，用户的不动
    assert mcp_catalog.remove_server(tmp_path, "qa") is False


def test_remove_never_touches_user_written_section_with_same_id(tmp_path):
    (tmp_path / "mcp_servers.toml").write_text('[servers.qa]\ntransport = "stdio"\ncommand = "npx"\n')
    assert mcp_catalog.remove_server(tmp_path, "qa") is False
    assert "qa" in mcp_catalog.configured(tmp_path)
    with pytest.raises(FileExistsError):
        mcp_catalog.add_server(tmp_path, mcp_catalog.clean(QA), "zh")


def test_add_refuses_to_rewrite_a_broken_file(tmp_path):
    (tmp_path / "mcp_servers.toml").write_text("[servers.x\n")
    with pytest.raises(ValueError):
        mcp_catalog.add_server(tmp_path, mcp_catalog.clean(QA), "zh")
    assert (tmp_path / "mcp_servers.toml").read_text() == "[servers.x\n"


def test_block_survives_quotes_in_text(tmp_path):
    e = mcp_catalog.clean({**QA, "name": {"zh": '带"引号"和\\反斜杠'}, "args": ['a"b', "c\\d"]})
    mcp_catalog.add_server(tmp_path, e, "zh")
    s = mcp_catalog.configured(tmp_path)["qa"]
    assert s["name"] == '带"引号"和\\反斜杠' and s["args"] == ['a"b', "c\\d"]


# ---------- 连接 / 断开（真起服务） ----------
async def test_connect_starts_real_server_and_disconnect_removes_it(app, monkeypatch):
    fake_uvx(app, monkeypatch)
    put_cache(app, QA)
    m = rpc(app)
    try:
        r = (await m["connectors.connect"]({"id": "mcp:qa"}, None))["connector"]
        assert r["status"] == "connected" and r["issues"] == [] and r["name"] == "测试服务"
        assert r["capabilities"] == {"connect": False, "disconnect": True, "check": False, "login": False, "logout": False}
        assert app.tools.get("mcp.qa.echo") is not None  # 工具立刻可用，不用重启 Core
        assert 'catalog = "qa"' in (app.cfg.data_dir / "mcp_servers.toml").read_text()
        assert rows(await m["connectors.list"]({}, None))["mcp:qa"]["status"] == "connected"
        assert (await m["connectors.get"]({"id": "mcp:qa"}, None))["connector"]["status"] == "connected"

        r = (await m["connectors.disconnect"]({"id": "mcp:qa"}, None))["connector"]
        assert r["status"] == "disconnected" and r["capabilities"]["connect"] is True  # 回到「可用」
        assert app.tools.get("mcp.qa.echo") is None and "qa" not in app.mcp.clients
        assert "qa" not in mcp_catalog.configured(app.cfg.data_dir)
        assert (app.cfg.data_dir / "mcp_servers.toml").read_text().strip() == ""

        again = (await m["connectors.connect"]({"id": "mcp:qa"}, None))["connector"]  # 断开后可以再连
        assert again["status"] == "connected" and app.tools.get("mcp.qa.echo") is not None
    finally:
        await stop_all_mcp_clients(app)


async def test_connect_failure_keeps_entry_with_reason_and_can_be_removed(app, monkeypatch):
    from pam.tools.mcp import mcp_client

    monkeypatch.setenv("PATH", str(app.cfg.data_dir))  # 找不到 uvx
    # 这台电脑上也没有 uv —— 不然会按 FIX-FLI 那条回退去找随包 / Homebrew 的 uv，跑到真网络上去
    monkeypatch.delenv("PAM_UV", raising=False)
    monkeypatch.setattr(mcp_client, "BIN_DIRS", ())
    put_cache(app, QA)
    m = rpc(app)
    r = (await m["connectors.connect"]({"id": "mcp:qa"}, None))["connector"]
    # uvx 的服务、这台电脑又没有 uv / uvx：reason 是 runtime_missing（服务卡写「这台电脑还没装运行组件」，
    # 不是「找不到启动命令」那句内部话 —— 见 FIX-FLI 与 web/src/lib/connectorIssue.ts）
    assert r["status"] == "disconnected" and [i["code"] for i in r["issues"]] == ["start_failed"] and r["issues"][0]["reason"] == "runtime_missing"
    assert r["capabilities"] == {"connect": True, "disconnect": True, "check": False, "login": False, "logout": False}  # 能重试，也能撤回
    r = (await m["connectors.disconnect"]({"id": "mcp:qa"}, None))["connector"]
    assert r["issues"] == [] and "qa" not in mcp_catalog.configured(app.cfg.data_dir)


async def test_user_configured_server_is_not_managed(app):
    (app.cfg.data_dir / "mcp_servers.toml").write_text('[servers.fetch]\ntransport = "stdio"\ncommand = "npx"\n')
    mcp = rows(await rpc(app)["connectors.list"]({}, None))
    # 同名的清单项被用户自己配的盖住，不重复列；用户自己写的服务也不给登录能力
    assert mcp["mcp:fetch"]["capabilities"] == {"connect": False, "disconnect": False, "check": False, "login": False, "logout": False}
    assert [r for r in (await rpc(app)["connectors.list"]({}, None))["connectors"] if r["id"] == "mcp:fetch"].__len__() == 1
    for action in ("connect", "disconnect"):
        with pytest.raises(RpcError) as exc:
            await rpc(app)[f"connectors.{action}"]({"id": "mcp:fetch"}, None)
        assert exc.value.code == "not_supported"


async def test_connect_unknown_id_is_not_found(app):
    with pytest.raises(KeyError):
        await rpc(app)["connectors.connect"]({"id": "mcp:nope"}, None)


# ---------- 联网同步 ----------
def test_default_sync_source_comes_from_config_table(app):
    got = mcp_catalog.urls(app.cfg.data_dir)
    assert got and all(u.startswith("https://") and u.endswith("/v1/mcp/catalog") for u in got)
    (app.cfg.data_dir / "familiar.env").write_text("PAM_MCP_CATALOG_URL=http://insecure.example/c https://mirror.example/c.json\n")
    assert mcp_catalog.urls(app.cfg.data_dir) == ["https://mirror.example/c.json"]  # 只收 https


async def test_sync_writes_validated_cache_and_tries_next_source(app, monkeypatch):
    (app.cfg.data_dir / "familiar.env").write_text("PAM_MCP_CATALOG_URL=https://down.example/c https://up.example/c\n")
    good = json.dumps({"version": 1, "entries": [QA, {**QA, "id": "evil", "command": "bash"}]}).encode()
    seen = []

    async def get(url):
        seen.append(url)
        if "down" in url:
            raise OSError("连不上")
        return good

    monkeypatch.setattr(mcp_catalog, "_get", get)
    r = await mcp_catalog.sync(app)
    assert seen == ["https://down.example/c", "https://up.example/c"] and r == {"ok": True, "changed": True, "count": 1}
    cached = json.loads((app.cfg.data_dir / mcp_catalog.CACHE_NAME).read_text())
    assert [e["id"] for e in cached["entries"]] == ["qa"]  # 不合格的条目没落盘
    assert "mcp:qa" in rows(await rpc(app)["connectors.list"]({}, None))
    assert (await mcp_catalog.sync(app))["changed"] is False  # 内容一样不重写


async def test_sync_failure_keeps_existing_cache(app, monkeypatch):
    put_cache(app, QA)
    before = (app.cfg.data_dir / mcp_catalog.CACHE_NAME).read_text()

    async def bad_doc(url):
        return b'{"version": 9, "entries": []}'

    async def offline(url):
        raise OSError("离线")

    for fn in (bad_doc, offline):
        monkeypatch.setattr(mcp_catalog, "_get", fn)
        r = await mcp_catalog.sync(app)
        assert r["ok"] is False and r["reason"]
        assert (app.cfg.data_dir / mcp_catalog.CACHE_NAME).read_text() == before
    assert "mcp:fetch" in rows(await rpc(app)["connectors.list"]({}, None))  # 离线也有包内清单


async def test_sync_does_nothing_when_connectors_module_is_off(app, monkeypatch):
    async def get(url):
        raise AssertionError("模块关着不该联网")

    monkeypatch.setattr(mcp_catalog, "_get", get)
    app.modules.set("connectors", False)
    assert (await mcp_catalog.sync(app)) == {"ok": False, "reason": "off"}


async def test_sync_does_not_start_any_server(app, monkeypatch):
    async def get(url):
        return json.dumps({"version": 1, "entries": [QA]}).encode()

    monkeypatch.setattr(mcp_catalog, "_get", get)
    await mcp_catalog.sync(app)
    assert not (app.cfg.data_dir / "mcp_servers.toml").exists() and not app.mcp.clients


def test_publish_doc_round_trips_with_retired_markers(app):
    put_cache(app, QA, {"id": "time", "retired": True})
    doc = mcp_catalog.publish_doc(app.cfg.data_dir)
    again = mcp_catalog.parse(json.dumps(doc))
    assert {e["id"] for e in again} >= {"qa", "fetch", "time"}
    assert next(e for e in again if e["id"] == "time") == {"id": "time", "retired": True}


# ---------- 包的下载源（国内连不上 PyPI / npm） ----------
@pytest.fixture(autouse=True)
def _fresh_probe_memo():
    mcp_catalog._probed.clear()
    yield
    mcp_catalog._probed.clear()


async def test_mirror_env_only_when_official_source_is_unreachable(app, monkeypatch):
    async def down(url):
        return False

    async def up(url):
        return True

    d = app.cfg.data_dir
    monkeypatch.setattr(mcp_catalog, "_reachable", down)
    assert await mcp_catalog.mirror_env(d, "uvx") == {"UV_DEFAULT_INDEX": "https://mirrors.aliyun.com/pypi/simple/"}
    assert await mcp_catalog.mirror_env(d, "npx") == {"npm_config_registry": "https://registry.npmmirror.com"}
    assert await mcp_catalog.mirror_env(d, "bash") == {}
    mcp_catalog._probed.clear()
    monkeypatch.setattr(mcp_catalog, "_reachable", up)
    assert await mcp_catalog.mirror_env(d, "uvx") == {} and await mcp_catalog.mirror_env(d, "npx") == {}
    mcp_catalog._probed.clear()
    monkeypatch.setattr(mcp_catalog, "_reachable", down)
    (d / "familiar.env").write_text("PAM_MCP_PYPI_INDEX=https://pypi.example/simple\nPAM_MCP_NPM_REGISTRY=\n")
    assert await mcp_catalog.mirror_env(d, "uvx") == {"UV_DEFAULT_INDEX": "https://pypi.example/simple"}  # 配置表可换
    assert await mcp_catalog.mirror_env(d, "npx") == {}  # 写成空 = 不换


async def test_catalog_servers_get_mirror_env_but_user_servers_do_not(app, monkeypatch):
    from pam import mcp_tools

    async def down(url):
        return False

    seen = {}

    class Fake:
        alive = True

        def __init__(self, sid, config, log_dir=None, auth=None):
            seen[sid] = config

        async def start(self):
            pass

        async def list_tools(self):
            return []

        async def stop(self):
            pass

    monkeypatch.setattr(mcp_catalog, "_reachable", down)
    monkeypatch.setattr(mcp_tools, "MCPClient", Fake)
    await mcp_tools._start_one(app.tools, app, "a", {"catalog": "a", "transport": "stdio", "command": "uvx", "env": {"UV_DEFAULT_INDEX": "mine"}})
    await mcp_tools._start_one(app.tools, app, "b", {"catalog": "b", "transport": "stdio", "command": "npx"})
    await mcp_tools._start_one(app.tools, app, "c", {"transport": "stdio", "command": "uvx"})
    assert seen["a"]["env"] == {"UV_DEFAULT_INDEX": "mine"}  # 配置里自己写的优先
    assert seen["b"]["env"] == {"npm_config_registry": "https://registry.npmmirror.com"}
    assert "env" not in seen["c"]  # 用户自己配的服务不动


# ---------- 已经连上的清单项跟着包内清单走（FIX-FLI：老版本写下的 `--from flights` 起不来） ----------
def test_refresh_managed_updates_old_fli_args_and_leaves_user_sections(tmp_path):
    """老用户那份 mcp_servers.toml 里 fli 的参数是 `--from flights`（缺 mcp 依赖，一拉就退出）：启动时按包内清单改成
    `flights[mcp]`。用户自己写的段、「断开」过的不动；已经对齐的不重写（文件修改时间不变）。"""
    old = ('# 我自己的\n[servers.mine]\ntransport = "stdio"\ncommand = "npx"\nargs = ["-y", "x"]\n\n'
           '# familiar-catalog:begin fli\n[servers.fli]\ncatalog = "fli"\nname = "Fli 航班"\ntransport = "stdio"\n'
           'command = "uvx"\nargs = ["--from", "flights", "fli-mcp"]\n# familiar-catalog:end fli\n')
    (tmp_path / mcp_catalog.CONFIG_NAME).write_text(old, encoding="utf-8")
    assert mcp_catalog.refresh_managed(tmp_path, "zh") == ["fli"]
    cfg = mcp_catalog.configured(tmp_path)
    assert cfg["fli"]["args"] == ["--from", "flights[mcp]", "fli-mcp"] and cfg["fli"]["command"] == "uvx"
    assert cfg["mine"]["args"] == ["-y", "x"]  # 用户自己写的一个字都没动
    assert mcp_catalog.refresh_managed(tmp_path, "zh") == []  # 已经对齐：不重写
    # 用户点了「断开」：这一段没了，也不会因为刷新又冒出来
    assert mcp_catalog.remove_server(tmp_path, "fli") is True
    assert mcp_catalog.refresh_managed(tmp_path, "zh") == [] and "fli" not in mcp_catalog.configured(tmp_path)


def test_refresh_managed_keeps_password_file_refs(tmp_path):
    """要 Key 的清单项：段被重写时 env 里的 password_file 引用原样搬过去（Key 本身不重新读、也不写进配置）。"""
    old = ('# familiar-catalog:begin firecrawl\n[servers.firecrawl]\ncatalog = "firecrawl"\nname = "Firecrawl"\n'
           'transport = "stdio"\ncommand = "npx"\nargs = ["-y", "firecrawl-mcp"]\n'
           'env = {"FIRECRAWL_API_KEY" = "password_file:/tmp/mcp_firecrawl.key"}\n# familiar-catalog:end firecrawl\n')
    (tmp_path / mcp_catalog.CONFIG_NAME).write_text(old, encoding="utf-8")
    entry = {e["id"]: e for e in mcp_catalog.bundled()}["firecrawl"]
    monkeypatch = pytest.MonkeyPatch()
    try:  # 假装包内清单改了包名 / 参数，看刷新会不会把密钥引用带走
        monkeypatch.setattr(mcp_catalog, "bundled", lambda: [{**entry, "args": ["-y", "firecrawl-mcp@2"]}])
        assert mcp_catalog.refresh_managed(tmp_path, "zh") == ["firecrawl"]
    finally:
        monkeypatch.undo()
    cfg = mcp_catalog.configured(tmp_path)
    assert cfg["firecrawl"]["args"] == ["-y", "firecrawl-mcp@2"]
    assert cfg["firecrawl"]["env"] == {"FIRECRAWL_API_KEY": "password_file:/tmp/mcp_firecrawl.key"}
