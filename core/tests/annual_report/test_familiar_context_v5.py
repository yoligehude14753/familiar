# v5.0 Familiar 原生上下文（CONTRACT v4.2 §6.2）的用例：
#   1) 形状：frozen dataclass 的八个字段 + 四个方法，app=None / 完全没有这些属性的宿主 → 空上下文（is_empty() True）；
#   2) 四重护栏各一条：①read_enabled=0 的源不进 sources_enabled（并且它的路径也过不了 allows_path）；
#      ②blocked_folders.json 的目录 allows_path() False 且项目不进 projects；③forget_block 词条经 scrub 按句过滤；
#      ④sensitivity='sensitive' 的记忆不进 claims；
#   3) 取数口径：made_by='user' 最高优先 + 去重、portrait 剔「边界」、about_you ≤4000 字、goals 用他自己开的那一批；
#   4) 只读 + 不炸：坏 app（方法抛异常 / 库表缺失）退空不炸，全程只发 SELECT / PRAGMA。
# 全部用假 app + tmp_path 上真 sqlite 夹具（表结构照 store/db.py 与 mem/work_graph.py 的原样抄，不另造字段名）。
from __future__ import annotations

import json
import sqlite3

import pytest

from pam.annual_report import familiar_context as fc

# ---------------------------------------------------------------- 夹具：真 sqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_claims (
  claim_id TEXT PRIMARY KEY, kind TEXT NOT NULL, text TEXT NOT NULL, source TEXT, quote TEXT,
  status TEXT NOT NULL DEFAULT 'kept' CONSTRAINT ck_memory_claims_status
    CHECK (status IN ('pending','accepted','queued','retry','stuck','kept','demoted','superseded','retracted','dropped','expired','forgotten','rejected','active')),
  run_id TEXT, created_at REAL NOT NULL,
  supersedes_claim_id TEXT, target TEXT NOT NULL DEFAULT 'memory', source_message_id TEXT, owed_by TEXT, valid_until REAL,
  salience INTEGER NOT NULL DEFAULT 2, confidence REAL NOT NULL DEFAULT 0.8, sensitivity TEXT NOT NULL DEFAULT 'normal',
  first_seen REAL, reinforced_at REAL, retries INTEGER NOT NULL DEFAULT 0, last_error TEXT, merged_at REAL,
  explicit INTEGER NOT NULL DEFAULT 0, origin TEXT, source_ref TEXT, observed_at REAL, hypothesis INTEGER NOT NULL DEFAULT 0,
  reviewed_at REAL, basis TEXT, evidence TEXT, turn_ref TEXT, prev_status TEXT, retracted_at REAL, retract_reason TEXT,
  topic TEXT, provenance TEXT);
CREATE TABLE IF NOT EXISTS forget_block (
  term TEXT PRIMARY KEY, label TEXT NOT NULL DEFAULT '', exclude TEXT NOT NULL DEFAULT '[]', created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS forget_tombstones (
  tombstone_id TEXT PRIMARY KEY, kind TEXT NOT NULL, term TEXT NOT NULL DEFAULT '', released_at REAL);
CREATE TABLE IF NOT EXISTS history_projects (
  project TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', goal TEXT NOT NULL DEFAULT '', progress TEXT NOT NULL DEFAULT '',
  blocker TEXT NOT NULL DEFAULT '', next TEXT NOT NULL DEFAULT '', open TEXT NOT NULL DEFAULT '[]', tools TEXT NOT NULL DEFAULT '[]',
  last_at REAL NOT NULL DEFAULT 0, updated_at REAL NOT NULL, device TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS work_nodes (
  node_id TEXT PRIMARY KEY, name TEXT NOT NULL, aliases TEXT NOT NULL DEFAULT '[]', what TEXT NOT NULL DEFAULT '',
  name_from TEXT NOT NULL DEFAULT '', made_by TEXT NOT NULL DEFAULT 'model', status TEXT NOT NULL DEFAULT 'active',
  merged_into TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS work_links (
  child_kind TEXT NOT NULL, child_id TEXT NOT NULL, parent_id TEXT NOT NULL DEFAULT '', basis TEXT NOT NULL DEFAULT 'model',
  evidence TEXT NOT NULL DEFAULT '{}', main INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, ended_at REAL,
  PRIMARY KEY(child_kind, child_id, parent_id));
CREATE TABLE IF NOT EXISTS goals (
  goal_id TEXT PRIMARY KEY, title TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active', summary TEXT NOT NULL DEFAULT '',
  momentum TEXT NOT NULL DEFAULT '', position INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL DEFAULT 0);
"""


class _DB:
    """store/db.DB 的只读替身：只给 all / one（本模块与它软探测的 Familiar 读接口只用这两个）。
    没有 write / execute —— 谁想写库在这里就炸。"""

    def __init__(self, conn: sqlite3.Connection, spy: list | None = None):
        self._c = conn
        self.sqls = spy

    def all(self, sql: str, args: tuple | list = ()) -> list[dict]:
        if self.sqls is not None:
            self.sqls.append(sql)
        return [dict(r) for r in self._c.execute(sql, tuple(args)).fetchall()]

    def one(self, sql: str, args: tuple | list = ()) -> dict | None:
        rows = self.all(sql, args)
        return rows[0] if rows else None


@pytest.fixture()
def conn(tmp_path):
    c = sqlite3.connect(tmp_path / "pam.db")
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    yield c
    c.close()


def _app(tmp_path, conn, **over):
    """假 app：只带本模块会软探测的那几个属性；没给的属性就当宿主没有这一层（不要求字段一定存在）。"""
    from types import SimpleNamespace

    app = SimpleNamespace(
        cfg=SimpleNamespace(data_dir=str(tmp_path)),
        db=_DB(conn),
        ingest=SimpleNamespace(on=lambda: True, sources=lambda: ()),
    )
    app.__dict__.update(over)
    return app


def _node(c, node_id: str, name: str, *, made_by: str = "model", what: str = "", created_at: float = 1.0):
    c.execute("INSERT INTO work_nodes(node_id, name, what, made_by, created_at, updated_at) VALUES(?,?,?,?,?,?)",
              (node_id, name, what, made_by, created_at, created_at))


def _project(c, project: str, *, name: str = "", goal: str = "", last_at: float = 1.0):
    c.execute("INSERT INTO history_projects(project, name, goal, last_at, updated_at) VALUES(?,?,?,?,?)",
              (project, name, goal, last_at, last_at))


def _claim(c, claim_id: str, text: str, *, status: str = "kept", sensitivity: str = "normal", created_at: float = 1.0):
    c.execute("INSERT INTO memory_claims(claim_id, kind, text, status, sensitivity, created_at) VALUES(?,?,?,?,?,?)",
              (claim_id, "fact", text, status, sensitivity, created_at))


# ---------------------------------------------------------------- 1. 形状与空上下文


def test_collect_none_is_empty():
    ctx = fc.collect(None)
    assert ctx.is_empty() is True
    assert ctx.projects == () and ctx.goals == () and ctx.claims == ()
    assert ctx.portrait == {} and ctx.about_you == ""
    assert ctx.blocked_dirs == () and ctx.forgotten == () and ctx.sources_enabled == ()
    assert ctx.project_names() == ()
    assert ctx.scrub("随便一句话。") == "随便一句话。"  # 没有遗忘词就原样（不改字）
    assert ctx.allows_path("/tmp/x") is True


def test_collect_host_without_any_field_is_empty():
    """独立 CLI / 评测仓里的宿主：什么属性都没有，也不许炸。"""
    assert fc.collect(object()).is_empty() is True
    assert fc.collect(0).is_empty() is True


def test_broken_app_returns_empty_context():
    class Boom:
        def __getattr__(self, name):  # 每一个属性都在炸
            raise RuntimeError("boom")

    ctx = fc.collect(Boom())
    assert ctx.is_empty() is True
    assert ctx == fc.FamiliarContext()  # 与「空上下文」完全相等


def test_empty_context_equality_and_frozen():
    ctx = fc.collect(None)
    with pytest.raises(Exception):  # frozen：取到之后谁都不许改（护栏清单也是同一份）
        ctx.forgotten = ("x",)
    assert ctx == fc.collect(0)


# ---------------------------------------------------------------- 2. 四重护栏


def test_guard1_disabled_source_excluded(tmp_path, conn):
    """①ingest_sources.read_enabled=0 的源不进 sources_enabled。"""
    rows = [{"source": "agent.claude", "read_enabled": True},
            {"source": "agent.codex", "read_enabled": 0},
            {"source": "agent.cursor", "read_enabled": False},
            {"source": "", "read_enabled": True}]
    app = _app(tmp_path, conn, ingest=type("I", (), {"on": staticmethod(lambda: True), "sources": staticmethod(lambda: rows)})())
    ctx = fc.collect(app)
    assert ctx.sources_enabled == ("agent.claude",)


def test_guard1_master_switch_off_means_no_source(tmp_path, conn):
    """总开关关着（Ingest.on 为假）时一个源都不算开：与 chat/first_screen.sources 同一把尺子。"""
    rows = [{"source": "agent.claude", "read_enabled": True}]
    app = _app(tmp_path, conn, ingest=type("I", (), {"on": staticmethod(lambda: False), "sources": staticmethod(lambda: rows)})())
    assert fc.collect(app).sources_enabled == ()


def test_guard2_blocked_folder_denies_path(tmp_path, conn, monkeypatch):
    """②blocked_folders.json 里的目录 allows_path() False（前缀命中 / 大小写 / 尾分隔符都算）。"""
    (tmp_path / "blocked_folders.json").write_text(json.dumps(["/Users/tester/secret/", "relative-dropped"]), encoding="utf-8")
    ctx = fc.collect(_app(tmp_path, conn))
    assert ctx.blocked_dirs == ("/Users/tester/secret",)  # 相对路径按 guard/credpaths 的口径丢掉，尾部斜杠归一
    assert ctx.allows_path("/Users/tester/secret") is False
    assert ctx.allows_path("/Users/tester/secret/") is False  # 尾分隔符
    assert ctx.allows_path("/Users/tester/secret/a/b.txt") is False  # 前缀命中
    assert ctx.allows_path("/Users/tester/SECRET/a/b.txt") is False  # macOS / Windows 默认大小写不敏感
    assert ctx.allows_path("/Users/tester/secretary/a.txt") is True  # 同名前缀不算
    assert ctx.allows_path("/Users/tester/other/a.txt") is True
    assert ctx.allows_path("") is False  # 没有路径就不放行


def test_guard2_blocked_folder_not_shown(tmp_path, conn, monkeypatch):
    """②被屏蔽目录不进 projects；history_projects 仍只是候选，不能确认成项目名。"""
    (tmp_path / "blocked_folders.json").write_text(json.dumps(["/Users/tester/secret"]), encoding="utf-8")
    _project(conn, "/Users/tester/secret", name="机密项目", last_at=9.0)
    _project(conn, "/Users/tester/secret/nested", name="", goal="子目录里的活", last_at=8.0)
    _project(conn, "node:mac:/Users/tester/work/app", name="", goal="在读年报契约", last_at=7.0)
    ctx = fc.collect(_app(tmp_path, conn))
    names = ctx.project_names()
    assert "机密项目" not in names
    assert all("secret" not in n.lower() for n in names)
    # history_projects 是模型推断，只留作候选展示；确认项目名只认显式登记 / 用户登记。
    assert ctx.project_names() == () and ctx.confirmed_project_names() == ()
    assert ctx.confirmed_projects == ()
    assert "App" in [p["name"] for p in ctx.projects]
    assert ctx.projects[0]["source"] == "history"
    assert ctx.projects[0]["note"] == "在读年报契约"


def test_guard3_forget_block_terms_scrubbed(tmp_path, conn):
    """③forget_block 词条（禁用表 + 墓碑）进 forgotten，scrub 按句丢弃；英文按词边界，不误伤 annual。"""
    conn.execute("INSERT INTO forget_block(term, label, created_at) VALUES(?,?,?)", ("星巴克", "钱的事", 1.0))
    conn.execute("INSERT INTO forget_block(term, label, created_at) VALUES(?,?,?)", ("coffee", "钱的事", 1.0))
    conn.execute("INSERT INTO forget_tombstones(tombstone_id, kind, term, released_at) VALUES(?,?,?,NULL)",
                 ("tb1", "term", "老王"))
    conn.execute("INSERT INTO forget_block(term, label, created_at) VALUES(?,?,?)", ("ann", "", 1.0))
    ctx = fc.collect(_app(tmp_path, conn))
    assert set(ctx.forgotten) == {"星巴克", "coffee", "老王", "ann"}

    assert ctx.scrub("今天去了星巴克。然后写了代码。") == "然后写了代码。"  # 命中整句丢，其余留着
    assert ctx.scrub("星巴克") == ""  # 整段就是那一条 → 空串
    assert ctx.scrub("老王昨天来了，顺路买了咖啡。") == ""  # 多词命中同一句
    assert ctx.scrub("annual report 很累。") == "annual report 很累。"  # 词边界：ann 不中 annual
    assert ctx.scrub("喝 COFFEE 了。") == ""  # 字母说法按小写比
    assert ctx.scrub("") == ""
    assert ctx.scrub(None) == ""


def test_guard4_sensitive_claim_never_kept(tmp_path, conn):
    """④sensitivity='sensitive' 的记忆绝不进 claims；非 kept 的也不进。"""
    _claim(conn, "c1", "他常用 Python 写脚本")
    _claim(conn, "c2", "他有一笔没还的欠款", sensitivity="sensitive")
    _claim(conn, "c3", "待他确认的一条说法", status="pending")
    _claim(conn, "c4", "已经过时的旧说法", status="superseded")
    _claim(conn, "c5", "他常用 Python 写脚本")  # 同一句记了两遍：去重
    ctx = fc.collect(_app(tmp_path, conn))
    assert ctx.claims == ("他常用 Python 写脚本",)
    assert "欠款" not in "".join(ctx.claims)


# ---------------------------------------------------------------- 3. 取数口径


def test_made_by_user_wins_and_dedupes(tmp_path, conn):
    """made_by='user' 最高优先：同名三份（user 大事 / 模型大事 / 工作目录）只留他定过名的那个。"""
    _node(conn, "n1", "Familiar", made_by="user", what="他自己定的名字", created_at=3.0)
    _node(conn, "n2", "familiar", made_by="model", what="Familiar 归类时起的", created_at=4.0)
    _node(conn, "n3", "年度报告", made_by="user", what="年终总结后端改造", created_at=2.0)
    _project(conn, "/Users/tester/familiar", name="Familiar", goal="在写年报", last_at=9.0)
    from types import SimpleNamespace

    goals = SimpleNamespace(own=lambda status="active": [
        {"title": "把年终报告做完", "summary": "自己开的目标"},
        {"title": "Familiar", "summary": "同名目标应被去重"},
    ])
    ctx = fc.collect(_app(tmp_path, conn, goals=goals))
    familiar = [p for p in ctx.projects if fc._key(p["name"]) == "familiar"]
    assert len(familiar) == 1
    assert familiar[0]["source"] == "work_graph"
    assert familiar[0]["note"] == "他自己定的名字"  # 赢的是 made_by='user' 那一份
    # 用户自己命名（made_by='user'）的才是确认项目；目标 / history 候选不是项目身份。
    assert ctx.project_names() == ("Familiar", "年度报告")
    assert ctx.confirmed_project_names() == ("Familiar", "年度报告")
    assert "把年终报告做完" not in ctx.project_names()
    assert [p["project_id"] for p in ctx.confirmed_projects] == ["work_graph:n1", "work_graph:n3"]
    assert ctx.goals == ("把年终报告做完", "Familiar")  # goals 字段照 app.goals.own 的去重结果给（这里不去 projects 的重）


def test_graph_project_hidden_when_all_dirs_blocked(tmp_path, conn):
    """大事只在被屏蔽目录里 → 这件大事也不进 projects（§6.2 护栏②）。"""
    (tmp_path / "blocked_folders.json").write_text(json.dumps(["/Users/tester/secret"]), encoding="utf-8")
    _node(conn, "n1", "机密大事", made_by="user", created_at=2.0)
    _node(conn, "n2", "公开大事", made_by="user", created_at=1.0)
    conn.execute("INSERT INTO work_links(child_kind, child_id, parent_id, basis, created_at) VALUES('dir',?,?, 'model', 1.0)",
                 ("/Users/tester/secret", "n1"))
    conn.execute("INSERT INTO work_links(child_kind, child_id, parent_id, basis, created_at) VALUES('dir',?,?, 'model', 1.0)",
                 ("node:mac:/Users/tester/work/app", "n2"))
    ctx = fc.collect(_app(tmp_path, conn))
    assert ctx.project_names() == ("公开大事",)


def test_portrait_boundary_key_and_section_removed(tmp_path, conn):
    """portrait 剔「边界」键（含 Boundaries / 主题里那一档），正文里那一节也切掉。"""
    from types import SimpleNamespace

    portrait = SimpleNamespace(get=lambda: {
        "text": "# 关于我\n喜欢写代码\n\n## 边界\n不要动我的钱\n\n## 兴趣\n夜里写代码",
        "updated_at": 1,
        "边界": ["不要碰我的钱"],
        "boundaries": "别记我的病",
        "themes": [{"key": "边界", "label": "边界", "sentences": []},
                   {"key": "work", "label": "工作", "sentences": [{"text": "写代码", "claims": []}]}],
    })
    ctx = fc.collect(_app(tmp_path, conn, portrait=portrait))
    assert "边界" not in ctx.portrait and "boundaries" not in ctx.portrait
    blob = json.dumps(ctx.portrait, ensure_ascii=False)
    assert "不要碰我的钱" not in blob and "别记我的病" not in blob and "不要动我的钱" not in blob
    assert "夜里写代码" in ctx.portrait["text"]  # 边界节之后的别的节照留
    assert [t["key"] for t in ctx.portrait["themes"]] == ["work"]


def test_about_you_clipped_to_limits(tmp_path, conn):
    """about_you ≤4000 字；接口没有时回落到 memory/about_you.md。"""
    from types import SimpleNamespace

    long_text = "他" * 5000
    ctx = fc.collect(_app(tmp_path, conn, about_you=SimpleNamespace(get=lambda: {"text": long_text})))
    assert 0 < len(ctx.about_you) <= fc.ABOUT_YOU_MAX
    assert ctx.about_you == "他" * fc.ABOUT_YOU_MAX  # 中文没句末标点时按字符截

    (tmp_path / "memory").mkdir()
    (tmp_path / "memory" / "about_you.md").write_text("他每天凌晨写代码。", encoding="utf-8")
    ws = SimpleNamespace(path=lambda rel: tmp_path / rel)
    ctx2 = fc.collect(_app(tmp_path, conn, ws=ws))
    assert ctx2.about_you == "他每天凌晨写代码。"


def test_source_owner_path_respects_read_enabled(tmp_path, conn, monkeypatch):
    """§6.2 的 allows_path 第二层：这个路径归某条数据源、而那一条 read_enabled=0 → 不放行。
    源 id 用仓库里的真写法 agent.claude_code（agent_ingest.SOURCE_ALIAS：claude → claude_code）；
    老写法 agent.claude 靠 agent_ingest.agent_of 归一后认成同一条源。"""
    monkeypatch.setenv("PAM_AGENT_HOME", str(tmp_path))
    sess = tmp_path / ".claude" / "projects" / "p1" / "abc.jsonl"
    sess.parent.mkdir(parents=True)
    sess.write_text("{}\n", encoding="utf-8")
    path = str(sess)

    off = [{"source": "agent.claude_code", "read_enabled": 0}]
    app_off = _app(tmp_path, conn, ingest=type("I", (), {"on": staticmethod(lambda: True), "sources": staticmethod(lambda: off)})())
    ctx_off = fc.collect(app_off)
    assert ctx_off.sources_enabled == ()
    assert ctx_off.allows_path(path) is False
    assert ctx_off.allows_path("/tmp/unowned.txt") is True  # 不归任何数据源的路径不受源开关影响

    on = [{"source": "agent.claude_code", "read_enabled": True}]
    app_on = _app(tmp_path, conn, ingest=type("I", (), {"on": staticmethod(lambda: True), "sources": staticmethod(lambda: on)})())
    ctx_on = fc.collect(app_on)
    assert ctx_on.sources_enabled == ("agent.claude_code",)
    assert ctx_on.allows_path(path) is True

    legacy = [{"source": "agent.claude", "read_enabled": True}]  # 老写法也是同一条源
    app_legacy = _app(tmp_path, conn, ingest=type("I", (), {"on": staticmethod(lambda: True), "sources": staticmethod(lambda: legacy)})())
    assert fc.collect(app_legacy).allows_path(path) is True


def test_goals_field_from_own(tmp_path, conn):
    """goals 用 app.goals.own("active")（他自己开的目标），接口没有时退回直读 goals 表。"""
    from types import SimpleNamespace

    rows = [{"title": "做出年度报告"}, {"title": "把体重降下来"}, {"title": "做出年度报告"}]
    ctx = fc.collect(_app(tmp_path, conn, goals=SimpleNamespace(own=lambda status="active": rows)))
    assert ctx.goals == ("做出年度报告", "把体重降下来")

    conn.execute("INSERT INTO goals(goal_id, title) VALUES('g1', '直读表的那一条')")
    ctx2 = fc.collect(_app(tmp_path, conn))
    assert ctx2.goals == ("直读表的那一条",)


def test_only_blocked_dirs_still_counts_as_empty(tmp_path, conn):
    """只有护栏清单（屏蔽目录 / 遗忘词）而没有内容时算空：它们不构成「他的这一年」。"""
    (tmp_path / "blocked_folders.json").write_text(json.dumps(["/Users/tester/secret"]), encoding="utf-8")
    ctx = fc.collect(_app(tmp_path, conn))
    assert ctx.blocked_dirs == ("/Users/tester/secret",)
    assert ctx.is_empty() is True


# ---------------------------------------------------------------- 4. 只读 + 不炸


def _writes(sqls: list[str]) -> bool:
    """这批语句里有没有写操作（只读用例的判据）。"""
    for s in sqls:
        first = s.lstrip().split(" ", 1)[0].upper()
        if first in {"INSERT", "UPDATE", "DELETE", "CREATE", "DROP", "ALTER", "REPLACE"}:
            return True
    return False


def test_collect_only_issues_reads(tmp_path, conn):
    """只读：全程只发 SELECT / PRAGMA，一个写语句都没有（替身没有 write / execute，写了就炸）。"""
    spy: list[str] = []
    app = _app(tmp_path, conn, db=_DB(conn, spy))
    _claim(conn, "c1", "他常用 Python")
    _node(conn, "n1", "Familiar", made_by="user", created_at=1.0)
    _project(conn, "/Users/tester/work/app", name="App")
    fc.collect(app)
    assert spy  # 确实读了库
    verb = {s.lstrip().split(" ", 1)[0].upper() for s in spy}
    assert verb <= {"SELECT", "PRAGMA"}
    assert _writes(spy) is False


def test_broken_db_does_not_kill_other_sources(tmp_path, conn):
    """库层抛异常（表缺失 / 库损坏）：那几条退空，别的来源照常取到。"""
    class BrokenDB:
        def all(self, sql, args=()):
            raise sqlite3.OperationalError("no such table: whatever")

    rows = [{"source": "agent.claude", "read_enabled": True}]
    app = _app(tmp_path, conn, db=BrokenDB(),
               ingest=type("I", (), {"on": staticmethod(lambda: True), "sources": staticmethod(lambda: rows)})())
    ctx = fc.collect(app)
    assert ctx.claims == () and ctx.forgotten == () and ctx.projects == ()
    assert ctx.sources_enabled == ("agent.claude",)


def test_raising_methods_fall_back_without_crashing(tmp_path, conn):
    """宿主的每个取数方法都在抛：退空上下文，不把异常带出去。"""
    def boom(*a, **kw):
        raise RuntimeError("boom")

    from types import SimpleNamespace

    app = _app(tmp_path, conn,
               ingest=SimpleNamespace(on=boom, sources=boom),
               goals=SimpleNamespace(own=boom, list=boom),
               portrait=SimpleNamespace(get=boom),
               about_you=SimpleNamespace(get=boom))
    ctx = fc.collect(app)
    assert ctx.portrait == {} and ctx.about_you == "" and ctx.goals == ()
    assert ctx.claims == () and ctx.projects == () and ctx.sources_enabled == ()
    # 库还好着：遗忘词 / 屏蔽目录这类走库与外设的部分照常
    assert ctx.is_empty() is True


def test_old_db_without_sensitivity_column(tmp_path, conn):
    """老库没有 sensitivity 这一列：照样能取 claims（列名 PRAGMA 探一遍，不强求列在）。"""
    conn.execute("DROP TABLE memory_claims")
    conn.execute("CREATE TABLE memory_claims (claim_id TEXT PRIMARY KEY, text TEXT NOT NULL,"
                 " status TEXT NOT NULL DEFAULT 'kept', created_at REAL NOT NULL DEFAULT 0)")
    conn.execute("INSERT INTO memory_claims(claim_id, text, status) VALUES('c1','老库里的一条','kept')")
    conn.execute("INSERT INTO memory_claims(claim_id, text, status) VALUES('c2','忘掉的那条','forgotten')")
    assert fc.collect(_app(tmp_path, conn)).claims == ("老库里的一条",)


def test_device_switches_in_both_contexts(tmp_path, conn):
    app = _app(tmp_path, conn)
    conn.execute('CREATE TABLE kv(key TEXT PRIMARY KEY, value TEXT)')
    cfg = {'workbuddy': ['a'], 'agent.workbuddy': ['b'], 'agent.claude_code': ['c'],
           'claude': ['d'], 'cursor_db': ['e']}
    conn.execute("INSERT INTO kv VALUES('ingest.device_off',?)", (json.dumps(cfg),))
    app.ingest.sources = lambda: [{'source': 'agent.workbuddy', 'read_enabled': 0}]
    for ctx in (fc.scan_scope(app), fc.collect(app)):
        assert 'workbuddy' in ctx.sources_disabled
        assert set(ctx.sources_disabled_devices) == {('workbuddy', 'a'), ('workbuddy', 'b'), ('claude', 'c'),
                                                   ('claude', 'd'), ('cursor', 'e'), ('cursor_db', 'e')}
    conn.execute("UPDATE kv SET value='not-json'")
    with pytest.raises(fc.PrivacyPolicyUnavailable, match='device_switches_unreadable'):
        fc.host_scope(app)
