# 人物页提示词契约：未了事项只含未完成项，用户字段不泄漏内部取证过程。
# 跑：uv run pytest tests/test_people_prompt.py

from pam.base import design


def test_open_threads_only_contains_unfinished_items():
    text = design.text("steps/rel_pages.md")
    assert 'open_threads：只放仍未了的事项，每行以"- [ ] "开头' in text
    assert '完成、取消或被取代就删除，绝不写"- [x] "' in text
    assert '有证据做完了改成"- [x] "' not in text


def test_user_fields_do_not_contain_evidence_reasoning():
    text = design.text("steps/rel_pages.md")
    assert "所有用户可见字段不写取证过程" in text
    for phrase in ("没有证据显示", "未找到证据", "证据不足", "无法确认"):
        assert phrase in text
    assert "无依据留空" in text
