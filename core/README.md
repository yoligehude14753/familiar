# pam — Familiar Agent Core

Agent Core，按 Muse 服务端 agent 的结构实现（依据 `muse-agent与模型调用-逆向.md`；设计见 `.kiro/specs/personal-ai-muse/design.md` §3.2、§3.4、§6）。CLI 驱动全部场景；端（web / macOS / Android）经 `pam serve` 网关接入，接口见 `proto/CONTRACT.md`。
需要：uv；模型 provider（本机默认）：heyi Qwen3.8-Flash 的 SSH 隧道 `127.0.0.1:18792`（可选，连不上自动换）、本机 model-relay `127.0.0.1:18790` 和 `~/.yoli/model-relay.token`；云端核见“部署”。数据默认在 `~/.pam`。

## 跑起来

```bash
cd ~/Documents/Familiar147/core
uv sync
uv run pam init          # 建 ~/.pam、默认 config.toml、工作区、内置后台作业
uv run pam doctor        # 列 provider 与模型分工，逐个真实探活
uv run pam setup status  # 问在跑的 Core：模型来源能不能用；autosetup / discover --lan / adopt <地址> 接模型引擎
uv run pam owner set-passphrase                                   # 端登录用的 owner 口令
uv run pam serve --host 127.0.0.1 --host <tailnet-ip> --port 18810 --web-dir ../web/dist   # 网关 + 调度器
```

常用：

```bash
uv run pam chat "帮我建一个每天 9 点的 AI agent 简报定时任务"     # 主聊天（单条永续）
uv run pam chat --side "旁聊一个问题"
uv run pam options pick <wgt_id> 1                                # 选一键选项
uv run pam sessions --show main --hidden                          # 含后台隐藏消息（摘要、handoff、投递草稿）
uv run pam tasks list --all && uv run pam tasks run <job_id>
uv run pam feed prompt set "AI agent 与个人助理领域的新进展" && uv run pam feed generate && uv run pam feed show
uv run pam ideas generate && uv run pam ideas list && uv run pam ideas do <idea_id>
uv run pam ideas like|dislike|dismiss <idea_id>; uv run pam ideas bandit
uv run pam memory consolidate && uv run pam memory diary
uv run pam proactive run [--force] && uv run pam proactive log
uv run pam heartbeat                                              # 按 workspace/HEARTBEAT.md 清单巡检
uv run pam subagents; uv run pam workflows [--run <wf_id>]
uv run pam approvals list; uv run pam approve <id> allow_once     # 另开终端
uv run pam daemon                                                 # 只跑调度器（不起网关时用；和 pam serve 二选一）
uv run pam events --follow
```

## 结构

| 模块 | 内容 |
|---|---|
| `prompts/blocks/<会话类型>/*.md` + `prompts/__init__.py` LAYOUTS | 系统提示积木：user_chat / side_chat / subagent / scheduler_worker / pipeline_step / proactive_delivery，turn_directives |
| `prompts/steps/*.md` | 后台管线各步骤的任务说明 |
| `agent.py` | agent loop、常驻文件注入、compaction（先 flush）、handoff、presentation 绑定、nothing_to_do |
| `tools.py` / `builtin_tools.py` | namespace.function 工具（线上名 `pam__read`），按受众下发；`pam.exec` 限工作区 + 审批 |
| `pipeline.py` | 后台管线骨架：Workflow、`pam.finish_step(schema)`、校验与一次修复 |
| `ideas.py` / `feed.py` / `memory.py` / `proactive_triggers.py` | Ideas、Feed、记忆整理、主动推送（事件触发 + 工作单） |
| `presentations.py` / `subagents.py` | 卡片与 `delta.presentation`；两层子 agent |
| `llm.py` | 模型客户端：按模型名选 provider、流式、fallback、`model_options`（Qwen 关 thinking）、reasoning_content 兜底、元叙述过滤 |
| `gateway.py` / `rpc.py` / `auth.py` | `pam serve`：aiohttp HTTP + WS（hello / last_seq 续推 / req-res / invoke），方法表，口令与令牌 |
| `nodes.py` | 设备节点：`node.register` 登记，`device.invoke` → invoke 帧 → `client.invoke.result`；假节点 echo |
| `voice/` | 语音输入（流式听写、识别模型分发、Core 流式识别） |

模型：`config.toml [[providers]]`（base_url、token_file、models，按模型名选、按顺序试）+ `[models]` 按角色配（默认全部 `qwen3.8-flash-next-gyro-gyro-s`，fallback `claude-opus-5.5`）+ `[model_options]`。网关在 `[gateway]`，后台作业节奏在 `[schedule]`。

## 外部搜索（`[search]`）

agent 的 `browser.search` 工具、动态采集和点子调研都调 `web.web_search`。只有一种策略（竞速），不让用户或模型选：免费后端（默认 grok、bing）同时发出；`backends` 里排在最前、可用的那个有结果就立即返回；只有靠后的后端已经拿到不少于 `min_good` 条时，最多再等 `prefer_wait_s` 秒，之后停掉还没返回的后端。多个后端都返回时按名次加权合并，几个后端都搜到的结果排在前面，同一 URL 只留一条（scheme/host 不分大小写，忽略 `#fragment` 和末尾 `/`），最多 `max_results` 条。没有按次计费的后端，也没有付费兜底。`answer` 取第一个非空的，X 帖子只有 grok 有。全部失败时抛 `RuntimeError("web_search 全部后端失败：grok …；bing …")`，每个后端的原因都写进去。

熔断：某个后端失败或超时后先冷却 `cooldown_s` 秒，期间不再调它；连续失败时冷却时间每次翻倍，最多 `cooldown_max_s` 秒；被限流（后端抛 `RateLimited`，如返回 202/429）时直接冷却 `rate_limit_cooldown_s` 秒；成功一次就清零。冷却状态只存在内存里，重启后清零。所有后端都在冷却时照样全试一遍。grok 的任务一直停在 `status=queued`、超过 `grok_queue_timeout_s` 还没开始时，按失败处理并杀掉脚本，不等满 `grok_timeout_s`。

关键词后端（bing）的结果会做相关性过滤：结果的标题、摘要和网址要盖住足够多的查询词，并且至少命中一个专名（带 `-._` 或数字的词，或驼峰、全大写的词，如 `llama-swap`、`3.14`、`OpenHands`）；对不上的结果丢掉。bing 还会按每个专名单独再搜一次，再把几次的结果合并（服务端抓 bing 时，长查询基本只按第一个词出导航结果）。结果全被过滤掉时返回空结果，并在 `note` 里提示换更具体的词或直接打开目标站点；结果只来自关键词后端时，`note` 也会提醒结果可能不全。

| 配置项 | 默认 | 说明 |
|---|---|---|
| `backends` | `["grok", "bing"]` | 可选 `grok`、`bing`，写别的名字加载配置时报错；重复的去掉。旧配置里的 `duckduckgo`（限流太狠，已删）加载时去掉、不报错。先后顺序就是优先级 |
| `script` / `python` | 空 / `python3` | grok 后端跑的脚本和解释器。脚本路径也可用环境变量 `PAM_SEARCH_SCRIPT`（或 `PAM_GROK_SEARCH_SCRIPT`）给，优先于这里；没配或文件不存在时跳过 grok、用其余后端，不报错也不进冷却 |
| `max_results` | `8` | 合并后的条数上限；每个后端也按这个数取 |
| `grok_timeout_s` | `30` | grok 后端总超时（秒），到点杀掉脚本进程 |
| `grok_queue_timeout_s` | `8` | grok 任务排队超过这么久还没开始就放弃（秒）；`0` 不检查 |
| `bing_timeout_s` | `12` | bing 后端总超时（秒），直连和经出口代理两次尝试共用 |
| `prefer_wait_s` | `25` | 靠后的后端已经够数时，从发起算最多等靠前的后端到第几秒。grok 正常时 10–25 秒出结果；卡在排队的 grok 已被 `grok_queue_timeout_s` 提早放弃，不受这项影响 |
| `min_good` | `3` | 「够数」的条数 |
| `cooldown_s` / `cooldown_max_s` | `60` / `900` | 失败后冷却的起始秒数和上限 |
| `rate_limit_cooldown_s` | `1800` | 被限流后冷却的秒数 |

每个后端的超时都要小于 `[agent] tool_timeout_s`（默认 180），否则 agent 工具会先超时。旧配置不用改：`timeout_s`、`strategy`、`tavily_timeout_s` 不再读取（写了 `strategy` 记一行 INFO）；`backends` 里的 `tavily`（0.3.9.5 删掉的按次计费后端）和 `duckduckgo`（限流太狠，已删）加载时去掉并记一行 INFO，去掉后一个不剩就用默认的 `backends`；`duckduckgo_timeout_s` 不再读取，也不会被报成不认识的键。

bing 后端不要 key：抓 `https://www.bing.com/search` 结果页解析标题、链接（`bing.com/ck/a` 跳转链接还原成目标地址）和摘要，没有 answer。先直连，直连传输层失败、非 200 或没解析到结果时再经 `[llm] egress_proxy` 试一次。`web_fetch` 同样先直连，连不上（本机 / 内网地址除外）再经 `[llm] egress_proxy` 重抓一次；HTTP 状态码（403 等）不重试。

## 部署（单核）

Core 是单核（主备层已删除），一台服务器一个 Core；`ops/deploy_group.sh` 只部署组配置 `HA_SERVERS` 第一台。

```bash
core/scripts/deploy_core.sh heyi            # 预演：只打印命令；加 --apply 才执行，可重复跑
core/scripts/deploy_core.sh daheng --apply
PAM_STANDALONE=1 core/scripts/deploy_mac_local.sh --apply     # Mac 独立核 mac-solo（~/.pam-solo，端口 18820）
```

`deploy_core.sh` 在远端 uv sync 后执行 `python -m pam.conf.deploy_config <节点> --config ~/.pam/config.toml`：只替换 `[[providers]]` 段，其余配置原样保留；结果相同时不写文件。预演会在末尾打印将写入的 providers 段和警告。

| 节点 | 模型 provider | 说明 |
|---|---|---|
| heyi | `http://127.0.0.1:18099/v1`（本机 Strata，无鉴权） | — |
| daheng | `http://127.0.0.1:18792/v1` | 由 systemd --user 单元 `pam-qwen-tunnel.service`（`ssh -N -L 127.0.0.1:18792:127.0.0.1:18099 $QWEN_UPSTREAM`，默认 `heyi`，ServerAliveInterval=15，Restart=always）转发到 heyi。`--apply` 时先测 daheng 能否 ssh 到 heyi；不能就不装隧道，providers 写成空，并警告“daheng 无可用模型” |
| mac-solo | 隧道 18792 + relay 18790（`config.DEFAULT_TOML`） | 不经过 `pam.conf.deploy_config` |

云端没有 model-relay，所以 heyi 和 daheng 上的 fallback 模型 `claude-opus-5.5` 没有 provider，Qwen 不可用时就没有备用模型（部署输出会警告）。两个节点的 Qwen 请求都带 `[model_options]` 里的 `enable_thinking=false`。

## 测试机临时目录清理（`ops/tmp_clean.py` + `familiar-tmp-clean.timer`）

测试机（daheng）上 pytest 的 `--basetemp` 每跑一次全量留 15–17 GB。正路是 `remote_test.sh` / `run_core.sh` 跑完用 trap 删自己的 basetemp；定时器兜底每小时清一次没删掉的。

```bash
ops/install_tmp_clean_timer.sh ai@192.0.2.118             # 预演（默认，也可显式 --dry-run）：只打印将写的单元
ops/install_tmp_clean_timer.sh ai@192.0.2.118 --apply     # 真装：systemd --user 的 familiar-tmp-clean.timer，每小时（CLEAN_EVERY 可改）
ops/install_tmp_clean_timer.sh ai@192.0.2.118 --remove    # 回滚（日志 ~/.local/share/familiar/tmp-clean.log 保留）
python3 ops/tmp_clean.py --dry-run                            # 在测试机上手动预演：只打印将删 / 保留的目录，不删
```

- **只清**：`/tmp/pamt-*`、`/tmp/pt-*`、`/tmp/pytest-of-*/*`、`~/pam-remote-test/*`，目录自身 mtime 超过 `CLEAN_AGE_H`（默认 3）小时、且 `/proc` 里没有进程在用。保留 `core-stall-watch` 和 `final-*` 里最近的 1 个。别的目录（docker、strata、其他项目）不在名单里。
- **为什么不用 `find -mtime`**：`core/tests/test_diskspace.py` 用 `T0=1.8e9`（2027-01）当「现在」，把几个文件的 mtime 写成了 2027-01；清理脚本只看目录自身和直接子项、并且不信晚于现在的 mtime（改用 ctime）。

## 每日冷备（`ops/backup_daily.py` + `familiar-backup.timer`）

Core 自带的备份只在清除 / 导入 / 重置 / 恢复前触发，不会定时做；服务器上要另装每日冷备。

```bash
ops/install_backup_timer.sh ai@192.0.2.118             # 预演（默认，也可显式 --dry-run）：只打印将写的脚本路径和两个 systemd 单元
ops/install_backup_timer.sh ai@192.0.2.118 --apply     # 真装：systemd --user 的 familiar-backup.timer，每天 04:10（BACKUP_AT 可改），loginctl enable-linger 过才会在退出登录后照跑
ops/install_backup_timer.sh ai@192.0.2.118 --remove    # 回滚：停用并删单元和脚本（已做的备份文件保留）
```

- **装在哪**：脚本 `~/.local/share/familiar/backup_daily.py`，单元 `~/.config/systemd/user/familiar-backup.{service,timer}`；备份写到 `~/pam-backups/pam-<主机>-<UTC 时间>.tar.gz`（目录 0700、文件 0600，不会放进 `PAM_HOME`）。
- **做什么**：每个 SQLite 库（`pam.db`、`diary.db` 以及任何位置的库）用在线备份 API 拍快照（WAL 一致，不停 Core）并 `quick_check`，登录令牌表清空；其余配置 / 密钥 / 工作区文件原样进包（明文，靠 0600 保护，不出本机），日志、缓存、模型等跳过。进程自己降到 nice 19 + IO idle。
- **占盘**：只留最新 `KEEP_COPIES` 份（默认 **3**，至少 1；新的一份校验通过才删旧的）。备份后目标盘至少要还剩 `BACKUP_RESERVE_MB`（默认 2048），不够就整份跳过并 `logger` 告警、退出 1，不会写满盘。`--dry-run` 直接看估算体积。
- **看是否在跑**：`python3 ~/.local/share/familiar/backup_daily.py --check`（输出一行 JSON；最新一份超过 `BACKUP_MAX_H`=48 小时、盘剩余低于 `DISK_MIN_MB` 就退出 1，`ops/entry_monitor.sh` 的 `MONITOR_BACKUP_HOSTS` 会定期跑它并告警）；`systemctl --user list-timers familiar-backup.timer`；`journalctl --user -u familiar-backup.service`；`logger` 的告警在 `journalctl -t familiar-backup`。
- **恢复**：停 Core → `mkdir restore && tar -xzf ~/pam-backups/<某份>.tar.gz -C restore` → 把现在的 `PAM_HOME` 改名留底、`restore` 换成 `PAM_HOME` → 起 Core（所有设备需重新登录，令牌没进冷备）。先对解出的 `pam.db` 跑 `sqlite3 pam.db 'PRAGMA quick_check'`。

## OTA 一键升级（Android / macOS / web）

```bash
ops/release_ota.sh            # 构建 web(zh)、Android cn/global、macOS zh/en，生成 build/ota/ota-manifest.json，打印部署命令
ops/release_ota.sh --apply    # 同上并上传到 heyi ~/.pam/dist/、重启 pam-core；可重复跑
```

- 版本号：build 号默认是 2026-01-01 起的分钟数（`PAM_BUILD` 可覆盖），同时写进 Android `versionCode` 和 macOS `CFBundleVersion`；`versionName` = `VERSION` + `+build`。
- 签名：Android 固定用本机 `~/.android/debug.keystore`（`PAM_KEYSTORE` 可换，口令变量见 `android/app/build.gradle.kts`）。换了 keystore 的包不能覆盖安装，只能卸载重装；CI 构建的 APK 用的是 CI 机器的 debug key，不要拿来 OTA。
- 客户端：Android 启动和回前台、macOS 启动和激活时查 `GET /v1/app/manifest`，有更大的 build 就在顶部显示“有新版本 · 立即升级”。Android 下载 APK、校验 sha256 后交给系统安装器（系统确认框绕不开；第一次会跳到“允许安装未知应用”）。macOS 下载 zip、校验、解压后由脚本等旧进程退出再替换 .app 并重开。
- web：`/v1/health` 带 `web_build`（index.html 的 hash），页面重连时发现变了就自动刷新；index.html 返回 `Cache-Control: no-cache`。
- `ops/secrets/ha.token` 不存在时脚本直接退出（在新 worktree 跑时用 `PAM_HA_TOKEN=<主工作区>/ops/secrets/ha.token`），避免生成新密钥覆盖线上。

## 语音

协议见 `proto/CONTRACT.md`「语音」。

- `voice/`：`service.py`（流式听写会话），`rpc.py`（`voice.dictation.*` 方法与 `/v1/ws` 二进制上行帧），`stream_asr.py`（Core 上的流式识别），`asr_dist.py`（识别模型分发）。

## 敏感参数

写路径和数据类中决定身份、归属、约束、审批、模型来源的字段必须显式传入。读接口的可选过滤、分页、展示和失败时收紧权限的默认值不在此限制内。`ToolContext.origin/allow/turn_id`、`Job.owner/origin/via/parent/session_id/delegation_id`、`Run.params`、`Use.constraints`、`Tool.approval`（含 `action_tool`）没有默认值；恢复对象也必须补全。`ALLOW_ALL` 表示不限工具，空白名单表示全部拒绝；无回合用 `NO_TURN`，无约束用 `NO_CONSTRAINTS`，系统来源用 `Origin.SYSTEM`，不能用漏传来表示。

请求里的思考字段按已经选中的 provider（域名和上游模型名）决定。`ctx_limit` 未知返回 `CtxLimit.UNKNOWN`，最终发送层按 `policies/context.toml` 的 `fit.unknown_window_tokens = 8192` 裁剪后发送。运行中心快照 v2 保存 owner；v1 在办快照漏存的属主一次性标为 `OWNER_UNKNOWN`，不推测归属。

`python3 ops/ci/ratchet_sensitive_default.py` 按接口/字段限制新增弱默认值；`--update` 只允许调小基线。已接入 `check_ratchets.sh` 和治理 pytest。确实需要的例外须在声明行写 `# default-ok: 原因`；不引入全量类型检查。

## 验证

```bash
uv run pytest -q                       # 假模型覆盖全部场景
scripts/smoke_live.sh                  # 真实模型，临时数据目录；SMOKE_DIR=… SMOKE_FROM=N 从第 N 步续跑；第 8 步起 pam serve 跑 scripts/ws_smoke.py
uv run python scripts/probe_cheap_models.py   # 压缩/flush 候选模型实测
```

审批照 Muse：只有对外发送（message.send、节点 sms.send 等）和付款要审批；exec、写文件、节点命令、定时任务、点子执行直接执行。message.send 只写入 outbox，不会真发。网关没有 TLS，只应监听 127.0.0.1 和 tailnet 地址（`0.0.0.0` 会被拒绝）。

## 语言 / Language

中文版和英文版是两个独立的发布渠道（cn / global），一个 Core 实例只服务一种语言版本。`config.toml` 的 `[locale] language = "zh" | "en"` 决定该实例 agent 回复、斜杠命令和后台管线产出的语言，默认 `zh`；写 `auto` 或其他值，加载配置时直接报错。客户端不设置语言，也没有 locale RPC。

- 部署：`PAM_LOCALE=en core/scripts/deploy_core.sh heyi --apply` 把远端 config.toml 的 `[locale] language` 写成 en（已有就替换，没有就追加；不设 `PAM_LOCALE` 时为 zh）。
- 对话回合、定时任务回合、压缩摘要和后台管线（feed、ideas、记忆整理、主动推送、heartbeat 简报、关系页、dream、studying、skill 审计）都用实例语言，不看用户消息是哪种语言。
- 提示词本身不翻译。管线步骤的系统提示末尾加一节 `# 输出语言`，对话回合在「本轮指令」里加一条。实现见 `pam/base/locale.py`。
- 斜杠命令的返回文本和定时任务结果标题有中英两套。

## English

pam is the Agent Core of personal-ai-muse, a single-user personal AI that follows the server-side agent structure of Muse. The CLI drives every scenario. Clients (web, macOS, Android) connect through the `pam serve` gateway; the protocol is in `proto/CONTRACT.md`.

```bash
uv run pam init                     # create ~/.pam, default config.toml, workspace, built-in jobs
uv run pam doctor                   # list providers and model roles, probe each one live
uv run pam setup status             # ask the running Core about model sources; autosetup / discover --lan / adopt <url>
uv run pam owner set-passphrase     # owner passphrase for client login
uv run pam serve --host 127.0.0.1 --port 18810 --web-dir ../web/dist   # gateway + scheduler
uv run pam chat "What can you help me with?"
uv run pam feed prompt set "AI agents and personal assistants" && uv run pam feed generate && uv run pam feed show
uv run pytest -q                    # fake-LLM test suite
```

### Output language

- Chinese and English are separate release channels (cn / global). One Core instance serves exactly one language version.
- Set `[locale] language` in `config.toml` to `"zh"` (default, cn channel) or `"en"` (global channel). `auto` and any other value fail at config load. Clients don't set the language and there is no locale RPC.
- Deploy: `PAM_LOCALE=en core/scripts/deploy_core.sh heyi --apply` writes `[locale] language = "en"` into the remote config.toml (replaced if present, appended otherwise; default `zh`).
- Chat turns, scheduled-task turns, compaction summaries and background pipelines (feed, ideas, memory consolidation, proactive delivery, heartbeat briefing, relationships, dream, studying, skill audit) all use the instance language, regardless of the language of the user's message.
- Prompts stay in Chinese. Only an output-language requirement is appended ("Respond in English."). Slash command replies and system messages come in Chinese and English.

## 内部操作的错误规则

内部函数正常返回表示操作已完成。明确没做成抛 `base.outcome.OperationFailed(reason_code, detail)`，可能已生效但确认不了抛 `OutcomeUnknown`。原因码复用所属模块现有词表。`None`、`False`、空集合只能表达成功查询后的“没有”，不能代替查询失败。既有 `NodeError`、`RpcError`、SQLite 异常可以直接传播，不要求修改继承关系。

后续动作依赖的消息、凭证、幂等账必须先存成功。助手回复未落库则整轮失败，不能执行其中的工具。动作前记“待执行”，对外动作使用既有 `run_ledger` 的 `state="unknown"` 并标 `pending`；完成后在同一事务里更新动作账和运行摘要。动作后的写入失败保留这笔待执行账，本次运行不自动重试，通过 `tool_unknown.replay` 请用户确认。手机查询超时不表示手机没有任务，不清恢复凭据。

工具 handler 内部用异常表达失败，执行器边界转换为模型可读的错误结果。`OutcomeUnknown` 转为既有 `status/outcome="unknown"`，同一动作不自动重发。浏览器普通提交在 runtime 明确拒绝时失败，不能报告已经提交。图片识别模型暂不可用保持待识别，不能记完成。

只有失败不影响任何后续决定的通知、统计、预览和过期数据清理可用 `with best_effort("为什么不影响后续", log): ...`。Web 对应 `await bestEffort(promise, '理由')`，不返回业务结果。不得把关键持久化、审批、派发包进 best_effort。取消和进程退出不会被 Python best_effort 吞掉。

`ops/ci/ratchet_swallow.py` 接入既有棘轮入口，计数宽泛捕获后未抛出、返回空值、BLE001 标注、Android hands 宽泛捕获及 ShellClip 的 else、Web 空 catch。基线只减不增，`best_effort` 使用数仅展示。唯一豁免是 helper 本身的捕获；Ruff 同时启用 BLE001/RUF100。现有未迁移点保留行为，由后续批次逐条归类，不因已有数量而允许新增。

离线相关回归：`cd core && UV_OFFLINE=1 uv run pytest tests/test_outcome_rules.py tests/test_ratchet_swallow.py -q`。

## 进度与落盘的先后

游标、seq、额度、投递标记这类「进度」和它所代表的数据，代码评审按下面两条查：

- 状态推进和数据落盘放在同一个写事务里（同一个 `with db.write() as c:`）。做不到的（比如数据在文件里、进度在库里），先落盘，后推进。崩在中间时宁可重做一次，不能出现「进度已经往前走、数据没写成」。
- 清理先删物，后删账，并且可以重跑。删文件、删远端对象成功后才删记录；中途失败，下次再跑同一个清理能接着删完。
- 先查后写的判断（「还剩几个成员」「额度够不够」）放进同一个写事务里查，不在事务外查完再进事务写。
