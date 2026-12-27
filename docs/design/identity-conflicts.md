> **历史对照记录**：本文件逐条对比旧设计稿与代码，写于口令 / 恢复码 / 6 位跨设备确认还存在的时候。
> 这三套机制已于 2026-12 **物理删除**（见 [identity-system.md](identity-system.md) §9），下文中提到它们的地方只作历史证据，不再代表现状。
> **现行口径（2026-12-27）**：当前架构与决定边界见 [DECISIONS_AND_BOUNDARIES.md](DECISIONS_AND_BOUNDARIES.md) 与 [ARCHITECTURE_FEATURE_LEDGER.md](../../ARCHITECTURE_FEATURE_LEDGER.md)；身份现状仍以 [identity-system.md](identity-system.md) 为准。

# 身份与登录：文档矛盾清单

> 配套 [identity-system.md](identity-system.md)（唯一事实来源）。本表逐条列出各文档里关于账号 / 注册 / 登录 / 登出 / 找回 / 多用户 / 官方云的说法，对照代码现状，给判定和处理；「已做」列写本次提交实际改了什么。
> 基线：`发布分支` @ `60ee2b673`；代码行号在该提交核对。内部规格文档（未随仓库发布） 与 `site/public/privacy.html` 只读，**本次没改**。
> 判定：**有效**（与现状一致）／**过时**（曾经对、现在变了）／**错误**（写法本来就和实现对不上）／**愿景**（没有实现的设想）。
> 处理：保留／改写／加横幅／删除。不删历史：「删除」只作为建议列出，本次一条都没执行。
> 现状速记：一台 Familiar = 一个主人；登录 = 设备拿令牌（五种办法）；无注册 / 邀请 / 登出 / 找回 / 官方云。详见 `identity-system.md` §0。

## K：`内部规格/specs/personal-ai-muse/`

| ID | 位置与原话要点 | 代码现状 | 判定 | 建议 | 已做 |
|---|---|---|---|---|---|
| K-1 | `requirements.md:155`（R20.1）「只有一个 owner 账号，不提供注册、多用户和邀请；试图创建第二个账号的请求应被拒绝」 | 不注册、无多用户、无邀请——成立；但主人不是「账号」（随机 `owner_id`，`auth.py:105-110`），也没有「创建账号」的请求可被拒 | 部分有效，措辞过时 | 改写 | 原文保留，补「现状」行 |
| K-2 | `requirements.md:157`（R20.2）「同一账号登录即绑定同一个 Core，没有配对码或扫码」 | 有加入链接 / 扫码、claim、他机确认；口令只是五种办法之一（`auth.py:209-252`、`gateway.py:1941-1969`） | 错误 | 改写 | 补「现状」行 |
| K-3 | `requirements.md:159`（R20.3）node_id「macOS 存本机文件」 | Mac 存 UserDefaults（`macos/Sources/PamMac/Store.swift:22-24`）；其余（Android 取 ANDROID_ID、可移除设备）成立 | 部分过时 | 改写 | 补「现状」行 |
| K-4 | `requirements.md:161`（R20.4）「登出时撤销本地连接器授权并通知其他窗口一起登出」；凭据存 Keychain / KeyStore | **没有登出 / `auth.logout`**；Android 用 EncryptedSharedPreferences（`SecureStore.kt:37`）；macOS Keychain；401 静默重换成立 | 愿景（登出部分）＋部分过时 | 改写 | 补「现状」行 |
| K-5 | `requirements.md:163`（R20.5）Noise 握手、令牌在 msg3、客户端密钥每次现生成 | 成立（`web/src/lib/noise.ts:85`、`gateway.py:1941-1969`） | 有效 | 保留 | — |
| K-6 | `requirements.md:165`（R20.6）「主核、备核、本地核都能校验同一个访问令牌」 | 令牌是随机串，只存哈希，靠复制库 / `pct_` Core 身份（`hybrid/identity.py:57-83`），不是通用签名 | 部分过时 | 改写 | 补「现状」行 |
| K-7 | `requirements.md:167`（R20.7）连接器凭据与登录分开 | 成立（`connectors.py:1-8`、`credentials.py:1-10`） | 有效 | 保留 | — |
| K-21 | `design.md:566`（§13 第 2 条「令牌时效」）刷新 90 天、访问令牌「原定 1 小时；v0 网关先用 12 小时」 | 12 小时即现状 | 有效 | 保留 | — |
| K-8 | `design.md:21,34`「单用户」 | 成立 | 有效 | 保留 | — |
| K-9 | `design.md:426`（§9.1）「不做注册、邀请、多租户……流程照搬 参考产品：同账号登录绑定同一 agent，不扫码」 | 不注册 / 不多租户成立；「不扫码」不成立 | 部分过时 | 加横幅 | §9 顶部加「已过时」横幅 + 对照表 |
| K-10 | `design.md:439`（§9.2）口令哈希 argon2id；owner 表含 `display_name` | scrypt（`auth.py:86-87`）；没有 owner 表，口令在 kv | 错误 | 加横幅 | 同上 |
| K-11 | `design.md:448,457`（§9.3-9.4）Ed25519 访问令牌、1 小时、三核共用签名密钥 | 随机串 `pat_`、**12 小时**、只存 sha256，没有签名密钥（`auth.py:255-263`、`config.py:250-251`） | 错误 | 加横幅 | 同上 |
| K-12 | `design.md:463-465`（§9.5）`pam init` 创建 owner、`pam join` 登记名册、二次 init 拒绝 | `pam init` 存在但只打印数据目录 / 配置 / 工作区 / 主会话（`cli.py:126-130`），不创建 owner、不会拒绝；`pam join` 没有；主人在第一次需要时自动生成 | 错误 / 愿景 | 加横幅 | 同上 |
| K-13 | `design.md:490-491`（§9.5）`devices.remove` 令牌到期（≤1h）后才断；登出 `auth.logout` | 移除即吊销全部令牌，已连接的在 60 秒复查内断；**无登出**（`auth.py:435-450`、`gateway.py:420-432`） | 错误 / 愿景 | 加横幅 | 同上 |
| K-14 | `design.md:496-497`（§9.5「找回口令」）`pam owner reset-passphrase` | 命令不存在；终端用 `pam owner set-passphrase`（不验旧口令，吊销全部令牌）（`cli.py:621-640`） | 错误 | 加横幅 | 同上 |
| K-15 | `design.md:499-506`（§9.6）接口表：`auth.logout`、`auth.change_passphrase`、`core.roster` | 无 `auth.logout`；改口令是 `auth.passphrase.set`（`passphrase.py:33-55`）；名册随登录下发 | 错误 / 愿景 | 加横幅 | 同上 |
| K-16 | `tasks.md:19-20`（C1、C2）`pam init/join`、`auth.logout/change_passphrase`、`core.roster` | 同 K-12、K-15；设备登录体系用别的形态做完了 | 过时 | 加横幅 | C 节顶部加横幅，原文保留 |
| K-17 | `launch-plan.md:3-16,60-98`「用户名 + 密码注册」「邀请码」「忘记密码只能找管理员重置」 | 全部没有实现（`identity-system.md` §8） | 愿景（已搁置） | 加横幅 | 顶部加「已搁置、非现状」横幅 |
| K-18 | `launch-plan.md:112-120,180,224-229,236-238,246-248`官方云、每用户一个 Core、平台模型每人每天 1B token、`auth.py` 改为校验账号服务令牌、「官方云对外开放」 | 没有；产品定义已写明不做官方云（M-1） | 愿景（已搁置） | 加横幅 | 同上 |
| K-19 | `launch-plan.md:220` 「现状（2026-11-09）：只有「自己的服务器」和「这台 Mac」」 | 对（官方云一支等账号服务，从未启动） | 有效 | 保留 | — |
| K-20 | `launch-plan.md:271`（原 269）「`auto_login` 只给局域网」 | 错：`auto_login` 只免 Core 本机和无主人时直连的首台设备；局域网新设备要口令 / 链接 / 确认（`gateway.py:1199-1207`、`docs/troubleshooting.md:11`） | 错误 | 改写 | 改正这一句，指向 `identity-system.md` §5 |

## D：`docs/design/*`

| ID | 位置与原话要点 | 代码现状 | 判定 | 建议 | 已做 |
|---|---|---|---|---|---|
| D-1 | `account-data.md:3,11,13,16,98` 数据归属：一台 = 一个主人、令牌与名册存在设备上、「设备不能移除自己」 | 一致；「不能移除自己」只是界面与 `device.unpair` 助理工具的限制，RPC 允许移除自己和最后一台（`rpc.py:2014-2095`、`tools/device/__init__.py`（原 `builtin_tools.py:1506-1530`）） | 有效（有一处细节需知） | 保留 | — |
| D-2 | `account-data.md:63,78`「没了；局域网里自动重新登录」（卸载 / 清数据后） | 局域网不自动登录；只有 Core 本机或无主人时的首台设备 | 错误 | 改写 | 已改写两行 |
| D-3 | `auth-assessment.md` 全文（基线 `8eca2ec1b`）：推荐路线含官方云邀请制；§1.2-12 `/join` 缺省固定值；「忘了口令」无命中 | 官方云不做；`worker.js` 已改成没设就 503（`:8-10,71-76`）；三端有「忘了口令」折叠（只提示在已登录设备上改） | 部分过时 | 加横幅 | 顶部加横幅，列三处差异 |
| D-4 | `user-device-management.md`（基线 `8eca2ec`）现状图与功能清单 | 现状仍基本成立；方案中官方云 / 账号服务部分作废 | 部分过时 | 加横幅 | 顶部加横幅 |
| D-5 | `install-uninstall.md:149,151-152,187,221-222,247`：移除设备软删除、「退出登录 无 RPC」、令牌 access 12h / refresh 90d | 一致 | 有效 | 保留 | — |
| D-6 | `onboarding.md:6,17,104`：收到算力 ≠ 登录分享人的 Core；加入链接 / 他机确认 | 一致（`share_receive.py:1-8`） | 有效 | 保留 | — |
| D-7 | `cloud-pc-sandbox.md:114,117,340-342`：每台云电脑一个独立 Core、沿用 launch-plan 3.2；状态「方案，未开工」 | 代码里没有 `guest_host` / `cloudpc`；「谁拥有客座 Core」方案未写 | 愿景（方案） | 保留，待决策 | — |
| D-8 | `request-lifecycle.md:413` 「对外产品化方案（注册、官方云、每人每天 1B token）：设计中，未开发」 | 状态准确，但这个方向已不做 | 有效（状态）／方向已变 | 保留 | — |
| D-9 | `engine-model-install.md:287` 非目标含「官方云 / 账号体系」 | 一致 | 有效 | 保留 | — |
| D-11 | `desktop-layout.md:30` 「根页右侧只放账号卡」 | 账号卡只显示头像和名字（M-6），不是账号体系 | 部分过时（用词） | 保留，用词待统一 | — |
| D-12 | `safety.md:73` 系统验证（指纹 / 面容 / 登录口令）用于重置、恢复类操作 | 一致（`data_controls.py:55` `verify.device`） | 有效 | 保留 | — |

## G：`docs/*.md`、`proto/CONTRACT.md`、台账

| ID | 位置与原话要点 | 代码现状 | 判定 | 建议 | 已做 |
|---|---|---|---|---|---|
| G-1 | `proto/CONTRACT.md:111-133`（登录、免口令边界、claim、加入链接） | 一致 | 有效 | 保留 | — |
| G-2 | `proto/CONTRACT.md:399`（`devices.list` 的 `approved`）「口令、加入链接、局域网免登录进来的……为 null」 | 没有「局域网免登录」；免口令只有本机 / 无主人首台设备 | 过时 | 改写 | 已改写这句 |
| G-3 | `proto/CONTRACT.md:440-441,559-571`：官方免费算力不要账号；Core 间 `pct_` | 一致 | 有效 | 保留 | — |
| G-4 | `docs/troubleshooting.md:11`、`docs/network-policy.md:16,111`、`docs/cloud-pc-share-network.md:126` | 一致（局域网也要口令 / 链接 / 确认） | 有效 | 保留 | — |
| G-5 | `docs/self-host-relay.md:120-138`：`/join` 登记口令没设就 503；官方用的是兼容值 | 一致（`relay/worker.js:8-10,71-76`） | 有效 | 保留 | — |
| G-6 | `docs/cli-install-uninstall.md:32` `--keep-data` 跳过 `identity`（登录信息、登记、分享、退出登录） | 与卸载分组一致 | 有效 | 保留 | — |
| G-7 | `ARCHITECTURE_FEATURE_LEDGER.md:7`「注册与设备接入修复」 | 实际是「设备接入」；没有注册 | 有效（用词易误导） | 保留 | — |
| G-8 | `ARCHITECTURE_FEATURE_LEDGER.md:11,25,74-75`（设备登录、朋友算力） | 一致 | 有效 | 保留 | — |
| G-9 | `ARCHITECTURE_FEATURE_LEDGER.md:58`「用户名+密码注册（邀请码，邮箱验证码找回）……推翻 design.md §9」；与 `launch-plan.md:96`（只能找管理员重置，无邮箱）也互相矛盾 | 都没实现 | 愿景（已搁置） | 加横幅 | 条目末加「已搁置，不是现状」 |

## M：内部规格文档（未随仓库发布）（只读，本次没改，需要你决定怎么处理）

| ID | 位置与原话要点 | 代码现状 | 判定 | 建议 |
|---|---|---|---|---|
| M-1 | `00-产品文档/1-产品定义-2026-11-11.md:641` 「官方云上给每人开一个 Core｜没有服务器的人走本机核，不走官方云」 | 与现状一致，官方云不做 | 有效 | 保留 |
| M-2 | 同上 `:649` 「账号注册｜已做，先不进发版」 | 没有账号注册；最可能指台账 `ARCHITECTURE_FEATURE_LEDGER.md:7` 的「注册与设备接入」（**推断**） | 错误 | **改写**为「设备加入（口令 / 加入链接 / 他机确认）｜已做」 |
| M-3 | `README.md:21` 「注册/账号体系……改为要做」 | 不做 | 过时 | 加横幅 |
| M-4 | `specs/settings-structure.md:3-11`（§0'）「注册/账号体系改为要做」vs 同文件 `:57,:98,:271,:395,:415,:436,:476`「一期不做；账号卡只显示头像和名字，没有登录 / 注册 / 退出 / 换号」 | 不做；文件自相矛盾 | 过时（§0'）／有效（其余） | 在 §0' 加横幅 |
| M-5 | `specs/settings-devices.md:112`「一期免登录（`[auth] auto_login`），被吊销的端会在 4401 后静默 `autoLogin` 重新拿令牌」 | 只对本机 / 无主人首台设备成立，其他设备不会自动回来（`web/src/lib/client.ts:84-95,684`） | 部分过时 | 改写 |
| M-6 | `specs/onboarding-empty.md:3,114,121,390`「一期不做账号登录、单用户免登录」 | 「不做账号」成立；「免登录」不成立（要口令 / 链接 / 确认，本机除外） | 部分过时 | 改写「免登录」 |
| M-7 | `specs/settings-connectors.md:15,381` 本期不做账号体系 | 一致 | 有效 | 保留 |
| M-8 | `00-产品文档/5-PRD-需求-用户旅程/05-新用户完整链路-分情况User_Journey.md:103` 「官方云（要账号体系）」 | 官方云不做 | 过时 | 加横幅 |

## S：站点对外页（只读，不改）

`site/public/privacy.html`（中文 `:22` 一带、英文 `:28` 一带；页面是 iPhone 版隐私政策草稿，注释写「上线前不进 worker.js 的路由」）。用户已定「不做隐私类文案」，只列与身份体系的一致 / 不一致处：

| ID | 位置与原话要点 | 现状 | 判定 |
|---|---|---|---|
| S-1 | 「Familiar 没有账号系统，我们也拿不到你服务器的登录凭证」（五、我们存什么） | 一致（`identity-system.md` §7） | 一致 |
| S-2 | 「连接通道存你的服务器的编号、认领时间，以及有效期 30 分钟的加入码」 | 与中继 `/join` 的接入码一致（`relay/worker.js:16-17`）；这里叫「加入码」，`identity-system.md` 里叫「接入码」，与 `glossary.md` 的「加入码」一致，文中沿用技术名 | 一致 |
| S-3 | 「朋友的服务器技术上能看到内容……通道转发时在内存里经手内容但不保存」 | 与 `identity-system.md` §7 一致；代码侧没逐行核对（**推断**） | 一致 |
| S-4 | 「它由你管理，我们登录不了」 | 一致：官方中继只发中继令牌，不发设备令牌 | 一致 |
| S-5 | 全文只写 iPhone 版；没有 Android / Mac / Windows / Web 的身份与令牌存放、也没提到官方免费算力（默认关） | 范围缺口 | 不一致（范围） |
| S-6 | 占位：生效日期、运营者名称、未成年人年龄 14、共享通道用量记录保留期、「健康」等是否随版本发布，均为【待定】 | 与身份体系无关，但上线前必须由你定 | 未完成 |
| S-7 | 「设备编号和登录令牌存在钥匙串里」（六、手机上的数据） | iOS 代码不在本基线，未核对 | 未验证 |
| S-8 | 先前评估 `auth-assessment.md` 曾提到「隐私页与官方云冲突」 | 官方云不做后已不成立 | 作废 |
