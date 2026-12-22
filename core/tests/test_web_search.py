# web_search 多后端竞速（grok 假脚本 + bing 结果页，HTTP 用 httpx.MockTransport，不连网）：都成功（按名次加权合并、URL 去重、条数上限）、
# 排第一的先回就不等后面的、一个失败、一个超时、都失败（报清楚的错，不返回空）；[search] 配置默认值与校验；
# 配置里写着已移除的 strategy、tavily、duckduckgo 键 / 后端：启动报错。
# 跑：~/Documents/pam-muse-ref/tools/slot.sh pytest 3 env PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_web_search.py
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from pam.tools.web import backend as web
from pam.conf.config import load_config
from pam.tools.web.search_providers import is_registered

GROK_OK = """
import json, sys
q = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--query=")), None) or sys.argv[sys.argv.index("--query") + 1]
print(json.dumps({"query": q, "answer": "grok answer", "webSearchResults": [
  {"title": "A1", "url": "https://a.example/1", "preview": "Published: 2026-10-27\\nalpha one"},
  {"title": "Shared", "url": "https://Shared.example/x/", "preview": "shared via grok"},
  {"title": "A3", "url": "https://a.example/3", "preview": "alpha three"}],
  "xposts": [{"name": "bob", "username": "bob", "postId": "9", "text": "hi", "createTime": "2026-10-28T00:00:00Z"}]}))
"""
GROK_FAIL = 'import sys; print("grok-public-web-search: HTTP 502", file=sys.stderr); sys.exit(4)\n'
GROK_SLOW = "import time; time.sleep(60)\n"
Q = "llama-swap"
BING_ITEMS = [("llama-swap shared", "https://shared.example/x#frag", "llama-swap"), ("llama-swap B1", "https://b.example/1", "llama-swap")]
GROK_URLS = ["https://a.example/1", "https://Shared.example/x/", "https://a.example/3"]
BING_URLS = [u for _, u, _ in BING_ITEMS]


def bing_page(items):
    rows = "".join(f'<li class="b_algo"><h2><a href="{u}">{t}</a></h2><p>{s}</p></li>' for t, u, s in items)
    return f"<html><body><ol>{rows}</ol></body></html>"


@pytest.fixture
def cfg(tmp_path):
    c = load_config(tmp_path / "pam")
    c.search_python = sys.executable
    c.search_grok_timeout_s = 20
    c.search_backends = ["grok", "bing"]
    c.egress_proxy = ""
    return c


def grok(cfg, tmp_path, src):
    p = tmp_path / "grok_search.py"
    p.write_text(src)
    cfg.search_script = p


@pytest.fixture
def bing(monkeypatch):
    """httpx.AsyncClient 换成走 MockTransport 的子类；请求记在 requests，handler 决定怎么回。"""
    st = SimpleNamespace(requests=[], handler=lambda req: httpx.Response(200, text=bing_page(BING_ITEMS)))

    async def dispatch(req):
        st.requests.append(req)
        return st.handler(req)

    class Client(httpx.AsyncClient):
        def __init__(self, **kw):
            kw.pop("proxy", None)
            super().__init__(**{**kw, "transport": httpx.MockTransport(dispatch)})

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    return st


async def test_both_ok_rank_merge_dedup(cfg, tmp_path, bing):
    grok(cfg, tmp_path, GROK_OK)
    r = await web.web_search(cfg, Q, 5)
    # shared.example/x 两边都有（grok 第 2、bing 第 1），分最高排第一，只留 grok 那条；其余按 Σ 1/(名次+1)
    assert [x["url"] for x in r["results"]] == ["https://Shared.example/x/", "https://a.example/1", "https://b.example/1", "https://a.example/3"]
    assert r["backends"] == ["grok", "bing"] and r["answer"] == "grok answer" and len(r["xposts"]) == 1 and "note" not in r
    assert r["results"][1]["published"] == "2026-10-27"
    assert len((await web.web_search(cfg, Q, 2))["results"]) == 2


async def test_first_backend_in_config_wins(cfg, tmp_path, bing):
    grok(cfg, tmp_path, GROK_OK)
    cfg.search_backends = ["bing", "grok"]  # 排第一的先回来就用，不等后面的
    r = await web.web_search(cfg, Q, 5)
    assert r["backends"] == ["bing"] and [x["url"] for x in r["results"]] == BING_URLS and "关键词兜底" in r["note"]


async def test_grok_fails_uses_bing(cfg, tmp_path, bing, caplog):
    grok(cfg, tmp_path, GROK_FAIL)
    r = await web.web_search(cfg, Q, 5)
    assert [x["url"] for x in r["results"]] == BING_URLS and r["backends"] == ["bing"] and r["xposts"] == []
    assert "grok 失败" in caplog.text and "HTTP 502" in caplog.text and web.cooling_left(cfg, "grok") > 0


async def test_grok_timeout_uses_bing(cfg, tmp_path, bing, caplog):
    grok(cfg, tmp_path, GROK_SLOW)
    cfg.search_grok_timeout_s = 0.5  # bing 只有 2 条、不够 min_good：等 grok 到它自己超时
    t0 = time.monotonic()
    r = await web.web_search(cfg, Q, 5)
    assert [x["url"] for x in r["results"]] == BING_URLS
    assert time.monotonic() - t0 < 15 and "grok 失败" in caplog.text and "TimeoutError" in caplog.text


async def test_all_fail_raises_clear_error(cfg, tmp_path, bing):
    grok(cfg, tmp_path, GROK_FAIL)

    def refuse(req):
        raise httpx.ConnectError("connection refused", request=req)

    bing.handler = refuse
    with pytest.raises(RuntimeError) as e:
        await web.web_search(cfg, Q)
    msg = str(e.value)
    assert msg.startswith("web_search 全部后端失败：") and "grok RuntimeError: 脚本失败 rc=4" in msg and "HTTP 502" in msg
    assert "bing RuntimeError" in msg and "connection refused" in msg
    cfg.search_backends = []
    with pytest.raises(RuntimeError, match="backends 为空"):
        await web.web_search(cfg, Q)


def test_search_config_defaults_and_validation(tmp_path):
    c = load_config(tmp_path / "a")
    # 默认按质量优先排全 5 个：未配的（searxng / tavily / brave）零开销跳过，bing 永远兜底（WP5）
    assert c.search_backends == ["grok", "searxng", "tavily", "brave", "bing"] and c.search_max_results == 8
    assert c.search_script is None  # 脚本路径不再写死作者本机；没配 = 不用 grok
    assert (c.search_grok_timeout_s, c.search_grok_queue_timeout_s, c.search_bing_timeout_s) == (30, 8, 12)
    # 要等得到正常速度的 grok（实测 10–25 秒），又不能比 grok 自己的超时还长；每个后端都要比 agent 工具超时先到点
    assert c.search_grok_queue_timeout_s < c.search_prefer_wait_s == 25 < c.search_grok_timeout_s < c.tool_timeout_s
    d = tmp_path / "b"
    d.mkdir()
    (d / "config.toml").write_text('[search]\nbackends = ["bing", "bing"]\nbing_timeout_s = 7\n')
    c = load_config(d)
    assert c.search_backends == ["bing"] and c.search_bing_timeout_s == 7 and c.search_grok_timeout_s == 30
    (d / "config.toml").write_text('[search]\nbackends = ["grok", "gork"]\n')
    with pytest.raises(ValueError, match="gork"):
        load_config(d)


def test_removed_search_keys_are_ignored_but_removed_backends_refuse_start(tmp_path):
    # 已移除的键：升级后旧配置还留着，忽略并警告（不拒绝启动）；已移除的后端名仍报错并说怎么改
    for body, bit in (('[search]\nstrategy = "race"\n', "[search] strategy"), ("[search]\ntavily_timeout_s = 12\n", "[search] tavily_timeout_s"),
                      ("[search]\nduckduckgo_timeout_s = 10\n", "[search] duckduckgo_timeout_s")):
        (tmp_path / "config.toml").write_text(body)
        assert any(bit in w and "已移除" in w for w in load_config(tmp_path).config_warnings)
    for name in ("duckduckgo", "gork"):  # tavily 在 WP5 回来了（见 test_search_providers_http.py），不再是未登记的名字
        (tmp_path / "config.toml").write_text(f'[search]\nbackends = ["grok", "{name}"]\n')
        with pytest.raises(ValueError, match=name):
            load_config(tmp_path)
        assert not is_registered(name)


def test_search_script_comes_from_env_or_config(tmp_path, monkeypatch):
    for k in ("PAM_SEARCH_SCRIPT", "PAM_GROK_SEARCH_SCRIPT"):
        monkeypatch.delenv(k, raising=False)
    assert load_config(tmp_path / "a").search_script is None
    d = tmp_path / "b"
    d.mkdir()
    (d / "config.toml").write_text('[search]\nscript = "/opt/grok/search.py"\n')
    assert load_config(d).search_script == Path("/opt/grok/search.py")
    monkeypatch.setenv("PAM_GROK_SEARCH_SCRIPT", "/env/old_name.py")
    assert load_config(d).search_script == Path("/env/old_name.py")  # 环境变量优先于 config.toml
    monkeypatch.setenv("PAM_SEARCH_SCRIPT", "/env/search.py")
    assert load_config(d).search_script == Path("/env/search.py")


async def test_missing_grok_script_degrades_to_other_backends(cfg, bing, monkeypatch):
    """没配 / 找不到 grok 脚本：不报错、不进冷却，直接用 bing 出结果，backends 里不含 grok。"""
    for script in (None, Path("/nonexistent/grok_search.py")):
        cfg.search_script = script
        r = await web.web_search(cfg, Q)
        assert r["backends"] == ["bing"] and r["results"], script
        assert web.cooling_left(cfg, "grok") == 0
