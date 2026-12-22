# 联网方式（proto/CONTRACT.md「联网方式」）。
# public（局域网 + 公网入口，默认）/ lan（只局域网：公网入口进来的请求一律 403 lan_only；名册照样完整）。存 kv network.mode。
# 6 位跨设备登录确认（login_request / login_poll / login_requests.*）、口令连错计数与全局收紧（guard / release_guard）在本轮已物理删除：
# 新设备只有一条路——加入链接（Noise）或设备凭据（/v1/auth/device）。
# 用法：app.access.mode()；app.access.set_mode("lan")；app.access.public_urls()；app.access.open_base(allow_lan=True)；app.access.noise_urls()
from __future__ import annotations

from typing import TYPE_CHECKING

from .auth import AuthError, plain_public

if TYPE_CHECKING:
    from ..app import App

MODES = ("public", "lan")


class Access:
    def __init__(self, app: "App", db, cfg, bus):
        self.app, self.db, self.cfg, self.bus = app, db, cfg, bus

    # ---------- 联网方式 ----------
    def mode(self) -> str:
        m = self.db.kv_get("network.mode") or "public"
        return m if m in MODES else "public"

    def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            raise AuthError("bad_request", f"mode 取 {MODES}")
        self.db.kv_set("network.mode", mode)

    def public_urls(self) -> list[str]:
        """能直接发 HTTP 的公网入口（https）。分享链接、产物外链、名册都用它；不含公网明文入口。"""
        return [u for u in self.cfg.internet_url.split(",") if u and not plain_public(u)]

    def open_base(self, prefer_public: bool = False, allow_lan: bool = False) -> str:
        """给手机和外人打开的地址前缀（产物链接、托管网页、灵感分享）统一在这里选，都没有回空串。
        prefer_public（托管网页、或请求本身从公网入口连进来）且允许公网时先用公网 https 入口，离开家里网络也能开；
        否则用名册第一个能用浏览器打开的地址。「只局域网」时跳过公网入口（进来会被拒）；中继只走 Noise、回环地址（kind=local）
        在别人的设备上只会连到它自己那台机器，两者浏览器都打不开，始终不给——只剩这两类时按契约回空串，由下游各自回退。
        allow_lan：局域网 / tailnet 地址（kind=lan / tailscale，lan_auto 探测到的内网地址也在内）默认**不给**：
        这些地址只在同一张 Wi-Fi / 同一个 tailnet 里通，拼进分享链接、发出去给别人就是 10.0.2.15 这种打不开的地址。
        只有「给本机手机直接打开」的调用点（项目与网页列表的 open_url、手机自己看自己这台机器）才显式传 True。"""
        lan_only = self.mode() == "lan"
        if prefer_public and not lan_only:
            pub = self.public_urls()
            if pub:
                return pub[0].rstrip("/")
        for r in self.app.auth.roster():
            kind = r.get("kind")
            if kind in ("relay", "local") or (lan_only and kind == "public"):
                continue
            if not allow_lan and kind in ("lan", "tailscale"):
                continue
            return r["url"].rstrip("/")
        return ""

    def noise_urls(self) -> list[str]:
        """公网明文入口（http://公网IP:端口，没有备案域名的国内入口）：只跑 Noise，名册只给会这样处理的端（auth.roster）。"""
        return [u for u in self.cfg.internet_url.split(",") if u and plain_public(u)]
