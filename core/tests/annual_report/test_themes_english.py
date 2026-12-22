# P4 主题层的英文行为（`census.language == "en"`）：系统标题 / 主题摘要 / 动作说明 / 离线文案
# 全部生成英文，同时保留用户项目名、逐字原话、真实 Session 计数与原有隐私过滤。
#
# 纯函数测试：不建 App、不读 $HOME / PAM_HOME / PAM_AGENT_HOME、不联网、不调真实模型。
# 中文口径由既有的 test_themes_v33 / test_semantics_themes_v5 守住——这里也逐条对照，
# 证明英文分支是加出来的，没有替换或删除中文。
from __future__ import annotations

import json
import re

import pytest

from pam.annual_report import themes

CJK = re.compile(r"[\u4e00-\u9fff]")
HIS_QUOTE = "那你直接去读那个对话啊"
ACTION_QUOTE = "先把文档补一下再发版"
QUIET_QUOTE = "只回复 OK"
LOW_QUOTE = "这个先放着"
DEBUG_QUOTE = "渲染那块先修一下"


def has_cjk(text: object) -> bool:
    return bool(CJK.search(str(text or "")))


def has_cjk_outside_quotes(text: object) -> bool:
    """摘要里的中文只允许来自逐字原话；外框必须是英文。"""
    body = str(text or "")
    for quote in (HIS_QUOTE, ACTION_QUOTE, QUIET_QUOTE, LOW_QUOTE, DEBUG_QUOTE):
        body = body.replace(quote, "")
    return has_cjk(body)


def census(language: str = "en", *, projects: list[dict] | None = None,
           pool: list[str] | None = None, total: int | None = None,
           keywords: list[dict] | None = None) -> dict:
    """形状照契约的合成 census：`language` 是唯一语言开关，数字与目录名不指向任何真实数据。"""
    projects = projects if projects is not None else [
        {"name": "Docs Site", "sessions": 60, "quotes": [ACTION_QUOTE]},
        {"name": "Night Owl", "sessions": 30, "quotes": [QUIET_QUOTE]},
        {"name": "Quiet Lab", "sessions": 10},
    ]
    sessions = sum(int(row.get("sessions") or 0) for row in projects)
    return {
        "schema": "pam.annual_report.census.v3",
        "year": 2026,
        "language": language,
        "empty": False,
        "sessions": {"total": sessions if total is None else total},
        "scan": {"sessions": sessions if total is None else total},
        "projects": {"count": len(projects), "top": projects},
        "keywords": {"top": keywords or []},
        "prompt_pool": list(pool if pool is not None else [ACTION_QUOTE, QUIET_QUOTE]),
    }


def sparse_one_project(language: str = "en") -> dict:
    """极稀疏：只有一个具名目录、两句原话；其余素材全空。"""
    return census(language, projects=[{"name": "Only Project", "sessions": 3,
                                      "quotes": [QUIET_QUOTE, LOW_QUOTE]}],
                  pool=[QUIET_QUOTE, LOW_QUOTE], total=3)


# ---------------------------------------------------------------- ① 英文离线产物
def test_english_offline_themes_are_english_and_keep_contract() -> None:
    """三档证据各出一条：动作 / 原话 / 只有数字，外框全英文，结构仍是 {title, summary, share}。"""
    out = themes.build(census("en"))
    rows = out["themes"]
    assert out["engine"] == "offline"
    assert themes.THEME_MIN <= len(rows) <= themes.THEME_MAX
    assert all(set(row) == {"title", "summary", "share"} for row in rows)
    assert all(not has_cjk(row["title"]) for row in rows), rows
    assert all(not has_cjk_outside_quotes(row["summary"]) for row in rows), rows
    assert [row["share"] for row in rows] == sorted((row["share"] for row in rows), reverse=True)
    assert sum(row["share"] for row in rows) <= 1
    for row in rows:
        assert re.match(r"^\d[\d,]* Sessions?\b", row["summary"]), row["summary"]

    # 动作说明走英文（原话里的「文档 / 发版」照样认得出，只是显示成英文动作）
    assert "shipping" in rows[0]["summary"] and "writing docs" in rows[0]["summary"]
    # 「常说的是」：原话逐字保留，外框英文
    assert f'most often saying "{QUIET_QUOTE}"' in rows[1]["summary"]
    # 「来来回回都在这一摊」：没有原话时只有数字与位置
    assert rows[2]["summary"] == "10 Sessions kept circling back to this one"


def test_chinese_offline_themes_stay_chinese() -> None:
    """同一份盘面的中文分支统一写「对话」：仍是「个对话 / 常说的是 / 来来回回都在这一摊」。"""
    rows = themes.build(census("zh"))["themes"]
    summaries = [row["summary"] for row in rows]
    assert summaries == [
        "60 个对话，主要在发版、写文档上",
        f"30 个对话，常说的是「{QUIET_QUOTE}」",
        "10 个对话来来回回都在这一摊",
    ]
    assert all(has_cjk(row["summary"]) for row in rows)
    assert "Session" not in "".join(summaries)


def test_english_summary_frames_cover_three_evidence_levels() -> None:
    """三档句式逐条可命中；单数 Session 不写成 1 Sessions。"""
    action = themes._summary({"sessions": 841, "texts": [ACTION_QUOTE]}, 0, "en")
    quote = themes._summary({"sessions": 841, "texts": [QUIET_QUOTE]}, 1, "en")
    plain = themes._summary({"sessions": 841, "texts": []}, 2, "en")
    assert action == "841 Sessions, mostly spent on shipping, writing docs"
    assert quote == f'841 Sessions, most often saying "{QUIET_QUOTE}"'
    assert plain == "841 Sessions kept circling back to this one"
    assert themes._summary({"sessions": 1, "texts": []}, 0, "en").startswith("1 Session ")


# ---------------------------------------------------------------- ② 稀疏数据 / 空盘
def test_english_sparse_census_is_english_and_honest() -> None:
    """只剩一个目录也出英文，不复制凑数；空盘 / 只有计数没有正文时是 []，不编主题。"""
    out = themes.build(sparse_one_project("en"))
    assert len(out["themes"]) == 1
    row = out["themes"][0]
    assert not has_cjk(row["title"]) and not has_cjk_outside_quotes(row["summary"])
    assert row["summary"] == f'3 Sessions, most often saying "{QUIET_QUOTE}"'

    empty = census("en", projects=[{"name": "Empty Lab", "sessions": 0}], pool=[], total=0)
    assert themes.build(empty)["themes"] == []

    token_only = census("en", projects=[{"name": "Token Only", "sessions": 90}], pool=[], total=90)
    calls: list[str] = []

    def spy(prompt: str, **_kwargs: object) -> str:
        calls.append(prompt)
        return json.dumps({"themes": []})

    assert themes.build(token_only, call=spy)["themes"] == []
    assert calls == []          # 一处正文都没有：英文也不问模型


def test_english_one_project_never_pads_to_three() -> None:
    """不上屏零值、也不复制主题凑 2–3 条：只有一个有效目录就只给一条。"""
    out = themes.build(sparse_one_project("en"))
    assert len(out["themes"]) == 1
    assert out["themes"][0]["share"] == 1.0


def test_english_quote_only_themes_are_english_and_keep_source_quote() -> None:
    """没有可具名项目时的 G2 兜底：英文标题只由动作词拼，摘要外框英文、原话逐字；中文分支仍中文。"""
    quotes = [ACTION_QUOTE, DEBUG_QUOTE, QUIET_QUOTE]
    board = census("en", projects=[{"name": "project", "sessions": 10, "quotes": quotes}],
                   pool=quotes, total=10)
    english = themes.build(board)["themes"]
    assert [row["title"] for row in english] == [
        "Back and forth on shipping", "Round after round of debugging"]
    assert [row["summary"] for row in english] == [
        f'This year it was often "{ACTION_QUOTE}"',
        f'This year it was often "{DEBUG_QUOTE}"',
    ]
    assert all(not has_cjk_outside_quotes(row["summary"]) for row in english)

    chinese = themes.build({**board, "language": "zh"})["themes"]
    assert [row["title"] for row in chinese] == ["发版上的来回", "反复排障的一段"]
    assert chinese[0]["summary"] == f"这一年常挂在嘴边的是「{ACTION_QUOTE}」"


# ---------------------------------------------------------------- ③ 逐字原话 / 项目名保真
def test_english_keeps_his_original_quote_verbatim() -> None:
    """原话可以是中文：英文报告照抄，不翻译、不改写、不删。"""
    out = themes.build(census("en", pool=[HIS_QUOTE, HIS_QUOTE, QUIET_QUOTE],
                              projects=[{"name": "Chat Review", "sessions": 42, "quotes": [HIS_QUOTE]},
                                        {"name": "Night Owl", "sessions": 8, "quotes": [QUIET_QUOTE]}]))
    summary = out["themes"][0]["summary"]
    assert HIS_QUOTE in summary
    assert summary.startswith("42 Sessions")
    assert "Sessions, most often saying" in summary
    assert [row["text"] for row in out["prompts"]][0] == HIS_QUOTE


def test_english_keeps_user_project_names_including_chinese_ones() -> None:
    """用户项目名原样保留：英文名不翻译，中文项目名也不为了「全英文」被删掉或音译。"""
    rows = themes.build(census(
        "en",
        projects=[{"name": "薪酬复核", "sessions": 20, "quotes": [QUIET_QUOTE]},
                  {"name": "Familiar147", "sessions": 10, "quotes": [QUIET_QUOTE]}],
        pool=[QUIET_QUOTE, ACTION_QUOTE],
    ))["themes"]
    assert [row["title"] for row in rows] == ["薪酬复核", "Familiar147"]
    assert not has_cjk_outside_quotes(rows[0]["summary"])
    assert not has_cjk_outside_quotes(rows[1]["summary"])


def test_english_does_not_let_chinese_semantic_decoration_onto_p4() -> None:
    """语义层给英文项目名接的中文装饰不进英文标题；中文分支照旧用语义名（不删中文）。"""
    semantic = {"projects": [
        {"cwd": "", "name": "Pm Deliverable 文档与排障相关", "sessions": 120},
        {"cwd": "", "name": "Remote Ai 相关折腾", "sessions": 40},
        {"cwd": "", "name": "Default Workspace 文档相关", "sessions": 60},
    ]}
    projects = [
        {"name": "Pm Deliverable Assets", "sessions": 120, "quotes": [ACTION_QUOTE]},
        {"name": "Remote Ai", "sessions": 40, "quotes": [QUIET_QUOTE]},
        {"name": "Default Workspace", "sessions": 60},
    ]
    english = themes.build(census("en", projects=projects, pool=[ACTION_QUOTE, QUIET_QUOTE]),
                           semantic=semantic)["themes"]
    assert english
    assert all(not has_cjk(row["title"]) for row in english), english
    assert any("Pm Deliverable" in row["title"] for row in english), english
    assert all("Default Workspace" not in row["title"] for row in english)  # 占位名 + 中文装饰整条丢

    chinese = themes.build(census("zh", projects=projects, pool=[ACTION_QUOTE, QUIET_QUOTE]),
                           semantic=semantic)["themes"]
    assert [row["title"] for row in chinese] == [
        "Pm Deliverable 文档与排障相关", "Default Workspace 文档相关", "Remote Ai 相关折腾"]


# ---------------------------------------------------------------- ④ 动作说明
def test_english_action_labels_are_translated_from_the_same_hits() -> None:
    """动作词只用同一张 _ACTIVITY 表命中：中文 label 不变，英文只换措辞。"""
    assert themes._row_actions([ACTION_QUOTE], "zh") == ["发版", "写文档"]
    assert themes._row_actions([ACTION_QUOTE], "en") == ["shipping", "writing docs"]


# ---------------------------------------------------------------- ⑤ 在线提示与模型回包
def test_english_prompt_requires_english_and_keeps_material_verbatim() -> None:
    """在线那条路：英文实例的提示词显式要求英文；原话 / 项目名逐字嵌进素材，不改请求参数。"""
    text = themes.prompt(census("en"))
    assert "Language requirement: English" in text
    assert "English only" in text
    assert "never translate a quote" in text
    assert "会话" not in text          # §3.2：中文提示词只叫「对话」，旧中文称不许回来
    assert "{{" not in text and "}}" not in text
    assert '"language":"en"' in text.replace(" ", "")
    assert ACTION_QUOTE in text
    assert "Docs Site" in text
    # 中文提示词不加英文段（中文分支保持原样）
    assert "Language requirement: English" not in themes.prompt(census("zh"))


def test_english_llm_path_accepts_english_and_recomputes_share() -> None:
    """英文模型回包：英文标题 / 摘要过闸，share 仍按 projects index 从 Session 数重算。"""
    payload = {"themes": [
        {"title": "Shipping the annual report", "summary": "Shipped the release and wrote the missing docs",
         "projects": [0]},
        {"title": "Debugging the render pipeline", "summary": "Fixed the render path and re-ran the tests",
         "projects": [1]},
    ]}
    calls: list[tuple[str, dict]] = []

    def call(prompt: str, **kwargs: object) -> str:
        calls.append((prompt, dict(kwargs)))
        return json.dumps(payload)

    out = themes.build(census("en"), call=call)
    assert out["engine"] == "llm"
    assert [row["summary"] for row in out["themes"]] == [item["summary"] for item in payload["themes"]]
    assert [row["share"] for row in out["themes"]] == [0.6, 0.3]
    assert len(calls) == 1
    prompt, kwargs = calls[0]
    assert "Language requirement: English" in prompt
    assert set(kwargs) <= {"system"} and kwargs.get("system")


def test_english_llm_chinese_title_only_survives_when_it_names_a_real_project() -> None:
    """模型塞中文标题：只有它确实是用户项目名时才保留；否则整条丢，退回英文兜底。"""
    board = census("en")
    bad = {"themes": [
        {"title": "文档与排障", "summary": "把文档和排障一起做完了", "projects": [0]},
        {"title": "Shipping the annual report", "summary": "Shipped the release and wrote the missing docs",
         "projects": [0]},
    ]}
    fallback = themes.build(board, call=lambda _prompt, **_kwargs: json.dumps(bad, ensure_ascii=False))
    assert fallback["engine"] == "offline"
    assert all(not has_cjk(row["title"]) for row in fallback["themes"])

    named = census("en", projects=[{"name": "薪酬复核", "sessions": 60, "quotes": [ACTION_QUOTE]},
                                  {"name": "Render Pipeline", "sessions": 40, "quotes": [QUIET_QUOTE]}],
                   pool=[ACTION_QUOTE, QUIET_QUOTE])
    good = {"themes": [
        {"title": "薪酬复核", "summary": "Finished the reconciliation and shipped it", "projects": [0]},
        {"title": "Debugging the render pipeline", "summary": "Fixed the render path and re-ran the tests",
         "projects": [1]},
    ]}
    out = themes.build(named, call=lambda _prompt, **_kwargs: json.dumps(good, ensure_ascii=False))
    assert out["engine"] == "llm"
    assert out["themes"][0]["title"] == "薪酬复核"       # 用户项目名原样保留
    assert not has_cjk(out["themes"][0]["summary"])


def test_chinese_build_and_prompt_are_unchanged_by_the_english_branch() -> None:
    """对照：同一盘面的中文 build / prompt 不因英文分支改变（标题、摘要、句数、语言都还是中文）。"""
    zh = census("zh")
    out = themes.build(zh)
    assert out["engine"] == "offline"
    assert all(has_cjk(row["summary"]) for row in out["themes"])
    assert "Language requirement: English" not in themes.prompt(zh)
    assert '"language":"zh"' in themes.prompt(zh).replace(" ", "")


if __name__ == "__main__":  # pragma: no cover - 手动跑
    raise SystemExit(pytest.main([__file__, "-q"]))
