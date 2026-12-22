# response_fields 冻结快照的漂移守卫（wave3/w12 任务 2）。
#
# 现状：`core/src/pam/group_core/response_fields.py` 里 READ_RESPONSE_FIELDS / WRITE_RESPONSE_FIELDS /
# WRITE_ERROR_CODES / GUEST_ENDPOINT_FIELDS 是一份**手贴的快照**，改了接口要手工跑一次生成器再贴回去。
# `tests/test_contract_scan.py` 会拿它和真实 handler 比，但那条只在有人跑它时才红（本轮它红了好几轮才被注意到）。
#
# 这条守卫只盯一件事：**快照是不是新的**。不看前端调用点、不扫端上代码、不重复 test_contract_scan.py 的对账逻辑——
# 就是「模块里的常量 == 现在现算出来的那份」，逐键比，不一致直接红，并把可直接粘贴的重新生成命令写在失败信息里。
#
# 跑：cd core && PYTHONPATH=src ../.venv/bin/python -m pytest tests/group/test_response_fields_fresh.py -q
from __future__ import annotations

from typing import Any

from pam.group_core import response_fields as rf

REGENERATE = "cd core && PYTHONPATH=src ../.venv/bin/python -m pam.group_core.response_fields > /tmp/response_fields.txt"


def _live() -> tuple[dict[str, tuple[str, ...]], dict[str, str], dict[str, tuple[str, ...]],
                     dict[str, tuple[str, ...] | None]]:
    """现算的一份：同一张 Route 表上取 (顶层键, kind, 写接口错误码, 访客端点键)。
    四个快照常量都从这一次导出里切出来比，不会因为注册表被读了两遍而对不上。"""
    table = rf.group_table()
    return rf.derive(table), rf.kinds(table), rf.error_codes(table), rf.guest_fields()


def _split(derived: dict[str, tuple[str, ...]], kind: dict[str, str], want: str) -> dict[str, tuple[str, ...]]:
    return {name: keys for name, keys in derived.items() if kind[name] == want}


def _diff(frozen: dict[str, Any], live: dict[str, Any]) -> list[str]:
    """逐键比：少方法 / 多方法 / 键增删都算。（与 test_contract_scan._table_diff 同一个意思，但那边的口径是
    「快照 ↔ 后端」，这边是「快照 ↔ 现算」；这里不复用那边的私有函数，守卫要能在那边整个文件不在时照样跑。）"""
    out: list[str] = []
    for name in sorted(set(frozen) - set(live)):
        out.append(f"  {name}：快照里有、现算没有（快照 {list(frozen[name] or ())}）")
    for name in sorted(set(live) - set(frozen)):
        out.append(f"  {name}：现算有、快照里没登记（现算 {list(live[name] or ())}）")
    for name in sorted(set(frozen) & set(live)):
        if tuple(frozen[name] or ()) != tuple(live[name] or ()):
            out.append("  " + rf.describe(name, tuple(frozen[name] or ()), tuple(live[name] or ())))
    return out


def _fail(what: str, diff: list[str]) -> str:
    return (f"{what} 这个冻结快照已经不是现算出来的那份了（改了接口就重新生成，别手工改快照）：\n"
            + "\n".join(diff)
            + f"\n重新生成（把输出贴回 response_fields.py 第 3 节）：{REGENERATE}")


def test_read_response_fields_is_fresh():
    """18 个读接口的合法顶层键：快照 == 现算。"""
    derived, kind, _codes, _guest = _live()
    live = _split(derived, kind, "read")
    assert live, "现算不出任何读接口（注册表没导出？）"
    diff = _diff(rf.READ_RESPONSE_FIELDS, live)
    assert not diff, _fail("READ_RESPONSE_FIELDS", diff)


def test_write_response_fields_and_error_codes_are_fresh():
    """27 个写接口的最小返回体 + handler 内直接抛的错误码：快照 == 现算。"""
    derived, kind, codes, _guest = _live()
    live = _split(derived, kind, "write")
    assert live, "现算不出任何写接口（注册表没导出？）"
    diff = _diff(rf.WRITE_RESPONSE_FIELDS, live) + _diff(rf.WRITE_ERROR_CODES, codes)
    assert not diff, _fail("WRITE_RESPONSE_FIELDS / WRITE_ERROR_CODES", diff)


def test_guest_endpoint_fields_is_fresh():
    """5 个访客只读端点的顶层键（/f/<path> 是字节流，登记 None）：快照 == 现算。"""
    _derived, _kind, _codes, guest = _live()
    diff = _diff(rf.GUEST_ENDPOINT_FIELDS, guest)
    assert not diff, _fail("GUEST_ENDPOINT_FIELDS", diff)


def test_client_bindings_point_at_frozen_snapshot():
    """CLIENT_BINDINGS 里每条绑定的方法/接口，都要能在冻结快照里找到，并且 client_problems() 拿现算的那份对账时不出问题。

    这一条盯的是「绑定表也跟着漂」：方法改名、读接口掉出快照时，绑定表会指向一个快照里没有的名字，
    那时 client_problems() 只会把「后端没有这个方法」一路报成前端问题。"""
    derived, kind, _codes, _guest = _live()
    reads = _split(derived, kind, "read")
    problems: list[str] = []
    for binding in rf.CLIENT_BINDINGS:
        method = binding["method"]
        if method not in rf.READ_RESPONSE_FIELDS:
            problems.append(f"{method}：绑定表指向的方法不在 READ_RESPONSE_FIELDS 里（接口改名了？快照没跟？）")
            continue
        if method not in reads:
            problems.append(f"{method}：绑定表指向的方法现在不是读接口（kind 变了吗）")
            continue
        if binding["shape"] == "handler":
            # 前端读的键 = 快照里的键时，现算的应给一份一模一样的：不给就说明快照过期，client_problems 会报「后端删了」。
            keys = tuple(rf.READ_RESPONSE_FIELDS[method] or ())
            problems += rf.client_problems(method, reads[method], tuple(rf.READ_RESPONSE_FIELDS[method] or ()), keys, "快照自检")
    assert not problems, "CLIENT_BINDINGS 与冻结快照对不上：\n" + "\n".join(problems)


def test_guard_itself_catches_drift():
    """守卫的守卫：把快照改旧一点，_diff / client_problems 必须报出来（防这条守卫变成一句永远为真的断言）。"""
    live = {"projects.get": ("iterations", "project"), "projects.page": ("projects",)}
    stale_missing_key = {"projects.get": ("project",), "projects.page": ("projects",)}
    stale_missing_method = {"projects.get": ("iterations", "project"), "projects.page": ("projects",), "projects.gone": ("x",)}
    stale_extra_method = {"projects.get": ("iterations", "project")}

    assert _diff(live, live) == []
    assert any("projects.get" in line and "iterations" in line for line in _diff(stale_missing_key, live))
    assert any("projects.gone" in line for line in _diff(stale_missing_method, live))
    assert any("projects.page" in line for line in _diff(stale_extra_method, live))
    # 方法整个消失时 client_problems 会说「后端没有这个方法」，而不是静默放过
    assert rf.client_problems("projects.page", None, ("projects",), ("projects",), "自检")
    # 键掉了一个：说「后端不再产出前端在读的键」
    assert rf.client_problems("projects.get", ("project",), ("iterations", "project"), ("iterations", "project"), "自检")
