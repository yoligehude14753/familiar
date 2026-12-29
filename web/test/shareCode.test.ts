// 干什么：共享算力口令 / 共享 ID / 总量换算的单测（lib/shareCode.ts）。
// 怎么跑（web/ 下）：npx rolldown test/shareCode.test.ts --file /tmp/shareCode.test.mjs --platform node && node --test /tmp/shareCode.test.mjs
// 需要：web/node_modules；不依赖 React、Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { HISTORIC_PREFIXES } from '../src/lib/codes.generated'
import { HANDLED_EVENT, afterShareLine, askPendingOnce, canonCode, concCap, defConc, maxPeople, avatarChar, badCodeFormat, fmtAmount, fmtTokens, inviteAmount, inviteLink, shareChannel, memberName, shareStateHint, shareStateText, shareStatus, shareStatusLine, shortCode, clearPendingCode, dismissCode, findCode, fmtMB, getPendingCode, isDismissed, markAsked, modeLabel, normId, pendingToAsk, prettyId, savePendingCode, stashPendingCode, toTokens, unhandleCode } from '../src/lib/shareCode'

// 历史前缀（改名前的旧包发出去的那一版口令前缀）：唯一真源是 codes.generated 的 HISTORIC_PREFIXES，
// 测试里不写死旧字面量——旧前缀只在身份表里出现一次，这里拼出来用。
const OLD_PREFIX: string = HISTORIC_PREFIXES[0]
// 空表说明生成物没把身份表的历史前缀注进来：那样后面的用例只是在「用空前缀当旧前缀」，停在这里比跑绿更诚实
if (!OLD_PREFIX) throw new Error('codes.generated 的 HISTORIC_PREFIXES 是空的：历史前缀由 ops/ci/gen_codes.py 从 core/src/pam/data/pre_rename_identity.json 注入')
/** 用历史前缀写的一串口令（本体部分由调用方给） */
const oldCode = (body: string) => `${OLD_PREFIX}-${body}`

test('从转发来的一段话里找口令，I/L/O 纠正', () => {
  assert.equal(findCode('打开 Familiar 填口令：familiar 7kq2-m9xd-4htp-r3wb（老王分享）'), 'FAMILIAR-7KQ2-M9XD-4HTP-R3WB')
  assert.equal(findCode('FAMILIAR-7KQ2-M9XD-4HTP-R3WL'), 'FAMILIAR-7KQ2-M9XD-4HTP-R3W1')  // L 当 1 读（前缀里有 I，不能再用 replace('I','L') 造这个用例）
  assert.equal(findCode('FAMILIAR-1234'), null)
})

// 7 端同一份字符类（ops/ci/gen_codes.py 的 SEP_CLASS）：空白 + ASCII -、U+2010…U+2013、U+2212、U+FF0D（全角 －）。
// U+2011 是旧版页面 keepCodeText 的产物（实际踩坑的就是它）；U+2014（em dash）与 U+FF0F（全角斜杠）不是连字符，不折。
test('连字符变体 + 历史前缀：整段中文邀请也认，em dash 与全角斜杠不折', () => {
  const code = 'FAMILIAR-E8NV-PH5G-R4XP-2HH6'
  assert.equal(findCode('老王送了你 10M 的算力：FAMILIAR\u2011E8NV\u2011PH5G\u2011R4XP\u20112HH6 ，打开 Familiar 粘贴就行'), code)
  assert.equal(findCode('FAMILIAR\uFF0DE8NV\uFF0DPH5G\uFF0DR4XP\uFF0D2HH6'), code)
  assert.equal(findCode('FAMILIAR\u2010E8NV\u2012PH5G\u2013R4XP\u22122HH6'), code)
  assert.equal(findCode(`${OLD_PREFIX}\u2011E8NV\u2011PH5G\u2011R4XP\u20112HH6`), code) // 历史前缀 + U+2011
  assert.equal(findCode('Hi，我送了你 10M 的额度：' + oldCode('E8NV\u2011PH5G\u2011R4XP\u20112HH6') + ' 快点在 Familiar 里用吧'), code)
  // canonCode（输入框 / 粘贴）：同一个字符类，输出一律当前前缀
  assert.equal(canonCode('FAMILIAR\u2011E8NV\u2011PH5G\u2011R4XP\u20112HH6'), code)
  assert.equal(canonCode('FAMILIAR\uFF0DE8NV\uFF0DPH5G\uFF0DR4XP\uFF0D2HH6'), code)
  assert.equal(canonCode(`${OLD_PREFIX}\u2011E8NV\u2011PH5G\u2011R4XP\u20112HH6`), code)
  // 前缀宽容不等于本体宽容
  assert.equal(canonCode(`${OLD_PREFIX}\u2011E8NV\u2011PH5G\u2011R4XP`), null)
  // 不折的两条
  assert.equal(findCode('FAMILIAR\u2014E8NV\u2014PH5G\u2014R4XP\u20142HH6'), null)
  assert.equal(canonCode('FAMILIAR\u2014E8NV\u2014PH5G\u2014R4XP\u20142HH6'), null)
  assert.equal(findCode('FAMILIAR\uFF0FE8NV\uFF0FPH5G\uFF0FR4XP\uFF0F2HH6'), null)
  assert.equal(canonCode('FAMILIAR\uFF0FE8NV\uFF0FPH5G\uFF0FR4XP\uFF0F2HH6'), null)
})

test('口令格式不对时框下提示（兑换键灰掉前说清楚长什么样）；空着、格式对都不提示', () => {
  assert.equal(badCodeFormat('FAMILIAR-123'), true)
  assert.equal(badCodeFormat('随便写点'), true)
  assert.equal(badCodeFormat(''), false)
  assert.equal(badCodeFormat('   '), false)
  assert.equal(badCodeFormat(null), false)
  assert.equal(badCodeFormat('familiar 7kq2-m9xd-4htp-r3wb'), false)
  assert.equal(badCodeFormat('FAMILIAR-7KQ2-M9XD-4HTP-DRJ1'), false) // 格式对、口令错：交给 Core 回 wrong_code
})

test('共享 ID：4 位一组显示，粘贴回来去掉分隔和大小写；不是 16 位 base32 的不认', () => {
  assert.equal(prettyId('k3m7x7qap2wd4hrb'), 'k3m7-x7qa-p2wd-4hrb')
  assert.equal(normId(' K3M7-X7QA-P2WD-4HRB '), 'k3m7x7qap2wd4hrb')
  assert.equal(normId('k3m7-x7qa-p2wd-4hr'), null)
  assert.equal(normId('k3m7-x7qa-p2wd-4hr1'), null) // 1 不在 base32 里
})

test('自定义总量 M / B、预设档写法', () => {
  assert.equal(toTokens('10', 'B'), 10_000_000_000)
  assert.equal(toTokens('2.5', 'M'), 2_500_000)
  assert.equal(toTokens('0', 'M'), null)
  assert.equal(toTokens('abc', 'B'), null)
  assert.deepEqual([10_000_000, 100_000_000, 10_000_000_000, 2_500_000].map(fmtMB), ['10M', '100M', '10B', '2.5M'])
})

test('小额度不写成「0M」：300 token 写 300，4.1 万写 41K，百万以上照旧（11-15 sunny：300 token 的卡片写「送了你 0M 的 token」）', () => {
  assert.deepEqual([300, 999, 1_000, 41_000, 1_000_000, 300_000_000].map(fmtMB), ['300', '999', '1K', '41K', '1M', '300M'])
  for (const n of [1, 300, 5000, 250_000]) assert.ok(!/^0/.test(fmtMB(n)), String(n))
})

test('「稍后再说」：没兑换成的口令不算处理过——下次启动 / 重连还会再问；点取消 / 兑换成功（markAsked）才不再问', async () => {
  const code = 'FAMILIAR-ABCD-EFGH-JKMN-PQRS'
  const no = async () => false
  localStorage.removeItem('pam.share.seen'); clearPendingCode()
  stashPendingCode(code)
  assert.equal(await askPendingOnce(no), code)            // 第一次弹：此刻记为已处理
  assert.equal(await askPendingOnce(no), null)
  unhandleCode(code)                                      // 框里兑换超时，点了「稍后再说」
  assert.equal(isDismissed(code), false)
  assert.equal(getPendingCode(), code)
  assert.equal(await askPendingOnce(no), code)            // 下次连上 Core 再问
  assert.equal(await askPendingOnce(no), null)            // 这次用户取消 / 成功：不再问
  assert.equal(isDismissed(code), true)
})

test('头像字 / 方式标签', () => {
  assert.equal(avatarChar('老王'), '王')
  assert.equal(avatarChar('yuki'), 'Y')
  const t = (s: string) => s
  assert.equal(modeLabel('quota', t), '按额度')
  assert.equal(modeLabel('unlimited', t), '不限量')
  assert.equal(modeLabel('seat', t), '席位')
  assert.equal(modeLabel(null, t), '')
})

// 「接受算力分享」同一个口令只问一次（0.3.8 反复弹）：env-stub 的 localStorage 就是「落盘」，重启 = 不清它再走一遍
test('确认框：同一个口令只问一次——重连、重启、剪贴板里还留着都不再弹', async () => {
  const code = 'FAMILIAR-ABCD-EFGH-JKMN-PQRS'
  const no = async () => false
  localStorage.removeItem('pam.share.seen'); clearPendingCode()
  assert.equal(await askPendingOnce(no), null)            // 没有暂存：不弹
  assert.equal(stashPendingCode(code), true)              // 启动时从剪贴板 / Mac 壳 / 链接拿到
  assert.equal(pendingToAsk(), code)
  assert.equal(await askPendingOnce(no), code)            // 连上 → 弹；此刻已记为已处理
  assert.equal(getPendingCode(), null)
  assert.equal(isDismissed(code), true)
  assert.equal(await askPendingOnce(no), null)            // 断线重连：不弹（没点任何按钮、直接刷新 / 退出也一样）
  assert.equal(stashPendingCode(code), false)             // 下次启动剪贴板里还是它：不再暂存
  assert.equal(await askPendingOnce(no), null)
})

test('确认框：Core 说已经加过的口令不弹，直接记为已处理；Core 出错 / 旧 Core 不认识按没加过', async () => {
  const a = 'FAMILIAR-7KQ2-X9M3-4N8P-A2BQ', b = 'FAMILIAR-0000-1111-2222-3333'
  localStorage.removeItem('pam.share.seen'); clearPendingCode()
  stashPendingCode(a)
  assert.equal(await askPendingOnce(async (c) => { assert.equal(c, a); return true }), null)
  assert.equal(isDismissed(a), true)
  assert.equal(getPendingCode(), null)
  stashPendingCode(b)
  assert.equal(await askPendingOnce(async () => { throw new Error('unknown_method') }), b)
})

test('确认框：旧版本留下的已处理口令暂存会被清掉；同时来两次只问一次；等 Core 回话期间在别处处理了就不弹', async () => {
  const code = 'FAMILIAR-ABCD-EFGH-JKMN-PQRS'
  localStorage.removeItem('pam.share.seen'); clearPendingCode()
  dismissCode(code); savePendingCode(code)                // 0.3.8：兑换过 / 取消过，暂存又被写回
  assert.equal(pendingToAsk(), null)
  assert.equal(getPendingCode(), null)

  localStorage.removeItem('pam.share.seen'); stashPendingCode(code)
  let release!: (v: boolean) => void
  const slow = () => new Promise<boolean>((r) => { release = r })
  const first = askPendingOnce(slow)
  assert.equal(await askPendingOnce(async () => false), null) // _connected 和口令链接事件撞在一起
  release(false)
  assert.equal(await first, code)

  localStorage.removeItem('pam.share.seen'); stashPendingCode(code)
  const second = askPendingOnce(slow)
  markAsked(code)                                         // 比如这时在 设置 › 模型 里手动加了
  release(false)
  assert.equal(await second, null)
})

// bugs-0.3.9.1 M14：模型页入口写「未开启」，分享页写「没有进行中的分享」——两处同一个状态
test('分享状态：入口和分享页同一个来源', () => {
  const tt = (k: string, ...a: (string | number)[]) => a.reduce<string>((x, v, i) => x.replace(`{${i}}`, String(v)), k)
  const fmt = (n: number) => String(n)
  const stopped = { shares: [{ status: 'revoked', today_tokens: 5 }, { status: 'revoked' }], relay: { configured: true, connected: true } }
  assert.equal(shareStatus(stopped).state, 'idle')
  // 唯一一份今天停了：今天用掉的照样显示，不归零
  assert.equal(shareStatusLine(shareStatus(stopped), tt, fmt), '没有进行中的分享 · 今天共用了 5')
  assert.ok(!shareStatusLine(shareStatus(stopped), tt, fmt).includes('未开启'))
  assert.equal(shareStatusLine(shareStatus({ ...stopped, shares: [{ status: 'revoked' }] }), tt, fmt), '没有进行中的分享')
  // P1-5：旧 Core 兼容分支先看 active 分享数再看 connected——0 份分享时旧 Core 本来就不连中继，不能误报 offline
  assert.equal(shareStatus({ ...stopped, relay: { configured: true, connected: false } }).state, 'idle')
  assert.equal(shareStatus({ ...stopped, relay: { configured: false, connected: false } }).state, 'no_relay')
  const on = { shares: [{ status: 'active', today_tokens: 7 }, { status: 'active', today_tokens: 3 }, { status: 'revoked', today_tokens: 100 }], relay: { configured: true, connected: true } }
  assert.equal(shareStatusLine(shareStatus(on), tt, fmt), '2 份分享 · 今天共用了 110')
  // Core 给了 status 就照用，不在端上另算
  assert.equal(shareStatus({ ...on, status: { state: 'offline', active_shares: 2, today_tokens: 10 } }).state, 'offline')
})

test('接收方没称呼：按兑换先后叫「朋友 N」，不显示设备尾号（MC8 回归）', () => {
  const tt = (k: string, ...a: (string | number)[]) => a.reduce<string>((x, v, i) => x.replace(`{${i}}`, String(v)), k)
  assert.equal(memberName({ device: 'nortsj' }, tt, 2), '朋友 2')
  assert.equal(memberName({ platform: 'Mac' }, tt), 'Mac 上的朋友')
  assert.equal(memberName({}, tt), '一位朋友')
  assert.ok(!memberName({ device: 'nortsj' }, tt, 1).includes('nortsj'))
})

test('额度一律写 token 数，不说「约几次对话」「万 / 亿」（MW15）', () => {
  const tt = (k: string, ...a: (string | number)[]) => a.reduce<string>((x, v, i) => x.replace(`{${i}}`, String(v)), k)
  assert.equal(fmtTokens(null), '未提供')
  assert.equal(fmtTokens(undefined), '未提供')
  assert.equal(fmtTokens(0), '0')
  assert.deepEqual([10_000_000_000, 100_000_000, 10_000_000, 41_000, 5].map((n) => fmtTokens(n, false)), ['10B', '100M', '10M', '41K', '5'])
  assert.equal(fmtAmount(10_000_000, tt, false), '10M 额度')
  assert.equal(shareStatusLine({ state: 'active', active_shares: 1, today_tokens: 0 }, tt, (n) => fmtAmount(n, tt)), '1 份分享 · 今天共用了 0 额度')
  for (const s of [fmtAmount(1_000_000, tt), fmtTokens(100_000_000)]) assert.ok(!/万|亿|次对话/.test(s), s)
})

test('接收方带了称呼就用称呼（S15）', () => {
  const tt = (k: string, ...a: (string | number)[]) => a.reduce<string>((x, v, i) => x.replace(`{${i}}`, String(v)), k)
  assert.equal(memberName({ name: '小宇', platform: 'Mac', device: 'nortsj' }, tt), '小宇')
  assert.equal(memberName({ name: '', platform: 'Mac' }, tt, 3), '朋友 3')
})

test('口令处理过就通知聊天页提示条收起（S29）', () => {
  const got: string[] = []
  const on = (e: Event) => got.push((e as CustomEvent<string>).detail)
  const w = window as any
  const et = new EventTarget() // node 里 window 只是 globalThis，没有事件：借一个 EventTarget
  const old = [w.addEventListener, w.removeEventListener, w.dispatchEvent]
  Object.assign(w, { addEventListener: et.addEventListener.bind(et), removeEventListener: et.removeEventListener.bind(et), dispatchEvent: et.dispatchEvent.bind(et) })
  try {
    window.addEventListener(HANDLED_EVENT, on)
    dismissCode('FAMILIAR-AAAA-BBBB-CCCC-DDDD')
    window.removeEventListener(HANDLED_EVENT, on)
  } finally { [w.addEventListener, w.removeEventListener, w.dispatchEvent] = old }
  assert.deepEqual(got, ['FAMILIAR-AAAA-BBBB-CCCC-DDDD'])
})

test('邀请链接带额度，口令页能写「送了你 10M 的额度」（N-5）', () => {
  assert.equal(inviteAmount('quota', { total_tokens: 10_000_000, daily_tokens: 1_000_000 }), '10M')
  assert.equal(inviteAmount('quota', { daily_tokens: 10_000_000 }), 'd10M')
  assert.equal(inviteAmount('unlimited', {}), 'u')
  assert.equal(inviteAmount('quota', {}), null)
  assert.ok(inviteLink('FAMILIAR-AAAA-BBBB-CCCC-DDDD', '署名 A', '10B').endsWith('#FAMILIAR-AAAA-BBBB-CCCC-DDDD&from=' + encodeURIComponent('署名 A') + '&amt=10B'))
  assert.ok(inviteLink('FAMILIAR-AAAA-BBBB-CCCC-DDDD', null, null).endsWith('#FAMILIAR-AAAA-BBBB-CCCC-DDDD'))
})

test('分享链接带档位（?channel=<档>）：口令页据此选这一档的深链 scheme，不再静默回落到 open 档', () => {
  const g = globalThis as unknown as { __PAM_PROFILE__?: string }
  try {
    g.__PAM_PROFILE__ = 'official-cn'
    assert.equal(shareChannel(), 'official-cn')
    const link = inviteLink('FAMILIAR-AAAA-BBBB-CCCC-DDDD', '署名 A', null)
    assert.match(link, /\/s\?channel=official-cn#FAMILIAR-AAAA-BBBB-CCCC-DDDD&from=/)
    assert.notEqual(link.indexOf('?channel='), -1)
    assert.ok(link.indexOf('?channel=') < link.indexOf('#'), '档位在 query 里（# 前面）：口令页读 location.search 选 scheme，口令在 # 后面不进日志')
  } finally {
    delete g.__PAM_PROFILE__
  }
  assert.equal(shareChannel(), '', '没有按档构建（没注入）= 不带 channel，站点用 identity.js 的 default')
  assert.match(inviteLink('FAMILIAR-AAAA-BBBB-CCCC-DDDD'), /\/s#FAMILIAR-AAAA-BBBB-CCCC-DDDD$/)
})

test('分享页两端对齐（T-266）：链接缩写、并发和人数上限按 Core 给的（打码 UI 已随裸口令复制一起删除）', () => {
  assert.equal(shortCode(oldCode('E8NV-PH5G-R4XP-2HH6')), `${OLD_PREFIX}-E8NV-…-2HH6`)
  assert.equal(concCap({ max_concurrency: 4 }), 4)
  assert.equal(concCap({ unlimited_max_concurrency: 2 }), 2) // 旧 Core
  assert.equal(concCap(undefined), 1)
  assert.equal(defConc({ max_concurrency: 8 }), 3)
  assert.equal(defConc({ max_concurrency: 1 }), 1)
  assert.equal(maxPeople({ max_members: 10 }), 10)
  assert.equal(maxPeople(undefined), 10)
})

test('兑换成功卡「用完之后」按实际来源写（T-279）：只有付费 key 的不说换回原来的模型', () => {
  const tt = (k: string) => k
  assert.equal(afterShareLine([{ id: 'platform', kind: 'platform', enabled: true }], 'ask', tt), '用完会自动换回你原来的模型')
  assert.equal(afterShareLine([{ id: 'platform', kind: 'platform', enabled: false }, { id: 'u1', kind: 'user', enabled: true, paid: true }], 'ask', tt), '用完后要不要改用你自己的付费 key，会先问你')
  assert.equal(afterShareLine([{ id: 'u1', kind: 'user', enabled: true, paid: true }], 'allow', tt), '用完会改用你自己的付费 key，按你的 key 计费')
  assert.equal(afterShareLine([{ id: 'u1', kind: 'user', enabled: true, paid: true }], 'never', tt), '用完就停，不会用你自己的付费 key')
  assert.equal(afterShareLine([], 'ask', tt), '用完就停，等对方加额度或额度恢复')
  assert.equal(afterShareLine([{ id: 's1', kind: 'share', enabled: true, state: 'revoked' }], 'ask', tt), '用完就停，等对方加额度或额度恢复')
  assert.equal(afterShareLine([{ id: 's1', kind: 'share', enabled: true }], 'ask', tt, 's1'), '用完就停，等对方加额度或额度恢复') // 不算它自己
})

// P1-1「输入宽容、输出规范」：旧前缀只在输入侧被接受，展示 / 复制一律是当前前缀
test('旧前缀口令规范化为当前前缀（旧前缀 → 当前前缀），连剥两次不许凑出伪口令', () => {
  assert.ok(HISTORIC_PREFIXES.length > 0, 'codes.generated 的 HISTORIC_PREFIXES 是历史前缀的唯一真源')
  assert.match(OLD_PREFIX, /^[A-Z0-9]{1,15}$/, '历史前缀是大写字母数字、不带分隔符（身份表的形状约束）')
  assert.equal(canonCode(oldCode('E8NV-PH5G-R4XP-2HH6')), 'FAMILIAR-E8NV-PH5G-R4XP-2HH6')
  assert.equal(canonCode(oldCode('E8NV-PH5G-R4XP-2HH6').toLowerCase().replace(/-/g, ' ')), 'FAMILIAR-E8NV-PH5G-R4XP-2HH6')
  assert.equal(canonCode('FAMILIAR-E8NV-PH5G-R4XP-2HH6'), 'FAMILIAR-E8NV-PH5G-R4XP-2HH6')
  assert.equal(canonCode(' FAMILIAR-E8NV-PH5G-R4XP-2HH6 '), 'FAMILIAR-E8NV-PH5G-R4XP-2HH6')
  assert.equal(canonCode('FAMILIAR-' + oldCode('E8NV-PH5G-R4XP-2HH6')), null)
  assert.equal(canonCode(oldCode('FAMILIAR-E8NV-PH5G-R4XP-2HH6')), null)
  assert.equal(canonCode(oldCode('E8NV-PH5G-R4XP')), null)
  assert.equal(canonCode(''), null)
  assert.equal(canonCode(null), null)
})

test('旧 Core 没给 status：四态同构，0 份分享不是 offline；offline 不再说「连不上分享服务」', () => {
  const act = [{ status: 'active', today_tokens: 3 }]
  assert.equal(shareStatus({ shares: act, relay: { configured: false, connected: true } }).state, 'no_relay')
  assert.equal(shareStatus({ shares: [], relay: { configured: true, connected: false } }).state, 'idle')
  assert.equal(shareStatus({ shares: [], relay: { configured: true, connected: true } }).state, 'idle')
  assert.equal(shareStatus({ shares: [{ status: 'revoked' }, { status: 'expired' }], relay: { configured: true, connected: false } }).state, 'idle')
  assert.equal(shareStatus({ shares: act, relay: { configured: true, connected: true } }).state, 'active')
  assert.equal(shareStatus({ shares: act, relay: { configured: true, connected: false } }).state, 'offline')

  const tt = (k: string) => k
  assert.equal(shareStateText('no_relay', tt), '没配分享服务')
  assert.equal(shareStateText('idle', tt), '没有进行中的分享')
  assert.equal(shareStateText('active', tt), '分享服务已连接')
  assert.equal(shareStateText('offline', tt), '通道断开，重连中（已有分享暂停）')
  const line = shareStatusLine({ state: 'offline', active_shares: 1, today_tokens: 0 }, tt, String)
  assert.ok(!line.includes('连不上'), line)
  assert.ok(!line.includes('没连上'), line)
  assert.equal(line, '通道断开，重连中（已有分享暂停）')
  assert.equal(shareStateHint('active', tt), '')
  assert.ok(shareStateHint('offline', tt).includes('自动重连'))
  assert.ok(shareStateHint('no_relay', tt).includes('通道地址'))
})
