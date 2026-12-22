# v5 品牌图标库自检：闭集覆盖 / 无孤儿 / 两侧命名空间不串 / 图形合规 /
# 注入只带本次盘面 / 匹配顺序与单一入口 / 真实盘面 0 字母兜底。
#
# 订正的是用户那句「agent 和模型的 icon 你是不是还没换，还没搞对，维护一个库，正确匹配吧」：
# 改版前图标写死在模板里、靠正则猜名字，`agent:claude_code` 与 `model:anthropic` 被同一张表接住。
# 现在图形只在 `brand_marks.py` 的 `BRAND_MARKS`（键 = `<kind>:<brand_id>`），模板先按 brand_id
# 精确查注入表，查不到才走只为老产物保留了旧正则，再查不到才 `unknown`，最后才是字母兜底。
from __future__ import annotations

import json
import re
import subprocess
from decimal import Decimal
from pathlib import Path

import pytest

from pam.annual_report import brand_marks, pricing, render

FIXTURES = Path(__file__).resolve().parent / "fixtures"
REAL_CENSUS = FIXTURES / "census_real_2026.json"

# 闭集（真相源在 pricing.py，这里只读出来，本文件不新增任何 brand_id）。
AGENT_IDS = frozenset(pricing.AGENT_BRAND_IDS.values())
# 别名表（带下划线，但它是闭集的一部分：别名不许指向闭集外的 id）。
AGENT_ALIASES = frozenset(pricing._AGENT_BRAND_ALIASES.values())
MODEL_IDS = frozenset({brand for _, brand in pricing.MODEL_BRAND_PREFIXES})
SIDE_CLOSED = {
    "agent": AGENT_IDS | AGENT_ALIASES | {pricing.BRAND_UNKNOWN},
    "model": MODEL_IDS | {pricing.BRAND_UNKNOWN},
}

# 模板原文（render 每次渲染都重读盘；这里固定住本轮的文本，纯静态断言用）。
TEMPLATE = render.template_text()

# 图形契约：100×100、只用 fill/stroke/opacity、无 defs / id / url() / 位图 / 外链。
# v6 换了真标，形状从「一条 path」变成「一条 path 里多个子路径 / 几个 circle+rect」，
# 白名单因此按真标形态放宽：`<g transform>` 与多个 `<path>/<circle>/<rect>/<polygon>` 都允许。
FORBIDDEN_ART = ("url(", "<defs", "<image", "http", "id=", "<style", "<use",
                 "currentColor", "class=", "onload", "onclick")
ALLOWED_TAGS = frozenset({"path", "circle", "rect", "g", "polygon", "ellipse"})
ALLOWED_ATTRS = frozenset({
    "d", "fill", "fill-rule", "opacity", "transform", "stroke", "stroke-width",
    "stroke-linecap", "stroke-linejoin", "stroke-dasharray",
    "cx", "cy", "r", "x", "y", "width", "height", "rx", "ry", "points",
})
GEOMETRY_ATTRS = frozenset({"cx", "cy", "r", "x", "y", "width", "height", "rx", "ry"})
TAG_RE = re.compile(r"<\s*([a-zA-Z][\w-]*)((?:\s+[^<>]*?)?)\s*/?>")
ATTR_RE = re.compile(r'([a-zA-Z-]+)\s*=\s*"([^"]*)"')
# 坐标可能写成 ".3"（去掉前导 0 的写法），所以数字必须允许以点开头。
NUM_RE = re.compile(r"-?(?:\d+(?:\.\d+)?|\.\d+)")
# `d` 的词法：命令字母或一个数（允许 ".3" 这种省掉前导 0 的写法）。
TOKEN_RE = re.compile(r"[A-Za-z]|-?(?:\d+\.\d*|\.\d+|\d+)")
D_ATTR_RE = re.compile(r'\sd="([^"]*)"')
PAINT_ATTR_RE = re.compile(r'\s(fill|stroke)="([^"]*)"')
# 近白的墨色：art 只用这几种颜色的标必须配深色底板（否则白标压白底 = 看不见）。
WHITEISH = frozenset({"#FFFFFF", "#FAFAFA", "#F8F8F8", "#F5F5F5", "#F2F2F2", "#FEFEFE"})

# 同一家族的 agent 标 / 模型标：两张独立的标，肉眼也得分开。
FAMILY_PAIRS = (
    ("claude_code", "anthropic"),
    ("codex", "openai"),
    ("gemini_cli", "google"),
    ("grok", "xai"),
    ("kimi", "moonshot"),
)


def _marks() -> list[tuple[str, str, dict]]:
    """摊平成 (kind, brand_id, mark) 三元组，供逐条断言。"""
    out = []
    for key, mark in brand_marks.BRAND_MARKS.items():
        kind, _, brand_id = key.partition(":")
        out.append((kind, brand_id, mark))
    return out


def _row(brand_id: str, name: str, tokens: int = 1_000, sessions: int = 1) -> dict:
    return {"id": name.lower().replace(" ", "-"), "name": name, "brand_id": brand_id,
            "tokens": tokens, "sessions": sessions, "share": 0.5}


def _payload(census: dict) -> dict:
    return render.boot_payload(census, {}, lang="zh", theme="auto")


def _brands(census: dict) -> dict:
    """注入表的位置：`census.brands`（payload 的键集是冻结契约，牌子挂在 census 这块数据里）。"""
    return _payload(census)["census"]["brands"]


def _ranked(rows: list[dict]) -> list[dict]:
    """与模板 paint2() 同一套取数口径：有名字、不是合成行、有 token 或有会话，取前 5。"""
    out = []
    for row in rows:
        name = str(row.get("name") or row.get("id") or "")
        if not name or re.fullmatch(r"<synthetic>|unknown", name, re.I):
            continue
        if (row.get("tokens") or 0) > 0 or (row.get("sessions") or 0) > 0:
            out.append(row)
    return sorted(out, key=lambda r: (-(r.get("tokens") or 0), -(r.get("sessions") or 0)))[:5]


def _section(start: str, end: str) -> str:
    """从模板里切一段源码（找不到就报错，别让断言在空串上通过）。"""
    head = TEMPLATE.index(start)
    return TEMPLATE[head:TEMPLATE.index(end, head)]


# ───────────────────────── 1. 闭集覆盖 ─────────────────────────
def test_agent_aliases_fold_into_the_closed_set() -> None:
    """别名只许折进已知 brand_id，不许自带新 id（否则注入集合会漂）。"""
    assert AGENT_ALIASES, "别名表空了，兼容老名字的折叠会整条断掉"
    assert AGENT_ALIASES <= AGENT_IDS, f"别名带出了闭集外的 id：{sorted(AGENT_ALIASES - AGENT_IDS)}"


def test_agent_closed_set_fully_covered() -> None:
    """agent 闭集每个 brand_id（含别名目标与 `unknown`）都要 `mark_for` 到一枚非空标。"""
    assert AGENT_IDS == frozenset(pricing.AGENT_BRAND_IDS.values())
    for brand_id in sorted(SIDE_CLOSED["agent"]):
        assert brand_marks.has_mark("agent", brand_id), f"agent 侧缺标：{brand_id}"
        mark = brand_marks.mark_for("agent", brand_id)
        assert mark["art"].strip(), f"agent:{brand_id} 的 art 是空的"
        assert mark["label"].strip(), f"agent:{brand_id} 缺 label"
        assert re.fullmatch(r"#[0-9A-Fa-f]{6}", mark["color"]), f"agent:{brand_id} 颜色不是 #RRGGBB"
        assert isinstance(mark["light"], bool), f"agent:{brand_id} 的 light 不是布尔"
    assert len(AGENT_IDS) == 29


def test_model_closed_set_fully_covered() -> None:
    """模型闭集每个 brand_id（含 `unknown`）都要 `mark_for` 到一枚非空标。"""
    for brand_id in sorted(SIDE_CLOSED["model"]):
        assert brand_marks.has_mark("model", brand_id), f"model 侧缺标：{brand_id}"
        mark = brand_marks.mark_for("model", brand_id)
        assert mark["art"].strip(), f"model:{brand_id} 的 art 是空的"
        assert mark["label"].strip(), f"model:{brand_id} 缺 label"
        assert re.fullmatch(r"#[0-9A-Fa-f]{6}", mark["color"])
    assert len(MODEL_IDS) == 14


def test_unknown_mark_is_neutral_and_side_local() -> None:
    """`unknown` 两侧都有、都是中性标，且不认识的一律落到它（绝不返回空）。"""
    a = brand_marks.mark_for("agent", pricing.BRAND_UNKNOWN)
    m = brand_marks.mark_for("model", pricing.BRAND_UNKNOWN)
    assert a["art"] and m["art"]
    assert a["label"] == m["label"] == "Unknown"
    assert a["color"] == m["color"] == brand_marks.NEUTRAL
    assert brand_marks.mark_for("agent", "no-such-brand") == a
    assert brand_marks.mark_for("model", "") == m
    assert brand_marks.mark_for("model", None) == m  # type: ignore[arg-type]


# ───────────────────────── 2. 无孤儿键 ─────────────────────────
def test_no_orphan_keys_outside_closed_set() -> None:
    """`BRAND_MARKS` 里不许有闭集之外的键；闭集里的每个 id 库里也都要有（双向，缺一不可）。"""
    orphans = []
    for key in brand_marks.BRAND_MARKS:
        kind, sep, brand_id = key.partition(":")
        if sep != ":" or kind not in brand_marks.KINDS or brand_id not in SIDE_CLOSED[kind]:
            orphans.append(key)
    assert orphans == [], f"闭集之外的键：{orphans}"
    assert set(brand_marks.AGENT_MARK_IDS) == SIDE_CLOSED["agent"]
    assert set(brand_marks.MODEL_MARK_IDS) == SIDE_CLOSED["model"]
    # 库里的键必须都是 `<kind>:<brand_id>` 形态（命名空间写在键上，不靠调用方猜）。
    assert all(k.split(":")[0] in ("agent", "model") for k in brand_marks.BRAND_MARKS)


# ───────────────────────── 3. 两侧命名空间不串 ─────────────────────────
@pytest.mark.parametrize("agent_id,model_id", FAMILY_PAIRS)
def test_same_family_but_different_marks(agent_id: str, model_id: str) -> None:
    """同一家族的 agent 标与模型标：color 或 art 至少一处不同（这是「没搞对」的根因所在）。"""
    a = brand_marks.mark_for("agent", agent_id)
    m = brand_marks.mark_for("model", model_id)
    assert a["color"] != m["color"] or a["art"] != m["art"], \
        f"agent:{agent_id} 与 model:{model_id} 画成了同一张标"
    assert a["art"] != m["art"], f"agent:{agent_id} 与 model:{model_id} 共用同一张图"
    assert a["label"] != m["label"], f"agent:{agent_id} 与 model:{model_id} 同名"


def test_kinds_do_not_see_each_other() -> None:
    """模型侧的 brand_id 在 agent 侧查不到（反之亦然），只能落到各自的中性标。"""
    for model_id in sorted(MODEL_IDS):
        if model_id in AGENT_IDS:  # pragma: no cover - 闭集当前不相交
            continue
        assert brand_marks.mark_for("agent", model_id) == brand_marks.mark_for("agent", "unknown")
    for agent_id in sorted(AGENT_IDS):
        if agent_id in MODEL_IDS:  # pragma: no cover - 闭集当前不相交
            continue
        assert brand_marks.mark_for("model", agent_id) == brand_marks.mark_for("model", "unknown")
    assert AGENT_IDS & MODEL_IDS == frozenset()


# ───────────────────────── 4. 图形合规 ─────────────────────────
def _path_geometry(d: str, where: str) -> tuple[list[tuple[Decimal, Decimal]], list[tuple[Decimal, Decimal]]]:
    """把一段 `d` 按 SVG 语义走一遍 → (落点, 控制点)。

    真标的 `d` 里相对命令与绝对命令混着用（取更短的写法），相对量因此是**负数**——
    「每个数字都在 0..100」这种按字面数字的验法对相对命令毫无意义。这里按几何回放验：
    每条命令走完后的**落点**（多边形顶点 / 弧端点）必须在 0..100 的画布内；
    贝塞尔控制点不是图形，允许少量出界（只给 ±15 的容差，防止变换整体算错）。
    """
    toks = TOKEN_RE.findall(d)
    pts: list[tuple[Decimal, Decimal]] = []
    ctrl: list[tuple[Decimal, Decimal]] = []
    cur = (Decimal(0), Decimal(0))
    start = (Decimal(0), Decimal(0))
    cmd: str | None = None
    i = 0
    groups = {"M": 1, "L": 1, "C": 3, "S": 2, "Q": 2, "T": 1}
    while i < len(toks):
        if toks[i].isalpha():
            cmd = toks[i]
            i += 1
            if cmd in "Zz":
                cur = start
                continue
        assert cmd, f"{where} 的 d 以数字开头"
        rel = cmd.islower()
        C = cmd.upper()
        ox, oy = (cur if rel else (Decimal(0), Decimal(0)))
        if C == "A":
            assert len(toks) >= i + 7, f"{where} 的弧参数不全"
            rx, ry, rot, laf, sf, x, y = (Decimal(t) for t in toks[i:i + 7])
            assert rx >= 0 and ry >= 0, f"{where} 的弧半径是负的"
            assert laf in (0.0, 1.0) and sf in (0.0, 1.0), f"{where} 的弧标志位不是 0/1"
            assert abs(rot) <= 360, f"{where} 的弧旋转角越界"
            i += 7
            cur = (x + ox, y + oy)
            pts.append(cur)
            continue
        if C in ("H", "V"):
            v = Decimal(toks[i])
            i += 1
            cur = (v + ox, cur[1]) if C == "H" else (cur[0], v + oy)
            pts.append(cur)
            continue
        assert C in groups, f"{where} 的 d 里有不认识的命令 {cmd!r}"
        n = groups[C] * 2
        assert len(toks) >= i + n, f"{where} 的 d 参数不足（{cmd}）"
        vals = [Decimal(t) for t in toks[i:i + n]]
        i += n
        for k in range(0, n, 2):
            p = (vals[k] + ox, vals[k + 1] + oy)
            if C in ("C", "S", "Q", "T"):
                ctrl.append(p)
            else:
                pts.append(p)
            cur = p
        if C == "M":
            start = pts[-1]
            cmd = "l" if rel else "L"
    return pts, ctrl


def test_art_honors_drawing_contract() -> None:
    """每条 art：非空、无 defs/id/url()/位图/外链、只用几何标签与白名单属性、几何落点在 0..100。"""
    for kind, brand_id, mark in _marks():
        art = mark["art"]
        where = f"{kind}:{brand_id}"
        assert isinstance(art, str) and art.strip(), f"{where} art 空"
        for bad in FORBIDDEN_ART:
            assert bad not in art, f"{where} 的 art 含禁用片段 {bad!r}"
        assert "\n" not in art, f"{where} art 里有换行（注入 JSON 时会多一份噪声）"
        for tag, attrs in TAG_RE.findall(art):
            assert tag in ALLOWED_TAGS, f"{where} 用了非几何标签 <{tag}>"
            for name, value in ATTR_RE.findall(attrs):
                assert name in ALLOWED_ATTRS, f"{where} 用了白名单外的属性 {name}="
                if name in GEOMETRY_ATTRS:
                    for raw in NUM_RE.findall(value):
                        assert 0 <= float(raw) <= 100, f"{where} 的 {name}={value} 出画布"
                elif name == "d":
                    points, ctrl = _path_geometry(value, where)
                    assert points, f"{where} 的 d 解析不出任何点"
                    for x, y in points:
                        assert 0 <= x <= 100 and 0 <= y <= 100, \
                            f"{where} 的几何落点 ({x}, {y}) 出画布"
                    for x, y in ctrl:
                        assert -15 <= x <= 115 and -15 <= y <= 115, \
                            f"{where} 的贝塞尔控制点 ({x}, {y}) 离画布太远"
                elif name in ("fill", "stroke"):
                    assert re.fullmatch(r"#[0-9A-Fa-f]{3,6}|none", value), \
                        f"{where} 的 {name}={value} 不是纯色"
        assert len(art) > 40, f"{where} 的 art 过于潦草（{len(art)} 字节）"


def test_art_may_use_groups_and_multiple_shapes() -> None:
    """真标的形态：允许 `<g transform>`、允许一条 path 装多个子路径、允许多个图形元素。"""
    multi = [(k, m) for k, m in brand_marks.BRAND_MARKS.items()
             if len(TAG_RE.findall(m["art"])) >= 2]
    assert len(multi) >= 12, f"只有 {len(multi)} 条 art 是多元素，素材看起来没合进来"
    subpaths = [k for k, m in brand_marks.BRAND_MARKS.items()
                if any(len(re.findall(r"[Mm]", d)) >= 2 for d in D_ATTR_RE.findall(m["art"]))]
    assert len(subpaths) >= 10, f"只有 {len(subpaths)} 条 art 是多子路径"


def test_marks_within_one_side_are_distinct() -> None:
    """同一侧不许两张标共用一张图 / 一个名字（撞标等于没换）。"""
    for kind in brand_marks.KINDS:
        table = brand_marks.marks_for(kind)
        arts = [m["art"] for m in table.values()]
        labels = [m["label"] for m in table.values()]
        assert len(set(arts)) == len(arts), f"{kind} 侧有两张同图"
        assert len(set(labels)) == len(labels), f"{kind} 侧有两个同名"


# ───────────────────────── 5. 注入：只带本次盘面出现过的 brand_id ─────────────────────────
def test_injection_only_carries_present_brand_ids() -> None:
    census = {"sessions": {"total": 2}, "tokens": {"total": 10},
              "agents": [_row("dsh", "DSH"), _row("claude_code", "Claude Code")],
              "models": [_row("anthropic", "Claude Opus 5.5")]}
    brands = _brands(census)
    assert set(brands["agent"]) == {"dsh", "claude_code"}
    assert set(brands["model"]) == {"anthropic"}
    # 没出现的绝不许出现（33 个全塞就是之前那种「库乱塞」）。
    assert "cursor" not in brands["agent"] and "openai" not in brands["model"]
    assert len(brands["agent"]) + len(brands["model"]) < len(brand_marks.BRAND_MARKS)
    # 注入的标就是库里的标（同一份 art / 颜色 / label / light）。
    assert brands["agent"]["dsh"] == brand_marks.mark_for("agent", "dsh")
    assert brands["model"]["anthropic"] == brand_marks.mark_for("model", "anthropic")


def test_injection_sides_are_independent() -> None:
    """同一份盘面里 agent / model 各查各的表：agent 侧的键只在 agent 侧，模型侧同理。"""
    census = {"sessions": {"total": 2}, "tokens": {"total": 10},
              "agents": [_row("claude_code", "Claude Code"), _row("openai", "OpenAI")],
              "models": [_row("anthropic", "Claude Opus 5.5"), _row("openai", "GPT-6.1")]}
    brands = _brands(census)
    # 'openai' 只可能来自模型侧；agent 侧那一行（闭集认不出）只补一枚 unknown。
    assert "openai" not in brands["agent"] and "unknown" in brands["agent"]
    assert "claude_code" not in brands["model"]
    assert brands["model"]["openai"]["art"] == brand_marks.mark_for("model", "openai")["art"]
    assert brands["agent"]["claude_code"]["art"] == brand_marks.mark_for("agent", "claude_code")["art"]
    assert brands["agent"]["claude_code"]["art"] != brands["model"]["anthropic"]["art"]


def test_injection_keeps_unknown_row_on_neutral_mark() -> None:
    census = {"sessions": {"total": 1}, "tokens": {"total": 10},
              "agents": [{"id": "mystery-harness", "name": "Mystery", "brand_id": "unknown",
                          "tokens": 10, "sessions": 1}],
              "models": []}
    brands = _brands(census)
    assert set(brands["agent"]) == {"unknown"}
    assert brands["agent"]["unknown"]["art"] == brand_marks.mark_for("agent", "unknown")["art"]
    assert brands["model"] == {}


def test_injection_skips_ids_outside_closed_set() -> None:
    """闭集认不出、被 `_brand_rows` 回落成行 id 的键不按那个键注入，只补一枚 `unknown` 中性标。"""
    census = {"sessions": {"total": 1}, "tokens": {"total": 10},
              "agents": [{"id": "legacy-lab", "name": "Legacy Lab", "brand_id": "legacy-lab",
                          "tokens": 10, "sessions": 1}],
              "models": []}
    brands = _brands(census)
    assert set(brands["agent"]) == {"unknown"}
    assert brands["agent"]["unknown"]["label"] == "Unknown"
    assert brands["agent"]["unknown"]["art"] == brand_marks.mark_for("agent", "unknown")["art"]


def test_empty_panel_injects_no_marks() -> None:
    """空盘：两侧都不注入（模板的空盘引导用自家字标画，不靠查表，也就没有字母兜底）。"""
    brands = _brands({})
    assert brands == {"agent": {}, "model": {}}


# ───────────────────────── 6. 真实盘面：注入集合精确 ─────────────────────────
@pytest.fixture(scope="module")
def real_census() -> dict:
    return json.loads(REAL_CENSUS.read_text(encoding="utf-8"))


def _exact_set(rows: list[dict], kind: str) -> set[str]:
    """一份榜单**应该**注入的键集合：闭集认得的 brand_id + （有认不出的行时）一枚 unknown。"""
    resolve = pricing.agent_brand_id if kind == "agent" else pricing.model_brand_id
    patched = render._brand_rows(rows, resolve)  # 渲染层现算 brand_id 的那一步（与 _census 同一条路径）
    known = {row["brand_id"] for row in patched if brand_marks.has_mark(kind, row["brand_id"])}
    unrouted = any(not brand_marks.has_mark(kind, row["brand_id"]) for row in patched)
    return known | ({pricing.BRAND_UNKNOWN} if unrouted else set())


def test_real_panel_injects_exactly_the_brands_it_uses(real_census: dict) -> None:
    """真实盘面：注入的 = 盘面上真的出现过的那几个 brand_id，不多一个也不少一个。"""
    payload = _payload(real_census)
    brands = payload["census"]["brands"]
    agents, models = payload["census"]["agents"], payload["census"]["models"]
    assert set(brands["agent"]) == _exact_set(agents, "agent") == {row["brand_id"] for row in agents}
    assert set(brands["model"]) == _exact_set(models, "model") == {row["brand_id"] for row in models}
    # 盘面本身要有料：12 个 Agent、3 个模型族（多一点少一点都说明夹具被换掉了）。
    assert set(brands["agent"]) == {
        "dsh", "codex", "claude_code", "pi", "antigravity", "devin",
        "opencode", "qoder", "cursor", "grok", "gemini_cli", "hermes",
    }
    assert set(brands["model"]) == {"deepseek", "anthropic", "openai"}
    assert "unknown" not in brands["agent"] and "unknown" not in brands["model"]
    assert {"cursor"} <= set(brands["agent"]) and {"openai"} == set(brands["model"]) & {"openai"}
    # 注入的每一枚都得是库里的那一枚，且两侧不相交。
    for kind in ("agent", "model"):
        for brand_id, mark in brands[kind].items():
            assert mark == brand_marks.mark_for(kind, brand_id)
    assert set(brands["agent"]) & set(brands["model"]) == set()
    assert len(brands["agent"]) + len(brands["model"]) < len(brand_marks.BRAND_MARKS)


# ───────────────────────── 7. 真实盘面：0 字母兜底 ─────────────────────────
def test_real_panel_zero_letter_fallback(real_census: dict) -> None:
    """真实盘面端到端：每个上榜条目都在**第一步**精确命中注入表 → 字母兜底 0 命中。

    `iconOf()` 里字母图只由 `hit.art || c03LetterArt(item)` 产出；`hit.art` 在面板上恒为真
    （下表对每个上榜条目逐个验证），所以那条分支根本不会被求值。
    """
    payload = _payload(real_census)
    brands = payload["census"]["brands"]
    misses = []
    checked = {"agent": 0, "model": 0}
    for kind, key in (("agent", "agents"), ("model", "models")):
        table = brands[kind]
        for row in _ranked(payload["census"][key]):
            brand_id = str(row.get("brand_id") or "").strip()
            hit = table.get(brand_id)  # 第 1 步：精确 brand_id
            if not brand_id or not hit or not hit.get("art"):
                misses.append((kind, row.get("name"), brand_id))
            else:
                checked[kind] += 1
    assert misses == [], f"落到字母兜底的条目：{misses}"
    # 两列都真的走过一遍（别用空榜把这条测试混过去）。
    assert checked["agent"] == 5 and checked["model"] == 5


def test_rendered_html_letter_fallback_is_statically_unreachable(real_census: dict) -> None:
    """产物 HTML 里字母兜底不可达的静态证据：唯一调用点 + payload 覆盖全部上榜 brand_id。"""
    html = render.render_html(real_census, {}, lang="zh", theme="auto")
    # 全模板只有一处产字母图：`hit.art || c03LetterArt(item)`（定义处 + 这一处 = 2 次出现）。
    assert html.count("c03LetterArt(") == 2
    assert "hit.art || c03LetterArt(item)" in html
    assert "LETTER_FALLBACK" in html, "字母兜底的唯一调用点丢了标记注释，后面没人能静态定位它"
    # payload 驱动：产物里每一个上榜 brand_id 都能在注入表里查到带 art 的标。
    body = re.search(
        r'<script\b[^>]*\bid="' + re.escape(render.DATA_ID) + r'"[^>]*>(?P<body>.*?)</script>',
        html, re.S,
    ).group("body")
    payload = json.loads(body)
    table = payload["census"]["brands"]
    for kind, key in (("agent", "agents"), ("model", "models")):
        for row in _ranked(payload["census"][key]):
            assert table[kind][row["brand_id"]]["art"].strip(), (kind, row["brand_id"])


# ───────────────────────── 8. 模板静态断言 ─────────────────────────
def test_template_has_no_hardcoded_glyph_tables() -> None:
    """写死在模板里的三张图形表（含注释里提名字）一个不剩；旧路由常量名也一个不剩。"""
    for dead in ("AGENT_GLYPHS_A", "AGENT_GLYPHS_B", "MODEL_GLYPHS"):
        assert dead not in TEMPLATE, f"模板里还留着写死的图形表：{dead}"
    for dead in ("AGENT_ROUTES", "MODEL_ROUTES"):
        # 只许以 LEGACY_ 前缀出现（`\\b` 卡住前缀，别把 LEGACY_AGENT_ROUTES 算成命中）。
        assert re.search(r"(?<!LEGACY_)\b" + dead + r"\b", TEMPLATE) is None, f"旧常量名还在：{dead}"
    for dead_fn in ("brandIcon", "brandColor", "c03Norm", "c03Resolve"):
        assert dead_fn not in TEMPLATE, f"死函数还在：{dead_fn}"


def test_template_reads_injected_brand_table(real_census: dict) -> None:
    """模板确实在读注入表：`CEN.brands` → `BRAND_TABLE` → 分侧 `brandSide(kind)`。"""
    assert "CEN.brands" in TEMPLATE, "模板没读注入的 brands 键"
    assert "var BRAND_TABLE" in TEMPLATE
    assert "function brandSide(kind)" in TEMPLATE
    html = render.render_html(real_census, {}, lang="zh", theme="auto")
    payload = json.loads(re.search(
        r'<script\b[^>]*\bid="' + re.escape(render.DATA_ID) + r'"[^>]*>(?P<body>.*?)</script>',
        html, re.S,
    ).group("body"))
    brands = payload["census"]["brands"]
    assert brands["agent"], "注入块里没有 agent 标"
    assert brands["agent"]["dsh"]["art"] == brand_marks.mark_for("agent", "dsh")["art"]
    assert brands["agent"]["dsh"]["light"] is False
    assert brands["agent"]["antigravity"]["color"] == "#F3F4F6"
    assert brands["model"]["anthropic"]["art"] == brand_marks.mark_for("model", "anthropic")["art"]
    assert brands["model"]["anthropic"]["art"] != brands["agent"]["claude_code"]["art"]


def test_template_match_order_is_exact_then_legacy_then_letter() -> None:
    """匹配顺序写死在源码里且不许换：精确 brand_id → 旧正则 → `unknown` → 字母兜底。"""
    resolve = _section("function brandResolve(kind, item)", "// 字母兜底：")
    order = [
        resolve.index("brandExact(table, item)"),
        resolve.index("LEGACY_MODEL_ROUTES : LEGACY_AGENT_ROUTES, c03Probe(item)"),
        resolve.index("table.unknown && table.unknown.art"),
    ]
    assert order == sorted(order), "查表顺序被打乱了（精确 → 旧正则 → unknown）"
    assert TEMPLATE.index("hit.art || c03LetterArt(item)") > TEMPLATE.index("function brandResolve(")
    # 第 1 步只认 brand_id：不许在 brandExact 里偷看 name / id（那是第 2 步的活）。
    exact = _section("function brandExact(table, item)", "function c03Route(")
    for leak in ("item.name", "item.id", "item.model", "c03Norm"):
        assert leak not in exact, f"brandExact 里混进了名字匹配：{leak}"
    assert "item.brand_id" in exact
    # 旧正则表必须自带「只为老产物兼容 / 新产物 100% 走精确查表」的交待。
    assert "只为老产物兼容" in TEMPLATE
    assert "新产物 100% 走精确查表" in TEMPLATE


def test_template_entries_never_cross() -> None:
    """两个入口各查各的表，不许互相转调；图标底板也按侧区分圆形 / 方块。"""
    assert "function agentIcon(item, x, y, size, round) { return iconOf('agent'" in TEMPLATE
    assert "function modelIcon(item, x, y, size, round) { return iconOf('model'" in TEMPLATE
    assert "typeof agentIcon === 'function'" not in TEMPLATE, "入口上还留着防御性的死分支"
    assert "typeof modelIcon === 'function'" not in TEMPLATE
    # 分侧只经 brandSide(kind) 一处；没有任何地方直接写死读某一侧。
    resolve = _section("function brandResolve(kind, item)", "// 字母兜底：")
    assert "brandSide(kind)" in resolve
    assert "BRAND_TABLE.agent" not in TEMPLATE and "BRAND_TABLE.model" not in TEMPLATE
    # Agent 列表格 / 模型列表格各自只接自己的入口。
    assert "round ? modelMark(item" in TEMPLATE
    assert ": agentMark(item" in TEMPLATE


def test_template_empty_guide_uses_wordmark_not_brand_lookup() -> None:
    """空盘引导画自家字标（currentColor 同心圆），不查 brand 表、也就不可能落成字母。"""
    assert "brandIcon(" not in TEMPLATE
    guide = _section("const wordmark =", "const empty = html(")
    assert "currentColor" in guide
    assert "BRAND_TABLE" not in guide and "agentIcon" not in guide and "modelIcon" not in guide


def test_legacy_wake_routes() -> None:
    cases = {
        "workbuddy": "workbuddy", "Work Buddy": "workbuddy", "grok_bot": "grok_bot",
        "Grok Bot": "grok_bot", "grok-bot": "grok_bot", "Grok Build": "grok",
        "omp": "omp", "ompi": "omp", "Oh My Pi": "omp", "oh-my-pi": "omp", "Pi": "pi",
        "ZCode": "zcode", "craft_agents": "craft_agents", "Craft Agents": "craft_agents",
        "craft": "craft_agents", "kilo": "kilo", "Kilo Code": "kilo", "mimo_code": "mimo_code",
        "MiMo Code": "mimo_code", "mimo": "mimo_code", "compiler": "", "kilogram": "",
    }
    routes = TEMPLATE[TEMPLATE.index("var LEGACY_AGENT_ROUTES"):TEMPLATE.index("var LEGACY_MODEL_ROUTES")]
    route = TEMPLATE[TEMPLATE.index("function c03Route"):TEMPLATE.index("function brandResolve")]
    script = f"""
        const text = String;
        {routes}
        {route}
        const result = {json.dumps(list(cases))}.map(name => c03Route(LEGACY_AGENT_ROUTES, name));
        console.log(JSON.stringify(result));
    """
    assert json.loads(subprocess.check_output(["node", "-e", script])) == list(cases.values())
