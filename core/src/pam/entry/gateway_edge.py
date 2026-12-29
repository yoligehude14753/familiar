# 网关的 HTTP 入口层与入口限流（从 gateway.py 拆出，X38b）：路由装配 make_app、准入 / 跨域中间件、静态页、/v1/health，
# 以及入口层限流（在途请求数 _admit_req、后台任务总量 background）。纯搬家，逻辑与原 gateway.py 逐字相同；
# EdgeMixin 混进 Gateway，self 仍是网关（self.app / self.conns / self.h_ws 等）。
from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import logging
import re
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Awaitable, NamedTuple

from aiohttp import web
from aiohttp.abc import AbstractAccessLogger

from .. import edition
from ..base import limits, locale as i18n
from ..conf import group_variant
from ..identity import trust
from ..identity.auth import AuthError, ip_kind
from .auth_http import add_routes as auth_routes
from .entry_parts import Who, health_merge_async
from . import test_sandbox
from .files_http import add_routes as files_routes
from .gateway_conn import MIN_CLIENT_PROTO, PROTO, Conn
from .http_status import os_permission_guard
from ..store.db import CONTROL_READ_SECONDS, ControlReadBusy
from .http_compress import http_compress
from .ingest_http import add_routes as ingest_routes
from .ingest_http import prepare_image_response
from .participant_http import add_routes as participant_routes
from .release_http import add_routes as release_routes
from ..base.rpc_base import conn_tag

log = logging.getLogger("pam.entry.gateway")
REVALIDATE_S = 60  # 多久复查一次连着的连接的令牌（别的进程改了口令、令牌自然到期）
# web 静态资源后缀：文件不存在时回 404 而不是 SPA 的 index.html（脚本/样式拿到 HTML 会解析失败，页面白屏）
STATIC_SUFFIXES = frozenset({".js", ".mjs", ".css", ".map", ".wasm", ".woff", ".woff2"})
# 构建产物（Vite 出来的是 `assets/index-C3Xy2Ab1.js` 这种名字）：文件名里带内容 hash，正文一变名字就变，
# 所以可以长缓存 + immutable（一年内连 304 都不用问）。只认 assets/ 下、且名字里真有 hash 段的文件：
# 名字没 hash 的（favicon.ico 这种）不加，否则换了图标浏览器一年不认。
HASHED_ASSET = re.compile(r"-[A-Za-z0-9_-]{8,}\.[A-Za-z0-9]+$")
IMMUTABLE_CACHE = "public, max-age=31536000, immutable"


def _web_unavailable(lang: str) -> web.Response:
    language = "en" if lang == "en" else "zh-CN"
    message = ("Familiar isn't ready yet. Refresh this page or reinstall Familiar." if lang == "en"
               else "Familiar 界面还没准备好。请刷新页面，或重新安装 Familiar。")
    return web.Response(text=f'<!doctype html><html lang="{language}"><head><meta charset="utf-8"><title>Familiar</title></head>'
                             f'<body><main><h1>Familiar</h1><p>{message}</p></main></body></html>', content_type="text/html")


def static_cache_headers(f: Path, root: Path) -> dict[str, str]:
    """静态页的缓存头（唯一真源）：带 hash 的构建产物长缓存，其余（index.html / 兜底页 / 无 hash 资源）不缓存。

    index.html 必须是 no-cache：部署后刷新就要拿到新构建（index 里写着这次构建的 chunk 名），
    给长缓存会把整站钉在旧构建上 —— 这正是「改了但没生效」那类工单的来源。
    """
    if f.name == "index.html":
        return {"Cache-Control": "no-cache"}
    try:
        rel = f.relative_to(root).parts
    except ValueError:  # 不在 web 根下（正常走不到）：按不缓存处理
        return {"Cache-Control": "no-cache"}
    if "assets" in rel[:-1] and HASHED_ASSET.search(f.name):
        return {"Cache-Control": IMMUTABLE_CACHE}
    return {}


# ---------- 跨域（唯一真源）----------
# 哪条路径需要跨源读响应、跨源能发哪些方法 / 带哪些头、放行哪种来源网页——全部只写在这张表里；
# 判定与加头只有 _cors 中间件一处，别在路由、处理器、前端配置里另立一套（两套规则一定会打架）。
class CorsRule(NamedTuple):
    paths: tuple[str, ...]   # 路径前缀（startswith 语义，和 /v1/uploads/ups_x 这类子路径一起匹配）
    methods: str             # Access-Control-Allow-Methods
    headers: str             # Access-Control-Allow-Headers
    origins: str = "entry"   # 凭什么来源：见下面 ORIGIN_TIERS 登记的档位名（写错的名字一律不放行，不落回更宽的那一档）
    max_age: str = "600"     # 预检缓存（秒）


CORS_RULES: tuple[CorsRule, ...] = (
    # 换主机「搬数据」的跨源通道（P1 S-CORS-UPLOADS）：页面开在 A 的源上（http://192.0.2.5:8000 这类局域网 / tailnet 入口，
    # 或名册里的 edge1），暂存包要 POST /v1/uploads 传到 B（另一个 Core），再从 B 读回 /v1/files/{id}。
    # 以前这里写 origins="entry"（只认 B 自己的名册入口）：页面在 A 上时预检直接被拒，浏览器里搬家整段走不通
    # （web 侧只看到 fetch 抛错）。现在改用单独立的一档 origins="move"（跨源搬家，见 ORIGIN_TIERS）：
    # 判定仍走 trust.origin_ok 那一条线（本机回环 / 局域网 / tailnet / 配置里的入口名 / 壳内包页 app://、file://），
    # **不开 `*`**、**不回 Access-Control-Allow-Credentials**。
    # 凭据在 Authorization 头里（两条路径都是 trust.bearer，不吃 cookie），所以「跨源能读响应」只等于
    # 「页面读得到它自己那次带令牌请求的响应」：没令牌照样 401，别人的网页既拿不到令牌也拿不到任何凭据，
    # 跨源放开读响应并不等于把权限给了它。
    # 单独立一档而不是直接写 origins="admitted"：搬家这条链路的松紧以后只在这里拧；admitted 那几条
    # （加入 / 续期 / health 探路）以后被放宽时不会顺带把上传和附件带松。
    CorsRule(("/v1/uploads", "/v1/files"), "GET, POST, PUT, DELETE, OPTIONS",
             "Authorization, Content-Type, X-Chunk-Sha256, X-Pam-Bulk, Range, If-Range", "move"),
    # 加入 / 会话续期（P1：浏览器里「贴地址接上另一台机器」）：页面还开在原来那台主机上，新主机的 login / device / refresh
    # 都是 application/json 的 POST，浏览器必发预检；以前 /v1/auth/login 只有 POST 路由，预检直接 405（Allow: GET,HEAD,POST），
    # 页面侧只看到 fetch 抛错。来源判定用准入那一套（origins="admitted"）：本机、局域网、tailnet、配置里的入口、壳内包页在列，
    # 公网上的任意网页不在 —— 和 trust.admit 同一条线，不放宽也不新增第二套口径。
    # 只回 Access-Control-Allow-Origin，**不回** Access-Control-Allow-Credentials：这三条请求本来就不带我们站点的凭据
    # （前端 fetch 是默认的 credentials:'same-origin'，请求体里只有设备自己的 node_id / device_secret / refresh_token）。
    # Allow-Headers 里必须有 X-Pam-Local：本机命令行 / 本机壳换令牌时要带 <数据目录>/core.json 的那枚口令证明「我是本机」，
    # 不带它浏览器预检直接拒掉这个自定义头（预检不过 = 请求根本不发出去）。放开的是**头名**，不是身份：
    # 口令只有同一用户读得到，别的网页带一个猜的值只会被 trust 判成「不是本机」。
    CorsRule(("/v1/auth/login", "/v1/auth/device", "/v1/auth/refresh"), "POST, OPTIONS", "Content-Type, Authorization, X-Pam-Local", "admitted"),
    # 会话 Participant API：同源 / 壳内页面及其它已准入 Familiar 页面使用 Bearer bearer，
    # 只需 GET/POST 与 JSON / Authorization。匿名邀请也只能兑换成 session scoped credential；
    # 不开放 cookie credentials、任意公网来源、其它 API 前缀或附件等额外请求头。
    CorsRule(("/v1/participant/",), "GET, POST, OPTIONS", "Authorization, Content-Type", "admitted"),
    # 「贴地址接上另一台机器」的另一半（P1-b）：接上之前，页面只有 no-cors 摸一眼 /v1/health——拿到的是不透明响应，
    # 判不出「那台机器是不是 Familiar」（精度还不如 curl）。这里只开 GET + 预检；来源仍走准入那一套（origins="admitted"：
    # 本机 / 局域网 / tailnet / 配置里的入口 / 壳内包页在列，公网上的任意网页不在），**不开 `*`**、
    # **不回 Access-Control-Allow-Credentials**（health 不要 cookie；页面自己带着令牌来问也认，按同一套来源判定）。
    # 只放状态、不放敏感字段：不带令牌也不是本机回环时回哪些键由 entry_parts.HEALTH_PUBLIC_KEYS 定死，名册 / 配置警告 /
    # 磁盘 / 依赖 / 调度器心跳 / 事件循环与库锁度量都在名单外——跨源读到的和匿名 curl 一模一样，不多一个键。
    CorsRule(("/v1/health",), "GET, OPTIONS", "Authorization", "admitted"),
    # 直连授权 fetch 的产物 / 导出包 / 浏览器下载文件 / 云电脑自检（P0-4）：以前这些路径不在表里，
    # 页面在局域网 / 另一入口上带 Authorization 读它们时浏览器因没有 CORS 头拒收响应。
    # 来源仍走准入同一套（origins="admitted"：本机回环、局域网、tailnet、配置里的入口、壳内包页），
    # 只逐字回合法 Origin（**不开 `*`**、**不回 Allow-Credentials**），公网任意网页预检 403 且不带任何 CORS 头。
    CorsRule(("/v1/artifacts", "/v1/exports"), "GET, HEAD, OPTIONS", "Authorization, Content-Type, Range, If-Range", "admitted"),
    CorsRule(("/v1/browser/file", "/v1/browser/selfcheck"), "GET, HEAD, OPTIONS", "Authorization, Range, If-Range", "admitted"),
)


def cors_rule(path: str) -> CorsRule | None:
    """这条路径归哪条跨域规则管；不跨域返回 None。"""
    for rule in CORS_RULES:
        if path.startswith(rule.paths):
            return rule
    return None


def _tier_entry(app, req: web.Request, origin: str) -> bool:
    """entry：只认本 Core 名册里的入口地址（页面就是从这台机器自己的入口打开的）。
    现在没有规则用这一档（搬家用 move），留着是因为它是「最窄」的那一档，收紧某条路径时直接换回来就行。"""
    entries = {u["url"].rstrip("/") for u in app.auth.roster()}
    return origin.rstrip("/") in entries


def _tier_admitted(app, req: web.Request, origin: str) -> bool:
    """admitted：和准入（trust.admit）同一条线 —— trust.origin_ok。本机 / 局域网 / tailnet / 配置里的入口名 /
    壳内包页在列，公网上的任意网页不在。不新增第二套口径，别在这里另写一份 IP 段判定。"""
    return bool(trust.origin_ok(app, trust.origin_of(req, app), req.path))


# 跨源搬家档位认的页面 scheme：http(s) 的具名来源（本机 / 局域网 / tailnet / 名册入口），或壳内包页。
# 别的 scheme（chrome-extension://、moz-extension://、capacitor://、ws:// …）一律不放行：它们不是我们发出去的壳，
# 认了等于把「这是个我们自己的页面」这个前提交给任意宿主。
MOVE_PAGE_SCHEMES = frozenset({"http", "https", "app", "file"})


def _tier_move(app, req: web.Request, origin: str) -> bool:
    """move：换主机「搬数据」的跨源档位（/v1/uploads 上传暂存包、/v1/files 读回附件）。

    判定仍是 trust.origin_ok 这一条线（和 admitted 同一处真源，不另立一套），**外加**两条前提：
      · 页面 scheme 必须在 MOVE_PAGE_SCHEMES 里；
      · 不透明来源（Origin: null）不放行 —— 由 cors_origin 统一先挡，这里不重复。
    和 admitted 分开登记的唯一原因是留一个**独立的收紧/放宽旋钮**：以后 admitted 那几条（加入 / 续期 / health 探路）
    松了，上传和附件的口径一个字都不会跟着变。"""
    scheme = origin.split("://", 1)[0].strip().lower() if "://" in origin else ""
    if scheme not in MOVE_PAGE_SCHEMES:
        return False
    return bool(trust.origin_ok(app, trust.origin_of(req, app), req.path))


# 来源档位登记表（CorsRule.origins 的取值 → 判定）。**新档位必须在这里登记**：cors_origin 只认这张表，
# 名字写错不放行（fail closed），不会兜底成某个更宽的档位。
ORIGIN_TIERS = {"entry": _tier_entry, "admitted": _tier_admitted, "move": _tier_move}


def cors_origin(app, req: web.Request, rule: CorsRule) -> str:
    """这次请求的来源网页放不放行；放行回 Origin 原值（要逐字回给浏览器，不能改大小写或补斜杠），不放行回 ""。

    没有 Origin 头不是跨源请求（原生客户端 / 非浏览器工具）：不需要 CORS 头，但要由调用方按「预检必须带 Origin」处理，
    这里一律回 ""，调用方据此拒 OPTIONS、放行普通请求（普通请求不带 Origin 本来也读不到跨源响应）。"""
    origin = req.headers.get("Origin", "")
    if not origin:
        return ""
    if origin.strip().lower() == "null":
        # 不透明来源（沙箱 iframe / data: 页 / 重定向后的沙箱包页）：admit 对非认证路径认它（origin_ok 里 page=="null"
        # 那个分支），但**跨源读响应一律不放行** —— ACAO: null 等于对所有能塞沙箱 iframe 的公网页面开放，和 `*` 没区别。
        # 认证类路径本来就被 origin_ok 挡掉；这里挡的是 /v1/health 这种只读探路。
        return ""
    tier = ORIGIN_TIERS.get(rule.origins)
    if tier is None:
        # 档位名没登记（拼错 / 新增档位时忘了登记）：fail closed，**不**悄悄在下面兜底成某个更宽的档位。
        log.warning("跨域规则档位未登记：%r（路径 %s），不放行", rule.origins, req.path[:80])
        return ""
    return origin if tier(app, req, origin) else ""


def apply_cors(resp: web.StreamResponse, origin: str, rule: CorsRule) -> web.StreamResponse:
    """给已经算好的响应补上 CORS 头（错误响应也补：页面要能读到状态码和错误码，不然只剩一句「出了点问题」）。"""
    h = resp.headers
    h["Access-Control-Allow-Origin"] = origin
    vary = h.get("Vary", "")
    if not vary:
        h["Vary"] = "Origin"
    elif "origin" not in {v.strip().lower() for v in vary.split(",")}:
        h["Vary"] = f"{vary}, Origin"  # 别把别人的 Vary 顶掉：缓存按 (Vary, Origin) 分裂才对
    h["Access-Control-Allow-Methods"] = rule.methods
    h["Access-Control-Allow-Headers"] = rule.headers
    h["Access-Control-Max-Age"] = rule.max_age
    return resp


def enterprise_http(router, gw) -> None:
    """企业版 HTTP 路由表（/v1/admin/*）的装配口（规范 §2.2 契约 D / WP-01）。

    standard：第一行就返回 —— 不 import pam.enterprise、不注册任何路由。于是 /v1/admin/* 落到 make_app 最后那条
    兜底静态路由（h_static 对 v1/ 前缀回 404「没有这个接口」）。**404 而不是 403**：403 等于告诉对方
    「这里本来有个接口，只是你没权限」，把企业版路由表泄露给了标准版用户。
    enterprise：import 骨架包并问它要 add_routes；WP-01 的骨架还没有这个函数，所以企业版这里也先空着，
    接口由 WP-09（实例/设备总览）、WP-11（跨用户只读巡检）、WP-12（全局策略）分头登记。"""
    if not edition.is_enterprise():
        return
    edition.load_enterprise()
    add_routes = getattr(importlib.import_module(edition.QUALIFIED), "add_routes", None)
    if add_routes is None:
        return
    add_routes(router, gw)


class ErrorAccessLogger(AbstractAccessLogger):
    """Log registered route templates, never request paths, queries, headers or bodies."""

    def log(self, request, response, time: float) -> None:
        if response.status >= 400:
            resource = request.match_info.route.resource if request.match_info is not None else None
            route = resource.canonical if resource is not None else "<unmatched>"
            self.logger.info("http %s %s -> %s (%.0f ms)", request.method, route, response.status, time * 1000)


# ---------- 访问审计（C6）----------
# 登录 / 续期 / 设备凭据 / 健康口这几条路以前成功也一行不打（ErrorAccessLogger 只记 ≥400 的模板），于是
# 「谁从哪来、走的哪条路、结果如何」全不可见 —— detections/README.md 的 CORE-01…CORE-03 今天无从查。
# 这里每一条记一行结构化 JSON：ev / ok / code / status / route / via / peer_class / relayed / entry_public /
# origin_class / host / ua_class / local_cli。**绝不记令牌**：不读 Authorization、不读 cookie、不读请求体。
audit = logging.getLogger("pam.audit")
AUDIT_PATHS = ("/v1/auth/login", "/v1/auth/device", "/v1/auth/refresh")
HEALTH_LOG_EVERY_S = 30.0  # health 被端上每几秒轮询一次：同一 (对端, 路由, 是否带令牌, 状态) 每 30 秒最多一行
_health_logged: dict[tuple[str, str, bool, int], float] = {}
QUERY_TOKEN_LOG_EVERY_S = 30.0  # 灰度期用：老端还会往查询串塞令牌（B8），这里按 (对端, 路径) 采样记一条，确认它什么时候消失
_query_token_logged: dict[tuple[str, str], float] = {}


def _ua_class(ua: str) -> str:
    """空 / 浏览器 / 原生客户端（CORE-02 要的就是这三档：浏览器 UA 走的是「页面」这条路）。"""
    u = (ua or "").strip().lower()
    if not u:
        return "empty"
    return "browser" if ("mozilla/" in u or "webkit" in u or "safari" in u) else "native"


def _peer_class(o: trust.Origin | None) -> str:
    if o is None:
        return ""
    if o.loopback:
        return "loopback"
    return ip_kind(o.ip) or "unknown"


def _peer_text(o: trust.Origin | None) -> str:
    """对端地址：自建核 / 内网部署直接记；公网入口进来的只记哈希前 12 位（规则只需要按对端聚合，不需要能反查）。"""
    if o is None or not o.ip:
        return ""
    ip = str(o.ip)[:64]
    return ip if not o.public() else "sha256:" + hashlib.sha256(ip.encode()).hexdigest()[:12]


def _origin_class(app, o: trust.Origin | None, path: str) -> str:
    """来源网页是哪一类，口径与 trust.origin_ok 共用（这里只做分类，不另判一套 IP 段）。"""
    page = ((o.page if o else "") or "").strip().lower()
    if not page:
        return "absent"
    if page == "null":
        return "null"
    scheme, _, rest = page.partition("://")
    if scheme in trust.SHELL_SCHEMES:
        return f"shell_{scheme}"
    netloc = rest.split("/", 1)[0]
    if o is not None and netloc == (o.host or "").strip().lower():
        return "same_origin"
    # 同源之外的具名来源：Host 检查能接受的名字（本机 / 私网 / 配置里的入口）与公网网页分开记
    return "private_name" if app is not None and trust.host_ok(app, netloc) else "public"


def _resp_code(resp) -> str:
    """错误体里的码（{"error": {"code": ...}} 或 {"code": ...}）；不是 JSON 错误体就空串。"""
    if resp is None or resp.status < 400 or "json" not in (resp.content_type or ""):
        return ""
    try:
        data = json.loads(getattr(resp, "text", "") or "{}")
    except (ValueError, TypeError):
        return ""
    code = ((data or {}).get("error") or {}).get("code") or (data or {}).get("code") or ""
    return str(code)[:64]


class EdgeMixin:
    # ---------- 后台任务 ----------
    BG_OWNER = "gateway"  # 入口层后台任务在 jobs/bg.py 账上的属主；总量上限（background_max）数它

    async def say_bye(self, timeout_s: float = 1.0) -> None:
        """Core 要停了（停服 / 重启）：先告诉各端（{"type":"bye"}），端照常重连，但不把这次断开记成入口坏了。"""
        targets = [c for c in list(self.conns) if c.platform != "core" and not c.asleep]
        sent = []
        for c in targets:
            try:
                await c.send({"type": "bye", "reason": "stopping"})
                sent.append(c)
            except (ConnectionError, RuntimeError):
                pass
        if sent:  # send 只入队：等写协程把 bye 真写出去（到点不等）
            await asyncio.wait([asyncio.ensure_future(c.flush(timeout_s)) for c in sent], timeout=timeout_s)

    async def close_all(self, code: int = 1001, timeout_s: float = 2.0) -> int:
        """关停：把所有 WS 连接（含传输连接）一起正常关掉（1001 going away），到点没关完的不再等（对端不回关闭帧时 aiohttp 的 close 要等 10 s）。
        不关的话每条连接的处理协程要等到 runner.cleanup 的超时才被取消——有端连着就必然用满整个关停时限。返回发起关闭的条数。"""
        tasks = [asyncio.ensure_future(c.close(code)) for c in [*self.conns, *self._auth_pending, *self.bulks]]
        if not tasks:
            return 0
        _, late = await asyncio.wait(tasks, timeout=timeout_s)
        for t in late:
            t.cancel()
        if late:
            await asyncio.wait(late, timeout=0.5)
            log.warning("关停：%d 条连接到点没关完，不再等", len(late))
        for t in tasks:
            if t.done() and not t.cancelled():
                t.exception()  # 取走：对端已断的 close 报错不留「没人取结果」的告警
        return len(tasks)

    def background(self, coro: Awaitable) -> "asyncio.Task | None":
        """入口层起的后台任务（请求处理、给别的会话转发等）：进 jobs/bg.py 的账（属主 gateway），总数超 background_max 时：
        超了不起，关掉协程、回 None（调用方要能接受）。"""
        lim = limits.limits()
        jm = getattr(self.app, "job_manager", None)
        n = jm.bg.count(self.BG_OWNER) if jm is not None else 0
        if n >= lim.background_max:
            limits.note("background_full", f"入口层后台任务已有 {n} 个，上限 {lim.background_max}")
            if asyncio.iscoroutine(coro):
                coro.close()
            return None
        t = jm.spawn(coro, name="gateway.entry", owner=self.BG_OWNER) if jm is not None else asyncio.ensure_future(coro)
        return t

    # ---------- aiohttp 装配 ----------
    def make_app(self) -> web.Application:
        # 中间件顺序有语义：`os_permission_guard` 最外层 —— 任何入口处理中冒出来的 OS 权限拒绝
        # （PermissionError / EACCES）都在这里统一翻成 403 os_permission_denied，不落到 500（契约 A）。
        # `http_compress` 最内层（贴着 handler）：只有它拿到的是「已算好正文」的响应；它写完 Vary 之后
        # `_cors` 再把 Origin 并进同一个 Vary，两头都不会把对方的维度顶掉（手机端过最后一公里就靠这层压产物）。
        wa = web.Application(client_max_size=8 * 1024 * 1024,
                             middlewares=[os_permission_guard, self._admit, self._cors, http_compress])
        wa.on_response_prepare.append(prepare_image_response)
        wa.on_response_prepare.append(self._cors_prepare)
        auth_routes(wa.router, self.app)
        wa.router.add_get("/v1/health", self.h_health)
        ingest_routes(wa.router, self.app)
        participant_routes(wa.router, self.app)
        from .resource_lease_http import add_routes as resource_lease_routes

        resource_lease_routes(wa.router, self.app)
        from ..feeds.inspiration_http import add_routes as inspiration_routes

        inspiration_routes(wa.router, self)
        # group=False（PAM_GROUP=0 的构建，conf/group_variant.py）：一条路由都不减，只把 /v1/shared/ 的处理器
        # 换成 0.6.1 的产物分享（Group 的访客链接分支不可达；产物分享链接照常开，见 files_http.add_routes）。
        files_routes(wa.router, self.app, group=group_variant.enabled())
        release_routes(wa.router, self.app)
        from ..browser.http import add_routes as browser_routes  # 云端浏览器：noVNC 页 / websockify 转发 / 截图 / noVNC 静态

        browser_routes(wa.router, self)
        from agent_diary import add_routes as diary_routes  # 日记：/v1/diaries（Today 同形状，给其他应用；端上走 diaries.* RPC）；模块关着时 _admit 回 404

        diary_routes(wa, self.app.diary.store, owner_of=self._diary_owner, generator=self.app.diary.gen)
        wa.router.add_get("/v1/ws", self.h_ws)
        wa.router.add_get("/v1/noise", self.h_noise)  # Noise_XX 加密通道（照 Muse NOISE_WS_PATH）
        enterprise_http(wa.router, self)  # 企业版 /v1/admin/*：standard 下这里什么都不注册（404，不是 403）
        wa.router.add_get("/{tail:.*}", self.h_static)  # 最后注册：web 前端
        return wa

    async def _health_authed(self, req: web.Request) -> bool:
        """带着有效登录令牌来问 health：名册、配置警告、磁盘档位、依赖状态、调度器心跳和事件循环 / 库锁度量只给已登录的设备（U-08、M21）。"""
        header = req.headers.get("Authorization", "")
        token = header[7:] if header.lower().startswith("bearer ") else req.query.get("access_token", "")
        try:
            if not token and not req.query.get("ticket"):
                return False
            if not token or token.startswith("pct_"):
                # 票据兑换会扣次数，Core 身份可能结算模块开关，两者留在原属主。
                trust.bearer(req, self.app)
            else:
                # 普通登录令牌只读。传已解析的只读请求字段，仍由 bearer 判定身份和路径。
                credentials = SimpleNamespace(headers=req.headers, query=req.query, path=req.path)
                await self.app.db.control_read(trust.bearer, credentials, self.app)
        except AuthError:
            return False
        return True

    def _health_busy(self, req: web.Request, who: Who) -> web.Response:
        self._audit_health(req, who.origin, who, status=503)
        message = "Status is temporarily unavailable. Try again later." if i18n.effective(self.app) == "en" else "暂时无法读取健康状态，请稍后再试"
        return web.json_response({"error": {"code": "busy", "message": message}}, status=503)

    async def h_health(self, req: web.Request) -> web.Response:
        """/v1/health：网关只给连接自己的几个键，其余各段由 entry_parts.HEALTH 登记的域各自决定给不给；
        合并完统一过一遍公开名单（entry_parts.health_merge_async）——不带令牌、不是本机回环时只剩 HEALTH_PUBLIC_KEYS。"""
        cfg = self.cfg
        origin = trust.origin_of(req, self.app)
        who = Who(origin=origin)
        try:
            # 鉴权、状态快照和版本文件共用一个截止时间，避免满载时逐项叠加等待。
            async with asyncio.timeout(CONTROL_READ_SECONDS):
                authed = await self._health_authed(req)
                who = Who(origin=origin, authed=authed, web_dir=self.web_dir, started_at=self.started_at)
                base = {"ok": True, "core_id": cfg.core_id, "role": cfg.core_role, "proto": PROTO, "min_proto": MIN_CLIENT_PROTO}
                body = await health_merge_async(self.app, who, base)
        except (ControlReadBusy, TimeoutError):
            return self._health_busy(req, who)
        self._audit_health(req, origin, who, status=200)
        return web.json_response(body)

    # ---------- 访问审计（C6）----------
    def _audit(self, req: web.Request, origin: "trust.Origin | None", status: int, code: str = "") -> None:
        """登录 / 设备凭据 / 续期各记一行（成功与失败都记，detections README 的 L1）。不碰令牌、不读请求体。"""
        if req.method == "OPTIONS" or not req.path.startswith(AUDIT_PATHS):
            return
        ev = "auth.login" if req.path.endswith("/login") else ("auth.device" if req.path.endswith("/device") else "auth.refresh")
        try:
            audit.info(json.dumps({
                "ev": ev, "ok": 200 <= status < 300, "code": code, "status": status,
                "method": req.method, "route": (origin.route if origin else ""), "via": (origin.via if origin else ""),
                "peer_class": _peer_class(origin), "peer": _peer_text(origin),
                "relayed": bool(origin and origin.relayed), "entry_public": bool(origin and origin.public()),
                "host": str((origin.host if origin else "") or "")[:120],
                "origin_class": _origin_class(self.app, origin, req.path),
                "ua_class": _ua_class(req.headers.get("User-Agent", "")),
                "local_cli": bool(origin and origin.local_cli_ok),
            }, ensure_ascii=False))
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 审计写不进去不能挡请求（同 login_events 的口径）
            log.warning("访问审计日志写入失败", exc_info=True)

    def _audit_health(self, req: web.Request, origin: "trust.Origin", who: Who, *, status: int = 200) -> None:
        """非本机 / 匿名读健康口会暴露「这台在不在、叫什么、能不能免登录」：采样记一行（detections README 的 L2）。
        同一 (对端, 路由, 是否带令牌, 状态) 每 HEALTH_LOG_EVERY_S 秒最多一行：端上轮询很密，全量会把日志淹掉。"""
        key = (str(origin.client or origin.ip or "")[:64], origin.route, who.authed, status)
        t = time.monotonic()
        last = _health_logged.get(key)
        if last is not None and t - last < HEALTH_LOG_EVERY_S:
            return
        if len(_health_logged) > 512:  # 对端表无界：满了先清（采样精度换内存）
            _health_logged.clear()
        _health_logged[key] = t
        try:
            audit.info(json.dumps({
                "ev": "http.health", "ok": 200 <= status < 300, "authed": who.authed, "local": who.local,
                "status": status, "route": origin.route, "via": origin.via,
                "peer_class": _peer_class(origin), "peer": _peer_text(origin),
                "relayed": origin.relayed, "entry_public": origin.public(),
                "host": str(origin.host or "")[:120], "origin_class": _origin_class(self.app, origin, req.path),
                "ua_class": _ua_class(req.headers.get("User-Agent", "")),
                "local_cli": origin.local_cli_ok,
            }, ensure_ascii=False))
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
            log.warning("访问审计日志写入失败", exc_info=True)

    def _audit_query_token(self, req: web.Request, origin: "trust.Origin") -> None:
        """老端仍会把登录令牌塞进查询串（B8：地址进历史 / 日志 / Referer）。新端已改成 Bearer + 片段 + 一次性票据，
        这里只记「谁还在这么用」，不拦请求；同一 (对端, 路径) 每 30 秒最多一行，灰度期用它确认旧端什么时候消失。"""
        if "access_token" not in req.query:
            return
        key = (str(origin.client or origin.ip or "")[:64], req.path)
        t = time.monotonic()
        last = _query_token_logged.get(key)
        if last is not None and t - last < QUERY_TOKEN_LOG_EVERY_S:
            return
        if len(_query_token_logged) > 512:
            _query_token_logged.clear()
        _query_token_logged[key] = t
        try:
            audit.info(json.dumps({
                "ev": "auth.query_token", "path": req.path, "method": req.method,
                "route": origin.route, "via": origin.via,
                "peer_class": _peer_class(origin), "peer": _peer_text(origin),
                "relayed": origin.relayed, "entry_public": origin.public(),
                "host": str(origin.host or "")[:120], "origin_class": _origin_class(self.app, origin, req.path),
                "ua_class": _ua_class(req.headers.get("User-Agent", "")),
            }, ensure_ascii=False))
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
            log.warning("访问审计日志写入失败", exc_info=True)

    def _diary_owner(self, req: web.Request) -> str:
        from ..mem.diary import OWNER

        try:
            trust.bearer(req, self.app)
        except AuthError as e:
            # 状态一律取码表（契约 A）：401 只给 token_invalid / token_expired / device_revoked；
            # device_removed 是 403（要重新配对，但不是"令牌有问题"）、not_configured 是 503 —— 不许一律 401。
            from .http_status import status_for

            exc = web.HTTPException(text=json.dumps({"success": False, "code": e.code, "message": str(e),
                                                     "data": None}),
                                    content_type="application/json")
            exc.set_status(status_for(e.code))
            raise exc from None
        self.app.diary.gen.refresh_names()
        return OWNER

    @web.middleware
    async def _admit(self, req: web.Request, handler):
        """准入（trust.admit）：Host / Origin、功能模块关着的路由（404 module_disabled）、联网方式「只局域网」时公网入口一律拒。"""
        origin = None
        try:
            origin = trust.origin_of(req, self.app)
            self._audit_query_token(req, origin)
            trust.admit(self.app, origin)
        except ControlReadBusy:
            # 公网准入读 network.mode 可能比 handler 更早耗尽读连接。失败时绝不能绕过准入。
            if req.path == "/v1/health" and origin is not None:
                return self._health_busy(req, Who(origin=origin))
            raise
        except trust.Denied as e:
            self._audit(req, origin, e.status, e.code)
            return self.err(e.status, e.code, e.message)
        resp = await handler(req)
        self._audit(req, origin, resp.status, _resp_code(resp))
        return resp

    @web.middleware
    async def _cors(self, req: web.Request, handler):
        """跨域（规则见模块级 CORS_RULES，唯一真源）：预检在这里直接答，别让路由层的 405 先把它挡掉
        （aiohttp 的兜底 GET 静态路由会把 Allow 凑成 GET,HEAD,POST，浏览器读到没有 Access-Control-Allow-Origin 就当预检失败）。
        预检一定带 Origin：不带的 OPTIONS 直接 403。非法来源由 _admit 更早拒成 403 且不带任何 CORS 头（浏览器据此拦住读响应）。"""
        rule = cors_rule(req.path)
        if rule is None:
            return await handler(req)
        origin = cors_origin(self.app, req, rule)
        if req.method == "OPTIONS":
            if not origin:  # 无 Origin / 来源不认：不是我们放行的预检，别回 CORS 头
                return web.Response(status=403)
            resp = web.Response(status=204)
        else:
            resp = await handler(req)
        if not origin or "Access-Control-Allow-Origin" in resp.headers:
            return resp
        return apply_cors(resp, origin, rule)

    async def _cors_prepare(self, req: web.Request, resp: web.StreamResponse) -> None:
        """在响应头刷出去之前补 CORS：StreamResponse（Range 下载 / zip 成员 / 流式响应）在处理器里就 prepare 并写头了，
        中间件拿到响应再补已经太晚。规则 / 来源判定 / 加头与 _cors 共用同一套；已经补过头（普通响应由 _cors 补）就跳过，
        绝不重复追加 Vary。"""
        if "Access-Control-Allow-Origin" in resp.headers:
            return
        rule = cors_rule(req.path)
        if rule is None:
            return
        origin = cors_origin(self.app, req, rule)
        if origin:
            apply_cors(resp, origin, rule)


    async def h_static(self, req: web.Request) -> web.StreamResponse:
        tail = req.match_info.get("tail", "")
        if tail.startswith("v1/"):
            return self.err(404, "not_found", "没有这个接口")
        if test_sandbox.no_web():
            # 评测沙箱（PAM_TEST_MODE=1 且 PAM_TEST_NO_WEB=1）：静态站点不挂。回 503 + 一句原因，
            # 不退回 index.html、不拿「还没构建」的占位页冒充正常页面 —— 死页比不可用更费轮次。
            return web.Response(status=test_sandbox.WEB_UNAVAILABLE_STATUS, text=test_sandbox.web_unavailable_body(),
                                content_type="text/plain", charset="utf-8")
        root = self.web_dir
        if not root or not root.is_dir():
            return _web_unavailable(i18n.effective(self.app))
        root = root.resolve()
        f = (root / tail).resolve() if tail else root / "index.html"
        if root not in f.parents and f != root:
            return self.err(404, "not_found", "路径越界")
        if f.is_dir():
            f = f / "index.html"
        if not f.is_file():
            # 构建产物不存在（旧懒加载 chunk 被新构建替换）回 404，别回 index.html：动态 import 拿到 HTML 会解析失败。
            # base='./' 下入口可能带前缀。构建资源和 mili 图集缺失时都应返回 404。
            if {"assets", "mili"}.intersection(Path(tail).parts[:-1]) or Path(tail).suffix.lower() in STATIC_SUFFIXES:
                return self.err(404, "not_found", f"没有 /{tail}")
            f = root / "index.html"  # SPA 路由回退
            if not f.is_file():
                return _web_unavailable(i18n.effective(self.app))
        # 缓存头见表（static_cache_headers）：入口页 no-cache、assets/ 下带 hash 的产物 immutable、其余不写。
        headers = static_cache_headers(f, root)
        if f.suffix.lower() == ".webp":  # aiohttp 在部分 Python 版本未内置 WebP 类型
            headers["Content-Type"] = "image/webp"
        return web.FileResponse(f, headers=headers)

    def _admit_req(self, conn: Conn, frame: dict) -> int | None:
        """收到一个 req：算进这条连接的在途数、返回它的序号；这条连接在途已满（conn_max_inflight）时返回 None（调用方回 overloaded、不起任务）。"""
        lim = limits.limits()
        n = len(conn.inflight)
        if n >= lim.conn_max_inflight:
            limits.note("conn_overloaded", f"ws 在途请求已有 {n} 个，上限 {lim.conn_max_inflight} {conn_tag(conn)}：{frame.get('method')}")
            return None
        conn._rpc_seq += 1
        conn.inflight[conn._rpc_seq] = (str(frame.get("method", "")), time.monotonic())
        return conn._rpc_seq


RUNNER_SHUTDOWN_S = 3.0


async def farewell(app: "App", ctx: "lifecycle.Ctx") -> None:
    """网关停服前的道别（gateway.farewell 服务的 stop）：先发 bye、告诉端是重启，再关掉所有连接。"""
    from ..runtime import shutdown
    from ..store.events import CORE_RESTARTING

    shutdown.begin()  # 先立关停标记再发 bye：端收到 bye 立刻重连时新 WS 会直接被 503 拒掉，不再钻进 farewell 与 runner.cleanup 之间的窗口
    await ctx.gw.say_bye()
    try:  # 在线的端马上会断开：告诉它是重启，断开期间显示「Familiar 正在升级，马上回来」，不当成断线
        drain = app.drain
        app.bus.emit_ephemeral(CORE_RESTARTING, {"phase": "stopping", "reason": drain.reason if drain.active() else "restart"})
        await asyncio.sleep(0.2)  # 让这一帧发出去再关连接
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
        log.exception("core.restarting stopping")
    await ctx.gw.close_all()  # 端收到 bye + 关闭帧后照常重连；这里不关，runner.cleanup 要等每条连接的处理协程自己结束
