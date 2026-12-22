# 怎么跑（三行）：
# 1) 在一台装好 Familiar、能上网的 Windows 10/11（AMD64）上跑；手里先有一条算力链接，App 可以开着（脚本会自己冷启它）。
# 2) powershell -NoProfile -ExecutionPolicy Bypass -File .\1plusn.ps1 -ShareCode 'FAMILIAR-2222-3333-4444-5555'
# 3) 产物在 %USERPROFILE%\familiar-acceptance\<时间戳>\（截图 + summary.json + summary.txt）；每步先按提示回车，再照屏幕判定。
#
# 测什么：D3（剪贴板算力欢迎卡）/ D2（浏览器点下载后跨 origin 续接）/ D9（纯回环本机核时给「开通道」而不是画码）/ 3 步导览（含 kv 落库）。
# 设计口径：幂等（同一次运行可重跑、产物按时间戳另起一份，不覆盖旧的）；每步 try/catch 各自收口，一步失败不影响后面的步骤；
# 所有「要不要点、点对了没」的判断留给人看截图，脚本只做能给出证据的机械检查（装没装、版本、剪贴板内容、health、models.list.usable、kv 键）。
# 需要人点的部分在最后一张汇总表里标 MANUAL；判不了/前置不满足标 SKIP，并写清缺什么。
#
# 参照的实现（对不上就是真问题，别在脚本里绕过去）：
#   D3 首屏主按钮文案「安装并自动接上算力」← web/src/components/FirstOpen.tsx:258
#   D2 点下载写剪贴板 + 桌面壳续接 ← web/src/components/FirstOpen.tsx（copyForApp / stashForShell）、windows/src/bridge.ts share.pending.set
#   D9 no_reachable_entry → 页内「打开通道」← web/src/pages/Devices.tsx:515 NoEntryFix、core/src/pam/entry/nodes_rpc.py:258
#   3 步导览门禁（已连上 + models.list.usable + completed=false）← web/src/lib/onboarding.ts:7
#   导览状态落库 kv ← core/src/pam/onboarding/state.py:35-37（onboarding.answered / onboarding.completed_at）

[CmdletBinding()]
param(
    # 算力链接（脚本只做归一化，不校验通道上还有没有效——那是 share.check 的事）
    [string]$ShareCode = 'FAMILIAR-2222-3333-4444-5555',
    # 已装好的 Familiar.exe；不给就从注册表 Uninstall / 进程 / InstallLocation 里找
    [string]$FamiliarExe = '',
    # 本机核数据目录；不给就按 build-info.json 的 variant.dataDir 推 %USERPROFILE%\<dataDir>
    [string]$DataDir = '',
    # 本机核端口；不给就按 build-info.json 的 variant.port，再不行 18820
    [int]$Port = 0,
    # 下载站（D2 的 /s 页；site/public/s.html）根地址
    [string]$SiteUrl = 'https://familiar.yoliyoli.uk',
    # D3 冷启后等多久再截图
    [int]$D3WaitSec = 8,
    # 只跑其中几步：prep / d3 / d2 / d9 / tour
    [string[]]$Steps = @('prep', 'd3', 'd2', 'd9', 'tour'),
    # 无人值守：不读回车，只在需要人的地方把提示打出来（截图照拍）
    [switch]$NonInteractive,
    # D9 改过 config.toml 的话，收尾时还原（备份永远留在产物目录里）
    [switch]$RestoreD9Config,
    # 收到最后别把 App 关掉
    [switch]$KeepAppRunning
)

$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
try { chcp 65001 > $null } catch { }

$script:Stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$script:Out = Join-Path $env:USERPROFILE (Join-Path 'familiar-acceptance' $script:Stamp)
$script:Rows = New-Object 'System.Collections.ArrayList'
$script:Runtime = ''          # <安装目录>\resources\Core
$script:Exe = $FamiliarExe
$script:Python = ''
$script:Phrases = @{}         # 提前算好的路径
$script:ConfigBackup = ''
$script:Health = $null
$script:Models = $null

# ---------------------------------------------------------------- 基础工具

function Write-Head([string]$Text) {
    Write-Host ''
    Write-Host ('=' * 78) -ForegroundColor DarkGray
    Write-Host $Text -ForegroundColor Cyan
    Write-Host ('=' * 78) -ForegroundColor DarkGray
}

function Write-Ok([string]$Text) { Write-Host "  [OK]   $Text" -ForegroundColor Green }
function Write-Bad([string]$Text) { Write-Host "  [FAIL] $Text" -ForegroundColor Red }
function Write-Warn2([string]$Text) { Write-Host "  [!]    $Text" -ForegroundColor Yellow }
function Write-Info([string]$Text) { Write-Host "  $Text" }

function Add-Result([string]$Id, [string]$Name, [string]$Status, [string]$Detail) {
    [void]$script:Rows.Add([pscustomobject]@{ 项 = $Id; 内容 = $Name; 判定 = $Status; 说明 = $Detail })
    switch ($Status) {
        'PASS' { Write-Ok "$Id $Name — $Detail" }
        'FAIL' { Write-Bad "$Id $Name — $Detail" }
        'SKIP' { Write-Warn2 "$Id $Name — 跳过：$Detail" }
        default { Write-Info "$Id $Name — $Detail" }
    }
}

function Wait-Enter([string]$Prompt) {
    if ($NonInteractive) { Write-Info $Prompt; return }
    try { [void](Read-Host "$Prompt（按回车继续）") } catch { Write-Warn2 '读不到回车（不是交互会话？），继续往下跑' }
}

function Save-Screen([string]$Path) {
    try {
        Add-Type -AssemblyName System.Windows.Forms | Out-Null
        Add-Type -AssemblyName System.Drawing | Out-Null
        $vs = [System.Windows.Forms.SystemInformation]::VirtualScreen
        $bmp = New-Object System.Drawing.Bitmap -ArgumentList $vs.Width, $vs.Height
        $g = [System.Drawing.Graphics]::FromImage($bmp)
        $g.CopyFromScreen($vs.Left, $vs.Top, 0, 0, $bmp.Size)
        $bmp.Save($Path, [System.Drawing.Imaging.ImageFormat]::Png)
        $g.Dispose(); $bmp.Dispose()
        Write-Info "截图：$Path"
        return $true
    } catch {
        Write-Warn2 "截图失败（$Path）：$($_.Exception.Message)"
        return $false
    }
}

function Set-Clip([string]$Text) {
    try { Set-Clipboard -Value $Text -ErrorAction Stop; return $true } catch { }
    try {
        Add-Type -AssemblyName System.Windows.Forms | Out-Null
        [System.Windows.Forms.Clipboard]::SetText($Text)
        return $true
    } catch { return $false }
}

function Get-Clip {
    try {
        $t = Get-Clipboard -Raw -ErrorAction Stop
        if ($null -ne $t) { return [string]$t }
    } catch { }
    try {
        Add-Type -AssemblyName System.Windows.Forms | Out-Null
        return [string][System.Windows.Forms.Clipboard]::GetText()
    } catch { return '' }
}

# 与 windows/src/share-code.ts 的 shareCode 同一套归一化：前缀 FAMILIAR、四组四字符、O→0、I/L→1
function Get-ShareCode([string]$Text) {
    if ([string]::IsNullOrWhiteSpace($Text)) { return $null }
    $v = $Text
    try { $v = [System.Uri]::UnescapeDataString($v) } catch { }
    $m = [regex]::Match($v, 'FAMILIAR[\s-]*([0-9A-TV-Z]{4})[\s-]*([0-9A-TV-Z]{4})[\s-]*([0-9A-TV-Z]{4})[\s-]*([0-9A-TV-Z]{4})', 'IgnoreCase')
    if (-not $m.Success) { return $null }
    $parts = @()
    for ($i = 1; $i -le 4; $i++) {
        $parts += $m.Groups[$i].Value.ToUpper().Replace('O', '0').Replace('I', '1').Replace('L', '1')
    }
    return 'FAMILIAR-' + ($parts -join '-')
}

function Get-CoreHealth([int]$P) {
    try { return Invoke-RestMethod -Uri "http://127.0.0.1:$P/v1/health" -TimeoutSec 4 -ErrorAction Stop } catch { return $null }
}

function Wait-CoreHealth([int]$P, [int]$Seconds) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        $h = Get-CoreHealth $P
        if ($h) { return $h }
        Start-Sleep -Seconds 2
    }
    return $null
}

function Test-Url([string]$Url) {
    $r = [pscustomobject]@{ Ok = $false; Status = 0; Error = '' }
    try {
        $resp = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 8 -MaximumRedirection 3 -ErrorAction Stop
        $r.Ok = $true; $r.Status = [int]$resp.StatusCode
    } catch {
        $ex = $_.Exception
        if ($ex.Response -and $ex.Response.StatusCode) { $r.Status = [int]$ex.Response.StatusCode; $r.Ok = ($r.Status -ge 200 -and $r.Status -lt 400) }
        $r.Error = $ex.Message
    }
    return $r
}

function Find-FamiliarInstall {
    $roots = @(
        'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*',
        'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*',
        'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*'
    )
    foreach ($root in $roots) {
        try {
            $hit = Get-ItemProperty $root -ErrorAction SilentlyContinue |
                Where-Object { $_.DisplayName -and $_.DisplayName -like 'Familiar*' } |
                Select-Object -First 1
            if ($hit) { return $hit }
        } catch { }
    }
    return $null
}

function Get-CorePython([string]$Home) {
    # deps-status.json 里的 env 就是当前在用的环境名（<数据目录>\runtime\envs\<哈希>\Scripts\python.exe），core_env.py:319
    $st = Join-Path $Home 'runtime\deps-status.json'
    if (Test-Path $st) {
        try {
            $j = Get-Content $st -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($j.env) {
                $p = Join-Path $Home ("runtime\envs\" + $j.env + "\Scripts\python.exe")
                if (Test-Path $p) { return $p }
            }
        } catch { }
    }
    try {
        $c = Get-ChildItem -Path (Join-Path $Home 'runtime\envs') -Filter 'python.exe' -Recurse -ErrorAction SilentlyContinue |
            Where-Object { $_.FullName -like '*\Scripts\python.exe' } |
            Sort-Object LastWriteTime -Descending | Select-Object -First 1
        if ($c) { return $c.FullName }
    } catch { }
    return ''
}

# 用装好的那份 Python 调 pam.cli（setup status / serve 都是同一条），环境变量照壳的写法给（windows/src/local-core.ts:118）
function Invoke-PamCli {
    param([string[]]$CliArgs, [string]$Home)
    if (-not $script:Python) { return $null }
    $saved = @{}
    foreach ($k in @('PAM_HOME', 'PAM_STANDALONE', 'PYTHONUTF8', 'PYTHONPATH')) { $saved[$k] = [Environment]::GetEnvironmentVariable($k) }
    try {
        $env:PAM_HOME = $Home
        $env:PAM_STANDALONE = '1'
        $env:PYTHONUTF8 = '1'
        if ($script:Runtime) { $env:PYTHONPATH = (Join-Path $script:Runtime 'core\src') + ';' + (Join-Path $script:Runtime 'diary\src') }
        $out = & $script:Python @CliArgs 2>&1
        return [pscustomobject]@{ Code = $LASTEXITCODE; Text = ($out | Out-String).Trim() }
    } catch {
        return [pscustomobject]@{ Code = -1; Text = $_.Exception.Message }
    } finally {
        foreach ($k in $saved.Keys) { [Environment]::SetEnvironmentVariable($k, $saved[$k]) }
    }
}

# 直接读 kv（只读、WAL 下安全）；没有 python 就返回 $null，由调用方降级成人工
function Read-OnboardingKv {
    param([string]$DbPath)
    if (-not (Test-Path $DbPath)) { return $null }
    if (-not $script:Python) { return $null }
    $py = @'
import json, sqlite3, sys
db = sys.argv[1]
out = {"answered": None, "completed_at": None, "reopened_at": None, "error": None}
try:
    c = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    for key, name in (("onboarding.answered", "answered"), ("onboarding.completed_at", "completed_at"), ("onboarding.reopened_at", "reopened_at")):
        row = c.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        out[name] = row[0] if row else None
    c.close()
except Exception as e:
    out["error"] = str(e)
print(json.dumps(out, ensure_ascii=False))
'@
    try {
        $raw = & $script:Python -c $py $DbPath 2>&1 | Out-String
        return ($raw.Trim() | ConvertFrom-Json -ErrorAction Stop)
    } catch { return $null }
}

# 在 [Table] 里把 Key 改成 ValueLiteral；键不在就插在表头后面；表都不在就追加一张表
function Set-TomlKey {
    param([string]$Text, [string]$Table, [string]$Key, [string]$ValueLiteral)
    $nl = "`r`n"
    if ([string]::IsNullOrEmpty($Text)) { $Text = '' }
    $lines = New-Object 'System.Collections.Generic.List[string]'
    foreach ($l in ($Text -split "`r?`n")) { [void]$lines.Add($l) }

    $start = -1; $end = -1
    for ($i = 0; $i -lt $lines.Count; $i++) {
        $m = [regex]::Match($lines[$i], '^\s*\[([^\]]+)\]\s*$')
        if (-not $m.Success) { continue }
        $name = $m.Groups[1].Value.Trim()
        if ($start -lt 0) { if ($name -eq $Table) { $start = $i } }
        elseif ($end -lt 0) { $end = $i }
    }
    if ($start -lt 0) {
        [void]$lines.Add("[$Table]")
        [void]$lines.Add("$Key = $ValueLiteral")
        return ($lines -join $nl)
    }
    if ($end -lt 0) { $end = $lines.Count }
    $pat = '^\s*' + [regex]::Escape($Key) + '\s*='
    for ($i = $start + 1; $i -lt $end; $i++) {
        if ($lines[$i] -match $pat) { $lines[$i] = "$Key = $ValueLiteral"; return ($lines -join $nl) }
    }
    $lines.Insert($start + 1, "$Key = $ValueLiteral")
    return ($lines -join $nl)
}

function Stop-Familiar {
    try {
        $ps = Get-Process -Name 'Familiar' -ErrorAction SilentlyContinue
        if ($ps) {
            $ps | ForEach-Object { try { $_.Kill() } catch { } }
            Start-Sleep -Seconds 3
            return $true
        }
    } catch { }
    return $false
}

function Start-Familiar {
    if (-not $script:Exe -or -not (Test-Path $script:Exe)) { throw "找不到 Familiar.exe（用 -FamiliarExe 指一下）" }
    Start-Process -FilePath $script:Exe | Out-Null
}

# ---------------------------------------------------------------- 步 0：前置检查

function Step-Prep {
    Write-Head '步 0 前置检查（这台机器上 Familiar 是什么状态）'

    $userProfile = $env:USERPROFILE
    if ($userProfile -and (Test-Path $userProfile)) {
        Add-Result 'PREP-1' 'USERPROFILE 可用' 'PASS' $userProfile
    } else {
        Add-Result 'PREP-1' 'USERPROFILE 可用' 'FAIL' '读不到 $env:USERPROFILE，后面的产物目录没法放'
        return
    }

    $os = ''
    try { $os = ([System.Environment]::OSVersion.VersionString) } catch { }
    Add-Result 'PREP-2' '系统 / 架构' $(if ($env:PROCESSOR_ARCHITECTURE -eq 'AMD64') { 'PASS' } else { 'MANUAL' }) "$os / $env:PROCESSOR_ARCHITECTURE（要求 Windows 10/11 AMD64）"

    $inst = Find-FamiliarInstall
    if ($inst) {
        Add-Result 'PREP-3' 'Familiar 已装（注册表 Uninstall）' 'PASS' "$($inst.DisplayName) $($inst.DisplayVersion)"
        if (-not $script:Exe) {
            $cand = @()
            if ($inst.DisplayIcon) { $cand += ($inst.DisplayIcon -replace ',\s*\d+$', '') }
            if ($inst.InstallLocation) {
                $cand += (Join-Path $inst.InstallLocation 'Familiar.exe')
                $cand += (Join-Path $inst.InstallLocation 'resources\..\Familiar.exe')
            }
            foreach ($c in $cand) {
                if ($c -and (Test-Path $c)) { $script:Exe = (Resolve-Path $c).Path; break }
            }
        }
    } else {
        Add-Result 'PREP-3' 'Familiar 已装（注册表 Uninstall）' 'FAIL' '注册表里没有 DisplayName 以 Familiar 开头的卸载项：先把 App 装上（或这台机器不是 Windows）'
    }

    if (-not $script:Exe) {
        try {
            $p = Get-Process -Name 'Familiar' -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($p -and $p.Path) { $script:Exe = $p.Path }
        } catch { }
    }
    if ($script:Exe -and (Test-Path $script:Exe)) {
        Add-Result 'PREP-4' '可执行文件' 'PASS' $script:Exe
        $installDir = Split-Path -Parent $script:Exe
        $script:Runtime = Join-Path $installDir 'resources\Core'
        if (-not (Test-Path $script:Runtime)) { $script:Runtime = '' }
    } else {
        Add-Result 'PREP-4' '可执行文件' 'FAIL' '找不到 Familiar.exe（装过但路径不在注册表里？用 -FamiliarExe 指一下）'
    }

    # build-info.json：版本 / build / variant（数据目录、端口、协议）
    $bi = $null
    if ($script:Exe) {
        $biPath = Join-Path (Split-Path -Parent $script:Exe) 'resources\build-info.json'
        if (Test-Path $biPath) {
            try { $bi = Get-Content $biPath -Raw -Encoding UTF8 | ConvertFrom-Json } catch { }
        }
    }
    if ($bi) {
        $variant = $bi.variant
        $vport = 0
        if ($variant -and $variant.port) { $vport = [int]$variant.port }
        if ($Port -le 0) { if ($vport -gt 0) { $Port = $vport } else { $Port = 18820 } }
        if (-not $DataDir) {
            if ($variant -and $variant.dataDir) { $DataDir = Join-Path $env:USERPROFILE $variant.dataDir } else { $DataDir = Join-Path $env:USERPROFILE '.pam-solo' }
        }
        Add-Result 'PREP-5' '包内版本 / 通道' 'PASS' "version=$($bi.version) build=$($bi.build) 端口=$Port 数据目录=$DataDir 协议=$(if ($variant) { $variant.protocol } else { '-' })"
    } else {
        if ($Port -le 0) { $Port = 18820 }
        if (-not $DataDir) { $DataDir = Join-Path $env:USERPROFILE '.pam-solo' }
        Add-Result 'PREP-5' '包内版本 / 通道' 'MANUAL' "读不到 $((Join-Path (Split-Path -Parent $script:Exe) 'resources\build-info.json'))；按开发身份推定 端口=$Port 数据目录=$DataDir"
    }
    $script:Phrases['Port'] = $Port
    $script:Phrases['DataDir'] = $DataDir

    if (Test-Path $DataDir) {
        $cfg = Join-Path $DataDir 'config.toml'
        $db = Join-Path $DataDir 'pam.db'
        Add-Result 'PREP-6' '数据目录' 'PASS' "$DataDir（config.toml $(if (Test-Path $cfg) { '有' } else { '没有' })，pam.db $(if (Test-Path $db) { '有' } else { '没有' }）"
    } else {
        Add-Result 'PREP-6' '数据目录' 'FAIL' "$DataDir 不存在：本机核还没装（App 首屏点一次「在这台电脑上运行」），或数据目录不是默认位置（用 -DataDir 指）"
    }

    $script:Python = Get-CorePython $DataDir
    if ($script:Python) {
        Add-Result 'PREP-7' '本机核 Python（读 kv / 调 pam.cli 用）' 'PASS' $script:Python
    } else {
        Add-Result 'PREP-7' '本机核 Python' 'SKIP' "$DataDir\runtime\envs 下没有装好的环境：models.list.usable 与 kv 这两项只能人工在 App 里看"
    }

    $script:Health = Get-CoreHealth $Port
    if ($script:Health) {
        $ver = ''
        try { $ver = $script:Health.core_version.version } catch { }
        Add-Result 'PREP-8' "本机核在跑（127.0.0.1:$Port）" 'PASS' "core_id=$($script:Health.core_id) version=$ver"
    } else {
        Add-Result 'PREP-9' "本机核在跑（127.0.0.1:$Port）" 'MANUAL' 'health 连不上：D3 要先冷启 App 装核；models.list.usable 与 kv 两项这轮大概判不了'
    }

    # models.list.usable（3 步导览的门禁之一）
    if ($script:Python) {
        $r = Invoke-PamCli -CliArgs @('-m', 'pam.cli', 'setup', 'status', '--json', '--port', "$Port") -Home $DataDir
        if ($r -and $r.Code -eq 0) {
            try {
                $script:Models = $r.Text | ConvertFrom-Json
                $u = $false
                try { $u = [bool]$script:Models.usable } catch { }
                $srcs = 0
                try { $srcs = @($script:Models.sources).Count } catch { }
                Add-Result 'PREP-10' 'models.list.usable（导览门禁）' $(if ($u) { 'PASS' } else { 'FAIL' }) "usable=$u 模型来源 $srcs 条$(if (-not $u) { '；没配好模型时 3 步导览根本不出（web/src/lib/onboarding.ts:7），先接上模型：pam setup adopt http://127.0.0.1:11434，或在 ModelGate 粘算力链接' } else { '' })"
            } catch {
                Add-Result 'PREP-10' 'models.list.usable（导览门禁）' 'MANUAL' "pam setup status 的 JSON 解不开：$($r.Text)"
            }
        } else {
            $t = ''
            if ($r) { $t = $r.Text }
            Add-Result 'PREP-10' 'models.list.usable（导览门禁）' 'MANUAL' "pam setup status 没跑通（$t）——Core 没在跑时正常，人能进 App 就人工看主聊天页有没有被 ModelGate 拦住"
        }
    } else {
        Add-Result 'PREP-10' 'models.list.usable（导览门禁）' 'SKIP' '没有 Python，人工看'
    }

    # D3 文案在不在这个包的前端里（包里的 web 就是首屏本体）
    if ($script:Runtime) {
        $web = Join-Path $script:Runtime 'web'
        $found = $false
        if (Test-Path $web) {
            try {
                $hit = Get-ChildItem $web -Recurse -Include *.js -ErrorAction SilentlyContinue |
                    Select-String -Pattern '安装并自动接上算力' -SimpleMatch -List -ErrorAction SilentlyContinue |
                    Select-Object -First 1
                if ($hit) { $found = $true }
            } catch { }
        }
        Add-Result 'PREP-11' '包内前端含 D3 文案（安装并自动接上算力）' $(if ($found) { 'PASS' } else { 'MANUAL' }) $(if ($found) { '首屏按钮文案在这个包里（真的会不会变，看 D3 截图）' } else { "没在 $web 里搜到这句话：要么这是个旧包，要么前端改过文案——两种都该先更新包再验 D3" })
    }

    Write-Info ''
    Write-Info "产物目录：$script:Out"
}

# ---------------------------------------------------------------- 步 1：D3

function Step-D3 {
    Write-Head '步 1 D3 剪贴板算力欢迎卡（冷启首屏该认出算力链接）'
    $code = Get-ShareCode $ShareCode
    if (-not $code) {
        Add-Result 'D3' '剪贴板算力欢迎卡' 'SKIP' "-ShareCode 不是算力链接（认不出 FAMILIAR-XXXX-XXXX-XXXX-XXXX）：『$ShareCode』"
        return
    }
    try {
        if (-not (Set-Clip $code)) { throw '写不进剪贴板（远程会话 / 剪贴板被占）' }
        $back = Get-Clip
        if ((Get-ShareCode $back) -ne $code) { Write-Warn2 "剪贴板回读和写进去的不一样：『$back』（继续，但截图可能看不出欢迎卡）" }
        Write-Info "剪贴板已写入：$code"

        Wait-Enter '按回车：脚本先结束 Familiar 进程再冷启它（剪贴板里已经是这条码，别动它）'
        if (Stop-Familiar) { Write-Info '已结束在跑的 Familiar 进程' }
        Start-Sleep -Seconds 2
        Start-Familiar
        Write-Info "等 $D3WaitSec 秒让它把首屏画出来…"
        Start-Sleep -Seconds $D3WaitSec

        $shot = Join-Path $script:Out 'd3-firstopen.png'
        $ok = Save-Screen $shot
        Write-Info ''
        Write-Info '看这张截图，三件事：'
        Write-Info '  ① 首屏有没有一张「算力欢迎卡」（写着这条算力链接 / 来自谁）；'
        Write-Info '  ② 主按钮是不是「安装并自动接上算力」（没有算力时是「将这台电脑设为我的 Agent Computer」）；'
        Write-Info '  ③ 页面有没有要你先粘一次链接（要了就是 D3 没生效）。'
        Add-Result 'D3' '剪贴板算力欢迎卡' 'MANUAL' "$(if ($ok) { "看 $shot" } else { '截图没成功，只能当场看屏幕' })；文案判据见 web/src/components/FirstOpen.tsx:258"
    } catch {
        Add-Result 'D3' '剪贴板算力欢迎卡' 'FAIL' $_.Exception.Message
    }
}

# ---------------------------------------------------------------- 步 2：D2

function Step-D2 {
    Write-Head '步 2 D2 浏览器跨 origin 续接（点下载把算力链接塞进剪贴板）'
    $code = Get-ShareCode $ShareCode
    if (-not $code) {
        Add-Result 'D2' '浏览器跨 origin 续接' 'SKIP' '-ShareCode 不是算力链接'
        return
    }
    try {
        # 本机核只有 App 前端；/s 下载页属于站点（site/public/s.html）。先试本机，试不出来用站点。
        $localBase = "http://127.0.0.1:$Port"
        $local = Test-Url "$localBase/s"
        $base = ''
        if ($local.Ok -and $local.Status -eq 200) {
            $base = $localBase
            Write-Info "本机核 $localBase/s 回 200，用它开下载页"
        } else {
            $site = Test-Url "$SiteUrl/s"
            Write-Info "本机核 $localBase/s → HTTP $($local.Status)（本机核不提供 /s 下载页，那是站点页），改试 $SiteUrl/s → HTTP $($site.Status)"
            if ($site.Ok) { $base = $SiteUrl } else {
                Add-Result 'D2' '浏览器跨 origin 续接' 'SKIP' "本机核和 $SiteUrl 都打不开下载页（$($site.Error)）：没站点就人工在能上网的机器上开 $SiteUrl/s#$code，点一次下载，再把剪贴板内容贴回这台机器看"
                return
            }
        }

        $url = "$base/s#$code"
        # 剪贴板先清空，免得「点下载有没有写进去」判断不了
        [void](Set-Clip 'FAMILIAR-ACCEPTANCE-PLACEHOLDER')
        Write-Info "打开：$url"
        Start-Process $url | Out-Null

        Wait-Enter '在打开的那一页点「下载」（Windows 版）；点完回这里按回车'
        $clip = Get-Clip
        $file = Join-Path $script:Out 'd2-clipboard.txt'
        try { Set-Content -Path $file -Value $clip -Encoding UTF8 } catch { }
        Write-Info "剪贴板内容：$clip"
        Write-Info "（已存 $file）"

        $got = Get-ShareCode $clip
        if ($got -eq $code) {
            $suffix = ''
            if ($clip -and $clip -match '[#&?]from=') { $suffix = '（带 &from= 署名）' }
            Add-Result 'D2' '浏览器跨 origin 续接' 'PASS' "点下载后剪贴板里是 $got$suffix"
        } elseif ($got) {
            Add-Result 'D2' '浏览器跨 origin 续接' 'FAIL' "剪贴板里是另一条口令 $got（期望 $code）"
        } else {
            Add-Result 'D2' '浏览器跨 origin 续接' 'FAIL' "点下载后剪贴板里没有算力链接（是『$clip』）：D2 的「强制写剪贴板」没生效，或用户没点到下载按钮"
        }
        Write-Info ''
        Write-Info '续接的另一半（跨 origin 之后 App 还认这条码）紧接着由 D3 那一步验：把剪贴板留着，冷启 App 看首屏。'
    } catch {
        Add-Result 'D2' '浏览器跨 origin 续接' 'FAIL' $_.Exception.Message
    }
}

# ---------------------------------------------------------------- 步 3：D9

function Step-D9 {
    Write-Head '步 3 D9 纯回环本机核：设置 › 设备 › 添加手机或电脑 该给「开通道」而不是画码'
    $cfg = Join-Path $DataDir 'config.toml'

    # 3.1 只绑 127.0.0.1 的核怎么起（照抄就能跑；用装好的那份 Python，不额外装东西）
    $pyLine = 'python.exe'
    if ($script:Python) { $pyLine = '"' + $script:Python + '"' }
    $loopHome = Join-Path $env:USERPROFILE '.pam-accept\loop'
    Write-Info '只绑回环的核（三件事都要：hosts 只有 127.0.0.1、lan_auto=false、relay_auto=false；漏一个名册里就会多出一条别的设备能连上的入口）：'
    Write-Host @"
    md "$loopHome"
    @'
[gateway]
hosts = ["127.0.0.1"]
lan_auto = false
relay_auto = false
relay_url = ""
internet_url = ""
port = 18821
core_id = "win-solo"
public_url = "http://127.0.0.1:18821"

[auth]
auto_login = true
'@ | Set-Content -Encoding UTF8 "$loopHome\config.toml"
    `$env:PAM_HOME = "$loopHome"
    `$env:PAM_STANDALONE = "1"
    `$env:PYTHONPATH = "$script:Runtime\core\src;$script:Runtime\diary\src"
    & $pyLine -m pam.cli serve --host 127.0.0.1 --port 18821
"@ -ForegroundColor DarkGray
    Write-Info '（--host 127.0.0.1 与 hosts 一致；cmd_serve 的 hosts = a.host or 配置，见 core/src/pam/cli.py:1060、deploy_config.py:205）'

    # 3.2 就地复现：把 App 自己那台本机核改成纯回环（备份 config.toml，收尾可还原）
    try {
        if (-not (Test-Path $cfg)) { throw "$cfg 不存在（本机核还没装，先跑 D3 那步让 App 装一次）" }
        $text = Get-Content $cfg -Raw -Encoding UTF8
        $script:ConfigBackup = Join-Path $script:Out 'config.toml.bak'
        Set-Content -Path $script:ConfigBackup -Value $text -Encoding UTF8
        $new = $text
        $new = Set-TomlKey -Text $new -Table 'gateway' -Key 'hosts' -ValueLiteral '["127.0.0.1"]'
        $new = Set-TomlKey -Text $new -Table 'gateway' -Key 'lan_auto' -ValueLiteral 'false'
        $new = Set-TomlKey -Text $new -Table 'gateway' -Key 'relay_auto' -ValueLiteral 'false'
        $new = Set-TomlKey -Text $new -Table 'gateway' -Key 'relay_url' -ValueLiteral '""'
        if ($new -ne $text) {
            [System.IO.File]::WriteAllText($cfg, $new, (New-Object System.Text.UTF8Encoding($false)))
            Write-Info "已把 $cfg 改成纯回环（原文件备份在 $script:ConfigBackup）"
        } else {
            Write-Info "$cfg 本来就是纯回环，没动"
        }

        if (Stop-Familiar) { Write-Info '已结束在跑的 Familiar 进程' }
        Start-Sleep -Seconds 2
        Start-Familiar
        $h = Wait-CoreHealth $Port 120
        if ($h) { Write-Info "本机核起来了（core_id=$($h.core_id)）" } else { Write-Warn2 "127.0.0.1:$Port 的 health 还没通；本机核首次装可能要几分钟，等它装完再手动看" }

        Wait-Enter '在 App 里打开 设置 › 设备 › 添加手机或电脑；停在那页后按回车截图'
        $shot = Join-Path $script:Out 'd9-no-entry.png'
        $ok = Save-Screen $shot
        Write-Info ''
        Write-Info '看这张截图，两件事：'
        Write-Info '  ① 是不是直接给「打开通道」（局域网那行可能是「改成局域网和公网」），而不是画一张扫不通的二维码；'
        Write-Info '  ② 点「打开通道」成功后，二维码是不是自己出来（不用退出重进）。'
        Write-Info "失败长相：只有一句 no_reachable_entry / loopback_only 的报错、没有任何开关（web/src/pages/Devices.tsx:515 NoEntryFix）。"
        Add-Result 'D9' '纯回环时给开通道而不是画码' 'MANUAL' "$(if ($ok) { "看 $shot" } else { '截图没成功，只能当场看屏幕' })；原 config.toml 备份在 $script:ConfigBackup$(if ($RestoreD9Config) { '，收尾会还原' } else { '（要还原：-RestoreD9Config 或手工拷回去）' })"
    } catch {
        Add-Result 'D9' '纯回环时给开通道而不是画码' 'FAIL' $_.Exception.Message
    }
}

# ---------------------------------------------------------------- 步 4：3 步导览

function Step-Tour {
    Write-Head '步 4 3 步导览（设置 › 数据源 → 目标 → 主要聊天）+ kv 落库'
    $db = Join-Path $DataDir 'pam.db'

    $usable = $false
    if ($script:Models) { try { $usable = [bool]$script:Models.usable } catch { } }
    if (-not $usable) {
        Add-Result 'TOUR' '3 步导览' 'SKIP' "models.list.usable 不是 true：导览连 onboarding.state 都不读（web/src/lib/onboarding.ts:7）。先给这台核接上一个能用的模型：pam setup adopt http://127.0.0.1:11434（本机 Ollama / LM Studio 的地址），或在 App 的 ModelGate 粘一条算力链接，再重跑 -Steps tour"
        return
    }

    $before = Read-OnboardingKv $db
    if ($before) {
        Write-Info "跑之前 kv：answered=$($before.answered) completed_at=$($before.completed_at) reopened_at=$($before.reopened_at)"
        if ($before.completed_at) {
            Write-Info '这台核的导览已经完成过（completed_at 非空）：App 不会再出导览。要重看：设置里的「重新看一遍引导」（走 Core 的 onboarding.reopen）'
            Wait-Enter '点过「重新看一遍引导」、第 1/3 步出来了再按回车'
        }
    } else {
        Write-Warn2 '读不到 kv（没有 Python / 没有 pam.db）：这一步只留截图，落库判定要人工'
    }

    try {
        $tips = @(
            '第 1/3 步：设置 › 数据源（路由 #/settings?p=data-sources），页内 Spotlight 指着「数据源」',
            '第 2/3 步：目标（路由 #/goals?v=handoff）',
            '第 3/3 步：主要聊天（路由 #/chat），页内数字 3/3，点「开始使用」收尾'
        )
        for ($i = 1; $i -le 3; $i++) {
            Wait-Enter "导览走到 $i/3 时按回车截图（$($tips[$i - 1])）"
            [void](Save-Screen (Join-Path $script:Out ("guide-$i.png")))
        }

        Start-Sleep -Seconds 2
        $after = Read-OnboardingKv $db
        if (-not $after) {
            Add-Result 'TOUR' '3 步导览' 'MANUAL' "截图在 $script:Out\guide-1..3.png；kv 读不到（没有 Python / 没有 pam.db），answered / completed_at 人工看：设置里导览不再出现即为完成"
            return
        }
        Write-Info "跑之后 kv：answered=$($after.answered) completed_at=$($after.completed_at)"
        $ans = ''
        try { $ans = [string]$after.answered } catch { }
        $hasDs = $ans -match 'data_sources'
        $hasGoals = $ans -match 'goals'
        $done = -not [string]::IsNullOrEmpty([string]$after.completed_at)
        if ($done -and $hasDs -and $hasGoals) {
            Add-Result 'TOUR' '3 步导览' 'PASS' "onboarding.answered 含 data_sources+goals，onboarding.completed_at=$($after.completed_at)"
        } else {
            $missing = @()
            if (-not $hasDs) { $missing += 'data_sources 没进 answered' }
            if (-not $hasGoals) { $missing += 'goals 没进 answered' }
            if (-not $done) { $missing += 'completed_at 还是空（没走完 / 没点「开始使用」）' }
            Add-Result 'TOUR' '3 步导览' 'FAIL' ($missing -join '；')
        }
        Write-Info ''
        Write-Info '截图以外还要人看的两条（A.4 / C.1 的失败判据）：'
        Write-Info '  · 导览中途不能出现第 4 步；「跳过」/ Esc 不能弹手机轻卡（只有第 3 步点「开始使用」才弹）；'
        Write-Info '  · 退出后 数据源 / 目标 / 主聊天 三页都得是干净空态（没有示例行、没有示例消息）。'
    } catch {
        Add-Result 'TOUR' '3 步导览' 'FAIL' $_.Exception.Message
    }
}

# ---------------------------------------------------------------- 收尾

function Write-Summary {
    Write-Head '汇总'
    $table = $script:Rows | Format-Table -AutoSize -Wrap | Out-String -Width 200
    Write-Host $table

    # 列名是中文，取出时用引号写法（不带引号的 CJK 成员名在 PS 5.1 上不稳）
    $pass = @($script:Rows | Where-Object { $_.'判定' -eq 'PASS' }).Count
    $fail = @($script:Rows | Where-Object { $_.'判定' -eq 'FAIL' }).Count
    $manual = @($script:Rows | Where-Object { $_.'判定' -eq 'MANUAL' }).Count
    $skip = @($script:Rows | Where-Object { $_.'判定' -eq 'SKIP' }).Count
    Write-Host ("PASS $pass / FAIL $fail / 人工 $manual / 跳过 $skip") -ForegroundColor Cyan
    Write-Host "截图与证据：$script:Out" -ForegroundColor Cyan

    try {
        $json = [pscustomobject]@{
            at = (Get-Date).ToString('o')
            machine = $env:COMPUTERNAME
            shareCode = (Get-ShareCode $ShareCode)
            port = $Port
            dataDir = $DataDir
            exe = $script:Exe
            runtime = $script:Runtime
            out = $script:Out
            count = [pscustomobject]@{ pass = $pass; fail = $fail; manual = $manual; skip = $skip }
            rows = $script:Rows
        }
        $json | ConvertTo-Json -Depth 6 | Set-Content -Path (Join-Path $script:Out 'summary.json') -Encoding UTF8
        $table | Set-Content -Path (Join-Path $script:Out 'summary.txt') -Encoding UTF8
    } catch { Write-Warn2 "写汇总文件失败：$($_.Exception.Message)" }

    # 人工判定清单（照 onboarding-1plusn-acceptance.md 的失败判据抄的，逐条看）
    Write-Host ''
    Write-Host '还要人对着截图点的（脚本判不了）：' -ForegroundColor Yellow
    Write-Host '  D3  首屏有没有算力欢迎卡、主按钮是不是「安装并自动接上算力」（d3-firstopen.png）'
    Write-Host '  D2  点下载后剪贴板里是不是那条码，且冷启 App 后首屏能续接（不用再粘一次）'
    Write-Host '  D9  设备页给的是「打开通道」而不是一张扫不通的二维码，且开完通道二维码自己出来（d9-no-entry.png）'
    Write-Host '  导览 严格 3 步、「跳过」/Esc 不弹手机卡、退出后三页都是空态（guide-1..3.png + kv）'
}

# ---------------------------------------------------------------- 主流程

try { New-Item -ItemType Directory -Path $script:Out -Force | Out-Null } catch { Write-Warn2 "建不了产物目录 $script:Out：$($_.Exception.Message)" }

Write-Head "Familiar 1+N Windows 验收（$script:Stamp）"
Write-Info "步骤：$($Steps -join ' → ')；产物：$script:Out"

if ($Steps -contains 'prep') { try { Step-Prep } catch { Add-Result 'PREP' '前置检查' 'FAIL' $_.Exception.Message } }
# prep 之外的步骤都依赖 prep 算出来的路径：prep 没跑就补一遍（幂等）
if (-not ($Steps -contains 'prep')) { try { Step-Prep } catch { Add-Result 'PREP' '前置检查' 'FAIL' $_.Exception.Message } }

if ($Steps -contains 'd3') { try { Step-D3 } catch { Add-Result 'D3' '剪贴板算力欢迎卡' 'FAIL' $_.Exception.Message } }
if ($Steps -contains 'd2') { try { Step-D2 } catch { Add-Result 'D2' '浏览器跨 origin 续接' 'FAIL' $_.Exception.Message } }
if ($Steps -contains 'd9') { try { Step-D9 } catch { Add-Result 'D9' '纯回环时给开通道而不是画码' 'FAIL' $_.Exception.Message } }
if ($Steps -contains 'tour') { try { Step-Tour } catch { Add-Result 'TOUR' '3 步导览' 'FAIL' $_.Exception.Message } }

# D9 改过配置就还原（备份留在产物目录，重跑仍然幂等）
if ($RestoreD9Config -and $script:ConfigBackup -and (Test-Path $script:ConfigBackup) -and $DataDir) {
    try {
        Copy-Item -Path $script:ConfigBackup -Destination (Join-Path $DataDir 'config.toml') -Force
        Write-Info "已还原 $DataDir\config.toml（备份仍在 $script:ConfigBackup）"
    } catch { Write-Warn2 "还原 config.toml 失败：$($_.Exception.Message)" }
}

if (-not $KeepAppRunning) {
    if (Stop-Familiar) { Write-Info '已关掉 Familiar（要留着它 -KeepAppRunning）' }
}

Write-Summary
