# Muse「保存与输入密码」模块逆向结论

> 目的：为 Familiar Mac 端的「保存和输入密码」独立模块提供照搬依据。Familiar 自托管场景需要保存用户自己服务器的 ssh 凭据（地址、端口、用户名、密码或私钥路径），Muse 没有这个场景，但它的凭据存储、输入界面、authd 服务做法可照搬。
> 出处标注规则：每条结论末尾标证据来源文件与行号/偏移；查不到的写「未知」或「未验证：缺什么」。

## 资料来源

- `03-档案/A1-核心/muse-macos-逆向-登录配对通信.md`（下称 `[macos]`）：Muse.app 的二进制 strings、codesign entitlements、Info.plist、内联 protobuf 解码，未启动 GUI、未联网、未读 `~/Library` 文件内容。
- `03-档案/A1-核心/muse.md`（下称 `[muse]`）：Muse 整体形态与用户评价。
- `channel-re/06-Muse-设置结构与审批分类.md`：设置侧栏 17 项与显示条件。
- `channel-re/muse-settings/*.js`（下称 `[settings]`）：Muse 前端设置弹窗抓包还原（压缩 JS，按偏移定位）。
- Familiar 自身 `.kiro/specs/personal-ai-muse/design.md`（下称 `[design]`）：authd/vault 的设计但未实现。

## 1 它是什么

Muse 设置里有一个独立的「Secure credentials store」/「Passwords」模块，设置 tab key = `vault`。

| 项 | 结论 | 证据 |
|---|---|---|
| 设置 tab | `vault`，桌面设置弹窗 `case "vault"` 返回 `HatchErrorBoundary`（surface = `SETTINGS_SECURE_STORAGE`） | `[settings]` fe_settings_dialog_39060k.js @14417；fe_mobile_menu_36708k.js @2463 |
| 组件与位置 | 设置第 7 项，tab key `vault`，总显示；内容组件 `HatchSecureStorageSettings`，props `{hasOnePassword, isMobile, onBack, onMobileChildNavigationChange}`；侧栏按钮 `HatchPasswordSettingsTabButton`。组件函数体不在已抓的 chunk 里，页面内部结构：未知 | `channel-re/06-Muse-设置结构与审批分类.md:31`；`[settings]` fe_settings_dialog_39060k.js @14845、@27241 |
| 标签文案 | 有 1Password 集成时 = 「Passwords」，否则 = 「Secure credentials store」 | `[settings]` fe_mobile_menu_36708k.js @2463：`Ri===!0?ea._("Passwords",...):ea._("Secure credentials store",...)`；`Ri` 来自 `useHatchOnePasswordPresenceQuery` |
| 图标 | `MetaIcon20ShieldLockOutline24IconSVG` | `[settings]` fe_mobile_menu_36708k.js @2463 |
| 分析事件 | `settings_vault_tab_time_spent` | `[settings]` fe_approval_labels_7170k.js @116470 |
| 用户口碑 | 称其为 "Secure Credentials to store passwords"，列为杀手锏功能 | `[muse]` 行 161：`The killer features are the Secure Credentials to store passwords… and the payment feature`（v8.1 5★） |
| 形态定位 | Muse 是本组里唯一「密码学层面不可替换模型」的产品（crypto-locked 第 5 档） | `[muse]` 行 12、273 |

## 2 存在哪

凭据分四层，后一层由前一层换出（这里是登录凭据分层；连接器凭据见 §4）：

| 层 | 凭据 | 证据 |
|---|---|---|
| L1 Meta 账号 | FRL access token（`frl_access_token`、`frl_account_id`） | `[macos]` §1.3 |
| L2 Meta AI | ABRA token（`abra_access_token` 等）；另有 `oidc_access_token` | `[macos]` §1.3 |
| L3 VM | `vmAuthToken` + `noiseNotaryToken` + `authTokenExpiresAt`、`gatewayUrl`、`vmName`、`vmId`；原生侧 `hatch_vm_sessions` | `[macos]` §1.3 |
| L4 CVM 数据钥 | Vesta recovery secret（32 B），由用户 6 位恢复 PIN 经 OPAQUE 取回；HKDF 派生每台 VM 的 `rvKey` | `[macos]` §1.3 |

本机 Keychain（macOS）存储位置：

| 位置 | 名 | 证据 |
|---|---|---|
| Keychain access group | `V9WTTPBFK9.com.meta.endo`（entitlement `keychain-access-groups`） | `[macos]` codesign |
| Keychain service | `com.meta.prototypes.endo.tokens`（及 `.migration`）；同组 account 键：`frl_access_token`、`frl_account_id`、`abra_*`、`hatch_vm_sessions`、`hatch_manual_token`、`native_credentials_v1`、`renewed_cookie_session_v1`、`oidc_access_token` | `[macos]` §1.3；account 键对应关系「按字符串邻接推断，未见赋值代码」 |
| Keychain service | `com.meta.hatchcvm.secret`，account 前缀 `hatch_cvm_secret_`（CVM 恢复密钥） | `[macos]` §1.3 |
| Keychain service | `com.meta.endo.remembered-device`（account `hatch_native_auth_device`）、`com.meta.endo.user-settings` | `[macos]` §1.3 |
| FB 共享库 service | `com.facebook.datr`、`com.meta.secure-token-store`、`com.facebook.fbkeychainstore` | `[macos]` §1.3 |
| 文件 | `~/Library/Application Support/com.meta.prototypes.endo.tokens/transaction.lock`（迁移锁） | `[macos]` ls（未读内容） |
| web 侧 | IndexedDB `hatch-cvm-credentials` / store `keys` / key `vesta-recovery-secret`（不可导出 HKDF CryptoKey）；localStorage `hatch:debug:device-id` | `[macos]` §1.3 |

关键：**连接器/动态凭据的本机落地键是 `native_credentials_v1`**（service `com.meta.prototypes.endo.tokens`，与登录 token 同 service 不同 account）。

## 3 输入界面

凭据捕获有多个页面（按分析事件名枚举）：

| 页面 | 事件名 | 证据 |
|---|---|---|
| 用户名/密码连接 | `password_connect_page_time_spent` | `[settings]` fe_approval_labels_7170k.js @114919 |
| API key 连接 | `api_key_connect_page_time_spent` | 同上 |
| OAuth 连接 | `oauth_connect_page_time_spent` | 同上 |
| 浏览器内凭据捕获 | `browser_credential_capture_page_time_spent` | 同上 |
| 开发者凭据页 | `developer_credentials_page_time_spent` | 同上 @112862 |

连接器协议图标表（说明有 SSH 概念）：

| 协议 | 图标 | 证据 |
|---|---|---|
| `protocol_ssh` | `MetaIcon20CodeOutline24IconSVG` | `[settings]` fe_connectors_tab_36860k.js @39203 |
| `protocol_email` | `MetaIcon20EnvelopeOutline24IconSVG` | 同上 |
| `protocol_mailbox` | `MetaIcon20EnvelopeOpenOutline24IconSVG` | 同上 |
| `protocol_database` | （同段，图标名未单独取证） | 同上 |

1Password 集成：`useHatchOnePasswordPresenceQuery` 返回 `hasOnePassword`、`targetKey`（`[settings]` fe_settings_dialog_39060k.js @4032、@14417）。即 Muse 的 vault 在检测到系统装了 1Password 时，把标签从「Secure credentials store」改成「Passwords」，并可能由 1Password 托管部分凭据（具体托管哪些未取证）。

输入框/表单的精确字段与控件：**未知**。压缩 JS 只暴露事件名与协议图标，未见表单字段定义；`credentials.capture(.external_provider.request/fulfill)` 的字段也标注 noiseOnly 未取证（`[macos]` §1.5）。

## 4 谁能读 / 怎么删

authd 服务（`service:authd`，`ServiceType AUTHD=3`）的全部 RPC 服务**第三方连接器**授权，不是用户登录：

| 方法 | 请求字段 | 证据 |
|---|---|---|
| `username_password_auth.callback` | `{provider, username, password, …extraFields, session_id?}` | `[macos]` §1.5 @10263105 |
| `api_key_auth.callback` | `{provider, key, session_id?}` | `[macos]` §1.5 @9948044 |
| `foa_auth.callback` POST `/api/foa_auth/callback` | `{provider: facebook\|instagram\|threads…, account_ids[], session_id?}` | `[macos]` §1.5 @10228721 |
| `oauth.callback` POST `/oauth/callback` | 未取证（只见路由） | `[macos]` §1.5 @1170429 |
| `credentials.register` / `list` / `delete` | 动态凭据，自定义名前缀 `custom.`；list 项 `{name, domains[]}` | `[macos]` §1.5 @9910768 |
| `credentials.catalog(.details/.update/.delete)` | 未取证（noiseOnly） | `[macos]` §1.5 |
| `credentials.capture(.external_provider.request/fulfill)` | 未取证（noiseOnly） | `[macos]` §1.5 |
| `custom_connectors.register/list/delete` | 未取证 | `[macos]` §1.5 |

`ServiceType` 枚举（`[macos]` §3.2）：

```
SERVICE_DAEMON=0 SENTINEL=1 VAULT=2 AUTHD=3 SSH_ACCESS=4
```

注意 `SSH_ACCESS=4` 是独立服务类型，但用途与字段未取证（未知）。

删除：
- `credentials.delete` 按 `custom.` 名前缀删动态凭据（`[macos]` §1.5）。
- 登出（`EndoAuth.LogoutService`）撤销本地连接器授权（`local connector grant(s) on logout`）、清 CVM secret（`[macos]` §1.4）。即登出会清掉连接器授权，但 native keychain 的 `native_credentials_v1` 条目是否一并清，未取证。

## 5 怎么同步

**未验证：缺逆向证据。** 没有找到连接器凭据在设备间同步的明确机制。Muse 同账号登录即绑同一 VM，VM 数据钥靠 Vesta recovery PIN 在新设备上重新取回（`[macos]` §2 设备配对）；但连接器凭据本身是否随 VM 同步、或只存本机，未见证据。1Password 集成存在时，跨设备同步可能走 1Password 自己的体系，不归 Muse 管。

## 6 Touch ID / 生物识别

**未验证：缺逆向证据。** 逆向档案里没找到凭据读取时强制 Touch ID（`LocalAuthentication`）的证据。Muse macOS 用 passkey（`ASAuthorizationController`）做登录，但凭据存储/读取是否走生物识别未见。

## 7 Familiar 现状与对照（本分支实现）

| 项 | Muse | Familiar 做法 | 文件 |
|---|---|---|---|
| 存储 | Keychain 分 service / account 存（§2） | 一台服务器一个用户一条：元数据存 UserDefaults `pam.vault.credentials`；密码存登录钥匙串 service `dev.yoli.pam.vault`、account `vault.<host:port:user>`；私钥只存路径 | `macos/Sources/PamMac/CredentialVault.swift` |
| 谁能读 | authd 管连接器凭据（§4） | 只有 Mac 本机进程；`list()` 不含密码，`load(id:)` 只给本机代用户 ssh 用；Web 桥只有 list/save/delete，拿不到明文 | `CredentialVault.swift`、`WebView.swift` vault.* |
| 输入界面 | 多个凭据捕获页（§3），字段未知 | 设置 › 密码页列出并二次确认删除（统一的密码输入组件没接进任何页面，已删） | `web/src/pages/Vault.tsx` |
| 删除 | `credentials.delete`；登出撤销授权（§4） | `delete(id:)` 同时删钥匙串和元数据；登出是否清凭据：不清（服务器密码与 Familiar 账号无关） | 同上 |
| 同步 | 未验证（§5） | 不同步：`kSecAttrSynchronizable=false`、`...ThisDeviceOnly`；不上传 Core、不走中继 | `CredentialVault.swift` |
| Touch ID | 未验证（§6） | 可选项 `CredentialVault.requireUserPresence`，默认关。未验证：缺 Muse 证据，且 ad-hoc 签名包上 `SecAccessControl(.userPresence)` 没实测 | `CredentialVault.swift` |
| 1Password | 有集成（§3） | 不做。未验证：缺托管范围证据 | — |

## 8 未验证与未知清单

- `credentials.capture(.external_provider.request/fulfill)` 字段：未知（noiseOnly）。
- `credentials.catalog(.details/.update/.delete)` 字段：未知（noiseOnly）。
- `custom_connectors.register/list/delete` 字段：未知。
- `oauth.callback` 请求字段：未知。
- 输入表单精确字段与控件：未知（只见事件名）。
- `native_credentials_v1` 条目的 JSON 结构：未知（按字符串邻接推断 account 键，未见赋值代码）。
- Touch ID / 生物识别读取凭据：未验证（缺逆向证据）。
- 凭据跨设备同步机制：未验证（缺逆向证据）。
- `ServiceType SSH_ACCESS=4` 的用途与字段：未知。
- 1Password 集成托管哪些凭据、如何托管：未验证（只见 `hasOnePassword`/`targetKey` 存在性查询）。
