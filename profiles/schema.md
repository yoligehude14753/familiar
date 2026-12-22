# 配置档（profile）

一个「档」决定一个发版包的标识、入口与行为开关。上游（本仓库）只放档的骨架；官方值由私有覆盖层注入，上游里不出现真实域名、口令、官方包名。本批（B0）只做标识类与入口类，权限 / 数据源 / 主动消息等默认值集见后续批次。

## 五个档

| 档 | 用途 | `@inject` |
|---|---|---|
| `open` | 开源 / 自部署：无官方入口、无口令、无更新源；变体 zh / en | **不允许有** |
| `official-cn` | 官方国内版（zh / cn） | 入口、口令、各端标识 |
| `official-global` | 官方海外版（en / global） | 同上 |
| `internal` | 内部治理版（原 gov）：行为开关保持原值 | 入口、口令、各端标识 |
| `parallel` | 并行版：与已装的正式版同机共存、互不覆盖；标识全独立，版本号是正式版基础号加 `-par.N` 后缀 | **不允许有**（目前只有 Windows 段） |

## 文件与产物

- 输入：`profiles/<档>.toml`
- 编译：`python3 profiles/compile.py --profile <档>`（Python ≥ 3.11，仅标准库）
- 输出（`profiles/out/`，不入库）：`<档>.json`（各端构建脚本读）、`<档>.env`（构建配置文件，familiar.env 写法，含口令，权限 600）
- 校验：`python3 profiles/compile.py --check --all`（不写文件；判三件事：结构、跨档身份唯一性、`@inject` 是否补齐）。缺 `@inject` 即非 0——和真正打包同一个口径；唯一放行开关是 `--allow-missing-inject`（端上静态测试与本地预览用，构建 / 发版脚本不带）。
- 单档（`--profile <档>`）不判跨档唯一性：冲突要全集才成立。

## 字段

顶层：`schema`（=1）、`id`（与文件名一致）、`description`。

`[network]`（必须恰好这些键；值为空串 = 不设，用配置表默认值）：

| 键 | 对应配置表变量 |
|---|---|
| `site_url` `relay_url` `relay_backup_urls` `share_relay_url` `free_compute_relay_url` `dist_urls` `inspiration_url` `mcp_catalog_url` `update_sites` | `PAM_SITE_URL` `PAM_RELAY_URL` `PAM_RELAY_BACKUP_URLS` `PAM_SHARE_RELAY_URL` `PAM_FREE_COMPUTE_RELAY_URL` `PAM_DIST_URL` `PAM_INSPIRATION_URL` `PAM_MCP_CATALOG_URL` `PAM_UPDATE_SITES` |
| `relay_join_token` | `PAM_RELAY_JOIN_TOKEN`（口令，只进 `.env`，不进 `.json`） |
| `bootstrap` | 构建选项 `PAM_BOOTSTRAP`（出厂入口种子，不进 familiar.env）；`open` 恒空 |

`[mac.<zh|en|gov>]`：`app_name bundle_id locale data_dir launchd_label port url_scheme support_dir ota_channel`；可选布尔 `engine_autosetup relay_auto`（写了才下发给本机核）。

`[android]`：`base_app_id`（各渠道 `app_id` 必须以它开头，后缀＝渠道差异）；`[android.<cn|global|gov>]`：`app_id label url_scheme site_host ota_channel`。

`[windows.<zh|en|gov>]`：`product_name exe_name app_id nsis_guid installer data_dir port url_scheme updater_dir ota_channel`；可选布尔 `engine_autosetup relay_auto public_update`。

`[version_base]` / `[version_suffix]`：变体名 → 字符串（只有 `internal` 的 gov 用）。

某个端不需要的变体直接不写（`open` 有 zh/en，`official-cn` 只有 zh/cn，`internal` 只有 gov）；构建脚本请求没写的变体会报错，不回落成别的变体（治理版漏传 `--profile` 会拿 open 的 zh 身份，所以 `ops/gov_build.sh` 显式写 `--profile internal`）。

## 输出里的 `identity` 段（C1 契约）

`<档>.json` 里的 `identity` 是这一档身份的唯一读出点，各端构建脚本、清单 / assetlinks 生成器都读它，不各自去档里翻字段：

```json
"identity": {"profile": "official-cn", "display_name": "Familiar 正式版", "app_name": "Familiar 正式版",
  "bundle_id": "app.familiar.mac", "data_dir": ".familiar-official", "launchd_label": "app.familiar.core",
  "port": 18870, "url_scheme": "familiar-official", "support_dir": "FamiliarOfficial",
  "android_app_id": "app.familiar.android", "windows_app_id": "app.familiar.windows",
  "updater_dir": "familiar-official-windows-updater", "ota_channel": "official-zh",
  "variants": {"mac": ["zh"], "android": ["cn"], "windows": ["zh"]}}
```

- 顶层值按 `mac` → `windows` → `android` 取该档真实存在的端，该端取「代表变体」：多语言档优先 `zh`（`open` 的 zh / en 是同一产品的两种语言），没有 `zh` 取档里写的第一个变体（`official-global` 取 en，`internal` 取 gov）。
- 某端不存在时对应字段是 `null`（`parallel` 只有 Windows 段：`bundle_id` / `launchd_label` / `support_dir` 为 `null`）。形状固定，消费者不用判键是否存在。
- `display_name` 就是顶层那端的 app 名，不另立字段：多一份手写副本就多一处会漂的第二真相。
- `variants` 只列该档真实存在的变体（`android.base_app_id` 不是变体，不列）。
- 未补全的 `@inject` 原样保留成 `"@inject:<键名>"`，同时由 `pending_inject` 列出，不猜值。

### 跨档唯一性（`--check --all`）

同一 `(平台, 变体)` 上这些字段跨档必须唯一，重复即报错——它们决定构建机上的产物路径与用户机上的安装位置 / 后台服务：

| 端 | 字段 | 为什么 |
|---|---|---|
| `mac` | `app_name` `bundle_id` `launchd_label` `data_dir` `url_scheme` `port` | `.app` 目录名、系统里的产品标识、后台服务、数据与配置、深链注册、本机核端口 |
| `windows` | `product_name` `app_id` `data_dir` `url_scheme` `port` | 安装目录与快捷方式、产品标识、数据与配置、深链注册、本机核端口 |
| `android` | `app_id` `url_scheme` | 包名、深链注册 |

不算身份、因此不参与比较的：`android.label`（图标下的文字）、`windows.exe_name` / `installer`（目录内文件名与产物名，产物路径由打包脚本按档分目录）。未补全的 `@inject` 不参与比较（真值未知，比出来的是假冲突），没补全由退出码拦住。

## `@inject:<键名>`

- 占位只允许 `"@inject:<键名>"`（键名小写字母、数字、下划线）；别的写法编译报错。
- 键名清单：`network` 里每个键同名（如 `site_url`）；标识类为 `<端>_<变体>_<字段>`（如 `mac_zh_bundle_id`、`windows_gov_nsis_guid`、`android_cn_ota_channel`）；另有 `android_base_app_id`。
- 提供方式（后者覆盖前者）：
  1. `$FAMILIAR_OVERLAY_DIR/profiles/inject.toml`：所有档共用的键
  2. `$FAMILIAR_OVERLAY_DIR/profiles/<档>.inject.toml`：本档的键；出现本档没声明的键直接报错（覆盖层只补洞、不加东西）
  3. 环境变量 `FAMILIAR_INJECT_<键名大写>`
- 值可为空串（视为「已提供，但不设」，如不需要的 `inspiration_url`）。`port` 类键的环境变量值自动转整数。
- 覆盖层不能改上游已写定的值；`open` 档出现任何 `@inject` 即失败；官方档 / internal 缺任何一个 `@inject` 时 `compile` 与 `--check` 都失败，只有显式 `--allow-missing-inject` 放行（缺的键原样留在结果里，`complete=false`，同时由 `pending_inject` 列出）。
- `profiles/out/*.env` 含口令，已被 `.gitignore`（`*.env`、`profiles/out/`）挡住，不要手动提交。

## 发布脚本的输入

`PAM_PUBLIC_BASE`（公开安装包的网络前缀，默认 `${PAM_SITE_URL}/v1/app`）只由私有覆盖层里的发布脚本读取，
上游不上传安装包，也不编译进任何档；配置表登记它是为了让下载页地址与 `site_url` 保持同一来源。

## Core 更新身份

`[core] ota_channel` 是 Core 安装包的 manifest 渠道，编译后写入 `BUILD_INFO.json.core_update_channel`。`open` 使用旧 `src`；其他档必须使用独立渠道，空串表示停用独立 Core 安装与更新。正式档分别为 `official-cn` 和 `official-global`，不回落 `src`。

升级以已安装包的 `profile_id` 与 `core_update_channel` 为准；安装脚本在替换源码前核对下载包的两个字段。旧正式包（ser.1）缺渠道元数据，先通过对应正式桌面安装包覆盖升级；不按目录名猜测渠道。
