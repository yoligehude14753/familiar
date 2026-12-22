# 自己装服务器的用户也能更新（T-142，N-D34-06）

## 谁算「自己装的」

`pam/datalife/selfupdate.py` 的 `why_off`：代码根（install_core.sh 的 `REPO_DIR`）有 `.pam-dist`（从安装包装的），且数据目录 `dist/` 没有 `ota-manifest.json`（不是发布方的服务器）。开发目录、git 装的、发布方的服务器都不查、不转。`policies/update.toml` 的 `enabled = false` 或 `public = []` 也关掉。

## Core 自己

- 内置作业 `heartbeat-self-update`（kind `self_update`，默认 `daily@05:20`）：去 `public` 里的站点依次取 `/v1/app/manifest?platform=core&channel=src`，要有 64 位 sha256、地址是 `/v1/app/<文件>.zip`，build 比本机（`BUILD_INFO.json` 的 `版本+build`）大才算新版。
- 有新版：在主聊天说一次（每个 build 一次，记在 kv `selfupdate.offered`），推送不标「卡在你身上」；设置 › 关于（Web、Mac、Windows 共用网页设置；Android 原生页）出「服务端有新版本 X」+「更新 Core」。
- 点了才更新：`update.core.apply` 读 `<数据目录>/install.json`（install_core.sh 装好时写，只有参数和 `PAM_UNIT` 等，不含配对码、claim、sudo 密码），跑 `install_core.sh <原参数> --update`，环境里 `PAM_DIST_URL` = 查到新版的那个站点。Core 跑在 systemd 单元里时用 `systemd-run --user --collect` 起一个临时单元，重启 pam-core 不会连带杀掉它；不在 systemd 下用新会话后台进程。日志 `<数据目录>/logs/self-update.log`。
- `--update` 只换新版：重新下载安装包（sha256 一致就不重下）、`uv sync`、重启、等 health；不改 config.toml、不重写模型来源、不向中继注册、不装云电脑依赖、不打印配对码。
- 状态：`updating` 期间每 5 秒问一次；Core 重启回来 build 到了就收掉；日志里有 `STEP:fail:` 或超过 `stale_min` 分钟没换上就是 `failed`，带原因。
- 旧安装没有 `install.json`：不猜参数，卡片和设置里给一行手动命令 `bash <REPO>/core/scripts/install_core.sh --data-dir <数据目录> --update`。

## 各端 App

各端照旧只问自己连着的 Core（`/v1/app/manifest`）。自己装的 Core 本机没有清单时，转去公开站点取同一个 platform/channel，`url` 写成公开站点的绝对地址（结果在内存留 `cache_s`）；Android、Mac 下载绝对地址时不带本机 Core 的令牌（Windows 本来就不带）。包的 sha256 和签名校验照旧在端上做（docs/design/update-authenticity.md）。
