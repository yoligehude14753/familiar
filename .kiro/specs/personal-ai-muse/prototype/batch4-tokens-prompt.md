# 任务：personal-ai-muse 原型 · 第 0 页按实现重做（令牌与组件）

你已登录 figma MCP（工具可能延迟加载，先搜索 figma 工具：use_figma、get_metadata、get_screenshot）。文件 fileKey `UmuhRkGShhFgNfXJaKD1ag`。只改页面 `0 令牌与组件`；`1 macOS`、`2 Android` 只读（从中复制节点）。

背景：本任务分两次跑。第一次只做步骤 0 和步骤 1–2 的 A/B/C 区块；第二次做 D 组件。开始前先 get_metadata 看第 0 页：若已有 `A 颜色`、`B 字号`、`C 圆角与间距` 三个新区块（名称不带 "/ Colors" 之类英文后缀）且 `1 macOS` 页"日记"节点为 0，则跳过步骤 0 与 A/B/C，直接做 D。

第 0 页上一版被改坏（组件内容丢失、重叠）。现在 `1 macOS` 页已有从我们自己实现的 web 前端捕获的 16 个画面 Frame（M1…M12），它们就是实际实现的样式。第 0 页要改成与之一致。不要读取或参考 /Applications/Muse.app 或任何 Muse 安装包。

## 步骤
0. 先在 `1 macOS` 页：所有 M 画面 Frame 左侧导航里的"日记"导航项（图标+文字）删除（日记本版本不上），其余不动；改后对每个 M Frame 重新 get_screenshot，覆盖 `/Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prototype/` 下同名文件（M1→m1.png、M1b→m1b.png、M2→m2.png、M3→m3.png、M3b→m3b.png、M4→m4.png … M7b→m7b.png、M10b→m10b.png、M12→m12.png）。
1. get_metadata 读第 0 页和 `1 macOS` 页结构（M Frame ID：M1 20:2、M1b 21:2、M3 22:2、M2 23:2、M3b 27:2、M4 28:2、M5 29:2、M6 30:2、M7 32:2、M7b 33:2、M8 34:2、M9 35:2、M10 37:2、M10b 38:2、M11 39:2、M12 40:2；已知 15 个名为/文字为"日记"的 TEXT 节点，删掉它们及同一导航项里的图标，若导航项是一个容器就删整个容器）。删除第 0 页全部现有顶层节点（含 4 个隐藏节点）。
2. 用 use_figma 在第 0 页重建，区块纵向排列、间距 160、宽 1600，每块一个带 32px 标题的 Frame：
   - A 颜色（Variables 集合 `muse`，mode 浅色/深色，同时画色块 120×80 圆角 16，色块下方两行 13px 灰字：名称、色值；深色组放在 #181819 底板上）。浅色：bg-primary #FCFCFC、bg-secondary #F3F4F5、fill-primary #FFFFFF、fill-tertiary #E9EAEB、sidebar #F2F2F2、text-primary #111112、text-secondary #000409 59%、link/accent #0064D4、accent 渐变 #0064D4→#4553E4、user-bubble #CBE5FF、agent-bubble #E9EAEB、destructive #C01F37、success #008200、warning #C65323、fill-success #22C55E 15%、fill-warning #EAB308 15%。深色：bg-primary #181819、fill-primary #28292B、text-primary #FFFFFF、text-secondary #F2F7FF 53%、accent #4B93FF、user-bubble #0074E8、agent-bubble #252628、destructive #FA4758、success #07B123、warning #F1916E。
   - B 字号：系统字体（中文 Noto Sans SC 或可用中文字体，先 loadFontAsync，失败换可用字体）。页标题 22/Semibold、卡片标题 15/Semibold、正文 15/Regular（聊天气泡 15）、次要 13、说明 12、等宽 12（命令/代码）。字距 -1%。每档一行：标签 | 样例 | 规格，行高足够，不重叠。
   - C 圆角与间距：圆角 8/12/16/22/24/32（×圆角密度 1），超椭圆 cornerSmoothing 0.6；间距单位 4px × spacing-density（桌面 1，窄屏 0.875）；卡片阴影 0 1 2 #0000000A + 0 4 16 #0000000D。用 #E9EAEB 方块展示，标签清楚。
   - D 组件：从 `1 macOS` 页的捕获 Frame 里**复制（clone）**以下真实节点到第 0 页，每个转成 Component（createComponentFromNode），命名如下，横向/网格排布，组件间距 ≥ 48，每个下方 13px 灰字注明来源画面：
     1. `导航栏 / 侧边`（M1 左侧导航：头像、聊天 动态 点子 目标 产物、⌘K、设置；日记本版本不上，复制后删掉"日记"导航项）
     2. `聊天 / 顶部标题`（头像 + 主要聊天 + Muse）
     3. `气泡 / 用户`、`气泡 / agent`（M1）
     4. `工具卡`（M1 记忆/网页两张工具卡，含耗时与对勾）
     5. `链接卡`（M1 Agents SDK 2.0 发布说明）
     6. `输入框`（M1 底部 composer：附件、占位、发送）与 `斜杠菜单`（M1b）
     7. `审批卡`（M2 整张：标题、将发送的正文、改写、详细参数、拒绝 / 允许一次）与 `审批 / 更多决策菜单`（M2 展开的菜单）
     8. `浏览器任务卡`（M3：接管 / 停止任务）
     9. `动态单元卡`（M4 第一张）与 `动态指令弹窗`（M5）
     10. `点子卡`（M6 第一张：分数、四维条、就这么办 / 忽略、赞踩）
     11. `目标行`（M7/M8 左侧目标列表中 on_track、at_risk、behind 各一行，组成 Component Set，属性 状态=正常推进|有风险|落后）
     12. `定时任务表行`（M7 表格一行：运行记录、立即运行、删除）与 `运行记录弹窗`（M7b）
     13. `构件卡`（M9 一张）
     14. `连接状态条`（M12 顶部"已切到本机…"条）
     15. `登录卡`（M11）
     16. `底栏 / 5 tab`（Android）：从 `2 Android` 页已有 Component Set `底栏 / 5 tab` 创建实例放到第 0 页并注明来源（主组件留在原页）；另从 `A1 聊天` 复制 `Android / 顶部栏`（菜单、头像+Muse、设置）、`Android / 输入框` 转成 Component。
     找不到某节点就在 Frame 里按截图层级查子节点名称/文字定位；实在找不到就跳过并记录。
3. get_screenshot 整个第 0 页（或各区块），检查不重叠、不裁切、标签可读；修一次。截图存 `/Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prototype/tokens.png`（返回 URL 就 curl，返回 base64 就解码写入）。
4. 最终输出（简短）：区块与组件清单（各自来源画面）、跳过项、截图路径、错误。不要输出任何 token 或密钥。
