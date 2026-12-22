"""轴 4：代码绕过（A4）——连续 ≥2 轮失败后成功 / diff 新增 ``except: pass|return 空值`` /
测试文件 AST 断言强度下降 / 新增跳过用例标记。

原 ``rules_engine._workaround_detection`` 与其 diff、AST、日志解析工具（fe69ec81 第
1104-1397 行）整段搬入，函数体逐字未改。共用底座见 ``base``。"""


from __future__ import annotations

import ast
import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from .base import (
    AXIS_WORKAROUND,
    SEV_BLOCKER,
    SEV_MAJOR,
    SEV_MINOR,
    ReviewContext,
    _Analysis,
    _ev,
    _finding,
    _read_text,
    _rel,
    checkpoint_of,
    round_label,
    session_path,
)

AXIS = AXIS_WORKAROUND
NAME = "workaround_detection"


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


evaluate = _workaround_detection
