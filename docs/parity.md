# 四端对齐台账

FAMILIAR 是一个 Core 加四个端：浏览器 Web、Android、Mac App（原生壳 + 壳内跑同一份 Web 页面）、Core 自带的 CLI。规则是**取并集**：一个端能做的，别的端也要能做，除非平台本身不允许（浏览器不能 ssh 去别的机器装 Core，手机不跑本机 Core）。这页记哪些端有、哪些是平台专有、哪些还没定。

图例：**✓** 有 · **◐** 部分（缺什么写在备注）· **—** 这个端没有 · **n/a** 平台专有，不打算有。Mac 一列默认就是壳内 Web：页面相同，只有原生补的能力单列。

依据：`main` 上的代码（2026-11-09）。页面按 `web/src/pages/`、`android/app/src/main/java/dev/yoli/pam/ui/`、`macos/Sources/PamMac/` 对照；RPC 按下面「怎么核」的脚本对照。

## 页面

| 功能 | Web | Android | Mac | 备注 |
|---|---|---|---|---|
| 聊天、旁聊、停止、附件、表态 | ✓ | ✓ | ✓ | |
| 动态（Feed） | ✓ | ✓ | ✓ | 无限流的排序 / 调整面板（`feedstream.prefs.*`）只有 Web ◐ |
| 点子、点子详情 | ✓ | ✓ | ✓ | |
| 目标、目标详情 | ✓ | ✓ | ✓ | |
| 记忆 | ✓ | ✓ | ✓ | |
| 日记 | ◐ | ✓ | ◐ | Web 只能看；「写今天」（`diaries.generate`）只有 Android |
| 产物、产物预览、回收站、已归档 | ✓ | ✓ | ✓ | |
| 搜索 | ✓ | ✓ | ✓ | |
| 人物 | ✓ | ✓ | ✓ | |
| 通讯（短信 / 邮件等外发） | ✓ | ✓ | ✓ | |
| 云电脑（实时画面、接管、标签条） | ✓ | ✓ | ✓ | |
| 灵感 | ◐ | ✓ | ◐ | 运行前的就绪检查（`inspiration.readiness`）和演示验收（`inspiration.demo.verify`）只有 Android |
| 任务追踪、工作流 | ✓ | ✓ | ✓ | |
| Bot 与群聊 | ◐ | ✓ | ◐ | Web 能归档群聊，没有调 `groups.unarchive` 的入口；Android 没调 `groups.get`（群信息从 `groups.list` 取） |
| 设置 › 模型（含共享算力口令） | ✓ | ✓ | ✓ | Web 用 `models.share_redeem {add:true}` 一步加入，Android 先预览再 `models.share_add`，结果相同 |
| 设置 › 共享算力（给出去） | ✓ | ✓ | ✓ | |
| 设置 › 服务、技能、模块、权限、主动推送、通知与外观 | ✓ | ✓ | ✓ | |
| 设置 › 设备、联网方式 | ✓ | ✓ | ✓ | |
| 设置 › 数据控制（导出、恢复、重置） | ✓ | ✓ | ✓ | |
| 设置 › 用我自己的机器（接入码 + 安装命令） | ✓ | ✓ | ✓ | |
| 设置 › 添加服务器（ssh 密码一键装） | n/a | n/a | ✓ | 要原生 ssh；Web 页面在浏览器里只提示「请在 Mac App 中使用」 |
| 设置 › 密码（服务器凭据 Vault） | n/a | n/a | ✓ | 只存 Mac Keychain |
| 应用锁 | ✓ | ✓ | ✓ | Mac 原生也有一层（`AppLock.swift`） |
| 管理页（灵感可见性等） | ✓ | ✓ | ✓ | |
| 首次打开 / 欢迎页 | ✓ | ✓ | ✓ | Mac 原生另有首次运行与安装进度页 |

## 端能力（不是页面）

| 能力 | Web | Android | Mac | 备注 |
|---|---|---|---|---|
| 语音输入 | ✓ | ✓ | ✓ | Windows 壳同样有（见下表）；各端识别顺序见下表 |
| 未读角标（`chat.unread_count`） | — | ✓ | ✓ | Web 没有系统角标；列表里的未读数随会话列表下发 |
| 作为节点给 Core 调用（`node.register`、invoke） | n/a | ✓ | ✓ | 手机：通知、位置等；Mac：文件、屏幕、命令（`NodeCommands.swift`） |
| 手机数据上报（`device.data.publish`） | n/a | ✓ | n/a | |
| 网页要文件时选文件（云浏览器选文件卡） | ✓ | ✓ | ✓ | Mac 走 WKWebView 的 `runOpenPanel`，Windows 壳（Electron）原生支持 `<input type=file>`；卡上文字全部来自模型 |
| 本机 Core（「这台 Mac」，`desktop.*`） | n/a | n/a | ✓ | 云端全不通时拉起本机核 |
| 系统通知 | ◐ | ✓ | ✓ | Web 依赖浏览器通知权限，页面关了就收不到（没有 Web Push） |
| `*.sslip.io` 入口本地解析、绕开代理 fake-IP | — | ✓ | ✓ | 浏览器做不到，被劫持时换下一个入口（[network-policy.md §7](network-policy.md#7-环境限制部署时要知道不在代码里绕)） |

语音输入各端的识别顺序（桌面壳不内置识别引擎，没有 Core 能识别就没有麦克风）：

| 端 | 第一选择 | 不可用时 |
|---|---|---|
| Web（浏览器，安全上下文） | Chrome 自带本机识别 | Core |
| Android | 手机上自带模型 | Core |
| Mac | 苹果系统识别 | Core（网页在窗口里录音；壳声明 `mic`） |
| Windows | Core（壳声明 `mic`，没有系统识别） | — |

## 待定

上面 ◐ / — 里不是平台限制的几条，要么补齐，要么写明不补：

1. 日记「写今天」补到 Web。
2. 灵感的就绪检查与演示验收补到 Web。
3. 动态的排序 / 调整面板补到 Android。
4. 群聊取消归档补到 Web（或确认归档页的恢复已覆盖）。

## 怎么核

RPC 对照用的是这段脚本：从 `core/src/pam/` 收集注册的方法名，再在三端源码（不含测试）里找字面量调用。拼接出来的方法名（如 `browser_task.${x}`）和只走 Web 的 Mac 壳会漏判，所以结果只用来找线索，结论要回到代码确认。

```bash
python3 - <<'EOF'
import re, pathlib
meths = {m.group(1) for f in pathlib.Path('core/src/pam').rglob('*.py')
         for m in re.finditer(r'"([a-z_]+(?:\.[a-z_]+)+)"\s*:\s*(?:self\.|_|lambda|[a-z_]+\b)', f.read_text(errors='ignore'))}
src = {k: "\n".join(p.read_text(errors='ignore') for g in gs for p in pathlib.Path(r).rglob(g) if 'test' not in str(p).lower())
       for k, (r, gs) in {'W': ('web/src', ['*.ts', '*.tsx']), 'A': ('android/app/src/main', ['*.kt']), 'M': ('macos/Sources', ['*.swift'])}.items()}
for m in sorted(meths):
    hit = ''.join(k if re.search(r'[\'"`]' + re.escape(m) + r'[\'"`]', t) else '-' for k, t in src.items())
    if hit not in ('WA-', 'WAM', '---'):
        print(f'{m:40} {hit}')
EOF
```

## 改这份台账的规则

- 一个端新增或去掉一项用户看得到的功能，同一个 PR 里改对应行；新功能只做了一个端，就在「待定」里加一条。
- 平台专有（n/a）要写一句为什么。
- 两端做法不同但结果一样（比如共享算力加入），写在备注里，不算缺口。
