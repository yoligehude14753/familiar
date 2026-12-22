import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { once } from 'node:events'
import { test } from 'node:test'
import { brotliCompressSync, gzipSync } from 'node:zlib'
import { previewRequest, previewSource, readText } from '../src/lib/artifactText'

const html = '<!doctype html><html><body>年度账单 🧾 117.9B<script>paint1()</script></body></html>'
const path = '/v1/artifacts/art_1/file?v=123'

test('Electron only requests a full uncompressed range for the internal file', () => {
  assert.deepEqual(previewRequest(path, true).headers, { Range: 'bytes=0-' })
  assert.deepEqual(previewRequest(path, false), {})
  assert.deepEqual(previewRequest('/v1/artifacts/art_1/versions/1/file', true), {})
  assert.deepEqual(previewRequest('https://example.org/report.html', true), {})
})

test('fetch decodes gzip, br and plain HTML once, even with retained headers', async () => {
  const data = Buffer.from(html)
  const server = createServer((req, res) => {
    const coding = req.url!.slice(1)
    const body = coding === 'gzip' ? gzipSync(data) : coding === 'br' ? brotliCompressSync(data) : data
    if (coding !== 'identity') res.setHeader('Content-Encoding', coding)
    res.end(body)
  })
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  try {
    const address = server.address()
    assert.ok(address && typeof address === 'object')
    for (const coding of ['gzip', 'br', 'identity']) {
      const response = await fetch(`http://127.0.0.1:${address.port}/${coding}`)
      const rebuilt = new Response(await response.blob(), { headers: response.headers })
      assert.equal(await readText(rebuilt), html)
    }
  } finally { server.close() }
})

test('raw gzip with or without headers never enters a character decoder', async () => {
  for (const headers of [undefined, { 'Content-Encoding': 'gzip' }]) {
    assert.equal(await readText(new Response(gzipSync(html), { headers })), html)
  }
  await assert.rejects(readText(new Response(gzipSync(html).subarray(0, 10))), { bad: true })
  assert.equal(await readText(new Response(Uint8Array.of(0xd6, 0xd0))), '中')
})

test('artifacts.get fallback only replaces failed file reads with complete content', () => {
  assert.equal(previewSource(null, 'bad', html), html)
  assert.equal(previewSource(null, 'error', html), html)
  assert.equal(previewSource(null, 'offline', ''), null)
  assert.equal(previewSource(null, '', html), null)
  assert.equal(previewSource('current', '', html), 'current')
})
