# 模型请求的出口代理：Core 跑在国内服务器上时，海外服务商（OpenAI / Anthropic / Gemini …）直连不通，走一个出口代理（HTTP 或 SOCKS5）。
# 配置：config.toml [llm] egress_proxy = "socks5h://127.0.0.1:18830"（部署时由组配置 HA_EGRESS_PROXY / HA_EGRESS_PROXY_<node> 写入），
#       [llm] egress_direct = ["example.com"] 追加直连的域名后缀；每个 provider 可写 proxy = "direct" | "egress" | "<代理 URL>"，空 = 自动。
# 自动：本机 / 内网 / tailnet 地址、国内服务商（DeepSeek、百炼、Kimi …）和 .cn 域名直连，其余走 egress_proxy；没配 egress_proxy 就全部直连（同旧版）。
# 用法：proxy_for(cfg, prov) -> 代理 URL 或 None（None = 直连）；直连前的地址校验与钉住交接见 check_direct()。
from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from ..conf.config import Config, Provider

DIRECT = "direct"
EGRESS = "egress"
SCHEMES = ("http://", "https://", "socks5://", "socks5h://")
# 国内可直连的服务商（域名后缀）；用户可用 [llm] egress_direct 追加
DOMESTIC = ("deepseek.com", "aliyuncs.com", "aliyun.com", "moonshot.cn", "bigmodel.cn", "volces.com", "volcengine.com", "baidubce.com",
            "siliconflow.cn", "minimax.chat", "minimaxi.com", "stepfun.com", "lingyiwanwu.com", "tencentcloudapi.com", "hunyuan.cloud.tencent.com",
            "xfyun.cn", "sensenova.cn", "baichuan-ai.com", "modelscope.cn")


def check_proxy(v: str, where: str) -> str:
    """配置值校验：空、direct、egress 或 http(s)/socks5(h) URL。写错直接报错，不静默直连。"""
    v = (v or "").strip()
    if v in ("", DIRECT, EGRESS) or (v.startswith(SCHEMES) and len(v) > len(v.split("://", 1)[0]) + 3):
        return v
    raise ValueError(f"{where} 只能是 direct、egress 或 http:// / https:// / socks5:// / socks5h:// 开头的代理地址，收到 {v!r}")


def host_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def is_local(host: str) -> bool:
    """本机、内网、tailnet、.local / .lan 等不出国境的地址（统一判断 runtime.netpolicy.is_public）。"""
    from ..runtime import netpolicy

    return not netpolicy.is_public(host)


def is_direct_host(host: str, extra: list[str] | tuple[str, ...] = ()) -> bool:
    if is_local(host) or host.endswith(".cn"):
        return True
    for suf in (*DOMESTIC, *extra):
        suf = suf.lower().strip().lstrip(".")
        if suf and (host == suf or host.endswith("." + suf)):
            return True
    return False


async def check_direct(host: str, extra: "list[str] | tuple[str, ...]" = (), *, resolver=None, timeout: float = 3.0) -> tuple[bool, str, list[str]]:
    """直连判定 + 解析校验（C5-09 的策略层）：名字命中国内直连名单 / 本机内网 / .cn 也要先解析一遍，解析结果必须全是公网地址；
    返回的地址交给连接层**钉住**再去连，这样「判定时的地址」和「实际连的地址」是同一组（不再有第二次解析的窗口）。
    解析不出来 / 空集 / 无效地址一律不放行（netpolicy 默认 fail-closed）。"""
    from ..runtime import netpolicy

    name = (host or "").lower().rstrip(".")
    if not name:
        return False, "没有主机名", []
    ok, why, addrs = await netpolicy.resolve_public(name, resolver=resolver, timeout=timeout)
    if not ok:
        return False, why, []
    if not is_direct_host(name, extra):
        return False, f"{name} 不在直连名单里", addrs
    return True, "", addrs


def proxy_for(cfg: "Config", prov: "Provider") -> str | None:
    """这个 provider 的请求走哪个代理；None = 直连。"""
    mode = (getattr(prov, "proxy", "") or "").strip()
    if mode == DIRECT:
        return None
    if mode.startswith(SCHEMES):
        return mode
    glob = (cfg.egress_proxy or "").strip() or None
    if mode == EGRESS or glob is None:
        return glob
    return None if is_direct_host(host_of(prov.base_url), cfg.egress_direct) else glob


def redact(url: str | None) -> str:
    """日志 / 界面里显示代理地址时去掉账号密码。"""
    if not url:
        return ""
    p = urlsplit(url)
    if p.username or p.password:
        return f"{p.scheme}://…@{p.hostname}{':' + str(p.port) if p.port else ''}"
    return url
