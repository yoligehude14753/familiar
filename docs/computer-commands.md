# Computer 主机操作命令

macOS 主机操作命令，让 AI 助理可以控制电脑的鼠标、键盘、窗口和读取屏幕内容。

## 架构

- **Swift 端**（macOS 节点）：`macos/Sources/PamMac/ComputerCommands.swift` 实现了全部命令
- **Python 端**（Core）：`core/src/pam/tools/computer/tool.py` 注册 `computer` 工具并自动路由到本机 macOS 节点
- **协议**：`proto/CONTRACT.md` 定义了节点命令格式

## 权限要求

需要 macOS 系统授权：
- **辅助功能 (Accessibility)**：鼠标、键盘、窗口、读屏命令
- **屏幕录制 (Screen Recording)**：截图命令

未授权时会返回 `permission_missing` 错误，并引导用户到系统设置。

## 可用命令

### 截图

#### computer.screenshot
截取主屏幕或指定区域。

参数（可选）：
- `x`, `y`, `width`, `height` - 区域坐标和尺寸（省略则截取整个屏幕）

返回：
- `png_base64` - PNG 图片的 base64 编码
- `width`, `height` - 图片尺寸
- `bytes` - 文件大小

### 鼠标操作

#### computer.click
鼠标点击指定坐标。

参数：
- `x`, `y` - 屏幕坐标（必需）
- `button` - 鼠标按键：`"left"`（默认）、`"right"`、`"middle"`
- `double` - 是否双击（布尔值，默认 false）

返回：
- 点击后的小截图（300x200 区域，以点击点为中心）

#### computer.move
移动鼠标到指定坐标。

参数：
- `x`, `y` - 屏幕坐标（必需）

#### computer.drag
鼠标拖拽。

参数：
- `x1`, `y1` - 起始坐标（必需）
- `x2`, `y2` - 结束坐标（必需）
- `button` - 鼠标按键：`"left"`（默认）、`"right"`

返回：
- 拖拽结束位置的小截图

#### computer.scroll
滚动屏幕。

参数：
- `x`, `y` - 滚动位置坐标（必需）
- `direction` - 滚动方向：`"up"`、`"down"`、`"left"`、`"right"`（必需）
- `amount` - 滚动量（默认 3 个滚轮刻度）

返回：
- 滚动后的小截图

### 键盘操作

#### computer.type
输入文本（支持中文和 Unicode）。

参数：
- `text` - 要输入的文本（必需）

#### computer.key
按键或组合键。

参数：
- `keys` - 按键名或组合键（必需）

支持的按键名：
- 字母：`a-z`
- 数字：`0-9`
- 特殊键：`return`, `enter`, `tab`, `space`, `delete`, `escape`
- 方向键：`up`, `down`, `left`, `right`
- 功能键：`f1-f12`
- 导航键：`home`, `end`, `pageup`, `pagedown`

组合键用 `+` 连接：
- `cmd+c` - 复制
- `cmd+v` - 粘贴
- `cmd+shift+4` - 截图
- `cmd+tab` - 切换应用

修饰键：`cmd`/`command`, `shift`, `option`/`alt`, `control`/`ctrl`, `fn`/`function`

### 窗口管理

#### computer.window.list
列出所有可见窗口。

返回：
- `windows` - 窗口数组，每个窗口包含：
  - `id` - 窗口 ID
  - `owner` - 应用名
  - `title` - 窗口标题
  - `x`, `y`, `width`, `height` - 窗口位置和尺寸

#### computer.window.focus
聚焦指定应用的窗口。

参数：
- `app` - 应用名（必需）

### 辅助功能

#### computer.read_screen
读取当前焦点或指定坐标的辅助功能树与文本。

参数（可选）：
- `x`, `y` - 坐标（省略则读取当前焦点元素）
- `max_depth` - 最大树深度（默认 3）

返回：
- `tree` - 辅助功能树（YAML 格式），包含：
  - `role` - 元素角色
  - `title` - 标题
  - `value` - 值
  - `description` - 描述
  - `children` - 子元素数组

## 坐标系统

- 使用 CGEvent 全局坐标
- 主屏左上角为 (0, 0)
- 向右向下为正
- 多显示器时坐标空间覆盖所有屏幕
- Retina 屏坐标 = 逻辑像素（1 point 可能对应多个物理像素）

## observe → act → observe 闭环

大部分操作命令（click, drag, scroll）会返回动作后的小截图，形成闭环：
1. **observe** - 先截图看当前状态
2. **act** - 执行鼠标/键盘操作
3. **observe** - 返回操作后的截图确认结果

这样 AI 可以验证操作是否成功，并根据结果调整下一步动作。

## 使用示例

### Core 工具（模型怎么调）

上面是 Mac 节点命令。模型看到的是一个 `computer` 工具（暂注册为 `computer.use`，`core/src/pam/tools/computer/tool.py`），动作放在 `action` 里，Core 映射成节点命令：

| action | 节点命令 | 参数 |
|---|---|---|
| screenshot | computer.screenshot | x, y, width, height（可选，截区域） |
| click / double_click | computer.click | x, y, button；double_click 加 double=true |
| move | computer.move | x, y |
| drag | computer.drag | x, y → to_x, to_y（下发为 x1, y1, x2, y2） |
| scroll | computer.scroll | x, y, direction, amount |
| type / key | computer.type / computer.key | text / keys |
| read_screen | computer.read_screen | app, x, y, max_depth, screenshot |
| find_element | computer.find_element | text, role, app, limit |
| windows / focus | computer.window.list / computer.window.focus | — / app |

`device_id` 指定哪台 Mac，不给用第一台在线的。节点回的截图 base64 存到工作区 `computer/shots/`，结果里只给 path。

```json
{"action": "find_element", "text": "发送"}
{"action": "click", "x": 960, "y": 540}
{"action": "type", "text": "Hello, 世界！"}
```

剪贴板是另一个工具 `clipboard`（暂注册为 `clipboard.use`）：action=read / write，Mac 和 Android 都能用。

### Swift 端实现

所有命令都在 `ComputerCommands.swift` 中实现，通过 `NodeCommands.swift` 注册到节点 RPC 系统。

## 测试

单元测试在 `macos/Tests/PamMacTests/ComputerCommandsTests.swift`：
- 坐标归一化测试
- 按键名映射测试
- 修饰键映射测试

完整的端到端测试需要在 macOS 上运行，且需要授予辅助功能权限。

## 限制

1. **权限要求**：必须授予辅助功能和屏幕录制权限
2. **仅 macOS**：这些命令只在 macOS 节点上可用
3. **安全性**：命令直接执行，可能有误操作风险（未来可考虑添加审批机制）
4. **单机**：只能操作本机，不支持远程操作其他设备
