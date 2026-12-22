# 手机跟上新版本（Android OTA 同步）

0.3.9.3 起。目标：Core 发了新版，手机不打开 Familiar 也能知道、在 Wi-Fi 下载好，下好后提醒你点一下安装；各端看得到哪台设备不是最新版。

## 1. 为什么会落后（11-12 晚的复盘）

一晚上连发了几版，手机停在前一版、电脑已经是最新。按 Core 日志逐版看，落后有三种情况：

| 情况 | 当时的表现 | 原因 |
| --- | --- | --- |
| 没查到 | 发版后 Core 重启、手机重新连上，但没有再来问 manifest | 原来只在 App 冷启动 / 回前台时查；前台服务让进程一直活着，重连不查 |
| 下好了没装 | 下载完成，回前台时弹了窗，没点安装 | 安装必须你亲手在系统确认页点一下；「稍后」之后这个进程里不再提醒，App 不打开就没人提醒 |
| 下了一半 | （这一晚没有出现）| 断点续传在，但只在前台触发下载 |

另一个隐患：新一版发出来时，手上已经下好的那份会被当成旧包清掉，于是「只差点一下」的状态退回「要重新下 100 多 MB」。

## 2. 什么时候查

- 冷启动、回前台（原有）。
- 连上 Core（`ConnState.Connected`）：每次发版 Core 都会重启（`deploy_core.sh` 在 manifest 换好之后重启服务），重连本身就是「可能有新版」的信号，不需要 Core 主动推，也没有新的后台循环。
- `KeepAliveWorker`（WorkManager 每 15 分钟）：覆盖只换包不重启 Core、或者前台服务被系统停掉的情况。
- 后台自动检查 60 秒内只做一次（`Updater.AUTO_GAP_MS`），几个触发撞在一起不重复请求；自动检查失败不改状态，关于页不会因为后台一次没连上而显示「检查失败」。

## 3. 只在 Wi-Fi 自动下

- 不计流量的网络（`ConnectivityManager.isActiveNetworkMetered == false`）才自动下载。
- 计流量的网络（手机流量、热点）只记下「有新版本」：关于页写「有新版本 x（大小），连上 Wi-Fi 后我会自动下载」，并给一个「现在下载」按钮；下了一半的 `.part` 留着，回到 Wi-Fi 后用 Range 接着下。这一版已经完整下好在手上的不算下载，照常提醒安装。
- 这条不加新开关：它不是新的后台功能，只是把原有的下载放到后台也能发生，规则比原来更省流量。

## 4. 下好后发一条系统通知（站外通知的例外）

站外通知原则是「后台进展只在站内」（`docs/design/push.md`）。这一条例外：

- 安装必须你在系统确认页亲手点，不点手机就一直和 Core、电脑不一致；只在站内提示的话，App 不打开就永远看不到。性质上就是「卡在你身上」（`blocked`），跟随 `blocked` 的开关：设置 › 通知选了「都不推」、关了通知总开关、或在系统里关了「新版本」渠道就不发。
- 文案：「新版本准备好了」/「我已经把 x 下好了，点一下就能安装。」点通知直接进系统安装确认页（还没下好或文件丢了会先补齐，最多等一分钟）。
- 每个版本只发一条（记 `notified_build`）；Familiar 在前台时不发，改由原来的弹窗提醒。
- 「稍后」= 至少 30 分钟不再弹窗，之后回前台时再问；有更新的一版下好马上问。三端同一条（一天切回来几十次，每次都弹就成打扰了）。
- 新渠道 id `app_update_v3`（`app_update`、`app_update_v2` 已在 `Notifier.RETIRED`，安卓渠道的打扰程度只认第一次建时的值，不能复用）。

## 5. 已下好的包不因更新的一版出来就丢

做法：保留手上已经校验过的那份，另起一份下载更新的；新的下完、校验过才替换并删掉旧的。期间关于页 / 弹窗 / 通知仍可以装旧的那份。

为什么这样做：

- 最简单可靠：两份包各自按 sha256 校验，不涉及增量补丁或包之间的依赖；任何时刻手上都有一份确定能装的。
- 代价是下载期间多占一份包的空间（约 120 MB），下完立刻删掉。
- 不选「直接装旧的、装完再升」：要你连点两次安装；也不选「停在旧的不下新的」：会一直落后一版。

已下好的包记在 `SharedPreferences("pam_ota")` 的 `ready`（版本、build、sha256、说明），进程重启后按文件 + sha256 认回来，不重下；装上了、没装上或已经是最新时清掉。

## 6. 看得到谁落后

- Core `devices.list` 每台设备多两个字段：`behind`（true / false / null）、`latest_version`。最新版取 Core 自己 `dist/ota-manifest.json` 里同平台各渠道最大的 build；自装的 Core 没有本地 manifest 时用自更新缓存的公开 manifest（`pam/datalife/app_latest.py`）。判断不了（没有 manifest、平台不发包如 iOS 标准版、设备没报 build）为 null，不显示。
- 四端同一套说法：设备列表那一行「不是最新版（最新是 x）」（不知道版本号时「不是最新版」）；设备详情「版本」一行「build，不是最新版（最新是 x）」；
  设置 › 关于（这台自己落后、还没下好时）「这台手机 / 这台电脑还不是最新版，最新是 x。」，iPhone 后面加「打开 TestFlight 就能更新。」。
  Android 在原生界面，Mac / Windows / iPhone 的关于页和设备页是网页（`web/src/lib/devices.ts` 的 behindOf / versionOf / aboutBehind）。
- iPhone 标准版走 TestFlight，没有安装包：GitHub `ios.yml` 传 TestFlight 成功后，发版工具调 `ios_testflight_publish.sh <版本> <build> --apply`，
  在服务器写 `dist/ios-testflight.json {version, build}`（和 `ios-control.json` 一样不进 `ota-manifest.json`，那份每次发版整份重写）。
  `/v1/app/manifest?platform=ios&channel=testflight` 带上这两项，设备页据此标 iPhone。没传上就不写，不会把手机标成落后于一个装不到的版本。最低协议版本不动。
- 通用做法：所有平台同一份比较，按 build 比，不认具体设备。

## 7. 国内下载点

manifest 条目有 `mirror`（中文渠道的国内下载口）时，`Updater.sourceAt` 先试它，不通或校验不过再回 Core 自己的地址。`mirror` 由 `release_ota.sh` 按 `HA_CN_DL_URL` 写入，配好后下一次发版起生效；端上不用改。

下载口（`public_cn_dl.sh`）先看云主机本地静态目录 `/var/lib/familiar-dl/static/v1/app/i/<sha256 前 16 位>/<文件>`，没有才经隧道回源。发版时 `cn_dl_sync.py`（`public_cn_dl.sh --sync-static`）把 zh 和 en 共六个包放进去：先传临时名、核对字节数和 sha256 再 `mv`，已在且对的跳过，同一文件名只留最近 3 版；`release_now.sh` 部署前先放本机已有的包、部署后由 `mirror_check_bg.sh` 补齐其余并先查证书。

`HA_CN_DL_URL` 配成 `https://<域名>:<端口>` 后下载口同端口同时收 http 和 https（nginx stream 按首包分流）。原因：浏览器从 https 页面点 http 下载地址，Chrome / Edge 当「混合内容下载」直接取消；网页端因此只用 https 镜像（`site.js` 的 `MIRROR_RE`），http 的 `mirror` 仍给 Mac / Windows / Android 的更新器用。**限制（11-16 实测）**：云主机在阿里云大陆机房时，未备案的域名会被它按 SNI / Host 拦截（http 回 403、https 连接重置，用 IP 访问不受影响，生效有几小时延迟），所以 https 镜像要用已备案域名或境外云主机；没有时 `HA_CN_DL_URL` 保持 `http://<IP>:<端口>`，网页不放可点的镜像链接（浏览器拦 https 页面里的 http 下载，11-16 实测），改放「复制国内备用链接」，粘贴到新标签页地址栏打开即可下载（同日实测 Chrome 157 正常保存）；应用内更新仍用 http 镜像，靠 manifest 里的 sha256 校验。网页先对 `<镜像源站>/healthz` 做一次 3 秒探测，通了才把镜像放主按钮、主链接降为「备用下载」，没通就保持主链接为主。

## 8. Mac 和 Windows

同一套：连上 Core（含发版重启后的重连）就查、后台下好、旧包留到新包核过、下好后提醒、「稍后」半小时起再问。

- **Mac**（`macos/Sources/PamMac/Updater.swift`、`UpdatePolicy.swift`）：除了启动和回前台，连上 Core（`AppState.conn` 变成 connected）和每 30 分钟各查一次，自动触发的 1 分钟内只查一次。
  下好后你不在（Familiar 不在前台、5 分钟没碰键盘鼠标、下好满 1 小时）就先再查一次清单，还是这一版才自动装：替换脚本和点「立即更新」是同一个，装完重新打开。
  等 1 小时的理由：刚发的一版如果被撤回（部署后验证不过就回滚），装之前再查清单就不会装上；发版工具在这台 Mac 上替换应用（验收、部署后验证、换 `/Applications/Familiar.app`）也都在这之内做完，两边不会同时动同一个应用。
  装不进去（从下载位置直接打开、文件夹写不进）马上发一条「新版本准备好了」；装得进去但你一直在用别的程序，到 1 小时也发一条。点了打开窗口并安装。每个版本一条，跟「推到系统通知的事」里等你处理的那类和通知总开关。
- **Windows**（`windows/src/update.ts`、`update-remind.ts`）：Windows 壳自己不连 Core，页面连上 Core 时发 `update.connected`（壳能力 `update_on_connect`），壳后台查一次；定时检查从 6 小时改成 30 分钟。
  窗口在前台弹「有新版本 x / 立即更新 / 稍后」；不在前台（托盘、别的程序在前面）发系统通知，点了直接装。通知是否发问页面的通知设置（`pamNative.updateNotifyAllowed`）。安装仍是点了才装（静默安装要退出 Familiar，不在你不知道的时候做）。
