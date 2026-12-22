# v5 核对口径自检（G1 误判的收口）：主对话里的助手拿到 annual_report 产物后，会拿**字面目录名**（例如
# `Familiar147-wt-annual-report`）去产物 HTML 里搜，搜不到就把正确的 census 账本判成错的、要求重扫。
# 根因是卡片上的项目名是**展示名**（人话化 / 用户自己在 work_graph 里起的名字 / 二级归纳），本来就不等于目录名。
#
# 本文件守三件事（只加字段、不改既有键含义）：
#   ① `rpc._payload(...)` 的返回体带 `verify` / `census_digest` / `projects`：
#      hint 里明确写「展示名」与「不要拿目录名字面搜」，digest 的核对字段都在且值取自 census（不取叙事）；
#   ② 工具卡文案把口径写清了（描述里出现「展示名」），且用户可见文案 0 禁用词（含「会话」）；
#   ③ `latest` 的两个分支（空态 / 有产物）同样带 `verify` / `census_digest`——只读这条也能核对，不必搜 HTML。
from types import SimpleNamespace

import pam.annual_report.rpc as rpc
from pam.tools.annual_report import annual_report_tool

# 契约 §0 / §3.2 的禁用词（硬锁含「会话」这四个旧卡片名）：工具文案里一个都不许出现。
BANNED = ("会话", "损友锐评", "离谱夸夸榜", "《人物》侧写", "年度确诊单",
          "AI 分身", "数字分身", "热敏小票", "跨平台武器库", "武器库", "邮票", "指挥句式", "含估算来源",
          "含代理价", "置信度", "硅谷 VC", "VC 尽调", "深夜咨询师", "确诊病历体", "Bonjour", "6 屏")

DIGEST_KEYS = {"tokens_total", "sessions_total", "projects_count", "projects_unnamed",
               "agents_count", "range", "long_context_sessions"}

# 盘面：项目名是**展示名**（人话化之后的「Familiar 开源发版」），跟目录名（familiar-147）不是一回事。
CENSUS = {
    "schema": "pam.annual_report.census/1",
    "year": 2026, "timezone": "Asia/Shanghai", "language": "zh",
    "generated_at": "2026-12-16T12:00:00+08:00", "empty": False,
    "tokens": {"total": 2_450_000_000},
    "cost": {"usd": 1234.5, "currency": "USD", "long_context_sessions": 12},
    "sessions": {"human": 190, "spawned": 230, "total": 420},
    "agents": [{"id": "claude", "name": "Claude", "sessions": 300}, {"id": "codex", "name": "Codex", "sessions": 120}],
    "projects": {"count": 7,
                 "top": [{"name": "Familiar 开源发版", "sessions": 120, "tokens": 900},
                         {"name": "文档与评测", "sessions": 80, "tokens": 500}]},
    "activity": {"first_day": "2026-01-04", "last_day": "2026-12-14", "days_active": 210},
}

# 叙事：故意塞进另一套数字，用来证明 digest 取的是 census 而不是叙事文本。
NARRATIVE = {"engine": "llm", "headline": "这一年你把工具当成了同事", "subtag": "+ 凌晨四点调间距",
             "tokens": {"total": 1}, "sessions": {"total": 1}, "projects": {"count": 1}, "agents": []}

ANGLES = {"angle": "diagnosis", "angle_title": "诊断的那一版", "verdict_title": "把工具当同事",
          "insights": [{"text": "凌晨四点还在调间距"}], "golden_quote": "写完这一版，天才刚亮"}
THEMES = {"themes": [{"title": "Familiar 发版与开源"}], "prompts": [{"text": "先读 CLAUDE.md 再动代码"}]}


def payload(**over) -> dict:
    """直接调 `_payload`（不走扫盘 / 渲染）：本文件只验返回体的核对字段。"""
    kw = dict(art={"artifact_id": "art_1", "presentation_id": "wgt_1", "embed_token": "emb_1"},
              census=CENSUS, narrative=NARRATIVE, angles=ANGLES, themes=THEMES,
              labels=[{"id": "grinder", "label": "真·肝帝"}],
              audit={"checked": 7, "leaks": 0}, llm="live",
              timings={"semantics_ms": 10, "themes_ms": 20, "angles_ms": 30},
              title="2026 年终总结", generated_at="2026-12-16T12:30:00+08:00", lang="zh")
    kw.update(over)
    return rpc._payload(**kw)


# ───────────────────────── ① verify：口径三条 ─────────────────────────
def test_verify_says_projects_are_display_names_and_how_to_check():
    """`verify` 明说「项目名是展示名」+「不要按目录名字面搜」，并把数字来源钉成扫描结果。"""
    v = payload()["verify"]
    assert v["projects_are_display_names"] is True
    assert v["counts_from"] == "scan"
    hint = v["hint"]
    assert "展示名" in hint, "hint 必须写明项目名是展示名（助手就是在这里误判的）"
    assert "不要" in hint and "目录名" in hint, "hint 必须写明不要拿目录名字面匹配"
    assert "HTML" in hint, "hint 要指回返回体的数字，别去 HTML 里搜字"
    assert [w for w in BANNED if w in hint] == [], "hint 是给模型看的文案，禁用词 0 命中"


def test_verify_is_stable_with_and_without_artifact():
    """同一份盘面，产物落成 / 没落成（ok=False）时 verify 一模一样：口径不随产物成败变。"""
    ok, bad = payload(), payload(art={})
    assert ok["verify"] == bad["verify"] == rpc._verify_block()
    assert (ok["ok"], bad["ok"]) == (True, False)


# ───────────────────────── ② census_digest 的值取自 census ─────────────────────────
def test_census_digest_has_seven_keys_and_reads_census_not_narrative():
    """摘要保留七个键，数字取自 census，忽略叙事里的 1 / 1 / 1。"""
    d = payload()["census_digest"]
    assert set(d) == DIGEST_KEYS, f"digest 键对不上：{sorted(d)}"
    assert d["long_context_sessions"] == 12
    assert d["tokens_total"] == CENSUS["tokens"]["total"] == 2_450_000_000
    assert d["sessions_total"] == CENSUS["sessions"]["total"] == 420
    assert d["projects_count"] == CENSUS["projects"]["count"] == 7
    assert d["agents_count"] == len(CENSUS["agents"]) == 2
    assert d["range"] == {"first_day": "2026-01-04", "last_day": "2026-12-14"}
    # 叙事里塞的 1 / 1 / 1 一个都没被读出去
    assert (d["tokens_total"], d["sessions_total"], d["projects_count"]) != (1, 1, 1)


def test_census_digest_keeps_seven_keys_for_empty_census():
    """空盘保留七个键，长上下文对话数和起止日为 None，无名项目标记为 False，其余计数为 0。"""
    d = payload(census={})["census_digest"]
    assert set(d) == DIGEST_KEYS
    assert (d["tokens_total"], d["sessions_total"], d["projects_count"], d["agents_count"]) == (0, 0, 0, 0)
    assert d["long_context_sessions"] is None
    assert d["range"] == {"first_day": None, "last_day": None}


# ───────────────────────── ③ projects：展示名 + 次数 ─────────────────────────
def test_projects_brief_carries_count_and_display_names():
    """`projects` 与 census.projects 同源同键名：count 是目录数，top 里是展示名 + 次数。"""
    p = payload()["projects"]
    assert p["count"] == 7
    assert [r["name"] for r in p["top"]] == ["Familiar 开源发版", "文档与评测"]
    assert [r["sessions"] for r in p["top"]] == [120, 80]
    assert all("unnamed" not in r for r in p["top"]), "有名字的行不带 unnamed"
    # 名字为空（占位）的那种行才标 unnamed：这是唯一不能按名字认的一类
    blank = payload(census={**CENSUS, "projects": {"count": 1, "top": [{"name": "", "sessions": 3}]}})["projects"]
    assert blank["top"] == [{"name": "", "sessions": 3, "unnamed": True}]


def test_payload_keeps_the_old_keys_meaning():
    """只加不改：老键（tokens_total / sessions / cost_usd / ok / note）取值与既有口径一致。"""
    r = payload()
    assert (r["tokens_total"], r["sessions"], r["cost_usd"]) == (2_450_000_000, 420, 1234.5)
    assert (r["ok"], r["note"], r["headline"]) == (True, rpc.OK_NOTE, NARRATIVE["headline"])


# ───────────────────────── ④ 工具说明写清口径 ─────────────────────────
def test_tool_description_says_display_names_and_has_no_banned_words():
    """工具卡描述里出现「展示名」；整张卡的用户可见文案 0 禁用词（含「会话」）。"""
    tool = annual_report_tool()
    assert "展示名" in tool.description, "工具描述必须写明「项目名是展示名，不是目录名」"
    assert "census_digest" in tool.description and "verify" in tool.description, "描述里要指向可核对的两块"
    assert {name for name, action in tool.actions.items() if action.read_only} == {"usage", "latest"}
    assert "无需先生成报告" in tool.actions["usage"].description
    assert "仅重查数字用 usage" in tool.actions["generate"].description
    assert "latest" in tool.actions and "verify" in tool.actions["latest"].description
    assert "census_digest" in tool.actions["latest"].description
    texts = [tool.description, tool.summary] + [a.description for a in tool.actions.values()]
    hits = sorted({w for w in BANNED for t in texts if w in t})
    assert hits == [], f"工具文案里有禁用词：{hits}"
    assert "5 屏" in tool.description, "v3.3 的「5 屏」这句不许被顺手改掉"


# ───────────────────────── ⑤ latest：只读这条也能核对 ─────────────────────────
def app_of(tmp_path) -> SimpleNamespace:
    """latest 只读落盘状态：给一个只有数据目录的 App 就够（不碰库、不碰工作区）。"""
    return SimpleNamespace(cfg=SimpleNamespace(data_dir=tmp_path / "data", language="zh"))


def test_latest_carries_verify_and_digest_in_both_branches(tmp_path):
    """latest 空态与有产物两个分支都带 verify / census_digest / projects：只读也能核对，不必按目录名搜 HTML。"""
    app = app_of(tmp_path)
    empty = rpc.latest(app)  # 还没生成过
    assert empty["empty"] is True
    assert empty["verify"] == rpc._verify_block()
    assert set(empty["census_digest"]) == DIGEST_KEYS
    assert empty["census_digest"]["tokens_total"] == 0 and empty["projects"] == {"count": 0, "top": []}

    # 有产物：把一份状态按落盘形状写进去（census 里的数字与叙事里的不一样，验 digest 只吃 census）
    rpc.save_state(app, {"year": 2026, "timezone": "Asia/Shanghai", "language": "zh",
                         "generated_at": "2026-12-16T12:30:00+08:00",
                         "artifact": {"artifact_id": "art_1", "presentation_id": "wgt_1", "embed_token": "emb_1"},
                         "census": CENSUS, "narrative": NARRATIVE, "angles": ANGLES, "themes": THEMES,
                         "labels": [{"id": "grinder", "label": "真·肝帝"}],
                         "meta": {"llm": "live", "semantics_ms": 10, "themes_ms": 20, "angles_ms": 30}})
    r = rpc.latest(app)
    assert (r["ok"], r["artifact_id"], r["empty"]) == (True, "art_1", False)
    assert r["verify"] == rpc._verify_block() and "展示名" in r["verify"]["hint"]
    assert r["census_digest"] == payload()["census_digest"], "latest 的 digest 必须与 generate/reangle 同一份口径"
    assert [x["name"] for x in r["projects"]["top"]] == ["Familiar 开源发版", "文档与评测"]
