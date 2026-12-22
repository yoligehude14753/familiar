# 写在 agent.py 里的运行时话术搬进 blocks/runtime 登记（提示词治理，PROMPTS-AUDIT ⑦）：步数预算、审批没通过的提示、执行前拦下的说明。
# 断言：登记了、能热改、变量都填上、不带过期工具名；提示词不翻译，英文实例拿到的也是这一份。
# 跑：REMOTE_PYTEST_FILES="tests/test_runtime_texts.py" ~/Documents/pam-muse-ref/tools/remote_test.sh core
from __future__ import annotations

import os

from pam.base import design
from pam.tasking import sentinel
from pam.turn.turn_tools import NOTE_FROM, WRAP_AT, StepBudget, deny_hint, runtime_text
from pam.chat.persona import segments


def test_step_budget_notes_render_from_registered_block():
    b = StepBudget(8, "zh")
    b.record("web_search", {"query": "杭州天气"}, "晴", "ok")
    assert b.note(0) == ""  # 短回合前几步不附
    more, wrap, last = b.note(NOTE_FROM), b.note(8 - WRAP_AT), b.note(7)
    for t in (more, wrap, last):
        assert t.startswith("[步数] 本轮第 ") and "最多 8 步" in t and "杭州天气" in t and "{{" not in t
    assert "材料够用就停止研究开始写" in more and "快到上限了" in wrap and "这是最后一步，工具已不可用" in last
    assert "artifact.create" not in more + wrap + last  # 过期工具名（现名 artifact.create_file）不再出现，交付用什么由系统提示定
    loop = StepBudget(8, "zh", loop=True)
    assert "这一圈第 8 步" in loop.note(7) and "只记进运行记录" in loop.note(7) and "goal.loop_save" in loop.note(8 - WRAP_AT)
    assert StepBudget(8, "en").note(7) == StepBudget(8, "zh").note(7)  # 提示词不翻译：英文实例也是这一份，输出语言由本轮指令定
    assert runtime_text("step_budget", "repeat").startswith("这次调用和本轮前面的一次重复")


def test_deny_hints_and_pre_block_texts(app):
    assert "不要换其他方式绕过" in deny_hint("deny") and "审批超时" in deny_hint("timed_out") and "没有弹卡" in deny_hint("deny_repeat")
    assert deny_hint("whatever") == deny_hint("deny") and deny_hint(sentinel.HELD) == sentinel.HELD_HINT
    t = runtime_text("pre_block", "proactive_confirm", why=runtime_text("pre_block", "why.overwrite"))
    assert t.startswith("这一轮是主动发消息，会覆盖他已有的文件：没有执行。") and "{{" not in t
    assert "$(date)" in runtime_text("pre_block", "shell_literal", lit="$(date)") and "exec.run" in runtime_text("pre_block", "shell_literal", lit="x")
    assert not runtime_text("pre_block", "watched_dir", hit="~/Downloads/a.c")  # M45：统计目录那一条删了
    for name in ("step_budget", "approval_denied", "pre_block"):  # 登记了、可覆盖
        u = next(x for x in design.units() if x["id"] == f"tools.{name}")
        assert u["path"] == f"blocks/runtime/{name}.md" and u.get("editable") and segments(f"blocks/runtime/{name}")
    o = app.cfg.data_dir / "design" / "blocks" / "runtime" / "approval_denied.md"
    o.parent.mkdir(parents=True, exist_ok=True)
    o.write_text("<!-- deny -->\n这一步他没同意，照实告诉他。\n")
    st = o.stat()
    os.utime(o, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
    assert deny_hint("timed_out") == "这一步他没同意，照实告诉他。"  # 覆盖文件里没有的段退回 deny
