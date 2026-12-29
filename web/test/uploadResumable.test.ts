// 干什么：uploadResumable（云浏览器传文件、聊天大附件共用）的分块续传：断在半块按 Core 的 offset 接着传、带 uploadId 从断点续、会话过期从头来、空文件走空 PUT，直连带 X-Pam-Bulk、直连失败换回隧道偏移不归零。
// 怎么跑（web/ 下）：npx rolldown test/uploadResumable.test.ts --file /tmp/uploadResumable.test.mjs --platform node && node --test /tmp/uploadResumable.test.mjs
// 需要：web/node_modules；不连 Core，用假 fetch 模拟 /v1/uploads。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { attach } from '../src/lib/attach'
import { uploadResumable } from '../src/lib/resumable'

const CHUNK = 4

/** 假 Core：记下收到的字节；failPut 次数内 PUT 只收一半就断 */
function fakeCore(opts: { failPut?: number; expired?: Set<string>; loseLast?: boolean; corruptOnce?: boolean } = {}) {
  const got = new Map<string, number[]>(), sizes = new Map<string, number>()
  let n = 0, failPut = opts.failPut ?? 0
  const calls: string[] = [], sums: (string | undefined)[] = []
  let corrupt = opts.corruptOnce ?? false
  const fetch = async (input: string, init: RequestInit = {}) => {
    const u = new URL(input), m = (init.method || 'GET').toUpperCase()
    calls.push(`${m} ${u.pathname}${u.search}`)
    const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status })
    if (u.pathname === '/v1/uploads' && m === 'POST') { const id = `up${++n}`; got.set(id, []); sizes.set(id, JSON.parse(String(init.body)).size); return json(200, { upload_id: id, offset: 0, chunk_size: CHUNK }) }
    const id = u.pathname.split('/').pop()!
    if (!got.has(id) || opts.expired?.has(id)) return json(404, { error: { code: 'not_found' } })
    const have = got.get(id)!
    if (m === 'GET') return json(200, have.length >= sizes.get(id)! ? { upload_id: id, offset: 10, size: 10, file: { file_id: 'upl_' + id, name: 'f.bin', size: 10 } } : { upload_id: id, offset: have.length, size: 10 })
    const off = Number(u.searchParams.get('offset'))
    if (off !== have.length) return json(409, { error: { code: 'offset_mismatch' }, offset: have.length })
    const body = new Uint8Array(await (init.body as Blob).arrayBuffer())
    sums.push((init.headers as Record<string, string>)['x-chunk-sha256'])
    if (corrupt) { corrupt = false; return json(422, { error: { code: 'chunk_corrupt' }, offset: have.length }) }
    if (failPut > 0) { failPut--; have.push(...body.slice(0, Math.ceil(body.length / 2))); throw new TypeError('network') }
    have.push(...body)
    if (opts.loseLast && have.length >= sizes.get(id)!) throw new TypeError('network') // 最后一块到了、响应丢了
    return json(200, have.length >= sizes.get(id)! ? { upload_id: id, offset: have.length, size: 10, file: { file_id: 'upl_' + id, name: 'f.bin', size: 10 } } : { upload_id: id, offset: have.length, size: 10 })
  }
  return { fetch, got, calls, sums }
}

const client = { session: { access_token: 'tok' }, bulkUrl: (p: string) => 'http://core' + p, bulkRoute: (p: string) => ({ url: 'http://core' + p, direct: false }) } as any
/** 够大的文件有直连入口（https://pub），size<0 = 只能走隧道（http://core） */
const directClient = { session: { access_token: 'tok' }, bulkRoute: (p: string, size = -1) => (size >= 0 ? { url: 'https://pub' + p, direct: true } : { url: 'http://core' + p, direct: false }) } as any
const file = new File([new Uint8Array([0, 1, 2, 3, 4, 5, 6, 7, 8, 9])], 'f.bin')
const realTimeout = globalThis.setTimeout
;(globalThis as any).setTimeout = (f: () => void) => realTimeout(f, 0) // 退避等待不真等

test('断在半块：按 Core 已收到的 offset 接着传，字节完整不重复', async () => {
  const core = fakeCore({ failPut: 1 })
  globalThis.fetch = core.fetch as any
  const prog: number[] = []
  const r = await uploadResumable(client, file, { onProgress: (f) => prog.push(f) })
  assert.deepEqual(r, { ok: true, att: { file_id: 'upl_up1', name: 'f.bin', size: 10 } })
  assert.deepEqual(core.got.get('up1'), [0, 1, 2, 3, 4, 5, 6, 7, 8, 9])
  assert.equal(prog.at(-1), 1)
})

test('带 uploadId：先问 Core 收到多少，从断点续传，不再 begin', async () => {
  const core = fakeCore()
  globalThis.fetch = core.fetch as any
  let kept: string | undefined
  const first = await uploadResumable(client, file, { alive: () => (core.got.get('up1')?.length ?? 0) < 4, onUploadId: (u) => { kept = u } })
  assert.deepEqual(first, { ok: false, err: 'gone' })
  assert.equal(kept, 'up1')
  const r = await uploadResumable(client, file, { uploadId: kept, onUploadId: (u) => { kept = u } })
  assert.equal(r.ok, true)
  assert.equal(core.calls.filter((c) => c === 'POST /v1/uploads').length, 1)
  assert.ok(core.calls.includes('GET /v1/uploads/up1') && core.calls.includes('PUT /v1/uploads/up1?offset=4'))
  assert.deepEqual(core.got.get('up1'), [0, 1, 2, 3, 4, 5, 6, 7, 8, 9])
  assert.equal(kept, undefined) // 传完清掉
})

test('会话过期：从头 begin', async () => {
  const core = fakeCore()
  globalThis.fetch = core.fetch as any
  const r = await uploadResumable(client, file, { uploadId: 'old' })
  assert.equal(r.ok, true)
  assert.ok(core.calls[0] === 'GET /v1/uploads/old' && core.calls[1] === 'POST /v1/uploads')
})

test('连续失败超过 5 次：返回 failed，留着 uploadId', async () => {
  const core = fakeCore({ failPut: 99 })
  globalThis.fetch = core.fetch as any
  let kept: string | undefined
  const r = await uploadResumable(client, file, { onUploadId: (u) => { kept = u } })
  assert.deepEqual(r, { ok: false, err: 'failed' })
  assert.equal(kept, 'up1')
})

test('空文件：begin 后 PUT 一个空块就传满，不走整传', async () => {
  const core = fakeCore()
  globalThis.fetch = core.fetch as any
  const r = await uploadResumable(client, new File([], 'e'))
  assert.equal(r.ok, true)
  assert.deepEqual(core.calls, ['POST /v1/uploads', 'PUT /v1/uploads/up1?offset=0'])
})

/** 把 https://pub 的请求转给假 Core（记下是否带 X-Pam-Bulk），pubFail 次内直连请求报网络错 */
function viaPub(core: ReturnType<typeof fakeCore>, pubFail: (n: number) => boolean) {
  const seen: { direct: boolean; bulk: boolean; m: string }[] = []
  let pubN = 0
  globalThis.fetch = (async (input: string, init: RequestInit = {}) => {
    const direct = input.startsWith('https://pub')
    const h = (init.headers ?? {}) as Record<string, string>
    seen.push({ direct, bulk: h['X-Pam-Bulk'] === '1', m: (init.method || 'GET').toUpperCase() })
    if (direct && pubFail(++pubN)) throw new TypeError('tls')
    return core.fetch(input.replace('https://pub', 'http://core'), init)
  }) as any
  return seen
}

test('直连：每个请求带 X-Pam-Bulk，令牌在 Authorization 头里不在地址里', async () => {
  const core = fakeCore()
  const seen = viaPub(core, () => false)
  const r = await uploadResumable(directClient, file)
  assert.equal(r.ok, true)
  assert.ok(seen.length >= 4 && seen.every((x) => x.direct && x.bulk))
  assert.ok(core.calls.every((c) => !c.includes('access_token')))
})

test('直连一开始就连不上：马上换回隧道（无 X-Pam-Bulk），文件完整', async () => {
  const core = fakeCore()
  const seen = viaPub(core, () => true)
  const r = await uploadResumable(directClient, file)
  assert.equal(r.ok, true)
  assert.deepEqual(core.got.get('up1'), [0, 1, 2, 3, 4, 5, 6, 7, 8, 9])
  assert.ok(seen.slice(1).every((x) => !x.direct && !x.bulk))
})

test('传到一半直连连续失败两次：同一个会话换隧道续传，偏移不归零', async () => {
  const core = fakeCore()
  const seen = viaPub(core, (n) => n === 3 || n === 4) // begin、第一块成功，之后直连两次失败
  const r = await uploadResumable(directClient, file)
  assert.equal(r.ok, true)
  assert.equal(core.calls.filter((c) => c === 'POST /v1/uploads').length, 1) // 没重新 begin
  assert.deepEqual(core.got.get('up1'), [0, 1, 2, 3, 4, 5, 6, 7, 8, 9])
  assert.ok(seen.some((x) => x.direct) && seen.at(-1)!.direct === false)
})

test('带 sessionId：begin 记到会话名下（删旁聊时 Core 按它清掉没发出去的附件）', async () => {
  const core = fakeCore()
  const bodies: string[] = []
  globalThis.fetch = (async (input: string, init: RequestInit = {}) => {
    if (new URL(input).pathname === '/v1/uploads' && init.method === 'POST') bodies.push(String(init.body))
    return core.fetch(input, init)
  }) as any
  const r = await uploadResumable(client, file, { sessionId: 'ses_side' })
  assert.equal(r.ok, true)
  assert.deepEqual(JSON.parse(bodies[0]), { name: 'f.bin', size: 10, session_id: 'ses_side' })
})

test('最后一块到了但响应丢了：问 status 拿回附件，不从头重传', async () => {
  const core = fakeCore({ loseLast: true })
  globalThis.fetch = core.fetch as any
  const r = await uploadResumable(client, file)
  assert.deepEqual(r, { ok: true, att: { file_id: 'upl_up1', name: 'f.bin', size: 10 } })
  assert.equal(core.calls.filter((c) => c.startsWith('POST')).length, 1)
  assert.deepEqual(core.got.get('up1'), [0, 1, 2, 3, 4, 5, 6, 7, 8, 9])
})

test('带着 uploadId 回来时已传满：直接拿回附件', async () => {
  const core = fakeCore({ loseLast: true })
  globalThis.fetch = core.fetch as any
  let kept: string | undefined
  await uploadResumable(client, file, { alive: () => (core.got.get('up1')?.length ?? 0) < 8, onUploadId: (u) => { kept = u } })
  core.got.set('up1', [0, 1, 2, 3, 4, 5, 6, 7, 8, 9])
  const r = await uploadResumable(client, file, { uploadId: kept })
  assert.equal(r.ok, true)
  assert.ok(!core.calls.slice(-1)[0].startsWith('PUT'))
})

test('每块带 SHA-256；Core 回 422 时按它的 offset 重传这一块', async () => {
  const core = fakeCore({ corruptOnce: true })
  globalThis.fetch = core.fetch as any
  const r = await uploadResumable(client, file)
  assert.equal(r.ok, true)
  assert.deepEqual(core.got.get('up1'), [0, 1, 2, 3, 4, 5, 6, 7, 8, 9])
  assert.equal(core.sums[0], '054edec1d0211f624fed0cbca9d4f9400b0e491c43742af2c5b0abebf0c990d8') // [0,1,2,3] 的 SHA-256
  assert.equal(core.sums[0], core.sums[1])
})

test('D1：同名文件新旧两版上传完成后，发送只取第二版的文件和内容', async () => {
  const core = fakeCore()
  const saved = globalThis.fetch
  globalThis.fetch = core.fetch as any
  const store = attach({ ...client, info: { state: 'connected' } })
  const add = (item: File) => new Promise<void>((resolve, reject) => {
    const off = store.subscribe(() => {
      const d = store.list('chat').find(d => d.file === item)
      if (d?.status === 'done' || d?.status === 'error') {
        off()
        if (d.status === 'error') reject(new Error(d.err))
        else resolve()
      }
    })
    store.add('chat', [item])
  })
  try {
    await add(file)
    const revised = new Uint8Array(10).fill(7)
    await add(new File([revised], file.name))
    assert.deepEqual(store.take('chat').map(a => a.file_id), ['upl_up2'])
    assert.deepEqual(core.got.get('up2'), [...revised])
    assert.deepEqual(store.list('chat'), [])
  } finally {
    globalThis.fetch = saved
    store.dispose()
  }
})
