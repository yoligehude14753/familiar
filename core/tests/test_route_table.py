# M57：方法登记是一张显式名单（Route），重名直接报错，覆盖层按顺序号叠加。
# 怎么跑：REMOTE_HOST=daheng REMOTE_PYTEST_FILES="tests/test_route_table.py" bash ops/release/tools/remote_test.sh core
import json
import re
from pathlib import Path

import pytest

from pam.base.rpc_base import Route, RouteTable

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "core" / "src" / "pam"


async def _base(p, conn):
    return ["base"]


def _mw(tag):
    async def mw(inner, p, conn):
        return [tag] + await inner(p, conn)
    return mw


def test_duplicate_register_names_method_and_both_owners():
    t = RouteTable()
    t.register([Route("a.b", _base, owner="U1")])
    with pytest.raises(ValueError) as e:
        t.register([Route("a.b", _base, owner="U2")])
    assert "a.b" in str(e.value) and "U1" in str(e.value) and "U2" in str(e.value)


def test_duplicate_inside_one_list_raises():
    with pytest.raises(ValueError):
        RouteTable().register([Route("x.y", _base, owner="U1"), Route("x.y", _base, owner="U1")])


async def test_wrap_order_follows_order_number_not_registration_order():
    t = RouteTable()
    t.register([Route("chat.stream", _base, owner="base")])
    t.wrap("chat.stream", _mw("groups"), owner="groups", order=200)  # 先登记大号
    t.wrap("chat.stream", _mw("bots"), owner="bots", order=100)
    assert await t.handler("chat.stream")({}, None) == ["groups", "bots", "base"]  # 外 → 内
    assert t.chain("chat.stream") == ["groups", "bots", "base"]


def test_wrap_unknown_method_or_same_order_raises():
    t = RouteTable()
    with pytest.raises(KeyError):
        t.wrap("nope", _mw("x"), owner="o", order=1)
    t.register([Route("a", _base, owner="U1")])
    t.wrap("a", _mw("x"), owner="o1", order=1)
    with pytest.raises(ValueError):
        t.wrap("a", _mw("y"), owner="o2", order=1)


@pytest.fixture
def rpc(app):
    from pam.entry.rpc import Rpc
    return Rpc(app, background=lambda c: None)


def test_real_chains_unchanged(rpc):
    # 改造前的覆盖顺序（外 → 内）：chat.stream rpc→bots→groups，chat.cancel / chat.history rpc→groups，approval.decide 经 channels 一层
    wrapped = lambda n: [o for o, _, _ in rpc._table.wrapped(n)]  # noqa: E731
    assert wrapped("chat.stream") == [100, 200]
    assert wrapped("chat.cancel") == [200]
    assert wrapped("chat.history") == [200]
    assert wrapped("approval.decide") == []  # N04 删了渠道层，approval.decide 不再被包
    assert len(rpc.chain("chat.stream")) == 3


def test_method_set_equals_methods_json(rpc):
    names = {m["name"] for m in json.loads((ROOT / "proto" / "methods.json").read_text(encoding="utf-8"))["methods"]}
    assert set(rpc.route_names()) == names


def test_ops_route_count_equals_methods_json(rpc):
    entries = json.loads((ROOT / "proto" / "methods.json").read_text(encoding="utf-8"))["methods"]
    want = sum(1 for m in entries if m.get("category") == "ops")
    assert sum(1 for r in rpc.routes() if r.category == "ops") == want


def test_core_methods_all_registered(rpc):
    from pam.hybrid.identity import CORE_METHODS
    assert CORE_METHODS <= set(rpc.route_names())


def test_no_methods_dict_writes_left_in_source():
    pat = re.compile(r"methods\.update|\.methods\[")
    hits = [f"{p.relative_to(SRC)}:{i}" for p in SRC.rglob("*.py") for i, ln in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if pat.search(ln)]
    assert hits == []


def test_methods_is_not_a_public_attribute(rpc):
    assert not hasattr(rpc, "methods")
