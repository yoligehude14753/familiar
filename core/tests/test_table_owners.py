# 表与键值的属主登记（core/src/pam/store/tables.py）+ 扫描脚本（core/scripts/table_owners.py）+ 基线（core/tests/baselines/*.json）。
#   新表 / 新列 / 新键不登记、新增非属主写入，这里就失败；基线只减不增：基线里有而代码里已经没有的项也失败（要求把基线同步删小）。
#   扫描是纯静态（ast），只有 test_every_table_registered / test_columns_reviewed 用 app 夹具开一个新库。
#   遗忘金丝雀、会话金丝雀、备份包一致性在 test_forget_run.py；这里只查登记表本身填全了。说明见 docs/design/storage.md「表与键的属主登记」。
from __future__ import annotations

import importlib
import re
import json
import sqlite3
import sys
import textwrap
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "core/scripts"))
import table_owners as to  # noqa: E402

BASE = ROOT / "core/tests/baselines"
T = to.load_tables()
VALID_DATA_T = {"user", "keep", "login", "privacy", "share", "source", "other"}
VALID_DATA_KV = {"setting", "keep", "privacy", "source", "drop", "state"}
VALID_ON_HIT = {"none", "delete", "blank", "hook", "keep"}
VALID_ON_SESSION = {"none", "delete", "null", "hook", "keep"}
VALID_ON_MESSAGE = {"none", "delete", "blank", "hook"}
NO_CREATE_STATEMENT = {"browser_credentials"}  # 源码里没有建表语句（只有老库里才有）：登记在分类里，新库里没有它


def _base(name: str) -> dict:
    return json.loads((BASE / name).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def scanned():
    return to.scan(to.SRC, to.UNITS, set(T.all_tables()))


@pytest.fixture(scope="module")
def current(scanned):
    return to.current(scanned, T)


def _ratchet(cur: dict, old: dict, what: str) -> None:
    """cur 相对基线：不许有新项或数字变大；基线里有、cur 里已经没有的也不行（要求 --write-baseline 把基线删小）。"""
    grew = to._grow(cur, old)
    gone = to._gone(cur, old)
    assert not grew, f"{what}：新增了基线里没有的项（改成调属主的接口；确实要加就先和属主商量，基线只减不增）：{grew}"
    assert not gone, f"{what}：基线里这些项代码里已经没有了，请跑 python3 core/scripts/table_owners.py --write-baseline 把基线删小：{gone}"


# ---------------------------------------------------------------- 登记表本身

def test_text_tables_have_forget():
    """存原文的表一定写了「忘掉」怎么清（none 不行，不清要写 keep + 原因）；有会话列的一定写了删会话怎么办；钩子的签名是 (app, scope, cx)。"""
    import inspect

    for name, r in T.all_tables().items():
        if r.text_cols:
            assert r.on_hit != "none", f"{name}: 存原文却没写「忘掉」怎么清"
        if r.session_col:
            assert r.on_session != "none", f"{name}: 有会话列却没写删会话怎么办"
        if r.on_hit == "blank":
            assert r.text_cols, f"{name}: blank 要有 text_cols"
        if r.hook:
            mod, _, fn = r.hook.partition(":")
            params = list(inspect.signature(getattr(importlib.import_module(mod), fn)).parameters)
            assert params[:3] == ["app", "scope", "cx"], f"{name}: 钩子 {r.hook} 的签名不是 (app, scope, cx)"


def test_registry_fields_are_valid(scanned):
    units = {u["id"] for u in tomllib.loads((ROOT / "core/UNITS.toml").read_text(encoding="utf-8"))["unit"]}
    mods = set(scanned.module_unit) | {"db"}
    for name, r in T.all_tables().items():
        assert r.owner in units, f"{name}: 属主单元 {r.owner} 不在 UNITS.toml"
        assert r.module in mods, f"{name}: 属主模块 {r.module} 不存在"
        assert r.data in VALID_DATA_T and r.on_hit in VALID_ON_HIT and r.on_session in VALID_ON_SESSION and r.on_message in VALID_ON_MESSAGE, name
        assert not r.host or r.data == "keep", f"{name}: host 表必须是 keep"
        if r.hook:
            mod, _, fn = r.hook.partition(":")
            assert hasattr(importlib.import_module(mod), fn), f"{name}: 钩子 {r.hook} 找不到"
        if "hook" in (r.on_hit, r.on_session, r.on_message):
            assert r.hook, f"{name}: on_* 填 hook 就要给 hook"
        if r.on_hit == "keep":
            assert r.why, f"{name}: on_hit=keep 要写原因"
    for name in T.PENDING_DROP_TABLES:
        assert name not in T.TABLES and re.match(r"N\d\d", T.PENDING_DROP_TABLES[name].why), f"待删除表 {name} 要写是哪个包删"
    for prefix, r in T.all_kv().items():
        assert r.owner in units, f"{prefix}: 属主单元 {r.owner} 不在 UNITS.toml"
        assert r.module in mods, f"{prefix}: 属主模块 {r.module} 不存在"
        assert r.data in VALID_DATA_KV, prefix
        if r.hook:
            mod, _, fn = r.hook.partition(":")
            assert hasattr(importlib.import_module(mod), fn), f"{prefix}: 钩子 {r.hook} 找不到"
    # deferred = 属主单元暂缓（U22）或待删：只允许这两种
    for prefix, r in T.all_kv().items():
        assert r.deferred == (prefix in T.PENDING_DROP_KV or r.owner == "U22"), f"{prefix}: deferred 只给暂缓单元 / 待删的键"
    assert not set(T.TABLES) & set(T.PENDING_DROP_TABLES) and not set(T.KV) & set(T.PENDING_DROP_KV)


# ---------------------------------------------------------------- Familiar Group 的 15 张表（FIX-08）

# 团队核（U26）的 14 张表：teams / members / audit_events、五个域面的迭代 / 检视 / 打包分享 / 项目。
# B1 时属主先记在 U06（身份与访问）下面，U26 进 UNITS.toml 后正式迁过来；这 14 张不许再回退到 U06。
# WP-02（REV-02）：project_acl 已下线（路径级 ACL 与 6 角色矩阵一起移除），从名单里删掉。
GROUP_TABLES = (
    "teams", "members", "audit_events",
    "iterations", "checkpoints", "it_sessions",
    "reviews", "review_findings", "review_feedback",
    "bundles", "sync_jobs", "share_links",
    "projects", "project_members",
)


def test_group_tables_owned_by_u26(scanned):
    """14 张 Group 表的属主单元必须都是 U26（团队核），且属主模块 / 建表模块都登记在同一个单元下。"""
    units = {u["id"]: u["name"] for u in tomllib.loads((ROOT / "core/UNITS.toml").read_text(encoding="utf-8"))["unit"]}
    assert "U26" in units, "UNITS.toml 里没有 U26：团队核的单元登记丢了"
    for name in GROUP_TABLES:
        r = T.all_tables().get(name)
        assert r is not None, f"{name}: 表登记丢了（store/tables.py 的 TABLES）"
        assert r.owner == "U26", f"{name}: 属主是 {r.owner}，团队核的表必须记 U26"
        assert r.module and scanned.module_unit.get(r.module) == "U26", f"{name}: 属主模块 {r.module} 不在 U26 下"
        assert not r.created_in or scanned.module_unit.get(r.created_in) == "U26", \
            f"{name}: 建表模块 {r.created_in} 不在 U26 下"
    # 这 14 张之外的表不该挂在 U26 上（团队核只登记自己这 14 张）
    stray = sorted(n for n, r in T.all_tables().items() if r.owner == "U26" and n not in GROUP_TABLES)
    assert not stray, f"U26 下多登记了不属于团队核的表：{stray}"
    # U06 只留身份与访问自己的表
    assert not set(GROUP_TABLES) & {n for n, r in T.all_tables().items() if r.owner == "U06"}, \
        "这些表还挂在过渡期的身份单元 U06 上"


# ---------------------------------------------------------------- 8 个用例（P2 §4.5）

def test_every_table_registered(app, scanned):
    """新库里有的表、源码里建表语句建的表，都要登记；登记了的表要有人建（老库才有的 browser_credentials 除外）。"""
    c = sqlite3.connect(app.cfg.db_path)
    try:
        rows = c.execute("SELECT name, sql FROM sqlite_master WHERE type='table'").fetchall()
    finally:
        c.close()
    fts = {n for n, sql in rows if "VIRTUAL TABLE" in (sql or "").upper()}
    found = {n for n, _ in rows if not n.startswith("sqlite_") and not any(n.startswith(f + "_") for f in fts)}
    registered = set(T.all_tables())
    assert found <= registered, f"新库里有这些表没登记（core/src/pam/store/tables.py 的 TABLES）：{sorted(found - registered)}"
    created = set(scanned.creates)
    assert created <= registered, f"源码里建了这些表却没登记：{sorted(created - registered)}"
    orphan = registered - found - created
    assert orphan == NO_CREATE_STATEMENT, f"登记了却没有任何地方建的表：{sorted(orphan - NO_CREATE_STATEMENT)}"
    assert len(T.TABLES) + len(T.PENDING_DROP_TABLES) == len(registered)


def test_columns_reviewed(app, scanned):
    """每张表的列集合 == 基线；新增的 TEXT 列名字像原文的，要先进 text_cols（或写 why）。"""
    cols = to.static_columns(scanned)
    old = _base(to.COLUMNS_FILE)
    assert cols == old["tables"], "表的列变了：" + str({t: (sorted(set(cols.get(t, {})) ^ set(old["tables"].get(t, {})))) for t in set(cols) | set(old["tables"])
                                                    if cols.get(t) != old["tables"].get(t)}) + "。确认后跑 table_owners.py --write-columns"
    sus = to.suspect_cols(cols, T)
    new = {t: [c for c in bad if c not in old["reviewed"].get(t, [])] for t, bad in sus.items()}
    new = {t: v for t, v in new.items() if v}
    assert not new, f"这些 TEXT 列名字像原文，却不在登记的 text_cols 里（存原文就加进 text_cols；不是原文就在 why 写原因）：{new}"
    # 新库里真实的列和静态算出来的一致（迁移、补列都算进去了）
    c = sqlite3.connect(app.cfg.db_path)
    try:
        for t, want in cols.items():
            real = {r[1] for r in c.execute(f'PRAGMA table_info("{t}")')}
            if real:
                assert real == set(want), f"{t}: 新库里的列和建表语句算出来的不一致：{sorted(real ^ set(want))}"
    finally:
        c.close()
    # 登记里写的列都是真有的列
    for t, r in T.all_tables().items():
        have = set(cols.get(t, {}))
        if not have:
            continue
        for kind, names in (("text_cols", r.text_cols), ("mirror_cols", r.mirror_cols), ("session_col", (r.session_col,) if r.session_col else ()),
                            ("message_col", (r.message_col,) if r.message_col else ()), ("device_col", (r.device_col,) if r.device_col else ())):
            assert set(names) <= have, f"{t}.{kind} 里有表里没有的列：{sorted(set(names) - have)}"


DEFERRED_UNIT = "U22"  # 会话协作（暂缓：bots、groups、跨会话通信）：按单元名登记白名单，不按逐行登记；这三个模块的代码这轮不改


def test_owner_ratchet(scanned, current):
    """表 × 非属主模块：除暂缓单元（U22）外必须为空（X20）；暂缓单元的现有写入按基线只减不增。展开 sessions.py 等处元组 / 字典常量里的表名后一并计入。"""
    pairs = current["owner"]["pairs"]
    live = {k: v for k, v in pairs.items() if scanned.module_unit.get(k.split("|", 1)[1]) != DEFERRED_UNIT}
    assert not live, f"这些表被非属主模块直接写（改调属主的接口；暂缓单元 {DEFERRED_UNIT} 除外，不许再登记基线）：{live}"
    deferred = {k: v for k, v in pairs.items() if k not in live}
    base = {k: v for k, v in _base("table_owner_violations.json")["pairs"].items() if scanned.module_unit.get(k.split("|", 1)[1]) == DEFERRED_UNIT}
    _ratchet({"pairs": deferred}, {"pairs": base}, f"暂缓单元 {DEFERRED_UNIT} 的非属主写入")
    stray = {k for k in _base("table_owner_violations.json")["pairs"] if k not in base}
    assert not stray, f"基线里只许留暂缓单元 {DEFERRED_UNIT} 的条目：{sorted(stray)}"


def test_no_unknown_dynamic_table(current):
    """表名是运行时变量、展开不出来的写入点只许出现在 db.py 和 GENERIC；现有的几处（hybrid 三个文件）按基线只减不增。"""
    _ratchet({"dynamic": current["owner"]["dynamic"]}, {"dynamic": _base("table_owner_violations.json")["dynamic"]}, "拼表名的写入")


def test_kv_prefix_owned(scanned, current):
    """kv_get / kv_set 的键都要落在登记前缀下；跨单元读写别人的键、解析不出前缀的调用，只减不增。"""
    unreg, _, _ = to.kv_problems(scanned, T)
    assert not unreg, "这些键没登记（core/src/pam/store/tables.py 的 KV，写属主单元和模块）：\n  " + "\n  ".join(unreg)
    _ratchet(current["kv_owner"], _base("kv_owner_violations.json"), "跨单元读写别人的键")
    _ratchet({"unresolved": current["kv_unresolved"]["unresolved"]}, {"unresolved": _base("kv_unresolved.json")["unresolved"]}, "解析不出前缀的键值调用")


def test_kv_sql_only_in_db(current):
    """对 kv 表直接写 SQL 只许在 db.py 和 GENERIC；其余按基线只减不增（改调 db.kv_*）。"""
    _ratchet({"kv_sql": current["kv_unresolved"]["kv_sql"]}, {"kv_sql": _base("kv_unresolved.json")["kv_sql"]}, "直接写 kv 的 SQL")


def test_create_table_in_owner(current):
    """CREATE TABLE 只许出现在 db.py 或该表属主单元的模块里，同一张表只有一处建表；现有的例外按基线只减不增。"""
    _ratchet({"create": current["owner"]["create"]}, {"create": _base("table_owner_violations.json")["create"]}, "建表位置")


def test_no_private_alter(current):
    """ALTER TABLE、db._lock、db.conn 只许出现在 db.py 和 GENERIC；现有的按基线只减不增（M17 收归）。"""
    _ratchet({"private_alter": current["owner"]["private_alter"]}, {"private_alter": _base("table_owner_violations.json")["private_alter"]}, "绕开迁移的改库")


# ---------------------------------------------------------------- 扫描器自测

def _fake_tree(tmp_path: Path, files: dict[str, str]) -> Path:
    src = tmp_path / "pam"
    src.mkdir()
    for name, body in files.items():
        (src / name).write_text(textwrap.dedent(body), encoding="utf-8")
    return src


def test_scanner_reads_grant_usage_columns(scanned):
    """grants 的限次列只在 _add_columns 里声明，同一字典里的 **推导式不能让它们漏扫。"""
    grants = to.static_columns(scanned)["grants"]
    assert grants["uses"] == grants["max_uses"] == "INTEGER"


def test_scanner_reports_fake_module(tmp_path):
    """往临时目录写一个假模块：INSERT INTO messages、拼表名、未登记的键、建在别人家的表、私有 ALTER，扫描器都要报出来。"""
    units = tmp_path / "UNITS.toml"
    units.write_text('[[unit]]\nid = "U99"\nname = "假"\nlayer = 2\nmodules = ["fakemod"]\n', encoding="utf-8")
    src = _fake_tree(tmp_path, {"fakemod.py": '''
        TABLES = ("sessions", "todos")

        def f(db, c, table, sid):
            c.execute("INSERT INTO messages(message_id) VALUES(?)", (sid,))
            for t in TABLES:
                c.execute(f"DELETE FROM {t} WHERE session_id=?", (sid,))
            c.execute(f"DELETE FROM {table} WHERE session_id=?", (sid,))
            c.execute("CREATE TABLE IF NOT EXISTS fake_t (x TEXT)")
            c.execute("ALTER TABLE usage ADD COLUMN zz TEXT")
            db.kv_set("zz.new_key", "1")
            db.kv_set(sid + "x", "1")
            c.execute("DELETE FROM kv WHERE key=?", ("a",))
            with db._lock:
                pass
    '''})
    s = to.scan(src, units, set(T.all_tables()))
    pairs = to.owner_pairs(s, T)
    assert pairs.get("messages|fakemod") == 1, pairs
    assert pairs.get("sessions|fakemod") == 1 and pairs.get("todos|fakemod") == 1, pairs  # 元组常量展开成具体表
    assert to.dynamic_sites(s, T) == {"fakemod": 1}  # 参数传进来的表名展开不出
    assert "fake_t" in to.create_problems(s, T)  # 不在登记表里的表建在别人家
    assert to.private_alters(s, T) == {"fakemod|ALTER": 1, "fakemod|db._lock": 1}
    assert to.kv_sql_sites(s, T) == {"fakemod": 1}
    unreg, cross, unres = to.kv_problems(s, T)
    assert any(x.startswith("zz.new_key") for x in unreg)
    assert list(unres) == ["fakemod|sid + 'x'"]


def test_scanner_baseline_only_shrinks(tmp_path):
    """基线只许变小：往基线里手工加一条没有的项，--write-baseline 拒绝；基线里多一条已消失的项，--check 报「已消失」。"""
    src = _fake_tree(tmp_path, {"fakemod.py": 'def f(c):\n    c.execute("INSERT INTO messages(message_id) VALUES(1)")\n'})
    base = tmp_path / "baselines"
    s = to.scan(src, None, set(T.all_tables()))
    assert to.write_baseline(s, T, base) == []  # 第一次创建不受限
    assert to.check(s, T, base) == []
    p = base / "table_owner_violations.json"
    d = json.loads(p.read_text(encoding="utf-8"))
    d["pairs"]["messages|fakemod"] = 0  # 基线调小了：现状（1 处）比基线大
    p.write_text(json.dumps(d), encoding="utf-8")
    assert to.write_baseline(s, T, base), "现状比基线大，必须拒绝"
    d["pairs"] = {}  # 基线里没有这一对：现状是新增
    p.write_text(json.dumps(d), encoding="utf-8")
    assert any("新增" in x for x in to.check(s, T, base))
    d["pairs"] = {"messages|fakemod": 1, "sessions|gone": 3}  # 基线里有而代码里没有的
    p.write_text(json.dumps(d), encoding="utf-8")
    assert any("已消失" in x for x in to.check(s, T, base))
    assert to.write_baseline(s, T, base) == []  # 变小是允许的
    assert json.loads(p.read_text(encoding="utf-8"))["pairs"] == {"messages|fakemod": 1}
