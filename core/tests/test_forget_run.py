# 遗忘按登记表编排（M25）：forget_run.run 只编排，每张表的清法在属主的钩子 / 登记表规则里。
# 金丝雀：每张存原文的表造一行带着金丝雀串，「忘掉」之后全库搜不到；每张有会话列的表造一行指向会话 S，删会话之后全库搜不到 S；
# 备份包副本上跑和活库上跑结果相同；删会话 usage 行保留；hybrid_inputs 只处理一遍；钩子失败不挡后面的、重跑结果一致。
# 跑：uv run pytest tests/test_forget_run.py（本机别跑，走 ops/release/tools/remote_test.sh）
from __future__ import annotations


import pytest

from pam.mem import forget_run
from pam.store import tables as T

CANARY = "canaryqx7"
SID = "ses_canaryqx7"
# 不参与金丝雀的表：键值表另测；全文索引、聊天原话按设计保留（keep）
SKIP = {"kv"}


def _insert(db, name: str, /, **over) -> bool:
    """按表结构造一行：给定的列用给定的值，其余有默认值 / 可空的不填，必填的填 0 或占位。造不出来返回 False。"""
    info = db.all(f'PRAGMA table_info("{name}")')
    if not info:
        return False
    vals: dict = {}
    for c in info:
        n, t = c["name"], (c["type"] or "").upper()
        if n in over:
            vals[n] = over[n]
        elif c["pk"] and "INT" in t:
            vals[n] = 900 + len(vals)
        elif c["pk"]:
            vals[n] = f"{name[:6]}_{len(vals)}_{CANARY[:3]}"
        elif c["notnull"] and c["dflt_value"] is None:
            vals[n] = 0 if ("INT" in t or "REAL" in t) else "x"
    if not vals:
        return False
    with db.write() as cx:
        cx.execute(f'INSERT OR REPLACE INTO "{name}"({",".join(chr(34) + k + chr(34) for k in vals)}) VALUES({",".join("?" * len(vals))})', list(vals.values()))
    return True


def _left(db, needle: str, skip=()) -> dict[str, int]:
    """全库每张表每一列里还剩几处 needle（表名 → 行数）。"""
    out: dict[str, int] = {}
    for r in db.all("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
        name = r["name"]
        if name in skip or ("_fts" in name and name != "memory_fts"):  # 全文索引的影子表不查；memory_fts 自己存着整段原文（遗忘钩子清），要查
            continue
        cols = [c["name"] for c in db.all(f'PRAGMA table_info("{name}")')]
        if not cols:
            continue
        where = " OR ".join(f'CAST("{c}" AS TEXT) LIKE ?' for c in cols)
        n = db.one(f'SELECT COUNT(*) AS n FROM "{name}" WHERE {where}', [f"%{needle}%"] * len(cols))["n"]
        if n:
            out[name] = n
    return out


def _text_tables(db) -> list[str]:
    have = {r["name"] for r in db.all("SELECT name FROM sqlite_master WHERE type='table'")}
    return [n for n, t in T.all_tables().items() if t.text_cols and t.on_hit != "keep" and n in have and n not in SKIP]


def _seed_text(app) -> tuple[list[str], list[str]]:
    from pam.mem import forget_run

    agent = getattr(app, "agent_db", None)
    agent_names = forget_run._agent_table_names()
    done, missed = [], []
    for n, t in T.all_tables().items():
        if not t.text_cols or t.on_hit == "keep" or n in SKIP:
            continue
        target = agent if agent is not None and n in agent_names else app.db
        cols = {c["name"] for c in target.all(f'PRAGMA table_info("{n}")')}
        if not cols:
            continue
        over = {c: f"关于{CANARY}的内容" for c in t.text_cols if c in cols}
        (done if _insert(target, n, **over) else missed).append(n)
    return done, missed


def _left_all(app, needle: str, skip=()) -> dict[str, int]:
    out = _left(app.db, needle, skip)
    agent = getattr(app, "agent_db", None)
    if agent is not None:
        out.update(_left(agent, needle, skip))
    return out


def test_collab_tables_are_covered_by_canary(app):
    """bots / groups / comm_deliveries 只填登记表规则，金丝雀照样覆盖它们（不豁免）。"""
    assert {"comm_deliveries"} <= set(_text_tables(app.db))
    for n in ("bots", "groups", "comm_deliveries"):
        assert T.TABLES[n].on_session == "delete" and T.TABLES[n].session_col


def test_forget_canary(app):
    db = app.db
    done, missed = _seed_text(app)
    assert not missed, f"这些表造不出行，金丝雀没覆盖：{missed}"
    before = _left_all(app, CANARY)
    assert set(done) <= set(before) | {"kv"}, f"造的行没写进去：{set(done) - set(before)}"
    scope = forget_run.make_scope(app, app.forget._terms([CANARY]))
    reports = forget_run.run(app, scope)
    assert not forget_run.failed(reports), forget_run.failed(reports)
    left = _left_all(app, CANARY, skip={n for n, t in T.all_tables().items() if t.on_hit == "keep"})
    assert not left, f"忘掉之后这些表里还留着原文：{left}"


def test_session_canary(app):
    db = app.db
    seeded = []
    for n, t in T.all_tables().items():
        if not t.session_col or t.on_session in ("none", "keep") or n in SKIP:
            continue
        cols = {c["name"] for c in db.all(f'PRAGMA table_info("{n}")')}
        if t.session_col in cols and _insert(db, n, **{t.session_col: SID}, **({"status": "done"} if n == "phone_runs" else {}), **({"lifetime": "session"} if n == "grants" else {})):  # 长期授权不随会话删
            seeded.append(n)
    for prefix, kp in T.all_kv().items():
        if kp.per_session:
            db.kv_set(f"{prefix}{SID}", "v")
    assert seeded and _left(db, SID)
    reports = forget_run.run(app, forget_run.ForgetScope(sessions=(SID,)))
    assert not forget_run.failed(reports), forget_run.failed(reports)
    left = _left(db, SID)
    assert not left, f"删会话之后这些表里还有它：{left}"


def test_usage_rows_stay_with_null_session(app):
    db = app.db
    for i in range(3):
        _insert(db, "usage", session_id=SID, prompt_tokens=100 + i, completion_tokens=10)
    total = db.one("SELECT COUNT(*) AS n, SUM(prompt_tokens) AS p FROM usage")
    forget_run.run(app, forget_run.ForgetScope(sessions=(SID,)))
    after = db.one("SELECT COUNT(*) AS n, SUM(prompt_tokens) AS p FROM usage")
    assert (after["n"], after["p"]) == (total["n"], total["p"])
    assert not db.one("SELECT 1 AS x FROM usage WHERE session_id=?", (SID,))


def test_hybrid_inputs_handled_once(app, monkeypatch):
    from pam.turn import turn_queue

    calls = []
    real = turn_queue.forget
    monkeypatch.setattr(turn_queue, "forget", lambda *a, **k: calls.append(1) or real(*a, **k))
    forget_run.run(app, forget_run.make_scope(app, app.forget._terms([CANARY]), sessions=(SID,), messages=("m_none",)))
    assert len(calls) == 1


def test_hook_failure_keeps_going_and_rerun_matches_clean_run(app, monkeypatch):
    from pam.feeds import feed

    db = app.db
    _insert(db, "feed_mentions", quote=f"提到{CANARY}", what=CANARY, topic=CANARY)
    real = feed.forget

    def boom(*a, **k):
        raise RuntimeError("坏了")
    monkeypatch.setattr(feed, "forget", boom)
    scope = forget_run.make_scope(app, app.forget._terms([CANARY]))
    reports = forget_run.run(app, scope)
    assert len(forget_run.failed(reports)) == 1  # 失败的这一个记进报告
    assert db.one("SELECT 1 AS x FROM feed_mentions")
    monkeypatch.setattr(feed, "forget", real)
    reports = forget_run.run(app, forget_run.make_scope(app, app.forget._terms([CANARY])))
    assert not forget_run.failed(reports)
    assert not _left(db, CANARY, skip={n for n, t in T.all_tables().items() if t.on_hit == "keep"})

@pytest.mark.parametrize("name", ["hybrid_inputs", "events", "bg_procs", "uploads", "compactions", "todos", "phone_runs"])
def test_hook_paths_import_with_the_unified_signature(name):
    import importlib
    import inspect

    t = T.TABLES[name]
    assert t.hook, name
    mod, _, fn = t.hook.partition(":")
    sig = inspect.signature(getattr(importlib.import_module(mod), fn))
    assert list(sig.parameters)[:3] == ["app", "scope", "cx"], (name, sig)


def test_blank_counts_are_what_actually_got_cleared(app):
    """审查怀疑「原文一条 UPDATE + 状态一条带 deleted<2 的 UPDATE」会让 rep.layers 按扫描行数走、虚增条数。
    实测不虚增，这条把口径钉住：清到的条数 = 原文那条 UPDATE 的 rowcount（这一次实测：活库 schema 下 32 张 on_hit=blank 的
    表逐一「ids 数 == rowcount」，且没有哪张 blank 表只有状态列、不跑原文那条），而用户自己删过的那行（deleted=2）原文照清——它确实被清掉了一条，
    所以照算；只有状态列不动（保持 2，产物从回收站恢复时不会被放回来）。"""
    db = app.db
    plain = app.feed.add_unit(f"关于{CANARY}的一条", "正文一")
    by_user = app.feed.add_unit(f"关于{CANARY}的另一条", "正文二")
    app.feed.delete_unit(by_user["unit_id"], by_user=True)
    reports = forget_run.run(app, forget_run.make_scope(app, app.forget._terms([CANARY])))
    assert not forget_run.failed(reports), forget_run.failed(reports)
    rep = next(r for r in reports if r.name == "units")
    rows = {r["unit_id"]: dict(r) for r in db.all("SELECT unit_id, title, body_md, deleted FROM units WHERE unit_id IN (?,?)",
                                                  (plain["unit_id"], by_user["unit_id"]))}
    assert sum(rep.layers.values()) == len(rows) == 2  # 两条的原文都清空了：计数按实际清掉的行算，不按扫描行数虚增
    assert all(not r["title"] and not r["body_md"] for r in rows.values())
    assert rows[plain["unit_id"]]["deleted"] == 1  # 系统收掉
    assert rows[by_user["unit_id"]]["deleted"] == 2  # 用户删的不被抹平成 1
