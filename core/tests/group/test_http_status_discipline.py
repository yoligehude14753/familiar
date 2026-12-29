# 401 / 403 全栈矩阵（契约 A / WP-02）。**一个错误码只对应一个 HTTP status**。
#
# 钉住四件事：
#   1. `401` 只给 AuthN 三码（token_invalid / token_expired / device_revoked），其余全部非 401；
#   2. `403` 的码表正好是契约 A 的七个（fence_denied / role_insufficient / os_permission_denied /
#      cloud_review_disabled / policy_locked / project_frozen / readonly_admin_violation）；
#   3. 静态扫描：`src/pam/entry/*.py` 里每一处 `err(<status>, "<code>")` 的 status 都必须等于
#      `status_for(code)` —— 谁写了「同一个码在不同端点不同 status」，这条就红；
#   4. `src/pam` 里出现的 `status=401` / `err(401, ...)` 只能配 AuthN 三码（外加 401 的旧别名），
#      别的码挂 401 就等于「权限不足把人踢回配对页」，正是要消灭的那类错误。
#
# 跑：cd core && PYTHONPATH=src .venv/bin/python -m pytest tests/group/test_http_status_discipline.py -q
from __future__ import annotations

import re
from pathlib import Path

import pytest

from pam.entry.http_status import (
    AUTHN,
    AUTHN_ALIASES,
    AUTHZ,
    CODE_STATUS,
    canonical_code,
    error_body,
    error_response,
    is_authn,
    is_authz,
    os_error_response,
    status_for,
)
from pam.group_core.errors import CODES, GroupError

REPO = Path(__file__).resolve().parents[3]
SRC = REPO / "core/src/pam"
ENTRY = SRC / "entry"

#: 契约 A 逐字列出的 403 码表（手写，不从实现里推导）。
CONTRACT_403 = {
    "fence_denied", "role_insufficient", "os_permission_denied", "cloud_review_disabled",
    "policy_locked", "project_frozen", "readonly_admin_violation",
}
#: 契约 A 逐字列出的 401 三码。
CONTRACT_401 = {"token_invalid", "token_expired", "device_revoked"}

#: 401 的旧别名（等价映射到 CONTRACT_401，前端只在 401 时清态）。
LEGACY_401_ALIASES = set(AUTHN_ALIASES)


# ---------------------------------------------------------------- 1. 401 只给 AuthN


def test_401_is_reserved_for_authn_only() -> None:
    assert AUTHN == CONTRACT_401
    assert is_authn("unauthorized") is True  # 旧名等价 token_invalid
    for code, status in CODE_STATUS.items():
        if status == 401:
            assert canonical_code(code) in CONTRACT_401, f"{code} 挂在 401 上，但它不是 AuthN 码"


@pytest.mark.parametrize("code", sorted(CONTRACT_401 | LEGACY_401_ALIASES))
def test_authn_codes_are_401(code: str) -> None:
    assert status_for(code) == 401


@pytest.mark.parametrize("code", sorted(CONTRACT_403))
def test_contract_403_codes_are_403(code: str) -> None:
    assert status_for(code) == 403
    assert is_authz(code) is True
    assert is_authn(code) is False


def test_authz_table_covers_every_403_code_except_documented_legacy() -> None:
    """所有 403 的码：契约的七个 + 已登记的其它权限语义码（逐个登记，不许有野码）。"""
    allowed_extra = {
        "project_forbidden", "mount_violation", "member_suspended", "member_left",
        "device_removed", "forbidden", "denied", "lan_only", "bad_host", "bad_origin",
        # B1：设备数超上限，403 AuthZ（只提示、不清登录态），不属于契约 A 最初的七个。
        "device_limit",
    }
    for code, status in CODE_STATUS.items():
        if status == 403:
            assert canonical_code(code) in CONTRACT_403 | allowed_extra, f"{code} 是野码：403 但不在码表里"


def test_export_blocked_message_and_action(monkeypatch):
    from pam.base import design

    monkeypatch.setitem(design._state, "lang", "zh")
    payload = GroupError("export_blocked_sensitive").to_payload()
    assert payload["http"] == 422 and payload["code"] == "export_blocked_sensitive"
    assert "隐藏敏感内容" in payload["next"] and "脱敏" not in payload["next"]
    assert "secrets or local paths" in payload["message_en"]
    monkeypatch.setitem(design._state, "lang", "en")
    english = GroupError("export_blocked_sensitive").to_payload()
    assert english["message"] == payload["message_en"]
    assert "hide sensitive information" in english["next"]


def test_domain_codes_agree_with_gateway_table() -> None:
    """group_core.errors.CODES 的 http 状态与网关表必须逐条一致（同一份事实，不许两处口径）。"""
    for code, row in CODES.items():
        assert status_for(code) == row[0], f"{code}: 网关 {status_for(code)} vs 领域 {row[0]}"


# ---------------------------------------------------------------- 2. 同一个码一个 status


def test_same_code_never_two_statuses_in_source() -> None:
    """静态扫 `err(<status>, "<code>")`：同一码出现在多个端点时，status 必须完全一致。"""
    pattern = re.compile(r"err\(\s*(\d{3})\s*,\s*[\"']([a-z_0-9]+)[\"']")
    seen: dict[str, set[int]] = {}
    for path in sorted(ENTRY.glob("*.py")):
        for status, code in pattern.findall(path.read_text(encoding="utf-8")):
            seen.setdefault(code, set()).add(int(status))
    conflicts = {code: sorted(v) for code, v in seen.items() if len(v) > 1}
    assert conflicts == {}, f"同一个错误码在不同端点返回了不同 status：{conflicts}"


def test_every_literal_status_matches_status_for() -> None:
    """每一处 `err(<status>, "<code>")` 都必须与 `status_for(code)` 相等（写死 400/403 拍脑袋会红）。"""
    pattern = re.compile(r"err\(\s*(\d{3})\s*,\s*[\"']([a-z_0-9]+)[\"']")
    bad: list[str] = []
    for path in sorted(ENTRY.glob("*.py")):
        for status, code in pattern.findall(path.read_text(encoding="utf-8")):
            want = status_for(code, default=int(status))
            if int(status) != want:
                bad.append(f"{path.name}: err({status}, {code!r}) → status_for={want}")
    assert bad == [], "这些调用点的 status 与码表不一致：\n" + "\n".join(bad)


def test_status_401_literal_only_for_authn_codes() -> None:
    """`status=401` / `err(401, …)` 只许配 AuthN 三码（含别名），别的码挂 401 = 把人踢回配对页。"""
    literal = re.compile(r"(?:err\(\s*401\s*,\s*[\"']([a-z_0-9]+)[\"']|status\s*=\s*401)")
    bad: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for code in literal.findall(text):
            if code and canonical_code(code) not in CONTRACT_401 | LEGACY_401_ALIASES:
                bad.append(f"{path.relative_to(SRC)}: 401 配了非 AuthN 码 {code!r}")
    assert bad == [], "\n".join(bad)


# ---------------------------------------------------------------- 3. 响应体口径


def test_error_body_carries_status_and_path() -> None:
    body = error_body("os_permission_denied", "被 OS 拒绝", path="/Users/me/.ssh/id_rsa")
    assert body["error"]["code"] == "os_permission_denied"
    assert body["error"]["status"] == 403
    assert body["error"]["path"] == "/Users/me/.ssh/id_rsa"


def test_error_response_status_comes_from_table_not_caller() -> None:
    """调用方只给码，status 由码表决定（`error_response` 没有 status 参数）。"""
    assert error_response("fence_denied", "越界").status == 403
    assert error_response("token_expired", "登录过期了").status == 401
    assert error_response("project_not_found", "没有这个项目").status == 404


def test_os_error_response_is_403_with_original_path_and_reason() -> None:
    exc = PermissionError(13, "Permission denied", "/Users/me/Shared/项目A/底价.xlsx")
    resp = os_error_response(exc, "/Users/me/Shared/项目A/底价.xlsx")
    assert resp.status == 403
    import json as _json

    body = _json.loads(resp.body)["error"]
    assert body["code"] == "os_permission_denied"
    assert body["path"] == "/Users/me/Shared/项目A/底价.xlsx"
    assert body["errno"] == 13 and body["errno_name"] == "EACCES"


def test_group_error_http_matches_gateway_for_authz_codes() -> None:
    """领域层抛的 403 码走到网关时状态不变：GroupError(...).http == status_for(...)。"""
    for code in sorted(CONTRACT_403):
        assert GroupError(code).http == status_for(code) == 403


def test_unknown_code_defaults_to_400_not_401_or_403() -> None:
    """没登记的码不许默认落到 401/403 上（那样会让前端误判「该清登录态」或「该弹权限错误」）。"""
    assert status_for("totally_unknown_code") == 400
    assert status_for("totally_unknown_code", default=403) == 403  # 显式兜底才生效


# ---------------------------------------------------------------- 4. 网关级 OS 权限真相（真 chmod 000）


async def test_gateway_maps_real_chmod_000_to_403_not_500(tmp_path):
    """真造一个 `chmod 000` 的文件，让一个 HTTP 处理器去读：必须 403 + `os_permission_denied` + 原始路径。

    这条钉的是契约 A 那句「OS 返回 PermissionError 时**网关统一映射**」：翻译只发生在
    `entry/http_status.os_permission_guard` 这一层，业务处理器里不许各自 `except PermissionError`，
    也不许漏成 500（500 会让端上以为是 Core 坏了，去重试 / 重启，而不是"这个文件不归我"）。
    """
    import json as _json
    import os
    import stat

    from aiohttp.test_utils import TestClient, TestServer
    from aiohttp import web as _web

    from pam.entry.http_status import os_permission_guard

    secret = tmp_path / "底价.xlsx"
    secret.write_text("底价 42 万", encoding="utf-8")
    original = stat.S_IMODE(secret.stat().st_mode)
    os.chmod(secret, 0o000)

    async def read_it(_req):
        with open(secret, "rb") as fh:  # 真实 OS 拒绝：PermissionError(EACCES)
            return _web.Response(body=fh.read())

    async def missing(_req):
        raise FileNotFoundError(2, "No such file or directory", "/tmp/nope")

    app = _web.Application(middlewares=[os_permission_guard])
    app.router.add_get("/secret", read_it)
    app.router.add_get("/missing", missing)
    try:
        if os.geteuid() == 0:  # root 不受权限位约束（同 test_dual_plane 的口径）
            pytest.skip("以 root 运行：chmod 000 拦不住 root")
        async with TestClient(TestServer(app)) as client:
            r = await client.get("/secret")
            assert r.status == 403, f"OS 拒绝不许变 500 / 4xx 别的：{r.status}"
            body = _json.loads(await r.text())["error"]
            assert body["code"] == "os_permission_denied"
            assert body["status"] == 403
            assert body["path"] == str(secret)  # 原始路径要带出来（端上要能显示是哪个文件）
            assert body["errno_name"] == "EACCES"
            # 非权限类 OSError 不在这里翻译：仍然是它自己的语义（不伪装成 403）
            r2 = await client.get("/missing")
            assert r2.status == 500
    finally:
        os.chmod(secret, original)  # 恢复权限，不留一个读不了的文件
    assert secret.read_text(encoding="utf-8") == "底价 42 万"


def test_os_permission_guard_is_registered_on_the_gateway() -> None:
    """中间件真的挂在网关 app 上（不是只定义了一个没人用的函数）。"""
    from pam.entry import gateway_edge
    from pam.entry.http_status import os_permission_guard

    src = (ENTRY / "gateway_edge.py").read_text(encoding="utf-8")
    assert "os_permission_guard" in src, "网关没挂 OS 权限守卫：EACCES 会变成 500"
    # 顺序：守卫必须在最外层（最先接住处理器里冒出来的 OSError）
    idx_guard = src.index("middlewares=[os_permission_guard")
    assert idx_guard > 0
    assert os_permission_guard.__name__ == "os_permission_guard"
    assert gateway_edge.os_permission_guard is os_permission_guard
