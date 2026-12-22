// 干什么：设置 › 用我自己的机器 的清单里「云电脑」那一项：GET /v1/browser/selfcheck 只有 ok / failed 照实打勾，超时 / 404 / 500 / 网络错 / 不认识的 status 都是 unverified，不报 ok。
// 怎么跑（web/ 下）：npx rolldown test/ownMachineSelfcheck.test.ts --file /tmp/ownMachineSelfcheck.test.mjs --platform node --module-types .css=empty && node --test --test-force-exit /tmp/ownMachineSelfcheck.test.mjs
// 需要：web/node_modules；不连 Core，用假 fetch。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { browserSelfcheck } from '../src/lib/ownMachine'

const client = { httpUrl: (p: string) => 'http://core' + p }
type Resp = { status: number; body?: unknown } | 'throw' | 'hang'
function setFetch(r: Resp) {
  (globalThis as any).fetch = (_u: string, o: { signal?: AbortSignal } = {}) => {
    if (r === 'throw') return Promise.reject(new TypeError('fetch failed'))
    if (r === 'hang') return new Promise((_, rej) => o.signal?.addEventListener('abort', () => rej(new DOMException('aborted', 'AbortError'))))
    return Promise.resolve({ ok: r.status >= 200 && r.status < 300, status: r.status, json: async () => r.body })
  }
}

test('ok / failed 照实给', async () => {
  setFetch({ status: 200, body: { status: 'ok' } })
  assert.deepEqual(await browserSelfcheck(client), { status: 'ok' })
  setFetch({ status: 200, body: { status: 'failed', reason: 'x' } })
  assert.deepEqual(await browserSelfcheck(client), { status: 'failed' })
})

test('其余都是 unverified，不报 ok', async () => {
  for (const r of [{ status: 200, body: { status: 'weird' } }, { status: 404 }, { status: 500 }, 'throw'] as Resp[]) {
    setFetch(r)
    assert.equal((await browserSelfcheck(client)).status, 'unverified')
  }
  setFetch('hang')
  const t0 = Date.now()
  assert.equal((await browserSelfcheck(client, 50)).status, 'unverified')
  assert.ok(Date.now() - t0 < 2000)
})
