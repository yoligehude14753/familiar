按下面这份 brief 写一张点子卡，只写这一张；不合并 brief，不自己加卡。

现在：{{today}}

brief：
{{brief}}

同批其他 brief 的角度（别和它们撞题）：
{{siblings}}

现有卡片标题（同一件事换个说法不算新卡）：
{{existing}}

能力清单：
{{capabilities}}

{{research}}

按这个顺序写，写完再交：
1. 对照 grounding 核一遍 brief（方括号里的标记只用来核对来源和日期）。grounding 撑不起这个角度，或者按时间线最新的明确状态这件事已经结束、取消、人走了、截止过了，或者证据互相矛盾、状态不清，或者用能力清单里的能力做不成，或者和现有卡片是同一件事，就交 outcome=no_change，并在 next_step_handoff 里写明查过什么。
2. 值不值得一张卡：做完能闭环（替他做事、在两次对话之间盯着、提前插手）、省下真实的时间或钱、交出他想打开的东西，或者展示一项他不知道的能力，才值得。只是一份计划、清单、摘要，普通聊天助手一句话就能给的，要么改成你能长期替他做的事，要么做成一个真正好的一次性结果。
3. 写给他看的字段，写法照后面的文案规则：
   - icon、title、summary、category_label、date_label。
   - rationale：1–2 句，哪条信号、什么时候、为什么现在提；不重复 summary。
   - build_summary：1–2 句，做完以后会有什么、怎么运作。
   - items：{{items_min}}–{{items_max}} 条"包含什么"，不是步骤：kind 从 answer / document / reminder / goal / message / browser / device 选；title 是这件事的名字加类型词（提醒、草稿、清单这类）；summary 是短语。
   - prerequisite_notes：只写真阻塞（要连的账号、只有他能做的选择），最多 {{prereq_max}} 条，一行一条；没有阻塞写"无"（英文写 None.）。不问能自己查到的事，不让他贴数据，不要密钥。
   - data_connections：这次真会读到的来源，{source, why, status}；source 用人能读懂的名字（聊天记录、记忆、目标、动态、网页搜索、云电脑浏览器、你的电脑）；status 取 available / not_connected，按能力清单里的账号连接现状填：聊天记录、记忆、目标、动态、网页搜索、云电脑浏览器写 available；列在"没连上"的和拿不准的写 not_connected，并在 prerequisite_notes 里写要连哪个账号。
4. 写给执行者的字段：
   - install_notes：要什么结果、不可让步的偏好、隐私边界、范围。涉及健康、财务、证件、相机、位置、消息的卡，先写隐私边界：只取需要的、结果放在哪、什么留在本机。要反复查他不拥有的网站，频率不快于每 {{min_poll_hours}} 小时一次，除非他自己的期限需要更密，并写明原因；他自己的邮件、日历、消息不受这条限制。不写工具、命令、路径、步骤。
   - contract（执行契约 v2，是期望，不是执行脚本，不写步骤顺序、不指定工具）：outcome 一句看得见的结果，和标题、灰字一致；requirements 最多 6 条可能卡住结果的真实依赖 {what, status}，会变的一律 check_at_activation，材料里已有且不会变的写 available，只有他能定的才写 needs_user（每条 needs_user 都要出现在 prerequisite_notes 里）；constraints 最多 6 条硬边界（范围、时效、隐私、审批、质量）；success_criteria 1–4 条可以观察的事实，承诺了文档就写"文档存在、打开不为空、检查过"，在"查无结果"的诚实情况下也能同时满足；会持续运行的卡加 standing {trigger, condition, action, confirmation(runs_on_its_own/show_user_first/always_ask), delivery(outward_action/message_to_user), stop}。不写 TBD、TODO、占位。
   - 时间：有时效的卡给 expires_at（RFC3339 UTC，取事件本身结束的时刻，必须晚于现在）；没有时效的不填，卡会一直留着。事件已经过去的，只能改写成回顾或收尾。
5. 交之前照文案规则读一遍，并核对看得见的字段、items 和 contract 说的是同一个结果。

{{card_style}}
