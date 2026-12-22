# Group 构建变体（PAM_GROUP = 0 / 1，默认 1，conf/group_variant.py）：整组 Group 功能在**装配层**消失。
#
# 要守住的两件事：
#   1) PAM_GROUP=0 时：模块清单里没有那 5 个模块、它们的 RPC 全是 unknown_method（不是 module_disabled、不是 403）、
#      /v1/shared/* 与两个 /member 入口 404、owns.events 的事件不发、devices.list 不带任何成员 / 团队字段、
#      onboarding.* 一字不变；而一组功能的「消失」必须能由 proto/methods.json 对账出来，不许手抄名单。
#   2) 默认（PAM_GROUP=1）行为逐字节不变：清单 / 域表 / 路由 / 事件归属全等于不装这个开关之前。
# 默认那一侧由既有用例把守（tests/test_modules.py、tests/group/test_review*.py、tests/test_contract_sync.py），
# 这里只补「开关本身」与两边的差集。
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from conftest import close_app, drain_probes, gw_tasks
from test_lan_login import client  # noqa: F401  （网关 + TestClient 夹具：默认构建那一侧用）
from pam.app import App
from pam.base.rpc_base import RpcError
from pam.conf import group_variant
from pam.conf.config import load_config
from pam.entry.gateway import Gateway
from pam.entry.rpc import DOMAINS, Rpc, domains
from pam.entry import files_http
from pam.modules import load_registry

ROOT = Path(__file__).resolve().parents[2]
PROTO = ROOT / "proto"
PROTO_METHODS = [m["name"] for m in json.loads((PROTO / "methods.json").read_text(encoding="utf-8"))["methods"]]
GROUP_METHODS = frozenset(m for m in PROTO_METHODS if group_variant.owns_rpc(m))
"""Group 拥有的方法名：从 proto/methods.json 按注册表（REGISTRY.toml 的 owns.rpc）展开，不手抄、也不按前缀扣。
= team.* 3 + member.* 8 + audit.list + projects（REGISTRY 里 10 条精确名）+ iterations.* 6 + sessions.read
  + reviews.* 9 + shares.* 3 + sync.* 4 = 45 个。前缀口径会多算 projects.list / rekey / versions（云电脑页的）
且漏算 audit.list / sessions.read，所以这里只认 owns.rpc —— 与 ops/ci/gen_nogroup_contract.py 同一口径。"""
GROUP_EVENTS = frozenset(group_variant.owns("events"))
MEMBER_FIELDS = frozenset({"member_id", "role", "team_id", "project_roles", "member_status"})


class Conn:
    def __init__(self, platform="android", node_id="phone1"):
        self.who = {"platform": platform, "node_id": node_id}


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


# ---------------------------------------------------------------- 夹具
@pytest.fixture
def nogroup(monkeypatch):
    monkeypatch.setenv(group_variant.ENV, "0")


@pytest.fixture
def nogroup_app(nogroup, tmp_path, fake_llm):
    """PAM_GROUP=0 的一份 App：装配点（load_registry / Rpc / make_app / event_ok）都在构造之后才读开关，
    所以环境变量在构造之前设好，装出来的就是 nogroup 构建。"""
    cfg = load_config(tmp_path / "pam")
    cfg.include_machine_status = False
    cfg.auto_login = True
    cfg.approval_timeout_s = 5
    cfg.relay_auto = False
    a = App(cfg, llm=fake_llm)
    fake_llm.ledger = a.ledger
    a.init()
    a.ws.flush()
    yield a
    drain_probes(a)
    close_app(a)


@pytest.fixture
async def nogroup_http(nogroup_app, tmp_path):
    web = tmp_path / "webdist"
    web.mkdir()
    (web / "index.html").write_text("<html>pam web</html>", encoding="utf-8")
    gw = Gateway(nogroup_app, web)
    wa = gw.make_app()
    cl = TestClient(TestServer(wa))
    await cl.start_server()
    cl.gw = gw
    yield cl
    for t in list(gw_tasks()):
        t.cancel()
    await cl.close()


# ---------------------------------------------------------------- 开关本身
@pytest.mark.parametrize("raw,expected", [("", True), ("1", True), ("0", False), (" 0 ", False), (" 1 ", True)])
def test_switch_values(monkeypatch, raw, expected):
    monkeypatch.setenv(group_variant.ENV, raw)
    assert group_variant.current() is expected


@pytest.mark.parametrize("raw", ["yes", "true", "false", "2", "-1", "on", "off", "00"])
def test_switch_illegal_value_raises(monkeypatch, raw):
    """非法值报错，不猜：把 "true" 当开、把 "0 " 之外的东西当关，都是静默改了构建内容。"""
    monkeypatch.setenv(group_variant.ENV, raw)
    with pytest.raises(group_variant.GroupVariantError):
        group_variant.current()


def test_switch_summary_shape():
    assert group_variant.summary() == {"group": group_variant.current()}


# ---------------------------------------------------------------- 1) 模块清单
def test_default_registry_keeps_the_five():
    ids = {s.id for s in load_registry()}
    assert set(group_variant.GROUP_MODULES) <= ids


def test_nogroup_registry_drops_the_five(nogroup):
    ids = {s.id for s in load_registry()}
    assert not (ids & set(group_variant.GROUP_MODULES))
    assert len(ids) == len({s.id for s in load_registry()})


def test_nogroup_modules_list_and_enabled(nogroup_app):
    listed = nogroup_app.modules.public()
    assert not (set(listed) & set(group_variant.GROUP_MODULES)), "modules.list 里还有 Group 模块"
    for mid in group_variant.GROUP_MODULES:
        assert nogroup_app.modules.enabled(mid) is False
    # 用户以前打开过也不算：这一份构建里根本没有那组功能（不是「用户选择关着」）
    nogroup_app.db.kv_set("modules.overrides", json.dumps({mid: True for mid in group_variant.GROUP_MODULES}))
    nogroup_app.modules._cache = (0.0, {})
    for mid in group_variant.GROUP_MODULES:
        assert nogroup_app.modules.enabled(mid) is False


def test_nogroup_does_not_assemble_iteration_pipeline(nogroup_app):
    """iteration 是 Group 的 5 个模块之一：它带的后台活（归档 / 检查点 / 渲染 / 入账排队）根本不装。"""
    assert nogroup_app.ingestion is None
    assert group_variant.owns("jobs") == () and group_variant.owns("job_ids") == ()  # 登记表里这 5 个模块没有后台作业


# ---------------------------------------------------------------- 2) RPC 域
def test_nogroup_domains_drops_the_five(monkeypatch):
    assert domains() == DOMAINS  # 默认构建：域表逐条不变
    monkeypatch.setenv(group_variant.ENV, "0")
    names = [name for name, _ in domains()]
    assert not [n for n in names if n.split(".", 1)[0] in group_variant.GROUP_MODULES]
    assert len(names) == len(DOMAINS) - len(group_variant.GROUP_MODULES)


async def test_nogroup_group_methods_are_unknown_method(nogroup_app):
    table = rpc(nogroup_app)
    assert GROUP_METHODS, "从 methods.json 一个 Group 方法都没筛出来：注册表的 owns.rpc 或筛选函数坏了"
    for name in sorted(GROUP_METHODS):
        assert table.route(name) is None, f"{name} 在 nogroup 构建里还登记着"
        with pytest.raises(RpcError) as err:
            await table.call_text(name, {})
        assert err.value.code == "unknown_method", f"{name} 应回 unknown_method（不是 module_disabled / denied）"


async def test_default_group_methods_are_registered(app):
    """默认构建：方法表里都有（关着时由 owns.rpc 回 module_disabled，那是运行期开关，不是构建变体）。"""
    table = rpc(app)
    for name in sorted(GROUP_METHODS):
        assert table.route(name) is not None, f"{name} 默认构建里没登记"


def test_contract_guard_nogroup_is_full_minus_group(app, monkeypatch):
    """契约守卫：nogroup 的方法集合 == 全集减去 Group 那批，而「那批」由 proto/methods.json × 注册表算出，不手抄。"""
    full = set(rpc(app).route_names())
    monkeypatch.setenv(group_variant.ENV, "0")
    nogroup = set(rpc(app).route_names())
    removed = full - nogroup
    assert not (nogroup - full), "nogroup 里冒出了全集没有的方法"
    assert removed == set(GROUP_METHODS), f"多剔 / 少剔：{sorted(removed ^ set(GROUP_METHODS))}"
    assert removed <= set(PROTO_METHODS), "剔掉的方法必须都在 proto/methods.json 里"


def test_assembly_matches_the_generated_nogroup_contract(app, monkeypatch):
    """与契约产物对账（ng-contract 生成，这里只读）：PAM_GROUP=0 装配出来的方法集合 == proto/methods.nogroup.json，
    且 Group 集合 == 全集 − 该产物。产物不在就跳过（生成脚本在 ops/ci/gen_nogroup_contract.py）。"""
    path = PROTO / "methods.nogroup.json"
    if not path.exists():
        pytest.skip("proto/methods.nogroup.json 还没生成：python3 ops/ci/gen_nogroup_contract.py")
    want = {m["name"] for m in json.loads(path.read_text(encoding="utf-8"))["methods"]}
    monkeypatch.setenv(group_variant.ENV, "0")
    got = set(rpc(app).route_names())
    assert got == want, f"多出（不该装配）：{sorted(got - want)}；少了（该装配）：{sorted(want - got)}"
    assert set(GROUP_METHODS) == set(PROTO_METHODS) - want


def test_group_event_set_matches_the_generated_contract():
    """事件侧同一份对账：Group 事件集合 == proto/events.json − proto/events.nogroup.json。"""
    path = PROTO / "events.nogroup.json"
    if not path.exists():
        pytest.skip("proto/events.nogroup.json 还没生成：python3 ops/ci/gen_nogroup_contract.py")
    full = {e["name"] for e in json.loads((PROTO / "events.json").read_text(encoding="utf-8"))["events"]}
    nogroup = {e["name"] for e in json.loads(path.read_text(encoding="utf-8"))["events"]}
    assert set(GROUP_EVENTS) == full - nogroup, f"事件口径不一致：{sorted(set(GROUP_EVENTS) ^ (full - nogroup))}"


# ---------------------------------------------------------------- 3) HTTP：一条路由都不减，Group 分支在处理器里
def _http_paths(group: bool) -> set[str]:
    """只挂 files_http 这一面的路由，取路径集合（不建 App：FilesHttp 构造只存 db/ws/cfg 三份引用）。"""

    class FakeApp:
        db = ws = cfg = artifacts = modules = None

    wa = web.Application()
    files_http.add_routes(wa.router, FakeApp(), group=group)
    return {r.canonical for r in wa.router.resources()}


def test_nogroup_http_router_is_identical():
    """无 Group 版**一条路由都不减**（变体契约：proto/http.nogroup.json 与 http.json 逐字相同 = 0 删）：
    /v1/shared/{token} 三条是 0.6.1 产物分享与 Group 只读链接共用的入口，注销它们会让产物分享一起 404；
    /v1/artifacts/{id}/member、/v1/files/{id}/member 是 zip 里单个成员的流式下载，属个人功能。"""
    off, on = _http_paths(False), _http_paths(True)
    assert off == on, f"nogroup 少了 {sorted(on - off)}，多了 {sorted(off - on)}"
    for path in ("/v1/shared/{token}", "/v1/shared/{token}/", "/v1/shared/{token}/{tail}",
                 "/v1/artifacts/{id}/member", "/v1/files/{id}/member"):
        assert path in off, f"{path} 在无 Group 版里也得挂着"


async def test_nogroup_shared_prefix_falls_through_to_the_artifact_share(nogroup_http):
    """不给 Group token 时 /v1/shared/ 落到 0.6.1 产物分享那条处理器：它自己的 404（空体），
    与「这个前缀没挂路由」的网关 404（JSON {"error":{"code":"not_found","message":"没有这个接口"}}）能分开。"""
    resp = await nogroup_http.get("/v1/shared/not-a-group-token")
    assert resp.status == 404
    assert (await resp.text()) == "", "应落到 0.6.1 产物分享的 404（空体），不是网关「没有这个接口」"
    assert "没有这个接口" not in (await resp.text())


def test_nogroup_group_share_link_is_never_group_owned(nogroup_app):
    """PAM_GROUP=0 时 is_group_link 恒 false（share_sync 这一组功能在这个构建里根本不存在），
    即使库里有一条还能用的项目级链接、用户以前把 share_sync 打开过 —— 于是那条 token 落到产物分享分支。"""
    from pam.entry import shared_router
    from pam.share_sync import links

    links.ensure_schema(nogroup_app.db)
    tok = links.create_link(nogroup_app.db, "prj1")["tok"]
    assert links.resolve(nogroup_app.db, tok) is not None, "链接本身是有效的"
    nogroup_app.db.kv_set("modules.overrides", json.dumps({"share_sync": True}))
    nogroup_app.modules._cache = (0.0, {})
    assert nogroup_app.modules.enabled("share_sync") is False
    assert shared_router.is_group_link(nogroup_app, tok) is False


def test_default_build_group_share_link_owner(app):
    """默认构建：同一条链接在 share_sync 打开时归 Group（口径与改之前逐字一致）。"""
    from pam.entry import shared_router
    from pam.share_sync import links

    links.ensure_schema(app.db)
    tok = links.create_link(app.db, "prj1")["tok"]
    app.db.kv_set("modules.overrides", json.dumps({"share_sync": True}))
    app.modules._cache = (0.0, {})
    assert app.modules.enabled("share_sync") is True
    assert shared_router.is_group_link(app, tok) is True


async def test_nogroup_health_features(nogroup_http):
    resp = await nogroup_http.get("/v1/health")
    assert resp.status == 200
    body = await resp.json()
    assert body["features"] == {"group": False}
    # 只加不删：原来那些公开键照旧都在
    assert {"ok", "core_id", "role", "proto", "min_proto", "auto_login"} <= set(body)


async def test_default_health_features_true(client):  # noqa: F811  （client 是 test_lan_login 的夹具）
    """默认构建：features.group = true，其余键照旧（client 夹具 = test_lan_login 的网关）。"""
    resp = await client.get("/v1/health")
    body = await resp.json()
    assert body["features"] == {"group": True}


# ---------------------------------------------------------------- 4) 事件
def test_nogroup_group_events_are_not_emitted(nogroup_app):
    assert GROUP_EVENTS >= {"project.updated", "review.started", "review.updated", "review.done", "iteration.recorded", "sync.state"}
    for name in sorted(GROUP_EVENTS):
        assert nogroup_app.modules.event_ok(name) is False, f"{name} 在 nogroup 构建里还发"
        ev = nogroup_app.bus.emit(name, {"probe": 1})
        assert ev.get("muted") is True and ev.get("seq") is None, f"{name} 还落了事件表"
    # 别的事件照旧
    assert nogroup_app.modules.event_ok("tasks.updated") is True


def test_default_group_events_are_gated_by_module_switch(app):
    """默认构建：事件归属照旧来自注册表（Group 模块默认关着 → 它们的事件此刻也不发，那是运行期开关的口径）。"""
    for name in sorted(GROUP_EVENTS):
        assert app.modules._owner("events", name) in group_variant.GROUP_MODULES, f"{name} 归属变了"


# ---------------------------------------------------------------- 5) 设备页不带成员字段
async def test_nogroup_devices_list_has_no_member_fields(nogroup_app):
    nogroup_app.auth.upsert_device("mac1", "macos", "我的 Mac")
    out = await rpc(nogroup_app).call("devices.list", {}, Conn())
    assert out["devices"], "设备表里应该有刚登记的那台"
    keys = set().union(*(set(d) for d in out["devices"]))
    assert not (keys & MEMBER_FIELDS), f"devices.list 里带了成员 / 团队字段：{sorted(keys & MEMBER_FIELDS)}"
    assert {"node_id", "name", "platform", "online", "last_seen_at", "approved"} <= keys


# ---------------------------------------------------------------- 6) 用户引导完全不变
async def test_nogroup_onboarding_still_serves(nogroup_app):
    state = await rpc(nogroup_app).call("onboarding.state", {}, Conn())
    assert set(state) == {"version", "answered", "completed", "completed_at"}
    assert state["completed"] is False
    completed = await rpc(nogroup_app).call("onboarding.complete", {}, Conn())
    assert completed["completed"] is True and completed["completed_at"]


# ---------------------------------------------------------------- 构建标识下发
def test_nogroup_client_config_features(nogroup_app):
    from pam.conf import client_config

    snap = client_config.snapshot()
    assert snap["features"] == {"group": False}
    assert len(snap["rev"]) == 12  # rev 只跟 values 走：构建变体不参与，端上「配置变了吗」不受影响


def test_default_client_config_features(app):
    from pam.conf import client_config

    assert client_config.snapshot()["features"] == {"group": True}


# ---------------------------------------------------------------- 7) 老数据里的项目旁聊：无 Group 版按普通会话
def _legacy_project_session(app) -> str:
    """老数据目录里留下的项目旁聊会话：context 带 project_chat / project_id / project_root（项目那边已经不存在了）。"""
    return app.session_store.new_session("side", title="老项目旁聊",
                                         context={"project_chat": True, "project_id": "prj_old", "project_root": "/nope/prj_old"})


async def _wait_reply(app, sid: str, timeout_s: float = 10.0) -> dict:
    import asyncio

    for _ in range(int(timeout_s / 0.05)):
        row = app.db.one("SELECT role, content, meta FROM messages WHERE session_id=? AND role='assistant' ORDER BY rowid DESC", (sid,))
        if row:
            return row
        await asyncio.sleep(0.05)
    raise AssertionError("这一轮没有落库的回复")


async def test_nogroup_legacy_project_chat_session_is_ordinary(nogroup_app, fake_llm):
    """PAM_GROUP=0：老数据里带 context.project_chat 的会话**当普通会话处理** ——
    照常回一条消息，不 import pam.project.chat、不做项目授权判定、不把这轮绑成项目旁聊（meta 里没有 project_member）。"""
    sid = _legacy_project_session(nogroup_app)
    fake_llm.push("在，你说。")
    sys.modules.pop("pam.project.chat", None)  # 只盯这一次调用有没有把它拉回来（别的用例可能早 import 过）
    table = Rpc(nogroup_app, background=asyncio.ensure_future)
    res = await table.call("chat.stream", {"session_id": sid, "text": "在吗"}, Conn())
    assert res["session_id"] == sid and res["message_id"]
    row = await _wait_reply(nogroup_app, sid)
    assert row["content"] == "在，你说。"
    assert "pam.project.chat" not in sys.modules, "无 Group 版里发消息不该把 pam.project.chat 拉进来"
    import json as _json

    meta = _json.loads(row["meta"] or "{}")
    assert "project_member" not in meta and "project_id" not in meta, f"这一轮被当成项目旁聊了：{meta}"


async def test_default_legacy_project_chat_session_still_goes_through_project(app):
    """默认构建（有 Group）：同一条老会话照旧走项目授权 —— 三个 Group 模块没开就回 module_disabled（与改之前一致）。
    这一条同时证明上面那条不是「本来就不走项目分支」。"""
    sid = _legacy_project_session(app)
    sys.modules.pop("pam.project.chat", None)
    with pytest.raises(RpcError) as err:
        await Rpc(app, background=asyncio.ensure_future).call("chat.stream", {"session_id": sid, "text": "在吗"}, Conn())
    assert err.value.code == "module_disabled"
    assert "pam.project.chat" in sys.modules, "默认构建里这条路径本来就该走 pam.project.chat"


def test_nogroup_build_imports_no_group_package(tmp_path):
    """无 Group 版装配出来的进程里，pam.{team,project,iteration,review,share_sync}.* **一条都不在 sys.modules**
    （子进程验：本进程的 app 夹具是默认构建，import 过的模块收不回去）。这条守住「整组功能在装配层消失」
    的代码侧纯度 —— 以后谁在装配期又写了一行 `from ..project.x import y`，这里就红。"""
    import subprocess

    code = (
        "import sys\n"
        "from pam.app import App\n"
        "from pam.conf.config import load_config\n"
        "app = App(load_config(sys.argv[1]))\n"
        "bad = sorted(m for m in sys.modules if m.split('.')[0] == 'pam' and m.split('.')[1:2] and "
        "m.split('.')[1] in ('team', 'project', 'iteration', 'review', 'share_sync'))\n"
        "print('GROUP_MODULES:', bad)\n"
        "raise SystemExit(1 if bad else 0)\n"
    )
    env = {**os.environ, "PYTHONPATH": str(ROOT / "core" / "src"), "PAM_GROUP": "0",
           "PAM_HOME": str(tmp_path / "home"), "PAM_MIN_DISK_GB": "0", "PAM_DISK_TIERS": "0"}
    proc = subprocess.run([sys.executable, "-c", code, str(tmp_path / "cfg")], capture_output=True, text=True, timeout=300, env=env)
    assert proc.returncode == 0, f"无 Group 版装配时 import 了 Group 的包：\n{proc.stdout[-800:]}\n{proc.stderr[-2000:]}"
