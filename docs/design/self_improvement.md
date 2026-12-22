# self_improvement：后台自我改进（夜间复盘、夜间学习、安静时刻）

完整规格（来源、差异 D1..D27、规则 SI-*、验收例子）在 内部规格文档（未随仓库发布），本文的规则编号与它一致。领域 `alignment`、`studying`、`self_improvement` 都归 B:self-improvement。

## 它干什么
| 作业 | 时刻 | 读什么 | 写什么 |
|---|---|---|---|
| 夜间复盘 alignment | config `[schedule] alignment`（默认每天 03:10） | 水位线以来的公开主聊天和旁聊、用户给助理消息点的表情、现有相处总结、未关闭的修复线索 | `dreams/alignment/derived/` 下的 `ALIGNMENT_SYNTHESIS.md`、`ALIGNMENT_STATE.yaml`、`PROGRESSION_HISTORY.yaml`、`REPAIR_THREADS.yaml`；`dreams/YYYY-MM-DD.md`；成长步骤写 IDENTITY.md frontmatter 旋钮、SOUL.md 三节、`IDENTITY_CHANGELOG.md` |
| 夜间学习 studying | `[schedule] studying`（默认每天 02:20）是夜间空闲执行窗口：有到期目标、到期或新出现的可研究主题、或新对话（线索）才调模型，都没有就记 `nothing_due` 结束 | 到期的用户目标和可研究主题、旧笔记和旧信、近期主聊天、记忆 | `goals/<slug>/` 或 `topics/<主题>/` 下的 `agent_notes/`、`briefs/`、产物与投递登记、`STUDYING.md` |
| 安静时刻 quiet_moment | 每 15 分钟查一次条件（`heartbeat-quiet`） | 上次安静时刻以来的主聊天、AGENTS.md | 先跑一次记忆整理；提出 0 到 2 条 AGENTS.md「教训」**提议**，主聊天出确认卡（`mem/agents_proposals.py`），用户点采纳才追加（用户 Q13；SOUL / IDENTITY 仍自动写、一键撤销）；后台回合写 AGENTS.md 被 `tools/file/local.py::_guard_write` 拒绝 |

三项作业都不改 USER.md；SOUL.md、IDENTITY.md 只有夜间复盘的成长步骤按陪伴层规则改（旋钮微调、三节增补，取代 SI-EVO-1 原来的“不改”），安静时刻和夜间学习不改。冷淡用户转工具型这类变化只进相处总结；用户亲口要求长期改，由主聊天写 SOUL。

### 夜间复盘的步骤
1. observe（代码）：读主聊天（`session_id='main'`）和 `relationship.side_kinds` 里的旁聊（陪伴层 §1.6 取代 SI-OBS-1 原来的“只读 main”；`relationship.grow_reads_side_chats=false` 退回只读 main）的公开消息，去掉隐藏的内部提示和用户要求忘掉的消息；投递回合和定时任务发出的助理消息标 `proactive/task`（SI-OBS-1）。按 policy 词表标事实、做法、风格三类纠正（SI-OBS-2）；读用户给助理消息点的表情，认可进依赖、不满进纠正候选（SI-OBS-3，表 `message_reactions` 由 B:react-core 建，没有时跳过）。窗口从水位线开始，最多回看 `observe.max_lookback_h`，跳过的区间记进 STATE（SI-OBS-4）。没有用户消息就结束，不调模型（SI-OBS-5）。旧总结每条重核出处，全部追不到的标 `[证据已不存在]`（SI-OBS-6）。
2. reflect（写手）：四节加取代说明、dream、修复线索的新开、关闭、已承认。
3. 代码核出处：追不到的丢掉；说话方式类条目（写手标 `about_style` 或文字命中语气、长短、emoji、称呼、热情、格式）至少一条用户侧证据，否则丢掉，计入 `dropped_self_evidence`（SI-REF-4）。用户侧证据：用户在主聊天或旁聊发的消息、用户点的表情、记忆条目（`clm_`、记忆 ref）、USER.md / MEMORY.md；助理消息、SOUL / AGENTS / IDENTITY 不算。`msg:` 要指向复盘读的会话里没隐藏的消息，定时 worker、子 agent、投递回合的内部提示不算。词表在 `observe.style_words_*`。
4. 代码检查形状（节齐全、条数、字数、总长）和旧条目消失比例，不过直接修一次，不浪费审查调用（SI-VER-1、SI-VER-2）；过了再交保全审查。全程只修一次、复审一次，再不过本晚不落盘，STATE 记 `verify_failed`（SI-VER-4）。
5. 有未关闭且没计划的线索时写修复计划并审查；计划里的事实更正交记忆写入口 `memory.append(source="alignment")`，下次记忆整理并入，本管线不改 MEMORY.md（SI-REP-3）。
6. persist（代码唯一写盘）：每次都追加一条 PROGRESSION_HISTORY（日期、run_id、各节条数、取代数、新开和关闭线索数、两种丢弃数）；一次 git 提交，信息 `alignment: <日期> run=<run_id>`（SI-PER-1..3）。
7. 每种结局都在 workflow_runs 留一行：`no_new_signal / no_change / verify_failed / persisted / failed`（SI-GATE-1；`held` 留给“搁置”，复盘目前不产生）。没有用户消息的晚上不进 reflect，但证据失效的旧条目由代码直接删掉并写一条 history，跳过区间照样记进 STATE。
8. 证据核验：`msg:` / `react:` 指向的消息在遗忘围栏里就算追不到；`react:<id>` 要 `message_reactions` 里真有用户的表情；说话方式类旧条目追得到的证据里没有用户侧的也算失效。夜间学习任何一步模型调用失败都记一条 `<步骤>_failed`；一晚什么都没交出又有失败时结局记 `failed`，不记 `no_material_change`。研究员、线索写手、线索审查拿到的主聊天每行带 `msg:` 编号。目标时间线那句、信正文和通知语给用户看：提示要求不写编号和文件名，代码再兜底去掉 handle、id 和工作区路径。PROGRESSION_HISTORY 只记计数（含 `stale_removed`），不存条目原文；修复线索 `last_evidence_at` 在开线索和写手 `threads_updated` 补了新证据时刷新；遗忘会整条删掉提到那件事的修复线索。

相处总结的标题和说明按实例语言出（SI-LOC-1），中文「和这位用户怎么相处 / 边界与摩擦 / 管用的做法 / 最近的变化 / 改过的判断 / 正在修复」，英文「How to be with this user / Boundaries and frictions / What works / Recent shifts / Revised judgments / Being repaired」。「正在修复」写计划全文（承认、纠正、以后）；写手在对话里看到助理已经承认过，就交 `threads_acknowledged`，代码记 `acknowledged_at`，之后只留「以后」（SI-REP-4）。

陪伴层（`companion/design.md` §1.5–1.6，#9）：observe 读主聊天和旁聊（`relationship.grow_reads_side_chats`，旁聊消息在稿里标「旁聊」）；reflect 之后跑 grow（`steps/align_grow.md`，失败只记 `grow_failed` 不影响复盘结论，按 `grow_watermark` 只看没看过的消息），代码裁剪后写 IDENTITY.md frontmatter、SOUL.md、IDENTITY_CHANGELOG.md 并单独提交 `persona grow: <日> run=<id>`；最后 relationship 步骤算关系阶段写 STATE。参数在 persona.toml `[grow]`、relationship.toml，说明见 persona.md。

### 夜间学习的改动（相对旧版）
- 只学 `source=user_goal` 的活跃目标（SI-STU-1）。
- 可研究主题（C1'-4，C0/C1' 设计 §5.2）：不要求用户先建目标。USER.md 条目行、MEMORY.md 除「边界」外的条目行、还没并进文件的 claim 里，这些条目编号后交给模型（`steps/study_topics`），由它说他有哪些值得研究的主题（11-12 起；原来是「同一个词出现在 ≥ 3 条里」加停用词表切词，纯代码）；hypothesis 和 sensitive 的 claim 不给，文件里和它们重合的行也不给；他已有的目标、已经在学的主题、他说过不要的线索一起作为输入，由它判断哪些不该再提。代码只核对它引的条目编号存在、主题名不是他原话拒过的；这几样输入和上次一样就用上次的结果（kv `studying.topics`），不重复调模型，一条画像都没有也不调。主题和目标共用 `goal_learning`（键 `topic:<主题名>`）和 `max_due`，目标排前面；研究员拿到的是「这不是他建的目标」的主题说明和相关画像条目；笔记放 `topics/<主题>/`。判 create 时不写信，交 C1'-2 工作单（`app.proactive_work.enqueue`，契约 contracts/proactive-work.md §3）：触发 kind=`topic`、origin=`studying`，学习笔记当触发材料，引用模型点到的那几条条目对应的、和文本含主题名的在用 claim（非 hypothesis、非 sensitive，≤ `topic_claims_max`），commitment=low（不是他建的目标）；成文件、挂目标、预览卡和投递节制都归工作单，同主题 7 天内由工作单去重。背景里找不到能引用的 claim 时照旧写信、登记 `proactive_items`；都不写目标时间线。
- 推断目标线索只在上次推过之后有新的用户消息时跑（原来每 7 天无条件跑一次的 `leads_every_d`、两次至少隔 24 小时的 `leads_min_gap_h` 都去掉）。
- 多久再学由研究员说（`review_on`，YYYY-MM-DD；原来写了信隔 3 天、没写隔 7 天）：程序照它写 `goal_learning.next_review_at`；没写、写坏了或是已经过去的日期，下一次运行就到期。
- 笔记正文和信按实例语言写；`## Already Covered in Main Chat`、`## Research Trajectory` 两个节标题固定英文（SI-STU-4）。
- 通知语照 参考产品：单独读懂、带出结论、第一人称、不叫它信或简报（SI-STU-5）；标题是名词短语（SI-STU-6）；“你说过”只引他真说过的（SI-STU-7）。
- 信可以带 `valid_until`，进推送工作单（`brief.ready.valid_until`），入队和开工时各查一次，过期不推，信留在产物和目标里（SI-STU-8）。推送怎么走见下面「夜间学习简报的主动推送」。
- 署名取 IDENTITY.md 的名字和签名 emoji，不写“学习简报”（SI-STU-10）。
- 验证过的目标线索以短格式进主聊天（块 `studying.leads_pointer`），没有线索时这个块不拼（SI-STU-9）。

### 夜间学习简报的主动推送

#### 问题
M34-2 删旧主动管线时，studying 里「登记投递」（`proactive_items` 插一行，整点管线捡起来 compose、投递）一起没了。夜间学习写好的简报（`goals/<slug>/briefs/`）和笔记（`agent_notes/`）还在，但不再进主聊天。用户拍板：保留夜间学习产出的主动推送。

#### 旧行为
- 只有**简报**推送。笔记不推；判成 `no_material_change` 的、核对没过被丢弃的简报不推。
- 简报写好登记一条：标题 = 「目标：信标题」，正文 = 写信那一步给的 `delivery_message`，附上信的卡，`valid_until` 过了不推。
- 整点管线按类别 `studying`（设置里「目标简报」）收；类别关着不消费，打开后照常推。总开关、暂停、安静时段、「不再提醒」、👎 冷却一并约束。
- 推出去是主聊天里一条消息 + 信的卡；信写了多久不是闸（G-09）。

#### 新做法
一条路，不新增表、不新增调度：

```
写好并核对过的简报
  → studying 把信交给 proactive_work.hand_off（采集器认「不属于任何会话的信卡」，不当新材料）
  → hand_off 里代码先挡：类别「目标简报」关着 / 这一类被 👎 冷却 / valid_until 已过 → 不推
  → 模型一步（steps/study_push，由 studying 以回调给 hand_off）：对着「他说过以后不用管的事」清单点名这封属不属于其中一类（点 id），并写卡上按钮的字
  → ProactiveWork.enqueue（trigger.kind=studying，brief.ready=已做好的产物，brief.button=模型写的按钮字）
  → 执行器 _run_ready：不研究、不做文件，把产物记成工作单结果，发 proactive.work.done
  → proactive_exits._from_work 出卡（总开关、暂停、安静时段的推送规则照旧）
```

- 触发器：`_direct_trigger` 已有的扩展点（kind 不在五类里记成 `material`，原值进 `subtype`）。`signal_kind` 认 `subtype=studying`，卡的细类、👎 冷却、「不再提醒」都落在「目标简报」这一类上，不波及「新文件」。
- 工作单只一张表 `proactive_work`：`brief.ready` 带产物 id 和 `valid_until`，执行器看到就走 `_run_ready`，不碰 make / write / 计划。
- 推送文字：卡上那句 = 写信那一步已经写好的 `delivery_message`（模型写的信封）；按钮字 = `study_push` 模型写；程序不拼句子、不按词判断。卡上「看到了 / 来自」的标签字沿用主动卡现有排版。
- 「不再提醒」：模型对清单点 id，程序只核对 id 在不在清单里。
- 采集器：夜间学习登记的信不再当「新产物」触发。这一条以前会让同一封信被判一遍，可能重复出卡。

#### 不做
- 不恢复 `proactive_items`、旧 compose / classify / deliver、`categories` 候选收集。
- 笔记不推（与旧行为一致）。

主动消息总开关关着时 enqueue 返回 disabled，不入队；暂停（snooze）时工作单入队排着，放开后出卡。

#### 与旧行为的差别（待产品确认）
1. 形态：旧版是一条主聊天消息 + 信的卡；新版走现有主动卡（看到了 / 做了 / 一个按钮）。
2. 类别「目标简报」或主动总开关关着时：旧版简报留着，打开后补推；新版当场不入队，之后不补。
3. 推送文字不再经整点 compose 重写，直接用写信时的 `delivery_message`。

### 安静时刻
条件全满足才建一次 run（不满足只返回 `skipped`；定时检查不满足时 `tasks.run` 只排下一次，不插 task_runs、不发事件）：主聊天最后一条消息后安静满 `quiet.idle_min` 分钟、自上次以来用户至少 `quiet.min_user_turns` 条、不在安静时段（不按每天次数限：11-11 去掉 `quiet.daily_max`，靠「他又说了足够多的话」节制）（和主动推送同一个：设置页「主动消息」的安静时段，学到作息时用学到的，`proactive_settings.in_quiet`）（SI-QM-1）。做两件事：立刻跑一次记忆整理（借 heartbeat-memory 的运行记录占位，和整点整理互斥：那边在跑就跳过；这边在跑时整点那次只排下一轮）；模型找“做错了、原因查明了、主聊天没写进 AGENTS.md”的做事教训（SI-QM-2）。代码只收带本段对话 `msg:` 出处的、和已有条目不重复的，追加成 `- <日期> <教训>（出处）`（英文实例用半角括号），不改不删已有条目（SI-QM-3）。「教训」到 `lessons.max_items` 条后不再追加，主聊天读到时整理（SI-QM-4）。AGENTS.md 被后台改了以后，下一轮主聊天的“文件在对话外被改”通知由 persona 发（SI-QM-5）。

## 组成单元
| id | kind | 文件 | 作用 |
|---|---|---|---|
| alignment.how_you_evolve | prompt_block | prompts/blocks/user_chat/how_you_evolve.md | 主聊天：后台作业清单、学到的东西放哪（SI-EVO-2、SI-LES-2） |
| alignment.status_pointer | prompt_block | prompts/blocks/user_chat/alignment_pointer.md | 主聊天、旁聊、投递回合：相处总结怎么用（SI-INJ-2、SI-EVO-3） |
| alignment.explain | prompt_block | prompts/blocks/user_chat/explain_background.md | 主聊天、旁聊：解释建议、追溯工作（SI-EXP-1..3） |
| alignment.pipeline / reflect / verify / repair_plan / verify_repair | pipeline_prompt | prompts/pipelines/alignment.md、prompts/steps/align_*.md | 夜间复盘各步 |
| studying.pipeline / note / brief / verify / leads / verify_leads | pipeline_prompt | prompts/pipelines/studying.md、prompts/steps/study_*.md | 夜间学习各步 |
| studying.leads_pointer | prompt_block | prompts/blocks/user_chat/goal_leads.md | 主聊天：可能的目标（SI-STU-9） |
| self_improvement.quiet_pipeline / quiet_moment | pipeline_prompt | prompts/pipelines/quiet_moment.md、prompts/steps/quiet_lessons.md | 安静时刻 |
| self_improvement.policy | policy | prompts/policies/self_improvement.toml | 参数，见下 |

代码：`core/src/pam/mem/alignment.py`、`studying.py`、`quiet_moment.py`；`agent.build_system`（`alignment_present`、`goal_leads`、`lessons_max` 三个变量）；`prompts.REQUIRES`（变量为空时不拼块）；`muse_tools.pam.run_explain`（只读，主聊天、旁聊、投递回合可用）；`proactive.producers`（过期的投递不推）；`tasks.py` 心跳任务 `heartbeat-quiet`。

## 参数（policies/self_improvement.toml）
| 键 | 默认值 | 含义 | 改大 / 改小会怎样 |
|---|---|---|---|
| observe.max_lookback_h | 168 | 水位线太旧时最多回看几小时 | 改小：停机久了中间的对话更多没看 |
| observe.max_messages / msg_chars | 300 / 800 | 每次给写手的条数、每条字数 | 改大：提示变长、调用变慢 |
| observe.reaction_positive / reaction_negative | 👍❤️😂🎉🙏👏😍 / 👎😕🙄😒😡 | 用户表情分组 | 不在两组里的表情不算信号 |
| observe.correction_patterns.* | 见文件 | 纠正词表（正则片段，中英各三组） | 加词：多标出候选，写手仍自己判断 |
| observe.reliance_patterns | 见文件 | 依赖/认可词（字面匹配） | — |
| observe.style_words_zh / style_words_en | 见文件 | 写手没标 about_style 时代码判“说话方式类”的词表（英文按整词） | 加词：更多条目要用户侧证据，没有就被丢或判 stale；只收说话方式本身，别加“格式”“列表”这类泛词 |
| reflect.durable_min_mentions | 2 | 同类要求出现几次才写成长期姿态 | 改成 1：一次性要求也会进总结 |
| reflect.max_items_per_section / item_chars | 8 / 120 | 每节条数、单条字数（英文实例按 3 倍算字符） | 超了代码要求修一次，写手合并 |
| reflect.dream_chars | 600 | dream 长度上限 | — |
| reflect.tool_rounds / grow_tool_rounds / grow_soul_chars | 3 / 2 / 2400 | 写手、成长步骤的工具轮，成长看的 SOUL 长度 | — |
| reflect.grow_dup_sim | 0.6 | SOUL 增补和已有条目多像算已经有了 | — |
| reflect.superseded_sim | 0.8 | 取代说明的 previous 和 stale 条目多像才算“证据失效删掉” | 改小：更容易把普通取代当成删 stale |
| verify.max_loss_fraction | 0.34 | 旧条目悄悄消失的比例上限 | 改大：更容易丢旧判断；改小：写手更难精简 |
| verify.max_chars | 6000 | 写入侧总长上限（注入侧上限在 memory.toml） | — |
| verify.tool_rounds / repair_tool_rounds / repair_prev_chars | 2 / 2 / 6000 | 审查和唯一一次修复的工具轮、修复看的上一版长度 | — |
| verify.kept_sim | 0.5 | 旧条目和新稿多像算“还在” | 改大：更多旧条目算消失，更容易判 fail |
| threads.evidence_keep | 10 | 每条修复线索留几条证据 | — |
| threads.plan_tool_rounds | 2 | 修复计划和它的审查的工具轮 | — |
| history.keep | 200 | PROGRESSION_HISTORY 保留条数 | — |
| studying.topics_enabled | true | 可研究主题开关（哪些算主题由 `steps/study_topics` 判断） | 关：只学他建的目标 |
| studying.topic_claims_max | 8 | 交工作单时最多引用几条 claim | — |
| studying.topic_dup_sim / topic_units_shown | 0.6 / 8 | 文件行和 claim 算同一条的重合度；研究员看到的相关条目数 | — |
| studying.leads_inject / leads_inject_chars | true / 800 | 线索进不进主聊天、长度 | 关掉：主聊天看不到线索 |
| studying.title_max_chars_zh / title_max_words_en / title_hard_words_en | 12 / 5 / 7 | 信标题长度（写进提示）；英文硬上限，超了修一次，还超就截 | — |
| studying.letter_strip_emoji | true | 信正文、标题、通知语里的 emoji 由代码去掉（写信提示要求不放，这里兜底）；键帽留数字、✅❌⭐ 换成 ✓✕★、带 FE0F 的箭头留箭头，默认按文字显示的符号（✓ ★ ♪ ☀）和代码段不动，只删 emoji 旁边的空格 | 改 false 后 emoji 原样保留 |
| studying.study_tool_rounds / leads_tool_rounds / verify_tool_rounds | 5 / 3 / 2 | 研究员、线索写手、审查的工具轮 | 改大：查得更深，夜里更慢 |
| studying.chat_hours / chat_limit / leads_chat_hours / leads_chat_limit / chat_msg_chars | 72 / 20 / 168 / 40 / 300 | 研究员和线索看的主聊天（每条带 msg: 编号） | — |
| studying.user_md_chars / memory_hits / memory_hit_chars / goal_updates | 1200 / 6 / 300 / 8 | 研究员和写信拿到的背景 | — |
| studying.prior_files / prior_chars | 8 / 300 | 重复检查列的旧笔记旧简报个数、每个取多少字 | 改小：更容易写出重复的信 |
| studying.push_letter_chars / push_button_chars | 600 / 8 | 简报推送那一步（steps/study_push）看信的字数、按钮字数上限；推送见「夜间学习简报的主动推送」 | 改小：判「不用管」的依据更少 |
| studying.note_chars / audit_user_md_chars / audit_memory_md_chars / audit_note_chars | 12000 / 2000 / 4000 / 6000 | 写信、审查信看的材料长度 | 改小：审查更容易因为查不到而拦信 |
| studying.dismissed_keep | 50 | 被拒清单留几条（清单整份给推线索和认主题的模型，换个说法算不算同一件事由它判断；程序只按原话拦） | — |
| studying.leads_prev_chars / evidence_delta_chars | 3000 / 300 | 上次线索长度；写进目标时间线的那句长度 | — |
| quiet.enabled | true | 安静时刻总开关 | 关掉：只剩主聊天当场记教训 |
| quiet.idle_min / min_user_turns | 45 / 8 | 触发条件 | 改小：跑得更勤 |
| quiet.max_lessons / dup_overlap | 2 / 0.6 | 每次最多几条、查重阈值 | — |
| quiet.window_messages / msg_chars / agents_md_chars / tool_rounds | 120 / 600 / 4000 / 2 | 给模型看的对话和 AGENTS.md 长度、工具轮 | — |
| lessons.max_items | 30 | 「教训」条数上限 | 到上限后台不再追加 |

改法：在 主服务器 上写 `~/.pam/design/policies/self_improvement.toml`，只写要改的键，下一次作业生效，不用重启。提示词同理放 `~/.pam/design/steps/<文件>.md`。

## 怎么回退
- 相处总结、线索、history、dream、STUDYING.md、AGENTS.md 都在工作区 git 里，每次写盘一个提交，信息带 run_id：`alignment: <日期> run=<run_id>`、`studying: <目标>`、`quiet_moment: <日期> run=<run_id>`。回退某一晚：`cd ~/.pam/workspace && git log --oneline -- dreams/alignment/derived/ALIGNMENT_SYNTHESIS.md`，找到那次之前的提交，`git checkout <提交> -- dreams/alignment/derived/` 再 `git commit`。
- 某个提示词改坏了：删掉 `~/.pam/design/` 下的同名覆盖文件，回到包内默认。
- 安静时刻不想要：覆盖文件里写 `[quiet]\nenabled = false`。

## 没做 / 归别的模块
- 相处总结的注入方式（只给哪些会话、去掉出处、注入上限、按节丢）归 B:memory-design（`memory.toml` 的 `inject.alignment_*`，M-INJ-3..5）；本模块只建指针块。
- `pam.run_explain` 本模块先实现并注册；受众和以后的调整归 B:tools-subagent-prompts。AGENTS.md 已在 `builtin_tools.PROTECTED`（子 agent、定时 worker 只读）。
- dream 给用户看的界面归 diary 模块。
- Studying 的“进度提醒”（U5）参考产品 未取证，本期不做。
