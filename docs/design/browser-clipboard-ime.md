# 云浏览器：接管时剪贴板双向 + 中文输入

> 分支：`claude/browser-clipboard-ime`  实测：2026-11-06

## 问题

- `device_clipboard_supported` 硬编码 `False`，接管时无法粘验证码、复制内容
- x11vnc 旧版 RFB 剪贴板只支持 ISO 8859-1，中文、生僻字走 keysym 临时映射，长段丢字（实测 109 字只上屏 23 字）

## 方案

### Core

| 文件 | 改动 |
|---|---|
| `browser/xclip.py` | 新增。在 Xvfb 显示上常驻 tkinter 子进程，持有 X CLIPBOARD 选区，行协议 JSON 读写 UTF-8 |
| `browser/runtime.py` | `clipboard_capable`、`clipboard_write`、`clipboard_read`、`insert_text`（CDP `keyboard.insert_text`）、`visible_page`（取 visibilityState=visible 的 tab） |
| `browser/lease.py` | `BrowserTask.clipboard_supported`（bool），`session_snapshot` 改为按实际值返回 `device_clipboard_supported` |
| `browser/manager.py` | 起运行时后设置 `clipboard_supported`；三个新方法：`clipboard_paste`、`clipboard_copy`、`input_text`（均检查用户控制和 takeover_id） |
| `browser/rpc.py` | 三个新方法：`browser_task.clipboard.paste`、`browser_task.clipboard.copy`、`browser_task.input_text` |

### vnc.html（接管页）

- 接管时自动把焦点放进隐藏输入框 `#kbd`（桌面；触屏只在「键盘」按钮后）
- IME 组合结束（compositionend）→ `browser_task.input_text` RPC → CDP `keyboard.insert_text`，不走 x11vnc keysym
- 粘贴：浏览器 paste 事件取 `clipboardData`（http 局域网也有效）→ `browser_task.clipboard.paste`
- 复制：拦截 Ctrl/Cmd+C → 在云端按 Ctrl+C → `browser_task.clipboard.copy` 取云端剪贴板 → `navigator.clipboard.writeText`（https）或 `{clipboard_write}` postMessage 给宿主
- `state.clipboard` 随 `device_clipboard_supported` 同步

### Web (Browser.tsx)

- 监听来自 vnc iframe 的 `{clipboard_write}` 消息，调 `copyNow()` 写本机剪贴板，toast 提示
- iframe 加 `allow="clipboard-read; clipboard-write"` 允许 https 下由 iframe 自己写
- NOTICE 表补充剪贴板相关 toast 文案

## Android JS 桥接口

| 方向 | 调用 |
|---|---|
| 本机 → 云端（粘贴） | `web.evaluateJavascript("window.pamBrowser && window.pamBrowser.paste(" + JSONObject.quote(text) + ")", null)` |
| 云端 → 本机（复制） | `web.evaluateJavascript("window.pamBrowser && window.pamBrowser.copy()", null)` |
| 触发软键盘 | `web.evaluateJavascript("window.pamBrowser && window.pamBrowser.keyboard()", null)`（沿用） |

当云端复制完成，vnc 页经 `PamBrowserHost.post(json)` 推一条：  
`{ type: "pam-browser", clipboard_write: "<文字>", written: false }`  
Android 侧在 `@JavascriptInterface fun post(json: String)` 里检测 `clipboard_write` 字段，写进 `ClipboardManager`。

能力可用判断：state 里的 `clipboard: true/false`（= `device_clipboard_supported`），只有 Linux + Xvfb + tkinter 的 Core 才为 true。

## 实测结果

| 场景 | 方法 | 结果 |
|---|---|---|
| 粘贴「验证码 482913 · 张三丰 · 𠮷野家 · Café」（30 字） | `clipboard.paste` RPC + `insert_text` CDP | PASS（截图 v-paste_rpc.png）|
| 长段中文（109 字）完整上屏 | `clipboard.paste` RPC + `insert_text` CDP | PASS（截图 v-ime_rpc_long.png）|
| ASCII 按键 "Hello familiar 123" | noVNC keysym（路径未变） | PASS |

截图：内部规格文档（未随仓库发布）

## 未做 / 遗留

- 用户在画面里按 Ctrl+C 后主动 copy（云端 → 本机）：vnc.html 已实现，未自动测（需用户手势激活本机剪贴板写入）
- 系统拼音 compositionend 路径在 Playwright 自动测试里无法可靠触发，需真机手动验
- Android 侧实现由 `cloudpc-clipboard-android` 会话负责
