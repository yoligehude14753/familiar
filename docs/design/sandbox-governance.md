# 沙箱 / 运行环境统一治理（Runtime 抽象）

状态：方案，未开工；本文只做只读调查和设计，不含产品代码改动。基线：`发布分支`（`5637d6e8c`，2026-11-15 21:36）。证据时间：2026-11-15 晚。

线上与机器：对 备用服务器 只做了只读 ssh（`ps` / `ls` / `ss` / `journalctl --user` / 只读打开 `pam.db` 数数，命令见附录 A），**没有启动任何容器或沙箱、没有改任何网络配置、没有在线上机器上写文件**；主服务器 没有连（`leases.yaml`「主服务器 不访问」）。文中不出现任何凭证值。

硬规则（贯穿全文）：**绝对不得创建、占用、改动 `<LAN_IP>/16` 相关的网桥 / 路由 / iptables / docker 网络。** 本文的所有方案都不创建网桥、不改宿主路由和防火墙；`172.21` 在统一的网络策略里被写成「永远拒绝去往」的段（它在 `<LAN_IP>/12` 里），不是「给谁分配」的段。

姊妹文档：`cloud-pc-sandbox.md`（本仓库未收录）（云电脑 / 切分沙箱方案，另一个会话在更新；本文把它当作 `guest_desktop` 这一种 profile 的需求方，不重复它的路线对比）。已定（11-15）：朋友的云电脑给**完整桌面**、完整上网但**不通分享者内网和 tailnet**、**停机保留 7 天再清**、名额按主机资源算。

---

## 0. 先给结论

1. **盘点出 38 个「隔离 / 沙箱 / 受限执行」机制，分 6 类**（第 1 节）：命令与进程类 12 个、浏览器类 12 个、手机 / 桌面操作类 2 个、租户 / 账号 / 分享类 5 个、测试与发版隔离类 4 个、内容隔离及其他 3 个。其中真正「有生命周期、占主机资源」的运行环境约 20 个，是统一治理的对象；内容隔离（CSP sandbox 等）不是运行环境，不并入。
2. **现状的核心问题不是某一个沙箱做得差，而是「各自起、各自收、各自限、各自记」**（第 2 节）：同类事情至少有 3 套并发上限、4 套租约 / 心跳、4 份私网段名单、2 份 macOS 沙箱规则、7 处测试临时 Core 的端口与清理代码；重启后的对账只有 exec 后台命令和手机任务做了，**云浏览器（Xvfb / x11vnc / websockify / Chromium）没有**。
3. **能不能统一：能，而且值得，但统一的是「生命周期与治理」，不是「隔离技术」**（第 3 节）：一个 `RuntimeManager`（登记表 + 租约心跳 + 回收对账 + 配额 + 指标 + 审计）加一组 profile 驱动。bwrap、`sandbox-exec`、netns、cgroup 这些底层继续各用各的；浏览器沙箱和命令沙箱底层不同是合理的。
4. **不要一步重构全部**（第 3.9 节）：先加登记表和对账，只读观察；再逐个 profile 迁移；每一步有开关、可回退，登记表只增不删别人的东西。
5. **需要用户拍板**：第 5 节 7 个问题（产品 / 体验 / 安全取舍，不含工期）。

---

## 1. 沙箱盘点（有证据）

行号基于基线 `5637d6e8c`；「推断」会标明。检索命令：`rg -il "bwrap|bubblewrap|sandbox|rlimit|systemd-run|cgroup|lease|PAM_HOME|vnc|xvfb|chromium.*--no-sandbox"`（本仓库命中 270+ 个文件，其中 novnc 第三方静态文件、Gradle 脚本、`site/` 文案等与本题无关，已剔除）。

### 1.1 总览图

```mermaid
flowchart TB
    subgraph CMD["命令与进程类（Core 起，主机用户）"]
        S1["S1 exec · Linux bwrap"]
        S2["S2 exec · macOS sandbox-exec"]
        S3["S3 Mac 节点 system.run（Swift）"]
        S4["S4 exec · Windows（无沙箱）"]
        S5["S5 rlimits · systemd-run scope / ulimit"]
        S6["S6 后台命令 procs（bg_procs）"]
        S7["S7 连接器代调 connector_proxy"]
        S8["S8 工作流脚本子进程 python -I"]
        S9["S9 子 agent / 工作流 worker 会话"]
        S10["S10 浏览器像素程序 act_program"]
        S11["S11 local_net 审批（lan_guard）"]
        S12["S12 凭证路径硬拒绝 credpaths"]
    end
    subgraph BRW["浏览器类（Core 起，Chromium 进程树）"]
        S13["S13 Xvfb+x11vnc+websockify+Chromium"]
        S14["S14 浏览器 bwrap --unshare-net + slirp4netns"]
        S15["S15 浏览器 systemd-run 限额壳"]
        S16["S16 Chromium 自带沙箱开关"]
        S17["S17 出口代理闸门 ProxyGate"]
        S18["S18 Mac/Win cast：新 headless + 请求拦截"]
        S19["S19 窗口租约 + 控制权租约 + reaper"]
        S20["S20 独立浏览器档案 profile"]
        S21["S21 VNC 查看 / 接管 vnc.html + 剪贴板"]
        S22["S22 computer.context / subscribe"]
        S23["S23 手机 WebView 浏览器 target=phone"]
        S24["S24 pam-browser-sandbox 未提交 WIP"]
    end
    subgraph DEV["手机 / 桌面操作类"]
        S25["S25 Android 后台屏 VirtualDisplay"]
        S26["S26 Mac 后台操作租约 OperateLease"]
    end
    subgraph TEN["租户 / 账号 / 分享类"]
        S27["S27 独立数据目录 PAM_HOME"]
        S28["S28 分享：朋友名额与档位"]
        S29["S29 docker 客座 Core 原型"]
        S30["S30 云电脑路线 A（设计）"]
        S31["S31 会话归属租约 hybrid"]
    end
    subgraph TST["测试与发版隔离"]
        S32["S32 pytest app 夹具 + 环境清洗"]
        S33["S33 e2e / 冒烟临时 Core（7 处）"]
        S34["S34 远端测试按分支目录 + flock"]
        S35["S35 CI runner"]
    end
    subgraph CON["内容隔离及其他"]
        S36["S36 HTML 产物 / 卡片 / 预览 CSP sandbox"]
        S37["S37 摄取 sqlite 只读子进程"]
        S38["S38 卸载助手（脱离 cgroup）"]
    end
```

### 1.2 命令与进程类（12）

| # | 机制 | 位置 | 用途 | 隔离手段 |
|---|---|---|---|---|
| S1 | exec · Linux bwrap | `core/src/pam/runtime/procs.py:171-196`（`bwrap_argv`） | 模型 / 用户的 `exec.run` 命令 | `bwrap --ro-bind / / --dev --proc --bind /tmp --unshare-pid --die-with-parent`（`:180`）；工作区可写；`~/.pam`、凭证目录、`~/.docker`、`~/.cloudflared` 用 tmpfs 盖住；docker.sock 换成 `/dev/null`。**没有 `--unshare-net`**（只隔离 pid） |
| S2 | exec · macOS `sandbox-exec` | `procs.py:131-139`（`darwin_profile`）、`:198-203` | Mac 本机核 / 混合模式 / HA 本地核的命令 | 读放开，写只放工作区和临时目录；凭证路径正则 + 被屏蔽文件夹读写都拒；`(allow network*)`（`:140`），无网络隔离 |
| S3 | Mac 节点 `system.run`（Swift） | `macos/Sources/PamMac/CredentialGuard.swift:77-81`、`NodeCommands.swift:256-260` | Core 经节点在用户 Mac 上跑命令 | 同一份凭证名单（`credpaths.py` ↔ `IngestDeny.swift`，`test_credpaths.py` 逐项比对）+ `sandbox-exec` + `ulimit`；**与 S2 是两份实现** |
| S4 | exec · Windows 本机核 | `procs.py:163`（`or WINDOWS` 直接 `shell_argv`）、`:249-252` | win-solo 本机核跑命令 | **无系统沙箱**，只靠 `run()` 前的凭证路径文本检查；`taskkill /T` 收进程树（`oscompat.py:279-283`） |
| S5 | 资源限额 rlimits | `core/src/pam/guard/rlimits.py:40-58`（`prefix` / `wrap`）、`:89`（`wrapper`）；`config.py:137-151` | exec 与浏览器的内存 / CPU / 进程数 | `systemd-run --user --scope -p MemoryMax / CPUQuota / TasksMax`；macOS 退化为 `ulimit -t/-f`；Windows 无；撞限额由 `REPORT` 读 `memory.events` 补标记（`:23-31`）。**用户级 cgroup 只委托 memory、pids 时 CPUQuota 不生效**（`rlimits.py:4-6` 自己写明） |
| S6 | 后台命令管理 | `procs.py:232-304`（`run`）、`:306`（`bg_full`）、`:575`（`shutdown`）、`:591`（`recover`）；表 `bg_procs`（`db.py`） | exec 超过前台时限转后台，结果回流到会话 | 独立进程组（`oscompat.detach_kwargs`，`start_new_session`）；`BG_MAX_S=1800`（`:34`）；`runs.bg_commands=8`（`runs.toml:74`）；pid + 起来时间对账（`reap`，`:114`） |
| S7 | 连接器代调 | `core/src/pam/mesh/connector_proxy.py`；`connectors.py:211-225`（`run_program`）；`procs.py:257-262` | 连接器凭据不进命令沙箱，由 Core 在沙箱外代调 | 回环代理 + 与 exec 同寿命的一次性 token；连接器程序在 Core 用户下按 argv 起（不经 shell）、`detach_kwargs`、有超时 |
| S8 | 工作流脚本子进程 | `core/src/pam/workflows/__init__.py:324`（`python -I child.py`）、`workflows/child.py:1-14,102-112` | 模型写的工作流脚本 | 独立 Python 子进程（`-I` 隔离模式）+ stdin/stdout JSON 协议；`max_runtime_s=3600`（`workflows.toml:8`）；**没有看到 bwrap / rlimits 包裹；`import` 语句被原样保留（`child.py:105-106`）**；结束用 `proc.kill()`（`:386`、`:681`），不是整组结束（推断：脚本若自己起子进程会成孤儿） |
| S9 | 子 agent / 工作流 worker 会话 | `core/src/pam/tools/subagent/subagents.py:1-9,95-150,293-334`；`runs.toml:70-73`；`subagent.toml` | 子任务、工作流里 `agent()` 的执行体 | **逻辑隔离**：独立会话 + 深度上限 2 + 个数上限（会话 5 / Core 12 / 工作流 4）+ `run_timeout_s=900` + 记忆只读块集；不占独立进程 |
| S10 | 浏览器像素程序 | `core/src/pam/browser/runtime.py:790-870`（`act_program`） | 过验证专家的像素程序 | 新开 `offline=True` 的 Playwright context + Worker，只收截图；`asyncio.timeout`（默认 20 s，上限 60 s） |
| S11 | exec 访问内网审批 | `core/src/pam/tasking/lan_guard.py:1-12`；`policies/safety.toml [local_net]` | exec / `system.run` 里 curl、wget、nc 访问内网 / 本机时先出卡问 | **策略层，不是技术隔离**：读过外来内容的回合才触发；判内网与读网页同一份（`browser/egress_relay.target_allowed`） |
| S12 | 凭证路径硬拒绝 | `core/src/pam/guard/credpaths.py:1-12,19,144-176` | 摄取、读文件、跑命令共用的凭证名单 | `sandbox_deny` 给 bwrap / sandbox-exec 用；`blocked_folders`（用户屏蔽）；`app_extra`（本 Core 自己的 token 文件） |

### 1.3 浏览器类（12）

| # | 机制 | 位置 | 用途 | 隔离手段 |
|---|---|---|---|---|
| S13 | 云浏览器运行时（Linux） | `browser/runtime.py:283-337`（`Display`）、`:370-420`（`start`）、`:194-200`（`_alloc_slot`）；`PAM_BROWSER_DISPLAY_BASE=90` / `VNC_BASE=5990` / `WS_BASE=6990`（`:37-39`） | 每个浏览器任务一个 Chromium + 虚拟屏 + VNC | 每窗口一套 `Xvfb :90+N` + `x11vnc`（`-localhost`、口令、默认 `-viewonly`，`:306-308`）+ `websockify 127.0.0.1`；槽位上限 64；`_live` 集合记进程（`:50`） |
| S14 | 浏览器网络隔离 | `runtime.py:213-280`（`_BWRAP_INNER`、`_bwrap_exec`） | Chromium 只出公网、不通内网 | `bwrap --unshare-user --unshare-net` + 外挂 `slirp4netns --disable-host-loopback` + 沙箱里 `ip route add prohibit` 私网段（`PRIVATE_NETS`，`:35`）+ `setpriv` 清能力；缺 bwrap / slirp4netns 直接报错不降级 |
| S15 | 浏览器资源限额壳 | `runtime.py:389-392`；`rlimits.py:89-100`；`config.py:137-140`（`[browser]` 2G / 200% / 200） | Chromium 整棵进程树限额 | 写一个 `exec systemd-run … <real> "$@"` 脚本当 Playwright 的 `executable_path`（Xvfb / x11vnc / websockify **不在这个 scope 里**，`:293-313` 直接 `create_subprocess_exec`） |
| S16 | Chromium 自带沙箱 | `runtime.py:39,398`（`PAM_BROWSER_SANDBOX`） | Playwright 默认会加 `--no-sandbox`，这里默认打开 Chromium 自己的沙箱 | 环境变量 `=0` 关；与 S14 的 bwrap 叠加 |
| S17 | 出口代理闸门 | `browser/egress_relay.py:1-12,121`（`ProxyGate`）、`:245`（`netns_forward`）；`runtime.py:447`（`_start_gate`） | `[browser] via_egress=true` 时浏览器经宿主侧 SOCKS5 闸门出去，闸门逐个 CONNECT 查目标 | unix socket 穿过 netns；IP 字面量须公网、域名不能解析到内网；分裂 DNS 挡不住（文件头自述） |
| S18 | Mac / Windows 浏览器（cast） | `runtime.py:1-5,34,428-446`（`LAN_GUARD`、`_lan_guard`）；`browser/screencast.py`；`browser/cast_http.py:82` | 本机核浏览器：新 headless + CDP 画面流 + 接管 | **没有 netns**：Playwright `context.route("**/*")` 拦每个请求，本机 / 内网 / 云元数据地址一律拒（`service_workers="block"` 防绕过，`:407`）；无 cgroup 限额（`rlimits` 在 macOS 只有 `ulimit`，且 Chromium 壳只在有 `systemd-run` 时生成，`rlimits.py:89-95`） |
| S19 | 浏览器租约与回收 | `browser/lease.py:12-13,146-157`（两层租约）；`browser/manager.py:1422-1439`（`_reap_loop` / `reap_once`，`REAP_S=5`）、`:1441-1478`（`shutdown`）、`:948-985`（`restore_after_restart`） | 窗口租约（空闲 2 小时回收）+ 控制权租约（不心跳 120 s 交回 agent） | **纯内存**状态机（`lease.py` 文件头自述「纯逻辑、注入时钟」）；重启后只改库里状态为 stopped，**不杀进程**（`browser_windows` 表没有 pid，`db.py:190-194`）；`idle_expired` 排除 running / starting / queued（`lease.py:153`） |
| S20 | 独立浏览器档案 | `browser/manager.py:170-221`；`browser/profile_state.py`；`procs.py:40-41,88-95`（Playwright 临时 profile 清理） | 同一网站多账号 / 登录态隔离 | `profiles/<name>.json` 是 storage_state；`browser.profiles_max=20`（`tools.toml`）；`/tmp/playwright_chromiumdev_profile-*` 只留最新 10 个 |
| S21 | VNC 查看 / 接管 | `browser/vnc.html`（noVNC 1.7.0 页）、`browser/http.py:1-12,84-103`（鉴权后转发 websockify）、`browser/xclip.py:31`（剪贴板助手进程）、`core/src/pam/mesh/tunnel.py:42-44` | 用户看画面、接管输入 | 页面不鉴权、页内带 `access_token` 连 WS，Core 鉴权后转发到本机 websockify；x11vnc 只有接管时才 `noviewonly`（`manager.py:1415-1419`） |
| S22 | `computer.context` / `computer.subscribe` | `browser/rpc.py:80,137`；`browser/manager.py:68,1033` | 查看器 / 客户端订阅窗口状态与「能不能接管」 | 观测面，不是隔离 |
| S23 | 手机 WebView 浏览器 | `browser/phone.py:1-3,93-94` | `target=phone` 的浏览器任务在手机 App 的 WebView 里跑，没有 VNC | 隔离由手机端 WebView 提供；Core 侧运行时没有本机进程（`kill` 关停时被跳过，`manager.py:1465-1469`） |
| S24 | `pam-browser-sandbox` WIP | `/Users/alice/Documents/pam-browser-sandbox`（分支 `claude/browser-sandbox`）工作树里**未提交**的 `core/src/pam/browser/sandbox.py`（245 行）、`chrome_jail.py`（97 行）、`config.py` 3 行改动；文件时间 11-06 17:00-17:05 | 第二套云浏览器沙箱：每窗口 `pam-browser-<id>.slice`（`MemoryMax` / `TasksMax` / `memory.oom.group`）、`taskset` 绑核、`prlimit`、Xvfb / x11vnc / Chromium 各进 bwrap、VNC 走 unix socket 不起 websockify、`cleanup_stale_profiles` | **分支提交本身（`0abcf5a50`）是 release 的祖先，没有任何独有提交**（`git log 发布分支/browser-sandbox` 为空）；这 3 个文件只存在于那个工作树里，不在任何分支上，与 S13-S15 重复且更细 |

### 1.4 手机 / 桌面操作类（2）

| # | 机制 | 位置 | 用途 | 隔离手段 |
|---|---|---|---|---|
| S25 | Android 后台屏 | `android/app/src/main/java/dev/yoli/pam/hands/display/AgentDisplay.kt:21-60,128-132`；`hands/shell/ShellService.kt:100-135,477-480`；`hands/PhoneTask.kt:325-333`（`MAX_RUNS=4`）；Core 侧 `phone_use.py:24-30,73,1458-1495`（`reconcile`）、`prompts/policies/runs.toml:80-84`（`[phone] default_max=2 / max=3 / max_live=4`） | 手机助手在虚拟屏上后台操作 App，不打扰用户主屏 | 系统 `VirtualDisplay` + `ImageReader`（≤10 帧 / 秒）；`ShellService` 只往自己建的屏上启动（`ownDisplay`）；Core 重启后用 `reconcile` 对账手机上无人等待的任务并 `force` 关后台屏（见第 2.4 节） |
| S26 | Mac 后台操作租约 | `macos/Sources/PamMac/OperateLease.swift:1-30,86-90`；`OperateBanner.swift`；`docs/design/mac-operate.md`；`core/src/pam/tools/computer/tool.py:1-5` | `computer.*` 操作某个 Mac 窗口时的「一个窗口一段对话」+ 遮罩提示条 + 停止键 | 20 s 空闲让出窗口；Esc / 停止键后 30 s 内该对话的改界面命令直接回 `stopped`；**不隔离**（键鼠仍是全局 CGEvent，文档自述） |

### 1.5 租户 / 账号 / 分享类（5）

| # | 机制 | 位置 | 用途 | 隔离手段 |
|---|---|---|---|---|
| S27 | 独立数据目录 | `core/src/pam/conf/config.py:3,501`（`PAM_HOME` > `~/.pam`）；`install_core.sh:693`；`macos/scripts/run_core.sh` | 一个 Core 一个数据目录：同机多 Core（线上主备、办公网测试机、测试）互不相干 | 目录 700、配置 600（`config.py:625`）；`core_lock.py` 单实例锁；**没有进程 / 端口 / 资源的隔离**，只有目录隔离 |
| S28 | 分享：朋友名额与档位 | `core/src/pam/compute_share/`；`runs.toml:76`（`share_host=3`）；`concurrency.py:1-10`；任务闸门 `docs/design/task-system.md`（分支 `claude/task-system`，**未合入集成分支**） | 朋友用分享者的算力：合计名额、朋友请求封顶第 3 档 | 记账与优先级层，不是运行环境隔离 |
| S29 | docker 客座 Core 原型 | 分支 `claude/fix-0394-phone-only`（5 个独有提交，`728dd2598` 起）：`core/src/pam/guest_host.py`（283 行，`:26` 默认 `max_guests=3 / per_share=2 / memory=2g / cpus=2`，`:182` `docker run`）；`guest_image.sh` | 只有手机的朋友由分享者机器开一台独立 Core | 默认桥接 `<LAN_IP>/16`（**不隔离内网**）、无 pids / 磁盘限制、容器内 root、`-v 目录:/root`；自带登记表 kv `guest_host.guests`（`:30`）；详见 cloud-pc-sandbox.md 第 2.3 节 P1-P9 |
| S30 | 云电脑路线 A（设计，无代码） | `docs/design/cloud-pc-sandbox.md`（本地提交 `9bbbaecc6`，另一会话更新中） | 朋友的完整桌面云电脑 | 设计：独立低权限用户 + 系统级 cgroup + bwrap + slirp4netns + 私有 netns `prohibit` + 定长稀疏镜像做磁盘硬上限 + root 助手 `pam-guest-ctl` |
| S31 | 会话归属租约 | `core/src/pam/hybrid/sessions.py:20-21,218-306`（`LEASE_S=60`、`STOP_EARLY_S=10`）；`agent.py:197` | 云 Core 与本机核之间一个会话同时只有一个「主人」 | 数据库里的租约（epoch + `lease_until`）；与浏览器租约不是一套（第 2.2 节） |

### 1.6 测试与发版隔离类（4）

| # | 机制 | 位置 | 用途 | 隔离手段 |
|---|---|---|---|---|
| S32 | pytest `app` 夹具与环境清洗 | `core/tests/conftest.py:64`（清掉 `PAM_HOME` / `PAM_SHARE_RELAY` 等指到真数据的变量）、`:180-195`（`tmp_path` 数据目录 + 工作区模板拷贝） | 单测里的临时 Core | 每个用例一个 tmp 目录；**不隔离网络和进程**：11-13「分享中继红测」的根因就是测试假设平台组连不上，实际环境泄漏（`pam-wt-share-relay/.xj-cursor/分享中继红测-20261113-193000-执行者.md:65-66`） |
| S33 | e2e / 冒烟临时 Core（7 处各写一份） | `e2e/proactive/core_proc.py:25-40,130`（`free_port`，`NOT_PORTS={18810,18811,18913,18914}`，xdist worker 分段）；`e2e/run.sh:1,12-20`（`E2E_PORT` 默认 18840，`mktemp -d /tmp/pam-e2e-XXXXXX`）；`e2e/first_run/core_tmp.sh:31`（另写一份线上端口黑名单）；`relay/e2e_local.sh:28`（固定 28820）；`web/test/own_machine_e2e.sh:42`（固定 28821）；`core/scripts/load_test.py`（从 18850 找空闲）；`core/scripts/smoke_live.sh`、`ws_broadcast_stress.py`、`win_smoke.py`、`cast_live_e2e.py` | 各种真 Core 联调 | 临时 `PAM_HOME` + 各自选端口 + 各自 `trap` 清理；线上端口避让靠各脚本自己记 |
| S34 | 远端测试按分支目录 + flock | `release/tools/remote_test.sh:8,25,37`（远端 `~/pam-remote-test/<分支 slug>`、同目录 flock 互斥、`REMOTE_DESELECT` 排除 7 条浏览器用例） | 合并闸门在 备用服务器 跑 pytest | 目录与锁隔离；不限 CPU / 内存（128 核机器上并发 worker 数由脚本参数定） |
| S35 | CI runner | `ci/setup_runner_mac.sh`、`setup_runner_linux.sh`；`AGENTS.md`「runner 分工」 | self-hosted runner 跑 CI | launchd 常驻两个 runner；与 Runtime 无关，仅列出（本文不治理） |

### 1.7 内容隔离及其他（3，不并入 Runtime）

| # | 机制 | 位置 | 说明 |
|---|---|---|---|
| S36 | HTML 产物 / 卡片 / Office 预览的 CSP `sandbox` | `core/src/pam/works/builders.py:848`、`office_preview.py:14`、`widget_tools.py:30,73` | 浏览器内容隔离（不透明源、无网络），不是主机运行环境 |
| S37 | 摄取 sqlite 只读子进程 | `core/src/pam/agent_ingest/scanner.py:463`、`sqlite_child.py:1-8` | 为了「锁、坏库、超大库不拖住主进程」的进程隔离，无资源限额；短命 |
| S38 | 卸载助手 | `core/src/pam/datalife/uninstall.py:3,30-51,145-151` | 刻意**脱离** Core 的 cgroup / 进程组（`systemd-run --user --collect` / `detach_kwargs`），Core 被停后接着删数据 |

**分类统计**：命令与进程类 12（S1-S12）、浏览器类 12（S13-S24）、手机 / 桌面操作类 2（S25-S26）、租户 / 账号 / 分享类 5（S27-S31）、测试与发版隔离类 4（S32-S35）、内容隔离及其他 3（S36-S38），共 **38**。
真正会「起进程 / 占资源 / 需要回收」的运行环境（统一治理对象）：S1-S6、S8、S10、S13-S19、S21、S23-S25、S29-S30、S33 等约 20 个；S7、S9、S11、S12、S20、S22、S26、S27、S28、S31、S36-S38 属于策略 / 记账 / 内容 / 观测，只需要对接（登记或上报），不需要被 Runtime 接管。

---

## 2. 对比与问题

### 2.1 沙箱 × 维度表（13 个代表对象）

代表对象：R1 = S1、R2 = S2/S3、R3 = S4、R4 = S6、R5 = S8、R6 = S13-S16 + S19（Linux 云浏览器）、R7 = S18（Mac/Win 浏览器）、R8 = S25、R9 = S26、R10 = S29、R11 = S24、R12 = S30（设计）、R13 = S32/S33（测试临时 Core）。「—」= 没有这项。

**表 A：谁创建、谁回收、失败 / 重启后清理**

| | 谁创建 | 谁回收 | 失败 / 重启后的清理 | 孤儿 / 残留检测 |
|---|---|---|---|---|
| R1 exec Linux | `Procs.run`（每条命令一个进程） | 进程自然退出；取消 / 超时 `_kill`（`procs.py:283-290`）；后台 `BG_MAX_S` 后 `_finish` 杀（`:362-380`） | bwrap `--die-with-parent`（`:180`）；`systemd-run --collect`（`rlimits.py:44`）；Core 被硬杀：`recover()` 按 pid + 起来时间收（`:591-612`） | 有（仅后台转出去的、落了 `bg_procs` 的命令；前台命令随 Core 死） |
| R2 exec macOS | 同上 | 同上，`kill_tree` 杀进程组（`oscompat.py:279-293`） | 无 bwrap 的 die-with-parent；靠进程组 | 同 R4 |
| R3 exec Windows | 同上 | `taskkill /T /F` | 同上；另有 Windows 卸载留 core 进程（见 2.4） | 无 |
| R4 后台命令 | `Procs.run` 转后台 | `shutdown()` 整组杀并记 interrupted（`:575-589`）；`stop` / `kill` / `cancel_for` | 重启 `recover()`；`bg_procs` 7 天后删行（`:613-615`） | **有，且有测试**（`tests/test_delegated_restart.py:99`） |
| R5 工作流子进程 | `WorkflowEngine._execute`（`workflows/__init__.py:324`） | 结束 / 超时 `proc.kill()`（`:386`、`:681`）；关停取消 | 重启后工作流自动续跑（`aa123c42c`），但子进程本身不对账 | **无**；`proc.kill()` 不杀后代（推断） |
| R6 Linux 云浏览器 | `BrowserManager.runtime()` → `BrowserRuntime.start`（`manager.py:566-602`） | 窗口 `close`（`runtime.py:1490`）；空闲 2 h `reap_once`（`manager.py:1431-1439`）；关停 `shutdown` → `kill_live`（`:1441-1478`、`runtime.py:1540`） | `_live` 只在本进程内存里（`runtime.py:50`）；**Core 被硬杀后，Xvfb / x11vnc / websockify / Chromium 没有任何登记**；重启只把库里窗口标 stopped（`manager.py:948-985`） | **无**（`browser_windows` 表没有 pid，`db.py:190-194`；`Display` 起进程没用 `start_new_session`，`runtime.py:297-313`，推断：硬杀后它们被 init 收养继续跑） |
| R7 Mac/Win 浏览器 | 同上（cast 模式，无 Xvfb） | 同上 | 同上；Chromium 进程树无登记 | 无 |
| R8 Android 后台屏 | 手机端 `PhoneTaskRunner` / `ShellService.createDisplay` | 任务结束 / `force` 取消 → `releaseDisplay`；`releaseAll`（`ShellService.kt:477`） | Core 重启：`phone_use.reconcile`（`:1458-1495`）问手机还在跑什么，无人等待的由 Core 结束并强制关后台屏 | **有**（唯一做了「Core ↔ 对端」双向对账的） |
| R9 Mac 操作租约 | Mac App `OperateLease.enter` | 20 s 空闲让出；Esc / 停止 | App 重启即清（纯内存） | 不适用（不起进程） |
| R10 docker 客座（原型） | `GuestHost.start` → `docker run -d --restart unless-stopped`（`guest_host.py:182`） | `guest.remove` → `docker rm -f` + 二次起容器删 root 文件（`:222-228`） | 容器自带 `--restart`；登记在 kv `guest_host.guests`；**没有定期对账** | 无 |
| R11 WIP 浏览器沙箱 | `Window.prepare` / `set_limits`（未提交） | `Window.cleanup`：`systemctl --user stop slice`；`cleanup_stale_profiles`（3 h） | slice 整组 OOM 杀；`memory.oom.group` | 部分（清临时 profile，不对账进程） |
| R12 云电脑路线 A（设计） | root 助手 `pam-guest-ctl` + `pam-guest@gid` unit | 停机 / 保留 7 天 / 清除 | 设计：登记表 vs unit vs 目录每小时对账，只报告 | 设计有 |
| R13 测试临时 Core | pytest 夹具 / 各 e2e 脚本 | `trap` 杀自己起的 pid、删临时目录（`e2e/run.sh`）；`E2E_KEEP=1` 留 | 脚本被 `kill -9` 就留下进程和 `/tmp/pam-e2e-*` | 无统一机制；`core_tmp.sh` 等各自按 pid / 命令行杀（各脚本实现不同，未逐个核对） |

**表 B：资源限制、网络策略、文件系统可见性**

| | CPU | 内存 | 磁盘 | 进程数 | 时长 | 网络（出站 / 内网） | 文件系统可见性 |
|---|---|---|---|---|---|---|---|
| R1 | `CPUQuota=100%`（`config.py:150`），**备用服务器 上不生效**（用户 cgroup 只委托 memory pids，`rlimits.py:4-6`；cloud-pc 文档 2.1 实测） | `MemoryMax=2G` 生效 | 无配额；只有开跑前 `disk_low`（`procs.py:76`，`config.py:366` `min_disk_gb=20`） | `TasksMax=256` 生效 | 前台 `exec_timeout_s=60`、工具 `tool_timeout_s=180`（`config.py`）；后台 1800 s | **无 netns**（只 `--unshare-pid`）；内网访问靠 S11 审批卡 | 根只读，工作区和 `/tmp` 可写；`/home/<用户>` 其余部分**可读**（只盖住凭证目录和 `~/.pam`） |
| R2 | `ulimit -t` 3600 s | 限不了（`rlimits.py:48-51`） | `ulimit -f` | 限不了 | 同 R1 | `(allow network*)`，无隔离 | 读放开，写只工作区 + 临时目录；凭证拒读写 |
| R3 | 无 | 无 | 无 | 无 | 同 R1 | 无 | **无沙箱**，只有命令原文凭证检查 |
| R4 | 同 R1 | 同 R1 | 同 R1 | 同 R1；另外全 Core `bg_commands=8` | `BG_MAX_S=1800` | 同 R1 | 同 R1 |
| R5 | 无 | 无 | 无 | 无 | `max_runtime_s=3600`；`max_agents=10` | **无隔离**（Core 用户的网络，推断） | **无隔离**：Core 用户可读写的一切（推断：未见 bwrap；`-I` 只隔离 Python 导入环境，不隔离文件系统） |
| R6 | Chromium 壳 `200%`（同样 备用服务器 不生效）；Xvfb 等**不限** | `2G`（仅 Chromium 树） | 无；开窗前 `disk_low`，下载上限 512 MB（`runtime.py:53`） | `TasksMax=200`（仅 Chromium 树） | 空闲 2 h；running 状态不回收 | **netns + slirp4netns + prohibit 私网**；可选出口代理 | `--dev-bind / /`（`runtime.py:254`，宿主文件系统整个可见）；Chromium 自己的沙箱兜底（推断：文件系统隔离弱于 R11 的 jail） |
| R7 | 无 | 无 | 无 | 无 | 空闲 2 h | **请求拦截**（`_lan_guard`），不是网络隔离；非 HTTP 流量不经它（推断） | Chromium 自己的沙箱；无 bwrap |
| R8 | 无（手机系统） | 无 | 无 | `MAX_RUNS=4`（手机常量）vs `[phone] max=3 / max_live=4`（Core 配置）| 单任务时限 + `STOP_GRACE_S=20` | 手机网络 | 虚拟屏 + 手机应用沙箱 |
| R9 | — | — | — | 一个窗口一段对话 | 20 s 空闲 | — | 不隔离 |
| R10 | `--cpus 2` | `--memory 2g` | **无** | **无** `--pids-limit` | 无 | **默认桥接，不隔离内网**（代码注释却写「不在宿主网络里」，`guest_host.py:3` vs `:182`） | 容器 overlay + `-v 目录:/root` |
| R11 | `taskset` 绑核 + `nice` | `MemoryMax` + `memory.oom.group` | 无 | `TasksMax` | — | netns + prohibit（含 127/8，`sandbox.py` `BLOCKED_V4`） | 三个进程各自 bwrap，看不到 `~/.pam` 和 home |
| R12 | 系统级 `CPUQuota` + `pam-guests.slice` 总额 | `MemoryMax` + `MemorySwapMax=0` | **定长稀疏镜像（硬）** | `TasksMax` | 保留 7 天 | 私有 netns + slirp4netns，`prohibit` 私网 + nft 封端口，**不碰宿主网络** | 精简根，不含 `/home` |
| R13 | 无 | 无 | 无 | 无 | 脚本自定 | 无（真 Core 会连真中继 / 平台组，11-13 红测） | 临时 `PAM_HOME` |

**表 C：持久化、可观测、配置来源、跨平台、与闸门的关系**

| | 持久化 / 快照 | 日志与可观测 | 配置来源 | 跨平台 | 与审批 / 付款 / 优先级 / 闸门 |
|---|---|---|---|---|---|
| R1-R4 | `bg_procs` 表（后台命令）；其余无 | 运行中心列后台命令（`procs.running`，`:432`；`run_center.py`）；撞限额写 `limit_note` | `config.toml [exec]` + `runs.toml bg_commands` + 环境变量 `PAM_EXEC_BWRAP` / `PAM_RESOURCE_LIMITS`（`procs.py:52`）；启动日志和 `core.status` 报告被关的开关（`sandbox_off`，`gateway.py:2200-2243`、`rpc.py:2156`） | Linux bwrap；macOS sandbox-exec（读放开）；Windows 无 | 审批在工具层（sentinel）；`exec` 档位随回合（`_cur_tier`，`procs.py:25-30`）；`bg_commands` 是独立计数，不进任务闸门的 `total_cap` |
| R5 | 工作流表 `wf_runs` / `wf_steps` | 运行日志文件 `.log`；运行中心有工作流行 | `workflows.toml` | 跨平台 Python | 受 `runs.workflow_agents`；工作流是「交办」类，只计数不排队（task-system） |
| R6 | `browser_windows` 表 + 截图 + 档案 json；**无进程登记** | 窗口卡片 / `computer.context`；失败日志（`failure_report`，`agent.py:893-912`）；**没有资源占用指标** | env（`PAM_BROWSER_*` 十余个）+ `config.toml [browser]` + `tools.toml browser.*` | 仅 Linux + Xvfb 才有画面；其他平台走 R7 | 付款走 `_pay_outcome`（`manager.py:766`）；窗口算「交办」；**窗口数没有闸门** |
| R7 | 同 R6 | 同 R6 | 同 R6 | Mac / Win | 同 R6 |
| R8 | 手机端 `PhoneTask` 落盘（30 天，`:242`）；Core `phone_runs` / `phone_tasks` | 手机卡 + 设备页 + Core 日志 | **两处**：手机常量 `MAX_RUNS`；Core `runs.toml [phone]` | Android | 档位用 `origins.tier`（`phone_use.py:310,877`）；排队用 `phone_center`（运行中心的手机资源） |
| R9 | 无 | HUD 提示条 | 常量（`idle=20`） | macOS | 不问、只提示（DEC-26） |
| R10 | kv `guest_host.guests`；容器可写层 + 目录 | `guest.list` | `DEFAULTS` 字典（代码常量，`guest_host.py:26`） | Linux + docker | 口令限流 + 名额；档位依赖闸门分支 |
| R11 | 无 | slice 的 `memory.events` / `pids.events` 给卡片一句原因（`sandbox.py` `kill_reason`） | `[browser_sandbox]` 新配置段（`config.py` WIP） | Linux | 无 |
| R12 | 登记表 + 稀疏镜像 | 设计：`IPAccounting`、`memory.peak`、成员行 | 设计：`cloudpc.*` 分享 spec + `policies` | Linux only | 朋友请求封顶第 3 档；名额按主机资源 |
| R13 | 临时目录 | 脚本日志 | 各脚本环境变量 | macOS / Linux | 无 |

### 2.2 不一致、重复实现、各自为政

| # | 不一致 / 重复 | 证据 | 后果 |
|---|---|---|---|
| D1 | **三套并发上限，口径不同，浏览器没有**：exec 后台 `bg_commands=8`；手机 Core `[phone] max=3 / max_live=4` 与 Android 常量 `MAX_RUNS=4`；子 agent 会话 5 / Core 12、工作流 4；**云浏览器窗口数没有任何上限**，只有 64 个显示槽位 | `runs.toml:70-74,80-84`；`PhoneTask.kt:333`；`browser/manager.py` 无窗口数限制（全文检索无 `max_windows`）；`runtime.py:194-200` | 浏览器占的是整机最重的资源（每窗口 Xvfb + x11vnc + websockify + Chromium），却不受 `runs.*` 管，也不在任务闸门的计数里 |
| D2 | **四套租约 / 心跳，TTL 与存储各异**：浏览器窗口 2 h + 控制权 120 s（内存）；会话归属 60 s（数据库）；Mac 操作 20 s（内存）；手机任务 `SURVIVE_S=90`（Core 内存 + `phone_runs`） | `lease.py:12-13`；`hybrid/sessions.py:20`；`OperateLease.swift:24`；`phone_use.py:24` | 重启后各自的恢复方式不同（见 D3）；没有一个地方能回答「现在有哪些租约、谁持有、何时到期」 |
| D3 | **重启对账只有一半的沙箱做了**：exec 后台命令（pid + 起来时间，有测试）；手机任务（`reconcile`）；工作流（续跑但子进程不对账）；**云浏览器没有进程登记**，`restore_after_restart` 只改库状态 | `procs.py:114,591`；`phone_use.py:1458`；`manager.py:948-985`；`db.py:190-194` | Core 被 `kill -9` / OOM / 断电后，Xvfb / x11vnc / websockify / Chromium 孤儿无人认领（推断）；`_alloc_slot` 用 `/tmp/.X11-unix/X9N` 文件和端口判占用（`runtime.py:196`），残留会让槽位被永久跳过，直到手工清或重启机器（推断，线上目前未复现，见 2.3） |
| D4 | **网络策略四种做法，私网段名单至少 4 份** | exec：无 netns + 审批卡（`procs.py:180`、`lan_guard.py`）；浏览器 Linux：netns + `prohibit`（`runtime.py:35,213-220`）；Mac / Win：请求拦截（`runtime.py:34,428`）；docker 原型：默认桥接（`guest_host.py:182`）。名单：`runtime.py:35 PRIVATE_NETS`（不含 127/8）、WIP `sandbox.py BLOCKED_V4`（含 127/8 + IPv6）、`egress_relay.target_allowed`、`safety.toml [local_net]`、cloud-pc 设计又写一份 | 同一个「内网」在不同地方定义不同；云电脑要求「不通内网和 tailnet」，现成零件里**只有浏览器 Linux 路径做到**，exec 命令沙箱没做到 |
| D5 | **「配置说有、实际没有」的限额** | `config.py:138-151` 写 `cpu_quota = 100% / 200%`；备用服务器 用户 cgroup 只委托 `memory pids`（`rlimits.py:4-6`；cloud-pc-sandbox.md 2.1 实测 `user@1000.service`）；macOS 内存 / 进程数限不了（`rlimits.py:48-51`）；Windows 无 | 用户和分享者看到配置会以为 CPU 有上限；对朋友的云电脑场景，「以为有限额」比「没有限额」更危险 |
| D6 | **两份 macOS 沙箱规则、两份凭证名单** | `procs.py:131-139`（Python）vs `CredentialGuard.swift:77-81`（Swift）；`credpaths.py` vs `IngestDeny.swift` 靠 `test_credpaths.py` 比对 | 改一边忘改另一边的风险；已有测试兜底，属于「可控但脆」 |
| D7 | **工作流脚本子进程不在命令沙箱里** | `workflows/__init__.py:324` 直接 `python -I`，env 取 `app.procs.env()`，无 `sandbox_argv` / `rlimits.wrap` | 同样是模型写的代码，exec 进 bwrap、工作流脚本不进（推断：脚本能 `import os` 读写 Core 用户可达的文件；是否有别的约束未发现） |
| D8 | **第二套浏览器沙箱躺在工作树里，没进任何分支** | S24：`sandbox.py` 245 行 + `chrome_jail.py` 97 行，只在 `pam-browser-sandbox` 工作树，分支提交已是 release 祖先 | 工作树被清就丢；与 `runtime.py` 的 bwrap 实现重复（两套 jail、两套 slice 限额、两份私网段名单），将来合并要二选一 |
| D9 | **docker 原型自带登记表 / 限额 / 网络，与云电脑设计再造一份** | S29 kv `guest_host.guests`、`DEFAULTS`；S30 设计 `cloudpc.guests`、`pam-guest-ctl` | 云电脑落地如果不先有统一登记表，就是第三次发明一份生命周期 |
| D10 | **文档与实际不符** | `guest_host.py:3` 注释「容器不在宿主网络里，碰不到这台机器的推理引擎和文件」，实际 `docker run` 无 `--network`（`:182`）；`runtime.py:254` 浏览器 bwrap 用 `--dev-bind / /`，注释说「看不到」的说法只在 S24 WIP 里成立 | 读代码注释的人会高估隔离强度 |
| D11 | **七处测试临时 Core 各写一份端口选择和清理** | S33 列表；线上端口黑名单在 `core_proc.py:25` 与 `core_tmp.sh:31` 各写一遍 | 新脚本容易漏避让线上口；被硬杀后残留临时目录和进程各自清 |
| D12 | **四个「关保护」开关散在环境变量**，只有 exec / 浏览器那四个被统一上报 | `procs.py:52`；`runtime.py` 另有 `PAM_BROWSER_LAN_GUARD`（`:34`）、`PAM_BROWSER_MODE` 等未纳入 `sandbox_off` | 「保护被静默关掉」的上报只覆盖一部分；这部分（`sandbox_off`）本身是好做法，可推广 |

### 2.3 已经出过问题的证据

| # | 事件 | 证据 | 说明 |
|---|---|---|---|
| E1 | 后台命令孤儿进程（11-12 修） | `git show aa123c42c`：「后台命令和工作流落库，重启后接得上、不留孤儿进程」；`tests/test_delegated_restart.py:99` | 说明孤儿问题真实出现过；修复只覆盖 exec 后台命令 |
| E2 | 关停顺序错导致热更没生效（11-11 修） | `shutdown.py:1-7`（「T3 两次热更没生效：重启脚本等不到就起新进程，新进程绑不上端口，实际还是旧进程在服务」）；`6227a2216` | 浏览器窗口关得慢拖住整个 Core 退出；现在有 15 s 强退线（`shutdown.py:18`） |
| E3 | 云电脑起不来被反复重派（10-29 主服务器） | `browser/agent.py:893-912`（`failure_report` 注释）（`websockify: MISSING`：手工装进 venv，重新部署被清掉） | 依赖缺失；`browser_probe.sh` 与 `selfcheck.py` 是事后补的体检 |
| E4 | 虚拟显示槽位开满给错建议 | 内部规格文档（未随仓库发布）、`mvp-branches-audit.md:26,73`；**集成分支里 `display_full` / `hint_display` 为 0 处**（`rg display_full core/src` 无输出） | 槽位耗尽时会叫用户去服务器重装浏览器（错误建议）；修复在旧分支没合进来 |
| E5 | 重启丢窗口 | 线上 备用服务器 `pam.db` 只读计数：`browser_windows` 20 行（11-10 ~ 11-12），其中 **4 行 `lost_at` 非空**（重启时丢失），14 closed、6 stopped | 约 20% 的窗口是被重启「丢」的；数据来自只读打开线上库，未读任何内容 |
| E6 | Windows 卸载留下进程占端口；安装被杀留孤儿 | `example-worktree/.xj-cursor/sunny冒烟-20261115-130136-测试员.md:70,79,101`（A2：「孤儿 uv 继续下载」；Bug 3：卸载后 3 个 python 进程仍在、占 `127.0.0.1:18820`） | Windows solo 有自己的 keeper / 子进程管理，不在 `procs.py` 管辖里 |
| E7 | 手机上的孤儿任务 | `phone_use.py:1458-1495`（`reconcile`：「手机上在跑、Core 这边没有等待者的任务（Core 重启过，或那次结果丢了）」，`log.warning(... 由 Core 结束它)`） | 设计上已承认这是常态问题，并写了对账 |
| E8 | 浏览器真实运行时用例不稳 | `release/tools/known_flaky.txt:3-6`（4 条 `tests/test_browser.py` 真浏览器用例）；`release/tools/remote_test.sh:37`（`REMOTE_DESELECT` 另排除 3 条 `test_browser_runtime.py` / 灵感库浏览器用例） | 共 7 条浏览器真运行时用例被排除或列已知不稳；根因没查清（推断：与高并发下显示槽位 / 端口 / Chromium 进程争抢有关，**未证实**） |
| E9 | 测试环境泄漏 | `example-worktree/.xj-cursor/分享中继红测-20261113-193000-执行者.md:65-66`：「红因是测试假设平台组连不上（环境泄漏）」；`core/tests/conftest.py:64` 的环境清洗就是为这类问题加的 | 测试 Core 与真环境没有网络隔离 |
| E10 | docker 原型的网络隔离被说强了 | cloud-pc-sandbox.md 第 2.3 节 P1：默认桥接不隔离内网（`DOCKER-USER` 为空、`INPUT` ACCEPT，推断未实测）；注释与实现不符（D10） | 若不修就上线，朋友的容器可能连到分享者局域网 / tailnet |
| E11 | 后台命令被终止的比例 | 线上 备用服务器 `bg_procs` 12 行：8 finished、**4 killed**（0 interrupted、0 未交回） | `killed` 来自超过 `BG_MAX_S` 或 `exec.kill`，无法区分（本条只陈述数字，不判断好坏） |
| E12 | 「卡住项」没有统一上限 | `docs/design/task-system.md`：「4 条 failed 触发已经挂了 54–112 小时」（主动触发等算力无限期）；浏览器窗口 running 状态不参与空闲回收（`lease.py:153`） | 说明「没有生命周期上限的运行项」确实会在线上累积；浏览器 running 窗口只靠步数上限（`tools.toml:98 browser.max_steps=60`，`agent.py:38-40`）和单工具超时收敛（推断） |

**线上现状（2026-11-15 21:52，备用服务器 只读）**：没有 Xvfb / x11vnc / websockify / chrom* / bwrap / slirp4netns / systemd-run 进程；`ppid=1` 的孤儿候选 0 个；`/tmp/.X11-unix` 下的 `X0 X1 X2` 是真实桌面 `Xorg`（pid 3132），不是残留；`/tmp/playwright_chromiumdev_profile-*` 2 个；`/tmp/pam-bwrap-*` 目录 1 个；59xx / 69xx 只有 `127.0.0.1:5939` 一个监听（不在 5990+ / 6990+ 的本方案段内，推断不是 Familiar）。`journalctl --user -u pam-core` 近 14 天（日志最早 11-13 10:55，共 41794 行）里没有「没有空闲的虚拟显示槽位 / 关停超时 / 被硬杀留下 / 本机缺少 bwrap / 云电脑没能启动 / 磁盘空间不足」任一关键词。**结论：当前线上是干净的，上面的缺陷是「没有防护」而不是「正在出事」；E5、E6 是已发生的实例。**

### 2.4 最严重的 5 个管理缺陷

| 排名 | 缺陷 | 为什么排在这 |
|---|---|---|
| 1 | **云浏览器没有进程登记和启动对账，窗口数没有上限**（D1、D3） | 最重的资源（每窗口 4 类进程）、最容易残留（重启丢窗口 20%、`Display` 没起新会话）、保护最少；云电脑要把它复制 N 份就会放大 |
| 2 | **「配置说有、实际没有」的限额**（D5） | CPU 限额在 备用服务器 上不生效、磁盘只有护栏没有配额；朋友的完整桌面如果沿用这套，fork 炸弹 / 写满盘 / 吃满 CPU 都拦不住 |
| 3 | **命令沙箱没有网络隔离，网络策略四种做法、名单多份**（D4） | 「朋友不通分享者内网和 tailnet」是已定硬需求，而 exec 在 bwrap 里仍可访问内网（只有审批卡）；名单不一致还会出现「这里挡了、那里漏了」 |
| 4 | **没有统一的运行环境视图和一键清理**（D2、E12） | 运行中心只列任务（手机 / 浏览器任务 / 子任务 / 后台命令，`run_center.py:76-141`），看不到 Xvfb / Chromium / scope / 临时 Core 这些真正占资源的东西；用户和分享者无法回答「现在占了多少、谁在用、能不能停」 |
| 5 | **分叉和重复：WIP 沙箱不在分支上、docker 原型自带登记表、工作流子进程裸跑、mac 规则两份**（D6-D9） | 不治理就会第三次发明；其中 WIP 随时可能丢，是最容易补救、也最该先做的 |

---

## 3. 统一治理方案：Runtime 抽象

只列功能，不估工期。

### 3.1 目标与非目标

目标：同一套**创建、限额、网络策略、文件系统视图、生命周期（起 / 停 / 保留 7 天 / 清除）、监控与回收、审计、与闸门 / 记账 / 优先级的接口**；下面按 profile 区分。

非目标（第 3.8 节再展开）：不统一隔离技术；不改变模型门 / 任务闸门 / 审批 / 付款的决策权；不接管内容隔离（S36-S38）；不接管 Mac 操作租约的 UI（S26）。

### 3.2 总体结构

```mermaid
flowchart LR
    subgraph Callers["调用方（不变）"]
        P["Procs.run（exec）"]
        B["BrowserManager"]
        W["WorkflowEngine"]
        G["cloudpc_host（朋友云电脑）"]
        T["测试 / e2e helper"]
        PH["phone_use / phone_center"]
    end
    subgraph RM["RuntimeManager（新，core/src/pam/runtime/）"]
        REG["登记表 runtimes<br/>+ 事件表 runtime_events"]
        LS["租约 / 心跳"]
        QU["配额 / 准入<br/>HostCapacity"]
        RC["回收 / 对账 / 保留期清理"]
        MT["指标采样"]
        NP["网络策略 NetPolicy<br/>（唯一私网段名单）"]
        AU["审计"]
    end
    subgraph Drv["profile 驱动（底层各自不同）"]
        D1["cmd：bwrap / sandbox-exec / Win 直跑"]
        D2["browser：Xvfb+netns+slirp / cast"]
        D3["desktop：完整桌面 + 系统级 cgroup + 私有 netns"]
        D4["phone_screen：远端登记（只对账）"]
        D5["test_core：临时 PAM_HOME + 端口分配"]
    end
    RUN["运行中心「运行环境」列表（runs.status 扩展）"]
    GATE["任务闸门 / 模型门 / origins.tier"]
    P --> RM
    B --> RM
    W --> RM
    G --> RM
    T --> RM
    PH -. "登记 + 对账" .-> RM
    RM --> Drv
    RM --> RUN
    RM <--> GATE
```

### 3.3 RuntimeSpec 与登记表

`RuntimeSpec`（调用方提交）：`profile`、`owner`（`session:<id>` / `task:<id>` / `friend:<share>:<member>` / `test:<run>`）、`tier`（沿用 `origins.tier` / `model_gate` 档，朋友封顶第 3 档）、`limits`（`cpu` / `mem` / `disk` / `pids` / `wall_s`，缺省按 profile 与主机能力算）、`net`（`none` / `public_only` / `egress_proxy` / `host_default`）、`fs`（`ro_root` / 可写目录 / 屏蔽目录 / 数据卷）、`ttl`（空闲回收秒数）、`retain_s`（停机后保留，云电脑 7 天）、`labels`。

登记表 `runtimes`（新增，与现有表并存，只增不删）：

| 列 | 说明 |
|---|---|
| `runtime_id`、`profile`、`owner`、`tier` | 谁的、什么类型、什么优先级 |
| `state` | `requested → provisioning → running ⇄ paused → stopping → stopped(retained) → removed`；`failed`、`orphaned` 是旁支 |
| `handle` | 驱动自己的句柄 JSON：`pgid` + 起来时间（沿用 `procs.reap` 的防 pid 复用做法，`procs.py:114`）、`unit` / `scope` 名（前缀 `pam-rt-`）、`slots`（显示号 / VNC / WS 端口）、`dirs`、`container`（若有） |
| `limits`、`net` | 申请值 + 实际生效值（`effective`，如「CPU 限额未生效：用户 cgroup 未委托」，直接对应 D5） |
| `created_at`、`last_heartbeat`、`lease_until`、`retain_until` | 生命周期时间点（统一租约，替代 S19 / S26 / S31 之外各自为政的 TTL 的「登记视角」；不替换它们） |
| `pinned_by` | 被审批 / 付款 / 用户接管钉住的原因，钉住期间空闲回收不动它（对应 `lease.py:153` 现状） |

事件表 `runtime_events`（审计，只存元数据）：谁起的、起 / 停 / 暂停 / 清除时间、限额调整、网络阻断次数、出站字节数、OOM / pids 事件、对账结论、一键操作的人。**不记命令内容、不记屏幕、不记网址正文**（问题 7）。

### 3.4 Profile 一览

| Profile | 寿命 | 网络 | 画面 | 限额默认 | 持久化 | 驱动底层（保持各自技术） |
|---|---|---|---|---|---|---|
| `cmd` 命令沙箱 | 秒~分钟（后台 ≤ `BG_MAX_S`） | 主人 Core：`host_default`（保持现状 + S11 审批）；朋友 / 云电脑内：`public_only` | 无 | 沿用 `[exec]`（2G / 100% / 256）；`effective` 如实上报 | 无（后台命令登记） | Linux `bwrap`（S1）、macOS `sandbox-exec`（S2）、Windows 直跑（S4）；`rlimits`（S5） |
| `browser` 浏览器沙箱 | 分钟~小时（空闲 2 h） | `public_only`（Linux netns）；Mac / Win 请求拦截；可选 `egress_proxy` | Xvfb + noVNC，或 cast | 沿用 `[browser]`；**新增窗口数上限** | 档案 json、截图 | S13-S18、S21 |
| `phone_screen` 手机后台屏 | 任务期间 | 手机网络 | 虚拟屏（Core 看截图帧） | 手机常量 + Core `[phone]` | 手机端 `PhoneTask` | **保持独立**；Core 只登记一行远端 runtime + 沿用 `reconcile` |
| `guest_desktop` 完整云电脑 | 长（停机后保留 7 天） | `public_only`（完整上网，拒私网 / tailnet / 回环 / 链路本地） | 完整桌面 + VNC（复用 `vnc.html` / `http.py` 鉴权转发） | 2 核 / 4 G / 20 G 默认，按主机能力算（cloud-pc 文档 4.7） | 数据卷（定长稀疏镜像），停机保留 | 系统级 unit + 低权限用户 + bwrap + slirp4netns（cloud-pc 路线 A） |
| `test_core` 测试隔离 | 分钟 | 默认回环 + 假模型；真联调需显式 `net=host_default` | 无 | 无 / 可选 | 临时 `PAM_HOME`，结束删除 | 现有 `core_proc.py` / `core_tmp.sh` 收敛成一个 helper |

### 3.5 现有零件：复用 / 合并 / 保持独立

| 现有零件 | 去向 | 怎么用 |
|---|---|---|
| `procs.bwrap_argv`、`procs.darwin_profile`、`credpaths.sandbox_deny`（S1、S2、S12） | **复用**，抽成 `cmd` 驱动的 argv 构造；Mac 规则两份（D6）保留比对测试 | 不改隔离规则，只改「谁来调、登记到哪」 |
| `rlimits.prefix / wrap / wrapper`（S5） | **复用**；加 `effective` 探测（读用户 cgroup 委托了哪些控制器）；有 root 助手时升级为系统级 unit | 让 D5 变成「如实显示」，而不是改限额 |
| `procs.reap` + `recover`（pid + 起来时间对账，S6） | **复用做法，推广**到所有 profile 的对账 | 这是现成最好的对账范式；手机 `reconcile`（S25）是第二个范式 |
| `browser/runtime._bwrap_exec`、`_BWRAP_INNER`、`PRIVATE_NETS`（S14） | **抽成公共 `sandbox_net`**（cloud-pc 文档 §11 模块 1 已提出同一件事），浏览器与 `guest_desktop` 共用 | 唯一的 netns + slirp4netns + prohibit 实现 |
| `browser/runtime._alloc_slot`、`_slots`（S13） | **合并进 RuntimeManager 的槽位分配器**（显示号 / VNC / WS 端口）；按登记表而不是 `/tmp/.X11-unix` 文件判占用 | 解决 D3 的「槽位永久被跳过」 |
| `browser/lease.py`（S19） | **保留**，作为浏览器 UI 状态机；其中「窗口租约」改为 RuntimeManager 租约的一个实例（TTL 来源统一） | 不动 takeover / heartbeat 契约 |
| `browser/manager.reap_once`、`procs.shutdown`、`shutdown.kill_live`、`uninstall` 的杀进程 | **合并**为 RuntimeManager 的 reaper | 一个回收入口，按登记表杀 |
| `browser/vnc.html`、`http.py`、`tunnel.py`（S21） | **复用**给 `guest_desktop` | 云电脑画面用同一条鉴权转发链路 |
| `browser/egress_relay.ProxyGate`（S17） | **复用**，作为 `net=egress_proxy` | 只放网页类的更严档位 |
| `procs.disk_low`、`prune_pw_profiles`（S6、S20） | **复用**为准入检查与清理钩子 | 磁盘从「护栏」升级为「按 runtime 记账 + 配额」 |
| `procs.sandbox_off`（S5） | **复用并推广**，纳入 `PAM_BROWSER_LAN_GUARD` 等所有关保护开关 | 保护被关一律上报 |
| Android 后台屏（S25）、Mac `OperateLease`（S26） | **保持独立** | 生命周期在设备端；Core 登记镜像行 |
| `pam-browser-sandbox` WIP（S24） | **先落盘保存，再二选一合并**：把 `sandbox.py` / `chrome_jail.py` 当「`browser` 驱动的加强版」评审，吸收其「每窗口 slice + OOM 整组杀 + 三进程各自 jail + VNC 走 unix socket」的部分 | 不要让它继续只存在于工作树 |
| docker 原型（S29） | **废弃隔离层，保留产品链路**（准入、口令、STEP 进度、HTTP / RPC 形状），登记表换成统一 `runtimes` | 与 cloud-pc 文档第 11 节「可直接挑选复用 / 要替换」一致 |
| `workflows/__init__.py:324` 子进程（S8） | **迁入 `cmd` profile**（进 bwrap + rlimits，结束整组杀） | 同样是模型写的代码，同一条标准（问题 4） |

### 3.6 网络策略统一（构造性满足 172.21 规则）

唯一数据源：新增 `policies/runtime.toml [net]`，所有消费者读它。

| 策略名 | 语义 | 谁用 |
|---|---|---|
| `none` | 无网卡 | 断网的短命沙箱、`test_core` 默认 |
| `public_only` | **默认拒绝**：`127.0.0.0/8`、`<LAN_IP>/8`、`<LAN_IP>/12`（**含 `<LAN_IP>/16`**）、`<LAN_IP>/16`、`<LAN_IP>/10`（tailnet / CGNAT）、`169.254.0.0/16`（含云元数据）、IPv6 `::1`、`fc00::/7`、`fe80::/10`、`::ffff:0:0/96`；其余放行，可选再封 25 / 465 / 587 / 445 / 139 | 浏览器、`guest_desktop`、朋友 Core 里的 `cmd` |
| `egress_proxy` | `public_only` + 经宿主侧 `ProxyGate` 逐连接查目标、可按域名白名单、可计量 | 更严档位 |
| `host_default` | 现状（主机网络）+ 审批（S11）；**只用于主人自己的 Core** | 主人的 `cmd` |

私网段名单只写这一份：`runtime.PRIVATE_NETS`、`egress_relay.target_allowed`、`lan_guard`、WIP `BLOCKED_V4/V6`、云电脑 nft 规则全部改读它（今天是 4+ 份，D4）。运行时再**只读**补充本机探测到的其他本地子网（`ip route` 只读，写入 runtime 的 `net.effective`，不改任何路由）。

实现机制保持各平台不同：Linux = 私有 netns + `slirp4netns --disable-host-loopback` + netns 内 `ip route add prohibit`（S14 现成）；macOS / Windows = Playwright 请求拦截（S18 现成）+ 明确标注「非网络级隔离」；Android = 不适用。

**绝不创建网桥 / 路由 / iptables / docker 网络，绝不碰 172.21**，用三层守卫保证：
1. **设计层**：所有驱动只使用用户态网络（slirp4netns / 请求拦截），不使用任何需要宿主 root 改网络的机制；`172.21` 只出现在「拒绝去往」名单里。
2. **代码层**：新增静态检查（沿用 `tests/test_windows_compat_scan.py` 的静态扫描做法）：`core/src/pam/runtime/` 与 `` 下的运行环境脚本里出现 `ip link add`、`ip addr add`、`ip route add <非 prohibit>`、`brctl`、`iptables -[AIDFXNP]`、`nft add|insert`（宿主 netns 内）、`docker network create|connect|rm`、`sysctl -w net.` 一律失败（第 4.2 节契约测试 N6）。
3. **验收层**：在一次性 Linux 测试机上起 / 停 runtime 前后，只读对比 `ip route`、`ip -br addr`、`iptables-save`、`docker network ls` 快照完全一致（cloud-pc 文档 §10.3）。**不在 备用服务器 / 主服务器 上做。**

### 3.7 配额按主机能力计算（沿用「最佳并发 / 活跃并发」与任务闸门）

`HostCapacity`（启动时和每小时只读探测并缓存，写入 `runtime.capacity` 供运行中心展示）：核数、内存、可用磁盘、cgroup 控制器委托情况（用户级 / 系统级）、`bwrap` / `slirp4netns` / `systemd-run` / `Xvfb` 是否存在、`user.max_user_namespaces`、是否有一次性 root 助手。

| 量 | 来源 / 公式 | 说明 |
|---|---|---|
| 最佳并发 N、活跃并发 | `concurrency.n_of`（`concurrency.py:1-10`）；`max_concurrency = best_own × model.max_factor`（task-system） | 模型侧容量，**不重算** |
| 命令类 | 前台不限；后台 `runs.bg_commands`（沿用，`runs.toml:74`） | 并入统一计数，口径不变 |
| 浏览器窗口数 | 新增 `runs.browser_windows`，默认 = `min(槽位 64, 内存池 ÷ 每窗口 2G, max_concurrency)` | 填 D1 的空缺；满了排队，不拒绝（问题 2） |
| 朋友云电脑 | 池子 = 主机资源按比例划出的一部分；名额 = CPU / 内存 / 磁盘 / 模型并发名额里最紧的一项（cloud-pc 文档 4.7，另一会话在写）；**保留期内的数据卷占磁盘池**（问题 6） | 本文只定义接口 `capacity()` 和准入 `admit()`，不重复公式 |
| 优先级 | `admit(spec)` 带 `tier`；资源紧张时先回收低档、空闲的；朋友请求封顶第 3 档（用户已定，`friend_tier`，需先合入 `claude/task-system`） | 与任务闸门同一套词汇 |

与任务闸门的边界：任务闸门（`task_gate`）数「任务」，Runtime 数「环境」；一个任务持票后可以申请环境，环境继承该票的档位；朋友云电脑是长期环境、不是任务，单独一个池，但它发出的模型请求仍走 `friend_tier` 封顶。

没有 CPU 委托的主机（备用服务器 的用户级 cgroup）：`effective.cpu = "未限制（未委托）"` 如实写进登记表并在运行环境页显示；`guest_desktop` 要求系统级 unit（需一次性 root 助手，cloud-pc 文档 6.1），没有就不放开（问题 5）。

### 3.8 可观测性：运行中心里的「运行环境」

扩展 `runs.status`（`run_center.py:141`）新增 `runtimes` 段与 RPC：`runtime.list`、`runtime.get`、`runtime.stop`、`runtime.remove`、`runtime.extend`（延长保留）、`runtime.reconcile`（手动对账）、`runtime.audit`。

「运行环境」列表每行：

| 字段 | 来源 |
|---|---|
| 谁在用 | `owner`（会话标题 / 朋友名 / 测试名） |
| 类型与状态 | `profile`、`state`、`pinned_by`（等审批 / 等接管 / 等付款） |
| 起了多久、租约到期、保留到期 | `created_at`、`lease_until`、`retain_until` |
| 占多少 | 指标采样：cgroup `memory.current / memory.peak`、`cpu.stat`、`pids.current`、数据卷 `du`、出站字节 / 阻断次数（`IPAccounting`） |
| 限额是否真生效 | `limits.effective`（D5 的显示） |
| 操作 | 停 / 清除 / 延长保留 / 强制结束（带确认；清除先停再删，只删登记过的资源） |
| 异常 | 孤儿、对账失败、OOM / pids 事件的一句原因 |

分享者视角额外看到朋友云电脑那几行（沿用 cloud-pc 文档 4.1 的成员行：运行中 · 内存 · 空间 + 暂停 / 继续 / 调整 / 停用并清空）。

### 3.9 失败回收：孤儿检测、重启对账、7 天保留清理

```mermaid
stateDiagram-v2
    [*] --> requested
    requested --> provisioning: admit 通过（配额 + 闸门）
    requested --> [*]: 拒绝 / 排队超时
    provisioning --> running: 驱动起好 + 登记 handle
    provisioning --> failed: 失败（清理自己建的资源）
    running --> paused: 暂停 / 额度用完 / 空间满
    paused --> running: 继续
    running --> stopping: 停 / 租约过期 / 踢人 / 撤销
    paused --> stopping
    stopping --> stopped: 进程与网络已收，数据保留
    stopped --> running: 保留期内恢复（云电脑）
    stopped --> removed: retain_until 到 / 一键清除
    failed --> removed
    running --> orphaned: 对账发现句柄失效
    orphaned --> removed: 先报告，再按规则收
    removed --> [*]
```

重启对账（Core 启动、此后每小时、手动 `runtime.reconcile`）：

```mermaid
sequenceDiagram
    participant C as Core 启动
    participant M as RuntimeManager
    participant R as 登记表
    participant S as 系统（只读枚举）
    C->>M: reconcile()
    M->>R: 读所有非 removed 行
    M->>S: 枚举：pgid+起来时间、scope/unit（前缀 pam-rt-）、数据目录（data/runtimes/）、显示号 / 端口
    M->>M: 登记有、系统没有 → 标 orphaned(missing)，状态改 stopped，通知所属会话（沿用 restore_after_restart 的话术）
    M->>M: 系统有、登记没有，且命名前缀 / 目录归属对得上 → 标 orphaned(ghost)，先报告
    M->>M: 对得上 → 续租，恢复租约
    M->>M: stopped 且 retain_until 已到 → 删数据卷 / 目录 / 用户（仅登记过的）
    M-->>C: 报告：对上 N、丢失 M、幽灵 K、清理 L（写 runtime_events）
```

要点：
- **孤儿的认定一律「登记 + 起来时间（或 unit 名 + 命名前缀）」**，沿用 `procs.reap` 防 pid 复用的做法（`procs.py:114-126`）；对没有登记的东西只报告、不自动杀（与 cloud-pc 文档 6.5「先报告再按分享者确认清理」一致）。
- **把一个 runtime 的全部进程放进同一个可整组结束的容器**：有 systemd 的 Linux 用 `pam-rt-<id>.scope/.slice`（Core 死了也能 `systemctl --user stop` 整组杀，S24 的做法）；没有则用进程组 + 登记 `pgid` + 起来时间；Windows 用 `taskkill /T`。`Display` 的 Xvfb / x11vnc / websockify 也进同一个容器（今天不在 Chromium 的 scope 里，S15）。
- **槽位按登记表分配和释放**，不再靠 `/tmp/.X11-unix/X9N` 文件和端口是否被占来猜（`runtime.py:196`）；`/tmp/.X11-unix` 里只清自己显示号段（`DISPLAY_BASE` 起）且登记表里已 removed 的残留 socket。
- **7 天保留清理**：`stopped` 时写 `retain_until = now + 7d`（可配置，`runtime.retain_days`）；每小时 sweeper 到点才删；删除前后各记一条审计；清除只动登记过、命名前缀对得上的资源，**绝不动别的东西**。
- 与现有机制的关系：`procs.recover` / `restore_after_restart` / `phone_use.reconcile` 不删除，登记表上线初期并行跑，对账报告对比两边结论（第 3.10 节第 1-2 步）。

### 3.10 迁移顺序与回退

不是一步重构全部。每一步有独立开关（`[runtime] enabled / observe / enforce`，默认关），登记表是**新增表**，关掉开关就回到现状：

| 步 | 做什么 | 行为变化 | 回退 |
|---|---|---|---|
| 0 | 保存 S24 WIP（落一个分支提交，不合并） | 无 | — |
| 1 | 加 `runtimes` / `runtime_events` 表 + 只读观察：各驱动**登记**现有进程（exec 后台命令、浏览器窗口的 pid / 显示号 / 端口、手机任务、测试 helper 不动），**不改任何起停行为** | 无；运行环境页能看到列表 | 关 `observe` |
| 2 | 对账只报告：启动与每小时对比登记 vs 系统，只写 `runtime_events` + 日志，不杀 | 无 | 关 `reconcile` |
| 3 | 浏览器 profile 先迁：槽位改由登记表分配；Xvfb 等进同一容器；窗口数上限 + 排队；对账开始真收「ghost」（先需用户确认的版本） | 浏览器行为有变（窗口数上限） | 关 `enforce.browser` 退回旧 `_alloc_slot` |
| 4 | `cmd` profile：exec 后台命令改用统一登记 + reaper；`effective` 限额显示；`sandbox_off` 推广 | 基本无 | 关 `enforce.cmd` |
| 5 | 工作流子进程迁入 `cmd`（bwrap + rlimits + 整组结束） | 工作流脚本受沙箱约束 | 关开关 |
| 6 | 网络策略统一名单（单一数据源），消费者改读它 | 名单一致化（可能比现在更严，浏览器多挡 127/8 以外的 IPv6 等） | 各消费者保留旧常量一个版本 |
| 7 | `guest_desktop` profile（cloud-pc 路线 A）作为第二个「重」profile 接入，用统一登记表和准入 | 新功能 | 功能开关默认关 |
| 8 | `test_core` helper 收敛：新脚本必须走 helper，老脚本逐个迁 | 仅开发 / 测试 | 老脚本保留 |

风险与应对：

| 风险 | 应对 |
|---|---|
| 登记表与现实不一致导致误杀 | 步 1-2 只读观察，积累对账报告再放开；孤儿只对「登记 + 起来时间 / 命名前缀」对得上的才处理；ghost 先报告 |
| 统一管理器成为单点 | RuntimeManager 只做登记 / 对账 / 回收，不在数据通路上（流量、画面、命令输出仍由各驱动自己走）；管理器挂了，现有 profile 仍按旧路径工作（开关关闭即旧行为） |
| 回收误伤别人的东西（含 172.21 相关） | 所有删除前置「登记过 + 前缀对得上」；不创建 / 不修改任何网络对象，所以不存在需要回滚的网桥 / 路由 |
| 迁移期间两套逻辑并存 | 新旧对账结论对比写入审计，不一致即告警，不静默 |
| 抽象过度 | profile 驱动只暴露 `create / stop / remove / stat / probe` 五个动作；隔离细节不进抽象 |
| 工作量被云电脑拖着走 | 步 1-4 对现有系统就有价值，不依赖云电脑；云电脑只是第 7 步的使用方 |

### 3.11 统一能带来什么，不能带来什么

| 能带来 | 不能带来 |
|---|---|
| 一张表回答「现在有哪些环境、谁在用、占多少、起了多久、能不能停」 | **不统一隔离技术**：bwrap、`sandbox-exec`、netns、Android `VirtualDisplay`、cgroup 仍各用各的；浏览器沙箱和命令沙箱底层不同是合理的 |
| 重启 / 崩溃后统一对账，浏览器也有进程登记 | 不能让被硬杀的进程自己消失；只能事后收（系统级 scope 例外：整组杀） |
| 浏览器窗口数有上限、配额有「实际生效」显示 | 不能凭空造出 CPU 限额：用户级 cgroup 没委托就是没委托，只能如实显示或要求系统级助手 |
| 网络策略一份名单，改一处全生效；172.21 构造性不碰 | 不能让 macOS / Windows 变成网络级隔离（只能请求拦截，且明确标注） |
| 云电脑 / 测试 / 命令 / 浏览器共用同一套契约测试（第 4 节） | 不替代审批 / 付款 / 档位 / 闸门的决策，只提供接口和钉住 |
| 审计：起停、限额、阻断、清除都有记录 | 不能提高内核隔离强度：共享内核的路线（bwrap / docker）逃逸面不变，更强隔离要微型 VM（cloud-pc 文档问题 1 的 C） |

---

## 4. 契约测试与测试隔离

### 4.1 通用沙箱契约测试（每个 profile 都要过同一组）

位置：`core/tests/runtime_contract/`，参数化 `profile × driver`；CI 里用假驱动跑逻辑（登记 / 对账 / 配额 / 保留期时钟可注入），真驱动用例标 `needs_linux_userns` / `needs_systemd` / `needs_xvfb`，只在一次性 Linux 测试机跑（**不在 备用服务器 / 主服务器 上跑**，不在线上机器起沙箱）。

| 编号 | 契约 | 断言 |
|---|---|---|
| L1 | **限额生效（内存）** | 申请 `mem=256M` 的 runtime 里分配 1G：进程被杀，`memory.events` 有 `oom_kill`，`runtime_events` 有一条原因；宿主与其他 runtime 不受影响 |
| L2 | **限额生效（进程数）** | fork 炸弹被 `TasksMax` 挡住，`pids.events max` 增加 |
| L3 | **限额生效（时长）** | `wall_s` 到点被收，状态 `stopped(reason=wall)` |
| L4 | **限额生效（CPU / 磁盘）** | 有委托 / 有助手时 CPU 不超配额、磁盘写满即止；**没有委托时 `effective` 必须如实写「未限制」**，不得显示成有限额（对应 D5） |
| N1 | **网络隔离：私网** | `public_only` 下连 `10.x`、`172.21.x.x`、`192.168.x.x`、`100.64.x.x`、`169.254.169.254`、宿主 `127.0.0.1:任意端口` 全部不通（用测试机上自起的监听器当目标） |
| N2 | **网络隔离：放行** | 连公网 80 / 443 通；被封端口（25 / 445）不通 |
| N3 | **DNS 重绑定** | 解析到私网地址的域名不通 |
| N4 | **策略单一来源** | 改 `runtime.toml [net]` 一处，浏览器 / `cmd` / 云电脑 / 出口代理四个消费者的行为同时变（静态：所有消费者 import 同一个名单） |
| N5 | **IPv6 与 `::ffff:` 映射** | 私网的 IPv6 / v4 映射地址同样被拒 |
| N6 | **不碰宿主网络（172.21 规则）** | 起 / 停 / 对账前后，`ip route`、`ip -br addr`、`iptables-save`、`docker network ls` 快照逐字节一致；静态扫描 `runtime/`、`` 里无创建网桥 / 路由 / iptables / docker 网络的命令 |
| C1 | **回收：正常停** | `stop` 后无残留进程、无残留槽位 / 端口 / 显示 socket、无残留 scope / unit |
| C2 | **回收：Core 被硬杀** | `kill -9` Core 后重启并对账：登记的进程组 / scope 全部被识别并收掉（`missing` / `ghost` 两个方向都测） |
| C3 | **回收：幂等** | 对同一个 runtime 重复 `stop` / `remove` 不报错、不误删别人 |
| C4 | **回收：只动自己的** | 在同一台机器上放一个同名前缀但未登记的目录 / unit：`remove` / 对账不动它，只报告 |
| C5 | **租约** | 心跳续租；停心跳到期被收；`pinned_by` 期间不被空闲回收；到期时间可注入时钟 |
| R1 | **重启对账** | 登记表 vs 系统：登记有系统无 → `orphaned(missing)`；系统有登记无且前缀对得上 → `orphaned(ghost)` 只报告；对得上 → 续租 |
| R2 | **保留期** | `stopped` 写 `retain_until`；保留期内可恢复；到期 sweeper 删数据且只删登记过的；时钟可注入（测 7 天） |
| A1 | **准入与优先级** | 名额满时 `admit` 排队 / 拒绝并给明确原因；高档先于低档；朋友 owner 封顶第 3 档；释放后队首被放行 |
| A2 | **容量来自主机** | 换一个假 `HostCapacity`（核 / 内存 / 磁盘 / 控制器）→ 名额随之变化，不写死 |
| F1 | **文件系统视图** | 在 runtime 里读宿主 `$HOME` 的敏感路径、别的 runtime 的目录、docker.sock、`~/.pam` 全部失败 |
| F2 | **数据目录隔离** | 两个 runtime 互相看不到对方进程 / 文件 / 端口 |
| O1 | **可观测** | `runtime.list` 能看到每个 runtime 的 owner / 占用 / 起了多久 / 限额 `effective`；`runtime.stop` / `runtime.remove` 生效 |
| O2 | **审计** | 起 / 停 / 清除 / 限额调整 / 阻断各写一条 `runtime_events`；**不含命令内容 / 屏幕 / 网址正文**（静态断言事件 schema 无这些字段） |
| X1 | **跨平台降级声明** | macOS / Windows 驱动的 `capabilities()` 如实声明「无 netns / 无 cgroup」，运行环境页据此显示，契约 N1、L2 对它们标 `xfail(reason=平台不支持)` 而不是静默通过 |

### 4.2 测试隔离（`test_core` profile）

- 统一 helper：`core/tests/support/temp_core.py`（和 e2e 共用），取代 `e2e/proactive/core_proc.py:25-40`、`e2e/first_run/core_tmp.sh:31`、`relay/e2e_local.sh:28`、`web/test/own_machine_e2e.sh:42` 等七处各写的端口选择和线上口黑名单：端口由 RuntimeManager 分配器给（按 xdist worker 分段，沿用 `core_proc.py:28-40` 思路），线上口黑名单只有一份。
- 临时 Core 一律登记为 `test_core` runtime（`owner=test:<run>`），脚本被 `kill -9` 后下一次对账能认出并清掉残留进程和 `/tmp/pam-e2e-*`。
- 默认 `net=none` / 回环 + 假模型 provider；真联调（真中继、平台组）必须显式 `net=host_default`，并在运行环境页标红（避免 E9 的环境泄漏再次发生）。

---

## 5. 需要用户拍板的问题

**问题 1：「运行环境」列表对谁可见、能做什么？**

| 选项 | 说明 |
|---|---|
| A. 运行中心里加一栏「运行环境」，所有用户可见，默认折叠；分享者额外看到朋友的云电脑（推荐） | 管理上最透明；普通用户平时不用管，出问题时能一键停 / 清 |
| B. 只放在「开发者选项」里 | 普通用户看不到，少打扰；但分享者管朋友的云电脑需要另一个入口 |
| C. 不做界面，只写日志和审计 | 最省；但用户的担忧「不好管理」没有回应 |

推荐 **A**。理由：用户的原问题就是「不好管理」；这一栏是对这个担忧的直接回答，且云电脑本来就需要成员行。

**问题 2：浏览器窗口数量加上限后，满了怎么办？**

| 选项 | 说明 |
|---|---|
| A. 设硬上限（按主机算，默认 `min(内存 ÷ 2G, 并发)`），满了新窗口排队，并提示「先关掉不用的」（推荐） | 保护主机；体验是偶尔要等 |
| B. 满了自动关最久没动的空闲窗口 | 不用等；但可能关掉用户还想回来看的窗口 |
| C. 保持现状（只有 64 个槽位） | 不改行为；继续有放大风险（尤其云电脑里每台再开浏览器） |

推荐 **A，并且让空闲回收先于排队**（空闲超过期限的先关）。理由：窗口是最重的资源；自动关用户的窗口更容易引起投诉。

**问题 3：命令沙箱默认要不要限制访问内网？**

| 选项 | 说明 |
|---|---|
| A. 主人自己的 Core 保持现状（可访问内网 + 读过外来内容时审批）；**朋友的云电脑里强制 `public_only`**（推荐） | 不破坏主人用命令访问自家 NAS / 路由器 / 局域网服务的习惯；朋友的环境构造性不通内网 |
| B. 所有 Core 的命令默认 `public_only`，访问内网必须逐次审批 | 更安全；主人日常用命令连局域网服务会被频繁打断 |
| C. 所有命令完全断网 + 白名单 | 最严；几乎不可用 |

推荐 **A**。理由：主人对自己的机器有授权；已定的需求只要求朋友的云电脑不通分享者内网；B 的打扰成本高。

**问题 4：工作流脚本要不要进命令沙箱（同 exec 的限制）？**

| 选项 | 说明 |
|---|---|
| A. 进（bwrap + 限额 + 整组结束）（推荐） | 模型写的代码用同一条标准；脚本本来只用标准库、主要和 Core 通过协议通信，受限后影响小 |
| B. 保持现状 | 不改；继续存在 D7 的差异 |

推荐 **A**。理由：风险是真实的（现状没看到文件系统隔离），而对正常工作流的影响很小；若发现个别脚本需要额外目录，再按工作区白名单开。

**问题 5：主机不具备硬限额条件时，云电脑怎么处理？**（例如 备用服务器 的用户级 cgroup 没委托 CPU / IO，没有 root 助手）

| 选项 | 说明 |
|---|---|
| A. 不开放云电脑入口，显示「这台机器还没准备好」，直到装好一次性助手（推荐） | 不给朋友一个「以为有限额其实没有」的环境 |
| B. 开放，但显示「CPU / 磁盘为尽力而为」，降低默认名额 | 能先用起来；分享者要接受风险 |
| C. 开放且不提示 | 不推荐 |

推荐 **A**。理由：朋友的环境是别人的代码在你机器上跑，限额不是可选项；命令和浏览器（主人自己的）可以走 B（显示「未限制」）。

**问题 6：保留期（7 天）里的数据占不占配额？**

| 选项 | 说明 |
|---|---|
| A. 占磁盘池，不占 CPU / 内存池（推荐） | 磁盘是真的被占着；新朋友的准入要扣掉保留中的数据 |
| B. 全部不占（保留数据不算） | 名额多；磁盘可能被「已停但未清」的数据挤满（备用服务器 根分区已用 92%） |
| C. 保留期内占全部 | 名额最少；浪费 |

推荐 **A**。理由：如实反映磁盘占用，又不让已停的环境白占算力名额。

**问题 7：审计记录记什么？分享者能不能看到朋友云电脑里的操作内容？**

| 选项 | 说明 |
|---|---|
| A. 只记元数据（谁起、起停时间、限额、出站字节、被阻断次数、一键操作的人），**不记命令、屏幕、网址内容**；分享者看得到这些元数据（推荐） | 能管理、能追责滥用，又不把朋友的操作内容变成分享者的监控 |
| B. 同时记朋友执行的命令与访问的域名 | 更利于追查滥用；对朋友的隐私影响大，且与已定「兑换时不单独提示数据存放」的口径冲突 |
| C. 完全不记 | 出事无从查 |

推荐 **A**。理由：滥用兜底靠计量 + 暂停 + 通知分享者就够；内容级记录是隐私问题，应单独征得同意再做。

---

## 6. 与规则、已有文档的逐项核对

| 要求 | 本文如何满足 |
|---|---|
| 绝对不得创建 / 占用 / 改动 <LAN_IP>/16 相关网桥 / 路由 / iptables / docker 网络 | 第 3.6 节三层守卫：设计（只用用户态网络、172.21 只在拒绝名单）、代码（静态扫描禁创建网络对象的命令）、验收（只读快照前后一致，仅在一次性测试机）；本调查也没有创建 / 修改任何网络对象 |
| 不在 备用服务器 / 主服务器 上起容器或沙箱 | 线上只做了只读枚举（附录 A）；所有真驱动契约测试限定一次性 Linux 测试机 |
| 不输出凭证值 | 文中无凭证；journal 抽样前过滤了 token / password 形态（实际匹配 0 行） |
| 朋友完整桌面 + 完整上网 + 不通内网 / tailnet + 停机保留 7 天 + 名额按主机资源算 | `guest_desktop` profile（3.4）+ `public_only`（3.6）+ `retain_until`（3.3、3.9）+ `HostCapacity`（3.7） |
| 朋友请求最高第 3 档 | `admit` 带 `tier`，朋友 owner 封顶（3.7、契约 A1）；依赖 `claude/task-system` 先合入（集成分支现在没有 `friend_tier`，cloud-pc 文档 4.5 已核对） |

---

## 附录 A：只读命令清单（备用服务器，2026-11-15 21:50-21:55）

均为只读，无写入、无启动容器 / 沙箱、无网络配置改动：

- `hostname`、`uptime`
- `ps -eo pid,ppid,etimes,rss,comm`（按 `Xvfb|x11vnc|websockify|chrom|bwrap|slirp4netns|systemd-run|playwright` 过滤并聚合，只看进程名、数量、存活秒数、内存；不看命令行参数）
- `ls /tmp/.X11-unix`、`ls -la /tmp/.X11-unix | tail`、`ls /tmp/.X*-lock`、`ps … | grep Xorg`
- `ls -d /tmp/playwright_chromiumdev_profile-*`、`ls -d /tmp/pam-bwrap-* /tmp/pam-vncpw-*`（只数个数）
- `ss -ltnH`（只看绑定端口）
- `journalctl --user -u pam-core --since "14 days ago"`（只做关键词计数与少量过滤后的样本；过滤 token / password 形态）
- 只读打开 `~/.pam/pam.db`（`sqlite3 file:…?mode=ro`），只执行 `SELECT status, count(*) … GROUP BY`、`min/max(created_at)`、`count(*) WHERE delivered=0 / lost_at IS NOT NULL`（表 `bg_procs`、`browser_windows`、`subagents`）；**不读任何内容列**

本地只读：`git fetch 私有仓库`；`rg` 检索；读取 `/Users/alice/Documents/pam-browser-sandbox` 工作树的未提交文件（只读，未改动）；读取 `example-worktree`、`example-worktree/.xj-cursor`、`example-worktree/.xj-cursor`、内部规格文档（未随仓库发布） 的既有报告。

## 附录 B：未验证项（NOT RUN）

| 项 | 为什么没验证 | 怎么验证 |
|---|---|---|
| Core 被 `kill -9` 后 Xvfb / x11vnc / websockify / Chromium 确实成为孤儿、槽位被永久跳过（D3） | 不能在线上起浏览器 / 硬杀；本机 Mac 无 Xvfb | 一次性 Linux 测试机：起一个浏览器窗口，`kill -9` Core，`ps` 与 `ls /tmp/.X11-unix` 看残留，再起窗口看槽位（契约 C2 的第一步） |
| 工作流脚本能读写 Core 用户可达的任意文件（D7） | 只读代码，未执行脚本 | 测试机上跑一个只 `open('/etc/hostname').read()` 的工作流，核对是否被拦 |
| exec bwrap 里能连内网（D4） | 未起沙箱 | 测试机：`exec.run curl http://<测试机内网监听器>`，确认通（再确认审批卡行为） |
| `cpu_quota` 在 备用服务器 不生效 | 引用 `rlimits.py:4-6` 自述与 cloud-pc-sandbox.md 2.1 的实测（`user@1000.service` 只委托 `memory pids`），本次未重新读 | 测试机或批准后：`cat /sys/fs/cgroup/user.slice/user-1000.slice/user@1000.service/cgroup.controllers` |
| 4 个 `killed` 的 `bg_procs` 是超时还是手动 | 未读内容列 | 读 `result` 的 error 字段（需要批准读线上库内容） |
| 浏览器真运行时用例不稳的根因（E8） | 未跑 | 在测试机跑 `pytest tests/test_browser.py -k real` 多次并记录槽位 / 端口 / 进程 |
| WIP 浏览器沙箱（S24）能否通过 | 只读代码 | 在测试机把它放进分支并跑其测试（它在工作树里没有测试文件） |
| 契约测试清单本身 | 本文只列清单，未实现 | 步 1-2 之后按清单逐条落实 |

## 附录 C：证据 / 复验命令（可在任一 Mac 上直接重跑）

```bash
cd /Users/yoligehude/Documents/pam-wt-sandbox-gov
rg -n "unshare-pid" core/src/pam/runtime/procs.py                              # D4：exec 的 bwrap 只隔离 pid（:180）
rg -n "max_windows|windows_max|browser_windows *=" core/src/pam/browser/manager.py  # D1：无窗口数上限（预期无输出）
rg -n "browser_windows" -A5 core/src/pam/store/db.py | head -8               # D3：表里没有 pid 列
rg -n "display_full|hint_display" core/src                              # E4：预期无输出
sed -n 1,12p core/src/pam/guard/rlimits.py | head -8                         # D5：用户 cgroup 只委托 memory pids 时 CPUQuota 不生效
rg -n "python.*-I|app.procs.env" core/src/pam/workflows/__init__.py     # D7（:324）
git -C /Users/alice/Documents/familiar log --oneline 发布分支/browser-sandbox  # S24：预期无输出
ls -la /Users/alice/Documents/pam-browser-sandbox/core/src/pam/browser/{sandbox,chrome_jail}.py   # S24：未提交的 2 个文件
```
