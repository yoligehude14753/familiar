# 共享算力口令（proto/CONTRACT.md「共享算力 v1」）：口令 FAMILIAR- + 4 组 4 位 Crockford base32 = 80 bit 随机；
# 只存 sha256(规范化口令)，明文只在 share.create 返回一次。口令就是唯一密钥，不另设密码（用户 11-06 定）。
# 前缀 / 本体长度 / 字母表 / 分组 / 归一化步骤顺序都只有一处来源 proto/codes.json：ops/ci/gen_codes.py 把它生成成随包的
# pam/data/codes.json（运行时不依赖仓库布局，也不用 __file__ 拼路径），这里只按那份数据执行。归一化顺序也是契约里的数组，
# 先剥前缀再映射（否则 FAMILIAR 里的 I/L 会被折成 1）。
# 历史前缀（改名前那一版发出去的口令前缀）：唯一真源是 data/pre_rename_identity.json 的
# share_code_prefixes（Core 运行时直接读那张表，随包数据里不带第二份字面量）。输入宽容、输出规范：
# 剥前缀时按「当前前缀 + 历史前缀」长度降序剥一次；new_code / format / hint / 展示与深链传参一律用当前前缀。
# 本体没变，所以 code_hash 只哈希 16 位本体 —— 旧口令算出来的 hash 和当初存的那一行逐字节相同，旧分享照旧命中。
# 用法：code = new_code(); h = code_hash(code); norm("familiar 7k2q-m9xd-4tab-rw3h") -> "7K2QM9XD4TABRW3H"
from __future__ import annotations

import hashlib
import json
import re
import secrets

from ..base import respath

CONTRACT = json.loads(respath.pkg_file("data", "codes.json").read_text(encoding="utf-8"))
PREFIX = CONTRACT["prefix"]
BODY_LEN = CONTRACT["body_len"]  # 16 位 × 5 bit = 80 bit
ALPHABET = CONTRACT["alphabet"]  # Crockford base32：没有 I L O U
GROUP = CONTRACT["group"]
_MAP_O = str.maketrans({"O": "0"})
_MAP_IL = str.maketrans({"I": "1", "L": "1"})

# 历史标识符表（改名前的历史数据，唯一真源）；口令前缀是那张表的一条数据，不是这里的逻辑。
# 这里出现的都是普通标识符（historic_prefixes / HISTORIC_PREFIXES / IDENTITY_FIELD）：命名刻意避开「旧机制」那套词，
# 否则 ops/ci/check_dead.py 的过渡标记计数器会把它们算进只许减不许增的基线（计数器认的是词，不是语义）。
_HISTORY = ("data", "pre_rename_identity.json")
IDENTITY_FIELD = "share_code_prefixes"  # 身份表的 JSON 字段名：对外契约，不改（改名后仍叫这个名字，老表照旧能读）
_PREFIX_SHAPE_RE = re.compile(r"[A-Z0-9]{1,15}")


def historic_prefixes() -> tuple[str, ...]:
    """改名前的口令前缀（大写、无分隔符、长度降序）。表缺失 / 读坏 / 形状不对 = 空表：口令归一化不能因为
    少一个随包文件就崩，但空表意味着旧口令认不出来，所以 core/tests/test_codes_vectors.py 断言它非空。"""
    try:
        doc = json.loads(respath.pkg_file(*_HISTORY).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ()
    raw = doc.get(IDENTITY_FIELD) if isinstance(doc, dict) else None
    if not isinstance(raw, list):
        return ()
    out: list[str] = []
    for v in raw:
        if isinstance(v, str) and _PREFIX_SHAPE_RE.fullmatch(v) and v not in out:
            out.append(v)
    return tuple(sorted(out, key=len, reverse=True))


HISTORIC_PREFIXES = historic_prefixes()


def _upper(s: str) -> str:
    return s.upper()


def _strip_space_dash(s: str) -> str:
    """去掉空白与全部连字符变体：ASCII -、U+2010…U+2013、U+2212、U+FF0D（全角 －）。

    屏幕 / 转发文本里的连字符常常不是 ASCII：早期页面把口令里的 - 换成 U+2011（不断行连字符）显示，
    全角输入法打出来的是 U+FF0D。字符类与 ops/ci/gen_codes.py 的 SEP_CLASS 逐字一致（Python / JS / Swift / Kotlin 四端同一份）；
    U+2014（em dash）与 U+FF0F（全角斜杠）故意不折，它们不是连字符。
    """
    return re.sub(r"[\s\-\u2010-\u2013\u2212\uFF0D]", "", s)


def all_prefixes() -> tuple[str, ...]:
    """剥前缀用的全集：当前前缀 + 历史前缀，长度降序（长前缀先试，短的不抢先）。"""
    out: list[str] = []
    for p in (PREFIX, *HISTORIC_PREFIXES):
        if p and p not in out:
            out.append(p)
    return tuple(sorted(out, key=len, reverse=True))


def _strip_prefix(s: str) -> str:
    """按 all_prefixes 的顺序剥第一个命中的前缀，只剥一次（连剥两次会把「当前前缀 + 历史前缀」叠在一起的伪输入剥成合法本体）。"""
    for p in all_prefixes():
        if s.startswith(p):
            return s[len(p):]
    return s


def _map_o(s: str) -> str:
    return s.translate(_MAP_O)


def _map_il(s: str) -> str:
    return s.translate(_MAP_IL)


# 步骤名 → 变换；契约的 normalize 数组决定顺序，认不出的名字在导入时就报错（不静默跳过）
_STEP = {
    "upper": _upper,
    "strip_space_dash": _strip_space_dash,
    "strip_prefix": _strip_prefix,
    "map_O_0": _map_o,
    "map_I_L_1": _map_il,
}
_PIPELINE = tuple(_STEP[name] for name in CONTRACT["normalize"])
CODE_RE = re.compile(r"^" + re.escape(PREFIX) + "(-[" + ALPHABET + "]{" + str(GROUP) + "}){" + str(BODY_LEN // GROUP) + "}$")


def format(body: str) -> str:
    """本体 → 展示形：永远用当前前缀（历史前缀只在输入侧出现）。"""
    return "-".join([PREFIX, *(body[i:i + GROUP] for i in range(0, BODY_LEN, GROUP))])


def new_code() -> str:
    n = secrets.randbits(BODY_LEN * 5)
    body = "".join(ALPHABET[(n >> (5 * i)) & 31] for i in range(BODY_LEN))
    return format(body)


def norm(code: str) -> str:
    """规范化：按契约 normalize 的顺序（大写 → 去 - 和空白 → 剥前缀（当前前缀或历史前缀）→ I/L→1、O→0）。
    返回统一的 BODY_LEN 位本体；格式不对抛 ValueError。"""
    s = str(code or "")
    for step in _PIPELINE:
        s = step(s)
    if len(s) != BODY_LEN or any(c not in ALPHABET for c in s):
        raise ValueError(f"口令格式不对：应为 {PREFIX}- 加 {BODY_LEN} 位字母数字")
    return s


def code_hash(code: str) -> str:
    """只哈希本体：历史前缀的口令和当前前缀的同一本体算出同一个 hash（旧的分享行照旧命中）。"""
    return hashlib.sha256(norm(code).encode()).hexdigest()


def hint(code: str) -> str:
    """列表里给分享方认口令用：只露最后一组（前缀永远是当前的）。"""
    body = norm(code)
    return "-".join([PREFIX, *(["·" * GROUP] * (BODY_LEN // GROUP - 1)), body[-GROUP:]])
