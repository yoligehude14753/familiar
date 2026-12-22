# 年度报告登录推卡的**边界**（P1-2 / 总 Review 的 4 处）：① 时间口径走注入的钟；② install 在无事件循环的构造期
# 不许把首启静默吞掉（记下来、登录 / 会话结束补一次、只补一次）；③ _year_files 认源开关与屏蔽目录、也认自定义
# 数据目录下的 pam.db（**真查库**：这一年真有他的话才算，见 test_proactive_quiet.py）；④ do= 是他会说的那句请求。
# 纪律：全部假宿主，不碰真 $HOME、不碰真库、不碰真 proactive_exits（跨 Worker 只按契约 §5 的公开签名耦合）。
from __future__ import annotations

import ast
import asyncio
import contextlib
import inspect
import json
import logging
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from pam.agent_ingest.sources import Source
from pam.annual_report import familiar_context, parsers, proactive
from pam.jobs import bg
from pam.store.events import AGENTS_SESSION_ENDED, DEVICES_UPDATED

YEAR = 2026
NOW = 1_780_000_000.0  # 只用来钉年份（与 test_proactive_annual_v5 同一把尺）
FROZEN = "2026-03-01T09:30:00+08:00"  # 评测核模拟「他在这一天登录」的手段：PAM_TEST_MODE + PAM_TEST_NOW


# ---------------------------------------------------------------- 假宿主

class FakeExits:
    """假的主动出口：只按契约的公开签名收 post(...)，把每次调用原样记下来。"""

    def __init__(self, ret=None):
        self.calls: list[dict] = []
        self.ret = {"item_id": "pci_edge1"} if ret is None else ret

    def post(self, **kw):
        self.calls.append(kw)
        return dict(self.ret)


class FakeModules:
    def __init__(self, on: bool = True):
        self.on = on

    def enabled(self, _name: str) -> bool:
        return self.on


class FakeCfg:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.language = "zh"


class FakeApp:
    """假 app：cfg.data_dir / proactive_exits / modules 三件够推卡判定用；bus 由用例按需挂。"""

    def __init__(self, data_dir: Path, *, exits=None, modules=None):
        self.cfg = FakeCfg(data_dir)
        if exits is not None:
            self.proactive_exits = exits
        if modules is not None:
            self.modules = modules


class FakeBus:
    def __init__(self):
        self.observers: list = []

    def observe(self, fn) -> None:
        self.observers.append(fn)


class FakeCtx:
    """只带 §6.2 两条护栏清单的假上下文（真 FamiliarContext 的形状由 Worker B 长，这里只要这两个字段）。"""

    def __init__(self, *, blocked_dirs=(), sources_disabled=()):
        self.blocked_dirs = tuple(blocked_dirs)
        self.sources_disabled = tuple(sources_disabled)


class OnlyBlocked:
    """只有 blocked_dirs 的上下文：`sources_disabled` 还没落地的那些版本就是长这样（getattr 取不到当空）。"""

    def __init__(self, blocked_dirs=()):
        self.blocked_dirs = tuple(blocked_dirs)


@contextlib.contextmanager
def captured_debug(logger):
    """抓这个 logger 的 debug 记录（自己挂 handler：不赌项目根 logger 的级别与 propagate）。"""
    class _H(logging.Handler):
        def __init__(self):
            super().__init__(level=logging.DEBUG)
            self.records: list[logging.LogRecord] = []

        def emit(self, record):
            self.records.append(record)

    handler = _H()
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        yield handler.records
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)


@pytest.fixture
def app_at(tmp_path, monkeypatch):
    """假 app + 两条桩：不读真 $HOME（iter_files 钉空）、Familiar 上下文钉成空护栏清单。"""

    monkeypatch.setattr(parsers, "iter_files", lambda home, *, since, until: iter(()))
    monkeypatch.setattr(familiar_context, "collect", lambda app: FakeCtx())

    def make(*, data_dir: Path | None = None, exits=None, modules=None) -> FakeApp:
        return FakeApp(Path(data_dir or tmp_path), exits=exits or FakeExits(),
                       modules=modules if modules is not None else FakeModules())

    return make


# 真 pam.db 的表结构（core/src/pam/store/db.py 里 sessions / messages 逐字搬来）：
# `_year_files` 现在**真查库**，光写一个空文件不再等于「这一年有东西」。
_DDL = """
CREATE TABLE IF NOT EXISTS sessions (
  session_id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT, parent_id TEXT,
  context TEXT NOT NULL DEFAULT '{}', summary TEXT NOT NULL DEFAULT '',
  pinned INTEGER NOT NULL DEFAULT 0, archived INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL, updated_at REAL NOT NULL,
  depth INTEGER NOT NULL DEFAULT 0, seen_at REAL, manual_unread INTEGER NOT NULL DEFAULT 0, archived_at REAL, pinned_at REAL);
CREATE TABLE IF NOT EXISTS messages (
  message_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL,
  content TEXT NOT NULL DEFAULT '', tool_calls TEXT, tool_call_id TEXT, name TEXT,
  reply_to TEXT, meta TEXT NOT NULL DEFAULT '{}', compacted INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  reply_target TEXT, updated_at REAL NOT NULL DEFAULT 0);
"""


def _activity_db(path: Path, *, count: int = 5) -> Path:
    """在 path 建一个「这一年真有几天在用」的 pam.db：count 场对话、每场一句他的话，日期只取 3 月的 4 天。"""
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(_DDL)
        for i in range(count):
            at = datetime(2026, 3, 1 + i % 4, 10, 0).timestamp()  # 本地时区：与 _year_bounds 同一把尺
            conn.execute("INSERT INTO sessions(session_id, kind, created_at, updated_at) VALUES(?,?,?,?)",
                         (f"s{i}", "main", at, at))
            conn.execute("INSERT INTO messages(message_id, session_id, role, meta, created_at) VALUES(?,?,?,?,?)",
                         (f"m{i}", f"s{i}", "user", "{}", at))
        conn.commit()
    finally:
        conn.close()
    return path


_PROBE_CWD = "/tmp/probe-project"  # 造盘面用的假工作目录（不是任何人的真实路径）


def _claude_jsonl(path: Path, *, sid: str, first: float, messages: int) -> Path:
    """造一份真的 Claude Code 会话文件：`messages` 句他的话 + 每句一条回复（回复不算他的话）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    for i in range(messages):
        rows.append({"type": "user",
                     "message": {"role": "user", "content": f"第 {i + 1} 句：把重试逻辑挪到公共层"},
                     "timestamp": first + i * 60, "cwd": _PROBE_CWD, "sessionId": sid})
        rows.append({"type": "assistant",
                     "message": {"id": f"{sid}-{i}", "role": "assistant", "model": "claude-opus-4-8",
                                 "content": [{"type": "text", "text": "好，我看一下"}],
                                 "usage": {"input_tokens": 120, "output_tokens": 24}},
                     "timestamp": first + i * 60 + 30, "cwd": _PROBE_CWD, "sessionId": sid})
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    return path


def _claude_evidence_twice(root: Path) -> list[tuple]:
    """跨两天的两场真对话（3 + 2 句他的话）：解析出来 sessions=2 / days=2 / messages=5，正好过 worth_report。

    第 4 轮收口后第②步要**真解析**，光有文件名不算证据；单份 claude 文件只有一场、一个起日，
    所以「有货」的最小形态是两份（一条源两个文件）。
    """
    src = Source("claude", "claude", "Claude Code", (".claude/projects",), (".claude/projects",))
    first = datetime(YEAR, 3, 1, 10, 0).timestamp()
    second = datetime(YEAR, 3, 2, 10, 0).timestamp()
    return [(src, _claude_jsonl(root / "a.jsonl", sid="probe-a", first=first, messages=3)),
            (src, _claude_jsonl(root / "b.jsonl", sid="probe-b", first=second, messages=2))]


# ================================================================ ① 时间口径

def test_maybe_notify_uses_the_injected_clock(app_at, monkeypatch):
    """PAM_TEST_NOW = 2026-03-01：不传 year / now 也按 2026 年推，幂等键是 annual_report:2026，标记时间是那一刻。"""
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", FROZEN)
    monkeypatch.setattr(proactive, "_year_files", lambda app, year: 1)
    app = app_at()

    item = proactive.maybe_notify(app)  # 完全靠注入的钟定年份

    assert item is not None and item["item_id"] == "pci_edge1"
    call = app.proactive_exits.calls[0]
    assert call["origin"] == "annual_report:2026"
    assert call["topic"] == "2026 年度报告"
    assert call["payload"] == {"year": 2026}
    assert call["exit"] == "suggest"
    marks = json.loads(proactive.mark_path(app).read_text(encoding="utf-8"))
    assert marks["pushed"]["2026"]["at"] == pytest.approx(datetime.fromisoformat(FROZEN).timestamp())
    assert proactive.pushed(app, 2026) is not None
    assert proactive.pushed(app, 2025) is None


def test_injected_clock_crosses_the_new_year_boundary(app_at, monkeypatch, tmp_path):
    """冻在 2027-01-01 00:30 → 那一年是 2027（本地时区的跨年，不许按 UTC 往前掉一天）。"""
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2027-01-01T00:30:00+08:00")
    monkeypatch.setattr(proactive, "_year_files", lambda app, year: 1)
    app = app_at(data_dir=tmp_path / "b")

    assert proactive.maybe_notify(app) is not None
    assert app.proactive_exits.calls[0]["origin"] == "annual_report:2027"
    assert app.proactive_exits.calls[0]["payload"] == {"year": 2027}


def test_proactive_module_never_reads_the_wall_clock():
    """代码里一次 `time.time()` 都不许有（注释里那句「不写 time.time()」是说明，不算读钟）。"""
    src = inspect.getsource(proactive)
    tree = ast.parse(src)
    wall = [n for n in ast.walk(tree)
            if isinstance(n, ast.Attribute) and n.attr == "time"
            and isinstance(n.value, ast.Name) and n.value.id == "time"]
    assert wall == []
    assert "import time" not in src


def test_year_of_reads_the_injected_clock(monkeypatch):
    """year_of(None) 也从注入的钟出去（这是「登录那一刻算哪一年」的唯一入口）。"""
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", FROZEN)
    assert proactive.year_of() == YEAR == proactive.year_of(datetime.fromisoformat(FROZEN).timestamp())


# ================================================================ ② install 的首启补排

async def _fire(app, payload, *, event: str = DEVICES_UPDATED) -> None:
    """模拟一条事件落到观察者上，并等它排出来的那条后台任务跑完。"""
    app.bus.observers[0]({"event": event, "payload": payload})
    for task in bg.pending(proactive.TASK_PREFIX):
        await task
    await asyncio.sleep(0)


def test_install_without_loop_records_pending_and_logs_instead_of_swallowing(app_at, monkeypatch):
    """同步构造期（没有运行中的事件循环）：install 不抛、不调 post、不排任务，只把「首启没问过」记在 app 上并记 debug。"""
    app = app_at()
    app.bus = FakeBus()

    with captured_debug(proactive.log) as records:
        proactive.install(app)

    assert app.proactive_exits.calls == []
    assert bg.pending(proactive.TASK_PREFIX) == []
    assert getattr(app, proactive.FIRST_START_PENDING_ATTR) is True
    assert any("事件循环" in r.getMessage() for r in records)  # 不许静默吞掉：至少留一条 debug


def test_login_completes_the_deferred_first_start_exactly_once(app_at, monkeypatch):
    """随后一条 devices.updated(connected) → post 被调一次；再来一条 → 不再推（幂等）。"""
    monkeypatch.setattr(proactive, "FIRST_START_DELAY_S", 0.0)
    monkeypatch.setattr(proactive, "LOGIN_DELAY_S", 0.0)
    monkeypatch.setattr(proactive, "_year_files", lambda app, year: 1)
    app = app_at()
    app.bus = FakeBus()
    proactive.install(app)
    assert app.proactive_exits.calls == []  # 构造期一次都没推

    asyncio.run(_fire(app, {"change": "connected"}))
    assert len(app.proactive_exits.calls) == 1
    assert app.proactive_exits.calls[0]["kind"] == "annual_report"
    assert getattr(app, proactive.FIRST_START_PENDING_ATTR) is False  # 标记取走了

    asyncio.run(_fire(app, {"change": "connected"}))
    asyncio.run(_fire(app, {"agent": "claude", "observations": 3}, event=AGENTS_SESSION_ENDED))
    assert len(app.proactive_exits.calls) == 1  # 不再推第二次


def test_session_ended_also_completes_the_deferred_first_start(app_at, monkeypatch):
    """补排不只认登录：「别的 agent 收尾」那条事件也能把构造期欠下的首启补上。"""
    monkeypatch.setattr(proactive, "LOGIN_DELAY_S", 0.0)
    monkeypatch.setattr(proactive, "_year_files", lambda app, year: 1)
    app = app_at()
    app.bus = FakeBus()
    proactive.install(app)

    asyncio.run(_fire(app, {"agent": "codex", "observations": 2}, event=AGENTS_SESSION_ENDED))

    assert len(app.proactive_exits.calls) == 1
    assert getattr(app, proactive.FIRST_START_PENDING_ATTR) is False


def test_install_with_running_loop_schedules_first_start_instead_of_marking(app_at, monkeypatch):
    """有运行中的事件循环：照旧排一次延后的首启，且不打「待补」标记、不当场推。"""
    monkeypatch.setattr(proactive, "FIRST_START_DELAY_S", 3600.0)  # 别让它在测试里真跑
    app = app_at()
    app.bus = FakeBus()

    async def go() -> int:
        proactive.install(app)
        assert getattr(app, proactive.FIRST_START_PENDING_ATTR, False) is False
        tasks = bg.pending(proactive.TASK_PREFIX)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        return len(tasks)

    assert asyncio.run(go()) == 1
    assert app.proactive_exits.calls == []


def test_install_marks_pending_whenever_the_first_start_cannot_be_scheduled(app_at, monkeypatch):
    """排不上（不管哪种原因：没循环 / 排不进去）都要留下待补标记——「没排上」不许等价于「没这回事」。"""
    app = app_at()
    app.bus = FakeBus()
    monkeypatch.setattr(proactive, "_schedule", lambda a, delay, reason: False)

    proactive.install(app)

    assert getattr(app, proactive.FIRST_START_PENDING_ATTR) is True
    assert app.proactive_exits.calls == []


def test_deferred_first_start_is_not_double_scheduled_when_a_task_is_already_pending(app_at, monkeypatch):
    """已经有同名任务在跑：登记期欠下的首启不再排第二个（同一件事只问一次）。"""
    monkeypatch.setattr(proactive, "FIRST_START_DELAY_S", 3600.0)
    monkeypatch.setattr(proactive, "LOGIN_DELAY_S", 3600.0)
    app = app_at()
    app.bus = FakeBus()
    proactive.install(app)  # 没有循环 → 打标记

    async def go() -> int:
        async def hold() -> None:
            await asyncio.sleep(3600)

        first = bg.spawn(hold(), name=proactive.TASK_PREFIX, quiet=True)
        app.bus.observers[0]({"event": DEVICES_UPDATED, "payload": {"change": "connected"}})
        tasks = bg.pending(proactive.TASK_PREFIX)
        assert getattr(app, proactive.FIRST_START_PENDING_ATTR) is False  # 标记仍然只取走一次
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        return first is None, len(tasks)

    was_none, count = asyncio.run(go())
    assert was_none is False and count == 1  # 只有提前那条占位任务，没有第二个
    assert app.proactive_exits.calls == []


# ================================================================ ③ _year_files：源开关 / 屏蔽目录 / 自定义数据目录

def test_year_files_finds_pam_db_under_custom_data_dir(app_at, tmp_path, monkeypatch):
    """`<数据目录>/pam.db`（自定义 PAM_HOME）也算「盘上有东西」：默认位置那套发现表找不到它。

    而且这条路是**真查库**（口径收紧后）：空文件 / 空库都不算，得真有这一年他说过话的对话。
    """
    _activity_db(tmp_path / "pam.db")
    calls: list[Path] = []
    monkeypatch.setattr(parsers, "iter_files",
                        lambda home, *, since, until: calls.append(Path(home)) or iter(()))
    app = app_at()

    assert proactive._year_files(app, YEAR) == 1
    assert calls == []  # 命中即停：自家库已经有证据，就不必再去翻发现表


def test_year_files_no_longer_treats_a_bare_file_as_evidence(app_at, tmp_path, monkeypatch):
    """`pam.db` 只是个空文件（或库里 0 行）→ 不算有东西：这正是空库安装也弹卡的那条根因。"""
    (tmp_path / "pam.db").write_bytes(b"")
    calls: list[Path] = []
    monkeypatch.setattr(parsers, "iter_files",
                        lambda home, *, since, until: calls.append(Path(home)) or iter(()))
    app = app_at()

    assert proactive._year_files(app, YEAR) == 0
    assert len(calls) == 1  # 自家库没有证据 → 照旧去探一次外部源（不抛，也不替它下结论）


def test_year_files_skips_files_under_blocked_dirs(app_at, tmp_path, monkeypatch):
    """落在屏蔽目录里的不算：用户屏蔽了那个文件夹，就不该因为里面的文件问一句「要不要出总结」。"""
    _activity_db(tmp_path / "pam.db")
    monkeypatch.setattr(familiar_context, "collect",
                        lambda app: FakeCtx(blocked_dirs=(str(tmp_path) + "/",)))  # 尾部斜杠也要认
    app = app_at()

    assert proactive._year_files(app, YEAR) == 0


def test_year_files_skips_disabled_sources(app_at, tmp_path, monkeypatch):
    """数据源页关掉的源不计数（自家的 familiar 也算一个源）。"""
    _activity_db(tmp_path / "pam.db")
    monkeypatch.setattr(familiar_context, "collect", lambda app: FakeCtx(sources_disabled=("familiar",)))
    app = app_at()

    assert proactive._year_files(app, YEAR) == 0


def test_year_files_falls_back_to_the_discovery_table(app_at, tmp_path, monkeypatch):
    """数据目录里没有 pam.db（默认安装）→ 回落发现表那条路，解析出来的证据够格才算。

    第 4 轮收口后第②步**真解析**（mtime 只用来剪枝）：光有一个文件名不算证据，所以这里造两份真的
    跨天会话文件（3 + 2 句他的话 → sessions=2 / days=2 / messages=5，正好过 worth_report）。
    """
    rows = _claude_evidence_twice(tmp_path / "home" / ".claude" / "projects" / "demo")
    monkeypatch.setattr(parsers, "iter_files", lambda home, *, since, until: iter(rows))
    app = app_at()

    assert proactive._year_files(app, YEAR) == 1


@pytest.mark.parametrize("case", ["blocked", "disabled", "ok"])
def test_year_files_filters_discovery_results(app_at, tmp_path, monkeypatch, case):
    """发现表那条路同样过两条护栏：屏蔽目录里的、已关掉的源的文件都不算（只剩该算的才计数）。

    `ok` 那一格给的是**真文件**（两份跨天会话）：护栏放行之后还得解析出够格的证据，才算「有东西」。
    """
    blocked_root = tmp_path / "secret"
    src = Source("claude", "claude", "Claude Code", (".claude/projects",), (".claude/projects",))
    if case == "ok":
        rows = _claude_evidence_twice(tmp_path / "ok")
    else:
        rows = [(src, blocked_root / "s.jsonl")]  # 拦在护栏上：连解析都不该发生（文件也不必存在）
    ctx = FakeCtx(blocked_dirs=(str(blocked_root),) if case == "blocked" else (),
                  sources_disabled=("agent.claude",) if case == "disabled" else ())
    monkeypatch.setattr(familiar_context, "collect", lambda app: ctx)
    monkeypatch.setattr(parsers, "iter_files", lambda home, *, since, until: iter(rows))
    app = app_at()

    assert proactive._year_files(app, YEAR) == (1 if case == "ok" else 0)


def test_guard_lists_tolerate_a_context_without_sources_disabled(app_at, monkeypatch):
    """`sources_disabled` 还没落地：getattr 取不到就当空（只有 blocked_dirs 生效），不许整条判断塌掉。"""
    monkeypatch.setattr(familiar_context, "collect", lambda app: OnlyBlocked(("/Users/tester/secret",)))

    assert proactive.guard_lists(app_at()) == (("/Users/tester/secret",), ())


def test_guard_lists_go_empty_when_the_context_cannot_be_built(app_at, monkeypatch):
    """取数失败（宿主半装配）：两条清单都空——护栏判不了就照常问，不拿它当「没东西可总结」。"""
    def boom(_app):
        raise RuntimeError("宿主半装配")

    monkeypatch.setattr(familiar_context, "collect", boom)

    assert proactive.guard_lists(app_at()) == ((), ())


def test_has_sessions_uses_the_guarded_probe(app_at, tmp_path, monkeypatch):
    """has_sessions 走的也是同一条带护栏的探盘（没有被屏蔽 / 关掉才算是「有东西可总结」）。"""
    _activity_db(tmp_path / "pam.db")
    app = app_at()
    assert proactive.has_sessions(app, YEAR) is True

    monkeypatch.setattr(familiar_context, "collect", lambda app: FakeCtx(sources_disabled=("familiar",)))
    assert proactive.has_sessions(app, YEAR) is False


# ================================================================ ④ do= 是可执行指令

def test_do_carries_a_real_instruction_not_a_bare_method_name(app_at, monkeypatch):
    """推卡时 `do` 是他会说的那句请求：带工具名（不带就未必真去调）、带年份、不是命令口吻、不是裸方法名。"""
    monkeypatch.setattr(proactive, "_year_files", lambda app, year: 1)
    app = app_at()

    proactive.maybe_notify(app, year=YEAR, now=NOW)

    do = app.proactive_exits.calls[0]["do"]
    assert proactive.DO_TOOL in do
    assert do != proactive.DO_TOOL  # 不是裸方法名
    assert do.startswith("帮我")  # 用户视角那句请求，不是「请调用 X 工具」的技术指令腔
    for rude in ("请调用", "请生成", "原样贴", "embed_token", "指令"):
        assert rude not in do
    assert str(YEAR) in do
    assert len(do) <= 800


def test_do_generate_speaks_for_the_year_it_is_asked_about():
    """年份跟着推卡那一年走，不是写死的 2026。"""
    for year in (2025, YEAR, 2027):
        do = proactive.do_generate(year, lang="zh")
        assert str(year) in do
        assert proactive.DO_TOOL in do


def test_done_card_keeps_do_empty(app_at, tmp_path, monkeypatch):
    """已生成那张卡是「打开」不是「生成」：do 不许再塞指令（否则点卡会重跑一遍生成）。"""
    from pam.annual_report import rpc

    state = {"schema": rpc.STATE_SCHEMA, "year": YEAR, "census": {"sessions": {"total": 7}},
             "artifact": {"artifact_id": "art_2026"}}
    p = tmp_path / "annual_report" / "state.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    app = app_at()

    proactive.maybe_notify(app, year=YEAR, now=NOW)

    call = app.proactive_exits.calls[0]
    assert call["exit"] == "done" and call["do"] == "" and call["artifact_id"] == "art_2026"
