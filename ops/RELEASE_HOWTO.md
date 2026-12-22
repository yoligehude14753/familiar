# 发版工作清单（RELEASE_HOWTO.md）

## 唯一入口与流程

### 1. 发版：Familiar147 `main`（0.5.0 起正式版与日常版合一，只发一个包）
- **源仓库**：gitee `yoligehude/Familiar147` 的 `main`。发版 worktree `~/Documents/pam-wt-release-daheng` 由 Familiar147 建（`git -C ~/Documents/Familiar147 worktree add --detach ~/Documents/pam-wt-release-daheng <SHA>`），其 `ops/secrets` 是指向旧仓 `~/Documents/personal-ai-muse/ops/secrets` 的符号链接（凭证不入库）。
- **工具**：`pam-muse-ref/tools/release_daheng_build.sh`（Android、Web、Windows 在 daheng 构建，macOS 本机打）。工具默认值仍指向旧仓，运行时显式传 `SRC=~/Documents/Familiar147 SRC_REPO=~/Documents/Familiar147 RELEASE_REF=<SHA> PAM_DISPLAY_VERSION=<x.y.z>`（待随流水线清理改默认值）。
- **不再使用**：
  - `ops/release/chain/rel-one.sh`、合并员流程（0.3.9.x 时代，已废弃）
  - `release_now.sh`（由 `release_daheng_build.sh` 调用，不直接用）
  - GitHub Release / `release.yml` / 自托管 runner（旧 GitHub 仓已归档只读）
  - 单独的正式版（official-*、`-ser.N`）与 Parallel（`-par.N`）包
  - iOS TestFlight（已停用）

### 1.1 只升 Core（不推客户端）

**什么时候用**
- 只改了 Core 侧（`core/`、`diary/`、目录里的服务端资源），客户端 App / 安装包没有变化，不需要用户升级。
- 上一版安装包已经在线上了，这轮只想把服务端修好（超时、内存、某个入口的 bug），不想再走一遍四端构建 + APK 校验 + 站点发布。
- 要把 Core 快速回滚到上一个提交（见下面「回滚」）。

**它做什么 / 不做什么**（`ops/deploy_core_only.sh` → `core/scripts/deploy_core.sh`）
- 做：rsync `core/` + `diary/` + `web/dist`（加 `--no-web` 就不动前端）→ 远端 `uv sync` → 写 systemd 单元与 `config.toml` → `systemctl --user restart pam-core` → 等 `/v1/health` → 连通冒烟。
- 不做：不构建四端、不上传安装包、不写 `~/.pam/dist/ota-manifest.json`、不调 `ops/publish_public.sh`（官网 / 下载页 `dl.json` 不动）、不打 tag、不 push、不改 `VERSION` / `.release_seq` / `CHANGELOG`、不写 `~/.pam/logs/release.log`。

**「不推客户端」是结构性的，不是口头承诺**
- `deploy_core.sh` 里 OTA 那一段（安装包上传 + `ota-manifest.json`）整段包在 `if [[ -n "${PAM_OTA_DIR:-}" ]]` 里，而 `PAM_OTA_DIR` 只有 `ops/release_ota.sh` 会设。新脚本在调 `deploy_core.sh` 之前 unset 一遍、再用 `env -u` 清一遍，然后断言这些变量「未设置」。
- 自检里还会 grep 那个门控行：哪天 `deploy_core.sh` 把 OTA 段改成无条件执行，脚本会当场失败，而不是「静静地」把包推上去。
- 客户端是否自动升级只看 manifest 里各包的 build 号（`web/src/lib/update.ts`、`macOS UpdatePolicy.swift`、`Android Updater.kt`）：manifest 没重写、包没替换 → 客户端不会升级。换 `web/dist` 只是让已打开的页面下次重连 reload 前端缓存，不是客户端升级。
- 协议兼容由自检兜底：远端与本地 `proto` / `min_proto` 不一致就拦下（当前两边都是 `proto 1 / min_proto 0`，换 Core 不会把旧客户端锁在外面）。

**用法**
```bash
# 预演（默认，只打印将执行的命令，同 deploy_core.sh 的口径）
ops/deploy_core_only.sh daheng

# 真的部署：core + diary + web/dist + 依赖 + restart pam-core
ops/deploy_core_only.sh daheng --apply

# 更保守：只换 Core，不换 web/dist
ops/deploy_core_only.sh daheng --no-web --apply

# 远端 proto/min_proto 与本地不一致、但确认旧客户端不会被锁在外面
ops/deploy_core_only.sh daheng --apply --force
```
- `--core-only` 就是本脚本的默认语义，写上只是让命令更直白（等价于不带）。
- 目标机不给 `<ssh 别名>` 就取环境变量 `HOST`，再没有就取组配置 `HA_SERVERS` 的第一台（与 `ops/deploy_group.sh` 一致）。
- `--no-web` 的实现在本机：先把 `web/dist` 挪成 `web/dist.hold`，跑完（含失败 / ^C，trap 保证）自动挪回。

**前置自检**（任何一项不过就退出，一条远端命令都不发）
1. `git status --porcelain` 为空——不许部署脏树。
2. `core/scripts/deploy_core.sh` 里仍能找到 `if [[ -n "${PAM_OTA_DIR:-}" ]]` 这个 OTA 门控。
3. 本进程里 `PAM_OTA_DIR` / `PAM_OTA_MANIFEST` / `PAM_WIN_REMOTE` / `PAM_ANDROID_REMOTE` / `PAM_OTA_NOTES` 全部未设置（发版机上这些变量常留着上一次的残留）。
4. `web/dist/index.html` 存在，且 `web/dist/version.json` 的 `sha` == 当前 HEAD 的短 sha（`--no-web` 时跳过）。拿旧 dist 上线等于把前端悄悄回退一版，事后看不出来。
5. 远端 `http://127.0.0.1:18810/v1/health` 的 `proto` / `min_proto` == 本地 `core/src/pam/entry/gateway_conn.py` 的值；不一致打印两边并要求 `--force`。远端读不出时：预演只告警，`--apply` 直接拦下。

第 4 项意味着**先提交、再构建 `web/dist`**：`web/dist` 在 `dist/` 忽略目录里，构建不会弄脏树；反过来先构建后提交，`version.json` 里的 sha 就落后于 HEAD，自检会拦下（重新 `cd web && npm run build:zh` 即可）。

**和正式发版（`ops/release_ota.sh`）的区别**

| | 只升 Core | 正式发版 |
|---|---|---|
| 产物 | `core/` + `diary/`（+ `web/dist`） | 四端安装包 + `core-src.zip` + `ota-manifest.json` |
| 客户端 | build 号不变，不升级 | manifest build 前进，客户端自动更新 |
| 官网 / 下载页 | 不动 | `publish_public.sh --site-only` 重发 `dl.json` |
| 前置条件 | 干净的树 + 当前 HEAD 的 `web/dist` | JDK / Android SDK / 签名证书 / `ha.token`，且 `apk_check.sh` 全过 |
| 回执 | 无（不动 `release.log` / `.release_seq` / tag） | `RELEASED` 行 + `release-schedule.md` + tag |
| 失败影响 | 只有这一台 Core | 四端产物 + 站点一起 |

**回滚**
脚本只覆盖 `core/`、`diary/`、`web/dist` 并重启，数据在 `~/.pam` 不动，所以回滚 = 用上一个提交再跑一次同一条命令。回滚树用独立 worktree（不在发版 worktree 里切分支，见第 5 节），脚本用 `REPO=` 指过去，部署的就是那棵树的内容（含那棵树的 `deploy_core.sh`）：
```bash
# 1) 干净的工作树停在要回的提交
git -C ~/Documents/Familiar147 worktree add --detach /tmp/pam-rollback <上一个 SHA>

# 2) 用同一套脚本把旧 Core 推回去（自检跑的是回滚树：干净、web/dist 是它的产物）
#    在「有这个脚本的那棵树」里跑（脚本自己的 HEAD 不参与部署，REPO 指向回滚树）
REPO=/tmp/pam-rollback ops/deploy_core_only.sh daheng --apply
#   要连前端一起回：先在 /tmp/pam-rollback/web 里 npm ci && npm run build:zh；
#   只回 Core、不动前端：加 --no-web（更快，也不用在回滚树里装 node_modules）

# 3) 核对：core_version.sha 应该等于回滚提交
ssh daheng "curl -fsS -m 10 --noproxy '*' http://127.0.0.1:18810/v1/health" \
  | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["core_version"], d["proto"], d["min_proto"])'

# 4) 收尾
git -C ~/Documents/Familiar147 worktree remove /tmp/pam-rollback
```
`core/BUILD_INFO.json` 里的 sha 会跟着变成回滚提交，`/v1/health` 的 `core_version.sha` 就是回滚是否生效的直接证据；出问题时反方向再跑一次即可。

### 2. 发版前检查清单
- 发版提交已推到 gitee Familiar147 并合进 `main`
- 本次集成只在 daheng 的 `pam-core-test.service`（18820）验收。禁止 `promote`，不得将候选部署到生产端口 18810。下列正式发布步骤仅作参考。
- 不接 CI。Core 测试只在 daheng 通过 `ops/run_core_pytest.sh` 运行，日常用 `--quick-gate` 跑 6 个契约守卫文件。改动 Core 逻辑后，合入 `main` 或重启生产前必须通过 `--full` 独占全量，要求 0 ERROR、0 新增 FAILED。白名单 `ops/pytest-known-failures.txt` 只减不增。同机只跑一轮，默认锁为 `/tmp/heyi-core-pytest.lock`，占用时部署器默认拒绝，详见 `ops/ci/README.md` 的「Core 测试怎么跑」。
- 在 daheng 跑 `ops/ci/check_ratchets.sh`。ruff 已列入 Core 开发依赖，由 `uv run --frozen ruff` 调用。
- `python3 ops/ci/check_manifest_version.py`（`cli/package.json`、`web/package.json` 的 `version` 与 `macos/Resources/Info.plist` 的 `CFBundleShortVersionString` == `VERSION`；beta_build 门禁段与 verify_build 都跑，不一致时 `--write` 一键改）
- `python3 ops/ci/check_release_identity.py`（**不带** `--offline`：要问 registry 这个包名现在归谁，连不上就非 0，不许当通过）
- `python3 ops/ci/rename_ledger.py --check --check-docs`（改名账目没漂：JSON 与 `docs/rename-mapping.md` 的生成块都要跟现算值一致；只跑 `--check` 只管 JSON）
- daheng 线上环境干净（三项都过才开始发版，不过就先查清再发）：

```bash
# a. 除 systemd 的 pam-core.service 外没有别的 pam serve。
#    手工 setsid/nohup 起的 serve（例如测试用的其他数据目录）会和发版重启抢端口与库，发版后也不会被换掉
ssh ai@192.168.199.118 'main=$(systemctl --user show -p MainPID --value pam-core.service); \
  pgrep -f "^[^ ]*python[^ ]* [^ ]*/bin/pam serve" | grep -vx "$main" | xargs -r ps -o pid=,lstart=,args= -p'
# 期望：无输出

# b. 部署目录内容 == 上一版发出去的 SHA。
#    ~/personal-ai-muse 由 deploy_core.sh rsync 覆盖，不是 git checkout：它的 git HEAD 停在旧提交、
#    git status 常年几百个 M，不能拿来判断；~/.pam/src 也不是现行部署来源。要按内容比对。
#    上一版若是迁仓前发的（如 0.4.1.1 = e6f96331），它只在旧仓里，git archive 要在 ~/Documents/personal-ai-muse 里跑：
PREV=$(rg "^RELEASED" ~/.pam/logs/release.log | tail -1 | awk '{print $3}')
git -C ~/Documents/Familiar147 cat-file -e "$PREV" 2>/dev/null && PREV_REPO=~/Documents/Familiar147 || PREV_REPO=~/Documents/personal-ai-muse
git -C "$PREV_REPO" archive "$PREV" core/src diary/src | ssh ai@192.168.199.118 \
  'd=$(mktemp -d); tar -C "$d" -x; for p in core/src diary/src; do diff -rq -x __pycache__ "$d/$p" ~/personal-ai-muse/$p; done; rm -rf "$d"'
# 期望：无输出（有输出 = 有人在线上手改过文件，先弄清是谁改的、要不要进代码，再发版）

# c. 线上 Core 自报的版本就是上一版
ssh ai@192.168.199.118 "curl -fsS -m 10 --noproxy '*' http://127.0.0.1:18810/v1/health" \
  | python3 -c 'import json,sys;print(json.load(sys.stdin)["core_version"])'
```

### 3. 版本号与记录
- **VERSION 文件**：发版前在 `main` 上改成本次版本号并提交，和 `PAM_DISPLAY_VERSION` 一致
- **发版说明**：`release_now.sh` 按 STAMP..HEAD 取 `[Unreleased]`；STAMP 是迁仓前的提交时（Familiar147 里找不到）会退回 `HEAD~1..HEAD`，只取到最后一个提交的说明，这时用 `PAM_NOTES_OVERRIDE='第一条；第二条'` 手写
- **CHANGELOG**：发版**之后**才把 `[Unreleased]` 归入 `## [x.y.z] - YYYY-MM-DD 一句主题`。发版说明（App 里的「最近一次更新」）由 `release_now.sh` 从 `[Unreleased]` 节取，发版前归档会让说明变空（0.4.0.5 也是发完再归档）。连发几版没归档时，每条用 `git blame` 找到加它的提交，看它最早进了哪一版的 SHA 就归哪一版
- **tag**：发版成功后，在发出去的那个提交上打 annotated tag `v<x.y.z>`，只推 gitee
- **计数器**：`~/Documents/pam-muse-ref/status/.release_seq` 更新为发出去的版本号
- **回执**：`~/.pam/logs/release.log` 必须有 RELEASED 行；`~/Documents/pam-muse-ref/status/release-schedule.md` 必须有对应记录

### 4. 发版工具说明
```bash
# 在发版 worktree 里（由 Familiar147 建，见第 1 节）
cd ~/Documents/pam-wt-release-daheng

# 步骤：plan → build → launch → accept → smoke → verify → restore
# 或一步到位
SRC=~/Documents/Familiar147 SRC_REPO=~/Documents/Familiar147 RELEASE_REF=<SHA> PAM_DISPLAY_VERSION=0.5.x \
  bash ~/Documents/pam-muse-ref/tools/release_daheng_build.sh all <SHA>

# 环境变量
export PAM_DISPLAY_VERSION="0.5.x"        # 版本号显式传入
export PAM_DAHENG_STATE="$HOME/.pam/release/daheng"  # 构建记录存放
export PAM_RELEASE_SEQ="$HOME/Documents/pam-muse-ref/status/.release_seq"  # 计数器
export PAM_APK_BUILD="daheng"              # Android 包在 daheng（默认）
export PAM_WIN_BUILD="daheng"              # Windows 包在 daheng（默认）
export REMOTE_WORKERS="32"                 # daheng pytest 并发度
export PAM_SMOKE=1                         # 发版后跑冒烟测试
```

### 4.1 同一提交另出正式版（official-cn / official-global）——已停用
> 0.5.0 起正式版与日常版合一（设置里的「无限制模式」即原日常版），不再单独发 official / `-ser.N` 包。本节只作历史记录，待随发版流水线清理删除；不要照着做。

日常线照上面的流程不变（`ops/release_ota.sh` 不带 `--profile` = open 档，身份、端口、数据目录、OTA 渠道与 0.4.0.8 一致）。
正式版在**同一 SHA** 上、日常包构建完成后另跑两次（只构建、不部署，不能带 `--apply`；`@inject` 值来自私有覆盖层）：
```bash
export FAMILIAR_OVERLAY_DIR=<私有覆盖层目录>
ops/release_ota.sh --profile official-cn
ops/release_ota.sh --profile official-global
# 产物在 build/ota-official/（文件名对齐 release_official.py）；生成独立清单 ota-manifest-official.json（不碰日常 build/ota/ota-manifest.json）
python3 scripts/release_official.py --version 0.4.0.9-ser.1 --ref <SHA> --artifacts build/ota-official --prepare
# 上传 Gitee 另加 --apply --token-file <凭证>（人工确认后再做）
```
- 版本号取自 `profiles/official-*.toml` 的 `[version_base]` + `[version_suffix]`（脚本会 unset `PAM_DISPLAY_VERSION`），build 号与日常同式由 HEAD 提交时间推导。
- Android 仍守四条不变量：pamBuild 由 HEAD 推导、gradle 缓存、不加 `--no-daemon`、发版不跑单测。官方档与日常共用 `android/app/build/outputs/apk/<渠道>/release/` 输出目录，所以必须先完成日常包的拷贝再跑正式版。

### 5. 发版机 worktree 只读规则
- `~/Documents/pam-wt-release-daheng` 只在 `release_daheng_build.sh` 切换 SHA
- **禁止**在里面手动改代码、切分支、提交
- 临时改动：在主工作区或其他 worktree 里做，提交推送后再发版
- 未提交改动用独立分支保存（如 `claude/wip-release-wt-uncommitted-*`），不进发布

### 6. 分支提交规范
- 基线：Familiar147 `main`
- 功能分支：从 `main` 开 `claude/*`（Claude Code）或 `codex/*`（Codex）
- 提交信息：Conventional Commits（`feat:` / `fix:` / `chore:` / `docs:` / `refactor:` / `test:`）
- 不接 CI：改了 Core 逻辑合进 `main` 前在 daheng 跑 Core 全量 pytest（见 AGENTS.md「测试与发版」）

### 7. 冲突解决
- 分支间文件冲突：在分支上解决，提交到 gitee，再在 daheng 跑相关测试
- 版本号冲突：后发版本号必须高于前一版（如 0.4.0.6 → 0.4.0.7）
- CHANGELOG 冲突：每版本号只写一次，新发版时开新 `[x.y.z]` 节

### 8. 回执检查清单（发版后必须完成）
```bash
# 1. RELEASED 行
grep "^RELEASED" ~/.pam/logs/release.log | tail -1

# 2. release-schedule.md 记录
tail -5 ~/Documents/pam-muse-ref/status/release-schedule.md

# 3. 计数器更新
cat ~/Documents/pam-muse-ref/status/.release_seq

# 4. 更新接口验证（线上是否切到新版）
ssh ai@192.168.199.118 'cat ~/.pam/dist/ota-manifest.json' | python3 -c 'import json,sys;m=json.load(sys.stdin);print("android-cn:",m["android-cn"]["version"])'

# 5. health 检查
ssh ai@192.168.199.118 "curl -fsS -m 15 --noproxy '*' http://127.0.0.1:18810/v1/health"
```

### 9. 已废弃的工具和文档
- `ops/release/chain/rel-one.sh`：0.3.9.x 时代，不用
- `~/.cache/rel-chain.out` 和 `release-schedule.md` 中 0.3.9 的所有记录：存档，不再新增
- `RELEASE_FREEZE.md`：自动生成，不手动改
- GitHub Actions `release.yml`：已停用
- 主工作区 `scripts/release.sh`：旧脚本，不用

### 10. 故障排查
- **build 失败**：看 `~/.pam/logs/release.log` 和 `/tmp/pam-heavy-build.lock`
- **publish 失败**：看 `release_now` 的 guard 日志
- **验证失败**：看 manifest、health、`.release_seq` 是否一致
- **四端包不齐**：查 daheng 的 `~/pam-android-build/apk-out`、`win-out`、本机的 `/Applications/Familiar.app`

### 11. 机器侧改名同步清单（旧产品名的目录 / 单元 / 账号 / Worker 名 → `familiar-*`）

产品名与内部 ID 已在代码和仓库里全量改名（账目见 `ops/ci/rename_ledger.json`），但**机器上的目录、单元、账号、Worker 名不会自己变**。这一节是照着做的顺序，一次做一台，每台做完用 `ops/entry_monitor.sh`、`ops/cn_path_check.sh` 的口径核对一轮。

文档里不写旧名字面量（写进来就等于又抄了一遍，`ops/ci/check_brand.py` 也会红）：旧名从历史标识符数据表取一次，后面所有命令都用这两个变量。

```bash
cd ~/Documents/Familiar147
OLD=$(python3 - <<'PY'
import json, pathlib
d = json.load(open("core/src/pam/data/pre_rename_identity.json"))
print(pathlib.Path(d["env_files"][0]).stem)   # env_files[0] 的 stem 就是改名前的产品名（小写）
PY
)
OLD_CAP=$(python3 -c 'import sys; print(sys.argv[1].capitalize())' "$OLD")
echo "$OLD / $OLD_CAP"   # 只用来核对，别回填进任何文档
```

旧名的逐字对照看改名提交本身：`git diff eba9524d..e1f2c241 -- ops scripts cli relay windows .github`（`eba9524d` 是改名起点、`e1f2c241` 是改名提交，`rename_ledger.json` 的 `base` 字段就是它）。

**改名的两条边界**
1. `pam` 系内部代号**不改**：`pam-core.service`、`.pam*` 数据目录、`dev.yoli.pam*` / `uk.yoliyoli.pam*` label、`PAM_*` 环境变量、`dev.yoli.pam.*` bundle id 全部原样。
2. 服务器上的 `familiar-*.service/.timer/.socket` **不进** `core/src/pam/data/uninstall_manifest.json`：那份是**用户机器**的卸载清单，服务器单元不归它管。

**通用顺序（每台机器）**

```bash
# 1) 停旧、删旧单元（先停再删，避免 restart 循环里抢端口）
systemctl --user disable --now "$OLD"-<名>.{service,timer,socket} 2>/dev/null || true
# 2) 装新单元：用仓库里的脚本 --apply（每个脚本都是幂等、可重复跑）
bash ops/<对应脚本> --apply
# 3) 旧单元文件删掉，再 daemon-reload
rm -f ~/.config/systemd/user/"$OLD"-*.{service,timer,socket} && systemctl --user daemon-reload
# 4) 核对：新的 active、旧的没有、日志里没有报错
systemctl --user list-units 'familiar-*'; systemctl --user reset-failed
```

**A. 本机 Mac（发版机 / 主工作区）**
- 仓库目录：`~/Documents/"$OLD"147` → `~/Documents/Familiar147`；改完 `git worktree repair`（`~/Documents/pam-wt-*` 里的 worktree 元数据还指着旧路径）。
- 旧仓 `~/Documents/personal-ai-muse` 是只读存档 + 发版 worktree 的 `ops/secrets` 符号链接目标，**不动**；构建脚本两个路径都认（新的在前，见 `scripts/lib/build_env.*`、`ops/lib/build_env.*`）。
- launchd（发版链）：`dev.yoli."$OLD"-release` / `-release-kick` / `-merge-queue` / `-main-sync` → `dev.yoli.familiar-*`：
  `launchctl bootout gui/$UID/"dev.yoli.$OLD-release"`（其余三个同理）→ 改 `ops/release/tools/launchd/*.plist` 的 `Label` 与 `ProgramArguments` → `launchctl bootstrap gui/$UID <新 plist>`。
- 工具仓 `~/Documents/pam-muse-ref` 名字仍带旧代号（本次不纳入）；里面 `tools/*.sh` 的 `SRC` / `SRC_REPO` 默认值还指向旧仓，发版时按第 1 节显式传。

**B. daheng（`ai@192.168.199.118`，跑 Core 的那台）**
- 远端部署目录：`PAM_REMOTE_DIR` 默认 `~/personal-ai-muse`（`ops/ha_env.sh`；`core/scripts/deploy_core.sh` 用 rsync 覆盖，不是 git clone）。要改名就**一次改全**（组配置 → 部署 → 删旧目录），否则新旧目录并存、单元 Description 里还写着旧名。
- 脚本落地目录：`~/.local/share/"$OLD"/` → `~/.local/share/familiar/`（`backup_daily.py`、`tmp_clean.py`、`model_guard.py` 由 `ops/install_backup_timer.sh` / `install_tmp_clean_timer.sh` / `install_model_guard.sh` 拷过去）；**旧目录要删**，否则老定时器还在跑旧的脚本。
- `~/.pam/`（`PAM_HOME`）、`~/pam-backups`、`~/.pam/dist`：不改。
- systemd --user 单元（旧 `"$OLD"-*` → 新 `familiar-*`）：`cn1.service`、`cn1-watchdog.{service,timer}`、`egress.service`、`tunnel.service`、`home.service` + `home-ddns.timer`、`backup.{service,timer}`、`tmp-clean.{service,timer}`、`model-guard.{service,timer}`、`public-watchdog.timer`、`health-check.{service,timer}`、`alert-notify.{service,timer}`。
- 隧道 key：`~/.ssh/"$OLD"_cn1` / `"$OLD"_cn1_known` → `~/.ssh/familiar_cn1` / `_known`（就是 `familiar-cn1.service` 的 `ExecStart -i` 那个路径；不重建单元 = 还指旧文件）。

**C. 阿里云（国内下载口 / 前置转发，`59.110.42.197`）**
- 目录（**先停 nginx 再 mv，证书和静态包一起搬**，搬完 `ops/public_cn_dl.sh --apply` 重写配置、`nginx -t`）：
  `/etc/"$OLD"-dl` → `/etc/familiar-dl`（`nginx.conf`、`tls/`）、`/var/lib/"$OLD"-dl/static` → `/var/lib/familiar-dl/static`、`/var/cache/"$OLD"-dl` → `/var/cache/familiar-dl`、`/var/log/"$OLD"-dl` → `/var/log/familiar-dl`、`/run/"$OLD"-dl.pid` → `/run/familiar-dl.pid`。
- 单元：`dl.service`、`dl-warm.{service,timer}`、`cn-front.{service,socket}`、`cn-meter.{service,timer}`、`cn-limit.service`、`cn-bbr.service` → 同名 `familiar-*`。
- 可执行文件 / 环境文件：`/usr/local/sbin/"$OLD"-dl-warm|"$OLD"-cn-limit|"$OLD"-cn-bbr` → `/usr/local/sbin/familiar-*`；`/etc/default/"$OLD"-cn-limit` → `/etc/default/familiar-cn-limit`。
- sshd drop-in：`/etc/ssh/sshd_config.d/60-"$OLD"-cn.conf` → `60-familiar-cn.conf`，改完 `sshd -t` 再 reload。
- 账号：`"$OLD"tun`（nologin，只许反向转发）→ `familiartun`。本次只做了「旧产品名 → familiar」的机械替换，**没有**把 `familiartun` 再拆成 `familiar-tun`；要拆就同时改 `/home/<账号>/.ssh/authorized_keys`、`ops/public_cn_path.sh`、`ops/public_edge_path.sh` 里的单元 `ExecStart`。

**D. edge 中转机**
- 单元：`edge1.service`、`edge-bbr.service` → `familiar-*`；key 的 tag 是 `familiar-edge1`（`ops/public_edge_path.sh`）。
- 账号：`"$OLD"tun` → `familiartun`（同 C 的说明）。
- Caddy：站点块 + `~/.local/bin/caddy-"$OLD"` → `caddy-familiar`（`ops/home_direct_path.sh` 会重装；旧二进制删掉，免得 `systemctl` 还指它）。

**E. 出口机（egress）**
- 账号：`"$OLD"gress`（SOCKS 只做 `-D`，没有 shell）→ `familiargress`。
- 服务器侧：`egress.service` → `familiar-egress.service`、`~/.ssh/"$OLD"_egress{,.pub,_known}` → `familiar_egress*`（`ops/egress_tunnel.sh --apply` 重建；`--remove` 只删自己那把键）。

**F. Cloudflare / 站点**
- Worker 名：`"$OLD"-relay` / `"$OLD"-share` / `"$OLD"-site` → `familiar-relay` / `familiar-share` / `familiar-site`（`relay/wrangler.jsonc`、`relay/share/wrangler.jsonc`、`site/wrangler.jsonc`）。
  Worker 改名 = 线上是**另一个** Worker：先 `wrangler deploy` 新的、绑路由、核对，再 `wrangler delete --name "$OLD"-*`。**Durable Object / KV 里的数据不随改名迁移**（分享记录、中继房间会丢），挑低峰做，先备份 `share` 的口令索引。
- Tunnel：`~/.cloudflared/"$OLD"-tunnel.yml` → `familiar-tunnel.yml`（组配置 `HA_CF_CONFIG`），隧道名与 DNS 记录一起换。
- 家宽直连：`~/.config/"$OLD"-home/` → `~/.config/familiar-home/`（`cf.token`、`Caddyfile`）。

**G. 用户机器（不归运维，但要有交代）**
- `/Applications/"$OLD_CAP".app` → `Familiar.app`、`%LOCALAPPDATA%\Programs\"$OLD"-windows` → `familiar-windows`、`~/Library/Application Support/"$OLD_CAP"` → `Familiar`；启动项与协议注册改成 `familiar`。
- **兼容缺口**：改名前的 CLI 装的推理引擎标记是 `"$OLD"-install.json` / `uv-installed-by-"$OLD"`，新 CLI 只认 `familiar-install.json` / `uv-installed-by-familiar`，这类机器上的 Strata 不会被自动清（启动项会清）。见第 12 节「遗留风险」。

### 12. 改名留下的风险（发版前逐条确认）

1. **npm 包名已经定了，别再按「被占用」处理**：`cli/package.json` 的 `name` 是 `@yoliyoli/familiar`，命令文案的唯一来源是 `cli/lib/install_command.mjs` 的 `PACKAGE_NAME`（`FAMILIAR_NPM_PACKAGE` 可覆盖），铺到各端的文案由 `python3 ops/ci/sync_install_copy.py --apply` 生成、`--check` 守漂移。发布门禁是 `python3 ops/ci/check_release_identity.py`：包名、`bin` 入口、旧命令残留、registry 上的归属一起对。真要换包名：改 `install_command.mjs` 的常量 + `cli/package.json` → `sync_install_copy.py --apply` → 不带 `--offline` 跑一遍门禁，不许在任何一端手抄命令。
2. **连字符 scheme 的解析**：scheme 从连写改成 `familiar-gov` / `familiar-official` 后，凡是用正则解析 scheme 的地方都必须允许 `-`（RFC 3986）。已修：`windows/src/deep-link.ts`（原来把非字母数字删掉，`familiar-gov` 会被拼成 `familiargov`，深链认不出来）。**待修**：`web/src/lib/join.ts` 的正则 `[a-z][a-z0-9]{1,31}` 不吃 `-`，网页版粘 `familiar-official://join#…` 会认不出（Android 用 `Regex.escape`、macOS 用 `URLComponents`，都没问题）。
3. **旧标记的卸载缺口**（§11 G）：改名前的 CLI 装的推理引擎标记是 `"$OLD"-install.json` / `uv-installed-by-"$OLD"`，新 CLI 只认 `familiar-*`。要么写一次兼容（但兼容字符串里会出现旧名，`rg -i` 的「0 命中」就破了，得改成数据驱动），要么在 CHANGELOG 里明说「旧版装的引擎要手动删」。
4. **备用下载口的域名是 DNS/TLS 事实，不是代码字符串**：`familiar.<ip>.sslip.io:8443` 已经写进配置表默认值（`PAM_UPDATE_SITES`、`PAM_DIST_URL`、`PAM_MCP_CATALOG_URL`）和 `cli/lib/install.mjs`、`windows/src/{update,familiar-env}.ts`。证书、Caddy 站点、Cloudflare 记录必须都有这个主机名，否则切过去以后所有旧客户端的**备用线路**全挂（主线路是 `familiar.yoliyoli.uk`，先确认它没问题）。
5. **`PAM_RELAY_JOIN_TOKEN` 默认值变了**（`"$OLD"-join-v1` → `familiar-join-v1`，见 `core/src/pam/data/config_table.json`）：中继侧用 `wrangler secret put` 设的值和所有已部署的客户端要一起换，只换一边的话 `/join` 登记全失败。中继不再手抄归一化逻辑，口令的生成物在 `proto/codes.json`（`python3 ops/ci/gen_codes.py`）。
6. **两份 build_env 已分叉**：`ops/lib/build_env.*`（ops 脚本用，只有「本仓库 → 主工作区」两级）和 `scripts/lib/build_env.*`（构建用，多了 `FAMILIAR_OVERLAY_DIR` 与 `profiles/out/<档>.env`）。同一个 `PAM_SITE_URL` 在两边可能来自不同文件，改构建配置文件时要两份都看。
7. **服务器账号名仍是连写**：`familiartun`、`familiargress` 是本次机械替换的产物（`"$OLD"tun` / `"$OLD"gress`），不是「`familiartun` 是刻意命名」。要统一成 `familiar-tun` / `familiar-egress`，涉及 `useradd` / `userdel`、`~/.ssh` 下两个路径、两个脚本的 `ExecStart`，做成一次单独的改动。
8. **旧名残留的兜底已经从「人工 rg 0 命中」换成门禁**：`python3 ops/ci/check_brand.py` 扫已跟踪文件的内容与路径名（含编码变形与二进制），白名单外 0 处才过；白名单只放历史、第三方与门禁自身，清单见 `docs/rename-mapping.md`「历史留档」。别再用 `rg` 的输出当证据——它看不见文件名、二进制和变形写法。
