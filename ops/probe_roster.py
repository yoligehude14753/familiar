#!/usr/bin/env python3
# 干什么：对一台 Core 名册里的每个入口并发 GET /v1/health（只读），打印各入口延迟，并按三端同一套选路规则（web net.ts decideRoute）给出会选哪条。
# 怎么跑：python3 ops/probe_roster.py <url>[=kind] ...   例：python3 ops/probe_roster.py http://192.168.199.118:18810=lan https://core.example.com=public
#        不给 kind 按地址类型猜（同 urlKind）；不给地址时读本机 macOS App 存的名册（defaults dev.yoli.pam.mac roster）。
# 需要：python3、curl；不登录、不改任何东西。
import concurrent.futures, ipaddress, json, os, plistlib, re, subprocess, sys, time

LAN_WAIT = 1.0  # 同 NET.lanWaitMs


def kind_of(u):
    if re.search(r"/h/[a-z2-7]{16}/?$", u): return "relay"
    m = re.match(r"^(https?)://\[?([^/\]]+?)\]?(:\d+)?(/|$)", u)
    if not m: return None
    scheme, host = m.group(1), m.group(2).lower()
    if host in ("localhost", "::1") or host.startswith("127."): return "local"
    try:
        ip = ipaddress.ip_address(host)
        if ip in ipaddress.ip_network("100.64.0.0/10"): return "tailscale"
        return "lan" if ip.is_private or ip.is_link_local else "public"
    except ValueError:
        return "public" if scheme == "https" else "lan"


def tier(k): return 2 if k == "relay" else 0 if k in ("lan", "local") else 1


def probe(u):
    """用 curl（系统 TLS 栈；本机 python 的 ssl 和 Cloudflare 握手会超时），超时同客户端：http 3 s、https 8 s"""
    t0 = time.monotonic()
    p = subprocess.run(["curl", "-s", "-m", "8" if u.startswith("https") else "3", "-w", "\n%{http_code}", u.rstrip("/") + "/v1/health"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    sec = time.monotonic() - t0
    body, _, code = p.stdout.rpartition("\n")
    if p.returncode != 0 or code != "200": return False, sec, f"curl {p.returncode} http {code}"
    try: o = json.loads(body or "{}")
    except ValueError: o = {}
    ok = o.get("draining") is not True and o.get("role", "primary") in ("primary", "hybrid", "local")
    return ok, sec, o.get("role", "-")


def decide(entries, results):
    """results: url -> (ok, sec)；按回来先后模拟 decideRoute"""
    arrivals = sorted((s, i) for i, (u, _) in enumerate(entries) for ok, s, _ in [results[u]] if ok)
    tiers = [tier(k) for _, k in entries]
    lan_done = max([results[u][1] for (u, k) in entries if tier(k) == 0] or [0])
    for t in (0, 1, 2):
        hits = [(s, i) for s, i in arrivals if tiers[i] == t]
        if hits:
            s, i = hits[0]
            if t > 0 and any(x == 0 for x in tiers): s = max(s, min(LAN_WAIT, lan_done))  # 公网先通时还等局域网
            if t > 1: s = max(s, max(results[u][1] for (u, k) in entries if tier(k) == 1))  # 中继要等前两档都出结果
            return entries[i][0], s
    return None, max(r[1] for r in results.values())


def stored_roster():
    p = os.path.expanduser("~/Library/Preferences/dev.yoli.pam.mac.plist")
    r = plistlib.load(open(p, "rb")).get("roster") if os.path.exists(p) else None
    return [(e["url"], e.get("kind")) for e in json.loads(r)] if r else []


def main():
    entries = [(a.split("=")[0], a.split("=")[1] if "=" in a else None) for a in sys.argv[1:]] or stored_roster()
    entries = [(u.rstrip("/"), k or kind_of(u)) for u, k in entries]
    with concurrent.futures.ThreadPoolExecutor(len(entries)) as ex:
        results = dict(zip([u for u, _ in entries], ex.map(lambda e: probe(e[0]), entries)))
    for u, k in entries:
        ok, s, note = results[u]
        print(f"{'通 ' if ok else '不通'}  {s * 1000:7.0f} ms  {k or '?':9}  {u}  ({note})")
    pick, s = decide(entries, results)
    print(f"选路结果：{pick or '都不通'}（约 {s * 1000:.0f} ms 定下）")


if __name__ == "__main__":
    main()
