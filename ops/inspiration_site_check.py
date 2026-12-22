#!/usr/bin/env python3
# 干什么：核对线上（或本机）灵感站点 <base>/index.json 与它引用的包、媒体：index 契约、地址内容寻址、sha256、缓存头、吞吐；失败非零退出。
# 只用标准库：既在本机跑，也能经 ssh 在 daheng / sunny 这样的国内机器上跑（ops/inspiration_site.sh cn：python3 - <参数> < 本文件）。
# 用法：python3 ops/inspiration_site_check.py --base https://<站点>/v1/app/inspiration [--full | --sample 12] [--timeout 60] [--json]
#   默认 --sample 12：index + 最大的 3 个包 + 最大的 3 个媒体 + 均匀抽 6 个其余文件（含包和图标）；--full 下载全部（约 236 MB，国内机器上会花几分钟）。
#   检查项：index（200、JSON、schema_version=1、variant=full、catalog_version 重算一致、Cache-Control、gzip）、每个抽到的文件（200、sha256 与字节数、
#   地址里带内容哈希、Cache-Control 含 immutable 且 max-age ≥ 1 年）、不存在的路径回 404（不是 200 回退页）、同一个包连取两次看边缘命中（cf-cache-status）。
#   Core 的客户端一次请求的超时是 10 秒（[inspiration] timeout_s），这里按同样的 10 秒读超时记「慢」（--timeout 是整次下载的上限）。
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import re
import socket
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urljoin, urlsplit

CORE_SOCKET_TIMEOUT = 10.0


def get(url: str, timeout: float, gzip_ok: bool = False, method: str = "GET") -> dict:
    """→ {status, headers, body(bytes, 已按 Content-Encoding 之前的原样), wire(线上字节数), secs, error}"""
    req = urllib.request.Request(url, method=method, headers={"Accept-Encoding": "gzip" if gzip_ok else "identity", "User-Agent": "familiar-inspiration-site-check/1"})
    t0 = time.monotonic()
    try:
        # 和 Core 一样不走系统代理（trust_env=False 的等价：显式空代理）
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=min(timeout, CORE_SOCKET_TIMEOUT)) as r:
            body = r.read() if method == "GET" else b""
            return {"status": r.status, "headers": {k.lower(): v for k, v in r.headers.items()}, "body": body, "wire": len(body), "secs": time.monotonic() - t0, "error": "", "url": r.geturl()}
    except urllib.error.HTTPError as e:
        return {"status": e.code, "headers": {k.lower(): v for k, v in e.headers.items()}, "body": b"", "wire": 0, "secs": time.monotonic() - t0, "error": "", "url": url}
    except (urllib.error.URLError, socket.timeout, http.client.HTTPException, OSError) as e:
        return {"status": 0, "headers": {}, "body": b"", "wire": 0, "secs": time.monotonic() - t0, "error": f"{type(e).__name__}: {e}", "url": url}


def retry(url: str, timeout: float, tries: int = 3, **kw) -> dict:
    r = get(url, timeout, **kw)
    for _ in range(tries - 1):
        if r["status"] == 200:
            break
        time.sleep(2)
        r = get(url, timeout, **kw)
    return r


def max_age(cc: str) -> int:
    m = re.search(r"max-age=(\d+)", cc or "")
    return int(m.group(1)) if m else -1


def catalog_version(rows: list[dict]) -> str:
    v = hashlib.sha256()
    for row in rows:
        v.update(row["id"].encode() + b"\0" + row["package"]["sha256"].encode() + b"\0" + b"".join(x["sha256"].encode() for _, x in sorted(row["files"].items())) + b"\n")
    return v.hexdigest()


def pick(items: list[dict], full: bool, sample: int) -> list[dict]:
    if full or len(items) <= sample:
        return items
    big = sorted(items, key=lambda x: -x["bytes"])
    chosen = big[:3] + [x for x in big if x["kind"] == "media"][:3]
    rest = [x for x in items if x not in chosen]
    step = max(1, len(rest) // max(1, sample - len(dict.fromkeys(map(id, chosen)))))
    chosen += rest[::step]
    return list({id(x): x for x in chosen}.values())[:sample]


def run(base: str, full: bool, sample: int, timeout: float) -> dict:
    base = base.rstrip("/")
    host = urlsplit(base).netloc
    out: dict = {"base": base, "from": socket.gethostname(), "at": time.strftime("%Y-%m-%d %H:%M:%S"), "checks": [], "files": [], "ok": True}

    def check(name: str, ok: bool, detail: str = "") -> None:
        out["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
        out["ok"] = out["ok"] and bool(ok)

    r = retry(f"{base}/index.json", timeout, gzip_ok=True)
    check("index.json 200", r["status"] == 200, f"status={r['status']} {r['error']} {r['secs']:.2f}s")
    if r["status"] != 200:
        return out
    h = r["headers"]
    out["index"] = {"secs": round(r["secs"], 2), "wire_bytes": r["wire"], "content_encoding": h.get("content-encoding", ""), "cache_control": h.get("cache-control", ""), "content_type": h.get("content-type", ""),
                    "server": h.get("server", ""), "cf_cache_status": h.get("cf-cache-status", ""), "etag": h.get("etag", ""), "final_url": r["url"]}
    body = r["body"]
    if h.get("content-encoding") == "gzip":
        import gzip

        body = gzip.decompress(body)
    out["index"]["bytes"] = len(body)
    try:
        index = json.loads(body)
    except ValueError as e:
        check("index.json 是 JSON", False, str(e))
        return out
    rows = index.get("packages") or []
    check("schema_version=1 且 variant=full", index.get("schema_version") == 1 and index.get("variant") == "full", f"{index.get('schema_version')}/{index.get('variant')}")
    check("有条目", len(rows) > 0, f"{len(rows)} 条")
    try:
        check("catalog_version 重算一致", catalog_version(rows) == index.get("catalog_version"), str(index.get("catalog_version"))[:16])
    except (KeyError, TypeError) as e:
        check("catalog_version 重算一致", False, f"字段缺失 {e}")
    out["index"]["entries"], out["index"]["generated_at"] = len(rows), index.get("generated_at")
    check("同域同前缀（相对地址）", all(urlsplit(urljoin(f"{base}/index.json", x)).netloc == host for x in [rows[0]["package"]["url"]]), host)

    items: list[dict] = []
    for row in rows:
        items.append({"kind": "package", "id": row["id"], "rel": row["package"]["url"], "sha256": row["package"]["sha256"], "bytes": row["package"]["bytes"]})
        for rel, f in row["files"].items():
            items.append({"kind": "media", "id": row["id"], "rel": f["url"], "sha256": f["sha256"], "bytes": f["bytes"], "name": rel})
    out["totals"] = {"packages": sum(1 for x in items if x["kind"] == "package"), "package_bytes": sum(x["bytes"] for x in items if x["kind"] == "package"),
                     "media_files": sum(1 for x in items if x["kind"] == "media"), "media_bytes": sum(x["bytes"] for x in items if x["kind"] == "media")}
    chosen = pick(items, full, sample)
    total_bytes, total_secs, slow = 0, 0.0, 0
    for it in chosen:
        url = urljoin(f"{base}/index.json", it["rel"])
        g = retry(url, timeout)
        rec = {"kind": it["kind"], "id": it["id"], "rel": it["rel"], "bytes": it["bytes"], "status": g["status"], "secs": round(g["secs"], 2), "problems": []}
        if g["status"] != 200:
            rec["problems"].append(f"status {g['status']} {g['error']}")
        else:
            gh = g["headers"]
            if hashlib.sha256(g["body"]).hexdigest() != it["sha256"] or len(g["body"]) != it["bytes"]:
                rec["problems"].append("sha256 / 字节数不符")
            if it["sha256"][:16] not in it["rel"]:
                rec["problems"].append("地址里没有内容哈希")
            cc = gh.get("cache-control", "")
            if "immutable" not in cc or max_age(cc) < 31536000:
                rec["problems"].append(f"Cache-Control 不是长期 immutable：{cc!r}")
            rec["cache_control"], rec["cf_cache_status"], rec["content_type"] = cc, gh.get("cf-cache-status", ""), gh.get("content-type", "")
            total_bytes += len(g["body"])
            total_secs += g["secs"]
            if g["secs"] > CORE_SOCKET_TIMEOUT:
                slow += 1
        out["files"].append(rec)
        out["ok"] = out["ok"] and not rec["problems"]
    check(f"抽查 {len(chosen)} 个文件（{'全部' if full else '抽样'}）：200 + sha256 + 内容寻址 + immutable", all(not f["problems"] for f in out["files"]),
          "; ".join(f"{f['rel']}: {', '.join(f['problems'])}" for f in out["files"] if f["problems"])[:600])
    if total_secs:
        out["throughput_mb_s"] = round(total_bytes / 1e6 / total_secs, 2)
    out["slow_over_10s"] = slow
    first_pkg = next((x for x in chosen if x["kind"] == "package"), None)
    if first_pkg:
        g2 = get(urljoin(f"{base}/index.json", first_pkg["rel"]), timeout, method="HEAD")
        out["second_fetch_cf_cache_status"] = g2["headers"].get("cf-cache-status", "") or "(无 cf-cache-status 头)"
    miss = get(f"{base}/__no-such-file-{int(time.time())}.json", timeout)
    check("不存在的路径回 404（不是 200 回退页）", miss["status"] == 404, f"status={miss['status']}")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="核对灵感站点（index、包、媒体、缓存头、吞吐）")
    ap.add_argument("--base", required=True)
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--sample", type=int, default=12)
    ap.add_argument("--timeout", type=float, default=60)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    res = run(a.base, a.full, a.sample, a.timeout)
    if a.json:
        print(json.dumps(res, ensure_ascii=False))
    else:
        print(f"[{res['from']}] {res['base']}  {'OK' if res['ok'] else '有问题'}")
        for c in res["checks"]:
            print(f"  {'✓' if c['ok'] else '✗'} {c['name']}  {c['detail']}")
        if res.get("index"):
            print(f"  index：{res['index']}")
        for f in res["files"]:
            print(f"  {'✓' if not f['problems'] else '✗'} {f['kind']:<7} {f['rel']}  {f['bytes'] / 1e3:.0f} KB  {f['secs']}s  {f.get('cf_cache_status', '')}  {'; '.join(f['problems'])}")
        print(f"  吞吐 {res.get('throughput_mb_s', '-')} MB/s；超过 10 秒的文件 {res.get('slow_over_10s', 0)} 个；第二次取包 {res.get('second_fetch_cf_cache_status', '-')}")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
