# 上传闸按**归属**分流（K20 P1 的回归；WP-02 之后的修正）：
#
# 修的是什么：`POST /v1/uploads` 以前进门第一件事就是「写共享工作区」的闸（`require_workspace_write`），
# 于是平面 B 的只读成员在**自己的聊天里**发图 / 发文件一律 `403 role_insufficient`（K20 实测：响应体 188 B、
# 0–1 ms、每次必现），而同一个成员发文字完全正常（`chat.send` 没有这道闸）——两条链路的闸不一致。
#
# 现在的口径（`identity.principal.require_upload`，HTTP 与服务内挂附件都调它）：
#   1. `scope=session`（聊天附件，个人会话）：与 `chat.send` 同档 —— 已认证、不是只读访客就放行；
#   2. `scope=project`（项目工作区 / 交付物）：仍然是 write 档，只读成员 `403 role_insufficient`（文案逐字不变）；
#   3. `guest`：两个归属都 403（只读链接访客没有文件系统）；
#   4. 归属决定闸位，不信任声明：带了 `session_id` 时以那个会话的归属为准，声明与归属打架回 400 `bad_request`；
#      挂到项目会话上那一步（`uploads.resolve`）按目标会话的归属**重判**一次，只读成员过不去。
#
# 跑：cd core && uv run --frozen pytest tests/group/test_upload_scope_gate.py -q -p no:cacheprovider -o addopts=""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from pam.base.rpc_base import RpcError
from pam.group_core.errors import GroupError
from pam.group_core.principal import ProjectRole
from pam.identity import trust
from pam.identity.principal import (
    UPLOAD_SCOPE_PROJECT,
    UPLOAD_SCOPE_SESSION,
    Principal,
    principal_of_claims,
    require_upload,
    upload_scope_of,
)

from .test_identity_plane import _fixture  # 真核 + owner / read / write 三套真令牌
from .test_identity_plane import client, core  # noqa: F401  （同目录夹具：真 Gateway + 打开 group 模块的核）

BODY = b"hello avatar"  # 纯文本附件：不触发媒体识别，用例不等识别窗口


# ---------------------------------------------------------------- 小工具


def _hdr(tok: str) -> dict:
    return {"Authorization": f"Bearer {tok}"}


async def _post_begin(client, tok: str, **body):  # noqa: F811  （client 是夹具）
    """POST /v1/uploads 原样返回 (status, 响应体文字)；用例自己判状态，不在这里吞掉失败原因。"""
    r = await client.post("/v1/uploads", json=body, headers=_hdr(tok))
    return r.status, await r.text()


async def _upload(client, tok: str, name: str = "笔记.txt", data: bytes = BODY, **body):  # noqa: F811
    """一条完整的续传上传：begin → PUT 一块 → 附件项；任一步不是 200 就抛断言带原话。"""
    st, text = await _post_begin(client, tok, name=name, size=len(data), **body)
    assert st == 200, f"begin 期望 200，实际 {st}：{text}"
    up = json.loads(text)
    r = await client.put(f"/v1/uploads/{up['upload_id']}?offset=0", data=data, headers=_hdr(tok))
    assert r.status == 200, f"PUT 期望 200，实际 {r.status}：{await r.text()}"
    return (await r.json())["file"]


def _codes(principal: Principal) -> tuple[str, str]:
    """(session, project) 两个归属下的判定结果：'ok' 或错误码。"""
    out = []
    for scope in (UPLOAD_SCOPE_SESSION, UPLOAD_SCOPE_PROJECT):
        try:
            require_upload(principal, scope=scope)
            out.append("ok")
        except GroupError as e:
            out.append(e.code)
    return out[0], out[1]


def _project_session(app, fx) -> str:
    """一条项目旁聊的会话行（与 `project.chat.authorize_chat` 写进 context 的键同源）。"""
    return app.session_store.new_session("side", title="项目旁聊",
                                         context={"project_chat": True, "project_id": fx.pid,
                                                  "project_root": str(fx.root), "member_id": "mem_owner"})


# ---------------------------------------------------------------- 1. 闸位真值表（身份 × 归属）


def test_gate_truth_table_by_plane() -> None:
    """owner / write 两个归属都放行；read 只有 session；guest 两个都拒；管理员平面只能读。"""
    owner = Principal.local_owner("h1")
    write = Principal.team_member("tm", "mem_w", project_roles={UPLOAD_SCOPE_PROJECT: ProjectRole.WRITE})
    read = Principal.team_member("tm", "mem_r", project_roles={"*": ProjectRole.READ})
    read2 = Principal.team_member("tm", "mem_r2", project_roles={"prj_1": ProjectRole.READ})
    none = Principal.team_member("tm", "mem_n", project_roles={})
    guest = Principal.guest({"project_id": "prj_1"})
    admin = Principal.enterprise_admin("h1")

    assert _codes(owner) == ("ok", "ok")
    assert _codes(write) == ("ok", "ok")
    assert _codes(read) == ("ok", "role_insufficient")  # ← K20 的 P1：聊天附件不再被项目写闸误杀
    assert _codes(read2) == ("ok", "role_insufficient")
    assert _codes(none) == ("ok", "role_insufficient")  # 没档位 = 没有写共享工作区的资格，但聊天附件与 chat.send 同档
    assert _codes(guest) == ("fence_denied", "fence_denied")
    assert _codes(admin) == ("readonly_admin_violation", "readonly_admin_violation")


def test_scope_vocabulary_is_one_fact() -> None:
    """scope 只认两个词，空 = 没声明（None），别的值抛 ValueError（HTTP 面 400），不悄悄降级成 session。"""
    assert upload_scope_of(None) is None and upload_scope_of("") is None
    assert upload_scope_of("project") == UPLOAD_SCOPE_PROJECT and upload_scope_of(" SESSION ") == UPLOAD_SCOPE_SESSION
    with pytest.raises(ValueError):
        upload_scope_of("write")


# ---------------------------------------------------------------- 2. read 成员：session 能传、project 不能


async def test_read_member_session_upload_then_attach_to_own_chat(client, core, tmp_path: Path, fake_llm) -> None:  # noqa: F811
    """read 成员的聊天附件：`POST /v1/uploads`（缺省 scope）200 → 传满 → 挂到自己的会话上 200，历史里带附件。"""
    fx = await _fixture(client, core, tmp_path)
    try:
        att = await _upload(client, fx.read.token)  # 不写 scope：缺省就是聊天附件（老端的行为一个字不改）
        assert att["file_id"].startswith("upl_") and att["name"] == "笔记.txt"
        assert core.uploads.get(att["file_id"])["scope"] == UPLOAD_SCOPE_SESSION

        sid = core.session_store.main_session_id()
        fake_llm.push("收到，你的笔记我看了。")
        got = await fx.read.ok("chat.stream", {"session_id": sid,
                                               "items": [{"type": "text", "text": "看看这份笔记"},
                                                         {"type": "file", "file_id": att["file_id"]}]})
        assert got["message_id"]
        hist = await fx.read.ok("chat.history", {"session_id": sid, "limit": 10})
        user = next(m for m in hist["messages"] if m["message_id"] == got["message_id"])
        assert [a["file_id"] for a in user["attachments"]] == [att["file_id"]]
        assert core.uploads.get(att["file_id"])["session_id"] == sid  # 认领到这条会话名下
    finally:
        await fx.close()


async def test_read_member_project_upload_is_403_with_same_188_byte_body(client, core, tmp_path: Path) -> None:  # noqa: F811
    """read 成员 `scope=project`：403 `role_insufficient`，文案与 K20 复算的那句逐字一致（188 B 的出处）。"""
    fx = await _fixture(client, core, tmp_path)
    try:
        st, text = await _post_begin(client, fx.read.token, name="底稿.txt", size=3, scope="project")
        assert st == 403, text
        body = json.loads(text)["error"]
        assert body["code"] == "role_insufficient" and body["status"] == 403
        msg = f"{fx.member_ids['read']} 是只读成员：上传文件需要 write 档（read）"
        assert body["message"] == msg
        same = json.dumps({"error": {"code": "role_insufficient", "message": msg, "status": 403}}, ensure_ascii=True)
        assert len(same.encode()) == len(text.encode()) == 188  # K20 核日志里那条 `403 188 B` 的同一条式子（成员号 16 位）
        # 同一令牌其他动作不受影响（403 只就地提示，不清登录态）
        assert (await fx.read.ok("projects.get", {"project_id": fx.pid}))["project"]["project_id"] == fx.pid
    finally:
        await fx.close()


async def test_owner_and_write_member_both_scopes_are_200(client, core, tmp_path: Path) -> None:  # noqa: F811
    """owner / write 成员：session 与 project 两个归属都能传（项目文件本来就该他们传）。"""
    fx = await _fixture(client, core, tmp_path)
    try:
        for dev, who in ((fx.owner, "owner"), (fx.write, "write 成员")):
            for scope in (UPLOAD_SCOPE_SESSION, UPLOAD_SCOPE_PROJECT):
                att = await _upload(client, dev.token, name=f"{who}-{scope}.txt", scope=scope)
                assert core.uploads.get(att["file_id"])["scope"] == scope, (who, scope)
    finally:
        await fx.close()


async def test_chunk_gate_rechecks_the_session_scope(client, core, tmp_path: Path) -> None:  # noqa: F811
    """「先建会话、后改角色」：owner 建了 project 会话，read 成员拿同一个 upload_id 传块 → 403（不看请求里的身份宽松处）。"""
    fx = await _fixture(client, core, tmp_path)
    try:
        st, text = await _post_begin(client, fx.owner.token, name="底稿.txt", size=len(BODY), scope="project")
        assert st == 200, text
        uid = json.loads(text)["upload_id"]
        r = await client.put(f"/v1/uploads/{uid}?offset=0", data=BODY, headers=_hdr(fx.read.token))
        assert r.status == 403, await r.text()
        assert (await r.json())["error"]["code"] == "role_insufficient"
        # owner 接着传完（会话没被那一块弄坏）
        r = await client.put(f"/v1/uploads/{uid}?offset=0", data=BODY, headers=_hdr(fx.owner.token))
        assert r.status == 200 and (await r.json())["file"]["file_id"].startswith("upl_")
    finally:
        await fx.close()


# ---------------------------------------------------------------- 3. guest：任一 scope 都拒


@pytest.mark.parametrize("scope", ["", "session", "project"])
async def test_guest_cannot_upload_any_scope(client, core, monkeypatch, scope: str) -> None:  # noqa: F811
    """只读访客（无账号的分享链接）两个归属都 403 `fence_denied`：访客平面没有文件系统。

    访客令牌不走 bearer（分享链接在 `/v1/shared/` 里自己换成 guest 主体），所以这里直接把 claims 换成访客的，
    验的是**处理器那一层**的判定（与真分享链接同一条 `resolve_principal`）。
    """
    monkeypatch.setattr(trust, "bearer", lambda *a, **k: {"guest_scope": {"project_id": "prj_guest"}})
    body = {"name": "x.txt", "size": 3}
    if scope:
        body["scope"] = scope
    r = await client.post("/v1/uploads", json=body, headers=_hdr("guest"))  # bearer 已换成访客 claims
    assert r.status == 403, await r.text()
    assert (await r.json())["error"]["code"] == "fence_denied"
    assert not list(core.uploads._sess_dir().glob("ups_*.json"))  # 拒绝在 begin 之前：一个上传会话都没建出来


# ---------------------------------------------------------------- 4. 声明与归属：不许先拿 session 再挂项目


async def test_declared_scope_must_match_the_session_attribution(client, core, tmp_path: Path) -> None:  # noqa: F811
    """带了 `session_id` 就以那个会话的归属为准：声明与归属打架 → 400（不猜、不悄悄按其中一个走）。"""
    fx = await _fixture(client, core, tmp_path)
    try:
        main = core.session_store.main_session_id()
        project = _project_session(core, fx)

        st, text = await _post_begin(client, fx.owner.token, name="x.txt", size=1, session_id=main, scope="project")
        assert st == 400 and json.loads(text)["error"]["code"] == "bad_request", text
        st, text = await _post_begin(client, fx.owner.token, name="x.txt", size=1, session_id=project, scope="session")
        assert st == 400 and json.loads(text)["error"]["code"] == "bad_request", text
        # 不声明 scope 时按会话归属推导：项目旁聊 = project（owner 有 write 档，照常 200）
        st, text = await _post_begin(client, fx.owner.token, name="x.txt", size=1, session_id=project)
        assert st == 200, text
        assert core.uploads.scope_of(json.loads(text)["upload_id"]) == UPLOAD_SCOPE_PROJECT
        # 认不出的 scope：400，不是悄悄当 session
        st, text = await _post_begin(client, fx.owner.token, name="x.txt", size=1, scope="write")
        assert st == 400 and json.loads(text)["error"]["code"] == "bad_request", text
    finally:
        await fx.close()


async def test_session_declared_upload_cannot_be_attached_to_a_project(client, core, tmp_path: Path) -> None:  # noqa: F811
    """声明成聊天附件的文件要挂到项目旁聊上：按**目标归属**重判，read 成员 `role_insufficient`（不能绕过）。

    同一个文件由 write 成员挂上去则通过，并把这一行的 scope 对齐成 project —— 声明与最终归属在这里对齐。
    """
    fx = await _fixture(client, core, tmp_path)
    try:
        att = await _upload(client, fx.read.token)  # 缺省 scope=session
        project = _project_session(core, fx)
        p_read = principal_of_claims(core, core.auth.check_access(fx.read.token))
        with pytest.raises(RpcError) as e:
            core.uploads.resolve([att["file_id"]], project, p_read)
        assert e.value.code == "role_insufficient"
        assert core.uploads.get(att["file_id"])["session_id"] is None  # 被拒的那次不留下半截认领

        p_write = principal_of_claims(core, core.auth.check_access(fx.write.token))
        core.uploads.resolve([att["file_id"]], project, p_write)
        row = core.uploads.get(att["file_id"])
        assert row["session_id"] == project and row["scope"] == UPLOAD_SCOPE_PROJECT
    finally:
        await fx.close()
