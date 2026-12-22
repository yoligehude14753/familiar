# relay.yoliyoli.uk 部署说明

> 自建 / 换成自己的域名见 [docs/self-host-relay.md](../docs/self-host-relay.md)；下面是官方部署的记录。

Cloudflare Worker + Durable Object，处理 Noise 中继与配对端点。

## 线上状态

- 地址：https://relay.yoliyoli.uk
- Worker 名：`familiar-relay`
- CF 账号：45a161b1be3d949698249c9f7caf3639
- 最后部署：2026-11-08（版本 63e68e5a-d599-4448-8d7d-6b793ee46070）

## 端点

### 配对端点（新设备接入码流程）

| 端点 | 方法 | 需要 | 返回 |
|------|------|------|------|
| /join | POST | `X-Platform-Token: <PLATFORM_TOKEN>`（`ALLOW_DEFAULT_JOIN_TOKEN=1` 时历史兼容口令 `familiar-join-v1` 也放行） | `{code: "J-xxxxxxxx", expires_in: 1800}` |
| /register?code=xxx | POST | JSON `{host_id, pubkey}` | `{relay_token: "<hex>"}` |
| /wait?code=xxx | GET | — | `{status: "pending"}` / `{status: "ready", host_id, core_pub}` / 404 |

- 无 token 或 token 错：403；**没配置 `PLATFORM_TOKEN` 且没开 `ALLOW_DEFAULT_JOIN_TOKEN=1`：503**（官方发布默认带该开关，所以官方中继不会 503，旧客户端一直能接入；发布顺序见 docs/self-host-relay.md）
- 码不存在：404
- 码已用 / host_id 已认领：409

### Noise 中继端点

| 端点 | 说明 |
|------|------|
| GET /h/{host_id}/v1/noise | 客户端 WS 升级（转发密文）。聊天连接最多 64 条 |
| GET /h/{host_id}/v1/noise?kind=bulk | 传输连接（X41，第二条加密连接，只走大文件的隧道流）：和聊天连接分开计数，最多 16 条；`kind` 只用来计数，不影响放行。OPEN 帧负载多一个 `kind:"bulk"`（老 Core 忽略） |
| GET /h/{host_id}/v1/health | Core 在线 200，否则 503 |
| GET /h/{host_id} | 历史 `/h/<id>#join=` 链接与手改地址的兜底页（浏览器发的普通 GET）：200 `text/html`，页面里只有本地拼深链、不转发、不解析加入码。正常扫码走 `familiar://join#<b64u>` 深链（`web_link` 严格排除中继），不经过这条；WS 升级到这条路径照旧 404 |
| GET /host/{host_id}?token=<hex> | Core 主动注册（token = HMAC-SHA256(RELAY_SECRET, host_id)） |

> 兜底页的两个 wrangler var 都由 `ops/deploy_relay.sh` 给、不写死在 worker 里：`SITE_URL`（下载按钮的站点地址，没配或不是 http(s) 就不出按钮）、`JOIN_SCHEME`（深链协议，默认 `familiar`；治理版从配置表 `PAM_URL_SCHEME` 取 `familiar-gov` 传 `--var JOIN_SCHEME:familiar-gov`）。

## Secrets（CF 后台托管，本地不存）

| 名称 | 值 | 说明 |
|------|-----|------|
| `RELAY_SECRET` | 见 `secrets/relay.secret` | HMAC 密钥，生成 host 令牌 |
| `PLATFORM_TOKEN` | 自建用自己的随机值（同一个值写进客户端的 `PAM_RELAY_JOIN_TOKEN`，见 docs/config-table.md）；`deploy_relay.sh` 不覆盖已有的，只在没有且给了 `--set-platform-token` 时写 | /join 的登记口令；可以不设，前提是开了 `ALLOW_DEFAULT_JOIN_TOKEN=1`（var，deploy 脚本默认带） |

## 部署

`wrangler.jsonc` 不再写账号和域名，一律走脚本（域名取组配置 `HA_RELAY_URL`，官方是 `https://relay.yoliyoli.uk`，同一主机名重复发布是幂等的）：

```bash
CLOUDFLARE_API_TOKEN=$(cat <WORKDIR>) \
  bash deploy_relay.sh
```

首次（或 RELAY_SECRET 未设）：
```bash
# 生成密钥（relay_token.sh 同一份）
openssl rand -hex 32 > <WORKDIR>
cat <WORKDIR> | \
  CLOUDFLARE_API_TOKEN=... npx wrangler@4 secret put RELAY_SECRET --name familiar-relay
# /join 的登记口令（PLATFORM_TOKEN）：官方中继可以不设（兼容口令由 ALLOW_DEFAULT_JOIN_TOKEN:1 放行）；要设时用下面的命令，已有的不要覆盖。
# 一般不手敲，用 bash deploy_relay.sh [--set-platform-token]
printf '%s' "<口令>" | \
  CLOUDFLARE_API_TOKEN=... npx wrangler@4 secret put PLATFORM_TOKEN --name familiar-relay
```

## 测试

本地冒烟（需 uv + Node）：
```bash
bash relay/e2e_pairing.sh
```

线上验收：
```bash
curl -s -X POST https://relay.yoliyoli.uk/join -H "X-Platform-Token: familiar-join-v1"
# → {"code":"J-xxxxxxxx","expires_in":1800}
```

10 个用例：OPTIONS 预检 CORS、/join 正常、/join 无 token、host_id 与公钥不匹配、/register 正常（relay_token = HMAC）、/wait ready、码已用过、host_id 已认领、RESERVED_HOSTS 预占、码不存在 + 过期。
