# 手动脚本登记表

登记全仓里「没有别的脚本调用、CI 没跑、文档没当入口写」的脚本：它们都是人手动跑的。每行：路径、用途（取自脚本开头注释）、谁在什么情况下手动跑、前提。

- 新增这类脚本时在本表补一行；删脚本时同步删行。CI 里跑的检查见 `ops/ci/README.md`，不在这里重复。
- 「运维 / 日志 / 调试入口」是正式的一类（运维、日志、调试工具要保留）：治理时不当死代码清掉，死代码检查对这一类加白名单，接口表里把开发运维接口标「内部」用的也是这个类名。
- 有别的地方引用的脚本（如 `ops/inject_proactive_card.py`、`e2e/mvp/run_core_b.py`）不在表里。它们调的内部接口，改接口前先查这里：`proactive.card.inject` ← `ops/inject_proactive_card.py`；`proactive.replay`、`proactive.work.list`、`sources.observations` ← `e2e/mvp/run_core_b.py`。
- 当前 64 个；脚本用途不明的见文末（没有）。

## 运维 / 日志 / 调试入口

| 路径 | 用途 | 谁在什么时候跑 | 前提 |
|---|---|---|---|
| `ops/proactive_trace.py` | 主动消息链路自检（只读）：给一个时间段，逐条列出进来的消息类观察最后落到了哪；`--problems` 只列有问题的，`--json` 机器读 | 开发者查「某条消息为什么没推」时 | 只读打开 `pam.db`，不连 Core、不调模型；标准库即可 |
| `ops/run_core_pytest.sh` | Core pytest 唯一包装器：`--quick-gate`（6 个全仓契约守卫文件 + `PAM_TEST_LAT_SCALE=3`）/ `--full`（独占全量）；强制 `--max-worker-restart=0`、`faulthandler_timeout=60`、独立 `--basetemp`、`flock` 独占、墙钟熔断，并按 `ops/pytest-known-failures.txt` 做白名单差集校验 | 开发会话日常自测、合 `main` / 重启生产前的 Core 全量；运维排查「全量为什么跑出几千个 ERROR」时 | `core/.venv` 已 `uv sync --frozen`、有 `flock`/`timeout`；同一台机器同时只跑一轮 |
| `ops/probe_roster.py` | 对一台 Core 名册里每个入口并发 `GET /v1/health`（只读），打印延迟，并按三端同一套选路规则给出会选哪条 | 开发者排查「客户端选了哪条入口」时 | python3、curl；不登录、不改东西；不给地址时读本机 macOS App 的名册 |
| `ops/probe_cn_entry.py` | 对比几条公网入口（国内明文入口、Cloudflare、反向隧道）的握手成功率、p50 / 最慢和下载速度 | 开发者排查国内入口慢 / 不稳时 | python3 ≥ 3.8；要和 `probe_ws_phases.py` 放同一目录；入口地址自备 |
| `ops/probe_relay_connect.py` | 反复测中继（或同形入口）手机怎么连上：DNS → TCP → TLS → WS 升级，并挂一条 Core 侧长连接测保活；汇总成功率与耗时 | 开发者排查中继连接不稳时 | python3 ≥ 3.8；`PROBE_TOKEN` 环境变量（`ops/relay_token.sh` 算）；测试用 host_id，不碰正式的 |
| `ops/model_peer_probe.sh` | 在一台服务器上实测组内备用模型地址：`/v1/models` 与首 token 耗时的中位数 / P90 / 失败数，另测无 / 错 token 应 401 | 开发者给服务器组配备用模型地址后验证时 | ssh 别名 `HOST`、模型地址 `URL`；那台上有 `~/.pam/secrets/model-peer.token`、python3 + httpx |
| `ops/ai_fetch_probe.sh` | 外部视角实测：只给一个外部链接，看联网 AI 能不能把安装文档读全（对比首行、最后二级标题、最后一行） | 发版后站点部署完，开发者验文档可读性时 | Codex 已登录；站点已部署；退出码 = 没读全的份数 |
| `scripts/probe_heyi_model.sh` | 探测 heyi 上的 Strata（Qwen3.8-Flash）：端口、模型列表、关思考链的工具调用，并测本机隧道 18792 | 开发者怀疑 heyi 模型或隧道异常时 | 在终端面板运行（沙箱内 ssh 被拒）；ssh 别名 `heyi-lan` |
| `core/scripts/probe_cheap_models.py` | 实测 compaction / memory flush 候选模型：同一段对话各跑 N 次，看耗时与输出是否可用 | 开发者选廉价模型时 | `~/.yoli/model-relay.token`（只读取不打印）；中继默认 `http://127.0.0.1:18790/v1` |
| `core/scripts/persona_eval.py` | persona 行为离线评测：用真实系统提示和工具表问一次真模型，打印回复和工具调用，人工判 | 开发者改人设提示词后 | 会调真模型；`build` 在本机拼请求，`run` 要 Python 3.11+（在 heyi 上跑）；只读 `~/.pam/config.toml` 首个 provider，不写 PAM 数据 |
| `core/scripts/reply_style_eval.py` | reply-style 行为离线评测：用真实系统提示和工具表问一次真模型，做机械检查（破折号、emoji 数、气泡数、繁简、中英），其余人工判 | 开发者改回复风格提示词后 | 会调真模型；只读 `~/.pam/config.toml` 首个 provider，不经过 PAM、不写 PAM 数据 |
| `core/scripts/prompt_size.py` | 量「聊天受众下系统提示 + 工具 schema」的总字数，改提示词 / 工具定义前后各跑一次对比 | 开发者改提示词或工具定义时 | `cd core && PYTHONPATH=src`；临时数据目录起 App（假 LLM、不连网、不碰线上库） |
| `core/scripts/bench_loop_stall.py` | 测「事件循环被同步重活卡住」：边调 RPC（`goals.list`、`memory.page`、`memory.retract`、`memory.forget`、`memory.reindex`、遗忘工具）边量事件循环晚醒，超 1 s 的写栈日志 | 开发者做卡顿优化前后对比时 | 线上数据的副本（会被改，每次重拷）；副本里要有 `pam.db` / `workspace`；不调模型 |
| `core/scripts/profile_forget_sweep.py` | 在数据副本上量一次「记忆页删一条」连带清理（`forget.cascade` → `forget_run.run`）各段耗时；只读，不写库 | 开发者排查遗忘慢时 | `cd core`；数据副本目录 + `claim_id` |
| `e2e/first_run/turn_probe.mjs` | 直接走 WS 发一句话，打印这一轮每类事件第一次到达的毫秒数，看「首字前的时间花在哪」 | 开发者查首字慢时 | Node 22+；局域网免登录的临时 Core 入口 |
| `e2e/prompt_prefix/chat_probe.mjs` | 同一会话里按顺序发一组话，每轮打印首字与整轮结束毫秒数和回复，配合 `e2e/first_run/llm_tap.py` 看前缀缓存命中 | 开发者改提示词前缀前后对比时 | Node 22+；局域网免登录的临时 Core 入口；每行一句话的文件 |
| `ops/gov_build.sh` | 治理版构建唯一入口：显示版本 / build 号 / 提交号由 `ops/variants.json` 与 HEAD 算好，转给 web / mac / windows / android / core 的构建 | 开发者打 rcN-gov 之后构建各端治理版时 | 工作树干净；mac 建议 `PAM_SIGN_IDENTITY=-`；android 设 `REMOTE_HOST=daheng` 走 daheng |
| `ops/release/tools/worktree_sweep.sh` | 本机 git worktree 巡检 / 清理：默认只报告（TSV），`--apply` 才删且先备份 | 开发者本机 worktree 堆多了时 | 本机；仓库与基线分支可用 `--repo` / `--base` 指定 |

## 部署 / 网络 / 上线验收

| 路径 | 用途 | 谁在什么时候跑 | 前提 |
|---|---|---|---|
| `ops/check_public_entry.py` | 验收 Familiar 公网入口：公网不免登录、局域网令牌能从公网刷新、WS hello 与 `core.status` 通、新设备走 `login_request` → 局域网设备允许 → `login_poll` | 改完公网入口后，开发者验收 | `cd core && uv run`；本机能到局域网；ssh 组里的主核（清理测试令牌）；公网直出时设 `PUB_IP` |
| `ops/check_big_file.sh` | 测大文件经公网入口上传（`POST /v1/files`）、下载（`GET /v1/files/{id}`，含 Range 续传）的速度和成功率；跑完删测试文件和设备 | 开发者改文件传输后在线上测 | curl、python3、`ops/secrets/ha_group.env`、ssh 主核 |
| `ops/check_resumable_upload.py` | 线上验收分块续传：传 > 100 MB 文件，传到一半故意断开，从 Core 报的 offset 接着传，下载校验 sha256 | 开发者改分块上传后在线上验收 | `cd core && uv run`；本机能到主核局域网；ssh 组里的主核 |
| `ops/share_net.sh` | 给服务器组里每台云电脑开通「分发网络」（Core 出站长连接到中继）：写中继令牌与 `[gateway]` 配置；`--check` 只读、`--remove` 撤销 | 运维给新云电脑开通分发网络时 | `ops/secrets/ha_group.env`、中继密钥文件、openssl、ssh 别名 |
| `ops/deploy/install_test_service.sh` | 装 / 启用 / 重启远端独立测试单元 `pam-core-test.service`（`--apply` 才写单元）；打印 `is-active` 与唯一探针 `GET /v1/health` 回执，正式单元只读；同时把 `check_code_provenance.sh` 装到远端 `~/.local/share/pam-deploy/`（单元 `ExecStartPre` 指它，venv 指回正式源码时服务拒启） | 运维在 heyi 首次落地测试服务、或改了 `ops/deploy/pam-core-test.service` 模板与 profile 后重装时 | ssh 别名（profile 的 `DEPLOY_HOST`）、远端 systemd --user；已用 `ops/deploy/deploy.sh` 检出过代码；默认只打印、不连远端 |
| `scripts/deploy_test_env.sh` | 环境 Profile 驱动的 Git 部署薄入口（真逻辑在 `ops/deploy/`）：Mac 只把目标提交推到远端 bare mirror，远端自己 fetch 后 `--detach` 检出；restart 只打 `*-test.service`，正式实例（18810 / `~/.pam-heyi` / `pam-core@prod.service`）只做只读探测；成功判据四条——远端检出 HEAD == 目标提交、代码落点自证 restart 前后各一次、`GET <CORE_HEALTH_PATH>` 的 `ok=true` 且提交号相符、单元 active | 运维把某个提交装到远端测试服务、或 `--rollback` 回退上一次部署时 | profile（`ops/deploy/profiles/heyi.env`）齐全、ssh 别名可连、远端 `systemd --user`、远端能 fetch 到 `MIRROR_URL`；不带 `--dry-run` 就是真部署 |
| `ops/cn_bbr.sh` | 国内入口隧道走家宽跨网出口时，只对隧道对端加一条 `congctl bbr` 路由（装 `familiar-cn-bbr.service`）；默认只读检查，`--apply` 安装 | 运维处理国内入口慢时 | ssh 服务器组；`--apply` 才改服务器；`--restart` 会让国内入口断线重连约 3 秒 |
| `ops/test_release_seq.sh` | `ops/release_seq.sh` 自测：三段号行为不变，四段号 `commit` / `next` 可用，VERSION 为四段（0.4.0.1）走通；版本号格式权威在 `ops/lib/variant_version.py`（用例表 `ops/lib/version_cases.json`） | 开发者改发版计数脚本后 | bash；只用临时计数器和临时 VERSION |
| `ops/test_cn_path_check.sh` | `ops/cn_path_check.sh`（国内路径探测）自测：本地假 HTTP 服务 + 假 ssh | 开发者改国内路径探测后 | bash、python3；不联网、不碰真机器 |
| `ops/test_mirror_probe.sh` | `ops/mirror_probe.py` 自测 + `release_ota.sh` 写 mirror 那段的 dry-run | 开发者改 mirror 探测后 | bash、python3；不联网、不碰真机器 |
| `e2e/own_machine/integrate.sh` | 「用自己的机器当 Core」集成分支：把 `BRANCHES` 里的分支按顺序 merge 进 `claude/own-machine-integration`；冲突即 `merge --abort` | 开发者重建该集成分支时 | 在集成分支的 worktree 里；基于 `origin/main`；`--reset` 先重置 |

## 真模型验收 / 端到端场景

| 路径 | 用途 | 谁在什么时候跑 | 前提 |
|---|---|---|---|
| `core/scripts/collab_live.py` | 协作类模块真模型冒烟：跨会话通信、工作流、多 Bot 群聊、消息频道各跑一条主路径并自动判定（该模块暂缓，脚本原地保留） | 开发者验协作类功能时 | `cd core && uv run`；`~/.pam/config.toml` 里的模型（默认 heyi Qwen 隧道）；临时数据目录 |
| `core/scripts/companion_live.py` | 陪伴层真模型验收：对话、记忆整理、主动推送、夜间复盘 / 成长、画像、英文实例，`ROUNDS` 看稳定性 | 开发者改陪伴层后 | `cd core && uv run`；可用模型（默认 heyi Qwen）；不连网关、不起调度器 |
| `core/scripts/feed_stream_live.py` | 动态无限流真跑：真实公开源 + heyi Qwen，采一轮、连刷 N 批，打印每张卡与耗时 | 开发者改动态流后 | 临时 `PAM_HOME`；heyi Qwen 隧道 `127.0.0.1:18792`；能直连 36氪 / B 站等源 |
| `core/scripts/pipeline_quality_live.sh` | 管线质量真实对比：对真实模型跑 feed / skill 审计 / 点子执行 / 主动推送，打印各自质量指标 | 开发者改管线前后对比时 | uv；heyi Qwen 隧道；`PQ_DIR`、`PQ_LANG`、`PQ_ONLY` 环境变量 |
| `core/scripts/share_interop.py` | 分享方 Core 对真共享算力中继（wrangler dev）跑 `share.create` → 兑换 → 流式请求 → 超限 429 → `share.kick` → `share.revoke` 后 401 | 开发者改共享算力或中继 worker 后 | 本机 `npx wrangler@4 dev --port 8799`；`relay/share/ref_client.py`；不连外网 |
| `core/scripts/share_first_message_probe.py` | 朋友口令兑换后第一条消息的耗时探针：同进程起分享方与接收方两个 Core，兑换后发第一、二条消息并打印各步时间 | 开发者查朋友端首条消息慢时 | 在 daheng 的同步目录里；真模型 + 真共享通道；临时口令跑完撤销 |
| `core/scripts/ws_browser_live.py` | 云电脑实时画面 + 接管冒烟：开云端浏览器窗口 → `browser_stream.attach` → RFB 握手收一帧 → takeover → heartbeat → release → `end_and_release` | 开发者改云浏览器画面 / 接管后 | `PAM_URL`（服务器局域网 18810）；Core 为 xvfb 模式 |
| `e2e/mvp/run_t7.py` | 对已部署 Core 跑 MVP 样例 T7（猫抓板打地鼠：一句目标 + 四轮修改），可并行 T8 调研，首轮后断线重连；每轮存产物与试玩结果 | 开发者做 MVP 验收时 | `--url` 指向 Core；试玩要 playwright；对在用的 Core 只开旁聊、结束后清理本次会话与令牌 |
| `e2e/mvp/t4_fake_phone.py` | T4「相册来了一批素材」用的假安卓节点：按真机协议登录、`node.register`、上报相册、回 `photos.*`，之后记下主动产出的预览卡并可回复 | 开发者验相册素材场景时 | 只连临时 Core（不要对在用的 Core 跑）；素材副本目录、`--meta`、`--phone-dir`、`--out` |
| `e2e/own_machine/scan_join.py` | S5 扫码接入端到端：电脑 Core（回环）`relay.enable` → `devices.pairing.create` 拿链接，手机一侧解链接、经中继 Noise 握手登录，同一个码再用被拒 | 开发者改扫码接入后 | `core/` 下、`PYTHONPATH` 带 `src`；`--core` 本机 Core；中继地址 |
| `e2e/own_machine/test_detect.sh` | 「用自己的机器当 Core」引擎检测（`detect_engines.sh`）测试：各用例隔离临时目录；`detect_engines.sh` 未合入时全量 SKIP | 开发者改引擎检测后 | python3、lsof、bash；不需要 node / uv / 中继 |
| `e2e/own_machine/test_install_retry.sh` | 验证 `install_core.sh` 失败后的步骤续装、STEP 协议、`--no-relay` / `--extra-host`、`--background` / `--poll` | 开发者改安装脚本后 | bash、python3；git / uv / curl / systemd 全用临时桩，不联网 |

## 灵感包制作

| 路径 | 用途 | 谁在什么时候跑 | 前提 |
|---|---|---|---|
| `ops/inspiration_publish.py` | 验收通过且有录屏后，把一个灵感包升为 published（填 media / evidence） | 灵感包制作者在包验收后 | `--db <PAM_HOME>/pam.db`；该 Core 库里这次运行 `succeeded` 且有 `acceptance_result`；`media/recording.json` |
| `ops/inspiration_record.py` | 录下一次灵感演示运行的真实 Familiar 网页会话，导出 `demo.mp4` / `demo.gif` / `poster.png` 进包 | 灵感包制作者录屏时 | core venv 的 playwright + Chromium、ffmpeg；`catalog_id`、`run_id`、`session_id` |
| `core/scripts/inspiration_promote.py` | 把 `inspiration_demo_run.py` 验收通过的包升为 published；只升不降 | 灵感包制作者在验收后 | 包内 `evidence/demo-run/receipt.json` 与 `catalog.json` 的 `run_id` 一致 |
| `core/scripts/inspiration_showcase.py` | 把分流表里 `kind=reuse_media` 的条目改为 showcase：拷入旧灵感库示意录屏，source 换成可公开引用；默认只打印计划 | 灵感包制作者整理旧库时 | ffmpeg、旧库 `DEMOS` 目录、分流表 `TRIAGE`；`--apply` 才执行 |

## CI / 开发工具

| 路径 | 用途 | 谁在什么时候跑 | 前提 |
|---|---|---|---|
| `ops/ci/pr_checks.sh` | 列出一个或多个 PR 最新提交上 core / web / android / macos 四项检查的状态 | 开发者合并前看 PR 检查时 | gh 已登录、python3；API 偶发断连自动重试 |
| `ops/ci/setup_runner_linux.sh` | 在 Linux 机器上装 GitHub Actions 自托管 runner（标签 `pam`）和 JDK 17、Node、uv、Android SDK，runner 作 systemd 服务常驻；默认只打印命令 | 运维新增 Linux runner 时 | gh 已登录；终端面板运行（沙箱内 ssh 被拒）；ssh 别名；`--apply` 才执行 |

## Android 截图 / 核对脚本

| 路径 | 用途 | 谁在什么时候跑 | 前提 |
|---|---|---|---|
| `android/scripts/shots_session_comm.sh` | 跨会话通信的 Android 截图（对照 Figma「7 跨会话通信」）：本机临时 Core → 模拟器装 debug 包 → 截 6 张（该模块暂缓，脚本原地保留） | 开发者改跨会话通信界面后 | 通过 `emu_slot.sh` 拿模拟器锁；Android SDK、JBR、uv；只连本机临时 Core（`10.0.2.2:18810`） |
| `android/scripts/shots_diaries.sh` | 日记页的 Android 截图：列表浅 / 深色、触底加载、详情、写今天进行中 / 完成、模块关着时的抽屉和深链 | 开发者改日记页后 | 通过 `emu_slot.sh`；Android SDK、JBR、uv；脚本自己起 `android/mock/mock_core.py` |
| `android/scripts/c0_backfill_check.sh` | C0-2 端到端核对：模拟器连本机临时 Core，往系统通讯录 / 日历塞几条，授权后看首次回填是否写进 observations（`android.contacts` / `android.calendar`）；不截图 | 开发者改手机回填后 | 先打 `assembleCnDebug` 包（走构建锁）；通过 `emu_slot.sh`；Android SDK、uv、sqlite3；临时数据目录 `/tmp/pam-c0-2-core` |

## macOS 自测脚本

| 路径 | 用途 | 谁在什么时候跑 | 前提 |
|---|---|---|---|
| `macos/scripts/smoke_menu_actions.sh` | 在正在运行的 Familiar（Mac）上逐个点原生菜单里转给页面的项，读 WebView 地址 / 文字，判断动作在页面就绪后真的执行；退出码 = 失败项数 | 开发者改菜单转发后 | Familiar 已登录、主窗口开着；终端有辅助功能权限；swiftc |
| `macos/scripts/test_typecheck_app.sh` | 整个 Mac App 的类型检查：`swiftc -typecheck` 全部源文件，不生成产物 | 开发者合并分支、改共用类型后 | Command Line Tools 的 swiftc |
| `macos/scripts/test_ssh_connection.sh` | `SSHConnection.swift`（代用户 ssh）单测：子进程用假的，不连远端 | 开发者改该文件后 | swiftc；只用临时 UserDefaults suite |
| `macos/scripts/test_bundle_install_script.sh` | 测 `build_app.sh` 里的 `copy_install_core` 函数（source 后跑三个场景） | 开发者改打包脚本后 | bash |
| `macos/scripts/test_credential_vault.sh` | `CredentialVault.swift`（服务器凭据库）单测 | 开发者改该文件后 | swiftc；临时 UserDefaults suite 和测试专用钥匙串 service |
| `macos/scripts/test_entry_kind.sh` | 入口类型判断和公网回退单测（`DesktopCore.swift` 的 `RosterEntry.kindOf` / `isPublic` / `publicDirect` / `httpBases`） | 开发者改入口判断后 | swiftc；全用编造地址 |
| `macos/scripts/test_firstrun.sh` | `FirstRun` + `OwnMachineEntry` 单测 | 开发者改首次运行后 | bash；独立 UserDefaults suite 和 Keychain 服务名 |
| `macos/scripts/test_desktop_deploy.sh` | 在临时目录验证桌面部署配置与安装器 dry-run，不启动 Core、不调 `launchctl` | 开发者改桌面部署后 | Python 3.12+ pytest / uv、Swift compiler |
| `macos/scripts/test_engines_view.swift` | `EnginesView` 纯逻辑测试（替身写法，不编真文件）：显示名映射、确认卡、启动文案、模型显示名、手动填地址才能「测试并完成」 | 开发者改引擎页逻辑后 | `swift` 解释执行 |
| `macos/scripts/test_custom_entry.sh` | 自选入口（设置 › 用我自己的机器）持久化与优先级单测 | 开发者改自选入口后 | swiftc；独立 UserDefaults 域 |
| `macos/scripts/test_keep_awake.sh` | 验证 `run_core.sh` 的「保持这台电脑常开」：Core 在跑就起 `caffeinate`、`keep-awake-off` 文件控制停起、Core 退出它跟着退 | 开发者改常开逻辑后 | bash；`caffeinate` 是桩，不碰本机电源设置 |
| `macos/scripts/test_notify.sh` | `NotifyText.swift` / `NotifyAuth.swift` 回归测试：通知文字清洗与 Android 同口径、通知授权各申请一次 | 开发者改通知后 | swiftc；临时 UserDefaults suite |
| `macos/scripts/test_run_core.sh` | 验证 `run_core.sh` 装依赖的几条路：包里带 wheel、换镜像、装不上用上一版环境并记 `deps-status.json`、没有 Python 按 `python_mirrors` 换源 | 开发者改本机核启动脚本后 | bash、Python 3.12；uv 和 Core 是桩；镜像是本机临时 `http.server`；不联网 |
| `macos/scripts/test_endpoints_config.sh` | 校验官方站点 / 中继 / 登记口令的默认内容来自构建配置（`package_core.sh` 生成 `core/familiar.env`），Info.plist 无地址键 | 开发者改地址配置后 | python3、rsync；不编译、不启动 App |

## 用途不明

没有：60 个脚本开头注释都写明了用途。
