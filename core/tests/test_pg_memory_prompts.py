# 记忆与采集这一组提示词的渲染用例（提示词治理）：共同标准收在一处、每个步骤里只出现一次；
# 中英文实例都拼得出来；改后发给模型的全文不比治理前长。样例全是编的。
# 跑：uv run pytest tests/test_pg_memory_prompts.py
from datetime import timezone

from conftest import mk
from pam.base import design
from pam import prompts
from pam.ingest.summarize import KIND_HINT, SENSITIVE_HINT, Summarizer
from pam.mem.memory_infer import writer_rules
from pg_memory_scenes import STEPS, frame, scenes, system, template

CHAT_WRITERS = ("memory_extract", "memory_flush")
MATERIAL_WRITERS = ("memory_extract_import", "ingest_summarize", "ingest_summarize_digest", "ingest_image")
# 治理前（合并 release/0.3.9.3-next @ 74efd1685 之后）每个步骤发给模型的固定全文：步骤文件 + 块集 + 系统图 + 输出语言，变量留空
BEFORE = {
    "memory_extract": 3227, "memory_extract_import": 4232, "memory_verify": 2227, "memory_reconcile": 2758, "memory_reconcile_user": 2523,
    "memory_reconcile_repair": 2047, "memory_review": 2251, "memory_done": 2491, "memory_flush": 1795, "memory_portrait": 1745,
    "memory_recheck": 1637, "coldstart_extract": 1467, "ingest_summarize": 2031, "ingest_summarize_digest": 2392, "ingest_image": 3446,
    "rel_pages": 3870, "rel_judge": 2082, "rel_repair": 1650, "rel_rank": 1819, "align_reflect": 3402, "align_verify": 1878,
    "align_repair_plan": 1933, "align_verify_repair": 1751, "align_grow": 2518, "study_note": 2791, "study_brief": 4954,
    "study_brief_repair": 1713, "study_verify": 1873, "study_leads": 2052, "study_verify_leads": 1739, "skill_audit": 4204,
    "skill_verify": 1961, "skill_repair": 1619, "quiet_lessons": 1622,
}


def render(name: str) -> str:
    return prompts.render(f"steps/{name}", **writer_rules())


def test_standard_lives_in_one_file_and_renders_once():
    rules = writer_rules()
    std, mat = rules["standard"], rules["material_rule"]
    assert std and mat and std.splitlines()[0] != mat.splitlines()[0]
    for name in CHAT_WRITERS + MATERIAL_WRITERS:
        s = render(name)
        assert s.count(std) == 1, name
    for name in MATERIAL_WRITERS:
        assert render(name).count(mat) == 1, name
    for name in CHAT_WRITERS:  # 他亲口说的话不按"材料"对待
        assert mat.splitlines()[0] not in render(name), name
    # 标准只写在共用文件里：写手自己的文件不再各抄一份
    for name in CHAT_WRITERS + MATERIAL_WRITERS:
        own = prompts.load(f"steps/{name}")
        assert "{{standard}}" in own and "API key" not in own and "冒烟" not in own, name


def test_no_language_conflict_with_instance_language():
    """输出语言由框架按实例语言给；步骤文件里不再写"用对话 / 材料 / 图上内容本身的语言写"。"""
    cases = scenes()
    assert STEPS and cases
    cases.update({name: (wf, step, render(name)) for name, (wf, step) in STEPS.items()})
    for title, (wf, step, task) in cases.items():
        zh, en = system(wf, step, task), system(wf, step, task, "en")
        assert zh.count("# 输出语言") == 1 and en.count("# 输出语言") == 1 and zh != en, title
        assert "{{" not in zh and "{{" not in en, title


def test_full_prompt_not_longer_than_before():
    for name, (wf, _) in STEPS.items():
        assert template(name) + frame(wf) <= BEFORE[name], name
    assert sum(template(n) for n in STEPS) < 28769


def test_all_units_registered_and_checked():
    assert design.check() == []
    paths = {u["path"] for u in design.units()}
    assert {"steps/memory_standard.md", "steps/memory_material.md"} <= paths


def test_summary_task_carries_rules_for_every_kind(app):
    s = mk(app, Summarizer)
    rules = writer_rules()
    for kind in KIND_HINT:
        for mode in ("digest", "one"):
            t = s.task({"mode": mode, "kind": kind, "obs": [{"source": "android.sms", "kind": kind, "text": "一条编的记录", "observed_at": 1.0}]}, timezone.utc)
            assert t.count(rules["standard"]) == 1 and t.count(rules["material_rule"]) == 1 and "{{" not in t, (kind, mode)
    assert "例：" not in "".join(KIND_HINT.values()) and "（\"" not in SENSITIVE_HINT  # 类别提示里不放编的例句


def test_override_without_variables_still_renders():
    """线上有人改过步骤文件（覆盖文件里没有 {{standard}}）时照常渲染，多传的变量不影响。"""
    assert prompts.fill("旧的步骤文件，没有共用变量。今天是 {{today}}。", {**writer_rules(), "today": "2026-11-10"}) == "旧的步骤文件，没有共用变量。今天是 2026-11-10。"
