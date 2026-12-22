# 口令向量（proto/codes_vectors.json）：Core 的归一化逐条比对向量表。Core / 中继 / 网页读同一份向量，谁跟契约跑偏这里就红。
# 期望值由 ops/ci/gen_codes.py 的参考实现算出（不手写），非法输入的期望值是 null；「先剥前缀再映射字母」的顺序也由它固定住。
# 另外几条：契约里的长度变了（前缀长度 / 本体长度）归一化结果必须仍然正好 body_len 位；中继不许再抄一份归一化实现；
# 改名前的历史前缀（唯一真源 core/src/pam/data/pre_rename_identity.json 的 share_code_prefixes）在归一化层被接受，
# 本体与 code_hash 与当前前缀逐字节相同（旧口令因此命中旧行），输出一律规范化成当前前缀，非法本体照样 ValueError。
# 本文件不写出历史前缀的字面量：历史字面量只在那一张身份表里（品牌门禁也是这么查的），这里从表里读。
# 跑：uv run pytest tests/test_codes_vectors.py
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from pam.base import respath
from pam.compute_share import codes

REPO = Path(__file__).resolve().parents[2]
CONTRACT = json.loads((REPO / "proto/codes.json").read_text(encoding="utf-8"))
VECTORS = json.loads((REPO / "proto/codes_vectors.json").read_text(encoding="utf-8"))["vectors"]
IDENTITY = json.loads((REPO / "core/src/pam/data/pre_rename_identity.json").read_text(encoding="utf-8"))
HISTORIC = tuple(IDENTITY[CONTRACT["legacy_prefixes_from"].split("#", 1)[1]])  # 历史前缀：只从身份表读
# 用例本体（不含前缀）：4 组 4 位，含 [[:alnum:]] 里合法的字母数字组合，写死是为了让断言读得懂
BODY = "RBE3KY44DNSCV4MT"
BODY_GROUPED = "RBE3-KY44-DNSC-V4MT"
# 参考实现（ops/ci/gen_codes.py）、官网口令页与站点生成物都随私有目录走，开源仓导出时不在：
# 用它们的用例就地跳过，纯 Core / 契约 / 向量表那几十条照旧全跑。
GEN_CODES = REPO / "ops/ci/gen_codes.py"
NEEDS_GEN_CODES = pytest.mark.skipif(not GEN_CODES.is_file(), reason="ops/ci 口令参考实现不在开源仓（私有覆盖层注入）")
NEEDS_SITE_PAGE = pytest.mark.skipif(not (REPO / "site/public/s.html").is_file(),
                                     reason="site/ 口令页不在开源仓（私有覆盖层注入）")


def norm_of(code):
    """Core 的 norm 对非法输入抛 ValueError；向量表里非法输入写成 null。"""
    try:
        return codes.norm(code)
    except (TypeError, ValueError):
        return None


@pytest.mark.parametrize("vector", VECTORS, ids=[repr(v["input"]) for v in VECTORS])
def test_vector(vector):
    assert norm_of(vector["input"]) == vector["expected"]


def test_contract_is_the_only_source():
    """Core 用的前缀 / 本体长度 / 字母表 / 分组 / 归一化顺序都来自 proto/codes.json，代码里没有第二份。"""
    assert (codes.PREFIX, codes.BODY_LEN, codes.ALPHABET, codes.GROUP) == (
        CONTRACT["prefix"], CONTRACT["body_len"], CONTRACT["alphabet"], CONTRACT["group"])
    assert codes.CONTRACT["normalize"] == CONTRACT["normalize"]
    assert len(codes.ALPHABET) == 32  # Crockford base32：5 bit 一位


def test_core_reads_generated_data():
    """Core 读随包的 pam/data/codes.json（生成物），不靠仓库布局、不靠 __file__ 拼路径。"""
    data = json.loads(respath.pkg_file("data", "codes.json").read_text(encoding="utf-8"))
    assert "gen_codes.py" in data["_generated"]
    assert (data["prefix"], data["body_len"], data["alphabet"], data["group"]) == (
        CONTRACT["prefix"], CONTRACT["body_len"], CONTRACT["alphabet"], CONTRACT["group"])


def test_generated_code_matches_contract():
    """new_code 按契约前缀 + 分组拼，CODE_RE 也按契约拼：前缀或本体长度一变，两处同时跟着变。"""
    for _ in range(20):
        code = codes.new_code()
        assert codes.CODE_RE.match(code), code
        assert code.startswith(codes.PREFIX + "-") and len(codes.norm(code)) == codes.BODY_LEN


def test_vectors_cover_required_shapes():
    """向量表本身的覆盖度：条数、两种临界长度、空串 / null / 只有前缀、全小写、前缀大小写混杂、含 O I L 的合法用例。"""
    texts = [v["input"] for v in VECTORS]
    assert len(VECTORS) >= 40
    lengths = {len(t) for t in texts if isinstance(t, str)}
    assert {23, 27} <= lengths
    assert any(t == "" for t in texts)
    assert any(t is None for t in texts)
    assert any(isinstance(t, str) and t.upper() == codes.PREFIX for t in texts)
    assert any(isinstance(t, str) and t.lower() == t and codes.PREFIX.lower() in t for t in texts)
    assert any(isinstance(t, str) and t.upper() != t and t.lower() != t and t.upper().startswith(codes.PREFIX) for t in texts)
    assert any(isinstance(v["input"], str) and set(v["input"].upper()) & set("OIL") and v["expected"] for v in VECTORS)
    assert all(len(v["expected"]) == codes.BODY_LEN for v in VECTORS if v["expected"])


@pytest.mark.parametrize("prefix_len,body_len", [(1, 16), (2, 16), (4, 16), (8, 16), (12, 16), (8, 8), (8, 20), (8, 24)])
def test_length_contract_holds_when_lengths_change(prefix_len, body_len, monkeypatch):
    """前缀长度和本体长度都只是契约里的两个数：换成别的值，归一化结果仍然正好 body_len 位。

    写死位数的实现在这里红 —— 中继原本判 8 个字符的前缀却 slice(4)，剥完剩 20 位，兑换全失败（M-01）。
    """
    prefix = (codes.ALPHABET * 2)[:prefix_len]
    body = (codes.ALPHABET * 2)[:body_len]
    grouped = "-".join(body[i:i + codes.GROUP] for i in range(0, body_len, codes.GROUP))
    monkeypatch.setattr(codes, "PREFIX", prefix)
    monkeypatch.setattr(codes, "BODY_LEN", body_len)
    got = codes.norm(f"{prefix}-{grouped}")
    assert got == body
    assert len(got) == body_len
    assert len(codes.norm(f"{prefix.upper()} {grouped.replace('-', ' ')}".lower())) == body_len


def test_relay_has_no_second_normalizer():
    """中继不再自己抄一份归一化：worker.js 只从生成物导入（M-01 的病根就是抄一份、前缀长度没跟）。"""
    relay = (REPO / "relay/share/worker.js").read_text(encoding="utf-8")
    assert "from './codes.generated.js'" in relay
    assert "startsWith('FAMILIAR')" not in relay
    assert "slice(4)" not in relay


def test_reference_client_matches_vectors():
    """relay/share/ref_client.py 是**独立**的 Python 参考实现（故意不 import Core，用来对拍）：
    它自己写常量可以，但必须与契约一致 —— 这里用同一份向量逐条验证，写死位数的实现会红（M-01）。
    """
    import importlib.util

    path = REPO / "relay/share/ref_client.py"
    spec = importlib.util.spec_from_file_location("share_ref_client", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.PREFIX == codes.PREFIX
    assert mod.BODY_LEN == codes.BODY_LEN
    for v in VECTORS:
        # 非字符串的向量（null）也要对齐：Core 侧 norm 抛 ValueError → None，参考实现回 None。
        # 以前这里把 null 跳过，参考客户端 norm_code(None) 直接 AttributeError 也没人发现（审查 12-15）。
        assert mod.norm_code(v["input"]) == v["expected"], v["input"]
    assert mod.norm_code(None) is None and mod.norm_code(None) == norm_of(None)  # 两边对 null 是同一个答案


# ── 契约落到每一端：生成物三端 + 手写三端，少一端就有人跟契约脱钩 ──


def _gen_codes_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location("gen_codes_for_test", GEN_CODES)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@NEEDS_GEN_CODES
def test_every_endpoint_is_watched():
    """实现清单 == 端清单：{core, relay, web, site} 由生成物盯着，{android, windows, macos} 由静态比对盯着。

    少一端（例如 macos 这个第 6 份手写实现以前根本不在清单里）就失败 —— 否则那一端可以悄悄
    跟契约脱钩：改 proto/codes.json，生成物与 android/windows 都会红，macOS 照样绿灯。
    site 是单独一端：站点口令页 /s 不在 web 的构建里，读的是 site/public/_site/codes.generated.js。
    """
    mod = _gen_codes_module()
    assert set(mod.GENERATED_ENDS) | set(mod.PLATFORM_FILES) == set(mod.CONTRACT_ENDS)
    assert mod.endpoint_coverage_problems() == []
    assert "macos" in mod.PLATFORM_FILES
    assert "site" in mod.GENERATED_ENDS


@NEEDS_GEN_CODES
def test_macos_static_comparison_catches_contract_drift():
    """macOS 的四个常量与契约对得上；契约一改（前缀 / 分组 / 字母表 / 本体长度）它就红。"""
    import json as _json

    mod = _gen_codes_module()
    text = (REPO / mod.PLATFORM_FILES["macos"][0]).read_text(encoding="utf-8")

    def problems(contract):
        steps = mod.build_steps(contract)
        want = set(contract["alphabet"]) | set(mod.alias_map(contract, steps))
        return mod._macos_problems(contract, want, text)

    assert problems(CONTRACT) == []
    for mutate in (
        {"prefix": CONTRACT["prefix"] + "X"},
        {"group": CONTRACT["group"] + 1},
        {"alphabet": CONTRACT["alphabet"][:-1] + CONTRACT["alphabet"][-2]},
        {"body_len": CONTRACT["body_len"] + CONTRACT["group"]},
    ):
        drifted = {**CONTRACT, **mutate}
        assert problems(drifted), f"macOS 没被契约漂移抓到：{mutate}"
        _json.dumps(drifted)  # 只用来看漂移后的契约是可序列化的（向量表也按它算）


# ── 改名前的历史前缀：输入宽容、输出规范、hash 不变（唯一真源是身份表，用例里不写字面量）──


def test_historic_prefixes_come_from_identity_table_only():
    """历史前缀只有一处真源：身份表的 share_code_prefixes。契约只写「去哪儿读」，代码里没有第二份。"""
    assert HISTORIC, "身份表里的 share_code_prefixes 空了，旧口令就再也认不出来"
    assert codes.HISTORIC_PREFIXES == tuple(sorted(HISTORIC, key=len, reverse=True))
    assert CONTRACT["legacy_prefixes_from"].endswith("#share_code_prefixes")
    assert not set(HISTORIC) & {codes.PREFIX}
    # 随包的 data/codes.json 故意不带历史字面量：Core 运行时读身份表，随包数据不做第二份真相
    packaged = respath.pkg_file("data", "codes.json").read_text(encoding="utf-8")
    for prefix in HISTORIC:
        assert prefix not in packaged, f"{prefix} 被写进了随包数据：历史字面量只许留在身份表"


def test_historic_prefix_normalizes_to_same_body_and_hash():
    """改名那一版发出去的口令在归一化层被接受：本体、code_hash、hint 与当前前缀逐字节相同（旧行照旧命中）。"""
    current = f"{codes.PREFIX}-{BODY_GROUPED}"
    assert codes.norm(current) == BODY
    for historic in HISTORIC:
        old = f"{historic}-{BODY_GROUPED}"
        assert codes.norm(old) == codes.norm(current) == BODY, old
        assert codes.code_hash(old) == codes.code_hash(current), old
        assert codes.norm(old.lower()) == BODY, "旧前缀大小写不敏感"
        assert codes.norm(f"  {old}  ") == BODY, "带空白也要认"
        # 输出一律规范化成当前前缀
        assert codes.format(codes.norm(old)) == current
        assert codes.hint(old) == codes.hint(current)
        assert codes.hint(old).startswith(codes.PREFIX + "-")
        assert not codes.hint(old).startswith(historic + "-")


@pytest.mark.parametrize("broken", [
    BODY_GROUPED[:-1],          # 15 位（截断）
    BODY_GROUPED + "X",         # 17 位
    "RBE3-KY44-DNSC-V4M!",      # 字母表外字符
    "RBE3-KY44-DNSC-V4MU",      # Crockford 没有 U
    "",                          # 只有前缀
])
def test_historic_prefix_does_not_rescue_invalid_body(broken):
    """前缀宽容不等于本体宽容：剥掉历史前缀后本体非法，照样 ValueError。"""
    for historic in HISTORIC:
        with pytest.raises(ValueError):
            codes.norm(f"{historic}-{broken}")
    with pytest.raises(ValueError):
        codes.norm(f"{codes.PREFIX}-{broken}")


@pytest.mark.parametrize("layered", [
    "{p}-{l}-" + BODY_GROUPED,   # 当前前缀 + 历史前缀叠在一起
    "{l}-{p}-" + BODY_GROUPED,   # 反过来叠
])
def test_prefix_is_stripped_exactly_once(layered):
    """只剥一次：叠了两层前缀的伪输入不许被连剥两次凑出一个合法本体。"""
    template = layered
    for historic in HISTORIC:
        text = template.format(p=codes.PREFIX, l=historic)
        with pytest.raises(ValueError):
            codes.norm(text)


def test_longer_prefix_wins_over_shorter():
    """长度降序剥离：短前缀是长前缀子串时不能抢先（PREFIX+历史前缀 这类输入按最长的那层剥）。"""
    assert codes.all_prefixes() == tuple(sorted({codes.PREFIX, *HISTORIC}, key=len, reverse=True))
    assert len(codes.all_prefixes()) == len(set(codes.all_prefixes())) == 1 + len(set(HISTORIC))


def test_generated_artifacts_carry_historic_prefixes():
    """三份生成物（relay / web / site）都带 HISTORIC_PREFIXES，而且就是身份表里那一串；Core 那份不带。

    生成物另留一行 `LEGACY_PREFIXES = HISTORIC_PREFIXES` 的向后兼容别名（web/src/lib/shareCode.ts 等既有引用
    还按旧名导入）。别名必须是指向同一个数组的常量，不许是第二份字面量 —— 两份漂了，网页端就认不出旧口令。
    """
    # 站点那份生成物随 site/ 走；导出仓里只验留下来的两份（私有树里三份都在，一个不少）。
    files = tuple(p for p in ("relay/share/codes.generated.js", "web/src/lib/codes.generated.ts",
                              "site/public/_site/codes.generated.js") if (REPO / p).is_file())
    assert len(files) >= 2, files
    want = sorted(HISTORIC)
    for rel in files:
        text = (REPO / rel).read_text(encoding="utf-8")
        m = re.search(r"HISTORIC_PREFIXES = Object\.freeze\(\[([^\]]*)\]\)", text)
        assert m, f"{rel} 没有 HISTORIC_PREFIXES 常量"
        got = sorted(re.findall(r"'([^']*)'", m.group(1)))
        assert got == want, f"{rel} 的历史前缀与身份表不一致：{got} ≠ {want}"
        assert re.search(r"LEGACY_PREFIXES = HISTORIC_PREFIXES\b", text), f"{rel} 的向后兼容别名没了"
        assert "ALL_PREFIXES" in text and "ALL_PREFIXES" in text.split("normalizeCode")[1][:800], \
            f"{rel} 剥前缀没有走 ALL_PREFIXES"
    core_data = (REPO / "core/src/pam/data/codes.json").read_text(encoding="utf-8")
    assert "HISTORIC_PREFIXES" not in core_data and "LEGACY_PREFIXES" not in core_data, \
        "随包数据里不该出现历史前缀常量：Core 运行时直接读身份表"


@NEEDS_GEN_CODES
def test_generator_reference_implementation_accepts_historic_prefix():
    """gen_codes.py 的参考归一化（向量表的 expected 由它算）也认历史前缀，且与 Core 逐条一致。"""
    mod = _gen_codes_module()
    assert mod.HISTORIC_PROBLEMS == []
    assert tuple(mod.HISTORIC_PREFIXES) == codes.HISTORIC_PREFIXES
    steps = mod.build_steps(CONTRACT)
    for historic in HISTORIC:
        old = f"{historic}-{BODY_GROUPED}"
        assert mod.normalize(old, CONTRACT, steps) == BODY
        assert mod.normalize(old, CONTRACT, steps) == codes.norm(old)
        assert mod.format_code(mod.normalize(old, CONTRACT, steps), CONTRACT) == f"{codes.PREFIX}-{BODY_GROUPED}"
        assert mod.normalize(f"{codes.PREFIX}-{historic}-{BODY_GROUPED}", CONTRACT, steps) is None


@NEEDS_SITE_PAGE
def test_site_page_reads_generated_codes_module():
    """站点口令页不许写第二处前缀：认口令走 /_site/codes.generated.js 的 window.FAMILIAR_CODES。"""
    html = (REPO / "site/public/s.html").read_text(encoding="utf-8")
    assert "/_site/codes.generated.js" in html
    assert "window.FAMILIAR_CODES" in html
    # 页面里不许再出现「前缀 + 分隔符」这种展示形字面量（FAMILIAR 作为产品名 / window 变量名当然还在）
    assert codes.PREFIX + "-" not in html, "s.html 里又写了一遍当前前缀的展示形"
    for prefix in HISTORIC:
        assert prefix not in html, f"s.html 里又写了一遍历史前缀 {prefix}"
    assert "code = C ? C.findCode(fragment) : null" in html
