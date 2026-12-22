# test.reset_case（W2）：评测沙箱的进程内原子重置 RPC。
# ① 非 PAM_TEST_MODE=1：一律 forbidden，一行都不动；
# ② 测试模式下调用之后：运行态表清空、counts 是真实删除的行数、residual 是清完的剩余行数（判据）、keep_modules 里的模块开着、
#    通知回到「全读」；
# ③ 负控：复位过程中又冒出来的残留行必须被 residual 报出来（counts 说删了 N 行不等于现在干净）。
# 跑：core/.venv/bin/python -m pytest core/tests/test_eval_reset_rpc.py -q
from __future__ import annotations

import pytest

from pam.base.rpc_base import RpcError
from pam.entry.rpc import Rpc
from pam.entry.runtime_rpc import LATE_TABLES, RUNTIME_TABLES
from pam.store.db import now

pytestmark = pytest.mark.asyncio

KEEP = "workflows"  # 注册表里默认关、没 hidden 的功能模块：复位之后要能重新打开它（日记已封死，换 workflows）


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def _existing(app) -> list[str]:
    """这台 Core 的库真有的运行态表（老库 / 精简库少几张是正常的，runtime_rpc 会跳过）。"""
    have = {r["name"] for r in app.db.all("SELECT name FROM sqlite_master WHERE type='table'")}
    return [t for t in RUNTIME_TABLES if t in have]


def _count(app, table: str) -> int:
    where = " WHERE lifetime='session'" if table == "grants" else ""  # 与 runtime_rpc 的删法同一口径（tables.py 的 session_where）
    return int(app.db.one(f'SELECT COUNT(*) AS n FROM "{table}"{where}')["n"])


def _seed(app) -> None:
    """一例跑完会留下的那种运行态：会话、消息、回合、审批、手机任务、定时任务运行、记忆写入台账、后台件。"""
    sid = app.session_store.new_session("side", title="一例")
    app.session_store.add_message(sid, "user", "帮我看下明天的天气")
    app.session_store.add_message(sid, "assistant", "好")
    app.session_store.add_message(sid, "user", "还有明天要不要带伞")
    t = now()
    with app.db.write() as c:
        c.execute("INSERT INTO turns(turn_id,session_id,run_id,input_message_id,origin,status,created_at) VALUES(?,?,?,?,?,?,?)",
                  ("turn_eval", sid, "run_eval", None, "chat", "claimed", t))
        c.execute("INSERT INTO approvals(approval_id,tool,payload,session_id,status,created_at) VALUES(?,?,?,?,?,?)",
                  ("ap_eval", "send", "{}", sid, "pending", t))
        c.execute("INSERT INTO phone_runs(run_id,node_id,session_id,goal,status,started_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                  ("run_eval", "node_eval", sid, "查天气", "running", t, t))
        c.execute("INSERT INTO task_runs(run_id,job_id,trigger,status) VALUES(?,?,?,?)", ("tr_eval", "job_eval", "manual", "running"))
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,created_at) VALUES(?,?,?,?)", ("cl_eval", "fact", "他明天出差", t))
        c.execute("INSERT INTO bg_procs(proc_id,session_id,command,started_at) VALUES(?,?,?,?)", ("bg_eval", sid, "sleep 1", t))
        c.execute("INSERT INTO grants(grant_id,tool,effect,scope_kind,lifetime,session_id,created_at) VALUES(?,?,?,?,?,?,?)",
                  ("g_sess", "send", "allow", "tool", "session", sid, t))
        c.execute("INSERT INTO grants(grant_id,tool,effect,scope_kind,lifetime,created_at) VALUES(?,?,?,?,?,?)",
                  ("g_forever", "send", "allow", "tool", "always", t))


async def test_forbidden_outside_the_eval_sandbox(app, monkeypatch):
    """没有 PAM_TEST_MODE=1：forbidden，表里的行一条不少（生产上这个方法等于不存在）。"""
    monkeypatch.delenv("PAM_TEST_MODE", raising=False)
    monkeypatch.delenv("PAM_TEST_PHONE_SYNC", raising=False)
    _seed(app)
    before = {t: _count(app, t) for t in _existing(app)}
    with pytest.raises(RpcError) as e:
        await rpc(app).call("test.reset_case", {}, None)
    assert e.value.code == "forbidden"
    assert {t: _count(app, t) for t in _existing(app)} == before


async def test_reset_clears_runtime_state_and_reports_real_counts(app, monkeypatch):
    """测试模式下：运行态表清空、counts 是真实删除数（诊断）、residual 是清完的剩余行数（判据）、主会话还在且已读、keep_modules 重新打开。"""
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    _seed(app)
    assert app.modules.enabled(KEEP) is False  # 注册表默认关着
    tables = _existing(app)
    before = {t: _count(app, t) for t in tables}
    assert before["messages"] >= 3 and before["sessions"] >= 2, "先造出真会留下残留的那种运行态"

    r = await rpc(app).call("test.reset_case", {"keep_modules": [KEEP]}, None)

    assert r["ok"] is True
    # counts：这次 DELETE 删掉的行数（诊断用；跑过数据的用例必然 > 0，不能拿它当「清干净了」的判据）
    assert set(r["counts"]) == set(tables), "每张运行时态表都要报数（少的那几张是这台库没有的表）"
    for t in tables:
        if t in LATE_TABLES:
            assert r["counts"][t] >= before[t], "events 留到最后清：复位自己发的事件也一起清掉，只会多删不会少删"
        else:
            assert r["counts"][t] == before[t], "counts 要是真实删掉的行数，不是猜的"
    # residual：清完还剩几行（与删除同一条件数：grants 只数会话级）——这才是判据
    assert set(r["residual"]) == set(tables), "residual 要覆盖同一批表"
    assert r["residual"]["messages"] == 0, f"messages 没清干净：还剩 {r['residual']['messages']} 行"
    assert r["residual"]["sessions"] <= 1, "sessions 只允许 1 行：按需重建的主会话"
    assert r["residual"]["grants"] == 0, "会话级授权要清掉（lifetime='always' 的不算残留，不在删除条件里）"
    for t, n in r["residual"].items():
        if t != "sessions":
            assert n == 0, f"{t} 没清干净：还剩 {n} 行"
    # residual 说的是「库里现在还剩几行」，与 counts 各说一件事
    for t in tables:
        got = _count(app, t)
        assert r["residual"][t] == got, f"{t}: residual 报的和库里实际的不一致（{r['residual'][t]} vs {got}）"
        if t == "sessions":
            assert got == 1, "只剩按需重建的主会话"
        else:
            assert got == 0, f"{t} 没清干净：还剩 {got} 行"

    main = app.db.one("SELECT session_id, seen_at, manual_unread FROM sessions")
    assert main["session_id"] == "main" and main["seen_at"] and not main["manual_unread"]
    assert r["notifications_read"] is True

    assert app.modules.enabled(KEEP) is True, "keep_modules 里的模块要重新开着"


async def test_residual_reports_rows_that_came_back(app, monkeypatch):
    """负控：复位过程中又冒出一行残留（后台件没收干净）→ residual 报出来，counts 仍只记删掉的那些。
    这条钉的是「counts > 0 ≠ 现在干净」：只看 counts 的判据会漏掉残留。"""
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    _seed(app)
    deleted = _count(app, "memory_claims")
    assert deleted >= 1
    real_reset = app.modules.reset

    def reset_then_leak():
        out = real_reset()  # 真复位照做，然后塞一行进去，模拟没清干净的残留
        with app.db.write() as c:  # memory_claims 不需要会话行（会话在这一步已经被删掉了）
            c.execute("INSERT INTO memory_claims(claim_id,kind,text,created_at) VALUES(?,?,?,?)",
                      ("cl_leak", "fact", "没清干净的残留", now()))
        return out

    monkeypatch.setattr(app.modules, "reset", reset_then_leak)
    r = await rpc(app).call("test.reset_case", {}, None)

    assert r["counts"]["memory_claims"] == deleted, "counts 只记这一步删掉的行数"
    assert r["residual"]["memory_claims"] == 1, "残留必须被 residual 报出来（上层的 env_invalid 判据就靠这个字段）"
    assert r["residual"]["messages"] == 0


async def test_unknown_module_is_bad_request_and_nothing_is_cleared(app, monkeypatch):
    """keep_modules 里有不认识的模块 id：bad_request，一行都不清（参数先校验再动手）。"""
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    _seed(app)
    before = {t: _count(app, t) for t in _existing(app)}
    with pytest.raises(RpcError) as e:
        await rpc(app).call("test.reset_case", {"keep_modules": ["no_such_module"]}, None)
    assert e.value.code == "bad_request"
    assert {t: _count(app, t) for t in _existing(app)} == before


# ─────────── test.reset_case 的 clear_world（W1：跨用例世界状态彻底隔离） ───────────
# 世界模式（评测 v2）会先 reset 再用 test.world_seed 把快照里的历史灌回来；灌进来的 observations / goals /
# tasks / people_* 不属于运行态，默认 reset 不清它们 —— 于是上一例注入的通知与任务会串到下一例，而
# test.world_seed 是 INSERT OR IGNORE，脏行不会被快照覆盖。clear_world=True 就是补这一刀的开关。
WORLD_ONLY = ("memory_items", "observations", "observation_bodies", "tasks", "goals", "people_same", "people_seen")


def _world_count(app, table: str) -> int:
    """世界表都没有 session_where，与 clear_rows / count_rows 的默认口径一致。"""
    return int(app.db.one(f'SELECT COUNT(*) AS n FROM "{table}"')["n"])


def _seed_world(app) -> None:
    """一例世界模式跑完之后留在库里的那种「世界历史」：观察 + 正文、目标、任务、见过的人、同一人判定。"""
    t = now()
    with app.db.write() as c:
        c.execute("INSERT INTO memory_items(item_id,text,created_at) VALUES(?,?,?)",
                  ("item_eval", "上一例的观察摘要", t))
        c.execute("INSERT INTO memory_fts(ref,kind,text) VALUES(?,?,?)", ("item_eval", "item", "上一例的观察摘要"))
        app.db.kv_set_tx(c, "memory.watermark", str(t))
        app.db.kv_set_tx(c, "people_graph.obs_rowid", "57")
        app.db.kv_set_tx(c, "eval.keep", "preserve")
        c.execute("INSERT INTO observations(id,source,kind,observed_at,entities,content_hash,created_at) VALUES(?,?,?,?,?,?,?)",
                  ("obs_eval", "android.notifications", "notification", t, "[]", "h_eval", t))
        c.execute("INSERT INTO observation_bodies(obs_id,text) VALUES(?,?)", ("obs_eval", "取件码 5-1-8063"))
        c.execute("INSERT INTO goals(goal_id,title,created_at,updated_at) VALUES(?,?,?,?)",
                  ("goal_eval", "把出差定下来", t, t))
        c.execute("INSERT INTO goal_updates(update_id,goal_id,title,effective_at) VALUES(?,?,?,?)",
                  ("upd_eval", "goal_eval", "上一例的进度", t))
        c.execute("INSERT INTO goal_suggestions(suggestion_id,goal_id,idea_id,created_at) VALUES(?,?,?,?)",
                  ("sug_eval", "goal_eval", "idea_eval", t))
        c.execute("INSERT INTO goal_learning(goal_id,studies) VALUES(?,?)", ("goal_eval", 1))
        c.execute("INSERT INTO tasks(job_id,title,schedule_key,created_at,updated_at) VALUES(?,?,?,?,?)",
                  ("job_eval", "周一提醒我改签", "0 9 * * 1", t, t))
        c.execute("INSERT INTO people_seen(name,kind,place,n,last_at) VALUES(?,?,?,?,?)",
                  ("李经理", "person", "sms", 3, t))
        c.execute("INSERT INTO people_same(pair_id,a,b,state,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                  ("pair_eval", "李经理", "李总", "same", t, t))


async def test_world_only_tables_are_exactly_the_world_minus_runtime():
    """WORLD_ONLY_TABLES 必须恰好是 WORLD_TABLES − RUNTIME_TABLES：两边任一处加表都不许悄悄漏掉清理。"""
    from pam.entry.runtime_rpc import WORLD_ONLY_TABLES, WORLD_TABLES

    assert set(WORLD_ONLY_TABLES) == set(WORLD_TABLES) - set(RUNTIME_TABLES)
    assert set(WORLD_ONLY_TABLES) == set(WORLD_ONLY)


async def test_clear_world_default_off_leaves_world_tables_untouched(app, monkeypatch):
    """默认 False：老调用方（产品 / 现有评测脚本）行为逐字节不变 —— 世界表一行不少，counts / residual 里也不出现。"""
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    _seed(app)
    _seed_world(app)
    before = {t: _world_count(app, t) for t in WORLD_ONLY}
    assert all(n > 0 for n in before.values()), "先造出真的世界历史"

    r = await rpc(app).call("test.reset_case", {}, None)

    assert r["ok"] is True
    assert set(WORLD_ONLY) & set(r["counts"]) == set(), "默认不碰世界表：counts 里不该有它们"
    assert set(WORLD_ONLY) & set(r["residual"]) == set(), "默认不碰世界表：residual 里也不该有它们"
    assert {t: _world_count(app, t) for t in WORLD_ONLY} == before, "默认 False 时世界历史必须原样还在"
    assert app.db.kv_get("memory.watermark") and app.db.kv_get("people_graph.obs_rowid") == "57"
    assert all(_count(app, t) >= 1 for t in ("goal_updates", "goal_suggestions", "goal_learning"))


async def test_clear_world_true_zeroes_world_tables_with_counts_and_residual(app, monkeypatch):
    """世界表在同一事务里清空，counts 报真实删除行数，residual 同口径数一遍且必须全 0。"""
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    _seed(app)
    _seed_world(app)
    before = {t: _world_count(app, t) for t in WORLD_ONLY}
    assert all(n > 0 for n in before.values())

    r = await rpc(app).call("test.reset_case", {"clear_world": True}, None)

    assert r["ok"] is True
    assert set(WORLD_ONLY) <= set(r["counts"]), "clear_world=True 时 counts 要能看到各表删除行数"
    assert set(WORLD_ONLY) <= set(r["residual"]), "残留口径要带上全部世界表"
    for t in WORLD_ONLY:
        assert r["counts"][t] == before[t], f"{t}: counts 要是真实删掉的行数"
        assert r["residual"][t] == 0, f"{t} 没清干净：residual 报了 {r['residual'][t]}"
        assert _world_count(app, t) == 0, f"{t} 没清干净：库里还剩 {_world_count(app, t)} 行"
    # 运行态那一半照旧：世界清零不能把「运行态复位」变成半截
    assert r["residual"]["messages"] == 0 and r["residual"]["sessions"] <= 1
    assert r["residual"]["memory_fts"] == 0
    assert app.db.kv_get("memory.watermark") is None and app.db.kv_get("people_graph.obs_rowid") is None
    assert app.db.kv_get("eval.keep") == "preserve"
    for name in ("goal_updates", "goal_suggestions", "goal_learning"):
        assert r["counts"][name] >= 1
        assert r["residual"][name] == _count(app, name) == 0


async def test_clear_world_outside_the_sandbox_is_still_forbidden(app, monkeypatch):
    """没有 PAM_TEST_MODE=1：带着 clear_world=True 也一律 forbidden，世界表一行不动（生产上这个方法等于不存在）。"""
    monkeypatch.delenv("PAM_TEST_MODE", raising=False)
    _seed_world(app)
    before = {t: _world_count(app, t) for t in WORLD_ONLY}
    with pytest.raises(RpcError) as e:
        await rpc(app).call("test.reset_case", {"clear_world": True}, None)
    assert e.value.code == "forbidden"
    assert {t: _world_count(app, t) for t in WORLD_ONLY} == before


async def test_clear_world_must_be_a_boolean(app, monkeypatch):
    """clear_world 不是布尔：bad_request，一行都不清（参数先校验再动手，与 keep_modules 同一纪律）。"""
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    _seed(app)
    _seed_world(app)
    before = {t: _world_count(app, t) for t in WORLD_ONLY}
    with pytest.raises(RpcError) as e:
        await rpc(app).call("test.reset_case", {"clear_world": "yes"}, None)
    assert e.value.code == "bad_request"
    assert {t: _world_count(app, t) for t in WORLD_ONLY} == before
    assert _count(app, "messages") > 0, "参数没过校验：运行态也不许动"


@pytest.mark.parametrize("scope", ["block", "term", "claim", "pending", "failed"])
async def test_clear_world_rejects_reusing_a_core_with_forget_state(app, monkeypatch, scope):
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    _seed(app)
    with app.db.write() as c:
        if scope == "block":
            table = "forget_block"
            c.execute("INSERT INTO forget_block(term,created_at) VALUES(?,?)", ("示例私密词", now()))
        elif scope in ("term", "claim"):
            table = "forget_tombstones"
            c.execute("INSERT INTO forget_tombstones(tombstone_id,kind,term,claim_id,created_at) VALUES(?,?,?,?,?)",
                      ("t_eval", scope, "示例私密词" if scope == "term" else "", "cl_eval" if scope == "claim" else None, now()))
        else:
            table = "forget_compensation"
            c.execute("INSERT INTO forget_compensation(job_id,kind,target,state,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                      ("forget_eval", "file", "示例私密词", scope, now(), now()))
    before = _count(app, table), _count(app, "messages")
    with pytest.raises(RpcError) as error:
        await rpc(app).call("test.reset_case", {"clear_world": True}, None)
    assert error.value.code == "eval_forget_state_changed"
    assert error.value.extra["fresh_core_required"] is True
    assert "示例私密词" not in str(error.value.body())
    assert (_count(app, table), _count(app, "messages")) == before
    assert (await rpc(app).call("test.reset_case", {}, None))["ok"]
    assert _count(app, table) == before[0]


async def test_clear_world_ignores_plans_and_historical_forgotten_claims(app, monkeypatch):
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    with app.db.write() as c:
        app.db.kv_set_tx(c, "forget.plan:example", "{}")
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,status,created_at) VALUES(?,?,?,?,?)",
                  ("old", "fact", "", "forgotten", now()))
        c.execute("INSERT INTO forget_compensation(job_id,kind,target,state,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                  ("settled", "file", "example", "done", now(), now()))
    result = await rpc(app).call("test.reset_case", {"clear_world": True}, None)
    assert result["ok"] and result["residual"]["memory_claims"] == 0
    assert _count(app, "forget_compensation") == 1
