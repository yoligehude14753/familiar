# 发版先装好再切换、能一键退回（T-139，方案 + 现成工具）

依据 R3-27：客户端不降级，出了问题修好后用更大的版本号前进。缺口 G-D34-01、02、03、09、10、13、26。

**状态**：本次只加了不接进发版链的工具 `ops/ota_manifest.py`（带测试），`core/scripts/deploy_core.sh`、`ops/release_ota.sh`、`ops/deploy_group.sh` 和仓库外的 `release_now.sh` 一行没改。发版期间正在用这几份，改顺序要主会话认可后在两版之间切，切回只要把调用改回去。

## 现在的顺序（deploy_core.sh）

1. `rsync --delete` 新代码到运行目录（:83）、`rsync --delete` 网页静态文件（:88）
2. 传安装包（固定名，原地替换，:95–110）
3. **换 OTA 清单**（:118）
4. `uv sync` 装依赖（:121–125）
5. 重启 pam-core（:162）→ health（:164）→ 冒烟（:172–184）

问题：清单在第 3 步就换了，后面任一步失败客户端已经开始升级到新版，而 Core 还是旧的或坏的（G-D34-01）；装依赖失败时停在「新代码 + 旧依赖 + 旧进程」（G-D34-03）；包是固定名，上一版的包被覆盖、退不回去（G-D34-02、10）；不比线上构建号（G-D34-09）；冒烟失败 deploy_group 整套再跑两遍、Core 多重启两次，最后也不回退（G-D34-26）；旧的懒加载静态文件被提前删（G-D34-13）。

## 改成

| 步 | 做什么 | 失败时 |
|---|---|---|
| 0 | `ops/ota_manifest.py check-build <新清单> https://<站点>/…/ota-manifest.json`：每个包 build 都大于线上 | 停，不动服务器 |
| 1 | 代码传到 `~/pam/releases/<sha8>/`（新目录，不碰运行目录），在新目录里 `uv sync --frozen`（`.venv` 从当前版 `cp -al` 硬链接起步，只补差） | 删新目录，线上不受影响 |
| 2 | 网页：`rsync` **不带** `--delete` 到 `web/dist/`，新旧懒加载文件并存；本次清单之外、超过 7 天的旧静态文件留给下次发版清 | 同上 |
| 3 | 安装包传成 `<key>-b<build>.<ext>`（`ota_manifest.py version-names` 在打包侧改名），上一版的包不动 | 同上 |
| 4 | `ln -sfn releases/<sha8> current`（运行目录换成软链），重启 pam-core 一次，health | 软链指回上一版、再重启一次，结束（不重跑整套） |
| 5 | 冒烟（smoke_entries.py） | 同 4：切回上一版代码，**不换清单** |
| 6 | `ota_manifest.py switch dist <新清单> --apply`：每个包在、大小和 sha256 对上才换，现在的清单留成 `ota-manifest.prev.json` | 清单没换，客户端不受影响；Core 已是新版，可留可退 |
| 7 | `ota_manifest.py prune dist --apply`：删掉两版清单都不用的包；`releases/` 只留当前和上一版 | 只告警 |

一键退回（上线后发现坏了）：`ln -sfn releases/<上一版> current && systemctl --user restart pam-core && ota_manifest.py rollback dist --apply`。客户端已经装上新版的不会降级（R3-27），只是没升的不再往新版升；修好后用更大的 build 发。库迁移只加不删列，旧代码读新库照常（见 D30 §2.12）。

deploy_group.sh：冒烟失败不再整套重跑，交给上面第 4、5 步退回后返回非零。

## 切换办法

1. 主会话认可后，把上面写进 `deploy_core.sh`（`PAM_DEPLOY_STAGED=1` 时走新顺序，默认旧顺序），先在 daheng 临时目录（`run_core_c.py s1` 那套）跑通一次。
2. 发版工具 `release_now.sh` 在 stage 之前加 `check-build`，在 switch 那步改调 `ota_manifest.py switch`；ROLLBACK.md 工具变更节记切回变量 `PAM_DEPLOY_STAGED=0`。
3. 跑两版稳定后把默认改成新顺序。
