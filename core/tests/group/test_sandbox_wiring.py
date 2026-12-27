# T-104 / T-141 调度层接线（Group §2.2 抽象 4，红线 R-04）：路径级沙箱只在工具调度层判一次，工具实现里没有类型判断。
# 覆盖：ctx.sandbox 缺省 None 时与 0.6.1 完全一致（放行）；越界 / ../ / 符号链接逃逸被拒且理由可读；deny_tools 压过 allow_tools；
# exec.run 与 file.write 对 reviewer 一律拒、拒发生在 handler 之前；reviewer 类型出现在 agent_types() 且白名单与 REVIEWER_ALLOW 一致；
# spawn(reviewer) 套只读挂载 + 1 层 + 120s；recover() 不续跑 reviewer（标 failed(restarted) 交回父会话）。
# 跑：cd core && .venv/bin/python -m pytest tests/group/test_sandbox_wiring.py -q
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from conftest import wait_background
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.store.db import new_id, now
from pam.tools import sandbox_why
from pam.tools.sandbox import REVIEWER_ALLOW, REVIEWER_DENY, ExecutionSandbox, MountSpec, reviewer_sandbox
from pam.tools.subagent import subagents as sub_mod
from pam.tools.subagent.subagents import DEFAULT_TYPES, agent_types, allow_of, sandbox_for, sandbox_of, sandbox_spec


@pytest.fixture(autouse=True)
def clean_registry():
    """子 agent 会话 -> 沙箱那张进程内的表：每个用例前后清空，免得互相看到。"""
    sub_mod._SANDBOX_BY_SESSION.clear()
    yield
    sub_mod._SANDBOX_BY_SESSION.clear()


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """项目目录：docs/a.md 可读；link_out 是指向项目外的软链（符号链接逃逸用）。"""
    root = tmp_path / "project"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "a.md").write_text("交付物\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("外面的东西\n", encoding="utf-8")
    os.symlink(str(outside / "secret.md"), str(root / "link_out"))
    return root


def ctx_with(sandbox=None, *, session: str = "main", allow=ALLOW_ALL, agent_type: str | None = None) -> ToolContext:
    return ToolContext(session, origin=Origin.SUBAGENT, audience="subagent", depth=1, turn_id=NO_TURN,
                       allow=allow, agent_type=agent_type, sandbox=sandbox)


# ---------- A. ctx.sandbox 缺省 None：0.6.1 行为零变化 ----------

def test_tool_context_sandbox_defaults_to_none_and_is_inherited(project):
    plain = ctx_with()
    assert plain.sandbox is None  # 没有沙箱 = 不限制
    sb = reviewer_sandbox(project)
    child = ToolContext.from_parent(plain, session_id="sub1", sandbox=sb)
    assert child.sandbox is sb
    assert ToolContext.from_parent(child, session_id="sub2").sandbox is sb  # 再往下派生也继承


def test_no_sandbox_lets_everything_through_as_before(project):
    plain = ctx_with()
    assert sandbox_why(plain, "file.read", {"path": "../../etc/passwd"}) is None
    assert sandbox_why(plain, "file.write", {"path": str(project / "link_out")}) is None
    assert sandbox_why(plain, "exec.run", {"command": "id"}) is None


# ---------- B. 越界路径被调度层拒，理由可读 ----------

def test_parent_escape_rejected_with_readable_reason(project):
    ctx = ctx_with(reviewer_sandbox(project))
    why = sandbox_why(ctx, "file.read", {"path": "../../etc/passwd"})
    assert why and "file.read" in why and "超出了允许访问的目录" in why


def test_absolute_path_outside_mount_rejected(project):
    ctx = ctx_with(reviewer_sandbox(project))
    assert sandbox_why(ctx, "file.read", {"path": "/etc/passwd"})
    assert sandbox_why(ctx, "file.read", {"path": "../outside/secret.md"})


def test_symlink_escape_rejected(project):
    ctx = ctx_with(reviewer_sandbox(project))
    assert sandbox_why(ctx, "file.read", {"path": "link_out"})  # 相对、项目内的软链
    assert sandbox_why(ctx, "file.read", {"path": str(project / "link_out")})  # 绝对也逃不出去


def test_paths_inside_the_mount_pass(project):
    ctx = ctx_with(reviewer_sandbox(project))
    assert sandbox_why(ctx, "file.read", {"path": "docs/a.md"}) is None
    assert sandbox_why(ctx, "file.read", {"path": str(project / "docs" / "a.md")}) is None
    assert sandbox_why(ctx, "file.read", {"path": "docs/../docs/a.md"}) is None  # 项目内的 .. 合法
    assert sandbox_why(ctx, "date", {}) is None


def test_write_on_readonly_mount_rejected(project):
    # 工具放进了 allow，但挂载是 ro：写类动作仍被路径闸门按 write 判掉
    sb = ExecutionSandbox(mounts=(MountSpec(project, "ro"),), allow_tools=frozenset({"file.read", "file.write", "file.edit"}),
                          deny_tools=frozenset())
    assert sandbox_why(ctx_with(sb), "file.write", {"path": "docs/a.md"})
    assert sandbox_why(ctx_with(sb), "file.edit", {"path": "docs/a.md"})
    assert sandbox_why(ctx_with(sb), "file.read", {"path": "docs/a.md"}) is None


# ---------- C. deny_tools 压过 allow_tools；reviewer 的写 / 跑命令一律拒 ----------

def test_deny_beats_allow(project):
    sb = ExecutionSandbox(mounts=(MountSpec(project, "ro"),),
                          allow_tools=frozenset(set(REVIEWER_ALLOW) | {"exec.run", "file.write"}),  # allow 里误写了
                          deny_tools=REVIEWER_DENY)
    why = sandbox_why(ctx_with(sb), "exec.run", {"command": "id"})
    assert why and "exec.run" in why
    assert sandbox_why(ctx_with(sb), "file.write", {"path": "docs/a.md"})


@pytest.mark.parametrize("tool", sorted(REVIEWER_DENY))
def test_reviewer_denied_tools_all_rejected(project, tool):
    ctx = ctx_with(reviewer_sandbox(project), allow=allow_of("reviewer"))
    why = sandbox_why(ctx, tool, {"path": "docs/a.md", "command": "id"})
    assert why and tool in why
    assert sandbox_why(ctx, "file.read", {"path": "docs/a.md"}) is None


def test_reviewer_tool_set_is_the_allowlist(project):
    sb = reviewer_sandbox(project)
    assert sb.allows_tool("file.read") and sb.allows_tool("memory.search")
    for name in ("file.write", "file.delete", "exec.run", "comm.send", "subagent.spawn"):
        assert not sb.allows_tool(name), name
        assert name not in REVIEWER_ALLOW


# ---------- D. 拒在 handler 之前：调度层真拦得住 ----------

async def test_gate_rejects_before_the_handler_runs(app, project):
    ctx = ctx_with(reviewer_sandbox(project))  # allow=ALLOW_ALL：白名单层放行，只剩沙箱这一关
    out = await app.tool_executor.exec_tool(new_id("call"), "file.write",
                                            {"path": str(project / "docs" / "new.md"), "content": "x"}, ctx, "sandbox-host")
    body = json.loads(out["content"])
    assert "error" in body and "file.write" in body["error"]
    assert not (project / "docs" / "new.md").exists()  # handler 根本没跑


async def test_tool_outside_the_allowlist_is_rejected_by_the_same_gate(app, project):
    ctx = ctx_with(reviewer_sandbox(project), allow=ALLOW_ALL)
    out = await app.tool_executor.exec_tool(new_id("call"), "exec.run", {"command": "id"}, ctx, "sandbox-host")
    body = json.loads(out["content"])
    assert "error" in body and "exec.run" in body["error"]


# ---------- E. reviewer 类型：登记、白名单、spawn 挂沙箱 ----------

def test_reviewer_type_is_registered_with_the_readonly_allowlist():
    assert "reviewer" in DEFAULT_TYPES and "reviewer" in agent_types()
    t = agent_types()["reviewer"]
    assert isinstance(t["allow"], list) and frozenset(t["allow"]) == REVIEWER_ALLOW
    assert not (set(t["allow"]) & set(REVIEWER_DENY))  # 写 / 删 / 跑命令 / 发消息 / 再派一个都没有
    assert "只读" in t["description"] and "引用" in t["description"]
    assert allow_of("reviewer") == REVIEWER_ALLOW


def test_reviewer_sandbox_spec_roundtrip(project):
    spec = sandbox_spec(project)
    assert spec["mode"] == "ro" and spec["max_depth"] == 1 and spec["timeout_s"] == 120
    sb = sandbox_of(spec)
    assert sb is not None and sb.mounts[0].mode == "ro" and sb.timeout_s == 120 and sb.max_depth == 1
    assert sandbox_of(None) is None and sandbox_of({}) is None


async def test_spawn_reviewer_binds_a_readonly_sandbox(app, fake_llm, project):
    ctx = ToolContext("main", depth=0, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    r = await app.subagents.spawn(ctx, "审一下交付物", agent_type="reviewer", project_root=project, target_node_id=None)
    assert "error" not in r, r
    sid = r["session_id"]
    spec = app.session_store.session(sid)["context"]["sandbox"]
    assert Path(spec["root"]) == project and spec["mode"] == "ro"
    sb = sandbox_for(sid)
    assert sb is not None and sb.mounts[0].mode == "ro" and sb.max_depth == 1 and sb.timeout_s == 120
    assert sb.allows_tool("file.read") and not sb.allows_tool("exec.run") and not sb.allows_tool("file.write")
    await wait_background(app)
    assert sandbox_for(sid) is None  # 跑完就摘掉，不留着放宽


async def test_spawn_reviewer_defaults_to_the_workspace(app, fake_llm):
    ctx = ToolContext("main", depth=0, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    r = await app.subagents.spawn(ctx, "审一下", agent_type="reviewer", target_node_id=None)
    assert "error" not in r, r
    spec = app.session_store.session(r["session_id"])["context"]["sandbox"]
    assert Path(spec["root"]) == Path(app.ws.root)
    await wait_background(app)


# ---------- F. 重启：reviewer 不续跑，标 failed(restarted) ----------

async def test_recover_does_not_resume_reviewer(app, fake_llm, project):
    aid = new_id("sub")
    parent_ctx = {"session_id": "main", "origin": "chat", "turn_id": None, "unattended": False, "allow": None}
    ctx = {"agent_id": aid, "agent_type": "reviewer", "parent": parent_ctx, "sandbox": sandbox_spec(project)}
    sid = app.session_store.new_session("subagent", title="审交付物", parent_id="main", depth=1, context=ctx)
    app.session_store.add_message(sid, "user", "[子任务]\n审交付物")
    with app.db.write() as c:
        c.execute("INSERT INTO subagents(agent_id,parent_session_id,session_id,depth,title,task,status,model,created_at)"
                  " VALUES(?,?,?,?,?,?,?,?,?)", (aid, "main", sid, 1, "审交付物", "审交付物", "running", "m", now()))
    out = app.subagents.recover()
    assert out["resumed"] == [] and aid in out["interrupted"]
    row = app.db.one("SELECT * FROM subagents WHERE agent_id=?", (aid,))
    assert row["status"] == "failed" and "restarted" in row["error"] and row["delivered"] == 0
    await wait_background(app)


# ---------- G. R-04：工具实现里一句类型判断都没有 ----------

def test_no_tool_implementation_knows_about_reviewer():
    import pam.tools as tools_pkg

    root = Path(tools_pkg.__file__).parent
    bad = [str(p.relative_to(root)) for p in sorted(root.rglob("*.py"))
           if p.name not in ("sandbox.py", "__init__.py") and p.relative_to(root).parts[0] != "subagent"
           and "reviewer" in p.read_text(encoding="utf-8")]
    assert bad == []  # 判定只在调度层（tools/__init__.py:sandbox_why）与类型登记处（subagent/subagents.py）
