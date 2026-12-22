#!/usr/bin/env python3
# 干什么：MVP 核心集-丙（core_c.toml）：能自动的跑掉（S1 装 Core 到自己机器并计时，顺带 S2 引擎探测与自检），其余按清单出人工步骤，
#   汇总成「过 / 不过 / 未到位 / 人工」表。
# 怎么跑（s1 要在被装的那台 Linux 机器上跑；用假 HOME 模拟新用户，不碰这台机器上已有的 Core）：
#   python3 e2e/mvp/run_core_c.py s1 --mode oneliner [--install-url https://familiar.yoliyoli.uk/install] --work ~/mvp-s1 --port 18837
#   python3 e2e/mvp/run_core_c.py s1 --mode selfhost --src <仓库根> --work ~/mvp-s1 [--with-uv ~/.local/bin/uv] [--env UV_DEFAULT_INDEX=…]
#   python3 e2e/mvp/run_core_c.py s1 --mode app [--install-url …] --work ~/mvp-s1 [--env PAM_DIST_URL=…]
#     app：照 Mac App「装到自己的机器」经 SSH 跑的那条命令原样跑（install_core.sh --secrets-stdin，不给端口和数据目录），
#     用户只在 App 里填一行 ssh user@host 和密码；中继换成 --no-relay（测试机不配对），systemd 换成 --no-systemd（假 HOME 不进用户 systemd）。
#   python3 e2e/mvp/run_core_c.py s1 --mode server [--install-url …] --work ~/mvp-s1
#     server：在服务器上直接跑不带参数的安装命令（脚本自己向中继要接入码，装完打印二维码和 familiar://join 链接）；中继用本机起的假中继
#     （core/scripts/fake_relay_register.py），检查输出里有二维码和能解开的链接。
#   --install-url 可以是 file:///…/install_core.sh（测还没发布的脚本；安装包站点用 --env PAM_DIST_URL=… 指过去）。
#   装完后模型由 Core 自己接（pam/model/engines.py）：就绪检查等 models.list.usable 最多 --model-wait 秒，等了多久记在 ready.model_wait_s。
#   端口：--port 不给就交给安装脚本自动挑（18820 起第一个空闲的），装完从 config.toml 读回来。
#   python3 e2e/mvp/run_core_c.py report <s1 结果 json>… [--out 报告.md]       # 合成整张表（没跑的项列人工步骤和条件）
#   python3 e2e/mvp/run_core_c.py checklist                                     # 只打印人工步骤
# s1 做完会停掉它自己起的那个 pam serve（按数据目录里的 pid 文件，核对命令行后才杀）；--keep-running 留着。日志和结果 json 在 --work 下。
# 依赖：Python ≥ 3.11；s1 的就绪检查要 aiohttp（复用 run_core_b.py 的 Conn）。
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
ITEMS = tomllib.loads((HERE / "core_c.toml").read_text(encoding="utf-8"))["item"]
STEPS = ["preflight", "download", "install", "detect", "register", "start"]
# 安装输出里「让用户自己去敲命令」的样子：一行以常见命令开头，或写着「运行 / 执行 …」后面跟命令
TERMINAL_CMD = re.compile(r"^\s*(\$ |sudo (apt|systemctl|bash|-)|bash |curl |systemctl |export |uv (run|sync|pip)|pam |git (clone|pull)|cd )|(运行|执行|停掉|停止|查看|日志)\s*[:：]?\s*`?(kill|sudo|bash|curl|systemctl|journalctl|tail|uv|pam|git)\b", re.M)
ASKS = re.compile(r"(配对码|地址|端口|目录|claim|sudo 密码|模型名?|协议)(（[^）]*）)?(\s*\[[^\]]*\])?:\s")


def s1(args: argparse.Namespace) -> int:
    work = Path(args.work).expanduser().resolve()
    tag = args.tag or args.mode
    fh = work / f"home-{tag}"
    data = fh / ".pam-own"
    if fh.exists():
        shutil.rmtree(fh)
    (fh / ".local/bin").mkdir(parents=True)
    env = {"HOME": str(fh), "PATH": f"{fh}/.local/bin:/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "USER": os.environ.get("USER", ""),
           "TERM": "dumb"}
    for kv in args.env:
        k, v = kv.split("=", 1)
        env[k] = os.path.expanduser(v)
    if args.with_uv:
        os.symlink(os.path.expanduser(args.with_uv), fh / ".local/bin/uv")
    if args.port:
        env["PAM_PORT"] = str(args.port)
    inputs: list[str] = []
    relay = None
    if args.mode in ("oneliner", "app", "server"):
        t_fetch = time.monotonic()
        # 和用户一样用 curl 取（Cloudflare 对 Python 默认 UA 回 403）
        script = subprocess.run(["curl", "-fsSL", "-m", "60", args.install_url], capture_output=True, text=True, check=True, encoding="utf-8", errors="replace").stdout
        (work / "install.sh").write_text(script, encoding="utf-8")
        fetch_s = time.monotonic() - t_fetch
        cmd = ["bash", "-c", script, "--", "--no-relay", "--no-systemd", "--secrets-stdin"]
        stdin = "\n\n"  # sudo 密码、claim 都空
        if args.mode == "app":
            typed, inputs = [], (["SSH 主机", "用户名", "密码"] if args.legacy_form else ["服务器（一行 ssh user@host）", "密码"])
        elif args.mode == "server":
            rport = args.relay_port
            relay = subprocess.Popen([sys.executable, str(HERE.parent.parent / "core/scripts/fake_relay_register.py"), "--port", str(rport), "--code", "J-walk0398"],
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
            relay.stdout.readline()  # 等它打印 "fake relay :port"
            env["PAM_RELAY_URL"] = f"http://127.0.0.1:{rport}"
            cmd, stdin = ["bash", "-c", script, "--", "--no-systemd"], ""
            typed = [f'bash -c "$(curl -fsSL {args.install_url})"（不带参数）']
        else:
            typed = [f'bash -c "$(curl -fsSL {args.install_url})" -- …（App 给的整条命令）']
    else:
        fetch_s = 0.0
        src = Path(args.src).expanduser().resolve()
        cmd = ["bash", str(src / "ops/self_host.sh"), "--no-systemd", "--local-only"]
        stdin = ""  # 不问问题；stdin 不是终端也不问 sudo 密码
        typed = ["git clone …（拿到仓库）", "bash ops/self_host.sh"]
    print(f"[s1/{tag}] HOME={fh} 端口 {args.port or 'auto'}", flush=True)
    t0 = time.monotonic()
    marks: dict[str, float] = {}
    fails: list[str] = []
    out_lines: list[str] = []
    p = subprocess.Popen(cmd, cwd=str(fh), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1, encoding="utf-8", errors="replace")
    p.stdin.write(stdin)
    p.stdin.close()
    timed_out = False
    try:
        for line in p.stdout:
            now = time.monotonic() - t0
            out_lines.append(f"{now:7.1f} {line.rstrip()}")
            print(out_lines[-1], flush=True)
            m = re.match(r"STEP:(start|done|fail):([a-z]+)(?::(.*))?", line.strip())
            if m:
                marks[f"{m[1]}:{m[2]}"] = now
                if m[1] == "fail":
                    fails.append(f"{m[2]}：{m[3]}")
            if now > args.limit:
                timed_out = True
                p.kill()
                break
        rc = p.wait(timeout=30)
    except subprocess.TimeoutExpired:
        p.kill()
        rc = -9
    total = time.monotonic() - t0
    raw = "\n".join(out_lines)
    (work / f"s1-{tag}.log").write_text(raw + "\n", encoding="utf-8")
    steps = {s: round(marks[f"done:{s}"] - marks.get(f"start:{s}", marks[f"done:{s}"]), 1) for s in STEPS if f"done:{s}" in marks}
    det = next((ln.split("DETECT_RESULT:", 1)[1].strip() for ln in out_lines if "DETECT_RESULT:" in ln), "")
    detect = {}
    if det:
        try:
            detect = json.loads(base64.urlsafe_b64decode(det + "=" * (-len(det) % 4)))
        except ValueError:
            detect = {"error": "DETECT_RESULT 解不出来"}
    if relay is not None:
        relay.terminate()
    link = next((m.group(0) for m in [re.search(r"[a-z]+://join#[A-Za-z0-9_=-]+", raw)] if m), "")
    pair = {}
    if args.mode == "server":
        pair = {"link": bool(link), "qr_lines": sum(1 for ln in out_lines if re.search(r"[▀▄█]{8,}", ln))}
        try:
            b = link.split("#", 1)[1]
            j = json.loads(base64.urlsafe_b64decode(b + "=" * (-len(b) % 4)))
            pair.update(link_len=len(link), roster=[r.get("url") for r in j.get("r", [])], token=str(j.get("t", ""))[:4] + "…", has_key=bool(j.get("k")))
        except (IndexError, ValueError):
            pair["error"] = "输出里没有能解开的加入链接"
    res = {"mode": tag, "pair": pair, "rc": rc, "timed_out": timed_out, "total_s": round(total + fetch_s, 1), "fetch_s": round(fetch_s, 1), "steps": steps,
           "fails": fails, "typed": typed, "inputs": inputs, "asks": [m[0].strip() for m in ASKS.finditer(raw)],
           "terminal_cmds": sorted({m.group(0).strip() for m in TERMINAL_CMD.finditer(re.sub(r"^\s*[\d.]+ ", "", raw, flags=re.M))})[:12],
           "detect": {k: detect.get(k) for k in ("engines", "has_nvidia", "gpu_info", "guide", "error") if k in detect},
           "env": sorted(k for k in env if k.startswith("UV_")) + (["uv 预置"] if args.with_uv else []), "limit_s": 240, "ready": {}}
    if rc == 0 and not timed_out:
        cfg = tomllib.loads((data / "config.toml").read_text(encoding="utf-8")) if (data / "config.toml").is_file() else {}
        res["port"] = port = args.port or int((cfg.get("gateway") or {}).get("port") or 0)
        res["ready"] = asyncio.run(ready(port, data, detect, args.browser_wait, args.model_wait))
        res["to_usable_s"] = round(res["total_s"] + (res["ready"].get("model_wait_s") or 0), 1)  # 从开始装到模型能用
    if not args.keep_running:
        stop_all(work)
    (work / f"s1-{tag}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0 if rc == 0 else 1


async def ready(port: int, data: Path, detect: dict, browser_wait: float, model_wait: float = 90) -> dict:
    """装好后的就绪检查：模型、执行环境、独立数据空间、主动产出四样；S2：对探测到的引擎跑 models.test（纯测试，不写回）。"""
    import aiohttp
    sys.path.insert(0, str(HERE))
    from run_core_b import Conn

    url = f"http://127.0.0.1:{port}"
    out: dict = {"data_dir": str(data), "data_dir_separate": data.is_dir() and data.resolve() != (Path.home() / ".pam").resolve()}
    async with aiohttp.ClientSession(trust_env=False) as http:
        async with http.get(url + "/v1/health") as h:
            hj = await h.json(content_type=None)
        out["health"] = {k: hj.get(k) for k in ("ok", "core_id", "owner_configured", "auto_login", "claim_pending")}
        c = Conn(http, url, "", "mvp-c-ready")
        try:
            await c.login()
            hello = await c.connect()
        except Exception as e:  # noqa: BLE001  登录不了就是结论
            out["login_error"] = f"{type(e).__name__}: {e}"[:200]
            return out
        try:
            mods = hello.get("modules") or {}
            out["proactive_on"] = bool((mods.get("proactive") or {}).get("enabled"))
            cfg = tomllib.loads((data / "config.toml").read_text(encoding="utf-8")) if (data / "config.toml").is_file() else {}
            out["config_providers"] = [(p.get("name"), p.get("base_url")) for p in cfg.get("providers", [])]
            t_m = time.monotonic()
            while True:  # 引擎由 Core 启动后自己接（pam/model/engines.py）：等到有可用来源，或没有引擎可接（autosetup 跑完了仍不可用）
                ml = await c.req("models.list")
                auto = ml.get("autosetup") or {}
                if ml.get("usable") or time.monotonic() - t_m > model_wait or (auto.get("state") == "idle" and auto.get("last")) or "autosetup" not in ml:
                    break
                await asyncio.sleep(1)
            out["model_wait_s"] = round(time.monotonic() - t_m, 1)
            out["models"] = {"usable": ml.get("usable"), "in_use": ml.get("in_use"), "autosetup": ml.get("autosetup"),
                             "sources": [(s["id"], s["kind"], s.get("model"), s.get("base_url") or s.get("providers")) for s in ml.get("sources", [])]}
            t0, start = time.monotonic(), c.mark()
            try:
                sid = (await c.req("chat.stream", {"text": "只回答数字：17 加 25 等于多少？", "side": True}))["session_id"]
                done = await c.event("delta.turn_done", 120, start, session_id=sid)
                out["chat"] = {"status": done["payload"]["status"], "text": c.text_of(sid, start).strip()[:40], "secs": round(time.monotonic() - t0, 1),
                               "error": str(done["payload"].get("error_message") or done["payload"].get("error") or "")[:160]}
            except Exception as e:  # noqa: BLE001
                out["chat"] = {"status": "fail", "error": f"{type(e).__name__}: {e}"[:160]}
            end = time.monotonic() + browser_wait
            while True:  # 云电脑依赖在后台装：等到不再是「正在安装」或超时
                try:
                    async with http.get(url + "/v1/browser/selfcheck", headers={"Authorization": f"Bearer {c.token}"}, timeout=aiohttp.ClientTimeout(total=20)) as b:
                        out["browser_selfcheck"] = await b.json(content_type=None) if b.status == 200 else f"HTTP {b.status}"
                except Exception as e:  # noqa: BLE001
                    out["browser_selfcheck"] = f"{type(e).__name__}"
                bs = out["browser_selfcheck"]
                if not (isinstance(bs, dict) and "正在安装" in str(bs.get("reason"))) or time.monotonic() > end:
                    break
                await asyncio.sleep(15)
            out["browser_waited_s"] = round(browser_wait - max(0.0, end - time.monotonic()), 0)
            eng = next((e for e in detect.get("engines") or [] if e.get("base_url") and (e.get("model") or e.get("models"))), None)
            if eng:
                model = eng.get("model") or (eng.get("models") or [None])[0]
                model = model.get("id") if isinstance(model, dict) else model
                t0 = time.monotonic()
                try:
                    r = await c.req("models.test", {"base_url": eng["base_url"], "model": model}, timeout=200)
                    out["s2_test"] = {"ok": r.get("ok"), "secs": round(time.monotonic() - t0, 1), "checks": [(x["id"], x["ok"]) for x in r.get("checks", [])],
                                      "error": r.get("error"), "engine": eng.get("base_url"), "model": model}
                except Exception as e:  # noqa: BLE001
                    out["s2_test"] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:200], "engine": eng.get("base_url"), "model": model}
            for sid in [f["payload"]["session_id"] for f in c.frames if f.get("event") == "sessions.updated" and f["payload"].get("change") == "created"]:
                await c.req("session.delete", {"session_id": sid})
        finally:
            await c.close()
    return out


def stop_all(work: Path) -> None:
    """停掉本次安装起的全部进程：命令行或 HOME 指向 --work 的（pam serve、后台装云电脑依赖的 sudo / playwright）。root 的用 sudo -n kill。"""
    me = {os.getpid(), os.getppid()}
    pids: list[tuple[int, bool]] = []
    for d in Path("/proc").iterdir():
        if not d.name.isdigit() or int(d.name) in me:
            continue
        try:
            cmd = (d / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
        except OSError:
            continue
        try:
            env = (d / "environ").read_bytes().split(b"\0")
        except OSError:
            env = []
        if "run_core_c.py" in cmd:
            continue
        if str(work) in cmd or f"HOME={work}".encode() in b"\n".join(env) or any(e.startswith(f"HOME={work}/".encode()) for e in env):
            pids.append((int(d.name), d.stat().st_uid == 0 and os.getuid() != 0))
    for pid, root in pids:
        if root:
            subprocess.run(["sudo", "-n", "kill", str(pid)], capture_output=True)
        else:
            try:
                os.kill(pid, 15)
            except OSError:
                pass
    time.sleep(3)
    left = [pid for pid, _ in pids if Path(f"/proc/{pid}").exists()]
    print(f"[s1] 停掉本次起的进程 {[p for p, _ in pids]}；还在的 {left or '无'}")


def judge_s1(r: dict) -> tuple[str, str]:
    """S1 按 §2 的每条判据给结论；任何一条不满足就不过，说明里逐条写。"""
    bad, ok = [], []
    if r["rc"] != 0 or r["timed_out"]:
        bad.append(f"没装成：退出码 {r['rc']}{'（超时）' if r['timed_out'] else ''}，失败步骤 {'；'.join(r['fails']) or '无 STEP:fail'}")
    else:
        ok.append(f"装成，用时 {r['total_s']}s（各步 {r['steps']}）")
        if r["total_s"] > r["limit_s"]:
            bad.append(f"用时 {r['total_s']}s 超过目标 {r['limit_s']}s")
    if r["mode"].startswith("server"):  # 在服务器上先动手的路：本来就是一条命令；看它是不是不带参数、装完给出二维码和链接
        pr = r.get("pair") or {}
        (ok if pr.get("link") and pr.get("qr_lines") and not pr.get("error") else bad).append(
            f"服务器上 1 条不带参数的命令；装完输出二维码 {pr.get('qr_lines', 0)} 行、加入链接{'有' if pr.get('link') else '没有'}（{pr.get('error') or pr.get('roster')}）")
    elif r["typed"]:
        bad.append(f"要用户在终端敲命令 {len(r['typed'])} 次：{'；'.join(r['typed'])}")
    else:
        ok.append(f"终端命令 0 条；用户输入 {len(r.get('inputs') or [])} 项（{'、'.join(r.get('inputs') or [])}）")
    if r["asks"]:
        bad.append(f"问了 {len(r['asks'])} 个问题：{'、'.join(r['asks'])}")
    if r["terminal_cmds"] and not r["mode"].startswith("server"):
        bad.append(f"输出里出现终端命令 {len(r['terminal_cmds'])} 种，如 {r['terminal_cmds'][0][:60]!r}")
    rd = r.get("ready") or {}
    if rd:
        chat = rd.get("chat") or {}
        four = {"模型": chat.get("status") == "done" and bool(chat.get("text")),
                "执行环境": isinstance(rd.get("browser_selfcheck"), dict) and rd["browser_selfcheck"].get("status") == "ok",
                "独立数据空间": bool(rd.get("data_dir_separate")), "主动产出": bool(rd.get("proactive_on"))}
        miss = [k for k, v in four.items() if not v]
        (bad if miss else ok).append(f"就绪四样缺 {'、'.join(miss)}" if miss else "就绪四样都在")
        if not four["模型"]:
            bad[-1] += (f"（真聊一轮 {chat.get('status')} {chat.get('error')}；models.list usable={(rd.get('models') or {}).get('usable')}，"
                        f"config.toml 的 provider={rd.get('config_providers')}）")
        if not four["执行环境"]:
            bad[-1] += f"（等了 {rd.get('browser_waited_s')}s，云电脑自检：{rd.get('browser_selfcheck')}）"
        if rd.get("login_error"):
            bad.append(f"装好后本机登录不了：{rd['login_error']}")
    return ("不过" if bad else "过"), "；".join(ok + bad)


def judge_s2(r: dict) -> tuple[str, str]:
    eng = (r.get("detect") or {}).get("engines")
    if r["rc"] != 0 and not eng:
        return "跳过", f"S1 在 {r['fails'][0].split('：')[0] if r['fails'] else '?'} 一步就失败了，没走到探测"
    if not eng:
        return "不过", f"这台机器有引擎但探测为空：{(r.get('detect') or {}).get('guide')}"
    t = (r.get("ready") or {}).get("s2_test")
    names = [f"{e.get('kind') or e.get('name')} {e.get('base_url')}" for e in eng]
    if not t:
        return "不过", f"探测到 {names}，但没跑成自检（Core 没起来或引擎没给模型名）"
    rd = r.get("ready") or {}
    urls = {e.get("base_url") for e in eng if e.get("state") == "running"}
    by_cfg = any(u in urls for _, u in rd.get("config_providers") or [])  # 旧办法：安装脚本写进 config.toml
    by_core = [s for s in (rd.get("models") or {}).get("sources") or [] if s[1] == "user" and s[3] in urls]  # 新办法：Core 自己登记成来源
    regd = "Core 自己登记了 " + "、".join(f"{s[3]}（{s[2]}）" for s in by_core) + f"，装完后 {rd.get('model_wait_s')}s 可用" if by_core \
        else "安装脚本写进了 config.toml" if by_cfg else "没有登记"
    note = (f"探测到 {names}；{regd}；models.test {t.get('secs', '?')}s ok={t['ok']} {t.get('checks') or t.get('error')}")
    return ("过" if t["ok"] and (by_core or by_cfg) else "不过"), note


def report(args: argparse.Namespace) -> int:
    runs = []
    for p in map(Path, args.results):
        r = json.loads(p.read_text(encoding="utf-8"))
        log = p.with_suffix(".log")
        if log.is_file():  # 按当前规则从原始输出重新识别，几次跑批同一口径
            raw = re.sub(r"^\s*[\d.]+ ", "", log.read_text(encoding="utf-8"), flags=re.M)
            r["asks"] = [m[0].strip() for m in ASKS.finditer(raw)]
            r["terminal_cmds"] = sorted({m.group(0).strip() for m in TERMINAL_CMD.finditer(raw)})[:12]
        runs.append(r)
    lines = ["# MVP 核心集-丙", "", "| 能力 | 检查项 | 结果 | 说明 |", "|---|---|---|---|"]
    for it in ITEMS:
        if it.get("auto") == "s1" and runs:
            for r in runs:
                st, note = (judge_s1 if it["id"].startswith("S1") else judge_s2)(r)
                lines.append(f"| {it['cap']} | {it['title']}（{r['mode']}） | {st} | {note.replace('|', '/')} |")
        else:
            opt = "（optional）" if it.get("optional") else ""
            lines.append(f"| {it['cap']} | {it['title']}{opt} | 人工 | 条件：{it.get('needs', '')} |")
    lines += ["", "## 人工步骤", ""]
    for it in ITEMS:
        if it.get("manual"):
            lines += [f"### {it['id']} {it['title']}", "", f"条件：{it.get('needs', '')}", "", it["manual"].strip(), ""]
    text = "\n".join(lines) + "\n"
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="MVP 核心集-丙")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("s1")
    a.add_argument("--mode", choices=["oneliner", "selfhost", "app", "server"], required=True)
    a.add_argument("--relay-port", type=int, default=18899, help="server 模式：本机假中继的端口")
    a.add_argument("--model-wait", type=float, default=90, help="装好后等 Core 自己把引擎接上最多几秒")
    a.add_argument("--legacy-form", action="store_true", help="app 模式按旧表单记输入项（SSH 主机、用户名、密码三项）")
    a.add_argument("--install-url", default="https://familiar.yoliyoli.uk/install")
    a.add_argument("--src", default=str(HERE.parent.parent))
    a.add_argument("--work", default="~/mvp-core-c")
    a.add_argument("--port", type=int, default=0, help="不给 = 安装脚本自动挑空闲端口")
    a.add_argument("--with-uv", default="")
    a.add_argument("--env", action="append", default=[], help="额外环境变量 K=V（如 UV_DEFAULT_INDEX、UV_PYTHON_INSTALL_DIR），会写进结果")
    a.add_argument("--tag", default="", help="结果文件名和表里的标签，默认同 --mode")
    a.add_argument("--limit", type=float, default=1200, help="安装最多等几秒")
    a.add_argument("--keep-running", action="store_true")
    a.add_argument("--browser-wait", type=float, default=300, help="装好后等云电脑依赖装完最多几秒")
    b = sub.add_parser("report")
    b.add_argument("results", nargs="*")
    b.add_argument("--out", default="")
    sub.add_parser("checklist")
    args = ap.parse_args()
    if args.cmd == "s1":
        return s1(args)
    if args.cmd == "report":
        return report(args)
    args.results, args.out = [], ""
    return report(args)


if __name__ == "__main__":
    sys.exit(main())
