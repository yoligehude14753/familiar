# 任务：personal-ai-muse 原型 · 设置页 · 给 settings-android-r 画好的 frame 截图
这是工作流里的一个单步：不要检索或写入记忆，不要修改任何文件（只写下面的 shots 文件），不要读取 /Applications 下的安装包。figma MCP 已登录（工具可能延迟加载，先搜索 get_screenshot）。fileKey `UmuhRkGShhFgNfXJaKD1ag`。
下面每行是「名字<TAB>node id」。对每个 node id 调一次 mcp__figma__get_screenshot（fileKey 如上，nodeId 为该 id），把「名字<TAB>node id<TAB>返回的图片链接」逐行追加写入 `/Users/yoligehude/Documents/pam-wt-settings-figma/.kiro/specs/personal-ai-muse/prototype/figma-js/out/settings-android-r-shots.txt`。失败的同样调用最多再试 2 次。不下载图片。最终回答只输出 DONE 和成功张数。
settings/android/R1 设置根页	200:1655
settings/android/R2 账号	200:1872
settings/android/R3 退出登录确认	200:1935
settings/android/R4 注销账号确认	200:2007
