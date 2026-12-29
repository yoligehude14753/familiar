// 升级包的 Authenticode 签名（G-D30-18）：下好的安装包核过 sha256 之后、交给 Windows 执行之前，再看它是谁签的。
//   本程序是签了名的：新包必须签名有效、发布者（证书 Subject）和本程序一样；
//   本程序没签名（现在的发版包都没签）：新包签了名就要有效；签名坏了、证书不受信任一律不装；同样没签名的只能靠 sha256（清单和包同源，挡不住入口被劫持）。
// 用法：judge(await readSignature(process.execPath), await readSignature(file)) 返回拒收原因，null = 可以装。
import { execFile } from 'node:child_process'

export interface Signature { status: string; subject: string }

/** PowerShell Get-AuthenticodeSignature：status 是 Valid / NotSigned / HashMismatch / NotTrusted / UnknownError …；路径经环境变量传，不拼进命令 */
export function readSignature(file: string): Promise<Signature> {
  const ps = '$s = Get-AuthenticodeSignature -LiteralPath $env:PAM_SIG_FILE; '
    + '@{ status = [string]$s.Status; subject = [string]$s.SignerCertificate.Subject } | ConvertTo-Json -Compress'
  return new Promise((resolve) => {
    execFile('powershell.exe', ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', ps],
      { env: { ...process.env, PAM_SIG_FILE: file }, windowsHide: true, timeout: 60_000 }, (err, stdout) => {
        if (err) return resolve({ status: 'UnknownError', subject: '' })
        try {
          const o = JSON.parse(String(stdout).trim()) as Record<string, unknown>
          resolve({ status: String(o.status ?? 'UnknownError'), subject: String(o.subject ?? '') })
        } catch {
          resolve({ status: 'UnknownError', subject: '' })
        }
      })
  })
}

export function judge(current: Signature, next: Signature, locale = 'zh'): string | null {
  if (current.status === 'Valid') {
    if (next.status !== 'Valid') return locale === 'en'
      ? `Invalid installer signature (${next.status}). This app was signed by ${current.subject}.`
      : `新安装包签名不对（${next.status}），本程序是 ${current.subject} 签的`
    if (next.subject === current.subject) return null
    return locale === 'en'
      ? `The installer publisher (${next.subject}) differs from the current publisher (${current.subject}).`
      : `新安装包换了发布者：${next.subject}，本程序是 ${current.subject}`
  }
  if (next.status === 'Valid') return null
  if (next.status === 'NotSigned' && current.status === 'NotSigned') return null
  return locale === 'en' ? `Invalid installer signature (${next.status}).` : `新安装包签名不对（${next.status}）`
}
