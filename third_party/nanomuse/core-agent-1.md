# nanoMuse → PUSE 改写来源：core-agent-1

nanoMuse commit f86708a，GPL-3.0-or-later。

| PUSE 文件 | nanoMuse 原文件 | 改了什么 |
|---|---|---|
| `core/src/pam/tail.py` `pair_tool_calls` | `nanomuse/agent/core.py` `_repair_dangling_tool_calls` | 翻成 OpenAI 消息格式；只改请求副本不落库；结果被插话隔开时挪回调用后面；孤立 / 重复结果丢掉；补的结果写 `{"error":"interrupted"}` 加中英说明 |
| `core/src/pam/tail.py` `classify` / `directive` / `resume_text` | `android/.../agent/InterruptedTailDetector.kt` | Kotlin → Python，按 PUSE 库行（role / tool_calls / meta）判；去掉 CONTINUE_REMINDER（PUSE 没有这条合成提醒）；压缩摘要、空消息不算；PUSE 不给 Resume 按钮，改为下一轮一次性本轮指令（`turn_directives/interrupted_*`），混合执行恢复按尾形补文案 |
| `core/src/pam/context_fit.py` `fit_context` | `nanomuse/agent/context.py` `fit_context` | 按字符而非 token 估算；操作库行格式；钉住本轮输入与压缩摘要；删光可删的仍超时不抛异常、照发并记日志；省略标记写中文并带省略字数 |
| `core/src/pam/turn_tools.py` `preview_args_whole` | `nanomuse/server/webui.py` `_preview_args` | 逐层截字符串、保留 dict/list 结构（原版把非标量 `str()`） |
| `core/src/pam/reply.py` `speakable` 的裸链接 / emoji 部分 | `android/src/ios/Providers/Voice/VoiceTextSanitizer.swift` | Swift → Python 正则；链接短语按中英；只搬裸链接、空描述链接、符号区段三处，其余 Markdown 清理沿用 PUSE 原实现 |
| `core/src/pam/reply.py` `soft_cut` | `android/src/ios/Agent/Speech/ConversationContextTruncator.swift` | Swift → Python；英文句点后须跟空白才算句末（不切 3.14、域名） |
