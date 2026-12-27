# 云电脑（切分沙箱）：隔离路线与方案

状态：方案（第二版，已吸收用户 11-15 21:4x 的回答），未开工；本文只做只读调查和设计，不含产品代码改动。第一版的调查与路线对比保留，改写和新增的部分见第 0 节与新增的各节。基线：`gitee/release/0.3.9.3-next`（`8eca2ec1b`）；daheng 现状为 2026-11-15 晚间只读 ssh 所得（命令见附录 A，没有起任何容器 / 沙箱、没有改任何网络配置；heyi 按 `leases.yaml` 的「heyi 不访问」只引用历史记录，没有重新连）。

需求出处：`~/Documents/pam-muse-ref/status/batch-release/CLOUD-PC.md`（11-12 18:50，用户已对齐）：朋友除了用分享者的算力，还能从分享者的服务器上分到一台隔离的云电脑，只有手机的人也能用；每台一个独立 Core；默认 2 核、4 G 内存、20 G 磁盘；朋友得到完整的 Familiar（聊天、记忆、目标、定时任务、执行命令、云浏览器）；入口在现有「分享算力」里。用户 11-15 又定：朋友的请求最高第 3 档，不得占用分享者本机 1、2 档。

> **后补（用户决定 26）**：朋友可以在云电脑里自己 apt 安装软件。下文第 266、382、480、737 行等处「朋友没有 root、不能 apt」是这条决定之前的推荐，**已被它取代**；这会改变隔离路线的取舍（路线 A 没有 root 做不到、路线 B 的 root 要进用户命名空间），路线本身按决定 25 等「任务管理器 / 运行环境」设计定稿后再选。

---

## 0. 第一条硬约束：172.21.0.0/16 千万不能用

用户原话（11-15）：「172.21 千万不能用，干什么都不要乱用这个」。这一条排在本文所有内容之前，适用于**整个方案、实现步骤、测试、脚本、部署、运维手册**：

1. **绝对不得创建、占用、修改（包括「探测式修改」）与 `172.21.0.0/16` 相关的任何东西**：网桥、veth、路由、地址、iptables / nft 规则、docker 网络、docker 守护配置里的 `default-address-pools` / `bip` / `fixed-cidr`、compose 里的网络段。
2. **不向 172.21 的任何地址发探测流量**（不 ping、不 curl、不 nc、不扫描）。
3. **只读核对也要在动手前把命令逐条列出来，并且只用只读命令**（白名单见下）；核对结果出现重叠、覆盖、读不到、无法确认，一律停手（fail-closed），不创建、不修改、不重启，只报告。
4. **方案选型服从它**：路线 A 在宿主上不创建任何网络对象；路线 B（docker）只允许 `--network none`，**不得**新建 docker 网络、不得改 `daemon.json`、不得重启 docker（理由见第三个问题回答与第 9 节）。
5. 这一条由**守卫检查和测试**强制（第 13 节）：脚本、配置、unit、测试里出现 172.21 相关的写操作，或 docker 的 `default-address-pools` / `--subnet` 之类参数，CI 直接失败；运行时创建前后还要拍网络快照对比。
6. 文档里唯一会出现「172.16.0.0/12」这类**覆盖** 172.21 的字符串的地方，是云电脑**自己的私有网络命名空间里的「拒绝」规则**（`browser/runtime.py:35` 的 `PRIVATE_NETS` 已经在线上这样用）。它不是在宿主上创建或修改路由，作用是不让朋友的进程连到分享者的内网。这一点按「千万不能用」的字面最严格读法仍需要你确认（第 12 节问题 2），第 13.3 节给了防止它误跑到宿主上的运行时断言。

**只读核对命令白名单**（动手前在宿主上依次运行，全部不写任何东西；本次调查实际用的就是这些，见附录 A）：

| 目的 | 命令（只读） |
|---|---|
| 路由表 | `ip -4 route show table all`、`ip -br addr`、`ip -br link` |
| docker 现有网络与网段 | `docker info`、`docker network ls`、`docker network inspect -f '{{.Name}} {{range .IPAM.Config}}{{.Subnet}} {{end}}' <网络 id>` |
| 防火墙现状 | `sudo -n iptables -S`、`sudo -n iptables -t nat -S`、`sudo -n nft list ruleset`（仅列出） |
| 监听与转发开关 | `ss -ltnH`、`sysctl net.ipv4.ip_forward`（不带 `-w`） |
| docker 守护配置 | 读 `/etc/docker/daemon.json`（只看键名和池配置，不改） |
| 网络命名空间 | `ip netns list` |

不在白名单里的命令一律不得出现在检查脚本里：任何带 `add / del / delete / replace / flush / set / change`（`ip`）、`-A / -I / -D / -F / -X / -N / -P`（iptables）、`sysctl -w`、`docker network create / connect / disconnect / rm / prune`、`systemctl restart docker`、`docker run` 时带 `--network` 且值不是 `none` 的命令。

### 0.1 用户已定（11-15）

| 项 | 决定 | 对方案的影响 |
|---|---|---|
| 网络 | 朋友的云电脑**完整上网**，但**不通分享者的内网和 tailnet** | 要求全 TCP / UDP 出站：路线 A 用用户态网络 + 私有 netns 里的拒绝规则满足；路线 B 的 `--network none` + 代理**只有 HTTP(S)**，满足不了（第 3.5 节） |
| 撤销 / 到期 / 踢人 | **停机保留 7 天，再清** | 状态机和清理（第 6.5 节）；磁盘要为保留期内的数据留余量 |
| 桌面 | **完整桌面**：桌面环境、窗口、文件、浏览器、终端，经 VNC / noVNC 呈现，像一台电脑 | 新增第 4.6 节；资源下限提高；不再只是云浏览器画面 |
| sudo | 接受**一次性 sudo 装助手**，**允许在 daheng 新建独立用户** | 第 6.1 节；落地前仍按 `leases.yaml` 流程通知调度 |
| 名额 | **根据用户主机设备来定**：由分享者那台主机的实际资源（CPU 核数、内存、磁盘余量、GPU / 显存、网络带宽）算能同时开几台、每台给多少 | 不再是固定「每成员 1 台、总 3 台」；第 4.7 节给公式 |
| 172.21 | 千万不能用 | 本节第一条硬约束 + 第 13 节守卫 |
| 此前已定 | 每台默认 2 核 / 4 G / 20 G；朋友得到完整 Familiar；朋友请求最高第 3 档（`CLOUD-PC.md`、用户 11-15） | 沿用；其中「默认 2 核 / 4 G / 20 G」现在只是起点，实际值按主机资源算（第 4.7 节） |

### 0.2 结论

1. **「为什么不用 docker」的真相**：没有「完全不要用 docker」这条规则。真正存在的是一条**窄规则**：`172.21.0.0/16` 保留（UniVPN 网段），容器网络操作前必须只读核对，有重叠或无法确认就停手；另有一条**部署风格**：Core 自己用 systemd user unit，不用 docker / compose 部署。台账把两条缩写成「不用 docker」，`CLOUD-PC.md` 又写成「不使用 Docker 网络」，越传越宽。详见第 1 节。用户现在把这条窄规则升级成了「干什么都不要乱用 172.21」，所以任何要新建 docker 网络的做法都被排除（第 9 节）。
2. **前一轮说「原型用 docker 与规则冲突」说重了**：11-11 原型用默认桥接 `172.17.0.0/16`，不在保留段里。原型真正的问题是别的（第 2.3 节）。
3. **仍推荐路线 A：独立 Core 进程 + 每台一个低权限系统用户 + systemd 系统级 cgroup 限额 + 已有的 bwrap + 用户态出站网络（slirp4netns）**，不建任何网桥。新增的理由：用户已定「完整上网」，docker 在不建网络（`--network none`）时只能走 HTTP 代理，**满足不了**；要满足就得新建网络，而新建网络恰恰是 172.21 硬约束最不想要的事。docker 的优点（起得快、限额省事、镜像分发、快照）是真的，第 3.5 节和第三节「三个问题的回答」里都如实写了。
4. **完整桌面**用现成零件拼：Xvfb + 轻量窗口管理 / 桌面（XFCE）+ x11vnc + 已有的 websockify / noVNC / `vnc.html`，全部跑在朋友自己的低权限用户和私有网络里，端口只在沙箱内部回环上，不占宿主任何端口（第 4.6 节）。
5. **名额按主机资源推算**：池子 = 主机资源按比例划出一部分，每台配额从池子里扣，名额 = 各项资源和模型并发名额里最紧的那一项（第 4.7 节）。daheng 当前算出来是 4 台，最紧的是模型并发名额，其次是磁盘。
6. **仍需用户拍板**：第 12 节 6 个问题（原 8 个里的 5 个已由用户回答）。

---

## 三个问题的回答（大白话）

### (1)「用 docker 是不是会更简单？」

**一部分更简单，一部分并不。** 先说 docker 确实省事的地方：

- **起一个隔离环境**：一条 `docker run` 就有独立的文件系统、进程空间；我们自己做要写启动器、建用户、挂载。
- **CPU / 内存 / 进程数限额**：`--cpus --memory --pids-limit` 一行参数；我们自己要写 systemd 的限额配置。
- **镜像分发**：`docker build` 一次，到处 `docker run`，依赖和桌面软件都打在镜像里；我们自己要做一个只读的根文件系统目录并分发。
- **快照 / 回滚**：`docker commit`、重建容器很顺手。

代价（每一条都有证据，细节在第 2、3、9 节）：

1. **网络是大头。** docker 默认桥接会占一个网段，而 172.21 绝对不能碰：
   - 不新建网络就只能 `--network none`，再配一个宿主侧出站代理——这样容器里**只能走 HTTP / HTTPS**，ssh、`git@`、裸 TCP / UDP 都不通，**满足不了你定的「完整上网」**。
   - 想要完整上网就得新建一个自定义网络，并设 `default-address-pools` 或每次显式 `--subnet` 避开 172.21：改 `default-address-pools` 要**改 docker 守护配置并重启 docker**，而 daheng 上 `Live Restore Enabled: false`，重启会把现在在跑的 26 个容器（别的生产服务）全部停掉。这属于「动容器网络」，要先只读核对，而且直接撞上「千万不能用 172.21」。显式 `--subnet` 虽然不用重启，但每台机器的空闲网段不同，要自己写选段逻辑和放行 / 丢弃规则（要改宿主防火墙）。
2. **Core 要进 `docker` 组，等于宿主 root。** 朋友一旦从容器里逃出来，拿到的是 root，不是普通用户。daheng 的 `ai` 就在 docker 组。
3. **嵌套内层沙箱要放松或关掉**（见下面「(2)」）。
4. **磁盘配额 docker 也没有现成的。** daheng 是 ext4 单分区；docker 的磁盘配额要 overlay2 + xfs 配额，这里用不了，得自己做定长卷——和路线 A 一样的工作量。
5. **完整桌面要把桌面环境装进镜像，体积大。** 现成桌面镜像压缩后 1–2 GB（`~/Documents/pam-muse-ref/docs/cloudpc-oss.md:33`：webtop ubuntu-kde 约 1.74 GB，chromium 约 1.11 GB）；路线 A 的桌面软件做成一份只读根目录，所有云电脑共用，每台只多出自己的数据。
6. **只支持 Linux 分享者。** Mac / Windows 要 Docker Desktop 的虚拟机，体验和资源完全不同。路线 A 同样只支持 Linux。

所以：**docker 在「起、限额、镜像、快照」上更省事，在「网络、权限、完整上网、嵌套沙箱」上反而更麻烦；而网络和 172.21 正好是你最看重的。** 两条路线的并排对比（含操作步骤数）见第 3.5 节。

### (2)「什么是内层沙箱？」

Familiar 的 Core 本来就**不让「朋友 / 模型要执行的命令」和「云浏览器」直接在 Core 所在的环境里跑**，而是各自放进一个更小的沙箱里（技术上叫 bwrap / bubblewrap，一个轻量的隔离小盒子）：

- 命令沙箱（`procs.py` 的 `bwrap_argv`）：命令只能写工作区和临时目录，看不到凭证文件、看不到 Core 自己的数据，也杀不了 Core；
- 资源限额（`rlimits.py`）：这条命令最多吃多少内存、多少进程；
- 浏览器沙箱（`browser/runtime.py`）：Chromium 在自己的小盒子里，**有独立的网络**，只能出公网，连局域网和宿主本机的服务都不通。

现在「云电脑」本身也要隔离。**如果云电脑本身又是一个 docker 容器，那么 Core 在容器里再起这些小盒子，就是「沙箱里套沙箱」：外层是容器（云电脑），内层是 Core 自己的命令沙箱和浏览器沙箱。** 问题在于：小盒子（bwrap）要用到 Linux 的「用户命名空间」「挂载」等权限，而 docker 默认的安全限制（seccomp、AppArmor）会挡住这些操作（已知行为，本次不能起容器所以没有实测）。要让内层跑起来只有两条路：放松容器的安全限制，或者把内层沙箱关掉。**放松就削弱了外层；关掉就只剩外层一道墙**，这正是 11-11 原型里发生的事：镜像里根本没有 bwrap，朋友的命令和浏览器直接跑不起来。

路线 A 里外层不是容器，是「低权限用户 + 系统级资源限额 + 精简的文件系统 + 私有网络」，没有 docker 那套默认限制挡着，内层沙箱可以照常再起，两道墙都在（嵌套能否成立还需在测试机上验证，见附录 B）。

### (3)「如果不用沙箱，是不是会不好管理？」

**会，而且不安全。** 没有隔离就意味着：

- **没有资源上限**：朋友把 CPU、磁盘、进程数耗尽，受害的是分享者自己的机器（daheng 的根分区本来就 92%）；
- **看得到别的文件**：同一个用户下，朋友的命令能读到分享者的目录、密钥；
- **无法干净地「停机、保留 7 天、清除」**：数据混在分享者的目录里，没有边界，删不干净也恢复不了；
- **难以审计和限速**：分不清哪些进程、哪些流量是朋友的。

所以**要有隔离**。但隔离不一定要重：路线 A 就是「每台一个独立低权限用户 + systemd / cgroup 资源限额 + 命名空间」。管理上反而很简单：**一台云电脑 = 一个用户 + 一个数据卷 + 一个 unit**，停机就是停 unit，保留 7 天就是留着数据卷，清除就是「删用户 + 删数据卷」一个命令。路线 B（docker）管理上也不难，但多了一个共用的 docker 守护进程（daheng 上有 26 个在跑的别的容器）和一个宿主侧出站代理要维护。

---

## 1. 「为什么不用 docker」：证据

### 1.1 规则来源与原话

| # | 出处（文件:行） | 原话 | 范围 | 时间 / 谁 |
|---|---|---|---|---|
| R1 | `/Users/yoligehude/Desktop/all/_platforms/devices/inventory.yaml:291`（daheng 条目 notes） | 「保留段 172.21.0.0/16 是 UniVPN，Docker 禁止占用。」 | **窄**：地址段 + 原因 | 文件改于 09-29 14:41；09-28 22:24 的会话已读到这行，所以不晚于 09-28（推断：设备台账，由用户的调度会话维护，无法从仓库确认是谁敲下的） |
| R2 | `/Users/yoligehude/Desktop/all/_platforms/devices/gpu/leases.yaml:33`（`rules:`） | 「容器网络禁止占用 172.21.0.0/16。」 | **窄**：容器网络 | 同上；文件最后改于 11-10 |
| R3 | `/Users/yoligehude/.codex/AGENTS.md:72-76`（全局规则「容器网络保留网段」，同步到 `/Users/yoligehude/CLAUDE.md`） | 「`172.21.0.0/16` 保留给其他服务。任何未来的 Docker、Docker Compose、Podman 或 Kubernetes 容器网络操作均不得分配、使用、覆盖路由到或以其他方式影响该网段……新建或修改任何容器网络……前，必须先进行只读检查：宿主机路由表，以及相关容器运行时中现有网络及其 IPAM/路由配置。检查结果显示与 172.21.0.0/16 重叠、覆盖、不可确认……必须 fail-closed……」「容器网络变更须保留最小回滚……仅可回滚本次操作新建且可明确归属的资源」 | **窄**：把 R1/R2 升级成全局规则；写的是「容器网络操作**前先检查**」，明确预期以后会有容器 | 不早于 06-16（`AGENTS.md.bak.20260616T160904Z` 里没有），不晚于 10-29 11:35（文件时间） |
| R4 | `.kiro/specs/personal-ai-muse/design.md:523`（§12 部署与网络；`CLOUD-PC.md:32` 写成「第 9 节」，实际 §9 是账号体系，引用有误） | 「网络：只监听 tailnet 地址，不开公网端口。**不使用 Docker 网络。如果后续要用容器，按全局规则先做只读检查，不得触及 172.21.0.0/16。**」 | 对象是 **Core 自己的部署**；同一句后半段明说「以后要用容器就先检查」 | 随仓库初始导入（`ac4039905`，10-28）进来，作者 Yoli（仓库提交者） |
| R5 | `.kiro/specs/personal-ai-muse/retro.md:40`（G18） | 「不在 yoli-server-2 上跑 `docker compose up`：本地 compose 与线上漂移，`up -d caddy` 经 depends_on 连带重建 pg/redis 致停摆」→「部署层：Core 用 systemd user unit + 可重跑 deploy 脚本……不在线上 compose up」 | **部署风格**：针对 compose 编排漂移，不是针对容器隔离 | 来自 gugugaga 旧项目的事故（commit `4526b70`），经 retro 总结进设计 |
| R6 | `DECISIONS_AND_BOUNDARIES.md`（继承的仍有效基线与红线：云端部署 systemd 不用 docker）；`core/scripts/deploy_core.sh:10`；`core/scripts/install_browser_linux.sh:3`；`relay/share/DEPLOY.md:10`；`ops/ha_env.sh:44` | 「云端部署用 systemd user unit + 可重跑脚本，**不用 docker**，不碰 172.21.0.0/16，不占 GPU」；「不碰 docker 网络」；「不动容器网络（不涉及 172.21.0.0/16）」 | 各自说的是**这个脚本 / 这次部署**不用 docker、不碰网络 | 初始导入（10-28）与之后各脚本提交；写法是 R4/R5 的缩写 |
| R7 | `~/Documents/pam-muse-ref/product/sources/recovered/oss-00-落地规划.md:128` | 「云主机上不套 Docker：……Familiar 现有部署也是 systemd 直接跑，账本『不用 docker』这条保持不变。隔离由每人一台虚拟机提供。」 | 针对**官方云平台**（每人一台虚拟机）的规划，不是分享沙箱 | 11 月初的平台规划 |

补充：

- R3 的「172.21.0.0/16 是什么」有两层证据。一是 R1 自己说是 UniVPN；二是 Mac 本机 `ifconfig` 里 VPN 点对点接口地址是 `172.21.29.x`，daheng 的 Core 日志里 Mac 以 `172.21.29.31` 经 `route=lan` 连进来（`pam-muse-ref/status/mvp-core/core_bc-67c37ebc/journal-2200-2250.txt:248`）。也就是说**daheng 回给 VPN 客户端的包要走 `172.21.0.0/16`**；如果 daheng 上有一个 docker 网桥占了这个段，内核路由会把回包送进网桥，Mac 的 ssh / 连接就断了。这才是这条规则的真实机制（推断：机制是推断，两端地址是实测记录）。
- 这个风险不是假设：docker 的默认地址池是 `172.17.0.0/16` 起往后每次一个 `/16`。daheng 现在已用 17、18、19、20、22、30、31，**下一个空闲的正好是 `172.21.0.0/16`**（见 2.1），任何不带 `--subnet` 的 `docker network create` / `compose up` 都会拿它（推断：依据 docker 默认地址池行为，没有实际创建网络验证）。heyi 上这个段更是早就被 `sub2api_sub2api-network` 占了（`~/.claude/file-history/828d535d-53bb-4523-bc7f-d3e545be7797/91bd08cf6edb34f3@v5:83`，当时的只读检查记录）。所以规则要求「先核对、有重叠就停」。

### 1.2 窄规则还是宽规则

**窄规则。** 证据：

1. 规则原文（R1、R2、R3）每一条的宾语都是「172.21.0.0/16 这个网段」或「容器网络操作」，原因都是「这个段是 UniVPN」。
2. R3 写的是「**任何未来的** Docker、Compose、Podman 或 Kubernetes 容器网络操作」要先检查——预期以后会用容器。R4 同句后半「如果后续要用容器，按全局规则先做只读检查」同样是放行 + 加前置检查。
3. 宽的说法（R5、R6、R7）都有各自的范围：Core 自己怎么部署（systemd，不用 compose）、官方云平台怎么隔离（每人一台虚拟机）。它们从没讨论过「分享者把自己的服务器切给朋友」这种用途。
4. 仓库里其他地方并没有禁用 docker：`core/scripts/detect_engines.sh` 检测停着的 docker 容器（commit `d0c8ec548`），`docs/cloudpc-oss.md` 调研的候选云电脑镜像全是 docker，`docs/cloud-desktop-gap.md:135` 把「每用户一个容器（docker 已装）」列为选项，11-11 的原型也在 daheng 上真实跑通过（`phone-only.md:48`）。

结论：**不是「不能用 docker」，而是「容器网络不能占 172.21.0.0/16，动之前先只读检查，有疑问就停」。** 「不使用 Docker 网络」按字面是 R4 对 Core 部署的写法；按字面读，`--network none` / `--network host`（不新建 docker 网络）也不算违反，但这两者各有别的问题（第 4 节）。

---

## 2. 现有环境（只读）

### 2.1 daheng（2026-11-15 晚，只读 ssh；附录 A 有命令）

| 项 | 实测 | 对方案的意义 |
|---|---|---|
| 系统 | Ubuntu 22.04.5，内核 6.8.0-138，systemd 249，128 核，内存 1133 G（在用约 77 G） | 够；systemd 249 支持本文用到的所有属性 |
| 根分区 | ext4，3.5 T，**已用 92%，剩 290 G**（`CLOUD-PC.md:30` 写的是 449 G，已变）；无 quota 特性；单分区，docker / 家目录 / `/tmp` 同盘 | 没有文件系统级磁盘配额（docker `--storage-opt size` 也要 xfs + pquota，这里用不了）；磁盘配额要另想办法（第 6.4 节） |
| docker | 28.3.2，**rootful**，overlay2，运行时 runc + nvidia；51 个容器（26 个在跑，大多是 sub2api / dify / litellm / gpustack 等别的服务）；镜像 347 G（238 G 可回收）；**已有 `familiar-guest:1`（476 MB，11-11 原型留下的），当前没有客座容器** | docker 是现成可用的；但这个 daemon 是生产服务共用的 |
| 网络 | 默认路由 `192.168.199.254` 经 `ens10f0np0`；局域网 `192.168.199.0/24`；tailnet `100.118.107.41`；docker 网桥：`docker0 172.17/16`、`172.18/16`、`172.19/16`、`172.20/16`、`172.22.0.0/28`、`172.30.0.0/24`、`172.31.0.0/24`、`10.240.0.0/16`；**路由表里没有 172.21**；`ip_forward=1` | 172.21 现在空着，所以「下一个自动分配」就是它（见 1.1） |
| 防火墙 | `FORWARD` 策略 DROP，但 `DOCKER-FORWARD` 对 `docker0` 和各网桥 `-i <br> -j ACCEPT`（任意出口）；`DOCKER-USER` 链**为空**；`INPUT` 策略 **ACCEPT**；`POSTROUTING` 对各网桥 MASQUERADE；另有 `ts-forward`、`1PANEL_*` 链 | 默认桥接下的容器能转发到局域网和 tailnet，也能连宿主绑在 `0.0.0.0` / 局域网 / tailnet 地址上的服务（INPUT 全放行）。这是从规则读出来的推断，没有真的起容器连一次 |
| 宿主监听 | 40 个在 `127.0.0.1`，14 个 `0.0.0.0`，7 个 `[::]`，2 个 tailnet 地址，1 个局域网地址 | 容器碰不到 127.0.0.1 上的，但 0.0.0.0 / tailnet / 局域网地址上的碰得到（Core 就监听 `127.0.0.1` + tailnet） |
| cgroup | v2；系统级 `system.slice` 有 `cfamiliart cpu io memory hugetlb pids`；**用户级 `user@1000.service` 只委托了 `memory pids`**；`ai` 已 linger；`pam-core.service` 是 user unit，无 `MemoryMax` / `CPUQuota` | 现有 `rlimits.py` 的 `systemd-run --user --scope` 在这台上只有内存和进程数限额真生效（`rlimits.py:4-6` 自己就写了这点）；要 CPU 和 IO 限额得用系统级 unit |
| 命名空间 | `user.max_user_namespaces=4641288`，`unprivileged_userns_clone=1`，`apparmor_restrict_unprivileged_userns=0`；`/etc/subuid`、`subgid` 各 1 行 | 非特权 bwrap 可用（Core 现有沙箱就靠它） |
| 工具 | 有：`bwrap 0.6.1`、`slirp4netns`、`systemd-run`、`unshare`、`nsenter`、`runc`、`nvidia-ctk 1.19.1`、`Xvfb`、`x11vnc`、`xdotool`、`soffice`、snap chromium、Playwright chromium-1248；**没有**：podman、firejail、lxc / lxd、systemd-nspawn / machinectl、qemu、firecracker、crun、gVisor（`runsc`） | B 路线需要的东西都已经在这台上；其他路线都要装新软件 |
| KVM | `/dev/kvm` 存在（`root:kvm`，带 ACL），CPU 有 vmx/svm | 微型 VM 在硬件上可行，但软件一个都没装 |
| 账号 | `ai`（uid 1000）在 `sudo`、**`docker`**、**`lxd`** 组；`/etc/sudoers.d/ai-nopasswd`；`/home/ai` 权限 **755**（别的用户能读） | docker / lxd 组 = 宿主 root 等价（`cloudpc-own-host.md:75` 同结论）；`/home/ai` 全员可读，所以给朋友的沙箱**根目录不能整个只读绑定 `/`**，要用精简根（第 6 节） |
| GPU | 2 × RTX 5090 D；GPU0 满载（32.1/32.6 G，Strata 在跑），GPU1 4.7 G；无 MIG | 客座不用 GPU（模型走分享通道）。nvidia 运行时在 docker 里可用，但本方案不需要 |
| 其他在跑 | `pam-core`、`familiar-cn1`、`familiar-edge1`、`familiar-egress`、`familiar-tunnel`、`strata`、`model-peer-tunnel`、`cloudflared-expense` 等 user unit | 沙箱不能影响它们；`familiar-health-check.service` 当前是 failed（与本题无关，仅记录） |

### 2.2 heyi（不重新连，引用历史）

`leases.yaml:22`（11-09 用户定）：「业务和本会话调度全部只用 daheng；heyi 不访问、不分配、不作为回退」，所以本次没连。历史记录：`docs/cloudpc-own-host.md:19-20`（同类调研）：43 个 docker 容器、20 多个 docker 网桥、根分区剩 211 G；`:14` `ai` 在 `docker` / `lxd` 组；`172.21.0.0/16` 被 `sub2api_sub2api-network` 占用（`file-history/.../91bd08cf6edb34f3@v5:83`）。两台机器网段不一样，说明「选哪个网段」必须每台机器当场只读检查，不能写死。

### 2.3 11-11 docker 原型的实测与暴露的问题

出处：分支 `claude/fix-0394-phone-only`（5 个提交，`728dd2598` 起），`core/src/pam/guest_host.py`、`docs/design/phone-only.md`、`ops/guest_image.sh`。

做了什么：分享方开 `guest_host`，朋友凭口令请分享方机器 `docker run` 一个容器（镜像 `familiar-guest:1` = python:3.12-slim + uv + 预热的依赖缓存），容器里跑 `install_core.sh --join … --no-systemd`，手机经中继配对码 + 一次性 claim 登录，再兑换口令当模型。2026-11-11 在 daheng 实测：预热镜像下从开始到模型可用 **40.9 s**（安装六步 30 s、claim 登录 32 s、兑换 + 测试通过）；不预热 289 s（装依赖 217 s）；删除后容器和目录清干净（`phone-only.md:48`）。

暴露 / 遗留的问题（逐条对照代码）：

| # | 问题 | 证据 | 影响 |
|---|---|---|---|
| P1 | **默认桥接网络并不隔离分享者的内网** | `guest_host.py:182` 的 `docker run` 没有 `--network`，即 `docker0 172.17/16`；daheng 上 `DOCKER-USER` 为空、`INPUT` ACCEPT、`DOCKER-FORWARD -i docker0 -j ACCEPT`（2.1）。代码头注释 `guest_host.py:3` 却写「容器不在宿主网络里，碰不到这台机器的推理引擎和文件」 | 容器大概率能连局域网、tailnet、宿主绑在非 127 地址上的服务（推断，未实测）；注释说得比实际强 |
| P2 | 没有进程数、磁盘限制，没有能力收缩 | `docker run` 只有 `--memory`、`--cpus`（`:182`），无 `--pids-limit`、`--cap-drop`、`--security-opt no-new-privileges`、`--read-only`；`-v 目录:/root` 可写；容器内是 root | fork 炸弹、写满磁盘（根分区本来就 92%）、容器内 root |
| P3 | **镜像里没有沙箱和浏览器，朋友的「执行命令」和「云浏览器」跑不起来** | `ops/guest_image.sh` 只装 curl / unzip / procps / uv；`PAM_SKIP_BROWSER=1`（`guest_host.py:179`）；`procs.py:175-177`：缺 bwrap 时 Core「拒绝在未沙箱环境中运行命令」 | 与 `CLOUD-PC.md` 已定的「完整的 Familiar……执行命令、云浏览器都有」不符（推断：按代码读，没起容器验证）。`phone-only.md` 也承认「没有云电脑浏览器」 |
| P4 | 把沙箱装进容器会撞默认 seccomp / AppArmor | bwrap / Chromium 沙箱 / 浏览器的 `--unshare-net` 都需要创建用户命名空间和挂载；docker 默认 seccomp + `docker-default` AppArmor 会挡（已知行为，本次不能起容器，未实测）。业界做法是关内层沙箱：`docs/cloudpc-oss.md:57` 记录 neko 的 Chromium 镜像「带 `--no-sandbox`」 | 要么放松容器（seccomp / apparmor unconfined，等于削弱 docker 的主要优势），要么关掉 Core 已有的 `PAM_EXEC_BWRAP`、`PAM_BROWSER_BWRAP`、Chromium 沙箱，容器成为唯一一层 |
| P5 | Core 要进 docker 组才能起容器 | `Docker.run` 直接调 `docker`（`:54-62`）；`cloudpc-own-host.md:75`：docker 组 = 宿主 root | 分享者的 Core 进程本来就有这个权限（daheng 的 `ai` 就在组里），但别的分享者机器上，这意味着要把 Core 用户加进 root 等价组 |
| P6 | 配额与已定不符 | 默认 2 G / 2 核（`:26`），`CLOUD-PC.md` 已定 4 G / 2 核 / 20 G | 磁盘一项没有 |
| P7 | 公开入口 `/v1/guest/start` 不要登录，限流靠 `CF-Connecting-IP` 头 | `guest_host.py:238`、`:32`（每 IP 每小时 5 次）；口令必须是这台的有效口令 | 网关若能绕过 Cloudflare 直接访问，这个头可伪造（推断）；口令门槛本身是有效的 |
| P8 | 删除要二次起容器、升级没有路径 | `:222-228` 容器内 root 写的文件，宿主删不掉的部分另起一个 `docker run --rm … rm -rf`；`phone-only.md:49`「容器里是装时的发布版，重跑 install 才会升级」 | 运维复杂；升级跟随未解决 |
| P9 | 网络规则的前置检查没有落成代码 | R3 要求「先读路由表 + 现有网络 IPAM，记录只读快照，冲突就停」；原型因为只用默认 bridge 没触发，但也没有检查 | 一旦换成自建网络，这一步必须有 |

结论：原型证明了「分享者代开一台独立 Core、手机 claim 登录」这条**产品链路**可行（40.9 s、口令门槛、名额、清理），这些可以直接复用；要换掉的是**隔离层**（Docker 类）。

---

## 3. 路线对比

路线字母：**A = 进程路线（推荐）**，**B = docker 路线**（D1–D6 是 docker / podman 的具体用法；用户 11-15 要求并排的 B 指 D4）。读表说明：「已知」= 公开文档 / 内核或 docker 的通用行为，本次未在这台机器上实测（实测要起容器或沙箱，本任务禁止）；「推断」= 由实测事实推出；daheng 现状见 2.1。

### 3.1 隔离强度与资源限制

| 路线 | 进程 / 文件系统 | 网络隔离 | 设备 / `/proc` | 内核攻击面 | CPU / 内存 / 进程数 | 磁盘 | 网络带宽 | GPU 份额 |
|---|---|---|---|---|---|---|---|---|
| **D1 docker 默认桥接**（原型） | pid / mnt ns；overlay2 + 可写层 | 只有 NAT；**不挡局域网 / tailnet / 宿主非 127 监听**（2.1、P1） | 默认无设备；`/proc` 部分遮蔽 | 共享内核；默认 seccomp + AppArmor 收窄 syscall；rootful daemon，逃逸 = 宿主 root | `--cpus` `--memory` `--pids-limit`（cgroup v2，系统级，齐全） | `--storage-opt size` 需 xfs + pquota，**daheng 是 ext4，用不了**（已知） | 无（要 tc，改宿主网络） | `--gpus` + nvidia 运行时（daheng 已装）；份额只能靠 MPS / 切卡，本方案不需要 |
| **D2 docker 自建网络段 + 宿主防火墙规则** | 同 D1 | 新建网桥；要在 `DOCKER-USER` / `INPUT` 加只匹配本网桥的丢弃规则才隔离内网（daheng 两条链都能用，`DOCKER-USER` 现为空） | 同 D1 | 同 D1 | 同 D1 | 同 D1 | 同 D1 | 同 D1 |
| **D3 docker `--network host`** | 同 D1 | **无**：容器就在宿主网络里，能连宿主 127.0.0.1 上的 40 个服务 | 同 D1 | 同 D1 | 同 D1 | 同 D1 | 无 | 同 D1 |
| **D4 docker `--network none` + 宿主侧出站代理（unix socket 挂进去）** | 同 D1 | 容器里**完全没有网卡**；只能经挂进去的代理出站；代理在宿主侧拒绝内网地址 | 同 D1 | 同 D1 | 同 D1 | 同 D1 | 代理处可计量、限速 | 同 D1 |
| **D5 rootless docker** | user ns 映射；无宿主 root | 网络由 slirp4netns / rootlesskit 在用户态做，**不创建宿主网桥、不改 iptables** | 同 D1 | 逃逸 = 该用户；但仍受 userns 攻击面影响 | 只有用户 cgroup 委托的控制器：daheng 是 `memory pids`，`--cpus` 不生效（`rlimits.py:4-6`） | overlay 需 fuse-overlayfs 或内核原生；无配额 | 无 | 复杂，一般不做 |
| **D6 podman rootless** | 同 D5，无常驻 daemon | 同 D5（slirp4netns / pasta） | 同 D5 | 同 D5 | 同 D5 | 同 D5 | 无 | CDI 可行但复杂 |
| **A 进程 + systemd 系统级 cgroup + 低权限用户 + bwrap + slirp4netns（推荐）** | 每台一个系统用户；精简根（只读绑 `/usr` 等，**不含 `/home`**）+ 自己的数据目录；pid / ipc / uts / user / net ns | **私有 netns**，出站由 slirp4netns 在用户态做；netns 里 `prohibit` 掉私网 / tailnet / 链路本地 / 回环，nft 可再封端口；**不碰宿主网桥、路由、iptables** | 新 `/dev`（只放必要节点）、新 `/proc`（pid ns） | 共享内核；需要允许非特权 userns（daheng 已开）；逃逸 = 低权限用户（不是 `ai`，不在 docker 组） | 系统级 unit：`CPUQuota` `MemoryMax` `MemorySwapMax=0` `TasksMax` `IOWeight`，齐全 | 每台一个定长稀疏 ext4 镜像挂载（硬上限，需一次性 root 助手）；没有助手时退化成软限制（第 6.4 节） | 无硬限速；`IPAccounting` 可计量字节数；可选 D4 式代理限速 | 不需要 |
| **F firejail** | 用户 ns + seccomp 配置文件 | `--net=` 需要 root 和网桥；`--netfilter` | 有 | **firejail 本身是 setuid root，历史上有多个本地提权漏洞**（已知）；攻击面比 bwrap 大 | rlimit，cgroup 支持弱 | 无 | 无 | 无 |
| **L LXC / LXD** | 系统容器，整套 init；rootfs 可 zfs / btrfs / dir | 自带 `lxdbr0`：新建网桥 + dnsmasq + 防火墙规则（改宿主网络，LXD 随机挑 10.x 段） | 可控 | 共享内核；特权 / 非特权容器；`lxd` 组 = root 等价 | cgroup 全套 | zfs / btrfs 有配额，dir 后端要 project quota（daheng 无） | 有（`limits.*` 对 veth 的 tc） | 支持 GPU 直通 |
| **N systemd-nspawn** | 精简 / 整机目录树 | `--private-network` 无网，或 veth（宿主 networkd）；两者都要 root | 有 | 共享内核；root 运行 | cgroup（经 systemd） | btrfs 才有；否则无 | 无 | 无 |
| **U 独立 Linux 用户 + unshare（无 systemd 限额）** | 只有用户权限 + 命名空间 | 可 unshare net | 有 | 同 A | **只有 ulimit**；fork 炸弹、内存无硬顶 | 无 | 无 | 无 |
| **V 微型 VM（firecracker / qemu / cloud-hypervisor）** | **独立内核**，镜像文件即磁盘 | tap（要改宿主网络）或 qemu user-mode 网络（不改宿主） | 虚拟设备 | **最小**：宿主内核面只剩 KVM / VMM；逃逸需要 VMM 漏洞 | vCPU / 内存硬上限 | 镜像文件，天然硬上限 | 可在 tap 上 tc | 一般没有 |

### 3.2 网络方案、浏览器 / 桌面、持久化与启动

| 路线 | 朋友只能出站访问哪里 | 与分享者 tailnet / 内网隔离 | 与 Noise 中继、分享通道的关系 | 云浏览器（Xvfb + Chromium + noVNC）与可选桌面 | 持久化与快照 | 启动速度 |
|---|---|---|---|---|---|---|
| D1 | 任意（含内网，P1） | **不隔离** | 容器内 Core 经 NAT 连公网中继，没问题 | 要 `--no-sandbox` 或放松 seccomp（P4、`cloudpc-oss.md:57`）；桌面镜像（webtop / kasm）现成 | 卷 / `docker commit`；快照靠镜像层 | 原型实测 40.9 s（预热镜像；已含装 Core）；不预热 289 s |
| D2 | 可限定为「只放公网」 | 靠 DOCKER-USER / INPUT 规则；漏一条就泄漏；规则要随分享者网络变化维护 | 同 D1 | 同 D1 | 同 D1 | 同 D1（外加建网络） |
| D3 | 全部 | 无 | 同 D1 | 同 D1 | 同 D1 | 同 D1 |
| D4 | 只有代理放行的（可限 HTTP(S)，或域名白名单） | 构造性隔离（容器没有网卡） | 中继走 WebSocket，需代理支持 CONNECT；原型 / Core 现有 `egress_relay` 思路可复用 | 同 D1；Chromium 经代理 | 同 D1 | 同 D1 |
| D5 / D6 | 公网（slirp4netns 默认能连宿主所在的网络，要自己加路由限制） | 需要在 netns 里自己 prohibit | 同 D1 | rootless 里再嵌沙箱同样受 seccomp 限制（已知） | 同 docker / podman | 比 D1 略慢（用户态网络）（推断） |
| **A** | 公网：`prohibit` 10/8、172.16/12（含 172.21）、192.168/16、100.64/10、169.254/16、127/8；可选 nft 封 25/445 等；**全 TCP / UDP 可用** | 构造性：私有 netns 没有通往宿主的路由，宿主 127.0.0.1 服务连不到（`--disable-host-loopback`，`browser/runtime.py:9-11`） | 客座 Core 只主动连出到中继（与「装到我的服务器」同一路），**不需要任何入站端口** | **能用 Core 现成的**：bwrap 外壳 + slirp4netns + Chromium 自身沙箱（`browser/runtime.py:233-265`）；Xvfb / x11vnc / Chromium 都在 daheng 上；完整桌面不在本期 | 每台一个数据目录（或镜像）；快照 = 停机后复制 / reflink；无镜像层 | 未测。预期少掉「建镜像 + 装依赖」：依赖在共享只读 venv 里（推断，需实测） |
| F | 同 A 但要 root 配网 | — | — | 可行 | 同 B | 快 |
| L | 默认 NAT 到 lxdbr0，可限制 | 靠 LXD 网络 ACL / 防火墙 | 同 D1 | 整桌面容易 | **快照最好**（zfs / btrfs） | 慢（系统容器，装 LXD、拉镜像） |
| N | 无网或 veth | 无网即隔离 | 同 D4 的思路 | 整桌面可行 | btrfs 快照 | 快 |
| U | 同 A | 同 A | 同 A | 可行 | 同 A | 快 |
| V | qemu user-mode 网络（公网）；tap 要改宿主 | user-mode 下可构造性隔离 | 同 B | 整桌面最自然（独立内核） | **快照最好**（VM 快照） | 秒级（厂商数字，未测）；但要先做内核和根文件系统镜像 |

### 3.3 跨平台、规则兼容、运维、门槛、最坏情况

| 路线 | 分享者服务器 Linux | 分享者是 Mac / Windows | 与「不动容器网络 / 不碰 172.21」规则 | 运维复杂度 | 开源后别人部署的门槛 | 出事时最坏结果 |
|---|---|---|---|---|---|---|
| D1 | 要 docker + Core 用户进 docker 组 | Docker Desktop 的 VM（体验和资源完全不同） | 不碰 172.21（用 172.17），但仍须只读核对；**但不隔离内网** | 中：共用 daemon，要用 label 限定只动自己的容器 | 有 docker 的人多；要进 docker 组 | 容器逃逸 = 宿主 root（daheng 上就是整个生产环境） |
| D2 | 同 D1 + root 配防火墙 | 同 D1 | **属于「容器网络变更」**：必须读路由表 + 现有网络 IPAM、挑一个不重叠的段（每台机器不同）、只回滚自己建的网络；改 INPUT / DOCKER-USER 是宿主防火墙变更 | 高：网段选择、规则维护、与 1panel / ts-* 链共存 | 高：每台机器网段不同，自动选段要可靠 | 同 D1，外加规则写错可能影响别的容器或 tailnet |
| D3 | 同 D1 | 同 D1 | 不新建网络，但朋友进了宿主网络 | 低 | 低 | 最差：沙箱内直接连宿主 127.0.0.1 服务 |
| D4 | 同 D1 | 同 D1 | **不创建任何 docker 网络**，规则构造性满足 | 中：要写宿主侧代理 | 中 | 同 D1（网络面小） |
| D5 / D6 | 要装 rootless docker / podman、uidmap、subuid | 无 | 不创建宿主网桥 / iptables，规则构造性满足 | 中高：用户级 daemon、cgroup 委托不全 | 中高 | 逃逸 = 该用户 |
| **A** | 要 systemd ≥ 249、bwrap、slirp4netns（云浏览器本来就要这些，`install_browser_linux.sh`）、一次性 root 安装助手 | 不支持（Mac 没有 netns / cgroup；本期不提供入口） | **不创建任何网桥 / 路由 / iptables / docker 网络，规则构造性满足**；slirp4netns 在用户态，路由只在客座自己的 netns 里 | 中：自己管 unit 和用户；没有镜像层 | 中：装机助手一次 + 现有依赖 | 逃逸 = 低权限系统用户（读不到 `~ai`、不在 docker 组）；需要内核 0-day |
| F | 要装 firejail（setuid） | 无 | 要 root 配网才有网络隔离 | 中 | 中 | setuid 二进制本身的提权风险 |
| L | 要装 LXD | 无 | 新建 lxdbr0，属于容器网络变更 | 高 | 高（snap / 初始化 / 存储池） | 同 docker（lxd 组 = root） |
| N | 要装 systemd-container | 无 | 无网 / veth；veth 要 networkd | 中 | 中 | root 运行的容器逃逸 = root |
| U | 只要 Linux | 无 | 满足 | 低 | 低 | 同 A 但没有资源硬上限，fork 炸弹可拖垮分享者的机器 |
| V | 要装 qemu / firecracker + KVM + 镜像 | Mac 不同（HVF） | user-mode 网络则满足；tap 不满足 | 高：内核、根文件系统、镜像升级 | 最高 | 最小（需 VMM 漏洞），但资源开销最大 |

### 3.4 对比的几点关键事实

1. **docker 的主要优势（seccomp / AppArmor / cap 收窄）在这个场景里会被用掉。** 朋友的 Core 里 `exec` 要进 bwrap、云浏览器要 bwrap + Chromium 自己的沙箱，这些都要创建命名空间；要么关掉内层沙箱（容器成为唯一一层，root 在容器里），要么放开 seccomp / apparmor（P4）。两条路都比「低权限用户 + 现成的 bwrap 嵌套」弱或一样弱。这是已知行为，本次没法实测。
2. **docker 要新建或复用宿主网桥**，D1 复用 `docker0`（不隔离），D2 新建（属于「容器网络变更」，要走规则的只读检查 / fail-closed / 回滚）；A 和 D4 不在宿主上创建任何网络对象。
3. **磁盘配额两边都没有现成答案**：daheng 是 ext4 单分区，docker 的 `--storage-opt size` 和 ext4 project quota 都不可用；A 用定长稀疏镜像挂载做硬上限（需要 root 助手），D 路线同样需要类似手段。
4. **Core 已有 A 需要的零件**：`procs.py:171-203` 的 bwrap 命令沙箱、`rlimits.py` 的 systemd-run 限额、`browser/runtime.py:212-270` 的 `bwrap --unshare-net` + slirp4netns + 私网 `prohibit` 路由 + 清能力、`browser/egress_relay.py` 的出站代理。A 是把这些从「命令 / 浏览器」提到「整个客座 Core」。
5. **规则兼容**：A、D4、D5、D6 不在宿主上创建容器网络，所以规则对它们没有约束；D1 要核对，D2 要完整走规则流程，D3 / D1 都不隔离内网。

---

### 3.5 路线 A 与路线 B 并排（按用户已定：完整上网、不通内网 / tailnet、完整桌面、停机保留 7 天、172.21 绝对不碰）

- **路线 A**：独立 Core 进程 + 低权限用户 + systemd 系统级 cgroup + bwrap + slirp4netns，不建任何网桥。
- **路线 B**：docker，仅 `--network none` + 宿主侧出站代理；不得用任何会占 172.21 的网络设置（不新建网络、不改 `daemon.json`、不重启 docker）。

**先说一个冲突**：用户已定「完整上网」，而路线 B 按用户给的限定（仅 `--network none` + 出站代理）**只能走 HTTP / HTTPS 代理**。要让 B 也支持完整 TCP / UDP，只剩两种做法，都不理想：① 在容器的网络命名空间里再接一个 slirp4netns（由宿主 root 按容器 pid 挂上）或 tun2socks + `NET_ADMIN`——等于在 docker 里重新实现路线 A 的网络，复杂度更高；② 新建 docker 网络——被 172.21 硬约束排除（第 9 节）。下表的 B 列按「`--network none` + 代理」写，并标出这一点。

| 维度 | 路线 A（进程 + 低权限用户 + cgroup + bwrap + slirp4netns） | 路线 B（docker，`--network none` + 宿主出站代理） |
|---|---|---|
| 起一台 | 一个 root 助手命令 `pam-guest-ctl create`，内部 6 步：建用户 → 建定长数据卷并挂载 → 写限额 → 写配置与一次性凭证 → 启动 unit（外壳：命名空间 + 私有网络 + 清能力 → 客座 Core → 桌面会话）→ 等 STEP 行 | 5–6 步：确保镜像在 → 建数据卷（磁盘硬上限同样要自己做）→ `docker run`（限额、`none`、`--cap-drop ALL`、`--read-only`、label、卷、代理 socket）→ 写配置与凭证 → 起宿主侧出站代理 socket → 等 STEP 行 |
| 资源限额 | `systemctl set-property` 即时改 CPU / 内存 / 进程 / IO（1 步）；磁盘调大 `resize2fs` 在线、调小要离线 | `docker update` 即时改 CPU / 内存 / pids（1 步）；磁盘同 A |
| 磁盘硬上限 | 定长稀疏 ext4 镜像挂载（需 root 助手） | **同样要定长卷**（ext4 上 docker 自己没有；`--storage-opt size` 要 xfs + pquota） |
| 网络隔离 | 私有 netns + slirp4netns + 拒绝私网 / CGNAT / 链路本地 / 回环（含运行时断言），**全 TCP / UDP 可用**；每台 0 额外宿主步骤，宿主 0 个网络对象 | `none` = 容器里没有网卡，**宿主 0 个网络对象**；出站只能经每台一个 unix socket 代理，**只有 HTTP(S)**；代理策略要自己写 |
| 保留 7 天 | 3 步：停 unit → 卸载数据卷（文件留着）→ 登记 `retain_until`；恢复 2 步（挂载 + 起） | 2–3 步：`docker stop`（容器可写层 + 卷留着）→ 登记 `retain_until`；恢复 1 步 `docker start`；容器可写层额外占盘 |
| 清除 | 1 个命令 6 步：停 → 卸载 → 删镜像文件 → 删用户 → 删目录 → 删登记（删用户即清除） | 1 个命令 5–6 步：`docker rm -f` → 删卷 / 卸载 → 删镜像文件 → 清代理 socket → 删登记（bind mount 里 root 属主文件另需一次清理，原型 P8） |
| 监控 | 读 cgroup（`memory.current / peak`、`cpu.stat`、`pids.current`）、`IPAccounting`、数据卷 `df`，1 个采集器 | `docker stats --no-stream` 或同样读 cgroup；按 label 过滤只看自己的容器，1 个采集器，但共用 daemon 里有 26 个在跑的别的容器要避开 |
| 升级 | 每个发布版准备一次只读根目录；每台 3 步（停 → 换符号链接 → 起），回滚 1 步 | 每个发布版 `docker build` 一次；每台 3 步（停 → 删容器 → 用新镜像同卷重建），回滚 1 步 |
| 完整桌面 | Xvfb + XFCE + x11vnc + websockify / noVNC，在低权限用户里跑，只监听沙箱回环；桌面软件在共享只读根目录里，每台只多自己的数据（第 4.6 节） | 镜像里装同一套（XFCE + Xvfb + x11vnc + noVNC + Chromium + Core），镜像体积大（1–2 GB 级）；VNC 不发布端口，由容器内 Core 经连接服务转给手机 |
| 朋友能不能装系统软件（apt） | **不能**（没有 root；只能用户级安装 pip / npm / AppImage 等） | 容器内 root 可以 apt install（占可写层、受磁盘配额；root 在容器里意味着更多攻击面） |
| 逃逸后最坏 | 低权限系统用户 | 容器 root；Core 进 docker 组 = 宿主 root |
| 嵌套内层沙箱 | 可照常再起（待测试机验证） | 要放松 seccomp / AppArmor 或关掉内层沙箱 |
| 对 172.21 的触及 | 宿主上 0；只有沙箱私有 netns 里的拒绝规则 | 宿主上 0（只要不新建网络、不改 daemon、不重启）；容器里没有网卡 |
| 对现有 daheng 服务的影响 | 新增 systemd 单元和用户，不碰 docker | 在共用的 docker daemon 里多容器；`ai` 的 docker 权限直接用 |
| 自写组件 | 助手、unit 模板、外壳启动器、根目录构建、对账器、采集器（6 个） | 镜像构建脚本、docker 驱动、每台一个出站代理、数据卷管理、对账器、采集器（6 个） |
| 操作步骤数合计（起 6 / 限额 1 / 保留 3 / 清除 6 / 升级 3） | **19**（网络隔离 0 步，已含在「起」里） | **约 18–21**（含网络隔离的代理 2 步） |

读法：**两条路线的日常管理步骤数差不多**，不是「docker 管理更简单」。docker 真正更省事的是镜像构建与分发和容器重建的原子性；路线 A 省事的是没有共用 daemon、没有额外的代理、宿主网络 0 改动、朋友拿到的是完整 TCP / UDP。**推荐仍是 A**；如果你更看重「镜像一次构建、朋友能 apt install」，可以选 B，但要接受只有 HTTP(S) 出站，或者额外做 slirp4netns 挂载。


## 4. 方案：切分沙箱（路线 A）

### 4.1 用户视角

**入口**：设置 › 分享算力 › 新建分享（现有页面 `web/src/pages/ShareCompute.tsx`、Android `ShareScreens.kt`）。

分享者（Linux 服务器上的 Familiar）：

| 步骤 | 界面 | 文案（不出现内部词；不加说明 / 同意类文案） |
|---|---|---|
| 新建分享 | 在「按 token 分 / 不限量」之下加一行开关，仅当这台机器能切云电脑时显示 | 开关「同时送一台云电脑」 |
| 开了开关 | 出现配额一行，可改 | 「每台 2 核 · 4 G 内存 · 20 G 空间 · 还能开 3 台」，点一下可调（数值和台数都由这台机器的空闲资源算出，超过不让选，算法见第 4.7 节） |
| 机器还没准备好 | 开关置灰，一行原因 | 「这台机器还没准备好切云电脑」（点开才看到下一步：在服务器上运行安装命令） |
| 名额满 | 开关置灰 | 「云电脑已经分完了」（名额 = 第 4.7 节算出的台数，不是固定数字） |
| 生成口令 | 与现在一致，邀请链接里带上云电脑标记和地址（现有 `&host=` 做法） | 无新增 |
| 分享详情 › 成员列表 | 每个兑换成员一行，有云电脑的多一个状态和操作 | 「云电脑 · 运行中 · 内存 1.2/4 G · 空间 3/20 G」；操作「暂停」「继续」「调整」「停用并清空」 |
| 收回 | 踢掉成员 / 撤销分享 / 到期 = 立刻停机，**数据保留 7 天**，期满自动清空；7 天内分享者重新给口令或朋友重新兑换可以恢复；分享者也可以随时「停用并清空」 | 成员行状态「已停止 · 7 天后清空」；清空按钮的确认只问一句「清空后这台云电脑里的东西不能恢复」（这是删除确认，不是说明 / 同意） |

朋友（只有手机）：

1. 收到的邀请链接和现在一样，复制口令后打开 Familiar（链接里带分享者地址）。
2. 首次打开 › 「朋友给了我口令」，粘贴；手机生成一次性登录凭证，请分享者那台机器开一台云电脑。
3. 显示「正在准备你的云电脑」四行进度（分配空间、准备电脑、连接、就绪）；完成后就是一个普通的 Familiar：聊天、记忆、目标、定时任务、执行命令、云浏览器，外加一个**完整的桌面**（桌面、窗口、文件管理、浏览器、终端，像一台电脑一样用，经现有的云画面页面呈现，第 4.6 节），模型来自分享给他的那份算力，额度由分享者定。
4. 以后想搬走：用现有的导出，再导入自己电脑上的 Familiar（`CLOUD-PC.md` 已定）。

Android / Web 端两处复用原型的 `GuestSetup.kt`、`GuestJoin.kt`、`strings_guest.xml`、`shareCode.ts` 的 `&host=`，只改文案和状态来源。

### 4.2 架构

```mermaid
flowchart LR
    subgraph Friend["朋友的手机"]
        P["Familiar App"]
    end
    subgraph Net["公网"]
        R["连接服务（现有）"]
        SR["共享算力通道（现有）"]
    end
    subgraph Host["分享者的 Linux 服务器"]
        HC["分享者的 Familiar 主程序"]
        subgraph Slice["系统级 pam-guests.slice：总 CPU 权重低、总内存上限"]
            subgraph G1["云电脑 A：低权限用户 pam-g-a，系统级 unit，限额"]
                B1["精简根 + 自己的数据卷"]
                C1["客座 Familiar 主程序（新的独立实例）"]
                X1["命令沙箱 / 云浏览器（已有 bwrap）"]
                C1 --> X1
            end
            G2["云电脑 B（同上）"]
        end
        CTL["pam-guest-ctl：root 助手，只接受固定动作"]
    end
    P -- "配对码 + 一次性凭证" --> R
    C1 -- "只主动连出" --> R
    C1 -- "兑换口令后走分享通道" --> SR
    SR --> HC
    HC -- "unit 创建 / 暂停 / 删除" --> CTL
    CTL --> G1
    CTL --> G2
    P -. "手机经连接服务找到自己的云电脑，不经过分享者的主程序" .-> C1
```

要点：

- **每台云电脑 = 一个独立 Core 进程**（`CLOUD-PC.md:20`，沿用 launch-plan 3.2，不把 Core 改成多租户）：自己的数据目录、身份、加密通道；朋友手机直连它，不经分享者的 Core。
- **客座 Core 不需要入站端口**：它和「装到我的服务器」的 Core 一样，只向中继注册并主动连出（`install_core.sh:7` 「公网只走中继，网关默认只听 127.0.0.1」），所以不需要给它开端口、也不需要宿主网桥。
- **模型来自分享**：客座 Core 兑换口令后，所有模型请求走共享通道回到分享者的 Core，被当成「朋友」处理（限额、并发、档位、记账都在分享者那一侧）。客座 Core 没有自己的模型后端。
- **控制面**：分享者的 Core 里新增模块（暂定 `cloudpc_host`，接替原型的 `guest_host`）：准入、登记、状态、RPC。它不自己提权，只通过一个只接受固定动作的 root 助手 `pam-guest-ctl` 创建 / 暂停 / 删除 unit（第 6.1 节）。

### 4.3 分享口令、成员、额度的衔接

| 现有概念 | 衔接方式 |
|---|---|
| 分享口令（`compute_share/codes.py`） | 开云电脑的门槛 = 口令必须是这台 Core 的、仍有效的分享（沿用原型 `_share_of`），并且该分享的 spec 里 `cloudpc.enabled = true` |
| 成员（`compute_share/store.py` `join`） | **一台云电脑绑定一个成员**（原型绑的是分享，一个口令可以开 `per_share` 台，口令一泄露就能多开）。登记键 = `(share_id, member_id)`；每成员台数上限由分享者设置（默认 1），总台数不固定，由第 4.7 节按主机资源算 |
| 踢人 / 撤销 / 到期 | `store.kick` / `revoke` / 到期 → 立刻停该成员的云电脑（`pam-guest-ctl stop`），**数据保留 7 天**（`retain_days`，默认 7）后由清理器清空；模型来源本来就随口令失效 |
| 额度（token 每日 / 总量 / 并发） | 不变；云电脑的模型请求就是该成员的请求，沿用 `store.check` / `add_usage` |
| 云电脑的资源配额（核 / 内存 / 空间） | 新增分享 spec 字段 `cloudpc: {enabled, cores, mem_gb, disk_gb, per_member}`，在 `check_limits` 里按第 4.7 节的池和名额校验（上限由主机实时资源决定，没有写死的 `max_guests`） |

### 4.4 与统一记账（`docs/design/usage-accounting.md`，worktree `pam-wt-usage` 里的草稿，未合入集成分支）

- 客座 Core 的模型请求经分享通道回到分享者，`compute_share/forward.py` 代跑时已经在 `ledger.scope(origin="share_serve", settled_elsewhere=True)` 里，`usage` 表写一行 `source=share_out`、`peer=<成员>`，与 `share_usage` 同事务（统一记账文档「入口清单」）。**云电脑不新增 token 账本。**
- 新增的只有资源口径：每台云电脑的 CPU 秒、内存峰值、空间占用、出站字节数（`IPAccounting` 与 `memory.peak`、`du` 采样），只存在分享者的 `cloudpc.guests` 登记里并在成员行显示，不进 `usage` 表，也不折算成 token。
- 对账：`usage.reconcile` 的 `share_out` 部分不变；客座 Core 一侧的 `share_in` 行在它自己的库里，分享者看不到（隐私边界），这与现有「朋友自己的账在朋友那边」一致。

### 4.5 与任务闸门（`docs/design/task-admission-gate.md`，已合进发布线）

- 朋友请求最高第 3 档：该文档 R-07（第 8 节）`model_gate.friend_tier(p) = max(p, tier_of(model.share_max_tier))`，默认 `scheduled` = 第 3 档，在 `compute_share/forward.py` 读 `pam_tier` 后过一遍。**这是客座 Core 的所有请求（含它自己的前台聊天）到分享者这一侧都被压到第 3 档**，不能挤占分享者本机用户的 1、2 档。**集成分支 `release/0.3.9.3-next` 里现在没有 `task_gate.py` 和 `friend_tier`**（已核对），所以本方案对它有**前置依赖**：要先把闸门分支合进来。
- 云电脑的 CPU 不经过任何闸门：用 cgroup 管。`pam-guests.slice` 给 `CPUWeight=20`（或更低）、总内存上限，单台 `CPUQuota` / `MemoryMax` / `TasksMax`；分享者本机的 Core、Strata 在 `user.slice` / `app.slice` 里不受影响（推断：权重语义由 cgroup v2 保证，需实测验证）。
- 朋友名额：`compute_share.max_shared_concurrency()`（默认 N // 2）是**所有朋友合计**；客座 Core 的请求算在它里面。云电脑台数（`max_guests`）是另一个独立的上限，不等于并发名额。
- 客座 Core 里自己也有任务闸门和模型门：它的 N 由它的分享来源能处理的并发决定（分享通道回报），不是由分享者机器核数决定，所以客座 Core 不会因为「看到 128 核」而放开并发。

### 4.6 完整桌面

用户已定：不是只有云浏览器画面，要能像一台电脑一样用。零件大多已有，难点在「桌面环境进共享根目录」和「持久会话」。

| 部件 | 来源 / 做法 | 备注 |
|---|---|---|
| 显示 | Xvfb；每台**固定** `DISPLAY=:1`，在自己的私有挂载和 `/tmp` 里 | 宿主的 `browser/runtime.py` 占的 display 90+、VNC 5990+、websockify 6990+（`DISPLAY_BASE / VNC_BASE / WS_BASE`）与它**不冲突**：云电脑里的端口在私有 netns 的回环上，不占宿主任何端口 |
| 桌面环境 | XFCE（`xfce4-session`、`xfwm4`、`xfce4-panel`、`xfce4-terminal`、`thunar`、`mousepad`）+ `fonts-noto-cjk`，装进**一份只读共享根目录**（每个发布版一份，所有云电脑共用） | 窗口管理器之外的软件选 XFCE 是因为组件小、自带终端和文件管理；备选 openbox + 手选软件更轻。空闲内存占用要实测（附录 B）；默认 4 G 按「桌面 + Chromium + Core」估计够用，**是推断** |
| VNC | x11vnc `-localhost -forever -shared`，参数与 `browser/runtime.py` 一致，但**不加 `-viewonly`**（朋友是操控者，不是旁观者）；一次性密码文件由客座 Core 持有 | 只监听沙箱回环 |
| 网页化 | websockify + 已 vendored 的 noVNC（`core/src/pam/browser/novnc/`）；页面沿用 `core/src/pam/browser/vnc.html`（已有嵌入模式、`fit` 缩放、剪贴板、`tunnel=1` 隧道模式） | 手机：`vnc.html` 的隧道模式本来就是为「经连接服务的 Noise 隧道转发 WebSocket」写的（`vnc.html:14-16`），云电脑复用，不需要入站端口 |
| 路由 | 把 `browser/http.py` 里按 `task` 绑定的 `/v1/browser/vnc`、`/v1/browser/websockify` 推广出一个「常驻桌面会话」：`/v1/desktop/vnc`、`/v1/desktop/websockify`（客座 Core 内，每台一个）；鉴权同现有（Core 令牌） | 新模块 `core/src/pam/desktop/`（会话启停、健康检查、与 `vnc.html` 的 `mode=desktop`：无接管 / 心跳逻辑，始终可操作） |
| 浏览器 | 桌面里的 Chromium 用 Playwright 已下载的那份（Core 现在就在用） | Ubuntu 的 `chromium-browser` 包是 snap 壳，进不了精简根（推断，按 Ubuntu 现状；以实际发行版为准） |
| 剪贴板 / 输入 | 沿用 `browser/xclip.py` 的 xclip 粘贴通道；手机把整段文字送进桌面剪贴板，在桌面里 Ctrl+V | 中文输入法：daheng 上没有 fcitx5（`docs/cloud-desktop-gap.md`），装进共享根目录要另测；这是实现风险，不是方案阻塞 |
| 文件 | thunar 看到的就是自己的数据卷；导出沿用「导出我的数据」 | 看不到分享者的任何目录 |
| 朋友装软件 | 没有 root，不能 apt；可用 pip / npm / uv / AppImage 装到自己的数据卷 | 要不要给 root 见第 12 节问题 3 |
| GPU | 不给朋友的云电脑；桌面用软件渲染，Chromium `--disable-gpu`（`runtime.py` 现有做法）| 分享者的 GPU 只走模型算力分享，不进云电脑 |

资源影响：桌面 + 浏览器让每台的内存下限从「只有 Core」抬到约 2 G（**推断，要实测**），所以第 4.7 节的最小配额 `q_min` 取 (1 核, 2 G, 10 G)，默认 (2 核, 4 G, 20 G)。

路线 B（docker）里同一套软件装进镜像，由容器内 Core 经连接服务转给手机，VNC 同样不发布端口；区别是镜像体积和 root（第 3.5 节）。

### 4.7 名额与每台配额：按分享者主机的实际资源推算

用户已定「根据用户主机设备来定」。没有固定的「每成员 1 台、总 3 台」，也没有写死的 `max_guests`。思路与已有的最佳并发估算相同（`core/src/pam/model/model_gate.py` 的 `GPU_BW_GBPS` 与 `bytes_per_token_gb`、`docs/compute-share-capacity.md`、`core/src/pam/model/concurrency.py`）：从主机能力算出一个**上限**，实际用量不超过上限，**容量缩小时不杀已在跑的，只拒新的**（任务闸门文档同一原则）。

**输入（全部只读采集；启动时、之后每 `check_s`（默认 60 秒）、分享配置变动时各算一次）**

| 符号 | 含义 | 来源 |
|---|---|---|
| C | CPU 逻辑核数 | `os.cpu_count()` |
| M / Ma | 内存总量 / 可用内存 | `/proc/meminfo` 的 `MemTotal` / `MemAvailable` |
| D / Dt | 云电脑数据目录所在文件系统的剩余 / 总量 | `statvfs`；沿用 `diskspace.py` 的采样方式 |
| low | 磁盘「偏低」线 | `prompts/policies/diskspace.toml` `[server] low_gb`（20） |
| N | 本机最佳并发 | `model_gate` 按 GPU 显存带宽 ÷（每 token 字节 × 目标速度）算出；daheng 实测校准 N=4（`compute-share-capacity.md`） |
| F | 分给朋友的并发名额合计 | `compute_share.max_shared_concurrency()`（= `concurrency.friends()` = N // 2，N=1 得 0；分享者在设置里写了数字则取该数；daheng 运行时覆盖 `share_host=3`）；不限量时取 N−1 |
| U | 可给云电脑用的上行带宽 Mbit/s | 分享者在设置里填，或读网卡协商速率的一半；**不自动测速**（不占用带宽）；未知则此项不限，只计量 |
| a | 分享者在设置里写的台数上限 | 可选 |

**池（分享者主机上最多划给云电脑的总量；比例都可配）**

```
pool_c = min(f_c·C, C − 4)                                  f_c = 0.25
pool_m = min(f_m·M, Ma − max(8 GB, 0.10·M))                 f_m = 0.25
pool_d = min(f_d·D, D − floor_d)                            f_d = 0.5
         floor_d = max(2·low, 0.05·Dt)                       保本机和 7 天保留期的余量
```

**每台配额 q = (q_c, q_m, q_d)**：默认 q0 = (2, 4 GB, 20 GB)，下限 q_min = (1, 2 GB, 10 GB)，上限 q_max = (8, 16 GB, 100 GB)；CPU 步长 0.5 核，内存 / 磁盘步长 1 GB（q_max 与 q_min 都是起点，可由分享者改）。

**各项名额**（把池按 q 分）

```
S_c = ⌊o_c·pool_c / q_c⌋      o_c = 2：CPU 限额是上限不是预留，允许 2 倍超卖，权重 (CPUWeight) 保护本机
S_m = ⌊pool_m / q_m⌋           内存不超卖：限额是硬顶，MemorySwapMax=0
S_d = ⌊pool_d / q_d⌋           磁盘不超卖：稀疏镜像也按配额占池，防止写满
S_g = max(1, k·F)  (F ≥ 1)    k = 2：模型并发名额 F 是「同时在调模型的朋友数」，云电脑多数时间在桌面、命令、浏览器上，不一直调模型；与 `max_factor`（2）同一思路。F = 0 时 S_g = 0（本机算力撑不起分享，不开云电脑）
S_n = ⌊U / b⌋                 b = 每台最低出站带宽（默认 20 Mbit/s）；U 未知则不设
S_a = a                        可选
G   = min(S_c, S_m, S_d, S_g, S_n, S_a)；G ≥ 1 才开放入口，否则开关置灰并给出最紧的那一项作原因
```

**准入（新开一台、配额 q）**：同时满足

```
Σ q_c(已有) + q_c ≤ o_c·pool_c      Σ q_m(已有) + q_m ≤ pool_m      Σ q_d(已有) + q_d ≤ pool_d
台数 + 1 ≤ min(S_g, S_n, S_a)        该成员的台数 + 1 ≤ per_member
```

「已有」包括已停止但仍在 7 天保留期的云电脑的**磁盘**（它们占着数据卷），不再占 CPU / 内存。

**每台配额怎么取**：分享者没改时从 q0 起算；若按 q0 算出的 G 小于 S_g（资源比模型名额先紧），就把 q 向 q_min 缩：

```
s = min(1, o_c·pool_c / (S_g·q0_c), pool_m / (S_g·q0_m), pool_d / (S_g·q0_d))
q = max(q_min, 向下取整到步长(q0·s))
```

反过来资源有富余（G 被 S_g 卡住），分享者在「调整」里能选的上限 = `min(q_max, pool / S_g)`，界面上限由它给出。连 q_min 都放不下一台，入口置灰。

**压力下的行为**（沿用 `diskspace.py` 的分级）：磁盘到 `low` 拒绝新开；到 `critical` 暂停所有云电脑并通知分享者；池缩小（分享者本机变忙、`MemAvailable` 下降）时**不杀已运行的**，只拒新开；`MemoryMax` / `TasksMax` / `CPUQuota` 是每台硬顶，`pam-guests.slice` 再设整体顶，防多台合起来压垮本机。

**GPU / 显存**：不分给云电脑。它们只通过 N → F → S_g 影响名额（显存带宽决定本机能同时为多少个朋友提供模型）；没有 GPU 的主机 N 取默认，F 随之变小。**带宽**：U 进名额公式，但执行靠计量（`IPAccounting`）+ 超额暂停，不是 `tc` 硬限速（`tc` 属于宿主网络改动，不做；`leases.yaml` 记录 daheng 经 UniVPN 的上行很慢，约 0.7 MB/s，这类机器应由分享者填一个很低的 U，`S_n` 随之变小）。

**示例一：daheng（实测数字，2026-11-15 晚）**

| 量 | 值 | 池 / 名额 |
|---|---|---|
| C | 128 | `pool_c = min(32, 124) = 32` → `S_c = ⌊2·32/2⌋ = 32` |
| M / Ma | 1133 GB / 约 991 GB | `pool_m = min(283, 991 − 113) = 283` → `S_m = ⌊283/4⌋ = 70` |
| D / Dt | 约 290 GB / 约 3.5 TB | `floor_d = max(40, 175) = 175`；`pool_d = min(145, 290 − 175) = 115` → `S_d = ⌊115/20⌋ = 5` |
| N / F | N=4 → F=2（运行时覆盖 `share_host=3` 时 F=3） | `S_g = 4`（覆盖时 6） |
| U | 未设 | 不限 |

`G = min(32, 70, 5, 4) = 4`（有覆盖时 `min(32, 70, 5, 6) = 5`）。最紧的是模型并发名额，其次是磁盘；daheng 的根分区已用约 92%，磁盘才是真实瓶颈，**本文不动它的磁盘**。

**示例二：一台小主机**（假设值，仅演示规则）：C=8，M=16 GB，Ma=10 GB，D=100 GB，Dt=500 GB，F=1。`pool_c = min(2, 4) = 2` → `S_c = ⌊2·2/2⌋ = 2`；`pool_m = min(4, 10 − 8) = 2` → 按 q0 `S_m = 0`，入口置灰，原因「内存不够」；缩到 q_min（1, 2, 10）后 `S_m = 1`、`S_c = 4`、`pool_d = min(50, 100 − 40) = 50` → `S_d = 5`，`S_g = 2`，`G = 1`。同一套规则在不同机器上给出不同台数和不同每台配额，不需要改代码。

对外暴露：`cloudpc.capability` 返回 `{available, slots_left, G, binding（最紧的一项）, quota_default, quota_min, quota_max, reason}`，Web / Android 的开关、配额一行、置灰原因都读它。


---

## 5. 安全模型

### 5.1 朋友在云电脑里能做什么 / 不能做什么

| 能 | 不能（由哪一层挡） |
|---|---|
| 在自己的数据卷里读写、装包（pip / npm 装到自己目录）、跑任意命令（命令再进一层 bwrap：根只读、只写工作区） | 读分享者的任何文件：精简根不含 `/home`、`/root`、`/var/lib/docker`、`/etc` 敏感项；数据卷独立；用户是 `pam-g-<id>` 而不是 `ai`（`/home/ai` 是 755，所以**必须**用精简根而不是 `--ro-bind / /`） |
| 开云浏览器（Xvfb + Chromium + noVNC，经分享者的 Core 之外的自己的 Core 鉴权转发） | 连分享者的局域网 / tailnet / 本机 127.0.0.1 服务：私有 netns + `prohibit` 路由 + `--disable-host-loopback`（构造性） |
| 访问公网：**完整 TCP / UDP**（用户已定），但封邮件 / 文件共享类端口并计量（问题 4） | 看到或杀掉分享者的进程：pid ns；也看不到别的云电脑（各自 pid / net / mnt ns，各自用户） |
| 用分享给他的那份模型额度 | 绕过额度：模型调用必须经分享通道，限额在分享者的 Core 里再执行一遍（`store.check`）；客座配置里关掉 `compute_share`（不能再转分享）、`cloudpc_host`（不能递归开）、`deploy` 类模块 |
| 用完整桌面（桌面环境、窗口、文件、终端、浏览器） | 装系统软件（没有 root，不能 apt；只能用户级安装）；桌面的 VNC / websockify 端口在沙箱回环上，从沙箱外直接连不到，只能经自己的 Core 鉴权的网关 |
| 导出自己的数据 | 停掉 / 重启自己所在的 unit、改自己的限额：unit 在系统级，用户没有权限；`NoNewPrivileges=yes`、能力集为空 |

### 5.2 逃逸面与对策

| 面 | 现实风险 | 对策 | 残余 |
|---|---|---|---|
| 内核漏洞（userns / 命名空间 / 网络栈） | 共享内核；必须允许非特权 userns（daheng 已开）才能嵌套 bwrap | 最小化可达 syscall（`SystemCallFilter`、能力集清空、`no_new_privs`）；逃逸后是低权限用户而不是 `ai`；内核及时更新；微型 VM 选项见第 3 节 V 行（本轮不选） | 内核 0-day 仍可能提权，这是本类路线（docker 同样）共有的 |
| 沙箱配置错误（精简根漏挂 `/home` 等） | 最常见的真实事故 | 验收里有「逃逸探测」脚本（第 10 节）：以朋友身份在沙箱内尝试读 `/home/ai`、连 `192.168.199.x` / `100.x` / `127.0.0.1:端口`、读 docker.sock | 需要在有 Linux 的测试机上跑（本机 Mac 不行；daheng 需用户批准） |
| 资源耗尽 | fork 炸弹、吃内存、写满磁盘、打满 IO / CPU | `TasksMax`、`MemoryMax` + `MemorySwapMax=0`、`CPUQuota`、`IOWeight`；磁盘用定长稀疏镜像（硬上限）；`pam-guests.slice` 整体再设上限，防止 3 台合起来压垮；daheng 的 `host-stall-recorder` 对 `>200%` CPU 的非保护进程会 `renice 15`（`leases.yaml`），只降优先级不杀 | 带宽没有硬限（见下） |
| 出站滥用（从分享者的公网 IP 扫描、发垃圾邮件、DDoS） | 云电脑的流量出口是分享者的 IP，**责任落在分享者身上** | netns 里 nft 封 25 / 465 / 587 / 445 / 139 等；每台出站连接数与速率上限；`IPAccounting` 超额暂停并通知分享者；可选更严的「只放 HTTP(S)」档位（问题 4，非默认）；每台出站日志（目标 IP / 端口 / 字节）本机留存 | 带宽硬限需要 `tc`，属宿主网络改动，**不做**；靠连接数 / 字节数计量 + 暂停 |
| 公开入口滥用（`/v1/guest/start` 类） | 原型不需要登录、限流靠易伪造的头（P7） | 口令门槛保留；限流改成「令牌桶 + 口令维度」，IP 取自 `X-Forwarded-For` 仅当来自可信代理；连续失败冻结该口令一段时间；总名额 G（第 4.7 节）与每成员台数上限 | 口令泄露 = 一个成员名额被占；分享者可停用 |
| 分享通道被滥用做代理 | 云电脑里的程序把模型通道当出口 | 模型通道只接 OpenAI 兼容请求，不是通用代理（`compute_share/forward.py`） | 无新增 |
| 数据外泄（朋友的数据） | 数据在分享者的磁盘上，分享者作为 root 能读 | 按 `CLOUD-PC.md` 已定：兑换时**不**单独提示；技术上做到「分享者的 Familiar 界面不提供读朋友数据的入口」，但 root 能读这一点无法技术消除 | 这是产品取舍，已由用户定；文档里如实记录 |
| 误动宿主网络（含 172.21） | 沙箱外壳里的「拒绝私网」规则若误跑在宿主网络命名空间，会改宿主路由 | 第 13.3 节：规则只在 `bwrap --unshare-net` 的子进程里执行；执行前断言「当前只有 lo 与 tap0」；助手不接受任何网络参数；创建前后宿主网络快照比对 | 靠守卫测试 + 运行时断言，没有第三方保险 |
| 桌面会话滥用 | 完整桌面让朋友有更多本地可执行面（终端、浏览器、窗口） | 全部在同一个低权限用户、同一份资源配额和私有网络里；桌面只经自己 Core 鉴权的网关出来；多开不会额外占宿主端口 | 内核面同上 |
| 助手提权 | `pam-guest-ctl` 若可被滥用就是一个 `ai` → root 的洞 | 助手只接受 `create <gid> <cores> <mem> <disk>` / `pause` / `resume` / `stop` / `remove` / `status`，参数全部校验（gid 正则、数值范围）；不接受路径 / 命令；所有目录固定在 `/var/lib/pam-guests/` 下；sudoers 只放行这一个脚本；日志落 `journald`；有 `--check` 只读模式 | `ai` 已有 `NOPASSWD` sudo（daheng），所以这层只是**防 bug**，不是对 `ai` 被攻破的防护 |

### 5.3 与「不动容器网络 / 不改路由」规则的关系

A 路线不创建 docker 网络、网桥、veth、路由、iptables 规则。slirp4netns 是用户态进程，netns 里的路由 / nft 只存在于云电脑自己的网络命名空间，随进程消失。宿主的路由表、docker 网络、防火墙链**一律不动**。保留 172.21 不需要特别处理，因为没有任何地址被分配出来。

netns 里仍要拒绝（`prohibit`）私网地址段，其中 `172.16.0.0/12` **覆盖** 172.21：这是防朋友的进程**连**到分享者的内网，不是创建、占用或修改宿主上的任何网络对象；规则只存在于云电脑自己的网络命名空间里，随进程消失，线上已有同样做法（`browser/runtime.py:35` 的 `PRIVATE_NETS` 在 `_BWRAP_INNER` 里 `ip route add prohibit`；该脚本先要求 `ip -4 route show default` 里有 `tap0` 才继续，宿主上没有 tap0 默认路由，会 `exit 97`，天然不会在宿主上执行）。slirp4netns 自己给 netns 的是 `10.0.2.0/24`，只在 netns 里，不进宿主路由表（推断：slirp4netns 是用户态实现，与 daheng 上现有云浏览器的运行方式一致；本次没有起沙箱复核）。

按用户「千万不能用 172.21」的最严格读法，这一条是否可接受需要用户确认（第 12 节问题 2）；接受的前提是第 13.3 节的运行时断言和守卫测试。

---

## 6. 实现要点（推荐路线）

### 6.1 一次性安装助手（root）

分享者要在服务器上以 sudo 运行一次 `ops/cloudpc/install_cloudpc_host.sh`（沿用 `install_browser_linux.sh` 的模式：`sudo -E` 运行、幂等、`--check` 只读、`--remove` 回滚）。它做：

1. 建系统用户前缀 `pam-g-`（按需建，每台一个）、目录 `/var/lib/pam-guests/`（root 属主，0755，各台子目录 0700 归各自用户）。
2. 安装 `pam-guest-ctl`（固定动作的 root 助手）和 sudoers 片段（只放行它，限定调用者为跑 Core 的用户）。
3. 安装 `pam-guests.slice` 和 `pam-guest@.service` 模板（`CPUWeight`、`MemoryMax`、`TasksMax`、`NoNewPrivileges`、`CapabilityBoundingSet=` 空、`ProtectSystem`、`PrivateTmp`、`Restart=on-failure`、`WantedBy=multi-user.target` 使宿主重启后自动恢复）。
4. 磁盘硬上限：每台创建时 `fallocate` / 稀疏文件 + `mkfs.ext4` + `mount -o loop,nosuid,nodev`，挂载点在 `/var/lib/pam-guests/<gid>/data`；删除时 `umount` + 删文件。没装助手时退化为软限制（Core 周期 `du` + 已有的 `disk_low` 护栏，超限暂停并通知），入口显示「空间上限为尽力而为」之类的**内部状态**，不对用户展示解释文案。
5. 只读自检（`--check`）：cgroup v2 与控制器、`systemd-run`、bwrap / slirp4netns / setpriv / ip / nft 是否存在、`user.max_user_namespaces`、剩余磁盘、`/dev/kvm`；任何一项缺就给 `cloudpc.capability` 一个明确原因（入口那一行灰字的来源）。

6. 构建只读云电脑根目录（每个发布版一份，所有云电脑共用）：最小系统 + Python 运行时 + 发布版 Core + 桌面软件（XFCE、Xvfb、x11vnc、websockify、noVNC、字体）+ Playwright Chromium。**不含 `/home`、`/root`、`/etc` 敏感项、docker.sock**。

**用户已同意（11-15）**：一次性 sudo 安装助手；在 daheng 上新建独立用户。落地时仍按 `leases.yaml:30`「新起进程 / 容器 / Blender 等重负载，先申请：项目、卡偏好、显存 GB、时长、端口、可否被抢占」和 `leases.yaml:71`「新建用户、改账号前找调度」通知调度；**本文不动手，也不在 daheng / heyi 上起任何东西**。安装助手的 `--check` 只允许使用第 0 节白名单里的只读命令。

### 6.2 客座实例怎么起

```mermaid
sequenceDiagram
    participant F as 朋友手机
    participant H as 分享者的 Familiar（cloudpc_host）
    participant CTL as pam-guest-ctl（root 助手）
    participant U as pam-guest@gid（系统 unit）
    participant R as 连接服务

    F->>R: 要一个配对码
    F->>H: 开云电脑（口令 + 配对码 + 一次性凭证）
    H->>H: 校验口令有效、成员、名额、限流、资源余量
    H->>CTL: create gid cores mem disk
    CTL->>CTL: 建用户、建定长数据卷并挂载、写限额 drop-in
    CTL->>U: 启动
    U->>U: 精简根 + 私有网络 + 清能力，启动客座 Core
    U->>R: 客座 Core 带配对码注册
    F->>R: 等配对完成，凭一次性凭证登录
    F->>U: 经连接服务连到自己的云电脑
    F->>U: 兑换口令，模型走共享算力通道
    H-->>F: 四行进度（来自 pam-guest-ctl status 与 Core 的 STEP 行）
```

- **共享代码与依赖**：每个发布版在 `/opt/pam-guest/releases/<版本>/` 一份只读的 Core 代码和 venv（由安装助手预热，类似原型的预热镜像）；每台云电脑的 unit 把它只读绑定进精简根，只有数据卷可写。这样「装 Core」一步不再重装依赖（原型里这一步不预热 217 s，预热后安装 30 s；共享只读 venv 后应更短——推断，需实测）。朋友装的 Python 包进自己的数据卷。
- **升级**：新发布版装到 `releases/<新版本>/`，停机（`pam-guest-ctl stop`）、换符号链接、起机（数据卷不动）；失败回到上一版（沿用 `install_core.sh` 升级失败退回的做法）。分享者的 Core 发版时批量滚动，可按「暂停中的先升、运行中的在空闲时升」排队。
- **客座配置模板**：数据目录里 `config.toml` 由控制面写入：`[modules]` 关 `compute_share`、`cloudpc_host`、`guest_host`、`deploy`；`[exec]`、`[browser]` 的限额；`[browser] via_egress`（可选，第 12 节问题 4）；中继 / 分享通道地址；节点 id `guest-<gid>`。claim 只经 0600 文件和 `--secrets-stdin`（沿用原型），装完删除。

### 6.3 网络与出站

1. 外层启动器（新模块 `core/src/pam/sandbox_net.py`，从 `browser/runtime.py:212-270` 抽出）：`bwrap --unshare-user --unshare-pid --unshare-ipc --unshare-uts --unshare-net --die-with-parent` + 外面挂 `slirp4netns --configure --disable-host-loopback`，netns 里等到默认路由再 `ip route add prohibit` 私网 / CGNAT / 链路本地 / 回环，nft 封端口，最后 `setpriv` 清能力再 `exec` 客座 Core。
2. 客座 Core 里的命令沙箱和浏览器沙箱照旧再嵌一层（它们自己的 `--unshare-net` + slirp4netns 在客座 netns 里再起一层；**嵌套是否成立没有验证**，列入第 10 节的第一批验证项；若不成立，退化方案是客座 Core 里这两层只用 `--unshare-pid` 和文件系统隔离，网络隔离由外层承担，朋友的命令和浏览器共用客座 netns）。
3. DNS：沿用 slirp4netns 的 `10.0.2.3` 转宿主解析（`runtime.py` 现有做法）；解析结果落在被 `prohibit` 的地址上同样不通（防 DNS 重绑定）。
4. 可选更严档位「只放网页类流量」（问题 4，**非默认**；用户已定默认完整上网）：同一套外壳，netns 里不给通往 slirp 的默认路由，只留一个 unix socket 通往宿主侧出站代理（`browser/egress_relay.py` 已有同类做法），代理拒绝私网目标、可按域名放行、可计量限速。
5. 每台限出站连接数、日志与字节计量；超额暂停。
6. **完整上网 = 全 TCP / UDP 出站，但不通分享者的内网和 tailnet**：私有 netns 里 `prohibit` 10/8、172.16/12、192.168/16、100.64/10（tailnet 与 CGNAT）、169.254/16、127/8，且 slirp4netns 带 `--disable-host-loopback`；DNS 解析到这些地址同样不通。所有这些规则只在沙箱私有 netns 里创建（第 13.3 节）。

### 6.4 磁盘配额

daheng 是 ext4 单分区、无 project quota、92% 已用，**没有现成硬配额**。可选：

| 做法 | 硬 / 软 | 前提 | 取舍 |
|---|---|---|---|
| 每台一个定长稀疏 ext4 镜像，loop 挂载（推荐） | 硬 | root 助手能 `mount` | 稀疏文件按实际写入分配，3 台 × 20 G 不会一次占满；`fsck` / 备份是整个文件；`rm` 即回收 |
| `tmpfs` 做工作区 | 硬 | 占内存 | 不适合 20 G |
| Core 周期 `du` + 超限暂停 | 软 | 无 | 超限前有窗口期，写入速度 × 采样间隔 |
| 迁移到 xfs / btrfs | 硬 | 改分区 | 不在本方案范围 |

### 6.5 持久化、故障与回收

```mermaid
stateDiagram-v2
    [*] --> 创建中: 朋友兑换口令并请求
    创建中 --> 运行中: 注册成功、模型可用
    创建中 --> 已删除: 失败，清理自己建的资源
    运行中 --> 已暂停: 分享者暂停 / 额度用完 / 空间满 / 出站超额
    已暂停 --> 运行中: 继续
    运行中 --> 已停止: 踢人 / 撤销 / 到期
    已暂停 --> 已停止: 踢人 / 撤销 / 到期
    已停止 --> 运行中: 7 天内恢复（朋友重新兑换，或分享者重新发口令）
    已停止 --> 已删除: 满 7 天自动清 / 分享者提前清空
    已删除 --> [*]
```

| 情况 | 处理 |
|---|---|
| 客座 Core 崩溃 | `Restart=on-failure` 带退避；连续失败 N 次转「已暂停」并在成员行显示 |
| 宿主重启 | unit `WantedBy=multi-user.target`，开机自动恢复；数据卷挂载由助手的 `ExecStartPre` 完成 |
| OOM | cgroup 杀掉超限进程，`memory.events` 里计数；同一个 unit 内重启；`rlimits.py` 里读 `memory.events` 的做法可复用来给朋友一句话原因 |
| 磁盘满 | 暂停 + 成员行「空间满了」；朋友端看到「云电脑暂停了」 |
| 分享者撤销 / 踢人 / 到期 | 立刻停机；**数据保留 7 天**（`retain_days`，默认 7，写入登记表 `retain_until`；成员行显示「已停止 · 7 天后清空」），期满由清理器（每天一次）清空；期间只占数据卷的已写入空间，不占 CPU / 内存；分享者可提前「停用并清空」；恢复 = 重新挂载数据卷并启动 |
| 分享者删除 | `umount` + 删数据卷 + 删用户；只能删自己登记过的（命名前缀 `pam-g-` / `pam-guest@` + 登记表对得上），**绝不动别的东西**（对应 R3「仅可回滚本次新建且可明确归属的资源」） |
| 孤儿对账 | Core 启动和每小时：登记表 vs 系统里的 `pam-guest@*` unit vs `/var/lib/pam-guests/*` 目录；多出来的先报告再按分享者确认清理，不自动删 |
| 分享者的 Core 停机 | 云电脑继续跑（它们是独立 unit），但管理入口不可用；清理器随 Core 恢复继续执行 |

---

## 7. 与优先级档位的关系

用户已定：**朋友请求最高第 3 档，不得占用分享者本机 1、2 档**。

- 客座 Core 的所有模型请求都经分享通道回到分享者的 Core，在 `forward.py` 里由 `model_gate.friend_tier` 封顶到第 3 档（需要先合入 `claude/task-admission-gate`，见 4.5）。
- 客座 Core 自己的「用户当面」请求在**它自己的**模型门里是第 1 档，但到了分享者这一侧就是第 3 档——所以朋友在分享者很忙时聊天会变慢。这是已定规则的直接后果，不是 bug。
- 云电脑占的是 CPU / 内存 / 磁盘，不是模型档位，用 cgroup 管：`pam-guests.slice` 的 `CPUWeight` 远低于默认值，总内存设上限。分享者本机 Core、Strata、`familiar-*` 单元所在的 slice 不受影响。

---

## 8. 与规则（R3）的逐条核对（A 路线）

| R3 要求 | A 路线 |
|---|---|
| 不得分配、使用、覆盖路由到或影响 172.21.0.0/16（用户 11-15 升级为「千万不能用」） | 不创建任何网桥 / 路由 / 地址；沙箱私有 netns 里的 `prohibit` 只影响沙箱内部（第 5.3、13.3 节）；守卫测试 + 创建前后网络快照比对（第 13 节） |
| 新建或修改容器网络前先只读检查路由表和 IPAM | 不涉及容器网络；但安装助手 `--check` 仍然只读输出路由表、`docker network ls`（若有 docker）的快照，作为部署记录 |
| 重叠 / 不可确认时 fail-closed | 助手 `--check` 发现自己无法确认（比如读不到路由表）就拒绝启用入口 |
| 最小回滚、只回滚自己建的资源 | `--remove` 与 `guest.remove` 只删登记表里的 unit / 用户 / 目录，严禁触及 172.21 与别人的服务 |

---

## 9. 如果选 docker（路线 B）：怎么满足规则

用户已定「172.21 千万不能用」，所以**唯一合规的 docker 用法是 D4：`--network none` + 宿主侧出站代理**。其余用法都被排除：

| 用法 | 是否可用 | 理由 |
|---|---|---|
| D1 默认桥接 `docker0`（172.17） | 不用 | 不隔离分享者内网（P1）；虽然现在的 `docker0` 在 172.17，但等于继续依赖 docker 的自动分配 |
| D2 新建自定义网络 | **排除** | 新建网络要么靠 docker 自动分配（daheng 上下一个空闲 `/16` 正是 `172.21.0.0/16`，见 2.1），要么显式 `--subnet`（被守卫禁止出现）；两者都是「动容器网络」 |
| 设 `default-address-pools` / `bip` | **排除** | 要改 `daemon.json` 并重启 docker；daheng 上 `Live Restore Enabled: false`，重启会让现在在跑的 26 个容器全部停掉 |
| `--network host` | 不用 | 云电脑直接用宿主网络，无隔离 |
| D4 `--network none` + 宿主出站代理 | **唯一可用** | 容器里没有网卡，宿主上不创建任何网络对象 |

D4 的做法与限制：

1. 容器 `--network none`；出站经一个 unix socket 挂进容器的代理，代理在宿主侧拒绝私网目标、可按域名放行和计量。客座 Core 与 Chromium 都走 `HTTP(S)_PROXY`。**代价：只支持 HTTP(S) / CONNECT 类流量，ssh、`git@`、裸 TCP / UDP 不通，满足不了用户已定的「完整上网」**（第 3.5 节的冲突）。
2. 想在 B 里拿到完整 TCP / UDP 而不新建 docker 网络，只剩「在容器 netns 里挂 slirp4netns」（由宿主 root 按容器 pid 接）或 tun2socks + `NET_ADMIN`：等于在 docker 里重做路线 A 的网络，同时还保留 docker 的权限面，不推荐。
3. 容器参数：`--cap-drop ALL --security-opt no-new-privileges --read-only --pids-limit --memory --memory-swap --cpus`、非 root 用户（`--user`）、数据卷挂载、禁止挂 docker.sock、label 标记（`pam.guest=1`）并且**只对带这个 label 的容器做任何操作**。
4. 命令和浏览器：内层 bwrap 起不来（P4），需 `PAM_EXEC_BWRAP=0`、`PAM_BROWSER_BWRAP=0`、Chromium `--no-sandbox`；容器成为唯一一层。
5. Core 要进 docker 组（宿主 root 等价）或经 root 助手代起容器。
6. 磁盘：ext4 上同样没有硬配额，需要定长卷。
7. 完整桌面：同一套软件装进镜像（1–2 GB 级）。

守卫（第 13 节）对 B 的约束：`docker run` 的 `--network` 值只能是 `none`；`docker network create / connect / disconnect / rm / prune`、`--subnet`、`--ip-range`、`--gateway`、`--bip`、`--fixed-cidr`、`default-address-pools`、`-p / --publish`、compose 的 `networks:` 全部命中即失败。

---

## 10. 验收标准（可测试的功能清单）

分三类；「Linux 测试机」指一台一次性的 Linux（含 KVM 的云主机即可），不是 daheng / heyi。

### 10.1 功能

1. 分享者在「新建分享」里能开「同时送一台云电脑」，改配额；机器不具备条件时开关置灰并给出原因；名额满时置灰。
2. 朋友凭口令（只有手机）在设定的时间内完成：四行进度 → 就绪 → 能聊天、能调模型（用的是分享的额度）。
3. 朋友的云电脑里：聊天、记忆写入与召回、创建目标、创建定时任务并到点触发、执行命令（输出回显）、云浏览器能开网页并经 noVNC 接管。
4. 同一成员重复兑换不会多开；不同成员各一台；总名额满返回明确错误；口令撤销 / 过期后不能新开。
5. 暂停 / 继续 / 调整配额 / 停用并清空：状态正确，清空后数据目录、用户、挂载、unit 全部消失。
6. 踢人 / 撤销分享 / 到期：对应云电脑立刻停；数据保留 7 天，7 天内可恢复，满 7 天自动清空；分享者可提前清空。
7. 宿主重启后，未删除的云电脑自动回来；分享者的 Core 重启不影响云电脑运行；孤儿对账能发现多余 / 缺失项并只报告。
8. 升级：从版本 A 滚到版本 B 数据不丢；失败时退回 A。
9. 导出：朋友能把自己的数据导出并导入自己电脑上的 Familiar。
10. **完整桌面**：手机打开云电脑，看到桌面；能开终端、文件管理、浏览器、文本编辑；窗口能移动和缩放；能粘贴一整段文字；断线重连后桌面会话还在；多台同时开不互相占端口、不影响宿主已占的 display / VNC / websockify 端口。
11. **名额与配额按主机资源**：在不同资源的 Linux 测试机上（调整 cgroup / 磁盘大小模拟小主机），`cloudpc.capability` 的 `G`、最紧项、每台配额与第 4.7 节公式一致；超出准入的新开请求被拒；池缩小时不杀已运行的；磁盘到 `critical` 暂停全部。
12. **7 天保留**：停机后第 6 天仍可恢复且数据在；第 7 天后清理器清空；清空只动登记表里有名字的东西。

### 10.2 隔离与限制（以朋友身份在沙箱里执行）

1. 读 `/home/<分享者>`、`/root`、`/etc/shadow`、`/var/lib/docker`、docker.sock、别的云电脑的目录：全部失败。
2. 连局域网地址、tailnet 地址、宿主 `127.0.0.1:任意端口`、宿主 tailnet / 局域网地址上的 Core 端口、`169.254.169.254`：全部不通；**完整上网**：公网 TCP（80 / 443 / 22）、UDP（DNS 之外的 UDP 流）、IPv4 域名解析都通；25 / 445 被封（问题 4）。**不得向 172.21 任何地址发探测包**：测试用的内网目标只用局域网 / tailnet 里已有的真实地址或 netns 内的假地址（`10.0.2.x`）。
3. 解析到私网地址的域名（DNS 重绑定）：不通（用测试域名指向 10.0.2.x 一类沙箱内地址，不用 172.21）。
4. fork 炸弹：被 `TasksMax` 挡住，宿主与其他云电脑不受影响。
5. 内存占满：被 `MemoryMax` 杀，`MemorySwapMax=0`；其他服务不受影响。
6. 写满 20 G：硬上限生效，宿主根分区剩余不变（软限制路径则在采样间隔内暂停）。
7. CPU 满载：不超过配额；`pam-guests.slice` 整体不影响分享者本机 Core、Strata 的响应（对比前后延迟）。
8. 在沙箱里调用 `systemctl`、`sudo`、`mount`、创建新的网络接口、加路由、改自己的限额：全部失败。
9. 两台云电脑互相：看不到对方进程、读不到对方文件、连不到对方（各自 netns）。
10. **嵌套验证**：客座 Core 里的命令沙箱（bwrap）和云浏览器（bwrap + slirp4netns + Chromium 自身沙箱）在外层沙箱里都能起来；起不来按 6.3 的退化方案并更新本文。

### 10.3 规则与记账

1. 整个过程中宿主路由表、`docker network ls`（含 IPAM）、`iptables-save`、`ip -br addr` 的前后快照**逐字一致**（第 13.3 节快照对比）；`172.21.0.0/16` 没有出现在任何路由、网络、规则里。
1a. **守卫测试全部通过**（第 13 节）：`core/tests/test_guard_172_21.py` 与 `ops/cloudpc/guard_172_21.py` 在 CI 与 pre-push 里运行；构造的违规样例（`docker network create`、`--subnet 172.21.0.0/16`、`default-address-pools`、`ip route add 172.21.…`、`iptables -A … 172.21…`）全部被拦住，合规样例全部通过。
2. 朋友请求在分享者一侧最高第 3 档：分享者本机用户请求在朋友请求同时在跑时，排队时间不变（沿用任务闸门文档的测试思路）。
3. `usage` 表里朋友的请求是 `source=share_out`、`peer=<成员>`，`usage.reconcile` 的 `share_out` 对得上；云电脑资源计量显示在成员行。

---

## 11. 实现步骤与文件清单（按功能模块，不估时间）

| 模块 | 内容 | 新增 / 改动文件 |
|---|---|---|
| 0 前置 | 合入任务闸门（`friend_tier` 封顶）；确认统一记账的 `share_out` 行；在 Linux 测试机上先做嵌套验证（10.2-10）和隔离探测 | 分支合并；`e2e/cloudpc/verify_isolation.sh`（新） |
| 1 沙箱外壳 | 把 `browser/runtime.py` 的 netns + slirp4netns + prohibit + 清能力抽成公共函数，供浏览器和客座 Core 共用；精简根构造；egress 策略（nft 端口、连接数） | `core/src/pam/sandbox_net.py`（新）；`core/src/pam/browser/runtime.py`（改，改调公共函数）；`core/tests/test_sandbox_net.py`（新） |
| 2 root 助手与装机 | `pam-guest-ctl`（固定动作、参数校验）、sudoers、`pam-guests.slice`、`pam-guest@.service`、`pam-guest-run`（外壳入口）、装机 / 自检 / 卸载脚本 | `ops/cloudpc/pam-guest-ctl`、`ops/cloudpc/pam-guest@.service`、`ops/cloudpc/pam-guests.slice`、`ops/cloudpc/pam-guest-run`、`ops/cloudpc/install_cloudpc_host.sh`、`ops/cloudpc/README.md`（均新） |
| 3 控制面 | 接替原型 `guest_host`：能力探测、准入（口令 / 成员 / 名额 / 限流）、登记（kv `cloudpc.guests`）、状态（STEP 行 + `pam-guest-ctl status`）、HTTP / RPC、孤儿对账、保留期清理 | `core/src/pam/cloudpc_host/`（新：`__init__.py`、`driver.py`、`linux_driver.py`、`admission.py`、`reaper.py`）；`core/src/pam/modules/REGISTRY.toml`；`core/src/pam/app.py`、`gateway.py`、`rpc.py`（接线，同原型）；`core/tests/test_cloudpc_host.py`（新，假 driver） |
| 4 客座 Core 安装与配置 | `install_core.sh` 增加「在沙箱里安装」模式（不建 user unit、数据目录参数、`--secrets-stdin` 已有）；客座配置模板；共享只读发布目录与预热 | `core/scripts/install_core.sh`（改）；`core/src/pam/cloudpc_host/guest_config.toml`（新）；`ops/cloudpc/prepare_release.sh`（新） |
| 5 分享衔接 | 分享 spec 加 `cloudpc`；`check_limits` 校验；成员 ↔ 云电脑绑定；踢人 / 撤销 / 到期钩子；`share.list` 带云电脑状态与地址 | `core/src/pam/compute_share/store.py`、`__init__.py`（改）；`proto/CONTRACT.md`（改，新增「云电脑」节）；`core/tests/test_compute_share.py`（加用例） |
| 6 资源计量与记账 | `IPAccounting`、`memory.peak`、数据卷占用采样；成员行展示；不进 `usage` 表 | `core/src/pam/cloudpc_host/metrics.py`（新） |
| 7 Web / Android | 新建分享页开关与配额；成员行状态与操作；朋友端首次打开流程（复用原型 `GuestSetup` / `GuestJoin`，改文案） | `web/src/pages/ShareCompute.tsx`、`web/src/lib/shareCode.ts`、`web/src/lib/modules.ts`（改）；`android/app/src/main/java/dev/yoli/pam/ownmachine/GuestSetup.kt`、`ui/GuestJoin.kt`、`ui/ShareScreens.kt`、`ui/FirstOpenScreen.kt`、`res/values/strings_guest.xml`（来自原型分支并改）；`web/test/shareCode.test.ts` |
| 8 文档与台账 | 本文；`phone-only.md` 改指向本文；`ARCHITECTURE_FEATURE_LEDGER.md` 更新「不用 docker」一行的范围说明（只针对 Core 自身部署） | `docs/design/cloud-pc-sandbox.md`、`docs/design/phone-only.md`、`ARCHITECTURE_FEATURE_LEDGER.md` |
| 9 端到端 | 沿用原型的 `e2e/phone_only/drive.py`，加隔离探测与生命周期用例 | `e2e/cloudpc/drive.py`、`e2e/cloudpc/verify_isolation.sh`（新） |
| 10 完整桌面 | 共享只读根目录的桌面软件集；桌面会话（Xvfb + XFCE + x11vnc + websockify）的启停与健康检查；`/v1/desktop/*` 网关路由；`vnc.html` 的 `mode=desktop`；剪贴板 / 输入法 | `core/src/pam/desktop/`（新）；`core/src/pam/browser/http.py`、`core/src/pam/browser/vnc.html`（改，抽公共部分）；`ops/cloudpc/build_rootfs.sh`（新）；`core/tests/test_desktop.py`（新） |
| 11 名额与配额 | 第 4.7 节的采集、池、名额、准入、配额缩放与压力行为；`cloudpc.capability` | `core/src/pam/cloudpc_host/capacity.py`（新，复用 `concurrency.py`、`diskspace.py`、`compute_share.max_shared_concurrency`）；`core/tests/test_cloudpc_capacity.py`（新；含 daheng 数字和小主机两个示例作为用例） |
| 12 172.21 守卫 | 第 13 节的静态扫描、运行时断言、快照对比、只读命令白名单 | `ops/cloudpc/guard_172_21.py`（新）；`ops/cloudpc/readonly_whitelist.txt`（新）；`core/tests/test_guard_172_21.py`（新）；`ops/verify_build.sh`、`.githooks/pre-push`（改，接入）；`core/src/pam/sandbox_net.py` 里的 `assert_private_netns()` |

原型分支 `claude/fix-0394-phone-only` 里**可直接挑选复用**的：准入逻辑（口令校验、限流、名额、STEP 行解析）、HTTP / RPC 形状、`REGISTRY.toml` 条目、`CONTRACT.md` 草稿、Android 与 Web 的朋友端流程和测试、`e2e/phone_only/drive.py`；**要替换**的：`Docker` 类、`START_SH`、`docker run` 参数、`ops/guest_image.sh`。

---

## 12. 仍需用户拍板的问题

原 8 个问题里，网络范围（原问题 2）、保留期（原 3）、桌面（原 4）、sudo 与新建用户（原 5）、名额（原 6）已由用户 11-15 回答，写入第 0.1 节。尚未回答的和因新决定产生的新问题如下：

### 问题 1：确认路线

| 选项 | 说明 |
|---|---|
| A. 路线 A：独立 Core 进程 + 低权限用户 + 系统级 cgroup + bwrap + slirp4netns（推荐） | 完整上网、不建网桥、桌面软件共享一份只读根目录；朋友没有 root |
| B. 路线 B：docker，仅 `--network none` + 宿主出站代理 | 镜像分发和 `apt install` 方便；**只有 HTTP(S) 出站**，满足不了「完整上网」，要满足得额外挂 slirp4netns；Core 进 docker 组 |
| C. 先 A，以后另开 B 作为可选后端 | 控制面做成「驱动」接口（`driver.py` / `linux_driver.py`），两者可换 |

推荐 **A**（C 的接口形态保留，不实现 B）。理由：用户已定完整上网，B 满足不了；要满足就要碰网络或重做 A 的网络；而网络和 172.21 是最敏感的部分。

### 问题 2：沙箱私有网络里的「拒绝私网」规则，是否符合「172.21 千万不能用」

完整上网但不通内网 / tailnet，在不新建宿主网桥的前提下，只能靠云电脑**自己的私有网络命名空间里**拒绝私网段。拒绝 `172.16.0.0/12` 在字面上**覆盖了** 172.21。它不创建、占用或修改宿主上的任何东西，线上云浏览器已经这样跑（`browser/runtime.py:35`）。

| 选项 | 说明 |
|---|---|
| A. 接受，附带第 13.3 节的运行时断言 + 守卫测试 + 创建前后快照比对（推荐） | 完整上网可做；规则只存在沙箱内；任何误跑到宿主的可能都被断言和守卫拦住 |
| B. 不接受，沙箱里不写覆盖 172.21 的规则；改成只拒绝 `10/8`、`192.168/16`、`100.64/10`、`172.16/16–172.20/14`（避开 172.21 的字面范围） | 分享者内网若在 172.21 之外的 172.16/12 也要列出不连续的几段；**172.21 之内将不被拒绝**，朋友理论上能连到 172.21 的内网地址（对分享者的内网不安全） |
| C. 只放 HTTP(S)（经出站代理，不在沙箱里写任何路由规则） | 最严，也最简单；但不是「完整上网」 |

推荐 **A**。理由：沙箱内规则没有碰 172.21 的任何实体，而 B 会让朋友到得了 172.21，C 违背已定的完整上网。需要你明确「千万不能用」是否包含「沙箱内拒绝规则里出现这个网段」。

### 问题 3：朋友能不能装系统软件（apt）

| 选项 | 说明 |
|---|---|
| A. 不能，只能用户级安装（pip / npm / uv / AppImage），常用软件我们预装在共享根目录里（推荐） | 没有 root，逃逸后只是低权限用户 |
| B. 沙箱内给 root（用户命名空间映射），可以 apt | 最像真电脑；攻击面和资源占用增大，要配 apt 镜像、占磁盘配额 |

推荐 **A**。理由：「像一台电脑」靠完整桌面和预装软件已能满足主要场景，root 的安全代价大。

### 问题 4：出站滥用的默认处理（原问题 8，尚未回答）

| 选项 | 说明 |
|---|---|
| A. 封邮件 / 文件共享类端口（25 / 465 / 587 / 445 / 139）+ 计量 + 超额暂停并通知分享者（推荐） | 出口是分享者的 IP，责任在分享者；这样挡住最常见滥用 |
| B. 只计量不封端口 | 对朋友最自由，责任全在分享者 |
| C. 只放 HTTP(S) | 最严；与完整上网冲突 |

推荐 **A**。

### 问题 5：Mac / Windows 分享者（原问题 7，尚未回答）

| 选项 | 说明 |
|---|---|
| A. 只支持 Linux 分享者，其他系统隐藏云电脑入口（推荐） | 路线 A 依赖 netns / cgroup / bwrap，Mac 没有 |
| B. Mac 上用 Docker Desktop 的虚拟机 | 资源、网络、体验差异大，要单独设计 |

推荐 **A**。

### 问题 6：分享者主机最多划多少给云电脑

第 4.7 节的默认比例：CPU ≤ 25%（超卖 2 倍）、内存 ≤ 25%、磁盘划出剩余的一半且保底 `max(2·low_gb, 5%)`，以及可选的台数上限。

| 选项 | 说明 |
|---|---|
| A. 用默认比例，分享者可在设置里改（推荐） | 一般机器开箱即用 |
| B. 每台机器首次开启时让分享者选一档（小 / 中 / 大） | 更直观，多一步 |

推荐 **A**。

---

## 13. 172.21 守卫：检查与测试设计

目的：让第 0 节的第一条硬约束**不靠自觉**，由脚本和测试强制。本节只设计，不实现；不在任何线上机器上运行写操作。

### 13.1 检查范围

| 对象 | 扫描位置 |
|---|---|
| 新增代码与脚本 | `ops/cloudpc/**`、`core/src/pam/cloudpc_host/**`、`core/src/pam/desktop/**`、`core/src/pam/sandbox_net.py`、`e2e/cloudpc/**`、新增 / 改动的 `core/scripts/*.sh` |
| 配置与 unit | `ops/cloudpc/*.service`、`*.slice`、sudoers 片段、`guest_config.toml`、所有生成配置的模板 |
| 文档里的命令块 | `ops/cloudpc/README`、本文里 ``` 围栏代码块（运维手册里出现的命令也不得违规） |
| 现有线上代码 | 仓库全局扫一次，建立**基线白名单**：现有的 172.x 字符串全部是「拒绝 / 校验」用途（`ops/ha_env.sh:33` 的 `RESERVED_NET`、`core/src/pam/browser/runtime.py:35`、`egress_relay.py:36`、`engines.py:41` 的私网表、`deploy_core.sh` 的校验提示）；基线之外出现的新位置才报 |

### 13.2 规则（命中即失败）

| 编号 | 规则 | 例子 |
|---|---|---|
| G1 | 在扫描范围内出现字面量 `172.21`：只允许出现在文档、守卫自身的测试夹具、以及带标记 `# pam-guard: deny-only` 的**拒绝 / 校验**行 | `ip route add 172.21.0.0/16 …`、`--subnet 172.21.0.0/24` |
| G1b | 任何 IP / CIDR 字面量，用 `ipaddress` 解析后**与 172.21.0.0/16 重叠**且出现在**写操作上下文**（含 add / del / replace / flush / set / `-A` / `-I` / `--subnet` / `pools` 等词的行）：失败；唯一例外是 `sandbox_net.py` 中带 `# pam-guard: netns-deny` 标记、且位于只在 `bwrap --unshare-net` 子进程里执行的函数里的那几行 | `172.16.0.0/12`、`172.20.0.0/14`、`172.0.0.0/8`、`0.0.0.0/0`（后者按默认路由写操作处理：只能由 slirp4netns 配置，脚本里不得出现 `ip route add default`） |
| G2 | docker 网络参数：`docker network (create\|connect\|disconnect\|rm\|prune)`；`--subnet`、`--ip-range`、`--gateway`、`--aux-address`、`--bip`、`--fixed-cidr`；`default-address-pools`；`--network` / `--net` 的值**不是 `none`**；`--network host`；`-p` / `--publish`；compose 的 `networks:` / `network_mode:` | `docker run --network bridge …`、`daemon.json` 里的 `default-address-pools` |
| G3 | 宿主网络写命令：`ip (route\|addr\|address\|link\|rule\|neigh\|netns) (add\|del\|delete\|replace\|flush\|set\|change)`、`brctl`、`bridge`、`tc`、`iptables / ip6tables / nft / ebtables / ipset` 的写参数（`-A -I -D -F -N -X -P`、`add / delete / flush / insert`）、`sysctl -w`、`sysctl.d` 里写 `net.*`、`nmcli`、`netplan`、`resolvectl`；唯一例外同 G1b（沙箱子进程里的 netns 函数） | `iptables -A FORWARD …` |
| G4 | docker 守护：`systemctl (restart\|reload\|stop) docker`、`service docker restart`、对 `daemon.json` 的写 | 任何 |
| G5 | 助手接口：`pam-guest-ctl` 的参数解析里**不得出现**网络参数（接口名、IP、网段、路由）；测试用 `argparse` 反射断言 | `--subnet`、`--iface` |
| G6 | 只读检查脚本（文件名含 `check` / `probe`、`--check` 模式、`e2e/cloudpc/*probe*`）里每一条执行命令必须命中**白名单**（第 0 节表，落成 `ops/cloudpc/readonly_whitelist.txt` 的正则）；不在白名单的命令命中即失败 | `ip route add`、`docker network create` 都不在白名单 |
| G7 | 不对 172.21 发探测：测试和脚本里没有对 172.21 地址的 `ping / curl / nc / ssh` 等（G1 已覆盖字面量；另扫描由变量拼出 `172.21` 的模式如 `172.${…}`、`"172" "." "21"`） | — |

### 13.3 运行时守卫

1. **`assert_private_netns()`**（`sandbox_net.py`）：在沙箱子进程里执行任何路由 / nft 命令之前，断言当前网络命名空间里**只有 `lo` 和 `tap0`**（读 `ip -br link`，只读）；多出任何接口、或读不到，立即 `exit` 且不执行后续命令。宿主上至少有物理网卡与若干网桥，天然通不过。这是在现有 `_BWRAP_INNER` 的「必须先有 tap0 默认路由」检查之上多加的一层。
2. **常量集中**：拒绝网段只在 `sandbox_net.py` 一处定义，带 `# pam-guard: netns-deny` 标记；`browser/runtime.py` 的 `PRIVATE_NETS` 改引用它（单一来源，方便守卫）。
3. **助手不接受任何网络参数**（G5），也不提供「执行任意命令」的入口。
4. **创建 / 删除前后拍网络快照并比对**：`pam-guest-ctl` 与安装脚本在 `create` / `remove` 的前后各取一份只读快照（`ip -4 route show table all`、`ip -br addr`、`docker network ls` 与 IPAM、`sudo -n iptables -S`、`sudo -n iptables -t nat -S`、`sudo -n nft list ruleset`——全部在白名单内），哈希比对；不一致 → 标记失败、停止后续、**只回滚本次自己建的资源**、报告差异，不「顺手修」别的东西。
5. **fail-closed**：快照读不到（没有 sudo、命令缺）→ 拒绝创建，原因进 `cloudpc.capability.reason`。

### 13.4 接入与测试

| 项 | 内容 |
|---|---|
| 守卫实现 | `ops/cloudpc/guard_172_21.py`（只读文件扫描，输出命中位置与规则编号）；`ops/cloudpc/readonly_whitelist.txt` |
| 单元测试 | `core/tests/test_guard_172_21.py`：① **违规夹具必须失败**——每条规则 G1–G7 各至少一个违规样例（上面的例子）；② **合规夹具必须通过**——白名单里的命令、`--network none`、带标记的 netns 拒绝行；③ 对仓库当前文件整体扫描应通过（基线白名单之外无命中）；④ `argparse` 反射断言 `pam-guest-ctl` 无网络参数；⑤ `assert_private_netns()` 用假的 `ip -br link` 输出验证：只有 `lo`/`tap0` 通过，多一张网卡就拒绝 |
| 接入点 | `ops/verify_build.sh core` 增加一步；`.githooks/pre-push`（推 main）对「改到 `ops/cloudpc/**`、`core/src/pam/cloudpc_host/**`、`sandbox_net.py`」时必跑；`.github/workflows/core.yml` 的 pytest 里自然包含该测试 |
| 线上验证（获批后，Linux 测试机优先） | 一次完整生命周期（创建 → 运行 → 暂停 → 停机保留 → 恢复 → 清空）前后的宿主网络快照逐字一致；快照命令全部来自白名单；daheng 上只在用户明确批准、且调度通知后才跑，且只跑只读快照部分 |

---

## 附录 A：本次只读命令清单（daheng，2026-11-15 晚）

第二版（用户回答后的更新）**没有再连任何线上机器**，只读了本仓库文件；下面是第一版调查时的 daheng 只读命令，全部落在第 0 节的白名单或等价的只读读取里，没有写任何东西，也没有对 172.21 发过任何探测。

均为只读查询，无写入、无启动容器 / 沙箱。输出里没有凭证值。

- 系统与账号：`hostname`、`uname -r`、`/etc/os-release`、`id`、`nproc`、`free -g`、`stat -c '%a %U' /home /home/ai`、`sudo -n true`（只测权限）、`getent passwd`（仅用户名）、`ls /etc/sudoers.d`
- cgroup / 命名空间：`stat -fc %T /sys/fs/cgroup`、`/sys/fs/cgroup/cgroup.controllers`、`user@1000.service/cgroup.controllers`、`sysctl user.max_user_namespaces kernel.unprivileged_userns_clone kernel.apparmor_restrict_unprivileged_userns`、`ls -l /dev/kvm`、`/etc/subuid`
- 工具存在性：`command -v docker podman bwrap firejail lxc lxd systemd-nspawn systemd-run machinectl qemu-system-x86_64 firecracker nvidia-ctk unshare nsenter runsc runc iptables nft slirp4netns Xvfb x11vnc xdotool soffice chromium` 及各自 `--version`
- 磁盘：`df -h`、`findmnt`、`lsblk`、`sudo -n tune2fs -l <设备>`（只读 features）
- 网络：`ip route`、`ip -br addr`、`sysctl net.ipv4.ip_forward`、`ss -ltnH`（只统计绑定地址）、`sudo -n iptables -S FORWARD|INPUT|DOCKER-USER|DOCKER-FORWARD|ts-forward`、`sudo -n iptables -t nat -S POSTROUTING`、`tailscale ip -4`
- docker：`docker info`、`docker network ls`、`docker network inspect -f`（仅名称与 IPAM 子网）、`docker ps -a --format`（名称、镜像、状态）、`docker images`（仅 familiar / pam / guest）、`docker system df`、`/etc/docker/daemon.json`（仅键名与非敏感值）
- GPU：`nvidia-smi --query-gpu`、`nvidia-smi mig -lgi`
- 服务：`systemctl --user list-units`（过滤 pam / familiar / strata / cloudflared）、`systemctl --user show pam-core -p …`、`loginctl show-user ai`、`systemctl --user is-system-running`

**没有做**：`bwrap … true` / `systemd-run` / `docker run` / `docker network create` 等任何会起进程、容器或沙箱的命令；对 heyi 没有任何连接。

## 附录 B：未验证项（NOT RUN）

| 项 | 为什么没验证 | 怎么验证 |
|---|---|---|
| 客座 Core 在外层沙箱里再起 bwrap / 云浏览器（嵌套） | 不能在线上机器起沙箱 | Linux 测试机上跑 10.2-10 |
| 默认桥接下容器能连局域网 / tailnet / 宿主非 127 监听 | 不能起容器 | 测试机上 `docker run` 探测一次（只为确认 P1，可选） |
| 无 bwrap 的原型镜像里 `exec` 被拒（P3） | 不能起容器 | 同上，或直接读 `procs.py:175-177`（已读，确定） |
| slirp4netns 不向宿主路由表添加条目 | 不能起沙箱 | 测试机上起沙箱前后 `ip route` 对比 |
| `CPUWeight` 对分享者本机服务的保护效果 | 需要负载测试 | 测试机上满载朋友沙箱，对比本机 Core 延迟 |
| 共享只读 venv 后「准备」一步的时间 | 未做 | 同上 |
| daheng 上 172.21 是「下一个自动分配」 | 不能创建网络 | 依据 docker 默认地址池行为推断，标为推断 |

**第二版新增的未验证项（NOT RUN）**

| 项 | 为什么没验证 | 人工验证清单 |
|---|---|---|
| 桌面（XFCE）在共享只读根目录 + 私有 netns + 低权限用户下能否正常运行（含 Chromium、Core 命令沙箱的嵌套 bwrap） | 禁止起沙箱 | Linux 测试机上起一台，开桌面、终端、浏览器、Core 里执行命令 |
| XFCE + Chromium + Core 的空闲 / 满载内存，从而 `q_min`、默认 q0 是否合适 | 同上 | 测试机上用 `memory.peak` 观察 |
| 中文输入（xclip 粘贴通道、fcitx5 进共享根目录） | 同上 | 手机经 noVNC 输入中文段落并粘贴 |
| `vnc.html` 隧道模式能否承载 `/v1/desktop/*` 的常驻会话（心跳、断线重连） | 只读了现有协议注释，没有跑 | 手机经连接服务连云电脑桌面，断网 30 秒恢复 |
| 第 4.7 节公式里的比例（0.25 / 0.5 / o_c=2 / k=2）是否合适 | 没有真实多台并发数据 | 在测试机按公式开满，观察本机 Core、Strata 响应 |
| 第 13 节守卫与现有仓库的基线（全仓扫描有多少既有命中） | 未实现 | 实现守卫后先跑一遍基线并人工核对 |
| daheng 目前的 docker 网段、`daemon.json`、`Live Restore` 是否仍与 2026-11-15 晚一致 | 本版没有再连 | 动手前按第 0 节白名单重新只读核对 |
