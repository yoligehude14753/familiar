"""规矩《主动提醒》§11（BRIEF 11-18 17:55「同类写死点清单」）：提示词里不点名具体 skill——能做什么、用哪个 skill 由模型按 skill_search 的结果定。

扫两处：prompts/ 下的提示词文本；src/pam 下所有 .py 里发给模型的中文字符串（不含 docstring / 注释）。
唯一放行：skill_authoring——它是「怎么写 skill」的内置说明（基础设施指针，不是替用户做某件事的建议）。
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

PAM = Path(__file__).resolve().parents[1] / "src" / "pam"
SEEDS = PAM / "seeds" / "skills"
ALLOWED = {"skill_authoring"}
CJK = re.compile(r"[\u4e00-\u9fff]")


def _skill_ids() -> set[str]:
    ids = {p.name for p in SEEDS.iterdir() if p.is_dir() and "_" in p.name}
    return ids - ALLOWED


def _pattern() -> re.Pattern:
    ids = "|".join(sorted(re.escape(i) for i in _skill_ids()))
    return re.compile(rf"\b(inspiration_m_[a-z0-9_]+|{ids})\b")


def _docstrings(tree: ast.AST) -> set[int]:
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body and isinstance(n.body[0], ast.Expr) \
                and isinstance(n.body[0].value, ast.Constant) and isinstance(n.body[0].value.value, str):
            out.add(id(n.body[0].value))
    return out


def test_prompts_do_not_name_specific_skills():
    pat = _pattern()
    hits = []
    for p in (PAM / "prompts").rglob("*"):
        if p.is_file() and p.suffix in (".md", ".toml", ".txt") and p.name != "REGISTRY.toml":  # REGISTRY 是登记表，path / source 里写 skill 目录名
            hits += [f"{p.relative_to(PAM)}:{i}" for i, ln in enumerate(p.read_text().splitlines(), 1) if pat.search(ln)]
    for p in PAM.rglob("*.py"):
        if SEEDS in p.parents:
            continue
        tree = ast.parse(p.read_text())
        skip = _docstrings(tree)
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in skip and CJK.search(n.value) and pat.search(n.value):
                hits.append(f"{p.relative_to(PAM)}:{n.lineno}")
    assert not hits, f"提示词里点名了具体 skill：{hits}"


def test_the_scan_catches_a_named_skill():
    """扫描器自己要有牙：造一句点名的话必须命中。"""
    pat = _pattern()
    assert pat.search("用 skill_search 找 inspiration_m_beat_cut，剪一个初版") and pat.search("按 photo_library 整理")
    assert not pat.search("按 skills/skill_authoring 的写法存成 skill") and not pat.search("用 skill_search 找可用的 skill")


def test_media_trigger_prompt_is_generic():
    from pam.initiative.proactive_triggers import KIND_RULES

    t = KIND_RULES["media"]
    assert "skill_search" in t and not _pattern().search(t)
