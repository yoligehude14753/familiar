# 发版流程（历史记录）

> **0.5.0 起发版以 `ops/RELEASE_HOWTO.md` 为准**：源仓库 gitee Familiar147 的 `main`，唯一入口 `release_daheng_build.sh`，测试只在 daheng 跑、不接 CI。
> 本文件下文（`release/0.3.9.3-fixes` 发布线、合并员、`rel-wait` / `rel-one` 自动链、iPhone TestFlight、GitHub Release）全部是 0.3.9.x 时代的**历史流程，已停用**，只作查阅，不要照着做。仍有效的只有：发版闸门「哪些拦、哪些不拦」的思路，以及 `tools/` 快照与正本的同步规则。

GitHub main + PR + `scripts/release.sh` 打 tag 那套也已不用（旧 GitHub 仓已归档只读，见文末「GitHub 那套」）。

本目录 `tools/`、`chain/`、`merger/` 是**快照**：正在跑的那份在仓库外（下表「正本」），发版期间随时可能被改。仓库里这份只用来看、比对和留历史，不从这里直接跑，也不往回拷。
同步：`ops/release/sync.sh --check` 列出不一致的文件，`--pull` 把正本拷进来再照常提交。

| 快照 | 正本 | 内容 |
|---|---|---|
| `tools/` | `~/Documents/pam-muse-ref/tools/` | post_release_checks（发版后检查）、release_now、release_daheng_build、release_guard、release_rollback、full_pytest、remote_test、deploy_stage/pull、OTA 上传、known_flaky、旧的 merge_gate/merge_queue/enqueue 队列及 LaunchAgent |
| `chain/` | `~/.cache/rel-{wait,one,loop}.sh` | （已停用）连续发版守候：看到「可发」行就自动发 |
| `merger/` | 合并员本机 `/tmp/{mg,pushd}.sh`、`/tmp/{clboth,cldedup}.py`，记录目录的 `cl0393.py`、`ready0393.sh`、`watch0393.sh` | （已停用）合分支、CHANGELOG 冲突两边都留并去重、送 daheng |
| `merger/daheng/` | daheng `~/pam-merge0393/{run_core,run_android,run_web,run_win,chain-full}.sh` | （已停用）合并员的整批检查 |

下文「记录目录」= `~/Documents/pam-muse-ref/status/batch-release/`，「progress」= 记录目录下 `progress-0.3.9.3.txt`。

## 分支（历史，0.5.0 起改为从 Familiar147 `main` 开分支，见 AGENTS.md）

- 发布线（已停用）：gitee `release/0.3.9.3-fixes`。各会话从它最新开自己的分支（`claude/<名>` 或 `codex/<名>`），一个分支一个 worktree `~/Documents/pam-wt-<名>`。
- 不强推、不改写共享历史；开发会话不直接推发布线。

## 角色与谁跑什么测试（历史，合并员与自动发版链已停用）

| 角色 | 做什么 | 跑什么测试 | 不做什么 |
|---|---|---|---|
| 开发会话 | 在自己分支改；推之前先合发布线最新；推 gitee；在 progress 写就绪行（分支 @ 40 位 SHA、包含哪些工作项、测了什么） | 只跑相关测试和 `compileall`；Android 只在 daheng 跑（`mkdir ~/pam-android-verify.lock` 排队，`-PpamBuild` 按提交时间推导） | 本机不跑 gradle、不跑 Core 全量 |
| 合并员 | 在合并 worktree（`~/Documents/pam-wt-0393fixes`）按就绪行逐个合（`merger/mg.sh`），CHANGELOG 冲突两边都留（`clboth.py` + `cldedup.py`）；`pushd.sh <sha>` 送 daheng；整批检查过了写 verified json、notes、「可发」行 | daheng 整批检查（下节）；改了 `macos/` 时本机跑 `macos/scripts/test_*.sh` 和 `ops/test_release_seq.sh` | 不合没有就绪行的 SHA；不和别的合并员共用 worktree |
| 主会话 | 定每版带哪几块；挂 `chain/rel-wait.sh`；出事时停发、重发；必要时往发布线补只改测试的提交 | 不重复跑合并员跑过的 | 不经用户同意不重启共享机器 |
| 自动发版 | `rel-wait` → `rel-one` → `release_daheng_build.sh` → `release_now.sh`：打包、部署、换 OTA、记账 | verified json 可用时只跑哨兵（约 20 秒），否则在 daheng 跑 Core 全量 | 不判断该不该发 |
| 验收会话 | 上线后按本版内容验，结果写 MVP-GOAL-TRACKER.md，问题写 bugs-0.3.9.3.md | 实机验收 | 不改产品代码 |

推发布线时 `.githooks/pre-push` 不跑编译检查（只在推 main 时跑），所以**合并员在 daheng 的整批检查是发布线唯一的编译闸门**。

## 发版闸门：哪些拦、哪些不拦

用户要求「发版前轻、重的放发版后、加速」。现行分两层：

| | 内容 | 失败时 |
|---|---|---|
| **发版前·拦** | Core 全量 pytest（`chain-full.sh` 默认 `gate` 模式；发版时按 verified json 24 小时规则，满足只跑哨兵，否则 daheng 现跑）；`release_daheng_build.sh plan/build` 的**编译打包**（Android cn/global APK、web build:zh/en、Windows zh/en 包，含 build 号、MZ 头校验）；`release_now.sh` 的 build-ota、dup-routes、android-launch、Mac 验收；上线后 health 不过自动回退 | 不发；health 坏自动回退 |
| **发版后·不拦** | Android 单测、web tsc/单测/截图、Windows `npm test`、视觉回归 VA：`rel-one.sh` 在 RELEASED 之后起 `post_release_checks.sh`（`screen -dmS post<N>`），在 daheng 以 `chain-full.sh <pN> <VA> 1 post` 并行跑；`PAM_POST_CHECKS=0` 可关 | 结果写 progress：全过写「【发版后检查】…全过」，失败写「【发版后检查·失败】…」。**不自动回滚、不改线上**，只报告；主会话/合并员判断：测试本身的问题补修进下一版，真缺陷才按「回退」一节处理 |
| 上线后验证·不拦 | 站点部署、公开文档、国内镜像 mirror-check、smoke-online（只记 RELEASE_WARNS）；iPhone TestFlight | 只报告 |

与仓库规则 AGENTS.md 的关系：AGENTS.md 里 `ops/release_ota.sh` 先跑 `ops/verify_build.sh --quick core android`（compileall + Android 编译打包 + APK 校验）是 GitHub/OTA 那条路的闸门，编译打包这一层没有删，只是 gitee 发版现在由 `release_daheng_build.sh` 负责；删的只是「发版前跑 Android/web/Windows 单测和 VA」。
VA 只在上一版..本版动了 `web/` 时跑。daheng 上同一时间 `android/web/win/core.lock` 被占用（别的整批检查在跑）时，发版后检查会等锁空闲（最多 40 分钟）再切到本版 SHA。

## daheng 整批检查（合并员）

合并员每批一个标签 bN，在 daheng `~/pam-merge0393/` 起 `bash chain-full.sh <bN> <VA> <WIN> [gate|post|all]`（默认 `gate`：只跑 Core；`post`：只跑下表后四项；`all`：全跑，需要整批严查时用）。启动一律放后台时用 `screen -dmS`，不用 `nohup setsid`（见下「启动方式」）。`all`/`post` 并行跑：

每个 run_*.sh 各持一把 flock，通过时把 HEAD sha 写进 `~/pam-merge0393/PASSED-<端>`，日志在 `logs/<端>-<bN>.log`，全部结束写 `logs/<bN>.done`。

| 脚本 | 内容 | 判过 |
|---|---|---|
| `run_core.sh` | Core 全量 pytest（`ulimit -n 8192`，默认 32 进程，`--dist loadfile`） | `PASSED-core`；没写时看日志：失败只许在 `tools/known_flaky.txt` 里，其他失败复跑一次过了记 rerun_passed |
| `run_android.sh` | `testCnDebugUnitTest` + `assembleCnDebug` + `assembleGlobalDebug` | `PASSED-android` |
| `run_web.sh` | tsc、单测 run_all、`build:zh` / `build:en`，必要时 desktop-shot / layout-shot | `PASSED-web` |
| `run_win.sh`（WIN=1 时） | `npm test`、zh/en 两个 exe，校验 build 号和 MZ 头 | `PASSED-win` |
| visual_all（VA=1 时） | 网页视觉回归，只在改了网页 UI 时跑 | `logs/va-<bN>.log` 末尾 `VA rc=0` |

全过后合并员写：

1. `~/Documents/pam-muse-ref/status/verified/<完整sha>.json`：`sha`、`at`、`by`、`scope:"all"`、`where:"daheng"`、`clean:true`、`passed`、`failed`、`rerun_passed`、`log`。日志只放那一次全量的原始输出，**不往日志末尾追加任何含「N passed」的行**，否则发版判 json 不完整改跑全量。
2. `记录目录/notes-0.3.9.N.txt`：一段面向用户的话，作为 OTA 更新说明（句内别用「；」）。用词对着 `docs/design/glossary.md`，写完先跑 `python3 core/tests/glossary_scan.py --notes <这个文件>`，命中禁用词（Core、中继、token、接管……）就改。
3. progress 里一行 `0.3.9.N 可发 = <40 位小写 SHA>`。

发版只认这份 json（`tools/full_pytest.sh` 的 verified_ok）：sha 相同、`clean` 且 `scope:"all"`、failed 全在 known_flaky、passed ≥ 3000、日志最后一个「N passed」等于 json、`at` 在 24 小时内。满足时只跑哨兵（`merge_gate.sh` 里的 CORE_CONTRACT_TESTS），否则在 daheng 现跑全量，最多 10 条失败复跑一次过了标 flaky 放行。

快速版（用户点名要快发时）：合并员只跑 compileall 和相关测试，不写 verified json，发版时 daheng 自己跑 Core 全量（约 2～3 分钟）。测试本身坏了（例如依赖真实时钟）不拦发版：补一个只改测试的提交，或靠 known_flaky / 复跑放行。

## 发版

- **启动方式（硬约定）**：macOS 没有 `setsid`，`nohup ... &` 起的发版进程会随调用它的 shell 的进程组被回收（0.3.9.75 实测：进程中途消失、`rel-chain.lock` 残留）。**一律 `screen -dmS <名> bash ...`**；`rel-one.sh` 若发现自己不在 screen 里（`$STY` 为空）会自动用 `screen -dmS relone<N>` 重起并退出（`PAM_NO_SCREEN=1` 可关）。release_kick / merge_queue / release_guard 走 launchd 或 `perl setpgrp`，不经 `rel-one`，不受影响。
- **锁**：`~/.cache/rel-chain.lock` 是目录，里面 `pid` 文件记持有者；再起时 pid 不存活就自动清锁重拿（日志写「发现过期锁」），存活才退出「已有发版在跑」。
- 自动：`screen -dmS relwaitNN bash ~/.cache/rel-wait.sh <MIN> <上一版SHA> <上一版版本号>`，每 30 秒看一次 progress，90 分钟内没等到就退出。等到后执行 `rel-one.sh 0.3.9.<N> <sha> <上一版SHA> <上一版版本号> <MIN>`。
- 手动重发：`screen -dmS relNN bash ~/.cache/rel-one.sh 0.3.9.N <SHA> <上一版SHA> <上一版版本号> <FROM>`。
- rel-one：拿 `~/.cache/rel-chain.lock` → 拼 notes → `release_daheng_build.sh plan`（≤6 次）/`build`（≤3 次）→ `launch` + `accept`（≤3 次，本机 Mac 验收 codesign、版本号、45 秒不闪退）→ `verify`（线上 manifest 每个包都在、字节数一致，health 的 core/web sha 等于发版 SHA）→ `restore` → 记 ROLLBACK.md、release-schedule.md、`.last_released`，在 progress 写「已上线」。
- release_now 的步骤：full-pytest → build-ota → dup-routes → android-launch → Mac 验收回执 → stage → switch → deploy（每版只重启一次 pam-core）→ core-health → site-deploy → site-docs → mirror-check → install-mac → smoke-online → `RELEASED`。**镜像预热**：DRY_RUN 判断之后、部署之前就起后台循环（`MIRROR_WARM=0` 关，`MIRROR_WARM_TRIES` 默认 160×15s≈40 分钟），包在源站上线前探测失败无副作用（nginx 只缓存 200），上线后立即开始回源；**不等它**（0.3.9.78 教训：等预热让 15 分钟变 26 分钟）。**mirror-check 改后台**：RELEASED 在 smoke-online 之后就打印，`tools/mirror_check_bg.sh <版本> <SHA>` 在 `screen mirror-<patch>` 里继续核对（窗口 `MIRROR_WINDOW_S` 默认 2400s、`MIRROR_RETRY_SLEEP` 默认 30s），结果写 progress 与 `/tmp/pam-mirror-final-<版本>.txt`，失败只报警并给一行补救命令，不拦 RELEASED；`MIRROR_BG=0` 恢复同步检查。注意镜像 nginx 对同一 IP 限 2 个并发（`limit_conn dl_ip 2`），冷缓存回源期间探测会 503，属正常，重试即可。**不改线上限速**：见下「镜像回源限速评估」。health 不过自动回退；网站、国内下载口（mirror-check：manifest 里每个带 mirror 的包 Range 0-0，要 200/206 且总长 == size，`ops/mirror_probe.py check`）和冒烟的问题只记 RELEASE_WARNS。`ops/release/tools/` 是快照，正本在 `~/Documents/pam-muse-ref/tools/`，改了快照要同步正本。
- OTA manifest 最后传，只有它列的每个包远端都已在、大小一致才换，先传临时名再 mv。
- 发版期间（`status/RELEASE_FREEZE.md` 存在时）本机别的会话不跑 Gradle、swiftc、全量 pytest；只用 daheng，不碰 heyi；不用 GPU。

## 回退

- 完整回退（Core、网页、OTA 都回到上一版）：`RELEASE_REF=<上一版SHA> FORCE=1 bash ~/Documents/pam-muse-ref/tools/release_now.sh`。每版的具体命令写在 `记录目录/ROLLBACK.md` 那一节。
- 只回退 Core + 网页：`tools/release_rollback.sh <host> <上一版> <当前> "<原因>"`，先 `DRY_RUN=1` 看一遍。
- 没确认线上真坏不回退；回退后在 progress 写一行。发版工具自身的改动在 ROLLBACK.md 工具变更节写了切回变量（`PAM_APK_BUILD=local`、`PAM_WIN_BUILD=local`、`PAM_MAC_PRECOMPILE=0`、`FULL_PYTEST_REUSE=0`）和备份目录。

## Android 构建四条不变量（仍有效）

1. `-PpamBuild` 由 HEAD 提交时间推导：`($(git log -1 --format=%ct) - 1767225600) / 60`，不传就回落到当前分钟，整条编译链全量重跑。
2. `gradle.properties` 保留 `org.gradle.caching=true`；gradlew 不加 `--no-daemon`。
3. 单测只跑 `testCnDebugUnitTest`，两个渠道都打包。
4. APK 逐个上传，先比远端同名文件字节数，一致就跳过。

## GitHub 那套（不再用，留作备用）

`scripts/release.sh`、`.github/workflows/*.yml` 和 `ops/ci/` 的自托管 runner 现在都不在发版路径上。若哪天要用 GitHub Release 发一次，`release.yml` 中途失败这样收尾：

1. `check` 建的是 draft release，且已存在就跳过（幂等），所以**不要删 tag、不要删 draft**，直接在 Actions 里 Re-run failed jobs。
2. web / android / macos 三个上传 job 都带 `--clobber`，android 还会先比远端同名附件字节数、一致就跳过，重跑不会重复传大包。
3. `publish` 只等 web / android / macos（不等 core），核对附件正好 7 个才 `gh release edit <tag> --draft=false`。附件齐了但 publish 没跑（排队失败、被跳过），手动核对：`gh release view <tag> --json assets --jq '.assets|length'` 为 7 后执行 `gh release edit <tag> --draft=false`。
4. 附件数不是 7：`gh release view <tag> --json assets --jq '.assets[]|"\(.name) \(.size)"'` 看缺哪个，只重跑那一端的 job；有 0 字节或名字不对的附件用 `gh release delete-asset <tag> <name>` 删掉再重跑。
5. core job 红了不影响附件，但要照常查清；它不拦 publish。

## 镜像回源限速评估（0.3.9.78 后，只写方案、未改线上）

- 现状（阿里云 59.110.42.197 的 `/etc/familiar-dl/nginx.conf`，由 `ops/public_cn_dl.sh` 生成）：`proxy_limit_rate 160k`（回源）、`limit_rate 1024k`（对客户端，本机除外）、`limit_conn dl_all 3 / dl_ip 2`、`proxy_cache_lock 30m`；缓存 600m，已 578M。回源经反向隧道（127.0.0.1:18821）连 daheng，上行带宽也被 Core 中继共用。
- 为什么没动：不知道隧道/daheng 上行实际余量，放宽可能挤占中继流量；缓存已近 `max_size`，新版 111MB 包进来会淘汰旧包，放宽还会让淘汰更快。这些风险我无法在线下证明无副作用。
- 方案（需要时由人批准）：先量一次 daheng→阿里云隧道吞吐；若余量足，在 `public_cn_dl.sh` 把 `proxy_limit_rate` 参数化（如 `FAMILIAR_DL_PROXY_RATE`，默认 160k），发版窗口临时调到 400–600k，`nginx -s reload`（不断连），发版后恢复。回滚：重跑 `ops/public_cn_dl.sh --apply`（回到文件里的 160k）；紧急时把 `/etc/familiar-dl/nginx.conf` 改回 `proxy_limit_rate 160k` 再 `nginx -c /etc/familiar-dl/nginx.conf -s reload`。
- 另一个更安全的省时办法：同一包内容不变时 URL 内容寻址不变，所以只有真新包会冷缓存；Windows 两个包若共享内容可复用；把预热放最前面（已做）才是零风险收益。

**国内下载口静态同步（11-16）**：manifest 带 `mirror` 且 `MIRROR_STATIC` 不为 0 时，发版不再起回源预热（回源会把 111MB 经隧道拖过 daheng 出口，持续卡死并占满限连）。部署前后台把本机已有的包（`build/ota`、`ota-send`）放进云主机静态目录；部署后 `mirror_check_bg.sh` 先跑 `~/.cache/mirror-bg/sync-<版本>.sh`（`public_cn_dl.sh --cert` 证书续期 + `--sync-static`：补齐 daheng 上打好的 Windows / Android 包和 en 包，找不到再走主链接兜底），再探测。幂等：已在镜像上且 sha256 对的跳过，先传临时名再 `mv`。没放全只在核对结果里提示，补救 `bash ~/.cache/mirror-bg/sync-<版本>.sh`；回到老办法 `MIRROR_STATIC=0`。自测 `bash ops/test_cn_dl.sh`。

## 发版后立即：国内镜像直传（每次发版必做）

manifest 换成新版本后马上执行 `bash ops/cn_mirror_push.sh --expect-version <版本>`（在 worktree 里要设 `PAM_HA_GROUP=<主工作区>/ops/secrets/ha_group.env`），返回 0 才算国内镜像就绪。它读 daheng 线上 manifest，优先用本机已有产物（`build/ota`、`pam-wt-release-*/build/ota*`，sha256 对得上就不再从 daheng 拉），再直传镜像机静态目录 `/var/lib/familiar-dl/static/v1/app/i/<sha16>/`，镜像机再核 sha256，最后 curl 验证 android-cn / macos-zh / windows-zh 三个地址 206 且总长对。幂等，可重跑；`--verify-only` 只验收，`--dry-run` 只看计划。不做这一步，新包第一个国内下载会经 daheng 隧道回源（十几 KB/s），出现冷缓存窗口。下载口并发阀已放宽到不拒人（全站 500、单 IP 200，超出分带宽），NAT 出口多人同时下载不再 503。
