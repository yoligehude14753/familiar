# 共享算力中继改名：DO 数据搬迁与切换顺序

> 对象：`relay/share/`（Worker `familiar-share`，Durable Objects `ShareHost` / `ShareCodes`）
> 旧脚本名：见 `relay/share/wrangler.legacy.jsonc` 的 `name`（从 git 历史 `e1f2c241` 之前取值）
> 工具：`relay/share/migrate_do.mjs`；自测：`node --test relay/share/migrate_do.test.mjs`
> 本文写的是**可执行顺序**（谁、看什么、怎么回退），不是原则。

---

## 0. 为什么改名要单独做一次搬迁

Durable Object 的存储按**脚本名**隔离 —— 不按账号、不按类名、不按 `idFromName` 的入参。
同一个 `env.HOSTS.idFromName('<share_host_id>')` 在旧脚本和新脚本里指向两份互不相通的存储。于是：

- 改 `wrangler.jsonc` 的 `name` 之后，新脚本是**空库**：`ShareHost` 里的分享方记录、兑换记录、token 哈希、
  用量，以及 `ShareCodes` 里的 `code_hash → owner` 索引和防爆破计数，一条都读不到；
- 旧票据并不是「失效」，而是**还在旧脚本的存储里、却没有任何代码再去读它**（`do_state_orphaned`）；
- 只要旧脚本被删，这些数据就永久孤悬（`must_keep_old_script`）：`npx wrangler@4 delete` 会把 DO 存储一起删掉，
  没有第二次机会。

所以改名的正确形态不是「改一个字段 + 发布」，而是：**旧脚本在线 → 数据搬到新脚本 → 验完 → 灰度切流量 →
观察期 → 才下线旧脚本**。旧脚本不是可有可无的备份，它是这批数据的唯一副本所在。

另有一条与本文顺序相关但**不由本文解决**的性质：契约的严格改名没有零停机顺序
（`strict_switch_rejects`：两端版本不同 ⇒ 必有请求被拒）。本次搬迁**不改契约、不改 `worker.js` 的存储键形态**，
所以它不引入新的拒绝窗口；真正会短暂拒绝的窗口来自客户端版本与脚本版本不一致，由第 ⑥ 步的灰度控制，
回退手段是组配置（见 ⑥），不是回滚数据。

> 明确排除一条曾被推翻的结论：**队列不参与搬迁**。`worker.js` 的 `queues`（并发满时按票据先来后到）与
> `jobs`（进行中的请求）只在 DO 内存里，不落盘，DO 回收即消失；存储里没有按任何「头名」做键的数据。
> 任何按「队列键」设计的搬迁步骤都是错的。

---

## 1. 搬迁哪些数据、按什么顺序

对象与键（`worker.js` 里的 storage 使用点）：

| 对象 | 对象名 | 存储键 | 内容 |
|---|---|---|---|
| `ShareHost` | 每个分享方一个，名 = `share_host_id`（16 位 base32） | `me` | 分享方 id |
| | | `host` | `{max_shared_concurrency}` |
| | | `host_ts` | 上次连接签名的 ts（防重放抢连接） |
| | | `offline_at` | 断线时刻（判在线用） |
| | | `s:<share_id>` | 分享镜像（含 `limits.expires_at`、`revoked`） |
| | | `r:<share_id>:<device_id>` | 成员记录（`token`、`kicked`、`usage`） |
| | | `t:<sha256(token)>` | token → `{share_id, device_id}` |
| `ShareCodes` | 全局一个，名 = `global` | `c:<code_hash>` | `{owner, share_id}` —— **也是分享方清单的唯一来源** |
| | | `f:ip:<ip>` / `f:dev:<device_id>` | 兑换失败计数（防爆破） |

**顺序：分享方对象先搬，`ShareCodes/global` 最后搬。** 原因是 `c:` 条目里 `owner` 就是 `ShareHost` 的对象名：
如果先搬索引，口令能查到 owner、owner 那份存储却还是空的，兑换当场变成 `invalid_token`（401）而不是「查不到」。
`migrate_do.mjs` 的 `planObjects()` 把索引固定排在最后，工具侧不靠人工记顺序。

**分享方清单不另建登记表。** 旧侧 `ShareCodes/global` 的 `c:*` 条目就是权威清单（每个分享方至少有一条有效口令
才会出现在这里）；`migrate_do.mjs` 从这份 dump 的 `value.owner` 去重得到对象名。没有第二份清单要维护，
也就没有「清单和实际数据对不上」这种失效模式。

**明确不在搬迁范围内**（都在 DO 内存，回收即清零，不落盘）：`jobs`、`asks`、`queues`、`nonces`、
`_usageCache`；以及分享方的 WebSocket 长连接（切流量时由分享方 Core 自己按 1→30 s 退避重连，见 `DEPLOY.md`
「国内连通」）。

---

## 2. 迁移桥：随 `worker.js` 发布，设 `MIGRATE_TOKEN` 才启用

Cloudflare 官方 API **不提供** DO 存储的读写：`/accounts/<acc>/workers/scripts/<script>/` 下只有内容、设置、
部署、定时、tail。读写 DO 存储只能由脚本自己内部做，所以约定了一套最小端点（路由形状照抄官方 account/script
前缀）。**这套端点已经实现在 `relay/share/worker.js` 里**（文件内「迁移桥」一节 + DO 侧的 `migrateDo`），
随 `worker.js` 一起发布，不需要额外的部署物；**设置 Worker 变量 `MIGRATE_TOKEN` 才启用，没设时四个端点全 404**
（与「这个地址不存在」不可区分 —— 所以 404 先怀疑 secret 没设）。端点契约的客户端实现在
`relay/share/migrate_do.mjs` 头注释，可执行规格是 `relay/share/migrate_do.test.mjs` 里的 stub。

（旧脚本、新脚本各一份桥；下表的 `<base>` 在导出侧是 `--api-base-from`、在导入/对账侧是 `--api-base-to`）

| 方法 | 路径（相对 `<base>/accounts/<acc>/workers/scripts/<script>`） | 返回 |
|---|---|---|
| GET | `/do/<class>` | `{ok, objects:[{name}]}` |
| GET | `/do/<class>/<name>/keys?limit&cursor` | `{ok, count, keys:[...], next}` |
| GET | `/do/<class>/<name>/dump?limit&cursor` | `{ok, count, entries:[{key,value}], next}` |
| POST | `/do/<class>/<name>/restore` | 体 `{entries:[{key,value}], only_missing:true}` → `{ok, written, skipped}` |

约定义务：

- **只读 + 只补缺**：`restore` 必须按 `only_missing: true` 的语义只写不存在的 key，绝不覆盖；不提供删除端点。
- **独立授权**：桥用 `MIGRATE_TOKEN`（Worker 变量）比 `authorization: Bearer`，与业务路由无关；业务路由的行为、
  签名校验、限速一律不变。
- **页大小上限**：单次 `limit` 最多 1000，`next` 为 null 表示没有下一页（`ShareCodes` 的 `f:` 计数可达 5 万条，
  必须分页，不能一次吐完）。
- **必须挂在被搬的脚本自己身上**：旧脚本一份（导出用）、新脚本一份（导入与对账用）。旧脚本那份要在第 ① 步发布，
  因为改名之后就没有「旧脚本的代码」可以改了。
- **`script` 段不参与路由**：桥只服务它所在脚本自己的存储（脚本名之间由 CF 路由隔离，而 worker 运行时拿不到自己的
  脚本名 —— 只有 `idFromName` 之后的 DO 存储，没有「我这叫谁」的变量）。所以**两侧必须各给一个 base**：
  `--api-base-from <旧脚本的桥>`（导出）、`--api-base-to <新脚本的桥>`（导入与对账）。
  只给一个 `--api-base` 时两侧共用它，`--to` 的写会落进旧库、③ 的「新列全 0」假性成立 ——
  这种用法在 `--apply` / `--verify` 下会被拒跑（要本机 stub 演练时显式加 `--allow-same-base`）。
- **`count` 与 `total`**：`count` 是本页条数，`total` 是对象总条数（只在第一页算，超过 5 万条给 `null`）。
  客户端只读 `keys` / `entries` / `next`，这两个是给人看的。
- **批量上限与分批**：请求体 ≤ 1 MiB、单次 `restore` ≤ 5000 条，超限回 413 `too_large`（**一条都不写**）。
  `migrate_do.mjs` 按 **1000 条 / 512 KiB 一批**发（`BATCH_ITEMS` / `BATCH_BYTES`），逐批累计 `written` / `skipped`；
  某批失败即停、打印「第 i/K 批失败（已成功 n 批）」，重跑时已写进去的批次靠 `only_missing` 跳过。
- **限速**：每个来源每分钟 240 次桥调用，超了回 429 + `retry-after`；工具按 `retry-after` 重试（最多 3 次），
  输出末行会写「429 重试 n 次」——大批量搬迁出现这个数是正常的，不是故障。
- **类名 / 对象名白名单**：只有 `ShareCodes`（对象名只能是 `global`）与 `ShareHost`（对象名必须是 16 位 base32）；别的
  一律 404。工具侧的类名从两份 wrangler 配置的绑定里读，对象名从旧侧索引派生，不会拼错。
- **审计**：每次桥调用一行 `console.log`（`migrate-bridge <METHOD> <Class>/<name>/[op] ip=… status=… count=… written=… skipped=…`），
  鉴权失败一行 `migrate-bridge deny …`；两者都不含 token、不含 key、不含 value。另有每来源每分钟 240 次的简单计数。

> 设 token（部署步骤的一条，两个脚本各设一次，值用同一个随机串；`openssl rand -hex 24` 生成）：
> `cd relay/share && npx wrangler@4 secret put MIGRATE_TOKEN`（新脚本）、
> `npx wrangler@4 secret put MIGRATE_TOKEN --config wrangler.legacy.jsonc`（旧脚本，① 那一步）。
> `ops/deploy_share_relay.sh` 只带 `--var PEEK_ORIGINS`，不带这个变量。客户端的 `CLOUDFLARE_API_TOKEN` 必须与它相等。
> 自测：`node --test relay/share/bridge.test.mjs`（假 DO，覆盖 404 / 401 / 类名白名单 / 分页 / 只补缺 / 无删除语义 / 日志不泄密）。
> **这个 token 是临时的，不是常驻功能**：它一设，对应脚本上就多出一个能读全部 DO 存储的运维面。
> 收尾必须 `secret delete` 掉、并确认四个端点回 404（⑧ 第 2/6 条，判据在 §5），
> 「先留着以后排查方便」等于把生产库的读写口一直开着。

---

## 3. 八步顺序

每一步三个字段：**谁**（角色）、**看什么**（判据/指标，写具体数字或命令）、**失败怎么回退**。
任何一步判据不成立就停，不许带着「大概没问题」进下一步。

### ① 旧脚本保持在线（并让它带上迁移桥）

- **谁**：中继发布者。
- **做什么**：**按旧名字**发一次带桥的代码（这一步必须用 `wrangler.legacy.jsonc`，因为 `ops/deploy_share_relay.sh`
  读的是 `wrangler.jsonc`，那个会发到新名字上，还会抢域名）：

  ```bash
  cd relay/share
  npx wrangler@4 deploy --config wrangler.legacy.jsonc --dry-run             # 看打包出来的名字是旧脚本名
  npx wrangler@4 deploy --config wrangler.legacy.jsonc                       # 真正发到旧脚本上
  npx wrangler@4 secret put MIGRATE_TOKEN --config wrangler.legacy.jsonc     # 打开旧脚本的迁移桥（不设＝四个端点全 404）
  ```

  这次发布的内容**只**多出桥的四个运维端点，`worker.js` 的业务路由、签名、限速、存储键形态都不变。
  `MIGRATE_TOKEN` 用一串随机值（`openssl rand -hex 24`），**两个脚本设成同一个**：工具只用一个
  `CLOUDFLARE_API_TOKEN` 打两侧。
- **看什么**：旧脚本 `/share/health` 回 `{ok:true,service:"familiar-share"}`；桥按下面的方式各试一次
  （要回 401 或 `{ok:true,...}`，回 404 说明桥没挂上）：

  ```bash
  curl -s -o /dev/null -w '%{http_code}\n' "<桥地址>/accounts/<acc>/workers/scripts/<旧脚本名>/do/ShareHost"          # 期望 401
  curl -s -H "authorization: Bearer $CLOUDFLARE_API_TOKEN" \
       "<桥地址>/accounts/<acc>/workers/scripts/<旧脚本名>/do/ShareHost"                                              # 期望 {"ok":true,"objects":[...]}
  ```

  CF Analytics 里旧脚本 requests 与发布前同一量级（发布瞬间分享方 WS 全断重连，1–8 s 内恢复）。
- **失败回退**：`npx wrangler@4 rollback --name <旧脚本名>` 回到上一版（`git revert` 后重发也行）。
  这次发布不改存储键、不动数据，回滚无损；旧脚本全程是线上主脚本。

### ② 部署新脚本（不接流量）

- **谁**：中继发布者。
- **做什么**：`cd relay/share && npx wrangler@4 deploy --dry-run` 看产物 → `npx wrangler@4 deploy` 正式发布，
  **不加 `--domain`**，也**不用** `ops/deploy_share_relay.sh`（它按组配置挂域名，一发就把 `share.yoliyoli.uk`
  抢到新脚本上，等于跳过 ③④⑤ 直接切流量）。
  发完立刻打开新脚本的桥（`--domain` 挂上之前先设好，自测才有得打）：
  `npx wrangler@4 secret put MIGRATE_TOKEN`。
  注意这一次发布发的是与 ① **完全同一份** `worker.js`：旧脚本和新脚本跑同版本代码，是 ⑥ 里不存在版本偏斜、
  因而不会触发契约「严格改名拒绝」的前提。
- **看什么**：`npx wrangler@4 deployments list --name familiar-share` 有新版本；新脚本 `workers.dev` 关着，
  所以自测 `/share/health` 只能从 CF 面板看，或用一次 `--domain <另一台主机名>` 发一版自测（返回 `v:1`）后把那个域名解绑；**组配置 `HA_SHARE_RELAY_URL` 一个字都不改**。
- **失败回退**：新脚本没接流量，回退 = 删掉这个版本或不管它；旧脚本照旧服务。

### ③ `migrate_do.mjs --dry-run` 核对

- **谁**：值班（执行搬迁的人）。
- **做什么**：
  ```bash
  export CLOUDFLARE_ACCOUNT_ID=<账号，见 CF 面板>
  # CLOUDFLARE_API_TOKEN 由环境注入（= 两个脚本上 MIGRATE_TOKEN 的值）；本工具不读 ops/secrets，也不打印 token
  export BRIDGE_OLD=https://<旧脚本可达地址>      # 旧脚本那份桥（导出）
  export BRIDGE_NEW=https://<新脚本可达地址>      # 新脚本那份桥（导入与对账）
  node relay/share/migrate_do.mjs --api-base-from "$BRIDGE_OLD" --api-base-to "$BRIDGE_NEW"
  ```
- **看什么**（逐项核对，缺一项就停）：
  0. 第 2 行是 `迁移桥：旧 <BRIDGE_OLD>（脚本 <旧脚本名>）→ 新 <BRIDGE_NEW>（脚本 <新脚本名>）` ——
     **两个地址必须是不同的两份部署**。写成同一个地址时干跑会多一行 `⚠ 两侧打同一个 base` 警告，
     而且 `--apply` / `--verify` 会直接拒跑（拒跑比假绿好）；
  1. 头部「共享方 N 个」与业务侧认知一致（分享方数 = `c:*` 里出现过的 owner 数）；
  2. 每个 `ShareHost/<id>` 的「旧」条数 ≥ 2（至少 `me` + 一条 `s:`）；出现 1 条的要单独看是不是坏记录；
  3. `ShareCodes/global` 的「旧」条数 > 0，且排在表格最后一行；
  4. 「新」列全 0（新脚本刚发布，还没接过流量）；「待写」合计 = 旧侧总数；
  5. 输出末行 `写 0 次` —— 干跑发过写请求就是错的。
- **失败回退**：干跑不写任何东西，没有回退动作；先修桥/账号/脚本名再重跑。

### ④ `--apply`

- **谁**：值班。
- **做什么**：
  ```bash
  node relay/share/migrate_do.mjs --api-base-from "$BRIDGE_OLD" --api-base-to "$BRIDGE_NEW" --apply \
       --journal /tmp/share-migrate/journal.jsonl --export-dir /tmp/share-migrate/dump
  ```
- **看什么**：每行 `写 N 条 → K 批，written=N skipped=0`，其中 `K = ceil(N / 1000)`（单批还有 512 KiB 预算，
  个别 value 很大时会比这个多几批 —— 正常）。`skipped>0` 只允许出现在「新侧本来就有这条」的情况
  （续跑时正常）。顺序上 `ShareCodes/global` 必须是最后一行。跑完输出「全部对象已对齐」。
  出现 `429 重试 n 次` 不用管（桥限速，工具自己退避）；出现 `413 code=too_large` 才要停下来看单个 value 是不是过大。
- **失败回退**：工具失败即停并打印已完成清单，账本里留着同一份。
  1. 直接重跑同一条命令续上（新侧已有记录的对象会被跳过、已有 key 不覆盖）；
  2. 要退回「新脚本什么都没写」的状态：`npx wrangler@4 delete --name familiar-share` 后从 ② 重来
     （新脚本还没接流量，删了不伤任何人）；
  3. `--export-dir` 下的每个 `ShareHost-<id>.json` / `ShareCodes-global.json` 是旧侧的完整快照，重放用：
     `--apply` 只会补缺，不会因为快照旧而写坏数据。

### ⑤ `--verify`

- **谁**：值班 + 复核者（两个人看，别自己验自己）。
- **做什么**：`node relay/share/migrate_do.mjs --api-base-from "$BRIDGE_OLD" --api-base-to "$BRIDGE_NEW" --verify`
- **看什么**：每个对象一行，三列全对：
  - `旧 ⊆ 新` = `ok`（新侧一条不缺）；
  - `key 摘要` 左右两段相同（左边是旧侧全量 key 集合的 sha256 前 16 位，右边是新侧对同一集合算的）；
  - `值摘要` = `ok`（同一批 key 的值逐个规范化后比对，规范化按对象键排序，不受写入顺序影响）。
  末行「全部对象：旧侧每一条 key 都在新侧，值摘要一致」。
  新侧条数**可以**多于旧侧（`新侧多 N 条`），那是切换前新脚本自己收到的东西，属正常；反向不允许。
- **失败回退**：非 0 就回 ④；先看它点出来的缺 key / 不一致对象。切换前出现「值不一致」说明有人往新脚本写过东西，
  先查清是谁写的再决定是重搬还是接受新值 —— **不许直接 `--apply` 盖过去**（工具也不会盖）。

### ⑥ 灰度切 DNS/路由

不在 CF 侧做加权（Workers 自定义域名没有权重），**灰度在客户端一侧做**：组配置
`ops/secrets/ha_group.env` 的 `HA_SHARE_RELAY_URL` 是空格分隔的多地址，Core 只用第一个。

- **谁**：发布负责人（改组配置）+ 值班（看指标）。
- **做什么**：
  1. 给新脚本挂一个独立主机名（例如 `share2.<域>`，`cd relay/share && npx wrangler@4 deploy --domain share2.<域>`
     用新配置发一次即可，不带 `--var` 的差异自己对齐），旧主机名仍指旧脚本；
  2. **一批**机器的 `HA_SHARE_RELAY_URL` 改成 `https://share2.<域>`（先内部/自用机，再 10% → 50% → 100%）；
  3. 每批之间隔 ≥ 30 分钟（分享方重连退避最长 30 s，30 分钟足够看出 `owner_offline` 是否异常升高）。
- **看什么**：每批之后 30 分钟内
  - 新脚本 `/share/health` 正常，`requests` 按批次上升，`5xx` 比例与切换前同量级；
  - 接收方错误码分布里 `owner_offline` / `invalid_token` 不高于切换前（`invalid_token` 变多 = 有票据没搬过去，
    立即停，回 ⑤）；
  - 分享方连接数：新脚本上 16 位 id 的 WS 连接数逐步等于已切批次里的分享方数（旧脚本对应下降）；
  - 抽一条**旧口令**在新地址上真兑换一次（`/share/peek` 再 `/share/redeem`），回 200 且能出字。
- **失败回退**：把组配置里的地址改回 `https://share.yoliyoli.uk`（旧脚本一直在服务、数据一直在），
  客户端下次请求即回旧路径；不需要重新部署中继，不需要回滚数据。旧脚本在 ⑧ 之前**任何时刻**都不许删，
  这是回退能力的全部来源。

### ⑦ 观察期（旧票据 TTL 到期）

- **谁**：值班（每班看一次），发布负责人签字结束。
- **看什么**（两个条件同时成立才算走完）：
  1. **旧脚本请求量归零**：CF Analytics 里旧脚本的 requests 连续 7 天为 0（除健康探针）。这条能成立，
     是因为 ⑥ 全部切完后没有任何客户端再指向旧地址；
  2. **时间 ≥ 最晚到期票据的 TTL**：从 ⑥ 完成那一刻起，`ShareHost` 里 `s:<share_id>.limits.expires_at` 的
     最大值（③ 的 dump 里有，`--export-dir` 存着）；上限按契约的最长共享期取，取不到就按 30 天。
  注意：**不要用「旧侧条数降到 0」当判据** —— 到期是读时判定（`expired(s)`），存储里的记录不会自己消失，
  旧侧条数永远是迁移时那个数。判据只有「没人再来读」+「最晚该过期的都过期了」。
- **失败回退**：观察期发现旧脚本仍有请求 → 说明还有机器没改组配置；回 ⑥ 补齐，观察期重新起算。
  期间旧脚本不动、不删，也不许在新旧脚本之间来回改 `worker.js` 的存储键形态。

### ⑧ 下线旧脚本（关桥 + 删脚本，两件事都不许漏）

顺序不许换：**先留快照 → 再关旧桥 → 再解绑 → 再删旧脚本 → 最后关新桥**。
理由写在每一步里：快照是关桥之后旧侧唯一副本；删旧脚本会连它那份桥一起删；
新桥挂在**生产域名**上，它比旧桥更该关，但只有等 `--verify` 全部签完字、旧脚本真删掉之后才轮到它
（关桥之后 `--apply` / `--verify` 都打不通，会 404）。

- **谁**：发布负责人（双人确认：一人执行、一人核对快照存在且桥已关）。
- **做什么**：
  1. **先留快照**：`node relay/share/migrate_do.mjs --api-base-from "$BRIDGE_OLD" --api-base-to "$BRIDGE_NEW" --apply --export-dir <仓库外目录>`
     （此刻所有对象都「已完整」，不会写任何东西，只把旧侧数据落盘）；核对目录里对象数 = ①③ 里那个 N+1，
     记下这个目录的**绝对路径**（第 7 条要写进上线记录）。注意 `--export-dir` 只有**输出**语义、
     没有「从快照重放」的开关：**关桥之后这份快照就是旧侧唯一副本**，要重放得人拿快照手工打 `/restore`。
  2. **关旧脚本的桥**：`cd relay/share && npx wrangler@4 secret delete MIGRATE_TOKEN --config wrangler.legacy.jsonc`。
     桥不是「留着以后方便看」的东西——设了 `MIGRATE_TOKEN` 就等于在脚本上开了一个
     「一个 Bearer 读全库 DO 存储」的运维面，改名的收尾里没有「先留着」这个选项。
  3. **验证旧侧四个端点全 404**（`MIGRATE_TOKEN` 删掉之后，就算请求里还带着那个 Bearer 也必须是 404）：

     ```bash
     cd relay/share
     S=<旧脚本名>            # 见 wrangler.legacy.jsonc 的 name
     B=<旧脚本的桥地址>       # ① 里用的那个
     P="/accounts/$CLOUDFLARE_ACCOUNT_ID/workers/scripts/$S"
     curl -s -o /dev/null -w 'objects %{http_code}\n'  "$B$P/do/ShareHost"                       # 期望 404
     curl -s -o /dev/null -w 'keys    %{http_code}\n'  "$B$P/do/ShareCodes/global/keys?limit=1"  # 期望 404
     curl -s -o /dev/null -w 'dump    %{http_code}\n'  "$B$P/do/ShareCodes/global/dump?limit=1"  # 期望 404
     curl -s -o /dev/null -w 'restore %{http_code}\n' -X POST -H 'content-type: application/json' \
          -d '{"entries":[],"only_missing":true}' "$B$P/do/ShareCodes/global/restore"            # 期望 404
     ```

     四行**全部** 404 才算关掉。出现 `401`＝secret 还在（`secret delete` 没生效或删错了脚本）；
     出现 `200`＝桥还开着，立即停。`restore` 那行必须 `-X POST`：桥若只看路径、GET 也能配到路由，
     用 GET 探它就会拿到一个「看起来像 404 的假绿」。
  4. 解绑旧主机名（CF 面板删掉旧脚本的自定义域名，数据保留、随时能加回来）；
  5. 观察 24 小时后 `cd relay/share && npx wrangler@4 delete --config wrangler.legacy.jsonc`
     （连 DO 存储一起删，不可逆）；
  6. **关新脚本的桥**：`npx wrangler@4 secret delete MIGRATE_TOKEN`（不带 `--config`，就是生产上那个脚本），
     然后把第 3 条那四条 `curl` 的 `S` 换成新脚本名、`B` 换成新脚本的桥地址再打四遍，同样要求四个 404。
     这一份比旧脚本那份更要紧：它挂在**生产域名**上，不关就是线上长期留着一个能读全部 DO 存储的口子。
  7. 把 ⑧ 的时间、**快照位置（绝对路径 + 对象数 N+1）**、**观察期结束时间**、删除的版本号
     写进 `relay/share/DEPLOY.md` 的「上线记录」。
- **看什么**：删除前后各 24 小时，新脚本 `5xx` 与 `invalid_token` 无变化；`/share/peek` 抽查旧口令仍能查
  （说明索引确实在新脚本上）；**新旧两侧四个迁移端点都回 404**（§5 的判据，缺这条不算下线完成）。
- **失败回退**：解绑域名这步可逆（加回来即可，数据还在）。`wrangler delete` **不可逆** —— 唯一回退是用 1 的快照
  重放到新脚本（`--apply` 只补缺，不会覆盖新脚本上已经产生的新数据）；关旧桥之后连「再从旧侧取一次」都没有了，
  所以第 1 条的快照完整性是关桥的前置条件，不是可选项。桥本身没有回退动作：重新 `secret put MIGRATE_TOKEN`
  就又是一条能读全库的口子，别为了「回头再对一次」把它开回来——要对的数字 ⑤ 已经签过字了。

---

## 4. 一次跑完的命令清单

```bash
cd <repo>
export CLOUDFLARE_ACCOUNT_ID=<账号>
# CLOUDFLARE_API_TOKEN：由环境注入（= 两个脚本上 MIGRATE_TOKEN 的值），不落盘、不进仓库、不打印
BRIDGE_OLD=https://<旧脚本可达地址>      # 旧脚本那份桥（导出侧）
BRIDGE_NEW=https://<新脚本可达地址>      # 新脚本那份桥（导入与对账侧）

cd relay/share
npx wrangler@4 secret put MIGRATE_TOKEN --config wrangler.legacy.jsonc   # ①  旧脚本开桥
npx wrangler@4 secret put MIGRATE_TOKEN                                  # ②  新脚本开桥
cd <repo>

node --check relay/share/migrate_do.mjs
node --test relay/share/migrate_do.test.mjs

B="--api-base-from $BRIDGE_OLD --api-base-to $BRIDGE_NEW"
node relay/share/migrate_do.mjs $B                                          # ③ 干跑
node relay/share/migrate_do.mjs $B --apply --export-dir /tmp/sm/dump        # ④ 真写（按 1000 条/批）
node relay/share/migrate_do.mjs $B --verify                                 # ⑤ 对账
```

辅助开关：`--only <a,b,c>` 只处理指定分享方、`--limit N` 只跑前 N 个对象（分批搬大账号）、
`--json` 出一行机器可读结果（接面板/告警）、`--timeout` 调单次请求超时。

⑧ 的收尾命令（跑完 ⑤ 与 ⑦ 之后才允许执行；顺序见 ⑧）：

```bash
cd relay/share
node ../relay/share/migrate_do.mjs --api-base-from "$BRIDGE_OLD" --api-base-to "$BRIDGE_NEW" --apply --export-dir <仓库外目录>  # 1 快照
npx wrangler@4 secret delete MIGRATE_TOKEN --config wrangler.legacy.jsonc   # 2 关旧桥
# 3 验旧侧四个端点全 404（命令见 ⑧）
npx wrangler@4 secret delete MIGRATE_TOKEN                                  # 6 关新桥（删旧脚本之后）
# 6 验新侧四个端点全 404（同上，把 S / B 换成新脚本）
```

## 5. 判据：什么时候算搬完（不凭感觉）

| 判据 | 来源 | 谁签字 |
|---|---|---|
| `--verify` 全部对象 `旧 ⊆ 新 ok` + key 摘要相等 + 值摘要一致 | 工具输出 | 值班 + 复核者 |
| 100% 机器指向新地址，`invalid_token` 不比切换前高 | CF Analytics + 接收方错误码 | 发布负责人 |
| 旧脚本 requests 连续 7 天为 0 | CF Analytics | 值班 |
| 距切换 ≥ 最晚到期票据的 TTL | ③ 的 dump（`limits.expires_at` 最大值） | 发布负责人 |
| 旧侧快照存在且对象数 = N+1，在仓库外 | `--export-dir` 目录 | 复核者 |
| 旧脚本与新脚本上的桥行为一致：除 401 / 404 外，`/keys`、`/dump`、`/restore`、对象列举的响应形状与语义相同（同一份 `MIGRATE_TOKEN`） | ① 的 curl 对两侧各跑一遍 + `node --test relay/share/bridge.test.mjs`（两侧跑同一版本代码） | 复核者 |
| **桥已关**：新旧两个脚本上 `MIGRATE_TOKEN` 都已 `secret delete`，四个迁移端点（`/do/<class>`、`/keys`、`/dump`、`/restore`）在两侧**全部回 404** | ⑧ 第 3 条 / 第 6 条的四条 curl 输出 | 复核者 |
| **旧脚本已下线且快照保留**：`wrangler delete` 执行完毕，旧脚本不再出现在 `deployments list`；仓库外快照目录还在且对象数 = N+1；观察期结束时间已记进 `DEPLOY.md` 的「上线记录」 | CF 面板 + `--export-dir` 目录 + 上线记录 | 发布负责人 |
| **指标回到基线**：切换后新脚本 `5xx` / `invalid_token` / `owner_offline` 与切换前同量级，`requests` 稳定 | CF Analytics + 接收方错误码分布 | 值班 |

「桥行为一致」那一行是 ⑦ 之前的对账检查；⑧ 关桥之后它不再适用（桥已经不存在了）。
「桥已关」这一行是**下线完成**的必要条件：桥留着，旧脚本删得再干净，生产域名上仍有一个
「一个 Bearer 读全库」的运维面，这次改名就还没结束。

## 6. 失败模式对照

| 现象 | 含义 | 处理 |
|---|---|---|
| 桥回 401/403 | token 不对，或这个脚本上没挂桥 | 旧脚本也要挂桥（①），`MIGRATE_TOKEN` 与 `CLOUDFLARE_API_TOKEN` 对齐 |
| 桥回 404 | 迁移期间：路由或脚本名/账号不对；⑧ 关桥之后：**这是预期状态**（`MIGRATE_TOKEN` 已删，四个端点都该 404），不是故障 | 迁移期间核对 `--from/--to`（默认取自两份 wrangler 配置）与账号；⑧ 之后四个 404 就是关桥成功的证据 |
| 桥回 5xx / 超时 | DO 被驱逐或分页中断 | 重跑同一条命令；`only_missing` 保证幂等 |
| 干跑「新」列不为 0 | 新脚本已经在接流量 | 停：先查是谁切的，回到 ② 的状态再搬 |
| 索引里 `c:*` 为 0 | 旧脚本名/账号不对，或旧侧从来没有口令 | 核对 `--from`；`c:*` 是分享方清单唯一来源，不能空 |
| `--verify` 新侧缺 key | 上次 apply 断在中途 | 重跑 `--apply`（只补缺），再 `--verify` |
| `--verify` 值不一致 | 切换前：有人往新脚本写过；切换后：新侧本来就在更新 | 切换前当阻塞查清；切换后属正常（`verify` 只要求旧侧每一条都在且值对得上） |
| 切完之后大量 `invalid_token` | 有机器指向了错的那一侧 | 回退组配置到旧地址，再查这批机器的 `HA_SHARE_RELAY_URL` |
