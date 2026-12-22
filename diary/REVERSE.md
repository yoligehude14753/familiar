# Today 日记模块逆向记录

样本：Today.app 1.22.5（`ai.today.macos.app.cn`），web-prod 为其内置 Next.js 16.3.4 Web Runtime。
解包与 REA 分析在 `~/Documents/Qoder/2026-10-22/878d7d60/today-re/`，总报告 `~/Documents/Qoder/2026-10-22/3019e350/personal-agents/04-rea/today/REPORT.md`。
本模块只照接口契约和行为重新实现，没有复制 Today 的代码、提示词或样式。

## 静态可见

| 项 | 内容 | 位置 |
|---|---|---|
| 列表接口 | `GET /v1/diaries?limit=1..90&cursor=`，bearer 鉴权 | `packages_api-client_src_*.js` `getV1Diaries` |
| 列表形状 | `{object:"list", data:[{date:"YYYY-MM-DD", title?, diary, generatedAt}], nextCursor, hasMore}`，另有 `total` | `packages_api-client_src_generated_zod_gen_ts_*.js` |
| 详情形状 | `/v1/diaries/{date}` → `{success, code:"common.ok", message, data:{date,title,diary,generatedAt}}` | 同上 |
| 主页摘要 | `GET /v2/bff/profile?diaryLimit=1..10`（默认 7），条目带 `excerpt`（≤240，mock 截 80） | 同上 + `useAgentProfile` |
| 前端取数 | `useDiary(30)`：无限滚动，每页 30，按 `nextCursor` 翻页；详情页也是从列表里按 date 找，不单独请求 | chunk `21-gedati__tk.js` |
| 列表展示 | 按日期倒序、按「年月」分组；卡片显示星期、日、标题（缺省用日期）、正文截断 | `buildDiaryListGroups` / `buildDailyLogs` |
| 详情标题 | `title` 为空时用「YYYY年M月D日 · 星期X」 | 同上 |
| 文案 | 「还没有日记。和我聊聊，这里会记录我们的点滴。」「%s会在聊天中记录你的使用历程。」「这篇日记无法使用」 | i18n 包 |
| 推送 | Today 页 batch 类型含 `diary`（batchId `YYYYMMDD-diary`），日记也会作为当天卡片推送 | zod `batchId` 正则 |
| mock 数据 | 每天一篇，2–3 句，记录当天和用户做的事；`generatedAt` 全是 `14:00:00Z`（北京 22:00） | `apps_web_src_lib_msw_fixtures_index_ts_*.js` |

## 推断（服务端不可见）

- 日记由服务端 agent 每晚根据当天对话生成，客户端没有写入接口。
- 当天没有对话就不生成（空状态文案「继续聊天，它会随着时间慢慢丰富起来」）。
- 生成提示词、模型、去重/重写规则都在服务端，无法获得。本模块的提示词是自己写的。

## 本模块的对应

| Today | agent_diary |
|---|---|
| `GET /v1/diaries` | 同路径同形状（`http.py`） |
| `GET /v1/diaries/{date}` | 同路径同形状，404 时 `code:"diaries.not_found"` |
| 服务端每晚生成 | `schedule.run_daily`，默认本地 22:00，启动时补最近 7 天 |
| —（无） | `POST /v1/diaries/{date}/generate`：手动触发，宿主可不挂 |
| Web 列表/详情页 | `web/diary.js` 无依赖组件，分组和标题规则同上 |
| `/v2/bff/profile` 摘要、Today 页推送 | 未做；需要时用 `Diary.to_card()` 自己拼 |

## 前端（2026-10-28 第二轮）

生产包关了 MSW（`shouldEnableBrowserMsw` 只在非 production 开），本地跑不出带 mock 数据的 Today 日记页，所以只做静态还原，没有和真实渲染逐像素对比。
`rea recover-javascript-sources` 需要 Linux 版 Wakaru，本机不可用，改用 `04-rea/today/extract_turbopack_modules.py` 按导出名从 Turbopack chunk 切出模块，格式化后放在 `04-rea/today/diary-ui-recovered/`：

| 模块 | 内容 |
|---|---|
| 575960 | 列表页 `/diaries`：`useDiary(30)` → `buildDiaryListGroups` → 列表视图 |
| 389446 | 详情页 `/diary/[date]`：从已加载列表里按 date 找，找不到显示「这篇日记无法使用」 |
| 569933 | `buildDiaryListGroups` / `buildDailyLogs`：倒序、按「年月」分组；weekday = 短星期大写，缺省标题 = 「月 日」大写 |
| 336913 | `OpalGlassCard` 玻璃卡片 |
| 49827 | `OpalBackButton` 圆形返回按钮 |
| 554694 | `OpalRouteLoading` 加载转圈 |
| 554992 / 219706 | 点卡片走 `OpalPaneLink` → `today:opal-pane:forward-navigation` 事件 → pane 栈推入 |
| (opal) layout-client | pane 背景、内容宽度、推入/返回动画 |

### 还原出的数值

- **pane**：背景亮色 `linear-gradient(180deg,#ACCDEC 0%,#E7EBF4 61.54%,#FFDDB9 100%)`，暗色 `linear-gradient(180deg,#1A1A2E 0%,#24233B 61.54%,#3B2A35 100%)`；内容 `max-w-180`（720px）居中、左右 20px、底部 28px；栈内子页顶部 80px，tab 根页 28px。
- **推入/返回**：新页从 `x:100%` 滑到 0，旧页移到 `x:-35%` 并盖一层 `opacity .1` 的黑；返回时反过来。spring `stiffness 400, damping 40, mass 1`，opacity 0.18s easeOut。
- **列表**：标题 h1 20px/24px 居中；月份 h2 11px/16px `#4E6675`（暗 white/55）；网格 1 列，≥640px 2 列，间距 16px；区块之间 16px，月份标题和卡片 12px。
- **卡片**（玻璃，圆角 14）：`bg white/60 + backdrop-blur 20px`，暗 `white/10`；内高光 `inset 0 1px 1px rgba(255,255,255,.25)`（暗 .08）；悬停盖 `black/4`（暗 `white/6`），80ms 渐显；`cursor:default; user-select:none`；最小高 176px（≥640px 160px），内边距 12px，纵向排列间距 16px。
  - 日期块 48×48，圆角 12，`border black/6`，`bg white/60`；上条 20px 高，渐变 `#accdec→#e7ebf4→#ffddb9`（各 60%），8px/14px 中粗 `black/55` 写星期；下面 14px/24px 粗 `black/65` 写日。
  - 标题 13px/24px 粗 `#4E5057`（暗 white/85）单行截断；正文 11px/16px 中粗 `#777B82`（暗 white/55）三行截断；文字区上边距 4px、行距 6px。
- **加载更多**：没有按钮，列表底部放哨兵，`IntersectionObserver rootMargin 300px` 触底自动加载；加载中显示 2 个 160px 高、圆角 14 的脉冲骨架（`white/42` + blur，暗 `white/8`）。
- **详情**：玻璃卡片圆角 24、内边距 24px、间距 20px；h1 18px/24px 中粗、字距 -0.26px、`black/80`（暗 white/86）；1px 分隔线 `black/5`；正文走 markdown，先去掉 `<!-- -->` 注释；卡片下方 12px/24px `black/40` 居中「此内容由 Today 创建，不可编辑。」。返回按钮 36px 圆形，`border white/60`、`bg white/50`、blur 20px、`shadow 0 2px 5px rgba(171,172,175,.12)`，悬停 `white/70`，按下缩到 .95。
- **状态**：加载中 = 居中转圈（24px，`black/40`，min-height 40vh）；出错 = 「无法加载你的日记 / 请检查网络连接后重试。/ 重试」；空 = 「还没有日记。」。

### 未还原 / 不同

- 详情正文的 markdown 字号行距（TodayMarkdown 是 75 万字节的大模块，没拆）：沿用 Pam 的 `.md`，正文 14px/1.7。
- Today 的入口在 Agent 资料页「查看所有日记」和记忆页卡片；Pam 没有这两页，入口是左侧导航第 6 项。
- Today 页面上没有「手动写日记」按钮，Pam 也去掉了；需要时调 RPC `diaries.generate`。
- 页脚文案里的 “Today” 换成 Familiar。
