# v5 收口：年度总结卡的**够格判据**必须以「跨天」为门槛（`days >= 2 and (sessions >= 3 or messages >= 5)`）。
#
# 收口前的形态是**或**：`sessions >= MIN_SESSIONS` → True，或者 `days >= MIN_DAYS and messages >= MIN_MESSAGES` → True。
# 于是「新装用户在安装首日连聊 3 场」直接命中第一条：当天就弹「要不要出你的年度总结」——
# 一天的记录看不出「这一年」，而新装用户恰恰最容易被一张主动卡吓到（他还没建立「这东西会说话」的预期）。
# 跨天是「不是误触」的最小证据，所以它从「并列的一条路」变成**必要条件**。
#
# 这里钉住三件事：
#   ① 判据只有一处实现：`_enough_evidence(sessions, days, messages)`；`worth_report` 只取数 + 类型防御；
#   ② 首日再热闹也不推（3 场 / 10 场 20 句，只要 days=1 就一律 None、post 一次都没被调）；
#   ③ 跨天之后才看场数或句数（2 天 3 场 / 2 天 1 场 6 句 → 推；2 天 2 场 4 句 → 不推）。
#
# 纪律：假宿主 + 本用例自建的临时 `pam.db`（DDL 从 core/src/pam/store/db.py 逐字搬来，与
# test_proactive_quiet.py 同一份），不碰真 $HOME、不碰真库、不碰真 proactive_exits 实现；
# 不读网、不依赖机器时区（日期一律按本地时区造，与 _year_bounds / `date(...,'localtime')` 同一把尺）。
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from pam.annual_report import familiar_context, parsers, proactive

YEAR = 2026
NOW = 1_780_000_000.0  # 只用来钉年份（与本目录既有 proactive 测试同一把尺）

SESSIONS_DDL = """
CREATE TABLE IF NOT EXISTS sessions (
  session_id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT, parent_id TEXT,
  context TEXT NOT NULL DEFAULT '{}', summary TEXT NOT NULL DEFAULT '',
  pinned INTEGER NOT NULL DEFAULT 0, archived INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL, updated_at REAL NOT NULL,
  depth INTEGER NOT NULL DEFAULT 0, seen_at REAL, manual_unread INTEGER NOT NULL DEFAULT 0,
  archived_at REAL, pinned_at REAL);
"""
MESSAGES_DDL = """
CREATE TABLE IF NOT EXISTS messages (
  message_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL,
  content TEXT NOT NULL DEFAULT '', tool_calls TEXT, tool_call_id TEXT, name TEXT,
  reply_to TEXT, meta TEXT NOT NULL DEFAULT '{}', compacted INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL, reply_target TEXT, updated_at REAL NOT NULL DEFAULT 0);
"""
EXITS_DDL = """
CREATE TABLE IF NOT EXISTS proactive_exits (
  item_id TEXT PRIMARY KEY, exit TEXT NOT NULL DEFAULT '', origin TEXT NOT NULL DEFAULT '',
  artifact_id TEXT, created_at REAL NOT NULL);
"""


# ---------------------------------------------------------------- 假宿主

class FakeExits:
    """假的主动出口：按契约 §5 的公开签名收 post(...)，逐次原样记下来（`calls == []` 就是「一条都没发」）。"""

    def __init__(self, ret=None):
        self.calls: list[dict] = []
        self.ret = {"item_id": "pci_firstday1"} if ret is None else ret

    def post(self, **kw):
        self.calls.append(kw)
        return dict(self.ret, **({"exit": kw["exit"]} if "exit" not in self.ret else {}))


class FakeModules:
    """假的模块总开关（真判定在 post 里，这里只是宿主得在）。"""

    def __init__(self, on: bool = True):
        self.on = on

    def enabled(self, _name: str) -> bool:
        return self.on


class FakeCfg:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.language = "zh"


class FakeApp:
    """假 app：cfg.data_dir / proactive_exits / modules 三件够判定用；不挂 ingest（读取开关按「没全关」走）。"""

    def __init__(self, data_dir: Path, *, exits=None, modules=None):
        self.cfg = FakeCfg(data_dir)
        self.proactive_exits = exits if exits is not None else FakeExits()
        self.modules = modules if modules is not None else FakeModules()


# ---------------------------------------------------------------- 造库

def _at(month: int, day: int, hour: int = 10) -> float:
    """2026 年某一天某一点（本地时区）。"""
    return datetime(YEAR, month, day, hour, 0).timestamp()


def build_db(path: Path, *, sessions=(), messages=()) -> Path:
    """在 path 建一个真 sqlite 库并逐行灌数据。

    sessions: (session_id, created_at)；messages: (message_id, session_id, role, created_at)。
    role 只写 "user"（他的真话）与 "assistant"（回复，不该被数进去）两种，够打这套门槛了。
    """
    path = Path(path)
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(SESSIONS_DDL)
        conn.executescript(MESSAGES_DDL)
        conn.executescript(EXITS_DDL)
        for sid, when in sessions:
            conn.execute("INSERT INTO sessions(session_id, kind, created_at, updated_at) VALUES(?,?,?,?)",
                         (sid, "main", float(when), float(when)))
        for mid, sid, role, when in messages:
            conn.execute("INSERT INTO messages(message_id, session_id, role, meta, created_at) VALUES(?,?,?,?,?)",
                         (mid, sid, role, json.dumps({}), float(when)))
        conn.commit()
    finally:
        conn.close()
    return path


def day_load(sids, *, days: list[tuple[int, int]]) -> tuple[list, list]:
    """把一批对话铺在给定的日子上：session_id 列表 → (sessions 行, messages 行)。

    `days` 是 [(月, 日), ...]，按序号轮着铺。每场对话在指定那天有一句他的话，
    外加一条 assistant 回复（回复不该被当成他的话）。
    """
    rows_s, rows_m = [], []
    for i, sid in enumerate(sids):
        m, d = days[i % len(days)]
        rows_s.append((sid, _at(m, d)))
        rows_m.append((f"{sid}-u0", sid, "user", _at(m, d)))
        rows_m.append((f"{sid}-a0", sid, "assistant", _at(m, d, 11)))
    return rows_s, rows_m


def user_messages(sid: str, count: int, *, month: int, day: int) -> list:
    """同一场对话里他连着说的 count 句（用来把句数堆过门槛，而不增加场数）。"""
    return [(f"{sid}-extra{k}", sid, "user", _at(month, day, 10)) for k in range(count)]


@pytest.fixture
def mkapp(tmp_path, monkeypatch):
    """假 app 工厂 + 两条桩：外部源探盘钉空、上下文护栏钉成空清单（不读真 $HOME）。"""
    monkeypatch.setattr(parsers, "iter_files", lambda home, *, since, until: iter(()))
    monkeypatch.setattr(familiar_context, "collect",
                        lambda app: SimpleNamespace(blocked_dirs=(), sources_disabled=()))

    def make(*, data_dir: Path | None = None) -> FakeApp:
        return FakeApp(Path(data_dir or tmp_path))

    return make


# ================================================================ ① 判据只有一处实现

def test_enough_evidence_is_the_single_named_gate():
    """`_enough_evidence(sessions, days, messages)` 存在、有名字、能直接打表——门槛就是这三行。"""
    assert proactive.MIN_DAYS == 2 and proactive.MIN_SESSIONS == 3 and proactive.MIN_MESSAGES == 5
    gate = proactive._enough_evidence

    # 跨天是必要条件：days=1 时，场数 / 句数怎么堆都不放行
    assert gate(3, 1, 5) is False
    assert gate(10, 1, 20) is False
    assert gate(999, 1, 9999) is False
    # 跨天之后：场数够 或 句数够
    assert gate(3, 2, 1) is True
    assert gate(1, 2, 6) is True
    assert gate(3, 2, 5) is True
    # 跨了天但量都不够：不推
    assert gate(2, 2, 4) is False
    assert gate(0, 2, 0) is False
    # 跨更多天不改变量那一条（门槛只要求 2 天）
    assert gate(1, 30, 4) is False


def test_worth_report_only_feeds_numbers_into_the_gate():
    """`worth_report` 只取数 + 类型防御：同一组数字走它和走 `_enough_evidence` 必须完全一致。"""
    for sessions in (0, 1, 2, 3, 10):
        for days in (0, 1, 2, 5):
            for messages in (0, 4, 5, 20):
                expected = proactive._enough_evidence(sessions, days, messages)
                activity = {"sessions": sessions, "days": days, "messages": messages}
                assert proactive.worth_report(activity) is expected, (sessions, days, messages)
    # 缺项当 0（不是当「不知道」，也不因此抛）
    assert proactive.worth_report({}) is False
    assert proactive.worth_report({"sessions": 3}) is False  # 有场数但没跨天：首日 3 场就弹卡的老毛病


# ================================================================ ② 首日：再热闹也不推

def test_first_day_three_sessions_never_pushes(mkapp, tmp_path):
    """新装首日聊 3 场（同一天）→ 不推：`maybe_notify()` 是 None，`proactive_exits.post` 0 次调用。"""
    sessions, messages = day_load(["s1", "s2", "s3"], days=[(1, 5)])
    db = build_db(tmp_path / "pam.db", sessions=sessions, messages=messages)
    app = mkapp()

    activity = proactive.own_db_activity(db, YEAR)
    assert activity == {"sessions": 3, "days": 1, "messages": 3}  # 旧判据在这里放行（sessions >= 3）
    assert proactive.worth_report(activity) is False

    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None
    assert app.proactive_exits.calls == []
    assert proactive.pushed(app, YEAR) is None  # 没发就不记标记：明天真回来了还能问


def test_first_day_ten_sessions_twenty_messages_still_never_pushes(mkapp, tmp_path):
    """首日 10 场、20 句他的话（days=1）→ 仍不推：一天的记录看不出「这一年」。"""
    sids = [f"s{i}" for i in range(10)]
    sessions, messages = day_load(sids, days=[(11, 2)])
    messages += user_messages("s0", 10, month=11, day=2)  # 其中一场里聊了很多句
    db = build_db(tmp_path / "pam.db", sessions=sessions, messages=messages)
    app = mkapp()

    activity = proactive.own_db_activity(db, YEAR)
    assert activity == {"sessions": 10, "days": 1, "messages": 20}
    assert proactive.worth_report(activity) is False

    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None
    assert app.proactive_exits.calls == []


# ================================================================ ③ 跨天之后才看量

def test_second_day_three_sessions_pushes(mkapp, tmp_path):
    """days=2, sessions=3 → 推一条 suggest 卡（唯一出口仍是 post）。"""
    sessions, messages = day_load(["s1", "s2", "s3"], days=[(3, 1), (3, 2)])
    db = build_db(tmp_path / "pam.db", sessions=sessions, messages=messages)
    app = mkapp()

    activity = proactive.own_db_activity(db, YEAR)
    assert activity == {"sessions": 3, "days": 2, "messages": 3}
    assert proactive.worth_report(activity) is True

    item = proactive.maybe_notify(app, year=YEAR, now=NOW)
    assert item is not None and item["item_id"] == "pci_firstday1"
    assert len(app.proactive_exits.calls) == 1
    call = app.proactive_exits.calls[0]
    assert call["kind"] == "annual_report" and call["origin"] == f"annual_report:{YEAR}"
    assert call["exit"] == "suggest" and call["button"] == (proactive.LABEL_GENERATE, "go")
    assert call["timely"] is True and call["payload"] == {"year": YEAR}
    assert proactive.pushed(app, YEAR) is not None


def test_second_day_one_session_six_messages_pushes(mkapp, tmp_path):
    """days=2, sessions=1, messages=6 → 推：跨了天，且句数过了门槛（场数不到 3 也放行）。"""
    sessions = [("only", _at(4, 7))]
    messages = [("only-u0", "only", "user", _at(4, 7)),
                ("only-u1", "only", "user", _at(4, 7, 12)),
                ("only-u2", "only", "user", _at(4, 7, 13)),
                ("only-u3", "only", "user", _at(4, 8)),
                ("only-u4", "only", "user", _at(4, 8, 12)),
                ("only-u5", "only", "user", _at(4, 8, 13))]
    db = build_db(tmp_path / "pam.db", sessions=sessions, messages=messages)
    app = mkapp()

    activity = proactive.own_db_activity(db, YEAR)
    assert activity == {"sessions": 1, "days": 2, "messages": 6}
    assert proactive.worth_report(activity) is True

    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is not None
    assert len(app.proactive_exits.calls) == 1


def test_second_day_two_sessions_four_messages_stays_quiet(mkapp, tmp_path):
    """days=2, sessions=2, messages=4 → 不推：跨了天，但场数与句数都没到门槛。"""
    sessions = [("a", _at(9, 3)), ("b", _at(9, 4))]
    messages = [("a-u0", "a", "user", _at(9, 3)), ("a-u1", "a", "user", _at(9, 3, 12)),
                ("b-u0", "b", "user", _at(9, 4)), ("b-u1", "b", "user", _at(9, 4, 12))]
    db = build_db(tmp_path / "pam.db", sessions=sessions, messages=messages)
    app = mkapp()

    activity = proactive.own_db_activity(db, YEAR)
    assert activity == {"sessions": 2, "days": 2, "messages": 4}
    assert proactive.worth_report(activity) is False

    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None
    assert app.proactive_exits.calls == []
    assert proactive.pushed(app, YEAR) is None


# ================================================================ ④ 取不到 / 坏类型：不推、不抛

@pytest.mark.parametrize("activity", [
    None,
    "2026 年聊了三天",           # 不是 dict
    ["sessions", 3],             # 不是 dict
    42,                          # 不是 dict
    {},                          # 空 dict：缺项当 0
    {"sessions": None, "days": None, "messages": None},
    {"sessions": "abc", "days": 2, "messages": 5},     # 坏字符串
    {"sessions": 3, "days": "two", "messages": 5},     # 坏字符串
    {"sessions": 3, "days": 2, "messages": object()},  # 不能转 int 的对象
    {"sessions": [3], "days": 2, "messages": 5},       # 坏容器
    {"sessions": float("nan"), "days": 2, "messages": 5},
])
def test_bad_or_missing_activity_never_pushes_and_never_raises(activity):
    """`activity=None` / 坏类型 / 畸形值 → `worth_report` 一律 False，且一个异常都不冒。"""
    assert proactive.worth_report(activity) is False


def test_missing_or_broken_db_never_pushes_and_never_raises(mkapp, tmp_path):
    """查不动（库不在 / 坏库）→ `own_db_activity` 给 None，`worth_report(None)` False，`maybe_notify` None。"""
    app = mkapp(data_dir=tmp_path / "no-such-home")
    assert proactive.own_db_activity(tmp_path / "no-such-home" / "pam.db", YEAR) is None
    assert proactive.worth_report(None) is False
    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None
    assert app.proactive_exits.calls == []

    (tmp_path / "pam.db").write_bytes(b"")  # 空文件 / 老库：查不动，不是「有」
    app2 = mkapp()
    assert proactive.own_db_activity(tmp_path / "pam.db", YEAR) is None
    assert proactive.worth_report(proactive.own_db_activity(tmp_path / "pam.db", YEAR)) is False
    assert proactive.maybe_notify(app2, year=YEAR, now=NOW) is None
    assert app2.proactive_exits.calls == []


def test_first_day_path_does_not_touch_the_database(mkapp, tmp_path):
    """首日那条路走完也是只读：库的字节与 mtime 不变，不留 -wal / -shm，也不记标记。"""
    sessions, messages = day_load(["s1", "s2", "s3"], days=[(5, 6)])
    db = build_db(tmp_path / "pam.db", sessions=sessions, messages=messages)
    before = (db.read_bytes(), db.stat().st_mtime_ns)
    app = mkapp()

    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None

    assert (db.read_bytes(), db.stat().st_mtime_ns) == before
    assert not (tmp_path / "pam.db-wal").exists() and not (tmp_path / "pam.db-shm").exists()
    assert proactive.mark_path(app).exists() is False
