# 任务：personal-ai-muse 原型 · Android 底栏组件与参考帧修复（第 2 页）
你已登录 figma MCP（工具可能延迟加载，先搜索 figma 工具：use_figma、get_metadata、get_screenshot、upload_assets）。文件 fileKey `UmuhRkGShhFgNfXJaKD1ag`，只动页面 `2 Android`（id 1:3）。不要读取或参考 /Applications/Muse.app。不要新画画面。

1. Component Set `底栏 / 5 tab`（61:62，5 个变体 选中=聊天|动态|点子|目标|产物）：把每个变体里的字符图标（▱ ✦ ♧ ⚑ ▤）换成 `figma.createNodeFromSvg` 生成的 24×24 线性图标（stroke #6B6E73 宽 1.75，无填充；选中项 stroke #111112）：聊天=圆角矩形对话气泡带左下尾巴；动态=一大两小四角星闪光；点子=灯泡（圆泡+底座两横线）；目标=旗杆+飘旗；产物=带盖归档盒（上盖矩形+箱体+中间一短横）。每个 tab 宽 82.4，图标中心 x 居中、y=20；文字 13px 居中，y=46，宽 82.4，不能被裁（第一个"聊天"现在被裁）。选中胶囊 64×32 圆角 16 #E9EAEB 居中于图标（y=4）。参考 /Users/yoligehude/Documents/personal-ai-muse/android/screenshots/v2/19-idea-scores.png 底部。
2. 把 A4 点子 61:99、A5 目标 + 定时任务 61:159、A6 产物 61:201 里名为 `底栏 / 5 tab` 的 FRAME 删掉，换成该 Component Set 对应变体（点子/目标/产物）的实例，x=0 y=827。A7（58:7，选中聊天，放在遮罩层下面，即保持遮罩在最上）和 A9（58:70，选中聊天）里名为 `底部五 Tab` 的 FRAME 同样替换。A8 不加。
3. 参考帧 59:2–59:8 现在是 400×300：全部 resize 到 412×915，检查是否有 IMAGE 填充；没有就用 upload_assets（currentPageId=1:3）上传对应截图（按帧名里的文件名，在 /Users/yoligehude/Documents/personal-ai-muse/android/screenshots/v2/ 下）作为 FILL 填充，scaleMode FILL。
4. 对 A1(45:2) A2(45:47) A3(45:112) A7(58:7) A9(58:70) 各 get_screenshot，覆盖 `/Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prototype/a1.png a2.png a3.png a7.png a9.png`（返回 URL 就 curl，base64 就解码写入）。看底栏：5 个图标都可辨认、文字不裁、胶囊对准选中项；不对就修一次。

最终输出（简短）：改动节点、截图路径、仍有的问题、错误。不要输出任何 token 或密钥。
