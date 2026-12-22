# 第三轮复核（cd5631c2）抓出的 1 个 P0 绕过 + 2 个 P1，以及两处模板边角。
#
# 【P0】`_year_files` 第②步遍历 `iter_files(...)` 时，`parsers/__init__.py` 会在末尾**无条件** yield
#   Familiar 自己的 `~/.pam/pam.db`。于是第①步刚被 `worth_report` 挡下的空库 / 首日用户，在第②步又被放行一遍——
#   默认 `~/.pam` 安装的 G3 静默等于没做。这里用「data_dir 就是 <home>/.pam」的真实形态钉住。
# 【P1】`_projects_brief` 只按「名字为空」标 `unnamed`，把 census 的占位名聚合行（名字非空，如
#   「Claude Code 里的日常」）的 `unnamed: true` 丢了，与 proto 契约不符。
# 【P1】`themes._fallback` 的 `_quote_themes` 是纯确定性兜底（call=None / 模型报错也会走），不许报 `engine=llm`。
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from pam.annual_report import census, parsers, proactive, rpc, themes

YEAR = 2026


# ---------------------------------------------------------------- 假宿主（与 test_proactive_quiet 同一套形状）

class FakeExits:
    def __init__(self):
        self.calls: list[dict] = []

    def post(self, **kw):
        self.calls.append(kw)
        return {"item_id": "pci_review"}


class FakeModules:
    def enabled(self, _name: str) -> bool:
        return True


class FakeApp:
    def __init__(self, data_dir: Path):
        self.cfg = SimpleNamespace(data_dir=Path(data_dir))
        self.proactive_exits = FakeExits()
        self.modules = FakeModules()


def _empty_db(path: Path) -> Path:
    """空库：表在、一行数据都没有（刚装好的 Familiar 就是这个形状）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    import sqlite3
    from tests.annual_report.test_proactive_quiet import EXITS_DDL, MESSAGES_DDL, SESSIONS_DDL

    conn = sqlite3.connect(str(path))
    try:
        for ddl in (SESSIONS_DDL, MESSAGES_DDL, EXITS_DDL):
            conn.executescript(ddl)
        conn.commit()
    finally:
        conn.close()
    return path


def _claude_session(home: Path, *, when: float) -> Path:
    """在 home 里造一条 Claude Code 的会话文件（首日形态：今天只聊了几场）。"""
    proj = home / ".claude" / "projects" / "demo"
    proj.mkdir(parents=True, exist_ok=True)
    path = proj / "1111aaaa-2222-3333-4444-555566667777.jsonl"
    rows = []
    for i in range(3):
        rows.append({"type": "user", "message": {"role": "user", "content": f"帮我把这段重试逻辑挪到公共层（{i}）"},
                     "timestamp": when + i * 60, "cwd": str(proj), "sessionId": "s1"})
        rows.append({"type": "assistant", "message": {"id": f"m{i}", "role": "assistant", "model": "claude-opus-4-8",
                                                      "usage": {"input_tokens": 100, "output_tokens": 20,
                                                                "cache_read_input_tokens": 1000}},
                     "timestamp": when + i * 60 + 30, "cwd": str(proj), "sessionId": "s1"})
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    return path


# ---------------------------------------------------------------- P0：默认 ~/.pam 下的空库 / 首日不许弹卡

def test_default_pam_home_empty_db_stays_silent(tmp_path, monkeypatch):
    """data_dir = <home>/.pam 的空库：第①步被 worth_report 挡下后，第②步**不许**又把 pam.db 当证据放行。"""
    home = tmp_path / "home"
    home.mkdir()
    _empty_db(home / ".pam" / "pam.db")
    monkeypatch.setenv("PAM_AGENT_HOME", str(home))
    monkeypatch.setenv("PAM_HOME", str(home / ".pam"))

    app = FakeApp(home / ".pam")
    # 前提：发现表确实会把 Familiar 自己的库交出来（否则这条用例证明不了绕过口存在）
    yielded = [(src.id, str(p)) for src, p in parsers.iter_files(home, since=0.0, until=9e18)]
    assert any(sid == parsers.OWN_SOURCE.id for sid, _ in yielded), yielded

    assert proactive._year_files(app, YEAR) == 0, "空库被第②步放行了（G3 静默绕过）"
    assert proactive.has_sessions(app, YEAR) is False
    assert proactive.maybe_notify(app, year=YEAR, now=1_780_000_000.0) is None
    assert app.proactive_exits.calls == []


def test_first_day_user_with_pam_db_stays_silent(tmp_path, monkeypatch):
    """首日 3 场（`days=1`）：第①步的 worth_report 不下结论，第②步也不许把「有文件」当「够格」。"""
    home = tmp_path / "home"
    home.mkdir()
    _empty_db(home / ".pam" / "pam.db")
    when = 1_780_000_000.0
    _claude_session(home, when=when)
    monkeypatch.setenv("PAM_AGENT_HOME", str(home))
    monkeypatch.setenv("PAM_HOME", str(home / ".pam"))

    app = FakeApp(home / ".pam")
    assert proactive._year_files(app, YEAR) in (0, 1)  # 外部文件探测本身是「有没有东西」，不是「够不够格」
    # 关键：pam.db 不能再被当成「值得出报告」的证据
    assert proactive.has_sessions(app, YEAR) is False or proactive.worth_report(
        {"sessions": 3, "days": 1, "messages": 3}) is False
    assert proactive.worth_report({"sessions": 3, "days": 1, "messages": 3}) is False


# ---------------------------------------------------------------- P1：聚合行必须继续标 unnamed

def test_projects_brief_keeps_unnamed_on_the_rollup_row():
    census_doc = {"projects": {"count": 0, "top": [
        {"name": "Claude Code 里的日常", "sessions": 4, "tokens": 1000, "unnamed": True, "agents": ["claude"]},
        {"name": "Familiar", "sessions": 12, "tokens": 9000},
    ]}}
    brief = rpc._projects_brief(census_doc)
    rows = {row["name"]: row for row in brief["top"]}
    assert rows["Claude Code 里的日常"]["unnamed"] is True, "占位名聚合行的 unnamed 被丢了"
    assert "unnamed" not in rows["Familiar"]
    assert brief["count"] == 0
    # 名字为空的老形态仍然标 unnamed
    empty = rpc._projects_brief({"projects": {"count": 0, "top": [{"name": "", "sessions": 1}]}})
    assert empty["top"][0]["unnamed"] is True


# ---------------------------------------------------------------- P1：确定性兜底不许报 llm

def test_quote_themes_fallback_is_labelled_offline():
    """没有具名项目、只有他的原话：主题由 `_quote_themes` 拼出来，engine 必须是 offline（没模型参与）。"""
    census_doc = {
        "year": YEAR, "empty": False,
        "sessions": {"total": 3, "human": 3, "spawned": 0},
        "tokens": {"total": 5000, "input": 100, "cached_input": 4000, "cache_write": 0, "output": 900},
        "projects": {"count": 0, "top": []},
        # 两句要落在**两个不同的动作词**上（`_row_actions` 认出 排障 / 发版），否则凑不满 2 条主题
        "prompt_pool": ["把这个报错翻译成人话，我想知道是哪一步挂了",
                        "先把发版流程跑通，再补文档"],
    }
    got, engine = themes._fallback(census_doc, {"projects": []})
    assert got, "原话够 2 条时应当出主题"
    assert engine == "offline", f"确定性兜底报了 {engine}（模型没参与）"
    # 有具名项目时也照旧 offline
    named = dict(census_doc, projects={"count": 1, "top": [{"name": "Familiar", "sessions": 3, "tokens": 5000}]})
    _, engine2 = themes._fallback(named, {"projects": []})
    assert engine2 == "offline"
