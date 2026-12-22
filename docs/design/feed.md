# feed：动态卡片的文字

卡种登记、结果路由见 [cards.md](cards.md)；什么时候写新的一期见 `policies/feed.toml [refresh]`。

## 它干什么

动态里每一帖的文字分两层写、分两层用：

- 给用户看的：标题、一句结论、最多几条一行的要点、一个类目词、一句「为什么给我看这条」。卡片和详情只画这一层，用户扫一眼就知道是什么事、和自己有什么关系。
- Familiar 自己读的：全文、来源、核对提示、选题、要不要在某天前行动。界面不平铺；用户点「讨论」时全文、来源和核对提示进那次会话的上下文（`feed_discuss.md`），之后的任务也从这里取。

写的时候就分开，不是写完长文再截：模型知道哪几项是给人扫的、哪几项是给自己留的材料，前者写短，后者写全。

## 字段

| 层 | 模型写的字段 | 存在哪 | 端上拿到的（`feed.list` / `feedstream.next` 的每个 unit） |
|---|---|---|---|
| 用户 | `title` | `units.title` | `title` |
| 用户 | `summary`（一句结论） | `units.summary` | `summary` |
| 用户 | `points`（字符串数组） | `units.points`（JSON 数组） | `points` |
| 用户 | `kicker`（类目词） | `units.kicker` | `tags`：类目词合长度时是 `[kicker]`，否则 `[]` |
| 用户 | `why_did_i_see_this` | `units.why_did_i_see_this` | `why_did_i_see_this` |
| 后台 | `body_md`（全文） | `units.body_md` | `body`（`layer="body"` 的旧帖详情还在用） |
| 后台 | `source_ids` | `units.sources`（代码换成标题和链接） | `sources`（详情里的来源链接） |
| 后台 | `verify_hint` | `units.verify_hint` | `verify_hint`（`layer="card"` 时界面不显示） |
| 后台 | `beat`、`stake_type`、`act_by` | 同名列 | 同名字段（排序、提醒用） |

端上另有 `layer`：`"card"` 表示这帖有给用户看的那层；`"body"` 表示旧帖或模型没交 `summary`，这时 `summary` 是读的时候从全文开头取的一两句（不写回库），`points` 是 `[]`，详情照旧显示全文。旧数据不回填、不重跑。

`card` 这个字段名留给会话结果同步来的卡片（`origin="output"`），和这里无关。

`units.summary`、`units.points` 是打开库时补上的两个可空列，库版本号没有加：旧版本不认它们也能开库、能写帖子（那些帖子按 `layer="body"` 显示），所以升级后还能退回旧版本。

## 配图

- 卡可能各带一张头图（`units.attachment` = `{"kind":"hero","src":…}`），端上 `FeedMedia` 原生支持，不是每张都有。
- 图只取来源这边：候选自带的 `image` 优先，没有才读这条卡第一个外部来源页的 `og:image` / `twitter:image`（相对地址按页面补全、`http` 补成 `https`）；每期最多 6 张、每张 4 s / 64 KB，出网走 `check_public` + `pinned_http`（同 `web_fetch`）。
- 抓不到（没有图、被拦、超时、不是 https）就不带：卡照常发，不写 `attachment`，也不为配图重跑这一期。

## 长度上限

上限都在 `policies/feed.toml [card]`，英文实例用 `[card.en]`，代码每次现取，改了下一期就生效。提示词里的数字由这里填，不写死在提示词文字里。

长度口径（`user_text.measure`）：中文实例里汉字和全角标点各算 1，字母、数字、半角标点两个算 1；英文实例按字符数。

超限怎么办（`feed_card.py`）：

1. 写完、审稿之后，`issues` 逐帖列出哪一项超了多少，和审稿人要改的并进同一次修改（`steps/feed_repair`），让模型重写得更短。不为长度多调一次模型。
2. 还超的，入库前 `settle` 用 `user_text.fit` 收短：先留开头放得下的整句；第一句就超了，退到逗号、顿号、冒号处加省略号；再不行退到词的边界。不会切在一个英文单词或一串数字中间。
3. 类目词不合长度就不显示，不截（截出来的半个词比没有更糟）。
4. 模型没交 `summary` 时这帖按 `layer="body"` 走，不让整期失败。

无限流的搜集卡（`steps/harvest_lede`）只有第 2–4 步：它一次备很多条，不为长度回头重问。

无限流的生成卡（`steps/gen_post` 解读 / 对照 / 知识，`steps/gen_chart` 数据卡）也分两层，拼同一段 `steps/card_layer`：原来那句收尾（`takeaway`）并进 `summary`，正文是后台层的 `body_md`，长度取 `[card] body_min_chars / body_max_chars`。文字卡走第 1–4 步（超限的并进 `steps/gen_repair` 那一次；只是超长、没修回来的用原稿收短，不丢卡）；数据卡不修（数字改了要重新核对），只走第 2–4 步。升级前写好、还在池里的卡没有 `summary`，照旧把收尾拼在正文后面，走 `layer="body"`。

用户或 Familiar 之后改了某帖的全文（`feed.update_unit` 带 `body_md`），那帖的 `summary` 和 `points` 清空，回到 `layer="body"`，免得结论和新全文对不上。

## 组成单元

| id | kind | 文件 | 作用 |
|---|---|---|---|
| feed.card_layer / feed.card_layer_en | pipeline_prompt | prompts/steps/card_layer.md、card_layer_en.md | 给用户看的那层怎么写。`feed.write` 和 `feed.harvest_lede` 共用这一段，规则只写一遍 |
| feed.write / feed.write_en | pipeline_prompt | prompts/steps/feed_write.md、feed_write_en.md | 每期的写作：两层 |
| feed.repair / feed.repair_en | pipeline_prompt | prompts/steps/feed_repair.md、feed_repair_en.md | 按审稿意见和长度意见修一次 |
| feed.harvest_lede / feed.harvest_lede_en | pipeline_prompt | prompts/steps/harvest_lede.md、harvest_lede_en.md | 无限流搜集卡的卡片文字 |
| feed.policy | policy | prompts/policies/feed.toml | `[card]`、`[card.en]` 上限，见上；`[refresh]` 只管调度（夜里、他在前台、刚看过时先不看，不分早报 / 午报 / 晚报）；值不值得写新一期由选题那一步判断：程序把上一期什么时候写的、之后他这边新增了什么交给它（`steps/feed_plan_refresh.md`），它交空选题就不写 |
| feed.design | doc | docs/design/feed.md | 本文件 |

代码：`feed_card.py`（`limits`、`spec`、`issues`、`settle`、`present`）、`user_text.py`（`measure`、`fit`）、`feed.py`（写作、修改、入库）、`feed_stream.py`（搜集卡、`unit_out`）。

## 中文版和英文版

这几份提示词各有两版，按实例语言选（`feed_card.tpl`）。Core 里别的管线提示词只有中文版、末尾加一句输出语言要求；这几份例外，因为长度单位（字 / 字符）和举的例词随语言不同。两版的变量集合必须相同，`tests/test_feed_card.py` 检查。

## 类目

- 类目是模型写的 `kicker`，给人扫一眼用的分类（「出行」「理财」「Travel」），不是标题缩写；Core 只在它合长度时放进 `tags`，现在最多一个。
- 端上从不截断类目：卡上一行放不下的那个和它后面的整个不画，详情里全部显示。宽度按汉字 1、字母数字空格 0.5 估。
- 旧 Core 没有 `tags` 时用栏目名 `beat`，显示宽度超过 8 就不上卡。

## 卡片版式（三端一致）

- 顶部一行类目（没有类目也留出这一行，同一排卡标题对齐），标题至多 2 行，一句结论至多 2 行，来源一行（`1 个来源 · 名称` / `N 个来源 · 名称…`）。
- 底部操作槽：表情回应、做好的结果的「打开全文」「回到对话」（`card` 非空时），右侧「讨论」；放不下时换行，不溢出。
- 「做好的结果」标签位已留（Web `SHOW_OUTPUT_TAG`、Android `SHOW_OUTPUT_TAG`），先不显示。
- 组件：Web `web/src/components/FeedCard.tsx`（样式 `.fcard*`、详情 `.ud-*`），Android `ui/feed/FeedCard.kt`。

## 还没覆盖的

- 用工具手写的帖子（`feed.create_unit`）没有 `summary`，走 `layer="body"`。

## 删除

- 每条都能删：卡片右下「⋯ › 删除」和详情底部同一个入口，先确认、不带撤销（同聊天里删卡片）。Core `feed.unit.delete`，所有端随 `feed.updated unit_deleted` 去掉。
- `units.deleted`：1 = 系统收掉（产物或原消息删了、模型工具删的，产物恢复时放回）；2 = 用户删的，不放回、同题不再写进新一期、同一份产物不再出。读路径一律按 `deleted=0`，老 Core 打开库也看不到，不升库版本。
- 做好的结果那条只删动态里这条，产物和原消息不动。
- 端上只在 unit 带 `deletable:true` 时出删除，老 Core 上不显示。
