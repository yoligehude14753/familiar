# 共享算力中继 familiar-share 部署方案（用户 11-06 经「Familiar 网络服务规划」确认上线，域名 share.yoliyoli.uk）

> 改名与 DO 数据搬迁见 `relay/share/MIGRATION.md`（脚本名一改，旧脚本下的 DO 存储不会自己跟过来）。

## 是什么
`relay/share/worker.js`：Cloudflare Worker + 两种 Durable Object（SQLite 后端，免费版可用）。协议见 `proto/CONTRACT.md`「共享算力 v1」和 `proto/share-relay.md`。
分享方 Core 主动连出 WS 到它；接收方 Core 用 HTTPS 调 `/share/redeem`、`/share/v1/chat/completions`。不需要任何服务器、端口或密钥（没有 secret，鉴权全靠设备签名和会话 token）。

## 放哪里
- **建议**：同一个 Cloudflare 账号（45a161b1…，和 familiar-relay 同号）新建独立 Worker `familiar-share`，自定义域名 `share.yoliyoli.uk`。
  - 和 Noise 中继 `familiar-relay`（relay.yoliyoli.uk）分开发布：两边代码、DO、域名都不共用，发布或回滚 familiar-share 不会影响现有中继和客户端连接。
  - 不碰 edge1 / heyi，不开端口，不动容器网络（不涉及 172.21.0.0/16）。
- 备选：挂在 `relay.yoliyoli.uk/share/*`（路由，域名国内已验证能连）。缺点：和 familiar-relay 的自定义域名共用主机名，路由优先级要验证，出问题会波及现有中继，所以不推荐。
- 要网络会话确认：`share.yoliyoli.uk` 在国内的连通性是否和 relay.yoliyoli.uk 一样（同在 CF，预期一样）；不行就选备选或别的主机名。

## 影响面
- 新增，无存量用户：Core 的 share 模块默认关，没配中继地址时不连。
- 免费版额度：Worker 每天 10 万请求，DO 的 WS 入站消息按 20 条算 1 个请求。一次流式回复 ≈ 1 个 HTTP 请求 + 分享方几十到几百条 chunk 消息（≈ 几个到十几个请求）。小范围试用够用；用量起来要上付费版或让分享方合并 chunk（例如每 50 ms 合一帧）。
- CPU：每个请求一次 Ed25519 验签 + 几次 SHA-256，免费版 10 ms CPU 限额内（不设密码后没有 PBKDF2）。
- 已知限制：防爆破计数和 nonce 去重放在 DO 内存，DO 被回收后清零（只防短时间刷，80 bit 口令本身不可能试出来）；分享方断线或 DO 重启时进行中的请求直接结束（接收方看到 owner_offline，重试即可）。

## 发布步骤
1. 组配置 `ops/secrets/ha_group.env` 写 `HA_SHARE_RELAY_URL=https://share.yoliyoli.uk`（字段见 `ops/ha_group.env.example`；空格分隔可写多个，第一版只用第一个）。`wrangler.jsonc` 不写账号和域名，别人自建只改组配置。
2. `bash ops/deploy_share_relay.sh`（先 `--dry-run` 看打包），脚本按主机名 `--domain` 挂自定义域名，发完探 `/share/health`，再发一条带前缀口令的签名 `POST /share/peek`（`FAMILIAR-0000-0000-0000-0000`）：必须是 `403 wrong_code`，回 `400 bad_code` 就是线上还没剥前缀（台账 #1 的 P0），脚本非零退出。`/share/health` 里的 `build` 是这次发上去的 commit（`--var BUILD_SHA`），对不上就是发错了版本。
3. 验收：`RELAY=https://share.yoliyoli.uk bash relay/share/e2e_local.sh`（限速计数会在线上留 10 分钟，用的是随机设备，不影响别人）。
4. 客户端指向这个地址：`<数据目录>/familiar.env` 里 `PAM_SHARE_RELAY_URL=<地址>`（配置表 `docs/config-table.md`；设置 › 模型 › 共享算力「采用」写的是同一行），模块仍默认关。

## 上线记录
- 改名与 DO 搬迁（按 `relay/share/MIGRATION.md` 走完时补三条，缺一条不算收尾）：
  - 桥已关：旧/新脚本各四个迁移端点都回 404（401 = secret 还在，200 = 桥还开着）
  - 快照：`<绝对路径>`，对象数 N+1（N 个 ShareHost + ShareCodes/global）
  - 观察期结束：`<时间>`；旧脚本下线版本 `<版本>`；指标回到基线
- 11-06：`bash ops/deploy_share_relay.sh` 发布，版本 d35db3c8，`share.yoliyoli.uk` 自定义域名；`RELAY=https://share.yoliyoli.uk bash relay/share/e2e_local.sh` 61 项通过（当时含审批流程；11-06 去掉审批后本地 55 项）（本机到 CF 单次往返 1–8 s，E2E 对线上自动放慢「慢流」和等待）。`relay.yoliyoli.uk` 未动。

- 11-06：版本 23839640，DO 迁移 v2（类名换成 ShareHost / ShareCodes，绑定改名 HOSTS / CODES），清空前几轮线上验收留下的测试口令和用量；之后 E2E 收尾时自己撤销本次建的口令，线上不留测试口令。

- 待发（分支 `claude/fix-0392-share`，未部署）：分享方断线后的重连窗口改成从断线时刻算 10 s（原来每个请求都无条件等 15 s，0.3.9.1 测到下线后每次 16–22 s 才失败），心跳判死的不再等；并发满时按 `X-Familiar-Queue` 票据先来后到放行、busy 回 `ahead`；分享方关 WS 时回 close 帧。没有 DO 迁移（只多存一个 `offline_at` 键），旧接收方不带票据照旧。本地 `wrangler dev` E2E 80 项通过。
  发布：`bash ops/deploy_share_relay.sh --dry-run` → `bash ops/deploy_share_relay.sh`；验收 `RELAY=https://share.yoliyoli.uk bash relay/share/e2e_local.sh`（发布瞬间所有分享方 WS 会断开重连，进行中的共享请求按 owner_offline 结束，挑没人在用的时候发）。接收方的排队提示要新 Core；新 Core 配旧中继也能排队（没有排位，提示写「正在排队」）。

- 待发（分支 `claude/t-share-first`，未部署）：新增 `POST /share/v1/cancel`，`chat/completions` 透传 `X-Familiar-Req`；接收方放弃时按编号收掉请求并给分享方发 `cancel`（之前出响应头前接收方断开中继察觉不到，分享方照样做完、计 token）。没有 DO 迁移、不改存储；旧接收方不带编号照旧，新 Core 配旧中继时取消请求回 404、无副作用。本地 `wrangler dev` E2E 86 项通过。
  发布同上：`bash ops/deploy_share_relay.sh --dry-run` → `bash ops/deploy_share_relay.sh`；验收 `RELAY=https://share.yoliyoli.uk bash relay/share/e2e_local.sh`；挑没人在用的时候发（发布瞬间分享方 WS 断开重连）。

- 待发（分支 `claude/web-share-peek`，未部署）：`/share/peek` 单独加 CORS（网页在装 Familiar 之前直接预检朋友口令，错口令当场在页面说原因）。只有这一个端点，兑换、聊天、取消、退出、分享方连接都不加；签名和限速不变，peek 不建成员、不发令牌、不占名额。没有 DO 迁移、不改存储。
  允许的来源 = Worker 变量 `PEEK_ORIGINS`（空格或逗号分隔；`http://localhost:*` 表示任意端口）：没设 = 只有本机；设成空 = 关掉网页预检；`ops/deploy_share_relay.sh` 默认写成「站点地址（配置表 `PAM_SITE_URL`）+ localhost + 127.0.0.1」，自建：`PEEK_ORIGINS="https://你的站点" bash ops/deploy_share_relay.sh`。
  **发布顺序：先发这个中继（`--dry-run` 后正式发），再发带预检的网页**。反过来也安全：新网页遇到还没带 CORS 的中继，浏览器拦下请求，页面静默回到「直接走下载页」，只是没有预检。验收：`bash relay/share/e2e_local.sh`（含 CORS 项）、`node --test relay/share/cors.test.mjs`；线上：`curl -si -X OPTIONS -H 'Origin: <站点>' -H 'Access-Control-Request-Method: POST' <通道>/share/peek` 回 204 且带 `access-control-allow-origin`。

- 待填（下线旧脚本，按 `MIGRATION.md` ⑧ 走完再填）：下线日期 ____-__-__；旧侧快照位置 `____`（仓库外，对象数 = N+1）；
  删除的版本 `____`（`cd relay/share && npx wrangler@4 delete --config wrangler.legacy.jsonc` 之前 `deployments list` 看到的版本号）；
  删前 24 小时 / 删后 24 小时新脚本 `5xx` 与 `invalid_token` 无变化：是 / 否。

## 国内连通
实测国内直连 CF 免费版约三分之一请求超时：接收方 Core 对 `/share/redeem`、`/share/v1/*` 做超时重试（share-client，`core/src/pam/model/share_receive.py`），分享方长连接 1→30 s 退避重连（share-core，`compute_share/link.py`）。第二个中继节点等需要时再加，组配置格式已留好。

## 回滚
- 只关功能：Core 配置把中继地址清空 / 关 share 模块，中继不用动。
- 撤下中继：`npx wrangler@4 delete --name familiar-share`（连 DO 数据一起删，所有口令作废），或只在 CF 面板删掉 share.yoliyoli.uk 自定义域名（数据保留，随时加回）。
- 代码回滚：`git revert` 后重新 deploy；DO 迁移只新增类，回滚不需要迁移。
