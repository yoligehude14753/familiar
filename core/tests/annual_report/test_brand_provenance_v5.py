# v5/v6 出处与体积自检：41 枚真标的 source / license 必须逐条落地，4 枚自绘必须显式标 self-drawn，
# 单条 art ≤ 4 KB、全表 ≤ 48 KiB（产物是自包含 HTML，图标表不许把它撑爆）。
#
# 这些断言守的是「审计能过」这件事本身：
#   * 真标要能追到具体 URL（哪个仓库 / 哪个版本的哪个文件），许可字段要写清 MIT / CC0 / proprietary；
#   * 自绘的必须自己认领（`source="self-drawn"`），不许混在真标里冒充；
#   * 出处字段留在库里、但不进产物（`mark_for()` 只回渲染字段）——两条都要成立。
from __future__ import annotations

import re

import pytest

from pam.annual_report import brand_marks

# 明确自绘的四条：自家产品、无公开标、两侧的中性兜底。
SELF_DRAWN = {
    "agent:familiar",   # 自家产品：同心圆字标
    "agent:muse",       # 无公开标（/tmp/l2/NO_LOGO.md）
    "agent:unknown",    # 中性兜底
    "model:unknown",    # 中性兜底
}

# 借母标的记录：真标就是母公司的标，不许为了「区分」去画角标，只在 note 里说清楚。
BORROWED = {
    "agent:dsh": "DeepSeek",
}

SINGLE_ART_LIMIT = 4 * 1024        # 单条 art 上限
TOTAL_ART_LIMIT = 48 * 1024        # 全表 art 合计上限

PACKAGE_SOURCES = {
    "agent:workbuddy": "WorkBuddy.app v5.13.2 (com.tencent.workbuddy.mac) app.asar!/renderer/assets/workbuddy-app-icon-BRLoOH8-.svg，经官方 icon.png 配准规范化，Wake v0.10.2 资产交叉核对",
    "agent:omp": "Wake.app v0.10.2 brands/omp.png（矩形实测，另参 https://omp.sh/favicon.svg）",
    "agent:zcode": "Wake.app v0.10.2 brands/zcode.png（Z.ai 官方 ZCode 图标轮廓描摹）",
}
HTTP_RE = re.compile(r"^https?://[^\s]+$")
HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
NEARWHITE = frozenset({"#FFFFFF", "#FAFAFA", "#F8F8F8", "#F5F5F5", "#F2F2F2", "#FEFEFE"})
PAINT_RE = re.compile(r'\s(?:fill|stroke)="([^"]*)"')


def _all_marks() -> list[tuple[str, dict]]:
    return sorted(brand_marks.BRAND_MARKS.items())


# ───────────────────────── 1. 出处：每一枚都能追到 URL 或许可 ─────────────────────────
def test_every_mark_carries_source_and_license() -> None:
    """45 条一条不漏：`source` / `license` 都非空，且自绘与非自绘分开认领。"""
    assert len(brand_marks.BRAND_MARKS) == 45
    for key, mark in _all_marks():
        source = str(mark.get("source") or "").strip()
        license_ = str(mark.get("license") or "").strip()
        assert source, f"{key} 缺 source（审计追不到出处）"
        assert license_, f"{key} 缺 license（致谢与再分发条件没写）"
        if key in SELF_DRAWN:
            assert source == "self-drawn", f"{key} 是自绘，source 必须显式写 self-drawn（实际 {source}）"
        elif key in PACKAGE_SOURCES:
            assert source == PACKAGE_SOURCES[key]
        else:
            assert HTTP_RE.match(source), f"{key} 的 source 不是 http(s) URL：{source!r}"
            assert source != "self-drawn"


def test_self_drawn_set_is_exactly_the_four() -> None:
    """自绘的**只能**是那四条：多一条就是「自己画几何顶了真标」，少一条就是真标混进了自绘。"""
    drawn = {key for key, mark in _all_marks() if mark.get("source") == "self-drawn"}
    assert drawn == SELF_DRAWN
    assert len(brand_marks.BRAND_MARKS) - len(drawn) == 41, "真标数量必须是 41（14 模型 + 27 Agent）"


def test_license_matches_its_upstream_family() -> None:
    """许可字段与来源同源：lobe-icons 的写 MIT、simple-icons 的写 CC0、厂商直取的写 proprietary。"""
    families = {"lobe": 0, "simple": 0, "official": 0}
    for key, mark in _all_marks():
        source, license_ = mark["source"], mark["license"]
        if key in SELF_DRAWN:
            assert "self-drawn" in license_, f"{key} 的自绘许可字段没写 self-drawn：{license_!r}"
            continue
        if "lobehub/icons" in source:
            families["lobe"] += 1
            assert license_.startswith("MIT (lobe-icons)"), f"{key} 是 lobe-icons，许可写成 {license_!r}"
        elif "simpleicons" in source:
            families["simple"] += 1
            assert license_.startswith("CC0"), f"{key} 是 simple-icons，许可写成 {license_!r}"
        else:
            families["official"] += 1
            assert license_.startswith("proprietary"), f"{key} 是厂商官方素材，许可写成 {license_!r}"
    assert families == {"lobe": 30, "simple": 0, "official": 11}
    assert "codex.svg" in brand_marks.BRAND_MARKS["agent:codex"]["source"]


def test_header_lists_every_source_url() -> None:
    """文件头的「许可与来源」要逐一列出 URL 或应用包路径（致谢与合规检查只读文件头）。"""
    header = brand_marks.__doc__ or ""
    assert "lobe-icons" in header and "proprietary" in header and "self-drawn" in header
    missing = [key for key, mark in _all_marks()
               if key not in SELF_DRAWN and mark["source"] not in header]
    assert missing == [], f"文件头没列出这些出处：{missing}"


def test_borrowed_parent_marks_say_so() -> None:
    """借母标的记录（DSH）在 note 里写明「借母标」，别让审计以为是错标。"""
    for key, parent in BORROWED.items():
        note = brand_marks.BRAND_MARKS[key].get("note", "")
        assert "借母标" in note, f"{key} 用 {parent} 母标，note 里必须写「借母标」"
        assert parent in note, f"{key} 的 note 要点名母标是 {parent}"


def test_simplified_marks_record_what_was_done() -> None:
    """做过保形简化的标要在 note 里留底（改了什么、原图多大），否则下次没人敢再动。"""
    for key in ("agent:qoder", "agent:hermes", "agent:droid", "model:zhipu"):
        note = brand_marks.BRAND_MARKS[key].get("note", "")
        assert note, f"{key} 简化过却没留 note"
        assert re.search(r"\d{3,}", note), f"{key} 的 note 里没有字节/顶点数：{note!r}"
    assert "剪影版" in brand_marks.BRAND_MARKS["agent:hermes"]["note"], "hermes 是剪影版，note 要写明"


# ───────────────────────── 2. 体积预算 ─────────────────────────
def test_single_art_within_budget() -> None:
    """单条 art ≤ 4 KB。"""
    over = [(key, len(mark["art"].encode())) for key, mark in _all_marks() if len(mark["art"].encode()) > SINGLE_ART_LIMIT]
    assert over == [], f"这些标单条超 4 KB：{over}"


def test_total_art_within_budget() -> None:
    """全表 45 条 art 合计 ≤ 48 KiB（产物是自包含 HTML，注入的是其中出现的那几条）。"""
    total = sum(len(mark["art"].encode()) for _, mark in _all_marks())
    assert f"实际 {total} B" in brand_marks.__doc__
    assert total <= TOTAL_ART_LIMIT, f"图标表合计 {total} B，超 48 KiB 预算"
    # 还要留出余量：贴着上限说明下一条真标进来就会破线。
    assert total < TOTAL_ART_LIMIT - 1024, f"合计 {total} B，离 48 KiB 只剩不到 1 KB 余量"


def test_traced_marks_were_actually_simplified() -> None:
    """两条扫描轮廓（qoder / hermes）必须真的压下来：原图 31.9 KB / 50.5 KB，库里不许再是那个量级。"""
    for key, raw in (("agent:qoder", 31870), ("agent:hermes", 50575)):
        now = len(brand_marks.BRAND_MARKS[key]["art"])
        assert now <= SINGLE_ART_LIMIT, f"{key} 还有 {now} B"
        assert now < raw / 8, f"{key} 只压到 {now} B（原图 {raw} B），不算简化过"


# ───────────────────────── 3. 底板：白标配深底，彩标配浅底 ─────────────────────────
def test_plate_fields_are_consistent() -> None:
    """`plate` ∈ {dark, light}；`light` 是它的旧镜像；`color` 是底板色（#RRGGBB）。"""
    for key, mark in _all_marks():
        assert mark["plate"] in ("dark", "light"), f"{key} 的 plate 值不合法：{mark['plate']!r}"
        assert mark["light"] is (mark["plate"] == "light"), f"{key} 的 light 与 plate 不一致"
        assert HEX_RE.match(mark["color"]), f"{key} 的 color 不是 #RRGGBB：{mark['color']!r}"


def test_white_marks_sit_on_dark_plates() -> None:
    """art 的墨色全是近白 → 底板必须是深色（白标压白底等于没画）。"""
    for key, mark in _all_marks():
        paints = {c.upper() for c in PAINT_RE.findall(mark["art"]) if c not in ("none",)}
        if not paints:
            continue
        if paints <= NEARWHITE:
            assert mark["plate"] == "dark", f"{key} 是白标，底板却是 {mark['plate']}"
            assert mark["color"].upper() not in NEARWHITE, f"{key} 是白标，底板色也是白的"


def test_neutral_marks_stay_neutral() -> None:
    """两侧的 unknown 中性标不许借任何品牌色，且底板明暗一致。"""
    for key in ("agent:unknown", "model:unknown"):
        mark = brand_marks.BRAND_MARKS[key]
        assert mark["color"] == brand_marks.NEUTRAL
        assert mark["plate"] == "dark"
        assert mark["art"] == brand_marks.BRAND_MARKS["agent:unknown"]["art"]


# ───────────────────────── 4. 出处不进产物，但留在库里 ─────────────────────────
def test_mark_for_projects_only_render_fields() -> None:
    """`mark_for()` 只回渲染要用的字段：出处/致谢字段留在库里，别塞进 HTML（45 条能白扔 3 KB）。"""
    for kind in brand_marks.KINDS:
        for brand_id in sorted(brand_marks.marks_for(kind)):
            mark = brand_marks.mark_for(kind, brand_id)
            assert set(mark) == set(brand_marks.RENDER_KEYS)
            full = brand_marks.BRAND_MARKS[f"{kind}:{brand_id}"]
            for field in brand_marks.RENDER_KEYS:
                assert mark[field] == full[field], f"{kind}:{brand_id} 的 {field} 投影丢了"


@pytest.mark.parametrize("kind", ["agent", "model"])
def test_full_records_keep_provenance(kind: str) -> None:
    """整库快照（审计用）必须带出处：source/license/note 一个不少。"""
    sheet = brand_marks.mark_sheet()[kind]
    assert sheet
    for brand_id, mark in sheet.items():
        assert mark["source"] and mark["license"], f"{kind}:{brand_id} 的快照丢了出处"
        assert "note" in mark
