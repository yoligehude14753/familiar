# Mac 上后台操作应用的提示（T-133）

Familiar 用 `computer.*`（点击、输入、按键、拖动、滚动、切到应用）操作 Mac 上的应用时，用户要一眼看出它在动哪个窗口，并且随时能叫停。总表口径：不问、只提示，有停止键（DEC-26）；同一个窗口同一时间只给一段对话；整屏接管另做。

## 样子

- 被操作的窗口盖一层浅色遮罩（描一圈强调色边），窗口顶部居中一条 HUD 材质的提示条：「Familiar 正在使用 {App 名} · 停止」。
- 用户点被遮住的窗口：点击被遮罩吃掉，提示条换成「Familiar 正在使用 {App 名}，要自己用先点停止」，2.5 s 后换回。
- 遮罩和提示条 `sharingType = .none`，不进截图，模型看到的仍是应用本身。
- 20 s 没有新动作就收起、窗口让出来（模型想下一步的间隔通常在这以内）。

## 停止

- 点「停止」或按 Esc（全局监听，Familiar 自己发出的 Esc 带 `eventSourceUserData` 标记，不算）：这段对话占着的窗口全部收起，这些窗口上还在跑的命令当场掐掉、回 `stopped`，Mac 发 `chat.cancel {session_id}` 停这一轮（连接不在时记下，节点重新注册后补发）。
- Core 收到 `stopped` 经 `on_user_stop` → `agent.cancel(sid, how="user")` 结束这一轮，后续命令不会再发出；Mac 不设停止后的拒绝期，之后同一段对话再来的操作属于新一轮，照常放行。
- 命令没带对话 id（旧 Core、Core 侧没有会话的调用）时，停止只掐当前在跑的那条命令、回 `stopped`，不发 `chat.cancel`，也不影响这台 Core 之后的操作。
- 读屏、截图、列窗口只是看，不挂提示，也不受停止和占用的限制。

## 一个窗口一段对话

- Core 发 `computer.*` 时 params 带 `session:{id}`（`core/src/pam/tools/computer/tool.py`）。
- Mac 记「窗口 → 对话」：另一段对话 20 s 内要动同一个窗口，回 `busy`（「{App} 正被另一段对话使用，等它停下再试。」）。
- 落点窗口：点击类按坐标找最上面那个普通窗口（跳过 Familiar 自己和很小的浮块）；输入 / 按键用前台 App 最上面的窗口；切到应用用那个 App 的窗口。找不到窗口就照常做、不挂提示。

## 代码

- 规则（纯逻辑、可单测）：`macos/Sources/PamMac/OperateLease.swift`，测试 `macos/scripts/test_operate_lease.sh`。
- 画与接线：`macos/Sources/PamMac/OperateBanner.swift`；`NodeRuns.start` 每条命令前后调 `enter` / `leave`；`ComputerCommands.key` 给自己发的键打标记。

## 没做的

- 键鼠仍是全局 `CGEvent`（会动真鼠标），总表说的 Cua Driver（按进程投递、只截目标窗口）没接；接上后提示条照用。
- 键盘输入挡不住：用户在被遮住的窗口里打字仍会进去，遮罩只挡鼠标。
- 「停止」之后在 T-021「交出去的事」列表里写「已停止」：那个列表还没做（T-021 等原型），现在停下后聊天里这一轮显示为已停止。
- 整屏接管（R2M screen-confirm）不在这一项。
