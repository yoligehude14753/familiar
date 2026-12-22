#!/usr/bin/env python3
# 干什么：灵感库对外内容的零命中检查——疑似密钥、工作机路径（/Users/… /home/… C:\Users\… ~/Documents/…）、内部主机名 / 内网地址（heyi、daheng、sunny、10.x、192.168.x、100.64–127 tailscale、sslip…）、
#   账户名和个人邮箱。规则只有一处定义（core/scripts/inspiration_publish_rules.py，生成时的脱敏和这里的检查用同一套），有任何命中就退出非零。
# 怎么跑：
#   ops/inspiration_public_scan.py [--dir DIR ...] [--live BASE] [--json]
#     --dir   一份生成好的目录（index.json + packages/*.tar.gz + media/…）；不给时扫 core/src/pam/data/inspiration-seed（安装包自带的目录）
#     --live  线上站点（如 https://<站点域名>/v1/app/inspiration）：下载 index.json 和每个包，扫公开可读的文本（媒体按 sha256 与本地一致，不重复下）
#   ops/inspiration_site.sh verify 会把这几项都跑一遍。
# 退出码：0 = 零命中；1 = 有命中（打印类别、数量、样例位置；密钥只报位置不显示内容）；2 = 用法 / 取不到。
from __future__ import annotations

import argparse
import gzip
import io
import json
import sys
import tarfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urljoin

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "core" / "scripts"))
import inspiration_publish_rules as rules  # noqa: E402

SEED = REPO / "core" / "src" / "pam" / "data" / "inspiration-seed"


def fetch(url: str, timeout: float = 120, tries: int = 6) -> bytes:
    last: Exception | None = None
    for i in range(tries):
        if i:
            time.sleep(min(2 * i, 8))  # 线路偶发 EOF / 重置：退避重试，取不到才报「取不到」（退出码 2，不是命中）
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "familiar-inspiration-scan"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read()
                return gzip.decompress(body) if r.headers.get("Content-Encoding") == "gzip" else body
        except (urllib.error.URLError, OSError) as e:
            last = e
    raise OSError(f"取不到 {url}：{last}")


def scan_live(base: str) -> dict:
    base = base.rstrip("/")
    index_url = f"{base}/index.json"
    index_raw = fetch(index_url)
    found: list = []
    counts: dict = {}
    kind = {"text": 0, "binary": 0}
    rules._scan_member("index.json", index_raw, found, counts, kind)
    rows = json.loads(index_raw).get("packages") or []
    for row in rows:
        blob = fetch(urljoin(index_url, row["package"]["url"]))
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz", encoding="utf-8") as tar:
            for m in tar:
                if m.isfile():
                    rules._scan_member(f"{row['package']['url']}:{m.name}", tar.extractfile(m).read(), found, counts, kind)
    return {"root": base, "ok": not counts, "hits": counts, "found": found, "scanned": {**kind, "entries": len(rows)}}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="灵感库对外内容零命中检查")
    ap.add_argument("--dir", action="append", type=Path, default=[], help="生成好的目录（可多个）")
    ap.add_argument("--live", help="线上站点 base（…/v1/app/inspiration）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    dirs = a.dir or ([] if a.live else [SEED])
    results = []
    try:
        for d in dirs:
            if not (d / "index.json").is_file():
                print(f"✗ {d} 里没有 index.json", file=sys.stderr)
                return 2
            results.append(rules.scan_dir(d))
        if a.live:
            results.append(scan_live(a.live))
    except (OSError, ValueError, KeyError) as e:
        print(f"✗ {e}", file=sys.stderr)
        return 2
    ok = all(r["ok"] for r in results)
    if a.json:
        print(json.dumps({"ok": ok, "results": results}, ensure_ascii=False))
    else:
        for r in results:
            s = r["scanned"]
            print(f"{'✓' if r['ok'] else '✗'} {r['root']}：{s['entries']} 个条目，扫了 {s['text']} 个文本 / {s['binary']} 个二进制文件，"
                  + ("零命中" if r["ok"] else f"命中 {r['hits']}"))
            for f in r["found"][:15]:
                print(f"    [{f['category']}] {f['where']}  {f['match']}")
        print("通过：零命中" if ok else "不通过：有命中，不能发布")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
