# 任务：执行预写好的 use_figma 脚本：第 0 页 D 组件重排、第 3 页流程、macOS 原型交互
你已登录 figma MCP（工具可能延迟加载，先搜索 figma 工具：use_figma、get_screenshot、get_metadata）。文件 fileKey `UmuhRkGShhFgNfXJaKD1ag`。不要读取或参考 /Applications/Muse.app。

脚本目录：/Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prototype/figma-js/
按顺序执行三个脚本：`out/tokens-d-layout.js`、`out/flow.js`、`out/reactions.js`。每个：
1. 读取全文，**原样**作为 use_figma 的 code 参数执行。不要自己改写脚本逻辑。
2. 报错时看首个真实错误，只在对应源文件（`tokens-d-layout.js` / `flow.js` / `reactions.js` 或 `lib.js`）做最小修复，`sh build.sh <名>` 重新生成，再执行。每个脚本最多修 3 次。脚本都是幂等的，可重跑。
3. 记下返回值。

截图（返回 URL 就 curl，base64 就解码写入，存到 /Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prototype/）：
- 第 0 页 `D 组件` Frame → tokens-d.png；整个第 0 页 → tokens.png
- 第 3 页整页 → flow.png
看一眼：D 组件各格不重叠、标签在组件下方；流程行箭头从左指向右、标注在箭头上方、不压画面。明显问题只改脚本里的数值修一次，重跑并重新截图。

最终输出（简短）：三个脚本的返回值（reactions 的 done 与 skipped 列表全文列出）、对脚本的改动、截图路径、错误。不要输出任何 token 或密钥。
