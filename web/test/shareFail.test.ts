// 干什么：朋友算力链接不能用时对用户说的话（src/lib/shareFail.ts）和「接受分享」框的标题（ShareCard.acceptTitle）：
//         无效 / 过期 / 已撤销 / 名额满 / 额度用完 / 网络各说不同的话并给下一步；不出现 token、中继、Core、ConnectTimeout 这类内部词；失败时框标题不写「送了你额度」。
// 怎么跑（web/ 下）：npx rolldown test/shareFail.test.ts --file /tmp/shareFail.test.mjs --platform node --module-types .css=empty && node --test /tmp/shareFail.test.mjs
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ADD_TIMEOUT_MS, addFailure, retryable, shareFailKind, shareFailText, type ShareFailKind } from '../src/lib/shareFail'
import { acceptTitle } from '../src/components/ShareCard'

const KINDS: ShareFailKind[] = ['format', 'invalid', 'revoked', 'expired', 'kicked', 'full', 'used_up', 'later', 'clock', 'network']

test('Core / 壳的错误码各归到一类；对方不在线这类有自己的话，不归进来', () => {
  const m: Record<string, ShareFailKind> = {
    bad_code: 'format', wrong_code: 'invalid', revoked: 'revoked', expired: 'expired', kicked: 'kicked', redeemers_full: 'full',
    total_limit: 'used_up', daily_limit: 'used_up', device_daily_limit: 'used_up', rate_limited: 'later', busy: 'later', bad_signature: 'clock',
    unreachable: 'network', timeout: 'network', relay_down: 'network',
    // 壳 share.check 回的 kind 同名也认
    invalid: 'invalid', full: 'full', used_up: 'used_up', later: 'later', clock: 'clock', network: 'network', format: 'format',
  }
  for (const [code, kind] of Object.entries(m)) assert.equal(shareFailKind(code), kind, code)
  for (const code of ['owner_offline', 'owner_timeout', 'pending', 'no_relay', '', undefined, null]) assert.equal(shareFailKind(code), null, String(code))
})

test('每一类说不同的话；除网络外都有下一步；网络那句整句就是「连不上通道，请检查网络后重试」', () => {
  const titles = KINDS.map((k) => shareFailText(k).title)
  assert.equal(new Set(titles).size, KINDS.length, '没有两类共用一个标题')
  assert.equal(shareFailText('network').title, '连不上通道，请检查网络后重试')
  for (const k of KINDS) if (k !== 'network') assert.ok(shareFailText(k).next.length > 5, k)
  // 已撤销 / 过期 → 向朋友重新要；名额满 / 额度用完 → 联系朋友；抄错 → 核对
  assert.match(shareFailText('revoked').next, /朋友重新要/)
  assert.match(shareFailText('expired').next, /朋友重新要/)
  assert.match(shareFailText('full').next, /联系朋友/)
  assert.match(shareFailText('used_up').next, /联系朋友/)
  assert.match(shareFailText('invalid').next, /核对/)
})

test('已撤销不再被说成「算力链接不对 / 检查是否抄错」（11-15 sunny 报告 Bug 4）', () => {
  assert.doesNotMatch(shareFailText('revoked').title + shareFailText('revoked').next, /抄错|算力链接不对/)
  assert.doesNotMatch(shareFailText('expired').title + shareFailText('expired').next, /抄错|算力链接不对/)
})

test('用户看到的话没有内部词', () => {
  for (const k of KINDS) {
    const { title, next } = shareFailText(k)
    assert.doesNotMatch(title + next, /token|Token|中继|Core|ConnectTimeout|relay|同步|数据空间/, k)
  }
})

test('只有网络 / 太频繁 / 时间不准重试有用，其余要换算力链接', () => {
  assert.deepEqual(KINDS.filter(retryable), ['later', 'clock', 'network'])
})

test('接受分享框标题：没查到、查失败时不写「送了你额度」；查成功且有额度才写', () => {
  const none = { total: null, daily: null }
  assert.equal(acceptTitle(null, null, none), '朋友分享了算力给你')
  assert.equal(acceptTitle({ ok: false, code: 'wrong_code', error: '算力链接不对' }, null, none), '这个算力链接用不了')
  assert.equal(acceptTitle({ ok: false, code: 'revoked', error: 'x' }, 'X', none), '朋友已经停止分享这个算力链接')
  assert.equal(acceptTitle({ ok: false, code: 'unreachable', error: 'x' }, null, none), '连不上通道，请检查网络后重试')
  assert.equal(acceptTitle({ ok: false, code: 'pending', error: 'x' }, null, none), '等朋友确认')
  assert.equal(acceptTitle({ ok: false, code: 'something_new', error: 'x' }, null, none), '这个算力链接没能用上')
  const ok = { ok: true as const, mode: 'quota' as const }
  assert.equal(acceptTitle(ok, '小李', { total: 10e9, daily: null }), 'Hi，你的朋友小李送了你 10B 的额度', '成功且有额度：保留额度写法')
  assert.equal(acceptTitle(ok, null, none), '朋友分享了算力给你', '拿不到额度：不再退回「送了你额度」')
  for (const t of [acceptTitle(null, null, none), acceptTitle({ ok: false, code: 'wrong_code', error: '' }, null, none), acceptTitle(ok, null, none)]) assert.doesNotMatch(t, /token/i)
})

// 11-15 sunny P0：首次打开带入的算力链接弹窗，点「加入使用顺序」超时后零反馈。Core 的 share_add 失败带原因码（RpcError.code），框里据此说话并给「再试一次 / 稍后再说」
test('点「加入使用顺序」失败：按原因码说话；网络 / 通道忙 / 时间不准 / 等太久没回 / 不认识的原因都能重试，算力链接本身不能用不重试；预览过期要重新预览', () => {
  const err = (code?: string, raw = '') => Object.assign(new Error('x'), { code, raw })
  for (const c of ['timeout', 'unreachable', 'relay_down', 'clock', 'rate_limited', 'busy']) {
    const f = addFailure(err(c)); assert.equal(f.retry, true, c); assert.ok(f.kind, c)
  }
  assert.equal(addFailure(err('timeout')).kind, 'network')
  assert.equal(addFailure(err('clock')).kind, 'clock')
  for (const c of ['revoked', 'expired', 'kicked', 'redeemers_full', 'wrong_code', 'total_limit']) assert.equal(addFailure(err(c)).retry, false, c)
  // 认不出的原因（对方没开 Familiar 等）：带上 Core 的原话，可重试
  const off = addFailure(err('owner_offline', '分享方现在不在线'))
  assert.deepEqual({ kind: off.kind, retry: off.retry, raw: off.raw }, { kind: null, retry: true, raw: '分享方现在不在线' })
  // 端上自己的超时（没带 code 或 timeout）当网络问题；预览过期不算失败重试，由调用方重新预览
  assert.equal(addFailure(new Error('boom')).kind, 'network')
  assert.deepEqual({ retry: addFailure(err('preview_expired')).retry, code: addFailure(err('preview_expired')).code }, { retry: false, code: 'preview_expired' })
  assert.ok(ADD_TIMEOUT_MS > 24_000, '比 Core 兑换的 24 秒窗口长，Core 的话先到')
})
