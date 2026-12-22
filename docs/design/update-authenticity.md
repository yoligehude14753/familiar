# 更新包真实性（T-136）

三端客户端自更新在「下载 → 换装」之间各自把一道关：

| 端 | 拒装条件 | 位置 |
|---|---|---|
| 全部 | manifest 里 `sha256` 不是 64 位十六进制（缺、空、长度不对）时当作没有新版本；已下载的旧文件也要有可核对的 sha256 才复用 | Android `ota/ApkDownload.verifiable`、`ota/Updater`；Mac `Updater.verifiable`；Windows `update.ts` 原有 sha256 校验 |
| Android | 下载后哈希不符删包；安装时系统再核签名（同签名才能覆盖安装） | `ApkDownload.run` |
| Mac | 本机是正式签名：新包 Team ID / bundle id 必须一致（原逻辑）。本机是 ad-hoc 签名：新包必须满足 `anchor apple generic and certificate leaf[subject.OU] = "<team>"`，team 默认 `HQ736YN4XP`，Info.plist `PamUpdateTeam` 可改 | `Updater.sameIdentity` |
| Windows | 跑起来的程序 Authenticode 为 Valid 时，新包必须 Valid 且 Subject 相同；本机未签名时新包可为 Valid 或 NotSigned，其余状态（HashMismatch、NotTrusted 等）一律拒装并删掉下载的文件 | `signature.ts judge`、`update.ts checked` |

限制：Windows 现在发出去的包是未签名的，因此 Windows 这一关目前只能挡住「签名被篡改」和「从已签名退回未签名」。真正挡住替换包要么给 exe 上 Authenticode 签名，要么给 manifest 本身签名（客户端内置公钥验签），两者都改发版流程，作为方案提出，未在本次实施。
