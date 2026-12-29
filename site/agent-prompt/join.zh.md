请帮我在这台电脑上装好 Familiar 并连上。步骤在下面。
---
请帮我在这台电脑上装好 Familiar，并用我手里的这个连上：{x}
步骤在下面。
---
最新版步骤在 {url} ，需要查看安装细节时可以打开。下面的步骤也能单独使用。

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

   M=$(curl -fsS 'https://familiar.yoliyoli.uk/v1/app/manifest?platform=macos&channel=zh')
   URL=https://familiar.yoliyoli.uk$(printf '%s' "$M" | python3 -c 'import json,sys; print(json.load(sys.stdin)["url"])')
   SHA=$(printf '%s' "$M" | python3 -c 'import json,sys; print(json.load(sys.stdin)["sha256"])')

   从上面的 URL 下载压缩包。用 shasum -a 256 计算下载文件的校验值，与 SHA 逐字核对。完全一致后再解压，把 Familiar 拖到「应用程序」。如果系统提示已有同名应用，先问我是否要更新。

   Windows 在 PowerShell 里读取安装信息。

   $m = Invoke-RestMethod 'https://familiar.yoliyoli.uk/v1/app/manifest?platform=windows&channel=zh'

   让我选择保存位置，把安装包的完整文件名赋给 $f，再执行下载和校验。

   Invoke-WebRequest -UseBasicParsing -OutFile $f ('https://familiar.yoliyoli.uk' + $m.url)
   if ((Get-FileHash $f -Algorithm SHA256).Hash -eq $m.sha256) { 'sha-ok' }

   只有出现 sha-ok 才可以运行安装向导。

   Start-Process -Wait $f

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

最后给我一份小结，写清安装的版本、连接的 Agent Computer、添加的模型、哪些设备已收到聊天回复，以及还需要我完成的操作。
