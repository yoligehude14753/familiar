// 验证自选路线与绑定一致，避免换主机继承旧地址。
// npm run build && node --env-file=test/dev.env --test test/custom-entry.test.mjs
// 不接触真实用户目录或网络。
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { customEntryFor, validCoreUrl } from '../dist/custom-entry.js'

const session = { base: 'https://core.example', host_id: 'ovfhx4r6tihnqhrg', core_pub: 'pub' }
const relay = { url: 'https://relay.example/h/ovfhx4r6tihnqhrg', host_id: session.host_id, core_pub: 'pub', saved_at: 1 }

test('只保留同主机同公钥的另一条路线，同地址的旧自选项可继承当前身份', () => {
  assert.deepEqual(customEntryFor(session, { ...relay, url: ` ${relay.url}/ ` }), relay)
  assert.deepEqual(customEntryFor(session, { url: `${session.base}/` }), { url: session.base, host_id: session.host_id, core_pub: 'pub' })
  for (const other of [null, { url: 'https://elsewhere.example' }, { ...relay, core_pub: 'other' }, { ...relay, host_id: 'other' }]) {
    assert.equal(customEntryFor(session, other), null)
  }
})

test('会话地址只允许完整 HTTP(S) 路线，不含口令、查询串和一次性配对片段', () => {
  for (const url of [session.base, relay.url, 'http://127.0.0.1:18820', 'http://[::1]:8000/']) assert.equal(validCoreUrl(url), true)
  for (const url of [null, '', 'file:///C:/x', 'javascript:1', 'https://x#join=abc', 'https://x/?key=abc', 'https://name:pw@x', 'https://', 'https://x/a b']) {
    assert.equal(validCoreUrl(url), false)
    assert.equal(customEntryFor(session, { ...relay, url }), null)
  }
})
