"""公开站点（site/）：整个主机名进 Worker，只把 Core 的路径转源站，别的回 404 页；下载链接带版本号。

Worker 的路由逻辑在 site/test/worker.test.mjs（node --test），这里跑它并核对 wrangler 配置与页面。
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SITE = ROOT / "site"


def _jsonc(p: Path) -> dict:
    return json.loads("\n".join(line for line in p.read_text().splitlines() if not line.lstrip().startswith("//")))


def test_wrangler_whole_host_through_worker():
    cfg = _jsonc(SITE / "wrangler.jsonc")
    assert cfg["main"] == "./worker.js"
    assert cfg["assets"]["binding"] == "ASSETS"
    assert cfg["assets"].get("not_found_handling") == "none"  # 静态文件找不到才进 worker.js，由它决定转源站还是 404
    assert not cfg["assets"].get("run_worker_first")  # _headers / _redirects 照常生效
    assert [r["pattern"].split("/", 1)[1] for r in cfg["routes"]] == ["*"]


def test_404_page_links_download():
    s = (SITE / "public" / "404.html").read_text()
    assert 'href="/download"' in s and "加入链接" in s
    assert not (SITE / "public" / "index.html").exists()  # 根路径是网页版入口：站点不能放 index.html 把它盖掉


def test_download_links_versioned():
    s = (SITE / "public" / "_site" / "site.js").read_text()
    # https 国内镜像探通了才做主按钮、Cloudflare 链接退成「备用下载」；探不通 / 没探完主按钮仍是 Cloudflare 主链接。
    # http 镜像不能做成下载链接（https 页面点 http 下载会被浏览器拦），只给「复制国内备用链接」
    assert "a.href = viaMirror ? secureMirror : versioned(e)" in s and "alt.href = viaMirror ? versioned(e) : secureMirror" in s
    assert "alt.href = '#'" in s and "plainMirror" in s and "a.href = mirror" not in s
    assert re.search(r"'v=' \+ encodeURIComponent", s)


def test_download_fetches_have_timeout_and_pages_use_show_downloads():
    """11-16 sunny：manifest 回源挂住时 Promise.all 让所有下载按钮停在「…」。getJSON 必须带超时、页面不再 await 整批。"""
    s = (SITE / "public" / "_site" / "site.js").read_text()
    assert "Promise.all([\n      getJSON" not in s and "AbortController" in s and "TIMEOUTS" in s
    for page in ("s.html", "download.html"):
        h = (SITE / "public" / page).read_text()
        assert "P.showDownloads()" in h and "await P.loadDownloads" not in h
        assert "dl_wait: '…'" not in h  # 等待态要有字，不是一个「…」


@pytest.mark.skipif(shutil.which("node") is None, reason="没有 node")
def test_worker_routes_node():
    r = subprocess.run(["node", "--test", str(SITE / "test" / "worker.test.mjs")], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]
