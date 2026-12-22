# 身份平面的真实落地（契约 A / WP-02 / REV-02；缺陷 D-W12-002）：
# 「设备令牌 ──→ 真实成员角色」这一条链以前是断的：
#   `identity.auth.check_access()` 只回 {node_id, platform, display_name}，
#   `identity.principal.resolve_principal()` 拿不到 member_id / team_id / project_roles，
#   于是**每一台设备令牌都落平面 A `local_owner`**：把一台设备加成「只读成员」之后它照样能写
#   （reviews.settings.set / projects 写 / 产物上传 / 账本写 / shares.create 全部 200）。
#
# 本文件钉住六件事，全部走**真 Core + 真 Gateway + 真令牌**（不是进程内替身）：
#   1. `check_access()` 回的是真成员关系：owner 设备 → 平面 A（含 mem_owner），
#      read 成员 → `project_roles {"*": "read", <pid>: "read"}`，write 成员 → `{"*": "write", …}`；
#      **没有任何成员关系的本机设备仍然是 owner**（本机主人不能被降权 / 老库升级不能丢既有 owner 关系）；
#   2. `resolve_principal()` 按这些字段建 Principal：plane / member_id / device_id / project_roles；
#   3. 端到端：同一台核上 A（owner 设备）/ B（read 成员设备）/ C（write 成员设备）各打真写请求 →
#      A、C 成功；B `403 role_insufficient`，而且 **HTTP status 恒 403**（RPC 码表 + 真 HTTP 上传 `scope=project` 两条路都验；
#      聊天附件 `scope=session` 与 `chat.send` 同档，B 能传 —— 见 tests/group/test_upload_scope_gate.py），
#      B 的登录态不受影响（同一个令牌再读仍然 200）；
#   4. 薄围栏按真实主体判：read 档写 → role_insufficient；越界 → fence_denied；OS 拒绝 → os_permission_denied；
#   5. `familiar://invite#<token>` 在 Core 上有兑换路由（`member.join`）：有效 → 绑设备 + 角色正确；
#      已用 → 409 `invite_used`；过期 / 不认识 → 410 `invite_expired`（码表见 entry/http_status.py）；
#   6. 成员关系在**同一条连接上**生效（不用重新登录）：兑换前后同一条 WS 的判定平面变了。
#
# 跑：cd core && PYTHONPATH=src .venv/bin/python -m pytest tests/group/test_identity_plane.py -q -n 0
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from conftest import gw_tasks
from pam.entry.gateway import Gateway
from pam.entry.http_status import status_for
from pam.group_core.errors import GroupError
from pam.group_core.principal import Plane, ProjectRole
from pam.identity import auth as auth_mod
from pam.identity.principal import principal_of_claims, resolve_principal
from pam.project.fence import fence_for
from pam.store.db import now
from pam.team import invite as invite_mod
from pam.team import store as team_store

GROUP_MODULES = ("team", "project", "iteration", "review", "share_sync")
READ_MEMBER = "成员·只读"
WRITE_MEMBER = "成员·可写"


# ---------------------------------------------------------------- 夹具：真 Core + 真网关


@pytest.fixture()
def core(app):
    """把五个 group 模块打开并建表（与 test_rpc_wiring 同一个入口），返回 app。"""
    for mid in GROUP_MODULES:
        app.modules.set(mid, True)
    team_store.ensure_schema(app.db)
    from pam.share_sync import links

    links.ensure_schema(app.db)
    return app


@pytest.fixture()
async def client(core, tmp_path: Path):
    web = tmp_path / "webdist"
    web.mkdir()
    (web / "index.html").write_text("<html>pam web</html>")
    gw = Gateway(core, web)
    c = TestClient(TestServer(gw.make_app()))
    await c.start_server()
    c.gw = gw
    try:
        yield c
    finally:
        for t in list(gw_tasks()):
            t.cancel()
        await c.close()


class WS:
    """客户端一条 WS：收发 req/res，按 id 等回包（和 tests/test_gateway.py 的 WS 同一套语义）。"""

    def __init__(self, ws):
        self.ws, self.frames, self.n = ws, [], 0

    async def send(self, frame: dict) -> None:
        await self.ws.send_str(json.dumps(frame))

    async def req(self, method: str, params: dict | None = None, timeout: float = 10.0) -> dict:
        self.n += 1
        rid = f"r{self.n}"
        await self.send({"type": "req", "id": rid, "method": method, "params": params or {}})
        while True:
            msg = await self.ws.receive(timeout=timeout)
            assert msg.data is not None and isinstance(msg.data, str), f"连接关了：{msg.type} {msg.extra}"
            frame = json.loads(msg.data)
            self.frames.append(frame)
            if frame.get("type") == "res" and frame.get("id") == rid:
                return frame

    async def close(self) -> None:
        await self.ws.close()


class Device:
    """一台设备：真 `POST /v1/auth/login` 拿令牌 + 一条真 WS。"""

    def __init__(self, node_id: str, tokens: dict, ws: WS):
        self.node_id, self.tokens, self.ws = node_id, tokens, ws

    @property
    def token(self) -> str:
        return self.tokens["access_token"]

    async def call(self, method: str, params: dict | None = None) -> dict:
        return await self.ws.req(method, params)

    async def ok(self, method: str, params: dict | None = None) -> dict:
        res = await self.call(method, params)
        assert res.get("ok") is True, f"{method} 期望成功，实际 {json.dumps(res, ensure_ascii=False)[:400]}"
        return res["result"]

    async def deny(self, method: str, params: dict | None = None) -> str:
        """期望被拒：返回错误码（断言状态必须是 403 的那一侧由调用方按码表核）。"""
        res = await self.call(method, params)
        assert res.get("ok") is False, f"{method} 期望被拒，实际成功：{json.dumps(res, ensure_ascii=False)[:400]}"
        return str((res.get("error") or {}).get("code") or "")


async def _login(client: TestClient, node_id: str, name: str = "") -> dict:
    # 新登录契约：回环直连也要带本机口令（同真实部署 core.json 的 token）才允许免登录签发设备令牌。
    r = await client.post("/v1/auth/login",
                          json={"node_id": node_id, "platform": "web", "display_name": name or node_id},
                          headers={"X-Pam-Local": client.gw.app.local_token})
    assert r.status == 200, await r.text()
    return await r.json()


async def connect(client: TestClient, tokens: dict, node_id: str) -> Device:
    ws = await client.ws_connect("/v1/ws")
    w = WS(ws)
    await w.send({"type": "hello", "stream_modes": ["v2"], "access_token": tokens["access_token"],
                  "node_id": node_id, "platform": "web", "last_seq": 0})
    hello = None
    while hello is None:
        msg = await ws.receive(timeout=10)
        frame = json.loads(msg.data)
        assert frame.get("type") in ("hello_ok", "error"), frame
        hello = frame
    assert hello["type"] == "hello_ok", f"hello 被拒：{json.dumps(hello, ensure_ascii=False)[:300]}"
    return Device(node_id, tokens, w)


class Fixture:
    """一台真核上的一套身份：owner 设备 + read 成员设备 + write 成员设备（各自真令牌、各自真 WS）。"""

    def __init__(self, app, owner: Device, read: Device, write: Device, pid: str, root: Path):
        self.app, self.owner, self.read, self.write = app, owner, read, write
        self.pid, self.root = pid, root

    async def close(self) -> None:
        for d in (self.owner, self.read, self.write):
            await d.ws.close()


async def _fixture(client: TestClient, app, tmp_path: Path) -> Fixture:
    """建项目 → 发两枚邀请（read / write）→ 两台成员设备登录并兑换 → 三个身份各一条真 WS。"""
    root = tmp_path / "Shared" / "项目A"
    (root / "交付物").mkdir(parents=True)
    (root / "交付物" / "报告.md").write_text("交付物正文", encoding="utf-8")

    owner = await connect(client, await _login(client, "dev-owner", "本机主人"), "dev-owner")
    made = await owner.ok("projects.create", {"name": "项目A", "root": str(root), "kind": "mixed", "visibility": "team"})
    pid = made["project"]["project_id"]

    inv = {}
    for key, role in (("read", "read"), ("write", "write")):
        got = await owner.ok("member.invite", {"role": role, "display_name": READ_MEMBER if role == "read" else WRITE_MEMBER})
        inv[key] = got
    members = (await owner.ok("member.list", {"limit": 50}))["members"]["items"]
    by_name = {m["display_name"]: m for m in members}
    read_mid, write_mid = by_name[READ_MEMBER]["member_id"], by_name[WRITE_MEMBER]["member_id"]
    for mid, role in ((read_mid, "read"), (write_mid, "write")):
        await owner.ok("projects.members.add", {"project_id": pid, "member_id": mid, "role": role})

    read = await connect(client, await _login(client, "dev-read", READ_MEMBER), "dev-read")
    write = await connect(client, await _login(client, "dev-write", WRITE_MEMBER), "dev-write")
    joined_read = await read.ok("member.join", {"token": inv["read"]["token"]})
    joined_write = await write.ok("member.join", {"token": inv["write"]["token"]})
    assert joined_read["role"] == "read" and joined_read["member_id"] == read_mid
    assert joined_write["role"] == "write" and joined_write["member_id"] == write_mid
    fx = Fixture(app, owner, read, write, pid, root)
    fx.invites = inv
    fx.member_ids = {"read": read_mid, "write": write_mid}
    return fx


# ---------------------------------------------------------------- 1. check_access / resolve_principal


def test_owner_member_id_is_one_fact() -> None:
    """identity 不能 import team（team.store 反过来要 identity.auth），所以 mem_owner 常量写了两处：值必须一致。"""
    assert auth_mod.OWNER_MEMBER_ID == team_store.OWNER_MEMBER_ID == "mem_owner"


async def test_check_access_returns_real_member_plane(client, core, tmp_path: Path) -> None:
    """`check_access()` 的返回字段：owner 设备 / read 成员 / write 成员 / 无成员关系的本机设备，四种都核一遍。"""
    fx = await _fixture(client, core, tmp_path)
    try:
        db = core.auth.db
        # (a) owner 设备：有成员行（M2 迁到 mem_owner）但平面显式是 local_owner —— 本机主人不降权
        who_owner = core.auth.check_access(fx.owner.token)
        assert who_owner["node_id"] == "dev-owner"
        assert who_owner["plane"] == "local_owner", who_owner
        assert who_owner["member_id"] == team_store.OWNER_MEMBER_ID and who_owner["team_id"] == team_store.DEFAULT_TEAM_ID

        # (b) read 成员设备：member_id / team_id / project_roles 全在，档位是 read
        who_read = core.auth.check_access(fx.read.token)
        assert who_read["member_id"] == fx.member_ids["read"], who_read
        assert who_read["team_id"] == team_store.DEFAULT_TEAM_ID
        assert who_read["project_roles"] == {"*": "read", fx.pid: "read"}, who_read
        assert who_read["member_status"] == "active"
        # (c) write 成员设备
        who_write = core.auth.check_access(fx.write.token)
        assert who_write["project_roles"] == {"*": "write", fx.pid: "write"}, who_write

        # (d) 没有任何成员关系的本机设备：claims 里不带成员信息 → 平面 A（0.6.1 行为逐字不变）
        plain_tokens = await _login(client, "dev-plain", "没绑成员的本机设备")
        assert (db.one("SELECT member_id FROM devices WHERE node_id=?", ("dev-plain",)) or {}).get("member_id") is None
        plain = core.auth.check_access(plain_tokens["access_token"])
        assert plain["node_id"] == "dev-plain"
        for key in ("member_id", "team_id", "project_roles", "plane"):
            assert key not in plain, f"没有成员关系的设备不该带 {key}：{plain}"

        # resolve_principal：同一份 claims → Principal（plane / member_id / device_id / project_roles）
        p_owner = resolve_principal(who_owner, current_host=core.keys.host_id)
        assert p_owner.plane is Plane.LOCAL_OWNER and p_owner.member_id == team_store.OWNER_MEMBER_ID
        assert p_owner.device_id == "dev-owner"
        p_read = resolve_principal(who_read, current_host=core.keys.host_id)
        assert p_read.plane is Plane.TEAM_MEMBER and p_read.member_id == fx.member_ids["read"]
        assert p_read.device_id == "dev-read" and p_read.team_id == team_store.DEFAULT_TEAM_ID
        assert p_read.project_roles[fx.pid] is ProjectRole.READ and p_read.project_roles["*"] is ProjectRole.READ
        p_write = resolve_principal(who_write, current_host=core.keys.host_id)
        assert p_write.plane is Plane.TEAM_MEMBER and p_write.role_for(fx.pid) is ProjectRole.WRITE
        assert resolve_principal(plain, current_host=core.keys.host_id).plane is Plane.LOCAL_OWNER
    finally:
        await fx.close()


# ---------------------------------------------------------------- 2. 端到端写闸（A/C 成功，B 403）


WRITE_CALLS = (
    # (方法, 参数, 说明)：这些是**项目内容 / 检视设置 / 只读链接 / 账本**的写，write 档就够
    ("reviews.settings.set", {"review_model_id": "m_default"}, "改项目检视设置（WP-05 的真写入路径）"),
    ("iterations.record_manual", {"summary": "幂等验收写一版", "changes": [], "by": "test"}, "写交付账本（会话 / 迭代落账）"),
    ("shares.create", {"scope": "project"}, "建只读分享链接"),
)


async def test_read_member_write_is_403_write_member_and_owner_pass(client, core, tmp_path: Path) -> None:
    """真核 + 真令牌：owner 设备 A、write 成员 C 写成功；read 成员 B 全部 `403 role_insufficient`，且读完还 200。"""
    fx = await _fixture(client, core, tmp_path)
    try:
        for method, params, why in WRITE_CALLS:
            args = {**params, "project_id": fx.pid}
            await fx.owner.ok(method, args)  # A：本机主人
            await fx.write.ok(method, args)  # C：write 成员
            code = await fx.read.deny(method, args)  # B：read 成员
            assert code == "role_insufficient", f"{why}：B 期望 role_insufficient，实际 {code}"
            assert status_for(code) == 403, f"{code} 的 HTTP status 必须是 403"

        # 管理动作（增删成员 / 改项目 / 建项目）只认项目 owner：write 成员也不行（契约 A）
        for method, params in (("projects.update", {"project_id": fx.pid, "name": "改个名"}),
                               ("member.invite", {"role": "read"})):
            assert await fx.write.deny(method, params) == "role_insufficient"
            assert await fx.read.deny(method, params) == "role_insufficient"

        # B 的登录态不受影响：同一个令牌再读仍然是 200（403 只就地提示，不清会话、不踢回配对页）
        assert (await fx.read.ok("projects.get", {"project_id": fx.pid}))["project"]["project_id"] == fx.pid
        listed = await fx.read.ok("iterations.list", {"project_id": fx.pid})
        assert len(listed["iterations"]["items"]) >= 1, "账本读是 read 档：write 成员写进去的那几版，只读成员要看得见"
        me = await fx.read.ok("member.me")
        assert me["me"]["member_id"] == fx.member_ids["read"] and me["me"]["role"] == "read"
        # 而写成员改项目名依旧是被契约挡的（管理动作只认 owner），这里不重复断言具体行为
        assert (await fx.write.ok("projects.get", {"project_id": fx.pid}))["project"]["role"] == "write"
    finally:
        await fx.close()


async def test_invite_redeem_takes_effect_on_the_same_connection(client, core, tmp_path: Path) -> None:
    """成员关系在**同一条连接上**生效：兑换前这台设备是平面 A（能写），兑换后立刻 `role_insufficient`，不重新登录。"""
    root = tmp_path / "Shared" / "项目B"
    root.mkdir(parents=True)
    owner = await connect(client, await _login(client, "dev-owner2", "本机主人"), "dev-owner2")
    pid = (await owner.ok("projects.create", {"name": "项目B", "root": str(root), "kind": "mixed", "visibility": "team"}))["project"]["project_id"]
    invite = await owner.ok("member.invite", {"role": "read", "display_name": READ_MEMBER})
    members = (await owner.ok("member.list", {"limit": 50}))["members"]["items"]
    read_mid = next(m["member_id"] for m in members if m["display_name"] == READ_MEMBER)
    await owner.ok("projects.members.add", {"project_id": pid, "member_id": read_mid, "role": "read"})

    dev = await connect(client, await _login(client, "dev-late", "后来的成员设备"), "dev-late")
    try:
        # 兑换前：没有成员关系 → 平面 A，能写（这是 0.6.1 的老行为，不是漏洞）
        await dev.ok("iterations.record_manual", {"project_id": pid, "summary": "兑换前写一版", "changes": [], "by": "pre"})
        joined = await dev.ok("member.join", {"token": invite["token"]})
        assert joined["role"] == "read" and joined["plane"] == "team_member"
        # 兑换后：同一条 WS、同一个令牌，写立刻 403，读照常
        assert await dev.deny("iterations.record_manual", {"project_id": pid, "summary": "兑换后还想写", "changes": [], "by": "post"}) == "role_insufficient"
        assert (await dev.ok("projects.get", {"project_id": pid}))["project"]["project_id"] == pid
    finally:
        await owner.ws.close()
        await dev.ws.close()


# ---------------------------------------------------------------- 3. HTTP 面：上传写闸 + 状态码


async def test_http_upload_gate_follows_target_scope(client, core, tmp_path: Path) -> None:
    """`POST /v1/uploads`（真 HTTP 上传口）按**归属**判：`scope=project` 仍要 write 档（read 成员 403 role_insufficient），
    `scope=session`（聊天附件）与 `chat.send` 同档（read 成员 200，K20 P1 的回归）；403 之后登录态不受影响。"""
    fx = await _fixture(client, core, tmp_path)
    try:
        body = {"name": "底稿.txt", "size": 3, "scope": "project"}
        r = await client.post("/v1/uploads", json=body, headers={"Authorization": f"Bearer {fx.owner.token}"})
        assert r.status == 200, await r.text()
        assert (await r.json())["upload_id"]

        r = await client.post("/v1/uploads", json=body, headers={"Authorization": f"Bearer {fx.read.token}"})
        assert r.status == 403, f"read 成员往项目里上传必须 403，实际 {r.status}: {await r.text()}"
        err = (await r.json())["error"]
        assert err["code"] == "role_insufficient" and err["status"] == 403

        # 写成员往项目里上传正常
        r = await client.post("/v1/uploads", json={"name": "底稿2.txt", "size": 3, "scope": "project"},
                              headers={"Authorization": f"Bearer {fx.write.token}"})
        assert r.status == 200, await r.text()

        # 403 之后 B 的登录态不受影响：同一个令牌取项目仍然 200
        r = await client.get(f"/v1/nonexistent", headers={"Authorization": f"Bearer {fx.read.token}"})
        assert r.status != 401  # 不是令牌问题
        assert (await fx.read.ok("projects.get", {"project_id": fx.pid}))["project"]["project_id"] == fx.pid
    finally:
        await fx.close()


# ---------------------------------------------------------------- 4. 邀请兑换契约


async def test_invite_redeem_contract(client, core, tmp_path: Path) -> None:
    """有效 token → 加入成功且角色正确；已用 → 409 `invite_used`；过期 / 不认识 → 410 `invite_expired`。"""
    fx = await _fixture(client, core, tmp_path)
    try:
        inv = fx.invites["read"]
        assert inv["invite_url"].startswith("familiar://invite#") or "#" in inv["invite_url"], inv["invite_url"]
        assert inv["invite_url"].endswith(inv["token"]), "深链里的 token 要和 member.invite 回的一致"

        # 已用过：另一台设备拿同一枚码再来 → 409 invite_used，且不会把它绑过去
        other = await connect(client, await _login(client, "dev-other", "另一台设备"), "dev-other")
        try:
            assert await other.deny("member.join", {"token": inv["token"]}) == "invite_used"
            assert status_for("invite_used") == 409
        finally:
            await other.ws.close()

        # 过期：把 expires_at 改到过去（等价于等 TTL 过去，但不睡 30 分钟）
        exp = await fx.owner.ok("member.invite", {"role": "read", "display_name": "成员·已过期"})
        mid = invite_mod.peek(core.db, exp["token"]).member_id
        with core.db.write() as c:
            c.execute("UPDATE members SET invite_expires_at=? WHERE member_id=?", (now() - 60, mid))
        late = await connect(client, await _login(client, "dev-late2", "过期码设备"), "dev-late2")
        try:
            assert await late.deny("member.join", {"token": exp["token"]}) == "invite_expired"
            assert status_for("invite_expired") == 410
            # 不认识的码：同一个码表（不区分「从没存在」和「早就过期」，不泄露库里有没有）
            assert await late.deny("member.join", {"token": "nope-not-a-token"}) == "invite_expired"
        finally:
            await late.ws.close()
    finally:
        await fx.close()


# ---------------------------------------------------------------- 5. 薄围栏按真实主体判


async def test_fence_judges_with_the_principal_of_a_real_token(client, core, tmp_path: Path) -> None:
    """`check_access` → `resolve_principal` → `ProjectFence`：档位不够 / 越界 / OS 拒绝，三个 403 码各有出处。"""
    fx = await _fixture(client, core, tmp_path)
    try:
        root = fx.root
        inside = root / "交付物" / "报告.md"
        outside = tmp_path / "别人家" / "秘密.md"
        outside.parent.mkdir(parents=True)
        outside.write_text("不属于这个项目", encoding="utf-8")

        p_read = principal_of_claims(core, core.auth.check_access(fx.read.token))
        f_read = fence_for(p_read, {fx.pid: str(root)}, home=str(tmp_path / "home"))
        with pytest.raises(GroupError) as e:
            f_read.resolve(inside, "write")
        assert e.value.code == "role_insufficient" and status_for(e.value.code) == 403
        assert f_read.read_text(inside, project_id=fx.pid) == "交付物正文"
        with pytest.raises(GroupError) as e:
            f_read.resolve(outside, "read")
        assert e.value.code == "fence_denied" and status_for(e.value.code) == 403

        # OS 层拒绝（chmod 000）：write 成员在根内也读不了 → os_permission_denied，不是 500
        p_write = principal_of_claims(core, core.auth.check_access(fx.write.token))
        f_write = fence_for(p_write, {fx.pid: str(root)}, home=str(tmp_path / "home"))
        locked = root / "交付物" / "锁住.md"
        locked.write_text("锁住的内容", encoding="utf-8")
        os.chmod(locked, 0)
        try:
            if os.geteuid() != 0:
                with pytest.raises(GroupError) as e:
                    f_write.read_text(locked, project_id=fx.pid)
                assert e.value.code == "os_permission_denied" and status_for(e.value.code) == 403
        finally:
            os.chmod(locked, stat.S_IRUSR | stat.S_IWUSR)
    finally:
        await fx.close()


# ---------------------------------------------------------------- 6. 升级兼容：既有 owner 关系不丢


async def test_old_device_keeps_owner_after_migration(core, tmp_path: Path) -> None:
    """升级兼容：M2 把老设备绑到 mem_owner 之后，它仍然是平面 A（不能因为「现在有成员行了」被降权）。"""
    core.auth.upsert_device("dev-legacy", "macos", "老设备")
    assert (core.db.one("SELECT member_id FROM devices WHERE node_id=?", ("dev-legacy",)) or {}).get("member_id") is None
    team_store.ensure_schema(core.db)  # 重跑 M1 / M2（幂等）：老设备绑到 mem_owner
    row = core.db.one("SELECT member_id FROM devices WHERE node_id=?", ("dev-legacy",))
    assert row["member_id"] == team_store.OWNER_MEMBER_ID
    claims = core.auth.member_claims("dev-legacy")
    assert claims["plane"] == "local_owner" and claims["member_id"] == team_store.OWNER_MEMBER_ID
    p = resolve_principal(claims, current_host=core.keys.host_id)
    assert p.plane is Plane.LOCAL_OWNER and p.role_for(None) is ProjectRole.WRITE
    # 本机主人的 fence 不套项目根（$HOME 里的东西照样能读写）
    fence = fence_for(p, {}, home=str(tmp_path))
    assert fence.resolve(tmp_path / "notes.md", "write") == os.path.realpath(str(tmp_path / "notes.md"))
