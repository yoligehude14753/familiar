# Group 五个域模块接入网关（Worker L 的最后一段接线）：RPC 路由注册 + 模块开关双保险 + 鉴权拒绝 +
# 访客只读端点（private / 撤销 / 写方法）+ 采集管线的 fire-and-forget 挂载。
# 跑：cd core && .venv/bin/python -m pytest tests/group/test_rpc_wiring.py -q
from __future__ import annotations

import asyncio
import json
import types
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from conftest import bg_tasks

from pam.base.rpc_base import RpcError
from pam.entry import files_http
from pam.entry.rpc import DOMAINS, Rpc
from pam.identity.principal import Principal
from pam.iteration import archiver, ledger, pipeline
from pam.iteration.ingestion import IngestingPipeline
from pam.modules import load_registry
from pam.project import service as project_service
from pam.review import job_store
from pam.share_sync import links
from pam.team import store as team_store

GROUP_MODULES = ("team", "project", "iteration", "review", "share_sync")
# 每个模块「打开后必须能调」的代表方法（关着时一律 module_disabled）
SMOKE = {
    "team": "team.info",
    "project": "projects.page",
    "iteration": "iterations.list",
    "review": "reviews.list",
    "share_sync": "shares.list",
}


class Conn:
    """网关那条连接的替身：who 就是登录令牌里的 claims（identity.principal 从这里解析 Principal）。"""

    def __init__(self, **who):
        self.who = who or None
        self.public = False


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def on(app, *mids: str) -> None:
    """打开模块；顺手把域模块要用的表建好（建表属主是 team.store，Core 启动时也走这一处）。"""
    for mid in mids:
        app.modules.set(mid, True)
    team_store.ensure_schema(app.db)
    if "share_sync" in mids:
        links.ensure_schema(app.db)


@pytest.fixture()
def wired(app):
    """一个能建项目的 App：团队表 + 链接表建好，五个模块默认关着（和出厂一样）。"""
    team_store.ensure_schema(app.db)
    links.ensure_schema(app.db)
    return app


def make_project(app, where: Path, name: str = "某项目") -> tuple[Path, str]:
    where.mkdir(parents=True, exist_ok=True)
    pid = project_service.create_project(app.db, where, name=name, kind="finance", owner_member="mem_owner",
                                        team_id="tm_local")
    return where, pid


def add_ledger_row(root: Path, pid: str, it_id: str = "it_0001", summary: str = "第一版：把底稿整理成交付物",
                   *, visibility: str = "team") -> dict:
    """往账本追加一条合法的 add 行（走属主的 append_events_sync，行要过 group_core 校验器）。"""
    row = {"op": "add", "it_id": it_id, "project_id": pid, "version": "v1", "parent": None,
           "at": "2026-12-11T10:00:00+08:00", "by": "mem_owner", "session_id": "sess_a",
           "checkpoint": {}, "changes": [], "summary": summary, "flags": [], "visibility": visibility}
    ledger.append_events_sync(project_service.ledger_path(str(root)), [row])
    return row


def archive_fixture(root: Path, session_id: str, *, visibility: str) -> Path:
    """手写一份会话归档 + 索引（归档器自己的写入口要真会话行，这里只测访客路由的可见性判定）。"""
    sess_dir = archiver.sessions_dir(str(root))
    sess_dir.mkdir(parents=True, exist_ok=True)
    path = sess_dir / f"{archiver.file_stem(session_id)}.jsonl"
    path.write_text(json.dumps({"kind": "meta", "session_id": session_id}, ensure_ascii=False) + "\n"
                    + json.dumps({"kind": "msg", "role": "user", "text": "帮我算一下"}, ensure_ascii=False) + "\n",
                    encoding="utf-8")
    index = archiver.read_index(str(root))
    index["sessions"][session_id] = {"id": session_id, "it_id": "it_0001", "visibility": visibility,
                                     "summary": "示例会话", "bytes": path.stat().st_size,
                                     "parts": [path.name], "path": path.name,
                                     "archived_at": "2026-12-11T10:00:00+08:00"}
    archiver._write_index(str(root), index)
    return path


# ---------------------------------------------------------------- 1 域名表与路由


def test_domains_carry_five_group_entries(app):
    names = [name for name, _extra in DOMAINS]
    for name in ("team.rpc", "project.rpc", "iteration.rpc", "review.rpc", "share_sync.rpc"):
        assert name in names, f"{name} 没接进 entry/rpc.py 的 DOMAINS"
    r = rpc(app)
    names_ = r.route_names()
    for mid, method in SMOKE.items():
        assert method in names_, f"{mid} 的代表方法 {method} 没登记"
    assert "iterations.fork" in names_ and "sessions.read" in names_
    # WP-02 下线的方法：不再登记（调用走 unknown_method，而不是 denied / 403）
    for gone in ("sessions.context.set_visibility", "projects.acl.list", "projects.acl.set"):
        assert gone not in names_, f"{gone} 已下线，不该还在路由表里"


async def test_module_off_answers_module_disabled(app):
    """模块关着：代表方法一律 module_disabled（框架 owns.rpc 拦在前面，处理函数里还有第二道）。"""
    r = rpc(app)
    for mid, method in SMOKE.items():
        assert app.modules.enabled(mid) is False
        with pytest.raises(RpcError) as e:
            # iterations.list / shares.list 要 project_id：关着的模块不该走到参数校验那一步
            await r.call(method, {"project_id": "prj_none"})
        assert e.value.code == "module_disabled", (mid, e.value.code)


async def test_module_on_registers_and_calls(app):
    on(app, *GROUP_MODULES)
    r = rpc(app)
    info = await r.call("team.info", {})
    assert info["team"]["team_id"] == "tm_local" and info["me"]["member_id"] == "mem_owner"
    assert info["policy"]["default_role"] in ("read", "write")  # 两档（旧 6 角色已下线）
    assert (await r.call("projects.page", {}))["projects"]["total"] == 0
    with pytest.raises(RpcError) as e:
        await r.call("reviews.list", {"project_id": "prj_none"})  # 打开后先认项目，项目不存在就是契约码
    assert e.value.code == "project_not_found"


async def test_unauthorized_principal_is_rejected(app):
    """未授权主体：read 档成员调团队管理动作 → role_insufficient；空 scope 的访客碰项目 → fence_denied。"""
    on(app, "team", "project")
    r = rpc(app)
    viewer = Conn(host_id="h1", member_id="mem_v", team_id="tm_local", role_default="read")
    with pytest.raises(RpcError) as e:
        await r.call("team.info", {}, viewer)
    assert e.value.code == "role_insufficient"
    guest = Conn(kind="guest", guest_scope={}, host_id="g1")  # 空 scope 的访客：什么都读不到
    _, pid = make_project(app, Path(app.ws.root) / "projects" / "甲项目")
    with pytest.raises(RpcError) as e:
        await r.call("projects.get", {"project_id": pid}, guest)
    assert e.value.code == "fence_denied"  # 访客越界 = 围栏外的 403（不是 not_found，也不再是 project_forbidden）


async def test_owner_can_create_project_and_read_it_back(app, tmp_path):
    on(app, "project")
    r = rpc(app)
    root = tmp_path / "项目A"
    made = await r.call("projects.create", {"name": "项目A", "root": str(root), "kind": "finance"})
    pid = made["project"]["project_id"]
    assert pid.startswith("prj_")
    got = await r.call("projects.get", {"project_id": pid})
    assert got["project"]["name"] == "项目A" and got["project"]["role"] == "write"
    page = await r.call("projects.page", {})
    assert [p["project_id"] for p in page["projects"]["items"]] == [pid]
    members = await r.call("projects.members.list", {"project_id": pid})
    assert members["members"]["items"][0]["member_id"] == "mem_owner"
    # 加成员的档位只有 read / write（路径级 ACL 已随 project_acl 下线）
    added = await r.call("projects.members.add", {"project_id": pid, "member_id": "mem_owner", "role": "read"})
    assert added["member"]["role"] == "read"


async def test_missing_project_maps_to_contract_code(app):
    """GroupError → RpcError：码逐字保留（§3.4 的 project_not_found），不是 internal。"""
    on(app, "project")
    with pytest.raises(RpcError) as e:
        await rpc(app).call("projects.get", {"project_id": "prj_nope"})
    assert e.value.code == "project_not_found" and "找不到这个项目" in str(e.value)


# ---------------------------------------------------------------- 2 迭代记录


async def test_iterations_list_get_rebuild(app, tmp_path):
    on(app, "iteration", "project")
    root, pid = make_project(app, tmp_path / "项目B")
    add_ledger_row(root, pid)
    r = rpc(app)
    page = await r.call("iterations.list", {"project_id": pid})
    assert page["iterations"]["total"] == 1 and page["iterations"]["items"][0]["it_id"] == "it_0001"
    one = await r.call("iterations.get", {"project_id": pid, "it_id": "it_0001"})
    assert one["iteration"]["it_id"] == "it_0001" and any("it_0001" in ln for ln in one["lines"])
    missing = await r.call("iterations.get", {"project_id": pid, "it_id": "it_0404"})
    assert missing["iteration"] is None
    rebuilt = await r.call("iterations.rebuild", {"project_id": pid})
    assert rebuilt["rebuilt"] is True and rebuilt["records"] == 1
    assert Path(rebuilt["md"]).is_file()
    manual = await r.call("iterations.record_manual", {"project_id": pid, "summary": "手动补记一条"})
    assert manual["iteration"]["it_id"] != "it_0001" and "manual" in manual["iteration"]["flags"]


async def test_iterations_fork_says_not_implemented_without_history(app, tmp_path):
    """fork 落地了（FIX-10），但这一版没有文件快照时回 not_implemented + 人话（不许再借 module_disabled 让端上
    以为「功能关着」，也不许静默成功）。正常路径见 tests/group/test_fork.py。"""
    on(app, "iteration", "project")
    root, pid = make_project(app, tmp_path / "项目C")
    add_ledger_row(root, pid)
    with pytest.raises(RpcError) as e:
        await rpc(app).call("iterations.fork", {"project_id": pid, "target_it_id": "it_0001"})
    assert e.value.code == "not_implemented"
    assert "版本历史" in str(e.value) or "文件快照" in str(e.value)


async def test_sessions_context_set_visibility_is_gone(app):
    """`sessions.context.set_visibility` 已下线（WP-02）：调用直接 unknown_method，不写任何可见性。"""
    on(app, "iteration")
    with app.db.write() as c:
        c.execute("INSERT OR REPLACE INTO sessions(session_id, kind, title, context, created_at, updated_at)"
                  " VALUES(?,?,?,?,?,?)",
                  ("sess_vis", "main", "会话", json.dumps({"member_id": "mem_owner"}), 1.0, 1.0))
    with pytest.raises(RpcError) as e:
        await rpc(app).call("sessions.context.set_visibility",
                            {"session_id": "sess_vis", "visibility": "redacted"})
    assert e.value.code == "unknown_method"
    row = app.db.one("SELECT context FROM sessions WHERE session_id=?", ("sess_vis",))
    assert "visibility" not in json.loads(row["context"])


async def test_sessions_read_is_fully_shared_in_project(app, tmp_path):
    """原会话只读正文：共享项目内 100% 全共享 —— 别人的会话也能读，`private` 字段恒 false。"""
    on(app, "iteration", "project", "team")
    root, pid = make_project(app, tmp_path / "会话项目")
    archive_fixture(root, "sess_p", visibility="private")
    with app.db.write() as c:
        c.execute("INSERT OR REPLACE INTO sessions(session_id, kind, title, context, created_at, updated_at)"
                  " VALUES(?,?,?,?,?,?)",
                  ("sess_p", "main", "私有会话",
                   json.dumps({"member_id": "mem_other", "visibility": "private", "project_id": pid}), 1.0, 1.0))
    r = rpc(app)
    # 老数据的 visibility=private 读成全共享（迁移读取），正文照给
    got = await r.call("sessions.read", {"project_id": pid, "session_id": "sess_p"})
    assert got["private"] is False and got["messages"][0]["text"] == "帮我算一下"
    with app.db.write() as c:
        c.execute("UPDATE sessions SET context=? WHERE session_id=?",
                  (json.dumps({"member_id": "mem_owner", "project_id": pid}), "sess_p"))
    again = await r.call("sessions.read", {"project_id": pid, "session_id": "sess_p"})
    assert again["private"] is False and again["messages"] == got["messages"]


# ---------------------------------------------------------------- 3 检视


async def test_reviews_lifecycle(app, tmp_path):
    on(app, "review", "iteration", "project")
    root, pid = make_project(app, tmp_path / "项目D")
    add_ledger_row(root, pid)
    r = rpc(app)
    fresh = await r.call("reviews.get", {"project_id": pid, "iteration": "it_0001"})
    assert fresh["review"] is None and fresh["state"] == "not_reviewed"
    started = await r.call("reviews.start", {"project_id": pid, "iteration": "it_0001"})
    # 真异步任务流：start 只把任务交出去（不在调用栈上跑模型），结论要等后台任务落盘再读
    await asyncio.gather(*bg_tasks(f"review.job:{started['review_id']}:"), return_exceptions=True)
    review = job_store.read_review(root, started["review_id"])
    assert review["iteration"] == "it_0001" and review["verdict"] in ("pass", "suspect", "fail")
    # WP-03：检视结论落 `.familiar/reviews/<review_id>/`（检视流独立），不再按 it_id 建目录。
    rid = started["review_id"]
    assert (root / ".familiar" / "reviews" / rid / "review.json").is_file()
    assert (root / ".familiar" / "reviews" / rid / "report.md").is_file()
    got = await r.call("reviews.get", {"project_id": pid, "iteration": "it_0001"})
    assert got["state"] == "done" and got["review"]["review_id"] == review["review_id"] and got["report_md"]
    listed = await r.call("reviews.list", {"project_id": pid})
    assert listed["reviews"]["items"][0]["review_id"] == review["review_id"]
    appeal = await r.call("reviews.appeal", {"project_id": pid, "review_id": review["review_id"],
                                            "reason": "这条证据我补过了"})
    assert appeal["appeal_id"].startswith("fb_")
    cancelled = await r.call("reviews.cancel", {"project_id": pid, "review_id": review["review_id"]})
    assert cancelled["cancelled"] is False


async def test_review_profiles(app):
    on(app, "review")
    r = rpc(app)
    listed = await r.call("reviews.profile.list", {})
    assert "default_reviewer" in {p["name"] for p in listed["profiles"]}
    await r.call("reviews.profile.set", {"name": "strict", "timeout_s": 300, "rules_only": True})
    listed = await r.call("reviews.profile.list", {})
    strict = next(p for p in listed["profiles"] if p["name"] == "strict")
    assert strict["timeout_s"] == 300 and strict["rules_only"] is True


# ---------------------------------------------------------------- 4 只读链接与访客端点


async def test_shares_create_list_revoke(app, tmp_path):
    on(app, "share_sync", "project")
    _root, pid = make_project(app, tmp_path / "项目E")
    r = rpc(app)
    made = await r.call("shares.create", {"project_id": pid})
    assert made["url"] == f"/v1/shared/{made['tok']}/" and made["expires_at"]  # Review §2.3：统一带尾斜杠
    listed = await r.call("shares.list", {"project_id": pid})
    assert listed["shares"]["total"] == 1 and listed["shares"]["items"][0]["hits"] == 0
    revoked = await r.call("shares.revoke", {"project_id": pid, "tok": made["tok"]})
    assert revoked["revoked"] is True and revoked["project_id"] == pid
    assert (await r.call("shares.list", {"project_id": pid}))["shares"]["total"] == 0
    assert links.resolve(app.db, made["tok"]) is None


async def test_shares_revoke_exclusive_args_judged_by_value(app, tmp_path):
    """P1-2：`shares.revoke` 的二选一由领域层（links.revoke_link）按「去空白后的值」判，RPC 层只管线缆类型。

    回归点：`{link_id, tok: ""}` 曾被 RPC 层按「键在不在」误拒（`("tok" in p) == ("link_id" in p)`），
    而默认「撤销链接」的端上确实会把没选的那个字段序列化成空串。
    """
    on(app, "share_sync", "project")
    _root, pid = make_project(app, tmp_path / "项目F")
    r = rpc(app)

    async def new_link() -> dict:
        made = await r.call("shares.create", {"project_id": pid})
        items = (await r.call("shares.list", {"project_id": pid}))["shares"]["items"]
        return {"tok": made["tok"], "link_id": items[0]["link_id"]}

    for why, payload in (
        ("有 link_id、tok 是空串", lambda link: {"link_id": link["link_id"], "tok": ""}),
        ("只有 link_id", lambda link: {"link_id": link["link_id"]}),
        ("有 tok、link_id 是空串", lambda link: {"tok": link["tok"], "link_id": ""}),
        ("没选的那个字段给的是空白", lambda link: {"link_id": f" {link['link_id']} ", "tok": "  "}),
    ):
        link = await new_link()
        got = await r.call("shares.revoke", {"project_id": pid, **payload(link)})
        assert got["revoked"] is True and got["project_id"] == pid, why
        assert links.resolve(app.db, link["tok"]) is None, why

    link = await new_link()
    for why, payload in (
        ("两个都给", {"link_id": link["link_id"], "tok": link["tok"]}),
        ("两个都是空串", {"link_id": "", "tok": ""}),
        ("两个键都没有", {}),
        ("两个都是 null", {"link_id": None, "tok": None}),
        ("两个只有空白", {"link_id": "  ", "tok": "\n"}),
    ):
        with pytest.raises(RpcError) as e:
            await r.call("shares.revoke", {"project_id": pid, **payload})
        assert e.value.code == "bad_request", why
    assert links.resolve(app.db, link["tok"]) is not None  # 被拒的请求一条都没撤销

    for key in ("link_id", "tok"):  # 类型不对：RPC 层的线缆约束（键名随 param 回给端上）
        with pytest.raises(RpcError) as e:
            await r.call("shares.revoke", {"project_id": pid, key: 123})
        assert e.value.code == "bad_request" and e.value.extra.get("param") == key, key


@pytest.fixture()
async def shared_client(app):
    """只挂 HTTP 路由（不经网关中间件）：访客端点不需要登录，这正是它要验的。"""
    web_app = web.Application()
    files_http.add_routes(web_app.router, app)
    client = TestClient(TestServer(web_app))
    await client.start_server()
    yield client
    await client.close()


async def _guest_project(app, tmp_path, name: str = "只读项目"):
    on(app, *GROUP_MODULES)
    root, pid = make_project(app, tmp_path / name)
    add_ledger_row(root, pid)
    link = links.create_link(app.db, pid, scope="project", created_by="mem_owner")
    return root, pid, link["tok"]


async def test_shared_endpoints_serve_read_only(app, tmp_path, shared_client):
    root, pid, tok = await _guest_project(app, tmp_path)
    head = await (await shared_client.get(f"/v1/shared/{tok}/")).json()
    assert head["project"]["project_id"] == pid and head["iterations"]["total"] == 1 and head["read_only"] is True
    timeline = await (await shared_client.get(f"/v1/shared/{tok}/timeline?limit=5")).json()
    assert timeline["total"] == 1 and timeline["iterations"][0]["it_id"] == "it_0001"
    one = await (await shared_client.get(f"/v1/shared/{tok}/i/it_0001")).json()
    assert one["iteration"]["it_id"] == "it_0001" and one["lines"]
    sess = (await shared_client.get(f"/v1/shared/{tok}/s/sess_a")).status
    assert sess == 404  # 没有归档：一律 404
    archive_fixture(root, "sess_a", visibility="team")
    got = await (await shared_client.get(f"/v1/shared/{tok}/s/sess_a")).json()
    assert got["session"]["records"][0]["kind"] == "meta"
    # 交付物只读下载：项目内的相对路径给文件，越界一律 404
    (root / "交付物").mkdir(exist_ok=True)
    (root / "交付物" / "回复.md").write_text("# 回复\n", encoding="utf-8")
    ok = await shared_client.get(f"/v1/shared/{tok}/f/交付物/回复.md")
    assert ok.status == 200 and "回复" in (await ok.text())
    assert (await shared_client.get(f"/v1/shared/{tok}/f/../../../etc/passwd")).status == 404
    assert links.list_links(app.db, pid)[0]["hits"] >= 1  # 每解析一次记一次命中


async def test_shared_http_legacy_private_session_is_shared_now(app, tmp_path, shared_client):
    """WP-02（REV-03）：单会话 Private 下线 —— 老数据 visibility=private 的归档对访客照常给（全共享）。"""
    root, _pid, tok = await _guest_project(app, tmp_path, "旧私有项目")
    archive_fixture(root, "sess_a", visibility="private")
    got = await shared_client.get(f"/v1/shared/{tok}/s/sess_a")
    assert got.status == 200
    assert (await got.json())["session"]["session_id"] == "sess_a"


async def test_shared_http_revoked_token_is_404(app, tmp_path, shared_client):
    _root, pid, tok = await _guest_project(app, tmp_path, "撤销项目")
    links.revoke(app.db, tok)
    for path in ("/", "/timeline", "/i/it_0001"):
        assert (await shared_client.get(f"/v1/shared/{tok}{path}")).status == 404
    assert (await shared_client.get("/v1/shared/tok_never_existed/")).status == 404


async def test_shared_http_write_methods_are_405(app, tmp_path, shared_client):
    _root, _pid, tok = await _guest_project(app, tmp_path, "只读方法")
    for method in ("post", "put", "delete"):
        resp = await getattr(shared_client, method)(f"/v1/shared/{tok}/timeline")
        assert resp.status == 405, (method, resp.status)


# ---------------------------------------------------------------- 5 采集管线挂载


def test_app_has_ingestion_pipeline(app):
    from pam.iteration.ingestion import IngestingPipeline
    from pam.iteration.pipeline import IngestionPipeline

    # AR-07 之后装配处叠了一层入账排队层（IngestingPipeline）：内层还是那根 7 阶段管线，外层负责登记任务 + 关停 drain
    assert isinstance(getattr(app, "ingestion", None), IngestingPipeline)
    assert isinstance(app.ingestion.inner, IngestionPipeline)


async def test_ingest_turn_is_fire_and_forget(app):
    """回合收尾只排队、不 await：假管线被调度到才置位，说明 _ingest_turn 当场返回了。
    AR-07：这一笔登记在 app.ingestion（IngestingPipeline）手里，agent 自己不再留 _ingest_tasks。"""
    on(app, "iteration")
    seen: list[str] = []

    class Slow:
        async def on_turn_completed(self, session_id, project_root=None):
            await asyncio.sleep(0.05)
            seen.append("done")
            return {"recorded": False, "reason": "stub", "it_id": None}

    app.ingestion = IngestingPipeline(Slow())
    shim = types.SimpleNamespace(app=app)
    from pam.turn.agent import Agent

    Agent._ingest_turn(shim, "sess_ingest")  # 同步返回 = 没有 await
    assert seen == [] and app.ingestion.pending == 1
    assert await app.ingestion.drain(timeout_s=5.0) == 1
    assert seen == ["done"] and app.ingestion.pending == 0


def test_ingest_turn_skips_when_module_off(app):
    app.modules.set("iteration", False)
    shim = types.SimpleNamespace(app=app)
    from pam.turn.agent import Agent

    Agent._ingest_turn(shim, "sess_ingest")
    assert app.ingestion.pending == 0


# ---------------------------------------------------------------- 6 注册表归属


def test_registry_owns_rpc_matches_registered_methods(app):
    specs = {s.id: s for s in load_registry()}
    on(app, *GROUP_MODULES)
    methods = rpc(app).route_names()
    for mid in GROUP_MODULES:
        for prefix in specs[mid].owns["rpc"]:
            hits = [m for m in methods if (m.startswith(prefix) if prefix.endswith(".") else m == prefix)]
            assert hits, f"{mid}: owns.rpc 写的 {prefix} 一个方法都没管着"
    # 0.6.1 的云电脑页那三条不许被组模块的 owns.rpc 吞掉
    for legacy in ("projects.list", "projects.versions", "projects.rekey"):
        assert app.modules.owner_of_rpc(legacy) is None, legacy
    for mid in GROUP_MODULES:  # 访客端点按前缀归属会连带关掉产物分享：五个模块的 http 一律留空
        assert not specs[mid].owns["http"], mid


def test_owner_of_rpc_gates_each_group_method(app):
    on(app, *GROUP_MODULES)
    for mid, method in SMOKE.items():
        assert app.modules.owner_of_rpc(method) == mid, method
    assert app.modules.owner_of_rpc("iterations.rebuild") == "iteration"
    assert app.modules.owner_of_rpc("sessions.read") == "iteration"
    assert app.modules.owner_of_rpc("sessions.context.set_visibility") is None  # 已下线
    assert app.modules.owner_of_rpc("sync.publish") == "share_sync"
    assert app.modules.owner_of_rpc("member.invite") == "team"
    assert app.modules.owner_of_rpc("projects.doctor") == "project"
    assert app.modules.owner_of_rpc("reviews.start") == "review"


def test_principal_resolution_falls_back_to_owner(app):
    """单用户核零变化：token 里没有成员信息 → OwnerPrincipal(mem_owner)。"""
    from pam.identity.principal import resolve_from_claims

    p = resolve_from_claims(None)
    assert isinstance(p, Principal) and p.member_id == "mem_owner" and p.plane.value == "local_owner"
