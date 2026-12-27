# 2026 跨平台 AI 年终总结（模块 `annual_report`）

按当前读取权限汇总本机各个 AI 工具的记录。用户可以只查今年的用量，也可以明确要求生成一份可翻阅、可导出的六屏年终总结。
生成语言默认跟随 App 版本的 Core 语言。只有用户明确指定时，Agent 才用另一种语言重做同一份年报；不按输入语言自动切换，也不询问语言。

- 契约（字段形状的唯一真相源）：数据形状以 `core/src/pam/annual_report/types.py` 顶部注释与本文为准；
  RPC 形状见 `proto/CONTRACT.md` 的 `annual_report.*` 段。跨仓（评测侧）复用的字段照这两处对齐，不另设外部副本
- 代码：`core/src/pam/annual_report/`（扫描 / 计费 / 语义 / 主题 / 视角 / 叙事 / 渲染 / 入口 / 插件边界 / 缓存 / Familiar 上下文）
- 聊天与旁聊共用 `core/src/pam/tools/annual_report/` 的 `annual_report` 工具，通过 `action` 选择 `usage`、`generate`、`reangle`、`restyle` 或 `latest`。
- 提示词：`core/src/pam/prompts/steps/annual_report*.md`；LLM kind 见 `docs/design/llm-kinds.md`
- 模板：`core/src/pam/annual_report/templates/wrapped.html`（纯展示层）

## 数据从哪来

| 来源 | 说明 |
|---|---|
| 各家 AI 工具的会话（`parsers/`） | Claude Code / Codex / DSH / Antigravity / Gemini / Hermes / Cline / OpenCode / Cursor / Devin / Kimi / Grok / Muse / Qoder / CodeBuddy / OpenClaw / Pi / Droid / Copilot |
| Familiar 自己（`parsers/familiar.py`） | `pam.db` 的对话、用量、产物：Familiar 是**一等 Agent**，与外部工具同榜 |
| Familiar 记忆与图谱（`familiar_context.py`） | 显式确认的项目登记 / 用户自己起的项目名 / 目标 / 画像 / 关于你 / 记忆条目；`history_projects` 的模型推断不构成项目身份 |

**一个文件可以产出多条 Session**；每一轮 API 回包单独记账（`UsageSlice`），长上下文按**这一轮**判定，
账单逐片累加，多模型会话的费用精确归到当时跑的模型。增量缓存（`scan_cache.py`）按
`(schema, source, path, size, mtime_ns, year)` 复用上一次解析结果。

## 用量查询与报告生成

| 用户意图 | 动作 | 数据与副作用 |
|---|---|---|
| 查今年用了多少、费用估算或覆盖了哪些工具 | `usage` | 无参数只读 RPC `annual_report.usage`，按本机当前授权重扫今年的记录。无需已有报告，不读写年报状态，不创建解析缓存、语料池、产物或卡片。 |
| 看上次做好的报告 | `latest` | 只读上次成功保存的报告，不扫盘。没生成过时返回空态。 |
| 明确要求制作年终总结，或确认生成邀请 | `generate` | 默认按 `app.cfg.language` 生成。只有用户明确要求另一语言时才传 `language="zh"` 或 `"en"`。复用当年且采集口径一致的扫描结果，并更新同一份产物。同年重做不另建报告，跨年新建。用户要求更新数据并重做时才传 `force=true`。 |
| 给今年的报告换个视角 | `reangle` / `restyle` | 后者兼容旧参数。没有当年报告时返回 `not_found`。 |

`usage` 给出总计、各工具的 `agents` 明细和 `coverage`。`included` 是读到记录的工具，`no_records` 是已启用但未读到记录的工具，`disabled` 是关闭的工具。
统计只覆盖本机可读记录，无法区分共用账号中的个人。未读到记录不能推断为从未使用。
有逻辑来源策略时同时返回 `source_policy`；`complete=false` 表示部分内部来源状态未明确而被保守排除，`note` 只说明统计覆盖范围，不要求用户确认，缺来源的统计明确标为不完整。

`tokens_total` 汇总实测和估算的 token，分别列在 `measured_tokens` 和 `estimated_tokens`。无计量的对话仅记入 `unmetered_sessions`。
`long_context_sessions` 只统计命中长上下文价档的对话。`cost_usd` 按本地价目逐轮估算，无法反映订阅扣款或合同价。
没有可计量的 token、存在未计量对话或有未定价的 token（`unpriced_tokens`）时，相应合计或工具行的金额返回 `null`。

代码位置：`core/src/pam/annual_report/rpc.py` 的 `usage()` / `generate()` / `latest()`，
`core/src/pam/annual_report/census.py` 的 `scan_usage()` / `_usage_summary()`，
`core/src/pam/annual_report/familiar_context.py` 的 `scan_scope()`。

## 隐私护栏（四重，命中即整条/整句剔除）

1. 数据源开关：`read_enabled=0` 的源整条不进账（黑名单语义，未登记的新解析器默认放行）；
2. `blocked_folders.json`：命中目录的 Session **整条跳过**（不计 token、不进原话池、连目录名都不出现）；
3. 遗忘词：`prompt_pool` / 项目首句 / 凌晨那句 / 关键词语料四个入池口逐句过滤；
4. 敏感记忆：`sensitivity='sensitive'` 的条目绝不进上下文。

`census.scan` 的 `scan.skipped_sources` / `scan.blocked_sessions` 是对账口径。

宿主模式下读取隐私策略失败、返回空或缺少关键字段时，生成、换视角、扫描和 `usage` 都按不可判定停止，不扫描也不出报告。独立 CLI / 评测显式传入 `ctx=None` 时不经宿主策略入口，仍可扫描。

## 本轮根因收口（A–D）

- **逻辑来源权限**：`agent_ingest/policy.py` 用 KV `agent_ingest.read_policy`（v1）统一逻辑 Agent 的有效读取决定；`cursor` 同时控制 `cursor` 与 `cursor_db` 两个物理 parser。新旧设置无冲突时幂等迁移；无法证明优先级的冲突保持 fail-closed（两 parser 都不读，状态 `conflict/needs_confirmation`），通过既有数据源设置显式纳入或排除后写入同一策略和两处镜像。旧观察、原始记录和扫描游标不删除；冲突统计带 `scan.source_policy.complete=false`，不复用旧口径报告。
- **项目身份**：`types.ProjectIdentity` / `ProjectIdentityProvenance`（`product_registry` / `user_registered` / `tool_native`）是项目唯一结构化事实。目录只作工作区归组，basename、git 根、`history_projects` 或模型推断不生成项目；`projects.count` / 项目榜只数有依据的规范 `project_id`，零散记录仍完整计入 token、成本、天数、对话与真实主题。`CENSUS_VERSION=20`、`PROJECT_IDENTITY_SCHEMA=1`、`registry_fingerprint` 与 `CACHE_SCHEMA=4` 负责旧缓存失效和登记变更重算；`latest` 保持只读，语义模型不能改项目身份或数量。
- **账单唯一事实**：`annual_report/billing.py` 统一四项 token（`input`、`cached_input`、`cache_write`、`output`）、合计、比例、成本与价格快照；`UsageEvidence` 随解析/缓存传递 `reported` / `derived` 证据，区分显式 0、估算与未上报的旧缓存。未知模型保留 token 但不计价，金额为 `null`，不给默认价。叙事、票据、图表、可访问文本和聊天摘要消费同一份 `billing`，可见明细包含四项且与总数对账。
- **本地化**：`annual_report/localization.py` + `localization.json` 是标题、指标、按钮、单位和字段级语言契约的唯一入口，渲染时注入单语词表；模板不再保留双语静态表。中文优先自然表达，技术明细可保留 Agent / Token / Prompt，英文保留 Sessions / Agents 等域词；不修改用户原话、项目名、品牌或技术标识，也移除对英文 `Session` 的全局硬拦截。语义/主题只归纳真实活动，项目数、占比与金额必须以 census 为准。同用户同年一份报告、默认跟随 App 语言、仅用户明确指定才更新语言的规则不变。
- **通用隐私回归**：`mem/privacy_scope.py` 为 `context.agent_sessions`、历史摘要和 ingest 摘要提供统一的屏蔽目录/遗忘规则过滤，策略不可读时停止该通路或保留待处理批次；合成 fixture 覆盖原始读取、进入模型与最终 HTML 三个阶段，不将合成回归表述为真实环境已确认泄漏。

## 第二轮独立 Review 整改（W18–W33）

- **读取前权限与隐私缓存**：`census.scan` 在解析和缓存访问前按有效来源策略与已知屏蔽路径过滤文件，解析后仍检查 cwd；`privacy_scope_fingerprint(ctx)` 将屏蔽目录、遗忘规则、来源开关/策略状态摘要写入 `scan.privacy_fingerprint`，缓存缺失/不一致时 `generate`（含切语言）重扫、`reangle` 冲突、`latest` 只读。遗忘清洗递归覆盖 `keywords.phrases[].phrase`、关键词、Prompt/Quote、语义/主题/视角/叙事及 HTML。
- **内部隐私通路**：`PrivacyScope` 一次严格加载带解禁时间的 blocked/forgotten 快照与缓存策略指纹；新装无配置合法为空，损坏/不可读/SQLite 查询失败 fail-closed。摘要、rollup、图片 OCR/描述/笔记只在清洁副本上分组、复用缓存与发送模型；长会话先对完整文件集判屏蔽再裁剪展示。来源策略按授权直读、关闭不读、内部状态不明确保守排除，不要求用户确认内部来源冲突。
- **项目与账单事实**：项目身份和指纹纳入 `.familiar/project.json` 的增改删、`work_links.main` 主归属、设备前缀边界；Pi 等跨年续聊保留会话头身份只计当年活动；语义用 `projects.count` 校验总数。账单按逐轮证据判断缺失计量，部分已知显示已知小计，仅未知模型不再宣称 `$0.00` 已计价小计；成本用 Decimal 累计并在出口一次 half-up 2dp，恢复 `compatible`/`openai-compatible` 模型路由前缀。
- **叙事/语言/原话**：数值、单位、指标与 evidence 路径绑定，拒绝跨字段换数；有项目时按 `projects.count` 校验，零项目才拒绝项目声明。用户原话/引用按字面保留（不再把 `__init__`、`2*3*4` 当 Markdown）；模型新写正文按字段语言校验，英文报告拒绝中文整句即使夹品牌，专名/品牌/技术术语/原话保留。
- **发布、分享与查看器**：按用户/年份串行发布并校验开始时的 artifact 代次/删除状态，用户删除优先、并发首生成只有一份；自动标题随语言更新，用户改名保留；预览 SQLite 写失败降级回文件卡不制造半交付。预览卡记录内容 SHA/版本，旧卡分享版本不一致返回 `stale` 不签发链接；UI 只复制有效非空地址，不可用时仍可撤销。查看器处理 `hashchange` 清理旧连接/iframe/异步代次；桌面壳只对明确支持的平台协议开放调起能力，否则隐藏不可兑现按钮并提示手动粘贴；预览桥让保存面板先消费 Esc。
- **首屏与回复核对**：客户端失败气泡/队列项保留 `first_screen_id` 与 `client_message_id` 原样重发，过期入口返回 `expired` 不降级普通模型；未编辑专用项禁止移旁聊，编辑后解禁；交付事实持久记录在原输入元数据，删卡后重试仍拒绝。首次输入入队提交后广播 `home.updated{change:"first_screen_consumed"}` 并清前端缓存。回复核对绑定原始结构化工具回执，拒绝凭截断摘要把 4/6 改为全通过；最终终态在核对后原子提交。人物拒绝合并整组原子中止、英文姓名按词界、隐藏弱候选可被新强证据替换，Android 人员页仅 `unknown_method` 才降级旧接口。

## 金句与「他的话」的位置

数据层给 `angles.golden_quote` 与 `angles.golden_quote_source`（同时写进 `narrative.p5`，两份必须一致）：

- `user`：逐字引他自己说过的一句话（`prompt_pool` / `user_texts` 里找），海报上带引号；
- `fact`：没有可用的原话时，用他数据里的一句事实兜底（「最晚的一条记录停在 04:35」）。
  **它不占「他的话」的位置**——卡 5 的引语位改推他的第一条洞察（摘掉「战果：」这类
  列表小标签与句末句号），那条洞察随即从下面的清单里让位、编号从 01 重排，两处不会各说一遍。
  实测 16 位真实用户里 10 位属于这一类：原先它们都把事实句装成了「他说的话」。

## 模型链路

`core/src/pam/model/llm_kinds.py` 和 `core/src/pam/prompts/policies/llm_kinds.toml` 登记了三个 kind。
`annual_report.semantics`、`.themes`、`.angles` 的 temperature 依次为 0.2、0.4、0.7，均为 `thinking=off`、`max_tokens=2048`、`timeout_s=45`。
报告叙事复用 `.angles` 的调用器。宿主内默认走 `kind_call.chat`，显式覆盖端点或独立运行（评测 / CLI）时走 `annual_report/llm.py`。
模型不可用或未返回正文时，相应环节按已有事实生成。`usage` 不调用模型。

## 主动邀请兼容

App 不再安装年度主动邀请。新用户完成引导后，三端在主聊首屏只显示一次三条固定入口，首条年报通过登记在 `annual_report/plugin.py` 的通用直接动作 hook 直接执行 `annual_report.generate`。首屏资格随第一条有效主聊输入消费，清空聊天不恢复。历史邀请卡的认领仍由 `proactive_exits` 的通用直接动作 provider 回调校验，不再作为新入口或自动提醒；旧的主动邀请模块已删除。

### 确认后直接生成

历史邀请仍经原有服务端认领流程校验年份、卡片版本和一次性状态。首屏年报 trigger 不经过普通聊天提示分流。过期、改文案、附文件或侧聊请求均不能降级成普通提示或触发年报。

## 插件边界（W4-T1）

`annual_report` 在 `core/src/pam/modules/REGISTRY.toml` 登记为默认开启的助理模块，拥有 `annual_report.*` RPC、`annual_report` 工具与四个年度提示单元；关掉后 RPC 回 `module_disabled`、工具与提示块移除、首屏不再给出年度入口，重新打开即恢复。

核心通用层不再写死年报分支，而是通过 `core/src/pam/annual_report/plugin.py` 登记三个通用 hook：
- 首屏 / 直接动作（`chat/first_screen.py`）：provider 提供推荐、校验与执行器；首屏按 provider 的旧字段投影输出旧客户端认得的入口 ID 与文案，排队与编辑流程只认通用 `direct_action` 描述。
- 交办查看（`jobs/delegated.py`）：`registered_kinds()` / `view()` 统一认领后台任务与只读进度查看，旧主链路不再直接 import 年报运行器。
- 交付与访客查看（`works/artifacts.py` / `entry/files_http.py` / `entry/gateway.py` / `tools/widget/__init__.py`）：按 `delivery_owner` 注册 owner hooks，决定哪些产物能走访客只读通道、分享页地址、卡片旧字段、版本绑定与分享冲突文案。访客 HTML 统一经 `shared_guest_html()` 由 owner hook 重新渲染并默认隐藏完整长信；直连预览与 `?download=1` 共用同一份隐藏长信正文，普通 HTML 不会获得访客读取权限。

## 卡片形态：只有竖版六屏

产物只有一种形态：**竖版 9:16、六屏可翻**（01 年度账单 / 02 年度搭档 / 03 时间节律 / 04 年度人格 /
05 年度硬件 / 06 岁末来信）。横版海报整条路径已删（`#landscape`、`paintWide()`、`STATE.wide`、16:9 导出、
一键复制图片与那条 `ClipboardItem` 桥），右上角那条控制条（竖卡/横版、浅色/深色）也一并删掉：主题只按注入的
`boot.theme` 走，缺省跟随系统。动作只剩两个——「保存竖屏海报 9:16」与「换个视角」。
模板里**不许留 hidden 死节点**，删掉的东西就是不存在，`core/tests/annual_report/test_render_v33.py` 钉住这一点。

**六屏的 v3 口径**：

- **01 年度账单 / 02 年度搭档 / 03 时间节律**：沿用原 v5 的账单、Agent 与模型、时间节律数据（`census` 里的用量、
  `agents` / `models`、`activity` / 热力图 / 最晚夜间记录 / 最忙一天），只升级视觉。
- **04 年度人格**：新增 6 类活动人格展示层（`angles["persona_v3"]`，兼容 `census["persona_v3"]` 回落；文案与
  图示来自 `persona_v3.build_persona()`），按真实记录给出 `id / matched / name / art / line / copy / facts`；
  证据不足时落到诚实的 `OBSERVED_HABIT`，不编造样例数字。`census["archetype"]` 的 12 型旧数据原样保留，供旧端
  和旧产物继续读取，不因新人格层改写。
- **05 年度硬件**：双态硬件卡（`angles["hardware_v3"]`，兼容 `census["hardware_v3"]` 回落），`mode` 只有
  `local` 与 `ideal` 两态。只有存在已核实的本机设备与本地 AI 任务记录（`census["hardware_local"]`：设备型号、
  统计区间、活跃天数、去重后的本机 GPU 时长、任务数与最多任务）时才出 `local`（你的本地工作站）；否则默认
  `ideal`（你的理想硬件，按真实工具 / 项目 / 习惯给建议配置）。**绝不从云端 token 推算本机 GPU 时长**。
- **06 岁末来信**：可展开的个人长信（`angles["letter"]`，含开头摘录 `angles["letter_preview"]`、称呼与落款）。
  卡面先展示微倾信纸上的开头摘录与「读完整封信 ↗」入口，点开 `<dialog id="letter">` 阅读全文并独立滚动；
  导出 / 分享的 HTML 默认隐藏全文（`include_full_letter=False`，`angles["letter_export_default_hidden"] = True`），
  不把私密长信正文注入对外的报告数据。

产物**默认自包含**：单个 HTML、零外链、零 `<script src=`，一个文件复制走就能打开。外置渲染（截图 / 转图片 /
服务端排版）只能做**可选加速**，不能变成产物的前置条件——产物在任何一端都先能自己打开。

## 分享与删除

用户点年报卡片的分享按钮后才请求分享链接。设置可复制完整链接、原版本文案、复制完整分享内容，并跳转微信、朋友圈、小红书、QQ、飞书；是否发布由用户自己完成。Web 和 Android 均在重新打开面板时向 Core 重新确认链接状态。

有 HTTPS 公网入口时走现有只读 `/v1/shared/<token>`。直连页面按报告语言加官网下载入口，直连预览与 `?download=1` 下载共用同一份隐藏长信正文（`shared_guest_html`），不再下发含完整长信的原始 HTML。没有公网入口但中继已连接时，分享链接指向 `annual-report-viewer.html`，查看器经现有 relay Noise 路径读取单份 HTML，不登记设备、不提供通用 RPC。撤销会阻止后续读取，不能收回朋友已经载入或另行保存的内容。删除或移入回收站会令 `latest` 返回空态，并撤销旧分享 token；恢复产物也不使旧 token 复活。


## 图标库（v6）

**唯一真相源**：`core/src/pam/annual_report/brand_marks.py`。模板、入口、卡面都不持有品牌图形，
所有图形资产只存在这一个 Python 模块里；`wrapped.html` 里原先那两张写死的图形表已删干净。

- 表是扁平的 `BRAND_MARKS`，键写成 `<kind>:<brand_id>`，`kind` 只有 `agent` / `model` 两个值——这就是两套
  命名空间：`agent:claude_code`（Harness）与 `model:anthropic`（模型家族）是**两张不同的标**，永不互串。
  `brand_id` 原样取自 `pricing.py` 的闭集（`AGENT_BRAND_IDS.values()` / `MODEL_BRAND_PREFIXES` 右侧），
  图标库不新增、不改写、不做名字归一。
- 共 **45 枚**，agent 侧 30 枚，model 侧 15 枚。**41 枚官方矢量真标**来自 lobe-icons、厂商站点和应用包，**4 枚自绘**为 `agent:familiar`、`agent:muse`、`agent:unknown` 和 `model:unknown`（v6 初版为 38 枚：34 枚官方矢量 + 4 枚自绘；补齐 Wake 24 款 Agent 后扩为 45 枚）。
- 图标库逐条记录 `source` 和 `license`，其中 11 枚标为 `proprietary`。商标归各厂商，仓库许可不覆盖这些厂商的商标权。来源和许可记录留在库内，不注入报告。
- 覆盖 Wake v0.10.2 的 24 款 Agent。WorkBuddy 用官方应用包矢量配准，Oh My Pi 和 ZCode 按 Wake 内置 PNG 提取几何。预留品牌键不代表新增采集源。
- `art` 按 UTF-8 单枚 ≤ 4096 B，全表 44,828 B（预算 48 KiB，保留至少 1 KiB 余量）。
- `mark_for()` 仅返回 `{label, color, art, light, plate}`。`art` 是自带图形颜色的 100×100 内联 SVG 片段，无外链或位图。`color` 指底板色，`light` 等价于 `plate == "light"`。同源的产品标与模型家族标用图形配色和底板区分。
- 取标只有一个入口 `mark_for(kind, brand_id)`：查表，不猜名字、不做模糊匹配；未命中一律回该侧的
  `unknown` 中性标（`#5B5B6B`），**绝不返回空**。

**模板侧的匹配顺序**（写死在 `wrapped.html` 的 `brandResolve()`，顺序不许换）：

1. **精确 `brand_id` 查注入表** `census.brands[kind]`——新产物 100% 走这一步；
2. **旧正则** `LEGACY_AGENT_ROUTES` / `LEGACY_MODEL_ROUTES`——只为 v5 之前的老产物兜底（payload 里没有
   `brands`、行上只剩名字）：把名字折成 `brand_id` 再回表查，**绝不直接出图**；
3. **`unknown` 中性标**——数据层认不出的行（`brand_id` 回落成了行 id）画中性圆环，不冒充任何品牌；
4. **字母兜底** `c03LetterArt()`——前三步全落空才轮到；面板路径上不可达，注入契约保证第 3 步必有标，
   模板里对这条短路的静态断言在 `core/tests/annual_report/test_brand_marks_v5.py`。

**只注入本次盘面出现过的 `brand_id`**：`render._brand_marks_of()` 按 `census.agents` / `census.models` 两列
逐行收键，45 枚不全塞进产物（一台机器一年用到十来个 Agent、几个模型族，全注入等于给每个 HTML 附一份静态图库）。
收的键一定是闭集里的原样值；榜上有认不出的行时额外补一枚 `unknown`，没有就不补——注入的键集合必须正好等于
该榜出现过的集合。实测 fixture 盘面（`core/tests/annual_report/fixtures/census_real_2026.json`）：
agent 12 枚、model 3 枚。

`/tmp/c3/sheet.png` 是排查图标时用的临时总览图，不进仓，不作为验收材料。

代码位置：`core/src/pam/annual_report/brand_marks.py` 的 `BRAND_MARKS` / `mark_for()` / `marks_for()` / `mark_sheet()`；
`core/src/pam/annual_report/render.py` 的 `_brand_marks_of()` / `_brands_block()`；
`core/src/pam/annual_report/templates/wrapped.html` 的 `brandResolve()` / `brandSide()` / `iconOf()` / `agentIcon()` / `modelIcon()`；
`core/tests/annual_report/test_brand_marks_v5.py`。

## 预览卡与传输（v5）

三件事各有唯一落点，别在别处写第二份。

**① 聊天内只显示一张可翻阅的年报卡**
HTML 产物留在产物库。预览可用时，`_publish()` 返回 `preview`，聊天只挂一张标记为 `annual_report` 的交互式 `html_widget` 卡。卡片可翻六屏、全屏查看和分享。Core RPC 保留顶层文件卡引用兼容旧端，Agent 工具结果映射为实际挂载的交互卡引用，避免模型复制旧 token 后产生双卡。预览不可用时回退文件卡。

- 形状 `{kind, presentation_id, embed_token, artifact_id, height, note}`，`height=620`（与 widget 工具同口径）；
- 预览 HTML 在 `<head>` 里补网页卡那份 CSP（复用 `tools/widget.HTML_CSP`，不抄第二份），并加一条
  `#actions{display:none!important}`——预览里没有任何按钮，「换个视角 / 存成图」属于点开后的完整版；
- 超过 512 KiB 或建卡失败：`preview` 给空值，只挂文件卡。预览失败不影响产物生成；
- PNG 由报告页绘制并在报告内弹出保存面板，由用户长按或右键保存原图。查看页只更新就绪状态，外层不把 data URL 转成 Blob 或用 `<a download>` 合成下载，沙箱下载受限时保留人工保存入口，不宣称下载成功。

**② 不给选项（`deliverable_delivered`）**
那排按钮不是 proactive 卡带的，是模型自己调 `tools/reply.create_options()` 写的。产物真挂上本轮时
`attach_card()` 往 `ctx.turn` 打 `tools/reply.DELIVERABLE_DELIVERED` 通用标记；`create_options` 读到就回 error、一张 option 卡都不建
——数据层压根不出这张卡，不是端上把它藏起来。空态 / 没产物那一轮不打标，普通轮次一行不差。
主动卡文案仍由主动层统一清洗；年度报告不再自带单独的主动邀请生成器，卡面内部词兜底由插件保留的通用清洗入口负责。

**③ 传输压下来（网关 gzip）**
根因不是体积本身，是网关从来没开过压缩：150 KB 的产物原样过最后一公里。`entry/http_compress.py` 挂在
中间件**最内层**（贴着 handler——只有这一层拿到的正文是已经算好的），对路由零知识，新增路由自动受益。

跳过清单（宁可漏压，不可压坏）：`StreamResponse` / `FileResponse` / `WebSocketResponse` / SSE、
非白名单 `Content-Type`（`text/*` 除 `text/event-stream`，加 js / json / manifest / xml / svg / wasm）、
已有 `Content-Encoding`、请求带 `Range` 或响应 206 / 204 / 304、带 `Accept-Ranges`、`HEAD`、
正文 < 1024 字节、压完没变小。压完写 `Content-Encoding` + 把 `Accept-Encoding` 并进 `Vary`、
删掉旧 `Content-Length` 交回框架重算；压缩炸了一律原样发（优化不许变成故障）。
brotli 软探测：核里有就用 q11，没有就只 gzip，不新增依赖。

实测（daheng 上那张 `art_5c003230eb8e`）：`AE=gzip` 时 149,972 → 44,646 B（压缩后约为原大小的 29.8%），
Slow3G 下 LCP 4,044 → 2,128 ms（−1.92 s）。仓内可复跑的口径：fixture 盘面渲染出 131,657 → 46,882 B（35.6%，gzip -9）。
静态资源顺带：`assets/*-<hash>.js` 给 `public, max-age=31536000, immutable`，入口页 `no-cache`；
报告的 `/raw` 与 `/file` 共用强 `ETag`（文件内容 SHA-256 的前 32 个十六进制字符）和 `Cache-Control: private, max-age=0, must-revalidate`。
客户端可私有缓存，每次使用前向服务端验证。未带 Range 的条件请求命中时返回 304，无正文。内容更新后重新传输。

代码位置：`core/src/pam/annual_report/rpc.py` 的 `_publish()` / `_preview()`；
`core/src/pam/tools/artifact/__init__.py` 的 `create_file_card()` 和 `core/src/pam/tools/widget/__init__.py` 的 `create_html_card()` / `_with_csp()`；
`core/src/pam/tools/annual_report/__init__.py` 的 `attach_card()` / `DELIVERABLE_DELIVERED`；
`core/src/pam/tools/reply/__init__.py` 的 `create_options()`；
`core/src/pam/annual_report/plugin.py` 的 `DeliveryHooks` / `guest_html()` / `register()`；
`core/src/pam/chat/first_screen.py` 的 `register_direct_action()` / `resolve_direct_action()`；
`core/src/pam/entry/http_compress.py` 的 `http_compress()` / `skip_reason()`；
`core/src/pam/entry/files_http.py` 的 `ARTIFACT_CACHE` / `_content_etag()` / `_not_modified()`；
`core/src/pam/entry/gateway_edge.py` 的 `make_app()` / `static_cache_headers()`；
`core/tests/annual_report/test_inline_preview_v5.py`、`core/tests/annual_report/test_proactive_no_options_v5.py`、`core/tests/test_http_compress.py`。

## 验收方式

- 单测从 `core/` 运行，确保 `tests.annual_report` 可以导入。命令为 `cd core && PYTHONPATH=src:../diary/src .venv/bin/python -m pytest tests/annual_report -q`。用例数以对应提交的实际运行结果为准。
- 评测入口：评测仓 `eval/annual_report/run_ar_eval.py`（离线确定性 fixture 套件，覆盖采集口径 / 账单 / HTML 与分享隐藏长信；多用户画廊验收看 16/16 live、契约字段齐 16/16、金句空 0、裸 `Project` 0、禁用词 0）
- 端到端场景：评测场 Scene G（`review/world/protocol_v2`，由评测侧独立跑）

## 第三轮独立 Review 整改（R2-01–R2-33）

- **路径与缓存**：`census`/`familiar_context`/`parsers` 共用真实路径身份（`realpath`、符号链接、大小写、根目录 `/` 保留），`blocked_folders` 畸形/`[null]` fail-closed；发现阶段按有效来源与屏蔽子树剪枝，不遍历关闭的 Cursor 或屏蔽目录；`CACHE_SCHEMA=5` 使第一轮缺 cwd/身份的旧解析缓存整表失效并重解析。Claude 会话按活动 cwd 拆段，缺 cwd 的混合目录会话保守拒绝；`familiar_context` 使用 `forget_block.snapshot` 保留 `released_at`/exclude 并按内容时间判定，整句匹配覆盖跨句读标点组合词；仅显式会话头跨年继承项目/目录元数据；Windows 盘符登记可复核；仅绑定已屏蔽目录的次要不成为确认项目。
- **隐私内部通路**：解析观察携带完整会话隐私元数据（规范 cwd/全部显式文件路径，含 Read 与相对路径），受限会话的摘要、历史、近况、项目派生物全部排除；`history_loop`/`agent_recent` 按设备、来源、会话、原始引用与观察元数据精确关联，显式 `cursor:null` 损坏保守同时设置可恢复。图片 OCR/路径命中时撤下原图像素，只发送清洁文本；历史 `media_results` 在回放与 `PromptBuilder` 前按当前策略复洗，受限则撤图；`PrivacyScopeUnavailable` 保持 queued、不耗重试，恢复后成功。
- **E1 回复核对**：进度声明解析为通过/失败/总数/比率/完成断言，逐项与结构化回执算术核对（含中文“万/亿”、同义 conversations、具名 Agent、多次回执的时间顺序）；不完整回执或仅部分字段不得升级为全通过，完整证据下的纠错仍放行。多段回复全部先暂存，核对后逐段原子提交终态/通知；核对把多段纠成一段时更早段静默退休、删除并归并卡片到最后消息。核对异常/超时保留原文并正常收口。挂卡确认后收尾异常不会抹掉 `meta.delivery.annual_report` 成功事实，删卡后重试仍拒绝。
- **账单与呈现**：逐逻辑回合归并用量证据（同一消息缺后补完整覆盖；不同回合缺 usage 计数；Claude 仅部分维度不报完整）；`scan_usage`/`billing`/`badges`/`_payload`/`census_digest`/`latest` 同源：不完整总额与未计价成本为 `None`，已知小计单独展示，零证据模型不进入已计价行，精确 Decimal 只在出口 half-up 2 位，大额与小额模型行/总额/ARIA 一致。
- **叙事与语言**：`fact_claim_reason` 支持中文/英文数量级换算、同义 conversations、具名 Agent 自身会话数、每条声明独立 evidence 覆盖、`projects.count` 与 `top.count` 区分、最忙日只认 `busiest_day`；海报字素分行不丢连续标点（`!!flag`、`a ?? b`），用户引用字面保留；英文只豁免来自 census 的真实专名、品牌技术词、代码与原话，未知中文文本一律拒绝。
- **首屏/发布/分享/人物**：Web `queryFlight` 返回代次令牌，旧请求结果/失败不能写缓存或更新新订阅；Web/Android duplicate 回执按权威 history/queue/忙闲恢复，清本地失败/乐观壳且不重发，旧轻量 Core 仍用 ack message_id 认领。发布事务回滚 HTML/DB/state/代次/版本，永久删除后允许新生成但在途旧请求仍被拒；预览卡版本登记失败回滚只留文件卡。年报更新/撤销广播 `artifacts.updated` 带 SHA/版本；年报分享强制绑定可见版本（`presentation_id`/`expected_sha256`），旧预览/旧面板/网络变化后复制前重新核对，不把新版本地址当旧版发送；查看器以事件 `newURL` 目标和当前地址比对，连续切换只加载最新。人物合并每次初稿/修复都重新计算依赖闭包，修复首次提出的合并也受 apart 与用户决定约束；仅实际合并身份受 apart 约束，无关圈成员的 apart 不再阻断正常合并。
- **验证门禁**：`scripts/run_rc6_rendering.sh` 动态期望数为 7（新增 W26 引文海报与账单模板两个真实 Chromium 节点），逐节点输出 SHA/PASSED，缺失/失败/跳过/收集错误均非零；`check_annual_followup.sh` 登记全部 R3 回归并实测收集。最终验证记录见项目总览与独立复审回执。
