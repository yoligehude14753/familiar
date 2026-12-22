# personal-ai-muse 大复盘：四个旧项目

范围：gugugaga、yoli-studio、echo（含 echodesk-coreshell）、model-relay。只读源码/文档/git log 得出；未连接 heyi/daheng，未读取任何凭据值。主机用别名：`edge1`=Oracle 节点，`daheng`、`heyi`=两台局域网 GPU 机。
行号基于 2026-10 当前工作区快照；"推断"字样表示从代码读出、未见实际事故记录。

---

## 1. gugugaga（/Users/yoligehude/Desktop/all/gugugaga）

### 是什么
ESP32/手机/桌面三端语音助手：端（ESP32-C3 经 WiFi 或 USB 中继）→ 边（Mac 上的语音网关 + EchoDesk 0.3.30 产品后端，边侧权威存储 `~/.gugugaga`）→ 云（独立 Hub，edge1 + daheng 单活互备，Cloudflare 具名隧道入口）。模型经 Cockpit/第三方 API，一主一备回退。

### 架构要点
- 网关只做协议终结、VAD、触发、回放（ADR-ECM-002）；模型调用收敛到后端（BUG-051 修复后）。
- 设备协议 v2：3 字节头二进制 WS 帧（`echodesk-source/backend/app/ws/protocol.py`）。
- HA：每节点一个 aiohttp 控制面+反向代理（`scripts/ha/gugugaga_ha.py`），epoch 选主，活动节点出 SQLite 快照，备节点每 30s 增量拉取；接管时取消在途动作不重放。
- 文本回退链：首选→DeepSeek→StepFun，402/408/429/5xx/连接失败切换，冷却 60s（`docs/ARCHITECTURE_FEATURE_LEDGER.md:102`）。

### 踩过的坑（出处 → 根因 → personal-ai-muse 规避）

| # | 坑 | 出处 | 根因 | 规避（哪一层、做什么） |
|---|---|---|---|---|
| G1 | 网关控制台 8786、语音 WS 8787 绑 `0.0.0.0` 无鉴权：局域网可读转写、改写设备 `backend_url`、冒充 device_id 以 owner 身份调记忆接口；`max_size=None` | `docs/GOVERNANCE_REVIEW.md:28`；台账 `:237`；修复后 `backend/scripts/edge_voice_gateway.py:657`(`EDGE_DASH_HOST` 默认 127.0.0.1) | 后端守了 loopback 边界，网关作为"旁路"重新对外暴露；设备身份=路径字符串 | 传输层：所有节点入口只收 Noise 握手后的连接，设备身份=Noise 静态公钥（配对时登记），不接受路径/ID 声明；控制面一律 127.0.0.1；WS 设帧上限 |
| G2 | 采集选择"后端不可达默认放行"，未选中设备音频外发到 StepFun | `GOVERNANCE_REVIEW.md:29`；台账 BUG-070 `:229`（401/403/500 先写 allowed=true） | fail-open 默认值；先写状态后检查响应 | 节点权限层：默认拒绝，只有拿到 Core 明确授权才放行；状态只在成功响应后更新 |
| G3 | 模型调用三条路径（后端 yoli_llm、后端 httpx 适配器、网关直连），3 套 ASR + 3 套 TTS 同时启用，生效看代码优先级；设备路径绕过计量 | `GOVERNANCE_REVIEW.md:32`；台账 `:241` | 边缘组件图快直连供应商，路由散落 | 模型层：Agent Core 与本地核**只**调 model-relay `/v1`；节点端不持任何模型地址或 key；每种能力一主一备写在一处配置 |
| G4 | 一句话被两个 ASR 各转写一次，记忆存两种文本、费用双份 | `GOVERNANCE_REVIEW.md:31`；台账 `:240` | 流式路径与入库路径各自转写，只关联 ID 不统一文本 | 会话层：一个 turn 一个权威转写，由 Core 产生并下发；入库复用该文本 |
| G5 | 0.3.30 迁移删掉已落地的 `/agent/run`、`/recap/today`、`/mobile`，文档仍写已落地 | `GOVERNANCE_REVIEW.md:33`；台账 `:242` | 换底座时没有能力清单回归 | 项目治理层：维护能力清单 + 每项一条冒烟脚本，换底座前后跑一遍 |
| G6 | 设备视图 4 份、协议模块两份副本已分叉（根版本多 `AUDIO_OPUS`） | `GOVERNANCE_REVIEW.md:34`；台账 `:243` | 复制而非引用；fork 后两边各自演化 | 协议层：协议定义只有一份（建议 schema 文件生成 Swift/Kotlin/Python），设备注册表只有一份在 Core |
| G7 | Hub 同步 reconcile 每轮 `ORDER BY … LIMIT 200` 无游标，200 行后的新数据永不同步 | 台账 `:245`（BUG-055） | 分页无游标 | 同步层：按单调序号/游标增量同步，到尾回绕 |
| G8 | SQLite 间歇 `database is locked` 22–35s：共享连接隐式事务 + 协程取消落在写与 commit 之间；无 `busy_timeout`；10Hz 心跳写争锁 | 台账 `:268`（BUG-034）；commit `5c395f5`（WAL 初始化并发锁） | asyncio 取消与 SQLite 事务边界不对齐 | 存储层：写操作统一走带 finally 回滚的写作用域；`busy_timeout`；WAL 初始化加锁；不做高频心跳写 |
| G9 | 发送背压死锁：面向设备 `ws.send` 裸等，对端半死时永久阻塞；`asyncio.wait` 取消路径不释放 → 后续语句全部不触发（90s+ 静默） | 台账 `:267`（BUG-033） | 无超时的 send、取消路径正常 return | 传输层：每次 send 有界超时（5s），超时即断开重连；取消用哨兵异常 |
| G10 | Py3.11 `wait_for` 在取消竞态下吞掉 CancelledError，连接清理永久悬挂 | 台账 `:261`（BUG-043） | 标准库竞态 | Core（Python 时）：用 `asyncio.wait` 替代 `wait_for` 兜底等待，或用 3.12+ |
| G11 | 部署后实时会话全 1011：websockets 13.1 顶层 `connect` 是旧客户端，不认 `additional_headers` | 台账 `:246`（BUG-056） | 库版本 API 切换 | 依赖层：锁定版本，显式用 `websockets.asyncio.client.connect`，加连接器回归用例 |
| G12 | 不可达私有 vLLM 端点每次烧满 2s 超时，带记忆首字 4.1s vs 0.58s | 台账 `:271`（BUG-031） | 死端点无熔断 | 模型调用层：每个上游加熔断（60s 递增，封顶 600s），失败直接走回退 |
| G13 | 余额耗尽（402/1008）导致文本全挂；旧回退 402 不触发 | 台账 `:252`（BUG-062）；`GOVERNANCE_REVIEW.md:136` | 回退条件只覆盖 5xx | 模型层：402/429/余额类错误也触发切换；健康页显示各上游余额状态 |
| G14 | 设备麦克风收回自己刚播报的"要我打开…吗"，被当成下一句，取消确认 | 台账 `:213` | 全双工无自回声识别 | 节点音频层：AEC + Core 记录最近播报文本做相似度门；确认类交互给独立窗口 |
| G15 | 设备 96% 能量是 20–60Hz 嗡声，VAD/ASR 被主导，"咕咕"唤醒失效 | `GOVERNANCE_REVIEW.md:134`；台账 `:251` | 采集链路未做前处理 | 节点音频层：上行先高通 100Hz 再增益，所有下游共用整形后信号 |
| G16 | `ssh daheng` 连上的机器 hostname 返回 `heyi`，按 hostname 判机器会错 | `docs/FOUNDATION_ACCEPTANCE_2026-10-08.md:74`、`:345` | 主机克隆后未改 hostname | 部署层：节点身份用配置里的 node_id + Noise 公钥，不依赖 hostname |
| G17 | heyi 经 tailscale 直连 `No route to host`，最终只交付 edge1+daheng，heyi 未加入 | `FOUNDATION_ACCEPTANCE_2026-10-08.md:335`；台账 `:10`、`:17` | 网络路径未先验证 | 部署层：上线前先跑一次 heyi↔daheng 双向可达性检查，作为 HA 部署前置 |
| G18 | 不在 yoli-server-2 上跑 `docker compose up`：本地 compose 与线上漂移，`up -d caddy` 经 depends_on 连带重建 pg/redis 致停摆 | commit `4526b70`（F-GUGU-050/051） | 本地编排文件与线上不同步 | 部署层：Core 用 systemd user unit + 可重跑 deploy 脚本（同 gugugaga HA），不在线上 compose up |
| G19 | ADR-005 选 base64+JSON 传音频，后来 ESP32 端 cJSON+base64 吃 CPU、播放卡顿，转向二进制帧 | `docs/adr/ADR-005-base64-json-websocket.md:21`；`docs/KNOWN_ISSUES.md:33`、`:41-42` | 为可调试性牺牲端侧 CPU | 协议层：音频一开始就走二进制帧（Noise 本就加密为二进制），控制消息可 JSON |
| G20 | HA 只有两节点、无仲裁：备节点连续 3 次看不到活动 leader 即升主；若两节点间网络分区但各自存活，会双活，恢复后高 epoch 胜出，另一侧写入被快照覆盖（推断） | `scripts/ha/gugugaga_ha.py:360-397`（选主）、`:258-285`（30s 拉快照）；台账 `:17` 已接受"备份窗口内少量记录丢失" | 两节点无第三方见证 | 云 HA 层：加见证者（Mac 本地核或 edge1 只投票不承载），升主前需多数可见；或接受并记录"分区时写入以 epoch 高者为准" |
| G21 | 升主后若在途手机动作/workflow 被重放会重复执行外部动作，因此接管时一律取消、周期任务暂停 | `gugugaga_ha.py:85-123` | 未知执行边界 | Agent Core：外部动作带幂等 key + 状态机；接管时 pending/running 标 `failover_unknown` 交用户确认 |
| G22 | 部署脚本里写死公网 IP、隧道 ID、SSH key 路径 | `scripts/ha/deploy_ha.py:17-47` | 参数未外置 | 部署脚本：主机、隧道、key 路径放 env 或私有配置文件，脚本只读变量 |
| G23 | ESP32 帧协议 `_MAX_PAYLOAD=64*1024`=65536，超过 uint16 上限 65535，恰好 64KB 的 payload 会在 `struct.pack(">H")` 处报错（推断，未见实际报错） | `echodesk-source/backend/app/ws/protocol.py:42`、`:48` | 上限常量与长度字段宽度不一致 | 协议层：上限取 65535 或长度字段用 uint32 |

---

## 2. yoli-studio（/Users/yoligehude/Desktop/all/apps/yoli-studio）

### 是什么
macOS 桌面 AI 工作台：fork 自 Orca v1.4.224（`app/orca.lock.json`），Yoli 功能在 `app/src/yoli`，对 Orca 的改动只能存为 `app/patches/orca` 补丁（11 个）；主 Agent 是外部 Pi CLI（`pi --mode rpc`），随包带 supervisor + relay/hub/shim 等 Python/Node 模块；手机端是"Muse 形态"PWA，经 `tailscale serve` 连 Mac。

### 架构要点
- 一个 Electron 产品 = 锁定 Orca 源码（5.1G，不入库，CI 按锁定 commit 克隆再打补丁）+ Yoli 代码共同编译（`docs/ARCHITECTURE_FEATURE_LEDGER.md:98-107`）。
- 所有 LLM 调用只经 relay，不直接 import openai/anthropic SDK（`AGENTS.md:33`）。
- 手机端：服务只绑 127.0.0.1，`tailscale serve` HTTPS 8443，仅 tailnet，设备令牌 + 端到端加密，撤销即失效（台账 `:26`、`:245`）。

### 踩过的坑

| # | 坑 | 出处 | 根因 | 规避 |
|---|---|---|---|---|
| Y1 | "软件里包软件"：正式界面嵌套整套 Orca 设置、功能泛滥，Skills 路由通过被当成整合验收；电脑控制曾分发并启动独立的 `Orca Computer Use.app` helper；至今仍有两个随包系统小组件子进程 | 台账 `:60`、`:94`、`:107`；`AGENTS.md:47-48` 事后补的边界规则 | fork 大型产品后以"上游能力还在"代替产品整合；helper 应用各自有 TCC 身份 | 产品层：不 fork 别人的桌面产品当底座。Mac 端用自有 Swift 原生 App；只把需要的能力写成自己的模块；一个进程一个 TCC 身份 |
| Y2 | fork 维护成本：`app/orca` 不入库，改动必须 `orca-patches.sh save`，否则补丁漂移；CI 类型检查 Orca 被 OOM 杀掉要加 swap | `AGENTS.md:30`；commits `ac51419`、`805a053`（补丁漂移）、`989faf5`、`1661487`（CI swap） | 5G 上游源码 + 补丁层的双轨 | 架构层：所有代码入库、单仓库；依赖用包管理器锁版本，不用"克隆+打补丁" |
| Y3 | Orca CLI 编译失败：shared 文件引用仓库外 yoli 代码超出 rootDir | 台账 `:339`（BUG-YS-02） | 上游与自有代码交叉引用 | 同 Y2 |
| Y4 | 启用 relay 后新开 Pi 仍是裸 `pi`，走 shell 环境的 anthropic 配置返回 401；旧编译产物 `launch-decorator.js` 遮住 `.ts` | 台账 `:341`（BUG-YS-04） | 模型配置可从环境变量"漏"进子进程；陈旧构建产物优先加载 | Agent Core 层：子进程启动显式构造 env（白名单），不继承 shell；构建前清 out 目录 |
| Y5 | supervisor 被 SIGKILL 后模块进程组存活占端口，下次全部 exited:1 | 台账 `:344`（BUG-YS-08） | 子进程未登记、无回收 | 部署层：Core 用 systemd（Linux）/launchd（Mac）托管，不自写 supervisor；若必须自管，登记 pid+cmdline 启动时回收 |
| Y6 | relay 400：Responses/Anthropic 请求 input/messages 为空时转出空 `messages`，上游 400 反复出现 | `RELAY_400_FIX.md:6-7`；commits `de46fde`、`5717b6d`、`c72924f` | 协议转换未处理空输入 | model-relay 层：见 R 节——该修复**只在 yoli-studio 副本**，`_platforms/model-relay` 未合入 |
| Y7 | model_relay 被复制成两份并分叉：yoli-studio `modules/relay/src/model_relay` 比平台版多 `admin.py`、`probe.py`、`model_parameters.py`、`state_files.py`，`server.py/router.py/config.py/responses.py` 均不同 | `diff -rq` 两目录（本次只读比对）；commit `2ed4c92`（"移除现网中转副本"） | 复制粘贴复用 | 模型层：personal-ai-muse 只作为 HTTP 客户端调用现网 model-relay，不 vendoring 代码 |
| Y8 | Cockpit 本机反代凭据在 `codex_local_access.json.apiKeys[].key`，旧 relay 只读顶层 `apiKey`，裸 `gpt-*` 无 backend | 台账 `:48` | 上游配置格式变更 | 模型层：relay 配置变更有读回检查（列 backend 与模型目录），Core 启动时调 `/v1/models` 自检 |
| Y9 | 自更新安装时重签 / ad-hoc 签名导致 TCC 授权绑旧 cdhash 反复失效；终端派生实例继承调用方 TCC 身份，granted 不能当正式授权证明 | 台账 `:84`；`AGENTS.md:54-55`；commit `a0f6f63` | designated requirement 含 cdhash | Mac 端：固定 Developer ID 证书指纹签名，DR 不含 cdhash；安装只复制不重签；权限只在正式启动的 App 内读取 |
| Y10 | 手机事件流：`agent_end` 大帧让事件流静默中断；中途打开用户消息重复 | 台账 `:28` | 无帧上限、事件编号与快照未对齐 | 协议层：事件带单调 seq，快照带 seq 水位，超限发 resync；单帧上限 |
| Y11 | 桌面与手机几乎同时续接同一会话会起两个 Pi 进程写同一文件 | 台账 `:19` | 无会话级互斥 | Agent Core：会话由 Core 单点持有，节点只能附着（attach）不能各自起执行体 |
| Y12 | `mobile:getPairingQR` 会把服务改绑 `0.0.0.0` | 台账 `:245` | 上游配对功能默认对外 | 传输层：任何配对流程不改监听地址；对外只通过隧道/Noise |
| Y13 | 历史行 `parentId === undefined` 匹配，所有无父会话被当成子 Agent | 台账 `:52` | undefined 当作匹配值 | 数据层：父子关系用显式非空 ID |
| Y14 | 本机 Tailscale 未运行/卡 Disconnecting，手机真机验收与 heyi Tailscale 更新源都卡住；且不能为此自动启动 Tailscale（accept-routes 可能影响 172.21.0.0/16） | 台账 `:9`、`:233` | 依赖用户侧网络组件状态 | 传输层：Mac/Android 节点连 Core 走公网隧道域名 + Noise，不依赖 Tailscale；Tailscale 只作可选路径 |

---

## 3. echo / EchoDesk（/Users/yoligehude/Desktop/all/echo；echodesk-coreshell 为同源迁出副本）

### 是什么
EchoDesk：会议/环境收音 + 纪要 + RAG/记忆 + 产物生成的桌面助手。Electron+React 桌面、Capacitor Android；FastAPI 后端；音频唯一入口 `POST /capture/chunk`（IndexedDB durable spool 上传），实时事件唯一通道 `/ws/echo`，配对同步 `/hub/v1`；模型经 model-gateway（schema v3 binding），FireRed ASR 在 heyi 上 Docker 运行。
`echodesk-coreshell` 与 echo 是同一套源码的迁出副本（README 与 ARCHITECTURE 相同；独立 `.git` 但 `main` 无 commit、无 remote，开发冻结），见 `echodesk-coreshell/docs/ECHODESK_CORESHELL_MIGRATION_MANAGEMENT.md:28-31`、`:35-40`。gugugaga 的 `echodesk-source/` 也是它的整份拷贝（gugugaga commit `2cf0f0d`）。

### 架构要点
- 当前生产装配只认 `create_app()` 主路径；`pipeline.py`、`nodes/router.py`、`ws_gateway.py`、旧设备 WS 不再进入装配（`docs/ECHODESK_ARCHITECTURE_FEATURE_REGISTRY.md:7`）。
- 台账唯一入口规则（`echo/AGENTS.md:3-14`）：改动未更新台账不得宣称完成；代码存在≠运行已验证。

### 踩过的坑

| # | 坑 | 出处 | 根因 | 规避 |
|---|---|---|---|---|
| E1 | 同一套代码复制成 echo / echodesk-coreshell / gugugaga `echodesk-source` 三份；台账声称 CoreShell 已分离但 echo 源码闭包仍含 agent-kernel、fused worker、runtime protocol，无法构建纯旧版 | 台账 `:659`（BUG-049）；coreshell 合同 `:28-31` | 以目录复制做迁移/分叉 | 仓库层：personal-ai-muse 新建单仓库，不复制旧项目目录；需要旧代码时按函数级摘取并在本仓库重写测试 |
| E2 | 模型 binding 合同过严：producer 版本号不变加了 `modalities` 字段，consumer exact field-set 校验把整份 binding 判非法 → ASR 全不可用、会议 0 段（BUG-149）；网关新增 3 个无关模型，consumer 拿 ordered ID 与全量 `/models` 等值比较 → 整份 binding 失效，TCP 健康探针仍绿（BUG-161） | 台账 `:792`、`:807` | 对外部目录做全等校验；健康检查只测连通 | 模型层：Core 对 model-relay 只校验"所需模型 ID 在 `/v1/models` 中"，未知字段忽略；健康检查做一次真实短请求（业务级 readiness），不只看 TCP |
| E3 | 旧显示名/旧配置覆盖 canonical 模型，用户看到的模型与实际请求不一致 | 台账 `:657`（BUG-046）、`:711`（BUG-099） | 显示名与路由 ID 混用、多处配置 | 配置层：模型 ID 只在一处配置；UI 显示的是响应里回传的实际 `model` 字段 |
| E4 | LLM adapter 收齐 SSE 再返回，首字等待=整次完成（首块 5.88s vs 完整 11.35s） | 台账 `:774`（BUG-073） | 适配器把流式当批量 | Core 层：模型调用全链路 async 迭代，逐块转发给节点 |
| E5 | SSE 在 `[DONE]` 前发 `choices=[]` 的 usage-only 尾帧，旧解析器判非法 → 正文已出却失败 | 台账 `:776`（BUG-075） | 解析器未覆盖 usage 尾帧 | Core 流解析：接受 `choices=[]`+`usage` 尾帧；model-relay 已有同类处理见 R 节 |
| E6 | durable backlog 重试形成 claim storm：26 个 429+503，新会话被旧项挤占；503 短间隔重试洪峰 | 台账 `:769`（BUG-068）、`:768`（BUG-064） | 重试预算无全局上限、无退避 | 节点上行队列：总并发上限 + 活动优先 + 指数退避；同幂等键 singleflight |
| E7 | Electron public session 用临时身份，重启生成新 principal/device，旧离线队列全部进隔离 | 台账 `:682`（BUG-014） | 设备身份未持久化 | 节点身份层：Noise 静态密钥对首次生成后存 Keychain（Mac）/Android Keystore，永不随重启变化 |
| E8 | 顶栏只按事件 WS 连接显示"已连接/断线"，但音频走独立 HTTP，误报 | 台账 `:714`（BUG-102） | 状态指示与实际数据通道不对应 | 节点 UI：单一 Noise WS 承载控制+音频，连接状态与数据通道一致；若分通道则分别显示 |
| E9 | `/ws/echo` 握手后 `bind_principal` 未导入，每次 NameError，界面一直"重连中" | 台账 `:736`（BUG-124） | 无握手级冒烟测试 | 传输层：CI 跑一条真实握手+首帧的集成测试 |
| E10 | 生产操作依赖本机 Docker context，把本机与 heyi 远端状态混作同一目标，造成假验收 | 台账 `:679`（BUG-011）、`:161` | 部署目标隐式 | 部署层：deploy 脚本显式写死目标别名（heyi/daheng），远端执行，打印目标 hostname+node_id 后再动 |
| E11 | 后端 `.env` 相对 `DB_PATH=./echo.db` 覆盖派生路径，源码重启误开仓库空库 | 台账 `:765`（BUG-062） | 相对路径依赖 cwd | 存储层：数据路径一律绝对路径，从单一数据根派生 |
| E12 | 继承的 `NO_PROXY` 含裸 IPv6 `::1` 触发 `httpx Invalid port ':1'` | 台账 `:764`（BUG-067）；另见 `openall/knowledge/pitfalls.md:227-235`（本地服务被系统代理拦截）、`:263-271`（httpx ≥0.24 移除 `proxies`） | 继承用户代理环境 | Core/节点 HTTP 客户端：调用本机/内网服务时显式不走代理（httpx `mounts` 或 `trust_env=False`） |
| E13 | 长逐字稿超过网关请求体上限 413，纪要失败 | 台账 `:794`（BUG-151）、`:730`（BUG-115） | 不按上限裁剪输入 | Core 上下文层：发送前按模型上限与网关 body 上限压缩，413 后降级再压缩 |
| E14 | 固件/后端旧 WS：新连接注册前先关旧 WS 导致 close_session 被误调；disconnect 后继续 receive 报错 | echo commits `3b99b1c2`、`13131db4`、`d0fdb5b8` | 连接替换顺序错误 | 传输层：同一设备重连时"先注册新连接、再关旧连接"，旧连接关闭回调按连接代际判断是否清理会话 |
| E15 | ESP32 播放周期性卡顿：C3 I2S DMA 仅 120ms、base64+cJSON 解析占 CPU | `gugugaga/docs/KNOWN_ISSUES.md:11-44`（Echo 历史记录） | 端侧缓冲过小 + 文本帧开销 | 节点播放层：Mac/Android 端至少 200–500ms 抖动缓冲；音频走二进制帧 |

---

## 4. model-relay（/Users/yoligehude/Desktop/all/_platforms/model-relay）

### 是什么
Mac 本机的统一 OpenAI 兼容 `/v1` 中转（v0.4.0，纯标准库 `http.server`，无第三方依赖，`pyproject.toml`）。按模型名前缀/精确表选上游，同 ID 跨源兜底；凭据只从本机已有文件读；LaunchAgent 常驻 + 每 288 分钟巡检、自动停用欠费源（`README.md`）。

### 架构要点
- `ThreadingHTTPServer`，每连接一线程，`request_queue_size=128`（`src/model_relay/server.py:23-25`）；上游超时 120s（`:28`）；每次上游请求 `Connection: close`（`:72`）。
- 路由：`route_candidates`（`server.py:236-261`）= 首选路由 + 目录内同 ID 的其它 vendor；显式 `vendor/模型` 不兜底；停用名单项排除；本进程刚失败（401/403/402/429/额度字样，TTL 1h，`:98-135`）的源排到最后。
- 可重试状态：`>=500` 或 401/402/403/404/429（`server.py:264-265`）。
- 目录只在启动时拉一次（`config.py:283-354`，`sources.py:161-177`）。

### 踩过的坑

| # | 坑 | 出处 | 根因 | 规避 |
|---|---|---|---|---|
| R1 | 旧 `_forward` 整包读完上游再返回，客户端 `stream=true` 20–30s 超时先断开 | 台账 `docs/ARCHITECTURE_FEATURE_LEDGER.md:124`（BUG-REL-06）；`server.py:830-839`（现 `read1`+`flush` 按块转发） | 流式被缓冲 | Core 调 relay 一律 `stream=true`，并按块转发到节点 |
| R2 | `/health` 正常被当成模型链路正常 | 台账 `:122`（BUG-REL-04） | 只测连通 | Core readiness 用一次真实短问答（可直接复用 `scripts/relay-ops.py` 的算术判定思路） |
| R3 | 开机时上游 `/models` 抖动，整源（GPT/Claude）从目录消失，请求报 unknown model | 台账 `:135`（BUG-REL-16）；`sources.py:161-177` 补了 3 次退避 | 目录只在启动拉一次 | Core 层：收到 404 `model_not_available` 时提示"relay 目录缺失"而非静默换模型；relay 层可加定时刷新（当前没有） |
| R4 | 主机高负载时 `/health` 超时：LaunchAgent ProcessType=Background，进程 4 分钟只拿到 0.15s CPU | 台账 `:121`（BUG-REL-03） | macOS 后台 QoS 降级 | Mac 侧常驻服务（含 Mac 本地核）plist 用 `ProcessType=Standard` |
| R5 | 停止后端口仍 LISTEN、`/health` 挂死 | 台账 `:120`（BUG-REL-02） | SIGTERM 在主线程直接 shutdown 死锁 | 已修（`__main__.py` 后台线程 shutdown） |
| R6 | 往返翻译改了工具名大小写（Bash→bash；`get_weather`→`getWeather`），客户端找不到工具；后者**仍未修** | 台账 `:128`（BUG-REL-09）、`:136`（BUG-REL-17 未修复） | Anthropic↔OpenAI 翻译与上游改名 | Agent Core：工具名用全小写 snake_case 且不含会被驼峰化的下划线组合，或调用前后按 `restore_tool_names` 同一规则归一（`server.py:382-415`）；Claude 走 kirors 原生直通 |
| R7 | Kiro2API 流式把同一 tool_call 在 index 0 和 1 各发一次 → 参数为空 400 | 台账 `:129`（BUG-REL-10）；`server.py:379`、`:718-743` | 上游流式 tool_call bug | 已在 relay 内缓冲成单个 tool_call；Core 侧流解析按 tool_call id 去重 |
| R8 | Codex 把工具放 `input.additional_tools`，Responses→chat 翻译全部丢弃 | 台账 `:134`（BUG-REL-15） | 协议翻译有损 | Core 只用 `/v1/chat/completions`（转换最少、流式最直接），不依赖 `/v1/responses` 的翻译 |
| R9 | 同 ID 跨源兜底后，探测把"别的源代答"记成首选源通过 | 台账 `:132`（BUG-REL-13） | 兜底掩盖源状态 | Core 的健康探测发 `vendor/模型` 显式路由；业务请求才用裸 ID |
| R10 | WorkBuddy 5.6.x 把 accessToken 改成加密信封，`str(dict)` 被当 Bearer 发出 → 401 | 台账 `:125`（BUG-REL-07）；`config.py:222-226`；commit `b7cc4bf` | 上游凭据格式变化 | Core 不选 workbuddy 源 |
| R11 | kiro 指向的垫片端口被其他项目（aha）占用，返回 405 | 台账 `:133`（BUG-REL-14） | 本机端口无登记 | personal-ai-muse 新端口先查占用并登记 |
| R12 | 上游长期不可用：sub2api 账号全过期 503（未恢复）；GPT 429、Grok 超时、OVH 429、Pollinations 402（未恢复） | 台账 `:131`（BUG-REL-12）、`:123`（BUG-REL-05） | 免费/账号池上游不稳定 | Core 模型配置只用付费/个人稳定源（GPT→cockpit、Claude→kirors、`glm-*`→zhipu、`qwen3.8-*`→bailian），一主一备写死，不用 `:free` 源 |
| R13 | 空 `messages`/system-only 转出空数组 → 上游 400：该修复只在 yoli-studio 副本，平台版 `responses.py`/`anthropic.py` **没有** | yoli-studio `RELAY_400_FIX.md:16-27`；平台版 grep 无该检查 | 代码两份分叉 | Core 发请求前保证至少一条 user 消息；如走 `/v1/messages`/`/v1/responses` 需把修复合回平台版（不在本次范围） |
| R14 | 当前只监听 `127.0.0.1:18790`：台账记录过 `MODEL_RELAY_EXTRA_LISTEN` 双绑 Tailscale 地址，但现在 plist 中没有该键，`lsof` 只见回环 | 台账 `:80`、`:101`；本次只读 `lsof -iTCP:18790` 与 plist grep | 配置已回退 | heyi 上的 Agent Core **无法直接访问 Mac 的 relay**：要么 heyi 上另跑一份 relay，要么 Mac 本地核经 Noise 通道代理模型请求，见 F 节 |
| R15 | 失败标记按 `api_key[-16:]` 记（`server.py:114`、`:118`）；无 key 的匿名源（pollinations、ovh、kilo 无 key 时）共用空字符串键，一个失败会把其它匿名源一起排到后面（推断） | `server.py:112-118`、`config.py:125`、`:146` | 键选择不唯一 | Core 不依赖匿名源，影响可忽略 |

---

## A. 可直接复用的资产

| 资产 | 路径 | 怎么用 / 要点 | 复用前须改 |
|---|---|---|---|
| HA 单活节点 + 反向代理 + SQLite 快照复制 | `gugugaga/scripts/ha/gugugaga_ha.py`（500 行，aiohttp） | 每节点跑一个控制面（默认 `127.0.0.1:18773`，`:496`）。**探活**：每 `probe_interval_s=3`s 并发 GET 对端 `/__ha/status`（头 `X-Gugugaga-HA`，`hmac.compare_digest` 校验，`:181-185`、`:239-250`），本机若为 active 则 GET 后端 `/readyz` 必须 `status=ready`（`:169-179`）。**选主**：所有 `role=active 且 ready` 中取 `(epoch,node_id)` 最大者（`:360-364`）。**备节点**：每 `backup_interval_s=30`s 向 leader POST `/__ha/snapshot`，带已有文件清单做增量（`:252-285`、`:205-237`）；快照=SQLite online backup + config/hub_state + storage/skill_build/rag 文件。**切换**：连续 `failure_threshold=3` 轮无 leader，且按 `(epoch, 曾为active, backup_at, 配置顺序)` 本节点最优 → `promote`：停后端→还原快照→epoch=max(当前毫秒, epoch+1)→启动 systemd unit→45s 内等 ready，失败回 standby 并冷却 60s（`:302-341`、`:370-397`）。**接管安全**：还原时把 pending/running 的外部动作与 workflow 标 `failover_unknown`，周期任务全部暂停（`:84-123`）。**代理**：所有请求转发给当前 leader，含 WS 双向拷贝，防环用 `X-Gugugaga-HA-Forwarded`（`:411-466`）。 | 两节点无仲裁（见 G20），heyi+daheng 建议加 Mac 作见证；`service` 与数据表名按 Core 改；token 改从文件/env 读 |
| HA 部署脚本 | `gugugaga/scripts/ha/deploy_ha.py` | rsync 代码 → 写 `ha.json` → 生成 systemd **user** unit（后端、HA 代理、两条 cloudflared 隧道）→ 仅空节点用 seed 初始化 → enable+restart；`--runtime-only` 只刷代码（`:200-380`）。两节点同挂一条"主"隧道 + 各自一条节点隧道，Cloudflare 把主域流量给任一存活连接器，再由 HA 代理转给 leader | `NODES`/`TUNNELS` 写死了主机、IP、隧道 ID、key 路径（`:17-47`），改为读 env/私有配置 |
| HA 验收脚本 | `gugugaga/scripts/ha/check_ha.py`（本机随机端口模拟双节点：路由、备份、停机接管、未知动作不重放）；`check_live_failover.py`（线上停一个节点再恢复，`--queue-only` 不停机）；`check_deploy_ha.py` | 直接改成 personal-ai-muse 的 HA 回归测试 | 同上 |
| 设备二进制 WS 帧 v2 | Python：`gugugaga/echodesk-source/backend/app/ws/protocol.py`；C：`gugugaga/firmware/components/echo_ws/echo_proto.{h,c}` | 帧 = `type(1B) | len(2B, big-endian uint16) | payload`。类型：`0x01 AUDIO`（PCM 16kHz mono int16 LE，双向）、`0x02 STATE`（1B：`0x00 IDLE/0x01 LISTENING/0x02 THINKING/0x03 SPEAKING`）、`0x03 AUDIO_END`（废弃仅兼容）、`0x04 AUDIO_CANCEL`（打断播放）、`0x05 AUDIO_OPUS`（60ms 帧，固件未验）、`0x10 PING`、`0x11 PONG`；控制/JSON 消息走 WS 文本帧（`protocol.py:1-35`） | 上限常量 64KiB 与 uint16 不一致（G23）；放进 Noise 后整个 WS 消息都是密文二进制，建议把文本控制消息也编码为一种帧类型（如 `0x20 JSON`） |
| 设备凭证签发/校验 | gugugaga BUG-047 修复：后端 `POST /capture/devices/credentials` 签发、只存 SHA-256，`/verify` 校验，二者仅本机；device_id 正则 `[A-Za-z0-9_.:-]{1,64}`（台账 `docs/ARCHITECTURE_FEATURE_LEDGER.md:237`） | 思路可复用；personal-ai-muse 用 Noise 静态公钥替代 bearer token | — |
| 手机指令队列（防重复物理操作） | `gugugaga/echodesk-source/backend/app/sync_hub/phone_commands.py`（grant/submit/claim/receipt/cancel/cancel_request，`request_id` 幂等，运行中不重发）；HTTP 面 `backend/app/api/phone_commands.py:50-87` | Agent Core 下发到 Android 节点的动作队列模型可照搬 | 鉴权换成 Noise 会话身份 |
| Android 无障碍执行器 | `gugugaga/echodesk-source/desktop/android/app/src/main/java/com/gugugaga/app/PhoneControlService.java`（AccessibilityService，81 行）、`PhoneActions.java`（read/back/home/recents/click/setText/launch） | Android 原生节点的 phone-use 直接用 | 包名 `com.gugugaga.app` 改；去掉 Capacitor 插件壳 |
| 一主一备 + 熔断 | gugugaga 台账 `:241`（文本首选失败回退 DeepSeek 冷却 60s；流式只在首块前回退）、`:271`（熔断 60s 递增封顶 600s） | Core 的模型调用策略 | personal-ai-muse 只有 model-relay 一个上游，回退在"模型名"层做 |
| 音频前处理 | gugugaga 台账 `:251`（BUG-061：4 阶 Butterworth 100Hz 高通 + 4 倍增益 tanh 软限幅，所有下游共用） | 节点上行整形 | — |
| model-relay `/v1` | 见 F 节 | Core 与 Mac 本地核的唯一模型入口 | — |
| model-relay 巡检脚本 | `_platforms/model-relay/scripts/relay-ops.py`、`probe-models.py` | 真实问答判定、bench 名单、journal；可改为 Core 的模型 readiness 探针 | 里面的 `launchctl`、`Cockpit Tools.app` 是 Mac 专用（`relay-ops.py:47`、`:222-285`） |
| Mac 签名身份固定 | `apps/yoli-studio/scripts/sign-macos.sh`（按证书指纹签，DR 不含 cdhash，缺证书即停），规则 `AGENTS.md:54-55` | Mac 原生端打包 | — |
| 子进程回收 | yoli-studio supervisor：pid+cmdline 登记于 `$YOLI_DATA_DIR/supervisor/children-<offset>.json`，启动只回收命令行吻合的旧进程组（台账 `:344`） | Mac 本地核若自管子进程时参考 | — |

不建议复用：yoli-studio 手机端 E2EE（依赖 Orca runtime 的 `getE2EEPublicKey`，`app/src/yoli/main/mobile/mobile-runtime.ts:9`、`:94`，脱离 Orca 不可用）；echo/EchoDesk 的 model-gateway schema v3 binding（BUG-149/161 两次因合同过严整体失效）。

---

## F. model-relay 事实（只读源码与本机进程得出）

| 项 | 事实 | 出处 |
|---|---|---|
| 监听 | 默认 `127.0.0.1:18790`；`MODEL_RELAY_HOST`/`MODEL_RELAY_PORT` 覆盖；`MODEL_RELAY_EXTRA_LISTEN=host:port,...` 追加绑定（同进程多 socket）。**当前**本机只在回环监听，plist 无 EXTRA_LISTEN | `config.py:349-350`；`server.py:1480-1505`；`lsof -iTCP:18790`（本次） |
| 鉴权 | `Authorization: Bearer <token>` 或 `x-api-key: <token>`；`/health` 免鉴权 | `server.py:1179-1188`、`:1191-1205` |
| 接口 | `GET /health`（ok、vendors、catalog 条数、benched、benched_models）；`GET /v1/models`（默认隐藏停用项，`?all=1` 全部）；`POST /v1/chat/completions`；`POST /v1/messages`（Anthropic）；`POST /v1/messages/count_tokens`（按字符粗估，不访问上游）；`POST /v1/responses`（OpenAI Responses）。其余路径 404。**没有** embeddings、audio（ASR/TTS）、images 端点 | `server.py:1190-1263` |
| 流式 | `chat/completions` + `stream=true`：上游 SSE 按 4KB `read1` 块透传，`X-Accel-Buffering: no`；首字节前失败可换下一路由，已发头后失败直接结束（`:708-854`）。例外：kiro 带 tools 时上游改非流式再回放（`:379`、`:718-743`）。`/v1/responses` 与 `/v1/messages`：原生上游（kirors；kiro/kirors）原样直通，否则增量翻译，再不行"收齐后回放"（`metadata.relay_stream_mode=collected-replay`） | `server.py:1265-1446` |
| 模型名路由 | ① 目录 `owned_by` 精确命中 → ② `vendor/模型` 显式（含别名，如 `codex→cockpit`、`glm→zhipu`、`kiro-rs→kirors`）→ ③ 精确表 `EXACT_DEFAULTS`（如 `DeepSeek-V4-Flash→yujian`、`qwen3.8-flash→bailian`、`openai→pollinations`、`Qwen3.6-27B→ovh`）→ ④ 前缀表：`gpt-`/`codex-`→cockpit，`claude-`→kirors，`gemini-`/`grok-`/`kimi-`/`minimax-`→yujian，`MiniMax-`→minimax，`glm-`→zhipu，`qwen3.8-`→bailian。裸 ID 失败（5xx/401/402/403/404/429）时依次试目录中同 ID 的其它源；显式 vendor 不兜底 | `router.py:60-166`；`server.py:236-281` |
| 过滤掉的模型 | 停用名单 `~/.yoli/model-relay-ops/benched.json`（整源或 `vendor/模型`）不进 `/v1/models`、不参与裸 ID 路由（显式仍可直达）；OVH 去掉 whisper/embedding/bge-/stable-diffusion/nvr-tts/guard；Kilo 只留 `:free`/`-free`/`kilo-auto/free`；OpenRouter、BazaarLink、Poixe 只留 `:free`；Cockpit/御剑静态条目只保留实时 `/models` 中仍存在的；公网 New API 模型不收录；README 列的死源只探活不进目录 | `server.py:190-233`；`sources.py:24-105`；`catalog.py:1-7`、`:95-115`；`README.md` |
| 并发 | `ThreadingHTTPServer` 每请求一线程（daemon），监听队列 128；**无**并发上限/信号量、**无**限流；上游超时 120s；不复用上游连接 | `server.py:23-28`、`:72` |
| 已知故障 | 未修：kiro 渠道工具名被改成驼峰（BUG-REL-17）；sub2api 无可用账号 503（BUG-REL-12）；部分上游 429/402/超时（BUG-REL-05）。结构性：目录只在启动拉取；平台版缺空 messages 修复（R13） | 台账 `:123`、`:131`、`:136` |
| 能否部署到 Linux（heyi） | 代码层面可以：纯标准库、Python ≥3.11，`python3 -m model_relay` 即可（`scripts/run.sh`）。但**上游多数依赖 Mac 本机**：cockpit 读 `~/.antigravity_cockpit/...` 并连本机 `:58017`（Cockpit Tools.app）；kiro/kirors `127.0.0.1:8990`（kiro-rs，launchd）、sub2api `127.0.0.1:18080`、grok2api `127.0.0.1:8000`；workbuddy 读 `~/Library/Application Support/CodeBuddyExtension/...`。在 heyi 上只剩直连公网 API 的源（zhipu、minimax、bailian、huggingface 及各 keyed 源、匿名源）。巡检脚本依赖 `launchctl`，Linux 不能用 | `config.py:53-160`、`:283-354`；`sources.py:68-78`；`scripts/relay-ops.py:47`、`:222-285` |
| 凭据文件类型与路径（不含值） | relay 自身令牌：`~/.yoli/model-relay.token`（纯文本，0600，缺失自动生成；或 env `MODEL_RELAY_TOKEN`）；dotenv：`~/.yoli.env`（`MINIMAX_*`、`BAILIAN_*`/`DASHSCOPE_*`、`HF_TOKEN`、`KIRO2API_API_KEY`、`KIRO_RS_API_KEY`、`SUB2API_API_KEY`、`BAZAARLINK_API_KEY`、`KILO_API_KEY` 及各免费源 `*_API_KEY`）；JSON：`~/.antigravity_cockpit/codex_local_access.json`（Cockpit 本机网关 key）、`~/.antigravity_cockpit/codex_model_providers.json`（御剑）、`~/.claude/inference-backends.json`（智谱）、`~/.local/share/opencode/auth.json`（grok2api 等 slot）、`~/Library/Application Support/CodeBuddyExtension/Data/Public/auth/workbuddy-desktop*.info` 与 `~/.antigravity_cockpit/workbuddy_accounts/*.info`（WorkBuddy）；状态：`~/.yoli/model-relay-ops/benched.json`、`journal.jsonl` | `config.py:53-160`、`:242-280`、`:293`；`sources.py:107-118`；`server.py:193-196` |

### 对 personal-ai-muse 的结论
- heyi 上的 Agent Core 要用 GPT/Claude 等主力模型，只能经 Mac 的 relay（cockpit/kiro-rs 都在 Mac 本机）。可选路径：(a) Mac 本地核持 Noise 长连接到 Core，Core 的模型请求经该通道由 Mac 转发到 `127.0.0.1:18790`；(b) 恢复 `MODEL_RELAY_EXTRA_LISTEN` 绑 Tailscale 地址（依赖 Tailscale，见 Y14）；(c) heyi 另跑一份 relay，只用公网直连源作降级。Mac 离线时 (a)(b) 均失效，Core 只能用 (c) 的源。这是需要用户决定的取舍。
- Core 用 `/v1/chat/completions` + `stream=true`；健康检查走 `GET /health` + 一次显式 `vendor/模型` 短问答；不依赖 relay 做 ASR/TTS（无此端点）。
