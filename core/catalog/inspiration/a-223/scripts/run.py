"""Format source-linked meeting extraction JSON as Markdown. Run: python3 -I run.py INPUT.json --out EMPTY_DIR. Requires Python 3.10+; standard library only."""
import argparse
import json
from pathlib import Path


def section(title, rows, fields):
    output = [f"## {title}", ""]
    if not rows:
        return output + ["无", ""]
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict) or not row.get("text") and not row.get("task"):
            raise ValueError(f"{title} item {index} needs text or task")
        if not row.get("source") or not row.get("quote"):
            raise ValueError(f"{title} item {index} requires a source position and exact quotation")
        output.append(f"### {index}. {row.get('text', row.get('task'))}")
        for key, label in fields:
            value = row.get(key)
            if value in (None, ""):
                value = "未明确" if key in ("owner", "due") else "缺少来源，需复核"
            output.append(f"- {label}: {value}")
        output.append("")
    return output


def render(data):
    if not data.get("source_files"):
        raise ValueError("source_files must identify real input materials")
    lines = ["# 会议纪要", "", f"会议: {data.get('meeting', '未明确')}", "", "## 来源材料", ""]
    lines.extend(f"- {item}" for item in data["source_files"])
    lines += [""]
    lines += section("决定", data.get("decisions", []), [("source", "来源位置"), ("quote", "原文")])
    lines += section("未决事项", data.get("open_items", []), [("source", "来源位置"), ("quote", "原文")])
    lines += section("行动项", data.get("actions", []), [("owner", "负责人"), ("due", "截止日期"), ("source", "来源位置"), ("quote", "原文")])
    lines += section("材料差异", data.get("disagreements", []), [("source", "来源位置"), ("quote", "原文")])
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        text = render(json.loads(args.input.read_text(encoding="utf-8")))
        args.out.mkdir(parents=True, exist_ok=False)
        (args.out / "minutes.md").write_text(text, encoding="utf-8")
        print(json.dumps({"status": "structured_minutes_rendered", "output": str(args.out / "minutes.md"), "run_id": None}))
    except (ValueError, OSError, TypeError) as exc:
        parser.exit(2, f"blocked: {exc}\n")


if __name__ == "__main__":
    main()
