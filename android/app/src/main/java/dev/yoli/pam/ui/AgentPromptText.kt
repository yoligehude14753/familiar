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
"""最新版步骤在 https://familiar.yoliyoli.uk/download/ai-server.md ，需要查看安装细节时可以打开。下面的步骤也能单独使用。

先确认 Familiar 要在哪台设备上运行。以后手机和其他电脑都会连到这台 Agent Computer，模型可以在这台电脑上，也可以来自我选的其他来源。如果我已经有一台在用的 Agent Computer，只想多连一台设备，直接做第 7 步。

- 我要用远程 Linux 服务器时，请问我平时怎么登录，例如 ssh user@host 或 ssh user@host -p 2222。下文用 SSH 代表这条命令。请用我给的地址、端口和用户名，先做第 1 步。
- 就在这台 Linux 电脑上装时，从第 2 步开始。直接在本机终端运行安装和检查命令。
- 如果我想让这台 Mac 或 Windows 电脑当 Agent Computer，直接看后面的「在这台电脑上运行」。已经有加入链接时，先确认我要连接哪台 Agent Computer，避免意外新建另一套 Familiar。

只安装和配置 Familiar。不要修改防火墙、SSH 配置、显卡驱动、全局 Python 或其他软件。需要装额外的系统软件或模型时，先说明用途，等我同意。密码、API Key 和系统确认由我自己处理。需要我操作时，告诉我应该在哪台设备上做什么，等我完成再继续。

1. 测试我提供的登录方式

   SSH -o BatchMode=yes -o ConnectTimeout=10 'echo ok; uname -sm'

   看到 ok 和 Linux 后，再检查这台服务器。第一次连接时，如果系统要求确认服务器身份，请让我在自己的终端核对并完成首次登录。若提示 Permission denied，请我检查用户名和登录权限。无法连接时，说明是地址不可达、登录未通过，还是登录后发现系统不合适，先别在当前电脑上安装。

2. 登录目标主机，检查安装条件

   free -m | head -2; df -h ~ | tail -1; command -v curl python3 systemctl; sudo -n true 2>/dev/null && echo sudo-ok || echo no-sudo

   确认有至少 1 GB 内存，当前用户所在的磁盘有至少 5 GB 可用空间，并且能找到 curl 和 Python 3。如果缺少其中一项，告诉我实际读到的结果和还差什么。没有免密码的管理员权限仍可安装 Familiar。请记下系统能否使用 systemd，第 3 步会用到。

   如果这台主机上已经有 Familiar，先确认我想连接现有的 Agent Computer 还是更新它。能正常打开时，先从第 4 步查看当前状态，保留已有的模型和设备。

3. 在选定的 Linux 主机上安装

   如果我在开头附了安装命令，请使用那一整条，保留一次性加入码和全部参数。请只在目标主机执行一次。页面上的命令已过期时，请我回到生成命令的页面重新获取。没有附带命令时，登录目标主机，在终端中运行下面这条公开安装命令。

   bash -c "${'$'}(curl -fsSL https://familiar.yoliyoli.uk/install)"

   如果这台主机没有 systemd，公开命令末尾要加 -- --no-systemd。带加入码的命令已有参数分隔符，只在最后加 --no-systemd。请告诉我这种安装方式在服务器重启后需要手动启动 Familiar。

   等安装程序完成下载、安装和启动。首次安装可能需要几分钟。请保持终端打开，让我知道现在进行到哪一步。如果安装中断，请说明最后完成的步骤、屏幕上显示的失败原因和下一步要检查的条件。先确认程序是否仍在安装，避免同时启动两次。

4. 确认 Agent Computer 可用

   用带加入码的命令安装时，请回到生成命令的那台设备，确认 Familiar 页面是否已经自动连上。仍在等待时，先核对安装是否完成、页面是否还开着，以及使用的命令是否来自这个页面。

   用公开命令安装时，请找安装完成后显示的二维码和 familiar://join#… 加入链接。只把它交给我，用第 7 步的方法连接第一台设备。二维码和这条链接用于同一次加入，任选一种即可。若二维码显示不全，请改用完整链接。连接后请我在「设置 › 设备」中核对 Agent Computer 名称和刚加入的设备，再打开「设置 › 模型」查看可用来源。

5. 选好用来回复的模型

   - 已有可用来源时，告诉我正在使用哪个模型，保留当前选择。若列表里有多个模型，先确认我是否要切换。
   - 我希望使用 Agent Computer 上的 Ollama 或 LM Studio 时，先确认它已启动且有可用模型。请我在模型页查找并测试连接。查到了其他电脑提供的模型时，先让我确认是哪台电脑、是否允许使用，再连接。
   - 我有算力链接时，请我打开「设置 › 模型 › 添加模型来源 › 共享算力」，粘贴链接并确认添加。若我想用云端模型，请让我自己在 Familiar 里填写服务信息和 API Key。
   - 如果还没有可用模型，请说明目前缺的是模型、连接还是授权。有安装新模型的需要时，先说明要下载什么和需要多少空间，等我选定。连接测试通过后，再用聊天验证实际回复。

6. 按需检查云电脑

   如果我要使用云电脑里的浏览器，请确认浏览器已装好。仍在安装时告诉我当前进度。需要管理员权限时，请让我在服务器上按安装指南完成授权。普通聊天不需要这一步，可以先连接设备并试发消息。

7. 连接手机和其他电脑

   在已登录的设备上打开「设置 › 设备 › 添加手机或电脑」，为下一台设备生成二维码或加入链接。加入链接默认 24 小时内有效，只能使用一次。请逐台操作，确认一台已连上再生成下一条。若提示链接无效或已过期，请重新生成。

   - Android 手机用浏览器打开 https://familiar.yoliyoli.uk/download 安装 Familiar。打开后点「扫码加入」，扫描 Agent Computer 上的二维码。两边在同一块屏幕上时，点「粘贴链接」并粘贴完整的加入链接。
   - Mac 或 Windows 电脑从同一下载页安装 Familiar。首次打开时选「连接我已有的 Agent Computer」，粘贴加入链接，点「用这条链接」。如果需要另一台设备确认，请我核对发起请求的设备名称，再在已登录的设备上点「允许」。

在这台电脑上运行

从 https://familiar.yoliyoli.uk/download 下载对应系统的桌面版。Mac 解压后把 Familiar 放入「应用程序」，Windows 打开安装向导，由我选择安装位置。首次打开时选「将这台电脑设为我的 Agent Computer」，等下载和设置完成。按第 5 步检查模型，再按第 7 步连接其他设备。下载页地址只用于获取安装包，连接 Agent Computer 要用它生成的加入链接。

请我在每台刚连上的设备上打开聊天，发送「你好」，确认能看到回复。若能进聊天却收不到回复，请分别核对设备连接和模型测试结果，说明是哪一步还没通过。

最后给我一份小结，列出 Agent Computer、Familiar 版本、当前模型、已连接的设备、聊天验证结果和还需要我操作的事项。需要云电脑时也说明浏览器的安装情况。"""),
        "server.en" to Entry(
"""Please install Familiar on my server, set up its models, and connect my phone and computer to it. The steps are below.""",
"""Please install Familiar on my server, set up its models, and connect my phone and computer to it. The steps are below.

Use the command below. Its one-time join code is valid for 30 minutes. My Familiar page will connect automatically after installation.
{x}""",
"""The latest steps are at https://familiar.yoliyoli.uk/download/ai-server.en.md . Use that guide for installation details. These steps also work on their own.

First confirm which computer will run Familiar as my Agent Computer. My phone and other computers will connect to it. If I already have an Agent Computer and just want to add a device, go to step 7.

- For a remote Linux server, ask for my login command, such as ssh user@host or ssh user@host -p 2222. SSH below stands for that command. Start at step 1.
- To install on this Linux computer, start at step 2. Run the checks and installation commands in a local terminal.
- If I want this Mac or Windows PC to be my Agent Computer, follow "Run Familiar on this computer" below.

Only install and set up Familiar. Leave the firewall, SSH settings, drivers, system Python and other software unchanged. Ask before installing extra packages or models. Let me enter passwords and API keys and confirm system prompts myself. When you need my help, tell me which device to use and what to do, then wait for me.

1. Test access to the server

   SSH -o BatchMode=yes -o ConnectTimeout=10 'echo ok; uname -sm'

   Check for ok and Linux. If this is the first connection, let me verify the server's identity in my own terminal. For a permission error, ask me to check my account and access. If the connection fails, stop and tell me what happened.

2. Sign in to the host and check the installation requirements

   free -m | head -2; df -h ~ | tail -1; command -v curl python3 systemctl; sudo -n true 2>/dev/null && echo sudo-ok || echo no-sudo

   Check for at least 1 GB of memory, 5 GB of free space on the home disk, curl and Python 3. If something is missing, tell me what you found. Familiar can install without passwordless administrator access. Note whether systemd is available for step 3. If Familiar already runs here, check whether I want to connect to it or update it before installing anything.

3. Install on the selected Linux host

   If I included a command above, use that entire command with its one-time join code. If it has expired, ask me for a new command from the same page. Otherwise, when no command was provided, run this in a terminal on the selected host.

   bash -c "${'$'}(curl -fsSL https://familiar.yoliyoli.uk/install)"

   Without systemd, append -- --no-systemd to the public command. If my command already includes a join code, append just --no-systemd after its existing arguments. Tell me I'll need to start Familiar manually after a reboot.

   Keep the terminal open until the installer finishes downloading, installing and starting Familiar. The first installation can take a few minutes. If it stops, tell me which step failed, what happened and what to check next.

4. Verify the Agent Computer

   With a one-time code, check that the page that generated the command connects automatically. If it's still waiting, check that the installation finished and the command came from that page.

   With the public command, look for the QR code and the familiar://join#… link in the installer output. Show them only to me. Use either one to connect the first device as described in step 7. Check the Agent Computer and device names in Settings › Devices, then open Settings › Models.

5. Connect a model

   - If a model is already available, tell me which one is in use and keep my selection.
   - For Ollama or LM Studio, check that it's running and has a model available. Ask me to test the connection in Settings › Models. Before using a model on another computer, ask me to confirm the computer and my permission to use it.
   - For a shared compute link, ask me to paste it under Settings › Models › Add model source › Shared compute and confirm. For a cloud model, let me enter my API key in Familiar.
   - If no model works, tell me whether the issue is availability, access or connectivity. Ask me before downloading a model.

6. Check the cloud desktop if requested

   If I need the browser, check its installation status. If installation needs administrator access, let me complete that step on the server using the guide. Chat can be tested separately.

7. Connect my phone and other computers

   On a signed-in device, open Settings › Devices › Add phone or computer. A join link works once and is valid for 24 hours by default. Connect one device at a time. Get a fresh link for each additional device or if a link has expired.

   - Android: install Familiar from https://familiar.yoliyoli.uk/download?lang=en in the phone's browser. Select "Scan to join" and scan the QR code, or choose "Paste link" and paste the full link.
   - Mac or Windows: use the same download page. Open Familiar, select "Connect to my existing Agent Computer", paste the join link and select "Use this link". If asked for confirmation, let me check the device name and select "Allow" on a signed-in device.

Run Familiar on this computer

Get the desktop app from https://familiar.yoliyoli.uk/download?lang=en . On Mac, unzip it and move Familiar to Applications. On Windows, open the installer and let me choose the location. Select "Make this computer my Agent Computer" and wait for setup to finish. Check models in step 5 and connect other devices in step 7. Use the download address only for installation.

Ask me to send "hello" in chat on each new device and check for a reply. Summarize the Agent Computer, Familiar version, active model, connected devices, chat results and anything I still need to do. Include the browser status if I requested it."""),
        "join.zh" to Entry(
"""请帮我在这台电脑上装好 Familiar 并连上。步骤在下面。""",
"""请帮我在这台电脑上装好 Familiar，并用我手里的这个连上：{x}
步骤在下面。""",
"""最新版步骤在 https://familiar.yoliyoli.uk/download/ai-join.md ，需要查看安装细节时可以打开。下面的步骤也能单独使用。

先帮我确认手里的链接能做什么，再安装。连接已有 Agent Computer 和添加别人分享的模型是两件事。选对入口后，我才会看到想加入的那台电脑，或用上朋友分享的模型。

只安装和设置 Familiar。保留已有软件和数据，不更改系统安全设置、网络或代理。需要输入密码、确认系统提示或选择 Agent Computer 时，请说清楚屏幕上会出现什么，由我自己操作。我的链接只用来连接 Familiar，不要把它写入文件、命令历史或发到其他地方。需要粘贴时请让我复制原文。

1. 看我拿到了什么

   - 以 familiar://join#… 开头的加入链接，或另一台设备上显示的加入二维码，用来连接已经在运行的 Agent Computer。请按第 4 步的「加入已有 Agent Computer」操作。链接默认 24 小时内有效，只能使用一次。
   - 如果我拿到的是 Familiar 地址，例如带有 /h/ 的网址，请先确认是谁发给我的、要连接哪台 Agent Computer。第一次登录可能需要已登录的设备批准。若当前页面要求加入链接，请我从原来的设备生成一条。
   - 形如 FAMILIAR-XXXX-XXXX-XXXX-XXXX 的口令或 https://familiar.yoliyoli.uk/s#FAMILIAR-… 算力链接，用来把朋友分享的模型添加到我的 Familiar。按第 4 步的「添加共享算力」操作。已有 Agent Computer 时可以直接在上面添加。
   - 如果只有下载页，先问我有没有正在使用 Familiar 的设备。已经有的话，请我在那台设备上打开「设置 › 设备 › 添加手机或电脑」。如果是别人邀请我加入，请我向对方索取新链接。下载页地址不能用来加入 Agent Computer。

2. 确认这台电脑能用哪个安装包

   先检查 Familiar 是否已安装。Mac 在「应用程序」中查看，Windows 在开始菜单或「已安装的应用」里查找。已经能打开就直接做第 4 步。若 Familiar 已连上 Agent Computer，请我核对它的名称，避免切换到另一台设备。

   需要安装时，确认操作系统、版本和处理器。Mac 可以分别运行 uname -sm 和 sw_vers -productVersion 查看芯片和系统版本。Windows 在「设置 › 系统 › 系统信息」查看系统类型。把结果与官方下载页的要求对照，选择匹配系统、处理器和界面语言的版本。如果没有匹配的安装包，告诉我哪一项不符。已有 Agent Computer 时也可以先做第 6 步连接手机。

3. 下载安装并核对文件

   手动安装时，请我用系统浏览器打开 https://familiar.yoliyoli.uk/download ，选择对应电脑的版本。如果下载页在聊天应用里打不开，先复制地址到浏览器。请等文件完整下载再打开。

   自动下载时，请按系统选下面一组命令，读取中文版的官方发布信息。先检查下载地址和校验值是否都存在。用同一次查询的结果下载和核对，避免下载过程中发布了新版本，拿错校验值。

   Mac 在终端读取安装包地址和预期的 SHA-256 校验值。

   M=${'$'}(curl -fsS 'https://familiar.yoliyoli.uk/v1/app/manifest?platform=macos&channel=zh')
   URL=https://familiar.yoliyoli.uk${'$'}(printf '%s' "${'$'}M" | python3 -c 'import json,sys; print(json.load(sys.stdin)["url"])')
   SHA=${'$'}(printf '%s' "${'$'}M" | python3 -c 'import json,sys; print(json.load(sys.stdin)["sha256"])')

   从上面的 URL 下载压缩包。用 shasum -a 256 计算下载文件的校验值，与 SHA 逐字核对。完全一致后再解压，把 Familiar 拖到「应用程序」。如果系统提示已有同名应用，先问我是否要更新。

   Windows 在 PowerShell 里读取安装信息。

   ${'$'}m = Invoke-RestMethod 'https://familiar.yoliyoli.uk/v1/app/manifest?platform=windows&channel=zh'

   让我选择保存位置，把安装包的完整文件名赋给 ${'$'}f，再执行下载和校验。

   Invoke-WebRequest -UseBasicParsing -OutFile ${'$'}f ('https://familiar.yoliyoli.uk' + ${'$'}m.url)
   if ((Get-FileHash ${'$'}f -Algorithm SHA256).Hash -eq ${'$'}m.sha256) { 'sha-ok' }

   只有出现 sha-ok 才可以运行安装向导。

   Start-Process -Wait ${'$'}f

   请我选择安装位置，点「安装」，完成后点「完成」。命令会等向导关闭才返回。若桌面上有提示在等待，请我查看并处理。如果你在后台会话里无法显示向导，请让我在自己的桌面上打开核对过的安装包。

   两个平台只要校验结果不一致就停止安装，告诉我发生在哪一步。遇到系统安全提示时，请让我核对来源并决定是否继续。

4. 打开 Familiar，按链接类型连接

   加入已有 Agent Computer

   请我在首屏点「连接我已有的 Agent Computer」，粘贴完整的加入链接，点「用这条链接」。如果只收到二维码，请在显示二维码的设备上复制同一条加入链接。若提示需要确认，请我先核对申请加入的电脑名称，再在已登录的设备上点「允许」。链接无效或已过期时，请从原来的 Agent Computer 拿一条新的。

   添加共享算力

   首次安装时，请我先复制算力链接，再打开 Familiar。识别到链接后点「安装并自动接上算力」。首次下载可能需要几分钟。进入 Familiar 后，核对分享信息并点「添加」。如果没有识别到链接，又需要这台电脑作为 Agent Computer，请我选「将这台电脑设为我的 Agent Computer」，等设置完成再添加模型。

   已经可以进入 Familiar 时，直接打开「设置 › 模型 › 添加模型来源 › 共享算力」，粘贴算力链接并确认。若链接已失效，请我联系分享人重新生成。添加成功后，在模型列表中确认这份共享算力是否可用。

5. 验证连接和回复

   请我在「设置 › 设备」核对当前 Agent Computer 和刚加入的电脑，在「设置 › 模型」查看正在使用的模型。打开聊天，发送「你好」，等到收到回复。若设备已经连上却没有回复，请核对模型连接测试的结果。若还停在加入页面，请先检查链接是否完整、是否已被使用，以及原来的设备上是否有待确认的请求。

6. 连接 Android 手机

   在手机浏览器打开 https://familiar.yoliyoli.uk/download 安装 Familiar。在已经登录的设备上打开「设置 › 设备 › 添加手机或电脑」，手机首屏点「扫码加入」并扫描二维码。如果不能使用相机，点「粘贴链接」并粘贴新的加入链接。每台设备需要单独的加入链接。请等手机出现在设备列表中，再从手机发一句「你好」确认收到回复。

最后给我一份小结，写清安装的版本、连接的 Agent Computer、添加的模型、哪些设备已收到聊天回复，以及还需要我完成的操作。"""),
        "join.en" to Entry(
"""Please install Familiar on this computer and connect it. The steps are below.""",
"""Please install Familiar on this computer and connect it with this: {x}
The steps are below.""",
"""The latest steps are at https://familiar.yoliyoli.uk/download/ai-join.en.md . Use that guide for installation details. These steps also work on their own.

Check which link I have before installing. A join link connects this computer to an existing Agent Computer. A shared compute link adds a model source to my Familiar.

Only install and configure Familiar. Keep my existing apps and data. Leave system security, network and proxy settings unchanged. Tell me what to expect and let me enter passwords, confirm prompts and choose the Agent Computer. Use my link only in Familiar. Let me copy it when needed so it stays out of files and command history.

1. Identify what I have

   - A familiar://join#… link or QR code connects to an Agent Computer that's already running. Follow "Join an existing Agent Computer" in step 4. A join link works once and is valid for 24 hours by default.
   - If I have a Familiar address, often containing /h/, confirm which Agent Computer I want. The first sign-in may need approval on another device. If the screen asks for a join link, get one from a signed-in device.
   - A code like FAMILIAR-XXXX-XXXX-XXXX-XXXX or a https://familiar.yoliyoli.uk/s#FAMILIAR-… link lets me use a model someone shared. Follow "Add shared compute" in step 4. I can use my current Agent Computer.
   - If I have only the download page, ask whether I already use Familiar on another device. If so, open Settings › Devices › Add phone or computer there. Otherwise ask me to get a link from the person inviting me. The download address won't connect me to an Agent Computer.

2. Check this computer

   Look for Familiar in Applications on Mac or in the Start menu or Installed apps on Windows. If it's installed, go to step 4. If it's already connected, let me confirm the Agent Computer before switching.

   Check the operating system, version and processor against the requirements on the download page. On Mac use uname -sm and sw_vers -productVersion. On Windows look under Settings › System › About. Choose the matching installer. If there isn't one, tell me why. With an existing Agent Computer I can still connect a phone in step 6.

3. Download and verify the installer

   For a manual download, open https://familiar.yoliyoli.uk/download?lang=en in a browser and select the matching desktop app.

   For an automated download, use the commands for this computer below. Check that the download address and SHA-256 checksum are both present. Use the same release information for the file and the checksum.

   On Mac, read the download address and checksum in Terminal.

   M=${'$'}(curl -fsS 'https://familiar.yoliyoli.uk/v1/app/manifest?platform=macos&channel=en')
   URL=https://familiar.yoliyoli.uk${'$'}(printf '%s' "${'$'}M" | python3 -c 'import json,sys; print(json.load(sys.stdin)["url"])')
   SHA=${'$'}(printf '%s' "${'$'}M" | python3 -c 'import json,sys; print(json.load(sys.stdin)["sha256"])')

   Download the zip from URL. Run shasum -a 256 on the downloaded file and compare the result with SHA. Only after an exact match, unzip it and move Familiar Global to Applications. Ask me before replacing an existing app.

   On Windows, read the release information in PowerShell.

   ${'$'}m = Invoke-RestMethod 'https://familiar.yoliyoli.uk/v1/app/manifest?platform=windows&channel=en'

   Let me choose a location. Set ${'$'}f to the full destination filename, then download and verify the installer.

   Invoke-WebRequest -UseBasicParsing -OutFile ${'$'}f ('https://familiar.yoliyoli.uk' + ${'$'}m.url)
   if ((Get-FileHash ${'$'}f -Algorithm SHA256).Hash -eq ${'$'}m.sha256) { 'sha-ok' }

   Only if you see sha-ok, open the installer.

   Start-Process -Wait ${'$'}f

   Let me choose where to install and select "Install" and "Finish". The command waits for the installer to close. If the window isn't visible from a remote session, let me open the verified file on my desktop.

   On either system, stop if the checksum doesn't match. Let me review any security prompt.

4. Open Familiar and connect

   Join an existing Agent Computer

   Ask me to select "Connect to my existing Agent Computer", paste the complete join link and select "Use this link". For a QR code, copy the corresponding link from the device showing it. If approval is required, let me check the computer's name and select "Allow" on a signed-in device. For an expired or used link, get a fresh one from the Agent Computer.

   Add shared compute

   For a new installation, ask me to copy the shared compute link before opening Familiar. Select "Install and connect the compute" if the link is recognized. Initial setup can take a few minutes. Once inside Familiar, let me review the offer and select "Add". If the link isn't detected and I want to run Familiar here, select "Make this computer my Agent Computer" and wait for setup to finish.

   If Familiar is already set up, go directly to Settings › Models › Add model source › Shared compute. Paste the link and confirm. If it has expired, ask the person sharing the model for a new link. Check that the model is available.

5. Verify the connection and reply

   Check the Agent Computer and this computer in Settings › Devices. Check the active model in Settings › Models. Ask me to send "hello" in chat and wait for a reply. If this computer is connected but there's no reply, check the model connection test. If I'm still on the join screen, check the link and look for a pending approval on the signed-in device.

6. Connect an Android phone

   On the phone, open https://familiar.yoliyoli.uk/download?lang=en in a browser and install Familiar. On a signed-in device, open Settings › Devices › Add phone or computer. Select "Scan to join" on the phone and scan the QR code. If the camera isn't available, choose "Paste link" and paste a fresh join link. Each device needs its own link. Once the phone appears in the device list, ask me to send "hello" from it and verify the reply.

Summarize the version installed, the Agent Computer, any model added, which devices received a reply and anything I still need to do."""),
    )
}
