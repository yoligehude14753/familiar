# 数据层审查第二轮（claude/fix-data-review-2）：审查报告「没做」的几项根治的回归。
#   1. 全文索引（FTS5）里被删行的词项：遗忘后旧段里的词项要真的消失（只靠增量 merge 不够：每层不到 usermerge 个段它就不合），
#      大库一次合不完就在后台接着合、带持久检查点，重启后接着做，不靠延长同步耗时；
#   2. 记忆索引的陈旧行：遗忘当下就在同一个钩子里把命中的索引行删掉（索引里存的是整段原文），不等 reindex；reindex 没跑完 / 进程重启，靠持久标记重放；
#   3. loop.last_told / loop.held / loop.handoff_projects、studying.topics / studying.leads_dismissed 两处带文本的键值由属主钩子清；first_screen.* 是旧路遗留的死键，打开库时删；
#   4. 按单条消息删时 remote_calls / pending_remote_calls 的 result_json 清掉（行留着：rc_id 是幂等去重的依据）；
#   5. write() 嵌套没有 SAVEPOINT：读代码判断没有实际半写（见 test_no_swallowed_failure_inside_a_write_block），不加。
# 跑：走 ops/release/tools/remote_test.sh（本机别跑 pytest）
from __future__ import annotations

import ast
import json
import random
import threading
import time
from pathlib import Path

from test_forget_run import CANARY, _insert, _left

from pam.mem import forget_run
from pam.store import tables as T
from pam.store.db import DB


def _thread(fn):
    """裸库（没有 App）里模拟上层登记的起线程函数。"""
    t = threading.Thread(target=fn, daemon=True)
    t.start()
    return t

CAN = "钂钃钄钅钆"  # 生僻字：三字组词项（9 字节一个）在库文件里不会和别的词撞
GRAMS = [CAN[i:i + 3].encode() for i in range(len(CAN) - 2)]
PENDING_FTS = "storage.fts_scrub_pending"
PENDING_REINDEX = "memory.reindex_pending"


def _terms_on_disk(db: DB, table: str = "memory_fts") -> bool:
    """这张全文索引的段（{table}_data 的块）里还有没有 CAN 的三字组词项。"""
    return any(g in (r["block"] or b"") for r in db.all(f"SELECT block FROM {table}_data") for g in GRAMS)


def _many_segments(db: DB, doomed_ref: str) -> None:
    """分很多个事务写进去（每个事务一个新段），再删掉含 CAN 的那一行：和线上长期增量写入后的索引同形。"""
    rnd = random.Random(1)
    letters = "abcdefghijklmnopqrstuvwxyz"
    for i in range(40):
        with db.write() as c:
            for j in range(30):
                c.execute("INSERT INTO memory_fts(ref,kind,text) VALUES(?,?,?)",
                          (f"r{i}_{j}", "item", " ".join("".join(rnd.choice(letters) for _ in range(6)) for _ in range(20))))
            if i == 7:
                c.execute("INSERT INTO memory_fts(ref,kind,text) VALUES(?,?,?)", (doomed_ref, "item", f"私密 {CAN} 结尾"))
    assert _terms_on_disk(db)
    with db.write() as c:
        c.execute("DELETE FROM memory_fts WHERE ref=?", (doomed_ref,))


# ---------- 1. 全文索引词项 ----------
def test_fts_terms_of_deleted_rows_are_gone_after_scrub(app):
    """memory_fts 开了 secure-delete（FTS 维护契约）：删行当下词项就从旧段里清掉，不靠清盘重建；清盘照常跑也不出错。"""
    _many_segments(app.db, "doomed")
    assert not _terms_on_disk(app.db), "删行当下词项就该清掉"
    app.db.scrub(fts_budget_s=5.0)
    app.db.fts_settle(60)
    assert not _terms_on_disk(app.db)


def test_fts_scrub_that_runs_out_of_budget_continues_in_background(app):
    """同步预算用完没合完：留下持久标记，后台接着合到结束再清标记；不阻塞调用方。"""
    _many_segments(app.db, "doomed2")
    t0 = time.monotonic()
    app.db.scrub(fts_budget_s=1e-9)  # 预算当场用完
    assert time.monotonic() - t0 < 2
    assert app.db.kv_get(PENDING_FTS), "没合完要留持久标记"
    assert app.db.fts_settle(60)
    assert not _terms_on_disk(app.db)
    assert app.db.kv_get(PENDING_FTS) is None


def test_fts_scrub_replays_after_restart_from_the_persistent_marker(tmp_path):
    """进程在后台合并中途退出：标记还在，下次打开库自动接着合（索引里的合并进度本身是持久的），合完清标记。"""
    path = tmp_path / "pam.db"
    d = DB(path)
    _many_segments(d, "doomed3")
    d.kv_set(PENDING_FTS, "1")
    d.close()
    d2 = DB(path)
    try:
        assert not d2.fts_settle(0.2)  # 没有上层登记起线程函数：不自己起线程，欠账留在标记里
        assert d2.kv_get(PENDING_FTS) == "1"
        d2.set_thread_starter(_thread)  # 登记之后看到标记，当场接着合
        assert d2.fts_settle(60)
        assert not _terms_on_disk(d2)
        assert d2.kv_get(PENDING_FTS) is None
        raw = b"".join(f.read_bytes() for f in (path, path.with_name(path.name + "-wal")) if f.exists())
        assert not any(g in raw for g in GRAMS)
    finally:
        d2.close()


def test_forget_run_leaves_no_fts_terms_of_forgotten_text(app):
    """端到端：忘掉一个说法之后，记忆索引里命中的行（条目 / 结论 / 文件分块）连内容带词项都没了，别的行还在。"""
    _many_segments(app.db, "padding")
    with app.db.write() as c:
        c.execute("INSERT INTO memory_fts(ref,kind,text) VALUES('it_forget','item',?)", (f"关于{CAN}的条目",))
        c.execute("INSERT INTO memory_fts(ref,kind,text) VALUES('cl_forget','claim',?)", (f"他说过{CAN}",))
        c.execute("INSERT INTO memory_fts(ref,kind,text) VALUES('memory/2026-11-18.md#0','diary',?)", (f"今天提到{CAN}这件事",))
        c.execute("INSERT INTO memory_fts(ref,kind,text) VALUES('it_other','item','完全无关的另一条')")
    assert _insert(app.db, "memory_items", item_id="it_other", text="完全无关的另一条", consolidated=0)  # 源还在的索引行不动（源没了的才算陈旧行）
    reports = forget_run.run(app, forget_run.make_scope(app, app.forget._terms([CAN])))
    assert not forget_run.failed(reports), forget_run.failed(reports)
    assert app.db.fts_settle(60)
    assert not app.db.all("SELECT ref FROM memory_fts WHERE text LIKE ?", (f"%{CAN}%",))
    assert app.db.one("SELECT 1 AS x FROM memory_fts WHERE ref='it_other'")
    assert not _terms_on_disk(app.db)


# ---------- 2. 记忆索引不靠 reindex 的及时性 ----------
def test_forget_removes_stale_index_rows_before_any_reindex_and_marks_replay(app):
    """遗忘只改了源（条目 / 文件），索引里还留着整段原文，要等 reindex（M41 之后是后台重活，重启不重放）才消失：
    原来这段窗口里搜得到、库文件里也读得到。现在钩子在遗忘当下就把命中的索引行删掉，并留下持久标记，reindex 没做完 / 重启后补做。"""
    with app.db.write() as c:
        c.execute("INSERT INTO memory_fts(ref,kind,text) VALUES('it_forget2','item',?)", (f"条目里的{CAN}",))
        c.execute("INSERT INTO memory_fts(ref,kind,text) VALUES('MEMORY.md#0','file',?)", (f"长期记忆里的{CAN}",))
    app.db.kv_del(PENDING_REINDEX)
    forget_run.run(app, forget_run.make_scope(app, app.forget._terms([CAN])))
    assert not app.db.all("SELECT ref FROM memory_fts WHERE text LIKE ?", (f"%{CAN}%",))
    assert app.db.kv_get(PENDING_REINDEX), "遗忘留下待重建标记"


def test_pending_reindex_marker_is_replayed_at_startup_and_cleared(app):
    """标记在 = 上一次遗忘之后索引没重建完：启动时重建，成功后清标记；清之前标记没变过才清（重建中途又来一次遗忘，标记要留着）。"""
    with app.db.write() as c:
        c.execute("INSERT INTO memory_fts(ref,kind,text) VALUES('it_stale','item',?)", (f"过期条目{CAN}",))
    app.db.kv_set(PENDING_REINDEX, "t1")
    app.init()
    assert not app.db.all("SELECT ref FROM memory_fts WHERE ref='it_stale'")
    assert app.db.kv_get(PENDING_REINDEX) is None

    app.db.kv_set(PENDING_REINDEX, "t2")
    real = app.memory.db.kv_get

    def racing(key, default=None):
        v = real(key, default)
        if key == PENDING_REINDEX and v == "t2":
            app.db.kv_set(PENDING_REINDEX, "t3")  # 重建读到标记之后、清标记之前又来了一次遗忘
        return v
    app.memory.db.kv_get = racing
    try:
        app.memory.reindex()
    finally:
        app.memory.db.kv_get = real
    assert app.db.kv_get(PENDING_REINDEX) == "t3"


# ---------- 3. 带文本的键值 ----------
def test_loop_and_studying_kv_text_is_forgotten_by_owner_hooks(app):
    db = app.db
    db.kv_set("loop.last_told:g1", json.dumps({"at": 12.0, "text": f"我提到过{CAN}的进展"}, ensure_ascii=False))
    db.kv_set("loop.last_told:g2", json.dumps({"at": 13.0, "text": "别的目标的进展"}, ensure_ascii=False))
    db.kv_set("loop.held", json.dumps([{"goal_id": "g1", "text": f"先存着的{CAN}", "due": 1.0}, {"goal_id": "g2", "text": "无关", "due": 2.0}], ensure_ascii=False))
    db.kv_set("loop.handoff_projects", json.dumps({"n1": {"at": 1.0, "text": f"项目里的{CAN}", "mid": "m1"}, "n2": {"at": 2.0, "text": "别的项目", "mid": "m2"}}, ensure_ascii=False))
    db.kv_set("studying.topics", json.dumps({"sig": "s", "topics": [{"term": "无关主题", "units": ["x"], "why": f"因为{CAN}"}]}, ensure_ascii=False))
    db.kv_set("studying.leads_dismissed", json.dumps([f"含{CAN}的线索", "别的线索"], ensure_ascii=False))
    reports = forget_run.run(app, forget_run.make_scope(app, app.forget._terms([CAN])))
    assert not forget_run.failed(reports), forget_run.failed(reports)
    assert "kv" not in _left(db, CAN), db.all("SELECT key FROM kv WHERE value LIKE ?", (f"%{CAN}%",))
    told = json.loads(db.kv_get("loop.last_told:g1"))
    assert told["at"] == 12.0 and told["text"] == "", "去重和「上次什么时候说的」靠 at，只清文本"
    assert json.loads(db.kv_get("loop.last_told:g2"))["text"] == "别的目标的进展"
    assert [m["goal_id"] for m in json.loads(db.kv_get("loop.held"))] == ["g2"]
    assert list(json.loads(db.kv_get("loop.handoff_projects"))) == ["n2"]
    assert db.kv_get("studying.topics") is None  # 缓存：输入没变才复用，丢了下次重算
    assert json.loads(db.kv_get("studying.leads_dismissed")) == ["别的线索"]


def test_kv_prefixes_with_text_declare_a_forget_hook():
    """登记表里值带原文的前缀都要有遗忘钩子（loop. / studying.）；旧路遗留的 first_screen.* 不再登记、打开库时删。"""
    for prefix in ("loop.", "studying."):
        kp = T.KV[prefix]
        assert kp.holds_text and kp.hook, prefix
    assert "first_screen." not in T.KV


def test_dead_first_screen_keys_are_dropped_when_the_db_opens(tmp_path):
    path = tmp_path / "pam.db"
    d = DB(path)
    d.kv_set("first_screen.issued", json.dumps([{"id": "x", "text": f"示例{CAN}"}], ensure_ascii=False))
    d.kv_set("first_screen.refined", json.dumps({"fp": "f", "starters": [f"{CAN}"]}, ensure_ascii=False))
    d.close()
    d2 = DB(path)
    try:
        assert not d2.all("SELECT key FROM kv WHERE key LIKE 'first_screen.%'")
    finally:
        d2.close()


# ---------- 4. 按单条消息删 ----------
def test_deleting_a_message_blanks_remote_call_results(app):
    db = app.db
    assert _insert(db, "remote_calls", rc_id="rcm1", result_message_id="m_del", result_json=f'{{"r":"{CANARY}"}}')
    assert _insert(db, "remote_calls", rc_id="rcm2", result_message_id="m_keep", result_json='{"r":"别的"}')
    assert _insert(db, "pending_remote_calls", rc_id="prc1", result_message_id="m_del", args=f'{{"a":"{CANARY}"}}', result_json=f'{{"r":"{CANARY}"}}')
    assert _insert(db, "pending_remote_calls", rc_id="prc2", result_message_id="m_keep", args='{"a":"别的"}', result_json='{"r":"别的"}')
    reports = forget_run.run(app, forget_run.ForgetScope(messages=("m_del",)))
    assert not forget_run.failed(reports), forget_run.failed(reports)
    assert not {"remote_calls", "pending_remote_calls"} & set(_left(db, CANARY))
    assert db.one("SELECT COUNT(*) AS n FROM remote_calls")["n"] == 2  # 行留着：rc_id 是幂等去重的依据，删了会把调用再做一遍
    assert db.one("SELECT COUNT(*) AS n FROM pending_remote_calls")["n"] == 2
    assert "别的" in db.one("SELECT result_json FROM remote_calls WHERE rc_id='rcm2'")["result_json"]
    assert "别的" in db.one("SELECT result_json FROM pending_remote_calls WHERE rc_id='prc2'")["result_json"]


# ---------- 5. write() 嵌套 ----------
def test_no_swallowed_failure_inside_a_write_block():
    """write() 嵌套时并进外层事务、没有 SAVEPOINT：内层多条写入抛错被吞掉，已写的部分会随外层提交。
    读全部源码核对：没有任何「在 write 块里、吞掉异常、继续往下走并提交」的写法（属主函数 c= 合并的路径都是异常原样冒到最外层、整体回滚；
    吞异常的几处——events.emit / phone_tasks / work_graph.sweep / people_graph.recount / hybrid push——要么在最外层、要么只有单条语句，语句本身是原子的）。
    所以不加 SAVEPOINT；这条用例守着这个前提，将来出现这种写法就要改 write() 或改调用方。"""
    def is_write(n):
        return isinstance(n, ast.With) and any(isinstance(i.context_expr, ast.Call) and isinstance(i.context_expr.func, ast.Attribute)
                                               and i.context_expr.func.attr in ("write", "_w") for i in n.items)

    def reraises(h):
        return any(isinstance(n, ast.Raise) for n in ast.walk(h))

    def does_db_work(body):
        return any(is_write(n) or (isinstance(n, ast.Call) and (any(k.arg in ("c", "cx") for k in n.keywords)
                                                                 or (isinstance(n.func, ast.Attribute) and n.func.attr in ("execute", "executemany"))))
                   for n in ast.walk(ast.Module(body, [])))
    bad = []
    root = Path(__file__).resolve().parents[1] / "src" / "pam"
    for p in root.rglob("*.py"):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for w in ast.walk(tree):
            if is_write(w):
                for tr in ast.walk(w):
                    if isinstance(tr, ast.Try) and tr is not w and does_db_work(tr.body) and tr.handlers and not all(reraises(h) for h in tr.handlers):
                        bad.append(f"{p.relative_to(root)}:{tr.lineno}")
    assert not bad, f"write 块里吞掉了写入异常（已写部分会随外层提交）：{bad}"


def test_app_registers_the_fts_merge_thread_in_the_job_ledger(app, monkeypatch):
    """后台合并线程走 jobs.bg 的登记线程（db 最底层只收一个起线程函数）：起线程时账里看得到 fts_scrub 这一类。"""
    seen = []
    orig = app.job_manager.bg.start_thread

    def spy(fn, *a, **k):
        seen.append(k.get("kind"))
        return orig(fn, *a, **k)

    monkeypatch.setattr(app.job_manager.bg, "start_thread", spy)
    app.db.fts_owe()
    assert app.db.fts_settle(60)
    assert seen == ["fts_scrub"]
    src = Path(__file__).resolve().parents[1] / "src/pam/store/db.py"
    assert "threading.Thread(" not in src.read_text(encoding="utf-8")  # 起线程只经上层传进来的函数
