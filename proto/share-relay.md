# 共享算力 relay 细节（补 proto/CONTRACT.md「共享算力 v1」）

CONTRACT.md「共享算力 v1」里的口令、限额、分享方 RPC、分享方 ↔ relay 链路以那边为准（share-core 维护）。本文写 relay 自己的部分：兑换方接口、签名、错误码、防爆破，以及 relay 怎么执行那边的链路。实现在 `relay/share/worker.js`（Worker `familiar-share`），本机验证：`bash relay/share/e2e_local.sh`（ref_client 模拟两台 Core，55 项）；加参数 `core` 再用真分享方 Core（compute_share 模块）连中继跑一轮（`relay/share/test_core_relay.py`）。Python 参考实现在 `relay/share/ref_client.py`，兑换方 Core 的签名和接口可以照搬。

## 兑换方 Core 的签名
- 密钥同分享方：`<data_dir>/keys/share_ed25519.key`，`device_id = base32(sha256(pub)[:10])` 小写 16 位（同 `share_host_id` 算法）。
- 每个请求带头：`X-Familiar-Device`（device_id）、`X-Familiar-Pub`（base64url 公钥，无填充）、`X-Familiar-Ts`（unix 秒）、`X-Familiar-Nonce`（16 字节随机 hex，32 位）、`X-Familiar-Sig`（base64url Ed25519 签名）。
- 签名串 = `familiar-share-v1\n<METHOD>\n<path，不含 query>\n<ts>\n<nonce>\n<hex(sha256(body))>`，GET 的 body 为空串。
- relay 校验 device_id == hash(pub)、签名、`|now − ts| ≤ 300`、同一设备 nonce 600 秒内不能重复，不过 401 `bad_signature`。body 里的 device_id 不看，以签名头为准。
- 只能在 Familiar 用是尽力而为（见 CONTRACT）。

## 兑换方接口（除 redeem 外都带 `Authorization: Bearer <token>`）
- `POST /share/peek` `{code}` → `{share_id, label, mode, limits, usage:{today,total}, owner_online:true, joined}`：兑换前预览，校验同 redeem（口令、撤销、到期、名单、人数、被踢、分享方在线），但不问分享方、不建成员、不发 token、不作废这台设备已有的 token；`joined` = 这台设备已经是成员。错误码同 redeem，计入防爆破。
- `POST /share/redeem` `{code, user?}`（`user` = 兑换方的称呼，≤20 字，relay 清洗后放进给分享方的 `redeem` 帧；口令就是唯一密钥，不设单独密码；兑换不需要分享方审批，要停就撤销口令；多带的字段忽略） → `{token, share_id, label, limits, usage:{today,total}, owner_online:true}`。token 形如 `pst_<share_host_id>_<64 hex>`，绑定兑换时的 device_id，换设备签名用不了，只在兑换方 Core 内保存。`label` 是分享方给兑换方看的署名（Share 帧的 label，来自分享方的 display_name，≤20 字，空 = 不署名；界面写「来自 <label>」），不是分享方的私人备注。同一设备再兑换返回新 token，旧的作废，不多占人数。分享方必须在线（relay 要问它要 member_id）。
- `POST /share/v1/chat/completions`：OpenAI 兼容。relay 只转 `messages / tools / tool_choice / temperature / max_tokens / response_format`，`max_tokens` 截到 relay 侧剩余额度（剩余 = 上限 − 已用 − 在跑请求占的；每个在跑请求占「请求体字节 / 4 + max_tokens」，没写 max_tokens 按 16384；剩余不够「字节 / 4 + 16」直接 429 `owner_limit`「剩余额度不够这次请求」；记账不超过占的量）；`model` 不转，由分享方定。`stream:true` 回 `text/event-stream`：每个 `chunk` 帧一行 `data: <chunk>`，`end` 时多一行带 `usage` 的 chunk（`choices:[]`），再 `data: [DONE]`。`stream:false` 由 relay 拼成 `chat.completion`（带 `usage`）。
- `GET /share/v1/quota` → `{share_id, label, limits, usage:{today,total}, device_usage:{today,total}, owner_online, revoked:false}`。
- `GET /share/v1/models` → `{object:"list", data:[{id:"familiar-share", …}]}`（模型由分享方定，这里只给一个占位名）。
- `POST /share/leave` → `{}`：兑换方主动退出，token 作废，名额空出，并向分享方发 `member.leave`（离线时下次 sync 后补发）。

## 错误
`{"error":{"code","message","type":"familiar_share","reason"?}}`，`message` 是给用户看的中文；分享方 `err` / `redeem.err` 帧的 `error` 原样当 message。

**`reason`（可选，只在 `owner_limit` 上出现）**：`daily_limit` / `total_limit` / `owner_quota_short` / `no_model` 四个细分原因码，由分享方 Core 判超限时给的（`daily_limit` = 今天的额度用完了，`total_limit` = 总额度用完了，`owner_quota_short` = 剩余额度不够这一次请求，`no_model` = 分享方没有能用的模型）。relay 侧剩余额度不够这次请求时也发 `owner_limit` + `reason:"owner_quota_short"`；分享方给的不是这四个码、或老版本分享方 / 老 relay 根本不带 `reason` 时，只有 `owner_limit`，没有细分。

**端上只读码**：兑换方 Core 只按 `code`（和 `owner_limit` 的 `reason`）决定状态与文案，**不读 `message` / `state_msg` 里的中文**（`Core` 的 `share_receive.parse_error` → `refine` → `state_code`；各端只在 `web/src/lib/errors.ts errorText` / `shareFail.ts` 一处把码映射成话）。`message` 只当兜底详情，不给用户当唯一解释：分享方改一个字，归类和文案都不跟着变。

| HTTP | code | 何时 |
|---|---|---|
| 400 | `bad_request` / `bad_code` | 请求体不对 / 口令格式不对 |
| 401 | `bad_signature` | 签名不对（分享方连接签名不对是 403） |
| 401 | `invalid_token` | token 不存在、已作废、或不是这台设备兑换的 |
| 401 | `revoked` / `kicked` | 分享已撤销 / 被移出（请求中途发生时，流里发 `data: {"error":…}` 后结束） |
| 403 | `wrong_code` | 口令不对：口令不存在，或「指定的人」名单外的设备（同一个码和文案「口令不对」，不透露分享存在） |
| 403 | `kicked`（兑换时） | 这台设备被踢过 |
| 410 | `revoked` / `expired`（兑换时） | 已撤销 / 已过期 |
| 413 | `too_large` | 请求体 > 1 MiB |
| 429 | `daily_limit` / `total_limit` | relay 侧计量超每日 / 总额度 |
| 429 | `redeemers_full` / `busy` | 人数满 / 并发满（`busy` 带 `Retry-After: 2`；请求带 `X-Familiar-Queue` 时改成 `Retry-After: 1`，`error` 里多一个 `ahead` = 前面还有几个在等，见下「并发排队」） |
| 429 | `owner_limit`（带 `reason`） | 分享方本地判超限（message 是分享方的原因；`reason` = `daily_limit` / `total_limit` / `owner_quota_short` / `no_model`），或 relay 侧剩余额度不够这次请求（`reason:"owner_quota_short"`） |
| 429 | `rate_limited` | 兑换限速（带 `Retry-After`，message 写几分钟后再试） |
| 503 | `owner_offline` | 分享方不在线（断线 10 秒内来的请求先等它重连，过了窗口立即回，见下「断线重发」） |
| 502 / 504 | `owner_error` / `owner_timeout` | 分享方出错 / 30 秒没回第一块（兑换时 10 秒） |

兑换方 Core 收到 `invalid_token` / `revoked` / `kicked` / `expired` 时删掉本地 token，界面提示重新输入口令。

## 防爆破
兑换失败（`bad_code`、`wrong_code`）按来源计数：同一 IP、同一 device_id 各记一条，10 分钟内 10 次 → 只限这个来源，429 `rate_limited` 到窗口结束（`Retry-After` 秒数，message「请 N 分钟后再试」，同以前）。**没有全局熔断**：以前「全局每分钟失败超过 600 次 → 所有兑换停一分钟」，攻击者造 600 次失败就能让所有人兑换不了，已去掉；一个来源被限不影响别的来源。
- 计数落在 Durable Object storage（`f:ip:<ip>`、`f:dev:<id>`），DO 被回收后不清零。
- 反复被限的来源加码：第 n 次被限停 10 分钟 × min(2^n, 6)（第 1 次沿用「到窗口结束」，之后 20 / 40 / 60 分钟封顶）；24 小时没再失败从头算。被限期间的请求不再延长限速。
- 清扫：闹钟每 10 分钟删掉过期记录（窗口外、没被限、过了加码记忆期的）；记录上限 5 万条，满了新来源不再记（已记的照常限）。
- 80 位口令本身试不出来，限速只让刷口令的来源变慢；很多 IP 分散刷的代价只是中继的请求数，不影响别的来源。
- 这和设备登录的口令限速（Core `access.py`）是两件事，互不相干。

## relay 怎么执行分享方链路
- 每个 `share_host_id` 一个 Durable Object。连接签名同一个 `sig` 只能用一次，`ts` 不能比上次连接的旧（防抓到地址的人顶掉分享方）；新连接替换旧连接（旧的 close 1012），旧连接上进行中的请求按 `owner_offline` 结束。`{"t": "ping"}` 回 `{"t":"ping"}`。
- `sync` 整体覆盖：列表里的按 `share.put` 处理，不在列表里的按撤销处理；之前撤销过又出现在 sync 里的恢复（分享方是权威）。
- 密码：不设。Share 帧的 `pw` 恒为 null（字段留着兼容），relay 不读。
- `redeem` 前 relay 先自己判：口令哈希、撤销、过期、名单、被踢、`max_members`（没被踢的人数），过了才问分享方。分享方回的 `member_id` 存在 relay，`req` 帧带它；`member.kick` / Share 里的 `kicked` 按 member_id 对上设备。
- 计量：relay 按 `end.usage.total_tokens` 记（没有就按请求和回复字节数 / 3 估算），按北京时间自然日。**额度以分享方为准**：分享方在 `sync` / `usage` 帧里带来它那边的用量（真实的上游用量记在分享方），relay 不一致就按它校正整份分享和每个兑换人的计数、回 `usage.diff`；有请求在跑时跳过；老分享方不带这个字段就不校正（见 CONTRACT「共享算力 v1」分享方链路）。只有 `mode=quota` 按 token 额度拦；`seat` / `unlimited` 照样记用量给分享方看，但不拦，token 两项即使带了也忽略。
- 并发：`concurrency`（整个分享）为 null 时 relay 不按分享拦；`seat` 另外每个成员同时 1 个（第二个回 `busy`「你的席位正在用…」）；`sync.host.max_shared_concurrency` 按这台分享方所有分享合计拦（`busy`「分享方的模型正忙…」），null = 不限，只在 `sync` 里更新。
- 指定的人（`scope=direct`）：兑换时设备不在 `allow` 里回 403 `wrong_code`（不问分享方，计入兑换失败次数）；已兑换的设备被移出名单后，它的 token 立即回 401 `kicked`、进行中的请求带错误结束；分享方把名单里去掉的设备记成移出（和 `member.kick` 一样是永久的），名单加回来也不恢复：分享方 Core 不许把移出过的设备加回名单（`share.update` 回 `bad_request`，说要新建一份）。
- 并发排队：兑换方请求可带 `X-Familiar-Queue: <16–32 位小写 hex 票据>`（同一次等待里每次重试带同一张）。`concurrency` 满时 relay 把票据记进这个分享的队列，回 429 `busy` + `ahead` + `Retry-After: 1`；空出位置时按先来后到放行，排在前面的票据还在（5 秒内重试过）时后来的不能插队；5 秒没再来的票据当它不等了。不带票据的请求（旧兑换方）不进队，只在空位多于排队人数时能进。`max_shared_concurrency`（分享方所有分享合计）满时同样排队：带票据的进这台分享方的公共队列（`*host`），回 `busy` + `ahead`；不带票据的照旧直接回 `busy`「分享方的模型正忙…」。席位 `busy` 不排位（不带 `ahead`）。
- 断线重发：请求已转给分享方、还没收到第一块 chunk 时分享方连接断了（心跳判死、被新连接顶掉、网络断），relay 在重连窗口里等它重连，用**新 id** 把同一个 req 重发一次（最多 1 次）；已经出过字的、已重发过的，带 `owner_offline` 结束。旧 id 的迟到 chunk / end / err 对不上任何请求，relay 丢掉并回 `cancel`。
- 重连窗口：从分享方断线那一刻算 10 秒（心跳判死的从最后收到帧算，那时已经静了 20 秒，不再等），窗口内来的请求 / 兑换排队等它重连，过了窗口立即回 503 `owner_offline`，不让每个请求都白等。断线时刻存在 DO 里（`offline_at`），DO 被回收后照样认；没有记录时按 DO 启动时刻算（中继重新部署后分享方几秒内会连回来）。分享方关 WS 时 relay 回 close 帧，分享方那边不用等自己的关闭超时才重连。`quota` 的 `owner_online` 只看当前有没有连接，各兑换方看到的一致。
- relay 主动停的请求（兑换方断开、撤销、踢人、超时）给分享方发 `cancel`。
- 兑换方取消：`chat/completions` 可带 `X-Familiar-Req: <16–32 位小写 hex>`（每次请求一个）；兑换方不等了（首字超时、用户停下、连接断了）就签名调 `POST /share/v1/cancel`（同 token、同头，体 `{}`），relay 把这台设备在这个分享上编号相同的请求按 `canceled` 收掉并给分享方发 `cancel`，编号对不上的不动，总回 200 `{}`。要它是因为 relay 在给出响应头之前（等分享方回第一块）没有写操作，察觉不到兑换方断开，不明说的话分享方会一直做完、照算额度。
