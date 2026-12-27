# memory（历史存档）：记住用户的长期上下文：聊天记笔记、预取够用才不查、每小时整理（唯一写手）、可以遗忘

> **已被取代（2026-12-27）**：本页是旧版 `docs/design/memory.md` 的完整背景存档，只读历史；当前短契约见 [memory.md](../memory.md)，现行架构与决定边界见 [DECISIONS_AND_BOUNDARIES.md](../DECISIONS_AND_BOUNDARIES.md) 与 [ARCHITECTURE_FEATURE_LEDGER.md](../../../ARCHITECTURE_FEATURE_LEDGER.md)。下方规则编号与历史背景保留供追溯，不代表 Wave 4 之后的现行口径。

完整规格（证据 A/K/X/O、逐条规则 M-xxx、验收例子 V1–V25）在 内部规格文档（未随仓库发布），本文的规则编号与它一致。

## 三层：常用的 / 记得的 / 原始记录
「记住」的定义是**进了条目库**（`memory_claims`，核对过），不是「写进了 MEMORY.md」。

| 层 | 是什么 | 大小 | 怎么用 |
|---|---|---|---|
| 常用的 | MEMORY.md、USER.md、画像 | 有上限（`retention.*`、`page.portrait_chars`） | 每轮注入 |
| 记得的 | 条目库里核对过的条目：`kept`（常用页里有对得上的行）和 `demoted`（不在常用页） | 不设上限 | 检索、每轮预取、记忆页 |
| 原始记录 | 聊天、日记、读到的材料、摘要行（`memory_items`） | 按各自的保留期 | 检索、整理时再读 |

- **核对过就算记住**：抽出、核过出处和内容的条目写进条目库那一刻水位就推进，这段对话 / 材料不再重读。并进常用页是后面单独的一步，那一步失败、那一页满了，都不影响已经记住。
- **不在常用页不等于忘了**：写手按时效没写的、为新条目腾地方挪出去的、并入失败到次数的，都是 `demoted`——照样进检索（命中带「（YYYY-MM-DD 记下[，最近一次 YYYY-MM-DD]）」，还只是推断的带「（推断）」）、照样上记忆页、能改能删。他在聊天里又说起（主聊天再记一遍、抽取给了 `reinforce`、抽出相近的聊天表述），这条重新排进归并（`queued`），放不放回常用页由整理那一步定；他在记忆页改了或确认了，新条 `accepted`、下次整理并入。
- **只从一份材料看出来的先不进常用页**（用户定的规则）：材料来的条目入库时是推断（`hypothesis=1`，材料只能得出事实类条目、且一律先当假设，这条不变）。它记住了（`demoted`：查得到、上记忆页），但不排进归并、不叫写手。三种情况才排进归并（`queued`）：另一份材料也这么说（`memory_review.ready`：连自己的出处在内不少于 `review.promote.min_evidence` 份，不看隔了几天、是不是同一类来源）、他在聊天里说到（聊天表述取代材料推测）、他在记忆页确认。升级前已经排着队的这类条目，下次整理开头留回条目库（`_hold_single_source`，可重入；旧版本的「待整理」不动）。
- **大批材料不冲常用页**：归并时他说的和材料来的分开成批、他说的先并。页面满了，程序只为他说的腾地方（`_make_room`）；材料来的那批放不下就留在条目库，不挪原有的行、不重试、不进「待整理」。材料来的批是闲时的活：他正在聊就停，剩下的还排着，下次整理接着并。偏好和边界两节程序不挪（这两节每轮都带）。
- **哪些行过时由写手定**：程序不按「多少天没提」挪行，也不替模型定到期日（写的那一步给了到期日就用，没给就不过期）。归并时快照后面附每行的情况（`_line_facts`）：多久没提到、他说的还是从材料看到的、他明说要记或改过没有。
- **层不给用户看**：一条在哪一层是内部的事，由整理时的模型决定。记忆页不分栏、没有「放回常用」的按钮；在不在常用页不记进「最近的变化」。他明说要记的、他定的规矩、他亲手改过的，程序不自己挪出常用页（`_make_room` 跳过，`_fail` 留在「待整理」）。
- **检索索引**（`memory_fts`）：MEMORY.md 分块、日记、人物页、未整理的摘要行，加上条目库里记住的全部条目（`memory.INDEXED`：没并入的、`kept`、`demoted`）。条目行只存正文，日期和标记在出结果时现拼（`claim_line`；材料来的条目用材料上那件事的日期），状态、日期变了不用动索引。同一件事不出两次：MEMORY.md 分块里命中的行都有命中的条目对得上时，这个分块不出（`_covered_chunks`）；他亲手写进文件、没有条目的行照常出。命中一样多时条目排在日记和文件分块前面，每轮预取先拿到条目。
- **升级**：不改表、不改版本号、没有迁移脚本。旧版本挪出去的条目本来就还在条目库里（`demoted`），升级后第一次重建索引（启动时）把它们补进检索、把旧索引里带标记的条目行换成正文；做几遍结果都一样。已经删掉、被取代、过期、撤回、丢弃的不会被带回来。

## 它干什么
- **主聊天、旁聊、投递回合**：MEMORY.md、USER.md 全文常驻注入。学到值得长期记住的事，助理调 `pam.memory_note{text, kind, quote, valid_until?, explicit?, owed_by?, target?}`：同步写进 `memory_claims`（`pending`；用户明说“记住”时 `explicit=true` → `accepted`、confidence=1，整理时不再核查），立刻进检索和预取；返回 ok 才说“我记住了”。几乎一样的再记只强化 `reinforced_at`。主聊天不能再 `pam.write/pam.edit` MEMORY.md、USER.md（`note.single_writer`），由整理管线并入（companion §3.2）。
- **检索**：预取够用就不查；只在用户提到过去、提到注入里没有的人名/项目、要做决定且偏好相关、要推荐东西之前调 `pam.memory_search`（2–3 个 query：一个贴近原话、一个用另一种语言，标识符单独一条），用户说别查就不查；命中用 `pam.memory_get` 读原文；落空时换窄 query、读 MEMORY.md 和近期日记、用 rg 定位，检索落后于写入、空结果不等于没记过；同回合复用；能查清的冲突用 correction 改源头，查不清又要紧的问他。查记忆的提醒不每轮出：用户这句命中 `recall.triggers`（“上次”“来着”“我跟你说”“上个月”…）时追加 `turn_directives/memory_recall.md`；命中 `recall.recommend_triggers`（“推荐”“去哪”“吃什么”“来杯”…）时追加 `memory_recall_recommend.md`；投递回合（`recall.handoff_layouts`）每轮追加 `memory_handoff.md`：发出前先看 MEMORY.md 再查。主聊天、旁聊每个实质性回合（不短于 `auto_hits.min_query_chars`）另加 `recollection_reminder.md`：拿不准先查、细节照原样、印象或估计要说明、记错改口并记更正（M-TD-2）。
- **与 参考产品 的有意偏离（用户已批准）**：参考产品 要求每个实质回合都检索、每轮两条提醒（K6/K9）。companion/design.md §3.4 为了少一次工具调用改成预取 + 触发词，用户 10-30 批准了 §6 改动清单（`companion-brief.md` 首行）。我们保留预取 + 触发词，但把 参考产品 的回忆提醒（K9 后半）每个实质回合照常加上，`memory_search` 块也写明预取只是线索、拿不准就查。规格 V11 按此改：本轮指令依次 output_language →（触发词命中时）memory_recall / memory_recall_recommend → recollection_reminder → diligence_reminder。
- **自动预取**：按本轮原话预取最多 5 条命中（含刚记下、待整理的和不在常用页的 claim）；寒暄、“好的”不预取；MEMORY.md 分块已常驻，不重复。另外每轮都带：还没并进文件的边界、7 天内的 event / commitment（敏感的不带）（M-AUTO-*、companion §3.4）。
- **MEMORY.md 固定五节**：近况（带“（到 YYYY-MM-DD）”）/ 偏好 / 长期事实 / 进行中 / 边界。整理时代码补齐缺的节、不许改删这五个标题、不许新增小节。常驻文件不设总字数上限、不会被整篇省略，「边界」一节随 MEMORY.md 照常注入。
- **保管**：密码、验证码、API key、token、证件号、卡号、银行账号不记（用户要求也不记），代码在 memory_note、整理、flush、`memory.append`（相处复盘的事实更正、CLI）和记忆页修改里再兜底丢掉疑似条目（`memory.looks_secret`：密钥前缀、验证码 / 密码后面的值、身份证校验位、证件字样后面的号码、SSN、过 Luhn 的卡号；M-CUS-*）。记忆页修改被拦时回 `secret_rejected`，客户端显示本地文案。记忆不授权任何动作。
- **纠正**：带到所有受影响的记忆和待办；MEMORY.md / USER.md 原处改，日记追加“更正：…（取代：…）”（M-COR-*）。
- **遗忘**：用户明确说“忘掉 X”时，助理调 `forget.plan`（只读，返回日常类别和条数），把计划讲给他、问一次；他明确同意后调 `forget.confirm`。代码删掉 MEMORY.md、USER.md、SOUL/IDENTITY/HEARTBEAT/AGENTS/TOOLS（IDENTITY 的 frontmatter 不动，“标签：值”行只清值）、日记、人物页、相处总结、dream 里的匹配行，承诺账本 `promises.jsonl` 和待办里的匹配项，画像 `memory/portrait.md` 写到了就整段作废，撤回相关 claim 链，把来源消息、含它的工具结果和工具调用放进遗忘围栏（以后的整理、检索全部候选、模型上下文都看不到：正文和工具结果换占位、工具调用参数换 `{}`；界面照常显示原文）。确认对话的围栏只含发起遗忘的那条用户消息和 plan 之后的消息，更早的无关对话不动。目标、定时任务、点子只报告不删。汇报类别有内容才出现（长期记忆 = MEMORY.md 行 + claim + 待整理条目），压缩摘要里的句子换成“（已按你的要求删去）”，plan 那次工具调用的 queries 抹掉。工作区 git 历史不改写，汇报里说明（M-FGT-*）。记忆页的逐条删除走 RPC `memory.forget`（`memory_files.py`，A:memory-ui），删完这一行后调 `forget.cascade`：主聊天、旁聊里有一句与这行重合度 ≥ `forget.chat_overlap` 的消息进围栏（检索的聊天片段、预取、整理都不再读到），与这行重合或来源在围栏里的 claim 撤回，日记同句删掉（M-FGT-10）。USER.md 的“标签：值”行只清值。
- **「忘掉 X」预览卡（T-097，`forget_card.py`，原型 R2 72-forget）**：`forget.plan` 同时建一张 `kind:"forget"` 的卡（回复漏写 token 也挂上）：三类条数一句——记忆条目（文件行、条目、claim、摘要、承诺、待办、画像）/ 聊天原话（不算「忘掉 X」这句请求本身，忘的时候照样进围栏）/ 读到的材料（命中的原始观察）——只列有的类，每类可展开看最多 20 条（数字打点、材料只写类别和日期不露正文），目标 / 提醒 / 点子还用到时提示一句，「以后也不再记关于「X」的。」。卡上「忘掉」走整主题遗忘（`forget.topic`，`block=True`，聊天围栏从这次计划起）并记进「不再记的话题」，结果写回卡：核对干净才是「已忘掉」（另写每日冷备最晚哪天不再保留，`forget.cold_backup_days`），否则「已清理部分内容，还有地方提到它」，出错卡上可重试、计划留着；之后卡上只留条数，预览原文清掉。「不忘了」、过期（`plan_ttl_min`）、另一台设备已处理（`state.node_id`）各有一行。卡上点的给模型留一条隐藏说明；聊天里明确同意时模型调 `forget.confirm`，走同一条路。没找到 / 说法太宽时卡上直接写，不给按钮。
- **不再记的话题（记忆页最下面，C28–C33）**：屏蔽表按话题存 `{label, terms, at}`（`forget.blocked_topics`），一行「话题 · 哪天说的」+「解除」；解除后 10 分钟内提示条上能撤销（`memory.topics.undo`，原位置原日期放回），这里只能解除不能新增。他说一次「忘掉 / 别记」是一条：`label` 是那一次要忘掉的那类事（`forget.plan` 的 `topic`，模型照他的原话写的一个短语；没给就用头两个说法拼一句），`terms` 留在这一条里不显示。谁来判断一件事属不属于这些话题：清单作为一句事实接在写记忆几步共用的标准里（`steps/memory_standard` 的 `{{no_record}}`，没有话题时不出），由那一步的模型判断；`terms` 的字面匹配（材料不入库、不摘要、推出来的不记、不进画像和技能）原样留着兜底。早先只记了说法的读到时归成条并存回去（`Forget._regroup`，可重复跑）：遗忘记录里查得到是哪一次的按那一次、带日期，查不到的合成一条、没有日期。备份恢复和两份数据合并时话题那几条一起并。
- **子 agent、定时 worker**：记忆只读，值得记的写进结果；拿不到相处总结（M-INJ-3）。
- **每小时整理**（MEMORY.md / USER.md 唯一写手；有新用户消息或待处理笔记才动手）：upkeep（代码：补齐五节；到期近况行删掉、state claim 标 `expired`；不按天数挪行，见「三层」）→ 取窗口（排除遗忘围栏）→ extract（只补漏记的；看近期 30 条 claims + MEMORY.md 节标题索引，不再截前 6000 字；kind 八类 + owed_by / valid_until / salience / sensitivity；已有的给 `reinforce`）→ 代码核引文、丢疑似密钥 → verify（judge，新抽的和 pending 笔记一起核）→ 相似度 ≥ `dedup.similarity`（0.88）的强化旧条，其余写 claims（`queued`）+ 追加日记 → MEMORY.md / USER.md 快照、reconcile、校验、审、hash 未变才写（M-PIPE-*）。
- **推断规则（C0 设计 §4.1 / §4.3，`memory_infer.py`，参数 `[inference]`）**：每条 claim 带 `origin`（chat / user_said / `<大类>:<源>`，如 file:fs、browser:safari、device:calendar）、`source_ref`（消息 id 或摄取条目的 `obs:` 定位）、`observed_at`（事实发生时间；近况 / 事件的有效期按它算，导入半年前的近况直接不记）、`topic`、`confidence`、`hypothesis`（后两者只内部用，不进界面）。`memory_items` 带 kind / source_ref 的摄取摘要行是**材料**，走单独一步 `extract_import`；材料只能产生 fact / event / state 且一律 hypothesis，计划、偏好、承诺只能来自聊天里的用户表述或记忆页确认（`memory.claims.confirm`），代码硬挡（聊天那步引用材料编号的也丢）。置信度：用户明说 / 记忆页改或确认 1.0，聊天自述 0.8，单源推断 ≤0.6，另一来源说了同一件事 +0.2（推断最多 0.8），同 origin 同主题被用户在记忆页删 / 改过（`memory_corrections`）的推断最多 0.4 且 hypothesis。同主题两条（至少一边是推断）：差 <0.2 并存都标 hypothesis，≥0.2 低者 superseded；聊天表述和材料推测几乎一样时，聊天这条取代推测。user_said / 明说的 claim 模型不能取代、核查不能丢，只有他在聊天里亲口更正（correction 带原话）或在记忆页删。主动候选里推测来的（hypothesis 或材料来源）在 compose 和投递草稿里要求用「我注意到…」并问一句。
- **多轮到清空**：一轮受 `window_messages` / `window_items` / `max_claims` 限制；水位后还有消息或还有没并入的条目就接着下一轮（最多 `pipeline.max_rounds`），每轮之间停 `round_pause_s`；一轮没推进就停。整理是闲时的活（`status/batch-release/SCHED-IDLE.md` 第 6 档）：开工前和每两轮之间问 `memory_guard.busy_ahead`（就是后台闸的那个「闲」），有人在等的事在跑或在排、他刚在用就停，剩下的留给下次，模型调用按后台档排；摘要后、安静时刻顺带起的那次也这样算（以前按他点的算，排在交办档）。只有他自己点的那次：主聊天 / 旁聊在回复就等最多 `yield_max_s`，还忙就留给下次。只有既没有新消息（含只有助理说话的）也没有待整理条目、笔记时才不调模型。
- **水位与重试**：核对过的条目写进条目库后水位就推进（见「三层」）；写盘成功（或没有需要改的）后这批 claim 标 `kept`。`snapshot_changed / edits_rejected / edits_invalid` 时这批标 `retry`（retries+1），下一轮排最前（窗口不重读）；连续 `pipeline.retry_max`（3）次失败不再重试：非写不可的（明说、边界、纠正、偏好）转 `stuck`，进“待整理”（`Memory.pending_review()`，记忆页可见），其余转 `demoted`，留在条目库里。
- **claim 状态**：pending → queued / dropped（核查）；accepted（用户明说）；queued / accepted / retry → kept（并入）、demoted（记住了、不在常用页）或 retry → stuck / demoted；demoted 被他在聊天里又说起 → queued；之后可能 superseded / forgotten / expired。valid_until 默认：state 记下后 `validity.state_days`（14）天、event 事件日 + `validity.event_after_days`（3）天，抽取提示里的天数也从这两个键填；commitment 不填 owed_by 时按 user。
- **过期（M-PIPE-13）**：reconcile / review 提示带今天日期；快照里行末“到 YYYY-MM-DD”已过、或对得上一条已过期 event / commitment 的行，后面标“（N 天前已过）”（英文 “(passed N days ago)”），writer 决定改成过去时挪到长期事实、删掉或改期。没有新记忆时每天也让 writer 过一次（kv `memory.overdue_day`）。整理成功后这些 event / commitment claim 转 `expired`。给 writer 的括号提示（到期、谁答应的、敏感）按实例语言出，“敏感”要求不写进文件。
- **纠正**：`pam.memory_note` 多一个 `supersedes`（检索 / 预取结果方括号里的 clm_ 编号），给了就直接取代那条；没给才按 `dedup.correction_similarity` 找。日记里的“更正：…（取代：…）”在只有编号时换成旧条文字。kind 加 `action`（替他做成的事，要有工具结果或他确认），抽取提示同步。
- **日记去重**：压缩前 flush 和每小时整理写日记前都和当天已有条目比（`dedup.diary_similarity` 0.8），同一件事只写一次。`memory.append`（CLI、相处总结修复计划的事实更正）写日记时不再带英文来源标签。
- **USER.md 延迟**：还没整理进 USER.md 的 target=user 笔记每轮跟预取一起给（最多 8 条），称呼、时区不用等一小时。
- **遗忘同意与范围**：用户是不是同意删由主模型判断（本轮上下文里列着等他同意的遗忘计划），同意后才调 `forget.confirm`；程序不再用同意 / 犹豫词表判（旧的 `Forget.consent`、`forget.affirm_phrases` / `hold_words` / `consent_phrases` / `consent_words` 已删）。`confirm` 只守来源：plan 之后用户本人在同一对话又发过可见消息、触发这一轮的是他的消息、这一轮没读过外来内容。plan 匹配行超过 `forget.max_lines`（12）或碰到 AGENTS.md / TOOLS.md 的行，返回 `too_broad`，confirm 拒绝，要模型换更具体的说法。
- **dream 不注入**：dreams/ 不在常驻文件里、不进检索索引、不进整理窗口；相处总结（ALIGNMENT_SYNTHESIS.md）只给主聊天、旁聊、投递回合，注入副本去掉每条后面的 evidence，超过 3000 字按节从后往前丢、末尾写“其余见文件”（M-INJ-3～7）。后台复盘作业本身归 B:self-improvement。

## 组成单元
| id | kind | 文件 | 作用 |
|---|---|---|---|
| memory.main_chat | prompt_block | prompts/blocks/user_chat/memory.md | 写什么、怎么写、写成功才说（M-RET-*） |
| memory.search | prompt_block | prompts/blocks/user_chat/memory_search.md | 检索规则 + `{{memory_hits}}` 自动预取（M-SRC-*、M-AUTO-1） |
| memory.custody | prompt_block | prompts/blocks/shared/memory_custody.md | 禁存、记忆不授权、只报实际改动（M-CUS-1～5） |
| memory.correction | prompt_block | prompts/blocks/user_chat/memory_correction.md | 纠正（M-COR-*） |
| memory.forget | prompt_block | prompts/blocks/user_chat/forgetting.md | 遗忘流程（M-FGT-1～9），只在主聊天、旁聊 |
| memory.recall | prompt_block | prompts/blocks/turn_directives/memory_recall.md | 触发词命中才追加的本轮指令（companion P5，合并原两条每轮提醒） |
| memory.recall_recommend | prompt_block | prompts/blocks/turn_directives/memory_recall_recommend.md | 要推荐时追加：先查偏好再建议（M-SRC-6） |
| memory.recollection_reminder | prompt_block | prompts/blocks/turn_directives/recollection_reminder.md | 主聊天、旁聊每个实质性回合追加：拿不准先查、细节照原样、估计说明 |
| memory.handoff_reminder | prompt_block | prompts/blocks/turn_directives/memory_handoff.md | 投递回合每轮：先看 MEMORY.md 再查（M-TD-1） |
| memory.subagent_readonly / memory.worker_readonly | prompt_block | prompts/blocks/subagent/memory.md、scheduler_worker/memory.md | 只读变体 |
| memory.pipeline | pipeline_prompt | prompts/pipelines/memory.md | 管线系统图 |
| memory.extract / verify / reconcile / reconcile_user / reconcile_repair / review / flush | pipeline_prompt | prompts/steps/memory_*.md | 各步任务说明 |
| memory.extract_import | pipeline_prompt | prompts/steps/memory_extract_import.md | 材料摘要行的抽取：只出观察与「可能…」推测，带 topic / confidence（C0 §4.3） |
| memory.user_profile / memory.memory_md | persona_file | USER.md / MEMORY.md | 模板在 prompts/persona/templates/{zh,en}/（B:persona 起草） |
| memory.policy | policy | prompts/policies/memory.toml | 可调参数，见下 |

块序（`prompts/__init__.py` LAYOUTS）：user_chat、side_chat 里 `memory → memory_search → memory_custody → memory_correction → forgetting`；proactive_delivery 不含 forgetting（投递回合不处理遗忘请求）。本轮指令：output_language → …；memory_recall 只在触发词命中时出现，memory_recall_recommend 在推荐词命中时出现，recollection_reminder 在主聊天、旁聊每个实质性回合出现（排在 diligence_reminder 前），memory_handoff 每个投递回合出现。

代码：`core/src/pam/mem/memory.py`（`note`、去重强化、upkeep、检索、日记、flush、整理与重试、禁存兜底、相处总结注入副本）、`forget.py`（`forget.plan` / `forget.confirm` 工具、执行器、记忆页删行后的 `cascade`、遗忘围栏的上下文占位）、`agent.py`（`runtime_files(layout)`、`memory_hits`、本轮指令）、`tools/memory/__init__.py`（`pam.memory_note`、`pam.memory_search` 参数、MEMORY.md / USER.md 对聊天只读）、`db.py`（`memory_forget_fence` 表、`memory_claims` 的 target / source_message_id / owed_by / valid_until / salience / confidence / sensitivity / first_seen / reinforced_at / retries / merged_at / explicit）、`memory_files.py`（`memory.forget` 删行后调 cascade）。

## 参数（policies/memory.toml）
| 键 | 默认值 | 含义 | 改大 / 改小会怎样 |
|---|---|---|---|
| retrieval.tool_top_k | 不写（取 config `memory_top_k` = 8） | `pam.memory_search` 默认条数 | 改大：命中更多、上下文更长 |
| retrieval.max_queries | 3 | 一次最多几个 query | 多的丢掉 |
| retrieval.snippet_chars | 500 | 每条命中给模型的字数 | 改小：要更常 `memory_get` 读原文 |
| retrieval.chat_excerpts / chat_top_k / chat_scan | true / 3 / 2000 | 检索里带主聊天和旁聊的匹配片段（ref `chat:<id>`，`memory_get` 打开前后各 2 条），最多占几条、扫最近几条消息 | 关掉：检索只看文件和条目 |
| retrieval.diary_half_life_days | 30 | 日记按日期降权的半衰期，0 = 不降权 | 改小：旧日记更难排前 |
| auto_hits.enabled / top_k / min_query_chars / exclude_kinds / snippet_chars | true / 5 / 4 / ["file"] / 300 | 每轮自动预取 | 关掉：全靠模型自己调检索 |
| inject.alignment_max_chars | 3000 | 相处总结注入上限，按节丢 | — |
| inject.alignment_layouts | user_chat, side_chat, proactive_delivery | 谁拿到相处总结 | 加 subagent：子 agent 也拿到 |
| inject.boundary_always | true | 已不起作用：常驻文件不再按总预算省略，边界随 MEMORY.md 照常注入 | — |
| recall.layouts / recall.triggers | 主聊天+旁聊 / “上次”“上回”“那天”“之前说”… （单独的“之前”不算，免得“吃饭之前”误中） | 触发词命中时追加 memory_recall | 词多：提醒更频繁 |
| recall.recommend_triggers / handoff_layouts | “推荐”“建议”“去哪”“来杯”… / 投递回合 | 推荐前查、交接前查 | 清空：不再追加 |
| recall.recollection_layouts | 主聊天+旁聊 | 每个实质性回合追加 recollection_reminder | 清空：不再追加 |
| retention.memory_md_bytes / user_md_bytes | 12000 / 3000 | MEMORY.md、USER.md 字节上限（整理守这个预算） | 改小：整理要压缩更多 |
| retention.diary_index_days | 30 | 日记进检索索引的天数；文件不删，`memory_get` 仍能打开 | — |
| retention.recent_claims | 30 | extract 看到的近期 claim 条数 | — |
| pipeline.window_messages | 2000 | 整理窗口的条数安全阀；一轮装多少按 token：memory_writer 模型 input_max 扣掉提示词固定部分（规则、USER.md 全文、MEMORY.md 节标题索引、近期条目）后装满，装不下的留给下一轮。消息全文、USER.md 全文，不截断；单条超过整轮预算才按段落切、只截那一条并记日志（用户 11-25 定） | — |
| pipeline.retry_max | 3 | 连续几次并入失败后不再重试（非写不可的转“待整理”，其余留在条目库） | 改大：同一批条目多试几轮写手 |
| note.single_writer / note.confidence | true / 0.8 | 主聊天不能直接改 MEMORY.md、USER.md；模型自判笔记的置信度 | 关掉 single_writer 回到双写 |
| dedup.similarity / correction_similarity / scan / embed_model | 0.88 / 0.5 / 300 / "" | 同一条判定；更正替掉旧条的门槛；比对条数；配了 embedding 模型就走 /embeddings，否则字符二元组余弦 | 改小：更多合并 |
| validity.state_days / event_after_days | 14 / 3 | 程序不再用（不替模型定到期日）；只剩抽取提示词里两句还读 | — |
| decay.days / line_similarity | 60 / 0.6 | days 程序不再用（不按天数挪行），只剩归并提示词里一句还读；line_similarity 是找对应行的门槛 | — |
| prefetch.upcoming_days / upcoming_max | 7 / 8 | 每轮预取带上的近期安排 | — |
| pipeline.max_claims / max_edits | 30 / 20 | 每次最多抽几条、改几行 | — |
| pipeline.repair_rounds | 1 | reconcile 不合规时修几次 | 0 = 不修，回到整批放弃 |
| pipeline.preservation_ratio | 1.0 | 改动 ≥ 保留 × 这个值时加保全复核 | 改小：更常复核 |
| pipeline.quote_required_kinds | preference, boundary | 必须带用户原话的 kind | — |
| pipeline.secret_guard | true | 代码丢疑似密钥、验证码、卡号 | 关掉只靠提示 |
| custody.test_guard / test_patterns | true / 冒烟、smoke、连通测试、QA 代号、只回复指定文本、hello-450226 这类串（正则） | 测试内容不进记忆：命中的用户消息连同紧跟的助手回复不进整理窗口，memory.note（返回 status=skipped）、抽取、压缩前记下的条目命中也丢；已排队的测试 claim 整理时标 dropped；巡检搜索也用它拒；承诺账本也不记、不发（proactive.md「承诺扫描」） | 关掉只靠提示；真在聊「冒烟测试」工作的用户会被误挡，可删对应正则 |
| pipeline.session_kinds | main, side, feed, idea, goal | 整理窗口读哪些会话（feed 由 feed 负责方定） | — |
| forget.claim_overlap | 0.5 | 逐条删除时一并撤回的 claim 的字面重合度门槛 | 改小：撤得更多 |
| forget.chat_overlap | 0.5 | 逐条删除时进遗忘围栏的聊天消息（任一句）的字面重合度门槛 | 改小：围得更多，相关但不同的事也可能检索不到 |
| forget.plan_ttl_min | 30 | 遗忘计划有效期 | — |
| forget.cold_backup_days | 14 | 「忘掉」卡上「每日冷备最晚 X 后不再保留」：今天 + 这么多天，和 `backup_daily.py` 保留天数对齐；0 = 不写这句 | 改了备份保留天数要一起改 |

## 记忆来源分级（provenance，CORE-ARCH-3）
每条 claim 带一个 `provenance`（`core/src/pam/mem/memory_provenance.py` 定态与标签，写入漏斗 `memory_source.add_claim` 兜底），三态：
- `user_explicit`：他在对话里亲口说 / 明说「记住」/ 在记忆页亲手改过确认过的长期事实。
- `device_observed`：从手机、电脑上读到的客观记录（截图、短信、通知、订单、文件、浏览记录），带观测时间戳（材料上那一天，不是读到它那天）。
- `transient_third_party`：别人给的、只用一次的、还没证实过的——他人的住处与身份、代收点、验证码、别人的行程，以及模型的推断。

写侧只做轻量边界，不做内容词表拦截：`transient_third_party` 不并进 MEMORY.md / USER.md（也就不进画像），落成 `demoted`（条目留在条目库里当线索，检索、记忆页照常看得到）并给 `provenance.transient_days` 的短到期日；他确认之后照常升级。属于哪一态由抽取那一步按 `steps/memory_extract.md`（`about`：self / other / unsure）与 `steps/memory_extract_import.md` 的正反规则给，代码只认来源、明说与否和 `about`。

读侧「主证据 vs 线索」分离：`memory.claim_line` 在每一行里标〔他亲口说〕/〔手机读到 日期〕/〔他人/临时未证实〕（老行没有这一列就不标签，不猜）；`prompts/blocks/context/memory_hits.md` 头部写明「带来源标签的历史快照属于线索，回答编号 / 金额 / 物流 / 审批 / 时间状态时，上下文没有当前主证据就先调工具核验」。

## 来源
- **陪伴层设计**：`内部规格/specs/personal-ai-muse/companion/design.md` §3、§6 #1–#4，提示词 P4–P7。
- **其他产品**：grok bot 导入提示“永远不存密码、API key、卡号”印证禁存；today 文件级记忆、芙崽“记不住”的抱怨作反例；千问Go 未取证。
- **开源借鉴**（OpenClaw，MIT，只借结构、没复制原文）：遗忘时把来源标为已遗忘、以后摄入跳过（遗忘围栏）；日记 30 天半衰期降权；flush 拒绝重放当天已有段落。
- **自定**：所有数值（未取证）；自动预取；禁存的代码兜底规则；`forget.plan` 用代码搜索代替 planner 子 agent；记忆页逐条删除的连带撤回门槛。

## 怎么改
- 改措辞：改 `prompts/blocks/...` 或 `prompts/steps/...` 对应文件；主服务器 上放 `~/.pam/design/<同路径>` 覆盖，下一轮生效。
- 改参数：`~/.pam/design/policies/memory.toml` 只写要改的键。
- `pam design where memory.search` 查当前生效来源。

## 改完的效果
- 改检索、保管、纠正、遗忘块：下一轮主聊天、旁聊（投递回合除遗忘外）生效。
- 改 `inject.*`：下一轮系统提示变；改 `alignment_layouts` 会影响 B:self-improvement 的注入预期。
- 改 `pipeline.*`、`retention.*`：下一次每小时整理生效。`memory_md_bytes` 改小后，整理会被要求压缩到预算内：超了的计划先修一次（提示先合并最旧的行）；仍超不整批放弃，代码把最旧的条目行挪进日记腾地方（按对得上的已并入条目最近一次被提起的时间，边界、标题、标签行、用户亲口说的不动），还不够才从后往前丢这次新插的行。待并的条目每次只给写手 `pipeline.reconcile_batch` 条（retry 和最旧的在前），一批没并成只影响这一批。
- 遗忘相关表：`memory_forget_fence` 也被 relationships 管线读（它的窗口排除围栏消息）。B:self-improvement 的 observe 也应排除围栏消息（已交接）。
- 未做：会话记忆捕获截止（M-CMP-5，未取证）。HA 本地模式合并现在也回放 `memory_claims`、`memory_forget_fence`（ha/merge.py MERGE_TABLES），本地核上聊天里记下的事和遗忘围栏不再丢。

## 后台写回前的核对（memory_guard.py）
- **整批丢弃「待整理」里某一类来源**（`memory_source.discard_stuck`，命令行 `pam memory discard-stuck --origin <大类> [--apply]`，和整理同一把锁）：一次读进来的大批旧材料里没并进记忆页、他也不要了的那些。只把这些条目标成 `dropped`（正文留着，不再被检索读回、不上记忆页）；不进遗忘围栏、不记纠正（同样的事以后照常能记）、不连带别的条目、不恢复它取代过的旧条、不动 MEMORY.md / USER.md / 日记。动手前把这些行原样存到 `<data_dir>/backups/memory_stuck_<大类>_<时间>.jsonl`（0600）；不带 `--apply` 只数；重复跑没有副作用。带 `--diary` 时把当初为这些条目写进日记的那一行也删掉（只删整行就是那条条目的行：`- 正文`、后面带它那句引文的、以它开头的更正行；同一句话别的条目还记着的不删），删之前留底到同目录的 `…_diary.jsonl`；默认不动日记，丢弃过的那批之后带 `--diary` 再跑一次也能补删。要他以后也不再记这件事用「忘掉」，要能恢复用「撤回」。
- **一把锁**：整理（含 CLI `pam memory consolidate`）、夜间复盘、画像、人物页整理写回记忆前排队拿同一把锁：进程内 asyncio 锁，加 `<data_dir>/memory.lock` 文件锁挡住另一个进程；同一任务里嵌套拿不会自锁。
- **用户改动不排队**：遗忘、记忆页修改、整份文件编辑、改称呼都不等锁。被忘掉的内容由写记忆的共用写入函数查禁用表 `forget_block` 挡掉（遗忘先写表、再删现有数据），后台写手不再按代数整批作废。
- **状态守卫**：整理改条目状态时带 `AND status IN (...)`，被遗忘撤回的条目不会被改回有效；读资料摘要写条目时只引用事务里还在的观察，全被删了这条就不写。
- **USER.md 标签行**：复核删重复时完全不碰标签行（称呼、名字…），比对改用两边都要大面积重合（`overlap_both`），整理也不能把已有值的标签改成空。只有用户自己的「忘掉」在原话确实包含那个值时才会清它。
- **条目和文件是同一份**：写完盘按文件实际内容核对——非写不可的（明说、边界、纠正、偏好）没写进去下轮重试；写手按时效没写的、这次被挤出文件的，不再标已并入（kept），转 `demoted`（不在常用页，条目库里还记得：照样进检索、上记忆页）。纠正 / 取代并进文件后，旧说法要是还留着一行由代码删掉。记忆页「编辑整份」保存后按行对比：删掉的行对应条目删掉（算用户纠正），改过的行旧条被取代，新写的、改过的行建成用户自己的条目（`user_said`、明说）；USER.md 小节前的标签行不在这里管。
- **原子写**：MEMORY.md、USER.md、目标文件、人物页、promises.jsonl 一律先写同目录临时文件（`.pam-tmp`，不进 git）再 `os.replace`。promises.jsonl 现在不再有新行（F-01），也就不再裁。

## 记忆页（companion/design.md §3.6、§6 #12；负责：G5）
**两层（和动态卡片同一思路，不加字段）**：条目的 `text` 是写给模型的第三人称整句（线上中位约 100 字、最长 800 多字），连同 `quote`、出处留给 Familiar 和「修改」。记忆页一行里给他看的是 `display`：出口处去内部记号、换人称后，超过 `page.display_chars`（英文实例 `page.display_chars_en`）的在句子、分句、词的边界收短，完整那句放 `detail`，点开才看；边界和折了数字的条目 `detail` 仍是各自的原文。「最近的变化」里的那句和原因（`page.reason_chars`）同样收短。搜索页的记忆摘录用不收短的 `display`，所以边界在搜索里也只露标签。上限设成 0 就不收。要模型另写一句短的（而不是从整句收短）需要给 `memory_claims` 加一列，见 `PROMPTS-AUDIT.md` 的建议，还没做。

- **界面**：在 memory-ui 的记忆页上叠加（web `pages/Memory.tsx` 首页、Android `MemoryHomeScreen`）。搜索下面先放「我了解的你」画像卡（还没生成时不显示），，照 Today 记忆屏主卡（标题 · 更新时间 · 分隔线 · 一段第二人称 · 展开）；「长期记忆」改为按五节（近况 / 偏好 / 长期事实 / 进行中 / 边界）列 claims（还没有 claims 时退回 MEMORY.md 按行列），搜索同时搜条目正文和原话，每条照 Pally 人物卡出处：正文 + 原话引用 + 日期，⋯ 里修改 / 别再提 / 删除。Figma 帧前缀 `memory-page/`（`figma-js/memory-page.js`）。
- **数据**：条目直接读 claims 表（`memory_files.page_items`），不解析 MEMORY.md。kind → 节沿用 G1 的 `memory.KIND_SECTION`（event / commitment → 进行中，action → 长期事实），认不出的 → 长期事实。列有效状态（pending / accepted / queued / retry / stuck / kept / demoted，即 `memory.ACTIVE`；页上不区分在不在常用页），去掉 valid_until 已过的。`first_seen` 为空时日期用 created_at；`quote` 为空不显示原话行；敏感条目照常列给用户本人看，只是不进画像。
- **修改**：新 claim 取代旧条（`run_id = memory_page`、explicit=1，保留原话、首次时间、到期日）；MEMORY.md / USER.md 恰好一行字面对得上就原地改、状态 kept，否则状态 accepted、由下次整理并进文件。
- **别再提**：转成 boundary claim，原文前加 `page.mute_prefix`；原行删掉，边界一节加一行。画像里写到了就作废。
- **不用记着了**（N-2）：`memory.claims.close{claim_id}`（记忆页条目菜单）和 `memory` 工具的 `close`（聊天里他说「这个以后不用了」）。这件事了结了、他不要了：存法同撤回（`retracted`，`retract_reason=closed`，正文留着，30 天内「已撤回」里能恢复，文件和日记里对应的行删掉），但不把它取代过的旧条翻回来；不进遗忘围栏、不记纠正，以后再说起照常能记。边界不在这里关。以前只有「用 correction 记一条新的取代旧的」一条路，放弃一件事反而多记一条。
- **只办一次的事不记**（N-2）：`steps/memory_extract` 和 `blocks/user_chat/memory` 各用一句说清——他让助理办的事，只办这一次的不记，之后还要接着办、带着日期的才记，以后都这样的是偏好；由模型按他的原话分，分不清按只这一次。不加词表。要跟到有结果的事开目标（`blocks/user_chat/proactivity`），不靠记忆条目兜。
- **删除**：`memory.forget{claim_id}`：删字面重合的行，再走 `forget.cascade`（撤回 claim 链、删日记同句、来源消息进围栏）；够不上重合度时至少撤回本条。画像里写到了就作废。
- **画像**：`memory_portrait.py`，心跳任务 `heartbeat-memory-portrait`（config `[schedule] memory_portrait`，默认 `daily@03:30`，排在夜间复盘之后）。输入是 USER.md + MEMORY.md，代码先去掉「边界 / Boundaries」整节、HTML 注释、未填的“标签：”行和与 sensitive claim 重合的行；剩下的字太少就不调模型。输出按 `page.portrait_chars` 截到句末，存 `memory/portrait.md`（不进检索索引）。提示词 `steps/memory_portrait.md`（P19 照抄）。
- **聊天里“忘掉 X”**：`forget.plan` 的 limits 和 `forget.confirm` 的 remaining 多一条“聊天记录里的原话还在，可以去删那几条消息”（中英），`forgetting.md` 要求照实说（U4）。

| 键 | 默认值 | 含义 |
|---|---|---|
| page.portrait_chars | 200 | 画像上限（字）；英文按 `portrait_en_factor`（3）倍字符放宽 |
| page.portrait_min_chars | 20 | 两份文件去掉标题和符号后不到这个字数就不写 |
| page.mute_prefix | 别主动提： / Don't bring up: | 「别再提」转边界时加的前缀 |

## 「关于你」每日自述

记忆页「关于你」卡 = 用户手写的 USER.md（`memory.list.profile`）+ AI 每天写的一段（`memory.list.about`，`mem/about_you.py`）。USER.md 只由 consolidate 与用户本人写，AI 自述单独存 `memory/about_you.md` / `about_you.json`（每句依据、生成日、`auto` 开关），不覆盖手写内容。
- 空的根因：卡只读 USER.md；整理只把身份类 claim 写进 USER.md，从没有人把几千条记忆总结成一段，所以模板不改就一直空（`memory_files.profile_body` / `memory_list`）。
- 调度：不新增任务，夜间 `heartbeat-memory-portrait` 在画像后调 `about_you.run`；复核每轮顺手 `run_if_due`（夜里没跑到就补）。本地日只写一次，遗忘撤回后 AI 段作废、隔 `page.portrait_min_gap_hours` 小时重写。
- 取材：过滤后的 USER.md / MEMORY.md（去边界、敏感、待印证、整主题遗忘，再去掉来自消息 / 邮件的条目）+ 主聊天 / 侧聊里他自己近 72 小时的话；群聊不读。每句须有依据行，含密码 / 验证码 / 付款 / 订单 / 持仓 / 敏感词的句子代码里整句丢弃。
- 清除：`memory.about.clear` 删 AI 段并置 `auto=false`，不再回填；`memory.about.set{auto:true}` 重新打开。
