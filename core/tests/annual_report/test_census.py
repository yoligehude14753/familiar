# WP-A5 census 单测：最小 claude 夹具覆盖 6 条口径（只算目标年 / human-spawned / latest_night 只取真人 /
# streak 与 busiest_day / 空盘全 0 / 契约键名清单）。
# v4.2 迁移（CONTRACT-v4.2 §1.5 / §6.4）：
#   - 计费**逐片**（`book.price_session`）：整场累计 token 大但每轮都小 → 不吃 2×；单轮真超阈值才算长上下文，
#     `cost.long_context_sessions` = 至少有一片真吃长上下文价的会话数（旧口径是「整场累计 > 阈值」）；
#   - 项目按 git 根归并 + 剔掉「仅 1–2 次」的过客（次数 < MIN_PROJECT_SESSIONS **且** token 占比
#     < PASSERBY_TOKEN_SHARE 才算过客）：夹具里 h1/h2/h3 分别落在同一个仓库的三个子目录，
#     归并成 1 个项目；另外两场各 1 次且占比 <2% → `projects.passersby`；
#   - 新增语义素材 `projects.top[].quotes` / `activity.busiest_day.quotes`（只喂语义，rpc 落盘前剥掉）；
#     `scan.cache_hit / cache_miss / skipped_sources`、`agents[].brand_id`、`models[].brand_id`。
# 纪律：只用 tmp_path 造盘，不读真实 $HOME、不联网；Familiar 自己的 pam.db 也用 PAM_HOME 指到 tmp 里隔离
# （`parsers.iter_files` 会无条件带它进来，不隔离就等于读宿主真库）。
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from pam.annual_report import census, privacy
from tests.annual_report.project_fixtures import register_project

TZ = "Asia/Shanghai"
YEAR = 2026

# v4.2 §2 的闭集（agents[].brand_id / models[].brand_id 只许取这里的值，认不出落 unknown）
AGENT_BRANDS = frozenset({
    "claude_code", "codex", "dsh", "familiar", "antigravity", "gemini_cli", "cursor", "opencode", "pi",
    "devin", "qoder", "grok", "kimi", "cline", "copilot", "codebuddy", "hermes", "openclaw", "droid",
    "workbuddy", "grok_bot", "omp", "zcode", "craft_agents", "kilo", "mimo_code",
    "muse", "windsurf", "kiro", "unknown",
})
MODEL_BRANDS = frozenset({
    "anthropic", "openai", "deepseek", "google", "xai", "moonshot", "alibaba", "meta", "mistral", "zhipu",
    "minimax", "bytedance", "cohere", "amazon", "unknown",
})

# price_book.json → models["claude-sonnet-4-6"]（USD / 1M token），本文件手算金额的唯一依据
PRICE_INPUT = 3.0
PRICE_OUTPUT = 15.0
LONG_INPUT = PRICE_INPUT * 2  # 长上下文档 threshold 200_000 的缺省放大：input ×2


def _claude_row(kind: str, local_iso: str, *, session: str, cwd: str, side: bool = False, text: str = "",
                usage: dict | None = None, entrypoint: str = "cli", model: str = "claude-sonnet-4-6") -> dict:
    """一行 claude jsonl：`local_iso` 是本地时间（不带时区），落盘前换成 Z 结尾的 UTC 串。"""
    stamp = datetime.fromisoformat(local_iso).replace(tzinfo=timezone(timedelta(hours=8)))
    utc_iso = stamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    row = {"type": kind, "timestamp": utc_iso, "cwd": cwd, "sessionId": session, "entrypoint": entrypoint,
           "isSidechain": side}
    message: dict = {"role": kind}
    if kind == "assistant":
        message["model"] = model
        message["content"] = [{"type": "text", "text": "处理完了"}]
        if usage is not None:
            message["usage"] = usage
    else:
        message["content"] = text
    row["message"] = message
    return row


def _write_session(home: Path, slug: str, session: str, rows: list[dict]) -> Path:
    """写一个 claude 会话文件：<home>/.claude/projects/<slug>/<session>.jsonl。"""
    path = home / ".claude" / "projects" / slug / f"{session}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")
    return path


def _isolate_data_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """把 Familiar 自己的数据目录指进 tmp：`parsers.iter_files` 会无条件把本机 `pam.db` 挂进每次扫描，
    不隔离就会把宿主真库的几千条 Session 混进夹具（scan_cache 也一起隔离）。"""
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))


def _keep_tmp_as_project_tree(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """摘掉「覆盖本次 tmp_path 的那条临时目录前缀」：夹具要在 tmp 下造带 `.git` 的真仓库。

    pytest 的 tmp_path 落在 /tmp（Linux）或 /private/var/folders（macOS）下，正好命中 census 的
    「临时目录不算项目」判据；前缀判据本身另在 test_projects_v33.py::test_noise_predicate_matches_each_rule
    里对真实常量逐条断言，这里只做环境适配，不放宽任何口径。
    """
    kept = tuple(p for p in census.PROJECT_NOISE_PREFIXES if not str(tmp_path).startswith(p))
    monkeypatch.setattr(census, "PROJECT_NOISE_PREFIXES", kept)


def _repo(root: Path, rel: str, subdirs: tuple[str, ...] = ()) -> Path:
    """造一个**盘上真存在**的仓库：`<root>/<rel>/.git` + 若干子目录（`_git_root` 只认 `.git` 真在不在）。"""
    base = root.joinpath(*rel.split("/"))
    (base / ".git").mkdir(parents=True, exist_ok=True)
    for sub in subdirs:
        (base / sub).mkdir(parents=True, exist_ok=True)
    return base


USER_TEXT = ("<system-reminder>当前目录 /Users/dev/proj，别乱跑</system-reminder>"
             "帮我看看这个报错，日志在 /Users/dev/proj/run.log\n"
             "```python\nraise ValueError(\"boom\")\n```\n"
             "参考 https://example.com/a/b\n"
             "报错堆栈：Traceback (most recent call last):\n  File \"x.py\", line 3, in <module>\n")


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """造一小片盘面：真人 3 天 + 1 个分身 + 1 个跨年文件，另有一条 2025 专属会话（必须被丢掉）。

    v4.2：h1/h2/h3 三个会话的 cwd 是**同一个仓库**的三个子目录（`work/alpha/{cli,api,web}`，`.git` 真建在盘上），
    所以项目口径下它们归并成 1 个项目 `Alpha`（3 个 Session ≥ MIN_PROJECT_SESSIONS）；
    `proj-side` / `proj-cross` 不是仓库、各 1 次 → 过客（`projects.passersby == 2`）。手算：
      by_project = {alpha: 3} → count 1；passersby = {proj-side: 1, proj-cross: 1} → 2；excluded = 0。
    """
    root = tmp_path / "home"
    monkeypatch.setenv("PAM_AGENT_HOME", str(root))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-16T12:00:00+08:00")
    _isolate_data_dir(monkeypatch, tmp_path)
    _keep_tmp_as_project_tree(monkeypatch, tmp_path)
    alpha = _repo(root, "work/alpha", ("cli", "api", "web"))
    register_project(alpha, "Alpha", project_id="prj_census_alpha")

    # 1) 真人 · 凌晨 03:42（latest_night 的候选）
    _write_session(root, "proj-h1", "h1", [
        _claude_row("assistant", "2026-09-02T03:42:11", session="h1", cwd=str(alpha / "cli"),
                    usage={"input_tokens": 10, "cache_read_input_tokens": 1000,
                           "cache_creation_input_tokens": 100, "output_tokens": 5, "service_tier": "priority"}),
        _claude_row("user", "2026-09-02T03:42:20", session="h1", cwd=str(alpha / "cli"), text=USER_TEXT),
        _claude_row("assistant", "2026-09-02T03:43:00", session="h1", cwd=str(alpha / "cli"),
                    usage={"input_tokens": 1, "cache_read_input_tokens": 0,
                           "cache_creation_input_tokens": 0, "output_tokens": 2}),
    ])
    # 2) 真人 · 白天，量最大（busiest_day）
    _write_session(root, "proj-h2", "h2", [
        _claude_row("assistant", "2026-09-03T10:00:00", session="h2", cwd=str(alpha / "api"),
                    usage={"input_tokens": 1_000_000, "cache_read_input_tokens": 0,
                           "cache_creation_input_tokens": 0, "output_tokens": 0}),
        _claude_row("user", "2026-09-03T10:00:10", session="h2", cwd=str(alpha / "api"), text="把这个接口再跑一遍"),
    ])
    # 3) 真人 · 白天（streak 的第三天）
    _write_session(root, "proj-h3", "h3", [
        _claude_row("assistant", "2026-09-04T11:00:00", session="h3", cwd=str(alpha / "web"),
                    usage={"input_tokens": 200, "cache_read_input_tokens": 0,
                           "cache_creation_input_tokens": 0, "output_tokens": 20}),
        _claude_row("user", "2026-09-04T11:00:10", session="h3", cwd=str(alpha / "web"), text="继续，别停"),
    ])
    # 4) 分身（isSidechain）· 04:10 更晚，但绝不许成为 latest_night
    _write_session(root, "proj-side", "side", [
        _claude_row("assistant", "2026-09-02T04:10:00", session="side", cwd="/Users/dev/proj-side", side=True,
                    usage={"input_tokens": 7, "cache_read_input_tokens": 0,
                           "cache_creation_input_tokens": 0, "output_tokens": 1}),
        _claude_row("user", "2026-09-02T04:10:05", session="side", cwd="/Users/dev/proj-side", side=True,
                    text="子 Agent 的提示词不该被当成人话"),
    ])
    # 5) 跨年文件：2025 的行不算，2026 的行算
    _write_session(root, "proj-cross", "cross", [
        _claude_row("assistant", "2025-12-31T20:00:00", session="cross", cwd="/Users/dev/proj-cross",
                    usage={"input_tokens": 999_999, "cache_read_input_tokens": 0,
                           "cache_creation_input_tokens": 0, "output_tokens": 0}),
        _claude_row("user", "2025-12-31T20:00:05", session="cross", cwd="/Users/dev/proj-cross", text="去年的话"),
        _claude_row("assistant", "2026-01-05T10:00:00", session="cross", cwd="/Users/dev/proj-cross",
                    usage={"input_tokens": 50, "cache_read_input_tokens": 0,
                           "cache_creation_input_tokens": 0, "output_tokens": 5}),
        _claude_row("user", "2026-01-05T10:00:05", session="cross", cwd="/Users/dev/proj-cross", text="今年的第一句"),
    ])
    return root


def _scan(home: Path, **kwargs) -> dict:
    """统一入口：固定时区 + 单进程（测试不求快，只求确定）。"""
    return census.scan(home=home, year=kwargs.pop("year", YEAR), tz=TZ, workers=1, **kwargs)


# ---------------------------------------------------------------- 1. 只算目标年


def test_only_target_year(home: Path) -> None:
    """2025 的行（含 999,999 input）既不进 tokens、也不进 turns / 首日。"""
    data = _scan(home)
    expected_input = 10 + 1 + 1_000_000 + 200 + 7 + 50
    assert data["tokens"]["input"] == expected_input
    assert data["tokens"]["cached_input"] == 1000
    assert data["tokens"]["cache_write"] == 100
    assert data["tokens"]["output"] == 5 + 2 + 20 + 1 + 5
    assert data["tokens"]["total"] == (expected_input + 1000 + 100 + 5 + 2 + 20 + 1 + 5)
    assert data["activity"]["first_day"] == "2026-01-05"
    assert data["year"] == YEAR
    # 不显式给 year 时按 PAM_TEST_NOW（2026-12-16）判年
    assert census.scan(home=home, tz=TZ, workers=1)["year"] == 2026


# ---------------------------------------------------------------- 2. human / spawned


def test_human_spawned_split(home: Path) -> None:
    """isSidechain 会话算 spawned；spawned = total - human。"""
    data = _scan(home)
    assert data["sessions"] == {"human": 4, "spawned": 1, "total": 5, "with_usage": 5, "estimated": 0}
    assert data["sessions"]["spawned"] == data["sessions"]["total"] - data["sessions"]["human"]
    assert data["scan"]["agents"] == ["claude"]
    assert data["agents"][0]["human"] == 4 and data["agents"][0]["sessions"] == 5


# ---------------------------------------------------------------- 3. latest_night 只取真人


def test_latest_night_is_human_only(home: Path) -> None:
    """04:10 的分身虽然更晚，凌晨原话必须是 03:42 那条真人消息，且清洗后不含路径 / 代码 / URL。"""
    night = _scan(home)["activity"]["latest_night"]
    assert night is not None
    assert night["local_time"] == "03:42"
    assert night["date"] == "2026-09-02"
    assert night["agent_id"] == "claude"
    # v4.2：项目名取 **git 根**（不是会话自己的子目录 cli），再人话化（privacy.project_name）
    alpha = home / "work" / "alpha"
    assert night["project"] == privacy.project_name(str(alpha)) == "Alpha"
    assert night["project"] != privacy.project_name(str(alpha / "cli"))
    assert night["text"].startswith("帮我看看这个报错")
    assert len(night["text"]) <= 120
    for leak in ("/Users/dev", "```", "http", "Traceback", "<system-reminder>"):
        assert leak not in night["text"]


# ---------------------------------------------------------------- 4. streak / busiest_day / 节律


def test_streak_and_busiest_day(home: Path) -> None:
    """三条真人消息落在 01-05 与 09-02..09-04：最长连续段 3 天；最忙日是 09-03。"""
    activity = _scan(home)["activity"]
    assert activity["streak_days"] == 3
    assert activity["streak_start"] == "2026-09-02"
    assert activity["streak_end"] == "2026-09-04"
    assert activity["days_active"] == 4
    assert activity["first_day"] == "2026-01-05"
    assert activity["last_day"] == "2026-09-04"
    busiest = activity["busiest_day"]
    assert busiest["date"] == "2026-09-03"
    assert busiest["tokens"] == 1_000_000
    # v4.2：项目名是归并后的仓库名（h2 的 cwd 是 alpha/api，项目是 alpha）
    assert busiest["project"] == privacy.project_name(str(home / "work" / "alpha"))
    assert busiest["agents"] == ["claude"]
    # v4.2 §6.4：最忙日也带语义素材（当天主力项目的真实首句），rpc 落盘前才剥掉
    assert isinstance(busiest["quotes"], list) and busiest["quotes"]
    assert all("/" not in text and "```" not in text for text in busiest["quotes"])
    # 节律小账：5 个会话里 2 个落在凌晨（03:42 真人与 04:10 分身），热力图与小时桶形状固定
    assert activity["night_share"] == 0.4
    assert len(activity["heatmap"]) == 365
    assert len(activity["hourly"]) == 24
    assert activity["hourly"][3] == 1 and activity["hourly"][4] == 1 and activity["hourly"][10] == 2
    assert activity["avg_user_chars"] > 0
    assert activity["longest_session_minutes"] >= 0


def test_tokens_ratios(home: Path) -> None:
    """四维口径：total 是四维之和，read/write/cache_hit 三个比值按契约公式。"""
    tokens = _scan(home)["tokens"]
    total = tokens["input"] + tokens["cached_input"] + tokens["cache_write"] + tokens["output"]
    assert tokens["total"] == total
    assert tokens["read_ratio"] == round((tokens["cached_input"] + tokens["cache_write"]) / total, 4)
    assert tokens["write_ratio"] == round(tokens["output"] / total, 4)
    assert tokens["cache_hit_ratio"] == round(tokens["cached_input"] / (tokens["cached_input"] + tokens["input"]), 4)


def test_home_does_not_leak_other_roots(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """显式给 home 时只扫这一个家目录：别处（CODEX_HOME 指向的诱饵目录）一个会话都不许混进来。"""
    decoy = tmp_path / "decoy"
    _write_session(decoy, "proj-decoy", "decoy", [
        _claude_row("assistant", "2026-09-05T10:00:00", session="decoy", cwd="/Users/dev/decoy",
                    usage={"input_tokens": 4242, "cache_read_input_tokens": 0,
                           "cache_creation_input_tokens": 0, "output_tokens": 1}),
    ])
    monkeypatch.delenv("PAM_AGENT_HOME", raising=False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(decoy / ".claude" / "projects"))
    _isolate_data_dir(monkeypatch, tmp_path)
    data = census.scan(home=home, year=YEAR, tz=TZ, workers=1)
    assert data["sessions"]["total"] == 5
    assert data["tokens"]["input"] == 10 + 1 + 1_000_000 + 200 + 7 + 50


# ---------------------------------------------------------------- 5. 空盘


def _numeric_zeroes(node, path: str = "") -> list[str]:
    """收集所有「数值但不是 0」的叶子路径（空盘必须全 0，数组允许为空）。"""
    # 结构版本号（projects.identity_schema）是格式标记，不是盘面度量；空盘也必须存在且非零。
    if path.endswith(".identity_schema"):
        return []
    bad: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            bad.extend(_numeric_zeroes(value, f"{path}.{key}" if path else key))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            bad.extend(_numeric_zeroes(value, f"{path}[{index}]"))
    elif isinstance(node, (int, float)) and not isinstance(node, bool):
        if node != 0:
            bad.append(f"{path}={node}")
    return bad


def test_empty_home_is_zeroed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """空盘：empty=true，四维 / 成本 / 会话数全 0，列表事件型字段为 null。"""
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PAM_AGENT_HOME", str(empty))
    _isolate_data_dir(monkeypatch, tmp_path)
    data = census.scan(home=empty, year=YEAR, tz=TZ, workers=1)
    assert data["empty"] is True
    assert data["sessions"]["total"] == 0
    for key in ("input", "cached_input", "cache_write", "output", "total", "read_ratio", "write_ratio",
                "cache_hit_ratio"):
        assert data["tokens"][key] == 0
    assert data["cost"]["usd"] == 0 and data["cost"]["by_model"] == []
    assert data["agents"] == [] and data["models"] == [] and data["badges"] == []
    # v3.3 的 excluded（被噪声口径剔掉的会话条数）+ v4.2 的 passersby（被「仅 1–2 次」剔掉的组数）
    # + P1 的 unnamed（名字是占位名被整条剔掉的组数），空盘都是 0
    assert {key: data["projects"][key] for key in ("count", "excluded", "passersby", "unnamed", "top")} == {
        "count": 0, "excluded": 0, "passersby": 0, "unnamed": 0, "top": []
    }
    assert data["projects"]["identity_schema"] == census.PROJECT_IDENTITY_SCHEMA
    assert isinstance(data["projects"]["registry_fingerprint"], str) and data["projects"]["registry_fingerprint"]
    # v4.2 §6.4：空盘没有任何缓存取证 / 被跳过的源
    assert data["scan"]["cache_hit"] == 0 and data["scan"]["cache_miss"] == 0
    assert data["scan"]["skipped_sources"] == 0
    assert data["keywords"] == {"top": [], "phrases": []}
    assert data["activity"]["first_day"] is None
    assert data["activity"]["last_day"] is None
    assert data["activity"]["streak_days"] == 0
    assert data["activity"]["streak_start"] is None and data["activity"]["streak_end"] is None
    assert data["activity"]["busiest_day"] is None and data["activity"]["latest_night"] is None
    assert data["activity"]["avg_user_chars"] == 0
    # year / scan.elapsed_ms / channels[].share（无数据时 official_subscription 恒为 1）/ archetype 分数
    # 是有意义的非零值，其余数值必须全 0。v5 的 censused_with 与 year 同类：它是采集口径的版本号，
    # 不是盘面度量，空盘也照样是 1（"第一版口径"）。
    checked = {key: value for key, value in data.items()
               if key not in {"year", "censused_with", "scan", "channels", "archetype"}}
    assert _numeric_zeroes(checked) == []


# ---------------------------------------------------------------- 6. 契约键名清单


CONTRACT_KEYS = {
    "schema", "year", "timezone", "language", "generated_at", "empty", "scan", "tokens", "cost", "sessions",
    "agents", "models", "projects", "channels", "activity", "keywords", "archetype", "badges", "privacy", "notes",
    # v3.3：P4 高频 Prompt 的原话池（themes.py 读顶层 prompt_pool，纯文本不参与任何比率）
    "prompt_pool",
    # P4 全量频次双路候选账本（themes.py 消费；公开视图 / 落盘由 rpc 剥离）
    "topic_evidence",
    # v5：采集与清洗口径的版本号（`census.CENSUS_VERSION`，rpc 拿它判落盘 census 还能不能复用）
    "censused_with",
    # T-01：统计截止语义；截止时间本身仍只复用 generated_at，不新增重复时间字段
    "cutoff",
    # v3：人格信号（persona_v3 / 叙事消费）
    "persona_signals",
}


def test_contract_keys(home: Path) -> None:
    """键名逐字照抄（契约 §5 + v4.2 §6.4）：顶层 20 个键、各子块键一个不少、值类型是 JSON 原生类型。

    v4.2 只**加**键不改老键：`scan.cache_hit / cache_miss / skipped_sources`、`agents[].brand_id`、
    `models[].brand_id`、`projects.passersby`、`projects.top[].quotes`、`activity.busiest_day.quotes`；
    P0-3 起再加一个取证键 `scan.blocked_sessions`（被 blocked_folders.json 整条挡掉的会话数）。
    """
    data = _scan(home)
    assert set(data) == CONTRACT_KEYS
    assert data["schema"] == "pam.annual_report.census/1"
    assert data["timezone"] == TZ and data["language"] == "zh"
    assert datetime.fromisoformat(data["generated_at"]).tzinfo is not None
    assert set(data["scan"]) == {"agents", "files", "sessions", "bytes", "elapsed_ms", "estimated_sessions",
                                "estimated_share", "estimated_tokens", "estimated_session_share",
                                # v4.2 §6.4：增量缓存的命中取证 + 被 source 护栏跳过的条数
                                "cache_hit", "cache_miss", "skipped_sources",
                                # P0-3 护栏②的取证口径：拉黑目录整条挡掉的会话数（不计 token / 条数）
                                "blocked_sessions",
                                # 唯一逻辑 Agent 读取策略：冲突 / 不可判定的来源标在 complete=false 的元数据里
                                "source_policy",
                                # 有效隐私范围绑定：屏蔽目录 / 遗忘词 / 来源策略变化使旧 census 失效
                                "privacy_fingerprint",
                                # W4-T2：远端快照水位与显式读失败状态（读失败不冒充空数据）
                                "remote_watermark", "remote_read_failed"}
    assert set(data["tokens"]) == {"input", "cached_input", "cache_write", "output", "total", "read_ratio",
                                   "measured_tokens", "measured_cached_input", "cached_input_share", "estimated_tokens", "unsplit_input",
                                   "write_ratio", "cache_hit_ratio",
                                   # v3.3 §1 新增的四项比率（六项自洽；read/write 老键只作兼容保留）
                                   "input_ratio", "output_ratio", "new_input_ratio",
                                   # W11：账单来源证据 / 四维明细
                                   "available", "reported", "status", "formula", "dimensions", "records",
                                   "sessions", "estimated_sessions", "missing_sessions", "unverified_sessions"}
    assert set(data["cost"]) == {"usd", "cache_savings_usd", "raw_cost_usd", "currency", "by_model",
                                 "price_basis", "proxy_tokens", "priced_tokens", "priced_subtotal", "priced_share",
                                 "long_context_sessions", "service_tiers",
                                 # W11：成本可用性 / 未计价模型 / 价格快照来源
                                 "available", "priced", "status", "price_source", "unpriced_tokens",
                                 "unpriced_models", "rounding", "has_priced_usage", "below_cent", "usage_tail"}
    assert data["cost"]["has_priced_usage"] is True
    assert type(data["cost"]["below_cent"]) is bool
    assert set(data["cost"]["usage_tail"]) == {"top", "usd", "below_cent"}
    assert data["cost"]["usage_tail"]["top"] == [m["id"] for m in data["models"] if m["tokens"]][:3]
    assert set(data["sessions"]) == {"human", "spawned", "total", "with_usage", "estimated"}
    # v4.2 §2：brand_id 由数据层给出（前端只查表，不许拿名字正则猜图标）
    assert set(data["agents"][0]) == {"id", "name", "brand_id", "sessions", "human", "tokens", "usd", "share"}
    assert set(data["models"][0]) == {"id", "name", "brand_id", "sessions", "tokens",
                                      "usd", "share", "priced", "pricing_status"}
    # excluded = 被噪声口径剔掉的会话条数；passersby = 被「仅 1–2 次」剔掉的组数；unnamed = 名字是占位名
    # （Project / Unknown / 未命名 / 纯数字）被整条剔掉的组数（P1 收口，都对账用）
    assert set(data["projects"]) == {"count", "excluded", "passersby", "unnamed", "top",
                                     "identity_schema", "registry_fingerprint"}
    # quotes 是只喂 semantics 的语义素材（§6.4），键必须在、值必须是真首句列表
    assert set(data["projects"]["top"][0]) == {"project_id", "name", "sessions", "tokens", "quotes", "provenance"}
    assert isinstance(data["projects"]["top"][0]["quotes"], list)
    # v3.3 §1：渠道只在能高置信区分且 ≥2 类非零时输出；这片盘面只有一类（甚至判不出）→ 整块隐藏
    assert data["channels"] == []
    assert data["activity"]["human_activity"] == {"sessions": 4, "days": 4, "messages": 4}
    assert set(data["activity"]) == {"human_activity", "days_active", "first_day", "last_day", "streak_days", "streak_start",
                                     "streak_end", "longest_session_minutes", "busiest_day", "latest_night",
                                     "night_share", "avg_user_chars", "heatmap", "hourly",
                                     # v3.3 §1 新增指标
                                     "night_sessions", "weekend_share", "weekend_days",
                                     "median_active_day_sessions", "subagent_ratio", "heatmap_quantiles"}
    # v4.2 §6.4：最忙日多带语义素材（quotes）；_project_key 这类纯内部字段出口前必须 pop 掉
    assert set(data["activity"]["busiest_day"]) == {"date", "tokens", "sessions", "turns", "project",
                                                    "agents", "quotes"}
    assert set(data["keywords"]) == {"top", "phrases"}
    assert set(data["archetype"]) == {"id", "name", "confidence", "scores", "subtag", "radar"}
    assert len(data["archetype"]["radar"]) == 4
    assert set(data["privacy"]) == {"redactions", "masked_projects"}
    assert isinstance(data["notes"], list)
    # 全部数值有限：没有 NaN / Infinity（to_json 的 allow_nan=False 也拦一道）
    payload = json.dumps(data, allow_nan=False)
    assert "NaN" not in payload and "Infinity" not in payload
    assert all(math.isfinite(row["share"]) for row in data["models"])


def test_service_tiers_and_cost_rows(home: Path) -> None:
    """priority 档被记进 service_tiers；by_model 最多 5 条、usd 与 share 都有限。"""
    data = _scan(home)
    assert data["cost"]["service_tiers"] == {"priority": 1}
    assert len(data["cost"]["by_model"]) == 1
    row = data["cost"]["by_model"][0]
    assert row["model"] == "claude-sonnet-4-6" and row["name"] == "Claude Sonnet 4.6"
    assert row["usd"] >= 0 and 0.0 <= row["share"] <= 1.0
    assert data["cost"]["usd"] > 0
    # v4.2 §1.5：1M input 那**一轮**真超 200K 阈值 → 只有 h2 这一场有长上下文切片
    assert data["cost"]["long_context_sessions"] == 1


def _billing_row(minute: int, tokens: int, *, session: str, cwd: str) -> dict:
    """一轮 assistant 回包：只有 input token（金额手算最省事），时间按分钟递增保证轮次身份互不相同。"""
    stamp = datetime(2026, 9, 2, 10, 0, 0) + timedelta(minutes=minute)
    return _claude_row("assistant", stamp.strftime("%Y-%m-%dT%H:%M:%S"), session=session, cwd=cwd,
                       usage={"input_tokens": tokens, "cache_read_input_tokens": 0,
                              "cache_creation_input_tokens": 0, "output_tokens": 0})


def test_billing_is_per_slice_not_whole_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """v4.2 §1.5：计费**逐片**，不再拿整场累计 token 猜长上下文（2,144 场被乘 2× 的根因）。

    价目（price_book.json → claude-sonnet-4-6，USD / 1M token）：input 3、output 15；
    长上下文档 threshold = 200_000，缺省放大 input ×2 = 6（output ×1.5 = 22.5）。

    A · 30 轮 × 8,000 input：整场累计 240,000 > 200,000，但每一轮只有 8,000（远低于阈值）
        → 0 片长上下文，金额 = 240,000 × 3 / 1e6 = 0.72（旧口径整场乘 2 会算成 1.44）。
    B · 单轮 250,000 input：唯一一片真超阈值 → 那一片 ×2，金额 = 250,000 × 6 / 1e6 = 1.50。
    → cost.usd = 0.72 + 1.50 = 2.22；long_context_sessions = 1（只有 B 这一场）。
    """
    root = tmp_path / "billing"
    monkeypatch.setenv("PAM_AGENT_HOME", str(root))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-16T12:00:00+08:00")
    _isolate_data_dir(monkeypatch, tmp_path)
    _write_session(root, "proj-chain", "chain", [
        _billing_row(index * 2, 8_000, session="chain", cwd="/Users/dev/chain") for index in range(30)
    ] + [_claude_row("user", "2026-09-02T11:00:00", session="chain", cwd="/Users/dev/chain",
                     text="把整条链跑一遍")])
    _write_session(root, "proj-wide", "wide", [
        _billing_row(0, 250_000, session="wide", cwd="/Users/dev/wide"),
    ])
    data = _scan(root)
    assert data["tokens"]["input"] == 240_000 + 250_000
    assert data["tokens"]["total"] == 490_000
    cost = data["cost"]
    assert cost["usd"] == pytest.approx(240_000 * PRICE_INPUT / 1e6 + 250_000 * LONG_INPUT / 1e6, abs=1e-6)
    assert cost["usd"] == pytest.approx(0.72 + 1.50, abs=1e-6)
    assert cost["long_context_sessions"] == 1
    assert len(cost["by_model"]) == 1
    assert cost["by_model"][0]["usd"] == pytest.approx(2.22, abs=1e-6)


def test_brand_ids_are_contract_closed_set(home: Path) -> None:
    """v4.2 §2：brand_id 由数据层给出，必须落在闭集里（Harness 与模型家族严格分离，前端只查表）。"""
    data = _scan(home)
    agent = data["agents"][0]
    assert agent["id"] == "claude" and agent["brand_id"] == "claude_code"  # §2.1 agent 键 claude
    model = data["models"][0]
    assert model["id"] == "claude-sonnet-4-6" and model["brand_id"] == "anthropic"  # §2.2 claude-* 家族
    assert all(row["brand_id"] in AGENT_BRANDS for row in data["agents"])
    assert all(row["brand_id"] in MODEL_BRANDS for row in data["models"])
    # 认不出也只能落 unknown，绝不回退成空串（前端靠 brand_id 查图标表）
    assert all(row["brand_id"] for row in list(data["agents"]) + list(data["models"]))


def test_scan_cache_hit_miss_is_second_scan_evidence(home: Path) -> None:
    """v4.2 §6.4：`scan.cache_hit / cache_miss` 是二次扫描提速的取证口径（冷缓存全 miss，热缓存全 hit）。"""
    cold = _scan(home)["scan"]
    assert cold["cache_hit"] == 0
    assert cold["cache_miss"] == cold["files"] == 5
    warm = _scan(home)["scan"]
    assert warm["cache_hit"] == warm["files"] == 5
    assert warm["cache_miss"] == 0
    # 命中缓存不许改变聚合结果：会话数与 token 与冷扫描逐位相同
    again = _scan(home)
    assert again["sessions"]["total"] == 5
    assert again["tokens"]["total"] == _scan(home)["tokens"]["total"]


def test_projects_merge_subdirs_and_drop_passersby(home: Path) -> None:
    """显式注册的项目按根合并子目录；未注册的 cwd 只算零散活动，不成为项目。

    手算：h1/h2/h3 同属已注册的 `work/alpha`（三个子目录）→ 1 个项目、3 场；
    side / cross 没注册，哪怕各有 cwd 也只是零散记录：excluded=2、unnamed=2、passersby 保留兼容恒 0。
    """
    data = _scan(home)
    projects = data["projects"]
    assert census.MIN_PROJECT_SESSIONS == 3
    assert projects["count"] == 1
    assert projects["passersby"] == 0
    assert projects["excluded"] == 2
    assert projects["unnamed"] == 2
    assert projects["count"] == len(projects["top"])
    row = projects["top"][0]
    assert row["name"] == privacy.project_name(str(home / "work" / "alpha")) == "Alpha"
    assert row["sessions"] == 3
    # token = h1(1118) + h2(1,000,000) + h3(220)：跨年文件的 2025 行不算
    assert row["tokens"] == 1_118 + 1_000_000 + 220
    # 三个子目录的名字一个都不许单独成项目
    assert not {row["name"]} & {"Cli", "Api", "Web"}
    assert projects["top"][0]["quotes"]  # 语义素材：真首句


def test_chunks_split_by_source() -> None:
    """并行分块：同源文件切成 5 元组（源, 路径, 年, 时区, 缓存库），进程池才拿得到完整参数。

    v4.2 §6.1：第 5 位是 `scan_cache` 的库路径（按字符串传进子进程，连接不许跨进程共享）。
    """
    from pam.agent_ingest.sources import BY_ID
    source = BY_ID["claude"]
    jobs = census._chunks([(source, Path(f"/tmp/{i}.jsonl")) for i in range(9)], 2, 2026, TZ, "/tmp/cache.sqlite")
    assert all(len(job) == 5 for job in jobs)
    assert all(job[2] == 2026 and job[3] == TZ for job in jobs)
    assert all(job[4] == "/tmp/cache.sqlite" for job in jobs)
    assert sum(len(job[1]) for job in jobs) == 9


def test_main_writes_json(home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """命令行：写 JSON + 打印摘要，exit 0。"""
    out = tmp_path / "census.json"
    code = census.main(["--home", str(home), "--year", str(YEAR), "--tz", TZ, "--out", str(out), "--workers", "1"])
    assert code == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["year"] == YEAR and data["sessions"]["total"] == 5
    printed = capsys.readouterr().out
    # v4.2 §3.2：「会话」是用户可见文本的禁用词，摘要里改叫 `Session`
    assert "Session 5" in printed and TZ in printed
