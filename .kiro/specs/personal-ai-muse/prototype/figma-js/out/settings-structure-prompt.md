# 任务：personal-ai-muse 原型 · settings-structure（设置页结构与关于）· 执行 use_figma 脚本 settings-structure
这是工作流里的一个单步，只做下面这些：不要检索或写入记忆，不要更新台账或任何文档，不要修改任何文件，不要读取或参考 /Applications/Muse.app。
figma MCP 已登录。在 exec 工具里通过 tools.* 依次调用：
1. const src = await tools.exec_command({cmd: "cat '/Users/yoligehude/Documents/pam-wt-settings-structure/.kiro/specs/personal-ai-muse/prototype/figma-js/out/settings-structure.js'", max_output_tokens: 100000}); 文件共 17312 个字符，src.output 应与之相当，不能被截断。
2. const s = await tools.mcp__figma__create_session({fileKey: "UmuhRkGShhFgNfXJaKD1ag", description: "settings-structure 原型 settings-structure"}); 从返回里取 sessionId。
3. const r = await tools.mcp__figma__use_figma({fileKey: "UmuhRkGShhFgNfXJaKD1ag", sessionId, description: "settings-structure 原型 settings-structure", skillNames: "resource:figma-use", code: src.output}); code 必须是文件原文，不增删字符。
4. const text = (r.content || []).filter(c => c.type === "text").map(c => c.text).join("\n"); 再用 tools.exec_command 原样写进结果文件：await tools.exec_command({cmd: "cat > '/Users/yoligehude/Documents/pam-wt-settings-structure/.kiro/specs/personal-ai-muse/prototype/figma-js/out/settings-structure-raw.txt' <<'AL_EOF'\n" + text + "\nAL_EOF\n"}); 写完最终回答只输出 DONE 和 text 的长度。写文件失败时，才把 text 原样作为最终回答输出。
出错（含 Transport 错误）：同样的调用最多再试 2 次，每次间隔 20 秒；仍失败就把原始错误文字作为最终回答。不要修改脚本。不要输出任何 token 或密钥。
