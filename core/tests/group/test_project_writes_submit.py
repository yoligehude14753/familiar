# 项目写入提交只有一个入口（P1-1）：`project.chat.submit_project_writes`。
#
# 缺陷原样：正常回合收尾（turn/agent.py:_ingest_turn）与审批通过恢复（turn/turn_tools.py:resume_request）
# 各自手写 `ingestion.submit(...)`，于是恢复那条路 ① 漏传 model、② 不查 iteration 模块开关、
# ③ 提交后不清空 project_writes（随后的回合收尾会把同一批文件再记一版）。
#
# 本文件锁四件事：
#   ① 正常回合收尾：提交带 model / member / 项目根，提交成功后 project_writes 清空；
#   ② 审批恢复：同样带 model，且恢复提交之后回合收尾不再重复提交；
#   ③ iteration 模块关着：两条路径都不提交，路径留在 project_writes 上；
#   ④ 个人回合：只带会话自己的 project_root，带不上 changed_paths / member_id / model —— 个人记忆不进项目账本。
#
# 跑：cd core && uv run pytest tests/group/test_project_writes_submit.py -q -p no:xdist -o addopts=""
from __future__ import annotations

import json
import types
from pathlib import Path

from pam.base.tool_api import ALLOW_ALL, ToolContext
from pam.iteration.ingestion import IngestingPipeline
from pam.project.chat import submit_project_writes

MODEL = "deepseek-chat"
WRITE = "交付物/报告.md"
READ = "底稿/数据.csv"


class Recorder:
    """IngestionPipeline 的替身：把每一笔入账的入参原样记下来（不写账本、不扫文件、不算摘要）。"""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def on_turn_completed(self, session_id, project_root=None, **turn_files):
        self.calls.append({"session_id": session_id, "project_root": project_root, **turn_files})
        return {"recorded": True, "reason": "", "it_id": f"it_{len(self.calls):04d}", "session_id": session_id}


def recording(app) -> Recorder:
    """按装配处的形状换上可观测的管线：真管线外面叠一层 IngestingPipeline（排队与关停等待都还是真的）。"""
    rec = Recorder()
    app.ingestion = IngestingPipeline(rec)
    return rec


def project_ctx(root: Path, *, writes=(WRITE,), reads=(READ,)) -> ToolContext:
    """bind_turn 跑完之后这一轮的 ctx：沙箱挂在项目根上（mounts[0].root 是不变量），四个 project_* 键齐。"""
    ctx = ToolContext(session_id="sess_proj", origin="chat", turn_id="turn_proj", allow=ALLOW_ALL)
    ctx.sandbox = types.SimpleNamespace(mounts=[types.SimpleNamespace(root=root)])
    ctx.turn.update({"project_id": "prj_1", "project_member": "mem_zs", "project_node": "node_a",
                     "project_writes": set(writes), "project_reads": set(reads), "project_model": MODEL})
    return ctx


def project_session(app, context: dict) -> str:
    """一条项目旁聊会话（resume_request 从它的 context 里认项目与身份）。"""
    return app.session_store.new_session(kind="chat", title="项目旁聊", session_id="sess_proj", context=context)


def pending_approval(app, *, sid: str) -> str:
    """一张「已批准、等恢复执行」的卡：resume_request 只认 execution_state='ready' 的那行。"""
    aid = "apr_project_write"
    context = {"audience": "chat", "depth": 0, "allow": ALLOW_ALL.value, "turn": {}}
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,created_at,card,message_id,origin,session_id,"
                  "source_session_id,owner_id,turn_id,invocation_id,executor,execution_tool,execution_payload,"
                  "execution_state,principal,request_context) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (aid, "file.write", "{}", 1.0, "{}", "msg_x", "chat", sid, sid, "turn_proj", "turn_proj",
                   "call_1", "core", "file.write", json.dumps({"path": WRITE, "content": "# 报告\n"}),
                   "ready", "owner", json.dumps(context)))
    return aid


# ---------------------------------------------------------------- ① 正常回合收尾


async def test_turn_end_submits_with_model_and_clears_writes(app, tmp_path: Path) -> None:
    """回合收尾走唯一入口：带 model / member / 项目根，排上之后 project_writes 立刻清空（同一批文件不会记两版）。"""
    app.modules.set("iteration", True)
    rec = recording(app)
    ctx = project_ctx(tmp_path)

    app.agent._ingest_turn("sess_proj", ctx)  # 真实入口：同步返回（fire-and-forget）
    assert app.ingestion.pending == 1 and rec.calls == []
    await app.ingestion.drain(timeout_s=5.0)

    (call,) = rec.calls
    assert call["session_id"] == "sess_proj" and call["project_root"] == str(tmp_path)
    assert call["changed_paths"] == [WRITE] and call["inputs"] == [READ]
    assert call["member_id"] == "mem_zs"
    assert call["model"] == MODEL, "收尾路径本来就带 model：收口不该弄丢"
    assert ctx.turn["project_writes"] == set()


async def test_submit_project_writes_returns_true_once_then_false(app, tmp_path: Path) -> None:
    """唯一入口本身：排上一笔返回 True，同一批文件再问一次返回 False（空集不再入账）。"""
    app.modules.set("iteration", True)
    rec = recording(app)
    ctx = project_ctx(tmp_path)

    assert submit_project_writes(app, ctx, "sess_proj") is True
    await app.ingestion.drain(timeout_s=5.0)
    assert ctx.turn["project_writes"] == set()
    assert submit_project_writes(app, ctx, "sess_proj") is False
    await app.ingestion.drain(timeout_s=5.0)
    assert len(rec.calls) == 1


async def test_read_only_project_turn_submits_nothing(app, tmp_path: Path) -> None:
    """只读的项目回合：没写文件就一笔都不提交（尤其不掉到按会话 project_root 提交的老路径——那条不带文件，会白记一版）。"""
    app.modules.set("iteration", True)
    rec = recording(app)
    sid = project_session(app, {"project_chat": True, "project_id": "prj_1", "member_id": "mem_zs",
                                "project_root": str(tmp_path), "project_node": "node_a"})
    ctx = project_ctx(tmp_path, writes=())
    ctx.session_id = sid

    app.agent._ingest_turn(sid, ctx)
    await app.ingestion.drain(timeout_s=5.0)
    assert rec.calls == []


# ---------------------------------------------------------------- ② 审批恢复


async def test_approval_resume_submits_with_model_and_does_not_repeat(app, tmp_path: Path, monkeypatch) -> None:
    """审批通过恢复：提交带 model（旧代码漏传），随后回合收尾不会再提交同一批文件。"""
    from pam.project import chat as project_chat
    from pam.turn.turn_tools import ToolExecutor

    app.modules.set("iteration", True)
    rec = recording(app)
    root = tmp_path / "项目"
    root.mkdir()
    sid = project_session(app, {"project_chat": True, "project_id": "prj_1", "member_id": "mem_zs",
                                "project_root": str(root), "project_node": "node_a"})
    seen: list[ToolContext] = []

    def fake_bind(_app, ctx, _context, _sender):
        """bind_turn 的活：重取身份后把沙箱与 project_* 四键重新建好（真身要真项目与真 claims，这里只验提交契约）。"""
        ctx.sandbox = types.SimpleNamespace(mounts=[types.SimpleNamespace(root=root)])
        ctx.turn.update({"project_id": "prj_1", "project_member": "mem_zs", "project_node": "node_a",
                         "project_writes": set(), "project_reads": {READ}, "project_model": MODEL})

    async def fake_exec(_self, invocation_id, name, args, ctx, message_id):
        seen.append(ctx)
        ctx.turn["project_writes"].add(WRITE)  # 恢复执行的正是那次被批准的文件写入
        return {"content": f"已写入 {WRITE}"}

    monkeypatch.setattr(project_chat, "bind_turn", fake_bind)
    monkeypatch.setattr(ToolExecutor, "exec_tool", fake_exec)
    monkeypatch.setattr(app.session_store, "post_agent_message", lambda *a, **k: "msg_stub")

    result = await app.tool_executor.resume_request(pending_approval(app, sid=sid))
    assert result["content"] == f"已写入 {WRITE}"
    await app.ingestion.drain(timeout_s=5.0)

    (call,) = rec.calls
    assert call["changed_paths"] == [WRITE] and call["inputs"] == [READ]
    assert call["member_id"] == "mem_zs" and call["project_root"] == str(root)
    assert call["model"] == MODEL, "审批恢复漏传 model 就是 P1-1 的一半根因"
    assert seen[0].turn["project_writes"] == set()

    # 恢复提交之后回合收尾（同一条 ctx）不该再记一版
    app.agent._ingest_turn(sid, seen[0])
    await app.ingestion.drain(timeout_s=5.0)
    assert len(rec.calls) == 1, "同一批文件被记了两版"


async def test_approval_resume_submits_nothing_when_module_off(app, tmp_path: Path, monkeypatch) -> None:
    """iteration 关着：恢复执行照常做完，但不入账（旧代码这条路根本不查模块开关）。"""
    from pam.project import chat as project_chat
    from pam.turn.turn_tools import ToolExecutor

    app.modules.set("iteration", False)
    rec = recording(app)
    root = tmp_path / "项目"
    root.mkdir()
    sid = project_session(app, {"project_chat": True, "project_id": "prj_1", "member_id": "mem_zs",
                                "project_root": str(root), "project_node": "node_a"})
    seen: list[ToolContext] = []

    def fake_bind(_app, ctx, _context, _sender):
        ctx.sandbox = types.SimpleNamespace(mounts=[types.SimpleNamespace(root=root)])
        ctx.turn.update({"project_id": "prj_1", "project_member": "mem_zs", "project_writes": set(),
                         "project_reads": set(), "project_model": MODEL})

    async def fake_exec(_self, invocation_id, name, args, ctx, message_id):
        seen.append(ctx)
        ctx.turn["project_writes"].add(WRITE)
        return {"content": f"已写入 {WRITE}"}

    monkeypatch.setattr(project_chat, "bind_turn", fake_bind)
    monkeypatch.setattr(ToolExecutor, "exec_tool", fake_exec)
    monkeypatch.setattr(app.session_store, "post_agent_message", lambda *a, **k: "msg_stub")

    await app.tool_executor.resume_request(pending_approval(app, sid=sid))
    await app.ingestion.drain(timeout_s=5.0)
    assert rec.calls == [] and app.ingestion.pending == 0
    assert seen[0].turn["project_writes"] == {WRITE}  # 没提交就不清：路径留着，模块开了还能交


# ---------------------------------------------------------------- ③ 模块关着


async def test_turn_end_submits_nothing_when_module_off(app, tmp_path: Path) -> None:
    """回合收尾同样看 iteration 开关：关着不提交，project_writes 原样留着。"""
    app.modules.set("iteration", False)
    rec = recording(app)
    ctx = project_ctx(tmp_path)

    app.agent._ingest_turn("sess_proj", ctx)
    await app.ingestion.drain(timeout_s=5.0)
    assert rec.calls == [] and app.ingestion.pending == 0
    assert ctx.turn["project_writes"] == {WRITE}


# ---------------------------------------------------------------- ④ 个人回合不进项目账本


async def test_personal_turn_carries_no_project_files(app) -> None:
    """个人会话（没有 project_id）走老入口：只带会话自己的 project_root，带不上项目文件 / 成员 / 模型，
    管线按 root=None 归属不到任何项目 —— 个人记忆不会混进项目账本。"""
    app.modules.set("iteration", True)
    rec = recording(app)
    sid = app.session_store.new_session(kind="chat", title="个人对话", session_id="sess_personal", context={})

    app.agent._ingest_turn(sid)
    await app.ingestion.drain(timeout_s=5.0)

    (call,) = rec.calls
    assert call["session_id"] == sid and call["project_root"] is None
    assert set(call) == {"session_id", "project_root"}, f"个人回合多带了项目字段：{sorted(call)}"
