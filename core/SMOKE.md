# 真实冒烟记录

## 2026-10-29 10:29–11:10：管线质量四项（只用 主服务器 Qwen3.8-Flash，前后对比）

- 脚本：新增 `scripts/pipeline_quality_live.sh`，每次用新的临时 PAM_HOME，先做 init、种子对话（海鲜过敏、下周三去杭州出差、周一提醒订票）、建目标「三个月跑完半马」和一次记忆整理，然后按 `PQ_ONLY` 跑 feed / skills / ideas / research / proactive，打印 judge 去留、提案语言、执行步数、推送去向。改前的代码用只读 worktree（`origin/claude/mvp-fixes` 5e85957）跑，改后的用本分支跑。目录：改前 `/tmp/pam-pq-before-{en,zh}`，改后 `/tmp/pam-pq-after-{en,zh,en2}`。
- skills 场景先往库里插 3 条同形状的定时任务失败记录（"达到 12 步上限：web_search 同一查询调了 7 次"）作证据。research 场景固定一张需要联网的点子：「对比三份公开的 12 周半马训练计划」，要求每份附来源链接、写成产物。
- 中途 Qwen 隧道断过一次（改前 zh 的 research 第一次报 `ConnectError`），隔几秒重跑恢复正常。

| 项 | 改前 | 改后 |
|---|---|---|
| 1 feed judge | zh：writer 交 6 条，judge 6 条全判 `fresh=false` 要求 fix（理由是"表述接近原文摘要""属于推断"），整期都走了一遍 repair。en：5 条里 drop 2 条，其中一条理由是 "direct summary of the source"。10-28 那次 en 是 6 条全被 drop | zh：5 条判为 4 keep、1 fix（fix 那条是"致歉"细节在材料里找不到，确实有问题），发出 5 条。en：4 条判为 2 keep、2 fix，发出 4 条。两次都没走到全拒保底，保底路径由 pytest 覆盖 |
| 2 skill 审计语言 | zh：finding 混着英文查询原文，提案没过审，outcome 却记成 `no_change`（代码 bug）。en：全英文 | zh：finding、rationale、SKILL.md 正文都是中文，经一次修复后发布 `daily_agent_news_briefing`（标题「每日 AI agent 新闻简报」），固定小节标题保持英文原样。en：全英文，发布 1 份 |
| 3 点子执行步数 | zh、en 都用满 12 步（`hit_cap=True`），**没写出最终回答**，build_status 却记成 complete。zh 是 5 次 search 加 7 次 open（同一个 runningwarehouse URL 只改 max_chars 打开了两次），en 是 3 次 search 加 6 次 open（marathonhandbook 打开两次） | zh：11 步，3 次 search、5 次 open，出了产物和推荐。en：11 步，交付对比表；用最终代码再跑一次是 10 步、9 次调用。三次都在上限前给出最终回答 |
| 4 主动推送 | en：compose 选了 2 条，**都被代码判为"已过期"**，原因是 research 把 useful_until 写成 `2024-11-04`、`2024-12-31`（提示里没有当前日期）。zh：投递 1 条（半马训练追踪表），另一条被投递回合判 nothing_to_do | en 新目录（en2）：useful_until 变成 `2026-11-04T18:00`，投递 1 条（杭州出差的无海鲜餐饮清单）。zh：投递 1 条（简报任务连续失败及修复方案），另一条因提醒已建好被判 nothing_to_do。en 旧目录（含插入的失败记录）：2 条进了投递回合，都被主 agent 判 nothing_to_do，理由是提醒已建好、失败任务的内部情况用户没问过，两条理由都成立，不是阈值问题 |

改动（每项单独提交）：
1. `steps/feed_judge.md`：转述新闻事实算 fresh；drop 只能用于 ungrounded / off_brief / copied 三种情况，并加 1–5 分评分。代码：judge 判 copied 时，用正文 8 字片段在所引材料里的重合度核对，低于 0.5 改回 keep。全部被拒时按（有据优先、评分高优先）保留 2 条，verify_hint 写明"没过审稿，请对照来源核实"（按 locale 输出）。
2. `lang_instruction` 的覆盖范围扩到发现、理由和写出的文档正文，并说明 id、枚举、固定标题保持原样。`skill_audit` / `skill_repair` 提示写明输出语言。`_shape` 按汉字比例检查 finding、rationale、markdown、description，语言不对就送去修复，修完仍不对就不发布。有提案但全部没通过时，outcome 记为 `none_passed`。
3. `agent.StepBudget`：本轮里同参数的只读工具调用（搜索词归一化，URL 去掉片段和尾部斜杠，max_results / max_chars 不计入）不再执行，直接回放上次结果。第 5 步起，或剩 3 步时，附一条不入库的摘要，列出已做过的查询并给出剩余步数；剩 3 步时要求停止研究、开始交付。最后一步不提供工具，逼它写出回答。`idea_execute.md` 要求先规划 2–4 次搜索，每个来源只开一次。只有 turn 状态为 done 时，点子才记为 complete。上限 12 没动。
4. research / compose 提示里加入当前日期。useful_until 早于现在超过 24 小时的，视为日期写错，不按过期处理。compose 一条都没发、又没给 high 机会写 drop / revisit 理由时，补发一条 heads_up。compose 提示要求：准备好的帮助用户还没有就发，没发的每个 key 都要写明理由。

观察到、未处理：
- classify 有时把候选 id 交成 `idea_…`，而不是 `item:N`，于是全部落到默认的 high。这不影响投递，只是紧急度没用上。
- feed 全拒保底这次的真实运行没有触发，只有 pytest 覆盖。
- pytest：`217 passed`，新增 `tests/test_pipeline_quality.py`。

## 2026-10-28 16:48–16:51：英文模式（`[locale] language = "en"`，只用 主服务器 Qwen3.8-Flash）

- 数据目录 `/tmp/pam-smoke-en`：先 `pam init`，再把 config.toml 里的 `language` 改成 `"en"`。feed brief 故意用中文写（"AI agent 与个人助理领域的新进展"），用来确认产出语言跟的是设置，而不是提示词或 brief 的语言。
- `pam chat "What can you help me with?"`：回复全部是英文，开头为 "Hi! I'm Familiar ✨ — here's what I can do for you:"，后面分 Everyday assistance / Proactive stuff / Your memory / Hands-on tasks 四节，结尾问 "What would you like to start with?"。memory_search 的 queries 中英各有。
- `pam feed generate` 第 1 次（`wf_3b9a1af7cdb7`）：taste_summary、plan、write_edition、judge 四个模型步骤的输出都是英文。writer 交了 6 条 unit，例如 "OpenAI launches always-on personal assistant 'Dots'"、"SAP unveils 1,000 AI agents at TechEd 2026"、"Meta open-sources 'Thin Orchestrator' for reliability"。judge 以 "near-verbatim summary of source" 为由把 6 条全部 drop，这一期 0 条。这是 judge 偏严，跟语言无关，本次没处理。
- 第 2 次（`wf_ec61c6809006`，约 55 秒）：6 条 unit 入库，期名 "AI Agent & Personal Assistant Developments — Oct 28, 2026"。标题例如 "Microsoft's consolidation marks a turning point for agent frameworks"、"Apple apps now let AI agents edit documents via MCP"、"OpenAI's Dots brings always-on work assistance to Pro users"。body、why_did_i_see_this、verify_hint 都是英文。
- `/status` 返回英文："Session main (main, layout user_chat): 4 messages in context, …"。
- usage 按模型统计只有 `qwen3.8-flash-next-gyro-gyro-s`，共 10 条。pytest `145 passed`，其中新增 `tests/test_locale.py` 9 个用例。
- 观察到、未处理：`pam feed show` 这类 CLI 调试输出的标签（"为什么推给我""需核验""来源"）仍是中文，它们属于开发者用的 CLI，不是给用户看的产出。

## 2026-10-28 15:40–16:28：全部管线只用 主服务器 Qwen3.8-Flash（不碰 opus）

- 探测（只读 curl 到 18792）：上游是 llama.cpp 系（响应带 `timings`/`draft_n`）。`response_format: json_schema` 按语法强制，故意让模型交裸列表，它照样交出合规对象。`anyOf`/`enum`、流式、历史里带 tool 消息都能用。`json_object` 也能用。`tool_choice` 指名 `finish_step` 也生效。
- 改法：Qwen 走 `structured_output = json_schema`。研究工具轮用 `tool_choice=required`；研究完或没有研究工具时，单独发一次带 `response_format=json_schema` 的请求交结果（no_change 用 anyOf 二选一）。系统提示里给完整的示例形状。解析容错覆盖裸列表、代码块、前后带话、`<function=…>` / `<tool_call>` 伪调用；伪调用只执行本步允许的研究工具。解析后仍按 schema 校验，不过就带错误修一次。默认 `fallback = [Qwen]`，用 `retry_temperature=0.2` 从头重做；opus 只作为配置里的可选项。
- 首轮 `/tmp/pam-smoke-q`：第 9 步 dream 崩了。原因是 Strata 偶发返回 `structured_output_failed`（流内 error），传输层还重试了 3 次。修法：这个错误码记成 422，不再重试；管线收到后去掉 response_format 再要一次 JSON，结果宽松解析。同一轮还有 2 次 retry_fallback（relationships/verify_pages、alignment/reflect），都由 Qwen 重做后通过。另外发现关系页写了 0 页：主聊天 agent 直接写了 `memory/people/李明.md`，writer 沿用了这个不合规的 slug。修法：名单里标出不合规的 slug，writer 换成合规 slug，同 display_name 的视为改名并删掉旧文件。
- 正式轮：`SMOKE_DIR=/tmp/pam-smoke-q2 scripts/smoke_live.sh` 从头跑，`SMOKE OK 16:20:53`；再用 `SMOKE_FROM=9` 续跑，`SMOKE OK 16:27:58`。续跑后目标「三个月跑完半马」仍只有 1 个，原脚本里 `goals list | grep -q` 在 pipefail 下会 BrokenPipe 误判，改为先存变量再 grep。脚本末尾新增一张逐步表，列出 workflow_steps 的模型和状态，查到 opus 就判失败。
- 结果：两次运行的 `usage` 按模型都只有 `qwen3.8-flash-next-gyro-gyro-s`（98 条，续跑累计 137 条），没有 opus。模型步骤按管线统计如下，全部是首次就通过：

| 管线 | 模型步骤（实际模型均为 Qwen） | 重试 | 结果 |
|---|---|---|---|
| feed | taste_summary, plan, write_edition, judge | 0 | 1 期，unit 带来源/why/beat/stake_type |
| ideas | plan, draft_0..2, verify_ideas | 0 | 3 张卡，lane、契约、四轴自评齐全 |
| 记忆整理 | extract, verify_claims, reconcile, review | 0 | `applied`：新记忆 1 条，MEMORY.md 改 1 处 |
| 主动推送 | classify, research, compose | 0 | `no_messages`：3 项都被 silenced，各带理由（如"海鲜过敏已沉淀为静态事实，无餐饮场景"） |
| 关系页 | pages, verify_pages（两读都 pass） | 0 | `updated`：写出 `memory/people/li-ming.md`；续跑时更新同一页 |
| dream | reflect, verify_reflect, repair_plan, verify_repair（续跑再 4 步） | 0 | `persisted`：synthesis 9 条，open threads 2；check_grounding 丢掉 6 条无出处项 |
| studying | study, write_brief, verify_brief, infer_leads, verify_leads | 0 | 笔记 1、简报 1（「半马训练周期与你的计划吻合，但比赛日期需要确认」，引 Runners World 等），线索 2 判 1 留 |
| skill 审计 | audit, verify_proposals, repair_proposals | 0 | 提案 1 被 judge 判 fail，修复后仍未发布；续跑 `no_change` |

观察到、未处理：
- 续跑时主聊天调 `pam.read` 用了 `file_path` 参数，报 `KeyError: 'path'`，模型自己改用别的工具。这是主聊天的问题，不在本次范围。
- skill 审计的提案 finding 是英文写的，study note 的提示里已要求正文用中文。
- 中途出现的 `structured_output_failed` 来自上游，已有降级路径，具体诱因没查。

## 2026-10-28 14:22–15:13：第二轮新管线 + 连接器

- 命令：`SMOKE_DIR=/tmp/pam-smoke-r2 scripts/smoke_live.sh`（新增第 9 步）。中途中断过三次，每次都用 `SMOKE_FROM=7/9` 从中断处续跑：
  1. 第 7 步 `proactive/research`：Qwen 把唯一的数组字段交成了裸列表。修法：`pipeline.wrap_bare_list`。
  2. 同一步 Qwen 没调 `finish_step`，导致主动推送整次崩溃。修法：research 失败时记 `research_failed` 后结束，不再抛异常。
  3. 第 9 步 `relationships/pages`：Qwen 在长提示加多工具的情况下吐出伪造的工具调用文本（`<function=AskUserQuestion>`），修复也没救回来。修法：同一步两次都交不对时，换 `fallback`（claude-opus-5.5）从头再做一次，并记一行 `retry_fallback`。
- 模型：主服务器 Qwen 隧道这次连得上，主聊天和不少步骤真的是 Qwen 出的字（`write_brief`、`rank` 等）。新管线里的大多数 writer/judge 步骤是 Qwen 先交错、再走 fallback 完成的，下表步骤列里能看到。
- 结果：`SMOKE OK 15:13:44`，pytest `110 passed`（含并行任务的浏览器测试）。relay token 和 owner 口令在数据目录与仓库里 grep 都是 0 命中。

| 步骤 | 实际输出摘要 |
|---|---|
| 7 主动推送 | `outcome=delivered`：补发周末西湖路线卡（按海鲜过敏标了要避开的菜），问"半日还是一日、淡水鱼能不能吃" |
| 8 网关 | `WS SMOKE OK` |
| 9a 连接器 | `connectors list` 列出 caldav_calendar、imap_mail（都是"未配置"）；两个 `status` 都返回 `{"status": "not_configured", "need": [...]}`，没有打印凭据。没有真实 IMAP/CalDAV 账号，所以真实连通**没验证** |
| 9b 关系页 | `relationships run` → `outcome=updated 写了 1 页`。步骤：window, evidence_branch, roster, pages(qwen→retry_fallback→opus ok), verify_pages_code, verify_pages(→opus ok), apply_pages, rank_branch, rank。写出 `memory/people/li-ming.md`，含 6 个固定节，`rank: 1`。关系写的是"用户的室友（2026-10-28 用户亲口说「我室友李明」）"；Open threads 一条 `- [ ] 下周六和李明打羽毛球（日期 11/07 是助理推算的，用户原话只说「下周六」）`。INDEX.md 头部已注入主聊天 |
| 9c 夜间复盘 | `dream run` → `outcome=persisted synthesis 8 条，open threads 2`。步骤：observe, reflect, check_grounding, verify_reflect, repair_plan, verify_repair, persist（模型步骤都是 Qwen 失败后由 opus 完成）。synthesis 四节都有内容，比如"默认回复要短：能一两句说清就不要分点展开（msg:msg_fd4b5eaae5e4, …）"、"他对海鲜过敏，凡是吃饭建议都要直接排除海鲜（MEMORY.md#0）"。两条修复线索：一条是"用户三次要求短一点而助理又发了长路线卡"，计划"今后默认回复控制在一到三句"；另一条是每日简报撞了 12 步上限。`dreams/2026-10-28.md` 是第一人称："「短一点」他说了三遍，我中间还发了一大段西湖路线，等于没听进去。" |
| 9d 夜间学习 | `studying --force` 学了 3 个目标（同名"三个月跑完半马"，因为续跑时 `goals create` 执行了 3 次）。写了 3 份 study note、1 封 Letter：「半马备赛时间只有约8周,12月比赛报名快截止了」，引用 Road Runner Sports 的 8 周计划链接。另外两个判 no_material_change，下次复习分别在 10-31 和 11-04。leads 交 no_change。`STUDYING.md` 已生成 |
| 9e Skill 审计 | `skills audit --force` → `outcome=no_change 提案 0`。理由："定时任务 run_5fc352598d43 成功没有错误，subagents 与 tool_errors 都是空的，已发布改动的度量为空" |

观察到、未处理：
- 新管线的长提示加多工具在 Qwen3.8-Flash 上基本交不出合规结果，几乎每个模型步骤都靠 fallback。想让 Qwen 真跑通，要么缩短这些步骤的提示，要么给这几个角色在 `[models]` 里直接配强模型。
- 冒烟脚本续跑时会重复执行 `goals create`，导致目标重名。
- 主动推送的 research 在 Qwen 上仍可能交不出（现在会降级为 research_failed，下次再评）。

## 2026-10-27 22:22–22:57：审批收敛 + Qwen provider + 网关 `pam serve`

- 命令：`SMOKE_DIR=/tmp/pam-smoke-gw scripts/smoke_live.sh`。第 8 步第一次失败是脚本的问题：检查 `GET /` 时 grep 的是 "pam"，但仓库 `web/dist` 已有前端，标题是 Familiar。改成检查 `<html` 后用 `SMOKE_FROM=8` 重跑，通过。
- 模型：默认 `qwen3.8-flash-next-gyro-gyro-s`，`enable_thinking=false`。这次 Qwen 没跑通：隧道 `127.0.0.1:18792` 连不上（ConnectError），relay 上同名模型回 `502 Connection refused`。全部调用都走 fallback `claude-opus-5.5`（relay），也就是说 **Qwen 实际出字这次没验证**；enable_thinking 参数与 reasoning_content 兼容只有 pytest 覆盖。
- 结果：`SMOKE OK`；pytest `77 passed`。relay token、owner 口令、access/refresh 令牌都 grep 过数据目录、日志和仓库，没有命中。

| 步骤 | 实际输出摘要 |
|---|---|
| 0 doctor | `provider 主服务器-qwen-tunnel … 连不上（ConnectError）`；`provider model-relay … /models HTTP 200`；`probe qwen3.8-flash-next-gyro-gyro-s: FAIL`（relay 502 Connection refused）；`probe claude-opus-5.5: OK 1.4s 回答='42 via model-relay'` |
| 1 对话 | 主聊天、旁聊、`/status` 都正常。记事那一轮里，agent 用 `pam.write` 写了 MEMORY.md（海鲜过敏、11-04 出差），又用 `cron.add` 建了 `runonce@2026-11-02T09:00` 提醒，**都没弹审批** |
| 1d 选项 | `pam.create_options` 产出 `delta.presentation`（option），CLI 渲染出 3 个选项，`options pick` 选中后继续对话 |
| 2 定时任务 | `job_f4a78f3576bf daily@09:00`；手动 run 结果是 `run_743d6f8ec5d3 succeeded`，主聊天里出现结果消息，同时发了 `bot_message` |
| 3 Feed | 1 期 5 帖，带来源、beat、stake_type；react、seen、discuss 都通过 |
| 4 Ideas | 3 张卡，lane 和四轴自评齐全，judge 和 persist 都 ok。`ideas do` 直接执行不审批，做了十几次搜索，达到 12 步上限停下 |
| 5 审批 | `message.send` 阻塞成 `apr_b7d92da64589 pending`。另一个进程做 `allow_once` 并改写正文，最后 outbox 为 `queued -> test@example.com [冒烟测试] 这是一条测试消息（审批时改写）`，没有真发；回复里说明了正文被改写。整次冒烟只有这一条审批 |
| 6 记忆整理 | `wf_f27e160df3cc` 9 步全部 ok，`outcome=edits_rejected`：3 条 claim 进了日记，MEMORY.md 没改（审查没放行行级编辑） |
| 7 主动推送 | 投递了一条消息：补上没写完的环西湖简报（letter 卡 + option 卡），并问出差从哪出发 |
| 8 网关 | `pam serve --port 18810`；`/v1/health` 返回 `{"ok":true,"core_id":"local","seq":326}`；`GET /` 返回 `<title>Familiar</title>`。`ws_smoke.py`：登录 → `hello_ok seq=326` → ping/pong → `chat.stream` → `delta.turn_done status=done 11.6s`，回复“我是 参考产品 ✨，跑在你自己电脑上的私人助理…”→ `feed.list editions=1 units=5` → `ideas.list ideas=2` → `core.status chat=qwen3.8-flash-next-gyro-gyro-s relay_ok=True` → 用 `last_seq=327` 重连，补推 7 条（328…334），无重复 → `WS SMOKE OK`；SIGINT 后退出 |
| 事件 | `delta.tool_started 74 / tool_completed 74 / message_start 45 / turn_done 14 / presentation 6, bot_message 3, approval.requested 1, tasks.updated 13, feed.updated 5, ideas.updated 4` |

观察到、未处理：
- 点子执行容易用满 12 步（这次一半以上是网页搜索），简报被下一次主动推送补完。没有调 `max_steps`。

## 2026-10-27 17:38–17:57：首轮（relay + claude-opus-5.5）

- `scripts/smoke_live.sh` 跑出 `SMOKE OK`（数据目录 `/tmp/pam-smoke-1`），五个场景：对话、定时任务、Feed、Ideas、审批，pytest 43 passed。
- 当时修掉了两个问题：一是 send_message 在审批时改写正文后，回复里没回显最终正文；二是 Feed 的 verify_hint 里漏出了候选 id。
- relay 会把英文元叙述句混进正文。这个问题后来在 llm 层用 `MetaFilter` 过滤了。
