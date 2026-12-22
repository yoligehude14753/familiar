# macOS 那端的静态门禁（ops/ci/gen_codes.py 的 _macos_problems）的反证测试：常量被改错必须红。
# 为什么是反证而不是正例：门禁的价值只在「改错了会红」这一条上——真文件现在是对的，正例只证明它没被误杀。
# 变异只在临时目录里的副本上做（复制 → 改 → 读回文本交给门禁），仓库里的 macos/Sources/PamMac/FirstOpen.swift
# 一个字节都不动；函数签名 _macos_problems(contract, want, text) 收的是文本，所以不需要任何路径参数。
# 本文件不写出历史前缀的字面量：历史字面量只在 core/src/pam/data/pre_rename_identity.json 那一张表里（品牌门禁也这么查）。
# 覆盖的绕过：历史前缀常量多一条（旧口令集合悄悄变大）/ 连字符变体只剩 em dash（该非法的输入被认成合法）/
# 连字符变体少一条（屏幕上真实出现的全角 － 认不出来）；再加一条两者同时被改 —— 两条问题都得出现，不许只报一条就收工。
# 跑：uv run pytest tests/test_codes_platform_gate.py
from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SWIFT = REPO / "macos/Sources/PamMac/FirstOpen.swift"
CONTRACT = json.loads((REPO / "proto/codes.json").read_text(encoding="utf-8"))


def load_gen_codes():
    """门禁脚本本身就是被测对象：按文件路径加载，不靠 sys.path 里有 ops/ci。"""
    spec = importlib.util.spec_from_file_location("gen_codes_under_test", REPO / "ops/ci/gen_codes.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


# 门禁本体 ops/ci/gen_codes.py 不进开源仓；没有它，下面每一条反证都无处施加，整模块跳过。
if not (REPO / "ops/ci/gen_codes.py").is_file():
    pytest.skip("ops/ci 口令字符门禁不在开源仓（私有覆盖层注入）", allow_module_level=True)

gen = load_gen_codes()
STEPS = gen.build_steps(CONTRACT)
# 输入侧字符类的期望集合（字母表 + 归一化时折成本体字符的 O I L）：与 check_platforms 里算的是同一份
WANT = set(CONTRACT["alphabet"]) | set(gen.alias_map(CONTRACT, STEPS))


# ───────────────────────── 变异器（只改文本，不碰真文件）─────────────────────────
def mutate_historic_prefix(text: str) -> str:
    """历史前缀常量里塞一个身份表里没有的前缀（改错常量的最短路径）。"""
    out, n = re.subn(r"(static let historicPrefixes = )\[", r'\1["EVIL", ', text)
    assert n == 1, "变异没打上：找不到 historicPrefixes 常量"
    return out


def mutate_hyphens_to_em_dash(text: str) -> str:
    """连字符变体只留 em dash：U+2014 是破折号不是连字符，四端口径里它必须保持非法。"""
    out, n = re.subn(
        r"(static let hyphenVariants = )\[[^\]\n]*\]",
        lambda m: m.group(1) + '["\\u{2014}"]',
        text,
    )
    assert n == 1, "变异没打上：找不到 hyphenVariants 常量"
    return out


def mutate_drop_fullwidth_hyphen(text: str) -> str:
    """连字符变体少一条（全角 －，U+FF0D）：屏幕上真实会出现的那种折不掉。"""
    out, n = re.subn(r', "\\u\{FF0D\}"(?=\])', "", text)
    assert n == 1, "变异没打上：hyphenVariants 里没有 U+FF0D"
    return out


MUTATIONS = {
    "历史前缀多一条": mutate_historic_prefix,
    "连字符变体只剩 em dash": mutate_hyphens_to_em_dash,
    "连字符变体少一条 U+FF0D": mutate_drop_fullwidth_hyphen,
}


def gate_on(tmp_path: Path, mutate) -> list[str]:
    """复制真文件到临时目录 → 就地变异 → 把变异后的文本交给门禁；真文件逐字节不变。"""
    original = SWIFT.read_text(encoding="utf-8")
    work = tmp_path / SWIFT.name
    work.write_text(original, encoding="utf-8")
    work.write_text(mutate(work.read_text(encoding="utf-8")), encoding="utf-8")
    assert SWIFT.read_text(encoding="utf-8") == original, "变异只许发生在临时副本上"
    return gen._macos_problems(CONTRACT, WANT, work.read_text(encoding="utf-8"))


# ───────────────────────── 正例：真文件现在是干净的 ─────────────────────────
def test_real_first_open_is_clean():
    """真文件零问题：否则下面每条「变异后变红」都可能是在红上变红，测不出东西。"""
    assert gen._macos_problems(CONTRACT, WANT, SWIFT.read_text(encoding="utf-8")) == []


def test_expected_hyphen_set_comes_from_sep_class():
    """连字符变体的期望集合只从 SEP_CLASS 展开：7 条（- 与 U+2010..U+2013、U+2212、U+FF0D），空白不算。"""
    want = gen.sep_class_variants()
    assert len(want) == 7
    assert {"-", "\u2010", "\u2011", "\u2012", "\u2013", "\u2212", "\uFF0D"} == set(want)
    assert "\u2014" not in want and "\uFF0F" not in want
    assert not any(c.isspace() for c in want)


# ───────────────────────── 反证：常量改错必须红 ─────────────────────────
@pytest.mark.parametrize("mutate", MUTATIONS.values(), ids=list(MUTATIONS))
def test_every_mutation_turns_the_gate_red(tmp_path, mutate):
    """三条变异（多一条 / 只剩 em dash / 少一条）都必须让 _macos_problems 返回非空。"""
    problems = gate_on(tmp_path, mutate)
    assert problems, "常量被改错，_macos_problems 却返回空 = 这道闸门没接上"


def test_historic_prefixes_message_names_both_sides(tmp_path):
    """historicPrefixes 被改错：问题文本要说清「哪个常量、和谁不一致、现在是什么」。"""
    problems = gate_on(tmp_path, mutate_historic_prefix)
    text = "\n".join(problems)
    assert "historicPrefixes" in text and "EVIL" in text
    assert "pre_rename_identity.json" in text


def test_hyphen_variants_message_names_both_sides(tmp_path):
    """hyphenVariants 只剩 em dash：问题文本要同时给出实际值与 SEP_CLASS 展开后的集合。"""
    problems = gate_on(tmp_path, mutate_hyphens_to_em_dash)
    text = "\n".join(problems)
    assert "hyphenVariants" in text and "SEP_CLASS" in text
    assert "\\u2014" in text and "\\uFF0D" in text


def test_both_constants_wrong_reports_both(tmp_path):
    """两条常量同时被改错 → 两条问题分别出现（不是只报第一条就收工）。"""
    problems = gate_on(tmp_path, lambda t: mutate_hyphens_to_em_dash(mutate_historic_prefix(t)))
    assert any("historicPrefixes" in p for p in problems)
    assert any("hyphenVariants" in p for p in problems)
