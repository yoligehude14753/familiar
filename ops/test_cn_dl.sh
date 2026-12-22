#!/usr/bin/env bash
# 干什么：国内下载口 https 镜像 + 静态目录同步的离线自测（不连云主机、不碰 Cloudflare）：
#   ① ops/public_cn_dl.sh --render-conf：没配域名 = 和从前一样只有 http；配了域名 = stream 同端口分流 + PROXY 协议还原真实地址 + 证书 + 静态目录先于回源 + 响应头和 Core 一致
#   ② ops/cn_dl_sync.py（用本地目录当云主机）：幂等跳过、先传临时名再 mv、字节数/sha256 不对不发布、源文件找不到报 FAIL、主链接兜底（本机 HTTP 服务）、只留最近 N 版且不动当前版本
#   ③ 发版工具接线：release_now.sh / mirror_check_bg.sh 里静态同步的调用在、并取代回源预热；mirror_probe 的证书剩余天数判断
# 怎么跑：bash ops/test_cn_dl.sh（全过 exit 0；测试只在 daheng 上跑：先 rsync 工作区到 daheng 再跑）
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
export OPS_DIR="$HERE" NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost
exec python3 - <<'PY'
import hashlib, http.server, json, os, pathlib, subprocess, sys, tempfile, threading, time

OPS = pathlib.Path(os.environ["OPS_DIR"])
sys.path.insert(0, str(OPS))
import cn_dl_sync as S
import mirror_probe

fail = 0
def check(name, want, got):
    global fail
    if want == got:
        print(f"ok   {name}")
    else:
        fail = 1
        print(f"FAIL {name}：期望 [{want}] 实际 [{got}]")

# ── ① nginx 配置 ───────────────────────────────────────────────────────────────
def render(**env):
    e = {k: v for k, v in os.environ.items() if not k.startswith("HA_")}
    e.update(env)
    r = subprocess.run(["bash", str(OPS / "public_cn_dl.sh"), "--render-conf"], capture_output=True, text=True, env=e)
    return r.returncode, r.stdout

rc, plain = render()
check("没配域名：render-conf 成功", 0, rc)
check("没配域名：直接 listen 28811、没有 stream / ssl / proxy_protocol", (True, False, False, False), ("listen 28811;" in plain, "stream {" in plain, "ssl_certificate" in plain, "proxy_protocol" in plain))
check("没配域名：本地静态目录先于回源（try_files → @fill）", True, "root /var/lib/familiar-dl/static;" in plain and "try_files $uri @fill;" in plain)
check("没配域名：回源参数不变（160k、30m 锁、缓存 365d）", True, all(x in plain for x in ("proxy_limit_rate 160k;", "proxy_cache_lock_timeout 30m;", "proxy_cache_valid 200 365d;", "proxy_pass http://127.0.0.1:18821;")))

rc, tls = render(HA_CN_DL_DOMAIN="dl.example.test")
check("配了域名：render-conf 成功", 0, rc)
check("配了域名：stream 在 28811 上按首包分流（ssl_preread → 内部 http / https 端口）", True,
      "load_stream" not in tls and "ngx_stream_module.so" in tls and "ssl_preread on;" in tls and "listen 28811;" in tls
      and '"" 127.0.0.1:18822; default 127.0.0.1:18823;' in tls)
check("配了域名：内部 server 只听 127.0.0.1 且带 proxy_protocol，http 层用它还原真实地址", True,
      "listen 127.0.0.1:18822 proxy_protocol;" in tls and "listen 127.0.0.1:18823 ssl proxy_protocol;" in tls
      and "set_real_ip_from 127.0.0.1;" in tls and "real_ip_header proxy_protocol;" in tls and "listen 28811 " not in tls.split("http {")[1])
check("配了域名：证书路径、TLS 版本", True, "ssl_certificate /etc/familiar-dl/tls/fullchain.pem;" in tls and "ssl_certificate_key /etc/familiar-dl/tls/privkey.pem;" in tls and "ssl_protocols TLSv1.2 TLSv1.3;" in tls)
check("配了域名：限连 / 限速 / 本机免限速不变", True, "limit_conn dl_ip 200;" in tls and "map $remote_addr $dl_rate { 127.0.0.1 0; default 4096k; }" in tls and "limit_conn_zone $binary_remote_addr zone=dl_ip:1m;" in tls)
check("响应头和 Core 一致：Content-Type 映射、attachment 文件名、不可变缓存、默认 octet-stream", True,
      all(x in tls for x in ("application/zip zip;", "application/vnd.android.package-archive apk;", "application/vnd.microsoft.portable-executable exe;",
                             "default_type application/octet-stream;", 'add_header Content-Disposition \'attachment; filename="$dl_name"\' always;',
                             'add_header Cache-Control "public, max-age=31536000, immutable" always;', "(?<dl_name>[A-Za-z0-9._-]+\\.(apk|zip|exe))")))
rc, viaurl = render(HA_CN_DL_URL="https://dl.example.test:28811")
check("只配 HA_CN_DL_URL=https://域名:端口 也会开 https", True, "ssl_preread on;" in viaurl)
rc, _ = render(HA_CN_DL_URL="http://203.0.113.5:28811")
check("HA_CN_DL_URL 是 http://IP：不开 https", True, "ssl_preread" not in _)
rc, _ = render(HA_CN_DL_DOMAIN="bad domain!")
check("域名写错：拒绝（exit 2）", 2, rc)
rc, _ = render(HA_CN_DL_DOMAIN="dl.example.test", HA_CN_DL_LOCAL_HTTP="28811")
check("内部端口和对外端口相同：拒绝（exit 2）", 2, rc)
rc, _ = render(HA_CN_DL_DOMAIN="dl.example.test", HA_CN_DL_PORT="28810")
check("下载口端口和入口端口相同：拒绝（exit 2）", 2, rc)
official = "yoli" + "yoli"   # 拼起来写，免得本文件自己撞上 test_endpoint_guard 的官方域名扫描
check("证书和 DNS 不写死官方域名：脚本里没有官方域名", False, official in (OPS / "public_cn_dl.sh").read_text() or official in (OPS / "cn_dl_sync.py").read_text())

# ── ② cn_dl_sync：用本地目录当云主机 ─────────────────────────────────────────────
def mk(name, body: bytes):
    return {"file": name, "sha256": hashlib.sha256(body).hexdigest(), "size": len(body)}

BODIES = {k: (k + "-内容-" ).encode() * 5000 for k in ("android-cn.apk", "macos-zh.zip", "windows-zh.exe", "android-global.apk", "macos-en.zip", "windows-en.exe")}
KEYMAP = {"android-cn": "android-cn.apk", "android-global": "android-global.apk", "macos-zh": "macos-zh.zip", "macos-en": "macos-en.zip", "windows-zh": "windows-zh.exe", "windows-en": "windows-en.exe"}
manifest = {k: mk(f, BODIES[f]) for k, f in KEYMAP.items()}
manifest["core-src"] = mk("core-src.zip", b"x")   # 不在六个包里：不处理
entries = S.load_entries(manifest)
check("manifest 里 zh + en 六个包都认，core-src 不认", sorted(KEYMAP), sorted(e.key for e in entries))
bad = dict(manifest); bad["macos-zh"] = {"file": "../evil.zip", "sha256": "0" * 64, "size": 3}; bad["macos-en"] = {"file": "macos-en.zip", "sha256": "zz", "size": 3}
check("文件名不合规 / sha256 不是 64 位十六进制的条目被跳过", 4, len(S.load_entries(bad)))

with tempfile.TemporaryDirectory() as t:
    t = pathlib.Path(t)
    src, root = t / "src", t / "remote"
    src.mkdir(); root.mkdir()
    S.CACHE_DIR = t / "cache"
    for f, b in BODIES.items():
        (src / f).write_bytes(b)
    remote = S.LocalRemote(root)
    mf = t / "m.json"; mf.write_text(json.dumps(manifest))
    run = lambda *a, **kw: subprocess.run([sys.executable, str(OPS / "cn_dl_sync.py"), str(mf), *a], capture_output=True, text=True, env={**os.environ, "CN_DL_SYNC_LOCAL_ROOT": str(root), "CN_DL_SYNC_CACHE": str(t / "cache"), **kw})

    r = run("--dry-run", "--src", str(src))
    check("dry-run：只打印计划，不写任何东西", (0, 6, False), (r.returncode, r.stdout.count("PLAN"), any(root.rglob("*.*"))))
    r = run("--src", str(src))
    check("首次同步：六个包都 OK、exit 0", (0, 6), (r.returncode, r.stdout.count("OK   ")))
    for k, f in KEYMAP.items():
        e = manifest[k]
        p = root / "v1" / "app" / "i" / e["sha256"][:16] / f
        check(f"落到内容寻址路径、字节数和 sha256 对：{f}", (e["size"], e["sha256"]), (p.stat().st_size if p.exists() else -1, S.sha256_file(p) if p.exists() else ""))
    check("没留临时文件", [], [str(p) for p in root.rglob(".*uploading")])
    r = run("--src", str(src))
    check("再跑一次：全部 SKIP（幂等），不重传", (0, 6, 0), (r.returncode, r.stdout.count("SKIP"), r.stdout.count("OK   ")))

    # 镜像上的文件被截断：核对出不一致 → 重传
    victim = root / "v1" / "app" / "i" / manifest["windows-zh"]["sha256"][:16] / "windows-zh.exe"
    victim.write_bytes(victim.read_bytes()[:1000])
    r = run("--src", str(src))
    check("镜像上被截断的包：重传并核对通过", (0, 1, 5), (r.returncode, r.stdout.count("OK   "), r.stdout.count("SKIP")))
    check("重传后内容完整", manifest["windows-zh"]["sha256"], S.sha256_file(victim))

    # 源文件内容不对（别的版本）→ 不用它、不发布
    (src / "macos-zh.zip").write_bytes(b"wrong")
    shutil_target = root / "v1" / "app" / "i" / manifest["macos-zh"]["sha256"][:16] / "macos-zh.zip"
    shutil_target.unlink()
    r = run("--src", str(src), "--no-fetch")
    check("源文件 sha256 对不上：FAIL、exit 1、镜像上不出现这个包", (1, True, False), (r.returncode, "FAIL macos-zh" in r.stdout, shutil_target.exists()))

    # 主链接兜底：本机 HTTP 服务按内容寻址路径给文件
    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            for k, f in KEYMAP.items():
                e = manifest[k]
                if self.path == f"/v1/app/i/{e['sha256'][:16]}/{f}":
                    body = BODIES[f]; start = 0
                    rng = self.headers.get("Range", "")
                    if rng.startswith("bytes="):
                        start = int(rng[6:].split("-")[0])
                    self.send_response(206 if start else 200)
                    if start: self.send_header("Content-Range", f"bytes {start}-{len(body)-1}/{len(body)}")
                    self.send_header("Content-Length", str(len(body) - start)); self.end_headers(); self.wfile.write(body[start:]); return
            self.send_response(404); self.end_headers()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
    (src / "macos-zh.zip").unlink()
    r = run("--src", str(src), "--site", f"http://127.0.0.1:{srv.server_address[1]}")
    check("本机没有这个包：从主链接下载、核对、放进镜像", (0, True), (r.returncode, shutil_target.exists() and S.sha256_file(shutil_target) == manifest["macos-zh"]["sha256"]))
    srv.shutdown()

    # 清理：同一文件名只留最近 N 版，当前 manifest 引用的永远留
    def old_version(name, tag, age):
        d = root / "v1" / "app" / "i" / hashlib.sha256(tag.encode()).hexdigest()[:16]
        d.mkdir(parents=True, exist_ok=True); p = d / name; p.write_bytes(tag.encode()); os.utime(p, (time.time() - age, time.time() - age)); return d
    olds = [old_version("windows-zh.exe", f"old{i}", 1000 * (i + 1)) for i in range(5)]
    (root / "v1" / "app" / "i" / "notahexdir").mkdir(exist_ok=True); (root / "v1" / "app" / "i" / "notahexdir" / "windows-zh.exe").write_text("keep me")
    r = run("--src", str(src), "--keep", "3")
    left = [d.exists() for d in olds]
    cur = root / "v1" / "app" / "i" / manifest["windows-zh"]["sha256"][:16] / "windows-zh.exe"
    check("windows-zh.exe 旧版本：当前 + 最近 2 个旧版保留（共 3 个），更老的删掉", (True, True, False, False, False), tuple(left))
    check("当前 manifest 引用的包没被清理", True, cur.exists())
    check("不是 16 位十六进制的目录不碰", True, (root / "v1" / "app" / "i" / "notahexdir" / "windows-zh.exe").exists())
    check("其它文件名（android-cn.apk）不受影响", True, (root / "v1" / "app" / "i" / manifest["android-cn"]["sha256"][:16] / "android-cn.apk").exists())

    # public_cn_dl.sh --sync-static 把参数交给 cn_dl_sync.py（本地目录当云主机）
    env = {k: v for k, v in os.environ.items() if not k.startswith("HA_")}
    env.update(HA_CN_HOST="203.0.113.5", HA_CN_KEY="/nonexistent", CN_DL_SYNC_LOCAL_ROOT=str(root), CN_DL_SYNC_CACHE=str(t / "cache"))
    r = subprocess.run(["bash", str(OPS / "public_cn_dl.sh"), "--sync-static", str(mf), "--src", str(src), "--dry-run"], capture_output=True, text=True, env=env)
    check("public_cn_dl.sh --sync-static [manifest] --dry-run 接线（全部已在镜像上 → 6 个 SKIP 或 PLAN）", 0, r.returncode)
    check("--sync-static 打印的是同步结果", True, "SKIP" in r.stdout or "PLAN" in r.stdout)

# ── ③ 发版工具接线 ────────────────────────────────────────────────────────────────
now = (OPS / "release" / "tools" / "release_now.sh").read_text()
bg = (OPS / "release" / "tools" / "mirror_check_bg.sh").read_text()
check("release_now.sh：manifest 有 mirror 且 MIRROR_STATIC≠0 才开静态同步", True, 'MIRROR_STATIC:-1' in now and "MIRROR_STATIC_ON=1" in now and "v.get(\"mirror\")" in now)
check("release_now.sh：部署前后台把本机已有的包放进静态目录（--no-fetch）", True, "--sync-static" in now and "--no-fetch" in now)
check("release_now.sh：开了静态同步就不再起回源预热", True, '"$MIRROR_STATIC_ON" != 1 && -f ops/mirror_probe.py' in now)
check("release_now.sh：生成 sync-<版本>.sh（证书续期 + 静态同步，带 daheng 局域网源和主链接兜底）", True,
      all(x in now for x in ("sync-${_mv}.sh", "--cert", "--rsync-src", "~/.pam/dist")))
check("mirror_check_bg.sh：探测前先跑 sync-<版本>.sh，没放全只提示不拦", True, 'sync-${VER}.sh' in bg and "静态包同步没放全" in bg)
check("静态同步在 core-health 之后（部署后才有主链接/部署主机上的包可取）", True, now.index("sync-${_mv}.sh") > now.index("guard_clear"))

# ── mirror_probe：证书剩余天数 ────────────────────────────────────────────────────
import ssl
check("days_left：90 天", 90.0, mirror_probe.days_left("Feb 14 02:25:35 2027 GMT", now=ssl.cert_time_to_seconds("Nov 16 02:25:35 2026 GMT")))
check("证书剩 3 天 → 报警一行（按源站去重）", 1, len(mirror_probe.cert_problems(["https://a.test:1/x", "https://a.test:1/y", "http://b.test/z"], check=lambda u: 3.0)))
check("证书剩 30 天 / 查不到 → 不报警", 0, len(mirror_probe.cert_problems(["https://a.test:1/x"], check=lambda u: 30.0)) + len(mirror_probe.cert_problems(["https://a.test:1/x"], check=lambda u: None)))
check("http 镜像不查证书", None, mirror_probe.cert_days_left("http://203.0.113.5:28811/x"))

print("全部通过" if not fail else "有失败")
sys.exit(fail)
PY
