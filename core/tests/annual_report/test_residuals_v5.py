# v5 遗留收口（上一轮 Worker 点名的两处小残，各一条回归）：
#   1. themes 见到裸 `**` 整条丢 → 改成「剥符号、留文字」（除非剥完为空）。
#      `_MD_FRAGMENT` / `_SCREEN_GATE` 里都有 `\*\*`，他自己加粗强调的那句话就被当成 Markdown 碎片整条扔掉，
#      进不了 p4 气泡与主题语料。上游三个原话出口（census 的 quotes / semantics 的语义素材 / narrative 的金句）
#      已经统一成剥符号留文字，themes 跟上同一口径；只有纯 `**` / `** **`（剥完为空）才继续按脏句丢。
#   2. census._rollup_name_ok 不认 workspace 族 → 复用 privacy 的占位名判据（同一份词表，不另开第二份）。
#      某个 Agent 的名字就叫 `Workspace` 时，聚合行会印出「Workspace 里的日常」；现在这种名字带占位族词的
#      说法被挡掉、退回「这一年的随手记录」，而「Claude Code 里的日常」照旧放行。
# 纪律：只用内存里造的假 census，不读真实 $HOME、不联网、不调模型（call=None 走确定性兜底）。
from __future__ import annotations

import json

from pam.annual_report import census, themes
from pam.annual_report.census import _rollup_name_ok

BOLD_LINE = "**重点**这段"          # 他把这句话加粗强调过：符号不是脏内容，字要留下
BOLD_PLAIN = "重点这段"             # 剥符号之后的展示形态
BOLD_ONLY = ("**", "** **", "****")  # 剥完为空的三种写法：仍然整条丢
REAL_PROMPTS = ("先读 CLAUDE.md 再动代码", "先跑一遍完整的单测再谈发版")


def _census() -> dict:
    """假 census：3 个具名目录（第一个目录的原话就是那句加粗强调）+ 两条真指令。"""
    return {
        "schema": "pam.annual_report.census.v3",
        "year": 2026,
        "empty": False,
        "sessions": {"human": 120, "spawned": 40, "total": 160, "with_usage": 160, "estimated": 0},
        "scan": {"agents": ["claude", "codex"], "files": 40, "sessions": 160, "bytes": 1, "elapsed_ms": 1},
        "projects": {
            "count": 3,
            "top": [
                {"name": "_pm_deliverable_assets", "sessions": 80, "tokens": 10, "quotes": [BOLD_LINE]},
                {"name": "Familiar147-wt-annual-report", "sessions": 50, "tokens": 8,
                 "quotes": [REAL_PROMPTS[0]]},
                {"name": "orbit-launch", "sessions": 30, "tokens": 6, "quotes": [REAL_PROMPTS[1]]},
            ],
        },
        "keywords": {"top": [{"word": "发版", "count": 9}, {"word": "对齐", "count": 7}], "phrases": []},
        "prompt_pool": [BOLD_LINE, *REAL_PROMPTS],
    }


# ---------------------------------------------------------------- 残 1：粗体记号不再吃掉整条原话


def test_bold_sentence_keeps_its_words():
    """`**重点**这段` 不再被整条丢：剥符号、留文字，字进语料（标题 / 摘要里没有 `**`，但有文字）。"""
    assert themes._dirty(BOLD_LINE) is False                     # 整条不再判脏
    assert themes._dirty(BOLD_PLAIN) is False
    # 三条出口都只剩文字：语料 / 项目原话 / 展示形态
    corpus = themes._corpus(_census())
    assert BOLD_PLAIN in corpus
    assert all("**" not in text for text in corpus)
    assert themes._row_texts({"quotes": [BOLD_LINE]}) == [BOLD_PLAIN]
    assert themes._tidy(BOLD_LINE) == BOLD_PLAIN
    assert themes._clean_entry(BOLD_LINE) == BOLD_PLAIN
    out = themes.build(_census())
    blob = json.dumps(out["themes"], ensure_ascii=False)
    assert "**" not in blob                                      # 符号一个都不上屏
    assert BOLD_PLAIN in blob                                    # 他的话还在（不是空壳摘要）


def test_bold_only_sentences_are_still_dropped():
    """纯 `**` / `** **` / `****` 剥完为空：没有文字可留，仍然整条丢，不进语料也不进 Prompt 块。"""
    for raw in BOLD_ONLY:
        assert themes._dirty(raw) is True, f"剥完为空的 {raw!r} 居然判成干净"
    data = _census()
    data["prompt_pool"] = [*BOLD_ONLY, *REAL_PROMPTS, *REAL_PROMPTS]
    data["projects"]["top"][0]["quotes"] = list(BOLD_ONLY)
    corpus = themes._corpus(data)
    assert corpus and all(themes._CJK.search(text) for text in corpus)   # 留下来的每条都有汉字
    out = themes.build(data)
    assert "**" not in json.dumps(out, ensure_ascii=False)
    # 抽出来的 Promp 只剩那两条真指令（打分排序会换顺序，比集合）
    assert {row["text"] for row in out["prompts"]} == set(REAL_PROMPTS)


# ---------------------------------------------------------------- 残 2：聚合行复用 privacy 的占位名判据


def test_rollup_name_rejects_placeholder_family_words():
    """名字里带占位族词（workspace / default / project / 未命名）就换说法；真名字照旧放行。"""
    assert _rollup_name_ok("Workspace 里的日常") is False          # Agent 的名字就叫 Workspace
    assert _rollup_name_ok("Claude Code 里的日常") is True          # 真名字不受影响
    assert _rollup_name_ok("Default-Workspace 里的日常") is False   # 分隔符容错：同一个判据
    assert _rollup_name_ok("Project 2 里的日常") is False
    assert _rollup_name_ok("未命名 里的日常") is False
    # 判据只有一份：privacy 说是占位名，聚合行就不许用
    assert census.privacy.is_placeholder_project("Workspace") and not _rollup_name_ok("Workspace 里的日常")

    # 实际效果：主力 Agent 叫 `Workspace` → 退回「这一年的随手记录」；叫 `Claude Code` → 保留那句说法
    workspace_rows = [{"id": "workspace", "name": "Workspace", "sessions": 9}]
    claude_rows = [{"id": "claude", "name": "Claude Code", "sessions": 9}]
    assert census._rollup_name(workspace_rows, 10)[0] == census.UNNAMED_ROLLUP_PLAIN
    assert census._rollup_name(claude_rows, 10)[0] == "Claude Code 里的日常"
