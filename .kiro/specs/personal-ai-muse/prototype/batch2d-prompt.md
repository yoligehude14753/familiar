# 任务：personal-ai-muse 原型 · macOS 网页捕获批次 d

你已登录 figma MCP（工具可能延迟加载，先搜索 figma 工具：generate_figma_design、use_figma、get_metadata、get_screenshot）。文件 fileKey `UmuhRkGShhFgNfXJaKD1ag`，页面 `1 macOS`（页面节点 ID 1:2，以 get_metadata 为准）。只动 `1 macOS` 页。

来源是我们自己实现的 web 前端（macOS App 是同一套 web UI 的外壳），已由本地 mock 在 http://127.0.0.1:18857 提供。不要读取或参考 /Applications/Muse.app 或任何 Muse 安装包。

本批画面（场景键 → Frame 名）：
- M10 → `M10 设置 · 记忆`，文件名 m10
- M10b → `M10b 设置 · Core 状态`，文件名 m10b
- M11 → `M11 登录`，文件名 m11
- M12 → `M12 本地模式提示（已切到本机）`，文件名 m12


## 步骤
1. 先用 get_metadata 看 1 macOS 页现有顶层节点并记下（已有 M1/M1b/M3/M2 等 Frame 与标签，不要动它们）。若页上已有本批同名 Frame，说明上次已画过：该场景跳过，不重复捕获。
2. 对每个场景键调用一次 generate_figma_design（fileKey 如上，nodeId 填 `1 macOS` 页面节点 ID；若该参数报错就省略），各拿一个 captureId。把 {"场景键":"captureId",...} 写入 `/tmp/pam/ids-d.json`。captureId 只写这个文件，不写进其他文件或最终输出。
3. 在 shell 运行：`cd /Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prototype && node capture-web.mjs /tmp/pam/ids-d.json M10,M10b,M11,M12`（脚本按顺序登录 mock、操作到目标状态、注入 capture.js 提交；顺序不要改）。脚本每个场景输出一行 `<键> submitted` 或 `<键> ERROR …`，整次运行约 2–4 分钟，命令超时设 600 秒。某场景 ERROR 就只对它重跑一次 `node capture-web.mjs /tmp/pam/ids-d.json <键>`（需要新 captureId 就先重新生成并更新 json）。
4. 对每个 captureId 按工具说明轮询（每 5 秒，最多 10 次）直到 completed。
5. 用 use_figma：找到本批新生成的捕获 Frame（get_metadata 对比前后），重命名为上面的 Frame 名；排在 `1 macOS` 页：每个画面放进一行，x 从 0 起、间距 200，y 用 3900；每个 Frame 上方 60px 放一个 28px Semibold 标签文字（内容=Frame 名）。不修改已存在的其他 Frame。若捕获 Frame 高度大于 900，保留原高度。
6. 对每个新 Frame 调 get_screenshot，存为 `/Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prototype/<文件名>.png`（文件名见场景表；返回 URL 就 curl 下载，返回 base64 就解码写入）。对照 `/tmp/pam/prev/<场景键>.png`（本地浏览器截图）看是否一致，记录明显差异（字体替换、图标丢失、布局错位）。
7. 最终输出（简短）：每个 Frame 的名称和节点 ID、截图路径、与本地截图的差异、遇到的错误。不要输出任何 token、captureId 或密钥。

