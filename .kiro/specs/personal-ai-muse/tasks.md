# personal-ai-muse 任务

按依赖顺序执行。每项完成条件写在括号里；对应需求和设计章节写在末尾。

## A 仓库与基础

- [ ] A1 建 `~/Documents/personal-ai-muse` 私有仓库（`yoligehude14753`），目录：`core/`（Python）、`web/`（React/Vite）、`macos/`（SwiftUI）、`android/`（Kotlin）、`proto/`、`scripts/`、`docs/`；写 AGENTS.md 引用公共工作规范。（仓库能 clone，CI 跑通空测试）
- [ ] A2 `proto/`：按 Muse 帧描述符写 NoiseTransportFrame / ServiceRequest / ServiceResponse / ServiceFrame 的 `.proto`，生成 Python、Swift、Kotlin、TS 四份代码。（四端都能编解码同一组样例帧）§4.2

## B 传输

- [ ] B1 Noise_XX_25519_AESGCM_SHA256：Python、Swift、Kotlin、TS 四份实现。（四份都通过官方 Noise 测试向量，并能两两互连握手）§4.1
- [ ] B2 gateway：WSS `/v1/noise`、多路复用、`{ok,result}` 响应、NDJSON 订阅（带 last_seq 续推）、保活与关闭码。（客户端断线重连后不丢事件）§4.1–4.3

## C 账号

> **C1、C2 按原文写法已不会做，现行以 `docs/design/identity-system.md` 为准**：`pam init` 只打印数据目录等信息、不创建 owner，没有 `pam join` / `auth.logout` / `core.roster`；设备登录体系（口令 / 加入链接 / 已登录设备确认 / claim / 本机免口令）已另行实现并加固，见该文 §3 与 `docs/design/auth-assessment.md`。下面两条保留作历史，不再按它们验收。

- [ ] C1 `pam init` / `pam join`、owner、核心名册、签名密钥分发。（第二次 init 被拒绝；三个核心的名册一致）§9.5
- [ ] C2 `auth.login/refresh/logout/change_passphrase`、`devices.list/remove`、`core.roster`。（移除设备后，它在访问令牌到期后连不上）§9.6

## D Agent Core

- [ ] D1 SQLite 表与 events 表；工作区四个记忆文件 + git。§3.3、§6.6
- [ ] D2 agent loop：上下文组装、model-relay 流式调用、工具调用、`delta.*` 事件、compaction、子 agent。（一轮带工具调用的对话从头跑到 `delta.turn_done`）§3.2
- [ ] D3 `chat.*`、`session.*`、`sessions.*`、斜杠命令。R7
- [ ] D4 调度器：7 种 schedule_key + heartbeat、retry、dependency_probe；`tasks.*`。R11
- [ ] D5 Feed：prompt、edition 生成（morning/midday/evening/adhoc/fill）、unit 字段与交互、来源适配器（web 搜索、aha-radar、radar、机器状态）。R8
- [ ] D6 Ideas：30 分钟生成、四维打分、去重过期、execute。R9
- [ ] D7 Goals：字段、updates、suggestions、cron 绑定、注入上下文。R10
- [ ] D8 sentinel：审批 payload、决策档位、作用域、寿命、editable_message、L4 验收规则自动放行。R12
- [ ] D9 节点调用：`client.invoke` / `client.invoke.result`、`node.*`、`nodes.*`。R6
- [ ] D10 云端浏览器：Chromium + Xvfb + websockify、`browser_task.*`、`browser_stream.attach`。R15
- [ ] D11 连接器：IMAP/SMTP、CalDAV；`connectors.*`、`credentials.*`。R14
- [ ] D12 产物：`artifacts.*`，只放构件。R16

## E 主备与本地模式

- [ ] E1 租约、探活、接管与回切（复用 gugugaga `scripts/ha/gugugaga_ha.py`，加 Mac 见证者）。§5.2
- [ ] E2 events 复制、备核回放。§5.3
- [ ] E3 本地核：Mac 上以 launchd 运行；云端不可用时由 App 拉起；恢复后合并。§5.1、§5.4
- [ ] E4 relay 路由：heyi relay → Mac relay；本地核用本机 relay。§5.5

## F 客户端

- [ ] F1 web 前端（React）：聊天 / 动态 / 点子 / 目标（含定时任务）/ 产物 五个入口、审批卡、设置、设备列表。
- [ ] F2 macOS App：SwiftUI 壳 + WKWebView、Keychain、`node.register`、本机命令与三档权限、通知、本地核启停。§7.1
- [ ] F3 Android App：Compose、KeyStore、`client.register_capabilities`、42 条设备命令、前台服务推送长连接、WorkManager 降级、开机自启、电池白名单引导。§7.2、§10

## G 只设计、mock 验证

- [x] G1 语音：`voice.dictation`、cascade 管线、TTS 接口与 mock。§8
- [x] G2 ESP32：v2 协议适配器接口与 mock。§7.3

## H 部署与验收

- [ ] H1 `scripts/deploy.sh heyi|daheng|mac`（可重复运行），只监听 tailnet，不占 GPU。§12
- [ ] H2 按 R21 逐条验收：对话、定时任务、Ideas、Feed、heyi→daheng 切换、本地模式与合并。
