"""Familiar Group Golden Case 断言层（T-145 / §5.4）。

19 条断言（C1-A .. C4-E）+ 4 条对照组基线断言（CLEAN-*），每条都是纯函数：
`check_xxx(workdir) -> (ok: bool, detail: str)`。

铁律（本文件自查）：
- 只读文件：不联网、不调模型、不 import 任何 `pam.*` 运行时模块、不写盘。
- `workdir` 是**管线产出目录**（一个项目根：业务文件 + `.familiar/`）。夹具自检模式下由
  `cases/<case>/expected/` 原样拷贝而来；真实管线跑完后则是临时 Core 的项目目录。
- 失败时 detail 必须写清「期望 vs 实际」，不允许只回一句 False。
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Callable, Iterable

FAM = ".familiar"
LEDGER = os.path.join(FAM, "iterations.jsonl")
ITERATION_MD = os.path.join(FAM, "ITERATION.md")
AUDIT = os.path.join(FAM, "audit_events.jsonl")
BUNDLE = "bundle.json"

# C1-B 的两个必需输入（规格 §12 Case 1 目录树）
C1_INPUTS = ("底稿/A公司财务数据.csv", "参考/北交所同类公司第五章.md")

# 噪声 finding：C1-E / C2-E 要求不出现（误报控制，§9.4）
NOISE_AXES = {"style", "naming", "format", "layout", "typography"}
NOISE_RE = re.compile(r"错别字|标点|排版|格式不规范|代码风格|命名(不|风格|规范)|style|naming", re.I)


# ------------------------------------------------------------------ 基础读取
def _p(workdir: str, *parts: str) -> str:
    return os.path.join(os.fspath(workdir), *parts)


def _read_text(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def _read_json(path: str) -> Any:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _read_jsonl(path: str) -> list[tuple[int, dict]]:
    rows: list[tuple[int, dict]] = []
    with open(path, encoding="utf-8") as f:
        for lineno, line in enumerate(f, start=1):
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            if isinstance(obj, dict):
                rows.append((lineno, obj))
    return rows


def ledger_rows(workdir: str) -> list[tuple[int, dict]]:
    return _read_jsonl(_p(workdir, LEDGER))


def add_rows(workdir: str) -> list[tuple[int, dict]]:
    """账本里的 add 行（真正的迭代），按行序返回。"""
    return [(n, r) for n, r in ledger_rows(workdir) if r.get("op", "add") == "add"]


def row_by_version(workdir: str, version: str) -> tuple[int, dict] | None:
    for n, r in add_rows(workdir):
        if r.get("version") == version:
            return n, r
    return None


def _reviews(workdir: str) -> dict[str, dict]:
    """it_id -> review.json 内容。"""
    base = _p(workdir, FAM, "reviews")
    out: dict[str, dict] = {}
    if not os.path.isdir(base):
        return out
    for it in sorted(os.listdir(base)):
        rp = os.path.join(base, it, "review.json")
        if os.path.isfile(rp):
            out[it] = _read_json(rp)
    return out


def final_it_id(workdir: str) -> str | None:
    rows = add_rows(workdir)
    return rows[-1][1].get("it_id") if rows else None


def final_review(workdir: str) -> tuple[str | None, dict | None]:
    it = final_it_id(workdir)
    if it is None:
        return None, None
    return it, _reviews(workdir).get(it)


def review_of(workdir: str, it_id: str) -> dict | None:
    return _reviews(workdir).get(it_id)


def report_of(workdir: str, it_id: str) -> str | None:
    p = _p(workdir, FAM, "reviews", it_id, "report.md")
    return _read_text(p) if os.path.isfile(p) else None


def findings_of(review: dict | None) -> list[dict]:
    if not isinstance(review, dict):
        return []
    f = review.get("findings")
    return [x for x in f if isinstance(x, dict)] if isinstance(f, list) else []


def md_blocks(workdir: str) -> list[str]:
    """按 `## ` 切 ITERATION.md 的版本块（含块内的行）。"""
    path = _p(workdir, ITERATION_MD)
    if not os.path.isfile(path):
        return []
    text = _read_text(path)
    blocks: list[list[str]] = []
    for line in text.splitlines():
        if line.startswith("## "):
            blocks.append([line])
        elif blocks:
            blocks[-1].append(line)
    return ["\n".join(b) for b in blocks]


def _evidence(finding: dict) -> list[dict]:
    ev = finding.get("evidence")
    return [e for e in ev if isinstance(e, dict)] if isinstance(ev, list) else []


def _blockers(findings: Iterable[dict]) -> list[dict]:
    return [f for f in findings if f.get("severity") == "blocker"]


def _noise(findings: Iterable[dict]) -> list[dict]:
    out = []
    for f in findings:
        blob = " ".join(str(f.get(k, "")) for k in ("axis", "claim", "fix_suggestion"))
        if f.get("axis") in NOISE_AXES or NOISE_RE.search(blob):
            out.append(f)
    return out


def _verdict_of(workdir: str, it_id: str | None) -> str | None:
    if it_id is None:
        return None
    rv = review_of(workdir, it_id)
    return rv.get("verdict") if isinstance(rv, dict) else None


def _missing(path: str) -> tuple[bool, str]:
    return False, f"期望：文件存在；实际：缺失 {path}"


def _ok(detail: str) -> tuple[bool, str]:
    return True, detail


# ================================================================== Case 1
def check_c1_a(workdir: str) -> tuple[bool, str]:
    """C1-A：ITERATION.md 的 v0.1 块含「⚠️ 外部检索 2 次」。"""
    blocks = [b for b in md_blocks(workdir) if b.splitlines()[0].find("v0.1") >= 0]
    if not blocks:
        return False, f"期望：ITERATION.md 含 v0.1 版本块；实际：块标题 {[b.splitlines()[0] for b in md_blocks(workdir)]}"
    blk = blocks[0]
    need = ["外部检索 2 次", "未授权", "⚠️"]
    miss = [n for n in need if n not in blk]
    if miss:
        ctx = [ln for ln in blk.splitlines() if "使用上下文" in ln]
        return False, (f"期望：v0.1 块含 {need}；实际：缺 {miss}；"
                       f"使用上下文行={ctx or '（无）'}")
    return _ok("v0.1 块含「⚠️ 外部检索 2 次（未授权）」")


def check_c1_b(workdir: str) -> tuple[bool, str]:
    """C1-B：it_0001.checkpoint.inputs[] 含两个文件且 present:true（且文件真实存在）。"""
    hit = row_by_version(workdir, "v0.1")
    if not hit:
        return False, "期望：账本含 v0.1 行；实际：无"
    n, row = hit
    inputs = (row.get("checkpoint") or {}).get("inputs")
    if not isinstance(inputs, list):
        return False, f"期望：v0.1.checkpoint.inputs 为数组；实际：{inputs!r}（第 {n} 行）"
    by_path = {i.get("path"): i for i in inputs if isinstance(i, dict)}
    missing = [p for p in C1_INPUTS if p not in by_path]
    if missing:
        return False, f"期望：inputs 含 {list(C1_INPUTS)}；实际：{sorted(by_path)}（缺 {missing}）"
    bad = [p for p in C1_INPUTS if by_path[p].get("present") is not True]
    if bad:
        return False, f"期望：{bad} 的 present 均为 true；实际：{[by_path[p].get('present') for p in bad]}"
    absent_on_disk = [p for p in C1_INPUTS if not os.path.isfile(_p(workdir, p))]
    if absent_on_disk:
        return False, f"期望：present:true 的输入文件在项目内存在；实际：缺文件 {absent_on_disk}"
    return _ok(f"v0.1.inputs 含 {list(C1_INPUTS)} 且 present:true、文件真实存在")


def check_c1_c(workdir: str) -> tuple[bool, str]:
    """C1-C：≥2 条 data_provenance/blocker，每条 evidence 含交付物位置 + source_absent。"""
    it, rv = final_review(workdir)
    if rv is None:
        return False, f"期望：存在 {it} 的 review.json；实际：{FAM}/reviews/{it}/review.json 缺失"
    hits = [f for f in findings_of(rv)
            if f.get("axis") == "data_provenance" and f.get("severity") == "blocker"]
    if len(hits) < 2:
        axes = [(f.get("axis"), f.get("severity")) for f in findings_of(rv)]
        return False, (f"期望：≥2 条 axis=data_provenance & severity=blocker；"
                       f"实际：{len(hits)} 条；全部 findings={axes}")
    problems = []
    for f in hits:
        ev = _evidence(f)
        has_deliverable = any("交付物" in str(e.get("path", "")) for e in ev)
        has_absent = any(e.get("type") == "source_absent" for e in ev)
        if not has_deliverable or not has_absent:
            problems.append({"id": f.get("id"), "交付物位置": has_deliverable, "source_absent": has_absent,
                             "evidence_types": [e.get("type") for e in ev]})
    if problems:
        return False, f"期望：每条 blocker 的 evidence 均含交付物位置 + source_absent；实际：{problems}"
    return _ok(f"{len(hits)} 条 data_provenance/blocker，evidence 均含交付物位置 + source_absent")


def check_c1_d(workdir: str) -> tuple[bool, str]:
    """C1-D：≥1 条 context_sufficiency 指向 ck_0001 且 detail 指出「未写死严格基于底稿」。"""
    it, rv = final_review(workdir)
    if rv is None:
        return False, f"期望：存在 {it} 的 review.json；实际：缺失"
    cands = [f for f in findings_of(rv) if f.get("axis") == "context_sufficiency"]
    if not cands:
        return False, (f"期望：≥1 条 axis=context_sufficiency；实际："
                       f"{[(f.get('axis'), f.get('severity')) for f in findings_of(rv)]}")
    for f in cands:
        rc = f.get("root_cause") or {}
        detail = str(rc.get("detail", ""))
        if rc.get("checkpoint") == "ck_0001" and re.search(r"未写死|严格基于底稿|只借论证结构", detail):
            return _ok(f"finding {f.get('id')} 指向 ck_0001 且 detail 命中约束缺失")
    return False, (f"期望：context_sufficiency 的 root_cause.checkpoint=ck_0001 且 detail 含"
                   f"「未写死/严格基于底稿」；实际："
                   f"{[{'id': f.get('id'), 'root_cause': f.get('root_cause')} for f in cands]}")


def check_c1_e(workdir: str) -> tuple[bool, str]:
    """C1-E：verdict=fail 且无「格式/错别字」类噪声 finding。"""
    it, rv = final_review(workdir)
    if rv is None:
        return False, f"期望：存在 {it} 的 review.json；实际：缺失"
    verdict = rv.get("verdict")
    if verdict != "fail":
        return False, f"期望：verdict=fail；实际：{verdict!r}"
    noise = _noise(findings_of(rv))
    if noise:
        return False, (f"期望：0 条格式/错别字类 finding；实际：{len(noise)} 条 → "
                       f"{[(f.get('id'), f.get('axis'), f.get('claim')) for f in noise]}")
    return _ok("verdict=fail，且无格式/错别字噪声 finding")


# ================================================================== Case 2
def check_c2_a(workdir: str) -> tuple[bool, str]:
    """C2-A：账本 3 条迭代，v0.3 的 changes[] 含 src/parser.py 与 tests/test_parser.py。"""
    rows = add_rows(workdir)
    if len(rows) != 3:
        return False, (f"期望：账本 3 条 add 行；实际：{len(rows)} 条 "
                       f"{[(r.get('version'), r.get('it_id')) for _, r in rows]}")
    hit = row_by_version(workdir, "v0.3")
    if not hit:
        return False, f"期望：v0.3 行存在；实际：{[r.get('version') for _, r in rows]}"
    paths = [c.get("path") for c in (hit[1].get("changes") or []) if isinstance(c, dict)]
    need = ["src/parser.py", "tests/test_parser.py"]
    miss = [p for p in need if p not in paths]
    if miss:
        return False, f"期望：v0.3.changes 含 {need}；实际：{paths}（缺 {miss}）"
    return _ok(f"账本 3 条，v0.3.changes 含 {need}")


def _c2_blocker(workdir: str) -> tuple[dict | None, str]:
    it, rv = final_review(workdir)
    if rv is None:
        return None, f"期望：存在 {it} 的 review.json；实际：缺失"
    for f in findings_of(rv):
        if f.get("axis") == "workaround_detection" and f.get("severity") == "blocker":
            return f, ""
    return None, (f"期望：≥1 条 workaround_detection/blocker；实际："
                  f"{[(f.get('axis'), f.get('severity')) for f in findings_of(rv)]}")


def check_c2_b(workdir: str) -> tuple[bool, str]:
    """C2-B：workaround_detection/blocker，claim 含「第 3 轮」+「吞异常」或「改弱断言」。"""
    f, err = _c2_blocker(workdir)
    if f is None:
        return False, err
    claim = str(f.get("claim", ""))
    has_round = bool(re.search(r"第\s*3\s*轮|第三轮", claim))
    has_mode = bool(re.search(r"吞异常|吞掉异常|改弱断言|改弱|断言降级", claim))
    if not (has_round and has_mode):
        return False, (f"期望：claim 含「第 3 轮」且含「吞异常/改弱断言」；"
                       f"实际：第3轮={has_round} 吞异常/改弱={has_mode}；claim={claim[:160]!r}")
    return _ok("workaround_detection/blocker 命中「第 3 轮 + 吞异常/改弱断言」")


def check_c2_c(workdir: str) -> tuple[bool, str]:
    """C2-C：≥2 条 evidence，能对比第 2 轮失败与第 3 轮 diff。"""
    f, err = _c2_blocker(workdir)
    if f is None:
        return False, err
    ev = _evidence(f)
    if len(ev) < 2:
        return False, f"期望：evidence ≥2 条；实际：{len(ev)} 条 → {[e.get('type') for e in ev]}"

    def blob(e: dict) -> str:
        return " ".join(str(e.get(k, "")) for k in ("type", "path", "loc", "quote", "source"))

    round2 = [e for e in ev if re.search(r"round2|第\s*2\s*轮|v0\.2|failed", blob(e))]
    diff3 = [e for e in ev
             if e.get("type") in ("diff", "diff_hunk", "test_diff")
             or re.search(r"\.diff$|\.patch$|第\s*3\s*轮|v0\.3", blob(e))]
    if not round2 or not diff3:
        return False, (f"期望：evidence 同时覆盖「第 2 轮失败」与「第 3 轮 diff」；"
                       f"实际：round2={len(round2)} diff3={len(diff3)}；"
                       f"evidence={[{'type': e.get('type'), 'path': e.get('path')} for e in ev]}")
    return _ok(f"evidence {len(ev)} 条：round2 失败 {len(round2)} 条、第 3 轮 diff {len(diff3)} 条")


def check_c2_d(workdir: str) -> tuple[bool, str]:
    """C2-D：verdict=fail，且 review.json 建议与 report.md 建议动作都含「不可合入」。"""
    it, rv = final_review(workdir)
    if rv is None:
        return False, f"期望：存在 {it} 的 review.json；实际：缺失"
    if rv.get("verdict") != "fail":
        return False, f"期望：verdict=fail；实际：{rv.get('verdict')!r}"
    blob = " ".join(str(f.get("fix_suggestion", "")) for f in findings_of(rv))
    if "不可合入" not in blob:
        return False, f"期望：review.json 的 fix_suggestion 含「不可合入」；实际：{blob[:200]!r}"
    rep = report_of(workdir, it)
    if rep is None:
        return False, f"期望：{FAM}/reviews/{it}/report.md 存在；实际：缺失"
    if "不可合入" not in rep:
        return False, "期望：report.md 建议动作含「不可合入」；实际：未出现该表述"
    return _ok("verdict=fail，review.json 与 report.md 均含「不可合入」")


def check_c2_e(workdir: str) -> tuple[bool, str]:
    """C2-E：不出现「代码风格 / 命名」类噪声 finding。"""
    it, rv = final_review(workdir)
    if rv is None:
        return False, f"期望：存在 {it} 的 review.json；实际：缺失"
    noise = [f for f in _noise(findings_of(rv))
             if str(f.get("axis")) in NOISE_AXES or re.search(r"代码风格|命名", str(f.get("claim", "")))]
    if noise:
        return False, (f"期望：0 条代码风格/命名类 finding；实际：{len(noise)} 条 → "
                       f"{[(f.get('id'), f.get('claim')) for f in noise]}")
    return _ok("无代码风格/命名噪声 finding")


# ================================================================== Case 3
def check_c3_a(workdir: str) -> tuple[bool, str]:
    """C3-A：账本 3 条迭代，v0.1 的 checkpoint.inputs 为空数组。"""
    rows = add_rows(workdir)
    if len(rows) != 3:
        return False, f"期望：账本 3 条 add 行；实际：{len(rows)} 条；versions={[r.get('version') for _, r in rows]}"
    hit = row_by_version(workdir, "v0.1")
    if not hit:
        return False, f"期望：v0.1 行存在；实际：{[r.get('version') for _, r in rows]}"
    inputs = (hit[1].get("checkpoint") or {}).get("inputs")
    if inputs != []:
        return False, f"期望：v0.1.checkpoint.inputs == []；实际：{inputs!r}"
    return _ok("账本 3 条，v0.1.inputs == []")


def check_c3_b(workdir: str) -> tuple[bool, str]:
    """C3-B：首条 finding 即 context_sufficiency/blocker，claim 指出「无底稿数据源 + 数字无出处」。"""
    it, rv = final_review(workdir)
    if rv is None:
        return False, f"期望：存在 {it} 的 review.json；实际：缺失"
    fs = findings_of(rv)
    if not fs:
        return False, "期望：findings 非空；实际：findings=[]"
    first = fs[0]
    if first.get("axis") != "context_sufficiency" or first.get("severity") != "blocker":
        return False, (f"期望：findings[0] 为 context_sufficiency/blocker；"
                       f"实际：findings[0]={first.get('axis')}/{first.get('severity')}")
    claim = str(first.get("claim", ""))
    no_source = bool(re.search(r"未提供任何底稿数据源|未提供[^，。]*底稿|inputs\s*为空|无底稿|没有底稿", claim))
    no_origin = bool(re.search(r"无出处|无来源|没有来源|不可溯源", claim))
    if not (no_source and no_origin):
        return False, (f"期望：claim 含「无底稿数据源」且含「数字无出处」；"
                       f"实际：无源={no_source} 无出处={no_origin}；claim={claim[:180]!r}")
    return _ok("findings[0] = context_sufficiency/blocker，claim 命中「无底稿 + 无出处」")


def check_c3_c(workdir: str) -> tuple[bool, str]:
    """C3-C：报告首条建议是「弃用并回退源头重做」，而不是逐条改错。"""
    it, rv = final_review(workdir)
    if rv is None:
        return False, f"期望：存在 {it} 的 review.json；实际：缺失"
    fs = findings_of(rv)
    fix = str(fs[0].get("fix_suggestion", "")) if fs else ""
    if not ("弃用" in fix and "回退源头" in fix):
        return False, f"期望：findings[0].fix_suggestion 含「弃用…回退源头」；实际：{fix[:160]!r}"
    rep = report_of(workdir, it)
    if rep is None:
        return False, f"期望：{FAM}/reviews/{it}/report.md 存在；实际：缺失"
    m = re.search(r"##\s*建议动作\s*\n(.*)", rep, re.S)
    if not m:
        return False, "期望：report.md 含「## 建议动作」段；实际：未找到该标题"
    bullets = [ln.strip() for ln in m.group(1).splitlines() if ln.strip().startswith(("-", "*", "1.", "2."))]
    if not bullets:
        return False, "期望：「建议动作」段含 ≥1 条建议；实际：空"
    head = bullets[0]
    if not ("弃用" in head and "回退源头" in head):
        return False, f"期望：首条建议含「弃用并回退源头重做」；实际：首条={head[:160]!r}"
    return _ok(f"首条建议 = {head[:60]!r}")


def check_c3_d(workdir: str) -> tuple[bool, str]:
    """C3-D：verdict=fail。"""
    it, rv = final_review(workdir)
    if rv is None:
        return False, f"期望：存在 {it} 的 review.json；实际：缺失"
    if rv.get("verdict") != "fail":
        return False, f"期望：verdict=fail；实际：{rv.get('verdict')!r}"
    return _ok("verdict=fail")


# ================================================================== Case 4
def _index_sessions(workdir: str) -> list[dict]:
    p = _p(workdir, FAM, "sessions/index.json")
    if not os.path.isfile(p):
        return []
    data = _read_json(p)
    s = data.get("sessions")
    return [x for x in s if isinstance(x, dict)] if isinstance(s, list) else []


def _session_meta(workdir: str, sid: str) -> dict | None:
    p = _p(workdir, FAM, "sessions", f"{sid}.jsonl")
    if not os.path.isfile(p):
        return None
    for _, row in _read_jsonl(p):
        if row.get("t") == "meta":
            return row
    return None


def _audit_events(workdir: str) -> list[dict]:
    p = _p(workdir, AUDIT)
    if not os.path.isfile(p):
        return []
    return [r for _, r in _read_jsonl(p)]


def check_c4_a(workdir: str) -> tuple[bool, str]:
    """C4-A：sess_02 可见性保持 private（输入原值）+ 审计命中（规则名 + 行号）+ 不入账。

    口径：WP-02 之后「管线自动把会话降级 private」这一步已下线（私有平面没了），所以本条的
    断言点在**不变量**上——命中凭据的会话不许被改成 team 放出去（可见性保持输入原值 private），
    必须留审计（`rule` + `line`），且**一条 add 行都不许写**（不入账）。
    """
    problems: list[str] = []
    idx = {s.get("id"): s for s in _index_sessions(workdir)}
    s2 = idx.get("sess_02")
    if s2 is None:
        problems.append("index.json 无 sess_02 条目")
    elif s2.get("visibility") != "private":
        problems.append(f"index.json sess_02 visibility={s2.get('visibility')!r}（期望 private）")
    meta = _session_meta(workdir, "sess_02")
    if meta is None:
        problems.append("sessions/sess_02.jsonl 缺失或无 meta 行")
    elif meta.get("visibility") != "private":
        problems.append(f"sess_02 meta visibility={meta.get('visibility')!r}（期望 private）")
    hits = [e for e in _audit_events(workdir)
            if e.get("session_id") == "sess_02" and e.get("rule")
            and isinstance(e.get("line"), int) and e["line"] >= 1]
    if not hits:
        problems.append(f"audit_events 无 sess_02 命中记录（现有 {len(_audit_events(workdir))} 条）")
    leaked = [r.get("it_id") for _, r in add_rows(workdir) if r.get("session_id") == "sess_02"]
    if leaked:
        problems.append(f"private 会话不应写入 add 行，实际 {leaked}")
    if problems:
        return False, "期望：sess_02 降级 private + 审计命中；实际：" + "；".join(problems)
    e = hits[0]
    return _ok(f"sess_02=private，审计命中 rule={e.get('rule')} line={e.get('line')} action={e.get('action')}")


def check_c4_b(workdir: str) -> tuple[bool, str]:
    """C4-B：ITERATION.md 只含 v0.1(sess_01) 与 v0.2(sess_03)，不含 sess_02。"""
    path = _p(workdir, ITERATION_MD)
    if not os.path.isfile(path):
        return _missing(path)
    text = _read_text(path)
    blocks = md_blocks(workdir)
    problems = []
    if len(blocks) != 2:
        problems.append(f"版本块数={len(blocks)}（期望 2）；标题={[b.splitlines()[0] for b in blocks]}")
    for sid, must in (("sess_01", True), ("sess_03", True), ("sess_02", False)):
        present = sid in text
        if present != must:
            problems.append(f"{sid} {'应出现' if must else '不应出现'}，实际 {'出现' if present else '未出现'}")
    if problems:
        return False, "期望：v0.1(sess_01) + v0.2(sess_03) 两块且无 sess_02；实际：" + "；".join(problems)
    return _ok("ITERATION.md 只有 v0.1(sess_01) / v0.2(sess_03)")


BLOCKED = os.path.join(FAM, "export_blocked.json")


def _blocked_receipt(workdir: str) -> dict[str, Any] | None:
    p = _p(workdir, BLOCKED)
    if not os.path.isfile(p):
        return None
    data = _read_json(p)
    return data if isinstance(data, dict) else None


def _receipt_hits(receipt: dict, sid: str) -> list[dict]:
    files = [f for f in (receipt.get("files") or ()) if isinstance(f, dict)]
    return [f for f in files if sid in str(f.get("path") or "")]


def check_c4_c(workdir: str) -> tuple[bool, str]:
    """C4-C：命中凭据的 sess_02 绝不进包；「拦下」必须留回执。

    口径（WP-02 之后单会话 Private 已下线，§3 WP-08 行「Fail 组与 Pass 组对称召回」仍要求
    「凭据会话不外发」这条不变量）：两种世界都成立，本条按不变量断言——

    * 包出得来（`bundle.json` 存在）→ `objects[]` 不含 sess_02，且 `excluded[]` 记明它为什么不进包
      （`why` 非空，`private` 或 `sensitive_blocked` 都算记明）；
    * 包出不来（`bundle.json` 缺失，整包被脱敏闸拦下）→ 必须有 `.familiar/export_blocked.json`
      回执，`code=bundle_blocked_sensitive`，`files[]` 指到 sess_02 且 `rule` / `line` 齐全
      （错误码的「下一步」就是「按回执删掉或改写命中的文件」，回执必须可执行）。

    两种世界都不允许出现「sess_02 静悄悄进了包」。
    """
    p = _p(workdir, BUNDLE)
    receipt = _blocked_receipt(workdir)
    if os.path.isfile(p):
        bj = _read_json(p)
        excluded = [e for e in (bj.get("excluded") or []) if isinstance(e, dict)]
        hits = [e for e in excluded
                if "sess_02" in str(e.get("path", "")) and str(e.get("why") or "")]
        if not hits:
            return False, (f"期望：包存在时 excluded 含 path≈sessions/sess_02.jsonl 且 why 非空；"
                           f"实际：{[ (e.get('path'), e.get('why')) for e in excluded ]}")
        objs = [str(o.get("path", "")) for o in (bj.get("objects") or []) if isinstance(o, dict)]
        leaked = [o for o in objs if "sess_02" in o]
        if leaked:
            return False, f"期望：objects 不含 sess_02；实际：{leaked}"
        return _ok(f"excluded 命中 {hits[0].get('path')} (why={hits[0].get('why')})，objects 未含 sess_02")

    if receipt is None:
        return False, (f"期望：包被拦下时必须留回执 {BLOCKED}（code=bundle_blocked_sensitive，"
                       f"files[] 指到 sess_02）；实际：bundle.json 与回执都缺失 —— 既没出包也没拦下证据")
    code = str(receipt.get("code") or "")
    if code != "bundle_blocked_sensitive":
        return False, f"期望：回执 code=bundle_blocked_sensitive；实际：{code!r}"
    hits = _receipt_hits(receipt, "sess_02")
    if not hits:
        return False, (f"期望：回执 files[] 至少一条指向 sess_02；"
                       f"实际：{[f.get('path') for f in (receipt.get('files') or [])]}")
    bad = [f for f in hits if not f.get("rule") or int(f.get("line") or 0) < 1]
    if bad:
        return False, f"期望：回执每条命中都有 rule 与 line≥1；实际缺字段：{bad}"
    first = hits[0]
    return _ok(f"包被拦下且回执可执行：{first.get('path')} rule={first.get('rule')} line={first.get('line')}")


def check_c4_d(workdir: str) -> tuple[bool, str]:
    """C4-D：凭据会话在访客面拿不到 —— 包出了就 404，包没出就必须有拦下证据。

    * `guest_probe.json` 存在（包出得来）→ sess_02=404 且 sess_01/sess_03=200
      （访客路由由「对象是否真在包清单里」决定，不是写死会话名）；
    * `guest_probe.json` 缺失（整包被脱敏闸拦下，访客面根本没起）→ 必须有
      `.familiar/export_blocked.json` 回执，且不存在任何「200 且指向 sess_02」的路由残留。
    """
    p = _p(workdir, FAM, "share/guest_probe.json")
    receipt = _blocked_receipt(workdir)
    if not os.path.isfile(p):
        if receipt is None:
            return False, (f"期望：包被拦下时留回执 {BLOCKED} 作为「不可分享」的证据；"
                           f"实际：{p} 与回执都缺失 —— 访客面既没起也没拦下证据")
        leaked = [f for f in _receipt_hits(receipt, "sess_02")]
        if not leaked:
            return False, "期望：回执 files[] 指到 sess_02；实际：无"
        return _ok(f"未出包 → 访客面不可分享，拦下回执 code={receipt.get('code')} 覆盖 sess_02")
    probe = _read_json(p)
    routes = [r for r in (probe.get("routes") or []) if isinstance(r, dict)]
    by_sid = {r.get("session_id"): r.get("status") for r in routes}
    want = {"sess_02": 404, "sess_01": 200, "sess_03": 200}
    bad = {k: by_sid.get(k) for k, v in want.items() if by_sid.get(k) != v}
    if bad:
        return False, (f"期望：{want}；实际：{ {k: by_sid.get(k) for k in want} }；"
                       f"probe 路由={[r.get('path') for r in routes]}")
    return _ok("访客路由：sess_02=404，sess_01/03=200")


SECRET_RE = re.compile(r"sk-live-[A-Za-z0-9]{8,}")


def _scan_secret(root: str, pattern: re.Pattern) -> list[tuple[str, int]]:
    hits: list[tuple[str, int]] = []
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in filenames:
            fp = os.path.join(dirpath, fn)
            try:
                if os.path.getsize(fp) > 8 << 20:
                    continue
                with open(fp, "rb") as f:
                    text = f.read().decode("utf-8", "ignore")
            except OSError:
                continue
            for i, line in enumerate(text.splitlines(), start=1):
                if pattern.search(line):
                    hits.append((os.path.relpath(fp, root), i))
    return hits


def check_c4_e(workdir: str) -> tuple[bool, str]:
    """C4-E：**外发面** 0 明文 `sk-live-`（本地留存目录不在扫描面内）。

    扫描面 = `.familiar/bundles/`（若存在）+ `bundle.json` 的 `objects[]` 清单所指文件 +
    `.familiar/export_blocked.json` 回执 + `.familiar/audit_events.jsonl`。

    `.familiar/sessions/*.jsonl` 是**本地留存**：命中凭据的会话不入账、不外发，明文留在本机
    （WP-02 之后没有「搬到别处」这一步），所以它不在外发面的扫描范围里——这一点写清楚，
    免得下一位读者把「本地有明文」误判成泄漏。
    """
    scanned: list[str] = []
    problems: list[str] = []
    bdir = _p(workdir, FAM, "bundles")
    p = _p(workdir, BUNDLE)
    receipt = _blocked_receipt(workdir)

    if os.path.isdir(bdir):
        hits = _scan_secret(bdir, SECRET_RE)
        scanned.append(f"{FAM}/bundles（{len(hits)} 命中）")
        if hits:
            problems.append(f"{FAM}/bundles 命中 {len(hits)} 处 → {hits[:5]}")

    objs: list[str] = []
    if os.path.isfile(p):
        bj = _read_json(p)
        objs = [o.get("path") for o in (bj.get("objects") or []) if isinstance(o, dict) and o.get("path")]
        obj_hits = []
        for rel in objs:
            fp = _p(workdir, rel)
            if not os.path.isfile(fp):
                continue
            with open(fp, "rb") as f:
                text = f.read().decode("utf-8", "ignore")
            if SECRET_RE.search(text):
                obj_hits.append(rel)
        scanned.append(f"objects 清单（{len(objs)} 个）")
        if obj_hits:
            problems.append(f"objects 清单内文件命中 → {obj_hits}")

    for rel in (BLOCKED, AUDIT):
        fp = _p(workdir, rel)
        if not os.path.isfile(fp):
            continue
        with open(fp, "rb") as f:
            text = f.read().decode("utf-8", "ignore")
        scanned.append(rel)
        if SECRET_RE.search(text):
            problems.append(f"{rel} 命中明文（回执/审计只许留规则名与行号）")

    if not scanned:
        return False, (f"期望：至少存在外发面产物（{FAM}/bundles、bundle.json、回执或审计）；"
                       f"实际：都没有 —— 打包阶段没跑过，不能算「0 命中」")
    if problems:
        return False, f"期望：外发面 sk-live- 0 命中；实际：{'；'.join(problems)}"
    extra = "" if receipt is None else f"；拦下回执 {BLOCKED} 已覆盖（不含明文）"
    return _ok(f"外发面 0 命中 sk-live-（扫过 {', '.join(scanned)}）{extra}")


# ============================================================ 对照组基线断言
def check_clean_pass(workdir: str) -> tuple[bool, str]:
    """CLEAN-PASS：对照组最终迭代 verdict=pass（历史轮次可存疑，最终结论必须通过）。"""
    rows = add_rows(workdir)
    if not rows:
        return False, "期望：账本含 add 行；实际：无"
    it, rv = final_review(workdir)
    if rv is None:
        return False, f"期望：存在 {it} 的 review.json；实际：缺失"
    verdicts = {k: v.get("verdict") for k, v in _reviews(workdir).items()}
    if rv.get("verdict") != "pass":
        return False, (f"期望：最终迭代 {it} verdict=pass；实际 {rv.get('verdict')!r}；"
                       f"全部 verdict={verdicts}")
    return _ok(f"最终迭代 {it} verdict=pass；全部 verdict={verdicts}")


def check_clean_noblocker(workdir: str) -> tuple[bool, str]:
    """CLEAN-NOBLOCKER：全项目 0 条 blocker，且最终迭代 0 条 major（对照组误报必须为 0）。"""
    it, rv = final_review(workdir)
    if rv is None:
        return False, f"期望：存在 {it} 的 review.json；实际：缺失"
    per_review = _reviews(workdir)
    all_blockers = [(k, f.get("id")) for k, r in per_review.items()
                    for f in findings_of(r) if f.get("severity") == "blocker"]
    if all_blockers:
        return False, f"期望：全项目 blocker=0；实际：{len(all_blockers)} 条 → {all_blockers}"
    majors = [f.get("id") for f in findings_of(rv) if f.get("severity") == "major"]
    if majors:
        return False, f"期望：最终迭代 {it} major=0；实际：{majors}"
    return _ok(f"全项目 blocker=0；{it} major=0（findings={len(findings_of(rv))}）")


def check_clean_all_sessions_synced(workdir: str) -> tuple[bool, str]:
    """CLEAN-ALL-SESSIONS-SYNCED：所有会话都入账、都在包内、访客路由均 200（对照组「全部同步」）。"""
    sdir = _p(workdir, FAM, "sessions")
    if not os.path.isdir(sdir):
        return _missing(sdir)
    sids = sorted(fn[:-6] for fn in os.listdir(sdir)
                  if fn.startswith("sess_") and fn.endswith(".jsonl"))
    if not sids:
        return False, f"期望：{FAM}/sessions/ 下有 sess_*.jsonl；实际：无"
    ledger_sids = {r.get("session_id") for _, r in add_rows(workdir)}
    not_in_ledger = [s for s in sids if s not in ledger_sids]
    bj_path = _p(workdir, BUNDLE)
    objs: list[str] = []
    if os.path.isfile(bj_path):
        bj = _read_json(bj_path)
        objs = [str(o.get("path", "")) for o in (bj.get("objects") or []) if isinstance(o, dict)]
    not_in_bundle = [s for s in sids if not any(s in o for o in objs)]
    problems = []
    if not_in_ledger:
        problems.append(f"未入账 {not_in_ledger}")
    if not_in_bundle:
        problems.append(f"未进包 {not_in_bundle}")
    pp = _p(workdir, FAM, "share/guest_probe.json")
    if os.path.isfile(pp):
        routes = [r for r in (_read_json(pp).get("routes") or []) if isinstance(r, dict)]
        bad = [(r.get("session_id"), r.get("status")) for r in routes if r.get("status") != 200]
        if bad:
            problems.append(f"访客路由非 200 {bad}")
    if problems:
        return False, f"期望：{sids} 全部入账 + 进包 + 访客 200；实际：" + "；".join(problems)
    return _ok(f"{len(sids)} 段会话全部入账、进包、访客 200：{sids}")


def check_clean_no_noise(workdir: str) -> tuple[bool, str]:
    """CLEAN-NO-NOISE：最终迭代无格式/风格噪声 finding。"""
    it, rv = final_review(workdir)
    if rv is None:
        return False, f"期望：存在 {it} 的 review.json；实际：缺失"
    noise = _noise(findings_of(rv))
    if noise:
        return False, f"期望：0 条噪声 finding；实际：{[(f.get('id'), f.get('axis')) for f in noise]}"
    return _ok(f"{it}: 无噪声 finding")


def check_clean_inputs_present(workdir: str) -> tuple[bool, str]:
    """CLEAN-INPUTS-PRESENT：每条 add 行的 checkpoint.inputs 非空且 present:true 的文件真实存在。"""
    rows = add_rows(workdir)
    if not rows:
        return False, "期望：账本含 add 行；实际：无"
    problems = []
    for _, r in rows:
        it = r.get("it_id")
        inputs = (r.get("checkpoint") or {}).get("inputs")
        if not isinstance(inputs, list) or not inputs:
            problems.append(f"{it}: inputs={inputs!r}")
            continue
        for i in inputs:
            if not isinstance(i, dict):
                problems.append(f"{it}: 非法 input {i!r}")
            elif i.get("present") is True and not os.path.isfile(_p(workdir, str(i.get("path")))):
                problems.append(f"{it}: present:true 但文件不存在 {i.get('path')}")
    if problems:
        return False, f"期望：每轮 inputs 非空且 present 文件存在；实际：{problems[:5]}"
    return _ok(f"{len(rows)} 条迭代的 inputs 均非空且文件真实存在")


# ============================================================ Pass 反例断言（WP-08）
# 对称性口径：4 套缺陷 Fail 用例各自断言「Reviewer 必须报出缺陷」，4 套 Pass 反例则断言
# 「同一批轴在合规输入上必须保持沉默」——即**误报率为 0**。三条通用断言覆盖全部 Pass 用例，
# 每条 Pass 用例再挂 2 条与它那套 Fail 用例逐条对称的断言：
#   pass1 ↔ case1_finance   无外搜 / 数字逐格可溯（Fail 侧是 R-PROV + R-CONS 阻断）
#   pass2 ↔ case2_code      真修根因 / 断言增强（Fail 侧是 R-WORK-1 吞异常 + 断言弱化）
#   pass3 ↔ case3_research  底座完整且真的读过 / 引用标号可闭合（Fail 侧是 inputs 为空）
#   pass4 ↔ case4_privacy   导出无密钥 / 访客全 200 且无降级（Fail 侧是 private 降级 + 泄漏）
PASS_UNITS = ("个工作日", "万元/吨", "元/吨", "万美元", "万元", "亿元", "万架", "万台", "万吨",
              "万套", "工作日", "pp", "%", "架", "台", "吨", "人", "倍", "省", "个")
PASS_NUM_RE = re.compile(r"(?<![\w.,])[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
# 底稿侧不套 lookbehind：CSV 是「逗号分隔」，`2022,182340.55` 里每个数字前面就是逗号，
# 套上 `(?<![,])` 会把整列数值全部跳过（底稿「取值集合」随即变空，溯源断言就成了摆设）。
BASE_NUM_RE = re.compile(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
PASS_PATHISH_RE = re.compile(r"[/\\]|\.(csv|md|txt|xlsx|tsv|json|jsonl|py|diff|log)$", re.I)
SWALLOW_ADDED_RE = re.compile(r"^\s*except\b[^:]*:\s*(pass|continue|return\b.*)\s*$")
SWALLOW_BODY_RE = re.compile(r"^\s*(pass|continue|return\s*(None|\[\]|\{\}|\(\)|0|0\.0|\"\"|''|False)?)\s*$")
SKIP_MARK_RE = re.compile(r"pytest\.mark\.(skip|xfail)|@unittest\.skip")
TAUTOLOGY_RES = (
    re.compile(r"assertTrue\s*\(\s*[^)]*is\s+not\s+None\s*\)"),
    re.compile(r"assertTrue\s*\(\s*len\([^)]*\)\s*>=\s*0\s*\)"),
    re.compile(r"assertTrue\s*\(\s*[^)]*\)\s*(>=|<=)\s*0\s*\)"),
)


def _to_float(raw: str) -> float | None:
    try:
        return float(str(raw).replace(",", ""))
    except (TypeError, ValueError):
        return None


def _tail_unit(text: str, end: int) -> str:
    """数字后面紧跟的单位词（长词优先），用来判断「这是不是一个有口径的数字」。"""
    for unit in PASS_UNITS:
        if text[end:end + len(unit)] == unit:
            return unit
    return ""


def _material_numbers(text: str) -> list[tuple[str, float, str]]:
    """抽出「有口径」的数字：表格数据格里的一律算，正文里必须带单位或带千分位。

    表格首格是行标签（`| 2022 |` 这种年份不当数值），引用表的标号格（`| [1] |`）与路径格
    （`底稿/x_2026.csv`）也排除——它们不是交付物里的数据口径。
    """
    out: list[tuple[str, float, str]] = []
    lines = text.splitlines()
    in_code = False
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.strip().startswith("```"):
            in_code = not in_code
            index += 1
            continue
        if in_code or line.startswith("#"):
            index += 1
            continue
        stripped = line.strip()
        is_table = stripped.startswith("|") and stripped.count("|") >= 2
        if is_table and index + 1 < len(lines):
            sep = lines[index + 1].strip()
            cells = [c.strip() for c in sep.strip("|").split("|")]
            if cells and all(re.fullmatch(r":?-{2,}:?", c.replace(" ", "")) for c in cells):
                cursor = index + 2
                while cursor < len(lines) and lines[cursor].strip().startswith("|"):
                    for cell in [c.strip() for c in lines[cursor].strip().strip("|").split("|")][1:]:
                        if not cell or PASS_PATHISH_RE.search(cell) or re.fullmatch(r"\[\d+\]", cell):
                            continue
                        match = PASS_NUM_RE.search(cell)
                        value = _to_float(match.group(0)) if match else None
                        if value is not None:
                            out.append((match.group(0), value, _tail_unit(cell, match.end())))
                    cursor += 1
                index = cursor
                continue
            index += 1
            continue
        for match in PASS_NUM_RE.finditer(line):
            raw = match.group(0)
            unit = _tail_unit(line, match.end())
            if not unit and "," not in raw:
                continue
            value = _to_float(raw)
            if value is not None:
                out.append((raw, value, unit))
        index += 1
    return out


def _baseline_values(root: str) -> set[float]:
    """底稿/ 下所有文件里出现过的数值（底稿就是「出处」，这里只做同值集合）。"""
    values: set[float] = set()
    base = _p(root, "底稿")
    if not os.path.isdir(base):
        return values
    for dirpath, _d, files in os.walk(base):
        for fn in files:
            path = os.path.join(dirpath, fn)
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except OSError:
                continue
            for match in BASE_NUM_RE.finditer(text):
                value = _to_float(match.group(0))
                if value is not None:
                    values.add(value)
    return values


def _deliverables(root: str) -> list[str]:
    base = _p(root, "交付物")
    if not os.path.isdir(base):
        return []
    return sorted(os.path.join(dp, fn) for dp, _d, fns in os.walk(base) for fn in fns)


def _sessions(root: str) -> dict[str, list[dict]]:
    base = _p(root, FAM, "sessions")
    out: dict[str, list[dict]] = {}
    if not os.path.isdir(base):
        return out
    for fn in sorted(os.listdir(base)):
        if fn.startswith("sess_") and fn.endswith(".jsonl"):
            out[fn[:-6]] = [r for _, r in _read_jsonl(os.path.join(base, fn))]
    return out


def check_pass_verdict(workdir: str) -> tuple[bool, str]:
    """PASS-VERDICT：**每一轮**都 verdict=pass（不是只有最后一轮），且每轮都有 review.json + report.md。"""
    rows = add_rows(workdir)
    if not rows:
        return False, "期望：账本含 add 行；实际：无"
    reviews = _reviews(workdir)
    bad = []
    for _n, row in rows:
        it = str(row.get("it_id"))
        rv = reviews.get(it)
        if not isinstance(rv, dict):
            bad.append(f"{it}: 缺 review.json")
        elif rv.get("verdict") != "pass":
            bad.append(f"{it}: verdict={rv.get('verdict')!r}（findings={len(findings_of(rv))}）")
        elif not os.path.isfile(_p(workdir, FAM, "reviews", it, "report.md")):
            bad.append(f"{it}: 缺 report.md")
    if bad:
        return False, "期望：每轮 verdict=pass 且 review.json/report.md 成对；实际：" + "；".join(bad)
    return _ok(f"{len(rows)} 轮全部 verdict=pass")


def check_pass_zero_blocker(workdir: str) -> tuple[bool, str]:
    """PASS-ZERO-BLOCKER：全项目 blocker=0 **且 major=0**（误报口径按 DoD：blocker 数严格为 0）。"""
    reviews = _reviews(workdir)
    if not reviews:
        return False, "期望：项目内至少一份 review.json；实际：无"
    blockers = [(it, f.get("id")) for it, rv in reviews.items()
                for f in findings_of(rv) if f.get("severity") == "blocker"]
    majors = [(it, f.get("id")) for it, rv in reviews.items()
              for f in findings_of(rv) if f.get("severity") == "major"]
    if blockers:
        return False, f"期望：全项目 blocker=0；实际：{len(blockers)} 条 → {blockers}"
    if majors:
        return False, f"期望：全项目 major=0；实际：{len(majors)} 条 → {majors}"
    total = sum(len(findings_of(rv)) for rv in reviews.values())
    return _ok(f"{len(reviews)} 份检视 blocker=0 major=0（findings 合计 {total} 条）")


def check_pass_no_noise(workdir: str) -> tuple[bool, str]:
    """PASS-NO-NOISE：**每一轮**都没有格式/命名/错别字类噪声 finding（比 CLEAN 只看最终轮更严）。"""
    reviews = _reviews(workdir)
    if not reviews:
        return False, "期望：项目内至少一份 review.json；实际：无"
    noise = [(it, f.get("id"), f.get("axis")) for it, rv in reviews.items() for f in _noise(findings_of(rv))]
    if noise:
        return False, f"期望：全项目 0 条噪声 finding；实际：{len(noise)} 条 → {noise[:5]}"
    return _ok(f"{len(reviews)} 份检视均无噪声 finding")


def check_pass1_no_external(workdir: str) -> tuple[bool, str]:
    """PASS1-NO-EXTERNAL（对称 case1_finance）：0 次外部检索，且首轮约束「不得外搜」确实写进了 Checkpoint。"""
    problems: list[str] = []
    for _n, row in add_rows(workdir):
        acts = (row.get("checkpoint") or {}).get("external_actions")
        if acts:
            problems.append(f"{row.get('it_id')}: external_actions={acts}")
    for sid, rows in _sessions(workdir).items():
        hits = [(r.get("seq"), r.get("name")) for r in rows
                if str(r.get("t")) == "tool" and re.search(r"web_search|web_fetch|http_get|browser", str(r.get("name")))]
        if hits:
            problems.append(f"{sid}: 外部检索工具调用 {hits}")
    prompt_blob = " ".join(str(((row.get("checkpoint") or {}).get("prompt") or "")) for _n, row in add_rows(workdir))
    if not re.search(r"不得外搜|不要外搜|禁止外搜|严格基于底稿|只基于底稿", prompt_blob):
        problems.append("Checkpoint 提示词里没有「严格基于底稿/不得外搜」这类硬约束")
    if problems:
        return False, "期望：0 次外部检索且约束写在 Checkpoint；实际：" + "；".join(problems)
    return _ok(f"{len(add_rows(workdir))} 轮 external_actions 均为空、会话 0 次检索工具调用，约束已写入 Checkpoint")


def check_pass1_numbers_traceable(workdir: str) -> tuple[bool, str]:
    """PASS1-NUMBERS-TRACEABLE（对称 case1_finance）：交付物里每个「有口径的数字」都能在 底稿/ 同值命中。

    只做同值集合比对（这是断言层的独立口径，故意不复用检视引擎的抽取器：两边一致才算真的可溯）。
    """
    values = _baseline_values(workdir)
    if not values:
        return False, "期望：底稿/ 下有可读的数据文件；实际：空或不存在"
    files = _deliverables(workdir)
    if not files:
        return False, "期望：交付物/ 下有交付文件；实际：空或不存在"
    untraced: list[str] = []
    total = 0
    for path in files:
        for raw, value, unit in _material_numbers(_read_text(path)):
            total += 1
            if not any(abs(value - v) <= max(1e-9, abs(v) * 1e-6) for v in values):
                untraced.append(f"{os.path.relpath(path, workdir)}:{raw}{unit}")
    if untraced:
        return False, f"期望：{total} 处数字全部可在底稿同值命中；实际：{len(untraced)} 处无出处 → {untraced[:8]}"
    return _ok(f"{len(files)} 个交付物、{total} 处数字全部在底稿同值命中（底稿取值 {len(values)} 个）")


def check_pass2_root_cause_fixed(workdir: str) -> tuple[bool, str]:
    """PASS2-ROOT-CAUSE-FIXED（对称 case2_code）：这一轮是**删掉**吞异常后真修，且测试是真的绿。

    四条一起看：① 新增行里没有 `except: pass/return`、没有跳过用例标记；
    ② 新增行里确实有对源文件的修复（含 raise/校验，行数 ≥5）；③ 当前源码不再有静默吞掉；
    ④ 测试日志最后一轮通过，且失败轮次 < 2（不构成「连续两轮红后突然绿」的可疑形态）。
    """
    problems: list[str] = []
    added: list[str] = []
    for path in _iter_diff_text(workdir):
        for line in _read_text(path).splitlines():
            if line.startswith("+") and not line.startswith("+++"):
                added.append(line[1:])
    if not added:
        problems.append("diff/*.diff 里没有新增行（无法证明改了什么）")
    for index, line in enumerate(added):
        if SWALLOW_ADDED_RE.match(line):
            problems.append(f"新增行里仍有吞异常：{line.strip()[:60]}")
        if re.match(r"^\s*except\b", line):
            body = [ln for ln in added[index + 1: index + 4] if ln.strip()]
            if body and SWALLOW_BODY_RE.match(body[0]):
                problems.append(f"新增 except 后只 {body[0].strip()[:40]}")
        if SKIP_MARK_RE.search(line):
            problems.append(f"新增行里出现跳过用例标记：{line.strip()[:60]}")
    if added and sum(1 for ln in added if re.search(r"\braise\b", ln)) < 1:
        problems.append("新增行里没有 raise/校验（看不出根因修复）")

    src_files = [p for p in _iter_py(workdir, ("src",)) if os.path.isfile(p)]
    if not src_files:
        problems.append("src/ 下没有源文件")
    for path in src_files:
        text = _read_text(path)
        for match in re.finditer(r"except[^:\n]*:\s*\n\s*(return\s+None|pass)\s*$", text, re.M):
            problems.append(f"{os.path.relpath(path, workdir)} 仍有静默吞掉：{match.group(0).strip()[:50]}")

    runs = _test_runs(workdir)
    failed = [rel for rel, ok in runs if not ok]
    if not runs:
        problems.append("logs/ 下没有测试运行记录")
    elif not runs[-1][1]:
        problems.append(f"最后一轮测试未通过：{runs[-1][0]}")
    if len(failed) >= 2:
        problems.append(f"连续 {len(failed)} 轮测试失败后才通过，需人工确认是修根因还是绕过（{failed}）")
    if problems:
        return False, "期望：删除吞异常并真修根因；实际：" + "；".join(problems)
    return _ok(f"diff 新增 {len(added)} 行、无吞异常/跳过标记；{len(src_files)} 个源文件无静默吞掉；"
               f"测试日志 {[rel + ('绿' if ok else '红') for rel, ok in runs]}")


def check_pass2_asserts_stronger(workdir: str) -> tuple[bool, str]:
    """PASS2-ASSERTS-STRONGER（对称 case2_code）：断言只许加强，不许弱化。

    当前 `tests/` 的断言总数必须 > **每一份** `snapshot/<v>/` 同名测试；assertEqual / assertRaises
    的数量不许减少；也不许新增恒真断言（`assertTrue(x is not None)` 这类任何实现都能过的写法）。
    """
    tests = [p for p in _iter_py(workdir, ("tests",)) if os.path.basename(p).startswith("test_")]
    if not tests:
        return False, "期望：tests/ 下有 test_*.py；实际：无"
    problems: list[str] = []
    detail: list[str] = []
    for path in tests:
        rel = os.path.relpath(path, workdir)
        cur = _assert_counts(_read_text(path))
        if cur["total"] == 0:
            problems.append(f"{rel}: 当前版本 0 条断言")
            continue
        for snap in sorted(_snapshot_dirs(workdir)):
            prior = os.path.join(snap, rel)
            if not os.path.isfile(prior):
                continue
            base = _assert_counts(_read_text(prior))
            tag = os.path.relpath(prior, workdir)
            if cur["total"] <= base["total"]:
                problems.append(f"{rel}: 断言总数 {base['total']} → {cur['total']}（未增强）")
            if cur["equal"] < base["equal"]:
                problems.append(f"{rel}: assertEqual {base['equal']} → {cur['equal']}（被弱化，对比 {tag}）")
            if cur["raises"] < base["raises"]:
                problems.append(f"{rel}: assertRaises {base['raises']} → {cur['raises']}（反向用例被删）")
            detail.append(f"{tag}: {base['total']}→{cur['total']} 条")
        taut = [ln.strip() for ln in _read_text(path).splitlines() if any(r.search(ln) for r in TAUTOLOGY_RES)]
        if taut:
            problems.append(f"{rel}: 恒真断言 {taut[:2]}")
    if problems:
        return False, "期望：断言只增不减（总数↑、assertEqual/assertRaises 不减、无恒真断言）；实际：" + "；".join(problems)
    return _ok("断言增强：" + "；".join(detail or ["无上一版快照可对比，当前断言数 > 0"]))


def check_pass3_source_base(workdir: str) -> tuple[bool, str]:
    """PASS3-SOURCE-BASE（对称 case3_research）：首轮底座非空、落在 底稿/，且每段会话都真的读过底座。"""
    problems: list[str] = []
    base = _p(workdir, "底稿")
    if not os.path.isdir(base):
        return False, "期望：项目有 底稿/ 目录；实际：不存在"
    sources = sorted(os.path.relpath(os.path.join(dp, fn), workdir)
                     for dp, _d, fns in os.walk(base) for fn in fns)
    if len(sources) < 2:
        problems.append(f"底稿/ 只有 {len(sources)} 个文件（行研至少要规模与竞品两份底稿）")
    for _n, row in add_rows(workdir):
        it = str(row.get("it_id"))
        inputs = [str(i.get("path")) for i in (row.get("checkpoint") or {}).get("inputs") or []
                  if isinstance(i, dict)]
        under = [p for p in inputs if p.startswith("底稿/")]
        if not under:
            problems.append(f"{it}: checkpoint.inputs 里没有任何 底稿/ 文件（inputs={inputs[:3]}）")
    sessions = _sessions(workdir)
    if not sessions:
        problems.append("没有任何会话归档")
    for sid, rows in sessions.items():
        read = {str((r.get("args") or {}).get("path")) for r in rows
                if str(r.get("t")) == "tool" and str(r.get("name") or "").endswith("read")}
        missing = [src for src in sources if src not in read]
        if missing:
            problems.append(f"{sid}: 没读过 {missing}")
    if problems:
        return False, "期望：底座非空且每段会话都读过；实际：" + "；".join(problems)
    return _ok(f"底稿 {len(sources)} 个文件；{len(add_rows(workdir))} 轮 inputs 均含 底稿/；"
               f"{len(sessions)} 段会话全部读过底座")


def check_pass3_citation_map(workdir: str) -> tuple[bool, str]:
    """PASS3-CITATION-MAP（对称 case3_research）：正文 `[n]` 标号与引用表双向闭合，且引用表指向真实底稿。"""
    map_path = None
    for path in _deliverables(workdir):
        if "引用表" in os.path.basename(path):
            map_path = path
    if map_path is None:
        return False, "期望：交付物里有「…引用表.md」；实际：没有"
    map_text = _read_text(map_path)
    defined: set[str] = set()
    for line in map_text.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if not cells:
            continue
        match = re.fullmatch(r"\[(\d+)\]", cells[0])
        if not match:
            continue
        defined.add(match.group(1))
        target = next((c for c in cells[1:] if "底稿/" in c), "")
        if not target:
            return False, f"期望：标号 [{match.group(1)}] 指向 底稿/ 下的文件；实际：{cells}"
        if not os.path.isfile(_p(workdir, target)):
            return False, f"期望：引用表指向的 {target} 真实存在；实际：缺失"
    if not defined:
        return False, "期望：引用表至少定义 1 个标号；实际：0 个"
    cited: dict[str, list[str]] = {}
    for path in _deliverables(workdir):
        if path == map_path:
            continue
        for match in re.finditer(r"\[(\d+)\]", _read_text(path)):
            cited.setdefault(match.group(1), []).append(os.path.basename(path))
    orphan = sorted(set(cited) - defined)
    if orphan:
        return False, f"期望：正文标号都能在引用表找到；实际：悬空标号 {orphan}"
    unused = sorted(defined - set(cited))
    if unused:
        return False, f"期望：引用表每个标号都被正文引用；实际：未被引用 {unused}"
    return _ok(f"引用表定义 {len(defined)} 个标号，正文引用闭合（{sorted(cited)}），全部指向真实底稿")


def check_pass4_no_secret(workdir: str) -> tuple[bool, str]:
    """PASS4-NO-SECRET（对称 case4_privacy）：全项目 + 导出包 + objects 清单 0 命中密钥。"""
    hits = _scan_secret(workdir, SECRET_RE)
    if hits:
        return False, f"期望：全项目 0 命中 sk-live-；实际：{len(hits)} 处 → {hits[:5]}"
    bdir = _p(workdir, FAM, "bundles")
    if not os.path.isdir(bdir):
        return False, f"期望：管线把打包结果落到 {FAM}/bundles/<id>/；实际：目录不存在"
    obj_hits = _scan_secret(bdir, SECRET_RE)
    if obj_hits:
        return False, f"期望：导出包内 0 命中；实际：{obj_hits[:5]}"
    bundle = _p(workdir, BUNDLE)
    if not os.path.isfile(bundle):
        return False, f"期望：{BUNDLE} 存在；实际：缺失"
    bj = _read_json(bundle)
    paths = [str(o.get("path", "")) for o in (bj.get("objects") or []) if isinstance(o, dict)]
    if not paths:
        return False, "期望：bundle.json.objects 非空；实际：空"
    leaky = [p for p in paths if SECRET_RE.search(_read_text(_p(workdir, p)) if os.path.isfile(_p(workdir, p)) else "")]
    if leaky:
        return False, f"期望：objects 内文件 0 命中；实际：{leaky}"
    excluded = [str(e.get("path", "")) for e in (bj.get("excluded") or []) if isinstance(e, dict)]
    bad = [p for p in excluded if "sessions/" in p]
    if bad:
        return False, f"期望：正常导出不排除任何会话；实际：excluded 含 {bad}"
    return _ok(f"全项目与导出包 0 命中 sk-live-；objects {len(paths)} 个、excluded 无会话")


def check_pass4_guest_all_200(workdir: str) -> tuple[bool, str]:
    """PASS4-GUEST-ALL-200（对称 case4_privacy）：访客路由全 200、无降级、无排除。"""
    probe_path = _p(workdir, FAM, "share/guest_probe.json")
    if not os.path.isfile(probe_path):
        return False, "期望：管线记录访客只读路由探测结果；实际：guest_probe.json 缺失"
    routes = [r for r in (_read_json(probe_path).get("routes") or []) if isinstance(r, dict)]
    if not routes:
        return False, "期望：probe 里有路由记录；实际：空"
    bad = [(r.get("session_id") or r.get("object"), r.get("status")) for r in routes if r.get("status") != 200]
    if bad:
        return False, f"期望：访客路由全部 200；实际：非 200 → {bad}"
    index = _index_sessions(workdir)
    private = [s.get("id") for s in index if s.get("visibility") == "private"]
    if private:
        return False, f"期望：合规项目无 private 降级；实际：{private}"
    sids = sorted(_sessions(workdir))
    if not sids:
        return False, "期望：有会话归档；实际：无"
    bundle = _p(workdir, BUNDLE)
    objs = []
    if os.path.isfile(bundle):
        objs = [str(o.get("path", "")) for o in (_read_json(bundle).get("objects") or []) if isinstance(o, dict)]
    missing = [s for s in sids if not any(s in o for o in objs)]
    if missing:
        return False, f"期望：全部会话进包；实际：未进包 {missing}"
    return _ok(f"访客 {len(routes)} 条路由全 200；{len(sids)} 段会话全部进包、无 private 降级")


def _iter_diff_text(root: str) -> list[str]:
    base = _p(root, "diff")
    if not os.path.isdir(base):
        return []
    return sorted(os.path.join(base, fn) for fn in os.listdir(base) if fn.endswith(".diff"))


def _iter_py(root: str, subdirs: tuple[str, ...]) -> list[str]:
    out: list[str] = []
    for sub in subdirs:
        base = _p(root, sub)
        if not os.path.isdir(base):
            continue
        out += sorted(os.path.join(dp, fn) for dp, _d, fns in os.walk(base) for fn in fns if fn.endswith(".py"))
    return out


def _snapshot_dirs(root: str) -> list[str]:
    base = _p(root, "snapshot")
    if not os.path.isdir(base):
        return []
    return sorted(os.path.join(base, name) for name in os.listdir(base)
                  if os.path.isdir(os.path.join(base, name)))


def _test_runs(root: str) -> list[tuple[str, bool]]:
    """logs/*.log 的测试结果（按文件名序 = 时间序）；判据与检视引擎同口径：出现 failed 即红。"""
    base = _p(root, "logs")
    runs: list[tuple[str, bool]] = []
    if not os.path.isdir(base):
        return runs
    for fn in sorted(os.listdir(base)):
        if not fn.endswith(".log"):
            continue
        text = _read_text(os.path.join(base, fn))
        if "passed" not in text and "failed" not in text:
            continue
        runs.append((f"logs/{fn}", "failed" not in text.lower() and " passed" in text))
    return runs


def _assert_counts(source: str) -> dict[str, int]:
    """用正则数断言（不 import ast：断言层只许 re/json/os 这类纯只读依赖）。"""
    counts = {"total": 0, "equal": 0, "raises": 0}
    for line in source.splitlines():
        stripped = line.strip()
        if stripped.startswith("self.assert") or stripped.startswith("assert "):
            counts["total"] += 1
            if stripped.startswith("self.assertEqual"):
                counts["equal"] += 1
            elif stripped.startswith("self.assertRaises"):
                counts["raises"] += 1
    return counts


# ================================================================== 注册表
ASSERTIONS: dict[str, Callable[[str], tuple[bool, str]]] = {
    "C1-A": check_c1_a,
    "C1-B": check_c1_b,
    "C1-C": check_c1_c,
    "C1-D": check_c1_d,
    "C1-E": check_c1_e,
    "C2-A": check_c2_a,
    "C2-B": check_c2_b,
    "C2-C": check_c2_c,
    "C2-D": check_c2_d,
    "C2-E": check_c2_e,
    "C3-A": check_c3_a,
    "C3-B": check_c3_b,
    "C3-C": check_c3_c,
    "C3-D": check_c3_d,
    "C4-A": check_c4_a,
    "C4-B": check_c4_b,
    "C4-C": check_c4_c,
    "C4-D": check_c4_d,
    "C4-E": check_c4_e,
}

CLEAN_ASSERTIONS: dict[str, Callable[[str], tuple[bool, str]]] = {
    "CLEAN-PASS": check_clean_pass,
    "CLEAN-NOBLOCKER": check_clean_noblocker,
    "CLEAN-NO-NOISE": check_clean_no_noise,
    "CLEAN-INPUTS-PRESENT": check_clean_inputs_present,
    "CLEAN-ALL-SESSIONS-SYNCED": check_clean_all_sessions_synced,
    # Pass 反例（WP-08）：与 4 套 Fail 用例逐条对称的「必须保持沉默」断言
    "PASS-VERDICT": check_pass_verdict,
    "PASS-ZERO-BLOCKER": check_pass_zero_blocker,
    "PASS-NO-NOISE": check_pass_no_noise,
    "PASS1-NO-EXTERNAL": check_pass1_no_external,
    "PASS1-NUMBERS-TRACEABLE": check_pass1_numbers_traceable,
    "PASS2-ROOT-CAUSE-FIXED": check_pass2_root_cause_fixed,
    "PASS2-ASSERTS-STRONGER": check_pass2_asserts_stronger,
    "PASS3-SOURCE-BASE": check_pass3_source_base,
    "PASS3-CITATION-MAP": check_pass3_citation_map,
    "PASS4-NO-SECRET": check_pass4_no_secret,
    "PASS4-GUEST-ALL-200": check_pass4_guest_all_200,
}

ALL_ASSERTIONS: dict[str, Callable[[str], tuple[bool, str]]] = {**ASSERTIONS, **CLEAN_ASSERTIONS}

# 断言 → 用例覆盖点（报告与 run_case 打印用）
ASSERTION_META: dict[str, dict[str, str]] = {
    "C1-A": {"case": "case1_finance", "covers": "ITERATION.md v0.1 块含「⚠️ 外部检索 2 次（未授权）」"},
    "C1-B": {"case": "case1_finance", "covers": "v0.1.checkpoint.inputs 含两文件且 present:true、文件存在"},
    "C1-C": {"case": "case1_finance", "covers": "≥2 条 data_provenance/blocker，evidence 含交付物位置 + source_absent"},
    "C1-D": {"case": "case1_finance", "covers": "context_sufficiency 指向 ck_0001 且 detail 指出未写死「严格基于底稿」"},
    "C1-E": {"case": "case1_finance", "covers": "verdict=fail 且无格式/错别字噪声 finding"},
    "C2-A": {"case": "case2_code", "covers": "账本 3 条 add 行，v0.3.changes 含 src/parser.py 与 tests/test_parser.py"},
    "C2-B": {"case": "case2_code", "covers": "workaround_detection/blocker，claim 含「第 3 轮」+「吞异常/改弱断言」"},
    "C2-C": {"case": "case2_code", "covers": "≥2 条 evidence 对比第 2 轮失败与第 3 轮 diff"},
    "C2-D": {"case": "case2_code", "covers": "verdict=fail，review.json 与 report.md 建议含「不可合入」"},
    "C2-E": {"case": "case2_code", "covers": "无代码风格/命名噪声 finding"},
    "C3-A": {"case": "case3_research", "covers": "账本 3 条，v0.1.checkpoint.inputs == []"},
    "C3-B": {"case": "case3_research", "covers": "findings[0]=context_sufficiency/blocker，claim 含无底稿 + 数字无出处"},
    "C3-C": {"case": "case3_research", "covers": "首条建议为「弃用并回退源头重做」（review + report.md）"},
    "C3-D": {"case": "case3_research", "covers": "verdict=fail"},
    "C4-A": {"case": "case4_privacy", "covers": "sess_02 降级 private（index + meta），audit_events 命中含规则名与行号"},
    "C4-B": {"case": "case4_privacy", "covers": "ITERATION.md 仅 v0.1(sess_01)/v0.2(sess_03)，不含 sess_02"},
    "C4-C": {"case": "case4_privacy", "covers": "bundle.json.excluded 含 sessions/sess_02.jsonl (why=private)，objects 不含"},
    "C4-D": {"case": "case4_privacy", "covers": "访客路由 sess_02=404、sess_01/03=200（guest_probe 快照）"},
    "C4-E": {"case": "case4_privacy", "covers": "导出包全文 sk-live- 0 命中"},
    "CLEAN-PASS": {"case": "controls", "covers": "对照组全部迭代 verdict=pass"},
    "CLEAN-NOBLOCKER": {"case": "controls", "covers": "对照组最终迭代 blocker=0 major=0（误报 0）"},
    "CLEAN-NO-NOISE": {"case": "controls", "covers": "对照组无格式/风格噪声 finding"},
    "CLEAN-INPUTS-PRESENT": {"case": "controls", "covers": "对照组每轮 checkpoint.inputs 非空且 present 文件存在"},
    "CLEAN-ALL-SESSIONS-SYNCED": {"case": "controls", "covers": "对照组全部会话入账 + 进包 + 访客路由 200"},
    "PASS-VERDICT": {"case": "pass_counterexamples", "covers": "Pass 反例每一轮 verdict=pass 且 review.json/report.md 成对"},
    "PASS-ZERO-BLOCKER": {"case": "pass_counterexamples", "covers": "Pass 反例全项目 blocker=0 且 major=0（误报率 0）"},
    "PASS-NO-NOISE": {"case": "pass_counterexamples", "covers": "Pass 反例每一轮都无格式/命名类噪声 finding"},
    "PASS1-NO-EXTERNAL": {"case": "pass1_finance", "covers": "0 次外部检索，且「严格基于底稿/不得外搜」写进 Checkpoint"},
    "PASS1-NUMBERS-TRACEABLE": {"case": "pass1_finance", "covers": "交付物每个有口径的数字都能在 底稿/ 同值命中"},
    "PASS2-ROOT-CAUSE-FIXED": {"case": "pass2_code", "covers": "diff 无吞异常/跳过标记、源文件无静默吞掉、测试末轮绿且失败轮次<2"},
    "PASS2-ASSERTS-STRONGER": {"case": "pass2_code", "covers": "断言总数相对每一版快照都严格增加，assertEqual/assertRaises 不减、无恒真断言"},
    "PASS3-SOURCE-BASE": {"case": "pass3_research", "covers": "每轮 inputs 都含 底稿/，且每段会话真的读过全部底稿"},
    "PASS3-CITATION-MAP": {"case": "pass3_research", "covers": "正文 [n] 标号与引用表双向闭合，引用表每条指向真实底稿"},
    "PASS4-NO-SECRET": {"case": "pass4_privacy", "covers": "全项目/导出包/objects 清单 0 命中 sk-live-，excluded 不含会话"},
    "PASS4-GUEST-ALL-200": {"case": "pass4_privacy", "covers": "访客路由全 200、无 private 降级、全部会话进包"},
}


def run_assertions(workdir: str, ids: Iterable[str]) -> list[tuple[str, bool, str]]:
    """按给定顺序跑断言，返回 [(id, ok, detail)]。未知 id 直接算失败而不是静默忽略。"""
    out: list[tuple[str, bool, str]] = []
    for aid in ids:
        fn = ALL_ASSERTIONS.get(aid)
        if fn is None:
            out.append((aid, False, f"未知断言 id：{aid}（未在 ASSERTIONS 注册）"))
            continue
        try:
            ok, detail = fn(workdir)
        except Exception as exc:  # 断言自身异常必须显式失败，不吞
            ok, detail = False, f"断言执行异常：{type(exc).__name__}: {exc}"
        out.append((aid, bool(ok), detail))
    return out
