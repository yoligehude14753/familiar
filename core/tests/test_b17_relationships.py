# B17：圈子页不拿文件名 slug 当标题（G8-02），summary 有长度上限（G8-07），写手提示不记测试 / 指令性对话（G8-07）。
from __future__ import annotations

from pathlib import Path

from pam.mem import relationships as rel


def test_roster_does_not_show_slug_when_display_name_missing(app):
    d = app.ws.root / rel.GROUPS_DIR
    d.mkdir(parents=True, exist_ok=True)
    (d / "hiking-club-2.md").write_text("---\nsummary: 周末一起爬山的朋友。常在群里约时间\nrank: 1\n---\n# x\n", encoding="utf-8")
    (d / "book-club.md").write_text("---\ndisplay_name: 读书会\nsummary: 每月读一本书\nrank: 2\n---\n# 读书会\n", encoding="utf-8")
    names = {r["slug"]: r["display_name"] for r in app.relationships.roster()}
    assert names["hiking-club-2"] == "周末一起爬山的朋友。" and names["book-club"] == "读书会"


def test_summary_is_capped_on_sentence_boundary():
    long = "这是一个很长的群。" * 40
    out = rel.cap_summary(long)
    assert len(out) <= rel.SUMMARY_MAX and out.endswith("。")
    assert rel.cap_summary("短句") == "短句"
    assert rel.cap_summary("字" * 300).endswith("…") and len(rel.cap_summary("字" * 300)) == rel.SUMMARY_MAX
    page = rel.render_page("group", {"display_name": "群", "summary": long}, 1, "2026-11-22")
    assert long not in page


def test_writer_prompt_excludes_test_and_instruction_chat():
    text = (Path(rel.__file__).resolve().parents[1] / "prompts" / "steps" / "rel_pages.md").read_text(encoding="utf-8")
    assert "测试、调试、指令性对话" in text and "不写进任何页" in text
