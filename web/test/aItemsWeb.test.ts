// 干什么：A 类待修清单 web 侧两项的回归——A-18 上传 begin 回 429 too_many_uploads 要说「同时传太多」而不是「没传上去」（也不当成网络坏）；
// A-19 approval.decide 失败后只对 Core 真会回的 not_pending 重拉审批（Core 从不回 expired / revision_mismatch，死分支已删）。
// 怎么跑（web/ 下）：npx rolldown test/aItemsWeb.test.ts --file /tmp/aItemsWeb.test.mjs --platform node --module-types .css=empty && node --test --test-force-exit /tmp/aItemsWeb.test.mjs
// 需要：web/node_modules；不连 Core，用假 fetch / 假 client。
import './env-stub'
import './dom-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { attach } from '../src/lib/attach'
import { uploadResumable } from '../src/lib/resumable'
import { ChatStore } from '../src/lib/chat'

test('A-18 / S07-F1：PUT 回 429 too_many_uploads → 等 Retry-After 原地重试同一块，不换路、不算失败，照常传完', async (t) => {
  const calls: string[] = []
  let busyOnce = true
  t.mock.method(globalThis, 'setTimeout', (f: () => void) => { f(); return 0 as any }) // 不真等
  globalThis.fetch = (async (u: string, init: RequestInit = {}) => {
    const url = new URL(u), m = init.method || 'GET'
    calls.push(`${m} ${url.origin}${url.pathname}${url.search}`)
    if (m === 'POST') return new Response(JSON.stringify({ upload_id: 'up1', offset: 0, chunk_size: 8 }), { status: 200 })
    if (busyOnce) { busyOnce = false; return new Response(JSON.stringify({ error: { code: 'too_many_uploads' } }), { status: 429, headers: { 'retry-after': '1' } }) }
    return new Response(JSON.stringify({ upload_id: 'up1', offset: 3, size: 3, file: { file_id: 'upl_1', name: 'f.bin', size: 3 } }), { status: 200 })
  }) as any
  // 直连入口在用：429 不能把它换回隧道（地址不变）
  const client = { session: { access_token: 'tok' }, bulkRoute: (p: string, size = -1) => (size >= 0 ? { url: 'https://pub' + p, direct: true } : { url: 'http://core' + p, direct: false }) } as any
  const r = await uploadResumable(client, new File([new Uint8Array([1, 2, 3])], 'f.bin'))
  assert.deepEqual(r, { ok: true, att: { file_id: 'upl_1', name: 'f.bin', size: 3 } })
  assert.deepEqual(calls, ['POST https://pub/v1/uploads', 'PUT https://pub/v1/uploads/up1?offset=0', 'PUT https://pub/v1/uploads/up1?offset=0'])
})

function makeStore(reply: (m: string, p: any) => any) {
  const calls: string[] = []
  const c: any = {
    on: () => {}, onState: () => () => {}, info: { state: 'connected' }, session: { node_id: 'n', access_token: 'pat' },
    request: async (m: string, p: any) => { calls.push(m); return reply(m, p) }, bulkUrl: (p: string) => 'http://core' + p,
  }
  return { store: new ChatStore(c), calls }
}

test('A-19：decide 回 not_pending → 重拉审批并抛出；别的码不重拉', async () => {
  for (const [code, reloads] of [['not_pending', true], ['expired', false], ['revision_mismatch', false]] as const) {
    const { store, calls } = makeStore((m) => { if (m === 'approval.decide') throw Object.assign(new Error('x'), { code }); return { approvals: [] } })
    await assert.rejects(store.decide('apr_1', 'allow_once'), (e: any) => e.code === code)
    await new Promise((r) => setTimeout(r, 5))
    assert.equal(calls.some((m) => m === 'approvals.list'), reloads, code)
  }
})
