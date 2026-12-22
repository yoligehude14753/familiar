#!/usr/bin/env python3
"""干什么：站点发布前断言口令页 /s 真能拿到「认口令」的那份脚本。

为什么要有这道闸：s.html 只读 /_site/codes.generated.js 给的 window.FAMILIAR_CODES（前缀、历史前缀、归一化都只在那份
生成物里，页面不许写第二处）。那份文件要是没生成、没进发布目录、被 404 或被 CSP 挡下，页面不会报错，只会把所有口令
都说成「这个链接里没有口令」——用户以为口令失效，朋友那边却什么都没坏。页面自己会显式提示「资源没加载完整」，
但那只是兜底；真发布出去之前，这里先让「引用与文件」对不上就停下来。

查三件事（缺一条都算失败）：
  1. s.html 里有一条 <script src> 指向 <站点根>/_site/codes.generated.js（绝对 /_site/… 或相对路径都认）；
  2. 那个路径在发布目录里真有这个文件，且不是空文件；
  3. 文件确实是生成物：里面有 `window.FAMILIAR_CODES` 与 `findCode`（只拷了个空壳等于没认口令的规则）；
  外加：s.html 自己读的也是 window.FAMILIAR_CODES（改页面时把兜底分支改坏的情况）。

怎么跑：
  python3 ops/ci/check_site_codes_ref.py                 查仓库里的 site/public
  python3 ops/ci/check_site_codes_ref.py --site DIR      查渲染后的发布目录（ops/publish_public.sh 换了站点域名时先渲染再发）
  python3 ops/ci/check_site_codes_ref.py --quiet         只在失败时打印
退出码：0 通过；1 有上面那几类问题；2 参数或目录不对。
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DEFAULT_SITE = REPO / "site/public"
CODES_FILE = "_site/codes.generated.js"          # 站点根的相对路径（页面里引用它，发布目录里也必须有）
CODES_NAME = "codes.generated.js"
PAGE = "s.html"
GLOBAL = "window.FAMILIAR_CODES"
SCRIPT_SRC_RE = re.compile(r"<script\b[^>]*\bsrc\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)
# 生成物里必须有的两样：浏览器全局 + 在文字里找口令的那一步（只拷空壳 = 认不出任何口令）
CODES_MARKERS = ("window.FAMILIAR_CODES", "findCode")


def _clean_url(src: str) -> str:
    """去掉查询串和片段：/_site/codes.generated.js?v=2 → /_site/codes.generated.js"""
    return re.split(r"[?#]", src.strip(), maxsplit=1)[0]


def _resolve(site: Path, ref: str) -> Path | None:
    """页面的 src（以 / 开头的站点绝对路径，或相对 s.html 的路径）→ 发布目录里的真实文件；越出站点根就回 None。"""
    path = _clean_url(ref)
    if not path:
        return None
    rel = path.lstrip("/") if path.startswith("/") else path
    target = (site / rel).resolve()
    try:
        target.relative_to(site.resolve())
    except ValueError:
        return None
    return target


def problems(site: Path) -> list[str]:
    """发布目录 site 的问题清单（空 = 可以发布）"""
    page = site / PAGE
    if not page.is_file():
        return [f"{page.relative_to(REPO) if page.is_relative_to(REPO) else page} 不存在：发布目录里没有口令页"]
    html = page.read_text(encoding="utf-8")
    out: list[str] = []
    refs = [s for s in SCRIPT_SRC_RE.findall(html) if _clean_url(s).rstrip("/").endswith(CODES_NAME)]
    if not refs:
        out.append(
            f"{PAGE} 没有引用 {CODES_FILE}：页面拿不到 {GLOBAL}，"
            "结果就是所有口令都被说成「这个链接里没有口令」"
        )
    if GLOBAL not in html:
        out.append(f"{PAGE} 里读的不是 {GLOBAL}（改页面时把认口令的那条路改坏了）")
    for ref in refs:
        target = _resolve(site, ref)
        if target is None:
            out.append(f"{PAGE} 引用了站点目录之外的脚本：{ref}")
            continue
        if not target.is_file():
            out.append(f"{PAGE} 引用 {ref}，但发布目录里没有这个文件（{target}）：生成物没生成或没拷进发布目录")
            continue
        if target.stat().st_size == 0:
            out.append(f"{ref} 是空文件（{target.stat().st_size} 字节）：页面会认不出任何口令")
            continue
        text = target.read_text(encoding="utf-8", errors="replace")
        missing = [m for m in CODES_MARKERS if m not in text]
        if missing:
            out.append(f"{ref} 里缺 {missing}：这不像是 ops/ci/gen_codes.py 的生成物，认口令的规则不会生效")
    return out


def _utf8_console() -> None:
    """让控制台按 UTF-8 输出：中文 Windows 的控制台/管道编码是 cp936（gbk），本脚本打的 ✓ / ✗ 会直接抛
    UnicodeEncodeError（'gbk' codec can't encode character '\\u2713'）把脚本崩掉——崩掉的退出码和「有引用问题」
    的退出码混在一起，调用方会得到误导结论。errors='replace' 保证就算终端编码不能改也只会显示成 '?'，不会崩。
    sys.stdout.reconfigure 是 3.7+ 才有的；更老的解释器没有这个属性，保持原样即可（那上面的报错也只是一行乱码）。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError, OSError):
            pass


def main(argv: list[str] | None = None) -> int:
    _utf8_console()
    ap = argparse.ArgumentParser(description="发布前核对口令页对 /_site/codes.generated.js 的引用与文件是否存在")
    ap.add_argument("--site", default=str(DEFAULT_SITE), help=f"发布目录（默认 {DEFAULT_SITE.relative_to(REPO)}）")
    ap.add_argument("--quiet", action="store_true", help="通过时不打印")
    args = ap.parse_args(argv)
    site = Path(args.site)
    if not site.is_dir():
        print(f"✗ {site} 不是目录：没有可核对的发布目录", file=sys.stderr)
        return 2
    found = problems(site)
    if found:
        print(f"✗ 口令页 /s 拿不到认口令的脚本（{site}）：")
        for p in found:
            print(f"    {p}")
        print("  → 修法：python3 ops/ci/gen_codes.py 重新生成，确认它被拷进发布目录，再发布站点")
        return 1
    ref = next(s for s in SCRIPT_SRC_RE.findall((site / PAGE).read_text(encoding="utf-8"))
               if _clean_url(s).rstrip("/").endswith(CODES_NAME))
    target = _resolve(site, ref)
    if not args.quiet:
        print(f"✓ {site}/{PAGE} → {ref}（{target.stat().st_size} 字节）：口令页能拿到 {GLOBAL}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
