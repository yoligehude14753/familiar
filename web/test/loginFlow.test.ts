// 干什么：端上登录通道（T-367 / 统一登录计划 §2.2）：口令、恢复码、6 位跨设备确认都已物理删除，这里验剩下那几条——
//   本机免登录 autoLogin 按 Core 回的状态分成「已移除」「要加入链接」「只允许局域网」「太频繁」；报文里不再带口令 / rejoin；
//   同一台设备用本地凭据 exchange 一对令牌（deviceLogin，POST /v1/auth/device）；凭据不被认就清掉、返回 null 让调用方去要加入链接；
//   CoreClient「重新登录」失败后停在加入门或已移除整屏、不再自动重连。
// 怎么跑（web/ 下）：bash test/run_all.sh loginFlow
// 需要：web/node_modules；不连 Core，用假 fetch。
import './env-stub'
import { test, beforeEach } from 'node:test'
import assert from 'node:assert/strict'
import { CoreClient, DeviceRemovedError, LanOnlyError, NeedsJoinError, TooManyError, WrongCoreError, autoLogin, deviceLogin, failureReason } from '../src/lib/client'
import { clearDeviceSecret, saveDeviceSecret, syncDeviceSecret } from '../src/lib/deviceSecret'

const g = globalThis as any
const res = (status: number, body: unknown = {}) => new Response(JSON.stringify(body), { status })
const BASE = 'http://core.lan'
const AUTH = { access_token: 'pat', refresh_token: 'prt', expires_in: 3600, owner_id: 'o1', roster: [] }
let sent: any[] = []
const reply = (r: () => Response) => { sent = []; g.fetch = async (_u: string, o: RequestInit) => { sent.push(JSON.parse(String(o.body ?? '{}'))); return r() } }

beforeEach(() => { clearDeviceSecret(); localStorage.removeItem('pam.session') })

test('本机免登录失败按原因分：已移除 / 要加入链接 / 只允许局域网 / 太频繁', async () => {
  reply(() => res(403, { error: { code: 'device_removed' } }))
  await assert.rejects(autoLogin(BASE), DeviceRemovedError)
  // 401 是 AuthN：这台设备不免登录，只能去拿加入链接
  reply(() => res(401))
  await assert.rejects(autoLogin(BASE), (e) => e instanceof NeedsJoinError && failureReason(e) === 'needs_join', '401 要去拿加入链接')
  // 503 要看码：not_configured（Core 没开 auto_login）同样只能去拿加入链接
  reply(() => res(503, { error: { code: 'not_configured' } }))
  await assert.rejects(autoLogin(BASE), (e) => e instanceof NeedsJoinError && failureReason(e) === 'needs_join', 'not_configured 要去拿加入链接')
  // 没有码的 5xx 是对面坏了（Core 正在重启 / 前面挡着网关），不是这台设备不被认：
  // 不许清会话、不许跳配对页，按可重试的失败处理（WP-02 契约 A 的兜底红线）
  for (const s of [500, 502, 503, 504]) {
    reply(() => res(s))
    await assert.rejects(autoLogin(BASE), (e) => !(e instanceof NeedsJoinError) && (e as { status?: number }).status === s, `${s} 不许当 401`)
  }
  reply(() => res(403, { error: { code: 'lan_only' } }))
  await assert.rejects(autoLogin(BASE), (e) => e instanceof LanOnlyError && failureReason(e) === 'lan_only')
  reply(() => res(429, { error: { code: 'too_many', retry_after_s: 300 } }))
  await assert.rejects(autoLogin(BASE), (e) => e instanceof TooManyError && e.waitS === 300 && failureReason(e) === 'too_many')
  reply(() => res(500))
  await assert.rejects(autoLogin(BASE), /auto_login 500/)
})

test('本机免登录的报文里没有任何口令 / rejoin 字段，成功能存会话和凭据', async () => {
  reply(() => res(200, { ...AUTH, device_secret: 'pds_new' }))
  const s = await autoLogin(BASE)
  assert.equal(s.access_token, 'pat')
  assert.equal('passphrase' in sent[0], false, '口令已经不存在，报文里不能再出现')
  assert.equal('rejoin' in sent[0], false, 'rejoin 分支已删')
  assert.equal('pairing_token' in sent[0], false, '设备加入码只能走 Noise')
  assert.equal(sent[0].node_id !== undefined, true)
  assert.ok(localStorage.getItem('pam.session')?.includes('"pat"'))
  assert.equal(syncDeviceSecret(), 'pds_new', 'Core 这次给的 pds_ 就地存下')
})

test('同一台设备用本地凭据换令牌：成功存会话；Core 不认就清掉凭据并返回 null', async () => {
  saveDeviceSecret('pds_abc')
  reply(() => res(200, { ...AUTH, device_secret: 'pds_abc', node_id: 'n9' }))
  const s = await deviceLogin(BASE)
  assert.equal(s?.access_token, 'pat')
  assert.equal(s?.node_id, 'n9')
  assert.equal(sent[0].secret, 'pds_abc')
  assert.equal(syncDeviceSecret(), 'pds_abc')

  clearDeviceSecret(); saveDeviceSecret('pds_old')
  reply(() => res(401))
  assert.equal(await deviceLogin(BASE), null)
  assert.equal(syncDeviceSecret(), null, '不认的凭据别留着反复试')

  reply(() => res(500))
  assert.equal(await deviceLogin(BASE), null, '别的错也不当成功')

  // 403 是授权类拒绝（只允许局域网 / 设备被移除 / 围栏）：凭据本身还有效，不能再把它清掉
  clearDeviceSecret(); saveDeviceSecret('pds_keep')
  reply(() => res(403, { error: { code: 'lan_only' } }))
  assert.equal(await deviceLogin(BASE), null)
  assert.equal(syncDeviceSecret(), 'pds_keep', '403 不该清凭据（清了用户下次还得重新配对）')
})

test('没有本地凭据也照样试一次：HttpOnly cookie 可能还在', async () => {
  reply(() => res(200, AUTH))
  assert.equal((await deviceLogin(BASE))?.access_token, 'pat')
  assert.equal(sent.length, 1)
})

test('拿凭据换到的不是这台 Familiar（host_id 对不上）：报 wrong_core，不悄悄换过去', async () => {
  saveDeviceSecret('pds_abc')
  localStorage.setItem('pam.session', JSON.stringify({ base: BASE, host_id: 'right', access_token: 'a', refresh_token: 'r', node_id: 'n' }))
  reply(() => res(200, { ...AUTH, host_id: 'other' }))
  await assert.rejects(deviceLogin(BASE), WrongCoreError)
})

function client() {
  const c = new CoreClient({ base: BASE, roster: [], node_id: 'n', access_token: 'old', refresh_token: 'r', owner_id: 'o1', saved_at: Date.now() } as any)
  ;(c as any).open = () => {} // 不真连 WS
  return c
}

test('「重新登录」被移除：连接停在已移除整屏，不再自动重试，「立即重试」也不动', async () => {
  const c = client()
  reply(() => res(403, { error: { code: 'device_removed' } }))
  await c.relogin()
  assert.equal(c.info.error, 'removed'); assert.equal(c.info.state, 'idle')
  c.retryNow(true)
  assert.equal(c.info.error, 'removed', '已移除时不偷偷重连')
})

test('「重新登录」要加入链接：停在加入门，不自动重连', async () => {
  const c = client()
  reply(() => res(401))
  await c.relogin()
  assert.equal(c.info.error, 'needs_join')
  assert.equal(c.info.state, 'idle')
  c.retryNow()
  assert.equal(c.info.error, 'needs_join', '非用户亲手重试时不再打接口')
  c.adopt({ ...AUTH, base: BASE, node_id: 'n', saved_at: Date.now() } as any)
  assert.equal(c.info.error, undefined); assert.equal(c.info.state, 'connecting')
  assert.equal(c.session.access_token, 'pat')
})
