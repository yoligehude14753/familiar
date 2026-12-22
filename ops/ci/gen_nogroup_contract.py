#!/usr/bin/env python3
"""干什么：无 Group 版（PAM_GROUP=0）的契约产物 —— proto/methods.nogroup.json、proto/http.nogroup.json、proto/events.nogroup.json。
  三份与主产物（methods.json / http.json / events.json）**同格式、只减不增**：每一行都必须原样出现在主产物里，
  唯一的区别是「哪几行不在无 Group 版里」。core/tests/test_nogroup_contract.py 逐项对账（nogroup == 全集 − group，报差集）。

规则怎么算出来的（零硬编码：不抄任何方法名 / 路由 / 事件名）：
  Group 模块集合  GROUP_MODULES 五个 id → 读 core/src/pam/modules/REGISTRY.toml 的 [[module]]。[module.owns]
  Group RPC       owns.rpc 展开：以 "." 结尾的按前缀匹配 proto/methods.json，其余精确匹配。写了一个 methods.json 里
                  没有的名字、或某个模块一条都没展开出来 → 退出码 2（规则写空 / 名字写错必须当场炸，不许静默跳过）。
  Group 事件      owns.events 原样，每个都必须在 proto/events.json 里，缺一条同上报错。
  Group HTTP      owns.http。这五个模块这一栏**是空的、而且必须保持空**（REGISTRY 里 share_sync 那段注释：前缀裁决
                  会把 0.6.1 的产物分享一起 404，所以访客端点按「代码里注册、开关在处理器里判」）。因此：
                    · 无 Group 版的路由表和全集**一样**，一条都不减（http.nogroup.json 与 http.json 逐字相同）；
                    · 带 Group 分支的那三条访客路由（/v1/shared/{token}、/{token}/、/{token}/{tail}）在
                      entry/shared_router.py 里无条件注册，开关在处理器里（is_group_link 查 share_sync），
                      **装配无 Group 版时不许注销它们**，否则 0.6.1 的产物分享链接一起 404。--report 会打出这份清单。

与 core 线共用同一份口径（变体契约的唯一真源）：PAM_GROUP=0 时 Core 就是不装配这五个域模块
（pam.entry.rpc.DOMAINS 里的 team.rpc / project.rpc / iteration.rpc / review.rpc / share_sync.rpc），
装配出来的方法集合必须**等于** methods.nogroup.json 的集合；PAM_GROUP=1（默认）必须等于全集。

怎么用：
  python3 ops/ci/gen_nogroup_contract.py            重新生成三份产物
  python3 ops/ci/gen_nogroup_contract.py --check    与仓里的产物不一致就退出码 1，打印差在哪几条（门禁 ops/ci/check_ratchets.sh 用）
  python3 ops/ci/gen_nogroup_contract.py --report   只打印 Group 集合的规模与两处口径出入（不写文件，永远退出码 0）
改了契约（加/删方法、事件、路由，或改 REGISTRY 的 owns）之后必须重跑，忘了重跑由 --check 拦住。
"""
from __future__ import annotations

import argparse
import json
import sys
import tomllib
from pathlib import Path

CI = Path(__file__).resolve().parent
REPO = CI.parents[1]
sys.path.insert(0, str(CI))

import contract_export as ce  # noqa: E402  同格式的 dump_* / load：产物格式只有这一处定义

REGISTRY = REPO / "core/src/pam/modules/REGISTRY.toml"

# 变体契约（docs/design/nogroup-variant.md）：无 Group 版拿掉的就是这五个域模块。
# 这是**变体定义**本身，不是从代码里推出来的清单：模块被改名 / 删掉时下面 resolve_modules() 会报错，不静默放过。
GROUP_MODULES = ("team", "project", "iteration", "review", "share_sync")

# 契约里点名的 9 个前缀（Group RPC 的「前缀口径」）。它**不参与**产物计算，只给 --report 和守卫测试做口径审计：
# 前缀口径与 REGISTRY 归属口径的差集必须每次都打出来（前缀会顺手把 0.6.1 云电脑页的 projects.list / versions / rekey
# 也算进 Group，而 audit.list / sessions.read 这两条只有 REGISTRY 才认），见 group_rpc_prefix_audit()。
GROUP_RPC_PREFIX_AUDIT = ("team.", "projects.", "project.", "iterations.", "reviews.", "review.", "shares.", "sync.", "member.")

OUT = {
    "methods": REPO / "proto/methods.nogroup.json",
    "http": REPO / "proto/http.nogroup.json",
    "events": REPO / "proto/events.nogroup.json",
}


# ───────────────────────── 规则 ─────────────────────────
def registry() -> dict[str, dict]:
    """REGISTRY.toml 的 [[module]] 按 id 索引。"""
    data = tomllib.loads(REGISTRY.read_text(encoding="utf-8"))
    return {m["id"]: m for m in data.get("module", [])}


def resolve_modules() -> dict[str, dict]:
    """五个 Group 模块的登记项；少一个 / 改了 id 直接报错（变体契约依赖它们）。"""
    mods = registry()
    missing = [i for i in GROUP_MODULES if i not in mods]
    if missing:
        raise SystemExit(f"REGISTRY.toml 里找不到 Group 模块：{', '.join(missing)}（变体契约 GROUP_MODULES 与登记表不一致，先对齐再生成）")
    return {i: mods[i] for i in GROUP_MODULES}


def _owns(module: dict) -> dict:
    return module.get("owns") or {}


def expand(names: list[str], universe: set[str], *, what: str, module_id: str) -> set[str]:
    """owns.rpc 的展开：以 "." 结尾按前缀，其余精确；命不中任何一条 = 登记写错了，当场报错。"""
    out: set[str] = set()
    for name in names:
        hit = {u for u in universe if u.startswith(name)} if name.endswith(".") else ({name} & universe)
        if not hit:
            raise SystemExit(f"模块 {module_id} 的 owns.{what} 里 \"{name}\" 在{'全集' if name else '全集'}里一条都没命中（登记写错或产物过期）")
        out |= hit
    return out


def group_rpc(methods: dict[str, dict] | None = None) -> set[str]:
    """Group 方法集合：五个模块 owns.rpc 的并集（现算，不抄名单）。"""
    universe = set((methods if methods is not None else ce.load_methods()))
    out: set[str] = set()
    for mid, mod in resolve_modules().items():
        out |= expand(list(_owns(mod).get("rpc") or []), universe, what="rpc", module_id=mid)
    return out


def group_events(events: list[dict] | None = None) -> set[str]:
    """Group 事件集合：五个模块 owns.events 的并集；每一条都必须在 events.json 里。"""
    universe = {e["name"] for e in (ce.load("events.json")["events"] if events is None else events)}
    out: set[str] = set()
    for mid, mod in resolve_modules().items():
        out |= expand(list(_owns(mod).get("events") or []), universe, what="events", module_id=mid)
    return out


def group_http_face(routes: list[dict] | None = None) -> list[dict]:
    """带 Group 分支的访客路由（/v1/shared/ 前缀）：**不删**，只是它的 Group 分支在无 Group 版里不可达。
    从 entry/shared_router.py 的 SHARED_PATHS 认（路由是它无条件注册的），再回到 proto/http.json 里取同样的行。"""
    universe = ce.load("http.json")["routes"] if routes is None else routes
    shared = tuple(_shared_paths())
    rows = [r for r in universe if any(r["path"] == p or r["path"].startswith(p.split("{")[0]) for p in shared)]
    if not rows:
        raise SystemExit(f"proto/http.json 里找不到 entry/shared_router.py 的访客路由 {shared}（产物过期？）")
    return rows


def group_http(routes: list[dict] | None = None) -> set[str]:
    """owns.http 展开后要拿掉的路由（"GET /v1/x" 这种键）。五个模块这一栏现在是空的、也必须保持空；
    真写了前缀就在这里按前缀展开，命不中任何一条照样报错。"""
    universe = ce.load("http.json")["routes"] if routes is None else routes
    out: set[str] = set()
    for mid, mod in resolve_modules().items():
        for pref in _owns(mod).get("http") or []:
            hit = [r for r in universe if r["path"] == pref or r["path"].startswith(pref.rstrip("/") + "/")]
            if not hit:
                raise SystemExit(f"模块 {mid} 的 owns.http 里 \"{pref}\" 在 proto/http.json 里一条都没命中（登记写错或产物过期）")
            out |= {f"{r['method']} {r['path']}" for r in hit}
    return out


def _shared_paths() -> list[str]:
    """entry/shared_router.py 的 SHARED_PATHS（三条），读失败时退回 proto/http.json 的 /v1/shared 前缀行。"""
    src = REPO / "core/src/pam/entry/shared_router.py"
    try:
        text = src.read_text(encoding="utf-8")
    except OSError:
        return sorted({r["path"] for r in ce.load("http.json")["routes"] if r["path"].startswith("/v1/shared")})
    block = text.split("SHARED_PATHS", 1)[-1].split(")", 1)[0]
    paths = [p.strip().strip('",') for p in block.splitlines() if p.strip().startswith('"/')]
    return paths or sorted({r["path"] for r in ce.load("http.json")["routes"] if r["path"].startswith("/v1/shared")})


def group_rpc_prefix_audit() -> dict[str, list[str]]:
    """契约里点名的 9 个前缀 vs REGISTRY 归属口径：两边各多出什么（只用于 --report 与守卫测试打印，不影响产物）。"""
    methods = set(ce.load_methods())
    by_prefix = {m for m in methods if m.startswith(GROUP_RPC_PREFIX_AUDIT)}
    by_registry = group_rpc()
    return {
        "prefix_only": sorted(by_prefix - by_registry),
        "registry_only": sorted(by_registry - by_prefix),
        "prefix_count": len(by_prefix),
        "registry_count": len(by_registry),
    }


# ───────────────────────── 产物 ─────────────────────────
def build() -> dict[str, tuple[str, dict[str, set[str]]]]:
    """{产物名: (文本, {类目: 被拿掉的集合})}；只减不增在这里保证：拿掉的集合必须是全集的子集。"""
    methods = ce.load("methods.json")["methods"]
    routes = ce.load("http.json")["routes"]
    events = ce.load("events.json")["events"]

    drop_rpc = group_rpc()
    drop_events = group_events(events)
    drop_http = group_http(routes)

    all_rpc = {e["name"] for e in methods}
    all_events = {e["name"] for e in events}
    all_http = {f"{r['method']} {r['path']}" for r in routes}
    for what, drop, universe in (("methods", drop_rpc, all_rpc), ("events", drop_events, all_events), ("http", drop_http, all_http)):
        if not drop <= universe:
            raise SystemExit(f"内部错误：{what} 的 Group 集合不在全集里：{sorted(drop - universe)}")

    texts = {
        "methods": ce.dump_methods([e for e in methods if e["name"] not in drop_rpc]),
        "http": ce.dump_rows("routes", [r for r in routes if f"{r['method']} {r['path']}" not in drop_http]),
        "events": ce.dump_rows("events", [e for e in events if e["name"] not in drop_events]),
    }
    return {k: (v, {"methods": drop_rpc, "http": drop_http, "events": drop_events}[k]) for k, v in texts.items()}


_KEY = {"methods": "methods", "http": "routes", "events": "events"}


def _keys(name: str, text: str) -> set[str]:
    """一份产物里的行标识：方法 / 事件用 name，路由用 "GET /v1/x"。"""
    rows = json.loads(text)[_KEY[name]]
    return {r["name"] if "name" in r else f"{r['method']} {r['path']}" for r in rows}


def _diff(expected: dict[str, tuple[str, set[str]]]) -> list[str]:
    """仓里的产物与现算的差在哪几条（按行标识，人看得懂）。"""
    out: list[str] = []
    for name, (text, drop) in expected.items():
        path = OUT[name]
        try:
            have = path.read_text(encoding="utf-8")
        except OSError:
            out.append(f"{path.relative_to(REPO)}：还没有生成（python3 ops/ci/gen_nogroup_contract.py）")
            continue
        if have == text:
            continue
        want, got = _keys(name, text), _keys(name, have)
        missing, extra = sorted(want - got), sorted(got - want)
        detail = []
        if missing:
            detail.append(f"少了 {len(missing)} 条（该在不在）：{', '.join(missing[:5])}")
        if extra:
            detail.append(f"多了 {len(extra)} 条（该减没减 / 过期）：{', '.join(extra[:5])}")
        out.append(f"{path.relative_to(REPO)}：与现算不一致" + ("；" + "；".join(detail) if detail else "（条数一样，格式或顺序漂了）"))
    return out


def _report() -> str:
    built = build()
    audit = group_rpc_prefix_audit()
    face = group_http_face()
    lines = [
        f"Group 模块（{len(GROUP_MODULES)}）：{'、'.join(GROUP_MODULES)}",
        f"Group RPC（REGISTRY owns.rpc 展开）：{audit['registry_count']} 条 → methods.nogroup.json {len(json.loads(built['methods'][0])['methods'])} 条",
        f"Group 事件（REGISTRY owns.events）：{len(built['events'][1])} 条 → events.nogroup.json {len(json.loads(built['events'][0])['events'])} 条",
        f"Group HTTP（owns.http）：{len(built['http'][1])} 条 → http.nogroup.json {len(json.loads(built['http'][0])['routes'])} 条"
        "（五个模块的 owns.http 是空的且必须保持空：路由照常注册，Group 分支在处理器里判）",
        f"带 Group 分支的访客路由（不删）：{', '.join(r['method'] + ' ' + r['path'] for r in face)}",
        f"口径审计：契约点名的 9 个前缀命中 {audit['prefix_count']} 条；"
        f"只有前缀口径算进来：{', '.join(audit['prefix_only']) or '无'}；"
        f"只有 REGISTRY 归属算进来：{', '.join(audit['registry_only']) or '无'}",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="生成无 Group 版（PAM_GROUP=0）的契约产物")
    ap.add_argument("--check", action="store_true", help="只比对：产物过期就退出码 1")
    ap.add_argument("--report", action="store_true", help="只打印 Group 集合规模与口径审计")
    args = ap.parse_args(argv)

    if args.report:
        print(_report())
        return 0

    built = build()
    if args.check:
        problems = _diff(built)
        for p in problems:
            print(p, file=sys.stderr)
        if problems:
            print("无 Group 契约产物过期：python3 ops/ci/gen_nogroup_contract.py（三份 *.nogroup.json 是生成物，别手改）", file=sys.stderr)
            return 1
        print("无 Group 契约产物一致：" + "、".join(f"{OUT[k].name} {len(v[1])} 条不进" for k, v in built.items()))
        return 0

    for name, (text, drop) in built.items():
        OUT[name].write_text(text, encoding="utf-8")
        print(f"已写 {OUT[name].relative_to(REPO)}（拿掉 {len(drop)} 条）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
