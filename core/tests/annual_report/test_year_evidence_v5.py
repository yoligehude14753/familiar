# 第 4 轮收口（P0）：`_year_files` 第②步（外部源盘面）从「**文件在就算有**」改成「**轻量解析 + 同一个
# `worth_report` 门槛**」。
#
# 实跑抓到的绕过：`iter_files` 已经按 `since`（当年 1-1）**按 mtime 剪枝**，于是一句 `if _usable(...): return 1`
# 就被两种假证据骗过去：
#   ① 2025 的旧文件被 `cp -p` / 编辑器 / 同步工具**改写了 mtime**（内容仍是 2025，`year=2026` 解析出来 0 条）；
#   ② 2026 的**残渣文件**（只有 system / 工具回显、0 条他的话）。
# 这两种盘面都不该弹「要不要出你的年度总结」。收口后的判据是：
#   命中候选 → `parsers.parse_file(src, path, year=2026)` 真解析（解析器按**事件本地年**过滤）→
#   数出与自家库同口径的三项（有他的话的场数 / 不同本地日数 / 他的话总句数）→ 过 `worth_report`
#   → 真才 `return 1`；假就**继续看下一个文件**（小文件可能是残渣，有货的可能在后面）。
#   解析在预算里做：最多 MAX_PROBE_FILES（24）个文件 / 最多 MAX_PROBE_MS（800ms）。
#
# 纪律：**真文件、真解析器**（一处都不 mock `parsers.parse_file`）；mtime 用 `os.utime` 显式设定；
# 日期一律按本地时区造（与 `_year_bounds` / `date(...,'localtime')` 同一把尺，任何机器时区下自洽）；
# 假宿主只提供 cfg.data_dir / proactive_exits / modules 三件，不碰真 $HOME、不碰真库。
from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from pam.annual_report import familiar_context, parsers, proactive

YEAR = 2026
NOW = 1_780_000_000.0  # 2026-05-29（本地）：只用来钉年份，与既有 proactive 测试同一把尺
CWD = "/tmp/demo-project"  # 会话里的工作目录：只是造盘面用的假路径


# ---------------------------------------------------------------- 假宿主（与 test_proactive_quiet 同一套形状）

class FakeExits:
    """假的主动出口：按公开签名收 post(...)，逐次记下来（`calls == []` 就是「一条都没发」）。"""

    def __init__(self, ret=None):
        self.calls: list[dict] = []
        self.ret = {"item_id": "pci_year_evidence"} if ret is None else ret

    def post(self, **kw):
        self.calls.append(kw)
        return dict(self.ret)


class FakeModules:
    def enabled(self, _name: str) -> bool:
        return True


class FakeCfg:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.language = "zh"


class FakeApp:
    def __init__(self, data_dir: Path):
        self.cfg = FakeCfg(data_dir)
        self.proactive_exits = FakeExits()
        self.modules = FakeModules()


def _app(tmp_path: Path) -> FakeApp:
    return FakeApp(tmp_path / "data")


# ---------------------------------------------------------------- 造真文件（Claude Code 的 jsonl 形态）

def _at(year: int, month: int, day: int, hour: int = 10, minute: int = 0) -> float:
    """某年某天某一点（本地时区）：跨年用例要能把 2025 的内容写得整整齐齐。"""
    return datetime(year, month, day, hour, minute).timestamp()


def _user_row(sid: str, text: str, at: float) -> dict:
    return {"type": "user", "message": {"role": "user", "content": text},
            "timestamp": at, "cwd": CWD, "sessionId": sid}


def _assistant_row(sid: str, at: float, tag: str) -> dict:
    return {"type": "assistant",
            "message": {"id": tag, "role": "assistant", "model": "claude-opus-4-8",
                        "content": [{"type": "text", "text": "好，我看一下"}],
                        "usage": {"input_tokens": 120, "output_tokens": 24,
                                  "cache_read_input_tokens": 800}},
            "timestamp": at, "cwd": CWD, "sessionId": sid}


def _chat_rows(sid: str, *, first: float, messages: int, year: int = YEAR) -> list[dict]:
    """一场有来有回的对话：`messages` 句他的话 + 每句后面一条回复（回复不该被当成他的话）。

    `year` 只影响行内时间戳（2025 / 2026 两种盘面都靠它造），mtime 另外由 `_write` 显式设定。
    """
    rows: list[dict] = []
    for i in range(messages):
        rows.append(_user_row(sid, f"第 {i + 1} 句：把这段重试逻辑挪到公共层", first + i * 60))
        rows.append(_assistant_row(sid, first + i * 60 + 30, f"{sid}-{i}"))
    return rows


def _residue_rows(sid: str, *, first: float) -> list[dict]:
    """残渣文件：只有 system / 工具回显，0 条他的话（Claude Code 中断 / 只跑了一次命令就关掉的样子）。"""
    return [
        {"type": "system", "content": "session started", "timestamp": first,
         "cwd": CWD, "sessionId": sid},
        _assistant_row(sid, first + 5, f"{sid}-only"),
        # tool_result 不是他的原话（`common.text_of` 只收 text / input_text / output_text）
        {"type": "user", "message": {"role": "user",
                                     "content": [{"type": "tool_result", "content": "总用量 0"}]},
         "timestamp": first + 6, "cwd": CWD, "sessionId": sid},
    ]


def _write(home: Path, name: str, rows: list[dict], *, mtime: float) -> Path:
    """把 rows 写成 `<home>/.claude/projects/demo/<name>`，并把 mtime 钉在 mtime（`cp -p` 的那一手）。"""
    proj = home / ".claude" / "projects" / "demo"
    proj.mkdir(parents=True, exist_ok=True)
    path = proj / name
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    os.utime(path, (mtime, mtime))
    return path


@pytest.fixture
def home(tmp_path, monkeypatch):
    """假家目录 + 两条桩：`PAM_AGENT_HOME` 指向它（发现表只在这个 home 下找），护栏清单钉空。"""
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("PAM_AGENT_HOME", str(h))
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "data"))  # 别让本机真库混进来
    monkeypatch.setattr(familiar_context, "collect",
                        lambda app: SimpleNamespace(blocked_dirs=(), sources_disabled=()))
    return h


def _candidates(home: Path) -> list[str]:
    """发现表当年真的会把这些文件交出来（证明 mtime 剪枝放行了它们——老逻辑就是在这里 `return 1`）。"""
    since, until = proactive._year_bounds(YEAR)
    return sorted(p.name for _src, p in parsers.iter_files(home, since=since, until=until))


# ================================================================ ① 2025 的内容 + 2026 的 mtime

def test_last_year_content_with_this_year_mtime_is_not_evidence(home, tmp_path):
    """2025 的 3 场跨天对话（行内时间戳全在 2025），mtime 被改成 2026 → 一条都不算，静默。

    `cp -p` / 编辑器 / 同步工具都会留下这种盘面：文件"看起来是今年的"，内容一条今年的都没有。
    """
    for i, day in enumerate([(3, 1), (3, 2), (3, 5)]):
        _write(home, f"old-{i}.jsonl", _chat_rows(f"s{i}", first=_at(2025, *day), messages=2, year=2025),
               mtime=_at(YEAR, 6, 1))

    # 前提：mtime 剪枝确实放行了它们（否则这条用例证明不了「文件在就 return 1」的绕过口）
    assert _candidates(home) == ["old-0.jsonl", "old-1.jsonl", "old-2.jsonl"]

    app = _app(tmp_path)
    assert proactive._year_files(app, YEAR) == 0, "2025 的内容被当成了 2026 的证据"
    assert proactive.has_sessions(app, YEAR) is False
    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None
    assert app.proactive_exits.calls == []


# ================================================================ ② 2026 的残渣文件

def test_this_year_residue_files_are_not_evidence(home, tmp_path):
    """2026 的残渣文件（只有 system / 工具回显、0 条他的话）→ 静默，一条都不发。"""
    for i, day in enumerate([(4, 8), (4, 9), (4, 9)]):
        _write(home, f"residue-{i}.jsonl", _residue_rows(f"r{i}", first=_at(YEAR, *day)),
               mtime=_at(YEAR, 4, 9))

    assert len(_candidates(home)) == 3

    app = _app(tmp_path)
    assert proactive._year_files(app, YEAR) == 0, "残渣文件被当成了证据"
    assert proactive.has_sessions(app, YEAR) is False
    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None
    assert app.proactive_exits.calls == []


# ================================================================ ③ 2026 正常盘面：真推一条

@pytest.mark.parametrize("lang", ["en", "zh"])
def test_three_sessions_on_two_days_five_messages_pushes(home, tmp_path, lang):
    """3 场 / 2 个不同日期 / 5 句他的话（跨天）→ `_year_files()==1` 且 `maybe_notify` 真推一条。"""
    _write(home, "s0.jsonl", _chat_rows("s0", first=_at(YEAR, 3, 1), messages=2), mtime=_at(YEAR, 3, 1))
    _write(home, "s1.jsonl", _chat_rows("s1", first=_at(YEAR, 3, 2), messages=2), mtime=_at(YEAR, 3, 2))
    _write(home, "s2.jsonl", _chat_rows("s2", first=_at(YEAR, 3, 2, 14), messages=1), mtime=_at(YEAR, 3, 2))

    app = _app(tmp_path)
    app.cfg.language = lang
    assert proactive._year_files(app, YEAR) == 1
    assert proactive.has_sessions(app, YEAR) is True

    item = proactive.maybe_notify(app, year=YEAR, now=NOW)

    assert item is not None and item["item_id"] == "pci_year_evidence"
    assert len(app.proactive_exits.calls) == 1  # 唯一出口仍是 post，且只发一条
    call = app.proactive_exits.calls[0]
    assert call["kind"] == proactive.KIND
    assert call["origin"] == f"annual_report:{YEAR}"
    assert call["exit"] == "suggest" and call["payload"] == {"year": YEAR}
    assert call["topic"] == (f"{YEAR} Year in Review" if lang == "en" else f"{YEAR} 年度报告")


# ================================================================ ④ 单日 3 场：跨天是必要条件

def test_three_sessions_on_a_single_day_stay_quiet(home, tmp_path):
    """单日 3 场、6 句他的话（days=1）→ 静默：一天之内再热闹也看不出「这一年」（与 worth_report 同口径）。"""
    for i in range(3):
        _write(home, f"one-day-{i}.jsonl", _chat_rows(f"d{i}", first=_at(YEAR, 7, 4, 9 + i), messages=2),
               mtime=_at(YEAR, 7, 4))

    app = _app(tmp_path)
    assert proactive._year_files(app, YEAR) == 0, "单日 3 场被放行了（跨天是必要条件）"
    # 同一组数字走 `worth_report` 也是 False：两处口径必须一致
    assert proactive.worth_report({"sessions": 3, "days": 1, "messages": 6}) is False
    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None
    assert app.proactive_exits.calls == []


# ================================================================ ⑤ 前面全是残渣、第七个才有货

def test_residue_prefix_does_not_veto_the_rest(home, tmp_path):
    """前 6 个是残渣、第 7 个起才有货 → 仍然 `==1`：假证据只跳过它自己，不许一条否掉整年。"""
    for i in range(6):
        _write(home, f"a-junk-{i}.jsonl", _residue_rows(f"j{i}", first=_at(YEAR, 5, 1 + i % 3)),
               mtime=_at(YEAR, 5, 20))
    # 第 7 / 8 个才是真对话（排序在 a-* 之后）：单看第 7 个还没跨够门槛，第 8 个补齐 → 累计口径过线
    _write(home, "b-good-0.jsonl", _chat_rows("g0", first=_at(YEAR, 5, 21), messages=3), mtime=_at(YEAR, 5, 21))
    _write(home, "b-good-1.jsonl", _chat_rows("g1", first=_at(YEAR, 5, 22), messages=2), mtime=_at(YEAR, 5, 22))

    app = _app(tmp_path)
    assert _candidates(home)[:6] == [f"a-junk-{i}.jsonl" for i in range(6)]
    assert proactive._year_files(app, YEAR) == 1, "前面几个残渣把后面真的证据一起否掉了"
    assert proactive.has_sessions(app, YEAR) is True


# ================================================================ ⑥ 预算：40 个残渣也不许拖住登录

def test_forty_residue_files_stay_within_the_probe_budget(home, tmp_path, monkeypatch):
    """40 个残渣文件 → 预算内返回 0（只断言「没拖住」，不断言精确毫秒），解析次数不超过文件数上限。"""
    for i in range(40):
        _write(home, f"residue-{i:02d}.jsonl", _residue_rows(f"z{i}", first=_at(YEAR, 8, 1)),
               mtime=_at(YEAR, 8, 1))
    assert len(_candidates(home)) == 40

    # 只数「真解析被叫了几次」：包一层转发，解析器本身还是真的（不 mock parse_file）
    real = proactive._file_evidence
    seen: list[str] = []

    def counting(src, path, year):
        seen.append(str(path))
        return real(src, path, year)

    monkeypatch.setattr(proactive, "_file_evidence", counting)
    app = _app(tmp_path)

    started = time.perf_counter()
    got = proactive._year_files(app, YEAR)
    elapsed = time.perf_counter() - started

    assert got == 0
    assert len(seen) == proactive.MAX_PROBE_FILES, f"预算没生效：解析了 {len(seen)} 个文件"
    assert elapsed < 2.0, f"40 个文件的探测花了 {elapsed:.2f}s（登录那一拍被拖住了）"
    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None
    assert app.proactive_exits.calls == []


def test_probe_budget_constants_are_documented_and_sane():
    """两个预算常量就在模块里、值能被人一眼看懂（文件数封顶 + 毫秒封顶）。"""
    assert proactive.MAX_PROBE_FILES == 24
    assert proactive.MAX_PROBE_MS == 800.0
    assert proactive.MAX_PROBE_FILES > 0 and proactive.MAX_PROBE_MS > 0


# ================================================================ ⑦ 屏蔽目录 / 关掉的源照旧不算

def test_goods_under_blocked_dir_stay_quiet(home, tmp_path, monkeypatch):
    """屏蔽文件夹里的真对话不算（沿用 `guard_lists`）：屏蔽了就不该为它问一句「要不要出总结」。"""
    for i, day in enumerate([(3, 1), (3, 2), (3, 5)]):
        _write(home, f"blocked-{i}.jsonl", _chat_rows(f"b{i}", first=_at(YEAR, *day), messages=2),
               mtime=_at(YEAR, 3, 5))
    monkeypatch.setattr(familiar_context, "collect",
                        lambda app: SimpleNamespace(blocked_dirs=(str(home) + "/",), sources_disabled=()))

    app = _app(tmp_path)
    assert proactive._year_files(app, YEAR) == 0
    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None
    assert app.proactive_exits.calls == []


@pytest.mark.parametrize("key", ["claude", "agent:claude"])  # 表内 id 与 observation 的 source 两种写法都认
def test_goods_from_a_disabled_source_stay_quiet(home, tmp_path, monkeypatch, key):
    """数据源页关掉的源里的真对话不算（`sources_disabled` 里存哪种名字都认）。"""
    for i, day in enumerate([(3, 1), (3, 2), (3, 5)]):
        _write(home, f"disabled-{i}.jsonl", _chat_rows(f"c{i}", first=_at(YEAR, *day), messages=2),
               mtime=_at(YEAR, 3, 5))
    monkeypatch.setattr(familiar_context, "collect",
                        lambda app: SimpleNamespace(blocked_dirs=(), sources_disabled=(key,)))

    app = _app(tmp_path)
    assert proactive._year_files(app, YEAR) == 0
    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None
    assert app.proactive_exits.calls == []
