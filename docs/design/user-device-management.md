# 用户与设备管理体系：现状、三套方案对比、功能方案

> **素材，现行事实以 [identity-system.md](identity-system.md) 为准**（基线 `60ee2b673`，本文行号基线 `8eca2ec`）。本文「现状」部分在 `60ee2b673` 仍基本成立，行号有小幅移动；三套方案里涉及官方云 / 账号服务的部分作废，§5 的功能清单（登出、退出所有其他设备、忘口令恢复、新设备通知…）是 `identity-system.md` §9-6 / §9-7 的候选需求，未决。

> 性质：只读调查产出，不含产品代码改动。基线：`gitee/release/0.3.9.3-next` @ `8eca2ec`（分支 `claude/user-device-doc`）；线上 0.3.9.73/0.3.9.74。
> 范围约定：**不含官方云**（不做官方云、不做平台每日额度、不做账号服务）；**不含任何人日/工期估算**，只列功能与验收。
> 证据口径：`文件:行号` 均在上述基线核对过；**【推断】** = 由相邻事实推出，没有直接证据；**【没找到】** = 在指定范围内搜过，没有证据。文中不出现任何凭证值或用户数据。
> 简称：LP = `.kiro/specs/personal-ai-muse/launch-plan.md`；DS = 同目录 `design.md`；RQ = `requirements.md`；LG = `ARCHITECTURE_FEATURE_LEDGER.md`；AD = `docs/design/account-data.md`；AA = 上一轮评估 `pam-wt-auth-assess/docs/design/auth-assessment.md` 与 `.xj-cursor/登录注册体系评估-20261115-210500-评估员.md`；PD = `~/Documents/pam-muse-ref/00-产品文档/1-产品定义-2026-11-11.md`；SS = `~/Documents/pam-muse-ref/specs/settings-structure.md`；SD = `…/specs/settings-devices.md`；QD = `~/Documents/Qoder/2026-10-26/9ada9484/personal-agent-research/03-档案/`。

---

## 0. 一页结论

**现状一句话**：一台 Familiar（一个 Core、一个 `pam.db`、一个数据目录）= 一个主人 = 一个人的数据；"登录"= 一台设备从这个 Core 拿到一对令牌；没有用户名、邮箱、注册、账号服务，身份由「主人口令（可留空）+ 已登录设备的确认 + 一次性加入链接 / claim」三条路拼成，设备层（名册、重命名、移除并吊销、重新连接、批准记录）已经相当完整，**缺的是账号制产品里人人都有的"会话层"：登出、退出所有其他设备、新设备加入通知、忘口令/全设备丢失的恢复、限速计数持久化。**

**三套方案最大的区别**

1. **我们之前计划的（LP 10-28 / LG 10-29 / SS 10-30）** 是"对外多用户产品"：账号在 Core 之外（用户名+密码+邀请码、管理员重置或邮箱验证码找回），每用户一个官方云 Core，平台出模型额度。**与现状完全不是一回事，且官方云已确定不做**，这套里能留下的只有"找回"和"登出"两个功能点，不能留的是账号服务本身。
2. **上一轮评估（AA 11-15）** 把现状摸准了（17 项缺口里多数仍成立），但**推荐路线的后半段（官方云邀请制、账号服务、开放注册）作废**；它的"第一期单用户加固"部分仍适用，本文件把它改写成纯功能清单。
3. **我们逆向的别人** 分两类：**托管账号制**（Muse、nanoMuse、Grok Bot、Codex/Manus 等：账号是身份，设备是账号下的节点，找回/登出/删号全靠账号服务）和 **自托管单主人制**（Mika、OpenMuse：没有自家账号，靠 owner key / 配对码 / 设备凭据）。**我们现状在结构上属于第二类，在设备层又借了 Muse 的做法（node_id、名册、unpair）**。托管账号制里"账号服务才能做"的东西（邮箱/手机验证码、删号、跨 Core 同步）我们不抄；"不需要账号服务也能做"的东西（会话列表、登出、退出所有设备、事件通知、恢复码）正是我们的缺口。
4. **文档与现实互相矛盾处很多**（§4.3）：DS §9 写的 argon2id / Ed25519 令牌 / `auth.logout` / `reset-passphrase` 现状都没有；AD 与 SD 写"局域网里自动重新登录"，**代码里没有**（免口令只给 Core 本机和"无主人时的第一台"）；PD 写"账号注册已做"，代码里没有账号注册，最可能指"加设备流程"【推断】。

**要补的必须功能（详见 §5）**：① 忘口令 / 全设备丢失的恢复路径；② 登出本设备；③ 退出所有其他设备；④ 新设备加入 / 口令变更 / 恢复动作的系统通知 + 登录事件记录；⑤ 口令限速：落盘 + 单主人全局阈值；⑥ 文档与实现对齐（非功能，但先做）。

**要用户拍板（详见 §6）**：恢复码是否默认强制展示一次；忘口令要不要允许"本机终端重置"之外再给 App 内路径；登出后设备是否保留在名册；新设备通知默认对哪些设备发；令牌有效期是否缩短；未设口令的 Familiar 是否强提示；等。

---

## 1. 现状总图（有证据）

### 1.1 用户—设备—令牌—权限关系图

```mermaid
flowchart LR
  subgraph FAMILIAR["一台 Familiar = 一个 Core = 一个主人（一个数据目录 / 一个 pam.db）"]
    OWNER["主人 owner<br/>kv owner.id（随机 id）<br/>kv owner.passphrase = scrypt$salt$digest（可为空）<br/>kv owner.claim* 一次性 24h"]
    DEV["devices 表（一台一行）<br/>node_id platform device_family display_name custom_name<br/>last_seen_at removed_at build route seen_route<br/>approved_by approved_at approved_route"]
    TOK["auth_tokens 表（只存 sha256）<br/>pat_ access 12h / prt_ refresh 90d（用一次即换）<br/>revoked internal expires_at"]
    NODE["nodes 表（能力登记）<br/>commands / permissions（端自报的系统权限状态）"]
    PAIR["kv devices.pairing<br/>ppt_ 加入链接令牌 最多5个 一次性"]
    REQ["内存 login_requests<br/>6位码 + 3选1 + 5分钟"]
    SENT["Sentinel 授权：approvals / grants<br/>按工具与范围，不按设备"]
    KEYS["keys/noise.key X25519<br/>core_pub / host_id"]
    SHARE["keys/share_ed25519.key + 分享口令表<br/>朋友算力 与登录无关"]
    DATA["数据：聊天 记忆 文件…<br/>data.export / data.reset"]
  end
  OWNER -- "口令 / claim 校验通过" --> TOK
  PAIR -- "redeem 一次" --> TOK
  REQ -- "已登录设备选对码并允许" --> TOK
  TOK -- "node_id" --> DEV
  DEV -- "node_id" --> NODE
  KEYS -- "core_pub 随登录结果发给端并被钉住" --> DEV
  TOK -. "每次调用先查 revoked 与 removed_at" .-> SENT
  SENT -. "授权的是动作 不是设备" .-> DATA
  SHARE -. "只借算力 不进入这台 Core" .-> DATA
  subgraph CLIENT["各端本地"]
    W["Web: localStorage pam.session pam.node_id pam.custom_entry pam.boot.v1"]
    A["Android: EncryptedSharedPreferences pam_secure + pam_plain node_device_id"]
    M["Mac: UserDefaults + Keychain(refresh)"]
    X["Windows: session-store safeStorage 信封"]
  end
  TOK -- "access + refresh + core_pub + 名册" --> CLIENT
```

**表 / 键 / 位置清单**

| 对象 | 表 / 键 | 字段 / 说明 | 位置 |
|---|---|---|---|
| 主人 | kv `owner.id` | 随机 id，首次需要时生成 | `auth.py:105-120` |
| 主人口令 | kv `owner.passphrase` | `scrypt$salt$digest`，N=2^14 r=8 p=1，盐 16 字节，最短 8 位，**可留空** | `auth.py:86-87,122-144`、`passphrase.py:11,33-55` |
| 一次性 claim | kv `owner.claim` / `owner.claim_expires` / `owner.claim_fails` | scrypt 哈希，24h，错 5 次作废，仅 Noise | `auth.py:146-194`、`cli.py:633-637` |
| 设备 | 表 `devices` | `node_id platform device_family display_name custom_name last_seen_at removed_at created_at`；迁移列 `build route seen_route connected_at approved_by approved_at approved_route` | `db.py:247-249,443` |
| 令牌 | 表 `auth_tokens` | `token_hash kind node_id platform display_name expires_at revoked created_at internal`；**没有最近使用时间、来源 IP、登录方式** | `db.py:250-252,390` |
| 设备能力 | 表 `nodes` | `commands`、`permissions`（JSON，端自报的系统权限状态） | `db.py:240-243`、`rpc.py:66,1901-1919` |
| 加入链接 | kv `devices.pairing` | `ppt_` 令牌的哈希、创建者、过期时间，≤5 个 | `auth.py:67-70,209-252` |
| 登录申请 | **内存** `access.pending/_asks/_fails` | 重启即丢 | `access.py:36-39` |
| 授权记忆 | 表 `approvals`、`grants` | 按工具+范围，非按设备 | `db.py:137-145`、`rpc.py:1730,1785,1827` |
| 网络入口 | kv `network.mode`（public / lan） | lan 模式下公网入口 403 `lan_only` | `gateway.py:1166-1173` |
| 通道密钥 | `<data>/keys/noise.key` | `host_id = base32(sha256(pub)[:10])` 16 位 | `keys.py:16-34` |
| 分享身份 | `<data>/keys/share_ed25519.key`（0600） | 只用于连共享算力 relay，与登录无关 | `compute_share/link.py:2-5` |

### 1.2 逐项现状（含边界条件）

| # | 项 | 现状 | 位置 |
|---|---|---|---|
| 1 | **主人口令：设置 / 首次 / 修改** | 第一台设备可不设口令（首台免验证）；已设口令后改口令要当前口令，或在 `macos`/`android` 上走系统验证（`verify:{device:true}`，平台是端自报的）；最短 8 位；改口令**吊销其他所有设备的令牌**（`keep_node`）。服务器终端 `pam owner set-passphrase` **不验旧口令**且吊销全部令牌。 | `auth.py:122-136`、`passphrase.py:15-57`、`data_controls.py:55`、`cli.py:621-632` |
| 2 | **口令限速** | 按来源（IP 级）：错 5 次锁 300 s，再错 5 次锁 1800 s（此后保持 1800 s），一天没再错清零；空口令不计数；**全在内存，Core 重启即清；没有"整个主人"的全局阈值**。改口令时的错误计数（5 次 / 600 s）同样在内存。 | `access.py:21-29,36-39,140-160`、`gateway.py:616-656`、`passphrase.py:12,21` |
| 3 | **会话令牌** | 不透明随机串：access `pat_` 12 h（`access_ttl_s=43200`），refresh `prt_` 90 d（`refresh_ttl_s=7776000`），库里只存 sha256；refresh 一次性、用一次换一对；网关定期复查连接，被吊销的连接掉线；HTTP 也接受 `?access_token=`。其他令牌：`pct_`（Core↔Core）、内部节点 `vnc-viewer` `drv-chat`（不进设备表）。 | `auth.py:255-263,344-368`、`config.py:250-251`、`gateway.py:422-432,1205-1211`、`hybrid/identity.py:71` |
| 4 | **令牌吊销入口** | 只有三个：改口令、移除设备、CLI 设口令。**没有"登出本设备"，没有"退出其他设备（不改口令）"，没有会话列表。** | `auth.py:131-136,435-450`、`cli.py:629-632` |
| 5 | **设备名册** | `devices.list` 返回名册（含 `last_seen_at`、`route`、批准记录 `由 X 允许`）；重命名 1–40 字写 `custom_name`；**没有设备数量上限**。 | `rpc.py:1982-2024`、`auth.py:265-293` |
| 6 | **移除设备** | `devices.remove`：吊销该设备全部令牌 → `removed_at` → 清 `custom_name` → 删 `nodes` 行 → 作废它的加入链接与待批登录 → 以 4401 `device_removed` 断开。被移除后登录 / 刷新返回 403 `device_removed`，直到用户点"重新连接"（带 `rejoin:true`）；口令正确也可 rejoin。RPC 允许移除自己（也不拦"最后一台"），UI 隐藏自己的移除键；助理工具 `device.unpair` 每次要用户确认，且拒绝"当前正在用的这台"和"唯一一台"。 | `rpc.py:2042-2063`、`auth.py:371-379,435-450`、`Devices.tsx:436-437`、`builtin_tools.py:1506-1530`、`sentinel.py:75` |
| 7 | **加入链接**（`familiar://join#base64url(JSON{v,t,r,k,h})`） | 只有已登录设备（`devices.pairing.create`，5 分钟默认、60–1800 s）或服务器终端（`pam pair`，默认 30 分钟、可到 60 分钟）能生成；一次性；同时最多 5 个；**只走 Noise**，HTTP 登录直接拒 `pairing_token`；链接里带名册、`core_pub`、`host_id`。 | `auth.py:62-70,209-252`、`rpc.py:2026-2040`、`cli.py:643-670`、`gateway.py:636-637,1951-1957` |
| 8 | **"申请在已登录设备上确认"** | 新设备 `POST /v1/auth/login_request` 拿 6 位码；已登录设备弹卡片，要在 3 个候选数字里选对才允许；选错作废；5 分钟；每来源 10 次 / 10 分钟、同来源待批 ≤2、全局 ≤20；新设备长轮询 `login_poll`（≤25 s）；批准人记入 `approved_by`。**唯一会发系统通知的登录事件**（`login.requested`）。 | `access.py:21-29,89-124`、`gateway.py:526-529,658-676`、`rpc.py:2124-2135`、`push.py:33,144`、`Notifier.kt:577`、`AppState.swift:897`、`LoginApproval.tsx` |
| 9 | **局域网 / tailnet 免口令（`auto_login` / `auto_ok`）** | **代码里没有"局域网免口令"。** `auto_ok` 只对两种情况成立：请求来自 Core 本机（回环、无转发头、非公网入口），或 Core 还没有主人时的第一台设备。局域网 / tailnet 上的新设备需要口令或他机确认。AD:63,78 与 SD 的"局域网里自动重新登录"已过时。 | `gateway.py:1098-1114,1195-1203`、`config.py:193-199`、`auth.py:115-120` |
| 10 | **公网入口页"这是一台私人的 Familiar"** | 健康检查在公网入口返回 `new_device:"invite"`；Web 显示 `PrivateFamiliar`：输口令，或显式点"申请在已登录设备上确认"；不再默认弹登录申请。 | `gateway.py:878-881`、`PrivateFamiliar.tsx`、`privateGate.ts:14-19` |
| 11 | **接入码（relay 加入码）** | 装机脚本 / App 向中继 `POST /join`（带一个固定平台常量头，**值不在此出现**）换 30 分钟接入码；Core `POST /register?code=` 换 `relay_token`；卸载时 `POST /unclaim` 释放。`/join` 全局 20 次 / 分钟。 | `relay/worker.js:3-15,42-51,61-68,123-132`、`install_core.sh:600-650`、`uninstall.py:104-134`、`ownMachine.ts` |
| 12 | **一次性 claim 登录** | 装好服务器后用 `pam owner set-claim` 的一次性口令经中继登录；Noise `hello.claim`，24 h，错 5 次作废，**HTTP 登录拒绝 claim**。 | `auth.py:146-194,296-315`、`gateway.py:1943-1950`、`ownMachine.ts` |
| 13 | **分享口令（朋友算力）** | `FAMILIAR-` + 16 位 Crockford base32 = 80 bit，库里只存 sha256；只借算力，**不进入分享者的 Core、不产生登录**；分享方身份 `keys/share_ed25519.key`。 | `compute_share/codes.py:1-16`、`link.py:2-5,38-44`、`share_receive.py:4,158` |
| 14 | **Noise 通道与设备身份** | `Noise_XX_25519_AESGCM_SHA256`；**端钉住 Core 公钥**（登录时拿到 `core_pub`，握手 msg2 对不上就不发 msg3、令牌不出手，关 4010）；**端的 Noise 静态密钥每连接随机**（`noise.ts:85`），Core 不认设备公钥——**设备身份 = 持有令牌**，令牌不绑设备密钥【事实 + 推断：被盗令牌可在另一台机器上使用，直到过期/吊销】。 | `keys.py:16-34`、`noise.ts:1-5,85`、`AuthApi.kt` `pinOf`、`auth.py:249-263` |
| 15 | **各端本地存储** | Web：`localStorage` `pam.session`（含令牌）/`pam.node_id`/`pam.custom_entry`/`pam.boot.v1`；Android：`EncryptedSharedPreferences pam_secure`（AES256_GCM MasterKey，失效则重建）+ `pam_plain`（`node_device_id` 取自 ANDROID_ID），`allowBackup=false`；Mac：`UserDefaults`（`node_id`、名册、`core_pub`、`custom_entry`、`device_removed`）+ Keychain（refresh）；SSH 凭据在 `CredentialVault`；Windows：`safeStorage`/DPAPI 信封、0600、`.bak`。 | `bridge.ts:16,198-212,248-250,349`、`SecureStore.kt:28-60,134`、`Store.swift:1,18-24,152-158,267-271`、`CredentialVault.swift`、`windows/src/session-store.ts` |
| 16 | **连接器 / IM 令牌** | 凭据放数据目录里 `connectors.toml` 与各通道文件，**不在工作区**；聊天里出现的凭据会打码；**代码里没有 OAuth 框架**（Python 侧搜 `oauth` 无命中）。登出时**没有**撤销连接器授权的路径（DS §9.5 写了，未实现）。 | `connectors.py:1-8`、`credentials.py:1-10`、`channels/__init__.py:1-14` |
| 17 | **工具权限与授权记忆** | Sentinel：`approvals`（待决）、`grants`（按工具+范围+生命周期）；`grants.revoke` 就是删行；`EVERY_TIME` 的动作（如 `device.unpair`）不看授权。授权**与设备无关**：移除设备不会清授权。节点命令权限 `nodes.permissions` 是端自报的 OS 权限状态，不是授权。 | `db.py:137-145`、`rpc.py:1730,1785,1827`、`sentinel.py:75,222` |
| 18 | **数据控制** | `data.export` / `data.import` / `data.reset` / `data.backups.*`；重置时 `KEEP_TABLES`（含 `auth_tokens devices nodes grants`）与 `KEEP_KV`（`owner.` `network.` `devices.` `models.` 等）**保留登录态**；确认身份四选一：系统验证（`macos`/`android`）、口令、他机"允许"、输入确认短语等 10 s。 | `data_controls.py:40,53-60,974,1339-1367,1386,1491,1542,1690-1694` |
| 19 | **"登出 / 切号 / 删号 / 重装"** | 见 §1.5 | |

### 1.3 设备加入与移除时序

**A. 加入链接路径**

```mermaid
sequenceDiagram
  autonumber
  participant A as 已登录设备
  participant C as Core
  participant N as 新设备
  A->>C: devices.pairing.create ttl 60到1800秒
  C-->>A: ppt 令牌 与 familiar join 链接 含名册 core_pub host_id
  A-->>N: 带外传递链接或二维码
  N->>C: Noise 握手 钉住 core_pub 后 hello 带 pairing_token node_id platform
  C->>C: redeem_pairing 比对 sha256 一次性 删除
  C->>C: upsert_device 与 _issue 令牌
  C-->>N: access 12h 与 refresh 90d 与名册 与 core_pub
  Note over C,A: 此路径没有任何通知发给 A
```

**B. 申请确认路径（公网或局域网上没有口令的新设备）**

```mermaid
sequenceDiagram
  autonumber
  participant N as 新设备
  participant C as Core
  participant A as 已登录设备
  N->>C: POST login_request node_id platform
  C-->>N: request_id 与 6位码
  C-->>A: 系统通知 login.requested 与卡片 含3个候选数字
  N->>C: 长轮询 login_poll 最多25秒
  A->>C: login_requests.decide allow 与 所选数字
  alt 选对
    C->>C: login_approved 并 set_approval 记录由谁允许
    C-->>N: 令牌
  else 选错或拒绝
    C-->>N: denied 该申请作废
  end
```

**C. 移除设备**

```mermaid
sequenceDiagram
  autonumber
  participant A as 已登录设备
  participant C as Core
  participant D as 被移除设备
  A->>C: devices.remove node_id
  C->>C: 吊销该设备全部令牌 设 removed_at 清 custom_name
  C->>C: 删 nodes 行 作废它的加入链接与待批登录
  C-->>D: 关闭连接 4401 device_removed
  D->>C: 之后 login 或 refresh
  C-->>D: 403 device_removed 整屏提示已被移除
  opt 用户在 D 上点 重新连接
    D->>C: login 带 rejoin true 并按其他路径证明身份
    C-->>D: 重新签发 保留设备行
  end
```

### 1.4 各种登录路径决策树

```mermaid
flowchart TD
  S["一台没有有效令牌的设备想进来"] --> G{"用公网入口的浏览器吗"}
  G -- "是" --> PP["先看到 这是一台私人的 Familiar<br/>输口令 或 点 申请在已登录设备上确认"]
  G -- "否" --> Q0
  PP --> Q0{"手里有什么"}
  Q0 -- "familiar join 加入链接" --> J["Noise hello 带 pairing_token<br/>一次性 5到30分钟 无通知"]
  Q0 -- "一次性 claim" --> CL["Noise hello 带 claim<br/>24小时 错5次作废 无通知"]
  Q0 -- "只知道地址" --> H["POST /v1/auth/login"]
  Q0 -- "接入码" --> RJ["向中继 join 再 register<br/>换 relay_token 只解决连得上<br/>不解决登录"]
  H --> R{"这台设备被移除过吗"}
  R -- "是 且没带 rejoin" --> X["403 device_removed"]
  R -- "否 或 带 rejoin" --> AU{"auto_ok 吗"}
  AU -- "是: 请求来自 Core 本机 或 无主人时的第一台" --> OK["签发令牌 无通知"]
  AU -- "否" --> PW{"口令正确吗"}
  PW -- "是" --> OK
  PW -- "错 按来源计数<br/>5次锁5分钟 再5次锁30分钟" --> PW
  PW -- "没设口令或不想输" --> LR["login_request 6位码 3选1 5分钟"]
  LR --> AP["已登录设备选对并允许"]
  AP --> OK2["签发令牌 并发 login.requested 通知"]
  J --> OK
  CL --> OK
  RJ --> H
```

### 1.5 登出 / 切号 / 删号 / 重装 现在对应什么

| 用户动作 | 现在实际发生什么 | 令牌是否失效 | 数据 | 位置 |
|---|---|---|---|---|
| **登出（本设备）** | **没有这个动作。** 最接近的是 OwnMachine 里的"只在这台设备上断开"：仅清本机"自选入口"（`saveCustomEntry(null)`），**不吊销令牌、不清会话** | 否（令牌仍有效，直到 12 h / 90 d） | 不动 | `OwnMachine.tsx:74-85`、`bridge.ts:349` |
| **退出所有其他设备**（已实现于分支 claude/device-login-hardening） | 只有"改口令"会副作用式吊销其他设备令牌；单独的动作**没有** | 改口令时是 | 不动 | `auth.py:122-136` |
| **切号** | 没有"号"；"换一台 Familiar" = 改自选入口 / 重新加入另一个 Core；多 Core 并存的切换器**没有**【没找到】 | — | 各 Core 各自一份 | `bridge.ts:198-212` |
| **删号** | 没有账号。相近：`data.reset`（清内容、保留登录与设备）；`machine.uninstall`（释放中继 claim → 停服务 → 删数据目录，整个 Core 没了） | reset 保留；uninstall 随数据目录消失 | reset 清内容；uninstall 全删 | `data_controls.py:1542`、`uninstall.py:104-134,191` |
| **重装 App** | Android：`allowBackup=false` 且 Keystore 失效则重建 → 令牌丢，需重新加入；Mac：Keychain 里的 refresh 可能**残留**，删 App 不会吊销服务器侧令牌；Web：清站点数据即丢 | **服务器侧不吊销**，旧令牌到期前仍有效 | 数据在 Core，端不丢数据 | `SecureStore.kt:28-60`、`Store.swift:152-158` |
| **丢设备** | 在另一台设备的设备页"移除"→ 令牌吊销 + 断连；若**所有设备都丢**：Core 本机上免口令进（回环 auto_ok）；服务器上用终端 `pam owner set-passphrase` / `pam pair` | 移除后立即 | 可选 `devices.purge_data` 删它传来的数据 | `device_purge.py`、`cli.py:621-670` |

> 与 AD 对照：AD 的"事件表"同样写"登出 / 删号"为"没有"，**与本节一致**；AD:63,78 的"局域网里自动重新登录"与代码不一致（见 §4.3）。

### 1.6 各形态主机的"忘口令 / 全设备丢失"出路（现状）

| 主机形态 | 出路 | 评价 |
|---|---|---|
| Mac / Windows 本机核（App 与 Core 同机） | 在这台机上打开 App 回环免口令进入（`auto_ok`）；改口令 Mac 可用系统验证，Windows 要旧口令 | 数据不丢；Windows 上想**改**口令却忘旧口令时【推断】走不通，只能终端 CLI |
| 服务器（Linux，经中继 / 公网） | 必须 SSH 到服务器：`pam owner set-passphrase`（会吊销所有令牌）或 `pam pair`（出一个 30 分钟加入链接）；**没有任何面向非技术用户的文档或 App 内入口** | 缺口。DS §9.5 写的 `reset-passphrase` 并不存在（CLI 只有 `set-passphrase / set-claim / status`） |
| 没设口令的 Familiar + 所有设备丢 | 与上同：只有服务器终端 | 更糟：没有口令可"忘"，也没有恢复码可用 |

---

## 2. 我们之前计划了什么（计划列）

| 文件 | 日期 | 计划 | 与现状的距离 |
|---|---|---|---|
| LP §2.1 / §2.3 / §7 | 10-28 | 对外产品：账号 = **用户名 + 密码 + 邀请码**；找回 = **管理员重置**，不收邮箱 / 手机；账号在 Core 之外，Core 只验账号服务签发的凭据 | **未做**；现状无账号 |
| LP §3.2 / §4.1 | 10-28 | 官方云：每用户一个 Core；平台模型额度（1B tokens/天） | **取消**（用户已定"不会做官方云"） |
| LG L58 "对外产品化方案" | 10-29 | 注册 = 用户名+密码+邀请码，**找回 = 邮箱验证码**；运行位置三选一；模型来源三选一 | 与 LP 矛盾（LP 不收邮箱）；未做 |
| SS §0' | 10-30 | 设置里完整账号页（改密、登出、删号、找回走邮箱码）；写明"依赖注册体系" | 未做；账号页只有设备管理 |
| DS §9.1–9.6（L407-520） | 早期 | argon2id 口令；Ed25519 签名令牌 1 h；`auth.logout`（撤销本地连接器授权）；`pam owner reset-passphrase`；多设备同时在线 | 全部**未按原样实现**（现状 scrypt、不透明令牌 12 h、无 logout、无 reset-passphrase） |
| RQ R20（L151-158） | 早期 | R20.1 不做注册；R20.4 登出清授权 | R20.1 与 LP 直接矛盾；R20.4 未实现 |
| AD | 11-09 | 单主人；事件表：登出 / 删号 = 没有；数据在 Core，端不带数据 | **这是对现状的正确描述**（除"局域网自动登录"一句） |
| PD §4.1 / §4.2 | 11-11 | "官方云上给每人开一个 Core" 列为**不做**的原则；"账号注册 已做，先不进发版" | §4.1 与现状和用户意愿一致；§4.2 "已做"没有代码对应，最可能指加设备流程【推断】 |
| 11-12 用户口径 | 11-12 | "这个版本不再加固"；删号是单独一个包 | 加固被推迟；本文件正是把它列成功能包 |

## 3. 上一轮评估（AA）要点与取舍

- 结论：现状是"单用户设备体系"，17 项缺口里 **忘口令、登出、会话管理、事件通知、限速落盘、哈希升级、令牌 URL 参数、设备上限** 等多数经本次代码复核仍成立。
- 推荐路线 A（先单用户加固）→ B（官方云邀请制）→ 开放注册：**B 与之后阶段整体作废**；A 阶段保留，本文 §5 把它改写成功能包。
- 本次复核**纠正** AA 两处：① AA 认为存在"局域网免口令"——代码里没有，只有本机回环与无主人首台；② AA 漏了已有的"只在这台设备上断开"与"从服务器上卸载 Familiar（释放中继 claim）"。
- AA 的计划部分带工期，本文**不沿用任何时间估算**。

## 4. 逆向别人 + 逐维对比

### 4.1 逆向对象是谁，各自怎么做（含出处）

| 对象 | 是什么 | 注册 / 登录 | 设备绑定与会话 | 找回 / 登出 / 删号 | 多设备 / 数据归属 | 出处 |
|---|---|---|---|---|---|---|
| **Muse（Meta，macOS + Android 逆向）** | Meta 的 Muse 桌面 / 手机 App | Meta 账号：OTP / 密码 / passkey / 2FA；登录后还有"激活"阶段（年龄 / 邀请 / 候补 / 地区 / 条款） | 令牌链 FRL → ABRA → VM token + notary token；VM 侧再有 CVM key（6 位 PIN 解锁）；`lease-vm` 租云上虚拟机；设备以 `node.register` / `client.register_capabilities` 注册 | 登出会清 CVM key + 连接器授权并广播；重置密码时"在其他地方登出"；`node.unpair` 由 agent 工具发起，**设置页无移除入口** | 账号 → 官方云 VM；数据在 Meta 侧；Trusted Network 同伴用 SAS 码 | `QD/A1-核心/muse-macos-逆向-登录配对通信.md` §1–2、`muse-android-逆向-节点配对通信.md` §2、`pam-muse-ref/specs/settings-re/muse-android.md` |
| **nanoMuse（开源 Muse 仿作；OpenMuse 为其已归档前身）** | 本机 App + 可选自托管 relay（"nanoMuse Cloud"） | **邮箱 / 大陆手机 + 6 位验证码**，密码可选（scrypt，默认最短 8 位，错多了锁一段）；self-host 可 `required=false` 关掉账号 | 每台设备持有一个 key；"sign-ins"列表：每个 key 怎么登的（验证码 / 密码）、可逐个撤销；`401 bad_key` → 在别处"Sign out everywhere" | **Sign out / Sign out everywhere / Delete the account**；删号后 key 墓碑 `deleted_keys` 保留 90 天、不含账号信息；额度属于地址，重新登录不翻倍 | 对话同步经 relay（可关）；设备本地按账号分目录；hub 设备列表带 "Forget"；C12 状态归属表 | `~/Documents/nanoMuse-src/docs/cloud.md:10-71`、`docs/sync.md:32,138`、`cloud/nanomuse_cloud/service.py:824,882,1187,1222,1356,1363,1390`、`pam-muse-ref/specs/settings-re/`、`docs/self-hosting.md` |
| **Grok Bot（Cursor 的云电脑 / 本地 Agent）** | 官方云电脑 + 用户本机 | PKCE 浏览器登录 + 轮询（桌面端不画表单） | `machine_id` 设备列表；**没找到**配对码机制 | 【没找到】专门的找回 / 删号流程文档 | 官方云电脑 + 本机 | `QD/A1-核心/grokbot-*.md`（L193、199、212 附近） |
| **Mika（自托管中继）** | 手机端 + 自托管 relay | **没有自家账号**；模型提供方登录（xAI 设备码、OpenRouter PKCE） | owner key 创建 **5 分钟一次性配对码** → 设备凭据 → 手机 access token；**一次只配一台手机**（relay README 描述） | 吊销 = 在 owner 侧撤销凭据；没有"账号级"登出 / 删号 | 数据在用户自己的机器 + relay 只中转 | `~/Documents/mika-src-latest/tools/relay/README.md`、`docs/dev/account-signin.md` |
| **其他（旁证，来自 A3 竞品档案）** | ChatGPT Codex、WorkBuddy、Manus、Kiro、Cursor、Tailscale、Claude/Devin | Codex：邮箱 + Google/Apple/Microsoft + 设备码；其余多为托管账号 | 多为账号下设备列表 | 多为账号级登出 / 删号 | 托管 | `QD/A3-账号与云电脑/模块1-账号-竞品做法.md`、`…/codex-app-运行位置与账号-逆向.md:12-27`、`…/workbuddy-账号与运行位置-逆向.md` |

**读法**：Muse / nanoMuse / Grok Bot 的"账号"都是托管服务里的概念；**和我们最像的是 Mika（单主人 + 配对码 + 设备凭据）**，在设备层又和 Muse 的 node 名册类似；nanoMuse 的 sign-in 列表 / sign out everywhere / 事件时间线，是不依赖官方云也能照做的最小参照。

### 4.2 十二维 × 四列对比（每格 = 短句 + 出处）

> 列：**现状** / **之前计划（LP·LG·SS·DS·RQ）** / **上一轮评估（AA）** / **逆向别人**。⚠ = 与其他列矛盾；❌ = 没有。

| 维度 | 现状 | 之前计划 | 上一轮评估 | 逆向别人 |
|---|---|---|---|---|
| **注册** | ❌ 无；装好第一台自动成为主人（`auth.py:105-120`） | LP：用户名+密码+邀请码 ⚠；RQ R20.1：不做注册 ⚠；PD：「账号注册已做」⚠（【推断】指加设备流程） | 单用户阶段不做注册；之后官方云邀请制（**作废**） | Muse：Meta 账号 + 激活阶段；nanoMuse：邮箱/手机验证码；Mika：无；Grok Bot：浏览器 PKCE |
| **登录方式** | 口令（可空）/ 他机确认 / 加入链接 / claim；本机回环与无主人首台免口令（`gateway.py:1195-1203`） | LP：用户名+密码；DS §9：argon2id 口令 + Ed25519 令牌 ⚠；AD / SD 写"局域网自动登录" ⚠ | 列出缺口 14 项，指出"无局域网免口令"的偏差（本次确认） | Muse：OTP/密码/passkey/2FA；nanoMuse：验证码或密码；Mika：配对码 |
| **找回** | ❌ App 内无；服务器终端 `set-passphrase`（`cli.py:621-632`）；DS 的 `reset-passphrase` 不存在 ⚠ | LP §7：管理员重置 ⚠；LG L58 / SS §0'：邮箱验证码 ⚠；二者互相矛盾 | 建议恢复码 / 本机重置（作为必须项） | Muse：OTP / 重置密码；nanoMuse：重新要验证码；Mika：重新配对；均靠账号服务或 owner key |
| **登出** | ❌ 仅"只在这台设备上断开"，不吊销（`OwnMachine.tsx:74-85`） | DS §9.5 / RQ R20.4：`auth.logout` 撤销连接器授权 ⚠ 未实现 | 列为缺口 | Muse：登出清 CVM key + 连接器授权；nanoMuse：Sign out / Sign out everywhere |
| **删号** | ❌ 无账号；有 `data.reset`（保留登录）与 `machine.uninstall`（整个 Core）（`data_controls.py:1542`、`uninstall.py:191`） | SS §0'：账号页含删号；11-12：删号单独一个包 | 依赖官方云（**作废**） | nanoMuse：Delete the account（key 墓碑 90 天）；Muse：账号级（细节【没找到】） |
| **多设备** | 多台同时在线，**无数量上限**（`auth.py:380-387`） | DS §9：多设备同时在线 | 提出设备上限（17 项之一） | Muse：node 名册；nanoMuse：每设备一个 key、hub 设备列表；Mika：一次一台手机 |
| **设备管理** | 名册 / 重命名 / 移除 / 重新连接 / 批准记录齐全（`rpc.py:1982-2063`） | SD §5/7（设备页、`device_removed`） | 认可已有；指出"没有设备丢失后的恢复" | Muse：`node.unpair` 无界面入口；nanoMuse：Forget（仅离线）+ sign-in 撤销 |
| **会话管理** | ❌ 无会话列表；令牌无最近使用 / 来源 / 方式字段（`db.py:250-252`）；无退出其他设备 | DS：令牌 1 h ⚠（现状 12 h / 90 d） | 缺口：无会话列表、无登录事件 | nanoMuse：sign-ins 列表可逐个撤销；Muse：改密时登出其他处 |
| **数据归属** | Core 即数据所有者；端不带数据；`data.export` 可导出（`data_controls.py:1386`；AD） | LP：官方云 Core ⚠（**取消**）；AD：单主人 | 单用户阶段与现状一致 | Muse：官方 VM；nanoMuse：账号 + relay 同步（可关）、本地按账号分目录；Mika：用户自己的机器 |
| **分享 / 协作** | 分享口令（80 bit）借算力，与登录独立（`compute_share/codes.py`） | LP：未涉及；AD 把分享口令与登录区分 | 提醒两套口令别混 | Muse：Trusted Network + SAS 码；nanoMuse：邀请奖励 / hub；Grok Bot：团队分享【细节没找到】 |
| **模型额度** | 用户自己的 key / 引擎 / 朋友分享算力；**无平台额度** | LP §4.1：平台 1B/天 ⚠（**取消**） | 依赖官方云（**作废**） | Muse：订阅用量；nanoMuse：账号免费额度（按地址一份）；Grok Bot：订阅 |
| **运行位置** | 用户自己的机器（本机核 / 服务器 / 家里电脑）；官方云不做 | LP：官方云 ⚠（**取消**）；LG：三选一（含官方云） | 同左（**作废**官方云） | Muse：官方 VM；nanoMuse：官方 / 社区 / 自托管 relay；Grok Bot：官方云电脑 + 本机；Mika：自托管 |

### 4.3 区别与矛盾清单（需要被看见的）

1. **注册**：RQ R20.1「不做注册」 vs LP「用户名+密码+邀请码」 vs PD「账号注册已做」 vs 代码「无」。——**结论**：以代码与 AD 为准：不做注册。
2. **找回**：LP「管理员重置、不收邮箱」 vs LG / SS「邮箱验证码」 vs DS「`reset-passphrase`」 vs 代码「只有 `set-passphrase`」。——**结论**：不引入账号服务，故邮箱验证码不可行；只剩"恢复码 + 终端重置"。
3. **令牌**：DS「Ed25519 签名 1 h」 vs 代码「不透明随机串 12 h / 90 d、库里只存哈希」。——现状更简单，但**令牌不绑设备密钥**（§1.2-14）。
4. **口令哈希**：DS「argon2id」 vs 代码「scrypt N=2^14」；**nanoMuse relay 用同一参数**（`service.py` / `cloud.md:50`）——不是我们独有的弱点，但仍低于常见建议【推断：按通用做法，此处是评价而非出处】。
5. **局域网自动登录**：AD:63,78、SD 说有 vs 代码只有本机回环 / 无主人首台（`gateway.py:1195-1203`）。——文档已过时。
6. **登出**：DS / RQ「`auth.logout` 清连接器授权」 vs 代码「无」 vs AD「没有」。
7. **设备移除**：RPC 允许移除自己与最后一台，UI 与助理工具各自再拦（`rpc.py:2058` vs `builtin_tools.py:1522-1525`）——三处规则不一致。
8. **官方云**：LP / LG / AA 全依赖官方云 vs 用户明确"不会做官方云"——这三份里一切"每用户一个 Core""平台额度"项作废。
9. **隐私页**：此前评估担心"官方云与隐私页冲突"；官方云取消后，隐私页"数据存在你自己的机器上"的表述在现状下**仍然成立**（不在本方案范围，不改）。
10. **逆向对象的做法 vs 我们的前提**：托管账号制的"账号级登出 / 删号 / 找回"都依赖账号服务；我们没有账号服务，所以**不能照搬名字，只能照搬效果**（例如"退出所有其他设备"对应吊销该 Core 全部其他令牌）。

---

## 5. 方案：只列功能（不含时间，不含官方云）

### 5.0 与「一台 Familiar = 一个人」的兼容原则

- **不引入多租户**：不加用户名、用户表、权限角色；所有新功能都是**同一个主人**的第二、第三把"钥匙"或"开关"。
- **不引入账号服务**：恢复码与口令一样是主人自己持有的秘密，哈希存 kv（如 `owner.recovery`）；通知、事件走 Core 本机已有的推送通道（`push.py`）。
- **新表 / 新键要进 `data_controls` 分类**（现有 `KEEP_TABLES` / `KEEP_KV`，否则分类测试会拦）：登录事件表属于"认证状态"，`data.reset` 应保留、`data.export` 不应带出。
- **设备层现有行为保持不变**：移除 / 重新连接 / 批准记录 / 加入链接 / 申请确认全部保留，新增功能只补会话层。

### 5.1 必须（没有它，新用户 / 换机 / 丢设备会卡死，或有安全洞）

| # | 功能 | 用户可见效果 | 验收标准（可测） |
|---|---|---|---|
| M1 | **忘口令 / 全设备丢失的恢复路径**（已实现于分支 claude/device-login-hardening） | 设口令时（或设置里）可生成一次性**恢复码**并强提示保存；忘口令时在登录页点"忘记口令"，输恢复码即可设新口令；用过即作废并展示新恢复码。服务器终端 `pam owner reset-passphrase` 补齐（并有一页非技术用户能看懂的说明）。 | ① 持恢复码设新口令成功，且其他设备令牌全部被吊销；② 恢复码用一次后再用返回错误；③ 恢复码错 5 次后该来源被锁；④ 恢复码哈希入库，不出现在日志与 `data.export`；⑤ 没设口令的 Familiar 也能生成恢复码（用于"全设备丢失"）。 |
| M2 | **登出本设备**（已实现于分支 claude/device-login-hardening） | 设置里有"退出登录"：服务器侧吊销**这台设备**的 access + refresh，本机清会话、`boot` 缓存与连接器本地授权；设备页里这台仍显示（离线），可重新登录，不标记为"被移除"。 | ① 登出后该令牌调用任何 RPC 返回 401；② Web / Android / Mac / Windows 四端都有入口且清空本地会话；③ 登出不触发 `device_removed` 整屏；④ "只在这台设备上断开"（不吊销）与"退出登录"在文案上区分清楚。 |
| M3 | **退出所有其他设备** | 一键让除当前设备外的所有设备回到登录页，**不用改口令**；设备保留在名册（不是"被移除"）。 | ① 动作后其他设备的连接在复查周期内（`gateway.py:422-432`）断开，刷新令牌也失效；② 当前设备不掉线；③ 其他设备可再次用口令 / 确认登录；④ 动作要求验证（口令 / 系统验证 / 他机允许，同 `data.confirm` 规则）。 |
| M4 | **新设备加入 / 口令变更 / 恢复动作的系统通知 + 登录事件记录**（已实现于分支 claude/device-login-hardening） | 任何一台设备**成功加入**（口令、加入链接、claim、他机批准、重新连接）或**口令被改、恢复码被用、其他设备被退出**时，其他在线设备收到**系统通知**（不经 LLM、不受克制策略、用户已定）；设备页能看到"最近加入 / 登录事件"（时间、方式、来源类型、设备名，不含令牌与 IP 明文以外的个人数据）。 | ① 四种成功路径各触发一条通知，现状只有 `login.requested` 有通知（`push.py:33,144`）；② 通知不依赖助理在线；③ 事件表有时间、`method`、`node_id`、结果（含失败计数摘要）；④ 通知可在设置里按事件类型关闭**除"口令变更 / 恢复码被用"外**；⑤ `data.reset` 保留事件、`data.export` 不含。 |
| M5 | **口令限速：落盘 + 单主人全局阈值**（已实现于分支 claude/device-login-hardening） | 重启 Core 不会清掉"被锁"状态；换很多 IP 暴力猜也不行：整个主人在一个窗口内失败过多后，**口令登录暂时关闭，只能走"已登录设备确认"**，并通知主人。 | ① 重启后同一来源仍处于锁定；② 模拟 N 个来源各失败 K 次后，全局阈值触发，口令路径返回 `too_many` 而确认路径仍可用；③ 阈值触发产生 M4 的一条通知；④ 计数在 `data.reset` 后保留。 |

#### 5.1.1 M1–M5 的实现要点（分支 claude/device-login-hardening）

- **M1 恢复**：恢复码 `XXXXX-XXXXX-XXXXX-XXXXX`（100 位随机），只存 scrypt 哈希（kv `owner.recovery`），不进日志与 `data.export`；第一次设口令时默认强制展示一次（配置 `[auth] recovery_on_set`，默认 true；点「稍后」后设置页留一行持续提醒）；没设口令也能在设置里生成。登录页「忘了口令」输恢复码 + 新口令（`POST /v1/auth/recover`）；本机终端 `pam owner reset-passphrase` / `pam owner recovery-code`。恢复后除当前设备外所有令牌作废，并换一个新恢复码；用过即作废，错 5 次该来源锁 5 分钟、再错锁 30 分钟。
- **M2 登出本设备**：`auth.logout` 作废这台的 access + refresh（reply 发出后才断连接），名册里保留这台，不触发 `device_removed`；各端设置 › 设备有「退出登录」（Web 发 `session.clear`，Mac / iOS / Windows 原生丢掉本机令牌，Android 走 `App.signedOut`）。
- **M3 退出所有其他设备**：`auth.logout_others`，已设口令时需系统验证或口令（失败走持久化的 5 次 / 10 分钟窗口），保留名册；内部令牌不受影响。
- **M4 通知与事件**：新表 `login_events`（谁 / 设备 / 方式 / 路径 / 何时；保留 90 天、最多 500 条；`data.reset` 保留、`data.export` 不含）；`security.notice` 事件走既有 push 戳（新增常开的 `security` 类，不受「推到系统通知的事」档位和免打扰限制），文案由 Core 按中英文写好，不经模型；做这件事的设备自己不弹。口令变更、恢复码被用、其他设备被退出一律常开，没有关闭开关。设备页「最近登录动态」可看。本机免口令的登录只记事件、不通知。
- **M5 限速**：新表 `auth_throttle`（来源只存加盐哈希）；`access.py` 的 `_fails` / `_asks`、口令修改的 5 次锁、`data.confirm` 的失败计数全部落盘，Core 重启不清零。全局阈值：不管来源，600 秒内口令失败 20 次 → 未信任来源的口令登录整体暂停 15 分钟（再触发 60 分钟），返回 `too_many` + `need_approval`，确认路径照常。**不会锁住主人**：本机、已登录设备、30 天内成功登录过的来源不受全局暂停影响，本机失败不计入全局；设备页可一键解除暂停（`auth.guard.release`）。恢复码不受全局暂停，只受按来源的恢复锁。
- **没做**：「他机允许后重置口令」「事件可由用户清空」「按事件类型关通知」；Android 登录页没有「忘了口令」输入框（已登录后的生成 / 查看 / 设置都有）。

### 5.2 建议（不做不会卡死，但明显更安全 / 更清楚）

| # | 功能 | 用户可见效果 | 验收标准 |
|---|---|---|---|
| S1 | **会话 / 设备详情页** | 设备页每台显示最近使用时间、登录方式（口令 / 链接 / claim / 他机允许）、来源类型（本机 / 局域网 / 公网 / 中继）、当前是否在线；可对单台"退出登录"（保留设备）或"移除" | 令牌表能回答"这台设备用什么方式、多久前最后一次使用"；不新增 IP 明文持久化 |
| S2 | **口令哈希升级为带参数升级的方案** | 用户无感；旧哈希在下次成功登录时透明重哈希 | 老口令仍可登录；登录后库里为新格式；`data.export` 不含 |
| S3 | **废止 URL 里的 `?access_token=`** | 附件 / 预览链接改用短时一次性签名 | 响应日志里不再出现长期令牌；旧客户端有降级期（见问题 Q8） |
| S4 | **未设口令提示 + 设置页"登录与安全"汇总** | 没设口令且开着公网入口时，设置里有明显提示；"登录与安全"集中放：口令、恢复码、退出所有其他设备、最近事件 | 公网入口 + 无口令时提示可见；四个入口都能到达 |
| S5 | **Mac / Windows 重装与"退出并清除本机"** | 删 App 前可一键"退出并清除本机"（吊销 + 清 Keychain） | Mac Keychain 里不再残留 refresh；服务器侧该令牌 401 |
| S6 | **统一"移除设备"规则** | RPC / UI / 助理工具一致：不允许移除"当前这台"和"唯一一台"，要退出请用登出 | 三处规则一致；RPC 层加最后一台保护 |
| S7 | **"彻底删除"入口说明统一** | 设置里一处讲清 `data.reset`（清内容）与 `machine.uninstall`（整个 Core 没了）的区别与后果 | 文案与行为一致；卸载时释放中继认领（已有）有提示 |
| S8 | **中继 `/join` 的平台常量换成可轮换的校验** | 用户无感；防止常量泄露后被刷接入码 | 常量可轮换，旧版本 App 有兼容期；`/join` 限速保持 |
| S9 | **关于令牌绑定设备的评估与（若采纳）实现** | 被盗令牌不能在别的机器上直接用 | 令牌与设备密钥绑定后，换机复用被拒；若不做，在文档里写明风险 |

### 5.3 暂不做（含原因）

| 项 | 原因 |
|---|---|
| 用户名 / 注册 / 邀请码 / 邮箱或手机验证码 | 需要账号服务，与"一台 Familiar = 一个人、无账号服务"冲突；官方云取消后无处承载 |
| 账号级删号、账号级额度、平台模型额度 | 没有账号；额度是官方云的前提 |
| 多人共用同一台 Familiar（子账号 / 角色） | 破坏"一台 = 一个人"；分享算力已能满足"借算力" |
| passkey / TOTP / 硬件密钥 | 价值在于账号服务；单主人可先靠恢复码 + 通知 |
| 多 Core 并存的"切号"界面 | 用户无此诉求；可后评估（Q9） |
| 设备数量硬上限 | 加入需要已登录设备确认或口令，攻击面小；S1 的详情页更有用 |
| 隐私页改写 | 官方云不做后现有表述仍成立 |
| 跨 Core 的数据同步 | nanoMuse 的 C12 同步依赖 relay 账号；与"数据只在自己 Core"冲突 |

### 5.4 文档校正（不是功能，但应先于功能落地）

- DS §9：删除 argon2id / Ed25519 / 1 h / `auth.logout` / `reset-passphrase` 的过时描述，改写为现状。
- AD:63,78 与 SD：删去"局域网里自动重新登录"。
- RQ R20.1 与 LP §2.1：写明"不做注册、不做官方云"，避免再次被当成计划。
- PD §4.2：把"账号注册已做"改为实际指的内容。
- LG L58：删去"邮箱验证码找回"（与 §4.3-2 一致）。

---

## 6. 需要用户拍板的问题

| # | 问题 | 选项 | 推荐 | 理由 |
|---|---|---|---|---|
| Q1 | 恢复码是否**强制**在设口令时展示并要求确认保存？ | A 强制展示并勾选"已保存"；B 默认生成、可跳过；C 只在设置里手动生成 | **A**（可点"稍后"但会在设置里持续提示） | 这是唯一不依赖终端的恢复路径；强制太硬，所以允许稍后但持续提示 |
| Q2 | 忘口令时，App 内路径除"恢复码"外是否再提供"在已登录设备上重置"？ | A 只有恢复码；B 恢复码 + 他机允许后重置 | **B** | 他机允许本来就是现有信任根；丢恢复码但还有一台设备时不应卡死 |
| Q3 | "登出本设备"后该设备是否还留在设备页？ | A 留着（离线）；B 从名册里消失 | **A** | 保持"移除"的语义只在用户明确移除；登出只是回登录页，历史"由谁允许"不丢 |
| Q4 | 新设备加入通知默认发给谁？ | A 所有其他在线设备；B 只发给最近活跃的一台；C 用户在设置里选 | **A，且口令变更 / 恢复码被用不可关闭** | 通知的价值在于"没人漏看"；选择性关闭会让盗用没人发现 |
| Q5 | 令牌有效期要不要缩短？（现 access 12 h / refresh 90 d） | A 维持；B refresh 缩到 30 天、公网入口再短；C 不动 TTL，靠 S1 看"最近使用"自己清 | **C，先看数据再定** | 缩短会让长期不开的设备被迫重新确认；先有"最近使用"数据 |
| Q6 | 没设口令的 Familiar 在公网入口是否强提示甚至引导必须设？ | A 只提示；B 开公网入口时必须先设口令；C 不处理 | **A**（开公网入口时升级为 B 的强提示，不强制） | 与"可留空"的既有设计相容；风险在公网才显现 |
| Q7 | "退出所有其他设备"要验证身份到什么程度？ | A 已登录即可；B 同 `data.confirm`（口令 / 系统验证 / 他机允许） | **B** | 是破坏性动作，丢了一台已登录设备的人不应能一键踢掉其他所有设备 |
| Q8 | 废止 `?access_token=` 时，旧客户端是否保留降级期？ | A 立刻废止；B 两个版本降级期后废止 | **B** | 老版本 Android / Web 缓存可能仍在用；降级期内在设备页提示"需要升级" |
| Q9 | 是否需要"同时管理多台 Familiar（切号）"？ | A 不做；B 做一个轻量的"我的 Familiar"列表（本地存，不上云） | **A，等有真实诉求再做** | 不引入账号服务就没有跨 Core 的身份；本地列表可以后加 |
| Q10 | Mac / Windows 重装时是否主动提示"先退出登录"？ | A 不提示；B 在卸载引导或"关于"里提示；C 做"退出并清除本机"按钮 | **C** | 删 App 无法让服务器吊销令牌；按钮是唯一能做到的地方 |
| Q11 | 登录事件要保存多久？ | A 最近 N 条；B 90 天；C 用户可清 | **B + C** | 与令牌 90 天对齐；允许用户清除符合"数据归用户" |

---

## 7. 附录

### 7.1 推断清单（不是直接证据）
1. PD §4.2「账号注册已做」≈ 加设备流程（P11）。
2. 「令牌不绑设备密钥 → 被盗令牌可在别处使用」：事实是 Noise 客户端静态密钥每连接随机（`noise.ts:85`）、库里只存令牌哈希；推断是"因此被盗令牌可复用"，没有实测。
3. Windows「忘旧口令想改口令走不通」：由 `passphrase.py:33-55` 的验证规则推出，没有在 Windows 上实测。
4. scrypt N=2^14 "低于常见建议"是通用判断，非来自某份文档。
5. §3 对 AA 的复核限于代码阅读，没有运行端到端用例。

### 7.2 没找到
- Grok Bot 的配对码机制、专门找回 / 删号流程、团队分享的细节。
- Muse 账号级删号的流程细节、Muse "Trusted Network" 的完整重配规则。
- 我们仓库里 OAuth 框架、多 Core 并存切换器、设备数量上限、登出 RPC。
- 令牌的"最近使用 / 来源 / 登录方式"字段。

### 7.3 复验命令（只读）
```bash
cd /Users/yoligehude/Documents/pam-wt-userdev
rg -n "auto_ok|from_this_machine" core/src/pam/entry/gateway.py | head
rg -n "FAIL_LOCKS|FAIL_MAX|_fails" core/src/pam/identity/access.py
rg -n "def (set_passphrase|remove_device|refresh|redeem_pairing)" core/src/pam/identity/auth.py
rg -n "auth\.logout|reset-passphrase|reset_passphrase" core/src | head   # 预期无实现
rg -n "KEEP_TABLES|KEEP_KV|NATIVE_VERIFY" core/src/pam/datalife/data_controls.py
rg -n "login.requested" core/src/pam/initiative/push.py
```
