# v5 收口（T3）：把两处**用户看得见**的瑕疵收掉，并给「占位项目名」补齐口径。
#
# ① 洞察句的文案闸（angles.py）：三条规则各自可解释、可单测——
#    a. 起句不许是口头禅（`VERBAL_OPENERS`）；b. 数字与单位 / 名词之间要有一格空格（`_space_units`）；
#    c. 句末不许夸张收尾（`HYPE_CLOSERS`）。a / c 命中 = **整句换掉**成同槽位确定性句，不做删词式修补。
#    真实那句（p5 第三条洞察，roast 皮肤）：`算你会过：$76,092账单，缓存命中率91.8%省得离谱`
#    —— 起句是模型把账目外壳的收尾挪到了句首，句末是纯感叹词，两处都该被换掉。
# ② 占位项目名（privacy.py）：`Default Workspace` 这一族（Agent 的默认工作目录）补进唯一真相源，
#    走**已有的** unnamed 聚合行路径（与 `project` / `unknown` 同一档），不新开第二套逻辑。
#
# 纪律：census 侧用 tmp_path 真造目录（不读真实 $HOME、不联网、不调模型）；文案断言逐字比，不写宽松包含。
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from pam.annual_report import angles, census, narrative as nar, privacy, render, semantics, themes
from tests.annual_report.project_fixtures import register_project

TZ = "Asia/Shanghai"
YEAR = 2026
USER = "yolige"          # 假用户名：PAM_AGENT_HOME 的末级目录名
WORKSPACE_DIR = "work/Default Workspace"   # Agent 默认工作目录（这一族都不算项目名）
NAMED_DIR = "work/ledger-api"              # 真项目名：对照组，行为不许变
HUMAN_1 = "把这一版的口径再核一遍"
HUMAN_2 = "记账接口的分页参数再收紧一点"


# ---------------------------------------------------------------- 交接里那张卡上的 census
def census_fixture() -> dict:
    """$76,092 账单 + 91.8% 缓存命中 + 11,015 场：复现交接里那张卡的原样数字（roast 皮肤）。"""
    return {
        "schema": "pam.annual_report.census/1", "year": YEAR, "timezone": TZ,
        "language": "zh", "generated_at": "2026-12-16T12:00:00+08:00", "empty": False,
        "scan": {"agents": ["claude"], "files": 812, "sessions": 11015, "bytes": 12_345_678,
                 "elapsed_ms": 4321, "estimated_sessions": 0, "estimated_share": 0.0},
        "tokens": {"input": 9_800_000, "cached_input": 2_200_000_000, "cache_write": 240_000_000,
                   "output": 10_000_000, "total": 2_458_000_000, "cache_hit_ratio": 0.918},
        "cost": {"usd": 76_092.0},
        "sessions": {"total": 11015, "spawned": 6954},
        "activity": {"days_active": 320, "streak_days": 41, "night_share": 0.177,
                     "weekend_share": 0.22,
                     "latest_night": {"date": "2026-12-10", "local_time": "04:25"}},
        "projects": {"count": 6, "top": [{"name": "Familiar", "sessions": 214, "tokens": 91_000_000}]},
        "models": [{"id": "claude-opus-4-6", "name": "Claude Opus 4.6", "sessions": 811,
                    "tokens": 900_000_000, "share": 0.62}],
        "agents": [{"id": "claude", "name": "Claude Code", "sessions": 9000,
                    "tokens": 1_800_000_000, "human": 4000}],
    }


# 交接里看到的**原样**那句（坏句一号：口头禅起句 + 数字贴边 + 夸张收尾，三条全中）
REAL_BAD = "算你会过：$76,092账单，缓存命中率91.8%省得离谱"
BAD_SENTENCES = (
    REAL_BAD,
    "说白了，全年 11,015 场都丢给后台自己跑了。",
    "缓存命中 91.8%，账单 $76,092省得离谱。",
)
GOOD_SENTENCES = (
    "全年 320 天有记录。",
    "缓存命中 91.8%，账单 $76,092。",
    "主力模型 Claude Opus 4.6 占全年 Token 的 62%，主力一直是它。",
)


# ---------------------------------------------------------------- 0. 判据本体：三条规则
def test_verbal_opener_and_hype_closer_are_both_explainable() -> None:
    """起句判据只认句子开头；收尾判据只认最后一个短句的结尾，且剥掉语气助词。"""
    assert angles._copy_reason(REAL_BAD).startswith("口头禅起句")
    assert angles._copy_reason("说白了，全年 320 天有记录。") == "口头禅起句：说白了"
    assert angles._copy_reason("讲真，$76,092 这个数不小。") == "口头禅起句：讲真"
    assert angles._copy_reason("缓存命中 91.8%，省得离谱。") == "夸张收尾：离谱"
    assert angles._copy_reason("缓存命中 91.8%，离谱啊") == "夸张收尾：离谱"
    assert angles._copy_reason("账单 $76,092，顶不住了。") == "夸张收尾：顶不住"
    # 外壳自己的收尾不算：`算你会过` 是我们账目那句的收尾（_FRAME），出现在句末是合法的
    assert angles._copy_reason("全年折合 $76,092，算你会过。") == ""
    # 句中复述不算收尾：`离谱` 不在最后一句里
    assert angles._copy_reason("他说这数离谱，我把账又核了一遍。") == ""
    for word in angles.VERBAL_OPENERS:
        assert word not in angles.HYPE_CLOSERS
    for word in ("算你会过", "说白了", "讲真", "说真的", "不是我说"):
        assert word in angles.VERBAL_OPENERS
    for word in ("离谱", "绝了", "顶不住"):
        assert word in angles.HYPE_CLOSERS


def test_space_units_table() -> None:
    """`_space_units` 表驱动：数字与单位 / 名词之间补一格空格，且幂等、不拆真名字。"""
    table = (
        ("$76,092账单", "$76,092 账单"),
        ("91.8%的缓存", "91.8% 的缓存"),
        ("2,358场", "2,358 场"),
        ("缓存命中率91.8%省得离谱", "缓存命中率91.8% 省得离谱"),
        ("355天有记录", "355 天有记录"),
        ("12token", "12 token"),
        ("11,015个对话", "11,015 个对话"),
        # 已经排好的不动（幂等），非数字贴边的一律不动
        ("$76,092 账单", "$76,092 账单"),
        ("2026-12-10", "2026-12-10"),
        ("GPT-5 Codex", "GPT-5 Codex"),
        ("Claude Opus 4.6 占 62%", "Claude Opus 4.6 占 62%"),
        ("", ""),
    )
    for raw, want in table:
        assert angles._space_units(raw) == want, raw
        assert angles._space_units(want) == want, f"{want} 不是幂等的"


# ---------------------------------------------------------------- 1. 坏句整句换掉 / 好句原样通过
def test_bad_insight_sentences_are_replaced_not_patched() -> None:
    """三条坏句：过不了闸就整句换掉，槽位留确定性兜底句，卡上出现的新句子**不含**任何坏句残片。"""
    offline = angles.build(census_fixture(), "roast")
    for bad in BAD_SENTENCES:
        payload = {"insights": [{"text": bad, "evidence": ["cost.usd", "tokens.cache_hit_ratio"]}]}
        bundle = angles.build(census_fixture(), "roast", call=lambda _p, bad=bad: payload)
        texts = [item["text"] for item in bundle["insights"]]
        assert len(texts) == angles.INSIGHT_COUNT
        assert bad not in texts, f"坏句上了卡：{bad}"
        assert bundle["insights"][0]["text"] == offline["insights"][0]["text"], "第 1 槽没换回兜底句"
        # 换掉是整句换，不是删词拼接：兜底句里没有坏句的任何一段
        assert "离谱" not in " ".join(texts) and "省得" not in " ".join(texts)
        assert all(angles._copy_reason(text) == "" for text in texts), texts
        assert all(angles._space_units(text) == text for text in texts), texts


def test_good_insight_sentences_pass_verbatim() -> None:
    """三条好句：逐字上卡（连标点都不许被归一改掉），engine 记 llm。

    槽位顺序跟着皮肤走（roast = 账目 / 节律 / 工具），所以这里按槽位逐一比对：
    好句不是「换个顺序丢进去也能上」，而是「给了哪个槽就原样出现在哪个槽」。
    """
    slots = (GOOD_SENTENCES[1], GOOD_SENTENCES[0], GOOD_SENTENCES[2])
    payload = {"insights": [
        {"text": slots[0], "evidence": ["cost.usd", "tokens.cache_hit_ratio"]},
        {"text": slots[1], "evidence": ["activity.days_active"]},
        {"text": slots[2], "evidence": ["models.count", "tokens.total"]},
    ]}
    bundle = angles.build(census_fixture(), "roast", call=lambda _p: payload)
    assert [item["text"] for item in bundle["insights"]] == list(slots)
    assert bundle["engine"] == "llm"
    for text in GOOD_SENTENCES:
        assert angles._copy_reason(text) == ""
        assert angles._space_units(text) == text


def test_the_real_sentence_is_swapped_for_the_deterministic_one() -> None:
    """交接里那句的原样对照：坏句被换掉，同槽位落的是账目轴那句确定性文案。"""
    payload = {"insights": [{"text": REAL_BAD, "evidence": ["cost.usd", "tokens.cache_hit_ratio"]}]}
    bundle = angles.build(census_fixture(), "roast", call=lambda _p: payload)
    first = bundle["insights"][0]["text"]
    assert first == "全年折合 $76,092，缓存命中 91.8%，算你会过。"
    assert bundle["insights"][0]["evidence"] == ["cost.usd", "tokens.cache_hit_ratio"]


def test_spare_sentences_also_go_through_the_gate() -> None:
    """备用句是洞察句的同槽位替换品：四套皮肤 × 三条轴的兜底句也逐条过两道内容判据。"""
    facts = angles._facts(census_fixture(), {}, None)
    pool = angles._pool(census_fixture())
    for skin in angles.SKINS:
        for axis in ("rhythm", "tools", "money"):
            text = angles._spare_sentence(skin, axis, facts, pool)
            assert angles._copy_reason(text) == "", f"{skin}/{axis}: {text}"
            assert angles._space_units(text) == text, f"{skin}/{axis}: {text}"


@pytest.mark.parametrize("empty", [False, True])
def test_every_insight_on_every_skin_passes_the_gate(empty: bool) -> None:
    """口径收口：四套皮肤 × 有盘面 / 空盘，上卡的每一条洞察句都过同一套判据。"""
    board = {"schema": "pam.annual_report.census/1", "year": YEAR, "empty": True,
             "tokens": {}, "cost": {}, "sessions": {}, "activity": {}, "projects": {}, "models": [],
             "agents": [], "scan": {}} if empty else census_fixture()
    for skin in angles.SKINS:
        bundle = angles.build(board, skin)
        assert len(bundle["insights"]) == angles.INSIGHT_COUNT
        for item in bundle["insights"]:
            text = item["text"]
            assert text and angles._copy_reason(text) == "", f"{skin}: {text}"
            assert angles._space_units(text) == text, f"{skin}: {text} 没排过"


# ---------------------------------------------------------------- 2. 占位名：Default Workspace 一族
def test_default_workspace_family_is_a_placeholder() -> None:
    """大小写 / 连字符 / 下划线容错：这一族全判为占位名，走的是同一句人话兜底。"""
    for name in ("Default Workspace", "default-workspace", "DEFAULT_WORKSPACE", "default workspace",
                 "default_workspace", "Workspace", "workspace", "WORKSPACE", "workspace 2",
                 "default", "Default"):
        assert privacy.is_placeholder_project(name), f"{name!r} 应该是占位名"
        assert privacy.placeholder_project_name(name) == privacy.PLACEHOLDER_PROJECT_NAME
        assert not themes._title_ok(name), f"{name!r} 不该拿来当主题标题"
    # project_name() 的成品形态（人话化之后）同样命中：census 判的就是这个形态
    assert privacy.is_placeholder_project(privacy.project_name("/Users/x/work/Default Workspace"))
    assert privacy.is_placeholder_project(privacy.project_name("/Users/x/work/default-workspace"))


def test_real_project_names_are_untouched_by_the_new_words() -> None:
    """真名字不受影响：仓库名、中文名、带 Workspace 的真词都不许被误伤。"""
    for name in ("Familiar147-wt-annual-report", "Familiar147 Wt Annual Report", "Ledger Api",
                 "薪酬复核", "Workspace Manager", "Workspace Kit", "annual-report"):
        assert not privacy.is_placeholder_project(name), f"{name!r} 是真名字"
        assert privacy.placeholder_project_name(name) == name.strip()
    # 真项目名照样能当主题标题（新词没有把标题闸拧宽或拧窄）
    assert themes._title_ok("Ledger Api") is True


# ---------------------------------------------------------------- 3. 端到端：Default Workspace 不上卡
def _claude_row(kind: str, local_iso: str, *, session: str, cwd: str, text: str = "",
                usage: dict | None = None, model: str = "claude-sonnet-4-6") -> dict:
    """一行 claude jsonl：本地时间进，Z 结尾的 UTC 串出。"""
    stamp = datetime.fromisoformat(local_iso).replace(tzinfo=timezone(timedelta(hours=8)))
    row = {"type": kind, "timestamp": stamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
           "cwd": cwd, "sessionId": session, "entrypoint": "cli", "isSidechain": False}
    message: dict = {"role": kind}
    if kind == "assistant":
        message["model"] = model
        message["content"] = [{"type": "text", "text": "好"}]
        message["usage"] = usage or {"input_tokens": 300, "cache_read_input_tokens": 0,
                                     "cache_creation_input_tokens": 0, "output_tokens": 0}
    else:
        message["content"] = text or HUMAN_1
    row["message"] = message
    return row


def _scan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plan: list[tuple[str, str, int]]) -> dict:
    """造盘并扫描：`plan` = [(相对目录, 本地起始时间, 会话数)]；目录名里真带 `Default Workspace`。"""
    root = tmp_path / USER
    monkeypatch.setenv("PAM_AGENT_HOME", str(root))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-16T12:00:00+08:00")
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    # 夹具必须在盘上真造目录：摘掉覆盖本次 tmp_path 的那条临时目录前缀，其余噪声判据原样保留
    kept = tuple(p for p in census.PROJECT_NOISE_PREFIXES if not str(tmp_path).startswith(p))
    monkeypatch.setattr(census, "PROJECT_NOISE_PREFIXES", kept)
    index = 0
    for rel, start_local, count in plan:
        cwd = root.joinpath(*rel.split("/"))
        cwd.mkdir(parents=True, exist_ok=True)
        if rel == NAMED_DIR:
            register_project(cwd, "Ledger Api", project_id="prj_copy_polish_ledger")
        started = datetime.fromisoformat(start_local)
        for offset in range(count):
            index += 1
            slug = f"s{index:02d}"
            stamp = (started + timedelta(days=offset)).strftime("%Y-%m-%dT%H:%M:%S")
            path = root / ".claude" / "projects" / slug / f"{slug}.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            text = HUMAN_1 if index % 2 else HUMAN_2
            path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in (
                _claude_row("assistant", stamp, session=slug, cwd=str(cwd)),
                _claude_row("user", stamp, session=slug, cwd=str(cwd), text=text),
            )) + "\n", encoding="utf-8")
    return census.scan(home=root, year=YEAR, tz=TZ, workers=1, cache=False)


def test_default_workspace_group_lands_in_the_unnamed_rollup(tmp_path: Path,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    """全年只在一个 `Default Workspace` 目录里干活 → count 0 + 一行 unnamed 聚合（走的是**已有**那条路）。"""
    data = _scan(tmp_path, monkeypatch, [(WORKSPACE_DIR, "2026-09-02T04:20:00", 4)])
    projects = data["projects"]
    assert projects["count"] == 0, projects          # 默认工作目录不进具名项目数
    assert projects["unnamed"] == 1, projects        # 组数记在 unnamed 上（与 project / unknown 同一档）
    assert len(projects["top"]) == 1, projects["top"]
    row = projects["top"][0]
    assert row["unnamed"] is True
    assert row["unnamed_label"] == census.UNNAMED_PROJECT_LABEL
    blob = json.dumps(projects, ensure_ascii=False)
    assert "Default Workspace" not in blob and "default-workspace" not in blob.lower()
    # 项目语义位：最忙一天 / 最晚凌晨都换成那句唯一展示名，并各带标记
    assert data["activity"]["busiest_day"]["project"] == census.UNNAMED_PROJECT_LABEL
    assert data["activity"]["busiest_day"]["project_unnamed"] is True
    assert data["activity"]["latest_night"]["project"] == census.UNNAMED_PROJECT_LABEL
    assert data["activity"]["latest_night"]["project_unnamed"] is True
    # 原始 cwd 不许留在产物里（它会带着目录名）
    assert "cwd" not in data["activity"]["latest_night"]


def test_default_workspace_never_reaches_the_card(tmp_path: Path,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    """端到端：census → 叙事 → 渲染，卡上一个字都不出现；项目位只印那句聚合展示名。"""
    data = _scan(tmp_path, monkeypatch, [(WORKSPACE_DIR, "2026-09-02T04:20:00", 4)])
    bundle = angles.build(data)
    story = nar.build(data, angle=bundle)
    html = render.render_html(data, story, semantic=semantics.build(data), themes=themes.build(data),
                              angles=bundle, lang="zh", theme="auto")
    assert "Default Workspace" not in html, "默认工作目录名上了卡"
    assert "default-workspace" not in html.lower()
    assert "default workspace" not in html.lower()
    # 聚合行那句展示名是被印出来的（来自数据，不是模板里写死的第二份文案）
    assert census.UNNAMED_PROJECT_LABEL in html
    # 五屏都在，说明这次渲染是真渲染，不是提前 bail
    for screen in ("p1", "p2", "p3", "p4", "p5"):
        assert f'id="{screen}"' in html


def test_named_project_card_is_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """对照组：真项目名目录 → 项目位仍是真名字，一个 unnamed 标记都不带（新词没有误伤）。"""
    data = _scan(tmp_path, monkeypatch, [(NAMED_DIR, "2026-09-02T10:00:00", 4)])
    projects = data["projects"]
    assert projects["count"] == 1 and projects["unnamed"] == 0
    row = projects["top"][0]
    assert row["name"] == "Ledger Api"
    assert not row.get("unnamed") and "unnamed_label" not in row
    assert data["activity"]["busiest_day"]["project"] == "Ledger Api"
    assert "project_unnamed" not in data["activity"]["busiest_day"]


# ---------------------------------------------------------------- 4. 另一条按名字认项目的入口（画像）
class _Context:
    """最小的 `FamiliarContext`：只提供本项目要问的三个方法（其余按协议缺省）。"""

    def __init__(self, projects: tuple[str, ...]) -> None:
        self._projects = projects
        self.goals: tuple[str, ...] = ()
        self.claims: tuple[str, ...] = ()
        self.portrait: dict = {}

    def project_names(self) -> tuple[str, ...]:
        return self._projects

    def scrub(self, text: str) -> str:
        return text

    def is_empty(self) -> bool:
        return False


def test_context_project_names_skip_placeholders() -> None:
    """Familiar 画像的 `project_names()` 绕过 census：占位名在那里也要被跳过，退到下一条真名字。"""
    only_placeholder = angles._facts(census_fixture(), {}, angles._context_signals(
        _Context(("Default Workspace",))))
    assert only_placeholder["project"] == "Familiar", "画像里的默认目录名顶掉了 census 的真项目名"

    mixed = angles._facts(census_fixture(), {}, angles._context_signals(
        _Context(("default-workspace", "Ledger Api"))))
    assert mixed["project"] == "Ledger Api"

    # 直调本模块、递一份没洗过的 census：top 里的占位名同样要跳过
    dirty = census_fixture()
    dirty["projects"]["top"] = [{"name": "Default Workspace", "sessions": 214, "tokens": 91_000_000},
                                {"name": "Ledger Api", "sessions": 120, "tokens": 41_000_000}]
    facts = angles._facts(dirty, {}, None)
    assert facts["project"] == "Ledger Api"
    assert "Default Workspace" not in json.dumps(
        angles.build(dirty, "hype")["insights"], ensure_ascii=False)
