# Core 在 Windows 上运行（本机核 win-solo）

Windows 客户端的「在这台电脑上运行」在用户电脑上起一个 Core（`windows/src/local-core.ts`：`uv run … pam serve --host 127.0.0.1 --port 18820`，数据目录 `%USERPROFILE%\.pam-solo`）。CI 全在 Mac 上，Windows 才有的错只在真机上暴露，0.3.9.37–0.3.9.46 就因此一启动就崩（见下「事故」）。这份文档定三件事：分平台的写法放在哪、怎么防回归、怎么在 Windows 上验。

## 一处分平台：`core/src/pam/base/oscompat.py`

Core 里只有 POSIX 才有、或在 Windows 上行为不同的系统调用都走 `oscompat`，别的模块不直接写 `if windows`。Mac / Linux 上每个函数和原来的直接调用行为一样。

| 用途 | 用 | 不要直接用 | Windows 上的做法 |
|---|---|---|---|
| 原子写 | `write_atomic(path, str/bytes, suffix, mode)` | 先写再用只读句柄 `fsync` | 同一个可写句柄 write → flush → fsync，再 `replace`；str 按 UTF-8 写字节，不做换行转换 |
| 改名 / 删除 | `replace`、`remove` | — | 目标被别的进程（杀毒、索引、正在读的命令行）占着时短暂重试（`BUSY_WAIT_S`） |
| 权限位 | `chmod` | `os.chmod` 设没有写位的模式 | 不动：Windows 只有只读位，用户目录 ACL 本来只给本人，设只读只会让之后替换 / 删除失败 |
| 文件锁 | `lock_nb`、`unlock` | `fcntl` | `msvcrt.locking` 锁第 0 字节；进程退出（含被硬杀）系统释放 |
| 文件名 | `safe_filename` | — | 换掉 `<>:"/\|?*` 和控制字符、去掉结尾点和空格、避开 CON / NUL / COM1 等保留名 |
| 用户标识 | `user_key` | `os.getuid` | 用户名 |
| 起子进程 | `detach_kwargs`、`no_window_kwargs`、`low_priority_kwargs` | `start_new_session`、`preexec_fn` | 新进程组 + 不弹控制台窗口；降优先级用 `BELOW_NORMAL_PRIORITY_CLASS` |
| 进程在不在 | `pid_alive` | `os.kill(pid, 0)` | 查进程退出码（Windows 上 `os.kill(pid, 0)` 会直接结束那个进程） |
| 结束进程 | `kill`、`kill_tree`、`descendants`、`group_leader` | `os.killpg`、`os.getpgid`、`signal.SIGKILL` | 作业对象：Core 启动时 `core_job_init()` 建总作业（`KILL_ON_JOB_CLOSE`），Core 退出 / 被强杀时系统结束全部后代；每个任务 `task_job(pid)` 放进子作业（嵌套），强杀时 `TerminateJobObject`。没有作业（初始化失败、礼貌停）回退 `taskkill /T [/F]`，后代用 Toolhelp 快照 |
| 比 Core 活得久的进程 | `detach_kwargs(outlive=True)` | 无差别（本来就是新会话） | 带 `CREATE_BREAKAWAY_FROM_JOB` 不进总作业：本机引擎安装器及引擎、自更新安装器、接班的 Core、卸载清理 |
| 停止信号 | `on_stop_signal(loop, cb)` | `loop.add_signal_handler` | `signal.signal` 接 SIGINT / SIGBREAK / SIGTERM，再 `call_soon_threadsafe` 回事件循环 |
| POSIX 专有信号 | `on_posix_signal(loop, "SIGUSR1", cb)` | `signal.SIGUSR1` | 没有这个信号，什么都不做（部署排空只在服务器上用） |
| 标准输出编码 | `utf8_stdio()`（`pam` 命令一启动就调） | — | 重定向到文件时默认是本地代码页（GBK），改成 UTF-8 |

文本编码：Windows 上 `open()` / `read_text()` / `write_text()` 不写编码时用本地代码页（GBK），读自带的 UTF-8 文件会崩、写出的中文乱码。根治办法是**所有文本读写显式写 `encoding="utf-8"`**（二进制不动；文本模式的 `subprocess` 读输出写 `encoding="utf-8", errors="replace"`），不靠“必须带 `-X utf8` 启动”：console script `pam`、`python -m pam.cli` 不带 `-X utf8` 也能起（办公网测试机 联调发现过：不带时 `modules/__init__.py` 按 GBK 读 toml 启动即崩，曾用“入口重起自己”的补丁挡住，N19 删掉）。守卫两道：`ruff.toml` 开 `PLW1514`（preview，只开这一条）；`ci/ratchet_misc.py` 的 `unspecified_encoding_calls` 项按 ast 数（含 ruff 认不出的无标注变量、`Path.open`、`NamedTemporaryFile`、`fdopen`、subprocess `text=True`），基线 0，测试文件、`third_party` / `vendor` / `tmp` / `.kiro`、`core/catalog/`（灵感目录，内容寻址发布物，改脚本要连带重生成 seed 和证据文件）不查。标准输入 / 输出 / 错误仍由 `utf8_stdio()` 统一成 UTF-8；`windows/src/local-core.ts` 起的 Python 命令仍带 `-X utf8`（无害，再保一层）；`-I` 起的 Python 子进程会忽略 `PYTHONUTF8`，所以工作流子进程 / sqlite_child / xclip 的命令行自己带 `-X utf8`。

时区：Windows 没有系统时区库，`zoneinfo` 只能从 `tzdata` 包读——`core/pyproject.toml` 里 `tzdata` 只在 `sys_platform == 'win32'` 时装。`schedule.validate` 只查写法、用 `timezone.utc`，不依赖时区库。

## 防回归

- `core/tests/test_oscompat.py`：`oscompat` 每个函数在 POSIX 上行为不变、Windows 分支用替身验证；「只读句柄 fsync 报 EBADF」在 Mac 上用文件状态标志模拟，原来的写法会挂。
- `core/tests/test_windows_compat_scan.py`：静态扫描 `core/src`（AST，字符串里的脚本不算），除 `oscompat.py` 和按路径独立跑的 `core_env.py` 外出现下列用法就失败：`add_signal_handler`；`os.fork / setsid / setpgrp / getpgid / killpg / getuid / geteuid / getgid / nice / chown`；`import fcntl / resource / pwd / grp / termios / tty / pty`；`signal.SIGKILL / SIGHUP / SIGUSR1 / SIGUSR2 / SIGALRM / SIGCHLD / SIGQUIT / SIGPIPE`、`signal.alarm / setitimer`；`start_new_session=`、`preexec_fn=`；`os.kill(pid, 0)`。只在某个平台才走到的代码也照样走 `oscompat`。编码、改名重试、权限位不扫（见上）。
- 依赖：`test_oscompat.py` 查 `tzdata` 在 pyproject 和 `uv.lock` 里都有、且只在 Windows 上装。

## 在 Windows 上验：`core/scripts/win_smoke.py`

照客户端的做法：全新临时数据目录 → `pam.conf.deploy_config win-solo` → `pam serve` 只听 127.0.0.1 → 等 `/v1/health` → 免口令登录 → WS `hello` → `chat.stream` 发一句（没配模型时回合以「没有 provider」结束，也算走到了调模型）→ 正常停止（CTRL_BREAK）→ 再启动 → 像客户端那样 `taskkill /T /F` → 再启动 → 停止；任一轮日志里有 `Traceback` 就失败。不下载 Chromium，不连任何外部 Core。用法见脚本开头和 `ci/README.md`「Windows 冒烟」。

## Windows 上的停止

客户端现在用 `taskkill /T /F` 停本机核（强制结束），Core 的正常关停（标记「刚才重启了」、等调度器收工）走不到；数据安全靠原子写、SQLite WAL、数据目录锁随进程释放和启动恢复，强制结束后再起不丢数据（冒烟脚本第二轮验的就是这条）。Core 自己能接 Ctrl+C / Ctrl+Break（`on_stop_signal`）。要让客户端也走正常关停，壳那边需要先请 Core 自己退（例如经本机回环口令调一个停止接口），这是壳的改动，不在本文范围。

## 事故（0.3.9.37–0.3.9.46）

办公网测试机 实机（`verify-win-fresh-1630`）：本机核启动即崩，三处连着——① `workspace.write_atomic` 写完用只读句柄 `fsync`，Windows 报 EBADF（data-safe `87dbef581` 引入）；② 依赖里没有 `tzdata`，`ZoneInfo("UTC")` 找不到；③ `cmd_serve` 的 `loop.add_signal_handler` 在 Windows 上 `NotImplementedError`。另有一处：不设 `PYTHONUTF8` 时 `deploy_config` 写配置就 `UnicodeEncodeError`。修复后 办公网测试机 上按产品方式（`-X utf8 -I core_env.py ensure`、`-X utf8 -m pam.cli serve`，不设 `PYTHONUTF8`）`win_smoke.py` 三轮通过。

已知没做：Windows 上本机时区只认到固定偏移（`schedule._local_zone` 读 `TZ` / `/etc/localtime`，Windows 都没有，没有做 Windows 时区名到 IANA 的映射），有夏令时的地区换季后差一小时。
