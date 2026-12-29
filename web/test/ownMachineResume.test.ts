// 干什么：「自己在服务器上运行」的命令带一次性 claim，复制后刷新页面不丢（sessionStorage 存加入码和 claim，过期 / 装好就清）；
//   失败按真实原因说（claim 被拒、机器对不上、加入码申请太频繁），不笼统说「检查网络」。中继用假 fetch。
// 怎么跑（web/ 下）：npx rolldown test/ownMachineResume.test.ts --file /tmp/ownMachineResume.test.mjs --platform node && node --test /tmp/ownMachineResume.test.mjs
// 需要：web/node_modules；不连中继和 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ClaimError, installCommand, join, resumeJoin, setupErrorText, waitReady } from '../src/lib/ownMachine'

let joins = 0
;(globalThis as any).fetch = async (url: string) => {
  if (url.endsWith('/join')) { joins++; return joins > 3 ? new Response('', { status: 429 }) : Response.json({ code: `J-0000000${joins}`, expires_in: 600 }) }
  if (url.includes('/wait')) return new Response('', { status: 410 })
  return new Response('', { status: 404 })
}

test('命令带 claim；「刷新」（只剩 sessionStorage）后命令不变，claim 也恢复', async () => {
  const j = await join()
  const cmd = installCommand(j.code)
  assert.match(cmd, /^PAM_CLAIM='[0-9a-f]{64}' bash -c "\$\(curl -fsSL [^)]+\)" -- --join J-00000001$/)
  const r = resumeJoin()
  assert.ok(r)
  assert.equal(r.j.code, j.code)
  assert.equal(installCommand(r.j.code), cmd)
  assert.ok(r.j.expires_in > 590 && r.j.expires_in <= 600)
})

test('过了有效期就不恢复，也不留在存储里', async () => {
  await join()
  assert.equal(resumeJoin(Date.now() + 601_000), null)
  assert.equal(sessionStorage.length, 0)
})

test('中继说加入码过期就清掉，刷新后不再恢复', async () => {
  const j = await join()
  const w = await waitReady(j.code, Date.now() + 60_000)
  assert.equal(w.status, 'expired')
  assert.equal(resumeJoin(), null)
})

test('失败按真实原因说', async () => {
  await assert.rejects(join(), (e: any) => setupErrorText(e) === '请求太频繁，过一分钟再试')
  assert.match(setupErrorText(new ClaimError('unauthorized')), /一次性登录凭据不对或已用过/)
  assert.match(setupErrorText(new ClaimError('host_mismatch')), /对不上/)
  assert.equal(setupErrorText(new ClaimError('closed')), '登录时连接中断，请重新连接 Agent Computer。')
  assert.doesNotMatch(setupErrorText(new ClaimError('bad_reply')), /bad_reply/)
  assert.equal(setupErrorText(new ClaimError('timeout')), 'Agent Computer 已上线，但登录超时。请检查网络后重试。')
  assert.equal(setupErrorText(new TypeError('Failed to fetch')), '请检查网络连接后重试。')
})
