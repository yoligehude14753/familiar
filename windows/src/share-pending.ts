// 「接受算力分享」的暂存与**已处理清单**（macOS `Store.handledShareCodes` / `FirstOpen.handledCodes` 同一语义）：
// 同一个算力链接只问一次——问过、加过、用户点过「不用这条算力」的都记进已处理清单，剪贴板里还留着也不再记成待兑换。
// Windows 这边尤其要紧：装完本机核后入口是 `127.0.0.1:<端口>`，与分流页 `app://familiar` 不是同一个 origin，
// web 写在自己 localStorage 里的已处理清单（web/src/lib/shareCode.ts 的 pam.share.seen）那边读不到，
// 只能由壳记着，否则「不用这条算力」在 Windows 上等于没生效。
// 不依赖 Electron：文件读写由 store.ts 注入（读写的都是会话那套加密存储），测试里用内存实现。
import { shareCode, shareFrom } from './share-code'

/** 已处理清单最多留多少条（与 macOS handledCodes 的 cap 一致） */
export const HANDLED_CAP = 50

/** 壳侧的两个落点：已处理清单（this file）与待接收那份口令（store.ts 的 pending-share.json） */
export interface HandledStore {
  load(): readonly string[]
  save(list: string[]): void
}

/** 已处理清单加一个口令：规范形（shareCode 归一）、最新的在前、去重、最多 cap 条；认不出的原样返回 */
export function addHandled(list: readonly string[], raw: unknown, cap = HANDLED_CAP): string[] {
  const code = shareCode(raw)
  if (!code) return [...list]
  return [code, ...list.filter((x) => x !== code)].slice(0, cap)
}

/** 和 addHandled 对称：页面把一个口令重新交回壳暂存（share.pending.set：用户反悔 / 又贴了一次）时从清单里拿掉，
 *  下次启动读剪贴板又认得出（同 macOS handledCodes(removing:) / web unhandleCode） */
export function removeHandled(list: readonly string[], raw: unknown): string[] {
  const code = shareCode(raw)
  return code ? list.filter((x) => x !== code) : [...list]
}

export const isHandled = (list: readonly string[], raw: unknown): boolean => {
  const code = shareCode(raw)
  return !!code && list.includes(code)
}

/** share.pending.clear 的语义（bridge 只做转发）：
 *  - 带 `handled`：把它记进已处理清单（web 的 markAsked 就是这么发的），再清掉待接收；
 *  - 不带：只清待接收。
 *  两种情况都清待接收：那份暂存已经（或被用户）作废了。 */
export function clearPending(store: HandledStore, handled: unknown, clearPendingFile: () => void): void {
  if (typeof handled === 'string' && handled.trim()) store.save(addHandled(store.load(), handled))
  clearPendingFile()
}

/** share.pending.set 的语义：认得出就存待接收；同时把它从已处理清单里拿掉（用户反悔 / 又贴一次） */
export function setPending(store: HandledStore, raw: unknown, savePendingFile: (text: string) => string | null): string | null {
  const code = savePendingFile(typeof raw === 'string' ? raw : '')
  if (code) store.save(removeHandled(store.load(), code))
  return code
}

/** clipboard.share_code 的回包：`{code, from?}`（和 macOS WebView 同一个形状——以前把署名拼进串里再让 web 解析，
 *  `&from=` 会被 findCode 吃掉，署名就丢了）。
 *  已处理过的口令回 `{code: null}`：用户点过「不用这条算力」，换了入口（装完核是另一个 origin）后不许再弹一次。
 *  认不出口令回 `{code: null}`；带署名但没口令时不回 from（没有口令就没有意义）。 */
export function clipboardReply(text: unknown, handled: readonly string[] = []): { code: string | null; from?: string } {
  const code = shareCode(text)
  if (!code || handled.includes(code)) return { code: null }
  const from = shareFrom(text)
  return { code, ...(from ? { from } : {}) }
}
