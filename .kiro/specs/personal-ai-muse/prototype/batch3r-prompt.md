# 任务：personal-ai-muse 原型 · Android 页重排 A1–A3 + 截图（第 2 页）
你已登录 figma MCP（工具可能延迟加载，先搜索 figma 工具：use_figma、get_metadata、get_screenshot）。文件 fileKey `UmuhRkGShhFgNfXJaKD1ag`，只动页面 `2 Android`（id 1:3）。不要读取或参考 /Applications/Muse.app。

问题：现有列宽 1000 太窄，A2 的 3 张参考帧 + 重建帧与 A3 列重叠。改成列宽 2000（列 n 起点 x = n × 2000），只移动节点、不改内容：
- 列 0（A1）：`A1 标题` 45:172 x=0 y=0；参考帧 `a1 参考 · 05b-tool-running.png` 42:6 x=0、`a1 参考 · 03-slash-menu.png` 42:8 x=452、`a1 参考 · 19-side-chat.png` 42:2 x=904；重建 `A1 聊天` 45:2 x=1356；y 都 = 60。
- 列 1（A2）：`A2 标题` 45:173 x=2000；`a2 参考 · 35-approval-menu.png` 42:5 x=2000、`a2 参考 · 11-notification-approval.png` 42:3 x=2452、`a2 参考 · 05e-approval-allowed.png` 42:7 x=2904；重建 `A2 审批卡` 45:47 x=3356。
- 列 2（A3）：`A3 标题` 45:174 x=4000；`a3 参考 · 14-feed-expanded-reacted.png` 42:4 x=4000、`a3 参考 · 15-feed-generating-skeleton.png` 42:9 x=4452；重建 `A3 动态` 45:112 x=4904。
- 标题文字宽度改为 1800。

然后对三个重建 Frame（45:2、45:47、45:112）各 get_screenshot，分别存到 `/Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prototype/a1.png`、`a2.png`、`a3.png`（返回 URL 就 curl 下载，返回 base64 就解码写入）。与主截图对比：
- A1 对 /Users/yoligehude/Documents/personal-ai-muse/android/screenshots/v2/05b-tool-running.png
- A2 对 /Users/yoligehude/Documents/personal-ai-muse/android/screenshots/v2/35-approval-menu.png
- A3 对 /Users/yoligehude/Documents/personal-ai-muse/android/screenshots/v2/14-feed-expanded-reacted.png
发现明显的错位/溢出/缺项（文字被裁、按钮缺失、tab 栏缺失）就修一次，再重新截图覆盖。

最终输出（简短）：移动结果、三张截图路径、重建与截图的差异、遇到的错误。不要输出任何 token 或密钥。
