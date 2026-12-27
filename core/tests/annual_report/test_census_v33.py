# v3.3 §1 census 口径单测（A-census3）：新比率六项自洽 / raw_cost_usd / 未知模型不进榜 / 热力图分位 /
# 零值隐藏 / weekend 与夜间 05:00 边界 / 新 activity 指标。
# v4.2 迁移（CONTRACT-v4.2 §1.5 / §6.4）：
#   - 项目按 git 根归并 + 剔掉「仅 1–2 次」的过客：夹具里 h1/h2/h3 落在同一个仓库的三个子目录 → 1 个项目；
#     h4 只 1 次但 token 占比 6.2% ≥ PASSERBY_TOKEN_SHARE 的豁免线 → 仍算项目；h5 / 分身（各 <2%）才是过客
#     （count = 2、passersby = 2），所以「零值隐藏」那条项目断言不再空转；
#   - `projects.top[].quotes` / `activity.busiest_day.quotes` 是新键，行里必须有；
#   - Familiar 自己的 `pam.db` 用 PAM_HOME 隔离（`parsers.iter_files` 会无条件挂它，否则读宿主真库）。
# 纪律：只用 tmp_path 造盘，不读真实 $HOME、不联网、不依赖进程环境变量。
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from pam.annual_report import census, privacy
from pam.annual_report.pricing import PriceBook
from pam.annual_report.types import Session, Usage
from tests.annual_report.project_fixtures import register_project

TZ = "Asia/Shanghai"
YEAR = 2026
UNKNOWN_MODEL = "totally-unknown-model-x"  # 价目表里没有的模型（v3.3 §8.2：按 0 价处理，不进 by_model）
KNOWN_MODEL = "claude-sonnet-4-6"
# v3.3 §0.4 禁用词黑名单里与本模块相关的几条：notes 出现任意一条即算 bug
BANNED_IN_NOTES = ("含估算", "含估算来源", "含代理价", "代理价", "置信度", "估算来源")


# ---------------------------------------------------------------- 造盘夹具


def _claude_row(kind: str, local_iso: str, *, session: str, cwd: str, side: bool = False, text: str = "",
                usage: dict | None = None, model: str = KNOWN_MODEL) -> dict:
    """一行 claude jsonl：`local_iso` 是本地时间（不带时区），落盘前换成 Z 结尾的 UTC 串。"""
    stamp = datetime.fromisoformat(local_iso).replace(tzinfo=timezone(timedelta(hours=8)))
    utc_iso = stamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    row = {"type": kind, "timestamp": utc_iso, "cwd": cwd, "sessionId": session, "entrypoint": "cli",
           "isSidechain": side}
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


def _usage(inp: int = 0, cached: int = 0, write: int = 0, out: int = 0) -> dict:
    """claude 形状的四维 usage（input / 缓存读 / 缓存写 / 输出）。"""
    return {"input_tokens": inp, "cache_read_input_tokens": cached,
            "cache_creation_input_tokens": write, "output_tokens": out}


def _write_session(home: Path, slug: str, session: str, rows: list[dict]) -> Path:
    """写一个 claude 会话文件：<home>/.claude/projects/<slug>/<session>.jsonl。"""
    path = home / ".claude" / "projects" / slug / f"{session}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")
    return path


def _scan(home: Path, **kwargs) -> dict:
    """统一入口：固定时区 + 单进程（测试只求确定，不求快）。"""
    return census.scan(home=home, year=kwargs.pop("year", YEAR), tz=TZ, workers=1, **kwargs)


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


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """一盘六会话：夜间 1 + 周末 2 + 平日 1 + 未知模型 1 + 零用量 1 + 分身 1。

    日期都是 2026-09：09-02 周三、09-03 周四、09-04 周五、09-05 周六、09-06 周日。

    v4.2：h1/h2/h3 的 cwd 是**同一个仓库**的三个子目录（`work/alpha/{cli,api,web}`，`.git` 真建在盘上）
    → 归并成 1 个项目（3 个 Session ≥ MIN_PROJECT_SESSIONS）。h4 只 1 次，但 440,000 token / 全盘 7,063,000
    = 6.2% ≥ PASSERBY_TOKEN_SHARE(2%) → 按豁免留下；h5（0 token）与 side（8,000 = 0.1%）是过客。
    手算：projects.count = 2、projects.passersby = 2、projects.excluded = 0。
    """
    root = tmp_path / "home"
    monkeypatch.setenv("PAM_AGENT_HOME", str(root))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-16T12:00:00+08:00")
    _isolate_data_dir(monkeypatch, tmp_path)
    _keep_tmp_as_project_tree(monkeypatch, tmp_path)
    alpha = _repo(root, "work/alpha", ("cli", "api", "web"))
    register_project(alpha, "Alpha", project_id="prj_census_v33_alpha")
    h4 = root / "work" / "proj-h4"
    register_project(h4, "Proj H4", project_id="prj_census_v33_h4")

    # h1 · 周三凌晨 03:42（夜间；缓存读 1000 / 缓存写 100）
    _write_session(root, "proj-h1", "h1", [
        _claude_row("assistant", "2026-09-02T03:42:11", session="h1", cwd=str(alpha / "cli"),
                    usage=_usage(inp=10_000, cached=1_000_000, write=100_000, out=5_000)),
        _claude_row("user", "2026-09-02T03:42:20", session="h1", cwd=str(alpha / "cli")),
    ])
    # h2 · 周六下午（周末）
    _write_session(root, "proj-h2", "h2", [
        _claude_row("assistant", "2026-09-05T14:00:00", session="h2", cwd=str(alpha / "api"),
                    usage=_usage(inp=2_000_000, out=200_000)),
        _claude_row("user", "2026-09-05T14:00:10", session="h2", cwd=str(alpha / "api"), text="把这个接口再跑一遍"),
        # 纯 URL / 纯代码块：清洗后是空串，绝不进 prompt_pool
        _claude_row("user", "2026-09-05T14:00:20", session="h2", cwd=str(alpha / "api"),
                    text="https://example.com/only/a/url"),
        _claude_row("user", "2026-09-05T14:00:30", session="h2", cwd=str(alpha / "api"),
                    text="```bash\n/usr/local/bin/run --flag\n```"),
    ])
    # h3 · 周日下午（周末 + 当日 token 最高）
    _write_session(root, "proj-h3", "h3", [
        _claude_row("assistant", "2026-09-06T15:00:00", session="h3", cwd=str(alpha / "web"),
                    usage=_usage(inp=3_000_000, out=300_000)),
        _claude_row("user", "2026-09-06T15:00:10", session="h3", cwd=str(alpha / "web")),
    ])
    # h4 · 周四：未知模型，token 照常进 total，但不许进 cost.by_model
    _write_session(root, "proj-h4", "h4", [
        _claude_row("assistant", "2026-09-03T10:00:00", session="h4", cwd=str(h4),
                    usage=_usage(inp=400_000, out=40_000), model=UNKNOWN_MODEL),
        _claude_row("user", "2026-09-03T10:00:10", session="h4", cwd=str(h4)),
    ])
    # h5 · 周五：一条 usage 都没有（0 token 的会话，用来验零值隐藏）
    _write_session(root, "proj-h5", "h5", [
        _claude_row("user", "2026-09-04T10:00:00", session="h5", cwd="/Users/dev/proj-h5"),
    ])
    # side · 周日凌晨 04:10 的分身（夜间 + 周末，但不算真人）
    _write_session(root, "proj-side", "side", [
        _claude_row("assistant", "2026-09-06T04:10:00", session="side", cwd="/Users/dev/proj-side", side=True,
                    usage=_usage(inp=7_000, out=1_000)),
        _claude_row("user", "2026-09-06T04:10:05", session="side", cwd="/Users/dev/proj-side", side=True),
    ])
    return root


@pytest.fixture()
def empty_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """空盘：所有分位 / 渠道都该是空数组。"""
    root = tmp_path / "empty"
    root.mkdir()
    monkeypatch.setenv("PAM_AGENT_HOME", str(root))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-16T12:00:00+08:00")
    _isolate_data_dir(monkeypatch, tmp_path)
    return root


# ---------------------------------------------------------------- 1. 三项比率自洽


def test_tokens_ratios_are_self_consistent(home: Path) -> None:
    """v3.3 §1：input_ratio + output_ratio ≈ 1（1e-3 内），四项新比率各自按公式成立，老键仍在。"""
    tokens = _scan(home)["tokens"]
    total = tokens["input"] + tokens["cached_input"] + tokens["cache_write"] + tokens["output"]
    input_side = tokens["input"] + tokens["cached_input"] + tokens["cache_write"]
    assert tokens["total"] == total
    if not tokens["available"]:
        # 第三轮 R3-16：盘面含一条只有用户消息、没有任何助手计量的会话 → 比率必须不可用而不是按完整数据硬算。
        assert tokens["status"] == "partial" and tokens["missing_sessions"] == 1
        assert all(tokens[key] is None for key in ("input_ratio", "output_ratio", "cache_hit_ratio",
                                                   "new_input_ratio", "read_ratio", "write_ratio"))
        return
    assert abs(tokens["input_ratio"] + tokens["output_ratio"] - 1.0) <= 1e-3
    assert tokens["input_ratio"] == round(input_side / total, 4)
    assert tokens["output_ratio"] == round(tokens["output"] / total, 4)
    # 缓存命中率的分母是「输入三项之和」（v3.3 口径，旧版只加 input + cached_input）
    assert tokens["cache_hit_ratio"] == round(tokens["cached_input"] / max(1, input_side), 4)
    assert tokens["new_input_ratio"] == round(tokens["input"] / total, 4)
    # 新比率不能互相矛盾：命中率 × 输入侧占比 = 缓存读占总量（缓存读 + 新输入 + 缓存写 = 输入侧）
    assert abs(tokens["cache_hit_ratio"] * (1 - tokens["output_ratio"])
               - tokens["cached_input"] / total) <= 1e-3
    # v1 老键留着兼容（数值口径不变）
    assert tokens["write_ratio"] == round(tokens["output"] / total, 4)
    assert tokens["read_ratio"] == round((tokens["cached_input"] + tokens["cache_write"]) / total, 4)


# ---------------------------------------------------------------- 2. raw_cost_usd


def test_raw_cost_is_usd_plus_savings(home: Path) -> None:
    """v3.3 §1：raw_cost_usd = usd + cache_savings_usd（无缓存原价），且不小于实付。"""
    cost = _scan(home)["cost"]
    assert math.isclose(cost["raw_cost_usd"], cost["usd"] + cost["cache_savings_usd"], abs_tol=1e-9)
    assert cost["cache_savings_usd"] > 0  # h1 有 1000 缓存读，必然有节省
    assert cost["raw_cost_usd"] > cost["usd"]


# ---------------------------------------------------------------- 3. 未知模型 + notes


def test_unknown_model_excluded_from_by_model(home: Path) -> None:
    """未知模型 token 照算进 total，但既不许进 cost.by_model，也不许带出防御性 notes。"""
    data = _scan(home)
    book = PriceBook.load()
    by_model = data["cost"]["by_model"]
    models = [row["model"] for row in by_model]
    assert KNOWN_MODEL in models
    assert UNKNOWN_MODEL not in models
    assert "unknown" not in models
    # 每一个进榜的模型都必须「真实有价」
    assert all(book.is_priced(row["model"]) for row in by_model)
    assert by_model[0]["model"] == KNOWN_MODEL  # 有价模型排序照 usd 降序
    # 未知名字 "unknown" 不是可展示的模型身份；有名字的无价模型按观测用量进入 models 榜，
    # 但 pricing_status 明确标 unpriced、usd 为 None，cost.by_model 仍只放有价模型。
    model_ids = [row["id"] for row in data["models"]]
    assert "unknown" not in model_ids and UNKNOWN_MODEL in model_ids
    assert KNOWN_MODEL in model_ids
    known_row = next(row for row in data["models"] if row["id"] == KNOWN_MODEL)
    unknown_row = next(row for row in data["models"] if row["id"] == UNKNOWN_MODEL)
    assert known_row["priced"] is True and known_row["pricing_status"] == "priced"
    assert unknown_row["priced"] is False and unknown_row["pricing_status"] == "unpriced"
    assert unknown_row["usd"] is None and unknown_row["tokens"] > 0
    # 它的 token 一分没丢：全量仍在 tokens.total 里（含未知模型那 440,000）
    assert data["tokens"]["total"] == 1_115_000 + 2_200_000 + 3_300_000 + 440_000 + 8_000
    # notes 去防御化：不含「含估算来源 / 含代理价」这类标签
    notes = " ".join(data["notes"])
    assert all(word not in notes for word in BANNED_IN_NOTES)
    # 空盘的 notes 也只有空盘提示，同样干净
    empty_notes = " ".join(_scan(home, year=2024)["notes"])
    assert all(word not in empty_notes for word in BANNED_IN_NOTES)


# ---------------------------------------------------------------- 4. 热力图分位


def test_heatmap_quantiles_reject_linear_buckets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """一天独大的盘面：P50 必须远小于峰值（线性 tokens/maxTok 分档会把它压成中档）。"""
    root = tmp_path / "spiky"
    monkeypatch.setenv("PAM_AGENT_HOME", str(root))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-16T12:00:00+08:00")
    _isolate_data_dir(monkeypatch, tmp_path)
    # 10 天各有量（2026-09-01 起连续十天）：首日 20,000，其余 1,000
    for index in range(10):
        day = f"2026-09-{index + 1:02d}"
        tokens = 20_000 if index == 0 else 1_000
        _write_session(root, f"proj-{index}", f"s{index}", [
            _claude_row("assistant", f"{day}T10:00:00", session=f"s{index}", cwd=f"/Users/dev/p{index}",
                        usage=_usage(inp=tokens)),
            _claude_row("user", f"{day}T10:00:05", session=f"s{index}", cwd=f"/Users/dev/p{index}"),
        ])
    # 再加一天 100,000 token：一天独大
    _write_session(root, "proj-spike", "spike", [
        _claude_row("assistant", "2026-03-14T10:00:00", session="spike", cwd="/Users/dev/spike",
                    usage=_usage(inp=100_000)),
        _claude_row("user", "2026-03-14T10:00:05", session="spike", cwd="/Users/dev/spike"),
    ])

    activity = _scan(root)["activity"]
    heatmap = activity["heatmap"]
    max_tokens = max(row["tokens"] for row in heatmap)
    assert max_tokens == 100_000
    quantiles = activity["heatmap_quantiles"]
    assert len(quantiles) == 4
    assert quantiles == sorted(quantiles)
    # 只对 tokens>0 的日期取分位：11 个有量日（9×1,000 + 20,000 + 100,000）
    assert quantiles[:3] == [1000, 1000, 1000]
    assert quantiles[3] == 20_000
    assert quantiles[1] * 10 < max_tokens  # 线性分档下 P50 会是 50,000；这里必须远小于峰值
    # 分位绝不是「按最大值线性切片」：线性四档会是 [25k, 50k, 75k, 90k]
    assert quantiles != [int(round(max_tokens * q)) for q in census.QUANTILES]
    assert quantiles[3] <= max_tokens
    # 空日（tokens = 0）不参与分位：盘面里 355 天是 0，分位不能因此塌成 0
    assert sum(1 for row in heatmap if row["tokens"] == 0) == 365 - 11
    assert quantiles[0] > 0


def test_heatmap_quantiles_empty_on_empty_disk(empty_home: Path) -> None:
    """空盘：heatmap_quantiles 是 []（不是四个 0），其余零值同样被隐藏。"""
    activity = _scan(empty_home)["activity"]
    assert activity["heatmap_quantiles"] == []
    assert len(activity["heatmap"]) == 365
    assert activity["night_sessions"] == 0 and activity["weekend_days"] == 0
    assert activity["median_active_day_sessions"] == 0
    assert activity["subagent_ratio"] == 0
    assert _scan(empty_home)["channels"] == []


# ---------------------------------------------------------------- 5. 零值隐藏


def test_zero_entries_are_hidden(home: Path) -> None:
    """v3.3 §0.2：0 的条目一律不输出（agents / models / projects.top / channels / badges 都过一遍）。"""
    data = _scan(home)
    # 单类渠道 → 整块隐藏（不给 100% 的假对比）
    assert data["channels"] == []
    for row in data["agents"]:
        # P2：Agent 的真实会话数就是有效度量；只有「0 会话且 0 token 且 0 美元」的空壳才隐藏。
        assert row["sessions"] > 0 or row["tokens"] > 0 or row["usd"] > 0
    for row in data["models"]:
        assert row["tokens"] > 0 or row["sessions"] > 0 or (row["usd"] or 0) > 0
    # 显式项目 2 个 —— alpha（h1/h2/h3 同根合并成 1 个）+ h4（显式登记，1 次也保留）；
    # h5 与分身未登记，只算零散活动（不计项目数），不是「过客」。
    assert data["projects"]["count"] == 2
    assert data["projects"]["passersby"] == 0
    assert data["projects"]["excluded"] == 2
    assert data["projects"]["unnamed"] == 2
    assert len(data["projects"]["top"]) == 2
    for row in data["projects"]["top"]:
        assert row["sessions"] > 0 or row["tokens"] > 0
        assert isinstance(row["quotes"], list) and row["quotes"]  # §6.4 语义素材随项目下发
    # badges 是 §4 的个人标签（badges.labels），**不套**零值隐藏：metric = 0.0 的「规律作息」是合法标签
    for row in data["badges"]:
        assert set(row) == {"id", "label", "desc", "tier", "metric"}
        assert row["label"] and row["desc"]
    assert len(data["badges"]) <= 5


def test_visible_and_hide_zero_helpers() -> None:
    """零值判据本身：0 / 0.0 / 0% / 空串 / 空容器都算「没有」；False 与 NaN 也算没有。"""
    assert census.visible(0) is False
    assert census.visible(0.0) is False
    assert census.visible("0%") is False
    assert census.visible("0.00") is False
    assert census.visible("") is False
    assert census.visible([]) is False and census.visible({}) is False
    assert census.visible(False) is False
    assert census.visible(float("nan")) is False
    assert census.visible(1) is True and census.visible(0.5) is True
    assert census.visible("12%") is True and census.visible(True) is True
    assert census.visible([0]) is True  # 容器按长度判：里面有东西就算有

    rows = [
        {"id": "zero", "tokens": 0, "usd": 0.0},
        {"id": "live", "tokens": 5, "usd": 0.0},
        {"id": "usd", "tokens": 0, "usd": 0.02},
        {"id": "nested", "share": {"a": 0}},
    ]
    assert [row["id"] for row in census.hide_zero(rows, keys=("tokens", "usd"))] == ["live", "usd"]
    # 不给 keys 时看整行所有度量：nested 的 share 全是 0 → 也要剔
    assert [row["id"] for row in census.hide_zero(rows)] == ["live", "usd"]


def test_zero_metric_labels_are_not_hidden(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """§4 的事实标签允许 metric = 0.0（`规律作息` 就是 night_share = 0）→ badges 不许套零值隐藏。"""
    root = tmp_path / "calm"
    monkeypatch.setenv("PAM_AGENT_HOME", str(root))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-16T12:00:00+08:00")
    _isolate_data_dir(monkeypatch, tmp_path)
    # 两个工作日白天的会话：夜间 0、周末 0
    _write_session(root, "proj-day", "d1", [
        _claude_row("assistant", "2026-09-02T10:00:00", session="d1", cwd="/Users/dev/proj-day",
                    usage=_usage(inp=5_000, out=500)),
        _claude_row("user", "2026-09-02T10:00:10", session="d1", cwd="/Users/dev/proj-day",
                    text="先读 CLAUDE.md 再动代码"),
    ])
    _write_session(root, "proj-day", "d2", [
        _claude_row("assistant", "2026-09-03T11:00:00", session="d2", cwd="/Users/dev/proj-day",
                    usage=_usage(inp=6_000, out=600)),
        _claude_row("user", "2026-09-03T11:00:10", session="d2", cwd="/Users/dev/proj-day",
                    text="先读 CLAUDE.md 再动代码"),
    ])
    data = _scan(root)
    assert data["activity"]["night_share"] == 0 and data["activity"]["weekend_share"] == 0
    labels = data["badges"]
    assert labels, "作息规律的白盘面也该有事实标签，不是空块"
    assert all(set(row) == {"id", "label", "desc", "tier", "metric"} for row in labels)
    # metric = 0.0 的标签必须留下来（套了 keys=("metric",) 的零值隐藏就会被误剔）
    assert any(row["metric"] == 0.0 for row in labels)
    assert any(str(row["id"]).startswith("steady_calm") for row in labels)
    # P4 的 Prompt 块同一条盘面上也有料：prompt_pool 喂得出真指令
    assert data["prompt_pool"] == ["先读 CLAUDE.md 再动代码"]


# ---------------------------------------------------------------- 6. weekend 口径


def test_weekend_share_counts_saturday_and_sunday(home: Path) -> None:
    """weekend_share = 周末 Session / 全部 Session；weekend_days = 有活的周末天数（按本地日判）。"""
    activity = _scan(home)["activity"]
    # 六个会话：周六 h2、周日 h3、周日凌晨 side（分身也算 Session）→ 3/6
    assert activity["weekend_share"] == 0.5
    assert activity["weekend_days"] == 2  # 09-05 与 09-06
    assert activity["days_active"] == 5
    assert activity["night_share"] == round(2 / 6, 4)  # 03:42 与 04:10 都在夜间窗口内


def test_night_window_ends_at_0500(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """夜间口径是本地 00:00–05:00（v3.3 §2.1）：04:59 算，05:30 不算（旧边界 05:30 已改）。"""
    root = tmp_path / "night"
    monkeypatch.setenv("PAM_AGENT_HOME", str(root))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-16T12:00:00+08:00")
    _isolate_data_dir(monkeypatch, tmp_path)
    _write_session(root, "proj-a", "a", [
        _claude_row("assistant", "2026-09-02T04:59:00", session="a", cwd="/Users/dev/pa",
                    usage=_usage(inp=10)),
        _claude_row("user", "2026-09-02T04:59:05", session="a", cwd="/Users/dev/pa"),
    ])
    _write_session(root, "proj-b", "b", [
        _claude_row("assistant", "2026-09-03T05:30:00", session="b", cwd="/Users/dev/pb",
                    usage=_usage(inp=20)),
        _claude_row("user", "2026-09-03T05:30:05", session="b", cwd="/Users/dev/pb"),
    ])
    activity = _scan(root)["activity"]
    assert activity["night_sessions"] == 1
    assert activity["night_share"] == 0.5
    assert activity["latest_night"]["local_time"] == "04:59"
    assert activity["latest_night"]["date"] == "2026-09-02"


# ---------------------------------------------------------------- 7. 新 activity 指标


def test_activity_new_metrics(home: Path) -> None:
    """busiest_day.sessions / median_active_day_sessions / subagent_ratio：口径与定义逐条对齐。"""
    activity = _scan(home)["activity"]
    busiest = activity["busiest_day"]
    # 09-06 是 token 最高的一天：h3（3,300,000）+ side（8,000）两个 Session
    assert busiest["date"] == "2026-09-06"
    assert busiest["sessions"] == 2
    assert busiest["tokens"] == 3_300_000 + 8_000
    # v4.2 §6.4：最忙日的主力项目是归并后的仓库名（h3 的 cwd = alpha/web），并带当天的语义素材
    assert busiest["project"] == privacy.project_name(str(home / "work" / "alpha"))
    assert isinstance(busiest["quotes"], list) and busiest["quotes"]
    # 5 个活跃日每天 1 个 Session（09-06 是 2 个）→ 中位数 1.0
    assert activity["median_active_day_sessions"] == 1.0
    # 6 个会话里 1 个分身
    assert activity["subagent_ratio"] == round(1 / 6, 4)
    # burst_sprinter 的比值就是这两个数：单日 / 中位
    assert busiest["sessions"] / activity["median_active_day_sessions"] == 2.0


# ---------------------------------------------------------------- 8. channels 过滤



# ---------------------------------------------------------------- 9. prompt_pool（B-themes 的原料）


def test_prompt_pool_is_clean_and_capped(home: Path) -> None:
    """顶层 prompt_pool：真人原话池，去重 / ≤120 字 / ≤200 条，纯 URL 与纯代码不留，空盘给 []。"""
    data = _scan(home)
    pool = data["prompt_pool"]
    assert isinstance(pool, list)
    assert 0 < len(pool) <= census.PROMPT_POOL_MAX
    assert all(isinstance(item, str) and 0 < len(item) <= 120 for item in pool)
    assert len(pool) == len(set(pool))  # 去重
    assert "把这个接口再跑一遍" in pool
    # 三个会话的原话都是默认那句「继续做这个」→ 只留一条，证明去重生效
    assert pool.count("继续做这个") == 1
    # 纯 URL / 纯代码块清洗后是空串，不进池
    assert all(not item.startswith("http") for item in pool)
    assert all("```" not in item and "/usr/local/bin" not in item for item in pool)
    # 池子是纯文本，不参与计数：加它之前之后 tokens / sessions / cost 的口径不变
    assert data["sessions"]["total"] == 6
    assert data["tokens"]["total"] == 1_115_000 + 2_200_000 + 3_300_000 + 440_000 + 8_000


def test_prompt_pool_empty_on_empty_disk(empty_home: Path) -> None:
    """空盘：prompt_pool 是 []，渲染侧据此整块隐藏 P4 的高频 Prompt。"""
    assert _scan(empty_home)["prompt_pool"] == []


def _channel_session(model: str, tokens: int, usd: float) -> census._ChannelSession:
    """造一个只带渠道判定与计费字段的轻量会话（census 内部形状）。

    显式把 env 置成 {}：渠道判据只读这台机器自己的配置元数据，测试不蹭进程环境变量
    （channels.classify 拿到 {} 就等于「没有可用的配置元数据」）。
    """
    session = Session(source="claude", agent="claude", session_id="s", path="/tmp/s.jsonl",
                      started_at=0.0, ended_at=0.0, usage=Usage(input=tokens), model=model)
    row = census._ChannelSession(session, usd)
    row.env = {}
    return row


def test_channels_only_when_classes_are_distinguishable() -> None:
    """判据归 channels.summarize，census 只做过滤：单类独大 → []，两类非零 → 只保留非零类别。

    两类都靠模型名自证（`:7b` → 本地、`openrouter/` 前缀 → 中转），不读这台机器的配置文件。
    """
    assert census._channels_block([]) == []
    # 全是同一类（本地）→ 一类独大，整块隐藏
    single = [_channel_session("qwen2.5:7b", 100, 0.1), _channel_session("llama3:8b", 200, 0.2)]
    assert census._channels_block(single) == []
    # 本地 + 中转 → 两类非零，可展示
    mixed = [_channel_session("qwen2.5:7b", 100, 0.0), _channel_session("openrouter/claude-sonnet-4-6", 300, 0.3)]
    rows = census._channels_block(mixed)
    assert len(rows) == 2
    assert all(row["share"] > 0 for row in rows)  # 零值类别不输出
    ids = [row["id"] for row in rows]
    assert ids == [cid for cid in ("official_subscription", "official_api", "relay", "local") if cid in ids]
    assert ids == ["relay", "local"]  # 只有这两类非零，顺序照 CHANNEL_IDS
    assert abs(sum(row["share"] for row in rows) - 1.0) < 1e-6  # 只输出非零类别，占比仍然合成 1
