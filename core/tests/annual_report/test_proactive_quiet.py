# P0 / G3「破静默」：空库、没有今年外部数据的时候，登录也不许弹「这一年你的 AI 对话攒够了」。
#
# 线上实测：刚装好的空白 Familiar，登录 3.6 秒后弹出年度总结卡。根因不是文案，是**判据**——
#   · `_own_db(app)` 只判 `<数据目录>/pam.db` 这个文件在不在，`_year_files` 就 `return 1`，
#     表里当年有没有真人说话根本没查过；空库 / 老库 / 只有初始化提示词的库因此全部被判成「攒够了」；
#   · 幂等只看 `proactive_state.json` 一个状态文件，重装 / 换掉它就会再推一次，还会把旧卡改到置顶。
# 这里钉住收口后的两条：**当年真有几天在用它才问**、**标记与 `proactive_exits` 表任一命中就不再问**。
#
# 纪律：全部假宿主；`pam.db` 是本用例自己建的临时库（只建 sessions / messages / proactive_exits 三张表，
# DDL 从 core/src/pam/store/db.py 逐字搬来），不碰真 $HOME、不碰真库、不碰真 proactive_exits 实现。
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from pam.annual_report import familiar_context, parsers, proactive

YEAR = 2026
NOW = 1_780_000_000.0  # 只用来钉年份（与既有 proactive 测试同一把尺）

# 真表结构（core/src/pam/store/db.py 里 sessions / messages 的 CREATE TABLE 逐字搬来）：
# 要证明的是「对着真表能数出证据」，不是对着自己编的假表数。
SESSIONS_DDL = """
CREATE TABLE IF NOT EXISTS sessions (
  session_id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT, parent_id TEXT,
  context TEXT NOT NULL DEFAULT '{}', summary TEXT NOT NULL DEFAULT '',
  pinned INTEGER NOT NULL DEFAULT 0, archived INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL, updated_at REAL NOT NULL,
  depth INTEGER NOT NULL DEFAULT 0, seen_at REAL, manual_unread INTEGER NOT NULL DEFAULT 0, archived_at REAL, pinned_at REAL);
"""
MESSAGES_DDL = """
CREATE TABLE IF NOT EXISTS messages (
  message_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL,
  content TEXT NOT NULL DEFAULT '', tool_calls TEXT, tool_call_id TEXT, name TEXT,
  reply_to TEXT, meta TEXT NOT NULL DEFAULT '{}', compacted INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  reply_target TEXT, updated_at REAL NOT NULL DEFAULT 0);
"""
# 只要查得到 origin 这一行就算推过：列少一点更能证明「不依赖具体列齐不齐」。
EXITS_DDL = """
CREATE TABLE IF NOT EXISTS proactive_exits (
  item_id TEXT PRIMARY KEY, exit TEXT NOT NULL DEFAULT '', origin TEXT NOT NULL DEFAULT '',
  artifact_id TEXT, created_at REAL NOT NULL);
"""

# 契约 §0.4 / §3.2 的禁用词（与 themes._BANNED / semantics.BANNED 同一份名单，含「会话」）：
# 卡上的字是给他看的，一个都不许有；「扫盘 / 读取本机」这类会引发防备的说法另外单独点名。
BANNED = ("AI 分身", "数字分身", "热敏小票", "跨平台武器库", "武器库", "邮票", "指挥句式", "含估算来源",
          "含代理价", "置信度", "硅谷 VC", "VC 尽调", "深夜咨询师", "确诊病历体", "Bonjour",
          "损友锐评", "离谱夸夸榜", "《人物》侧写", "年度确诊单", "会话")
CREEPY = ("扫", "读取", "本机", "全盘", "session", "Session")


# ---------------------------------------------------------------- 假宿主

class FakeExits:
    """假的主动出口：按契约的公开签名收 post(...)，逐次原样记下来（断言「一次都没被调」用 len(calls)）。"""

    def __init__(self, ret=None):
        self.calls: list[dict] = []
        self.ret = {"item_id": "pci_quiet1"} if ret is None else ret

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
    """假 app：cfg.data_dir / proactive_exits / modules 三件够判定用；不挂 ingest（读取开关按「没全关」走）。"""

    def __init__(self, data_dir: Path, *, exits=None, modules=None):
        self.cfg = FakeCfg(data_dir)
        self.proactive_exits = exits if exits is not None else FakeExits()
        self.modules = modules if modules is not None else FakeModules()


# ---------------------------------------------------------------- 建库 / 造行

def _at(year: int, month: int, day: int, hour: int = 10) -> float:
    """本地时区的某一天某一点（与 _year_bounds / `date(...,'localtime')` 同一把尺：任何机器时区下都自洽）。"""
    return datetime(year, month, day, hour, 0).timestamp()


def build_db(path: Path, *, sessions=(), messages=(), exits=(), tables=None) -> Path:
    """在 path 建一个真 sqlite 库：sessions / messages / proactive_exits 三张表 + 逐行造数据。

    sessions 里每条 = (session_id, created_at)；消息 = (message_id, session_id, role, created_at, meta)，
    meta 给 None 就是 `{}`；exits 里每条 = (item_id, origin)。
    `tables` 可以只点某几张表（造「老库 / 空库只有部分表」那种形态）。
    """
    path = Path(path)
    want = {"sessions": SESSIONS_DDL, "messages": MESSAGES_DDL, "proactive_exits": EXITS_DDL}
    use = list(want) if tables is None else [t for t in tables]
    conn = sqlite3.connect(str(path))
    try:
        for name in use:
            conn.executescript(want[name])
        for sid, when in sessions:
            conn.execute("INSERT INTO sessions(session_id, kind, created_at, updated_at) VALUES(?,?,?,?)",
                         (sid, "main", float(when), float(when)))
        for mid, sid, role, when, meta in messages:
            conn.execute("INSERT INTO messages(message_id, session_id, role, meta, created_at) VALUES(?,?,?,?,?)",
                         (mid, sid, role, json.dumps(meta or {}), float(when)))
        for item_id, origin in exits:
            conn.execute("INSERT INTO proactive_exits(item_id, origin, created_at) VALUES(?,?,?)",
                         (item_id, origin, float(_at(YEAR, 1, 2))))
        conn.commit()
    finally:
        conn.close()
    return path


def conversation(sid: str, days: list[tuple[int, int]]) -> tuple[list, list]:
    """一场对话：它在 days 那几天各有一句他的话，返回 (sessions 行, messages 行) 两段（方便几条拼起来）。"""
    when = _at(YEAR, days[0][0], days[0][1]) if days else _at(YEAR, 3, 1)
    rows_s = [(sid, when)]
    rows_m = [(f"{sid}-m{i}", sid, "user", _at(YEAR, d[0], d[1]), None) for i, d in enumerate(days)]
    rows_m.append((f"{sid}-reply", sid, "assistant", when, None))  # 有来有回的回复，不该被当成他的话
    return rows_s, rows_m


@pytest.fixture
def app_at(tmp_path, monkeypatch):
    """假 app + 两条桩：不读真 $HOME（iter_files 钉空）、上下文护栏钉成空清单。"""

    monkeypatch.setattr(parsers, "iter_files", lambda home, *, since, until: iter(()))
    monkeypatch.setattr(familiar_context, "collect",
                        lambda app: SimpleNamespace(blocked_dirs=(), sources_disabled=()))

    def make(*, data_dir: Path | None = None, exits=None, modules=None) -> FakeApp:
        return FakeApp(Path(data_dir or tmp_path), exits=exits, modules=modules)

    return make


# ================================================================ ① 全新空库

def test_fresh_empty_db_never_pushes(app_at, tmp_path):
    """刚装的空白 Familiar：`pam.db` 只有表结构、0 行 → 一条都不发（post 一次都没被调）。

    这是线上那条 3.6 秒弹卡的最小重现：库文件在（`_own_db` 认得出），里面什么都没有。
    """
    build_db(tmp_path / "pam.db")
    app = app_at()

    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None
    assert app.proactive_exits.calls == []
    assert proactive.pushed(app, YEAR) is None  # 没发就不记标记：以后真有数据了还能问


def test_db_without_any_table_is_not_evidence(app_at, tmp_path):
    """空文件 / 老库连表都没有 → 查不动，不是「有」：静默且不抛。"""
    (tmp_path / "pam.db").write_bytes(b"")
    app = app_at()

    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None
    assert app.proactive_exits.calls == []

    build_db(tmp_path / "old.db", tables=["sessions"])  # 只有 sessions、没有 messages 的老库
    assert proactive.own_db_activity(tmp_path / "old.db", YEAR) is None
    assert proactive.worth_report(proactive.own_db_activity(tmp_path / "old.db", YEAR)) is False


# ================================================================ ② 只有去年的

def test_only_last_years_conversations_stay_quiet(app_at, tmp_path):
    """库里全是 2025 的对话，问 2026 → 静默（年份按本地时区的 [1-1, 次年 1-1) 卡）。"""
    rows_s, rows_m = [], []
    for i in range(5):  # 5 场、5 句、4 个活跃日——放在 2025 就一句都不该算进 2026
        s, m = conversation(f"s2025-{i}", [(3, 1 + i)] if i < 4 else [(3, 4)])
        rows_s += [(sid, when - 365 * 86400) for sid, when in s]
        rows_m += [(mid, sid, role, when - 365 * 86400, meta) for mid, sid, role, when, meta in m]
    build_db(tmp_path / "pam.db", sessions=rows_s, messages=rows_m)

    app = app_at()
    assert proactive.own_db_activity(tmp_path / "pam.db", YEAR) == {"sessions": 0, "days": 0, "messages": 0}
    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None
    assert app.proactive_exits.calls == []


# ================================================================ ③ 只有旁聊一两句

def test_one_or_two_side_messages_stay_quiet(app_at, tmp_path):
    """2026 里只有一场旁聊、他说的 1–2 句 → 静默（点开试一句不等于用了一年）。"""
    build_db(tmp_path / "pam.db",
             sessions=[("side-1", _at(YEAR, 4, 8))],
             messages=[("side-1-m0", "side-1", "user", _at(YEAR, 4, 8), None),
                       ("side-1-m1", "side-1", "user", _at(YEAR, 4, 8, 11), None)])
    app = app_at()

    assert proactive.own_db_activity(tmp_path / "pam.db", YEAR) == {"sessions": 1, "days": 1, "messages": 2}
    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None
    assert app.proactive_exits.calls == []


def test_initialization_prompt_alone_is_not_a_conversation(app_at, tmp_path):
    """只有初始化 / 合成提示词（meta.hidden）的一两句 → 不是他的话，静默。"""
    build_db(tmp_path / "pam.db",
             sessions=[("main-1", _at(YEAR, 5, 6)), ("main-2", _at(YEAR, 5, 7)), ("main-3", _at(YEAR, 5, 8))],
             messages=[("h1", "main-1", "user", _at(YEAR, 5, 6), {"hidden": True}),
                       ("h2", "main-2", "user", _at(YEAR, 5, 7), {"hidden": True}),
                       ("h3", "main-3", "user", _at(YEAR, 5, 8), {"hidden": True})])
    app = app_at()

    assert proactive.own_db_activity(tmp_path / "pam.db", YEAR) == {"sessions": 0, "days": 0, "messages": 0}
    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None
    assert app.proactive_exits.calls == []


# ================================================================ ④ 正样本：真有几天在用

def test_five_conversations_on_four_days_is_enough_to_ask(app_at, tmp_path):
    """2026 有 5 场对话、4 个活跃日 → 允许推；文案是人话、认得出「去办这件事」、0 禁用词。"""
    sessions, messages = [], []
    for i, day in enumerate([(3, 1), (3, 2), (3, 2), (3, 5), (3, 9)]):
        s, m = conversation(f"c{i}", [day])
        sessions += s
        messages += m
    build_db(tmp_path / "pam.db", sessions=sessions, messages=messages)
    app = app_at()

    activity = proactive.own_db_activity(tmp_path / "pam.db", YEAR)
    assert activity == {"sessions": 5, "days": 4, "messages": 5}
    assert proactive.worth_report(activity) is True

    item = proactive.maybe_notify(app, year=YEAR, now=NOW)

    assert item is not None and item["item_id"] == "pci_quiet1"
    assert len(app.proactive_exits.calls) == 1  # 零新增卡种：唯一出口就是 post，且只发一条
    call = app.proactive_exits.calls[0]
    assert call["kind"] == "annual_report"
    assert call["origin"] == f"annual_report:{YEAR}"
    assert call["exit"] == "suggest"
    assert call["button"] == (proactive.LABEL_GENERATE, "go")
    assert call["timely"] is True and call["payload"] == {"year": YEAR}
    # do 是他会说的那句请求：带工具名（不带就未必真去调）、带年份、不是命令口吻、不是裸方法名
    do = call["do"]
    assert proactive.DO_TOOL in do and do != proactive.DO_TOOL
    assert str(YEAR) in do and do.startswith("帮我") and len(do) <= 800
    for phrase in ("请调用", "请生成", "原样贴", "embed_token", "指令"):
        assert phrase not in do
    # 四段字：人话、0 禁用词、不提扫盘 / 读取本机
    blob = "\n".join([call["seen"], call["did"], call["why"], call["button"][0], do])
    assert str(YEAR) in call["seen"]
    for word in BANNED:
        assert word not in blob
    for word in CREEPY:
        assert word not in blob
    assert call["did"] and "总结" in call["did"]
    assert proactive.pushed(app, YEAR) is not None  # 发出去了就记标记


def test_two_days_with_five_messages_also_passes(app_at, tmp_path):
    """跨天之后量够的另一条路：2 个活跃日 + 5 句他的话，场数没到 3 也该问一句。

    口径 v5 起是 `days >= 2 and (sessions >= 3 or messages >= 5)`：跨天是必要条件，
    「场数」与「句数」才是并列的两条（见 test_proactive_firstday_v5.py）。
    """
    build_db(tmp_path / "pam.db",
             sessions=[("d1", _at(YEAR, 6, 1)), ("d2", _at(YEAR, 6, 20))],
             messages=[("a1", "d1", "user", _at(YEAR, 6, 1), None),
                       ("a2", "d1", "user", _at(YEAR, 6, 1, 12), None),
                       ("a3", "d1", "user", _at(YEAR, 6, 1, 13), None),
                       ("b1", "d2", "user", _at(YEAR, 6, 20), None),
                       ("b2", "d2", "user", _at(YEAR, 6, 20, 12), None)])
    app = app_at()

    assert proactive.own_db_activity(tmp_path / "pam.db", YEAR) == {"sessions": 2, "days": 2, "messages": 5}
    assert proactive.worth_report(proactive.own_db_activity(tmp_path / "pam.db", YEAR)) is True
    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is not None
    assert len(app.proactive_exits.calls) == 1


def test_same_day_many_messages_without_second_day_stays_quiet(app_at, tmp_path):
    """同一天说了 20 句、只开过 2 场：场数不到 3、活跃日不到 2 → 静默（一天的热闹不等于这一年）。"""
    sessions, messages = [], []
    for i in range(2):
        s, m = conversation(f"one-day-{i}", [(7, 3)])
        sessions += s
        for k in range(9):
            messages.append((f"one-day-{i}-extra{k}", f"one-day-{i}", "user", _at(YEAR, 7, 3, 10), None))
        messages += m
    build_db(tmp_path / "pam.db", sessions=sessions, messages=messages)
    app = app_at()

    activity = proactive.own_db_activity(tmp_path / "pam.db", YEAR)
    assert activity["days"] == 1 and activity["messages"] >= 5
    assert proactive.worth_report(activity) is False
    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None
    assert app.proactive_exits.calls == []


# ================================================================ ⑤⑥ 双重幂等


def test_exits_table_row_alone_is_enough_to_stay_quiet(app_at, tmp_path):
    """`proactive_exits` 里已有 `origin="annual_report:2026"`，而状态文件是空的（重装 / 换状态文件）→ 不重发。"""
    sessions, messages = [], []
    for i, day in enumerate([(8, 1), (8, 2), (8, 2), (8, 5)]):
        s, m = conversation(f"p{i}", [day])
        sessions += s
        messages += m
    build_db(tmp_path / "pam.db", sessions=sessions, messages=messages,
             exits=[("pci_old", f"annual_report:{YEAR}")])
    app = app_at()

    assert proactive.mark_path(app).exists() is False  # 状态文件确实没有
    assert proactive.pushed(app, YEAR) == {"at": pytest.approx(_at(YEAR, 1, 2)), "exit": "", "item_id": "pci_old",
                                           "artifact_id": ""}
    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None
    assert app.proactive_exits.calls == []


def test_state_file_alone_is_enough_to_stay_quiet(app_at, tmp_path):
    """状态文件记着这一年推过、而表里没有（老库没有 proactive_exits 表）→ 同样不重发（双向都算数）。"""
    sessions, messages = [], []
    for i, day in enumerate([(8, 1), (8, 2), (8, 2), (8, 5)]):
        s, m = conversation(f"q{i}", [day])
        sessions += s
        messages += m
    build_db(tmp_path / "pam.db", sessions=sessions, messages=messages, tables=["sessions", "messages"])
    app = app_at()
    marks = proactive.mark_path(app)
    marks.parent.mkdir(parents=True, exist_ok=True)
    marks.write_text(json.dumps({"schema": proactive.MARK_SCHEMA,
                                 "pushed": {str(YEAR): {"at": NOW, "exit": "suggest", "item_id": "pci_old",
                                                        "artifact_id": ""}}}), encoding="utf-8")

    assert proactive.pushed(app, YEAR)["item_id"] == "pci_old"
    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None
    assert app.proactive_exits.calls == []


def test_exits_row_for_another_year_does_not_block_this_year(app_at, tmp_path):
    """表里只有 2025 的那一条 → 2026 照样该问（幂等键必须带年份）。"""
    sessions, messages = [], []
    for i, day in enumerate([(8, 1), (8, 2), (8, 2), (8, 5)]):
        s, m = conversation(f"r{i}", [day])
        sessions += s
        messages += m
    build_db(tmp_path / "pam.db", sessions=sessions, messages=messages,
             exits=[("pci_2025", f"annual_report:{YEAR - 1}")])
    app = app_at()

    assert proactive.pushed(app, YEAR) is None
    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is not None
    assert len(app.proactive_exits.calls) == 1


# ================================================================ ⑦ 库不在 / 打不开

def test_missing_db_stays_quiet(app_at, tmp_path):
    """`pam.db` 根本不存在（默认位置）、外部源也没有今年的文件 → 静默，不抛。"""
    app = app_at(data_dir=tmp_path / "empty-home")

    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None
    assert app.proactive_exits.calls == []


def test_broken_db_stays_quiet(app_at, tmp_path):
    """`pam.db` 打不开（坏库 / 不是 sqlite 文件）→ 静默，不抛，也不因此去判外部源「有」。"""
    (tmp_path / "pam.db").write_bytes(b"not a sqlite database at all" * 8)
    app = app_at()

    assert proactive.own_db_activity(tmp_path / "pam.db", YEAR) is None
    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None
    assert app.proactive_exits.calls == []


def test_probe_never_writes_to_the_database(app_at, tmp_path):
    """只读就是只读：探测跑完库的字节和 mtime 一样，也不留下 -wal / -shm（推卡不许在登录那一拍改库）。"""
    db = build_db(tmp_path / "pam.db",
                  sessions=[("s1", _at(YEAR, 3, 1)), ("s2", _at(YEAR, 3, 2))],
                  messages=[("m1", "s1", "user", _at(YEAR, 3, 1), None),
                            ("m2", "s2", "user", _at(YEAR, 3, 2), None)])
    before = (db.read_bytes(), db.stat().st_mtime_ns)
    app = app_at()

    proactive.own_db_activity(db, YEAR)
    proactive.pushed(app, YEAR)
    proactive.maybe_notify(app, year=YEAR, now=NOW)

    assert (db.read_bytes(), db.stat().st_mtime_ns) == before
    assert not (tmp_path / "pam.db-wal").exists() and not (tmp_path / "pam.db-shm").exists()
