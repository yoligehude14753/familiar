# 热配置：后台功能总开关、客户端下发配置、一条命令改配置

目标：常改的开关、阈值、文案不再靠发版。改一个覆盖文件，Core 下一次读就生效，客户端经 `hello_ok` / 事件拿到新值；运维用 `hotcfg.sh` 一条命令改全组主备。

本文分三块，和开发分块一致：

1. 后台功能总开关（`policies/features.toml`，`pam/conf/switches.py`）。
2. 客户端下发配置（`policies/client.toml` → `hello_ok.client_config`、`config.updated`）。
3. `hotcfg.sh` 和只读的覆盖清单。

## 1. 后台功能总开关

### 要解决的问题

Familiar 的后台功能各有各的开关，散在各自的 policy 里（`proactive.enabled`、`im_patrol.enabled`、`goals.history.pull`、`bookkeeping.enabled`……），名字和管的范围对不上。典型是 `goals.toml history.pull = false`：它只停了「把候选拉成目标」，读 AI 工具会话、记项目现状照常在跑。想临时停掉一个出问题的后台功能时，没有一个说了算的开关。

### 做法

- `core/src/pam/prompts/policies/features.toml`：每个后台功能一个键，默认全是 `true`。覆盖文件 `<data_dir>/design/policies/features.toml` 只写要关的键。
- `core/src/pam/conf/switches.py` 的 `FEATURES` 登记每个键管什么：
  - 内置作业（`job_id`，`heartbeat-feed-` 这种以 `-` 结尾的按前缀）；
  - 系统预设目标的工作段（`预设:段名`）；
  - `gateway.serve` 里的常驻循环；
  - Familiar 接过来的目标来源（`loop_cfg.origin`）；
  - 别的入口（事件触发、RPC），写在 `entries` 里给维护的人看。
- 和已有开关的关系：功能模块（`modules`）关的是整个功能连同界面；各领域原有的细项开关照旧。总开关只多一道闸，两边都开着才跑。原有开关的默认值和含义一律不变。

### 关了以后会怎样

关掉 = 这个功能什么都不做，不用重启。具体分四种情况：

1. **还没开工的**：
   - 调度器不认领它的作业（`Tasks._module_on`）。
   - 到点的作业顺延到下一次，不补跑关着期间错过的（`Tasks.skip_switched`，`Scheduler.tick` 每拍调）。
   - 内置作业点「立即运行」也不跑，记「没事可做」。
   - loop 不开它的圈，下次时间不动，开回来接着做。系统预设目标只跳过关掉的那一段；每一段都关了，整个目标不开圈。
2. **正在跑的**：开工时 `switches.scope(功能)` 把功能记在 contextvar 里，里面起的子任务跟着继承。下面三处每次都问一遍：
   - 后台让路口 `background.step_yield`；
   - 后台模型调用 `background.model_call`：在途的那次当场撤掉；
   - 每次模型调用 `LLMClient.chat`。

   关了就抛 `SwitchedOff`。它是 `Yielded` 的子类，所以能穿过「某一步出错不挡整条」的 `except Exception`，一直到作业入口才接住，记「没事可做」或 loop 的 `partial / switched_off`，不算失败、不重试。
3. **事件触发的**：各入口自己问开关。
   - 主动消息：`proactive_settings.enabled()` 同时看 `proactive.enabled` 和 `features.proactive`。
   - 消息巡检：`ImPatrol.on()`。
   - 手机读未读：`im_patrol.plan` 回 `enabled=false`。
   - 摘要：`Summarizer.run_now`。
   - 记忆整理：`memory.consolidate` 只放过 `trigger=manual`。
   - 来源自愈：每一轮先看开关。
   - 读其他 AI 助手的会话：`AgentIngest.switched_on()`，覆盖本机读盘、会话结束回调、别的电脑来问 / 推。
4. **数据不丢**：
   - 采集关着时：`put_observations` 回 0、不入库，端上的水位不往前走，开回来从原处接着报。他自己导入的文件（`import.*`）照收。
   - 读图关着时：图片来源的观察留着待读。
   - Familiar 自己建的跟进任务不顺延：一次性的跟进如果顺延，就直接没了，所以开回来补跑一次。

### 不归总开关管的

- 他在等的回合：`agent.run_turn` 对非后台来源把 contextvar 清掉。哪怕是后台的活顺手起的、开关全关着，也照常回答。
- 事件观察者：`EventBus._dispatch` 清掉 contextvar，观察者起的活归它自己的功能。
- 用户在界面上当场让它做的（比如手动刷新动态、CLI 手动整理记忆）。
- 基础设施的常驻循环（调度器本身、迁移、磁盘水位、事件循环探针……），见 `switches.INFRA_RUNNERS`。每个都写了为什么不算后台功能。

### 现在的开关

| 键 | 功能 |
| --- | --- |
| `proactive` | 主动消息 |
| `patrol` | 巡检（留意清单） |
| `im_patrol` | 巡检里过消息、补漏提示 |
| `im_read` | 手机定时读聊天 App 未读 |
| `history` | 跟上你在做的事：读会话段、记项目、候选补开目标、推进拉来的目标 |
| `work_graph` | 事情归到更大的事下面（按项目归类）：理会话时多问的一项、闲时补归类；关着时目标和消息不带整条链 |
| `goal_loops` | 用户目标的 loop |
| `tracking` | Familiar 自己建的跟进任务 |
| `goals_bookkeeping` | 目标记账 |
| `ingest` | 各采集（收观察入库） |
| `agent_ingest` | 读其他 AI 助手的会话 |
| `ingest_summarize` | 摘要 |
| `read_images` | 读图 |
| `ingest_ttl` | 观察到期清理 |
| `memory` | 记忆整理 |
| `memory_review` | 画像复核 |
| `memory_portrait` | 记忆画像 |
| `relationships` | 人物关系页 |
| `alignment` | 夜间复盘 |
| `studying` | 夜间学习 |
| `skill_audit` | 技能每日检查 |
| `diary` | 日记 |
| `quiet_moment` | 安静时刻整理 |
| `feed` | 动态 |
| `ideas` | 点子 |
| `trash_purge` | 回收站到期清理 |
| `self_update` | 服务端更新检查（每天一次的 `heartbeat-self-update`；设置 › 关于里手动查、手动更新不归这里） |
| `source_health` | 来源自愈 |
| `voice_server` | 服务器语音识别（请求路径上的闸门，和 `voice.toml [server] enabled` 同时为真才收） |

「忘掉重写」备份包的机制已删除（08 遗忘修复）：备份包不再重写，恢复 / 导入后按禁用表 `forget_block` 再删一遍（`forget_block.reapply`），不需要总开关。

总开关的扫描只覆盖内置作业、预设目标工作段和 `gateway.serve` 的常驻循环；挂在 `Scheduler.tick` 里的闲时活（如忘掉重写）、请求路径上的闸门（如服务器语音识别）扫不到，漏登记不会让测试失败，要靠合并的人对照本节。

### 新功能必须带总开关

新加后台功能必须带开关，三处都要做到：

- 在 `FEATURES` 登记，在 `features.toml` 加一个默认 `true` 的键。
- 入口用 `switches.scope` 包住，或者问 `switches.on`。
- 写一条「关了确实停」的用例。

`core/tests/test_switches.py` 会扫描下面这些，漏了就失败：

- 两边的键是否对齐，默认值是否全开；
- 每个内置作业、每个预设目标工作段、`gateway.serve` 的每个常驻循环是否都有归属；
- 每个开关是否都有停的用例。

## 2. 客户端下发配置

### 要解决的问题

端上写死的链接、阈值、文案（下载页地址、选路换线的上限、分享卡和装机建议卡的文案）一改就要发三端的版。

### 做法

- `core/src/pam/prompts/policies/client.toml`：列出端上认的全部键，包内值一律是「空」（空字符串、0），空的键不下发，端上用自己打包的默认值。覆盖文件 `<data_dir>/design/policies/client.toml` 写了非空的值才盖过去，改回空或删掉就回到端上默认。包内列全键是为了让 `hotcfg.sh` 按类型校验。
- `core/src/pam/conf/client_config.py`：只下发登记过类型的键（`SCHEMA`），类型不对、没登记、不是 http(s) 链接、阈值不是正数的一律不发，只记一次警告。端上不会因为一处手误拿到怪值。
- 下发：`hello_ok.client_config = {values, rev}`。覆盖文件变了，`avatar.PolicyWatch`（每 2 秒查一次）发 `config.updated {values, rev}`。这个事件用 `emit_ephemeral`：不进事件表、不补推，重连时以 hello_ok 带的整份为准，不会把旧值补推回来。
- 端上：
  - 整份替换并缓存（web localStorage `pam.client_config`；Android `pam_plain` 的 `client_config`）。没连上时用上次的。
  - 每个用到的地方都带本地默认值：`ccText / ccLink / ccNum`（web `lib/clientConfig.ts`），`ClientConfig.text / link / num`（Android `net/ClientConfig.kt`）。
  - 旧 Core 的 hello_ok 没有这个字段：清掉缓存，全用默认值，行为和以前一样。
- Mac / Windows 壳里跑的是 web，跟着 web 走。Mac 原生选路（`EntryHealth.swift` 的 `RoutePick`）另读一份换线上限：`RouteConfig` 从 hello_ok / `config.updated` 取 `values.route`，存 UserDefaults `pam.client_config.route`，旧 Core 没带就清掉。

### 接上的几处

| 键 | web | Android |
| --- | --- | --- |
| `links.download` | 装手机卡片、设备页「还没装？」、首次分流页的下载按钮 | 「在电脑上也装」卡片发出去的下载页 |
| `route.switch_down_max_ratio` / `switch_down_max_cost_ms` | `net.ts shouldSwitch`（Mac 原生 `RoutePick.shouldSwitch` 同） | `AuthApi.shouldSwitch` |
| `media.prefetch_max_mb` / `media.prefetch_off` | —（web / Mac 由浏览器按 Range 取，不预取） | `MediaPrefetch`（net/MediaPrefetch.kt，docs/design/media-fetch.md） |
| `text.<语言>."share.gift_sub"` | 共享算力分享卡（含存成图片） | 没有这张卡 |
| `text.<语言>."install_hint.phone.title/body"` | 「把 Familiar 装到手机上」卡片 | — |
| `text.<语言>."install_hint.computer.title/body"` | — | 「在电脑上也装 Familiar」卡片 |

要加新的文案 id：端上在用到的地方套一层 `ccText('新 id', t('原文'))`，在 `client.toml` 注释里登记。数值或链接还要在 `client_config.SCHEMA` 登记类型。

## 3. `hotcfg.sh` 和覆盖清单

### 要解决的问题

上面两块都靠改服务器上的覆盖文件生效。手动 ssh 上去改容易出三种错：键拼错或类型写错（Core 静默回落默认，看起来像没生效）；主备只改了一台；改坏了不知道原来是什么。

### `hotcfg.sh`

```
hotcfg.sh set features feed false            # 预览：将写到哪几台、feed 改前改后的值、文件差异
hotcfg.sh set features feed false --apply    # 真的写（关掉动态的后台生成）
hotcfg.sh set goals history.pull false --apply
hotcfg.sh set client links.download "https://…" --apply
hotcfg.sh set client 'text.zh."share.gift_sub"' "…" --apply
hotcfg.sh unset features feed --apply        # 回到包内默认
hotcfg.sh diff features                      # 最近一次改动前后、各台是否一致
hotcfg.sh rollback features --apply          # 回到最近一次改动之前；再跑一次 = 撤销回滚
hotcfg.sh get features | list | log [条数]
```

- set / unset / rollback 默认只预览，加 `--apply` 才写，同 `scripts/release.sh`。预览列出将写到哪几台、每台这个键改前改后的值（没写过的标「包内默认」）和文件差异。`--dry-run` 是旧写法，等于不加 `--apply`；两个都给按预览。

- 主机：`source ha_env.sh` 拿组配置的 `HA_SERVERS`（`节点:ssh别名`），脚本里不写主机；`--host 别名,…` 只改其中几台。远端数据目录 `PAM_REMOTE_HOME`（默认 `~/.pam`），端口 `PAM_PORT`（默认 18810）。
- 写之前全部检查完，任何一项不过就一台都不写（退出码 2）：
  - 领域必须是包里有的 `policies/<领域>.toml`，且登记单元不是 `editable = false`。
  - 键必须在包内默认值里（确实是代码会读、包里没写的新键加 `--new-key`）；不能把一整张表当一个值改。
  - 值的类型要和包内默认值一致（布尔 / 整数 / 小数 / 字符串 / 列表；整数位置给小数不行，小数位置给整数可以）。Core 的 `Policy.get` 碰到类型不对会回落默认，写了等于没写。
  - 生成的 TOML 自己再解析一遍，和要写的内容一致才写。
  - 先把所有台的现状读回来；有一台连不上就都不写，免得主备不一致。
- 每台：旧文件备份到 `<PAM_HOME>/design/.hotcfg-backup/<领域>.<时间>.toml`（原来没有文件记 `.absent`）；先写临时文件再改名；删到空就删掉文件；改动追加到 `<PAM_HOME>/design/hotcfg.log`（时间、谁、改了什么），本机另记一份 `~/.pam/logs/hotcfg.log`。「谁」取 `PAM_HOTCFG_WHO`，没有就用 git user.name，加本机名。
- 写完核对：在那台上走回环 `curl --noproxy '*' 127.0.0.1:<端口>/v1/health`（只有本机回环直连才带这个字段，见下），看 `design_overrides` 里这个文件的内容指纹等于刚写的、且 `applied`。Core 没在跑、或是还没有这个字段的旧 Core，只提示、不算失败（文件已经写好，启动或升级后生效）。
- 只在单测里用假主机验过（`core/tests/test_hotcfg_ops.py`：假 ssh 把别名映射到临时目录，假 curl 按那台的覆盖目录回 health）。

### Core 的覆盖清单（`pam/conf/hotcfg.py`）

- RPC `config.overrides`（要登录）：每个覆盖文件改了哪些键、值是什么、Core 吃没吃上（没吃上写原因：包里没有这个领域、解析不了、`editable = false`）；后台功能总开关的现状；当前下发给端上的配置。
- `/v1/health.design_overrides`：`{"policies/<领域>.toml": {sha, applied}}`，只有文件名、内容指纹（sha1 前 12 位）和吃没吃上，不带内容。给 `hotcfg.sh` 核对用。health 不要登录、Core 可能有公网入口，所以只在请求来自 Core 本机回环、且没经过 Noise 隧道 / 中继、公网入口、本机反代时才带（`Gateway.from_this_machine`，转发头见 `RELAYED_HEADERS`）；其余来源的 health 没有这个字段。
- 开发者选项显示 `config.overrides`：web（Mac / Windows 同）按领域列出被覆盖的键和值、applied / ignored、被关掉的后台功能；Android 和同页其他项一样显示原始 JSON。
