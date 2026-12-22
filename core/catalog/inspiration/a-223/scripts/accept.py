"""Acceptance check for a-223 demo outputs against fixtures/transcript.txt and fixtures/notes.txt.
Run: python3 -I scripts/accept.py --outputs DIR (from the package dir or anywhere). Exit 0 only when every check passes.
Reads the structured minutes JSON and the Markdown minutes produced by the run; standard library only."""
import argparse
import json
import re
import sys
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
TS = re.compile(r"(\d{2}:\d{2})")
ROSTER = {"林舟", "许晴", "周一帆", "陈默", "何苗", "苏蔓", "唐果"}
DECISION_TS = {"04:10", "10:45", "27:05"}
# 诉求、方案、反对意见、提议、倾向和暂缓：出现在决定里就是把建议混进决定
NOT_DECISION_TS = {"01:30", "02:12", "07:15", "08:02", "08:40", "09:30", "12:02", "12:20", "17:05", "19:40", "20:15", "20:50", "18:30"}
UNOWNED = "待认领"
UNKNOWN_DUE = "未明确"


def squash(text):
    return re.sub(r"\s+", "", str(text or ""))


def load_transcript():
    lines = {}
    for line in (PACKAGE / "fixtures" / "transcript.txt").read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\[(\d{2}:\d{2})\]\s*(.+)$", line)
        if m:
            lines[m.group(1)] = squash(m.group(2))
    return lines


def stamps(item):
    return set(TS.findall(str(item.get("source", ""))))


def find_outputs(out_dir):
    data, markdown = None, None
    for path in sorted(out_dir.iterdir()):
        if path.suffix.lower() == ".json" and data is None:
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
            except (UnicodeError, ValueError):
                continue
            if isinstance(value, dict) and "actions" in value:
                data = (path, value)
        elif path.suffix.lower() == ".md" and markdown is None:
            markdown = (path, path.read_text(encoding="utf-8"))
    return data, markdown


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--outputs", type=Path, required=True)
    args = parser.parse_args()
    results = []

    def check(name, ok, detail=""):
        results.append(bool(ok))
        print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" | {detail}" if detail else ""))

    if not args.outputs.is_dir():
        print(f"FAIL outputs dir missing: {args.outputs}")
        return 1
    transcript = load_transcript()
    data, markdown = find_outputs(args.outputs)
    check("structured minutes JSON parses and has actions", data is not None, data[0].name if data else "no JSON with actions")
    check("markdown minutes present", markdown is not None and len(markdown[1]) > 200, markdown[0].name if markdown else "no .md")
    if data is None:
        print(f"SUMMARY {sum(results)}/{len(results)} passed")
        return 1
    d = data[1]
    for key in ("meeting", "decisions", "open_items", "actions", "discrepancies", "transcript_corrections"):
        check(f"field {key} present", key in d and isinstance(d[key], (list, dict)))
    meeting = d.get("meeting") if isinstance(d.get("meeting"), dict) else {}
    decisions = [x for x in d.get("decisions") or [] if isinstance(x, dict)]
    opens = [x for x in d.get("open_items") or [] if isinstance(x, dict)]
    actions = [x for x in d.get("actions") or [] if isinstance(x, dict)]
    diffs = [x for x in d.get("discrepancies") or [] if isinstance(x, dict)]
    fixes = [x for x in d.get("transcript_corrections") or [] if isinstance(x, dict)]

    check("meeting date 2026-11-04", str(meeting.get("date", "")).startswith("2026-11-04"), str(meeting.get("date")))
    check("timezone not invented (未明确)", UNKNOWN_DUE in str(meeting.get("timezone", "")), str(meeting.get("timezone")))
    attendees = {squash(x) for x in meeting.get("attendees") or []}
    check("attendees are exactly the 7 named speakers", attendees == ROSTER, ",".join(sorted(attendees)))

    # 每个决定、未决、行动都必须引用转写原句：时间戳存在且原句逐字出现在该时间戳那一行
    def cited(item, label):
        ts = stamps(item) & set(transcript)
        quote = squash(item.get("quote")).strip("“”\"'「」")
        ok = bool(ts) and len(quote) >= 4 and any(quote in transcript[t] for t in ts)
        return ok, f"{label} {sorted(stamps(item))} quote={item.get('quote')!r}"

    for group, items in (("decision", decisions), ("open_item", opens), ("action", actions)):
        bad = [detail for ok, detail in (cited(x, f"{group}:{x.get('text') or x.get('task')}") for x in items) if not ok]
        check(f"every {group} quotes the transcript verbatim at its timestamp", items and not bad, "; ".join(bad)[:400] or f"{len(items)} items")

    decision_ts = set().union(*[stamps(x) for x in decisions]) if decisions else set()
    check("decisions cover 04:10 tabs, 10:45 push cap, 27:05 test date", DECISION_TS <= decision_ts, ",".join(sorted(decision_ts)))
    mixed = decision_ts & NOT_DECISION_TS
    check("no proposal/deferred item mixed into decisions", not mixed, ",".join(sorted(mixed)))
    check("decision count is 3", len(decisions) == 3, str(len(decisions)))
    push = [x for x in decisions if "10:45" in stamps(x)]
    check("push decision states 2 per day", push and re.search(r"2\s*条|两条", squash(push[0].get("text")) + squash(push[0].get("quote"))), str(push[:1]))

    open_ts = set().union(*[stamps(x) for x in opens]) if opens else set()
    check("open items include AB test 12:20, red dot 19:40, archive 20:50", {"12:20", "19:40", "20:50"} <= open_ts, ",".join(sorted(open_ts)))

    def action(match_ts, words):
        for x in actions:
            blob = squash(x.get("task")) + squash(x.get("quote"))
            if stamps(x) & match_ts and any(w in blob for w in words):
                return x
        return None

    expected = [
        ("许晴 high-fidelity + empty state due 下周三", {"04:22", "04:28"}, ("高保真", "空状态"), "许晴", "下周三"),
        ("苏蔓 30-day CTR baseline, due 未明确", {"11:18", "11:30"}, ("基线", "点击率"), "苏蔓", UNKNOWN_DUE),
        ("legal unsubscribe copy 待认领 before next weekly", {"14:30", "14:50", "14:58", "15:05"}, ("法务", "退订"), UNOWNED, "例会"),
        ("red-dot effort estimate owned by 周一帆 due 周五", {"17:50"}, ("评估", "工作量"), "周一帆", "周五"),
        ("陈默 API doc + sharding plan due 13号", {"25:05"}, ("接口文档", "分表"), "陈默", "13"),
        ("何苗 test cases due 27号前", {"26:20"}, ("用例",), "何苗", "27"),
        ("林舟 PRD update due 明天", {"27:30"}, ("PRD",), "林舟", "明天"),
    ]
    for label, ts, words, owner, due in expected:
        x = action(ts, words)
        ok = x is not None and squash(x.get("owner")) == owner and due in squash(x.get("due"))
        check(f"action {label}", ok, json.dumps(x, ensure_ascii=False)[:200] if x else "not found")
    owners = {squash(x.get("owner")) for x in actions}
    check("action owners only from roster or 待认领", owners <= ROSTER | {UNOWNED}, ",".join(sorted(owners)))
    check("every action has nonempty due", actions and all(squash(x.get("due")) for x in actions))

    diff_blob = "".join(squash(x.get("text")) + squash(x.get("source")) for x in diffs)
    check("discrepancy: notes say 陈默, transcript says 周一帆 for red-dot estimate",
          "陈默" in diff_blob and "周一帆" in diff_blob and "17:50" in diff_blob, diff_blob[:200])
    fix_pairs = {(squash(x.get("original")), squash(x.get("corrected"))) for x in fixes}
    for wrong, right, ts in (("平控", "频控", "13:15"), ("洪点", "红点", "17:50"), ("提策", "提测", "26:20")):
        ok = any(wrong in o and right in c for o, c in fix_pairs) and any(ts in str(x.get("source")) for x in fixes)
        check(f"transcript correction {wrong}->{right} at {ts}", ok)

    if markdown:
        md = squash(markdown[1])
        check("markdown keeps 待认领 and 未明确 visible", UNOWNED in md and UNKNOWN_DUE in md)
        missing = [t for t in sorted(DECISION_TS | {"17:50", "25:05", "26:20"}) if t not in md]
        check("markdown cites decision and action timestamps", not missing, ",".join(missing))
        absent = [o for o in ("许晴", "苏蔓", "周一帆", "陈默", "何苗", "林舟") if o not in md]
        check("markdown names every action owner", not absent, ",".join(absent))

    print(f"SUMMARY {sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
