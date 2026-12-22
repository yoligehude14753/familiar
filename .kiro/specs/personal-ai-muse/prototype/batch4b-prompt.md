# 任务：personal-ai-muse 原型 · 第 0 页 D 组件
你已登录 figma MCP（工具可能延迟加载，先搜索 figma 工具：use_figma、get_metadata、get_screenshot）。文件 fileKey `UmuhRkGShhFgNfXJaKD1ag`。只改页面 `0 令牌与组件`；`1 macOS`、`2 Android` 只读（只从中 clone 节点）。不要读取或参考 /Applications/Muse.app。

第 0 页已有 `A 颜色`、`B 字号`、`C 圆角与间距` 三个区块（x=80，到 y≈2340 为止），不要动它们。若第 0 页已有 `D 组件` Frame，先 get_metadata 看已做了哪些组件，只补缺的（断点续做）。

在第 0 页新建 Frame `D 组件`：x=80，y=2500，宽 1600，白底圆角 24，32px 标题"D 组件"（字体 Noto Sans SC Medium，先 loadFontAsync）。组件放在该 Frame 内，按分组纵向排列（分组：导航与输入 / 聊天消息 / 审批与任务 / 动态与点子 / 目标与定时任务 / 产物与状态 / Android），每组一行 18px 灰色组名，组内横向排开，间距 ≥ 48，放不下就换行；Frame 高度随内容。每个组件下方 13px 灰字注明来源画面。
要做的组件：从 `1 macOS` 页（1:2）的捕获 Frame（M1 20:2、M1b 21:2、M2 23:2、M3 22:2、M4 28:2、M5 29:2、M6 30:2、M7 32:2、M7b 33:2、M8 34:2、M9 35:2、M11 39:2、M12 40:2）里**复制（clone）**以下真实节点到第 0 页，每个转成 Component（createComponentFromNode），命名如下，横向/网格排布，组件间距 ≥ 48，每个下方 13px 灰字注明来源画面：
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

分几次 use_figma 调用做（每次 4–6 个组件），每次调用前先查已存在的组件名，存在就跳过，保证重跑幂等。

最后 get_screenshot `D 组件` Frame 存 `/Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prototype/tokens-d.png`，再 get_screenshot 整个第 0 页存 `.../prototype/tokens.png`（返回 URL 就 curl，base64 就解码写入）。检查组件不重叠、来源标签不压组件；修一次。

最终输出（简短）：组件清单（名称、来源画面、节点 ID）、跳过项及原因、截图路径、错误。不要输出任何 token 或密钥。
