# 干什么：只读已核对的体检CSV，分单位整理趋势、原报告范围和待确认项。
# 怎么跑：python3 -I analyze.py --input INPUT.csv --out OUTPUT.json [--aliases ALIASES.json] [--trend-from YYYY-MM-DD] [--questions-md ASK.md]
# 需要什么：Python 3.10+标准库，用户确认过的CSV与可选别名映射，不联网。
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import sys
import uuid
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

FIELDS = (
    "report_id", "date", "metric", "value", "unit", "reference", "reference_unit",
    "method", "source_file", "source_location", "raw_text", "review_status",
)
NUM = r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)"
LIMITATIONS = [
    "仅整理已确认记录，不作疾病或影像诊断，不估计患病概率，不建议自行停药。",
    "来源位置、日期、参考范围适用性和已确认状态由提供者核对，本脚本不验证原报告或身份。",
    "只比较相同指标、完全相同单位和相同非空method的记录，不换算单位；单位写法不同（如umol/L与μmol/L）也分开列出待核对。",
    "仅对已观察日期描述变化，不能证明未观测期间的连续变化。",
    "不读取PDF或执行OCR，无医院API、Familiar 集成或临床有效性验证。",
]


class InputError(ValueError):
    pass


def decimal(text):
    if not re.fullmatch(NUM, text):
        raise InputError("不是无歧义十进制数，须核对原文")
    return Decimal(text)


def reference_bounds(raw):
    """Only explicit intervals or comparison signs; no inferred clinical cutoffs."""
    text = re.sub(r"\s+", "", raw)
    match = re.fullmatch(rf"({NUM})(?:--|-|~|～|–)({NUM})", text)
    if match:
        low, high = map(decimal, match.groups())
        if low > high:
            raise InputError("参考范围上下限倒置")
        return low, high, True, True
    match = re.fullmatch(rf"(<=|>=|<|>|≤|≥)({NUM})", text)
    if not match:
        raise InputError("参考范围缺失或无法解析，须核对原文")
    operator, number = match.groups()
    number = decimal(number)
    if operator in ("<", "<=", "≤"):
        return None, number, False, operator != "<"
    return number, None, operator != ">", False


def range_status(value, bounds):
    low, high, low_inclusive, high_inclusive = bounds
    if low is not None and (value < low or value == low and not low_inclusive):
        return "below_report_range"
    if high is not None and (value > high or value == high and not high_inclusive):
        return "above_report_range"
    return "within_report_range"


def load_aliases(path):
    if path is None:
        return {}, None
    raw = path.read_bytes()
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get("aliases"), dict):
        raise InputError("别名文件须含aliases对象及非空basis，映射由用户确认")
    if not isinstance(data.get("basis"), str) or not data["basis"].strip():
        raise InputError("别名文件缺少用户确认依据basis")
    aliases = data["aliases"]
    for key, value in aliases.items():
        if not isinstance(key, str) or not key.strip() or not isinstance(value, str) or not value.strip():
            raise InputError("别名和标准名称须为非空字符串")
        if key != key.strip() or value != value.strip():
            raise InputError("别名或标准名称不得含首尾空格")
        if value in aliases and aliases[value] != value:
            raise InputError("不接受链式或循环别名")
    return aliases, {"sha256": hashlib.sha256(raw).hexdigest(), "basis": data["basis"]}


def read_rows(path, aliases):
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InputError("输入须为UTF-8 CSV") from exc
    reader = csv.DictReader(io.StringIO(text), strict=True)
    if reader.fieldnames != list(FIELDS):
        raise InputError("CSV表头须按契约依次为: " + ",".join(FIELDS))
    rows, seen, report_dates = [], set(), {}
    for record in reader:
        row_no = reader.line_num
        if None in record or any(value is None for value in record.values()):
            raise InputError(f"CSV第{row_no}行列数不匹配")
        row = {key: value.strip() for key, value in record.items()}
        if row["review_status"] not in ("confirmed", "needs_review"):
            raise InputError(f"CSV第{row_no}行review_status无效")
        for key in ("report_id", "metric", "source_file", "source_location", "raw_text"):
            if not row[key]:
                raise InputError(f"CSV第{row_no}行缺少{key}")
        metric = aliases.get(row["metric"], row["metric"])
        identity = (row["report_id"], metric)
        if identity in seen:
            raise InputError(f"CSV第{row_no}行报告与指标重复，请先核对汇总页和明细页")
        seen.add(identity)
        if row["report_id"] in report_dates and report_dates[row["report_id"]] != row["date"]:
            raise InputError(f"CSV第{row_no}行同一report_id日期冲突")
        report_dates[row["report_id"]] = row["date"]
        reasons = []
        value, bounds = None, None
        if row["review_status"] == "needs_review":
            reasons.append("提供者尚未确认原文，禁止自动纠正OCR")
        try:
            if date.fromisoformat(row["date"]).isoformat() != row["date"]:
                raise ValueError
        except ValueError:
            reasons.append("日期不是有效YYYY-MM-DD，须核对")
        if not row["unit"]:
            reasons.append("结果单位缺失，须核对")
        try:
            candidate = decimal(row["value"])
        except InputError as exc:
            reasons.append(str(exc))
        if not reasons:
            value = candidate
        reference_issue = None
        if value is not None:
            if row["reference_unit"] != row["unit"]:
                reference_issue = "参考范围单位缺失或与结果单位不同，不判异常"
            else:
                try:
                    bounds = reference_bounds(row["reference"])
                except InputError as exc:
                    reference_issue = str(exc)
        rows.append({
            **row, "csv_line": row_no, "canonical_metric": metric,
            "value_numeric": str(value) if value is not None else None,
            "range_status": range_status(value, bounds) if bounds is not None else "undetermined",
            "review_reasons": reasons,
            "reference_issue": reference_issue,
        })
    if not rows:
        raise InputError("CSV没有记录，不能生成成功报告")
    return raw, rows


def build_report(path, aliases=None, alias_evidence=None, trend_from=None):
    raw, rows = read_rows(path, aliases or {})
    groups = defaultdict(list)
    questions = []
    for row in rows:
        citation = {key: row[key] for key in ("report_id", "date", "source_file", "source_location")}
        if row["review_reasons"]:
            questions.append({"kind": "confirm_source", "metric": row["canonical_metric"], **citation,
                              "question": "请核对原文后确认：" + "，".join(row["review_reasons"])})
            continue
        groups[(row["canonical_metric"], row["unit"], row["method"])].append(row)
        if row["range_status"] in ("below_report_range", "above_report_range"):
            questions.append({"kind": "ask_doctor", "metric": row["canonical_metric"], **citation,
                              "question": f"本次{row['metric']}为{row['value']} {row['unit']}，超出报告原范围{row['reference']}。是否需要复核或复查？"})
        if row["reference_issue"]:
            questions.append({"kind": "confirm_reference", "metric": row["canonical_metric"], **citation,
                              "question": row["reference_issue"]})
    trends = []
    for (metric, unit, method), points in sorted(groups.items()):
        points.sort(key=lambda row: (row["date"], row["report_id"]))
        context = []
        if trend_from:
            context = [row for row in points if row["date"] < trend_from]
            points = [row for row in points if row["date"] >= trend_from]
        dates = [row["date"] for row in points]
        values = [Decimal(row["value_numeric"]) for row in points]
        if len(values) < 2:
            direction = "insufficient_points"
        elif not method:
            direction = "method_unconfirmed"
        elif len(set(dates)) != len(dates):
            direction = "same_day_order_unconfirmed"
        elif all(b > a for a, b in zip(values, values[1:])):
            direction = "observed_increase"
        elif all(b < a for a, b in zip(values, values[1:])):
            direction = "observed_decrease"
        elif all(b == a for a, b in zip(values, values[1:])):
            direction = "unchanged"
        else:
            direction = "mixed"
        trends.append({
            "metric": metric, "unit": unit, "method": method, "direction": direction,
            "points": [{key: point[key] for key in
                        ("report_id", "date", "value_numeric", "source_file", "source_location")} for point in points],
            "context_points": [{key: point[key] for key in
                                ("report_id", "date", "value_numeric", "source_file", "source_location")} for point in context],
        })
    by_metric = defaultdict(set)
    for metric, unit, method in groups:
        by_metric[metric].add((unit, method))
    for metric, variants in sorted(by_metric.items()):
        if len(variants) > 1:
            listed = "；".join(f"{unit or '无单位'}/{method or '未注明方法'}" for unit, method in sorted(variants))
            questions.append({"kind": "unit_or_method_differs", "metric": metric,
                              "question": f"{metric}在不同报告中单位或方法不同（{listed}），已分开列出、未换算，请确认是否需要医生按同口径解读。"})
    return {
        "schema": "a-352-reviewed-csv-v1", "run_id": "a352-" + uuid.uuid4().hex,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "needs_review" if (
            any(row["review_reasons"] or row["reference_issue"] for row in rows)
            or any(item["direction"] in ("method_unconfirmed", "same_day_order_unconfirmed") for item in trends)
        ) else "analyzed",
        "input_sha256": hashlib.sha256(raw).hexdigest(), "alias_evidence": alias_evidence,
        "record_count": len(rows), "numeric_count": sum(row["value_numeric"] is not None for row in rows),
        "records": rows, "trends": trends, "questions": questions,
        "trend_from": trend_from,
        "validation_scope": "CSV结构、十进制、日期、显式报告范围与同单位同方法序列，未回查原报告",
        "familiar_verified": False, "publish_state": "package_ready", "limitations": LIMITATIONS,
    }


DIRECTION_ZH = {
    "observed_increase": "已观察数值逐次升高", "observed_decrease": "已观察数值逐次降低",
    "unchanged": "数值未变", "mixed": "有升有降", "insufficient_points": "不足两次，不描述变化",
    "method_unconfirmed": "方法未确认，不描述变化", "same_day_order_unconfirmed": "同日先后未确认，不描述变化",
}


def questions_markdown(report):
    lines = ["# 带给医生的事实与问题", "",
             "以下只整理报告原文数值和变化，不是诊断或用药建议。每条附来源文件和位置。", "",
             "## 同单位、同方法的数值变化", ""]
    for item in report["trends"]:
        values = "、".join(f"{p['date']} {p['value_numeric']}" for p in item["points"])
        lines.append(f"- {item['metric']}（{item['unit']}，{item['method'] or '方法未注明'}）：{values}；"
                     f"{DIRECTION_ZH.get(item['direction'], item['direction'])}。")
    lines += ["", "## 超出该次报告参考范围的项目", ""]
    for q in report["questions"]:
        if q["kind"] == "ask_doctor":
            lines.append(f"- {q['question']}（{q['source_file']} {q['source_location']}）")
    lines += ["", "## 待核对", ""]
    pending = [q for q in report["questions"] if q["kind"] != "ask_doctor"]
    for q in pending:
        where = f"（{q['source_file']} {q['source_location']}）" if "source_file" in q else ""
        lines.append(f"- {q['question']}{where}")
    if not pending:
        lines.append("- 无")
    lines += ["", "## 限制", ""] + [f"- {item}" for item in report["limitations"]]
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description="整理已确认且有来源位置的体检CSV，不作诊断")
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--aliases", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--trend-from", help="用户确认的趋势起始日期 YYYY-MM-DD；更早记录只作背景，不参与方向描述")
    parser.add_argument("--questions-md", type=Path, help="可选：另写一页问题清单 Markdown")
    args = parser.parse_args(argv)
    try:
        inputs = [args.input.resolve()] + ([args.aliases.resolve()] if args.aliases else [])
        outputs = [path.resolve() for path in (args.out, args.questions_md) if path]
        if any(path in inputs for path in outputs):
            raise InputError("输出不得覆盖输入或别名文件")
        if args.trend_from is not None:
            try:
                if date.fromisoformat(args.trend_from).isoformat() != args.trend_from:
                    raise ValueError
            except ValueError as exc:
                raise InputError("--trend-from 须为有效 YYYY-MM-DD") from exc
        aliases, evidence = load_aliases(args.aliases)
        report = build_report(args.input, aliases, evidence, args.trend_from)
        encoded = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(encoded, encoding="utf-8")
        else:
            sys.stdout.write(encoded)
        if args.questions_md:
            args.questions_md.parent.mkdir(parents=True, exist_ok=True)
            args.questions_md.write_text(questions_markdown(report), encoding="utf-8")
    except (OSError, ValueError, csv.Error) as exc:
        print(f"input error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
