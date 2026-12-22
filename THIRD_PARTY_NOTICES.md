# 第三方声明（tools / subagent 提示词）

`core/src/pam/prompts/blocks/` 下 tools、subagent 领域的部分规则，意思取自下列开源项目，经中文翻译并改写措辞后使用（属于修改后再分发）。没有整段照搬原文。每条单元的出处也写在 `core/src/pam/prompts/REGISTRY.toml` 的 `source` 字段里。persona 模板对 OpenClaw 的改编另见 `core/src/pam/prompts/persona/templates/THIRD_PARTY_NOTICES.md`。

| 项目 | 许可证 | 版本 | 原文件与段落 | 我们的单元 | 改了什么 |
|---|---|---|---|---|---|
| xai-org/grok-build | Apache-2.0（Copyright 2023-2026 SpaceXAI） | commit 2bdd1d6a（SOURCE_REV 559751f） | `crates/codegen/xai-grok-agent/templates/prompt.md` 的 `<dangerous_actions>` 第 3、4 条 | `tools.approvals` 第 4、7 条 | 中文改写：授权只在所述范围内有效；缺少草稿工具不等于可以发送 |
| xai-org/grok-build | 同上 | 同上 | 同文件 `<work_policy>`、`<communication>` | `tools.usage`、`subagent.reporting_back` | 中文改写：只有工具输出支持才能说做完了；读者没看过你的工具调用 |
| xai-org/grok-build | 同上 | 同上 | `crates/codegen/xai-grok-agent/templates/subagent_prompt.md` 段序 | `subagent.identity` | 只取“精简身份 → 工作规则 → 回报”的段序 |
| openclaw/openclaw | MIT（Copyright 2026 OpenClaw Foundation） | main @ 6ee2a38 | `docs/reference/templates/AGENTS.md` Red Lines 第 1、4 条 | `tools.approvals` 第 8、9 条；`tools.browser_worker` 私人信息一条 | 中文改写：私人数据只给用户指定的人或服务；可恢复优于彻底删除 |
| openclaw/openclaw | 同上 | 同上 | `docs/reference/templates/AGENTS.md` Session Ownership 第 2 段；`docs/tools/subagents.md` 默认值 | `subagent.dispatch`；`policies/subagent.toml` | 中文改写：子任务交回阻塞只是结束了它那一轮；取 maxChildrenPerAgent=5、runTimeoutSeconds=900 两个默认值 |
| NousResearch/hermes-agent | MIT（Copyright 2025 Nous Research） | main @ fcc26fb | `tools/delegate_tool.py` 的 `DELEGATE_TASK_SCHEMA`（goal / context 字段说明） | `subagent.dispatch` | 中文改写：子任务要自足、共用背景每个任务各写一遍、不要原样转手 |
| NousResearch/hermes-agent | 同上 | 同上 | `tools/delegate_tool_progress.py` 的 `_COMPLETION_INSTRUCTIONS`、`_ORCHESTRATOR_BLOCK`、`_LEAF_CHILDREN_NOTE` | `subagent.reporting_back`、`subagent.spawn_coordinator`、`subagent.spawn_leaf` | 中文改写：回报写做了什么、发现什么、文件、问题，先给结果；协调者对汇总负责；叶子不能再派 |
| openclaw/openclaw | MIT（Copyright 2026 OpenClaw Foundation） | commit c8a27378 | `apps/shared/OpenClawKit/Sources/OpenClawChatUI/OpenClawMascotAnimator.swift`（微行为、点击阶梯、动作时长、注视平滑）、`OpenClawMascotView.swift` 与 `ui/src/components/openclaw-mascot.tsx`（播放门控、静态降级）、`apps/android/wear/.../WearTalkAvatar.kt`（动画缩放判定、dt 夹值）、`src/channels/status-reactions.ts`（去抖时序） | `policies/avatar.toml`；web `components/soul/motion.ts`、`defaults.json`；Android `ui/soul/SoulMotion.kt`、`assets/soul_avatar.json`（B:soul-avatar） | 改编算法与数值，代码自己写；龙虾造型、配色、触角、钳子等角色元素不用 |
| openclaw/openclaw | MIT（Copyright 2026 OpenClaw Foundation） | main @ c8a27378 | `src/security/external-content.ts` 的 `wrapExternalContent`、`replaceMarkers`、`MARKER_CHAR_FOLDS`、`sanitizeModelSpecialTokens`；`src/logging/secret-redaction-registry.ts` | `core/src/pam/guard/safety.py`（`safety.policy` 的 [injection]、[secrets]） | Python 重写：每次随机 id 的外部内容标记、全角/零宽折叠后替换伪造标记、替换模型特殊 token、登记已知密钥精确值后替换；标记文字改成中文、加了用户资料标记 |
| openclaw/openclaw | MIT（Copyright 2026 OpenClaw Foundation） | main @ c8a27378 | `docs/reference/templates/AGENTS.md` 第 93 行（发一条想清楚的回复，不发好几条碎片） | `reply.message_breaks` 第 3 条 | 中文改写：一个答案不拆碎，拆出来的每个气泡单独读也要通顺（B:reply-style） |

| openclaw/openclaw | MIT（Copyright 2026 OpenClaw Foundation） | commit c8a27378 | `docs/plugins/knowledge/corrections.md`（Confirm identity before merging） | `relationships.pages`（`steps/rel_pages.md`）、`relationships.judge`（`steps/rel_judge.md`） | 中文改写：合并人物页要有用户原话或可靠出处说明是同一个人，名字相近不够；审查照这条核对 merge_into |
| openclaw/openclaw | 同上 | 同上 | `src/agents/system-prompt-skills.ts`（Search by the task goal / Up-front max one / Never invent paths） | `skills.skills_connectors`（`blocks/shared/skills_connectors.md`） | 中文改写进 skill 决策树：按目标和有区分度的词搜、动手前最多先读一个、路径不编 |
| openclaw/openclaw | 同上 | 同上 | `docs/tools/skills.md`（Search installed skills / Token impact）、`docs/tools/skill-workshop.md` | `core/src/pam/tools/skills/skills.py` 的 `Skills.find`、`prompt_list`、`validate`；`policies/skills.toml` | 照契约自己实现：默认 5 最多 20、has_more、精确名第一、超预算先保名字和路径；描述 160、正文 40000 字节、拒绝密钥 |

relationships、skills 这几行的逐条对照和 MIT 全文另见 `core/src/pam/prompts/THIRD_PARTY_NOTICES.md`（随 core 包分发）。rel_pages、rel_judge、skills_connectors 三个文件开头有一行出处注释，`pam.design.text` 只剥文件最开头以“出处：”起头的那一个注释，不发给模型。

tools、subagent 的提示词文件开头各有一行出处注释（`pam.design.text` 加载时剥掉，不进 system prompt）。这几行的对照表和 Apache-2.0、Hermes MIT 全文也附在 `core/src/pam/prompts/THIRD_PARTY_NOTICES.md`，随 core 包分发。

## 界面图标（Lucide）

`design/icons/svg/` 下除 `menu.svg`、`ring.svg` 外的 SVG 都来自 [Lucide](https://github.com/lucide-icons/lucide) `lucide-static@1.64.0`。许可证是 ISC，其中一部分图标源自 Feather，许可证是 MIT。两份许可证全文见 `design/icons/LICENSE-lucide.txt`。由这些 SVG 生成的 `web/src/components/Icon.tsx` 和 `android/app/src/main/java/dev/yoli/pam/ui/FamiliarIcons.kt` 只把描边改为 1.5，图形没有改动。规则见 `docs/design/icons.md`。

## iOS 打包（nanoMuse）

`ios/fastlane/Fastfile` 和 `.github/workflows/ios.yml` 改编自 [nanoMuse](https://github.com/nano-muse/nanoMuse) 的 `android/src/ios/fastlane/Fastfile`（`beta` lane：临时钥匙串、导入 WWDR 中间证书和分发证书、用 App Store Connect API Key 取描述文件、`build_app` 手动签名导出、`upload_to_testflight` 只发内部测试）与 `.github/workflows/ios-testflight.yml`、`ios-check.yml`（无签名设备构建）。许可证 GPL-3.0-or-later，与本仓库相同。改了什么：单 target、工程由 XcodeGen 生成、证书私钥和 API Key 从 GitHub secrets 读、版本号取 `VERSION`、build 号按 HEAD 提交时间推导；去掉了 iSH/FFmpeg 等原生依赖步骤和外部测试 lane。


---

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

## MIT License（openclaw/openclaw）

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

## MIT License（modelcontextprotocol/python-sdk）

`core/src/pam/tools/mcp/mcp_client.py` 的 `INHERITED_ENV` / `default_env` 照抄 `mcp/client/stdio/__init__.py` 的 `DEFAULT_INHERITED_ENV_VARS` 与 `get_default_environment`；0.3.9.36 起 MCP 客户端的协议层直接依赖这个 SDK（`mcp==2.3.0`，`core/pyproject.toml`），HTTP 客户端的构造照 `mcp/shared/_httpx_utils.py` 的 `create_mcp_http_client`（另加 `trust_env=False`）。

Copyright (c) 2024 Anthropic, PBC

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

## iPhone 操控版：进程内自动化（Poki，ios-ctl-core）

`ios/FamiliarControl/Automation/` 和 `ios/FamiliarKit/Sources/FamiliarKit/Control/` 里下列文件搬自或改写自 [Poki](https://github.com/JosssphZhou/poki) commit `291a904c42930b7b6a5efd3e92235ce97ca07349`，Copyright (c) 2026 Joseph Zhou and contributors，许可证 AGPL-3.0-only（全文 `ios/FamiliarControl/Automation/LICENSE-poki.txt`）。每个文件开头写了原文件路径和改了什么。这些文件只编进操控版（`FamiliarControl` target）；操控版和标准版共用的 GPL-3.0-or-later 源码与它们合在一起分发时，按 GPL-3.0 第 13 条 / AGPL-3.0 第 13 条，操控版整体还要守 AGPL-3.0 的条款（含经网络交互时提供源码）。

| 我们的文件 | 原文件 | 方式 |
|---|---|---|
| `Automation/Native/InProcess.h`、`InProcess.m` | `native/ios-app/Poki/Native/InProcess.h`、`.m` | 搬：日志前缀和事件名改成 Familiar，XML 多给 enabled / selected / focused，加三个预检用的方法 |
| `Automation/Native/RecoveredNative.h`、`RecoveredNative.m` | `native/ios-app/Poki/Native/RecoveredNative.h`、`.m` | 搬：加载库拆成单独方法，环境变量改名 |
| `Automation/XCTestAutomation.swift` | `native/ios-app/Poki/Runtime/InProcessWDA.swift`、`App/AppModel.swift`（空闲、等密码），PokiCore `Computer.swift`、`Actions.swift`（读屏、打字分段） | 改写 |
| `Automation/TextFromPicture.swift` | PokiCore `TextRecognition.swift` | 改写 |
| `FamiliarKit/.../Control/Humanize.swift` | PokiCore `Humanize.swift` | 改写：参数和分布不变 |
| `FamiliarKit/.../Control/PictureSketch.swift` | PokiCore `Picture.swift` | 改写 |
| `FamiliarKit/.../Control/ScreenNumbering.swift` | PokiCore `Screen.swift`、`Layout.swift`、`Computer.swift` | 改写 |
| `FamiliarKit/.../Control/PictureText.swift` | PokiCore `Computer.swift` | 改写 |

`AutomationPolicy.swift`（OpenGate 的规则来自 `InProcessWDA.swift`）、`ControlTypes.swift`、`Screenshot.swift`、`PhoneAutomation.swift`、`AutomationPreflight.swift`、`NativeServicesAutomation.swift`、`ControlAutomation.swift`、`Native/FamiliarAutomation-Bridging-Header.h` 是我们自己写的。

---

## AGPL-3.0-only（JosssphZhou/poki）与 MIT（jkcoxson/idevice）：iPhone 操控版的接通层

只编进操控版（target `FamiliarControl` / `FamiliarTunnel`），标准版 `Familiar` 不含。搬来的文件保留原版权声明（文件头写了出处和 Poki 提交 `291a904c42930b7b6a5efd3e92235ce97ca07349`），许可证全文在 `ios/FamiliarControl/Link/rust/LICENSE.poki`、`LICENSE.idevice`。

- Poki，Copyright (c) 2026 Joseph Zhou and contributors，AGPL-3.0-only：
  - 原样或只删了签名部分：`native/launcher/` 的 `src/{ddi,device,launch,lib,pair,remote,supervisor,tests}.rs`、`Cargo.toml`、`Cargo.lock`、`include/poki_launcher.h`、`patches/idevice-xctest-run-over-rsd.patch` → `ios/FamiliarControl/Link/rust/`（`lib.rs` 去掉 signer 模块，`Cargo.toml` 去掉 poki-setup-core / base64）。
  - 包隧道扩展：`native/ios/PokiLoopback/Sources/PokiLoopback/` 的 `LoopbackPacket.swift`、`LoopbackNetworkSettings.swift`、`TunnelStop.swift`（只去掉 public），`native/ios-app/PokiTunnel/PacketTunnelProvider.swift` 与 `Shared/TunnelStopSignal.swift`（改编，合成一个文件）→ `ios/FamiliarTunnel/`。
  - 改编：`native/ios-app/Poki/Loopback/LoopbackTunnel.swift` → `ios/FamiliarControl/Link/LinkTunnel.swift`，`native/ios-app/Poki/Runtime/RustLauncher.swift` → `LinkLauncher.swift`，`native/ios-app/Poki/Runtime/KeepAlive.swift` + `BackgroundKeeper.swift` → `LinkHold.swift`。
  - 参照思路、未搬代码：`native/ios/PokiCore/Sources/PokiCore/DDI.swift`（镜像下载）、桌面端 `device/container.rs`（经 house_arrest 放配对文件，`ops/iphone/prepare.py`）。
- idevice，Copyright (c) 2026 Jackson Coxson，MIT：不进仓库，构建时由 `ios/FamiliarControl/Link/rust/fetch-idevice.sh` 取固定提交 `89702099f4d7552f704f93b4526756abda319ceb` 并打上 Poki 的补丁，静态链进操控版。
- 开发者磁盘镜像（Apple，来自 doronz88/DeveloperDiskImage `dcec53989fa57695c2b3d3e11c2585f4735b2fef`）：不进仓库、不打进安装包，App 运行时下载并按 `LinkDiskImage.swift` 写死的 SHA-384 校验。
- `ops/iphone/prepare.sh` 运行时装 pymobiledevice3（GPL-3.0，doronz88），只在使用者自己的 Mac 上作为命令行工具用，不随任何产物分发。
