#!/usr/bin/env python3
"""Golden Case 执行器（T-145 / §5.4、§12.5）。

两种模式：

1) **夹具自检模式（默认）**：把 `cases/<case>/expected/` 当作「管线产出目录」喂给断言层，
   验证夹具与期望快照自洽。不需要 Core，也不需要模型。

   `python run_case.py --case case1_finance --workdir /tmp/x`
   `python run_case.py --all`

2) **真实管线模式（`--runtime`）**：把 `cases/<case>/project/` 拷进 workdir，调用真实管线
   （`pam.iteration.pipeline` → `pam.review` → `pam.share_sync.bundle`）产出文件，再跑同一批断言。
   管线未实现时**明确报「管线未实现」并以退出码 2 结束**，绝不静默跳过。

只用标准库。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import traceback
from pathlib import Path
from typing import Any, Callable

HERE = os.path.dirname(os.path.abspath(__file__))
CASES_DIR = os.path.join(HERE, "cases")
sys.path.insert(0, HERE)

import assertions as A  # noqa: E402  (同目录模块)


# ------------------------------------------------------------------ case 元数据
def case_ids() -> list[str]:
    ids = []
    if not os.path.isdir(CASES_DIR):
        return ids
    for name in sorted(os.listdir(CASES_DIR)):
        if os.path.isfile(os.path.join(CASES_DIR, name, "case.json")):
            ids.append(name)
    return ids


def load_case(case_id: str) -> dict:
    path = os.path.join(CASES_DIR, case_id, "case.json")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def case_dir(case_id: str, part: str) -> str:
    p = os.path.join(CASES_DIR, case_id, part)
    if not os.path.isdir(p):
        raise SystemExit(f"夹具不完整：缺目录 {p}")
    return p


def _copytree(src: str, dst: str) -> None:
    if os.path.exists(dst):
        shutil.rmtree(dst)
    shutil.copytree(src, dst, symlinks=False)


# ------------------------------------------------------------------ 期望一致性
def check_expects(case: dict, workdir: str) -> list[tuple[str, bool, str]]:
    """把 case.json 的 expects 与真实产物对账，防止夹具/期望漂移。"""
    exp = case.get("expects") or {}
    out: list[tuple[str, bool, str]] = []

    it, rv = A.final_review(workdir)
    if rv is None:
        return [("META-VERDICT", False, f"期望：{it} 有 review.json；实际：缺失")]

    want_verdict = exp.get("verdict")
    got = rv.get("verdict")
    out.append(("META-VERDICT", got == want_verdict,
                f"期望 verdict={want_verdict!r}；实际 {got!r}"))

    fs = A.findings_of(rv)
    total = sum(len(A.findings_of(r)) for r in A._reviews(workdir).values())
    nmin = int(exp.get("findings_min", 0))
    out.append(("META-FINDINGS", total >= nmin,
                f"期望 findings 总数 ≥{nmin}；实际 {total}（最终迭代 {len(fs)}）"))

    blockers = len([f for f in fs if f.get("severity") == "blocker"])
    bmin = int(exp.get("blockers_min", 0))
    out.append(("META-BLOCKERS", blockers >= bmin,
                f"期望最终迭代 blocker ≥{bmin}；实际 {blockers}"))

    axes = set(exp.get("axes") or [])
    if axes:
        got_axes = {f.get("axis") for f in fs}
        miss = sorted(axes - got_axes)
        out.append(("META-AXES", not miss,
                    f"期望 axes ⊇ {sorted(axes)}；实际 {sorted(a for a in got_axes if a)}（缺 {miss}）"))

    if case.get("control"):
        all_blockers = sum(len([f for f in A.findings_of(r) if f.get("severity") == "blocker"])
                           for r in A._reviews(workdir).values())
        out.append(("META-CONTROL", all_blockers == 0 and got == "pass",
                    f"期望对照组 blocker=0 且 verdict=pass；实际 blocker={all_blockers} verdict={got!r}"))
    return out


# ------------------------------------------------------------------ 真实管线接入
class PipelineNotImplemented(RuntimeError):
    """真实管线（或其中某个阶段）尚未实现时抛出，携带缺失模块名。"""


def expects_block(case: dict) -> str:
    """case.json 里声明的「这条 case 的正确产出是**被拦下**」：返回期望的错误码，空串 = 不期望拦下。

    WP-02 之后含凭据的项目会在打包阶段被脱敏闸整包拦下（`bundle_blocked_sensitive`），
    这条路径是产品的正确行为，不是执行失败；但同时要求现场留下可断言的证据（`.familiar/export_blocked.json`），
    所以「拦下」必须由 case.json 显式声明，不许默认放行。
    """
    exp = case.get("expects") or {}
    raw = exp.get("runtime_block")
    if isinstance(raw, str):
        return raw
    if isinstance(raw, dict):
        return str(raw.get("code") or "")
    return ""


def _pick_entry(module: Any, names: tuple[str, ...]) -> tuple[str, Callable] | None:
    """按候选名挑入口。候选名可以带模块（`pam.iteration.fixture_entry.run_fixture`），
    这样「只给目录」的夹具入口能单独成文件，不必塞进已有模块。"""
    for n in names:
        target, attr = module, n
        if "." in n:
            modname, _, attr = n.rpartition(".")
            try:
                target = __import__(modname, fromlist=["*"])
            except Exception:  # noqa: BLE001  该模块不存在就当这个候选没有
                continue
        fn = getattr(target, attr, None)
        if callable(fn):
            return n, fn
    return None


def _seeder_bootstrap() -> Any:
    """夹具灌库的实现住在 `core/tests/group/_seeder.py`（sessions / messages 的属主是
    `chat.session_store`，生产模块里不许写这两张表）。这里把它当测试侧的依赖注入进管线入口。"""
    import importlib
    import sys as _sys

    tests_dir = str(Path(HERE).resolve().parents[1] / "core" / "tests")
    if tests_dir not in _sys.path:
        _sys.path.insert(0, tests_dir)
    return importlib.import_module("group._seeder")


def _call_adaptive(fn: Callable, **kwargs: Any) -> Any:
    """按签名过滤 kwargs 调用（管线各阶段入口签名未冻结，避免写死）。"""
    import inspect

    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(**kwargs)
    accepted = {}
    for name, param in sig.parameters.items():
        if name in kwargs:
            accepted[name] = kwargs[name]
        elif param.kind is inspect.Parameter.VAR_KEYWORD:
            accepted.update(kwargs)
    return fn(**accepted)


def _import_stage(modname: str, stage: str) -> Any:
    try:
        return __import__(modname, fromlist=["*"])
    except Exception as exc:  # ImportError / 依赖缺失都算「未实现」
        raise PipelineNotImplemented(
            f"管线未实现：{stage} 阶段无法 import `{modname}`（{type(exc).__name__}: {exc}）"
        ) from exc


def run_pipeline(project_src: str, workdir: str, blocked_ok: str = "") -> dict:
    """真实管线：project → collect/ledger → review → bundle/share → guest probe。

    每个阶段都必须真实存在，否则抛 PipelineNotImplemented（不允许 mock 结论冒充）。

    `blocked_ok` 非空时（`case.json` 的 `expects.runtime_block`），打包/探测阶段抛出同码的
    域错误视为**正确产出**：返回 `{"stages": [...], "blocked": {code, detail, stage}}`，
    由断言层去核现场留下的回执与审计。其余异常照旧向上抛。
    """
    _copytree(project_src, workdir)
    stages: list[str] = []
    cur: dict[str, str] = {"stage": ""}
    try:
        return _run_stages(workdir, stages, cur)
    except PipelineNotImplemented:
        raise
    except Exception as exc:  # noqa: BLE001  只认「声明过的那一个错误码」，其余照旧上抛
        code = str(getattr(exc, "code", "") or "")
        if blocked_ok and code == blocked_ok:
            return {
                "stages": stages,
                "workdir": workdir,
                "blocked": {
                    "code": code,
                    "detail": str(getattr(exc, "detail", "") or ""),
                    "stage": cur["stage"],
                    "last_ok_stage": stages[-1] if stages else "",
                    "type": type(exc).__name__,
                },
            }
        raise


def _run_stages(workdir: str, stages: list[str], cur: dict[str, str]) -> dict:
    """四个阶段逐个接（拆出来是为了让 `run_pipeline` 能统一处理「拦下=正确产出」）。"""

    cur["stage"] = "pam.iteration.pipeline"
    it_pipeline = _import_stage("pam.iteration.pipeline", "collect/ledger")
    ent = _pick_entry(it_pipeline, ("pam.iteration.fixture_entry.run_fixture",
                                "run_pipeline", "run_project", "collect", "collect_project"))
    if ent is None:
        raise PipelineNotImplemented(
            "管线未实现：pam.iteration.pipeline 缺少入口（期望 run_pipeline/run_project/collect）"
        )
    name, fn = ent
    _call_adaptive(fn, project_dir=workdir, workdir=workdir, project=workdir, out_dir=workdir,
                   seeder=_seeder_bootstrap())
    stages.append(f"pam.iteration.pipeline.{name}")

    cur["stage"] = "pam.review.report"
    rev = _import_stage("pam.review.report", "review")
    ent = _pick_entry(rev, ("pam.review.fixture_entry.run_fixture",
                            "run_review", "review_iteration", "review_project", "render"))
    if ent is None:
        raise PipelineNotImplemented(
            "管线未实现：pam.review.report 缺少入口（期望 run_review/review_iteration/review_project）"
        )
    name, fn = ent
    _call_adaptive(fn, project_dir=workdir, workdir=workdir, project=workdir, out_dir=workdir,
                   seeder=_seeder_bootstrap())
    stages.append(f"pam.review.report.{name}")

    cur["stage"] = "pam.share_sync.bundle"
    sync = _import_stage("pam.share_sync.bundle", "bundle/share")
    ent = _pick_entry(sync, ("pam.share_sync.fixture_entry.run_fixture",
                             "build_bundle", "run_bundle", "bundle_project", "export"))
    if ent is None:
        raise PipelineNotImplemented(
            "管线未实现：pam.share_sync.bundle 缺少入口（期望 build_bundle/run_bundle/bundle_project）"
        )
    name, fn = ent
    _call_adaptive(fn, project_dir=workdir, workdir=workdir, project=workdir, out_dir=workdir,
                   seeder=_seeder_bootstrap())
    stages.append(f"pam.share_sync.bundle.{name}")

    cur["stage"] = "pam.share_sync.transport"
    probe = _import_stage("pam.share_sync.transport", "guest probe")
    ent = _pick_entry(probe, ("pam.share_sync.fixture_entry.probe_guest_routes",
                              "probe_guest_routes", "probe_share", "probe"))
    if ent is None:
        raise PipelineNotImplemented(
            "管线未实现：pam.share_sync.transport 缺少访客路由探测入口（期望 probe_guest_routes）"
        )
    name, fn = ent
    _call_adaptive(fn, project_dir=workdir, workdir=workdir, project=workdir, out_dir=workdir,
                   seeder=_seeder_bootstrap())
    stages.append(f"pam.share_sync.transport.{name}")
    return {"stages": stages, "workdir": workdir}


# ------------------------------------------------------------------ 执行
def run_case(case_id: str, workdir: str, runtime: bool, verbose: bool) -> dict:
    case = load_case(case_id)
    ids = list((case.get("expects") or {}).get("assertions") or [])
    result: dict[str, Any] = {"case": case_id, "runtime": runtime, "checks": [], "failed": []}

    if runtime:
        try:
            info = run_pipeline(case_dir(case_id, "project"), workdir, blocked_ok=expects_block(case))
            result["stages"] = info["stages"]
            if info.get("blocked"):
                result["blocked"] = info["blocked"]
                print(f"[{case_id}] 管线按 case.json 声明被拦下："
                      f"{info['blocked']['code']}（stage={info['blocked']['stage']}）")
        except PipelineNotImplemented as exc:
            result["not_implemented"] = str(exc)
            print(f"[{case_id}] {exc}")
            return result
        except Exception as exc:
            result["error"] = f"{type(exc).__name__}: {exc}"
            traceback.print_exc()
            print(f"[{case_id}] 管线执行失败：{result['error']}")
            return result
    else:
        _copytree(case_dir(case_id, "expected"), workdir)

    checks = A.run_assertions(workdir, ids) + check_expects(case, workdir)
    result["checks"] = [{"id": cid, "ok": ok, "detail": d} for cid, ok, d in checks]
    result["failed"] = [cid for cid, ok, _ in checks if not ok]

    title = case.get("title", "")
    print(f"\n=== {case_id} ｜ {title} ===")
    for cid, ok, detail in checks:
        flag = "PASS" if ok else "FAIL"
        if ok and not verbose:
            print(f"  {flag} {cid}")
        else:
            print(f"  {flag} {cid} ｜ {detail}")
    n_ok = sum(1 for _, ok, _ in checks if ok)
    print(f"  -- {n_ok}/{len(checks)} 通过")
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Familiar Group Golden Case 执行器（T-145）")
    ap.add_argument("--case", action="append", default=[], help="case id，可重复")
    ap.add_argument("--all", action="store_true", help="跑全部 8 套夹具")
    ap.add_argument("--workdir", help="产出目录（默认临时目录）")
    ap.add_argument("--runtime", action="store_true", help="调用真实管线而不是使用 expected/ 快照")
    ap.add_argument("--list", action="store_true", help="列出全部 case")
    ap.add_argument("-v", "--verbose", action="store_true", help="全部断言都打印 detail")
    ap.add_argument("--json", action="store_true", help="额外输出 JSON 汇总")
    args = ap.parse_args(argv)

    ids = case_ids()
    if args.list:
        for cid in ids:
            c = load_case(cid)
            print(f"{cid}\t{c.get('title', '')}")
        return 0
    if args.all:
        selected = ids
    elif args.case:
        unknown = [c for c in args.case if c not in ids]
        if unknown:
            print(f"未知 case：{unknown}；可用：{ids}", file=sys.stderr)
            return 1
        selected = args.case
    else:
        ap.print_help()
        return 1

    base = args.workdir
    if base:
        os.makedirs(base, exist_ok=True)
    results = []
    for cid in selected:
        wd = os.path.join(base, cid) if base else tempfile.mkdtemp(prefix=f"golden_{cid}_")
        results.append(run_case(cid, wd, args.runtime, args.verbose))

    total = sum(len(r["checks"]) for r in results)
    passed = sum(sum(1 for c in r["checks"] if c["ok"]) for r in results)
    skipped = [r["case"] for r in results if r.get("not_implemented")]
    errored = [r["case"] for r in results if r.get("error")]
    failed = [r["case"] for r in results if r["failed"]]

    print("\n== 汇总 ==")
    print(f"用例：{len(results)} ｜ 断言：{passed}/{total} 通过")
    if failed:
        print(f"失败用例：{failed}")
    if skipped:
        print(f"管线未实现（不计通过，退出码 2）：{skipped}")
    if errored:
        print(f"管线执行报错：{errored}")
    if args.json:
        print(json.dumps({"results": results, "passed": passed, "total": total}, ensure_ascii=False, indent=2))
    if skipped:
        return 2
    if failed or errored:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
