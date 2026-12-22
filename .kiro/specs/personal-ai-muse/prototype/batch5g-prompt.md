# 任务：执行预写好的 use_figma 脚本：第 0 页 D 组件重排（第二版）+ 补一条原型交互
你已登录 figma MCP（工具可能延迟加载，先搜索 figma 工具：use_figma、get_screenshot）。文件 fileKey `UmuhRkGShhFgNfXJaKD1ag`。不要读取或参考 /Applications/Muse.app。

脚本目录：/Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prototype/figma-js/
上一版 D 组件重排后，组件里克隆来的子节点越出组件边界、压住标签。新版脚本先把每个组件尺寸撑到子孙实际范围再放进格子。
依次执行 `out/tokens-d-layout.js`、`out/reactions.js`：读取全文，**原样**作为 use_figma 的 code 执行。报错时看首个真实错误，只在对应源文件或 `lib.js` 做最小修复，`sh build.sh <名>` 重新生成再执行，每个最多 3 次。记下返回值。

然后 get_screenshot 第 0 页 `D 组件` Frame → `/Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prototype/tokens-d.png`，整个第 0 页 → `tokens.png`（返回 URL 就 curl，base64 就解码写入）。

看 tokens-d.png：若仍有某个组件越出灰色格子或压住标签，对那个组件（只改第 0 页的组件本身）用 use_figma 做最小修正：把越界的子节点挪回组件内，或把组件 clipsContent 设为 true 并 resize 到原画面中该元素的可见尺寸；然后重跑 `out/tokens-d-layout.js`（幂等）并重新截图。最多一轮。

最终输出（简短）：两个脚本返回值（fitted 列表、reactions 的 count 与 skipped）、额外修正了哪些组件、截图路径、错误。不要输出任何 token 或密钥。
