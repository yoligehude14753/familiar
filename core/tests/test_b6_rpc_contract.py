# 块 6：RPC 网关声明式契约层（C6-01 / C6-02 / C6-03 / C6-10 / C6-11 / C6-12）。
#   1) 未知键被拒（拼错的键不再静默落主聊天）
#   2) 已声明键的类型不对 → bad_request（不是 internal），并带上参数名
#   3) 分页 limit 钳到 [1, max]（负数在 SQLite 里等于不限）
#   4) runs.stop 先校 kind、二次 stop 回同一个结果（不再是 not_found / invalid_params 分叉）
#   5) session_store.history 按 (created_at, rowid) 复合游标翻页：同一秒 10 条不重不漏
#   6) before 查不到 → not_found（不退回第一页）
# 跑：core/.venv/bin/python -m pytest core/tests/test_b6_rpc_contract.py -q
from __future__ import annotations

import asyncio
import types

import pytest

from pam.base.rpc_base import Field, Route, RpcError, Schema, clamp_page
from pam.entry.rpc import Rpc
from pam.store.db import now

pytestmark = pytest.mark.asyncio


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def conn_not_a_device():
    """内部登录 / 对端那种连接：不是用户自己登录的设备（platform 不在名册里）→ owner_device 不满足。"""
    return types.SimpleNamespace(who={"platform": "", "node_id": "ops-cli"}, via="", platform="")


def wf_row(app, rid: str, sid: str = "main", status: str = "running") -> None:
    with app.db.write() as c:
        c.execute("INSERT INTO wf_runs(run_id, session_id, name, script_sha, script_path, status, created_at, started_at) VALUES(?,?,?,?,?,?,?,?)",
                  (rid, sid, "整理周报", "x", "/tmp/x.py", status, now(), now()))


# ---------- 1) 未知键被拒 ----------

async def test_unknown_key_is_rejected(app):
    with pytest.raises(RpcError) as e:
        await rpc(app).call("runs.status", {"sessionid": "side-abc"}, None)
    assert e.value.code == "bad_request" and e.value.extra.get("param") == "sessionid"


async def test_unknown_key_is_rejected_on_chat_history(app):
    sid = app.session_store.new_session("side")
    with pytest.raises(RpcError) as e:
        await rpc(app).call("chat.history", {"session_id": sid, "befor": "msg_x"}, None)  # before 少一个 e
    assert e.value.code == "bad_request" and e.value.extra.get("param") == "befor"


async def test_unknown_key_rejected_on_stop_before_any_side_effect(app):
    wf_row(app, "wf_unknown_key")
    with pytest.raises(RpcError) as e:
        await rpc(app).call("runs.stop", {"kind": "workflow", "key": "wf_unknown_key", "session_id": "main"}, None)
    assert e.value.code == "bad_request"
    assert app.db.one("SELECT status FROM wf_runs WHERE run_id='wf_unknown_key'")["status"] == "running"  # 一个字节都没动


# ---------- 2) 错类型 → bad_request（不是 internal） ----------

@pytest.mark.parametrize("params,param", [
    ({"kind": {}, "key": "x"}, "kind"),
    ({"kind": "subagent", "key": []}, "key"),
    ({"kind": "subagent", "key": "x", "queued": {}}, "queued"),
])
async def test_wrong_type_is_bad_request_not_internal(app, params, param):
    with pytest.raises(RpcError) as e:
        await rpc(app).call("runs.stop", params, None)
    assert e.value.code == "bad_request" and e.value.extra.get("param") == param


async def test_wrong_type_on_history_cursor_is_bad_request(app):
    sid = app.session_store.new_session("side")
    with pytest.raises(RpcError) as e:
        await rpc(app).call("chat.history", {"session_id": sid, "before": {}}, None)
    assert e.value.code == "bad_request" and e.value.extra.get("param") == "before"


async def test_handler_level_type_errors_are_bad_request(app):
    """没有 schema 的（旧）处理函数也算：TypeError / SQLite ProgrammingError 不再冒成 internal。"""
    async def boom_sql(p: dict, conn):
        return app.db.one("SELECT created_at FROM messages WHERE message_id=?", ({},))  # 拿对象当 SQL 参数绑

    async def boom_int(p: dict, conn):
        return {"n": int(p["n"])}  # 端把 n 传成对象：dict 不能当整数（TypeError，无中文原文）

    r = rpc(app)
    r.register([Route("t6.sql_boom", boom_sql, owner="B6", kind="read"),
                Route("t6.int_boom", boom_int, owner="B6", kind="read")])
    with pytest.raises(RpcError) as e:
        await r.call("t6.int_boom", {"n": {}}, None)
    assert e.value.code == "bad_request" and e.value.extra.get("param") == "n"
    with pytest.raises(RpcError) as e:
        await r.call("t6.sql_boom", {}, None)  # 拿对象当 SQL 参数绑：sqlite3.ProgrammingError
    assert e.value.code == "bad_request"


async def test_invalid_params_is_normalized_to_bad_request():
    """C6-03：参数不对对外只有一个码。旧码一律在 RpcError 构造时归一，各域不必逐个改。"""
    assert RpcError("invalid_params", "x").code == "bad_request"
    assert RpcError("invalid_params", "x").body()["code"] == "bad_request"


async def test_unknown_stop_kind_is_bad_request(app):
    with pytest.raises(RpcError) as e:
        await rpc(app).call("runs.stop", {"kind": "goal", "key": "x"}, None)  # 运行中心不能单停 goal
    assert e.value.code == "bad_request" and e.value.extra.get("param") == "kind"


async def test_reorder_pin_out_of_set_is_bad_request(app):
    with pytest.raises(RpcError) as e:
        await rpc(app).call("runs.reorder", {"pin": "sideways", "kind": "loop", "key": "a"}, None)
    assert e.value.code == "bad_request" and e.value.extra.get("param") == "pin"


# ---------- 3) 分页 limit 钳制 ----------

async def test_schema_clamps_page_limit():
    s = Schema(fields={"limit": Field("int")}, page="limit", page_max=500, page_default=50)
    assert s.apply({"limit": -1})["limit"] == 1  # 负数在 SQLite 里是「不限」
    assert s.apply({"limit": 0})["limit"] == 1
    assert s.apply({"limit": 10 ** 9})["limit"] == 500
    assert s.apply({})["limit"] == 50
    assert s.apply({"limit": "7"})["limit"] == 7  # 数字字符串照收，类型统一成 int
    with pytest.raises(RpcError) as e:
        s.apply({"limit": "很多"})
    assert e.value.code == "bad_request" and e.value.extra.get("param") == "limit"
    assert clamp_page("limit", -5, 500) == 1 and clamp_page("limit", 10 ** 9, 500) == 500


async def test_history_negative_limit_does_not_read_whole_table(app):
    sid = app.session_store.new_session("side")
    for i in range(6):
        app.session_store.add_message(sid, "user", f"第 {i} 条", created_at=100.0 + i)
    page = await rpc(app).call("chat.history", {"session_id": sid, "limit": -1}, None)
    assert len(page["messages"]) == 1  # 钳到下限 1，不是整库
    ok = await rpc(app).call("chat.history", {"session_id": sid, "limit": 10 ** 9}, None)
    assert len(ok["messages"]) == 6  # 上界内照常给全


# ---------- 4) runs.stop：先校 kind、二次调用确定 ----------

async def test_stop_twice_returns_the_same_result(app):
    wf_row(app, "wf_twice")
    r = rpc(app)
    first = await r.call("runs.stop", {"kind": "workflow", "key": "wf_twice"}, None)
    second = await r.call("runs.stop", {"kind": "workflow", "key": "wf_twice"}, None)
    assert first == second == {"status": "cancelled"}
    assert app.db.one("SELECT status FROM wf_runs WHERE run_id='wf_twice'")["status"] == "cancelled"


async def test_stop_twice_on_a_disappeared_thing_replays_first_result(app):
    """停完就从登记表里消失的那几种（命令 / 浏览器 / 手机）：第二次 stop 由网关回第一次的结果，不再 not_found。"""
    calls: list[str] = []

    async def gone_after_first(p: dict, conn):
        calls.append(p["key"])
        if len(calls) > 1:
            raise RpcError("not_found", "第二次已经没了")
        return {"status": "stopping"}

    r = rpc(app)
    r.register([Route("t6.once", gone_after_first, owner="B6", kind="write", idempotent_on=("key",))])
    assert await r.call("t6.once", {"key": "a"}, None) == {"status": "stopping"}
    assert await r.call("t6.once", {"key": "a"}, None) == {"status": "stopping"}  # 重放：处理函数没再跑
    assert calls == ["a"]
    with pytest.raises(RpcError) as e:  # 另一个 key 不重放，照常走处理函数
        await r.call("t6.once", {"key": "b"}, None)
    assert e.value.code == "not_found" and calls == ["a", "b"]


async def test_stop_checks_kind_before_idempotent_stop(app):
    """kind 拼错时即使 key 停过也回 bad_request（先校 kind，再谈幂等）。"""
    wf_row(app, "wf_kind_first")
    r = rpc(app)
    await r.call("runs.stop", {"kind": "workflow", "key": "wf_kind_first"}, None)
    with pytest.raises(RpcError) as e:
        await r.call("runs.stop", {"kind": "workflo", "key": "wf_kind_first"}, None)
    assert e.value.code == "bad_request"


# ---------- 5) 同一秒多条：复合游标不重不漏 ----------

async def test_same_second_paging_has_no_gap_and_no_dup(app):
    sid = app.session_store.new_session("side")
    ids = [app.session_store.add_message(sid, "user", f"同一秒第 {i} 条", created_at=100.0) for i in range(10)]
    seen: list[str] = []
    before, pages = None, 0
    while pages < 20:
        page = app.session_store.history(sid, limit=3, include_compacted=True, before=before)
        pages += 1
        if not page:
            break
        seen.extend(r["message_id"] for r in page)
        before = page[0]["message_id"]
    assert len(seen) == 10 and len(set(seen)) == 10  # 不重不漏
    assert sorted(seen) == sorted(ids) and pages <= 5  # 3 + 3 + 3 + 1，再一页空（收尾）


async def test_same_second_paging_through_the_rpc(app):
    sid = app.session_store.new_session("side")
    ids = [app.session_store.add_message(sid, "user", f"同一秒第 {i} 条", created_at=200.0) for i in range(10)]
    r, before, got = rpc(app), None, []
    for _ in range(20):
        page = await r.call("chat.history", {"session_id": sid, "limit": 3, "before": before}, None)
        msgs = [m for m in page["messages"] if m["role"] == "user"]
        if not msgs:
            break
        got.extend(m["message_id"] for m in msgs)
        if not page["has_more"]:
            break
        before = msgs[0]["message_id"]
    assert sorted(got) == sorted(ids) and len(set(got)) == 10


# ---------- 6) before 查不到 → not_found（不退回第一页） ----------

async def test_history_unknown_cursor_raises(app):
    sid = app.session_store.new_session("side")
    app.session_store.add_message(sid, "user", "只有一条")
    with pytest.raises(KeyError):
        app.session_store.history(sid, limit=10, include_compacted=True, before="msg_deleted_xyz")


async def test_history_unknown_cursor_is_not_found_over_rpc(app):
    sid = app.session_store.new_session("side")
    app.session_store.add_message(sid, "user", "只有一条")
    with pytest.raises(RpcError) as e:
        await rpc(app).call("chat.history", {"session_id": sid, "before": "msg_deleted_xyz"}, None)
    assert e.value.code == "not_found"  # 不是「静静回第一页」


async def test_history_cursor_of_another_session_is_not_found(app):
    mine, other = app.session_store.new_session("side"), app.session_store.new_session("side")
    app.session_store.add_message(mine, "user", "我的")
    alien = app.session_store.add_message(other, "user", "别人的")
    with pytest.raises(KeyError):
        app.session_store.history(mine, limit=10, include_compacted=True, before=alien)


# ---------- 契约覆盖面与交接（聊天 / 审批归块 2） ----------

async def test_contract_is_declared_on_owned_routes(app):
    r = rpc(app)
    for name in ("runs.status", "runs.stop", "runs.reorder", "core.status", "chat.history"):
        assert r.route(name).params_schema is not None, name
    assert r.route("runs.stop").auth_policy == "owner_device"
    assert r.route("runs.stop").idempotent_on == ("kind", "key", "job_id")  # 同一 kind+key、不同 job 是两件
    gaps = r.contract_gaps()
    assert "runs.stop" not in gaps["params_schema"] and "core.status" not in gaps["params_schema"]
    # 契约层挂了全表：406 条有契约（严格名单之外是宽松档），只剩 16 个静态扫不全的方法没有契约
    assert "chat.stream" not in gaps["params_schema"] and "approvals.list" not in gaps["params_schema"]
    assert gaps["params_schema"] == sorted(OPAQUE)


async def test_auth_policy_is_enforced_centrally(app):
    wf_row(app, "wf_auth")
    with pytest.raises(RpcError) as e:
        await rpc(app).call("runs.stop", {"kind": "workflow", "key": "wf_auth"}, conn_not_a_device())
    assert e.value.code == "forbidden"
    assert app.db.one("SELECT status FROM wf_runs WHERE run_id='wf_auth'")["status"] == "running"


async def test_read_routes_still_work_with_no_params(app):
    """契约不是拦路虎：正常请求照旧。"""
    from pam.entry.status_rpc import prime_relay

    prime_relay(app, True)  # 不去探真的模型 provider
    r = rpc(app)
    assert (await r.call("core.status", {}, None))["core_id"]
    assert "items" in await r.call("chat.delegated", {}, None)  # 没声明契约的路由照旧（chat.* 归块 2）
    sid = app.session_store.new_session("side")
    assert (await r.call("chat.history", {"session_id": sid, "limit": 50}, None))["messages"] == []
    assert (await r.call("chat.history", {"session_id": None}, None)) is not None  # 主聊天：session_id 显式 null 照收


# ---------- R2 复核回补：全路由覆盖面（底表 = proto/methods.json） ----------

ROOT = __import__("pathlib").Path(__file__).resolve().parents[2]
OPAQUE = {  # methods.json 里 params 是 null 的 16 个：处理函数把 params 整个交给静态扫不到的代码，不生成契约
    "desktop.configure", "desktop.sleep", "desktop.status", "desktop.wake", "memory.flush", "sessions.claim", "sessions.push",
    "sessions.release", "sessions.renew", "sessions.snapshot", "tools.ack", "tools.approve", "tools.call", "tools.cancel",
    "tools.list", "tools.resume",
}


def _methods_json() -> dict:
    import json

    return {m["name"]: (tuple(m["params"]) if m["params"] is not None else None)
            for m in json.loads((ROOT / "proto" / "methods.json").read_text(encoding="utf-8"))["methods"]}


async def test_annual_usage_is_a_read_only_client_method(app):
    """两种发行版都公开无参数的年度用量查询，结果只包含计量和覆盖范围。"""
    import json

    route = rpc(app).route("annual_report.usage")
    assert route is not None and (route.kind, route.audience) == ("read", "client")
    assert route.params_schema is not None and route.params_schema.apply({}) == {}
    for filename in ("methods.json", "methods.nogroup.json"):
        methods = json.loads((ROOT / "proto" / filename).read_text(encoding="utf-8"))["methods"]
        entry = next(m for m in methods if m["name"] == route.name)
        assert (entry["owner"], entry["kind"], entry["audience"], entry["params"]) == (
            route.owner, route.kind, route.audience, [],
        )
        assert entry["returns"] == [
            "agents", "business_status", "cost_usd", "coverage", "empty", "estimated_tokens",
            "long_context_sessions", "measured_tokens", "note", "ok", "scanned_at", "sessions", "source_policy", "timezone",
            "tokens_total", "unmetered_sessions", "unpriced_tokens", "year",
        ]


async def test_generated_params_match_methods_json():
    """底表是生成文件，SSOT 是 proto/methods.json：漂了就红（重生成：PAM_CONTRACT_WRITE=1 … -k generated_params）。"""
    import os

    from pam.base import route_params

    want = _methods_json()
    if os.environ.get("PAM_CONTRACT_WRITE"):
        path = __import__("pathlib").Path(route_params.__file__)
        path.write_text(_render_route_params(path.read_text(encoding="utf-8").split("PARAMS:", 1)[0], want), encoding="utf-8")
    assert route_params.PARAMS == want, "proto/methods.json 变了：重新生成 core/src/pam/base/route_params.py"


ANNOTATION = ": dict[str, tuple[str, ...] | None] = {\n"  # 生成文件 PARAMS 那一行的类型注解（重生成时补回）


def _render_route_params(head: str, params: dict) -> str:
    """按生成文件的格式渲染（名称排序、一行一个方法、单元素带尾逗号）：只在 PAM_CONTRACT_WRITE 下用。"""
    import json

    def one(p):
        if p is None:
            return "None"
        if not p:
            return "()"
        inner = ", ".join(json.dumps(k, ensure_ascii=False) for k in p)
        return f"({inner},)" if len(p) == 1 else f"({inner})"

    body = "".join(f"    {json.dumps(n, ensure_ascii=False)}: {one(v)},\n" for n, v in sorted(params.items()))
    # head 停在 "PARAMS:" 之前（含类型注解之前的空行）：注解这一行由这里补全，否则重生成出来的文件是语法错误
    return head + "PARAMS" + ANNOTATION + body + "}\n"


async def test_every_method_has_a_contract(app):
    """覆盖面：422 条路由里只有 16 个静态扫不全的没契约（契约层从 methods.json 生成，不是手写），其余 406 条都拒未知键。"""
    r = rpc(app)
    gaps = set(r.contract_gaps()["params_schema"])
    assert gaps == OPAQUE, sorted(gaps - OPAQUE)
    assert sum(1 for x in r.routes() if x.params_schema is not None) == len(r.routes()) - len(OPAQUE)


async def test_strict_methods_reject_unknown_keys(app):
    """严格名单（STRICT_METHODS + 显式声明）：多一个键就 bad_request（不执行处理函数，纯契约层）。"""
    from pam.entry.rpc import STRICT_METHODS

    r = rpc(app)
    strict = {x.name for x in r.routes() if x.params_schema is not None and x.params_schema.strict}
    assert set(STRICT_METHODS) <= strict, sorted(set(STRICT_METHODS) - strict)  # 别的块可以自己再声明严格路由
    for route in r.routes():
        if route.params_schema is None or not route.params_schema.strict:
            continue
        with pytest.raises(RpcError) as e:
            route.params_schema.apply({"t6_bogus_key": 1})
        assert e.value.code == "bad_request" and e.value.extra.get("param") == "t6_bogus_key", route.name


async def test_generated_methods_are_loose_and_keep_unknown_keys(app):
    """宽松档（proto 自动生成的其余方法）：未知键原样交给处理函数，不误拒内部合法调用（phone 的 action 这类）。"""
    r = rpc(app)
    loose = [x for x in r.routes() if x.params_schema is not None and not x.params_schema.strict]
    assert len(loose) > 380  # 覆盖面：除了严格名单和 16 个扫不全的，其余都挂着宽松契约
    for route in loose:
        got = route.params_schema.apply({"t6_bogus_key": 1})
        assert got.get("t6_bogus_key") == 1, route.name


async def test_known_key_type_still_checked_on_loose_methods(app):
    """宽松 ≠ 不管：已声明的键给了错类型照样 bad_request（带参数名），只是不再拿 proto 列表当白名单。"""
    r = rpc(app)
    schema = r.route("chat.history").params_schema  # 显式声明（类型强校）
    with pytest.raises(RpcError) as e:
        schema.apply({"limit": {}})
    assert e.value.code == "bad_request" and e.value.extra.get("param") == "limit"
    loose = r.route("sessions.list").params_schema  # 自动生成的宽松档
    assert loose.strict is False and loose.apply({"limit": 10, "t6_bogus_key": 1})["limit"] == 10


async def test_chat_stream_typo_key_is_rejected(app):
    """C6-01 的原始反例：sessionid 少一个下划线。契约层就拦下来了，消息一条也没进库（不必改 chat_rpc.py）。"""
    r = rpc(app)
    before = app.db.one("SELECT COUNT(*) AS n FROM messages")["n"]
    with pytest.raises(RpcError) as e:
        await r.call("chat.stream", {"sessionid": "side-abc", "text": "晚上八点提醒我"}, None)
    assert e.value.code == "bad_request" and e.value.extra.get("param") == "sessionid"
    assert app.db.one("SELECT COUNT(*) AS n FROM messages")["n"] == before


async def test_approvals_list_limit_is_clamped(app):
    """C6-10 落到审批列表：limit=-1 / 10**9 都被钳进 [1,200]，不再把整库拉出来（payload 脱敏与权限对齐仍归块 2）。"""
    r = rpc(app)
    schema = r.route("approvals.list").params_schema
    assert schema.apply({"limit": -1})["limit"] == 1
    assert schema.apply({"limit": 10 ** 9})["limit"] == 200
    assert schema.apply({"session_id": "main"})["limit"] == 50
    got = await r.call("approvals.list", {"session_id": "main", "limit": -1}, None)
    assert isinstance(got["approvals"], list)


async def test_keys_the_static_scan_missed_are_still_accepted(app):
    """底表漏收、但处理函数真的收的键（turn_queue 整组透传 / wrap(lambda p: …)）：EXTRA_KEYS 补着，不会误拒。"""
    from pam.entry.rpc import EXTRA_KEYS

    r = rpc(app)
    for method, keys in EXTRA_KEYS.items():
        for k in keys:
            assert k in r.route(method).params_schema.known(), (method, k)
    assert r.route("bots.list").params_schema.apply({"include_archived": True}) == {"include_archived": True}


# ---------- R2 复核回补：0 个 internal（坏参数一律 bad_request） ----------

FUZZ_VALUES = [10 ** 19, -1, "-1", {}, [], True]


async def test_bad_limit_never_becomes_internal(app):
    """R2 实测漏网的两条：sessions.list{"limit":10**19} → IntegrityError、usage.stats → OverflowError。
    call_text 现在把 ValueError / TypeError / OverflowError / sqlite3.Error 全映射 bad_request，带参数名。"""
    r = rpc(app)
    for method in ("sessions.list", "usage.stats", "tasks.runs", "chat.history", "runs.stop", "approvals.list", "goals.list"):
        for v in FUZZ_VALUES:
            try:
                await r.call(method, {"limit": v}, None)
            except RpcError as e:
                assert e.code != "internal", (method, v, e.code)
                assert e.code in ("bad_request", "not_found", "forbidden", "not_queued", "module_disabled"), (method, v, e.code)
            except Exception as e:  # noqa: BLE001  —— 非 RpcError 逃出来就等于网关会回 internal
                raise AssertionError(f"{method} limit={v!r} 冒成 {type(e).__name__}: {e}") from e


async def test_wrong_param_shape_never_becomes_internal(app):
    """每个方法 × 几种坏入参：params 不是对象、键是对象、值是对象。0 internal。"""
    r = rpc(app)
    for method in ("chat.history", "sessions.list", "runs.stop", "core.status", "approvals.list"):
        for params in ("x", [1, 2], {"session_id": {}}, {"limit": {}}, {"kind": {}}):
            try:
                await r.call(method, params, None)
            except RpcError as e:
                assert e.code != "internal", (method, params, e.code)
            except Exception as e:  # noqa: BLE001
                raise AssertionError(f"{method} params={params!r} 冒成 {type(e).__name__}: {e}") from e


# ---------- R2 复核回补：幂等键含 job_id；queued 真生效 ----------

async def test_idempotent_key_includes_job_id(app):
    """同一个 kind+key、不同 job_id 是两件：第二件不被上一件的结果吞掉（重放只在三个键都一样时命中）。"""
    calls: list[tuple] = []

    async def echo(p: dict, conn):
        calls.append((p["kind"], p["key"], p.get("job_id")))
        return {"status": "cancelled", "job_id": p.get("job_id") or ""}

    r = rpc(app)
    r.register([Route("t6.echo", echo, owner="B6", kind="write", idempotent_on=("kind", "key", "job_id"))])
    a1 = await r.call("t6.echo", {"kind": "loop", "key": "k", "job_id": "j1"}, None)
    a2 = await r.call("t6.echo", {"kind": "loop", "key": "k", "job_id": "j1"}, None)  # 同一次请求重发 → 重放
    b = await r.call("t6.echo", {"kind": "loop", "key": "k", "job_id": "j2"}, None)  # 另一件 → 必须真跑
    assert a1 == a2 and b["job_id"] == "j2"
    assert calls == [("loop", "k", "j1"), ("loop", "k", "j2")]


async def test_runs_stop_replays_only_for_the_same_request(app, monkeypatch):
    from pam.jobs import control

    seen: list[tuple] = []
    monkeypatch.setattr(control, "cancel_queued", lambda app_, kind, key, job_id="": seen.append((kind, key, job_id)) or None)
    wf_row(app, "wf_jobid")
    r = rpc(app)
    first = await r.call("runs.stop", {"kind": "workflow", "key": "wf_jobid", "job_id": "job_a"}, None)
    again = await r.call("runs.stop", {"kind": "workflow", "key": "wf_jobid", "job_id": "job_a"}, None)
    other = await r.call("runs.stop", {"kind": "workflow", "key": "wf_jobid", "job_id": "job_b"}, None)
    assert first == again == other == {"status": "cancelled"}
    assert seen == [("workflow", "wf_jobid", "job_a"), ("workflow", "wf_jobid", "job_b")]  # 第一次与 job_b 各真跑一次，中间那次是重放


async def test_runs_stop_queued_false_skips_both_queued_paths(app, monkeypatch):
    """queued=false = 只停在跑的那件：登记表取消与闸门取消两条路都不走（CONTRACT runs.stop 的 queued 语义）。"""
    from pam.jobs import control
    import pam.entry.runs_rpc as runs_mod

    called: list[str] = []
    monkeypatch.setattr(control, "cancel_queued", lambda *a, **k: called.append("registry") or None)
    monkeypatch.setattr(runs_mod, "gate_of", lambda app_: type("G", (), {"queued": lambda *a: called.append("gate") or True,
                                                                       "cancel": lambda *a: True})())
    wf_row(app, "wf_queued_flag")
    r = rpc(app)
    out = await r.call("runs.stop", {"kind": "workflow", "key": "wf_queued_flag", "queued": False}, None)
    assert out == {"status": "cancelled"} and called == []  # 两条排队路都没走，直接停运行
    await r.call("runs.stop", {"kind": "workflow", "key": "wf_queued_flag"}, None)  # 已经停过：重放，不再进排队路
    assert called == []


async def test_phone_approve_keeps_action_key(app):
    """R2 回归钉死：Driver.tap 发 phone.task.approve 时带 action（proto/methods.json 没列这个键）。
    宽松档必须把它原样交给处理函数——既不拒（strict 会拒），也不丢（丢了处理函数就收不到点了哪里）。"""
    schema = rpc(app).route("phone.task.approve").params_schema
    assert schema.strict is False
    got = schema.apply({"run_token": "tok", "risk": "money", "action": {"type": "tap", "ref": "@e2", "label": "去结算"}})
    assert got["action"] == {"type": "tap", "ref": "@e2", "label": "去结算"} and got["run_token"] == "tok"
