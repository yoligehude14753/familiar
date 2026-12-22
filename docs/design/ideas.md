# ideas：点子管线的写卡、审稿与执行

## 它干什么
> 0.3.9.3 起（FAMILIAR-主动性设计 §3、§7）：点子页不再是独立入口，侧栏 / 底栏没有「点子」。点子并进目标页「主动发现」窗口的「建议」栏，每条只显示看到了什么、建议做什么、「就这么办 / 不要」（端上从 `ideas.list` 合进来，按钮仍是 `ideas.execute` / `ideas.feedback`，见 proto/CONTRACT.md「「主动发现」窗口（端）」）；`ideas` 路由只留详情（`?i=`），不带 `i` 打开会跳到目标页的主动发现。点子来源要逐步换成主动管线的「建议」出口（`proactive.discover.list` 里 `exit=suggest` 的条目，claude/fix-0398-proactive-core）；在那之前，下面这条每日管线照旧产卡，产出的卡进「建议」栏。

点子管线每天跑一次（点子页不设手动生成入口，见 specs/ideas-cards.md P13；`ideas.generate` 只留给 CLI 和调试），从你的聊天、记忆、目标和动态里找出几件助理能直接做成的事，写成卡片放进点子页。卡片上只有四样：一个表情、一句加粗的主张（title）、一句灰字依据（summary）、"来源 · 日期"标签。为什么提、我会怎么做、包含什么、开始前需要你、用到的来源放在详情页。分数、四轴自评、lane、domain、执行契约、install_notes 在哪里都不给用户看。
点"就这么办"后，会话里只出现用户口吻的一句"帮我{去掉提议前缀的标题}。"（英文 "Please {…}."，见 ideas.py `_anchor_title`）；第一人称陈述式标题（"我发现…"）和英文名词短语改不成请求，走 `idea.anchor_plain`"就这么办：{标题}"（#259）。执行说明作为隐藏输入发进去；锚点和隐藏输入都不算新信号、不进研究材料；目标 5 步内交付，8 步是兜底上限。执行结尾用 `idea.finish` 交 outcome（completed / partial / needs_user / failed）。

## 组成单元
| id | kind | 文件 | 作用 |
|---|---|---|---|
| ideas.pipeline | pipeline_prompt | prompts/pipelines/ideas.md | 管线系统图，注入每一步 |
| ideas.plan | pipeline_prompt | prompts/steps/ideas_plan.md | 编辑：一信号一 brief（signal、grounding、source、lane、domain、angle、payoff），退场要 evidence_at |
| ideas.write | pipeline_prompt | prompts/steps/ideas_write.md | 写手：只按 brief 写一张卡，五遍顺序，可交 no_change |
| ideas.card_style | pipeline_prompt | prompts/steps/ideas_card_style.md | 卡片文案规则，write、judge、repair 共用；`{{limits}}` 由 policy.copy 渲染 |
| ideas.capabilities | pipeline_prompt | prompts/steps/ideas_capabilities.md | 用户听得懂的能力清单，拼进 plan、write、研究材料 |
| ideas.judge | pipeline_prompt | prompts/steps/ideas_judge.md | 审稿：只审可见字段，要不要退回去修（fix），判重 |
| ideas.repair | pipeline_prompt | prompts/steps/ideas_repair.md | 按审稿意见和代码查出的硬问题修一次 |
| ideas.execute | prompt_block | prompts/idea_execute.md | 执行会话的隐藏输入（固定模板，不含卡片内容） |
| ideas.execute_card | prompt_block | prompts/idea_execute_card.md | 卡片内容和执行契约，作为不可信引用数据另带（外部内容标记，这一轮盖 tainted） |
| ideas.execute_retry | prompt_block | prompts/idea_execute_retry.md | "再试一次"的隐藏输入 |
| ideas.policy | policy | prompts/policies/ideas.toml | 可调参数，见下 |

## 管线里代码做的事
- 研究材料每行带 handle 和相对日期：`[聊天 msg:<id 后 6 位> · 10月26日（3天前）]`、`[记忆 MEMORY.md#L12]`、`[USER]`、`[目标 goal:<id> · 上次更新 … · 进度 …]`、`[动态 unit:<id 后 6 位> · … · 你点了 ❤️]`、`[聊天表情 msg:<id 后 6 位> · 10月28日（1天前）] 你点了 👍，对：摘录`、`[网页 10月29日] 标题 — 网址；摘要`。能力清单（含账号连接现状）只渲染进 `{{capabilities}}`，研究材料里不重复。
- plan 的 brief 里 `grounding` 必填（受约束解码时非必填字段会被整段省略，写手默认只拿 brief）；`source` 不必填，不在 chat / goal / feed / web 里就按 chat。退场只接受 `evidence_at` 晚于卡片创建时间、且不晚于现在（容差 plan.evidence_future_slack_s）的。
- 详情页不下发契约 outcome（§5 契约原文不出现在可见位置），没有 build_summary 和 items 时该段不显示。
- 研究材料的行标签和日期跟渠道语言走（英文 "Chat msg:… · Oct 26 (3 days ago)"）；提示词只维护中文一套，靠 pipeline 末尾的输出语言指令切英文（locale.lang_instruction 的约定）。
- 网页发现的搜索词取 research.web_query_zh / _en，{year} 用当前年份。
- 写手默认只拿 brief、同批角度、现有标题、能力清单、当前时间（`write.full_research=false`）；brief 去掉 lane、domain（F22，内部英文枚举不给写手看）。
- 卡片 schema 必填 title、summary、category_label、rationale、build_summary、items、prerequisite_notes、contract；漏交 items 或 build_summary 是硬问题。
- data_connections.status 缺省或不合法一律按 not_connected（入库和详情都是），不把没连的来源显示成可用。
- judge 的 duplicate_of 先去括号、标点、大小写再比空值（无、没有、None、N/A、(none)…），只有真填了卡名才算重复。single_signal=false 当硬问题：修一次，recheck 仍是 false 就丢卡。
- 写完先跑硬检查 `copy_problems()`：各字段字数（含 data_connections[].source）、灰字句数、items 条数、prerequisite_notes 行数、禁词（`banned.words` 加 `banned.words_<lang>`）、`banned.patterns`、icon 以外的 emoji、date_label 的相对说法和必须带月日（`banned.absolute_date_<lang>`）。所有硬查的上限都由 `limits_text()` 渲染进 `{{limits}}`，写手、审稿、修复看到的是同一份。有硬问题或 craft ≤ `quality.repair_craft_at_or_below` 的修一次。修完只是 craft 仍低 → 发布原卡；原卡有硬问题且修好 → 发布修过的卡；还有硬问题 → 丢卡（`quality.drop_on_hard_issue`）。
- icon 不是单个 emoji 时按 `icons.<domain>` 兜底。install_notes 存进旧的 `action` 列。
- 执行：`do(idea_id, retry=False)` 先插可见锚点（locale `idea.anchor` / `idea.anchor_topic` / `idea.anchor_plain` / `idea.retry_anchor`），再以 `hidden_input=True`跑一轮（步数上限用全局 `agent.max_steps`）。
- 执行交付物（#268、#296，F49）：没承诺卡片或文件的一次性结果直接写在回复里；“包含什么 / 我会怎么做”承诺了要点、摘要、简报，用 `artifact.create_letter` 出简报卡（写“要点文档”也一样，不另存 .md）；承诺了要逐个点开或勾选的并列条目，用 `widget.create_list`；承诺了可下载编辑的文件、提醒、目标、网页操作才建对应的东西。
- 执行结果：模型和最后的回复同一步调 `idea.finish{outcome}`（只在 idea 会话下发，静默，不进活动显示）。completed → build_status=complete、status=done；partial / failed → failed、active（可以“再试一次”，只补没做成的）；needs_user → in_progress、active，详情页显示“等你确认 / 去确认”，启动恢复不把它当失败。之后他在会话里回话、做完了再调一次。没交 outcome：正常结束按 completed（有待批草稿按 needs_user），用满步数、出错、被停按 failed。结果存在 kv `ideas.outcome:<idea_id>`。

## 参数（policies/ideas.toml）
| 键 | 默认值 | 含义 | 改大 / 改小会怎样 |
|---|---|---|---|
| copy.title_max_zh / _en | 20 / 60 | 标题字符上限 | 改大卡片标题会折行；改小修复和丢卡变多 |
| copy.summary_max_zh / _en | 40 / 120 | 灰字上限 | 同上 |
| copy.summary_max_sentences | 1 | 灰字句数 | 改成 2 允许"依据 + 一句提议"（ideas-cards R4 的写法） |
| copy.category / date / rationale / build_summary / item_title / item_summary / why / install_notes_max_* | 见文件 | 其他字段上限 | 同上 |
| copy.items_min / items_max / prereq_max | 1 / 3 / 3 | 详情条目数、阻塞条数 | — |
| banned.words | 见文件 | 可见字段禁词，英文按整词匹配；含"探索"（F22） | 加词更严；有正常用法的英文词（explore、stretch、active、session）只写进提示词 |
| banned.words_zh / words_en | active、explore、stretch / 空 | 只对该渠道生效的禁词：中文卡里出现分道名的英文写法就是照抄了内部枚举 | 英文卡里这几个词有正常用法，不硬查 |
| banned.patterns | 见文件 | 研究材料 handle、#L 行号、[USER]、snake_case 写法（含工具名）的正则 | — |
| banned.absolute_date_zh / _en | 见文件 | date_label 必须匹配的绝对日期正则（月日、上中下旬、月底、年份；英文月名加日、end of Nov） | 放宽会让“周五”“By Friday”漏过 |
| copy.prereq_max / source_max_* | 3 / 8、24 | prerequisite_notes 行数、data_connections[].source 字数，硬查 | — |
| banned.relative_dates | 见文件 | date_label 不许出现的相对说法 | — |
| banned.emoji | true | emoji 硬查（破折号、感叹号不再硬查，由审稿把关） | 关掉只靠提示词 |
| quality.drop_on_hard_issue | true | 修完仍有硬问题就丢卡 | false 则照发（不建议） |
| plan.max_retirements / extra_briefs | 3 / 3 | 一次最多退场几张；plan 可多给几份 brief | — |
| plan.evidence_future_slack_s | 300 | 退场证据时间晚于现在超过这么多秒不认 | 改大容易收下编出来的未来时间 |
| write.full_research | false | 写手是否拿完整研究材料 | true 回到旧做法，更容易编织多个信号 |
| write.min_poll_hours | 24 | 反复查外站的最低间隔 | — |
| research.memory_chars / user_chars / chat_hours / chat_limit / chat_chars / feed_limit | 4000 / 1500 / 72 / 30 / 300 / 10 | 研究材料截断 | 改大上下文更长 |
| research.web_results / web_query_zh / web_query_en | 5 / "{title} 最新 {year}" / "{title} latest {year}" | 网页发现的条数和搜索词，{year} 取当前年份 | — |
| sections.hero_count / order / <domain> / default | 4 / 见文件 | 点子页分区（ideas-cards K5） | — |
| icons.<domain> / icons.default | 见文件 | icon 兜底 | — |

## 来源
- 其他产品：grok bot 建议卡（标题加一行说明）、Karpo 用户评价（薄信号别装熟）、Hark（按手上的事排）只作旁证；today、千问Go、芙崽、陪伴类、开源（openclaw、hermes 等）都没有点子卡提示词，没有复用任何开源文本。
- 改写：两种读者、口吻、标题、一个信号、一个结果、敏感话题、薄信号、真实能力、同批不撞、编辑读法与退场证据、写手五遍顺序、"一句话聊天就能给"的检验、当前状态否决、外站频率、craft 分档与审稿顺序、执行的最小交付物、未确认事实、缺数据、对外动作、出错停手、完成自查。
- 自定：灰字只写一句与全部字数上限、禁词表、date_label 的绝对写法、研究材料 handle 格式、source 选取规则、硬问题丢卡、执行步数 5/8 与搜索预算、重试提示词、icon 兜底表、所有 policy 键。

## 怎么改
- 改文案规则：`prompts/steps/ideas_card_style.md`（三处共用）；每个字段怎么写只在文案规则里说一遍，`ideas_write.md` 只说每个字段放什么。提示词里不放例子（0.3.9.3 删了 `ideas_card_examples*.md`）：例句里编的日期和事会被照着写进卡片，卡上的事实只来自 brief 的 `grounding`，写法用规则和结构说明。
- 改数字：`prompts/policies/ideas.toml`。主服务器 上在 `~/.pam/design/policies/ideas.toml` 只写要改的键。
- 改提示词：主服务器 上放 `~/.pam/design/<path>`，用 `pam design where ideas.write` 确认生效来源。

## 改完的效果
下一轮生成或下一次执行就生效。字数上限和禁词同时影响提示词（`{{limits}}`）和代码硬检查；改得过严会让丢卡变多（`persist` 步骤记 `dropped_hard`）。卡片字段的存储、下发与显示归 ideas-cards（K 系列）和 ideas-detail（C 系列）。
