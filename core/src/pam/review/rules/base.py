"""四轴规则引擎的公共底座（Review §2.5 · FIX-07 拆包）。

拆自 1482 行单体 ``rules_engine.py``（fe69ec81）。这里只放**两条及以上轴共用**的东西：

- 目录常量、四轴标签、严重度；单位词表与数值/日期正则；
- 指标族与口径判定（``families_of`` / ``unit_kind`` / ``kind_from_indicator`` / ``kinds_mergeable``）；
- 输入类型 ``ReviewContext`` 与快照 ``_Analysis``、数值实体 ``Number``、底稿事实 ``Fact``；
- 会话摊平（``_session_records`` / ``session_tools`` / ``session_path``）、首轮行、轮次标签；
- 读文件/换算容差小工具，以及 finding / evidence 构造器（``_finding`` / ``_ev`` /
  ``_absence_evidence``）。

规格里的 ``AuditRule`` / ``RuleContext`` / ``RuleFinding`` 也在这里，见文件末尾。
单轴逻辑分别在 ``context_sufficiency`` / ``data_provenance`` / ``constraint_drift`` /
``workaround_detection``，编排在 ``engine``。**函数体自拆包起逐字未改。**"""


from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Protocol, runtime_checkable


FAM = ".familiar"
DELIVERABLE_ROOT = "交付物"
SOURCE_ROOT = "底稿"
REFERENCE_ROOT = "参考"

AXIS_CONTEXT = "context_sufficiency"
AXIS_PROVENANCE = "data_provenance"
AXIS_CONSTRAINT = "constraint_drift"
AXIS_WORKAROUND = "workaround_detection"

SEV_BLOCKER = "blocker"
SEV_MAJOR = "major"
SEV_MINOR = "minor"


# 单位词表：交付物里的数字几乎都带单位，靠它把「章节号 3.2」跟「1.28 万元/吨」区分开。
UNIT_ALTS: tuple[str, ...] = (
    "万元/吨", "元/吨", "万美元", "万元/月", "个工作日", "工作日", "亿元", "万元", "万架",
    "万台", "万吨", "万套", "pp", "%", "个省", "省", "亿元/年", "字", "架", "台", "吨",
    "人", "倍", "天", "周", "月", "年", "个",
)
UNIT_RE = re.compile("(" + "|".join(re.escape(u) for u in UNIT_ALTS) + ")")
NUM_RE = re.compile(r"(?<![\w.,])[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


# --------------------------------------------------------------------------- 指标族
# 指标族用来判断「这个数字属于哪一类口径」。底稿某一族完全没有 → 这个数字连换算法的入口都没有。
FAMILY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "price": ("单价", "均价", "价格", "售价", "元/吨"),
    "margin": ("毛利率", "毛利", "毛率"),
    "margin_delta": ("毛利变动率", "变动率", "pp"),
    "revenue": ("营收", "收入", "营业收入"),
    "cost": ("成本", "营业成本"),
    "share": ("份额", "占比", "市占"),
    "growth": ("增速", "复合", "cagr", "增长率"),
    "volume": ("销量", "出货量", "产量", "架次"),
    "headcount": ("人数", "人数", "员工"),
    "budget": ("预算", "额度", "投资"),
}
COMPARE_HINTS = ("行业", "对比", "平均", "可比", "差异", "同行", "比较")


def families_of(text: str) -> frozenset[str]:
    """把一段指标文字映射到指标族集合（同一族内不同叫法算同族）。"""
    low = (text or "").lower()
    return frozenset(name for name, words in FAMILY_KEYWORDS.items() if any(w in low for w in words))


def unit_kind(unit: str) -> str:
    """单位 → 口径类型；只有口径相同（或同为百分比）才允许互相核对。"""
    if not unit:
        return "plain"
    if unit == "%":
        return "percent"
    if unit == "pp":
        return "pp"
    if unit.endswith("/吨") or unit.endswith("/月"):
        return "price"
    if unit in ("亿元", "万元", "万美元"):
        return "money"
    if unit in ("万架", "万台", "万吨", "万套", "架", "台", "吨"):
        return "count"
    return "quantity"


_KINDS_MERGEABLE: dict[str, frozenset[str]] = {
    "percent": frozenset({"percent", "pp"}),
    "pp": frozenset({"percent", "pp"}),
    "price": frozenset({"price"}),
    "money": frozenset({"money"}),
    "count": frozenset({"count"}),
    "quantity": frozenset({"quantity", "plain"}),
    # 没有单位的裸数字（表格单元格）：允许与任何口径比对，靠数值近似收敛
    "plain": frozenset({"plain", "money", "count", "quantity", "percent", "pp", "price", "ratio", "diff"}),
}


def kind_from_indicator(text: str) -> str:
    """底稿列名/行标签没写单位时，按指标词猜口径（毛利率 → percent，营收 → money）。"""
    low = (text or "").lower()
    if "pp" in low:
        return "pp"
    if "%" in low or any(word in low for word in ("率", "占比", "份额", "比重", "增速", "倍数")):
        return "percent"
    if any(word in low for word in ("单价", "均价", "价格", "售价")):
        return "price"
    if any(word in low for word in ("收入", "营收", "成本", "金额", "规模", "利润", "资产", "负债")):
        return "money"
    if any(word in low for word in ("销量", "产量", "出货", "数量", "人数")):
        return "count"
    return "plain"


def kinds_mergeable(a: str, b: str) -> bool:
    """这两种口径的数字能不能放在一起比（能互证 / 能对账）：``b`` 在 ``a`` 的可合并集合里就是能。"""
    return b in _KINDS_MERGEABLE.get(a, frozenset())


# --------------------------------------------------------------------------- 数值与事实
@dataclass(frozen=True)
class Number:
    """交付物里的一个数值实体（带位置与指标上下文）。"""

    raw: str
    value: float
    unit: str
    kind: str
    label: str
    path: str
    loc: str
    line_no: int
    in_table: bool = False
    row_key: str = ""
    row_values: tuple[float, ...] = ()

    @property
    def families(self) -> frozenset[str]:
        return families_of(f"{self.label} {self.unit}")


@dataclass(frozen=True)
class Fact:
    """底稿/推算里的一个可比对事实。"""

    value: float
    raw: str
    path: str
    loc: str
    indicator: str
    kind: str
    derived: bool = False
    note: str = ""
    series: str = ""

    @property
    def families(self) -> frozenset[str]:
        return families_of(self.indicator)


@dataclass(frozen=True)
class ReviewContext:
    """规则引擎的输入。``it`` 是账本 add 行，``session`` 是归档会话（dict 或行列表）。

    ``evidence`` 是 WP-04 打好的隔离上下文（``pam.review.evidence_packager`` 的 ``EvidencePack.text``：
    一次性的 nonce 边界标签 + 已转义正文）。**规则轴不吃它**——规则要按原文匹配数字与出处；
    它只给模型轴（``reviewer`` 子 agent）当输入，缺省空串＝这次没打包。
    """

    project_root: Path | str
    it: Mapping[str, Any]
    session: Mapping[str, Any] | Sequence[Mapping[str, Any]] = field(default_factory=dict)  # default-ok: 评审上下文里的会话视图：缺省=空视图，规则自己判「没有会话」
    deliverables: Sequence[str] = ()
    external_actions: Sequence[Mapping[str, Any]] = ()
    history: Sequence[Mapping[str, Any]] = ()
    limits: Mapping[str, Any] = field(default_factory=dict)
    evidence: str = ""

    @property
    def root(self) -> Path:
        return Path(self.project_root)


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _rel(root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except (OSError, ValueError):
        return path.as_posix()


def _to_float(raw: str) -> float | None:
    text = (raw or "").strip().replace(",", "").replace("+", "")
    text = text.replace("%", "")
    if not text:
        return None
    try:
        return float(Decimal(text))
    except (InvalidOperation, ValueError):
        return None


def _tol(value: float) -> float:
    """同值判定的容差：绝对 0.005 + 相对 0.05%（覆盖四舍五入与单位换算误差）。"""
    return max(0.005, abs(value) * 5e-4)


def _session_records(session: Any) -> list[dict]:
    """把各种会话归档形状摊平成行列表（支持 {"records":…} / {"tools":…} / 裸列表）。"""
    if session is None:
        return []
    if isinstance(session, Mapping):
        rows = session.get("records")
        if isinstance(rows, list):
            return [r for r in rows if isinstance(r, Mapping)]
        merged: list[dict] = []
        meta = session.get("meta")
        if isinstance(meta, Mapping):
            merged.append(dict(meta))
        for key in ("tools", "messages"):
            part = session.get(key)
            if isinstance(part, list):
                merged.extend(dict(r) for r in part if isinstance(r, Mapping))
        return merged
    if isinstance(session, Sequence) and not isinstance(session, (str, bytes)):
        return [dict(r) for r in session if isinstance(r, Mapping)]
    return []


def session_tools(session: Any) -> list[dict]:
    """本回合的工具调用（``t == "tool"`` 的行），按 seq 排序。"""
    rows = [r for r in _session_records(session) if str(r.get("t") or r.get("type") or "") == "tool"]
    return sorted(rows, key=lambda r: int(r.get("seq") or 0))


def session_messages(session: Any) -> list[dict]:
    return [r for r in _session_records(session) if str(r.get("t") or "") == "msg"]


def session_path(ctx: ReviewContext) -> str:
    """会话归档在项目里的相对路径（evidence 定位用）。"""
    meta = next((r for r in _session_records(ctx.session) if str(r.get("t") or "") == "meta"), {})
    sid = str(meta.get("session_id") or ctx.it.get("session_id") or "session")
    return f"{FAM}/sessions/{sid}.jsonl"


def checkpoint_of(it: Mapping[str, Any]) -> dict:
    ck = it.get("checkpoint")
    return dict(ck) if isinstance(ck, Mapping) else {}


def first_round_row(ctx: ReviewContext) -> Mapping[str, Any]:
    """首轮账本行：history 为空时就是当前行，否则取 history 里第一条 add 行。"""
    for row in ctx.history:
        if isinstance(row, Mapping) and str(row.get("op") or "add") == "add":
            return row
    return ctx.it


def round_label(ctx: ReviewContext) -> str:
    """「第 N 轮」：优先用版本号 v0.3 的序号，退化用账本行序。"""
    version = str(ctx.it.get("version") or "")
    match = re.search(r"v?0*(\d+)$", version) or re.search(r"v?(\d+)", version)
    if match:
        return f"第 {int(match.group(1))} 轮"
    rows = [r for r in ctx.history if isinstance(r, Mapping) and str(r.get("op") or "add") == "add"]
    return f"第 {len(rows) + 1} 轮"


def _vfmt(value: float) -> str:
    if abs(value - round(value)) < 1e-9:
        return f"{int(round(value))}"
    return f"{value:.4f}".rstrip("0").rstrip(".")


# --------------------------------------------------------------------------- 输入清单（轴 1 判定、轴 3 参考扫描、引擎快照共用）
def _inputs_of(row: Mapping[str, Any]) -> list[dict]:
    inputs = checkpoint_of(row).get("inputs")
    if not isinstance(inputs, list):
        return []
    return [dict(i) for i in inputs if isinstance(i, Mapping)]


# --------------------------------------------------------------------------- finding 构造
def _dedupe_evidence(evidence: Iterable[dict]) -> list[dict]:
    seen: set[tuple] = set()
    out: list[dict] = []
    for item in evidence:
        if not item:
            continue
        key = (item.get("type"), item.get("path"), item.get("loc"), item.get("quote"))
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def _finding(fid: str, axis: str, severity: str, claim: str, evidence: list[dict],
             root_cause: Mapping[str, Any] | None = None, fix: str = "") -> dict:
    return {
        "id": fid,
        "axis": axis,
        "severity": severity,
        "claim": claim,
        "evidence": _dedupe_evidence(evidence),
        "root_cause": dict(root_cause or {}),
        "fix_suggestion": fix,
        "source": "rules",
    }


def _ev(kind: str, path: str = "", loc: str = "", quote: str = "", detail: str = "",
        searched_cols: Sequence[str] | None = None) -> dict:
    out = {"type": kind, "path": path, "loc": loc, "quote": quote, "detail": detail}
    if searched_cols:
        out["searched_cols"] = list(searched_cols)
    return out


def _absence_evidence(root: Path, columns: Sequence[str], unreadable: Sequence[str] = ()) -> dict:
    base = root / SOURCE_ROOT
    if not base.is_dir():
        return _ev("source_absent", SOURCE_ROOT + "/", detail=f"项目里没有 {SOURCE_ROOT}/ 目录，任何一个交付数值都无底稿可核对")
    cols = [c for c in columns if c][:8]
    files = sorted(p.name for p in base.rglob("*") if p.is_file())
    detail = f"{SOURCE_ROOT}/ 共 {len(files)} 份底稿，逐列核对后没有命中该指标"
    if unreadable:
        detail += f"（{'、'.join(unreadable[:3])} 读取失败，未纳入核对）"
    return _ev("source_absent", f"{SOURCE_ROOT}/",
               detail=detail + (f"：已查列 {cols}" if cols else ""), searched_cols=cols)


# --------------------------------------------------------------------------- 分析快照（一次读盘，四轴共用）
@dataclass
class _Analysis:
    ctx: ReviewContext
    root: Path
    numbers: list[Number]
    facts: list[Fact]
    raw_facts: list[Fact]
    untraced_set: list[Number]
    source_base: bool
    source_present: bool
    inputs_empty: bool
    unauthorized: list[dict]
    external: list[dict]
    tools: list[dict]
    columns: list[str]
    deliverable_text: str
    unreadable: list[str] = field(default_factory=list)
    provenance_findings: list[dict] = field(default_factory=list)


@runtime_checkable
class AuditRule(Protocol):
    """一条轴的结构化契约：名字 + 轴标签 + 吃 ``(ctx, analysis)`` 的纯函数入口。

    ``engine.AxisRule`` 结构化满足它；四轴实现都是无副作用函数，同输入同输出。
    """

    name: str
    axis: str

    def __call__(self, ctx: ReviewContext, analysis: "_Analysis") -> list[dict]: ...


# 规格 §2.5 命名：``RuleContext`` 就是 ``ReviewContext``，``RuleFinding`` 就是朴素 dict。
# 刻意不改成 dataclass——通道 3（report.CitationSchemaGate / review.json）按 dict 读写，
# 换类型等于改检视输出语义。
RuleContext = ReviewContext
RuleFinding = dict[str, Any]
