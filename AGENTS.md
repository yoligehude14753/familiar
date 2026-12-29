# Familiar147 入口

## [P0 铁律] 排障与修复必须先查清根因，多追一层

**硬门禁：未拿出一手证据支撑的完整根因链，禁止提修复方案，禁止改代码。**

1. **只认一手证据，严禁靠猜**
   - 必须查到具体日志时间点、进程/网络状态与精确 `文件:行号`，把「现场症状 → 代码执行链」逐环对上；对不上的推测一律不算结论。
2. **强制多追一层（不能停在第一层表象）**
   - 查到「为什么报错/卡死」（直接引爆点）后，**必须再追问一层：「这个异常状态最初是谁、在什么时候制造出来的？」**
   - 例如：不能止步于「缺少 `refresh_token` 导致清配置」，必须追到「是谁把 `session.json` 写空的」；不能止步于「SQLite 锁住/导出超时」，必须追到「具体哪一行持锁/阻塞了 GIL 或事件循环」。
3. **反兜底红线（看到以下方案先自查是否没找对根因）**
   - 禁止用 **加超时、加逃生按钮、加自动重试、吞 `uncaughtException`/异常、塞兜底模板、放宽测试断言** 来掩盖未查清的 bug。
   - **真根因的修法通常极小、精确、只动源头**（改一行正则、补一个漏传参数、换 `spawn`、先停看护再杀进程）。如果修复方案越写越重、到处打补丁或拆东墙补西墙，**立刻停下来重查根因**。
4. **给方案 / 动代码前的最小交付格式**
   - **证据链**：精确 `文件:行号` + 现场日志/复现事实；
   - **两层根因**：① 直接触发点 + ② 上游状态成因；
   - **最小根治方案**：改哪几处、为何能断根；涉及行为变更、架构或跨端高风险修改时，先给用户确认再写代码。
   - 派发子 Agent / `dsh` / Codex 排障时，必须先把「只读查清两层根因、禁止先猜着改代码」写进任务指令。

## [P0 产品红线与实测验收纪律]

**硬门禁：以下红线跨机自包含，适用于本仓库所有 Agent（`agy` / Codex / `dsh` / Subagent），不依赖历史聊天上下文。**

1. **零防御性设计、零研发黑话、零 `—` 敷衍计价（保留核心产品概念 `Agent Computer`）**：面向用户的 UI、卡片与文案严禁出现免责声明长文（如「部分分项未上报/不当作完整账单/不给默认价格」）、费用/核心指标用 `—` 敷衍（已知模型取参考价，新/未知模型按同族近亲估算，必须出数）、未经要求的隐私遮罩或锁来信（如「完整来信仅本地私密阅读」）、以及内部术语（`指纹`、`脱敏`、`Worker ID`、`物理资源 ID`、`SUBAGENT`、裸 sha256/hash、`主库 vN`、内部 RPC 名、`Puse`、`PAM`、`Core`）。**注意：`Agent Computer` 是 Familiar 核心面向用户的产品概念（1+N 架构中的那台电脑），不是内部黑话，严禁擅自改名成「主控主机」或「Host」。**
2. **严禁暗中降级与反写 Spec**：不得借架构术语把明确需求降级为半成品或反改文档把降级写合法；做不到必须用「用户点 A 再点 B 屏幕上实际看到什么」当面报阻塞。
3. **严禁绕开真实用户入口与测试洗绿**：必须用真实入口 + 真库/真模型实测——例如 AI 年报**必须**在冷扫描下从聊天框发送真实文本 `生成2026AI年报` 触发并点卡片进阅读器，**禁止**直调 RPC 捷径；严禁跳过 onboarding、拿离线 `gate.sh`/假 fixture 冒充 live 验收、往白名单塞失败测试或用 `non-blocking` 洗白真实缺陷；发版须覆盖四端真包（Mac/`k20`/`acos-windows`/Linux）与单机/多机/真库全组合。
4. **固定 Depth≥2 逐页点击验收 + 人类产品常识审查（非 diff 驱动）**：不按 diff 挑页，每轮交付须按 [docs/qa/user_clickthrough_checklist.md](docs/qa/user_clickthrough_checklist.md) 点穿各一级页及其二级页/弹窗（`设备 → 切换设备/详情`、`聊天 → 邀请参与者弹窗 & 年报入口`、`模型 → 逐行模型与来源`、`目标 → 追踪 & 项目深层视图`、`记忆/数据控制 & 设置二级页`），并站在真实用户视角核对文案/数字/状态合理、无重复、无截断、可操作，且期间 Core 日志零 `stall_ge_1s`/`ERROR`/`Traceback`/`unknown_method`。
5. **独立新鲜上下文交叉验收 + 尾修必重测**：写代码的 Agent 不得充当唯一验收者；**任何**临门修改（含 CI 棘轮修复、文案微调）落地后**必须重跑实测验收**，禁止沿用旧绿灯。
6. **分工与并发纪律**：`codex` 专攻小切片设计、互审与交叉查漏（多开并发、启动验活、禁防御性设计）；`dsh` 专攻边界明确的细切片实现与实测；协调者先核覆盖完整性再做 Review（完整流程见 [docs/design/DEV_QA_WORKFLOW.md](docs/design/DEV_QA_WORKFLOW.md)）。
7. **前端 UI 与交互设计硬参考（`frontend-unslop-craft`）**：凡涉及前端页面、组件、弹窗、导览 Spotlight、卡片/列表排版、文案精简或交互打磨（无论在 Codex、Antigravity 还是 `dsh` 执行），改动与视觉复核前**必须先读并套用** `~/.codex/skills/frontend-unslop-craft/SKILL.md`（同步镜像 `~/.agents/skills/frontend-unslop-craft/SKILL.md`），落实宽裕呼吸留白（桌面高光框/卡片 `18–24px`、移动 `12–16px`）、光学红线对齐、`@gkurttech` 10 条去 AI 味规范（禁彩色左边框、删多余解释字、不嵌套弹窗、徽章只标异常、零布局抖动、整行可点、单一骨架屏）以及无死控件/带重试的真实故障态检查。

工作约定见公共规范 [PROJECT_WORK_SPEC.md](/Users/yoligehude/Desktop/all/_platforms/principles/PROJECT_WORK_SPEC.md)（先读「入口与版本」）。本文件只写本仓库的入口与差异。

- 仓库：https://gitee.com/yoligehude/Familiar147（private），默认分支 `main`，唯一主仓。0.5.0 起从旧仓 `personal-ai-muse`（GitHub / gitee）与 `familiar123` 迁入，不带旧历史；旧仓只读存档，不再往里提交。发版入口与回执检查见 `ops/RELEASE_HOWTO.md`（iOS、`rel-one.sh` 已停用；`ops/release/README.md` 里的 0.3.9.x 流程只作历史参考）。
- 迁仓后未完成：不接 CI（`.github/workflows/` 在 gitee 上不会触发，留作参考），测试只在 daheng 跑；正式版发版流水线（`official-*` 配置档、`-ser.N` 后缀、`release_official.py`）待清理；发版工具（仓库外 `pam-muse-ref/tools/`）默认值仍指向旧仓，发版时显式传 `SRC` / `SRC_REPO`（见 `ops/RELEASE_HOWTO.md` 第 1 节）；`ops/secrets` 是指向旧仓 `~/Documents/personal-ai-muse/ops/secrets` 的符号链接（不入库）；过时测试待盘点清理。
- 功能索引（找功能先看这里）：[docs/features/README.md](docs/features/README.md)；手机 shell 助手：[docs/features/phone-helper.md](docs/features/phone-helper.md)。
- 项目现状：`ARCHITECTURE_FEATURE_LEDGER.md`；需求与设计：`.kiro/specs/personal-ai-muse/`；接口约定：`proto/CONTRACT.md`；Core 运行：`core/README.md`。
- 子项目：`core/`（Agent Core，Python/uv）、`diary/`（日记模块，core 依赖）、`web/`（React/Vite）、`android/`（Compose，`cn`/`global` 渠道）、`macos/`（SwiftUI，`macos/scripts/build_app.sh`）、`ios/`（SwiftUI，已停用：iOS / TestFlight 不再发）、`e2e/`（R21 端到端）、`ops/`（部署与主备脚本）。

## Git 流程

- 从 `main` 最新开任务分支 → 修改与相关测试 → 只提交本次改动 → 在 daheng 跑过测试（见下节）→ 推 gitee → 合进 `main`。改动较大或并行开发时一个分支一个 worktree（`~/Documents/Familiar147-wt-<名>`）。
- 分支前缀：Claude Code 用 `claude/`，Codex 用 `codex/`。
- 提交信息用 Conventional Commits（`feat:` / `fix:` / `chore:` / `docs:` …）。
- 不强推、不改写共享历史；错误用修复提交或 `git revert`。工作区里别人的未提交改动不要混进自己的提交。

## 测试与发版

- **测试只在 daheng 跑一处，暂不接 CI**（避免同一套测试跑两遍）：
  - 本机：只跑相关测试和 Core `compileall`；不跑 gradle、不跑 Core 全量。
  - daheng：改了 Core 逻辑，合进 `main` 前在 daheng 跑 Core 全量 pytest；Android 也到 daheng 跑（`-PpamBuild` 按下面不变量 1 推导）。
  - 以后若接 Gitee CI（倾向用 Gitee Go 调度、daheng 自托管执行），改成以 CI 结果为准，不再手动在 daheng 重跑。
- 发版：入口见 `ops/RELEASE_HOWTO.md`，daheng 打包上线链路见 `ops/release/README.md`；其中 0.3.9.x 发布线、合并员、`rel-one.sh` 自动发版等描述是迁仓前流程，只作历史参考，待随发版流水线清理一并更新。启动长时间发版进程用 `screen -dmS`（macOS 没有 setsid，nohup 会随 shell 进程组被回收）。
- 版本号：根目录 `VERSION`（当前 `0.5.0` 起）。变更记在 `CHANGELOG.md` 的 `[Unreleased]`。条目要能直接给用户看：发版脚本取每条第一句当 App 关于页「最近一次更新」，第一句写用户感知到的变化，不写 `fix(core)`、PR 号、函数名；句内不用「；」；只改测试 / CI / ops / 文档的不写（详见 CHANGELOG.md 顶部注释）。
- **Android 构建四条不变量**（破任何一条发版就从分钟级退回十几分钟）：发出去的 APK 是 **release** 构建（`assembleCnRelease assembleGlobalRelease`，产物 `outputs/apk/<渠道>/release/app-<渠道>-release.apk`；仓库外的发版工具读 `android/APK_BUILD_TYPE` 决定任务名和路径），发布包用 `PAM_RELEASE_*` 提供的 Familiar Release 密钥和 `proto/android_signing.lineage` 做 v3 轮换签名。当前指纹和历史指纹见 `proto/android_signing.json`，旧私钥不参与日常构建。CI、`release.yml`、`ops/release_ota.sh`、`ops/verify_build.sh` 打的都必须是 release：发版要命中热好的缓存，release 和 debug 是两套互不共享缓存的任务。截图 / 探针脚本仍用 debug 包（`debug:*` 深链、`PhoneProbe` 等只在 debug 包里）。
  1. **`-PpamBuild` 必须由 HEAD 提交时间推导**：daheng 的 `run_android.sh` / `release_daheng_build.sh`、`android.yml`、`release.yml`、`ops/release_ota.sh`、`ops/verify_build.sh` 同式 `($(git log -1 --format=%ct) - 1767225600) / 60`。不传就回落到"当前分钟数"，versionCode 每次调用都变，`generateBuildConfig` 及下游整条编译/dex/打包/测试链会判定输入变更而全量重跑——缓存加了也没用。
  2. **gradle.properties 保留 `org.gradle.caching=true`**；**`actions/checkout` 保留 `clean: false`**（默认会 `git clean -ffdx` 抹掉 `android/app/build`）；**gradlew 不加 `--no-daemon`**。build cache 在 `~/.gradle/caches`，两个 Mac runner 共用同一用户目录，所以发版落到哪台都能命中 CI 刚构建的产物。
  3. **单测只跑 `testCnDebugUnitTest`**（单测仍跑 debug 变体，不改成 release）。两渠道共用同一份 test 源码、string 资源名集合完全一致，且 `unitTests.isReturnDefaultValues` 且无 Robolectric 读不到资源值，`testGlobalDebugUnitTest` 验不出任何额外东西；两个渠道的 APK 仍都 assemble。
  4. **APK 逐个上传，先查远端同名附件的字节数、一致就跳过**（不算 SHA、不读包体）。整批 5 次重试会在"包体已到但响应丢包"时把 132MB 重传多遍——v0.2.0 实测该步 16m04s，占那个 job 的 68%。
- **每轮改动收口都要把 Core 部署到测试核（core-only，不推客户端）**：用户的口径是「别一直不改 core」——一批改动合完、门禁绿了，就把它部署到测试核上让测试机吃到，**不要攒着**。
  - 命令：`ops/deploy_core_only.sh --apply`（只 rsync `core/` + `diary/` + `web/dist` + 依赖 + 重启 `pam-core`；**不传安装包、不写 `ota-manifest.json`、不碰官网 `dl.json`、不打 tag**）。加 `--no-web` 则连前端也不换，只换 Core。
  - 为什么可以只换 Core：三端判断「要不要自动更新」**只看 manifest 里的 build 号**，manifest 不动就没人被推更新；换 Core 只影响协议兼容，那由 `proto` / `min_proto` 决定——脚本前置自检会比对两边，不一致就拒绝部署（要一起升就用正式发版链路）。
  - 部署前必须：工作区干净、`web/dist` 的 `version.json` 的 sha 等于当前 HEAD、`ops/ci/check_ratchets.sh` 全绿。
  - 部署后必须核对：`/v1/health` 里 `core_version` 变了、`~/.pam/dist/ota-manifest.json` 的 mtime 没变；记一条回滚点（`core/` + `web/dist` 的 `cp -a` 备份）。
- **只减不增的检查**（表与键属主、重复函数、死代码与过渡标记、权限登记；表与脚本见 `ops/ci/README.md`）：都有对真实代码树跑的 pytest 用例，daheng 全量 pytest 会拦；`core.yml` 与 `ops/verify_build.sh`（含 `--quick`）先跑 `ops/ci/check_ratchets.sh` 早失败。失败了改代码，不是改基线，基线只许变小（`--update` / `--prune`）。已删除：单元分层、`app.<属性>` 计数、大文件与旧写法、资源路径写法（约束过强，日常容易红）。
  - 新增 `core/src/pam/**/*.py` 必须登记进 `core/UNITS.toml`。
  - 过渡标记 / 兼容垫片不许新增；唯一例外是任务书点名留到第 7 波的观察期旧判断，标记写成 `待删(M60)`，由 M60 清零。
  - 运维 / 日志 / 调试入口是正式的一类，不得当死代码清掉；死代码检查的豁免表里有 `ops` 这一类。
- `.githooks/pre-push`：推 main 时按改到的端跑编译检查（core 跑 compileall 与只减不增的检查），失败拒推；任何推送都查 bash 3.2 下 `$VAR` 紧跟全角字符的写法。每个 clone/worktree 先 `git config core.hooksPath .githooks`；紧急跳过设 `PAM_SKIP_PREPUSH=1`，事后补跑 `ops/verify_build.sh`。
- 发版推送目标是 `RELEASE_REMOTE`（唯一定义在 `ops/lib/release_remote.sh`，`scripts/release.sh` 经它推发版分支与 `v<x.y.z>` tag）。默认 `origin`，在 Familiar147 克隆里就是 gitee 上的 Familiar147，实际上线走 daheng 链路；脚本注释里「origin = GitHub、tag 触发 `release.yml`」是旧仓遗留，待发版流水线清理时改。发版附件清单唯一来源是 `scripts/lib/release_assets.txt`，恰好 17 个：`Familiar-web-zh-<tag>.tar.gz`、`Familiar-web-en-<tag>.tar.gz`、`Familiar-android-cn-<tag>.apk`、`Familiar-android-en-<tag>.apk`、`Familiar-zh-<tag>.app.zip`、`Familiar-en-<tag>.app.zip`、`Familiar-core-src-<tag>.zip`、`Familiar-windows-zh-<tag>.exe`、`Familiar-windows-en-<tag>.exe`、`Familiar-linux-<tag>.deb`、`Familiar-linux-<tag>.AppImage`、`Familiar-ota-macos-zh-<tag>.zip`、`Familiar-ota-macos-en-<tag>.zip`、`Familiar-ota-windows-zh-<tag>.exe`、`Familiar-ota-windows-en-<tag>.exe`、`Familiar-ota-linux-<tag>.deb`、`Familiar-ota-linux-<tag>.AppImage`（离线首装包随包带运行时种子、轻量 OTA 包不带种子，两层不许混；`test_ops_scripts.py` 核对本处与清单一致）。
- GitHub 那套（`.github/workflows/`、`ops/ci/` 自托管 runner、`ios.yml` 的 TestFlight 流程）随旧仓归档已不再运行，文件留作参考；以后接 CI 时再决定改写还是删除。
- 凭证值不入仓库：`ops/secrets/`、`*.token`、`*.env` 已在 `.gitignore`。
