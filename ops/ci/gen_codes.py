#!/usr/bin/env python3
"""干什么：口令契约 proto/codes.json 是「前缀 / 本体长度 / 字母表 / 分组 / 归一化步骤顺序」的唯一来源，这里把它变成五份生成物：
  core/src/pam/data/codes.json        运行时数据：Core 读它取常量，不再写死前缀和字母表，也不依赖仓库布局
  relay/share/codes.generated.js      中继：常量 + normalizeCode / formatCode
  web/src/lib/codes.generated.ts      网页：同样的常量 + 归一化 + 在文字里找口令（findCode）
  site/public/_site/codes.generated.js 站点页面 /s：同样的一份（浏览器全局 window.FAMILIAR_CODES），口令页不写第二处前缀
  proto/codes_vectors.json            向量表（>= 40 条 {input, expected}），六端测试读同一份；非法输入 expected 为 null
其中归一化的参考实现只有一份，就是这个文件里的 normalize()（按契约 normalize 数组的顺序逐步执行）；
向量表的 expected 全部由它算出，所以「先剥前缀再映射字母」这个顺序是契约的一部分，不是某一端的实现细节。

历史前缀（改名前的口令前缀，例如旧品牌那一版发出去的口令）不写在契约和本脚本里：唯一来源是
core/src/pam/data/pre_rename_identity.json 的 share_code_prefixes（契约用 legacy_prefixes_from 指过去）。
生成物里多一个 HISTORIC_PREFIXES 常量（web / relay / site 三份都生成；另留一行 LEGACY_PREFIXES = HISTORIC_PREFIXES
的向后兼容别名，web/src/lib/shareCode.ts 这类既有引用照旧能导入），归一化时按「本档前缀 + 历史前缀」
长度降序剥一次；输出（new_code / formatCode / hint / 展示与深链传参）一律用当前前缀。Core 的 data/codes.json
故意不写这个常量：Core 运行时直接读那张身份表，历史字面量只留在白名单里的那张表里。

怎么用：
  python3 ops/ci/gen_codes.py                    重新生成上面五份
  python3 ops/ci/gen_codes.py --check            内容与契约不一致就退出码 1，打印差异摘要（供 check_ratchets.sh 用）
  python3 ops/ci/gen_codes.py --check --quiet    只打印不一致的那几份（接进门禁时用）
  python3 ops/ci/gen_codes.py --check-platforms --platform android,windows
                                                 Android / Windows 的实现不在本机跑单测：静态比对它们写死的常量与契约
契约或身份表不合规（字母表不是 32 位、前缀里有字母表外的字符且没有对应映射步骤、先映射后剥前缀、
share_code_prefixes 缺失/不是大写字母数字/与当前前缀重复）一律退出码 2，且不写任何文件。
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from pathlib import Path
from typing import Callable

REPO = Path(__file__).resolve().parents[2]
CONTRACT = REPO / "proto/codes.json"
# 历史前缀的唯一真源：改名前的历史标识符表（已在 brain 白名单里）。口令前缀不是品牌逻辑，是那张表的一条数据。
IDENTITY = REPO / "core/src/pam/data/pre_rename_identity.json"
IDENTITY_FIELD = "share_code_prefixes"
IDENTITY_SOURCE_REF = "core/src/pam/data/pre_rename_identity.json#" + IDENTITY_FIELD
PREFIX_SHAPE_RE = re.compile(r"[A-Z0-9]{1,15}")

OUT_CORE = REPO / "core/src/pam/data/codes.json"
OUT_RELAY = REPO / "relay/share/codes.generated.js"
OUT_WEB = REPO / "web/src/lib/codes.generated.ts"
OUT_SITE = REPO / "site/public/_site/codes.generated.js"
OUT_VECTORS = REPO / "proto/codes_vectors.json"

GEN_NOTE = "由 ops/ci/gen_codes.py 从 proto/codes.json 生成，不要手改"

# Android / Windows / macOS 里手写口令的那几处：本机没有 Kotlin 工具链、也不跑 Windows 单测与 macOS 单测，
# 只能静态比对常量。少于一端就是「契约没人跟」，见 ENDPOINT_COVERAGE。
PLATFORM_FILES = {
    "android": ("android/app/src/main/java/dev/yoli/pam/ui/ShareScreens.kt",),
    "windows": ("windows/src/share-code.ts",),
    "macos": ("macos/Sources/PamMac/FirstOpen.swift",),
}

# 契约要落的端：四份生成物（core / relay / web / site）+ 三份手写实现（android / windows / macos）。
# 「实现清单 == 端清单」：少一端就没人跟契约了，直接失败（不是警告）。
# site 是单独的端：站点页面 /s 不在 web 的构建里，口令页读的是 site/public/_site/codes.generated.js。
GENERATED_ENDS = ("core", "relay", "web", "site")
CONTRACT_ENDS = ("core", "relay", "web", "site", "android", "windows", "macos")

_ALIAS_O = str.maketrans({"O": "0"})
_ALIAS_IL = str.maketrans({"I": "1", "L": "1"})

# 输入侧允许出现的连字符变体（归一化时整个删掉，等价于「这些都不是本体的一部分」）：
# ASCII -（U+002D）、U+2010 HYPHEN、U+2011 NON-BREAKING HYPHEN（旧版页面 keepCodeText 的产物，实锤踩坑的就是它）、
# U+2012 FIGURE DASH、U+2013 EN DASH、U+2212 MINUS SIGN、U+FF0D FULLWIDTH HYPHEN-MINUS（全角 －）。
# 故意不折 U+2014（em dash 是破折号，不是连字符：向量表里那条必须保持非法）与 U+FF0F（全角斜杠）。
# 这一份字符类是 Python / JS / Swift / Kotlin 四端的共同口径：改这里就是改全端，别在某端另写一份。
SEP_CLASS = r"[\s\-\u2010-\u2013\u2212\uFF0D]"
# 生成进 JS 的是字符串字面量（再由它拼 RegExp），反斜杠在那里面要再转义一层。
SEP_CLASS_IN_JS_STRING = SEP_CLASS.replace("\\", "\\\\")


# ───────────────────────── 历史前缀（身份表）─────────────────────────
def load_historic_prefixes(path: Path = IDENTITY) -> tuple[tuple[str, ...], list[str]]:
    """从身份表读改名前的口令前缀：返回 (按长度降序的前缀元组, 问题列表)。

    读不到 / 字段缺失 / 形状不对都算问题（这条链断了就等于「旧口令静默失效」），调用方退出码 2。
    这里只做形状校验，不认识的字面量：本脚本不写任何历史前缀，只把它们注入生成物。
    """
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return (), [f"{path.relative_to(REPO)} 读不出来：{e}"]
    if not isinstance(doc, dict):
        return (), [f"{path.relative_to(REPO)} 不是 JSON 对象"]
    raw = doc.get(IDENTITY_FIELD)
    if raw is None:
        return (), [f"{path.relative_to(REPO)} 缺 {IDENTITY_FIELD}：历史口令前缀只许写在这张表里"]
    if not isinstance(raw, list) or not raw:
        return (), [f"{path.relative_to(REPO)} 的 {IDENTITY_FIELD} 要是非空数组（没有历史前缀就写空数组以外的处理：本仓库没有这种情况）"]
    problems: list[str] = []
    out: list[str] = []
    for v in raw:
        if not isinstance(v, str) or not PREFIX_SHAPE_RE.fullmatch(v):
            problems.append(f"{IDENTITY_FIELD} 里的 {v!r} 不是大写字母数字且长度 1..15 的前缀")
            continue
        if v in out:
            problems.append(f"{IDENTITY_FIELD} 里有重复的 {v!r}")
            continue
        out.append(v)
    return tuple(sorted(out, key=len, reverse=True)), problems


HISTORIC_PREFIXES, HISTORIC_PROBLEMS = load_historic_prefixes()


def all_prefixes(prefix: str, historic: tuple[str, ...] | None = None) -> tuple[str, ...]:
    """剥前缀用的全集：本档前缀 + 历史前缀，长度降序（长前缀先试：短的可能是长的子串）。去重保序。"""
    historic = HISTORIC_PREFIXES if historic is None else tuple(historic)
    seen: list[str] = []
    for p in (prefix, *sorted(historic, key=len, reverse=True)):
        if p and p not in seen:
            seen.append(p)
    return tuple(seen)


# ───────────────────────── 契约 → 归一化步骤 ─────────────────────────
def build_steps(contract: dict, historic: tuple[str, ...] | None = None) -> dict[str, tuple[Callable[[str], str], str, dict[str, str]]]:
    """步骤名 → (Python 变换, 生成的 JS 一行, 这一步把哪些输入字符折成本体字符)。

    生成的 JS 行按契约 normalize 数组的顺序拼进生成物，顺序只有契约一处说了算。
    strip_prefix 剥的是「本档前缀 + 历史前缀」，按长度降序、只剥一次（先剥短的再剥长的会漏；
    连剥两次会把「当前前缀 + 历史前缀」叠在一起的伪输入剥成合法本体）。
    """
    prefix = contract["prefix"]
    prefixes = all_prefixes(prefix, historic)

    def strip(s: str) -> str:
        for p in prefixes:
            if s.startswith(p):
                return s[len(p):]
        return s

    return {
        "upper": (lambda s: s.upper(), "  s = s.toUpperCase()", {}),
        # 空白 + 全部连字符变体（SEP_CLASS）：屏幕 / 转发文本里的 ‑ – − － 都要折掉，否则口令认不出来。
        "strip_space_dash": (lambda s: re.sub(SEP_CLASS, "", s), "  s = s.replace(/" + SEP_CLASS + "/g, '')", {}),
        "strip_prefix": (
            strip,
            "  for (const p of ALL_PREFIXES) if (s.startsWith(p)) { s = s.slice(p.length); break }",
            {},
        ),
        "map_O_0": (lambda s: s.translate(_ALIAS_O), "  s = s.replace(/O/g, '0')", {"O": "0"}),
        "map_I_L_1": (lambda s: s.translate(_ALIAS_IL), "  s = s.replace(/[IL]/g, '1')", {"I": "1", "L": "1"}),
    }


def alias_map(contract: dict, steps: dict) -> dict[str, str]:
    """契约里出现过的映射步骤合起来的别名表（O→0、I/L→1）；输入侧正则要用它。"""
    out: dict[str, str] = {}
    for name in contract["normalize"]:
        out.update(steps[name][2])
    return out


def normalize(code: object, contract: dict, steps: dict | None = None) -> str | None:
    """参考实现：按契约顺序归一化，返回 body_len 位本体；格式不对返回 None。"""
    steps = steps if steps is not None else build_steps(contract)
    s = "" if code is None else str(code)
    for name in contract["normalize"]:
        s = steps[name][0](s)
    body_len = contract["body_len"]
    alphabet = contract["alphabet"]
    return s if len(s) == body_len and all(ch in alphabet for ch in s) else None


def format_code(body: str, contract: dict) -> str:
    group = contract["group"]
    parts = [body[i:i + group] for i in range(0, len(body), group)]
    return "-".join([contract["prefix"], *parts])


# ───────────────────────── 契约校验 ─────────────────────────
def validate(contract: dict) -> list[str]:
    problems: list[str] = []
    steps = build_steps(contract)
    alphabet = contract["alphabet"]
    order = contract["normalize"]
    group = contract["group"]
    body_len = contract["body_len"]

    if contract.get("schema") != 1:
        problems.append(f"schema 应为 1，现在是 {contract.get('schema')!r}")
    if contract.get("prefix", "") == "":
        problems.append("prefix 不能为空")
    if len(set(alphabet)) != len(alphabet):
        problems.append("alphabet 里有重复字符")
    if len(alphabet) != 32:
        problems.append(f"alphabet 必须是 32 个字符（5 bit 一位口令），现在是 {len(alphabet)}")
    if not isinstance(group, int) or group <= 0:
        problems.append("group 必须是正整数")
    elif not isinstance(body_len, int) or body_len <= 0 or body_len % group:
        problems.append(f"body_len 必须是 group 的正整数倍（现在是 {body_len}/{group}）")
    unknown = [n for n in order if n not in steps]
    if unknown:
        problems.append(f"normalize 里有不认识的步骤：{unknown}（认识的只有 {sorted(steps)}）")
    if "strip_prefix" not in order:
        problems.append("normalize 里必须有 strip_prefix，否则带前缀的口令归一化不出来")
    maps = [order.index(n) for n in order if n.startswith("map_") and n in steps]
    if maps and "strip_prefix" in order and order.index("strip_prefix") > min(maps):
        problems.append("strip_prefix 必须排在所有 map_* 之前：先映射会把前缀里的 I/L 折成 1，前缀就对不上了")
    aliases = alias_map(contract, steps) if not unknown else {}
    outside = [ch for ch in contract["prefix"] if ch not in alphabet and ch not in aliases]
    if outside:
        problems.append(f"prefix 里的 {outside} 既不在字母表里、也没有映射步骤，带前缀的口令永远归一化不出来")
    # 历史前缀的来源必须指回身份表：契约里不写历史字面量，只写「去哪儿读」
    if contract.get("legacy_prefixes_from") != IDENTITY_SOURCE_REF:
        problems.append(f"legacy_prefixes_from 必须是 {IDENTITY_SOURCE_REF!r}，现在是 {contract.get('legacy_prefixes_from')!r}")
    clash = [p for p in HISTORIC_PREFIXES if p == contract["prefix"]]
    if clash:
        problems.append(f"历史前缀 {clash} 与当前前缀 {contract['prefix']!r} 重复：{IDENTITY_SOURCE_REF} 里要删掉它")
    return problems


# ───────────────────────── 向量表 ─────────────────────────
# 覆盖：无前缀 / 带前缀 / 带分隔符 / 混合大小写 / 含 O I L / 含空格 / 长度 23 与 27 / 非法字符 / 空串 / 只有前缀 / 前缀大小写混杂 /
# 连字符变体（U+2011 与全角 U+FF0D 合法；U+2014 em dash、U+FF0F 全角斜杠不折，保持非法）。
# 期望值一律由 normalize() 算，不手写；非法的自然算成 None。
VECTOR_INPUTS: list[object] = [
    "FAMILIAR-E8NV-PH5G-R4XP-2HH6",
    "E8NV-PH5G-R4XP-2HH6",
    "E8NVPH5GR4XP2HH6",
    "FAMILIAR-E8NVPH5GR4XP2HH6",
    "familiar-e8nv-ph5g-r4xp-2hh6",
    "Familiar-E8nv-Ph5g-R4xp-2Hh6",
    "fAmIlIaR-E8NV-PH5G-R4XP-2HH6",
    "FAMILIARE8NVPH5GR4XP2HH6",
    "familiare8nvph5gr4xp2hh6",
    "FAMILIAR E8NV PH5G R4XP 2HH6",
    "FAMILIAR  e8nv\tph5g  r4xp  2hh6",
    "  FAMILIAR-E8NV-PH5G-R4XP-2HH6  ",
    "FAMILIAR-E8NV-PH5G-R4XP-2HH6\n",
    "familiar e8nv-ph5g r4xp 2hh6",
    "e8nv ph5g r4xp 2hh6",
    "FAMILIAR-OIL0-OIL1-OIL2-OIL3",
    "FAMILIAR-OILAOILBOILCOILD",
    "oila-oilb-oilc-oild",
    "FAMILIAR-LIAR-E8NV-PH5G-R4XP",
    "FAMILIAR-0000-0000-0000-0000",
    "0000000000000000",
    "FAMILIAR-ZZZZ-ZZZZ-ZZZZ-ZZZZ",
    "FAMILIAR-E8NV-PH5G-R4XP-2HHU",
    "FAMILIAR-E8NV-PH5G-R4XP-2HH!",
    "FAMILIAR-E8NV-PH5G-R4XP-2HH6X",
    "FAMILIAR-E8NV-PH5G-R4XP-2HH",
    "FAMILIAR-E8NV-PH5G-R4XP-2HH6-EXTRA",
    "E8NVPH5GR4XP2HH6E8NVPH5GR4XP2HH6",
    "E8NVPH5GR4XP2HH6AAAAAAA",
    "E8NVPH5GR4XP2HH6AAAAAAAAAAA",
    "FAMILIARE8NVPH5GR4XP2H",
    "FAMILIAR-E8NVPH5GR4XP2HH6AA",
    "FAMILIARE8NVPH5GR4XP2HH6A",
    # 连字符变体：U+2011（NON-BREAKING HYPHEN，旧版页面 keepCodeText 的产物，实际踩坑的就是它）与
    # U+FF0D（全角 －）都必须折掉、认成同一个本体。紧跟其后的三条非法用例是「不折」的反面：
    # em dash（U+2014，破折号不是连字符）与全角斜杠（U+FF0F）折不了，expected 必须保持 null
    # （全角斜杠要有一条自己的向量托着：注释里说「折不了」、表里没用例 = 没人守这条口径）。
    "FAMILIAR\u2011E8NV\u2011PH5G\u2011R4XP\u20112HH6",
    "FAMILIAR\uFF0DE8NV\uFF0DPH5G\uFF0DR4XP\uFF0D2HH6",
    "FAMILIAR—E8NV—PH5G—R4XP—2HH6",
    "FAMILIAR\uFF0FE8NV\uFF0FPH5G\uFF0FR4XP\uFF0F2HH6",
    "Ｅ8ＮＶＰＨ5ＧＲ4ＸＰ2ＨＨ6",
    "口令：FAMILIAR-E8NV-PH5G-R4XP-2HH6",
    "E8NV-PH5G-R4XP-2HH6&from=老王",
    "",
    "   ",
    "FAMILIAR",
    "FAMILIAR-",
    "FAMILIAR----",
    "-E8NV-PH5G-R4XP-2HH6",
    "----",
    None,
    # 末尾两条：改名前的历史前缀（唯一真源身份表，生成期从 HISTORIC_PREFIXES 注入，本文件不写死旧字面量）。
    # 合法本体一条：旧前缀必须归一化成同一个 16 位本体（六端因此仍认旧口令）；非法本体一条：
    # 前缀宽容不等于本体宽容，剥掉旧前缀后本体不合法照样判 null。表为空时这两条不生成（缺表本身就是 exit 2）。
    *([f"{HISTORIC_PREFIXES[0]}-E8NV-PH5G-R4XP-2HH6", f"{HISTORIC_PREFIXES[0]}-E8NV-PH5G-R4XP"] if HISTORIC_PREFIXES else []),
]


def build_vectors(contract: dict) -> list[dict]:
    steps = build_steps(contract)
    return [{"input": text, "expected": normalize(text, contract, steps)} for text in VECTOR_INPUTS]


def check_vectors(vectors: list[dict], contract: dict) -> list[str]:
    problems: list[str] = []
    body_len = contract["body_len"]
    texts = [v["input"] for v in vectors]
    if len(vectors) < 40:
        problems.append(f"向量表至少要 40 条，现在 {len(vectors)} 条")
    lengths = {len(t) for t in texts if isinstance(t, str)}
    missing = sorted({23, 27} - lengths)
    if missing:
        problems.append(f"向量表缺长度 {missing} 的输入")
    if not any(v["expected"] is None for v in vectors):
        problems.append("向量表里没有非法输入（expected 为 null）的用例")
    if not any(v["expected"] for v in vectors):
        problems.append("向量表里没有合法输入的用例")
    bad = [v for v in vectors if v["expected"] and len(v["expected"]) != body_len]
    if bad:
        problems.append(f"合法用例的期望值长度不是 body_len：{bad[:2]}")
    return problems


# ───────────────────────── 生成物 ─────────────────────────
def render_core(contract: dict) -> str:
    """Core 的随包数据：故意不含历史前缀字面量 —— Core 运行时直接读身份表（codes.HISTORIC_PREFIXES），
    历史和品牌字面量只留在那一张白名单里的表里，随包数据不带第二份。"""
    data = {"_generated": GEN_NOTE, **contract}
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def render_vectors(contract: dict, vectors: list[dict]) -> str:
    """一条向量一行：改一项只动一行，git 合并时不撞。"""
    head = "\n".join([
        "{",
        f'  "_generated": {json.dumps(GEN_NOTE, ensure_ascii=False)},',
        f'  "schema": {contract["schema"]},',
        f'  "note": {json.dumps("expected 由 ops/ci/gen_codes.py 的参考实现算出；非法输入为 null", ensure_ascii=False)},',
        '  "vectors": [',
    ])
    rows = ",\n".join("    " + json.dumps(v, ensure_ascii=False) for v in vectors)
    return f"{head}\n{rows}\n  ]\n}}\n"


def _steps_js(contract: dict) -> str:
    steps = build_steps(contract)
    return "\n".join(steps[name][1] for name in contract["normalize"])


def _consts_js(contract: dict, decl: str = "export const ") -> str:
    group_count = contract["body_len"] // contract["group"]
    aliases = ", ".join(f"{k}: '{v}'" for k, v in alias_map(contract, build_steps(contract)).items())
    historic = ", ".join(f"'{p}'" for p in HISTORIC_PREFIXES)
    return "\n".join([
        f"{decl}PREFIX = '{contract['prefix']}'",
        "/** 改名前的口令前缀（只从 " + IDENTITY_SOURCE_REF + " 读，生成器注入；逻辑里不许手写） */",
        f"{decl}HISTORIC_PREFIXES = Object.freeze([{historic}])",
        "/** 向后兼容别名：既有引用（web/src/lib/shareCode.ts 等）仍按 LEGACY_PREFIXES 导入，值恒等于 HISTORIC_PREFIXES；"
        "新代码用 HISTORIC_PREFIXES */",
        f"{decl}LEGACY_PREFIXES = HISTORIC_PREFIXES",
        "/** 剥前缀用的全集：本档前缀 + 历史前缀，长度降序（长前缀先试，短的不抢先） */",
        f"{decl}ALL_PREFIXES = Object.freeze([PREFIX, ...HISTORIC_PREFIXES].sort((a, b) => b.length - a.length))",
        f"{decl}BODY_LEN = {contract['body_len']}",
        f"{decl}GROUP = {contract['group']}",
        f"{decl}GROUP_COUNT = {group_count}",
        f"{decl}ALPHABET = '{contract['alphabet']}'",
        "/** 输入里允许出现、归一化时折成本体字符的那几个（归一化里的 map_O_0 / map_I_L_1 两步） */",
        f"{decl}ALIASES = Object.freeze({{ {aliases} }})",
    ])


def _normalize_fn(contract: dict, typed: bool, decl: str = "export function ") -> str:
    body_len = contract["body_len"]
    if typed:
        head = (
            "/** 归一化（同 Core pam.compute_share.codes.norm）：返回 BODY_LEN 位本体，格式不对返回 null。\n"
            " * 输入宽容：本档前缀与历史前缀（HISTORIC_PREFIXES）都剥，大小写不敏感；输出永远是本体，前缀只在 formatCode 里出现。 */\n"
            f"{decl}normalizeCode(code: unknown): string | null {{\n"
            "  let s = typeof code === 'string' ? code : code === null || code === undefined ? '' : String(code)\n"
        )
    else:
        head = (
            "/** 归一化（同 Core pam.compute_share.codes.norm）：返回 BODY_LEN 位本体，格式不对返回 null。\n"
            " * 输入宽容：本档前缀与历史前缀（HISTORIC_PREFIXES）都剥，大小写不敏感；输出永远是本体，前缀只在 formatCode 里出现。 */\n"
            f"{decl}normalizeCode(code) {{\n"
            "  let s = typeof code === 'string' ? code : code === null || code === undefined ? '' : String(code)\n"
        )
    body = ["  " + line.strip() for line in _steps_js(contract).splitlines()]
    tail = [
        f"  return new RegExp('^[' + ALPHABET + ']{{{body_len}}}$').test(s) ? s : null",
        "}",
    ]
    return "\n".join([head.rstrip("\n"), *body, *tail])


def _format_fn(typed: bool, contract: dict, decl: str = "export function ") -> str:
    sig = f"{decl}formatCode(body: string): string {{" if typed else f"{decl}formatCode(body) {{"
    return "\n".join([
        f"/** 本体 → 展示形（{example_of(contract)}，按 GROUP 分组）：不管输入命中哪个前缀，出口只有这一个 */",
        sig,
        "  const parts: string[] = []" if typed else "  const parts = []",
        "  for (let i = 0; i < body.length; i += GROUP) parts.push(body.slice(i, i + GROUP))",
        "  return [PREFIX, ...parts].join('-')",
        "}",
    ])


def example_of(contract: dict) -> str:
    """注释里那个 FAMILIAR-XXXX-… 的写法也按契约拼，前缀 / 分组改了注释不会留在旧样子。"""
    group = contract["group"]
    return "-".join([contract["prefix"], *(["X" * group] * (contract["body_len"] // group))])


def render_relay(contract: dict) -> str:
    head = "\n".join([
        f"// {GEN_NOTE}",
        f"// 共享算力口令（proto/CONTRACT.md「共享算力 v1」）：{example_of(contract)}，Crockford base32。",
        "// 归一化顺序就是 proto/codes.json 的 normalize 数组：先按 ALL_PREFIXES（本档前缀 + 历史前缀，长的先试）剥一次前缀，",
        "// 再映射 I/L/O；反过来会把前缀里的 I/L 折成 1。历史前缀的字面量来自 " + IDENTITY_SOURCE_REF + "，这里只是生成物。",
    ])
    return "\n".join([
        head,
        _consts_js(contract),
        "",
        _normalize_fn(contract, typed=False),
        "",
        _format_fn(False, contract),
        "",
    ])


def render_web(contract: dict) -> str:
    group_count = contract["body_len"] // contract["group"]
    head = "\n".join([
        f"// {GEN_NOTE}",
        f"// 共享算力口令（proto/CONTRACT.md「共享算力 v1」）：{example_of(contract)}，Crockford base32。",
        "// 归一化顺序就是 proto/codes.json 的 normalize 数组：先按 ALL_PREFIXES（本档前缀 + 历史前缀，长的先试）剥一次前缀，",
        "// 再映射 I/L/O；反过来会把前缀里的 I/L 折成 1。历史前缀的字面量来自 " + IDENTITY_SOURCE_REF + "，这里只是生成物。",
    ])
    scan = "\n".join([
        "/** 输入侧允许的字符：字母表 + 会被折成本体字符的 I/L/O（口令里抄错一个 O 也认） */",
        "const INPUT_CHARS = ALPHABET + Object.keys(ALIASES).join('')",
        "const GROUP_RE = '" + SEP_CLASS_IN_JS_STRING + "*(' + '[' + INPUT_CHARS + ']{' + GROUP + '})'",
        "/** 前缀只从 ALL_PREFIXES 拼：转发来的旧口令（历史前缀）也要认出来，不在这里写第二处前缀 */",
        "const PREFIX_RE = '(?:' + ALL_PREFIXES.join('|') + ')'",
        "const SCAN_RE = new RegExp(PREFIX_RE + GROUP_RE.repeat(GROUP_COUNT), 'i')",
    ])
    find = "\n".join([
        "/** 在任意文字里找口令（转发来的话、链接、剪贴板），返回展示形（命中历史前缀也规范化成本档前缀）；找不到返回 null */",
        "export function findCode(text: string | null | undefined): string | null {",
        "  const m = SCAN_RE.exec(text ?? '')",
        "  if (!m) return null",
        "  const body = normalizeCode(m.slice(1, 1 + GROUP_COUNT).join(''))",
        "  return body ? formatCode(body) : null",
        "}",
    ])
    return "\n".join([
        head,
        _consts_js(contract),
        "",
        _normalize_fn(contract, typed=True),
        "",
        _format_fn(True, contract),
        "",
        scan,
        "",
        find,
        "",
    ])


def render_site(contract: dict) -> str:
    """站点页面 /s 的那一份：浏览器全局（站点不跑构建，s.html 直接 <script> 引它）。

    页面里因此没有第二处前缀字面量：认口令、规范化、复制、深链传参都走这一份生成物。
    """
    group_count = contract["body_len"] // contract["group"]

    def indented(text: str) -> str:
        return "\n".join(("  " + ln) if ln.strip() else ln for ln in text.splitlines())

    head = "\n".join([
        f"// {GEN_NOTE}",
        f"// 共享算力口令（proto/CONTRACT.md「共享算力 v1」）：{example_of(contract)}，Crockford base32。",
        "// 站点口令页 site/public/s.html 只读这一份：输入宽容（本档前缀 + 历史前缀），输出一律本档前缀。",
        "// 历史前缀的字面量来自 " + IDENTITY_SOURCE_REF + "，页面里不许再写第二处。",
        "window.FAMILIAR_CODES = (() => {",
    ])
    scan = "\n".join([
        "/** 输入侧允许的字符：字母表 + 会被折成本体字符的 I/L/O（口令里抄错一个 O 也认） */",
        "const INPUT_CHARS = ALPHABET + Object.keys(ALIASES).join('')",
        "const GROUP_RE = '" + SEP_CLASS_IN_JS_STRING + "*(' + '[' + INPUT_CHARS + ']{' + GROUP + '})'",
        "const PREFIX_RE = '(?:' + ALL_PREFIXES.join('|') + ')'",
        "const SCAN_RE = new RegExp(PREFIX_RE + GROUP_RE.repeat(GROUP_COUNT), 'i')",
    ])
    find = "\n".join([
        "/** 在任意文字里找口令（#<历史前缀>-… 这种旧口令、&from= 署名、聊天里粘来的整句），返回展示形；找不到返回 null */",
        "function findCode(text) {",
        "  const m = SCAN_RE.exec(text === null || text === undefined ? '' : String(text))",
        "  if (!m) return null",
        "  const body = normalizeCode(m.slice(1, 1 + GROUP_COUNT).join(''))",
        "  return body ? formatCode(body) : null",
        "}",
    ])
    tail = "\n".join([
        "  return Object.freeze({",
        "    PREFIX, HISTORIC_PREFIXES, LEGACY_PREFIXES, ALL_PREFIXES, BODY_LEN, GROUP, GROUP_COUNT, ALPHABET, ALIASES,",
        "    normalizeCode, formatCode, findCode,",
        "  })",
        "})()",
    ])
    body = "\n".join([
        _consts_js(contract, decl="const "),
        "",
        _normalize_fn(contract, typed=False, decl="function "),
        "",
        _format_fn(False, contract, decl="function "),
        "",
        scan,
        "",
        find,
    ])
    return "\n".join([head, indented(body), tail, ""])


TARGETS = (
    (OUT_CORE, lambda c, v: render_core(c)),
    (OUT_RELAY, lambda c, v: render_relay(c)),
    (OUT_WEB, lambda c, v: render_web(c)),
    (OUT_SITE, lambda c, v: render_site(c)),
    (OUT_VECTORS, lambda c, v: render_vectors(c, v)),
)


# ───────────────────────── Android / Windows 静态比对 ─────────────────────────
def _expand_class(cls: str) -> set[str] | None:
    out: set[str] = set()
    i = 0
    while i < len(cls):
        ch = cls[i]
        if ch == "\\":
            i += 1
            if i >= len(cls):
                return None
            out.add(cls[i])
            i += 1
            continue
        if i + 2 < len(cls) and cls[i + 1] == "-":
            lo, hi = ch, cls[i + 2]
            if ord(lo) > ord(hi):
                return None
            out.update(chr(n) for n in range(ord(lo), ord(hi) + 1))
            i += 3
            continue
        out.add(ch)
        i += 1
    return out


# ───────── 字符类的语义展开（跟 SEP_CLASS 走，不是第二份口径）─────────
# 上面那个 _expand_class 只认「写死的字面字符 + a-z 这种区间」，认不了 \s 与 \u2010 这类转义：
# 而 SEP_CLASS 恰恰全用转义写的。这里按「Python 正则怎么读这段字符类」来展开，
# 让「连字符变体的期望集合」永远从 SEP_CLASS 一处长出来（改 SEP_CLASS = 改所有端的口径）。
_CLASS_TOKEN_RE = re.compile(r"\\u([0-9A-Fa-f]{4})|\\(.)|(.)", re.S)


def _class_tokens(body: str) -> list[tuple[str, str]] | None:
    """字符类内容 → [(字面字符, "char") | ("-", "dash") | (空白类, "ws")]，看不懂的转义返回 None。"""
    out: list[tuple[str, str]] = []
    for m in _CLASS_TOKEN_RE.finditer(body):
        if m.group(1):
            out.append((chr(int(m.group(1), 16)), "char"))
        elif m.group(2):
            esc = m.group(2)
            if esc in "sdDwW":
                out.append((esc, "ws"))
            elif esc == "-":
                out.append(("-", "char"))  # 转义的 - 是字面字符，不是区间符
            else:
                return None
        else:
            out.append((m.group(3), "dash" if m.group(3) == "-" else "char"))
    return out


def sep_class_variants(cls: str = SEP_CLASS) -> tuple[str, ...]:
    """SEP_CLASS 展开后的连字符变体（按码点排序，不含空白）：macOS 的 hyphenVariants 必须与它逐字相同。

    空白（\\s）不算「连字符变体」，跳过；展开不出来返回空元组，调用方按「对不上」报问题（宁可红，不静默放过）。
    """
    m = re.fullmatch(r"\[([^\]]+)\]", cls)
    if m is None:
        return ()
    toks = _class_tokens(m.group(1))
    if toks is None:
        return ()
    out: set[str] = set()
    i = 0
    while i < len(toks):
        ch, kind = toks[i]
        if kind == "ws":
            i += 1
            continue
        if i + 2 < len(toks) and toks[i + 1][1] == "dash" and toks[i + 2][1] != "ws":
            lo, hi = ch, toks[i + 2][0]
            if ord(lo) > ord(hi):
                return ()
            out.update(chr(n) for n in range(ord(lo), ord(hi) + 1))
            i += 3
            continue
        out.add(ch)
        i += 1
    return tuple(sorted(out))


def _chars_repr(chars) -> str:
    """('-'、'\\u2010' …)：非 ASCII 的一律写成转义，问题文本在终端里对得上、diff 得起。"""
    return "(" + ", ".join(repr(c) if c.isascii() else f"'\\u{ord(c):04X}'" for c in sorted(chars)) + ")"


_SWIFT_ESCAPE_RE = re.compile(r"\\u\{([0-9A-Fa-f]{1,6})\}|\\.")


def _swift_unescape(lit: str) -> str:
    """Swift 字符串字面量里的转义：\\u{2010} / \\\\ / \\" / \\n ……（正则里写的是转义码，这里读回真字符）。"""
    simple = {"\\\\": "\\", '\\"': '"', "\\n": "\n", "\\t": "\t", "\\0": "\0"}

    def sub(m: re.Match[str]) -> str:
        if m.group(1):
            return chr(int(m.group(1), 16))
        return simple.get(m.group(0), m.group(0)[1:])

    return _SWIFT_ESCAPE_RE.sub(sub, lit)


def _swift_str_array(text: str, name: str) -> list[str] | None:
    """取 `static let <name> = ["…", "…"]` 展开成字符串列表；找不到 / 不是纯字符串字面量返回 None。"""
    m = re.search(rf"^\s*static let {name}\s*=\s*\[([^\]\n]*)\]", text, re.M)
    if m is None:
        return None
    items: list[str] = []
    rest = re.sub(r'"((?:[^"\\]|\\.)*)"', lambda s: items.append(s.group(1)) or "", m.group(1))
    if rest.replace(",", "").strip():
        return None  # 数组里混了表达式（例如从别处拼进来）：本门禁只认写死的字面量
    return [_swift_unescape(x) for x in items]


def endpoint_coverage_problems() -> list[str]:
    """实现清单 == 端清单：契约的每一端都得有「跟着契约走」的实现被本脚本盯着。

    core / relay / web 是生成物（改了契约就重生成，--check 比对内容）；android / windows / macos 是手写实现，
    只能静态比对常量。任何一端掉出实现清单，就等于那一端从此可以悄悄跟契约脱钩。
    """
    covered = set(GENERATED_ENDS) | set(PLATFORM_FILES)
    missing = sorted(set(CONTRACT_ENDS) - covered)
    extra = sorted(covered - set(CONTRACT_ENDS))
    problems: list[str] = []
    if missing:
        problems.append(f"契约端 {', '.join(sorted(CONTRACT_ENDS))} 里这些端没有实现被检查：{missing}")
    if extra:
        problems.append(f"实现清单里有契约里没有的端：{extra}（先定契约，再加实现）")
    return problems


def _macos_problems(contract: dict, want: set[str], text: str) -> list[str]:
    """macOS 是第 6 份手写实现（FirstOpen.swift）：常量 + 由常量拼出来的正则。

    这里比对六件事：前缀常量、分组位数、组数×分组 == body_len、输入字符类展开 == 字母表 + O I L、
    历史前缀 == 身份表的 share_code_prefixes（按长度降序）、连字符变体 == SEP_CLASS 展开后的集合。
    另外两条防回退：正则必须是「常量拼出来的」（不能又写死前缀或 {4}），否则改契约时这一端又会悄悄脱钩。
    """
    problems: list[str] = []

    def const(name: str) -> str | None:
        m = re.search(rf'^\s*static let {name} = "([^"]*)"', text, re.M)
        return m.group(1) if m else None

    def int_const(name: str) -> int | None:
        m = re.search(rf"^\s*static let {name} = (\d+)\b", text, re.M)
        return int(m.group(1)) if m else None

    prefix, group, groups = const("prefix"), int_const("group"), int_const("groups")
    alphabet, code_class = const("alphabet"), const("codeClass")
    if prefix is None:
        problems.append("找不到 static let prefix 常量（正则与归一化都要从它拼）")
    elif prefix != contract["prefix"]:
        problems.append(f"prefix 常量是 {prefix!r}，契约是 {contract['prefix']!r}")
    if group is None or groups is None:
        problems.append("找不到 static let group / groups 常量（位数与组数只能来自契约）")
    else:
        if group != contract["group"]:
            problems.append(f"group 常量是 {group}，契约是 {contract['group']}")
        if group * groups != contract["body_len"]:
            problems.append(f"group × groups = {group * groups}，契约 body_len 是 {contract['body_len']}")
    if alphabet is None:
        problems.append("找不到 static let alphabet 常量")
    elif alphabet != contract["alphabet"]:
        problems.append(f"alphabet 常量是 {alphabet!r}，契约是 {contract['alphabet']!r}")
    if code_class is None:
        problems.append("找不到 static let codeClass 常量（输入侧字符类）")
    else:
        m = re.fullmatch(r"\[([^\]]+)\]", code_class)
        expanded = _expand_class(m.group(1)) if m else None
        if expanded is None:
            problems.append(f"codeClass 不是可解析的字符类：{code_class!r}")
        elif expanded != want:
            problems.append(f"codeClass 展开后是 {''.join(sorted(expanded))}，与字母表 + O I L 不一致（{''.join(sorted(want))}）")

    # 历史前缀：唯一真源是身份表（load_historic_prefixes 已按长度降序排好），Swift 里那份常量必须逐条与它相同。
    # 这条守的是「旧口令还认不认」：常量被改错（多一个 / 少一个 / 大小写错）四端就只有 macOS 静默跟丢了。
    historic = _swift_str_array(text, "historicPrefixes")
    if historic is None:
        problems.append("找不到可解析的 static let historicPrefixes 常量（只能写成字符串字面量数组，历史前缀只许来自身份表）")
    else:
        if sorted(historic) != sorted(HISTORIC_PREFIXES):
            problems.append(
                f"historicPrefixes 与身份表不一致：{tuple(historic)} vs {HISTORIC_PREFIXES}"
                f"（真源 {IDENTITY_SOURCE_REF}，按长度降序）"
            )
        elif [len(p) for p in historic] != sorted((len(p) for p in historic), reverse=True):
            problems.append(f"historicPrefixes 没按长度降序：{tuple(historic)}（剥前缀长的先试，短的放在前面会漏剥）")

    # 连字符变体：期望集合只从 SEP_CLASS 展开（它就是 Python / JS / Swift / Kotlin 四端的共同口径）。
    want_seps = sep_class_variants()
    variants = _swift_str_array(text, "hyphenVariants")
    if not want_seps:
        problems.append(f"SEP_CLASS 展开不出连字符变体：{SEP_CLASS!r}（展开不了的字符类等于没有口径）")
    elif variants is None:
        problems.append("找不到可解析的 static let hyphenVariants 常量（只能写成字符串字面量数组，变体集合只许来自 SEP_CLASS）")
    elif sorted(variants) != list(want_seps):
        problems.append(
            f"hyphenVariants 与 SEP_CLASS 不一致：{_chars_repr(variants)} vs {_chars_repr(want_seps)}"
            "（多折一个就是把该非法的输入认成合法，少折一个就是把屏幕上的口令认不出来）"
        )

    pattern_line = re.search(r"^\s*static let codePattern = (.+)$", text, re.M)
    if pattern_line is None:
        problems.append("找不到 static let codePattern（口令形状必须是常量拼出来的）")
    else:
        line = pattern_line.group(1)
        if "codeClass" not in line or r"\(group)" not in line or r"\(groups)" not in line:
            problems.append("codePattern 没有从 codeClass / group / groups 拼：改契约时这一端会悄悄脱钩")
        if contract["prefix"] in line:
            problems.append("codePattern 里又写死了前缀字面量：前缀只能来自 prefix 常量")
        if re.search(r"\{\d+\}", line):
            problems.append(f"codePattern 里写死了位数：{line.strip()[:80]}")
    if re.search(re.escape('"' + contract["prefix"] + "["), text):
        problems.append("别处还写着以字面量前缀开头的正则（口令形状只许来自 codePattern）")
    return problems


def check_platforms(contract: dict, names: list[str], quiet: bool) -> int:
    steps = build_steps(contract)
    want = set(contract["alphabet"]) | set(alias_map(contract, steps))
    counts = contract["body_len"] // contract["group"]
    rc = 0
    for name in names:
        for rel in PLATFORM_FILES[name]:
            path = REPO / rel
            if not path.exists():
                print(f"✗ {name}：找不到 {rel}")
                rc = 2
                continue
            text = path.read_text(encoding="utf-8")
            problems: list[str] = []
            if name == "macos":
                problems = _macos_problems(contract, want, text)
            else:
                if contract["prefix"] not in text:
                    problems.append(f"实现里没有前缀 {contract['prefix']}")
                groups = [(m.group(1), int(m.group(2))) for m in re.finditer(r"\[([^\]]+)\]\{(\d+)\}", text)]
                same = [(c, n) for c, n in groups if _expand_class(c) == want]
                if sum(1 for _, n in same if n == contract["group"]) < counts:
                    problems.append(f"按字节表 {''.join(sorted(want))} 分组、每组 {contract['group']} 位的写法不到 {counts} 处（前缀 + {contract['body_len']} 位本体）")
                wrong = [(c, n) for c, n in same if n != contract["group"]]
                if wrong:
                    problems.append(f"分组位数与契约不一致：{wrong[:3]}")
            if problems:
                rc = 1
                print(f"✗ {name}：{rel}")
                for p in problems:
                    print(f"    {p}")
            elif not quiet:
                print(f"✓ {name}：{rel}（前缀 {contract['prefix']} + {contract['group']} 位一组 × {counts}；只做静态比对）")
    if rc == 0 and not quiet:
        print("注意：Android 不跑 Kotlin 单测、Windows 不跑 node --test、macOS 的常量只做静态比对，运行时未验证；这里只比对实现里写死的常量与契约")
    return rc


# ───────────────────────── 主流程 ─────────────────────────
def rel(path: Path) -> str:
    return path.relative_to(REPO).as_posix()


def diff_summary(have: str, want: str) -> str:
    diff = list(difflib.unified_diff(have.splitlines(), want.splitlines(), fromfile="磁盘上", tofile="按契约生成", lineterm="", n=1))
    if not diff:
        return ""
    shown = diff[:40]
    more = "" if len(diff) <= 40 else f"\n… 还有 {len(diff) - 40} 行差异"
    return "\n".join(shown) + more


def run(check: bool, quiet: bool) -> int:
    contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
    problems = validate(contract)
    if problems:
        print(f"✗ {rel(CONTRACT)} 不合规：")
        for p in problems:
            print(f"    {p}")
        return 2
    vectors = build_vectors(contract)
    problems = check_vectors(vectors, contract)
    if problems:
        print("✗ 向量表不合格：")
        for p in problems:
            print(f"    {p}")
        return 2
    rc = 0
    for path, render in TARGETS:
        want = render(contract, vectors)
        if check:
            have = path.read_text(encoding="utf-8") if path.exists() else ""
            if have == want:
                if not quiet:
                    print(f"✓ {rel(path)}")
                continue
            rc = 1
            print(f"✗ {rel(path)} 与契约不一致（重跑 ops/ci/gen_codes.py 覆盖）")
            text = diff_summary(have, want)
            if text:
                print(text)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(want, encoding="utf-8")
            print(f"写入 {rel(path)}（{len(want.splitlines())} 行）")
    if not check:
        print(f"向量 {len(vectors)} 条：合法 {sum(1 for v in vectors if v['expected'])} 条，非法 {sum(1 for v in vectors if not v['expected'])} 条")
    return rc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="从 proto/codes.json 生成口令常量、各端归一化实现与向量表")
    ap.add_argument("--check", action="store_true", help="只比对，不一致退出码 1")
    ap.add_argument("--quiet", action="store_true", help="只打印不一致的项")
    ap.add_argument("--check-platforms", action="store_true", help="静态比对 Android / Windows / macOS 实现里写死的常量")
    ap.add_argument("--platform", default=",".join(PLATFORM_FILES), help="配合 --check-platforms：android,windows,macos")
    args = ap.parse_args(argv)
    # 历史前缀链断了 = 旧口令静默失效，和「契约没人跟」同级：先判，任何模式都不许绕过
    if HISTORIC_PROBLEMS:
        print(f"✗ 历史口令前缀（{IDENTITY_SOURCE_REF}）不合规：")
        for p in HISTORIC_PROBLEMS:
            print(f"    {p}")
        return 2
    # 实现清单 == 端清单：这条先判，任何模式都不许绕过（少一端 = 契约没人跟）
    coverage = endpoint_coverage_problems()
    if coverage:
        print("✗ 契约端覆盖不全：")
        for p in coverage:
            print(f"    {p}")
        return 2
    if args.check_platforms:
        names = [n.strip() for n in args.platform.split(",") if n.strip()]
        unknown = [n for n in names if n not in PLATFORM_FILES]
        if unknown:
            print(f"不认识：{unknown}（只有 {sorted(PLATFORM_FILES)}）")
            return 2
        contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
        problems = validate(contract)
        if problems:
            for p in problems:
                print(f"✗ 契约：{p}")
            return 2
        return check_platforms(contract, names, args.quiet)
    return run(args.check, args.quiet)


if __name__ == "__main__":
    sys.exit(main())
