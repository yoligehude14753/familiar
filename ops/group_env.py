# 干什么：给 ops/check_*.py 这类本机跑的检查脚本读服务器组配置（ops/secrets/ha_group.env，KEY=VALUE，和 ops/ha_env.sh 读的是同一个文件）。
# 怎么用：from group_env import env; env("HA_LAN_URL")；同名环境变量优先；文件路径可用 PAM_HA_GROUP 换。字段见 ops/ha_group.env.example
# 需要：标准库；只解析 KEY=VALUE（引号去掉），不展开 ${}，不执行 shell。
from __future__ import annotations

import os
import re
import shlex
from pathlib import Path

_FILE = Path(os.environ.get("PAM_HA_GROUP") or Path(__file__).resolve().parent / "secrets" / "ha_group.env")


def _load() -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        lines = _FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        m = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$", line)
        if not m:
            continue
        try:
            parts = shlex.split(m.group(2), comments=True)
        except ValueError:
            continue
        out[m.group(1)] = " ".join(parts)
    return out


_VALUES = _load()


def env(key: str, default: str = "") -> str:
    return os.environ.get(key) or _VALUES.get(key) or default


def need(key: str) -> str:
    v = env(key)
    if not v:
        raise SystemExit(f"缺 {key}：写进 {_FILE}（见 ops/ha_group.env.example）或设同名环境变量")
    return v


def admin_host() -> str:
    """清理测试数据用的 ssh 别名：HA_ADMIN_HOST，默认 HA_SERVERS 里优先级最高的那台。"""
    first = env("HA_SERVERS").split()[:1]
    return env("HA_ADMIN_HOST") or (first[0].split(":", 1)[-1] if first else "") or need("HA_ADMIN_HOST")


CF_EDGE_IP = "162.159.152.4"  # Cloudflare 任播地址之一（不是谁的个人地址）；本机走 fake-ip 代理时把 CF 域名钉到它；HA_CF_EDGE_IP 可换


def public_paths() -> list[tuple[str, str, str]]:
    """(名字, 基地址, 钉的 IP) 列表：HA_PUBLIC_URLS 里每个入口 + 中继（HA_RELAY_URL/h/{host}）。"""
    cf_ip, out = env("HA_CF_EDGE_IP", CF_EDGE_IP), []
    for u in env("HA_PUBLIC_URLS").split():
        host = u.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0]
        if host == env("HA_CF_HOSTNAME"):
            out.append(("cloudflare", u, cf_ip))
        elif host == env("HA_EDGE_SITE"):
            out.append(("edge1", u, env("HA_EDGE_HOST")))
        else:
            out.append((host, u, ""))
    if env("HA_RELAY_URL"):
        out.append(("relay", env("HA_RELAY_URL").rstrip("/") + "/h/{host}", cf_ip))
    return out
