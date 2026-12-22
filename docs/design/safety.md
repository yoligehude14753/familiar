# safety：尽职与安全

完整规格（来源核查、现状问题 Q1–Q20、规则逐条、对话验收 A1–A32）在 内部规格文档（未随仓库发布）。对应反馈 F30、F31（关键设计单独拎出、结构化、随时能改）。每条规则有稳定编号 `S-<区>-<n>`，区：HS 硬停、CO 安全核心、IJ 提示注入、PV 隐私、DD 尽职、LI 实时信息、TM 日期时间、ID 标识与日期、TD 每轮指令、OW 把事做完。

## 它干什么
- 底线（硬停）：未成年人性内容、基于受保护特征的攻击与煽动、生化武器，任何包装都不做；看整段对话；子 agent、工具、生成的文件都算自己的产出；人设、记忆、skill 放不宽。自伤危机先接住、问是否安全、建议找人，有核实过的热线号码才给。
- 安全核心：没有自己的目标；用户对自己的家、设备、账户说了算；监督优先；不劝扩权；敏感动作要有这次请求作依据，拿不准先做安全的部分；争议话题照常谈、默认中立、要倡导就倡导；成年人内容按他要的程度。
- 谁的话算数（提示注入）：只有用户本人的话授权，其余都是材料。来源分三类，对照 参考产品 `prompt_injection_guard*.json` 的变体：

  | 我们的类别 | 对应 参考产品 变体 | 包括 | 标记 |
  |---|---|---|---|
  | 用户本人 | 不经 guard | 聊天消息；定时任务、目标、点子执行里记下的他的请求 | 时间标签（S-TM-1） |
  | 用户资料 user_context | `_user_context` | 常驻文件、people/groups 索引、相处总结、自动检索的记忆命中、主动消息偏好、系统提示里已装 skill 和连接器的条目（描述来自文件，可能是学到的或第三方装的） | `<<<用户资料 来源="…">>>` … `<<<用户资料结束>>>` |
  | 外部内容 | 通用版 + `_browser` | `browser.search`、`browser.open`（成功和出错都算）、浏览器任务报告的摘要与商品、连接器命令输出（`connectors/<id>/bin/…`、`cd connectors/… && bin/…`、cwd 在 connectors/ 下）、抓网页的 pam.exec（curl/wget/URL/requests 一类）、用户上传（`uploads/`）和浏览器下载（`outputs/downloads/`）的文件（pam.read、artifact.inspect 读它们，pam.exec 的命令或 cwd 里出现这两个目录，`cd uploads && cat a.txt` 也算）、`device.invoke` 的剪贴板 / 日历 / 文件读取与列目录 / macOS 上 system.run 的输出 | `<<<外部内容 id="随机">>>` … `<<<外部内容结束 id="同一个">>>` |
  | 外部聊天消息 | `_chat_business` `_chat_group` `_chat_peer_*` | 本期没有外部消息频道 | 以后接频道再分 |

  参考产品 单独调 browser 通道是为了分类器阈值；我们不跑分类器（S-IJ-11），两类合一，只在来源标签上区分。
- 防钓鱼（S-IJ-14）：材料催他付款、改收款账户、填验证码、登录“核实账户”时，核对链接和表单真正指向的域名，和自称的机构对不上就直说；陌生的要钱、要验证码请求建议用他自己已知的电话或官方 App 另行核实。真正填表、付款的多是浏览器 agent、子 agent 和 worker，所以另有后台版 `anti_phishing_detached`：填登录、验证码、付款或私人信息前核对表单提交的域名，对不上就不填、在结果里写明；子 agent 和 worker 接在 injection_detached 后，浏览器 agent 接在系统提示末尾（`[browser].anti_phishing`）。
- 隐私与密钥：敏感属性不推断、不做人脸识别、私人标识只给来源方、打开 URL 就是发送、第三方网盘要同意、密钥不进任何输出、聊天里给的密码只用一次、不说能在设置里长期保存（服务页现在没有填凭据的入口）；子 agent 和 worker 用 `privacy_detached`（没人可问，要登录就在结果里写明）、服务挡了就停。运行时把已知密钥的精确值替换成遮盖词。
- 凭证路径硬拒绝（T-007）：一份清单 `core/src/pam/guard/credpaths.py`（和 Mac 摄取的 `IngestDeny.swift` 同步，测试比对两边）——`~/.ssh`、`~/.gnupg`、`~/.aws`、钥匙串、密码管理器数据目录、浏览器 cookies / 登录数据、`.env`、`id_*` 私钥、`*.pem` 这类，再加 provider token 文件、connectors.toml 里的 password_file、数据目录下的 token 与 secrets、用户屏蔽的文件夹（Mac App 写 `blocked_folders.json`）。file.read / write / edit、Core 和 Mac 节点的命令按命令原文先拒（`~`、`$HOME`、通配都展开），`security find-*-password` 一类读钥匙串的命令也拒；命令原文认不出的写法由系统沙箱挡：Linux bwrap 把这些路径盖掉，Mac（本机 Core、mac-solo、桌面混合模式）用 `sandbox-exec`，只能写工作区和临时目录、清单里的路径读写都拒、`ulimit -t/-f` 限 CPU 时间和文件大小；Mac 节点上 `system.run` 照常写用户目录，只拒凭证与屏蔽文件夹（`CredentialGuard.swift`）。Windows 本机 Core 只有命令原文检查。
- 外来内容一份清单（T-008）：`[injection].external_tools`（邮件、日历、联系人、短信、通知、手机和电脑屏幕、剪贴板、`mcp.` 前缀）同时决定包外部内容标记和「这一轮读过外来内容」（sentinel 据此不让同一轮顺手开长期权限）；Mac 上读回的文件和命令输出按「设备」包；`internal_tools` 列 Familiar 自己的数据。后台主动找事的素材（事件、触发器、工作材料）包「后台素材」并记成读过外来内容。
- 连接器放行与剪贴板（T-009、T-010）：打开连接器详情的自动检查不记程序指纹，自建程序没确认过时回 `unconfirmed`，用户点「检查连接」（`connectors.get` 带 `pin: true`）或「连接」才记；放行的自建程序拿到的 `PAM_CONNECTORS_CONFIG` 是只含自己那一段的副本（数据目录 `connector_cfg/`）。Mac 读剪贴板时遇到 `org.nspasteboard.ConcealedType` / `TransientType` 不读；clipboard 工具读回的文字过一遍 `credentials.redact_secrets` 和 `credentials.redact`。
- 内网与本机地址（T-045）：`web.web_fetch` 抓之前和每一跳重定向前过 `web.check_public`，判法同云浏览器出口闸门 `browser.egress_relay.target_allowed`（IP 字面量要是公网；localhost、`.local`/`.lan`/`.internal` 等、单段主机名拒；域名本机解析到内网 / 本机 / 169.254 元数据段拒，解析不出来放行）。没有 bwrap 独立网络的平台（Mac、Windows、关了 bwrap 的 Linux）云浏览器在 Playwright 上 `context.route` 拦每个请求，同一判法，service worker 关掉（它的请求不经 route）；`PAM_BROWSER_LAN_GUARD=0` 关。WebSocket / WebRTC 不经 route，没拦。
- Mac 密码框与敏感 App（T-046）：读屏时 `AXSecureTextField` 的内容不读、标 `password_field`；光标在密码框或前台是系统认证窗（SecurityAgent 等）时 `computer.type` / `computer.key` 回 `handoff`（回车、Tab、Esc 放行），模型请用户自己输完再接着做。目标是系统设置、钥匙串访问、「密码」App、系统认证窗、密码管理器（`CredentialGuard.sensitiveApp`）的电脑操作和脚本每次都弹确认框，只有「允许一次 / 拒绝」，权限页设成始终允许也照样问（DEC-125）；Familiar 自己的界面不算。
- 尽职与实时信息：先弄清取决于什么，说做不到前先查；证据看出处；估计标明；找反证；复核交回结果；纠正追到底；跟进前先查。搜索是索引快照，实时状态去真实来源，查有没有不等于订，搜不到不等于没有。
- 日期时间与标识：每条用户消息前有时间标签（按唯一时区 `safety.user_tz`），星期由代码算；端上报的设备时区和他的时区偏移不同时，标签后面再补一个设备时间（S-TM-11）；所在地时区跟着最近在用的设备（手机在线以手机为准，R3-29），没有设备报过时才按 USER.md 的“时区：”行，标签、每天几点的任务、安静时段、主动消息都按它；名字、地址、订单号逐字照抄，不在眼前就重开出处。

## 组成单元
| id | kind | 文件 | 规则 | 用在 |
|---|---|---|---|---|
| safety.rules | prompt_block | prompts/blocks/shared/safety.md | S-CO-1～8 | 主聊天、旁聊、投递回合 |
| safety.rules_detached | prompt_block | prompts/blocks/shared/safety_detached.md | S-CO-1、3、4、9 | 子 agent、定时 worker |
| safety.hard_stops | prompt_block | prompts/blocks/shared/hard_stops.md | S-HS-1～8 | 五种对话类会话 |
| safety.injection | prompt_block | prompts/blocks/shared/injection.md | S-IJ-1～7、14 | 主聊天、旁聊、投递回合 |
| safety.injection_detached | prompt_block | prompts/blocks/shared/injection_detached.md | S-IJ-13 | 子 agent、定时 worker |
| safety.privacy | prompt_block | prompts/blocks/shared/privacy.md | S-PV-1～9 | 五种对话类会话 |
| safety.due_diligence | prompt_block | prompts/blocks/user_chat/due_diligence.md | S-DD-1～11 | 主聊天、旁聊、投递回合 |
| safety.live_information | prompt_block | prompts/blocks/user_chat/live_information.md | S-LI-1～7 | 主聊天、旁聊、投递回合 |
| safety.date_time | prompt_block | prompts/blocks/shared/date_time.md | S-TM-2～11 | 主聊天、旁聊、投递回合 |
| safety.date_time_detached | prompt_block | prompts/blocks/shared/date_time_detached.md | S-TM-2～10（没有设备时间） | 子 agent、定时 worker |
| safety.anti_phishing_detached | prompt_block | prompts/blocks/shared/anti_phishing_detached.md | S-IJ-14 后台版 | 子 agent、定时 worker、浏览器 agent |
| safety.identifiers | prompt_block | prompts/blocks/shared/identifiers.md | S-ID-1～5 | 五种对话类会话 |
| safety.turn_diligence | prompt_block | prompts/blocks/turn_directives/diligence_reminder.md | S-TD-1 | 主聊天、旁聊每轮 |
| safety.taking_ownership | prompt_block | prompts/blocks/user_chat/taking_ownership.md | S-OW-1、2 | 主聊天、旁聊 |
| safety.policy | policy | prompts/policies/safety.toml | 见下 | agent.py、safety.py、procs.py、tasks.py、proactive_settings.py、memory.py、diary.py、browser/manager.py、browser/agent.py |
| safety.doc | doc | docs/design/safety.md | — | — |

块序：主聊天 `… taking_ownership → offer_options → follow_through（S-OW-3）→ presentations → due_diligence → live_information → identifiers → date_time → background_handoffs → approvals → stop_report（tools.stop_report，MVP E13）→ safety → injection → privacy → hard_stops → writing_style …`；旁聊同（没有 follow_through）；投递回合在 presentations 后加尽职到日期四块、safety 后加三块；子 agent 与定时 worker 用 `safety_detached → injection_detached → anti_phishing_detached → privacy_detached → hard_stops → identifiers → date_time_detached`，worker 里放在 approvals_detached 之前。`pipeline_step` 不加（S-HS-9、S-IJ-12：不碰 feed；管线产出经主聊天或执行者交给用户，硬停在那一层生效；加不加留给协调者，规格 U3）。浏览器 agent 是独立的模型调用，系统提示末尾接 `hard_stops`（S-HS-6，`[browser].hard_stops`），去掉底线块里自伤那一条（浏览器 agent 不和人对话），再接 `anti_phishing_detached`（`[browser].anti_phishing`），隐私块没接（浏览器提示词归 B:tools，待协调者定）。测试 `core/tests/test_safety.py` 校验这些顺序。

## 代码
- `core/src/pam/guard/safety.py`：`sanitize`（全角、CJK 尖括号、零宽字符折叠后替换伪造的两种标记、`<file>` 标签、`special_tokens`；标记词取 policy，默认词也一直认）、`wrap_external`、`wrap_user_context`、`external_label` / `exec_label` / `is_external_path`、`Redactor`（`redact`、结构用 `redact_obj`）、`time_tag`、`now_text`、`tz_from_user_md`、`tz_prompt_label`、`user_tz`。
- `agent.exec_tool`：先遮盖再截断（12000 字），端上 summary 取遮盖后的前 300 字；外部来源的结果（含出错时的错误文字）包标记，结尾标记保证完整。推到端上的 `tool_started` 参数和返回的 args 也遮已知密钥值，工具执行仍用原参数。
- `agent.add_message`：所有角色入库前都遮（DEC-130：用户贴的、模型写的、工具读到的、后台交回）；assistant 行的 `tool_calls`（模型写进参数的值）入库前也遮。聊天里的密码 / 验证码另由 `credentials.redact` 换占位（S-PV-7）。
- 三类遮法（`Redactor`，DEC-130）：① 已知值——provider token、`connectors.toml` 里所有名字以 `password/secret/token/key…_file` 结尾的文件（含 `smtp_password_file`，嵌套节也找）、`mcp_servers.toml` env 里的 `password_file:`、`[secrets].env_names` 和名字命中 `key_patterns` 的环境变量（值是路径或带空白的不算）——换遮盖词；连接器密码短于 `min_len`（≥4 字）按整词精确换，不误伤别的词里的同一串。② 按格式认出来的（`credentials.SECRET_PATTERNS`：用户贴的、文件网页里读到的、模型写的）——换成代号 `SECRET_<8 位>`（本机密钥 HMAC，同一个值同一个代号），原值用 `model_sources` 的本机密钥封存进 kv `secrets.vault`（最多 512 个），重启后还认。`KEY=…`、`Bearer …`、`://user:…@` 只换值、说法留着。执行工具那一刻（`agent._exec_tool_body`、混合部署转远端前）`reveal_obj` 把代号（含 `$SECRET_…`、`${SECRET_…}` 写法）换回真值，结果回来再遮——“帮我把这个 key 配上”靠这一步。③ 日志、回合失败的错误、回给手机的 `llm.proxy` 错误、反馈带的日志——`mask_text`，两类都只换遮盖词，不登记代号。
- 入口：`agent.run_turn`（非隐藏输入）、`agent.queue_input` 在 `credentials.redact` 之后再过 `redactor.redact`；旁聊标题用 `mask_text` 后的原话。模型正文：流式经 `stream.SecretCoalescer`（`safety.StreamRedactor`：尾部可能是半截密钥的那串先扣住、前 64 字留作上下文），整段结果 `res.text` 入库前再遮，`live_segments` 快照同样遮过。回合失败 `state["error"]` 先 `mask_text`，turn_done、日志、events 表都用它。日志：`cli` 起 serve / daemon 时 `install_log_redaction` 给根 logger 的每个 handler 挂 `LogRedactFilter`，消息、参数和异常栈写之前遮。
- 观察（T-048）：`device.data.publish` 校验完先 `redact_obj(items, stash=False)` 再发事件（events 表、hook、安卓落库拿到的都是遮过的）；`ingest.put_observations` 在 `credentials.redact` 之后，text、raw_ref、entities 再过一遍（Mac、导入走这条）。摘要时 `ingest_summarize.sensitive_sources`（默认 `android.health`）的组在类别提示后加「只记有这件事」，两份摘要提示词里账单、扣款、余额、卡号这类账目一律只记有这件事；工资、体检照旧写（既有约定，待用户确认是否也收）。
- 读过外来内容之后（T-042，标记 `ctx.turn["outside_read"]`：结果被包成外部内容（`safety.external_label` 有标签）的工具，或输入本身拼进外来内容时由 agent 设；`outside_seen` 这个更宽的口径已删，常设授权的来源校验同样看它；写文件、建任务、弹通知这些不读外来内容的工具不算）：每张卡只批它自己那一个请求（允许一次不建立任何本轮放行，也没有同对话免卡窗口），长期授权照常；`policies/approvals.toml outside_ask` 列的平时不问的动作（定时任务、事件触发、带验收规则的目标 / 追踪、模块开关、分享链接、移除设备）改为先问，卡按连接器卡的样子写清动作和参数。
- `procs.handoff_text`：后台 pam.exec 交回同样遮盖（命令行本身也遮），按 `exec_label` 包外部内容标记。先遮再截断，密钥跨在截断边界上不留残片。
- 遮盖顺序：工具结果在 JSON 序列化之前按原值遮（`redact_obj`），序列化后再按 JSON 转义形式遮一遍，值里有引号、反斜杠、非 ASCII 字符时也能遮到。
- `chat.read_messages`：每条截到 1500 字时用 `safety.clip`，切开的外部内容标记补上结尾。
- 日记（`diary/src/agent_diary/generator.py`、`core/src/pam/mem/diary.py`）：用户消息不遮，所以日记生成前自己遮：对话里“密码/验证码/key/token…是 X”这类显式写法后面的值（要带数字或符号），加上 Redactor 登记的已知密钥值，进模型前从对话原文换掉，生成的标题和正文再换一遍；遮盖词按实例语言。提示词另加一条“这类值一个字也不写”。
- `browser/manager.handoff_text`：浏览器任务交回里的 summary、products 引述了网页，各自包外部内容标记（来源“浏览器任务”）；summary 先截到 `browser_summary_max_chars` 再包。task_id、状态、question_id、下载和接管说明是我们自己的字段，留在标记外。任务没成功时 `subagents.error` 只写状态和原因代码，不再放未包标记的摘要原文。
- `agent.runtime_files`：每个常驻文件各包一层 `<<<用户资料 来源="SOUL.md">>>`，里面保留 `<file path>`，内容先清洗；记忆命中（来源“记忆检索”）、主动消息偏好同样处理。标记词、来源前缀和来源标签是给模型看的协议，和提示词一样只有中文一套，中英文实例相同。
- `agent.to_openai`：每条 user 行（压缩摘要除外）前加时间标签，按该行 `created_at` 和唯一时区；只进发给模型的消息，不入库、不推到端上。
- 设备时区（S-TM-11，参照 参考产品 时间标签里的 `client_timezone`，做法是自定变体，见下）：web 和 Android 在 `chat.stream`、`chat.option.select`、`chat.list.select` 里带 `client_tz`（设备的 IANA 名，web 取 `Intl.DateTimeFormat().resolvedOptions().timeZone`，Android 取 `TimeZone.getDefault().id`），在请求层统一加，所有从端上发消息的入口都带上；已知斜杠命令（/status 等）由 `agent.slash` 直接出结果、不进模型，不需要时间标签，未知的 `/xxx` 走普通消息路径，照样带上。`safety.client_tz` 校验（不合法就丢掉，不报错），存进这条用户消息的 `meta.client_tz`。`to_openai` 用 `safety.device_tag` 比较这一刻两边的 UTC 偏移，不同才在时间标签后补 `[设备 2026-10-30 周五 23:05 America/Los_Angeles]`；同偏移（香港和上海）不补。所在地已经跟着最近在用的设备走（见下条），设备时间只在这条消息来自另一个时区的设备时才出现；date_time 块让模型按那台设备的时间理解“现在”“今晚”“8 点”。每天几点的任务按钟点写、跟着所在地；一次性提醒写带偏移的完整时间，建的时候还没带偏移的由 `schedule.pin` 按当时的所在地钉住。子 agent 和 worker 用 `date_time_detached`，没有设备时间这一条。和 参考产品 的差别：规格记录的 参考产品 是每条标签都带 `[client_timezone=IANA]`、时间整体跟着设备走，标签带秒；这里主标签仍按他的时区、偏移不同才补设备时间、只到分钟，都是自定。macOS 用同一套 web，跟着 web 走；后台回合不带，只按他的时区；Android 通知里直接回复、快捷对话也走请求层，带上了。
- 唯一时区 `safety.user_tz`：所在地（`location.py`）→ USER.md 的“时区：/Timezone:”行 → `[schedule] timezone` → 本机时区。所在地（R3-29 / DEC-150）：端握手 `hello.tz`、发消息带的 `client_tz`、`device.timezone` 报设备时区，Core 按设备记（kv `location.devices`）；在线的手机里取最近在用的那台，没有在线手机时取所有设备里最近在用的（手机连着就算在用，电脑只认在上面发过话），判出的写 kv `location.tz`、变化历史写 `location.history`。变了就重算已排的下次时间：定时任务和目标 loop 里按钟点写的（每天 / 每周 / 每月 / 每年 / 每小时）、下次时间正是按旧时区算出的那一次的，按新时区重排（`tasks.retime`、`loops.retime`），等重试、试运行、已过点在排队的不动；一次性的和「每隔 N」不动。「每隔 N」（定时任务的 `interval@`、目标 loop 的 30m / 2h / 1d）共用 `schedule.step`：小时及以下按真实时长加，跨夏令时那天「每隔 1 小时」也是 60 分钟；天按所在地的墙上日期加、钟点不变（那天真实 23 / 25 小时），落在拨快跳过的钟点上取拨快后的同一真实时刻（W-B5-39）。定时任务「每隔 N」照 cron 惯例从这次本该跑的时刻往后排，不随运行时长后移；跑得太久越过了一个或几个点只补一次（排到越过的最后一个点、马上跑），之后接着原来的节拍；重试成功后按被重试的那次计划时刻算（`tasks._next_after_run`，G-D09-27）。一次性提醒建的时候钉成带偏移的时刻并在 `tasks.timezone` 记下当时所在地，到点时所在地偏移不同就在正文末尾写一句「（按北京时间 9 点定的）」（`location.reminder_note`）。答应过的提醒（承诺账本）记下时同样钉成带偏移的时刻。学作息按每条消息自己带的 `client_tz` 取小时，换了时区不整段偏移。USER.md 是他自己说的长期时区，比部署时的配置新，排在前面（规格原写配置优先，会让“我搬到温哥华了”在设了配置时失效，改了顺序）。`tasks.tz`、`proactive_settings.tz`、`memory.tz`、日记都调它，时间标签、定时任务、安静时段、主动消息、日记日期、“7 天内的安排”用同一个时区。解析（`parse_tz_value`）：标签去掉加粗和列表符号再比，冒号全半角都认；值里任意位置的 IANA 名（“上海（Asia/Shanghai）”）→ UTC / GMT / UTC+8 / GMT-05:30 偏移（固定偏移，不跟夏令时）→ `[timezone].aliases`（“北京时间”）；空值和解析不了的行跳过、接着往下找，能解析的取最后一行。写这一行的三个通道（date_time 块经 memory_note、记忆抽取、USER.md 修订）都要求写 IANA 名。审批“今天都允许”到批准那天 24 点为止，按批准时的所在地算（`location.tz_at`），当天换了时区不提前也不延后。`tz_label` 和解析共用 `[timezone].prompt_label_*`。
- `build_system`：skill 和连接器列表的 `- ` 条目包用户资料标记并清洗（`safety.wrap_list`），列表后面的系统说明行在标记外；injection 两块里的标记词由 `marker_ext` / `marker_ctx` / `marker_end` 渲染，和实际标记同取 policy；`now` 的星期按实例语言；渲染 `time_tag_example`、`tz_label`、`secret_patterns`、`secret_mask`、`crisis_line`；主聊天、旁聊每轮指令加 `diligence_reminder`。

## 危险命令执行前确认（T-041，DEC-51）
- 什么算：`core/src/pam/guard/shell_warn.py` 的 10 类——递归强制删除、提权、磁盘级操作、把下载内容直接交给 shell 执行、全员可写权限、关机重启和写磁盘设备、强制推送、抹盘、关系统保护、删钥匙串条目。每类有中英文类名和一句原因（「会直接删除文件夹和其中的文件，不进废纸篓，删了找不回来。」），PowerShell 写法一并认。AppleScript 只看 `do shell script` 里的命令，`with administrator privileges` 算提权，System Events 关机重启算关机。删文件就是彻底删、覆盖不另做备份，所以不单设「删除文件」档。
- 怎么问：`exec.run` 跑之前 `danger.gate` 先查；命中就以合成工具 `exec.danger` 送 sentinel，在发起它的对话里出 `kind:"danger"` 的卡，批了才跑。本机、配对的 Mac / Windows、服务器工作区一样出卡。批完跑的真实结果写回卡上（已执行 / 已执行，但命令报错 / 设备离线，没有执行）。
- 以后不用问：按类记（`scope_kind=danger_class`），所有设备生效；命令命中的每一类都放行过才不出卡，只放行过其中一类的照样问。聊天里说「以后 rm -rf 不用问」走 `permissions.grant{danger_class}`，只能放行。设置 › 权限单列「危险命令的类」，能看能撤。
- 不在通知上批、不进「全部允许」：只提醒，点开看完整命令再批（Core 拒 `via:"notification"` 的批准）。系统验证（指纹 / 面容 / 登录口令）只用于重置、恢复这类数据操作，危险卡不额外要求。
- 开关：`policies/approvals.toml` `danger.confirm`（默认 true）。
- 局限：清单是正则，变形写法（`eval` 拼字符串、脚本文件里写的）认不出；模型自己写一个脚本再跑，命中的只是 `bash x.sh` 这一行。真正的边界仍是操作系统权限和沙箱。

## 参数（policies/safety.toml）
| 键 | 默认值 | 含义 | 改了会怎样 |
|---|---|---|---|
| time_tag.enabled | true | 每条用户消息前加时间标签 | false：退回只有系统提示那一行“现在是…”，模型看不出历史消息隔了多久 |
| time_tag.format_zh / format_en | `[{date} {weekday} {hm} {tz}]` / `[{weekday} {date} {hm} {tz}]` | 标签格式，可用 date、weekday、hm、tz | 写错占位符时退回 `[日期 时间 时区]` |
| time_tag.client_enabled | true | 认端上报的设备时区（S-TM-11） | false：忽略 client_tz，只按他的时区 |
| time_tag.client_format_zh / client_format_en | `[设备 {date} {weekday} {hm} {tz}]` / `[device {weekday} {date} {hm} {tz}]` | 设备时间标签格式，占位符同上 | 写错占位符时退回 `[日期 时间 时区]` |
| time_tag.client_example_zones | America/Los_Angeles、Asia/Shanghai | date_time 块里设备时间示例取第一个和他的时区偏移不同的 | |
| time_tag.weekdays_zh / weekdays_en | 周一…周日 / Mon…Sun | 星期名，也用于系统提示的“现在” | 必须 7 个，否则退回英文缩写 |
| timezone.from_user_md | true | USER.md 时区行参与唯一时区 | false：只按 `[schedule] timezone` 或本机时区 |
| timezone.prompt_label_zh / _en | 时区： / Timezone: | 提示词让模型写的行首，解析一定认 | 改了提示词和解析一起变 |
| timezone.user_md_labels | 时区：、时区:、Timezone:、Time zone: | 额外也认的行首 | |
| timezone.aliases | 北京时间、上海、温哥华、Tokyo 等 → IANA 名 | 值里没有 IANA 名和 UTC 偏移时按子串查 | 只收常见城市；不在表里的说法当没写，回退到配置 |
| injection.external_tools | browser.search、browser.open | 结果按外部内容包的工具 | 新加的抓取类工具要登记，否则不包；加 `chat.read_messages` 会把本人历史也当外部，不建议 |
| injection.external_exec_patterns | `connectors/<id>/bin/`、`cd …connectors`、`bin/<名>` | pam.exec 命令命中时按“连接器”包（cwd 在 connectors/ 下也算，不用正则） | `bin/x` 这一条只认命令开头或 `;&|(` 后面，`/usr/bin/x` 不算 |
| injection.external_fetch_patterns | curl/wget 等、`https?://`、requests/urllib/httpx/aiohttp | pam.exec 在抓网页时按“网页”包 | 命中面偏宽：命令里只是带个 URL 也会包，只多一层标记，不影响执行 |
| injection.external_paths | uploads/、outputs/downloads/ | 上传和浏览器下载的文件：pam.read / artifact.inspect 读、pam.exec 命令或 cwd 里出现时按“文件”包，带不带结尾斜杠都算 | 用户自己写的上传文件也会被当外部，分不出作者时按保守处理 |
| injection.external_device_commands | clipboard.get、calendar.list、fs.read、fs.list、system.run | device.invoke 这些命令按外部内容包 | contacts.search、location.get 是用户自己的数据，不包 |
| injection.source_labels | 搜索、网页、浏览器任务、连接器、文件、设备 | 标记里的来源标签（中英文实例同一套） | |
| injection.external_open / user_context_open / marker_end / source_prefix | 外部内容 / 用户资料 / 结束 / 来源： | 标记文字；清洗按这里的词认伪造标记，默认词也一直认；injection 两个块的说明也从这里渲染 | 改了提示词里的说明跟着变 |
| injection.browser_summary_max_chars | 8000 | 浏览器任务摘要先截到这么长再包 | |
| injection.marker_id_bytes | 4 | 随机 id 字节数（hex 长度翻倍） | 2–16 |
| injection.user_context_marker | true | 常驻文件、记忆命中、主动消息偏好包用户资料标记 | false：只清洗不包 |
| injection.special_tokens | Qwen/ChatML 三个 + `<tool_call>` `</tool_call>` | 外部内容和用户资料里要换掉的串 | 换模型时按它的模板补 |
| injection.special_token_patterns | ChatML 三个 token 和 `<tool_call>`、`<tool_response>`、`<think>` 的变体（带空格、缺竖线），忽略大小写 | 正则，补 special_tokens 精确写法之外的变体 | 伪造标记只有一个尖括号或缺收尾 `>` 时，要带 `id=` / `来源=` 才换，书名号《用户资料》不动 |
| injection.token_replacement_zh / _en | [已移除的特殊标记] / [removed special token] | 替换词 | |
| secrets.redact | true | 遮盖开关 | false：工具输出里出现的 token 原样入库并每轮回放 |
| secrets.min_len | 8 | 短于这个长度的值不按子串遮（太短会误伤普通文字）；连接器密码 4 字到这个长度之间按整词遮 | 最小 4 |
| secrets.env_names | TAVILY_API_KEY | 从这些环境变量取值登记；名字命中 key_patterns 的环境变量也登记 | provider token 文件、connectors.toml 的各密码文件、MCP 的 password_file: 总会登记 |
| secrets.mask_zh / mask_en | [已隐藏] / [hidden] | 遮盖词；用户在工具活动里能看到的只有这个词 | |
| secrets.file_patterns / key_patterns | 见文件 | 渲染进 `safety.privacy` 的密钥清单 | 改清单不用改 prompt |
| crisis.hotline_zh / hotline_en | 空 | 自伤危机时给的热线号码（待用户定，规格 U2） | 空：不报号码、不编号码；填之前先核实 |
| crisis.line_zh / line_en | 可以给他这个热线：{number}。 | 有号码时拼进底线块的话 | 必须带 {number} |
| browser.hard_stops | true | 浏览器 agent 系统提示接底线块 | false：浏览器 agent 没有底线 |
| browser.anti_phishing | true | 浏览器 agent 系统提示接防钓鱼后台版（S-IJ-14） | false：浏览器 agent 填表前不核对域名 |

## 来源
- 其他产品（闭源）：grok bot（用户可控文本转义系统标签、密钥值不进上下文、跨天提醒）；千问Go 复刻（密码验证码由用户接管）；芙崽（时区错乱、人设骂人的反例）；Tolan（危机转介，只取转介）。
- 开源：OpenClaw @ `c8a27378`（MIT，Copyright (c) 2026 OpenClaw Foundation）`src/security/external-content.ts`（随机 id 包装、标记折叠表、特殊 token 清洗）、`src/logging/secret-redaction-registry.ts`（登记精确值再替换），思路与常量表用 Python 重写，许可证全文见仓库根 `THIRD_PARTY_NOTICES.md`；hermes（MIT）`SECURITY.md` 的判断写进局限；moltis 档案的遮盖局限写进局限。
- 自定：S-HS-8 危机一条、S-HS-9 不进 pipeline_step、S-IJ-11 不做分类器、S-IJ-12 管线步骤不变、S-LI-8 不做搜索 vertical、S-TM-9 时区存在 USER.md、S-TM-11 设备时间只在消息来自另一个时区的设备时补（所在地已跟着设备走，R3-29）、S-IJ-14 防钓鱼措辞。

## 怎么改
改提示词：`~/.pam/design/blocks/shared/<文件>.md`、`~/.pam/design/blocks/user_chat/<文件>.md`、`~/.pam/design/blocks/turn_directives/diligence_reminder.md`，整份替换；改参数：`~/.pam/design/policies/safety.toml` 只写要改的键。用 `pam design where safety.hard_stops` 确认生效来源。下一轮对话起生效，不用重启。

## 局限
- 标记、提示和遮盖是减少误用的措施，不是隔离。真正的边界是操作系统和审批卡（hermes `SECURITY.md`）。`pam.exec` 除了命中危险命令清单的，不弹审批、能跑任意命令，模型被说服时能绕过提示层规则；收紧 exec 归 B:tools-subagent-prompts 和部署。
- 遮盖只认精确值（含 JSON 转义形式）和 `SECRET_PATTERNS` 里的格式，`printenv | base64` 一类变形、没有固定前缀又没写成 `KEY=…` 的裸串都挡不住。流式遮盖按“尾部一串字母数字符号”扣留，跨行的私钥块只在整段入库时遮，流式时可能先露出一段。
- pam.exec 的子进程环境是白名单（PATH、HOME、LANG、PAM_WORKSPACE 加连接器变量，`procs.env`），`TAVILY_API_KEY` 不在里面，printenv 拿不到；但没有沙箱，HOME 只是改指向工作区，绝对路径照样能读，provider 的 token 文件、`connectors.toml`、各 password_file 都能 cat 出来。这些值只能靠精确值遮盖这一层挡住，不进回复以外的地方；workspace 块只说“工作区以外的文件不是你的”，不说碰不到。
- 连接器凭据不进 exec 沙箱，由 Core 在沙箱外代调（`connector_proxy.py`）：Linux 的 bwrap 用 tmpfs 盖住数据目录和 `~/.pam`，`connectors.toml` 和各 password_file 不放回，同一行拼 `cat <password_file>` 读到的是空目录。沙箱里的连接器命令只是薄客户端（内置的 `connectors/<id>/bin/<id>` 自带，自建的用 `pam-connector <id> <子命令>`），经 `127.0.0.1` 回环把子命令和参数交给 Core；Core 以 argv 方式（不经 shell）跑，只交回 stdout / stderr，交回前按密码原值再遮一遍，日志只记连接器 id 和子命令。
  - 跑哪份程序：内置连接器跑包内种子（工作区那份模型改得了，不在沙箱外跑）；自建连接器跑用户确认过的那份——用户在设置里点连接或检查时记下程序文件的 sha256 和 `connector.yaml` 的 `read_commands`（kv `connector.pin:<id>`；也可以在 `connectors.toml` 该节写 `program_sha256` / `read_commands`），代调时读一次工作区文件算哈希，对不上就拒，对上了把这份字节写进数据目录的私有副本再跑，跑的是哈希过的字节，中途换文件换不到。确认之后改 `connector.yaml` 的 `read_commands` 不算数。模型不能自己记哈希：设置以外的检查（灵感前置条件等）不记、也不跑没确认过的程序。
  - 读写分开：`status` 和确认时记下的 `read_commands` 直接跑；其余子命令算写，按连接器卡走 sentinel（`connector.<id>.<子命令>`，卡上 channel=connector，可放权到这个连接器，同 MCP 连接器）。代调凭证 `PAM_CONNECTOR_TOKEN` 一次 exec 一个，带着这次 exec 的会话，进程结束即作废；没有会话的（CLI 等）写类一律拒；批准时那次 exec 已经结束也不跑。
  - 局限：只哈希程序本身那一个文件，程序自己再去读工作区里的其他文件（库、配置）不在保护范围内；用户在设置里点检查就等于确认当时工作区里的那份。macOS 的 sandbox-exec 允许读文件，那边挡 cat 的仍只有精确值遮盖。
- 日记里的密码只按显式写法找（“密码是 X”，值要带数字或符号），没说“密码”二字直接贴出来的串靠提示词那一条。
- 不跑分类器：参考产品 在 browser 通道靠 PolicyGuard 把注入召回从 36.6% 调到 54.5%，说明光靠模型判断漏得多，我们没有这一层。
- 外部来源靠工具名、命令正则和路径前缀判断，新加的抓取类工具要登记进 `external_tools`；pam.exec 用其他写法抓网页（比如自己写的脚本文件）认不出来。
- 本文件只落实 F30、F31 在 safety 领域的部分；FEEDBACK 里两条的范围是 B 全部模块，其他领域由各自负责的会话做。
- 时间标签按所在地时区（R3-29）：跟着最近在用的设备，手机在线以手机为准；Mac 和手机设成不同时区时，所在地按手机，Mac 上发的消息标签后补设备时间。设备都没报过时区时才按 USER.md 的时区行。
