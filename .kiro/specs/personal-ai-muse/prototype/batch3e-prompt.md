# 任务：personal-ai-muse 原型 · Android A4–A6 内容重建（第 2 页）
你已登录 figma MCP（工具可能延迟加载，先搜索 figma 工具：use_figma、get_metadata、get_screenshot）。文件 fileKey `UmuhRkGShhFgNfXJaKD1ag`，只动页面 `2 Android`（id 1:3）里这三个 Frame：A4 点子 61:99、A5 目标 + 定时任务 61:159、A6 产物 61:201。不要读取或参考 /Applications/Muse.app。

问题：这三帧用绝对定位文字拼的，缺项多、文字重叠（A4 第三张卡标题压正文、按钮文字左对齐；A5 日期换行压字、缺子目标和定时任务卡；A6 卡片标题压摘要、类型图标是空圆）；顶部 Muse 头像表情错位。

断点说明：上一次运行在中途断开，三帧可能已被部分清空或残留半成品。先 get_metadata 看三帧现状，按下面做法从头重建（保留底栏实例）。上次两个脚本错误：顶层帧不是 auto layout 时子节点不能设 layoutSizingHorizontal=FILL（先把内容放进 auto layout 容器再设 FILL）；渐变要用 {type:"GRADIENT_LINEAR", gradientTransform:[[1,0,0],[0,1,0]], gradientStops:[...]}，不要包成 SOLID。每帧单独一次 use_figma 调用，帧之间不互相依赖。

做法：保留各帧里的 `底栏 / 5 tab` 实例（若存在）；删掉其余子节点，然后：
- 顶部：从 `A1 聊天`（45:2）clone 状态栏+顶部栏（头像 + Muse 胶囊 + 设置圆钮；聊天页左上的菜单钮在 A4–A6 不要，截图里没有）放到同位置。
- 页面标题 x=18 y=96，34px Regular #111112（截图里是常规字重）。
- 内容区用 vertical auto layout（x=12，宽 388，itemSpacing 10，卡片白底圆角 22 cornerSmoothing 0.6、1px #E3E5E8 描边、内边距 16），内容溢出底栏的部分被帧裁切即可（clipsContent）。所有文字 textAutoResize=HEIGHT 且在 auto layout 中 FILL 宽度，不得重叠。中文字体 Noto Sans SC（先 loadFontAsync）。
- 文案、结构严格照主截图（按 412 宽换算：截图像素 ÷ 2.62）：
  - A4 主截图 /Users/yoligehude/Documents/personal-ai-muse/android/screenshots/v2/19-idea-scores.png：卡 1 🎯 我可以帮你跟进机票退款 / 灰字 邮件里有 10 月 14 日航班取消确认，但还没看到退款。/ → 起草跟进邮件并追踪到账 / 契合 渐变条 86 + 胶囊"稳妥" / 四维分数行 贴合你 100、价值 75、可行 100、新意 25（细渐变条 #0860F0→#4C4EE8）/ 按钮行：圆形渐变"做"（文字居中白色）、灰胶囊"忽略"、右侧 👍 👎 灰圆钮。卡 2 🧭 把每日简报改成语音版 / 你通勤时常听播客，简报目前只有文字。/ → 每天 8:30 生成 3 分钟音频 / 契合 71 "探索" / 按钮行同上（无四维）。卡 3 🚀 整理 Android 端的崩溃日志 / 最近两次冒烟测试都有 ANR 记录。/ → 汇总堆栈并按频次排序。
  - A5 主截图 /Users/yoligehude/Documents/personal-ai-muse/android/screenshots/v2/23-goals-tree.png：卡 1 绿点 做出个人 AI 助理 + 绿胶囊"进展顺利" + ^ ；绿进度条约 62%；灰字 复刻 Muse 的单用户版本；"最新进展"小标题；两行（左文字、右日期同一行）· Core 冒烟通过 10月27日 14:53、· Android 登录与聊天可用 10月26日 14:53；浅蓝建议块（蓝"建议" + 先跑通 Android 交互细节）；"追踪中的任务" + ⏱ 每日 AI agent 简报 · 下次 10月29日 09:30；左侧竖线缩进的两个子目标：橙点 Android 端交互打磨 + 橙胶囊"有风险" + 橙条约 40%；绿点 macOS 菜单栏端 + 灰胶囊"已暂停" + 绿胶囊"进展顺利" + 绿条约 80%。卡 2 红点 每周运动 3 次 + 红胶囊"落后" + 红条约 30%。然后 22px "定时任务" 标题，下接任务卡：每日 AI agent 简报 / daily@09:00 · 下次 10月29日 09:30 / 绿胶囊"成功" 10月25日 15:53。
  - A6 主截图 /Users/yoligehude/Documents/personal-ai-muse/android/screenshots/v2/30-artifacts-grid.png：标题右侧列表图标；灰色搜索胶囊（放大镜 + 搜索标题、类型、内容）；2 列网格（wrap auto layout 或两列），卡片白底无描边圆角 20、高约 112：浅蓝圆底内蓝色文档图标（用 createNodeFromSvg）+ 灰色类型；15px 粗标题；灰摘要（最多 2 行）；底部灰日期。4 张：文档 Claude Duet 核验笔记 / 两家来源对开放范围说法不一… / 10月28日 13:53；简报 每日 AI agent 简报 · 10/27 / 今天 3 条：Duet 候补、Pixel 后台限制、开源框架 1.0 / 10月27日 14:53；JSON Android 冒烟测试结果 / {"passed": 19} / 10月26日 14:53；网页 周报草稿 / 本周进展与下周计划 / 10月25日 14:53。
- 每帧画完 get_screenshot，覆盖 `/Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prototype/a4.png a5.png a6.png`（返回 URL 就 curl，base64 就解码写入），对照主截图修一次重叠/缺项。

最终输出（简短）：每帧节点 ID、截图路径、与截图的差异、错误。不要输出任何 token 或密钥。
