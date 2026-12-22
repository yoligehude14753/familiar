# proactive：Familiar 什么时候先开口、什么时候不开口

## 它干什么
> 历史：M34 前。下面标了「历史：M34 前」的各条（每小时推送、followup、补位研究、Heartbeat 巡检、答应过的提醒与承诺扫描、compose 写消息）写的是已删的旧管线（`proactive.py`）。现行链路是事件触发（`proactive_triggers.py`）→ 判断（`steps/proactive_judge`）→ 工作单 / 出口卡（`proactive_exits.py`）→ 投递（`proactive_deliver.py`），见「主动判断与出口」。
- （历史：M34 前）**主动推送**：每小时跑一次（`[schedule] proactive`，默认 `hourly@20`）。代码按打开的类别收候选（目标落后、定时任务出错、你提过的事、没聊完的事、巡检发现、目标简报，以及默认关着的动态截止、新点子、等你确认的事），去掉近期处理过的；research 和 compose 都看得到最近 `already_told_hours` 小时里所有会话已经发给用户的内容，代码在投递前再按字符重合度兜底一次（同样的内容不发，记 `dropped`）；模型打紧急度、回源核实并备好具体帮助、编一版；代码再按总开关、暂停、安静时段、过期拦一遍（没有每天上限，也没有两条之间的最小间隔）；最后主助理在主聊天里核对，用自己的话发，或者调用 `pam.nothing_to_do` 不发。
- **事件触发与工作单（C1'，`proactive_triggers.py`，接口约定 `status/mvp/contracts/proactive-work.md`）**：不按时段。触发只比较库里存的确定性事实：新材料（ingest `ingest.updated` 之后的新观察，kind 属于 `triggers.material_kinds` 的某一类——端上报的是带点的 kind，名单项等于整串、是前缀段或其中一段都算，`file.meta` 归 `file`、`browser.bookmark` 归 `bookmark`，末段在 `material_skip_suffixes` 里的不算；只算新发生的：入库时间减观察自身的发生时间不超过 `material_fresh_minutes`（60），回填进来的历史数据不触发；同一类合成一个触发，同类还有没判的就并进去；源 `agent.*` 是其他 agent 的会话，按源各算一类；应用内上传；新产物，工作单自己产的不算）、新背景（`memory_claims` 新行，`status IN (kept, accepted)` 且非 hypothesis，一次整理合成一个）、日程临近（kind 属于 `triggers.calendar_kinds`（event，匹配同材料：Android 的 `event`、Mac 的 `calendar.event` 都算，`calendar.event.removed` 不算）的观察，开始时间在 `triggers.calendar_hours`（24）内且有人物 / 地点 / 机构或写了地点、与会人、议题；已经开始的不算，同步进来的过去日程不触发；同一个日程按 raw_ref + 开始时间只记一次，一次扫描最多 50 个；排着没判到、判的时候已经开始的直接记 quiet 不调模型）、用户反应（对主动消息或预览卡点 👍 类、紧跟着说「继续」、预览卡「打开 / 继续做」）、外部信息命中（feed_stream 新采到的 `harvest_items` 标题 + 摘要命中背景词 ≥ `triggers.feed_min_hits`（2）；背景词 = 进行中目标、非 hypothesis claim、24 小时内日历）。可研究主题（同一兴趣 ≥3 次观察）归 studying。每个触发 key 唯一落 `proactive_triggers`（幂等、重启不丢）；事件到达后去抖 `triggers.debounce_seconds`（120）扫一遍一起判，整点主动推送开头再补扫一次；Core 重启后还有没判的触发，`pam serve` 起来时照新消息的去抖补排一次（`Triggers.resume`，排着的那次去抖不跨重启）。判之前代码先挡：这一类被「别再做这类」关掉、预览卡 👎 冷却中（14 天）、画像里一条相关背景都没有（不调模型）。worth_it 的模型调用不设每小时 / 每天次数（11-11 去掉原来的 6 / 40 次上限）：每判完一条重选事件优先项，材料排在后面；新事件去抖到时会让在途的弱判断先让路，原触发留待下轮，不增加失败次数。主聊天正忙时弱信号照常让路。去掉上限时一次性把以前被上限记成 quiet 的触发（48 小时内）放回待判、把「今天已到上限」挂到明天的主动推送候选改成现在就能再看（`Triggers.release_capped`，kv `proactive.caps_released`）。然后每个触发一步 `steps/proactive_worth_it`（候选背景 = 触发自带的 claim + 按触发文字字面命中的 `kept / accepted` claim，他在聊天里刚说、还是 pending 的边界和纠正也算，「这周不买」当场挡住同一件事再提）：必须引用给它的 claim id、说清现在做的价值；代码再校验 claim id、7 天指纹去重（`(W, topic)`；用户反应只和反应类比，继续深做不被原主题挡）、「不相关」过的同 origin + 主题 14 天静默；引用的全是 hypothesis 时 `commitment` 强制 `low`（只做整理、摘要或先问一句，文案用「我注意到…」）。不值得记 `proactive_log`（`item_key=trg:<key>`，`category=W`，`outcome=quiet`，reason 以 `[quiet] ` 开头）；值得就 `enqueue_work{trigger, claim_ids, brief}` 写 `proactive_work`（`outcome=enqueued`）交 C1'-2 登记的后台执行器。通知式消息（预览卡、推送）发之前过 `work_notify_gate`：总开关、暂停、安静时段、`min_interval_minutes`、这一类的 👎 冷却照旧（不按条数）；发了记 `msg:work:<id>`。主聊天正忙时后台让路。worth_it 模型失败重试 `triggers.max_attempts`（3）次后记 quiet。
- （历史：M34 前）**Heartbeat 巡检**：常驻 worker 约每 30 分钟（`[schedule] heartbeat`，部署层，不进 policy）按 `HEARTBEAT.md` 清单做轻量检查。清单为空不跑。模板默认带两项，都是巡检工具（`pam.read`、记忆、目标、定时任务列表、浏览器搜索）查得了、又没有别的 producer 管的：目标里写明的截止或下一步快到了还没动、USER.md 里他在意的事有没有直接影响他的大变化。companion P10 原来的三项（云主机和节点在线、降价到线、包裹状态）本期没有数据源，巡检查不了、每 30 分钟白调一次模型，"节点"也是开发者向的内容，10-31 换掉；近两天的安排由承诺扫描负责。已有工作区的 HEARTBEAT.md 还是旧的空模板，或原样是旧三项时，启动时换成新默认（空模板只补一次，kv `heartbeat.default_seeded`），用户写过、改过清单项的不动。清单项要的数据查不到时，巡检 surface=false 并在 note 写查不了什么，不猜。巡检提示词直接带上 `{{today}}`、USER.md 和 MEMORY.md 正文（去掉注释），工具轮 `heartbeat.max_tool_rounds`（6）；清单项要看外面的变化、资料里又写了具体对象（产品、股票、活动、地方）时，每个对象 `browser.search` 一次，只认带出处和日期、影响到他的变化。搜索有代码门槛（`heartbeat_gate.py`，0.3.9.1）：查询像测试 / 冒烟内容（`memory.toml custody.test_patterns`）的联网和记忆检索都拒；`web_search` 的话题要和进行中的目标、USER.md「他在意的事」或主动消息偏好的「话题」至少有一个词对得上；一次巡检联网（`web_search` + `web_fetch.open`）最多 `heartbeat.max_searches` 次；一个锚点都没有时不给联网工具。原因：线上冒烟对话被记成「他最近在读《冒烟测试 450226》」，巡检拿去搜了四次。原因见 status/proactive-fix.md 11-01：不给日期时 Qwen 自编日期，把下周的事报成明天并标 urgent；不附文件时 4 轮全花在读文件上，一次没搜。#117 的三项默认清单（10-30）也算旧默认，原样没改过的启动时换成现在的两项。每个清单项有稳定键，库里记上次结论，只有结论变了、用户需要知道时才入队。"同一结论"不看措辞：模型标 `same_as_last`，或标题+详情哈希相同，或三元组相似度 ≥ `dedup.similarity`，都不再入队；新结论记第几次（episode），候选 id = 项键 + episode。结果存库，不写回文件。
- （历史：M34 前）**答应过的提醒（A）**：Familiar 在聊天里答应过"到时候提醒你"、又没建成定时任务的，由承诺扫描记进账本，到点照常发。和用户自建的定时任务一样，不受总开关、暂停、类别、退避约束。不分类、不 research / compose。到点说一句就完的提醒（what 里有"提醒 / remind"、引号外没有"等…/如果/回到/上线/once/when"这类条件）按模板直接发进主聊天（"到点了，提醒你：…"，内容取引号里的原话或去掉"…提醒他"前缀），不起模型回合、主聊天忙也照发；带条件的才进投递回合核实条件。**同一条提醒只发一次**：已有用户定时任务在发的（任务在 `when` 前后 `producers.promised_task_match_minutes` 分钟内跑过或会触发，且去掉数字和"提醒他"后内容二元组至少 `promised_task_match_overlap` 落在任务标题 + 说明里）在入账、设定点任务、到点发之前都先对账，记为兑现（账本 `state=done`、`covered_by=<job_id>`），定点任务不为它设、到点和整点都不再当候选；承诺扫描给模型看的定时任务也含 24 小时内刚跑完的一次性任务；自己发过的记 `proactive_log` 和账本 `state=done`，模板发送前再查一次去重，定点任务和整点管线同时到也只发一次。设置页"你让它设的提醒和定时任务照常发"指的就是它和 cron。主聊天的首选仍是当场 `cron.add`。承诺扫描本身也不受总开关和暂停约束（关着、暂停时答应的提醒照样入账）。到点靠内部一次性任务 `heartbeat-promised`（kind=proactive，不进目标页和任务列表）：入账或发完一条后设到最早一条没兑现的 `when`，到点只发 A、不跑整条主动推送；整点主动推送兜底（Core 重启错过时）。不提前发：`when` 之后 1 分钟内才算到点。
- （历史：M34 前）**一条消息一个主题**：compose 写的每条消息各自投递；没写进消息的 send 候选各自成一条。任务、简报、点子、审批这些后台结果也各发各的，代码不按来源合并（0.3.9.73 起删了 `MERGE_SOURCES` 与投递材料里的「合成一条消息说」）；同一版要发不止一条时也各自投递，不再合成一条（`steps/proactive_compose`：不同事情各发各的）。只有两种合在一条里：compose 自己把说的是同一件事的几个候选（如同一目标的落后和停滞）写进同一条；G 晨间汇总把这一版合成一条。急事照旧单发。
- （历史：M34 前）**Heartbeat 和定时任务的分工**：用户开口要跟的事（"帮我留意着"）都记成目标（用户 11-12 定，提示词不再教往 `HEARTBEAT.md` 加一行；巡检照旧读 `HEARTBEAT.md` 里已有的清单）；用户说"每天 9 点"，用 `cron.add` 建定时任务。用户自己建的定时任务结果照常发回建它的对话（兜底主聊天），不受本领域的上限、间隔、安静时段、类别、暂停约束；夜里不想收，写进那条任务自己的指令。
- **用户的反馈落在哪里**：话题、情境、时机、呈现这类偏好写 `PROACTIVE_PREFERENCES.md`；开关、暂停、每天几条、间隔、安静时段、整类关掉，写 policy（设置页、聊天里的 `proactive.settings` 工具、或手改覆盖文件）。一次"今天算了"不写任何地方。
- **主动回合不替他做**：主动消息那一轮（`origin=proactive`）里，会新建或改动他的文件 / 产物的动作不执行（`artifact.create_*` / `edit` / `revert` / `invoke`、会做出新文件的 `artifact.export`（to=pdf / zip）、`widget.html`、`file.write` / `file.edit`，写 `memory/` 下的除外；名单在 `policies/tools.toml outputs.proactive_ask_first`），和"旧承诺先问""不在他设备上动手"同一道闸（`agent._pre_block`，`outputs.proactive_confirm = false` 一起关），工具结果告诉模型先问他一句还要不要做。闸按这次调用实际出的东西判：经 `widget.result` 出网页卡、文件卡和直接调 `widget.html`、`artifact.create_file` 一样拦（`widget_tools.entries`）。这一轮也不给建定时任务、建目标 / 追踪项、改文件的工具（`cron.add`、`goal.create`、`tracking.create`、`file.write`、`file.edit`，`tools.PROACTIVE_WITHHELD`）；投递回合的提示里不拼「目标」「人设文件」两块。他自己开口的那一轮、子任务结果交回、定时任务不受影响。0.3.9.12：草稿是「等他回复要不要做不限时版」，提醒回合里直接把产物改了两版。主动消息统一发进主聊天（旁聊里问的事也在主聊天提），是既有设计。
- **不承诺没人兑现的跟进**：主聊天说"有消息告诉你""回头提醒你"之前，同一轮必须已经建了 `cron.add`、在 `HEARTBEAT.md` 加了一行、或记到了目标上（`user_goal.add_update` / `user_goal.create`）；做不到就直说。回合末的承诺检查（`policies/restraint.toml [promise]`）认这几种都算兑现：`tools` 里的工具成功，或 `pam.write` / `pam.edit` 成功写了 `files` 里的 `HEARTBEAT.md`。主动消息里不许诺"明天再提醒你"，再提醒由管线的 hold 负责。漏建的由每小时的承诺扫描兜底（见下「陪伴层」），只认对话里明说的承诺和带时间的事，不从旧对话猜任务。

## 主动判断与出口（0.3.9.8，主动性设计 2026-11-11 §3–§5）

（历史：M34 前）**小时步骤的同一投递与新发生事件（0.3.9.73）。** `proactive_sweep` 原把提议未回应、同话题没新事实、已经有人在跟都当成不再准备的理由，`proactive_compose` 又把先不用／已办完升级为永久不提、沉默判拒绝、安静时段或等打开判 hold，并允许后台结果合批。这些会在候选产生和选发两步压住已有价值的帮助。现在两步只把同一材料的重复快照、同一候选或同一次已投递消息当防重复处理，之后新发生的请求、进度、状态变化重新判断，没新信息本身不一票否决；`silence_forever` 要有明确以后不用管的依据。没有实质帮助、事实不成立、已过期或触及有效边界仍可不说，沉默也不能授权执行。安静只限站外通知，不为等打开 App 延迟站内消息；普通不同事情各自组织，晨间汇总另按专用任务。

（历史：M34 前）**共用系统说明的边界（0.3.9.73）。** `Workflow._attempt` 会把 `pipelines/proactive.md` 经 `pipeline_step` 拼进每次模型调用，不只有 `steps/proactive_judge.md`。说明分别写事件触发与每小时候选两条路：事件 judge 的 `same_as` 只决定改哪张卡或另发，不因办过、没有新东西或没回应再压卡；suggest 进主聊天、不同事情各发各的、空材料不出卡。每小时候选链的 research／compose 不是事件卡的前置步骤；共用说明不再把无新信息、未回应、普通批次合发当成主动消息通则。投递共同块 handoff／present 同样不因接受过、先不用、沉默而永久不提，不把普通多件事合为一条。小时链代码里的普通合发（同一版几件合一条、后台结果合一条）和连续忽略退避（连着 5 条没回 → 7 天只发答应过的和事前提醒）都已经去掉，只留晨间汇总和 👎 类目冷却；`_duplicate_of_told` 的三元组防重（handoff 与已发消息重合 ≥ `already_told_overlap`）保留，它只兜同一次消息原样再发一遍，不按话题拦新事。小时链剩下的、代码按「没回应 / 说过」硬压的旧逻辑（followup 在上一句提议没回时不追、事件链的「被忽略的类别越做越少」）还在，未按用户新决定处理。来源开关、暂停、明确边界和付款／外发确认照常有效，quiet 仍由本步按事实判断。

以 内部规格文档（未随仓库发布） 为准；下面「现状与重构（0.3.9.4）」记的是上一版，和这里冲突时以这里为准。

**一条管线。** 以前有两条：材料 / 背景 / 日程等走 `worth_it`（必须引用画像 claim，值得就一律做成文件），消息 / 订单走 `proactive_event`（先问一句）；整点主动推送还有一个「补位研究」总要找点什么。现在合成一条：

```
信号（消息 / 订单 / 日程 / 他的反应 / 材料 / 相册 / 外部信息 / 新背景）→ proactive_triggers 记触发（key 唯一、去抖）
   ▼  代码先挡：总开关 / 暂停 / 主动程度 0 / 这类关了或 👎 冷却
judge（steps/proactive_judge）：三问——他用得上吗、现在做比等他开口强在哪、他要花多少时间看
   ▼  exit ∈ done / one_step / suggest / notice / quiet；代码再按信号强弱硬改（不靠模型自评）
   ▼  说的是之前办过 / 提过的事（same_as）：那张卡还开着就改那张、挪到最新，了结了的另出一张（见「同一件事又来了」）
   ├─ done      做完直接给，不先问：proactive_work 后台做（消息 / 订单先只读去手机里核实）→ 文件，或只交一个查到结果就停的跟进
   ├─ one_step  备到只差一步：只读核实 → 一句提议，付款 / 下单 / 对外发送停在他点「确认」之后的前台回合
   ├─ suggest   只提一句：不动手；和别的卡一样进主聊天，目标页「主动发现」里也列着（11-13）
   ├─ notice    只给「新背景」：画像学到会改变以后做法的规律，说一次，主按钮是收下（ack），次要 = 撤回；按钮的字由模型写
   └─ quiet     不出声，`[quiet] 原因` 记日志
   ▼
proactive_exits：所有出口同一个条目，主聊天一张 proactive_card（三行：看到了 / 做了 / 一个按钮）
```

**克制（代码定）。**
- 不按来源分强弱改出口（P-27，11-12 起）：原来材料、外部信息算「弱信号」，模型判成 one_step 也被代码降成 suggest。现在这件事从哪看到的在「来路」里给模型，做到哪一步由它定。只凭「推测」背景的 done 仍只做低承诺的（整理、摘要，口吻「我注意到…」），看不到内容的材料（只有文件名）不做、交 quiet，后台查完拿不到内容也交「不值得做」不出卡（11-13：一张只有文件名和「登记了」的卡没有价值）；录音 / 视频没转出说的话也没有画面上的字（没声音的录屏、「没听出说话的内容」）、正文为空的新观察，代码在建触发那一步就拦下（`ProactiveTriggers._has_content` / `media_text.has_content`），不进判断、不调模型；新背景只许 notice 或 quiet（这条规定已写在判断的提示词里〔`KIND_RULES["background"]`〕，由模型自己守；代码里 `ProactiveTriggers._judge` 对新背景交出 notice / quiet 以外的出口只做兜底，一律改成不出声，不是靠它来定出口，也不算「按来源分强弱改出口」）。
- 只推一步：judge 和 make 的提示词禁止规划一串后续、联想、拔高、给他布置任务（「你应该…」）；反例取自同事对 Today AI「过度挖掘」的批评（一条信息联想出三件事、把立杆测影和端侧小模型说成「其实是同一个」）。make 不再交 `next_steps`，`proactive_work.auto_goal` 默认关。
- 同一件事再次被识别为值得出声时照常发：还开着的更新并挪到最新，已经了结的另发一张。见下面「同一件事又来了」。
- **「先不用」只收起这一张；「不再提醒」才是以后都不管（用户 11-13，只有这一个选项，管一整类）。** 卡上点「先不用」（`no`）或在主聊天回「这周不买」：这张卡收起，不记进「你说过不要的事」，同一件事再来消息照常判、照常发（在聊天里亲口回的，原话记一条记忆作为事实给判断看）。Familiar 自己发来的东西上另有一个选项「不再提醒」：判断那一步出的卡（`proactive.card.act` 的 `mute`）、不是卡的主动消息（目标推进的话、主动消息、它自己建的跟进和内置任务的结果：`chat.history` 的 `label.mute` + `proactive.mute`）、旧预览卡的 `never`，记的是同一种行（`proactive_dont` 的 `muted`，不到期，设置里能撤回）。哪一类：卡是判断出卡时写的一句 `sort`（没写用卡的主题），别的消息是标签的标题（没有用原文开头），另存当时那条的内容和来路。以后的事属不属于这一类由模型定，程序不比字面、不设天数：清单进判断那一步（`{{muted}}`，它用 `same_as` 点清单里的 id 程序才不出声），也进 `proactive_settings.block_text` 的一行（聊天、目标推进、定时任务、主动消息各轮的系统提示都带这段设置说明）。11-13 删掉了 `declined_overlap`（字面六成重合）/ `declined_days`（30 天）/ `irrelevant_silence_days`（标过不相关静 14 天）。程序直接发的通知卡（模型连不上、建了跟进）、他自己交办的定时任务和提醒上没有这个选项。
- 没有「被忽略的类先静一阵」（T-056 的 `ignored_weak_after` / `ignored_after` / `ignored_quiet_days` 11-13 删掉）：连着几张没理、说了先不用都不影响这一类以后照常判、照常发。`proactive.settings` 的 `quiet_kinds` 恒为空（留给旧端），`restore_kinds` 照收不做事。
- **你说过不要的事（T-205，`proactive_dont.py`，kv `proactive.dont`）**：点「不再提醒」（哪一类由模型认，不到期）、预览卡和主动卡上点 👎（这一类，`backoff.category_thumbs_down_cooldown_days` 14 天）、聊天里说的（`proactivity.settings` 的 `dont`：带来源 = 这一类；不带 = 只这一件；都不到期）都存在这一处。👎 和聊天里按类说的、旧版按大类关掉的（`never`）由程序直接不判；「不再提醒」和聊天里说的某一件事作为清单交给模型（`proactive_dont.muted()`）。旧版卡上点「先不用」记下的行、标过不相关的行读的时候丢掉：不再拦，也不转成「以后不用管」，每行有哪天说的、到哪天、他的原话。到期的自动消失；设置 › 主动消息「你说过不要的事」每行能撤回，撤回后 10 分钟内能撤销。以前分开存的 `proactive.event.declined` / `proactive.work_cooldowns` / `proactive.work_silence` / `proactive.work_off` / `proactive.cooldowns` 第一次读时搬进来、清掉旧键。**👎 只冷却那张卡对应的细类**（`signal_kind`：订单 `event:order` 和别人发来的消息 `event:message` 分开，相册 `media` 和新文件 `material` 分开）；主动卡里几件不同细类的事看不出是哪件没说到点上，不冷却。旧管线的设置页类别冷却（key 带 `cat:` 前缀）也在这张表里，到期后还留着 strict 标记（冷却后第一条要更硬的理由），发出第一条才清，这种行不再列出、不再挡。
- **从哪些地方主动（T-205，policy `[sources]`）**：六个来源开关 message 别人发来的消息 / order 订单 / file 新文件 / photo 相册 / calendar 日程 / outside 外部信息，对应触发细类 event:message / event:order / material / media / calendar / feed；关掉的来源 `_pre_quiet` 直接记 quiet、不调模型。设置页用它替代旧的十一个类别开关（旧类别的键还留在 policy 里给旧覆盖文件和旧端用，但真正还有出口的只剩 4 个：`goal`、`studying`、`coldstart`、`task`；前三个由投递准入 `restraint.hold / reserve` 的类别维判，映射表是 `proactive_settings.OUTLET_CATEGORY`）；他亲手关掉的旧类别（覆盖文件里写成 false）在「暂时静音的类」里列出、能恢复（`off_categories`），不留看不见又一直生效的开关；默认就关的不列；iPhone 读不到别人发来的消息，不显示那一行。
- 他没定的事不接：消息里他回「看情况」（standing=undecided）由模型自己交 quiet（提示词写明，代码不再按 standing 硬改）。
- 不要求先有画像 claim：对方的话、订单变化、日程本身就是理由；背景只做参考。

**软预算（用户 Q12，2026-11-22，`initiative/restraint.py`，取代下面 11-11~11-13 的「不限条数、安静时段只管通知」）。** 两条之间仍不设最小间隔（不回到 120 分钟），量改按**滚动 24 小时**的非紧急条数限：设置里「主动消息多少」少 / 正常 / 多三档（policy `[budget.tiers]` 3 / 6 / 12，`[budget] level` 默认 normal；`proactive.settings` 工具的 `budget` 参数，模型借聊天只能往少调，调多走 strict 校验）。超出的**不丢**：卡存着（`held_reason` = 预算已到），预算腾出来后 `flush` 把存着的合成一张发；目标 loop 的进展存在 kv `loop.held_tells`，同样放开后按对话合成一条。紧急放行且不占预算：`timely` 的卡、loop 的收尾 / 卡住 / 出错 / 到期（`PASS_STATES`）、priority 为 urgent/high 的消息。连着 `budget.silence_streak`（4）条发出去都没人理，自动降一档（下限「少」）。安静时段（`quiet_hours`）内站内非紧急的卡也先存着，时段结束合成一张发（`budget.hold_in_quiet=false` 可关）。所有主动触发点共用这一个准入：事件卡（`ProactiveExits._gate`）、主动投递回合（`proactive_deliver`）、目标 loop 进展（`Loops._deliver`）、接手目标的「等你定」（`last_step.release`）。
**（以下为 11-11~11-13 的历史做法，量的部分已被上面取代）** 不限每天条数（用户 11-11），两条之间也不设最小间隔（用户 11-12：「至少间隔两小时」这种写死的规则删掉，捕捉到的就发）。安静时段只管**往外的通知**（用户 11-12，SCHED-IDLE 规则 9）：这段时间消息、卡片照常进对话，他打开 App 就能看到，只是不往手机和系统推（`push.decide`，只放行 `quiet_classes`）；时段里没推的记在 kv `push.quiet_missed`，时段过了最多补一条通知（`push.catch_up`：只有一条就是它自己，几条合成一句；这期间他在 App 里说过话就不补）。巡检和后台的活在安静时段照常跑：目标进展消息照常进对话、接手项目的汇报照常起、手机读未读照常读（`im_patrol` 的 `read.skip_quiet_hours` 默认 false），只是这些消息不推通知（11-13 补齐）。只有总开关关着 / 暂停时条目才存着（`held_reason`），放开了再发（`housekeep` / 设置改了立即重看）。有时效的（判断交 `timely`，或他已约定且有日期）另起一张卡；差一步的在等他回话，也单独一张；同一天后来做完的 / 通知并进当天那张卡（正文每项一行），不另发通知。

**主动消息排在模型门第 3 档（用户 11-13）。** 「系统的或者说 app 主动发起的任务优先级都低，都低于用户的，在 3 以下」：强信号（别人发来的消息、订单、日程、他的反应）的判断、它引出的工作单（核实、制作、动手回合）、发给他的投递回合，以及这些回合派出去的子任务 / 手机 / 浏览器，整条按 `origins.PROACTIVE`（= scheduled，第 3 档）排：在他当面说的话（用户当面档）和交办的事（交办档）后面、不撤它们，在事件、目标、闲时的活前面，中途不掉档。答应过的提醒那一轮仍排交办档（提醒不是交办，排交办档是已定的例外）。弱信号判断（材料、外部信息、新背景）、每小时补位研究、记忆和画像整理、常驻目标照旧闲时档。只改先后，付款、对外发送、手机操作的确认一律不变。细节见 `docs/design/run-center.md` §2。

**要紧的建议也进主聊天（0.3.9.34，线上实测 S2）。** judge 交 `weight=urgent`（或 `timely`）的条目一律按有时效处理：suggest 也进主聊天单独一张卡（不只进「主动发现」），`priority=high`，`push.classify` 归「要紧」站外推一次。短信里的账户风险有代码兜底（`proactive_triggers.account_risk`）：只认短信源，一句里既说到卡 / 账户、又说被冻结 / 停用 / 限制（重）或交易异常 / 被拒 / 要核实（轻），且不带链接、不要密码 / 验证码、不让转「安全账户」（像钓鱼的不算），就定 urgent，模型给了 quiet / notice 也改成 suggest；卡片 `seen` 取同一会话里最重的那条，同档取最新。

**短信按发件人分会话（0.3.9.34，G30）。** Android 短信入库时带 `event`（会话 = 通讯录名，没有就号码；发出的 direction=out 不触发），触发 origin 是 `event:android.sms:<发件人>`；旧行没带会话的，`inbox.row_event` 从正文「短信来自 X：…」补。同一会话合并时按发生时间排（payload.ats），最新一句在最上面、标题跟着它。

**确认之后卡跟着走（T-055）。** 点「确认 / 就这么办」：按钮文字 + 要做的事作为他的话进主聊天（打字回「好」不由程序认：开着的卡摘要在本轮上下文里，模型判断是同意后调 `proactivity.card_accept`，和点按钮同一条路），这一轮带着这张卡（`ctx.turn["proactive"]`，派出去的手机 / 浏览器任务也带着）。对外动作照常过审批：点卡不免卡（M60 删了「内容和卡上一致就免卡」的字面比对 `sentinel.card_confirmed`，二次确认只由 M65 那条路决定），付款永远出付款卡。主聊天正忙就排在这一轮后面（`agent.queue_input`），不回 busy。卡上 `progress`：排队中 → 在做 → 办成了 / 没办成（被停下、出错、你没批准、等批准超时、手机 / 浏览器任务的结果）；回合最后在问他、手机或浏览器停在要他登录 / 接手时仍是「在做：等…」。没办成的再点一次就再做一次。他自己停下的（`chat.cancel`）在 `run_refs._turn` 里另记 `why=stopped` 和几点停的：给判断看的「最近办过 / 提过的」里这一行写成「他点了办，HH:MM 他自己中途停下了」（`Triggers._fate`，状态码 `stopped`；别的没办成写「他点了，没办成（原因）」），提示词里一句「中途停下不等于不要，又有人提出明确要求就照常办」。起因是线上 11-13：他点了办又停下，同一件事再来时这一行只有「他点了，没办成」，判断把它和旁边另一张删掉的卡说成一件、没出声。升级前停下的行没有 `why`，按当时卡上那一行（「被停下了」）认，不写几点。

**判着的那条会话又来一句（T-057）。** 判断用的是开始那一刻的内容，判完整条触发记成已判；判着的时候同一会话来的新一句以前并进这条，会被一起吞掉（「算了不用了」）。现在 `Triggers.judging` 里的触发不再并，另起一条（带前面几句当上下文），判完再判它。

**办成了写回记忆（0.3.9.34，G28）。** `task_done.py`：办没办成由模型判断（`steps/memory_done` 的 `done`，F-08），程序不再按「支付成功 / 只查 / 付款前停 / 还没 / 买好了」这类词认。手机任务和订单通知只按事实筛：手机任务结局是 done（停在收银台 / 确认页又没点付款的不问）、订单类通知，把看到的原文交给模型；它交 `done=true` 才记一条 `kind=action`、`origin=familiar_action` 的「已办成：…」，并从最近还有效的记忆（最新 60 条，不按词筛）和还开着的差一步 / 建议卡里挑出同一件事收掉（记忆 superseded、卡 expired）。模型不可用、或记忆里和 Familiar 手上都没有还开着的东西（没有可收的，不为它单问一次）时，只有程序自己确定办成了的（点了付款、批过对外动作的浏览器任务）记已办成、不收别的，其余不记。judge 的背景里固定带最近 `triggers.done_days`（7）天的已办成（`done_top_k` 条），不靠字面命中，也不再只靠 7 天指纹兜底；写回的条目不另起「新背景」触发。

**同一件事的后续改原来那张卡（T-212）。** 判断（`steps/proactive_judge`）的材料里带上还开着的卡（没处理的、确认了还在做的）和正在办的事（排着 / 在做的工作单、Familiar 自建的跟进、浏览器里在做的），模型说这条是其中哪一件的后续（`same_as`，见下「同一件事又来了」；旧提示词的 `exit=update` + `card_id` 代码仍认），代码改那张卡（`proactive_exits.update_card`：seen 换成最新那条，没处理的卡做法跟着换）并挪到对话最新的位置；指的是工作单 / 跟进就只记一笔。指的卡已经处理过或收掉了，当新的一件事出。出口层再兜一道：同一来源（同一短信号码 / 同一 App 通知）还开着的卡，看到了的字面重合 ≥ 0.6 也认作同一件事，主题名不同也改原卡。

**同一件事又来了（0.3.9.3；11-12 起不按天数窗口；11-13 起识别到就再发）。** 最早判断层只问「7 天里有没有同名 / 相似的工作单」，有就由代码一律不出声：对方明确说「再来一份」、订单状态变了也被压掉。用户 11-12：「七天不重复，这种规则都删掉……别去设这种写死的标准」。之后改成模型交 `same_as` + `news`（这次带来了什么），代码按一张「状态 × news」的表落成照常发起 / 改卡 / 问他要不要再办 / 不出声——线上还是出了他看不到的情况：他点了办又停下、同一句话再发一遍，被判成「只是又提起 / 没有新东西」不出声；点过「先不用」的事再来也不提。用户 11-13：「这里是你过度设计了，就是识别到了就重发，除非用户点不再提醒」。现在：**这次值不值得出声由判断定（三问和等级不变）；它说值得，程序就出**，不再因为「办过、问过、他点过先不用、他中途停下了、这次没有新东西」不出声，也不先问「要不要再办」。`news` 字段、那张对照表、问句卡（`ask`）都删了。模型只交这条信号**说的是之前哪一件**（`same_as`，写「还开着的」或「最近办过 / 提过的」里那一条的 id；最近在别处办成的事也带 id），程序只用它定发哪一张（`Triggers._repeat`）：

| 那件事现在 | 这次（判断说值得出声） |
|---|---|
| open 还开着（卡没处理、等放开、正在办、在跟） | 改那张卡、挪到最新，不另出一张 |
| gone 问过他、他没点，那张卡已经不在他的对话里 | 改好那张卡重新发到最新 |
| closed 已了结（办成了、没办成、他中途停下了、做完给过）/ declined 他点过「先不用」/ unseen 查过没提 | 另出一张到最新，来源行带一句「上次 …」 |
| 属于他点过「不再提醒」的那一类（判断对着清单认，`same_as` 点清单里的 id） | 不出声（在已经判为值得说的同一件事重发规则中；来源开关、暂停及其他有效边界照常生效） |

- 上一次的记录（`Triggers.priors`）：工作单连着它的出口卡、没经工作单直接出的卡（建议）、`task_done` 写回的已办成，新的在前、最多 `dedup.history_max`（12）条——条数只为控制输入篇幅，不是几天内的开关；不分会话；只列实际状态（什么时候、做到哪），不列以前「不提」的理由。失败 / 取消 / 撤销的不算办过；测试注入和重放做过的不算他的；用户反应只和反应类比。模型没点名、点的 id 对不上：就是新的一件事，照常发起——代码不再按同指纹 / 主题相似度替它认。点名的那件事有几条记录时（同指纹 / 主题相似度 ≥ `dedup.similarity` / 问句卡连着的那件）取还开着的那条。

- 另出一张：卡的来源行带一句「上次 11-11 16:20，办成了」（`brief.again`）。同一件事的单还排着 / 在做（同指纹）就并进那一单，同类同主题的卡还开着就改那张（`enqueue_work`、`ProactiveExits.post` 的同名合并照常生效）——一批消息里重复的几句不会连发几张；了结的不挡。`fresh` 只剩重放（`proactive.replay` 不看之前办过的）在用。
- **不变量（用户 11-13）：要告诉他的每一件事，都在他当前对话最新的位置有一条他看得见的消息；任何路径都不只静默地改一条旧消息。** 卡进对话只有一条路：一件事一条消息，发在最新的位置（`_post_card`）。三个时机用的都是它：新的一件事（`_surface`）；卡有更新（`bump`：撤掉原来那条、同一条 item 重新发）；先存着的放开（`flush`：主动消息关着 / 暂停时存的，各发各的）。11-13 删掉的三条路（用户：「各自发，有进度就发」）：「并进当天那张卡」（同一天后来的结果写进早先那条消息、不发新消息——11-12 线上一天 15 项并进一张上午的卡，他晚上清空对话后那张卡不在 `chat.history` 里，之后 7 项他一条没见到）、「先存着的几件合成一张」、「在原处悄悄改卡」。旧数据不迁移：没处理的条目挂在清空点之前的消息上、而且是清空之后才挂上去的（`_never_shown`），`flush` 时各发一条到最新；发过之后它们挂在新消息上，不再被选中，所以可重入、不记「补发过」。旧的多项卡照常显示，不再往里加。晨间汇总（旧管线 G，他设置里的开关）是另一回事，没动。
- 改那张卡并挪到最新（`ProactiveExits.update_card` → `bump`）：看到了换成最新的；问着他的卡（差一步 / 建议）连做法、按钮一起换，做完的结果卡只换「看到了」；内容和卡上一样也照挪（识别到就让他在最新位置看到）。还是同一张：库里还是这一条，原来那条消息撤掉（各端收到 `message.deleted`；那条里还有别的项就只去掉这一项），不在原处留东西；通知照这张卡的级别（要紧的站外推一次，其余照普通主动消息），这次是要紧的（urgent）就把这张卡升成要紧的。模型判成不值得说（quiet）时不出声，也不动那张卡（没有「悄悄改卡」）。主动消息关着 / 暂停时：还看得见的卡只改内容不挪（这是他自己关的）；安静时段里照挪，只是不响通知。没有卡可改的（还在准备、只有自建跟进、他点了正在办而卡被他删了）只记一笔；在跟的事这次是要紧的、或这次要问他一句（不是又一次状态变化）则当新的一件事出。那张卡是做完的结果、这次是要他点头的：另出一张。
- 卡在不在他的对话里按库现算，以 `chat.history` 不带 cleared 时返回的范围为准（`ProactiveExits.gone` → `chat_clear.shown`：那条消息或那张卡被删了 = deleted，在清空点之前、清空时没带过来 = cleared；不看 compacted 列；不另记状态，所以升级前删掉的也一样算）。不在了的卡不算还开着：不列在给判断看的「还开着的卡」里，在「最近办过 / 提过的」里写明「问过他，他没点，把那张卡从对话里删了」。同一件事又来、判断说值得出声，就把这张卡改好重新发到最新（上表 gone 一行）；主动消息关着 / 暂停时先存着，放开时由 `flush` 发。他说过不再提醒的照旧不提。
- 一批新到的话里不止一件事：判断在 `more` 里给其余每件事各交一份同样的字段（拆不拆、哪句归哪件由模型定，代码不按词拆）。代码给每件事单独记一条触发（key = 原 key + `+n`，正文把它自己的那一句排在最前），各自照上面走；`process` / `proactive.replay` 的结果里每件事各一项（重放在 `more` 里）。
- 弱信号（材料、外部信息）说的是办过 / 提过的事：同上，代码不因为是材料、外部信息就一律不出声。
- 判断说不出声时，理由是它自己写的那一句；程序不再拼「做过 / 提过同一件事…这次没有新的情况」这类理由。
- 新到的和之前的话分开：事件触发的正文里，前 `payload.count` 句是这次新到的，其余是通知自带的前文或判着时另起的那条带来的上文；给模型时分成「新到的」和「同一会话之前的话（已经看过，只用来理解新到的）」两段，合并时后到的一句只排进新到的那段。几句并成一个触发时，这件事的原话取判断引的那一句（和 `seen` 字面最接近的新到的一句）：卡上「看到了」写的是它。
- 重放（`proactive.replay`）：默认不看之前办过的；`dedup=true` 按上表走，`dry_run` 回 `outcome:"worth"`（`brief.again` / `ask:true` / `exit:"update"`）或 `quiet`。

**怎么说（0.3.9.3）。** 主动卡、主动发进聊天的话、从别的 AI 工具接过来的事，读起来是 Familiar 用第一人称对他说：先交代来路（在哪看到的、哪项功能看到的），再一两句结论和要他做什么；过程、数字、依据留在挂着的文档和详情里。做法是把事实当输入给模型，不靠模型自己拼：

- 来路（`Triggers.provenance` → `{feature, where, place, when}`）：`feature` 是哪项功能看到的，用设置里现成的名字，不另起名——「从哪些地方主动」那六个（`proactive_dont.SOURCE_LABELS`：别人发来的消息 / 订单 / 新文件 / 相册 / 日程 / 外部信息），你的反应、新了解到的你用「主动消息」页的类别名（`KIND_LABELS`），别的 AI 工具的会话用模块页的「读取其他 AI 助手的会话」，接过来的目标用系统预设目标的名字「跟上你在做的事」（`last_step.provenance`）；`where` 是 App · 会话、AI 工具名（· 项目目录名）或「设备 + 数据来源」（数据来源页的叫法），`place` 只到 App / 工具；`when` 是那条消息 / 那批材料自己的时间（`MM-DD HH:MM`）。查不到的那一项留空。
- 来路进每一步的输入（`proactive_exits.from_text`，几行「- 哪项功能看到的：… / - 在哪看到的：… / - 什么时候：…」，没有的那一行不出现，全没有写「（没有记录）」）：判断（`steps/proactive_judge` `{{source}}`）、提议（`steps/proactive_offer`）、做成文件（`steps/proactive_work_make`）、动手做（`steps/proactive_work_act`）经工作单 `brief.from` 带过去；接过来的目标每一圈（`loop_round_handoff`）；投递回合的材料里每件事一段「「标题」的来路」（哪项功能 = 设置页的类别名 `CATEGORY_LABELS`，依据 = 候选的 evidence）。提示词只说每个输入怎么用，输入里没有的那半句省略，不放例句。
- 卡上「来自」一行（`why`）由代码拼（`proactive_exits.from_line`）：`来自：<功能名> · <App / 工具> · <MM-DD HH:MM>`，不带会话名，缺哪项少哪项；照常再发起的一项前面仍带「上次 <时间>，<做到哪>。」。差一步的、做完的、建议、通知、问句、接过来的目标的「最后一步」卡和接手时的通知卡都是这一行；建议卡不再把判断的内部理由（`reason`）放上卡。老工作单没记来路的退回「来自：<触发标题>」。
- 给他看的一句和给后台的任务分开：判断交 `say`（给他看的结论和要他做什么）和 `plan`（给后台的任务，不上卡）；旧的提示词覆盖只交 `plan` 时两处都用它。做成文件那一步的 `summary` 就是卡上那一句（一句）；接过来的目标 `goal.loop_finish` 的 `result` 是卡上对他说的一两句，`did / where / last_step / effect` 四样留在目标页和时间线（`result` 还是带标签的四行时照旧显示四行）。
- 长度上限在 policy `[card]`（`seen_max_chars` 60、`say_max_chars` 80、`message_max_sentences` 3；`[card.en]` 按字符数），提示词按它要求；模型写超了，代码在句子、分句、词的边界上收短（`user_text.fit`），不硬截。没有加「超了交回重写」的一轮：判断一步一次交十几个字段，为一行字再问一遍不划算。
- 提议不写没发生的事：「已经告诉过你 / 提醒过你」只在核实结果里有那条发出的消息时才能写；`no_change` 只在核实结果显示这件事本身已经办完时交，「他多半知道」「以前聊过」不算。
- 别人刚发来、他还没回的消息（`standing=open`，不含巡检补看的）引出的差一步卡按有时效的出（单独一张、通知按要紧的推）。他已经答应但没日期的、订单这类状态变化是普通一档；两条之间没有最小间隔，普通的也当场出。

**办成了收齐（T-210）。** `task_done` 的候选除了记忆和还开着的卡，加上排着 / 在做的工作单、Familiar 自建的跟进（`created_by=assistant`）和自建目标（`proactive.self_goals`）；挑中的：卡写「已经办好了」（`run_state=closed`，没处理的卡改 expired，聊天里的卡刷新、按钮不能再点）、工作单取消（之后做完也不改回、不出卡）、跟进结束（`condition_met`，在跑的这次跑完再结）、目标完成（不播庆祝）；收一张卡连带它的工作单 / 跟进 / 目标。他自己建的任务和目标不动。除手机任务和订单通知外，浏览器 / 云电脑任务做完且中间批准过对外动作、他在主聊天里说「买好了 / 订好了 / 已经交了」（短句、不是问句、不带否定，且 Familiar 正为什么事开着）也拿去问同一步；这一处的词表 F-08 没动（只管要不要问，办没办成由模型的 `done` 定）——整句都交给模型要每条聊天消息多问一次。

**他在旁聊里自己办卡上的事（场景 §7.6 断点 3）。** 他没点卡、开了个旁聊说同一件事：旁聊开头 3 句里，他的话和一张还没处理的差一步 / 建议卡（最近 8 张）字面重合得多（共有 ≥6 个三字片段且占较短一方一半以上、只有这一张这么像）就直接挂上；有一点重合的交给模型挑（`steps/side_card`，后台、等这一轮说完再问，拿不准不挂）。挂上：卡记 `side_session_id`、算他接了（不再能点，也不算没理），卡上写「在做：在旁聊里办」，仍算还开着的卡（判断材料里看得到、同一件事的后续照样改这张）。这条旁聊（含它派出去的子会话）里办成了——他说办好了、手机任务办成、浏览器任务批过对外动作做完——按 T-210 收齐，挂着的这张一定收（不靠模型挑），卡写「已经办好了」。旁聊归档或删掉时事还没办成：卡回到没处理、还能点。三端收成一行的卡上都有「去旁聊看看」。主聊天里紧跟着卡回「好」不走这条：由主模型判断后调 `proactivity.card_accept` / `card_decline`（和点按钮同一个 accept / decline，只认用户本人这一轮的消息）。

**没有定时播报。** Familiar 自己建的定时任务只能是「到点去看一件事有没有变化、有变化才说」：`tasks.track` 在 prompt 前面加 `CHECK_ONLY`（没变化就 `nothing_to_do`），不按标题里的词拒（该不该建由建它的那一步判断）。启动时一次性把以前自建的播报任务（没有结束条件或跟踪对象）停用（`tasks.disable_broadcasts`，kv `tasks.broadcast_migrated`）；他自己交办的一条不动。

**自建跟进 / 目标（§5）。** 只给有明确日期或结束条件、他已经答应（或下了单）的事建；自建的跟进任务和自建目标合计最多 5 件（policy `goals.tasks.background_active_max`，用户决定 D-PRO-09；到上限新建被拒、已有的照常更新），现在跟着哪些作为输入给建它的那一步（`tasks.following`），由模型取舍；自建目标的个数上限在 `proactive_exits.self_goal`；每个都有结束条件（任务 `done_when`，估得出截止日期才写 `until`，不再默认 14 天到期；目标 = 那一天过去）；跟进不按「几天没变化」收：每次运行把什么时候开始跟的、看过几次、最近几次各看到了什么给 worker，由它决定继续、放慢还是停掉（`cron.update enabled=false`）并说一句；建了就说一句、带「撤销」。判断交 `standing=agreed` + `until` + `goal` 时建目标（T3：「行」→「11 月 21 日杭州之行」）。

**画像与模型的通知。** 新背景只有改变做法时说一次（notice：主按钮（模型写字，动作 ack）只收下，次要按钮（模型写字）撤回那几条 claim，再加「不再提醒」）。背景只算关于他这个人的；别的 AI 工具会话里读来的（`agent_runtime:*`）和他开发 / 维护的软件的工作细节（实现、启动、构建、部署、模型下载）不算，不触发、判断也交不出声。模型管理只在出问题、要他决定时说：一个模型都用不了、正在用的共享算力失效 / 到额度、正在用的自己的 API 自检没过；同一个问题只说一次，好了清掉记录，按钮直接去「设置 › 模型」（读 `model_sources.view(refresh=False)`，不额外探测）。

**手机任务留下的画面不算新材料（0.3.9.77 真机）。** 手机任务进行中、结束后 `phone.media_grace_s`（`policies/runs.toml`，120 秒）内，这台手机（两边都有设备 id 时要同一台）上新出现的截图 / 录屏，是 Familiar 自己办事时留下的：`Triggers._collect_observations`、`material_from_read` 不把它当新文件 / 新材料触发，`ingest/images.read` 读图前就跳过（不调视觉模型、不出条目，记 `image_skip=phone_task`）。判据只看手机任务的时间窗口（`phone_tasks.made_during_run`，读 `phone_runs`），不看来源名，所以不依赖这些画面是怎么传上来的。真机上他自己在这段时间里手动截的图也会被一并略过，换来的是手机替他办事时不会冒出无关的卡。

**「我记下了你买高铁票的做法」这类卡符合设计，不是漏判。** V2 办完后写回记忆会新增「他买高铁票的做法」这样的背景条目；它改变以后的做法（下次买票直接这样办），按上一段「新背景只有改变做法时说一次」走 `background` 触发 → judge → notice：只告诉一声、主按钮是收下（动作 ack）、不带「去办」。要的是这条做法被记住；演示录屏里嫌多出一张卡，关 `triggers.kinds.background` 即可，不改默认。

**点了卡之后主模型顺带建目标 / 提醒 / 云浏览器任务（0.3.9.78 真机 V2）：目标和提醒符合设计，云浏览器那一件由卡上的话定，不再加限制。** 点卡时主聊天收到的是「按钮文字：要做的事」（`proactive_exits._run_do`），之后是一个普通的主聊天回合，建什么由 `blocks/user_chat/goals.md` 定：他答应了某天去某地、或同意让你查票 / 订住处且日期已经有了，就在这一轮建行程目标（带日期地点）、去程 / 回程 / 住宿子目标，再 `cron.add` 一个出发前一天的提醒（2026-11-12 用户定，`docs/design/tools.md`「聊天里怎么用跟着工具给」，`test_modules.py` 里有断言）。V2 的卡写的是「补齐车次和住宿」、按钮「查车次住宿」，点它等于同意查票和订住处，所以建杭州行目标、11-19 提醒、开携程云浏览器查住宿，都在这次点击的范围里，不是越界。演示视频里嫌这几个动作多：改卡的范围不稳（卡文是模型写的，同一件事这次写「去查车次」、下次写「查车次住宿」），改成「点卡不建目标」又会违背上面那条用户定的规则，所以没改代码；要只拍查车次，录制前把卡的 `do` 限在车次（或手工清掉多出来的目标 / 提醒 / 云浏览器窗口）。是否要让卡点出的回合不自动建行程目标，是产品决定，已列给用户。

**删掉的。** `steps/proactive_worth_it.md`、`steps/proactive_event.md`（合成 `steps/proactive_judge.md`）；`proactive_offers.py`（option 卡提议与 `proactive.offers.list`）；`proactive_cards.py` 整个（旧结果卡、表 `proactive_work_cards`、`proactive.work.cards` / `.act`，M61）；`blocks/runtime/message_inbound.md` 与 `Triggers._collect_messages` / `_message_turn`（事件入口在时就不走的旧消息回合）；补位研究默认关（`sweep.enabled=false`）。

**参考。** 参考项目（`<WORKDIR>`）：`[quiet]` 静默标记、SURFACING low / default / high「有真进展才说，没变化就以 [quiet] 开头」——用在跟进任务的 `CHECK_ONLY` 和 judge 的 quiet；用户要的提醒永不 quiet。Grok Bot（`<WORKDIR>`）：一个主动消息总开关，不影响用户自己建的定时任务——对应节流只管 Familiar 自己的通知、他交办的定时任务照常发。【只借结构，文字自写】

接口：`proto/CONTRACT.md`「主动出口卡」（`proactive_card`、`proactive.card.act`、`proactive.discover.list`、`proactive.card.updated`）。代码：`proactive_triggers.py`（judge）、`proactive_exits.py`（出口、卡、反馈、自建目标、例行事）、`proactive_work.py`（后台做）、`tasks.py`（`track` / `close_idle` / `disable_broadcasts`）。

## 现状与重构（0.3.9.4）

> 历史：M34 前。本节记 0.3.9.4 那版旧链路的重构，里面的 `proactive.py`、`proactive_offers.py` 已删；现行链路见上面「主动判断与出口」。

T2「LL 问要不要买水 → Familiar 主动提出帮他下单」在第一步就断了（0.3.9.3 A8），同时手机通知入库叠字、系统空通知刷屏（A9），设置页写的安静时段和 Core 实际压消息用的不是同一个（A5）。三个问题根在同一处：**事件没有统一入口，主动链路只认「材料」和「背景」**。

### 重构前的链路

```
手机 device.data.publish ─► android.render（通知拼成「通知 Shell · LL · LL：LL：…」）─► put_observations（只按整串哈希去重）
                                                                                        │
                          ingest.updated ─► proactive_triggers 扫 material_kinds（file/session/mail/…，不含 notification）
                                                   │                                            ↑ 通知在这里就被丢掉（A8）
                                                   ▼
                                  worth_it（必须引用 claim，画像里没有相关背景直接 quiet）
                                                   ▼
                                  proactive_work（一律做成文件）─► proactive_exits（做完的 / 差一步的 / 建议）
节制：work_notify_gate ─► quiet_window() 读进程全局 _learned；只有先跑过 settings()/learn_quiet() 的进程才拿到学到的时段（A5）
反馈：只有「不相关」，没有「这周不买」这种一句话的拒绝
```

### 重构后的链路

```
来源（手机通知 / 短信 / 相册 / 订单 / Mac / 应用内）
   │  Android NotificationsWatcher.reportable 先丢系统界面、常驻、进度类、空正文
   ▼
put_observations（唯一写入点）── inbox.normalize：分类 cls ∈ message/notice/order/media/calendar/file/other，
   │                              通知去叠字（「LL · LL」→「LL」、正文去掉重复的「名字：」前缀），
   │                              adb 发的测试通知（com.android.shell，应用名 Shell）事件照进、App 名留空；触发标题「App · 会话：话」，单聊不重复写发言人，
   │                              语义去重键 = cls + 包名 + 会话 + 发言人 + 正文 + 10 分钟桶
   ▼  落库 observations(event_class, event) 后
event.in（总线事件 + inbox.on 订阅；inbox.replay(obs_id) 重放、inbox.inject 注入）
   ▼
EventTriggers.on_event：cls ∈ event_classes、不是自己发出的、新鲜（重放不看）→ kind=event 触发；
   │                     同一会话还没判的并进去（多条消息一起判），去抖 event_debounce_seconds
   ▼
judge：他点过「不再提醒」的清单是它的输入，这次的事属不属于其中一类由它定
   │   → steps/proactive_event（不要求 claim；背景只做参考）→ 值得 = 一句提议 + 好 / 不用 + do（做到哪一步停）
   ▼
enqueue_work（deliverable=提议）→ proactive_work 提议模式：只读核实（steps/proactive_offer_research，后台 worker 回合，工具 = researcher 只读白名单
   │                                  + phone.use；上次在哪买、什么规格，在他手机 App 里的只读去看）→ steps/proactive_offer 定稿（no_change = 不提）
   ▼  proactive.offer.ready
ProactiveOffers.deliver ─► notify_gate（总开关 / 暂停 / 这类关着；当时还有安静时段 / 每日条数 / 间隔，后来都删了）
   │       挡住 → held + release_at，整点 / 「立即运行」flush 补发（用同一个可注入时钟）
   ▼
主聊天一条助理消息 + option 卡 [好，帮我下单 | 这周不买]
   ▼
反馈：点卡（chat.option.select，选项文字作为他说的话进主聊天 → 要下单就照常走审批，D1）或直接回一句
   ├─ 好 → accepted，proactive.offer.acted（后续动作订阅：后台跟单任务等）
   └─ 先不用 → declined：只收起这一张，同一件事再来消息照常判；不再提醒 → declined + 记进清单（muted）
```

### 每一层改了什么

| 层 | 重构前 | 现在 | 代码 |
|---|---|---|---|
| 入口 | 各源各自 render，通知只按整串哈希去重 | 所有源经 `put_observations` → `inbox.normalize`；`event.in` 一条总线；重放 / 注入同一入口 | `inbox.py`、`ingest/__init__.py`、`ingest/android.py` |
| 噪声 | 系统界面的空通知 1 分钟进 6 条 | 端上 `reportable` 先丢，Core 按同一套包名 / 类别 / 常驻 / 空正文再兜底 | `NotificationsWatcher.kt`、`inbox.IGNORE_PACKAGES` |
| 触发 | 通知不算材料；判断要求 claim | `kind=event`，按会话合并；不要求 claim；回填的旧通知不触发 | `proactive_events.py`、`proactive_triggers.py` |
| 执行 | 一律产出文件 | 提议模式：只读核实 + 一句提议，停在提议 | `proactive_work.py` |
| 投递 | 结果卡（打开 / 不相关 / 别再做） | 主聊天提议 + 选项卡；被节制挡住的 held 到点补发 | `proactive_exits.py`、`proactive_deliver.py` |
| 节制 | 学到的安静时段依赖调用顺序 | `proactive_settings.bind(app)`：`learned_window()` 惰性算、kv 缓存，拦截和设置页读同一个值；测试注入 `proactive_settings.now_local` | `proactive_settings.py` |
| 反馈 | 没有一句话的拒绝 | 「这周不买」→ 同一件事不再提、记 boundary；别的事照常 | `proactive_exits.py` 的 `decline` |
| 验证 | 只能等真事件 | `proactive.triggers.run_now{wait}`「立即运行」、`inbox.replay`（测试样例原则 5） | RPC 见 CONTRACT「事件提议」 |

临时 Core 实测（备用服务器，Qwen3.5-397B，relay 上 claude-opus-5.5 当时没有上游）补的三处：工作单**做失败**（上游断了）不再算「已经办过」——指纹去重排除 failed，给判断步看的历史只列这个会话的工作单 / 提议**实际状态**（「没做成（不算办过）」「已经问过他，还没回」「他说不用」），不列以前判「不提」的理由（模型会照抄自己上一次的误判）；被安静时段挡下的提议每次 flush 都重过节制，他在设置里关掉或改了安静时段就立刻发（`proactive.settings.updated` 也触发一次），不死等原来算的 `release_at`。

边界：提议这一步只读，不下单、不付款、不对外发送；他点「好」之后，下单在前台回合里照常走审批。和相邻改动的接口：事件重放钩子接 `inbox.replay` / `event.in`；相册新增等新来源只要经 `put_observations` 就进同一总线（`cls=media`，进不进触发由 `triggers.event_classes` 定）；后台自建跟单任务订阅 `proactive.offer.acted`（`action=accepted`，带 `do` 和会话）。

### 参考
- **Home Assistant automations**（[触发 / 条件 / 动作](https://www.home-assistant.io/docs/automation/basics/)、[运行模式](https://www.home-assistant.io/docs/automation/modes)）：触发只决定「开始判」，条件在触发那一刻判一次；同一会话的新消息并进还没判的触发，相当于 queued 去抖，不是 parallel 每条各判一次。【只借结构】
- **Huginn / n8n**（[Huginn 事件传播](https://deepwiki.com/huginn/huginn/3.2-event-driven-architecture)、[DeDuplicationAgent](https://github.com/huginn/huginn/issues/1740)、[n8n 去重](https://github.com/n8n-io/n8n/blob/master/packages/cli/src/deduplication/deduplication-helper.ts)）：事件落库后再传播、新接上的接收方不回填历史（对应回填的旧通知不触发）；去重键用来源 + 稳定 id，重放安全（对应语义去重键与 `ev:<obs_id>:replay:<ms>`）。【只借结构】
- **Apple Intelligence 通知摘要 / 优先通知**（[Apple 支持](https://support.apple.com/guide/iphone/summarize-notifications-reduce-interruptions-iph1fbe7d2b9/ios)）：按内容判断哪条要立刻看（「外卖快到了」「接孩子提前」），推销类压下去；对应 `event_classes` 默认只开 message / order，系统与推销通知不进触发。【闭源，只借产品取舍】
- **Google Pixel Magic Cue**（[帮助页](https://support.google.com/pixelphone/answer/16508057?hl=en)）：别人在聊天里问到某事时，拿本机已有的信息给一个建议或动作，并要求「涉及付款等敏感操作前先自己核对」；对应「提议 + 好 / 不用」、核实上次买过的店、付款前停。【闭源，只借产品取舍】
- **Limitless / Rewind**（[Pendant 用例](https://help.limitless.ai/en/articles/9180225-pendant-use-cases)）：从对话里自动生成待办（「家人要你带的东西」）；对应从别人的消息里认出「他要办的事」，但我们不自动建待办，只提一次、他说不要就记住。【闭源，只借产品取舍】
- **Letta sleep-time agents**（[博客](https://www.letta.com/blog/sleep-time-compute/)）：重活交后台 agent、主 agent 保持响应；对应提议的核实在后台工作单里做、主聊天忙时让路，前台只收一张卡。【只借结构】

## 组成单元
| id | kind | 文件 | 作用 |
|---|---|---|---|
| proactive.main_chat | prompt_block | prompts/blocks/user_chat/proactivity.md | 主聊天里的主动性规则；`{{proactive_settings}}` 注入当前设置一行 |
| proactive.follow_through | prompt_block | prompts/blocks/user_chat/follow_through.md | 做完一件事，值得就顺手多做一步；他要的这件事以内、不对外产生影响的顺手做，超出或对外的只提一句（与 safety.taking_ownership 一致） |
| proactive.delivery_intro | prompt_block | prompts/blocks/proactive_delivery/intro.md | 投递回合开头：这一轮是什么 |
| proactive.delivery_rules | prompt_block | prompts/blocks/proactive_delivery/handoff.md | 投递回合「要不要发」 |
| proactive.delivery_present | prompt_block | prompts/blocks/proactive_delivery/present.md | 投递回合「怎么说」 |
| proactive.pipeline | pipeline_prompt | prompts/pipelines/proactive.md | 管线系统图，注入每一步 |
| proactive.judge | pipeline_prompt | prompts/steps/proactive_judge.md | 主动判断（0.3.9.8）：一个信号一步，三问 → done / one_step / suggest / notice / quiet；只推一步、不联想不拔高不布置任务；另交 `standing`、`when`、`until`、`timely`、`goal` |
| proactive.offer_research | pipeline_prompt | prompts/steps/proactive_offer_research.md | 事件提议开口前的只读核实：App 里的事实用 phone.use 只读去看，记忆里的 memory.search，公开信息才 web_search；读不到写「未确认」；只交带来源的事实清单 |
| proactive.offer | pipeline_prompt | prompts/steps/proactive_offer.md | 事件提议定稿：用核实到的事实写一句提议；不值得提交 no_change。核实有上限（`policies/proactive_work.toml` `offer_research_max_steps` 8 步、`offer_research_timeout_s` 300 秒），到了就带着已拿到的写提议，并明说哪几项没核实到 |
| proactive.heartbeat_check | pipeline_prompt | prompts/steps/heartbeat_check.md | 巡检：只做清单上的事、只报变化 |
| proactive.heartbeat | persona_file | HEARTBEAT.md | 巡检清单模板 |
| proactive.preferences | persona_file | PROACTIVE_PREFERENCES.md | 偏好模板：话题 / 情境 / 时机 / 呈现四节 |
| proactive.policy | policy | prompts/policies/proactive.toml | 可调参数，见下 |
| proactive.design | doc | docs/design/proactive.md | 本文 |

拼装顺序（`prompts/__init__.py` 的 LAYOUTS）：主聊天里 `user_chat/proactivity` 后面紧跟 `user_chat/follow_through`；投递回合以 `proactive_delivery/intro` 开头，`proactive_delivery/handoff`（发不发）之后是 `proactive_delivery/present`（怎么说）。旁聊没有主动性块，也没有 `proactive.settings` 工具。

proactive_log 的 outcome：`delivered`、`nothing_to_do`、`held`（带 revisit_at，到点重新评估）、`dropped`（同一个键——同一条记录产出的同一个候选——只评一次，不按天数窗口放出来再评；同一件事换了个键、说法相近的不由代码压掉，交给 compose 看着最近发过的判断；规格最初的 `pipeline.dedup_minutes` 20 小时已由 companion §4.3 改掉）、`silenced`（永不再评）、`expired`、`preempted`（用户开口让路，hold 一小时到下一版再评）、`failed`（和 research 没备好的 `dropped` 一样算临时没成：`dedup.retry_minutes`（60）后重试，连着 `dedup.retry_max`（2）次都没成就不再试）；整次运行的 outcome 另有 `yielded`（用户的回合在跑：这次的模型调用不做、在途的撤掉，`busy_retry_minutes` 后再起一次；判触发 worth_it 时让路则那条触发留着不算失败，见 `docs/design/loop.md`「一个闸」）、`disabled`、`snoozed`、`no_new_signal`（补位研究跑过但没交东西、或交的都被去重 / 门控挡掉，也记这个；workflow 步骤里有 `sweep`、`sweep_candidates`、`sweep_skipped`）。`no_new_signal` 的 summary 写明为什么：`没有新的候选：producers 没有可发的（另有 N 条被挡：原因）；` 后接补位研究的去向，三选一——`补位研究没跑：<原因>`（上次补位研究之后没有新的事实 / 触发方式不跑 / 三类都关着 / sweep.enabled=false / force）、`补位研究跑了，没找到可备的帮助（模型的理由）`、`补位研究提了 n 条，留下 0 条（没备好或类别关着 / 去重 / 类目门控 各几条）`；模型步骤失败是 `补位研究失败：<错误>`。投递回合正常结束却没写出正文按 `nothing_to_do` 记（原因"没有写出正文"），空的助理消息不入库；为了不让 compose 决定要发的事这样无声落空：模型把调用写进正文、点了这轮没下发的已注册工具时照样转成调用，由 exec_tool 回"不可用"让它换办法（主服务器 10-31 08:20 两条提醒就是第一步只写了 `device__list` 伪调用、被剥空），投递回合也能用只读的 `device.list` 核实"设备上线了再告诉他"；某一步既没正文也没工具调用时补一步 `turn_directives/empty_delivery.md`，要它写出消息或调 `pam.nothing_to_do` 写原因（每轮一次，开关同 `reply.empty_retry`）。主动消息带卡也要有一两句正文：某步去掉卡片 token 后没字（只写了 token，或建了卡没写字）补一步 `turn_directives/card_no_text.md`（和 empty_delivery 共用每轮一次），只影响主动投递回合，主聊天只发卡照旧。发给端之前还有一道代码兜底 `proactive.vet_delivery`：这一轮最近一次 `device.list` 里设备全都离线、正文却说"上线了 / 连上了 / back online"（同一小句里前面有"还没 / 等 / once"这类否定或条件的不算），或补步后仍只有卡没字，就不发，记 `held`（一小时后下一版重新核实）；不是通用事实核查。最后没发话的隐藏回合，它的工具往来不进 `chat.history`；`failed` 只用于回合出错或被取消以外的异常，原因写成"投递回合<状态>：<错误>"。巡检运行的 outcome：`disabled`、`snoozed`、`checklist_empty`、`category_off`、`quiet_hours`、`quiet`、`surfaced`。

代码：`core/src/pam/initiative/proactive_triggers.py`（事件触发、worth_it、工作单与 RPC `proactive.work.*`，`app.proactive` 就是它）、`proactive_work.py`（工作单执行）、`proactive_deliver.py`、`proactive_exits.py`（出口卡）、`proactive_ledger.py`（记账、冷却、反馈、巡检清单与定时巡检入口）、`proactive_settings.py`（读写设置、时段判断、摘要、RPC、工具、写保护）。

> **M34 已下线旧管线**：`proactive.py`（每小时的承诺扫描、producers、补位研究、classify、compose、投递回合、`Heartbeat` 巡检）整个删除，表 `proactive_items`、`proactive_work_runs` 随之删除，下面凡写到这些的段落是历史设计，以代码为准。

proactive_log 另有工作单的两种 outcome（`category=W`、`item_key=trg:<key>`）：`quiet`（reason 以 `[quiet] ` 开头写不做的原因）、`enqueued`；预览卡发出记 `msg:work:<id>` 的 `delivered`。

主动产出（C1'-2/3，域 `proactive_work`，参数 `policies/proactive_work.toml`）：`proactive_work.py` 按工作单做出一份产物；`proactive_deliver.py` 决定一次交付还是转成目标接着做（规则见 `内部规格/specs/personal-ai-muse/design.md` §6.16：没有后续步 / 背景是推测的 / 在跑的计划已满 → 一次交付；否则转目标、拆子目标、按步排工作单、每步写进目标的讨论线程）；结果经 `proactive_exits.py` 出主聊天卡。端上没有「继续做 / 转成任务」按钮。

## 参数（policies/proactive.toml）
设置页和聊天里的工具写 `<data_dir>/design/policies/proactive.toml`（主服务器 上 `~/.pam/design/policies/proactive.toml`），只写改过的键，按键深合并到包内默认值；写之前把旧文件复制成 `proactive.toml.bak`（只留一份），写临时文件再 rename，手调的其他键保留，注释不保留。

| 键 | 默认值 | 含义 | 改大 / 改小会怎样 |
|---|---|---|---|
| `enabled` | true | 总开关 | false：主动推送和巡检都在收候选之前结束，记 `disabled`，不调模型；用户自建定时任务照常 |
| `snooze_until` | "" | 暂停到这个时间（ISO，带时区） | 将来的时间：同总开关关闭，记 `snoozed`；到点自动恢复，不用谁去清 |
| `card.seen_max_chars` / `card.say_max_chars` | 60 / 80 | 卡上「看到了」一行、对他说的那一句各多长（口径同 `user_text.measure`；英文实例用 `[card.en]`，160 / 220 字符） | 调大：卡上的话变长；调小：模型写超了的在句子边界收短 |
| `card.message_max_sentences` | 3 | 主动发进聊天的一条话最多几句（`blocks/proactive_delivery/present`） | 晨间汇总按 `morning.max_lines` |
| `urgent_sources` | ["heartbeat", "connector"] | 自己核实过的来源 | 这些来源判成 urgent 直接发、绕过核实和成文；别的来源判成 urgent 照常先核实、成文，发的时候按要紧的发，代码不压成 high（补-4）；connector 是预留 |
| `morning.enabled` | true | 晨间汇总开关；设置页与聊天工具通过 `proactive.settings.update {morning:{enabled}}` / settings 动作修改 | false：不再将晨间待发消息合成一条，原有候选仍按主动消息规则投递；`max_lines` 保留手调值，不通过设置接口修改 |
| `budget.level` | "normal" | 主动消息多少：few / normal / many（设置页「主动消息多少」；用户 Q12） | 切档即生效；模型借聊天只能往少调 |
| `budget.tiers.few / normal / many` | 3 / 6 / 12 | 滚动窗口内非紧急的最多条数 | 调大：存着的少；调小：存着的多（不丢，放开后合成一条发） |
| `budget.window_hours` | 24 | 滚动窗口长度 | — |
| `budget.silence_streak` | 4 | 连着几条发出去没人理就降一档（下限「少」） | 0：不按沉默降档 |
| `budget.hold_in_quiet` | true | 安静时段内站内非紧急的卡先存着 | false：站内卡夜里照发（通知仍不推） |
| `quiet_hours.enabled` | true | 安静时段开关 | false 或起止相等：没有安静时段 |
| `quiet_hours.start` / `end` | "23:00" / "08:00" | 起点含、终点不含，可跨午夜；学不出作息时用 | 格式写错按没有安静时段处理并记一次警告（宁可多发也不永远静音） |
| `quiet_hours.learn` | true | 从最近 `learn_days`（14）天用户消息时间学睡觉时段 | 用户在设置里改起止时代码写成 false；消息少于 `learn_min_messages`（30）或最长无消息段短于 `learn_min_hours`（5）不学；最多 12 小时 |
| `categories.goal / task / memory / followup / heartbeat / studying / share` | true | 允许的类别 | 关掉：这一类**出口**在投递准入（`restraint.hold / reserve` 的 `gate`）那一步就不发、也不占预算，不攒着等以后倒出来。真正有出口的只有 `goal`（目标进展 / 目标旁聊）与 `studying`（目标简报）；`task` 按设计不受主动设置约束（用户自己交办的定时任务），`memory / followup / heartbeat / share` 已经没有生产者，只剩兼容旧覆盖文件的键。`coldstart` 见下一行。答应过的提醒不归任何类别 |
| `categories.coldstart` | true | 每日两问 | 关掉：画像空时也不再问；`coldstart.*` 其他键见 policies/proactive.toml `[coldstart]` |
| `categories.feed / idea / approval` | false | 动态截止、新点子、等你确认的事 | 默认关：参考产品 动态新帖静默出现、点子推荐不走这个通道、后台等审批按失败处理（审批本身已有通知） |
| `heartbeat.max_tool_rounds` | 6 | 巡检一次最多几轮工具调用 | 调小：省调用，"他在意的事"可能来不及搜 |
| `heartbeat.max_searches` | 2 | 巡检一次最多联网几次（`web_search` + `web_fetch.open` 合计） | 0 = 巡检不联网；调大：在意的事多时能多查几个 |
| `triggers.enabled` | true | 事件触发总开关（C1'） | false：不记触发、不跑 worth_it、不入队工作单 |
| `triggers.kinds.<material/background/calendar/reaction/feed>` | true | 五类触发各自的开关 | 关掉：这一类事实不再记成触发 |
| `triggers.debounce_seconds` | 120 | 事件到达后等多久一起判 | -1：只靠整点补扫 |
| `triggers.max_attempts` / `claims_top_k` | 3 / 8 | 模型失败几次记 quiet / 给判断几条候选背景。旧 `max_per_pass` 不再使用，每判完一条重新选优先项 | — |
| `triggers.material_kinds` | file、session、mail、document、bookmark、photo、image、audio、video | 哪些观察 kind 算新材料（整串、前缀段或点分的一段命中都算）；image 是读过的截图和图片（正文是图上的字），audio / video 是录音、视频转成的文字（docs/design/media-text.md） | — |
| `triggers.material_skip_suffixes` | removed、retracted、dir_meta | kind 末段是这些的不算新材料 | — |
| `triggers.material_fresh_minutes` | 60 | 入库时间 − 观察发生时间在这之内才算新材料 | 调大：回填的近期数据也会触发 |
| `triggers.calendar_hours` | 24 | 日程临近的窗口 | —（`feed_min_hits` 11-12 删了，P-10：动态里新采到的条目都拿去判断，和他有没有关系由模型定。线上近 7 天采到 210 条、原来有 180 条过得了门，调用量多不到两成） |
| `triggers.calendar_kinds` | event | 哪些观察 kind 算日历（整串、前缀段或点分的一段命中都算） | — |
| `triggers.kinds.event` | true | 事件提议（`event.in` 进来的消息、订单变化）开关 | 关掉：通知照常入库，不再提议 |
| `triggers.event_classes` | message、order、notice | 哪些事件类别会触发提议 | T-13（11-12）加了 `notice`：银行、医院、学校这类不是聊天也不带「订单」字样的 App 通知也进判断，是什么事由模型看内容定；不带内容的通知（`contentless`）照旧不进。没有单独的来源开关，跟「别人发来的消息」一起关。线上近 7 天这类通知 42 条（消息 5107 条），调用量几乎不变 |
| `triggers.event_debounce_seconds` | 15 | 事件到达后等多久一起判（同一会话连发几条并成一个） | 调大：更少调用、提议更晚 |
| `triggers.running_stale_minutes` | 30 | 工作单 running 多久没动就回到 queued（重启恢复） | — |

新事件不能被在途的慢弱信号判断堵住：到去抖时间后，撤下仍在判断的 feed / material / background，结束该次 workflow 为 `yielded`，触发仍是 `new`、不增加失败次数。仍由原来的单一处理循环先判事件，弱信号下轮补判；每条判断后重新选队列，不保留旧的一批跨模型调用继续处理。已在判断的事件不撤、不重放，外部取消照常向上传播。只撤还在等模型的那一步：判断的模型调用单独跑，撤的是这次调用，不是整条判断；模型一返回就过了可撤点，落库、出卡、入队照常做完，新事件排在下一条。某条判断自己以取消结束而这一轮没被叫停时，这条留到下一轮，不把这一轮后面的触发一起带走。

默认值依据：原来的 `min_interval_minutes`（120，两条主动消息的最小间隔）11-12 起删掉、不再读（用户：这种写死的规则不要；捕捉到的就发）——旧覆盖文件里留着这个键不报错；原来的 `daily_cap`（默认 4，对应 `config.toml [proactive] max_per_day`）、`daily_cap_presets`、`budget.stage_share`、`budget.urgent_daily_max`、`budget.share_per_week`、各类目 `cap` / `cap_week`、`backoff.ignore_streak_half`、`triggers.worth_it_hourly_cap` / `worth_it_daily_cap` 11-11 起全部去掉、不再读（用户：走本地或共享算力的模型用起来不该限额；克制靠判断，不靠条数）；参考产品 这几个数值没有证据。原来的 `[schedule] heartbeat_hours = "08:00-23:00"` 并进安静时段，22:00–23:00 不再巡检，是有意的变化。`config.toml` 里还留着这三个旧键且不等于旧默认值时，启动记一次警告，写明该改哪个 policy 键，不自动迁移。

### 陪伴层（companion/design.md §4、§6 #5–#8）
- **类目 A–H**：A 兑现（familiar 答应过的提醒，到点）、B 事前（承诺账本里他的事按提前量：会议 15 分钟、出行前一晚 20:00、其余前 1 天；记忆里的 event、动态截止）、C 事后（care_after 的事结束后次日起；11-12 起不再限 3 天内（P-13，`producers.care_after_days` 删了），过去几天了写在候选里，还来不来得及由 compose 判断）、D 目标（落后，或代码算的停滞：≥ `producers.goal_stall_days` 天没有关联任务运行、目标更新、目标会话或主聊天提及）、E 交付（任务失败、简报、点子、审批）、F 发现（巡检）、G 晨间、H 小分享。`[category]` 定每类的 tier 下限（A/B = high）。
- **不按认识多久挡类别**（11-12，盘点 P-12）：原来的 `[category] min_stage`（new 只放 A/B/E/F，familiar 加 C/D/G，close 加 H）删掉，主动消息不再读 `ALIGNMENT_STATE.yaml` 的 `stage`；旧覆盖文件里留着 `min_stage` 不报错。换成事实：`proactive.known_text()` 现算「从他第一次说话到今天第几天、其中几天说过话、他一共说过多少句」，渲染进 `steps/proactive_compose` 的 `{{known}}`，事后关心、目标进展、晨间汇总、小分享合不合适现在说由 compose 看着它判断（他最近没回只作为事实，不当成不想听，11-13）。
- **同一件事不由代码按天数压**（11-12 起；原来的「事件指纹去重」）：每个候选仍带 `(类目, 实体, 日期)` 指纹（目标按周、任务按天、记忆按原文），记进 `proactive_log.fp/fp_text`，只用来把**同一轮里**说同一件事的几个候选并成一条。原来「`dedup.window_days`（7）内同指纹或文本相似度 ≥ 0.85 的不再参评」删掉了：同一件事换了个键又来，交给 compose——`{{recent_deliveries}}` 是最近发过的 `dedup.history_max` 条主动消息（发的时间、正文、他后来怎样），该不该再说由它判断。同一个键（同一条记录的同一个候选）有过结果就不再评，这是不重复处理同一条记录，不是话题层面的去重；补位研究的 `sweep:<主题>` 键不在此列，由模型看着最近的决定判断。
- **什么算值得说：三档只差给模型的一段说明**（11-12 起；11-11 的「门槛由代码切」删掉）：`speak_up` = urgent / worth / interesting。三档各一段说明写在 `steps/proactive_bar`（英文 `proactive_bar_en`），`proactive_settings.speak_up_note()` 取他选的那一段：渲染进主动判断（`steps/proactive_judge` 的 `{{bar}}`）和 `PROACTIVE_PREFERENCES.md` 受管块（compose、投递回合、主聊天都读）。模型照这段说明决定出不出声，不在他想听的范围里的由它写 quiet；**代码不再按等级切**（`over_bar` / `BAR_MIN` 删了，旧管线的 `below_bar` 也删了），三档之间代码里没有别的差别。模型仍给每条一个等级 `weight`（urgent / useful / interesting / none），只用来认要紧的（`timely`：单独一张卡、按要紧的推）和 none（= quiet）。第一分钟「什么事值得我主动告诉你」的答案写的就是这个值。persona 的 initiative 旋钮不再影响主动消息。不按 `daily_cap` × 阶段比例 × initiative × 退避算每天额度，急事也不设每天上限，类目不设每天 / 每周条数，两条之间不设最小间隔。还留着的代码规则（他拒过的不再提、他总不理的那类越做越少、关系阶段 `min_stage`、👎 冷却等）逐条列在 `status/batch-release/PRO-FREE.md`，等用户定去留；不同的事各发各的（只有晨间汇总合成一条），同一天做完的并进当天那张卡。安静时段只推迟通知。时区按 USER.md「时区：」，没写用 `[schedule] timezone`。
- （历史：M34 前）**上一句还没回**（P-07，11-12 起）：主聊天最后一条可见消息是助理说的、他还没回时，`Proactive.said_unanswered_text()` 把那句的时间、过了多久和原话（截 300 字）渲染进 compose 的 `{{unanswered}}`（没有就是「（无）」）。那句是不是在问他、沉默算不算回答由 compose 判断（是的话同一件事不换个说法再问，别的事照常）。原来的做法删了：代码用正则认出「在问 / 提议」后把 A、B 和 urgent 来源之外的候选一律 hold `pipeline.unanswered_hold_hours`（48 小时）、补位研究也不跑；每日两问（`coldstart.skip_reason`）里同一条也删了。旧覆盖文件里留着这个键不报错、没人读。followup 不追沉默（`pipeline.followup_skip_unanswered_offer`）和「那之后发过任意主动消息就不再 followup」两道门 11-13 也删了：没回不是拒绝，followup 只在这一条（键 `followup:<那条用户消息>`）自己投递过时不再出，值不值得再说交给 research / compose；旧覆盖文件里留着这个键不报错、没人读。
- （历史：M34 前）**不等打开**（P-16，11-12 起）：不急的消息（regular）也当场进对话，不再 hold 到「他下次打开 App」或 `budget.regular_wait_minutes`（12 小时）到期（键删了，旧覆盖文件里留着不报错）。用户 `budget.in_app_active_minutes`（5）分钟内在 App 里发过消息记 `bot_message.route = in_app`、消息 meta `route`，否则 `route = push`；往不往外推通知由 `push.py` 判（非要紧的主动消息本来就只在站内）。现在不是他方便看的时候要不要晚点说，由 compose 判 hold 并写 `revisit_at`。旧库里 reason「等他打开 App 再说」的行：他在 App 里聊完一轮照旧立刻到期并起一次 `app_open` 运行。
- **G 晨间**（按需：只把这一版已经有的候选合成一条，没有内容就不发，没有晨间定时作业）：今天还没发过非 urgent，他今天在安静时段结束后已经开过口、且正在用（P-16：不再要求是第一句话之后 30 分钟内，`morning.window_minutes` 删了，旧覆盖文件里留着不报错）：这一版的 regular/high 合成一条，草稿拼 P13，类目记 G。
- **H 小分享**：`categories.share`；从他点过赞的提示词下、最近 3 天没看过、有来源的动态里挑一条，草稿拼 P14。上一条小分享他没回不挡下一条（11-13 删了 `[category] H_share.needs_prior_positive`，旧覆盖文件里留着不报错、没人读）；点 👎 走下面的类别冷却。
- **每日两问（冷启动，C1'-4）**：`coldstart.py`。什么时候去看一眼 = 在线（客户端连接或消息在 `coldstart.online_minutes` 内）+ 空闲（主聊天没在回、最后一条消息离现在 ≥ `coldstart.idle_minutes`）+ 今天还没看过；另受总开关、暂停、`categories.coldstart`、👎 冷却、安静时段约束。不按固定时段：用户聊完一轮或设备连上后，安静 `idle_minutes` 再查一次（`call_later`，只留最近一次）。问不问、问什么由投递回合的模型定（11-12 起；原来的十题题库 `questions_zh/en` 和「画像条目到 `enough_entries` 就停」删了）：它常驻上下文里有 USER.md / MEMORY.md，草稿只说目的（还有哪件事知道了能更好帮到他），再给两样事实——以前问过他的原话（kv `coldstart.state.asked`，留最近 20 条）、进门那一屏他跳过没答的项（`intro.followups`）；没有值得问的就 `nothing_to_do`，当天不再看。经 `deliver` 用助理口吻在 App 里问（route=in_app）；他之后第一次回话（`answer_hours` 内）由 `steps/coldstart_extract` 对着发出去的那条消息抽成记忆条目，代码核原话在回复里，`memory.note(explicit)` 后标 `origin=user_said`、置信度 1、`hypothesis=0`（C0-1 的列不在时只改置信度）；岔开或拒答不写。
- （历史：M34 前）**承诺扫描**：每次非巡检触发的运行先看距上次 ≥ `producers.commitment_scan_minutes`（60）且之后有新用户消息或 commitment 记忆，才调 `steps/commitment_scan`；结果按 (owed_by, what, 日期) 指纹或相似度去重入 kv `proactive.commitments`，过期 14 天清掉。测试 / 冒烟内容（`what` 或 `quote` 命中 `memory.looks_test`，即 memory.toml `custody.test_patterns`）不入账；familiar 欠的、`when` 不晚于现在之后 `producers.commitment_min_lead_minutes`（10，0 = 不设）、原话 `quote`（没给才看 `what`）里又没说出时间也不是提醒的不入账（`proactive._no_real_time` / `_TIME_SAID`）：那是把「在等他回话 / 等他登录授权 / 等子任务结果」记成了承诺、把现在填成了时间，入账后整点就会当成答应过的提醒催他（0.3.9.12：问出去几分钟主聊天连发 5 条）；"2 分钟后提醒我站起来"这类原话带时间或提醒的照常入账、由定点任务到点发。提示词 `steps/commitment_scan.md` 同步写明这几种不是承诺、`when` 不许填现在；升级前已入账的，设定点任务和取候选时记为 `state=done`、`done_reason=test`，不发。发过的 A/C 记 done。
- （历史：M34 前）**反馈退避**：已发消息 24 小时内有回复或正向表情 = 正；否则（或 👎 类）= 忽略。连续忽略只作为事实（`feedback_state().streak`、compose 的 `{{recent_deliveries}}` 里「他没回」），**不再进 minimal 模式**（0.3.9.73 起删了「从新到旧连续忽略 ≥5 → 7 天只剩 A/B/urgent」、`backoff.ignore_streak_minimal` / `minimal_days` 两个键不再读，旧库里的 kv `proactive.minimal` 读到就清掉）：沉默不算拒绝（用户 11-13），连着几条没回不压普通候选，明确的负反馈走下面的 👎 冷却，明确说过以后不用管的走「你说过不要的事」。`minimal_until` 恒为 0，设置接口的 `quiet_down_until` 已在 0.6.1 从返回里删掉（恒为空串、端上没人读）；测试注入的事件（adb 用 `com.android.shell` 发的通知，`proactive_events.is_test_event`，卡片 meta / 出口 payload 带 `test`）不算他的忽略、不挡他真实的同一件事、点「不要」不记成他的边界。对一条只说了一件事的主动消息点 👎：这件事所属的**设置页类别**（goal、memory、heartbeat……，不是 A–H 类目）先停 `backoff.category_thumbs_down_cooldown_days`（14）天（存在「你说过不要的事」里，key `cat:<类别>`，companion §4.5）；一条里有几件事的消息（晨间汇总、compose 写进同一条的几个候选）看不出是哪件，不停；答应过的提醒不停。设置页「你说过不要的事」列这一行（这一类 · 哪天 · 到哪天，「点了 👎」）能撤回；`categories[].paused_until` 仍给旧客户端，在旧设置页打开或恢复这一类同样撤掉冷却。冷却过后第一条 compose 被要求给出比上次更重的 loss_if_silent。规格 R-F4 最初写"一次 👎 不关类别"，companion §4.5 改成冷却 14 天，以 companion 为准，只是让它看得见、撤得掉。冷却写进 `PROACTIVE_PREFERENCES.md` 的 `<!-- familiar:feedback:begin -->` 受管块，不进 `noted_preferences`。

### 设置项 ↔ 策略键
| 设置页 / 聊天里说的 | 策略键 | RPC 字段 |
|---|---|---|
| 主动找你（总开关）/ "以后都别主动发" | `enabled` | `enabled` |
| "今天别找我""这几天别打扰" | `snooze_until` | `snooze_until`（工具另有 `snooze_days`） |
| 什么算值得说（三个档） | `speak_up` | urgent 只说要紧的 / worth 值得的才说（默认）/ interesting 有意思的也说。标题下面最多一句第一人称的话（选中那档我会怎么做），不把内部规则（间隔、几天不重复、连着没回先少发）写给用户看（用户 11-12：「这种东西不应该写在前面给用户看」）；`quiet_down_until` 0.6.1 起连返回里也没有了（恒为空串，端上一个分支都不读）；用量那一句「今天已经主动找你 N 次」用 `delivered_today`（web 设置页）；旧端还发 `daily_cap` / `min_interval_minutes` 时不认、不写、不报错 |
| 安静时段 | `quiet_hours.enabled/start/end` | `quiet_hours` |
| 想收到哪些 | `categories.<key>` | `categories:[{key, enabled, paused_until?}]` |
| Familiar 记下的偏好 | `PROACTIVE_PREFERENCES.md` 四节下 `- ` 开头的行 | `noted_preferences`（只读，最多 20 行） |

RPC：`proactive.settings`、`proactive.settings.update`，事件 `proactive.settings.updated`，见 `proto/CONTRACT.md`「主动消息设置」。`urgent_bypass`、`[heartbeat]`、`[pipeline]`、`urgent_sources` 不经 RPC 改，只能手改覆盖文件。

## 来源
按 brief 顺序：
3. **其他产品**：grok bot `SetProactiveMessaging`（一个开关管"先发消息"，不影响用户建的 routine）、`proactivity-preferences-refusal`（只有用户本人驱动的回合能改偏好）；千问Go `preempted_by_user_query`（用户先开口时丢掉未插入的主动消息）；芙崽时区错位、today 不实推送导致流失、Instinct 漏发提醒（旁证）。【闭源改写】
4. **原样复用（开源）**：OpenClaw v2026.10.8（MIT，Copyright (c) 2026 OpenClaw Foundation）。两处：`src/cron/default-proactive-job.ts` 的 "Do not infer or repeat old tasks from prior conversations" 意译进 `steps/heartbeat_check.md`；`docs/gateway/heartbeat.md` 的 `activeHours` 语义（起点含、终点不含、可跨午夜、起止相等为空窗口）用于安静时段判断。另：清单为空就跳过巡检，复用 OpenClaw 早期工作区模板的语义，未照抄文字。
5. **companion 设计**（`内部规格/specs/personal-ai-muse/companion/design.md` §4、prompts.md P8、P10–P14、P18）：类目、安静时段学习、反馈退避（关系阶段门控、预算公式已删）；投递位置规则借 Grok Bot（GB L294），承诺扫描借 OpenClaw Commitments（MIT），一次拒绝不等于退订借 参考产品 A L194。
6. **自定**：安静时段的默认值（11-11 去掉每天上限，11-12 去掉最小间隔）；类别表与开关、三类默认关；暂停与 `snooze_days`；`proactive.settings` 工具与 RPC；偏好与清单的写保护；投递回合输出缓冲与给用户让路；heartbeat 稳定键；compose 在 参考产品 held/silenced 之外加的 drop（这次不发）。

查不到：参考产品 主动消息条数上限、清醒时段数值、heartbeat 周期都没有证据。

## 怎么改
- 工具名：提示词里写的工具名必须是 `tool_assembly.py` 装配（`tools/<业务>/`）注册的实名（`pam.memory_note`、`cron.add`、`user_goal.create`、`user_goal.add_update`、`pam.nothing_to_do`、`pam.create_options`、`chat.read_messages`、`proactive.settings`），`tests/test_proactive_r3.py` 会查。
- 改文案：`~/.pam/design/blocks/user_chat/proactivity.md`、`~/.pam/design/blocks/proactive_delivery/{intro,handoff,present,morning,share}.md`、`~/.pam/design/steps/proactive_*.md`、`~/.pam/design/steps/commitment_scan.md`、`~/.pam/design/steps/heartbeat_check.md`。
- 改参数：设置页、在主聊天里说（"只有要紧的事再找我""晚上十点后别找我"），或手写 `~/.pam/design/policies/proactive.toml`，只写要改的键。
- 看当前生效来源：`pam design where proactive.policy`、`pam design show proactive.policy`。
- 模板 `HEARTBEAT.md`、`PROACTIVE_PREFERENCES.md` 只对新工作区生效；例外是旧的空 `HEARTBEAT.md`，启动时补一次默认清单（见上）。其他已有文件要换格式，先备份再手改。

## 改完的效果
- 提示词下一轮对话生效；policy 下一次管线运行生效（按 mtime 热加载，不用重启）。
- 关掉类别不删已有候选，只是不再产生新的；暂停到点自动恢复。
- 投递回合和巡检回合不能改 `PROACTIVE_PREFERENCES.md`、`HEARTBEAT.md` 和主动设置；`pam.write` / `pam.edit` 在这两类回合、定时任务 worker、子 agent、隐藏的后台交回里改这两个文件会被拒绝。
- 连带：设置页（A3:proactive-ui）照 `proactive.settings` 返回的值显示，类别默认值以 Core 为准；`bot_message`（source=proactive）带 `category`、`priority`，通知落点归 A3/A4。
- 设置页保存时（A3:proactive-ui PU-16），Core 同时改写 `PROACTIVE_PREFERENCES.md` 里 `<!-- familiar:settings:begin -->`…`<!-- familiar:settings:end -->` 之间的「在设置里选的 / Chosen in Settings」一段（按 `[locale]`），标记外的文字不动；这段不算用户偏好，不进 `noted_preferences`。主聊天提示词要求模型原样保留它。块里写总开关、暂停到何时、每天上限与间隔、安静时段、关掉的类别；policy 是唯一准数，块只是副本，每次主动推送和巡检开跑前按 policy 重写一次（文件里还没有块就不写）。
- 投递时 Core 按候选来源预建卡片（A3 PU-29–32）：点子 → idea 卡，目标 / 动态单条 / 定时任务出错 → navigation 卡；模型漏写 token 也挂上，没发出去就删掉；present.md 写明这类卡原样放、不算"为装点新建"。后台来源调设备 `notify` 时，总开关关着、暂停中或在安静时段内会被拦下（PU-40）；用户亲口要的和用户自建定时任务里的不拦（R-D10）。


## 主动卡上的字只来自模型（11-17）

主动卡上所有按钮 / 选项的文字都由模型生成，卡上只固定留一个结构化操作「不再提醒」（`mute`，把这一类提醒关掉，字走界面文案表 `locale.STRINGS["proactive.mute"]`，端上各自的 i18n 表）。

- 判断模型交的 `button`（主按钮）和 `no`（次要）原样用；`no` 没写就没有次要按钮，代码不再补「不用了」；`button` 没写就没有主按钮（notice 的「知道了」、suggest 的「就这么办」、done 的「打开」、last_step 的「替我做最后一步 / 不要」、系统通知的「撤销 / 重试 / 去设置」都不再有代码里的兜底字，11-17 第二轮）；没有主按钮时次要按钮也不单独出。动作 id（`open` / `confirm` / `go` / `undo` / `fix` / `ack` / `retry`）仍是结构化的。
- 相册新增视频走和别的信号同一条判断路径：代码只数「这一批：」（总段数 / 时间 / 最长一段，作为信号给模型），出不出声、提不提剪辑、说什么、按钮写什么全由判断模型定（剪辑只是 `KIND_RULES["media"]` 里它可选的一个行动）；判成 `one_step` 没写按钮就不出声；`media_batch_min`、`_album_offer`、相册专属放行与强制改写已删。
- 没有写死按钮文案的新词表；`mute` 和 `proactive.card.act(mute)`、`proactive.mute(message_id)` 是原有的，没有新增字段或 rpc。详见 `options.md` §3.8。

## 陈述类主动消息的选项原则（11-16）

起因：一条「新了解到的你」只有「不对」「不再提醒」两个按钮，两个都是否定，用户没有处表示「对」。统一的做法：

1. **纯告知、不需要他回的，不放按钮**，只展示信息；他想说什么随时在输入框直接回（点按钮不是回话的唯一方式，也不替代输入框）。
2. **需要反馈的陈述（我新了解到你的一件事）分三层，肯定在前**：收下（动作 `ack`，主按钮，只收下，不改任何东西，字是模型写的 `button`）→ 次要的不对（`no`，字是模型写的，撤回这条认知）→「不再提醒」（次要，以后这一类不再来说）。
3. **一组选项里必须有肯定项**（打开 / 就这么办 / 知道了 / 去设置 / 重试…）。「不对」「先不用」「不再提醒」都是否定项，不能单独成组；`proactive_exits.post` 收到主按钮是否定项（`wrong`）时自动换成没有字的 `ack`（不显示），原来的「不对」退成次要按钮、也不单独出；旧版本发出的卡读出来时也这样换。
4. 「不对」只在这条陈述引用了具体哪几条认知时才给（没有引用就没东西可撤）。
