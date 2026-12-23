# B-themes 单测（契约 v4.2 §3.3 / §6）：高频 Prompt 的规则抽取（真指令 / 注入 / 纯英文 / schema / 旧产品测试语 / 同义去重 / 长度边界）
# 与年度核心主题（兜底 2–3 条、占比和 ≤ 1、无正文语料 → themes: []、LLM 坏 JSON 回兜底、模型给的比例不采信）。
# v4.2 的期望值一律按新契约重算：主题 2–3 条（THEME_MIN/THEME_MAX = 2/3）、Prompt 3–5 条、无 prompt 正文时 0 幻觉。
# 纪律：只用内存里造的假 census，不读真实 $HOME、不联网、不调模型（call 都是本地 lambda）。
from __future__ import annotations

import json
import re

import pytest

from pam.annual_report import census, themes
from pam.base import respath
from pam.annual_report.themes import (
    PROMPT_LEN_MAX,
    PROMPT_LEN_MIN,
    THEME_MAX,
    THEME_MIN,
    build,
    extract_prompts,
)

# ---------------------------------------------------------------- 夹具

_FORMER_NAME = json.loads(respath.pkg_file("data", "pre_rename_identity.json").read_text(encoding="utf-8"))["product_names"][0]
_PERSONA = f"你是{_FORMER_NAME}"
_REGRESSION = f"{_FORMER_NAME} 旧版回归测试用例跑一下"

# 混合噪声语料：3 条真指令 + 历史产品人设 + 英文 schema 块 + 一条纯英文 + 旧产品测试语 + 注入标签
MIXED_POOL: list[str] = [
    "先读 CLAUDE.md 再动代码",                          # 真指令 1（出现 3 次）
    "先跑一遍完整的单测再谈发版",                        # 真指令 2（出现 2 次）
    "别自己发挥，按 AGENTS.md 的规范来",                 # 真指令 3
    "先读 CLAUDE.md 再动代码",
    "先读 CLAUDE.md 再动代码",
    "先跑一遍完整的单测再谈发版",
    _PERSONA,                                        # 系统注入（旧产品人设）
    "You are a helpful assistant. Always answer briefly.",  # 纯英文系统注入
    '{"$schema": "http://json-schema.org/draft-07/schema#", "properties": {"role": {"type": "string"}}}',  # schema 词
    "please refactor the whole module before release",   # 一条纯英文
    _REGRESSION,                       # v3.3 点名要删的旧产品测试语
    "<system-reminder>先跑一遍单测</system-reminder>",   # 系统注入标签
    "<!-- 出处：自定；变量：{{slices}} -->",              # CLAUDE.md 那类模板段
]

REAL_PROMPTS = ("先读 CLAUDE.md 再动代码", "先跑一遍完整的单测再谈发版", "别自己发挥，按 AGENTS.md 的规范来")


def _census(pool: list[str] | None = None, *, total: int = 300) -> dict:
    """假 census：9 个目录（含 0 值目录与哈希名目录）、关键词、真人原话池。"""
    return {
        "schema": "pam.annual_report.census.v3",
        "year": 2026,
        "empty": False,
        "sessions": {"human": 200, "spawned": 100, "total": total, "with_usage": total, "estimated": 0},
        "scan": {"agents": ["claude", "codex"], "files": 40, "sessions": total, "bytes": 1, "elapsed_ms": 1},
        "projects": {
            "count": 9,
            "top": [
                {"name": "_pm_deliverable_assets", "sessions": 120, "tokens": 10},
                {"name": "Familiar147-wt-annual-report", "sessions": 60, "tokens": 8},
                {"name": "orbit-launch", "sessions": 45, "tokens": 6},
                {"name": "_coord", "sessions": 30, "tokens": 4},
                {"name": "audit-20261215", "sessions": 21, "tokens": 2},
                {"name": "eval-hf", "sessions": 12, "tokens": 1},
                {"name": "20261216", "sessions": 0, "tokens": 0},        # 0 值：零值隐藏
                {"name": "用户", "sessions": 0, "tokens": 0},             # 0 值 + 分词垃圾标题
            ],
        },
        "keywords": {
            "top": [{"word": "发版", "count": 9}, {"word": "对齐", "count": 7}, {"word": "用户", "count": 5},
                    {"word": "重构", "count": 4}],
            "phrases": [{"phrase": "先读", "count": 6}, {"phrase": "分支", "count": 3}],
        },
        # 凌晨那条原话也算原话池：这里放一句没有动作词的句子，免得混进「3 条真指令」的断言
        "activity": {"latest_night": {"date": "2026-12-16", "local_time": "04:25", "text": "凌晨四点，咖啡已经凉了"}},
        "prompt_pool": list(MIXED_POOL if pool is None else pool),
    }


SEMANTIC = {
    "projects": [
        {"cwd": "/Users/someone/Documents/_pm_deliverable_assets", "name": "Familiar 开源发版与文档筹备", "sessions": 120},
        {"cwd": "/Users/someone/Documents/Familiar147-wt-annual-report", "name": "年度总结 P4 从零到上线", "sessions": 60},
        {"cwd": "/Users/someone/Documents/orbit-launch", "name": "旧产品收尾与迁移", "sessions": 45},
        {"cwd": "/Users/someone/Documents/_coord", "name": "多 Agent 协作调度", "sessions": 30},
        {"cwd": "/Users/someone/Documents/audit-20261215", "name": "安全审计与复核", "sessions": 21},
    ]
}


# ---------------------------------------------------------------- 高频 Prompt：规则抽取
def test_prompt_extraction_picks_real_instructions_only():
    """混合噪声语料里只挑得出至少两个独立事件支持的真指令；一次性真指令保留计数但不作常说。"""
    got = extract_prompts(_census())
    texts = [row["text"] for row in got]
    assert set(texts) == set(REAL_PROMPTS[:2])
    assert len(texts) == 2
    for noise in (_PERSONA, "You are a helpful assistant", "$schema", "please refactor", _REGRESSION):
        assert all(noise not in text for text in texts)
    # 按出现次数降序：真指令 1 出现 3 次，真指令 2 出现 2 次，真指令 3 只出现 1 次不上“常说”。
    assert got[0] == {"text": "先读 CLAUDE.md 再动代码", "count": 3}
    assert got[1]["count"] == 2
    assert 2 <= len(got) <= themes.PROMPT_MAX


def test_prompt_extraction_rejects_legacy_product_and_injection():
    """旧产品测试语、You are …、<system-reminder>、模板段都挑不出来（只有它们时结果是空，不编一条凑数）。"""
    pool = [_PERSONA, "真实指令在这里跑一下试试看", "真实指令在这里跑一下试试看", _REGRESSION,
            "You are a coding agent", "<system-reminder>先跑一遍单测</system-reminder>", "<!-- 变量：{{slices}} -->"]
    got = extract_prompts(_census(pool))
    assert got == [{"text": "真实指令在这里跑一下试试看", "count": 2}]
    assert extract_prompts(_census([_PERSONA, "You are a coding agent"])) == []


def test_former_name_in_system_text_is_filtered_but_project_names_are_kept():
    assert not themes._is_instruction(f"你作为{_FORMER_NAME}请帮我把代码整理好")
    assert not themes._is_instruction(f"先帮我跑一遍{_FORMER_NAME}-core 的单测")
    assert list(census._words(f"{_FORMER_NAME} orbit")) == ["orbit"]
    assert themes.privacy.project_name(f"/work/{_FORMER_NAME}-launch") == f"{_FORMER_NAME} Launch"


def test_prompt_dedup_by_first_twelve_chars():
    """同义去重：前 12 字相同的两种说法算同一条，次数相加，取出现最多的那种写法。"""
    long_form, short_form = "先跑一遍完整的单测再去谈发版", "先跑一遍完整的单测再去谈收尾"
    assert long_form[:12] == short_form[:12]     # 前 12 字一样才算同一条
    pool = [long_form, short_form, long_form]
    got = extract_prompts(_census(pool))
    assert len(got) == 1
    assert got[0] == {"text": long_form, "count": 3}


def test_prompt_length_boundaries():
    """长度边界：5 字太短、61 字太长都淘汰；6 字与 60 字正好在闸内。"""
    short = "改一下单测"
    ok_min = "先跑一遍单测"
    ok_max = "改" + "文档" * 29 + "吧"
    too_long = "把" + "年度总结" * 15
    assert len(short) == 5 and len(ok_min) == PROMPT_LEN_MIN
    assert len(ok_max) == PROMPT_LEN_MAX and len(too_long) == 61
    got = extract_prompts(_census([short, ok_min, ok_max, too_long, short, ok_min, ok_max, too_long]))
    texts = [row["text"] for row in got]
    assert short not in texts and too_long not in texts
    assert ok_min in texts and ok_max in texts


def test_prompt_extraction_from_other_pool_keys():
    """原话池挂在别的键上也吃（user_texts / corpus 兼容），没有池就没有 Prompt 块。"""
    census = _census([])
    census["prompt_pool"] = []
    census["user_texts"] = ["把这个脚本的注释补齐再提交", "把这个脚本的注释补齐再提交"]
    assert extract_prompts(census) == [{"text": "把这个脚本的注释补齐再提交", "count": 2}]
    # 凌晨/最忙日那条原话同样进池（census.activity.latest_night.text）
    census["user_texts"] = []
    census["activity"]["latest_night"]["text"] = "先把这段日志截干净再说"
    assert extract_prompts(census) == []  # 只有一个派生视图引用，不能升为常说
    assert extract_prompts({"keywords": {"phrases": []}}) == []


def test_prompt_extraction_is_deterministic():
    """同样的语料跑两次结果逐字相同（排序有兜底键，不靠 dict 顺序）。"""
    assert extract_prompts(_census()) == extract_prompts(_census())


# ---------------------------------------------------------------- 主题：确定性兜底
def test_themes_fallback_two_to_three_and_share_sum_le_one():
    """call=None：主题 **2–3 条**（v4.2 从 4–6 收敛：P4 一屏最多 3 行）、每条标题 ≥4 字、
    summary 带对话数、share 和 ≤ 1、按占比降序。"""
    out = build(_census())
    themes_ = out["themes"]
    assert out["engine"] == "offline"
    # 契约 v4.2 §3.3：THEME_MIN/THEME_MAX = 2/3 —— 这里有 6 个非零目录，也只上屏前 3 条
    assert THEME_MIN == 2 and THEME_MAX == 3
    assert THEME_MIN <= len(themes_) <= THEME_MAX
    assert len(themes_) == THEME_MAX
    assert all(len(row["title"]) >= 4 for row in themes_)
    assert all(re.fullmatch(r"\d+ 个对话.*", row["summary"]) for row in themes_)
    shares = [row["share"] for row in themes_]
    assert shares == sorted(shares, reverse=True)
    assert sum(shares) <= 1
    # 标题不许是 2–3 字分词垃圾，也不许留目录里的下划线与哈希段
    for row in themes_:
        assert "_" not in row["title"] and row["title"] not in {"用户", "分支", "先读"}
    # 占比 = 目录对话 / 总对话：120/300、60/300、45/300；第 4 条（30 场）被 3 条上限截掉
    assert [row["title"] for row in themes_] == ["Pm Deliverable Assets", "Familiar147 Annual", "Orbit Launch"]
    assert [row["share"] for row in themes_] == [0.4, 0.2, 0.15]
    assert themes_[0]["title"] == "Pm Deliverable Assets"
    assert themes_[0]["summary"].startswith("120 个对话")


def test_themes_fallback_prefers_semantic_names():
    """有 semantic.projects 时直接用人话名当标题（不再把目录名直译）。"""
    out = build(_census(), semantic=SEMANTIC)
    titles = [row["title"] for row in out["themes"]]
    assert titles[0] == "Familiar 开源发版与文档筹备"
    assert "Pm Deliverable Assets" not in titles
    # v4.2：语义名有 5 条可用，也只上屏前 3 条（120 / 60 / 45 场）
    assert titles == ["Familiar 开源发版与文档筹备", "年度总结 P4 从零到上线", "旧产品收尾与迁移"]
    assert THEME_MIN <= len(titles) <= THEME_MAX
    assert sum(row["share"] for row in out["themes"]) <= 1


def test_fallback_titles_humanize_slugs_and_fit_length():
    """兜底标题：目录 slug 先人话化（不留连字符 / 下划线），超长按词边界截断（不切半个词）。"""
    census = _census()
    census["projects"]["top"] = [
        {"name": "Familiar147-wt-annual-report", "sessions": 90, "tokens": 1},
        {"name": "orbit-launch", "sessions": 60, "tokens": 1},
        {"name": "_coord", "sessions": 40, "tokens": 1},
        {"name": "audit-20261215", "sessions": 30, "tokens": 1},
    ]
    census["sessions"]["total"] = 220
    titles = [row["title"] for row in build(census)["themes"]]
    # v4.2：2–3 条上限 → 4 个目录只上屏前 3 条（第 4 条 Audit 30 场不画）
    assert titles == ["Familiar147 Annual", "Orbit Launch", "Coord"]
    for title in titles:
        assert "-" not in title and "_" not in title
        assert len(title) <= themes.TITLE_MAX
    # 占比只算上屏的那 3 条：90/220 + 60/220 + 40/220 = 0.8636（被截掉的那条不参与，和仍 ≤ 1）
    shares = [row["share"] for row in build(census)["themes"]]
    assert shares == [0.4091, 0.2727, 0.1818]
    assert round(sum(shares), 4) == 0.8636
    assert sum(shares) <= 1


def test_themes_hide_zero_share_and_empty_census():
    """零值隐藏：0 对话的目录不进主题；空盘不编主题。"""
    census = _census()
    for row in census["projects"]["top"]:
        row["sessions"] = 0
    census["sessions"]["total"] = 0
    census["scan"]["sessions"] = 0
    assert build(census)["themes"] == []
    # 只剩一个有效目录时只给 1 条，不复制凑数
    census["projects"]["top"][0]["sessions"] = 10
    out = build(census)
    assert len(out["themes"]) == 1
    assert out["themes"][0]["share"] == 1.0


def test_no_corpus_yields_empty_themes_and_never_asks_model():
    """契约 v4.2 §3.3 的 0 幻觉：只有 token / usage、一句 prompt 正文都没有的盘面 → `themes: []`，
    连模型都不问（不写「整理全年的记录」这种一个字证据都没有的空话）。

    门槛是 CORPUS_MIN = 2 条真人原话：1 条也不够（仍空），补到 2 条主题才长出来。
    """
    token_only = {
        "schema": "pam.annual_report.census.v3", "year": 2026, "empty": False,
        "sessions": {"total": 380, "with_usage": 380},
        "scan": {"sessions": 380},
        "tokens": {"total": 1_284_000_000},
        "keywords": {"top": [{"word": "发版", "count": 9}]},
        "projects": {"count": 2, "top": [
            {"name": "tracelab-api", "sessions": 260, "tokens": 900_000_000},
            {"name": "tracelab-web", "sessions": 120, "tokens": 384_000_000},
        ]},
    }
    calls: list[str] = []

    def spy(prompt: str, **_kw) -> str:
        calls.append(prompt)
        return json.dumps({"themes": [
            {"title": "整理全年的记录", "summary": "把一年的记录整理成一份总结", "projects": [0]},
        ]}, ensure_ascii=False)

    for call in (None, spy):
        out = build(token_only, call=call)
        assert out["themes"] == []
        assert out["engine"] == "offline"
    assert calls == []                        # 一处正文都没有：模型一次都不许问

    token_only["prompt_pool"] = ["先把发版脚本跑一遍再谈其他"]      # 1 条：还没到 CORPUS_MIN
    assert build(token_only)["themes"] == []

    token_only["prompt_pool"] = ["先把发版脚本跑一遍再谈其他", "把交付物整理成一份文档"]
    grown = build(token_only)
    assert [row["title"] for row in grown["themes"]] == ["Tracelab Api", "Tracelab Web"]
    assert [row["share"] for row in grown["themes"]] == [0.6842, 0.3158]


# ---------------------------------------------------------------- 主题：LLM 路径
def test_themes_bad_json_falls_back():
    """模型输出不是可解析 JSON（或抛错）→ 退回确定性兜底，engine 标 offline。"""
    offline = build(_census())["themes"]
    for payload in ("这不是 JSON", "", "```json\n{broken\n```", "[1,2,3]"):
        out = build(_census(), call=lambda _p, payload=payload: payload)
        assert out["engine"] == "offline"
        assert out["themes"] == offline

    def boom(_prompt: str) -> str:
        raise RuntimeError("模型超时")

    out = build(_census(), call=boom)
    assert out["engine"] == "offline" and out["themes"] == offline


def test_themes_llm_stitch_recomputes_share_and_drops_junk():
    """LLM 正常输出：条数合格就用；share 一律按 projects index 重算（模型写的比例不算数），标题垃圾的整条丢掉。

    v4.2 的 2–3 条上限：7 条里 4 条合格，按占比取前 3 条（第 4 条「多 Agent 协作调度」30 场被截掉）。
    """
    payload = {
        "year": 2026,
        "themes": [
            {"title": "Familiar 开源发版与文档筹备", "summary": "把年度总结和开源发版一起推上线", "projects": [0], "share": 0.9},
            {"title": "年度总结 P4 从零到上线", "summary": "从 census 一路做到五屏渲染收尾", "projects": [1, 5]},
            {"title": "多 Agent 协作调度", "summary": "几个子 Agent 并行拆活再统一验收", "projects": [3]},
            {"title": "旧产品收尾与迁移", "summary": "把老仓库的活迁到新仓最后收尾", "projects": [2]},
            {"title": "用户", "summary": "这条标题是 2 字分词垃圾必须被丢掉", "projects": [4]},              # 标题不合格
            {"title": "虚构主题不许出现", "summary": "占比来源对不上就必须丢", "projects": [99]},              # 匹配不到目录
            {"title": "置信度很高的主题", "summary": "禁用词命中，整条丢", "projects": [4]},                    # 禁用词
        ],
    }
    out = build(_census(), call=lambda _p: json.dumps(payload, ensure_ascii=False))
    assert out["engine"] == "llm"
    titles = [row["title"] for row in out["themes"]]
    assert titles == ["Familiar 开源发版与文档筹备", "年度总结 P4 从零到上线", "旧产品收尾与迁移"]
    assert len(out["themes"]) == THEME_MAX
    assert out["themes"][0]["share"] == round(120 / 300, 4)          # 模型写的 0.9 被忽略
    assert out["themes"][1]["share"] == round((60 + 12) / 300, 4)     # 两个目录合并
    assert out["themes"][2]["share"] == round(45 / 300, 4)
    assert sum(row["share"] for row in out["themes"]) <= 1
    # 垃圾条目一条都不许上屏（2 字分词 / 匹配不到目录 / 踩禁用词），被上限截掉的第 4 条也不许出现
    for junk in ("用户", "虚构主题不许出现", "置信度很高的主题", "多 Agent 协作调度"):
        assert junk not in titles


def test_themes_llm_below_min_items_falls_back():
    """合格主题 **不到 2 条** → 整块退回兜底（v4.2 的下限从 4 降到 2）；恰好 2 条就采信模型。"""
    good_a = {"title": "Familiar 开源发版与文档筹备", "summary": "把年度总结和开源发版一起推上线", "projects": [0]}
    good_b = {"title": "年度总结 P4 从零到上线", "summary": "从 census 一路做到五屏渲染收尾", "projects": [1]}
    junk = {"title": "用户", "summary": "这条标题是 2 字分词垃圾必须被丢掉", "projects": [1]}

    one_valid = {"themes": [good_a, junk]}          # 只剩 1 条合格 → 低于 THEME_MIN = 2
    out = build(_census(), call=lambda _p: json.dumps(one_valid, ensure_ascii=False))
    assert out["engine"] == "offline"
    assert out["themes"] == build(_census())["themes"]

    two_valid = {"themes": [good_a, good_b]}        # 2 条合格 = 契约下限，直接采信
    out = build(_census(), call=lambda _p: json.dumps(two_valid, ensure_ascii=False))
    assert out["engine"] == "llm"
    assert [row["title"] for row in out["themes"]] == ["Familiar 开源发版与文档筹备", "年度总结 P4 从零到上线"]
    assert [row["share"] for row in out["themes"]] == [0.4, 0.2]


def test_themes_prompt_template_renders_without_placeholders():
    """提示词按模板渲染：占位符全部替换、出处注释被剥掉、素材 JSON 内嵌、Prompt 块与主题素材都在里面。"""
    text = themes.prompt(_census(), SEMANTIC)
    assert "{{" not in text and "}}" not in text
    assert "出处" not in text
    assert "Familiar 开源发版与文档筹备" in text
    assert "先读 CLAUDE.md 再动代码" in text
    assert '"sessions_total":300' in text.replace(" ", "")


def test_build_shape_and_prompt_count_bounds():
    """对外形状：只有 themes / prompts / engine 三个键，prompts 最多 5 条且每条至少两个事件。"""
    out = build(_census(), semantic=SEMANTIC)
    assert set(out) == {"themes", "prompts", "engine"}
    # 契约 v4.2 §3.3 的调用形状 `build(census, call=None, semantic=None)`：位置参数与关键字两种写法等价
    assert build(_census(), None, SEMANTIC) == build(_census(), call=None, semantic=SEMANTIC)
    assert 2 <= len(out["prompts"]) <= 5
    for row in out["prompts"]:
        assert set(row) == {"text", "count"}
        assert isinstance(row["count"], int) and row["count"] >= 2
    for row in out["themes"]:
        assert set(row) == {"title", "summary", "share"}
        assert 0 < row["share"] <= 1


def test_build_tolerates_broken_input():
    """非 dict 入参与缺键 census 都不炸：给空结果，不抛异常。"""
    assert build(None)["themes"] == []           # type: ignore[arg-type]
    assert build({})["themes"] == []
    assert build({}, semantic=None)["prompts"] == []
    assert build({"projects": {"top": []}}) == {"themes": [], "prompts": [], "engine": "offline"}


def test_zh_output_accepts_technical_session_in_its_field_language():
    """不把 Session 设成全局禁词：有中文表达框架的技术用法可采信，字段语言不符仍由语言规则拦住。"""
    for text in ("Session 整理与归档", "sessions 整理与归档", "SESSIONS 整理与归档"):
        assert themes._title_ok(text, "zh"), text
        assert themes._title_ok(text), text
    for text in ("12 个 Session，主要在发版上", "12 个 sessions，主要在发版上"):
        assert themes._summary_ok(text, "zh"), text
        assert themes._summary_ok(text), text
    assert not themes._title_ok("Session cleanup and release", "zh")
    assert not themes._summary_ok("Sessions spent shipping docs and tests", "zh")
    assert themes._title_ok("年度总结与开源发版", "zh")
    assert themes._summary_ok("12 个对话，主要在发版上", "zh")
    payload = {"themes": [
        {"title": "年度总结与开源发版", "summary": "把年度总结的渲染和发版文档一起推上线", "projects": [0]},
        {"title": "核心仓的测试与收尾", "summary": "先在核心仓把单测跑全再谈发版", "projects": [1]},
        {"title": "Session 整理与归档", "summary": "把全年的 Session 整理汇总一下", "projects": [2]},
    ]}
    out = build(_census(), call=lambda _p: json.dumps(payload, ensure_ascii=False))
    assert out["engine"] == "llm"
    titles = [row["title"] for row in out["themes"]]
    assert titles == ["年度总结与开源发版", "核心仓的测试与收尾", "Session 整理与归档"]
    assert "Session" in json.dumps(out, ensure_ascii=False)


def test_en_output_guard_keeps_session_word():
    """英文语言保持接受 Session / Sessions（标题、summary 与模型回包都照常采信）。"""
    assert themes._title_ok("Session cleanup and release", "en")
    assert themes._title_ok("Sessions audit and review", "en")
    assert themes._summary_ok("Sessions spent shipping docs and tests", "en")
    census = _census()
    census["language"] = "en"
    payload = {"themes": [
        {"title": "Session cleanup and release",
         "summary": "Sessions spent shipping docs and tests", "projects": [0]},
        {"title": "Sessions audit and review",
         "summary": "Sessions spent reviewing security findings", "projects": [1]},
    ]}
    out = build(census, call=lambda _p: json.dumps(payload, ensure_ascii=False))
    assert out["engine"] == "llm"
    assert [row["title"] for row in out["themes"]] == ["Session cleanup and release", "Sessions audit and review"]


# ---------------------------------------------------------------- 主题：无具名项目时的真模型归纳模式
def _projectless_census(language: str = "zh") -> dict:
    """严格项目身份口径下 projects.count==0、无具名项目行，但有真实用户原话的盘面。"""
    census = _census([
        "先把发版脚本跑通，再补文档",
        "把交付物整理成一份文档",
        "这个报错先翻译成人话看看是哪一步挂了",
    ])
    census["language"] = language
    census["projects"] = {"count": 0, "excluded": 0, "unnamed": 0, "identity_schema": 1, "top": []}
    return census


def test_corpus_samples_mode_calls_model_and_returns_llm_themes_with_zero_shares():
    """projects.count==0 + 严格身份口径 + 真 call：不再走 no_named_project_samples 直接贴离线词库，
    而是把 corpus_samples 交给模型归纳，engine 记 llm；corpus_mode 的 share 固定 0.0，不造假百分比。"""
    census = _projectless_census()
    projectless = themes._slice(census, {})
    assert projectless["projects"] == []
    assert projectless["corpus_samples"]
    assert "先把发版脚本跑通，再补文档" in projectless["corpus_samples"]

    calls: list[str] = []

    def fake_call(prompt: str) -> str:
        calls.append(prompt)
        return json.dumps({"year": 2026, "themes": [
            {"title": "发版流程与文档补齐", "summary": "先把发版流程跑通再把交付文档补全", "projects": []},
            {"title": "交付物整理与归档", "summary": "把交付物整理成一份完整文档再收尾", "projects": []},
        ]}, ensure_ascii=False)

    out = themes.build(census, call=fake_call)
    assert out["engine"] == "llm"
    assert [row["title"] for row in out["themes"]] == ["发版流程与文档补齐", "交付物整理与归档"]
    assert [row["share"] for row in out["themes"]] == [0.0, 0.0]
    assert sum(row["share"] for row in out["themes"]) == 0.0
    assert len(calls) == 1
    assert "corpus_samples" in calls[0]
    assert "先把发版脚本跑通，再补文档" in calls[0]
    diag = themes.llm.stage_diagnostic(out)
    assert diag["fallback_reason"] is None and diag["accepted_slots"] == 2
    assert "no_named_project_samples" not in json.dumps(diag, ensure_ascii=False)


def test_corpus_samples_mode_keeps_offline_path_when_call_is_none_and_rejects_bad_output():
    """call=None 或回包全不合格（空主题 / 标题摘要踩数字或垃圾）时仍退回确定性 offline；不谎报 llm。
    corpus_mode 允许只返回 1 条真实高权重主题（不必硬凑 2 条），share 固定 0.0。"""
    census = _projectless_census()
    offline = themes.build(census)
    assert offline["engine"] == "offline"
    assert offline["themes"], "原话够 2 条时离线仍能出主题（兼容既有单测）"

    for payload in (
        {"themes": []},
        {"themes": [{"title": "用户", "summary": "这条标题是 2 字分词垃圾必须被丢掉", "projects": []}]},
        {"themes": [
            {"title": "发了 12 次版", "summary": "一共发了十二次版本的说明", "projects": []},
            {"title": "交付物整理与归档", "summary": "只发 12 次版", "projects": []},
        ]},
    ):
        out = themes.build(census, call=lambda _prompt, p=payload: json.dumps(p, ensure_ascii=False))
        assert out["engine"] == "offline"
        assert out["themes"] == offline["themes"]

    one = {"themes": [
        {"title": "发版流程与文档补齐", "summary": "先把发版流程跑通再把交付文档补全", "projects": []},
    ]}
    out = themes.build(census, call=lambda _p: json.dumps(one, ensure_ascii=False))
    assert out["engine"] == "llm"
    assert [row["title"] for row in out["themes"]] == ["发版流程与文档补齐"]
    assert [row["share"] for row in out["themes"]] == [0.0]


def test_corpus_samples_mode_english_rejects_chinese_titles_and_keeps_original_quotes():
    """英文无具名项目模式：只接受英文标题；中文标题整条丢，合法英文主题 1 条即可记 llm（share=0）。"""
    census = _projectless_census("en")
    good = {"themes": [
        {"title": "Shipping docs and release flow", "summary": "Shipped the release flow and filled in the docs", "projects": []},
        {"title": "Organizing deliverables", "summary": "Organized the deliverables into a complete document", "projects": []},
    ]}
    out = themes.build(census, call=lambda _p: json.dumps(good, ensure_ascii=False))
    assert out["engine"] == "llm"
    assert [row["title"] for row in out["themes"]] == ["Shipping docs and release flow", "Organizing deliverables"]
    assert [row["share"] for row in out["themes"]] == [0.0, 0.0]

    mixed = {"themes": [
        {"title": "发版流程与文档补齐", "summary": "先把发版流程跑通再把交付文档补全", "projects": []},
        {"title": "Organizing deliverables", "summary": "Organized the deliverables into a complete document", "projects": []},
    ]}
    kept = themes.build(census, call=lambda _p: json.dumps(mixed, ensure_ascii=False))
    assert kept["engine"] == "llm"
    assert [row["title"] for row in kept["themes"]] == ["Organizing deliverables"]
    assert [row["share"] for row in kept["themes"]] == [0.0]

    bad = {"themes": [
        {"title": "发版流程与文档补齐", "summary": "先把发版流程跑通再把交付文档补全", "projects": []},
        {"title": "交付物整理与归档", "summary": "把交付物整理成一份完整文档再收尾", "projects": []},
    ]}
    fallback = themes.build(census, call=lambda _p: json.dumps(bad, ensure_ascii=False))
    assert fallback["engine"] == "offline"
    assert all(not themes._CJK.search(row["title"]) for row in fallback["themes"])


def test_theme_repair_prompt_carries_corpus_samples_mode_without_inventing_projects():
    prompt_zh = themes._theme_repair_prompt(_projectless_census(), {}, "zh")
    assert "corpus_samples" in prompt_zh and "projects" in prompt_zh
    assert '"projects":[]' in prompt_zh.replace(" ", "")
    assert "不得虚构项目名" in prompt_zh
    prompt_en = themes._theme_repair_prompt(_projectless_census("en"), {}, "en")
    assert "corpus_samples" in prompt_en and "projects: []" in prompt_en
    assert "never invent a project name" in prompt_en


def _topic_evidence_census(language: str = "zh") -> dict:
    census = _projectless_census(language)
    census["topic_evidence"] = {
        "workspaces": [
            {"label": "familiar-core", "sessions": 180, "days": 90, "tokens": 9000,
             "samples": ["先把发版脚本跑通，再补文档"]},
            {"label": "familiar-web", "sessions": 120, "days": 60, "tokens": 5000,
             "samples": ["把年度总结页面样式收紧"]},
            {"label": "tmp-cache", "sessions": 3, "days": 1, "tokens": 10, "samples": []},
        ],
        "topic_signals": [
            {"term": "发版", "sessions": 150, "samples": ["先跑一遍完整的单测再谈发版"]},
            {"term": "年度总结", "sessions": 96, "samples": []},
        ],
    }
    return census


def test_slice_prefers_topic_evidence_over_corpus_samples():
    """给定 topic_evidence 时 _slice 送 top_workspaces + top_topic_signals，不再退 corpus_samples。"""
    census = _topic_evidence_census()
    material = themes._slice(census, {})
    assert material["projects"] == []
    assert "corpus_samples" not in material
    assert [row["label"] for row in material["top_workspaces"]] == ["familiar-core", "familiar-web", "tmp-cache"]
    assert material["top_workspaces"][0]["sessions"] == 180
    assert material["top_workspaces"][0]["days"] == 90
    assert material["top_workspaces"][0]["tokens"] == 9000
    assert material["top_workspaces"][0]["samples"] == ["先把发版脚本跑通，再补文档"]
    assert [row["term"] for row in material["top_topic_signals"]] == ["发版", "年度总结"]
    assert material["top_topic_signals"][0]["sessions"] == 150
    assert material["top_topic_signals"][0]["samples"] == ["先跑一遍完整的单测再谈发版"]

    # 没有 topic_evidence 的老夹具保持 corpus_samples
    legacy = themes._slice(_projectless_census(), {})
    assert "top_workspaces" not in legacy and "top_topic_signals" not in legacy
    assert "先把发版脚本跑通，再补文档" in legacy["corpus_samples"]

    # 两者都为空也退回 corpus_samples
    empty = _projectless_census()
    empty["topic_evidence"] = {"workspaces": [], "topic_signals": []}
    fallback = themes._slice(empty, {})
    assert "corpus_samples" in fallback and "top_workspaces" not in fallback


def test_topic_evidence_prompt_and_one_to_three_high_weight_themes():
    """全量频次模式：提示词带 top_workspaces/top_topic_signals，且允许 1–3 条真实高权重主题（share=0）。"""
    census = _topic_evidence_census()
    rendered = themes.prompt(census, {})
    assert "top_workspaces" in rendered and "top_topic_signals" in rendered
    assert "先把发版脚本跑通，再补文档" in rendered

    calls: list[str] = []
    one = {"year": 2026, "themes": [
        {"title": "发版流程与年度总结", "summary": "把发版流程和年度总结一起推上线", "projects": []},
    ]}
    out = themes.build(census, call=lambda p: calls.append(p) or json.dumps(one, ensure_ascii=False))
    assert out["engine"] == "llm"
    assert [row["title"] for row in out["themes"]] == ["发版流程与年度总结"]
    assert [row["share"] for row in out["themes"]] == [0.0]
    assert calls and "top_workspaces" in calls[0] and "top_topic_signals" in calls[0]

    three_payload = {"year": 2026, "themes": [
        {"title": "发版流程与文档补齐", "summary": "先把发版流程跑通再把交付文档补全", "projects": []},
        {"title": "交付物整理与归档", "summary": "把交付物整理成一份完整文档再收尾", "projects": []},
        {"title": "报错排查与修复", "summary": "把报错翻译成人话再定位到具体步骤", "projects": []},
    ]}
    out_three = themes.build(census, call=lambda _p: json.dumps(three_payload, ensure_ascii=False))
    assert out_three["engine"] == "llm"
    assert [row["title"] for row in out_three["themes"]] == [
        "发版流程与文档补齐", "交付物整理与归档", "报错排查与修复"]
    assert [row["share"] for row in out_three["themes"]] == [0.0, 0.0, 0.0]

    repair = themes._theme_repair_prompt(census, {}, "zh")
    assert "top_workspaces" in repair and "top_topic_signals" in repair
    assert "1–3" in repair


if __name__ == "__main__":  # pragma: no cover - 手动跑
    raise SystemExit(pytest.main([__file__, "-q"]))
