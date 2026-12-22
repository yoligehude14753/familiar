# 状态词静态用例（M44）：按语法树扫出源码里所有对「运行状态表」写 / 比较 status 的 SQL 字面量，值必须都在统一词表（jobs/registry.py 的 13 个词）里——防第 14 种说法出现。
# 暂缓模块（bots/ groups/ comm.py）按文件白名单；还没收敛的表（vocab.CONVERTED 之外）暂不扫，只许变短。
from __future__ import annotations

import ast
import re
import sqlite3
from pathlib import Path

import pytest

from pam.jobs import registry as R
from pam.jobs import vocab

SRC = Path(__file__).resolve().parents[1] / "src" / "pam"
# 还没收敛的表（M44 分步做；每收敛一张就从这里删掉，只许变短）
def _unconverted() -> frozenset[str]:
    """还没收敛的表（M44 分步做；jobs/vocab.py 的 CONVERTED 里每加一张，这里就少一张）。"""
    return frozenset(vocab.TABLES) - frozenset(vocab.CONVERTED)


_COND = re.compile(r"""\b(?P<col>status|state)\s*(?:=|!=|<>|\bNOT\s+IN\b|\bIN\b)\s*(?:\((?P<many>[^)]*)\)|'(?P<one>[\w]+)')""", re.I)
_CASE = re.compile(r"""\b(?:THEN|ELSE)\s+'(\w+)'""", re.I)
_LIT = re.compile(r"'(\w+)'")


def _strings(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.lineno, node.value
        elif isinstance(node, ast.JoinedStr):
            yield node.lineno, "".join(v.value if isinstance(v, ast.Constant) else "?" for v in node.values)


def _deferred(rel: str) -> bool:
    return any(rel.startswith(p) or rel == p for p in vocab.DEFERRED_FILES)


def scan() -> list[tuple[str, int, str, str]]:
    """[(文件, 行, 表, 词表外的词)]。"""
    unconverted = _unconverted()
    bad: list[tuple[str, int, str, str]] = []
    for f in sorted(SRC.rglob("*.py")):
        rel = f.relative_to(SRC).as_posix()
        if _deferred(rel) or rel in ("jobs/vocab.py", "store/db.py"):  # db.py 的 _migrate 和各模块的 ensure_schema 是旧词唯一合法的家（历史行迁移；test_history_rows_with_old_words_are_migrated 逐个核对）
            continue
        try:
            tree = ast.parse(f.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        skip = [(n.lineno, n.end_lineno) for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "ensure_schema"]  # 各模块自己的建表 + 老库迁移函数：旧词的另一个合法的家
        for line, s in _strings(tree):
            if any(a_ <= line <= b_ for a_, b_ in skip):
                continue
            if len(s) < 12 or not re.search(r"\b(UPDATE|SELECT|INSERT|DELETE)\b", s, re.I):
                continue
            upd = re.match(r"\s*UPDATE\s+(\w+)", s, re.I)
            tables = [t for t in vocab.TABLES if re.search(rf"\b{t}\b", s) and t not in unconverted and (upd is None or upd.group(1) == t)]
            if not tables:
                continue
            cols = {vocab.TABLES[t] for t in tables}
            words: list[str] = []
            for m in _COND.finditer(s):
                if m["col"].lower() not in cols:
                    continue
                words += _LIT.findall(m["many"]) if m["many"] is not None else [m["one"]]
            if re.search(r"SET\s+(status|state)\s*=\s*CASE", s, re.I):
                words += _CASE.findall(s)
            for w in words:
                if w not in vocab.WORDS:
                    bad.append((rel, line, ",".join(tables), w))
    return bad


def test_all_status_literals_in_vocab():
    bad = scan()
    assert not bad, "运行状态表里出现了统一词表之外的状态词：\n" + "\n".join(f"{f}:{ln} [{t}] {w!r}" for f, ln, t, w in bad)


def test_vocab_is_the_thirteen_registry_words():
    assert vocab.WORDS == frozenset({"queued", "starting", "running", "parked", "waiting_compute", "paused", "awaiting_user", "orphaned",
                                     "succeeded", "failed", "cancelled", "expired", "merged"})
    assert vocab.WORDS == R.TERMINAL | {R.QUEUED, R.STARTING, R.RUNNING, R.PARKED, R.WAITING_COMPUTE, R.PAUSED, R.AWAITING_USER, R.ORPHANED}
    assert {k: v for k, v in vars(vocab.R).items() if k.isupper()} == {k: v for k, v in vars(R).items() if k.isupper() and isinstance(v, str) and v in vocab.WORDS}


def test_mapping_targets_are_words_and_terminal_reasons_present():
    for (table, old), (new, code) in vocab.OLD_TO_NEW.items():
        assert table in vocab.TABLES
        assert new in vocab.WORDS, (table, old, new)
        assert old not in vocab.WORDS or old == new, f"{table}.{old} 本身就是统一词，不该出现在映射里"
        if new in R.NEEDS_REASON:
            assert code, f"{table}.{old} → {new} 必须带 reason_code"


def test_deferred_whitelist_is_only_the_three_modules():
    assert vocab.DEFERRED_FILES == ("bots/", "groups/", "comm.py")


def test_scan_catches_a_new_word(tmp_path, monkeypatch):
    """往非暂缓文件里加一个词表外的状态字面量 → 扫描失败。"""
    f = tmp_path / "_status_vocab_probe.py"  # 写在临时目录、只扫它：不往 src 里落文件（并行跑的登记表检查会把它当成没登记的模块）
    f.write_text("SQL = \"UPDATE proactive_work SET status='frobnicated' WHERE work_id=?\"\n", encoding="utf-8")
    monkeypatch.setitem(globals(), "SRC", tmp_path)
    assert any(w == "frobnicated" for _, _, _, w in scan())


def test_history_rows_with_old_words_are_migrated(tmp_path):
    """映射表里已收敛的表，每个旧词造一行，打开库（_migrate）之后都是统一词、原因码对得上；再开一次不变。"""
    from pam.store.db import DB

    from pam.turn import turn_queue
    from pam.hybrid import remote as hybrid_remote

    def _open():
        d_ = DB(tmp_path / "old.db")
        turn_queue.ensure_schema(d_)  # 两张 hybrid 表由各自的 ensure 建表 / 迁移（不在 DB 里）
        hybrid_remote.ensure_schema(d_)
        return d_

    d = _open()
    seeds = {t: [(old, new, code) for (tt, old), (new, code) in vocab.OLD_TO_NEW.items() if tt == t] for t in vocab.CONVERTED}
    ids: dict[tuple[str, str], int] = {}
    with d.write() as c:
        for t, rows in seeds.items():
            col = vocab.TABLES[t]
            for i, (old, _, _) in enumerate(rows):
                cols = {c_[1]: c_ for c_ in c.execute(f"PRAGMA table_info({t})")}
                vals = {n: (f"{t}-{i}-{n}" if info[2].upper() == "TEXT" else 0) for n, info in cols.items() if info[3] and info[4] is None and info[5] == 0}
                for n, info in cols.items():
                    if info[5] and info[2].upper() == "TEXT":
                        vals[n] = f"{t}-{i}"
                vals[col] = old
                c.execute(f"INSERT INTO {t}({','.join(vals)}) VALUES({','.join('?' * len(vals))})", tuple(vals.values()))
                ids[(t, old)] = i
    d.close()
    for _ in range(2):
        d = _open()
        for (t, old), i in ids.items():
            new, code = vocab.OLD_TO_NEW[(t, old)]
            col = vocab.TABLES[t]
            rows = d.all(f"SELECT {col} AS s, reason_code AS r FROM {t}")
            assert any(r["s"] == new and (r["r"] or "") == code for r in rows), (t, old, new, code, rows)
            assert not any(r["s"] == old for r in rows), (t, old)
        d.close()


def test_phone_runs_finished_is_split_by_outcome(tmp_path):
    """老库 phone_runs.status='finished' 按 outcome 落到 succeeded / cancelled(stopped) / failed(结局词)；再开一次不变。"""
    from pam.store.db import DB

    d = DB(tmp_path / "ph.db")
    cases = {"done": ("succeeded", ""), "stopped": ("cancelled", "stopped"), "failed": ("failed", "failed"), "infeasible": ("failed", "infeasible")}
    with d.write() as c:
        cols = [r[1] for r in c.execute("PRAGMA table_info(phone_runs)")]
        for oc in cases:
            vals = {"run_id": f"r-{oc}", "status": "finished", "outcome": oc}
            for r in c.execute("PRAGMA table_info(phone_runs)").fetchall():
                if r[3] and r[4] is None and r[1] not in vals:
                    vals[r[1]] = 0 if r[2].upper() in ("INTEGER", "REAL") else "x"
            assert set(vals) <= set(cols)
            c.execute(f"INSERT INTO phone_runs({','.join(vals)}) VALUES({','.join('?' * len(vals))})", tuple(vals.values()))
    d.close()
    for _ in range(2):
        d = DB(tmp_path / "ph.db")
        for oc, (st, code) in cases.items():
            r = d.one("SELECT status, reason_code FROM phone_runs WHERE run_id=?", (f"r-{oc}",))
            assert (r["status"], r["reason_code"] or "") == (st, code), (oc, dict(r))
            assert vocab.phone_finished(oc) == (st, code)
        d.close()


def test_workflow_card_state_words_are_migrated(tmp_path):
    """presentations(kind=workflow_run) 的 state.status 旧词换成统一词；再开一次不变。"""
    import json

    from pam.store.db import DB

    d = DB(tmp_path / "pc.db")
    olds = {"pending": "queued", "done": "succeeded", "stopped": "cancelled", "running": "running", "failed": "failed"}
    with d.write() as c:
        for i, old in enumerate(olds):
            c.execute("INSERT INTO presentations(presentation_id,kind,data,state,created_at) VALUES(?,?,?,?,?)",
                      (f"p{i}", "workflow_run", "{}", json.dumps({"status": old, "phase": "x"}), 0))
        c.execute("INSERT INTO presentations(presentation_id,kind,data,state,created_at) VALUES('q','file','{}',?,0)", (json.dumps({"status": "done"}),))
    d.close()
    for _ in range(2):
        d = DB(tmp_path / "pc.db")
        for i, new in enumerate(olds.values()):
            assert json.loads(d.one("SELECT state FROM presentations WHERE presentation_id=?", (f"p{i}",))["state"])["status"] == new
        assert json.loads(d.one("SELECT state FROM presentations WHERE presentation_id='q'")["state"])["status"] == "done"  # 别的卡不动
        d.close()
