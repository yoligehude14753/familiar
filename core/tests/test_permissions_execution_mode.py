# W02 / P16 双层权限：上层软件总闸 > 下层 Agent 执行模式（read_only / workspace / full）+ C3 审批作用域。
# 这里的用例都跑真配置 / 真 SQLite / 真 Sentinel，不对着 mock 断言；App 夹具只在需要整条工具链时用。
from __future__ import annotations

import pathlib
from types import SimpleNamespace

import pytest

from pam.conf import config as conf
from pam.store.db import DB, new_id, now
from pam.store.events import EventBus
from pam.tasking.sentinel import DANGER_SCOPE, Sentinel


# ---------- 配置键：枚举、默认值、落盘、迁移 ----------
def test_default_mode_is_workspace(tmp_path):
    cfg = conf.load_config(tmp_path / "pam")
    assert cfg.execution_mode == "workspace"
    assert conf.execution_mode(cfg) == "workspace"


@pytest.mark.parametrize("mode", ["read_only", "workspace", "full"])
def test_each_mode_round_trips_through_config_file(tmp_path, mode):
    d = tmp_path / "pam"
    cfg = conf.load_config(d)
    out = conf.set_execution_mode(d, mode)
    assert out["written"] and out["execution_mode"] == mode
    assert conf.load_config(d, write_default=False).execution_mode == mode
    assert conf.execution_mode(cfg) == "workspace"  # 落盘不改内存里的那份：就地生效由 RPC 那一步做


def test_bad_mode_value_is_rejected(tmp_path):
    d = tmp_path / "pam"
    conf.load_config(d)
    with pytest.raises(ValueError):
        conf.set_execution_mode(d, "root")
    (d / "config.toml").write_text('[permissions]\nexecution_mode = "root"\n', encoding="utf-8")
    with pytest.raises(ValueError):
        conf.load_config(d, write_default=False)


def test_set_mode_keeps_other_keys_and_comments(tmp_path):
    d = tmp_path / "pam"
    d.mkdir(parents=True)
    (d / "config.toml").write_text('[permissions]\nexec_ask_all = false  # 我自己改的\n\n[locale]\nlanguage = "zh"\n', encoding="utf-8")
    conf.permissions_migration(d)  # 缺 execution_mode：迁移补一行
    assert 'execution_mode = "workspace"' in (d / "config.toml").read_text(encoding="utf-8")
    conf.set_execution_mode(d, "full")
    text = (d / "config.toml").read_text(encoding="utf-8")
    assert 'execution_mode = "full"' in text and "exec_ask_all = false  # 我自己改的" in text and '[locale]' in text


def test_migration_does_not_touch_explicit_choice(tmp_path):
    d = tmp_path / "pam"
    d.mkdir(parents=True)
    (d / "config.toml").write_text('[permissions]\nexecution_mode = "read_only"\n', encoding="utf-8")
    out = conf.permissions_migration(d)
    assert out[conf.EXECUTION_MODE_KEY]["present"] is True and out[conf.EXECUTION_MODE_KEY]["written"] is False
    assert conf.load_config(d, write_default=False).execution_mode == "read_only"


# ---------- grants 新列与 C3 存量收敛 ----------
def _db(tmp_path) -> DB:
    return DB(tmp_path / "pam.db")


def test_grants_has_uses_and_max_uses_columns(tmp_path):
    db = _db(tmp_path)
    cols = {r[1] for r in db.conn.execute("PRAGMA table_info(grants)")}
    assert {"expires_at", "uses", "max_uses"} <= cols


def test_legacy_permanent_danger_grant_is_converged_once(tmp_path):
    """存量迁移 SQL：老库那条全局永久的 exec.danger 授权补上 8 小时寿命与 20 次上限，且只补一次。"""
    db = _db(tmp_path)
    gid = new_id("grt")
    with db.write() as c:
        c.execute("INSERT INTO grants(grant_id,tool,effect,scope_kind,scope_value,lifetime,created_at) "
                  "VALUES(?,?,'allow',?,'rm_rf','durable',?)", (gid, "exec.danger", DANGER_SCOPE, now()))
    db.close()
    db2 = _db(tmp_path)  # 再开一次库 = 跑一遍迁移
    row = db2.one("SELECT * FROM grants WHERE grant_id=?", (gid,))
    assert row["max_uses"] == 20 and row["expires_at"] and row["expires_at"] > now() + 7 * 3600
    first = row["expires_at"]
    db2.close()
    db3 = _db(tmp_path)
    assert db3.one("SELECT expires_at FROM grants WHERE grant_id=?", (gid,))["expires_at"] == first  # 幂等


# ---------- 危险命令授权：会话级 + 寿命 + 次数 ----------
def _sentinel(tmp_path) -> Sentinel:
    db = _db(tmp_path)
    return Sentinel(db, EventBus(db))


def test_danger_grant_has_ttl_and_uses(tmp_path):
    sn = _sentinel(tmp_path)
    gid = sn.grant("exec.danger", "allow", DANGER_SCOPE, "rm_rf", lifetime="session", session_id="s1",
                   expires_at=now() + 28800, max_uses=2)
    g = sn.db.one("SELECT * FROM grants WHERE grant_id=?", (gid,))
    assert g["lifetime"] == "session" and g["max_uses"] == 2 and g["uses"] == 0
    assert sn.match_danger({"classes": ["rm_rf"]}, "s1") is not None  # 用掉一次
    assert sn.db.one("SELECT uses FROM grants WHERE grant_id=?", (gid,))["uses"] == 1
    assert sn.match_danger({"classes": ["rm_rf"]}, "s1") is not None  # 用掉第二次：到上限
    assert sn.db.one("SELECT * FROM grants WHERE grant_id=?", (gid,)) is None  # 用完即删，下一次重新出卡
    assert sn.match_danger({"classes": ["rm_rf"]}, "s1") is None


def test_danger_grant_only_counts_in_its_own_session(tmp_path):
    sn = _sentinel(tmp_path)
    sn.grant("exec.danger", "allow", DANGER_SCOPE, "rm_rf", lifetime="session", session_id="s1",
             expires_at=now() + 28800, max_uses=20)
    assert "rm_rf" in sn.danger_granted(None)  # 诊断查询仍能列出所有会话的授权
    assert sn.match_danger({"classes": ["rm_rf"]}, None) is None
    assert sn.match_danger({"classes": ["rm_rf"]}, "") is None
    assert sn.match_danger({"classes": ["rm_rf"]}, "s2") is None  # 别的对话不受影响
    assert sn.match_danger({"classes": ["rm_rf"]}, "s1") is not None


def test_no_session_cannot_create_reusable_danger_grant(tmp_path):
    sn = _sentinel(tmp_path)
    decision = sn.apply_grant({"tool": "exec.danger", "session_id": None}, "allow_always",
                              {"classes": ["rm_rf"]}, DANGER_SCOPE, "session", False)
    assert decision == ("allow_once", None, None)
    assert sn.active_rules() == []


def test_expired_grant_no_longer_matches(tmp_path):
    sn = _sentinel(tmp_path)
    sn.grant("exec.danger", "allow", DANGER_SCOPE, "rm_rf", lifetime="session", session_id="s1",
             expires_at=now() - 1, max_uses=20)
    assert sn.match_danger({"classes": ["rm_rf"]}, "s1") is None
    assert sn.active_rules() == []  # 到期的不算「还有效的授权」


# ---------- 下层权限闸：read_only / workspace / full ----------
def _file_app(tmp_path, mode: str):
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    return SimpleNamespace(cfg=SimpleNamespace(execution_mode=mode, language="zh", providers=[], data_dir=str(tmp_path)),
                           ws=SimpleNamespace(root=ws), connectors=None)


def test_read_only_refuses_write_and_edit_but_allows_read(tmp_path):
    from pam.tools.file import _mode_gate

    app = _file_app(tmp_path, "read_only")
    assert _mode_gate(app, "read") is None
    for action in ("write", "edit"):
        no = _mode_gate(app, action)
        assert no["code"] == "read_only_mode" and no["error"] == conf.READ_ONLY_REFUSAL


def test_workspace_and_full_do_not_block_writes(tmp_path):
    from pam.tools.file import _mode_gate

    for mode in ("workspace", "full"):
        assert _mode_gate(_file_app(tmp_path, mode), "write") is None


def test_node_roots_whitelist_applies_in_workspace_only(tmp_path):
    from pam.tools.file import _node_path_gate
    from pam.tools.file.node import DEFAULT_NODE_ROOTS, node_path_refusal, node_roots

    app = _file_app(tmp_path, "workspace")
    assert node_roots(app) == DEFAULT_NODE_ROOTS
    assert node_path_refusal(app, "~/Documents/notes.md") is None
    assert node_path_refusal(app, "/Users/someone/Library/Mail/Inbox.mbox")["code"] == "node_path_denied"
    assert node_path_refusal(app, "Documents/notes.md")["error"].startswith("Documents/notes.md 不是绝对路径")
    assert _node_path_gate(app, "/Users/someone/Library/Mail/Inbox.mbox", write=False, nid="n1")["code"] == "node_path_denied"
    full = _file_app(tmp_path, "full")
    assert _node_path_gate(full, "/Users/someone/Library/Mail/Inbox.mbox", write=False, nid="n1") is None  # full 放开白名单


def test_credpaths_still_refuse_in_full_mode(tmp_path):
    """硬红线：完全权限也不放开凭据文件（上层总闸）。"""
    from pam.tools.file import cred_refusal

    app = _file_app(tmp_path, "full")
    app.cfg.providers = []
    no = cred_refusal(app, "/Users/someone/.ssh/id_rsa", "n1")
    assert no and "凭证" in no["error"]


# ---------- exec：只读命令判定与越界 ----------
@pytest.mark.parametrize("cmd,ok", [
    ("ls -la", True), ("cat a.txt", True), ("grep -rn foo .", True), ("git status", True), ("git log --oneline -3", True),
    ("ls | head -3", True), ("sed -n 1,5p f", True),
    ("rm -rf x", False), ("git commit -m x", False), ("ls > out.txt", False), ("python3 -c 'print(1)'", False),
    ("find . -name '*.py' -delete", False), ("sed -i '' s/a/b/ f", False), ("curl -o f https://a.com", False),
    ("bash -c ls", False), ("echo $(whoami)", False),
])
def test_read_only_command_detection(cmd, ok):
    from pam.tools.exec import looks_read_only

    assert looks_read_only(cmd) is ok


def test_outside_paths_flags_home_and_parent_escapes(tmp_path):
    from pam.tools.exec import outside_paths

    app = _file_app(tmp_path, "workspace")
    app.ws.path = lambda rel: (app.ws.root / rel).resolve()
    assert outside_paths(app, {"command": "ls -la"}) == []
    assert outside_paths(app, {"command": "ls /usr/local/bin"}) == []  # 系统目录不打扰
    assert outside_paths(app, {"command": "ls > /dev/null"}) == []
    assert outside_paths(app, {"command": "cat ~/Documents/secret.txt"}) == [str(pathlib.Path.home() / "Documents/secret.txt")]
    assert outside_paths(app, {"command": "cat ../outside.txt"}) == [".."]
    assert outside_paths(app, {"cwd": str(pathlib.Path.home() / "Desktop")}) == [str(pathlib.Path.home() / "Desktop")]


# ---------- RPC 契约名 ----------
def test_permissions_rpc_names_follow_the_contract():
    from pam.entry import approvals_rpc

    routes = approvals_rpc.routes(SimpleNamespace())
    names = {r.name for r in routes}
    assert {"permissions.execution_mode.get", "permissions.execution_mode.set", "permissions.set_execution_mode",
            "permissions.list"} <= names
    assert approvals_rpc.PERMISSIONS_UPDATED == "permissions.updated"


# ---------- RPC：读 / 写 / 事件 / 立即生效（真 App、真库、真 config.toml） ----------
async def test_rpc_switches_mode_persists_and_emits(app):
    import asyncio

    from pam.entry.rpc import Rpc

    rpc = Rpc(app, asyncio.create_task)
    got = await rpc.call("permissions.execution_mode.get", {}, None)
    assert got["execution_mode"] == "workspace" and got["modes"] == ["read_only", "workspace", "full"]
    assert got["read_only_message"] == conf.READ_ONLY_REFUSAL

    out = await rpc.call("permissions.execution_mode.set", {"execution_mode": "full"}, None)
    assert out["execution_mode"] == "full" and out["previous"] == "workspace"
    assert app.cfg.execution_mode == "full"  # 立即生效，不用重启
    assert 'execution_mode = "full"' in (app.cfg.data_dir / "config.toml").read_text(encoding="utf-8")
    ev = app.db.one("SELECT * FROM events WHERE type='permissions.updated' ORDER BY seq DESC LIMIT 1")
    assert ev is not None and '"execution_mode": "full"' in ev["payload"]

    # 同义入口 + 拒非法值
    assert (await rpc.call("permissions.set_execution_mode", {"execution_mode": "read_only"}, None))["execution_mode"] == "read_only"
    with pytest.raises(Exception):
        await rpc.call("permissions.execution_mode.set", {"execution_mode": "root"}, None)


async def test_rpc_read_only_blocks_file_write_through_the_tool(app):
    import asyncio
    import json

    from conftest import unwrap_external
    from pam.base.tool_api import ALLOW_ALL, ToolContext
    from pam.entry.rpc import Rpc
    from pam.store.db import new_id

    await Rpc(app, asyncio.create_task).call("permissions.execution_mode.set", {"execution_mode": "read_only"}, None)
    ctx = ToolContext("main", origin="chat", turn_id=new_id("turn"), allow=ALLOW_ALL)
    out = await app.tool_executor.exec_tool(new_id("call"), "file.write", {"path": "blocked.txt", "content": "x"}, ctx, "msg-host")
    r = json.loads(unwrap_external(out["content"]))
    assert r.get("code") == "read_only_mode" and "仅可查看模式" in r.get("error", "")  # 三端同一句话，模型照实转告
    assert not (app.ws.root / "blocked.txt").exists()


async def test_rpc_read_only_refuses_write_commands_but_runs_read_only_ones(app):
    """只读档：写命令直接拒（不出卡，切档才是办法），看一眼的命令照常跑。"""
    import asyncio
    import json

    from conftest import unwrap_external
    from pam.base.tool_api import ALLOW_ALL, ToolContext
    from pam.entry.rpc import Rpc
    from pam.store.db import new_id

    await Rpc(app, asyncio.create_task).call("permissions.execution_mode.set", {"execution_mode": "read_only"}, None)
    ctx = ToolContext("main", origin="chat", turn_id=new_id("turn"), allow=ALLOW_ALL)

    async def run(**args):
        out = await app.tool_executor.exec_tool(new_id("call"), "exec.run", args, ctx, "msg-host")
        return json.loads(unwrap_external(out["content"]))

    blocked = await run(command="touch made.txt")
    assert blocked.get("code") == "read_only_mode" and not (app.ws.root / "made.txt").exists()
    ok = await run(command="ls -la")
    assert ok.get("exit_code") == 0, ok
    assert not app.db.all("SELECT 1 FROM approvals WHERE tool='exec.danger' AND status='pending'")  # 只读档不出卡


async def test_workspace_mode_cards_only_outside_workspace_paths(app):
    """工作区内修改（默认档）：普通命令不再逐条确认；碰工作区外的位置才出一张卡，拒绝后不执行。"""
    import asyncio
    import json
    import pathlib

    from conftest import unwrap_external
    from pam.base.tool_api import ALLOW_ALL, ToolContext
    from pam.entry.rpc import Rpc
    from pam.store.db import new_id

    await Rpc(app, asyncio.create_task).call("permissions.execution_mode.set", {"execution_mode": "workspace"}, None)
    ctx = ToolContext("main", origin="chat", turn_id=new_id("turn"), allow=ALLOW_ALL)

    async def run(**args):
        out = await app.tool_executor.exec_tool(new_id("call"), "exec.run", args, ctx, "msg-host")
        return json.loads(unwrap_external(out["content"]))

    plain = await run(command="echo in-workspace")
    assert plain.get("exit_code") == 0 and "in-workspace" in str(plain.get("output", ""))
    assert not app.db.all("SELECT 1 FROM approvals WHERE tool='exec.outside_workspace'")

    t = asyncio.create_task(run(command="ls", cwd=str(pathlib.Path.home() / "Desktop")))
    for _ in range(400):
        rows = app.db.all("SELECT * FROM approvals WHERE tool='exec.outside_workspace' AND status='pending' AND audit=0")
        if rows:
            break
        await asyncio.sleep(0.01)
    else:
        raise AssertionError("越出工作区没有出卡")
    app.sentinel.decide(rows[-1]["approval_id"], "deny", by={"via": "card"})
    refused = await t
    assert refused.get("code") == "outside_workspace" and "没有同意" in refused.get("error", "")
    assert refused["business_status"] == "not_run" and refused["retryable"] is False
    assert refused["fail"]["kind"] == "denied" and refused["fail"]["user_action"] == "tell_user"
