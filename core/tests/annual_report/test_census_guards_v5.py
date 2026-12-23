# P0-2 / P0-3 的护栏单测（CONTRACT v4.2 §6.2 的四重护栏落到 census 的那一层）。
#
# P0-2 源 ID 错配（真实 Core 上外部 Agent 被静默清零）：
#   真实 `app.ingest.sources()` 的 source 是 ingest 目录名 `agent.claude_code` / `agent.codex` / `files`，
#   而 `Session.source` 是 **parser 的 source.id**（`claude` / `codex` / `opencode` / `pi`）。旧的白名单直比
#   → 真实 Core 上 claude / codex 全被判成「没开」。现在钉住三件事：
#     ① `sources_disabled` 已归一成 parser id（`agent.claude_code → claude`，`agent.cursor → cursor + cursor_db`）；
#     ② census 走**黑名单**：只挡 `sources_disabled` 里的源，**没登记的解析器默认放行**（新加一家不用改护栏）；
#     ③ `ingest_all_off` 为真时只剩 familiar 自己（它是宿主本体，永不被源开关挡）。
#
# P0-3 拉黑目录 / 遗忘词真泄漏：
#   旧实现只把拉黑目录排除出 `by_project`，那条 Session 照样计 token / 费用，`user_texts` 照样进
#   `corpus / prompt_pool / latest_night.text`，`excluded_cwds` 还会被解析成展示名，`ctx.forgotten` 在 census 里
#   根本没有调用点。现在钉住：拉黑目录里的会话**整条跳过**（不计账、不入池、`scan.blocked_sessions` 单列），
#   四个入池口（`prompt_pool` / `projects.top[].quotes` / `activity.latest_night.text` / `corpus`）都过 `ctx.scrub`。
#
# 纪律：只用 tmp_path 造盘，不读真实 $HOME、不联网、不起进程池（workers=1）；`ctx=None` 时行为与本轮之前一致。
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from pam.annual_report import census, familiar_context
from pam.annual_report.types import Session, Usage
from tests.annual_report.project_fixtures import register_project

TZ = "Asia/Shanghai"
YEAR = 2026
MODEL = "claude-sonnet-4-6"

# 夹具里的敏感内容：这些字符串**一个都不许**出现在产物 JSON 里（拉黑目录 / 遗忘词）
BLOCKED_DIR_NAME = "薪酬复核"
BLOCKED_SENTENCE = "把薪酬复核对账表发给财务。"
PATH_BLOCKED_SENTENCE = "这段原话属于拉黑的那条会话文件。"
FORGOTTEN = "前任"
FORGOTTEN_SENTENCE = "我前任叫张三。"
CLEAN_SENTENCE = "今天把年终报告写完。"

# 真实 Core 的 `app.ingest.sources()` 行形状（ingest_sources 全表，一行一个 dict）：
#   agent.claude_code / agent.cursor / files —— 与 parser 的 source.id（claude / cursor / pi）**不是一套命名**。
INGEST_ROWS = [
    {"source": "agent.claude_code", "platform": "core", "origin": "agent_runtime:claude", "read_enabled": 1},
    {"source": "agent.cursor", "platform": "core", "origin": "agent_runtime:cursor", "read_enabled": 0},
    {"source": "files", "platform": "core", "origin": "import:files", "read_enabled": 1},
]
INGEST_ALL_OFF_ROWS = [
    {"source": "agent.claude_code", "platform": "core", "read_enabled": 0},
    {"source": "agent.cursor", "platform": "core", "read_enabled": 0},
]

FORGET_SCHEMA = """
CREATE TABLE forget_block(term TEXT NOT NULL, label TEXT NOT NULL DEFAULT '',
                          exclude TEXT NOT NULL DEFAULT '[]', created_at REAL NOT NULL DEFAULT 0);
"""


# ---------------------------------------------------------------- FamiliarContext 夹具（真 collect()）


class _DB:
    """只读替身：familiar_context 与 mem/forget_block 都只读 `all()` 这一个方法。"""

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def all(self, sql: str, params: tuple = ()) -> list[dict]:
        return [dict(row) for row in self._conn.execute(sql, tuple(params or ())).fetchall()]


def _app(data_dir: Path, conn: sqlite3.Connection, rows: list[dict], *, on: bool = True) -> SimpleNamespace:
    """假 app：只带本模块会软探测的那几个属性（形状与真 App 一致：cfg.data_dir / db.all / ingest.on+sources）。"""
    return SimpleNamespace(
        cfg=SimpleNamespace(data_dir=str(data_dir)),
        db=_DB(conn),
        ingest=SimpleNamespace(on=lambda: on, sources=lambda: [dict(r) for r in rows]),
    )


def _ctx(data_dir: Path, *, rows: list[dict] = INGEST_ROWS, on: bool = True,
         blocked: tuple[str, ...] = (), forgotten: tuple[str, ...] = ()) -> familiar_context.FamiliarContext:
    """造一份 FamiliarContext：走**真的** `familiar_context.collect()` —— blocked_folders.json / forget_block 表 /
    ingest 行都是真读盘路径（不手搓 FamiliarContext，否则护栏的取数那一层没被测到）。"""
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "blocked_folders.json").write_text(json.dumps(list(blocked), ensure_ascii=False), encoding="utf-8")
    conn = sqlite3.connect(data_dir / "pam.db")
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(FORGET_SCHEMA)
        for term in forgotten:
            conn.execute("INSERT INTO forget_block(term) VALUES(?)", (term,))
        conn.commit()
        return familiar_context.collect(_app(data_dir, conn, rows, on=on))
    finally:
        conn.close()


# ---------------------------------------------------------------- 造盘夹具


def _local_utc(local_iso: str) -> str:
    """本地时间（不带时区）→ claude jsonl 里的 Z 结尾 UTC 串（口径与各 parser 一致：本地年过滤）。"""
    stamp = datetime.fromisoformat(local_iso).replace(tzinfo=timezone(timedelta(hours=8)))
    return stamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _usage(inp: int = 0, cached: int = 0, write: int = 0, out: int = 0) -> dict:
    """claude 形状的四维 usage。"""
    return {"input_tokens": inp, "cache_read_input_tokens": cached,
            "cache_creation_input_tokens": write, "output_tokens": out}


def _claude_row(kind: str, local_iso: str, *, session: str, cwd: str, text: str = "",
                usage: dict | None = None, model: str = MODEL) -> dict:
    """一行 claude jsonl（type=user|assistant + message.{role,content,usage}）。"""
    row = {"type": kind, "timestamp": _local_utc(local_iso), "cwd": cwd, "sessionId": session,
           "entrypoint": "cli", "isSidechain": False}
    message: dict = {"role": kind}
    if kind == "assistant":
        message["model"] = model
        message["content"] = [{"type": "text", "text": "好"}]
        if usage is not None:
            message["usage"] = usage
    else:
        message["content"] = text or "继续做这个"
    row["message"] = message
    return row


def _write_claude(home: Path, slug: str, session: str, rows: list[dict]) -> Path:
    """<home>/.claude/projects/<slug>/<session>.jsonl（parser source.id = claude）。"""
    path = home / ".claude" / "projects" / slug / f"{session}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")
    return path


def _write_pi(home: Path, session: str, local_iso: str, *, cwd: str, text: str = "先看这段再改",
              inp: int = 4_000, out: int = 400) -> Path:
    """<home>/.pi/agent/sessions/<slug>/<session>.jsonl（parser source.id = pi，**没有**在 ingest_sources 登记过）。"""
    stamp = _local_utc(local_iso)
    rows = [
        {"type": "session", "id": session, "cwd": cwd, "timestamp": stamp},
        {"type": "message", "timestamp": stamp, "message": {"role": "user", "content": text}},
        {"type": "message", "timestamp": stamp,
         "message": {"role": "assistant", "model": MODEL, "content": [{"type": "text", "text": "好"}],
                     "usage": {"input_tokens": inp, "output_tokens": out}}},
    ]
    path = home / ".pi" / "agent" / "sessions" / f"--{session}--" / f"{session}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")
    return path


def _write_cursor(home: Path, session: str, local_iso: str, *, text: str = "cursor 的问题") -> Path:
    """<home>/.cursor/projects/<x>/agent-transcripts/<x>/<session>.jsonl（parser source.id = cursor）。"""
    stamp = _local_utc(local_iso)
    rows = [
        {"role": "user", "timestamp": stamp, "message": {"content": [{"type": "text", "text": text}]}},
        {"role": "assistant", "timestamp": stamp, "message": {"content": [{"type": "text", "text": "好"}]}},
    ]
    path = home / ".cursor" / "projects" / session / "agent-transcripts" / session / f"{session}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")
    return path


def _repo(root: Path, rel: str, subdirs: tuple[str, ...] = ()) -> Path:
    """造一个盘上真存在的仓库：`<root>/<rel>/.git`（`_git_root` 只认 `.git` 真在不在）+ 若干子目录。"""
    base = root.joinpath(*rel.split("/"))
    (base / ".git").mkdir(parents=True, exist_ok=True)
    for sub in subdirs:
        (base / sub).mkdir(parents=True, exist_ok=True)
    return base


def _sandbox(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str) -> Path:
    """固定时钟 + 单机隔离：家目录指进 tmp、Familiar 真库与增量缓存一起隔离、tmp 下的仓库仍算项目。"""
    root = tmp_path / name
    monkeypatch.setenv("PAM_AGENT_HOME", str(root))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-16T12:00:00+08:00")
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    # pytest 的 tmp_path 落在 /tmp（Linux）或 /private/var/folders（macOS），正好命中 census 的「临时目录不算项目」；
    # 前缀判据本身在 test_projects_v33.py 里对真实常量逐条断言，这里只摘掉覆盖本次 tmp_path 的那一条（不放宽口径）。
    kept = tuple(p for p in census.PROJECT_NOISE_PREFIXES if not str(tmp_path).startswith(p))
    monkeypatch.setattr(census, "PROJECT_NOISE_PREFIXES", kept)
    return root


def _scan(home: Path, ctx: object | None = None) -> dict:
    """统一入口：固定时区 + 单进程 + 关掉增量缓存（测试只求确定，不求快）。"""
    return census.scan(home=home, year=YEAR, tz=TZ, workers=1, ctx=ctx, cache=False)


# ---------------------------------------------------------------- 1. sources_disabled 的归一（P0-2 根因那一层）


def test_sources_disabled_is_normalized_to_parser_source_ids(tmp_path):
    """`agent.claude_code` 归一成 parser 的 `claude`；`agent.cursor` 连 `cursor_db` 一起挡；`files` 原样留着。

    旧写法 `sources_enabled` 仍然是 ingest 原样 id（`allows_path` 拿它跟 ingest id 比，兼容老调用方）。
    """
    ctx = _ctx(tmp_path / "data")
    assert ctx.sources_disabled == ("cursor", "cursor_db")
    assert ctx.sources_enabled == ("agent.claude_code", "files")  # 老字段口径不变
    assert ctx.ingest_all_off is False
    # 反证：没登记的 pi 既不在黑名单也不在白名单（census 侧按「默认放行」处理）
    assert "pi" not in ctx.sources_disabled and "claude" not in ctx.sources_disabled


def test_ingest_all_off_covers_master_switch_and_all_rows_disabled(tmp_path):
    """`on()` 为假 → 全关，已登记源全进 sources_disabled；已登记源非空却一条都没开 → 也是全关。"""
    off = _ctx(tmp_path / "off", on=False)
    assert off.ingest_all_off is True
    assert off.sources_enabled == ()
    assert {"claude", "cursor", "cursor_db"} <= set(off.sources_disabled)

    rows_off = _ctx(tmp_path / "rows", rows=INGEST_ALL_OFF_ROWS)
    assert rows_off.ingest_all_off is True
    assert rows_off.sources_disabled == ("claude", "cursor", "cursor_db")


def test_new_mac_non_agent_sources_disabled_are_not_all_off(tmp_path):
    """新装 Mac：ingest 行只有 mac.mail / mac.safari_history 且 read_enabled=0，尚无 agent.* 行。
    非 Agent 源不参与「Agent 全关」判断，也不进 sources_disabled（不能误连坐设备源）。"""
    rows = [
        {"source": "mac.mail", "platform": "mac", "read_enabled": 0},
        {"source": "mac.safari_history", "platform": "mac", "read_enabled": 0},
    ]
    ctx = _ctx(tmp_path / "mac-new", rows=rows)
    assert ctx.ingest_all_off is False
    assert ctx.sources_disabled == ()
    assert ctx.sources_enabled == ()


def test_no_registered_source_is_not_read_as_all_off(tmp_path):
    """一条源都没登记 / 宿主没有 ingest 这一层 → **不许**判成全关：真实 Core 在 ingest_sources 空表时
    把整年清零，正是 P0-2 要绝掉的那类静默事故（判不了就别喊全关）。"""
    empty = _ctx(tmp_path / "empty", rows=[])
    assert empty.ingest_all_off is False
    assert empty.sources_disabled == () and empty.sources_enabled == ()
    assert familiar_context.collect(None).ingest_all_off is False
    assert familiar_context.collect(object()).ingest_all_off is False


# ---------------------------------------------------------------- 2. census 的黑名单语义（P0-2）


def _session(source: str, sid: str, *, cwd: str = "/Users/dev/demo", inp: int = 1_000, out: int = 100) -> Session:
    """一条够用的 Session（直接喂 `_aggregate`，绕开盘面：这一条测的是护栏判断本身）。"""
    return Session(source=source, agent=source, session_id=sid, path=f"/Users/dev/sessions/{sid}.jsonl",
                   started_at=datetime(2026, 9, 2, 10, 0, tzinfo=ZoneInfo(TZ)).timestamp(), ended_at=0.0,
                   usage=Usage(input=inp, output=out), cwd=cwd, model=MODEL, human=True, turns=1,
                   user_texts=["把这段跑一遍"])


def _aggregate(sessions: list[Session], ctx: object | None, home: Path) -> dict:
    return census._aggregate(sessions, year=YEAR, zone=ZoneInfo(TZ), tz_name=TZ, language="zh",
                             generated_at="2026-12-16T12:00:00+08:00", files=1, bytes_=1, elapsed_ms=1,
                             empty_note="空盘", home=home, ctx=ctx)


def test_blacklist_keeps_claude_and_pi_drops_cursor_and_spares_familiar(tmp_path):
    """`agent.claude_code read_enabled=1` / `agent.cursor read_enabled=0` / `files read_enabled=1`，
    外加一个**没登记**的 `pi`：claude 与 pi 保留、cursor 被剔、familiar 保留（fixture 名称就是真实行格式）。"""
    ctx = _ctx(tmp_path / "data")
    sessions = [_session("claude", "c1"), _session("cursor", "u1"), _session("pi", "p1"),
                _session("familiar", "f1")]
    data = _aggregate(sessions, ctx, tmp_path / "home")

    assert data["scan"]["agents"] == ["claude", "familiar", "pi"]  # cursor 不在，pi 默认放行
    assert data["sessions"]["total"] == 3
    assert data["scan"]["skipped_sources"] == 1
    assert data["scan"]["blocked_sessions"] == 0
    # 条数与 token 自洽：被剔的 cursor 一分没进账
    assert data["sessions"]["human"] + data["sessions"]["spawned"] == data["sessions"]["total"]
    assert data["tokens"]["total"] == 3 * 1_100


def test_ingest_all_off_leaves_only_familiar(tmp_path):
    """全关（总开关关着）：除 familiar 自己以外全跳过；它是宿主本体，关外部源不该关掉自己的年终。"""
    ctx = _ctx(tmp_path / "data", on=False)
    sessions = [_session("claude", "c1"), _session("cursor", "u1"), _session("pi", "p1"),
                _session("familiar", "f1")]
    data = _aggregate(sessions, ctx, tmp_path / "home")

    assert data["scan"]["agents"] == ["familiar"]
    assert data["sessions"]["total"] == 1
    assert data["scan"]["skipped_sources"] == 3
    assert data["tokens"]["total"] == 1_100


def test_guards_off_when_ctx_is_none(tmp_path):
    """护栏没触发（独立模式 ctx=None）：一个源都不挡，行为与本轮之前完全一致（不放宽也不收紧）。"""
    sessions = [_session("claude", "c1"), _session("cursor", "u1"), _session("pi", "p1")]
    data = _aggregate(sessions, None, tmp_path / "home")

    assert data["scan"]["agents"] == ["claude", "cursor", "pi"]
    assert data["sessions"]["total"] == 3
    assert data["scan"]["skipped_sources"] == 0 and data["scan"]["blocked_sessions"] == 0
    assert data["tokens"]["total"] == 3 * 1_100


# ---------------------------------------------------------------- 3. 盘面端到端：源开关（P0-2 真实路径）


def test_disabled_source_is_skipped_end_to_end(tmp_path, monkeypatch):
    """盘面端到端：claude / pi / cursor 三个真文件 → `agent.cursor read_enabled=0` 只挡 cursor，
    claude 与没登记的 pi 照常进账（旧白名单在这份真实 Core 上是 0 条）。"""
    root = _sandbox(monkeypatch, tmp_path, "home")
    repo = _repo(root, "work/sources", ("cli", "api"))
    _write_claude(root, "proj-sources", "c1", [
        _claude_row("assistant", "2026-09-02T10:00:00", session="c1", cwd=str(repo / "cli"),
                    usage=_usage(inp=10_000, out=1_000)),
        _claude_row("user", "2026-09-02T10:00:10", session="c1", cwd=str(repo / "cli"), text="先跑一遍测试"),
    ])
    _write_claude(root, "proj-sources", "c2", [
        _claude_row("assistant", "2026-09-03T11:00:00", session="c2", cwd=str(repo / "api"),
                    usage=_usage(inp=2_000, out=200)),
        _claude_row("user", "2026-09-03T11:00:10", session="c2", cwd=str(repo / "api"), text="接口再收一层"),
    ])
    _write_cursor(root, "cur1", "2026-09-04T10:00:00")
    _write_pi(root, "pi1", "2026-09-05T10:00:00", cwd=str(repo / "api"))

    plain = _scan(root)
    assert plain["scan"]["agents"] == ["claude", "cursor", "pi"]
    assert plain["scan"]["skipped_sources"] == 0 and plain["sessions"]["total"] == 4

    data = _scan(root, _ctx(tmp_path / "data"))
    assert data["scan"]["agents"] == ["claude", "pi"]  # cursor 被 agent.cursor read_enabled=0 剔掉
    # 第三轮 R2-04：关闭来源在发现阶段直接剪枝，零目录/元数据访问；skipped_sources 按禁用 parser 配置计数（cursor 两源）。
    assert data["scan"]["skipped_sources"] == 2
    assert data["scan"]["blocked_sessions"] == 0
    assert data["sessions"]["total"] == 3
    # claude 那两份文件的 13,200 token 一分没丢；cursor 那条（估算）没进账
    assert data["tokens"]["total"] == 13_200 + 4_400


# ---------------------------------------------------------------- 4. 盘面端到端：拉黑目录（P0-3）

ALPHA_TOKENS = 11_000 + 2_200 + 3_300  # alpha 三条会话的 token 之和（拉黑目录那两条一分都不许算进来）
BLOCKED_TOKENS = 550_000  # 拉黑仓库里那条大额会话
PATH_BLOCKED_TOKENS = 700_000  # 会话文件路径被拉黑的那条


@pytest.fixture()
def leak_home(tmp_path, monkeypatch):
    """一盘五会话：alpha 三条（真项目）+ 拉黑仓库里一条（敏感目录名 + 凌晨原话 + 大额 token）
    + 会话文件路径被拉黑的一条（cwd 是可见目录，只有 path 命中）。"""
    root = _sandbox(monkeypatch, tmp_path, "leak-home")
    alpha = _repo(root, "work/alpha", ("cli", "api", "web"))
    register_project(alpha, "Alpha", project_id="prj_guards_alpha")
    pay = _repo(root, f"work/{BLOCKED_DIR_NAME}", ("cli",))
    session_slug = "proj-blocked"

    _write_claude(root, "proj-alpha", "h1", [
        _claude_row("assistant", "2026-09-02T03:10:00", session="h1", cwd=str(alpha / "cli"),
                    usage=_usage(inp=10_000, out=1_000)),
        _claude_row("user", "2026-09-02T03:10:20", session="h1", cwd=str(alpha / "cli"),
                    text="先把核对脚本补齐再睡。"),
    ])
    _write_claude(root, "proj-alpha", "h2", [
        _claude_row("assistant", "2026-09-03T14:00:00", session="h2", cwd=str(alpha / "api"),
                    usage=_usage(inp=2_000, out=200)),
        _claude_row("user", "2026-09-03T14:00:10", session="h2", cwd=str(alpha / "api"), text="接口再收一层"),
    ])
    _write_claude(root, "proj-alpha", "h3", [
        _claude_row("assistant", "2026-09-04T15:00:00", session="h3", cwd=str(alpha / "web"),
                    usage=_usage(inp=3_000, out=300)),
        _claude_row("user", "2026-09-04T15:00:10", session="h3", cwd=str(alpha / "web"), text="页面标题换成中文"),
    ])
    # 拉黑仓库（cwd 在它下面）：凌晨 04:50 —— 没有护栏时它会是 latest_night 的赢家
    _write_claude(root, "proj-pay", "b1", [
        _claude_row("assistant", "2026-09-05T04:50:00", session="b1", cwd=str(pay / "cli"),
                    usage=_usage(inp=500_000, out=50_000)),
        _claude_row("user", "2026-09-05T04:50:20", session="b1", cwd=str(pay / "cli"),
                    text=BLOCKED_SENTENCE),
    ])
    # 只有会话文件路径被拉黑（cwd 是另一个可见目录）
    _write_claude(root, session_slug, "b2", [
        _claude_row("assistant", "2026-09-06T09:00:00", session="b2", cwd="/Users/dev/visible",
                    usage=_usage(inp=700_000)),
        _claude_row("user", "2026-09-06T09:00:10", session="b2", cwd="/Users/dev/visible",
                    text=PATH_BLOCKED_SENTENCE),
    ])
    return root, alpha, pay, root / ".claude" / "projects" / session_slug


def test_blocked_folder_session_is_dropped_whole(tmp_path, leak_home):
    """拉黑目录里的会话**整条**跳过：目录名 / 原话 / token / 条数 / 项目 / latest_night / prompt_pool 全不出现。"""
    root, _alpha, pay, blocked_files = leak_home
    ctx = _ctx(tmp_path / "data", blocked=(str(pay), str(blocked_files)))
    data = _scan(root, ctx)
    blob = json.dumps(data, ensure_ascii=False)

    # ① 全 JSON 序列化后搜不到那个目录名与那两句原话
    assert BLOCKED_DIR_NAME not in blob
    assert BLOCKED_SENTENCE.strip("。") not in blob
    assert PATH_BLOCKED_SENTENCE.strip("。") not in blob
    # ② 不计账：token / 条数只剩 alpha 那三条
    assert data["scan"]["blocked_sessions"] == 2
    # 默认上下文明文关闭 Cursor 两个 parser；发现阶段不读其目录，按禁用配置记 2。
    assert data["scan"]["skipped_sources"] == 2
    assert data["sessions"]["total"] == 3
    assert data["tokens"]["total"] == ALPHA_TOKENS
    # ③ 项目段：只有 alpha 一个项目，拉黑目录连 excluded 都不进（连名字都不许出现）
    assert data["projects"]["count"] == 1
    assert data["projects"]["excluded"] == 0
    assert [row["name"] for row in data["projects"]["top"]] == ["Alpha"]  # privacy.project_name 人话化
    assert BLOCKED_DIR_NAME not in json.dumps(data["projects"], ensure_ascii=False)
    # ④ 凌晨原话是 alpha 的 03:10，不是被拉黑那条 04:50
    night = data["activity"]["latest_night"]
    assert night is not None
    assert night["text"] == "先把核对脚本补齐再睡。"
    assert night["project"] == "Alpha"
    assert BLOCKED_SENTENCE.strip("。") not in json.dumps(night, ensure_ascii=False)
    # ⑤ Prompt 池 / 语义素材里也没有
    assert all(BLOCKED_SENTENCE.strip("。") not in item for item in data["prompt_pool"])
    quotes = [q for row in data["projects"]["top"] for q in row["quotes"]]
    assert quotes and all(BLOCKED_DIR_NAME not in q and BLOCKED_SENTENCE.strip("。") not in q for q in quotes)

    # ⑥ 反证：没有护栏时它们本该全部进账（否则上面那些「搜不到」是空转）
    plain = _scan(root)
    assert plain["scan"]["blocked_sessions"] == 0
    assert plain["sessions"]["total"] == 5
    assert plain["tokens"]["total"] == ALPHA_TOKENS + BLOCKED_TOKENS + PATH_BLOCKED_TOKENS
    assert plain["activity"]["latest_night"]["text"] == BLOCKED_SENTENCE
    # 无 ctx 时护栏不生效（敏感原话仍进池），但 cwd 名称永远不再被当成项目身份。
    assert BLOCKED_SENTENCE.strip("。") in json.dumps(plain, ensure_ascii=False)
    assert plain["projects"]["count"] == 1
    assert BLOCKED_DIR_NAME not in json.dumps(plain["projects"], ensure_ascii=False)
    assert plain["cost"]["usd"] > data["cost"]["usd"]


def test_guards_off_keeps_previous_behaviour_on_same_disk(tmp_path, leak_home):
    """同一盘面、ctx=None：护栏一条都不触发，行为与本轮之前一致（拉黑目录照常进账、照常出展示名）。"""
    root, _alpha, _pay, _blocked = leak_home
    plain = _scan(root)
    blob = json.dumps(plain, ensure_ascii=False)

    assert plain["scan"]["blocked_sessions"] == 0 and plain["scan"]["skipped_sources"] == 0
    assert plain["sessions"]["total"] == 5
    assert BLOCKED_SENTENCE.strip("。") in blob  # 没有 ctx 就没有遗忘词 / 拉黑护栏
    # 没有 ctx 时敏感原话会进池（护栏确实没生效）；但只有已登记的 alpha 是项目，
    # 未注册的拉黑目录 / visible 只是零散记录，连 cwd 名称都不能上项目榜。
    assert plain["projects"]["count"] == 1
    assert [row["name"] for row in plain["projects"]["top"]] == ["Alpha"]
    assert BLOCKED_DIR_NAME not in json.dumps(plain["projects"], ensure_ascii=False)


# ---------------------------------------------------------------- 5. 遗忘词（P0-3 的 scrub 调用点）


def test_forgotten_terms_never_reach_any_product(tmp_path, monkeypatch):
    """含遗忘词的原话：`prompt_pool` / `latest_night.text` / `projects.top[].quotes` 里 0 出现，
    而且**按句**丢——同一段里的干净句子照常留下。"""
    root = _sandbox(monkeypatch, tmp_path, "forgotten-home")
    beta = _repo(root, "work/beta", ("cli", "api"))
    register_project(beta, "Beta", project_id="prj_guards_forgotten_beta")
    _write_claude(root, "proj-beta", "f1", [
        _claude_row("assistant", "2026-09-07T03:20:00", session="f1", cwd=str(beta / "cli"),
                    usage=_usage(inp=10_000, out=1_000)),
        _claude_row("user", "2026-09-07T03:20:10", session="f1", cwd=str(beta / "cli"),
                    text=f"{FORGOTTEN_SENTENCE}{CLEAN_SENTENCE}"),
    ])
    _write_claude(root, "proj-beta", "f2", [
        _claude_row("assistant", "2026-09-08T10:00:00", session="f2", cwd=str(beta / "api"),
                    usage=_usage(inp=2_000, out=200)),
        _claude_row("user", "2026-09-08T10:00:10", session="f2", cwd=str(beta / "api"), text="明天把资料补齐"),
    ])
    _write_claude(root, "proj-beta", "f3", [
        _claude_row("assistant", "2026-09-09T11:00:00", session="f3", cwd=str(beta / "api"),
                    usage=_usage(inp=3_000, out=300)),
        _claude_row("user", "2026-09-09T11:00:10", session="f3", cwd=str(beta / "api"), text="资料按周归档"),
    ])

    data = _scan(root, _ctx(tmp_path / "data", forgotten=(FORGOTTEN,)))
    blob = json.dumps(data, ensure_ascii=False)

    assert FORGOTTEN not in blob and "张三" not in blob  # 产物全序列化里 0 出现
    assert data["prompt_pool"] and all(FORGOTTEN not in item and "张三" not in item for item in data["prompt_pool"])
    night = data["activity"]["latest_night"]
    assert night is not None and FORGOTTEN not in night["text"] and "张三" not in night["text"]
    quotes = [q for row in data["projects"]["top"] for q in row["quotes"]]
    assert quotes and all(FORGOTTEN not in q and "张三" not in q for q in quotes)
    # 按句丢：同一段里的干净句子还在（整段丢掉就不是这个结果了）
    assert any(CLEAN_SENTENCE in item for item in data["prompt_pool"])
    assert night["text"] == CLEAN_SENTENCE
    # 关键词（corpus 的产物）里也没有
    assert FORGOTTEN not in json.dumps(data["keywords"], ensure_ascii=False)

    # 反证：同一盘面不设护栏时它会一路进产物（上面那些断言才有意义）
    plain = _scan(root)
    assert any(FORGOTTEN in item for item in plain["prompt_pool"])
    assert FORGOTTEN in plain["activity"]["latest_night"]["text"]


def test_device_switch_in_scope_and_legacy_rpc_key(monkeypatch):
    from pam.annual_report import rpc
    a, b = SimpleNamespace(), SimpleNamespace(sources_disabled_devices=(("agent.cursor_db", "win-a"),))
    assert census.privacy_scope_fingerprint(a) != census.privacy_scope_fingerprint(b)
    monkeypatch.setattr(rpc, '_module', lambda name: SimpleNamespace())
    assert rpc._scope_key(a) != rpc._scope_key(b)
