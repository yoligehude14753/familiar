# 无 Group 版（PAM_GROUP=0）的契约层守卫：proto/{methods,http,events}.nogroup.json 与全集 / Group 集合的集合关系，
# 以及「Core 实际装配出来的方法集合」和契约的交叉验证（变体契约见 docs/design/nogroup-variant.md）。
#   ① nogroup 集合 == 全集 − group 集合（逐项集合相等，不等时报出两边各多什么）；
#   ② group 集合非空、每个方法 / 事件都能在 proto/*.json 里找到、五个模块每个都得有贡献（防规则写空）；
#   ③ PAM_GROUP=0 时 Core 装配出来的方法集合 == nogroup 契约（与 core 线的交叉验证）；
#   ④ 反向：默认档（PAM_GROUP 没设 / =1）装配集合 == 全集。
# ③ 在 core 线的 PAM_GROUP 装配落地前 xfail（本文件所属任务只做契约 / 文档 / 门禁），落地后自动生效。
# 产物过期不在这里重生成：跑 python3 ops/ci/gen_nogroup_contract.py（门禁 ops/ci/check_ratchets.sh 的「无 Group 契约产物」一项也拦）。
# uv run pytest tests/test_nogroup_contract.py
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CI = ROOT / "ops" / "ci"
PROTO = ROOT / "proto"
# 无 Group 契约的生成规则只在 ops/ci/gen_nogroup_contract.py 里，导出不带 ops/：没有规则就没有「唯一实现」，整模块跳过。
if not (CI / "gen_nogroup_contract.py").is_file():
    pytest.skip("ops/ci 无 Group 契约生成器不在开源仓（私有覆盖层注入）", allow_module_level=True)
sys.path.insert(0, str(CI))

import gen_nogroup_contract as ng  # noqa: E402  规则与产物格式的唯一实现，这里不重写一遍
from pam.entry.rpc import Rpc  # noqa: E402


def _load(name: str, key: str) -> list[dict]:
    return json.loads((PROTO / name).read_text(encoding="utf-8"))[key]


def _names(name: str, key: str) -> set[str]:
    return {r["name"] for r in _load(name, key)}


def _routes(name: str) -> set[str]:
    return {f"{r['method']} {r['path']}" for r in _load(name, "routes")}


def _side(label: str, extra: set[str], missing: set[str]) -> str:
    parts = []
    if extra:
        parts.append(f"多出（不该在无 Group 版里）：{', '.join(sorted(extra))}")
    if missing:
        parts.append(f"少了（该在不在）：{', '.join(sorted(missing))}")
    return f"{label}：" + ("；".join(parts) if parts else "一致")


def _group_domains() -> set[str]:
    """无 Group 版移除的 RPC 域（团队模块登记为「<模块>.rpc」，bots/groups 在 entry/rpc.py 里直接按模块名登记）。"""
    return {mid if mid in ("bots", "groups") else f"{mid}.rpc" for mid in ng.GROUP_MODULES}


# ───────────── ① nogroup == 全集 − group ─────────────
def test_methods_nogroup_is_the_full_set_minus_group():
    full, nogroup = _names("methods.json", "methods"), _names("methods.nogroup.json", "methods")
    group = ng.group_rpc()
    assert nogroup == full - group, _side("方法集合", nogroup - (full - group), (full - group) - nogroup)
    assert nogroup <= full, "只减不增：nogroup 里不许出现主产物没有的方法"


def test_events_nogroup_is_the_full_set_minus_group():
    full, nogroup = _names("events.json", "events"), _names("events.nogroup.json", "events")
    group = ng.group_events()
    assert nogroup == full - group, _side("事件集合", nogroup - (full - group), (full - group) - nogroup)
    assert nogroup <= full


def test_http_nogroup_keeps_every_route_and_the_guest_routes_stay():
    """无 Group 版**一条路由都不减**：Group 的差别在处理器分支，不在路由表。
    /v1/shared/{token} 三条是 0.6.1 产物分享与 Group 只读链接共用的入口（entry/shared_router.py 无条件注册，
    开关在 is_group_link 里查 share_sync），注销它们会让产物分享链接一起 404。"""
    full, nogroup = _routes("http.json"), _routes("http.nogroup.json")
    group = ng.group_http()
    assert group == set(), "五个 Group 模块的 owns.http 必须是空的（REGISTRY 里 share_sync 那段注释），真减了路由先改登记口径"
    assert nogroup == full - group, _side("路由集合", nogroup - (full - group), (full - group) - nogroup)
    assert (PROTO / "http.nogroup.json").read_text(encoding="utf-8") == (PROTO / "http.json").read_text(encoding="utf-8")
    for path in ("/v1/shared/{token}", "/v1/shared/{token}/", "/v1/shared/{token}/{tail}",
                 "/v1/artifacts/{id}/member", "/v1/files/{id}/member"):
        assert f"GET {path}" in nogroup, f"{path} 不许从无 Group 版里减掉（访客只读链接与产物分享共用 / zip 附件成员下载是个人功能）"


# ───────────── ② 规则写空 / 名字写错要被抓住 ─────────────
def test_group_rule_is_not_empty_and_every_name_exists():
    methods, events = _names("methods.json", "methods"), _names("events.json", "events")
    group_rpc, group_events = ng.group_rpc(), ng.group_events()
    assert group_rpc, "Group 方法集合是空的：规则写空了，无 Group 版会等于全集"
    assert group_events, "Group 事件集合是空的"
    assert group_rpc <= methods, f"这些 Group 方法在 proto/methods.json 里找不到：{', '.join(sorted(group_rpc - methods))}"
    assert group_events <= events, f"这些 Group 事件在 proto/events.json 里找不到：{', '.join(sorted(group_events - events))}"


def test_every_group_module_contributes_something():
    """五个模块逐个查：owns 被清空 / 模块被改名时，至少不能静默变成「这个模块什么都没拿掉」。"""
    mods = ng.resolve_modules()
    silent = [mid for mid, mod in mods.items()
              if not (mod.get("owns") or {}).get("rpc") and not (mod.get("owns") or {}).get("events")]
    assert not silent, f"这些模块在 REGISTRY 里一条 rpc/events 都没登记：{', '.join(silent)}"


def test_prefix_rule_and_registry_ownership_agree_or_the_delta_is_reported():
    """口径审计（不打红，只为把出入摆到台面上）：契约里点名的 9 个前缀与 REGISTRY 归属口径的差集。
    现状：前缀多算 0.6.1 云电脑页的 projects.list / projects.rekey / projects.versions（owner = U16-artifacts-office），
    漏算 audit.list / sessions.read（owner = U26-group-*）。产物按 REGISTRY 归属走 —— 与「不装配五个域模块」等价。"""
    audit = ng.group_rpc_prefix_audit()
    assert audit["registry_count"] == len(ng.group_rpc())
    if audit["prefix_only"] or audit["registry_only"]:
        print(f"前缀口径多算：{audit['prefix_only']}；REGISTRY 归属多算：{audit['registry_only']}")


def test_products_on_disk_are_fresh():
    """产物必须与现算一致（与 ops/ci/gen_nogroup_contract.py --check 同一套判定，pytest 这一层也拦一次）。"""
    stale = ng._diff(ng.build())
    assert not stale, "无 Group 契约产物过期：python3 ops/ci/gen_nogroup_contract.py\n  " + "\n  ".join(stale)


# ───────────── ③ 与 core 装配线交叉验证 ─────────────
def _core_reads_pam_group() -> bool:
    """core 线的 PAM_GROUP 装配落地了没有（落地前本条 xfail）。"""
    return any("PAM_GROUP" in p.read_text(encoding="utf-8", errors="ignore") for p in (ROOT / "core/src/pam").rglob("*.py"))


def _domains_in_subprocess(value: str, tmp_path: Path) -> list[str]:
    """起一个干净进程问 Core：PAM_GROUP=<value> 时登记哪些 RPC 域（import 期读环境变量的实现也覆盖得到）。"""
    code = "import json; from pam.entry import rpc as R; print(json.dumps([n for n, _ in R.domains()]))"
    env = {**os.environ, "PYTHONPATH": str(ROOT / "core/src"), "PAM_GROUP": value, "PAM_HOME": str(tmp_path / f"home-{value}")}
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=180, env=env, cwd=str(ROOT / "core"))
    assert p.returncode == 0, f"PAM_GROUP={value} 时连域名单都取不到：\n{p.stdout[-1500:]}\n{p.stderr[-1500:]}"
    return json.loads(p.stdout.strip().splitlines()[-1])


def test_group_off_assembly_drops_exactly_the_group_domains(tmp_path):
    if not _core_reads_pam_group():
        pytest.xfail("core 装配线还没落地 PAM_GROUP（本任务只做契约 / 文档 / 门禁）；落地后本条自动生效")
    on, off = _domains_in_subprocess("1", tmp_path), _domains_in_subprocess("0", tmp_path)
    assert set(on) - set(off) == _group_domains(), _side("被拿掉的域", set(on) - set(off) - _group_domains(), _group_domains() - (set(on) - set(off)))
    assert not set(off) - set(on), "关掉 Group 不许顺带登记出新的域"


def test_group_off_registers_exactly_the_nogroup_contract(app, monkeypatch):
    """PAM_GROUP=0 时装配出来的方法集合 == proto/methods.nogroup.json（方法级，与域级的上面那条互为证据）。"""
    if not _core_reads_pam_group():
        pytest.xfail("core 装配线还没落地 PAM_GROUP（本任务只做契约 / 文档 / 门禁）；落地后本条自动生效")
    monkeypatch.setenv("PAM_GROUP", "0")
    got = set(Rpc(app, background=lambda c: None).route_names())
    want = _names("methods.nogroup.json", "methods")
    assert got == want, _side("装配集合", got - want, want - got)


# ───────────── ④ 反向：默认档 == 全集 ─────────────
def test_default_assembly_registers_the_full_set(app):
    assert "PAM_GROUP" not in os.environ, "conftest 会把 PAM_* 清掉；默认档不该读到 PAM_GROUP"
    got = set(Rpc(app, background=lambda c: None).route_names())
    full = _names("methods.json", "methods")
    assert got == full, _side("默认档装配集合", got - full, full - got)
