// 一台设备一个绑定（docs/design/one-core-per-user.md）：设备加入某台 Familiar 后，会话里记着它的 host_id（登录响应给的，core_pub 的指纹）。
// 之后登录 / 刷新 / 握手都带上它（bound），Core 不是这台就回 wrong_core；老 Core 不核对的，端上拿登录响应 / hello_ok 里的 host_id 自己核对。
// 对不上就停下来让用户选（WrongCore 整屏：「继续用原来的 Familiar」/「换到这个 Familiar」），不自动换过去、不自动重试。
// 「继续用原来的 Familiar」把这条地址记进「不用这几个地址」（只对这个绑定有效），选路时跳过——不然名册 / 自选入口里的这条还会被连上。

const REJECTED = 'pam.rejected'

/** 这台设备加入的那台 Familiar（host_id）和已经确认「不是它」的地址 */
interface Rejected { host: string; urls: string[] }

const trimUrl = (u: string) => u.replace(/\/$/, '')

function read(): Rejected | null {
  try {
    const v = JSON.parse(localStorage.getItem(REJECTED) || 'null')
    return v && typeof v.host === 'string' && Array.isArray(v.urls) ? v : null
  } catch { return null }
}

/** 已确认不是 host 那台的地址（换了绑定就不算数） */
export function rejectedUrls(host: string | undefined): string[] {
  const r = read()
  return host && r && r.host === host ? r.urls : []
}

export function rejectUrl(host: string | undefined, url: string) {
  if (!host) return
  const cur = rejectedUrls(host)
  const u = trimUrl(url)
  if (cur.includes(u)) return
  try { localStorage.setItem(REJECTED, JSON.stringify({ host, urls: [...cur, u].slice(-20) })) } catch { /* 存不下就只在这一次有效 */ }
}

export function clearRejected() { try { localStorage.removeItem(REJECTED) } catch { /* ignore */ } }

/** 选路用：去掉确认过「不是原来那台」的地址；一条都不剩就原样返回（总得连点什么，连上了还是会停在选择页，不会悄悄换） */
export function withoutRejected<T extends { url: string }>(list: T[], host: string | undefined): T[] {
  const bad = rejectedUrls(host)
  if (!bad.length) return list
  const kept = list.filter((x) => !bad.includes(trimUrl(x.url)))
  return kept.length ? kept : list
}

/** 这次登录 / 握手拿到的 host_id 和设备绑定的对不上？任何一边没有（老 Core 不给、设备还没绑定）都不算对不上 */
export function mismatch(bound: string | undefined, got: string | undefined): boolean {
  return !!bound && !!got && bound.toLowerCase() !== got.toLowerCase()
}
