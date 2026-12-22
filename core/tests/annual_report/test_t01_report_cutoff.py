"""T-01 回归：年度报告如实标注扫描开始于 ``census.generated_at``，以本次实际读到的记录为准。

全部数据为临时目录合成夹具；不读真实 HOME、不联网、不调用真实模型。
覆盖：
  1) 固定 3 行 → 9 行 Familiar 用量时序：首扫报告值 2,283,510，补入其余 6 行后重扫为 2,321,154，$3.28；
  2) 扫描起点之后、实际读取之前入账的 202 tokens 会被计入（101 + 202 = 303），文案只声称扫描开始；
  3) census 只复用 generated_at 表达扫描开始时间，并附 scan_started_at / final=false 语义；
  4) 中英文 HTML 五屏、aria 与导出源 SVG 都显示“扫描开始于…，以本次实际读到的记录为准”；
  5) 缺失 generated_at 的旧数据 / 直接 render / RPC 统一保留空值与未知提示，不拿当前时钟冒充；
  6) RPC 核对视图复用同一扫描时钟，不把它与报告落盘时间混为一谈。
"""
from __future__ import annotations

import copy
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pytest

from pam.annual_report import census, render, rpc

TZ = "Asia/Shanghai"
ZONE = timezone(timedelta(hours=8))
YEAR = 2026
FIRST_SCAN_START = "2026-12-20T16:11:00+08:00"
SECOND_SCAN_START = "2026-12-20T16:11:12+08:00"
FIRST_TOTAL = 2_283_510
SECOND_TOTAL = 2_321_154
CLAUDE_BASELINE = 2_213_603


def _epoch(text: str) -> float:
    return datetime.fromisoformat(text).timestamp()


def _familiar_db(path: Path, rows: list[tuple[int, int, float]]) -> Path:
    """最小同构 pam.db：sessions / messages / usage；rows 是 (prompt, completion, local ts)。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    try:
        con.execute(
            "CREATE TABLE sessions (session_id TEXT PRIMARY KEY, kind TEXT NOT NULL DEFAULT 'main', title TEXT, "
            "parent_id TEXT, context TEXT NOT NULL DEFAULT '{}', summary TEXT NOT NULL DEFAULT '', "
            "created_at REAL NOT NULL, updated_at REAL NOT NULL, depth INTEGER NOT NULL DEFAULT 0)"
        )
        con.execute(
            "CREATE TABLE messages (message_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL, "
            "content TEXT NOT NULL DEFAULT '', meta TEXT NOT NULL DEFAULT '{}', "
            "compacted INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL DEFAULT 0)"
        )
        con.execute(
            "CREATE TABLE usage (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, model TEXT, "
            "prompt_tokens INTEGER, completion_tokens INTEGER, ts REAL, source TEXT, estimated INTEGER, tier INTEGER)"
        )
        start, end = _epoch("2026-12-20T16:10:00.000000+08:00"), _epoch("2026-12-20T16:12:00.000000+08:00")
        con.execute("INSERT INTO sessions (session_id, created_at, updated_at) VALUES ('main', ?, ?)", (start, end))
        con.execute(
            "INSERT INTO messages (message_id, session_id, role, content, created_at) "
            "VALUES ('m1', 'main', 'user', '生成年度总结', ?)",
            (start,),
        )
        con.commit()
    finally:
        con.close()
    _append_usage(path, rows)
    return path


def _append_usage(path: Path, rows: list[tuple[int, int, float]]) -> None:
    con = sqlite3.connect(str(path))
    try:
        con.executemany(
            "INSERT INTO usage (session_id, role, model, prompt_tokens, completion_tokens, ts, source, estimated, tier) "
            "VALUES ('main', ?, 'qwen3.8-flash-next-gyro-gyro-s', ?, ?, ?, 'platform', 0, 0)",
            [("subagent" if i else "chat", prompt, completion, ts) for i, (prompt, completion, ts) in enumerate(rows)],
        )
        con.commit()
    finally:
        con.close()


def _claude_baseline(home: Path) -> None:
    """固定的 20 条 Claude Code 会话，合计 2,213,603 tokens、折合 $3.28（每轮均低于长上下文阈值）。

    3 条 Sonnet 纯输入共 533,199 tokens（$1.599597），17 条 Haiku 纯输入共 1,680,404 tokens
    （$1.680404）；精确合计 $3.280001，按 half-up 汇总为 $3.28。
    """
    folder = home / ".claude" / "projects" / "t01-cutoff"
    folder.mkdir(parents=True, exist_ok=True)
    sessions = [("claude-sonnet-4-5", 177_733)] * 3
    haiku = [98_847] * 17
    for index in range(5):
        haiku[index] += 1  # 17 × 98,847 + 5 = 1,680,404
    sessions += [("claude-haiku-4-5", tokens) for tokens in haiku]
    assert sum(tokens for _model, tokens in sessions) == CLAUDE_BASELINE
    for index in range(20):
        model, tokens = sessions[index]
        usage = {"input_tokens": tokens, "cache_read_input_tokens": 0,
                 "cache_creation_input_tokens": 0, "output_tokens": 0}
        rows = [
            {"type": "user", "timestamp": "2026-12-20T10:00:00.000Z", "cwd": "/tmp/t01-cutoff",
             "sessionId": f"claude-{index:02d}", "entrypoint": "cli", "isSidechain": False,
             "message": {"role": "user", "content": f"固定 baseline 会话 {index}"}},
            {"type": "assistant", "timestamp": "2026-12-20T10:00:01.000Z", "cwd": "/tmp/t01-cutoff",
             "sessionId": f"claude-{index:02d}", "entrypoint": "cli", "isSidechain": False,
             "message": {"id": f"msg-t01-{index:02d}", "role": "assistant", "model": model,
                         "content": [{"type": "text", "text": "完成。"}], "usage": usage}},
        ]
        (folder / f"claude-{index:02d}.jsonl").write_text(
            "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8"
        )


def _isolate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, with_claude: bool = True) -> tuple[Path, Path]:
    home = tmp_path / "agent-home"
    home.mkdir()
    data_dir = home / ".pam"
    monkeypatch.setenv("PAM_AGENT_HOME", str(home))
    monkeypatch.setenv("PAM_HOME", str(data_dir))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", FIRST_SCAN_START)
    kept = tuple(p for p in census.PROJECT_NOISE_PREFIXES if not str(tmp_path).startswith(p))
    monkeypatch.setattr(census, "PROJECT_NOISE_PREFIXES", kept)
    if with_claude:
        _claude_baseline(home)
    return home, data_dir / "pam.db"


def test_fixed_three_then_nine_usage_rows_prove_first_snapshot_and_cutoff(tmp_path, monkeypatch):
    """固定时序：首扫只读到前 3 条 chat.main（69,907）；后 6 条发生后才由显式重扫读到。

    4 条 annual_report.*（10,530）与 2 条 chat.main/chat.vet（27,114）在各次扫描之间写入，
    因此首份报告是 2,283,510，而不是最终 2,321,154；不自动重扫、不重复计同一行。
    """
    home, db = _isolate(tmp_path, monkeypatch)
    first_three = [
        (22_444, 222, _epoch("2026-12-20T16:10:50.923561+08:00")),
        (23_225, 160, _epoch("2026-12-20T16:10:56.225721+08:00")),
        (23_757, 99, _epoch("2026-12-20T16:11:00.470436+08:00")),
    ]
    later_six = [
        # 4 条 annual_report.* 子调用：semantics 2,086 + themes 1,780 + angles 2,477 + angles 4,187 = 10,530
        (2_025, 61, _epoch("2026-12-20T16:11:02.545175+08:00")),
        (1_743, 37, _epoch("2026-12-20T16:11:03.476880+08:00")),
        (2_338, 139, _epoch("2026-12-20T16:11:05.069486+08:00")),
        (3_921, 266, _epoch("2026-12-20T16:11:07.376637+08:00")),
        # 2 条主对话 / 核对：chat.main 25,388 + chat.vet 1,726 = 27,114
        (24_978, 410, _epoch("2026-12-20T16:11:11.357748+08:00")),
        (1_711, 15, _epoch("2026-12-20T16:11:12.369216+08:00")),
    ]
    _familiar_db(db, first_three)

    first = census.scan(
        home=home, year=YEAR, tz=TZ, workers=1, cache=False,
        now=datetime.fromisoformat("2026-12-20T16:11:00.900000+08:00"),
    )
    first_familiar = next(a for a in first["agents"] if a["id"] == "familiar")
    assert first["generated_at"] == FIRST_SCAN_START
    assert first["tokens"]["total"] == FIRST_TOTAL
    assert first_familiar["tokens"] == 69_907
    assert first["sessions"]["total"] == 21
    assert len(first["agents"]) == 2
    assert first["cost"]["usd"] == 3.28
    assert first["cost"]["long_context_sessions"] == 0
    assert first["cutoff"] == {
        "timestamp_field": "generated_at",
        "semantics": "scan_started_at",
        "final": False,
        "later_records": "not_guaranteed",
    }
    assert "cutoff_at" not in first and "statistics_cutoff" not in first, "截止时间只复用 generated_at"

    _append_usage(db, later_six)
    second = census.scan(
        home=home, year=YEAR, tz=TZ, workers=1, cache=False,
        now=datetime.fromisoformat("2026-12-20T16:11:12.999000+08:00"),
    )
    second_familiar = next(a for a in second["agents"] if a["id"] == "familiar")
    assert second["generated_at"] == SECOND_SCAN_START
    assert second["tokens"]["total"] == SECOND_TOTAL
    assert second_familiar["tokens"] == 107_551
    assert second["sessions"]["total"] == 21 and len(second["agents"]) == 2
    assert second["cost"]["usd"] == 3.28
    assert second["cost"]["long_context_sessions"] == 0
    assert second["tokens"]["total"] - first["tokens"]["total"] == 37_644
    assert second["cutoff"] == first["cutoff"] == census.cutoff_metadata()


def test_record_written_after_scan_start_but_read_in_scan_counts_and_copy_never_claims_a_strict_cutoff(
    tmp_path, monkeypatch,
):
    """反例：16:11:00 起点、读取前已入账 16:11:02 的 202 tokens，Familiar 实计 303。

    统计按整年读取，不按扫描起点严格截断；页面只能声称“扫描开始于…，以本次实际读到的记录为准”，
    不得声称“截至 16:11:00”或把更早的时间当作 truth 的严格截取线。
    """
    home, db = _isolate(tmp_path, monkeypatch, with_claude=False)
    _familiar_db(db, [(100, 1, _epoch("2026-12-20T16:10:50+08:00"))])  # 101 tokens
    real_collect = census._collect
    injected = {"done": False}

    def collect_with_late_row(*args, **kwargs):
        if not injected["done"]:
            injected["done"] = True
            _append_usage(db, [(200, 2, _epoch("2026-12-20T16:11:02+08:00"))])  # 202 tokens，晚于扫描起点
        return real_collect(*args, **kwargs)

    monkeypatch.setattr(census, "_collect", collect_with_late_row)
    data = census.scan(
        home=home, year=YEAR, tz=TZ, workers=1, cache=False,
        now=datetime.fromisoformat(FIRST_SCAN_START),
    )
    assert injected["done"] is True
    assert data["generated_at"] == FIRST_SCAN_START
    assert data["tokens"]["total"] == 303
    assert next(a for a in data["agents"] if a["id"] == "familiar")["tokens"] == 303
    assert data["cutoff"]["semantics"] == "scan_started_at"
    assert data["cutoff"]["final"] is False
    assert data["cutoff"]["later_records"] == "not_guaranteed"

    zh_expected = "扫描开始于 2026-12-20 16:11:00，以本次实际读到的记录为准"
    screens, labels, svgs = _visible_snapshot(render.render_html(data, {}, lang="zh"))
    assert "303" in screens["p1"]
    for key in screens:
        assert zh_expected in screens[key]
        assert zh_expected in labels[key]
        assert zh_expected in " ".join(re.sub(r"<[^>]+>", " ", svgs[key]).split())
        assert "统计截至" not in screens[key] and "截止" not in labels[key]

    en_expected = "Scan started at 2026-12-20 16:11:00; based on records actually read"
    en_screens, en_labels, _ = _visible_snapshot(render.render_html(data, {}, lang="en"))
    assert "303" in en_screens["p1"]
    for key in en_screens:
        assert en_expected in en_screens[key]
        assert en_expected in en_labels[key]
        assert "as of" not in en_screens[key].lower() and "cutoff" not in en_labels[key].lower()


def _render_fixture() -> dict:
    path = Path(__file__).with_name("fixtures") / "census_real_2026.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["generated_at"] = FIRST_SCAN_START
    data["timezone"] = TZ
    data["language"] = "zh"
    return data


def _visible_snapshot(html_text: str) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:  # noqa: BLE001 - 本机无浏览器的环境按既有测试惯例跳过
            pytest.skip(f"Chromium unavailable: {exc}")
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.set_content(html_text, wait_until="load")
        page.wait_for_function("document.querySelectorAll('#p1 svg text').length > 0")
        screens: dict[str, str] = {}
        labels: dict[str, str] = {}
        svgs: dict[str, str] = {}
        for index in range(1, 6):
            page.evaluate("n => { location.hash = '#p' + n; }", index)
            page.wait_for_function("n => document.body.dataset.card === String(n)", arg=index)
            screens[f"p{index}"] = " ".join((page.locator(f"#p{index}").text_content() or "").split())
            labels[f"p{index}"] = page.locator(f"#p{index}").get_attribute("aria-label") or ""
            svgs[f"p{index}"] = page.locator(f"#p{index} svg").evaluate(
                "el => new XMLSerializer().serializeToString(el)"
            )
        browser.close()
        return screens, labels, svgs


@pytest.mark.parametrize(
    ("lang", "expected"),
    [
        ("zh", "扫描开始于 2026-12-20 16:11:00，以本次实际读到的记录为准"),
        ("en", "Scan started at 2026-12-20 16:11:00; based on records actually read"),
    ],
)
def test_report_payload_and_all_five_screens_show_honest_scan_start_including_export_svg(lang: str, expected: str):
    """页面原文、无障碍标签与每屏用于导出 PNG 的 SVG 都出现同一句扫描起点说明。"""
    data = _render_fixture()
    before = copy.deepcopy(data)
    html_text = render.render_html(data, {}, lang=lang)
    assert data == before, "渲染不得改写调用方的 census"

    block = re.search(r'<script id="pam-wrapped-data" type="application/json">(.*?)</script>', html_text, re.S)
    payload = json.loads(block.group(1))
    assert payload["census"]["generated_at"] == FIRST_SCAN_START
    assert payload["census"]["cutoff"] == census.cutoff_metadata()
    if lang == "en":
        assert "Scan started at {time}; based on records actually read" in html_text
        assert "统计截至" not in html_text and "Data as of" not in html_text
    else:
        assert "扫描开始于 {time}，以本次实际读到的记录为准" in html_text

    screens, labels, svgs = _visible_snapshot(html_text)
    for key in screens:
        assert expected in screens[key], f"{key} 的可见文字缺少扫描起点说明"
        assert expected in labels[key], f"{key} 的无障碍标签缺少扫描起点说明"
        # 导出竖屏海报时 drawPoster() 序列化的是当前 .slide 的整个 SVG，因此扫描起点说明随之进入 PNG。
        assert expected in " ".join(re.sub(r"<[^>]+>", " ", svgs[key]).split())
        assert "统计截至" not in screens[key] and "截止" not in labels[key]


def test_missing_generated_at_stays_unknown_without_fabricating_render_time(monkeypatch):
    """旧缓存 / 手工最小 census 缺 generated_at：统一保留空值与未知文案，不拿当前时钟冒充。"""
    fixed = datetime.fromisoformat("2026-12-21T09:30:45+08:00")
    from pam.base import clock as base_clock
    monkeypatch.setattr(base_clock, "now_local", lambda zone=None: fixed)
    minimal = {"year": YEAR, "timezone": TZ, "tokens": {"total": 1000}, "sessions": {"total": 1}}

    payload = render.boot_payload(minimal, {})
    assert payload["census"]["generated_at"] == ""
    assert payload["census"]["cutoff"] == census.cutoff_metadata()
    assert "generated_at" not in minimal, "只读渲染不改调用方对象"

    zh_unknown = "扫描开始时间未记录，以本次实际读到的记录为准"
    html_text = render.render_html(minimal, {}, lang="zh")
    screens, labels, svgs = _visible_snapshot(html_text)
    for key in screens:
        assert zh_unknown in screens[key]
        assert zh_unknown in labels[key]
        assert zh_unknown in " ".join(re.sub(r"<[^>]+>", " ", svgs[key]).split())
    assert "2026-12-21" not in html_text, "渲染时钟不得被写成扫描开始时间"

    # 空态不画五屏，但必须保留 generated_at 键并显示未知提示，不出现当前钟。
    empty = {"year": YEAR, "timezone": TZ, "empty": True, "sessions": {"total": 0}, "tokens": {"total": 0}, "agents": []}
    empty_payload = render.boot_payload(empty, {})
    assert empty_payload["census"]["generated_at"] == ""
    assert empty_payload["census"]["cutoff"] == census.cutoff_metadata()
    empty_html = render.render_html(empty, {}, lang="en")
    assert "2026-12-21" not in empty_html
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"Chromium unavailable: {exc}")
        page = browser.new_page()
        page.set_content(empty_html, wait_until="load")
        page.wait_for_function("() => document.querySelector('#empty-guide:not([hidden]) .cutoff-note')")
        visible_empty = " ".join((page.locator("#empty-guide").inner_text() or "").split())
        browser.close()
    assert "Scan start time not recorded; based on records actually read" in visible_empty
    assert "generated_at" in render.boot_payload({}, {})["census"]
    assert render.boot_payload({}, {})["census"]["generated_at"] == ""


def test_direct_aggregate_without_timestamp_keeps_unknown(tmp_path, monkeypatch):
    """直接聚合缺失 generated_at 时保留空值，不能调用当前钟反向伪造采集时间。"""
    fixed = datetime.fromisoformat("2026-12-21T10:05:06+08:00")
    monkeypatch.setattr(census.clock, "now_local", lambda zone=None: fixed.astimezone(zone))
    data = census._aggregate(
        [], year=YEAR, zone=ZONE, tz_name=TZ, language="zh", generated_at="",
        files=0, bytes_=0, elapsed_ms=0, empty_note="空盘", home=tmp_path,
    )
    assert data["generated_at"] == ""
    assert data["cutoff"] == census.cutoff_metadata()


def test_rpc_cutoff_view_reuses_census_generated_at_not_report_write_time():
    """RPC 生成时间与扫描开始时间分开：cutoff.generated_at 只取 census 的值，缺失时同样为空。"""
    view = rpc._cutoff_view({"generated_at": FIRST_SCAN_START, "timezone": TZ})
    assert view == {
        **census.cutoff_metadata(),
        "generated_at": FIRST_SCAN_START,
        "timezone": TZ,
    }
    assert view["generated_at"] != "2026-12-20T16:11:10+08:00"
    assert rpc._cutoff_view({})["generated_at"] == ""
    assert rpc._cutoff_view({"generated_at": "", "timezone": TZ})["generated_at"] == ""
    assert rpc.VERIFY_HINT.count("扫描开始于 census.generated_at（本地时间）") == 1
    assert "not a strict cutoff" in rpc._TEXTS["verify_hint"]["en"]

    # RPC 回包：top-level generated_at 仍表示本次报告生成时间；旧 census 无采集时间时 cutoff 留空，
    # 不用这个报告生成时间回填，与 HTML / 空态的未知口径一致。
    out = rpc._payload(
        art={}, census={"year": YEAR, "timezone": TZ, "tokens": {"total": 1}, "sessions": {"total": 1}},
        narrative={}, angles={}, themes={}, labels=[], audit={"checked": 1, "leaks": 0}, llm="offline",
        timings={"semantics_ms": 0, "themes_ms": 0, "angles_ms": 0}, title="2026 年终总结",
        generated_at="2026-12-21T09:30:45+08:00", lang="zh",
    )
    assert out["generated_at"] == "2026-12-21T09:30:45+08:00"
    assert out["cutoff"]["generated_at"] == ""
    assert out["cutoff"] == rpc._cutoff_view({"timezone": TZ})
