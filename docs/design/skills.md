# skills：可复用的做法（skill）与连接器的决策树、自带 skill 的升级与修订、每日审计

规格 内部规格文档（未随仓库发布） 第 2、4 节列了技能部分的结论和现状问题（P-S1..P-S10），技能规则那一节在规格文件里没写完（文件在人物关系第 5 节之后截断）。下面的 R-SK-xx 按规格第 2、3、4 节已经点到的编号和要点补全，编号与规格里引用的一致（R-SK-03、10、11、12、15、19、21）；规格没给出写法的，按“自定”标出。

## 它干什么
- 主聊天、旁聊、子 agent、定时 worker 的系统提示里有一段决策树：先看常驻列表，合适就读那份 SKILL.md 照做；都不合适就 `pam.skill_search`；还没有就自己做，做成了存成 skill。服务类需求先找连接器。
- 常驻列表只放 `include_in_prompt: true` 的短描述，有字符预算；列表标出每条的来源（自带、学到的、修订）。
- 自带 skill 随版本升级整份替换，会话不能直接改；要纠正就另写一份 `amends` 修订。学到的 skill 被用户让助理改过，就归用户，审计不再覆盖。
- 每天的 skill 审计看运行证据（失败按形状聚合、失败子 agent 的最后几步、skill 被读次数、失效引用、待复核的修订），最多提三个带度量计划的改动；度量按声明的 proxy 计数。

## 规则
| 编号 | 规则 | 落点 | 出处 |
|---|---|---|---|
| R-SK-01 | 不在列表里不代表没有；不要因为 browser.search 能搜就跳过 skill | skills.skills_connectors | 参考产品 workflow_skills.md 改写 |
| R-SK-02 | 用户只说结果、问“能连 X 吗”“你能做什么”时去 connector_search；文档存在不代表已连上 | skills.skills_connectors | 参考产品 connectors.md 改写 |
| R-SK-03 | 按任务目标和有区分度的词搜；动手前最多先读一个；路径不编 | skills.skills_connectors | OpenClaw system-prompt-skills.ts 翻译改写（MIT） |
| R-SK-04 | 相对路径以工作区根为准；怎么认出来源；amends 和它修订的那份一起读，冲突照修订 | skills.skills_connectors | 自定（链接基准）+ 参考产品 H1/H6（amendment 与 base 一起列）改写 |
| R-SK-05 | 自带 skill 按种子哈希清单 `skills/.seeds.json` 自动升级；工作区副本和上次装的对不上时，先挪到 `skills/_local/<名>-<哈希>/` 再替换 | skills.py `seed_tree(upgrade=True)` | 参考产品 H6（系统 skill 只读、部署替换）改写，哈希清单自定 |
| R-SK-06 | 会话写 `skills/<自带>/**`、`skills/.seeds.json` 一律拒绝，提示写 amends | builtin_tools._guard_write → Skills.guard_write | 参考产品 H6 改写 |
| R-SK-07 | 学到的 skill 被会话改过：`managed` 改 false、加 `edited_by_user: true`，审计不再整份覆盖 | builtin_tools._after_write → Skills.after_write | 自定 |
| R-SK-10 | 常驻列表预算 `prompt_list.budget_chars`；超了先去描述保名字和路径，再用剩下的预算放描述；名字都放不下就只列前几条并提示去搜 | skills.py `prompt_list` | OpenClaw docs/tools/skills.md Token impact 改写；数值参照 Cursor 2%、grok-build 1%，自定 |
| R-SK-11 | 只有 `include_in_prompt: true` 的进常驻列表；参考产品 82 份里 true 38、false 16，新 skill 默认 false，审计改现有的沿用原值 | skills.py、skill_audit._shape、steps/skill_audit.md | 参考产品 H6 + 归档统计 |
| R-SK-12 | skill_search 契约：精确名第一；默认 5、最多 20；返回名字、标题、短描述、路径、来源、amends；`has_more`；命中的有修订时一起带出 | skills.py `find`、muse_tools | OpenClaw docs/tools/skills.md 改写 |
| R-SK-13 | 审计不能做的：不写个人信息、密钥、流水；只改学到的，自带的走 amends，用户写的和被改过的不动；系统提示和参数文件不归它；不把具体失败换成含糊说法；一次成功不改偏好 | skills.audit | 参考产品 SI/skill_improvement/audit.md 改写 |
| R-SK-14 | 写之前先读两三份现有的 SKILL.md 照体例写；改现有的沿用 include_in_prompt | skills.audit、skill_audit._shape | 参考产品 audit.md 改写 |
| R-SK-15 | 退役：度量窗口过了（ended）、审计看 before / after 判断没改善才提；no_signal、undeclared、measuring 不能据此退役。不采纳 OpenClaw“30 天没用就归档”：单用户、低频任务多，没被读不等于没用，读次数只作为证据给审计看 | skills.audit、calibration | 参考产品 H6 改写 + 自定 |
| R-SK-16 | 度量计划必须声明 `proxy_kind`（task_failures / tool_errors / subagent_failures / pipeline_repairs）和 `match`；calibration 按它们在安装前后各一个窗口计数，判 measuring / no_signal / ended（有没有改善由审计看两个数判断）/ undeclared | skill_audit.py `proxy_count`、`calibration` | 参考产品 H6 calibration 改写，枚举与阈值自定 |
| R-SK-17 | 证据：失败按形状聚合（去数字、id、引号里的值）；失败子 agent 附最后几条消息；每个 skill 被 pam.read 读的次数；学到的 skill 引用了已不存在的工具或连接器；修订的 reviewed_revision 和 base 现在的 revision 对不上（待复核，也算新证据） | skill_audit.py `evidence` | 参考产品 SI/skill_improvement/system/pipeline.md load_evidence 改写 |
| R-SK-18 | verify 的 conflict 读法要看相处总结里的偏好和边界、平台约定；每种读法不掺、不因有用而放松 | skills.verify | 参考产品 steps/judge.md 改写 |
| R-SK-19 | 体例上限：description ≤ 160 字（OpenClaw 约 160 字节，中文按字符算），SKILL.md ≤ 40000 字节 | Skills.validate | OpenClaw skill-workshop.md |
| R-SK-20 | 校验只看代码块以外的文字；最后一节必须是 Alternatives；不许表格和“标签：内容”式条目 | Skills.validate | 参考产品 H6 体例 |
| R-SK-21 | 正文和描述里有像密钥、口令的内容就拒绝 | Skills.validate `SECRETS` | OpenClaw skill-workshop.md（critical secret 拒绝写入），形状自定 |
| R-SK-22 | 审计写的 skill 必须带本实例语言的 `ui_title_<lang>` / `ui_summary_<lang>`（技能页只显示这两项）：改现有的没交就沿用原来的；缺了、语言不对或是 snake_case 内部名就进修复 | skill_audit._shape、steps/skill_audit.md | 自定（审查第七期 #5） |

## 组成单元
| id | kind | 文件 | 作用 |
|---|---|---|---|
| skills.skills_connectors | prompt_block | prompts/blocks/shared/skills_connectors.md | 决策树（R-SK-01..04） |
| skills.pipeline | pipeline_prompt | prompts/pipelines/skill_audit.md | 审计管线系统图 |
| skills.audit | pipeline_prompt | prompts/steps/skill_audit.md | 审计（R-SK-13..17） |
| skills.verify | pipeline_prompt | prompts/steps/skill_verify.md | 两种读法（R-SK-18） |
| skills.repair | pipeline_prompt | prompts/steps/skill_repair.md | 唯一一次修复 |
| skills.policy | policy | prompts/policies/skills.toml | 可调参数，见下 |

代码：`core/src/pam/tools/skills/skills.py`、`skill_audit.py`、`tools/skills/`（`pam.skill_search`、写入保护和改后转非托管；原 `muse_tools.py` / `builtin_tools.py`）、`muse_rpc.py`（`skills.list`）。自带 skill 的种子在 `core/src/pam/seeds/skills/`，`skill_authoring` 已按本规则更新（改过就会在下次启动时升级到所有工作区）。

## harness skill 清单（自带，第一期）
harness skill 服务某个 Familiar 内置模块，缺了它这个模块做不好（判定和编号见 `<WORKDIR>` §2、`dev-contract-v1.md` §5）。灵感库来的 additional skill 不在这里。种子都在 `core/src/pam/seeds/skills/<名>/`，工具名按契约 §3 的目标名写（S1 改名期间旧名有别名）。H13 朗读随语音后置，H16 子 agent 预设由 S1 做成子 agent 类型，不是 SKILL.md。

| 编号 | skill | 服务模块 | 依赖工具 | 常驻 |
|---|---|---|---|---|
| H1 | goals | 目标 | goal、cron、file、memory | 是 |
| H2 | mail_calendar_digest | 连接器 | mail、calendar、exec、cron、memory | 是 |
| H3 | skill_authoring | skill | file、exec、skill_search、connector_search | 是 |
| H4 | forget | 记忆 | forget、memory | 是 |
| H5 | custom_connector_setup | 连接器 | exec、web_search、web_fetch、connector_search、file | 否 |
| H6 | documents | 产物 | artifact、file、exec | 是 |
| H7 | app_creation | 产物 | artifact（create_app、create_web、edit、inspect、share、publish）、widget | 否 |
| H8 | share_ideas | 点子 | idea、widget | 否 |
| H9 | self_awareness | 陪伴层 | file、memory、skill_search、connector_search、tool_search | 否 |
| H10 | feedback | 设置·报告问题 | feedback | 是 |
| H11 | device_data | 设备 | device、contacts、calendar | 否 |
| H12 | photo_library | 设备 | photos、device | 否 |
| H14 | wide_research | 子 agent、工作流 | subagent、workflow、todo、web_search、web_fetch | 否 |
| H15 | other_chats | 旁聊、共享对话 | chat | 否 |
| H17 | email_management | 连接器 | mail、message | 否 |
| H18 | scheduling | 连接器 | calendar、message、cron、exec | 否 |
| H19 | messaging | 连接器 | sms、message | 否 |

常驻的定法：常驻列表预算 `prompt_list.budget_chars` 2400 字，自带的每条（名字、路径、标签加描述）约 100 到 180 字，还要给学到的 skill 留地方。所以只让每天都可能用、用户又不一定说出关键词的进常驻（目标、晨报、写 skill、忘记、文档、反馈），其余靠 `skill_search` 按需找。改常驻要同时看 `test_skills.py` 的预算用例。

## 参数（policies/skills.toml）
| 键 | 默认值 | 含义 | 改大 / 改小会怎样 |
|---|---|---|---|
| prompt_list.budget_chars | 2400 | 常驻列表字符预算 | 改大：主聊天每轮更长 |
| prompt_list.description_chars | 120 | 每条短描述截断 | — |
| search.default_top_k / max_top_k | 5 / 20 | skill_search 条数 | — |
| search.catalog_top_k | 3 | 灵感库开着时 skill_search 另带几个没装的候选（installed=false） | — |
| install.max_per_turn | 2 | skill_install 一轮最多新装几个 | Auto Skill Hunter `--max-install` 默认 2 |
| seeds.auto_upgrade | true | 自带 skill 自动升级 | false：只补缺，旧工作区拿不到新版 |
| authoring.max_skill_bytes | 40000 | SKILL.md 上限 | — |
| authoring.description_max_chars | 160 | 描述上限 | — |
| audit.evidence_chars | 12000 | 证据 JSON 截断 | 改大：审计提示变长 |
| audit.subagent_tail_messages / tail_chars | 6 / 400 | 失败子 agent 附几条、每条多长 | — |

## 来源
- 其他产品：grok bot（skill 列表只列路径和描述，带 `disable-model-invocation` 的不列）、Cursor / grok-build（列表预算 2% / 1%）、Moltis（变更前 checkpoint，我们工作区是 git 仓库，每次写入 commit，等效，不另做）。today、千问Go、芙崽、陪伴类没有 skill 机制可用。
- 开源：OpenClaw（MIT）三处，见 `core/src/pam/prompts/THIRD_PARTY_NOTICES.md`。
- 自定：种子哈希清单与 `_local` 副本、被改后转非托管、proxy 枚举与判定、列表预算数值、相对路径基准、失效引用检测。

## 怎么改
- 提示：`~/.pam/design/blocks/shared/skills_connectors.md`、`~/.pam/design/steps/skill_audit.md` 等覆盖。参数：`~/.pam/design/policies/skills.toml`。
- 自带 skill 内容：改 `core/src/pam/seeds/skills/<名>/`，发版后各工作区启动时自动升级。主服务器 上的工作区副本如果被手改过，旧副本会留在 `skills/_local/`。

## 改完的效果
- 决策树和列表预算下一轮对话生效；审计提示和参数下一次审计生效。
- 旧的学到的 skill 没有 `proxy_kind`，calibration 标 `undeclared`，审计不会据此退役它。

## 技能页界面需求（交 A3:memory-ui，可选）
参考产品 客户端 RPC 有 `skills.list / disconnect / set_disabled`，技能页界面本身未取证。一期最简做法（自定）：设置里“技能”（en：Skills）一页，只读列表，取 `skills.list`。分三组：自带（Built-in）、学到的（Learned，每日审计写的，含它给自带 skill 写的修订）、你的（Yours，会话里写的和被人改过的）。每行标题 + 一行描述，`status = retired` 的不显示。点开用 `skills.get` 取 `body`，渲染成 markdown 显示。不显示 name、path、revision、managed 等内部字段。暂不提供停用和删除（需要 `skills.set_disabled`，一期 Core 没有）。空态不会出现（自带的总有两个）。
