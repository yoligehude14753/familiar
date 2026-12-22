# 0.6.1-beta6 登录 / 连接 / 口令 全量形式化审计

日期：2026-12-09 · 仓库：`/Users/yoligehude/Documents/Familiar147-wt-beta6` · 分支：`codex/0.6.1-beta6-product-fixes`（HEAD `3f054891`）
方法：16 个切片并发做形式化建模 + 代码取证，每条结论再经一次独立复核（复核者必须打开原文件核对行号）；标 P0/P1 的条目另有本机现场证据。

---

## ① 用户要求台账

| # | 要求 | 落点 |
|---|---|---|
| R1 | 最高并发，把所有可能的 Familiar 登录 / user journey 场景形式化证明一遍 | ②③ |
| R2 | 尤其覆盖 Familiar 与 Puse 没改过来的场景 | F1 F2 F3 F14 |
| R3 | 覆盖连接（join / relay / LAN / 站点深链） | F10 F11 F12 F14 |
| R4 | 覆盖口令（算力分享 code） | F7 F8 F9 |
| R5 | 覆盖登录方式（配对码 / claim / 令牌 / 跨设备确认 / recover） | F4 F5 F6 |
| R6 | 先把错位定位清楚，再回实际代码验证 | ③ 每条都有 文件:行 |
| R7 | 结果文档交 agy CLI review，只要修复方案，不要它开发 | ⑤ |
| R8 | 我按 agy 的方案执行开发 | ⑥ |
| R9 | 开发用最高并发 | ⑥ |
| R10 | 最后真机验证 | ⑦ |

---

## ② 统一形式模型

```
Actor = Host(H, Core@127.0.0.1:18820) | NewDevice(D) | OldPuse(P, 0.5.1.7) | Relay(R) | Site(S)

Msg   = JoinLink(scheme, b64{v,t,r,k,h})      # 设备接入，一次性
      | Claim(code)                            # 自带服务器领养
      | ShareCode(PREFIX-XXXX-…)               # 算力分享，长期
      | Token(at, rt, node_id, bound=host_id)  # 会话凭据

State = S0 未发起 --pair/claim--> S1 已发码 --兑换--> S2 已绑定 --撤销/移出--> S3 已撤销
        分享: P0 无分享 --create--> P1 生效 --expire/revoke--> P2 失效
        口令: C0 只在生成端存在 --Core 有 hint--> C1 可兑换 | C2 孤儿(兑换必失败)
```

不变式：

| ID | 不变式 |
|---|---|
| I1 唯一归属 | 一台设备在同一时刻最多绑定一个 `host_id`（`check_bound` 是唯一守卫） |
| I2 单次消费 | 一个配对码最多被兑换一次；60 s 内同 `node_id+platform` 的重放视为同一次 |
| I3 载体无关 | 同一条码的语义不依赖外层 scheme / 文案 / 链接前缀 |
| I4 可路由 | 任何可能出现在用户手里的链接，其 scheme 必须能被目标安装包打开 |
| I5 口令可兑换 | `CODE` 能兑换 ⇔ 该 host 的 `share_shares` 有未撤销未过期的记录 |
| I6 数据守恒 | 升级 / 改名 / 换包后，用户可见数据（设备、分享、来源、会话）条目数不减少 |
| I7 状态保真 | 终态错误（`node_taken`/`device_removed`/`client_too_old`）不得被折叠成可重试的瞬态错误 |
| I8 对外可达 | 发给别的设备的地址不得是回环地址 |
| I9 实例唯一 | 一个 bundle id 在本机只应有一个运行实例与一个活动数据目录 |
| I10 文案可判真 | 提示语断言的命题必须与实际输入一致（"没有链接" 不得用于"链接存在但版本不符"） |

---

## ③ 发现清单

### A. 品牌未收敛（Puse → Familiar）

**F1｜两个包同 bundle id、两个 scheme，同一枚令牌两种链接**
- 破坏：I4 I9
- 证据：
  - `/Applications/Puse.app/Contents/Info.plist`：`CFBundleIdentifier=dev.yoli.pam.mac`、`CFBundleURLSchemes=[puse]`
  - `macos/Resources/Info.plist:11,20-26`：同一个 `dev.yoli.pam.mac`、`CFBundleURLSchemes=[familiar]`
  - `Puse.app/.../Core/core/BUILD_INFO.json`：`{"url_scheme":"puse","version":"0.5.1.7"}`；`Familiar.app/.../BUILD_INFO.json`：`{"url_scheme":"familiar","version":"0.6.1-beta.10"}`
  - `core/src/pam/conf/config.py:936-947`：`url_scheme()` 读**随包** `BUILD_INFO.json` 并 `lru_cache`，即 scheme 是"跑这份 Core 的那个 bundle"的属性
  - `core/src/pam/identity/auth.py:391-394`：payload 只有 `{v,t,r,k,h}`，**不含 scheme**，前缀由 `url_scheme()` 拼上
  - `profiles/open.toml:21-27`：改名只动了 `app_name` 与 `url_scheme`，`bundle_id`/`data_dir`/`launchd_label`/`port` 全部沿用
- 结论：同一 token 落到两个 bundle 就渲染出两条链接；两者共享 `~/.pam-solo` 与同一把 host key，前端一个字节都不差，只有前缀不同。现场两条链接正文逐字节一致即为该模型的可观测后果。

**F2｜旧 scheme 从未登记为"历史别名"：Android / Windows 静默吞掉**
- 破坏：I4 I10
- 证据：
  - `core/src/pam/data/pre_rename_identity.json:9,21`：列了 `puse/puseofficial/…`，备注写"旧 scheme 在迁移层登记为历史别名"
  - `core/src/pam/conf/pre_rename_migration.py`：全文无 `scheme` 字样，`STEPS` 只有 data-dir/env/services/apps 四步
  - 该表的 `url_schemes` 唯一消费者是 `ops/ci/gen_identity_assets.py:339,369` —— 只写进 **Windows 卸载清单**（`HKCU\Software\Classes\<scheme>`），macOS 侧零动作
  - `android/app/src/main/AndroidManifest.xml:111-116,124-129`：`join`/`share` 过滤器只用 `${urlScheme}`；`JoinLink.kt:36-41` 正则硬编码本变体 scheme
  - `windows/src/deep-link.ts:13-19,31-36` + `main.ts:214-216`：`puse://` 三个解析全不命中 → `describeLink` 返回 `none`（连日志都不写）→ `if(!code) return`
  - 反证：`web/src/lib/join.ts:12`、`macos/Sources/PamMac/FirstOpen.swift:86-90` 按形状认任意 scheme —— 所以"粘贴"路径活、"点链接"路径在 Android/Windows 上死
- 结论：三端接受集合不一致，同一链接在不同端行为不同。

**F3｜node_id / refresh token / firstRun 判定在两代包之间串台，配对与 claim 被 `node_taken` 锁死**
- 破坏：I1 I9
- 证据：
  - `macos/Sources/PamMac/Store.swift:20-26`：`node_id` 存在 `UserDefaults.standard`（域随 bundle id）
  - `macos/Sources/PamMac/FirstRun.swift:18-21`：`dev.yoli.pam.mac` **直接复用历史条目** `dev.yoli.pam.refresh_token`
  - `macos/Sources/PamMac/OwnMachineEntry.swift:78-83` + `AppState.swift:24-34`：`isFirstRun` 由 `bootstrap.isEmpty ∧ ¬hasRefreshToken ∧ ¬hasRoster ∧ ¬adopted` 计算 → 旧包登过，新包永不进首启分流页
  - `core/src/pam/identity/auth.py:563-568`：`_require_joinable` 只看 `node_id 已登记 ∧ 未移除 ∧ has_live_tokens` → 新前端用同一 node_id 加入必然 `node_taken`
  - `core/src/pam/identity/auth.py:264-270,327-332`：claim 与 pairing 都在写事务里先校验再消费，`node_taken` 时码不被消费（确定性失败，不是概率抖动）

### B. 身份与登录

**F4｜终态错误被塌缩成可重试的 `closed`（claim 路径）**
- 破坏：I7
- 证据：`web/src/lib/ownMachine.ts:103-105`（只有 `bad_request`/`unauthorized` 保真，其余全变 `closed`）、`:21`（`ClaimErrorCode` 联合类型里根本没有 `node_taken`/`device_removed`/`client_too_old`）、`:115`（onclose 同样归 `closed`）、`:210-217`（对 `closed` 每 2 s 重试 60 s，终态码被重试约 30 次）、`:47-53`（文案落到"检查那台机器能不能访问外网"的兜底句）
- 后果：`node_taken` 这种确定性拒绝看起来像网络问题，唯一的补救路径（换设备标识 / 移除旧设备）被抹掉。

**F5｜`node_taken` 无法区分"同机新前端"与"另一台设备抢占"**
- 破坏：I1
- 证据：`core/src/pam/identity/auth.py:563-568`（判据只有 node_id + 令牌存活，没有 device_family/app 版本/bundle 维度）
- 后果：双包共存的机器上，新包永远进不去（F3 的放大器）。

**F6｜`pam pair --ttl` 允许 3600 秒，越过 `PAIRING_TTL_MAX_S=1800` 与全端"最长 30 分钟"**
- 破坏：I3′（全通道同一上界的承诺）
- 证据：`core/src/pam/cli.py:758`（`min(max(int(a.ttl),60),3600)` 用字面量而非常量）、`:1042-1043`（帮助文本把 60–3600 写成契约）、`core/src/pam/identity/auth.py:83-86`（`PAIRING_TTL_S=PAIRING_TTL_MAX_S=1800`）、`core/src/pam/entry/nodes_rpc.py:177-181`（RPC 侧用常量校验并拒绝 3600）、`web/src/lib/installHint.ts:7-10`（`JOIN_LINK_MAX_MIN=30`）、`web/test/joinLinkTtl.test.ts:17-29`（只正则抓常量，抓不到 CLI 字面量 → CI 永远绿）

### C. 口令

**F7｜`PUSE-` → `FAMILIAR-` 前缀硬切换，旧口令全不可兑换（本机 13 条现存口令全是 PUSE-）**
- 破坏：I5
- 证据：
  - `proto/codes.json:3`：`prefix` 单值 `FAMILIAR`，无 legacy 字段
  - `core/src/pam/compute_share/codes.py:17`（PREFIX 取自契约）、`:63-70`（剥前缀后要求长度恰为 `BODY_LEN=16`，`PUSE-` 折完是 20 → `ValueError`）
  - `core/src/pam/model/share_receive.py:63-71,267-268`：`norm_code` 捕获后抛 `ShareError('bad_code','口令格式不对')` —— 连中继都不请求
  - `web/src/lib/codes.generated.ts:4,33-39` + `engineSetup.ts:85-89`：`SCAN_RE` 由 PREFIX 拼成，`PUSE-` 在输入侧就 `findCode=null` → `kind='unknown'`
  - `web/src/components/FirstOpen.tsx:215`：对一条完整有效只是前缀是旧品牌的口令，提示"没认出口令，请检查是否复制完整"
- 结论：旧库里 `code_hash` 仍有效（hash 不含前缀），但任何输入面都无法把 `PUSE-` 规范化回那个 hash → 分享在口令侧不可达。

**F8｜完整口令只存在于生成设备的 localStorage，Core 只有末四位**
- 破坏：I5 I6
- 证据：`web/src/pages/ShareCompute.tsx:29-32`（`pam.share.codes`，`share_id → code`）、`:301-325`（生成页只显示一次）、`:396-404`（详情页打码 + "完整口令只保存在生成它的那台设备上（尾号 XXXX）"）、`core/src/pam/compute_share/store.py`（表里只有 `code_hash`/`code_hint`）
- 后果：库一换、清数据、重装 → 口令成孤儿：能复制、能打开口令页、兑换必失败。

**F9｜"分享服务"状态机与分享列表不交叉校验**
- 破坏：I5 I10
- 证据：`core/src/pam/compute_share/__init__.py:299-302`（`no_relay`/`idle`/`active`/`offline` 四态）、`__init__.py` 的 `sharing()`（没有 active/expired 分享就**不连中继**）、`core/src/pam/compute_share/link.py:1-5`（同一条规则写在文件头）
- 现场：`share_shares=0` 时 `state=idle`；有分享但 WS 未连时才是 `offline`。用户在 18:49 看到 `offline`，说明当时**有** 37 份 active 分享但 WS 未连——而 18:52–18:59 Core 反复重启 8 次（`~/.pam-solo/logs/core.log`：`pam.drain WARNING 准备重启（shutdown）` 连续出现），每次重启都会断开并进入 1→5 s 退避，UI 就是"连不上"。
- 另：`web/src/pages/ShareCompute.tsx:396-399` 的"复制口令"只判 `active && saved`，不与 Core 记录校验 → 孤儿口令仍可复制外发。

### D. 连接与名册

**F10｜桌面 RPC 生成的名册保留回环，`127.0.0.1` 会成为发给别的设备的唯一入口**
- 破坏：I8
- 证据：`core/src/pam/conf/deploy_config.py:221-229`（solo 档强制 `hosts=["127.0.0.1"]`、`public_url=http://127.0.0.1:<port>`）、`core/src/pam/identity/auth.py:421-426`（public_url 直接进名册，`local` 是独立 tier 不会被压掉）、`core/src/pam/entry/nodes_rpc.py:184-185`（`devices.pairing.create` 用默认 `remote=False`）、对照 `core/src/pam/cli.py:759`（`pam pair` 显式 `remote=True`）
- 现场：`~/.pam-solo/config.toml` 的 `hosts=['127.0.0.1']`、`public_url='http://127.0.0.1:18820'`、`relay_url=''`

**F11｜`open_base` 不排除 `kind=local`，对外分享链接是 `http://127.0.0.1`**
- 破坏：I8
- 证据：`core/src/pam/identity/access.py:57-70`（只跳过 `relay`，`lan_only` 时再跳 `public`，无 `local` 分支）、消费方 `works/artifacts.py:818-820,834,854-857`、`feeds/ideas.py:934-946`、`works/projects.py:29-31`

**F12｜IPv6 监听地址拼进名册不带方括号**
- 破坏：I8
- 证据：`core/src/pam/identity/auth.py:424,426`（`f"http://{h}:{port}"`）、`core/src/pam/entry/gateway.py:57-64`（`check_host` 放行任意具体 IPv6）、`web/src/lib/client.ts:299-303`（`new URL()` 抛错 → 档位 undefined）
- 实测：`urlsplit('http://fe80::1:18810').hostname == 'fe80'`，`urlsplit('http://::1:18810').hostname is None`

### E. 数据守恒（本次最严重）

**F13｜37 份分享整批消失：迁移不接管 Puse 时代的库、且没有任何备份**
- 破坏：I6
- 现场证据：
  - `~/.pam-solo/pam-core.log` 首行 `2026-12-08 18:51:20` → 该库是 18:51 那次启动新建的；`18:52:10`、`18:52:33`、`18:52:57` … `18:59:07` 连续出现 `pam.drain WARNING 准备重启（shutdown）`（14 次"启动顺序"）
  - `sqlite3 ~/.pam-solo/pam.db`：`share_shares=0  share_members=0  share_usage=0  devices=0  messages=0  sessions=1  usage=9`
  - `~/.pam-solo/backups/` 空；`~/.pam-solo/.migrated-apps` 只有一条 `{"path":"/Applications/Puse.app","kind":"duplicate"}`
  - `core/src/pam/data/pre_rename_identity.json:8`：`data_dirs` 只有 `[".puse-official",".puse-official-global"]`，**没有 Puse 时代 open 档实际在用的 `.pam` / `.pam-solo`**
  - `core/src/pam/conf/pre_rename_migration.py:447-473`：`_stale_apps` 按 bundle id 判 `duplicate`，只记结论，不搬库、不备份
- 结论链：同 bundle id → 迁移层判"重复安装" → 不接管数据目录、不备份 → 新构建首启建新库 → 37 份分享与其 `code_hash` 一起消失，只剩 localStorage 里 13 条 `PUSE-` 口令（且因 F7 已不可兑换）。


**F13 补充（01:10 全盘核查结论）**：对 `$HOME` 下所有 `pam.db` 逐个 `select count(*) from share_shares`，全部为 0（含 `~/.pam`、`~/.pam-solo`、`~/Documents/pam-archive/...`、`~/pam-insp-work/*`、`~/Documents/puse-mm-demo-runs/*`）；`tmutil listlocalsnapshots /` 只有 OS 更新快照，没有 18:49 的可用本地快照。结论：**那 37 份分享的本机副本已不可恢复**，唯一残留是 localStorage 里 13 条 `PUSE-` 明文口令（修复 F7 后可重新兑换，但对应 host 上已无 `share_shares` 行，仍需重建分享）。这也印证 agy 的判断：真正的 P0 是「迁移/重建前无强制备份」。


**F13 结论修正（02:05，真机取证）**：37 份分享**没有丢**。桌面 App 的偏好里 `core_url=https://puse.yoliyoli.uk`、`bound_host=egkcnouvxxqy3fjy`、`pam.coldstart.last_entry=http://192.168.199.118:18810`，`~/Library/Caches/dev.yoli.pam.mac/web_loaded.json` 也指向同一个 base；那台 Core 实测 `{"core_id":"daheng","version":"0.5.1.7","host_id":"egkcnouvxxqy3fjy"}`，其 `~/.pam/pam.db` 有 **38 行 `share_shares` / 70 台 devices**。所以用户看到的「37 份分享」和「分享服务没连上」都是 **daheng 上那台 0.5.1.7** 的，本机 0.6.1 的 `.pam-solo` 只是 18:51 新起的空库、窗口从没连过它。
→ P0 的定性从「数据丢失」改为「**窗口连错实例 + 旧版本实例仍在服务**」；迁移前无备份仍是必须补的 P0（这次是运气好，数据在另一台机器上）。

### F. 站点与文案

**F14｜口令页深链按 `?channel=` 取 scheme，旧口令 + 旧包组合落空**
- 破坏：I4
- 证据：`site/public/_site/site.js:31-38,146-150`（`deepLinkScheme()` 按 channel 选 scheme，`openApp()` 用它拼 `<scheme>://share?code=…`）、`web/src/lib/shareCode.ts:19-33,217-220`（`sharePageUrl()` 带 `?channel=`，口令跟在 `#` 后）、`macos/Resources/Info.plist:19`（`familiar://share?code=` 与 join 同 scheme）
- 后果：旧包一卸载，`puse://share?code=` 全是死链；而 `PUSE-` 口令在新端还解析不出来（F7），双重失败。

**F15｜两套机制共用"邀请 / 链接 / 口令"三个词，join 链接被当算力口令转发**
- 破坏：I10
- 证据：`web/src/i18n/zh.ts`（"加入链接"/"口令"/"邀请"混用）、`web/src/pages/ShareCompute.tsx:286-296`（`invite()` 把口令 + 站点链接拼成一段）、`web/src/pages/Devices.tsx:197-233`（"添加手机或电脑"给 join 链接、"复制链接"）
- 现场：飞书对话里两条 `…://join#…` 被当成"分享"发出去；对方要的是 `PUSE-…` 口令。

---


**F16｜桌面壳记住的 web base 指向另一台旧实例，本机 Core 在跑却不被显示（真机 2026-12-09 01:50 实测）**
- 破坏：I9、I10
- 证据：
  - `defaults read dev.yoli.pam.mac`：`core_url = https://puse.yoliyoli.uk`、`bound_host = egkcnouvxxqy3fjy`、`bound_local = 0`、`local_url = http://127.0.0.1:18810`、`pam.coldstart.last_entry = http://192.168.199.118:18810`
  - `~/Library/Caches/dev.yoli.pam.mac/web_loaded.json`：`{"base":"http://192.168.199.118:18810/","index_js":"…/assets/index-BbjJ5AMm.js"}`（删除后重启，壳又解析回同一 base，说明来源是偏好而不是这个缓存文件）
  - 该 base 的 `/v1/health`：`core_id=daheng`、`version=0.5.1.7`、`web_build=953bb8168908`；本机 `127.0.0.1:18820` 的 health 是 `core_id=mac-solo`、`version=0.6.1`、`web build a603accb…`
  - 顶栏显示上一代品牌名，正是因为窗口加载的是 0.5.1.7 的前端 + 它写的无归属 `pam.identity` 缓存（`web/src/lib/core.tsx` 本轮已加 site+core 双重归属校验）
- 后果：用户以为在调试本机，实际看的是另一台旧实例的分享列表与通道状态；本机新构建的任何修复在那个窗口里都看不到。
- 修法（本轮已做一半）：`useIdentity` 缓存加 `site + core` 归属校验并让 Core 名字优先；**剩余**：桌面壳在「本机 Core 已就绪」与「记住的远端 base 旧于本机版本」同时成立时，应在首屏给一条「你现在连的是 192.168.199.118:18810（0.5.1.7，另一台），本机 0.6.1 已就绪，切换？」的可操作提示，而不是静默沿用旧 base。

## ④ 现场取证快照（可复现）

```bash
# 双包身份
/usr/libexec/PlistBuddy -c "Print :CFBundleIdentifier" /Applications/Puse.app/Contents/Info.plist     # dev.yoli.pam.mac
/usr/libexec/PlistBuddy -c "Print :CFBundleIdentifier" ~/Documents/Familiar147-wt-beta6/macos/build/open/Familiar.app/Contents/Info.plist  # 同值
/usr/libexec/PlistBuddy -c "Print :CFBundleURLTypes" /Applications/Puse.app/Contents/Info.plist        # [puse]
cat /Applications/Puse.app/Contents/Resources/Core/core/BUILD_INFO.json | python3 -c 'import json,sys;print(json.load(sys.stdin)["url_scheme"])'   # puse

# 库现状
sqlite3 ~/.pam-solo/pam.db "select (select count(*) from share_shares),(select count(*) from devices),(select count(*) from messages),(select count(*) from usage);"

# 中继可达性（auth 用本机 host key 签名，只连不发）
#   wss://share.yoliyoli.uk/share/host/<host_id>?pub=&ts=&sig=  → OPEN（握手成功，未收到首帧）
# 分享状态机
grep -n "state = \"no_relay\"" -A2 core/src/pam/compute_share/__init__.py
```

---

## ⑤ agy CLI review（gemini-4-neon-xhigh，2026-12-09 01:0x）

完整方案见 `docs/reports/2026-12-09-fix-plan.md`（454 行）。裁定摘要：

| 编号 | 裁定 | 波次 |
|---|---|---|
| F1 双包同 id / 双 scheme | 成立（open 档 bundle_id 延后到 B9，本轮用 renew_core + 旧包告警 + scheme 别名收口） | P0 |
| F2 旧 scheme 无别名 | 成立，扩到 macOS 注册与正则 | P1 |
| F3 keychain/UserDefaults 串台 | **部分驳回**：同档原地升级沿用登录态是预期；真缺陷是 `forgetCore()` 不轮换 node_id | P0 |
| F4 终态错误塌缩 | 成立，扩到 web join / macOS / Android 四端 | P0 |
| F5 node_taken 无法区分同机新前端 | **驳回核心放宽**（会破 I1），改客户端换 node_id 逃生口 | P0 |
| F6 CLI ttl 3600 | 成立 | P1 |
| F7 PUSE 前缀 | 成立，扩到 7 端 + 门禁合规 | P1 |
| F8 只存 hash 不存明文 | **驳回**（安全契约），只保留边角 | P2 |
| F9 状态机 | 原论据部分驳回，拆出 3 个真因（renew_core / link.py 不发 share.updated / shareCode.ts 优先级） | P0+P1 |
| F10 回环名册 | 成立 | P1 |
| F11 open_base 含 local | 成立 | P1 |
| F12 IPv6 无方括号 | 成立，降 P2 | P2 |
| F13 数据丢失 | 成立但归因纠偏：真 P0 是迁移前无备份 + `.migrated-apps` 零消费；37 份分享更可能在远端 Core | P0 |
| F14 站点深链 | 成立，并入 F2+F7 | P1 |
| F15 文案混用 | 成立，补误贴拦截 | P2 |

agy 额外挖出 5 处漏网：`site/public/s.html:134` 独立硬编码前缀、`shareCode.ts:266` maskCode 不打码旧前缀、`FirstOpen.swift:89` 正则漏 `+.-`/`/#`、F4 同类塌缩还存在于 `join.ts:69`/`ClaimLogin.swift:142`/`CoreClient.kt:735`、`FirstOpen.tsx:217` 会把 join 链接直接加入别人账号。

agy 认为**必须先做**：先保住 37 份分享的真实所在库，再修 `renew_core.sh` 的重启风暴（否则一切真机验证都被每 20 秒一次的杀核污染）。


## ⑥ 开发执行记录（按 agy 计划，最高并发）

9 个并行工作流 + 2 个收尾工作流，各自独占文件、互不越界；全部只在工作树，未 commit / 未 push。

| 波次 | 项 | 落地文件 | 结果 |
|---|---|---|---|
| P0-1 | 迁移前强制快照 + `startup_notices` | `core/src/pam/conf/pre_rename_migration.py`、`core/src/pam/entry/status_rpc.py`、测试 8 例 | 31 passed |
| P0-1 | `renew_core.sh` 单调升级 + plist 自愈 | `macos/scripts/renew_core.sh`、`install_core.py`、`test_core_renew.sh` | 11 个用例 PASS |
| P0-2 | 终态错误保真（web / macOS / Android） | `web/src/lib/{ownMachine,join}.ts`、`FirstOpen.tsx`、`ClaimLogin.swift`、`FirstOpenView.swift`、`CoreClient.kt`、`App.kt` | web 9 文件 0 失败；mac 编译 0 error |
| P0-3 | `node_id` 轮换与 `node_taken` 脱困 | `Store.swift`（rotateNodeID）、`ownMachine.ts`（forgetDeviceId）、`FirstOpenView.swift` 重试按钮 | 同上 |
| P1-1 | 口令历史前缀兼容（7 端） | `pre_rename_identity.json#share_code_prefixes`、`proto/codes.json`、`gen_codes.py`、`codes.py`、`ref_client.py`、`web`/`relay`/`site` 生成物、`s.html` | 向量 47 条通过；`norm(PUSE-…) == norm(FAMILIAR-…)` |
| P1-2 | 旧 scheme 别名（macOS / Android / Windows 语义） | `build_app.sh`（Info.plist 注册 `familiar`+`puse`）、`JoinLink.kt`、`build.gradle.kts`、`AndroidManifest.xml`、`FirstOpen.swift` 正则 | plist 实测 `[familiar, puse]` |
| P1-3 | 配对链接/名册去掉回环 | `nodes_rpc.py`（`pairing_link_for_device` + `loopback_only`）、`Devices.tsx`（回环时禁用二维码/复制） | 随 P1 测试通过 |
| P1-4 | `open_base` 排除回环 | `core/src/pam/identity/access.py` | 3 个既有用例随之修正 |
| P1-5 | 分享通道状态翻转补发事件 | `core/src/pam/compute_share/link.py`、`shareCode.ts` 四态 | 254 passed |
| P1-6 | 配对码 TTL 收口 1800 | `cli.py`、`auth.create_pairing` 领域层守卫 | 6 新用例 |
| P2-1 | IPv6 名册方括号 | `auth.py:_host` | 2 新用例 |
| P2-2 | 设备加入链接 vs 算力口令 | `FirstOpen.tsx`、`FirstOpenView.swift`、`Devices.tsx`、`shareCode.ts` 文案 | web 183 文件 0 失败 |
| P2-3 | 旧前缀打码 / 孤儿口令 | `shareCode.ts`（`canonCode`/`savedCode`）、`ShareCompute.tsx` | 见 shareCode 测试 |

附带修掉的既有问题：`FirstOpen.swift` 的 `file://` 误判（HEAD 上原本就是红的）、`install_core.py` 的 `encoding=` 棘轮、`dead_baseline` 与 `rename_ledger` 基线对齐。

门禁：`check_brand.py` RC=0（白名单 17/20）、`check_ratchets.sh` RC=0、`ratchet_scheme.py` ok、`contract_scan.py` 违规 0。



## ⑦ 真机验证（2026-12-09 01:28–02:05，本机 macOS 14 arm64）

### 构建与产物
- `PAM_MAC_BIN_CACHE=0 bash macos/scripts/build_app.sh debug` → exit 0；产物 `macos/build/open/Familiar.app`，签名 `15704D36…`。
- Info.plist 实测：`CFBundleIdentifier=dev.yoli.pam.mac`，`CFBundleURLSchemes = [familiar, puse]` —— 旧 scheme 别名已随包注册（P1-2）。
- 二进制含本轮新文案（`设备标识已经在目标` 命中 1 次），确认不是缓存产物。（发现：`build_app.sh` 的 bin-cache 键**没把 Swift 源码算进去**，`debug` 构建会复用旧二进制；本轮先用 `PAM_MAC_BIN_CACHE=0` 绕过，这是待修的构建缓存 bug。）

### 自动化验收（`/tmp/verify/check.sh`，5/5 通过）
```
ok  新 scheme familiar 已注册
ok  旧 scheme puse 已作为别名注册
ok  PUSE- 与 FAMILIAR- 归一化一致（Core codes.norm）
    ws open ok, close_code=None        # wss://share.yoliyoli.uk/share/host/<id> 握手成功
ok  备份目录常量已落地（pre-migration-backups）
ok  renew_core 支持 older 单调升级
```

### 单测
- Core：`test_device_pairing / test_codes_vectors / test_pre_rename_migration / test_compute_share / test_share_receive` → **254 passed**
- Core 契约面：`-k "contract or proto or uninstall_manifest or config_table or glossary"` → **456 passed, 1 skipped**
- Web：`run_all.sh` → **184 个文件，失败 0**；`tsc --noEmit` exit 0；`check_bundle` 在预算内
- macOS 专项脚本：`test_core_renew.sh` 11 例 PASS、`test_first_open.sh` / `test_claim_login.sh` / `test_first_run_view.sh` 全过
- 门禁：`check_brand.py` RC=0（白名单 17/20）、`check_ratchets.sh` RC=0、`ratchet_scheme.py` ok、`contract_scan.py` 违规 0

### 进程级
- 启动后单实例（`pgrep -x PamMac` = 1），Core 监听 `127.0.0.1:18820`，`/v1/health` 200，`share link task 已启动 relay='https://share.yoliyoli.uk' on=True`；日志里**没有再出现** 18:52–18:59 那种连续 `准备重启（shutdown）`。
- 未做：Android 真机（本机无设备、按仓库约定不跑 gradle）、Windows。

### 真机发现（已并入 ③）
- F16：窗口加载的是 `192.168.199.118:18810`（daheng，0.5.1.7），不是本机 0.6.1 —— 因此「37 份分享」与「分享服务没连上」都属于那台旧实例；37 份分享实际在 daheng `~/.pam/pam.db`（38 行）。
- 身份缓存无归属标记导致顶栏沿用旧品牌名（已修：`site + core` 双标记，184 个 web 测试全绿）。


