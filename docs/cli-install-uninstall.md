# 一句话安装与彻底删除（`npx @yoliyoli/familiar install` / `npx @yoliyoli/familiar uninstall`）

代码在 `cli/`（纯 Node ≥ 18，零依赖），用法见 `cli/README.md`。安装和删除对称：各一句话，删除默认删干净。

## 清单只有一份

`core/src/pam/data/uninstall_manifest.json` 是唯一的清理清单（每步：`id` / `group` / `op` / `platforms`，可选 `core`、`app_level`、`legacy`）。两个执行器读同一份：

- Node：`cli/lib/uninstall.mjs`（`npx @yoliyoli/familiar uninstall`，跑全部步骤）。
- Python：`core/src/pam/datalife/uninstall_exec.py`（App 里的 `machine.uninstall`：源码原样拼进清理进程的脚本，Core 和代码目录删掉后还能接着跑；跳过 `core`（在 Core 进程里先做完）、`app_level`（桌面 App 自己的东西）、`legacy` 三类步骤）。

改清单后跑 `node cli/scripts/sync-data.mjs` 同步 `cli/data/` 里的副本；`core/tests/test_uninstall_manifest.py` 和 `cli/test/misc.test.mjs` 守着一致。

## 清理内容

| 内容 | 位置 / 对象 | 平台 | 步骤 id |
|---|---|---|---|
| 撤销自己建的分享口令（先于删密钥） | 本机服务 `pam shares revoke-all`（回环 `/v1/local/cli`） | 全部 | `share-revoke` |
| 解除远程连接登记 | `POST {中继地址}/unclaim`，404 = 线上没部署，提示后跳过 | 全部 | `relay-unclaim` |
| 登录别的 Familiar 服务的退出 | 接口缺失，待补，只提示 | 全部 | `device-logout` |
| 后台服务 | launchd `uk.yoliyoli.pam-solo` / `pam-core`；systemd `pam-core(-own).service`、`familiar-backup.timer`；Windows 守护与防睡眠进程；caffeinate | 各平台 | `mac-launchd` `mac-kill` `linux-systemd` `linux-kill` `win-kill` |
| 占着端口 18820 的 Familiar 进程 | 命令行像 Familiar 才结束 | 全部 | `port-holder` |
| linger | 没有别的用户服务在用才关 | Linux | `linux-linger` |
| `familiar://` 登记、开机自启、登录项 | LaunchServices；`HKCU\Software\Classes\familiar`；`HKCU\...\Run` 两项 | Mac / Windows | `mac-lsregister` `win-protocol` `win-autostart` |
| 登录信息 | 钥匙串 `dev.yoli.pam.*`、`defaults`、系统授权；Windows 凭据管理器 | Mac / Windows | `mac-keychain` `mac-defaults` `mac-tcc` `win-credman` |
| uv | 仅当安装脚本留下标记 `uv-installed-by-familiar` | Mac / Linux | `uv-by-familiar` |
| Familiar 自己装的模型引擎（Strata） | 仅当 `~/.local/share/strata`（Windows `${LOCALAPPDATA}/Strata`）里有 `familiar-install.json` 标记：launchd `uk.yoliyoli.pam-engine`、systemd `strata.service`（单元文件里要有「Familiar 自动安装」字样）、Windows 登录项 `com.yoliyoli.familiar.engine` | 各平台 | `engine-by-familiar` |
| 数据 | `~/.pam-solo`、`~/.pam-own`、旧版 `~/.pam`（像 Familiar 数据才删）、`%APPDATA%\Familiar`、`~/Library/{Application Support,Caches,Logs,HTTPStorages,WebKit,Saved Application State}/…` | 各平台 | `data-dirs` `data-legacy` `app-userdata` `mac-app-data` `win-profile-data` |
| 每日冷备 | `~/pam-backups`、`~/.local/share/familiar`（`backup_daily.py` 写入的位置，已不含登录凭据表） | Mac / Linux | `backups` |
| 程序 | `/Applications/Familiar*.app`（要含 `dev.yoli.pam`）、Windows 卸载程序和安装目录、代码目录 `~/pam-own*` | 各平台 | `mac-app` `win-uninstaller` `win-app-dir` `code-dirs` |
| 安装残留 | `/tmp/pam_install.sh`、`pam-uninstall-*.py`、`familiar-install-*`、`Familiar-Setup.exe` | 各平台 | `installer-leftovers` `win-installer-leftovers` |

`--keep-data` 跳过 `identity`（登录信息、登记、分享、退出登录）和 `storage`（数据、冷备）两组。`--fresh` 重装在 Mac / Windows 上只清 `service`、`program`、`leftover`。

## 安全闸

家目录、它的上级、根目录、过短的路径一律拒绝；符号链接只删链接不跟进去；`.app` 必须带 Familiar 的 bundle id；旧版 `~/.pam` 必须像 Familiar 数据；结束进程前核对命令行；中继地址按 命令行参数 > 环境变量 `PAM_RELAY_URL` > 用户设置 > `config.toml` > 内置默认 解析，安装和卸载读同一个来源。

## 验证

```
node --test cli/test/*.test.mjs                 # 假 HOME、假命令、假服务，PATH 里没有的命令一律「找不到」
bash release/tools/remote_test.sh core      # core 测试在 备用服务器 上跑（REMOTE_PYTEST_FILES 指定文件）
```
