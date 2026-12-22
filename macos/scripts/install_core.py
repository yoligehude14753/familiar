#!/usr/bin/env python3
# 用途：渲染/安装 Mac 本机核的 launchd 服务：情况 D「在这台 Mac 上运行」的独立核 mac-solo（~/.pam-solo、18820），须 --standalone / PAM_STANDALONE=1。
#       以前的 HA 本地核 mac-local（~/.pam-core + ha.toml）随主备层一起删了，不带 --standalone 直接停止。
# 用法：python3 macos/scripts/install_core.py --runtime <App/Contents/Resources/Core> --standalone [--apply]；默认只打印计划。
#       改写已存在的 plist 前先比 Label / PAM_NODE_ID / PAM_HOME（改名前的旧包写的那份也算同一个服务，见 owned_service）；
#       写盘走临时文件 + plutil -lint + rename，launchd 不会读到半个 plist。renew-core 的路径自愈就是调这里 --apply。
# 本机核的 runtime 目录（Python + 依赖环境，D4）跟机器走、不跟数据目录走：默认 ~/Library/Application Support/Familiar/runtime/，
#   PAM_RUNTIME_DIR 可覆盖；这里把它算成绝对路径写进 plist 的 EnvironmentVariables（run-core.sh 认同一个变量）并建好 0700，
#   免得 launchd 首次启动时目录还不存在。这份包是无 Group 版（Core/group=0）时同样往 EnvironmentVariables 写 PAM_GROUP，
#   Core 在装配层整组不登记团队五个模块（docs/design/nogroup-variant.md）。
# 修 D8（App 被拖进废纸篓留下的僵尸 launchd）：装之前先把「注定起不来的旧登记」清掉，再装新的——
#   1. 旧 plist 的 ProgramArguments / WorkingDirectory 指向已经不存在的路径 → 当成失效 plist，原子重写并换到新路径；
#   2. plist 文件已经不在了、launchd 里却还登记着这个 label（卸载只删了文件 / 清过 LaunchAgents）→ 先 bootout 再装，
#      以前这里直接报「拒绝停止其他服务」，用户从此装不上，只有注销重登才解开；
#   3. 同一个 label 上一份读不出来的 plist（旧版非原子写留下的半个文件）→ 挪到一边（.broken-<时间戳>）再重写；
#   4. 同一份数据目录上、能确认是 Familiar 旧版本机核的死服务（家族特征 ≥ 2/3 且启动路径已失效）→ bootout +
#      文件挪成 .zombie-<时间戳>。活的、认不准的一律不碰（宁可留僵尸，不许关别人的服务），跳过原因写进 plan 的
#      zombie_skipped。装完这台机器上只有一份指向本包的 LaunchAgent。
# FIX-MAC-AGENT（用户实机：plist 指着已不存在的 .app → launchd 每 10 s 重试、runs=2276）：
#   生成 plist 之前校验 WorkingDirectory / run-core 真实存在（runtime_ready），写盘口再拦一次（write_plist_atomic），
#   这一版跑不了时先把指向死路径的旧登记 bootout + 挪走（drop_dead_agent），
#   plist 改成 KeepAlive={SuccessfulExit:false} + ThrottleInterval=60，run-core 遇配置错误 exit 0 停掉重试（run_core.sh）。
# 依赖：Python 3.9+ 标准库（install-core 复用种子 / 系统 python3 跑它，不为此下载 cpython，见 P8）；
#   测试不调用 launchctl（PAM_LAUNCHCTL / PAM_PLUTIL 可换成桩）。
#
# P6（`bootout → bootstrap` 17 ms 竞态）：`launchctl bootout` 是**异步**的，返回 0 只代表请求被受理，
#   此刻服务可能还在退出；紧接着 bootstrap 同一个 label 会撞上「Input/output error(5) / Operation already
#   in progress(37)」，用户看到的是「装不上，重试也没用」。现在 bootout 之后循环 `launchctl print
#   gui/<uid>/<label>` 直到这个 label 真的从域里消失（每 100 ms 一次，上限 10 s）再 bootstrap，
#   并对 5 / 37 这类瞬态退出码做有限退避重试（wait_unloaded + install() 里的 stop() / bootstrap_with_retry）。
from __future__ import annotations

import argparse
import json
import os
import plistlib
import shlex
import subprocess
import sys
import time
from pathlib import Path

MANAGER = "familiar-desktop"
# 「明显配置错误时不要反复重启」（FIX-MAC-AGENT）：launchd 拉的 run-core 遇到 Core 目录 / uv 不在这类错时直接 exit 0，
# 配合下面 plist 里的 KeepAlive={SuccessfulExit:false}，launchd 认为这一轮结束了、不再拉起。
# 这个环境变量让 run-core 分得清「launchd 拉的」和「installer / 人跑的（--prepare）」：后者仍要非零退出，
# install() 的 check=True 才能看见失败。
UNDER_LAUNCHD_ENV = "PAM_UNDER_LAUNCHD"
# launchd 没写 ThrottleInterval 时默认 10 s 一次：用户机上那条指向死路径的 plist 就这样跑了 2276 轮。
# 写 60 s：真连续失败时最坏 1 分钟一次，日志与 CPU 不再被打满，用户也来得及看见原因。
THROTTLE_INTERVAL_S = 60
# P6：bootout 之后等 launchd 真把 label 摘掉（100 ms 一探，上限 10 s）
BOOTOUT_POLL_S = 0.1
BOOTOUT_WAIT_S = 10.0
# P6：瞬态退出码——5 = Input/output error（服务正在退出的窗口里 bootstrap / bootout 会拿到），
# 37 = Operation already in progress（同一个 label 正在 bootstrap）。都不是「装不上」，退避重试即可。
TRANSIENT_EXIT_CODES = (5, 37)
# P6：bootstrap 的退避序列（秒），用完还不行就报真错，不再无限重试
BOOTSTRAP_BACKOFF_S = (0.2, 0.4, 0.8, 1.6, 2.0)
# 节点名与端口同 core/src/pam/conf/deploy_config.py SOLO_NODE / SOLO_PORT
SOLO_LABEL = "uk.yoliyoli.pam-solo"
SOLO_NODE = "mac-solo"
SOLO_PORT = 18820
# 数据目录名（默认 ~/.pam-solo）：与 SOLO_LABEL / SOLO_PORT 一起就是开源档（profiles/open.toml 的 identity 段）的本机身份。
# 为什么是常量：本脚本随 .app 发到用户机上，运行时没有仓库的 profiles/，读不到档；一致性由 core/tests/test_cli_open_identity.py 断言（改档不改这里就红）。
SOLO_DATA_DIR = ".pam-solo"
# 本机核的 runtime 目录（Python 3.12 + 依赖环境 + uv 缓存 + deps-status.json）：跟机器走，不跟数据目录走
# （数据目录会被备份 / 同步 / 换机器搬走，里面的 venv 与绝对路径绑死）。run-core.sh 用同一个值。
RUNTIME_SUBDIR = "Library/Application Support/Familiar/runtime"
# 无 Group 版（package_core.sh 写的 Core/group）：Core 装配层据此整组不登记 team/project/iteration/review/share_sync
GROUP_FILE, GROUP_ENV = "group", "PAM_GROUP"
# Familiar 家族的 launchd label 前缀（build_app.sh 按 profiles/<档>.toml 的 launchd_label 生成：
# open 档 uk.yoliyoli.pam-*、正式档 app.familiar.core*，open 的 bundle 前缀是 dev.yoli.pam.*）。
# 只当「像不像自家人」的一个信号，单独命中不算数（P1 复审：别把别人的正常服务当成僵尸关掉）
FAMILY_LABEL_PREFIXES = ("uk.yoliyoli.pam-", "app.familiar.", "dev.yoli.pam.")
# 本机核的节点名：当前 SOLO_NODE（mac-solo）；mac-local 是已删的 HA 本地核旧节点，旧版本写下的 plist 里还可能出现
LEGACY_NODES = ("mac-local",)
# 测试钩子：整条链路（renew-core → install_core.py）在 macos/scripts/test_core_renew.sh 里用桩替换，
# 免得测试碰到真的 launchd。生产跑的时候两者都是系统自带的绝对路径。
LAUNCHCTL = os.environ.get("PAM_LAUNCHCTL") or "/bin/launchctl"
PLUTIL = os.environ.get("PAM_PLUTIL") or ("/usr/bin/plutil" if os.access("/usr/bin/plutil", os.X_OK) else "plutil")


def runtime_dir(user_home: Path, override: str = "") -> Path:
    """本机核的 runtime 目录：--runtime-dir / PAM_RUNTIME_DIR 优先，默认 <用户库>/Application Support/Familiar/runtime。"""
    value = (override or os.environ.get("PAM_RUNTIME_DIR") or "").strip()
    return Path(value).expanduser() if value else user_home / RUNTIME_SUBDIR


def bundled_group(runtime: Path) -> str:
    """这份 .app 是不是无 Group 版：读 package_core.sh 写的 Core/group（"0" 无团队功能 / "1" 有）。

    没有这个文件 = 老包或手工组的 Core，按有团队功能处理（返回空串，不写 PAM_GROUP，Core 自己默认 1）；
    写了别的内容说明包是坏的（build_app.sh / package_core.sh 只会写 0 或 1），直接报错，不猜。
    """
    path = runtime / GROUP_FILE
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    if value not in ("0", "1"):
        raise ValueError(f"{path} 的内容不认识（{value!r}）：只可能是 0（无团队版）或 1，这份包是坏的")
    return value


def service_plist(runtime: Path, data_home: Path, command: str = "", locale: str = "zh", label: str = SOLO_LABEL, port: int = SOLO_PORT,
                  rdir: Path | None = None) -> dict:
    args = shlex.split(command) if command.strip() else ["/bin/bash", str(runtime / "run-core")]
    if not args or not Path(args[0]).is_absolute():
        raise ValueError("localCommand 的可执行文件必须是绝对路径")
    env = {
        "PAM_HOME": str(data_home), "PAM_NODE_ID": SOLO_NODE, "PAM_LOCALE": locale,
        "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
        "PAM_STANDALONE": "1", "PAM_PORT": str(port), "PAM_CORE_LABEL": label,
        # run-core 据此知道自己是 launchd 拉起来的：配置错误时 exit 0（不再让 launchd 一轮轮重试），见 run_core.sh
        UNDER_LAUNCHD_ENV: "1",
    }
    # runtime 目录（D4）：跟机器走，写进 plist 钉住，run-core.sh 照它放 Python / 依赖环境 / deps-status.json
    if rdir is not None:
        env["PAM_RUNTIME_DIR"] = str(rdir)
    # 无 Group 版（D6）：Core 启动时读它决定装不装团队那五个模块
    group = bundled_group(runtime)
    if group:
        env[GROUP_ENV] = group
    return {
        "Label": label,
        "PAMManagedBy": MANAGER,
        "ProgramArguments": args,
        "WorkingDirectory": str(runtime),
        "EnvironmentVariables": env,
        "RunAtLoad": True,
        # 只有「失败退出」才重启（KeepAlive 的字典形式）：run-core 判定是明显配置错误时 exit 0，launchd 就当这一轮结束。
        # 以前是 KeepAlive=true：配上一条指向死路径 / 死配置的登记，launchd 每 ThrottleInterval 重试一次、永不停止
        # （用户机上 runs=2276，看起来像「Familiar 反复要钥匙串」，其实是系统每 10 s 重起一个起不来的任务）。
        "KeepAlive": {"SuccessfulExit": False},
        # 真连续失败也不许 10 s 一次：throttle 到 60 s
        "ThrottleInterval": THROTTLE_INTERVAL_S,
        "ProcessType": "Standard",
        # 停服务时给 Core 留够收尾时间（自己 15 s 强退，shutdown.LIMIT_S）：收掉后台命令的进程组、记下做到哪，下次启动接着做
        "ExitTimeOut": 20,
        "StandardOutPath": str(data_home / "pam-core.log"),
        "StandardErrorPath": str(data_home / "pam-core.log"),
    }


def owned_service(plist: dict, data_home: Path, label: str = SOLO_LABEL) -> bool:
    """这份 plist 是不是「同一个本机核服务」—— 改写之前必须认得改名前的旧包写的那份。

    判据只有三个：Label、PAM_NODE_ID、PAM_HOME（路径按 expanduser/resolve 比，容忍 ~、尾斜杠、符号链接）。
    为什么不再要求 PAMManagedBy == MANAGER：双包共存时 launchd 只有一个 plist，谁最后装就指着谁；
    改名前的旧包写的是旧品牌的 PAMManagedBy 值和旧 .app 里的 run-core 路径，两者其实是同一个服务（同 bundle id、
    同 ~/.pam-solo）。以前这里把旧包那份当成「别人的」拒绝接管，于是两份包的 installer 谁也改不动 plist，
    launchd 永远指着先装的那份 .app，配上 renew 的无脑 kill → 2026-12-08 的双包重启风暴。
    不认识的（label / 节点 / 数据目录任一不同）一律不认：不能停别人的服务。
    """
    env = _env(plist)
    if plist.get("Label") != label:
        return False
    if env.get("PAM_NODE_ID") != SOLO_NODE:
        return False
    return _same_data_home(env.get("PAM_HOME"), data_home)


def _same_data_home(value: object, data_home: Path) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        return Path(os.path.expanduser(value)).resolve() == data_home.expanduser().resolve()
    except (OSError, RuntimeError):
        return False


def read_plist(path: Path) -> dict | None:
    return plistlib.loads(path.read_bytes()) if path.exists() else None


def read_plist_lenient(path: Path) -> tuple[dict | None, bool]:
    """读 plist：返回（内容, 是不是读不出来）。

    读不出来 = 文件在、但解析不了（旧版非原子写留下的半个文件，或者被手工改坏），或者顶层 / 嵌套字段类型不对
    （EnvironmentVariables 不是字典、ProgramArguments 不是字符串数组）。这类 plist 一样不能当事实用：
    挡在我们自己的 label 上就挪到一边再重写，是别人的就跳过——别人的一个脏字段不该让本机安装整体失败。
    """
    if not path.exists():
        return None, False
    try:
        obj = plistlib.loads(path.read_bytes())
    except Exception:
        return None, True
    if not isinstance(obj, dict):
        return None, True
    if "EnvironmentVariables" in obj and not isinstance(obj["EnvironmentVariables"], dict):
        return None, True
    args = obj.get("ProgramArguments")
    if args is not None and not (isinstance(args, list) and all(isinstance(a, str) for a in args)):
        return None, True
    return obj, False


def _env(plist: dict) -> dict:
    """EnvironmentVariables 只在确实是字典时才当字典用（别人的 plist 里它可能是字符串 / 数组）"""
    env = plist.get("EnvironmentVariables")
    return env if isinstance(env, dict) else {}


def startup_args(plist: dict) -> list[str]:
    """launchd 真会去执行的绝对路径：ProgramArguments[0]，加上 run-core / 脚本类参数。

    数据文件、日志、输出文件这类参数一律不算（P1 复审）：别的正常服务只要有个还没创建的输出文件参数，
    就不能因此被判成「程序失效」而关掉。
    """
    args = plist.get("ProgramArguments")
    if not isinstance(args, list):
        return []
    out: list[str] = []
    for i, a in enumerate(args):
        if not isinstance(a, str) or not a.startswith("/"):
            continue
        name = Path(a).name
        if i == 0 or name == "run-core" or name.endswith((".sh", ".py", ".command")):
            out.append(a)
    return out


def dead_paths(plist: dict) -> list[str]:
    """这份 plist 里 launchd 真会用、但现在已不存在的路径（App 被拖进废纸篓之后 run-core 就没了）。

    只看启动可执行 / 启动脚本（startup_args）与 WorkingDirectory。任何一个没了，KeepAlive 会一直重试一直失败，
    用户看不到任何提示，重装时 launchd 还指着废纸篓里的那份。
    """
    out = [a for a in startup_args(plist) if not Path(a).exists()]
    wd = plist.get("WorkingDirectory")
    if isinstance(wd, str) and wd.startswith("/") and not Path(wd).is_dir():
        out.append(wd)
    return out


def runtime_ready(runtime: Path) -> list[str]:
    """生成 plist 之前必须真的存在的路径：WorkingDirectory（就是 runtime 目录）与 ProgramArguments 里的 run-core。

    为什么要在写之前查（FIX-MAC-AGENT）：plist 一旦写下去，launchd 在 **spawn 阶段** 就先 chdir 到 WorkingDirectory，
    目录不在直接 EX_CONFIG(78) —— run-core 一行都跑不到，脚本里再多的判断都无效；而 KeepAlive 会一轮轮重试。
    用户机上的现场就是「.app 换了位置、plist 还指着旧路径」：10 s 一次、runs=2276。
    返回缺什么（空列表 = 都齐了）。
    """
    missing: list[str] = []
    if not runtime.is_dir():
        missing.append(str(runtime))
    if not (runtime / "run-core").is_file():
        missing.append(str(runtime / "run-core"))
    return missing


def wait_unloaded(print_rc, *, limit_s: float = BOOTOUT_WAIT_S, step_s: float = BOOTOUT_POLL_S, sleep=time.sleep) -> bool:
    """等 `launchctl print gui/<uid>/<label>` 真的答「没有这个服务」（P6）。

    参数 print_rc 是「跑一次 print，返回退出码」的可调用对象（测试换成脚本化的返回值 / 计数器）。
    返回 True = 已经卸载干净（可以 bootstrap 了）；False = 等满 limit_s 还没摘掉。
    """
    deadline = time.monotonic() + limit_s
    while True:
        if print_rc() != 0:      # 域里查不到这个 label：卸载完成
            return True
        if time.monotonic() >= deadline:
            return False
        sleep(step_s)


def bootstrap_with_retry(run, domain: str, target: Path, *,
                         backoff: tuple[float, ...] = BOOTSTRAP_BACKOFF_S, sleep=time.sleep) -> tuple[bool, str]:
    """`launchctl bootstrap`，对瞬态退出码（5 / 37）退避重试（P6）。

    run(*args) -> (退出码, stderr)。返回（成功?, 最后一次的错误文本）。
    非瞬态退出码立刻返回失败（例如 121 = plist 有问题，重试一万次也没用）。
    """
    last = ""
    for delay in (*backoff, None):
        rc, err = run("bootstrap", domain, str(target))
        if rc == 0:
            return True, ""
        last = err or f"退出码 {rc}"
        if rc not in TRANSIENT_EXIT_CODES:
            return False, last
        if delay is not None:
            sleep(delay)
    return False, last


def drop_dead_agent(target: Path, data_home: Path, label: str = SOLO_LABEL) -> bool:
    """把「指向已经不存在路径」的自家登记拔掉：先 bootout，再把文件挪成 .dead-<时间戳>（不删，留证据、能回滚）。

    什么时候用：这一版 .app 里根本没有 run-core（拿错了包 / 包缺件），或者调用方发现 plist 指向的路径已经不在。
    不能留着它：launchd 的 spawn 阶段会一直失败、按 ThrottleInterval 反复重试，而 run-core 跑不到、壳里也看不出原因。
    只动「label 是我们的 + 数据目录是我们的」那一份；别人的、认不准的、指向还活着的路径的，一条都不碰。
    """
    previous, unreadable = read_plist_lenient(target)
    if previous is None or unreadable:
        return False
    if not owned_service(previous, data_home, label):
        return False
    if not dead_paths(previous):
        return False  # 指向还活着的位置：可能是另一份装在正常跑，不抢
    subprocess.run([LAUNCHCTL, "bootout", f"gui/{os.getuid()}/{label}"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # P6：bootout 是异步的。这里等它真从域里消失，调用方随后的 bootstrap 才不会撞上 5 / 37
    wait_unloaded(lambda: subprocess.run([LAUNCHCTL, "print", f"gui/{os.getuid()}/{label}"],
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode)
    try:
        target.replace(target.with_name(f"{target.name}.dead-{int(time.time())}"))
    except OSError:
        try:
            target.unlink()
        except OSError:
            return False
    return True


def family_signals(plist: dict) -> int:
    """这份 plist 有几成像「Familiar 旧版本机核」（P1 复审：只处理能确认是自家旧版核的服务，拿不准一律不碰）。

    三个信号：① label 在 Familiar 家族前缀里；② PAM_NODE_ID 是本机核节点（mac-solo / 旧 mac-local）；
    ③ 启动程序里有 Familiar 的 run-core 脚本。至少命中两个才算自家人。
    """
    n = 0
    label = plist.get("Label")
    if isinstance(label, str) and any(label.startswith(p) for p in FAMILY_LABEL_PREFIXES):
        n += 1
    if str(_env(plist).get("PAM_NODE_ID") or "") in (SOLO_NODE, *LEGACY_NODES):
        n += 1
    if any(Path(a).name == "run-core" for a in startup_args(plist)):
        n += 1
    return n


def sibling_zombies(user_home: Path, data_home: Path, label: str) -> tuple[list[tuple[Path, dict]], list[dict]]:
    """同一份数据目录上、属于 Familiar 旧版本机核的死服务（重装后不许留两个互抢的 LaunchAgent）。

    要同时满足才收（P1 复审：宁可留僵尸，不许关别人的服务）：
      1. PAM_HOME 就是我们的数据目录（同一个本机核的数据）；
      2. 身份能确认：family_signals ≥ 2（label 家族 / 本机核节点名 / run-core 启动脚本，三点至少两点）；
      3. 启动可执行 / 启动脚本或 WorkingDirectory 已经不存在（dead_paths；数据文件参数不算）。
    拿不准的一律不碰，跳过原因进 plan 的 zombie_skipped，便于排查。
    返回（要清理的 [(路径, plist)], 跳过原因 [{path,label,reason}]）。
    """
    out: list[tuple[Path, dict]] = []
    skipped: list[dict] = []
    launches = user_home / "Library/LaunchAgents"
    if not launches.is_dir():
        return out, skipped
    for p in sorted(launches.glob("*.plist")):
        if p.name == f"{label}.plist":
            continue
        try:  # 别人的 plist 里怎么歪都不该让本机安装失败：单个文件出问题只跳过它
            plist, _ = read_plist_lenient(p)
            if not plist:
                skipped.append({"path": str(p), "label": "", "reason": "plist 读不出来"})
                continue
            other = plist.get("Label")
            if not isinstance(other, str) or not other or other == label:
                continue
            if not _same_data_home(_env(plist).get("PAM_HOME"), data_home):
                continue
            signals = family_signals(plist)
            if signals < 2:
                skipped.append({"path": str(p), "label": other,
                                "reason": f"不像 Familiar 旧版核（家族特征 {signals}/3）"})
                continue
            dead = dead_paths(plist)
            if not dead:
                skipped.append({"path": str(p), "label": other, "reason": "启动程序还在（不是僵尸）"})
                continue
            out.append((p, plist))
        except Exception as e:
            skipped.append({"path": str(p), "label": "", "reason": f"解析出错：{type(e).__name__}"})
            continue
    return out, skipped


def write_plist_atomic(target: Path, plist: dict) -> None:
    """原子写 plist：同目录临时文件 → fsync → plutil -lint 校验 → rename。

    launchd 随时可能读这个文件（App 回前台就会 renew 一次），直接 write_bytes 有半个 plist 的窗口；
    rename 是原子的，所以只有「校验通过的完整 plist」才会出现在目标路径上。校验不过就抛错、原件不动。
    写之前还查一遍「这份 plist 里的路径真的在吗」（FIX-MAC-AGENT）：这是唯一写本机核 plist 的地方，
    在这里拦住，任何调用方都不可能留下一份让 launchd 每 ThrottleInterval 重试一次的死登记。
    """
    dead = dead_paths(plist)
    if dead:
        raise ValueError(f"拒绝写指向不存在路径的 plist（launchd 会每 {THROTTLE_INTERVAL_S} 秒重试一次、永不停止）："
                         + "、".join(dead))
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.parent / f".{target.name}.{os.getpid()}.tmp"
    try:
        with open(temporary, "wb") as f:
            f.write(plistlib.dumps(plist, sort_keys=False))
            f.flush()
            os.fsync(f.fileno())
        os.chmod(temporary, 0o644)
        # encoding 写死 UTF-8：plutil 的输出不跟系统默认走，Windows/LANG=C 上默认编码不是 UTF-8 时会把诊断文案读成乱码
        check = subprocess.run([PLUTIL, "-lint", str(temporary)], capture_output=True, text=True, encoding="utf-8")
        if check.returncode:
            detail = (check.stderr or check.stdout or "").strip()
            raise ValueError(f"plist 校验没过（{PLUTIL} -lint）：{detail or check.returncode}")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def install(runtime: Path, data_home: Path, user_home: Path, command: str = "", locale: str = "zh", apply: bool = False,
            *, standalone: bool = False, label: str = SOLO_LABEL, port: int = SOLO_PORT, rdir: Path | None = None) -> dict:
    if not standalone:
        raise ValueError("HA 本地核（mac-local）已移除：Core 不再做主备；在这台 Mac 上运行请用 --standalone / PAM_STANDALONE=1")
    runtime, data_home, user_home = runtime.resolve(), data_home.resolve(), user_home.resolve()
    if data_home == (user_home / ".pam").resolve():
        raise ValueError("PAM_HOME 不能使用旧 ~/.pam")
    target = user_home / f"Library/LaunchAgents/{label}.plist"
    # 写 plist 之前先确认这一版真的能跑（FIX-MAC-AGENT）：ProgramArguments 的 run-core 与 WorkingDirectory 不在就不写。
    # 顺手把「指向死路径」的自家旧登记拔掉——留着它，launchd 每 ThrottleInterval 重试一次、run-core 一行都跑不到。
    # dry run（不带 --apply）不动盘、不报错，只在 plan 里写清缺什么（诊断 / 测试还要能看计划）。
    missing = runtime_ready(runtime)
    if missing and apply:
        dropped = drop_dead_agent(target, data_home, label)
        raise ValueError("这一版 App 跑不了本机核，不写 plist（launchd 会在 spawn 阶段反复失败）：缺少 "
                         + "、".join(missing)
                         + ("；已 bootout 并挪走指向死路径的旧登录项" if dropped else ""))
    # runtime 目录（D4）：跟机器走，不跟数据目录走；installer 是唯一算它的地方，plist 与 run-core.sh 都用这个值
    rdir = (rdir or runtime_dir(user_home)).resolve()
    plist = service_plist(runtime, data_home, command, locale, label, port, rdir)
    previous, unreadable = read_plist_lenient(target)
    # 装之前先判「这份旧登记还起得来吗」：起不来就得重写（D8）。判据都在上面三个函数里
    stale: str | None = None
    if unreadable:
        stale = f"{target} 读不出来（旧版本非原子写留下的半个文件，或手工改坏）"
    elif previous is not None:
        # 改名前的旧包那份也算自己的：同 label + 同节点 + 同 PAM_HOME，见 owned_service()
        if not owned_service(previous, data_home, label):
            raise ValueError(f"{target} 不是本 App 的 {SOLO_NODE} 服务，拒绝覆盖")
        dead = dead_paths(previous)
        if dead:
            stale = "launchd 还指着已经不存在的位置：" + "、".join(dead)
    rewritten = previous != plist or stale is not None
    zombies, zombie_skipped = sibling_zombies(user_home, data_home, label)
    plan = {"label": label, "port": port, "plist": str(target), "data_home": str(data_home), "standalone": True,
            "runtime_dir": str(rdir), "group": plist["EnvironmentVariables"].get(GROUP_ENV, ""),
            "legacy_data_preserved": str(user_home / ".pam"), "program_arguments": plist["ProgramArguments"],
            "previous_program_arguments": (previous or {}).get("ProgramArguments") or [],
            "plist_rewritten": rewritten, "apply": apply,
            "stale_plist": stale, "unreadable_plist": unreadable,
            "runtime_missing": missing,
            "zombie_agents": [str(p) for p, _ in zombies], "zombie_skipped": zombie_skipped}
    if not apply:
        return plan
    if not os.access(plist["ProgramArguments"][0], os.X_OK):
        raise ValueError("本地核启动命令不可执行")
    domain = f"gui/{os.getuid()}"

    def launchctl_rc(*args: str) -> tuple[int, str]:
        r = subprocess.run([LAUNCHCTL, *args], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        return r.returncode, (r.stderr or b"").decode("utf-8", "replace").strip()

    def launchctl(*args: str, check: bool = False) -> bool:
        rc, err = launchctl_rc(*args)
        if check and rc:
            raise RuntimeError(f"launchctl {args[0]} 失败（{rc}）：{err or '无输出'}，日志：{data_home / 'pam-core.log'}")
        return rc == 0

    def stop(service_label: str, *, strict: bool) -> bool:
        """bootout 并**等它真的从 launchd 域里消失**再往下走（P6）。

        launchctl bootout 是异步的：返回 0 只代表请求受理，服务这会儿可能还在退出；立刻 bootstrap
        同一个 label 就会撞 5（Input/output error）/ 37（Operation already in progress），
        用户看到「装不上，重试也没用」，实际再等半秒就好（实测 17 ms 就撞上了）。
        返回 True = 域里已经查不到这个 label。
        """
        rc, err = launchctl_rc("bootout", f"{domain}/{service_label}")
        if rc and rc not in TRANSIENT_EXIT_CODES:
            if strict:
                raise RuntimeError(f"launchctl bootout {service_label} 失败（{rc}）：{err or '无输出'}，"
                                   f"日志：{data_home / 'pam-core.log'}")
            return False
        if rc:
            print(f"提示：launchctl bootout {service_label} 回了瞬态退出码 {rc}（{err or '无输出'}），"
                  f"等 launchd 自己收敛", file=sys.stderr)
        gone = wait_unloaded(lambda: launchctl_rc("print", f"{domain}/{service_label}")[0])
        if not gone:
            print(f"提示：{service_label} 在 {BOOTOUT_WAIT_S:.0f} s 内没有从 launchd 域里消失，仍继续 bootstrap"
                  f"（带退避重试，失败时下面会报真原因）", file=sys.stderr)
        return gone

    loaded = launchctl("print", f"{domain}/{label}")
    booted: list[str] = []
    if loaded and previous is None and not unreadable:
        # 僵尸服务：launchd 里登记着本 App 变体自己的这个 label，plist 文件却已经不在了（App 拖进废纸篓后清过
        # LaunchAgents，或者旧版卸载只删文件没注销）。label 是变体专属的，不可能是别人的服务，所以放心 bootout：
        # 以前这里直接报「拒绝停止其他服务」，用户从此装不上，只有注销重登才解开。
        stop(label, strict=True)
        loaded = False
        booted.append(label)
    # 同一份数据目录上的死服务：先注销，再把文件挪到一边（不删，留证据、能回滚），装完只剩一份 LaunchAgent
    for p, zpl in zombies:
        zlabel = str(zpl.get("Label") or "")
        if zlabel and launchctl("print", f"{domain}/{zlabel}"):
            stop(zlabel, strict=False)
        aside = p.with_name(f"{p.name}.zombie-{int(time.time())}")
        try:
            p.replace(aside)
            booted.append(zlabel or p.name)
        except OSError:
            pass  # 挪不动就算了：注销已经做了，别为一个残留文件把整次安装停掉
    data_home.mkdir(parents=True, exist_ok=True, mode=0o700)
    # runtime 目录（D4）：launchd 起的第一个进程是 bash（run-core.sh），目录先建好、权限在安装时就对
    rdir.mkdir(parents=True, exist_ok=True, mode=0o700)
    subprocess.run(["/bin/bash", str(runtime / "run-core"), "--prepare"], env={**os.environ, **plist["EnvironmentVariables"]}, check=True)
    if rewritten:
        if loaded:
            stop(label, strict=True)
            loaded = False
            booted.append(label)
        if unreadable:
            target.replace(target.with_name(f"{target.name}.broken-{int(time.time())}"))
        write_plist_atomic(target, plist)
    if not loaded:
        ok, why = bootstrap_with_retry(launchctl_rc, domain, target)
        if not ok:
            raise RuntimeError(f"launchctl bootstrap 失败：{why}"
                               f"（瞬态退出码 {TRANSIENT_EXIT_CODES} 已按 {BOOTSTRAP_BACKOFF_S} 退避重试过），"
                               f"日志：{data_home / 'pam-core.log'}")
    plan["booted_out"] = booted
    return plan


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runtime", required=True, type=Path)
    ap.add_argument("--standalone", action="store_true", default=os.environ.get("PAM_STANDALONE") == "1",
                    help="情况 D：独立本机核 mac-solo（~/.pam-solo、18820）；也可设 PAM_STANDALONE=1")
    ap.add_argument("--data-home", type=Path, default=None)
    ap.add_argument("--user-home", type=Path, default=Path.home())
    ap.add_argument("--command", default=os.environ.get("PAM_LOCAL_COMMAND", ""))
    ap.add_argument("--locale", choices=["zh", "en"], default=os.environ.get("PAM_LOCALE", "zh"))
    ap.add_argument("--label", default=os.environ.get("PAM_CORE_LABEL") or SOLO_LABEL)
    ap.add_argument("--port", type=int, default=int(os.environ.get("PAM_PORT") or SOLO_PORT))
    ap.add_argument("--runtime-dir", type=Path, default=None,
                    help=f"本机核的 Python / 依赖环境放哪（默认 ~/{RUNTIME_SUBDIR}；也可设 PAM_RUNTIME_DIR）")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    if a.data_home is None:
        a.data_home = Path(os.environ.get("PAM_LOCAL_HOME") or os.environ.get("PAM_HOME") or Path.home() / SOLO_DATA_DIR)
    try:
        print(json.dumps(install(a.runtime, a.data_home, a.user_home, a.command, a.locale, a.apply, standalone=a.standalone, label=a.label,
                                 port=a.port, rdir=a.runtime_dir),
                         ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as e:
        print(f"停止：{e}", file=sys.stderr)
        return 2
    except Exception as e:  # 兜底：别人的脏 plist / 平台差异也不许把安装中途崩在栈上
        print(f"停止：{type(e).__name__}: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
