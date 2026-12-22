#!/usr/bin/env bash
# 干什么：ops/cn_path_check.sh（常驻监控的国内路径探测）自测：本地假 HTTP 服务模拟国内入口 / 下载口 / manifest，PATH 里放假 ssh 模拟 familiar-cn1 的重启次数。
#         不碰任何真机器、不联网。顺带核对 entry_monitor.sh / install_entry_monitor.sh / 示例配置的接线。
# 怎么跑：bash ops/test_cn_path_check.sh（全过 exit 0）
set -uo pipefail
export OPS_DIR="$(cd "$(dirname "$0")" && pwd)" PAM_MIRROR_PROBE_PAUSE=0
exec python3 - <<'PY'
import http.server, json, os, pathlib, subprocess, sys, tempfile, threading

OPS = pathlib.Path(os.environ["OPS_DIR"])
fail = 0
def check(name, want, got):
    global fail
    if want == got: print(f"ok   {name}")
    else: fail = 1; print(f"FAIL {name}：期望 [{want}] 实际 [{got}]")

FILES = {"windows-zh.exe": 1111, "macos-zh.zip": 2222, "android-cn.apk": 3333}
PLAT = {"windows": ("zh", "windows-zh.exe"), "macos": ("zh", "macos-zh.zip"), "android": ("cn", "android-cn.apk")}
state = {"health": 200, "bad": set(), "no_mirror": False}

class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, headers=None, body=b""):
        self.send_response(code)
        for k, v in (headers or {}).items(): self.send_header(k, v)
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        path, _, qs = self.path.partition("?")
        if path == "/v1/health": return self._send(state["health"], {}, b"{}")
        if path == "/v1/app/manifest":
            q = dict(kv.split("=") for kv in qs.split("&")); name = PLAT[q["platform"]][1]
            m = {"url": f"/v1/app/i/0123456789abcdef/{name}", "size": FILES[name]}
            if not state["no_mirror"]: m["mirror"] = f"http://127.0.0.1:{PORT}/v1/app/i/0123456789abcdef/{name}"
            return self._send(200, {}, json.dumps(m).encode())
        if path.startswith("/v1/app/i/"):
            name = path.rsplit("/", 1)[1]
            if name in state["bad"]: return self._send(502, {"X-Familiar-Cache": "MISS"})
            return self._send(206, {"X-Familiar-Cache": "HIT", "Content-Range": f"bytes 0-0/{FILES[name]}"}, b"x")
        return self._send(404)

srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H); srv.daemon_threads = True
PORT = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{PORT}"

tmp = pathlib.Path(tempfile.mkdtemp())
(tmp / "bin").mkdir(); (tmp / "state").mkdir()
# 假 ssh：FAKE_SSH_OUT 文件有内容就原样打印（模拟 systemctl --user show），没有这个文件就像 ssh 不通一样退出 255
(tmp / "bin" / "ssh").write_text('#!/bin/bash\n[ -f "$FAKE_SSH_OUT" ] || exit 255\ncat "$FAKE_SSH_OUT"\n'); (tmp / "bin" / "ssh").chmod(0o755)
out_file = tmp / "ssh_out"

def set_restarts(n, active="active"):
    out_file.write_text(f"NRestarts={n}\nActiveState={active}\n")

def run(**over):
    env = {**os.environ, "PATH": f"{tmp/'bin'}:{os.environ['PATH']}", "FAKE_SSH_OUT": str(out_file),
           "CN_ENTRY_URL": URL, "CN_MANIFEST_BASE": URL, "CN_TUNNEL_HOST": "daheng-fake", "CN_STATE_DIR": str(tmp / "state"),
           "CN_RESTART_DELTA": "10", "CN_PROBE_PY": str(OPS / "mirror_probe.py"), "CN_SSH_TIMEOUT_S": "10", **over}
    r = subprocess.run(["bash", str(OPS / "cn_path_check.sh")], capture_output=True, text=True, env=env)
    return r.returncode, r.stdout

set_restarts(100)
rc, out = run(); check("全部正常 → exit 0", 0, rc)
check("第一轮记下重启次数基线", True, "第一轮，记下基线" in out)
check("国内入口 200 报 OK", True, "OK 国内入口" in out and "200" in out)
check("下载口 3 个包都对上", True, "3 个包都 200/206" in out)

set_restarts(101); rc, out = run(); check("重启 +1 → 正常", (0, True), (rc, "+1" in out))
set_restarts(401); rc, out = run()
check("重启 +300 → PROBLEM exit 1", (1, True), (rc, "PROBLEM familiar-cn1.service" in out and "重启了 300 次" in out))
set_restarts(5); rc, out = run(); check("重启次数变小（单元被手动重启）→ 正常", (0, True), (rc, "重新计数" in out))
set_restarts(15); rc, out = run(CN_RESTART_DELTA="10"); check("涨幅刚好 = 阈值 10 → 告警", 1, rc)
set_restarts(16); rc, out = run(CN_RESTART_DELTA="10"); check("涨幅 1 → 不告警", 0, rc)

state["health"] = 502; rc, out = run(); check("国内入口 502 → PROBLEM exit 1", (1, True), (rc, "PROBLEM 国内入口" in out and "502" in out))
state["health"] = 200
state["bad"] = {"windows-zh.exe"}; rc, out = run()
check("下载口一个包 502 → PROBLEM 点名 windows-zh", (1, True), (rc, "PROBLEM 国内下载口 FAIL windows-zh" in out))
check("另外两个包不报", False, "macos-zh" in out.replace("OK", "") and "PROBLEM 国内下载口 FAIL macos-zh" in out)
state["bad"] = set()
state["no_mirror"] = True; rc, out = run(); check("manifest 没带 mirror → 不算故障", (0, True), (rc, "没有带 mirror" in out))
state["no_mirror"] = False

out_file.unlink(); rc, out = run(); check("ssh 不通 → UNKNOWN exit 3（不算隧道故障）", (3, True), (rc, "UNKNOWN 取不到" in out))
set_restarts(16)
state["health"] = 502; out_file.unlink(); rc, out = run(); check("有 PROBLEM 又有 UNKNOWN → exit 1", 1, rc); state["health"] = 200
set_restarts(16)
rc, out = run(CN_MANIFEST_BASE="http://127.0.0.1:9"); check("读不到 manifest → UNKNOWN exit 3", (3, True), (rc, "UNKNOWN 读不到" in out))
rc, out = run(CN_ENTRY_URL="", CN_MANIFEST_BASE="", CN_TUNNEL_HOST=""); check("什么都没配 → 不测、exit 0", (0, ""), (rc, out))

# entry_monitor.sh 整轮（只到国内路径检查为止：组配置里没有 HA_LAN_URL，后面会提前退出；HA_SERVERS 留空 = 不会 ssh 到任何机器）
mon_dir = tmp / "mon"; mon_dir.mkdir()
grp = tmp / "group.env"
grp.write_text(f'HA_SERVERS=""\nHA_CN_HOST=127.0.0.1\nHA_CN_PORT={PORT}\nHA_CN_DL_URL={URL}\nHA_PUBLIC_URLS="{URL}"\n')
def monitor_round():
    env = {**os.environ, "PAM_HA_GROUP": str(grp), "PAM_MONITOR_ENV": str(tmp / "none.env"), "MONITOR_STATE": str(mon_dir),
           "MONITOR_LOG": str(mon_dir / "log"), "MONITOR_NOTIFY": "0", "MONITOR_SESSION": "local_test", "MONITOR_ALERT_AFTER": "2",
           "MONITOR_MSG_MIN_S": "0", "MONITOR_REPO": str(OPS.parent)}
    return subprocess.run(["bash", str(OPS / "entry_monitor.sh")], capture_output=True, text=True, env=env, timeout=120)
pend = mon_dir / "pending.txt"
state["health"] = 200; r = monitor_round()
check("监控一轮：国内路径正常 → 日志写正常、没有待发消息", (0, True, False), (r.returncode, "国内路径正常" in (mon_dir / "log").read_text(), pend.exists()))
state["health"] = 502; state["bad"] = {"macos-zh.zip"}
r = monitor_round(); check("监控：第 1 轮不通 → 还不发消息", False, pend.exists())
r = monitor_round(); txt = pend.read_text() if pend.exists() else ""
check("监控：连续 2 轮不通 → 写待发消息，点名入口和下载口", (True, True), ("国内入口" in txt, "FAIL macos-zh" in txt))
state["health"] = 200; state["bad"] = set()
r = monitor_round(); txt = pend.read_text()
check("监控：恢复后发「已恢复」", True, "国内路径已恢复" in txt)

# 接线
mon = (OPS / "entry_monitor.sh").read_text()
check("entry_monitor.sh 调用 check_cn_path 且在 LAN 检查之前", True, "\ncheck_cn_path\n" in mon and mon.index("\ncheck_cn_path\n") < mon.index('if [ -z "$LAN" ]'))
check("entry_monitor.sh 从组配置读 HA_CN_HOST / HA_CN_DL_URL", True, "HA_CN_HOST" in mon and "HA_CN_DL_URL" in mon)
inst = (OPS / "install_entry_monitor.sh").read_text()
check("安装脚本拷 cn_path_check.sh 和 mirror_probe.py，卸载也删", True, inst.count("cn_path_check.sh") >= 2 and inst.count("mirror_probe.py") >= 2)
check("示例配置有 MONITOR_CN_*", True, "MONITOR_CN_RESTART_DELTA" in (OPS / "entry_monitor.example.env").read_text())

print("全部通过" if not fail else "有失败")
sys.exit(fail)
PY
