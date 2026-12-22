// 由 site/agent-prompt/gen.py 从 site/agent-prompt/*.md 生成，不要手改
package dev.yoli.pam.ui

internal object AgentPromptText {
    class Entry(val head: String, val headWith: String, val body: String)

    val all: Map<String, Entry> = mapOf(
        "server.zh" to Entry(
"""请帮我在我的服务器上把 Familiar 装好并配置好模型，再把我的手机和电脑连上去。步骤在下面。""",
"""请帮我在我的服务器上把 Familiar 装好并配置好模型，再把我的手机和电脑连上去。步骤在下面。

用这条安装命令（带一次性加入码，30 分钟内有效，装好后我这边的 Familiar 页面会自己连上）：
{x}""",
"""最新版步骤在 https://familiar.yoliyoli.uk/download/ai-server.md ，打得开就以它为准；打不开（不能联网或连不上）就照下面这份精简版做，它能独立走完。

# Familiar 服务器安装（精简版）

规则：只安装和设置 Familiar，不顺手做别的；不改防火墙、SSH 配置、显卡驱动、全局 Python / Node 和别的程序；不卸载、不删除任何东西；不向我要、也不替我输服务器密码、sudo 密码、API Key；要我亲手做的地方停下来说清楚；每一步先说要做什么，命令失败把错误原文给我看；装别的软件（模型引擎、系统软件包）先问我。

下文 SSH 指登录服务器的那条（例如 ssh root@203.0.113.10，只要地址不要密码）。就在这台 Linux 电脑上装：去掉 SSH 那一层直接运行。这台是 Mac / Windows、不装 Linux 服务器：看最后「Mac / Windows」。
familiar.yoliyoli.uk 只是下载地址，不是谁的 Familiar：不要把它填进首屏的「粘贴加入链接」框里。要加入别人的 Familiar，用对方给的加入链接或 Familiar 地址。

1. 免密登录：SSH -o BatchMode=yes -o ConnectTimeout=10 'echo ok; uname -sm' ，要看到 ok 和 Linux。
   - Permission denied：不要问密码。请我在自己的终端运行 ssh-copy-id user@host，好了再试。
   - Host key verification failed：请我在自己的终端 ssh 一次、核对后输入 yes。
2. 预检：SSH 'free -m | head -2; df -h ~ | tail -1; command -v curl python3 systemctl; sudo -n true 2>/dev/null && echo sudo-ok || echo no-sudo'
   内存要 1 GB 以上、家目录的盘剩 5 GB 以上、要有 curl 和 python3，不满足就停下告诉我。没有 systemctl：第 3 步的安装命令末尾加 -- --no-systemd（服务器重启后 Familiar 不会自己起来）。no-sudo 也能装。
3. 安装（1–5 分钟，放后台跑、输出写进日志）：
   SSH 'bash -s' <<'EOF'
   nohup bash -c "${'$'}(curl -fsSL https://familiar.yoliyoli.uk/install)" > ~/familiar-install.log 2>&1 < /dev/null &
   EOF
   我给了以 PAM_CLAIM= 开头的安装命令时用那一条：在它的 bash -c 前面加 nohup，末尾加 > ~/familiar-install.log 2>&1 < /dev/null &，其余一个字不改。
   每 20–30 秒看一次进度：SSH 'grep -E "^(STEP:|==>|错误|警告)" ~/familiar-install.log | tail -8; tail -3 ~/familiar-install.log'
   成功：出现「Core 已就绪」，下面有一个二维码和一行 familiar://join#… 加入链接（带加入码装的没有链接）。加入链接默认 24 小时内有效、只能用一次，只给我看。
   失败：日志里有 STEP:fail:<步骤>:<原因>，把原因给我。网络、下载、超时类：过一会儿同一条命令再运行一次。
4. 自检：SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup status'
   第一行「Core 在运行」。第二行「有能用的来源」就跳到第 6 步；「还没有能用的来源」做第 5 步。
5. 接模型：
   - SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup autosetup' ，出现「已接上」就好了。
   - 没接上：SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup discover --lan' 列出引擎，把列表给我、问我接哪个（局域网里的一定要我确认是我的），再 SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup adopt http://<地址>:<端口>'
   - 一个都没有：告诉我可以在 Familiar App 的 设置 › 模型 里自己填 API Key，或粘贴朋友分享的算力链接；要在服务器上装 Ollama 等引擎先问我。
6. 云电脑依赖（可选）：SSH 'cat ~/.pam-own/browser-install.status' 。done 就好；installing 等几分钟；failed:没有 sudo 权限 时请我在服务器上自己运行 cd ~/pam-own/core && sudo env "PATH=${'$'}PATH" bash scripts/install_browser_linux.sh 。
7. 连手机和电脑：每台设备用一条加入链接，一条只能用一次。第一台用第 3 步日志里的那条，之后每台运行 SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own pair' 生成新的，把输出原样给我。
   - Android：用手机浏览器打开 https://familiar.yoliyoli.uk/download 装 Familiar →「接上我的服务器」→「已经在服务器上装好了？扫终端里的二维码」→ 扫码或粘贴链接。
   - Mac / Windows：从同一个下载页装 Familiar → 首屏点「连接我已有的 Agent Computer」→ 粘贴链接 →「用这条链接」。
   - iPhone：还没有 Familiar。

Mac / Windows（不装 Linux 服务器）：从 https://familiar.yoliyoli.uk/download 装 Familiar 桌面版，请我打开后点「将这台电脑设为我的 Agent Computer」；这台电脑上在跑的 Ollama、LM Studio 会自动接上。手机：在电脑的 Familiar 里打开 设置 › 设备 › 添加手机，用手机上的 Familiar 扫码。

最后给我一份小结：装在哪、Familiar 版本、接上了哪个模型、云电脑装没装、哪些设备连上了；哪些是你亲眼看到的结果，哪些还要我确认。"""),
        "server.en" to Entry(
"""Please install Familiar on my server, set up its models, and connect my phone and computer to it. The steps are below.""",
"""Please install Familiar on my server, set up its models, and connect my phone and computer to it. The steps are below.

Use this install command (it carries a one-time join code valid for 30 minutes; my Familiar page connects by itself once it is installed):
{x}""",
"""The latest steps are at https://familiar.yoliyoli.uk/download/ai-server.en.md . If you can open it, follow that; if you cannot (no web access, or it does not load), follow the condensed version below, which is complete on its own.

# Installing the Familiar server (condensed)

Rules: only install and set up Familiar, nothing else; do not touch the firewall, SSH config, GPU drivers, global Python / Node or other programs; do not uninstall or delete anything; never ask me for, or type in, the server password, sudo password or an API key; stop and explain wherever I have to do something myself; before each step say what you are about to do, and when a command fails show me the exact error; ask me before installing any other software (model engines, system packages).

Below, SSH stands for the command that logs in to the server (for example ssh root@203.0.113.10; the address only, never a password). Installing on this Linux computer itself: drop the SSH part and run the command directly. This is a Mac / Windows PC and no Linux server: see "Mac / Windows" at the end.
familiar.yoliyoli.uk is a download address only, not anyone's Familiar: never paste it into the first screen’s join-link box. To join someone else's Familiar, use the join link or Familiar address they gave you.

1. Passwordless login: SSH -o BatchMode=yes -o ConnectTimeout=10 'echo ok; uname -sm' must print ok and Linux.
   - Permission denied: do not ask for a password. Ask me to run ssh-copy-id user@host in my own terminal, then retry.
   - Host key verification failed: ask me to ssh once in my own terminal, check the fingerprint and type yes.
2. Pre-check: SSH 'free -m | head -2; df -h ~ | tail -1; command -v curl python3 systemctl; sudo -n true 2>/dev/null && echo sudo-ok || echo no-sudo'
   Needs more than 1 GB of memory, more than 5 GB free on the home disk, and curl and python3; otherwise stop and tell me. No systemctl: append -- --no-systemd to the install command in step 3 (Familiar will not restart by itself after a reboot). no-sudo still installs.
3. Install (1–5 minutes; run it in the background with the output in a log):
   SSH 'bash -s' <<'EOF'
   nohup bash -c "${'$'}(curl -fsSL https://familiar.yoliyoli.uk/install)" > ~/familiar-install.log 2>&1 < /dev/null &
   EOF
   If I gave you an install command starting with PAM_CLAIM=, use that one: put nohup before its bash -c and append > ~/familiar-install.log 2>&1 < /dev/null & , changing nothing else.
   Check progress every 20–30 seconds: SSH 'grep -E "^(STEP:|==>|错误|警告)" ~/familiar-install.log | tail -8; tail -3 ~/familiar-install.log'
   Success: "Core 已就绪" (Core is ready), followed by a QR code and a familiar://join#… join link (no link when installed with a join code). A join link is valid for 24 hours by default and works once; show it to me only.
   Failure: the log has STEP:fail:<step>:<reason>; give me the reason. Network, download or timeout reasons: run the same command again a little later.
4. Self-check: SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup status'
   The first line is "Core 在运行" (Core is running). Second line "有能用的来源" (a usable source): skip to step 6; "还没有能用的来源" (none yet): do step 5.
5. Connect a model:
   - SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup autosetup' ; "已接上" (connected) means done.
   - Not connected: SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup discover --lan' lists engines; show me the list and ask which one (anything on the LAN must be confirmed as mine), then SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup adopt http://<address>:<port>'
   - None at all: tell me I can add an API key myself under Settings › Model in the Familiar app, or paste a compute link a friend shared; ask me before installing Ollama or another engine on the server.
6. Cloud-browser dependencies (optional): SSH 'cat ~/.pam-own/browser-install.status' . done is fine; installing means wait a few minutes; for failed:没有 sudo 权限 (no sudo) ask me to run cd ~/pam-own/core && sudo env "PATH=${'$'}PATH" bash scripts/install_browser_linux.sh on the server myself.
7. Connect my phone and computer: each device needs its own join link, and a link works once. The first device uses the link from the step 3 log; for each further device run SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own pair' and show me the output as is.
   - Android: open https://familiar.yoliyoli.uk/download?lang=en in the phone's browser and install Familiar → "Connect my server" → "Already installed on the server? Scan the QR code in its terminal" → scan or paste the link.
   - Mac / Windows: install Familiar from the same download page → tap "Connect my existing Agent Computer" on the first screen → paste the link → "Use this link".
   - iPhone: there is no Familiar yet.

Mac / Windows (no Linux server): install the Familiar desktop app from https://familiar.yoliyoli.uk/download?lang=en , then ask me to open it and press "Make this computer my Agent Computer"; Ollama or LM Studio running on this computer are connected automatically. Phone: in Familiar on the computer open Settings › Devices › Add a phone and scan the QR code with Familiar on the phone.

Finally give me a summary: where it is installed, the Familiar version, which model is connected, whether the cloud browser is installed, which devices are connected; and which results you saw yourself versus which I still need to confirm."""),
        "join.zh" to Entry(
"""请帮我在这台电脑上装好 Familiar 并连上。步骤在下面。""",
"""请帮我在这台电脑上装好 Familiar，并用我手里的这个连上：{x}
步骤在下面。""",
"""最新版步骤在 https://familiar.yoliyoli.uk/download/ai-join.md ，打得开就以它为准；打不开（不能联网或连不上）就照下面这份精简版做，它能独立走完。

# 装好 Familiar 并连上（精简版）

规则：只安装和设置 Familiar，不顺手做别的；不改系统安全设置、网络、代理，不关 Gatekeeper、SmartScreen、杀毒软件；不卸载、不删除任何东西；不向我要密码或 API Key；我给的算力链接、加入链接只交给 Familiar（经剪贴板），不发到别处、不写进别的文件；打开 App 后的选择、系统安全提示、Familiar 里的「添加」「连接」都由我自己点，你说清楚屏幕上会出现什么、点哪个，等我说好了再继续，不要用脚本模拟点击；命令失败把错误原文给我看。
familiar.yoliyoli.uk 只是下载地址，不是谁的 Familiar：不要把它填进首屏的「粘贴加入链接」框里。要加入别人的 Familiar，用对方给的加入链接或 Familiar 地址。

1. 我手里是什么（没给就问我）：
   - 算力链接 FAMILIAR-XXXX-XXXX-XXXX-XXXX（或 https://familiar.yoliyoli.uk/s#FAMILIAR-… 链接）：朋友分给我的模型，走路线 A。
   - 加入链接 familiar://join#…（默认 24 小时内有效、只能用一次）或 Familiar 地址 https://…/h/…：走路线 B。
2. 能不能装：Mac 运行 uname -sm; sw_vers -productVersion ，要 arm64 且 14 以上；Windows（PowerShell）要 Windows 10 / 11、AMD64。Intel Mac、更老的系统、Linux 都装不了：告诉我，直接做第 5 步（手机）。
3. 下载安装（装过就跳过：Mac ls -d /Applications/Familiar*.app；Windows 运行 ${'$'}familiar = (Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' -ErrorAction SilentlyContinue | Where-Object DisplayName -eq 'Familiar' | Select-Object -First 1).DisplayIcon -replace ',\d+${'$'}',''; ${'$'}familiar ，输出 Familiar.exe 的路径就是装过，装在哪个盘都行）：
   Mac：
   M=${'$'}(curl -fsS 'https://familiar.yoliyoli.uk/v1/app/manifest?platform=macos&channel=zh')
   URL=https://familiar.yoliyoli.uk${'$'}(printf '%s' "${'$'}M" | python3 -c 'import json,sys; print(json.load(sys.stdin)["url"])')
   SHA=${'$'}(printf '%s' "${'$'}M" | python3 -c 'import json,sys; print(json.load(sys.stdin)["sha256"])')
   curl -fL -o ~/Downloads/Familiar.zip "${'$'}URL" && shasum -a 256 ~/Downloads/Familiar.zip | grep -q "${'$'}SHA" && echo sha-ok
   ditto -x -k ~/Downloads/Familiar.zip /Applications/ && ls -d /Applications/Familiar*.app
   Windows（PowerShell）：
   ${'$'}m = Invoke-RestMethod 'https://familiar.yoliyoli.uk/v1/app/manifest?platform=windows&channel=zh'
   ${'$'}f = "${'$'}env:USERPROFILE\Downloads\Familiar-Setup.exe"
   Invoke-WebRequest -UseBasicParsing -OutFile ${'$'}f ('https://familiar.yoliyoli.uk' + ${'$'}m.url)
   if ((Get-FileHash ${'$'}f -Algorithm SHA256).Hash -eq ${'$'}m.sha256) { 'sha-ok' }
   Start-Process -Wait ${'$'}f
   ${'$'}familiar = (Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' -ErrorAction SilentlyContinue | Where-Object DisplayName -eq 'Familiar' | Select-Object -First 1).DisplayIcon -replace ',\d+${'$'}',''; ${'$'}familiar
   没出现 sha-ok：重新下载，还不对就停下告诉我。Windows 提示「Windows 已保护你的电脑」：请我点「更多信息」›「仍要运行」。安装程序是向导：请我选安装位置（默认就行，想装到别的盘点「浏览」）→「安装」→「完成」，不要替我选；Start-Process 等我点完才返回，很久没返回就请我看一眼桌面；你在 ssh 或后台会话里运行的话，结束它（Stop-Process -Name Familiar-Setup），请我自己双击 Downloads\Familiar-Setup.exe。提示「上一个 Familiar 安装程序还没有退出」：请我过一两分钟再装，一直这样就请我重启电脑后再装。下载不了：请我在浏览器打开 https://familiar.yoliyoli.uk/download 手动下载。
4. 打开 Familiar 并连上。先把算力链接或加入链接放进剪贴板再打开 Familiar：
   Mac：printf '%s' '<算力链接或加入链接>' | pbcopy; open -a Familiar
   Windows：Set-Clipboard '<算力链接或加入链接>'; Start-Process ${'$'}familiar
   - 路线 A（算力链接）：请我在 Familiar 首屏点「安装并自动接上算力」（没有算力链接时按钮是「将这台电脑设为我的 Agent Computer」；找不到这个按钮说明 Familiar 太旧，重新做第 3 步；点了显示「这一步没成」就把原因和 %USERPROFILE%\.pam-solo\pam-core.log 最后几十行给我看，可以点「再试一次」，还不行请分享的人给一条加入链接、改走路线 B），第一次要下载几分钟。进到 Familiar 后它会问要不要添加这个算力链接，请我点「添加」；没问就请我打开 设置 › 模型 › 添加模型来源 › 共享算力 粘贴。成功：那里有这条共享算力、标着「正在用」，聊天发「你好」有回复。
   - 路线 B（链接或 Familiar 地址）：请我点「连接我已有的 Agent Computer」→ 在粘贴框里粘贴加入链接 →「用这条链接」。「链接无效或已过期」：请我问对方要一条新的。出现「在你的其他设备上确认」：请我让那台服务器上已登录的设备点「允许」。成功：进到 Familiar，发「你好」有回复。
   - Mac 提示「无法验证开发者」：macOS 15 请我到 系统设置 › 隐私与安全性 点「仍要打开」；macOS 14 在 Familiar 上右键 › 打开。
5. 手机：Android 用手机浏览器打开 https://familiar.yoliyoli.uk/download 装 Familiar（在微信里先点右上角 ··· › 在浏览器打开）；iPhone 还没有 Familiar。
   - 路线 A：请我在电脑的 Familiar 里打开 设置 › 设备 › 添加手机，手机上 Familiar 首屏点「扫码加入」扫那个二维码。
   - 路线 B：一条加入链接只能给一台设备用，请我再问对方要一条，手机上 Familiar 首屏点「扫码加入」，再选「粘贴加入链接」把那行链接贴进来。

最后给我一份小结：装好的版本和位置、走的哪条路线、连上的是什么、哪些是我确认过能聊天的、还有什么要我自己做。"""),
        "join.en" to Entry(
"""Please install Familiar on this computer and connect it. The steps are below.""",
"""Please install Familiar on this computer and connect it with this: {x}
The steps are below.""",
"""The latest steps are at https://familiar.yoliyoli.uk/download/ai-join.en.md . If you can open it, follow that; if you cannot (no web access, or it does not load), follow the condensed version below, which is complete on its own.

# Installing Familiar and connecting it (condensed)

Rules: only install and set up Familiar, nothing else; do not change system security settings, network or proxy, and do not turn off Gatekeeper, SmartScreen or antivirus; do not uninstall or delete anything; never ask me for passwords or API keys; the compute link or join link I gave you goes only to Familiar (via the clipboard), never anywhere else or into other files; choices after opening the app, system security prompts and "Add" / "Connect" in Familiar are mine to press: say what will appear and what to press, wait until I say it is done, and do not simulate clicks with scripts; when a command fails show me the exact error.
familiar.yoliyoli.uk is a download address only, not anyone's Familiar: never paste it into the first screen’s join-link box. To join someone else's Familiar, use the join link or Familiar address they gave you.

1. What I have (ask if I did not say):
   - A compute link FAMILIAR-XXXX-XXXX-XXXX-XXXX (or a https://familiar.yoliyoli.uk/s#FAMILIAR-… link): a friend sharing their models with me. Route A.
   - A join link familiar://join#… (valid for 24 hours by default, works once) or a Familiar address https://…/h/…: route B.
2. Can this computer run it: on a Mac run uname -sm; sw_vers -productVersion , which must show arm64 and 14 or later; on Windows (PowerShell) it must be Windows 10 / 11 on AMD64. Intel Macs, older systems and Linux cannot: tell me and go straight to step 5 (phone).
3. Download and install (skip if already installed: Mac ls -d /Applications/Familiar*.app ; Windows run ${'$'}familiar = (Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' -ErrorAction SilentlyContinue | Where-Object DisplayName -eq 'Familiar' | Select-Object -First 1).DisplayIcon -replace ',\d+${'$'}',''; ${'$'}familiar , which prints the path of Familiar.exe if it is installed, on any drive):
   Mac:
   M=${'$'}(curl -fsS 'https://familiar.yoliyoli.uk/v1/app/manifest?platform=macos&channel=en')
   URL=https://familiar.yoliyoli.uk${'$'}(printf '%s' "${'$'}M" | python3 -c 'import json,sys; print(json.load(sys.stdin)["url"])')
   SHA=${'$'}(printf '%s' "${'$'}M" | python3 -c 'import json,sys; print(json.load(sys.stdin)["sha256"])')
   curl -fL -o ~/Downloads/Familiar.zip "${'$'}URL" && shasum -a 256 ~/Downloads/Familiar.zip | grep -q "${'$'}SHA" && echo sha-ok
   ditto -x -k ~/Downloads/Familiar.zip /Applications/ && ls -d /Applications/Familiar*.app
   Windows (PowerShell):
   ${'$'}m = Invoke-RestMethod 'https://familiar.yoliyoli.uk/v1/app/manifest?platform=windows&channel=en'
   ${'$'}f = "${'$'}env:USERPROFILE\Downloads\Familiar-Setup.exe"
   Invoke-WebRequest -UseBasicParsing -OutFile ${'$'}f ('https://familiar.yoliyoli.uk' + ${'$'}m.url)
   if ((Get-FileHash ${'$'}f -Algorithm SHA256).Hash -eq ${'$'}m.sha256) { 'sha-ok' }
   Start-Process -Wait ${'$'}f
   ${'$'}familiar = (Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' -ErrorAction SilentlyContinue | Where-Object DisplayName -eq 'Familiar' | Select-Object -First 1).DisplayIcon -replace ',\d+${'$'}',''; ${'$'}familiar
   No sha-ok: download again; if it still fails, stop and tell me. "Windows protected your PC": ask me to click "More info" › "Run anyway". The installer is a wizard: ask me to choose where to install (the default is fine; "Browse" for another drive) → "Install" → "Finish", do not choose for me; Start-Process returns once I finish, so if it takes long ask me to look at the desktop; if you run over ssh or in a background session, stop it (Stop-Process -Name Familiar-Setup) and ask me to double-click Downloads\Familiar-Setup.exe myself. "Another Familiar installer is still running": ask me to try again in a minute or two, and to restart the computer if it keeps happening. Download fails: ask me to download it from https://familiar.yoliyoli.uk/download?lang=en in a browser.
4. Open Familiar and connect. Put the compute link or join link on the clipboard first, then open Familiar:
   Mac: printf '%s' '<compute link or join link>' | pbcopy; open -a "Familiar Global"
   Windows: Set-Clipboard '<compute link or join link>'; Start-Process ${'$'}familiar
   - Route A (compute link): ask me to press "Install and connect the compute" on the Familiar first screen (without a compute link the button reads "Make this computer my Agent Computer"; if neither is there, Familiar is too old, so redo step 3; if it says it didn't finish, show me the reason and the last few dozen lines of %USERPROFILE%\.pam-solo\pam-core.log, I can press "Try again", and if it still fails ask the sharer for a join link and take route B) on "Welcome to Familiar"; the first time takes a few minutes to download. Once in Familiar it asks whether to add the compute link: ask me to press "Add". If it does not ask, ask me to paste it under Settings › Model › Add model source › Shared compute. Success: the shared compute is listed there, marked "in use", and "hello" in chat gets a reply.
   - Route B (link or Familiar address): ask me to tap "Connect my existing Agent Computer" → paste the join link into the box → "Use this link". "Invalid or expired link": ask me to get a new one. "Confirm on your other device": ask me to have a device already signed in to that server press "Allow". Success: Familiar opens and "hello" gets a reply.
   - The Mac says it cannot verify the developer: on macOS 15 ask me to click "Open Anyway" under System Settings › Privacy & Security; on macOS 14 right-click Familiar › Open.
5. Phone: on Android open https://familiar.yoliyoli.uk/download?lang=en in the phone's browser and install Familiar; there is no iPhone version yet.
   - Route A: ask me to open Settings › Devices › Add a phone in Familiar on the computer; on the phone open Familiar and tap "Scan to join" on the first screen, then scan the QR code.
   - Route B: a join link works for one device only, so ask me to get another one; on the phone open Familiar → "Connect my server" → "Already installed on the server? Scan the QR code in its terminal".

Finally give me a summary: the installed version and where, which route, what it is connected to, what I have confirmed can chat, and what I still need to do myself."""),
    )
}
