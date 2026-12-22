# 共享算力中继地址（分享方 compute_share/ 与兑换方 share_receive.py 共用；proto/CONTRACT.md「共享算力 v1」中继地址）。
# 地址在 <数据目录>/familiar.env 的 PAM_SHARE_RELAY_URL（配置表 docs/config-table.md），只有这一个来源：写了就用，空格分隔可写多个（备用节点，分享方连不上换下一个；兑换方只用第一个）。
# 没写这一行就是配置表里的默认值（官方分享通道）：分享方和兑换方都默认用它，不用先「采用」、也没有确认框；写成空 = 明确不用通道（兑换回 no_relay）。
# 设置 › 模型 › 共享算力 里填地址 = 改这一行（RPC share.relay.set）；「恢复默认」= 删掉这一行。
# 用法：share_relay.relays(app) / share_relay.current(app)；RPC 见 routes（share.relay.get / share.relay.set）。
from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from ..conf import config_table, familiar_env
from ..base.rpc_base import Route

if TYPE_CHECKING:
    from ..app import App

KEY = "PAM_SHARE_RELAY_URL"  # familiar.env 里的变量名
MAX_LEN = 1000
NAME_ZH, NAME_EN = "默认通道", "Default channel"  # 内置通道的显示名：没有「官方云」，叫「默认通道」，地址任何人都能换（backlog U-06）


def default_url() -> str:
    """配置表里的内置默认通道（没写这一行时分享方和兑换方都用它）。"""
    return config_table.default(KEY).split()[0].rstrip("/")


def _split(v: str) -> list[str]:
    return [u.rstrip("/") for u in str(v or "").split() if u.rstrip("/")]


def explicit(app: "App") -> list[str]:
    """familiar.env 里写了的地址（没写 / 写成空 = 空列表）。"""
    return _split(familiar_env.explicit(KEY, app.cfg.data_dir) or "")


def relays(app: "App") -> list[str]:
    """现在用的通道：文件里写了就是它（写成空 = 明确不用，空列表）；没写这一行就是配置表默认的分享通道。"""
    return _split(familiar_env.get(KEY, app.cfg.data_dir))


def current(app: "App") -> str:
    v = relays(app)
    return v[0] if v else ""


def check(url: str) -> str:
    """校验并规范化用户填的地址（可空格分隔多个）；空 = 清除。不合法抛 ValueError。"""
    from . import model_sources  # 函数内导入：model_sources → share_receive → share_relay 成环，单独 import share_receive 会半初始化失败

    parts = _split(url)
    if len(" ".join(parts)) > MAX_LEN:
        raise ValueError("通道地址太长")
    for u in parts:
        s = urlsplit(u)
        # 两类错分开说：用户把算力链接（…/s#FAMILIAR-…）粘进这个框时，说的是「不带 ? 或 #」，
        # 而不是让用户以为协议写错了（bad_request 的原话只进日志，端上按码给文案，这里仍要把原因写准）
        if s.scheme not in ("https", "http") or not s.netloc:
            raise ValueError(f"通道地址要以 https:// 开头：{u}")
        if s.query or s.fragment:
            raise ValueError(f"通道地址不能带 ? 或 #：{u}")
        if s.scheme == "http" and model_sources.is_paid(u):  # 兑换口令、会话凭据都走这条通道：公网地址（判断同 model_sources.is_paid，统一走 runtime.netpolicy）只收 https（本机 / 局域网 / tailnet 的 http 照旧可用）
            raise ValueError(f"通道地址要以 https:// 开头：{u}")
    return " ".join(parts)


def view(app: "App") -> dict:
    lst, written = relays(app), familiar_env.explicit(KEY, app.cfg.data_dir)
    rec = {"url": default_url(), "name": NAME_EN if app.cfg.language.startswith("en") else NAME_ZH}
    disabled = written is not None and not lst  # 文件里写成空 = 明确不用通道（兑换回 no_relay）
    return {"current": lst[0] if lst else "", "relays": lst, "source": "default" if written is None else "file", "user": " ".join(explicit(app)), "recommended": rec, "disabled": disabled}


def set_user(app: "App", url: str) -> dict:
    familiar_env.update(app.cfg.data_dir, {KEY: check(url) or None})
    app.bus.emit("models.updated", {"share_relay": True})  # 设置 › 模型 的「共享算力」入口和兑换页跟着变
    app.bus.emit("share.updated", {})  # 分享方页的「分享服务」状态
    return view(app)


def routes(app) -> "list[Route]":
    from ..base.rpc_base import RpcError

    async def get(p, conn):
        return view(app)

    async def set_(p, conn):
        url = p.get("url")
        if url is None or not isinstance(url, str):
            raise RpcError("bad_request", "url 必须是字符串（空字符串 = 清除）")
        try:
            return set_user(app, url)
        except ValueError as e:
            raise RpcError("bad_request", str(e)) from None

    return [
        Route("share.relay.get", get, owner="U23-compute-share", kind="read"),
        Route("share.relay.set", set_, owner="U23-compute-share", kind="write")]
