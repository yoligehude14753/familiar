# WP-09～WP-12 治理平面端到端实测修出来的回归用例（每条对应一个真实跑出来的 bug）。
#
# 这些用例的共同点：它们测的是「真实操作顺序下还成不成立」，不是理想顺序下的单点行为 ——
#   · 审计目录变成只读时，日志文件往往已经存在（先读过一次才坏），只测空目录会漏；
#   · 交接会删源（move=True），没有管理员模式就不许动；
#   · 全局策略的 max_bundle_bytes 必须真的拦得住「整份打包」；
#   · 治理总览在 Tailnet 上对外开放，用户名不能在没进管理员模式时给出去。
#
# 跑：cd core && PYTHONPATH=src .venv/bin/python -m pytest tests/enterprise -q
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from pam.base.rpc_base import RpcError
from pam.conf import enterprise_policy
from pam.enterprise import admin_daemon, audit_chain, break_glass, handover, policy_loader, readonly_proxy
from pam.enterprise.errors import (
    AUDIT_WRITE_FAILED,
    BAD_REQUEST,
    POLICY_LOCKED,
    TOKEN_INVALID,
    GovError,
)

REASON = "合规抽检：季度抽账"
IS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0
pytestmark = pytest.mark.skipif(IS_ROOT, reason="root 会绕过权限位，只读目录测不出来")


@pytest.fixture(autouse=True)
def _clean_break_glass():
    break_glass.reset_state()
    break_glass.set_clock(None)
    yield
    break_glass.reset_state()
    break_glass.set_clock(None)


@pytest.fixture
def colleague(tmp_path: Path) -> Path:
    root = tmp_path / "Users" / "zhangsan" / "projects" / "alpha"
    (root / ".familiar").mkdir(parents=True)
    (root / ".familiar" / "iterations.jsonl").write_text('{"op":"add","it_id":"it_0001"}\n', encoding="utf-8")
    (root / "ledger.jsonl").write_text('{"seq":1,"note":"张三的账本"}\n', encoding="utf-8")
    return root


@pytest.fixture
def policy(tmp_path: Path) -> policy_loader.EnterprisePolicy:
    path = tmp_path / "etc" / "enterprise_policy.toml"
    path.parent.mkdir(parents=True)
    path.write_text("force_disable_cloud_review = true\nmax_bundle_bytes = 64\n", encoding="utf-8")
    return policy_loader.load(path)


# ---------------------------------------------------------------- 审计 Fail-Closed（文件已存在才算真场景）
def test_audit_fail_closed_when_readonly_directory_already_has_log(colleague: Path, tmp_path: Path) -> None:
    """先读成功一次（审计文件存在），再把审计目录 chmod 500：必须 503，且一个字节业务数据都不返回。

    只读目录挡不住对已存在文件的 O_APPEND —— 这条用例就是那个「假成立」的回归位。"""
    locked = tmp_path / "audit"
    locked.mkdir()
    audit_file = locked / "audit_chain.jsonl"
    break_glass.enter(REASON, 30)
    request = readonly_proxy.ReadRequest(colleague, "ledger.jsonl", "zhangsan", reason=REASON)

    assert readonly_proxy.read(request, audit_path=audit_file).text
    rows_before = audit_chain.count(audit_file)

    mode = locked.stat().st_mode
    os.chmod(locked, stat.S_IRUSR | stat.S_IXUSR)
    try:
        with pytest.raises(GovError) as failed:
            readonly_proxy.read(request, audit_path=audit_file)
    finally:
        os.chmod(locked, mode)

    assert (failed.value.code, failed.value.status) == (AUDIT_WRITE_FAILED, 503)
    assert "张三的账本" not in json.dumps(failed.value.body(), ensure_ascii=False)
    assert audit_chain.count(audit_file) == rows_before, "写失败之后不该多出半条记录"


def test_audit_fail_closed_when_log_file_is_not_writable(colleague: Path, tmp_path: Path) -> None:
    """目录可写、但日志文件自己被改成只读：同样 503（不许绕过审计继续读）。"""
    audit_file = tmp_path / "audit" / "audit_chain.jsonl"
    break_glass.enter(REASON, 30)
    request = readonly_proxy.ReadRequest(colleague, "ledger.jsonl", "zhangsan", reason=REASON)
    readonly_proxy.read(request, audit_path=audit_file)

    os.chmod(audit_file, stat.S_IRUSR)
    try:
        with pytest.raises(GovError) as failed:
            readonly_proxy.read(request, audit_path=audit_file)
    finally:
        os.chmod(audit_file, stat.S_IRUSR | stat.S_IWUSR)
    assert (failed.value.code, failed.value.status) == (AUDIT_WRITE_FAILED, 503)
    assert audit_chain.verify(audit_file) == (True, None)


# ---------------------------------------------------------------- 跨用户读不许落到进程 cwd
def test_cross_user_read_requires_explicit_target_project(colleague: Path, tmp_path: Path) -> None:
    """target_project 空 / "." / 相对路径 = 管理进程自己的 cwd：必须 400，而且连审计都不该落。"""
    audit_file = tmp_path / "audit" / "audit_chain.jsonl"
    break_glass.enter(REASON, 30)
    for bad_root in (Path(""), Path("."), Path("Users/zhangsan/projects/alpha")):
        with pytest.raises(GovError) as bad:
            readonly_proxy.read(readonly_proxy.ReadRequest(bad_root, "package.json", "zhangsan", reason=REASON),
                                audit_path=audit_file)
        assert (bad.value.code, bad.value.status) == (BAD_REQUEST, 400), bad_root
        assert bad.value.extra.get("param") == "target_project"
    assert not audit_file.exists(), "参数都不成立时不该先落一条审计"


# ---------------------------------------------------------------- 交接：管理员模式 + 审计 + 体积上限
def test_handover_requires_break_glass_and_audit(tmp_path: Path) -> None:
    """没有管理员模式：401，源目录一个文件都不动；有模式但不给审计路径：400。"""
    source = tmp_path / "Users" / "zhangsan" / "projects" / "alpha"
    source.mkdir(parents=True)
    (source / "deliverable.md").write_text("# 交付\n", encoding="utf-8")
    target = tmp_path / "Users" / "lisi" / "projects" / "alpha"
    audit_file = tmp_path / "admin" / "audit_chain.jsonl"

    with pytest.raises(GovError) as no_mode:
        handover.handover(source, target, actor="os-admin", reason="张三离职交接", audit_path=audit_file, move=True)
    assert (no_mode.value.code, no_mode.value.status) == (TOKEN_INVALID, 401)
    assert source.is_dir() and not target.exists() and not audit_file.exists()

    break_glass.enter(REASON, 30)
    with pytest.raises(GovError) as no_audit:
        handover.handover(source, target, actor="os-admin", reason="张三离职交接", move=True)
    assert (no_audit.value.code, no_audit.value.status) == (BAD_REQUEST, 400)
    assert source.is_dir() and not target.exists()


def test_handover_respects_max_bundle_bytes(tmp_path: Path, policy: policy_loader.EnterprisePolicy) -> None:
    """全局策略 max_bundle_bytes=64：一棵 4096 字节的项目连 plan 都不给过（403 policy_locked）。"""
    source = tmp_path / "Users" / "zhangsan" / "projects" / "alpha"
    source.mkdir(parents=True)
    (source / "blob.bin").write_bytes(b"x" * 4096)
    target = tmp_path / "Users" / "lisi" / "projects" / "alpha"
    audit_file = tmp_path / "admin" / "audit_chain.jsonl"

    break_glass.enter(REASON, 30)
    with pytest.raises(GovError) as over:
        handover.plan(source, target, policy=policy)
    assert (over.value.code, over.value.status) == (POLICY_LOCKED, 403)
    assert over.value.extra.get("max_bundle_bytes") == 64

    with pytest.raises(GovError) as over_run:
        handover.handover(source, target, actor="os-admin", reason="季度交接", audit_path=audit_file, policy=policy)
    assert over_run.value.code == POLICY_LOCKED
    assert source.is_dir() and not target.exists() and not audit_file.exists()


def test_handover_audit_is_written_before_copy(tmp_path: Path) -> None:
    """审计写不进去 → 503，目标目录不出现（审计是前置条件，不是事后补记）。"""
    source = tmp_path / "Users" / "zhangsan" / "projects" / "alpha"
    source.mkdir(parents=True)
    (source / "deliverable.md").write_text("# 交付\n", encoding="utf-8")
    target = tmp_path / "Users" / "lisi" / "projects" / "alpha"
    locked = tmp_path / "audit"
    locked.mkdir()
    audit_file = locked / "audit_chain.jsonl"

    break_glass.enter(REASON, 30)
    mode = locked.stat().st_mode
    os.chmod(locked, stat.S_IRUSR | stat.S_IXUSR)
    try:
        with pytest.raises(GovError) as failed:
            handover.handover(source, target, actor="os-admin", reason="季度交接", audit_path=audit_file)
    finally:
        os.chmod(locked, mode)
    assert (failed.value.code, failed.value.status) == (AUDIT_WRITE_FAILED, 503)
    assert not target.exists()


def test_handover_auth_comes_before_size_check(tmp_path: Path, policy: policy_loader.EnterprisePolicy) -> None:
    """没令牌 + 体积也超限：先答 401（不许用 403 的体积细节反推别人项目有多大）。"""
    source = tmp_path / "Users" / "zhangsan" / "projects" / "alpha"
    source.mkdir(parents=True)
    (source / "blob.bin").write_bytes(b"x" * 4096)
    target = tmp_path / "Users" / "lisi" / "projects" / "alpha"
    with pytest.raises(GovError) as no_mode:
        handover.handover(source, target, actor="os-admin", reason="季度交接",
                          audit_path=tmp_path / "audit" / "chain.jsonl", policy=policy)
    assert (no_mode.value.code, no_mode.value.status) == (TOKEN_INVALID, 401)
    assert "max_bundle_bytes" not in no_mode.value.extra


async def test_handover_plan_route_requires_break_glass(tmp_path: Path) -> None:
    """admin.handover.plan 给出的是别人项目的文件名与哈希：没有管理员模式必须 401。"""
    from pam.base.rpc_base import RpcError

    source = tmp_path / "Users" / "zhangsan" / "projects" / "alpha"
    source.mkdir(parents=True)
    (source / "deliverable.md").write_text("# 交付\n", encoding="utf-8")
    route = next(r for r in handover.routes(None) if r.name == "admin.handover.plan")
    with pytest.raises(RpcError) as no_mode:
        await route.fn({"source": str(source), "target": str(tmp_path / "dst")}, None)
    assert no_mode.value.code == TOKEN_INVALID
    break_glass.enter(REASON, 30)
    listed = await route.fn({"source": str(source), "target": str(tmp_path / "dst")}, None)
    assert listed["files"] == 1


# ---------------------------------------------------------------- 总览不许裸奔用户名
def test_overview_redacts_usernames_without_admin_mode(tmp_path: Path) -> None:
    for name in ("alice", "bob"):
        (tmp_path / "Users" / name / ".familiar").mkdir(parents=True)
    quiet = admin_daemon.overview(instances_root=tmp_path / "Users", policy_path=tmp_path / "nope.toml")
    assert quiet["instances"] == {"count": 2, "users": [], "users_redacted": True}
    break_glass.enter(REASON, 30)
    loud = admin_daemon.overview(instances_root=tmp_path / "Users", policy_path=tmp_path / "nope.toml")
    assert loud["instances"]["users"] == ["alice", "bob"]
    assert loud["instances"]["users_redacted"] is False


# ---------------------------------------------------------------- 撤销设备要留痕，且 Fail-Closed
@pytest.fixture
async def admin_client(tmp_path: Path, policy_path_file: Path):
    app = admin_daemon.build_app(host="127.0.0.1", port=0, instances_root=tmp_path / "Users",
                                 policy_path=policy_path_file, audit_path=tmp_path / "admin" / "audit_chain.jsonl")
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        yield client
    finally:
        await client.close()


@pytest.fixture
def policy_path_file(tmp_path: Path) -> Path:
    path = tmp_path / "etc" / "enterprise_policy.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("revoked_devices = []\n", encoding="utf-8")
    return path


async def test_device_revoke_is_audited(admin_client, tmp_path: Path) -> None:
    break_glass.enter(REASON, 30)
    response = await admin_client.post("/v1/admin/devices/dev-pixel-7/revoke")
    assert response.status == 200
    audit_file = tmp_path / "admin" / "audit_chain.jsonl"
    rows = audit_chain.read_entries(audit_file)
    assert [row["kind"] for row in rows] == ["device_revoke"]
    assert rows[0]["device_id"] == "dev-pixel-7" and rows[0]["break_glass_id"] == break_glass.status()["token_id"]
    assert audit_chain.verify(audit_file) == (True, None)


async def test_device_revoke_fails_closed_when_audit_is_broken(tmp_path: Path, policy_path_file: Path) -> None:
    """审计写不进去 → 503，策略文件保持原样（撤销动作不会「悄悄生效」）。"""
    locked = tmp_path / "admin"
    locked.mkdir()
    app = admin_daemon.build_app(host="127.0.0.1", port=0, instances_root=tmp_path / "Users",
                                 policy_path=policy_path_file, audit_path=locked / "audit_chain.jsonl")
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        break_glass.enter(REASON, 30)
        mode = locked.stat().st_mode
        os.chmod(locked, stat.S_IRUSR | stat.S_IXUSR)
        try:
            response = await client.post("/v1/admin/devices/dev-pixel-7/revoke")
            status, body = response.status, await response.json()
        finally:
            os.chmod(locked, mode)
    finally:
        await client.close()
    assert status == 503
    assert body["code"] == AUDIT_WRITE_FAILED
    assert policy_loader.load(policy_path_file).revoked_devices == ()


# ---------------------------------------------------------------- CLI 不许假装已经解锁
def test_cli_break_glass_warns_state_is_process_local(capsys) -> None:
    code = admin_daemon.main(["break-glass", "enter", "--reason", REASON])
    captured = capsys.readouterr()
    assert code == 0
    assert json.loads(captured.out)["active"] is True
    assert "进程退出即失效" in captured.err


def test_instances_list_prints_dash_for_unknown_idle(tmp_path: Path, capsys) -> None:
    """空数据目录扫不出 mtime：CLI 打「空闲 -」，不能把 Python 的 None 甩到运维脸上。"""
    (tmp_path / "zhaoliu" / ".familiar").mkdir(parents=True)
    assert admin_daemon.main(["instances", "list", "--root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "zhaoliu" in out
    assert "None" not in out
    assert "空闲 -" in out


# ---------------------------------------------------------------- 强制策略真的生效（半成立 → 成立）
#
# E2E 实测里这一组原本是「半成立」：max_bundle_bytes 拦得住，但
#   ① ``policy_loader.assert_setting_write`` 没有调用方 —— 「改本地设置想开云端检视 → 403 policy_locked」运行期不存在；
#   ② cloud_gate 自己读 ``PAM_ENTERPRISE_POLICY``，管理员按文档写 ``FAMILIAR_ENTERPRISE_POLICY`` 时它读不到；
#   ③ 就算读到了，策略写 ``allow_cloud_review = false`` 也被当成「没表态」（enterprise_veto 返回 False，调用方按 is True 判）。
# 补完之后三件事都由下面这三条钉住：读取入口唯一、写设置被 403、门禁一票否决。
def _on(app, *mids: str) -> None:
    for mid in mids:
        app.modules.set(mid, True)


def _project(app, where: Path) -> tuple[Path, str]:
    from pam.project import service as project_service

    where.mkdir(parents=True, exist_ok=True)
    pid = project_service.create_project(app.db, where, name="某项目", kind="finance",
                                        owner_member="mem_owner", team_id="tm_local")
    return where, pid


def _policy_at(tmp_path: Path, body: str, monkeypatch, *, legacy_name: bool = False) -> Path:
    """写一份策略文件并指给读取入口（准名 FAMILIAR_ENTERPRISE_POLICY；legacy_name=True 用老名字 PAM_…）。"""
    path = tmp_path / "etc" / "enterprise_policy.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body + "\n", encoding="utf-8")
    for name in (enterprise_policy.ENV, enterprise_policy.ENV_ALIAS):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(enterprise_policy.ENV_ALIAS if legacy_name else enterprise_policy.ENV, str(path))
    return path


async def test_policy_file_locks_cloud_review_setting(app, tmp_path, monkeypatch) -> None:
    """① 策略文件 allow_cloud_review=false → 改设置想开云端检视 = 403 policy_locked，kv 一个字节都没动。

    「标准用户改本地设置」的真实写入路径就是 reviews.settings.set（项目级 / 全局两条分支都要拦）。
    """
    from pam.entry.rpc import Rpc
    from pam.group_core.errors import CODES
    from pam.review.rpc import PROJECT_SETTINGS_KV, SETTINGS_KV

    _on(app, "team", "project", "review")
    policy_file = _policy_at(tmp_path, "allow_cloud_review = false", monkeypatch)
    r = Rpc(app, background=lambda c: None)
    global_before = app.db.kv_get(SETTINGS_KV)

    with pytest.raises(RpcError) as locked:
        await r.call("reviews.settings.set", {"allow_cloud_review": True})
    assert locked.value.code == "policy_locked", locked.value.code
    assert CODES["policy_locked"][0] == 403, "policy_locked 在契约错误码表里必须是 403"
    assert app.db.kv_get(SETTINGS_KV) == global_before, "被策略拦下时不许先把值写进 kv 再靠门禁兜"

    # 读设置：这一层显示 locked，有效值仍然是关（页面据此把开关置灰）
    got = await r.call("reviews.settings.get", {})
    assert got["locked"] is True and got["effective"]["allow_cloud_review"] is False
    assert got["effective"]["policy_veto"] is True

    # 项目级也是同一条口径
    root, pid = _project(app, tmp_path / "项目锁")
    with pytest.raises(RpcError) as project_locked:
        await r.call("reviews.settings.set", {"project_id": pid, "allow_cloud_review": True})
    assert project_locked.value.code == "policy_locked"
    assert app.db.kv_get(f"{PROJECT_SETTINGS_KV}{pid}") is None

    # 往关的方向改永远放行（关掉不需要批准）
    off = await r.call("reviews.settings.set", {"allow_cloud_review": False})
    assert off["settings"]["allow_cloud_review"] is False

    # 同一个文件用老变量名 PAM_ENTERPRISE_POLICY 指过去也认（别名，不是第二个读取入口）
    monkeypatch.delenv(enterprise_policy.ENV, raising=False)
    monkeypatch.setenv(enterprise_policy.ENV_ALIAS, str(policy_file))
    with pytest.raises(RpcError) as alias_locked:
        await r.call("reviews.settings.set", {"allow_cloud_review": True})
    assert alias_locked.value.code == "policy_locked"


def test_policy_allow_false_vetoes_cloud_gate(tmp_path, monkeypatch) -> None:
    """③ 策略文件 allow_cloud_review=false → 门禁一票否决（policy_veto），本地全开也发不出去。"""
    from types import SimpleNamespace

    from pam.group_core.errors import GroupError
    from pam.review import cloud_gate

    _policy_at(tmp_path, "allow_cloud_review = false", monkeypatch)
    policy = cloud_gate.load_enterprise_policy()
    assert policy == {"allow_cloud_review": False}, policy
    gate = cloud_gate.evaluate("mock-cloud-v1", provider=SimpleNamespace(is_cloud=True, id="mock_cloud"),
                               project_settings={"allow_cloud_review": True},
                               global_settings={"allow_cloud_review": True}, enterprise_policy=policy)
    assert gate.blocked and gate.vetoed and gate.reason == cloud_gate.REASON_POLICY_VETO
    with pytest.raises(GroupError) as vetoed:
        cloud_gate.require(gate)
    assert (vetoed.value.code, vetoed.value.http) == (cloud_gate.DISABLED, 403)

    # 写上 true 只是「不否决」，不放宽本地关：项目/全局都没开时仍然拦
    _policy_at(tmp_path, "allow_cloud_review = true", monkeypatch)
    assert cloud_gate.load_enterprise_policy() == {"allow_cloud_review": True}
    still_off = cloud_gate.evaluate("mock-cloud-v1", provider=SimpleNamespace(is_cloud=True, id="mock_cloud"),
                                    project_settings={}, global_settings={},
                                    enterprise_policy=cloud_gate.load_enterprise_policy())
    assert still_off.blocked and not still_off.vetoed and still_off.reason == cloud_gate.REASON_DEFAULT_OFF


async def test_revoked_device_gets_401_not_403(app, tmp_path, monkeypatch) -> None:
    """② 撤销名单里的设备下一次请求 = 401 device_revoked（不是 403：403 等于承认「凭据有效、只是没权限」）。

    两条真实入口都验：已经在用的访问令牌（check_access，每跳都过）与设备凭据换令牌（POST /v1/auth/device）。
    """
    from pam.entry.http_common import auth_error
    from pam.entry.gateway import Gateway
    from pam.identity.auth import AuthError

    tok = app.auth.login("dev-pixel-7", "android", "像素七")
    secret = tok["device_secret"]
    other = app.auth.login("dev-macbook", "macos", "办公机")

    _policy_at(tmp_path, 'revoked_devices = ["dev-pixel-7"]', monkeypatch)

    # ① 已签发的令牌：下一次请求就 401（不等它自然过期）
    with pytest.raises(AuthError) as revoked:
        app.auth.check_access(tok["access_token"])
    assert revoked.value.code == "device_revoked"
    response = auth_error(revoked.value)
    assert response.status == 401, f"撤销该走 401，现在是 {response.status}"
    body = json.loads(response.body.decode("utf-8"))
    assert body["error"]["code"] == "device_revoked" and body["error"]["node_id"] == "dev-pixel-7"

    # ② 设备凭据换令牌：HTTP 口上也是 401（端上据此删凭据、落回加入链接）
    webdir = tmp_path / "webdist"
    webdir.mkdir()
    (webdir / "index.html").write_text("<html>pam web</html>", encoding="utf-8")
    client = TestClient(TestServer(Gateway(app, webdir).make_app()))
    await client.start_server()
    try:
        denied = await client.post("/v1/auth/device",
                                   json={"secret": secret, "node_id": "dev-pixel-7", "platform": "android"})
        assert denied.status == 401, f"撤销的设备换令牌该是 401，现在是 {denied.status}"
        assert (await denied.json())["error"]["code"] == "device_revoked"
    finally:
        await client.close()

    # 别的设备不受影响：策略只认名单里那个 node_id
    assert app.auth.check_access(other["access_token"])["node_id"] == "dev-macbook"


async def test_enterprise_edition_lock_goes_through_policy_loader(app, tmp_path, monkeypatch) -> None:
    """enterprise 版：403 由治理平面自己的口径给出 —— ``policy_loader.assert_setting_write`` 真有调用方。

    标准版按装配契约 import 不了那个包（改走同一份中性判定），所以这条单独钉 enterprise 分支。
    """
    from pam.entry.rpc import Rpc

    _on(app, "team", "project", "review")
    _policy_at(tmp_path, "force_disable_cloud_review = true", monkeypatch)
    monkeypatch.setenv("FAMILIAR_EDITION", "enterprise")
    r = Rpc(app, background=lambda c: None)
    with pytest.raises(RpcError) as locked:
        await r.call("reviews.settings.set", {"allow_cloud_review": True})
    assert locked.value.code == "policy_locked"
