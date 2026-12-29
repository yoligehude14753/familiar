# 冷启建库的落盘提交次数（RC6-F2 / P2）：
# 修复前 `DB.__init__` 用 `self.conn.executescript(SCHEMA)`（autocommit 下脚本里每条 CREATE TABLE / CREATE INDEX 各成一笔事务）
# + `_migrate()` 里几十条补列 / 建触发器 / 建索引同样每条一 submit + `_fts_enable_secure_delete` 的几条 INSERT，
# 冷启光建库就是 80–100 次独立 COMMIT（V-WIN4/logs/pam-core-run1.log：Windows NTFS + Defender 下每笔 515–2461 ms，STEP:db-init 独占 86 s）；
# 再加上 App 装配期二十来个模块各自 `ensure()` 和自己的一笔、`wire()` 两笔、`init()` 里各服务恢复步骤几十笔。
#
# 现在：建库 + 迁移合成一笔（db.DB._create_schema），App 装配（含 wire）一节、init 的恢复步骤一节各合成一笔
#       （db.ColdInit），整条冷启动链路上只剩 3 笔提交。
#
# 这里的三件事：①数真实提交笔数（不信自己数，两路独立证据：SQLite 自己的提交帧 + 连接上的 COMMIT 语句）；
# ②证明库结构跟修复前的可执行路径 100% 等价（把修复前那几行原样跑一遍当基准）；
# ③证明「整段一笔」的异常语义还是整体回滚。
from __future__ import annotations

import sqlite3
import struct
import sys
from contextlib import closing
from pathlib import Path

import pytest

from conftest import FakeLLM, close_app

from pam.app import App
from pam.store.db import DB, SCHEMA, SCHEMA_VERSION

# ---------------------------------------------------------------- 数提交：两路证据

_CONN_ONLY_PRAGMA = frozenset({  # 只改连接 / 日志模式、不写业务数据的 PRAGMA（不算写事务；journal_mode 只在开库时写一次库头，也不落 WAL 提交帧）
    "busy_timeout", "synchronous", "journal_mode", "journal_size_limit", "secure_delete", "query_only", "wal_autocheckpoint",
    "foreign_keys", "cache_size", "temp_store", "mmap_size", "read_uncommitted", "recursive_triggers",
    "trusted_schema", "defer_foreign_keys", "legacy_alter_table", "case_sensitive_like", "ignore_check_constraints",
    "threads", "analysis_limit", "short_column_names", "full_column_names", "count_changes", "reverse_unordered_selects",
})


def _is_write(stmt: str) -> bool:
    """这条语句会不会改库文件。注释行先剥掉（模块 DDL 里带注释，trace 给的是原文）。"""
    body = "\n".join(line for line in stmt.splitlines() if not line.strip().startswith("--")).strip()
    if not body:
        return False
    head = body.split(None, 1)[0].lower().rstrip(";")
    if head in {"select", "explain", "values"}:
        return False
    if head == "pragma":
        rest = body[6:].strip()
        if "=" not in rest:  # 不带赋值的 PRAGMA 是查询（PRAGMA user_version / table_info …）
            return False
        name = rest.split("=", 1)[0].split(None, 1)[0].strip().strip("'\"").lower().split(".")[-1]
        if name in _CONN_ONLY_PRAGMA:
            return False
    return True


class Commits:
    """冷启动期间真正落盘的写事务笔数。

    ① `explicit`：连接上真正执行的 COMMIT 语句（`write()` 和 _create_schema 的收尾）。
    ② `auto`：显式事务之外执行的写语句——autocommit 下每条就是一笔自动提交（修复前 executescript 与 _migrate 就是这个形态）。
    两路都统计，断言的是 `total`；`wal_frames` 再从库文件层面独立核一遍（见 _wal_commits）。"""

    def __init__(self, target_name: str = "pam.db") -> None:
        self.target_name = target_name
        self.explicit = 0
        self.auto = 0
        self.statements = 0
        self._in_tx: dict[int, bool] = {}
        self.by_db: dict[str, list[int]] = {}  # db_name -> [explicit, auto]
        self._real_connect = sqlite3.connect

    def install(self, monkeypatch) -> "Commits":
        counter = self
        real = self._real_connect

        def connect(*a, **k):
            path = a[0] if a else k.get("database")

            class Traced(sqlite3.Connection):  # 每条连接按连接号独立记事务态，避免外库 COMMIT 冲掉主库 ColdInit 的事务态
                def __init__(self, *args, **kw):
                    super().__init__(*args, **kw)
                    cid = id(self)
                    self.set_trace_callback(lambda s: counter.on_statement(path, s, cid))

            k.setdefault("factory", Traced)
            return real(*a, **k)

        monkeypatch.setattr(sqlite3, "connect", connect)
        return self

    def on_statement(self, path, sql: str, cid: int = 0) -> None:
        text = sql.strip()
        if not text:
            return
        db_name = Path(str(path)).name if path else ""
        is_target = not self.target_name or db_name == self.target_name
        if is_target:
            self.statements += 1
        bucket = self.by_db.setdefault(db_name, [0, 0])
        in_tx = self._in_tx.get(cid, False)
        head = text.split(None, 1)[0].lower().rstrip(";")
        if head == "begin":
            self._in_tx[cid] = True
        elif head in ("commit", "end"):
            if in_tx:
                self._in_tx[cid] = False
                bucket[0] += 1
                if is_target:
                    self.explicit += 1
        elif head == "rollback":
            self._in_tx[cid] = False
        elif not in_tx and _is_write(text):
            bucket[1] += 1
            if is_target:
                self.auto += 1

    def commits_for(self, db_name: str) -> int:
        ex, au = self.by_db.get(db_name, [0, 0])
        return ex + au

    @property
    def total(self) -> int:
        return self.explicit + self.auto


def _wal_commits(db_path: Path) -> tuple[int, int]:
    """库文件层面的独立证据：WAL 里每一帧 24 字节头 + 一页，帧头第 4–8 字节是「提交后库页数」，非 0 = 一次提交的收尾帧。
    数它 = 数真正落盘的写事务（跟上面那路统计无关，也对不上「语句数」：语句可能什么都没改，SQLite 不会提交）。"""
    wal = Path(str(db_path) + "-wal")
    if not wal.exists():
        return 0, 0
    raw = wal.read_bytes()
    if len(raw) < 32:
        return 0, 0
    page_size = struct.unpack(">I", raw[8:12])[0] or 4096
    if page_size == 1:  # 64 KiB 页编码成 1
        page_size = 65536
    commits = frames = 0
    off = 32
    while off + 24 <= len(raw):
        _pgno, dbsize = struct.unpack(">II", raw[off:off + 8])
        frames += 1
        commits += 1 if dbsize else 0
        off += 24 + page_size
    return commits, frames


def _cold_open(data_dir: Path) -> App:
    return App.open(data_dir, llm=FakeLLM())


def test_startup_preparation_leaves_sqlite_writer_free(tmp_path, monkeypatch):
    """创建模型客户端、读模块清单和加载恢复服务时，别的连接能立即拿到主库写锁。"""
    import pam.app as app_mod
    from pam import modules
    from pam.base import lifecycle

    data_dir = tmp_path / "pam"
    original_collect = lifecycle.collect
    original_registry = modules.load_registry
    seen = []

    def check_writer(stage):
        with closing(sqlite3.connect(data_dir / "pam.db", timeout=0)) as other:
            other.execute("BEGIN IMMEDIATE")
            other.rollback()
        seen.append(stage)

    def load_registry():
        check_writer("modules")
        return original_registry()

    def make_llm(cfg, *, sources, usage):
        check_writer("llm")
        # 配置校验也读清单，只观察此后装配阶段的调用。
        monkeypatch.setattr(modules, "load_registry", load_registry)
        return FakeLLM()

    def collect():
        check_writer("services")
        return original_collect()

    monkeypatch.setattr(app_mod, "LLMClient", make_llm)
    monkeypatch.setattr(lifecycle, "collect", collect)
    app = App.open(data_dir)
    try:
        assert seen == ["llm", "modules", "services"]
        assert not app.db.in_write() and not app.db.conn.in_transaction
    finally:
        close_app(app)


# ---------------------------------------------------------------- 1. 提交笔数

def test_cold_app_open_commits_at_most_three(tmp_path, monkeypatch):
    """冷建空库 + App.open() 全过程（建库 → 装配 → 各服务恢复）只允许 3 笔落盘提交（修复前本机 216 笔、Windows 实测 80–100 次 DDL COMMIT）。
    3 笔的归属：①建表 + 迁移 + user_version；②App 装配（二十来个模块的 ensure + wire）；③init 的恢复步骤。"""
    data_dir = tmp_path / "pam"
    counter = Commits().install(monkeypatch)
    app = _cold_open(data_dir)
    try:
        wal_commits, wal_frames = _wal_commits(data_dir / "pam.db")
        assert counter.total <= 3, (
            f"冷启落盘提交 {counter.total} 笔（显式 COMMIT {counter.explicit} + autocommit 写 {counter.auto}），"
            f"SQL 语句 {counter.statements} 条；上限 3 笔")
        assert counter.total >= 1
        assert wal_commits <= 3, f"WAL 里数到 {wal_commits} 次提交（{wal_frames} 帧），上限 3 次"
        assert wal_commits == counter.total, f"两路证据对不上：语句口径 {counter.total} 笔 / WAL 口径 {wal_commits} 笔"
        assert counter.commits_for("agent_sessions.db") <= 1, f"外库冷建落盘过多：{counter.commits_for('agent_sessions.db')}"
        # 建的是真库：表 / 索引 / 全文索引 / 版本号都在
        assert app.db.conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert len(app.db.table_defs()) > 100
        assert app.db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages_fts'")
    finally:
        close_app(app)


def test_second_open_is_not_a_cold_build(tmp_path, monkeypatch):
    """再开一次同样的库：语句还是那几条（幂等），提交笔数不会回升——冷启的地板价不随打开次数变。"""
    data_dir = tmp_path / "pam"
    first = _cold_open(data_dir)
    close_app(first)
    counter = Commits().install(monkeypatch)
    app = _cold_open(data_dir)
    try:
        assert counter.total <= 3, f"再开一次落盘提交 {counter.total} 笔（显式 {counter.explicit} + autocommit {counter.auto}）"
        assert counter.commits_for("agent_sessions.db") == 0, f"外库再开不应有写提交：{counter.commits_for('agent_sessions.db')}"
        assert app.db.conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert app.db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages'")
    finally:
        close_app(app)


# ---------------------------------------------------------------- 2. 库结构等价

def _legacy_create_schema(self: DB, found: int, upgrading: bool) -> list[str]:
    """修复前那几行的原样复刻（executescript 的隐式逐条提交 + 迁移里每条一 submit），当等价性基准用。"""
    if upgrading:
        self.conn.execute("DROP TABLE IF EXISTS observations")
    self.conn.executescript(SCHEMA)
    self._migrate()
    if upgrading:
        self._reset_observation_counts()
    history = self._fts_secure_delete_marks()
    if found != SCHEMA_VERSION:
        self.conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
    return history


def _schema_dump(db: DB) -> dict:
    """库结构的完整指纹：对象（表 / 索引 / 触发器 / 视图 / 虚表）的建法 + 每张表的列 + 每张表的索引与唯一约束。"""
    objects = [(r["type"], r["name"], r["tbl_name"], (r["sql"] or "").strip())
               for r in db.all("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name")]
    tables = [r["name"] for r in db.all("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    return {
        "objects": objects,
        "columns": {t: [(c["name"], c["type"], c["notnull"], c["dflt_value"], c["pk"]) for c in db.all(f'PRAGMA table_info("{t}")')]
                    for t in tables},
        "indexes": {t: sorted((i["name"], i["unique"], i["partial"]) for i in db.all(f'PRAGMA index_list("{t}")')) for t in tables},
        "foreign_keys": {t: sorted((f["table"], f["from"], f["to"]) for f in db.all(f'PRAGMA foreign_key_list("{t}")')) for t in tables},
        "user_version": db.conn.execute("PRAGMA user_version").fetchone()[0],
        "integrity": db.one("PRAGMA integrity_check")["integrity_check"],
        "fts_secure_delete": {name: db.one(f'SELECT v FROM "{name}_config" WHERE k=\'secure-delete\'')["v"]
                              for name in (r[0] for r in db.conn.execute(
                                  "SELECT name FROM sqlite_master WHERE type='table' AND sql LIKE 'CREATE VIRTUAL TABLE%USING fts5(%'"))},
    }


def _row_counts(db: DB) -> dict:
    tables = [r["name"] for r in db.all("SELECT name FROM sqlite_master WHERE type='table' AND sql NOT LIKE 'CREATE VIRTUAL TABLE%' ORDER BY name")]
    return {t: db.one(f'SELECT COUNT(*) AS n FROM "{t}"')["n"] for t in tables}


def test_cold_build_schema_equals_legacy_executescript(tmp_path, monkeypatch):
    """同一个空库：修复前的 executescript 路径 vs 现在的一笔事务路径，库结构逐项 100% 相同（表 / 索引 / 触发器 / 虚表 / 列 / 外键 / 版本号 / FTS secure-delete / 完整性检查）。"""
    new = DB(tmp_path / "new.db")
    try:
        with monkeypatch.context() as m:
            m.setattr(DB, "_create_schema", _legacy_create_schema)
            legacy = DB(tmp_path / "legacy.db")
            try:
                assert _schema_dump(new) == _schema_dump(legacy)
                assert _row_counts(new) == _row_counts(legacy)
            finally:
                legacy.close()
    finally:
        new.close()


def test_cold_app_open_schema_equals_legacy_executescript(tmp_path, monkeypatch):
    """整条冷启动也一样等价：两个空数据目录，一个走修复前的建库路径、一个走现在的一笔，跑完 App.open 后库结构与各表行数完全一致
    （各模块 ensure 建的表、触发器、索引都在；行数一致说明恢复 / 种子步骤一笔提交的语义没变）。"""
    new_dir, legacy_dir = tmp_path / "new", tmp_path / "legacy"
    new_app = _cold_open(new_dir)
    try:
        with monkeypatch.context() as m:
            m.setattr(DB, "_create_schema", _legacy_create_schema)
            legacy_app = _cold_open(legacy_dir)
            try:
                assert _schema_dump(new_app.db) == _schema_dump(legacy_app.db)
                assert _row_counts(new_app.db) == _row_counts(legacy_app.db)
            finally:
                close_app(legacy_app)
    finally:
        close_app(new_app)


# ---------------------------------------------------------------- 3. 异常语义：整体回滚

def test_cold_init_rolls_back_as_one(tmp_path):
    """整段一笔的异常语义：块里写的东西一条都不留（不是提交到一半），之后库照常可用。"""
    db = DB(tmp_path / "pam.db")
    try:
        with pytest.raises(RuntimeError):
            with db.cold_init():
                db.conn.execute("CREATE TABLE cold_init_should_vanish(id INTEGER)")
                db.kv_set("cold.init.probe", "1")
                raise RuntimeError("装配到一半失败")
        assert db.one("SELECT 1 FROM sqlite_master WHERE name='cold_init_should_vanish'") is None
        assert db.kv_get("cold.init.probe") is None
        assert not db.conn.in_transaction
        db.kv_set("cold.init.alive", "1")  # 回滚之后写事务照常
        assert db.kv_get("cold.init.alive") == "1"
    finally:
        db.close()


def test_cold_init_rollback_on_app_assembly_failure(tmp_path, monkeypatch):
    """App 装配到一半抛错：整笔回滚（库里不留半截表），异常照旧抛给调用方，App 不会带着半初始化状态返回。"""
    import pam.store.ledger as ledger_mod

    def boom(self, app, db):
        raise RuntimeError("ledger 装配失败")

    data_dir = tmp_path / "pam"
    monkeypatch.setattr(ledger_mod.Ledger, "__init__", boom)
    with pytest.raises(RuntimeError):
        App.open(data_dir, llm=FakeLLM())
    bare = DB(tmp_path / "bare.db")  # 只有「库自己那一笔」建的表
    try:
        only_schema = {r["name"] for r in bare.all("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        bare.close()
    db = DB(data_dir / "pam.db")
    try:  # 建表那一笔（库自己的）还在，装配那一笔（各模块 ensure 建的表）整体没落下
        assert db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages'")
        assert {r["name"] for r in db.all("SELECT name FROM sqlite_master WHERE type='table'")} == only_schema
        assert db.one("SELECT COUNT(*) AS n FROM messages")["n"] == 0
    finally:
        db.close()


def test_cold_init_rolls_back_after_wiring(tmp_path, monkeypatch):
    """在实际建表之后失败，不能留下已装好的部分模块。"""
    import pam.app as app_mod

    wire = app_mod.wire
    table = "SELECT 1 FROM sqlite_master WHERE type='table' AND name='history_projects'"

    def fail_after_wire(app):
        wire(app)
        assert app.db.in_write() and app.db.one(table)
        raise RuntimeError("wire failed")

    monkeypatch.setattr(app_mod, "wire", fail_after_wire)
    data_dir = tmp_path / "pam"
    with pytest.raises(RuntimeError, match="wire failed"):
        _cold_open(data_dir)
    with closing(sqlite3.connect(data_dir / "pam.db")) as db:
        assert db.execute(table).fetchone() is None


# ---------------------------------------------------------------- 4. WAL 自动检查点的交接

def test_wal_autocheckpoint_restored_after_cold_init(tmp_path):
    """冷初始化期间关掉自动检查点；裸库用完恢复默认（1000 页），服务模式由 delegate_checkpoints() 交检查点循环接管（0）。"""
    db = DB(tmp_path / "pam.db")
    try:
        assert db.conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 1000
        with db.cold_init():
            assert db.conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 0
        assert db.conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 1000
        db.delegate_checkpoints()
        assert db.conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 0
        with db.cold_init():  # 交接之后再用冷初始化：不会把阈值调回默认（检查点循环已经接管）
            assert db.conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 0
        assert db.conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 0
    finally:
        db.close()


def test_cold_init_is_reentrant_single_commit(tmp_path, monkeypatch):
    """嵌套（App 里 init 套在装配那一笔之上）只提交一次：内层退出不提交，外层退出才提交。"""
    counter = Commits().install(monkeypatch)
    db = DB(tmp_path / "pam.db")
    try:
        base = counter.explicit
        with db.cold_init():
            with db.cold_init():
                db.kv_set("cold.nested", "1")
            assert counter.explicit == base, "内层退出就提交了"
        assert counter.explicit == base + 1
        assert db.kv_get("cold.nested") == "1"
    finally:
        db.close()


@pytest.mark.parametrize("caught", [False, True])
def test_nested_cold_failure_rolls_back_owner(tmp_path, caught):
    with closing(DB(tmp_path / "pam.db")) as db:
        callbacks = []
        try:
            with db.cold_init() as outer:
                db.kv_set("outer", "1")
                db.after_commit(lambda: callbacks.append(1))
                try:
                    with db.cold_init():
                        db.kv_set("inner", "2")
                        raise ValueError("inner failed")
                except ValueError:
                    assert db._cold is outer and db._cold_depth == 1
                    if not caught:
                        raise
        except ValueError as exc:
            assert not caught and str(exc) == "inner failed"
        assert outer._cm is None and db._cold is None and db._cold_depth == 0
        assert not db.conn.in_transaction and not callbacks
        assert db.conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 1000
        assert db.kv_get("outer") is None and db.kv_get("inner") is None
        db.kv_set("next", "ok")
        assert db.kv_get("next") == "ok"


@pytest.mark.parametrize("phase", ["recover", "init"])
def test_failed_recovery_releases_both_databases(tmp_path, monkeypatch, phase):
    from pam.base import lifecycle
    from pam.datalife import data_controls

    opened = []
    recover = data_controls.recover_interrupted

    def observe(app):
        opened.append(app)
        if phase == "recover":
            raise RuntimeError("interrupted")
        return recover(app)

    monkeypatch.setattr(data_controls, "recover_interrupted", observe)
    (tmp_path / "workspace").mkdir()
    (tmp_path / "workspace" / "memory").touch()
    with pytest.raises(RuntimeError if phase == "recover" else lifecycle.StartFailed,
                       match="interrupted" if phase == "recover" else "workspace.init"):
        App.open(tmp_path, llm=FakeLLM(), recover=True)
    app, = opened
    assert app not in lifecycle._registry
    assert app.db._close_done and app.agent_db.conn is None and app.diary.store._closed
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        app.db.conn.execute("SELECT 1")


if __name__ == "__main__":  # 直接跑这个文件也能看数（pytest 下是上面的用例）
    sys.exit(pytest.main([__file__, "-q"]))
