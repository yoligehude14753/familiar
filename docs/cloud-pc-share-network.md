# 云电脑分发网络：公网直连与分享给指定的人

需求（11-05，经需求开发会话）：云电脑要能从公网直接用、能分享给指定的人；方案通用，别人用自己的服务器、简单配置就能得到同样效果，不写死个人值。

## 结论

1. **不另建网络**。每台云电脑（跑 Familiar Core 的服务器）开箱的分发网络 = Core 已有的「出站长连接到 Noise 中继」：配两个字段、放一个令牌文件就有公网入口，不要求公网 IP、域名或证书。开通脚本 `share_net.sh`（可重复跑、`--check` 只读、`--remove` 撤销）。
2. **身份靠 Core 公钥，不靠域名证书**。客户端连中继时用 Noise XX 握手核对钉住的 `core_pub`，中继只见密文；中继被冒充或被抢注最多是连不上，读不到内容。
3. **「分享给指定的人」网络层已有一半**：对方经公网发 `login_request`，主人在已登录设备上看 6 位码点允许，对方拿到设备令牌；撤销用 `devices.remove`。**缺的是权限范围**：今天获批的设备等同主人。受限的「访客」角色、邀请链接、访客审计是 Core 功能，未实现，列在「未做」。
4. **共享算力（share-relay，`familiar-share`）和这里是两条线**：它只转模型请求、能看到 prompt 明文；云电脑分享是整台 Core 的会话、端到端加密。不合并，各自部署在 Cloudflare。

## 现状（2026-11-06 实测）

| 路 | 地址 | 证书 | 要求 |
|---|---|---|---|
| Noise 中继 | `https://relay.yoliyoli.uk/h/<host_id>` | CF 证书（中继的域名） | 只要能出站 HTTPS |
| Cloudflare Tunnel | `https://familiar.yoliyoli.uk` | CF 证书 | CF 账号里有域名 |
| 自有中转机反向 SSH | `https://familiar.203-0-113-7.sslip.io:8443` | edge1 Caddy 申请 Let's Encrypt | 一台有公网 IP 的机器 |

主服务器 和 备用服务器 是一个主备组，共用同一个 Noise 身份（host_id `egkcnouvxxqy3fjy`），两台的 `[gateway] relay_url`、`relay_token_file` 和令牌都已到位（`share_net.sh --check` 两台都是 `token: match`）。主服务器 是主核，中继在线（health 200）。备用服务器 的 pam-core 故意停着（防双主），没有启动。

## 1. 开箱自带的分发网络

### 出站长连接

- Core 启动时若 `[gateway] relay_url` 和 `relay_token_file` 都有值，就主动连 `wss://<relay>/host/<host_id>?token=<令牌>`（`core/src/pam/mesh/relay_link.py`）。一条连接上复用多条客户端虚拟连接，每条都走 `Gateway.noise_session` 握手；中继按 host_id 一个 Durable Object，只转发帧（`relay/worker.js`，协议见 `proto/CONTRACT.md`「Noise 通道与中继」）。
- 只出站，不开端口，NAT、CGNAT、纯 IPv6（Happy Eyeballs，`happy_eyeballs_delay=0.25`）都能用。
- 客户端拿地址：登录回的名册最后一条是 `<relay_url>/h/<host_id>`。App 先探局域网，再并发探公网入口，最后才用中继。

### 身份与令牌

- `host_id` = base32(sha256(Core 的 X25519 公钥)[:10]) 小写 16 位，私钥 `<data_dir>/keys/noise.key` 第一次启动生成，不离开本机。新云电脑自动有一个新的 host_id，不需要分配。
- 主备组共用一个身份（第二台部署时从主核拷），所以中继里同一时刻只能连一台，后连的顶掉先连的。ha-public 分支已让 RelayLink 只在 `HANode.public_active` 时连，**main 上还没有这个判断**，备核的 Core 一旦启动就会和主核抢中继。这也是 备用服务器 必须停着的原因之一。
- 中继令牌 = HMAC-SHA256(RELAY_SECRET, host_id)，由中继的管理员算出（`relay_token.sh`）。它只决定「谁能在这个中继上挂 host_id」，不是访问 Core 的凭证。

### 域名和证书

- 走中继时，客户端只认中继的域名，证书是中继的（CF 自动签）。每台云电脑**不需要**自己的域名和证书：真正的身份校验是 Noise 握手里核对 `core_pub`（客户端第一次登录时钉住），对不上就不发 msg3，令牌不会送出去。
- 想要更快的直连（中继多一跳，且不转 HTTP，大文件走 Noise 内的流），可以再加 Cloudflare Tunnel 或中转机，都是可选的，填进 `HA_PUBLIC_URLS`。没有域名的可以用 `<ip>.sslip.io` 通配 DNS 加 Caddy 自动签 Let's Encrypt（edge1 就是这样）。
- 已知问题：国内到 CF 在晚高峰不稳定（实测 TLS 握手 0.6–13 s，约六成成功，见 conn-offlan 笔记），中继和 CF Tunnel 都在 CF 上，同时受影响；自有中转机这条不受影响。

### 断线重连

- Core 侧：断了按 1 → 2 → 4 … 30 s 退避重连，连上就清零；应用层每 15 s 发文本 `ping`，中继 DO 自动回 `pong`，45 s 没收到任何东西判死重连。新连接会顶掉旧连接，并断开旧连接上的所有客户端（旧 Noise 会话已失效）。
- 客户端侧：中继断了 WS 就关（close 1012），客户端按现有逻辑重新选地址、重握手，用 `last_seq` 补推。

### 多中继怎么选、怎么切

- **今天只支持一个中继**：`relay_url` 是单值。
- 建议做法（未实现）：`HA_RELAY_URL` 允许空格分隔多个，Core 对每个中继各开一条长连接（中继只是转发，多连无副作用），名册里按顺序列出全部 `<relay>/h/<host_id>`，客户端沿用公网入口的并发探测、谁先通用谁。切换就是客户端探测的结果，不需要中继之间协调。改动在 `config.py`（`relay_url` 支持列表）和 `gateway.py` 起多个 `RelayLink`。每个中继令牌不同时，`relay_token_file` 要能按中继给。等有第二个中继时再做。

### 配置与开通（通用，不写死个人值）

组配置沿用 ha-public 定的 `secrets/ha_group.env`（示例 `ha_group.env.example`），这里只用到两个字段：

```bash
HA_SERVERS="srv-a:srv-a"                  # node_id:ssh 别名；主备组写两台，共用一个身份
HA_RELAY_URL=https://relay.example.com    # 留空 = 不用中继
```

中继密钥放 `secrets/relay.secret`（`RELAY_SECRET_FILE` 可改）。用的是别人的中继、自己没有密钥时，向中继管理员要令牌，放在环境变量 `RELAY_TOKEN_<node_id>`。

```bash
bash share_net.sh --check      # 只读：每台的 host_id、现有配置、令牌是否一致、中继是否在线
bash share_net.sh              # 开通：缺的补上；已有且一致不动；不一致报错（--force 才覆盖）
bash share_net.sh --restart    # 改了配置后重启正在跑的 pam-core（停着的不启动）
bash share_net.sh --remove     # 只撤掉本脚本加过的东西（记在服务器 <data_dir>/share_net.added）
```

脚本的约束：令牌经 ssh 的 stdin 传，不进命令行、不打印；写文件 0600；改 `config.toml` 前后都用 `tomllib` 校验；不启停任何服务（除非 `--restart` 且 Core 本来就在跑）。

### 别人自建中继

`relay/worker.js` 是一个 Cloudflare Worker，免费版能跑。自建步骤：

1. `relay/wrangler.jsonc` 里的 `account_id` 和 `routes` 改成自己的（**今天写死了我们的值**，见「未做」第 3 条）。
2. `cd relay && npx wrangler deploy`，`bash relay_token.sh <任意 host_id>` 第一次会生成 `secrets/relay.secret`，按提示 `npx wrangler secret put RELAY_SECRET`。
3. `ha_group.env` 写 `HA_RELAY_URL`，跑 `bash share_net.sh`。

不想自建也可以用别人的中继：中继看不到内容，管理员给你一个按 host_id 算的令牌即可。

## 2. 分享给指定的人

### 网络层怎么认出对方

- **认的是设备，不是 Noise 静态密钥**。客户端的 Noise 静态密钥每次连接随机生成（`web/src/lib/noise.ts`、`Noise.kt`），只用来加密，不当身份。身份是 msg3 里 hello 带的 `access_token`，它在登录时签给某个 `node_id`（设备）。
- 经中继、CF、中转机进来的连接一律算公网：不走 `auto_login`，`/v1/ha/*` 404，`network.mode = lan` 时直接拒绝（4403）。

### 邀请（今天能用的）

1. 对方装 Familiar，填主人给的地址（中继地址 `<relay>/h/<host_id>` 或公网入口）。
2. 对方的 App 在公网上发 `POST /v1/auth/login_request`，屏幕上出 6 位码。
3. 主人在自己已登录的设备上收到 `login.requested`，核对码和设备名，点允许（`login_requests.decide`）。
4. 对方轮询 `login_poll` 拿到 access/refresh 令牌。同时最多 5 个待确认，5 分钟过期。

不需要另发密钥：6 位码只用于主人当面或聊天里核对是谁，令牌由 Core 签发，只给轮询方（凭 `secret`）。

### 撤销

`devices.remove` 移除设备：令牌吊销，之后 login/refresh 回 403 `device_removed`。对方点「重新连接」会重新走审批，主人不批就进不来。正连着的 WS 立刻断开：该 node_id 的每条连接先收到 `error{code:"device_removed"}` 再被以 4401 关闭，它上面等结果的 invoke 立即失败而不是等超时，其他连接收到 `devices.updated{change:"removed"}`（`core/tests/test_gateway.py::test_devices_remove_contract` 覆盖）。

### 权限范围（缺）

今天获批的设备和主人权限一样：能看全部会话、记忆、文件，能用云电脑和所有工具。「分享给指定的人」要的是受限访问，需要 Core 加：

- 访客角色：`login_requests.decide {allow, role:"guest", scope}`，令牌带 role，RPC 和 HTTP 按白名单放行（照 `hybrid/identity.py` 里 `CORE_METHODS` 的做法），默认只给一个独立会话和云电脑。
- 邀请链接：主人生成一次性邀请（带过期时间、次数），对方用它发 `login_request` 时直接带上，省掉核对码那一步，但仍然只签访客令牌。
- 到期：访客令牌不续期或按邀请里的期限停。

这些属于 Core 和三端界面的功能，不在网络层，需要单独开发（见「未做」第 1 条）。

### 共享算力口令的权限范围（已限定，有测试）

整台云电脑分享给人等同主人；共享算力口令则只开放一样东西：分享方这台的模型。网络层上：

- 兑换方只和 `familiar-share` 中继说话（`/share/redeem`、`/share/v1/chat/completions`、`/share/v1/models`、`/share/v1/quota`、`/share/leave`），拿不到分享方的地址、host_id 和 Core 令牌，连不上分享方的 `/v1/*`。
- 中继到分享方 Core 只有三种帧：`redeem`、`req`、`cancel`（`compute_share/link.py`），其他帧一律忽略。`req` 只进 `llm.chat(role="share", fallback=False)`（`compute_share/forward.py`），不碰 Core 的 RPC、会话、记忆、文件、工具、云电脑。
- 请求里的 `tools` 只交给模型，模型回的工具调用原样还给兑换方，分享方 Core 不执行。
- 消息内容只许文字和内联图片（`data:image/…`）。带 http(s)、file 地址的图片、文件、音频一律 400：推理服务会自己去拉这个地址，放行就等于让兑换方借分享方的机器访问它的内网（例如 `http://127.0.0.1:18810/v1/files/…`）。这条是这次补的（`check_content`）。
- 限额、并发、撤销、踢人在分享方本地再执行一遍，不只信中继。

测试：`core/tests/test_compute_share.py::test_scope_model_only`（工具调用不执行、网址图片 / file / 音频 / 文件块拒绝且不到模型、未知帧忽略）；去掉 `check_content` 后该用例失败。

## 3. 安全边界

- **默认不开放**：`relay_url` 为空时不连中继；新配置 `auto_login = true` 只让 Core 本机和还没有主人时的首台设备免口令，局域网、tailnet、公网来的新设备一律要口令、令牌或审批；`network.mode = lan` 一键关掉所有公网路。
- **最小权限**：中继只转 Noise 密文、不验访问令牌、不转 HTTP；中继令牌只能挂 host_id，拿不到任何数据；`/v1/auth/*` 走 HTTPS，不经中继。中继限每台 Core 64 条连接、同 IP 每分钟 30 条新连接。
- **威胁与后果**：中继管理员或拿到 RELAY_SECRET 的人能抢注某个 host_id（顶掉真 Core 的长连接），后果是这台 Core 经中继连不上，不能冒充（客户端核对 `core_pub`）。被盗的设备令牌是真正的风险：12 小时 access、90 天 refresh，靠 `devices.remove` 撤。
- **审计（缺）**：今天 Core 只记 ws 连接（带 node_id、来路）和 ≥400 的 HTTP；成功的公网 HTTP 不记；没有按设备的操作记录。分享给别人之后，主人需要能看到「谁、什么时候、经哪条路、做了什么」，要在 Core 里加（见「未做」第 2 条）。

## 4. 中继部署位置（和 share-relay 会话对齐）

两个中继都放 Cloudflare，同一账号，分开发布：

| 中继 | Worker | 域名 | 看得到什么 |
|---|---|---|---|
| Noise 中继（本文） | `familiar-relay` | `relay.yoliyoli.uk`（已上线） | 只有密文 |
| 共享算力中继 | `familiar-share` | `share.yoliyoli.uk`（已上线，保留在线） | 模型请求明文 |

为什么不放 edge1 或 主服务器：中继要在被分享的机器都不在线时仍能回 `host_offline` / `owner_offline`、能兑换口令，放 主服务器 就和被分享的机器同进退；edge1 是单台小机，从本机 ssh 要绑 en0 绕代理，运维成本高；CF 免费版够小范围用，且和现有 `familiar-relay` 同一套运维。

### 审核 share-relay 部署方案（`relay/share/DEPLOY.md`，分支 `claude/compute-share-relay-0517a9`）

同意的：独立 Worker、和 `familiar-relay` 不共用代码、DO、主机名，默认关，回滚方式。和网络会话对齐后发给 share-relay 会话的定稿意见：

1. 分支提交了 `relay/share/.wrangler/` 下 20 个构建产物（约 4,000 行），`.gitignore` 只忽略了 `relay/.wrangler/`。合并前删掉，忽略规则改成 `**/.wrangler/`。
2. **分歧（已提要求）**：`wrangler.jsonc` 写死了 `account_id`，计划再写死 `<OFFICIAL_SHARE>`，别人自建要改源码。改为：去掉 `account_id`（wrangler 读 `CLOUDFLARE_ACCOUNT_ID`），不写 routes；域名放组配置新字段 `HA_SHARE_RELAY_URL`（写进 `ha_group.env.example`），部署时生成 routes；Core 和客户端都从配置读。`<OFFICIAL_SHARE>` 只是我们这个部署实例的值，放 `secrets/ha_group.env`。`familiar-relay` 的 `wrangler.jsonc` 有同样问题（「未做」第 3 条）。
3. 国内连通：`*.workers.dev` 国内基本不通，必须用自定义域名；11-05 实测本机和 主服务器 直连 CF 免费版约三分之一请求超时。所以接收方 Core 调 `/share/redeem`、`/share/v1/*` 必须有超时重试（流式只在收到 `head` 前重试），分享方长连接按退避重连；并且要准备第二个 relay 节点（edge1 上的同构实现，或另一个 CF 账号），`HA_SHARE_RELAY_URL` 设计成空格分隔可写多个，第一版只用第一个也先留好格式。Noise 中继同理（「未做」第 4 条）。
4. 流式回复按 50 ms 合并 chunk 直接做进 v1，免得免费额度先被 DO 消息数耗光。

**落实情况（11-06）**：share-relay 按 1、2 改完并上线 `https://<OFFICIAL_SHARE>`（Worker 版本 d35db3c8，线上 E2E 61 项通过，部署脚本 `deploy_share_relay.sh`，分支 `claude/compute-share-relay-deploy`）。共享算力属于 MVP（用户决定，经网络会话转达），familiar-share 保留在线。接收方重试（第 3 条）由本文分支补在 `share_receive.py`：连不上、超时、网关 502/503/504（`owner_offline` 和失效类错误除外）重试 2 次，间隔 0.5 s、1.5 s，每次重新签名；流式请求由 `llm.chat` 在首块前对连接错误和超时重试，已输出文字后不重放。第二个 relay 节点和 50 ms 合并 chunk 仍未做。

**发版写入地址**：`deploy_core.sh` 读组配置 `HA_SHARE_RELAY_URL`（取第一个，必须 https），经 `pam.conf.deploy_config --share-relay` 写进服务器 `<数据目录>/familiar.env` 的 `PAM_SHARE_RELAY_URL`；没填就不改已有值。模块开关不动，仍默认关，用户在设置里自己开。

部署前的评估（保留）：`familiar-share` 是新开的对外公开服务。影响面：只新增一个 Worker 和一个 CF 自定义域名，不改 `familiar-relay`、edge1、主服务器、备用服务器；Core 的 share 模块默认关，没配地址不连，不影响现有用户；免费版每天 10 万请求，小范围试用够。回滚：清空 `HA_SHARE_RELAY_URL` 或关模块即停用；`npx wrangler delete --name familiar-share` 撤下（所有口令作废），或只删自定义域名保留数据。

## 5. 参考配置：主服务器 + 备用服务器

`ha_group.env`（主备完整版在 Mac 主仓 `secrets/ha_group.env.pending`，不进 git）：

```bash
HA_SERVERS="主服务器:主服务器-lan 备用服务器:备用服务器"
HA_RELAY_URL=https://<OFFICIAL_RELAY>
```

实测（2026-11-06）：

- `share_net.sh --check`：主服务器、备用服务器 host_id 都是 `egkcnouvxxqy3fjy`，配置与令牌一致；主服务器 pam-core 在跑，中继 health 200；备用服务器 pam-core 停着（预期）。两台都没有改动，因为已经是目标状态。
- 新云电脑演练（在 主服务器 上用临时 data_dir 和新生成的密钥模拟，不碰 `~/.pam`）：首次开通补上两项配置并写令牌（0600）；第二次跑无改动；用写入的令牌连中继 `/host/<host_id>` 后 health 200，断开后 503，错令牌 403；`--remove` 把两项配置还原为空、删令牌，第二次 `--remove` 无改动。临时目录已删。
- 没做的：没有在 备用服务器 上启动 Core 验证中继（会和 主服务器 抢同一个 host_id，且 备用服务器 要保持停着）。

影响面与回滚：脚本只改服务器 `<data_dir>/config.toml` 的 `[gateway] relay_url / relay_token_file` 和 `<data_dir>/secrets/relay.token`，不启停服务（`--restart` 除外），不碰 cloudflared、GPU、Strata、容器网络。回滚 `bash share_net.sh --remove`，只撤脚本自己加过的；之后重启 pam-core 生效。

## 未做

1. **访客权限**：`login_requests.decide` 带 role/scope、访客令牌白名单、一次性邀请链接、到期。Core + 三端，需要单独立项。未验证：移除设备时正连着的 WS 是否立刻断。
2. **访客审计**：按设备记录公网来的连接和操作，主人能在设置里看。
3. **中继可自建**：`relay/wrangler.jsonc` 去掉写死的 `account_id` 和域名，改由部署脚本从组配置生成。
4. **多中继**：`relay_url` 支持多个，Core 各连一条，名册全列。
5. **主备只让对外的那台连中继**：在 ha-public 分支，合并前 main 上备核的 Core 不能启动。
6. 中继令牌免密自注册（Core 用 X25519 和中继做一次 DH 证明持有 host_id 对应的私钥，免去 RELAY_SECRET）：可让公共中继不需要管理员发令牌。只是设想，未设计细节。
