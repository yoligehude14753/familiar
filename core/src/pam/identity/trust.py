# 信任判断：来源、准入、凭据、身份四个问题只在这里回答，别处只问它。
#   来源 origin_of     这条连接从哪来（本机回环 / 局域网 / tailnet / 公网入口 / 中继），读对端地址、转发头、X-Pam-Via 的唯一地方
#   准入 admit         这条连接让不让进（Host / Origin 检查、功能模块关着的 HTTP 路由、联网方式「只局域网」）
#   凭据 parse_hello_credential / authenticate  握手凭据只分派一次（登录令牌 / Familiar 身份 / claim / 加入码 / 刷新令牌 / 设备凭据）：形状不对或两种同时给出都拒，
#                       没有兜底登录；authenticate 会消费一次性凭据，调用方必须先 admit。bearer 取并验 HTTP 的登录令牌
#   身份 allows/require  调用方是不是用户自己登录的设备、是不是本机、是不是另一台 Familiar
# 不设开关、不留两套写法；出口网络策略（runtime/netpolicy.py）只管 Core 往外连，不在这里：这里判「来源」，那里判「去向」。
# route 的取值沿用名册 kind（config.KINDS：local / lan / tailscale / public / relay；判断不了为空串），因为 hello.route 和设备表里存的就是它。
from __future__ import annotations

import hmac
import ipaddress
import logging
import re
import secrets
import socket
import time
from urllib.parse import urlsplit
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ..base import limits
from .auth import INTERNAL_NODES, PLATFORMS, AuthError, ip_kind
from ..base.rpc_base import RpcError

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.trust")

# 这几条路发登录令牌、开会话：来源网页是不透明源（Origin: null，沙箱 iframe、data: 页面）也拒，正常客户端不会这样来
AUTH_PATHS = ("/v1/auth/", "/v1/ws", "/v1/noise", "/v1/desktop", "/v1/ingest/agent_hook")
# 带这些头的请求是别人转进来的（Noise 隧道 / 中继、Cloudflare、本机反代），对端是回环也不算 Core 本机发起
RELAYED_HEADERS = ("X-Pam-Via", "CF-Connecting-IP", "Forwarded", "X-Forwarded-For", "X-Real-IP")
# 公网 DNS 解析不到、攻击者买不到的名字：本机、mDNS、tailnet MagicDNS、家用路由器的局域网后缀。
# 单段名（nas、daheng）**不再**一律放行：它只在局域网里解析，但谁都能往 Host / Origin 里写，等于把「任意名字」当私网名认了；
# 单段名只在配置里登记过（_known_names：public_url / 入口 / 中继 / gw_hosts / 本机主机名）时才算我们的入口。
_PRIVATE_SUFFIXES = (".localhost", ".local", ".ts.net", ".lan", ".home", ".home.arpa", ".internal")
# 壳内包页的 scheme：macOS / iOS 壳（WKWebView 自定义 scheme、file:// 本地包页）与 Capacitor 打包的页面。
SHELL_SCHEMES = frozenset({"app", "file"})
# app:// 允许的 host（壳自己的 scheme handler）：别的 App / 别的 WebView 也能注册同名 scheme，
# 所以 scheme 本身不是身份，host 才对得上我们发出去的壳。
SHELL_APP_HOSTS = frozenset({"familiar", "com.familiar.app", "dev.yoli.pam"})
# 本机命令行口令的请求头（cli_local.HEADER 是同一个名字，test_trust_local_cli.py 逐字比对，改一边要改另一边）：
# core.json 里这一进程写的那一枚只有同一用户读得到，浏览器里的页面读不到。
LOCAL_CLI_HEADER = "X-Pam-Local"
_TAILNET = ipaddress.ip_network("100.64.0.0/10")
# Familiar 身份（platform=core）的令牌只许访问附件和产物
_CORE_HTTP_PATHS = re.compile(r"/v1/(?:uploads(?:/[A-Za-z0-9_-]+)?|files(?:/[A-Za-z0-9_-]+(?:/(?:preview|thumb))?)?|artifacts/[A-Za-z0-9_-]+/(?:raw|file|preview|thumb|versions/[0-9]+/(?:file|preview)))")

CAPS = ("owner_device", "this_machine", "core_peer", "owner_device_or_local_ops", "mac_device")
LAN_ONLY_CODE = "lan_only"
LAN_ONLY_MESSAGE = "这台 Familiar 只允许局域网连接"


@dataclass(frozen=True)
class Origin:
    route: str           # 路线（取值同名册 kind）：公网入口 public、中继 relay，其余按对端 IP 网段；判断不了为空串
    ip: str              # 对端地址（HTTP 是 req.remote，连接是握手时的 peer）
    via_noise: bool      # 是 Noise 通道（HTTP 请求带 X-Pam-Via，或会话走 Noise）
    loopback: bool = False       # 对端地址是回环
    entry_public: bool = False   # 从公网入口进来的（internet_port、Cloudflare、中继）
    relayed: bool = False        # 是别人转进来的（带转发头，或经中继），对端是回环也不算本机发起
    host: str | None = None      # HTTP 的 Host 头；None = 不是 HTTP 请求（握手后的会话）
    forwarded_host: str | None = None  # 反代改写了 Host 时，原入口的 X-Forwarded-Host（只拿来跟 Origin 比同源，不单独当身份）
    page: str | None = None      # HTTP 的 Origin 头（来源网页）；None = 原生客户端
    path: str = ""
    scheme: str = "http"         # 对外的协议（算上 X-Forwarded-Proto）
    client: str = ""             # 限流用的来源：本机反代转进来的看 CF-Connecting-IP，其余看对端地址
    via: str = ""                # 进来的路（edge / cloudflare / lan / relay，Noise 带 +noise）；日志与 hello 用
    local_cli_ok: bool = False   # 带对了本机命令行口令（core.json，同用户可读），且是回环直连、不经隧道 / 反代 / 公网入口

    def this_machine(self) -> bool:
        """本机进程直接发来的：对端是回环，不是 Noise 隧道 / 中继 / 本机反代转进来的，也不是公网入口。"""
        return self.loopback and not self.relayed and not self.entry_public

    def public(self) -> bool:
        return self.entry_public


def _addr(host: str | None):
    try:
        ip = ipaddress.ip_address((host or "").strip("[]").split("%")[0])
    except ValueError:
        return None
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip


def seen_route(via: str, peer: str | None) -> str:
    """Core 按连接特征看到的路线（取值同名册 kind）：经中继 relay；公网入口（CF-Connecting-IP 头或 internet_port）public；
    其余按对端 IP 网段（回环 local、100.64/10 tailscale、私网 lan）；判断不了为空串。不认具体主机。"""
    kind = via.split("+")[0]
    if kind == "relay":
        return "relay"
    if kind in ("cloudflare", "edge"):
        return "public"
    k = ip_kind(peer)
    return "" if k == "public" else k  # 直连口上来的公网 IP 说不清是哪条路


def _local_cli_ok(app: "App | None", given: str, *, loopback: bool, relayed: bool, public: bool) -> bool:
    """请求带的是不是这一进程写在 core.json 里的本机命令行口令（cli_local.h_local_cli 用同一个值）。
    只认回环直连、不经隧道 / 反代 / 公网入口的请求；没有口令（老进程 / 评测沙箱）时一律 False。"""
    token = str(getattr(app, "local_token", "") or "") if app is not None else ""
    if not token or not given or not loopback or relayed or public:
        return False
    return hmac.compare_digest(str(given), token)


def origin_of(src: Any, app: "App | None" = None) -> Origin:
    """唯一读对端地址、转发头、X-Pam-Via 的地方。src 是 HTTP 请求（要给 app：公网入口看配置里的 internet_port），或已建好来源的连接。"""
    if isinstance(src, Origin):
        return src
    if getattr(src, "origin", None) is not None and not hasattr(src, "headers"):
        return src.origin
    req = src
    h = req.headers
    remote = req.remote or ""
    ip = _addr(remote)
    sock = req.transport.get_extra_info("sockname") if req.transport else None
    cfg = app.cfg if app is not None else None
    k = ip_kind(remote)
    # 对端本身就是公网地址（网关直接绑在公网 IP 上、没配 internet_port）也是公网入口，否则「只局域网」对它不生效（r2 S06-F7）
    public = "CF-Connecting-IP" in h or bool(cfg and cfg.internet_url and sock and sock[1] == cfg.internet_port) or k == "public"
    loopback = bool(ip is not None and ip.is_loopback)
    relayed = any(x in h for x in RELAYED_HEADERS)
    via = ("cloudflare" if "CF-Connecting-IP" in h else "edge") if public else "lan"
    forwarded_host = (h.get("X-Forwarded-Host", "").split(",")[0].strip() or None)
    return Origin(route="public" if public else ("" if k == "public" else k), ip=remote, via_noise="X-Pam-Via" in h, loopback=loopback,
                  entry_public=public, relayed=relayed, host=h.get("Host", ""), forwarded_host=forwarded_host,
                  page=h.get("Origin"), path=req.path,
                  scheme=h.get("X-Forwarded-Proto", req.scheme).split(",")[0].strip(), client=(h.get("CF-Connecting-IP") or remote) if loopback else remote,
                  via=via, local_cli_ok=_local_cli_ok(app, h.get(LOCAL_CLI_HEADER, ""), loopback=loopback, relayed=relayed, public=public))


def conn_origin(peer: str | None, public: bool, via: str) -> Origin:
    """一条已握手的连接（直连 WS、Noise 通道、中继虚拟连接）的来源。"""
    ip = _addr(peer)
    return Origin(route=seen_route(via, peer), ip=peer or "", via_noise=via.endswith("+noise"), loopback=bool(ip is not None and ip.is_loopback),
                  entry_public=public, relayed=via.split("+")[0] == "relay", client=peer or "", via=via)


# ---------- 准入 ----------
class Denied(Exception):
    """admit 不放行：status 是 HTTP 状态码，code / message 同错误体。"""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def hostname(netloc: str) -> str:
    """Host 头 / URL 的主机部分（去端口、去 IPv6 方括号、小写、去末尾点）。"""
    h = netloc.strip().lower()
    if h.startswith("["):
        return h[1:h.find("]")] if "]" in h else h[1:]
    if h.count(":") == 1:
        h = h.split(":", 1)[0]
    return h.rstrip(".")


def _ip(h: str):
    try:
        return ipaddress.ip_address(h)
    except ValueError:
        return None


def _private_name(h: str) -> bool:
    """解析不到公网、也买不到的名字（见 _PRIVATE_SUFFIXES）。任意单段名不在此列：它得先在配置里登记（_known_names）。"""
    return h == "localhost" or h.endswith(_PRIVATE_SUFFIXES)


def _local_ip(ip) -> bool:
    return ip.is_loopback or ip.is_private or ip.is_link_local or ip in _TAILNET


def _shell_page_ok(o: Origin, scheme: str, rest: str) -> bool:
    """壳内包页（app:// / file://）。以前这两个 scheme 一律放行：任何能让 WebView 带上这个 Origin 的宿主——
    另一个 App 注册的同名 scheme、被下载到本地再打开的网页——都等于跳过了来源检查。现在只认：
      · app://：host 在 SHELL_APP_HOSTS 里（我们自己发出去的壳）；桌面壳（macOS WKWebView / Electron）的包内页
        本来就是 app://familiar，加入远端 Core 时请求经公网入口或隧道 / 中继进来，来源仍只认这个精确的 scheme + host，
        不因公网 / 中继就拒掉（公网任意网页的 Origin 是 http(s)://，永远走不到这一支）；
      · file://：页面就在这台机器上（来源地址是回环 / 私网），公网和中继上来的不算；
      · file:// 还要求这条请求不是经隧道 / 中继 / 反代 / 公网入口转进来的。"""
    if scheme == "app":
        host = rest.split("/", 1)[0].split(":", 1)[0].strip().lower()
        return host in SHELL_APP_HOSTS
    if o.relayed or o.public():
        return False
    ip = _addr(o.client or o.ip)
    return ip is not None and _local_ip(ip)


def _entry_urls(app: "App", *, trusted: bool = False) -> list[str]:
    """Core 自己配置或对端名册里会下发的入口 URL（public_url、中继、公网/国内/edge 入口、可选 trusted_origins、监听地址）。"""
    cfg = app.cfg
    urls: list[str] = [cfg.public_url, cfg.relay_url, *cfg.internet_url.split(","), *getattr(cfg, "cn_url", "").split(",")]
    if trusted:
        extra = getattr(cfg, "trusted_origins", "")
        if isinstance(extra, str):
            urls.extend(extra.split(","))
        elif isinstance(extra, (list, tuple, set)):
            urls.extend(str(u) for u in extra)
    urls.extend(u["url"] for u in app.auth.roster())
    return [str(u).strip() for u in urls if str(u).strip()]


def _site_origin(u: str) -> tuple[str, str, int] | None:
    """URL → 规范化的 origin (scheme, host, port)；默认端口显式补成 80 / 443，和浏览器的 Origin 头对齐。"""
    raw = str(u or "").strip()
    if not raw:
        return None
    if "://" not in raw:
        raw = "http://" + raw
    try:
        parts = urlsplit(raw)
        scheme = parts.scheme.lower()
        host = (parts.hostname or "").lower().rstrip(".")
        port = parts.port
    except ValueError:
        return None
    if scheme not in ("http", "https") or not host:
        return None
    if port is None:
        port = 443 if scheme == "https" else 80
    return (scheme, host, port)


def _known_names(app: "App") -> set[str]:
    """配置和名册里写着的入口主机名（public_url、公网入口、中继、监听地址），加本机主机名。"""
    cfg = app.cfg
    names = {hostname(u.split("://", 1)[-1].split("/", 1)[0]) for u in _entry_urls(app)}
    names.update(hostname(h) for h in cfg.gw_hosts)
    names.add(socket.gethostname().lower().rstrip("."))
    return names - {""}


def _known_origins(app: "App") -> set[tuple[str, str, int]]:
    """Core 自己配置 / 下发的入口 origin（scheme + host + port），用来放行自己页面跨入口访问自己。"""
    return {origin for u in _entry_urls(app, trusted=True) if (origin := _site_origin(u))}


def host_ok(app: "App", host: str) -> bool:
    """DNS 重绑定防护：浏览器打开 evil.example 再把它解析到 127.0.0.1 / 局域网，请求带的 Host 是 evil.example。
    IP 字面量不经 DNS、可信；名字只认解析不到公网的那几类和配置里的入口。"""
    h = hostname(host)
    return not h or _ip(h) is not None or _private_name(h) or h in _known_names(app)


def origin_ok(app: "App", o: Origin, path: str) -> bool:
    """来源网页：不带 Origin 的是原生客户端；壳内包页（app://、file://）可信；http(s) 页面要和请求同源，
    或者在本机 / 局域网 / tailnet 地址、配置里的入口上。公网上的任意网页（含公网 IP 字面量）都不算。
    例外：这个 Origin 精确等于 Core 自己配置 / 下发的公网或 edge 入口 origin（如 cn_url / internet_url 里的
    http://<公网IP>:<端口>）时放行——页面开在自己的 edge 入口上，再经名册里的局域网 / tailnet / 域名入口连回同一台 Core，
    仍是这台 Core 自己的页面；只匹配完整 scheme+host+port，绝不按「任意公网 IP / 任意域名」放宽。"""
    if o.page is None:
        return True
    p = o.page.strip().lower()
    if p == "null":
        return not path.startswith(AUTH_PATHS)
    scheme, _, rest = p.partition("://")
    if scheme in SHELL_SCHEMES:
        return _shell_page_ok(o, scheme, rest)
    if scheme not in ("http", "https") or not rest:
        return False
    netloc = rest.split("/", 1)[0]
    if netloc == (o.host or "").strip().lower():
        return True
    xfh = (o.forwarded_host or "").strip().lower()
    if xfh and netloc == xfh:
        # 反代把 Host 改成了 127.0.0.1:18810，但 X-Forwarded-Host 还是我们的入口：只认登记过的入口主机，不认任意头值
        fh = hostname(xfh)
        fip = _ip(fh)
        if (fip is not None and _local_ip(fip)) or (fip is None and (_private_name(fh) or fh in _known_names(app))):
            return True
    h = hostname(netloc)
    ip = _ip(h)
    if ip is not None:
        return _local_ip(ip) or _page_origin(scheme, netloc) in _known_origins(app)
    return _private_name(h) or h in _known_names(app) or _page_origin(scheme, netloc) in _known_origins(app)


def _page_origin(scheme: str, netloc: str) -> tuple[str, str, int] | None:
    """来源 Origin 的规范化 (scheme, host, port)；带 userinfo 或解析不出来的返回 None（不放行）。"""
    if "@" in netloc:
        return None
    try:
        parts = urlsplit(f"{scheme}://{netloc}")
        host = (parts.hostname or "").lower().rstrip(".")
        port = parts.port
    except ValueError:
        return None
    if not host:
        return None
    if port is None:
        port = 443 if scheme == "https" else 80
    return (scheme, host, port)


def admit(app: "App", origin: Origin, *, path: str | None = None) -> None:
    """让不让这条连接进来；不放行抛 Denied。HTTP 请求（origin.host 不是 None）先查 Host、Origin，再看功能模块关着的路由，
    最后两种连接都查联网方式：「只局域网」时公网入口进来的一律拒（lan_only）。"""
    path = path if path is not None else origin.path
    if origin.host is not None:
        if not origin.public() and not host_ok(app, origin.host):
            log.warning("拒绝 Host=%r 的请求 %s（不是本机、局域网或配置里的入口）", origin.host[:80], path)
            raise Denied(403, "bad_host", "这个地址不是这台 Familiar 的入口")
        if not origin_ok(app, origin, path):
            log.warning("拒绝来源网页 %r 的请求 %s", (origin.page or "")[:80], path)
            raise Denied(403, "bad_origin", "别的网页不能访问这台 Familiar")
        if off := app.modules.http_ok(path):
            raise Denied(404, "module_disabled", f"功能模块 {off} 已关闭")
    if origin.public() and app.access.mode() == "lan":
        raise Denied(403, LAN_ONLY_CODE, LAN_ONLY_MESSAGE)


def same_origin_page(o: Origin) -> bool:
    """这次请求是浏览器从这台 Core 自己发出去的页面上发的（Origin 与 Host 同源），且 Host 是本机回环：
    本机 Web 控制台照旧免登录，本机别的端口上的页面（另一个源）不算。"""
    page = (o.page or "").strip().lower()
    host = (o.host or "").strip().lower()
    # this_machine() = 回环直连、不经 Noise/中继、不是公网入口：挂在 CF Tunnel / Nginx 反代后面的
    # Core（peer 也是 127.0.0.1）不能算本机页面，否则公网同源请求直接免登录拿主令牌。
    if not page or page == "null" or not host or not o.this_machine():
        return False
    scheme, _, rest = page.partition("://")
    if scheme not in ("http", "https") or rest.split("/", 1)[0] != host:
        return False
    h = hostname(host)
    ip = _addr(h)
    # 只有 localhost / 127.0.0.1 / [::1] 算本机；域名（core.example.org）解析不出来时**不算**，
    # 旧写法 `ip is None or ip.is_loopback` 会让任意域名都通过（反代暴露时就是免登录洞）。
    return h == "localhost" or (ip is not None and ip.is_loopback)


def auto_login_ok(app: "App", o: Origin) -> bool:
    """这次请求能不能免登录（login、/v1/health 的 auto_login、灵感站点共用一条）：[auth] auto_login 开着，并且
    ① 带着本机命令行口令（core.json，同用户可读，浏览器读不到）回环直连来的，或 ② 本机 Web 控制台自己发出去的页面（同源）。
    「对端是回环就放行」这条不再成立：回环上的任何进程（本机另一份脚本、被投毒的依赖、浏览器里的另一个页面）都能伪造它，
    实测 6 个 node_id 全部拿到令牌、无限铸 device_secret。还没有主人的那台 Core 同样只认 ① / ②：
    同一张 Wi-Fi 上的人先发一次 POST /v1/auth/login 就能抢成主人，首台设备必须走一次性加入链接（Noise）或设备凭据。
    独立本机核（core_id 是 mac-solo / win-solo / linux-solo）一直只有 ①：auto_login 恒为 true 且监听私网地址，
    本来就没有 ② 可依赖；它的本机壳 / 命令行读 core.json 那一枚口令，走的还是同一条路。"""
    if not app.cfg.auto_login:
        return False
    if o.local_cli_ok and o.this_machine():
        return True
    if same_origin_page(o):
        return True
    if o.loopback and not o.relayed and not o.public():
        page = (o.page or "").strip().lower()
        scheme, _, rest = page.partition("://")
        if scheme in SHELL_SCHEMES and _shell_page_ok(o, scheme, rest):
            return True  # 我们自己发出去的壳内包页（app://<白名单 host> / file://）连本机 Core：仍是本机客户端
    return False


# ---------- 凭据 ----------
@dataclass
class _UrlTicket:
    app_id: int
    node_id: str
    who: dict
    token_hash: str
    path: str
    expires: float
    # 一张票允许换几次身份：<video>/<audio> 的 Range 请求、同一页里重复出现的同一张图都会对同一路径发多次请求，
    # 一次一用会把它们全打断。60 秒 TTL 内最多 8 次，够一轮播放/重试，又远小于「长期令牌」的暴露面。
    uses: int = 0


# 只能把地址交给浏览器 / 原生的那几种场景（<img src>、<a download>、壳的 file.open）在地址里带不了 Authorization 头：
# 以前的做法是往查询串塞登录令牌（B8：会进历史、日志、Referer）。改成一次性 URL 票据：?ticket=… 只活 60 秒、
# 只能换一次、绑签发它的那台设备与那条路径；令牌本身永不出现在地址里。
URL_TICKET_TTL_S = 60.0
_URL_TICKETS: dict[str, _UrlTicket] = {}
_URL_TICKETS_MAX = 64  # 一台设备手里最多几张没用掉的票据（同 bulk 票据的口径）
URL_TICKET_MAX_USES = 8  # 一张票 60s 内最多换几次身份（Range 播放 / 重复资源），到量即废


def issue_url_ticket(app: "App", who: dict | None, token_hash: str, path: str, *, clock=time.monotonic) -> dict:
    """给一次「地址里带不了头」的读取签一张票：{ticket, expires_in}。只有用户自己登录的设备能要；
    票绑这台设备（node_id）和这条路径（整条路径或其下级），改路径换设备都拒。"""
    require(who, "owner_device", msg="只有已登录的设备能要一次性地址")
    node_id = str((who or {}).get("node_id") or "")
    # 绑定的是**路径**，不是带查询串的整条地址：请求侧的匹配用的是 req.path（没有 query），
    # 带 ?inline=1&v=… 签出来的票永远对不上（B8 真机 401 的根因）。
    p = urlsplit(str(path or "")).path
    if not node_id or not token_hash or not p.startswith("/") or (who or {}).get("platform") == "core":
        raise RpcError("forbidden", "这个登录不能要一次性地址")
    t = clock()
    for k in [k for k, v in _URL_TICKETS.items() if v.expires <= t]:
        _URL_TICKETS.pop(k, None)
    mine = sorted((k for k, v in _URL_TICKETS.items() if v.app_id == id(app) and v.node_id == node_id), key=lambda k: _URL_TICKETS[k].expires)
    for k in mine[:max(0, len(mine) - _URL_TICKETS_MAX + 1)]:  # 挤掉最旧的：票只在 60 秒里有用，不需要留历史
        _URL_TICKETS.pop(k, None)
    ticket = secrets.token_urlsafe(24)
    _URL_TICKETS[ticket] = _UrlTicket(id(app), node_id, dict(who or {}), token_hash, p, t + URL_TICKET_TTL_S)
    return {"ticket": ticket, "expires_in": int(URL_TICKET_TTL_S)}


def redeem_url_ticket(app: "App", ticket: Any, path: str, *, clock=time.monotonic) -> tuple[dict, str]:
    """?ticket=… 换身份：存在、没过期、没超过可用次数、路径对得上、签发它的令牌还有效、设备没被移除。
    返回 (who, 令牌哈希)；不满足抛 AuthError(unauthorized / device_removed)。
    一张票在 60 秒内最多换 URL_TICKET_MAX_USES 次（Range 播放要多次请求）；每用一次计数，到量即删。"""
    rec = _URL_TICKETS.get(ticket) if isinstance(ticket, str) else None
    if rec is None or rec.app_id != id(app) or rec.expires <= clock():
        if isinstance(ticket, str):
            _URL_TICKETS.pop(ticket, None)
        raise AuthError("unauthorized", "这个一次性地址无效或已过期")
    rec.uses += 1
    if rec.uses >= URL_TICKET_MAX_USES:
        _URL_TICKETS.pop(ticket, None)
    want = rec.path.rstrip("/")
    if want and not (path == rec.path or path == want or path.startswith(want + "/")):
        raise AuthError("unauthorized", "这张一次性票据不是给这个地址的")
    row = app.db.one("SELECT revoked, expires_at FROM auth_tokens WHERE token_hash=? AND kind='access'", (rec.token_hash,))
    if not row or row["revoked"] or float(row["expires_at"] or 0) <= time.time():
        raise AuthError("unauthorized", "登录已失效，请重新登录")
    d = app.auth.device(rec.node_id)
    if d and d["removed_at"]:
        raise AuthError("device_removed", "这台设备已被移除")
    return rec.who, rec.token_hash


def bearer(req: Any, app: "App", cookie: str | None = None) -> dict:
    """HTTP 取并验登录令牌：Authorization: Bearer > ?access_token=（老端还在用，B8 起新端不再产生）> cookie >
    ?ticket=（一次性 URL 票据，给地址里带不了 Authorization 头的 <img src> / <a download> / 壳 file.open 用）。
    Familiar 身份的令牌只许访问附件和产物。"""
    h = req.headers.get("Authorization", "")
    tok = h[7:] if h.lower().startswith("bearer ") else req.query.get("access_token", "") or (req.cookies.get(cookie, "") if cookie else "")
    if not tok and req.query.get("ticket"):
        who, _ = redeem_url_ticket(app, req.query.get("ticket"), req.path)
        if who.get("platform") == "core" and not _CORE_HTTP_PATHS.fullmatch(req.path):
            raise AuthError("unauthorized", "Familiar 凭据仅允许访问附件和产物")
        return who
    who = app.auth.check_access(tok)
    if who.get("platform") == "core" and not _CORE_HTTP_PATHS.fullmatch(req.path):
        raise AuthError("unauthorized", "Familiar 凭据仅允许访问附件和产物")
    return who


# hello 里能带哪些凭据字段；取值就是 authenticate 的 kind（core_auth 要对象形状，单独判）
HELLO_CREDENTIALS = ("core_auth", "claim", "pairing_token", "refresh_token", "device_secret")
_CREDENTIAL_KINDS = {"claim": "claim", "pairing_token": "pairing", "refresh_token": "refresh", "device_secret": "device_secret"}


def parse_hello_credential(hello: dict) -> str:
    """hello 里的凭据只在这里分派一次，返回 core / claim / pairing / refresh / device_secret / token（token = 普通登录令牌，没带别的凭据）。
    显式给出的凭据必须形状正确：claim、pairing_token、refresh_token、device_secret 是空串、null、整数都拒绝，不转换成另一种登录方式；同时给出两种凭据
    （含带了 access_token 又带 claim / 加入码 / 刷新令牌 / 设备凭据）也拒绝歧义。只判断形状，不查库、不消费、不 str(...) 把坏形状变成有效字符串。"""
    given = [name for name in HELLO_CREDENTIALS if name in hello]
    if len(given) > 1:
        raise AuthError("unauthorized", "hello 只能带一种凭据")
    if not given:
        return "token"
    field = given[0]
    value = hello[field]
    if hello.get("access_token"):
        raise AuthError("unauthorized", "hello 只能带一种凭据")
    if field == "core_auth":
        if not isinstance(value, dict):
            raise AuthError("unauthorized", "core_auth 必须是对象")
        return "core"
    if not isinstance(value, str) or not value:
        raise AuthError("unauthorized", f"{field} 无效、已过期或已用过")
    return _CREDENTIAL_KINDS[field]


def authenticate(app: "App", hello: dict, origin: Origin, noise_pub: bytes | None, kind: str) -> tuple[dict, dict, dict]:
    """握手凭据按 parse_hello_credential 选中的那一种走，没有兜底分支。返回 (who, core_hello, claim_auth)：
    core_hello 是 Familiar 身份握手要回给对端的字段，claim_auth 是 claim / 加入码 / 刷新令牌 / 设备凭据换到的登录结果（随 hello_ok.auth 回给端）。
    调用方必须先 trust.admit 再调这里：本函数会消费一次性凭据、会旋转刷新令牌。不认的凭据抛 AuthError。"""
    core_hello: dict = {}
    claim_auth: dict = {}
    if kind == "token":
        app.auth.check_bound(hello.get("bound"))  # 设备加入的不是这台：不看令牌，直接说清楚（claim / 加入链接是用户明确要加入，不拦）
        who = app.auth.check_access(str(hello.get("access_token") or ""))
        if who.get("platform") == "core":
            from ..hybrid.identity import b64

            if noise_pub is None or who.get("noise_pub") != b64(noise_pub):
                raise AuthError("unauthorized", "Familiar 凭据与握手公钥不匹配")
    elif kind == "core":
        if noise_pub is None:
            raise AuthError("unauthorized", "Familiar 身份只允许通过 Noise 握手")
        who, core_hello = app.hybrid.identity.accept(hello["core_auth"], noise_pub)
    elif kind == "claim":
        # 一次性 owner claim（新机器首次登录）：只认 Noise 连接本身（noise_pub 来自握手），不看任何头
        if noise_pub is None:
            raise AuthError("unauthorized", "claim 只能通过 Noise 通道使用")
        claim_auth = app.auth.redeem_claim(hello["claim"], str(hello.get("node_id") or ""), str(hello.get("platform") or ""),
                                          str(hello.get("display_name") or ""), str(hello.get("device_family") or ""), route=origin.route)
        who = app.auth.check_access(claim_auth["access_token"])
    elif kind == "pairing":
        if noise_pub is None:
            raise AuthError("unauthorized", "加入码只能通过 Noise 通道使用")
        claim_auth = app.auth.redeem_pairing(hello["pairing_token"], str(hello.get("node_id") or ""),
                                             str(hello.get("platform") or ""), str(hello.get("display_name") or ""),
                                             str(hello.get("device_family") or ""), route=origin.route)
        who = app.auth.check_access(claim_auth["access_token"])
    elif kind == "refresh":
        # 长期在外面（中继 / 公网）过期了用刷新令牌换一对新令牌：和 claim 一样只认 Noise 连接本身，明文 WS 不认这条凭据
        if noise_pub is None:
            raise AuthError("unauthorized", "refresh_token 只能通过 Noise 通道使用")
        claim_auth = app.auth.refresh(hello["refresh_token"], str(hello.get("node_id") or ""), bound=str(hello.get("bound") or ""),
                                      remote=not origin.this_machine())
        who = app.auth.check_access(claim_auth["access_token"])
    elif kind == "device_secret":
        # 刷新令牌也过期（或上次旋转的回包丢在路上）时的最后一条路：设备凭据换新令牌，node_id 以凭据里记的为准
        if noise_pub is None:
            raise AuthError("unauthorized", "设备凭据只能通过 Noise 通道使用")
        claim_auth = app.auth.redeem_device_secret(hello["device_secret"], str(hello.get("node_id") or ""), str(hello.get("platform") or ""),
                                                   str(hello.get("display_name") or ""), str(hello.get("device_family") or ""),
                                                   local=origin.this_machine(), route=origin.route, bound=str(hello.get("bound") or ""))
        who = app.auth.check_access(claim_auth["access_token"])
    else:  # 没有的分支：编程错误，不做任何默认登录
        raise ValueError(f"没有这种握手指凭据 {kind!r}")
    return who, core_hello, claim_auth


# ---------- 传输连接的票据（X41）----------
# 没有 https 入口时大文件走第二条加密连接：端在聊天连接上调 bulk.ticket 取一张票，新连接的 hello 带 mode:"bulk" + ticket + node_id。
# 票据只在内存里：绑定签发时的登录身份（令牌）和设备；有效期、一次性、换设备都拒；签发后令牌被吊销或设备被移除也拒。
@dataclass
class _Ticket:
    app_id: int
    node_id: str
    who: dict
    token_hash: str
    expires: float


_TICKETS: dict[str, _Ticket] = {}


def _sweep_tickets(t: float) -> None:
    for k in [k for k, v in _TICKETS.items() if v.expires <= t]:
        _TICKETS.pop(k, None)


def issue_ticket(app: "App", who: dict | None, token_hash: str, *, clock=time.monotonic) -> dict:
    """给这条聊天连接的设备签一张传输连接票据：{ticket, expires_in}。只有用户自己登录的设备能要；Familiar 互联的对端（platform=core）不开传输连接。"""
    require(who, "owner_device", msg="只有已登录的设备能开传输连接")
    node_id = str((who or {}).get("node_id") or "")
    if not node_id or not token_hash or (who or {}).get("platform") == "core":
        raise RpcError("forbidden", "这个登录不能开传输连接")
    cfg, t = limits.bulk(), clock()
    _sweep_tickets(t)
    mine = sorted((k for k, v in _TICKETS.items() if v.app_id == id(app) and v.node_id == node_id), key=lambda k: _TICKETS[k].expires)
    for k in mine[:max(0, len(mine) - cfg.tickets_max + 1)]:  # 一台设备手里的没用票据不超过 tickets_max：挤掉最旧的
        _TICKETS.pop(k, None)
    ticket = secrets.token_urlsafe(24)
    _TICKETS[ticket] = _Ticket(id(app), node_id, dict(who or {}), token_hash, t + cfg.ticket_ttl_s)
    return {"ticket": ticket, "expires_in": int(cfg.ticket_ttl_s)}


def redeem_ticket(app: "App", hello: dict, *, clock=time.monotonic) -> tuple[dict, str]:
    """传输连接的 hello 换身份：票据存在、没过期、第一次用（用掉就删，查不查得过都删）、hello.node_id 是签发的那台设备、
    签发用的令牌还有效、设备没被移除。返回 (who, 令牌哈希)；不满足抛 AuthError(unauthorized / device_removed)。"""
    ticket = hello.get("ticket")
    rec = _TICKETS.pop(ticket, None) if isinstance(ticket, str) else None
    if rec is None or rec.app_id != id(app) or rec.expires <= clock():
        raise AuthError("unauthorized", "传输连接的票据无效或已过期")
    if str(hello.get("node_id") or "") != rec.node_id:
        raise AuthError("unauthorized", "票据不是这台设备的")
    row = app.db.one("SELECT revoked FROM auth_tokens WHERE token_hash=? AND kind='access'", (rec.token_hash,))
    if not row or row["revoked"]:
        raise AuthError("unauthorized", "登录已失效，请重新登录")
    d = app.auth.device(rec.node_id)
    if d and d["removed_at"]:
        raise AuthError("device_removed", "这台设备已被移除")
    return rec.who, rec.token_hash


# ---------- 身份 ----------
def _owner_device(who: dict | None) -> bool:
    """用户自己登录的设备：平台在名单里、不是内部登录、节点不在内部节点名单里。who 为 None 是进程内调用（命令行、工具层），放行。"""
    if who is None:
        return True
    return who.get("platform") in PLATFORMS and not who.get("internal") and who.get("node_id") not in INTERNAL_NODES


def _local_ops(who: dict | None, origin: Origin | None) -> bool:
    """运维 / 调试入口：内部登录（联调脚本，不是设备）且连接来自本机回环。云端浏览器接管页不是从本机回环来的。"""
    if who is None:
        return True
    internal = bool(who.get("internal")) or who.get("node_id") in INTERNAL_NODES
    return internal and who.get("platform") in PLATFORMS and origin is not None and origin.this_machine()


def allows(who: dict | None, *caps: str, origin: Origin | None = None, page_ok: bool = True) -> bool:
    """这些能力全都满足才是 True。who 是连接的身份（conn.who），None 是进程内调用；origin 是连接 / 请求的来源。
    owner_device 用户自己登录的设备；this_machine 本机进程直接发来的（page_ok=False 时还要求不带来源网页）；core_peer 另一台 Familiar（混合模式对端）；
    owner_device_or_local_ops 用户自己登录的设备，或本机回环的内部登录（只有 approval.decide 用）；
    mac_device Mac 设备的登录且不是从公网入口进来的（desktop.* 桌面运行设置用）。"""
    for c in caps:
        if c == "owner_device":
            ok = _owner_device(who)
        elif c == "owner_device_or_local_ops":
            ok = _owner_device(who) or _local_ops(who, origin)
        elif c == "this_machine":
            ok = origin is not None and origin.this_machine() and (page_ok or origin.page is None)
        elif c == "mac_device":
            # 平台必须是服务端设备表持久化绑定的（Auth.check_access 现读设备行并标 platform_verified）；
            # 不认客户端自报的 platform=macos。缺 platform_verified 的进程内 / 既有身份按原行为放行。
            ok = (who is not None and who.get("platform") == "macos"
                  and who.get("platform_verified", True) is True
                  and not (origin is not None and origin.public()))
        elif c == "core_peer":
            ok = who is not None and who.get("platform") == "core"
        else:
            raise ValueError(f"没有这个能力 {c!r}，取 {CAPS}")
        if not ok:
            return False
    return True


def require(who: dict | None, *caps: str, origin: Origin | None = None, page_ok: bool = True, msg: str = "这个登录不能做这件事") -> None:
    """allows 的抛错版：不满足抛 RpcError("forbidden", msg)。"""
    if not allows(who, *caps, origin=origin, page_ok=page_ok):
        raise RpcError("forbidden", msg)


def require_owner(conn: Any, msg: str = "只有你自己登录的设备能做这件事") -> None:
    """接口处理函数里一行校验：conn 不是本人设备（内部登录、VNC 查看器、混合模式对端）抛 forbidden；进程内调用（conn 为 None）放行。"""
    require(who_of(conn), "owner_device", msg=msg)


def require_workspace_write(app: "App", conn: Any, msg: str = "这个成员是只读的，不能往共享工作区里写") -> None:
    """平面 B 只读成员的写闸（产物改名 / 删除 / 分享这类**没有项目维度**的写；WP-02）。

    `guard()` 那一条走的是 `RPC_ACTION → 动作 → 档位`，表里登记过的项目级方法本来就判得对；
    产物面（`entry/artifacts_rpc.py`）不进 group 域的 `translated()`，那些处理函数只做 `require_owner`，
    所以在这里补同一条判定：平面 A 放行、访客 `fence_denied`、只读成员 `role_insufficient`（都是 403）。
    进程内调用（conn 为 None）没有成员平面，按平面 A 放行。
    """
    from ..group_core.errors import GroupError
    from .principal import principal_of_connection, require_workspace_write as _check

    try:
        _check(principal_of_connection(app, conn), what="往共享工作区里写")
    except GroupError as e:
        raise RpcError(e.code or "role_insufficient", e.detail or msg) from None


def who_of(conn: Any) -> dict | None:
    """接口处理函数里的 conn → who；进程内调用（conn 为 None）得 None。"""
    return None if conn is None else (getattr(conn, "who", None) or {})


def subject_of(conn: Any) -> str:
    """这条连接已认证的自身节点（登录令牌 / Familiar 身份握手的结果）；进程内调用（conn=None）为空串。"""
    who = getattr(conn, "who", None)
    return "" if who is None else str((who or {}).get("node_id") or "")


def subject_nodes(conn: Any) -> set[str]:
    """授权判断用的节点集合：有认证主体时只有它一个。conn.node_ids 只是运行态记录（这条连接登记了谁的发送能力、好在下线时清理），
    报文不能往里加身份，所以它不参与「能不能代表某台设备」的判断。
    没有 who 这一层的连接替身（进程内构造、测试夹具）沿用它的 node_ids——真实连接一定带 who（gateway_conn.Conn），走过来的一定是主体。"""
    if conn is None:
        return set()
    nid = subject_of(conn)
    if nid:
        return {nid}
    # 没有认证主体（进程内构造 / 测试替身 / 握手未完成）：沿用运行态记录；真实连接的主体由 who 给出
    return set(getattr(conn, "node_ids", ()) or ())
