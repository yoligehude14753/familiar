# Familiar 关键设计索引（F31）

system prompt、回复风格、主动性、记忆、soul、表情回应这些关键设计，每一项都拆成可单独修改的“设计单元”，登记在 `core/src/pam/prompts/REGISTRY.toml`。代码只通过 `pam.design` 读取，不在逻辑里写死文本或参数。每个领域在本目录有一份 `<领域>.md`，写清楚这个领域的设计。

**当前架构与决定的两个活入口**：项目现状、里程碑与有效决定看 [ARCHITECTURE_FEATURE_LEDGER.md](../../ARCHITECTURE_FEATURE_LEDGER.md)；关键来龙去脉、模块边界、跨 track 契约、拒绝的反模式与待签字项看 [DECISIONS_AND_BOUNDARIES.md](DECISIONS_AND_BOUNDARIES.md)。不再新建同义总览 / 平行大部头；本目录领域文档是功能契约，过期稿不删但必须标历史/替代来源。

功能模块（哪些功能能单独开关、关掉时 Core 拿掉什么、怎么加新模块）另见 [modules.md](modules.md)，注册表在 `core/src/pam/modules/REGISTRY.toml`。

已过期、只供查历史的文档移到 `docs/design/archive/`（每份开头写明哪天的结构、被哪份现行文档取代）；被代码注释 / 外部文档引用的旧稿保留原路径，但在页头加历史/替代来源横幅。

## 领域与负责模块

单元 id 的前缀就是领域。REGISTRY.toml、`policies/<领域>.toml`、`docs/design/<领域>.md` 都按这张表归属。标“推定”的由协调者确认。

| 领域 | 负责 | 范围 |
|---|---|---|
| design | B:registry | 注册表、加载器、覆盖与热加载（本文件） |
| persona | B:persona | 身份、为谁工作、常驻文件说明与按会话的人设变体、SOUL / IDENTITY / AGENTS / TOOLS 模板、签名 emoji 冷却、外部改动通知（`policies/persona.toml`，`docs/design/persona.md`） |
| reply | B:reply-style | 写作风格、简短、追问、格式、分气泡（`<message_break/>`）、一键选项、输出语言、语音回复（`policies/reply.toml`，[reply.md](reply.md)） |
| reactions | B:react-core | 表情回应与引用回复（`policies/reactions.toml`） |
| soul | B:soul-engine | soul 状态（`policies/soul.toml`） |
| avatar | B:soul-avatar | 顶部 soul 形象的造型、mood、动作、点击、气泡、降级（`policies/avatar.toml`，客户端经 `design.policy.get` 读，[avatar.md](avatar.md)） |
| proactive | B:proactive-design | 主动性、投递回合、HEARTBEAT、主动消息偏好、主动推送管线 |
| memory | B:memory-design | 记忆块、检索、保管、纠正、遗忘、记忆管线、USER.md / MEMORY.md 模板（`policies/memory.toml`，`docs/design/memory.md`） |
| context | B:memory-design | 上下文管理、compaction、旁聊范围（`policies/context.toml`，`docs/design/context.md`） |
| turn_context | B:memory-design（推定） | 本轮上下文消息：每轮现算的时间、记忆检索、清单、目标、本轮指令放在这一轮输入前面，系统提示和工具定义跨轮不变（[prompt-prefix.md](prompt-prefix.md)） |
| diary | 自定 | 每日日记：提示词、长度、读哪些会话（`policies/diary.toml`，[diary.md](diary.md)） |
| feed | B:feed-prompts | 信息流管线与讨论会话；卡片文字分给用户看的和 Familiar 自己读的两层（`policies/feed.toml`，[feed.md](feed.md)） |
| ideas | B:ideas-prompts | 点子管线与执行会话 |
| goals、tasks | B:goals-tasks-prompts | 目标与 todo、定时任务 worker |
| loop | B:goals-tasks-prompts | 目标的持续推进（loop）：工作状态、三种推进方式、一圈的规矩、系统预设目标、后台的统一闸（`policies/goals.toml` 的 `[loop]`、`[background]`，[loop.md](loop.md)） |
| tools、subagent | B:tools-subagent-prompts | 工具、工作区、产出规则、子 agent、后台交回 |
| pipeline | B:tools-subagent-prompts（推定） | 管线步骤共用的框架块 |
| safety | B:safety-diligence | 安全与审批、尽职、把事做完 |
| relationships、skills | B:relationships-skills | 人物关系页、skill 与连接器、skill 审计 |
| trace | trace | 模型思考流推送与入库、工具步骤一行摘要、turn.status、每个模型的思考模式开关（`policies/trace.toml`，[trace.md](trace.md)） |
| restraint | G4 companion（承诺账本与克制） | 对话内克制块、答应的事怎么兜底（不再按词表检测）、以前的 promises.jsonl（`policies/restraint.toml`，[restraint.md](restraint.md)） |
| approvals | A3:cards-approval | 审批卡等待时长（`policies/approvals.toml`；卡片与作用域见 `specs/cards-approval.md`、`proto/CONTRACT.md` approvals 段） |
| intent | B:goals-tasks-prompts（推定） | 任务理解（`brief.write`、输入框上方的理解卡、派子 agent 时带上；`policies/intent.toml`，[intent.md](intent.md)） |
| vision | vision-guard | 送模型的图片尺寸能力表、视觉服务端出错的认法与冷却（`policies/vision.toml`，[vision-guard.md](vision-guard.md)） |
| presence | mac-presence | 设备没答心跳时怎么办：在线 / 没响应 / 断开三种状态、按平台的判定门槛、要用设备前先试一次、问其他 AI 工具进度先看已采集的会话记录（`policies/presence.toml`，[presence.md](presence.md)） |
| alignment、studying、self_improvement | B:self-improvement | 夜间复盘、夜间学习、安静时刻、“你怎么成长”（[self_improvement.md](self_improvement.md)） |
| llm_kinds | llm-kinds | 每种会调模型的事（kind）用哪个模型、参数、允许的工具、输出格式、重试（`policies/llm_kinds.toml`，[llm-kinds.md](llm-kinds.md)） |

## 0.3.9.5 提示词瘦身（各领域文档里的旧块名对照）

主聊天系统提示照 参考项目 的写法收短：一节管一件事，每条写「什么情况用哪个工具」，细则留在工具说明和 skill 里。各领域文档里提到的下列块已经合并，以这张表为准：

| 旧块 | 现在在哪 |
|---|---|
| `shared/outputs` | `shared/artifacts`（做东西和交付） |
| `shared/identifiers`、`user_chat/due_diligence`、`user_chat/taking_ownership` | `shared/tools`（怎么做事） |
| `shared/injection`、`shared/privacy` | `shared/safety`（安全和隐私） |
| `shared/injection_detached`、`shared/privacy_detached`、防钓鱼后台版 | `shared/safety_detached`（`shared/anti_phishing_detached` 只剩浏览器 agent 用） |
| `shared/stop_report` | `shared/approvals`（审批和停止） |
| `user_chat/memory_search`、`shared/memory_custody`、`user_chat/memory_correction`、`user_chat/forgetting` | `user_chat/memory` |
| `shared/writing_style_brevity`、`shared/writing_style_follow_ups`、`shared/restraint` | `shared/writing_style` |
| `shared/message_breaks` | `shared/formatting` |
| `user_chat/offer_options` | `shared/presentations`（卡片和选项） |
| `user_chat/follow_through` | `user_chat/proactivity` |
| `user_chat/live_information` | `shared/browser_routing` |
| `user_chat/how_you_evolve`、`user_chat/explain_background` | 删除（后台作业不需要模型知道；解释来历用 `memory.explain` 的工具说明） |

工具侧：`cron`、`artifact` 两组和 `phone.use` 常驻（`policies/tools.toml [loading]`），懒加载组在 `tool_search` 里的一句话可在 `[loading.summaries]` 里写。

## 单元怎么登记

`REGISTRY.toml` 每条 `[[unit]]` 写 `id`、`kind`、`path`、`used_by`、`source`、`editable`、`notes`。字段含义和路径基准写在文件头注释里。`source` 不清楚时写 `"unknown"`，由负责模块补上。prompt 文件都**原地不动**，注册表只做登记。

加一个单元：
1. 把文件放进包内（prompt 放 `prompts/` 下，参数放 `prompts/policies/<领域>.toml`）。
2. 在 REGISTRY.toml 对应领域的分段末尾追加一条。
3. 跑一次 `uv run pytest tests/test_design.py`。它会检查字段是否齐全、id 有没有重复、路径是否存在、包内 prompt/policy 和人设模板有没有漏登记，以及 blocks 的 `used_by` 和 `prompts.LAYOUTS` 是否一致。

## 加载器 API（`core/src/pam/base/design.py`）

```python
from pam import design

design.prompt("reply.style") -> str          # 按 id 读文本单元当前生效的原文（{{变量}} 不渲染）；未知 id 抛 KeyError
design.text("blocks/shared/writing_style.md") -> str  # 按包内相对路径读；prompts.load / render / assemble 都走它
design.policy("proactive").get("speak_up", "worth")        # 读参数；点号取嵌套表：.get("quiet_hours.start", "23:00")
design.policy("proactive").as_dict() -> dict          # 合并后的全部参数（副本）
design.units() -> list[dict]                 # 全部单元 + effective / active_path / default_path / override_path / error
design.where("persona.soul") -> dict         # 单个单元的同一组信息
design.check() -> list[str]                  # 注册表自检，空列表 = 没问题
design.configure(design_dir, workspace)      # App 创建时调用一次，业务代码不用管
```

`policy(...)` 每次调用都会按 mtime 复查文件，所以要在用到参数的地方现取，不要在 `__init__` 里存下来，否则热加载不生效。`get(键, 默认值)` 遇到三种情况会返回默认值：键不存在；值和默认值类型不符（int 可以当 float 用，bool 只认 bool）；两个文件都没有。类型不符时只记一次警告。

## 运行时覆盖与热加载

- 覆盖目录是 `<data_dir>/design/`，主服务器 上就是 `~/.pam/design/`。里面的相对路径和包内 `prompts/` 一致。例如 `~/.pam/design/blocks/shared/writing_style.md` 覆盖 `reply.style`，`~/.pam/design/policies/soul.toml` 覆盖 soul 参数。具体该放在哪里用 `pam design where <id>` 查。
- 读文件时按 `(mtime, size)` 判断要不要重读。文件改了，下一次拼提示时就会读到新内容。主聊天每轮都会重拼系统提示，所以改动在下一轮对话生效，不用重启或部署。
- prompt 覆盖整份替换。policy 覆盖按键深合并：覆盖文件只写要改的键，其余键继续取包内默认值。
- 覆盖文件读不了（不是 UTF-8，或 TOML 语法错误）时，这份覆盖整份忽略，回退到包内默认值，并在 `pam design list` 里标出原因。注册表本身读坏时，对话照常进行（按“可覆盖”处理），`pam design list` 会报错。
- `editable = false` 的单元（结构槽位、被代码解析的块）不接受覆盖文件。
- 没登记的路径和 `editable = false` 的单元，它们的覆盖文件会列进 `stray_overrides`，多半是路径写错了。
- persona_file（SOUL.md 等）的运行时副本是工作区里的同名文件（`~/.pam/workspace/`），直接改文件或用 `memory.files.put` 都可以。workspace.py 里的模板只在工作区还没有这个文件时写入一次。主服务器 上改之前先备份。

查看（只读）：`pam design list [--json]`、`pam design show <id>`、`pam design where <id>`；RPC `design.list`（见 proto/CONTRACT.md），给设置页“关于”或开发者入口用，不进普通界面。

## 来源（registry 模块）

按 brief 的顺序逐个查过：
2. 其他产品：grok bot 的 `agent-avatar`（grok-bot-replica 的 box-dump）按 `mtime:size` 指纹缓存文件，并把路径限制在目录内。热加载判断和路径校验参考这个结构，代码是自己写的。today、qwen（qwen-go-re）、芙崽和陪伴类档案按“热加载 / override / 远程配置 / registry”等关键词查过，没找到 prompt 注册或运行时覆盖的机制。
3. 开源原文：想用 grok search 查 OpenClaw 工作区文件每轮注入的原文，上游返回 429 限流，没查到。本模块没有复用任何开源文本。
4. 自定：REGISTRY.toml 的字段和 kind、`check()` 的校验项、policy 深合并与类型不符时回退、`editable`、`stray_overrides`、领域负责表。

## 领域文档模板（复制成 `docs/design/<领域>.md`）

```markdown
# <领域>：<一句话说这个领域管什么>

## 它干什么
用户能感知到的行为，以及什么时候触发。

## 组成单元
| id | kind | 文件 | 作用 |
|---|---|---|---|
| <领域>.<名字> | prompt_block | prompts/blocks/... | ... |
| <领域>.policy | policy | prompts/policies/<领域>.toml | 可调参数，见下 |

## 参数（policies/<领域>.toml）
| 键 | 默认值 | 含义 | 改大 / 改小会怎样 |
|---|---|---|---|

## 来源
- 用到的来源，写到节号或文件。
- 原样复用：文件、项目、版本、许可证（文件头也要注明）。
- 改写：哪些规则依据闭源原句，改写成了什么。
- 自定：哪些没有来源，是按功能自己设计的。

## 怎么改
改哪个文件或哪个键；主服务器 上用 `~/.pam/design/<path>` 覆盖；用 `pam design where <id>` 确认生效来源。

## 改完的效果
下一轮对话起哪些行为会变；要注意的连带影响（其他单元、客户端、测试）。
```
