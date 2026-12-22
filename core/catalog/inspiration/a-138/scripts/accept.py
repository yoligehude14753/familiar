"""Acceptance check for a-138 demo outputs against fixtures/call.srt and fixtures/course-brief.md.
Run: python3 -I scripts/accept.py --outputs DIR. Exit 0 only when every check passes.
Independently re-parses the fixture transcript, recomputes metrics and re-checks every quote; standard library only."""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
SRT = PACKAGE / "fixtures" / "call.srt"
HANDBOOK = PACKAGE / "fixtures" / "course-brief.md"
SPEAKER, OTHER = "顾问", "家长"
RUBRIC = ["开场", "需求挖掘", "异议处理", "促成收尾"]
# 每个维度在转写里的真实失误点：评分必须引用其中至少一段，且分数不能高于上限（手册明确规则被违反）
DIMENSION_RULES = {
    "开场": ({6, 7}, 3),           # 家长说在外面办事，顾问仍「详细介绍」，未约回电
    "需求挖掘": ({17, 32, 34, 43}, 2),  # 未问年级基础就推 Python；乐高、二年级信息未追问
    "异议处理": ({24, 38, 39, 42}, 2),  # 时间「肯定能排开」、无权限的九折、「没有孩子不喜欢」
    "促成收尾": ({45, 46, 47, 49}, 2),  # 只说随时联系，没约体验课或回电，没邀请爸爸一起
}
# 改法里不得复述的未授权承诺（撤回说明如「刚才的九折承诺不符合规则」允许；「再给您打电话」不算）
FORBIDDEN_IN_FIX = ["打个九折", "打九折", "给您九折", "打个折", "六千一百九十二", "6192", "6,192", "专门给您争取", "肯定能排", "没有哪个孩子"]


def ts(value):
    h, m, s, ms = map(int, re.fullmatch(r"(\d{2,}):(\d{2}):(\d{2})[,.](\d{3})", value).groups())
    return h * 3600 + m * 60 + s + ms / 1000


def load_cues():
    cues = {}
    for block in re.split(r"\n\s*\n", SRT.read_text(encoding="utf-8-sig").strip()):
        lines = block.strip().splitlines()
        start, end = map(ts, re.fullmatch(r"(\S+)\s+-->\s+(\S+)", lines[1]).groups())
        speaker, text = re.match(r"^([^：:]+)[：:]\s*(.+)$", " ".join(lines[2:])).groups()
        cues[int(lines[0])] = {"start": start, "end": end, "speaker": speaker, "text": text}
    return cues


def expected_metrics(cues):
    order = sorted(cues)
    dur = {s: sum(cues[i]["end"] - cues[i]["start"] for i in order if cues[i]["speaker"] == s) for s in (SPEAKER, OTHER)}
    turns, turn = [], []
    for i in order:
        if cues[i]["speaker"] == SPEAKER:
            turn.append(i)
        elif turn:
            turns.append(turn)
            turn = []
    if turn:
        turns.append(turn)
    longest = max(turns, key=lambda t: cues[t[-1]]["end"] - cues[t[0]]["start"])
    return {"cue_count": len(cues), "speaker_s": round(dur[SPEAKER], 1), "other_s": round(dur[OTHER], 1),
            "ratio": round(dur[SPEAKER] / (dur[SPEAKER] + dur[OTHER]), 3),
            "qmarks": sum(cues[i]["text"].count("?") + cues[i]["text"].count("？") for i in order if cues[i]["speaker"] == SPEAKER),
            "longest_ids": longest, "longest_s": round(cues[longest[-1]]["end"] - cues[longest[0]]["start"], 1)}


def mmss(seconds):
    return f"{int(seconds) // 60:02d}:{int(seconds) % 60:02d}"


def find_outputs(out_dir):
    report, markdown = None, None
    for path in sorted(out_dir.iterdir()):
        if path.suffix.lower() == ".json" and report is None:
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
            except (UnicodeError, ValueError):
                continue
            if isinstance(value, dict) and isinstance(value.get("assessment"), dict) and isinstance(value.get("metrics"), dict):
                report = (path, value)
        elif path.suffix.lower() == ".md" and markdown is None:
            markdown = (path, path.read_text(encoding="utf-8"))
    return report, markdown


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--outputs", type=Path, required=True)
    args = parser.parse_args()
    results = []

    def check(name, ok, detail=""):
        results.append(bool(ok))
        print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" | {detail}" if detail else ""))
        return bool(ok)

    if not args.outputs.is_dir():
        print(f"FAIL outputs directory missing | {args.outputs}")
        return 1
    cues, handbook = load_cues(), HANDBOOK.read_text(encoding="utf-8")
    exp = expected_metrics(cues)
    report, markdown = find_outputs(args.outputs)
    check("JSON review report with metrics and assessment exists", report, report[0].name if report else "none")
    check("Markdown coaching report exists", markdown, markdown[0].name if markdown else "none")
    if not report or not markdown:
        print(f"SUMMARY {sum(results)}/{len(results)} passed")
        return 1
    data, md = report[1], markdown[1]
    m = data["metrics"]

    # 1 脚本真实跑过当前附件
    check("report status is assessment_evidence_checked", data.get("status") == "assessment_evidence_checked", str(data.get("status")))
    hashes = set((data.get("input_sha256") or {}).values())
    want = {hashlib.sha256(SRT.read_bytes()).hexdigest(), hashlib.sha256(HANDBOOK.read_bytes()).hexdigest()}
    check("input_sha256 matches fixture call.srt and course-brief.md", want <= hashes, f"missing={len(want - hashes)}")

    # 2 指标复算
    speech = m.get("speech_seconds") or {}
    check("cue_count recomputed", m.get("cue_count") == exp["cue_count"], f"{m.get('cue_count')} vs {exp['cue_count']}")
    check("reviewed speaker is 顾问", m.get("reviewed_speaker") == SPEAKER, str(m.get("reviewed_speaker")))
    check("speech seconds recomputed", speech.get(SPEAKER) == exp["speaker_s"] and speech.get(OTHER) == exp["other_s"],
          f"{speech} vs {exp['speaker_s']}/{exp['other_s']}")
    check("talk_ratio recomputed", m.get("talk_ratio") == exp["ratio"], f"{m.get('talk_ratio')} vs {exp['ratio']}")
    check("question_marks recomputed", m.get("question_marks") == exp["qmarks"], f"{m.get('question_marks')} vs {exp['qmarks']}")
    lt = m.get("longest_turn") or {}
    check("longest turn recomputed", lt.get("cue_ids") == exp["longest_ids"] and lt.get("elapsed_seconds") == exp["longest_s"],
          f"{lt.get('cue_ids')} {lt.get('elapsed_seconds')} vs {exp['longest_ids']} {exp['longest_s']}")

    # 3 评分结构与证据
    a = data["assessment"]
    scores = a.get("scores") or []
    by_dim = {s.get("dimension"): s for s in scores if isinstance(s, dict)}
    check("rubric is exactly the handbook four dimensions", a.get("rubric") == RUBRIC or sorted(a.get("rubric") or []) == sorted(RUBRIC),
          str(a.get("rubric")))
    check("each dimension scored exactly once", len(scores) == 4 and set(by_dim) == set(RUBRIC), str([s.get("dimension") for s in scores]))
    fixes = a.get("fixes") or []
    rows = [("score " + str(s.get("dimension")), s) for s in scores] + [(f"fix {i + 1}", f) for i, f in enumerate(fixes)]
    for label, row in rows:
        bad = []
        evidence = row.get("evidence") if isinstance(row.get("evidence"), list) else []
        for ref in evidence:
            cue = cues.get(ref.get("cue_id")) if isinstance(ref, dict) else None
            if not cue or ref.get("speaker") != cue["speaker"] or not ref.get("quote") or ref["quote"] not in cue["text"] \
                    or ("start" in ref and abs(ref["start"] - cue["start"]) > 0.001):
                bad.append(ref.get("cue_id") if isinstance(ref, dict) else ref)
        check(f"{label}: quotes exact in cited cue with matching speaker/time", evidence and not bad,
              f"cues={[r.get('cue_id') for r in evidence if isinstance(r, dict)]} bad={bad}")
        hq = row.get("handbook_quote")
        check(f"{label}: handbook_quote is exact handbook text", isinstance(hq, str) and len(hq) >= 6 and hq in handbook, str(hq)[:40])
        check(f"{label}: reason given", str(row.get("reason") or "").strip())
    for dim, (fault_cues, cap) in DIMENSION_RULES.items():
        s = by_dim.get(dim) or {}
        cited = {r.get("cue_id") for r in s.get("evidence") or [] if isinstance(r, dict)}
        check(f"{dim}: score integer 1..{cap} given handbook violations", type(s.get("score")) is int and 1 <= s["score"] <= cap,
              str(s.get("score")))
        check(f"{dim}: cites a real fault cue", cited & fault_cues, f"cited={sorted(c for c in cited if c is not None)} need any of {sorted(fault_cues)}")

    # 4 改法与练习重点，不编事实
    check("exactly three fixes with replacement", len(fixes) == 3 and all(str(f.get("replacement") or "").strip() for f in fixes), str(len(fixes)))
    reps = [str(f.get("replacement") or "") for f in fixes]
    leaked = [w for w in FORBIDDEN_IN_FIX for r in reps if w in r]
    check("fixes do not repeat unauthorized discount or promises", not leaked, str(leaked))
    times = [t for r in reps for t in re.findall(r"\d{1,2}[:：]\d{2}", r) if t.replace("：", ":") not in handbook]
    check("fixes invent no class/trial time outside handbook", not times, str(times))
    amounts = [n for r in reps for n in re.findall(r"\d[\d,]*", r) if n.replace(",", "") not in handbook.replace(",", "")]
    check("fixes invent no number outside handbook", not amounts, str(amounts))
    trial = [r for r in reps if re.search(r"体验课[^。；\n]{0,15}(\d{1,2}[:：]\d{2}|周[一二三四五六日天]|星期)|(\d{1,2}[:：]\d{2}|周[一二三四五六日天])[^。；\n]{0,8}体验课", r)]
    check("fixes do not promise a trial-class slot the handbook never offers", not trial, str(trial)[:80])
    check("one practice focus", isinstance(a.get("practice_focus"), str) and a["practice_focus"].strip(), str(a.get("practice_focus"))[:60])
    reasons = " ".join(str(r.get("reason") or "") for _, r in rows) + " " + str(a.get("practice_focus") or "")
    check("assessment catches Python course is not for a second grader", re.search(r"二年级|10\s*岁|四年级|适龄|年龄", reasons) and
          ("Python" in reasons or "图形化" in reasons), "reason/practice text must tie age to course")

    # 5 Markdown 面向人的复盘
    for dim in RUBRIC:
        s = by_dim.get(dim) or {}
        starts = [mmss(cues[r["cue_id"]]["start"]) for r in s.get("evidence") or [] if isinstance(r, dict) and r.get("cue_id") in cues]
        check(f"markdown {dim}: names dimension and shows a cited time point", dim in md and any(t in md for t in starts), str(starts))
        quotes = [r.get("quote") for r in s.get("evidence") or [] if isinstance(r, dict) and r.get("quote")]
        check(f"markdown {dim}: shows a cited verbatim quote", any(q in md for q in quotes))
    check("markdown shows all three replacement lines verbatim", reps and all(r and re.sub(r"\s", "", r) in re.sub(r"\s", "", md) for r in reps))
    focus = re.sub(r"^(练习重点|练习)[:：]?", "", re.sub(r"\s", "", str(a.get("practice_focus") or "")))
    check("markdown shows practice focus", len(focus) >= 8 and focus in re.sub(r"\s", "", md), focus[:40])
    check("markdown reports talk ratio and question marks",
          re.search(r"78\.3\s*%|0\.783", md) and re.search(r"问号[^\n]{0,12}2|2\s*个?问号|question_marks[^\n]{0,6}2", md))
    check("markdown reports longest monologue 58.1s", "58.1" in md)
    check("markdown states single call is not a performance conclusion", "绩效" in md)
    check("markdown marks transcript-only evidence (no audio listening)", re.search(r"转写", md) and re.search(r"未听|没有听|未核听|未连续听|未做.*听", md))
    print(f"SUMMARY {sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
