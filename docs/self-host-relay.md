# 自建中继、共享算力通道和站点

Familiar 在外面也能连回自己电脑 / 服务器，靠三样公开服务。官方版本默认用我们部署的；源码里这些地址都**不是写死的**，你可以全部换成自己部署的。

| 服务 | 干什么 | 代码 | 官方默认（内置，只作兜底） |
|---|---|---|---|
| Noise 中继 | 手机 / 电脑在外面连回本机服务；配对接入码（`/join` `/register` `/wait`） | `relay/worker.js`（Cloudflare Worker + Durable Object） | `https://relay.yoliyoli.uk` |
| 共享算力通道 | 朋友之间分享算力口令（可选功能，默认关闭；官方地址只作「推荐」展示，用户点采用才写入） | `relay/share/worker.js` | `https://share.yoliyoli.uk` |
| 公开站点 | 下载页、安装脚本（`/install`）、口令页 `/s`、托管说明页 | `site/`（Worker `familiar-site`） | `https://familiar.yoliyoli.uk` |

> 这三样互相独立：只自建中继、继续用官方站点和通道也行。数据不经过站点；中继只转发 Noise 加密后的密文（看不到内容）。

## 1. 地址放哪：一张配置表，一个文件，没有优先级

所有可以换的地址和口令都登记在 **[配置表 `docs/config-table.md`](config-table.md)**（机器可读的清单是 `core/src/pam/data/config_table.json`）：变量名、含义、默认值、谁读、在哪个文件里改。这里只讲怎么用，变量以那张表为准。

规则只有一条：**一个文件，写了就用，没写就用默认值。**

- 运行时：`<数据目录>/familiar.env`，`.env` 写法（一行一个 `KEY=值`，`#` 开头是注释）。本机服务、安装脚本、`npx @yoliyoli/familiar`、Mac / Windows 应用读的是同一个文件。数据目录：Mac / Windows 应用 `~/.pam-solo`，自己的服务器 `~/.pam-own`，Core 由 `PAM_HOME` 指定（默认 `~/.pam`）。
- 没有「环境变量 > 设置页 > config.toml > 默认」那种叠加：**进程环境变量不是地址的来源**，`config.toml` 里也不再放地址。设置页「自建连接地址」只是帮你改这个文件里的 `PAM_RELAY_URL` / `PAM_RELAY_JOIN_TOKEN`，保存后 Core 立刻按新地址重新登记并校验，不通会提示原因、**旧的连接保持不变**、文件也不会被写成坏值。
- 删掉文件里的某一行（或把它注释掉）= 回到默认值。写成空：多数变量当作没写；`PAM_SHARE_RELAY_URL` 写成空 = 明确不用共享算力通道。
- 打包注入就是「生成这个文件的默认内容」：官方发布时打包脚本从私有文件 `secrets/familiar.env`（不入库）取值，生成包里的默认 `familiar.env`；第一次启动数据目录里还没有时拷过去，之后只读数据目录里这份。自建者想让自己分发的包带上自己的地址，在自己的 `secrets/familiar.env`（或 `FAMILIAR_ENV_FILE` 指向的文件）里写变量再打包。
- 安装时的输入（`install_core.sh` / `npx @yoliyoli/familiar install` 的 `--relay` 参数和 `PAM_*` 环境变量）只是这一次安装的输入：装的时候写进 `familiar.env`，之后脚本和 Core 都只读文件。`--update` 不改配置。
- 旧版本把地址放在设置页（数据库里的 `relay.custom_*`、`share.relay_url`）和 `config.toml`（`[gateway] relay_suggest` / `relay_join_token`、`[compute_share] relay_url`、`[free_compute] relay_url`）里：升级后第一次启动会把没写进 `familiar.env` 的旧值迁一次进去，迁完清掉设置页那份、记下「已迁过」（`config.toml` 里的旧行不再被读，可以手动删），之后只认 `familiar.env`；你删掉某行不会被旧值再迁回来；旧值不合格的不迁。

### 1.1 各端怎么放

| 端 | 来源 | 想换成自己的 |
|---|---|---|
| Core / 服务器 | `<数据目录>/familiar.env`（`pam.familiar_env`） | 改文件；设置页「自建连接地址」（RPC `relay.custom.set`）写的是同一个文件 |
| 安装脚本 `install_core.sh` / `npx @yoliyoli/familiar` | 安装时的输入写进 `familiar.env`；之后读文件 | `--relay <url>` 或同名 `PAM_*` 环境变量（这一次安装的输入） |
| Mac 应用 | `~/.pam-solo/familiar.env`，没有就读 .app 里的默认文件 `Contents/Resources/Core/core/familiar.env` | 改文件；自己打包：`macos/scripts/build_app.sh` 读 `secrets/familiar.env` |
| Windows 应用 | 同上（`%USERPROFILE%\.pam-solo\familiar.env`；包里的默认文件 `resources/Core/core/familiar.env`） | 改文件；自己打包：`windows/scripts/build_win.mjs` |
| Android | 构建时写进 `BuildConfig`（手机上没法改文件，运行时没有这一层） | 改 `secrets/familiar.env` 再打包（`cn` / `global` 两个渠道一样；App Links 主机随站点一起换） |
| 网页版 | 构建时写进页面（Vite `define`）；设置页「自建连接地址」改的是 Core 的 `familiar.env`，网页自己不另存一份 | 改 `secrets/familiar.env` 再 `npm run build:zh` |
| 站点 `site/` | 构建时（`site/render_site.py`、`site/agent-prompt/gen.py` 读构建配置文件的 `PAM_SITE_URL`） | 改 `secrets/familiar.env` 再渲染 / 发布 |

构建配置文件的找法（`lib/build_env.sh` / `build_env.mjs` / `android/app/build.gradle.kts` / `pam.conf.config_table.build_env_file` 同一条规则）：`FAMILIAR_ENV_FILE` 指向的文件 > `<仓库>/ops/secrets/familiar.env` > 主工作区那份（worktree 里没有时回退）；都没有就全用配置表默认值。写了不合格的值（不是 https 地址、口令含怪字符、变量不在表里）构建直接失败，不悄悄改用默认。

## 2. 部署 Noise 中继

前置：Cloudflare 账号（Workers 免费档可用，Durable Object 用 SQLite 后端）、一个托管在这个账号下的域名、Node 18+（`npx wrangler@4`）、`openssl`。

```bash
# 1) 登录（或设 CLOUDFLARE_ACCOUNT_ID + CLOUDFLARE_API_TOKEN）
npx wrangler@4 login

# 2) 域名写进组配置（secrets/ha_group.env 不入库），或命令行直接给
export HA_RELAY_URL=https://relay.example.com      # 必须 https；不要用 *.workers.dev（国内基本不通）

# 3) /join 的登记口令写进构建配置文件（不入库）：secrets/familiar.env 里一行 PAM_RELAY_JOIN_TOKEN=<你自己取的口令>
#    脚本发代码之前会把它设成中继的 PLATFORM_TOKEN 密钥；没写这一行 = 不设，/join 回 503

# 4) 先打包检查，再发布（脚本把 URL 的主机名当 --domain 挂上）
bash deploy_relay.sh --dry-run
bash deploy_relay.sh

# 5) 设签发 host 令牌的密钥（脚本不替你设；密钥只存在 Cloudflare，不入库）
cd relay
openssl rand -hex 32 | npx wrangler@4 secret put RELAY_SECRET      # 保管好
```

`relay/wrangler.jsonc` 里不写账号和域名，也不写密钥。

| 名称 | 类型 | 说明 |
|---|---|---|
| `RELAY_SECRET` | secret | HMAC 密钥：`/register` 返回给 Core 的令牌 = HMAC-SHA256(RELAY_SECRET, host_id)。换掉它，所有已登记的本机服务要重新登记 |
| `PLATFORM_TOKEN` | secret | `/join` 的登记口令（请求头 `X-Platform-Token`）。**没设置时 `/join` 一律 503**（开源默认安全，见第 4 节），没有内置回落值 |
| `RESERVED_HOSTS` | var，可选 | 逗号分隔的 host_id，预占（别人不能登记） |
| `JOIN_TTL` / `JOIN_TEST_HOOKS` | var，仅测试 | 接入码有效期秒数、手动触发清理的测试钩子，线上别设 |

### Durable Object 迁移注意

- 迁移 tag `v1`（`new_sqlite_classes: ["Room"]`）已在 `wrangler.jsonc` 里；**全新账号直接发布即可**。
- 已有部署（比如官方）再发布时 tag 不变，不会清数据；改类名或删类要新增一个迁移 tag，并想清楚会清掉哪些在线状态。
- 把已有中继换到新域名：先 `bash deploy_relay.sh` 挂新域名，再让客户端 / 本机服务指向新域名，旧域名确认没人用再在 Cloudflare 面板里摘掉；已登记的本机服务在中继换账号（`RELAY_SECRET` 变了）时需要重新登记（设置页点一下保存地址，或重启 Core）。

### 备用域名（可选）

国内某些网络到某个 Cloudflare 域名的链路会丢包或很慢，换一个域名（或另一个 zone）往往就通。做法：给**同一个 Worker** 再挂一个自定义域名（Cloudflare 面板里加 Custom Domain，或再跑一次 `deploy_relay.sh` 指向新域名），然后在 `familiar.env` 里写 `PAM_RELAY_BACKUP_URLS=https://备用域名1,https://备用域名2`（配置表见 `docs/config-table.md`）。

- Core 仍然只用主地址连出（`/host`）：同一个 host_id 的第二条 `/host` 会把第一条以 1012 顶掉，所以备用域名**只加进名册**，让手机多一条入口；它们进的是同一个 Durable Object，状态不分叉。
- 不合格或重复的地址会被跳过，不影响主地址；留空 = 没有备用。
- 备用域名不换 `RELAY_SECRET`、不重新登记。

### 协议兼容

- 地址只是 HTTPS 根；`/h/<host_id>/v1/noise`（客户端 WebSocket）、`/host/<host_id>?token=…`（Core 主动连接）、`/join` `/register` `/wait` 的路径与载荷不变，官方客户端可以直接连任何实现了这些端点的中继（接口约定见 `proto/CONTRACT.md`）。
- `/register` 返回的 `relay_url` 就是你**请求的那个主机名**（不再是写死的官方地址），所以自建中继登记出来的连接地址天然指向它自己。
- 官方客户端对中继一视同仁：不做「必须是官方域名」的校验。

### 验证

```bash
# 本机验：wrangler dev 起中继 + 临时 Core 经中继做 Noise 握手、发 RPC
bash relay/e2e_local.sh
# 配对端点（含 PLATFORM_TOKEN 的各种设置情形）
bash relay/e2e_pairing.sh
# 验你已发布的线上中继
RELAY=https://relay.example.com RELAY_SECRET=<你的密钥> bash relay/e2e_local.sh
# 手工探一下
curl -s https://relay.example.com/                                           # → familiar relay
curl -s -X POST https://relay.example.com/join -H "X-Platform-Token: <你的登记口令>"   # → {"code":"J-xxxxxxxx","expires_in":1800}
curl -s -o /dev/null -w '%{http_code}\n' -X POST https://relay.example.com/join               # → 403（没设口令时是 503）
```

## 3. 部署共享算力通道（可选）

```bash
export HA_SHARE_RELAY_URL=https://share.example.com
bash deploy_share_relay.sh --dry-run && bash deploy_share_relay.sh
RELAY=https://share.example.com bash relay/share/e2e_local.sh        # 验收
```

同样不写账号 / 域名；Durable Object 迁移 tag 到 `v2`，全新账号一次发布。客户端指向它：`familiar.env` 里写 `PAM_SHARE_RELAY_URL=https://share.example.com`（设置 › 模型 › 共享算力里「采用」写的也是它；Windows 应用装本机服务前验朋友口令也读它）。默认通道只作「推荐」展示：用户没写这一行时，兑换朋友口令走默认通道，但不会替用户采用它去分享。

## 4. 开源安全默认：`/join` 的登记口令

背景：`/join` 过去把一个写在代码里的固定常量（`familiar-join-v1`）当口令，开源后任何人都知道它，自建中继如果也用这个常量就等于没有鉴权。但老版本客户端一直带着它，所以它现在是登记在案的**兼容口令**，规则如下：

1. 兼容口令 `familiar-join-v1` 是配置表里 `PAM_RELAY_JOIN_TOKEN` 的默认值（`public_default`）：各端（Core、安装脚本、Mac、Android、网页、Windows 包）在没有 `familiar.env`、没写、写成空时都发它，所以新客户端对旧中继、新中继都能 `/join`；打包缺构建配置文件不会得到空口令。守卫测试 `core/tests/test_endpoint_guard.py` 的 `COMPAT_TOKEN_FILES` 列出允许出现它的源码，别处新写会失败。
2. 中继的规则：配了 `PLATFORM_TOKEN` 就认它；`ALLOW_DEFAULT_JOIN_TOKEN=1`（`wrangler --var`）时**另外**一直认兼容口令（`PLATFORM_TOKEN` 设没设都一样），所以官方中继不会变 503，旧客户端永远能接入；没配 `PLATFORM_TOKEN` 且没开这个开关（自建默认）：`/join` 回 **503 `relay not configured: set PLATFORM_TOKEN`**；开关只认 `1`。
3. 自建中继想真正鉴权：设自己的 `PLATFORM_TOKEN`，发布时 `ALLOW_DEFAULT_JOIN_TOKEN=0 bash deploy_relay.sh`（不放行兼容口令），并在自己的 `familiar.env` / 构建配置文件里写同一个值。
4. `deploy_relay.sh`：**不覆盖线上已有的 `PLATFORM_TOKEN`**；只有线上没有这个密钥、且显式给了 `--set-platform-token` 时才用构建配置文件的 `PAM_RELAY_JOIN_TOKEN` 写；发布默认带 `--var ALLOW_DEFAULT_JOIN_TOKEN:1`。

> 取舍：登记口令会被打进你自己分发的客户端 / 安装包（构建注入），所以它防的是「路人直接刷你的中继」，不是防拿到你客户端的人（口令能从包里取出来）；真需要强隔离就别公开你的客户端，或者在中继前面加一层访问控制。

### 官方发布顺序（本文只描述，不动线上）

1. **确认线上现状**：`npx wrangler@4 secret list --name familiar-relay` 看有没有 `PLATFORM_TOKEN`（只看名字，不看值）。已有就保持不动，脚本不会覆盖。
2. **发中继**：`bash deploy_relay.sh --dry-run` 看计划，再 `bash deploy_relay.sh`（默认带 `ALLOW_DEFAULT_JOIN_TOKEN:1`；域名由 `HA_RELAY_URL` 给，同一个主机名是幂等的）。老客户端、新客户端带的兼容口令都放行。
3. **验证中继**：兼容口令 `/join` → 200；错口令 → 403；`bash relay/e2e_pairing.sh`（本地 wrangler dev 的口令矩阵，含旧客户端 `/join → /register → /wait`）。
4. **发新版客户端和安装包**：`release_ota.sh`；Android / Mac / Windows / 网页都从配置表默认值或同一个构建配置文件取口令，没有文件也不会是空口令。
5. **公开版**：`publish_public.sh --apply`（站点地址、安装包前缀读同一个文件）。
6. 日后想换掉官方口令：用 `wrangler secret put PLATFORM_TOKEN` 设新值（中继同时认兼容口令，老客户端不会被挡），再发带新值的客户端；想彻底停用兼容口令，用 `ALLOW_DEFAULT_JOIN_TOKEN=0` 重新发布（老客户端会在 `/join` 上 403，先确认老版本基本退场）。

## 5. 站点（下载页 / 安装脚本）

```bash
# secrets/familiar.env（或 FAMILIAR_ENV_FILE 指向的文件）里写 PAM_SITE_URL=https://familiar.example.com，然后：
python3 site/render_site.py --out /tmp/familiar-site   # 把官方地址换成你的
```

- `site/wrangler.jsonc` 里的路由和账号是官方的，自建请改成自己的（`routes` 的 `pattern` 与 `account_id`）；`site/worker.js` 本身不含域名。
- 站点 Worker 接管整个主机名：下载页、`/s`、`/hosting` 是静态页；`/install`、`/v1/*`、网页版入口等 Core 的路径转回同一主机名背后的源站（你的 Core，需要这个主机名在 Cloudflare 里有指向源站的代理记录），清单见 `site/worker.js` 顶部。只想发下载页、不提供网页版 / 安装脚本也行：那些路径会 404。
- 备用下载站（`sslip.io` 那条）是官方备用线路，渲染时不替换；它是配置表里 `PAM_UPDATE_SITES` / `PAM_DIST_URL` 默认值的第二项，自建者想去掉就在 `familiar.env` 里把这两个变量写成只有自己的地址。
- 安装包清单 `_site/dl.json` 由 `publish_public.sh` 生成，安装包公网前缀是配置表变量 `PAM_PUBLIC_BASE`（默认 `<PAM_SITE_URL>/v1/app`）。
- 给 AI 助手的安装文案：`python3 site/agent-prompt/gen.py` 按构建配置文件里的站点重新生成（`--check` 恒以官方默认为准）。

## 6. 防回潮

- `core/tests/test_config_table.py`：配置表自洽、`docs/config-table.md` 是最新的、全仓的 `PAM_*` / `HA_*` / `FAMILIAR_*` 名字要么在表里要么在附录里（新增变量必须先归类）、表里声明的「谁读」真有读取、Node / Python 两份默认 `familiar.env` 生成结果逐字相同。
- `core/tests/test_endpoint_guard.py`：扫全仓，出现官方域名的文件必须在白名单里（每条写明理由：内置默认 / 生成物 / 标识符 / 测试样例……）；各端内置默认等于配置表；没有「另一层」（网页 localStorage、Android 运行时设置、Mac 环境变量 / UserDefaults / Info.plist、Windows 旧环境变量名）；仓库里没有历史固定登记口令。
- `core/tests/test_relay_url_sources.py`：安装脚本只认 `familiar.env`、命令行输入只是这一次安装的输入、站点渲染 / 文案生成读构建配置文件。
