# 第三方声明（persona 模板）

`prompts/persona/templates/` 下的部分模板改编自 OpenClaw 的工作区模板。OpenClaw 以 MIT 许可证发布，许可证全文附在本文件末尾。

| 我们的模板 | OpenClaw 原文件 | 提交 | 改了什么 |
|---|---|---|---|
| SOUL.md | docs/reference/templates/SOUL.md | c234ee35 | 只取 Core Truths、Vibe、Continuity 的结构和几条意思；用自己的话写成"说话方式""不做的事"，加「用户定下的」一节；有中文版 |
| IDENTITY.md | docs/reference/templates/IDENTITY.md | c234ee35 | 改成"标签：值"一行一项；按 Muse 身份字段增加描述、一句话；有中文版 |
| AGENTS.md | AGENTS.md 模板 | c234ee35 | 删节为"约定""教训"两节 |
| USER.md | docs/reference/templates/USER.md | 2fb9c7e3e586 | 字段改为名字、称呼、代词、时区、头像，加"他在意的事"一节 |
| TOOLS.md | docs/reference/templates/TOOLS.md | f7d7148cf047 | 删节为一段说明 |
| HEARTBEAT.md | docs/reference/templates/HEARTBEAT.md | f7d7148cf047 | 删节为一段说明；注释里的两条示例是自己写的 |

出处只写在本文件，模板正文和注释里不写。每个模板只有标题下面一段开头注释，设置页编辑时不显示（web `Memory.tsx` 和 Android `MemoryScreen.kt` 的 split 只藏 frontmatter、`#` 标题和紧跟的注释，正文中间的注释会露出来，所以模板正文里不放注释）；但文件本身可以用别的方式打开，注释里也不写内部信息。模板里给模型和用户看的说明写在 HTML 注释中；常驻文件注入模型前会去掉注释（policies/persona.toml `standing.strip_html_comments`），不占提示。

---

MIT License

Copyright (c) 2026 OpenClaw Foundation

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
