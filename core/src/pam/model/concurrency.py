# 「这台机器的模型同时能处理几个请求」一个数推出所有动态上限（W2-T3 动态并发契约）：
#   模型容量 M = min(已知物理上限, 用户设定/估算并发, 当前降档后并发)，取「这台机器的模型」= 聊天链里第一个自己的后端；
#   模型门名额（其中闲时档最多 max(1, M−1)）；后台同时几件事 = M（不再有 max(3, N+1)）；
#   子任务 / 工作流 / 摘要上限都从 M 派生；分给朋友合计 share_host = M≥2 时 M // 2，M = 1 时不分（0）。
# 运行时覆盖文件（~/.pam/design/policies/runs.toml）里写了对应键的照写的（高级覆盖优先）；
# 没有自己的后端（只用朋友分享、付费云端）时返回 None，让调用方使用 runs.toml 默认。
# 用法：concurrency.attach(app)（App 建好 model_sources 时）；concurrency.background()；concurrency.friends(app)；
#       concurrency.model_capacity()；concurrency.available(...)；concurrency.derived_limits()
from __future__ import annotations

import weakref
from typing import TYPE_CHECKING, Any, Iterator

from ..base import design

if TYPE_CHECKING:
    from ..app import App

_app: "weakref.ref[App] | None" = None


def attach(app: "App") -> None:
    global _app
    _app = weakref.ref(app)


def current() -> "App | None":
    return _app() if _app is not None else None


def chat_providers(app: "App | None") -> Iterator[Any]:
    """按当前聊天路由列出启用的后端，不含已停用的来源和临时测试通道。"""
    if app is None or getattr(app, "cfg", None) is None:
        return
    cfg = app.cfg
    chain = cfg.chain_for("chat") if cfg.sources else [cfg.model_for("chat")]
    target = getattr(getattr(app, "model_sources", None), "applied_chat_target", None)
    if target and cfg.platform_on():
        # 只重排平台组，前面的自有来源优先级不变。显式目标可能不在默认回退链里。
        alias = target["alias"]
        first = chain.index(cfg.base_model_for("chat"))
        chain = [*chain[:first], alias, *(m for m in chain[first:] if m != alias)]
    for m in chain:
        providers = cfg.providers_for(m)
        if target and m == target["alias"]:
            providers = sorted(providers, key=lambda p: p.name != target["provider_name"])
        yield from providers


def main_backend(app: "App | None") -> Any:
    """这台机器的模型：聊天按顺序会用到的第一个自己的后端；没有返回 None。"""
    from .model_gate import kind_of

    return next((p for p in chat_providers(app) if kind_of(p) == "own"), None)


def n_of(app: "App | None") -> int | None:
    """这台机器的模型设定的 N（不是降档后的）；没有自己的后端为 None。"""
    p = main_backend(app)
    if p is None:
        return None
    from .model_gate import capacity_of

    return capacity_of(p)


def model_capacity(app: "App | None" = None) -> int | None:
    """这台机器的模型有效容量 M（已考虑显式物理资源上限与模型门动态降档）；没有自己的后端为 None。"""
    target = app if app is not None else current()
    p = main_backend(target)
    if p is None:
        return None
    from . import model_gate

    n = n_of(target)
    if n is None:
        return None
    cap = max(1, int(n))
    res = model_gate.explicit_resource(p)
    if res is not None:
        cap = min(cap, int(res.max_inflight))
    gate = getattr(getattr(target, "llm", None), "gate", None)
    if gate is not None and hasattr(gate, "effective_cap") and hasattr(gate, "lanes"):
        for ln in gate.lanes.values():
            if getattr(ln, "prov", None) is p or (getattr(ln, "key", None) == getattr(p, "name", None)
                                                and getattr(ln, "resource", None) == getattr(p, "resource", None)):
                cap = min(cap, gate.effective_cap(ln))
                break
    return max(1, cap)


def available(app: "App | None" = None, *, active: int = 0, shared_active: int = 0, fg_reserve: int = 0,
              capacity: int | None = None, gate_available: int | None = None) -> int:
    """逐后端传入有效容量，只有查询本机主模型时才从 app 推导。门的余量尚未扣前台预留。"""
    m = model_capacity(app) if capacity is None else capacity
    room = (m or 0) - max(0, active) - max(0, shared_active)
    if gate_available is not None:
        room = min(room, gate_available)
    return max(0, room - max(0, fg_reserve))


def fg_reserve(capacity: int | None, *, user_active: int = 0) -> int:  # default-ok: 0 = 当前没有用户当面调用占槽
    """容量大于 1 且前台还没占槽时留一个。"""
    return 1 if (capacity or 0) > 1 and user_active <= 0 else 0


class _DerivedLimits(dict):
    """派生上限表：键是 runs.toml [runs] 下的名字，也支持用 run_center 的 runs.<name> 形式读取。"""

    def _key(self, key: Any) -> Any:
        if isinstance(key, str) and key.startswith("runs.") and dict.__contains__(self, key[5:]):
            return key[5:]
        return key

    def __getitem__(self, key: Any) -> Any:
        return super().__getitem__(self._key(key))

    def get(self, key: Any, default: Any = None) -> Any:
        try:
            return self[key]
        except KeyError:
            return default

    def __contains__(self, key: Any) -> bool:
        return dict.__contains__(self, self._key(key))


def derived_limits(app: "App | None" = None) -> dict[str, int | None]:
    """从有效的模型容量 M 派生的模型相关运行上限；M 不存在时对应项为 None（share_host 按契约给 0）。"""
    m = model_capacity(app)
    if not m:
        return _DerivedLimits({"background": None, "subagents": None, "subagents_per_session": None,
                               "workflow_agents": None, "summarize": None, "share_host": 0})
    return _DerivedLimits({
        "background": m,
        "subagents": max(1, m * 2),
        "subagents_per_session": max(1, m),
        "workflow_agents": max(1, m),
        "summarize": max(1, m),
        "share_host": (m // 2) if m >= 2 else 0,
    })


def background(app: "App | None" = None) -> int | None:
    """后台同时几件事：覆盖文件写了 runs.background 或没有自己的后端时 None（照 runs.toml）；否则 max(1, M)。"""
    if design.overridden("runs", "runs.background"):
        return None
    m = model_capacity(app)
    return None if m is None else max(1, m)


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
