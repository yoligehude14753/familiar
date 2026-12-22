# Windows 小主机（llmin）测试就绪引导

范围：`ssh llmin` = `DESKTOP-QKFCT4O`（administrator，192.168.1.11，AMD ES，13.7 GB RAM，Node 24 已装），一台专门用来验 Windows 端功能的实体机。本文只写「这台机器怎么从零跑到 Familiar、怎么冒烟、怎么回滚」，不写发版（发版见 `ops/RELEASE_HOWTO.md`）。

前提与边界：
- 目标仓库是**私有库**：llmin 上没有 git 凭据时 `git clone` 不通，走第 1 节的 tar 方式。
- 仓库里 `core/.venv`、`web/node_modules` 是软链到主检出的，**不要**跟着拷过去；llmin 上自己装（第 2 节）。
- 端口：打包版（安装包）用产品端口 **18820**；源码跑用 **18880**（避开机器上已经在用的端口，也避开 18820 上可能装着的正式版）。
- 数据目录（卸载 / 回滚要清的就是这三个，**不在 `%APPDATA%` 一处**）：
  - `%USERPROFILE%\.pam-solo`：本机核数据（库、会话、配置 `config.toml`、`runtime/` 里的 uv 与 Python 环境）
  - `%APPDATA%\Familiar`：壳的状态（登录项标记、看护登录标记）
  - `%LOCALAPPDATA%\familiar-windows-updater`：更新缓存

## 0. 开机第一条命令（在本机 Mac 上执行，验通 + 建落点）

```bash
ssh llmin 'powershell -NoProfile -Command "New-Item -ItemType Directory -Force C:\familiar-win | Out-Null; node -v; (Get-CimInstance Win32_OperatingSystem).Caption"'
```

出来 `v24.x` 和一行 Windows 版本就说明这台机器可以开工。下面所有 `llmin` 命令都在这一步之后执行。

## 1. 把仓库送上去：两种方式，按有没有 git 凭据选

### 1.1 有凭据（llmin 上 git 能读私有库）

```powershell
git clone --filter=blob:none --branch feat/win-prep https://<私有库地址>/familiar.git C:\familiar-win\src
```

### 1.2 没凭据（默认按这条走）：本机 `git archive` → tar → scp

只带**提交里**的内容，工作区未提交的改动、`.venv`、`node_modules`、产物都不会进去。要带上未提交的改动就 `git stash` 后再打，或者临时 `git add` 一下（别提交）。

```bash
cd ~/Documents/fg-wts/v30
git archive --format=tar.gz -o /tmp/v30-win.tar.gz feat/win-prep
scp /tmp/v30-win.tar.gz llmin:C:/familiar-win/
ssh llmin 'powershell -NoProfile -Command "cd C:\familiar-win; New-Item -ItemType Directory -Force src | Out-Null; tar -xzf v30-win.tar.gz -C src; (Get-ChildItem src).Count"'
```

Windows 10/11 自带 `tar.exe`（bsdtar），解 `.tar.gz` 不用装东西。产物（安装包）另外单独送：

```bash
scp windows/release/Familiar-Setup.exe llmin:C:/familiar-win/
```

> 解出来的 `src\` 里没有 `core\.venv`、`web\node_modules`、`web\dist`、`windows\node_modules`——都是 gitignore 的。前端产物要么本机打包时一起带（`scp -r web/dist llmin:C:/familiar-win/src/web/`），要么在 llmin 上 `npm ci && npm run build:zh`（第 2 节）。

## 2. llmin 上装依赖：最小一组

Node 24 已经有了，装的是 Python 侧的（Core 要 Python ≥ 3.12，**不要**指望系统 Python）：

```powershell
# 2.1 uv（Core 的 Python 与依赖都由它管，产品包也是这么干的）
powershell -ExecutionPolicy Bypass -c "irm https://astral.sh/uv/install.ps1 | iex"
$env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
uv --version

# 2.2 Python 3.12（装到 uv 自己的目录，不动系统）
uv python install 3.12

# 2.3 Core 依赖（core 依赖 diary，pyproject 里是 path = ../diary，一条命令两个都装）
cd C:\familiar-win\src\core
uv sync --frozen
.\.venv\Scripts\python.exe -c "import pam, agent_diary, sys; print(sys.version); print(pam.__file__)"
```

- 国内网络慢就加索引：`$env:UV_DEFAULT_INDEX = "https://pypi.tuna.tsinghua.edu.cn/simple"`，再跑一次 `uv sync --frozen`。
- **Electron 运行时不用单独装**：源码跑法只需要浏览器打开 `http://127.0.0.1:18880`；要跑 Electron 壳就用第 3 节的安装包（壳 + Core 一起装好）。
- 前端要重编（改了 `web/`）才需要：
  ```powershell
  cd C:\familiar-win\src\web
  npm ci
  npm run build:zh
  ```

## 3. 方式 A（首选）：装打好的包，验「打包链路本身」

这条验的是发版产物在真 Windows 上能不能活，也是「Windows 端测试就绪」的真正验收。

```powershell
cd C:\familiar-win
.\Familiar-Setup.exe            # 向导：可改安装目录，装在当前用户下，不要管理员
```

装完从开始菜单起 Familiar。首次启动壳会自己把 Core 环境备好（uv → Python 3.12 → 按 `uv.lock` 装依赖，全程在 `%USERPROFILE%\.pam-solo\runtime\`，页面显示「准备运行环境」的 tool/python/deps/config 四步）。日志：

```powershell
Get-Content "$env:USERPROFILE\.pam-solo\pam-core.log" -Tail 40 -Wait
Invoke-RestMethod http://127.0.0.1:18820/v1/health | ConvertTo-Json -Depth 4
```

- 未签名包首次打开会弹 SmartScreen：**更多信息 › 仍要运行**（没证书，这是预期，不是失败）。
- 首次联网装依赖是这条路上最可能卡的地方（PyPI → 清华 → 阿里云自动换源，`core_env.py` 每次换源前测速）。卡住看 `%USERPROFILE%\.pam-solo\install-failures.log` 和 `runtime\deps-status.json`。

## 4. 方式 B：源码跑 Core + Web（验 HEAD 代码，端口 18880）

```powershell
# 4.1 起 Core（前台，日志直接打在窗口里；Ctrl+C 停）
cd C:\familiar-win\src
$env:PAM_HOME        = "C:\familiar-win\data"
$env:PAM_NODE_ID     = "win-solo"
$env:PAM_STANDALONE  = "1"
$env:PAM_PORT        = "18880"
$env:FAMILIAR_EDITION = "standard"      # 企业版开关：standard 下不该看见任何管理入口
$env:PYTHONPATH      = "C:\familiar-win\src\core\src;C:\familiar-win\src\diary\src"
$env:PYTHONUTF8      = "1"
C:\familiar-win\src\core\.venv\Scripts\python.exe -m pam.cli serve --port 18880 --web-dir C:\familiar-win\src\web\dist
```

期望第一行：`pam serve：http://127.0.0.1:18880  WS /v1/ws  web=C:\familiar-win\src\web\dist  调度器 tick=15.0s  数据目录 C:\familiar-win\data`

```powershell
# 4.2 另开一个 PowerShell 做冒烟
Invoke-RestMethod http://127.0.0.1:18880/v1/health | ConvertTo-Json -Depth 4
(Invoke-WebRequest http://127.0.0.1:18880/ -UseBasicParsing).StatusCode              # 200
$env:PAM_HOME="C:\familiar-win\data"; $env:PYTHONPATH="C:\familiar-win\src\core\src;C:\familiar-win\src\diary\src"
C:\familiar-win\src\core\.venv\Scripts\python.exe -m pam.cli pair --link-only        # familiar://join#...
```

冒烟通过的口径（本机 macOS 同代码已实测，见下节「已验证 / 未验证」）：

| 检查 | 期望 |
|---|---|
| `/v1/health` 的 `ok` | `true` |
| `/v1/health` 的 `core_version.version` | 与仓库 `VERSION` 一致（`0.6.1`），`sha` = 提交前 8 位 |
| `/v1/health` 的 `web_version` / `web_build` | 非空（空 = `--web-dir` 指错了，页面会是占位页而不是应用） |
| `GET /` | 200，且返回的 HTML 里有 `<div id="root">`（真实应用，不是占位页） |
| `pam pair --link-only` | 打出一行 `familiar://join#...` |
| 事件循环 | `pam-core` 日志里没有连续 `事件循环卡顿` |

局域网访问（其它设备连这台机）：`--host 192.168.1.11` 追加到 4.1 的命令上，并放行防火墙（首次监听会弹「允许访问」）：

```powershell
New-NetFirewallRule -DisplayName "Familiar 18880" -Direction Inbound -LocalPort 18880 -Protocol TCP -Action Allow
```

## 5. Windows 端要验的功能清单

装包版（18820）和源码版（18880）都照这张表过一遍，打勾即通过；任一不通过就把 `%USERPROFILE%\.pam-solo\log*`（或 `C:\familiar-win\data\logs`）和截图带回来。

- [ ] **登录 / 配对**：设置 › 设备里有本机；`pam pair --link-only` 的链接能在浏览器 / 手机打开并完成加入；刷新后仍是同一 `host_id`
- [ ] **项目页**：侧栏「项目」能列出目录、能新建 / 进入一个项目，路径是 Windows 路径（`C:\...`）且中文名不乱码
- [ ] **会话**：新建会话、发一条消息、流式回包完整结束；历史里能重新打开这条会话
- [ ] **发图片**：拖一张 PNG 进输入框 → 预览正常 → 发出后能显示缩略图并点开大图（真图，不是坏图占位）
- [ ] **设备权限入口**：设置 › 设备 / 权限页能打开，列出本机能力（文件、浏览器、屏幕等），开关状态刷新后保持
- [ ] **Fork 重跑**：在一轮回答上 Fork，改一句再跑；两条线都能独立继续
- [ ] **两线对比**：Fork 出来的两条线能并排对比（差异高亮），切换 / 关闭不丢消息
- [ ] **检视报告页**：检视 / 报告页能打开，内容有数据（不是空壳），导出或刷新后一致
- [ ] **企业版开关在 standard 下不可见**：`FAMILIAR_EDITION` 不设或 `standard` 时，界面里没有「管理」「审计」「实例」入口，`/admin/*` 打不开；后端 `pam.enterprise` 不进 `sys.modules`：
  ```powershell
  C:\familiar-win\src\core\.venv\Scripts\python.exe -c "import sys, pam.edition as e; print(e.current()); print('pam.enterprise' in sys.modules)"
  ```
  期望 `standard` / `False`。
- [ ] **壳的基本行为**（仅装包版）：托盘图标在、关窗口进托盘、深链 `familiar://` 能唤起已装应用

## 6. 失败回滚

停：

```powershell
# 源码版：按端口找
Get-NetTCPConnection -LocalPort 18880 -State Listen | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force }
# 装包版：壳
Stop-Process -Name Familiar -Force
# 装包版残留的本机核（壳被强杀后可能还在跑）
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*pam.cli*serve*' } |
  ForEach-Object { & taskkill.exe /PID $_.ProcessId /T /F }
```

清数据（**先停进程再删**，删之前可以把整个目录 `Compress-Archive` 存一份回来查）：

```powershell
# 装包版：壳的卸载器自带「连数据一起删」
& "$env:LOCALAPPDATA\Programs\Familiar\Uninstall Familiar.exe" /S --delete-app-data
# 手工兜底（卸载器不在 / 只想清核）
Remove-Item -Recurse -Force "$env:USERPROFILE\.pam-solo", "$env:APPDATA\Familiar", "$env:LOCALAPPDATA\familiar-windows-updater" -ErrorAction SilentlyContinue
# 源码版
Remove-Item -Recurse -Force C:\familiar-win\data
```

装包版想只重装不动数据：直接再跑一次 `Familiar-Setup.exe`（卸载页默认「只删程序，不删数据」）。

## 7. 已验证 / 未验证（写这份时 llmin 离线）

已验证（本机 macOS + daheng Linux，同一份代码 / 同一份 `web/dist`）：
- `node windows/scripts/build_win.mjs --locale zh` 两个平台都能出 NSIS 安装包（本机 macOS arm64 `120,886,223` 字节、`sha256 530caaf6…`；daheng Linux `120,886,237` 字节、`sha256 caf59494…`），`--dry-run` 解析正常。**脚本没有 `--help`**：写 `--help` 当没写，会直接进入真实构建（第一次踩坑就是它）。
- 本机 macOS 用 `core/.venv` 在 18880 起 Core：`/v1/health` 返回 `ok=true`、`core_version 0.6.1`、`web_version 0.6.1`、`web_build=f2fb1b2d489a`，`GET /` 返回真实应用 HTML，`pam pair --link-only` 出 `familiar://join#...`。

未验证（必须在 llmin 上第一次跑才知道）：
- `uv` 在 Windows 上装 Python 3.12 + `uv sync --frozen` 的耗时与是否踩到平台专属依赖（`playwright` 在 Windows 上要能装到 wheel）。
- 源码版首启：`pam.cli serve` 在 Windows 上要不要额外的 `PAM_*`（本文件给的四个是按 `windows/src/local-core.ts` 的 `coreEnv()` 抄的）。
- 装包版首启的联网装依赖（PyPI / 清华 / 阿里云三源测速切换）在这台机器网络下的表现。
- 深链注册、托盘、SmartScreen 提示的实际表现。
