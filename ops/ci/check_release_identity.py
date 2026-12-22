#!/usr/bin/env python3
"""发布身份门禁：npm 包名与安装命令文案的一致性、以及"要发布的那个名字在 registry 上确实没人占"。

拦的是什么（M-02）：`cli/package.json` 曾经叫 familiar，而 npm 上的 familiar 是别人的 Git 工具（0.2.0），
线上下载页还在教用户跑 `npx familiar install` —— 用户照做装的是别人的 CLI，本产品一个字节没装上。
包名、命令文案、bin 名、registry 占用四件事，任何一件漂了都不该发布。

查什么：
  1. cli/package.json 的 name == cli/lib/install_command.mjs 的 PACKAGE_NAME（唯一来源），且带作用域
  2. bin 里只有一个 familiar（装的是新包，打的还是 familiar 这个命令名），指向的文件在
  3. 带作用域的包 publishConfig.access == public（不写发布会变成私有包，用户 npx 拉不到）
  4. 全仓已跟踪文件里旧写法 `npx familiar` 为 0（豁免见 ops/ci/sync_install_copy.py 的 SKIP_PATHS，
     且豁免过期也算失败：修完之后豁免必须删掉，不留"永久绿"的白名单）
  5. `npm view <name> version` 必须 404（名字没被占）；403 不是 404 —— registry 拒绝查询（限流 / 要 token）时
     什么都没证明，按 UNVERIFIED 处理，不当成「名字没被占」

用法：
  python3 ops/ci/check_release_identity.py             # 发布前：连 registry 查，查不到就失败（fail-closed）
  python3 ops/ci/check_release_identity.py --offline   # 本机 / pre-push：跳过 npm 查询，打印 UNVERIFIED: npm namespace
  python3 ops/ci/check_release_identity.py --json      # 机器可读

退出码：0 通过（或离线跳过 registry 检查）／1 有一项不过／2 工具缺失或基础设施错误（npm、node、git 不在、registry 连不上）
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import sync_install_copy as copy  # noqa: E402

ROOT = copy.ROOT
CLI = ROOT / "cli"
PKG = CLI / "package.json"
NPM_TIMEOUT_S = 60


def _fail(msg: str) -> None:
    print(f"✗ {msg}", file=sys.stderr)


def _ok(msg: str) -> None:
    print(f"✓ {msg}")


def check_package_json(package_name: str) -> list[str]:
    if not PKG.is_file():
        return [f"{PKG.relative_to(ROOT)} 不存在"]
    try:
        pkg = json.loads(PKG.read_text("utf-8"))
    except (OSError, ValueError) as e:
        return [f"{PKG.relative_to(ROOT)} 读不出来（{e}）"]
    bad: list[str] = []
    if pkg.get("name") != package_name:
        bad.append(f"cli/package.json 的 name 是 {pkg.get('name')!r}，install_command.mjs 的 PACKAGE_NAME 是 {package_name!r}："
                   "两处必须是同一个（改包名改 install_command.mjs，再同步 package.json）")
    if not (isinstance(pkg.get("name"), str) and pkg["name"].startswith("@") and "/" in pkg["name"]):
        bad.append(f"包名 {pkg.get('name')!r} 没有作用域：不带作用域的名字在 registry 上跟别人的包直接撞名")
    bin_field = pkg.get("bin")
    if bin_field != {"familiar": "bin/familiar.mjs"}:
        bad.append(f"bin 必须只有 familiar 一个命令且指向 bin/familiar.mjs，现在是 {bin_field!r}")
    if not (CLI / "bin" / "familiar.mjs").is_file():
        bad.append("cli/bin/familiar.mjs 不存在：bin 指的文件得在包里")
    if isinstance(pkg.get("name"), str) and pkg["name"].startswith("@") and (pkg.get("publishConfig") or {}).get("access") != "public":
        bad.append("带作用域的包必须写 publishConfig.access = public，否则 npm publish 会按私有包处理，npx 拉不到")
    for field in ("files", "scripts", "keywords", "description"):
        blob = json.dumps(pkg.get(field), ensure_ascii=False)
        if copy.LEGACY_RE.search(blob):
            bad.append(f"package.json 的 {field} 里还有旧命令 `npx familiar`")
    return bad


def check_copy() -> tuple[list[str], list[str], str]:
    """返回 (待改文件, 豁免过期项, 一句话摘要)。"""
    package_name, _ = copy.resolve_package_name()
    pending, waived, _binary, seen, tracked = copy.scan(package_name)
    bad: list[str] = []
    if pending:
        bad.append("全仓还有旧命令 `npx familiar`（应为 `npx %s`）：%s" % (package_name, "、".join(f"{p}×{n}" for p, n in pending)))
    # 豁免过期由 sync_install_copy 判（它知道哪些文件已经被跟踪：还没 add 的生成器不能算过期）
    stale = copy.stale_waivers(waived, tracked)
    if stale:
        bad.append("豁免过期（这些文件里已经没有旧命令了，把它们从 sync_install_copy.py 的 SKIP_PATHS 删掉）：" + "、".join(stale))
    summary = f"{seen} 个已跟踪文件里旧命令 {sum(n for _, n in pending)} 处，豁免 {len(waived)} 个文件"
    return bad, [f"{p}（{copy.SKIP_PATHS[p]}）" for p, _ in waived], summary


def check_npm(package_name: str, offline: bool, verbose: bool) -> tuple[list[str], list[str], str | None]:
    """返回 (错误, 提示, UNVERIFIED 原因)。UNVERIFIED 为 None 表示真的查过。"""
    if offline:
        return [], [], "npm namespace"
    npm = shutil.which("npm")
    if not npm:
        return ["npm 不在 PATH：没法确认 registry 上这个名字没被占（发布机上装 npm，或加 --offline 明确标注未验证）"], [], None
    try:
        r = subprocess.run([npm, "view", package_name, "version"], capture_output=True, text=True, encoding="utf-8",
                           timeout=NPM_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError) as e:
        return [f"npm view 跑不起来（{e}）"], [], None
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode == 0:
        version = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else "?"
        return [f"registry 上 {package_name} 已经存在（version {version}）：发布前换一个包名，否则发的是别人的位置"], [], None
    if "E404" in out or "404 Not Found" in out:
        return [], [], None
    if "E403" in out or "403 Forbidden" in out:
        # 403 = registry 不肯回答（限流 / 需要 token / 企业代理），不是「这个名字没人占」。
        # 以前这里当 404 过，后面就打印「registry 上 X 不存在（npm view 404）」——一句没被证实的话。
        return [], [], "npm namespace（registry 拒绝查询 E403：限流 / 需要 token，名字是否被占没被验证）"
    # 连不上 registry：和"没查"等价，按 fail-closed 处理（发布前必须查通；本机用 --offline 显式标注）
    hint = [ln.strip() for ln in out.strip().splitlines() if ln.strip()][:2]
    return [f"查不到 registry（{package_name}）：{' / '.join(hint)}", "发布前要查通；只是想跑本地门禁就加 --offline"], [], f"npm namespace（连不上 registry）"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="发布身份门禁：包名、安装命令文案、bin、registry 占用")
    ap.add_argument("--offline", action="store_true", help="跳过 npm view，打印 UNVERIFIED: npm namespace")
    ap.add_argument("--json", action="store_true", help="机器可读输出")
    ap.add_argument("--verbose", action="store_true", help="打印豁免清单与每项检查")
    a = ap.parse_args(argv)

    try:
        package_name, source = copy.resolve_package_name(verbose=a.verbose)
    except (copy.ResolveError, OSError, subprocess.SubprocessError) as e:
        print(f"check_release_identity: {e}", file=sys.stderr)
        return 2

    errors: list[str] = []
    errors += check_package_json(package_name)
    copy_bad, waived, copy_summary = check_copy()
    errors += copy_bad
    npm_bad, npm_hint, unverified = check_npm(package_name, a.offline, a.verbose)
    errors += npm_bad

    if a.json:
        print(json.dumps({
            "package_name": package_name,
            "package_name_source": source,
            "install_cmd": f"npx {package_name} install",
            "uninstall_cmd": f"npx {package_name} uninstall",
            "unverified": unverified,
            "waived": waived,
            "errors": errors,
            "ok": not errors,
        }, ensure_ascii=False, indent=2))
        return 1 if errors else 0

    if not errors:
        _ok(f"包名与唯一来源一致：{package_name}（来源：{source}）")
        _ok(f"bin 只有 familiar → bin/familiar.mjs；publishConfig.access = public")
        _ok(f"文案：{copy_summary}")
        if unverified:
            print(f"UNVERIFIED: {unverified} —— 没问 registry 这个名字是否已被占用（--offline 或连不上）；"
                  f"发布前必须在不带 --offline 的情况下跑一次这个脚本")
        else:
            _ok(f"registry 上 {package_name} 不存在（npm view 404），名字未被占用")
        if a.verbose and waived:
            print("豁免（由别的生成器产出，见 sync_install_copy.py 的 SKIP_PATHS）：")
            for w in waived:
                print(f"  - {w}")
        print(f"发布命令文案：npx {package_name} install / npx {package_name} uninstall")
        return 0

    for e in errors:
        _fail(e)
    for h in npm_hint:
        print(f"  {h}", file=sys.stderr)
    if unverified:
        print(f"UNVERIFIED: {unverified}", file=sys.stderr)
    # 工具/基础设施问题按 2 区分于"检查没过"的 1
    infra = any("不在 PATH" in e or "跑不起来" in e or "查不到 registry" in e for e in errors)
    return 2 if infra else 1


if __name__ == "__main__":
    sys.exit(main())
