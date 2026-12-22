#!/usr/bin/env python3
"""安装命令文案生成器：把全仓的旧写法 `npx familiar` 统一改成 cli/lib/install_command.mjs 里的那一条命令。

为什么要有这个脚本：安装命令原先被手抄在 45 个文件里（i18n、README、文档、站点下载页、Core 的配置表、
卸载清单、注释、测试），npm 上的 familiar 是别人的 Git 工具，抄错一次就是把用户指到别人的包上装东西。
命令串现在只有一个来源：cli/lib/install_command.mjs 的 PACKAGE_NAME（可用 FAMILIAR_NPM_PACKAGE 覆盖）。
本脚本把它的结果铺到其余所有面；`--check` 只比对，漂移即退出 1，所以手抄回来的旧命令进不了主干。

用法：
  python3 ops/ci/sync_install_copy.py --check     # 只报差异，有差异退出 1（CI / pre-push 用）
  python3 ops/ci/sync_install_copy.py --apply     # 就地改写，幂等（再跑零改动）
  python3 ops/ci/sync_install_copy.py             # 同 --check
  python3 ops/ci/sync_install_copy.py --verbose   # 连被豁免的文件一起打印

扫描面：`git ls-files`（已跟踪的文件）。node_modules / eval / e2e / build / dist 不跟踪，天然不在里面；
build 产物目录即使被跟踪也按目录前缀排除，理由见 SKIP_DIRS。

豁免（SKIP_PATHS）：只有"这份文件由别的生成器产出、改它会被下一次生成覆盖"的文件才豁免，每条写理由，
且豁免清单里如果某条已经没有旧写法了，门禁会报"豁免过期"要求删掉——豁免不会自己长在树上。
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODULE = ROOT / "cli" / "lib" / "install_command.mjs"

# 与 cli/lib/install_command.mjs 的 LEGACY_RE 同一个判据：npx 后面直接跟 familiar（中间只有空格），
# 后面不是 - 或 . 或字母数字。已经写成 `npx @scope/familiar` 的不会命中（npx 后面是 @）。
# 字符类写成 ASCII 显式集合而不是 \w：JS 的 \w 只有 ASCII，中文紧贴命令时两边的判据要一致。
LEGACY_RE = re.compile(r"(?<![A-Za-z0-9_.-])npx[ \t]+familiar(?![A-Za-z0-9_.-])")

SKIP_DIRS = (
    "node_modules/",
    ".git/",
    "eval/",
    "e2e/",
    "build/",
    "dist/",
    "macos/build/",
    "web/dist/",
    "site/.wrangler/",
)

# 精确路径 + 理由。别往里加"顺手豁免"：豁免在这里等于把错命令留在用户能看到的地方。
# 每条都必须是「文件自己就是判据 / 判据的来源」——它不豁免，门禁就会去改写判据本身。
SKIP_PATHS: dict[str, str] = {
    "cli/lib/install_command.mjs": (
        "定义包名与命令模板的模块自身：LEGACY_RE 与注释里必须写着旧命令原文，否则它认不出旧写法；"
        "改写它等于把判据改成产物（--apply 会把 LEGACY_RE 里的 familiar 换成包名，模式当场失效）"
    ),
    "ops/ci/sync_install_copy.py": (
        "模式与改写逻辑自身：LEGACY_RE / rewrite() 与注释里必须写着旧命令原文；改写它会把自己的正则改坏"
    ),
    "ops/metrics/out/themes.md": "ops/metrics/themes.py 从 git log 生成的快照：里面是历史提交信息原文，改写等于篡改历史记录",
    "cli/test/install_copy.test.mjs": "用例的 fixture 必须含旧写法：它断言的正是「旧命令会被改写成新命令」，删了就没有被测对象",
    "core/tests/test_brand_gate.py": "品牌门禁用例的 fixture 里放一条旧命令作为样本（门禁要能认出它）",
    "ops/ci/check_release_identity.py": "发布门禁自身：判据是「全仓旧命令为 0 处」，被检字符串只能写在它里面",
}


class ResolveError(RuntimeError):
    pass


def _read_default_literal() -> str:
    """从 .mjs 里读 PACKAGE_NAME_DEFAULT 的值（node 不可用时的兜底；读的还是同一个字面量，不是第二份真相）。"""
    text = MODULE.read_text("utf-8")
    m = re.search(r"^export const PACKAGE_NAME_DEFAULT = '([^']+)'$", text, re.M)
    if not m:
        raise ResolveError(f"{MODULE} 里找不到 PACKAGE_NAME_DEFAULT")
    return m.group(1)


def resolve_package_name(verbose: bool = False) -> tuple[str, str]:
    """返回 (包名, 来源)。优先问 node 要（含 FAMILIAR_NPM_PACKAGE 覆盖），node 不在时读同一个字面量并标注。"""
    node = shutil.which("node")
    if node:
        script = (
            f"import('{MODULE.as_uri()}').then(m => process.stdout.write(m.PACKAGE_NAME))"
            ".catch(e => { console.error(e && e.message); process.exit(1) })"
        )
        r = subprocess.run([node, "--input-type=module", "-e", script],
                           capture_output=True, text=True, encoding="utf-8", timeout=60, check=False)
        if r.returncode != 0:
            raise ResolveError(f"node 读 {MODULE.name} 失败：{r.stderr.strip()[:400]}")
        name = r.stdout.strip()
        if not name:
            raise ResolveError(f"node 返回了空的 PACKAGE_NAME（{MODULE}）")
        return name, "node"
    name = _read_default_literal()
    if verbose:
        print(f"UNVERIFIED: node 不在 PATH，按 {MODULE.name} 里的 PACKAGE_NAME_DEFAULT 读取"
              f"（FAMILIAR_NPM_PACKAGE 覆盖未生效）：{name}", file=sys.stderr)
    return name, "literal"


def rewrite(text: str, package_name: str) -> str:
    """紧跟 `/` 的命中是 JS 正则字面量（`/npx familiar uninstall/`），包名里的斜杠要转义，否则语法断掉。"""
    escaped = package_name.replace("/", "\\/")

    def sub(m: re.Match[str]) -> str:
        name = escaped if m.start() > 0 and text[m.start() - 1] == "/" else package_name
        return f"npx {name}"

    return LEGACY_RE.sub(sub, text)


JS_SUFFIX = (".mjs", ".js", ".cjs")


def syntax_error(rel: str, text: str) -> str | None:
    """改写后的文本语法是否还成立：改写是在任意文件里替换字符串，不能只看"改对了"。

    .mjs/.js/.cjs 里可能出现在正则字面量中间（`/…npx familiar install/`），包名的斜杠没转义就把语法打断；
    .py / .json / .sh 同理（引号、逗号、注释符）。校验不过的文件不写，交给人改成 install_command.mjs 的常量。
    """
    try:
        if rel.endswith(".py"):
            import ast
            ast.parse(text)
        elif rel.endswith(".json"):
            json.loads(text)
        elif rel.endswith(JS_SUFFIX):
            node = shutil.which("node")
            if not node:
                return None
            with tempfile.NamedTemporaryFile("w", suffix=".mjs", encoding="utf-8", delete=False) as fh:
                fh.write(text)
                tmp = fh.name
            try:
                r = subprocess.run([node, "--check", tmp], capture_output=True, text=True, encoding="utf-8", timeout=60, check=False)
                if r.returncode != 0:
                    return (r.stderr.strip().splitlines() or ["node --check 失败"])[0][:300]
            finally:
                Path(tmp).unlink(missing_ok=True)
        elif rel.endswith(".sh"):
            bash = shutil.which("bash")
            if not bash:
                return None
            r = subprocess.run([bash, "-n"], input=text, capture_output=True, text=True, encoding="utf-8", timeout=60, check=False)
            if r.returncode != 0:
                return (r.stderr.strip().splitlines() or ["bash -n 失败"])[0][:300]
    except SyntaxError as e:
        return f"{e.msg}（第 {e.lineno} 行）"
    except (OSError, subprocess.SubprocessError) as e:
        return f"校验执行失败：{e}"
    return None


def tracked_files() -> list[str]:
    git = shutil.which("git")
    if not git:
        raise ResolveError("git 不在 PATH：扫描面是 git ls-files，没有 git 就无法确定要改哪些文件")
    r = subprocess.run([git, "-C", str(ROOT), "ls-files", "-z"], capture_output=True, timeout=300, check=False)
    if r.returncode != 0:
        raise ResolveError(f"git ls-files 失败：{r.stderr.decode('utf-8', 'replace').strip()[:400]}")
    return [p for p in r.stdout.decode("utf-8", "surrogateescape").split("\0") if p]


def scan(package_name: str) -> tuple[list[tuple[str, int]], list[tuple[str, int]], int, int, set[str]]:
    """返回 (待改文件与命中数, 被豁免文件与命中数, 非 UTF-8 跳过数, 扫描文件数, 已跟踪文件集合)。

    最后的集合给「豁免过期」判定用：豁免清单里的路径还没被 git 跟踪时，它根本不在扫描面里，
    这时不能说豁免过期（不然新写的生成器一落地就自我红一次），等它被 add 进来再判。
    """
    pending: list[tuple[str, int]] = []
    waived: list[tuple[str, int]] = []
    binary = 0
    seen = 0
    tracked = tracked_files()
    for rel in tracked:
        if any(rel.startswith(d) for d in SKIP_DIRS):
            continue
        path = ROOT / rel
        if not path.is_file():
            continue
        seen += 1
        raw = path.read_bytes()
        if b"npx" not in raw:
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            binary += 1
            continue
        n = len(LEGACY_RE.findall(text))
        if not n:
            continue
        if rel in SKIP_PATHS:
            if rewrite(text, package_name) != text:
                waived.append((rel, n))
            continue
        if rewrite(text, package_name) != text:
            pending.append((rel, n))
    return pending, waived, binary, seen, set(tracked)


def stale_waivers(waived: list[tuple[str, int]], tracked: set[str]) -> list[str]:
    """豁免过期：文件已被跟踪、里面却已经没有旧写法了 —— 条目该删掉（豁免不会自己长在树上）。"""
    waived_paths = {rel for rel, _ in waived}
    return sorted(p for p in SKIP_PATHS if p in tracked and p not in waived_paths)


def group_by_top(files: list[tuple[str, int]]) -> list[tuple[str, int, int]]:
    """按顶层目录归并计数：(目录, 文件数, 命中数)，便于人读报告。"""
    agg: dict[str, list[int]] = {}
    for rel, n in files:
        top = rel.split("/")[0] + "/" if "/" in rel else "(根)"
        slot = agg.setdefault(top, [0, 0])
        slot[0] += 1
        slot[1] += n
    return sorted(((k, v[0], v[1]) for k, v in agg.items()), key=lambda x: (-x[2], x[0]))


def apply_all(pending: list[tuple[str, int]], package_name: str) -> tuple[int, list[tuple[str, str]]]:
    """就地改写。每个文件先过语法校验再落盘，写完回读确认幂等（再改一次应当零改动）。

    返回 (写过的文件数, [(文件, 不能改的原因)])。校验不过的不写——这类文件得手工改成 install_command.mjs 的常量。
    """
    written = 0
    refused: list[tuple[str, str]] = []
    for rel, _ in pending:
        path = ROOT / rel
        text = path.read_bytes().decode("utf-8")
        new = rewrite(text, package_name)
        if rewrite(new, package_name) != new:
            raise ResolveError(f"{rel}：改写不幂等，先修 rewrite 规则再跑")
        err = syntax_error(rel, new)
        if err:
            refused.append((rel, err))
            continue
        path.write_bytes(new.encode("utf-8"))
        written += 1
    return written, refused


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="把全仓的安装命令文案对齐到 cli/lib/install_command.mjs")
    ap.add_argument("--check", action="store_true", help="只比对，有差异退出 1（默认行为）")
    ap.add_argument("--apply", action="store_true", help="就地改写")
    ap.add_argument("--verbose", action="store_true", help="打印被豁免的文件")
    ap.add_argument("--json", action="store_true", help="机器可读输出")
    a = ap.parse_args(argv)
    if a.apply and a.check:
        print("--apply 和 --check 只能选一个", file=sys.stderr)
        return 2

    try:
        package_name, source = resolve_package_name(verbose=a.verbose)
        pending, waived, binary, seen, tracked = scan(package_name)
    except (ResolveError, OSError, subprocess.SubprocessError) as e:
        print(f"sync_install_copy: {e}", file=sys.stderr)
        return 2

    cmd = f"npx {package_name}"
    if a.json:
        print(json.dumps({
            "package_name": package_name,
            "source": source,
            "command": cmd,
            "tracked_scanned": seen,
            "pending": [{"path": p, "hits": n} for p, n in pending],
            "waived": [{"path": p, "hits": n, "reason": SKIP_PATHS[p]} for p, n in waived],
            "binary_skipped": binary,
        }, ensure_ascii=False, indent=2))
        stale = stale_waivers(waived, tracked)
        if a.check or not a.apply:
            return 1 if pending or stale else 0
        return 0

    if a.apply:
        if not pending:
            print(f"sync_install_copy: 已经全是 `{cmd}`，零改动（{seen} 个已跟踪文件）")
        else:
            written, refused = apply_all(pending, package_name)
            total = sum(n for _, n in pending)
            print(f"sync_install_copy: 改写 {written} 个文件 / {total} 处 → `{cmd}`")
            for top, nf, nh in group_by_top(pending):
                print(f"  {top:<28} {nf:>3} 文件 {nh:>4} 处")
            if refused:
                print("sync_install_copy: 这些文件改写后语法不成立，没有落盘（手工改成 install_command.mjs 的常量）：",
                      file=sys.stderr)
                for rel, err in refused:
                    print(f"  - {rel}：{err}", file=sys.stderr)
                return 2
        after, _, _, _, _ = scan(package_name)
        if after:
            print("sync_install_copy: 改写后仍有残留（改写规则没覆盖到）：", file=sys.stderr)
            for rel, n in after:
                print(f"  {rel}: {n}", file=sys.stderr)
            return 1
        print("sync_install_copy: 复核通过，再跑一次会是零改动（幂等）")
        return 0

    # 默认 / --check
    stale = stale_waivers(waived, tracked)
    if a.verbose or pending:
        if pending:
            print(f"待改（应为 `{cmd}`）：")
            for top, nf, nh in group_by_top(pending):
                print(f"  {top:<28} {nf:>3} 文件 {nh:>4} 处")
            if a.verbose:
                for rel, n in pending:
                    print(f"  - {rel}: {n}")
        if a.verbose and waived:
            print("豁免（由别的生成器产出，见 SKIP_PATHS）：")
            for rel, n in waived:
                print(f"  - {rel}: {n} — {SKIP_PATHS[rel]}")
    if stale:
        print("豁免过期（这些文件里已经没有旧写法了，把它们从 SKIP_PATHS 删掉）：", file=sys.stderr)
        for p in stale:
            print(f"  - {p}", file=sys.stderr)
    broken = [(rel, syntax_error(rel, rewrite((ROOT / rel).read_bytes().decode("utf-8"), package_name)))
              for rel, _ in pending]
    broken = [(rel, err) for rel, err in broken if err]
    if broken:
        print("生成器处理不了（替换会破坏语法，这些要手工改成 install_command.mjs 的常量）：", file=sys.stderr)
        for rel, err in broken:
            print(f"  - {rel}：{err}", file=sys.stderr)
        return 2
    if pending or stale:
        print(f"sync_install_copy: 不一致，运行 python3 ops/ci/sync_install_copy.py --apply", file=sys.stderr)
        return 1
    print(f"sync_install_copy: 全仓一致（`{cmd}`，{seen} 个已跟踪文件，{len(waived)} 个豁免）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
