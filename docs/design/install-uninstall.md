# Familiar 安装与删除路径现状（调查）

> 性质：**只读调查**。没有改产品代码、没有 push、没有在任何真机 / 办公网测试机 / 备用服务器 上做写操作；线上只做了只读探测。
> 基线：集成分支 `发布分支` @ `8eca2ec1b`（比线上 0.3.9.73 / `135ad8561` 多 15 个提交，其中碰到安装 / 删除 / 升级路径的只有 `` 的国内下载口探测与 authorized_keys 合并，客户端与 Core 的安装删除代码和 0.3.9.73 相同）。
> 调查日期：2026-11-15。
> 更新：2026-11-17 `claude/uninstall-entries` 按 U-11 / U-12 / U-13 加了 Mac 移除入口、核对 Windows 勾选已就位、写了签名密钥备份文档、Android 退出登录时关开关，见 §3.4；§1–§3.3 与 §4 仍是调查时的现状，被改动的行已就地标注。
> 证据标签：**[码]** 读代码（文件:行，行号以该基线为准）；**[报告]** 引用 `pam-wt-next-merge/.xj-cursor/` 里已有的测试 / 运维报告；**[线上]** 本次对线上的只读探测；**[推断]** 没有运行验证，只是读代码推出来的，复验清单里给了怎么验。

## 0. 先说结论

**一句话现状**：安装做得比较完整（五种形态、每种都有续装 / 重试 / 自检），**删除基本没有做成一条路径**：只有「服务器 / 自有机器」有一个带确认的 `machine.uninstall`（Web 和 Android 的「设置 › 用我自己的机器」里），其余形态（Mac 本机核、Windows 本机核、Android、iPhone、Web）要么靠系统自带的卸载（只删 App 本体，数据、后台服务、令牌、中继登记都留着），要么什么入口都没有；整个产品没有「删除我和我的数据」，也没有「退出登录并让这台设备的令牌作废」。

**要先纠正的几个前提**（任务书里的说法与代码不符，下文都按实际写）：

| 说法 | 实际 | 证据 |
|---|---|---|
| 有 `pam uninstall` / `install_core.sh --uninstall` | **都没有**。`pam` 子命令里没有 uninstall；安装脚本没有 `--remove/--uninstall`；唯一的卸载是 RPC `machine.uninstall` | [码] `core/src/pam/cli.py:733-890`（子命令表）；`core/scripts/install_core.sh` 全文无 uninstall；`core/src/pam/datalife/uninstall.py:172-186` |
| Mac 本机核 label 是 `dev.yoli.pam.local-core` | 出厂的是 **`uk.yoliyoli.pam-solo`**；`local-core` 不在发布包里 | [码] `macos/scripts/install_core.py:19`、`macos/Sources/PamMac/LocalCore.swift:56,64` |
| Windows 有计划任务 | **没有计划任务**，是 HKCU Run 键里的两个开机项（壳、keeper） | [码] `windows/src/main.ts:249,292`；`windows/build/installer.nsh:68-91` |
| 中继 `/unclaim` 能解除认领 | 代码里有，**线上中继没部署**（线上版本 11-08 `63e68e5a`，`/unclaim` 在 11-12 的 `90898c105` 才加）；而且 `/unclaim` 只删一条认领记录，**令牌不会失效** | [码] `relay/worker.js:50,123-133,171-176`；[线上] `POST https://relay.yoliyoli.uk/unclaim` → 404（2026-11-15 20:49）；[报告] `清理中继测试遗留-20261115-203619-运维.md` 第 19-30 行 |
| 模拟器报告里 Android 首屏子页闪退 | 已在 HEAD 修（`0ba8ab3c6`），不再是遗留问题 | [码] `git log` |

---

## 1. 安装路径全集

### 1.1 总表

| 形态 | 用户怎么装 | 装出来的「Core」在哪 | 入口代码 | 一句话现状 |
|---|---|---|---|---|
| **服务器 / 自有 Linux** | ① 页面给命令 `curl -fsSL https://familiar.yoliyoli.uk/install \| bash -s -- --join J-xxxx`；② 复制「给 AI 助手的提示词」让别人的 AI 代装；③ Mac 原生壳里「帮我装到服务器」（SSH 代装） | 服务器，`~/pam-own`（代码）+ `~/.pam-own`（数据）+ systemd 用户单元 `pam-core-own.service` | `core/scripts/install_core.sh`；`web/src/lib/agentPromptText.ts`；`macos/Sources/PamMac/OwnMachineInstaller.swift`、`SSHConnection.swift` | 最完整：分步检查点、可续装、后台跑 + 轮询、失败回滚。**没有卸载脚本** |
| **Mac 本机核（solo）** | 下载 zip → 拖进「应用程序」→ 首次打开选「装在这台 Mac 上」 | 本机，`~/.pam-solo`（数据），LaunchAgent `uk.yoliyoli.pam-solo`，端口 18820，节点 `mac-solo` | `macos/Sources/PamMac/LocalCore.swift`（`SoloCore`）、`macos/scripts/install_core.py`、`Core/run-core` | 壳装完后 launchd 一直在跑 Core。**关 App、拖进废纸篓都不停服务** |
| **Mac 壳（连别人的 Core）** | 同上，选「连已有的 Familiar」 | 无本机 Core | `macos/Sources/PamMac/FirstOpen.swift`、`FirstOpenView.swift` | 令牌进钥匙串，偏好进 UserDefaults |
| **Windows 本机核（solo）** | 下载 NSIS `Familiar-Setup.exe` → 安装 → 首次打开选「装在这台电脑上」 | 本机，`%USERPROFILE%\.pam-solo`，端口 18820，节点 `win-solo`；壳在 `%LOCALAPPDATA%\Programs\familiar-windows\` | `windows/build/installer.nsh`、`windows/src/local-core.ts`、`core-keeper.ts`、`main.ts` | 未代码签名（SmartScreen 要手动放行）；keeper 登录后自己起 Core |
| **Windows 壳（连别人的 Core）** | 同上 | 无本机 Core | `windows/src/main.ts`、`session-store.ts` | 会话 DPAPI 加密存 `%APPDATA%\Familiar` |
| **Android** | 下载 APK（国内 `cn` / 海外 `global` 两个渠道）→「安装未知应用」授权 → 装 → 一页式权限引导 | 无本机 Core，连 Core | `android/app/src/main/AndroidManifest.xml`；`ui/PermGuideHost.kt`；`hands/shell/*`；`accessibility/A11yGrant.kt` | 两个渠道的发布包是 release 构建（不可调试），但用 **`~/.android/debug.keystore`（构建机上的一份文件，口令是默认的 `android`）签名**；要 46 项权限，其中一部分靠无线调试配对后 `pm grant` 自己授 |
| **iPhone** | TestFlight | 无 | `docs/design/ios-release.md` | **现在打不出新包**：Apple 开发者后台缺 App Group / HealthKit capability，签名失败，最后一个可用包 0.3.9.65 [报告] `iOS打包失败-*.md`。代码改不了 |
| **Web** | 打开网址，不用装 | 无 | `web/src/components/FirstOpen.tsx` | 会话在 `localStorage`，清浏览器数据即「本机登出」 |

### 1.2 服务器安装（`install_core.sh`）逐步

[码] `core/scripts/install_core.sh`（809 行）。

| 步 | 做了什么 | 位置 |
|---|---|---|
| 参数 | 默认：代码 `~/pam-own`，数据 `~/.pam-own`，单元 `pam-core-own.service`，端口 auto（18820 起第一个空闲），中继 `https://<OFFICIAL_RELAY>`，分享中继 `https://<OFFICIAL_SHARE>`，下载口有两个（`<OFFICIAL_SITE>`、`…sslip.io:8443`）依次试 | 16-35 |
| 保留节点名 | `主服务器 备用服务器 mac-local local` 不能占用 | 34 |
| 状态机 | 检查点文件 `$PAM_HOME_DIR/install.state`（`done:<step>`、`repo:`）；`already` 跳过已完成步；`--fresh` 清状态重来；`--update` 只换代码；成功后删状态文件 | 161、170-172、~751 |
| 后台模式 | `--background` 把安装交给服务器后台跑，`--poll <n>` 取第 n 行之后的输出；SSH 断了安装照跑 | `OwnMachineInstaller.swift:1-12` 说明 |
| 取包 | 先从下载口取 core-src.zip 并校验 sha256，失败回滚到上一份 | ~396-432、~483-488 |
| 注册 | 向中继 `POST /join` 拿 J 码；Core 起来后自注册，令牌写 `secrets/relay.token`（0600）；已有令牌就带 `prev_token` 重登记 | 518、~590-650 |
| 服务 | 写 `~/.config/systemd/user/pam-core-own.service`；`loginctl enable-linger`（要 sudo） | ~697-731 |
| 记录 | `install.json`（装时的参数）、`install-run/`（后台运行目录） | ~752-761 |
| 浏览器依赖 | 可选，装 Chromium 依赖（可能要 sudo） | ~763-795 |
| 收尾 | 输出 `pam pair` 配对信息 | ~800-809 |

SSH 代装（Mac 原生）：上传脚本到 **`/tmp/pam_install.sh`**（`OwnMachineInstaller.swift:142`，装完不删）；密码和 claim 只走 stdin，不进命令行；主机指纹用 `StrictHostKeyChecking=accept-new`，指纹文件在 `~/Library/Application Support/Familiar/ssh_known_hosts`（`SSHConnection.swift:6,69`）；服务器密码若选择保存，进钥匙串（`CredentialVault.swift:1-5`），元数据进 UserDefaults `pam.vault.credentials`。冒烟：`macos/scripts/smoke_own_machine_ssh.sh`。 SSH 失败分类只在 `SSHClient.classify` 一处，产出 `SSHError` 枚举（auth_failed / need_password / host_fingerprint_mismatch / host_unreachable 等），界面只认枚举；它读的是 OpenSSH 客户端自己的诊断输出（ssh 没有结构化错误码，退出码 255 只表示连接层失败），不是端上猜自然语言；不做 ssh-keyscan 预检。

### 1.3 Mac 本机核

[码] 数据 `~/.pam-solo`，端口 18820。plist：`RunAtLoad=true`、`KeepAlive={SuccessfulExit:false}`、`ThrottleInterval=60`、`ExitTimeOut=20`、`EnvironmentVariables` 里带 `PAM_UNDER_LAUNCHD=1`、日志 `~/.pam-solo/pam-core.log`（`install_core.py` 的 `service_plist`）；`ProgramArguments[0]` 指向 **`.app` 里的 `Contents/Resources/Core/run-core`**，写 plist 之前先由 `runtime_ready()` 校验它和 `WorkingDirectory` 真实存在，写盘口 `write_plist_atomic()` 再拦一次（指向不存在路径的 plist 一律写不出去）。

为什么不写 `KeepAlive=true`（FIX-MAC-AGENT，用户实机 2026-12-16）：`.app` 换了位置之后 plist 还指着旧路径，launchd 在 **spawn 阶段** 就 chdir 失败（`Service could not initialize: Unable to set current working directory … error 0x2`）→ 退出 78（`EX_CONFIG`）→ `KeepAlive` 每 10 s（`ThrottleInterval` 默认值）再来一次，实测累计 `runs=2276`，看起来像「Familiar 反复请求钥匙串」，其实是一个起不来的任务被反复重起。chdir 失败发生在 exec 之前，`run-core` / `renew-core` 里的判断一行都跑不到，所以三件事一起做：① 写 plist 前校验路径；② 壳启动时自愈（`LaunchAgent.swift`：自家 label + `PAMManagedBy` 是我们那份才动，bootout 后能重写就按当前 App 的 Core 路径重写，Core 没就绪就把坏 plist 挪成 `.dead-<时间戳>`）；③ 语义上留一条真停的路——`KeepAlive={SuccessfulExit:false}` + `run-core` 遇明显配置错误（Core 目录 / uv / `uv.lock` / 旧 `~/.pam`）在 launchd 身份下 `exit 0`（安装器与人跑的仍非零，`install()` 的 `check=True` 才看得见），`ThrottleInterval=60` 把最坏节拍从 6 次/分压到 1 次/分。

- `run-core` 里起 `caffeinate -i -w <core pid>`：这台 Mac 有本机核就不让系统空闲睡眠（屏幕照常灭），`keep-awake-off` 文件可关（`macos/scripts/run_core.sh:88-106`，`KeepAwake.swift`）。
- 登录项：壳的登录项与菜单栏图标见 `FirstRun.swift`、`MenuBar.swift`（未逐行核对注册方式）。
- 分发：Developer ID 签名，**未公证、未开 hardened runtime**；`download.html` 教用户右键打开 / 系统设置里点「仍要打开」（`site/public/download.html:34-36`）；没有证书时 `build_app.sh` 退回 ad-hoc（`build_app.sh:178-185`），ad-hoc 每版的 designated requirement 都变，TCC 授权作废（[报告] `本机Mac冒烟-*.md`）。

### 1.4 Windows 本机核

[码] `windows/build/installer.nsh`、`windows/package.json`（NSIS，per-user，不要管理员）。

- 路径：`%LOCALAPPDATA%\Programs\familiar-windows\Familiar.exe`；用户数据 `%APPDATA%\Familiar`（会话 `session-store.ts` DPAPI、`ingest/`、`updates/`、日志）；Core 数据 `%USERPROFILE%\.pam-solo`（`local-core.ts:34-36`）；端口 18820。
- 开机项：HKCU `...\Run` 两个值：壳（`--hidden`，`main.ts:249`）和 keeper（`--core-keeper`，`main.ts:292`）。keeper 在命名管道 `\\.\pipe\familiar-core-keeper-<user>` 上单例（`core-keeper.ts:21`），负责登录后起 Core、意外退出后重起。
- 协议：`HKCU\Software\Classes\familiar` 注册 `familiar://`（`main.ts:222`，`deep-link.ts`）。
- 装前清场：安装 / 重装 / 更新前先停旧 Core（`local-core.ts` `stopLeftoversScript` 214-222，`quiesce` ~493，`installAndWait` ~520-560）；失败按真实原因分类（`aaff3f483`），装到一半被打断可续装（`15e8f5cb4`）。
- 签名：安装包**未代码签名**（`download.html:61-63` 教用户在 SmartScreen 点「更多信息 → 仍要运行」）；更新时校验 Authenticode（`update.ts`）。

### 1.5 Android

[码] 权限清单 `AndroidManifest.xml`：**46 项** `uses-permission`，包含短信读 / 收 / 发、通话记录、拨号、联系人读写、日历读写、位置（含后台）、麦克风、媒体读取、使用情况访问、健康读取 11 项、`REQUEST_INSTALL_PACKAGES`、`WRITE_SECURE_SETTINGS`、精确闹钟、开机自启、前台服务（specialUse）。`allowBackup=false`（`AndroidManifest.xml:85`，应用数据不进系统云备份）。

安装后第一次打开的链路：

1. 一页式权限引导（`ui/PermGuideHost.kt`，文案 `res/values/strings_perm_guide.xml`）：通知使用权、使用情况访问、忽略电池优化、无障碍、「受限制的设置」解锁步骤、**无线调试配对**（开发者选项 → 无线调试 → 配对码填在 Familiar 的通知里，`strings_perm_guide.xml:87-94`）。
2. 配对成功后 Familiar 拿到 shell，**自己用 `pm grant` / `appops` / `settings put` 把清单里的权限一次开齐**，包含小米 / HyperOS 私有 appop（`hands/shell/ShellGrants.kt:1-11`）；无障碍和 `WRITE_SECURE_SETTINGS` 在 `ShellChannel.grantSelf`；无障碍服务由 `A11yGrant.kt` 自己打开（持有 `WRITE_SECURE_SETTINGS` 时）。
3. 后台手机助手（helper 进程）靠无线调试连回；Familiar 自己把 `adb_wifi_enabled` 置 1（`hands/shell/DeveloperSettings.kt:17,54`），打不开会发通知「无线调试没能自动打开」（`strings_perm_guide.xml:66-67`）。
4. 开机 / 覆盖安装：`BootReceiver` 起 `KeepAliveWorker`、前台服务 `CoreService`、恢复地理围栏与本地提醒、重连 helper（`service/Receivers.kt:15-40`）。
5. 通知渠道在 `service/Notifier.kt:215-242` 建立（连接常驻 `IMPORTANCE_MIN`、更新、若干业务渠道；旧渠道迁移时删）。
6. 更新：`ota/Updater.kt` + `ApkDownload.kt` + `InstallReceiver.kt`（见 §2）。

### 1.6 iPhone

[码 / 报告] 走 TestFlight；隐私页对 iPhone 的数据说明在 `site/public/privacy.html` 第五、六节。前提：Apple 开发者后台给 bundle id 开 App Groups、HealthKit。**当前这两项缺，打包签名失败**，没有新 TestFlight 包。Keychain 里的令牌卸载后仍在，重装后自动带回（[报告] `iOS打包失败-*.md`、`privacy.html`）。

### 1.7 Web

无安装。会话（令牌、Core 公钥、自选入口、名册）在 `localStorage`（`web/src/lib/` 的 client 与 `bridge.ts`）。首次打开分流在 `web/src/components/FirstOpen.tsx`：choose / enter-url / share / own-machine 四条（视图联合类型在 :483；`OwnMachineSetup` :81；`RunHere` 300-353；`NoServer` 355-408；`BARE_INSTALL` :38）。

### 1.8 首次打开分流写什么状态

| 选择 | 写下的状态 | 失败 / 重试 |
|---|---|---|
| 「用我自己的机器」（取接入码出命令） | 中继 `join:<code>`（30 分钟 TTL，每小时清理）；本机内存里 claim；成功后 `custom_entry`（Mac UserDefaults / Web localStorage / Android 偏好） | 码过期重取；同一台沿用码与 claim（`OwnMachineInstaller.swift:10`） |
| 「装在这台电脑 / Mac 上」（solo） | 本机核数据目录、登录项 / launchd、节点行；令牌进钥匙串 / DPAPI | Mac：`renew-core` 状态 `dev/absent/current/older/down/updated/failed`（`older` = 本包比正在跑的 Core 更旧，不动它）；Windows：`installAndWait` 重试，`install-failures.log` |
| 「连已有的」（URL / 口令） | 名册、`core_url`、`core_pub`；设备行在 Core 的 `devices` 表 | 登录页回退 |
| 分享口令 | 本机接收方身份密钥 `keys/share_ed25519.key` | — |

### 1.9 装完以后，系统里多出来的东西（清单）

| 形态 | 文件 / 目录 | 常驻服务 / 开机项 | 系统登记 | 网络登记 | 端口 |
|---|---|---|---|---|---|
| **服务器** | `~/pam-own`（代码）、`~/.pam-own`（数据：`pam.db`、`keys/noise.key`、`secrets/relay.token`、`workspace/`、`raw/`、`backups/`、`install.state→删`、`install.json`、`install-run/`）、`~/.local/bin/uv`、uv 管的 Python、`/tmp/pam_install.sh`（SSH 代装时） | systemd 用户单元 `pam-core-own.service`；linger | — | 中继 host 认领（`host:<host_id>`）；Core `devices` 表里每个客户端一行；分享通道设备身份（有分享时） | `18820` 起第一个空闲 |
| **Mac solo** | `~/.pam-solo/`（同上布局，另有 `core-build`、`keep-awake-off`、`pam-core.log`、`runtime/`）；`/Applications/Familiar.app`；`~/Library/Application Support/Familiar/`；`~/Library/Preferences/<bundle id>.plist`；`~/Library/Caches/<bundle id>/` | LaunchAgent `~/Library/LaunchAgents/uk.yoliyoli.pam-solo.plist`（RunAtLoad+KeepAlive）；`caffeinate` 子进程；登录项 | **钥匙串**（令牌、服务器密码）；**TCC**（屏幕录制 / 辅助功能 / 完全磁盘 / 自动化等，按 bundle id + DR） | **自注册中继**（solo 默认开，11-13 决定）；`mac-solo` 设备行 | `18820`（回环） |
| **Windows solo** | `%LOCALAPPDATA%\Programs\familiar-windows\`；`%APPDATA%\Familiar\`；`%USERPROFILE%\.pam-solo\` | HKCU Run：壳、keeper；keeper 管道；Core 进程 | HKCU `Software\Classes\familiar`；`StartupApproved` | 同 Mac；`win-solo` 设备行 | `18820` |
| **Android** | 应用私有目录；APK 下载缓存；通知渠道 | 前台服务 `CoreService`；`KeepAliveWorker`；`BootReceiver`；无障碍服务；通知监听；helper 进程；地理围栏 / 闹钟 | **系统设置里的授权**（运行时权限、appops、电池白名单、无障碍、通知使用权）；**`adb_wifi_enabled`=1**；无线调试配对记录（系统侧） | 设备行（`ANDROID_ID` 派生）；推送令牌；令牌 | — |
| **iPhone** | 应用沙盒；App Group | 推送 / 实时活动 | **钥匙串**（卸载后仍在）；HealthKit 授权 | 设备行；`apns_tokens`、`apns_live_tokens` | — |
| **Web** | `localStorage` | — | — | 设备行 | — |

---

## 2. 升级路径

| 端 | 机制 | 数据 / 登录保留 | Core 怎么换 | 失败兜底 / 回滚 | 证据 |
|---|---|---|---|---|---|
| **Android** | `GET /v1/app/manifest?platform=android&channel=cn\|global` → 下载（先 `mirror`，Range 续传，sha256 校验）→ `PackageInstaller` 会话安装；`InstallReceiver` 收结果；系统拒绝会话时按回退路径（`UpdatePrompt.kt` 提示）；更新说明用 manifest `notes` | 保留（同签名覆盖安装；`MY_PACKAGE_REPLACED` 拉起服务并重连 helper） | 不涉及本机 Core | 失败提示 + 可重试；**没有回滚**（Android 不允许降级覆盖） | [码] `ota/Updater.kt`、`ApkDownload.kt`、`InstallReceiver.kt`、`UpdatePrompt.kt`；`Receivers.kt:15-40`；[线上] manifest 版本 `0.3.9.73+458386`，size 33868858 |
| **Mac** | manifest `platform=macos&channel=zh\|en` → 下载 zip + sha256 → swapScript 换 `.app`（先验 designated requirement 与 bundle id，不符不换）→ 重新打开 | 保留（钥匙串 / UserDefaults / `~/.pam-solo` 都不动） | launchd 里的 Core **不随 App 更新而停**，由 `Core/renew-core` 对比 `core-build` 与包内 `build`：**只往大的走**（本包严格大才 `launchctl kill SIGTERM` → 等端口放开 → `kickstart`，一次重启，接着做 `resume`），相等报 `current`、本包更小报 `older`（**不改写 plist、不重启、0 次 kill**）；换之前先比 launchd plist 里那条 `run-core` 是不是本包的，不是就让包内 installer 原子重写 plist 再在同一个服务上 `bootout` + `bootstrap` | `renew-core` 输出 `failed` 时不换；换 `.app` 失败保留旧包 | [码] `macos/Sources/PamMac/Updater.swift`、`macos/scripts/renew_core.sh`；[报告] `升级后加载超时排查-*.md` |
| **Windows** | manifest `platform=windows&channel=zh\|en` → 下载 exe + sha256 + Authenticode 校验 → 静默 NSIS `/S --updated --force-run`；`pending.json` 记升级中；超时 `INSTALLER_TIMEOUT_MS` | 保留（`.pam-solo`、`%APPDATA%\Familiar` 都不动） | 更新后 keeper 的 stale 处理换新代码；安装脚本先停旧 Core | 超时 / 失败写 `install-failures.log`，用户可重试 | [码] `windows/src/update.ts`（INSTALL_ARGS :251、超时 :256）、`core-keeper.ts`、`installer.nsh` |
| **服务器** | `install_core.sh --update`（或页面「更新」）：取新包、校验、换代码、`systemctl --user restart`，Core 收尾 + 记下做到哪，重启后 `resume` | 保留 | 一次重启 | 取包失败 `rollback_pkg` 回上一份（:483-488） | [码] `install_core.sh`；`core/src/pam/` resume 逻辑 |
| **iPhone** | TestFlight 自动更新 | 保留（钥匙串） | — | — | 当前出不了新包 |
| **Web** | 刷新即新版 | localStorage 保留 | — | — | — |

线上 manifest 当前（[线上] 2026-11-15 20:49 探测）：windows-zh / macos-zh / android-cn 都是 `0.3.9.73+458386`；`mirror` 是 `http://59.110.42.197:28811/v1/app/i/<hash>/…`（明文 http，靠 manifest 里的 sha256 校验；阿里云隧道 11-13 起断过 43 小时，`修阿里云隧道密钥-20261115-200100-运维.md` 已修复，本次 Range 探测返回 206）；`platform=ios&channel=testflight` 返回空版本。

### 2.1 `renew-core` 的状态：只往大的走（0.6.1-beta6 起）

`Core/renew-core`（`macos/scripts/renew_core.sh`，壳启动 / 回前台 / 点「启动本机核」时由 `LocalCore.swift` 的 `SoloCore.renewIfStale` 后台跑）只输出一个状态词，端上按它决定提不提示。判定顺序就是下表顺序：

| 状态 | 什么时候 | 做什么 |
|---|---|---|
| `dev` | 包内没有 `build` 号，或 `build` 不是纯数字（开发包） | 不判断，直接退出 0 |
| `absent` | launchd 里没有 `uk.yoliyoli.pam-solo`（没装本机核） | 什么都不做 |
| `current` | 本包 `build` == `<数据目录>/core-build` 记的那个 | 什么都不做 |
| `older` | **本包 `build` < 记的那个：正在跑的是更高版本** | **不改写 plist、不重启、0 次 kill**，退出 0 |
| `down` | 本包更新，但 Core 没在服务 | 不动；launchd 下次起来就是本包的代码 |
| `updated` | 换成了 | 见下 |
| `failed` | 停不掉 / 端口一直没放开 / 路径自愈失败 | 壳提示，保留旧包 |

- **为什么要有 `older`（单调升级）**：改名前的旧包与 `Familiar.app` 同 bundle id、共用 `~/.pam-solo`，两边都会跑 renew。2026-12-08 18:52–18:59 连续 8 次重启风暴就是「记的 build 和本包不同就 kill + kickstart」的两边互杀：旧包看到新核就杀，新包看到被改回去的 `core-build` 又杀。现在只有本包 `build` **严格大于** 记的那个才换新；相等 `current`、更小 `older` 都直接退出 0。没记过 `core-build` 的老版本起的核按 0 算（照旧换新）。
- **`updated` 的两条路**：① 路径本来就对 → `launchctl kill SIGTERM`（Core 收尾、记下做到哪）→ 等端口放开 → `kickstart`；② **路径自愈**：launchd plist 的 `ProgramArguments` 可能还指着上一个 `.app` 里的 `run-core`（installer 只在装机时写一次），先比这个路径，不同就让包里同一个 installer（`Core/install-core`，没有就用 `python3 Core/install_core.py`）`--apply` 原子重写 plist 并在同一个服务上 `bootout` + `bootstrap`，再等它就绪。两条路都以「端口答健康检查 + `core-build` 已经是本包」为成功判据。
- `RUNTIME` 取物理路径（`pwd -P`）：从 `/tmp`、`/var` 这类符号链接目录起的包，否则每次都「发现路径不同」→ 每次回前台都是一轮 bootout/bootstrap，自己造重启。plist 用 `plutil -convert xml1` 读（JSON 输出会把 `/` 转义成 `\/`，永远比不相等）。
- installer 那边配合改了「这份 plist 算不算自己的」（`owned_service`）：只看 Label、`PAM_NODE_ID`、`PAM_HOME`，**不再要求 `PAMManagedBy` 是本版的**——改名前的旧包写的是旧品牌的值和旧路径，但它其实是同一个服务；label / 节点 / 数据目录任一不同的仍然拒绝（不能停别人的服务）。

### 2.2 改名迁移（数据目录接管）：先落只读快照，再把历史痕迹报给端上

改名迁移层 `core/src/pam/conf/pre_rename_migration.py` 的唯一入口 `migrate()`（两个调用点：Core 每次启动 `app.py`，第一次起来跑全套、之后只跑 `data-dir` + `env`；安装脚本 `core/scripts/install_core.sh` 的 `legacy_migrate` 跑 `python -m pam.conf.pre_rename_migration --data-dir …`，退出码 0 = 做完了、3 = 还有没做完的）返回：

`{ok, steps_ok, steps, skipped, errors, blocked, services, stale_apps, backup}`

- `ok` 为假（`errors` / `blocked` 非空）= 还有没做完的事，安装器此时**不写包内默认值**（那会把用户旧文件里的地址与口令永久顶掉）；启动链路只看 `steps_ok["data-dir"]`。
- **`backup`（0.6.1-beta6 新增）**：这次落下的快照目录，绝对路径；没接管（跳过 / 阻塞）时是空串。接管 = 同盘 `os.replace` 把旧目录改名过来（跨盘 / `EXDEV` 时整份拷进来），动手之前一定先有这份快照。
- **快照落在哪**：`<数据目录> 的父目录/.familiar-pre-migration-backups/<YYYYmmddTHHMMSS>/`（同一秒里跑两次不覆盖上一份，第二份带 `-1`、`-2`…）。放在父目录而不是数据目录里，否则自己的产物会挡住下一次接管。
- **快照里有什么**：`MANIFEST.json`（`created_at` / `source` / `target` / `reason` / `db` / `items`）、`pam.db`（走 sqlite3 的 backup API，-wal 里没 checkpoint 的页也进快照；有 -wal 时先在同一目录拷一份副本再回放，主库 0 字节时退化成原样文件拷贝，`MANIFEST.db` 记 `sqlite-backup` / `file-copy`）、`pam.db-wal.raw` / `pam.db-shm.raw`（原始 WAL 留档，加 `.raw` 后缀免得 sqlite 打开快照时去回放它）、`keys/`、`config.toml`、`familiar.env`（以及改名前的配置文件名）。**源目录一个字节不动**；文件一律 `chmod 0444` 只读。
- **做不出来就停步**：快照失败（打不开源库、磁盘满、快照目录建不出来 / 拷不动）时写 `blocked: "backup-failed"`，原目录与新目录都不动，交给人处理；半截快照整份删掉——留一份看着像备份的残缺目录比没有更坏。
- **端上怎么知道有旧东西**：`core.status` 多返回 `migration_notices`（字段见 `proto/CONTRACT.md` 的 `core.status`），来自同文件的 `startup_notices()`，只读、不接管、不写标记：`kind:"renamed"` / `"duplicate"` = 改名前的旧包 / 同一个 bundle id 装在别处的重复包（`source:"apps"`），`kind:"sibling-data"` = 同父目录里含用户数据、这次没被接管的历史数据目录（`source:"siblings"`，带 `share_rows`），每条带 `current_db_empty`。结论在 `status_rpc.py` 缓存 60 秒，端上轮询不重新扫盘。

---

## 3. 删除 / 卸载路径

### 3.1 总表：用户怎么删，实际发生什么

「入口」一列写**用户界面里能不能找到**；有 RPC 但界面里没有的写「无」。

| 对象 | 删除入口 | 实际效果 | 证据 |
|---|---|---|---|
| **自有服务器 / Linux 上的 Core**（经 Web、Android「设置 › 用我自己的机器」） | **有**：「不再使用这台机器」分两项——「只在这台设备上断开」（删自选入口，机器上 Familiar 原样留着）、「从服务器上卸载」（输入服务器名确认）。仅限 owner 设备 | `machine.uninstall`：向中继 `/unclaim` → 起一个脱离的 helper：停服务（systemd / launchd / kill）→ 删数据目录。**留下**：代码目录、uv、Python、浏览器依赖、linger、`~/pam-backups`、备份定时器、`~/.pam`（旧约定，故意不碰）、`/tmp/pam_install.sh` | [码] `core/src/pam/datalife/uninstall.py:29-70,77-83,86-101,104-134,137-151,172-186`；`web/src/pages/OwnMachine.tsx:74-91,165,186`；`android/.../ui/OwnMachineScreen.kt:303,474` |
| **Mac 本机核（solo）** | **有（U-11，见 §3.4）**：菜单栏菜单、应用菜单里的「移除这台 Mac 上的 Familiar…」。以下是加入口之前的调查原文：**无**。`machine.uninstall` 能识别 launchd（`how_running`），但界面入口只在 OwnMachine 页「已配自选入口」时显示（`OwnMachine.tsx:23,165`），solo 用户走不到（**[推断]**，需真机验证） | 把 `Familiar.app` 拖进废纸篓：launchd 不停；已在跑的 Core 继续跑直到重启或废纸篓清空后下次重启，之后 launchd 找不到 `run-core` 反复失败（**[推断]**）；`~/.pam-solo` 数据、LaunchAgent plist、登录项、钥匙串、TCC、中继登记**全部留着** | [码] `install_core.py:36-42,76`；`LocalCore.swift:56-64` |
| **Mac 本机「重置这台 Mac 上的设置」** | **有**（连接失败页 / 菜单，确认弹窗） | `resetThisMac`：断连、清内存令牌、钥匙串令牌、`forgetCore()` 清 `roster/core_url/core_pub/custom_entry/last_seq/first_open_pending/device_removed`，回首次分流页。**不清** `own_machine_adopted`，**不停** solo Core，**不吊销**令牌 | [码] `AppState.swift:444-458`；`Store.swift:151-153`；`OwnMachineEntry.swift:18`（该键只有 load/save，没有任何删除，**[推断]** 重启后仍会按已接管机器自动连） |
| **Windows 卸载（控制面板 / 设置）** | **有**（系统自带，NSIS 卸载程序；U-12 的「同时删除我的数据」勾选已在 `dd6ba4581` 加上，见 §3.4） | 删程序目录；**清** HKCU Run 两个值、StartupApproved、标志文件；PowerShell 杀 keeper 与 `pam.cli … 18820`；协议键 `familiar` 只在它指向本安装时才删。卸载程序自己的工作目录在安装目录里（模板 `un.onInit` 的 `SetOutPath $INSTDIR`），目录本身删不掉；现在真卸载末尾先把工作目录挪到 `$TEMP` 再 `RMDir`（不带 /r）清掉空目录。**保留** `%USERPROFILE%\.pam-solo`（Core 数据）与 `%APPDATA%\Familiar`（会话、摄取、更新、日志）——设计如此，没有「同时删数据」选项 | [码] `windows/build/installer.nsh:68-91`；`windows/test/release.test.mjs:237-247`（只断言文本存在，不是运行验证） |
| **Android 卸载** | 系统自带（卸载本身不执行任何代码；「退出登录」时的处理见 §3.4） | 系统删应用目录、通知渠道、权限授权、无障碍登记、地理围栏 / 闹钟、WorkManager。**不会**让 Core 知道：设备行、令牌继续有效。`adb_wifi_enabled` 与无线调试配对记录是系统级的，卸载不回退（**[推断]**，需真机验证） | [码] `AndroidManifest.xml`；`DeveloperSettings.kt:17,54` |
| **iPhone 卸载** | 系统自带 | 删沙盒；**钥匙串令牌保留**，重装自动恢复；设备行、推送令牌继续在 Core | [码/报告] `privacy.html` 五、六节；`iOS打包失败-*.md` |
| **Web** | 清浏览器站点数据 | 本机会话没了；设备行、令牌在 Core 里继续有效 | [码] `docs/design/account-data.md` |
| **设备（在 Core 里）** | **有**：设置 › 设备 › 移除（另一台设备操作，**不能移除自己**）；可选「同时清掉这台设备上传的数据」（`devices.purge_data`） | `devices.remove`：令牌吊销、设备行打 `removed_at`（**软删除，行保留**）、`nodes` 行删、推送令牌删；被移除的客户端下次连接得到「已被移除」，重新连需用户点「重新连接」 | [码] `core/src/pam/identity/auth.py:435`；`rpc.py:2042`；`device_purge.py`；`proto/CONTRACT.md:126,424-425,1159-1161`；[报告] 清理报告第 50 行附近（软删除） |
| **记忆 / 画像 / 聊天 / 材料** | **有**：设置 › 数据控制 › 导出 / 重置 / 备份 | `data.reset`：删用户表、`raw/ browser/ wf_runs/ replica/ agent-hooks/ app_knowledge/ reports/` 与 `promises.jsonl`，工作区除 `connectors`、`skills`、`.git`；**保留**登录令牌、设备、节点、授权、混合令牌、推送令牌、`owner.*/network.*/devices.*/connector.*/ha.*/models.*/hybrid.*/relay.*` 键、分享的 shares / members / usage、「不再记的话题」与遗忘围栏、功能开关 | [码] `core/src/pam/datalife/data_controls.py:36-60,93-95` |
| **账号（"我这个人"）** | **无**。没有「注销 / 删除我和我的数据」 | — | [码] `data_controls.py:1690` RPC 表无此项；`docs/design/account-data.md` |
| **退出登录** | **无 RPC**。各端只有「本机忘记」（删本地令牌 / 入口） | 令牌继续有效：access 12 小时、refresh 90 天、refresh 单次使用 | [码] `core/src/pam/identity/auth.py`；`docs/design/account-data.md` |
| **云端冷备** | 无 UI；`install_backup_timer.sh --remove` 只拆定时器，**保留已有备份** | 冷备 `backup_daily.py` 默认关（opt-in），保留 14 天，放在数据目录之外，**包含令牌** | [码] `backup_daily.py`、`install_backup_timer.sh` |
| **自动备份** | 数据控制页可删 | Core 的 `backups/` 在数据目录内，`machine.uninstall` 随数据一起删；`data.reset` 不删 | [码] `data_controls.py`；`uninstall.py` |
| **第三方连接（OAuth / IM / 邮箱）** | 设置 › 服务 里可断开 | **`data.reset` 不删**（`SKIP_WS` 含 `connectors`，`KEEP_KV` 含 `connector.`）；`machine.uninstall` 删本地凭据，**第三方那边的授权不会撤销** | [码] `data_controls.py:58,60` |
| **分享通道（给朋友分享算力）** | 设置 › 分享 › 停止 / 踢人 | 撤销只能由**分享方 Core 带 Ed25519 密钥在线**发 `share.revoke`；中继没有管理员撤销端点。卸载 / 重置后设备身份密钥没了就**再也撤不掉**那些分享记录；朋友手里的口令靠 80 位随机串 + 分享方离线（`owner_offline`）失效 | [码] `core/src/pam/compute_share/__init__.py:219-228`、`link.py:2-4`；[报告] 清理报告「B」节 |

### 3.2 「删了之后还留着什么」矩阵

✔ = 仍在；✘ = 已没；? = 取决于用户是否走过某个入口；△ = 部分。

| 残留项 | Android 卸载 | iPhone 卸载 | Mac 拖进废纸篓 | Mac「重置这台 Mac」 | Windows 卸载 | Web 清站点数据 | 服务器 `machine.uninstall` | 在设备页移除设备 |
|---|---|---|---|---|---|---|---|---|
| 本机 Core 数据目录 | n/a | n/a | ✔ `~/.pam-solo` | ✔ | ✔ `.pam-solo` | n/a | ✘（删，但 `backups` 在内也删；`~/pam-backups` 冷备留） | ✔ |
| 本机 Core 进程 / 服务 | n/a | n/a | ✔（launchd；废纸篓清空后下次重启才失败） | ✔ | ✘（卸载杀 keeper 与 Core） | n/a | ✘（helper 停服务） | ✔ |
| 开机项 / 计划 | ✘ | ✘ | ✔ 登录项、LaunchAgent | ✔ | ✘（Run、StartupApproved 已清） | n/a | △ systemd 单元文件**留着**（只停，不删）[推断] | ✔ |
| 唤醒锁 | n/a | n/a | ✔ `caffeinate` 跟 Core 走 | ✔ | n/a | n/a | n/a | — |
| 协议 `familiar://` | n/a | n/a | n/a | n/a | ✘（只在指向本装时） | n/a | n/a | — |
| 钥匙串 / DPAPI 令牌 | ✘ | **✔** | **✔**（钥匙串不随 App 删） | ✘ | ✔ `%APPDATA%\Familiar` 会话（DPAPI） | ✘ | n/a | — |
| UserDefaults / 偏好 | ✘ | ✘ | **✔** | △（`own_machine_adopted` 留） | ✔ | ✘ | n/a | — |
| 系统授权（TCC / appops / 无障碍 / 通知使用权） | ✘（系统清） | ✘ | **✔** TCC 条目不随 App 删 | ✔ | n/a | n/a | n/a | — |
| 无线调试开关 / 配对记录 | **✔** [推断] | n/a | n/a | n/a | n/a | n/a | n/a | — |
| Core 里的设备行 / 令牌 | **✔** | **✔** | **✔** | **✔** | **✔** | **✔** | ✘（连数据一起删） | ✘（软删，行保留） |
| 推送令牌（`apns_tokens` / FCM） | ✔ | **✔** | n/a | n/a | n/a | n/a | ✘ | ✘ |
| 中继 host 认领 | n/a | n/a | **✔**（solo 自注册） | ✔ | ✔ | n/a | **✔**（线上中继 `/unclaim` 404）；即便将来能解除，令牌 HMAC 永不失效 | ✔ |
| 分享设备身份 / 分享记录 | n/a | n/a | ✔ | ✔ | ✔ | n/a | **✔**（中继上的记录，密钥已删，撤不掉） | ✔ |
| 手机上传到 Core 的通知 / 截图 / 相册元数据（`raw/`、表） | **✔** | **✔** | n/a | n/a | n/a | n/a | ✘ | **✔**（除非勾「清掉这台设备上传的数据」） |
| 第三方连接授权 | n/a | n/a | ✔ | ✔ | ✔ | n/a | **✔**（第三方侧） | ✔ |
| 冷备（含令牌） | n/a | n/a | ✔ 若开了 | ✔ | ✔ | n/a | **✔** | ✔ |
| 记忆 / 画像 | n/a | n/a | ✔ | ✔ | ✔ | n/a | ✘ | ✔ |
| 主动消息 / 计划任务继续跑 | n/a | n/a | **✔**（Core 还在跑） | ✔ | ✘ | n/a | ✘ | ✔ |
| 代码目录、uv、Python | n/a | n/a | ✔（在 `.app` 内的随 App 去；`~/.pam-solo/runtime` 的 Python 环境留） | ✔ | ✔ | n/a | **✔** | ✔ |
| 服务器上 `/tmp/pam_install.sh` | n/a | n/a | n/a | n/a | n/a | n/a | ✔ | ✔ |

### 3.3 逐类说明（有展开价值的几条）

**设备行和令牌（卸载客户端不吊销）。** `devices.remove` 才吊销令牌（`auth.py:435`、`rpc.py:2042`），而且「不能移除自己」。客户端没有注销 RPC。所以用户在手机上卸载 Familiar，Core 里这台设备的 refresh token 仍然有效 90 天，设备行仍在列表里（用户得从另一台设备手动移除）。隐私页 `site/public/privacy.html` 没有写这一点。

**中继认领。** 中继（Cloudflare Worker + Durable Object）按 `host_id = base32(sha256(pubkey)[:10])` 认领，`relay_token = HMAC(RELAY_SECRET, host_id)`，确定性、永不过期（`relay/worker.js:171-176`）。`/unclaim` 只删 DO 里 `host:<id>` 一条（`worker.js:123-133,228-230,296-310`），令牌仍然有效；删掉 Core 的密钥后这个 host_id 也不会再被任何人用到——所以对**用户隐私**的影响很小，主要是认领表里留着无用记录。线上没部署 `/unclaim`，是个**功能缺口**而不是泄露。要精确清理现存测试遗留 `6vzblxwkoxxmb5yh`，等下次发 familiar-relay 后调一次 `/unclaim`（[报告] 清理报告「A1」）。

**solo 核默认自注册中继。** `core/src/pam/mesh/self_relay.py:89` `auto_enable`，令牌文件 `:71`，托管配置 `:67-68,151`；`relay.disable` 只是关，令牌保留。结果：Mac / Windows 用户装完不用做任何事，这台电脑的 Core 就挂在官方中继上，手机可经 `relay.yoliyoli.uk/h/<host_id>` 连入。**用户没有为此同意过一次**（11-13 的产品决定，见 `docs/design/onboarding.md`）。卸载 / 拖进废纸篓后，只要 Core 还在跑，这条入口就还在。

**手机读到的东西在 Core 里有副本。** Android 读的通知、截图、相册元数据，以及 iOS 的健康数据，都会进 Core 的 `raw/` 与表。卸载手机端不会删这些；`devices.purge_data` 是手动、逐设备的。

**冷备包含令牌。** `backup_daily.py` 默认不开，开了之后放在数据目录之外保留 14 天，里面有 `auth_tokens` 表。`machine.uninstall` 不管它。

**Mac 拖进废纸篓 / 换位置。** LaunchAgent plist 指向 `.app` 内的 `run-core` 与 `WorkingDirectory`。Core 本身是 python 进程，文件被移动 / 删除不影响已打开的文件，所以进程继续服务；`caffeinate -w` 跟着它也继续。下次登录或崩溃重启时 launchd 在 spawn 阶段就 chdir 失败（EX_CONFIG=78），**这一条 2026-12-16 在用户机上实测到了**（`runs=2276`、每 10 s 一次）——现在由 `LaunchAgent.swift` 的自愈在壳启动 / 回前台时处理：先 bootout 停掉重试，再按当前 App 的 Core 路径重写 plist 并重新登记；当前 App 的 Core 都没就绪时把坏 plist 挪成 `.dead-<时间戳>`，绝不留一条 `KeepAlive` 指着死路径的登记。用户手动 `launchctl bootout` + 删 plist 只剩「壳一次都没启动过」这一种情况才需要。

**Windows 卸载是比较完整的一条，但从未在真机上验过这一版。** Run 值、StartupApproved、标志文件、keeper / Core 进程、协议键都有清理（`installer.nsh:68-91`）。办公网测试机 第三轮真机测试的候选是 `b188f3e11`（14:19），而「卸载清协议键」的修复 `15e8f5cb4` 是 15:05 才提交的，它在线上 0.3.9.73 里，但**没有被真机卸载测过**（[报告] `sunny冒烟-*.md` 矩阵 ~79-81、99-102；`git log`）。代码测试 `release.test.mjs:237-247` 只检查脚本文本里有这几行。另外 办公网测试机 记过：开机自启开关总是读 OFF（第三轮 P2）、安装时自动接管其他 AI 工具会话没有征求同意（P2）、安装包曾一次 `0xC0000005`。

**重装行为。**

| 端 | 重装后 | 原因 |
|---|---|---|
| Android | 设备 id 不变（`ANDROID_ID` 派生），旧设备行被复用；令牌没了需重新登录；若设备已被另一台移除，会看到「已被移除」 | [码] `docs/design/account-data.md` |
| Mac | 钥匙串里的令牌还在，直接用旧令牌登录；`~/.pam-solo` 还在，launchd 还在 | 钥匙串不随 App 删 |
| Windows | 覆盖安装保留会话；干净重装在 keeper 清场后可以（办公网测试机 轮次验证） | [报告] `sunny冒烟-*.md` |
| Web | 清了 localStorage 就是新设备，要重新登录并产生新设备行 | [码] |
| 服务器 | 重跑 `install_core.sh`：有 `relay.token` 就沿用，否则带 `prev_token` 重登记；有 `install.state` 就续装，`--fresh` 重来；旧的 `pam-core-own.service` 单元会被覆盖 | [码] `install_core.sh:161,590-650` |
| 残留进程占 18820 | Windows 重装前 `stopLeftoversScript` 杀；Mac 靠 `renew-core`；服务器靠 systemd | [码] |
| `.pam-solo` 半删状态 | Windows 卸载只清进程不清数据，不会半删；`machine.uninstall` 的 helper 失败时数据目录可能半删（helper 单独 detach，失败只写日志）[推断] | [码] `uninstall.py:29-70` |

### 3.4 M-13 处理结果（claude/uninstall-entries）

调查之后按 backlog 里 U-11、U-12、U-13 的推荐项做了下面四件事（决定见 `docs/design/backlog.md`）。

**Mac：「移除这台 Mac 上的 Familiar…」（U-11）。** 入口在菜单栏菜单和应用菜单里「设置…」下面，只在这台 Mac 装过本机服务（`~/Library/LaunchAgents/uk.yoliyoli.pam-solo.plist` 在）并且记成了这台 Mac 自己的 Familiar 时出现。确认后调 Familiar 自己的 `machine.uninstall`——这就是 `npx @yoliyoli/familiar uninstall` 用的那份清单（`core/src/pam/data/uninstall_manifest.json`）：先撤销自己建的分享口令、向通道解除登记，再由脱离的清理进程停 LaunchAgent、结束残留进程、删数据目录，只动 Familiar 自己装的东西（`uninstall.py`、`uninstall_exec.py`）。原生侧不自己拼删除步骤。
- 只在当前连着的就是本机服务（回环地址 + 18820）时才发请求；连着云端 / 服务器 / 另一台电脑时 `machine.uninstall` 会删那一台，所以直接拒绝并提示。代码：`macos/Sources/PamMac/SoloRemoval.swift`（判断与请求，`macos/scripts/test_solo_removal.sh` 单独编译断言）、`SoloRemovalPrompt.swift`（确认框与结果框）、`AppState.removeLocalService`。
- 成功后清掉「已记成自己的 Familiar」（`own_machine_adopted`，顺带补上 §4 第 11 项的这一半）并执行 `resetThisMac`，回到最开始的选择页。**App 本身留着**，提示用户拖进废纸篓；不动钥匙串里别的条目、TCC 授权和 `/Applications`（那是 `npx @yoliyoli/familiar uninstall` 的 app_level 步骤，原生 App 删不了自己）。
- 没连上本机服务（服务停了、还在启动）时不做兜底，只提示稍后再试；彻底删干净仍可用 `npx @yoliyoli/familiar uninstall`。
- 通道登记没解除（连不上通道、通道不支持）只在结果框里补一句，不算失败。线上通道没部署 `/unclaim` 的问题（§4 第 5 项）不受影响。

**Windows：「同时删除我的数据」（U-12）。** 已经在集成分支上：`windows/build/installer.nsh` 卸载向导欢迎页后一页，一个勾选框，**默认不勾**；不勾只删程序，`%USERPROFILE%\.pam-solo`、`%APPDATA%\Familiar` 都保留，重装回来还是原来的 Familiar；勾上（或静默卸载带 `--delete-app-data`）才删数据目录和更新缓存，删之前先结束 keeper 和本机核；升级时旧版的静默卸载永远不删数据。测试 `windows/test/release.test.mjs` 断言这几条文本顺序，不是真机验证，**还没在 办公网测试机 上装 / 卸 / 勾 / 不勾各跑一次**。

**Android：卸载后 `adb wifi` 授权（M-13 第四项）。** 判断：卸载本身没法撤销（卸载不执行应用的任何代码，没有可挂的回调）；应用内只有「退出登录」这一个明确的退出动作，能撤销其中的一部分。
- 能做、已做：退出登录（设置 › 登录安全，`App.signedOut`）时，把 **Familiar 自己替用户打开的** 无线调试开关（`adb_wifi_enabled`）写回关着。只关 Familiar 打开的：打开之前开关本来就是开的（用户自己开的）就不记，也不会关；写之前读不到这一项按关着算；写没成功不记。要写系统设置需要 `WRITE_SECURE_SETTINGS`，Familiar 配对后会自己授予，没有就不写、记号留着下次再试。代码：`hands/shell/WirelessDebuggingRestore.kt`，单测 `WirelessDebuggingRestoreTest`（8 个用例）。退出登录后 Familiar 要用 shell 时，原来的自动打开（设置 › 权限，默认开）会再把它打开，所以不会少一项能力。
- 做不了：系统里「已配对设备」那条记录——Android 没有应用能调用的接口删它，只能由用户在 设置 › 开发者选项 › 无线调试 里删除；应用里的「解除配对」（`ShellChannel.forget`，删本地密钥、让手机助手退出）目前没有界面入口，没接，这次也没接——要不要接进「退出登录」是产品取舍，接了之后退出登录再进来就得重新配对。卸载后本机私钥随应用一起没了，系统里留着的配对记录会变成一条无法再使用的死记录，不构成可用授权。
- **遗留**：直接卸载（没先退出登录）时开关会继续开着，直到系统自己关（换 Wi-Fi、重启都会关）；配对记录同上。需要真机验证的步骤见下面。

**Android 签名密钥备份（U-13）。** 做法写进 `android-signing-key.md`：两份构建用的运行副本（本机与 备用服务器）不算备份；备份放在账号持有人的密码管理器和一份离线加密副本；恢复步骤、指纹核对、谁能碰、禁止项都在那里，文档里没有任何密钥、口令或指纹值。**首次备份要账号持有人亲手做，还没做。** `.gitignore` 补了 `*.keystore`、`*.keystore.enc`、`*.jks`。

真机 / 机器验证（都没做，也不在本次范围）：

| 项 | 步骤 | 预期 |
|---|---|---|
| Mac 入口 | 测试用 Mac：装本机服务 → 菜单栏点「移除这台 Mac 上的 Familiar…」→ 确认 → `launchctl print gui/$(id -u)/uk.yoliyoli.pam-solo`、`ls ~/.pam-solo`、`curl -s http://127.0.0.1:18820/v1/health` | 服务、数据、18820 都没了，App 回到选择页；重启 App 不再自动连 |
| Mac 防误删 | 连着云端 / 服务器时看菜单 | 没装本机服务就没有这一项；装了但连着别处，点了得到「现在连的不是这台 Mac 上的 Familiar」，什么都没删 |
| Windows 勾选 | 办公网测试机：装 → 卸载不勾 → 数据目录在；再装 → 卸载勾上 → `.pam-solo`、`%APPDATA%\Familiar` 没了 | 同 §3.1 |
| Android 开关 | 测试机：Familiar 自己打开无线调试后在设置 › 登录安全点「退出登录」→ `adb shell settings get global adb_wifi_enabled`（用 USB） | 值变成 0；用户自己事先开着无线调试的机器上退出登录后仍是 1 |

---

## 4. 问题清单

严重度按「用户隐私 / 安全」「是否让用户陷入不知道怎么办」「修复成本」综合；**P0 没有**（没发现正在泄露、或会丢数据的东西）。「建议负责人」按仓库分工写。

| # | 级别 | 问题 | 证据 | 影响 | 最小修复 | 建议负责人 |
|---|---|---|---|---|---|---|
| 1 | **P1** | 卸载任何客户端都**不吊销令牌、不删设备行**；产品里**没有「退出登录」RPC**；设备**不能移除自己**；界面和隐私页都没提醒用户「卸载前先在别的设备上移除这台」 | [码] `auth.py:435`、`rpc.py:2042`；`docs/design/account-data.md`；`privacy.html` | 丢了 / 卖了手机或换掉电脑后，旧令牌最长 90 天仍可登录，且以 owner 级设备身份访问记忆与材料（对 owner 设备）| 加 `auth.logout`（吊销自己这个令牌，保留设备行或标 removed），在各端「退出 / 重置」里调用；卸载前提示 | Core + 各端 |
| 2 | **P1** | **没有「删除我和我的数据」**：`data.reset` 保留登录、设备、授权、`relay.*`、分享、连接器、遗忘围栏、推送令牌；没有账号注销；隐私页对云端数据删除写的是「发邮件」，保留期写的是「执行额度限制所需的最短时间」 | [码] `data_controls.py:36-60`；[码] `site/public/privacy.html` 五、六节 | 官方云（备用服务器）上的用户数据没有自助删除路径；对外承诺没落地，合规风险 | 先定产品决策（§5-3、§5-4），再做 `account.delete`（含设备、令牌、分享、冷备、中继）| 产品 + Core |
| 3 | **P1** | **solo 核默认自注册官方中继，且用户从没同意**；Mac 拖进废纸篓后 Core 仍在跑、仍挂中继、仍可被手机连 | [码] `self_relay.py:89,67-71,151`；`install_core.py:39`；[推断] 废纸篓后进程存活 | 用户以为「删了」，实际数据与入口都在；对没有说明的用户来说是隐私意外 | 首次打开明示「这台电脑会通过 Familiar 转接可被你的手机连接」（可选关闭）；Mac 加「卸载本机服务」入口 | 产品 + Mac |
| 4 | **P1**（Mac 入口、Windows 勾选已做，§3.4） | **Mac / Windows 本机核没有 UI 卸载入口**：`machine.uninstall` 虽能识别 launchd，但界面只在 OwnMachine 页（已配自选入口）里出现；Mac 没有任何「移除本机服务」；Windows 卸载保留 `.pam-solo` 与 `%APPDATA%\Familiar` 且不问 | [码] `OwnMachine.tsx:23,165`；`uninstall.py:86-101`；`installer.nsh:68-91` | 用户想「彻底删干净」只能手动 `launchctl bootout` + `rm -rf ~/.pam-solo`，没有说明 | Mac 设置页加「移除本机服务与数据」（调 `machine.uninstall` + bootout plist）；Windows NSIS 卸载加「同时删除我的数据」勾选 | Mac / Windows |
| 5 | **P2** | **线上中继没有 `/unclaim`**：「从服务器上卸载 Familiar」得到 404「中继还不支持解除登记」，认领没解除（令牌 HMAC 永不失效，这是功能缺口不是泄露） | [线上] `POST /unclaim` → 404（20:49）；[码] `worker.js:50`、`uninstall.py:130-131`；[报告] 清理报告 19-30 行 | 认领表里留着无用记录；用户看到的是失败提示 | 下次发 familiar-relay 时部署（`/unclaim` 已在 main），随后对 `6vzblxwkoxxmb5yh` 调一次；**部署需用户拍板** | 运维 |
| 6 | **P2** | **`machine.uninstall` 清得不干净**：不删代码目录、uv、Python、浏览器依赖、linger、`~/pam-backups`、备份定时器、`/tmp/pam_install.sh`；systemd 单元文件只停不删（推断）；`~/.pam` 故意不动 | [码] `uninstall.py:29-70,77-83` | 服务器上留下 GB 级文件与一个 enable 的 unit；冷备里还有令牌 | helper 里加：`systemctl --user disable`、删 unit、删 `$REPO_DIR`、删 `/tmp/pam_install.sh`；给冷备目录单独提示 | Core |
| 7 | **P2** | **分享通道记录无法在卸载后撤销**：撤销只能由持有 Ed25519 密钥的分享方在线发起；`machine.uninstall` / 重置会删密钥 | [码] `compute_share/__init__.py:219-228`；[报告] 清理报告「B」 | 中继上留下无主分享记录与口令哈希（80 位随机，实际风险低，占存储） | `machine.uninstall` 前先 `share.revoke` 全部分享（一轮，在线时） | Core |
| 8 | **P2**（退出登录时关开关已做，其余限制见 §3.4） | **Android 卸载后无线调试开关与配对记录不回退**；权限一次性要 46 项，其中短信 / 通话 / 联系人 / 日历 / 位置 / 健康，由 Familiar 在配对后**自己用 shell 授予** | [码] `DeveloperSettings.kt:17,54`；`ShellGrants.kt:1-11`；`AndroidManifest.xml` | 卸载后手机仍可能开着无线调试；用户没有被明确告知「Familiar 会替你授权这些」（引导里只有无线调试那一页说明）**[推断]** | 设置里给「关闭无线调试并撤销授权」；卸载前引导文案列出会授权什么 | Android |
| 9 | **P2**（备份文档已写、首次备份待持有人做，§3.4） | **Android 发布签名是构建机上的一份 `~/.android/debug.keystore`**（口令 `android`、alias `androiddebugkey`），release 与 debug 共用；仓库里没有 keystore，也没有备份 / 轮换说明 | [码] `android/app/build.gradle.kts:28-29,62-95`（注释写明「覆盖安装要求每次同一把 key」）；`git ls-files` 无 keystore | 这台机器的文件丢了 / 坏了，所有老用户都不能覆盖升级，只能卸载重装（**本机偏好丢，Core 里数据不丢**）；两台 CI Mac 是否共用同一把没有证据 [推断]；默认口令不是安全问题（私钥文件不外传），但把「签名身份」放在默认 debug 位置缺少管理 | 把 keystore 备份进加密存储并记录指纹；发布流程里显式检查指纹；评估换成正式 release keystore 的迁移成本 | 发布负责人 |
| 10 | **P2** | **Mac 未公证**、**Windows 未代码签名**：用户要走「右键打开 / 仍要运行」；ad-hoc 构建每版 DR 变，TCC 授权作废 | [码] `build_app.sh:178-185`；`download.html:34-36,61-63` | 首次安装摩擦大；第三方改包分发难以辨别 | 公证（需要 Apple notarytool 与密码）、买 EV / OV 代码签名证书 | 发布负责人 |
| 11 | **P2** | **Mac「重置这台 Mac」不清 `own_machine_adopted`、不停 solo 核、不吊销令牌** | [码] `AppState.swift:444-458`；`Store.swift:151-153`；`OwnMachineEntry.swift:18` | 「重置」后重启仍会找原来的机器；solo 核仍在跑；**[推断]** 需真机复验 | `forgetCore` 里加删 `own_machine_adopted`；重置时调 `auth.logout`、可选停 launchd | Mac |
| 12 | **P2** | **Windows 开机自启开关总是读 OFF**；**新装自动接管其他 AI 工具的会话**没有征求同意 | [报告] `sunny冒烟-*.md` 第三轮 P2、第 154 行附近 | 用户看不到真实状态；隐私意外 | 开关读 keeper 与壳两个 Run 值；首次接管前弹同意 | Windows |
| 13 | **P2** | **Windows 卸载这一版没有真机测过**（修复比 办公网测试机 第三轮候选晚 46 分钟提交） | `git log`：`15e8f5cb4` 15:05、`b188f3e11` 14:19；`release.test.mjs:237-247` 只查文本 | 协议键、进程清理在真机上是否生效未知 | 在 办公网测试机 上按 §6 清单做一次装 / 卸 / 重装并取证（需另派，本次不在用户机器上做写操作） | 测试 |
| 14 | **P2** | **iPhone 无法出新包**（Apple 后台缺 capability） | [报告] `iOS打包失败-*.md` | 新功能与修复到不了 iPhone | 用户在 Apple Developer 后台开 App Groups、HealthKit | 用户（账号持有人） |
| 15 | **P3** | **没有一页「如何彻底删除 Familiar」的用户文档**；`privacy.html` 偏 iPhone，没有 `machine.uninstall`、没有各端残留说明 | [码] `site/public/download.html`、`privacy.html` | 用户只能自己猜 | 在下载页 / 设置里加一页「卸载与数据」，用 §3.2 矩阵改写成用户语言 | 产品 + 站点 |
| 16 | **P3** | **下载口 502 时没有回退提示**（43 小时隧道断，页面只显示「即将开放」或失败） | [报告] `下载502与线上配置警告-*.md`；`site/public/_site/site.js:44-49` | 新用户装不上；已有监控（`456db7955`） | 下载页读 manifest 失败时给备用链接 | 站点 |
| 17 | **P3** | **服务器安装失败信息不够**（如「安装 uv 失败：1」） | [报告] 办公网测试机 / 手机冒烟 | 用户无法自助 | 失败时带上 stderr 末 5 行；Windows 已有分类（`aaff3f483`） | Core / 脚本 |
| 18 | **P3** | **软删除设备行永久保留** | [报告] 清理报告第 50 行；`devices` 表 `removed_at` | 设备行含设备名、`last_seen`，用户以为删了 | 定一个保留期，到期物理删除；`account.delete` 时全删 | Core |

---

## 5. 需要用户拍板的问题

### 5-1 卸载 / 重置时要不要吊销这台设备自己的令牌？

- 选项 A：不做（现状）。
- 选项 B：加「退出登录」（`auth.logout`），仅在用户主动点「退出 / 重置这台设备」时吊销本令牌。
- 选项 C：B + 卸载时尽力而为（Android / Windows / Mac 没法在卸载程序里联网，只能做到 B）。
- **推荐 B。** 理由：成本小（一个 RPC + 各端一个按钮），它堵的是最现实的场景（手机丢了 / 卖了、电脑送人）；「卸载时自动吊销」各平台做不到，不要承诺。

### 5-2 冷备要不要随「删除」一起删？保留多久？

- 选项 A：现状，冷备 opt-in、14 天、含令牌，`machine.uninstall` 不管。
- 选项 B：`machine.uninstall` 和 `account.delete` 同时删冷备（备份在别的机器上时给出路径提示）。
- 选项 C：B + 冷备里去掉令牌表，保留期缩到 7 天。
- **推荐 C。** 理由：令牌没有恢复价值（换机重新登录即可），去掉后冷备泄露的后果小很多；7 天够覆盖误删。

### 5-3 要不要做「删除我和我的数据」（账号注销）？

- 选项 A：不做，隐私页写「发邮件」。
- 选项 B：做自助版：Core 侧 `account.delete`（设备、令牌、记忆、材料、分享、连接器凭据、本机冷备、中继 unclaim），另给一个官方云的用户数据清除申请入口。
- 选项 C：B + 官方云（备用服务器）里按 owner 一键清除。
- **推荐 B 先做 Core 侧，C 作为官方云上线前的承诺。** 理由：Core 是每人一个，侧重数据在用户自己机器上，B 的范围明确、可测；官方云要不要承诺删除要先定合规口径（§5-4）。

### 5-4 官方云数据删除承诺与隐私页表述

- 选项 A：保持「发邮件」，保留期保持隐私页现在的口径（「执行额度限制所需的最短时间」）。
- 选项 B：定下期限（建议 30 天内删除、备份 60 天内滚出）并写进隐私页。
- 选项 C：不承诺期限，但加自助入口。
- **推荐 B。** 理由：期限先定，实现可以后补；隐私页现在写的是「执行额度限制所需的最短时间」，定下具体天数后直接替换这句口径。

### 5-5 是否部署带 `/unclaim` 的 familiar-relay，并对现存测试遗留调一次？

- 选项 A：不部署。
- 选项 B：下次发 familiar-relay 时一并部署，随后对 `6vzblxwkoxxmb5yh` 调一次。
- **推荐 B。** 理由：代码已在 main，部署风险小；不部署会让「从服务器上卸载」永远报 404。**部署线上中继必须由你点头**。

### 5-6 本机核卸载入口

- Mac：设置页加「移除本机服务与数据」，还是只写文档？
- Windows：NSIS 卸载加「同时删除我的数据」勾选，还是保持保留数据？
- **推荐 Mac 加入口；Windows 加勾选，默认不勾。** 理由：Mac 用户拖进废纸篓是主流做法，不给入口 Core 就一直在跑；Windows 默认保留数据与「卸载只是换版本」的习惯一致，勾选让想删干净的人有路。

### 5-7 solo 核默认自注册官方中继，要不要首次明示 / 默认关？

- 选项 A：保持默认开，不提示。
- 选项 B：默认开，首次打开明示一句并给开关。
- 选项 C：默认关，用户第一次要用手机连时再开。
- **推荐 B。** 理由：C 会损害「装完手机就能连」的主路径；A 是隐私意外。B 代价是一屏文案。

### 5-8 新装是否默认接管其他 AI 工具会话（Windows）？

- 选项 A：现状；B：首次弹同意；C：默认关。
- **推荐 B。** 理由：接管内容是用户的私密工作内容，应让用户点头。

### 5-9 Android 签名身份管理与 Mac 公证

- 现在的签名私钥只有构建机上一份文件。是否：A 保持；B 备份并记录指纹、发版前核对；C 换成正式 release keystore（现有用户需一次卸载重装，会丢本机偏好，Core 里数据不丢）。另：是否做 Mac 公证 / Windows 代码签名。
- **推荐 B 立刻做；C 与公证、Windows 签名排在其后。** 理由：丢了这把 key 的代价是所有老用户被迫重装，而 B 几乎零成本。

---

## 6. 复验清单

只给命令 / 步骤；**凡需要在真机、办公网测试机、备用服务器 上执行的都没有做，也不应由本次调查执行。**

| 对应问题 | 步骤 | 预期（若调查结论成立） |
|---|---|---|
| 5 | `curl -s -o /dev/null -w "%{http_code}\n" -X POST https://relay.yoliyoli.uk/unclaim -d '{}'` | `404` |
| 5 | `cd relay && npx wrangler@4 deployments list --name familiar-relay` | 最近的代码版本 `63e68e5a`（2026-11-08） |
| 前提 | `rg -n "uninstall" core/src/pam/cli.py core/scripts/install_core.sh` | 无匹配 |
| 前提 | `curl -fsSL https://familiar.yoliyoli.uk/install \| shasum -a 256` 对照 `shasum -a 256 core/scripts/install_core.sh` | 相同（本次探测：`e5988492…c96`） |
| 线上版本 | `curl -s https://familiar.yoliyoli.uk/v1/health` | `core_version.version=0.3.9.73` |
| 2 / 4 | 看 `OwnMachine.tsx:23,165`：`customEntry()` 为空时不渲染「卸载」 | 与代码一致 |
| 1 | `rg -n "logout" core/src/pam/entry/rpc.py core/src/pam/identity/auth.py` | 无退出登录 RPC |
| 3 / 4 | **Mac（需要一台测试用 Mac，用户同意后）**：装 solo → `launchctl print gui/$(id -u)/uk.yoliyoli.pam-solo` → 把 `Familiar.app` 拖进废纸篓 → `pgrep -fl 'pam.cli'`、`curl -s http://127.0.0.1:18820/v1/health`、`ls ~/.pam-solo`、`ls ~/Library/LaunchAgents/uk.yoliyoli*` | Core 仍在、plist 仍在；重启后 `launchctl print` 报失败码，`pam-core.log` 里反复报找不到 `run-core` |
| 11 | **Mac**：点「重置这台 Mac 上的设置」→ 退出重开 → `defaults read <bundle id> own_machine_adopted` | 键仍在，App 仍尝试连原机器 |
| 13 | **Windows（办公网测试机，需用户同意）**：装 → 记 `reg query HKCU\Software\Classes\familiar` 与两个 Run 值 → 卸载 → 再查 | 协议键、Run 值消失；`tasklist` 无 keeper / `pam.cli`；`.pam-solo`、`%APPDATA%\Familiar` 仍在 |
| 8 | **Android（测试机，需用户同意）**：配对无线调试 → 卸载 → `adb shell settings get global adb_wifi_enabled` | 值仍为 `1` |
| 6 | **测试服务器**：装 → `machine.uninstall` → `ls ~/pam-own ~/.local/bin/uv ~/.config/systemd/user/` ，`systemctl --user is-enabled pam-core-own.service` | 代码目录、uv、单元文件仍在（enabled 状态取决于是否 disable） |

---

## 7. 图

### 7.1 安装（首次打开分流）

```mermaid
sequenceDiagram
    autonumber
    actor U as 用户
    participant C as 客户端（Web / Android / Mac / Windows）
    participant R as 中继 relay.yoliyoli.uk
    participant S as 服务器或本机 Core
    U->>C: 打开 Familiar
    C-->>U: 分流页（连已有 / 装在这台 / 用我自己的机器 / 分享口令）
    alt 用我自己的机器
        C->>R: POST /join → J-xxxxxxxx（30 分钟）
        C-->>U: 一条 curl | bash 命令（或 SSH 代装 / AI 助手提示词）
        U->>S: 执行 install_core.sh --join J --background
        S->>S: 检查点 install.state，取包校验，写 systemd 单元，linger
        S->>R: /register 认领 host_id，令牌写 secrets/relay.token
        C->>R: GET /wait?code= 等 Core 上线
        C->>S: claim 首次登录（owner）
    else 装在这台 Mac / Windows（solo）
        C->>S: 起本机核（launchd 或 keeper），数据在 .pam-solo，端口 18820
        S->>R: 默认自注册（用户未被询问）
        C->>S: 本机回环登录，令牌进钥匙串 / DPAPI
    else 连已有
        C->>S: 经 URL 或 relay/h/host_id 登录，生成设备行
    end
    opt Android 首次
        C-->>U: 权限引导页，含无线调试配对
        C->>C: 配对成功后 pm grant 开齐清单里的权限
    end
```

### 7.2 删除：谁能走到、留下什么

```mermaid
stateDiagram-v2
    [*] --> 已安装
    state 已安装 {
        [*] --> 客户端在用
        客户端在用 --> 本机忘记: 重置这台设备 / 清浏览器数据
        客户端在用 --> 系统卸载: 删 App
    }
    本机忘记 --> 设备行与令牌仍有效: 无注销 RPC
    系统卸载 --> 设备行与令牌仍有效
    设备行与令牌仍有效 --> 设备已移除: 在另一台设备上移除（令牌吊销，行软删）
    已安装 --> 服务器已卸载: machine.uninstall（owner，输入服务器名）
    服务器已卸载 --> 中继认领残留: 线上无 /unclaim → 404
    服务器已卸载 --> 代码与uv与单元残留
    state 本机核残留 {
        Mac废纸篓: Mac 拖进废纸篓：launchd、数据、钥匙串、TCC 仍在
        Win卸载: Windows 卸载：清开机项与进程，留 .pam-solo 与 %APPDATA%\Familiar
    }
    已安装 --> 本机核残留
    设备已移除 --> [*]
    服务器已卸载 --> [*]
```

### 7.3 `machine.uninstall` 流程

```mermaid
sequenceDiagram
    autonumber
    actor U as owner
    participant W as Web / Android 页面
    participant K as Core
    participant R as 中继
    participant H as 脱离的 helper 进程
    U->>W: 设置 › 用我自己的机器 › 从服务器上卸载
    W->>K: machine.uninstall_info（取服务器名）
    U->>W: 输入服务器名（区分大小写）
    W->>K: machine.uninstall {confirm, confirm_name}
    K->>R: POST /unclaim {host_id, token}
    R-->>K: 200 released / 404 线上现状（无此端点）
    K->>H: spawn_cleanup（systemd / launchd / kill → 删数据目录）
    K-->>W: {ok, relay: released|none|原因}
    H->>H: 停服务，rm -rf 数据目录
    Note over H: 代码目录、uv、linger、单元文件、冷备、/tmp 脚本不动
```

---

## 8. 未覆盖与说明

- **没做**：真机 / 办公网测试机 / 备用服务器 上的任何安装 / 卸载 / 清数据；Apple、阿里云、Cloudflare 后台操作；中继、分享中继的写操作。
- **推断项**（上表标 **[推断]**）：Mac 拖进废纸篓后的 launchd 行为；`own_machine_adopted` 重启后的行为；solo 用户界面入口是否可达 `machine.uninstall`；Android 卸载后无线调试开关与配对记录；`machine.uninstall` 后 systemd 单元是否仍 enabled；helper 失败时数据目录半删。
- **读过但没展开**：`docs/design/forget-cascade.md`、`first-run.md`、`storage.md`、`ota-sync.md`、`ios-release.md` 全文；`macos/Sources/PamMac/OwnMachine*.swift` 的 UI 分支；Windows `deep-link.ts`、`login-item.ts` 细节。
- 现有的账号与数据矩阵见 `docs/design/account-data.md`；首次使用设计见 `docs/design/onboarding.md`；本文是它们之上的「安装 / 删除」横切面，不重复其中 Core、Web、Android、Mac 状态在移除、切换、重置时的明细。
