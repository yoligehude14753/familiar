# 身份与登录体系（唯一事实来源）

> 状态：**现行（0.6.1-beta6 统一身份重构之后）**。身份、登录、设备、令牌、设备凭据、加入链接、算力链接、中继接入码的事实以本文为准；别的文档与本文冲突时，以本文和 `core/src` 代码为准。
> 基线：`docs/USER_MANUAL.md` 同版本；本文按工作区里**改完后的代码**逐条核对（不是照抄旧文档），文中的 `文件:行号` 都取自本次工作区。
> 性质：只写现状，不写方案、不估时间。需要用户拍板的放在 §11。
> 证据口径：没标的 = 读到代码原文；**【推断】** = 由相邻事实推出、没有直接证据；**【未验证】** = 没在运行中核对。文中不出现任何凭证值。
> 配套：设备凭据的三处冗余存储见 [device-secret.md](device-secret.md)；文档矛盾清单见 [identity-conflicts.md](identity-conflicts.md)（那份的基线早于本轮，判定以本文为准）。

## 0 一页结论

1. **一台 Familiar = 一个主人（owner）**。一个数据目录、一个 `pam.db`、一个 Core 进程（[one-core.md](one-core.md)）。主人不是账号：没有用户名、邮箱、手机号，`owner_id` 只是 Core 第一次需要时随机生成的 id（`core/src/pam/identity/auth.py:182-187`）。
2. **「登录」= 一台设备从这台 Familiar 拿到一对令牌**（access `pat_…` 12 小时、refresh `prt_…` 90 天，`core/src/pam/conf/config.py:299-300`）。不是登录某个账号，也没有账号服务。设备身份 = 持有令牌（令牌不绑设备密钥，§4）。
3. **身份内核只剩 4 条通道**，全程不需要用户记住或输入任何凭据（旧的那几套已移除，逐条见 §9）：
   - `POST /v1/auth/login` —— **只保留本机回环免登录**（`[auth] auto_login` + `trust.auto_login_ok`）；
   - **Noise `/v1/noise` 兑换 1 天（`86400s`）一次性加入链接** —— `familiar://join#<b64u>` 与 `<https_entry>#join=<b64u>`（后者就是 `devices.pairing.create` 新增的 `web_link`）；
   - `POST /v1/auth/device` —— `pds_` 设备凭据（+ HttpOnly cookie `pam_device`，一年）换令牌，清缓存自愈；
   - `POST /v1/auth/refresh` —— 长期令牌轮换。
4. **服务器安装脚本内部的 claim 仍在，但不向用户暴露**：`pam owner set-claim` 写的是一次性首登密钥，只能走 Noise hello（§3 末段）。
5. **算力分享只剩一条机制**：`share.create` 默认 `max_members = 1`（严格一次性）、默认 30 天到期（`expires_at: null` = 长期有效），返回 `share_url` = `https://familiar.yoliyoli.uk/s#<code>`；Core 只存 `sha256`；同一 `device_id` 幂等，退出 / 被踢后第二台设备不能复兑（§6）。
6. **没有**：注册、用户名登录、账号服务、官方云、多用户、按设备划分的读权限、设备数量上限（§10）。**有**两种登出：`auth.logout`（吊销这台设备全部令牌，设备留在名册可再登录）与 `auth.logout_others`（退出所有其他设备）。
7. **算力链接不是登录**：朋友的 Familiar 只借推理，不进入你的 Familiar，也拿不到你的令牌（§6、§8）。
8. **官方中继的 `/join` 接入码不是用户登录**：它只让一台 Core 经中继被找到，登记后每台设备仍要自己拿令牌（§6 末尾）。

## 1 关系图

```mermaid
flowchart LR
  subgraph FAMILIAR["一台 Familiar = 一个 Core = 一个主人 = 一份数据"]
    OWNER["主人 owner<br/>kv owner.id（随机 id）"]
    CLAIM["一次性 claim（仅安装脚本）<br/>kv owner.claim* 24 小时 / 用一次"]
    PAIR["加入链接令牌 ppt_<br/>kv devices.pairing 最多 5 个 / 1 天 / 一次性"]
    TOK["令牌 auth_tokens（只存 sha256）<br/>pat_ 12 小时 / prt_ 90 天 / 用一次换一对"]
    DS["设备凭据 pds_（kv device.secret.*，每设备留 5 张）<br/>+ HttpOnly cookie pam_device（1 年）"]
    DEV["设备 devices 表<br/>node_id 平台 名字 removed_at last_seen"]
    DATA["全部数据：聊天 记忆 文件 目标…"]
    KEYS["keys/noise.key X25519<br/>core_pub / host_id"]
    SHARE["算力分享：一次性分享码 FAMILIAR-…<br/>库里只存 sha256 + share_url"]
  end
  LOCAL["本机进程（回环）<br/>或 无主人时直连的首台设备"] -- "POST /v1/auth/login（免登录）" --> TOK
  CLAIM -- "只走 Noise（安装脚本）" --> TOK
  PAIR -- "只走 Noise / 兑换一次" --> TOK
  DS -- "POST /v1/auth/device（凭据或 cookie）" --> TOK
  RFT["refresh_token"] -- "POST /v1/auth/refresh" --> TOK
  TOK -- "node_id" --> DEV
  TOK -- "持有即主人：整台 Familiar 的数据" --> DATA
  KEYS -. "core_pub / host_id 随令牌下发，端钉住" .-> DEV
  FRIEND["朋友的 Familiar"] -- "兑换算力链接，只借推理，不登录" --> SHARE
  SHARE -. "不进入" .-> DATA
  RELAY["官方（或自建）中继"] -. "接入码 /join：让这台 Familiar 能被找到<br/>只转 Noise 密文，不发令牌" .-> KEYS
```

## 2 概念速查：各自是什么、能做什么、不能做什么

| 概念 | 一句话 | 能做 | 不能做 | 证据 |
|---|---|---|---|---|
| **主人（owner）** | 这台 Familiar 唯一的使用者；只是一个随机 id | 手上有令牌就能用整台 Familiar | 没有名字、邮箱、注册、第二个主人 | `identity/auth.py:182-187` |
| **设备（device）** | 登录过的一台手机 / 电脑，`devices` 表一行（`node_id`、平台、名字、`removed_at`、批准记录…）。`node_id` 由端自己生成 | 列出、重命名、移除、被移除后重新加入 | 没有设备数量上限；不绑设备密钥；不分权限等级（§8） | `identity/auth.py:499-533`、`entry/nodes_rpc.py:229-232` |
| **令牌（token）** | `pat_` access 12 小时、`prt_` refresh 90 天；随机串，库里只存 sha256；refresh 用一次即换一对 | 带它连网关、调接口；被吊销 / 过期后立刻断 | 不能在设备间转移；不绑设备 | `identity/auth.py:477-489`、`:585-604`、`conf/config.py:299-300` |
| **设备凭据（`pds_`）** | 加入 / 登录成功时额外发的一张长期随机凭据（256 bit），端上存本地，Core 同时种 HttpOnly cookie `pam_device`（1 年） | 同一台设备丢了令牌也能自己换一对，不需要别的设备、也不需要输任何东西 | 只在登录 / 加入 / 凭据兑换时下发（`refresh` 不发新的）；每台设备只保留最近 5 张；登出 / 移除设备时一并作废 | `identity/auth.py:416-475`、`entry/auth_http.py:74-84`、[device-secret.md](device-secret.md) |
| **加入链接** | `familiar://join#…` 或 `<https_entry>#join=…`，内含一次性 `ppt_` 令牌 + 地址名册 + `core_pub` + `host_id`；**1 天（86400 秒）**、用一次 | 让一台新设备不用记住任何东西直接加入；手机扫码 / 桌面粘贴 / H5 直接打开都行 | 只有已登录设备或服务器终端能签发（助理不能）；同时最多 5 个；只走 Noise；HTTP 带 `pairing_token` 一律拒绝 | `identity/auth.py:116-119,297-365,392-405`、`entry/nodes_rpc.py:170-196`、`cli.py:696` |
| **`web_link` 通用链接** | `<名册里第一条 https:// 入口>#join=<b64u>`，载荷与 `familiar://join#…` 完全一致 | 手机扫码不装 App 也能用：H5 擦 hash → Noise 兑换 → `/v1/auth/device` 种 Cookie → 直进 | 名册里没有 https 入口（纯局域网 / 只有中继 / 纯回环本机核）时是空串，端上继续只出二维码 | `identity/auth.py:396-402`、`entry/nodes_rpc.py:189-196`、`web/src/lib/join.ts:44-56` |
| **`loopback_only`** | `devices.pairing.create` 的可选返回字段：名册里每一条都是回环时才出现 | 端上据此不画二维码、不给「复制链接」，改引导去打开通道 | 不写进链接、`pam pair` 没有这个字段 | `entry/nodes_rpc.py:196`、`web/src/pages/Devices.tsx:227-235` |
| **claim（安装脚本内部）** | `pam owner set-claim` 存的一次性随机密钥（≥16 字符，scrypt 哈希，默认 24 小时，错 5 次作废） | 服务器装完后手机经中继第一次连上（只走 Noise） | **不向用户暴露**：`/v1/health` 只给 `claim_pending`；HTTP 带 `claim` 一律 401 | `identity/auth.py:194-256`、`entry/auth_http.py:31-34`、`cli.py:678-690` |
| **算力链接（分享码）** | `https://familiar.yoliyoli.uk/s#FAMILIAR-XXXX-…`；码本体 = `FAMILIAR-` + 十六位 Crockford base32（80 bit），库里只存 `sha256` | 让**接收方的 Familiar** 向分享通道兑换一个推理会话，当模型来源用；默认一条只给一台设备、默认 30 天 | **不登录分享方的 Familiar**；接收方读不到分享方的聊天、记忆、文件；不是登录凭据，换不到令牌 | `compute_share/__init__.py:39-53,237-251`、`compute_share/store.py:48,204-240` |
| **中继接入码（`/join`）** | `J-xxxxxxxx`，30 分钟、用一次；由中继发，Core 带它 `POST /register` 登记 host_id + 公钥换中继令牌 | 让一台 Familiar 能经中继被手机找到 | 不验证任何人是主人；进去之后设备仍要加入链接或设备凭据（一次性 claim 只在安装脚本那一步用） | `relay/worker.js:20,294,321`、`core/scripts/install_core.sh` |
| **Core 间身份**（`pct_`，主备 / Mac 本地核对云端） | 用每台的密钥对签名换 24 小时令牌，绑定 Noise 公钥 | 同一个主人的几台 Core 互相调有限的 RPC | 不是设备登录；普通 login 拿不到 | `hybrid/identity.py` |
| **内部节点**（`vnc-viewer`、`drv-chat`；或 `internal:true`） | 云端浏览器接管页、联调脚本的登录：发令牌但**不进设备表**，且只接受本机发起的请求 | 调自己需要的接口 | 不能移除设备、不能生成加入码、不能改联网方式 | `identity/auth.py:115,535-560`、`entry/nodes_rpc.py:170-176` |

## 3 四条通道

令牌只有一种形态；差别只在「凭什么发给你」（`identity/auth.py:477-489` `_issue`：`pat_` + `prt_` + `roster` + `core_pub` + `host_id`，`with_secret` 时多一张 `pds_`）。

| # | 通道 | 谁用 | 凭什么 | 通道限制 | 备注 |
|---|---|---|---|---|---|
| ① | **本机回环免登录** `POST /v1/auth/login` | Core 所在机器上的进程 / 本机壳；或这台 Familiar 还没有主人时**直连**来的首台设备 | `[auth] auto_login` 开，且 `trust.auto_login_ok`：对端是回环、不经隧道 / 中继 / 本机反代、不是公网入口；或没有主人 + 非公网 + 非中继 | 局域网、tailnet、公网、中继来的新设备**不免**（`trust.py:208-216`） | 报文里出现 `claim` / `pairing_token`，或已移除的旧登录字段名（§9），直接拒绝，不落回任何别的分支（`entry/auth_http.py:29-36`） |
| ② | **加入链接（Noise）** | 手机扫码、桌面粘贴、H5 打开 `#join=` | hello 带 `pairing_token`，Core 比 sha256 后原子删除并签发 | **只走 Noise**；1 天一次性；同时最多 5 个未用；同一台设备 60 秒内重放按「上一对令牌作废 + 重发」处理 | 签发时下发 `device_secret`；被移除的设备用链接可以直接重新加入（`_check_removed(node_id, True)`） |
| ③ | **设备凭据** `POST /v1/auth/device` | 同一台设备丢了令牌、清了 localStorage | body 里的 `pds_…`，或浏览器自动带上的 HttpOnly cookie `pam_device`；Core 认凭据里记的 `node_id`，回包带 `node_id` 让端改回来 | 不认的凭据一律 401（回落加入链接）；不做连错限速（凭据是 256 bit 随机） | 成功时再种一次 cookie（一年、`HttpOnly`、`SameSite=Lax`、https 才带 `Secure`） |
| ④ | **刷新** `POST /v1/auth/refresh` | 所有已登录设备 | `refresh_token` + `node_id`（+ 可选 `bound`） | 一枚刷新令牌只能换一次（同一条 UPDATE 认领并作废） | 换出新的 `pat_` + `prt_`，**不再发新的 `device_secret`** |

**另一条只在服务器安装脚本内部用，不算用户通道**：一次性 claim（`pam owner set-claim` 写、`Auth.redeem_claim` 收）。服务器先装、手上没有任何已登录设备时，Noise hello 带 `claim`，Core 验 scrypt / 过期 / 错次数，用一次即删；HTTP 带 `claim` 一律 401，界面上也看不到它——用户看到的只是「在服务器上运行安装命令，结尾打印二维码和链接」。

**本机免登录的边界**（`trust.py:59-61,208-216`）：

- **本机回环覆盖 Core 所在机器上的任何进程**。这是「在这台电脑上安装并开始」「`pam setup`」「ssh 隧道进来的脚本」能用的前提；换句话说，**能在 Core 那台机器上发回环请求的人，等同主人**。【推断：`this_machine()` 只看对端地址与转发头，不看进程身份。】
- **无主人窗口**：首台设备登记之前，任何**直连**到 Core 监听地址的请求都算首台设备（`unowned()` = `devices` 表空，移除过的也算登记过，`auth.py:189-192`）。服务器版默认只听 `127.0.0.1`，Mac / Windows 本机核也听回环，所以多数形态下这个窗口只对本机开放；自己把 Core 监听到局域网地址又没登录过时，局域网上最先连来的设备会成为首台设备。【推断：`auto_login_ok` 第二支只排除公网入口与中继，不限网段。】
- `[auth] auto_login = false` 时，连本机回环也要走加入链接或设备凭据。

**失败码**（`entry/http_common.py:36-41`）：`unauthorized` 401、`device_removed` 403、`node_taken` 409、`wrong_core` 409（带这台 `host_id`）、`too_many` 429（带 `retry_after_s`）、`bad_request` 400。Noise 侧另有 `client_too_old`（4426）、`wrong_core`（4412）、`unauthorized`（4401）。

**被移除的设备**：`devices.remove` 吊销它全部令牌、删它的设备凭据、记 `removed_at`；之后 `/v1/auth/device` 与 `refresh` 回 403 `device_removed`，端上进「已移除」整屏，点「重新连接」后**只能**用一条新的加入链接回来（`rejoin:true` 只对 login / 加入链接生效，`auth.py:555-557`）。

**登出**：`auth.logout` 吊销这台设备的全部令牌 + 删它的设备凭据，设备留在名册可再登录；`auth.logout_others` 除这台外全部作废（名册不动）。两条都只要求「这台设备已登录」（`auth_session.py:44-52`）：本轮删掉的那批校验（§9）不复存在，也没有任何第二道校验。

## 4 令牌与设备凭据

| 东西 | 形态 | 有效期 | 存哪 | 用途 |
|---|---|---|---|---|
| access token | `pat_` + 43 字符随机 | 12 小时（`access_ttl_s = 43200`） | 端上内存 + 会话存储；Core 只存 sha256 | 连网关、调 RPC |
| refresh token | `prt_` + 43 字符随机 | 90 天（`refresh_ttl_s = 7776000`） | 端上持久存储；Core 只存 sha256 | 换新的一对；**用一次即作废** |
| 设备凭据 | `pds_` + `token_urlsafe(32)` | 长期（无到期时间）；每台设备留最近 5 张 | 端上 localStorage / IndexedDB + Core 的 HttpOnly cookie `pam_device` | 换一对新令牌（通道 ③） |

- **cookie 属性**：`max_age = 365*24*3600`、`httponly`、`samesite="Lax"`、`path="/"`、`secure` 跟本次请求协议（http 入口种 Secure 浏览器直接不收）（`entry/auth_http.py:78-84`）。
- **清缓存为什么能自愈**：脚本可写的存储（localStorage / IndexedDB）和 cookie 的清理规则不同，iOS 的 7 天清理只管脚本可写存储，cookie 通常还在；页面读不到 cookie 但浏览器会自动带上，`/v1/auth/device` 认 cookie 就换回一对令牌。用户**手动「清除站点数据」会把两样都清掉**，那时只能走加入链接（[device-secret.md](device-secret.md)）。
- **启动顺序**（`web/src/main.tsx:1-3,48-56`、`lib/client.ts:154-175`）：会话 → `/v1/auth/device`（本机凭据 / cookie）→ 本机免登录 → 要加入链接的整屏门（`components/ReconnectGate.tsx`）。
- **设备绑定（`bound`）**：login / refresh / `/v1/auth/device` / Noise hello 都可带那台 Familiar 的 `host_id`；不是这台就 409 `wrong_core`，**不签令牌**（`auth.py:491-497`）。没带、或不是十六位小写 base32 的老端不拦。
- **令牌不绑设备**：令牌只存 sha256，客户端 Noise 静态密钥每次连接现生成，Core 不认客户端公钥；客户端钉的是 **Core 的**公钥（`core_pub`）。**设备身份 = 持有令牌或持有设备凭据**。【推断：因此被盗的令牌在过期 / 吊销前可在别的机器上用，没有实测。】

## 5 加入链接（1 天、一次性、两种写法）

- **有效期统一 1 天**：`PAIRING_TTL_S = PAIRING_TTL_MAX_S = 86400`（`identity/auth.py:116-117`）。三个签发口同一个值：设置 › 设备 ›「添加手机或电脑」（`devices.pairing.create` 默认）、服务器终端 `pam pair`（`cli.py:696 PAIR_TTL_S = 86400`）、手机「发到电脑」（Android `InstallHint.kt:42 LINK_TTL_S = 86400`）。`ttl_s` 可给 60–86400 秒，越界 `bad_request` 且不落库、不占名额（`auth.py:297-302`）。
- **两种写法，同一份载荷**：`familiar://join#<b64u>`（原生深链）与 `<https_entry>#join=<b64u>`（`web_link`，H5 / 手机浏览器直接打开）。JSON = `{v:1, t:令牌, r:[{url,kind}], k:core_pub, h:host_id}`，web `lib/join.ts` 的正则两种都认，Windows 壳把 `familiar://join#…` 规范成 `familiar://join/#…` 也认。
- **`web_link` 的条件**：名册里存在 `https://` 入口（例如 `<relay_url>/h/<host_id>`）才有；没有就回空串，端上退回只出二维码（`auth.py:396-402`、`nodes_rpc.py:189-196`）。
- **给别的设备的链接不带回环地址**：`pairing_link_for_device` = `pairing_link(token, remote=True)`；名册里只回环时（纯本机核）保留回环、照签链接并另回 `loopback_only: true`（FIX-BUILD-META：`auth.py` 的 `pairing_roster`、`nodes_rpc.py` 的 `devices_pairing_create`）。只剩没连上的中继时仍回 `no_reachable_entry`。
- **一次性**：兑换在同一个写事务里完成「占用判定 → 删码 → 登记设备 → 签发令牌」；两条数据库连接也不能用同一个 `node_id` 并发加入（冲突 `node_taken` 且码不被消费）（`auth.py:317-365`）。
- **60 秒重放**：同一台设备（`node_id` + `platform` 都相同）60 秒内拿同一个码再来，算重放：不重复登记、不重复记事件，上一对令牌作废并重发一对（多半是 `hello_ok` 没到手机）；超过 60 秒或换了设备照旧被拒（`auth.py:367-390`、`PAIRING_REPLAY_S = 60`）。
- **H5 打开 `#join=` 的用户实际动作**（`web/src/main.tsx:101-146`、`lib/join.ts:35-42`）：地址栏 hash 当场被 `history.replaceState` 擦掉（令牌不留在地址栏、历史、后端日志）→ 走 Noise 兑换 → 拿 `device_secret` 并静默调一次 `POST /v1/auth/device` 种 Cookie → 直进聊天。失败（过期 / 用过 / 连不上）落到加入页让用户重贴一条。

## 6 算力分享：一次性、30 天 / 长期、`share_url`

- **默认一条只给一台设备**：`create_limits` 在没传人数时补 `max_members = 1`（`compute_share/__init__.py:41-53`、`DEFAULT_MEMBERS = 1`）。显式传 `max_members`（含 `null` = 不限）照传、不覆盖；`direct`（指定的人）的人数是名单人数，`seat` 席位默认 1。
- **默认 30 天到期**：没传 `expires_at` 就补 `now() + 30*86400`（`SHARE_TTL_S = 30 * 86400`）；**显式 `expires_at: null` = 长期有效**，不过期（`store.py:83-94`）。
- **`share_url`**：`share.create` 返回 `{...分享, code, share_url}`，`share_url = <PAM_SITE_URL>/s#<code>`，站点地址的唯一来源是 `familiar.env` 的 `PAM_SITE_URL`（配置表默认 `https://familiar.yoliyoli.uk`），取不到就不给链接（`compute_share/__init__.py:237-251`）。
- **只存 sha256**：分享码明文只在 `share.create` 返回这一次；库里存 `code_hash`；端上不再把链接明文缓存到 localStorage（`pages/ShareCompute.tsx:6-9`）。
- **一次性判定不靠座位**：`cap == 1` 时查「这份分享里除这台设备以外有没有人兑换过」——退出过、被移出的都算（`claimed_by_others`）。所以第 1 台设备退出 / 被踢之后，同一个链接给第 2 台设备会被拒：`429` +「这个分享是一次性的，已经有人兑换过了：一条链接只给一台设备。要让别的设备用，请重新生成一条链接」（`store.py:48,204-240`）。旧实现只比「现在坐着几个人」，座位空了就能复兑，这是本轮修掉的漏洞。
- **同一 `device_id` 幂等**：`join()` 返回 `(member_id, how)`，`how = same`（本来就在，带称呼就更新）/ `back`（退出过，回来重新占位）/ `new`（新建）。
- **撤销兑换（`undo_redeem`）**：中继等分享方回话超时、朋友那边已经报错时撤掉这次兑换——`new` 删掉那一行（且必须没用过），`back` 恢复成已退出。**一次性分享上这也等于「这次兑换没发生」**：删掉后链接才又给得出人，排队等回话超时不该把链接永久作废（`store.py:243-251`、`compute_share/__init__.py:226`）。
- **撤销 / 踢人 / 退出**：`share.revoke`（整体停）、`share.kick`（移出某人）、`share.delete`（删掉这条分享记录）、`store.leave`（朋友删掉来源，中继转告）。对接收方来说就是那条共享来源失效，额度用完 / 被踢 / 撤销 / 过期各有状态码（`compute_share/__init__.py:428-434`、`store.py:253-262`）。
- **兑换侧**：`models.share_redeem`（预览 / 兑换）、`models.share_add`（加进使用顺序）、`models.share_known`（这条链接是不是已经加过），都在 `model/model_sources.py:1765-1768`。
- **算力分享不是登录**：朋友的 Familiar 只把推理请求经分享通道转到你的 Familiar，由你的 Familiar 转给你的模型服务；对方读不到你的聊天、记忆、文件，也拿不到令牌。
- **中继的 `/join` 接入码**（不是用户登录）：Core 装完后 `POST <relay>/join` 拿 `J-…`（30 分钟、用一次，`relay/worker.js:20`）→ `POST /register?code=` 换中继令牌；登记后手机仍要靠加入链接 / claim / 设备凭据拿令牌。中继只转 Noise 密文、不验令牌。

## 7 联网方式与入口名册

- **两种联网方式**（`identity/access.py:15-30`）：`public`（局域网 + 公网入口，默认）/ `lan`（只局域网：公网入口进来的请求一律 403 `lan_only`，名册照样完整）。存 kv `network.mode`，RPC `network.get` / `network.set`。
- **名册始终完整**：`auth.roster()` 按 **局域网 / tailnet 监听地址（含 `lan_auto` 每 15 秒探测到的 RFC1918 私网地址）→ `public_url` → 国内入口 `cn_url`（带 `region: "cn"`）→ 公网入口 → 中继 `/h/<host_id>`** 排序（2026-12 二期调整：同一张 Wi-Fi 下手机先走 20ms 直连）；发给**别的机器**时不带这台 Familiar 自己的回环地址（`join_payload(remote=True)` 过滤后为空就返回空名册，不再回落塞 `127.0.0.1`）。公网明文入口（`http://公网IP:端口`）只给会这样处理的端（`NOISE_ENTRY_PLATFORMS`）。
- **Solo 本机核的局域网监听（`[gateway] lan_auto`，二期）**：`mac-solo` / `win-solo` 由部署配置写 `lan_auto = true`；`entry/lan_listener.py` 用默认路由出口 + `/proc/net/route`/ioctl 枚举，**只留 RFC1918**、排掉回环/公网/169.254/tailnet/虚拟网卡，`gateway.LanSites` 每 15 秒对新增地址开 `TCPSite`、消失的关掉，并 `bus.emit("network.updated", {lan})`。**绝不绑 `0.0.0.0/::`**（`check_host` 直接拒绝）。Solo 核的免登录**只认纯回环**：局域网 / tailnet 来的 `POST /v1/auth/login` 一律 401，必须持一次性加入链接走 Noise。
- **配对载荷治理（二期）**：`devices.pairing.create` 的 `web_link` 只取 `kind == "public"` 且 `https://` 的入口（**严格排除 relay**，否则浏览器扫到 `/h/<id>#join=` 会 404）；给别的设备时名册为空直接回 `no_reachable_entry`，不签发、不占名额；返回体新增 `reachability = {lan:[url], public:[url], relay:{url, connected, state, error}}`，电脑端据此显示「同 Wi-Fi 直连已就绪 / 远程跨网已就绪 / 准备中」，中继就绪后自动重生成二维码。
- **`open_base()`**：产物链接、托管网页、灵感分享统一在这里选地址；「只局域网」时跳过公网入口；只有中继 / 回环时回空串，由下游各自回退（`access.py:36-50`）。

## 8 谁能看谁的数据

| 谁 | 能看什么 | 不能看什么 | 证据 |
|---|---|---|---|
| **同一台 Familiar 上任何已登录设备** | 这台 Familiar 的全部数据（聊天、记忆、文件、目标…）；能生成加入链接、移除别的设备、导出数据 | 内部令牌（`vnc-viewer`、联调）不能下载导出包和备份、不能移除设备 / 生成加入码 / 改联网方式 | `entry/nodes_rpc.py:170-176`、`identity/auth.py:545-560`；**没有按设备划分的读取权限**【推断：RPC 分发里没找到按设备的读授权】 |
| **另一台 Familiar 的主人** | 默认什么都看不到；独立库、独立目录、独立身份 | 不能读、不能登录你的 Familiar | [one-core.md](one-core.md)、`core_lock.py` |
| **朋友（拿到你算力链接的人）** | 他的 Familiar 把**推理请求**经分享通道发给你，由你转给你的模型服务；**你的一侧技术上能看到他的提示词和回复**，通道只在内存里转发、不存 | 他看不到你的聊天、记忆、文件；他不登录你的 Familiar、拿不到令牌 | `compute_share/share_receive.py:1-8`、`site/public/privacy.html` |
| **你（对朋友的 Familiar）** | 同上，反过来 | 同上 | 同上 |
| **中继 / 分享通道的运营者** | 中继：host_id、认领时间、接入码（30 分钟）、连接元数据；分享通道：分享设置、分享码哈希、使用者设备编号与用量 | 看不到 Noise 密文；看不到令牌（中继不验令牌）；拿不到聊天记忆 | `relay/worker.js:1-2`、`site/public/privacy.html` |
| **我们（Familiar 开发者）** | 下载站（`familiar.yoliyoli.uk`）的 Cloudflare 访问日志；官方中继 / 分享通道上的上述元数据 | **没有账号系统，没有用户库，拿不到任何一台 Familiar 的登录凭据或数据** | `site/public/privacy.html` |

## 9 已移除的概念（历史说明：这些都不存在了，只留一行替代路径）

> 本节每一行都是**已移除**的旧机制，保留只为让旧文档 / 旧截图 / 老用户的说法能对上号；每行都写了现在的替代路径。除此之外全文不再出现它们。

| 已移除的旧机制 | 现状 | 替代路径 |
|---|---|---|
| 登录口令（`auth.passphrase.get/set`，`identity/passphrase.py` 整文件）—— **已移除** | 没有口令这个状态，「配没配口令」这个字段也没了（`/v1/health` 不再有 `owner_configured`，`entry/entry_parts.py:223-226`）；报文里带 `passphrase` 直接 400（`entry/auth_http.py:35-36`） | 新设备用 **1 天一次性加入链接**（扫码 / 粘贴 / H5 `#join=`）；同一台设备丢了令牌用 **`pds_` 设备凭据 / `pam_device` cookie**（§3-③） |
| 口令连错限速、全局失败阈值、`auth.guard.release` —— **已移除** | 身份内核没有可收紧的对象，`Throttle` 只剩一层通用按来源计数（`identity/auth_security.py:1-6`） | 加入码本身是 1 天一次性 + 同时最多 5 个；凭据是 256 bit 随机，猜不出来 |
| 恢复码（`auth.recovery.get/generate/ack`、`recovery_code`）—— **已移除** | 没有恢复码，也没有「忘掉凭据」这条独立通道 | 手机丢了令牌：同一台设备靠 cookie / `pds_` 自愈；换机或两样都被清掉：**已登录设备生成一条加入链接**；所有设备都没了：服务器终端 `pam pair` |
| 6 位跨设备确认（`login_request` / `login_poll` / `login_requests.list` / `login_requests.decide`）—— **已移除** | 新设备不再需要另一台设备点「允许」；`/v1/auth/login_request`、`/v1/auth/login_poll`、`/v1/auth/recover` 三条 HTTP 路由都已删（`entry/auth_http.py:87-91` 只剩 3 条） | 一律用加入链接（Noise）；已登录的设备在 设置 › 设备 ›「添加手机或电脑」里生成那条链接 |
| `POST /v1/auth/recover`（口令找回）—— **已移除** | 没有可找回的东西 | 同上：加入链接 / 设备凭据 / `pam pair` |
| `data_controls` 的 `verify: "passphrase"` 分支 —— **已移除** | `data.reset_info` 恒返回 `{"verify": "confirm"}`（`datalife/data_controls.py:1710`）；恢复 / 重置 / 导入前只剩「确认」这一条路（`data.confirm.request` / `decide`），Mac / Android 壳另弹系统验证 | `data.confirm.request` → 别的已登录设备允许，或按提示逐字输入确认语 |
| `login.requested` 推送事件与通知模板（`initiative/push.py`、`apns.py`）—— **已移除** | 新设备加入不再有「有新设备要使用 Familiar」这条推送 | 登录事件仍在 `auth.events.list` 里（`device_joined` / `logout` / `logout_others` / `device_removed`），安全通知走 `security.notice` |

## 10 现在没有的东西（以及最容易被误以为有的）

| 误以为有 | 实际 | 证据 |
|---|---|---|
| 注册、用户名、邮箱 / 手机号、账号服务 | **没有**。没有 `auth.register`，`core/src` 里没有用户 / 租户表 | `identity/auth.py` 全文；`store/db.py` 建表 |
| 邀请码 | **没有**。「中继接入码」「加入链接」「算力链接」是三种别的东西 | §2 |
| 登出 | **有**：`auth.logout`（这台设备全部令牌作废，设备留在名册可再登录，不记 `removed_at`） | `identity/auth_session.py:44-52` |
| 退出所有其他设备 | **有**：`auth.logout_others`（名册不动，只作废令牌） | `identity/auth_session.py:54-60` |
| 多用户 / 多主人 / profile | **没有** | `identity/auth.py:182-192` |
| 局域网免登录 / 自动重新登录 | **没有**。只有本机回环、无主人时的首台设备 | `identity/trust.py:208-216` |
| 官方云（每人一台官方托管的 Familiar） | **没有，且产品定义写明不做** | [identity-conflicts.md](identity-conflicts.md) |
| OAuth 登录框架 | **没有**。连接器密码放数据目录 `connectors.toml` | `connectors.py`、`credentials.py` |
| 设备数量上限 | **没有** | `rg "max_devices|device_limit|MAX_DEVICES" core/src` 无命中 |
| 「删除账号」 | **没有账号可删**。最接近：`data.reset`（清用户数据，保留登录、设备、授权、`relay.*`）、`machine.uninstall` | `datalife/data_controls.py` |

## 11 需要用户决策 / 已知对不上的地方

### 11.1 需要拍板

| # | 问题 | 选项 | 推荐 | 理由 |
|---|---|---|---|---|
| 1 | 加入链接 1 天是不是太长？ | A. 1 天（现状）；B. 回到 30 分钟；C. 端上可选 | **A** | 装完人常常不在跟前，30 分钟不够；一次性 + 同时最多 5 个 + 只走 Noise 已经把风险压住 |
| 2 | 还要不要「一台 Familiar 多个主人 / profile」？ | A. 不要，家人各自一台；B. 做 profile | **A** | 数据层没有租户列，做 B 等于重写数据层与调度；共用一台的需求可用算力链接覆盖「借算力」这一半 |
| 3 | 设备凭据 cookie 一年要不要缩短？ | A. 一年（现状）；B. 90 天；C. 跟着 refresh 90 天 | **A** | cookie 只在 https 入口、且 `HttpOnly`；缩短会让久不开的手机被迫重新扫码 |
| 4 | 算力链接默认 30 天要不要改成「长期有效」？ | A. 30 天（现状，可显式长期）；B. 默认长期 | **A** | 默认给期限、需要时显式长期，撤回的语义更清楚 |

### 11.2 代码 / 文档对不上的地方

2026-12 二期收口时逐条核过，**下表所列问题已全部修掉**（保留一行做历史记录）；现状以本文与代码为准：

| 位置 | 当时的问题 | 现在 |
|---|---|---|
| `proto/CONTRACT.md` | §9 那批已移除机制的路由 / RPC 仍在文档里，`devices.pairing.create` 写「默认 30 分钟」 | **已修**：路由表与 RPC 表删净，TTL 改 1 天，补 `reachability` / `no_reachable_entry` |
| `core/src/pam/identity/auth_security.py` | `NOTIFY_KINDS` / `ALWAYS_ON` 仍列着已删机制的事件 kind | **已修**：只留 `device_joined` / `logout_others`，死分支删除 |
| `core/src/pam/identity/auth.py` | 注释按已删机制举例子 | **已修**：改成「重新用一条加入链接」 |
| `web/src/pages/Devices.tsx` | 注释写「30 分钟」、步骤 2 文案写已不存在的选项 | **已修**：倒计时按 `fmtRemaining`，文案改成「点『扫码』/ 相册」 |
| `site/public/privacy.html` | 「join codes that expire after 30 minutes」 | **已修**：1 天 / 1 day |
| `docs/design/identity-conflicts.md`、`device-secret.md` | 基线早于口令删除 | **已修**：conflicts 顶部加历史横幅；device-secret 的签发时机改成「登录 / 加入 / 凭据换令牌」 |

## 12 复验命令（只读）

```bash
cd /Users/yoligehude/Documents/Familiar147-wt-beta6

# 1) 只有 3 条 HTTP 认证路由 + 4 条会话 RPC
rg -n 'add_post\("/v1/auth/' core/src/pam/entry/auth_http.py
rg -n 'Route\("(bulk\.ticket|auth\.)' core/src/pam/identity/auth_session.py

# 2) 1 天 TTL / 5 个上限 / 60 秒重放 / web_link
rg -n 'PAIRING_TTL_S|PAIRING_TTL_MAX_S|PAIRING_MAX|PAIRING_REPLAY_S' core/src/pam/identity/auth.py
rg -n 'web_link|loopback_only' core/src/pam/entry/nodes_rpc.py

# 3) 设备凭据与 cookie
rg -n 'DEVICE_COOKIE|DEVICE_COOKIE_MAX_AGE|with_device_cookie' core/src/pam/entry/auth_http.py
rg -n 'def (_mint_device_secret|redeem_device_secret|drop_device_secrets)' core/src/pam/identity/auth.py

# 4) 免登录边界 / health 字段
rg -n 'def auto_login_ok' -A 9 core/src/pam/identity/trust.py
rg -n 'owner_configured' core/src/pam        # 预期无命中
rg -n 'HEALTH_PUBLIC_KEYS' -A 4 core/src/pam/entry/entry_parts.py

# 5) 算力分享默认值与一次性判定
rg -n 'DEFAULT_MEMBERS|SHARE_TTL_S|create_limits|invite_url' core/src/pam/compute_share/__init__.py
rg -n 'claimed_by_others|ONE_SHOT_TAKEN|def undo_redeem' core/src/pam/compute_share/store.py

# 6) 已删概念不该再出现在实现里
rg -n 'pass(?:phrase)|recovery_(?:code)|login_(?:request|poll)|auth\.recover' core/src/pam --glob '!*.pyc'
```

## 13 没验证的

- 没在运行环境里做端到端实测（本文只读代码）：加入链接兑换、H5 `#join=` 擦 hash + 种 cookie、清缓存自愈、一次性分享防复兑，均以代码与已有单测为据（`core/tests/test_device_pairing.py`、`test_compute_share.py`、`web/test/joinLinkTtl.test.ts`、`web/test/deviceSecret.test.ts`）。
- 没对线上中继 / 官方 Familiar 发任何请求：官方 `/join` 的登记密钥（relay 的 `PLATFORM_TOKEN`）现值、官方分享通道对推理内容是否可见，均未核实。
- 没逐行读 Android / iOS / Mac / Windows 的登录代码；端上行为以 `web/src/lib/{client,join,deviceSecret}.ts`、`android/.../net/JoinLink.kt`、`macos/Sources/PamMac/Store.swift` 的关键行与已有文档为准。
