# P0 回归：history_loop 按生效上下文预算（含 learned_ctx）分段、更晚会话超长不撑爆固定外壳、确定性 too_long 跳过不重放；
# loops 的系统预设目标自动恢复指数退避封顶，不抛 OverflowError 且 loop_next_at 正常落库。
import asyncio
import json

import pytest

from pam.mem import history_loop
from pam.mem.history_loop import PRESET, install
from pam.model import context_budget, llm_json
from pam.model.llm import LLMError
from pam.model.tokens import estimate_budget
from pam.store.db import now


class BudgetAwareLLM:
    """带 cfg / learned_ctx 的假模型：每次请求按生效窗口真正校验估算 token，超过 hard 抛 LLMError(kind='too_long')。"""

    def __init__(self, cfg, responder=None, learned=None, force_too_long=False):
        self.cfg = cfg
        self.calls = []
        self.responder = responder
        self.learned = learned or (lambda model: None)
        self.force_too_long = force_too_long

    def learned_ctx(self, model):
        return self.learned(model)

    def budget(self):
        model = self.cfg.model_for("tasks")
        return context_budget.budget_for(self.cfg, model, self.learned_ctx(model))

    async def chat_json(self, messages, *, role="tasks", model=None, kind=None):
        prompt = messages[-1]["content"]
        tokens = estimate_budget([{"role": "user", "content": prompt}])
        budget = self.budget()
        self.calls.append({"messages": messages, "role": role, "kind": kind, "tokens": tokens, "hard": budget.hard, "window": budget.window})
        if self.force_too_long:
            raise LLMError("input over context window: too long", None, "too_long")
        if tokens > budget.hard:
            raise LLMError(f"input about {tokens} tokens / window {budget.window}: too long", None, "too_long")
        item = self.responder(messages, role, None) if self.responder else json.dumps({"project": {"name": "p"}, "todos": []}, ensure_ascii=False)
        if isinstance(item, dict):
            return item
        return json.loads(item)


@pytest.fixture
def hist(app, monkeypatch):
    app.loops.segments.clear()
    with app.db.write() as c:
        c.execute("DELETE FROM goals WHERE source='system'")
    monkeypatch.setattr(app.background, "recent_user", lambda within_s: False)
    install(app)
    return app


def add_session(app, path, sid, cwd, ts, title, tail):
    st = {"sid": sid, "cwd": cwd, "title": title, "turns": 2, "last_ts": ts, "files": [f"{cwd}/login.tsx"]}
    with app.agent_db.write() as c:
        c.execute("INSERT INTO agent_ingest_files(path, source_id, agent, size, mtime, offset, state, closed, seen_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (path, "claude", "claude", 10, ts, 10, json.dumps(st, ensure_ascii=False), 1, ts, ts))
    app.agent_ingest.sink([{"source": "agent:claude", "kind": "agent.transcript", "observed_at": ts,
                            "raw_ref": f"{path}#seg0.0",
                            "text": f"Claude Code · {cwd} · 会话 {sid}\n\n[user] {title}\n\n[assistant] {tail}",
                            "content_hash": f"h-{sid}"}])


def answer(messages, role, tools):
    return json.dumps({"project": {"name": "p"}, "todos": []}, ensure_ascii=False)


class _Rnd:
    stop = asyncio.Event()


async def spin(app, at):
    n = await app.loops.tick(at)
    while ts := [t for t in app.loops.running if not t.done()]:
        await asyncio.gather(*ts, return_exceptions=True)
    return n


async def test_huge_later_session_is_trimmed_and_every_segment_fits_hard(hist, monkeypatch, caplog):
    app = hist
    t0 = now()
    add_session(app, "/h/.claude/projects/p/s1.jsonl", "s1", "/p/later", t0 - 3 * 86400, "当前会话", "当前批次的正文内容")
    add_session(app, "/h/.claude/projects/p/s2.jsonl", "s2", "/p/later", t0 - 3600, "更晚会话标题", "超长" * 150000)  # 30 万字符
    llm = BudgetAwareLLM(app.cfg, responder=answer)
    monkeypatch.setattr(app, "llm", llm)
    ss = history_loop.sessions(app, project=("", "/p/later"))
    assert [s["sid"] for s in ss] == ["s1"]
    tally = history_loop.Pull()
    await history_loop._one_project(app, _Rnd(), ("", "/p/later"), ss, tally)
    assert tally.projects == 1 and llm.calls
    hard = llm.budget().hard
    assert all(call["tokens"] <= hard for call in llm.calls)
    prompt = llm.calls[0]["messages"][-1]["content"]
    assert "更晚会话标题" in prompt and "当前批次的正文内容" in prompt
    assert "更晚会话原文过长" in prompt and prompt.count("超长") < 50000  # 没有把 30 万字符原文整段塞进固定外壳


async def test_learned_ctx_smaller_window_controls_sessions_budget_and_segmentation(hist, monkeypatch):
    app = hist
    model = app.cfg.model_for("tasks")
    learned = 100000
    llm = BudgetAwareLLM(app.cfg, responder=answer, learned=lambda m: learned if m == model else None)
    monkeypatch.setattr(app, "llm", llm)
    budget = llm.budget()
    input_max = min(budget.input_max, budget.hard)
    assert budget.window == learned and input_max == int(learned * 0.8)
    assert history_loop._sessions_budget(llm, "a" * 400) == input_max - 100 - 512
    t0 = now()
    for i in range(4):
        add_session(app, f"/h/.claude/projects/learn/s{i}.jsonl", f"s{i}", "/p/learn", t0 - (i + 2) * 86400, f"第 {i} 段",
                    ("a" if i % 2 == 0 else "b") * 240000)  # 每段入库约 25k token
    ss = history_loop.sessions(app, project=("", "/p/learn"))
    tally = history_loop.Pull()
    await history_loop._one_project(app, _Rnd(), ("", "/p/learn"), ss, tally)
    assert tally.projects == 1 and len(llm.calls) == 2  # 默认 256k 档位能一次放下，按 142161 生效窗口必须分两段
    assert all(call["tokens"] <= budget.hard for call in llm.calls)


async def test_deterministic_too_long_skips_group_and_cursor_moves_on(hist, monkeypatch):
    app = hist
    t0 = now()
    add_session(app, "/h/.claude/projects/proj/s1.jsonl", "s1", "/p/proj", t0 - 86400, "改按钮", "正文")
    llm = BudgetAwareLLM(app.cfg, force_too_long=True)
    monkeypatch.setattr(app, "llm", llm)
    llm_json.COUNTS.clear()
    app.loops.ensure_presets()
    assert await spin(app, t0 + 61) == 1
    assert llm_json.COUNTS[("goal.history", "too_long_skipped")] == 1
    st = app.loops.segment_state(PRESET, "agent_sessions")
    assert st["cursor"]["seen"] == 1  # 游标照样往前走
    assert not app.db.one("SELECT 1 AS x FROM history_candidates")
    n = len(llm.calls)
    g = app.db.one("SELECT * FROM goals WHERE preset=?", (PRESET,))
    with app.db.write() as c:
        c.execute("UPDATE goals SET loop_wake_at=?, loop_wake_why='new_data:agent.claude_code' WHERE goal_id=?", (t0 + 100, g["goal_id"]))
    await spin(app, t0 + 200)
    assert len(llm.calls) == n  # 下一轮不重放同一组


@pytest.mark.parametrize("resumes", [1014, 1024, 2000])
async def test_system_preset_auto_resume_backoff_capped_without_overflow(app, monkeypatch, resumes):
    app.loops.segments.clear()
    with app.db.write() as c:
        c.execute("DELETE FROM goals WHERE source='system'")

    async def boom(app_, rnd):
        raise RuntimeError("boom")

    app.loops.register_segment("projects", "boom", boom, sources=[])
    gid = app.goals.create_preset("项目", "", "projects", {"continuous": True})
    t = now()
    app.goals.set_loop(gid, loop_fails=2, loop_state=json.dumps({"auto_resumes": resumes}), loop_next_at=t - 1)
    monkeypatch.setattr(app.background, "recent_user", lambda within_s: False)
    assert await spin(app, t + 10) == 1
    g = app.db.one("SELECT * FROM goals WHERE goal_id=?", (gid,))
    assert g["loop"] == "active" and g["loop_fails"] == 0 and g["loop_wake_why"] == "retry"
    assert json.loads(g["loop_state"])["auto_resumes"] == resumes + 1
    assert g["loop_next_at"] is not None
    wait = g["loop_next_at"] - now()
    assert 21600 - 30 <= wait <= 21600 + 30  # 退避封顶在 fail_resume_max_s
