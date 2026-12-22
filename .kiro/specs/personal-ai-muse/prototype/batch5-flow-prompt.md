# 任务：personal-ai-muse 原型 · 第 3 页流程与原型连线

你已登录 figma MCP（工具可能延迟加载，先搜索 figma 工具：use_figma、get_metadata、get_screenshot）。文件 fileKey `UmuhRkGShhFgNfXJaKD1ag`。只改页面 `3 流程`，以及在 `1 macOS` 页给已有 Frame 加原型交互（reactions），不改它们的内容。不要读取或参考 /Applications/Muse.app。

`1 macOS` 页已有画面 Frame：M1 聊天、M1b 斜杠命令、M2 审批卡、M3 执行中、M3b 云电脑、M4 动态、M5 编辑指令、M6 点子、M7 目标 + 定时任务追踪、M7b 运行记录、M8 目标详情、M9 产物、M10 设置·记忆、M10b Core 状态、M11 登录、M12 本地模式提示。先 get_metadata 拿到它们的节点 ID。

## 1. 第 3 页：流程图
用 use_figma 在 `3 流程` 画 4 行流程（若第 3 页已有同名行 Frame，先删掉再画）。每行一个 Frame（名 `流程 1 …` 等），内含若干步骤卡：每张卡 = 对应 macOS 画面的缩小实例（用 `frame.clone()` 后 rescale 到宽 480，或用 createRectangle 填该 Frame 的导出图片皆可，优先 clone+rescale）+ 下方 15px 说明文字；卡与卡之间用带箭头的连线（createConnector 若不可用就用 vector 线 + 三角箭头），箭头上 13px 标注触发操作。行标题 28px Semibold。
1. 动态 Discuss → 聊天：M4（点单元卡"讨论"）→ M1（新开讨论会话，带该单元上下文）
2. 点子 → 执行 → 产物：M6（点"就这么办"）→ M3（聊天里执行，任务卡）→ M9（产物出现新构件）
3. 定时任务：M1（在聊天里让 agent 建定时任务）→ M7（目标页追踪区出现任务）→ M1（到点后结果消息出现在主聊天，点"查看运行记录"）→ M7b（运行记录）
4. 审批：M1（agent 拟消息）→ M2（审批卡：允许一次 / 更多决策）→ M1（发送完成）
另加一行 `登录与本地模式`：M11 → M1；M12（主 Core 不可用时切到本机，恢复后切回）。

## 2. `1 macOS` 页原型交互
用 Plugin API `setReactionsAsync`（或 reactions 属性）在源 Frame 内对应按钮节点（按文字查找："讨论"、"就这么办"、"运行记录"、"允许一次"、"更多决策"/"···"、"编辑动态指令"、左侧导航"动态/点子/目标/产物/聊天"、"设置"）加 ON_CLICK → NAVIGATE 到目标 Frame：
- M4 "讨论" → M1；M4 "编辑动态指令" → M5
- M6 "就这么办" → M3；M3 → M9 用 M3 中"浏览器"卡或任意任务卡点击
- M7 "运行记录" → M7b
- M2 "允许一次" → M1；M1 输入框 → M1b
- 每个画面左侧导航项 → 对应页（聊天 M1、动态 M4、点子 M6、目标 M7、产物 M9、设置 M10）
找不到的节点跳过并记录。把 M11 设为原型起点（flowStartingPoints）。

## 收尾
- get_screenshot 第 3 页整页，存 `/Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prototype/flow.png`（返回 URL 就 curl，返回 base64 就解码写入）。检查不重叠、箭头指向正确；修一次。
- 最终输出（简短）：画了哪些流程行、加了多少条交互（列出源→目标）、跳过项、截图路径、错误。不要输出任何 token 或密钥。
