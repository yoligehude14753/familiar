# nanoMuse 搬运记录：core-agent-2

来源：nanoMuse（GPL-3.0-or-later），commit `f86708a`。代码里对应位置有一行「出处」注释。

| PUSE 文件 | nanoMuse 原文件 | 改了什么 |
| --- | --- | --- |
| `core/src/pam/uploads.py` `scaled_image` | `nanomuse/llm/vision.py` `_encoded` | 长边 1568 / 2 Mpx 上限沿用；加 EXIF 方向转正、带透明的 PNG 保留 PNG、动图不缩、按 (路径, mtime, 大小) 缓存，缩完仍超 4 MB 不送 |
| `core/src/pam/textclip.py` `clip_middle` | `nanomuse/schema.py` `ToolResult.for_model` | 留头 10k + 留尾 2k，省略提示按界面语言出中文或英文 |
| `core/src/pam/textclip.py` `preview_args_capped` | `nanomuse/server/webui.py` `_preview_args` | 保留嵌套结构；长列表也截；只用于 `delta.tool_started` 事件，回合里仍是完整参数 |
| `core/src/pam/shell_warn.py` | `nanomuse/tools/shell.py` `_DANGEROUS` / `_spliced` | 只出 `warnings`（中英文标签），不改审批面；只看 `exec.run` 的 shell 命令 |
| `core/src/pam/llm.py` `request_size_line` | `nanomuse/llm/openai_chat.py` 请求体积日志 | 每次请求 debug 一行；HTTP 413 时升为 warning |
| `core/src/pam/config.py` `env_overrides` | `nanomuse/config.py` `NANOMUSE_<SECTION>_<KEY>` | 前缀改 `PAM__`、段与键之间双下划线（避开现有 `PAM_BROWSER_MODE` 等）；原值是字符串的保持字符串，其余按 TOML 字面量解析 |
| `core/src/pam/goals.py` `parent_ready` | `nanomuse/goals/store.py` 步骤全部完成即完成 | 不自动关父目标，只在工具结果里提示模型去问用户 |
| `core/src/pam/data_controls.py` 导出 | `nanomuse/server/data_export.py` `_read_file` / `_write_entry` | `O_NOFOLLOW` + fstat 只收普通文件、时间戳夹到 1980–2107；不设单文件 64 MB 上限，改为流式写入；跳过的文件记进 manifest；zip 0600 |
| `web/src/lib/notifyPrefs.ts` `browserAuth` | `web/src/push.ts` PushState | 只借「非安全上下文单列 insecure」的分法，不做 Web Push |
| `web/src/lib/fileMentions.ts` | `web/src/components/Markdown.tsx` `matchFile` / `markFiles` | 原样搬两个纯函数；新增 `chipFiles` 在 marked 输出的 HTML 上加芯片类（PUSE 用 marked + DOMPurify，不是 React 组件树） |
| `web/src/lib/settingsRows.ts` `searchSettings` / `findHit` | `web/src/settings-search.ts` | 思路：分区标题 + 分区内词命中、TreeWalker 找字高亮；PUSE 放进全局搜索的「设置」分组，关键词表按 PUSE 子页自写 |
