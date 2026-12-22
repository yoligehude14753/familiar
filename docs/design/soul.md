# soul：顶部形象此刻是什么状态、什么时候变

## 它干什么
用户屏幕顶部的形象跟着 Familiar 在做的事和聊天的情绪变。状态只由 Core 的 soul 引擎（`core/src/pam/chat/soul.py`）决定，经事件 `soul.state` 推给各端；画法和动画归 B:soul-avatar。

- 用户在输入框敲字：listening；停敲 6 s 或清空输入回 idle。
- 发出消息，回合一开始（压缩、记忆检索之前）：thinking；调工具超过 700 ms：working，旁边带按工具名查到的 emoji（🌐 浏览、🧠 记忆、✍️ 写文件……）；工具都回来了回 thinking。等子 agent、后台命令也算 working。
- 等用户批准：listening + 歪头（tilt）；批准后接着 working。
- 回合结束：回 idle。模型在回复末尾写了情绪标签 `[[soul:x]]` 时先显示这个情绪（带 ttl，到点回 idle）；出错或步数用完显示 concerned 2.5 s；用户自己按停止直接 idle。
- 只有可见回合驱动形象（chat、voice、idea；proactive、todo 只出回复情绪）；定时任务、子 agent、动态（feed）回合不驱动。App 里在动态讨论页发的消息走 `chat.send`，origin 是 chat，照常驱动。后台结果真进了聊天时挥一下手（idle + wave，3 s）。
- 用户在助手消息上点表情：按表情映射成情绪和动作（❤️ → happy + bounce 等）；回复进行中被点只播动作不改情绪；连点 1.2 s 内合并成一次，取最强的。模型自己用 `chat.react` 点的表情同样映射。
- 模型多步工作中途可以调 `avatar.set_state` 设一个情绪（每轮最多 1 次），至少显示 1.5 s 后回到当时的工作状态；回合在 ttl 内结束时情绪照常停满 ttl，再回 idle。
- 目标刚完成（`goal.updated{completed:true}`）：主聊天形象播一次 excited + sparkle + 🎉（`milestone.*`），播完回常态。
- 主聊天白天 30 分钟、夜里（用户时区 23:00–07:00）5 分钟没动静：sleepy + sleep。醒来先 surprised + wave 1.6 s 再进入目标状态。困倦只改形象，不进 prompt，回答不受影响。
- 断线重连、新开页面：`hello_ok.soul` 直接带当前状态；补推历史时跳过快照之前的 `soul.state`，不把断线期间的动作重播一遍。

情绪识别不额外调模型：要么模型在主回复末尾顺带写标签，要么代码按表情回应查表。

## 组成单元
| id | kind | 文件 | 作用 |
|---|---|---|---|
| soul.expression | prompt_block | prompts/blocks/shared/soul.md | 告诉模型它有形象、什么时候写 `[[soul:x]]`、什么时候调 `avatar.set_state`、不解释机制；user_chat、side_chat 里排在 `shared/formatting` 之后 |
| soul.tag_reminder | prompt_block | prompts/blocks/turn_directives/soul_tag.md | 本轮指令末尾一句：有情绪才写标签（小模型对离输出近的要求遵从更好） |
| soul.policy | policy | prompts/policies/soul.toml | 可调参数，见下 |
| soul.doc | doc | docs/design/soul.md | 本文件 |

代码规则不是 unit，写在 `soul.py`（文件头标了来源）：三源仲裁、防抖、最短显示、重复冷却、限流、困倦检查、标签解析与流式剥离、表情归一。`agent.py` 只加钩子：回合开头 `soul.turn_started`、流式 `SoulTagFilter`、`extract_tag` 后写 `meta.soul`、`soul.reply_mood`、`ends_turn_with_text` 分支、等子 agent 时 `soul.waiting`。

## 契约要点（全文见 proto/CONTRACT.md「soul 状态」）
- 事件 `soul.state {session_id, mood, action?, emoji?, intensity, ttl_ms, next, source, reason?}`。每个会话一个槽，新事件整体替换旧的。ttl_ms=0 一直保持；>0 到点回落到 next。只带动作的事件把当前 mood、剩余 ttl、next 原样带上。
- mood：idle / listening / thinking / working / sleepy（引擎专用）+ happy / excited / surprised / concerned / sad / proud / playful（情绪，必带 ttl）。客户端不认识的 mood 当 idle，不认识的 action 忽略；ttl 按收到时间算，从后台回来按经过时间重算；reduced motion 只换表情不播 action。
- action：nod、wave、bounce、tilt、look_away、sparkle、type、sleep。
- `soul.get {session_id?}`、`soul.typing {session_id?, typing}`、`hello_ok.soul {states, seq, typing_ping_ms}`、`core.status.features.soul_state = true`。
- 引擎状态只在内存里，Core 重启全部回 idle。

## 仲裁
1. 优先级：忙（listening、thinking、working）> 情绪叠加 > 困倦 > idle。
2. 情绪发出后至少显示 `affect.min_show_ms`，期间变成忙的生命周期变化顺延，之后直接替换它；变成 idle / 困倦时情绪停满 ttl，Core 用同一情绪、剩余 ttl、新 next 补发一次（不带动作）。情绪到期回落的目标和当时底色一致时不再补发。
3. thinking ↔ working 切换防抖 `lifecycle.debounce_ms`，工具很快时 working 不出现；回合开始、结束、审批不防抖。
4. 忙的时候（只算可见回合进行中，含等审批的 listening；用户在输入框敲字的 listening 不算）：tool 来的情绪立即叠加；reaction（用户点的和模型自己 `chat.react` 点的都算）、delivery 只播动作。模型回合中点的表情映射出的情绪记下来，回合结束没写标签时用它。模型既没写标签也没点表情，这一轮就没有情绪，程序不按他的话猜。
7. 后台消息进来（delivery）时如果正显示着情绪（比如主动推送回合刚出的 concerned），只挥手，情绪和剩余 ttl 不变，不用 idle 盖掉。
5. 同一会话 `affect.repeat_cooldown_ms` 内再出同一情绪（回复、工具）只续 ttl、不重播动作；动作在 `affect.mood.<m>.actions` 里轮换。用户点的表情每次都有动作。
6. 每会话每分钟最多 `pacing.max_events_per_min` 条，超出时丢中间态，到点只发最新。

## 参数（policies/soul.toml）
| 键 | 默认值 | 含义 | 改大 / 改小会怎样 |
|---|---|---|---|
| moods / actions | 12 个 / 8 个 | 契约枚举，给人看的清单 | 改了客户端不认识的会当 idle / 忽略 |
| intensity.min / max | 0.2 / 0.85 | 情绪强度钳位 | max 改小整体更收敛 |
| intensity.lifecycle | 0.5 | 生命周期状态固定强度 | — |
| pacing.min_action_gap_ms | 1200 | 两个情绪/表情动作的最短间隔，期间合并 | 改大更稳，连点反馈变慢 |
| pacing.max_events_per_min | 30 | 每会话每分钟上限 | 改小更省流量，中间态丢得多 |
| lifecycle.debounce_ms | 700 | thinking ↔ working 防抖 | 改小 working 闪得多 |
| lifecycle.visible_origins | chat、voice、idea、proactive、todo | 哪些回合驱动形象。不含 feed（动态归另一模块；只有 CLI `pam feed discuss` 用 origin=feed） | 加 schedule 会让后台任务也亮 |
| lifecycle.mood_only_origins | proactive、todo | 这些回合不亮 thinking / working，只在真发出消息时出回复情绪（没发就什么都不动） | — |
| lifecycle.error_ttl_ms / error_intensity | 2500 / 0.4 | 出错后 concerned 停多久、多强 | — |
| lifecycle.slot_idle_gc_min | 30 | 旁聊状态槽安静多久回收；会话已删 / 归档的下次困倦检查就回收，主聊天的槽一直留着 | 改小省内存，同一情绪连击计数更容易清零 |
| approval.mood / action | listening / tilt | 等审批时的样子 | — |
| typing.ping_interval_ms | 3000 | 客户端敲字时多久发一次 soul.typing（经 hello_ok 下发） | 改小更灵敏、请求更多 |
| typing.idle_timeout_ms | 6000 | 多久没 ping 回 idle | 必须大于 ping 间隔 |
| typing.stop_grace_ms | 800 | 收到 typing:false 后等多久回 idle（发送时避免 thinking 前闪 idle） | — |
| working.default / working.by_prefix | 🛠️ / 前缀表 | 工具名前缀 → emoji、action，最长前缀优先 | 新工具命名空间在这里加一行 |
| affect.allowed | 7 个情绪 | 回复标签可用的情绪；同时生成 prompt 里的 `{{soul_moods}}` | 删掉的情绪模型写了也当没写 |
| affect.min_show_ms | 1500 | 情绪至少显示多久 | — |
| affect.repeat_cooldown_ms | 60000 | 重复同一情绪只续 ttl 的窗口 | 改小动作重复更多 |
| affect.aliases | curious → surprised，另有中文情绪名（开心 → happy 等） | 标签别名，接住模型偶尔写的非英文原词（soul.expression 只教英文原词）。`[[soul:idle]]` 不是别名，是 soul.expression 里教的写法：有情绪字眼但不该有表情时写，表示明确没情绪。写坏的标签（少一个 `]`、单 `]` 后还有正文、内容超过 40 字、没闭合）也整段剥掉，情绪认不出就当没写。标签写法宽松：`[[ soul : x ]]`、大小写、全角冒号都认，流式过滤和落库用同一套规则 | — |
| affect.mood.<m> | intensity / ttl_ms / actions | 每种情绪的强度、持续、轮换动作 | ttl 改短情绪一闪而过 |
| tool.allowed_moods / max_per_turn | 7 个 / 1 | avatar.set_state 可设的情绪（实际取和 affect.allowed 的交集）、每轮次数；工具 schema 的 mood 枚举、工具描述和 soul.expression 里的次数都现取这两个键 | 交集为空或次数为 0 时工具不下发 |
| tool.ttl_ms_default / min / max | 4000 / 1000 / 15000 | avatar.set_state 的 ttl 缺省和钳位 | — |
| reaction.emoji_echo | true | 形象旁边回显用户点的表情 | — |
| reaction.mirror_assistant | true | 模型点的表情也映射到形象 | — |
| reaction.default / reaction.map | 只 nod / 19 个表情 | 表情 → mood、action、intensity、ttl；mood 空 = 不改 mood | 查表前去掉 U+FE0F 和肤色修饰符 |
| rest.idle_to_sleepy_min / night_idle_min | 30 / 5 | 白天 / 夜里多久没动静进困倦 | 0 = 不困 |
| rest.night_start / night_end | 23:00 / 07:00 | 夜里时段（用户时区 `app.tasks.tz`） | — |
| rest.sleep_action / wake_mood / wake_action / wake_ms | sleep / surprised / wave / 1600 | 入睡和醒来 | — |
| rest.check_interval_s | 60 | 多久检查一次困倦 | — |
| delivery.mood / action / ttl_ms | idle / wave / 3000 | 后台结果进聊天时 | — |
| milestone.enabled / mood / action / emoji / intensity / ttl_ms | true / excited / sparkle / 🎉 / 0.8 / 6000 | 目标刚完成时的庆祝 | enabled=false 关掉 |
| prompt.tag_reminder | true | 每轮末尾追加 soul.tag_reminder | 关掉后小模型漏写标签更多 |

## 来源
2. 其他产品：Grok Bot 状态表（`next + holdSeconds` 回落、`waking holdSeconds:1.6` → `rest.wake_ms`、认不出回 neutral、clip 洗牌轮换、`SetStatus` 工具）；Pally（收到先 👀、接下 👍）；Sesame（read the room）；Tomo（为用户成就高兴）；芙崽（表情固定、按服务器时区犯困、说困就不聊了，这些差评分别对应动作轮换、用户时区、困倦不进 prompt）。
3. 开源复用：OpenClaw `src/channels/status-reactions.ts`（MIT, Copyright (c) 2026 OpenClaw Foundation）的阶段划分、`debounceMs=700`、`errorHoldMs=2500`、工具到 emoji 对照思路，文件头已注明；OpenClaw AGENTS.md「React Like a Human」只受启发，用自己的话写进 soul.expression。Amica（MIT）`[happy]` 标签和 AIRI（MIT）`<|ACT|>` 标记：主回复顺带情绪、流式剥掉、归一化、未知丢弃、强度钳位，代码自写，语法改成 `[[soul:x]]` 和现有 `[[widget:id]]` 一致。
4. 自定：三源仲裁和优先级、每会话一个槽、`next` 字段、`soul.typing`、`hello_ok.soul` 快照和补推跳过、可见回合、`ends_turn_with_text`、表情映射取值、全部键名和默认值、prompt 正文、`typing.stop_grace_ms`、用户点表情不受重复冷却限制、模型回合中点的表情只播动作（情绪留到回合结束没标签时用）、delivery 不盖住正在显示的情绪。

## 怎么改
- 参数：主服务器 上写 `~/.pam/design/policies/soul.toml`，只写要改的键（按键深合并），下一轮生效，不用重启。例如 `[affect.mood]\nhappy = { intensity = 0.6, ttl_ms = 2000, actions = ["nod"] }`。类型不对的键回落默认值并记一条警告。
- prompt：`~/.pam/design/blocks/shared/soul.md`、`~/.pam/design/blocks/turn_directives/soul_tag.md` 整份替换。改标签语法要同步改 `soul.py` 的 `_TAG_RE`。
- 确认生效来源：`pam design where soul.expression`、`pam design where soul.policy`。

## 改完的效果
- `affect.allowed` 同时改 prompt 里的可选情绪、标签校验和 avatar.set_state 的可选情绪；`tool.allowed_moods` 只再收窄 avatar.set_state。
- `lifecycle.visible_origins` 改动影响形象会不会在后台任务时亮起；`agent.status`（A:chat-status）不读这里。
- 客户端（soul-avatar）按契约消费；本领域不画形象。标签命中率在 主服务器 上跑 `pam soul stats --days 7` 看（只读，按回合算，分段回复算一条：replies 回合数、tagged 模型写了标签的回合、tag_rate、by_mood 标签情绪分布、shown 用户实际看到的情绪分布）。
- 多进程：`pam chat` 等 CLI 回合在本进程自己跑 soul tick（防抖、顺延照常发）；网关进程每次困倦检查按 seq 增量查一次事件表，看到别的进程在主聊天跑的回合就算有动静，不会误进困倦。typing 超时只在网关进程。
- 测试：`core/tests/test_soul.py`（policy、prompt 顺序、标签、生命周期、表情、工具、困倦、快照）。
