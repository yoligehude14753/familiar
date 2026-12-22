# 根因 B（项目身份）回归：工作目录 / 来源目录 basename 不再自动成为用户项目。
#
# 口径：
#   - 只有可追溯的显式来源才能确认项目：产品项目注册（`.familiar/project.json` / pam.db.projects）、
#     用户登记（work_graph made_by='user' 且绑定了目录）、工具原生同时给出 id+name 的项目元数据；
#   - 普通 cwd、git 根、目录名不再算项目；`history_projects` 的模型推断也不算；
#   - 零散记录照常参与 tokens / cost / days / sessions / 真实主题统计，但 `projects.count == 0`，
#     `projects.top` 只有 unnamed 聚合行；
#   - 语义 / 主题 / 视角 / 渲染 / rpc 只吃同一份结构化 census，模型不能添项目、改身份或改计数。
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from pam.agent_ingest import sources
from pam.base.rpc_base import RpcError
from pam.annual_report import angles, census, familiar_context, narrative, render, rpc, scan_cache, semantics, themes
from pam.annual_report.parsers import parse_file

TZ_NAME = "Asia/Shanghai"
TZ = ZoneInfo(TZ_NAME)
YEAR = 2026
NOW = "2026-12-16T12:00:00+08:00"


# ---------------------------------------------------------------- 夹具

def _sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """只读 tmp_path：外部 Agent 源和 Familiar 自己的库 / 缓存都指向临时家目录。"""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("PAM_AGENT_HOME", str(home))
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", NOW)
    return home


def _usage(inp: int = 100, out: int = 20, cached: int = 0) -> dict:
    return {"input_tokens": inp, "cache_read_input_tokens": cached,
            "cache_creation_input_tokens": 0, "output_tokens": out}


def _claude_row(kind: str, local_iso: str, *, session: str, cwd: str, text: str = "",
                usage: dict | None = None) -> dict:
    row = {"type": kind, "timestamp": f"{local_iso}.000Z", "cwd": cwd, "sessionId": session,
           "entrypoint": "cli", "isSidechain": False,
           "message": {"role": kind, "content": text if kind == "user" else [{"type": "text", "text": "处理完了"}]}}
    if kind == "assistant":
        row["message"]["model"] = "claude-sonnet-4-6"
        row["message"]["usage"] = usage or _usage()
    return row


def _claude_file(home: Path, slug: str, session: str, rows: list[dict]) -> Path:
    path = home / ".claude" / "projects" / slug / f"{session}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")
    return path


def _claude_turn(home: Path, slug: str, session: str, day: str, *, cwd: str, text: str, inp: int, out: int = 20) -> Path:
    stamp = f"2026-{day}T10:00:00"
    return _claude_file(home, slug, session, [
        _claude_row("assistant", stamp, session=session, cwd=cwd, usage=_usage(inp=inp, out=out)),
        _claude_row("user", f"2026-{day}T10:00:10", session=session, cwd=cwd, text=text),
    ])


def _register_file(root: Path, project_id: str, name: str) -> None:
    path = root / ".familiar" / "project.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema": 1, "project_id": project_id, "name": name}, ensure_ascii=False),
                    encoding="utf-8")


def _scan(home: Path, **kw) -> dict:
    return census.scan(home=home, year=YEAR, tz=TZ_NAME, workers=1, cache=kw.pop("cache", False), **kw)


def _semantic_has_identity_schema() -> bool:
    return getattr(census, "PROJECT_IDENTITY_SCHEMA", None) is not None


# ---------------------------------------------------------------- G5：四个普通来源目录不是四个项目

def test_g5_four_ordinary_source_directories_never_become_named_projects(tmp_path, monkeypatch):
    home = _sandbox(tmp_path, monkeypatch)
    dirs = ["Quick Notes", "Commute Log", "Errands", "Meal Ideas"]
    texts = ["帮我修一下这个报错，再补一条测试", "把发版文档整理好", "继续改页面样式", "查一下这段数据"]
    inp = [1000, 2000, 3000, 4000]
    for i, (name, text, tokens) in enumerate(zip(dirs, texts, inp)):
        _claude_turn(home, f"slug-{i}", f"s{i}", f"03-{i + 1:02d}", cwd=str(home / name),
                     text=text, inp=tokens)

    data = _scan(home)
    projects = data["projects"]
    assert projects["count"] == 0, "普通工作目录没有项目身份，count 必须是 0"
    assert projects["top"] and all(row.get("unnamed") is True for row in projects["top"])
    assert len(projects["top"]) == 1, "零散记录只能收成一条不具名聚合，不能按四个目录出四行"
    assert projects["unnamed"] == 4
    blob = json.dumps(projects, ensure_ascii=False)
    for name in dirs:
        assert name not in blob and name.lower() not in blob.lower()
    assert projects["top"][0]["sessions"] == 4
    assert projects["top"][0]["tokens"] == sum(inp) + 80
    # 零散记录仍参与总量 / 成本 / 活跃天 / 对话 / 原话池
    assert data["sessions"]["total"] == 4
    assert data["tokens"]["total"] == sum(inp) + 80
    assert data["cost"]["usd"] > 0
    assert data["activity"]["days_active"] == 4
    assert data["activity"]["human_activity"]["messages"] == 4
    assert len(data["prompt_pool"]) == 4
    assert _semantic_has_identity_schema() and projects["identity_schema"] == census.PROJECT_IDENTITY_SCHEMA


def test_g5_semantics_cannot_invent_projects_or_counts(tmp_path, monkeypatch):
    home = _sandbox(tmp_path, monkeypatch)
    for i, text in enumerate(["帮我修这个报错", "把发版文档补齐", "继续改页面样式"]):
        _claude_turn(home, f"g-{i}", f"g{i}", f"04-{i + 1:02d}", cwd=str(home / f"Ordinary Folder {i}"),
                     text=text, inp=100 * (i + 1))
    data = _scan(home)
    fabricated = json.dumps({
        "projects": [
            {"id": "p1", "name": "Quick Notes 项目", "sessions": 99},
            {"id": "p2", "name": "Commute Log 项目", "sessions": 88},
            {"id": "p3", "name": "Errands 项目", "sessions": 77},
            {"id": "p4", "name": "Meal Ideas 项目", "sessions": 66},
        ],
        "busiest_day": {"name": "修好了报错", "quote": "帮我修这个报错"},
        "latest_night": {"name": "继续改样式", "quote": "继续改页面样式"},
    }, ensure_ascii=False)

    sem = semantics.build(data, call=lambda _prompt: fabricated)
    assert sem["projects"] == [], "没有项目身份时，模型回包里的项目一条也不能进入语义输出"
    shown = json.dumps(sem, ensure_ascii=False)
    for word in ("Quick Notes", "Commute Log", "Errands", "Meal Ideas", "99", "88", "77", "66"):
        assert word not in shown
    assert data["projects"]["count"] == 0

    th = themes.build(data, call=lambda _prompt: fabricated, semantic=sem)
    assert th["themes"], "零散记录里的真实活动仍要能归纳出主题"
    for row in th["themes"]:
        assert "项目" not in row["title"]
        assert "Quick Notes" not in row["title"] and "Commute Log" not in row["title"]
        assert "99" not in row["summary"] and "4 个" not in row["summary"]
    assert data["projects"]["count"] == 0 and data["projects"]["top"][0]["sessions"] == 3

    ang = angles.build(data, call=lambda _prompt: json.dumps({
        "card_badge": "四个项目操盘手",
        "insights": [{"text": "今年开了 4 个项目", "evidence": ["projects.count"]}],
    }, ensure_ascii=False), semantic=sem)
    angle_blob = json.dumps(ang, ensure_ascii=False)
    assert "四个项目" not in angle_blob and "4 个项目" not in angle_blob

    nar = narrative.build(data, semantic=sem, themes=th, call=lambda _prompt: json.dumps({
        "headline": "今年折腾 4 个项目", "subtag": "四个来源目录都是项目",
    }, ensure_ascii=False))
    assert "4 个项目" not in json.dumps(nar, ensure_ascii=False)
    payload = render.boot_payload(data, nar, semantic=sem, themes=th, angles=ang)
    assert payload["census"]["projects"]["count"] == 0
    assert rpc._projects_brief(data)["count"] == 0
    assert rpc._census_digest(data)["projects_count"] == 0


def test_scattered_non_action_quotes_still_yield_real_activity_topics(tmp_path, monkeypatch):
    home = _sandbox(tmp_path, monkeypatch)
    _claude_turn(home, "n1", "n1", "04-10", cwd=str(home / "Quick Notes"), text="今天买牛奶和鸡蛋", inp=50)
    _claude_turn(home, "n2", "n2", "04-11", cwd=str(home / "Meal Ideas"), text="周末想做番茄牛腩", inp=60)
    data = _scan(home)
    assert data["projects"]["count"] == 0
    th = themes.build(data)
    assert len(th["themes"]) >= 2
    blob = json.dumps(th, ensure_ascii=False)
    assert "Quick Notes" not in blob and "Meal Ideas" not in blob
    assert "今天买牛奶和鸡蛋" in blob and "周末想做番茄牛腩" in blob
    for row in th["themes"]:
        assert "项目" not in row["title"] and not any(ch.isdigit() for ch in row["title"] + row["summary"])


def test_project_like_ordinary_dir_still_needs_explicit_basis(tmp_path, monkeypatch):
    """名字像项目、次数多、金额大都不构成身份依据；显式注册后才算。"""
    home = _sandbox(tmp_path, monkeypatch)
    root = home / "work" / "Atlas Rebuild"
    for i in range(4):
        _claude_turn(home, "atlas", f"a{i}", f"05-{i + 1:02d}", cwd=str(root / "core"),
                     text="重构并补齐测试", inp=10_000)
    no_basis = _scan(home)
    assert no_basis["projects"]["count"] == 0
    _register_file(root, "prj_atlas", "Atlas Rebuild")
    with_basis = _scan(home)
    assert with_basis["projects"]["count"] == 1
    row = with_basis["projects"]["top"][0]
    assert row["name"] == "Atlas Rebuild" and row["sessions"] == 4
    assert _semantic_has_identity_schema()
    assert row["project_id"] == "pam.project:prj_atlas"
    assert row["provenance"]["kind"] == "product_registry"
    assert row["provenance"]["source"] == "familiar.project_json"


def test_mixed_explicit_project_and_scattered_activity_count_independently(tmp_path, monkeypatch):
    home = _sandbox(tmp_path, monkeypatch)
    root = home / "work" / "atlas"
    _register_file(root, "prj_atlas", "Atlas")
    _claude_turn(home, "atlas", "a1", "05-01", cwd=str(root), text="补齐测试", inp=100)
    _claude_turn(home, "atlas", "a2", "05-02", cwd=str(root), text="修构建脚本", inp=200)
    _claude_turn(home, "notes", "n1", "05-03", cwd=str(home / "Quick Notes"), text="随手记一条", inp=30)
    _claude_turn(home, "errands", "e1", "05-04", cwd=str(home / "Errands"), text="整理清单", inp=40)
    data = _scan(home)
    projects = data["projects"]
    assert projects["count"] == 1
    assert [row["name"] for row in projects["top"]] == ["Atlas"]
    assert projects["top"][0]["sessions"] == 2 and projects["top"][0]["tokens"] == 300 + 40
    assert projects["excluded"] == 2  # 两条零散会话不进项目数，但仍在总量 / 天数 / 原话池里
    assert projects["unnamed"] == 2
    assert data["sessions"]["total"] == 4
    assert data["tokens"]["total"] == 100 + 200 + 30 + 40 + 4 * 20
    assert data["activity"]["days_active"] == 4
    assert len(data["prompt_pool"]) == 4
    # 语义输出只保留已确认项目，模型塞进来的额外项目被忽略；零散记录仍留在原话池供主题归纳。
    sem = semantics.build(data, call=lambda _p: json.dumps({
        "projects": [{"id": "p1", "name": "Atlas 改名尝试"}, {"id": "p2", "name": "Quick Notes"}],
    }, ensure_ascii=False))
    assert [row["name"] for row in sem["projects"]] == ["Atlas"]
    assert [row["sessions"] for row in sem["projects"]] == [2]
    assert "Quick Notes" not in json.dumps(sem, ensure_ascii=False)
    th = themes.build(data, semantic=sem)
    titles = [row["title"] for row in th["themes"]]
    assert titles[0] == "Atlas"
    theme_blob = json.dumps(th, ensure_ascii=False)
    assert "Quick Notes" not in theme_blob and "Errands" not in theme_blob
    assert "随手记一条" in theme_blob and "整理清单" in theme_blob


def test_history_projects_alone_never_confirm_a_project(tmp_path, monkeypatch):
    home = _sandbox(tmp_path, monkeypatch)
    work = home / "work" / "auto"
    work.mkdir(parents=True)
    _claude_turn(home, "auto", "h1", "05-05", cwd=str(work), text="修一段脚本", inp=50)
    db = home / ".pam" / "pam.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    try:
        con.execute("CREATE TABLE history_projects(project TEXT PRIMARY KEY, name TEXT, goal TEXT, last_at REAL, updated_at REAL)")
        con.execute("INSERT INTO history_projects VALUES(?,?,?,?,?)",
                    (str(work), "模型以为的项目", "从对话猜的", 1.0, 1.0))
        con.commit()
    finally:
        con.close()
    data = _scan(home)
    assert data["projects"]["count"] == 0
    assert "模型以为的项目" not in json.dumps(data["projects"], ensure_ascii=False)
    assert data["sessions"]["total"] == 1


# ---------------------------------------------------------------- 显式项目：保真 / 跨来源 / 同名不同 ID

def test_explicit_project_survives_weird_name_and_single_tiny_session(tmp_path, monkeypatch):
    """显式名字不做占位词 / 长度 / 次数 / token 大小筛除。"""
    home = _sandbox(tmp_path, monkeypatch)
    root = home / "work" / "tiny"
    _register_file(root, "prj_tiny", "Project A")
    _claude_turn(home, "tiny", "t1", "06-01", cwd=str(root), text="记一件事", inp=1, out=1)
    data = _scan(home)
    assert data["projects"]["count"] == 1
    row = data["projects"]["top"][0]
    assert row["name"] == "Project A" and row["sessions"] == 1 and row["tokens"] == 2
    assert data["projects"]["passersby"] == 0


def test_same_registered_project_across_sources_and_cwds_merges(tmp_path, monkeypatch):
    home = _sandbox(tmp_path, monkeypatch)
    root = home / "work" / "shared"
    (root / "core").mkdir(parents=True)
    (root / "web").mkdir(parents=True)
    _register_file(root, "prj_shared", "共享发布工程")
    _claude_turn(home, "shared-claude", "c1", "07-01", cwd=str(root / "core"),
                 text="补齐接口测试", inp=500)
    # 第二个来源：Codex rollout（同样只是 cwd，身份由产品项目注册提供）
    codex_path = home / ".codex" / "sessions" / "2026" / "07" / "02" / "rollout-2026-07-02-x.jsonl"
    codex_path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {"timestamp": "2026-07-02T10:00:00Z", "type": "session_meta",
         "payload": {"id": "cx1", "session_id": "cx1", "cwd": str(root / "web"),
                     "originator": "codex_cli_rs", "source": "cli", "thread_source": "user"}},
        {"timestamp": "2026-07-02T10:00:01Z", "type": "turn_context",
         "payload": {"turn_id": "t1", "cwd": str(root / "web"), "model": "gpt-5.5"}},
        {"timestamp": "2026-07-02T10:00:02Z", "type": "event_msg",
         "payload": {"type": "token_count", "info": {
             "total_token_usage": {"input_tokens": 2000, "cached_input_tokens": 0,
                                   "cache_write_input_tokens": 0, "output_tokens": 200,
                                   "reasoning_output_tokens": 0, "total_tokens": 2200}}}},
        {"timestamp": "2026-07-02T10:00:02Z", "type": "event_msg",
         "payload": {"type": "token_count", "info": {
             "total_token_usage": {"input_tokens": 4000, "cached_input_tokens": 0,
                                   "cache_write_input_tokens": 0, "output_tokens": 400,
                                   "reasoning_output_tokens": 0, "total_tokens": 4400}}}},
        {"timestamp": "2026-07-02T10:00:03Z", "type": "response_item",
         "payload": {"type": "message", "role": "user",
                     "content": [{"type": "input_text", "text": "把发版脚本跑通"}]}},
    ]
    codex_path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")
    data = _scan(home)
    projects = data["projects"]
    assert projects["count"] == 1
    row = projects["top"][0]
    assert row["name"] == "共享发布工程" and row["sessions"] == 2 and row["tokens"] == 520 + 2200
    assert row["project_id"] == "pam.project:prj_shared"


def test_same_name_different_registered_ids_stay_distinct(tmp_path, monkeypatch):
    home = _sandbox(tmp_path, monkeypatch)
    a, b = home / "work" / "a" / "Apollo", home / "work" / "b" / "Apollo"
    _register_file(a, "prj_apollo_a", "Apollo")
    _register_file(b, "prj_apollo_b", "Apollo")
    _claude_turn(home, "aa", "a1", "08-01", cwd=str(a), text="甲项目的活", inp=100)
    _claude_turn(home, "bb", "b1", "08-02", cwd=str(b), text="乙项目的活", inp=200)
    data = _scan(home)
    projects = data["projects"]
    assert projects["count"] == 2
    assert [r["name"] for r in projects["top"]] == ["Apollo", "Apollo"]
    assert {r["project_id"] for r in projects["top"]} == {"pam.project:prj_apollo_a", "pam.project:prj_apollo_b"}
    assert [r["sessions"] for r in projects["top"]] == [1, 1]


def test_user_registered_work_graph_counts_but_history_projects_do_not(tmp_path, monkeypatch):
    home = _sandbox(tmp_path, monkeypatch)
    work = home / "work" / "ledger"
    work.mkdir(parents=True)
    _claude_turn(home, "ledger", "l1", "09-01", cwd=str(work), text="核对账本", inp=300)
    db = home / ".pam" / "pam.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    try:
        con.executescript("""
        CREATE TABLE work_nodes(node_id TEXT PRIMARY KEY, name TEXT NOT NULL, what TEXT NOT NULL DEFAULT '',
          made_by TEXT NOT NULL DEFAULT 'model', status TEXT NOT NULL DEFAULT 'active', created_at REAL NOT NULL,
          updated_at REAL NOT NULL);
        CREATE TABLE work_links(child_kind TEXT NOT NULL, child_id TEXT NOT NULL, parent_id TEXT NOT NULL DEFAULT '',
          basis TEXT NOT NULL DEFAULT 'model', evidence TEXT NOT NULL DEFAULT '{}', main INTEGER NOT NULL DEFAULT 0,
          created_at REAL NOT NULL, ended_at REAL);
        CREATE TABLE history_projects(project TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '',
          goal TEXT NOT NULL DEFAULT '', progress TEXT NOT NULL DEFAULT '', blocker TEXT NOT NULL DEFAULT '',
          next TEXT NOT NULL DEFAULT '', open TEXT NOT NULL DEFAULT '[]', tools TEXT NOT NULL DEFAULT '[]',
          last_at REAL NOT NULL DEFAULT 0, updated_at REAL NOT NULL, device TEXT NOT NULL DEFAULT '');
        """)
        con.execute("INSERT INTO work_nodes(node_id,name,made_by,status,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                    ("wn_user", "账本重做", "user", "active", 1.0, 1.0))
        con.execute("INSERT INTO work_links(child_kind,child_id,parent_id,basis,main,created_at) VALUES(?,?,?,?,?,?)",
                    ("dir", str(work), "wn_user", "user", 1, 1.0))
        con.execute("INSERT INTO work_nodes(node_id,name,made_by,status,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                    ("wn_model", "模型猜的项目", "model", "active", 1.0, 1.0))
        con.execute("INSERT INTO work_links(child_kind,child_id,parent_id,basis,main,created_at) VALUES(?,?,?,?,?,?)",
                    ("dir", str(work), "wn_model", "model", 0, 1.0))
        con.execute("INSERT INTO history_projects(project,name,last_at,updated_at) VALUES(?,?,?,?)",
                    (str(work), "历史摘要里的模型推断", 1.0, 1.0))
        con.commit()
    finally:
        con.close()
    data = _scan(home)
    projects = data["projects"]
    assert projects["count"] == 1
    row = projects["top"][0]
    assert row["name"] == "账本重做" and row["project_id"] == "work_graph:wn_user"
    assert row["provenance"]["kind"] == "user_registered"
    assert "历史摘要里的模型推断" not in json.dumps(projects, ensure_ascii=False)


def test_familiar_context_exposes_only_explicit_confirmed_projects(tmp_path):
    class _DB:
        def all(self, sql, params=()):
            if "FROM projects" in sql:
                return [{"project_id": "prj_atlas", "name": "Atlas", "root": str(tmp_path / "work/atlas"),
                         "status": "active", "deleted_at": None}]
            if "FROM history_projects" in sql:
                return [{"project": str(tmp_path / "work/guess"), "name": "模型猜的项目", "goal": ""}]
            return []

    app = SimpleNamespace(cfg=SimpleNamespace(data_dir=str(tmp_path)), db=_DB())
    ctx = familiar_context.collect(app)
    assert ctx.confirmed_project_names() == ("Atlas",)
    assert ctx.project_names() == ("Atlas",)
    assert ctx.confirmed_projects[0]["project_id"] == "pam.project:prj_atlas"
    assert ctx.confirmed_projects[0]["kind"] == "product_registry"
    history = [item for item in ctx.projects if item.get("source") == "history"]
    assert history and history[0]["confirmed"] is False
    assert "模型猜的项目" not in ctx.project_names()


# ---------------------------------------------------------------- 原生项目元数据（逐 parser 实际能力）

def test_opencode_needs_project_table_with_explicit_name(tmp_path):
    db = tmp_path / "opencode.db"
    con = sqlite3.connect(db)
    try:
        con.executescript("""
        CREATE TABLE session(id TEXT PRIMARY KEY, project_id TEXT, directory TEXT, time_created INTEGER);
        CREATE TABLE message(id TEXT PRIMARY KEY, session_id TEXT, time_created INTEGER, data TEXT);
        """)
        ts = 1785000000000
        con.execute("INSERT INTO session VALUES(?,?,?,?)", ("s1", "proj-native", "/Users/x/notes", ts))
        con.execute("INSERT INTO message VALUES(?,?,?,?)", ("m1", "s1", ts, json.dumps({
            "role": "user", "time": {"created": ts}, "text": "记一条笔记"})))
        con.commit()
    finally:
        con.close()
    bare = parse_file(sources.BY_ID["opencode"], db, year=YEAR, tz=TZ)
    assert len(bare) == 1 and bare[0].project_identity is None
    assert bare[0].project_identity_provenance is None

    con = sqlite3.connect(db)
    try:
        con.execute("CREATE TABLE project(id TEXT PRIMARY KEY, name TEXT, worktree TEXT)")
        con.execute("INSERT INTO project VALUES(?,?,?)", ("proj-native", "笔记整理平台", "/Users/x/notes"))
        con.commit()
    finally:
        con.close()
    explicit = parse_file(sources.BY_ID["opencode"], db, year=YEAR, tz=TZ)
    assert len(explicit) == 1
    ident = explicit[0].project_identity
    assert ident is not None and ident.project_id == "native:opencode:proj-native"
    assert ident.name == "笔记整理平台"
    prov = explicit[0].project_identity_provenance
    assert prov is not None and prov.kind == "tool_native" and prov.source == "opencode.project"
    # 聚合时无需 cwd 注册也能确认这一个项目
    data = census._aggregate(explicit, year=YEAR, zone=TZ, tz_name=TZ_NAME, language="zh",
                             generated_at=NOW, files=1, bytes_=1, elapsed_ms=1, empty_note="空盘",
                             home=tmp_path)
    assert data["projects"]["count"] == 1 and data["projects"]["top"][0]["name"] == "笔记整理平台"


def test_cwd_only_parser_sessions_have_no_project_identity(tmp_path, monkeypatch):
    home = _sandbox(tmp_path, monkeypatch)
    path = _claude_turn(home, "ordinary", "p1", "10-01", cwd=str(home / "Quick Notes"),
                        text="随手记一下", inp=10)
    sessions = parse_file(sources.BY_ID["claude"], path, year=YEAR, tz=TZ)
    assert len(sessions) == 1
    sess = sessions[0]
    assert sess.cwd.endswith("Quick Notes")
    assert sess.project == ""
    assert sess.project_identity is None and sess.project_identity_provenance is None


# ---------------------------------------------------------------- 结构化模型 / 缓存 / 旧口径

def test_model_cannot_rename_explicit_identity_or_change_count(tmp_path, monkeypatch):
    home = _sandbox(tmp_path, monkeypatch)
    root = home / "work" / "atlas"
    _register_file(root, "prj_atlas", "Atlas Rebuild")
    path = _claude_turn(home, "atlas", "a1", "11-01", cwd=str(root), text="修复构建脚本", inp=500)
    with path.open("a", encoding="utf-8") as fh:
        for minute, text in ((20, "补齐发版文档"), (30, "再跑一遍测试")):
            fh.write(json.dumps(_claude_row("user", f"2026-11-01T10:00:{minute}", session="a1",
                                            cwd=str(root), text=text), ensure_ascii=False) + "\n")
    data = _scan(home)
    reply = json.dumps({
        "projects": [
            {"id": "p1", "name": "模型编造的新项目", "sessions": 999},
            {"id": "p2", "name": "第二个编造项目", "sessions": 888},
        ],
        "busiest_day": {"name": "修好了构建", "quote": "修复构建脚本"},
        "latest_night": {"name": "继续处理构建", "quote": "修复构建脚本"},
    }, ensure_ascii=False)
    sem = semantics.build(data, call=lambda _p: reply)
    assert len(sem["projects"]) == 1
    assert sem["projects"][0]["name"] == "Atlas Rebuild"
    assert sem["projects"][0]["project_id"] == "pam.project:prj_atlas"
    assert sem["projects"][0]["sessions"] == 1
    assert "模型编造" not in json.dumps(sem, ensure_ascii=False)
    assert data["projects"]["count"] == 1
    assert data["projects"]["top"][0]["name"] == "Atlas Rebuild"
    assert len(data["projects"]["top"]) == 1

    # 结构化事实同样约束主题 / 五屏 / 海报文案：模型不能把 1 个项目写成 4 个，也不能用假索引造主题。
    fake_themes = json.dumps({"themes": [
        {"title": "虚假项目一号", "summary": "编造出来的四个项目统计", "projects": [99], "share": 0.9},
        {"title": "虚假项目二号", "summary": "模型自己算的占比", "projects": [], "share": 0.1},
    ]}, ensure_ascii=False)
    th = themes.build(data, call=lambda _p: fake_themes, semantic=sem)
    assert [row["title"] for row in th["themes"]] == ["Atlas Rebuild"]
    assert "虚假项目" not in json.dumps(th, ensure_ascii=False)
    assert th["themes"][0]["share"] == 1.0

    ang = angles.build(data, call=lambda _p: json.dumps({
        "card_badge": "四个项目总操盘手", "insights": [{"text": "今年做了 4 个项目",
                                                       "evidence": ["projects.count"]}],
    }, ensure_ascii=False), semantic=sem)
    assert "四个项目" not in json.dumps(ang, ensure_ascii=False)
    assert "4 个项目" not in json.dumps(ang, ensure_ascii=False)
    nar = narrative.build(data, semantic=sem, themes=th, call=lambda _p: json.dumps({
        "p4": {"headline": "今年在折腾 4 个项目"},
    }, ensure_ascii=False))
    assert "4 个项目" not in json.dumps(nar, ensure_ascii=False)
    assert data["projects"]["count"] == 1 and data["projects"]["top"][0]["name"] == "Atlas Rebuild"


def test_scan_cache_roundtrip_and_legacy_payload_upgrade(tmp_path, monkeypatch):
    home = _sandbox(tmp_path, monkeypatch)
    db = tmp_path / "cache" / "scan_cache.sqlite"
    src = _claude_turn(home, "legacy", "legacy1", "11-02", cwd=str(home / "Ordinary"), text="修个东西", inp=30)
    expected = parse_file(sources.BY_ID["claude"], src, year=YEAR, tz=TZ)
    scan_cache.store(db, source_id="claude", path=src, year=YEAR, sessions=expected)
    got = scan_cache.load(db, source_id="claude", path=src, year=YEAR)
    assert got is not None and got == expected
    assert got[0].project_identity is None and got[0].project_identity_provenance is None
    assert "project_identity" in json.loads(scan_cache._dump(expected))[0]

    # 模拟“版本戳碰巧是当前、但 payload 还是旧结构（没有 identity/provenance 两键）”的缓存行：
    # 结构不完整必须判未命中，get_or_parse 要真的重解析并写回新结构。
    old_row = expected[0].as_dict()
    old_row.pop("project_identity", None)
    old_row.pop("project_identity_provenance", None)
    st = src.stat()
    con = sqlite3.connect(db)
    try:
        con.execute("UPDATE scan_cache SET payload=?, schema_ver=?, size=?, mtime_ns=?",
                    (json.dumps([old_row], ensure_ascii=False), scan_cache.CACHE_SCHEMA, st.st_size, st.st_mtime_ns))
        con.commit()
    finally:
        con.close()
    assert scan_cache.load(db, source_id="claude", path=src, year=YEAR) is None
    calls = []
    fresh = scan_cache.get_or_parse(db, source_id="claude", path=src, year=YEAR,
                                    parse=lambda: (calls.append(1) or expected))
    assert len(calls) == 1 and fresh == expected
    again = scan_cache.load(db, source_id="claude", path=src, year=YEAR)
    assert again == expected and again[0].project_identity is None


def test_old_census_without_identity_contract_is_not_current(tmp_path, monkeypatch):
    home = _sandbox(tmp_path, monkeypatch)
    _claude_turn(home, "old", "old1", "11-03", cwd=str(home / "Notes"), text="整理一下", inp=20)
    fresh = _scan(home)
    assert fresh["projects"]["identity_schema"] == census.PROJECT_IDENTITY_SCHEMA
    assert census.census_is_current(fresh) is True
    legacy = json.loads(json.dumps(fresh, ensure_ascii=False))
    legacy["projects"].pop("identity_schema", None)
    assert census.census_is_current(legacy) is False, "旧结构 census 即便版本字符串碰巧相同也必须失效"


# ---------------------------------------------------------------- rpc 生成 / 修正 / 只读 latest 同一事实

def _fake_app(tmp_path: Path) -> SimpleNamespace:
    app = SimpleNamespace(
        cfg=SimpleNamespace(data_dir=str(tmp_path / "data"), language="zh"),
        db=SimpleNamespace(one=lambda sql, params=(): {"x": 1}),
    )
    app.published = []
    return app


def _policy_ctx() -> SimpleNamespace:
    return SimpleNamespace(blocked_dirs=(), sources_disabled=(), sources_enabled=(), ingest_all_off=False,
                           forgotten=(), scrub=lambda text: text, confirmed_projects=(),
                           confirmed_project_names=lambda: (), is_empty=lambda: True,
                           goals=(), claims=(), portrait={})


def _sqlite_project_db(home: Path, *, name: str = "Atlas Rebuild") -> Path:
    db = home / ".pam" / "pam.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    try:
        con.executescript("""
        CREATE TABLE projects(project_id TEXT PRIMARY KEY, name TEXT NOT NULL, root TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'active', updated_at REAL NOT NULL);
        """)
        root = home / "work" / "atlas"
        root.mkdir(parents=True, exist_ok=True)
        con.execute("INSERT INTO projects(project_id,name,root,status,updated_at) VALUES(?,?,?,?,?)",
                    ("prj_atlas", name, str(root), "active", 1.0))
        con.commit()
    finally:
        con.close()
    return db


def _embedded_payload(html: str) -> dict:
    raw = html.split(render._tag(), 1)[1].split("</script>", 1)[0]
    return json.loads(raw.replace("<\\/", "</").replace("<\\u0021", "<!"))


def test_user_correction_reflected_in_generate_latest_html_and_language_rebuild(tmp_path, monkeypatch):
    home = _sandbox(tmp_path, monkeypatch)
    db = _sqlite_project_db(home, name="Atlas Rebuild")
    root = home / "work" / "atlas"
    _claude_turn(home, "atlas", "a1", "11-01", cwd=str(root), text="修复构建脚本", inp=500)
    app = _fake_app(tmp_path)
    monkeypatch.setattr(rpc, "_caller_for", lambda module, app=None: None)
    monkeypatch.setattr(rpc, "_familiar_ctx", lambda app: _policy_ctx())
    monkeypatch.setattr(rpc, "_publish", lambda app, html, *, title, state, lang="zh", guard=None, year=None: (
        app.published.append(html) or
        {"artifact_id": "art_1", "presentation_id": "wgt_1", "embed_token": "emb_1", "preview": {}}
    ))

    first = rpc.generate(app)
    assert first["ok"] is True
    assert first["census_digest"]["projects_count"] == 1
    assert first["projects"]["count"] == 1
    assert [row["name"] for row in first["projects"]["top"]] == ["Atlas Rebuild"]
    assert first["projects"]["top"][0]["project_id"] == "pam.project:prj_atlas"
    latest = rpc.latest(app)
    assert latest["census_digest"]["projects_count"] == 1
    assert latest["projects"]["top"][0]["name"] == "Atlas Rebuild"
    payload = _embedded_payload(app.published[-1])
    assert payload["census"]["projects"]["count"] == 1
    assert payload["census"]["projects"]["top"][0]["project_id"] == "pam.project:prj_atlas"
    assert payload["census"]["projects"]["top"][0]["provenance"]["kind"] == "product_registry"

    # 用户纠正项目名：DB 登记更新；latest 只读旧成品不扫盘；reangle 不拿旧登记出卡；generate 自动重算。
    con = sqlite3.connect(db)
    try:
        con.execute("UPDATE projects SET name=? WHERE project_id=?", ("Atlas 已纠正", "prj_atlas"))
        con.commit()
    finally:
        con.close()
    before = rpc.state_path(app).read_text(encoding="utf-8")
    old = rpc.latest(app)
    assert old["projects"]["top"][0]["name"] == "Atlas Rebuild"
    assert rpc.state_path(app).read_text(encoding="utf-8") == before, "latest 必须只读，不改写落盘状态"
    with pytest.raises(RpcError) as conflict:
        rpc.reangle(app)
    assert conflict.value.code == "conflict"

    second = rpc.generate(app)
    assert second["ok"] is True
    state = rpc.load_state(app)
    assert state["meta"]["census"]["rescanned"] is True and state["meta"]["census"]["reason"] == "identity"
    assert second["census_digest"]["projects_count"] == 1
    assert second["census_digest"]["sessions_total"] == first["census_digest"]["sessions_total"] == 1
    assert second["census_digest"]["tokens_total"] == first["census_digest"]["tokens_total"]
    assert [row["name"] for row in second["projects"]["top"]] == ["Atlas 已纠正"]
    new_latest = rpc.latest(app)
    assert new_latest["projects"]["top"][0]["name"] == "Atlas 已纠正"
    assert new_latest["projects"]["count"] == 1
    corrected_payload = _embedded_payload(app.published[-1])
    assert corrected_payload["census"]["projects"]["count"] == 1
    assert corrected_payload["census"]["projects"]["top"][0]["name"] == "Atlas 已纠正"
    assert [row["name"] for row in corrected_payload["semantics"]["projects"]] == ["Atlas 已纠正"]
    # 中英文缓存重建使用同一身份与计数，显式名字原样保留。
    third = rpc.generate(app, language="en")
    assert third["ok"] is True
    for visible in (third, rpc.latest(app), _embedded_payload(app.published[-1])["census"]):
        if "projects" in visible and isinstance(visible["projects"], dict):
            assert visible["projects"]["count"] == 1
            assert visible["projects"]["top"][0]["project_id"] == "pam.project:prj_atlas"
            assert visible["projects"]["top"][0]["name"] == "Atlas 已纠正"
    assert third["census_digest"]["projects_count"] == 1
    assert third["census_digest"]["sessions_total"] == 1
