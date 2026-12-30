; Familiar 安装程序的补充（package.json build.nsis.include，electron-builder 模板 templates/nsis 的几个钩子）。文件要存成带 BOM 的 UTF-8，makensis 才按 UTF-8 读中文。

; 卸载项里显示完整版本（0.3.9.47）：NSIS 的 VERSION 只能是 x.y.z。scripts/build_win.mjs 每次构建写 display-version.nsh；没走它（开发时）就用 VERSION
!include /NONFATAL "display-version.nsh"
!define /ifndef FAMILIAR_DISPLAY_VERSION "${VERSION}"

; 构建变体（scripts/build_win.mjs 按 ops/variants.json 写 variant.nsh）：数据目录、本机核端口、协议、更新缓存目录；没写就是正式版的值
!include /NONFATAL "variant.nsh"
!define /ifndef FAMILIAR_DATA_DIR ".pam-solo"
!define /ifndef FAMILIAR_PORT "18820"
!define /ifndef FAMILIAR_PROTOCOL "familiar"
!define /ifndef FAMILIAR_UPDATER_DIR "familiar-windows-updater"

; electron-builder 在 addLangs 后调用这个钩子，只登记当前安装包启用的语言。
!macro customHeader
  !ifdef LANG_ENGLISH
    LangString familiarInstallerBusy ${LANG_ENGLISH} "Another Familiar installer is still running (an automatic update may be stuck), so this one cannot continue. Open it again in a minute or two; if it keeps happening, restart the computer and install again."
    LangString familiarCannotClose ${LANG_ENGLISH} "Familiar is running and cannot be closed, so this install cannot continue. End Familiar.exe in Task Manager (or restart the computer) and run the installer again."
  !endif
  !ifdef LANG_SIMPCHINESE
    LangString familiarInstallerBusy ${LANG_SIMPCHINESE} "上一个 Familiar 安装程序还没有退出（可能是自动更新卡住了），这次装不了。$\r$\n$\r$\n请过一两分钟再打开这个安装包；一直这样的话，重启电脑后再装。"
    LangString familiarCannotClose ${LANG_SIMPCHINESE} "Familiar 正在运行，而且关不掉，这次装不了。$\r$\n$\r$\n请在任务管理器里结束 Familiar.exe（或者重启电脑）再装一次。"
  !endif
!macroend

; 现场取证：安装器自己这一趟干了什么写到 $TEMP\familiar-setup.log（模板里的 ${LogSet} 要 makensis 开了 NSIS_CONFIG_LOG 才有内容，
; electron-builder 那份没有开，所以壳的这次安装事后没有可看的痕迹）。追加写、失败就跳过，绝不影响安装本身。
!macro familiar_log text
  Push $9
  FileOpen $9 "$TEMP\familiar-setup.log" a
  ${If} $9 != ""
    FileSeek $9 0 END
    FileWrite $9 "${text}$\r$\n"
    FileClose $9
  ${EndIf}
  Pop $9
!macroend

; 已有 Familiar 安装程序在跑（互斥量名 = APP_GUID）时，模板 allowOnlyOneInstallerInstance.nsh 找得到它的窗口就把窗口提到前面、找不到就直接退出，
; 双击安装包没有任何反应（11-12 实机：自动更新的静默安装器退不掉，之后双击哪个安装包都这样，见 status verify-win-fresh-1630 §3）。
; 这里先查：静默安装（/S，含 App 内自动更新、企业分发）**不看窗口**——卡住的那只安装器窗口找得到、看不见都有可能，
; 一旦「找到窗口就放行」，后面模板那句 MessageBox（/S 下没人点）和没有 SetErrorLevel 的 Abort 就变成 rc=2、零落盘、无提示；
; GUI 也只在窗口**看得见**（IsWindowVisible）时才算「用户眼前已经有一个安装器」，这时把它提到前面、自己退出；
; 看不见的（卡在后台收尾的那只）只等 10 秒，还在就说清原因再退出。所有退出都自设退出码，不用 NSIS 默认的 2。
!macro preInit
  !ifndef BUILD_UNINSTALLER
    StrCpy $R9 0
    familiar_wait_installer:
      System::Call 'kernel32::OpenMutex(i 0x00100000, i 0, t "${APP_GUID}") p .R8'
      StrCmp $R8 0 familiar_installer_free
      System::Call 'kernel32::CloseHandle(p R8)'
      ; 静默安装：不判断窗口，直接说清原因退出（退出码 3 = 上一个安装器还没退）
      ${If} ${Silent}
        !insertmacro familiar_log "busy(silent): 互斥量 ${APP_GUID} 还在，直接退出（不看窗口）"
        SetErrorLevel 3
        Quit
      ${EndIf}
      ; GUI：只看看得见的窗口。看得见 = 用户眼前已经有一个安装器，把它提到前面就行，这一个退出
      FindWindow $R7 "#32770" "$(^SetupCaption)"
      StrCmp $R7 0 familiar_installer_wait
      System::Call 'user32::IsWindowVisible(p R7) i .R6'
      StrCmp $R6 0 familiar_installer_wait
      System::Call 'user32::ShowWindow(p R7, i 9)'  ; SW_RESTORE：最小化的那只也提出来
      System::Call 'user32::SetForegroundWindow(p R7)'
      !insertmacro familiar_log "busy(gui): 已有安装器窗口在前面，本次退出"
      SetErrorLevel 3
      Quit
    familiar_installer_wait:
      IntOp $R9 $R9 + 1
      IntCmp $R9 20 familiar_installer_busy 0 familiar_installer_busy
      Sleep 500
      Goto familiar_wait_installer
    familiar_installer_busy:
      !insertmacro familiar_log "busy: 等了 10 秒互斥量还在，提示后退出"
      MessageBox MB_OK|MB_ICONEXCLAMATION "$(familiarInstallerBusy)" /SD IDOK
      SetErrorLevel 3
      Quit
    familiar_installer_free:
    ; 干净机器（HKCU/HKLM 都没有 InstallLocation）时，模板 multiUser.nsh 的 initMultiUser 会走
    ; setInstallModePerUser 的「没有既有安装」分支：System::Store S → SHELL32::SHGetKnownFolderPath
    ; → 解引用 → System::Store L。12-14 sunny 实测这条分支在真机上直接崩：进程 0xC0000005，
    ; 出错模块 System.dll（$PLUGINSDIR 里那个）偏移 0x1581，没到 installSection、零落盘、无提示；
    ; 同一个包只要有既有安装（读注册表那条分支）就 30 s 装完 rc=0，/allusers 跳过这条分支也 rc=0。
    ; 所以这里先把默认安装目录按模板自己算出来的值（%LOCALAPPDATA%\Programs\<APP_FILENAME>）写进
    ; InstallLocation：initMultiUser 于是走读注册表那一条，$INSTDIR 结果与原来一致，/D 仍然最后覆盖，
    ; 之后 registryAddInstallInfo 会再用真实 $INSTDIR 覆写这个值。
    ; 注册表按 64 位视图读：模板的 check64BitAndSetRegView 排在 preInit 之后，这里先自己设一次，
    ; 否则读的是 WOW6432Node 那一份，InstallLocation 明明写了也读不到（干净机器又走回崩掉的那条分支）。
    SetRegView 64
    ClearErrors
    ReadRegStr $R6 HKCU "${INSTALL_REGISTRY_KEY}" InstallLocation
    ; 旧键正向确认：InstallLocation 指着的目录里得有主程序。换盘符、手工删过、上一版卸载残留都会留下一个空目录的键，
    ; 模板 initMultiUser 拿它当「有既有安装」→ $INSTDIR 定到空目录，装完开始菜单指向一个不存在的 exe。
    ${If} $R6 != ""
    ${AndIfNot} ${FileExists} "$R6\${APP_EXECUTABLE_FILENAME}"
      !insertmacro familiar_log "registry: HKCU InstallLocation=$R6 下没有 ${APP_EXECUTABLE_FILENAME}，清掉旧键"
      DeleteRegKey HKCU "${INSTALL_REGISTRY_KEY}"
      StrCpy $R6 ""
    ${EndIf}
    ReadRegStr $R5 HKLM "${INSTALL_REGISTRY_KEY}" InstallLocation
    ${If} $R5 != ""
    ${AndIfNot} ${FileExists} "$R5\${APP_EXECUTABLE_FILENAME}"
      ; perMachine=false 的安装不读 HKLM，残留只会把「干净机器」判错：删不掉（没有管理员）就算了，只记一行
      !insertmacro familiar_log "registry: HKLM InstallLocation=$R5 下没有 ${APP_EXECUTABLE_FILENAME}（残留，本次按干净机器处理）"
      DeleteRegValue HKLM "${INSTALL_REGISTRY_KEY}" InstallLocation
      StrCpy $R5 ""
    ${EndIf}
    ${If} $R6 == ""
    ${AndIf} $R5 == ""
      WriteRegStr HKCU "${INSTALL_REGISTRY_KEY}" InstallLocation "$LOCALAPPDATA\Programs\${APP_FILENAME}"
      !insertmacro familiar_log "registry: 干净机器，先写默认 InstallLocation（绕开 System.dll 崩的那条分支）"
    ${EndIf}
  !endif
!macroend

; 只装给当前用户（perMachine false）：向导里不出「为所有用户 / 仅为我」那一页，选了所有用户要管理员权限、装进 Program Files
!macro customInstallMode
  StrCpy $isForceCurrentInstall "1"
!macroend

; 升级时模板先跑旧版卸载程序（installUtil.nsh 的 handleUninstallResult + ExecWait，最多重试 5 次）。
; 旧卸载器只要返回非 0——最常见是它自己的原子改名被占用或残留文件卡住（un.atomicRMDir 任一失败即 Abort）——
; 模板就会 MessageBox MB_OK|MB_ICONEXCLAMATION "$(uninstallFailed): $R0"，**而这一处没写 /SD**。
; 静默安装（/S，包括 App 内自动更新调起的 `--updated /S --force-run`）下这个框照样会被创建：
; 没有可见窗口、没人点，安装器就永远停在那里——不写文件、不退出、CPU 不再增长。
; 11-26 Sunny 实测：跑满 7 分钟、无子进程、$INSTDIR 从未创建、注册表 DisplayVersion 一直停在旧版；
; 把 %TEMP% 里那次解出的 old-uninstaller.exe 手工跑一遍确认它每次都返回非 0。
; 定义下面两个宏就把模板那段整段接管（installUtil.nsh:112-121 命中自定义宏后直接 Return）：
; 旧版没卸干净不算致命——紧接着 installSection 会直接覆盖写文件，覆盖完就是新版；
; 多留几个旧文件只是占空间，比"用户点更新之后毫无反应、永远装不上"好得多。真正的失败仍由后面的
; 文件写入阶段暴露（那时才有明确错误）。
!ifndef BUILD_UNINSTALLER
  !macro customUnInstallCheck
    ${if} $R0 != 0
      ${If} $LANGUAGE == 2052
        DetailPrint "旧版卸载程序返回 $R0，跳过清理继续覆盖安装"
      ${Else}
        DetailPrint "The previous uninstaller returned $R0. Skipping cleanup and continuing the upgrade."
      ${EndIf}
      StrCpy $R0 0
    ${endif}
    SetErrorLevel 0
  !macroend
  !macro customUnInstallCheckCurrentUser
    ${if} $R0 != 0
      ${If} $LANGUAGE == 2052
        DetailPrint "旧版卸载程序返回 $R0，跳过清理继续覆盖安装"
      ${Else}
        DetailPrint "The previous uninstaller returned $R0. Skipping cleanup and continuing the upgrade."
      ${EndIf}
      StrCpy $R0 0
    ${endif}
    SetErrorLevel 0
  !macroend
!endif

; 那一页是跳过的（pre 里 Abort），但仍排在选目录页前面，选目录页的「上一步」可点，点了往回跳过它就到了第一页之前，安装程序直接退出。
; 选目录页每次显示和改目录时 NSIS 都调 .onVerifyInstDir，在这里把「上一步」（外框控件 3）置灰。
!ifndef BUILD_UNINSTALLER
  Function .onVerifyInstDir
    Push $0
    GetDlgItem $0 $HWNDPARENT 3
    EnableWindow $0 0
    Pop $0
  FunctionEnd
!endif

; 本机核看护也是 Familiar.exe（Node 模式跑 core-keeper.js，没有窗口）：模板的 _CHECK_APP_RUNNING 按进程名找，只开着看护时也会弹「Familiar 正在运行」。
; 先不声不响结束看护（只认命令行里的 core-keeper.js，本机核不停），再处理壳自己；看护在 customInstall 里重新起。
; 不再转调模板的 _CHECK_APP_RUNNING：它拿 tasklist 当「在不在跑」的判据，而 Windows 会把「已经退出、进程对象还被钉住」的
; 进程留在进程表里（12-14 sunny 实测 pid 45908：Win32_Process 里 ThreadCount=0、HandleCount=0、CommandLine 空，
; taskkill /F 和 TerminateProcess 都 Access denied，只有重启能清掉）。这种僵尸 tasklist 永远看得见、taskkill 永远杀不掉，
; 于是走到 appCannotBeClosed 那句 MessageBox(/SD IDCANCEL) → Quit；NSIS 对「没有 SetErrorLevel 的 Quit」给退出码 2，
; 静默安装（/S 与企业分发）侧就是「rc=2、零落盘、无提示、无日志」。
; 关键区分（12-14 实测确认，不是「无既有安装」分支的问题）：升级包和全新安装走的是同一条 CHECK_APP_RUNNING，
; 差别只在当时进程表里有没有这只僵尸——12:55 那次升级跑在它出现（13:09）之前，所以升级 0、之后每一轮全新装都是 2。
; 因此这里自己判定：杀得掉的都杀掉，只有「还有线程」的 Familiar.exe 才算真的在跑；零线程僵尸直接放行，让安装继续覆盖。
; 真有一只关不掉的活进程时也不再用 rc=2 悄悄退出：给出可见原因 + SetErrorLevel 4，非静默还能重试。
; 定义了 customCheckAppRunning 模板就不引 getProcessInfo.nsh、不声明 $pid，_CHECK_APP_RUNNING 要用，这里补上
!include "getProcessInfo.nsh"
Var pid
!macro customCheckAppRunning
  ${GetProcessInfo} 0 $pid $R1 $R2 $R3 $R4
  ; 这里不能再用模板的 _CHECK_APP_RUNNING：它拿 tasklist 当「在不在跑」的判据，而 Windows 会把
  ; 「已经退出、进程对象还被别人钉住」的进程留在进程表里（12-14 sunny 实测 pid 45908：ThreadCount=0、
  ; HandleCount=0、taskkill /F 和 TerminateProcess 都 Access denied，只有重启能清）。僵尸 tasklist 永远
  ; 看得见、taskkill 永远杀不掉 → 模板走到 appCannotBeClosed 的 MessageBox(/SD IDCANCEL) → Quit，
  ; NSIS 给这种没 SetErrorLevel 的 Quit 返回 2，静默安装侧就是「rc=2、零落盘、无提示」。
  ; 判据改成「还有线程才算真的在跑」：零线程僵尸放行，让安装继续覆盖。
  ; 每轮只起一个 PowerShell（-NoProfile -NonInteractive，无 UI、短命），三轮封顶 ≈ 10 s；
  ; nsExec::Exec 是阻塞版、没有 /TIMEOUT，靠轮数上限兜住，不会像 ExecShell 那样无限等 UI。
  StrCpy $R8 0
  familiar_close_app:
    IntOp $R8 $R8 + 1
    nsExec::Exec `powershell.exe -NoProfile -NonInteractive -Command "$$p=$pid; Get-CimInstance Win32_Process | Where-Object { $$_.Name -eq '${APP_EXECUTABLE_FILENAME}' -and $$_.ProcessId -ne $$p } | ForEach-Object { Stop-Process -Id $$_.ProcessId -Force -ErrorAction SilentlyContinue }; Start-Sleep -Milliseconds 700; if (@(Get-CimInstance Win32_Process | Where-Object { $$_.Name -eq '${APP_EXECUTABLE_FILENAME}' -and $$_.ProcessId -ne $$p -and $$_.ThreadCount -gt 0 }).Count -gt 0) { exit 1 } else { exit 0 }"`
    Pop $0
    StrCmp $0 "1" 0 familiar_app_closed
    !insertmacro familiar_log "app: 第 $R8 轮还有带线程的 Familiar 进程没关掉"
    ${If} $LANGUAGE == 2052
      DetailPrint "还有 Familiar 进程没关掉（第 $R8 轮）"
    ${Else}
      DetailPrint "Familiar processes are still running (attempt $R8)."
    ${EndIf}
    IntCmp $R8 3 familiar_close_app familiar_app_blocked familiar_app_blocked
  familiar_app_blocked:
    !insertmacro familiar_log "app: 三轮都关不掉，提示后退出（rc=4）"
    MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "$(familiarCannotClose)" /SD IDCANCEL IDRETRY familiar_close_app
    SetErrorLevel 4
    Quit
  familiar_app_closed:
!macroend

!macro customInstall
  ; BUG-36 / BUG-13：装完不带参数启动直接崩 0x80000003（WER 里 Sig[3] 是缺 AppContainer 授权那一条）。
  ; Electron / Chromium 的渲染进程跑在 AppContainer 里，它要能**读和执行**安装目录；装到用户目录下的一层
  ; （%LOCALAPPDATA%\Programs\…，或从打印/临时位置挪过来的目录）时继承下来的 ACL 常常只给了「当前用户 + 管理员」，
  ; 「所有受限应用包」（S-1-15-2-1 = ALL APPLICATION PACKAGES）读不了程序本体，进程起在第一行就断点退出。
  ; 这里补一条继承式 RX（只加读和执行，不加写）：不加 --no-sandbox 绕，也不在 boot.ts 里假装捕获这个崩溃。
  nsExec::ExecToStack 'icacls "$INSTDIR" /grant *S-1-15-2-1:(OI)(CI)RX'
  Pop $0   ; rc（0 = 加上了）
  Pop $9   ; icacls 的输出丢掉，只留一行日志（$9 后面 FileOpen 会覆盖，$0/$1 后面 ${GetTime} 会用）
  !insertmacro familiar_log "acl: icacls rc=$0 on $INSTDIR（S-1-15-2-1 读+执行，继承）"
  ; W5：之前用管理员权限装过 / 操作过时，%USERPROFILE%\.pam-solo（及 keys\noise.key、secrets、design\policies）的属主
  ; 会变成 BUILTIN\Administrators、缺当前桌面用户的权限，普通账号起本机核读密钥直接 PermissionError: [WinError 5] 拒绝访问 秒退。
  ; 只对**已存在**的数据目录补当前用户完全控制（继承 + 递归；/C 单文件错也继续），只改 ACL——不删除、不覆盖任何密钥或数据库。
  ${If} ${FileExists} "$PROFILE\${FAMILIAR_DATA_DIR}"
    ExpandEnvStrings $R6 "%USERNAME%"
    nsExec::ExecToStack 'icacls "$PROFILE\${FAMILIAR_DATA_DIR}" /grant "$R6:(OI)(CI)F" /T /C'
    Pop $0   ; rc（0 = 补上了）
    Pop $9   ; icacls 输出丢掉，只留一行日志
    !insertmacro familiar_log "acl: data dir icacls rc=$0 on $PROFILE\${FAMILIAR_DATA_DIR}（当前用户完全控制，只补权限不动数据）"
  ${EndIf}
  WriteRegStr SHELL_CONTEXT "${UNINSTALL_REGISTRY_KEY}" "DisplayVersion" "${FAMILIAR_DISPLAY_VERSION}"
  ; 清除自有安装目录内可执行文件与核心二进制的 Zone.Identifier（MotW）备用数据流（不动外部 .lnk）：
  ; 首次浏览器下载的文件带 ZoneId=3，后续覆盖安装时 NTFS CREATE_ALWAYS 会保留旧文件的 ADS，
  ; 导致未签名可执行文件经 ShellExecute 启动时弹 #32770 安全警告。
  ; 必须调 Win32 DeleteFile 删 ":Zone.Identifier" 流（NSIS 内置 Delete 不认 ADS 语法）；流不存在时返回 0 无副作用、零子进程。
  StrCpy $R7 0
  System::Call 'kernel32::DeleteFile(t "$INSTDIR\${APP_EXECUTABLE_FILENAME}:Zone.Identifier") i .r0'
  ${If} $0 != 0
    IntOp $R7 $R7 + 1
  ${EndIf}
  System::Call 'kernel32::DeleteFile(t "$INSTDIR\${UNINSTALL_FILENAME}:Zone.Identifier") i .r0'
  ${If} $0 != 0
    IntOp $R7 $R7 + 1
  ${EndIf}
  System::Call 'kernel32::DeleteFile(t "$INSTDIR\ffmpeg.dll:Zone.Identifier") i .r0'
  ${If} $0 != 0
    IntOp $R7 $R7 + 1
  ${EndIf}
  System::Call 'kernel32::DeleteFile(t "$INSTDIR\resources\Core\bin\uv.exe:Zone.Identifier") i .r0'
  ${If} $0 != 0
    IntOp $R7 $R7 + 1
  ${EndIf}
  !insertmacro familiar_log "motw: Zone.Identifier removed=$R7/4"
  ; 装完自证：卸载项写完（=文件/快捷方式/注册表都已完成）后落一行 `install-ok.txt` 到 $INSTDIR，
  ; 验收脚本和 App 内自动更新看这个文件判断"装完了"，不用靠"进程有没有退出 / 退出码是多少"去猜。
  ; 先写它再拉看护：万一后面拉起外部程序又被卡住，至少"装完了"这件事已经落盘。
  ${GetTime} "" "L" $0 $1 $2 $3 $4 $5 $6
  FileOpen $9 "$INSTDIR\install-ok.txt" w
  ${If} $9 != ""
    FileWrite $9 "Familiar ${FAMILIAR_DISPLAY_VERSION}$\r$\n"
    ; ${GetTime} "" "L" 的输出顺序：$0=日 $1=月 $2=年 $3=星期几 $4=时 $5=分 $6=秒
    FileWrite $9 "when=$2-$1-$0 $4:$5:$6 ($3)$\r$\n"
    FileWrite $9 "instdir=$INSTDIR$\r$\n"
    FileClose $9
    !insertmacro familiar_log "install-ok: ${FAMILIAR_DISPLAY_VERSION} → $INSTDIR"
  ${EndIf}
  ; 用过「在这台电脑上运行」（看护登记过登录自启）就把看护起回来，不等用户再打开 Familiar；新看护把旧代码的本机核换成这一版（core-keeper.ts）
  ; 这里必须用 Exec（CreateProcess），不能用 ExecShell（ShellExecuteEx）：后者要过 shell 的
  ; 附件/区域检查，目标一旦被判定为"下载来的文件"就会弹一个 #32770「打开文件 - 安全警告」，
  ; 在静默安装（/S、App 内自动更新、无交互会话）里这个框看不见、没人点，安装器就卡在 ShellExecuteEx 里不退。
  ; 12-14 sunny 真机：payload/注册表/快捷方式全部完成，进程却 22 分钟不退出（threads=5、无子进程、
  ; $PLUGINSDIR 的 app-64.7z + old-uninstaller.exe + 7z-out 都没清），只能 taskkill；重启后同一包又复现。
  ; Exec 不经过 shell，没有区域检查、没有任何 UI，拉起即返回，安装器照常走到 Quit。
  ${If} ${FileExists} "$APPDATA\${PRODUCT_NAME}\core_keeper_login_set"
    SetOutPath $INSTDIR
    Exec '"$INSTDIR\${APP_EXECUTABLE_FILENAME}" --core-keeper'
  ${EndIf}
  ; 静默更新 / 强制自启（--updated /S --force-run 或 /S --force-run）：
  ; 模板 installSection.nsh 在 customInstall 之后调 doStartApp → StdUtils.ExecShellAsUser 打开 .lnk，经 COM/ShellExecute 走附件区域检查，
  ; 遇到未签名且残留 Zone.Identifier 的主程序在 /S + HideWindow 下弹出不可见 #32770 安全警告而永久挂起。
  ; 普通非提权安装直接用 Exec（CreateProcessW）拉起主程序并检查 Errors；若用户手动「以管理员身份运行」（UAC_IsAdmin），
  ; 在上面已清除主程序 Zone.Identifier 后改走 StdUtils.ExecShellAsUser 直接传 exe 路径降权拉起，避免继承管理员令牌把 .pam-solo 属主写成 Administrators。
  ; 最终按成功/失败设退出码（0 / 1）并 Quit（清理 $PLUGINSDIR，跳过后面的 StdUtils.ExecShellAsUser）；不带 --force-run 的纯 /S 静默安装不进此分支。
  ${If} ${Silent}
  ${AndIf} ${isForceRun}
    HideWindow
    SetOutPath $INSTDIR
    ${If} ${isUpdated}
      StrCpy $1 "--updated"
    ${Else}
      StrCpy $1 ""
    ${EndIf}
    ${If} ${UAC_IsAdmin}
      ${StdUtils.ExecShellAsUser} $0 "$INSTDIR\${APP_EXECUTABLE_FILENAME}" "open" "$1"
      ${If} $0 == "ok"
        !insertmacro familiar_log "launch(silent): ExecShellAsUser($0) $INSTDIR\${APP_EXECUTABLE_FILENAME} $1"
        SetErrorLevel 0
      ${Else}
        !insertmacro familiar_log "launch(silent): ExecShellAsUser failed($0) $INSTDIR\${APP_EXECUTABLE_FILENAME} $1"
        SetErrorLevel 1
      ${EndIf}
    ${Else}
      ClearErrors
      ${If} $1 != ""
        Exec '"$INSTDIR\${APP_EXECUTABLE_FILENAME}" $1'
      ${Else}
        Exec '"$INSTDIR\${APP_EXECUTABLE_FILENAME}"'
      ${EndIf}
      ${If} ${Errors}
        !insertmacro familiar_log "launch(silent): Exec failed $INSTDIR\${APP_EXECUTABLE_FILENAME} $1"
        SetErrorLevel 1
      ${Else}
        !insertmacro familiar_log "launch(silent): Exec $INSTDIR\${APP_EXECUTABLE_FILENAME} $1"
        SetErrorLevel 0
      ${EndIf}
    ${EndIf}
    Quit
  ${EndIf}
!macroend

; 卸载向导里的「同时删除我的数据」：欢迎页后面一页，一个勾选框，默认不勾（不勾 = 只删程序，聊天、记忆、设置、登录都留着，重装回来还是原来的 Familiar；
; 升级时旧版的卸载程序是静默的，没有向导页，永远不删数据）。勾上 = 再删本机核数据目录 %USERPROFILE%\.pam-solo、%APPDATA%\Familiar、更新缓存 %LOCALAPPDATA%\familiar-windows-updater，
; 重装就是全新用户。静默卸载想删数据：Uninstall Familiar.exe /S --delete-app-data。删之前本机核和看护已在 customUnInstall 里结束。
!ifdef BUILD_UNINSTALLER
  !include "nsDialogs.nsh"
  Var familiarDeleteBox
  Var familiarDeleteData

  Function un.FamiliarDataPageCreate
    ; 页头的标题和副标题（控件 1037 / 1038）。这个文件在 MUI2 之前被引入，用不了 MUI_HEADER_TEXT；0xC = WM_SETTEXT
    GetDlgItem $0 $HWNDPARENT 1037
    GetDlgItem $1 $HWNDPARENT 1038
    ${If} $LANGUAGE == 2052
      SendMessage $0 0xC 0 "STR:卸载选项"
      SendMessage $1 0xC 0 "STR:只删程序，还是连数据一起删"
    ${Else}
      SendMessage $0 0xC 0 "STR:Uninstall options"
      SendMessage $1 0xC 0 "STR:Remove the program only, or the data too"
    ${EndIf}
    nsDialogs::Create 1018
    Pop $0
    ${If} $0 == error
      Abort
    ${EndIf}
    ${If} $LANGUAGE == 2052
      ${NSD_CreateCheckbox} 0 8u 100% 12u "同时删除我的数据（聊天、记忆、设置和登录）"
    ${Else}
      ${NSD_CreateCheckbox} 0 8u 100% 12u "Also delete my data (chats, memories, settings and sign-in)"
    ${EndIf}
    Pop $familiarDeleteBox
    nsDialogs::Show
  FunctionEnd

  Function un.FamiliarDataPageLeave
    ${NSD_GetState} $familiarDeleteBox $familiarDeleteData
  FunctionEnd

  !macro customUnWelcomePage
    !insertmacro MUI_UNPAGE_WELCOME
    UninstPage custom un.FamiliarDataPageCreate un.FamiliarDataPageLeave
  !macroend
!endif

; 真卸载（不是升级时旧版的卸载）：去掉 Familiar 首次运行登记的开机自启（main.ts setLoginItemSettings，值名 = appId），
; 连同「已登记过」的记号，重新安装后会再登记一次
!macro customUnInstall
  ${ifNot} ${isUpdated}
    DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "${APP_ID}"
    DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run" "${APP_ID}"
    Delete "$APPDATA\${PRODUCT_NAME}\login_item_set"
    ; 本机核看护的登录自启（core-keeper.ts KEEPER_LOGIN_NAME）；本机核本身和它的数据目录默认不动（向导里勾了「同时删除我的数据」才删，见下）
    DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "${APP_ID}.core"
    DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run" "${APP_ID}.core"
    Delete "$APPDATA\${PRODUCT_NAME}\core_keeper_login_set"
    ; 真卸载就把本机核的残留进程一起结束：看护（不结束它会马上把核重新拉起来）和 pam.cli serve 的本机核。
    ; 不结束的话，卸载后核还占着 18820 端口、读着已被删掉的程序文件；之后清数据重装，旧核边写边被删，数据目录删一半，装 Python 时报「找不到路径（os error 3）」（11-15 sunny 实测）。
    ; 本机核的数据目录不动；只认命令行里的 core-keeper.js / pam.cli serve，别的 Python 不碰。升级时旧版的卸载（isUpdated）不走这里：更新靠看护把旧代码的核换成新的
    nsExec::Exec `powershell.exe -NoProfile -NonInteractive -Command "Get-CimInstance Win32_Process | Where-Object { $$_.ProcessId -ne $$PID -and $$_.Name -eq '${APP_EXECUTABLE_FILENAME}' -and ($$_.CommandLine -like '*core-keeper.js*') } | ForEach-Object { Stop-Process -Id $$_.ProcessId -Force -ErrorAction SilentlyContinue }; Get-CimInstance Win32_Process | Where-Object { $$_.ProcessId -ne $$PID -and $$_.CommandLine -like '*pam.cli*serve*' -and $$_.CommandLine -like '*--port*${FAMILIAR_PORT}*' } | ForEach-Object { & taskkill.exe /PID $$_.ProcessId /T /F | Out-Null }"`
    Pop $0
    ; familiar:// 协议注册（main.ts 的 setAsDefaultProtocolClient 写在 HKCU\Software\Classes\familiar，安装程序模板不管它）：
    ; 卸载后留着，浏览器点 familiar 链接会提示找不到应用（11-15 sunny）。只在它指向这次装的 Familiar.exe 时才删，别的安装位置/别的程序注册的不碰
    ReadRegStr $0 HKCU "Software\Classes\${FAMILIAR_PROTOCOL}\shell\open\command" ""
    StrLen $1 "$INSTDIR\${APP_EXECUTABLE_FILENAME}"
    StrCpy $2 $0 $1 1
    StrCmp $2 "$INSTDIR\${APP_EXECUTABLE_FILENAME}" 0 familiar_keep_protocol
      DeleteRegKey HKCU "Software\Classes\${FAMILIAR_PROTOCOL}"
    familiar_keep_protocol:
    ; 「同时删除我的数据」：向导里勾了，或静默卸载带了 --delete-app-data。上面已经把看护和本机核结束了，不会边写边删
    ClearErrors
    ${GetParameters} $R0
    ${GetOptions} $R0 "--delete-app-data" $R1
    ${IfNot} ${Errors}
      StrCpy $familiarDeleteData 1
    ${EndIf}
    ${If} $familiarDeleteData == 1
      RMDir /r "$PROFILE\${FAMILIAR_DATA_DIR}"
      RMDir /r "$APPDATA\${PRODUCT_NAME}"
      RMDir /r "$LOCALAPPDATA\${FAMILIAR_UPDATER_DIR}"
    ${EndIf}
    ; 卸载后留下空的安装目录（11-16 sunny）：模板 un.onInit 里 SetOutPath $INSTDIR，卸载程序自己的工作目录就是安装目录，
    ; 模板里的 RMDir /r $INSTDIR 删得掉里面的文件、删不掉这个目录本身（进程正站在里面）。先把工作目录挪到 $TEMP，再删这个已经空了的目录；
    ; 不带 /r：里面还有别的东西（用户自己放的文件、删不掉的占用）就留着，不会多删
    SetOutPath $TEMP
    RMDir "$INSTDIR"
  ${endIf}
!macroend

; GUI 安装完成页（assistedInstaller.nsh）：
; 模板默认在完成页勾选运行后用 StdUtils.ExecShellAsUser 打开 .lnk，同样走 ShellExecute 附件区域检查。
; 接管 customFinishPage：非提权直接用 Exec（CreateProcessW）拉起主程序，管理员态用 StdUtils.ExecShellAsUser 直接传已清 ADS 的 exe 路径降权拉起；
; 保持 HIDE_RUN_AFTER_FINISH 语义与 MUI_PAGE_FINISH 顺序，并把 FamiliarStartApp 放在 !ifndef HIDE_RUN_AFTER_FINISH 内，确保 makensis -WX 零告警。
!ifndef BUILD_UNINSTALLER
  !macro customFinishPage
    !ifndef HIDE_RUN_AFTER_FINISH
      Function FamiliarStartApp
        SetOutPath $INSTDIR
        ${If} ${isUpdated}
          StrCpy $1 "--updated"
        ${Else}
          StrCpy $1 ""
        ${EndIf}
        ${If} ${UAC_IsAdmin}
          ${StdUtils.ExecShellAsUser} $0 "$INSTDIR\${APP_EXECUTABLE_FILENAME}" "open" "$1"
          ${If} $0 == "ok"
            !insertmacro familiar_log "launch(gui): ExecShellAsUser($0) $INSTDIR\${APP_EXECUTABLE_FILENAME} $1"
          ${Else}
            !insertmacro familiar_log "launch(gui): ExecShellAsUser failed($0) $INSTDIR\${APP_EXECUTABLE_FILENAME} $1"
          ${EndIf}
        ${Else}
          ClearErrors
          ${If} $1 != ""
            Exec '"$INSTDIR\${APP_EXECUTABLE_FILENAME}" $1'
          ${Else}
            Exec '"$INSTDIR\${APP_EXECUTABLE_FILENAME}"'
          ${EndIf}
          ${If} ${Errors}
            !insertmacro familiar_log "launch(gui): Exec failed $INSTDIR\${APP_EXECUTABLE_FILENAME} $1"
          ${Else}
            !insertmacro familiar_log "launch(gui): Exec $INSTDIR\${APP_EXECUTABLE_FILENAME} $1"
          ${EndIf}
        ${EndIf}
      FunctionEnd

      !define MUI_FINISHPAGE_RUN
      !define MUI_FINISHPAGE_RUN_FUNCTION "FamiliarStartApp"
    !endif
    !insertmacro MUI_PAGE_FINISH
  !macroend
!endif
