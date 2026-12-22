# 「这台机器的模型同时能处理几个请求」一个数推出三件事（pam-muse-ref CONCURRENCY.md，用户 11-12 定）：
#   模型门名额 N（其中闲时档最多 max(1, N−1)，pam.model_gate）；后台同时几件事 runs.background = max(3, N+1)；
#   分给朋友合计 share_host = N≥2 时 N // 2，N = 1 时不分（0）。N 取「这台机器的模型」= 聊天链里第一个自己的后端（本机 / 局域网 / 自己的服务器）。
# 运行时覆盖文件（~/.pam/design/policies/runs.toml）里写了 runs.background / runs.share_host 的照写的（高级覆盖）；
# 没有自己的后端（只用朋友分享、付费云端）时不推，照 runs.toml 的默认。能开几个目标不设上限，同时推进几个由这几个数和排队决定。
# 用法：concurrency.attach(app)（App 建好 model_sources 时）；concurrency.background()；concurrency.friends(app)
from __future__ import annotations

import weakref
from typing import TYPE_CHECKING, Any

from ..base import design

if TYPE_CHECKING:
    from ..app import App

_app: "weakref.ref[App] | None" = None


def attach(app: "App") -> None:
    global _app
    _app = weakref.ref(app)


def current() -> "App | None":
    return _app() if _app is not None else None


def main_backend(app: "App | None") -> Any:
    """这台机器的模型：聊天按顺序会用到的第一个自己的后端；没有返回 None。"""
    if app is None or getattr(app, "cfg", None) is None:
        return None
    from .model_gate import kind_of

    cfg = app.cfg
    try:
        chain = cfg.chain_for("chat") if cfg.sources else [cfg.model_for("chat")]
    except Exception:  # noqa: BLE001  配置还没齐（测试里的半个 App）：不推
        return None
    for m in chain:
        for p in cfg.providers_for(m):
            if kind_of(p) == "own":
                return p
    return None


def n_of(app: "App | None") -> int | None:
    """这台机器的模型设定的 N（不是降档后的）；没有自己的后端为 None。"""
    p = main_backend(app)
    if p is None:
        return None
    from .model_gate import capacity_of

    return capacity_of(p)


def background(app: "App | None" = None) -> int | None:
    """后台同时几件事：覆盖文件写了 runs.background 或没有自己的后端时 None（照 runs.toml）；否则 max(3, N+1)。"""
    if design.overridden("runs", "runs.background"):
        return None
    n = n_of(app if app is not None else current())
    return None if n is None else max(3, n + 1)


OVERRIDE_REL = "policies/runs.toml"
OVERRIDE_HEADER = "# 本文件由设置页写入（设置 › 模型「我在后台同时做几件事」「最多分给朋友几个」）；手调的键会保留，注释不保留。\n"


def set_override(changes: dict[str, int | None]) -> None:
    """设置页把 runs.background / runs.share_host 单独定成给的数（None = 删掉这个键、改回跟着 N），一次写完。
    写法同 proactive_settings.update：先备份成 .bak（只留一份）→ 读出 → 只改这个键 → 写临时文件再 rename；文件里其它手调的键保留。"""
    import shutil
    import tomllib

    dd = design.design_dir()
    if dd is None:
        raise ValueError("没有配置 design 目录，设置写不进去 / no design directory configured")
    p = dd / OVERRIDE_REL
    cur: dict = {}
    if p.exists():
        shutil.copyfile(p, p.with_name(p.name + ".bak"))
        cur = tomllib.loads(p.read_text(encoding="utf-8"))
    for key, value in changes.items():
        table, name = key.split(".", 1)
        sect = dict(cur.get(table) or {})
        if value is None:
            sect.pop(name, None)
        else:
            sect[name] = value
        if sect:
            cur[table] = sect
        else:
            cur.pop(table, None)
    p.parent.mkdir(parents=True, exist_ok=True)
    design.write_override(OVERRIDE_REL, design.dump_toml(cur, OVERRIDE_HEADER))  # 原子换 + 当场让缓存失效：写完马上读到的就是新值


def friends(app: "App | None" = None, n: int | None = None) -> int | None:
    """分给朋友合计几个：覆盖文件写了 runs.share_host 或没有自己的后端时 None（照 runs.toml）；否则 N≥2 时 N // 2，N = 1 时 0（不分）。
    n：分享出去的那个模型的名额（compute_share.machine_slots）；不给按这台机器的模型。"""
    if design.overridden("runs", "runs.share_host"):
        return None
    n = n if n is not None else n_of(app if app is not None else current())
    return None if n is None else (n // 2 if n >= 2 else 0)
