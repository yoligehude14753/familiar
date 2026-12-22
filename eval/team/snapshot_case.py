#!/usr/bin/env python3
"""把真实管线的产出冻结成 `cases/<case>/expected/` 快照（Pass 反例夹具的生成器，WP-08）。

为什么需要它：`cases/*/expected/` 是「管线应该产出的样子」，只能是**真实管线跑出来的**，
不许手写（手写等于让夹具自己给自己打分）。这个工具做三件事：

1. 把 `cases/<case>/project/` 拷进临时目录，按真实管线跑一遍（`run_case.run_pipeline`：
   采集/入账 → 检视 → 打包 → 访客路由探测）；
2. 校验结论：`run_case.check_expects` 与 `case.json expects.assertions` 必须全过
   （**结论不对就拒绝落盘**，避免把错快照冻进仓库）；
3. 通过后整体覆盖 `cases/<case>/expected/`，并打印产出文件数。

用法：

    PYTHONPATH=core/src python eval/team/snapshot_case.py pass1_finance
    PYTHONPATH=core/src python eval/team/snapshot_case.py --all-pass

只依赖标准库 + 仓内 `pam`（需要 core 的可运行环境，见各 case 的 README）。
产物不落 `/tmp`：临时目录建在仓库内的 `.familiar-bench/snap/<case>/`（已被 .gitignore 忽略）。
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)

import assertions as A  # noqa: E402
import run_case as R  # noqa: E402

SNAP_ROOT = os.path.join(REPO, ".familiar-bench", "snap")


def pass_case_ids() -> list[str]:
    out = []
    for cid in R.case_ids():
        if (R.load_case(cid) or {}).get("suite") == "pass":
            out.append(cid)
    return out


def snapshot(case_id: str) -> list[str]:
    case = R.load_case(case_id)
    ids = list((case.get("expects") or {}).get("assertions") or [])
    scratch = os.path.join(SNAP_ROOT, case_id)
    if os.path.exists(scratch):
        shutil.rmtree(scratch)
    os.makedirs(scratch, exist_ok=True)

    info = R.run_pipeline(R.case_dir(case_id, "project"), scratch)
    results = A.run_assertions(scratch, ids) + R.check_expects(case, scratch)
    failures = [(aid, detail) for aid, ok, detail in results if not ok]
    if failures:
        raise SystemExit(f"{case_id}: 结论不达标，拒绝冻结快照：\n"
                         + "\n".join(f"- {a}: {d}" for a, d in failures))

    target = os.path.join(HERE, "cases", case_id, "expected")
    if os.path.exists(target):
        shutil.rmtree(target)
    shutil.copytree(scratch, target)
    shutil.rmtree(scratch, ignore_errors=True)
    files = [os.path.join(dp, fn) for dp, _d, fns in os.walk(target) for fn in fns]
    print(f"[{case_id}] 快照已冻结：{len(files)} 个文件 → {os.path.relpath(target, REPO)}；"
          f"管线阶段 {len(info['stages'])} 个")
    return sorted(files)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Pass 反例夹具快照生成器（WP-08）")
    ap.add_argument("case", nargs="*", help="case id")
    ap.add_argument("--all-pass", action="store_true", help="冻结全部 suite=pass 的用例")
    args = ap.parse_args(argv)
    ids = pass_case_ids() if args.all_pass else list(args.case)
    if not ids:
        ap.print_help()
        return 1
    for cid in ids:
        snapshot(cid)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
