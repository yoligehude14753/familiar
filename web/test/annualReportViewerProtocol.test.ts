// 干什么：核对访客链接片段、Core 身份和 Noise 地址，不触网。
// 怎么跑（仓库根）：web/test/run_all.sh annualReportViewerProtocol。
// 需要：web/node_modules；不连接 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { sha256 } from '@noble/hashes/sha2.js'
import { base32 } from '../src/lib/bytes'
import { annualReportNoiseUrl, parseAnnualReportViewerFragment } from '../src/lib/annualReportViewerProtocol'

const PUB = 'A'.repeat(43) // canonical base64url for 32 zero bytes
const HOST = base32(sha256(new Uint8Array(32)).subarray(0, 10))
const TOKEN = 'T'.repeat(24)
const fragment = (relay: string, host = HOST, pub = PUB) =>
  new URLSearchParams({ relay, host_id: host, core_pub: pub, token: TOKEN }).toString()

test('relay fragment pins the Core and always builds the host-specific relay Noise route', () => {
  const link = parseAnnualReportViewerFragment(fragment('https://relay.example'))
  assert.ok(link)
  assert.equal(link.hostId, HOST)
  assert.equal(link.token, TOKEN)
  const url = annualReportNoiseUrl(link.relay, link.hostId)
  assert.equal(url,
    `wss://relay.example/h/${HOST}/v1/noise`)
  assert.equal(url?.includes(TOKEN), false) // the capability stays in the encrypted hello payload
})

test('relay origin normalization keeps HTTPS authority and rejects path-bearing relay values', () => {
  const link = parseAnnualReportViewerFragment(fragment('https://relay.example:8443/'))
  assert.ok(link)
  assert.equal(link.relay, 'https://relay.example:8443')
  assert.equal(annualReportNoiseUrl(link.relay, link.hostId), `wss://relay.example:8443/h/${HOST}/v1/noise`)
  assert.equal(parseAnnualReportViewerFragment(fragment(`https://relay.example/h/${HOST}`)), null)
  assert.equal(parseAnnualReportViewerFragment(fragment('https://core.example/v1/shared/token')), null)
})

test('fragment rejects missing, duplicate, malformed, mismatched or unexpected fields', () => {
  assert.equal(parseAnnualReportViewerFragment(''), null)
  const good = fragment(`https://relay.example/h/${'a'.repeat(16)}`)
  assert.equal(parseAnnualReportViewerFragment(good), null) // host_id does not match /h/ path
  assert.equal(parseAnnualReportViewerFragment(fragment('https://relay.example', 'a'.repeat(16))), null)
  assert.equal(parseAnnualReportViewerFragment(fragment('https://relay.example', HOST, 'A'.repeat(42) + 'B')), null)
  assert.equal(parseAnnualReportViewerFragment(`${fragment('https://relay.example')}&token=${TOKEN}`), null)
  assert.equal(parseAnnualReportViewerFragment(`${good}&extra=value`), null)
})

test('relay URL rejects user info, query, fragment, wrong scheme and unexpected path', () => {
  for (const relay of [
    'http://relay.example',
    'wss://relay.example',
    'https://user@relay.example',
    'https://relay.example?x=1',
    'https://relay.example/#x',
    'https://relay.example/not-the-relay-route',
    `https://relay.example/h/${'a'.repeat(16)}`,
  ]) assert.equal(parseAnnualReportViewerFragment(fragment(relay)), null, relay)
})
