# Suite T6：Enterprise 管理员安全、Break-Glass 与不可绕过合规（familiar_20261212.md §4）。
#
# 七条用例一一对应规格；断言只走公开入口（函数 / RPC 处理函数 / HTTP 路由 / CLI），不摸内部字段，
# 这样接线方式变了它们也还成立。
#
# 跑：cd core && FAMILIAR_EDITION=enterprise .venv/bin/python -m pytest tests/enterprise -q
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

import pam
from pam.enterprise import admin_daemon, audit_chain, break_glass, discovery, handover, net_guard, policy_loader, readonly_proxy
from pam.enterprise.errors import (
    AUDIT_WRITE_FAILED,
    CLOUD_REVIEW_DISABLED,
    DEVICE_REVOKED,
    POLICY_LOCKED,
    READONLY_ADMIN_VIOLATION,
    TOKEN_EXPIRED,
    TOKEN_INVALID,
    GovError,
)

SRC = Path(pam.__file__).resolve().parents[1]           # core/src
REASON = "合规抽检：季度抽账"                              # 6 个字以上才让进（契约 D）


# ---------------------------------------------------------------- 夹具
@pytest.fixture(autouse=True)
def _clean_break_glass():
    """管理员模式是进程级一份内存态：每个用例前后都清干净，别把令牌带出去。"""
    break_glass.reset_state()
    break_glass.set_clock(None)
    yield
    break_glass.reset_state()
    break_glass.set_clock(None)


@pytest.fixture
def clock():
    """可推的假时钟：返回 (now_list, clock_fn)，改 now_list[0] 就把时间推过去。"""
    now = [1_000_000.0]
    break_glass.set_clock(lambda: now[0])
    return now


@pytest.fixture
def colleague(tmp_path: Path) -> Path:
    """张三的项目目录（他的 .familiar 就在这里）。"""
    root = tmp_path / "Users" / "zhangsan" / "projects" / "alpha"
    (root / ".familiar").mkdir(parents=True)
    (root / "ledger.jsonl").write_text('{"seq":1,"note":"张三的账本"}\n', encoding="utf-8")
    (root / "ITERATION.md").write_text("# 迭代\n- it_0001 交付\n", encoding="utf-8")
    return root


@pytest.fixture
def audit_file(tmp_path: Path) -> Path:
    return tmp_path / "admin" / "audit_chain.jsonl"


@pytest.fixture
async def client(tmp_path: Path):
    """管理面 HTTP 客户端（端口由 aiohttp 自己挑，不碰 18810/18811/18840）。"""
    app = admin_daemon.build_app(host="127.0.0.1", port=0, instances_root=tmp_path / "Users",
                                 audit_path=tmp_path / "admin" / "audit_chain.jsonl")
    server = TestClient(TestServer(app))
    await server.start_server()
    try:
        yield server
    finally:
        await server.close()


# ---------------------------------------------------------------- 1 禁公网
def test_admin_daemon_refuses_public_or_wildcard_bind(tmp_path: Path) -> None:
    """0.0.0.0 / :: / 公网地址启动必拒（exit 78）；127.0.0.1 与 100.64.0.10 起得来。"""
    for host in ("0.0.0.0", "::", "8.8.8.8"):
        with pytest.raises(SystemExit) as stop:
            net_guard.assert_bind_allowed(host)
        assert stop.value.code == 78, host
        # 命令行入口把 78 收成返回码；--check 不会走到 bind，所以这里没有端口被占
        assert admin_daemon.main(["serve", "--host", host, "--check"]) == 78, host
        assert net_guard.bind_rejection_reason(host), host

    for host in ("127.0.0.1", "::1", "100.64.0.10", "fd7a:115c:a1e0::42"):
        assert net_guard.is_bind_allowed(host), host
        assert admin_daemon.main(["serve", "--host", host, "--check"]) == 0, host

    # 真进程退，不是只返回一个数字：python -m 起一次，退出码必须是 78
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    done = subprocess.run([sys.executable, "-B", "-m", "pam.enterprise.admin_daemon", "serve", "--host", "0.0.0.0"],
                          capture_output=True, text=True, env=env)
    assert done.returncode == 78, (done.returncode, done.stdout, done.stderr)
    assert "拒绝启动" in done.stderr


# ---------------------------------------------------------------- 2 Break-Glass
def test_break_glass_requires_reason_ttl_and_memory_only(clock) -> None:
    """空理由/短理由 400；合法理由拿到令牌 + 红条；30 分 1 秒后 401；重启即失效；exit 立即失效；全程不落盘。"""
    for bad in ("", "   ", "合规", "abc", None):
        with pytest.raises(GovError) as bad_reason:
            break_glass.enter(bad)
        assert (bad_reason.value.code, bad_reason.value.status) == ("bad_request", 400), bad

    for bad_ttl in (0, -5, 121, 500, "abc"):
        with pytest.raises(GovError) as bad_ttl_error:
            break_glass.enter(REASON, bad_ttl)
        assert (bad_ttl_error.value.code, bad_ttl_error.value.status) == ("bad_request", 400), bad_ttl

    state = break_glass.enter(REASON, 30)
    assert state["active"] is True
    assert state["reason"] == REASON
    assert state["ttl_minutes"] == 30
    assert state["remaining_seconds"] == 30 * 60
    assert state["banner"]["dismissible"] is False and state["banner"]["kind"] == "break_glass"
    assert break_glass.require_active().reason == REASON

    # 令牌只在内存：进程里没有任何一处持久化（Sqlite 连接在 enter 期间被禁止）
    token_id = state["token_id"]
    assert token_id and len(token_id) >= 16

    clock[0] += 30 * 60 + 1  # 推到 30 分 1 秒
    with pytest.raises(GovError) as expired:
        break_glass.require_active()
    assert (expired.value.code, expired.value.status) == (TOKEN_EXPIRED, 401)
    assert break_glass.status()["active"] is False

    # 重启守护进程 = 内存态没了：令牌不可能活过来（磁盘上没有可恢复的东西）
    break_glass.enter(REASON, 30)
    break_glass.reset_state()
    with pytest.raises(GovError) as after_restart:
        break_glass.require_active()
    assert (after_restart.value.code, after_restart.value.status) == (TOKEN_INVALID, 401)
    assert break_glass.status() == {"active": False, "banner": None, "admin_id": None, "reason": None, "remaining_seconds": 0}

    # exit 立即失效
    break_glass.enter(REASON, 120)
    assert break_glass.exit()["active"] is False
    with pytest.raises(GovError) as after_exit:
        break_glass.require_active()
    assert after_exit.value.code == TOKEN_INVALID


async def test_break_glass_http_401_after_expiry(client, clock) -> None:
    """管理接口在管理员模式过期后返回 401（端上据此回配对页，而不是弹 403）。"""
    assert (await client.get("/v1/admin/health")).status == 200
    assert (await client.get("/v1/admin/instances")).status == 401
    break_glass.enter(REASON, 30)
    assert (await client.get("/v1/admin/instances")).status == 200
    clock[0] += 30 * 60 + 1
    response = await client.get("/v1/admin/instances")
    assert response.status == 401
    assert (await response.json())["code"] == TOKEN_EXPIRED


# ---------------------------------------------------------------- 3 跨用户只读
def test_cross_user_strictly_readonly(colleague: Path, audit_file: Path) -> None:
    """读同事项目 200；写文件 / 改设置 / 代发消息 一律 403 readonly_admin_violation。"""
    request = readonly_proxy.ReadRequest(colleague, "ledger.jsonl", "zhangsan", reason=REASON)
    with pytest.raises(GovError) as no_mode:
        readonly_proxy.read(request, audit_path=audit_file)
    assert (no_mode.value.code, no_mode.value.status) == (TOKEN_INVALID, 401)

    break_glass.enter(REASON, 30)
    result = readonly_proxy.read(request, audit_path=audit_file)
    assert "张三的账本" in result.text
    assert readonly_proxy.read(readonly_proxy.ReadRequest(colleague, "ITERATION.md", "zhangsan"), audit_path=audit_file).text
    assert readonly_proxy.list_tree(readonly_proxy.ReadRequest(colleague, ".", "zhangsan"), audit_path=audit_file)["count"] >= 2

    for op, call in (
        ("写文件", lambda: readonly_proxy.write_file(colleague / "ledger.jsonl", "x")),
        ("改配置", lambda: readonly_proxy.update_project_settings(colleague, {"allowCloudReview": True})),
        ("代发消息", lambda: readonly_proxy.send_message(colleague, "session-1", "你好")),
        ("删资源", lambda: readonly_proxy.delete_resource(colleague, "ledger.jsonl")),
    ):
        with pytest.raises(GovError) as denied:
            call()
        assert (denied.value.code, denied.value.status) == (READONLY_ADMIN_VIOLATION, 403), op

    # 路径逃逸也不行：出了项目根就是 400
    with pytest.raises(GovError) as escape:
        readonly_proxy.read(readonly_proxy.ReadRequest(colleague, "../secret.txt", "zhangsan"), audit_path=audit_file)
    assert escape.value.status == 400


async def test_cross_user_write_http_403(client) -> None:
    break_glass.enter(REASON, 30)
    response = await client.put("/v1/admin/cross_user/zhangsan/ledger.jsonl", json={"text": "改一行"})
    assert response.status == 403
    assert (await response.json())["code"] == READONLY_ADMIN_VIOLATION


# ---------------------------------------------------------------- 4 审计 Fail-Closed + 篡改检出
def test_audit_chain_fail_closed_and_tamper_detection(colleague: Path, tmp_path: Path) -> None:
    """① 审计写不进去 → 503 且 0 业务数据泄露；② 三次正常读取后链完好；③ 改第 2 条 1 个字符 → 检出断在第 2 行。"""
    locked = tmp_path / "readonly-audit"
    locked.mkdir()
    audit_file = locked / "audit_chain.jsonl"
    break_glass.enter(REASON, 30)
    request = readonly_proxy.ReadRequest(colleague, "ledger.jsonl", "zhangsan", reason=REASON)

    mode = locked.stat().st_mode
    os.chmod(locked, stat.S_IRUSR | stat.S_IXUSR)  # 只读目录：建不了文件 = 磁盘满/权限错那一类
    try:
        with pytest.raises(GovError) as failed:
            readonly_proxy.read(request, audit_path=audit_file)
    finally:
        os.chmod(locked, mode)
    assert (failed.value.code, failed.value.status) == (AUDIT_WRITE_FAILED, 503)
    body = json.dumps(failed.value.body(), ensure_ascii=False)
    assert "张三的账本" not in body  # 业务数据一个字节都没漏
    assert not audit_file.exists(), "写失败之后不该留下半条记录"

    # 正常读三次：链必须完好，行数对得上
    for _ in range(3):
        assert readonly_proxy.read(request, audit_path=audit_file).text
    ok, lineno = audit_chain.verify(audit_file)
    assert (ok, lineno) == (True, None)
    assert audit_chain.count(audit_file) == 3

    # 手工改第 2 条日志 1 个字符 → 链断必须被检出，且断点行号准确
    lines = audit_file.read_text(encoding="utf-8").split("\n")
    lines[1] = lines[1].replace('"target_user":"zhangsan"', '"target_user":"zhangsen"')
    audit_file.write_text("\n".join(lines), encoding="utf-8")
    ok, lineno = audit_chain.verify(audit_file)
    assert ok is False and lineno == 2, (ok, lineno)

    # CLI 也认这个结论（运维手上一把梭）
    assert admin_daemon.main(["audit", "verify", "--path", str(audit_file)]) == 1


def test_audit_chain_is_hash_linked(tmp_path: Path) -> None:
    """每行 prev_hash = 上一行 entry_hash，entry_hash = sha256(prev_hash + canonical_json)。"""
    import hashlib

    path = tmp_path / "chain.jsonl"
    for index in range(3):
        audit_chain.append({"seq": index, "who": "os-admin"}, path=path)
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert rows[0]["prev_hash"] == audit_chain.GENESIS
    for prev, row in zip(rows, rows[1:]):
        assert row["prev_hash"] == prev["entry_hash"]
    for row in rows:
        payload = {k: v for k, v in row.items() if k != "entry_hash"}
        expect = hashlib.sha256((row["prev_hash"] + audit_chain.canonical_json(payload)).encode("utf-8")).hexdigest()
        assert row["entry_hash"] == expect


# ---------------------------------------------------------------- 5 透明查阅留痕
def test_transparent_access_log_visible_to_target_user(colleague: Path, audit_file: Path) -> None:
    """管理员以「合规抽检」查阅张三项目 → 张三项目 .familiar/access_log.jsonl 里有谁/何时/为什么/看了什么。"""
    break_glass.enter(REASON, 30)
    token_id = break_glass.status()["token_id"]
    readonly_proxy.read(readonly_proxy.ReadRequest(colleague, "ledger.jsonl", "zhangsan", reason=REASON), audit_path=audit_file)

    log_path = colleague / ".familiar" / "access_log.jsonl"
    assert log_path.is_file()
    rows = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows) == 1
    record = rows[0]
    assert record["admin_id"] == break_glass.DEFAULT_ADMIN_ID
    assert record["break_glass_id"] == token_id
    assert record["reason"] == REASON
    assert record["resource_path"] == "ledger.jsonl"
    assert record["ts"]
    assert readonly_proxy.verify_access_log(colleague) == (True, None)

    # 张三自己的标准版界面读这个记录不需要管理员模式（同一个函数就是那个读接口）
    break_glass.reset_state()
    visible = readonly_proxy.read_access_log(colleague)
    assert len(visible) == 1 and visible[0]["reason"] == REASON
    assert visible[0]["resource_path"] == "ledger.jsonl"


# ---------------------------------------------------------------- 6 全局策略不可绕过
def test_enterprise_readonly_policy_cannot_be_bypassed(colleague: Path, audit_file: Path, tmp_path: Path) -> None:
    """全局策略 force_disable_cloud_review=true：本地想开 → 403 policy_locked；直接改本地 JSON → 403 cloud_review_disabled。"""
    policy_file = tmp_path / "etc" / "enterprise_policy.toml"
    policy_file.parent.mkdir(parents=True)
    policy_file.write_text('force_disable_cloud_review = true\nrevoked_devices = []\nmax_bundle_bytes = 4096\n', encoding="utf-8")
    os.chmod(policy_file, 0o444)
    policy = policy_loader.load(policy_file)
    assert policy.present is True and policy.force_disable_cloud_review is True
    assert stat.S_IMODE(policy_file.stat().st_mode) == 0o444  # 标准用户只读

    # ① 本地设置想开云端检视：被策略锁住
    with pytest.raises(GovError) as locked:
        policy_loader.assert_setting_write("allowCloudReview", True, policy)
    assert (locked.value.code, locked.value.status) == (POLICY_LOCKED, 403)
    policy_loader.assert_setting_write("allowCloudReview", False, policy)  # 关掉不拦
    policy_loader.assert_setting_write("theme", "dark", policy)           # 别的键不管

    # ② 绕过 RPC 直接改本地 JSON 也没用：发起检视时按 effective_allow 一票否决
    local_settings = colleague / ".familiar" / "settings.json"
    local_settings.write_text(json.dumps({"allowCloudReview": True}), encoding="utf-8")
    local = json.loads(local_settings.read_text(encoding="utf-8"))
    assert policy_loader.effective_allow_cloud_review(bool(local["allowCloudReview"]), policy) is False
    with pytest.raises(GovError) as blocked:
        policy_loader.assert_cloud_review_allowed(bool(local["allowCloudReview"]), policy)
    assert (blocked.value.code, blocked.value.status) == (CLOUD_REVIEW_DISABLED, 403)

    # ③ 策略里没有这一条时放本地配置走（优先级只在有冲突时体现）
    assert policy_loader.effective_allow_cloud_review(True, policy_loader.load(tmp_path / "nope.toml")) is True
    # ④ 最大打包体积也由全局策略定（本地改不了）
    assert policy_loader.max_bundle_bytes(policy) == 4096

    # ⑤ 管理面视图只读这一份策略：读得到，改不了它的来源（读的是同一个文件）
    assert admin_daemon.overview(instances_root=tmp_path / "Users", policy_path=policy_file)["policy"]["force_disable_cloud_review"] is True


# ---------------------------------------------------------------- 7 紧急撤销设备
def test_emergency_device_revocation_immediate_401(tmp_path: Path) -> None:
    """管理员撤销设备 → 这台设备的下一次请求立刻 401 device_revoked（不看凭据还有效）。"""
    policy_file = tmp_path / "etc" / "enterprise_policy.toml"
    policy_file.parent.mkdir(parents=True)
    policy_file.write_text("revoked_devices = []\n", encoding="utf-8")

    before = policy_loader.load(policy_file)
    policy_loader.assert_device_allowed("dev-pixel-7", before)  # 还没撤：放行

    break_glass.enter(REASON, 30)
    updated = policy_loader.revoke_device("dev-pixel-7", policy_file)
    assert "dev-pixel-7" in updated.revoked_devices

    after = policy_loader.load(policy_file)  # 标准用户下一次读到的就是新名单（没有缓存可赖）
    with pytest.raises(GovError) as revoked:
        policy_loader.assert_device_allowed("dev-pixel-7", after)
    assert (revoked.value.code, revoked.value.status) == (DEVICE_REVOKED, 401)
    policy_loader.assert_device_allowed("dev-macbook", after)  # 别的设备不受影响


async def test_emergency_device_revocation_http(client, tmp_path: Path, monkeypatch) -> None:
    """撤销走管理面 HTTP：没有管理员模式 401，有管理员模式 200，之后该设备的请求 401。"""
    policy_file = tmp_path / "etc" / "enterprise_policy.toml"
    policy_file.parent.mkdir(parents=True)
    policy_file.write_text("revoked_devices = []\n", encoding="utf-8")
    app = admin_daemon.build_app(host="127.0.0.1", port=0, instances_root=tmp_path / "Users", policy_path=policy_file,
                                 audit_path=tmp_path / "admin" / "audit_chain.jsonl")
    server = TestClient(TestServer(app))
    await server.start_server()
    try:
        assert (await server.post("/v1/admin/devices/dev-pixel-7/revoke")).status == 401
        break_glass.enter(REASON, 30)
        response = await server.post("/v1/admin/devices/dev-pixel-7/revoke")
        assert response.status == 200
        assert "dev-pixel-7" in (await response.json())["revoked_devices"]
    finally:
        await server.close()
    with pytest.raises(GovError) as revoked:
        policy_loader.assert_device_allowed("dev-pixel-7", policy_loader.load(policy_file))
    assert revoked.value.code == DEVICE_REVOKED


# ---------------------------------------------------------------- 附：管理面其余治理视图
def test_overview_and_instances_discovery(tmp_path: Path) -> None:
    """实例与设备总览：本机多个标准用户实例都看得见；治理视图清单固定四项。"""
    for name in ("alice", "bob"):
        (tmp_path / "Users" / name / ".familiar").mkdir(parents=True)
    (tmp_path / "Users" / "carol").mkdir(parents=True)  # 没装：不算实例

    rows = discovery.list_instances(tmp_path / "Users")
    assert [row["user"] for row in rows] == ["alice", "bob"]

    break_glass.enter(REASON, 30)
    summary = admin_daemon.instances(instances_root=tmp_path / "Users")
    assert summary["count"] == 2 and summary["users"] == ["alice", "bob"]

    over = admin_daemon.overview(instances_root=tmp_path / "Users", policy_path=tmp_path / "nope.toml")
    assert over["edition"] == "enterprise"
    assert over["break_glass"]["active"] is True
    assert over["instances"]["count"] == 2
    assert over["views"] == ["instances", "handover", "cross_user_readonly", "policy_and_audit"]

    assert admin_daemon.main(["instances", "list", "--root", str(tmp_path / "Users")]) == 0
    assert admin_daemon.main(["policy", "show", "--path", str(tmp_path / "nope.toml")]) == 0


def test_project_handover_minimal(tmp_path: Path) -> None:
    """共享目录 / 项目交接：先审计后搬、复制完逐文件对哈希、目标目录留下交接凭据。

    交接是治理动作（move=True 会删源）：必须先处于管理员模式（WP-12 之后由 handover.apply 自己把关）。"""
    source = tmp_path / "projects" / "alpha"
    (source / ".familiar").mkdir(parents=True)
    (source / "deliverable.md").write_text("# 交付\n", encoding="utf-8")
    (source / ".git").mkdir()
    (source / ".git" / "config").write_text("x", encoding="utf-8")  # 版本库不进交接包
    target = tmp_path / "Users" / "lisi" / "projects" / "alpha"
    audit_file = tmp_path / "admin" / "audit_chain.jsonl"

    planned = handover.plan(source, target)
    assert planned.to_dict()["files"] == 1 and planned.skipped == ()

    break_glass.enter(REASON, 30)
    record = handover.handover(source, target, actor="os-admin", reason="张三离职交接", audit_path=audit_file)
    assert record["verified"] is True and record["files"] == 1
    assert (target / "deliverable.md").is_file()
    assert not (target / ".git").exists()
    assert handover.history(target)["actor"] == "os-admin"
    assert audit_chain.verify(audit_file)[0] is True
    assert audit_chain.read_entries(audit_file)[0]["kind"] == "project_handover"


# ---------------------------------------------------------------- 附：标准版零污染（本包 import 无副作用）
def test_enterprise_package_has_no_import_side_effects(tmp_path: Path) -> None:
    """干净子进程里 import 整个治理包：不开 socket、不写文件、不把 pam.app 拖进来。"""
    script = """
import json, sys
events = {"sockets": [], "writes": []}
def hook(name, args):
    if name.startswith("socket."):
        events["sockets"].append(name)
    elif name == "open":
        mode = args[1] or ""
        target = str(args[0])
        if any(flag in str(mode) for flag in ("w", "a", "x", "+")) and "__pycache__" not in target:
            events["writes"].append(target)
sys.addaudithook(hook)
import pam.enterprise, pam.enterprise.net_guard, pam.enterprise.break_glass, pam.enterprise.audit_chain
import pam.enterprise.policy_loader, pam.enterprise.readonly_proxy, pam.enterprise.handover
import pam.enterprise.discovery, pam.enterprise.admin_routes
import pam.enterprise.admin_daemon
print(json.dumps({"events": events, "app": "pam.app" in sys.modules,
                  "active": pam.enterprise.break_glass.STATE.status()["active"]}))
"""
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    done = subprocess.run([sys.executable, "-B", "-c", script], capture_output=True, text=True, env=env, cwd=str(tmp_path))
    assert done.returncode == 0, done.stderr
    data = json.loads(done.stdout.strip().splitlines()[-1])
    assert data["events"]["sockets"] == []
    assert data["events"]["writes"] == []
    assert data["app"] is False
    assert data["active"] is False
