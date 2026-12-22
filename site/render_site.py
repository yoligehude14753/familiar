#!/usr/bin/env python3
"""把 site/public 渲染成「用自己的站点域名」的一份：官方站点地址（https://familiar.yoliyoli.uk 及其主机名）换成配置表变量 PAM_SITE_URL。
默认（没设或就是官方地址）原样复制，内容逐字节一致；站点的内置默认只在这里（DEFAULT_SITE）和各端 endpoints 里写一次。
用法：python3 site/render_site.py --out <目录>（站点取构建配置文件里的 PAM_SITE_URL）
      官方发布流程发站点时，PAM_SITE_URL 不是官方地址就自动调它，
      再用 `wrangler deploy --assets <目录>` 发布（wrangler.jsonc 的路由和账号要自己改，见 docs/self-host-relay.md「站点」）。
只替换文本文件（html / js / json / md / css / txt / _headers / _redirects）；备用下载站（sslip.io 那条）不动：它是官方备用线路，自建站点要用自己的备用线路请自己改 DEFAULT_MIRROR 或在渲染后替换。
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_SITE = "https://familiar.yoliyoli.uk"
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "core" / "src"))
from pam.conf import config_table  # noqa: E402
TEXT = {".html", ".js", ".json", ".md", ".css", ".txt", ".svg", ".xml", ""}


def check_site(raw: str) -> str:
    s = (raw or "").strip().rstrip("/") or DEFAULT_SITE
    u = urlsplit(s)
    if u.scheme != "https" or not u.hostname or u.username or u.password or u.query or u.fragment or u.path:
        raise SystemExit("PAM_SITE_URL 必须是 https://域名（无凭据、路径、查询或片段）")
    return s


def render(src: Path, out: Path, site: str) -> int:
    """复制 src 到 out，文本里的官方站点地址换成 site；返回替换过的文件数"""
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(src, out)
    if site == DEFAULT_SITE:
        return 0
    old_host, new_host, n = urlsplit(DEFAULT_SITE).hostname, urlsplit(site).hostname, 0
    for p in out.rglob("*"):
        if not p.is_file() or p.suffix.lower() not in TEXT:
            continue
        try:
            s = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        t = s.replace(DEFAULT_SITE, site).replace(old_host, new_host)
        if t != s:
            p.write_text(t, encoding="utf-8")
            n += 1
    return n


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", required=True, help="输出目录（会先清空）")
    ap.add_argument("--src", default=str(HERE / "public"))
    ap.add_argument("--site", default="", help="站点地址（测试用）；默认取构建配置文件里的 PAM_SITE_URL（没写 = 官方）")
    a = ap.parse_args(argv)
    site = check_site(a.site or config_table.build_get("PAM_SITE_URL"))
    n = render(Path(a.src), Path(a.out), site)
    print(f"站点 {site}：已渲染到 {a.out}（替换了 {n} 个文件）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
