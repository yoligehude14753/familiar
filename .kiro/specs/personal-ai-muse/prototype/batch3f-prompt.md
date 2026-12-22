# 任务：执行预写好的 use_figma 脚本，重建 Android A4–A6（第 2 页）
你已登录 figma MCP（工具可能延迟加载，先搜索 figma 工具：use_figma、get_screenshot）。文件 fileKey `UmuhRkGShhFgNfXJaKD1ag`。不要读取或参考 /Applications/Muse.app。

脚本目录：/Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prototype/figma-js/
依次对 a4、a5、a6：
1. 读取 `out/<名>.js` 全文，**原样**作为 use_figma 的 code 参数执行（fileKey 如上）。不要自己改写或重写脚本逻辑。
2. 若报错：看首个真实错误，只在 `lib.js` 或 `<名>.js` 里做最小修复，运行 `sh build.sh <名>` 重新生成 out，再执行。每个画面最多修 3 次。脚本开头会清空该帧（保留底栏实例），所以重跑是幂等的。
3. 成功后对返回的 frame 节点 get_screenshot，存到 `/Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prototype/<名>.png`（返回 URL 就 curl，base64 就解码写入）。
4. 对照主截图（a4: /Users/yoligehude/Documents/personal-ai-muse/android/screenshots/v2/19-idea-scores.png；a5: .../v2/23-goals-tree.png；a6: .../v2/30-artifacts-grid.png）看一眼：若有文字重叠、竖排、溢出卡片，只在脚本里修尺寸/间距数值，重建、重新截图，最多一次。

最终输出（简短）：每个画面成功与否、截图路径、对脚本的改动（文件+一句话）、仍有的差异、错误。不要输出任何 token 或密钥。
