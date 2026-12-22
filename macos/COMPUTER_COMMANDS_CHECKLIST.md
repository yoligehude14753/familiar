# computer.* 主机操作命令验收清单

本文档列出 macOS `computer.*` 命令的人工验收步骤和授权要求。

## 系统授权准备

在测试前，需要在「系统设置 › 隐私与安全性」中授予以下权限：

### 1. 屏幕录制权限
- **路径**：系统设置 › 隐私与安全性 › 屏幕与系统录音
- **需要的命令**：`computer.screenshot`
- **验证方法**：打开设置页，确认 Familiar 已勾选

### 2. 辅助功能权限
- **路径**：系统设置 › 隐私与安全性 › 辅助功能
- **需要的命令**：
  - `computer.click` / `computer.move` / `computer.drag`（鼠标操作）
  - `computer.type` / `computer.key`（键盘操作）
  - `computer.scroll`（滚动操作）
  - `computer.window.list` / `computer.window.focus`（窗口管理）
  - `computer.read_screen`（无障碍树读取）
- **验证方法**：打开设置页，确认 Familiar 已勾选

### 3. 输入监控权限（可选）
- **路径**：系统设置 › 隐私与安全性 › 输入监控
- **需要的命令**：键盘和鼠标事件（部分 macOS 版本需要）
- **验证方法**：打开设置页，确认 Familiar 已勾选（如果列表中有）

**注意**：首次授权后可能需要重启 Familiar 应用。

---

## 功能验收步骤

### A. 截屏功能（`computer.screenshot`）

#### A1. 全屏截图
- [ ] 调用 `computer.screenshot` 不带参数
- [ ] 验证返回包含 `png_base64` 字段
- [ ] 验证返回包含 `width` 和 `height` 字段
- [ ] 解码 base64 确认为有效 PNG 图片
- [ ] 图片尺寸匹配主屏幕分辨率

#### A2. 区域截图
- [ ] 调用 `computer.screenshot` 带 `region: {x: 100, y: 100, width: 500, height: 400}`
- [ ] 验证返回的图片尺寸为 500x400
- [ ] 验证截取的区域正确（可目视检查内容）

#### A3. 多显示器场景（如有）
- [ ] 连接第二显示器
- [ ] 调用全屏截图，验证覆盖主显示器
- [ ] 调用指定第二屏幕坐标的区域截图，验证正确

#### A4. 权限缺失场景
- [ ] 在系统设置中取消屏幕录制权限
- [ ] 调用 `computer.screenshot`
- [ ] 验证返回 `permission_missing` 错误
- [ ] 验证错误消息包含引导文案
- [ ] 重新授予权限并重启应用

---

### B. 鼠标操作

#### B1. 鼠标点击（`computer.click`）
- [ ] 打开一个测试应用（如 TextEdit）
- [ ] 记录目标按钮的屏幕坐标（例如「新建文档」按钮）
- [ ] 调用 `computer.click {x: <x>, y: <y>}`
- [ ] 验证目标按钮被点击（新文档窗口打开）
- [ ] 验证返回包含 `screenshot` 字段（动作后的小截图）

#### B2. 右键点击
- [ ] 在桌面空白处记录坐标
- [ ] 调用 `computer.click {x: <x>, y: <y>, button: "right"}`
- [ ] 验证右键菜单弹出
- [ ] 按 Escape 关闭菜单

#### B3. 双击
- [ ] 在桌面上放置一个测试文件
- [ ] 记录文件图标的坐标
- [ ] 调用 `computer.click {x: <x>, y: <y>, double: true}`
- [ ] 验证文件被打开

#### B4. 鼠标移动（`computer.move`）
- [ ] 调用 `computer.move {x: 500, y: 500}`
- [ ] 目视确认鼠标光标移动到指定位置
- [ ] 验证返回包含移动后的坐标

#### B5. 鼠标拖拽（`computer.drag`）
- [ ] 打开 Finder 并创建一个测试文件夹
- [ ] 记录文件的起始坐标和目标文件夹的坐标
- [ ] 调用 `computer.drag {x1: <起始x>, y1: <起始y>, x2: <目标x>, y2: <目标y>}`
- [ ] 验证文件被拖动到目标文件夹
- [ ] 验证返回包含 `screenshot` 字段

#### B6. 坐标边界测试
- [ ] 调用 `computer.click` 使用超出屏幕范围的坐标（如 x: 999999）
- [ ] 验证命令不崩溃，坐标被归一化到屏幕边缘

---

### C. 键盘操作

#### C1. 文本输入（`computer.type`）
- [ ] 打开 TextEdit 或其他文本编辑器，点击进入输入框
- [ ] 调用 `computer.type {text: "Hello World"}`
- [ ] 验证文本正确输入到编辑器
- [ ] 验证返回包含 `text` 和 `length` 字段

#### C2. 中文输入
- [ ] 确保输入框处于焦点状态
- [ ] 调用 `computer.type {text: "你好世界"}`
- [ ] 验证中文文本正确输入
- [ ] 验证没有乱码或输入法候选框残留

#### C3. 特殊字符输入
- [ ] 调用 `computer.type {text: "!@#$%^&*()"}`
- [ ] 验证特殊字符正确输入

#### C4. 单个按键（`computer.key`）
- [ ] 在文本编辑器输入一些文本
- [ ] 调用 `computer.key {keys: "return"}`
- [ ] 验证换行符被插入
- [ ] 调用 `computer.key {keys: "delete"}`
- [ ] 验证字符被删除

#### C5. 组合键（`computer.key`）
- [ ] 在文本编辑器输入文本 "test"
- [ ] 调用 `computer.key {keys: "cmd+a"}`（全选）
- [ ] 验证文本被选中
- [ ] 调用 `computer.key {keys: "cmd+c"}`（复制）
- [ ] 调用 `computer.key {keys: "cmd+v"}`（粘贴）
- [ ] 验证文本被复制粘贴

#### C6. 多修饰键组合
- [ ] 调用 `computer.key {keys: "cmd+shift+4"}`（macOS 截图快捷键）
- [ ] 验证截图选择器出现
- [ ] 按 Escape 取消

---

### D. 滚动操作（`computer.scroll`）

#### D1. 向下滚动
- [ ] 打开一个长网页或长文档（如 Safari 浏览器）
- [ ] 记录当前页面位置
- [ ] 调用 `computer.scroll {x: 960, y: 540, direction: "down", amount: 5}`
- [ ] 验证页面向下滚动
- [ ] 验证返回包含 `screenshot` 字段

#### D2. 向上滚动
- [ ] 在同一页面调用 `computer.scroll {x: 960, y: 540, direction: "up", amount: 5}`
- [ ] 验证页面向上滚动

#### D3. 水平滚动（如适用）
- [ ] 打开一个宽度超过屏幕的内容
- [ ] 调用 `computer.scroll {x: 960, y: 540, direction: "right", amount: 3}`
- [ ] 验证内容向右滚动
- [ ] 调用 `computer.scroll {x: 960, y: 540, direction: "left", amount: 3}`
- [ ] 验证内容向左滚动

---

### E. 窗口管理

#### E1. 列出窗口（`computer.window.list`）
- [ ] 打开多个应用（如 Safari、TextEdit、Finder）
- [ ] 调用 `computer.window.list`
- [ ] 验证返回 `windows` 数组包含所有可见窗口
- [ ] 验证每个窗口包含 `id`、`owner`、`title`、`x`、`y`、`width`、`height` 字段
- [ ] 验证 `count` 字段正确

#### E2. 聚焦窗口（`computer.window.focus`）
- [ ] 确保 Safari 正在运行但不在前台
- [ ] 调用 `computer.window.focus {app: "Safari"}`
- [ ] 验证 Safari 窗口被激活到前台
- [ ] 验证返回包含 `app` 和 `success` 字段

#### E3. 应用名称模糊匹配
- [ ] 调用 `computer.window.focus {app: "Saf"}`（部分名称）
- [ ] 验证 Safari 被激活

#### E4. 不存在的应用
- [ ] 调用 `computer.window.focus {app: "NonExistentApp123"}`
- [ ] 验证返回 `not_found` 错误

---

### F. 无障碍树读取（`computer.read_screen`）

#### F1. 读取当前焦点元素
- [ ] 打开 TextEdit 并点击进入文本框
- [ ] 调用 `computer.read_screen` 不带参数
- [ ] 验证返回 `tree` 对象包含当前焦点元素的无障碍信息
- [ ] 验证包含 `role`、`title`、`value` 等字段

#### F2. 读取指定坐标的元素
- [ ] 记录屏幕上某个按钮的坐标
- [ ] 调用 `computer.read_screen {x: <x>, y: <y>}`
- [ ] 验证返回该位置元素的无障碍树
- [ ] 验证 `role` 为 "AXButton" 或相关类型

#### F3. 深度控制
- [ ] 调用 `computer.read_screen {x: <x>, y: <y>, max_depth: 1}`
- [ ] 验证返回的树深度不超过 1 层
- [ ] 调用 `computer.read_screen {x: <x>, y: <y>, max_depth: 5}`
- [ ] 验证返回更深的树结构

---

### G. 三层权限系统

#### G1. 每次询问（ask）
- [ ] 在「设置 › 权限」将 computer_control 设为「每次询问」
- [ ] 调用任一 `computer.*` 命令
- [ ] 验证弹出确认对话框
- [ ] 点击「允许」，验证命令执行成功
- [ ] 再次调用，验证再次弹框（每次都问）

#### G2. 始终允许（allow）
- [ ] 在「设置 › 权限」将 computer_control 设为「始终允许」
- [ ] 调用多次 `computer.*` 命令
- [ ] 验证所有命令直接执行，不弹框

#### G3. 始终拒绝（deny）
- [ ] 在「设置 › 权限」将 computer_control 设为「始终拒绝」
- [ ] 调用任一 `computer.*` 命令
- [ ] 验证返回 `denied` 错误
- [ ] 验证错误消息包含引导文案

---

### H. observe→act→observe 模式

#### H1. 点击返回截图
- [ ] 调用 `computer.click {x: 500, y: 500}`
- [ ] 验证返回包含 `screenshot` 字段
- [ ] 解码 `screenshot` 中的 base64 PNG
- [ ] 验证截图为点击位置附近的小区域（约 300x200）

#### H2. 拖拽返回截图
- [ ] 调用 `computer.drag {x1: 100, y1: 100, x2: 500, y2: 500}`
- [ ] 验证返回包含 `screenshot` 字段
- [ ] 验证截图为拖拽终点附近的区域

#### H3. 滚动返回截图
- [ ] 调用 `computer.scroll {x: 960, y: 540, direction: "down", amount: 3}`
- [ ] 验证返回包含 `screenshot` 字段
- [ ] 验证截图为滚动后的区域

---

### I. 错误处理

#### I1. 参数错误
- [ ] 调用 `computer.type {text: ""}` 空文本
- [ ] 验证返回 `bad_params` 错误
- [ ] 调用 `computer.key {keys: "invalid_key_name"}`
- [ ] 验证返回 `bad_params` 错误

#### I2. 权限错误
- [ ] 在系统设置中取消辅助功能权限
- [ ] 调用 `computer.click {x: 100, y: 100}`
- [ ] 验证返回 `permission_missing` 错误
- [ ] 验证错误消息提示去「设置 › 权限」开启
- [ ] 重新授予权限并重启应用

---

## 运行单元测试

在终端执行以下命令运行纯函数单元测试：

```bash
cd macos
swift test --filter ComputerCommandsTests
```

**预期结果**：
- 所有测试通过（绿色）
- 坐标归一化测试验证边界检查
- 修饰键映射测试覆盖所有常用修饰键
- 按键名映射测试覆盖字母、数字、特殊键、方向键、功能键

---

## 验收通过标准

- [ ] 所有单元测试通过
- [ ] A-H 所有功能验收步骤通过
- [ ] I 错误处理场景正确
- [ ] 权限提示文案清晰易懂，指向正确的设置页
- [ ] 中文输入无乱码
- [ ] 多显示器场景正常工作（如有）
- [ ] observe→act→observe 模式截图返回正确

---

## 已知限制

1. **输入监控权限检测**：macOS 没有 preflight API，只能在实际调用时检测
2. **坐标系统**：CGEvent 坐标原点在主屏左上角，多显示器时坐标空间聚合
3. **Retina 缩放**：坐标单位为逻辑像素（point），不是物理像素
4. **组合键输入**：某些特殊组合键可能因应用而异
5. **无障碍树读取**：某些应用可能不暴露完整的无障碍信息

---

## 补充说明

- **权限变更生效**：首次授权或权限变更后，建议完全退出并重启 Familiar 应用
- **系统版本**：本功能在 macOS 11+ 上测试，旧版本可能行为不同
- **兼容性**：`screen.snap` 保留用于向后兼容，功能同 `computer.screenshot` 全屏模式

---

**文档版本**：1.0  
**最后更新**：2024-11-21  
**对应代码提交**：555e775e, 0da037d1, c41b23d3, c49d5615, a395f4bc

## 第一期新增命令（dev-contract-v1 §4）人工验收

Core 侧用一个 `computer.use` 工具（action 形态，契约名 `computer`）和 `clipboard.use`（契约名 `clipboard`）下发；也可以 `device.invoke` 直接调命令。

| 命令 | 三档能力 | 系统授权 | 验收步骤 |
|---|---|---|---|
| `computer.read_screen` | 操作电脑 | 辅助功能；截图要屏幕录制 | 打开「备忘录」，调用后 `outline` 每行一个控件且带 `@(x,y)`，`screenshot` 宽 ≤1600、`coordinate_space=points`；关掉屏幕录制后仍有大纲，多一条 `screenshot_error` |
| `computer.find_element` | 操作电脑 | 辅助功能 | `{text:"新建备忘录"}` 回的第一个 `x,y` 用 `computer.click` 点下去能新建 |
| `fs.mkdir` / `fs.move` / `fs.trash` | 修改文件 | 受保护文件夹要完全磁盘访问 | trash 后文件出现在废纸篓、能放回；move 到已存在的文件回 `exists`、原文件不变 |
| `fs.upload` | 读取文件 | 同上 | 传一张图，回 `file.file_id`，web 端 `/v1/files/<id>` 能打开 |
| `fs.ocr` | 读取文件（不给 path 时再过「操作电脑」） | 不给 path 要屏幕录制 | 截一张带中英文的图，`text` 能读出来，`lines[].box` 和图上位置对得上 |
| `system.applescript` | 运行命令 | 自动化（第一次弹系统框） | `tell application "Finder" to get name of front window`；拒绝自动化后回 `permission_missing` |
| `clipboard.set` | 写入剪贴板 | — | 写入后 ⌘V 能粘出来 |
| `location.get` | 位置 | 定位服务（第一次弹系统框） | 回经纬度和 `accuracy_m`；系统设置里关掉后回 `permission_missing` |

被屏蔽的 App（`Store.blockedApps`，桥 `permissions.blocked_apps.add/remove`）：把「信息」加进去后，`computer.focus/read_screen/find_element {app:"信息"}`、点在它窗口上的 `click`、前台是它时的 `type/key`、`tell application "Messages"` 的脚本都回 `denied`，也不弹确认框。
