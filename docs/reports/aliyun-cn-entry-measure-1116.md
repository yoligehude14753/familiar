# 国内入口（阿里云 `59.110.42.197:28810`）实测与改动记录 · 2026-11-16

工具：`ops/probe_cn_entry.py`（Mac / daheng）、`curl.exe`（sunny）。原始输出在 `aliyun-cn-entry-1116-raw/`。入口是明文 `http://IP:28810`，控制通道走 Noise，下载走内容寻址包（有哈希）。

## 1. 结论（一句话）

国内入口**握手快得多、也稳得多**（Mac / sunny 上 10/10 成功、约 0.1–0.2 秒；Cloudflare 在 Mac 上 8/10、p50 9.6 秒，在 sunny 上 6/10、最慢 7 秒）；**下载速度被 daheng 到阿里云这一段的上行带宽卡死在约 0.4–0.5 MB/s**（BBR 估出来这段只有约 4 Mbit/s，还丢约 15% 的包），改拥塞算法只能把它从「时好时坏、偶尔整条隧道卡死被看护重启」变成「稳定贴着上限」，提不过上限。

## 2. 实测（每项 10 次，除特别说明）

### 2.1 握手（TCP → WS 升级 → Noise 往返，一次算一轮）

| 从哪里测 | 入口 | 成功 | p50 | 最慢 | 最快 |
|---|---|---|---|---|---|
| daheng（自己绕一圈，下限） | 国内 | 10/10 | 234 ms | 244 ms | 157 ms |
| daheng | Cloudflare | 10/10 | 2050 ms | 2913 ms | 1996 ms |
| daheng | edge1（Oracle 加州） | 10/10 | 1592 ms | 4848 ms | 1175 ms |
| 办公室 Mac | 国内（改前 / 改后） | 10/10 · 10/10 | 183 · 190 ms | 333 · 279 ms | 108 · 154 ms |
| 办公室 Mac | Cloudflare | **8/10** | 9572 ms | 14418 ms | 2647 ms |
| sunny（只测到 WS 升级 101，没做 Noise） | 国内 | 10/10 | 约 130 ms | 161 ms | 106 ms |
| sunny | Cloudflare | **6/10**（4 次 8 秒超时） | 约 1.9 s（成功的 6 次：1.05–7.3 s） | 7.3 s | 1.05 s |

### 2.2 下载（Range 取内容寻址安装包，同一个包）

| 从哪里测 | 入口 | 大小 | 成功 | 速度 |
|---|---|---|---|---|
| daheng（改前，cubic） | 国内 | 20MB | **7/10**（后 3 次隧道卡死被看护重启） | p50 0.35 MB/s（最慢 0.13） |
| daheng（改后，BBR） | 国内 | 20MB | 10/10 | p50 0.41 MB/s（0.35–0.45） |
| daheng | Cloudflare | 20MB | 10/10 | p50 0.59 MB/s（0.27–1.89） |
| daheng | edge1 | 20MB | 没测完：一次下载 9 分钟只收到 8.7MB（约 16 KB/s），放弃 | — |
| 办公室 Mac（改前干净对照，BBR 路由撤掉） | 国内 | 5MB | 9/10（1 次中途被截断） | p50 0.30 MB/s（0.23–0.40） |
| 办公室 Mac（改后，BBR） | 国内 | 5MB | 10/10 | p50 0.35 MB/s（0.27–0.42） |
| 办公室 Mac | Cloudflare | 5MB / 20MB | **一次也没收完**：20MB 那次 770 秒超时，5MB 那次 13 分钟还没完，手动终止 | — |
| sunny（改后，BBR） | 国内 | 5MB | 10/10 | 0.44–0.50 MB/s |
| sunny | Cloudflare | 5MB | **0/10** 在 50 秒内收完（1 次连不上，其余 1.7–14 KB/s） | — |

说明：
- Mac「改前」第一次（`before-mac-dl-polluted.log`）和 daheng「改前」的 3 次失败，都是我自己同时开了好几个探测、再叠加隧道被看护重启造成的，**不能当作入口的常态**；上表 Mac 改前一行用的是撤掉 BBR 后单独重测的干净对照。
- Mac / sunny 下载用 5MB 而不是 20MB：这条入口 0.3–0.5 MB/s，20MB × 10 次要 30 多分钟，且速度与大小基本无关。daheng 的国内、Cloudflare 用了 20MB × 10。
- sunny 没有 python，握手只测到 WS 升级返回 101（含 TCP 建连），没做 Noise 往返；用 `curl.exe`。
- 手机：**没测**。你说手机现在没在录屏，但要先问你；等你同意后用只读 adb 看路由和延迟，不装包、不改设置。

### 2.3 瓶颈在哪（为什么下载提不上去）

- Mac ↔ 云主机直连（ssh 灌 20MB × 3）：上传 2.1 MB/s，下载 5.6 MB/s。云主机本身不是瓶颈。
- 在云主机上直接 `curl 127.0.0.1:18821`（只走 daheng → 云主机这一段）：单条 0.43–0.48 MB/s；4 条并发合计也只有约 0.36 MB/s——并发加不上去。
- daheng 到阿里云的这条 ssh TCP：改前 cubic，`cwnd=1`、重传 7–17%、发送队列压着 150–330KB，反复被看护重启；改后 BBR，估出的瓶颈带宽约 4.1 Mbit/s，重传仍约 15%（说明是链路上限，不是拥塞算法的问题），延迟 25 ms。daheng 到 edge1 同样一台机器上 BBR 估出 37 Mbit/s，所以是 daheng → 阿里云这段线路本身的限制（跨运营商 / 限速），不是 daheng 的总上行。
- 所以：**控制通道、聊天、小请求体验会很好；大文件（安装包、产物）走这条入口只有 0.4–0.5 MB/s**。安装包下载请走 `:28811` 国内下载口（云主机本地缓存，Mac 直连 5.6 MB/s，已有 `public_cn_dl.sh`）。

## 3. 做了什么

### 仓库内（分支 `claude/aliyun-cn-entry`，基于 `claude/next-merge-1113`，未合并）

- `core/src/pam/conf/config.py`、`auth.py`、`config_check.py`：新增 `[gateway] cn_url`；名册里国内入口排在 `public_url` / 局域网 / tailnet 之后、https 公网入口之前，带 `region: "cn"`；也并进 `internet_url`，老版本 Core 照样在 `internet_port` 上接它；只发给 Android（原规则不变）。没配 `cn_url` 时行为和以前完全一样。
- `core/src/pam/conf/deploy_config.py`、`core/scripts/deploy_core.sh`、`ops/ha_env.sh`、`ops/ha_group.env.example`：`[gateway]` 的 `internet_url` / `cn_url` / `public_url` / `public_url_kind` 现在由组配置渲染（`HA_PUBLIC_URLS`、`HA_CN_HOST`+`HA_CN_PORT` 或 `HA_CN_URL`、`HA_PUBLIC_URL_<node>`），组配置里没写的项不动线上值。已用真实组配置 dry-run：生成的命令是 `--internet-url=https://puse.yoliyoli.uk,https://puse.203-0-113-7.sslip.io:8443 --cn-url=http://59.110.42.197:28810`。
- `ops/cn_bbr.sh`（新）：只对云主机 IP 加 BBR 路由（同 `ops/edge_bbr.sh`），支持检查 / `--apply` / `--remove`、`--restart`。
- `ops/cn_watchdog.sh`（新，把线上那份只存在 daheng 上的看护脚本收进仓库）+ `ops/public_cn_path.sh` 装它（`--apply` 装、`--remove` 删）。
- `ops/probe_cn_entry.py`（新）：本次的测量工具。
- `proto/CONTRACT.md`、`docs/network-policy.md`（新增 §1.1）：`region` 字段、各端对明文 IP 入口的处理（Android 全局 cleartext + 代码闸；Mac/iOS 本来就 `NSAllowsArbitraryLoads`、IP 直连也在 ATS 豁免里；浏览器 https 页面拦混合内容；Mac/Windows/iOS/Web 目前都不下发）、iOS ATS 说明（不阻塞）。
- `core/tests/test_cn_entry_region.py`（新）：名册顺序、region、平台过滤、`cn_url` 合并、`deploy_config` 渲染与校验。

### 线上机器（每项先备份、有回滚命令）

| 动作 | 备份 | 回滚 |
|---|---|---|
| daheng `~/.pam/config.toml` 的 `[gateway]` 加一行 `cn_url = "http://59.110.42.197:28810"`（用仓库的 `set_gateway_urls` 渲染，diff 只有这一行，`internet_url` 一字未变；Core 未重启，旧代码不认这个键，下次随常规发版生效） | `~/.pam/config.toml.bak-aliyun-cn-1116` | `cp ~/.pam/config.toml.bak-aliyun-cn-1116 ~/.pam/config.toml` |
| daheng 装 `puse-cn-bbr.service`（只对 `59.110.42.197/32` 加 `congctl bbr` 路由，系统默认算法仍是 cubic）；已重启 `puse-cn1` 让新连接用 BBR；中途为做干净对照撤过一次再装，**撤回流程已验证** | `ip route show` 存在 `/tmp/aliyun-cn-probe/routes-before.txt` | `bash ops/cn_bbr.sh --remove --restart` |
| 云主机恢复 `puse-cn-limit.service`：28810 进出各限 20 Mbit + iptables 计数 + 月 30GB 预算（超了自动停 28810，下月恢复）。它从 11-11 20:22 起被停，期间月用量表根本没在记（显示 542KB，实际早已不止）。限速只作用在 28810 端口，22 / 28811 不受影响；实测限速后 Mac → 28810 `/v1/health` 正常 | 限速前根 qdisc 记在云主机 `/root/tc-root-before-1116.txt`（fq_codel） | `systemctl stop puse-cn-limit`（会撤掉 tc 和计数规则） |

没碰：Cloudflare / Worker / DNS、云主机 nginx 和 `:28811` 下载口、daheng 的 Core（没重启）、手机。

## 4. 现状核实里发现的、和需求描述不一致的地方

- 云主机上的 `28810` 不是 nginx，而是 `systemd-socket-proxyd` 的原始 TCP 转发：ws 升级头、读超时、`limit_conn` 都不存在（也就不会再被每 IP 限流耗尽），只有全局最多 64 条连接。这正好满足「ws 长连接、不要 limit_conn」，所以没有另起 nginx 端口。`28811` 才是 nginx（下载缓存）。
- 断线自愈已经由 `systemd --user` 的 `Restart=always` + `ExitOnForwardFailure` + `ServerAlive 15×3` + 云主机 `sshd ClientAlive 15×4` 实现（端口被旧会话占着时 60 秒内放出来、自动重建），不需要 autossh。缺的是「进程没退但已不通」，由看护脚本补上（每分钟探一次、连续 2 次不通就重启，冷却 5 分钟）。
- 今天 19:47 有人（不是我）重启了 daheng 的 `pam-core`，导致国内入口 health 连续几次 000、看护触发了一次隧道重启（19:51:47）；这是看护起作用，不是入口故障。

## 5. 还没做 / 风险

- 手机端实测（等你同意）。
- Core 新代码（`region`、`cn_url` 名册顺序）没有上线，按决定 #51 随常规发版；在那之前线上名册里国内入口仍排在 https 入口后面，客户端并行赛跑照样会把它当候选，实测下来握手快一个数量级，通常会赢。
- 大文件走国内入口只有约 0.4–0.5 MB/s（daheng → 阿里云上行限制）；要快只能换一个上行更好的出口（例如把 daheng 的出口改走另一条线路，或把大产物先推到云主机缓存），这需要你决定，不是配置能解决的。
- 单条隧道、单点：daheng 或云主机任一边挂了，这条入口就断，其他入口不受影响。
- 明文 HTTP：控制通道有 Noise，下载有哈希；但 IP、端口、流量大小对路径上的网络可见。
- Mac / Windows / iOS / Web 不下发这条入口（没有「明文入口只走 Noise、不带令牌」的闸），是跟进项。
- 看护只会重启隧道，不发通知；报警走现有的 `cn_path_check.sh` / 入口监控（入口监控用 web 平台登录，拿不到这条 Android 专属入口，所以它目前不测国内入口，只靠 `cn_path_check.sh` 和看护日志 `~/.local/state/puse-cn1-watchdog.log`）。

## 6. 需要你去阿里云控制台做的事

没有必须做的：`28810`、`28811` 现在从办公室 Mac、sunny、云主机本机都能连，说明安全组入方向已经放行这两个 TCP 端口。建议顺手核对三件事（我不能也没有去改）：

1. 安全组里这两个端口入方向只开了 TCP（不用开 UDP、不用开 80/443）。
2. 这台实例的计费方式（按固定带宽还是按流量）和公网带宽峰值——决定我恢复的 20 Mbit / 月 30GB 限额是否合适。
3. （可选）给这台实例开云监控的「公网出流量」告警，作为 30GB 预算之外的第二道。
