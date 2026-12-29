# v5 收口（P1）：G2 盘面（目录全被判占位名）在**项目语义位**上只许有一个说法。
#
# 问题盘面：`projects.count = 0`（count 只数具名项目）+ `projects.top` 里一行 `unnamed: true` 聚合。
# 之前的展示 / 叙事层同时印了两句互相打架的话：
#   ① 「项目总数 0 个」/ P4 首句按 0 个项目处理；
#   ② 又把聚合行当项目展示（P3 最忙一天的项目位、P4 主题位、叙事切片里的项目榜）。
# 本轮的契约（Lead 要写进契约的那几条）：
#   - `census.UNNAMED_PROJECT_LABEL` 是**唯一**常量（全仓只有这一处定义、只有这一份文案）；
#   - 聚合行同时带 `name`（给语义层归纳的自然说法）与 `unnamed_label`（项目语义位唯一允许上屏的展示名）；
#   - 聚合行成立时 `activity.busiest_day.project` / `activity.latest_night.project` 一律是该常量，
#     并各带 `project_unnamed: true`（渲染层据此决定印名字 / 不印计数）；
#   - 叙事切片在这种盘面上给 `{"unnamed": true, "unnamed_label": ..., "top": [...]}`，**不出现** `count: 0`；
#   - v3 模板的 P4 人格卡只读 `angles["persona_v3"]` 数据；模板本身不写第二份项目文案、也不印项目计数。
#
# 纪律：census 侧用 tmp_path 真造目录（不读真实 $HOME、不联网、不调模型）；模板只做**静态**断言
# （本机不跑 JS）。具名项目的盘面逐字不变，这一条用「有名字的目录 → 真项目名 + 无 project_unnamed」锁住。
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from pam.annual_report import angles, census, localization, narrative as nar, privacy, semantics, themes

TZ = "Asia/Shanghai"
YEAR = 2026
USER = "yolige"  # 假用户名：PAM_AGENT_HOME 的末级目录名（家目录判据要用它）

G2_DIR = "work/project"      # 字面占位目录：命名闸会整条剔掉，只剩聚合行
NAMED_DIR = "work/薪酬复核"   # 真项目名：这条盘面的行为不许变
HUMAN_1 = "先把这一版的口径核一遍"
HUMAN_2 = "把渲染那块的样式再收紧一点"

TEMPLATE = Path(census.__file__).resolve().parent / "templates" / "wrapped.html"


# ---------------------------------------------------------------- 夹具：真盘面
def _claude_row(kind: str, local_iso: str, *, session: str, cwd: str, text: str = "",
                usage: dict | None = None, model: str = "claude-sonnet-4-6") -> dict:
    """一行 claude jsonl：`local_iso` 是本地时间（不带时区），落盘前换成 Z 结尾的 UTC 串。"""
    stamp = datetime.fromisoformat(local_iso).replace(tzinfo=timezone(timedelta(hours=8)))
    utc_iso = stamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    row = {"type": kind, "timestamp": utc_iso, "cwd": cwd, "sessionId": session, "entrypoint": "cli",
           "isSidechain": False}
    message: dict = {"role": kind}
    if kind == "assistant":
        message["model"] = model
        message["content"] = [{"type": "text", "text": "好"}]
        if usage is not None:
            message["usage"] = usage
    else:
        message["content"] = text or HUMAN_1
    row["message"] = message
    return row


def _usage(inp: int = 0, out: int = 0) -> dict:
    """claude 形状的四维 usage（只填 input / output，够 census 分项目计 token 了）。"""
    return {"input_tokens": inp, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
            "output_tokens": out}


def _open_tmp_as_project_tree(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """摘掉覆盖本次 tmp_path 的那条临时目录前缀：夹具必须在盘上真造目录，其余噪声判据原样保留。"""
    kept = tuple(p for p in census.PROJECT_NOISE_PREFIXES if not str(tmp_path).startswith(p))
    monkeypatch.setattr(census, "PROJECT_NOISE_PREFIXES", kept)


def _scan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plan: list[tuple[str, str, int]],
          *, registered: dict[str, str] | None = None) -> dict:
    """造盘并扫描：`plan` = [(相对目录, 本地起始时间, 会话数)]；`registered` 给显式项目正例登记。"""
    root = tmp_path / USER
    monkeypatch.setenv("PAM_AGENT_HOME", str(root))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-16T12:00:00+08:00")
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    _open_tmp_as_project_tree(monkeypatch, tmp_path)
    index = 0
    for rel, start_local, count in plan:
        cwd = root.joinpath(*rel.split("/"))
        cwd.mkdir(parents=True, exist_ok=True)
        if registered and rel in registered:
            from tests.annual_report.project_fixtures import register_project
            register_project(cwd, registered[rel])
        started = datetime.fromisoformat(start_local)
        for offset in range(count):
            index += 1
            slug = f"s{index:02d}"
            stamp = (started + timedelta(days=offset)).strftime("%Y-%m-%dT%H:%M:%S")
            path = root / ".claude" / "projects" / slug / f"{slug}.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            text = HUMAN_1 if index % 2 else HUMAN_2
            path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in (
                _claude_row("assistant", stamp, session=slug, cwd=str(cwd), usage=_usage(inp=300 * index)),
                _claude_row("user", stamp, session=slug, cwd=str(cwd), text=text),
            )) + "\n", encoding="utf-8")
    return census.scan(home=root, year=YEAR, tz=TZ, workers=1, cache=False)


def _g2_board(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """G2 形态：全年只在一个字面叫 `project` 的目录里干活 → count 0 + 一行 unnamed 聚合。"""
    return _scan(tmp_path, monkeypatch, [(G2_DIR, "2026-09-02T04:20:00", 4)])


def _named_board(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """对照组：显式登记的真项目 → 项目位仍是权威名字，一个 unnamed 标记都不带。"""
    return _scan(tmp_path, monkeypatch, [(NAMED_DIR, "2026-09-02T10:00:00", 4)],
                 registered={NAMED_DIR: "薪酬复核"})


# ---------------------------------------------------------------- 1. census：聚合行的项目位口径
def test_g2_board_uses_one_unnamed_label_on_the_project_slots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`project_labels` 口径：最忙一天 / 最晚凌晨的项目名都是唯一常量，且各带 `project_unnamed`。"""
    data = _g2_board(tmp_path, monkeypatch)
    projects = data["projects"]
    # 计数口径不变：聚合行不进 count，只单列在 top 里
    assert projects["count"] == 0 and projects["unnamed"] == 1
    assert len(projects["top"]) == 1, projects["top"]
    row = projects["top"][0]
    assert row["unnamed"] is True
    # 名字（给语义层的自然说法）与展示名（项目位唯一允许上屏的那句）分开
    assert row["unnamed_label"] == census.UNNAMED_PROJECT_LABEL
    assert row["name"] != row["unnamed_label"] and privacy.is_placeholder_project(row["name"]) is False

    busiest = data["activity"]["busiest_day"]
    assert busiest is not None
    assert busiest["project"] == census.UNNAMED_PROJECT_LABEL
    assert busiest["project_unnamed"] is True
    night = data["activity"]["latest_night"]
    assert night is not None, "夹具里有一场 04:20 的真人会话，latest_night 必须有值"
    assert night["project"] == census.UNNAMED_PROJECT_LABEL
    assert night["project_unnamed"] is True
    # 项目位上不许出现裸占位名
    for slot in (busiest["project"], night["project"]):
        assert "Project" not in slot and "unknown" not in slot


def test_named_board_keeps_the_real_project_name_untouched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """具名项目的盘面逐字不变：项目位是真名字，且**不带**任何 unnamed 标记。"""
    data = _named_board(tmp_path, monkeypatch)
    assert data["projects"]["count"] == 1
    row = data["projects"]["top"][0]
    expected = privacy.project_name(str((tmp_path / USER).joinpath(*NAMED_DIR.split("/"))))
    assert row["name"] == expected
    assert "unnamed_label" not in row and "unnamed" not in row
    busiest = data["activity"]["busiest_day"]
    assert busiest["project"] == expected
    assert "project_unnamed" not in busiest
    night = data["activity"]["latest_night"]
    if night is not None:  # 白天的会话进不了 latest_night；有值也必须是真名字
        assert night["project"] == expected and "project_unnamed" not in night


# ---------------------------------------------------------------- 2. 叙事：切片与 facts 不许自相矛盾
def _g2_census() -> dict:
    """内存里的 G2 盘面（叙事层只需要 census 形状，不必再扫一遍盘）。"""
    return {
        "schema": "pam.annual_report.census.v3", "year": YEAR, "empty": False,
        "tokens": {"input": 0, "cached_input": 0, "cache_write": 0, "output": 0, "total": 3_000_000,
                   "input_ratio": 1.0, "output_ratio": 0.0, "cache_hit_ratio": 0.0,
                   "read_ratio": 0.0, "write_ratio": 0.0},
        "cost": {"usd": 12.5, "cache_savings_usd": 0.0, "raw_cost_usd": 12.5, "currency": "USD",
                 "by_model": [], "long_context_sessions": 0, "service_tiers": {}},
        "sessions": {"human": 30, "spawned": 0, "total": 30, "with_usage": 30, "estimated": 0},
        "agents": [{"id": "claude", "name": "Claude Code", "brand_id": "claude", "sessions": 30,
                    "human": 30, "tokens": 3_000_000, "usd": 12.5, "share": 1.0}],
        "models": [], "channels": [], "badges": [], "keywords": {"top": [], "phrases": []},
        "projects": {"count": 0, "excluded": 0, "passersby": 0, "unnamed": 1, "top": [
            {"name": "Claude Code 里的日常", "sessions": 30, "tokens": 3_000_000, "quotes": [HUMAN_1],
             "unnamed": True, "agents": ["claude"], "unnamed_label": census.UNNAMED_PROJECT_LABEL},
        ]},
        "activity": {"days_active": 20, "first_day": "2026-01-05", "last_day": "2026-12-10",
                     "streak_days": 6, "busiest_day": {"date": "2026-09-02", "tokens": 900_000,
                                                       "sessions": 4, "turns": 40,
                                                       "project": census.UNNAMED_PROJECT_LABEL,
                                                       "project_unnamed": True, "agents": ["claude"]},
                     "latest_night": {"date": "2026-09-02", "local_time": "04:20",
                                      "project": census.UNNAMED_PROJECT_LABEL, "project_unnamed": True},
                     "night_share": 0.2, "night_sessions": 6, "heatmap": [], "hourly": [0] * 24},
        "prompt_pool": [HUMAN_1, HUMAN_2],
        "privacy": {"redactions": 0, "masked_projects": 0}, "notes": [],
    }


def _named_census() -> dict:
    """对照组：一行具名项目（count 1）。"""
    board = _g2_census()
    board["projects"] = {"count": 1, "excluded": 0, "passersby": 0, "unnamed": 0, "top": [
        {"name": "薪酬复核", "sessions": 30, "tokens": 3_000_000, "quotes": [HUMAN_1]},
    ]}
    busiest = board["activity"]["busiest_day"]
    busiest.pop("project_unnamed", None)
    busiest["project"] = "薪酬复核"
    board["activity"]["latest_night"].pop("project_unnamed", None)
    board["activity"]["latest_night"]["project"] = "薪酬复核"
    return board


def test_slices_project_section_has_no_zero_count_alongside_the_rollup() -> None:
    """叙事切片：G2 盘面的项目段是 `{unnamed, label, top}`，不再出现 `count: 0` 配着项目榜。"""
    cut = nar.slices(_g2_census())
    assert set(cut["projects"]) == {"unnamed", "unnamed_label", "top"}
    assert cut["projects"]["unnamed"] is True
    assert cut["projects"]["unnamed_label"] == census.UNNAMED_PROJECT_LABEL
    assert [row["name"] for row in cut["projects"]["top"]] == ["Claude Code 里的日常"]
    blob = json.dumps(cut["projects"], ensure_ascii=False)
    assert '"count"' not in blob and '"count": 0' not in blob
    assert "Project" not in blob and "unknown" not in blob
    # totals 里也不留这个 0：模型照抄一句就是「0 个项目」，跟项目段里的聚合行打架
    assert "projects_count" not in cut["totals"]


def test_facts_and_p4_headline_drop_the_project_count_on_a_g2_board() -> None:
    """facts 的项目字段换成唯一展示名；P4 首句掉到不带计数的说法（`{projects} 个项目` 不再成立）。"""
    facts = nar._facts(_g2_census(), "zh")
    assert facts["projects"] == ""
    assert facts["project_label"] == census.UNNAMED_PROJECT_LABEL
    headline = nar._fallback_text("p4", "headline", facts, "zh")
    assert headline == "今年在折腾什么"
    assert "个项目" not in headline
    # 计数模板本身一个字没动，只是没有 `{projects}` 的值，谁也拼不出「0 个项目」这句
    assert nar._TEMPLATES["zh"]["p4.headline"] == "今年在折腾 {projects} 个项目"

    # 对照组：具名项目照旧走计数句
    named_facts = nar._facts(_named_census(), "zh")
    assert named_facts["projects"] == "1" and named_facts["project_label"] == ""
    assert nar._fallback_text("p4", "headline", named_facts, "zh") == "今年在折腾 1 个项目"


def test_named_board_slices_keep_the_count_structure() -> None:
    """具名项目的盘面：项目段仍是 `{count, top}`，逐字不变。"""
    cut = nar.slices(_named_census())
    assert set(cut["projects"]) == {"count", "top"}
    assert cut["projects"]["count"] == 1
    assert cut["totals"]["projects_count"] == 1
    assert [row["name"] for row in cut["projects"]["top"]] == ["薪酬复核"]


def test_g2_semantics_does_not_ask_the_model_to_name_the_unnamed_rollup() -> None:
    """语义素材剔除聚合行：不把它送进项目命名字段，但仍保留真人原话作为主题证据。"""
    asked: list[str] = []

    def call(prompt: str, **_kw) -> str:
        asked.append(prompt)
        return json.dumps({"projects": []}, ensure_ascii=False)

    out = semantics.build(_g2_census(), call=call)
    assert asked and HUMAN_1 in asked[0]
    assert out["projects"] == []
    assert "里的日常" not in asked[0]


def test_g2_themes_and_angles_never_turn_rollup_or_stale_semantic_into_a_project() -> None:
    """G2 聚合盘面：旧语义项目名也不能在主题 / 项目位里复活成具名项目。"""
    board = _g2_census()
    stale = {"projects": [{"cwd": "", "name": "调整备份脚本保留天数与重连日志", "sessions": 30}],
             "engine": "llm"}
    out = themes.build(board, semantic=stale)
    for row in out["themes"]:
        text = row["title"] + row["summary"]
        assert "调整备份脚本" not in text and "里的日常" not in text
        assert "Session" not in text
    assert not angles._facts(board, stale, None)["project"]

    # 模型若拿旧项目榜 / 旧语义项目名来写洞察，整句换兜底；不能把聚合行写成「项目只有一件」。
    bad_insights = {
        "insights": [
            {"text": "全年 30 个对话，跨了 20 天。",
             "evidence": ["sessions.total", "activity.days_active"]},
            {"text": "项目只有一件，调整备份脚本保留天数与重连日志。",
             "evidence": ["projects.count", "activity.busiest_day.project"]},
            {"text": "常用工具：Claude Sonnet 4.5 占 92%，主要在 调整备份脚本保留天数与重连日志。",
             "evidence": ["models.count", "tokens.total", "projects.count", "projects.top.count"]},
        ],
    }
    perspectives = angles.build(board, call=lambda *_a, **_k: bad_insights, semantic=stale)
    assert perspectives["engine"] == "llm"
    assert any(row["text"] == "全年 30 个对话，跨了 20 天。" for row in perspectives["insights"])
    for row in perspectives["insights"]:
        assert "项目只有一件" not in row["text"]
        assert "调整备份脚本" not in row["text"] and "里的日常" not in row["text"]
        assert "Session" not in row["text"]


# ---------------------------------------------------------------- 3. 模板：只读数据，不写第二份文案
def _template_text() -> str:
    return TEMPLATE.read_text(encoding="utf-8")


def test_template_has_no_second_copy_of_the_label() -> None:
    """v3 模板里没有那句文案：P4 人格卡只读 `angles.persona_v3`，不再持有旧项目位与 unnamed 字段。"""
    html = _template_text()
    assert census.UNNAMED_PROJECT_LABEL not in html, "模板里写死了第二份展示名，应改成读数据"
    assert "ANG.persona_v3" in html and "ANG.hardware_v3" in html
    # v3 删掉了旧 P4 项目计数布局；`project_unnamed` / `unnamed_label` 只存在于数据里。
    for dead in ("project_unnamed", "'projects.top'", "unnamedRow.unnamed_label",
                 "title === unnamedLabel"):
        assert dead not in html, f"旧模板项目位还在：{dead}"
    assert "txt(unnamedLabel," not in html


def test_template_prints_the_project_count_only_when_there_are_named_projects() -> None:
    """v3 的 P4 人格卡 / P5 硬件卡只在有具名项目时提项目数；G2 聚合盘面不印「0 个项目」。"""
    from pam.annual_report import hardware_v3, persona_v3

    html = _template_text()
    # 模板不再自己拼项目计数句，数据只从 persona_v3 / hardware_v3 来。
    assert "txt(int(projects)" not in html
    assert localization.template_copy("zh")["projectsSuffix"] == " 个项目"
    assert "namedProjects > 0 ? [[namedProjects, T.factProjects]]" not in html

    # P4 人格卡：G2 盘面的可见字段（名字 / 导语 / 观测文案 / facts）不出现 0 个项目、不复制展示名、
    # 也不把聚合行的自然说法当项目名上卡。
    g2 = persona_v3.build_persona(_g2_census(), lang="zh")
    visible = "\n".join([g2["name"], g2["line"], g2["copy"]]
                        + [f"{label} {value}" for label, value in g2["facts"]])
    assert "个项目" not in visible and "0 个" not in visible
    assert census.UNNAMED_PROJECT_LABEL not in visible
    assert "里的日常" not in visible
    # 计数事实本身有门槛：具名项目 0 个时给同项的 Agent 替代，有具名项目才给项目数。
    g2_facts = persona_v3._build_facts(
        "MULTI_WINDOW", True,
        {"subagent_ratio": 0.5, "projects_count": 0, "agents_count": 3})
    assert ["多线推进项目", "0 个"] not in g2_facts and ["协同 AI Agent", "3 款"] in g2_facts
    named_facts = persona_v3._build_facts(
        "MULTI_WINDOW", True,
        {"subagent_ratio": 0.5, "projects_count": 4, "agents_count": 3})
    assert ["多线推进项目", "4 个"] in named_facts

    # P5 硬件卡：有具名项目时才显示项目数量。
    base = {"days_active": 10, "sessions_total": 5, "agents_count": 2}
    g2_body = hardware_v3._body_for_tier("multi", {**base, "projects_count": 0}, "zh")
    assert "推进过 0 个项目" not in g2_body and "项目" not in g2_body
    named_body = hardware_v3._body_for_tier("multi", {**base, "projects_count": 4}, "zh")
    assert "推进了 4 个项目" in named_body
    for body in (named_body, g2_body):
        assert "活跃 10 天" in body and "2 款 Agent" in body and "5 场对话" in body


# ---------------------------------------------------------------- 4. 唯一常量：全仓只此一份
def test_the_label_is_defined_exactly_once() -> None:
    """`UNNAMED_PROJECT_LABEL` 全仓只有一个定义处（census.py），别处只许 import。"""
    pam_dir = Path(census.__file__).resolve().parent
    definition = re.compile(r"^\s*UNNAMED_PROJECT_LABEL\s*=", re.M)
    hits, owners = [], set()
    for path in list(pam_dir.rglob("*.py")) + list((pam_dir / "templates").glob("*.html")):
        body = path.read_text(encoding="utf-8")
        if definition.search(body):
            hits.append(str(path.relative_to(pam_dir)))
        if census.UNNAMED_PROJECT_LABEL in body:
            owners.add(path.name)
    assert hits == ["census.py"], f"常量被定义了不止一次：{hits}"
    # 那句文案本身也只活在 census.py 里（模板 / 叙事只引用常量与数据，不复制文案）
    assert owners == {"census.py"}, f"文案被复制到了：{sorted(owners)}"
