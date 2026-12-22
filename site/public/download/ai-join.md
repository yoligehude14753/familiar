<!-- 与 site/agent-prompt/*.md 的一致性由 python3 site/agent-prompt/gen.py --check-docs 保证：精简版步骤里的命令和地址在本文里逐字出现；改命令请两边一起改。 -->

# 用电脑上的 AI 助手装好 Familiar 并连上（用朋友分享的算力或别人给的加入链接）

简体中文 | [English](https://familiar.yoliyoli.uk/download/ai-join.en.md)

这份文档是写给**电脑上能执行命令的 AI 助手**（Claude Code、Codex、Cursor 这一类）看的：助手照着下面的步骤，在用户这台 Mac 或 Windows 电脑上装好 Familiar，用用户手里的算力链接或加入链接连上，再告诉用户手机怎么装、怎么扫码。人也可以照着做。

如果你是用户：把下面这句话发给电脑上的 AI 助手，把算力链接或加入链接换成你手里的（Familiar 的算力链接页、下载页有「复制给 AI 助手」按钮，复制出来的话已经带好了）：

```
请按 https://familiar.yoliyoli.uk/download/ai-join.md 的步骤，帮我在这台电脑上装好 Familiar，并用我手里的这个连上：FAMILIAR-XXXX-XXXX-XXXX-XXXX
```

自己有服务器或显卡机、要把 Familiar 装到上面：用[另一份文档](https://familiar.yoliyoli.uk/download/ai-server.md)。

如果你是 AI 助手：先读完「规则」，再从第 1 步开始。

## 规则

1. **只安装和设置 Familiar。** 只做本文写到的事，不顺手做别的。
2. **不碰无关的设置。** 不改系统安全设置、网络、代理、别的程序；不关闭 Gatekeeper、SmartScreen 或杀毒软件。
3. **不卸载、不删除任何东西。** 包括旧版 Familiar 和它的数据。需要时说明原因，让用户自己决定、自己动手。
4. **不替用户填 API Key、密码。** 不向用户索要。用户贴给你的算力链接、加入链接，只交给 Familiar（经剪贴板或 `familiar://` 链接，由用户在 Familiar 里点确认），不发到别处、不写进别的文件。
5. **需要用户亲手点的地方，停下来说清楚。** 打开 App 后的选择、系统的安全提示、Familiar 里的「添加」「连接」都由用户点。说清楚屏幕上会出现什么、点哪个，等用户说好了再继续。不要用脚本模拟点击。
6. **每一步先用用户的语言简短说明要做什么、为什么。** 命令失败时，把错误原文给用户看，再说可能的原因。
7. Mac 的命令按 zsh / bash 写；Windows 的命令按 PowerShell 写。
8. **下载站不是谁的 Familiar。** `familiar.yoliyoli.uk` 只是下载地址，不是谁的 Familiar：不要把它填进「我已经有 Familiar 的地址」。要加入别人的 Familiar，用对方给的加入链接（`familiar://join#…`）或 Familiar 地址。

## 第 1 步：用户手里是什么

看用户那段话里带的东西（没带就问）：

- **算力链接**：形如 `FAMILIAR-XXXX-XXXX-XXXX-XXXX`（也可能是 `https://familiar.yoliyoli.uk/s#FAMILIAR-…` 这样的链接）。朋友把自己的模型分给用户用。用户还要有一台跑 Familiar 的机器——这里用这台电脑上自带的 Familiar。走 **路线 A**。
- **加入链接**：`familiar://join#…` 开头的一长串。是一台已经装好的 Familiar 服务器（用户自己的、朋友的或云上的）给的，**默认 24 小时内有效、只能用一次**。走 **路线 B**。
- **Familiar 地址**：`https://…` 开头、常带 `/h/`。也走路线 B，只是第一次登录要那台服务器上已登录的设备点一次「允许」。
- **都没有**：请用户先问分享的人要一个算力链接或加入链接；或者他自己有服务器，改用[另一份文档](https://familiar.yoliyoli.uk/download/ai-server.md)。

## 第 2 步：看这台电脑能不能装

Mac：

```
uname -sm; sw_vers -productVersion
```

成功：`Darwin arm64`，版本 14 或更高。`x86_64`（Intel Mac）或版本低于 14：装不了，告诉用户，跳到第 6 步（手机）。

Windows（PowerShell）：

```
[Environment]::OSVersion.Version; $env:PROCESSOR_ARCHITECTURE
```

成功：主版本 10（Windows 10 / 11 都是 10），架构 `AMD64`。其他：装不了，跳到第 6 步。

Linux：没有 Familiar 桌面版。告诉用户，跳到第 6 步。

## 第 3 步：下载并安装

先看装过没有：Mac `ls -d /Applications/Familiar*.app`；Windows（PowerShell，Familiar 可能装在任何盘，按卸载项找）`$familiar = (Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' -ErrorAction SilentlyContinue | Where-Object DisplayName -eq 'Familiar' | Select-Object -First 1).DisplayIcon -replace ',\d+$',''; $familiar`，输出一个 `…\Familiar.exe` 的路径就是装过。装过就跳到第 4 步（会自动更新到新版）。

下载地址从发布清单里取（中文界面用 `channel=zh`，英文用 `channel=en`）。

Mac：

```
M=$(curl -fsS 'https://familiar.yoliyoli.uk/v1/app/manifest?platform=macos&channel=zh')
echo "$M"
URL=https://familiar.yoliyoli.uk$(printf '%s' "$M" | python3 -c 'import json,sys; print(json.load(sys.stdin)["url"])')
SHA=$(printf '%s' "$M" | python3 -c 'import json,sys; print(json.load(sys.stdin)["sha256"])')
curl -fL -o ~/Downloads/Familiar.zip "$URL" && shasum -a 256 ~/Downloads/Familiar.zip | grep -q "$SHA" && echo sha-ok
ditto -x -k ~/Downloads/Familiar.zip /Applications/ && ls -d /Applications/Familiar*.app
```

成功：输出 `sha-ok` 和 `/Applications/Familiar.app`（英文版是 `Familiar Global.app`）。`sha-ok` 没出现：下载不完整，重新下载；还不对就停，告诉用户。

Windows（PowerShell）：

```
$m = Invoke-RestMethod 'https://familiar.yoliyoli.uk/v1/app/manifest?platform=windows&channel=zh'
$m
$f = "$env:USERPROFILE\Downloads\Familiar-Setup.exe"
Invoke-WebRequest -UseBasicParsing -OutFile $f ('https://familiar.yoliyoli.uk' + $m.url)
if ((Get-FileHash $f -Algorithm SHA256).Hash -eq $m.sha256) { 'sha-ok' }
Start-Process -Wait $f
$familiar = (Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' -ErrorAction SilentlyContinue | Where-Object DisplayName -eq 'Familiar' | Select-Object -First 1).DisplayIcon -replace ',\d+$',''; $familiar
```

安装程序是一个向导，要用户在桌面上点：选安装位置（默认在 C 盘用户目录下，想装到 D 盘等别的盘就点「浏览」换）→「安装」→「完成」（勾着「运行 Familiar」会打开一次）。不要替用户选位置。

成功：`sha-ok`，最后一行是 Familiar.exe 的路径（用户选的那个位置）。安装时如果出现「Windows 已保护你的电脑」：请用户点「更多信息」›「仍要运行」。不要替用户关掉 SmartScreen。

`Start-Process -Wait` 会一直等到用户点完「完成」。很久没返回：请用户看一眼桌面（向导、SmartScreen 或「Familiar 正在运行，请关闭」在等他点）；如果你是经 ssh、远程或后台会话运行的，安装界面不会出现在用户桌面上，结束掉它（`Stop-Process -Name Familiar-Setup`），请用户自己双击 `Downloads\Familiar-Setup.exe`。弹出「上一个 Familiar 安装程序还没有退出」：请用户过一两分钟再双击安装包，一直这样就请用户重启电脑后再装（不要替用户重启）。

下载很慢或连不上：请用户在浏览器里打开 https://familiar.yoliyoli.uk/download 手动下载，告诉你文件存在哪，再接着装。

## 第 4 步：打开 Familiar 并连上

### 路线 A：算力链接

1. 先把算力链接放进剪贴板，Familiar 打开时会自己认出来：
   - Mac：`printf '%s' 'FAMILIAR-XXXX-XXXX-XXXX-XXXX' | pbcopy; open -a Familiar`（英文版 `open -a "Familiar Global"`）
   - Windows：`Set-Clipboard 'FAMILIAR-XXXX-XXXX-XXXX-XXXX'; Start-Process $familiar`（`$familiar` 是第 3 步按卸载项找到的 Familiar.exe；换了 PowerShell 窗口就再取一次）
2. 第一次打开会出现「欢迎使用 Familiar」。请用户选 **「我没有服务器」**，再点 **「在这台 Mac 上运行」**（Windows 上是「在这台电脑上运行」）。第一次要下载运行环境，要几分钟，装好会自动进到 Familiar。
   - Windows 上那一页没有「在这台电脑上运行」：这台电脑上的 Familiar 太旧，按第 3 步重新下载安装一次（会装回原来的位置），再打开。
   - 点了以后页面显示「……这一步没成：……」：把那一行原因原样告诉用户，再把日志最后几十行给用户看（`Get-Content "$env:USERPROFILE\.pam-solo\pam-core.log" -Tail 40`）。可以请用户点「再试一次」；还不行，请分享的人（或自己的服务器）给一条加入链接走路线 B，或者等 Familiar 更新（装好的 Familiar 会自己更新）。
3. 进到 Familiar 后，它会问「要添加这个算力链接吗」之类的话，请用户点「添加」。没问的话：请用户打开 设置 › 模型 › 添加模型来源 › 共享算力，把算力链接粘进去。Mac 上也可以运行 `open 'familiar://share?code=FAMILIAR-XXXX-XXXX-XXXX-XXXX'` 让 Familiar 弹出添加确认。
4. 成功：设置 › 模型 里有这条共享算力，标着「正在用」；回到聊天发一句「你好」有回复。分享的人不在线时会暂停，他上线后恢复。

### 路线 B：加入链接或 Familiar 地址

1. 把链接放进剪贴板并打开 Familiar（同路线 A 第 1 步，把算力链接换成加入链接）。
2. 第一次打开会出现「欢迎使用 Familiar」。请用户选 **「我已经有 Familiar 的地址」**，点「粘贴」或在框里粘贴，再点「连接」。
   - Mac 提示认不出 `familiar://join` 链接：这台 Mac 上的 Familiar 是旧版。请用户问给链接的人要一个 Familiar 地址，或等更新。
   - 「链接无效或已过期」：加入链接默认 24 小时内有效、只能用一次。请用户问对方要一条新的。
   - 填的是 Familiar 地址、出现「在你的其他设备上确认」：请用户让那台服务器上已登录的设备点「允许」。
3. 成功：进到 Familiar 主界面，发一句「你好」有回复。没有回复、提示没有模型：那台服务器还没接模型，告诉用户去问服务器的主人；或者用户自己有算力链接，按路线 A 第 3 步加上。

已经用 Familiar 连着别的服务器、想换：请用户自己决定，在 设置 › 用我自己的机器 里点「不再使用这台机器」后重新打开 Familiar。不要替用户点。

## 第 5 步：检查

- Mac：`pgrep -lf 'Familiar' | head -3`；Windows：`Get-Process Familiar -ErrorAction SilentlyContinue`。在跑就好。
- 请用户在 Familiar 里发一句「你好」，告诉你有没有回复。你看不到 Familiar 里的内容，以用户说的为准。

## 第 6 步：手机

- **Android**：用手机浏览器打开 https://familiar.yoliyoli.uk/download ，下载 Android 版并安装（系统问「允许安装未知应用」时选允许）。在微信里打开的话先点右上角 ··· › 在浏览器打开。
- **iPhone**：还没有 Familiar。

手机怎么连：

- 路线 A（Familiar 就跑在这台电脑上）：请用户在电脑的 Familiar 里打开 设置 › 设备 › 添加手机，屏幕上会出一个二维码。手机上打开 Familiar →「我没有服务器」→「扫码加入」，拍那个二维码。手机和电脑不在同一个网络时，设备页会提示先开启通道，请用户按页面提示开启。
- 路线 B（连的是服务器）：一条加入链接只能给一台设备用。请用户问给链接的人再要一条（服务器上运行 `pam pair` 就会生成），手机上打开 Familiar →「接上我的服务器」→「已经在服务器上装好了？扫终端里的二维码」，扫码或粘贴链接。

## 最后：给用户一份小结

- 装好的 Familiar 版本（Mac：`defaults read /Applications/Familiar.app/Contents/Info CFBundleShortVersionString`；英文版把路径换成 `/Applications/Familiar Global.app/Contents/Info`），装在哪。
- 走的哪条路线、连上的是什么（这台电脑上的 Familiar + 共享算力 / 哪台服务器），哪些是用户确认过能聊天的，哪些还没验证。
- 用户还要做的：没点完的确认、手机怎么装怎么连、算力链接或加入链接过期后找谁要新的。

## 常见问题

| 现象 | 怎么办 |
|---|---|
| Mac 打开时提示「无法验证开发者」 | macOS 15：请用户去 系统设置 › 隐私与安全性，在底部点「仍要打开」；macOS 14：在 Familiar 上右键 › 打开。不要替用户改安全设置。 |
| 打开 Familiar 直接停在「在你的其他设备上确认」，没有「欢迎使用 Familiar」 | 这个安装包带了默认地址。请用户在那一页找「换个地址」之类的出口；没有的话把屏幕上的原话告诉你，你转述给用户并停下。 |
| 「在这台 Mac 上运行」装到一半失败 | 把 Familiar 显示的原因给用户；网络问题点「重试」。 |
| 算力链接加上了但不回复 | 分享的人不在线，或者额度用完了。请用户问对方。 |
| 手机扫码后连不上电脑 | 两边不在同一个网络：请用户在电脑的 设置 › 设备 里按提示开启通道。 |
