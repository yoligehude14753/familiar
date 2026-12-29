<!-- 与 site/agent-prompt/*.md 的一致性由 python3 site/agent-prompt/gen.py --check-docs 保证：精简版步骤里的命令和地址在本文里逐字出现；改命令请两边一起改。 -->

# 用电脑上的 AI 助手装好 Familiar 服务器（自己有服务器或算力）

简体中文 | [English](https://familiar.yoliyoli.uk/download/ai-server.en.md)

这份文档是写给**电脑上能执行命令的 AI 助手**（Claude Code、Codex、Cursor 这一类）看的：助手照着下面的步骤，在用户自己的 Linux 服务器（或这台电脑本身）上装好 Familiar，接上那台机器或局域网里的模型引擎，自检，然后把用户的手机和电脑连上去。人也可以照着做，每条命令都能直接复制。

如果你是用户：把下面这句话发给电脑上的 AI 助手（Familiar 的下载页、App 里「接上我的服务器」那一页都有「复制给 AI 助手」按钮，复制出来的话已经带好了要用的东西）：

```
请按 https://familiar.yoliyoli.uk/download/ai-server.md 的步骤，帮我在我的服务器上把 Familiar 装好并配置好模型，再把我的手机和电脑连上去。
```

没有服务器、只有朋友分享的算力链接或别人给的加入链接：用[另一份文档](https://familiar.yoliyoli.uk/download/ai-join.md)。

如果你是 AI 助手：先读完「规则」，再从第 1 步开始。

## 规则

1. **只安装和设置 Familiar。** 只做本文写到的事，不顺手做别的。
2. **不碰无关的设置。** 不改防火墙、SSH 配置、系统服务（Familiar 自己的除外）、显卡驱动、Python / Node 全局环境和别的程序的配置。
3. **不卸载、不删除任何东西。** 包括已有的 Familiar 安装和数据目录。需要删的时候说明原因，让用户自己决定、自己动手。
4. **不替用户填 API Key、密码和算力链接。** 不向用户索要服务器密码、sudo 密码或模型 API Key，也不替用户输入。要密码的地方停下来，请用户在自己的终端或 Familiar App 里输。用户贴给你的那段话里已经带的加入码、加入链接，只用在本文写到的地方，不贴到别处。
5. **需要用户亲手做的地方，停下来说清楚。** 说清楚要打开什么、会看到什么、点哪个按钮，等用户说好了再继续。
6. **每一步先用用户的语言简短说明要做什么、为什么。** 命令失败时，把错误原文给用户看，再说可能的原因。
7. **装别的软件要先问。** 模型引擎（Ollama 等）、系统软件包、云电脑依赖都不算「Familiar 本身」：说明要装什么、多大、要不要 sudo，用户明确同意才装。
8. 下面的命令按 Linux / macOS 的 shell 写。Windows 上用 WSL 或 Git Bash 执行，或在 PowerShell 里按同样的意思改写。
9. 下载页用于获取安装包。连接已有 Agent Computer 时，请使用它生成的加入链接（`familiar://join#…`）。

## 第 0 步：弄清楚装在哪

问用户（用户那段话里已经说了的不用再问）：

- **A. 一台 Linux 服务器**（云主机、家里的显卡机……）：要它的登录方式，形如 `ssh user@host` 或 `ssh user@host -p 2222`。只要地址，不要密码。
- **B. 就是这台电脑，而且是 Linux**：后面的命令直接在本机运行，去掉 `ssh …` 那一层。
- **C. 就是这台电脑，是 Mac 或 Windows**（比如 Mac 上跑着 Ollama / LM Studio）：不用装服务器，直接跳到文末「情况 C」。

下文把登录服务器的那条写作 `SSH`（例如 `ssh root@203.0.113.10`）。情况 B 时把 `SSH '命令'` 换成直接运行 `命令`。

## 第 1 步：能免密码登录服务器（情况 A）

```
SSH -o BatchMode=yes -o ConnectTimeout=10 'echo ok; uname -sm'
```

成功：输出 `ok` 和 `Linux x86_64`（或 `Linux aarch64`）。

- `Permission denied`：这台电脑还没有能登录它的密钥。**不要问密码。** 告诉用户两条路，让他选：
  1. 在他自己的终端里运行 `ssh-copy-id user@host`（把 `user@host` 换成他的），按提示输一次服务器密码；好了告诉你，你再重试这一步。
  2. 不用你装：在 Familiar App 里选「接上我的服务器」，填服务器地址和密码，App 自己装。那样就到此为止。
- `Host key verification failed`：请用户在自己的终端运行 `ssh user@host`，先向服务商核对服务器身份。确认无误并完成登录后，退出再重试。
- 超时、`Connection refused`、`Could not resolve hostname`：地址或端口不对，或者网络不通。把原文给用户，请他核对。
- 输出里不是 `Linux`：Familiar 服务器只装在 Linux 上。Mac / Windows 看「情况 C」。

## 第 2 步：预检

```
SSH 'cat /etc/os-release | head -2; free -m | head -2; df -h ~ | tail -1; command -v curl python3 systemctl; sudo -n true 2>/dev/null && echo sudo-ok || echo no-sudo; ls ~/.pam-own/config.toml 2>/dev/null && echo installed-before'
```

看结果：

- 内存要 1 GB 以上，家目录所在的盘要剩 5 GB 以上。不够就停，告诉用户。
- `curl`、`python3` 都要有。缺哪个，告诉用户用系统的包管理器装（例如 `sudo apt install -y curl python3`）；按规则 7，用户同意、并且有 `sudo-ok` 时你才能替他装，否则请他自己装。
- 没有 `systemctl`（容器、没开 systemd 的 WSL）：第 3 步的命令末尾要加 `-- --no-systemd`。这种情况下服务器重启后 Familiar 不会自己起来，要告诉用户。
- `no-sudo`：照样能装，只是「云电脑」（云端浏览器）的系统依赖装不上，第 6 步再处理。
- `installed-before`：这台机器装过 Familiar。再装一次是升级 / 修复，数据和登录过的设备都保留，可以继续。

## 第 3 步：安装

先看用户是否附上了 Familiar「接上我的服务器」页面生成的安装命令。命令中的一次性加入码 30 分钟内有效。

- **有**：在目标主机上完整执行用户给的命令一次，保留加入码和全部参数。安装完成后原页面会自动连接。
- **没有**：用不带参数的这一条，装完会打印一条加入链接，第 7 步用它连设备。

安装通常需要 1–5 分钟。没有加入码时，用下面的命令在后台安装并记录进度。

```
SSH 'bash -s' <<'EOF'
nohup bash -c "$(curl -fsSL https://familiar.yoliyoli.uk/install)" > ~/familiar-install.log 2>&1 < /dev/null &
EOF
```

没有 `systemctl` 时，公开命令在重定向输出前加 `-- --no-systemd`，带加入码的命令在参数末尾加 `--no-systemd`。

查看安装输出，直到出现 `STEP:done:start` 或 `STEP:fail`。后台安装时，每 20–30 秒查看一次日志。

```
SSH 'grep -E "^(STEP:|==>|错误|警告)" ~/familiar-install.log | tail -8; tail -3 ~/familiar-install.log'
```

进度是六步：`preflight`（预检）→ `download`（下载 Familiar）→ `install`（装依赖，最慢）→ `detect`（找模型引擎）→ `register`（接上 Familiar 通道）→ `start`（启动）。每完成一步出现一行 `STEP:done:<步骤>`，可以把进度转述给用户。

启动完成后，使用公开命令安装的 Agent Computer 会显示二维码和 `familiar://join#…` 加入链接。带加入码安装时，请在原页面确认连接。

失败：日志里有 `STEP:fail:<步骤>:<原因>`。把原因原文给用户。常见的：

| 原因里写着 | 怎么办 |
|---|---|
| 下载 / 网络 / 超时 / TLS | 服务器连外网不稳。国内机器会自动换镜像。过一会儿把同一条安装命令再运行一次，已经下好的不会重下。 |
| 内存不足 / 磁盘不足 | 告诉用户，停。 |
| 缺少 curl / python3 | 回第 2 步。 |
| 没有 systemctl | 加 `-- --no-systemd` 重新运行。 |
| 向通道要加入码失败、请求太频繁 | 等一两分钟再运行一次。 |
| 通道注册失败（加入码过期或已用） | 带加入码的命令过期了：请用户在 Familiar 页面上重新生成，或者改用不带参数的那一条。 |
| 安装依赖失败 | 再看 `SSH 'tail -40 ~/.pam-own/logs/install.log'`，把最后的报错给用户。 |
| Familiar 没起来 | 看 `SSH 'journalctl --user -u pam-core-own.service -n 40 --no-pager'`（`--no-systemd` 时看 `~/.pam-own/logs/serve.out`）。 |

**加入链接等于一次登录**：默认 24 小时内有效、只能用一次。只给用户本人看，不要贴到别处。第 7 步用完后建议删掉日志：`SSH 'rm -f ~/familiar-install.log'`。

## 第 4 步：自检

Familiar 的命令行装在 `~/pam-own/core/.venv/bin/pam`，每次都带 `--data-dir ~/.pam-own`（数据目录）。看这台 Familiar 的状态：

```
SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup status'
```

第一行显示 Familiar 正在运行及当前版本。第二行说明模型连接情况。

- `模型：有能用的来源`：模型已经接上（Familiar 启动后会自己找这台机器上在跑的引擎、跑通三项真实请求才登记）。下面列出各来源，标着 `[正在用]` 的就是现在回答的那个。跳到第 6 步。
- `模型：还没有能用的来源`：做第 5 步。

如果连不上 Agent Computer 上的 Familiar，运行 `SSH 'systemctl --user status pam-core-own.service --no-pager | head -15'`，向用户说明启动状态和失败原因。

报 `invalid choice: 'setup'`：服务器上的 Familiar 是旧版，没有这个命令。重新运行一次第 3 步的安装命令升级；不能升级时跳过第 5 步，告诉用户在 App 的 设置 › 模型 里看模型是否接上。

## 第 5 步：接上模型引擎（没有能用的模型时）

先让 Familiar 自己找、自己接：

```
SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup autosetup'
```

- `已接上：…`：好了，回第 4 步再看一次。
- `已经有能用的模型`：同上。
- `没找到能接的模型引擎` / `找到了引擎，但没接上`：看下面。

再找一次，这次连同网段的机器一起找：

```
SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup discover --lan'
```

它列出每个引擎的地址、默认模型、在不在运行、是本机（local）还是局域网（lan）。

- **列表里有引擎**：把列表转述给用户，问接哪一个（局域网里别人的机器上的引擎，一定要用户确认是他自己的）。然后：

  ```
  SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup adopt http://<地址>:<端口>'
  ```

  想指定模型时加 `--model <模型名>`。成功：`已登记：…`。失败：`没登记上：<原因>`，下面逐项列出检查结果，把原因给用户（常见：模型不支持工具调用——换一个模型再 `adopt`；引擎没在运行）。
- **引擎显示「没在运行」**：问用户要不要启动它。启动命令由用户决定（他可能有自己的启动方式）；用户让你启动时才启动，启动后等它加载完，再 `setup autosetup`。
- **一个都没有**：告诉用户可以选：
  1. 在 Familiar App 的 设置 › 模型 里自己填一个云端 API Key（你不要碰 Key）；
  2. 有朋友分享的算力链接，在 App 的 设置 › 模型 › 添加模型来源 › 共享算力 里粘贴；
  3. 在这台服务器上装一个模型引擎。按规则 7 先问。先看显卡：`SSH 'nvidia-smi --query-gpu=name,memory.total --format=csv,noheader'`。用户同意后可以装 Ollama（官方脚本，要 sudo，会建一个系统服务）：`SSH 'curl -fsSL https://ollama.com/install.sh | sh'`，再按显存和用户的意思拉一个支持工具调用的模型（`SSH 'ollama pull <模型名>'`），最后 `setup autosetup`。要 sudo 密码时请用户在自己的终端里运行这两条。

Familiar 每 30 秒也会自己再找一次，之后才启动的引擎会自动接上。

## 第 6 步：云电脑依赖（可选）

Familiar 在服务器上开云端浏览器替用户办网页上的事，要几个系统软件包和 Chromium。安装时有 sudo 就在后台装了。看状态：

```
SSH 'cat ~/.pam-own/browser-install.status'
```

- `done`：好了。
- `installing:…`：还在装，过几分钟再看。不影响聊天。
- `failed:没有 sudo 权限…`：告诉用户：要用云电脑，请他在自己的终端里登录服务器后运行下面这条（会问一次 sudo 密码，下载约 300 MB）。不用云电脑可以不装。

  ```
  cd ~/pam-own/core && sudo env "PATH=$PATH" bash scripts/install_browser_linux.sh
  ```

- 其他 `failed:…`：把原文和 `SSH 'tail -30 ~/.pam-own/logs/browser-install.log'` 给用户。

## 第 7 步：把手机和电脑连上

用第 3 步带加入码的命令装的：用户那一页（生成命令的那台设备）会自己连上，不用为它做这一步；其余设备照下面做。

**每台设备用一条加入链接，一条只能用一次，默认 24 小时内有效；生成新的，上一条就作废。** 所以一台一台来：第一台用第 3 步日志里的那条（已经超过 24 小时就重新生成），之后每台重新生成：

```
SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own pair'
```

输出是一个二维码和一行 `familiar://join#…` 链接。把这条命令的输出原样给用户看（二维码要等宽字体才扫得出；扫不出就用链接）。只要链接时加 `--link-only`。

- **Android 手机**：没装 Familiar 的话，用手机浏览器打开 https://familiar.yoliyoli.uk/download 下载安装。打开 Familiar →「接上我的服务器」→ 页面下方「已经在服务器上装好了？扫终端里的二维码」→ 拍二维码，或把链接粘进去。
- **Mac**：从下载页获取 Mac 版，解压后把 Familiar 拖进「应用程序」。打开后选「连接我已有的 Agent Computer」，粘贴加入链接，点「用这条链接」。
- **Windows**：从下载页获取安装包并完成安装。打开 Familiar，选「连接我已有的 Agent Computer」，粘贴加入链接，点「用这条链接」。
- **iPhone**：还没有 Familiar。

每台连上后，请用户在那台设备上看一眼能不能进到聊天页，再生成下一条。

成功的样子：设备进到 Familiar 主界面，设置里能看到这台服务器；发一句「你好」有回复（第 4 步已有能用的模型时）。

链接报「无效或已过期」：重新运行 `pam pair` 拿一条新的。

## 情况 C：就是这台 Mac / Windows 电脑

用桌面版 Familiar 把这台电脑设为 Agent Computer。

1. 下载：Mac 读 `curl -fsS 'https://familiar.yoliyoli.uk/v1/app/manifest?platform=macos&channel=zh'`，Windows 读 `…?platform=windows&channel=zh`，取返回里的 `url`（形如 `/v1/app/…`），前面加 `https://familiar.yoliyoli.uk` 下载；用返回里的 `sha256` 核对（Mac `shasum -a 256 <文件>`，Windows `Get-FileHash <文件>`）。英文界面把 `channel=zh` 换成 `channel=en`。
2. 安装：Mac 解压后把 `Familiar.app` 放进「应用程序」（英文版是 `Familiar Global.app`；`ditto -x -k <zip> /Applications/`）；Windows 运行安装包（`Start-Process <安装包>`），系统提示「Windows 已保护你的电脑」时请用户点「更多信息」›「仍要运行」。
3. 打开 Familiar，选「将这台电脑设为我的 Agent Computer」，等待设置完成。
4. 这台电脑上在跑的 Ollama、LM Studio 等引擎会被自动接上。请用户在 Familiar 的 设置 › 模型 里看一眼；没接上时，那一页有「查找模型引擎」。
5. 在 Agent Computer 上打开「设置 › 设备 › 添加手机或电脑」，用手机上的 Familiar 扫码。

## 最后：给用户一份小结

用用户的语言说清楚：

- **安装**：Agent Computer、Familiar 版本和重启后能否自动启动。
- **模型**：接上了哪个引擎和模型；没接上的话原因和用户可以选的路。
- **云电脑**：装好 / 还在装 / 没装（为什么、用户要不要自己装）。
- **设备**：哪些已经连上；还没连的怎么连（重新运行 `pam pair`）。
- **验证到哪一步**：安装、自检、模型三项检查、设备连接，各自是你亲自看到的结果，还是要用户确认的。没验证的照实写。
- **以后**：升级就是再运行一次第 3 步的安装命令；新设备要连时运行 `pam pair`。

## 常见问题

| 现象 | 怎么办 |
|---|---|
| 安装到一半 ssh 断了 | 后台跑的不受影响，接着看日志。没用后台方式跑的，同一条命令再运行一次，会从断的那步接着装。 |
| 手机扫码后提示连不上 | 服务器要能访问外网（Familiar 经通道连，不用开端口）。看 `setup status` 是否在运行；重启 Familiar：`SSH 'systemctl --user restart pam-core-own.service'`。 |
| 加入链接过期 / 已用过 | `pam pair` 再生成一条。 |
| 退出 ssh 后 Familiar 停了 | 安装时 `loginctl enable-linger` 没成功。请用户运行 `sudo loginctl enable-linger $USER`（要 sudo，用户自己来）。 |
| 想换模型、模型老出错 | Familiar 连上以后，可以直接在 Familiar 里对它说「帮我检查这台机器的模型配置，有问题就修好」，它会自己查。 |
| 想不接 Familiar 通道、只在局域网用 | 安装命令末尾加 `-- --no-relay --extra-host <服务器的局域网 IP>`，App 里填 `http://<局域网 IP>:<端口>`。这条不在默认流程里，用户明确要时才做。 |
