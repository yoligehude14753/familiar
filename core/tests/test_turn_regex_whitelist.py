# M45：回合模块里不再用正则 / 词表去「读懂」用户或模型的话。留下的正则调用点只有下面这张白名单——
# 机器格式（id、协议记号、shell 字面量、命令格式、工具返回的失败记号），不是语言理解。新增调用点要红：
# 要加就先回答「它读的是机器格式，还是人话」；人话一律交给模型（chat.vet / 工具参数）。
from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "pam"
NAMES = {"compile", "search", "match", "fullmatch", "findall", "finditer"}
FILES = ["turn/agent.py", "turn/honest.py", "turn/vet.py", "turn/reactions.py", "turn/loopguard.py", "turn/outcome.py", "turn/reply_tools.py", "initiative/push.py",
         "datalife/autostart.py", "entry/chat_rpc.py", "misc_tools.py"] + sorted(f"turn/{p.name}" for p in (SRC / "turn").glob("turn_*.py"))

WHITELIST = {  # (文件, 所在函数, 调用) → 次数：读的是什么
    ("datalife/autostart.py", "_any", "search"): 1,            # 命令格式：策略里的 launchctl / crontab 等命令样式
    ("datalife/autostart.py", "report", "search"): 1,          # 代码记号：SMAppService.mainApp
    ("entry/chat_rpc.py", "<module>", "compile"): 1,        # id 格式
    ("turn/honest.py", "<module>", "compile"): 2,          # 工具占位记号 <<<…>>> / shell 的 $(…) ${…}（shell_literal，任务书第 6 节不动）
    ("turn/loopguard.py", "<module>", "compile"): 2,       # 工具返回的失败记号 / 数字（不是人话）
    ("turn/loopguard.py", "_tokens", "findall"): 1,        # 命令的词元
    ("turn/reactions.py", "<module>", "compile"): 6,       # 表情选择器 / [[reply:…]] 协议记号 / markdown 记号
    ("turn/reactions.py", "Reactions.resolve", "fullmatch"): 1,  # 表情 id 格式
    ("turn/reactions.py", "ReplyTagFilter._maybe", "fullmatch"): 1,  # 流式协议记号的前缀
    ("turn/turn_guards.py", "ReplyGuards.regexes", "compile"): 1,  # 只给 local.verify_command_patterns（shell 命令格式）
    # vet.py（RC6/0.6.3 确定性核对闸 R3/R7）：抽取通过率/分数/序数与逐项检查结论，防止把失败项说成全部通过
    ("turn/vet.py", "<module>", "compile"): 16,
    ("turn/vet.py", "_r3_positive_success", "compile"): 1,
    ("turn/vet.py", "_r3_positive_success", "search"): 1,
    ("turn/vet.py", "_r3_incomplete_marker", "search"): 1,
    ("turn/vet.py", "_r3_claims", "finditer"): 1,
    ("turn/vet.py", "_r7_check_identity_rejection", "search"): 2,
    ("turn/vet.py", "rewrite_rejection", "search"): 4,
}


def sites() -> Counter:
    out: Counter = Counter()
    for f in FILES:
        path = SRC / f
        if not path.exists():
            continue

        def visit(node, scope):
            for c in ast.iter_child_nodes(node):
                if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    visit(c, scope + [c.name])
                    continue
                if (isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and isinstance(c.func.value, ast.Name)
                        and c.func.value.id == "re" and c.func.attr in NAMES):
                    out[(f, ".".join(scope) or "<module>", c.func.attr)] += 1
                visit(c, scope)

        visit(ast.parse(path.read_text("utf-8")), [])
    return out


def test_regex_call_sites_in_turn_modules_are_whitelisted():
    got = sites()
    extra = {k: v for k, v in got.items() if v > WHITELIST.get(k, 0)}
    assert not extra, f"回合模块新增了正则调用点（语言理解交给模型，机器格式才加白名单）：{extra}"
    gone = {k: v for k, v in WHITELIST.items() if got.get(k, 0) < v}
    assert not gone, f"白名单里的调用点已经没了，请同步删掉：{gone}"


def test_removed_guard_names_stay_gone():
    import re

    names = ("_phone_guard|_quote_guard|unbacked_quotes|is_dup|dup_hold|needs_answer|asked_to_tell|watched_dirs|preload_patterns|"
             "autostart_intent|stale_offline|tell_me_patterns|dup_phrases|hollow\\.task_patterns|second_person")
    rx = re.compile(names)
    hits = [f"{p.relative_to(SRC)}:{i}" for p in SRC.rglob("*") if p.suffix in {".py", ".toml", ".md"}
            for i, line in enumerate(p.read_text("utf-8").splitlines(), 1) if rx.search(line)]
    assert hits == []
