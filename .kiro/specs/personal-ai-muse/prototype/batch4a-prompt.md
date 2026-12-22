# 任务：macOS 页删"日记"导航项 + 第 0 页 A/B/C 令牌区块
你已登录 figma MCP（工具可能延迟加载，先搜索 figma 工具：use_figma、get_metadata、get_screenshot）。文件 fileKey `UmuhRkGShhFgNfXJaKD1ag`。不要读取或参考 /Applications/Muse.app。

## 1. `1 macOS` 页（1:2）删"日记"
日记本版本不上。16 个 M Frame（M1 20:2、M1b 21:2、M3 22:2、M2 23:2、M3b 27:2、M4 28:2、M5 29:2、M6 30:2、M7 32:2、M7b 33:2、M8 34:2、M9 35:2、M10 37:2、M10b 38:2、M11 39:2、M12 40:2）的左侧导航里有"日记"项（已知 15 个文字为"日记"的 TEXT）。用 use_figma：对每个文字为"日记"的 TEXT，找它所在的导航项容器（向上找到"产物"导航项的同级节点：即与含"产物"文字的祖先处于同一父节点的那个祖先），删掉整个容器；若没有这样的容器，就删掉该 TEXT 及同一父节点内与它水平位置重叠、位于其上方 40px 内的图标节点。其余不动。返回每个 Frame 删除的节点数。
然后对 16 个 M Frame 各 get_screenshot，覆盖 `/Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prototype/` 下的 m1.png m1b.png m2.png m3.png m3b.png m4.png m5.png m6.png m7.png m7b.png m8.png m9.png m10.png m10b.png m11.png m12.png（返回 URL 就 curl，base64 就解码写入）。看 m1.png 左侧导航：只剩 聊天 动态 点子 目标 产物，下方 ⌘K、设置，没有残留空图标。

## 2. 第 0 页 A/B/C
读取 `/Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prototype/figma-js/out/tokens-abc.js` 全文，**原样**作为 use_figma 的 code 执行。它会清空第 0 页并重建 A 颜色、B 字号、C 圆角与间距及 `muse` 变量集合。报错时看首个真实错误，只在 `figma-js/tokens-abc.js` 或 `figma-js/lib.js` 做最小修复，`sh /Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prototype/figma-js/build.sh tokens-abc` 重新生成再跑，最多 3 次。成功后 get_screenshot 第 0 页三个区块（或整页），存 `/Users/yoligehude/Documents/personal-ai-muse/.kiro/specs/personal-ai-muse/prototype/tokens-abc.png`；检查文字不重叠、色块下标签可读；有问题只改数值修一次。

最终输出（简短）：每个 M Frame 删除数、截图路径、tokens 脚本是否成功与改动、错误。不要输出任何 token 或密钥。
