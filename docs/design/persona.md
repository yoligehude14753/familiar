# persona：助理是谁、为谁工作、人设文件归谁、怎么演化

完整规格（来源、现状问题、验收例子、未知项）在 内部规格文档（未随仓库发布），规则编号 `P-<区>-<n>` 与它一致。

## 它干什么
- 每轮系统提示里说清助理是谁（价值观固定，名字和样子从 IDENTITY.md 来）、只为用户一人工作。
- 常驻文件 SOUL / IDENTITY / USER / AGENTS / TOOLS / HEARTBEAT 每轮注入，注入前去掉 HTML 注释。
- 名字只写在 IDENTITY.md。SOUL 模板正文不写名字（给用户看的说明放注释里，注入前去掉），用户改名后不会每轮注入旧名字（P-WHO-3）。
- 按会话类型说清人设文件归谁：主聊天和投递回合"就是你、归你演化"；旁聊"同一个你，长期要求才落盘"；子 agent 和定时 worker"是主助理的、只读"。
- 用户明确的长期要求当场写进对应文件、这一条回复就生效，并用一句话告诉他。
- 签名 emoji 是身份标识。顶栏名字胶囊照 参考产品 只显示名字；通知标题、日记署名带 emoji 是自定，待用户确认。最近几条回复用过它，就追加一条冷却指令；流式时 `persona.EmojiHold` 就扣下（冷却期内全扣，否则只放第一个），用户屏幕上不会先出现再消失；正文入库前 `enforce` 再按同一规则去掉并补标点（中文补逗号、英文补句点或空格），改过的段 `delta.message_done` 带全文替换。
- 为什么要代码兜底（F40 10-30 复现，主服务器 现场）：系统提示一轮只拼一次，同一轮里"正在帮你打开淘宝 ✨"之后等子 agent 回来的"淘宝已经打开了 ✨"拿不到冷却指令；点子会话的"做成了 ✨"不在主聊天的历史里；夜间相处总结又写了一条"回应带 ✨"每轮注入。只靠提示管不住，所以 enforce 缺省改为 cooldown。
- 常驻文件在对话之外被改（设置页、别的会话、后台作业），下一轮追加一条改动说明和 diff。
- IDENTITY.md 任何一方改过后发 `identity.updated`；客户端用 `identity.get` 取名字和签名 emoji。两者只给七个字段（`persona.PUBLIC_FIELDS`：name，creature，description，vibe，emoji，tagline，avatar），frontmatter 的 preset、dials 不出 Core。
- 陪伴层（`companion/design.md` §1，#9）：IDENTITY.md frontmatter 存 `preset` 和五个性格旋钮；每轮按旋钮值选 `persona_dials` 一行、带一行你们认识的情况（`acquaintance`，只有事实）拼进本轮指令（不给模型旋钮的数值）；verbosity 只说偏短还是偏详细，不给句数（中档不加话），夜间成长微调旋钮、增补 SOUL，累计变化够大时下次对话提一句。

## 组成单元
| id | kind | 文件 | 作用 |
|---|---|---|---|
| persona.who_you_are | prompt_block | prompts/blocks/user_chat/who_you_are.md | 身份、七条价值观、谁做了你（P-WHO-1..5） |
| persona.who_you_work_for | prompt_block | prompts/blocks/user_chat/who_you_work_for.md | 先了解他再做事；关于他的一切属于他（P-WORK-1..2） |
| persona.runtime_files | prompt_block | prompts/blocks/shared/runtime_files.md | 常驻文件的中性定义 |
| persona.files_main | prompt_block | prompts/blocks/user_chat/persona_files.md | 主聊天：演化规则、五级先后、工具型（P-FILE-2、P-EVO-1..6、P-B5-0、P-B5-3）；投递回合不拼（这一轮不改文件） |
| persona.files_side | prompt_block | prompts/blocks/side_chat/persona_files.md | 旁聊变体（P-FILE-3） |
| persona.files_subagent | prompt_block | prompts/blocks/subagent/persona_files.md | 子 agent 变体（P-FILE-4） |
| persona.files_worker | prompt_block | prompts/blocks/scheduler_worker/persona_files.md | 定时 worker 变体（P-FILE-4） |
| persona.signature_emoji_cooldown | prompt_block | prompts/blocks/turn_directives/signature_emoji_cooldown.md | 冷却指令（P-EMO-2） |
| persona.file_changed | prompt_block | prompts/blocks/turn_directives/persona_file_changed.md | 外部改动通知（P-NOTE-1） |
| persona.soul / identity / agents / tools | persona_file | prompts/persona/templates/{zh,en}/*.md | 缺少文件时补齐。启动时只升级旧模板的默认名和形态，保留用户自定义的名称、形态和性格旋钮 |
| persona.dials | prompt_block | prompts/blocks/turn_directives/persona_dials.md | 旋钮四档对照（P2），`<!-- 旋钮.low/mid/high -->` 分段 |
| persona.acquaintance | prompt_block | prompts/blocks/turn_directives/acquaintance.md | 你们认识的情况一行（P3），`{{facts}}` 现取 |
| persona.change_mention | prompt_block | prompts/blocks/turn_directives/persona_change_mention.md | 成长累计变化够大后提一句（一次） |
| persona.grow | pipeline_prompt | prompts/steps/align_grow.md | 夜间成长写手（P16），接在 align_reflect 之后 |
| persona.policy | policy | prompts/policies/persona.toml | 可调参数，见下 |
| persona.relationship_policy | policy | prompts/policies/relationship.toml | 复盘与成长读哪些会话 |
| persona.notices | doc | prompts/persona/templates/THIRD_PARTY_NOTICES.md | OpenClaw 改编对照表与 MIT 许可证 |

USER.md、HEARTBEAT.md 模板也在 `templates/` 下，由本模块起草，登记仍归 memory、proactive 领域。

代码：`workspace.py`（`core_files(lang)`、`identity_fields()` 读 frontmatter 的 preset / dials、`identity_body()` 去 frontmatter、`strip_comments()`）、`alignment.py`（`_grow`、`_relationship`、`stage_of()`）、`persona.py`（冷却、改动通知、identity）、`agent.py`（`runtime_files()` 去注释、`build_system()` 追加指令、回复兜底）、`tools/`（自己写的不发通知）、`rpc.py`（`identity.get`）、`memory_files.py`（`memory.files.put` 后查 IDENTITY；设置页可改 AGENTS、TOOLS）、`app.py`（启动时记 IDENTITY 基线）。

## 参数（policies/persona.toml）
| 键 | 默认值 | 含义 | 改大 / 改小会怎样 |
|---|---|---|---|
| signature_emoji.cooldown_replies | 6 | 最近几条助理回复用过签名 emoji 就追加冷却指令，入库前也去掉；0 = 关 | 大：签名 emoji 更少出现；0：只靠写作规则 |
| signature_emoji.cooldown_scope | "visible" | visible：用户能看到的会话（主聊天、旁聊、动态、点子、目标）一起算；session：只算本会话 | session：点子会话刚用过，主聊天还会再用 |
| signature_emoji.enforce | "cooldown" | cooldown（冷却期内去掉，否则只留第一个）/ strip_extra（只留第一个）/ strip_all / off | 每一步正文入库前都过一遍（含带工具调用、等子 agent 的中间几步）；改过的段 `delta.message_done` 带 `text` 让客户端替换已流出的文字；off：只靠提示 |
| change_notice.enabled | true | 常驻文件在对话外被改时追加通知 | 关：模型可能继续模仿历史里的旧口吻 |
| change_notice.files | SOUL、IDENTITY、USER、AGENTS、TOOLS、ALIGNMENT_SYNTHESIS | 要比对的文件 | 去掉 ALIGNMENT_SYNTHESIS 可少一条每晚的通知 |
| change_notice.max_diff_chars | 1200 | 每个文件 diff 截断长度（按去注释后的内容算） | 大：提示更长 |
| change_notice.keep_sessions | 50 | 最多保留多少个会话的基线快照 | 小：老会话再开时第一轮只记基线、不发通知 |
| model_display.names | qwen3.8-flash-next-… → Qwen3.8-Flash | "谁做了你"里说的模型名（P-WHO-5）；没列的去掉 -next 及之后的后缀 | 换模型时加一行 |
| standing.strip_html_comments | true | 常驻文件注入前去掉注释 | 关：模板说明会进提示，可能被当成真内容 |
| dials.default / dials.range | 0.6 / 0.4 / 0.7 / 0.3 / 1.0；范围见文件 | frontmatter 缺键时的默认、钳位范围 | — |
| dials.low_below / high_above | 0.35 / 0.65 | 档位阈值 | 收窄中档：语气变化更明显 |
| preset.names / preset.quiet / preset.lively | 三套 | 首启预设；frontmatter 只写 preset 时按它补旋钮（onboarding 页本期不做） | — |
| grow.enabled | true | 夜间成长开关 | 关：旋钮和 SOUL 只由用户和主聊天改 |
| grow.soul_line_chars | 80 | SOUL 增补每行字数（英文 ×3） | — |
| grow.changelog_tail | 10 | 给写手看最近几行调整记录、最近几条他撤销过的调整 | — |

## 人设怎么演化（P-EVO、P-B5）
| 文件 | 主聊天 | 旁聊 | 子 agent / worker | 夜间复盘 | 用户 |
|---|---|---|---|---|---|
| SOUL.md | 用户明确要求时写「用户定下的」（带日期）；自己的说话方式被多次接住后改前两节；都要告诉用户 | 只在长期要求时改 | 只读 | 成长步骤只增补「偏好」「说话方式」两节，有用户侧证据，下次对话提一句（陪伴层取代 P-EVO-7；「用户定下的」只收用户原话，后台不写，P-EVO-1、P-B5-0） | 设置页随时改 |
| IDENTITY.md | 用户给值或让它挑时改 | 仅长期要求 | 只读 | 成长步骤只改 frontmatter 的 dials：写手看到和交的都是档（low / mid / high），换不换、凭什么换由它判断，代码只核对证据追得到、是他那一侧的，再把值放到那一档的中点；initiative 没有对应的指令行，不让成长动 | 随时改 |
| IDENTITY_CHANGELOG.md | 不改 | 不改 | 不改 | 唯一写者：每条调整一行（日期、改了什么、证据、run_id） | 只看；撤销 = 记忆页「性格与身份」›「最近的变化」点撤销，或跟助理说改回去 |
| USER.md | 学到就补 | 长期的才补 | 只读 | 不改 | 随时改 |
| ALIGNMENT_SYNTHESIS.md | 不改 | 不改 | 不改 | 唯一写者 | 只看 |

先后顺序：这一轮的明确要求 > SOUL「用户定下的」和 USER 偏好 > 相处总结 > SOUL 其余 > 默认语气；价值观、安全、审批、诚实不随人设变。

模板约定：写给助理的说明（含文件名）只放在标题下紧跟的那段注释里，正文不放括号占位；设置页编辑时 frontmatter、标题和这段注释不显示，保存时原样补回（web `Memory.tsx split`、Android `MemText.split`）。IDENTITY frontmatter 只放 preset 和 dials，名字、签名 emoji 等只在正文（旧副本 frontmatter 里的 name / creature / emoji 仍照读，正文优先）。

签名 emoji 比较不分带不带 FE0F（`persona.has_emoji`）。相处总结里说话方式类条目点名的 emoji，要在用户侧证据的文字里真出现过（`alignment._style_backed`），否则复盘不写、旧条目按 stale 删。

与规格 P-EVO-7 的关系：规格原条是"夜间复盘只写相处总结，不改 SOUL / IDENTITY"，陪伴层 §1.6 定了夜间成长可以改，两份冲突；10-31 起规格 P-EVO-7 已修订为限定写法（只增补 SOUL「偏好」「说话方式」、只调 frontmatter 旋钮，记 IDENTITY_CHANGELOG，SOUL 有增补下次对话必提一句），本表和 `persona.grow`、`[dials]`、`[grow]` 按修订后的条文。参考产品 是否这样做未取证，属自定。`how_you_evolve` 只说推断出来的说话偏好交给相处总结；用户明说的长期要求（含 emoji）按「你的人设文件」当场写进 SOUL「用户定下的」。

一键撤销（陪伴层 §1.6，`persona_changes.py`，RPC `persona.changes.list` / `.revert`）：成长每改一个旋钮、每补一行 SOUL，除了 IDENTITY_CHANGELOG 那行，还在 `dreams/alignment/derived/PERSONA_CHANGES.yaml` 存一条带改前值（旋钮 from/to、SOUL 插入的原样行）和证据指针的记录；之前只有 changelog 的旧工作区，第一次读时从旧行补出（旧行里本来就有改前值）。撤销只动那一条：旋钮按那条的增量反向退回，所以之后别的旋钮、同一旋钮后来的改动都保留；SOUL 只删那一行。撤销本身记一行 changelog 并单独提交，待提的「下次对话提一句」里去掉这一项；他撤销过的调整（最近 `grow.changelog_tail` 条）每晚作为输入交给成长步骤，还要不要朝那边改由它判断，程序不设禁区、不设天数。界面照 iOS 设置里的历史记录行：一行人话 + 日期 + 证据摘要，右侧「撤销」，点了先确认；撤过的行变灰标「已撤销」。

冷淡用户：当轮跟节奏，不改文件；长期由夜间复盘写进相处总结；用户明说"你就是个工具"才写进 SOUL。

## 认识的情况（陪伴层 §1.5）
不算「关系阶段」（11-12 起；原来夜间复盘按活跃 7 天 + 80 句 + 5 次好评算 familiar、30 天 + 400 句 + 30 天没闹别扭算 close，命中不满词表降一级、7 天后恢复，再按阶段选一段话术、压表情强度、挡主动消息的类别）。现在只给事实，熟不熟、说话多随意由拿到事实的模型判断：
- `app.alignment.acquaintance()` 现算现取（不靠夜间作业，陪伴层关着也能调）：`first_at` 他第一次说话的时间、`days` 到今天第几天、`active_days` 其中几天说过话（用户时区分日）、`user_messages` 他一共说过多少句（主聊天 + 旁聊，口径同复盘）、`feedback` 他最近给回复点的表情（新的在前，带日期；条数只为篇幅）。他还没说过话返回 `{}`。
- `acquaintance_text()` 把它写成一两句（按实例语言），没点过表情时照实写「还没点过」。陪伴层开着时每轮拼进本轮指令（块 `persona.acquaintance`），数字不对他说。
- 他是不是不高兴了：夜间复盘的写手读对话判断，认出来就开修复线索，程序不按词表认。
- `ALIGNMENT_STATE.yaml` 里旧版留下的 `stage`、`stage_base`、`active_days`、`positive_signals` 等键，夜间复盘收尾时清掉。

| 键 | 默认值 | 含义 |
|---|---|---|
| grow_reads_side_chats / side_kinds | true / side、feed、idea、goal | 复盘与成长读哪些会话；false = 只看 main |

## 称呼（首次引导，`naming.py`，RPC `naming.get` / `naming.set`）
三端连上 Core 后先问一次「怎么称呼你」「怎么称呼我」，每项有默认、随机（`naming.SUGGEST`，可连点换）、手输，整页可「跳过，用默认」；之后在 设置 › 称呼 改。
- 写到哪：用户称呼写 USER.md「称呼 / What to call them」，助理名字写 IDENTITY.md「名字 / Name」（保留 frontmatter，`check_identity` 推 `identity.updated`）。两者每轮常驻注入，`who_you_are.md` 的 `{{identity_name}}` / `{{user_call_name}}` 跟着变：模型用这个称呼叫用户、用这个名字自称。
- 默认：用户 = 端上给的 `hint`（macOS 用系统账户全名，web / Android 没有就空，界面显示「你」，不写称呼）；助理 = mili。最长 20 字，去控制符、尖括号、注释标记。
- 只问一次：db.kv `naming_asked`，或 USER.md 已有称呼（老用户）都算问过；跳过也记。各端本机另记一份，免得每次启动先拉一遍。
- 界面跟着变的：聊天顶栏、通知标题、读屏前缀等「助理名字」处（`identity.get`）。App 名、关于页、侧栏品牌仍是 Familiar。
- 共享算力署名：分享没填「署名」时，`share_frame` 的 label 用用户称呼（`naming.sharer_name`），所以收方确认框、模型页来源写「<称呼> 送了你算力」；都没有时写「一位朋友」。改了称呼会给没填署名的活跃分享重推一次 `share.put`。

## 来源
- 其他产品：grok bot 沟通风格与 agent_profile_update；Sesame 压低谄媚；芙崽评论（人设不能越过价值观）。
- 开源原文：OpenClaw SOUL / IDENTITY / AGENTS（@c234ee35）、USER（@2fb9c7e3e586）、TOOLS / HEARTBEAT（@f7d7148cf047），MIT，改编对照见 THIRD_PARTY_NOTICES.md。出处只写在该文件，模板注释里不写。
- 自定：五级先后、冷却指令、外部改动通知的触发条件、默认关的 emoji 兜底；陪伴层（`内部规格/specs/personal-ai-muse/companion/`）的旋钮、预设、关系阶段、成长裁剪规则。

## 怎么改
- 文字：改上表的块文件；主服务器 上放 `~/.pam/design/<path>` 覆盖，`pam design where persona.files_main` 确认生效来源。
- 参数：`~/.pam/design/policies/persona.toml` 只写要改的键。
- 模板：改 `prompts/persona/templates/<语言>/`。只影响新工作区；已有工作区的运行时副本要手工同步（先备份）。

## 改完的效果
- 下一轮对话起生效，不用重启。
- IDENTITY 正文第三个字段原叫「性格 / Character」，10-31 改成 参考产品 的「描述 / Description」（key `description`），旧副本的「性格」行照读为描述。
- 改 IDENTITY 字段标签会影响 `identity_fields()` 解析、diary 署名、客户端顶栏名字；标签表在 `workspace.IDENTITY_LABELS`。
- 改 SOUL 模板首行会让 `tests/test_design.py` 失败（它查 `# SOUL`）。
