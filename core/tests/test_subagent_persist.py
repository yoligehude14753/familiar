# 子 agent 结果落盘（CORE-SUBAGENT-LAND）+ 回合末自检 + 关停宽限：
# ①成功交回就必有文件 + 产物（含并发两个），重放不产生第二份；②落盘失败照样交回；③派过 / 交回过却没有文件时补一步、只补一次；④宽限只给 origin=handoff。
# 跑：uv run pytest tests/test_subagent_persist.py
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from conftest import agent_tasks
from pam.base import design
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext


@pytest.fixture
def override(tmp_path):
    """把 design 覆盖目录指到临时目录（同 test_tools_prompts）：只写要改的键，包内默认值照旧。"""
    saved = dict(design._state)
    d = tmp_path / "design"
    design.configure(d)

    def write(rel: str, text: str) -> None:
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    yield write
    design._state.update(saved)


def task_of(messages) -> str:
    """子 agent 那一轮的任务原文（带 [子任务] 标记的那条；本轮上下文块里也会提到这个词，去掉它）。"""
    return next((m["content"] for m in messages
                 if m["role"] == "user" and "[子任务]" in (m.get("content") or "") and "本轮上下文" not in (m.get("content") or "")), "")


def parent_ctx() -> ToolContext:
    return ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)


def rel_of(title: str) -> str:
    return f"研究/整理/{title}.md"


# ---------- ① 成功交回 → 文件 + 产物 ----------

async def test_subagent_result_lands_file_and_artifact(app, fake_llm):
    fake_llm.push("量子计算这两年主要在纠错码上：surface code 的阈值已经做到 1% 以上。")
    r = await app.subagents.spawn(parent_ctx(), "查量子计算进展", title="量子计算进展", agent_type="researcher", target_node_id=None)
    await app.subagents.tasks[r["agent_id"]]
    rel = rel_of("量子计算进展")
    p = app.ws.path(rel)
    assert p.is_file()  # 交回前代码已经写了一份，不靠主会话哪一步碰巧去写
    text = p.read_text(encoding="utf-8")
    assert text.splitlines()[0] == f"<!-- pam-subagent: {r['agent_id']} -->"  # 归属标记：重放认它
    assert "# 量子计算进展" in text and "surface code" in text  # 标题做 H1，正文是全文
    art = app.db.one("SELECT * FROM artifacts WHERE path=? AND deleted=0", (rel,))
    assert art and art["session_id"] == "main"  # 登记在可见会话（子 agent 会话用户看不到）


async def test_two_subagents_land_two_files(app, fake_llm):
    def responder(messages, role, tools):
        task = task_of(messages)
        return "甲报告：结论 A。" if "甲" in task else "乙报告：结论 B。"

    fake_llm.responder = responder
    a = await app.subagents.spawn(parent_ctx(), "查甲", title="调研甲", target_node_id=None)
    b = await app.subagents.spawn(parent_ctx(), "查乙", title="调研乙", target_node_id=None)
    await asyncio.gather(app.subagents.tasks[a["agent_id"]], app.subagents.tasks[b["agent_id"]])
    paths = [r["path"] for r in app.db.all("SELECT path FROM artifacts WHERE deleted=0 AND path LIKE '研究/整理/%'")]
    assert sorted(paths) == sorted([rel_of("调研甲"), rel_of("调研乙")])
    assert "结论 A" in app.ws.path(rel_of("调研甲")).read_text(encoding="utf-8")
    assert "结论 B" in app.ws.path(rel_of("调研乙")).read_text(encoding="utf-8")


def test_land_is_idempotent_on_replay(app):
    """同一 spawn 重放（重启续跑 / resume）落在同一份上：不多一份文件，也不多一行产物。"""
    row = {"agent_id": "sub_replay01", "title": "同一件", "task": "同一件", "parent_session_id": "main"}
    first = app.subagents._land(row, "第一版结论")
    second = app.subagents._land(row, "第一版结论")
    assert first == second == rel_of("同一件")
    assert len(app.db.all("SELECT * FROM artifacts WHERE path=? AND deleted=0", (first,))) == 1
    assert app.ws.path(first).read_text(encoding="utf-8").count("第一版结论") == 1


def test_land_title_is_filename_safe(app):
    row = {"agent_id": "sub_safe01", "title": 'a/b:c*d?"e"<f>|g\n第二行', "task": "x", "parent_session_id": "main"}
    rel = app.subagents._land(row, "结论")
    assert rel.startswith("研究/整理/") and "/" not in rel.rsplit("/", 1)[1] and "\n" not in rel
    assert app.ws.path(rel).is_file()


def test_land_off_by_policy(app, override):
    override("policies/subagent.toml", "persist_result = false\n")
    row = {"agent_id": "sub_off001", "title": "关掉落盘", "task": "x", "parent_session_id": "main"}
    assert app.subagents._land(row, "结论") == ""
    assert not app.ws.path(rel_of("关掉落盘")).exists()


# ---------- ② 落盘失败不影响交回 ----------

async def test_land_failure_still_delivers(app, fake_llm, monkeypatch):
    def boom(rel, text, *a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(app.ws, "write", boom)
    fake_llm.push("调研结论：三家快递里顺丰最快，次晨达。")
    r = await app.subagents.spawn(parent_ctx(), "查快递时效", title="快递时效", target_node_id=None)
    await app.subagents.tasks[r["agent_id"]]
    row = app.db.one("SELECT * FROM subagents WHERE agent_id=?", (r["agent_id"],))
    assert row["status"] == "succeeded" and "顺丰最快" in row["result"]  # 交回照旧
    assert row["agent_id"]  # 交回照常写进表（delivered 由交回那一侧自己记，这里不看）
    assert not app.ws.path(rel_of("快递时效")).exists()


async def test_land_failure_still_nudges_once(app, fake_llm, monkeypatch):
    """落盘失败 → 交回后回合末自检命中（结果没落盘），补一步；补过就结束，不死循环。"""
    def boom(rel, text, *a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(app.ws, "write", boom)

    def responder(messages, role, tools):
        if task_of(messages):  # 子 agent 自己的那一轮
            return "调研结论：顺丰最快。"
        joined = "\n".join(str(m.get("content") or "") for m in messages)
        if "工作区里却一份文件都没有" in joined:  # 自检补的那一步
            return "记下了，先放在对话里。"
        return "顺丰最快。"

    fake_llm.responder = responder
    r = await app.subagents.spawn(parent_ctx(), "查快递时效", title="快递时效", target_node_id=None)
    await app.subagents.tasks[r["agent_id"]]
    await _drain_bg()
    nudge = [m for m in app.db.all("SELECT meta FROM messages WHERE session_id='main'") if "persist_deliverable" in (m["meta"] or "")]
    assert len(nudge) == 1


# ---------- ③ 回合末自检：补一步、只补一次 ----------

def test_persist_gap_rule():
    from pam.turn import vet

    assert vet.persist_gap(spawned=["sub_a"]) is True  # 派过、没落盘
    assert vet.persist_gap(spawned=["sub_a"], landed=["sub_a"]) is False  # 落过了
    assert vet.persist_gap(handed_back=["sub_b"], landed=["sub_a"]) is True  # 交回的那份没落
    assert vet.persist_gap() is False  # 没派没交回：不管


async def test_handoff_turn_nudges_once_then_finishes(app, fake_llm, override):
    """落盘关掉时，交回回合只说「查到了」、没写文件 → 自检补一步（_finish_reply 返回 False 再来一步），补过就结束。"""
    override("policies/subagent.toml", "persist_result = false\n")

    def responder(messages, role, tools):
        if task_of(messages):  # 子 agent 自己的那一轮
            return "量子计算这两年主要在纠错上。"
        joined = "\n".join(str(m.get("content") or "") for m in messages)
        if "工作区里却一份文件都没有" in joined:  # 自检补的那一步
            return "文件写好了：研究/整理/量子计算进展.md。"
        return "查到了：主要在纠错上。"

    fake_llm.responder = responder
    r = await app.subagents.spawn(parent_ctx(), "查量子计算进展", title="量子计算进展", agent_type="researcher", target_node_id=None)
    await app.subagents.tasks[r["agent_id"]]
    await _drain_bg()
    rows = app.db.all("SELECT content, meta FROM messages WHERE session_id='main' ORDER BY created_at")
    nudge = [x for x in rows if "persist_deliverable" in (x["meta"] or "")]
    assert len(nudge) == 1  # 只补一次
    assert any(x["content"] == "文件写好了：研究/整理/量子计算进展.md。" for x in rows)  # 补的那一步真跑了
    assert not app.ws.path(rel_of("量子计算进展")).exists()  # 模型这一步只说了没写：不为它造文件


# ---------- ④ 关停宽限只对 origin=handoff ----------

class _Turns:
    def __init__(self, tasks: dict, runs: dict):
        self._tasks, self._runs = tasks, runs

    def tasks(self) -> dict:
        return self._tasks

    def runs(self) -> dict:
        return self._runs


class _Drain:
    def start(self, *a, **k):
        self.started = (a, k)


def _fake_app(turns: _Turns):
    return SimpleNamespace(agent=SimpleNamespace(turns=turns), drain=_Drain())


async def test_quiesce_grace_only_for_handoff(override):
    from pam.runtime import shutdown

    override("policies/shutdown.toml", "handoff_grace_s = 0.3\n")
    seen: list[tuple[str, float]] = []

    async def slow(name: str):
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            seen.append((name, time.monotonic()))
            raise

    async def quick():
        await asyncio.sleep(0.05)
        return "写完了"

    chat, hand, done = (asyncio.ensure_future(x) for x in (slow("chat"), slow("handoff"), quick()))
    await asyncio.sleep(0)  # 让三个任务先跑起来：还没开始就被取消的话进不到 try 里
    app = _fake_app(_Turns({"s1": chat, "s2": hand, "s3": done},
                           {"s1": {"origin": "chat"}, "s2": {"origin": "handoff"}, "s3": {"origin": "handoff"}}))
    t0 = time.monotonic()
    await shutdown.quiesce(app, None)
    when = dict(seen)
    assert when["chat"] - t0 < 0.15  # 其余来源：照旧立刻取消
    assert when["handoff"] - t0 >= 0.25  # 交回回合：留到宽限期之后才取消
    assert done.done() and not done.cancelled()  # 宽限期内收完的不取消
    await asyncio.gather(chat, hand, done, return_exceptions=True)


async def test_quiesce_without_grace_cancels_handoff_at_once(override):
    from pam.runtime import shutdown

    override("policies/shutdown.toml", "handoff_grace_s = 0\n")
    seen: list[float] = []

    async def slow():
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            seen.append(time.monotonic())
            raise

    hand = asyncio.ensure_future(slow())
    await asyncio.sleep(0)  # 同上：先跑起来再取消
    app = _fake_app(_Turns({"s2": hand}, {"s2": {"origin": "handoff"}}))
    t0 = time.monotonic()
    await shutdown.quiesce(app, None)
    assert seen and seen[0] - t0 < 0.15  # 关掉宽限 = 旧行为
    await asyncio.gather(hand, return_exceptions=True)


async def _drain_bg() -> None:
    for _ in range(200):
        if not agent_tasks():
            return
        await asyncio.sleep(0.02)
    await asyncio.gather(*list(agent_tasks()))
