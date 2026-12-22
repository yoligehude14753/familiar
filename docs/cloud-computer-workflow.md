# 云电脑：排障与对齐 Muse 的工作流

用途：云电脑（heyi 上的云浏览器 + 工作区）出问题时按 1→2 排障；要补功能时按 3 对照 Muse。
需要：从本机终端面板跑（沙箱里 ssh 被拒）；heyi 用 `heyi-lan`。

## 1 组件探测（30 秒）

```bash
bash ops/browser_probe.sh
```

逐项打印 Xvfb / x11vnc / websockify 是否在服务 PATH 上、Playwright 版本、pam-core 状态，然后真起一次 Xvfb + x11vnc + 有头 Chromium 打开百度。任何一行 `MISSING` 或没出 `CHROMIUM OK` 就是根因。

2026-10-30 实例：`websockify: MISSING`。原因是 websockify 当初手工装进 venv，没写进 `core/pyproject.toml`，重新部署 `uv sync` 时被清掉；`runtime.vnc_capable()` 报「缺少 websockify」，模型转述成「底层组件缺失」。已在 pyproject 加 `websockify==0.13.0; sys_platform == 'linux'`。

## 2 真实链路冒烟（约 1 分钟，不耗模型）

```bash
PAM_URL=http://10.10.11.198:18810 uv run python scripts/ws_browser_live.py
```

在任一含该脚本的 worktree 的 `core/` 下跑。开窗 → attach → RFB 收一帧 → takeover → heartbeat → release → end_and_release，结尾 `结果 PASS`，窗口自动关闭。

## 3 能力对照（只依据已有逆向档案）

档案目录 `~/Documents/Qoder/2026-10-26/9ada9484/personal-agent-research/03-档案/A1-核心/`。

### Muse 云电脑向模型提供什么、怎么提供

一个用户一台持久 Linux VM，agent 在 VM 里跑，经工具调用使用（`muse-agent与模型调用-逆向.md` A、C 节；`muse-云电脑浏览器-逆向.md`）：

| 服务 | 模型怎么用 | Familiar 现状 |
|---|---|---|
| 持久工作区（`~` 持久、`~/workspace` 产物） | `muse.read/write/edit` | 有 `pam.read/write/edit` |
| Shell / 连接器 CLI | `muse.exec`，`yield_ms` 超时转后台、结果回流 | 有 `pam.exec` + `procs.py` |
| 云浏览器（每任务一窗口，共享 cookie） | 主 agent 只调 `browser.browse` 派任务，结果以 handoff 回来；浏览器 agent 用 `observe/act/tabs/files/report/request_input/cooldown`，登录、结账派专家 | 有，`core/src/pam/browser/` |
| 实时画面 + 接管 | websockify 包 VNC，端上 noVNC；控制租约心跳，用户和 agent 不同时驾驶 | 有；heyi 已过第 2 步 |
| 产物 | `~/workspace/your_files` + 产物卡 | 有 `artifact.create` |
| skills / connectors | `skill_search`、`connector_search`，读文档后用 exec 跑 CLI | 有 |
| 定时 / 后台任务 | 后台 worker 在 VM 上跑，用户离线照常 | 有 |

浏览器部分 Familiar 未做（档案 §4）：剪贴板、命名 profile（`browser.profiles`）、专家 steer/kill、`verification_code`/wallet、observe `listen`、`look` 视觉定位、手机本地浏览器作执行端（`localbrowser.*`）、凭证 `hsurr:` 替身。不做：bot_challenge、residential egress。

### 手机怎么用

Muse 手机端只是观看/接管端：App 内 WebView 跑 noVNC，原生层带 Bearer 开 socket、经 JS 桥转发 RFB（`muse-android-逆向-节点配对通信.md` §3.7）。Familiar Android 浏览器卡片目前用外部浏览器打开 `vnc_url`，还没有 App 内画面。

### Grok Bot、Today 的差异（对照，不照做）

- Grok Bot（`grokbot-box执行端-逆向.md`）：box 是通用执行端，Cursor exec-daemon 提供 Shell/Read/Write/PTY 和整桌面 computer use（截图 + xdotool/XTEST），多桌面各带 Chrome CDP；浏览器工具在服务端翻译成 box 里的驱动脚本或 Playwright MCP。agent loop 在服务端，不在 box。
- Today（`today.md`）：官方口径「24 小时云电脑：开浏览器/处理文件/运行代码」，另有本机代理 117 个工具；云电脑规格和调用方式档案里标「未证实」。
