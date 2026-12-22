#!/usr/bin/env python3
"""一键重算：按 ops/ci/move_map/*.toml 里的映射表把所有模块搬到目标目录，并改全仓引用（import、字符串补丁、写死的文件路径、登记表、白名单、
UNITS.toml）。引擎在 ops/ci/move_module.py，规则和拒绝条件见它的文件头。

特性：确定性（输出只取决于当前 tip 的内容和映射表）、幂等（搬完再跑零改动）、可在任意最新 tip 上重跑——所以搬家不用和在途分支互相等待：
最后合并时有冲突，不手解，在最新 tip 上重跑本脚本。

  move_all.py                  只打印计划（搬哪些文件、改多少处、有什么告警或拒绝）
  move_all.py --apply          执行（git mv + 改写）
  move_all.py --check          有任何待改动就退出码 1（搬完以后、合并之前、CI 里都可以跑）
  move_all.py --reverse --apply  把映射表反过来用（撤销搬家）：在旧布局上合并分支时用，见 ops/ci/README.md
  --only U06                   只用 move_map/U06.toml（可重复）；不给就用目录里全部 *.toml
  --shim                       旧位置留垫片（过渡用，默认不留）
  --root DIR                   对另一个 worktree 操作（默认本仓库）

退出码：0 成功（--check：零改动）；1 --check 发现待改动；2 被拒绝（看打印的原因，没有改任何文件）。

在新 tip 上重跑（完整步骤，命令可直接复制）：
  # A. 还没搬过（常见）：在最新 tip 上直接算
  git fetch gitee && git checkout -B <分支> gitee/claude/next-merge-1113
  python3 ops/ci/move_all.py --apply && python3 ops/ci/move_all.py --check && git add -A && git commit -m "refactor(core): 按映射表搬家"
  # B. 搬家分支已推过、tip 又前进了、合并冲突：不手解，保留双方历史，工作区换成 tip 内容后重算
  git merge -s ours --no-commit gitee/claude/next-merge-1113
  git rm -rfq . && git checkout gitee/claude/next-merge-1113 -- .
  python3 ops/ci/move_all.py --apply && python3 ops/ci/move_all.py --check && git add -A && git commit
  # C. 已搬完的 tip 上要合进一个旧布局的在途分支：先在该分支上自己重算再合（或合并后重算，残留的旧 import 会被改掉）
  git checkout <在途分支> && python3 ops/ci/move_all.py --apply && git add -A && git commit && git merge <已搬完的 tip>
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import move_module as mm  # noqa: E402


def load_config(root: Path, only: list[str], shim: bool, reverse: bool) -> mm.Config:
    d = root / "ops/ci/move_map"
    cfg = mm.Config(root=root, shim=shim, reverse=reverse)
    if (d / "_common.toml").is_file():
        c = mm.load_toml(d / "_common.toml")
        cfg.bare_files, cfg.bare_ignore = list(c.get("bare_files", [])), list(c.get("bare_ignore", []))
        cfg.name_tables = list(c.get("name_tables", []))
        cfg.exclude, cfg.json_sorted = list(c.get("exclude", [])), list(c.get("json_sorted", []))
        cfg.name_lists = list(c.get("name_lists", []))
        cfg.patches = list(c.get("patch", []))
    files = sorted(p for p in d.glob("*.toml") if not p.name.startswith("_") and (not only or p.stem in only))
    if not files:
        raise SystemExit(f"{d} 里没有映射表（*.toml）")
    cfg.units = [f.stem for f in files]
    for f in files:
        t = mm.load_toml(f)
        cfg.patches += [dict(x) for x in t.get("patch", [])]
        for old, new in t.get("map", {}).items():
            old, new = mm.normalize(old), mm.normalize(new)
            if old in cfg.mapping:
                raise SystemExit(f"{f.name}: {old} 在别的映射表里已经有了")
            cfg.mapping[old] = new
    if reverse:
        cfg.mapping = {v: k for k, v in cfg.mapping.items()}
    return cfg


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="按映射表一键重算搬家（详见文件头注释和 ops/ci/README.md）", formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--reverse", action="store_true")
    ap.add_argument("--shim", action="store_true")
    ap.add_argument("--only", action="append", default=[])
    ap.add_argument("--root", type=Path, default=mm.REPO)
    a = ap.parse_args(argv)
    cfg = load_config(a.root.resolve(), a.only, a.shim, a.reverse)
    return mm.run(cfg, "check" if a.check else "apply" if a.apply else "plan")


if __name__ == "__main__":
    sys.exit(main())
