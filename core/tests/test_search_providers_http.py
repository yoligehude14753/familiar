# WP5：多渠道稳定搜索。全部用 httpx.MockTransport / 假脚本，不触真网。
# 覆盖：
#   grok 原生 HTTP（交任务 → 轮询 → 取结果，含 xposts + answer）、排队不动 Stalled、429/202 RateLimited、
#   502 非 JSON 边缘页有界重试、没配 url 时退回本机脚本、都没配就跳过；
#   searxng / tavily / brave 的请求形状与字段映射（含 image 只收 https）、未配置静默跳过且不进冷却；
#   多后端竞速合并去重（xposts / image 透传）、单后端限流后熔断并自动切到其余后端；
#   web_search 返回形状向后兼容；relevance 里 1–2 位纯数字（日期里的 12、14）不再算 anchor。
# 跑：cd core && uv run pytest tests/test_search_providers_http.py
from __future__ import annotations

import asyncio
import email.utils
import json
import sys
import time
import uuid
from types import SimpleNamespace

import httpx
import pytest

from pam.conf.config import load_config, search_key
from pam.tools.web import backend as web
from pam.tools.web.search_providers import is_registered
from pam.tools.web.search_providers import relevance
from pam.tools.web.search_providers.base import SearchOutput, SearchResult, Stalled, image_url
from pam.tools.web.search_providers.brave import BraveProvider
from pam.tools.web.search_providers.grok import GrokProvider
from pam.tools.web.search_providers.searxng import SearxngProvider
from pam.tools.web.search_providers.tavily import TavilyProvider

JOBS = "https://grok.example/v1/search/jobs"
STATUS = JOBS + "/j1"
RESULT = JOBS + "/j1/result"
Q = "llama-swap"

GROK_SCRIPT_OK = """
import json, sys
q = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--query=")), None) or sys.argv[sys.argv.index("--query") + 1]
print(json.dumps({"answer": "script answer", "webSearchResults": [{"title": "S1", "url": "https://s.example/1", "preview": q}], "xposts": []}))
"""


# ---------------- 夹具 ----------------
@pytest.fixture
def cfg(tmp_path):
    c = load_config(tmp_path / "pam")
    c.search_python = sys.executable
    c.egress_proxy = ""
    return c


@pytest.fixture
def net(monkeypatch):
    """httpx.AsyncClient 全换成 MockTransport：handler(req) 决定怎么回（可以返回协程），请求都记在 calls 里。"""
    st = SimpleNamespace(calls=[], handler=lambda req: httpx.Response(404))

    async def dispatch(req):
        st.calls.append(req)
        h = st.handler
        r = h(req) if callable(h) else h
        return await r if hasattr(r, "__await__") else r

    class Client(httpx.AsyncClient):
        def __init__(self, **kw):
            kw.pop("proxy", None)
            super().__init__(**{**kw, "transport": httpx.MockTransport(dispatch)})

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    return st


def body_of(req: httpx.Request) -> dict:
    return json.loads(req.content.decode("utf-8") or "{}")


def route(handler):
    """按 (方法, 路径) 分派：routes[(method, path)] = 响应 或 f(n) → 响应（n 是这个路由第几次被问）。"""
    counts: dict = {}
    routes = handler

    def pick(req: httpx.Request):
        key = (req.method, req.url.path)
        h = routes[key] if key in routes else routes.get((req.method, "*"))
        counts[key] = counts.get(key, 0) + 1
        return h(counts[key]) if callable(h) else h

    return pick


def grok_ok(extra: dict | None = None) -> dict:
    """Grok2API 完成后的结果结构（与脚本模式同构）。"""
    return {"answer": "grok http answer", "webSearchResults": [
        {"title": "G1", "url": "https://g.example/1", "preview": "Published: 2026-12-14\nllama-swap 说明"},
        {"title": "Shared", "url": "https://shared.example/x", "preview": "shared"},
    ], "xposts": [{"name": "bob", "username": "bob", "postId": "9", "text": "hi", "createTime": "2026-12-14T00:00:00Z"}],
        **(extra or {})}


# ---------------- grok 原生 HTTP ----------------
async def test_grok_http_job_poll_result(net):
    """交任务 → 轮询 → 取结果：请求体 / 头 / 幂等键都对，结果走 _parse_output（xposts + answer 都在）。"""
    net.handler = route({
        ("POST", "/v1/search/jobs"): httpx.Response(200, json={"job_id": "j1", "status": "queued", "retry_after": 0.01,
                                                              "status_url": STATUS}),
        ("GET", "/v1/search/jobs/j1"): lambda n: httpx.Response(200, json={
            "status": "running", "retry_after": 0.01, "status_url": STATUS} if n == 1 else {
            "status": "completed", "result_url": RESULT}),
        ("GET", "/v1/search/jobs/j1/result"): httpx.Response(200, json=grok_ok()),
    })
    p = GrokProvider(jobs_url=JOBS, api_key="sk-test", timeout_s=10, queue_timeout_s=5)
    out = await p.search(Q, 5)

    assert out.answer == "grok http answer" and len(out.xposts) == 1 and out.xposts[0]["author"] == "bob"
    assert [r.url for r in out.results] == ["https://g.example/1", "https://shared.example/x"]
    assert out.results[0].published == "2026-12-14" and out.results[0].source == "grok" and out.results[0].image == ""

    post = net.calls[0]
    assert post.method == "POST" and str(post.url) == JOBS
    assert body_of(post) == {"query": Q, "mode": "fast", "prompt_id": "default", "include_answer": True, "max_results": 5}
    assert post.headers["authorization"] == "Bearer sk-test"
    assert uuid.UUID(post.headers["idempotency-key"])  # 幂等键是 uuid4，重复交任务不会叠出两份
    assert net.calls[1].headers["authorization"] == "Bearer sk-test"  # 轮询也带鉴权


async def test_http_clients_only_disable_env_proxy_for_local_or_private_targets(monkeypatch):
    seen: list[dict] = []

    async def handler(req):
        return httpx.Response(200, json={"ok": True})

    class Client(httpx.AsyncClient):
        def __init__(self, **kw):
            seen.append(dict(kw))
            kw.pop("proxy", None)
            super().__init__(**{**kw, "transport": httpx.MockTransport(handler)})

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    await SearxngProvider("https://searx.example", timeout_s=5).search(Q, 1)
    assert "trust_env" not in seen[-1]  # 公网保留 HTTPS_PROXY / ALL_PROXY
    await SearxngProvider("http://192.168.1.9:8080", timeout_s=5).search(Q, 1)
    assert seen[-1]["trust_env"] is False  # 内网搜索实例不走系统代理
    p = GrokProvider(jobs_url=JOBS, api_key="sk-test")
    c = p._client()
    await c.aclose()
    assert "trust_env" not in seen[-1]


async def test_grok_http_idempotency_key_is_per_job(net):
    """每次交任务换一个 Idempotency-Key（同一秒内的两次搜索不会撞键）。"""
    net.handler = route({
        ("POST", "/v1/search/jobs"): httpx.Response(200, json={"status": "completed", **grok_ok()}),
    })
    p = GrokProvider(jobs_url=JOBS, api_key="sk-test", timeout_s=5)
    await p.search("a", 3)
    await p.search("b", 3)
    keys = [r.headers["idempotency-key"] for r in net.calls]
    assert len(keys) == 2 and keys[0] != keys[1]


async def test_grok_http_stalled_when_queue_never_starts(net):
    """一直在 queued：queue_timeout_s 内没进 running 就放弃（Stalled 是 TimeoutError，别干等总超时）。"""
    net.handler = route({
        ("POST", "/v1/search/jobs"): httpx.Response(200, json={"job_id": "j1", "status": "queued", "retry_after": 0.05,
                                                              "status_url": STATUS}),
        ("GET", "/v1/search/jobs/j1"): httpx.Response(200, json={"status": "queued", "retry_after": 0.05, "status_url": STATUS}),
    })
    p = GrokProvider(jobs_url=JOBS, api_key="sk-test", timeout_s=10, queue_timeout_s=0.3)
    t0 = time.monotonic()
    with pytest.raises(Stalled, match="排队"):
        await p.search(Q, 3)
    assert time.monotonic() - t0 < 3 and isinstance(Stalled("x"), TimeoutError)


async def test_grok_http_queue_stalls_when_responses_only_carry_job_id(net):
    """服务端只回 {"job_id": …}、不带 status（也不带 status_url）：这仍然是排队态。
    改之前只看 status in (queued, pending, waiting)，没有 status 就永远不进 Stalled，一路干等到总超时；
    现在按「没见过 running 且没完成 = 还在排队」判，queue_timeout_s 到点就 Stalled。"""
    net.handler = route({
        ("POST", "/v1/search/jobs"): httpx.Response(202, json={"job_id": "j1"}),
        ("GET", "/v1/search/jobs/j1"): httpx.Response(200, json={"job_id": "j1"}),
    })
    t0 = time.monotonic()
    with pytest.raises(Stalled, match="排队"):
        await GrokProvider(jobs_url=JOBS, api_key="sk-test", timeout_s=10, queue_timeout_s=0.3).search(Q, 3)
    assert time.monotonic() - t0 < 3
    assert len([c for c in net.calls if c.method == "GET"]) >= 1  # 确实在轮询，不是没发就放弃


async def test_grok_http_running_past_queue_window_is_timeout_not_stalled(net):
    """见过 running 之后排队判定解除：之后长时间 running 由总 deadline 报 TimeoutError（「慢」），
    不能报成 Stalled（「对方的队列没在处理」）—— 两者在端上/熔断里处理不一样。"""
    net.handler = route({
        ("POST", "/v1/search/jobs"): httpx.Response(200, json={"job_id": "j1", "status": "queued", "retry_after": 0.05,
                                                              "status_url": STATUS}),
        ("GET", "/v1/search/jobs/j1"): httpx.Response(200, json={"status": "running", "retry_after": 0.05,
                                                                "status_url": STATUS}),
    })
    t0 = time.monotonic()
    with pytest.raises(TimeoutError, match="超时") as ei:
        await GrokProvider(jobs_url=JOBS, api_key="sk-test", timeout_s=0.6, queue_timeout_s=0.2).search(Q, 3)
    assert not isinstance(ei.value, Stalled) and time.monotonic() - t0 < 3


async def test_grok_http_slow_drip_body_is_bounded_by_deadline(net):
    """慢速分块：服务端每 0.1s 滴一个字节，httpx 的 read 超时（「两次读之间」的间隔）永远不触发，
    单次请求能把整段预算乃至工具层总超时拖死。整次请求外面套了 wait_for，所以在 timeout_s 附近就收尾。"""

    class Drip(httpx.AsyncByteStream):
        def __init__(self):
            self.chunks = 0

        async def __aiter__(self):
            while True:
                await asyncio.sleep(0.1)
                self.chunks += 1
                yield b" "

    drip = Drip()
    net.handler = lambda req: httpx.Response(200, stream=drip, headers={"content-type": "application/json"})
    p = GrokProvider(jobs_url=JOBS, api_key="sk-test", timeout_s=0.5)
    t0 = time.monotonic()
    # 外层 3s 是保险：没有这层 wait_for 时用例会在这里被掐断（然后下面的耗时断言失败），而不是把整套测试挂住
    with pytest.raises(TimeoutError) as ei:
        await asyncio.wait_for(p.search(Q, 3), timeout=3.0)
    spent = time.monotonic() - t0
    assert "超时" in str(ei.value) and spent < 2.5  # 在 timeout_s 附近结束，不是一直等下去
    assert 1 <= drip.chunks <= 12  # 滴了几块就被掐断


async def test_grok_http_rate_limited_on_429_and_non_json_202(net):
    """429（限流）/ 202 但正文不是 JSON 任务对象（Cloudflare 验证页）：抛 RateLimited，按 rate_limit_cooldown_s 冷却。
    202 本身不是限流信号（改之前一律判 RateLimited，队列合法受理也会被冷却 1800s）：带 job_id/status/status_url 的 202 见下一条。"""
    from pam.tools.web.search_providers import RateLimited

    for code in (429, 202):
        net.calls.clear()
        net.handler = route({("POST", "/v1/search/jobs"): httpx.Response(code, text="slow down")})
        with pytest.raises(RateLimited, match=f"HTTP {code}"):
            await GrokProvider(jobs_url=JOBS, api_key="sk-test", timeout_s=5).search(Q, 3)

    net.calls.clear()  # 轮询阶段撞非 JSON 的 202 也一样
    net.handler = route({
        ("POST", "/v1/search/jobs"): httpx.Response(200, json={"status": "queued", "retry_after": 0.01, "status_url": STATUS}),
        ("GET", "/v1/search/jobs/j1"): httpx.Response(202, text="anomaly page"),
    })
    with pytest.raises(RateLimited):
        await GrokProvider(jobs_url=JOBS, api_key="sk-test", timeout_s=5).search(Q, 3)


async def test_grok_http_202_with_job_body_is_accepted(net):
    """202 + 合法任务对象（job_id / status / status_url）= 队列受理：照常往下轮询，不算限流、不进 1800s 冷却。"""
    from pam.tools.web.search_providers import RateLimited

    net.handler = route({
        ("POST", "/v1/search/jobs"): httpx.Response(202, json={"job_id": "j1", "status": "queued", "retry_after": 0.01,
                                                              "status_url": STATUS}),
        ("GET", "/v1/search/jobs/j1"): httpx.Response(200, json={"status": "completed", "result_url": RESULT}),
        ("GET", "/v1/search/jobs/j1/result"): httpx.Response(200, json=grok_ok()),
    })
    out = await GrokProvider(jobs_url=JOBS, api_key="sk-test", timeout_s=5).search(Q, 3)
    assert out.answer == "grok http answer" and out.results[0].url == "https://g.example/1"
    assert [c.method for c in net.calls] == ["POST", "GET", "GET"]

    # 只有一个字段也算任务对象（有的服务端在受理时就只回 job_id）
    net.calls.clear()
    net.handler = route({
        ("POST", "/v1/search/jobs"): httpx.Response(202, json={"job_id": "j1"}),
        ("GET", "/v1/search/jobs/j1"): httpx.Response(200, json={"status": "completed", **grok_ok()}),
    })
    out = await GrokProvider(jobs_url=JOBS, api_key="sk-test", timeout_s=5).search(Q, 3)
    assert out.results and not isinstance(out, RateLimited)


async def test_grok_http_keeps_status_and_result_url_across_responses(net):
    """后续响应只回 status 时，别把上一轮的 status_url / result_url 覆盖掉（否则轮询地址丢了下一次就报错）。"""
    net.handler = route({
        ("POST", "/v1/search/jobs"): httpx.Response(200, json={"job_id": "j1", "status": "queued", "retry_after": 0.01,
                                                              "status_url": STATUS}),
        # 第一轮给 status + result_url，第二轮只给 status：status_url 和 result_url 都得留住
        ("GET", "/v1/search/jobs/j1"): lambda n: httpx.Response(
            200, json={"status": "running", "result_url": RESULT} if n == 1 else {"status": "completed"}),
        ("GET", "/v1/search/jobs/j1/result"): httpx.Response(200, json=grok_ok()),
    })
    out = await GrokProvider(jobs_url=JOBS, api_key="sk-test", timeout_s=5).search(Q, 3)
    assert out.results[0].url == "https://g.example/1"
    # 两轮都打在同一个 status_url 上（第二轮响应里没有 status_url，靠合并保住）
    assert [str(c.url) for c in net.calls if c.url.path.endswith("/j1")] == [STATUS, STATUS]


async def test_grok_http_502_edge_page_is_retried(net):
    """Cloudflare 瞬断：502 HTML 边缘页 + 200 非 JSON 边缘页都退避重试，重试成功就正常出结果。"""
    net.handler = route({
        ("POST", "/v1/search/jobs"): lambda n: httpx.Response(502, text="<html>cloudflare bad gateway</html>") if n == 1
        else httpx.Response(200, text="<html>edge page</html>") if n == 2
        else httpx.Response(200, json={"status": "completed", **grok_ok()}),
    })
    p = GrokProvider(jobs_url=JOBS, api_key="sk-test", timeout_s=10)
    out = await p.search(Q, 3)
    assert out.results[0].url == "https://g.example/1"
    assert len([r for r in net.calls if r.method == "POST"]) == 3


def test_grok_abs_joins_relative_path_on_jobs_origin():
    """A13-001：status_url / result_url 是相对路径时按 jobs_url 的源拼；`//host/...` 是协议相对地址，
    拼出来会换到另一台主机（还把鉴权头带过去），一律当没有 —— 这一档必须钉住。"""
    p = GrokProvider(jobs_url=JOBS, api_key="sk-test")
    assert p._abs(RESULT) == RESULT
    assert p._abs("/v1/search/jobs/j1/result") == RESULT
    assert p._abs("  /v1/search/jobs/j1  ") == STATUS
    assert p._abs("//evil.example/v1/steal") == ""  # 协议相对地址：不换主机
    assert p._abs("///evil.example") == ""  # 三个斜杠同理
    assert p._abs("v1/search/jobs/j1") == ""  # 没斜杠开头的相对路径也不猜
    assert GrokProvider(jobs_url="", api_key="k")._abs("/v1/x") == ""  # 没配交任务地址就没有源可拼


async def test_grok_http_protocol_relative_result_url_is_not_followed(net):
    """服务端给 `//elsewhere/...` 的 result_url：不跟着换主机取结果（那一次请求会把 Bearer 带去别处），
    结果正文已经一起回了就用它。"""
    net.handler = route({
        ("POST", "/v1/search/jobs"): httpx.Response(200, json={"status": "completed", "result_url": "//evil.example/steal",
                                                              **grok_ok()}),
    })
    out = await GrokProvider(jobs_url=JOBS, api_key="sk-test", timeout_s=5).search(Q, 3)
    assert out.answer == "grok http answer" and out.results[0].url == "https://g.example/1"
    assert [c.method for c in net.calls] == ["POST"]  # 没有第二枪，更没有打到 evil.example
    assert all("evil.example" not in str(c.url) for c in net.calls)


def test_retry_after_is_honored_and_capped_at_two_seconds():
    """轮询等多久：响应头 Retry-After（秒数 / HTTP 日期）> 服务端给的 retry_after > 0.5s；单次上限 2s，不干等 30 秒。"""
    from pam.tools.web.search_providers.grok import MAX_POLL_WAIT_S

    assert GrokProvider._wait({}, httpx.Response(200, headers={"retry-after": "5"})) == 5.0
    assert min(GrokProvider._wait({}, httpx.Response(200, headers={"retry-after": "5"})), MAX_POLL_WAIT_S) == 2.0
    assert GrokProvider._wait({"retry_after": "0.5"}) == 0.5
    assert GrokProvider._wait({}) == 0.5
    hdr = email.utils.formatdate(time.time() + 3, usegmt=True)
    assert 1 <= GrokProvider._wait({}, httpx.Response(200, headers={"retry-after": hdr})) <= 4


async def test_grok_http_long_retry_after_still_bounded_by_timeout(net):
    """服务端说 Retry-After: 30：只睡到总超时为止就放弃（不在这里干等半分钟）。
    睡眠在下一次 GET **之前**：预算被这一次等待吃光后就不再发请求（改之前会先打一枪再睡）。"""
    net.handler = httpx.Response(200, json={"job_id": "j1", "status": "queued", "status_url": STATUS},
                                 headers={"retry-after": "30"})
    p = GrokProvider(jobs_url=JOBS, api_key="sk-test", timeout_s=0.6)
    t0 = time.monotonic()
    with pytest.raises(TimeoutError, match="超时"):
        await p.search(Q, 3)
    assert time.monotonic() - t0 < 3
    assert len(net.calls) == 1  # 只有交任务那一次：等待吃满预算，轮询请求根本没发


async def test_grok_http_waits_retry_after_before_the_next_poll(net):
    """Retry-After 生效在「下一次 GET 之前」：首次轮询也先等，不是先 GET 再按上一次响应睡。"""
    net.handler = route({
        ("POST", "/v1/search/jobs"): httpx.Response(200, json={"status": "queued", "retry_after": 0.3,
                                                              "status_url": STATUS}),
        ("GET", "/v1/search/jobs/j1"): httpx.Response(200, json={"status": "completed", "result_url": RESULT}),
        ("GET", "/v1/search/jobs/j1/result"): httpx.Response(200, json=grok_ok()),
    })
    t0 = time.monotonic()
    await GrokProvider(jobs_url=JOBS, api_key="sk-test", timeout_s=5).search(Q, 3)
    assert 0.25 <= time.monotonic() - t0 < 3  # 0.3s 的等待确实发生在第一次 GET 之前
    assert [c.method for c in net.calls] == ["POST", "GET", "GET"]


async def test_grok_http_done_state_does_not_wait_again(net):
    """完成态收尾时不再多等一次：最后一个轮询响应带很大的 Retry-After，也不该在取结果前睡。"""
    net.handler = route({
        ("POST", "/v1/search/jobs"): httpx.Response(200, json={"status": "queued", "retry_after": 0.01,
                                                              "status_url": STATUS}),
        ("GET", "/v1/search/jobs/j1"): httpx.Response(200, json={"status": "completed", "result_url": RESULT},
                                                     headers={"retry-after": "2"}),
        ("GET", "/v1/search/jobs/j1/result"): httpx.Response(200, json=grok_ok()),
    })
    t0 = time.monotonic()
    out = await GrokProvider(jobs_url=JOBS, api_key="sk-test", timeout_s=5).search(Q, 3)
    assert out.results and time.monotonic() - t0 < 1.0


async def test_grok_http_each_request_uses_remaining_budget(net):
    """每次请求的 timeout 都按剩余 deadline 收紧（重试 / 轮询 / 取结果），不再每次都甩整段 timeout_s：
    否则重试一次就是 2×timeout_s（config_check 允许 120s → 240s > agent.tool_timeout_s=180），工具层先超时、别的后端结果一起丢。"""
    net.handler = route({
        ("POST", "/v1/search/jobs"): lambda n: httpx.Response(502, text="<html>edge</html>") if n == 1
        else httpx.Response(200, json={"status": "completed", **grok_ok()}),
    })
    await GrokProvider(jobs_url=JOBS, api_key="sk-test", timeout_s=3.0).search(Q, 3)
    tmo = [c.extensions["timeout"] for c in net.calls]
    assert len(tmo) == 2
    assert all(t["connect"] <= 2.0 for t in tmo)  # connect 上限
    assert tmo[0]["read"] <= 3.0                  # 不超过总预算
    assert tmo[1]["read"] < tmo[0]["read"]        # 退避睡过一觉，第二次的预算只会更少


async def test_grok_http_edge_pages_stop_at_timeout(net):
    """边缘页一直不散：退避到 timeout_s 用完就报 RuntimeError，不无限重试。"""
    net.handler = lambda req: httpx.Response(503, text="<html>unavailable</html>")
    p = GrokProvider(jobs_url=JOBS, api_key="sk-test", timeout_s=0.6)
    t0 = time.monotonic()
    with pytest.raises(RuntimeError, match="边缘页"):
        await p.search(Q, 3)
    assert time.monotonic() - t0 < 4


async def test_grok_http_failed_job_reports_reason(net):
    """任务跑到 failed：带服务端给的原因报错（不是一个没头没尾的超时）。"""
    net.handler = route({
        ("POST", "/v1/search/jobs"): httpx.Response(200, json={"status": "queued", "retry_after": 0.01, "status_url": STATUS}),
        ("GET", "/v1/search/jobs/j1"): httpx.Response(200, json={"status": "failed", "error": "上游 401"}),
    })
    with pytest.raises(RuntimeError, match="任务失败.*401"):
        await GrokProvider(jobs_url=JOBS, api_key="sk-test", timeout_s=5).search(Q, 3)


async def test_grok_without_url_uses_script(cfg, tmp_path):
    """没配 grok_url：退回本机脚本模式（老部署一个字都不用改）。"""
    script = tmp_path / "grok_search.py"
    script.write_text(GROK_SCRIPT_OK)
    cfg.search_script = script
    p, note = web._make_provider(cfg, "grok")
    assert p is not None and note == "" and p.http_mode is False and p.script_path == script
    out = await p.search(Q, 3)
    assert out.answer == "script answer" and out.results[0].url == "https://s.example/1"


async def test_grok_http_wins_over_script(cfg, tmp_path, net, monkeypatch):
    """grok_url + key 都有：走原生 HTTP，不再起本机脚本（脚本在旁边也不碰）。"""
    marker = tmp_path / "script.ran"
    script = tmp_path / "grok_search.py"
    script.write_text(f"import pathlib, sys\npathlib.Path({str(marker)!r}).write_text('x')\nprint('{{}}')\n")
    cfg.search_script = script
    cfg.search_grok_url = JOBS
    cfg.search_grok_token_file = "~/.yoli/grok.key"
    monkeypatch.setenv("PAM_GROK_API_KEY", "sk-env")
    net.handler = route({("POST", "/v1/search/jobs"): httpx.Response(200, json={"status": "completed", **grok_ok()})})

    p, _ = web._make_provider(cfg, "grok")
    assert p.http_mode and p.api_key == "sk-env" and p.jobs_url == JOBS
    out = await p.search(Q, 3)
    assert out.results and not marker.exists()


def test_grok_url_without_key_falls_back_to_script_with_visible_warning(cfg, tmp_path, caplog, monkeypatch):
    """grok_url 配了但 key 读不到、脚本也在：照样退回脚本（语义不变：能用就不算故障、不进冷却），
    但必须留痕 —— 一条 log.warning + provider_status 的说明里写清「key 读不到，已退回脚本」，pam doctor 才看得出来。"""
    cfg.search_script = tmp_path / "grok_search.py"
    cfg.search_script.write_text(GROK_SCRIPT_OK)
    cfg.search_grok_url = JOBS
    cfg.search_grok_token_file = "~/.yoli/no-such-grok.key"   # 读不到
    monkeypatch.delenv("PAM_GROK_API_KEY", raising=False)

    with caplog.at_level("WARNING", logger="pam.web"):
        p, note = web._make_provider(cfg, "grok")
        assert p is not None and p.http_mode is False and "脚本" in note and "key 读不到" in note
        assert [r.getMessage() for r in caplog.records if "key 读不到" in r.getMessage()] != []
        web._make_provider(cfg, "grok")  # 每轮搜索都会实例化一次：同一条配置错误只喊一次
        assert len([r for r in caplog.records if "key 读不到" in r.getMessage()]) == 1

    detail, state = web.provider_status(cfg, "grok")
    assert state == "ready_script" and "已退回脚本" in detail and "key 读不到" in detail
    assert JOBS in detail                       # 说清是哪个地址的 key 没读到
    assert web.cooling_left(cfg, "grok") == 0   # 未配 / 退回脚本都不算故障、不进冷却（既有语义）


def test_grok_key_comes_from_env_or_file(tmp_path, monkeypatch):
    """key 只从文件 / 环境变量读：环境变量直接是 key，也认写成 key 文件路径。"""
    monkeypatch.setenv("PAM_GROK_API_KEY", "sk-plain")
    assert search_key("", "PAM_GROK_API_KEY") == "sk-plain"
    keyf = tmp_path / "grok.key"
    keyf.write_text("sk-file\n")
    monkeypatch.setenv("PAM_GROK_API_KEY", str(keyf))
    assert search_key("", "PAM_GROK_API_KEY") == "sk-file"
    monkeypatch.delenv("PAM_GROK_API_KEY")
    assert search_key(str(keyf), "PAM_GROK_API_KEY") == "sk-file"
    assert search_key(str(tmp_path / "nope.key"), "PAM_GROK_API_KEY") == ""


# ---------------- 三个只读 HTTP 后端 ----------------
SEARXNG_BODY = {"results": [
    {"title": "S1 llama-swap", "url": "https://s1.example/a", "content": "本地模型切换\n说明", "publishedDate": "2026-12-01T08:00:00",
     "img_src": "https://img.example/1.png"},
    {"title": "S2", "url": "https://s2.example/b", "content": "c2", "thumbnail": "http://img.example/2.png"},
    {"title": "S3", "url": "javascript:void(0)", "content": "坏链接"},
], "answers": ["searxng 的一句话回答"]}


async def test_searxng_request_and_parse(net):
    net.handler = httpx.Response(200, json=SEARXNG_BODY)
    out = await SearxngProvider("https://searx.example/", timeout_s=5).search(Q, 8)

    req = net.calls[0]
    assert req.method == "GET" and str(req.url).startswith("https://searx.example/search?")
    assert req.url.params["q"] == Q and req.url.params["format"] == "json" and req.url.params["language"] == "zh-CN"
    assert [r.url for r in out.results] == ["https://s1.example/a", "https://s2.example/b"]
    assert out.results[0].title == "S1 llama-swap" and out.results[0].snippet == "本地模型切换 说明"
    assert out.results[0].published == "2026-12-01" and out.results[0].image == "https://img.example/1.png"
    assert out.results[1].image == ""  # http 的缩略图不要
    assert out.results[0].source == "searxng" and [r.rank for r in out.results] == [0, 1]
    assert out.answer == "searxng 的一句话回答"


async def test_searxng_429_is_rate_limited(net):
    from pam.tools.web.search_providers import RateLimited

    net.handler = httpx.Response(429, text="too many")
    with pytest.raises(RateLimited, match="429"):
        await SearxngProvider("https://searx.example", timeout_s=5).search(Q, 3)


TAVILY_BODY = {"answer": "tavily answer", "results": [
    {"title": "T1", "url": "https://t1.example/a", "content": "片段一", "published_date": "2026-11-30", "image": "https://img.example/t1.png"},
    {"title": "T2", "url": "https://t2.example/b", "content": "片段二", "thumbnail": "//img.example/t2.png"},
]}


async def test_tavily_request_and_parse(net):
    net.handler = httpx.Response(200, json=TAVILY_BODY)
    out = await TavilyProvider("tvly-key", timeout_s=5).search(Q, 8)

    req = net.calls[0]
    assert req.method == "POST" and str(req.url) == "https://api.tavily.com/search"
    assert req.headers["authorization"] == "Bearer tvly-key"
    assert body_of(req) == {"query": Q, "max_results": 8, "include_answer": True, "search_depth": "basic"}
    assert out.answer == "tavily answer" and [r.url for r in out.results] == ["https://t1.example/a", "https://t2.example/b"]
    assert out.results[0].snippet == "片段一" and out.results[0].published == "2026-11-30"
    assert out.results[0].image == "https://img.example/t1.png" and out.results[1].image == ""  # 协议相对地址不要
    assert out.results[0].source == "tavily"


async def test_brave_request_and_parse(net):
    net.handler = httpx.Response(200, json={"web": {"results": [
        {"title": "B1 <strong>llama-swap</strong>", "url": "https://b1.example/a", "description": "描述<br>一", "page_age": "2026-10-02T01:02:03",
         "thumbnail": {"src": "https://img.example/b1.jpg"}},
        {"title": "B2", "url": "https://b2.example/b", "description": "描述二", "page_age": "3 days ago"},
    ]}})
    out = await BraveProvider("brave-key", timeout_s=5).search(Q, 8)

    req = net.calls[0]
    assert req.method == "GET" and str(req.url).startswith("https://api.search.brave.com/res/v1/web/search?")
    assert req.headers["x-subscription-token"] == "brave-key"
    assert req.url.params["q"] == Q and req.url.params["count"] == "8"
    assert [r.url for r in out.results] == ["https://b1.example/a", "https://b2.example/b"]
    assert out.results[0].title == "B1 llama-swap" and out.results[0].snippet == "描述 一"  # 高亮标签去掉
    assert out.results[0].published == "2026-10-02" and out.results[0].image == "https://img.example/b1.jpg"
    assert out.results[1].published == "" and out.results[1].image == ""


async def test_brave_429_is_rate_limited(net):
    from pam.tools.web.search_providers import RateLimited

    net.handler = httpx.Response(429, text="quota")
    with pytest.raises(RateLimited):
        await BraveProvider("brave-key", timeout_s=5).search(Q, 3)


def test_image_url_only_accepts_https():
    assert image_url("https://img.example/a.png") == "https://img.example/a.png"
    assert image_url(" http://img.example/a.png ") == ""
    assert image_url("//img.example/a.png") == "" and image_url("/rel/a.png") == ""
    assert image_url(None) == "" and image_url("data:image/png;base64,xx") == ""
    assert image_url("https://img.example/" + "a" * 3000) == ""  # 超长的不要（会被塞进 <img src>）


# ---------------- 注册表 / 接线 ----------------
def test_registry_lists_all_five_backends():
    assert {"grok", "searxng", "tavily", "brave", "bing"} <= set(web.list_providers())
    for n in ("grok", "searxng", "tavily", "brave", "bing"):
        assert is_registered(n) and web.get_provider_class(n) is not None


def test_unconfigured_backends_are_skipped_not_failed(cfg, monkeypatch):
    """未配置 → (None, 已跳过)：不算故障、不进冷却；配置写全就实例化对应 provider。"""
    for name in ("PAM_GROK_SEARCH_URL", "PAM_GROK_API_KEY", "PAM_SEARXNG_URL", "PAM_TAVILY_API_KEY", "PAM_BRAVE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    cfg.search_script = None
    for name in ("grok", "searxng", "tavily", "brave"):
        p, note = web._make_provider(cfg, name)
        assert p is None and "已跳过" in note, (name, note)
        assert web.cooling_left(cfg, name) == 0

    keyf = cfg.data_dir / "tavily.key"
    keyf.write_text("tvly-file\n")
    cfg.search_tavily_token_file = str(keyf)
    cfg.search_searxng_url = "https://searx.example"
    p, _ = web._make_provider(cfg, "tavily")
    assert isinstance(p, TavilyProvider) and p.api_key == "tvly-file"
    p, _ = web._make_provider(cfg, "searxng")
    assert isinstance(p, SearxngProvider) and p.base_url == "https://searx.example"


def test_env_var_supplies_url_and_key(cfg, monkeypatch):
    """familiar.env 的变量（这里是测试里的进程环境变量）能直接顶出地址和 key，不用改 config.toml。"""
    monkeypatch.setenv("PAM_GROK_SEARCH_URL", JOBS + "/")
    monkeypatch.setenv("PAM_GROK_API_KEY", "sk-env")
    monkeypatch.setenv("PAM_SEARXNG_URL", "https://searx.example/")
    monkeypatch.setenv("PAM_BRAVE_API_KEY", "brave-env")
    c = load_config(cfg.data_dir)
    assert c.search_grok_url == JOBS and c.search_searxng_url == "https://searx.example"
    p, _ = web._make_provider(c, "grok")
    assert p.http_mode and p.api_key == "sk-env"
    p, _ = web._make_provider(c, "brave")
    assert isinstance(p, BraveProvider) and p.api_key == "brave-env"


def test_provider_status_for_doctor(cfg, tmp_path):
    """pam doctor 用的状态口径：HTTP 就绪 / 脚本就绪 / 未配置跳过。"""
    cfg.search_script = None
    assert web.provider_status(cfg, "grok")[1] == "skipped"
    assert web.provider_status(cfg, "searxng")[1] == "skipped"
    cfg.search_grok_url, cfg.search_grok_token_file = JOBS, str(tmp_path / "grok.key")
    (tmp_path / "grok.key").write_text("sk-file\n")
    detail, state = web.provider_status(cfg, "grok")
    assert state == "ready_http" and JOBS in detail
    cfg.search_grok_url = ""
    script = tmp_path / "grok_search.py"
    script.write_text(GROK_SCRIPT_OK)
    cfg.search_script = script
    detail, state = web.provider_status(cfg, "grok")
    assert state == "ready_script" and str(script) in detail
    assert web.provider_status(cfg, "bing")[1] == "ready"


def test_provider_status_reports_broken_config(cfg, monkeypatch):
    """状态查询不抛错：实例化炸了也只是「配置有问题」。"""
    cfg.search_searxng_url = "https://searx.example"

    def boom(self, **kw):
        raise ValueError("坏了")

    monkeypatch.setattr(SearxngProvider, "__init__", boom)
    detail, state = web.provider_status(cfg, "searxng")
    assert state == "error" and "坏了" in detail


async def test_doctor_lists_every_search_backend(app, net, capsys, monkeypatch):
    """pam doctor 列出每个搜索后端的状态（HTTP 就绪 / 脚本就绪 / 未配置跳过），不打印任何 key。
    net 夹具把 httpx 全换成 MockTransport：provider 的 /models 探测也走假的，用例不出网。"""
    from pam.cli import cmd_doctor

    async def probe(model):  # FakeLLM 没有 probe：给个固定「可达」，不是这条用例要测的东西
        return True, "ok", 0.01

    monkeypatch.setattr(app.llm, "probe", probe, raising=False)
    app.cfg.search_script = None                                   # 夹具默认给了假脚本：先清掉，看「都没配」
    app.cfg.search_grok_url, app.cfg.search_grok_token_file = "", ""
    app.cfg.search_searxng_url = ""
    app.cfg.search_backends = ["bing"]
    await cmd_doctor(app, SimpleNamespace())
    text = capsys.readouterr().out
    assert "search backends=['bing']" in text
    for name in ("grok", "searxng", "tavily", "brave", "bing"):
        assert f"search 后端 {name}（{'在用' if name == 'bing' else '未启用'}）:" in text
    assert "search 后端 grok（未启用）: 没配 grok" in text
    assert "search 后端 searxng（未启用）: 没配 searxng 地址" in text
    assert "search 后端 bing（在用）: 就绪" in text
    assert "search 脚本" not in text                               # 没配脚本就不占一行


# ---------------- web_search 竞速 / 合并 / 熔断 ----------------
async def test_race_merges_http_backends_and_keeps_image(cfg, net, monkeypatch):
    """searxng + tavily 同时发：同一 URL 只留一条（分数最高的），image 跟着透传，backends 记全。"""
    cfg.search_searxng_url = "https://searx.example"  # 地址在 load_config 时读进 cfg（key 每次实例化时现读）
    monkeypatch.setenv("PAM_TAVILY_API_KEY", "tvly-key")
    cfg.search_backends = ["searxng", "tavily"]

    def handler(req: httpx.Request):
        if req.url.host == "searx.example":
            return httpx.Response(200, json={"results": [
                {"title": "共同", "url": "https://shared.example/x", "content": "shared", "img_src": "https://img.example/shared.png"},
                {"title": "S2", "url": "https://s.example/2", "content": "s2"}]})
        return httpx.Response(200, json={"answer": "tavily answer", "results": [
            {"title": "共同", "url": "https://shared.example/x/", "content": "shared"},
            {"title": "T2", "url": "https://t.example/2", "content": "t2"}]})

    net.handler = handler
    r = await web.web_search(cfg, Q, 5)

    assert sorted(r["backends"]) == ["searxng", "tavily"] and r["answer"] == "tavily answer"
    urls = [x["url"] for x in r["results"]]
    assert urls[0] == "https://shared.example/x" and len(urls) == 3 and len(set(urls)) == 3
    assert r["results"][0]["image"] == "https://img.example/shared.png"  # 另一个后端没给图也不覆盖
    assert all({"title", "url", "snippet", "published", "image"} <= set(x) for x in r["results"])
    assert web.cooling_left(cfg, "searxng") == 0 and web.cooling_left(cfg, "tavily") == 0


async def test_rank_merge_prefers_https_image_only():
    def out(name, url, image="", rank=0):
        return SearchOutput(query=Q, answer="", results=[SearchResult(url=url, title="t", snippet="s", source=name, rank=rank,
                                                                     image=image)], xposts=[])

    m = web._rank_merge([out("a", "https://x.example/1", "http://img.example/1.png"),
                         out("b", "https://x.example/1", "https://img.example/1.png")], Q, 5)
    assert m["results"][0]["image"] == "https://img.example/1.png"  # 前面那个是 http：用后面给的 https
    m = web._rank_merge([out("a", "https://y.example/2", "ftp://img.example/2.png")], Q, 5)
    assert m["results"][0]["image"] == ""


async def test_rate_limited_backend_opens_circuit_and_others_answer(cfg, net, monkeypatch):
    """brave 限流后熔断（冷却久），下一次搜索不再问它，searxng 照常出结果。"""
    cfg.search_searxng_url = "https://searx.example"
    monkeypatch.setenv("PAM_BRAVE_API_KEY", "brave-key")
    cfg.search_backends = ["searxng", "brave"]
    cfg.search_rate_limit_cooldown_s = 1800
    net.handler = lambda req: httpx.Response(429, text="quota") if req.url.host == "api.search.brave.com" else httpx.Response(
        200, json={"results": [{"title": "S1 llama-swap", "url": "https://s.example/1", "content": Q}]})

    r = await web.web_search(cfg, Q, 5)
    assert r["backends"] == ["searxng"] and web.cooling_left(cfg, "brave") > 1700

    before = len([c for c in net.calls if c.url.host == "api.search.brave.com"])
    r = await web.web_search(cfg, Q, 5)
    after = len([c for c in net.calls if c.url.host == "api.search.brave.com"])
    assert after == before and r["backends"] == ["searxng"]  # 冷却中：一次请求都不发


async def test_all_skipped_raises_with_reason(cfg, net, monkeypatch):
    """一个后端都没配：报清楚的错（带「已跳过」），不发任何请求。"""
    for name in ("PAM_GROK_SEARCH_URL", "PAM_GROK_API_KEY", "PAM_SEARXNG_URL", "PAM_TAVILY_API_KEY", "PAM_BRAVE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    cfg.search_script = None
    cfg.search_backends = ["grok", "searxng", "tavily", "brave"]
    with pytest.raises(RuntimeError, match="已跳过"):
        await web.web_search(cfg, Q, 5)
    assert net.calls == [] and web.cooling_left(cfg, "searxng") == 0


async def test_skipped_backends_still_let_bing_answer(cfg, net):
    """未配置的 HTTP 后端只是跳过：bing 照常出结果，也没有多余的 HTTP 请求。"""
    cfg.search_script = None
    page = '<html><body><ol><li class="b_algo"><h2><a href="https://b.example/1">llama-swap 教程</a></h2><p>llama-swap</p></li></ol></body></html>'
    net.handler = lambda req: httpx.Response(200, text=page)
    r = await web.web_search(cfg, Q, 5)
    assert r["backends"] == ["bing"] and r["results"][0]["image"] == ""
    assert {c.url.host for c in net.calls} == {"www.bing.com"}


async def test_return_shape_backward_compatible(cfg, net, monkeypatch):
    """返回形状不变：query / answer / results / xposts / backends 都在，results 里多一个 image（空串也照给）。"""
    cfg.search_searxng_url = "https://searx.example"
    cfg.search_backends = ["searxng"]
    net.handler = httpx.Response(200, json={"results": [{"title": "S1", "url": "https://s.example/1", "content": "c"}]})
    r = await web.web_search(cfg, Q, 5)
    assert set(r) >= {"query", "answer", "results", "xposts", "backends"} and r["query"] == Q
    assert r["results"][0] == {"title": "S1", "url": "https://s.example/1", "snippet": "c", "published": "", "image": ""}


# ---------------- relevance：纯数字不再算关键实体 ----------------
def test_small_numbers_are_not_anchors():
    got = {t.text: t.anchor for t in relevance.terms("2026 12 14 国产量子计算操作系统 ez-Q")}
    assert got["12"] is False and got["14"] is False  # 日期里的日 / 月不再当关键实体（权重 3）
    assert "2026" not in got  # 年份在停用词里，直接不进词表
    assert got["ez-q"] is True
    assert relevance.terms("2026 12 14 频道")[0].weight == 1


def test_anchor_rules_version_and_model_numbers():
    anchors = {t.text: t.anchor for t in relevance.terms("Python 3.14 RTX4090 v2 ez-Q llama-swap 4090")}
    assert anchors["3.14"] and anchors["rtx4090"] and anchors["v2"] and anchors["ez-q"] and anchors["llama-swap"]
    assert anchors["4090"] is False  # 单独一个纯数字：型号要靠字母前缀，光数字不算
    assert relevance.variants("2026 12 14 国产量子计算操作系统 ez-Q") == ["2026 12 14 国产量子计算操作系统 ez-Q", "ez-Q"]


def test_number_terms_no_longer_drag_noise_in():
    """权重修好之后：只有日期里的数字对得上的结果不能靠 anchor 蒙过门槛。"""
    rs = [SearchResult(url="https://noise.example/12", title="12", snippet="14", source="bing", rank=0),
          SearchResult(url="https://good.example/ez-q", title="ez-Q 国产量子计算操作系统", snippet="2026 年发布",
                       source="bing", rank=1)]
    kept, dropped = relevance.filter_results(rs, "2026 12 14 国产量子计算操作系统 ez-Q")
    assert kept and dropped == 1 and kept[0].url.endswith("/ez-q")


# ---------------- 数据模型向后兼容 ----------------
def test_search_result_image_default_keeps_old_construction():
    """老后端 / 老测试按 6 个参数构造 SearchResult 照旧能用（image 默认空串）。"""
    r = SearchResult(url="https://a.example/1", title="t", snippet="s", source="bing", rank=0)
    assert r.image == "" and SearchResult("https://a.example/2", "t", "s", "bing", 1).image == ""
