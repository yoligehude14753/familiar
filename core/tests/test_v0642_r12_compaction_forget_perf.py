# v0.6.4.2 R12：真库暴露的 2 个性能 / 超时根因回归：
# 1) 超限旧摘要再压缩不再整段单次扔给本地模型（按块收口 + 单次输出上限 + 精炼提示），且 finish_reason=length 仍判失败；
# 2) 手动 / 前台压缩在模型门里按有人在等的档位排（不被后台 memory.consolidate / goal.history 堵死）；
# 3) 遗忘的大文本预筛：近义（Near）命中用去掉标点空白后的三字组必要条件预筛，仅候选行进精确 Python 比对；同范围命中缓存复用。
from __future__ import annotations

import asyncio
import json
import random
import sqlite3

import pytest

from pam.conf.config import Provider
from pam.mem import forget_run as fr
from pam.mem import heavy_workers as hw
from pam.mem.forget import term_hit
from pam.model import context_budget, kind_call, model_gate as mg
from pam.model.llm import LLMError, LLMResult
from pam.model.tokens import estimate_text_budget
from pam.turn import compaction_summary as cs


def _full_summary(goal=("收口后的目标",)):
    return {
        "goal": list(goal),
        "constraints_preferences": [],
        "progress": {"done": [], "in_progress": [], "blocked": []},
        "key_decisions": [],
        "next_steps": [],
        "critical_context": [],
    }


class _FakeSummaryCalls:
    plan_result = kind_call.Plan(None, None, False, 100000)

    def __init__(self, data=None, finish_reason="stop"):
        self.calls = []
        self.data = data if data is not None else _full_summary()
        self.finish_reason = finish_reason

    async def plan(self, app_, kcfg, *, role, model=None, schema=None, with_input_max=False, auto_expanded=False):
        return self.plan_result

    async def chat(self, llm, cfg, messages, *, role, **kwargs):
        self.calls.append({"messages": messages, "role": role, "kwargs": kwargs})
        return LLMResult(text=json.dumps(self.data, ensure_ascii=False), model="fake", finish_reason=self.finish_reason)


def _install_fake_summary(monkeypatch, fake):
    monkeypatch.setattr(cs.kind_call, "plan", fake.plan)
    monkeypatch.setattr(cs.kind_call, "chat", fake.chat)
    return fake


# ---------------------------------------------------------------- 1) 压缩摘要再收口：分块、输出上限、截断检测

async def test_recompact_summary_chunks_old_summary_and_caps_each_call(app, monkeypatch):
    fake = _install_fake_summary(monkeypatch, _FakeSummaryCalls())
    wait_budget = await cs.summary_tokens_cap(app)
    old = "旧摘要" * 6400  # 约 14K token，超过硬上限 S_max
    assert estimate_text_budget(old) > wait_budget
    out = await cs.recompact_summary(app, old, lang="zh")

    target = min(wait_budget, cs.SUMMARY_OUTPUT_MAX_TOKENS)
    assert estimate_text_budget(out) <= target <= 4096
    assert len(fake.calls) >= 2  # 13K+ 旧摘要按 <= 6000 token 分块，不再整段一次塞给模型
    bodies = []
    for call in fake.calls:
        assert call["kwargs"]["max_tokens"] == target
        system, user = call["messages"][0]["content"], call["messages"][-1]["content"]
        assert "补充要求" in system and "只保留继续工作必需" in system
        assert "再压缩" in user and "比原文更长" in user
        body = user.split("<conversation>\n", 1)[1].split("\n</conversation>", 1)[0]
        assert estimate_text_budget(body) <= cs.RECOMPACT_SEGMENT_TOKENS
        bodies.append(body)
    assert "".join(bodies) == old  # 分块只切分，一个字都不丢


async def test_recompact_summary_output_is_clipped_to_target_and_detects_length(app, monkeypatch):
    huge = _FakeSummaryCalls(data=_full_summary(goal=("很长" * 6000,)))
    _install_fake_summary(monkeypatch, huge)
    out = await cs.recompact_summary(app, "旧摘要" * 6400, lang="zh")
    assert estimate_text_budget(out) <= min(await cs.summary_tokens_cap(app), cs.SUMMARY_OUTPUT_MAX_TOKENS)

    trunc = _FakeSummaryCalls(finish_reason="length")
    _install_fake_summary(monkeypatch, trunc)
    with pytest.raises(LLMError, match="截断"):
        await cs.recompact_summary(app, "旧摘要" * 6400, lang="zh")
    assert trunc.calls and trunc.calls[0]["kwargs"]["max_tokens"] == cs.SUMMARY_OUTPUT_MAX_TOKENS


async def test_normal_summarize_also_sets_bounded_output(app, monkeypatch):
    fake = _install_fake_summary(monkeypatch, _FakeSummaryCalls())
    out = await cs.summarize(app, ["[用户]: 你好"], None, lang="zh")
    assert out and fake.calls
    assert fake.calls[0]["kwargs"]["max_tokens"] == cs.SUMMARY_OUTPUT_MAX_TOKENS


# ---------------------------------------------------------------- 2) 手动压缩优先级：不被后台调用堵在模型门后面

async def test_manual_compaction_gets_priority_over_background_under_gate(app, fake_llm, monkeypatch):
    """手动 /compact 没有占住可见回合，但必须按有人在等的档位排（DELEGATED），
    即使后台并发闸门为 1 且前台在线时也不被挡。"""
    st = app.session_store
    for i in range(6):
        st.add_message("main", "user", f"问题{i} " + "q" * 90, created_at=1000.0 + 2 * i)
        st.add_message("main", "assistant", "答" * 90, created_at=1001.0 + 2 * i)
    with app.db.write() as c:
        c.execute("UPDATE sessions SET settled_turn_seq=MAX(COALESCE(settled_turn_seq,0), 12) WHERE session_id='main'")

    async def no_flush(text, session_id=None, **kw):
        return 0

    monkeypatch.setattr(app.hybrid, "flush_memory", no_flush)
    budget = context_budget.ContextBudget(window=32768, reserve=4096, trigger=1, hard=32768, input_max=1000, keep_recent=50)
    real_budget = context_budget.budget_for
    context_budget.budget_for = lambda cfg, model, learned_tokens=None: budget

    gate = mg.ModelGate(capacity=lambda _: 1)
    gate.user_active = lambda: True  # 模拟有用户在等（后台档被挡，DELEGATED 例外）
    gate.background_limits = lambda: (1, True)
    monkeypatch.setattr(fake_llm, "gate", gate, raising=False)
    app.job_manager.gate.attach()
    provider = Provider("local", "http://127.0.0.1:1/v1", None, ["*"])
    seen = []

    def respond(messages, role, tools):
        if role == "compaction":
            return json.dumps(_full_summary(), ensure_ascii=False)
        return "好的。"

    fake_llm.responder = respond

    async def hook(messages):
        role = fake_llm.calls[-1]["role"]
        if role != "compaction":
            return

        async def upstream():
            seen.append((mg.ENTRY.get().prio, gate.user_on()))

        await gate.run(provider, upstream, prio=mg.guess(role))

    fake_llm.hook = hook
    try:
        info = await asyncio.wait_for(app.agent.compaction.run("main", True, False, trigger="manual"), 3)
        assert info and info.get("compacted") and not info.get("failed")
        assert seen and seen[0][0] == mg.DELEGATED  # 手动压缩抬到交办档，不是 IDLE
        assert app.agent.compaction._foreground == {}
    finally:
        context_budget.budget_for = real_budget


# ---------------------------------------------------------------- 3) 遗忘扫描预筛：零漏删 + 只比候选行 + 命中缓存

def _reference_hit(terms, exclude, texts, thr, s):
    s = s or ""
    if not s.strip():
        return False
    if terms and term_hit(s, terms, exclude):
        return True
    return bool(texts) and fr.Near(texts, thr)(s)


def test_near_prefilter_never_drops_a_real_hit_unicode_case_punctuation():
    rnd = random.Random(12)
    alpha = list("我喜欢喝美式咖啡不加糖也不加奶abcXYZ0123 .,!?_-。，！？\n\t中文字符İ\u212aÉé😀")
    for _ in range(120):
        texts = ["".join(rnd.choice(alpha) for _ in range(rnd.randint(0, 24))) for _ in range(rnd.randint(0, 3))]
        terms = ["".join(rnd.choice(alpha) for _ in range(rnd.randint(1, 5))).strip().lower() for _ in range(rnd.randint(0, 2))]
        terms = [t for t in terms if len(t) >= 2]
        exclude = tuple(t for t in texts[:1] if t)
        thr = rnd.choice([0.2, 0.5, 0.8, 1.0])
        hit = fr.make_hit(terms, exclude, texts, thr)
        for _ in range(12):
            s = "".join(rnd.choice(alpha) for _ in range(rnd.randint(0, 100)))
            assert hit(s) == _reference_hit(terms, exclude, texts, thr, s), (texts, terms, exclude, thr, s)


def test_near_prefilter_handles_punctuation_separated_and_case_folded_matches():
    target = ["Please Forget This Secret"]
    hit = fr.make_hit([], (), target, 0.8)
    near = fr.Near(target, 0.8)
    for s in ("please-forget this   secret", "PLEASE  FORGET\nTHIS\tSECRET", "无关内容。please, forget; this secret!"):
        assert near(s) is True and hit(s) is True
    assert hit("这完全无关") is False


def test_near_prefilter_skips_exact_python_scan_for_large_non_matching_table(app, monkeypatch):
    db = app.db
    rows = []
    pool = list("的一是不了人我在有他这为之大来以个中上们到说国和地也子时道出而要于就下得可你年生自会那后能对着事其里所去行过家十用发天如然作方成者多日都三小军二无同么经法当起与好看学进种将还分此心前面又定见只主没公从")
    for i in range(1200):
        # 每行 1600 字、足够多不同字符（不会进低多样性回退），且不含目标里的稀有字
        text = "".join(pool[(i * 7 + j * 13) % len(pool)] for j in range(1600))
        rows.append((i + 1, text))
    with db.write() as c:
        c.execute("CREATE TABLE r12_bigtext(id INTEGER PRIMARY KEY, text TEXT)")
        c.executemany("INSERT INTO r12_bigtext(id, text) VALUES(?,?)", rows)

    target = ["龘靐齉5288_test_不存在的唯一短语XYZ"]
    scope = fr.make_scope(app, texts=target)
    exact_calls = []
    real_call = fr.Near.__call__

    def spy(self, s):
        exact_calls.append(1)
        return real_call(self, s)

    monkeypatch.setattr(fr.Near, "__call__", spy)
    d = fr.Conn(app)
    assert scope.hit_rows(d, "r12_bigtext", ("text",)) == []
    assert len(exact_calls) == 0  # 非候选行根本不进 Python 精确 Near 比对


def test_forget_scope_hit_cache_reuses_scan_and_rechecks_blanked_rows(app, monkeypatch):
    st = app.session_store
    sid = st.new_session("side", title="缓存回归")
    m1 = st.add_message(sid, "user", "这里写了 CANARY_R12_CACHE 这句话")
    st.add_message(sid, "user", "完全无关的一句话")
    scope = fr.make_scope(app, ["canary_r12_cache"])
    assert scope.hit_cache == {}
    d = fr.Conn(app)
    scans = []
    real_scan, real_scan_where = d.scan, d.scan_where

    def scan(*a, **k):
        scans.append("scan")
        return real_scan(*a, **k)

    def scan_where(*a, **k):
        scans.append("where")
        return real_scan_where(*a, **k)

    monkeypatch.setattr(d, "scan", scan)
    monkeypatch.setattr(d, "scan_where", scan_where)
    first = scope.hit_rows(d, "messages", ("content",))
    assert any(r["_rid"] and "CANARY_R12_CACHE" in r["content"] for r in first)
    assert len(scans) == 1
    second = scope.hit_rows(d, "messages", ("content",))
    assert len(scans) == 1  # 复用缓存，不重扫整表
    assert [r["content"] for r in second] == [r["content"] for r in first]
    # 正文被清空（blank）后：缓存行号取回还要复判，不能再报命中 / 残留
    st.message_patch(m1, content="")
    third = scope.hit_rows(d, "messages", ("content",))
    assert all("CANARY_R12_CACHE" not in (r["content"] or "") for r in third)


def test_scan_hits_parallel_near_prefilter_matches_exact(tmp_path, monkeypatch):
    db = tmp_path / "t.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, text TEXT)")
    target = "Please Forget This Secret 准时出发"
    rows = [
        (1, "请记住 please-forget this   secret 准时出发"),
        (2, "PLEASE  FORGET\nTHIS\tSECRET 准时出发！"),
        (3, "这完全无关的内容 " * 30),
        (4, "please forget this secret"),  # 少了中文那一半，重叠度不足
    ] + [(i, f"第{i}行无关内容 " + "abc" * 20) for i in range(5, 305)]
    c.executemany("INSERT INTO t(id, text) VALUES(?,?)", rows)
    c.commit()
    c.close()
    monkeypatch.setattr(hw, "PAR_MIN_ROWS", 50)
    spec = ([], (), [target], 0.8)
    near = fr.Near([target], 0.8)
    want = [rid for rid, text in rows if near(text)]
    one = hw.scan_hits(str(db), "t", ("text",), "", spec, 1)
    par = hw.scan_hits(str(db), "t", ("text",), "", spec, 2)
    assert one == par == want


async def test_memory_page_forget_cascade_hits_agent_observations_and_bodies(app):
    from pam.entry.rpc import Rpc

    sentinel = "R12-FORGET-AGENT-OBS-唯一短语-9f2c"
    app.ws.write("MEMORY.md", f"# MEMORY\n\n- {sentinel}\n- 无关的一条记忆\n")
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at) VALUES(?,?,?,?,?,?,?,?)",
                  ("c_r12", "fact", sentinel, "m", "", "kept", "r", 1.0))
    t = 1000.0
    with app.agent_db.write() as c:
        c.execute("INSERT INTO agent_observations(id,source,kind,observed_at,entities,raw_ref,device_id,content_hash,created_at,event)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?)",
                  ("obs_r12_hit", "agent.codex", "agent.transcript", t, "[]", "", "", "h_r12_hit", t, sentinel))
        c.execute("INSERT INTO agent_observation_bodies(obs_id,text) VALUES(?,?)", ("obs_r12_hit", f"会话正文提到 {sentinel}"))
        for i in range(80):
            c.execute("INSERT INTO agent_observations(id,source,kind,observed_at,entities,raw_ref,device_id,content_hash,created_at,event)"
                      " VALUES(?,?,?,?,?,?,?,?,?,?)", (f"obs_r12_n{i}", "agent.codex", "agent.transcript", t, "[]", "", "", f"h_n{i}", t, "x"))
            c.execute("INSERT INTO agent_observation_bodies(obs_id,text) VALUES(?,?)", (f"obs_r12_n{i}", f"无关会话记录 {i}"))
    rpc = Rpc(app, background=lambda c: None)
    out = await rpc.call("memory.forget", {"claim_id": "c_r12"}, None)
    assert out["forgotten"] >= 1
    assert app.agent_db.one("SELECT 1 AS x FROM agent_observations WHERE id='obs_r12_hit'") is None
    assert app.agent_db.one("SELECT 1 AS x FROM agent_observation_bodies WHERE obs_id='obs_r12_hit'") is None
    assert app.agent_db.one("SELECT COUNT(*) AS n FROM agent_observations")["n"] == 80
    assert app.agent_db.one("SELECT COUNT(*) AS n FROM agent_observation_bodies")["n"] == 80


async def test_compaction_bisection_never_infinite_loops_at_min_segment_tokens(app, monkeypatch):
    from pam.model.llm import LLMError
    from pam.turn import compaction_summary as cs

    calls = []

    async def fake_budget(_app, _prev):
        return cs.MIN_SEGMENT_TOKENS

    async def fake_seg(_app, items, prev, lang, **kw):
        calls.append((len(items), kw.get("max_tokens"), kw.get("recompact")))
        if len(items) > 1:
            raise LLMError("压缩摘要被截断（finish_reason=length），不用半截摘要")
        return f"ok:{items[0][:20]}"

    monkeypatch.setattr(cs, "_segment_budget", fake_budget)
    monkeypatch.setattr(cs, "_summarize_segment", fake_seg)
    items = [f"短消息 {i}" for i in range(4)]
    out = await cs._summarize_items(app, items, None, "zh")
    assert out.startswith("ok:")
    # 4 -> (2, 2) -> (1, 1, 1, 1): 严格有界，绝不死循环
    assert len(calls) == 7
    assert [c[0] for c in calls] == [4, 2, 1, 1, 2, 1, 1]


async def test_recompact_summary_only_respects_privacy_scope_and_aborts_on_change(app, monkeypatch):
    from pam.turn import compaction_summary as cs
    from pam.turn.turn_compaction import Compactor, SUMMARY_PREFIX

    st = app.session_store
    sid = st.new_session("side", title="隐私复核")
    big = "机密短语XYZ " + ("这是一段很长的旧摘要内容。" * 600)
    mid = st.add_message(sid, "assistant", SUMMARY_PREFIX + big, meta={"compaction": True})
    active = app.db.one("SELECT * FROM messages WHERE message_id=?", (mid,))

    called = {"n": 0}

    class FakeScope:
        def __init__(self, fp):
            self._fp = fp
        def fingerprint(self):
            return self._fp
        def sanitize_text(self, text):
            return text.replace("机密短语XYZ", "")

    fps = iter(["fp1", "fp2"])
    runner = Compactor(app, app.agent)
    monkeypatch.setattr(runner, "_privacy_scope", lambda: FakeScope(next(fps)))

    async def fake_recompact(_app, summary, *, lang="zh"):
        called["n"] += 1
        return "short"

    monkeypatch.setattr(cs, "recompact_summary", fake_recompact)
    res = await runner._recompact_summary_only(sid, active, 9000, "manual")
    assert res["aborted"] is True and res["reason"] == "range_changed"
    assert called["n"] == 0  # 隐私指纹在调用模型前变了，绝不把旧内容送给模型


def test_reindex_files_updates_memory_md_without_full_rebuild(app):
    app.ws.write("MEMORY.md", "# MEMORY\n\n- 唯一标记ALPHA_KEEP\n- 唯一标记BETA_DROP\n")
    app.memory.reindex()
    assert app.memory.search("BETA_DROP")
    app.ws.write("MEMORY.md", "# MEMORY\n\n- 唯一标记ALPHA_KEEP\n")
    app.memory.reindex_files(("MEMORY.md",))
    assert not app.memory.search("BETA_DROP")
    assert app.memory.search("ALPHA_KEEP")
