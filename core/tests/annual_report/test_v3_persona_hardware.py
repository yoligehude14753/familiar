"""Familiar 2026 年报 v3：人格展示层（persona_v3）与双态硬件卡（hardware_v3）单测。

覆盖：
  - census.persona_signals 确定性统计：扫描线并行峰值、单日项目/Agent、同项目切换、
    深夜本地模型、细节偏差 / 自动化原话、收藏默认 0；
  - 六类人格判定与防误判护栏（仅晚睡不判深夜部署师、无收藏不判囤货家、只分工不判试飞员、
    稀疏用户诚实降级且不使用预览样例数字）；
  - 历史 v33 census 无 persona_signals 时的可核实信号提取与缺席不硬凑；
  - hardware_v3 本地态重叠任务区间合并去重计时、字段核验与 Plan B ideal 推荐、
    LLM 文案校验与回退；
  - 真实 v33 census（local / hf-r01 / U02 / user_62de70c1）只读冒烟。
"""
from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from pam.annual_report import census, channels, hardware_v3, persona_v3
from pam.annual_report.types import ProjectIdentity, ProjectIdentityProvenance, Session, Usage

REAL_V33_ROOT = Path("/Users/yoligehude/Downloads/_pm_deliverable_assets/_annual_report/demo/v33_users/users")

ALL_SIGNAL_KEYS = (
    "peak_parallel_agents", "max_daily_projects", "max_daily_agents", "multi_agent_project_days",
    "same_project_tool_switches", "local_model_sessions", "local_model_nights", "night_local_hours",
    "detail_review_hits", "detail_review_projects", "workflow_automation_hits", "workflow_projects",
    "workflow_max_project_days", "collection_items", "collection_plugins",
)


def _signals(**overrides) -> dict:
    base = {key: 0 for key in ALL_SIGNAL_KEYS}
    base["night_local_hours"] = [0, 0, 0, 0, 0]
    base.update(overrides)
    return base


def _census(*, days_active: int = 40, sessions_total: int = 120, agents: int = 3, models: int = 3,
            projects: int = 6, tokens_total: int = 50_000_000_000, night_share: float = 0.1,
            subagent_ratio: float = 0.1, prompt_pool: list[str] | None = None,
            persona_signals: dict | None = None, **overrides) -> dict:
    data = {
        "schema": "pam.annual_report.census/1",
        "year": 2026,
        "timezone": "Asia/Shanghai",
        "language": "zh",
        "empty": False,
        "tokens": {"total": tokens_total, "input": tokens_total // 2,
                   "cached_input": tokens_total // 3, "cache_write": 0,
                   "output": tokens_total - tokens_total // 2 - tokens_total // 3},
        "sessions": {"human": max(1, sessions_total - 10), "spawned": max(0, sessions_total - max(1, sessions_total - 10)),
                     "total": sessions_total},
        "agents": [{"id": f"a{i}", "name": f"Agent {i}", "sessions": 10, "tokens": 1000, "usd": 0.1, "share": 1 / max(1, agents)}
                   for i in range(agents)],
        "models": [{"id": f"model-{i}", "name": f"Model {i}", "sessions": 10, "tokens": 1000, "usd": 0.1, "share": 1 / max(1, models)}
                   for i in range(models)],
        "projects": {"count": projects, "top": [{"project_id": f"p{i}", "name": f"Project {i}", "sessions": 20, "tokens": 1000}
                                               for i in range(min(5, projects))]},
        "channels": [{"id": "official_subscription", "share": 1.0, "usd": 1.0}],
        "activity": {
            "days_active": days_active,
            "night_share": night_share,
            "night_sessions": max(0, round(sessions_total * night_share)),
            "subagent_ratio": subagent_ratio,
            "hourly": [0] * 24,
            "heatmap": [],
            "latest_night": {"date": "2026-09-02", "local_time": "01:30", "agent": "Agent 0",
                             "project": "Project 0", "text": "继续"},
        },
        "keywords": {"top": [], "phrases": []},
        "prompt_pool": list(prompt_pool or []),
        "badges": [],
    }
    if persona_signals is not None:
        data["persona_signals"] = persona_signals
    data.update(overrides)
    return data


def _assert_persona_shape(persona: dict) -> None:
    assert set(persona) == {"id", "matched", "name", "art", "line", "copy", "facts", "evidence", "engine"}
    assert persona["engine"] in {"llm", "deterministic"}
    assert isinstance(persona["facts"], list) and len(persona["facts"]) <= 2
    for row in persona["facts"]:
        assert isinstance(row, list) and len(row) == 2 and all(isinstance(x, str) and x for x in row)
    assert persona_v3.fullwidth_len(persona["copy"]) <= 80
    assert set(persona["evidence"]) >= {"scores", "signals", "reason"}
    assert set(persona["evidence"]["scores"]) == set(persona_v3.PERSONA_ORDER)


# ---------------------------------------------------------------- 六类人格判定


@pytest.mark.parametrize("expected,signals,meta,extra", [
    ("MULTI_WINDOW",
     _signals(peak_parallel_agents=4, max_daily_projects=6, max_daily_agents=4,
              multi_agent_project_days=5, same_project_tool_switches=1),
     {"agents": 4, "models": 3, "projects": 8, "days_active": 60, "sessions_total": 200},
     {}),
    ("NIGHT_DEPLOY",
     _signals(local_model_sessions=9, local_model_nights=6, night_local_hours=[1, 4, 3, 0, 0]),
     {"agents": 2, "models": 2, "projects": 3, "days_active": 30, "sessions_total": 80, "night_share": 0.35},
     {}),
    ("DIGITAL_COLLECTOR",
     _signals(collection_items=386, collection_plugins=52),
     {"agents": 1, "models": 1, "projects": 2, "days_active": 25, "sessions_total": 60},
     {}),
    ("DETAIL_REVIEWER",
     _signals(detail_review_hits=8, detail_review_projects=4),
     {"agents": 1, "models": 1, "projects": 3, "days_active": 30, "sessions_total": 80},
     {}),
    ("WORKFLOW_BUILDER",
     _signals(workflow_automation_hits=10, workflow_projects=3, workflow_max_project_days=6),
     {"agents": 1, "models": 1, "projects": 3, "days_active": 40, "sessions_total": 120},
     {}),
    ("TOOL_EXPLORER",
     _signals(same_project_tool_switches=8),
     {"agents": 3, "models": 3, "projects": 2, "days_active": 30, "sessions_total": 80},
     {}),
])
def test_six_personas_match_expected(expected, signals, meta, extra):
    data = _census(persona_signals=signals, **meta, **extra)
    persona = persona_v3.build_persona(data)
    _assert_persona_shape(persona)
    assert persona["id"] == expected, persona["evidence"]
    assert persona["matched"] is True
    assert persona["name"] == persona_v3.PERSONA_META[expected]["name"]
    assert persona["art"] == persona_v3.PERSONA_META[expected]["art"]
    # 命中类的分数必须最高且达标
    scores = persona["evidence"]["scores"]
    assert scores[expected] == max(scores.values())
    assert scores[expected] >= 0.6


# ---------------------------------------------------------------- 防误判护栏


def test_late_night_alone_never_becomes_night_deploy():
    """仅夜间活跃 / 晚睡：没有本地模型深夜会话交叉，绝不判深夜部署师。"""
    data = _census(
        days_active=60, sessions_total=180, night_share=0.85,
        persona_signals=_signals(local_model_sessions=0, local_model_nights=0,
                                 night_local_hours=[0, 0, 0, 0, 0]),
    )
    data["activity"]["night_sessions"] = 150
    data["activity"]["hourly"] = [20, 25, 30, 25, 20] + [0] * 19
    result = persona_v3.classify_persona(data)
    assert result["id"] != "NIGHT_DEPLOY"
    assert result["matched"] is False
    assert result["id"] == persona_v3.OBSERVED_ID and result["art"] == "neutral"
    assert result["scores"]["NIGHT_DEPLOY"] < 0.5
    persona = persona_v3.build_persona(data)
    assert persona["matched"] is False and persona["id"] == "OBSERVED_HABIT"
    assert persona["facts"] == [["活跃天数", "60 天"], ["用过 AI Agent", "3 款"]]
    assert "37 晚" not in persona["copy"]


def test_without_authorized_collection_never_becomes_collector():
    """没有已授权收藏源（默认 0），即使工具/项目很多也不判数字囤货家。"""
    data = _census(days_active=80, sessions_total=300, agents=5, models=5, projects=20,
                   persona_signals=_signals(collection_items=0, collection_plugins=0))
    result = persona_v3.classify_persona(data)
    assert result["id"] != "DIGITAL_COLLECTOR"
    assert result["scores"]["DIGITAL_COLLECTOR"] < 0.5
    # 即便原话池里全是“收藏/保存”字样，也不把浏览或缓存算成收藏
    data2 = _census(days_active=80, sessions_total=300, agents=5, models=5, projects=20,
                    prompt_pool=["收藏了这个页面", "保存一下插件"], persona_signals=_signals())
    assert persona_v3.classify_persona(data2)["id"] != "DIGITAL_COLLECTOR"


def test_different_tools_division_alone_never_becomes_tool_explorer():
    """多款 Agent / 模型分工做不同项目，但同一项目里没有切换方案记录 → 不判工具试飞员。"""
    data = _census(days_active=80, sessions_total=300, agents=5, models=5, projects=8,
                   persona_signals=_signals(same_project_tool_switches=0))
    result = persona_v3.classify_persona(data)
    assert result["id"] != "TOOL_EXPLORER"
    assert result["scores"]["TOOL_EXPLORER"] < 0.5


def test_sparse_user_degrades_honestly_without_preview_demo_numbers():
    """活跃 1–6 天的稀疏用户，即使信号看起来很强也诚实降级，且不出现预览样例数字。"""
    strong = _signals(peak_parallel_agents=4, max_daily_projects=6, max_daily_agents=4,
                      multi_agent_project_days=3, local_model_sessions=10, local_model_nights=8,
                      night_local_hours=[4, 4, 2, 0, 0], detail_review_hits=9, detail_review_projects=4,
                      workflow_automation_hits=9, workflow_projects=2, workflow_max_project_days=4,
                      same_project_tool_switches=9, collection_items=386, collection_plugins=52)
    for days in (1, 3, 6):
        data = _census(days_active=days, sessions_total=18, agents=2, models=2, projects=4,
                       persona_signals=strong)
        persona = persona_v3.build_persona(data)
        _assert_persona_shape(persona)
        assert persona["matched"] is False
        assert persona["id"] == "OBSERVED_HABIT"
        assert persona["art"] == "neutral"
        assert persona["facts"][0] == ["活跃天数", f"{days} 天"]
        text = json.dumps(persona, ensure_ascii=False)
        for demo in ("多窗指挥官", "深夜部署师", "数字囤货家", "细节纠察员", "自动化筑巢师", "工具试飞员",
                     "37 晚", "386 条", "83 次", "23 版", "27 次", "52 个"):
            assert demo not in text


def test_telemetry_only_without_cross_time_evidence_degrades():
    """纯遥测历史 census 没有会话级交叉信号，不拿全年工具数硬凑 MULTI_WINDOW / TOOL_EXPLORER。"""
    data = _census(days_active=100, sessions_total=500, agents=6, models=6, projects=12)
    assert "persona_signals" not in data
    signals = persona_v3.extract_signals(data)
    assert signals["source"] == "legacy_fields"
    assert signals["availability"]["peak_parallel_agents"] is False
    assert signals["availability"]["same_project_tool_switches"] is False
    result = persona_v3.classify_persona(data)
    assert result["matched"] is False
    assert result["id"] == "OBSERVED_HABIT"
    persona = persona_v3.build_persona(data)
    assert persona["id"] == "OBSERVED_HABIT" and persona["art"] == "neutral"
    # facts 只给能证实的活跃天数 / 工具数
    assert ["活跃天数", "100 天"] in persona["facts"]
    assert ["用过 AI Agent", "6 款"] in persona["facts"]


# ---------------------------------------------------------------- census 确定性信号


def _project_identity(name: str, index: int) -> ProjectIdentity:
    prov = ProjectIdentityProvenance(kind="user_registered", source="test_fixture",
                                     field="fixture.project_id+name", record_id=str(index))
    return ProjectIdentity(project_id=f"pam.project:prj_test_{index}", name=name, provenance=prov)


def _ts(day: int, hour: int, minute: int = 0) -> float:
    return datetime(2026, 3, day, hour, minute, tzinfo=timezone.utc).timestamp()


def _session(index: int, *, agent: str, project: str | None, project_index: int,
             model: str, start: float, end: float, texts: list[str]) -> Session:
    return Session(
        source=agent, agent=agent, session_id=f"s{index}", path=f"/tmp/sessions/s{index}.jsonl",
        started_at=start, ended_at=end, usage=Usage(input=1000, output=100), cwd=f"/work/{project or 'loose'}",
        model=model, human=True, turns=len(texts), user_texts=texts, user_times=(start,),
        project_identity=_project_identity(project, project_index) if project else None,
    )


def _aggregate(sessions: list[Session], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    channels.clear_config_cache()
    return census._aggregate(
        sessions, year=2026, zone=timezone.utc, tz_name="UTC", language="zh",
        generated_at="2026-12-31T00:00:00+00:00", files=1, bytes_=0, elapsed_ms=0,
        empty_note="空盘", home=tmp_path / "home",
    )


def test_census_persona_signals_are_deterministic_and_respect_thresholds(tmp_path, monkeypatch):
    sessions = [
        # 三个不同 Agent 的真实时间区间同时重叠在 3 月 1 日 11:00–11:30
        _session(1, agent="claude", project="Alpha", project_index=1, model="claude-sonnet-4-6",
                 start=_ts(1, 10), end=_ts(1, 11, 30),
                 texts=["这个按钮边距偏了，漏掉了一个图标"]),
        _session(2, agent="codex", project="Beta", project_index=2, model="gpt-5.4",
                 start=_ts(1, 10, 30), end=_ts(1, 12),
                 texts=["把自动备份脚本写成定时任务，每天自动跑"]),
        _session(3, agent="dsh", project="Gamma", project_index=3, model="deepseek-v4.1-flash",
                 start=_ts(1, 11), end=_ts(1, 12, 30),
                 texts=["本地部署 ollama 模型，显存不够 OOM 了"]),
        # 同项目 Alpha 换模型 / 换 Agent，继续迭代自动化流程
        _session(4, agent="claude", project="Alpha", project_index=1, model="gpt-5.4",
                 start=_ts(2, 13), end=_ts(2, 14),
                 texts=["再给这个自动化流程加个 hook，每天自动触发"]),
        _session(5, agent="codex", project="Beta", project_index=2, model="claude-sonnet-4-6",
                 start=_ts(2, 14), end=_ts(2, 15),
                 texts=["漏掉了单位，数值对不上"]),
        _session(6, agent="dsh", project="Alpha", project_index=1, model="deepseek-v4.1-flash",
                 start=_ts(3, 15), end=_ts(3, 16),
                 texts=["继续自动备份脚本，改成 cron 定时执行"]),
        # 深夜 00–05 本地模型会话，跨两晚
        _session(7, agent="claude", project="Beta", project_index=2, model="claude-sonnet-4-6",
                 start=_ts(4, 2), end=_ts(4, 3),
                 texts=["本地模型量化后显存省了，mlx 跑起来"]),
        _session(8, agent="codex", project="Gamma", project_index=3, model="gpt-5.4",
                 start=_ts(5, 2, 30), end=_ts(5, 3, 30),
                 texts=["本地部署 vllm，又是深夜调显存"]),
        # 普通报错 / 单纯重来不应计入细节偏差
        _session(9, agent="claude", project="Alpha", project_index=1, model="claude-sonnet-4-6",
                 start=_ts(6, 10), end=_ts(6, 11),
                 texts=["Traceback (most recent call last): boom", "报错了，重来一次"]),
    ]
    data = _aggregate(sessions, tmp_path, monkeypatch)
    signals = data["persona_signals"]
    assert set(signals) == set(ALL_SIGNAL_KEYS)
    assert signals["peak_parallel_agents"] == 3
    assert signals["max_daily_projects"] == 3
    assert signals["max_daily_agents"] == 3
    assert signals["multi_agent_project_days"] == 2
    assert signals["same_project_tool_switches"] >= 3
    assert signals["local_model_sessions"] == 2
    assert signals["local_model_nights"] == 2
    assert len(signals["night_local_hours"]) == 5
    assert sum(signals["night_local_hours"]) == 2
    assert signals["night_local_hours"][2] == 2
    assert signals["detail_review_hits"] == 2
    assert signals["detail_review_projects"] == 2
    assert signals["workflow_automation_hits"] == 3
    assert signals["workflow_projects"] == 2
    assert signals["workflow_max_project_days"] == 2
    assert signals["collection_items"] == 0 and signals["collection_plugins"] == 0
    # 既有键与 archetype 12 型保持原样
    assert "archetype" in data and set(data["archetype"]) == {"id", "name", "confidence", "scores", "subtag", "radar"}
    assert data["archetype"]["id"] in {
        "TOKEN_FURNACE", "POLYGLOT_TINKERER", "FLEET_COMMANDER", "CACHE_ARCHIVIST", "SPRINT_GHOST",
        "MIDNIGHT_DIPLOMAT", "NIGHT_ALCHEMIST", "DAYLIGHT_CRAFTSMAN", "MARATHON_MONK",
        "BUG_WHISPERER", "SHIPPER", "SOLO_COMPANION",
    }


def test_census_missing_timestamps_gives_zero_parallel_peak(tmp_path, monkeypatch):
    """缺时间戳（ended_at=0 / started_at=0）时并行峰值必须是 0，不猜区间。"""
    sessions = [
        _session(1, agent="claude", project="Alpha", project_index=1, model="claude-sonnet-4-6",
                 start=_ts(1, 10), end=0.0, texts=["继续"]),
        _session(2, agent="codex", project="Beta", project_index=2, model="gpt-5.4",
                 start=_ts(1, 10), end=0.0, texts=["继续"]),
    ]
    data = _aggregate(sessions, tmp_path, monkeypatch)
    assert data["persona_signals"]["peak_parallel_agents"] == 0
    assert data["persona_signals"]["max_daily_projects"] == 2


# ---------------------------------------------------------------- hardware_v3


def test_hardware_local_state_merges_overlapping_task_intervals(tmp_path):
    """本地态：任务区间重叠 / 首尾相接必须合并去重，dedup_gpu_hours 由区间算，绝不重复计时。"""
    base = _census(days_active=30, sessions_total=80)
    local = {
        "verified": True,
        "device_model": "TestStation RTX 4090",
        "stats_range": "2026-03-01 ~ 2026-03-02",
        "active_days": 2,
        "task_count": 4,
        "dedup_gpu_hours": 999.0,  # 故意给错：有 tasks 区间时必须按合并后的区间重算
        "top_task_label": "image",
        "top_task_count": 3,
        "tasks": [
            {"start": "2026-03-01T10:00:00Z", "end": "2026-03-01T11:00:00Z", "type": "image"},
            {"start": "2026-03-01T10:30:00Z", "end": "2026-03-01T11:30:00Z", "type": "image"},
            {"start": "2026-03-01T11:30:00Z", "end": "2026-03-01T12:00:00Z", "type": "image"},
            {"start": "2026-03-02T22:00:00Z", "end": "2026-03-02T23:00:00Z", "type": "asr"},
        ],
    }
    result = hardware_v3.build_hardware(base, local_hardware=local)
    # 10:00–12:00 = 2h（三条重叠/相接只算 2h）+ 22:00–23:00 = 1h → 3.0h，不是 4.5h 或 999h
    assert result["mode"] == "local"
    assert result["title"] == "你的本地工作站"
    assert result["evidence"]["has_local_history"] is True
    assert result["evidence"]["dedup_gpu_hours"] == pytest.approx(3.0)
    assert result["evidence"]["cloud_tokens_used"] is False
    assert result["evidence"]["task_count"] == 4
    assert len(result["facts"]) == 3
    joined_facts = " ".join(" ".join(row) for row in result["facts"])
    assert "TestStation RTX 4090" in result["panel_title"]
    assert "2026-03-01 ~ 2026-03-02" in result["footer_note"]
    assert "3" in joined_facts and "小时" in joined_facts
    assert "3 小时" in result["body"] or "3 小时" in joined_facts
    assert result["engine"] == "deterministic"
    assert persona_v3.fullwidth_len(result["body"]) <= 65

    # census.hardware_local 也能被读取；但只有型号没有任务记录时不冒充本地态
    data_with_local = dict(base, hardware_local=local)
    assert hardware_v3.build_hardware(data_with_local)["mode"] == "local"
    only_model = {"verified": True, "device_model": "TestStation RTX 4090"}
    assert hardware_v3.build_hardware(base, local_hardware=only_model)["mode"] == "ideal"
    unverified = dict(local, verified=False)
    assert hardware_v3.build_hardware(base, local_hardware=unverified)["mode"] == "ideal"


def test_hardware_ideal_state_recommends_three_config_items():
    """Plan B 默认 ideal 态：按真实用量/任务形态给出工作站定位与 3 项配置。"""
    data = _census(
        days_active=120, sessions_total=900, agents=5, models=4, projects=12,
        tokens_total=80_000_000_000, subagent_ratio=0.45,
        persona_signals=_signals(peak_parallel_agents=4, max_daily_projects=6, max_daily_agents=4,
                                 multi_agent_project_days=8, workflow_automation_hits=2),
    )
    result = hardware_v3.build_hardware(data, detected_machine={"platform": "test"})
    assert result["mode"] == "ideal"
    assert result["title"] == "你的理想硬件"
    assert result["lead"] and persona_v3.fullwidth_len(result["lead"]) <= 22
    assert result["body"] and persona_v3.fullwidth_len(result["body"]) <= 62
    assert len(result["facts"]) == 3
    labels = [row[0] for row in result["facts"]]
    assert "固态存储" in labels
    assert any(label in {"独立显存", "统一内存"} for label in labels)
    assert "multi_agent" in result["evidence"]["workload_tags"]
    assert result["evidence"]["has_local_history"] is False
    assert result["evidence"]["detected_machine"] == {"platform": "test"}
    assert result["engine"] == "deterministic"

    light = hardware_v3.build_hardware(
        _census(days_active=3, sessions_total=6, agents=1, models=1, projects=1,
                tokens_total=1_000_000, persona_signals=_signals()),
    )
    assert light["mode"] == "ideal"
    assert "轻量" in light["panel_title"]
    assert light["evidence"]["workload_tags"] == ["light_assistant"]

    # 视觉 / 界面精修形态
    visual = hardware_v3.build_hardware(
        _census(days_active=30, sessions_total=80, agents=2, models=2, projects=2,
                prompt_pool=["github icon is missing", "fix margin spacing padding"],
                persona_signals=_signals(detail_review_hits=5, detail_review_projects=2)),
    )
    assert "visual_ui" in visual["evidence"]["workload_tags"]
    assert "视觉" in visual["panel_title"]


def test_hardware_llm_copy_accepts_grounded_and_falls_back_on_bad_output():
    data = _census(days_active=120, sessions_total=900, agents=5, models=4, projects=12,
                   tokens_total=80_000_000_000, subagent_ratio=0.45,
                   persona_signals=_signals(peak_parallel_agents=4, max_daily_projects=6,
                                            max_daily_agents=4, multi_agent_project_days=8))

    good = hardware_v3.build_hardware(
        data,
        call=lambda _prompt: json.dumps({
            "lead": "给四线并行的你一台撑得住的小主机。",
            "body": "这一年 120 天、900 场会话，五个 Agent 同时开工，内存和显存都要留足。",
        }, ensure_ascii=False),
    )
    assert good["engine"] == "llm"
    assert good["lead"] == "给四线并行的你一台撑得住的小主机。"
    assert "120 天" in good["body"]
    # facts 始终确定性，不随 LLM 变化
    assert good["facts"][0] == ["统一内存", "64 GB"]

    bad = hardware_v3.build_hardware(
        data,
        call=lambda _prompt: json.dumps({
            "lead": "给一年烧掉 9999 元钱的你。",
            "body": "你每天跑 8888 次任务，必须买最贵的机器。",
        }, ensure_ascii=False),
    )
    assert bad["engine"] == "deterministic"
    assert "9999" not in bad["lead"] and "8888" not in bad["body"]
    assert bad["lead"] == hardware_v3.build_hardware(data)["lead"]
    assert bad["body"] == hardware_v3.build_hardware(data)["body"]


def test_persona_llm_copy_accepts_grounded_and_falls_back_on_bad_output():
    data = _census(days_active=60, sessions_total=200, agents=4, models=3, projects=8,
                   persona_signals=_signals(peak_parallel_agents=4, max_daily_projects=6,
                                            max_daily_agents=4, multi_agent_project_days=5))

    good = persona_v3.build_persona(
        data,
        call=lambda _prompt: "四个窗口同时开工，你让三个项目一起往前走。最多的一天，六个项目都有进展。",
    )
    assert good["id"] == "MULTI_WINDOW"
    assert good["engine"] == "llm"
    assert good["copy"] == "四个窗口同时开工，你让三个项目一起往前走。最多的一天，六个项目都有进展。"
    assert good["facts"] == [["并行 Agent 峰值", "4 款"], ["单日最多推进项目", "6 个"]]

    for bad_text in (
        "你同时开了 999 个窗口，跑了 888 个项目。这很厉害。",  # 数字凭空捏造
        "只有一句话。",  # 句数不足
        "**格式** 太花哨了。第二句还带 Markdown。",  # markdown
        "",  # 空
    ):
        fallback = persona_v3.build_persona(data, call=lambda _prompt, t=bad_text: t)
        assert fallback["engine"] == "deterministic"
        assert fallback["copy"] == persona_v3.build_persona(data)["copy"]


# ---------------------------------------------------------------- 真实 v33 census 只读冒烟


def _load_real(user: str) -> tuple[dict, dict, dict]:
    root = REAL_V33_ROOT / user
    census_data = json.loads((root / "census.json").read_text(encoding="utf-8"))
    semantics = json.loads((root / "semantics.json").read_text(encoding="utf-8"))
    themes = json.loads((root / "themes.json").read_text(encoding="utf-8"))
    return census_data, semantics, themes


@pytest.mark.parametrize("user,expect_degraded", [
    ("local", False),
    ("hf-r01", False),
    ("U03", False),
    ("U04", False),
    ("user_4f09a394", False),
    ("user_e138a40c", True),
    ("U02", True),
    ("user_62de70c1", True),
])
def test_real_v33_census_readonly_smoke(user, expect_degraded):
    if not (REAL_V33_ROOT / user / "census.json").exists():
        pytest.skip("真实 v33 census 数据不在本机")
    raw_census, semantics, themes = _load_real(user)
    original = copy.deepcopy(raw_census)
    assert "persona_signals" not in raw_census  # 历史 v33 没有新字段，走 legacy 可核实提取

    persona = persona_v3.build_persona(raw_census, semantics, themes)
    _assert_persona_shape(persona)
    signals = persona["evidence"]["signals"]
    assert signals["source"] == "legacy_fields"
    assert signals["availability"]["peak_parallel_agents"] is False
    assert signals["collection_items"] == 0 and signals["collection_plugins"] == 0

    hardware = hardware_v3.build_hardware(raw_census, semantics, themes)
    assert hardware["mode"] == "ideal"  # v33 没有 hardware_local，必须走 Plan B
    assert hardware["title"] == "你的理想硬件"
    assert set(hardware) == {"mode", "title", "lead", "panel_title", "facts", "body",
                             "footer_note", "evidence", "engine"}
    assert len(hardware["facts"]) == 3
    assert hardware["evidence"]["has_local_history"] is False
    assert hardware["evidence"]["detected_machine"] is None

    if expect_degraded is True:
        assert persona["matched"] is False
        assert persona["id"] == "OBSERVED_HABIT"
        assert persona["art"] == "neutral"
        # 降级态 facts 只来自真实 census 的活跃天数 / 工具数
        assert persona["facts"][0] == ["活跃天数", f"{raw_census['activity']['days_active']} 天"]
    elif expect_degraded is False:
        assert persona["matched"] is True
        assert persona["id"] in persona_v3.PERSONA_ORDER
        assert persona["facts"] and all(any(ch.isdigit() for ch in value) or value for _, value in persona["facts"])

    # 只读：不改写传入的 census / semantics / themes
    assert raw_census == original
