# Mika → PUSE（C0-9 手机操作器）

来源：https://github.com/wangzan101/mika ，commit `7172c91311b2b9142bc395b0f2af4571f4c39c51`，Apache-2.0（本目录 `LICENSE`、`NOTICE` 原样保留）。
APK 第三方许可：GPL / LGPL 只在 PRoot、talloc、Alpine（Mika 的 Linux 沙箱），未搬；其余依赖为 Apache-2.0 / BSD。未搬 Mika 的模型配置、Remote Task API。虚拟屏与 shell 注入在 0.3.9.5 搬入，见 `agent-display.md`。

| PUSE 文件 | Mika 来源 | 方式 |
|---|---|---|
| `android/app/src/main/java/dev/yoli/pam/hands/mika/UiTree.kt` | `core/src/main/kotlin/com/wangzan101/mika/core/uistate/UiTree.kt` | 复制，改包名 |
| `…/hands/mika/UiTreeJson.kt` | `core/…/core/uistate/UiTreeJson.kt` | 复制，改包名 |
| `…/hands/mika/ScreenText.kt` | `core/…/core/uistate/ScreenText.kt` | 复制，改包名 |
| `…/hands/mika/ScreenModel.kt` | `core/…/core/uistate/ScreenPort.kt` | 复制数据类（`UiElement`、`ScreenSnapshot`、`normalize`），去掉接口，加 `denormalize` |
| `…/hands/mika/ScreenReader.kt` | `app/src/main/java/com/wangzan101/mika/cap/phone/a11y/ScreenReader.kt` | 复制后改：接 `PamAccessibilityService`，密码/验证码节点遮成 `[redacted]` |
| `…/hands/mika/MikaScreen.kt` | `app/…/cap/phone/a11y/` 的动作执行（点按、输入、滚动、启动 App） | 改写：有 shell 通道时在副屏上做（`hands/display/AgentScreen`），没有才只走无障碍 |
| `…/hands/mika/MikaPrompt.kt` | `core/src/main/resources/prompts/capabilities/phone.md`、`prompts/tools/{tap,type_text,phone_launch_app,scroll}.md` | 规则改写为中文，加一步一 JSON 的回复格式 |
| `…/hands/mika/MikaAction.kt` | `core/src/main/resources/prompts/tools/*.md` 的动作集合 | 自写，借动作集合 |
| `…/hands/mika/MikaLoop.kt` | `core/…/core/agent/AgentLoop.kt`、`StopRules.kt` | 自写，借结构（每步重观察、效果反馈、历史裁剪） |
