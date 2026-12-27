// 「没有其他设备？扫码、粘贴加入链接或换个地址」：确认卡、已移除整屏、连不上时的退路，没有别的设备的人不会困在这几页。
// 桌面壳（Windows / Linux，Electron）回包内分流页（bridge firstopen.show），Mac 壳回原生分流页（WebView firstopen → AppState.returnToFirstOpen），
// 浏览器回首次分流页（main.tsx 监听 pam:firstopen，FirstOpen 里能粘贴加入链接、扫码、换入口地址）。
import { isElectronShell, isIosShell, isNative, nativeCall, nativePost } from '../lib/bridge'
import { t } from '../lib/i18n'
import { resetBrowserLogin } from '../lib/deviceSecret'

export const FIRSTOPEN_EVENT = 'pam:firstopen'

export function goOtherEntry() {
  if (isElectronShell()) void nativeCall({ type: 'firstopen.show', drop: true })
  else if (isNative()) nativePost({ type: 'firstopen' })
  else window.dispatchEvent(new Event(FIRSTOPEN_EVENT))
}

/** lead：放在说明下面的整句（「没有其他设备？…」）；否则是行尾的短按钮 */
export function OtherEntry({ lead }: { lead?: boolean }) {
  return <button className="link-btn" onClick={goOtherEntry}>{lead ? t('没有其他设备？扫码、粘贴加入链接或换个地址') : t('扫码、粘贴加入链接或换个地址')}</button>
}

/** 「重置本机设置」：连不上又不想换地址时的最后一条出路。忘掉这台设备记住的连接和页面缓存，回到最开始的选择页；对话和数据在服务器上，不会删。
 *  桌面壳（Windows / Linux）回包内分流页；Mac 壳让原生先确认（WebView `reset`）；浏览器在这里确认。iOS 壳没有这条路 */
export function resetThisDevice() {
  if (isElectronShell()) { if (window.confirm(t('重置这台设备上的设置？会忘掉记住的地址和登录，回到最开始的选择页。你的对话和数据都还在。'))) void nativeCall({ type: 'firstopen.show', drop: true, reset: true }); return }
  if (isNative()) { nativePost({ type: 'reset' }); return }
  if (!window.confirm(t('重置这台设备上的设置？会忘掉记住的地址和登录，回到最开始的选择页。你的对话和数据都还在。'))) return
  try {
    for (const k of Object.keys(localStorage)) if (k.startsWith('pam')) localStorage.removeItem(k)
  } catch { /* 无痕模式 */ }
  try { sessionStorage.clear() } catch { /* 无痕模式 */ }
  const cleared = resetBrowserLogin()
  window.dispatchEvent(new Event(FIRSTOPEN_EVENT))
  return cleared
}

/** 连不上时「立即重试」旁边的两条出口：换个地址（回入口页）、重置本机设置。ConnBar 和 PreChat 共用 */
export function ConnExits({ onlyReset }: { onlyReset?: boolean }) {
  return (
    <>
      {!onlyReset && <button className="link-btn" onClick={goOtherEntry}>{t('换个地址')}</button>}
      {!isIosShell() && <button className="link-btn" onClick={resetThisDevice}>{t('重置本机设置')}</button>}
    </>
  )
}
