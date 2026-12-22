请帮我在这台电脑上装好 Familiar 并连上。步骤在下面。
---
请帮我在这台电脑上装好 Familiar，并用我手里的这个连上：{x}
步骤在下面。
---
最新版步骤在 {url} ，打得开就以它为准；打不开（不能联网或连不上）就照下面这份精简版做，它能独立走完。

# 装好 Familiar 并连上（精简版）

规则：只安装和设置 Familiar，不顺手做别的；不改系统安全设置、网络、代理，不关 Gatekeeper、SmartScreen、杀毒软件；不卸载、不删除任何东西；不向我要密码或 API Key；我给的算力链接、加入链接只交给 Familiar（经剪贴板），不发到别处、不写进别的文件；打开 App 后的选择、系统安全提示、Familiar 里的「添加」「连接」都由我自己点，你说清楚屏幕上会出现什么、点哪个，等我说好了再继续，不要用脚本模拟点击；命令失败把错误原文给我看。
familiar.yoliyoli.uk 只是下载地址，不是谁的 Familiar：不要把它填进首屏的「粘贴加入链接」框里。要加入别人的 Familiar，用对方给的加入链接或 Familiar 地址。

1. 我手里是什么（没给就问我）：
   - 算力链接 FAMILIAR-XXXX-XXXX-XXXX-XXXX（或 https://familiar.yoliyoli.uk/s#FAMILIAR-… 链接）：朋友分给我的模型，走路线 A。
   - 加入链接 familiar://join#…（默认 24 小时内有效、只能用一次）或 Familiar 地址 https://…/h/…：走路线 B。
2. 能不能装：Mac 运行 uname -sm; sw_vers -productVersion ，要 arm64 且 14 以上；Windows（PowerShell）要 Windows 10 / 11、AMD64。Intel Mac、更老的系统、Linux 都装不了：告诉我，直接做第 5 步（手机）。
3. 下载安装（装过就跳过：Mac ls -d /Applications/Familiar*.app；Windows 运行 $familiar = (Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' -ErrorAction SilentlyContinue | Where-Object DisplayName -eq 'Familiar' | Select-Object -First 1).DisplayIcon -replace ',\d+$',''; $familiar ，输出 Familiar.exe 的路径就是装过，装在哪个盘都行）：
   Mac：
   M=$(curl -fsS 'https://familiar.yoliyoli.uk/v1/app/manifest?platform=macos&channel=zh')
   URL=https://familiar.yoliyoli.uk$(printf '%s' "$M" | python3 -c 'import json,sys; print(json.load(sys.stdin)["url"])')
   SHA=$(printf '%s' "$M" | python3 -c 'import json,sys; print(json.load(sys.stdin)["sha256"])')
   curl -fL -o ~/Downloads/Familiar.zip "$URL" && shasum -a 256 ~/Downloads/Familiar.zip | grep -q "$SHA" && echo sha-ok
   ditto -x -k ~/Downloads/Familiar.zip /Applications/ && ls -d /Applications/Familiar*.app
   Windows（PowerShell）：
   $m = Invoke-RestMethod 'https://familiar.yoliyoli.uk/v1/app/manifest?platform=windows&channel=zh'
   $f = "$env:USERPROFILE\Downloads\Familiar-Setup.exe"
   Invoke-WebRequest -UseBasicParsing -OutFile $f ('https://familiar.yoliyoli.uk' + $m.url)
   if ((Get-FileHash $f -Algorithm SHA256).Hash -eq $m.sha256) { 'sha-ok' }
   Start-Process -Wait $f
   $familiar = (Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' -ErrorAction SilentlyContinue | Where-Object DisplayName -eq 'Familiar' | Select-Object -First 1).DisplayIcon -replace ',\d+$',''; $familiar
   没出现 sha-ok：重新下载，还不对就停下告诉我。Windows 提示「Windows 已保护你的电脑」：请我点「更多信息」›「仍要运行」。安装程序是向导：请我选安装位置（默认就行，想装到别的盘点「浏览」）→「安装」→「完成」，不要替我选；Start-Process 等我点完才返回，很久没返回就请我看一眼桌面；你在 ssh 或后台会话里运行的话，结束它（Stop-Process -Name Familiar-Setup），请我自己双击 Downloads\Familiar-Setup.exe。提示「上一个 Familiar 安装程序还没有退出」：请我过一两分钟再装，一直这样就请我重启电脑后再装。下载不了：请我在浏览器打开 https://familiar.yoliyoli.uk/download 手动下载。
4. 打开 Familiar 并连上。先把算力链接或加入链接放进剪贴板再打开 Familiar：
   Mac：printf '%s' '<算力链接或加入链接>' | pbcopy; open -a Familiar
   Windows：Set-Clipboard '<算力链接或加入链接>'; Start-Process $familiar
   - 路线 A（算力链接）：请我在 Familiar 首屏点「安装并自动接上算力」（没有算力链接时按钮是「将这台电脑设为我的 Agent Computer」；找不到这个按钮说明 Familiar 太旧，重新做第 3 步；点了显示「这一步没成」就把原因和 %USERPROFILE%\.pam-solo\pam-core.log 最后几十行给我看，可以点「再试一次」，还不行请分享的人给一条加入链接、改走路线 B），第一次要下载几分钟。进到 Familiar 后它会问要不要添加这个算力链接，请我点「添加」；没问就请我打开 设置 › 模型 › 添加模型来源 › 共享算力 粘贴。成功：那里有这条共享算力、标着「正在用」，聊天发「你好」有回复。
   - 路线 B（链接或 Familiar 地址）：请我点「连接我已有的 Agent Computer」→ 在粘贴框里粘贴加入链接 →「用这条链接」。「链接无效或已过期」：请我问对方要一条新的。出现「在你的其他设备上确认」：请我让那台服务器上已登录的设备点「允许」。成功：进到 Familiar，发「你好」有回复。
   - Mac 提示「无法验证开发者」：macOS 15 请我到 系统设置 › 隐私与安全性 点「仍要打开」；macOS 14 在 Familiar 上右键 › 打开。
5. 手机：Android 用手机浏览器打开 https://familiar.yoliyoli.uk/download 装 Familiar（在微信里先点右上角 ··· › 在浏览器打开）；iPhone 还没有 Familiar。
   - 路线 A：请我在电脑的 Familiar 里打开 设置 › 设备 › 添加手机，手机上 Familiar 首屏点「扫码加入」扫那个二维码。
   - 路线 B：一条加入链接只能给一台设备用，请我再问对方要一条，手机上 Familiar 首屏点「扫码加入」，再选「粘贴加入链接」把那行链接贴进来。

最后给我一份小结：装好的版本和位置、走的哪条路线、连上的是什么、哪些是我确认过能聊天的、还有什么要我自己做。
