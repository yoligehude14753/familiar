# 品牌命名：Familiar（唯一口径）

> 2026-12-04 起，产品名统一为 Familiar。旧名与旧标识符只存在一份数据里：
> `core/src/pam/data/pre_rename_identity.json`（迁移层 `core/src/pam/conf/pre_rename_migration.py`、
> 卸载清单生成器 `ops/ci/gen_identity_assets.py` 都从它读）。这份文档只写现在的真值 + 那份数据表的字段名，
> 不写旧名本身——写进来就等于把旧名又抄了一遍，`ops/ci/check_brand.py` 也会红。

改名的账目（重命名条数、变更文件数、增删行、`FAMILIAR_` 变量数、launchd label 数、scheme 注册点数、
各档 `@inject` 数）**一个字都不手抄**：下面这一块是生成物，由 `ops/ci/rename_ledger.py --write-docs`
从 git 与仓库现算后渲染，`--check-docs` 逐项与现算值比对——块内任何一项对不上就红（已接进
`ops/ci/check_ratchets.sh`）。口头口径：从改名起点（`eba9524d`，即品牌改名提交 `e1f2c241` 的父提交）
算到 HEAD；唯一真相是 `ops/ci/rename_ledger.json`，分支一动就
`python3 ops/ci/rename_ledger.py --write --write-docs` 把两份生成物一起刷新，别手改 JSON、更别手改块。
「生成时间」是写块那一刻的 UTC 墙钟，`--check-docs` 只校验它是 ISO-8601、不拿它比对现算值
（拿墙钟当判据，每次跑都必然不一致）。

<!-- rename-ledger:begin -->

> 本块由 `python3 ops/ci/rename_ledger.py --write-docs` 渲染，`--check-docs` 逐项比对；块内不要手改，改数字等于让文档撒谎。

| 项 | 值 |
|---|---|
| 重命名条数 | 168 |
| 变更文件 | 4431 |
| 新增行 | 240423 |
| 删除行 | 33203 |
| `FAMILIAR_` 变量 | 54 |
| launchd label | 4 |
| scheme 注册点 | 6 |
| `@inject` 合计 | 47 |
| `@inject` 分档 | internal 21 / official-cn 13 / official-global 13 / open 0 / parallel 0 |
| base 提交 | eba9524d |
| 生成时间 | 2026-12-15T18:55:08Z |
| 生成工具 | ops/ci/rename_ledger.py |

<!-- rename-ledger:end -->

## 三种写法

| 场景 | 写法 | 例子 |
|---|---|---|
| 用户可见文案、文档、注释里的产品名 | `Familiar` | `Familiar 服务器`、`Familiar's messages`、`Ask Familiar` |
| 标识符、路径、包名、域名、scheme、文件名 | `familiar` | `familiar.env`、`app.familiar.mac`、`familiar.yoliyoli.uk` |
| 环境变量、常量、口令前缀、发版附件 | `FAMILIAR` | 配置档 id 那一族环境变量、`FAMILIAR-XXXX-XXXX-XXXX-XXXX`、`Familiar-zh-<tag>.app.zip` |

中文文案里英文品牌与中文之间留一个空格：`Familiar 服务器`，不写 `Familiar服务器`。
所以治理版的产品名是 `Familiar 治理版`（有空格），不是连写。

## 身份真值：档 × 平台

下表是**现在的真值**，唯一来源是 `profiles/<档>.toml`。照抄可以，但必须与编译结果一致：

```bash
python3 profiles/compile.py --profile <档> --allow-missing-inject --get identity
```

「历史值」那一列只写**字段名**，值在 `core/src/pam/data/pre_rename_identity.json` 里；
改名前的用户机器靠这些字段被认出来、被迁移、被卸载干净。

### open（开源 / 自部署，不带官方入口）

| 平台 | 产品名 | 包名 / bundle id | 深链 scheme | 数据目录 | 服务标识 | 历史值来自 |
|---|---|---|---|---|---|---|
| macOS（zh） | `Familiar` | `dev.yoli.pam.mac` | `familiar` | `.pam-solo` | `uk.yoliyoli.pam-solo` | `mac_app_names` / `mac_bundle_ids` / `launchd_labels` / `url_schemes` / `data_dirs` |
| macOS（en） | `Familiar Global` | `dev.yoli.pam.mac.global` | `familiar` | `.pam-solo` | `uk.yoliyoli.pam-solo` | 同上 |
| Android（cn） | `Familiar` | `dev.yoli.pam` | `familiar` | — | `ota_channel=cn` | `android_app_ids` / `url_schemes` |
| Android（global） | `Familiar Global` | `dev.yoli.pam.global` | `familiar` | — | `ota_channel=global` | 同上 |
| Windows（zh / en） | `Familiar` | `com.yoliyoli.familiar` | `familiar` | `.pam-solo` | `nsis_guid=dc5d7196-…`、更新目录 `familiar-windows-updater` | `windows_app_ids` / `windows_updater_dirs` / `data_dirs` |

open 档的 `dev.yoli.pam.*` bundle id、`uk.yoliyoli.pam-solo` label 与 `com.yoliyoli.familiar` appId
是**沿用既有标识**（不是品牌名），所以 open 档一行里新旧写法并存：换个档才换实现。

### official-cn / official-global（官方两档）

| 平台 | 产品名 | 包名 / bundle id | 深链 scheme | 数据目录 | 服务标识 | 历史值来自 |
|---|---|---|---|---|---|---|
| macOS（official-cn） | `Familiar 正式版` | `app.familiar.mac` | `familiar-official` | `.familiar-official` | `app.familiar.core` | `mac_app_names` / `mac_bundle_ids` / `launchd_labels` / `url_schemes` / `data_dirs` |
| macOS（official-global） | `Familiar Official` | `app.familiar.mac.global` | `familiar-official-global` | `.familiar-official-global` | `app.familiar.core.global` | 同上 |
| Android（cn） | `Familiar` | `app.familiar.android` | `familiar-official` | — | `ota_channel=official-cn` | `android_app_ids` / `url_schemes` |
| Android（global） | `Familiar` | `app.familiar.android.global` | `familiar-official-global` | — | `ota_channel=official-global` | 同上 |
| Windows（official-cn） | `Familiar 正式版` | `app.familiar.windows` | `familiar-official` | `.familiar-official` | `nsis_guid=53b27023-…`、更新目录 `familiar-official-windows-updater` | `windows_app_ids` / `windows_updater_dirs` |
| Windows（official-global） | `Familiar Official` | `app.familiar.windows.global` | `familiar-official-global` | `.familiar-official-global` | `nsis_guid=5574c43a-…`、更新目录 `familiar-official-global-windows-updater` | 同上 |

两档的入口地址、登记口令、站点主机名都是 `@inject:<键>`，值由私有覆盖层
（`FAMILIAR_OVERLAY_DIR` + `profiles/<档>.inject.toml`）提供；`--check` 对缺 `@inject` fail-closed，
只有显式 `--allow-missing-inject` 才放行。

### internal（治理版，产物不进公开渠道）与 parallel

| 平台 | 产品名 | 包名 / bundle id | 深链 scheme | 数据目录 | 服务标识 | 历史值来自 |
|---|---|---|---|---|---|---|
| macOS（internal） | `Familiar 治理版` | `@inject:mac_gov_bundle_id` | `familiar-gov` | `.pam-gov` | `@inject:mac_gov_launchd_label` | `mac_app_names` / `mac_bundle_ids` / `launchd_labels` |
| Android（internal） | `Familiar 治理版` | `@inject:android_gov_app_id` | `familiar-gov` | — | `ota_channel=@inject:…` | `android_app_ids` / `url_schemes` |
| Windows（internal） | `Familiar 治理版` | `@inject:windows_gov_app_id` | `familiar-gov` | `.pam-gov` | `updater_dir=familiar-gov-windows-updater` | `windows_app_ids` / `windows_updater_dirs` |
| Windows（parallel） | `Familiar Parallel` | `org.example.familiar.par` | `familiar-par` | `.pam-par` | `updater_dir=familiar-par-windows-updater` | `windows_app_ids` / `windows_updater_dirs` |

parallel 只出 Windows 包（`mac` / `android` 两段不存在，`identity.bundle_id` 为 `null`），别照着别的档补。

### 安装命令与 npm 包名

安装 / 卸载 / 口令命令的唯一来源是 `cli/lib/install_command.mjs`（`PACKAGE_NAME`），
npm 包名 `@yoliyoli/familiar`，`cli/package.json` 与它一致，
发布门禁是 `python3 ops/ci/check_release_identity.py`（不带 `--offline` 时要问 registry）。
文案层面不许手抄：改了那个常量就 `python3 ops/ci/sync_install_copy.py --apply`。

### 深链 scheme 的注册点

一共 6 处（`rename_ledger.json` 的 `scheme_registration_points`，明细在 `detail.scheme_registration`）：

| 平台 | 文件 | 作用 |
|---|---|---|
| Android | `android/app/src/main/AndroidManifest.xml` | intent-filter 的 `${urlScheme}` 占位 |
| Android | `android/app/build.gradle.kts` | 每个变体填 `manifestPlaceholders["urlScheme"]` 与 `BuildConfig.URL_SCHEME` |
| macOS | `macos/Resources/Info.plist` | 模板默认值，打包时被覆盖 |
| macOS | `macos/scripts/build_app.sh` | `plutil` 按档写入 `CFBundleURLSchemes` |
| Windows | `windows/package.json` | electron-builder 的 `protocols`，安装时写注册表 |
| 站点 | `site/public/_site/identity.js` | `window.FAMILIAR_IDENTITY`（`ops/ci/gen_site_assets.py` 生成） |

任何一个注册点消失，`rename_ledger.py` 直接报错而不是少算一个——「注册点变少」不许静默通过。

## 守卫

- **品牌名**：`python3 ops/ci/check_brand.py`（`ops/ci/check_brand.sh` 只是转发，不是实现）。
  扫已跟踪文件的**内容与路径名**，覆盖大小写 / 全角 / 同形字 / 字母间插分隔符 / 百分号与实体编码 /
  base64 各解一层；二进制另计一档。fail-closed：git、I/O、白名单或别名表读不了都非 0。
  白名单 `ops/ci/brand_whitelist.json` 每条是**精确路径 + reason**（目录必须写 `dir/**`），
  条目指向的文件被删或改名就得一起删，否则门禁失败——不许拿目录前缀兜住一片。
  二进制与别名的债务记在 `ops/ci/brand_binary_baseline.json`，只减不增，只许 `--update` 收紧。
  已接 `.githooks/pre-push`：推 `main` 前全量跑，有命中就拒推。
- **改名账目**：`python3 ops/ci/rename_ledger.py --check`（接在 `ops/ci/check_ratchets.sh` 里）。
- **安装命令**：`python3 ops/ci/sync_install_copy.py --check`。
- **npm 身份**：`python3 ops/ci/check_release_identity.py`。

## 不动的东西（内部代号，与品牌无关）

`pam` 这套是工程代号，用户看不到，**不改**：
`core/src/pam/`、`PAM_*` 环境变量、`dev.yoli.pam.*` bundle id 与 keychain service、
`uk.yoliyoli.pam-*` launchd label、`pam-core.service`、`.pam-solo` / `.pam-official*` / `.pam-gov` / `.pam-par` 数据目录、
`pam.db`、`pam_secure` / `pam_plain`、`pam.*` localStorage 键。

对外命令不叫 `pam`，是 `npx @yoliyoli/familiar`（见上「安装命令与 npm 包名」）。

## 历史留档

旧名只在下面这些地方按原样保留，因为它们是历史事实或数据：
`CHANGELOG.md`（每版如实记着当版产品名）、`core/src/pam/data/pre_rename_identity.json`（历史标识符数据表）、
两份卸载清单 `core/src/pam/data/uninstall_manifest.json` 与 `cli/data/uninstall-manifest.json`（要删就得列出旧 App 名 / bundle id / label / 旧数据目录）、
`ops/rename_rollback.sh`（回滚步骤写的是要回滚到的旧域名本身）、`relay/share/wrangler.legacy.jsonc`、
`third_party/`、`.kiro/`、`docs/archive/`、`docs/reports/`，以及门禁自身（`ops/ci/check_brand.py`、
`ops/ci/brand_whitelist.json`、`ops/ci/brand_aliases.json`）。清单以 `ops/ci/brand_whitelist.json` 为准，改文件时条目要跟着改。
新增条目一律用新名。
