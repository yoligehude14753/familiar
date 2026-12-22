# 出口代理（pam.egress）与模型失败分类（pam.model_errors）：代理选择规则、配置校验、真实走一个本机 HTTP CONNECT 代理、
# 代理没起时报 proxy、海外服务商连不上时提示配出口代理、各家真实回包（11-06 经 edge1 实测）的分类。
from __future__ import annotations

import asyncio

import httpx
import pytest

from pam.conf import deploy_config
from pam.conf.config import Config, Provider, load_config
from pam.guard.egress import check_proxy, is_direct_host, proxy_for, redact
from pam.model.llm import LLMClient, LLMError
from pam.model.model_errors import classify, explain

SOCKS = "socks5h://127.0.0.1:18830"


def cfg(tmp_path, proxy: str = SOCKS, direct: list[str] | None = None) -> Config:
    return Config(data_dir=tmp_path, egress_proxy=proxy, egress_direct=direct or [])


def P(url: str, proxy: str = "") -> Provider:
    return Provider(name="p", base_url=url, proxy=proxy)


# ---------- 代理选择 ----------
@pytest.mark.parametrize("url", ["https://api.openai.com/v1", "https://api.anthropic.com/v1", "https://generativelanguage.googleapis.com/v1beta/openai",
                                 "https://openrouter.ai/api/v1", "https://api.x.ai/v1"])
def test_foreign_goes_through_egress(tmp_path, url):
    assert proxy_for(cfg(tmp_path), P(url)) == SOCKS


@pytest.mark.parametrize("url", ["https://api.deepseek.com/v1", "https://dashscope.aliyuncs.com/compatible-mode/v1", "https://api.moonshot.cn/v1",
                                 "https://open.bigmodel.cn/api/paas/v4", "https://ark.cn-beijing.volces.com/api/v3", "https://foo.example.cn/v1",
                                 "http://127.0.0.1:18099/v1", "http://localhost:8000/v1", "http://10.10.11.198:18081/v1", "http://192.168.1.20/v1",
                                 "http://100.87.251.9:18810/v1", "http://strata:18099/v1", "http://gpu.lan/v1", "http://[::1]:8000/v1"])
def test_domestic_and_local_go_direct(tmp_path, url):
    assert proxy_for(cfg(tmp_path), P(url)) is None


def test_no_global_proxy_means_all_direct(tmp_path):
    c = cfg(tmp_path, proxy="")
    assert proxy_for(c, P("https://api.openai.com/v1")) is None
    assert proxy_for(c, P("https://api.openai.com/v1", "egress")) is None  # 要求走出口但没配：直连（报错时会提示配出口代理）


def test_provider_override(tmp_path):
    c = cfg(tmp_path)
    assert proxy_for(c, P("https://api.openai.com/v1", "direct")) is None
    assert proxy_for(c, P("https://api.deepseek.com/v1", "egress")) == SOCKS
    assert proxy_for(c, P("https://api.deepseek.com/v1", "http://10.0.0.5:3128")) == "http://10.0.0.5:3128"
    assert proxy_for(cfg(tmp_path, proxy=""), P("https://api.openai.com/v1", "http://10.0.0.5:3128")) == "http://10.0.0.5:3128"


def test_extra_direct_suffix(tmp_path):
    c = cfg(tmp_path, direct=["corp-gateway.com"])
    assert proxy_for(c, P("https://llm.corp-gateway.com/v1")) is None
    assert proxy_for(c, P("https://notcorp-gateway.com/v1")) == SOCKS  # 后缀按段匹配，不是子串
    assert not is_direct_host("evildeepseek.com")


def test_check_proxy_rejects_garbage():
    for ok in ("", "direct", "egress", "socks5h://127.0.0.1:1", "http://u:p@h:3128", "https://h"):
        assert check_proxy(ok, "x") == ok
    for bad in ("127.0.0.1:18830", "socks4://h:1", "http://", "yes"):
        with pytest.raises(ValueError):
            check_proxy(bad, "x")


def test_redact_hides_credentials():
    assert redact("http://user:secret@10.0.0.5:3128") == "http://…@10.0.0.5:3128"
    assert redact(SOCKS) == SOCKS


def test_config_toml_llm_section(tmp_path):
    (tmp_path / "config.toml").write_text('[[providers]]\nname = "o"\nbase_url = "https://api.openai.com/v1"\nproxy = "direct"\n\n'
                                          '[llm]\negress_proxy = "socks5h://127.0.0.1:18830"\negress_direct = ["corp.example"]\n')
    c = load_config(tmp_path)
    assert c.egress_proxy == SOCKS and c.egress_direct == ["corp.example"] and c.providers[0].proxy == "direct"
    (tmp_path / "config.toml").write_text('[llm]\negress_proxy = "127.0.0.1:18830"\n')
    with pytest.raises(ValueError):
        load_config(tmp_path)


def test_deploy_config_writes_and_removes_egress(tmp_path):
    out, _ = deploy_config.render_config("heyi", egress_proxy=SOCKS)
    assert 'egress_proxy = "socks5h://127.0.0.1:18830"' in out
    again, _ = deploy_config.render_config("heyi", existing=out, egress_proxy=SOCKS)
    assert again == out
    kept, _ = deploy_config.render_config("heyi", existing=out)  # 不传 = 不动
    assert "egress_proxy" in kept
    gone, _ = deploy_config.render_config("heyi", existing=out, egress_proxy="")
    assert "egress_proxy" not in gone
    with pytest.raises(ValueError):
        deploy_config.render_config("heyi", egress_proxy="direct")
    f = tmp_path / "config.toml"
    assert deploy_config.main(["heyi", "--config", str(f), f"--egress-proxy={SOCKS}"]) == 0
    assert load_config(tmp_path).egress_proxy == SOCKS


# ---------- 真实走代理 ----------
class FakeProxy:
    """最小 HTTP 代理：记下请求的目标（转发式是绝对 URL），自己回服务商那样的 401（假 key），不真的出网。"""

    def __init__(self):
        self.targets: list[str] = []

    async def handle(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        head = (await r.readuntil(b"\r\n\r\n")).decode()
        self.targets.append(head.split()[1])
        n = int(next((ln.split(":", 1)[1] for ln in head.split("\r\n") if ln.lower().startswith("content-length:")), "0"))
        if n:
            await r.readexactly(n)
        body = b'{"error":{"message":"Incorrect API key provided: sk-f****0000.","code":"invalid_api_key"}}'
        w.write(b"HTTP/1.1 401 Unauthorized\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
        await w.drain()
        w.close()


async def test_request_really_goes_through_proxy(tmp_path):
    px = FakeProxy()
    ps = await asyncio.start_server(px.handle, "127.0.0.1", 0)
    c = Config(data_dir=tmp_path, egress_proxy=f"http://127.0.0.1:{ps.sockets[0].getsockname()[1]}", max_retries=0, probe_ttl_s=0, read_timeout_s=10,
               providers=[Provider(name="openai", base_url="http://api.openai.com/v1", models=["m"])])
    llm = LLMClient(c)
    try:
        with pytest.raises(LLMError) as ei:
            await llm.chat([{"role": "user", "content": "hi"}], model="m", fallback=False)
        # 请求经了代理、目标写的是服务商域名（DNS 交给代理那头）；http 目标是转发式（绝对 URL），https 是 CONNECT host:443
        assert px.targets == ["http://api.openai.com/v1/chat/completions"]
        assert ei.value.kind == "auth" and ei.value.proxied
    finally:
        await llm.aclose()
        ps.close()


async def test_proxy_down_is_reported_as_proxy(tmp_path):
    s = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
    port = s.sockets[0].getsockname()[1]
    s.close()
    await s.wait_closed()  # 一个没人听的本机端口
    c = Config(data_dir=tmp_path, egress_proxy=f"socks5h://127.0.0.1:{port}", max_retries=0, probe_ttl_s=0, connect_timeout_s=3,
               providers=[Provider(name="openai", base_url="https://api.openai.com/v1", models=["m"])])
    llm = LLMClient(c)
    try:
        with pytest.raises(LLMError) as ei:
            await llm.chat([{"role": "user", "content": "hi"}], model="m", fallback=False)
    finally:
        await llm.aclose()
    info = explain(ei.value)
    assert info["kind"] == "proxy" and "出口代理" in info["message"] and "api.openai.com" in info["message"]
    assert "ConnectTimeout" not in info["message"] and info["detail"]


async def test_foreign_unreachable_without_proxy_hints_egress(tmp_path):
    def boom(req):
        raise httpx.ConnectTimeout("timed out", request=req)
    c = Config(data_dir=tmp_path, max_retries=0, probe_ttl_s=0, providers=[Provider(name="openai", base_url="https://api.openai.com/v1", models=["m"])])
    llm = LLMClient(c, transport=httpx.MockTransport(boom))
    try:
        with pytest.raises(LLMError) as ei:
            await llm.chat([{"role": "user", "content": "hi"}], model="m", fallback=False)
    finally:
        await llm.aclose()
    info = explain(ei.value)
    assert info["kind"] == "connect" and "出口代理" in info["message"] and "ConnectTimeout" in info["detail"]
    assert "ConnectTimeout" not in info["message"]


# ---------- 分类 ----------
@pytest.mark.parametrize("status,body,kind", [
    # 11-06 经 edge1 用假 key 实测的回包
    (401, '{"error":{"message":"Incorrect API key provided: sk-fake-0000.","type":"invalid_request_error","code":"invalid_api_key"}}', "auth"),
    (401, '{"error":{"code":"authentication_error","message":"Invalid Anthropic API Key"}}', "auth"),
    (400, '[{"error":{"code":400,"message":"Please pass a valid API key","status":"INVALID_ARGUMENT"}}]', "auth"),
    (401, '{"error":{"message":"Missing Authentication header","code":401}}', "auth"),
    (401, '{"error":{"message":"Authentication Fails, Your api key: ****fake is invalid"}}', "auth"),
    # heyi 直连 Anthropic（地区限制）
    (403, '{"error":{"type":"forbidden","message":"Request not allowed"}}', "region"),
    (403, '{"error":{"code":"unsupported_country_region_territory","message":"Country, region, or territory not supported"}}', "region"),
    (400, '{"error":{"message":"User location is not supported for the API use.","status":"FAILED_PRECONDITION"}}', "region"),
    (429, '{"error":{"message":"You exceeded your current quota, please check your plan and billing details.","code":"insufficient_quota"}}', "quota"),
    (400, '{"error":{"message":"Your credit balance is too low to access the Anthropic API."}}', "quota"),
    (402, '{"error":{"message":"Insufficient Balance"}}', "quota"),
    (400, '{"code":"Arrearage","message":"Access denied, please make sure your account is in good standing."}', "quota"),
    (429, '{"error":{"message":"Rate limit reached for requests"}}', "rate"),
    (404, '{"error":{"message":"The model `gpt-9` does not exist or you do not have access to it.","code":"model_not_found"}}', "model"),
    (400, '{"error":{"message":"Model Not Exist"}}', "model"),
    (403, '{"error":{"message":"forbidden"}}', "forbidden"),
    (500, "internal error", "upstream"),
    (503, "engine restarting", "upstream"),
    (504, "gateway timeout", "timeout"),
    (400, '{"error":{"message":"messages: field required"}}', "bad_request"),
])
def test_classify_http(status, body, kind):
    assert classify(status, body) == kind


@pytest.mark.parametrize("text,kind", [
    ("所有模型/provider 均失败：openai 连不上：ConnectTimeout", "connect"),
    ("ConnectError: [Errno -2] Name or service not known", "connect"),
    ("ReadTimeout: ", "timeout"),
    ("RemoteProtocolError: peer closed connection without sending complete message body (incomplete chunked read)", "network"),
    ("没有 provider 服务这些模型", "config"),
    ("something odd", "unknown"),
])
def test_classify_text(text, kind):
    assert classify(None, text) == kind


def test_explain_messages_are_plain_chinese_and_english():
    e = LLMError("HTTP 401: Incorrect API key provided", 401, host="api.openai.com")
    zh, en = explain(e, "zh"), explain(e, "en")
    assert zh["kind"] == "auth" and "key" in zh["message"] and "HTTP" not in zh["message"] and zh["detail"].startswith("LLMError: HTTP 401")
    assert en["message"].startswith("The API key")
    assert explain(LLMError("x", 403, kind="region"))["message"].startswith("模型来源限制了")
    assert explain("ConnectTimeout:")["kind"] == "connect"


# ---------- 浏览器任务出错（云电脑卡片 / handoff）----------
def test_browser_failure_report_splits_model_and_browser_errors():
    from pam.browser.agent import failure_report

    r = failure_report(LLMError("所有模型/provider 均失败：heyi-qwen-local 连不上：ReadError", None, kind="network", host="127.0.0.1"))
    assert r["reason"] == "model_unavailable" and r["summary"].startswith("是模型服务没有成功，不是云电脑坏了。")
    assert "ReadError" not in r["summary"] and "ReadError" in r["detail"] and r["error_kind"] == "network"
    r = failure_report(RuntimeError("Xvfb failed to start"))
    assert r["reason"] == "browser_failure" and "Xvfb" in r["summary"]


def test_browser_agent_role_still_uses_platform_model(tmp_path):
    """出口代理不改角色路由：浏览器 agent（subagent）照旧用 config 里的平台模型；本机 Strata 直连。"""
    from pam.browser.agent import ROLE

    out, _ = deploy_config.render_config("heyi", egress_proxy=SOCKS)
    (tmp_path / "config.toml").write_text(out)
    c = load_config(tmp_path)
    m = c.model_for(ROLE)
    assert ROLE == "subagent" and m == c.base_model_for("subagent")
    assert all(proxy_for(c, p) is None for p in c.providers_for(m))  # heyi 18099 / 18098 都直连
