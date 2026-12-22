# 配置档 B0：上游去掉对  的依赖

目标：公开构建所需的东西（构建配置、版本表、构建环境脚本）搬进上游自己的 `profiles/` 与 `scripts/lib/`，上游不再引用不在本仓库的 ``。包名、应用名、scheme 本批保持现值（B9 再换中性名）。

## 1. `` 引用盘点

按 `rg -n "(^|[^A-Za-z0-9_.-])"` 统计（排除 `profiles/out/`），分三类：

| 类别 | 含义 | B0 前 | B0 后 |
|---|---|---|---|
| 1 公开构建必需 | 构建脚本、版本表、构建配置读取、构建相关单测 | 77 | 10（全在 `config_table.json` 的说明文字里，不执行） |
| 2 CI / 发版 / 私有工具 | workflows、钩子、部署脚本、e2e、relay/site/cli、测私有工具的 core 用例 | 188 | 172 |
| 3 纯文档 / 源码注释 | `*.md`，以及注释里提到的运维脚本名 | 303（文档 246 + 注释 57） | 289（文档 239 + 注释 50） |
| 合计 | | 568 | 471 |

- 类 1 已清零可执行引用，`scripts/check_no_ops_refs.sh` 守住：它只查类 1 的路径清单（构建脚本、`.github`、`.githooks`、`profiles`、构建相关测试），干净退出 0。类 2、3 不查，等对应批次再清。
- 类 2 的 core 用例（`test_ops_scripts.py`、`test_move_module.py`、`test_ratchet_*`、`test_hotcfg_ops.py` 等）测的是私有工具，上游里会失败或跳过，属于预期。

## 2. 配置档

文件在 `profiles/`：`open.toml`、`official-cn.toml`、`official-global.toml`、`internal.toml`、`parallel.toml`（并行版，见 `profiles/schema.md`），字段说明见 `profiles/schema.md`。

- `python3 profiles/compile.py --profile <名>` 校验必填字段与 `@inject` 覆盖，产出 `profiles/out/<名>.json`（不含密钥）和 `.env`（含口令，权限 600）。`out/` 已在 `.gitignore`。
- 官方档与 internal 档的域名、中继、口令、包名一律写成 `@inject:<键>`，值由私有覆盖层提供：`$FAMILIAR_OVERLAY_DIR/profiles/inject.toml`、`<档>.inject.toml`，或环境变量 `FAMILIAR_INJECT_<键大写>`，优先级依次升高。`open` 档出现任何 `@inject` 即报错。
- 构建脚本都加了 `--profile <名>`（默认 `open`，也可用环境变量 `FAMILIAR_PROFILE`）：macOS `build_app.sh`、Android `-PpamProfile`、Windows `build_win.mjs`、web `vite.config.ts`。`open` 档的行为等同旧的 `--public`：没有官方入口，bootstrap 为空。
- 构建配置文件查找顺序：`FAMILIAR_ENV_FILE` > `$FAMILIAR_OVERLAY_DIR/secrets/familiar.env` > `profiles/out/<档>.env`。
- 从 `lib/` 搬到 `scripts/lib/` 的：`build_env.sh`、`build_env.mjs`、`variant_version.py`、`version_cases.json`、`changelog_section.sh`、`release_remote.sh`，另新增 `profile.sh`。搬的时候去掉了个人路径与主机名兜底。
- `variants.json` 的职责由配置档编译产物取代。`variant_version.py` 的版本表改读 `profiles/compile.py`；原来的 `--rc` 系列（治理版发版计数）属于私有发版流程，没有带过来。
- 测试夹具 `profiles/testdata/overlay/profiles/inject.toml` 用虚构值（`org.example.*`、`*.example.test`），让静态测试能编译官方档，不含真实值。

## 3. 因 ops 不在上游而暂停的 CI / 钩子步骤

没有新增任何 CI 步骤，只去掉依赖 `` 的步骤：

| 位置 | 原步骤 | 处理 |
|---|---|---|
| `web.yml` | `ci/check_lock_registry.sh package-lock.json` | 删除，待私有层提供后恢复 |
| `core.yml` | `ci/check_lock_registry.sh uv.lock ../diary/uv.lock` | 删除 |
| `core.yml` | `ci/check_ratchets.sh`（只减不增检查） | 删除 |
| `core.yml` | 触发路径里的 `release/tools/**`（push 与 changes 两处） | 删除 |
| `release.yml` | `../ops/package_core_src.sh` 打 `core-src.zip` 并上传 | 删除，Release 附件少一个（7 个变 6 个） |
| `.githooks/pre-push` | `verify_build.sh --quick core/web/macos` | 改成内联：core 跑 `compileall`，web 跑 `npm run build:zh`，macos 跑 `test_variant.sh`；android 原来就内联 |
| `release.yml` | `lib/changelog_section.sh` | 改指 `scripts/lib/changelog_section.sh`，功能不变 |

CI 里 macOS 与 Android 的构建默认走 `open` 档。

## 4. 已知问题（不是 B0 引入）

- Android：`strings_first_open.xml` 与 `global` 的 `strings*.xml` 里留有 `<OFFICIAL_SITE>` 等导出占位，直接放在 XML 里不合法，`mergeCnDebugResources` 会失败。需要在 B 系列里改成转义或改走配置档。
- `python3 -m pam.conf.config_table check` 报 `PAM_RELAY_JOIN_TOKEN` 默认值 `<RELAY_JOIN_TOKEN>` 不合格（只允许字母、数字、`._-`），导致 `test_config_table.py` 的 `test_table_is_self_consistent`、`test_cli_check_get_env` 失败。属于口令默认值的批次（B4）。
- Windows：`tsc --noEmit` 报 `node:zlib` 没有 `createZstdDecompress`（本机 `@types/node` 偏旧），与本批无关。`windows/test` 里 20 个用例失败：入口 / 更新站点 / 分享码类用例拿的是导出时清洗过的占位域名（`<OFFICIAL_SITE>` 等），`release.test.mjs` 的 `/join` 口令用例同样撞上 `<RELAY_JOIN_TOKEN>` 默认值。本批改的 `variant.test.mjs`、`version.test.mjs` 全过。
- core 全量 pytest：33 个测试文件在收集阶段就失败，因为它们读的 `ci/*.py`、`core/catalog/inspiration/**`（灵感库）不在上游。全量跑太慢，本批只跑了与改动相关的 `test_config_table.py`、`test_variant_version.py`、`test_version_format.py`。
- `test_version_format.py` 里依赖 `release_seq.sh`（发版序号脚本，私有层）的两处，脚本不在时跳过。
