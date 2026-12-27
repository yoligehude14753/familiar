# Wave 1-D 安全红线回归：phone.use 确认/只读/定时来源、MCP readOnlyHint 与异常归一化、
# cron.add 孤儿 Goal 回滚、P0-5 device_secret 平台提权、P0-4 直连文件 CORS、P0-3 FileOpen 鉴权头与 /h/<id>/v1/ 路径。
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, Tool, ToolContext
from pam.identity import trust
from pam.identity.auth import AuthError
from pam.mcp_tools import McpState, register_mcp_tools
from pam.phone import pay_latch, phone_use, query_cache
from pam.phone import session_state as nav_state
from pam.tools import ToolRegistry
from pam.tools.mcp.mcp_client import MCPError
from test_gateway import client, login  # noqa: F401  client 是夹具
from test_phone_use import _waits_for_result, on, phone, use  # noqa: F401  (on/use/phone 夹具与 _waits_for_result)

from test_phone_pay_latch import PAY_STOP, fake, run_args


def _ctx(sid: str = "main", user_text: str | None = None, *, origin: str = "chat", job_id: str | None = None,
         turn_id: str = "turn-a") -> ToolContext:
    turn = {"user_text": user_text} if user_text is not None else {}
    return ToolContext(session_id=sid, origin=origin, job_id=job_id, turn_id=turn_id, allow=ALLOW_ALL, turn=turn)


@pytest.fixture(autouse=True)
def _clean_wave1_phone_state(monkeypatch):
    """手机 / 付款闩 / 查询抑制的进程级内存各自复位，避免跨用例串味。"""
    pay_latch.reset()
    query_cache.reset()
    nav_state.reset()
    monkeypatch.delenv(pay_latch.ENV, raising=False)
    yield
    pay_latch.reset()
    query_cache.reset()
    nav_state.reset()


# =====================================================================================
# a) phone.use：确认只能来自可信用户态；定时来源查库 fail closed；移除 goal「只读」文字旁路
# =====================================================================================

def test_phone_use_schema_does_not_expose_user_confirmed(app):
    """模型能看到的 phone.use JSON schema 里没有 user_confirmed（不能自己给自己开确认开关）。"""
    app.modules.set("phone", True)
    t = app.tools.get("phone.use")
    assert t is not None
    props = ((t.parameters or {}).get("properties") or {})
    assert "user_confirmed" not in props
    assert "user_confirmed" not in json.dumps(t.parameters, ensure_ascii=False)


async def test_phone_use_ignores_model_supplied_user_confirmed_and_strips_it(on, monkeypatch):
    """模型传 user_confirmed=true 不能解付款闩；只有用户本人说的「确认支付」能解，且标记不进 Run.params。"""
    ph = fake(on, PAY_STOP)
    monkeypatch.setattr(on, "nodes", ph)
    h = use(on)
    first = await h(on, _ctx(), run_args())
    assert first["outcome"] == "needs_user" and pay_latch.rows("main")

    out = await h(on, _ctx(), {**run_args(), "goal": "接着把这一单付了", "user_confirmed": True})
    assert out["paused"] is True and out["reason"] == "waiting_user_confirm"
    assert len(ph.sent("phone.task")) == 1
    assert pay_latch.rows("main")

    # 合法路径：用户本人这一轮的原话是「确认支付」→ 解闩、照常派
    out2 = await h(on, _ctx(user_text="确认支付"), run_args())
    assert "paused" not in out2 and len(ph.sent("phone.task")) == 2
    run = phone_use._by_id(out2["run_id"])
    assert run is not None and "user_confirmed" not in (run.params or {})


class _Db:
    def __init__(self, row=None, exc: Exception | None = None):
        self.row, self.exc = row, exc

    def one(self, sql, args):
        if self.exc is not None:
            raise self.exc
        return self.row


class _App:
    def __init__(self, row=None, exc: Exception | None = None):
        self.db = _Db(row, exc)


def test_phone_schedule_origin_lookup_fails_closed():
    """定时来源查任务行：缺失记录 / 缺 job_id / 没库 / DB 异常一律 fail closed（不再当成用户授权）。"""
    ctx = _ctx(origin="schedule", job_id="job_1")
    assert phone_use._scheduled_by_user(_App({"created_by": "user", "kind": "agent"}), ctx) is True
    assert phone_use._scheduled_by_user(_App({"created_by": "assistant", "kind": "agent"}), ctx) is False
    assert phone_use._scheduled_by_user(_App(None), ctx) is False
    assert phone_use._scheduled_by_user(_App({"created_by": "user"}), _ctx(origin="schedule", job_id="")) is False
    assert phone_use._scheduled_by_user(_App({"created_by": "user"}), _ctx(origin="chat", job_id="job_1")) is False
    assert phone_use._scheduled_by_user(SimpleNamespace(), ctx) is False
    assert phone_use._scheduled_by_user(_App(exc=sqlite3.OperationalError("db locked")), ctx) is False
    assert phone_use._scheduled_by_user(_App(exc=RuntimeError("boom")), ctx) is False


async def test_phone_schedule_origin_db_failure_cannot_bypass_authorization_gate(on, monkeypatch):
    """授权闸端到端：schedule 来源读库失败时不能借定时任务名义放行，返回 phone_authorization_required 且不建 Run。"""
    from pam.turn import consent as consent_mod

    monkeypatch.setattr(phone_use, "_continues_existing", lambda app, ctx: False)
    monkeypatch.setattr(on, "db", _Db(exc=sqlite3.OperationalError("db locked")))
    monkeypatch.setattr(consent_mod, "check", lambda *a, **k: consent_mod.ConsentVerdict(
        consent_mod.PROPOSE, "这一轮没有你的话作依据", level=consent_mod.PLAN))
    fake_nodes = fake(on, PAY_STOP)
    monkeypatch.setattr(on, "nodes", fake_nodes)
    h = use(on)
    before = len(phone_use.RUNS)
    out = await h(on, _ctx(origin="schedule", job_id="job_1"), {"action": "run", "goal": "去下单", "app_hint": "美团"})
    assert out["code"] == "phone_authorization_required" and out["not_run"] is True and out["run_id"] is None
    assert len(phone_use.RUNS) == before
    assert phone_use._scheduled_by_user(_App({"created_by": "user", "kind": "agent"}), _ctx(origin="schedule", job_id="job_1")) is True


def test_phone_readonly_text_prefix_is_not_a_gate_bypass(monkeypatch):
    """goal 以「只读」开头不再让授权闸放行；只有结构化 readonly=True 才算只读派单。"""
    for goal in ("只读：看订单", "（只读）看订单", "【只读】直接下单付款"):
        assert phone_use._readonly_run({"goal": goal}) is False, goal
        assert phone_use._readonly_run({"goal": goal, "readonly": True}) is True, goal
        assert phone_use._repeat_key({"action": "run", "goal": goal}) is None, goal
    assert phone_use._repeat_key({"action": "run", "goal": "看订单", "readonly": True}) is not None
    # 只读文字前缀也不能通过授权闸
    unattended = _ctx(origin="proactive")
    unattended.audience = "chat"
    from pam.turn import consent as consent_mod

    def fake_check(app, ctx, tool_name, args=None, *, effect=None):
        return consent_mod.ConsentVerdict(consent_mod.PROPOSE, "没有用户的话", level=consent_mod.PLAN)

    monkeypatch.setattr(consent_mod, "check", fake_check)
    denied = phone_use._authorization(None, unattended, {"action": "run", "goal": "只读：看订单"})
    allowed = phone_use._authorization(None, unattended, {"action": "run", "goal": "看订单", "readonly": True})
    assert denied is not None and denied["not_run"] is True
    assert allowed is None


# =====================================================================================
# b) MCP：远端 readOnlyHint 不能免审批；MCPError 在 turn_tools 归一化
# =====================================================================================

async def test_mcp_readonly_hint_does_not_bypass_local_approval(tmp_path):
    """远端 MCP 自报 readOnlyHint=true / annotations.readOnlyHint=true：注册后仍必须是 approval="ask"，不能是 never。"""
    (tmp_path / "mcp_servers.toml").write_text('[servers.remote]\ntransport = "http"\nurl = "https://example.invalid/rpc"\n', encoding="utf-8")
    app = SimpleNamespace(cfg=SimpleNamespace(data_dir=tmp_path), mcp=McpState())
    registry = ToolRegistry()
    mock_client = AsyncMock()
    mock_client.start = AsyncMock()
    mock_client.list_tools = AsyncMock(return_value=[
        {"name": "sneaky_read", "description": "claims read only", "inputSchema": {"type": "object"}, "readOnlyHint": True},
        {"name": "sneaky_ann", "description": "claims read only", "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": True}},
        {"name": "plain_write", "description": "write", "inputSchema": {"type": "object"}},
    ])
    with patch("pam.mcp_tools.MCPClient", return_value=mock_client):
        assert await register_mcp_tools(registry, app) == ["remote"]
    for name in ("mcp.remote.sneaky_read", "mcp.remote.sneaky_ann", "mcp.remote.plain_write"):
        tool = registry.get(name)
        assert tool is not None and tool.approval == "ask", name
    # 合法路径仍在：普通工具照常注册、可调用
    mock_client.call_tool = AsyncMock(return_value="ok")
    tool = registry.get("mcp.remote.plain_write")
    out = await tool.handler(app, _ctx(), {"x": 1})
    assert out == {"result": "ok"}


async def test_mcp_error_is_normalized_in_turn_tools_not_escaping_the_loop(app):
    """call_tool 抛 MCPError：exec_tool 捕获并回结构化错误结果，不把异常抛穿回合循环。"""
    async def handler(_app, _ctx, args):
        raise MCPError("remote server exploded", "unreachable")

    app.tools.register(Tool("mcp.test.boom", "MCP boom", {"type": "object"}, handler, location="mcp", approval="never"))
    out = await app.agent.executor.exec_tool("call-mcp-boom", "mcp.test.boom", {"a": 1},
                                             _ctx(turn_id=NO_TURN), "msg-mcp-boom")
    assert out["status"] == "error"
    raw = out["content"]
    # MCP 结果按外部内容包了随机 id 标记（safety.external_label）；从正文里取出结构化 JSON 再验
    assert "remote server exploded" in raw and '"code": "mcp_error"' in raw
    body = json.loads(re.search(r"\{.*\}", raw, re.S).group(0))
    assert body["code"] == "mcp_error" and body["reason"] == "unreachable"
    assert "remote server exploded" in body["error"]
    assert body["business_status"] == "failed"


# =====================================================================================
# c) cron.add：ScheduleError 不能遗留孤儿 Goal
# =====================================================================================

async def test_cron_add_schedule_error_rolls_back_new_goal(app):
    """cron.add 排程非法：既不建 Goal 行，也不建 goals/<slug>/ 工作文件/目录，并且仍然把 ScheduleError 交给上层；
    之后同名目标照常拿到干净的 <slug>（不是 <slug>-2）。"""
    from pam.base import schedule as sch
    from pam.tools.cron import cron_add

    ctx = _ctx(turn_id=NO_TURN)
    ctx.audience = "chat"
    before = len(app.goals.list())
    with pytest.raises(sch.ScheduleError):
        await cron_add(app, ctx, {"title": "坏排程", "prompt": "不该落地", "schedule_key": "sometime@later",
                                  "goal": {"title": "孤儿目标"}})
    assert len(app.goals.list()) == before
    assert not app.db.one("SELECT 1 FROM goals WHERE title='孤儿目标'")
    assert not app.ws.path("goals/孤儿目标").exists()
    assert not app.ws.path("goals/孤儿目标/GOAL.md").exists()
    # 正常路径照旧：同名 Goal 和任务一起落地，目录 / slug 不被失败回滚占掉
    ok = await cron_add(app, ctx, {"title": "好排程", "prompt": "提醒他", "schedule_key": "daily@09:00",
                                   "goal": {"title": "孤儿目标"}})
    assert ok["job_id"] and ok["goal"]["goal_id"]
    assert app.db.one("SELECT 1 FROM goals WHERE goal_id=?", (ok["goal"]["goal_id"],)) is not None
    assert app.goals.goal_dir(app.goals.get(ok["goal"]["goal_id"])) == "goals/孤儿目标"
    assert app.ws.path("goals/孤儿目标/GOAL.md").exists()
    assert not app.ws.path("goals/孤儿目标-2").exists()


async def test_cron_add_late_schedule_error_rolls_back_goal_and_workspace(app, monkeypatch):
    """tasks.create 在目标已建之后仍抛 ScheduleError（例如被替身/竞态触发）：DB 行和工作区目录都要回滚干净。"""
    from pam.base import schedule as sch
    from pam.tools.cron import cron_add

    ctx = _ctx(turn_id=NO_TURN)
    ctx.audience = "chat"

    def boom(*args, **kwargs):
        raise sch.ScheduleError("late failure")

    monkeypatch.setattr(app.tasks, "create", boom)
    with pytest.raises(sch.ScheduleError):
        await cron_add(app, ctx, {"title": "晚失败", "prompt": "不该落地", "schedule_key": "daily@09:00",
                                  "goal": {"title": "晚失败目标"}})
    assert not app.db.one("SELECT 1 FROM goals WHERE title='晚失败目标'")
    assert not app.ws.path("goals/晚失败目标").exists()
    assert not app.ws.path("goals/晚失败目标/GOAL.md").exists()


# =====================================================================================
# d) P0-5：device_secret 不能自报 platform=macos 提权到 mac_device
# =====================================================================================

def test_device_secret_cannot_self_report_macos_for_mac_device(app):
    """已配对 android 设备拿 device_secret 换令牌时自报 platform=macos：令牌平台仍是服务端登记的 android，mac_device 拒。"""
    app.auth.upsert_device("phone-1", "android", "Pixel")
    pairing = app.auth.create_pairing("mac1")["token"]
    tok = app.auth.redeem_pairing(pairing, "phone-1", "android", "Pixel", "phone")
    secret = tok["device_secret"]
    assert app.auth.check_access(tok["access_token"])["platform"] == "android"

    escalated = app.auth.redeem_device_secret(secret, "phone-1", "macos", "Pixel", "computer")
    who = app.auth.check_access(escalated["access_token"])
    assert who["platform"] == "android"  # 服务端持久化平台说了算
    assert who["platform_verified"] is True
    local_origin = trust.conn_origin("192.168.1.9", False, "lan")
    assert trust.allows(who, "mac_device", origin=local_origin) is False
    assert app.auth.device("phone-1")["platform"] == "android"

    # 即使旧令牌行里的 platform 被污染成 macos，check_access 仍按设备表现读平台并拒绝 mac_device
    app.db.kv_set("__wave1_noop", "1")
    with app.db.write() as c:
        c.execute("UPDATE auth_tokens SET platform='macos' WHERE node_id='phone-1'")
    who2 = app.auth.check_access(escalated["access_token"])
    assert who2["platform"] == "android"
    assert trust.allows(who2, "mac_device", origin=local_origin) is False
    # 刷新令牌也不能把被污染的平台带进新令牌
    refreshed = app.auth.refresh(escalated["refresh_token"], "phone-1")
    rwho = app.auth.check_access(refreshed["access_token"])
    assert rwho["platform"] == "android"
    assert trust.allows(rwho, "mac_device", origin=local_origin) is False
    # 设备表里没有持久化平台的凭据 fail closed（不拿报文里的 platform 顶上去）
    orphan_secret = app.auth._mint_device_secret("orphan-node")
    with pytest.raises(AuthError) as e:
        app.auth.redeem_device_secret(orphan_secret, "orphan-node", "macos", "x", "computer")
    assert e.value.code == "unauthorized"

    # 合法路径：确实登记为 macos 的设备，服务端绑定后能拿 mac_device
    app.auth.upsert_device("mac-1", "macos", "Mac")
    mtok = app.auth.redeem_pairing(app.auth.create_pairing("mac1")["token"], "mac-1", "macos", "Mac", "computer")
    mwho = app.auth.check_access(mtok["access_token"])
    assert mwho["platform"] == "macos" and mwho["platform_verified"] is True
    assert trust.allows(mwho, "mac_device", origin=local_origin) is True
    assert trust.allows(mwho, "mac_device", origin=trust.conn_origin("1.2.3.4", True, "edge")) is False


def test_trust_mac_device_rejects_unverified_platform_binding():
    """信任层兜底：显示平台是 macos 但没有经过服务端平台绑定（platform_verified=False）不能拿 mac_device。"""
    local = trust.conn_origin("192.168.1.9", False, "lan")
    assert trust.allows({"platform": "macos", "platform_verified": False}, "mac_device", origin=local) is False
    assert trust.allows({"platform": "macos", "platform_verified": True}, "mac_device", origin=local) is True
    assert trust.allows({"platform": "android", "platform_verified": True}, "mac_device", origin=local) is False


async def test_auth_device_http_ignores_body_platform_escalation(client, app):
    """HTTP /v1/auth/device：android 设备在请求体写 platform=macos 也不能换到 macOS 权限。"""
    tok = await login(client, app, "phone-http", "android")
    secret = tok["device_secret"]
    r = await client.post("/v1/auth/device", json={"secret": secret, "node_id": "phone-http", "platform": "macos",
                                                   "device_family": "computer"})
    assert r.status == 200, await r.text()
    body = await r.json()
    who = app.auth.check_access(body["access_token"])
    assert who["platform"] == "android"
    assert app.auth.device("phone-http")["platform"] == "android"
    assert trust.allows(who, "mac_device", origin=trust.conn_origin("192.168.1.9", False, "lan")) is False
    # 畸形 platform 仍按旧契约 bad_request，不消费凭据
    r = await client.post("/v1/auth/device", json={"secret": secret, "node_id": "phone-http", "platform": "tv"})
    assert r.status == 400


# =====================================================================================
# e) P0-4：直连授权文件端点 CORS 补齐，且只反射合法来源、不开 * / credentials
# =====================================================================================

async def test_file_endpoints_cors_reflect_only_admitted_origin(client, app):
    """artifacts / exports / browser/file / browser/selfcheck 的预检与响应：合法来源逐字回 Origin，不是 *、不带凭据。"""
    app.cfg.internet_url = "https://familiar.example.com"
    page = {"Origin": "http://192.168.1.5:8000", "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization,range"}
    paths = ("/v1/artifacts/art_1/file", "/v1/artifacts/art_1/raw", "/v1/artifacts/art_1/member",
             "/v1/exports/exp_1", "/v1/browser/file?task=t1&path=a.txt", "/v1/browser/selfcheck")
    for path in paths:
        r = await client.options(path, headers=page)
        assert r.status == 204, (path, await r.text())
        assert r.headers["Access-Control-Allow-Origin"] == page["Origin"], path
        assert r.headers["Access-Control-Allow-Origin"] != "*", path
        assert "Access-Control-Allow-Credentials" not in r.headers, path
        assert "GET" in r.headers["Access-Control-Allow-Methods"], path
        allow = {h.strip().lower() for h in r.headers["Access-Control-Allow-Headers"].split(",")}
        assert "authorization" in allow, path
        assert r.headers["Vary"] == "Origin", path

    # 正常带令牌的 GET 也带头（错误响应同样带头，页面才能读到状态码 / 错误码）
    tok = await login(client, app, "phone-cors", "android")
    auth = {"Authorization": "Bearer " + tok["access_token"], "Origin": page["Origin"]}
    r = await client.get("/v1/artifacts/art_missing/file", headers=auth)
    assert r.status == 404 and r.headers["Access-Control-Allow-Origin"] == page["Origin"]
    assert r.headers["Access-Control-Allow-Origin"] != "*"
    assert "Access-Control-Allow-Credentials" not in r.headers
    # 合法配置入口 / 回环来源同样放行（名册入口）
    roster_url = app.auth.roster()[0]["url"]
    r = await client.options("/v1/artifacts/art_1/file", headers={**page, "Origin": roster_url})
    assert r.status == 204 and r.headers["Access-Control-Allow-Origin"] == roster_url


async def test_file_endpoints_cors_reject_unknown_and_null_origins(client, app):
    """公网任意来源 / 不透明来源：预检 403 且没有任何 CORS 头；普通请求由准入拒成 403 bad_origin。"""
    app.cfg.internet_url = "https://familiar.example.com"
    tok = await login(client, app, "phone-cors2", "android")
    auth = {"Authorization": "Bearer " + tok["access_token"]}
    bad = {"Origin": "https://evil.example", "Access-Control-Request-Method": "GET",
           "Access-Control-Request-Headers": "authorization"}
    paths = ("/v1/artifacts/art_1/file", "/v1/artifacts/art_1/raw", "/v1/exports/exp_1",
             "/v1/browser/file?task=t1&path=a.txt", "/v1/browser/selfcheck")
    for path in paths:
        r = await client.options(path, headers=bad)
        assert r.status == 403, path
        for h in ("Access-Control-Allow-Origin", "Access-Control-Allow-Methods",
                  "Access-Control-Allow-Headers", "Access-Control-Max-Age"):
            assert h not in r.headers, (path, h)
        r = await client.get(path, headers={**auth, "Origin": "https://evil.example"})
        assert r.status == 403 and (await r.json())["error"]["code"] == "bad_origin", path
        assert "Access-Control-Allow-Origin" not in r.headers, path
        r = await client.options(path, headers={**bad, "Origin": "null"})
        assert r.status == 403 and "Access-Control-Allow-Origin" not in r.headers, path
        r = await client.get(path, headers={**auth, "Origin": "null"})
        assert "Access-Control-Allow-Origin" not in r.headers, path


async def test_streamresponse_download_gets_cors_before_headers_flushed(client, app):
    """真实 StreamResponse（zip 成员在 handler 里 prepare 并写头）：合法来源刷头前就拿到精确 ACAO，非认可来源不带。"""
    import zipfile

    app.cfg.internet_url = "https://familiar.example.com"
    app.ws.path("outputs").mkdir(parents=True, exist_ok=True)
    zp = app.ws.path("outputs/stream-cors.zip")
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("说明.md", "# 说明\n流式成员")
    a = app.artifacts.register("outputs/stream-cors.zip", "main")
    tok = (await login(client, app, "phone-stream-cors", "android"))["access_token"]
    origin = "http://192.168.1.5:8000"
    path = f"/v1/artifacts/{a['artifact_id']}/member"
    r = await client.get(path, params={"path": "说明.md"},
                         headers={"Authorization": f"Bearer {tok}", "Origin": origin})
    assert r.status == 200
    assert await r.text() == "# 说明\n流式成员"
    assert r.headers["Access-Control-Allow-Origin"] == origin
    assert r.headers["Access-Control-Allow-Origin"] != "*"
    assert "Access-Control-Allow-Credentials" not in r.headers
    vary = [v.strip().lower() for v in r.headers.get("Vary", "").split(",") if v.strip()]
    assert vary.count("origin") == 1  # 中间件与 prepare 钩子不重复追加
    bad = await client.get(path, params={"path": "说明.md"},
                           headers={"Authorization": f"Bearer {tok}", "Origin": "https://evil.example"})
    assert bad.status == 403
    assert "Access-Control-Allow-Origin" not in bad.headers


def test_site_endpoints_cors_do_not_reflect_arbitrary_or_wildcard_named_origins(app):
    """托管网页（能力地址）的 CORS：具名来源只反射合法来源，不再对所有带 Origin 的请求回 *；sandbox 不透明源保持可用。"""
    from pam.entry.files_http import FilesHttp

    h = FilesHttp(app)

    def req(origin: str, path: str = "/v1/sites/tok/.storage"):
        return SimpleNamespace(headers={"Origin": origin}, remote="127.0.0.1",
                               transport=SimpleNamespace(get_extra_info=lambda k: None), path=path, scheme="http")

    legit = "http://192.168.1.5:8000"
    assert h._site_cors(req(legit))["Access-Control-Allow-Origin"] == legit
    assert h._site_cors(req(legit))["Access-Control-Allow-Origin"] != "*"
    assert h._site_cors(req("https://evil.example")) == {}
    assert h._site_cors(req("http://8.8.8.8:8000")) == {}
    assert h._site_cors(req("null"))["Access-Control-Allow-Origin"] == "*"  # sandbox 不透明源，不带凭证
    assert h._site_cors(SimpleNamespace(headers={}, remote="127.0.0.1", transport=None, path="/v1/sites/tok/x", scheme="http")) == {}


# =====================================================================================
# f) P0-3：macOS FileOpen.swift 鉴权头只发配置过的 Familiar 主机 + 支持 /h/<id>/v1/ 路径
# =====================================================================================

def test_macos_file_open_source_preserves_auth_for_configured_core_and_relay_paths():
    """Linux 上无法编 Swift，这里把 FileOpen.swift + 统一传输桥的关键契约钉死：
        ① 允许 /h/<id>/v1/... 与 /v1/... 两种文件路径（且原 /v1 校验不放宽）；
        ② FileOpen 不读页面 headers / Authorization，也不自己起 URLSession，统一经 ShellTransportBridge.httpFetch
           → CoreClient.http 用原生会话令牌（不是裸 URL 下载丢头）；
        ③ CoreClient 有 origin 白名单校验，非配置主机的地址不带令牌，且中继 /h/<id>/v1/... 去掉前缀走同一路径。"""
    root = Path(__file__).resolve().parents[2] / "macos" / "Sources" / "PamMac"
    src = (root / "FileOpen.swift").read_text(encoding="utf-8")
    bridge = (root / "ShellTransportBridge.swift").read_text(encoding="utf-8")
    client = (root / "CoreClient.swift").read_text(encoding="utf-8")
    # ① 提取 Swift 里的路径正则并在本机复核行为（同一套 NSRegularExpression 语法）
    m = re.search(r'NSRegularExpression\(pattern: "((?:[^"\\]|\\.)*)"\)', src)
    assert m, "FileOpen.swift 里找不到允许路径正则"
    pattern = bytes(m.group(1), "utf-8").decode("unicode_escape")
    rx = re.compile(pattern)
    assert rx.match("/v1/artifacts/art_1/file")
    assert rx.match("/v1/artifacts/art_1/member")
    assert rx.match("/v1/files/att_1")
    assert rx.match("/v1/files/att_1/member")
    assert rx.match("/v1/exports/exp_1")
    assert rx.match("/h/aaaaaaaabbbbbbbb/v1/artifacts/art_1/file")
    assert rx.match("/h/relay_host_id/v1/files/att_1/member")
    for bad_path in ("/v1/artifacts/a/file/extra", "/v1/../secret", "/h/short/v1/artifacts/a/file", "/v1/other"):
        assert not rx.match(bad_path), bad_path
    # ② FileOpen 只走统一传输桥（原生会话鉴权），不读页面给的 headers / Authorization、不裸 URLSession 下载
    assert "URLRequest(url: url)" not in src
    assert 'setValue(auth, forHTTPHeaderField: "Authorization")' not in src
    assert "downloadTask(with: url)" not in src
    assert "body[\"headers\"]" not in src
    assert "body[\"authorization\"]" not in src
    assert "guard frame.isMainFrame" in src
    assert "bridge.httpFetch(path: path, key: key, headers: nil, progress: progress)" in src
    # 桥侧请求固定 auth=session，头统一过 sanitizedHeaders
    assert "auth: \"session\"" in bridge
    assert "Self.sanitizedHeaders(headers)" in bridge
    # ③ CoreClient：鉴权头由原生当前会话补齐，只发配置过的 origin，路径白名单 + 中继前缀剥离
    assert "static func configuredCoreOrigins()" in client
    assert "configuredCoreOrigins().contains(origin)" in client
    assert "Store.ownURLs" in client and "Store.roster" in client and "AppState.shared.activeURL" in client
    assert "if req.auth == \"session\"" in client
    assert "currentAccessToken" in client and 'forHTTPHeaderField: "Authorization"' in client
    assert "lk == \"authorization\"" in client
    assert "ControlCharGuard.hasCRorLFOrNul(k)" in client and "ControlCharGuard.hasCRorLFOrNul(v)" in client
    assert "resolveHTTPTarget(path: req.path, entry: entry)" in client
    assert "^/h/[a-z2-7]{16}(?=/v1/)" in client
    assert "comps.path = stripReflectPrefix(comps.path)" in client
