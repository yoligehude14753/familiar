# 按 uninstall_manifest.json 的步骤做「系统侧」清理（停服务、删开机项、删目录、清钥匙串 / 注册表）：machine.uninstall 起的清理进程用它。
# 只用标准库、不 import pam 里的别的模块：uninstall.py 把这个文件的源码原样拼进清理进程的脚本（_HELPER），Core 和代码目录被删后它还能接着跑。
# 要在 Core 进程里做的几步（解除中继认领、撤销分享、设备退出登录，manifest 里标 core: true）这里跳过，由 uninstall.py 在拉起清理进程前做完。
# 同一份清单的 Node 版执行器在 cli/lib/uninstall.mjs（npx @yoliyoli/familiar uninstall）；两边步骤顺序、变量展开、安全闸一致，守卫见 core/tests/test_uninstall_manifest.py。
# 每步幂等：不存在算「没找到」，失败只记下来、不挡后面的步骤。用法：results = run_steps(steps, skip_groups=())
import glob
import json
import os
import re
import shutil
import stat
import subprocess
import sys

HOME = os.path.expanduser("~")


def expand(s: str, env=None) -> str:
    env = os.environ if env is None else env
    home = env.get("HOME") or env.get("USERPROFILE") or HOME
    out = str(s)
    if out == "~" or out.startswith("~/"):
        out = home + out[1:]
    xdg = env.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    table = {"HOME": home, "XDG_CONFIG_HOME": xdg, "TMP": env.get("TMP") or env.get("TEMP") or env.get("TMPDIR") or "/tmp",
             "SYS_APPS": env.get("FAMILIAR_SYS_APPS") or "/Applications", "SYS_TMP": env.get("FAMILIAR_SYS_TMP") or "/tmp"}
    for k in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
        table[k] = env.get(k) or ""
    for k, v in table.items():
        out = out.replace("${" + k + "}", v)
    return out


def _safe(path: str, home: str) -> bool:
    """只删 Familiar 自己的东西：家目录本身、它的上级、根目录、太短的路径一律拒"""
    p = os.path.abspath(path)
    h = os.path.abspath(home)
    return not (p == h or h.startswith(p.rstrip(os.sep) + os.sep) or p == os.path.dirname(p) or len(p.strip(os.sep).split(os.sep)) < 2)


def _run(argv, timeout=30):
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
        return r.returncode, r.stdout or "", r.stderr or ""
    except FileNotFoundError:
        return 127, "", "not found"
    except (OSError, subprocess.SubprocessError) as e:
        return 126, "", str(e)


def _uid():
    return getattr(os, "getuid", lambda: 0)()  # Windows 没有 getuid；launchd 只在 Mac 用


def _rec(status, what, detail=""):
    return {"status": status, "what": what, "detail": detail}


def op_launchd_remove(s, env, home):
    out = []
    for item in s["labels"]:
        label, plist = item["label"], expand(item["plist"], env)
        loaded = _run(["launchctl", "print", f"gui/{_uid()}/{label}"])[0] == 0
        if loaded:
            _run(["launchctl", "bootout", f"gui/{_uid()}/{label}"])
        if os.path.lexists(plist):
            os.remove(plist)
            out.append(_rec("removed", plist))
        elif loaded:
            out.append(_rec("removed", label))
        else:
            out.append(_rec("absent", label))
    return out


def op_systemd_remove(s, env, home):
    out = []
    cfg = os.path.join(expand("${XDG_CONFIG_HOME}", env), "systemd", "user")
    touched = False
    for unit in s["units"]:
        f = os.path.join(cfg, unit)
        had = os.path.lexists(f)
        if had or _run(["systemctl", "--user", "is-enabled", unit])[0] == 0:
            _run(["systemctl", "--user", "disable", "--now", unit])
            touched = True
        if had:
            os.remove(f)
            out.append(_rec("removed", f))
        else:
            out.append(_rec("absent", unit))
    if touched:
        _run(["systemctl", "--user", "daemon-reload"])
        _run(["systemctl", "--user", "reset-failed"])
    return out


DATA_MARKERS = ("pam.db", "config.toml")  # 数据目录里一定有的文件：删整个目录前要看到其中之一，否则不像 Familiar 的数据目录，不删


def has_data_marker(d) -> bool:
    return any(os.path.exists(os.path.join(str(d), m)) for m in DATA_MARKERS)


def _proc_data_dir(pid, home):
    """一个 pam serve 进程用的数据目录：命令行 --data-dir > 环境变量 PAM_HOME > 默认 ~/.pam。读不到（进程没了、不是自己的、没有 /proc）返回 None，当「不能确定」。"""
    try:
        argv = open(f"/proc/{pid}/cmdline", "rb").read().decode("utf-8", "replace").split("\0")
        env = dict(kv.split("=", 1) for kv in open(f"/proc/{pid}/environ", "rb").read().decode("utf-8", "replace").split("\0") if "=" in kv)
    except OSError:
        return None
    raw = None
    for i, a in enumerate(argv):
        if a == "--data-dir" and i + 1 < len(argv):
            raw = argv[i + 1]
        elif a.startswith("--data-dir="):
            raw = a.split("=", 1)[1]
    raw = raw or env.get("PAM_HOME") or os.path.join(home, ".pam")
    return os.path.realpath(os.path.expanduser(raw.replace("~", home, 1) if raw.startswith("~") else raw))


# ───────── 进程归属判据 ─────────
# 清单里 kill_match 的每条 pattern 写成 {"args": "…", "own": "core-tree"|"data-dir"|"caffeinate-of-own-pid"}：
# 命令行里出现某个子串不等于这个进程是我们的（任何程序都能把自己 argv[0] 叫成 Resources/Core/run-core），
# 还要能说明它落在本产品的 App 目录 / 数据目录里，或者它等的 pid 属于本产品；判不出来就不杀，记 skipped + 原因。
# Node 版 cli/lib/uninstall.mjs 是同一套判据（同一份清单、同一个 fixture 出同样的 verdict）。
OWN_KINDS = ("core-tree", "data-dir", "caffeinate-of-own-pid")


def _cmdline(pid):
    """进程的完整命令行（argv 用空格连起来）。ps 三端都有，不依赖 /proc（macOS 没有）。"""
    code, o, _ = _run(["ps", "-o", "command=", "-p", str(pid)])
    return o.strip() if code == 0 else ""


def _pids_matching(pattern: str):
    """按命令行子串找进程（只是候选：是不是我们的，交给 _own_process 判）"""
    code, o, _ = _run(["pgrep", "-f", pattern])
    me = {os.getpid(), os.getppid()}
    return [int(x) for x in o.split() if x.isdigit() and int(x) not in me] if code == 0 else []


def _ppid(pid):
    code, o, _ = _run(["ps", "-o", "ppid=", "-p", str(pid)])
    v = o.strip()
    return int(v) if code == 0 and v.isdigit() else 0


def _exe_paths(pid, cmdline=None, exe=None):
    """这个进程的可执行路径候选：Windows 由调用方从 CIM 取 ExecutablePath；POSIX 用 argv[0]（只有绝对路径能判归属）
    与 Linux 的 /proc/<pid>/exe。相对名字 / 裸名字判不出位置，不算候选。"""
    out = [exe] if exe else []
    cl = _cmdline(pid) if cmdline is None else cmdline
    argv0 = cl.split()[0] if cl else ""
    if argv0.startswith("/"):
        out.append(argv0)
    try:
        out.append(os.readlink(f"/proc/{pid}/exe"))
    except OSError:
        pass
    return [p for p in out if p]


def _under(path, roots) -> bool:
    p = os.path.realpath(path)
    for r in roots:
        rp = os.path.realpath(r)
        if p == rp or p.startswith(rp.rstrip(os.sep) + os.sep):
            return True
    return False


def _waited_pid(cmdline):
    """caffeinate -i -w <pid> 里的 <pid>；不是这个形状返回 0"""
    toks = cmdline.split()
    for i, t in enumerate(toks):
        if t == "-w" and i + 1 < len(toks):
            return int(toks[i + 1]) if toks[i + 1].isdigit() else 0
        if t.startswith("-w") and t[2:].isdigit():
            return int(t[2:])
    return 0


def _ancestors(pid, depth=8):
    out, cur = [], pid
    for _ in range(depth):
        cur = _ppid(cur)
        if cur <= 1:
            break
        out.append(cur)
    return out


def _own_process(own, roots, data_dirs, pid, cmdline=None, exe=None, core_pids=()):
    """这个 pid 是不是本产品的进程：返回 (True/False, 判据成立返回 ""，否则返回判不出的原因)"""
    if own == "core-tree":
        cands = _exe_paths(pid, cmdline, exe)
        if not cands:
            return False, "no-executable-path"
        return (True, "") if any(_under(c, roots) for c in cands) else (False, "not-under-product-roots")
    if own == "data-dir":
        dirs = [d for d in data_dirs if d]
        if not dirs:
            return False, "no-data-dir-known"
        cl = _cmdline(pid) if cmdline is None else cmdline
        if not cl:
            return False, "no-cmdline"
        forms = [f for d in dirs for f in (d, os.path.realpath(d))]
        return (True, "") if any(f in cl for f in forms) else (False, "no-data-dir-in-cmdline")
    if own == "caffeinate-of-own-pid":
        cl = _cmdline(pid) if cmdline is None else cmdline
        waited = _waited_pid(cl)
        if waited and waited in core_pids:
            return True, ""  # 产品自己记着这个 pid（<数据目录>/core.json 的持有者）：不用再猜可执行路径
        if waited and _own_process("core-tree", roots, data_dirs, waited, core_pids=core_pids)[0]:
            return True, ""  # 它在等的是我们的进程（App 起了 caffeinate 攥着唤醒锁等本机核退出）
        if any(_own_process("core-tree", roots, data_dirs, a, core_pids=core_pids)[0] for a in _ancestors(pid)):
            return True, ""  # 我们的进程起的
        return False, "not-product-process"
    return False, "no-ownership-rule"


def _core_pids(dirs):
    """产品自己记着的本机核 pid：每个数据目录的 core.json（runtime/core_lock.py 的 CoreLock 写的持有者：pid / role / port），
    和 Windows 壳写的 pam-core.pid（同一件事：谁是本机核）。

    为什么值得接：caffeinate -i -w <pid> 等的 pid 就是本机核自己（macos/scripts/run_core.sh 的 keep_awake $$，之后 exec 成 Core，
    pid 不变），core.json 里那条就是它。可它只是「多一条正判据」：Core 正常退出时 CoreLock.release() 会把 core.json 删掉，
    而且判 caffeinate 时本机核往往已经被前一条 pattern 结束了——所以它不能单独当判据，判不出来还是走可执行路径 / 祖先链。
    两个文件名都是产品既有的，不新造状态：core.lock 只是锁文件（flock，里面不写 pid），pid 在 core.json / pam-core.pid 里。
    """
    out = set()
    for d in dirs:
        for name, field in (("core.json", "pid"), ("pam-core.pid", "")):
            try:
                with open(os.path.join(str(d), name), encoding="utf-8") as f:
                    raw = f.read().strip()
                pid = json.loads(raw).get(field) if field else int(raw)
            except (OSError, ValueError, AttributeError, TypeError):
                continue
            if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
                out.add(pid)
    return out


def _own_context(steps, env, home, data_dir=None):
    """本产品的 App 目录与数据目录：从清单里 mac-app / win-app-dir 的 paths 与各步的 data_dirs 推，不写死。
    run_steps 算一次塞进每一步（跟 _data_dir 一样），Node 版按同一份 steps 算，两边判据一致。"""
    app, data = [], []
    for s in steps:
        if s.get("id") in ("mac-app", "win-app-dir"):
            app += s.get("paths") or []
        elif s.get("id") == "win-uninstaller":  # 桌面 App 的安装目录（卸载程序所在处）也是本产品的 App 目录
            app += list(s.get("dirs") or [])
            app += [s["dir"]] if s.get("dir") else []
        elif s.get("id") == "data-dirs":
            data += s.get("paths") or []
        data += s.get("data_dirs") or []
        app += s.get("own_roots") or []  # kill 步骤自己带的根：Core 的清理进程拿不到 app_level 那几步
    # 数据目录留展开后的原样（不 realpath）：进程命令行里写的就是用户给的那条路径（macOS 上 /var 与 /private/var 是同一个
    # 地方的两个写法，只留 realpath 会让 /var 写法的命令行匹配不上）；判归属时两种写法都试（_own_process）。
    dirs = [expand(d, env) for d in data]
    if data_dir:
        dirs.append(str(data_dir))
    roots = [expand(p, env) for p in app] + dirs
    dirs = list(dict.fromkeys(dirs))
    return {"roots": list(dict.fromkeys(roots)), "data_dirs": dirs, "core_pids": _core_pids(dirs)}


def _judge(s, own, pid, exe, cmdline, ctx, home):
    """一条 pattern 命中一个 pid：判它该不该杀。返回 (True/False, 原因)"""
    if own:
        return _own_process(own, ctx.get("roots") or [], ctx.get("data_dirs") or [], pid, cmdline, exe, ctx.get("core_pids") or ())
    if s.get("match_data_dir"):  # 老形状（pattern 是裸字符串）：按 --data-dir / PAM_HOME 判它用着哪个数据目录
        mine = s.get("_data_dir")
        if not mine:
            return False, "no-data-dir-known"
        return (True, "") if _proc_data_dir(pid, home) == os.path.realpath(mine) else (False, "not-this-data-dir")
    return False, "no-ownership-rule"


def _win_matches(args):
    """Windows：一次问出命中 pattern 的进程（pid / 可执行路径 / 命令行），归属由 Python 侧判，不在这里顺手杀"""
    ps = ("Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -like '*%s*' } | "
          "ForEach-Object { \"$($_.ProcessId)\" + [char]9 + \"$($_.ExecutablePath)\" + [char]9 + \"$($_.CommandLine)\" }"
          % args.replace("'", "''"))
    code, o, _ = _run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps], 60)
    found = []
    for ln in (o.splitlines() if code == 0 else []):
        pid_s, _, rest = ln.partition("\t")
        if not pid_s.strip().isdigit():
            continue
        exe, _, cmd = rest.partition("\t")
        found.append((int(pid_s.strip()), exe.strip() or None, cmd.strip() or None))
    return found


def op_kill_match(s, env, home):
    out = []
    ctx = s.get("_own") or {}
    if s.get("match_data_dir") and os.name != "nt" and not s.get("_data_dir"):  # 不知道要卸的是哪个数据目录，就不动任何进程：宁可留着也不误杀同一账号下别的 Familiar
        return [_rec("kept", "进程", "不知道要清理的数据目录，没动")]
    for raw in s["patterns"]:
        args = raw["args"] if isinstance(raw, dict) else raw
        own = raw.get("own") if isinstance(raw, dict) else ""
        found = _win_matches(args) if os.name == "nt" else [(p, None, None) for p in _pids_matching(args)]
        targets, reasons = [], set()
        for pid, exe, cmdline in found:
            ok, why = _judge(s, own, pid, exe, cmdline, ctx, home)
            if ok:
                targets.append(pid)
            else:
                reasons.add(why)
        for pid in targets:
            try:
                if os.name == "nt":
                    _run(["taskkill.exe", "/PID", str(pid), "/T", "/F"], 60)
                else:
                    os.kill(pid, 15)
            except OSError:
                pass  # 已经退出
        if targets:
            out.append(_rec("removed", f"进程 {args}（{len(targets)} 个）", f"pid-count:{len(targets)}"))
        if reasons:
            out.append(_rec("skipped", f"进程 {args}（{len(found) - len(targets)} 个没动）", ",".join(sorted(reasons))))
        if not targets and not reasons:
            out.append(_rec("absent", f"进程 {args}"))
    return out


def op_kill_port(s, env, home):
    out = []
    for port in s.get("ports") or [18820]:
        pids = []
        if os.name != "nt":
            code, o, _ = _run(["lsof", "-ti", f"tcp:{port}", "-sTCP:LISTEN"])
            for x in (o.split() if code == 0 else []):
                _, cmd, _ = _run(["ps", "-o", "command=", "-p", x])
                if any(m in cmd for m in s["only_if_command_matches"]) and x.isdigit() and int(x) != os.getpid():
                    try:
                        os.kill(int(x), 15)
                        pids.append(x)
                    except OSError:
                        pass
        out.append(_rec("removed", f"端口 {port} 的占用进程（{len(pids)} 个）") if pids else _rec("absent", f"端口 {port} 的占用进程"))
    return out


def op_linger_disable(s, env, home):
    user = env.get("USER") or env.get("LOGNAME") or ""
    if _run(["loginctl", "show-user", user, "-p", "Linger", "--value"])[1].strip() != "yes":
        return [_rec("absent", "linger")]
    if s.get("unless_other_enabled_units"):
        _, o, _ = _run(["systemctl", "--user", "list-unit-files", "--state=enabled", "--no-legend", "--no-pager"])
        others = [ln for ln in o.splitlines() if ln.strip() and "pam-" not in ln and "familiar-" not in ln]
        if others:
            return [_rec("kept", "linger（这个账号还有别的用户服务在用，没动）")]
    code = _run(["loginctl", "disable-linger", user])[0]
    return [_rec("removed", "linger") if code == 0 else _rec("failed", "linger", "loginctl disable-linger 没成功，需要有权限的账号手动运行 sudo loginctl disable-linger " + user)]


def _writable_then_retry(func, path, _exc):
    os.chmod(path, stat.S_IWRITE)  # Windows 上 git 对象是只读的，不改权限删不掉
    func(path)


def _rm(path, home):
    if not _safe(path, home):
        return _rec("failed", path, "路径不安全，没删")
    if not os.path.lexists(path):
        return _rec("absent", path)
    try:
        if os.path.islink(path) or os.path.isfile(path):
            os.remove(path)
        else:
            shutil.rmtree(path, onexc=_writable_then_retry)
    except OSError as e:
        return _rec("failed", path, str(e))
    return _rec("removed", path)


def op_path_remove(s, env, home):
    out = []
    for raw in s["paths"]:
        p = expand(raw, env)
        for hit in (glob.glob(p) if "*" in p else [p]) or ([] if "*" in p else [p]):
            ra = s.get("require_any")
            if ra and os.path.isdir(hit) and not any(os.path.exists(os.path.join(hit, x)) for x in ra):
                out.append(_rec("absent", hit, "不像 Familiar 的数据目录，没动"))
                continue
            rt = s.get("require_text")
            if rt and os.path.isdir(hit):
                try:
                    ok = rt["contains"].encode() in open(os.path.join(hit, rt["file"]), "rb").read()
                except OSError:
                    ok = False
                if not ok:
                    out.append(_rec("absent", hit, "不是 Familiar，没动"))
                    continue
            out.append(_rm(hit, home))
        if "*" in p and not glob.glob(p):
            out.append(_rec("absent", p))
    return out


def op_uv_cleanup(s, env, home):
    marked = any(os.path.exists(os.path.join(expand(d, env), s["marker"])) for d in s["data_dirs"])
    if not marked:
        return [_rec("absent", "uv（不是 Familiar 装的，没动）")]
    return [_rec(r["status"], r["what"], r["detail"]) for r in (_rm(expand(p, env), home) for p in s["paths"])]


def op_lsregister_unregister(s, env, home):
    ls = "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
    out = []
    for a in s["apps"]:
        p = expand(a, env)
        if not os.path.isdir(p):
            out.append(_rec("absent", f"登记 {p}"))
            continue
        out.append(_rec("removed", f"登记 {p}") if _run([ls, "-u", p])[0] == 0 else _rec("failed", f"登记 {p}", "lsregister -u 没成功"))
    return out


def op_keychain_delete(s, env, home):
    out = []
    for svc in s["services"]:
        n = 0
        while n < 50 and _run(["security", "delete-generic-password", "-s", svc])[0] == 0:
            n += 1
        out.append(_rec("removed", f"钥匙串 {svc}（{n} 条）") if n else _rec("absent", f"钥匙串 {svc}"))
    return out


def op_defaults_delete(s, env, home):
    return [_rec("removed", f"偏好设置 {d}") if _run(["defaults", "delete", d])[0] == 0 else _rec("absent", f"偏好设置 {d}") for d in s["domains"]]


def op_tcc_reset(s, env, home):
    return [_rec("removed", f"系统授权 {b}") if _run(["tccutil", "reset", "All", b])[0] == 0 else _rec("absent", f"系统授权 {b}") for b in s["bundle_ids"]]


def op_reg_delete_tree(s, env, home):
    out = []
    for k in s["keys"]:
        if _run(["reg", "query", k])[0] != 0:
            out.append(_rec("absent", k))
        else:
            out.append(_rec("removed", k) if _run(["reg", "delete", k, "/f"])[0] == 0 else _rec("failed", k, "reg delete 没成功"))
    return out


def op_reg_delete_value(s, env, home):
    out = []
    for v in s["values"]:
        what = f"{v['key']}\\{v['name']}"
        if _run(["reg", "query", v["key"], "/v", v["name"]])[0] != 0:
            out.append(_rec("absent", what))
        else:
            out.append(_rec("removed", what) if _run(["reg", "delete", v["key"], "/v", v["name"], "/f"])[0] == 0 else _rec("failed", what, "reg delete 没成功"))
    return out


def _credman_needles(s):
    """凭据管理器里要删的条目：match_any 逐个删（每档 app id + 历史 app id）；单值 match 也认"""
    raw = s.get("match_any") if isinstance(s.get("match_any"), list) else ([s["match"]] if s.get("match") else [])
    return [str(n).lower() for n in raw if str(n or "").strip()]


def op_credman_delete(s, env, home):
    needles = _credman_needles(s)
    if not needles:
        return [_rec("skipped", "凭据管理器里的条目", "no-match-list")]
    code, o, _ = _run(["cmdkey", "/list"])
    targets = []
    for ln in o.splitlines():
        low = ln.lower()
        if ":" in ln and "target" in low and any(n in low for n in needles):
            tail = ln.split(":", 1)[1]
            t = tail.strip().split("=", 1)[-1].strip() if "=" in tail else tail.strip()
            if t and t not in targets:
                targets.append(t)
    out = []
    for t in targets:
        out.append(_rec("removed", f"凭据 {t}") if _run(["cmdkey", f"/delete:{t}"])[0] == 0 else _rec("failed", f"凭据 {t}", "cmdkey /delete 没成功"))
    return out or [_rec("absent", "凭据管理器里的 Familiar 条目")]


def _uninstaller_pairs(s):
    """(安装目录, 卸载程序名) 成对：新形状 dirs/exes 按下标；单值 dir/exe 仍读得到。
    两份列表长度不一致是清单写坏了：抛 ValueError 让 run_steps 记 failed，而不是悄悄少跑一档。"""
    dirs, exes = s.get("dirs"), s.get("exes")
    if isinstance(dirs, list) or isinstance(exes, list):
        dirs, exes = list(dirs or []), list(exes or [])
        if len(dirs) != len(exes):
            raise ValueError(f"dirs / exes 长度不一致：{len(dirs)} != {len(exes)}")
        return list(zip(dirs, exes))
    return [(s["dir"], s["exe"])] if s.get("dir") and s.get("exe") else []


def _reg_value(key, name):
    """读注册表一个值：("ok", 值) / ("absent", "") / ("unreadable", "")。reg.exe 找不到键或值返回 1；没跑起来是 126 / 127。"""
    code, out, _ = _run(["reg", "query", key, "/v", name], 30)
    if code != 0:
        return ("absent", "") if code == 1 else ("unreadable", "")
    pat = re.compile(r"^\s*" + re.escape(name) + r"\s+REG_(?:EXPAND_)?SZ\s+(.*?)\s*$", re.IGNORECASE)
    for ln in out.splitlines():
        hit = pat.match(ln)
        if hit:
            return ("ok", hit.group(1))
    return ("absent", "")


def parse_uninstall_string(s):
    """UninstallString → (exe, [参数])。electron-builder 写的是 '"<安装目录>\\Uninstall X.exe" /currentuser'
    （app-builder-lib/templates/nsis/include/installer.nsh 的 registryAddInstallInfo 段）；没加引号时按第一个词当 exe
    （路径带空格时模板一定加引号），解析不出来返回 ("", [])。"""
    t = str(s or "").strip()
    if not t:
        return "", []
    if t[0] == '"':
        end = t.find('"', 1)
        return ("", []) if end < 0 else (t[1:end], t[end + 1:].split())
    parts = t.split()
    return (parts[0], parts[1:]) if parts else ("", [])


def _registry_uninstaller(s, guid, env):
    """按 NSIS guid 读注册表里记着的卸载命令：返回 (卸载程序路径, 参数, 原因码)，原因码 "" 表示读到了。

    electron-builder 只装给当前用户（windows/package.json build.nsis.perMachine = false → SHELL_CONTEXT = HKCU）时写：
      <registry_keys.uninstall>\\<guid> 的 UninstallString = '"$INSTDIR\\Uninstall X.exe" /currentuser'（include/installer.nsh 的
      registryAddInstallInfo），没有就退到 QuietUninstallString。用户改过安装目录时 dirs/exes 里那套默认路径落空，
    这条是唯一还记着「装到哪、卸载程序叫什么的」的地方——按它跑，跟用户在「添加/删除程序」里点卸载是同一件事。
    InstallLocation 在另一个键（<registry_keys.install>\\<guid>），是卸载程序自己要读的 $INSTDIR（NSIS 模板的
    INSTALL_REGISTRY_KEY），跑卸载用不到它，所以这里不另读一次：少一次注册表查询、少一处会失败的地方。
    """
    keys = s.get("registry_keys") or {}
    ukey = expand(str(keys.get("uninstall") or ""), env).replace("{guid}", guid)
    if not ukey:
        return "", [], "registry-key-absent"
    st, raw = _reg_value(ukey, "UninstallString")
    if st == "absent":
        st, raw = _reg_value(ukey, "QuietUninstallString")
    if st == "unreadable":
        return "", [], "registry-unreadable"
    if st != "ok":
        return "", [], "registry-key-absent"
    exe, args = parse_uninstall_string(raw)
    if not exe:
        return "", [], "registry-uninstall-string-unparsed"
    return exe, [a for a in args if a != "/S"], ""  # /S 下面统一加（UninstallString 里没有，QuietUninstallString 里有）


def _path_key(p) -> str:
    """同一个卸载程序不跑第二遍：Windows 路径不分大小写，比较前折一下（Node 版 pathKey 一样，两边判据对得齐）"""
    return os.path.abspath(str(p)).lower()


def op_nsis_uninstall(s, env, home):
    out = []
    pairs = _uninstaller_pairs(s)
    guids = s.get("registry_guids")
    guids = list(guids) if isinstance(guids, list) else []
    if guids and len(guids) != len(pairs):
        raise ValueError(f"registry_guids / dirs 长度不一致：{len(guids)} != {len(pairs)}")
    ran = set()
    for i, (raw_dir, exe_name) in enumerate(pairs):
        d = expand(raw_dir, env)
        exe = os.path.join(d, exe_name)
        if os.path.isfile(exe):
            code = _run([exe, "/S", f"_?={d}"], 180)[0]
            ran.add(_path_key(exe))
            out.append(_rec("removed", exe) if code == 0 else _rec("failed", exe, f"卸载程序退出码 {code}"))
            continue
        guid = guids[i] if i < len(guids) else ""
        if not guid:
            out.append(_rec("absent", exe))  # 这一档没装：跳过，不报错（改名前的安装目录没有历史 guid，只走默认路径）
            continue
        # 默认目录里没有卸载程序：用户装到别处了，按 guid 读注册表
        reg_exe, reg_args, why = _registry_uninstaller(s, guid, env)
        if why == "registry-key-absent":
            out.append(_rec("absent", exe, f"{why} (guid {guid})"))
            continue
        if why:
            out.append(_rec("skipped", exe, f"{why} (guid {guid})"))
            continue
        if _path_key(reg_exe) in ran:
            out.append(_rec("absent", exe, f"registry-same-uninstaller ({reg_exe})"))
            continue
        if not os.path.isfile(reg_exe):
            out.append(_rec("skipped", reg_exe, f"registry-uninstaller-missing (guid {guid})；注册表还指着它，磁盘上没有了，安装目录要手动删"))
            continue
        # 跑注册表里记的那条命令（exe + 它记的参数 + 静默）：NSIS 卸载程序会把自己拷到 %TEMP% 去跑，
        # 这样 $INSTDIR 里连卸载程序自己都能删掉；默认目录那条路保持原来的 _?=<目录> 形式（真机验证过的形状）
        code = _run([reg_exe, "/S", *reg_args], 180)[0]
        ran.add(_path_key(reg_exe))
        if code == 0:
            out.append(_rec("removed", reg_exe, f"registry:{guid}"))
        else:
            out.append(_rec("failed", reg_exe, f"卸载程序退出码 {code}（registry:{guid}）"))
    return out or [_rec("absent", "Windows 卸载程序")]


def _read_marker(s, env):
    """Familiar 装引擎时写的标记（scripts/install_engine.sh、engine_win.py）：by=familiar 才算数。返回 (标记文件路径, 内容) 或 (None, None)。"""
    import json

    for d in s["marker_dirs"]:
        f = os.path.join(expand(d, env), s["marker"])
        try:
            with open(f, encoding="utf-8") as r:
                m = json.load(r)
        except (OSError, ValueError):
            continue
        if isinstance(m, dict) and m.get("by") == "familiar":
            return f, m
    return None, None


def _strata_cmd(m, *args):
    """尽力让 Strata 自己先停：标记里记的 strata 路径还在才跑；失败不拦后面的删除。"""
    exe = (m or {}).get("strata_bin") or ""
    if exe and os.path.isfile(exe):
        _run([exe, *args], 60)


def op_engine_remove(s, env, home):
    """删 Familiar 装的推理引擎（Strata）：只认带 Familiar 标记的。启动项（launchd / systemd 单元 / Run 键）一定清；
    Strata 目录、权重、日志和 profile 只在标记写明「Terminal 是 Familiar 全新装的」时才删，用户原来就有的 Strata 和模型不动。"""
    out = []
    mf, m = _read_marker(s, env)
    svc = (m or {}).get("service") or {}
    kind = svc.get("kind") or ""
    # 1. 启动项
    plat = s.get("_platform") or sys.platform
    if plat == "darwin":
        lab = s["launchd"]
        plist = expand(lab["plist"], env)
        if m:
            _strata_cmd(m, "launch", "--stop")
        loaded = _run(["launchctl", "print", f"gui/{_uid()}/{lab['label']}"])[0] == 0
        if loaded:
            _run(["launchctl", "bootout", f"gui/{_uid()}/{lab['label']}"])
        if os.path.lexists(plist):
            os.remove(plist)
            out.append(_rec("removed", plist))
        else:
            out.append(_rec("removed", lab["label"]) if loaded else _rec("absent", lab["label"]))
    elif plat == "win32":
        rv = s["run_value"]
        if m:
            _strata_cmd(m, "launch", "--stop")
        what = f"{rv['key']}\\{rv['name']}"
        if _run(["reg", "query", rv["key"], "/v", rv["name"]])[0] != 0:
            out.append(_rec("absent", what))
        else:
            out.append(_rec("removed", what) if _run(["reg", "delete", rv["key"], "/v", rv["name"], "/f"])[0] == 0 else _rec("failed", what, "reg delete 没成功"))
    else:
        unit_f = svc.get("file") or ""
        cfg = os.path.join(expand("${XDG_CONFIG_HOME}", env), "systemd", "user")
        if kind == "systemd" and unit_f and os.path.dirname(os.path.abspath(unit_f)) == os.path.abspath(cfg) and os.path.lexists(unit_f):
            try:
                mine = s["systemd"]["require_text"] in open(unit_f, encoding="utf-8", errors="replace").read()
            except OSError:
                mine = False
            if mine:
                unit = os.path.basename(unit_f)
                _run(["systemctl", "--user", "disable", "--now", unit])
                os.remove(unit_f)
                _run(["systemctl", "--user", "daemon-reload"])
                _run(["systemctl", "--user", "reset-failed"])
                out.append(_rec("removed", unit_f))
            else:
                out.append(_rec("kept", unit_f, "不是 Familiar 写的单元，没动"))
        elif kind == "runtime":
            _strata_cmd(m, "runtime", "stop", "--profile", m.get("preset") or "familiar-engine")
            out.append(_rec("removed", "strata runtime（familiar-engine）"))
        else:
            out.append(_rec("absent", "Familiar 装的引擎启动项"))
    # 2. 文件
    if not m:
        out.append(_rec("absent", "Strata 安装标记（不是 Familiar 装的，Strata 和模型没动）"))
        return out
    if m.get("fresh_terminal") is True:
        data = m.get("data_dir") or ""
        base = os.path.basename(os.path.abspath(data)).lower() if data else ""
        if not data or base != "strata" or os.path.dirname(os.path.abspath(mf)) != os.path.abspath(data):
            out.append(_rec("kept", data or mf, "Strata 目录不在标准位置（目录名不是 strata），没删，请手动处理"))
        else:
            bin_ = m.get("strata_bin") or ""
            if bin_ and os.path.islink(bin_) and os.path.realpath(bin_).startswith(os.path.realpath(data) + os.sep):
                out.append(_rm(bin_, home))
            for key in ("state_dir", "config_dir"):
                p = m.get(key) or ""
                if p and os.path.basename(os.path.abspath(p)).lower() == "strata":
                    out.append(_rm(p, home))
            out.append(_rm(data, home))
            pe = m.get("path_entry")
            if pe and plat == "win32":
                ps = ("$e='%s'; $u=[Environment]::GetEnvironmentVariable('Path','User'); "
                      "$n=($u -split ';' | Where-Object { $_ -and $_ -ine $e }) -join ';'; "
                      "[Environment]::SetEnvironmentVariable('Path',$n,'User')" % pe.replace("'", "''"))
                code = _run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps], 60)[0]
                out.append(_rec("removed", f"用户 PATH 里的 {pe}") if code == 0 else _rec("failed", f"用户 PATH 里的 {pe}", "没改成功"))
    else:
        # 用户原来就有 Strata：只收 Familiar 自己建的（预设 / profile 和标记），模型和程序不动
        preset = m.get("preset") or "familiar-engine"
        cfg = m.get("config_dir") or ""
        if cfg and os.path.basename(os.path.abspath(cfg)).lower() == "strata":
            for sub in ("profiles", "presets"):
                out.append(_rm(os.path.join(cfg, sub, preset + ".json"), home))
        out.append(_rm(mf, home))
        out.append(_rec("kept", m.get("data_dir") or "Strata", "Strata 和模型不是 Familiar 装的，没动"))
    return out


OPS = {k[3:]: v for k, v in list(globals().items()) if k.startswith("op_")}


def run_steps(steps, skip_groups=(), env=None, platform=None, log=None, skip_app_level=False, data_dir=None):
    """按顺序跑 manifest 步骤里属于这个平台、不是 core 专属、不在 skip_groups 的（skip_app_level=True 时也跳过桌面 App 自己的步骤）；返回 [{id, group, status, what, detail}]"""
    env = os.environ if env is None else env
    platform = platform or sys.platform
    home = env.get("HOME") or env.get("USERPROFILE") or HOME
    own = _own_context(steps, env, home, data_dir)  # 归属判据的根：本产品的 App 目录 + 数据目录（kill_match 用）
    results = []
    for s in steps:
        if platform not in s.get("platforms", []) or s.get("core") or s.get("group") in skip_groups or s.get("legacy") or (skip_app_level and s.get("app_level")):
            continue
        fn = OPS.get(s["op"])
        try:
            rs = fn({**s, "_platform": platform, "_data_dir": data_dir, "_own": own}, env, home) if fn else [_rec("failed", s["op"], "没有这个操作")]
        except Exception as e:  # noqa: BLE001  任何一步出错都继续往下
            rs = [_rec("failed", s["id"], f"{type(e).__name__}: {e}")]
        for r in rs:
            r.update(id=s["id"], group=s["group"])
            results.append(r)
            if log:
                log(r)
    return results
