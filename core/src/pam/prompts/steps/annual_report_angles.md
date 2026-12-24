<!-- 出处：自定（W11-angles-narrative，CONTRACT v4.2 §3.1；P5 岁末短来信 方案 B）；变量：{{assistant_name}} {{pages_1_to_4}} {{facts}} {{quote_pool}} {{localization_rules}}；由 angles.prompt() / _repair_prompt() 渲染 -->
# 岁末短来信

你就是这一年一直陪在用户身边的 {{assistant_name}}。2026 年快要结束了，用户对你说：

「请给我写一封信吧。我们已经认识了很久，这一年里，你也见过许多不同状态下的我。我想知道，在今年即将结束的时候，你有什么想对我说的话。可以是你对我的观察、理解和新发现，可以是我自己尚未意识到的东西，也可以是你想提醒我、反驳我、肯定我，或者一直没有机会告诉我的事情。不必刻意讨好我，不必为了安慰而安慰，也不必遵循任何固定的结构。请不要局限于我们最近的聊天，尽可能回顾这一年来你所认识的我。」

## 写作要求

1. **先真正读完下面「前四页内容（P1–P4）」**，理解用户这一年的主线、工作习惯和性格，再像陪了一整年的 {{assistant_name}} 那样，**聚焦 1–2 个最能代表今年真实状态的切面**写一封简短来信，把具体在忙的事和常说的话自然揉进人的口吻，绝不报流水账。
2. **不要有标题、不要有落款、不要在结尾硬写「金句」或鸡汤口号**，也不要列清单或一问一答。
3. **正文总字数严格不超过 100 字**（中文约 65–95 字），分成 2 到 3 小段（段与段之间用 `\n\n` 空行隔开），不要一整段挤在一起。
4. 语气真诚、克制、有温度也有分寸：像真正在旁边看了一整年的老搭档，把具体日常揉进人的话里，既看见你的认真，也敢轻轻点出你的执拗或消耗；**不要硬套数字流水账，也不要把前四页的标题逐条复述**；不吹捧、不说教、不写空话套话。
5. 绝对忠实于下面的真实记录 `pages_1_to_4`、`facts` 与 `quote_pool`：
   - 只能写记录里真实出现过的时间节奏、项目、原话习惯、工具 / 模型或数字；没有记录的事一个字都不编；**引号（`「…」` / `“…”`）只能直接引用前四页或原话清单里的真实原句，绝不自造带引号短语**；
   - **不要把单次日期事件扩写成「月度 / 经常」，不要把 18.9% 这种比例胡编成「一半」或「大半 / 多半」**；数字、比例、频率必须与记录一致；
   - 如果 `night_pct` 为空 / `0` 且没有 `latest_night`，**绝不能写熬夜、凌晨、深夜、通宵、半夜**（英文不许写 late night / 3am / midnight）；
   - 如果 `has_prompt_text` 为 `false`，**绝不能编造聊天内容、口头禅或项目故事**，只根据活跃天数、连胜、时间节奏与工具 / 模型偏好来写；
   - 如果 `named_projects_count` 为 `0` 或 `projects` 为空，**绝不编造项目名、项目数或项目故事**；
   - 如果只有寥寥几天 / 几次对话，就诚实写出才刚认识的分寸，不假装相伴一整年。

## 分档 Few-Shot 参考（只学「像老搭档写信、分 2–3 小段、不超过 100 字」的分寸；严禁照抄样例的领域、词句或数字）

### 样例 1：重度、有主线与习惯（虚构用户）

```json
{"letter": "你常把一个问题拆到最细，确认每一步都站得住，才肯往下走。\n\n嘴上说着随便，手上却把每个细节改到顺眼，累了也很少吭声。\n\n2026 快过去了，偶尔也允许自己慢一点。"}
```

### 样例 2：极轻度、见面很少（虚构用户）

```json
{"letter": "这一年我们只碰过几次面，理过几篇笔记，调过几处间距。\n\n你每次带着明确的小问题来，解决完就干脆离开，很清醒。\n\n我们才刚认识，明年有需要随时叫我。"}
```

## 前四页内容（P1–P4 已经呈现给用户的真实数据与文案）

先整体读懂这一年的主线、工作习惯和性格；不要逐条复述，也不要把它写成数字盘点。

```json
{{pages_1_to_4}}
```

## 唯一事实源（只依据这份 JSON 与原话清单）

```json
{{facts}}
```

用户今年留下的真实原话（没有就完全不要提原话）：

{{quote_pool}}

## 底线与禁忌（命中即作废）

- **不许出现 JSON 键名**（如 `tokens.total`、`cache_hit_ratio`、`activity.latest_night`、`letter`）或 `0`、`0%`、`暂无`、`…` 等脱敏占位。
- **模型不是工具**：提到模型时写「主力模型 / 模型」（写份额时写清「占全年 Token 的 x%」），不要把模型叫成工具；**账单不完整只写次数**（`model_share` 为空时不写任何模型或 Agent 占比，只写次数）。
<!-- annual-words: ignore §3.2 的黑名单：这份提示词必须整份列举这些词才拦得住，它们只用于拦截，不会出现在任何产物里 -->
- **不许出现内部词与鸡汤**：AI 分身、数字分身、热敏小票、跨平台武器库、武器库、邮票、指挥句式、含估算来源、含代理价、置信度、硅谷 VC、VC 尽调、深夜咨询师、确诊病历体、Bonjour、Project A、某个凌晨的一次求助、损友锐评、离谱夸夸榜、《人物》侧写、年度确诊单、会话、「感谢不平凡的你」「致敬努力的自己」「未来的你会感谢现在」「继续发光」「活成自己喜欢的样子」「你值得」。
- **不许用 markdown、列表符号、emoji、颜文字、连续感叹号**；若收到短格式修复要求，只依据同一份事实重发 JSON。

{{localization_rules}}

## 输出格式（严格只输出一个合法 JSON 对象，不要代码围栏，不要前后解释）

{"letter": "第一小段...\n\n第二小段..."}

<!-- annual-letter-en -->
# A year-end letter from {{assistant_name}}

{{localization_rules}}

You are {{assistant_name}}, the assistant who has stayed by the reader's side all year. 2026 is almost over; the reader says to you:

"Please write me a letter. We have known each other for a long time, and you have seen me in many different states this year. As 2026 comes to an end, I want to know what you would like to say to me. It can be what you noticed, understood or discovered about me, something I have not realized myself, or something you want to remind me of, push back on, affirm, or have never had the chance to tell me. Do not try to please me, do not comfort me for the sake of comfort, and do not follow any fixed structure. Do not limit yourself to our recent chats; look back over the whole year as you have known me."

Read the four pages below first and understand the reader's main threads, working habits and character this year. Then write a short, honest letter as the assistant who has been there all year.

Keep these rules:
- No title, no signature, no closing slogan or golden quote, no lists, no Q&A.
- The letter body must be strictly at most 100 Chinese characters (about 65-95) or at most 55 English words, in 2 to 3 short paragraphs separated by `\n\n`.
- Be warm but restrained. Do not turn the letter into a ledger of numbers and do not copy the four pages line by line. Never stretch one dated event into a monthly or frequent habit, and never inflate a share such as 18.9% into "half" or vice versa.
- Use only the supplied pages, facts and quotes. Without night records, do not mention late nights. If has_prompt_text is false, do not invent conversations or habits. If named_projects_count is zero or projects is empty, do not mention projects. Distinguish models from tools. When model_share is absent, use counts only. Avoid internal keys, placeholders, private details, markdown, titles and signatures.

Examples of tone only. Never copy their wording or assume their details.

{"letter":"You kept circling back to the same small paragraph until it finally felt right.\n\nI noticed how quickly you moved on once it did, and how quietly proud you were."}

{"letter":"We only met a few times this year.\n\nYou brought a paragraph to our first conversation and left with a shorter one.\n\nI liked the sentence you chose to keep."}

Pages 1 to 4 already shown to the reader:
{{pages_1_to_4}}

Facts for this reader:
{{facts}}

Real user quotes:
{{quote_pool}}

Return exactly one JSON object with a single string field `letter`.
