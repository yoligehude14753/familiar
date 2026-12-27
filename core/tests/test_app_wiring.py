import ast
import inspect
import json
import sqlite3
from pathlib import Path

import pytest

from conftest import FakeLLM

from pam.mem import history_loop
from pam.conf import familiar_env
from pam.mesh import self_relay
from pam.app import App
from pam.conf.config import load_config

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = Path(__file__).parent / "data" / "tool_registry.json"


def _init_body() -> list[ast.stmt]:
    tree = ast.parse(Path(inspect.getsourcefile(App)).read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "App")
    return next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "__init__").body


def _self_targets(t: ast.expr) -> bool:
    if isinstance(t, ast.Tuple):
        return all(_self_targets(e) for e in t.elts)
    return isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "self"


def test_init_only_constructs():
    bad = []
    for st in _init_body():
        ok = (isinstance(st, ast.Assign) and all(_self_targets(t) for t in st.targets)) or isinstance(st, (ast.Import, ast.ImportFrom))
        ok = ok or (isinstance(st, ast.Expr) and isinstance(st.value, ast.Constant))
        ok = ok or (isinstance(st, ast.Expr) and ast.unparse(st.value) == "wire(self)")
        if not ok:
            bad.append(f"{st.lineno}: {ast.unparse(st)[:80]}")
    assert not bad, bad
    assert sum(ast.unparse(s) == "wire(self)" for s in _init_body()) == 1


def test_construct_does_not_seed_or_migrate(tmp_path):
    cfg = load_config(tmp_path / "pam")
    cfg.relay_auto = False
    app = App(cfg, llm=FakeLLM())
    try:
        assert not familiar_env.path(cfg.data_dir).exists()
        assert app.db.kv_get(history_loop.RECALL_KV) is None
    finally:
        app.db.close()
    app = App(cfg, llm=FakeLLM())
    app.init()
    try:
        assert familiar_env.path(cfg.data_dir).exists()
    finally:
        app.db.close()


def test_annual_report_does_not_install_an_automatic_chat_invitation(app, monkeypatch):
    import importlib.util

    assert importlib.util.find_spec("pam.annual_report.proactive") is None
    before = app.db.one("SELECT COUNT(*) AS n FROM proactive_exits WHERE origin LIKE 'annual_report:%'")["n"]
    app.bus.emit("devices.updated", {"change": "connected"})
    app.bus.emit("agents.session_ended", {})
    after = app.db.one("SELECT COUNT(*) AS n FROM proactive_exits WHERE origin LIKE 'annual_report:%'")["n"]
    assert after == before


def test_roster_follows_self_relay_state(app):
    app.cfg.internet_url = ""
    assert not [r for r in app.auth.roster() if r["kind"] == "relay"]
    app.db.kv_set(self_relay.KV_URL, "https://relay.example")
    app.self_relay.token_file.parent.mkdir(parents=True, exist_ok=True)
    app.self_relay.token_file.write_text("t", encoding="utf-8")
    app.self_relay.adopt()
    assert [r["url"] for r in app.auth.roster() if r["kind"] == "relay"] == [f"https://relay.example/h/{app.keys.host_id}"]


async def test_init_adopts_stored_relay_before_roster(app):
    app.cfg.relay_url = ""
    app.db.kv_set(self_relay.KV_URL, "https://relay.example")
    app.self_relay.token_file.parent.mkdir(parents=True, exist_ok=True)
    app.self_relay.token_file.write_text("t", encoding="utf-8")
    other = App(app.cfg, llm=app.llm)
    try:
        other.init()
        assert any(r["kind"] == "relay" for r in other.auth.roster())
    finally:
        await other.close()


def _makes_app(value: ast.expr) -> bool:
    """这个表达式里有 App(...) / App.open(...) / make_app(...)：直接调用，或列表推导、元组里装着。"""
    return any(isinstance(c, ast.Call) and ast.unparse(c.func) in ("App", "App.open", "make_app") for c in ast.walk(value))


def test_close_is_a_coroutine_and_every_call_awaits():
    assert inspect.iscoroutinefunction(App.close)
    names_of_app = {"app", "app2", "a2", "a3", "other"}
    bad = []
    for base in ("core/tests", "core/scripts", "e2e", "ops"):
        for p in (ROOT / base).rglob("*.py"):
            src = p.read_text(encoding="utf-8", errors="ignore")
            if "close()" not in src:
                continue
            try:
                tree = ast.parse(src)
            except SyntaxError:
                continue
            made = set(names_of_app)
            # 名字怎么算「app」：直接 App(...) 赋值的；以及装着 App 的列表推导 / for 循环里绑出来的（`others = [App(..), App(..)]` → `for o in others`）。
            # 后一种以前漏了，test_approval_race 的 `o.close()`（没 await）就是这么混过去的。
            for _ in range(3):  # 到不动点：链式绑出来的名字也要跟上
                for n in ast.walk(tree):
                    if isinstance(n, ast.Assign) and _makes_app(n.value):
                        made |= {t.id for t in n.targets if isinstance(t, ast.Name)}
                    elif isinstance(n, (ast.For, ast.comprehension)) and isinstance(n.iter, ast.Name) and n.iter.id in made:
                        made |= {t.id for t in ast.walk(n.target) if isinstance(t, ast.Name)}
            awaited = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Await)}
            for n in ast.walk(tree):  # 交给事件循环跑到结束的也算等过：loop.run_until_complete(coro) / asyncio.run(coro)
                if isinstance(n, ast.Call) and (ast.unparse(n.func) == "asyncio.run" or ast.unparse(n.func).endswith("run_until_complete")):
                    awaited |= {id(a) for a in n.args}
            for n in ast.walk(tree):
                if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "close" and not n.args
                        and isinstance(n.func.value, ast.Name) and n.func.value.id in made and id(n) not in awaited):
                    bad.append(f"{p.relative_to(ROOT)}:{n.lineno}")
    assert not bad, bad


def test_no_module_level_asyncio_mark_over_sync_tests():
    """模块级 pytestmark = pytest.mark.asyncio 会给同文件里的同步用例也打上标记：pytest-asyncio 只发一条 PytestWarning
    就让它照常同步跑（断言照样执行，不是空跑），但这行标记本身是错的——auto 模式下 async 用例自己就有标记。
    要的是「别再有这种标记」，不是把警告压掉：一次性把四个文件的模块级标记删了，这里守住不再长回来。"""
    bad = []
    for p in (ROOT / "core/tests").rglob("*.py"):
        try:
            tree = ast.parse(p.read_text(encoding="utf-8", errors="ignore"))
        except SyntaxError:
            continue
        mark = [n for n in tree.body if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in n.targets)]
        if not any("asyncio" in ast.unparse(n.value) for n in mark):
            continue
        sync_tests = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name.startswith("test_") and n.col_offset == 0]
        bad += [f"{p.relative_to(ROOT)}:{n.lineno}（{n.name}）" for n in sync_tests]
    assert not bad, bad


def test_tool_registry_unchanged(app):
    got = {"order": list(app.tools._tools), "aliases": sorted([k, *v] for k, v in app.tools.aliases().items())}
    assert got == json.loads(GOLDEN.read_text(encoding="utf-8"))


SCHEMA_ROWS = {"session_log_control"}  # 建表脚本自带的单行开关，缺了会话变更记录会悄悄停掉
MIGRATION_MARKER_KEYS = ("migration.single_content.v1", "tasks.continuations.v1", "tasks.automation_migration.v1",
                         "media_results.error_done_requeued")  # 一次性迁移的「已处理」标记：空库上也要写，不是用户数据


def _user_rows(db) -> dict[str, int]:
    names = [r["name"] for r in db.all("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND sql NOT LIKE 'CREATE VIRTUAL%'")]
    shadows = tuple(r["name"] for r in db.all("SELECT name FROM sqlite_master WHERE sql LIKE 'CREATE VIRTUAL%'"))
    out = {n: db.one(f'SELECT COUNT(*) AS n FROM "{n}"')["n"] for n in names if not n.startswith(shadows)}
    placeholders = ",".join("?" * len(MIGRATION_MARKER_KEYS))
    out["kv"] = db.one(f"SELECT COUNT(*) AS n FROM kv WHERE key NOT IN ({placeholders})", MIGRATION_MARKER_KEYS)["n"]
    return {n: c for n, c in out.items() if c and n not in SCHEMA_ROWS}


def test_construct_writes_no_user_rows_on_a_fresh_dir(tmp_path):
    cfg = load_config(tmp_path / "pam")
    cfg.relay_auto = False
    app = App(cfg, llm=FakeLLM())
    try:
        assert _user_rows(app.db) == {}
    finally:
        app.db.close()


def test_construct_writes_no_rows_on_an_initialised_dir(tmp_path, monkeypatch):
    cfg = load_config(tmp_path / "pam")
    cfg.relay_auto = False
    first = App(cfg, llm=FakeLLM())
    first.init()
    with first.db.write() as c:
        c.execute("INSERT INTO session_local_owner(session_id,epoch,lease_until) VALUES('s',1,0)")
    first.db.close()
    made = []
    assert _row_writes(monkeypatch, lambda: made.append(App(cfg, llm=FakeLLM()))) == 0
    made[0].db.close()


def _row_writes(monkeypatch, build) -> int:
    conns = []
    real = sqlite3.connect

    def spy(*a, **kw):
        c = real(*a, **kw)
        conns.append(c)
        return c

    monkeypatch.setattr(sqlite3, "connect", spy)
    build()
    total = 0
    for c in conns:
        try:
            total += c.total_changes
        except sqlite3.ProgrammingError:  # 库文件切换迁移会先关再开连接；关闭后的连接读不到计数
            continue
    return total


def _blocks() -> tuple[list[list[ast.stmt]], dict[str, int]]:
    blocks, cur, at = [], [], {}
    for st in _init_body():
        cur.append(st)
        if isinstance(st, ast.Assign) and not (isinstance(st.targets[0], ast.Tuple)):
            t = st.targets[0]
            at[t.attr] = len(blocks)
            blocks.append(cur)
            cur = []
    if cur:
        blocks.append(cur)
    return blocks, at


def _swapped_app(a: str, b: str) -> type:
    blocks, at = _blocks()
    i, j = at[a], at[b]
    blocks[i], blocks[j] = blocks[j], blocks[i]
    tree = ast.parse(Path(inspect.getsourcefile(App)).read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "App")
    init = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "__init__")
    init.body = [st for blk in blocks for st in blk]
    mod = ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), init], type_ignores=[])
    ast.fix_missing_locations(mod)
    import pam.app as app_mod

    ns = dict(vars(app_mod))
    exec(compile(mod, "<swapped>", "exec"), ns)
    return type("SwappedApp", (App,), {"__init__": ns["__init__"]})


PAIRS = [("presentations", "reactions"), ("search", "uploads"), ("quiet_moment", "diary"), ("coldstart", "goals_bookkeeping"), ("briefs", "artifacts")]


@pytest.mark.parametrize("a,b", PAIRS)
async def test_independent_members_build_in_either_order(tmp_path, monkeypatch, a, b):
    cfg = load_config(tmp_path / "pam")
    cfg.relay_auto = False
    cfg.include_machine_status = False
    order: list[str] = []
    real = App._mk
    monkeypatch.setattr(App, "_mk", lambda self, cls, **kw: (order.append(cls.__name__), real(self, cls, **kw))[1])
    app = _swapped_app(a, b)(cfg, llm=FakeLLM())
    names = {n: type(getattr(app, n)).__name__ for n in (a, b)}
    assert order.index(names[b]) < order.index(names[a])
    try:
        app.init()
        golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
        assert list(app.tools._tools) == golden["order"]
        assert app.auth.roster() and app.tasks.tz is not None
        assert app.db.kv_get("core.epoch")
        assert app.job_manager.gate is not None and app.proactive_work is not None
    finally:
        await app.close()
