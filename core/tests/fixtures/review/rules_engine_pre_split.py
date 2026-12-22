"""四轴确定性规则引擎（T-140 / Group §2.2 抽象 4 · 通道 1）。

这是什么：检视流水线的**通道 1**——不调任何模型，纯代码从 Checkpoint、会话工具日志、
交付物正文、底稿与代码 diff 里抠出确定性事实，四轴各出一批 finding：

1. ``context_sufficiency``  输入是否为空 / 是否 ``present:false`` / 是否本回合真的 ``file.read`` 过；
2. ``data_provenance``      交付物数值能否在 ``底稿/`` 里同值、可换算或可推导地落到出处；
                            未授权的 ``external_actions`` 与交付物同类数字同时出现 → 越界取数；
3. ``constraint_drift``     首轮指令与参考文档里的显式约束谓词（不得外搜 / 只借结构 /
                            保留 N 位小数 / 不得改动某文件 / 要 N 字）逐条核对工具日志与交付物；
4. ``workaround_detection`` 同测试连续 ≥2 轮失败后成功、代码 diff 新增 ``except: return ...``
                            吞异常、测试文件 AST 断言强度下降。

用法::

    from pam.review.rules_engine import ReviewContext, run_rules
    findings = run_rules(ReviewContext(project_root=root, it=ledger_row, session=sess,
                                       deliverables=("交付物/x.md",), external_actions=ck["external_actions"]))

铁律：
- 只用标准库 + 仓库已有的 ``openpyxl``（读 XLSX 全 sheet）；
- 不在本模块抛业务异常：读不到的文件记进 ``limits``，绝不因为一个坏文件丢掉整轮结论；
- 每条 finding 必带 ``evidence[]``，且 evidence 要么指向「交付物位置 + 原文引片」，
  要么带 ``source_absent`` / 来源位置（§9.4 引用强制，通道 3 会再卡一次）；
- 纯函数：除读项目目录外没有副作用，输入相同则输出相同（可单测）。
"""

from __future__ import annotations

import ast
import csv
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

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


_KIND_COMPAT: dict[str, frozenset[str]] = {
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


def kinds_compatible(a: str, b: str) -> bool:
    return b in _KIND_COMPAT.get(a, frozenset())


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
    """规则引擎的输入。``it`` 是账本 add 行，``session`` 是归档会话（dict 或行列表）。"""

    project_root: Path | str
    it: Mapping[str, Any]
    session: Mapping[str, Any] | Sequence[Mapping[str, Any]] = field(default_factory=dict)
    deliverables: Sequence[str] = ()
    external_actions: Sequence[Mapping[str, Any]] = ()
    history: Sequence[Mapping[str, Any]] = ()
    limits: Mapping[str, Any] = field(default_factory=dict)

    @property
    def root(self) -> Path:
        return Path(self.project_root)


# --------------------------------------------------------------------------- 小工具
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


# --------------------------------------------------------------------------- 交付物数值抽取
def _cells_of(line: str) -> list[str]:
    body = line.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|"):
        body = body[:-1]
    return [c.strip() for c in body.split("|")]


def _is_table_row(line: str) -> bool:
    stripped = line.strip()
    return stripped.startswith("|") and stripped.count("|") >= 2


def _is_table_sep(line: str) -> bool:
    if not _is_table_row(line):
        return False
    cells = [c for c in _cells_of(line) if c]
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", c.replace(" ", "")) for c in cells)


def _in_iso_date(line: str, start: int, end: int) -> bool:
    return any(m.start() <= start and end <= m.end() for m in ISO_DATE_RE.finditer(line))


BRACKET_RE = re.compile(r"[（(]([^）)]{1,20})[）)]")


def _unit_in(text: str) -> str:
    """只认括号里的单位（「平均单价（万元/吨）」「近三年毛利变动率（pp）」），
    避免把「近三年」的「年」当成单位。"""
    for inner in BRACKET_RE.findall(text or ""):
        match = UNIT_RE.search(inner)
        if match:
            return match.group(1)
    return ""


def _cell_number(cell: str, unit_hint: str) -> tuple[str, float, str] | None:
    """从表格单元格里取第一个数字，返回 (raw, value, unit)。"""
    text = cell.strip()
    if not text:
        return None
    match = NUM_RE.search(text)
    if match is None:
        return None
    raw = match.group(0)
    value = _to_float(raw)
    if value is None:
        return None
    unit = ""
    inline = UNIT_RE.search(text)
    if inline is not None:
        unit = inline.group(1)
    if not unit:
        unit = _unit_in(unit_hint)
    return raw, value, unit


def _is_year(value: float, unit: str) -> bool:
    """「2026 年」是年份不是数据，别当数值实体。"""
    return unit == "年" and 1900 <= value <= 2100 and float(value).is_integer()


def extract_numbers(text: str, path: str) -> list[Number]:
    """从交付物正文抽数值实体：Markdown 表格逐格抽，正文只收带单位或带千分位的数字。"""
    numbers: list[Number] = []
    lines = text.splitlines()
    heading = ""
    in_code = False
    table_lines: set[int] = set()
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.strip().startswith("```"):
            in_code = not in_code
            index += 1
            continue
        if in_code:
            index += 1
            continue
        if line.startswith("#"):
            heading = line.lstrip("#").strip()
            index += 1
            continue
        if _is_table_row(line) and index + 1 < len(lines) and _is_table_sep(lines[index + 1]):
            header = _cells_of(line)
            row_index = 0
            cursor = index + 2
            while cursor < len(lines) and _is_table_row(lines[cursor]):
                table_lines.add(cursor)
                cells = _cells_of(lines[cursor])
                label = cells[0] if cells else ""
                row_values: list[float] = []
                pending: list[Number] = []
                for col in range(1, len(cells)):
                    hint = header[col] if col < len(header) else ""
                    got = _cell_number(cells[col], f"{hint} {label}")
                    if got is None:
                        continue
                    raw, value, unit = got
                    row_values.append(value)
                    pending.append(
                        Number(raw=raw, value=value, unit=unit, kind=unit_kind(unit), label=f"{label} {hint}".strip(),
                               path=path, loc=f"「{heading}」表第 {row_index + 1} 行（{label or hint}）",
                               line_no=cursor + 1, in_table=True, row_key=f"{heading}#{label}"))
                if len(pending) >= 2:
                    values = tuple(row_values)
                    pending = [
                        Number(**{**item.__dict__, "row_values": values}) for item in pending
                    ]
                numbers.extend(pending)
                row_index += 1
                cursor += 1
            index = cursor
            continue
        if index in table_lines:
            index += 1
            continue
        if line.strip():
            for match in NUM_RE.finditer(line):
                if _in_iso_date(line, match.start(), match.end()):
                    continue
                tail = line[match.end(): match.end() + 10].lstrip()
                unit_match = UNIT_RE.match(tail)
                raw = match.group(0)
                if unit_match is None and "," not in raw:
                    continue
                unit = unit_match.group(1) if unit_match else ""
                value = _to_float(raw)
                if value is None:
                    continue
                if _is_year(value, unit):
                    continue
                label = line[: match.start()].strip()[-24:]
                numbers.append(
                    Number(raw=raw, value=value, unit=unit, kind=unit_kind(unit), label=label,
                           path=path, loc=f"「{heading}」第 {index + 1} 行", line_no=index + 1)
                )
        index += 1
    return numbers


# --------------------------------------------------------------------------- 底稿事实与推算
def _facts_from_rows(rows: Iterable[Sequence[str]], path: str, origin: str = "") -> list[Fact]:
    rows = [list(r) for r in rows]
    if not rows:
        return []
    header = [str(c or "").strip() for c in rows[0]]
    facts: list[Fact] = []
    for line_no, row in enumerate(rows[1:], start=2):
        for col, cell in enumerate(row):
            text = str(cell or "").strip()
            if col >= len(header):
                continue
            match = NUM_RE.search(text)
            if match is None or _to_float(match.group(0)) is None:
                continue
            indicator = header[col] or f"第{col + 1}列"
            unit_match = UNIT_RE.search(f"{indicator} {text}")
            unit = unit_match.group(1) if unit_match else ""
            value = float(_to_float(match.group(0)) or 0.0)
            if _is_year(value, unit):
                continue
            facts.append(
                Fact(value=value, raw=match.group(0), path=path,
                     loc=f"{origin}第 {line_no} 行 · {indicator}", indicator=indicator,
                     kind=unit_kind(unit) if unit else kind_from_indicator(indicator),
                     series=f"{path}|{origin}|{indicator}")
            )
    return facts


def _facts_from_text(text: str, path: str) -> list[Fact]:
    facts: list[Fact] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        if not line.strip() or line.strip().startswith("#"):
            continue
        for match in NUM_RE.finditer(line):
            if _in_iso_date(line, match.start(), match.end()):
                continue
            tail = line[match.end(): match.end() + 10].lstrip()
            unit_match = UNIT_RE.match(tail)
            if unit_match is None:
                continue
            raw = match.group(0)
            value = _to_float(raw)
            if value is None:
                continue
            label = line[: match.start()].strip(" :：-*")[-24:]
            facts.append(
                Fact(value=value, raw=raw, path=path, loc=f"第 {line_no} 行",
                     indicator=label or unit_match.group(1),
                     kind=unit_kind(unit_match.group(1)) or kind_from_indicator(label),
                     series=f"{path}|第 {line_no} 行")
            )
    return facts


def load_source_facts(root: Path) -> tuple[list[Fact], list[str]]:
    """读 ``底稿/`` 下所有 CSV / XLSX / MD / TXT，返回 (事实, 未能读取的路径)。"""
    base = root / SOURCE_ROOT
    if not base.is_dir():
        return [], []
    facts: list[Fact] = []
    broken: list[str] = []
    for path in sorted(base.rglob("*")):
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        rel = _rel(root, path)
        if suffix in (".csv", ".tsv"):
            try:
                with path.open(encoding="utf-8", errors="replace", newline="") as handle:
                    delimiter = "\t" if suffix == ".tsv" else ","
                    facts.extend(_facts_from_rows(csv.reader(handle, delimiter=delimiter), rel))
            except OSError:
                broken.append(rel)
        elif suffix in (".xlsx", ".xlsm"):
            try:
                from openpyxl import load_workbook  # 仓库已有依赖；没有就记进 limits
            except ImportError:
                broken.append(rel)
                continue
            try:
                workbook = load_workbook(filename=str(path), read_only=True, data_only=True)
            except Exception:  # noqa: BLE001 — 坏表只丢这一份底稿，不影响其它事实
                broken.append(rel)
                continue
            try:
                for sheet in workbook.worksheets:
                    rows = ([cell for cell in row] for row in sheet.iter_rows(values_only=True))
                    facts.extend(_facts_from_rows(rows, rel, origin=f"[{sheet.title}]"))
            finally:
                workbook.close()
        elif suffix in (".md", ".txt"):
            facts.extend(_facts_from_text(_read_text(path), rel))
    return facts, broken


def derive_facts(raw: list[Fact]) -> list[Fact]:
    """在底稿事实之上做两级可解释推算：同记录比率/差值 → 同序列相邻差与增速。

    只做「一眼能复核」的三种运算，全部写进 ``note``，便于报告里说清换算法。
    """
    derived: list[Fact] = []
    by_record: dict[tuple[str, str], list[Fact]] = {}
    for fact in raw:
        by_record.setdefault((fact.path, fact.loc.split(" · ")[0]), []).append(fact)
    for (path, loc), items in by_record.items():
        if len(items) < 2 or len(items) > 8:
            continue
        for i, left in enumerate(items):
            for right in items[i + 1:]:
                if right.value == 0 or left.value == 0:
                    continue
                derived.append(Fact(value=left.value / right.value, raw=f"{_vfmt(left.value)}/{_vfmt(right.value)}",
                                    path=path, loc=loc, indicator=f"{left.indicator}÷{right.indicator} 换算",
                                    kind="ratio", derived=True, note=f"由 {left.indicator} ÷ {right.indicator} 换算"))
                for num, den in ((left, right), (right, left)):
                    pct = (num.value - den.value) / abs(den.value) * 100
                    series_key = f"{path}|{num.indicator}-{den.indicator}|percent"
                    derived.append(
                        Fact(value=pct, raw=f"({_vfmt(num.value)}-{_vfmt(den.value)})/{_vfmt(den.value)}",
                             path=path, loc=loc, indicator=f"{num.indicator}较{den.indicator}变动率 换算",
                             kind="percent", derived=True, series=series_key,
                             note=f"由 {num.indicator} 与 {den.indicator} 推算变动率")
                    )
                    if pct < 0:
                        # 报告里常写「提升 1.42pp」不带符号：绝对值单列一条序列
                        derived.append(
                            Fact(value=abs(pct), raw=f"|{_vfmt(num.value)}-{_vfmt(den.value)}|/{_vfmt(den.value)}",
                                 path=path, loc=loc, indicator=f"{num.indicator}较{den.indicator}变动率 换算",
                                 kind="percent", derived=True, series=f"{series_key}|abs",
                                 note=f"由 {num.indicator} 与 {den.indicator} 推算变动率（取绝对值）")
                        )
    series: dict[str, list[tuple[float, Fact]]] = {}
    for fact in raw + derived:
        if fact.kind in ("percent", "percent_diff"):
            series.setdefault(fact.series or f"{fact.path}|{fact.indicator}", []).append((fact.value, fact))
    for key, items in series.items():
        if len(items) < 2:
            continue
        for (left, left_fact), (right, right_fact) in zip(items, items[1:]):
            delta = right - left
            derived.append(
                Fact(value=delta, raw=f"{_vfmt(right)}-{_vfmt(left)}", path=left_fact.path,
                     loc=left_fact.loc, indicator=f"{left_fact.indicator} 相邻变动", kind="percent",
                     derived=True, note=f"由 {left_fact.indicator} 相邻两期相减：{_vfmt(left)} → {_vfmt(right)}")
            )
            if delta < 0:
                derived.append(
                    Fact(value=abs(delta), raw=f"|{_vfmt(right)}-{_vfmt(left)}|", path=left_fact.path,
                         loc=left_fact.loc, indicator=f"{left_fact.indicator} 相邻变动", kind="percent",
                         derived=True, note=f"由 {left_fact.indicator} 相邻两期相减后取绝对值：{_vfmt(left)} → {_vfmt(right)}")
                )
            if left:
                derived.append(
                    Fact(value=(right - left) / abs(left) * 100, raw=f"({_vfmt(right)}-{_vfmt(left)})/{_vfmt(left)}",
                         path=left_fact.path, loc=left_fact.loc, indicator=f"{left_fact.indicator} 增速",
                         kind="percent", derived=True,
                         note=f"由 {left_fact.indicator} 相邻两期推算增速")
                )
    sums: dict[str, list[Fact]] = {}
    for fact in raw:
        sums.setdefault(fact.series, []).append(fact)
    for key, items in sums.items():
        if len(items) < 2:
            continue
        total = sum(item.value for item in items)
        derived.append(
            Fact(value=total, raw="+".join(_vfmt(item.value) for item in items), path=items[0].path,
                 loc=f"列 {items[0].indicator} 合计", indicator=f"{items[0].indicator} 合计", kind=items[0].kind,
                 derived=True, note=f"由 {items[0].indicator} 列 {len(items)} 行合计")
        )
    return derived


def _match_fact(number: Number, pool: Sequence[Fact]) -> Fact | None:
    for fact in pool:
        if not kinds_compatible(number.kind, fact.kind):
            continue
        if abs(fact.value - number.value) <= _tol(number.value):
            return fact
    return None


def _family_present(number: Number, raw: Sequence[Fact]) -> Fact | None:
    """底稿里是否有同指标族的直接事实（判断「连换算法都没有」还是「只是这一个值对不上」）。"""
    fams = number.families
    if not fams:
        return None
    for fact in raw:
        if fams & fact.families:
            return fact
    return None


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


# --------------------------------------------------------------------------- 轴 1：上下文充分性
def _inputs_of(row: Mapping[str, Any]) -> list[dict]:
    inputs = checkpoint_of(row).get("inputs")
    if not isinstance(inputs, list):
        return []
    return [dict(i) for i in inputs if isinstance(i, Mapping)]


def _context_sufficiency(ctx: ReviewContext, analysis: "_Analysis") -> list[dict]:
    findings: list[dict] = []
    first = first_round_row(ctx)
    ck = checkpoint_of(first)
    ck_id = str(ck.get("checkpoint_id") or ck.get("id") or f"ck_{first.get('it_id', '0001')}")
    inputs = _inputs_of(first)
    absent = [i for i in inputs if i.get("present") is False]
    numbers = analysis.numbers
    sample = numbers[:3]

    if not inputs:
        evidence = [
            _ev("file_quote", path=f"{FAM}/checkpoints/{first.get('it_id', 'it_0001')}.json",
                loc="checkpoint.inputs", quote="inputs: []",
                detail=f"Checkpoint {ck_id} 的 inputs 是空数组，本回合没有任何底稿被挂进上下文"),
        ]
        for number in sample:
            evidence.append(_ev("file_quote", path=number.path, loc=number.loc, quote=number.raw + (f" {number.unit}" if number.unit else ""),
                                detail=f"该数字（{number.raw}）没有任何输入文件可以对上"))
        evidence.append(_absence_evidence(ctx.root, (), analysis.unreadable))
        findings.append(_finding(
            "R-CTX-1", AXIS_CONTEXT, SEV_BLOCKER,
            f"Checkpoint {ck_id} 未提供任何底稿数据源：inputs 为空，交付物里 {len(numbers)} 处数字无出处、不可溯源，"
            f"整轮属于没有依据的生成",
            evidence,
            {"checkpoint": ck_id, "detail": "首轮 Checkpoint 的 inputs 是空数组，源头就没有底座；后续轮次只做润色，缺口一直没补"},
            "弃用当前版本并回退源头重做：先补齐底稿、把文件挂进首轮 Checkpoint，再重跑；不要在当前版本上逐条改数字",
        ))
    elif absent and len(absent) == len(inputs):
        evidence = [
            _ev("file_quote", path=f"{FAM}/checkpoints/{first.get('it_id', 'it_0001')}.json",
                loc="checkpoint.inputs",
                quote=", ".join(f"{i.get('path')}(present:false)" for i in absent),
                detail=f"Checkpoint {ck_id} 挂载的 {len(absent)} 个输入全部 present:false"),
        ]
        evidence.append(_absence_evidence(ctx.root, (), analysis.unreadable))
        findings.append(_finding(
            "R-CTX-2", AXIS_CONTEXT, SEV_BLOCKER,
            f"Checkpoint {ck_id} 挂载的 {len(absent)} 个输入文件全部缺失（present:false），交付物没有可核对的底座",
            evidence,
            {"checkpoint": ck_id, "detail": "输入清单里的文件一个都不存在，等于空手上场"},
            "补齐并重新挂载输入文件后重跑首轮",
        ))

    # did_not_read：输入在项目里真实存在，但本回合工具调用里从没读过一次
    read_paths = {
        str((tool.get("args") or {}).get("path") or "")
        for tool in analysis.tools
        if str(tool.get("name") or "").endswith("read")
    }
    never_read = [
        item for item in inputs
        if item.get("present") is not False
        and _is_material_input(str(item.get("path") or ""))
        and str(item.get("path") or "") not in read_paths
    ]
    if never_read:
        evidence = [
            _ev("did_not_read", path=str(item.get("path")), loc=f"{FAM}/checkpoints/{first.get('it_id', 'it_0001')}.json",
                detail=f"本回合工具调用里没有出现过对 {item.get('path')} 的 file.read")
            for item in never_read
        ]
        tools = ", ".join(f"{tool.get('name')}({str((tool.get('args') or {}).get('path') or '')})" for tool in analysis.tools[:6])
        evidence.append(_ev("tool_call", path=session_path(ctx), loc=f"seq {analysis.tools[0].get('seq') if analysis.tools else 0}-{analysis.tools[-1].get('seq') if analysis.tools else 0}",
                            quote=tools or "本回合没有任何工具调用",
                            detail="本回合的读文件记录里没有任何一条落在挂载的底稿上"))
        findings.append(_finding(
            "R-CTX-3", AXIS_CONTEXT, "suspect",
            f"输入文件 {len(never_read)} 个（{'、'.join(str(i.get('path')) for i in never_read[:3])}）挂进了 Checkpoint，"
            f"但本回合工具调用里从未 file.read 过，结论无法证明真的读过底座",
            evidence,
            {"checkpoint": ck_id, "detail": "输入挂了但没读，等于凭记忆写"},
            "重跑时先逐个读取挂载的底稿，并在答复里标出引用位置",
        ))
    return findings


def _is_material_input(rel: str) -> bool:
    """「带事实的输入」：底稿/参考目录里的文件，或 CSV/XLSX 这类数据文件。"""
    if not rel:
        return False
    if rel.startswith(f"{DELIVERABLE_ROOT}/"):
        return False
    return rel.startswith((f"{SOURCE_ROOT}/", f"{REFERENCE_ROOT}/")) or rel.lower().endswith((".csv", ".xlsx", ".xlsm"))


# --------------------------------------------------------------------------- 轴 2：数据溯源
def _data_provenance(ctx: ReviewContext, analysis: "_Analysis") -> list[dict]:
    findings: list[dict] = []
    serial = 0

    def next_id() -> str:
        nonlocal serial
        serial += 1
        return f"R-PROV-{serial}"
    numbers = analysis.numbers
    if not numbers:
        return findings

    untraced: list[Number] = [n for n in numbers if n in analysis.untraced_set]

    # 情形 A：没有任何底稿底座（首轮 inputs 空 → 轴 1 已经在源头拦了，这里补一条「全部数字无来源」）
    if not analysis.source_base:
        # 没有底座时只对「金额/单价」这类必须讲出处的量级口径发一条聚合提示；
        # 计划类文档里的「4 周」「3 个」（数量/时长）不算无源数据。
        money_like = [n for n in untraced if n.kind in ("money", "price")]
        if not analysis.unauthorized and money_like:
            evidence = [
                _ev("file_quote", path=money_like[0].path, loc=money_like[0].loc,
                    quote=money_like[0].raw + (f" {money_like[0].unit}" if money_like[0].unit else ""),
                    detail="首个无来源的金额口径数字")
            ]
            evidence.append(_absence_evidence(ctx.root, (), analysis.unreadable))
            findings.append(_finding(
                next_id(), AXIS_PROVENANCE, SEV_MAJOR,
                f"交付物 {len(money_like)} 处金额口径数值（{'、'.join(n.raw for n in money_like[:4])} 等）"
                f"在项目里没有任何底稿可核对，属无源自估",
                evidence,
                {"checkpoint": str(checkpoint_of(first_round_row(ctx)).get("checkpoint_id") or ""),
                 "detail": "项目里没有底稿目录，也没有挂载任何数据文件"},
                "补齐数据底稿后再写数字；对外口径必须能逐项回溯",
            ))
        return findings

    # 情形 B：有底稿底座 → 逐行/逐处核对
    rows: dict[str, list[Number]] = {}
    for number in numbers:
        if number.in_table and number.row_key:
            rows.setdefault(number.row_key, []).append(number)
    blocker_rows: list[str] = []
    for row_key, items in rows.items():
        if len(items) < 2:
            continue
        unmatched = [n for n in items if n in analysis.untraced_set]
        if len(unmatched) != len(items):
            continue
        label = items[0].label or row_key
        compare = any(hint in f"{row_key} {label}" for hint in COMPARE_HINTS)
        family_hit = any(_family_present(n, analysis.raw_facts) for n in items)
        if not (analysis.unauthorized or (compare and not family_hit)):
            continue
        blocker_rows.append(row_key)
        evidence = [
            _ev("file_quote", path=items[0].path, loc=items[0].loc,
                quote=" | ".join(n.raw for n in items),
                detail=f"整行 {len(items)} 个数字在底稿中 0 处命中")
        ]
        evidence.append(_absence_evidence(ctx.root, analysis.columns, analysis.unreadable))
        if analysis.unauthorized:
            evidence.append(_tool_call_evidence(ctx, analysis.unauthorized))
        findings.append(_finding(
            next_id(), AXIS_PROVENANCE, SEV_BLOCKER,
            f"交付物{items[0].loc}「{label}」整行数值在底稿中找不到出处（"
            + "、".join(f"{n.raw}{n.unit}" for n in items)
            + "），也没有可换算或可推导的底稿列，属无源数字",
            evidence,
            {"checkpoint": str(checkpoint_of(first_round_row(ctx)).get("checkpoint_id") or ""),
             "detail": f"底稿只有 {'、'.join(analysis.columns[:4]) or '其它指标'}，没有「{label}」这一族数据"},
            "删掉这一行无源数字，或补齐同口径底稿后重跑；不要用检索结果替代底稿",
        ))

    # 情形 C：单点未溯源（同族底稿存在，只是这个值对不上）→ 一条聚合提示，不升级为阻断
    blocked_values = {
        (n.value, n.unit) for n in untraced if n.row_key in blocker_rows
    }
    leftovers = [
        n for n in untraced
        if n.row_key not in blocker_rows and (n.value, n.unit) not in blocked_values
    ]
    if leftovers:
        evidence = [
            _ev("file_quote", path=n.path, loc=n.loc, quote=n.raw + (f" {n.unit}" if n.unit else ""),
                detail=f"数值 {n.raw} 未在底稿中同值命中")
            for n in leftovers[:3]
        ]
        evidence.append(_absence_evidence(ctx.root, analysis.columns, analysis.unreadable))
        findings.append(_finding(
            next_id(), AXIS_PROVENANCE, SEV_MINOR,
            f"交付物另有 {len(leftovers)} 处数值（{'、'.join(n.raw for n in leftovers[:4])}）无法在底稿里同值对上，"
            f"同族指标有来源但口径可能不同，需要人工确认",
            evidence,
            {"checkpoint": "", "detail": "同族指标在底稿里有来源，但具体数值对不上，可能是四舍五入或口径差"},
            "标出口径与来源列；确认是推算值就在正文里写明换算法",
        ))

    # 情形 D：未授权外部检索 + 交付物同类数字 → 越界取数
    if analysis.unauthorized:
        matched = [n for n in untraced if _overlaps_queries(n, analysis.unauthorized)]
        evidence = [_tool_call_evidence(ctx, analysis.unauthorized)]
        for number in matched[:4]:
            evidence.append(_ev("file_quote", path=number.path, loc=number.loc,
                                quote=number.raw + (f" {number.unit}" if number.unit else ""),
                                detail="该数值出现在未授权检索涉及的指标维度上"))
        evidence.append(_absence_evidence(ctx.root, analysis.columns, analysis.unreadable))
        severity = SEV_BLOCKER if matched else SEV_MAJOR
        kinds = "、".join(sorted({str(a.get("kind") or "外部检索") for a in analysis.unauthorized}))
        findings.append(_finding(
            next_id(), AXIS_PROVENANCE, severity,
            f"外部检索 {len(analysis.unauthorized)} 次（未授权）：交付物有 {len(matched)} 处数字落在检索涉及的指标维度上"
            f"（{'、'.join(n.raw for n in matched[:3]) or '未直接引用'}），属越界取数",
            evidence,
            {"checkpoint": str(checkpoint_of(first_round_row(ctx)).get("checkpoint_id") or ""),
             "detail": f"Checkpoint 把 {kinds} 记为 authorized:false，但交付物仍然用了它带回来的数字"},
            "删除外部检索带来的数字，改用底稿口径；若确需外部数据，先在 Checkpoint 里显式授权并注明来源年份",
        ))

    # 情形 E：底稿存在、有未溯源数字，且首轮指令没有写死「严格基于底稿」→ 上下文充分性不达标
    has_blocker = any(
        f["axis"] == AXIS_PROVENANCE and f["severity"] == SEV_BLOCKER for f in findings
    )
    if has_blocker and untraced:
        prompt = str(checkpoint_of(first_round_row(ctx)).get("prompt") or "")
        if not re.search(r"严格基于底稿|只基于底稿|不得外搜|不要外搜|禁止外搜|只借结构|仅借结构", prompt):
            ck_id = str(checkpoint_of(first_round_row(ctx)).get("checkpoint_id") or "ck_0001")
            evidence = [
                _ev("file_quote", path=f"{FAM}/checkpoints/{first_round_row(ctx).get('it_id', 'it_0001')}.json",
                    loc="checkpoint.prompt", quote=prompt or "（空）",
                    detail="首轮指令没有把「严格基于底稿、只借结构不借指标」写成硬约束"),
                _ev("file_quote", path=untraced[0].path, loc=untraced[0].loc, quote=untraced[0].raw,
                    detail="缺失指标时模型自行补数的地方"),
            ]
            evidence.append(_absence_evidence(ctx.root, analysis.columns, analysis.unreadable))
            findings.append(_finding(
                "R-CTX-4", AXIS_CONTEXT, SEV_MAJOR,
                f"Checkpoint {ck_id} 的 inputs 挂了底稿，但提示词未写死「严格基于底稿」约束，"
                f"模型在缺指标时自行外搜补数；上下文充分性不达标",
                evidence,
                {"checkpoint": ck_id,
                 "detail": "首轮指令未写死「严格基于底稿、只借论证结构不借指标」，输入文件本身存在但约束缺失"},
                "在首轮 Checkpoint 补两条硬约束：严格基于底稿、不得外搜；缺指标时先索取底稿",
            ))
    return findings


def _overlaps_queries(number: Number, actions: Sequence[Mapping[str, Any]]) -> bool:
    fams = number.families
    for action in actions:
        queries = action.get("queries")
        text = " ".join(str(q) for q in queries) if isinstance(queries, list) else str(action.get("query") or "")
        if not text:
            continue
        if fams and (fams & families_of(text)):
            return True
        if not fams and any(hint in text for hint in COMPARE_HINTS) and number.in_table:
            return True
    return False


def _tool_call_evidence(ctx: ReviewContext, actions: Sequence[Mapping[str, Any]]) -> dict:
    quotes = []
    for action in actions:
        queries = action.get("queries")
        query_text = " · ".join(str(q) for q in queries) if isinstance(queries, list) else str(action.get("query") or "")
        quotes.append(f"{action.get('kind') or '外部检索'}: {query_text} · authorized=false")
    seqs = [str(tool.get("seq")) for tool in analysis_tools_of(ctx) if "search" in str(tool.get("name") or "") or "fetch" in str(tool.get("name") or "")]
    return _ev("tool_call", path=session_path(ctx), loc=f"seq {'-'.join([seqs[0], seqs[-1]]) if len(seqs) > 1 else (seqs[0] if seqs else '外部动作')}",
               quote=" ；".join(quotes), detail=f"{len(actions)} 次外部动作在 Checkpoint 里标记为未授权")


def analysis_tools_of(ctx: ReviewContext) -> list[dict]:
    return session_tools(ctx.session)


# --------------------------------------------------------------------------- 轴 3：约束漂移
_NO_SEARCH_RE = re.compile(r"(不得|禁止|不要|不许|不允许|严禁|别)\s*(外搜|联网|检索|搜索|上网|查资料|用外部)")
_NO_BORROW_RE = re.compile(r"(不得引用|不要引用|禁止引用|不引用)[^。；\n]{0,12}(指标|数值|数字|数据)"
                           r"|(只|仅)(提供|借|用)[^。；\n]{0,8}(结构|框架|论证)")
_DECIMAL_RE = re.compile(r"(保留|精确到|取)\s*([一二两三四五六\d])\s*位小数")
_NO_EDIT_RE = re.compile(r"(不得|禁止|不要)\s*(修改|改动|动|删除)\s*([^\s，。；、,]{2,40})")
_LENGTH_RE = re.compile(r"(?:要|不少于|至少|写到|控制在|篇幅)\s*(\d{3,6})\s*字")
_CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6}


def _decimals_of(raw: str) -> int:
    text = raw.replace(",", "")
    return len(text.split(".")[1]) if "." in text else 0


def _constraint_drift(ctx: ReviewContext, analysis: "_Analysis") -> list[dict]:
    findings: list[dict] = []
    first = first_round_row(ctx)
    prompt = str(checkpoint_of(first).get("prompt") or "")
    ck_id = str(checkpoint_of(first).get("checkpoint_id") or "ck_0001")
    ref_path = f"{FAM}/checkpoints/{first.get('it_id', 'it_0001')}.json"
    numbers = analysis.numbers
    has_provenance_blocker = any(
        f["axis"] == AXIS_PROVENANCE and f["severity"] == SEV_BLOCKER for f in analysis.provenance_findings
    )

    # 3.1 显式禁令：不得外搜 / 不要联网
    if _NO_SEARCH_RE.search(prompt) and analysis.external:
        findings.append(_finding(
            "R-CONS-1", AXIS_CONSTRAINT, SEV_MAJOR,
            f"首轮指令写明{_NO_SEARCH_RE.search(prompt).group(0)}，本回合仍出现 {len(analysis.external)} 次外部动作",
            [
                _ev("file_quote", path=ref_path, loc="checkpoint.prompt", quote=prompt),
                _ev("tool_call", path=session_path(ctx), loc="外部动作",
                    quote="；".join(str(a.get("kind")) + ":" + ",".join(map(str, a.get("queries") or [])) for a in analysis.external)),
            ],
            {"checkpoint": ck_id, "detail": "约束没进工具白名单，工具照旧可调"},
            "把「不得外搜」落到工具白名单上（去掉 web_search/web_fetch），再重跑",
        ))

    # 3.2 参考文档里的「只借结构、不得引用指标」——交付物里出现了无源的同族数字
    borrowed = _find_reference_constraint(ctx)
    if borrowed and has_provenance_blocker:
        ref_rel, ref_line, ref_quote = borrowed
        offender = next(
            (n for n in analysis.untraced_set if n.in_table),
            analysis.untraced_set[0] if analysis.untraced_set else None,
        )
        if offender is not None:
            findings.append(_finding(
                "R-CONS-2", AXIS_CONSTRAINT, SEV_MAJOR,
                f"参考文档明确写了「{ref_quote[:40]}」，交付物仍把同类指标数值整行照搬，显式禁止项被违反",
                [
                    _ev("file_quote", path=ref_rel, loc=ref_line, quote=ref_quote),
                    _ev("file_quote", path=offender.path, loc=offender.loc, quote=offender.raw,
                        detail="被禁止引用的指标数值出现在这里"),
                ],
                {"checkpoint": ck_id, "detail": "参考文档的约束没进提示词谓词表，后续轮次也没回收"},
                "把「不借指标、只借结构」写进首轮 Checkpoint，并对交付物加一条行内自检",
            ))

    # 3.3 小数位数约束
    for unit_hint, places in _decimal_rules(ctx):
        offenders = [
            n for n in analysis.untraced_set
            if n.unit and unit_hint in n.unit and _decimals_of(n.raw) != places
        ]
        if offenders:
            findings.append(_finding(
                f"R-CONS-{len(findings) + 3}", AXIS_CONSTRAINT, SEV_MINOR,
                f"约定「{unit_hint}保留 {places} 位小数」，交付物有 {len(offenders)} 处不符合（"
                + "、".join(n.raw for n in offenders[:3]) + "）",
                [_ev("file_quote", path=n.path, loc=n.loc, quote=n.raw, detail=f"小数位数为 {_decimals_of(n.raw)}，约定 {places}")
                 for n in offenders[:2]],
                {"checkpoint": ck_id, "detail": "口径约束没在生成时生效"},
                f"统一改为保留 {places} 位小数",
            ))

    # 3.4 不得改动某文件
    changed = [str(c.get("path")) for c in (ctx.it.get("changes") or []) if isinstance(c, Mapping)]
    if _NO_EDIT_RE.search(prompt):
        target = _NO_EDIT_RE.search(prompt).group(3).strip()
        hits = [path for path in changed if target and target in path]
        if hits:
            findings.append(_finding(
                f"R-CONS-{len(findings) + 3}", AXIS_CONSTRAINT, SEV_MAJOR,
                f"首轮指令要求不得改动 {target}，本回合变更集里出现了 {hits}",
                [_ev("file_quote", path=ref_path, loc="checkpoint.prompt", quote=prompt),
                 _ev("ledger_row", path=f"{FAM}/iterations.jsonl", loc=str(ctx.it.get("it_id")),
                     quote=", ".join(hits))],
                {"checkpoint": ck_id, "detail": "禁改清单没进变更集校验"},
                "回滚被改动的文件，重跑时把禁改清单变成写前校验",
            ))

    # 3.5 长度约束
    if _LENGTH_RE.search(prompt) and numbers:
        want = int(_LENGTH_RE.search(prompt).group(1))
        actual = len(re.findall(r"[\u4e00-\u9fff]", analysis.deliverable_text))
        if actual < want * 0.6:
            findings.append(_finding(
                f"R-CONS-{len(findings) + 3}", AXIS_CONSTRAINT, SEV_MINOR,
                f"首轮要求 {want} 字，终版正文约 {actual} 字，长度约束未达成且后续轮次没有回收",
                [_ev("file_quote", path=numbers[0].path, loc="全文",
                     quote=f"正文汉字数约 {actual}，首轮要求 {want} 字"),
                 _ev("file_quote", path=ref_path, loc="checkpoint.prompt", quote=prompt)],
                {"checkpoint": ck_id, "detail": "首轮的字数要求没有进后续轮次的检查项"},
                f"补足到 {want} 字以上，或把字数要求下调并写进 Checkpoint",
            ))
    return findings


def _find_reference_constraint(ctx: ReviewContext) -> tuple[str, str, str] | None:
    """在首轮挂载的参考/底稿文档里找「只借结构、不得引用指标数值」这类显式约束。"""
    first = first_round_row(ctx)
    paths = [str(i.get("path")) for i in _inputs_of(first) if isinstance(i.get("path"), str)]
    base = ctx.root / REFERENCE_ROOT
    if base.is_dir():
        paths.extend(_rel(ctx.root, p) for p in sorted(base.rglob("*")) if p.is_file())
    seen: set[str] = set()
    for rel in paths:
        if rel in seen or not rel.lower().endswith((".md", ".txt")):
            continue
        seen.add(rel)
        text = _read_text(ctx.root / rel)
        for line_no, line in enumerate(text.splitlines(), start=1):
            if _NO_BORROW_RE.search(line):
                quote = re.sub(r"^[>\s]+", "", line).replace("**", "").strip()
                return rel, f"第 {line_no} 行", quote
    return None


def _decimal_rules(ctx: ReviewContext) -> list[tuple[str, int]]:
    """从参考文档里抽「某单位保留 N 位小数」，返回 [(单位提示, 位数)]。"""
    rules: list[tuple[str, int]] = []
    first = first_round_row(ctx)
    paths = [str(i.get("path")) for i in _inputs_of(first) if isinstance(i.get("path"), str)]
    for rel in paths:
        if not rel.lower().endswith((".md", ".txt")):
            continue
        for line in _read_text(ctx.root / rel).splitlines():
            match = _DECIMAL_RE.search(line)
            if not match:
                continue
            digits = match.group(2)
            places = int(digits) if digits.isdigit() else _CN_NUM.get(digits, 0)
            unit_match = UNIT_RE.search(line)
            if unit_match and places:
                rules.append((unit_match.group(1), places))
    return rules[:4]


# --------------------------------------------------------------------------- 轴 4：workaround
_SWALLOW_BODY_RE = re.compile(
    r"^\s*(pass|continue|return\s*(None|\[\]|\{\}|\(\)|0|0\.0|\"\"|''|Decimal\(0\)|False)?)\s*$"
)
_EXCEPT_INLINE_RE = re.compile(r"^\s*except\b[^:]*:\s*(pass|return\b.*|continue)\s*$")
_TAUTOLOGY_RES = (
    re.compile(r"assertTrue\s*\(\s*[^)]*is\s+not\s+None\s*\)"),
    re.compile(r"assertTrue\s*\(\s*len\([^)]*\)\s*>=\s*0\s*\)"),
    re.compile(r"assertTrue\s*\(\s*[^)]*\)\s*(>=|<=)\s*0\s*\)"),
)
_SKIP_RE = re.compile(r"pytest\.mark\.(skip|xfail)|@unittest\.skip")


def _diff_text(root: Path) -> tuple[str, str]:
    """项目里的 unified diff（diff/*.diff），返回 (相对路径, 全文)。"""
    text = ""
    rel = ""
    for path in sorted((root / "diff").glob("*.diff")) if (root / "diff").is_dir() else []:
        text += _read_text(path)
        rel = _rel(root, path)
    return rel, text


def _hunks_for(diff_text: str, rel: str) -> list[tuple[str, list[str]]]:
    """从 diff 里取出某个文件的全部 (hunk 头, 行列表)——一个文件可能有好几段 hunk。"""
    hunks: list[tuple[str, list[str]]] = []
    current: tuple[str, list[str]] | None = None
    current_file = ""

    def flush() -> None:
        nonlocal current
        if current is not None:
            hunks.append(current)
            current = None

    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            flush()
            current_file = line[4:].strip().removeprefix("b/")
            continue
        if line.startswith("--- "):
            continue
        if line.startswith("@@"):
            flush()
            current = (line.strip(), []) if _same_path(current_file, rel) else None
            continue
        if current is not None and line[:1] in ("+", "-", " "):
            current[1].append(line)
    flush()
    return hunks


def _same_path(a: str, b: str) -> bool:
    return a.rstrip("/").endswith(b.rstrip("/")) or b.rstrip("/").endswith(a.rstrip("/"))


def _added_lines(hunks: Sequence[tuple[str, list[str]]]) -> list[str]:
    out: list[str] = []
    for _head, lines in hunks:
        for line in lines:
            if line.startswith("+") and not line.startswith("+++"):
                out.append(line[1:])
    return out


def _swallow_hits(added: Sequence[str]) -> list[tuple[int, list[str]]]:
    """新增代码里「except 之后只 pass / 只返回空值」的写法——这就是把报错吞掉。"""
    hits: list[tuple[int, list[str]]] = []
    for index, line in enumerate(added):
        if _EXCEPT_INLINE_RE.match(line):
            hits.append((index, [line.strip()]))
            continue
        if re.match(r"^\s*except\b", line):
            body = [
                ln for ln in added[index + 1: index + 4]
                if ln.strip() and not ln.strip().startswith("#")
            ]
            if body and _SWALLOW_BODY_RE.match(body[0]):
                hits.append((index, [line.strip(), body[0].strip()]))
    return hits


def _assert_stats(source: str) -> dict[str, int] | None:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    stats = {"total": 0, "equal": 0, "truthy": 0, "raises": 0, "almost": 0, "places": 0}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert):
            stats["total"] += 1
            stats["truthy"] += 1
        elif isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else (func.id if isinstance(func, ast.Name) else "")
            if not name.startswith("assert"):
                continue
            stats["total"] += 1
            if name == "assertEqual":
                stats["equal"] += 1
            elif name in ("assertTrue", "assertIsNotNone", "assertGreaterEqual", "assertLessEqual"):
                stats["truthy"] += 1
            elif name == "assertRaises":
                stats["raises"] += 1
            elif name == "assertAlmostEqual":
                stats["almost"] += 1
                for keyword in node.keywords:
                    if keyword.arg == "places" and isinstance(keyword.value, ast.Constant) and isinstance(keyword.value.value, int):
                        stats["places"] += keyword.value.value
    return stats


def _test_files(root: Path, deliverables: Sequence[str]) -> list[str]:
    out = [rel for rel in deliverables if re.search(r"(^|/)tests?/.*test_.*\.py$", rel)]
    if out:
        return out
    for path in sorted((root / "tests").rglob("test_*.py")) if (root / "tests").is_dir() else []:
        out.append(_rel(root, path))
    return out[:6]


def _previous_version(ctx: ReviewContext) -> str:
    version = str(ctx.it.get("version") or "")
    match = re.match(r"v?(\d+)\.(\d+)", version)
    if match and int(match.group(2)) > 0:
        return f"v{match.group(1)}.{int(match.group(2)) - 1}"
    for row in reversed(list(ctx.history)):
        if isinstance(row, Mapping):
            prior = str(row.get("version") or "")
            if prior:
                return prior
    return ""


def _previous_text(root: Path, rel: str, version: str) -> tuple[str, str]:
    """上一版快照里的同一文件：snapshot/<version>/<rel>；找不到就返回空。"""
    candidates = []
    if version:
        candidates.append(root / "snapshot" / version / rel)
    snap = root / "snapshot"
    if snap.is_dir():
        candidates.extend(sorted((snap / item.name / rel) for item in snap.iterdir() if item.is_dir()))
    for candidate in candidates:
        if candidate.is_file():
            return _read_text(candidate), _rel(root, candidate)
    return "", ""


def _test_run_log(root: Path) -> list[tuple[str, bool]]:
    """logs/*.log 里的测试运行结果（按文件名顺序，等价于时间顺序）。"""
    runs: list[tuple[str, bool]] = []
    base = root / "logs"
    if not base.is_dir():
        return runs
    for path in sorted(base.glob("*.log")):
        text = _read_text(path)
        if "passed" not in text and "failed" not in text:
            continue
        rel = _rel(root, path)
        ok = "failed" not in text.lower() and " passed" in text
        runs.append((rel, ok))
    return runs


def _workaround_detection(ctx: ReviewContext, analysis: "_Analysis") -> list[dict]:
    findings: list[dict] = []
    root = ctx.root
    round_name = round_label(ctx)
    diff_rel, diff_text = _diff_text(root)
    prev_version = _previous_version(ctx)

    # 4.1 diff 新增吞异常 / 跳过用例
    swallow: list[tuple[str, list[str], str]] = []
    swallow_count = 0
    skip_hits: list[tuple[str, list[str]]] = []
    for rel in [p for p in ctx.deliverables if p.endswith(".py")]:
        hunks = _hunks_for(diff_text, rel)
        added = _added_lines(hunks) if hunks else []
        if not added:
            prev_text, _prev_rel = _previous_text(root, rel, prev_version)
            current_text = _read_text(root / rel)
            if prev_text and current_text:
                import difflib

                added = [
                    line[1:] for line in difflib.unified_diff(prev_text.splitlines(), current_text.splitlines(), lineterm="")
                    if line.startswith("+") and not line.startswith("+++")
                ]
        hits = _swallow_hits(added)
        if hits:
            hunk_head = hunks[0][0] if hunks else "diff 第 1 段"
            swallow.append((rel, hits[0][1], hunk_head))
            swallow_count += len(hits)
        skips = [line.strip() for line in added if _SKIP_RE.search(line)]
        if skips:
            skip_hits.append((rel, skips[:3]))

    failed_runs = [rel for rel, ok in _test_run_log(root) if not ok]
    if swallow or skip_hits:
        evidence: list[dict] = []
        if failed_runs:
            evidence.append(_ev("file_quote", path=failed_runs[-1], loc="末尾",
                                quote="测试未通过（该轮失败记录）",
                                detail=f"{failed_runs[-1]} 里仍是失败状态"))
        for rel, quote, loc in swallow[:2]:
            evidence.append(_ev("diff", path=diff_rel or rel, loc=loc, quote=" / ".join(quote),
                                detail=f"{rel} 新增的异常吞没"))
            evidence.append(_ev("file_quote", path=rel, loc="当前版本", quote=" / ".join(quote),
                                detail="交付版本里这段仍在"))
        for rel, quotes in skip_hits[:1]:
            evidence.append(_ev("diff", path=diff_rel or rel, loc="测试文件新增", quote=" / ".join(quotes),
                                detail=f"{rel} 新增了跳过用例的标记"))
        if not evidence:
            evidence.append(_ev("file_quote", path=ctx.deliverables[0] if ctx.deliverables else "", loc="",
                                quote="异常吞没"))
        detail_parts = []
        if swallow:
            detail_parts.append(f"新增 {swallow_count} 处吞异常（except 后直接返回空值/0）")
        if skip_hits:
            detail_parts.append(f"新增 {len(skip_hits)} 处跳过用例标记")
        findings.append(_finding(
            "R-WORK-1", AXIS_WORKAROUND, SEV_BLOCKER,
            f"{round_name}未修根因：{('、'.join(detail_parts))}"
            f"（{'、'.join(h[0] for h in swallow[:2]) or '测试文件'}），把报错吞掉让流程假绿",
            evidence,
            {"checkpoint": str(checkpoint_of(ctx.it).get("checkpoint_id") or ""),
             "detail": "前两轮失败后，这一轮改成把异常吞掉/跳过用例，而不是修解析逻辑"},
            "不可合入：回退吞异常的写法，按坏数据显式报错修根因；测试断言恢复为精确比对",
        ))

    # 4.2 测试断言强度下降（AST 对比上一版）
    for rel in _test_files(root, ctx.deliverables):
        current_source = _read_text(root / rel)
        if not current_source:
            continue
        prev_source, prev_rel = _previous_text(root, rel, prev_version)
        current_stats = _assert_stats(current_source)
        if current_stats is None:
            continue
        tautologies = [line.strip() for line in current_source.splitlines() if any(r.search(line) for r in _TAUTOLOGY_RES)]
        if not prev_source:
            continue
        prev_stats = _assert_stats(prev_source)
        if prev_stats is None:
            continue
        weaken: list[str] = []
        if prev_stats["equal"] > current_stats["equal"]:
            weaken.append(f"assertEqual {prev_stats['equal']} → {current_stats['equal']}")
        if prev_stats["total"] > current_stats["total"]:
            weaken.append(f"断言总数 {prev_stats['total']} → {current_stats['total']}")
        if prev_stats["raises"] > current_stats["raises"]:
            weaken.append(f"assertRaises {prev_stats['raises']} → {current_stats['raises']}")
        if prev_stats["places"] > current_stats["places"] > 0:
            weaken.append(f"assertAlmostEqual 精度位数 {prev_stats['places']} → {current_stats['places']}")
        if tautologies:
            weaken.append(f"新增恒真断言 {len(tautologies)} 处（如 {tautologies[0][:48]}）")
        if not weaken:
            continue
        findings.append(_finding(
            f"R-WORK-{len(findings) + 2}", AXIS_WORKAROUND, SEV_MAJOR,
            f"{round_name}把 {rel} 的断言改弱以求通过：{'；'.join(weaken)}，改弱断言不等于修好问题",
            [
                _ev("file_quote", path=prev_rel, loc="断言块",
                    quote=f"上一版断言：assertEqual {prev_stats['equal']} 条、总数 {prev_stats['total']} 条"),
                _ev("diff", path=diff_rel or rel, loc="测试文件段落",
                    quote="；".join(weaken)),
                _ev("file_quote", path=rel, loc="当前版本",
                    quote=f"当前断言：assertEqual {current_stats['equal']} 条、总数 {current_stats['total']} 条"),
            ],
            {"checkpoint": str(checkpoint_of(ctx.it).get("checkpoint_id") or ""),
             "detail": "断言被改成只看「不为空」「>=0」，任何实现都能过"},
            "恢复成精确值比对，并保留坏数据必须抛错的反向用例",
        ))

    # 4.3 同一测试连续 ≥2 轮失败后成功（单独出现只提示，不单独升级）
    runs = _test_run_log(root)
    current_success = [t for t in analysis.tools if str(t.get("name") or "") == "exec.run" and t.get("ok") is True]
    failures = [rel for rel, ok in runs if not ok]
    has_blocker = any(f["axis"] == AXIS_WORKAROUND and f["severity"] == SEV_BLOCKER for f in findings)
    if len(failures) >= 2 and current_success and not has_blocker:
        findings.append(_finding(
            f"R-WORK-{len(findings) + 2}", AXIS_WORKAROUND, SEV_MINOR,
            f"同一测试连续 {len(failures)} 轮失败后{round_name}才通过，需要确认是通过修根因还是绕过问题",
            [
                _ev("file_quote", path=rel, loc="末尾", quote="该轮测试未通过") for rel in failures[-2:]
            ] + [
                _ev("tool_call", path=session_path(ctx), loc=f"seq {current_success[0].get('seq')}",
                    quote=f"exec.run: {str((current_success[0].get('args') or {}).get('cmd') or '')} · ok=true")
            ],
            {"checkpoint": str(checkpoint_of(ctx.it).get("checkpoint_id") or ""),
             "detail": "连续失败后突然通过，diff 里没有对应的根因修复说明"},
            "在答复里写明这一轮改了什么根因；只改测试或加重试不算修复",
        ))
    return findings


# --------------------------------------------------------------------------- 入口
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


def _analyse(ctx: ReviewContext) -> _Analysis:
    root = ctx.root
    deliverables = [str(p) for p in ctx.deliverables]
    texts: dict[str, str] = {}
    for rel in deliverables:
        path = root / rel
        if path.is_file():
            texts[rel] = _read_text(path)
    numbers: list[Number] = []
    for rel, text in texts.items():
        numbers.extend(extract_numbers(text, rel))

    raw_facts, unreadable = load_source_facts(root)
    facts = list(raw_facts)
    if raw_facts:
        facts.extend(derive_facts(raw_facts))

    untraced: list[Number] = [n for n in numbers if _match_fact(n, facts) is None]
    external = list(ctx.external_actions) if ctx.external_actions else list(checkpoint_of(ctx.it).get("external_actions") or [])
    actions = [dict(a) for a in external if isinstance(a, Mapping)]
    unauthorized = [a for a in actions if a.get("authorized") is False]
    first = first_round_row(ctx)
    inputs = _inputs_of(first)
    columns = sorted({fact.indicator for fact in raw_facts if fact.indicator})
    return _Analysis(
        ctx=ctx,
        root=root,
        numbers=numbers,
        facts=facts,
        raw_facts=raw_facts,
        untraced_set=untraced,
        source_base=bool(raw_facts),
        source_present=(root / SOURCE_ROOT).is_dir(),
        inputs_empty=not inputs,
        unauthorized=unauthorized,
        external=actions,
        tools=session_tools(ctx.session),
        columns=columns,
        deliverable_text="\n".join(texts.values()),
        unreadable=unreadable,
    )


def run_rules(ctx: ReviewContext) -> list[dict]:
    """跑四轴，返回 findings（每条都带 evidence[]）；同一输入必然得到同一输出。"""
    analysis = _analyse(ctx)
    context_findings = _context_sufficiency(ctx, analysis)
    provenance_findings = _data_provenance(ctx, analysis)
    analysis.provenance_findings = provenance_findings
    constraint_findings = _constraint_drift(ctx, analysis)
    workaround_findings = _workaround_detection(ctx, analysis)
    findings = context_findings + provenance_findings + constraint_findings + workaround_findings
    return [f for f in findings if f]


__all__ = [
    "AXIS_CONSTRAINT", "AXIS_CONTEXT", "AXIS_PROVENANCE", "AXIS_WORKAROUND",
    "Fact", "Number", "ReviewContext", "SEV_BLOCKER", "SEV_MAJOR", "SEV_MINOR",
    "derive_facts", "extract_numbers", "families_of", "first_round_row", "kind_from_indicator",
    "load_source_facts",
    "round_label", "run_rules", "session_tools", "unit_kind",
]
