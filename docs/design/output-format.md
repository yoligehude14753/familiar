# 产出格式：默认出卡片和网页

用户 11-12：「为什么总是生成 word，能生成卡片类内容，或者 html 吗？这样美观一些。就和 today 一样。」

## 为什么以前总出 Word / Markdown

只读库近 14 天：`artifact.create_file` docx 7 次、markdown 5 次、html 2 次，`widget.letter` 只有 6 次；产物 markdown 25 个、docx 8 个。截图里的两张 MD 卡来自 `create_file format=markdown`。原因叠在一起：

1. 共用提示「做东西和交付」只列 Word、PDF、幻灯片、表格四种文件，没说报告、评估、方案该出什么；`create_file` 的 format 又有 markdown 可选。
2. documents skill 写「没说时……要给别人改的用 docx」，评估、方案被当成要给别人改的。
3. 定时任务的收尾块写「内容多就用 artifact.create_file 做成文件」，等于默认 docx。
4. 用 `file.write` 往 outputs/ 写的 .md 在回复结束时自动挂成文件卡。
5. 简报卡没有表格，对比、评估类内容只能退回 Markdown。

## 现在的做法

- **短结果出卡**：`widget.letter` 简报卡，标题、署名、最多 8 条要点（给几条由内容定）、可选一张小表（`table {columns, rows}`，上限在 `policies/output.toml [letter]`）、来源。web `Cards.tsx LetterCard` / Android `ChatCards.kt LetterCard` 画表；卡片外观同动态页的卡。
- **长报告做成网页**：简报卡的全文不再存 Markdown，由 `pam/chat/report_page.py` 排成一页 HTML（要点、表格、正文、来源各一张卡，令牌取自 web styles.css，跟系统深浅色），登记成 kind=html 的产物，卡上 `page:true`，点「打开简报」走产物预览的 HTML 沙箱。页面 CSP：`default-src 'none'; script-src 'none'; style-src 'unsafe-inline'; img-src data: blob:; connect-src 'none'; form-action 'none'; base-uri 'none'`；正文 Markdown 不放行原始 HTML。来源链接是普通外链，点了在系统浏览器打开。
- **文件只在点名时出**：Word、PDF、PPT、表格、Markdown 文件只在他点名、或明说要发给别人改、要打印时出（`create_file` 说明、documents / wide_research skill 同步改）。
- **产出偏好**：设置 › 外观 › 产出偏好，「卡片和网页」（默认）/「文档」。选择存在主机 kv `output.pref`，所有设备一致；RPC `output.prefs.get` / `.set`，事件 `output.prefs.updated`。`pam/output_prefs.prompt_vars` 给出 `output_cards` / `output_documents`，`prompts.REQUIRES` 据此只拼 `shared/output_cards` 或 `shared/output_documents` 其中一块（主聊天、旁聊、子 agent、定时任务、目标 loop 都拼）。选「文档」时长报告默认 docx，短结果照样出卡。

## 没做的

- 已有的 Markdown 简报和 Word 文件不转换。
- 投递回合（proactive_delivery）不带 artifact 工具，不拼这两块。
