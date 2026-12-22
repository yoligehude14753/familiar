"""轴 2：数据溯源（A2）——交付物数值抽取 + 底稿同值/可换算/可推导比对。

数值抽取（``extract_numbers``）、底稿装载（``load_source_facts``）、两级推算
（``derive_facts``）与本轴判定（``_data_provenance``）在拆包时一起搬进这里：它们只服务这一轴，
搬走能让轴文件自洽。函数体逐字未改（原 fe69ec81 第 293-629、776-950 行）。
共用底座见 ``base``。"""


from __future__ import annotations

import csv
import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from .base import (
    AXIS_CONTEXT,
    AXIS_PROVENANCE,
    COMPARE_HINTS,
    FAM,
    ISO_DATE_RE,
    NUM_RE,
    SEV_BLOCKER,
    SEV_MAJOR,
    SEV_MINOR,
    SOURCE_ROOT,
    UNIT_RE,
    Fact,
    Number,
    ReviewContext,
    _Analysis,
    _absence_evidence,
    _ev,
    _finding,
    _read_text,
    _rel,
    _to_float,
    _tol,
    _vfmt,
    checkpoint_of,
    families_of,
    first_round_row,
    kind_from_indicator,
    kinds_mergeable,
    session_path,
    session_tools,
    unit_kind,
)

AXIS = AXIS_PROVENANCE
NAME = "data_provenance"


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
def _facts_from_rows(rows: Iterable[Sequence[str]], path: str, origin: str = "") -> list[Fact]:  # default-ok: 来源标注字符串，只用于事实的 provenance 字段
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
        if not kinds_mergeable(number.kind, fact.kind):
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


evaluate = _data_provenance
