#!/usr/bin/env python3
# 干什么：对比几条公网入口（国内明文入口 http://IP:端口、Cloudflare、反向隧道……）的两件事，每条测 N 次（默认 10），逐次打印、最后给汇总：
#   1. 握手：TCP 连接 / WS 升级 / Noise 第一来回（复用 probe_ws_phases.py：Core 回 e,ee,s,es 才算成功），成功率和 p50 / 最慢；
#   2. 下载：GET /v1/app/i/<sha16>/<文件>（内容寻址的安装包，不用登录）的前 SIZE_MB（默认 20）MB，MB/s，是否拿满、超时算失败。
#      包地址从该入口自己的 /v1/app/manifest 读（读不到再用 --path）。
#   国内明文入口只跑 Noise 和不带令牌的页面 / health，所以下载测的是「原始吞吐」（反向隧道 + 云主机出口），不含 Noise 加解密；带 Noise 的见 ops/check_noise_http.py。
# 怎么跑：python3 ops/probe_cn_entry.py cn=http://<国内入口IP>:<端口> cf=https://<站点域名> [-n 10] [--size-mb 20] [--bind 本机出口 IP] [--ip cf=1.2.3.4] [--json 结果.json]
#   把 probe_ws_phases.py 和本文件放同一目录，scp 到任意机器都能跑（只用标准库，Python ≥ 3.8）；没有 python 的机器（Windows）用 curl 手工测，见 docs/network-policy.md §10。
# 不改任何东西：握手只走到 Noise 第一来回就断开，不登录、不建设备。
import argparse
import json
import os
import socket
import statistics
import sys
import time
import urllib.request
from urllib.parse import urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import probe_ws_phases as pw  # noqa: E402


def get(url, ip, bind, timeout, rng=None, limit=None):
    """GET url（可钉 IP、绑本机地址）；返回 (状态码, 读到的字节数, 首字节耗时, 总耗时, 响应头 dict)。只读 limit 字节就停。"""
    u = urlsplit(url)
    t0 = time.monotonic()
    s, _ = pw.connect(u, ip, bind, timeout)
    s.settimeout(timeout)
    try:
        path = (u.path or "/") + (("?" + u.query) if u.query else "")
        hdr = f"GET {path} HTTP/1.1\r\nHost: {u.netloc}\r\nConnection: close\r\nUser-Agent: familiar-probe\r\n" + (f"Range: bytes={rng}\r\n" if rng else "") + "\r\n"
        s.sendall(hdr.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            c = s.recv(65536)
            if not c:
                raise ConnectionError("响应头前关闭")
            buf += c
        head, _, body = buf.partition(b"\r\n\r\n")
        lines = head.decode("latin1").split("\r\n")
        status = int(lines[0].split()[1])
        headers = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:])}
        t_first = time.monotonic() - t0
        n = len(body)
        chunks = [body]
        while limit is None or n < limit:
            c = s.recv(262144)
            if not c:
                break
            n += len(c)
            if limit is None:
                chunks.append(c)
        return status, n, t_first, time.monotonic() - t0, headers, (b"".join(chunks) if limit is None else b"")
    finally:
        s.close()


def manifest_path(base, ip, bind, timeout):
    for plat, ch in (("android", "cn"), ("windows", "zh"), ("macos", "zh")):
        try:
            st, _, _, _, _, body = get(f"{base}/v1/app/manifest?platform={plat}&channel={ch}", ip, bind, timeout)
            m = json.loads(body)
            if st == 200 and str(m.get("url", "")).startswith("/v1/app/i/") and int(m.get("size", 0)) > 0:
                return m["url"], int(m["size"])
        except Exception:  # noqa: BLE001
            continue
    return None, 0


def stat(xs, fmt):
    return "—" if not xs else f"p50 {fmt(statistics.median(xs))}  最慢 {fmt(max(xs))}  最快 {fmt(min(xs))}"


def main():
    ap = argparse.ArgumentParser(description="对比几条公网入口的握手成功率和下载速度（头部注释有完整说明）")
    ap.add_argument("entries", nargs="+", help="名字=入口 URL，如 cn=http://59.110.42.197:28810")
    ap.add_argument("-n", type=int, default=10)
    ap.add_argument("--size-mb", type=float, default=20)
    ap.add_argument("--path", default="", help="下载用的 /v1/app/i/<sha16>/<文件>；默认从各入口的 manifest 读")
    ap.add_argument("--ip", action="append", default=[], help="名字=IP：把该入口的域名钉到这个 IP（本机代理 fake-IP 时用）")
    ap.add_argument("--bind", default="", help="本机出口 IP（绕开 VPN / TUN）")
    ap.add_argument("--timeout", type=float, default=25, help="握手超时（下载超时 = 20 倍，至少 120 s）")
    ap.add_argument("--no-handshake", action="store_true")
    ap.add_argument("--no-download", action="store_true")
    ap.add_argument("--json", default="")
    a = ap.parse_args()
    pins = dict(x.split("=", 1) for x in a.ip)
    want = int(a.size_mb * 1024 * 1024)
    dl_timeout = max(120.0, a.timeout * 20)
    out = {"host": socket.gethostname(), "when": time.strftime("%F %T"), "n": a.n, "size_mb": a.size_mb, "entries": {}}
    for spec in a.entries:
        name, _, url = spec.partition("=")
        url = url.rstrip("/")
        ip = pins.get(name, "")
        res = out["entries"][name] = {"url": url}
        if not a.no_handshake:
            ok, bad, tot = [], [], []
            for i in range(a.n):
                t0 = time.monotonic()
                try:
                    t = pw.one(url, ip, a.bind, a.timeout, True)
                    t["total"] = time.monotonic() - t0
                    ok.append(t)
                    tot.append(t["total"])
                    print(f"[{name}] 握手 {i + 1:2d}/{a.n} 成功 {t['total'] * 1000:6.0f} ms  " + " ".join(f"{k}={v * 1000:.0f}" for k, v in t.items() if k != "total"), flush=True)
                except Exception as e:  # noqa: BLE001
                    bad.append(f"{type(e).__name__}:{e}"[:80])
                    print(f"[{name}] 握手 {i + 1:2d}/{a.n} 失败 {time.monotonic() - t0:5.1f}s {bad[-1]}", flush=True)
            res["handshake"] = {"ok": len(ok), "n": a.n, "total_ms": [round(x * 1000) for x in tot], "errors": bad}
            print(f"== [{name}] 握手成功 {len(ok)}/{a.n}  {stat(tot, lambda x: f'{x * 1000:.0f} ms')}", flush=True)
        if not a.no_download:
            path, size = (a.path, 0) if a.path else manifest_path(url, ip, a.bind, a.timeout)
            if not path:
                print(f"[{name}] 下载：读不到 manifest，跳过（用 --path 指定）", flush=True)
                res["download"] = {"skipped": "no manifest"}
                continue
            n_want = min(want, size) if size else want
            speeds, ttfbs, bad = [], [], []
            for i in range(a.n):
                t0 = time.monotonic()
                try:
                    st, n, t_first, t_all, h, _ = get(url + path, ip, a.bind, dl_timeout, rng=f"0-{n_want - 1}", limit=n_want)
                    if st not in (200, 206) or n < n_want:
                        raise ConnectionError(f"状态 {st}，只收到 {n}/{n_want} 字节")
                    sp = n / max(t_all - t_first, 0.001) / 1048576
                    speeds.append(sp)
                    ttfbs.append(t_first)
                    print(f"[{name}] 下载 {i + 1:2d}/{a.n} {n / 1048576:.0f} MB  {sp:6.2f} MB/s  首字节 {t_first * 1000:.0f} ms  总 {t_all:.1f}s", flush=True)
                except Exception as e:  # noqa: BLE001
                    bad.append(f"{type(e).__name__}:{e}"[:80])
                    print(f"[{name}] 下载 {i + 1:2d}/{a.n} 失败 {time.monotonic() - t0:5.1f}s {bad[-1]}", flush=True)
            res["download"] = {"path": path, "ok": len(speeds), "n": a.n, "mb_s": [round(x, 3) for x in speeds], "ttfb_ms": [round(x * 1000) for x in ttfbs], "errors": bad}
            print(f"== [{name}] 下载成功 {len(speeds)}/{a.n}  {stat(speeds, lambda x: f'{x:.2f} MB/s')}  首字节 {stat(ttfbs, lambda x: f'{x * 1000:.0f} ms')}", flush=True)
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
