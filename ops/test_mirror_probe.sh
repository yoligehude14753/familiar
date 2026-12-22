#!/usr/bin/env bash
# 干什么：ops/mirror_probe.py 自测 + release_ota.sh 写 mirror 那段的 dry-run（用本地假 HTTP 服务模拟 200 / 206 / 502 / 长度不符 / 404 / 503 / 连不上 / 空响应），
#         以及 release_now.sh 里 mirror 核对步骤的接线检查。不碰任何真机器、不联网。
# 怎么跑：bash ops/test_mirror_probe.sh（全过 exit 0）
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
export OPS_DIR="$HERE" PAM_MIRROR_PROBE_PAUSE=0
exec python3 - <<'PY'
import hashlib, http.server, json, os, pathlib, re, socket, subprocess, sys, tempfile, threading

OPS = pathlib.Path(os.environ["OPS_DIR"])
sys.path.insert(0, str(OPS))
import mirror_probe

fail = 0
def check(name, want, got):
    global fail
    if want == got:
        print(f"ok   {name}")
    else:
        fail = 1
        print(f"FAIL {name}：期望 [{want}] 实际 [{got}]")

SIZE = 4096
hits: dict[str, int] = {}

class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, headers=None, body=b""):
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
    def do_GET(self):
        path = self.path.split("?")[0]
        hits[path] = hits.get(path, 0) + 1
        cache = {"X-Familiar-Cache": "MISS"}
        if path == "/v1/app/manifest":
            q = dict(kv.split("=") for kv in self.path.split("?")[1].split("&"))
            key = f"{q['platform']}-{q['channel']}"
            m = MANIFEST.get(key)
            if m is None: return self._send(404)
            return self._send(200, {"Content-Type": "application/json"}, json.dumps(m).encode())
        if path.startswith("/ok206/"):
            return self._send(206, {**cache, "Content-Range": f"bytes 0-0/{SIZE}"}, b"x")
        if path.startswith("/ok200/"):
            return self._send(200, cache, b"x" * SIZE)
        if path.startswith("/e502/"):
            return self._send(502, cache, b"bad gateway")
        if path.startswith("/badsize/"):
            return self._send(206, {**cache, "Content-Range": f"bytes 0-0/{SIZE + 1}"}, b"x")
        if path.startswith("/np/"):
            return self._send(404, cache, b"")
        if path.startswith("/nf/"):
            return self._send(404, {}, b"")
        if path.startswith("/busy/"):   # 前两次 503（下载口限连），第三次好
            return self._send(503, cache) if hits[path] <= 2 else self._send(206, {**cache, "Content-Range": f"bytes 0-0/{SIZE}"}, b"x")
        if path.startswith("/empty/"):
            self.connection.close(); return
        return self._send(500)

MANIFEST: dict = {}
srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H); srv.daemon_threads = True
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
B = f"http://127.0.0.1:{port}"
s = socket.socket(); s.bind(("127.0.0.1", 0)); dead = s.getsockname()[1]; s.close()   # 没人听的端口

# ── probe_mirror：各种响应 ─────────────────────────────────────
P = lambda path, size=SIZE, **kw: mirror_probe.probe_mirror(f"{B}{path}", size, timeout=5, **kw).code
check("206 且总长 == size → ok", "ok", P("/ok206/a"))
check("200 且 Content-Length == size → ok", "ok", P("/ok200/a"))
check("502（隧道断了）→ unavailable", "unavailable", P("/e502/a"))
check("总长 ≠ size → bad-size", "bad-size", P("/badsize/a"))
check("404 带 X-Familiar-Cache（Core 还没这个包）→ not-published", "not-published", P("/np/a"))
check("404 没带 X-Familiar-Cache（地址写错）→ bad-status", "bad-status", P("/nf/a"))
check("503 限连，重试后好 → ok", "ok", P("/busy/a"))
hits.clear()
check("503 限连，不重试 → unavailable", "unavailable", P("/busy/b", retries=0))
check("空响应（Empty reply）→ unavailable", "unavailable", P("/empty/a"))
check("连不上 → unavailable", "unavailable", mirror_probe.probe_mirror(f"http://127.0.0.1:{dead}/x", SIZE, timeout=2).code)

# ── release_ota.sh 里写 manifest 的真实代码块（抠出来跑）：502 / 长度不符 / 好的 ─────────────────
src = (OPS / "release_ota.sh").read_text()
m = re.search(r"^python3 - \"\$\{OTA\}\" \"\$\{VERSION\}[^\n]*<<'EOF'\n(.*?)\nEOF\n", src, re.S | re.M)
assert m, "release_ota.sh 里找不到写 manifest 的 python 块"
block = m.group(1)
check("release_ota.sh 的 manifest 块调用了探测", True, "mirror_probe.add_mirrors" in block)
check("release_ota.sh 不再无条件写 mirror", False, "m[key][\"mirror\"] =" in block)

def run_block(cn_dl: str):
    with tempfile.TemporaryDirectory() as t:
        d = pathlib.Path(t)
        for k in ("android-cn.apk", "android-global.apk", "macos-zh.zip", "macos-en.zip", "windows-zh.exe", "windows-en.exe", "core-src.zip"):
            (d / k).write_bytes(k.encode() * 3)
        r = subprocess.run([sys.executable, "-", str(d), "0.3.9+1", "1", "n", "", "", cn_dl, str(OPS)], input=block,
                           capture_output=True, text=True, env={**os.environ})
        man = json.loads((d / "ota-manifest.json").read_text()) if (d / "ota-manifest.json").exists() else {}
        return r, man, d

def sha16(name): return hashlib.sha256(name.encode() * 3).hexdigest()[:16]
def size_of(name): return len(name.encode() * 3)
# 第二个假服务：按文件名选行为（BEHAV），「好」的行为返回该文件真实 size
class H3(H):
    BEHAV: dict[str, str] = {}
    def do_GET(self):
        name = self.path.split("/")[-1]
        beh = self.BEHAV.get(name, "ok")
        cache = {"X-Familiar-Cache": "MISS"}
        if beh == "ok":     return self._send(206, {**cache, "Content-Range": f"bytes 0-0/{size_of(name)}"}, b"x")
        if beh == "e502":   return self._send(502, cache, b"")
        if beh == "badsize": return self._send(206, {**cache, "Content-Range": f"bytes 0-0/{size_of(name) + 5}"}, b"x")
        if beh == "np":     return self._send(404, cache, b"")
        return self._send(500)
srv3 = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H3); srv3.daemon_threads = True
threading.Thread(target=srv3.serve_forever, daemon=True).start()
B3 = f"http://127.0.0.1:{srv3.server_address[1]}"

H3.BEHAV = {"android-cn.apk": "ok", "macos-zh.zip": "badsize", "windows-zh.exe": "e502"}
r, man, _ = run_block(B3)
check("块 exit 0（写 manifest 本身不因 mirror 失败）", 0, r.returncode)
check("探测通过的包写了 mirror", f"{B3}/v1/app/i/{sha16('android-cn.apk')}/android-cn.apk", man["android-cn"].get("mirror"))
check("长度不符的包不写 mirror", None, man["macos-zh"].get("mirror"))
check("502 的包不写 mirror", None, man["windows-zh"].get("mirror"))
check("警告里点名并写「不写 mirror」", True, "不写 mirror" in r.stderr and "windows-zh" in r.stderr and "macos-zh" in r.stderr)
check("非中文渠道本来就没有 mirror", None, man["macos-en"].get("mirror"))
check("manifest 其它字段没变（size 是真实文件大小）", size_of("macos-zh.zip"), man["macos-zh"]["size"])

H3.BEHAV = {"android-cn.apk": "np", "macos-zh.zip": "np", "windows-zh.exe": "np"}
r, man, _ = run_block(B3)
check("部署前 404（带缓存头，回源通）→ 三个都写 mirror", 3, sum(1 for k in ("android-cn", "macos-zh", "windows-zh") if man[k].get("mirror")))

r, man, _ = run_block(f"http://127.0.0.1:{dead}")
check("下载口整个连不上 → 一个 mirror 都不写、块 exit 0", (0, 0), (r.returncode, sum(1 for k in man if man[k].get("mirror"))))

r, man, _ = run_block("")
check("没配 HA_CN_DL_URL → 不探测不写", (0, 0), (r.returncode, sum(1 for k in man if man[k].get("mirror"))))

# ── 部署后核对（check）和常驻监控（watch）──────────────────────
with tempfile.TemporaryDirectory() as t:
    f = pathlib.Path(t) / "m.json"
    H3.BEHAV = {}
    ent = lambda n: {"file": n, "size": size_of(n), "mirror": f"{B3}/v1/app/i/{sha16(n)}/{n}"}
    f.write_text(json.dumps({"android-cn": ent("android-cn.apk"), "macos-zh": ent("macos-zh.zip"), "macos-en": {"file": "x", "size": 1}}))
    run = lambda *a: subprocess.run([sys.executable, str(OPS / "mirror_probe.py"), *a], capture_output=True, text=True)
    r = run("check", str(f)); check("check：全通 exit 0", 0, r.returncode)
    H3.BEHAV = {"macos-zh.zip": "e502"}
    r = run("check", str(f)); check("check：有 502 → exit 1 并打 FAIL 行", (1, True), (r.returncode, "FAIL macos-zh" in r.stdout))
    H3.BEHAV = {"macos-zh.zip": "np"}
    r = run("check", str(f)); check("check：部署后 404 不接受（包没上去）→ exit 1", 1, r.returncode)
    f.write_text(json.dumps({"macos-en": {"file": "x", "size": 1}}))
    r = run("check", str(f)); check("check：没有 mirror → exit 0", 0, r.returncode)

    H3.BEHAV = {}
    MANIFEST.clear()
    for plat, ch, name in (("windows", "zh", "windows-zh.exe"), ("macos", "zh", "macos-zh.zip"), ("android", "cn", "android-cn.apk")):
        MANIFEST[f"{plat}-{ch}"] = {"url": f"/v1/app/i/{sha16(name)}/{name}", "size": size_of(name), "mirror": f"{B3}/v1/app/i/{sha16(name)}/{name}"}
    r = run("watch", B); check("watch：三个 mirror 都通 exit 0", 0, r.returncode)
    H3.BEHAV = {"windows-zh.exe": "e502"}
    r = run("watch", B); check("watch：一个 502 → exit 1", (1, True), (r.returncode, "FAIL windows-zh" in r.stdout))
    r = run("watch", f"http://127.0.0.1:{dead}"); check("watch：读不到 manifest → exit 3", 3, r.returncode)
    MANIFEST.clear()
    r = run("watch", B); check("watch：manifest 取不到（404）→ exit 3", 3, r.returncode)

# ── release_now.sh 接线：核对步骤在、不通记 RELEASE_WARNS、不回滚 ───────────────
now = (OPS / "release" / "tools" / "release_now.sh").read_text()
check("release_now.sh 有 mirror-check 步骤", True, "step mirror-check" in now and "mirror_probe.py check" in now)
check("release_now.sh 不通记入 RELEASE_WARNS", True, "RELEASE_WARNS=\"${RELEASE_WARNS:+$RELEASE_WARNS }mirror:" in now)
check("mirror-check 在 core-health 之后（不拦回滚路径）", True, now.index("step mirror-check") > now.index("guard_clear"))

print("全部通过" if not fail else "有失败")
sys.exit(fail)
PY
