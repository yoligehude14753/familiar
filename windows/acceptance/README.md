# Windows 端验收（1+N 首屏 / 续接 / 加设备 / 3 步导览）

`1plusn.ps1` 是 Familiar 1+N 在 Windows 上的**一键验收脚本**：跑一遍，把「哪些能用机器判、哪些要人看截图」分清楚，产物全部落到
`%USERPROFILE%\familiar-acceptance\<时间戳>\`。它是**新增的独立脚本**，不改壳的任何行为、不进包、不影响 `npm test`。

对应 `docs/design/onboarding-1plusn-acceptance.md` 的四项：

| 计划里的项 | 脚本步骤 | 机器能判的 | 只能人看截图 / 屏幕的 |
| :- | :- | :- | :- |
| **D2** 浏览器带算力下载后跨 origin 丢码 | `-Steps d2` | 点「下载」后剪贴板里有没有那条算力链接（`Get-Clipboard` 原文落 `d2-clipboard.txt`） | App 首屏是否**自动续接**（不用再粘一次）——续接这半由 D3 的截图一起看 |
| **D3** Win 壳首屏缺剪贴板识别 | `-Steps d3` | 剪贴板确实写进了归一化后的口令；包内前端有没有「安装并自动接上算力」这句文案 | 首屏有没有算力欢迎卡、主按钮文案对不对（`d3-firstopen.png`） |
| **D9** 纯本机核 `no_reachable_entry` 卡住出码 | `-Steps d9` | 改完配置后本机核 `/v1/health` 能起来（纯回环） | 设置 › 设备 › 添加手机或电脑 给的是「打开通道」而不是一张扫不通的码；点开通道后二维码自己出来（`d9-no-entry.png`） |
| **3 步导览**（`设置 › 数据源` → `目标` → `主要聊天`） | `-Steps tour` | `models.list.usable`（门禁）、kv 里 `onboarding.answered` / `onboarding.completed_at` 是否落库 | 严格 3 步、`3/3` 数字与文案、点「开始使用」后弹不弹手机轻卡、退出后三页是不是干净空态（`guide-1..3.png`） |

## 怎么跑

```powershell
# 一般情况（四条全跑）
powershell -NoProfile -ExecutionPolicy Bypass -File .\1plusn.ps1 -ShareCode 'FAMILIAR-2222-3333-4444-5555'

# 只补跑导览（前置已经就绪时）
powershell -NoProfile -ExecutionPolicy Bypass -File .\1plusn.ps1 -Steps tour

# D9 改过 config.toml，跑完顺手还原
powershell -NoProfile -ExecutionPolicy Bypass -File .\1plusn.ps1 -Steps d9 -RestoreD9Config
```

脚本幂等：产物按时间戳每次另起一份，不覆盖上一轮；D9 改 `config.toml` 前一定先备份到产物目录；App 的启停都先结束再启动，
不会留两份进程。每一步各带 `try/catch`，一步失败（剪贴板写不进、health 连不上、没有 Python）只把这一步记成 FAIL / SKIP / MANUAL，
后面的步骤照跑，最后统一汇总。

参数速查：

| 参数 | 默认 | 作用 |
| :- | :- | :- |
| `-ShareCode` | `FAMILIAR-2222-3333-4444-5555` | 拿来验的那条算力链接；脚本按 `windows/src/share-code.ts` 的规则归一化（前缀 + 四组四字符、O→0、I/L→1） |
| `-FamiliarExe` | 自动找 | 注册表 Uninstall › 进程 › `InstallLocation` 依次找 |
| `-DataDir` | `%USERPROFILE%\<variant.dataDir>`（open 档是 `.pam-solo`） | 本机核数据目录，读 `config.toml` / `pam.db` / `runtime\envs` |
| `-Port` | `build-info.json` 的 `variant.port`，兜底 18820 | 本机核端口 |
| `-SiteUrl` | `https://familiar.yoliyoli.uk` | D2 的 `/s` 下载页；本机核不提供这个页面，先试本机、再落站点 |
| `-D3WaitSec` | 8 | 冷启后等多久截图 |
| `-Steps` | `prep,d3,d2,d9,tour` | 只跑其中几步 |
| `-NonInteractive` | 关 | 不读回车（远程 / 无人值守时把提示打出来就往下走） |
| `-RestoreD9Config` | 关 | 收尾还原 D9 改过的 `config.toml`（备份永远留在产物目录） |
| `-KeepAppRunning` | 关 | 收尾不关 Familiar |

## 跑之前要准备什么

1. **一台真的能点的 Windows 10 / 11（AMD64）**。必须在有桌面会话的用户里跑：脚本要 `Set-Clipboard` / `Get-Clipboard`、
   要 `CopyFromScreen` 截图、要 `Start-Process` 拉起 App。纯 `ssh` 会话里剪贴板和截屏都不属于那个登录用户，D3/D2/D9 的判定会失真
   （脚本会把「写不进剪贴板」明确报成 FAIL，不会假装通过）。
2. **装好 Familiar（要验的那个包）**。注册表里必须有 `DisplayName` 以 `Familiar` 开头的卸载项——脚本靠它认安装位置、版本、
   `resources\build-info.json`（数据目录 / 端口 / 协议都从这份推，不再写死）。
3. **这台机器能上网**：D2 要打站点 `/s` 页，D3 起本机核时要下依赖（首次几分钟）。
4. **Core 要有能用的模型**（`models.list.usable === true`）**才有 3 步导览**：`web/src/lib/onboarding.ts:7` 的门禁是
   「已连上 Core + `models.list.usable` + `completed === false` + 非访客页」，不满足时连 `onboarding.state` 都不读。
   最小做法二选一：`pam setup adopt http://127.0.0.1:11434`（本机已有 Ollama / LM Studio），或在 App 的 `ModelGate` 里粘一条算力链接。
   脚本自己在 `prep` 里就会用 `pam setup status --json` 打这张牌；`usable=false` 时 `tour` 直接记 SKIP 并说明原因。
5. **一条还没被这台机器消费过的算力链接**。同一条链接在导览 / 兑换里用过之后，首屏不会再为它亮欢迎卡（
   `web/src/lib/shareCode.ts` 的 dismissed / handled 清单），会看起来像 D3 没生效。换一条干净的码再测。
6. **D9 会临时改配置**：把数据目录 `config.toml` 的 `[gateway]` 改成纯回环（`hosts = ["127.0.0.1"]`、`lan_auto = false`、
   `relay_auto = false`、`relay_url = ""`）——四个都得改，漏一个名册里就会多出一条别的设备能连上的入口，`no_reachable_entry`
   永远复现不出来。脚本先备份成 `config.toml.bak`，写回时是 UTF-8 无 BOM；不想留着就加 `-RestoreD9Config`。
   想完全不碰 App 自己那台核，用脚本里打印的那段命令另起一台只绑 `127.0.0.1` 的核（`--host 127.0.0.1`，独立 `PAM_HOME`，端口 18821）。

## 产物

| 文件 | 来自 |
| :- | :- |
| `summary.txt` / `summary.json` | 全部检查项（PASS / FAIL / MANUAL / SKIP + 说明），以及这轮的机器、包、端口、数据目录 |
| `d3-firstopen.png` | D3：剪贴板放了算力链接之后冷启的首屏 |
| `d2-clipboard.txt` | D2：点完「下载」后剪贴板原文（判断依据，不要手抄） |
| `d9-no-entry.png` | D9：设置 › 设备 › 添加手机或电脑 那一页 |
| `guide-1.png` / `guide-2.png` / `guide-3.png` | 3 步导览的三屏 |
| `config.toml.bak` | D9 改动前的原文件 |

## 判定口径（别把 MANUAL 当 PASS）

- **PASS**：脚本自己拿到的证据就够——装了没装、版本、端口、`/v1/health`、`models.list.usable`、剪贴板里是不是那条码、kv 两个键。
- **MANUAL**：证据是截图，必须人看一眼再签字。四项里最要紧的三条都在这一类：欢迎卡在不在、下载后续接没续接、
  纯回环时给的是「打开通道」还是死报错。
- **SKIP**：前置不满足（没站点、没 Python、`usable=false`、码不是算力链接）。跳过就是没验，报告里要写「未验证 + 原因」，
  不能勾成通过。
- **FAIL**：机器证据直接不对（注册表没装、数据目录不在、剪贴板里是别的码或空、kv 里 `completed_at` 空着而人已经走完 3 步）。

## 已知边界

- 截图是整屏（虚拟桌面全幅），不是单窗口：做判定时把 Familiar 切到前台；多显示器时截图会比较宽。
- 脚本不点 App 里的任何按钮、不模拟键鼠——所有产品内的交互由人完成，脚本只负责放前置条件（剪贴板 / 配置 / 启停）和取证。
- 导览的「干净空态」检查（数据源 / 目标 / 主聊天 没有示例行）没有做自动化：那是 App 内的 DOM 断言，属于 web 冒烟的范围，
  这里留给人看（`guide-3.png` 之后的三页）。
- `pam setup status` 需要在跑的 Core 且 `[auth] auto_login = true`（独立本机核恒为 true，见 `core/src/pam/conf/deploy_config.py`）；
  关掉免登录的核上这一项会退回人工。
