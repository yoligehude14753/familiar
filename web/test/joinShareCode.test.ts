// 干什么：Join 载荷的可选 share_code（CONTRACT-1plusn §3.1，WP-2 任务 2.3）：
//   载荷 JSON 在 {v,t,r,k,h} 之外可选带 `s`（算力链接）。Web 侧要求三件事：
//   1) JoinInfo 解析出 `shareCode`（缺 s 时行为与今天完全一致，老端忽略未知键）；
//   2) s 能是算式原文，也能是整条 /s#… 链接——一律走 shareCode.findCode 归一（输入宽容、输出规范）；
//   3) 配对成功后就把这条算力链接放进**既有的**待兑换队列（pam.share.pending，同一套 stashPendingCode），
//      绝不再起第二套暂存；没加入成功就不写。
// 怎么跑（web/ 下）：bash test/run_all.sh joinShareCode
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { parseJoinLink, joinWithLink, type JoinSocketFactory } from '../src/lib/join'
import { findCode, getPendingCode } from '../src/lib/shareCode'
import { PREFIX } from '../src/lib/codes.generated'
import type { ClaimSocket } from '../src/lib/ownMachine'

const b64u = (s: string | Uint8Array) => Buffer.from(s).toString('base64').replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
const pub = b64u(Uint8Array.from({ length: 32 }, (_, i) => i))
/** 当前前缀 + 四组四位（不改前缀只改这一处，改名时这条用例跟着走） */
const CODE = `${PREFIX}-E8NV-PH5G-R4XP-2HH6`
if (findCode(CODE) !== CODE) throw new Error(`codes.generated 不认识这条测试码（前缀 ${PREFIX}）：${CODE}`)

const link = (o: unknown) => 'familiar://join#' + b64u(JSON.stringify(o))
const base = { v: 1, t: 'ppt_abc', r: [{ url: 'http://192.168.1.2:18810/', kind: 'lan' }], k: pub, h: 'mmg42klgyqzwneis' }

type Fake = ClaimSocket & { url: string }
function sockets(reply: (s: Fake) => void) {
  const opened: Fake[] = []
  const factory: JoinSocketFactory = (url) => {
    const s: Fake = { url, onopen: null, onmessage: null, onclose: null, close() {}, send() { setTimeout(() => reply(s), 0) } }
    opened.push(s)
    setTimeout(() => s.onopen?.(), 0)
    return s
  }
  return { opened, factory }
}
/** 探路一律不通：直接按名册握手，量的就是这次加入本身 */
const OFF = { probe: async () => false, plantCookie: false }
const forget = () => { localStorage.removeItem('pam.share.pending'); localStorage.removeItem('pam.share.seen'); localStorage.removeItem('pam.session') }

// ---- 1) 解析 ----

test('§3.1：载荷带 s（算式原文）→ JoinInfo.shareCode 就是它；缺 s 时和以前完全一样', () => {
  forget()
  const withS = parseJoinLink(link({ ...base, s: CODE }))!
  assert.equal(withS.shareCode, CODE)
  assert.equal(withS.token, 'ppt_abc', '原有字段一个不少')
  assert.equal(parseJoinLink(link(base))!.shareCode, undefined, '缺 s 不编一个出来（向后兼容）')
})

test('§3.1：s 是一整条 /s#… 算力链接也能认（归一成当前前缀的展示形）', () => {
  forget()
  const j = parseJoinLink(link({ ...base, s: `https://familiar.yoliyoli.uk/s#${CODE}&from=%E8%80%81%E7%8E%8B` }))
  assert.equal(j!.shareCode, CODE, '整条链接里的算法照样解析出来')
})

test('§3.1：s 不是算力链接（乱码 / 空 / 非字符串）时只是没有 shareCode，不把整条加入链接判死', () => {
  forget()
  for (const s of ['', '垃圾', 42, null, undefined]) {
    const j = parseJoinLink(link({ ...base, s }))
    assert.ok(j, `载荷还得能解析：${String(s)}`)
    assert.equal(j!.shareCode, undefined, `不编 shareCode：${String(s)}`)
  }
})

// ---- 2) 配对成功后的落点 ----

test('§3.1：加入成功 → 算力链接进既有待兑换队列（pam.share.pending）；没成功就不写', async () => {
  forget()
  const { factory } = sockets((s) => s.onmessage?.({ data: JSON.stringify({ type: 'hello_ok', host_id: base.h, auth: { host_id: base.h, core_pub: pub, access_token: 'pat', refresh_token: 'prt', expires_in: 60 } }) }))
  await joinWithLink(link({ ...base, s: CODE }), factory, OFF)
  assert.equal(getPendingCode(), CODE, '复用 stashPendingCode 的那一个键，不再新增第二套暂存')

  forget()
  const bad = sockets((s) => s.onmessage?.({ data: JSON.stringify({ type: 'error', error: { code: 'node_taken' } }) }))
  await assert.rejects(joinWithLink(link({ ...base, s: CODE }), bad.factory, OFF))
  assert.equal(getPendingCode(), null, '没加入成功：不写待兑换队列')
})

test('§3.1：载荷没有 s 时加入成功也不碰待兑换队列（老链接行为不变）', async () => {
  forget()
  const { factory } = sockets((s) => s.onmessage?.({ data: JSON.stringify({ type: 'hello_ok', host_id: base.h, auth: { host_id: base.h, core_pub: pub, access_token: 'pat', refresh_token: 'prt', expires_in: 60 } }) }))
  await joinWithLink(link(base), factory, OFF)
  assert.equal(getPendingCode(), null)
})
