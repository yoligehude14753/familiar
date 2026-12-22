# relationships：用户身边的人和圈子各一页，后台每小时整理，助理每轮读索引头部

完整规格（来源、现状问题 P-Rx、规则 R-REL-xx）在 内部规格文档（未随仓库发布），本文的规则编号与它一致。

## 它干什么
- 主聊天、旁聊、投递回合每轮看到 `memory/people/INDEX.md`、`memory/groups/INDEX.md` 的前几条（按亲近度）。这一轮涉及某个人、圈子、兴趣或活动时，助理先读那一页再回答；不猜关系；用户说了某人的新情况，助理把原话记进 MEMORY.md，不直接改人物页。
- 子 agent、定时 worker 也先读页，但不改页，要补充的写进结果。
- 后台管线（每小时）是人物页唯一的写手：有新的可见对话才跑；写手交整页，代码对账加两个独立读者审，问题合在一起修一次；页面变了或满一周就排一次亲近度。
- 用户要求忘掉某人时（人物页界面的“忘掉”），页删掉，名字的哈希进遗忘清单，以后的整理不会把这一页建回来；同时按名字、昵称、名（两字以上）走 `forget.execute`，MEMORY.md、USER.md、日记、记忆条目、摘要、待办、承诺、画像、相处线索和别的人物 / 圈子页 summary 里的同一个人一起清掉，INDEX.md 跟着重渲，相关消息进遗忘围栏。匹配时字母数字的说法按词边界（Ann 不中 annual、Joanne），名单上别人更长的名字先遮掉（忘李明不碰李明华）；只删名字和说法完全一样的那页。名单上别人也在用的名字（两个人都叫 Mike）不拿去扫，界面照 `verified_clean=false` 说“还有地方提到 TA”。目标、提醒、点子里的不自动改，`followups=true` 时界面照实说。忘掉圈子只删圈子页（圈子名多是常用词，不拿去扫记忆）。

## 组成单元
| id | kind | 文件 | 作用 |
|---|---|---|---|
| relationships.main_chat | prompt_block | prompts/blocks/user_chat/relationships.md | 主聊天、旁聊、投递回合（R-REL-01..05） |
| relationships.person_records | prompt_block | prompts/blocks/shared/person_records.md | 子 agent、定时 worker（R-REL-06） |
| relationships.person_records_pipeline | prompt_block | prompts/blocks/pipeline_step/person_records.md | 所有管线步骤，放在 ground_rules 之后（R-REL-07） |
| relationships.pipeline | pipeline_prompt | prompts/pipelines/relationships.md | 管线系统图 |
| relationships.pages | pipeline_prompt | prompts/steps/rel_pages.md | 写手（R-REL-09..18） |
| relationships.judge | pipeline_prompt | prompts/steps/rel_judge.md | 两种读法（R-REL-20） |
| relationships.repair | pipeline_prompt | prompts/steps/rel_repair.md | 唯一一次修复（R-REL-21..22） |
| relationships.rank | pipeline_prompt | prompts/steps/rel_rank.md | 亲近度排序与一次有界修复（R-REL-23..24） |
| relationships.policy | policy | prompts/policies/relationships.toml | 可调参数，见下 |
| relationships.notices | doc | core/src/pam/prompts/THIRD_PARTY_NOTICES.md | OpenClaw 改写对照与 MIT 全文 |

代码：`core/src/pam/mem/relationships.py`（管线、对账、遗忘抑制、索引）、`builtin_tools._guard_write`（R-REL-08 写入保护）、`agent.runtime_files`（R-REL-26 索引注入与降级）、`people_graph.py`（计数、分页、合并/拆开、存量重写）、`muse_rpc.py`（`people.index` / `people.page` / `people.get` / `people.same` / `people.merge` / `people.split` / `people.forget`）。

## 参数（policies/relationships.toml）
| 键 | 默认值 | 含义 | 改大 / 改小会怎样 |
|---|---|---|---|
| pages.max_bytes | 8192 | 每页字节上限 | 改小：更多页进修复被要求压缩 |
| pages.max_updates | 24 | 每次最多写几页 | 超出的按写手顺序截掉，下次再写 |
| pages.chat_write | false | true = 会话可直接写人物页 | 应急开关，打开就回到旧行为，违反“唯一写手” |
| rank.every_days | 7 | 没有页面变化时多久例行排一次 | 改小：排序调用变多 |
| index.people_head / groups_head | 8 / 5 | 每轮注入索引的前几条 | 改大：主聊天提示变长 |
| index.min_head | 3 | 常驻预算不够时最少保留几条，再不够整份省略 | — |
| window.max_messages | 200 | 每次最多处理几条消息 | 超出的留到下一小时 |
| window.message_chars | 1000 | 每条消息截断 | — |
| window.session_kinds | main, side, feed, idea, goal | 哪些会话的可见消息算证据 | — |
| window.require_user_message | false | true = 窗口里有用户消息才跑；不跑时不推进水位 | 打开省成本，只有助理可见消息的窗口会等到下一条用户消息再一起处理 |
| writer.memory_chars | 12000 | 写手看到的 MEMORY.md 长度（对齐 MEMORY_BUDGET） | 改小：后半段的人写手看不到 |
| writer.user_chars | 4000 | 写手看到的 USER.md 长度 | — |
| writer.touched_min_name_len | 2 | 名字短于它不做子串匹配 | 改成 1：“妈”这类名字会误把旧页全文塞进提示 |

## 代码负责的机制
- **拒绝整组原子中止（第二轮 Review）**：合并写手返回时保留原始 `merge_into` 边、目标页、别名链、圈子成员链与启动快照；写手等待、审稿、修复、写前及提交事务内都复核用户最新 `apart`。任一拒绝或相关修复失败则整组不写人物页、圈子/改链和派生记录，不推进水位、不执行 rank/reindex，`apart` 保持。
- **候选与姓名边界**：隐藏的历史弱候选不占据同对人物的展示/新证据位置；新有效证据可替换为一张更强理由卡，已有 `apart` 仍禁止。英文姓名/理由按词边界匹配（支持所有格，不把 `Ann` 命中 `annual`），中文保留子串语义。Android 人员页仅在旧 Core 明确 `unknown_method` 时降级 `people.index`，超时/保存失败保留当前页与候选并可重试，别名搜索保留合并前姓名。
- 写入保护（R-REL-08）：audience 是 chat / side / subagent / worker / delivery 时，`pam.write` / `pam.edit` 写 `memory/people/**`、`memory/groups/**` 一律拒绝，提示把原话记进 MEMORY.md。管线自己直接写文件，不经过工具层。
- 对账并进修复（R-REL-21）：slug 不合规、超过 max_bytes、kind 和已有的另一类页撞 slug，按 slug 写成问题，和读者的理由合在一起交给同一次修复；修复后再对账、再审，还不过就不写，保留旧页。超过 max_updates 的直接截掉，记进步骤记录 `over_budget`。群成员链了不存在的 slug 时悄悄去掉链接。
- 遗忘抑制（R-REL-19）：已忘的人和圈子的 slug、名字原文写进禁用表 `forget_block`（label 为空，只挡写入；08 遗忘修复把旧的 `memory/people/.forgotten.json` 名字哈希名单并进来，旧文件不再读写，人和圈子不再分开）。以下是旧版说明：只记 display_name 和不短于 `forget.min_name_len` 的昵称，名（first_name）和名单上同类别别人还在用的名字不记。旧版本混存的 `names` 只拿来比 display_name。apply 前丢掉命中的暂存页，圈子里被遗忘者的成员行整行删掉（有链接按 slug，没链接按名字，名单上还有人叫这个名字就不删）；旧版本留下的“（不记录）”占位行在管线下一次运行时一次性清掉；步骤记录只写哈希前 8 位。撤销一期不做，需要时删这个文件。遗忘围栏表 `memory_forget_fence`（B:memory-design）建好后，窗口自动排除围栏里的消息。
- 窗口与水位（R-REL-27）：门槛是“有新的可见消息”（含助理在可见会话里发的定时任务结果），不只是用户消息。窗口里只有隐藏或围栏消息时推进水位；`require_user_message = true` 时不跑也不推进；但这一批已经取满 `max_messages` 条还没有用户消息时照样推进，否则管线会停在同一批上。水位在审查和写入都走完后才推进，中途抛异常的那次下一小时重来。
- 合并（merge_into）：只有目标页在同一批里作为更新整页交上来，才删源页；没交时代码对账报问题、交给修复，修复后还不齐就不写，两页都留着。
- exec 写入保护（R-REL-08 补充）：会话用 `pam.exec` 改了 `memory/people`、`memory/groups` 时，命令结束后按执行前的快照还原，结果里带 `protected_restored` 提示；执行期间管线自己写过人物页时不还原人物页。自带 skill 和 `skills/.seeds.json` 同样处理。参考产品 有没有这层限制未取证，自定。
- 排序（R-REL-24）：列表必须恰好覆盖名单每个 slug 一次；不过就把“缺了 / 多了 / 重复”填进 `{{retry}}` 用同一个提示再问一次，还不过保留旧序。新页先排在同类最后。
- 索引（R-REL-26、R-REL-30）：INDEX.md 标题按语言版本（en：`# People (by closeness)`）。节标题（`## Facts` 等）和 frontmatter 键保持英文，是 `parse_page` 的解析契约，界面翻译。常驻预算不够时先把条数减半，降到 min_head 还放不下才整份省略。
- rank、updated 由代码盖，写手不交（R-REL-29）。

## 来源
- 其他产品：Tomo 记录群里没注册的人，作为“只在群里出现、和用户无交集的人不建页”的反面依据；Pally 人物卡（带出处、可编辑、Open loop）作为下面界面需求的依据。grok bot、today、千问Go、芙崽没有人物页机制。
- 开源：OpenClaw `docs/plugins/knowledge/corrections.md` 的“合并前先确认身份”翻译改写（MIT，见 core/src/pam/prompts/THIRD_PARTY_NOTICES.md）。
- 自定：写入保护与应急开关、遗忘抑制清单、窗口门槛参数、索引条数与降级、排序修复复用同一提示、INDEX 标题本地化、写手截断长度。

## 怎么改
- 改提示：`~/.pam/design/blocks/user_chat/relationships.md`、`~/.pam/design/steps/rel_pages.md` 等同名文件覆盖，下一轮（管线下一次运行）生效。`pam design where relationships.pages` 看当前生效的来源。
- 改参数：`~/.pam/design/policies/relationships.toml` 只写要改的键。

## 改完的效果
- 主聊天块改动下一轮对话生效；管线提示改动下一小时生效。
- `index.*_head` 改动直接影响主聊天每轮提示长度。
- `pages.chat_write = true` 后，聊天写的页不合规 slug 时由管线的改名逻辑兜底。

## 未定与交接
- R-REL-05：已完成。alignment 指针块落地后，`relationships.main_chat` 末尾的 ALIGNMENT_SYNTHESIS 那段已删除。
- 出处注释：rel_pages、rel_judge、skills_connectors 开头各有一行 `<!-- 出处：… -->`（OpenClaw MIT 署名），`design.text` 只剥这一种开头注释，不发给模型。
- R-REL-07：已完成。`pipeline_step/ground_rules` 里和 `pipeline_step/person_records` 重复的“先读那一页”一句已删除，由 person_records 块负责。
- 遗忘的对话入口：B:memory-design 的 `forget.confirm` 执行器（M-FGT-6）删 people / groups 页匹配行时，请调 `app.relationships.forget(slugs=[...], kind="person")`（只删点名的页；names 只认完全一样的 display_name / 昵称），这样遗忘清单会一起更新。

## 人多的时候（几百个人）
- **归圈子。** 圈子页成员一节链到谁，谁就在这个圈子里，一个人可以在几个圈子。写手收到程序查到的来源、群聊、通话/短信/私聊数量、最近来往、用户提到次数与共现项目，按有依据的事实更新圈子页，不靠名字相似直接认关系。
- **排序与计数。** Core 闲时按批数观察和用户消息。人物按最近来往日期、来往条数、用户提到次数倒序，再按亲近度和名字排；圈子取成员最近来往和计数之和。没有来往日期时回退页的更新日期。少于两字的名字不做子串计数，计数不是精确身份识别。删来源、删设备、忘掉时连带清计数和合并记录。
- **分页。** Web、Android 用 `people.page`，记忆页先圈子后人物，每个圈子先露 3 人、圈子先露 5 个、圈外人物先露 6 个，点「更多」向 Core 再取 20 行。搜索名字、昵称、合并前的名字和描述，搜索结果也分页。参数来自 `policies/relationships.toml [page]`，不是判断规则。`people.index` 留给旧客户端。
- **同一个人。** 写手的共现推测不会直接作为问题。只有当前用户消息明确提到候选人物，且两页存在相同的完整姓名、昵称或合并前名字，理由包含该重合依据，才可提问；泛称和短缩写不够。首页最多显示一条待确认项，旧弱候选隐藏。用户作答后其余未决旧问题退役，不伪造否认结论。否认会广播刷新；后台写入前再次检查 apart 记录，冲突时整批不写。详情页仍可手动合并和拆分。
- **描述与存量。** summary 两三句话，每次整段重写，不接「截至某天」、不写没查到或没发生的事。每小时整理结束后，有空才按 `[backfill]` 默认每批 6 页、每次 1 批改写旧页，不动正常对话水位。写入成功或模型明确说无需改动才出队，审查未通过、超出写页上限的放回队尾，下个闲时再做；用户改记忆则整批保留。
- **输入长度。** 聊天每轮默认只带 8 人、5 圈子的一行摘要，每行最多 60 字，聊到谁再读详情。写手名单超过 40 页不再逐行带摘要，超过 600 页只列前面的和本次涉及的；排序每次最多排前 60 页加本次变动页，其余保持相对顺序。
- **开关与边界。** `features.people_graph` 控制计数和存量整理。合并/拆开是用户修改已有记忆，不新增关系推断机制。已有实现包含 Core、Web、Android，未据此宣称已部署或已完成真模型/真机验收。

## 人物页界面需求（交 A3:memory-ui）
参考产品 没有 people 相关 RPC，人物页界面在 参考产品 里未取证；以下是按 Pally 人物卡和我们的数据结构定的最简做法（自定）。
- 入口：记忆页加一个“人物”分区（en：People），列表取 `people.page`，人和圈子分两组（“人”/“圈子”，en：People / Groups）。怎么分组、怎么排、默认露出几个见上面「人多的时候」。每行：名字（昵称用灰字跟在后面）+ 一行摘要。文字居左。
- 详情：`people.get`。顶部名字和摘要；下面按节显示，节标题翻译：Facts 基本情况 / History 往事 / The relationship 关系 / In common 共同点 / Open threads 未了的事 / Strengthening 可以做的事（en 用 Facts / History / Relationship / In common / Open threads / Ideas to stay close）；圈子：Purpose 是什么 / Members 成员 / Dynamics 怎么相处 / Themes 常聊的 / Open threads 未了的事。空节不显示。Members 里 `[名字](../people/<slug>.md)` 点了跳到那个人的页。`- [ ]` / `- [x]` 显示成只读的勾选项。
- 不显示：slug、rank、updated 原值、evidence、文件路径。可以显示“更新于 <日期>”（取 meta.updated，按本地格式）。
- 操作：人物页另有“TA 和另一个人是同一个人”与合并记录的“拆开”，分别调 `people.merge` / `people.split`。保留“忘掉这个人”（圈子：“忘掉这个圈子”）。先弹确认：人是“忘掉后，记忆和日记里关于 TA 的内容会一起删掉，以后整理时也不会再记回来。聊天记录不受影响。”；圈子是“忘掉后，这个圈子的页会删掉，以后整理时也不会再建。圈子里的人和记忆里的其他内容不受影响，聊天记录也还在。”确认后调 `people.forget`，返回列表。不提供直接编辑（人物页只有后台一个写手；要更正就在聊天里告诉助理）。
- 空态：“还没有记下谁。聊天里提到身边的人，我会慢慢整理。”（en：“No one here yet. As you mention people in chat, I'll keep notes on them.”）
- 刷新：收到 `people.updated` 重拉 `people.page` 与当前详情。

### 第三轮整改补充
- 每版写手结果（初稿及每次修复）都重新计算原始 `merge_into` 闭包、依赖页与圈子改链；修复稿首次提出合并同样在事务内复核最新 `apart`，拒绝时不写人物页、圈子、水位或索引。
- 拒绝作用域只覆盖实际参与身份合并的闭包；同圈但未参与合并的成员之间的 `apart` 不阻断正常合并。弱候选由最新有效证据决定展示，旧弱行保留审计。
