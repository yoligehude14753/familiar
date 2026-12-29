"""备份包预查的工作量（M41）：减工作量的几处改动都不能改结果——
指纹比对（三字组判一次记住 + 同句只比一次）、term_hit（子串先判 + 编译缓存）、说法在库里 instr 预筛、预查和重写共用命中行号。"""
from __future__ import annotations

import random
import re
import sqlite3

from pam.mem import forget, forget_run as fr


def _ref_term_hit(text, terms, exclude=()):
    low = (text or "").lower()
    for x in exclude:
        low = low.replace(x, "\0")
    for t in terms:
        if not t:
            continue
        pre = r"(?<![a-z0-9])" if re.match(r"[a-z0-9]", t) else ""
        post = r"(?:'s|s|es)?(?![a-z0-9])" if re.search(r"[a-z0-9]$", t) else ""
        if re.search(pre + re.escape(t) + post, low):
            return True
    return False


def test_term_hit_same_as_plain_regex():
    texts = ["Ann went to the annual party", "joanne said hi", "ann's book", "我和阿杰去了公园", "ANN is here", "", "阿杰丰富", "x ann\0y"]
    cases = [(["ann"], ()), (["阿杰"], ()), (["ann", "阿杰"], ()), (["阿杰"], ("阿杰丰",)), ([""], ()), (["Ann"], ()), (["ann's"], ())]
    for t in texts:
        for terms, ex in cases:
            assert forget.term_hit(t, terms, ex) == _ref_term_hit(t, terms, ex), (t, terms, ex)

def _db() -> sqlite3.Connection:
    c = sqlite3.connect(":memory:", isolation_level=None)
    c.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, a TEXT, b TEXT)")
    rows = [(i, f"这是第{i}条普通的话", "无关" if i % 7 else "提到了阿杰的事") for i in range(200)]
    rows += [(1000, None, "Ann 来过"), (1001, "annual report", None), (1002, "ANN's note", "x")]
    c.executemany("INSERT INTO t VALUES(?,?,?)", rows)
    return c

# ---------- 分段并行 / 锚点快速排除 / 工作进程数 ----------
def test_near_anchor_prefilter_same_as_exact():
    rnd = random.Random(11)
    texts = ["今天和阿杰讨论了新的出差安排，机票订在周五下午三点出发去上海", "我喜欢喝美式咖啡不加糖也不加奶每天早上一杯"]
    fast = fr.Near(texts, 0.8)
    exact = fr.Near(texts, 0.8)
    exact.anchors = []
    assert fast.anchors  # 句子少，开了快速排除
    pool = "今天和阿杰讨论了新的出差安排机票订在周五下午三点出发去上海我喜欢喝美式咖啡不加糖也不加奶每天早上一杯风雨"
    rows = [t for t in texts] + [t + "。" + "无关的话" * 40 for t in texts] + ["".join(rnd.choice(pool) for _ in range(rnd.randint(5, 400))) for _ in range(300)]
    rows += ["啊" * 500, "", "abc", texts[0][:12], ("前面一大段无关的内容" * 30) + texts[1]]
    for r in rows:
        assert fast(r) == exact(r), r[:30]


def test_scan_hits_parallel_same_as_single(tmp_path, monkeypatch):
    from pam.mem import heavy_workers as hw

    db = tmp_path / "x.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, a TEXT)")
    c.executemany("INSERT INTO t VALUES(?,?)", [(i, f"第{i}行" + ("提到了阿杰" if i % 13 == 0 else "无关")) for i in range(1, 3001)])
    c.commit()
    c.close()
    monkeypatch.setattr(hw, "PAR_MIN_ROWS", 100)
    spec = (["阿杰"], (), [], 0.8)
    one = hw.scan_hits(str(db), "t", ("a",), "", spec, 1)
    par = hw.scan_hits(str(db), "t", ("a",), "", spec, 3)
    assert one == par == [i for i in range(1, 3001) if i % 13 == 0]


def test_scan_workers_bounded(monkeypatch):
    import os

    from pam.mem import heavy_workers as hw

    monkeypatch.setattr(os, "cpu_count", lambda: 4)
    assert hw.scan_workers() == 2
    monkeypatch.setattr(os, "cpu_count", lambda: 1)
    assert hw.scan_workers() == 1
    monkeypatch.setattr(os, "cpu_count", lambda: 128)
    assert 1 <= hw.scan_workers() <= 8


def test_forget_plan_dense_observations_bound_worker_result(app, monkeypatch):
    """足够多的 64 位行号使原来的单次回包越过 256 KiB。只读预览必须拒绝整份宽计划。"""
    import pickle

    from pam.mem import heavy_workers as hw

    n = 35000
    base = 1 << 55
    with app.agent_db.write() as c:
        c.executemany("INSERT INTO agent_observations(id,source,kind,observed_at,entities,content_hash,created_at)"
                      " VALUES(?,'agent.codex','agent.transcript',1,'[]',?,1)", ((str(i), f"key{i}") for i in range(n)))
        c.executemany("INSERT INTO agent_observation_bodies(rowid,obs_id,text) VALUES(?,?,'会议纪要')",
                      ((base + i, str(i)) for i in range(n)))
    sizes = []
    submit = hw.heavy_sync

    def measure(app, kind, key, fn, *args, label=""):
        result = submit(app, kind, key, fn, *args, label=label)
        sizes.append(len(pickle.dumps(result, protocol=pickle.HIGHEST_PROTOCOL)))
        return result

    monkeypatch.setattr(hw, "heavy_sync", measure)
    assert len(pickle.dumps(list(range(base, base + n)), protocol=pickle.HIGHEST_PROTOCOL)) > 262144
    plan = app.forget.plan(["会议纪要"], None)
    assert plan["too_broad"] and sizes and max(sizes) < 262144
    assert "error" in app.forget.confirm(plan["plan_id"], None)
    assert app.agent_db.one("SELECT count(*) AS n FROM agent_observation_bodies")["n"] == n
    assert not app.forget.blocked()["terms"]
    ids = forget._obs_rids(app, app.agent_db, "agent_observation_bodies", ("text",), "", (["会议纪要"], (), [], 0.0))
    assert list(ids) == list(range(base, base + n))
    assert max(sizes) < 262144

