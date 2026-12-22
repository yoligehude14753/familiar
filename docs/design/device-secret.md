# 设备凭据（device_secret）：同一台手机不用重新配

令牌存在浏览器里，清缓存 / 无痕 / iOS 的站点数据清理一动手就没了，而 Core 原来只会把它当**新设备**（要另一台设备批准）。
产品口径是「换手机要重新配，同一台手机不用配」，所以登录 / 加入（Noise 兑换）/ 设备凭据换令牌成功时，Core 额外发一张长期凭据
`pds_…`（**只给一次**，256 bit 随机），并同时种一个 **HttpOnly cookie** `pam_device`（一年、`SameSite=Lax`、https 入口才带 `Secure`）。

实现：`core/src/pam/identity/auth.py`（`_mint_device_secret` / `device_secret_owner` / `drop_device_secrets` / `redeem_device_secret`）、
`core/src/pam/entry/auth_http.py`（`POST /v1/auth/device`、`with_device_cookie`）、`web/src/lib/deviceSecret.ts`、`web/src/lib/client.ts`（`deviceLogin`）。

## 三处冗余，按活得久的顺序试

| 存哪 | 谁写 | 什么时候没 |
|---|---|---|
| `pam_device`（HttpOnly cookie） | Core | 用户"清除站点数据"时；**清缓存通常不动它** |
| `pam.device_secret`（localStorage） | 页面 | 清缓存 / 无痕 / iOS 的脚本存储清理 |
| `pam` 库的 `kv`（IndexedDB，键 `device_secret`） | 页面 | 同上（更晚一些） |

cookie 页面读不到，只由浏览器自动带上，所以端上不需要（也不该）自己写它。

## 启动顺序（`main.tsx` → `ensureSession`）

本地会话 → **`POST /v1/auth/device`**（本地凭据或 cookie）→ 老路（本机免登录 / 口令 / 确认码）。

- 凭据不认了回 401，端上把它删掉（`clearDeviceSecret()`），**不反复试**；被移除的设备回 403 `device_removed`，同样清掉。
- 成功时回包里带 `node_id`（**以凭据里记的为准**：端上可能只丢了一部分存储、重新生成了 node_id），端上跟着改回来，并换一张新凭据。
- 不验口令、不需要别的设备批准；`internal` 登录不签发凭据（云端浏览器接管页、联调脚本不该拿到能自己回来的长期凭据）。

## 生命周期

- 每台设备只留最近 **5** 张（`Auth.DEVICE_SECRET_KEEP`）：换机 / 重装时旧的自然淘汰，不无限堆。
- **登出**、**移除设备**都作废这台设备的全部凭据（`drop_device_secrets`）：凭据能换令牌，留着就等于没登出。
- 凭据只存 `sha256`（`kv` 的键是 `device_secret.<sha256>`，值是 `<node_id>|<ts 毫秒>`），库里看不到明文。
- 不做连错限速：凭据是 256 bit 随机，猜不出来；要防的是刷接口，那走全局限流。

## 仍然会重新配的情况

用户「清除站点数据」（cookie 与本地一起没）、换手机、在别的设备点了「退出所有其他设备」。这些时候的唯一出路还是口令 / 另一台设备批准。

## 实测

桌面 Chrome + 真 Core（手机 UA + 390×844）：口令登录 → 清掉 localStorage 与 IndexedDB（保留 cookie）→ 重载：会话回来了、`node_id` 还是同一个、凭据被重新写回本地。
服务端单独验过：只带 cookie、body 里不带 `secret`，`POST /v1/auth/device` 回 200 + 新令牌，`node_id` 不变。

用命令行复现（`PAM_HOME` 换成自己的临时目录）：

```bash
curl -s -c /tmp/jar -H 'content-type: application/json' \
  -d '{"node_id":"web-w0","platform":"web"}' http://127.0.0.1:18815/v1/auth/login | head -c 400
curl -s -b /tmp/jar -H 'content-type: application/json' \
  -d '{"node_id":"web-w0","platform":"web"}' http://127.0.0.1:18815/v1/auth/device | head -c 400
```

测试：`core/tests/test_gateway.py::test_device_secret_cookie_and_device_endpoint`、`web/test/deviceSecret.test.ts`。
