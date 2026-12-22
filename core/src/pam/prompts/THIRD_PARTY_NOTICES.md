# 第三方声明（relationships、skills、tools、subagent 领域）

本文件放在 `core/src/pam/prompts/` 下，随改写过的提示文件一起打进 core 包分发（MIT 要求声明随衍生作品走）。仓库根目录的 `THIRD_PARTY_NOTICES.md` 有同样几行的索引。

下面这些规则是把 OpenClaw 的英文原文翻译后改写进我们的中文提示词或代码契约的，属于衍生作品。OpenClaw 以 MIT 许可证发布，许可证全文附在本文件末尾。下表前三个提示文件开头各有一行 `<!-- 出处：… -->` 注释；`pam.design.text` 加载时只剥掉文件最开头以“出处：”起头的那一个注释，不发给模型。出处同时写在这里和 `REGISTRY.toml` 的 `source` 字段。

来源：OpenClaw，本机 `~/Documents/openclaw-src`，提交 `c8a27378eecac4f7cb82110f682ca0284d0493a9`（2026-10-29）。

| 我们的文件 | 哪一句 / 哪条规则 | OpenClaw 原文件 | 怎么改的 |
|---|---|---|---|
| core/src/pam/prompts/steps/rel_pages.md | "合并要有用户的原话或可靠出处说明是同一个人，名字相近不够" | docs/plugins/knowledge/corrections.md（Confirm identity before merging） | 翻译后改写成人物页合并的条件 |
| core/src/pam/prompts/steps/rel_judge.md | "有 merge_into 的，核对有没有用户原话或可靠出处说明两页是同一个人，名字相近不够" | 同上 | 翻译后改写成审查读法的一项 |
| core/src/pam/prompts/blocks/shared/skills_connectors.md | "按任务目标和有区分度的词搜一次""动手前最多先读一个，路径照列表或搜索结果写，不要自己编" | src/agents/system-prompt-skills.ts（Search by the task goal and distinctive terms / Up-front max one. Never invent paths.） | 翻译后改写进决策树 |
| core/src/pam/tools/skills/skills.py `Skills.find`、`prompt_list` | 搜索结果契约：默认 5、最多 20、只返回名字位置短描述、has_more、精确名排第一；超预算先保名字和路径再放描述 | docs/tools/skills.md（Search installed skills / Token impact） | 照这个契约自己实现，数值进 policies/skills.toml |
| core/src/pam/tools/skills/skills.py `Skills.validate`、policies/skills.toml | 描述约 160、SKILL.md 上限 40000 字节、拒绝写入密钥 | docs/tools/skill-workshop.md | 数值照用，中文描述按字符算；密钥形状自定 |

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

---

# tools、subagent 领域（B:tools-subagent-prompts）

下面这些规则取自 grok-build（Apache-2.0）、OpenClaw（MIT）、Hermes Agent（MIT），经中文翻译并改写措辞后写进 `blocks/shared/{tools,approvals,subagents}.md`、`blocks/subagent/*.md`、`browser/worker.md`，属于修改后再分发，随 core 包一起打包。这些文件开头各有一行 `<!-- 出处：… -->` 注释（`pam.design.text` 加载时剥掉）。Apache-2.0 第 4 条要求随衍生作品附许可证副本并标明改过：许可证全文附在下面；OpenClaw 的 MIT 全文见本文件上半部分。仓库根目录 `THIRD_PARTY_NOTICES.md` 有同样的索引。

| 项目 | 许可证 | 版本 | 原文件与段落 | 我们的单元 | 改了什么 |
|---|---|---|---|---|---|
| xai-org/grok-build | Apache-2.0（Copyright 2023-2026 SpaceXAI） | commit 2bdd1d6a（SOURCE_REV 559751f） | `crates/codegen/xai-grok-agent/templates/prompt.md` 的 `<dangerous_actions>` 第 3、4 条 | `tools.approvals` 第 4、7 条 | 中文改写：授权只在所述范围内有效；缺少草稿工具不等于可以发送 |
| xai-org/grok-build | 同上 | 同上 | 同文件 `<work_policy>`、`<communication>` | `tools.usage`、`subagent.reporting_back` | 中文改写：只有工具输出支持才能说做完了；读者没看过你的工具调用 |
| xai-org/grok-build | 同上 | 同上 | `crates/codegen/xai-grok-agent/templates/subagent_prompt.md` 段序 | `subagent.identity` | 只取“精简身份 → 工作规则 → 回报”的段序 |
| openclaw/openclaw | MIT（Copyright 2026 OpenClaw Foundation） | main @ 6ee2a38 | `docs/reference/templates/AGENTS.md` Red Lines 第 1、4 条 | `tools.approvals` 第 8、9 条；`tools.browser_worker` 私人信息一条 | 中文改写：私人数据只给用户指定的人或服务；可恢复优于彻底删除 |
| openclaw/openclaw | 同上 | 同上 | `docs/reference/templates/AGENTS.md` Session Ownership 第 2 段；`docs/tools/subagents.md` 默认值 | `subagent.dispatch`；`policies/subagent.toml` | 中文改写：子任务交回阻塞只是结束了它那一轮；取 maxChildrenPerAgent=5、runTimeoutSeconds=900 两个默认值 |
| NousResearch/hermes-agent | MIT（Copyright 2025 Nous Research） | main @ fcc26fb | `tools/delegate_tool.py` 的 `DELEGATE_TASK_SCHEMA`（goal / context 字段说明） | `subagent.dispatch` | 中文改写：子任务要自足、共用背景每个任务各写一遍、不要原样转手 |
| NousResearch/hermes-agent | 同上 | 同上 | `tools/delegate_tool_progress.py` 的 `_COMPLETION_INSTRUCTIONS`、`_ORCHESTRATOR_BLOCK`、`_LEAF_CHILDREN_NOTE` | `subagent.reporting_back`、`subagent.spawn_coordinator`、`subagent.spawn_leaf` | 中文改写：回报写做了什么、发现什么、文件、问题，先给结果；协调者对汇总负责；叶子不能再派 |

## Apache License 2.0（xai-org/grok-build）

Copyright 2023-2026 SpaceXAI


                                 Apache License
                           Version 2.0, January 2004
                        http://www.apache.org/licenses/

   TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION

   1. Definitions.

      "License" shall mean the terms and conditions for use, reproduction,
      and distribution as defined by Sections 1 through 9 of this document.

      "Licensor" shall mean the copyright owner or entity authorized by
      the copyright owner that is granting the License.

      "Legal Entity" shall mean the union of the acting entity and all
      other entities that control, are controlled by, or are under common
      control with that entity. For the purposes of this definition,
      "control" means (i) the power, direct or indirect, to cause the
      direction or management of such entity, whether by contract or
      otherwise, or (ii) ownership of fifty percent (50%) or more of the
      outstanding shares, or (iii) beneficial ownership of such entity.

      "You" (or "Your") shall mean an individual or Legal Entity
      exercising permissions granted by this License.

      "Source" form shall mean the preferred form for making modifications,
      including but not limited to software source code, documentation
      source, and configuration files.

      "Object" form shall mean any form resulting from mechanical
      transformation or translation of a Source form, including but
      not limited to compiled object code, generated documentation,
      and conversions to other media types.

      "Work" shall mean the work of authorship, whether in Source or
      Object form, made available under the License, as indicated by a
      copyright notice that is included in or attached to the work
      (an example is provided in the Appendix below).

      "Derivative Works" shall mean any work, whether in Source or Object
      form, that is based on (or derived from) the Work and for which the
      editorial revisions, annotations, elaborations, or other modifications
      represent, as a whole, an original work of authorship. For the purposes
      of this License, Derivative Works shall not include works that remain
      separable from, or merely link (or bind by name) to the interfaces of,
      the Work and Derivative Works thereof.

      "Contribution" shall mean any work of authorship, including
      the original version of the Work and any modifications or additions
      to that Work or Derivative Works thereof, that is intentionally
      submitted to Licensor for inclusion in the Work by the copyright owner
      or by an individual or Legal Entity authorized to submit on behalf of
      the copyright owner. For the purposes of this definition, "submitted"
      means any form of electronic, verbal, or written communication sent
      to the Licensor or its representatives, including but not limited to
      communication on electronic mailing lists, source code control systems,
      and issue tracking systems that are managed by, or on behalf of, the
      Licensor for the purpose of discussing and improving the Work, but
      excluding communication that is conspicuously marked or otherwise
      designated in writing by the copyright owner as "Not a Contribution."

      "Contributor" shall mean Licensor and any individual or Legal Entity
      on behalf of whom a Contribution has been received by Licensor and
      subsequently incorporated within the Work.

   2. Grant of Copyright License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      copyright license to reproduce, prepare Derivative Works of,
      publicly display, publicly perform, sublicense, and distribute the
      Work and such Derivative Works in Source or Object form.

   3. Grant of Patent License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      (except as stated in this section) patent license to make, have made,
      use, offer to sell, sell, import, and otherwise transfer the Work,
      where such license applies only to those patent claims licensable
      by such Contributor that are necessarily infringed by their
      Contribution(s) alone or by combination of their Contribution(s)
      with the Work to which such Contribution(s) was submitted. If You
      institute patent litigation against any entity (including a
      cross-claim or counterclaim in a lawsuit) alleging that the Work
      or a Contribution incorporated within the Work constitutes direct
      or contributory patent infringement, then any patent licenses
      granted to You under this License for that Work shall terminate
      as of the date such litigation is filed.

   4. Redistribution. You may reproduce and distribute copies of the
      Work or Derivative Works thereof in any medium, with or without
      modifications, and in Source or Object form, provided that You
      meet the following conditions:

      (a) You must give any other recipients of the Work or
          Derivative Works a copy of this License; and

      (b) You must cause any modified files to carry prominent notices
          stating that You changed the files; and

      (c) You must retain, in the Source form of any Derivative Works
          that You distribute, all copyright, patent, trademark, and
          attribution notices from the Source form of the Work,
          excluding those notices that do not pertain to any part of
          the Derivative Works; and

      (d) If the Work includes a "NOTICE" text file as part of its
          distribution, then any Derivative Works that You distribute must
          include a readable copy of the attribution notices contained
          within such NOTICE file, excluding those notices that do not
          pertain to any part of the Derivative Works, in at least one
          of the following places: within a NOTICE text file distributed
          as part of the Derivative Works; within the Source form or
          documentation, if provided along with the Derivative Works; or,
          within a display generated by the Derivative Works, if and
          wherever such third-party notices normally appear. The contents
          of the NOTICE file are for informational purposes only and
          do not modify the License. You may add Your own attribution
          notices within Derivative Works that You distribute, alongside
          or as an addendum to the NOTICE text from the Work, provided
          that such additional attribution notices cannot be construed
          as modifying the License.

      You may add Your own copyright statement to Your modifications and
      may provide additional or different license terms and conditions
      for use, reproduction, or distribution of Your modifications, or
      for any such Derivative Works as a whole, provided Your use,
      reproduction, and distribution of the Work otherwise complies with
      the conditions stated in this License.

   5. Submission of Contributions. Unless You explicitly state otherwise,
      any Contribution intentionally submitted for inclusion in the Work
      by You to the Licensor shall be under the terms and conditions of
      this License, without any additional terms or conditions.
      Notwithstanding the above, nothing herein shall supersede or modify
      the terms of any separate license agreement you may have executed
      with Licensor regarding such Contributions.

   6. Trademarks. This License does not grant permission to use the trade
      names, trademarks, service marks, or product names of the Licensor,
      except as required for reasonable and customary use in describing the
      origin of the Work and reproducing the content of the NOTICE file.

   7. Disclaimer of Warranty. Unless required by applicable law or
      agreed to in writing, Licensor provides the Work (and each
      Contributor provides its Contributions) on an "AS IS" BASIS,
      WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or
      implied, including, without limitation, any warranties or conditions
      of TITLE, NON-INFRINGEMENT, MERCHANTABILITY, or FITNESS FOR A
      PARTICULAR PURPOSE. You are solely responsible for determining the
      appropriateness of using or redistributing the Work and assume any
      risks associated with Your exercise of permissions under this License.

   8. Limitation of Liability. In no event and under no legal theory,
      whether in tort (including negligence), contract, or otherwise,
      unless required by applicable law (such as deliberate and grossly
      negligent acts) or agreed to in writing, shall any Contributor be
      liable to You for damages, including any direct, indirect, special,
      incidental, or consequential damages of any character arising as a
      result of this License or out of the use or inability to use the
      Work (including but not limited to damages for loss of goodwill,
      work stoppage, computer failure or malfunction, or any and all
      other commercial damages or losses), even if such Contributor
      has been advised of the possibility of such damages.

   9. Accepting Warranty or Additional Liability. While redistributing
      the Work or Derivative Works thereof, You may choose to offer,
      and charge a fee for, acceptance of support, warranty, indemnity,
      or other liability obligations and/or rights consistent with this
      License. However, in accepting such obligations, You may act only
      on Your own behalf and on Your sole responsibility, not on behalf
      of any other Contributor, and only if You agree to indemnify,
      defend, and hold each Contributor harmless for any liability
      incurred by, or claims asserted against, such Contributor by reason
      of your accepting any such warranty or additional liability.

   END OF TERMS AND CONDITIONS

   APPENDIX: How to apply the Apache License to your work.

      To apply the Apache License to your work, attach the following
      boilerplate notice, with the fields enclosed by brackets "[]"
      replaced with your own identifying information. (Don't include
      the brackets!)  The text should be enclosed in the appropriate
      comment syntax for the file format. We also recommend that a
      file or class name and description of purpose be included on the
      same "printed page" as the copyright notice for easier
      identification within third-party archives.

   Copyright [yyyy] [name of copyright owner]

   Licensed under the Apache License, Version 2.0 (the "License");
   you may not use this file except in compliance with the License.
   You may obtain a copy of the License at

       http://www.apache.org/licenses/LICENSE-2.0

   Unless required by applicable law or agreed to in writing, software
   distributed under the License is distributed on an "AS IS" BASIS,
   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
   See the License for the specific language governing permissions and
   limitations under the License.

---

## MIT License（NousResearch/hermes-agent）

Copyright (c) 2025 Nous Research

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

---

# context 领域（会话压缩摘要）

`steps/compaction.md`、`steps/compaction_update.md` 是把 pi-coding-agent 的英文摘要提示词翻译后改写成中文、并加上我们的硬要求（标识符逐字照抄、未完成标明、不补不推测、用对话本身的语言、不接着对话说）而成，属于衍生作品；`turn/compaction_summary.py` 的对话序列化格式与工具结果 2000 字截断照 pi 的 `serializeConversation`。两个提示文件开头各有一行 `<!-- 出处：… -->` 注释（`pam.design.text` 加载时剥掉）。

| 项目 | 许可证 | 版本 | 原文件与段落 | 我们的单元 | 改了什么 |
|---|---|---|---|---|---|
| earendil-works/pi（npm `@earendil-works/pi-coding-agent`） | MIT（package.json：author Mario Zechner，license MIT） | 1.6.0 | `dist/core/compaction/compaction.js` 的 `SUMMARIZATION_PROMPT` | `context.compaction` | 中文改写六节格式；改成按 JSON 字段交，文字由代码拼 |
| 同上 | 同上 | 同上 | 同文件 `UPDATE_SUMMARIZATION_INSTRUCTIONS` / `UPDATE_SUMMARIZATION_PROMPT` | `context.compaction_update` | 中文改写增量更新规则；上次摘要放 `<previous-summary>` |
| 同上 | 同上 | 同上 | `dist/core/compaction/utils.js` 的 `serializeConversation`、`TOOL_RESULT_MAX_CHARS` | `turn/compaction_summary.py` | 中文 / 英文角色标签；按库行序列化；附件只给说明行 |

## MIT License（earendil-works/pi）

Copyright (c) Mario Zechner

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
