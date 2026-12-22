# Mika → Puse：App 使用知识、自学沉淀、回报核对（0.3.9.8 批）

来源：https://github.com/wangzan101/mika ，commit `7172c91311b2b9142bc395b0f2af4571f4c39c51`，Apache-2.0（本目录 `LICENSE`、`NOTICE`）。

## Mika 这一层怎么工作

1. **知识文件**（`core/src/main/resources/knowledge/apps/<名字>/APP.md`、`sites/<域名>/SITE.md`，`resources/skills/<名字>/SKILL.md`）：每个 App 一份 Markdown，开头一段 `---` 头部（`name`、`display`、`description`、`packages`、`aliases`、`pace`、`links`、`package_aliases` 等），正文写这个 App 的页面结构、入口在哪、哪些操作要先问用户、已知的坑。自带 23 个 App、18 个站点、6 个通用 skill。**自带的 23 份 APP.md 里没有一条 `links:`**——deep link 只有格式和执行机制，没有内容。
2. **索引与校验**（`core/…/knowledge/KnowledgeIndex.kt`）：构建期读全部文件，查头部键名、目录名与 `name` 一致、包名不重复、正文长度、App 与站点互相关联，写成 `knowledge/index.json`；有一处不合格构建就失败。
3. **匹配**（`KnowledgeStore.kt`）：`byPackage(包名)`；`matchTask(任务文字)` 按显示名 / 别名做确定性的字符串匹配（英文要单词边界；「设置」「浏览器」这类通用词要前面带「打开 / 进入 / 去」才算；命中词后面紧跟另一个 App 的名字不算），不调模型。
4. **注入**（`agent/ContextBuilder.kt` 的 `knowledge`、`agent/NoticePolicy.kt` 的 `knowledgeAfter`）：任务开局按任务文字匹配到的给一次；之后每次读屏（Observe / ListElements）按前台包名查，没给过的那份包成 `<context kind="app_knowledge" … trust="参考资料:可能过时,以当前屏幕为准">` 追加进对话；同一份只给一次，一个任务至多 3 份。
5. **deep link**（`LINKS_HEADER`、`tools.allowLinks`、`core/…/phone/LinkPolicy.kt`）：`links:` 每条「名称 | uri | 包名」，注入时列在说明后面；工具层只肯打开给过模型的那几条，`intent:` / `file:` / `content:` / `javascript:` 一律拒，`http(s)` 必须指定包名。
6. **自学沉淀**（`knowledge/AppKnowledgeLearning.kt`、`AppKnowledgeDrafter`、`prompts/roles/app_knowledge.md`）：任务结束后，按结局分「顺利办成（该 App 里至少 5 步生效动作）/ 磕绊（2 次没生效或 2 次返回）/ 没办成（至少 3 步）」，把在这个 App 里的动作清单交给模型起草一份只写界面事实的补充（至多 12 条，回 `NONE` 表示没什么可补）；阶段 Draft → Trial → Verified / Archived：用户收下后试用，用过试用稿的任务办成就转正式，没办成就归档（从教训学来的要连着两次）。补充跟在该 App 说明后面一起注入。
7. **回报核对**（`agent/AnswerReview.kt`、`verify/Grounding.kt`、`verify/Verifier.kt`、`prompts/roles/verifier.md`、`AgentLoop.conclude`）：回答里的数、编号、日期、引文要在这次任务读到的材料里有原文（字面核对）；有对外 / 不可逆动作、改完没重读、或字面没对上时，另请一个模型按材料逐条判 met / unmet / unknown；没对上先退回给执行模型一次，再没对上就标成「未确认」交出。**Mika 的产品路径 `reviewFinalAnswer=false`，只整理出处、不做这套核对；只有评测路径（`eval/`）才跑。**

## Puse 搬了什么

| Puse 文件 | Mika 来源 | 方式 |
|---|---|---|
| `core/src/pam/knowledge/apps/`（23 个 Mika 自带）、`sites/`（18） | `core/src/main/resources/knowledge/{apps,sites}/` | 原样复制，一字未改。`resources/skills/` 的 6 个通用 skill 当初也带来过，没有任何地方读，0.3.9.3 删了 |
| `core/src/pam/app_knowledge.py`：`parse_front_matter`、`build`、`_cross_check` | `KnowledgeIndex.kt`（`build`、头部键、交叉校验） | 改写成 Python：同一套头部键和校验规则；不产出 index.json，进程里读一次缓存 |
| 同上：`Store`（`by_package`、`app_named`、`package_for`、`match_task`） | `KnowledgeStore.kt` | 改写，匹配规则照搬（单词边界、通用词、紧跟另一个 App 名） |
| 同上：`check_link` | `core/…/phone/LinkPolicy.kt` | 改写 |
| 同上：`render`（注入块） | `ContextBuilder.knowledgePiece`、`LINKS_HEADER`、`knowledge.learned` / `learned_trial` 标题 | 自写，同一结构：说明正文 + 可直达页面 + 自学补充，标明是参考资料、以屏幕为准 |
| 同上：`Draft`、`next_stage`、`in_use`、`Learned`、`run_kind`、`valid_facts`、`draft`、`DRAFT_PROMPT` | `AppKnowledgeLearning.kt`、`AppKnowledgeDrafter`、`prompts/roles/app_knowledge.md` | 改写；阈值照搬（5 / 3 / 2 / 2、12 条、1500 字）；提示词是原文加一句「办成的经过里走通的入口顺序可以写成一条事实」 |
| `core/src/pam/phone_knowledge.py`：`gaps`、`on_reply`（退回一次）、`verify`、`VERIFY_PROMPT`、`check_result`、`apply_check` | `verify/Grounding.kt`、`AnswerReview.kt`、`AgentLoop.conclude`（`unconfirmed_nudge`）、`prompts/roles/verifier.md` | 自写，借流程：字面核对 → 退回一次 → 改动类或仍对不上的请模型拿最后一屏核对；提示词按手机任务能给的字段重写 |
| `core/src/pam/phone_knowledge.py`：`block_for`、`on_request`、`on_vision_request` | `NoticePolicy.knowledgeAfter`、`ContextBuilder.knowledge` | 自写（见下「不同」） |
| `android/…/hands/mika/MikaAction.kt`（`OpenLink`）、`MikaScreen.kt`、`hands/shell/ShellService.kt`（`startLink`） | `tools.allowLinks`、`cap/phone` 里打开链接的执行 | 自写 |

新写的知识（不是 Mika 的）：`apps/meituan`、`pinduoduo`、`taobao`、`jd`、`railway-12306`，以及在 `xiaohongshu`、`douyin`、`wechat`、`feishu` 末尾加的「Puse 场景路径」一节（这四份的 Mika 原文部分没动）。每条路径标了「已在真机核对 / 仅搜索核对 / 未核实」。

## 和 Mika 不同

- **放在 Core，不在手机上**：Puse 手机操作器每一步都经 Core 调模型（节点树引擎走 `llm.proxy`，截图引擎走 `phone.vision.step`），所以知识文件、匹配、注入、核对、自学都在 Core；已经装在手机上的旧版 App 不升级就能用上，改知识不用发 APK。手机只多了一个 `open_link` 动作。
- **注入方式**：Mika 把知识追加进对话、同一份只给一次（它的对话不裁）；Puse 的操作器每步只留最近 12 条对话，所以改成接在这一步的系统提示后面、每步都在，但**一次只有一份**（前台 App 的；前台是选图器、权限框这类没有知识的页面时沿用上一个；还没进 App 时用任务点名的那个）。
- **只在手机操作的那几步里**：主聊天的系统提示、别的工具、别的会话里都没有正文；主 agent 只在 `phone.use` 的工具说明末尾看到一行 App 名单（`app_knowledge.index_line`）。`core/tests/test_phone_knowledge.py` 有断言。
- **正文上限 6000 字符**（Mika 2500）：补写的几份带场景路径，2500 放不下；Mika 自带的都在 2500 以内。
- **自学起草即试用**：Mika 起草后要用户在设置页点「收下」才开始试用；Puse 没有这个页面，起草后直接进试用（注入时标「试用中，逐条对照当前屏幕再用」），办成一次转正式，没办成归档。存在 `<data_dir>/app_knowledge/learned.json`。用户没批准、中途接管、喊停的任务不学。
- **回报核对在产品路径上开着**：Mika 只在评测里跑；Puse 每次手机任务结束都做（`policies/tools.toml [phone_knowledge] check`）。判没做成时 `phone.use` 的 outcome 是 `unconfirmed`。
- **deep link 白名单**：Mika 放行「这次任务给过模型的」；Puse 把知识文件里全部链接随任务发给手机（`allowed_links`），手机只肯打开单子上的。
- **按页面选元素表还是截图（`pages:`，Mika 没有）**：APP.md 头部每条「页面名 | node 或 shot | 认这一页的屏上原文、…」，写真机上哪页元素表读得到、哪页只能看截图（网页容器、相机页）。注入时按这一屏的元素表认出当前页，在知识块最前面写一句「这一页能用元素表操作 / 只能看截图」；节点树引擎在 node 页上回 `look`（会掉进截图模式，而截图模式在后台屏上按坐标点常不生效）时退回一次叫它用元素表。另外操作器把 ref 写成 `@87` / `87` / `e87` 而这一屏有 `@e87` 时 Core 改写成 `@e87`——手机只认 `@eN`，写错连失败三次也会掉进截图模式。
- **元素表读不到时早切截图（Mika 靠模型自己回 look）**：只在系统提示里有 look 那一行（这次任务有截图兜底）时，Core 在 `phone_knowledge.on_reply` 把这一步改写成 `look`：认出的页在知识里标了 shot，第一步就切；这一屏元素表可读文字少于 `policies/tools.toml [phone_knowledge] sparse_chars`（默认 40），除了点 / 输入这一屏确有的 ref、第一次 wait、交回结果以外都切；同一页（元素表文字集合相同）第 2 次按返回离开、或第 2 次点这一屏没有的 ref，也切。一次任务只改写一次，Android 的 NodeSparse 照旧兜底。
- **已知路径、只打开入口的控件、候选深链（Mika 没有）**：`routes:` 每条「名称 | 按钮原文 → 按钮原文」，是真机走通过的点法，注入成「已知路径」让操作器一口气回 steps；`opens:` 每条「读屏名 | 在哪几页（pages 里的页面名，可空） | 点了打开什么」，标读屏名像对外动作、其实只弹入口的控件（小红书底部「发布」），审批 / 风险判断用 `Entry.opener(label, screen)` 查；`candidate_links:` 格式同 `links`，是还没在真机上验过的深链，不注入、不进白名单，真机验过再挪进 `links`。

## 没搬的

- 构建期产物 `index.json`、Gradle 校验任务；站点知识里的网页命令、脚本清单校验（`BundledScripts`）。
- `knowledge_search` / `knowledge_read` 工具、`GuideCatalog` 评分检索、`ChannelAdvisor`（选 App 还是网页）：Puse 的操作器没有工具调用，知识按前台包名直接给。
- 个人 skill 那一套（`PersonalSkills`、`SkillDrafter`、`SkillOutcomes`）、用户自己写的 `NOTES.md`、设置页里看 / 改 / 删自学补充的界面、「收下」确认环节。
- 已安装 App 列表参与排序（`installed`）：`match_task` 留了参数，Puse 这边没传。
- `assistant*` 头部键（Mika 的语音助手入口）：只为读得过上游文件而认，不用。
- **站点知识没有接进任何提示**：文件原样带来、进索引和校验，正文不注入（Puse 的网页操作走云浏览器那一套），但条目参与 `match_task` 的排序和「同一服务的 App 与站点只给一份」，所以不能当成没人读的文件删。通用 skills 没有任何读取路径，已删。App 知识按要求只进手机操作器。
